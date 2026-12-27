#!/usr/bin/env python3
"""导出改后台任务（`pearnly_core.exports`）：共用层的当场 / 排队 / 跑任务 / 下载 / 过期，加上三个产品每个导出入口的
成功、失败、无权限三条路径，以及每个入口登记的计数与生成函数都能解析到真函数。

在产品镜像里跑（要能 import Frappe 与各 App）；数据库、队列、推送都换成内存里的假的，不连站点。
"""
from pathlib import Path
import hashlib
import importlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps" / app) for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal")]
# 框架导入 File 时按 `../logs` 开日志：镜像里从 bench 根目录跑时那里没有，先进 sites 目录。
if Path("/home/frappe/frappe-bench/sites").is_dir():
    os.chdir("/home/frappe/frappe-bench/sites")

import frappe  # noqa: E402
from redis.exceptions import ConnectionError as RedisConnectionError  # noqa: E402

from pearnly_core.exports import link, service  # noqa: E402

USER, OTHER = "owner@example.com", "other@example.com"


class Row(dict):
    __getattr__ = dict.get


class FakeDB:
    def __init__(self):
        self.rows = {}
        self.commits = 0

    def get_value(self, doctype, name, fields, as_dict=False, **kwargs):
        row = self.rows.get(name)
        if row is None:
            return None
        return Row({field: row.get(field) for field in fields}) if as_dict else row.get(fields)

    def set_value(self, doctype, name, field, value=None, **kwargs):
        self.rows[name].update(field if isinstance(field, dict) else {field: value})

    def delete(self, doctype, filters):
        self.rows.pop(filters["name"], None)

    def commit(self):
        self.commits += 1

    def rollback(self, **kwargs):
        pass


