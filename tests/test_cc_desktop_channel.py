"""CC 桌面版共用机器通道（`pearnly_core.cc_desktop`，ADR-025）的离线检查：

- 纯约定：令牌与设备密钥摘要、心跳账套名单 → 账套行（按文件号 / 路径认一份账套）；
- 登记电脑：新电脑发令牌、再登记只记登录人、本机丢了令牌换一把、签发人失权后自动换、被移除过的只有亲手点才回来；
- 写账队列：谁的活谁的电脑做（录入人登录过 CC 的电脑；同事的电脑不替他写）、同一份账套同时一件（写者锁）、每台同时一件、
  回执口径（成功、等账套不计次数、失败 3 次转人工）、租约过期钉回原来那台（它本机记着写没写过）、迟到的回执照收；
- 按需请求：共享种类够得到的电脑谁先来谁读，结果分块交回、核大小与摘要；
- 机器方法与 Cowork 互不相认：只认 ``pcc_`` 令牌与精确路径，CC 桌面版的路径与服务端那张表一致。
"""
import ast
import base64
from datetime import datetime, timedelta
import hashlib
import importlib
import json
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()

from pearnly_core.cc_desktop import books, contracts, devices, documents, http_auth, jobs, requests  # noqa: E402
from pearnly_core.cc_desktop.wire import ack_rules, link_contracts, queue_contracts, request_contracts, route_contracts, unknown_rules  # noqa: E402

SITE = "testerp.localhost"
KEY_A, KEY_B = "a" * 43, "b" * 43
TAX = "0105551234567"
PATH = r"C:\PearnlyExpress\70EXP\T9NIEX12"
PATH_B = r"C:\PearnlyExpress\70EXP\T9GIZ"
COMPANION = ROOT / "companion/src/companion"


def book_row(path=PATH, uid="vsn:1234/5", writable=True, tax=TAX, branch="00012"):
    return {"code": "T9", "name": "นิภา", "company": "นิภา เอ็กเช้นจ์", "tax_id": tax, "branch": branch, "path": path,
            "root": r"C:\PearnlyExpress\70EXP", "row": 3, "writable": writable, "uid": uid,
            "period_start": "2026-01-01", "period_end": "2026-12-31", "next_end": "2027-12-31",
            "mapping": {"revenue_acc": "41-01-00-00", "ap_acc": "21-01-00-00"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        fake.reset(self.tmp.name)
        fake.STATE.users = {"boss@x": {"enabled": 1}, "staff@x": {"enabled": 1}, "other@x": {"enabled": 1}}
        fake.STATE.hooks["pearnly_cc_desktop"] = {"allowed": ["t.allowed"], "job_changed": ["t.changed"],
                                                  "kinds": ["express_masters"]}
        self.allowed = {"boss@x", "staff@x", "other@x"}
        self.changes = []
        fake.STATE.attrs.update({"t.allowed": lambda user: user in self.allowed,
                                 "t.changed": lambda view: self.changes.append(view)})

    def tearDown(self):
        self.tmp.cleanup()

    def register(self, user, key, **kw):
        frappe.session.user = user
        return devices.register("r1", key, "OFFICE-PC", **kw)

    def context(self, device, issuer):
        return devices.Context(SITE, device, issuer)

    def report(self, context, rows=None, version="1.11.0", payload_version=4):
        books.replace(context.device, [book_row()] if rows is None else rows, devices.now())
        devices.record_report(context, version=version, payload_version=payload_version, full=True)

    def enqueue(self, actor="staff@x", key=None, name="SD-1", payload_version=4):
        key = key or contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        return jobs.enqueue(source_doctype="ERP Sales Document", source_name=name, request_key="erp:" + name,
                            actor=actor, book_key=key, payload={"direction": "sales", "account_set": "X",
                                                                "payload_version": payload_version},
                            payload_version=payload_version, label=name)


class Contracts(unittest.TestCase):
    def test_tokens_and_device_digests(self):
        device = contracts.new_device_name()
        token = contracts.new_token(device)
        self.assertTrue(token.startswith("pcc_" + device + "_"))
        self.assertEqual(contracts.parse_token(token), (device, contracts.token_digest(token)))
        for bad in ("exp_CWEC-1_secret", "pcc_PCD-xyz_secret", "pcc_" + device, token + "@site", ""):
            self.assertIsNone(contracts.parse_token(bad), bad)
        self.assertNotEqual(contracts.device_digest("a.site", KEY_A), contracts.device_digest("b.site", KEY_A))
        with self.assertRaises(contracts.ChannelError):
            contracts.device_key("short")

    def test_any_written_moment_becomes_the_channel_utc_form(self):
        """集成 12-19 真机：CC 上报的 ``…Z`` / ``+07:00`` 与库里不带时区的 UTC 先归一再比（`contracts.utc_naive`）。"""
        from datetime import datetime, timedelta, timezone
        utc = contracts.utc_naive
        base = datetime(2026, 12, 18, 3, 0)
        for value in ("2026-12-18T03:00:00Z", "2026-12-18T03:00:00z", "2026-12-18T10:00:00+07:00", "2026-12-18T03:00:00+00:00",
                      "2026-12-18T03:00:00", "2026-12-18 03:00:00", base, base.replace(tzinfo=timezone.utc),
                      datetime(2026, 12, 18, 10, 0, tzinfo=timezone(timedelta(hours=7)))):
            self.assertEqual(utc(value), base, value)
            self.assertIsNone(utc(value).tzinfo, value)
        self.assertGreater(utc("2026-12-18T10:00:01+07:00"), base)
        for value in (None, "", "  ", "not a time", 12345, "2026-13-40T00:00:00Z"):
            self.assertIsNone(utc(value), value)

    def test_books_from_a_heartbeat(self):
        rows = contracts.books([book_row(), book_row(path=r"\\SRV\S$\T9", uid="VSN:1234/5"),
                                book_row(path=r"C:\X\RO", uid="", writable=False), {"path": ""}])
        self.assertEqual(len(rows), 2)  # 同一个文件号是同一份账套
        first, second = rows
        self.assertEqual((first["tax_id"], first["branch"], first["period_start"], first["writable"]),
                         (TAX, "00012", "2026-01-01", True))
        self.assertEqual(first["book_key"], contracts.book_key("uid:vsn:1234/5"))
        self.assertEqual(second["book_key"], contracts.book_key("path:" + r"c:\x\ro"))
        self.assertIn('"revenue_acc": "41-01-00-00"', first["mapping"])
        self.assertTrue(contracts.same_book({**first, "writable": 1}, first))


class Register(Base):
    def test_a_new_computer_registering_retires_dead_records_only(self):
        # 云端 Express 第二阶段 4.10：从没报过账本、不在线满 7 天的记录在下一次有电脑登记时顺带退役（令牌作废）；报过账本的、
        # 刚登记的不动
        import datetime as dt

        dead = self.register("boss@x", KEY_A)
        kept = self.register("boss@x", "c" * 43)
        self.report(self.context(kept["device"], "boss@x"))
        old = devices.now() - dt.timedelta(days=8)
        for name in (dead["device"], kept["device"]):
            frappe.db.set_value(devices.DEVICE, name, {"issued_at": old, "last_seen_at": old})
        self.assertEqual(devices.dead_devices(devices.now()), [dead["device"]])
        self.register("other@x", KEY_B)
        self.assertTrue(frappe.db.get_value(devices.DEVICE, dead["device"], "retired_at"))
        self.assertEqual(frappe.db.get_value(devices.DEVICE, dead["device"], "retired_by"), devices.AUTO_RETIRER)  # 真用户（"auto" 过不了 User 链接校验）
        self.assertIsNone(frappe.db.get_value(devices.DEVICE, kept["device"], "retired_at"))
        with self.assertRaises(Exception):
            devices.authenticate(dead["token"])
        self.assertEqual(self.register("boss@x", KEY_A)["status"], "removed")   # 回来要人亲手点「连接」（rejoin）
        self.assertEqual(self.register("boss@x", KEY_A, rejoin=True)["status"], "created")

    def test_a_computer_that_reports_no_books_and_is_switched_off_at_night_is_not_a_dead_record(self):
        # 只做 MR.ERP 的电脑本来不报账套；正常关 CC 报离线会清掉最后报到时刻。签发满 7 天也不能当成死记录作废它的令牌
        # （12-27 审查：以前按签发时刻算，下一次有电脑登记它就连不上了）。从没报到过的照旧按签发时刻算
        import datetime as dt

        mrerp = self.register("boss@x", KEY_A)
        never = self.register("boss@x", "c" * 43)
        context = self.context(mrerp["device"], "boss@x")
        self.report(context, rows=[])                                   # 报到过，名单是空的
        devices.record_report(context, version="1.12.77", offline=True)   # 晚上正常关掉
        self.assertIsNone(frappe.db.get_value(devices.DEVICE, mrerp["device"], "last_seen_at"))
        old = devices.now() - dt.timedelta(days=8)
        for name in (mrerp["device"], never["device"]):
            frappe.db.set_value(devices.DEVICE, name, "issued_at", old)
        self.assertEqual(devices.dead_devices(devices.now()), [never["device"]])
        self.register("other@x", KEY_B)
        self.assertIsNone(frappe.db.get_value(devices.DEVICE, mrerp["device"], "retired_at"))
        self.assertEqual(devices.authenticate(mrerp["token"]), context)

    def test_retiring_a_computer_hands_the_operator_jobs_pinned_to_it_to_a_person(self):
        # 网页「···」移除、死记录自动退役：钉在它上面排队的代录件转人工并写明没有能写的电脑（同它自己断开），不然永远排队
        made = self.register("boss@x", KEY_A)
        self.report(self.context(made["device"], "boss@x"))
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        job = jobs.enqueue(source_doctype="ERP Sales Document", source_name="SD-9", request_key="erp-op:SD-9", actor="staff@x",
                           book_key=key, payload={"entry_mode": "operator", "operator": {}, "account_set": "X", "payload_version": 16},
                           payload_version=16, label="SD-9", route_device=made["device"])["job"]
        table = fake.STATE.db.table(documents.JOB)
        self.assertTrue(devices.retire(made["device"], "boss@x", devices.now()))
        self.assertEqual((table[job]["status"], table[job]["reason"], table[job]["route_device"]), ("manual", jobs.NO_WRITER, None))
        self.assertFalse(devices.retire(made["device"], "boss@x", devices.now()))

    def test_new_computer_then_exists_then_rekey(self):
        made = self.register("boss@x", KEY_A)
        self.assertEqual(made["status"], "created")
        device = made["device"]
        self.assertEqual(devices.authenticate(made["token"]), self.context(device, "boss@x"))
        again = self.register("staff@x", KEY_A)
        self.assertEqual(again, {"status": "exists", "device": device})  # 只记登录人，不换令牌
        self.assertEqual(devices.signed_in(device), frozenset({"boss@x", "staff@x"}))
        fresh = self.register("staff@x", KEY_A, rekey=True)
        self.assertEqual(fresh["status"], "created")
        with self.assertRaises(frappe.AuthenticationError):
            devices.authenticate(made["token"])  # 旧令牌作废
        self.assertEqual(devices.authenticate(fresh["token"]).issuer, "staff@x")

    def test_a_lapsed_issuer_is_replaced_by_who_signs_in(self):
        made = self.register("boss@x", KEY_A)
        self.allowed.discard("boss@x")  # 签发人没了权限：令牌不再认
        with self.assertRaises(frappe.AuthenticationError):
            devices.authenticate(made["token"])
        again = self.register("staff@x", KEY_A)
        self.assertEqual(again["status"], "created")
        self.assertEqual(devices.authenticate(again["token"]).issuer, "staff@x")

    def test_not_allowed_and_removed(self):
        self.allowed.clear()
        with self.assertRaises(frappe.PermissionError):
            self.register("boss@x", KEY_A)
        self.allowed.add("boss@x")
        made = self.register("boss@x", KEY_A)
        frappe.db.set_value(documents.DEVICE, made["device"], "retired_at", devices.now())
        self.assertEqual(self.register("boss@x", KEY_A)["status"], "removed")
        back = self.register("boss@x", KEY_A, rejoin=True)
        self.assertEqual(back["status"], "created")
        self.assertNotEqual(back["device"], made["device"])


class Leave(Base):
    def test_a_computer_that_leaves_takes_its_books_with_it(self):
        # 10-23：断开后名单还留着，产品照它挑账套（只有这台离线电脑够得到）、建公司
        made = self.register("staff@x", KEY_A)
        context = self.context(made["device"], "staff@x")
        self.report(context)
        self.assertEqual(len(books.readable(made["device"])), 1)
        self.assertEqual(devices.leave(context), {"status": "left"})
        self.assertEqual(books.readable(made["device"]), {})
        self.assertIsNone(frappe.db.get_value(documents.DEVICE, made["device"], "token_digest"))


class Queue(Base):
    def setUp(self):
        super().setUp()
        office = self.register("staff@x", KEY_A)
        self.office = self.context(office["device"], "staff@x")
        self.report(self.office)

    def lease(self, context):
        return jobs.lease(context, {"max": 1, "agent_id": "c", "index_pending": []})

    def ack(self, context, log_id, **kw):
        body = {"log_id": log_id, "result": "success", "express_docnum": "IV691023-001", "error": None,
                "agent_id": "c", "meta": {"verify": {"state": "ok"}}}
        body.update(kw)
        return jobs.acknowledge(context, body)

    def test_written_by_the_computer_the_actor_signed_in_on(self):
        job = self.enqueue()
        self.assertEqual(self.changes[-1]["status"], "queued")
        leased = self.lease(self.office)["jobs"]
        self.assertEqual(len(leased), 1)
        self.assertEqual(leased[0]["log_id"], job["job"])
        self.assertEqual(leased[0]["payload"]["account_dir"], PATH)  # 位置换成领取这台的写法
        self.assertTrue(leased[0]["attended"])
        # 每台同时一件：手上这件没回报又来领，说明这件丢在电脑手里（CC 被结束 / 重启），重发的还是同一件（ADR-021 11-02 修订）
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job["job"]])
        reply = self.ack(self.office, job["job"])
        self.assertEqual(reply, {"ok": True, "status": "success", "express_docnum": "IV691023-001"})
        self.assertEqual((self.changes[-1]["status"], self.changes[-1]["docnum"], self.changes[-1]["verify_state"]),
                         ("success", "IV691023-001", "ok"))
        self.assertEqual(self.ack(self.office, job["job"]), {"ok": True, "status": "success", "idempotent": True})

    def test_a_job_always_leaves_with_this_computers_account_set_and_only_to_a_computer_that_reaches_it(self):
        # 写账必须带账套（12-02，docs/work/2026-12-02-write-needs-ledger-评估.md）：CC 桌面版对没带 account_set 的写账件一律拒写，
        # 服务端靠三层保证交出的件都带：可达行 path 非空（test_books_from_a_heartbeat）、只交给够得到的电脑、交出前换成这台的写法
        other = contracts.book_key(contracts.book_identity(PATH_B, "vsn:9999/9"))
        self.enqueue(key=other, name="SD-B")   # 先排：够得到的过滤失效时领到的就是它
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        job = jobs.enqueue(source_doctype="ERP Sales Document", source_name="SD-0", request_key="erp:SD-0",
                           actor="staff@x", book_key=key, payload={"direction": "sales", "account_set": "",
                                                                   "payload_version": 4},
                           payload_version=4, label="SD-0")
        leased = self.lease(self.office)["jobs"]
        self.assertEqual([item["log_id"] for item in leased], [job["job"]])   # 这台没报 PATH_B：那本的件不交给它
        self.assertTrue(leased[0]["payload"]["account_set"])
        self.assertEqual(leased[0]["payload"]["account_dir"], PATH)

    def test_a_pack_line_leaves_as_pieces_for_an_older_desktop_and_as_printed_for_a_newer_one(self):
        # D-45（12-23）：先由旧版电脑领、退回后由新版电脑领，两次各按各的版本交；存着的那份始终没变
        line = {"name": "Tea", "code": "P1", "qty": "2.00", "unit": "โหล", "unit_price": "120.00", "amount": "240.00",
                "item_mode": "stock_sale", "factor": "12"}
        payload = {"direction": "sales", "account_set": "X", "payload_version": 7, "items": [{**line, "base_unit": "ชน"}]}
        self.report(self.office, version="1.12.49", payload_version=26)
        job = jobs.enqueue(source_doctype="ERP Sales Document", source_name="SD-1", request_key="erp:SD-1", actor="staff@x",
                           book_key=contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5")), payload=payload,
                           payload_version=7, label="SD-1")
        stored = frappe.db.get_value(documents.JOB, job["job"], "payload")
        old = self.lease(self.office)["jobs"][0]["payload"]["items"]
        self.assertEqual(old, [{"name": "Tea", "code": "P1", "qty": "24", "unit": "ชน", "unit_price": "10.0000", "amount": "240.00",
                                "item_mode": "stock_sale"}])
        self.assertEqual(self.lease(self.office)["jobs"][0]["payload"]["items"], old)  # 丢了重发的还是同一份
        self.ack(self.office, job["job"], result="failed", express_docnum=None, error="boom")
        self.assertEqual(frappe.db.get_value(documents.JOB, job["job"], "status"), "queued")
        newer = self.context(self.register("staff@x", KEY_B)["device"], "staff@x")
        self.report(newer, version="1.12.64", payload_version=28)
        self.assertEqual(self.lease(newer)["jobs"][0]["payload"]["items"], [line])
        self.assertEqual(frappe.db.get_value(documents.JOB, job["job"], "payload"), stored)

    def test_a_pack_receipt_leaves_as_pieces_for_an_older_desktop_only(self):
        # D-49（12-23）：ERP 入库单走同一道交单闸，成本换成每个的；存着的不动
        row = {"code": "P1", "name": "Tea", "qty": "2", "unit": "โหล", "loccod": "01", "factor": "12", "unit_cost": "120"}
        payload = {"direction": "stock", "doctype": "JU", "account_set": "X", "payload_version": 7, "items": [{**row, "base_unit": "ชน"}]}
        for name, version, sent in (("SE-1", 26, {"code": "P1", "name": "Tea", "qty": "24", "unit": "ชน", "loccod": "01", "unit_cost": "10"}),
                                    ("SE-2", 28, row)):
            self.report(self.office, version="1.12.49", payload_version=version)
            job = jobs.enqueue(source_doctype="ERP Stock Entry", source_name=name, request_key="erp:" + name, actor="staff@x",
                               book_key=contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5")), payload=payload,
                               payload_version=7, label=name)
            stored = frappe.db.get_value(documents.JOB, job["job"], "payload")
            self.assertEqual(self.lease(self.office)["jobs"][0]["payload"]["items"], [sent])
            self.assertEqual(frappe.db.get_value(documents.JOB, job["job"], "payload"), stored)
            self.ack(self.office, job["job"])

    def test_a_job_the_product_no_longer_wants_is_cancelled_instead_of_leased(self):
        """领单前兜底（11-13 作废单）：产品声明了 ``still_wanted`` 且说这件不要了（来源单据已作废）——不交给电脑，撤掉、原因 voided，
        产品收到状态；没声明的站点照旧领。"""
        fake.STATE.hooks["pearnly_cc_desktop"]["still_wanted"] = ["t.wanted"]
        fake.STATE.attrs["t.wanted"] = lambda view: view["source_name"] != "SD-VOID"
        gone = self.enqueue(name="SD-VOID")
        self.assertEqual(self.lease(self.office)["jobs"], [])
        self.assertEqual((self.changes[-1]["job"], self.changes[-1]["status"], self.changes[-1]["reason"]),
                         (gone["job"], "cancelled", "voided"))
        kept = self.enqueue(name="SD-2")
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [kept["job"]])

    def test_the_codes_each_line_used_reach_the_product(self):
        job = self.enqueue()
        self.lease(self.office)
        self.ack(self.office, job["job"], line_modes=[
            {"seq": 1, "name": "น้ำแข็ง", "mode": "stock_item", "stkcod": "ST-0099 ", "created": True},
            {"seq": 2, "name": "ค่าขนส่ง", "mode": "direct_account", "stkcod": ""}])
        self.assertEqual(self.changes[-1]["line_codes"], [{"seq": 1, "name": "น้ำแข็ง", "code": "ST-0099"}])

    def test_the_masters_an_operator_job_made_reach_the_product_as_written_codes(self):
        """代录回执只在 meta.operator.masters 里报随单新建的客户 / 存货（11-16 验收：代录新建客户 เ001 写成 IV0000030，ERP 客户的
        码一直空）：作业视图照它给出对方码与 {name, code}（没有序号）；直写回执顶层有的照旧以顶层为准。已发出的 1.12.21 就是这个形状。"""
        job = self.enqueue()
        self.lease(self.office)
        masters = [{"kind": "party", "code": "เ001"}, {"kind": "item", "code": "ST-0100", "name": "น้ำแข็ง"},
                   {"kind": "repaired", "code": "X"}]
        self.ack(self.office, job["job"], meta={"operator": {"masters": masters}})
        self.assertEqual((self.changes[-1]["party_code"], self.changes[-1]["line_codes"]),
                         ("เ001", [{"name": "น้ำแข็ง", "code": "ST-0100"}]))
        direct = self.enqueue(name="SD-2")
        self.lease(self.office)
        self.ack(self.office, direct["job"], meta={"party_code": "C-9", "operator": {"masters": masters}})
        self.assertEqual(self.changes[-1]["party_code"], "C-9")

    def test_a_receipts_balances_reach_the_product_and_other_jobs_carry_none(self):
        """收款单 RE（载荷 20，11-11）：电脑回执 meta.receipt 原样带到产品的作业视图；别的单是空字典。"""
        receipt = {"docnum": "RE2403080", "invoices": [{"docnum": "IVP42400239", "remaining_after": "0.00"}]}
        job = self.enqueue()
        self.lease(self.office)
        self.ack(self.office, job["job"], express_docnum="RE2403080",
                 meta={"verify": {"state": "ok"}, "doc_type": "receipt", "receipt": receipt})
        self.assertEqual(self.changes[-1]["receipt"], receipt)
        self.assertEqual(jobs.find_by_name(job["job"])["receipt"], receipt)
        self.assertEqual(jobs.view({"name": "x", "meta_json": '{"receipt": "bad"}'})["receipt"], {})
        self.assertEqual(jobs.view({"name": "x"})["receipt"], {})

    def test_a_colleagues_computer_never_writes_my_job(self):
        other = self.register("other@x", KEY_B)
        colleague = self.context(other["device"], "other@x")
        self.report(colleague)
        self.enqueue(actor="staff@x")
        self.assertEqual(self.lease(colleague)["jobs"], [])  # staff 没在这台登录过 CC
        self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
        self.assertEqual(jobs.writers("boss@x", self.changes[-1]["book_key"])["state"], "missing")

    def stand_in(self, may=lambda user, view: True):
        fake.STATE.hooks["pearnly_cc_desktop"]["stand_in"] = ["t.stand_in"]
        fake.STATE.attrs["t.stand_in"] = may

    def test_a_colleagues_computer_stands_in_when_the_submitter_has_none_online_and_records_who(self):
        # 用户 11-17 定稿（两产品同一条）：提交人 boss 没有在线的电脑 → staff 那台领单时替他写，写账件上提交人仍是 boss、记下替写的 staff
        job = self.enqueue(actor="boss@x")
        self.assertEqual(self.lease(self.office)["jobs"], [])  # 产品没声明替写：照旧只写本人的
        self.stand_in(lambda user, view: user == "staff@x" and view["source_name"] == "SD-1")
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job["job"]])
        row = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((row["actor"], row["writer"], row["lease_device"], row["fence"]),
                         ("boss@x", "staff@x", self.office.device, 1))
        self.assertEqual(self.changes[-1]["actor"], "boss@x")

    def test_no_stand_in_while_the_submitters_own_computer_is_online_or_for_a_folder_task_or_without_a_right(self):
        self.stand_in()
        mine = self.register("boss@x", KEY_B)
        boss = self.context(mine["device"], "boss@x")
        self.report(boss)
        job = self.enqueue(actor="boss@x")
        self.assertEqual(self.lease(self.office)["jobs"], [])  # 他自己的电脑在线、够得到：让它写
        self.offline(boss)
        self.stand_in(lambda user, view: False)  # 这台上的人对这家公司没有权限
        self.assertEqual(self.lease(self.office)["jobs"], [])
        self.stand_in()
        fake.STATE.db.table(documents.JOB)[job["job"]]["route_device"] = boss.device  # 定时任务钉在他那台上：不替
        self.assertEqual(self.lease(self.office)["jobs"], [])
        fake.STATE.db.table(documents.JOB)[job["job"]]["route_device"] = None
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job["job"]])

    def test_jobs_queued_before_the_switch_wait_for_their_submitter_and_do_not_block_newer_ones(self):
        # 旧件闸（主会话 11-17）：配了切换时刻（UTC），之前排的件不由别人的电脑写；它排在这本账套最前面也不挡后面的新件。
        # 库里的排队时刻是站点时区（Asia/Bangkok，比 UTC 早 7 小时）
        self.stand_in()
        old = self.enqueue(actor="boss@x", name="SD-OLD")
        new = self.enqueue(actor="boss@x", name="SD-NEW")
        table = fake.STATE.db.table(documents.JOB)
        table[old["job"]]["creation"] = datetime(2026, 11, 19, 9, 59)   # 站点时区 = 02:59 UTC
        table[new["job"]]["creation"] = datetime(2026, 11, 19, 10, 1)   # 站点时区 = 03:01 UTC
        frappe.conf["pearnly_writer_rule_since"] = "2026-11-19T03:00:00Z"
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [new["job"]])
        self.ack(self.office, new["job"])
        self.assertEqual(self.lease(self.office)["jobs"], [])  # 旧件只等 boss 自己的电脑
        frappe.conf["pearnly_writer_rule_since"] = "not a time"  # 配了却读不出：一件都不替
        self.assertEqual(self.lease(self.office)["jobs"], [])
        del frappe.conf["pearnly_writer_rule_since"]  # 用户看过统计定了「旧件也写」：删掉这项即放开
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [old["job"]])

    def test_a_colleagues_online_computer_that_may_stand_in_counts_as_a_writer(self):
        # 用户 11-17 定稿（两产品同一条）：boss 的电脑关着，同事 staff 的电脑在线、够得到这本、staff 能替他写（产品判）→ 推了就写；
        # 产品不认 staff（eligible 不给 / 为假）→ 只算 boss 自己的，电脑离线、排队。不再有「你的电脑离线」（not_yours）
        mine = self.register("boss@x", KEY_B)
        boss = self.context(mine["device"], "boss@x")
        self.report(boss)
        self.enqueue(actor="boss@x")
        book = self.changes[-1]["book_key"]
        self.assertEqual(jobs.writers("boss@x", book)["state"], "ok")
        self.offline(boss)
        self.assertEqual(jobs.writers("boss@x", book)["state"], "offline")
        self.assertEqual(jobs.writers("boss@x", book, eligible=lambda user: True)["state"], "ok")
        self.assertEqual(jobs.writers("boss@x", book, eligible=lambda user: False)["state"], "offline")
        self.offline(self.office)  # 谁的电脑都不在线：离线，谁先上线谁写
        self.assertEqual(jobs.writers("boss@x", book, eligible=lambda user: True)["state"], "offline")

    def test_the_computers_a_job_waits_for_are_the_owners_offline_ones(self):
        # 代录排着等电脑时页面写「等待电脑 · 名称」（A 线 11-12）：在等的是 boss 自己够得到这本、此刻不在线的电脑；同事的不算
        mine = self.register("boss@x", KEY_B)
        boss = self.context(mine["device"], "boss@x")
        self.report(boss)
        self.enqueue(actor="boss@x")
        book = self.changes[-1]["book_key"]
        self.assertEqual(jobs.waiting_on("boss@x", [book]), [])  # 在线：不在等
        self.offline(boss)
        self.assertEqual(jobs.waiting_on("boss@x", [book]), [devices.label(mine["device"])])
        self.assertEqual(jobs.waiting_on("staff@x", [book]), [])  # staff 的电脑在线
        self.assertEqual(jobs.waiting_on("nobody@x", [book]), [])

    def test_a_job_nobody_can_write_does_not_hold_up_the_book(self):
        # 验收 10-25：排在最前的单录入人名下没有电脑（Administrator），同一份账套后面 staff 的单原来一直领不到
        self.enqueue(actor="boss@x", name="SD-1")
        mine = self.enqueue(actor="staff@x", name="SD-2")
        leased = self.lease(self.office)["jobs"]
        self.assertEqual([job["log_id"] for job in leased], [mine["job"]])
        self.assertEqual(jobs.writers("boss@x", self.changes[-1]["book_key"])["state"], "missing")

    def test_one_job_per_account_set_at_a_time(self):
        self.register("staff@x", KEY_B)  # 第二台也是 staff 的
        second = self.register("staff@x", KEY_B)
        pc2 = self.context(second["device"], "staff@x")
        self.report(pc2)
        self.enqueue(name="SD-1")
        self.enqueue(name="SD-2")
        self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
        self.assertEqual(self.lease(pc2)["jobs"], [])  # 同一份账套正在写：等它写完

    def test_the_heartbeat_records_whether_the_index_tool_runs(self):
        devices.record_report(self.office, runner="broken")
        self.assertEqual(frappe.db.get_value(documents.DEVICE, self.office.device, "reindex_runner"), "broken")
        devices.record_report(self.office, runner="whatever")  # 不认的值不写
        self.assertEqual(frappe.db.get_value(documents.DEVICE, self.office.device, "reindex_runner"), "broken")

    def test_the_heartbeat_records_why_an_update_is_on_hold_and_clears_it(self):
        read = lambda: frappe.db.get_value(documents.DEVICE, self.office.device, "update_hold") or ""  # noqa: E731
        devices.record_report(self.office, hold="1.12.50:account_busy")
        devices.record_report(self.office)                       # 旧版不报：保留
        devices.record_report(self.office, hold="D:/BOOK")       # 认不出：不动
        self.assertEqual(read(), "1.12.50:account_busy")
        devices.record_report(self.office, hold="")
        self.assertEqual(read(), "")

    def test_a_missing_index_tool_goes_to_a_person(self):
        job = self.enqueue()
        self.lease(self.office)
        reply = self.ack(self.office, job["job"], result="failed", express_docnum=None,
                         error="[REINDEX_UNAVAILABLE] runner missing")
        self.assertEqual(reply["status"], "manual")

    def test_failures_waiting_and_manual(self):
        job = self.enqueue()
        self.lease(self.office)
        waiting = self.ack(self.office, job["job"], result="failed", express_docnum=None,
                           error="[ACCOUNT_WRITER_BUSY] busy", outcome="waiting_lock")
        self.assertEqual(waiting["status"], "pending")
        self.assertEqual(jobs.find_by_name(job["job"])["attempt"], 0)  # 等账套不计次数
        fake.STATE.db.table(documents.JOB)[job["job"]]["lease_expires_at"] = devices.now() - timedelta(seconds=1)  # 歇够了
        for _ in range(3):
            self.lease(self.office)
            reply = self.ack(self.office, job["job"], result="failed", express_docnum=None, error="boom")
        self.assertEqual(reply["status"], "manual")
        self.assertEqual(self.changes[-1]["status"], "manual")
        jobs.retry(job["job"])
        self.assertEqual(jobs.find_by_name(job["job"])["status"], "queued")

    def test_a_half_document_finished_by_a_person_is_reported_late_as_written_once(self):
        """代录 held（11-14）：这件按「未完成 + 半截单号」收过回执；人在 Express 里答完框、单存完，同一台电脑用同一件补报
        「已写入 + 那个单号」→ 记成已写入。别的单号、别的电脑、已经再派出去的都不收。"""
        job = self.enqueue()
        self.lease(self.office)
        held = {"operator": {"partial": {"docnum": "IV0000045", "missing": ["total"]}, "held": {"computer": "PC2"}}}
        reply = self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="needs_review",
                         error="[OPERATOR_PARTIAL_SAVED] partial_saved", meta=held)
        self.assertEqual(reply["status"], "manual")
        with self.assertRaises(frappe.AuthenticationError):
            self.ack(self.office, job["job"], express_docnum="IV0000046")  # 不是记下的半截单号
        other = self.register("other@x", KEY_B)
        with self.assertRaises(frappe.AuthenticationError):
            self.ack(self.context(other["device"], "other@x"), job["job"], express_docnum="IV0000045")  # 别的电脑
        late = self.ack(self.office, job["job"], express_docnum="IV0000045")
        self.assertEqual(late["status"], "success")
        self.assertEqual((self.changes[-1]["status"], self.changes[-1]["docnum"]), ("success", "IV0000045"))
        self.assertEqual(self.ack(self.office, job["job"], express_docnum="IV0000045")["idempotent"], True)

    def test_a_manual_job_without_a_half_document_takes_no_late_receipt(self):
        job = self.enqueue()
        self.lease(self.office)
        self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="needs_review", error="x")
        with self.assertRaises(frappe.AuthenticationError):
            self.ack(self.office, job["job"], express_docnum="IV691023-001")

    def test_express_open_keeps_the_reason_and_rests_the_book_while_other_books_go_on(self):
        # 11-12：Express 开着这本账套。以前原因清空、放回即可再领——电脑连着领同一张，别的账套的单领不到，界面看不出在等什么
        other = contracts.book_key(contracts.book_identity(PATH_B, "vsn:9999/1"))
        self.report(self.office, rows=[book_row(), book_row(path=PATH_B, uid="vsn:9999/1")])
        job = self.enqueue(name="SD-1")
        later = self.enqueue(name="SD-2")
        self.lease(self.office)
        waiting = self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                           error="[ACCOUNT_BUSY_LOCKED] the account set is open in Express")
        self.assertEqual(waiting["status"], "pending")
        found = jobs.find_by_name(job["job"])
        self.assertEqual((found["status"], found["reason"], found["attempt"]), ("queued", ack_rules.EXPRESS_OPEN, 0))
        self.assertEqual(self.changes[-1]["reason"], ack_rules.EXPRESS_OPEN)   # 产品收到的状态带着原因
        self.assertEqual(self.lease(self.office)["jobs"], [])                  # 歇着：这张不派，同一本后面的 SD-2 也不派
        elsewhere = self.enqueue(name="SD-9", key=other)
        self.assertEqual([row["log_id"] for row in self.lease(self.office)["jobs"]], [elsewhere["job"]])  # 别的账套照常领
        self.ack(self.office, elsewhere["job"])
        row = fake.STATE.db.table(documents.JOB)[job["job"]]
        row["lease_expires_at"] = devices.now() - timedelta(seconds=1)         # 歇够了
        self.assertEqual([row["log_id"] for row in self.lease(self.office)["jobs"]], [job["job"]])
        self.ack(self.office, job["job"])
        self.assertEqual(jobs.find_by_name(job["job"])["reason"], "")          # 写成后原因清掉
        self.assertEqual([row["log_id"] for row in self.lease(self.office)["jobs"]], [later["job"]])

    def test_another_computer_writing_or_book_unreachable_rests_the_book_like_express_open(self):
        # 11-25 两台电脑实测：别的电脑锁着这本（PEARNLY.LCK）时，回「等账套」后不歇，CC 处理过一件就立刻再领，45 秒派 31 次、
        # fence 白涨。现在与 Express 开着同一套歇法；只有 Express 开着才显示「在等 Express 关闭」
        for code in (ack_rules.WRITER_BUSY, ack_rules.UNREACHABLE):
            with self.subTest(code=code):
                job = self.enqueue(name=f"SD-{code}")
                self.lease(self.office)
                self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                         error=f"[{code}] retry later")
                found = jobs.find_by_name(job["job"])
                self.assertEqual((found["status"], found["reason"], found["attempt"]), ("queued", code, 0))
                fence = fake.STATE.db.table(documents.JOB)[job["job"]]["fence"]
                for _ in range(30):                                            # 歇着时来领多少次都不派、fence 不涨
                    self.assertEqual(self.lease(self.office)["jobs"], [])
                self.assertEqual(fake.STATE.db.table(documents.JOB)[job["job"]]["fence"], fence)
                self.assertFalse(jobs.express_wait(job["job"])["waiting"])      # 不说成 Express 开着
                fake.STATE.db.table(documents.JOB)[job["job"]]["lease_expires_at"] = devices.now() - timedelta(seconds=1)
                self.assertEqual([row["log_id"] for row in self.lease(self.office)["jobs"]], [job["job"]])  # 歇够了马上接上
                self.assertEqual(fake.STATE.db.table(documents.JOB)[job["job"]]["fence"], fence + 1)
                self.ack(self.office, job["job"])
                self.assertEqual(jobs.find_by_name(job["job"])["reason"], "")

    def test_waiting_codes_outside_the_rest_list_go_back_at_once(self):
        # 文件号对不上：那台电脑的可达行另行处理、单子马上交给别的电脑；代录的等待按代录自己的节奏——都不歇整本
        for error in ("[ERR_ACCOUNT_UID_MISMATCH] the account set on this computer is not the registered one",
                      "[OPERATOR_USER_ACTIVE] someone is using this computer"):
            with self.subTest(error=error):
                job = self.enqueue(name=f"SD-{error[1:8]}")
                self.lease(self.office)
                self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="waiting_lock", error=error)
                self.assertEqual(jobs.find_by_name(job["job"])["reason"], "")
                self.assertIsNone(fake.STATE.db.table(documents.JOB)[job["job"]]["lease_expires_at"])
                fake.STATE.db.table(documents.JOB)[job["job"]]["status"] = "cancelled"

    def test_every_document_behind_the_one_a_person_must_finish_says_which_one_it_waits_for(self):
        # D-16（12-22 真机）：一张停在半路、Express 留着等人，后面的单一直排队、没有说明。只派排头那件去问，后面几件自己从不回报
        head, behind = self.enqueue(name="SD-1"), self.enqueue(name="SD-2")
        names = [head["job"], behind["job"], "NOPE"]
        self.assertEqual(jobs.held_by_many(names), {})
        busy = lambda meta: self.ack(self.office, head["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                                     error="[ACCOUNT_BUSY_LOCKED] Express has this account set open", meta=meta)
        self.lease(self.office)
        busy({"operator": {"batch": "b1", "held": {"computer": "PC-1", "doc": "P:PI-9"}}})
        now, both = devices.now(), {head["job"]: "P:PI-9", behind["job"]: "P:PI-9"}
        self.assertEqual(jobs.held_by_many(names, now), both)
        self.assertEqual(jobs.held_by_many(names, now + timedelta(seconds=ack_rules.EXPRESS_OPEN_SHOWN_SECONDS + 1)), {})
        fake.STATE.db.table(documents.JOB)[head["job"]]["lease_expires_at"] = now - timedelta(seconds=1)
        self.lease(self.office)
        self.assertEqual(jobs.held_by_many(names), both)   # 排头又去问一次的那一两秒不来回变
        busy({})                                           # 旧版 CC、人自己开着 Express：说不出是哪张
        self.assertEqual(jobs.held_by_many(names), {head["job"]: "", behind["job"]: ""})
        fake.STATE.db.table(documents.JOB)[head["job"]]["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.lease(self.office)
        self.ack(self.office, head["job"])
        self.assertEqual((jobs.held_by_many(names), jobs.held_by_many([])), ({}, {}))

    def test_a_half_entered_document_that_waits_for_the_book_still_explains_the_queue_behind_it(self):
        # 录到一半又在等账套的排头，原因记的是「结果不明」：后面排着的照样要说清在等什么、等哪张
        head, behind = self.enqueue(name="SD-1"), self.enqueue(name="SD-2")
        names = [head["job"], behind["job"]]
        for meta, holder in (({"operator": {"batch": "b1", "maybe_written": True, "held": {"computer": "PC-1", "doc": "P:PI-9"}}}, "P:PI-9"),
                             ({"operator": {"batch": "b1", "maybe_written": True}}, "")):
            with self.subTest(holder=holder):
                fake.STATE.db.table(documents.JOB)[head["job"]]["lease_expires_at"] = None
                self.lease(self.office)
                self.ack(self.office, head["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                         error="[ACCOUNT_BUSY_LOCKED] Express has this account set open", meta=meta)
                self.assertEqual(jobs.find_by_name(head["job"])["reason"], jobs.LOST)
                self.assertEqual(jobs.held_by_many(names), {name: holder for name in names})
        fake.STATE.db.table(documents.JOB)[head["job"]]["lease_expires_at"] = None
        self.lease(self.office)
        self.ack(self.office, head["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                 error="[ACCOUNT_WRITER_BUSY] another computer is writing", meta={"operator": {"maybe_written": True}})
        self.assertEqual(jobs.held_by_many(names), {})   # 等的不是 Express

    def test_waiting_for_express_is_readable_per_job_and_per_book_and_expires(self):
        # 给各产品显示「Express 正在使用此账套…」：读的时候算，不另存；电脑不再回报 90 秒后不再说在等 Express
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        job = self.enqueue(name="SD-1")
        other = self.enqueue(name="SD-2")
        self.assertEqual(jobs.express_wait(job["job"]), {"waiting": False, "since": None})
        self.assertEqual(jobs.book_express_wait(key), {"waiting": False, "since": None})
        self.lease(self.office)
        self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                 error="[ACCOUNT_BUSY_LOCKED] the account set is open in Express")
        now = devices.now()
        state = jobs.express_wait(job["job"], now)
        self.assertTrue(state["waiting"] and state["since"].endswith("Z"))
        self.assertEqual(list(jobs.express_wait_many([job["job"], other["job"], "NOPE"], now)), [job["job"]])
        self.assertTrue(jobs.book_express_wait(key, now)["waiting"])
        shown = timedelta(seconds=ack_rules.EXPRESS_OPEN_SHOWN_SECONDS)
        self.assertTrue(jobs.express_wait(job["job"], now + shown - timedelta(seconds=2))["waiting"])
        self.assertEqual(jobs.express_wait(job["job"], now + shown + timedelta(seconds=1)),
                         {"waiting": False, "since": None})                    # 过期：回到普通的排队中
        self.assertFalse(jobs.book_express_wait(key, now + shown + timedelta(seconds=1))["waiting"])
        fake.STATE.db.table(documents.JOB)[job["job"]]["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.lease(self.office)                                                 # 被领走：不再是排队中
        self.assertFalse(jobs.express_wait(job["job"])["waiting"])
        self.ack(self.office, job["job"])
        self.assertFalse(jobs.book_express_wait(key)["waiting"])                # 写成：清掉
        self.assertEqual(jobs.express_wait_many([]), {})
        self.assertEqual(jobs.book_express_wait(""), {"waiting": False, "since": None})

    def test_other_waits_keep_no_reason_and_are_handed_out_again_at_once(self):
        # 不在歇的那一类里的等待（代录自己的等待）：不留原因、马上再派（别的电脑在写 / 够不到见上面那条，11-25 起歇）
        job = self.enqueue()
        self.lease(self.office)
        self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                 error="[OPERATOR_USER_ACTIVE] someone is using this computer")
        self.assertEqual(jobs.find_by_name(job["job"])["reason"], "")
        self.assertEqual(len(self.lease(self.office)["jobs"]), 1)

    def offline(self, context):
        """这台电脑不再来报到（CC 被结束、关机）：最后报到时间推到在线时限之前。"""
        fake.STATE.db.table(documents.DEVICE)[context.device]["last_seen_at"] = \
            devices.now() - timedelta(seconds=contracts.ONLINE_SECONDS + 60)

    def test_an_expired_lease_comes_back_only_to_the_same_computer(self):
        other = self.register("staff@x", KEY_B)
        pc2 = self.context(other["device"], "staff@x")
        self.report(pc2)
        job = self.enqueue()
        self.lease(self.office)
        row = fake.STATE.db.table(documents.JOB)[job["job"]]
        row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.offline(self.office)
        self.assertEqual(self.lease(pc2)["jobs"], [])  # 收回后钉在原来那台：结果不明，不交给别的电脑
        self.assertEqual(jobs.find_by_name(job["job"])["reason"], jobs.LOST)
        again = self.lease(self.office)["jobs"]
        self.assertEqual(again[0]["log_id"], job["job"])  # 同一个编号：它本机记着写过没有
        # 迟到的回执（收回之后才回报）也照收
        row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.offline(self.office)
        self.lease(pc2)
        self.assertEqual(self.ack(self.office, job["job"])["status"], "success")

    HALF = {"operator": {"batch": "b1", "maybe_written": True}}
    NETWORK = {"result": "failed", "express_docnum": None, "outcome": "waiting_lock", "error": "[OPERATOR_NETWORK_DOWN] network_down"}

    # ── 代录录进了另一本（12-29 D-252）──

    def operate(self, name, path, uid, key=""):
        """同一个代录任务（批次号 T1）里交给 ``path`` 那本的一张。"""
        request = "erp:" + name + key
        key = contracts.book_key(contracts.book_identity(path, uid))
        made = jobs.enqueue(source_doctype="ERP Purchase Document", source_name=name, request_key=request, actor="staff@x", book_key=key,
                                 payload={"entry_mode": "operator", "account_set": "X", "payload_version": 16,
                                          "operator": {"batch": {"id": "T1", "index": 1, "total": 3, "doc": name}}},
                                 payload_version=16, label=name)["job"]
        self.made = getattr(self, "made", 0) + 1
        fake.STATE.db.table(documents.JOB)[made]["creation"] = devices.now() - timedelta(minutes=60 - self.made)   # 替身不记建立时间
        return key, made

    def two_books(self, version, payload=31):
        self.logged = []
        patcher = mock.patch.object(frappe, "log_error", lambda **how: self.logged.append(how["title"]), create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.report(self.office, rows=[book_row(), book_row(path=PATH_B, uid="vsn:9999/9")], version=version, payload_version=payload)

    def test_a_document_operated_into_the_other_account_set_is_not_a_success(self):
        """真机：停止、换账套、继续，后两张录进了第一本，两端都报成功。"""
        self.two_books("1.12.79")
        _key, first = self.operate("PI-1", PATH, "vsn:1234/5")
        self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
        self.assertEqual(self.ack(self.office, first, meta={"operator": {"batch": "T1", "account_dir": PATH}})["status"], "success")
        self.assertEqual(jobs.find_by_name(first)["status"], "success")
        # 换到第二本：录对的照记成功；录进第一本的、说不出录进哪本的、写法认不出的，都不记
        for name, wrote, status in (("PI-2", PATH_B, "success"), ("PI-3", PATH, "manual"), ("PI-4", None, "manual"), ("PI-5", r"Q:\elsewhere", "manual")):
            with self.subTest(name=name):
                _key, job = self.operate(name, PATH_B, "vsn:9999/9")
                self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job])
                meta = {"operator": {"batch": "T1", **({"account_dir": wrote} if wrote else {})}}
                self.assertEqual(self.ack(self.office, job, express_docnum="HP0000334", meta=meta)["status"], "success")   # 电脑那边照常收尾，不重录
                found = jobs.find_by_name(job)
                self.assertEqual(found["status"], status)
                if status == "manual":
                    self.assertEqual((found["reason"], found["docnum"], found["outlet"]), (jobs.LOST, "", unknown_rules.ASK))   # 问人，不再交给电脑
                    self.ack(self.office, job, express_docnum="HP0000334", meta=meta)                                          # 回执重发：还是它
                    self.assertEqual(jobs.find_by_name(job)["status"], "manual")
                    self.assertEqual(self.lease(self.office)["jobs"], [])
                    kept = json.loads(fake.STATE.db.table(documents.JOB)[job]["meta_json"])
                    self.assertEqual(kept["wrote_elsewhere"], {"book": wrote or "", "docnum": "HP0000334", "absent": wrote == PATH})

    def test_a_person_who_said_it_was_not_entered_is_not_overruled_by_the_other_account_set(self):
        self.two_books("1.12.79")
        _key, job = self.operate("PI-3", PATH_B, "vsn:9999/9")
        self.lease(self.office)
        meta = {"operator": {"batch": "T1", "account_dir": PATH}}
        self.ack(self.office, job, meta=meta)
        jobs.resolve(job, False)
        before = jobs.find_by_name(job)["status"]
        self.ack(self.office, job, meta=meta)
        self.assertEqual((jobs.find_by_name(job)["status"], jobs.find_by_name(job)["docnum"]), (before, ""))

    def test_an_older_cc_that_stays_on_the_first_account_set_is_not_given_the_next_one(self):
        """1.12.49 按批次号沿用第一本的 Express：换到第二本的不派给它，请人更新；没换过的、直写的照派。更新后同一张再交就录。"""
        # 退回包：旧代码、更大的版本号（历来编 1.12.90），认得出靠它报的最高载荷版本
        for flushed, version, payload in ((False, "1.12.49", 26), (True, "1.12.78", 31), (False, "1.12.90", 26)):   # 真：每次派单前缓存都清空过（部署），部署前录的也没记过：查写账件
            with self.subTest(version=version):
                self.tearDown()
                self.setUp()
                self.older_cc(flushed, version, payload)   # 1.12.78 只有不带修复的测试包，同旧版

    def forget_books(self):
        for key in [key for key in fake.STATE.cache if "pearnly_operator_" in key]:
            fake.STATE.cache.pop(key)

    def older_cc(self, flushed, old, payload):
        self.two_books(old, payload)
        for number, (name, path, uid, given) in enumerate((("PI-1", PATH, "vsn:1234/5", True), ("PI-2", PATH, "vsn:1234/5", True), ("PI-3", PATH_B, "vsn:9999/9", False))):
            with self.subTest(name=name):
                _key, job = self.operate(name, path, uid)
                if flushed:
                    self.forget_books()
                self.assertEqual(len(self.lease(self.office)["jobs"]), int(given))
                if given:
                    self.assertEqual(self.ack(self.office, job, meta={"operator": {"batch": "T1"}})["status"], "success")
                    self.assertEqual(jobs.find_by_name(job)["status"], "success")
                else:
                    self.assertEqual((jobs.find_by_name(job)["status"], jobs.find_by_name(job)["reason"]), ("manual", jobs.OUTDATED))
        # 用户更新了 CC、点原来的【重试】（`push.release_operator` 撤掉旧件、同一张另交一件）：照录进第二本，不用重新传票
        self.report(self.office, rows=[book_row(), book_row(path=PATH_B, uid="vsn:9999/9")], version="1.12.79", payload_version=31)
        jobs.cancel(job, "replaced")
        _key, again = self.operate("PI-3", PATH_B, "vsn:9999/9", key="again")
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [again])
        self.ack(self.office, again, meta={"operator": {"batch": "T1", "account_dir": PATH_B}})
        self.assertEqual(jobs.find_by_name(again)["status"], "success")

    def test_the_first_account_set_is_the_earliest_one_this_computer_was_given(self):
        """第一本 = 这台电脑领过的最早那件：别的电脑领的、没领过的、别的任务的都不算（取反了就会放旧版 CC 录进第一本）。"""
        self.two_books("1.12.79")
        table = fake.STATE.db.table(documents.JOB)
        made = {}
        for name, path, uid, device in (("PI-0", PATH_B, "vsn:9999/9", "other"), ("PI-1", PATH_B, "vsn:9999/9", ""), ("PI-2", PATH, "vsn:1234/5", self.office), ("PI-3", PATH_B, "vsn:9999/9", self.office)):
            made[name], job = self.operate(name, path, uid)
            table[job]["last_device"] = device
        self.assertEqual(jobs._first_book(self.office)("T1"), made["PI-2"])
        self.assertEqual(jobs._first_book("other")("T1"), made["PI-0"])
        self.assertEqual((jobs._first_book("nobody")("T1"), jobs._first_book(self.office)("T9")), ("", ""))

    def test_a_lost_document_is_not_sent_again_to_a_cc_that_would_enter_it_into_the_first_account_set(self):
        """D-252 审查：换过账套、已经派出去又丢了的那张，重发给旧版 CC 会录进第一本：转人工、问人。"""
        self.two_books("1.12.79")
        for name, path, uid in (("PI-1", PATH, "vsn:1234/5"), ("PI-2", PATH_B, "vsn:9999/9")):
            _key, job = self.operate(name, path, uid)
            self.lease(self.office)
            if name == "PI-1":
                self.ack(self.office, job, meta={"operator": {"batch": "T1", "account_dir": PATH}})
        self.two_books("1.12.49")
        self.assertEqual(self.lease(self.office)["jobs"], [])
        found = jobs.find_by_name(job)
        self.assertEqual((found["status"], found["reason"], found["outlet"]), ("manual", jobs.LOST, unknown_rules.ASK))

    def test_a_document_already_in_the_other_account_set_is_asked_about_once(self):
        """这张在原来那本已经录过、CC 没有再录：不记成给【继续】的「公司不符」（点了又原样拦一次），记结果不明、写明在哪本。"""
        self.two_books("1.12.79")
        _key, job = self.operate("PI-3", PATH_B, "vsn:9999/9")
        self.lease(self.office)
        meta = {"operator": {"batch": "T1", "written_in": {"account_dir": PATH, "docnum": "HP0000334"}}}
        reply = self.ack(self.office, job, result="failed", express_docnum=None, outcome="needs_review", error="[OPERATOR_COMPANY_MISMATCH] already entered", meta=meta)
        self.assertEqual((reply["status"], reply["stage"]), ("manual", "needs_review"))
        found = jobs.find_by_name(job)
        self.assertEqual((found["status"], found["reason"], found["outlet"]), ("manual", jobs.LOST, unknown_rules.ASK))
        self.assertEqual(json.loads(fake.STATE.db.table(documents.JOB)[job]["meta_json"])["wrote_elsewhere"], {"book": PATH, "docnum": "HP0000334", "absent": True})

    def test_a_chosen_account_set_with_an_unfinished_document_is_not_said_to_be_without_it(self):
        """在所选的那本录到一半停下、在另一本录成、再改回来：所选的那本里留着没录完的，不写「所选账套中没有此单」。"""
        self.two_books("1.12.79")
        _key, job = self.operate("PI-3", PATH_B, "vsn:9999/9")
        self.lease(self.office)
        meta = {"operator": {"batch": "T1", "maybe_written": True, "written_in": {"account_dir": PATH, "docnum": "HP0000334"}}}
        self.ack(self.office, job, result="failed", express_docnum=None, outcome="needs_review", error="[OPERATOR_COMPANY_MISMATCH] already entered", meta=meta)
        found = jobs.find_by_name(job)
        self.assertEqual((found["status"], found["reason"], found["outlet"]), ("manual", jobs.LOST, unknown_rules.ASK))
        self.assertEqual(json.loads(fake.STATE.db.table(documents.JOB)[job]["meta_json"])["wrote_elsewhere"], {"book": PATH, "docnum": "HP0000334", "absent": False})

    def test_only_an_operator_receipt_that_says_where_and_which_number_is_asked_about(self):
        """说不全在哪本、几号的，和直写的，照原来的收：不记成「录进了另一本」。"""
        whole = {"account_dir": PATH, "docnum": "HP0000334"}
        for name, there, operated in (("PI-6", {"account_dir": PATH}, True), ("PI-7", "S:", True), ("PI-8", whole, False)):
            with self.subTest(name=name):
                self.tearDown()
                self.setUp()
                self.two_books("1.12.79")
                _key, job = self.operate(name, PATH_B, "vsn:9999/9")
                if not operated:
                    fake.STATE.db.table(documents.JOB)[job]["payload"] = json.dumps({"account_set": "X", "payload_version": 16})
                self.lease(self.office)
                self.ack(self.office, job, result="failed", express_docnum=None, outcome="needs_review", error="[OPERATOR_COMPANY_MISMATCH] already entered",
                         meta={"operator": {"batch": "T1", "written_in": there}})
                self.assertNotEqual(jobs.find_by_name(job)["reason"], jobs.LOST)
                self.assertNotIn("wrote_elsewhere", str(fake.STATE.db.table(documents.JOB)[job].get("meta_json")))

    def test_the_account_set_key_changing_after_it_was_handed_over_is_not_another_account_set(self):
        """领单以后心跳才报上文件号，同一路径的键变了：回执说的正是派单时的写法，照记成功。"""
        self.two_books("1.12.79")
        _key, job = self.operate("PI-1", PATH, "vsn:1234/5")
        self.lease(self.office)
        self.report(self.office, rows=[book_row(uid="vsn:new/1"), book_row(path=PATH_B, uid="vsn:9999/9")], version="1.12.79", payload_version=30)
        self.ack(self.office, job, meta={"operator": {"batch": "T1", "account_dir": PATH}})
        self.assertEqual(jobs.find_by_name(job)["status"], "success")

    def test_the_chosen_account_set_whose_key_changed_is_not_said_to_be_without_the_document(self):
        """领单后文件号变了、缓存又清空过：单其实录在所选的那本，认成了另一本。电脑此刻已不报要写的那个键，不写「所选账套中没有此单」。"""
        self.two_books("1.12.79")
        _key, job = self.operate("PI-1", PATH, "vsn:1234/5")
        self.lease(self.office)
        self.report(self.office, rows=[book_row(uid="vsn:new/1"), book_row(path=PATH_B, uid="vsn:9999/9")], version="1.12.79", payload_version=31)
        self.forget_books()
        self.ack(self.office, job, meta={"operator": {"batch": "T1", "account_dir": PATH}})
        kept = json.loads(fake.STATE.db.table(documents.JOB)[job]["meta_json"])["wrote_elsewhere"]
        self.assertEqual((kept["book"], kept["absent"]), (PATH, False))

    def two_computers(self):
        other = self.register("staff@x", KEY_B)
        pc2 = self.context(other["device"], "staff@x")
        self.report(pc2)
        return pc2

    def test_an_operator_document_cut_off_half_way_goes_back_only_to_its_own_computer(self):
        """12-22：代录录明细时服务器断了，回执说可能录到一半（``meta.operator.maybe_written``）：同租约过期——钉回原电脑、结果不明，
        同一个人的另一台电脑领不到（它没有录到一半的记录，会从头录出第二张）；原电脑拿回同一件，核到已写就记原单号。"""
        pc2 = self.two_computers()
        job = self.enqueue()
        self.lease(self.office)
        said = self.ack(self.office, job["job"], **self.NETWORK, meta=self.HALF)
        self.assertEqual((said["status"], said["stage"]), ("pending", "waiting_lock"))
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["reason"], found["route_device"], found["attempt"], found["writing_key"]),
                         ("queued", jobs.LOST, self.office.device, 1, None))
        self.assertTrue(jobs.find_by_name(job["job"])["maybe_written"])        # 停止 / 撤回不撤它
        self.ack(self.office, job["job"], **self.NETWORK, meta=self.HALF)      # 回执重发：不多计一次
        self.assertEqual(found["attempt"], 1)
        self.assertEqual(self.lease(pc2)["jobs"], [])
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job["job"]])
        self.assertEqual(self.ack(self.office, job["job"], express_docnum="RR0000007")["status"], "success")
        self.assertEqual(jobs.find_by_name(job["job"])["docnum"], "RR0000007")

    def test_a_half_document_that_stays_unread_ends_result_unknown_on_its_own_computer(self):
        """原电脑一直读不到账套（等账套、转人工两种回执都带着「可能录到一半」）：满 3 次转人工、结果不明，仍钉着；人点重试还回那台。"""
        pc2 = self.two_computers()
        job = self.enqueue()
        for outcome, wire in (("waiting_lock", "pending"), ("needs_review", "manual"), ("waiting_lock", "pending")):
            self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
            said = self.ack(self.office, job["job"], **{**self.NETWORK, "outcome": outcome}, meta=self.HALF)
            self.assertEqual((said["status"], said["stage"]), (wire, outcome))
            self.assertEqual(self.lease(pc2)["jobs"], [])
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["reason"], found["route_device"]), ("manual", jobs.LOST, self.office.device))
        jobs.retry(job["job"])
        self.assertEqual(self.lease(pc2)["jobs"], [])
        self.assertEqual(len(self.lease(self.office)["jobs"]), 1)

    def test_a_half_document_waiting_for_the_book_rests_uncounted_but_stays_on_its_own_computer(self):
        """录到一半的再派回原电脑时账套被占着 / 够不到：同别的等账套（歇、不计次数），但仍是结果不明、不放开给别的电脑。"""
        pc2 = self.two_computers()
        for code in sorted(ack_rules.REST_CODES):
            with self.subTest(code=code):
                job = self.enqueue(name=f"SD-{code}")
                for _round in range(ack_rules.MAX_ATTEMPTS + 1):
                    self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
                    self.ack(self.office, job["job"], **{**self.NETWORK, "error": f"[{code}] later"}, meta=self.HALF)
                    self.assertEqual(self.lease(self.office)["jobs"], [])           # 歇着
                    row = fake.STATE.db.table(documents.JOB)[job["job"]]
                    self.assertEqual((row["status"], row["reason"], row["route_device"], row["attempt"]),
                                     ("queued", jobs.LOST, self.office.device, 0))
                    row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
                    self.assertEqual(self.lease(pc2)["jobs"], [])                   # 歇够了也只有原电脑能领
                self.assertTrue(jobs.find_by_name(job["job"])["maybe_written"])
                self.lease(self.office)
                self.ack(self.office, job["job"])

    def test_a_half_document_being_withdrawn_is_not_sent_again_nor_taken_as_withdrawn(self):
        job = self.enqueue()
        self.lease(self.office)
        jobs.request_cancel(job["job"], "[OPERATOR_STOPPED]")
        self.ack(self.office, job["job"], **self.NETWORK, meta=self.HALF)
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["reason"]), ("manual", jobs.LOST))
        self.assertEqual(self.lease(self.office)["jobs"], [])

    def test_a_document_not_started_or_from_an_older_cc_desktop_is_open_to_any_computer_as_before(self):
        """还没开始录就等网络（登录、开公司）、旧版 CC 桌面版（不带这个键）：照旧放开，次数不变。"""
        pc2 = self.two_computers()
        for number, meta in enumerate(({"operator": {"batch": "b1"}}, {"operator": {"maybe_written": "yes"}}, {}, None)):
            with self.subTest(meta=meta):
                job = self.enqueue(name=f"SD-N{number}")
                self.lease(self.office)
                self.assertEqual(self.ack(self.office, job["job"], **self.NETWORK, meta=meta)["status"], "pending")
                found = fake.STATE.db.table(documents.JOB)[job["job"]]
                self.assertEqual((found["status"], found["reason"], found["route_device"], found["attempt"]), ("queued", "", None, 0))
                self.assertEqual([j["log_id"] for j in self.lease(pc2)["jobs"]], [job["job"]])
                self.ack(pc2, job["job"])

    DIRECT = {"maybe_written": {"docnum": "IV0000009", "why": "runner_missing"}}
    UNSETTLED = {"result": "failed", "express_docnum": None, "outcome": "needs_review",
                 "error": "[WRITE_UNDO_INCOMPLETE] an earlier write of this task is not settled (runner_missing)"}

    def test_a_direct_write_that_may_already_be_in_the_book_goes_back_only_to_its_own_computer_and_is_counted(self):
        """A14（12-27）：直写回执说上一次留下的认不清（``meta.maybe_written`` 是对象，带上次的单号）：结果不明、钉回原电脑、别的电脑
        领不到，每次计一次，满 3 次转人工问人；人点重试还只回那台。"""
        pc2 = self.two_computers()
        job = self.enqueue()
        for count in range(1, ack_rules.MAX_ATTEMPTS + 1):
            self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job["job"]])
            said = self.ack(self.office, job["job"], **self.UNSETTLED, meta=self.DIRECT)
            self.assertEqual((said["status"], said["stage"]), ("manual", "needs_review"))   # 回给电脑的照这一轮本来的结论
            last = count == ack_rules.MAX_ATTEMPTS
            found = fake.STATE.db.table(documents.JOB)[job["job"]]
            self.assertEqual((found["status"], found["reason"], found["route_device"], found["attempt"], found["writing_key"]),
                             ("manual" if last else "queued", jobs.LOST, self.office.device, count, None))
            self.assertEqual(jobs.find_by_name(job["job"])["maybe_written"], not last)   # 排着时停止 / 撤回不撤它
            self.ack(self.office, job["job"], **self.UNSETTLED, meta=self.DIRECT)           # 回执重发：不多计一次
            self.assertEqual(fake.STATE.db.table(documents.JOB)[job["job"]]["attempt"], count)
            self.assertEqual(self.lease(pc2)["jobs"], [])
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertTrue(jobs.unknown(found))
        self.assertEqual(json.loads(found["meta_json"])["maybe_written"], self.DIRECT["maybe_written"])   # 上次的单号留着
        self.assertEqual(jobs.outlet(found), unknown_rules.ASK)
        jobs.retry(job["job"])
        self.assertEqual(self.lease(pc2)["jobs"], [])
        self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
        self.assertEqual(self.ack(self.office, job["job"], express_docnum="IV0000009")["status"], "success")

    def test_a_direct_unknown_that_is_only_waiting_for_the_book_rests_uncounted_and_stays_with_its_computer(self):
        """上次的写入程序还在跑 = 账套正忙（主会话 12-27）：电脑按「等账套」回、带着结果不明那一栏。同代录录到一半又在等账套的那一路：
        歇一会儿再派、不计次，但仍是结果不明、只回原电脑——放开的话别的电脑会接走再写一张。等多少次由电脑自己数，数满了它回要人
        处理（见上一条：每次计一次、满上限转人工）。"""
        pc2 = self.two_computers()
        for code in sorted(ack_rules.REST_CODES):
            with self.subTest(code=code):
                job = self.enqueue(name=f"SD-D{code}")
                for _round in range(ack_rules.MAX_ATTEMPTS + 2):                    # 等多少轮都不计次
                    self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
                    self.ack(self.office, job["job"], **{**self.UNSETTLED, "outcome": "waiting_lock", "error": f"[{code}] later"},
                             meta=self.DIRECT)
                    self.assertEqual(self.lease(self.office)["jobs"], [])           # 歇着：马上再领也领不到
                    row = fake.STATE.db.table(documents.JOB)[job["job"]]
                    self.assertEqual((row["status"], row["reason"], row["route_device"], row["attempt"]),
                                     ("queued", jobs.LOST, self.office.device, 0))
                    row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
                    self.assertEqual(self.lease(pc2)["jobs"], [])                   # 歇够了也只有原电脑能领
                self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
                self.ack(self.office, job["job"], **self.UNSETTLED, meta=self.DIRECT)   # 电脑数满了，回要人处理：这才计次
                row = fake.STATE.db.table(documents.JOB)[job["job"]]
                self.assertEqual((row["reason"], row["route_device"], row["attempt"]), (jobs.LOST, self.office.device, 1))
                self.lease(self.office)                                             # 收尾：写入程序结束了，这次写成
                self.assertEqual(self.ack(self.office, job["job"], express_docnum="IV0000010")["status"], "success")

    def test_the_same_refusal_without_the_note_or_with_another_shape_is_taken_as_before(self):
        """不带这一栏的（旧版 CC 桌面版）、形状不对的：照旧——要人处理的转人工、原因留着、不计次、不算结果不明。"""
        for number, meta in enumerate((None, {}, {"maybe_written": True}, {"maybe_written": "IV0000009"}, {"maybe_written": None})):
            with self.subTest(meta=meta):
                job = self.enqueue(name=f"SD-P{number}")
                self.lease(self.office)
                self.assertEqual(self.ack(self.office, job["job"], **self.UNSETTLED, meta=meta)["status"], "manual")
                found = fake.STATE.db.table(documents.JOB)[job["job"]]
                self.assertEqual((found["status"], found["attempt"], found["route_device"]), ("manual", 0, None))
                self.assertTrue(found["reason"].startswith("[WRITE_UNDO_INCOMPLETE]"))
                self.assertFalse(jobs.unknown(found))

    # 重派回原电脑后，它还没去核上一次就回的那几种（D-228）：等账套、账套不在这台、文件号不符、载荷版本不认
    UNCHECKED = (("waiting_lock", "[ACCOUNT_SET_UNREACHABLE] later", False), ("waiting_lock", "[ACCOUNT_WRITER_BUSY] busy", False),
                 ("waiting_lock", "[ACCOUNT_BUSY_LOCKED] recalculating", False),
                 ("waiting_lock", "[ERR_ACCOUNT_UID_MISMATCH] not the registered one", True),
                 (None, "[NO_ACCOUNT_SELECTION] not registered", True), (None, "[ERR_PAYLOAD_VERSION] 31", True))

    def sent_back(self, job, how):
        """这件在 ``self.office`` 手里丢一次、又派回它：``expired`` 租约过期由别的电脑收回，``again`` 它自己又来领（CC 重启）。"""
        self.assertEqual(len(self.lease(self.office)["jobs"]), 1)
        if how == "expired":
            fake.STATE.db.table(documents.JOB)[job]["lease_expires_at"] = devices.now() - timedelta(seconds=1)
            self.offline(self.office)
            self.lease(self.other_pc)
        self.assertEqual([row["log_id"] for row in self.lease(self.office)["jobs"]], [job])

    def test_a_lost_write_sent_back_stays_with_its_computer_until_that_computer_has_looked(self):
        """D-228：上一次可能写了一半，重派回原电脑时它先回「等账套」等（还没去核上一次）：旧版、新版 CC 都不带「可能已写」。以前服务端
        当成没写进去、放开给别的电脑，写出第二张。"""
        self.other_pc = self.two_computers()
        for how in ("expired", "again"):
            for number, (outcome, error, counted) in enumerate(self.UNCHECKED):
                with self.subTest(how=how, error=error):
                    for row in fake.STATE.db.table(documents.JOB).values():
                        row["status"] = "cancelled"
                    job = self.enqueue(name=f"SD-{how}{number}")["job"]
                    self.sent_back(job, how)
                    before = fake.STATE.db.table(documents.JOB)[job]["attempt"]
                    self.ack(self.office, job, result="failed", express_docnum=None, outcome=outcome, error=error)
                    row = fake.STATE.db.table(documents.JOB)[job]
                    self.assertEqual((row["status"], row["reason"], row["route_device"], row["attempt"]),
                                     ("queued", jobs.LOST, self.office.device, before + counted))
                    self.assertTrue(jobs.find_by_name(job)["maybe_written"])          # 停止 / 撤回不当没写过
                    row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
                    self.assertEqual(self.lease(self.other_pc)["jobs"], [])
                    self.assertEqual([item["log_id"] for item in self.lease(self.office)["jobs"]], [job])
                    self.assertEqual(self.ack(self.office, job, express_docnum="RR0000007")["status"], "success")

    def test_a_lost_write_its_computer_has_looked_at_and_not_written_is_open_again(self):
        """原电脑核过、照常写却被账套拒了（不是上面那几种）：确定没写进去，照旧放开、照旧转人工。"""
        self.other_pc = self.two_computers()
        for number, (error, status) in enumerate((("[DBF_WRITE_FAILED] rolled back", "queued"), ("[PERIOD_LOCKED] closed", "manual"))):
            with self.subTest(error=error):
                job = self.enqueue(name=f"SD-L{number}")["job"]
                self.sent_back(job, "again")
                self.ack(self.office, job, result="failed", express_docnum=None, error=error)
                row = fake.STATE.db.table(documents.JOB)[job]
                self.assertEqual((row["status"], row["reason"], row["route_device"]), (status, error, None))
                row["status"] = "cancelled"

    def test_a_late_receipt_about_the_second_loss_says_nothing_about_the_first(self):
        """丢过两次，第二次的迟到回执说在等账套：第一次写没写进去还是不知道，仍只归原电脑；只丢过一次的照旧（没写进去就放开）。"""
        self.other_pc = self.two_computers()
        for twice in (True, False):
            with self.subTest(twice=twice):
                job = self.enqueue(name=f"SD-T{twice}")["job"]
                self.lease(self.office)
                for _ in range(1 + twice):
                    fake.STATE.db.table(documents.JOB)[job]["lease_expires_at"] = devices.now() - timedelta(seconds=1)
                    self.offline(self.office)
                    self.lease(self.other_pc)
                    if twice and not _:
                        self.lease(self.office)
                self.ack(self.office, job, result="failed", express_docnum=None, outcome="waiting_lock", error="[ACCOUNT_WRITER_BUSY] x")
                row = fake.STATE.db.table(documents.JOB)[job]
                self.assertEqual((row["status"], row["reason"]), ("queued", jobs.LOST if twice else "ACCOUNT_WRITER_BUSY"))
                row["status"] = "cancelled"

    def test_a_loss_settled_by_the_same_computer_asking_again_is_remembered_as_a_second_one(self):
        """独立审查（12-29）：丢过一次、人停止又重试，再领走后要撤，那台重来领单转了人工；迟到的「等账套」说的是第二次，第一次写没写仍不知道。"""
        self.other_pc = self.two_computers()
        job = self.enqueue()["job"]
        self.sent_back(job, "expired")
        jobs.request_cancel(job, "[OPERATOR_STOPPED]")
        self.lease(self.office)                              # 又来领：转人工
        jobs.retry(job)
        self.lease(self.office)
        jobs.request_cancel(job, "[OPERATOR_STOPPED]")
        self.lease(self.office)
        self.ack(self.office, job, result="failed", express_docnum=None, outcome="waiting_lock", error="[ACCOUNT_WRITER_BUSY] x")
        row = fake.STATE.db.table(documents.JOB)[job]
        self.assertEqual((row["status"], row["reason"], row["stage"]), ("manual", jobs.LOST, jobs.AGAIN))

    def test_a_lost_write_waiting_for_express_still_says_so(self):
        self.other_pc = self.two_computers()
        job = self.enqueue()
        self.sent_back(job["job"], "again")
        self.ack(self.office, job["job"], result="failed", express_docnum=None, outcome="waiting_lock", error="[ACCOUNT_BUSY_LOCKED] open")
        self.assertTrue(jobs.express_wait(job["job"])["waiting"])
        self.assertTrue(jobs.book_express_wait(job["book_key"])["waiting"])

    def test_what_an_operator_receipt_proves_depends_on_what_that_version_says(self):
        rule = ack_rules.unchecked
        wait = "waiting_lock"
        self.assertFalse(rule(False, wait, "[OPERATOR_NETWORK_DOWN] x", operator=True, version="1.12.78"))   # 看过批次才回
        for version in ("1.12.49", "", "odd"):
            self.assertTrue(rule(False, wait, "[OPERATOR_NETWORK_DOWN] x", operator=True, version=version), version)
        for error in ("[OPERATOR_UNAVAILABLE] x", "[PAYLOAD_INVALID] x", "[SUPPLIER_DUP_SUSPECTED] x"):
            self.assertTrue(rule(False, "needs_review", error, operator=True, version="1.12.78"), error)
        self.assertFalse(rule(False, "needs_review", "[OPERATOR_DIALOG_CHOICE] x", operator=True, version="1.12.49"))
        self.assertFalse(rule(False, "needs_review", "[PAYLOAD_INVALID] x"))                                # 直写：核过才回
        self.assertTrue(rule(False, "needs_review", "[ACCOUNT_BUSY_TOO_LONG] x"))
        self.assertFalse(rule(True, wait, "", operator=True))

    def test_a_lost_write_that_only_waits_and_is_being_withdrawn_is_not_taken_as_withdrawn(self):
        """要撤的那件丢过一次、这一次只是等账套：不能当撤掉（可能已写进去），停在结果不明问人。"""
        self.other_pc = self.two_computers()
        job = self.enqueue()["job"]
        self.sent_back(job, "again")
        jobs.request_cancel(job, "[OPERATOR_STOPPED]")
        self.ack(self.office, job, result="failed", express_docnum=None, outcome="waiting_lock", error="[ACCOUNT_WRITER_BUSY] busy")
        row = fake.STATE.db.table(documents.JOB)[job]
        self.assertEqual((row["status"], row["reason"]), ("manual", jobs.LOST))

    def test_a_job_pinned_to_a_computer_that_is_off_names_that_computer(self):
        """11-25 两台电脑实测：钉在关着的原电脑上时，同公司另一台在线，页面只写「录入中」。`waiting_computer` 说出在等哪台
        （连接页上的名称），那台在线、没钉、已移除、写成后都回空。"""
        other = self.register("staff@x", KEY_B)
        pc2 = self.context(other["device"], "staff@x")
        self.report(pc2)
        job = self.enqueue()
        self.assertIsNone(jobs.waiting_computer(job["job"]))               # 排队中、没钉
        self.lease(self.office)
        self.assertIsNone(jobs.waiting_computer(job["job"]))               # 领取中
        row = fake.STATE.db.table(documents.JOB)[job["job"]]
        row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.offline(self.office)
        self.lease(pc2)                                                     # 收回：钉回原来那台
        device = fake.STATE.db.table(documents.DEVICE)[self.office.device]
        self.assertEqual(jobs.waiting_computer(job["job"]), device["device_label"])
        self.assertTrue(device["device_label"])
        self.assertIsNone(jobs.waiting_computer("NOPE"))
        label, device["device_label"] = device["device_label"], ""         # 取不到名称：仍在等它，名称空（页面只写「等待电脑」）
        self.assertEqual(jobs.waiting_computer(job["job"]), "")
        device["device_label"] = label
        device["retired_at"] = devices.now()                                # 已移除的电脑：不说在等它
        self.assertIsNone(jobs.waiting_computer(job["job"]))
        device["retired_at"] = None
        device["last_seen_at"] = devices.now()                              # 回来了（在线）：不再说在等
        self.assertIsNone(jobs.waiting_computer(job["job"]))
        self.ack(self.office, job["job"])
        self.assertIsNone(jobs.waiting_computer(job["job"]))

    def test_a_job_whose_only_computer_went_away_can_be_taken_back_without_another_computer_asking(self):
        """D-86：只有一台电脑、领走后关机，没有别的电脑来领单触发收回。产品认得出没人在写了、能先收回成结果不明，随后作废的那台开机也不再写。"""
        job = self.enqueue()["job"]
        self.lease(self.office)
        table = lambda: fake.STATE.db.table(documents.JOB)[job]  # noqa: E731
        quiet = devices.now() - timedelta(hours=1)
        for expired, away, want in ((False, False, False), (False, True, False), (True, False, False), (True, True, True)):
            with self.subTest(expired=expired, away=away):
                table()["lease_expires_at"] = quiet if expired else devices.now() + timedelta(seconds=60)
                fake.STATE.db.table(documents.DEVICE)[self.office.device]["last_seen_at"] = quiet if away else devices.now()
                self.assertEqual(jobs.orphaned(table()), want)
                if not want:
                    jobs.recover_orphan(job)
                    self.assertEqual(table()["status"], "leased")
        # 电脑在线、这份账套却够不到了（盘没连上、移走了）：不会重发给它，也没有人在写
        fake.STATE.db.table(documents.DEVICE)[self.office.device]["last_seen_at"] = devices.now()
        self.assertFalse(jobs.orphaned(table()))
        self.report(self.office, rows=[])
        self.assertEqual(self.lease(self.office)["jobs"], [])
        self.assertEqual((table()["status"], jobs.orphaned(table())), ("leased", True))
        jobs.recover_orphan(job)
        self.assertEqual((table()["status"], table()["reason"], table()["route_device"]), ("queued", jobs.LOST, self.office.device))
        self.report(self.office)
        jobs.drop(job, "voided")
        self.assertEqual(self.lease(self.office)["jobs"], [])
        self.assertEqual((table()["status"], table()["reason"]), ("manual", jobs.LOST))

    def lost_three_times(self):
        job = self.enqueue()["job"]
        for _ in range(4):
            self.lease(self.office)
        return job, lambda: fake.STATE.db.table(documents.JOB)[job]

    def away(self, minutes=60):
        fake.STATE.db.table(documents.DEVICE)[self.office.device]["last_seen_at"] = devices.now() - timedelta(minutes=minutes)

    def test_the_computer_that_had_it_checks_first_and_a_person_is_asked_when_it_cannot(self):
        """用户 12-24：先让原来那台电脑自己去核，核不出来再问人。"""
        rules = unknown_rules.outlet
        self.assertEqual([rules(able=True, lost=0), rules(able=True, lost=3), rules(able=True, lost=3, stopped=True),
                          rules(able=True, lost=3, returned=True), rules(able=False, lost=0), rules(able=False, lost=0, returned=True),
                          rules(able=False, lost=0, stopped=True)],
                         ["recheck", "ask", "recheck", "checking", "ask", "ask", "ask"])
        job, table = self.lost_three_times()
        self.assertEqual((table()["status"], jobs.find_by_name(job)["outlet"]), ("manual", "ask"))  # 丢满三次
        table()["cancel_requested"] = "x"
        self.assertEqual(jobs.find_by_name(job)["outlet"], "recheck")                               # 人点过停止、那台在线
        jobs.retry(job)
        self.assertEqual(jobs.find_by_name(job)["outlet"], "checking")
        self.away()
        self.assertEqual(jobs.find_by_name(job)["outlet"], "ask")
        self.assertEqual(jobs.find_by_name(self.enqueue(name="SD-9")["job"])["outlet"], "")         # 普通排队的不判
        # 单据作废了、公司断开了 Express：电脑在线也不再核它，问人；人这次要写的是另一本账套（`ask_person`）同样问人
        self.away(0)
        for why in (jobs.VOIDED, jobs.DISCONNECTED):
            table()["cancel_requested"] = why
            self.assertEqual(jobs.find_by_name(job)["outlet"], "ask")
        table()["cancel_requested"] = "x"
        self.assertEqual(jobs.find_by_name(job)["outlet"], "recheck" if table()["status"] == "manual" else "checking")
        jobs.ask_person(job)
        self.assertEqual((table()["status"], jobs.find_by_name(job)["outlet"], self.changes[-1]["outlet"]), ("manual", "ask", "ask"))
        self.assertEqual(self.lease(self.office)["jobs"][0]["log_id"] != job, True)
        # 那台这一轮其实还没收尾、迟到说在等账套：丢过几次，它这次没核，仍问人（D-228）；不排回去写进人已经不选的那本
        self.ack(self.office, job, result="failed", express_docnum=None, outcome="waiting_lock", error="[ACCOUNT_BUSY_LOCKED] x")
        self.assertEqual((table()["status"], table()["reason"]), ("manual", jobs.LOST))
        jobs.resolve(job, False)
        self.assertEqual((table()["status"], table()["reason"]), ("cancelled", jobs.NOT_ENTERED))

    def test_one_job_that_cannot_be_taken_back_does_not_stop_the_sweep(self):
        [job] = [j["log_id"] for j in (self.enqueue(name="SD-BAD"), self.lease(self.office))[1]["jobs"]]
        table = fake.STATE.db.table(documents.JOB)[job]
        table["lease_expires_at"] = devices.now() - timedelta(minutes=5)
        self.away()
        logged = []
        with mock.patch.object(jobs, "recover_orphan", side_effect=RuntimeError("bad")), \
                mock.patch.object(frappe, "log_error", lambda **k: logged.append(k["title"]), create=True), \
                mock.patch.object(frappe, "clear_messages", lambda: None, create=True), \
                mock.patch.object(frappe, "get_traceback", lambda *a, **k: "", create=True):
            self.assertEqual(jobs.sweep(), 0)
        self.assertEqual(len(logged), 1)

    def test_a_persons_answer_settles_the_job_and_the_computers_own_receipt_is_never_lost(self):
        for entered, docnum, status in ((True, "", "success"), (True, "IV-TYPED", "success"), (False, "", "cancelled")):
            with self.subTest(entered=entered, docnum=docnum):
                self.setUp()
                job, table = self.lost_three_times()
                said = jobs.resolve(job, entered, docnum)
                self.assertEqual((said["status"], said["docnum"], said["reason"]), (status, docnum, "" if entered else jobs.NOT_ENTERED))
                self.assertIsNone(jobs.resolve(job, not entered))            # 答过了：不再改
                self.assertEqual(self.lease(self.office)["jobs"], [])        # 不再派给任何电脑
                before = dict(table())
                self.ack(self.office, job, result="failed", express_docnum=None, outcome="failed", error="x")
                self.assertEqual(dict(table()), before)                      # 它说没写成：人说的为准
                self.ack(self.office, job, express_docnum="IV-REAL")         # 它后来说写成了：照实记真单号
                self.assertEqual((table()["status"], table()["docnum"]), ("success", "IV-REAL"))
                self.assertTrue(self.changes[-1]["answered"])
                self.assertTrue(self.ack(self.office, job, express_docnum="IV-REAL")["idempotent"])

    def test_an_answer_that_comes_after_the_computer_took_it_back_changes_nothing(self):
        job, table = self.lost_three_times()
        jobs.retry(job)
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job])
        self.assertIsNone(jobs.resolve(job, False))
        self.assertIsNone(jobs.release(job))
        self.assertEqual(table()["status"], "leased")

    def test_a_void_a_person_found_undone_goes_back_to_the_queue_for_any_computer(self):
        job, table = self.lost_three_times()
        self.assertEqual((jobs.release(job)["status"], table()["route_device"], table()["attempt"]), ("queued", None, 0))
        self.assertEqual(jobs.find_by_name(job)["outlet"], "")

    def test_the_sweep_takes_back_and_asks_without_another_computer_and_costs_nothing_when_idle(self):
        seen, real = [], frappe.db.sql
        with mock.patch.object(frappe.db, "sql", lambda query, *a, **k: seen.append(" ".join(query.split())) or real(query, *a, **k)), \
                mock.patch.object(jobs.devices, "peers", side_effect=AssertionError("nothing to look at")):
            self.enqueue(name="SD-IDLE")                                     # 普通排队的不算
            self.assertEqual(jobs.sweep(), 0)
        self.assertEqual(len(seen), 1)                                       # 没有件时只有一条查询，按状态索引取，不扫全表
        self.assertIn("WHERE status IN ('leased', 'queued')", seen[0])
        meta = json.loads((ROOT / "apps/pearnly_core/pearnly_core/pearnly_core/doctype/pearnly_cc_job/pearnly_cc_job.json").read_text(encoding="utf-8"))
        self.assertEqual(next(f["search_index"] for f in meta["fields"] if f["fieldname"] == "status"), 1)
        [job] = [j["log_id"] for j in self.lease(self.office)["jobs"]]
        table = lambda: fake.STATE.db.table(documents.JOB)[job]  # noqa: E731
        table()["lease_expires_at"] = devices.now() - timedelta(minutes=5)
        self.assertEqual((jobs.sweep(), table()["status"]), (0, "leased"))   # 那台还在线：代录一张单可以录很久，不收
        self.away()
        self.assertEqual((jobs.sweep(), table()["status"], table()["reason"]), (1, "queued", jobs.LOST))
        self.assertEqual(self.changes[-1]["outlet"], "ask")                  # 产品当场就知道要问人
        jobs.sweep()
        self.assertEqual((table()["stage"], jobs.sweep()), (jobs.ASKING, 0))  # 说过一次不再说
        self.away(0)
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job])  # 它回来了：自己领走去核
        self.assertEqual(table()["stage"], "")

    def test_a_long_job_on_a_computer_still_online_is_not_taken_back(self):
        """代录一张单暂停超过租约（人在用 Express）：写账线这期间不来报到，但这台电脑的按需请求线程还在报到（在线）——别的电脑
        领单时续租约，不收回、不计次数（ADR-021 11-02 修订）。"""
        other = self.register("staff@x", KEY_B)
        pc2 = self.context(other["device"], "staff@x")
        self.report(pc2)
        job = self.enqueue()
        self.lease(self.office)
        row = fake.STATE.db.table(documents.JOB)[job["job"]]
        row["lease_expires_at"] = devices.now() - timedelta(seconds=300)
        self.assertEqual(self.lease(pc2)["jobs"], [])
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["lease_device"], found.get("attempt") or 0, found.get("reason") or ""),
                         ("leased", self.office.device, 0, ""))
        self.assertGreater(found["lease_expires_at"], devices.now())
        self.assertEqual(self.ack(self.office, job["job"])["status"], "success")

    def test_cc_ended_and_restarted_gets_the_same_job_back_and_writes_it_once(self):
        """CC 被结束、重启后第一次来领：手上那件还「领取中」，直接重发同一件给它（同一个编号、新 fence、计一次），不等租约到期；
        它本机记着写过没有（`task_journal`）。丢满 3 次转人工、结果不明，不再重发。"""
        job = self.enqueue()
        first = self.lease(self.office)["jobs"][0]
        fence = fake.STATE.db.table(documents.JOB)[job["job"]]["fence"]
        again = self.lease(self.office)["jobs"]
        self.assertEqual([j["log_id"] for j in again], [first["log_id"]])
        self.assertEqual(again[0]["payload"], first["payload"])
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["fence"], found["attempt"]), ("leased", fence + 1, 1))
        self.lease(self.office)
        self.assertEqual(self.lease(self.office)["jobs"], [])  # 第 3 次丢：转人工
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["reason"], found["route_device"]), ("manual", jobs.LOST, self.office.device))
        self.assertEqual(self.ack(self.office, job["job"])["status"], "success")  # 迟到的回执照收

    def test_a_job_being_written_can_be_withdrawn_and_is_not_sent_again(self):
        """12-03 NLT #8：正在写的撤不了，退回排队歇 30 秒又被派出去。要撤（`request_cancel`）：排队中的当场撤；正在写的记下，
        这一轮没写进去（等账套 / 普通失败）就撤掉、不再派；写成的照实记成功。"""
        queued = self.enqueue(name="SD-Q")
        self.assertFalse(jobs.find_by_name(queued["job"])["maybe_written"])  # 没领走过：能撤
        self.assertEqual(jobs.request_cancel(queued["job"], "collection.withdrawn")["status"], "cancelled")
        busy = self.enqueue(name="SD-1")
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [busy["job"]])
        seen = jobs.request_cancel(busy["job"], "collection.withdrawn")
        self.assertEqual((seen["status"], seen["cancel_requested"]), ("leased", "collection.withdrawn"))
        self.ack(self.office, busy["job"], result="failed", express_docnum=None, outcome="waiting_lock",
                 error="[ACCOUNT_BUSY_LOCKED] the account set is open in Express")
        found = jobs.find_by_name(busy["job"])
        self.assertEqual((found["status"], found["reason"]), ("cancelled", "collection.withdrawn"))
        self.assertEqual(self.changes[-1]["status"], "cancelled")  # 产品收到撤掉
        fake.STATE.db.table(documents.JOB)[busy["job"]]["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.assertEqual(self.lease(self.office)["jobs"], [])  # 不再派
        # 写成了：照实记成功
        written = self.enqueue(name="SD-2")
        self.lease(self.office)
        jobs.request_cancel(written["job"], "collection.withdrawn")
        self.assertEqual(self.ack(self.office, written["job"])["status"], "success")
        self.assertEqual(jobs.find_by_name(written["job"])["status"], "success")
        # 转人工（写前就拒）照实记转人工，原因要人看见
        refused = self.enqueue(name="SD-3")
        self.lease(self.office)
        jobs.request_cancel(refused["job"], "collection.withdrawn")
        self.ack(self.office, refused["job"], result="failed", express_docnum=None, error="[FIELD_TOO_LONG] too long")
        self.assertEqual(jobs.find_by_name(refused["job"])["status"], "manual")

    def test_a_retried_job_whose_result_is_unknown_stays_so_until_its_computer_answers(self):
        """结果不明的点了重试、还没再领走：原来那台的迟到回执照收；再领走、只回「等账套」的还没核过，仍是可能已写（D-228）；核过、确定
        没写进去后就不再是。只是钉着的不算。"""
        def lost(name):
            job = self.enqueue(name=name)["job"]
            self.lease(self.office)
            jobs.request_cancel(job, "x")
            self.lease(self.office)  # 丢了回执：转人工、结果不明
            jobs.retry(job)
            return job, fake.STATE.db.table(documents.JOB)[job]
        job, _row = lost("SD-L1")
        self.assertEqual(self.ack(self.office, job)["status"], "success")
        job, row = lost("SD-L2")
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job])
        self.ack(self.office, job, result="failed", express_docnum=None, outcome="waiting_lock",
                 error="[ACCOUNT_BUSY_LOCKED] the account set is open in Express")
        row = fake.STATE.db.table(documents.JOB)[job]
        self.assertEqual((row["status"], jobs.find_by_name(job)["maybe_written"]), ("queued", True))
        row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.lease(self.office)
        self.ack(self.office, job, result="failed", express_docnum=None, error="[DBF_WRITE_FAILED] rolled back")
        row = fake.STATE.db.table(documents.JOB)[job]
        row["route_device"] = self.office.device  # 代录归发起人那台：没写进去也钉着
        self.assertEqual((row["status"], jobs.find_by_name(job)["maybe_written"]), ("queued", False))

    def test_jobs_retried_under_the_old_code_get_their_unknown_result_back_when_it_is_deployed(self):
        """旧代码（线上 743ab595f）重试时清掉了结果不明这个原因，只剩钉着那台电脑：升级时补回，停止 / 撤回才不撤（撤了再交就是
        第二张）。只补领走过又没回执的：只钉着没领走过的、回了「没写进去」的、没钉的都不动。再跑一遍不变。"""
        patch = importlib.import_module("pearnly_core.patches.v0_0_13_lost_jobs_keep_reason")
        table = fake.STATE.db.table(documents.JOB)

        def old(number, **values):
            job = self.enqueue(name=f"SD-O{number}")["job"]
            table[job].update({"route_device": self.office.device, "fence": 1, "reason": "", **values})
            return job
        retried = old(1)
        refused = old(2, status="manual", reason="cc_desktop.actor_not_allowed")
        outdated = old(3, status="manual", reason=jobs.OUTDATED)
        others = [old(4, fence=0), old(5, route_device=None), old(6, reason="ACCOUNT_BUSY_LOCKED"),
                  old(7, status="manual", reason="[FIELD_TOO_LONG]"), old(8, status="leased", lease_device=self.office.device),
                  old(9, status="cancelled")]
        before = {job: dict(table[job]) for job in others}
        self.assertFalse(jobs.find_by_name(retried)["maybe_written"])  # 不补：撤回会当成没写过撤掉
        self.changes.clear()
        patch.execute()
        self.assertEqual({table[job]["reason"] for job in (retried, refused, outdated)}, {jobs.LOST})
        self.assertEqual({job: dict(table[job]) for job in others}, before)
        self.assertEqual({(view["job"], view["reason"]) for view in self.changes}, {(refused, jobs.LOST), (outdated, jobs.LOST)})
        self.changes.clear()
        patch.execute()
        self.assertEqual(self.changes, [])
        for job in (retried, refused):
            self.assertNotEqual(jobs.request_cancel(job, "x")["status"], "cancelled")
            self.assertEqual(table[job]["route_device"], self.office.device)
        text = (ROOT / "apps/pearnly_core/pearnly_core/patches.txt").read_text(encoding="utf-8")
        self.assertIn("pearnly_core.patches.v0_0_13_lost_jobs_keep_reason", text.split("[post_model_sync]", 1)[1])

    def test_a_job_that_may_be_written_stays_unknown_when_nobody_may_send_it_now(self):
        """结果不明、等原来那台核的件，领单时提交人已不能交单：转人工但仍是结果不明、仍钉着，再重试还是这一件；没领走过的照记原因。"""
        lost, fresh = self.enqueue(name="SD-R1")["job"], None
        table = fake.STATE.db.table(documents.JOB)
        table[lost].update({"route_device": self.office.device, "fence": 1, "reason": jobs.LOST})
        self.allowed.discard("staff@x")
        with mock.patch.object(devices, "revalidate", lambda context: context):
            self.lease(self.office)
            self.assertEqual((table[lost]["status"], table[lost]["reason"], table[lost]["route_device"]),
                             ("manual", jobs.LOST, self.office.device))
            self.assertNotEqual(jobs.request_cancel(lost, "x")["status"], "cancelled")
            fresh = self.enqueue(name="SD-R2")["job"]
            self.lease(self.office)
        self.assertEqual((table[fresh]["status"], table[fresh]["reason"]), ("manual", "cc_desktop.actor_not_allowed"))

    def test_a_parked_job_is_not_sent_again_by_a_late_receipt_that_nothing_was_written(self):
        """可能已写的件人点了停止（`park_lost`），那台电脑只是断了网、恢复后才报「没写进去」（等账套 / 普通失败）：撤掉，不排回去。"""
        for number, late in enumerate(({"outcome": "waiting_lock", "error": "[ACCOUNT_BUSY_LOCKED] the account set is open in Express"},
                                       {"error": "write failed"})):
            job = self.enqueue(name=f"SD-P{number}")["job"]
            self.lease(self.office)
            row = fake.STATE.db.table(documents.JOB)[job]
            row.update(status="queued", reason=jobs.LOST, route_device=self.office.device, lease_device=None, lease_expires_at=None,
                       writing_key=None, attempt=1)  # 收回时的样子（`_recover`）
            jobs.park_lost(job, "[OPERATOR_STOPPED]")
            self.ack(self.office, job, result="failed", express_docnum=None, **late)
            row = fake.STATE.db.table(documents.JOB)[job]
            self.assertEqual((row["status"], row["reason"]), ("cancelled", "[OPERATOR_STOPPED]"), late)
            self.assertEqual(self.lease(self.office)["jobs"], [])

    def lose(self, job):
        """收回时的样子（`_pin_lost`）：领走后没了回执。"""
        self.lease(self.office)
        row = fake.STATE.db.table(documents.JOB)[job]
        row.update(status="queued", reason=jobs.LOST, route_device=self.office.device, lease_device=None, lease_expires_at=None,
                   writing_key=None, attempt=1)
        return row

    def test_a_product_that_drops_a_job_which_may_be_written_keeps_it_as_result_unknown(self):
        """12-23：单据作废、断开 Express 时（`drop`）：没写过的撤掉；结果不明的（还排着的、已转人工的）不撤、不再派，迟到的回执说写成了
        照记，说没写进去才撤。"""
        plain = self.enqueue(name="SD-D0")
        self.assertEqual(jobs.drop(plain["job"], "voided")["status"], "cancelled")
        for number, parked in enumerate((False, True)):
            for late, want in (({}, "success"), (self.NETWORK, "cancelled")):
                job = self.enqueue(name=f"SD-D{number}-{want}")["job"]
                row = self.lose(job)
                if parked:
                    row["status"] = "manual"
                self.assertEqual((jobs.drop(job, "voided")["status"], jobs.drop(job, "voided")["reason"]), ("manual", jobs.LOST))
                self.assertEqual(self.lease(self.office)["jobs"], [])
                self.ack(self.office, job, **late)
                self.assertEqual(jobs.find_by_name(job)["status"], want)

    def test_a_job_taken_back_just_before_its_cancel_is_kept_as_result_unknown(self):
        """要撤的那一刻件刚因租约过期收回（排队中、结果不明）：`request_cancel` 也不撤它。"""
        job = self.enqueue(name="SD-R")["job"]
        self.lose(job)
        self.assertEqual(jobs.request_cancel(job, "disconnected")["reason"], jobs.LOST)
        self.assertEqual(jobs.find_by_name(job)["status"], "manual")

    def test_a_job_which_may_be_written_is_parked_when_its_document_turns_out_unwanted_at_lease(self):
        """领单前兜底：来源单据已作废、件可能已写进去——不派也不撤，停在结果不明（没写过的照旧撤，见上）。"""
        fake.STATE.hooks["pearnly_cc_desktop"]["still_wanted"] = ["t.wanted"]
        fake.STATE.attrs["t.wanted"] = lambda view: True
        job = self.enqueue(name="SD-V")["job"]
        self.lose(job)
        fake.STATE.attrs["t.wanted"] = lambda view: False
        self.assertEqual(self.lease(self.office)["jobs"], [])
        found = jobs.find_by_name(job)
        self.assertEqual((found["status"], found["reason"]), ("manual", jobs.LOST))

    def test_a_withdrawn_job_lost_in_the_computer_stays_result_unknown(self):
        """要撤的一件领走后丢在电脑手里（CC 重启再来领）：不重发、不当撤了——可能已写进去，转人工、结果不明。"""
        job = self.enqueue()
        self.lease(self.office)
        jobs.request_cancel(job["job"], "collection.withdrawn")
        self.assertEqual(self.lease(self.office)["jobs"], [])
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["reason"]), ("manual", jobs.LOST))
        self.assertEqual(jobs.find_by_name(job["job"])["outlet"], "recheck")  # 点过撤回、那台在线：能核
        device = fake.STATE.db.table(documents.DEVICE)[self.office.device]
        token, device["token_digest"] = device["token_digest"], None
        self.assertEqual(jobs.find_by_name(job["job"])["outlet"], "ask")  # 那台电脑断开了：没有电脑能核，问人
        device["token_digest"] = token
        jobs.retry(job["job"])  # 人核对后要再写：要撤的作罢
        self.assertTrue(jobs.find_by_name(job["job"])["maybe_written"])  # 那台核过之前还是可能已写，停止 / 撤回不撤
        jobs.park_lost(job["job"], "[OPERATOR_STOPPED]")  # 又点了停止：不撤、不再派，仍钉在原来那台
        self.assertEqual(self.changes[-1]["reason"], jobs.LOST)
        self.assertEqual(self.lease(self.office)["jobs"], [])
        found = fake.STATE.db.table(documents.JOB)[job["job"]]
        self.assertEqual((found["status"], found["route_device"]), ("manual", self.office.device))
        jobs.retry(job["job"])
        self.assertEqual(fake.STATE.db.table(documents.JOB)[job["job"]]["cancel_requested"], "")
        self.assertEqual([j["log_id"] for j in self.lease(self.office)["jobs"]], [job["job"]])

    def test_old_cc_desktop_does_not_take_a_newer_payload(self):
        self.report(self.office, payload_version=2)
        job = self.enqueue(payload_version=4)
        self.assertEqual(self.lease(self.office)["jobs"], [])
        self.assertEqual(jobs.find_by_name(job["job"])["reason"], jobs.OUTDATED)

    def test_a_receipt_from_another_computer_is_refused(self):
        other = self.register("other@x", KEY_B)
        job = self.enqueue()
        self.lease(self.office)
        with self.assertRaises(frappe.AuthenticationError):
            self.ack(self.context(other["device"], "other@x"), job["job"])