class Harness(unittest.TestCase):
    """假站点：Pearnly Export 记在内存，文件写进临时目录，队列和推送只记下来。"""

    def setUp(self):
        frappe.local.response = frappe._dict()
        frappe.local.flags = frappe._dict()  # `frappe.throw` 要用
        frappe.local.lang = "th"
        frappe.local.message_log = []
        frappe.local.pearnly_export_response = False
        self.session = SimpleNamespace(user=USER)
        self.db = FakeDB()
        self.queued, self.pushed, self.committed_at_enqueue = [], [], []
        self.folder = tempfile.mkdtemp()
        self.conf = {}
        self.roles, self.permitted = {"Desk User", "Reader", "All Records"}, []  # 本人的角色、User Permission（(DocType, 值)）
        self.company = "CO-A"  # 本人此刻在哪家公司（产品在 hooks 里点名的那个函数回的）

        def get_doc(body):
            db = self.db

            class Doc(dict):
                def insert(self, **kwargs):
                    db.rows[self["name"]] = dict(self)
                    return self
            return Doc(body)

        def get_all(doctype, filters=None, fields=None, **kwargs):
            if doctype == "User Permission":
                return [Row(allow=allow, for_value=value) for allow, value in self.permitted]
            limit = filters["expires_at"][1]
            return [Row(name=name, file_key=row.get("file_key")) for name, row in self.db.rows.items()
                    if row["expires_at"] < limit]

        patches = {
            "session": self.session, "db": self.db, "get_doc": get_doc, "get_all": get_all,
            "enqueue": lambda method, **kwargs: self.queued.append((method, kwargs)) or self.committed_at_enqueue.append(self.db.commits),
            "publish_realtime": lambda event, message, user=None, **kwargs: self.pushed.append((event, message, user)),
            "set_user": lambda user: setattr(self.session, "user", user),
            "get_site_path": lambda *parts: os.path.join(self.folder, *parts[1:]),
            "get_hooks": lambda name=None, **kwargs: ["here"] if name == "pearnly_export_company" else [],
            "log_error": lambda **kwargs: None, "conf": self.conf, "get_roles": lambda user=None: sorted(self.roles),
        }
        for name, value in patches.items():
            p = patch.object(service.frappe, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(service, "now_datetime", datetime.now)  # 系统时区要读站点设置
        p.start()
        self.addCleanup(p.stop)
        self.functions = {"here": lambda page=True: self.company}
        real = frappe.get_attr
        p = patch.object(service.frappe, "get_attr", lambda path: self.functions.get(path) or real(path))
        p.start()
        self.addCleanup(p.stop)


def denied(*args, **kwargs):
    frappe.throw("No permission", frappe.PermissionError)


class CoreExports(Harness):
    def register(self, size=3, content=b"PK-file", fail=None):
        def count(**kwargs):
            self.seen_count = kwargs
            return size

        def build(**kwargs):
            self.seen_build = kwargs
            if fail:
                raise fail
            return content
        self.functions.update({"t.count": count, "t.build": build, "t.denied": denied})

    def deliver(self, count="t.count"):
        return service.deliver(count=count, build="t.build", args={"task_id": "T-1"}, filename="a.xlsx",
                               content_type="application/x-test")

    def test_a_small_export_answers_with_the_file_right_away(self):
        self.register(size=service.DEFAULT_SYNC_ROWS)
        self.assertIsNone(self.deliver())
        self.assertEqual((frappe.local.response.filecontent, frappe.local.response.filename,
                          frappe.local.response.type), (b"PK-file", "a.xlsx", "download"))
        self.assertEqual((self.seen_count, self.seen_build), ({"task_id": "T-1"}, {"task_id": "T-1"}))
        self.assertEqual((self.queued, self.db.rows), ([], {}))

    def test_chinese_and_thai_file_names_reach_the_browser_intact(self):
        """框架把文件名按 latin-1 原样写进响应头（浏览器显示乱码）：共用钩子改写成 RFC 5987，ASCII 名字不动。"""
        from urllib.parse import unquote

        from frappe.utils.response import build_response

        for name, kind in (("การจัดการงาน-2026-10-24.xlsx", "attachment"), ("任务管理-2026-10-24.xlsx", "attachment"),
                           ("ใบกำกับภาษี.pdf", "inline")):
            with self.subTest(name=name):
                frappe.local.response = frappe._dict(type="download", filename=name, filecontent=b"PK",
                                                     display_content_as=kind)
                response = build_response("download")
                service.encode_filename(response)
                header = response.headers["Content-Disposition"]
                self.assertTrue(header.isascii(), header)
                self.assertTrue(header.startswith(f'{kind}; filename="'), header)
                self.assertEqual(unquote(header.split("filename*=UTF-8''", 1)[1]), name)
        frappe.local.response = frappe._dict(type="download", filename="sales.xlsx", filecontent=b"PK")
        response = build_response("download")
        before = response.headers["Content-Disposition"]
        service.encode_filename(response)
        self.assertEqual(response.headers["Content-Disposition"], before)
        self.assertIn("pearnly_core.exports.service.encode_filename",
                      importlib.import_module("pearnly_core.hooks").after_request)

    def test_the_threshold_comes_from_the_site(self):
        self.conf["pearnly_export_sync_rows"] = 2
        self.register(size=3)
        self.assertIn("export_job", self.deliver())

    def test_the_sync_threshold_reads_zero_as_zero(self):
        # 站点配置写数字 0 = 每个导出都排后台（10-29 实验室发现：`conf or 1000` 把 0 当成没配）
        for configured, expected in ((None, service.DEFAULT_SYNC_ROWS), ("", service.DEFAULT_SYNC_ROWS), (0, 0), ("0", 0),
                                     (25, 25), ("25", 25), (-3, 0), ("many", service.DEFAULT_SYNC_ROWS)):
            if configured is None:
                self.conf.pop("pearnly_export_sync_rows", None)
            else:
                self.conf["pearnly_export_sync_rows"] = configured
            self.assertEqual(service.sync_rows(), expected, configured)
        self.conf["pearnly_export_sync_rows"] = 0
        self.register(size=1)
        self.assertIn("export_job", self.deliver())

    def test_a_large_export_is_queued_for_its_user_and_language(self):
        self.register(size=service.DEFAULT_SYNC_ROWS + 1)
        job = self.deliver()["export_job"]
        self.assertRegex(job, r"^[0-9a-f]{32}$")
        row = self.db.rows[job]
        self.assertEqual((row["user"], row["status"], row["lang"], json.loads(row["arguments"])),
                         (USER, "queued", "th", {"task_id": "T-1"}))
        self.assertEqual(self.queued, [("pearnly_core.exports.service.run",
                                        {"queue": "default", "timeout": service.TIMEOUT_SECONDS, "job": job,
                                         "enqueue_after_commit": True})])
        # 导出接口一律 POST：任务行随请求提交，提交后才排队；不在 GET 里手动提交（10-29）
        self.assertEqual(self.committed_at_enqueue, [0])
        self.assertNotIn("filecontent", frappe.local.response)

    def test_no_permission_means_no_file_and_no_job(self):
        self.register()
        with self.assertRaises(frappe.PermissionError):
            self.deliver(count="t.denied")
        self.assertEqual((self.queued, self.db.rows), ([], {}))
        self.assertNotIn("filecontent", frappe.local.response)

    def queued_job(self, **kwargs):
        self.register(size=service.DEFAULT_SYNC_ROWS + 1, **kwargs)
        job = self.deliver()["export_job"]
        self.session.user = "Administrator"  # 后台任务开头是管理员身份
        service.run(job)
        self.session.user = USER
        return job

    def test_the_background_job_builds_as_the_user_and_pushes_to_them(self):
        seen = []
        self.functions["t.build"] = lambda **kwargs: seen.append(self.session.user) or b"big-file"
        self.register(size=service.DEFAULT_SYNC_ROWS + 1)
        self.functions["t.build"] = lambda **kwargs: seen.append(self.session.user) or b"big-file"
        job = self.deliver()["export_job"]
        service.run(job)
        self.assertEqual(seen, [USER])
        row = self.db.rows[job]
        self.assertEqual((row["status"], row["size"]), ("done", 8))
        self.assertEqual(self.pushed, [("pearnly_export", {"job": job, "status": "done"}, USER)])
        path = os.path.join(self.folder, "pearnly-exports", row["file_key"])
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        self.assertEqual(service.status(job), {"job": job, "status": "done", "error": ""})
        frappe.local.response = frappe._dict()
        service.download(job)
        self.assertEqual((frappe.local.response.filecontent, frappe.local.response.filename),
                         (b"big-file", "a.xlsx"))
        self.assertTrue(frappe.local.pearnly_export_response)  # 下载不进缓存

    def test_a_failed_build_is_reported_to_the_user(self):
        job = self.queued_job(fail=frappe.ValidationError("reconciliation.review_required"))
        self.assertEqual(service.status(job), {"job": job, "status": "failed",
                                               "error": "reconciliation.review_required"})
        self.assertEqual(self.pushed[-1], ("pearnly_export", {"job": job, "status": "failed"}, USER))
        with self.assertRaises(frappe.PermissionError):
            service.download(job)

    def test_a_program_error_is_not_shown_raw(self):
        job = self.queued_job(fail=KeyError("secret internals"))
        self.assertEqual(service.status(job)["error"], "The export could not be created.")

    def test_only_the_owner_sees_or_downloads_the_file(self):
        job = self.queued_job()
        self.session.user = OTHER
        for call in (service.status, service.download):
            with self.assertRaises(frappe.PermissionError):
                call(job)
        self.session.user = "Guest"
        with self.assertRaises(frappe.PermissionError):
            service.status(job)
        self.session.user = USER
        with self.assertRaises(frappe.PermissionError):
            service.status("0" * 32)  # 没有的与别人的同一句

    def test_download_checks_the_permission_again(self):
        job = self.queued_job()
        self.db.rows[job]["count_method"] = "t.denied"  # 生成后权限被收回
        with self.assertRaises(frappe.PermissionError):
            service.download(job)

    def test_someone_who_sees_less_than_when_they_asked_exports_again(self):
        """D-66：取消「看全部记录」、移出某家公司、从不限改成限定，之前打好的那份都不再给；多给了权限的照拿。"""
        less = {"all records taken away": lambda: self.roles.discard("All Records"),
                "taken out of a company": lambda: self.permitted.remove(("Company", "B")),
                "moved to another company": lambda: self.permitted.__setitem__(slice(None), [("Company", "C")])}
        same_or_more = {"nothing changed": lambda: None, "one more role": lambda: self.roles.add("Stock"),
                        "one more company": lambda: self.permitted.append(("Company", "C")),
                        "no longer limited to companies": self.permitted.clear}
        for name, change in {**less, **same_or_more}.items():
            with self.subTest(name):
                self.roles.clear(), self.roles.update({"Desk User", "Reader", "All Records"})
                self.permitted[:] = [("Company", "A"), ("Company", "B")]
                job = self.queued_job()
                change()
                for call in (service.status, service.download, service.read):
                    if name in less:
                        with self.assertRaises(frappe.PermissionError) as refused:
                            call(job)
                        self.assertIn("Export the file again", str(refused.exception))
                    else:
                        call(job)

    def test_someone_limited_to_a_company_afterwards_exports_again(self):
        job = self.queued_job()
        self.permitted.append(("Company", "A"))  # 原来不限公司
        with self.assertRaises(frappe.PermissionError):
            service.download(job)

    def test_a_file_from_before_this_was_recorded_is_exported_again(self):
        job = self.queued_job()
        self.db.rows[job].pop("scope")
        with self.assertRaises(frappe.PermissionError):
            service.download(job)

    # ── 从 LINE 打开的网页（D-73）──
    @staticmethod
    def sign(job, user, company, expires):
        return hashlib.sha256(f"{job}|{user}|{company}|{expires}".encode()).hexdigest()

    def phone(self, token, enabled=1, who="Guest"):
        """手机自己的浏览器（没登录，或登录着 ``who``）拿着签名来取。"""
        counts = self.__dict__.setdefault("counts", {})
        self.db.rows[USER] = {"enabled": enabled}
        self.session.user, self.session.sid, self.session.data = who, who, {}
        frappe.local.response = frappe._dict()
        with patch.object(link, "_taken", lambda signature: counts.__setitem__(signature, counts.get(signature, 0) + 1) or counts[signature]), \
                patch.object(link, "make_access_log", lambda **kw: self.__dict__.setdefault("noted", []).append((self.session.user, kw["document"]))), \
                patch.object(link.frappe, "request", SimpleNamespace(cookies={link.COOKIE: token}), create=True):
            try:
                link.fetch()
                return frappe.local.response.filecontent
            finally:
                self.assertEqual((self.session.user, self.session.sid), (who, who))  # 取完还是原来那个人（多半没登录）
                self.session.user = USER

    def test_a_phone_browser_gets_the_file_with_the_address_and_nothing_in_the_logged_part(self):
        job = self.queued_job()
        with patch.object(link, "_signature", self.sign):
            found = link.make(job)
            path, token = found["url"].split("#")
            self.assertEqual((found["filename"], path.split("?")[0]), ("a.xlsx", link.PAGE))
            self.assertNotIn(job, path)  # 服务器日志里只有 # 前面这段
            for _time in range(link.LIMIT):  # 手机浏览器会先探一次再下：不是一次即废
                self.assertEqual(self.phone(token), b"PK-file")
            with self.assertRaises(frappe.PermissionError):
                self.phone(token)  # 超过次数
            self.assertEqual(self.noted, [(USER, job)] * link.LIMIT)  # 每次下载记一笔：谁、哪一份

    def test_a_wrong_old_or_narrowed_address_gets_nothing(self):
        job = self.queued_job()
        with patch.object(link, "_signature", self.sign):
            token = link.make(job)["url"].split("#")[1]
            number, expires, signature = token.split(".")
            for wrong in ("", "x", f"{number}.{int(expires) + 60}.{signature}", f"{'0' * 32}.{expires}.{signature}", token + "0"):
                with self.subTest(wrong), self.assertRaises(frappe.PermissionError):
                    self.phone(wrong)
            with self.assertRaises(frappe.PermissionError):
                self.phone(token, enabled=0)  # 人停用了
            with self.assertRaises(frappe.PermissionError):
                self.phone(token, who=OTHER)  # 别人登录着的浏览器拿到了地址
            self.assertEqual(self.phone(token, who=USER), b"PK-file")
            with patch.object(link.time, "time", lambda: int(expires) + 1), self.assertRaises(frappe.PermissionError):
                self.phone(token)
            self.assertEqual(self.phone(token), b"PK-file")
            self.roles.discard("All Records")  # 拿到地址之后被收了权限
            with self.assertRaises(frappe.PermissionError):
                self.phone(token)
            self.session.user = OTHER
            with self.assertRaises(frappe.PermissionError):
                link.make(job)

    def test_the_address_belongs_to_the_company_the_file_was_made_in(self):
        """主会话 12-24：公司写进签名。后台做的与当场做好的都一样：切到另一家，旧地址取不到、新地址也不给；切回来照常。"""
        self.functions[service.HERE + "given"] = service.given
        with patch.object(link, "from_line", lambda: True), \
                patch.object(service.frappe, "request", SimpleNamespace(method="POST"), create=True):
            spot = service.give("template.xlsx", b"PK-file")["export_job"]
        for job in (self.queued_job(), spot):
            with self.subTest(job=job), patch.object(link, "_signature", self.sign):
                self.company = "CO-A"
                token = link.make(job)["url"].split("#")[1]
                self.assertEqual(self.phone(token), b"PK-file")
                self.company = "CO-B"
                for refused in (lambda: self.phone(token), lambda: link.make(job)):
                    with self.assertRaises(frappe.PermissionError) as error:
                        refused()
                    self.assertIn("The company has changed", str(error.exception))
                self.company = ""  # 一家都不能用了
                with self.assertRaises(frappe.PermissionError):
                    self.phone(token)
                self.company = "CO-A"
                self.assertEqual(self.phone(token), b"PK-file")
                row = self.db.rows[job]
                seen = json.loads(row["scope"])
                self.company = "CO-B"
                row["scope"] = json.dumps({**seen, "company": "CO-B"})  # 签名认的是导出时那家：任务上的公司换了，地址也就不对
                with self.assertRaises(frappe.PermissionError) as error:
                    self.phone(token)
                self.assertIn("expired", str(error.exception))
                row["scope"] = json.dumps({key: value for key, value in seen.items() if key != "company"})  # 没记下是哪家的
                with self.assertRaises(frappe.PermissionError):
                    link.make(job)

    def test_a_new_address_checks_the_permission_again(self):
        self.register(size=service.DEFAULT_SYNC_ROWS + 1)
        job = self.queued_job()
        with patch.object(link, "_signature", self.sign):
            link.make(job)
            for name in [name for name in self.functions if name not in ("here",)]:
                self.functions[name] = denied  # 功能权限被收回：数行那一步就拒
            with self.assertRaises(frappe.PermissionError):
                link.make(job)

    def test_downloads_that_cannot_be_counted_are_refused(self):
        class Down:
            make_key = staticmethod(lambda key: key)

            def incrby(self, key, by):
                raise RedisConnectionError("down")

        class HalfDown(Down):
            incrby = staticmethod(lambda key, by: 1)

            def expire(self, key, seconds):
                raise RedisConnectionError("down")

        quiet = SimpleNamespace(exception=lambda *args, **kwargs: None, error=lambda *args, **kwargs: None)
        for cache in (Down(), HalfDown()):
            with self.subTest(type(cache).__name__), patch.object(link.frappe, "cache", cache, create=True), \
                    patch.object(link.frappe, "logger", lambda *args, **kwargs: quiet), self.assertRaises(frappe.PermissionError):
                link._taken("a" * 64)

    def test_the_signature_covers_the_file_the_person_the_company_and_the_time(self):
        with patch("frappe.utils.password.get_encryption_key", lambda: "site-key"):
            asked = ("job", USER, "CO-A", 100)
            right = link._signature(*asked)
            self.assertEqual(right, link._signature(*asked))
            for at, other in enumerate(("job2", OTHER, "CO-B", 101)):
                self.assertNotEqual(right, link._signature(*(other if at == place else value for place, value in enumerate(asked))))
            # 分隔不会混：一项的结尾挪到下一项开头，签名不同
            self.assertNotEqual(link._signature("a", "b\nc", "d", 1), link._signature("a\nb", "c", "d", 1))

    def test_line_never_gets_a_file_on_the_spot(self):
        self.register(size=1)
        for agent, spot in (("Mozilla/5.0 (Linux; Android 14) Chrome/130 Mobile Safari/537.36 Line/26.20.0 LIFF", False),
                            ("Mozilla/5.0 (Linux; Android 14) Chrome/130 Mobile Safari/537.36 Line/26.20.0/IAB", False),
                            ("Mozilla/5.0 (Linux; Android 14) Chrome/130 Mobile Safari/537.36", True)):
            with self.subTest(agent), patch.object(link.frappe.local, "request", object(), create=True), \
                    patch.object(link.frappe, "get_request_header", lambda name: agent):
                frappe.local.response = frappe._dict()
                found = self.deliver()
                self.assertEqual((found is None, frappe.local.response.filecontent), (spot, b"PK-file" if spot else None))

    def test_a_template_made_on_the_spot_is_kept_only_for_line(self):
        """导入模板、复核工作簿这类当场就做好的：平常直接给；从 LINE 来先存成一份做好的导出，再照样给地址。"""
        self.functions[service.HERE + "given"] = service.given
        phone = "Mozilla/5.0 (Linux; Android 14) Mobile Safari/537.36"
        for agent, method, kept in ((phone, "POST", False), (phone + " Line/26.20.0 LIFF", "POST", True), (phone + " Line/26.20.0 LIFF", "GET", False)):
            with self.subTest(agent=agent, method=method), patch.object(link.frappe.local, "request", object(), create=True), \
                    patch.object(service.frappe, "request", SimpleNamespace(method=method), create=True), \
                    patch.object(link.frappe, "get_request_header", lambda name: agent):
                frappe.local.response = frappe._dict()
                found = service.give("template.xlsx", b"PK-template", "application/x-test")
                if not kept:
                    self.assertEqual((found, frappe.local.response.filecontent, frappe.local.response.filename), (None, b"PK-template", "template.xlsx"))
                    continue
                self.assertNotIn("filecontent", frappe.local.response)
                job = found["export_job"]
                self.assertEqual(service.status(job)["status"], "done")
                service.download(job)
                self.assertEqual((frappe.local.response.filecontent, frappe.local.response.filename), (b"PK-template", "template.xlsx"))
                self.session.user = OTHER
                with self.assertRaises(frappe.PermissionError):
                    service.download(job)
                self.session.user = USER

    def test_expired_files_cannot_be_fetched_and_are_swept(self):
        job = self.queued_job()
        row = self.db.rows[job]
        path = os.path.join(self.folder, "pearnly-exports", row["file_key"])
        row["expires_at"] = datetime.now() - timedelta(seconds=1)
        with self.assertRaises(frappe.PermissionError):
            service.download(job)
        service.sweep()
        self.assertEqual((self.db.rows, os.path.exists(path)), ({}, False))

    def test_a_job_runs_once(self):
        job = self.queued_job()
        before = dict(self.db.rows[job])
        service.run(job)
        self.assertEqual(self.db.rows[job], before)

    def test_a_forged_file_key_never_leaves_the_folder(self):
        for key in ("../site_config.json", "", "ABC"):
            with self.assertRaises(frappe.PermissionError):
                service.path_of(key)


# 采购、销售弹窗里的几格，与只有列表才有的（不收，用户 12-27）
SHOWN = {"date_from": "2026-12-01", "date_to": "2026-12-31", "doc_kind": "receipt", "payment_status": "unpaid", "ledger_word": "Failed"}
LIST_ONLY = {"q": "A", "conditions": '[["status","=","void"]]', "month": "2026-01", "company": "B"}

# 每个导出入口：(接口, 调用参数, 计数函数, 生成函数, 计数 / 生成收到的参数, 需要换掉的访问日志模块)
ENDPOINTS = [
    ("pearnly_erp_portal.sales.api.api_sales_export", {"params": {**SHOWN, "source": ["web", "manual"], **LIST_ONLY}},
     "pearnly_erp_portal.sales.output.export_size", "pearnly_erp_portal.sales.output.workbook",
     {"params": {**SHOWN, "source": ["web", "manual"]}}, None),
    ("pearnly_erp_portal.purchasing.api.api_purchase_export", {"params": json.dumps({**SHOWN, "doc_kind": "expense", "supplier": "SUP-1", "status": "void", "department": "", **LIST_ONLY})},
     "pearnly_erp_portal.purchasing.output.export_size", "pearnly_erp_portal.purchasing.output.workbook",
     {"params": {**SHOWN, "doc_kind": "expense", "supplier": "SUP-1", "status": "void"}}, None),
    ("pearnly_erp_portal.inventory.api.api_stock_export", {"warehouse": "W1", "view": "product", "qty_op": "<=", "qty_value": "0", "q": "x", "include_zero": 1, "conditions": "[]", "cmd": "ignored"},
     "pearnly_erp_portal.inventory.api.stock_export_size", "pearnly_erp_portal.inventory.api.stock_export_file",
     {"warehouse": "W1", "view": "product", "qty_op": "<=", "qty_value": 0.0}, None),
    ("pearnly_erp_portal.inventory.api.api_stock_card_export",
     {"report": "all", "format": "xlsx", "date_from": "2026-10-01", "date_to": "2026-10-31", "product_from": "", "cmd": "ignored"},
     "pearnly_erp_portal.inventory.card_export.size", "pearnly_erp_portal.inventory.card_export.build",
     {"report": "all", "format": "xlsx", "date_from": "2026-10-01", "date_to": "2026-10-31"}, None),
    ("pearnly_erp_portal.inventory.api.api_stock_count_export", {"name": "SC-1", "only": "differences", "warehouse": "W1", "mode": ""},
     "pearnly_erp_portal.inventory.api.stock_count_export_size",
     "pearnly_erp_portal.inventory.api.stock_count_export_file", {"name": "SC-1", "only": "differences", "warehouse": "W1"}, None),
    ("pearnly_erp_portal.cashier.api.api_shifts_export", {"names": '["S-1", "S-2"]'},
     "pearnly_erp_portal.cashier.output.export_size", "pearnly_erp_portal.cashier.output.workbook",
     {"names": ["S-1", "S-2"]}, None),
    ("pearnly_cowork.reconciliation.bank_recon_api.export", {"task_id": "CBR-1", "lang": "zh"},
     "pearnly_cowork.reconciliation.bank_recon_service.export_size",
     "pearnly_cowork.reconciliation.bank_recon_service.export", {"task_id": "CBR-1", "lang": "zh"},
     "pearnly_cowork.reconciliation.bank_recon_api"),
    ("pearnly_cowork.reconciliation.income_recon_api.export", {"task_id": "CIR-1", "lang": "en"},
     "pearnly_cowork.reconciliation.income_recon_service.export_size",
     "pearnly_cowork.reconciliation.income_recon_service.export", {"task_id": "CIR-1", "lang": "en"},
     "pearnly_cowork.reconciliation.income_recon_api"),
    ("pearnly_cowork.recon_center.api.export_vat", {"task_id": "CVC-1", "lang": "th"},
     "pearnly_cowork.reconciliation.vat_check_service.export_size",
     "pearnly_cowork.reconciliation.vat_check_service.export", {"task_id": "CVC-1", "lang": "th"},
     "frappe.core.doctype.access_log.access_log"),
    ("pearnly_cowork.stocktake.desk_api.api_stock_count_export", {"name": "CST-2", "only": "uncounted", "warehouse": ""},
     "pearnly_cowork.stocktake.service.export_size", "pearnly_cowork.stocktake.service.export",
     {"task_id": "CST-2", "only": "uncounted"}, "pearnly_cowork.stocktake.desk_api"),
    ("pearnly_cowork.work.api.export", {"board": "B-1", "member": "__me", "label": "", "due": "none"},
     "pearnly_cowork.work.api.export_size", "pearnly_cowork.work.api.export_file",
     {"board": "B-1", "member": "__me", "due": "none"}, None),
    ("pearnly_erp_portal.work.api.export", {"board": "B-1", "due": "overdue"},
     "pearnly_erp_portal.work.api.export_size", "pearnly_erp_portal.work.api.export_file", {"board": "B-1", "due": "overdue"}, None),
    ("pearnly_core.billing_www.export_records", {"date_from": "2026-09-01"},
     "pearnly_core.billing_www.export_records_size", "pearnly_core.billing_www.export_records_file",
     {"date_from": "2026-09-01", "date_to": ""}, None),
]


# ERP 按公司取数的网页导出：任务里写着点导出时的公司（`masters.company_export`，D-67）；任务管理的看板不分公司
BY_COMPANY = tuple(row[0] for row in ENDPOINTS if row[0].startswith("pearnly_erp_portal.") and ".work." not in row[0])
# 弹窗里选条件的（`desk/export-dialog.js`）：一条都没有不出空文件
IN_A_DIALOG = tuple(row[0] for row in ENDPOINTS if row[0].split(".")[-1] in (
    "api_sales_export", "api_purchase_export", "api_stock_export", "api_stock_card_export", "api_stock_count_export")
    or ".work." in row[0])


def resolve(path):
    module, _, attribute = path.rpartition(".")
    return getattr(importlib.import_module(module), attribute)


class EveryEndpoint(Harness):
    """每个入口三条路径：成功（小的当场给、大的排队后跑完能下载）、失败（生成出错推给本人）、无权限（不出文件不建任务）。"""

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.masters import company as companies, company_export

        self.functions.update({company_export.HERE + "count": company_export.count, company_export.HERE + "build": company_export.build})
        from pearnly_core.exports import choices

        # 单测不连库：下拉的选项直接读 DocType 定义
        def options(doctype, fieldname):
            name = frappe.scrub(doctype)
            path = Path(companies.__file__).parents[1] / f"pearnly_erp_portal/doctype/{name}/{name}.json"
            return tuple(next(field for field in json.loads(path.read_text(encoding="utf-8"))["fields"]
                              if field["fieldname"] == fieldname)["options"].split("\n"))

        kept = patch.object(choices, "options", options)
        kept.start()
        self.addCleanup(kept.stop)
        self.company, self.allowed = "CO-A", ["CO-A", "CO-B"]
        # 当前公司照 `acting` 走：后台任务里按任务写着的那家
        for name, value in (("allowed_companies", lambda user=None: list(self.allowed)),
                            ("active_company", lambda user=None: (getattr(frappe.local, companies._ACTING, None) or (0, self.company))[1])):
            p = patch.object(companies, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.current = companies.active_company

    def test_an_export_keeps_the_company_it_was_asked_in(self):
        """D-67：点完导出就切到另一家，后台做的还是点的时候那家；中途被移出那家的，做不成也取不到。"""
        self.assertEqual(len(BY_COMPANY), 6)
        for endpoint, kwargs, count, build, _args, logger in ENDPOINTS:
            if endpoint not in BY_COMPANY:
                continue
            with self.subTest(endpoint=endpoint):
                self.company, self.allowed, built = "CO-A", ["CO-A", "CO-B"], []
                self.functions[count] = lambda **kw: service.DEFAULT_SYNC_ROWS + 1
                self.functions[build] = lambda **kw: built.append(self.current()) or b"FILE"
                job = self.run_endpoint(endpoint, kwargs, logger)["export_job"]
                late = self.run_endpoint(endpoint, kwargs, logger)["export_job"]
                self.company = "CO-B"
                service.run(job)
                self.assertEqual(built, ["CO-A"])
                service.download(job)
                self.allowed = ["CO-B"]
                service.run(late)
                self.assertEqual((built, service.status(late)["status"]), (["CO-A"], "failed"))
                with self.assertRaises(frappe.PermissionError):
                    service.download(job)

    def run_endpoint(self, endpoint, kwargs, logger):
        stops = []
        if logger:
            p = patch.object(importlib.import_module(logger), "make_access_log", lambda **kw: None)
            p.start()
            stops.append(p)
        try:
            return resolve(endpoint)(**dict(kwargs))
        finally:
            for p in stops:
                p.stop()

    def test_the_registered_functions_exist(self):
        for endpoint, _kwargs, count, build, _args, _logger in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                self.assertTrue(callable(resolve(endpoint)))
                self.assertTrue(callable(resolve(count)))
                self.assertTrue(callable(resolve(build)))

    def test_the_billing_export_reads_every_page(self):
        # 12-22 限制整改 H9：原来每张表只取最新 5000 行，文件里也不说
        billing = importlib.import_module("pearnly_core.billing_www")
        rows = [{"name": f"T{n}"} for n in range(12_000)]
        seen = []

        def page(offset):
            seen.append(offset)
            shift = 1 if offset else 0   # 翻页途中进来一条新的：后面的往后推一位，同一条不重复、一条不少
            return rows[max(0, offset - shift):offset - shift + billing.EXPORT_PAGE]

        found = billing._every_row(page)
        self.assertEqual([row["name"] for row in found], [row["name"] for row in rows])
        self.assertEqual(seen, [0, 5000, 10000])
        self.assertEqual(billing._every_row(lambda offset: None), [])

    def test_success_small_and_large(self):
        for endpoint, kwargs, count, build, args, logger in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                seen = []
                self.functions[count] = lambda size=[1], **kw: seen.append(("count", kw)) or size[0]
                self.functions[build] = lambda **kw: seen.append(("build", kw)) or b"FILE"
                frappe.local.response = frappe._dict()
                self.assertIsNone(self.run_endpoint(endpoint, kwargs, logger))
                self.assertEqual(frappe.local.response.filecontent, b"FILE")
                self.assertEqual(seen, [("count", args), ("build", args)])
                self.functions[count] = lambda **kw: service.DEFAULT_SYNC_ROWS + 1
                frappe.local.response = frappe._dict()
                job = self.run_endpoint(endpoint, kwargs, logger)["export_job"]
                self.assertNotIn("filecontent", frappe.local.response)
                kept = {"company": "CO-A", "count": count, "build": build, "args": args} if endpoint in BY_COMPANY else args
                self.assertEqual(json.loads(self.db.rows[job]["arguments"]), json.loads(json.dumps(kept)))
                service.run(job)
                self.assertEqual(service.status(job)["status"], "done")
                frappe.local.response = frappe._dict()
                service.download(job)
                self.assertEqual(frappe.local.response.filecontent, b"FILE")

    def test_nothing_chosen_makes_no_file(self):
        self.assertEqual(len(IN_A_DIALOG), 8)
        for endpoint, kwargs, count, build, _args, logger in ENDPOINTS:
            if endpoint not in IN_A_DIALOG:
                continue
            with self.subTest(endpoint=endpoint):
                built = []
                self.functions[count] = lambda **kw: 0
                self.functions[build] = lambda **kw: built.append(kw) or b"FILE"
                frappe.local.response = frappe._dict()
                self.assertEqual(self.run_endpoint(endpoint, kwargs, logger), {"export_empty": 1})
                self.assertEqual((built, self.db.rows), ([], {}))
                self.assertNotIn("filecontent", frappe.local.response)

    def test_a_value_that_is_not_offered_is_refused(self):
        for endpoint, kwargs in (("pearnly_erp_portal.sales.api.api_sales_export", {"params": {"source": "fax"}}),
                                 ("pearnly_erp_portal.purchasing.api.api_purchase_export", {"params": {"status": ["draft", "gone"]}}),
                                 ("pearnly_erp_portal.purchasing.api.api_purchase_export", {"params": {"date_from": "nope"}}),
                                 ("pearnly_erp_portal.inventory.api.api_stock_export", {"qty_op": "like", "qty_value": 1}),
                                 ("pearnly_erp_portal.inventory.api.api_stock_export", {"qty_op": ">"}),  # 只有比较符：出来的会是全部
                                 ("pearnly_cowork.work.api.export", {"board": "B-1", "due": "soon!"})):
            with self.subTest(endpoint=endpoint, kwargs=kwargs), self.assertRaises(frappe.ValidationError):
                self.run_endpoint(endpoint, kwargs, None)

    def test_failure(self):
        for endpoint, kwargs, count, build, _args, logger in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                self.functions[build] = lambda **kw: frappe.throw("broken input")
                self.functions[count] = lambda **kw: 1
                with self.assertRaises(frappe.ValidationError):  # 小的：当场报原因
                    self.run_endpoint(endpoint, kwargs, logger)
                self.functions[count] = lambda **kw: service.DEFAULT_SYNC_ROWS + 1
                job = self.run_endpoint(endpoint, kwargs, logger)["export_job"]
                service.run(job)
                self.assertEqual(service.status(job), {"job": job, "status": "failed", "error": "broken input"})

    def test_no_permission(self):
        for endpoint, kwargs, count, build, _args, logger in ENDPOINTS:
            with self.subTest(endpoint=endpoint):
                built = []
                self.functions[count] = denied
                self.functions[build] = lambda **kw: built.append(kw) or b"FILE"
                frappe.local.response = frappe._dict()
                jobs = dict(self.db.rows)
                with self.assertRaises(frappe.PermissionError):
                    self.run_endpoint(endpoint, kwargs, logger)
                self.assertEqual((built, self.db.rows), ([], jobs))
                self.assertNotIn("filecontent", frappe.local.response)


if __name__ == "__main__":
    unittest.main()