class OperatorTargets(Base):
    """代录的执行目标（ADR-026，第 1 步）：心跳报 ``operator_targets`` 存在电脑行上、带进派单的 Peer；Express 以外目标的代录单
    只派给选定的那台（``route_device``）且它报过这个目标，不看账套可达；Express 的单规则不变。"""

    NOW = devices.now()

    def setUp(self):
        super().setUp()
        office = self.register("staff@x", KEY_A)
        self.office = self.context(office["device"], "staff@x")
        books.replace(self.office.device, [book_row()], devices.now())

    def test_the_heartbeat_records_the_targets_and_old_versions_keep_express_only(self):
        devices.record_report(self.office, version="1.12.11", payload_version=17)  # 旧版不报
        self.assertIsNone(devices.peers()[self.office.device].targets)
        devices.record_report(self.office, version="1.12.12", payload_version=18, targets=["express"])
        self.assertEqual(frappe.db.get_value(documents.DEVICE, self.office.device, "operator_targets"), "express")
        self.assertEqual(devices.peers()[self.office.device].targets, frozenset({"express"}))
        devices.record_report(self.office, targets=["mrerp", "express", "mrerp", "Bad Name", 3])
        self.assertEqual(frappe.db.get_value(documents.DEVICE, self.office.device, "operator_targets"), "express,mrerp")
        for junk in (None, "mrerp", [], ["Bad Name"]):  # 不报 / 认不出：保留上次
            devices.record_report(self.office, targets=junk)
        self.assertEqual(devices.peers()[self.office.device].targets, frozenset({"express", "mrerp"}))

    def test_heartbeat_body_reaches_the_device(self):
        from pearnly_core.cc_desktop import machine

        machine._heartbeat(self.office, {"companion_version": "1.12.12", "max_payload_version": 18,
                                         "operator_targets": ["express"]})
        self.assertEqual(frappe.db.get_value(documents.DEVICE, self.office.device, "operator_targets"), "express")

    def decide(self, device, job, reachers=(), peers=None):
        return route_contracts.decide(device, job, list(reachers), peers or {}, route_contracts.Account(), self.NOW)

    def test_an_mrerp_job_goes_only_to_the_chosen_computer_that_reports_mrerp(self):
        Peer, Job = route_contracts.Peer, route_contracts.Job
        able = Peer(users=frozenset({"staff@x"}), payload_version=18, targets=frozenset({"express", "mrerp"}))
        job = Job("J1", "", "staff@x", 18, route_device="PC-A", target="mrerp")
        # 选定的那台、报过 mrerp：不看账套可达（没有一台够得到「账套」）也领
        self.assertEqual(self.decide("PC-A", job, peers={"PC-A": able}), route_contracts.Decision(True, route_contracts.READER))
        # 别的电脑（哪怕录入人登录过、报过 mrerp）不领；没选定电脑的不派给任何一台
        self.assertEqual(self.decide("PC-B", job, ["PC-B"], {"PC-B": able}).reason, route_contracts.NOT_MINE)
        self.assertEqual(self.decide("PC-A", job._replace(route_device=""), ["PC-A"], {"PC-A": able}).reason,
                         route_contracts.NOT_MINE)
        # 旧版（不报目标）、这一版（只报 Express）：不派，单子等它（不转人工）
        for peer in (Peer(users=frozenset({"staff@x"}), payload_version=17),
                     Peer(users=frozenset({"staff@x"}), payload_version=18, targets=frozenset({"express"}))):
            self.assertEqual(self.decide("PC-A", job, ["PC-A"], {"PC-A": peer}).reason, route_contracts.NO_TARGET)
        # 报了 mrerp、载荷版本却更新：需更新
        newer = job._replace(payload_version=19)
        self.assertEqual(self.decide("PC-A", newer, peers={"PC-A": able}).reason, route_contracts.NEEDS_UPDATE)
        self.assertFalse(route_contracts.attended(job, able))  # 选定电脑的代录单不弹「账套被占用」

    def test_express_jobs_ignore_the_targets(self):
        Peer, Job = route_contracts.Peer, route_contracts.Job
        job = Job("J1", "book", "staff@x", 16)
        self.assertEqual(job.target, route_contracts.EXPRESS)
        for targets in (None, frozenset(), frozenset({"mrerp"}), frozenset({"express"})):
            peer = Peer(users=frozenset({"staff@x"}), payload_version=18, targets=targets)
            self.assertTrue(self.decide("PC-A", job, ["PC-A"], {"PC-A": peer}).take, targets)
            self.assertEqual(self.decide("PC-A", job, [], {"PC-A": peer}).reason, route_contracts.UNREACHABLE)
        explicit = job._replace(target="express")
        peer = Peer(users=frozenset({"staff@x"}), payload_version=18)
        self.assertEqual(self.decide("PC-A", explicit, ["PC-A"], {"PC-A": peer}), self.decide("PC-A", job, ["PC-A"], {"PC-A": peer}))

    def test_an_express_job_still_leases_as_before_with_targets_reported(self):
        devices.record_report(self.office, version="1.12.12", payload_version=18, targets=["express"], full=True)
        job = self.enqueue(payload_version=16)
        got = jobs.lease(self.office, {"max": 1, "agent_id": "c", "index_pending": []})["jobs"]
        self.assertEqual([item["log_id"] for item in got], [job["job"]])

    def test_a_rescan_rides_on_the_lease_until_the_full_report_comes_back(self):
        # 主会话 11-15：ERP「从连接添加」的刷新请在线电脑整份重扫（同 Cowork 的 master_refresh，CC 桌面版 1.1.77 起认）；
        # 连点只下发一次，电脑带回同一编号的整份名单才算完
        from pearnly_core.cc_desktop import machine, rescan

        first = rescan.request([self.office.device])
        self.assertEqual(rescan.request([self.office.device]), first)       # 没回执：沿用原编号
        sent = jobs.lease(self.office, {"max": 1, "agent_id": "c", "index_pending": []})
        self.assertEqual(sent["master_refresh"], {"request_id": first[self.office.device], "scope_kind": "endpoint",
                                                  "account_set_key": "@endpoint"})
        machine._heartbeat(self.office, {"companion_version": "1.12.21", "account_sets": [book_row()],
                                         "master_refresh_request_id": "other", "master_refresh_scope": "endpoint"})
        self.assertEqual(rescan.pending([self.office.device]), [self.office.device])   # 别的编号不算
        machine._heartbeat(self.office, {"companion_version": "1.12.21", "account_sets": [book_row()],
                                         "master_refresh_request_id": first[self.office.device],
                                         "master_refresh_scope": "endpoint"})
        self.assertEqual(rescan.pending([self.office.device]), [])
        self.assertNotIn("master_refresh", jobs.lease(self.office, {"max": 1, "agent_id": "c", "index_pending": []}))

    def test_a_rescan_that_failed_ends_without_touching_the_books(self):
        # D-214：电脑没扫成时答「失败」加「名单没变」：页面不再等，这台原来的账套一本不少；报空名单会全删掉
        from pearnly_core.cc_desktop import books, machine, rescan

        machine._heartbeat(self.office, {"companion_version": "1.12.78", "account_sets": [book_row()]})
        kept = books.readable(self.office.device)
        self.assertEqual(len(kept), 1)
        asked = rescan.request([self.office.device])[self.office.device]
        answer = {"companion_version": "1.12.78", "account_sets_unchanged": True, "master_refresh_scope": "endpoint",
                  "master_refresh_request_id": asked, "master_refresh_error": "ERR_MASTER_SCAN_FAILED"}
        for other in ({"master_refresh_request_id": "other"}, {"master_refresh_error": None}, {"account_sets_unchanged": None},
                      {"offline": True}):
            machine._heartbeat(self.office, {**answer, **other})
            self.assertEqual(rescan.pending([self.office.device]), [self.office.device], other)   # 这几样都不算答复
        machine._heartbeat(self.office, answer)
        self.assertEqual(rescan.pending([self.office.device]), [])
        self.assertEqual(books.readable(self.office.device), kept)

    def test_a_computer_that_never_takes_the_rescan_counts_as_gone(self):
        # 主会话 11-15 真机：CC 刚退出的几分钟内电脑还算在线，刷新干等满 60 秒。下发后 TAKE_WITHIN 秒还没来领就当不在线；
        # 领走了的（在扫）照旧等
        import time as clock

        from pearnly_core.cc_desktop import rescan

        rescan.request([self.office.device])
        soon, later = clock.time() + 1, clock.time() + rescan.TAKE_WITHIN + 1
        self.assertEqual(rescan.unreached([self.office.device], now=soon), [])
        self.assertEqual(rescan.unreached([self.office.device], now=later), [self.office.device])
        jobs.lease(self.office, {"max": 1, "agent_id": "c", "index_pending": []})          # 来领了：在扫，照旧等
        self.assertEqual(rescan.unreached([self.office.device], now=later), [])


class CloudLink(Base):
    """心跳的 ``link``（云端 Express 的来源标记，11-15 评估第 4、6 节）：经哪台电脑（桥）连上来、云端主机名，记在电脑行上只给
    显示用；只有明确的 ``cloud`` 才写、``none`` 清空，缺省与坏值不改，也绝不因为它拒收心跳。选目标账本的逻辑不看它。"""

    CLOUD = {"kind": "cloud", "via": " ACC-01\n ", "host": "z1.tsplus.example"}

    def setUp(self):
        super().setUp()
        office = self.register("staff@x", KEY_A)
        self.office = self.context(office["device"], "staff@x")

    def stored(self):
        row = fake.STATE.db.table(documents.DEVICE)[self.office.device]
        return tuple(row.get(key) or "" for key in link_contracts.FIELDS)

    def beat(self, **extra):
        from pearnly_core.cc_desktop import machine

        reply = machine._heartbeat(self.office, {"companion_version": "1.12.22", "max_payload_version": 18, **extra})
        self.assertIs(reply["ok"], True)
        return reply

    def test_the_pure_contract(self):
        self.assertEqual(link_contracts.stored(self.CLOUD),
                         {"link_kind": "cloud", "link_via": "ACC-01", "link_host": "z1.tsplus.example"})
        self.assertEqual(link_contracts.stored({"kind": "cloud", "via": 3, "host": ["x"]}),
                         {"link_kind": "cloud", "link_via": "", "link_host": ""})
        self.assertEqual(link_contracts.stored({"kind": "cloud", "via": "x" * 200})["link_via"], "x" * 80)
        self.assertEqual(link_contracts.stored({"kind": "none", "via": "ACC-01"}),
                         {"link_kind": "", "link_via": "", "link_host": ""})
        for value in (None, {}, {"kind": "local"}, {"kind": "Cloud"}, {"kind": None}, "cloud", ["cloud"], 1, True):
            self.assertIsNone(link_contracts.stored(value), value)
        self.assertEqual(link_contracts.view("cloud", "ACC-01", None), {"kind": "cloud", "via": "ACC-01", "host": ""})
        for kind in ("", None, "local"):
            self.assertIsNone(link_contracts.view(kind, "ACC-01", "z1"))
        self.assertFalse(link_contracts.changed(None, {}))
        self.assertTrue(link_contracts.changed(link_contracts.stored(self.CLOUD), {"link_kind": None}))

    def test_a_cloud_link_is_written_and_missing_or_junk_keeps_it(self):
        self.beat(link=self.CLOUD)
        self.assertEqual(self.stored(), ("cloud", "ACC-01", "z1.tsplus.example"))
        for junk in (None, {"kind": "local"}, {"kind": "CLOUD"}, "cloud", ["cloud"], 7, {"via": "ACC-02"}):
            with self.subTest(junk=junk):
                self.beat(link=junk)
                self.assertEqual(self.stored(), ("cloud", "ACC-01", "z1.tsplus.example"))
        self.beat()  # 旧版不报
        self.assertEqual(self.stored(), ("cloud", "ACC-01", "z1.tsplus.example"))

    def test_kind_none_clears_it_and_offline_leaves_it(self):
        self.beat(link=self.CLOUD)
        self.beat(offline=True, link={"kind": "none"})  # 报离线只清报到时间
        self.assertEqual(self.stored(), ("cloud", "ACC-01", "z1.tsplus.example"))
        self.beat(link={"kind": "none"})
        self.assertEqual(self.stored(), ("", "", ""))

    def test_a_book_is_cloud_only_when_every_reporting_computer_is(self):
        """账套的 ``source``（12-16 公司页、代录问话分本地 / 云端）：报它的电脑全是云端那份才是 cloud（共用 ``source_of``）。"""
        self.assertEqual(link_contracts.source_of([]), "local")
        self.assertEqual(link_contracts.source_of(["cloud", ""]), "local")
        self.assertEqual(link_contracts.source_of(["cloud", "cloud"]), "cloud")
        self.assertEqual(link_contracts.adapter_of("cloud"), "express_cloud")
        self.assertEqual(link_contracts.adapter_of("local"), "express")
        books.replace(self.office.device, [book_row()], devices.now())
        self.assertEqual([book["source"] for book in books.for_company(TAX, "00012")], ["local"])
        self.beat(link=self.CLOUD)
        self.assertEqual([book["source"] for book in books.for_company(TAX, "00012")], ["cloud"])
        self.assertEqual(books.find(books.for_company(TAX, "00012")[0]["key"])["source"], "cloud")
        dashed = TAX[:1] + "-" + TAX[1:]
        self.assertEqual(books.cloud_only([(TAX, "00012"), (dashed, "00012"), ("", "00012")]), {(TAX, "00012"), (dashed, "00012")})
        local = self.context(self.register("other@x", KEY_B)["device"], "other@x")
        books.replace(local.device, [book_row()], devices.now())
        self.assertEqual([book["source"] for book in books.for_company(TAX, "00012")], ["local"])
        self.assertEqual(books.cloud_only([(TAX, "00012")]), set())  # 有一台本地电脑也报：不是全在云端

    def test_a_superseded_old_book_is_not_listed_but_still_found(self):
        """「同名两本」（12-18）：旧电脑一周没心跳、同税号 + 分店 + 期初另有在线电脑报的一本时，列给产品挑的名单藏起旧本；
        按键照样找得到；旧电脑一回来照旧列出；没有在线的另一本、或期初不同的不藏。"""
        now = datetime(2026, 12, 14, 11, 12)
        table = fake.STATE.db.table(documents.DEVICE)
        old = self.office.device
        new = self.register("other@x", KEY_B)["device"]
        books.replace(old, [book_row(uid="vsn:1111/1")], devices.now())
        books.replace(new, [book_row(uid="vsn:2222/2")], devices.now())
        table[old]["modified"] = now - timedelta(days=8)
        table[new]["modified"] = now - timedelta(hours=1)
        listed = books.for_company(TAX, "00012", now=now)
        self.assertEqual([book["devices"] for book in listed], [[new]])
        stale = next(key for key in {row["book_key"] for row in fake.STATE.db.table(documents.BOOK).values()}
                     if key != listed[0]["key"])
        self.assertEqual(books.find(stale)["devices"], [old])
        table[old]["modified"] = now - timedelta(minutes=5)   # 旧电脑回来了
        self.assertEqual(len(books.for_company(TAX, "00012", now=now)), 2)
        table[old]["modified"] = now - timedelta(days=8)
        table[new]["modified"] = now - timedelta(days=9)      # 两台都不在线：都列（不替人猜哪本作废）
        self.assertEqual(len(books.for_company(TAX, "00012", now=now)), 2)
        table[new]["modified"] = now - timedelta(hours=1)
        books.replace(old, [{**book_row(uid="vsn:1111/1"), "period_start": "2025-01-01"}], devices.now())
        self.assertEqual(len(books.for_company(TAX, "00012", now=now)), 2)  # 期初不同 = 另一年度，不是同一本

    def test_a_cloud_computer_routes_like_any_other(self):
        self.beat()
        before = devices.peers()[self.office.device]
        self.beat(link=self.CLOUD)
        self.assertEqual(devices.peers()[self.office.device], before._replace(cloud=True))  # 只多一个记号，直写照样分派


class Requests(Base):
    def twice(self, first, **more):
        """两处同一刻请同一个请求号：第二处先查没有，插入前第一处的提交了（``first``：第一处那行改成什么样）。"""
        values = {"account_set": "X", "account_root": ""}
        made = requests.create("express_masters", "erp_masters:same", values, book_key="b", actor="")
        frappe.db.set_value(documents.REQUEST, made["request"], first)
        real = frappe.get_all
        def unseen(doctype, **how):
            return [] if (how.get("filters") or {}).get("request_key") else real(doctype, **how)
        with mock.patch.object(requests.request_wake, "ring") as ring, mock.patch.object(frappe, "get_all", unseen), \
                mock.patch.object(frappe.local, "message_log", ["earlier"], create=True):
            again = requests.create("express_masters", "erp_masters:same", values, book_key="b", actor="staff@x")
            self.assertEqual(frappe.local.message_log, ["earlier"])
        rows = [row for row in fake.STATE.db.table(documents.REQUEST).values() if row["request_key"] == "erp_masters:same"]
        self.assertEqual(len(rows), 1)
        return made, again, rows[0], ring.called

    def test_the_same_request_made_twice_at_once_is_one_request(self):
        """12-31 真机：写账准备与别处同一刻请电脑读同一本，后到的撞唯一键，整批写入失败。"""
        made, again, row, rang = self.twice({"status": "requested"})
        self.assertEqual((again["request"], again["status"], rang), (made["request"], "requested", False))

    def test_a_finished_one_made_at_the_same_moment_is_replaced_by_the_next_request(self):
        """刚建成就读失败的：这一次照样回它（换新要排他锁，几处同时撞上会互锁），下一次找不到未了结的，再建就是新的。"""
        made, again, row, rang = self.twice({"status": "failed", "code": "read_failed"})
        self.assertEqual((again["request"], again["status"], rang), (made["request"], "failed", False))
        self.assertIsNone(requests.find("express_masters", "erp_masters:same"))
        self.assertNotEqual(requests.create("express_masters", "erp_masters:same", {"account_set": "X", "account_root": ""},
                                            book_key="b", actor="staff@x")["request"], made["request"])

    def test_shared_kind_read_by_a_reaching_computer(self):
        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        self.assertEqual(requests.waiting("express_masters", key), {"reason": "unreachable"})
        self.report(office)
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.11.0")
        self.assertIsNone(requests.waiting("express_masters", key))
        created = requests.create("express_masters", "erp_masters:" + key, {"account_set": "X", "account_root": ""},
                                  book_key=key, actor="Administrator")
        lease = requests.lease_next(office, {"version": "1.11.0", "kinds": ["express_masters"], "device": "PC"})
        item = lease["request"]
        self.assertEqual((item["id"], item["params"]["account_set"]), (created["request"], PATH))
        content = b"hello masters"
        done = requests.complete(office, {"request": item["id"], "handle": item["handle"], "ok": True, "offset": 0,
                                          "content": base64.b64encode(content).decode(), "final": True,
                                          "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                                          "meta": {}})
        self.assertEqual(done["status"], "done")
        self.assertEqual(requests.result(item["id"])[0], content)

    def test_a_remote_request_is_taken_beside_a_read_still_in_hand_and_both_are_handed_in(self):
        """CC 读大账套时，同一把密钥另有一条线程只来领远程控制（ADR-030）：两件同时在手，各自交回都成；读账套那件的租约不变，这台照旧在线。"""
        from pearnly_core.remote import access as remote_access

        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        self.report(office)
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.12.78")
        read = requests.create("express_masters", "erp_masters:" + key, {"account_set": "X", "account_root": ""},
                               book_key=key, actor="Administrator")
        reading = requests.lease_next(office, {"version": "1.12.78", "kinds": ["express_masters"], "device": "PC"})["request"]
        self.assertEqual(reading["id"], read["request"])
        table, fields = fake.STATE.db.table(documents.REQUEST), ("status", "lease_handle", "lease_device", "lease_expires_at")
        held = [table[reading["id"]][field] for field in fields]
        with mock.patch.object(remote_access, "ready", lambda *a: True):
            asked = requests.create("remote_control", "remote:k1", {"action": "open"}, actor="staff@x", target_device=office.device)
            remote = requests.lease_next(office, {"version": "1.12.78", "kinds": ["remote_control"], "device": "PC"})["request"]
        self.assertEqual((remote["id"], remote["kind"]), (asked["request"], "remote_control"))
        self.assertEqual([table[reading["id"]][field] for field in fields], held)
        self.assertTrue(devices.peers()[office.device].online)
        for leased, content in ((remote, b"sealed"), (reading, b"books")):  # 后领的先交
            done = requests.complete(office, {"request": leased["id"], "handle": leased["handle"], "ok": True, "offset": 0,
                                              "content": base64.b64encode(content).decode(), "final": True, "size": len(content),
                                              "sha256": hashlib.sha256(content).hexdigest(), "meta": {}})
            self.assertEqual(done["status"], "done")

    def test_a_peek_on_the_guide_card_never_asks_a_computer_to_read(self):
        # 车 2（12-18）：CC 引导卡「只看」那一次（`write_precheck.peek`）判定途中不建读请求、不叫醒电脑；结束整笔回滚
        from pearnly_core.write_precheck import peek

        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        self.report(office)
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.11.0")
        rolled = []
        with mock.patch.object(frappe.db, "rollback", lambda *a, **k: rolled.append(1), create=True):
            with peek.only_look():
                created = requests.create("express_masters", "erp_masters:" + key, {"account_set": "X", "account_root": ""},
                                          book_key=key, actor="Administrator")
        self.assertEqual(created, {"request": "", "status": "requested"})
        self.assertEqual(rolled, [1])
        self.assertFalse(peek.active())
        self.assertIsNone(requests.lease_next(office, {"version": "1.11.0", "kinds": ["express_masters"], "device": "PC"})
                          .get("request"))

    def test_the_product_hears_a_finished_read_at_once_and_its_error_does_not_fail_the_hand_in(self):
        # 12-15 账套盯守：读好的那一刻交给产品（ERP 当场排落库），产品出错不让电脑的这次交结果失败
        from unittest import mock

        from pearnly_core.cc_desktop import products

        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        self.report(office)
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.11.0")
        heard = []

        def done(kind, book_key):
            heard.append((kind, book_key))
            raise RuntimeError("product broke")

        for round_ in range(2):
            requests.create("express_masters", f"erp_masters:{key}:{round_}", {"account_set": "X", "account_root": ""},
                            book_key=key, actor="Administrator")
            item = requests.lease_next(office, {"version": "1.11.0", "kinds": ["express_masters"],
                                                "device": "PC"})["request"]
            content = b"masters"
            logged = []
            with mock.patch.object(products, "request_done", done), \
                    mock.patch.object(frappe, "log_error", lambda **kw: logged.append(kw["title"]), create=True), \
                    mock.patch.object(frappe, "get_traceback", lambda: "tb", create=True):
                reply = requests.complete(office, {"request": item["id"], "handle": item["handle"], "ok": True,
                                                   "offset": 0, "content": base64.b64encode(content).decode(),
                                                   "final": True, "size": len(content),
                                                   "sha256": hashlib.sha256(content).hexdigest(), "meta": {}})
            self.assertEqual(reply["status"], "done")
            self.assertEqual(logged, ["CC request done hook failed"])
        self.assertEqual(heard, [("express_masters", key)] * 2)

    def test_a_finished_read_is_taken_once_and_its_file_is_removed_only_after_commit(self):
        # 11-28 并发冲突 ④ C1：两路同时取同一件，只有一路拿到；回滚时文件还在（下一轮照样能取），提交后才删
        from pearnly_core.cc_desktop import store

        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        self.report(office)
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.11.0")
        created = requests.create("express_masters", "erp_masters:" + key, {"account_set": "X", "account_root": ""},
                                  book_key=key, actor="Administrator")
        self.assertIsNone(requests.take(created["request"]))  # 还没读好
        item = requests.lease_next(office, {"version": "1.11.0", "kinds": ["express_masters"], "device": "PC"})["request"]
        content = b"ar open"
        requests.complete(office, {"request": item["id"], "handle": item["handle"], "ok": True, "offset": 0,
                                   "content": base64.b64encode(content).decode(), "final": True, "size": len(content),
                                   "sha256": hashlib.sha256(content).hexdigest(), "meta": {"rows": 1}})
        self.assertEqual(requests.take(item["id"]), (content, {"rows": 1}))
        self.assertIsNone(requests.take(item["id"]))  # 另一路：行已删
        self.assertEqual(store.read(item["id"]), content)  # 还没提交：文件在
        frappe.db.rollback()
        self.assertEqual(store.read(item["id"]), content)  # 回滚：不删
        # 替身的回滚不还原行（真库里行也回来了）：补回这一行再取
        documents.new(documents.REQUEST, item["id"], {"request_key": "erp_masters:" + key, "kind": "express_masters",
                                                       "book_key": key, "status": "done", "received_bytes": len(content)})
        self.assertEqual(requests.take(item["id"])[0], content)
        frappe.db.commit()
        self.assertIsNone(store.read(item["id"]))


    def test_update_needed_only_when_every_reaching_computer_is_too_old(self):
        """11-30 train-1130 副本：两台电脑够得到同一份账套（同一账套键），1.12.26 那台一时没心跳、旧的那台在线，收款引导误报
        「CC 桌面版需更新」。够得到的里有版本够的、只是离线 → offline（电脑未连接）；全都太旧才 update_needed。"""
        from pearnly_core.cc_desktop.wire import route_contracts

        key, params = "k" * 40, {"account_set": "X", "customer": "C1", "offsets": True}   # 要 1.12.26

        def ask(machines):
            peers = {name: route_contracts.Peer(online=online) for name, (version, online) in machines.items()}
            with mock.patch.object(requests.devices, "peers", return_value=peers), \
                    mock.patch.object(requests.books, "reachers", return_value={key: sorted(machines)} if machines else {}), \
                    mock.patch.object(requests.devices, "versions_of",
                                      side_effect=lambda names: {name: machines[name][0] for name in names}):
                return requests.waiting("express_ar_open", key, params=params)

        self.assertEqual(ask({"NEW": ("1.12.26", False), "OLD": ("1.12.19", True)}), {"reason": "offline"})  # 一新离线一旧在线
        self.assertEqual(ask({"A": ("1.12.25", True), "B": ("1.12.19", False)}), {"reason": "update_needed"})  # 全都太旧
        self.assertIsNone(ask({"NEW": ("1.12.26", True), "OLD": ("1.12.19", True)}))  # 新的在线
        self.assertEqual(ask({}), {"reason": "unreachable"})  # 没有电脑够得到
        self.assertEqual(ask({"NEW": ("1.12.26", False)}), {"reason": "offline"})  # 全离线照旧

    def test_a_request_with_a_later_parameter_goes_only_to_a_version_that_knows_it(self):
        # express_ar_open 带 docnums（按单号查发票状态，1.12.22）：旧版不认多出来的参数会回 params_invalid
        minimum = requests.contracts.minimum
        self.assertEqual(minimum("express_ar_open", {"customer": "C1"}), "1.12.20")
        self.assertEqual(minimum("express_ar_open", {"docnums": ["IV1"]}), "1.12.22")
        self.assertEqual(minimum("express_masters", {"docnums": ["IV1"]}), "1.10.0")
        # 这个替身站点只装了 express_masters 这一种：把同一条规则挂到它身上验派发
        later = {"express_masters": {"docnums": "1.12.22"}}
        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        self.report(office)
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.12.21")
        params = {"account_set": "X", "account_root": "", "docnums": ["IV1"]}
        with mock.patch.dict(requests.contracts.PARAM_MIN_COMPANION, later):
            self.assertEqual(requests.waiting("express_masters", key, params=params), {"reason": "update_needed"})
            self.assertIsNone(requests.waiting("express_masters", key, params={"account_set": "X", "account_root": ""}))
            created = requests.create("express_masters", "erp_masters:" + key, params, book_key=key, actor="Administrator")
            old = requests.lease_next(office, {"version": "1.12.21", "kinds": ["express_masters"], "device": "PC"})
            self.assertIsNone(old["request"])
            new = requests.lease_next(office, {"version": "1.12.22", "kinds": ["express_masters"], "device": "PC"})
        self.assertEqual((new["request"]["id"], new["request"]["params"]["docnums"]), (created["request"], ["IV1"]))

    def test_a_new_request_wakes_the_computers_that_reach_its_book_once(self):
        # 11-15：LINE 选完公司马上选客户，预热读回要等电脑下一次空闲问（15 秒）。领单（3 秒）回复带 requests_waiting 叫它马上来
        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        self.report(office)
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.12.22")
        body = {"max": 1, "agent_id": "c", "index_pending": []}
        self.assertNotIn("requests_waiting", jobs.lease(office, body))
        requests.create("express_masters", "erp_masters:" + key, {"account_set": "X", "account_root": ""},
                        book_key=key, actor="Administrator")
        self.assertIs(jobs.lease(office, body)["requests_waiting"], True)
        self.assertNotIn("requests_waiting", jobs.lease(office, body))  # 一次性：叫过就清

    def test_a_choice_for_a_held_operator_box_reaches_only_a_cc_that_reads_it_once(self):
        # 1.12.23 ④：人在对话里选了留着的框的某个钮 → 那台电脑下一次领单带 operator_controls；1.12.22 不认，不发
        from pearnly_core.cc_desktop import operator_controls

        made = self.register("staff@x", KEY_A)
        office = self.context(made["device"], "staff@x")
        self.report(office)
        body = {"max": 1, "agent_id": "c", "index_pending": []}
        item = {"action": "answer", "batch": "b-1", "doc": "PUR-1", "digest": "0123456789abcdef", "button": "แบบ ข"}
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.12.22")
        self.assertTrue(operator_controls.send(office.device, "b-1", "PUR-1", "answer", "0123456789abcdef", "แบบ ข"))
        self.assertNotIn("operator_controls", jobs.lease(office, body))
        frappe.db.set_value(documents.DEVICE, office.device, "companion_version", "1.12.23")
        self.assertEqual(jobs.lease(office, body)["operator_controls"], [item])
        self.assertNotIn("operator_controls", jobs.lease(office, body))  # 取过就清
        self.assertFalse(operator_controls.send(office.device, "b-1", "PUR-1", "answer", "short", "แบบ ข"))


class DeviceRouting(Base):
    """派给哪台电脑（用户 12-14）：同一账号登录两台（HERE 是他此刻在用的、MINE 是他另一台），同事一台（COLLEAGUE）。模拟电脑
    走真实的领单 / 回执 / 领请求 / 交结果接口；「此刻在用的这台」= 心跳报的页面编号 + 他最后在用的页面（缓存，同真站点）。"""

    KEY_C = "c" * 43

    def setUp(self):
        super().setUp()
        self.here = self.context(self.register("staff@x", KEY_A)["device"], "staff@x")
        self.mine = self.context(self.register("staff@x", KEY_B)["device"], "staff@x")
        self.colleague = self.context(self.register("other@x", self.KEY_C)["device"], "other@x")
        for context in (self.here, self.mine, self.colleague):
            self.report(context)
            frappe.db.set_value(documents.DEVICE, context.device, "companion_version", "1.12.27")
        # HERE 的 CC 窗口开着他的对话页：心跳带上页面编号，他最后在用的页面就是它
        devices.record_report(self.here, page="page-here")
        self.at("page-here")

    def at(self, page):
        fake.STATE.cache["pearnly_assistant:attention_last:staff@x"] = page

    def lease(self, context):
        return [job["log_id"] for job in jobs.lease(context, {"max": 1, "agent_id": "c", "index_pending": []})["jobs"]]

    def ack(self, context, log_id, **kw):
        body = {"log_id": log_id, "result": "success", "express_docnum": "IV691214-001", "error": None,
                "agent_id": "c", "meta": {}}
        body.update(kw)
        return jobs.acknowledge(context, body)

    def fresh(self, job, seconds_ago=0):
        """这件刚排上 / 刚回到排队（库里 ``modified`` 是站点时区）。"""
        from zoneinfo import ZoneInfo

        local = datetime.now(ZoneInfo("Asia/Bangkok")).replace(tzinfo=None) - timedelta(seconds=seconds_ago)
        fake.STATE.db.table(documents.JOB)[job]["modified"] = local

    def offline(self, context):
        fake.STATE.db.table(documents.DEVICE)[context.device]["last_seen_at"] = \
            devices.now() - timedelta(seconds=contracts.ONLINE_SECONDS + 60)

    def stand_in(self):
        fake.STATE.hooks["pearnly_cc_desktop"]["stand_in"] = ["t.stand_in"]
        fake.STATE.attrs["t.stand_in"] = lambda user, view: True

    # ── 写账 ──

    def test_the_computer_he_is_at_writes_and_his_other_one_waits_at_most_fifteen_seconds(self):
        job = self.enqueue()["job"]
        self.fresh(job)
        self.assertEqual(self.lease(self.mine), [])       # 他另一台先来：让给他在用的这台
        self.assertEqual(self.lease(self.colleague), [])  # 同事的电脑：不归它（11-17 口径不变）
        self.assertEqual(self.lease(self.here), [job])
        self.assertEqual(fake.STATE.db.table(documents.JOB)[job]["lease_device"], self.here.device)
        # 让的那台一直没来：过了 15 秒谁来谁写，不卡住
        other = self.enqueue(name="SD-2", key=self.changes[-1]["book_key"])["job"]
        self.ack(self.here, job)
        self.fresh(other, seconds_ago=route_contracts.PREFER_SECONDS + 1)
        self.assertEqual(self.lease(self.mine), [other])

    def test_when_he_works_in_a_browser_any_of_his_computers_writes_at_once(self):
        self.at("page-browser")  # 浏览器 / 手机 / LINE：不在任何一台 CC 的窗口里
        job = self.enqueue()["job"]
        self.fresh(job)
        self.assertEqual(self.lease(self.mine), [job])

    def test_the_computer_he_is_at_offline_or_unable_to_reach_the_book_holds_nothing_up(self):
        job = self.enqueue()["job"]
        self.fresh(job)
        self.offline(self.here)
        self.assertEqual(self.lease(self.mine), [job])
        self.ack(self.mine, job)
        books.replace(self.here.device, [], devices.now())  # 这台在线、却够不到这份账套
        frappe.db.set_value(documents.DEVICE, self.here.device, "last_seen_at", devices.now())
        second = self.enqueue(name="SD-2")["job"]
        self.fresh(second)
        self.assertEqual(self.lease(self.mine), [second])

    def test_a_failed_write_goes_to_his_other_computer_first_and_comes_back_only_if_none_is_left(self):
        job = self.enqueue()["job"]
        self.fresh(job)
        self.assertEqual(self.lease(self.here), [job])
        self.assertEqual(self.ack(self.here, job, result="failed", express_docnum=None, error="boom")["status"], "pending")
        self.fresh(job)
        self.assertEqual(self.lease(self.here), [])        # 刚在这台失败：先让给他另一台
        self.assertEqual(self.lease(self.mine), [job])
        self.ack(self.mine, job, result="failed", express_docnum=None, error="boom")
        self.fresh(job)
        self.offline(self.here)
        self.assertEqual(self.lease(self.mine), [job])     # 没有别的在线电脑：还是它再试（3 次转人工照旧）

    def test_waiting_for_the_book_is_not_a_failure_of_that_computer(self):
        job = self.enqueue()["job"]
        self.fresh(job)
        self.lease(self.here)
        self.ack(self.here, job, result="failed", express_docnum=None, error="[ACCOUNT_WRITER_BUSY] busy",
                 outcome="waiting_lock")
        row = fake.STATE.db.table(documents.JOB)[job]
        row["lease_expires_at"] = devices.now() - timedelta(seconds=1)  # 歇够了
        self.fresh(job)
        self.assertEqual(self.lease(self.here), [job])     # 等账套是整本账套的事：不换台

    # ── 代录钉一台（用户 10-16「谁的活谁的电脑做」；12-22 真机：同一本账套挂两台，单子落到另一台）──

    def operate(self, name="SD-1", chosen="", actor="staff@x", version=16):
        """ERP 交代录单那一步：先定钉哪台，再入队（`express.push._send`）。"""
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        pinned = jobs.pin(actor, key, chosen=chosen, version=version)
        job = jobs.enqueue(source_doctype="ERP Sales Document", source_name=name, request_key="erp-op:" + name, actor=actor,
                           book_key=key, payload={"entry_mode": "operator", "operator": {}, "account_set": "X",
                                                  "payload_version": version}, payload_version=version, label=name,
                           route_device=pinned)["job"]
        return job, pinned

    def newest(self, version=30):
        for context in (self.here, self.mine, self.colleague):
            frappe.db.set_value(documents.DEVICE, context.device, "max_payload_version", version)

    def test_an_operator_batch_goes_only_to_the_computer_it_was_started_on(self):
        self.newest()
        self.stand_in()
        first, pinned = self.operate()
        second, again = self.operate("SD-2")
        self.assertEqual((pinned, again), (self.here.device,) * 2)
        for job in (first, second):
            self.fresh(job, seconds_ago=route_contracts.PREFER_SECONDS + 600)  # 让 15 秒早过了：照样只归这台
        for other in (self.mine, self.colleague):
            self.assertEqual(self.lease(other), [])
        self.assertEqual(self.lease(self.here), [first])
        # 没录成退回排队：仍归这台，不换台重录
        self.ack(self.here, first, result="failed", express_docnum=None, error="boom")
        self.fresh(first, seconds_ago=600)
        self.assertEqual(self.lease(self.mine), [])
        self.assertEqual(self.lease(self.here), [first])
        self.ack(self.here, first)
        self.assertEqual(self.lease(self.mine), [])
        self.assertEqual(self.lease(self.here), [second])

    def test_an_operator_job_waits_for_its_computer_while_it_is_off(self):
        self.newest()
        self.stand_in()
        job, _pinned = self.operate()
        self.offline(self.here)
        self.fresh(job, seconds_ago=3600)
        for other in (self.mine, self.colleague):
            self.assertEqual(self.lease(other), [])
        self.assertEqual(jobs.waiting_computer(job), "OFFICE-PC")      # 单据页「等待电脑 · 名称」
        self.assertEqual(jobs.offline_label(self.here.device), "OFFICE-PC")
        self.assertIsNone(jobs.offline_label(self.mine.device))
        # 转人工后再排一次（人处理好了）：还是那台
        frappe.db.set_value(documents.DEVICE, self.here.device, "last_seen_at", devices.now())
        self.assertEqual(self.lease(self.here), [job])
        for _ in range(3):
            self.ack(self.here, job, result="failed", express_docnum=None, error="boom")
            self.lease(self.here)
        self.assertEqual(fake.STATE.db.table(documents.JOB)[job]["status"], "manual")
        jobs.retry(job)
        self.assertEqual(self.lease(self.mine), [])
        self.assertEqual(self.lease(self.here), [job])

    def test_started_in_a_browser_it_follows_the_direct_rule_and_a_task_keeps_its_computer(self):
        self.newest()
        self.at("page-browser")
        self.offline(self.here)
        _job, pinned = self.operate()
        self.assertEqual(pinned, self.mine.device)                      # 他自己在线的那台
        self.assertEqual(self.operate("SD-2", chosen=self.here.device)[1], self.here.device)  # 任务已钉过的：关着也不换
        # 都关着（主会话 12-22）：仍钉他自己的、等它上线，同事在线也不替；几台里取上次给他录单的那台
        self.stand_in()
        self.offline(self.mine)
        for last in (self.mine, self.here):
            table = fake.STATE.db.table(documents.JOB)
            table["prev"] = {"name": "prev", "status": "success", "actor": "staff@x", "last_device": last.device, "modified": "2099-01-01"}
            waiting, pinned = self.operate("SD-" + last.device)
            self.assertEqual(pinned, last.device)
            self.assertEqual(self.lease(self.colleague), [])
            self.assertEqual(jobs.waiting_computer(waiting), "OFFICE-PC")

    def test_a_member_with_no_computer_follows_the_direct_rule_and_one_whose_computers_cannot_write_is_told(self):
        self.newest()
        self.stand_in()
        self.assertFalse(jobs.has_computer("boss@x"))                   # 只用手机的成员
        job, pinned = self.operate(actor="boss@x")
        self.assertEqual(pinned, "")
        self.fresh(job, seconds_ago=60)
        self.assertEqual(self.lease(self.colleague), [job])             # 照直写：能替他写的电脑写
        self.ack(self.colleague, job)
        self.assertTrue(jobs.has_computer("staff@x"))
        for context in (self.here, self.mine):
            books.replace(context.device, [], devices.now())
        self.assertIsNone(jobs.pin("staff@x", contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))))

    def test_a_computer_that_cannot_write_the_book_or_the_version_is_not_pinned(self):
        self.newest()
        books.replace(self.here.device, [], devices.now())
        self.assertEqual(self.operate()[1], self.mine.device)
        self.report(self.here)
        frappe.db.set_value(documents.DEVICE, self.here.device, "max_payload_version", 4)  # 旧版不会代录
        self.assertEqual(self.operate("SD-2")[1], self.mine.device)

    def test_someone_at_the_pinned_computer_is_still_asked_about_a_busy_book(self):
        self.newest()
        self.operate()
        [job] = jobs.lease(self.here, {"max": 1, "agent_id": "c", "index_pending": []})["jobs"]
        self.assertTrue(job["attended"])                                # 不是定时任务：电脑前可能有人

    def test_disconnecting_the_pinned_computer_hands_its_waiting_documents_back_to_the_person_not_to_a_colleague(self):
        self.newest()
        self.stand_in()
        waiting, _p = self.operate()
        unknown, _p = self.operate("SD-2")
        fake.STATE.db.table(documents.JOB)[unknown]["reason"] = jobs.LOST  # 可能已写进账套：只认原来那台
        devices.leave(self.here)
        table = fake.STATE.db.table(documents.JOB)
        self.assertEqual((table[waiting]["status"], table[waiting]["reason"]), ("manual", jobs.NO_WRITER))
        self.assertEqual((table[unknown]["status"], table[unknown]["route_device"]), ("queued", self.here.device))
        self.offline(self.mine)
        for other in (self.mine, self.colleague):
            self.assertEqual(self.lease(other), [])
        # 再交：钉他自己的另一台，关着也不给同事
        again, pinned = self.operate("SD-3", chosen=self.here.device)
        self.assertEqual(pinned, self.mine.device)
        self.assertEqual(self.lease(self.colleague), [])
        # 他名下的都断开了：不算登记着电脑，同只用手机的成员
        devices.leave(self.mine)
        self.assertFalse(jobs.has_computer("staff@x"))
        self.assertEqual(self.operate("SD-4")[1], "")

    def test_a_cloud_computer_takes_no_operator_document_but_still_writes_directly(self):
        """12-22 用户定：代录不含云端 Express。同一本账本地、云端都报：按本地算，只钉本地那台；云端那台直写照旧。"""
        self.newest()
        self.stand_in()
        frappe.db.set_value(documents.DEVICE, self.mine.device, "link_kind", "cloud")
        self.offline(self.here)
        self.at("page-browser")
        _job, pinned = self.operate()
        self.assertEqual(pinned, self.here.device)                      # 他云端那台开着也不用，等本地那台
        frappe.db.set_value(documents.DEVICE, self.here.device, "link_kind", "cloud")
        self.assertIsNone(jobs.pin("staff@x", contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))))
        # 只用手机的成员没有电脑可钉：云端那台不替他代录，也不被这件挡住后面的直写
        frappe.db.set_value(documents.DEVICE, self.colleague.device, "link_kind", "cloud")
        waiting, pinned = self.operate("SD-2", actor="boss@x")
        self.assertEqual(pinned, "")
        direct = self.enqueue(name="SD-3", key=self.changes[-1]["book_key"], actor="boss@x")["job"]
        for job in (waiting, direct):
            self.fresh(job, seconds_ago=60)
        self.assertEqual(self.lease(self.colleague), [direct])

    def test_a_direct_job_is_still_not_pinned(self):
        job = self.enqueue()["job"]
        self.assertFalse(fake.STATE.db.table(documents.JOB)[job]["route_device"])

    def test_a_colleague_stands_in_only_when_none_of_his_computers_is_online(self):
        self.stand_in()
        job = self.enqueue()["job"]
        self.fresh(job)
        self.assertEqual(self.lease(self.colleague), [])
        self.offline(self.here)
        self.offline(self.mine)
        self.assertEqual(self.lease(self.colleague), [job])
        self.assertEqual(fake.STATE.db.table(documents.JOB)[job]["writer"], "other@x")

    def test_a_job_whose_result_is_unknown_still_goes_back_only_to_the_computer_that_had_it(self):
        # 防重写的底线：领走后结果不明，钉回原电脑；发起的这台在线也不给它，别的电脑也领不到
        self.at("page-mine")
        devices.record_report(self.mine, page="page-mine")
        devices.record_report(self.here, page="")
        job = self.enqueue()["job"]
        self.fresh(job, seconds_ago=route_contracts.PREFER_SECONDS + 1)
        self.assertEqual(self.lease(self.here), [job])
        row = fake.STATE.db.table(documents.JOB)[job]
        row["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.offline(self.here)
        self.fresh(job)
        self.assertEqual(self.lease(self.mine), [])
        self.assertEqual(self.lease(self.colleague), [])
        row = fake.STATE.db.table(documents.JOB)[job]
        self.assertEqual((row["route_device"], row["reason"]), (self.here.device, jobs.LOST))
        frappe.db.set_value(documents.DEVICE, self.here.device, "last_seen_at", devices.now())
        self.assertEqual(self.lease(self.here), [job])

    def test_the_heartbeat_keeps_the_page_of_the_window_and_offline_clears_it(self):
        page = lambda: fake.STATE.db.table(documents.DEVICE)[self.here.device].get("page_device")
        self.assertEqual(page(), "page-here")
        self.assertEqual(devices.origin("staff@x"), self.here.device)
        devices.record_report(self.here)                     # 旧版不报：不动
        self.assertEqual(page(), "page-here")
        devices.record_report(self.here, page="page-here", offline=True)
        self.assertEqual(page(), "")
        self.assertEqual(devices.origin("staff@x"), "")

    # ── 按需读 ──

    def masters(self):
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        return key, requests.create("express_masters", "erp_masters:" + key, {"account_set": "X", "account_root": ""},
                                    book_key=key, actor="staff@x")["request"]

    def take(self, context):
        found = requests.lease_next(context, {"version": "1.12.27", "kinds": ["express_masters"], "device": "PC"})
        return found["request"]

    def test_a_shared_read_goes_first_to_the_computer_he_is_at(self):
        _key, made = self.masters()
        self.assertIsNone(self.take(self.colleague))  # 公共资料以前谁先来谁读：现在先让给他在用的这台
        self.assertIsNone(self.take(self.mine))
        self.assertEqual(self.take(self.here)["id"], made)

    def test_a_read_nobody_took_for_fifteen_seconds_goes_to_whoever_comes(self):
        _key, made = self.masters()
        fake.STATE.db.table(documents.REQUEST)[made]["requested_at"] = \
            devices.now() - timedelta(seconds=route_contracts.PREFER_SECONDS + 1)
        self.assertEqual(self.take(self.colleague)["id"], made)

    def test_a_read_somebody_waits_for_goes_before_the_ones_the_system_queued(self):
        """D-190：重连后几十本主档的自动重读先排上，人后要的那件照样先读；人要的正是排着的那件时，把它提到前面。"""
        key = contracts.book_key(contracts.book_identity(PATH, "vsn:1234/5"))
        place = {"account_set": "X", "account_root": ""}
        queued = [requests.create("express_masters", f"erp_masters:auto{n}", place, book_key=key, actor="")["request"]
                  for n in range(3)]
        for n, name in enumerate(queued):
            fake.STATE.db.table(documents.REQUEST)[name]["requested_at"] = devices.now() - timedelta(seconds=200 - n)
        _key, asked = self.masters()
        self.assertEqual(self.take(self.here)["id"], asked)
        last = requests.find("express_masters", "erp_masters:auto2")
        self.assertFalse(last["waited"])
        requests.wanted(last, "staff@x")
        self.assertTrue(requests.find("express_masters", "erp_masters:auto2")["waited"])
        self.assertEqual(self.take(self.here)["id"], queued[2])
        self.assertEqual([self.take(self.here)["id"] for _ in range(2)], queued[:2])   # 没人等的照先后读完
        requests.wanted(requests.find("express_masters", "erp_masters:auto0"), "staff@x")   # 已经在读：不动
        self.assertEqual(fake.STATE.db.table(documents.REQUEST)[queued[0]]["actor"], "")

    def test_a_failed_read_moves_to_an_untried_computer_and_stops_only_when_all_failed(self):
        _key, made = self.masters()
        item = self.take(self.here)
        reply = requests.complete(self.here, {"request": item["id"], "handle": item["handle"], "ok": False,
                                              "code": "account_set_unreadable"})
        self.assertEqual(reply, {"status": "failed"})
        self.assertEqual(requests.status(made)["status"], "requested")      # 不判失败：换一台
        self.assertEqual(requests.status(made)["tried"], [self.here.device])
        self.assertIsNone(self.take(self.here))                              # 失败过的这台不再领
        second = self.take(self.mine)
        requests.complete(self.mine, {"request": second["id"], "handle": second["handle"], "ok": False,
                                      "code": "account_set_unreadable"})
        third = self.take(self.colleague)
        requests.complete(self.colleague, {"request": third["id"], "handle": third["handle"], "ok": False,
                                           "code": "account_set_unreadable"})
        done = requests.status(made)
        self.assertEqual((done["status"], done["code"]), ("failed", "account_set_unreadable"))  # 全部试过：照实停
        self.assertEqual(done["tried"], sorted([self.here.device, self.mine.device]))

    def test_a_computer_that_failed_reads_again_once_no_untried_one_is_online(self):
        # 审查第 1、2 条：换给的电脑都不在线时，读坏过的这台再来，不让这件挂到过期、丢掉真原因
        _key, made = self.masters()
        item = self.take(self.here)
        requests.complete(self.here, {"request": item["id"], "handle": item["handle"], "ok": False,
                                      "code": "account_unreadable"})
        self.offline(self.mine)
        self.offline(self.colleague)
        again = self.take(self.here)
        self.assertEqual(again["id"], made)
        requests.complete(self.here, {"request": again["id"], "handle": again["handle"], "ok": False,
                                      "code": "account_unreadable"})
        self.assertEqual((requests.status(made)["status"], requests.status(made)["code"]), ("failed", "account_unreadable"))

    def test_a_busy_account_set_is_read_again_by_the_same_computer_until_the_rounds_run_out(self):
        # 用户 12-16：账套被独占（Express 整理 / 压缩账套）放回排队自己再读，不记成这台试过；轮数用完才按失败（换台）收尾
        _key, made = self.masters()
        for round_ in range(request_contracts.BUSY_ROUNDS):
            item = self.take(self.here)
            self.assertEqual(item["id"], made, round_)
            requests.complete(self.here, {"request": item["id"], "handle": item["handle"], "ok": False,
                                          "code": "account_busy"})
            self.assertEqual((requests.status(made)["status"], requests.status(made)["tried"]), ("requested", []))
        self.assertEqual(fake.STATE.db.table(documents.REQUEST)[made]["busy_rounds"], request_contracts.BUSY_ROUNDS)
        item = self.take(self.here)
        requests.complete(self.here, {"request": item["id"], "handle": item["handle"], "ok": False, "code": "account_busy"})
        self.assertEqual(requests.status(made)["tried"], [self.here.device])

    def test_a_failure_that_is_the_same_on_every_computer_is_not_retried(self):
        _key, made = self.masters()
        item = self.take(self.here)
        requests.complete(self.here, {"request": item["id"], "handle": item["handle"], "ok": False,
                                      "code": "params_invalid"})
        self.assertEqual((requests.status(made)["status"], requests.status(made)["code"]), ("failed", "params_invalid"))

    def test_a_read_whose_computer_went_quiet_moves_on_after_its_lease(self):
        _key, made = self.masters()
        self.take(self.here)
        fake.STATE.db.table(documents.REQUEST)[made]["lease_expires_at"] = devices.now() - timedelta(seconds=1)
        self.offline(self.here)
        self.assertEqual(self.take(self.mine)["id"], made)

    def test_a_product_that_finds_the_result_unusable_asks_an_untried_computer(self):
        key, made = self.masters()
        self.take(self.here)
        tried = {self.here.device}
        self.assertTrue(requests.untried("express_masters", key, "staff@x", tried))
        again = requests.create("express_masters", "erp_masters:" + key, {"account_set": "X", "account_root": ""},
                                book_key=key, actor="staff@x", tried=sorted(tried))["request"]
        self.assertIsNone(self.take(self.here))
        self.assertEqual(self.take(self.mine)["id"], again)
        for context in (self.mine, self.colleague):
            self.offline(context)
        self.assertFalse(requests.untried("express_masters", key, "staff@x", tried))


class RemoteLogs(Base):
    """取一台电脑的日志（NLT #9）：只给管理员；定向给那台电脑（不看账套、不看在哪台登录过）；只有发起人看状态、下载，
    下载记审计；电脑没开 / 版本太旧不建请求。"""

    def setUp(self):
        super().setUp()
        from pearnly_core.cc_desktop import logs

        self.logs = logs
        fake.STATE.roles = {"boss@x": ["ERP Admin"]}
        made = self.register("staff@x", KEY_A)
        self.office = self.context(made["device"], "staff@x")
        other = self.register("other@x", KEY_B)
        self.other = self.context(other["device"], "other@x")
        for device in (self.office.device, self.other.device):
            frappe.db.set_value(documents.DEVICE, device, "companion_version", "1.12.27")
            frappe.db.set_value(documents.DEVICE, device, "last_seen_at", devices.now())
        frappe.session.user = "boss@x"

    def lease(self, context, version="1.12.27"):
        return requests.lease_next(context, {"version": version, "kinds": ["express_masters", "companion_logs"],
                                             "device": "PC"})["request"]

    def test_only_the_named_computer_takes_it_and_only_the_asker_downloads_it(self):
        made = self.logs.start(self.office.device, 24)
        self.assertEqual(made["status"], "requested")
        self.assertEqual(self.logs.start(self.office.device, "24"), self.logs.status(made["request"]) | {})  # 还在等：同一件
        self.assertIsNone(self.lease(self.other))  # 另一台领不到（它也没有账套）
        item = self.lease(self.office)
        self.assertEqual((item["kind"], item["params"], item["max_bytes"]), ("companion_logs", {"hours": 24}, 8 * 1024 * 1024))
        content = b"PK zip"
        requests.complete(self.office, {"request": item["id"], "handle": item["handle"], "ok": True, "offset": 0,
                                        "content": base64.b64encode(content).decode(), "final": True,
                                        "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
                                        "meta": {"hours": 24}})
        self.assertEqual(self.logs.status(item["id"])["status"], "done")
        frappe.local.response = types.SimpleNamespace()
        with mock.patch.object(self.logs, "audit") as audit:
            self.logs.download(item["id"])
        audit.assert_called_once_with("boss@x", "OFFICE-PC", self.office.device, item["id"])
        self.assertEqual((frappe.local.response.type, frappe.local.response.filecontent), ("download", content))
        self.assertEqual(frappe.local.response.filename, "cc-logs-OFFICE-PC-20261214-1112.zip")  # 站点本地时间（同 Cowork，12-14 E）
        self.assertEqual(requests.result(item["id"])[0], content)  # 下载不删：7 天内可再下
        fake.STATE.roles["boss2@x"] = ["System Manager"]
        frappe.session.user = "boss2@x"  # 另一个管理员也看不到别人发起的那份
        with self.assertRaises(frappe.PermissionError):
            self.logs.download(item["id"])

    def test_staff_cannot_ask_look_or_download(self):
        made = self.logs.start(self.office.device, 6)
        frappe.session.user = "staff@x"
        for call in (lambda: self.logs.start(self.office.device, 6), lambda: self.logs.status(made["request"]),
                     lambda: self.logs.download(made["request"])):
            with self.assertRaises(frappe.PermissionError):
                call()

    def test_an_offline_old_or_unknown_computer_or_odd_hours_makes_no_request(self):
        frappe.db.set_value(documents.DEVICE, self.office.device, "last_seen_at", devices.now() - timedelta(hours=1))
        self.assertEqual(self.logs.start(self.office.device, 24), {"reason": "offline"})
        frappe.db.set_value(documents.DEVICE, self.other.device, "companion_version", "1.12.26")
        self.assertEqual(self.logs.start(self.other.device, 24), {"reason": "update_needed"})
        with self.assertRaises(frappe.PermissionError):
            self.logs.start("nope", 24)
        with self.assertRaises(frappe.ValidationError):
            self.logs.start(self.other.device, 5)
        self.assertFalse(frappe.get_all(documents.REQUEST))

    def test_an_asker_no_longer_admin_gets_nothing_and_old_logs_are_swept_daily(self):
        made = self.logs.start(self.office.device, 24)
        fake.STATE.roles["boss@x"] = []  # 建好之后被取消管理员
        self.assertIsNone(self.lease(self.office))
        self.assertEqual(requests.record(made["request"]).status, "failed")
        fake.STATE.roles["boss@x"] = ["ERP Admin"]
        fresh = self.logs.start(self.other.device, 6)
        frappe.db.set_value(documents.REQUEST, made["request"], "requested_at", devices.now() - timedelta(days=8))
        self.logs.sweep()
        self.assertIsNone(requests.record(made["request"]))  # 一周前的删掉
        self.assertIsNotNone(requests.record(fresh["request"]))  # 新的留着

    def test_an_old_cc_that_does_not_declare_the_kind_never_gets_it(self):
        self.logs.start(self.office.device, 24)
        old = requests.lease_next(self.office, {"version": "1.12.26", "kinds": ["express_masters"], "device": "PC"})
        self.assertIsNone(old["request"])


class Machine(unittest.TestCase):
    def test_only_exact_pcc_requests_are_machine_requests(self):
        frappe.session.user = "Guest"
        token = contracts.new_token(contracts.new_device_name())

        def request(path=http_auth.PATHS["lease"], method="POST", header="Bearer " + token, cookies=None):
            return types.SimpleNamespace(path=path, method=method, headers={"Authorization": header},
                                         cookies=cookies or {}, args={}, form={})

        self.assertEqual(http_auth._envelope(request(), {}), token)
        for bad in (request(method="GET"), request(header="Bearer exp_CWEC-1_secret"),
                    request(path="/api/method/frappe.client.get_list"), request(cookies={"sid": "x"})):
            with self.assertRaises(http_auth.RequestContractError):
                http_auth._envelope(bad, {})

    def test_the_cc_desktop_calls_exactly_these_paths(self):
        tree = ast.parse((COMPANION / "channel.py").read_text(encoding="utf-8"))
        namespace = {}
        exec(compile(tree, "channel.py", "exec"), namespace)
        core = namespace["PATHS"]["core"]
        self.assertEqual({core[op] for op in ("heartbeat", "lease", "ack", "request_next", "request_complete",
                                               "leave", "mrerp_login", "operator_ai")}, set(http_auth.PATHS.values()))
        machine = ast.parse((ROOT / "apps/pearnly_core/pearnly_core/cc_desktop/machine.py").read_text(encoding="utf-8"))
        posted = {node.name for node in machine.body if isinstance(node, ast.FunctionDef)
                  and any("frappe.whitelist" in ast.unparse(d) and "'POST'" in ast.unparse(d)
                          for d in node.decorator_list)}
        self.assertEqual(posted, {method.rsplit(".", 1)[1] for method in http_auth.METHODS.values()})

    def test_the_wire_shape_is_the_cowork_one(self):
        job = queue_contracts.job("3c0d8c86-3f6b-4b1e-9d6f-8b7a9d9c1c11", {"history": "SD-1", "invoice_no": "SD-1",
                                                                          "frozen_payload": {"a": 1}}, True)
        self.assertEqual(set(job), {"log_id", "history_id", "invoice_no", "payload", "attended"})


class BookIdentity(unittest.TestCase):
    def test_the_same_folder_reported_under_another_spelling_is_the_same_book(self):
        # 10-25：同一本账套换了路径写法（自己的 C$ 共享 ↔ 本地路径、映射盘 ↔ UNC），ERP 公司选定的账套照样认得出：有文件号时只认文件号
        uid = "1416030B-000800000003B132"
        spellings = [r"C:\ACCOUNT\70EXP\DEMO01", r"\\DESKTOP-8BRD5AV\C$\account\70exp\demo01", r"S:\70EXP\DEMO01"]
        keys = {contracts.book_key(contracts.book_identity(path, uid)) for path in spellings}
        self.assertEqual(len(keys), 1)
        # 没有文件号（旧版 CC）才按路径
        self.assertNotEqual(contracts.book_identity(spellings[0]), contracts.book_identity(spellings[1]))


def _operator_contracts():
    """代录契约（纯常量，不经 express_operator 包的 __init__）。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "operator_contracts_for_receipts", ROOT / "apps/pearnly_core/pearnly_core/express_operator/contracts.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OperatorReasonTests(unittest.TestCase):
    """代录回执（``[OPERATOR_<原因>] <说明>``，CC 桌面版 1.12.15 起说明以 AI 接手的结论原文开头、最多 2000 字）整段存下，
    站点卡片才看得到完整结论（11-05 真机：截到 500 / 140 / 80 只剩「无法识别的 Express 画面」）；其它回报仍截 500。"""

    def test_an_operator_receipt_keeps_the_whole_ai_conclusion_and_others_still_stop_at_500(self):
        conclusion = "ai: " + "未能打开单据窗口。" * 180  # 约 1600 字
        error = "[OPERATOR_UNKNOWN_SCREEN] " + conclusion
        for outcome in ("needs_review", None):
            state = ack_rules.acknowledgement(branch="legacy", attempt=3, success=False, outcome=outcome, error=error)
            self.assertEqual(state.reason, error)
        self.assertEqual(len(ack_rules.reason_text("[OPERATOR_X] " + "y" * 3000)), ack_rules.OPERATOR_REASON_MAX)
        for other in ("x" * 600, "[DBF_WRITE_FAILED] " + "x" * 600, "[FIELD_TOO_LONG] " + "x" * 600):
            self.assertEqual(ack_rules.acknowledgement(branch="legacy", attempt=3, success=False, outcome="needs_review",
                                                       error=other).reason, other[:500])
            self.assertEqual(ack_rules.acknowledgement(branch="legacy", attempt=3, success=False, error=other).reason,
                             other[:500])

    def test_the_receipt_refusals_go_to_a_person_without_retries(self):
        """收款单 RE 的四个拒收码（契约小写）：带 needs_review 或只带码（老写法）都直接转人工，不按普通失败重试。"""
        for code in ("already_collected", "invoice_not_found", "receipt_type_invalid", "cash_account_missing"):
            self.assertIn(code, ack_rules.NEEDS_PERSON_CODES)
            reason = f"[{code}] receipt ERC-1 refused"
            self.assertEqual(ack_rules.error_code(reason), code)
            for outcome in ("needs_review", None):
                state = ack_rules.acknowledgement(branch="legacy", attempt=1, success=False, outcome=outcome, error=reason)
                self.assertEqual((state.status, state.retry, state.attempt), ("manual", False, 1))
        state = ack_rules.acknowledgement(branch="legacy", attempt=1, success=False, error="[DBF_WRITE_FAILED] x")
        self.assertEqual((state.status, state.retry), ("pending", True))  # 普通失败照旧重试

    def test_master_and_stock_refusals_go_to_a_person_without_retries(self):
        """覆盖表 G-B3（引导式录入第 1 期）：主档不在 / 仓不在仓库表 / 入库失败 / 科目码是库存品——重试结论一样，直接转人工，不白重试 3 次。"""
        for code in ("SUPPLIER_NOT_IN_APMAS", "CUSTOMER_NOT_IN_ARMAS", "ERR_LOCATION", "STOCK_IN_FAILED",
                     "ACCOUNT_CODE_IS_STOCK_ITEM"):
            self.assertIn(code, ack_rules.NEEDS_PERSON_CODES)
            state = ack_rules.acknowledgement(branch="legacy", attempt=1, success=False, error=f"[{code}] x")
            self.assertEqual((state.status, state.retry, state.attempt), ("manual", False, 1), code)

    def test_every_store_on_the_way_to_the_card_holds_the_whole_receipt(self):
        operator = _operator_contracts()

        root = pathlib.Path(__file__).resolve().parents[1] / "apps"
        self.assertEqual(operator.REASON_MAX, ack_rules.OPERATOR_REASON_MAX)
        for path in ("pearnly_cowork/pearnly_cowork/pearnly_cowork/doctype/cowork_push_record/cowork_push_record.json",
                     "pearnly_core/pearnly_core/pearnly_core/doctype/pearnly_express_operator_task_document/"
                     "pearnly_express_operator_task_document.json",
                     "pearnly_core/pearnly_core/pearnly_core/doctype/pearnly_cc_job/pearnly_cc_job.json",
                     "pearnly_cowork/pearnly_cowork/pearnly_cowork/doctype/cowork_ocr_history/cowork_ocr_history.json",
                     "pearnly_erp_portal/pearnly_erp_portal/pearnly_erp_portal/doctype/purchase_document/purchase_document.json"):
            fields = {f["fieldname"]: f for f in __import__('json').loads((root / path).read_text(encoding="utf-8"))["fields"]}
            field = fields.get("reason") or fields.get("last_push_reason") or fields["ledger_reason"]
            self.assertIn(field["fieldtype"], ("Small Text", "Text", "Long Text"), path)
        push_state = (root / "pearnly_cowork/pearnly_cowork/history/push_state.py").read_text(encoding="utf-8")
        self.assertIn(f"REASON_MAX = {ack_rules.OPERATOR_REASON_MAX}\n", push_state)
        self.assertIn("reason = (row.reason or '')[:REASON_MAX]", push_state)
        erp = (root / "pearnly_erp_portal/pearnly_erp_portal/express/push.py").read_text(encoding="utf-8")
        self.assertIn('str(view.get("reason") or "")[:ack_rules.OPERATOR_REASON_MAX]', erp)




class Installer(unittest.TestCase):
    """安装包地址共用一份（盘点 2026-11-08 P2-2）：共用通道与 Cowork 的接口出同一个结果；对话页（Windows 浏览器的「下载 CC 桌面版」、
    设置里没有电脑时的下载按钮）一律调共用通道的，ERP 员工也看得到。"""

    def test_one_installer_for_both_products(self):
        from pearnly_core.cc_desktop import release

        self.assertEqual(release.installer({}), {"url": release.INSTALLER_URL, "version": "", "configured": True})
        self.assertEqual(release.installer({"pearnly_cowork_agent_installer": " https://x/y.exe ",
                                            "pearnly_cowork_agent_version": "1.2.3"}),
                         {"url": "https://x/y.exe", "version": "1.2.3", "configured": True})
        core = (ROOT / "apps/pearnly_core/pearnly_core/cc_desktop/api.py").read_text(encoding="utf-8")
        self.assertIn('@frappe.whitelist(methods=["GET"])\ndef installer():', core)
        self.assertIn("return release.installer(frappe.conf)", core)
        cowork = (ROOT / "apps/pearnly_cowork/pearnly_cowork/companion/api.py").read_text(encoding="utf-8")
        self.assertIn("return release.installer(frappe.conf)", cowork)
        self.assertNotIn("conf.get('pearnly_cowork_agent_installer')", cowork)  # 不再各读一份配置
        src = ROOT / "frontend/assistant/src"
        install = (src / "lib/install.ts").read_text(encoding="utf-8")
        self.assertIn('(isWindows() && (product === "cowork" || product === "erp")) return "desktop"', install)
        for path in ("lib/install.ts", "components/settings.tsx"):
            text = (src / path).read_text(encoding="utf-8")
            self.assertIn('"pearnly_core.cc_desktop.api.installer"', text)
            self.assertNotIn("pearnly_cowork.companion.api.installer", text)

if __name__ == "__main__":
    unittest.main()
