"""Code 版 CC 的后端（评估 docs/work/2026-11-04-cc-code-style.md 第 4、5、6 节，主会话 11-04 审定）：

- B1 任务上传记录（``express_operator.uploads.record`` / ``api.intake(task=…)``）：先核对本人、同公司、请求键、没记满再交识别；
  同一请求键只记一行；产品不收上传不记；
- B2 ``task_uploads``：每份上传的状态——排队中、识别中 n/m、已识别（识别出的单在不在任务月份、在不在资料里）、失败（带码）、
  读不到；只给本人；``batches`` 只现读在途的几份；Cowork 的识别记录怎么折成这几种状态（``operator_source.upload_state``）；
- B3 待处理按「公司 · 月份」（``assistant.contracts.pending_months`` + ``sessions.pending_months``）：本人这家这个月最近的对话；
- B4 预检写进哪份账套：产品给原料、共用层合成 ``targets`` / ``target``；ERP 按准备选出的账套、Cowork 按推送准备冻结的账套。
B5（识别完的实时事件）沿用共用识别队列已有的 ``pearnly_ocr_work``，这里核对它确实在有结论时推给提交人。

    python3 tests/test_express_operator_code_cc.py
"""
import ast
import datetime
import importlib
import importlib.util
import io
import json
import sys
import types
import contextlib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "apps/pearnly_core/pearnly_core"


def _load(name, path, modules=None):
    with mock.patch.dict(sys.modules, modules or {}):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return module


class Row(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def set(self, key, value):
        self[key] = value


class Throw(Exception):
    pass


class PermissionError_(Throw):
    pass


class DoesNotExistError_(Throw):
    pass


class ValidationError_(Throw):
    pass


def fake_frappe(state):
    frappe = types.ModuleType("frappe")
    frappe._dict = Row
    frappe.PermissionError, frappe.DoesNotExistError, frappe.ValidationError = (
        PermissionError_, DoesNotExistError_, ValidationError_)
    frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
    frappe.TimestampMismatchError = type("TimestampMismatchError", (ValidationError_,), {})
    frappe.session = types.SimpleNamespace(user="a@example.com")
    frappe.conf = {"pearnly_product": "cowork"}
    frappe._ = lambda text: text
    frappe.whitelist = lambda **kwargs: (lambda fn: fn)
    frappe.request = None
    frappe.clear_messages = lambda: None

    def throw(message, exc=None):
        raise (exc or ValidationError_)(message)

    frappe.throw = throw

    def match(row, filters):
        def one(value, wanted):
            if isinstance(wanted, list) and wanted and wanted[0] == "in":
                return value in wanted[1]
            if isinstance(wanted, list) and wanted == ["is", "not set"]:
                return not value
            return value == wanted
        return all(one(row.get(k), v) for k, v in filters.items())

    class Doc(Row):
        def __init__(self, data):
            super().__init__(data)
            self["flags"] = types.SimpleNamespace(ignore_permissions=False)
            for key in ("documents", "uploads"):
                self[key] = [Row(item) for item in data.get(key) or []]

        def append(self, key, value):
            row = Row(value)
            self[key].append(row)
            return row

        def set(self, key, value):
            self[key] = [Row(item) for item in value] if key in ("documents", "uploads") else value

        def remove(self, row):
            for key in ("documents", "uploads"):
                self[key] = [item for item in self[key] if item is not row]

        def insert(self):
            state["seq"] += 1
            self.update(name=f"t{state['seq']:03d}", owner=frappe.session.user, starred=0, creation=state["now"],
                        modified=state["now"])
            state["tasks"].append(self)
            return self

        def save(self):
            assert self.flags.ignore_permissions
            state["saves"] += 1

    def get_doc(arg, name=None, for_update=False):
        if isinstance(arg, dict):
            return Doc(arg)
        return next(row for row in state["tasks"] if row["name"] == name)

    def get_value(doctype, filters, field, for_update=False, as_dict=False):
        found = [row for row in state["tasks"] if match(row, filters)]
        if not found:
            return None
        if isinstance(field, list):  # 多列：同 Frappe 回一行（as_dict 时可按属性取）
            return types.SimpleNamespace(**{f: found[0].get(f) for f in field}, get=lambda key, row=found[0]: row.get(key))
        return found[0].get(field)  # 没值的列同 Frappe 回 None（任务的 left_out 多数没有）

    def get_all(doctype, filters=None, fields=None, order_by="", limit_page_length=None, limit_start=0, **kwargs):
        state["queries"].append((doctype, dict(filters or {}), order_by, limit_page_length))
        rows = [row for row in state["tables"].get(doctype, []) if match(row, filters or {})]
        if "modified desc" in order_by:
            rows.sort(key=lambda row: (row.get("modified"), row.get("name")), reverse=True)
        return [Row({f: row.get(f) for f in fields}) for row in rows][:limit_page_length or None]

    frappe.get_doc, frappe.get_all = get_doc, get_all
    frappe.publish_realtime = lambda event, message, user=None, after_commit=False: state["pushed"].append(
        (event, message, user, after_commit))
    def set_value(doctype, name, field, value=None, update_modified=True):
        frappe.db.transaction_writes += 1  # 同 Frappe 自己数的未提交写（`transaction.snapshot.pending`）
        for row in state["tasks"]:
            if row["name"] == name:
                row[field] = value

    def commit():
        frappe.db.transaction_writes = 0
        state.setdefault("commits", []).append(1)

    def rollback():
        frappe.db.transaction_writes = 0
        state.setdefault("rollbacks", []).append(1)

    frappe.db = types.SimpleNamespace(get_value=get_value, get_all=get_all, set_value=set_value, commit=commit,
                                      rollback=rollback, transaction_writes=0, after_commit=types.SimpleNamespace(add=lambda job: job()))
    frappe.local = types.SimpleNamespace(site="test.site", lang="th")
    frappe.log_error = lambda **kwargs: state.setdefault("errors", []).append(kwargs.get("title"))

    class Lock:
        def __init__(self, key, **kwargs):
            state.setdefault("locks", []).append(key)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    held = {}
    frappe.cache = types.SimpleNamespace(lock=Lock, hgetall=lambda key: {field.encode(): value for field, value in (held.get(key) or {}).items()},
                                         hset=lambda key, field, value: held.setdefault(key, {}).__setitem__(field, value),
                                         hdel=lambda key, fields: [held.get(key, {}).pop(f, None) for f in ([fields] if isinstance(fields, str) else fields)],
                                         expire_key=lambda key, seconds: None)
    frappe.parse_json = lambda text: __import__("json").loads(text) if isinstance(text, str) else text
    frappe.as_json = lambda value: __import__("json").dumps(value, default=str)
    frappe.get_hooks = lambda name: state["hooks"].get(name)
    frappe.get_attr = lambda path: state["attrs"][path]
    utils = types.ModuleType("frappe.utils")
    utils.now_datetime = lambda: state["now"]
    utils.get_system_timezone = lambda: "Asia/Bangkok"
    frappe.utils = utils
    return frappe, utils


STATE = {"tasks": [], "seq": 0, "saves": 0, "pushed": [], "queries": [], "tables": {}, "hooks": {}, "attrs": {},
         "now": datetime.datetime(2026, 11, 4, 16, 0)}
frappe, frappe_utils = fake_frappe(STATE)
sys.modules["frappe"], sys.modules["frappe.utils"] = frappe, frappe_utils
for path in (ROOT / "apps/pearnly_core",):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
for name in [key for key in sys.modules if key == "pearnly_core" or key.startswith("pearnly_core.")]:
    sys.modules.pop(name)  # 别的测试装过替身也不影响：这里用真的共用层（frappe 是上面的替身）
shapes = importlib.import_module("pearnly_core.express_operator.shapes")
products = importlib.import_module("pearnly_core.express_operator.products")
tasks = importlib.import_module("pearnly_core.express_operator.tasks")
uploads = importlib.import_module("pearnly_core.express_operator.uploads")
api = importlib.import_module("pearnly_core.express_operator.api")
assistant_contracts = importlib.import_module("pearnly_core.assistant.contracts")


class Product:
    """产品钩子的替身（同 Cowork 声明的那几项）。"""

    def __init__(self):
        self.allowed = {"CO-1", "CO-2"}
        self.intakes, self.asked, self.status, self.accept = [], [], {}, True
        self.precheck_rows = []

    def install(self, *, intake=True):
        hooks = {"allowed": "p.allowed", "sources": "p.sources", "precheck": "p.precheck", "uploads": "p.uploads"}
        if intake:
            hooks["intake"] = "p.intake"
        STATE["hooks"] = {"pearnly_express_operator": hooks}
        STATE["attrs"] = {"p.allowed": lambda user, company: company in self.allowed, "p.sources": lambda *a: {},
                          "p.intake": self.intake, "p.uploads": self.uploads,
                          "p.precheck": lambda company, ids: {"documents": [dict(row) for row in self.precheck_rows]}}

    def intake(self, company, filename, content, request_key):
        self.intakes.append((company, filename, len(content), request_key))
        if getattr(self, "deferred", False):
            from pearnly_core.execution.errors import Deferred

            raise Deferred("oracle_unreachable", 10)
        if getattr(self, "broken", False):
            raise RuntimeError("startxref not found")
        if not self.accept:
            return {"accepted": False, "code": "no_target"}
        return {"accepted": True, "source": f"SRC-{request_key}", "name": f"B-{request_key}", "page_count": 12,
                "state": "queued"}

    def uploads(self, company, period, batches):
        self.asked.append((company, period, list(batches)))
        return {batch: self.status[batch] for batch in batches if batch in self.status}


class File:
    def __init__(self, name, content):
        # 同真的上传流：读到结尾回 b""（11-12 起资料区按块落盘，ADR-028 第 2 步）
        self.filename, self.stream = name, io.BytesIO(content)


def upload(company, key, task="", name="bill.pdf", content=b"%PDF-12pages"):
    frappe.request = types.SimpleNamespace(files={"file": File(name, content)})
    try:
        return api.intake(company, key, task)
    finally:
        frappe.request = None


class Base(unittest.TestCase):
    def setUp(self):
        STATE.update(tasks=[], seq=0, saves=0, pushed=[], queries=[], tables={})
        frappe.db.transaction_writes = 0
        frappe.session.user = "a@example.com"
        frappe.conf["pearnly_product"] = "cowork"
        self.product = Product()
        self.product.install()


class UploadRecordTests(Base):
    """B1：上传一份就在任务上记一行；先挡下的不交识别。"""

    def test_upload_in_a_task_records_one_row_and_answers_with_it(self):
        task = tasks.create("CO-1", "2026-10")["name"]
        out = upload("CO-1", "k1", task)
        self.assertEqual(self.product.intakes, [("CO-1", "bill.pdf", 12, "k1")])
        self.assertEqual(out["upload"], {"request_key": "k1", "source": "SRC-k1", "filename": "bill.pdf", "size": 12,
                                         # 上传时刻给页面的是 RFC3339 UTC（库里是曼谷时间 16:00）
                                         "batch": "B-k1", "uploaded_at": "2026-11-04T09:00:00Z", "state": "queued",
                                         "pages_done": 0, "page_count": 12, "code": "", "documents": []})
        doc = frappe.get_doc("Pearnly Express Operator Task", task)
        self.assertEqual([(row.request_key, row.batch, row.size) for row in doc.uploads], [("k1", "B-k1", 12)])
        self.assertEqual(STATE["pushed"][-1][0], tasks.EVENT)  # 别的设备上的任务跟着更新
        # 同一请求键再交（页面重试同一份）：产品照常收（照常识别、照常扣费由产品定），任务上仍是一行
        upload("CO-1", "k1", task)
        self.assertEqual(len(doc.uploads), 1)
        # 同一份文件换个请求键再传：照常上传、照常识别，多一张自己的卡片，不查重不拦
        upload("CO-1", "k2", task)
        self.assertEqual([row.request_key for row in doc.uploads], ["k1", "k2"])
        self.assertEqual(len(self.product.intakes), 3)

    def test_without_a_task_nothing_is_recorded_as_before(self):
        out = upload("CO-1", "k1")
        self.assertNotIn("upload", out)
        self.assertEqual(STATE["tasks"], [])

    def test_wrong_task_company_or_key_is_refused_before_recognition(self):
        task = tasks.create("CO-1", "2026-10")["name"]
        with self.assertRaises(ValidationError_):
            upload("CO-2", "k1", task)  # 别家公司的任务
        with self.assertRaises(ValidationError_):
            upload("CO-1", "", task)  # 没有请求键
        with self.assertRaises(ValidationError_):
            upload("CO-1", "k" * 129, task)
        with self.assertRaises(DoesNotExistError_):
            upload("CO-1", "k1", "t999")  # 没有这个任务
        self.assertEqual(self.product.intakes, [])  # 挡下的不交识别、不扣费

    def test_only_the_creator_and_only_with_the_product_permission(self):
        task = tasks.create("CO-1", "2026-10")["name"]
        frappe.session.user = "b@example.com"
        with self.assertRaises(DoesNotExistError_):
            upload("CO-1", "k1", task)  # 别人的任务一律「找不到」
        frappe.session.user = "a@example.com"
        self.product.allowed = {"CO-2"}
        with self.assertRaises(PermissionError_):
            upload("CO-1", "k1", task)  # 这家公司现在不能代录
        frappe.conf["pearnly_product"] = "erp"
        self.product.allowed = {"CO-1"}
        with self.assertRaises(DoesNotExistError_):
            upload("CO-1", "k1", task)  # 别的产品站点看不到
        self.assertEqual(self.product.intakes, [])

    def test_an_unreachable_store_answers_a_retry_sentence_instead_of_a_server_error(self):
        """11-06 测试机：原件存放处（甲骨文）一时连不上时产品抛 Deferred，以前没接住、页面收到 500；现在回「暂时无法上传，
        请稍后重试。」（页面把文件放回输入框，可重发），任务上不记这一份。"""
        task = tasks.create("CO-1", "2026-10")["name"]
        self.product.deferred = True
        with self.assertRaises(ValidationError_) as caught:
            upload("CO-1", "k1", task)
        self.assertEqual(str(caught.exception), "upload.deferred")
        self.assertEqual(frappe.get_doc("Pearnly Express Operator Task", task).uploads, [])
        self.product.deferred = False
        self.assertTrue(upload("CO-1", "k1", task)["accepted"])  # 连得上了，同一份重发照常收

    def test_not_accepted_or_unsupported_is_not_recorded(self):
        task = tasks.create("CO-1", "2026-10")["name"]
        self.product.accept = False
        self.assertEqual(upload("CO-1", "k1", task), {"accepted": False, "code": "no_target"})
        self.product.install(intake=False)  # ERP：没声明 intake
        self.assertEqual(upload("CO-1", "k2", task), {"accepted": False, "code": "unsupported"})
        self.assertEqual(frappe.get_doc("Pearnly Express Operator Task", task).uploads, [])

    def test_a_full_task_takes_no_new_upload_but_a_retry_of_a_recorded_one(self):
        task = tasks.create("CO-1", "2026-10")["name"]
        doc = frappe.get_doc("Pearnly Express Operator Task", task)
        doc["uploads"] = [Row(request_key=f"k{i}", batch=f"B-k{i}") for i in range(shapes.UPLOADS_MAX)]
        with self.assertRaises(ValidationError_):
            upload("CO-1", "new", task)
        upload("CO-1", "k3", task)  # 记过的那一份重试照收
        self.assertEqual(len(doc.uploads), shapes.UPLOADS_MAX)

    def test_deleting_the_task_takes_its_uploads_with_it(self):
        dt = (CORE / "pearnly_core/doctype/pearnly_express_operator_task/pearnly_express_operator_task.json").read_text()
        child = (CORE / "pearnly_core/doctype/pearnly_express_operator_task_upload/"
                 "pearnly_express_operator_task_upload.json").read_text()
        self.assertIn('"options": "Pearnly Express Operator Task Upload"', dt)  # 子表：删任务连子表一起删（原生）
        self.assertIn('"istable": 1', child)
        for field in ("request_key", "source", "filename", "size", "batch", "uploaded_at"):
            self.assertIn(f'"fieldname": "{field}"', child)


class ConversationUploadTests(Base):
    """代录会话输入框里的文件（2026-11-06「选中就上传」；11-14 用户：上传是为了点发送不用等，识别要等点了发送才开始）：
    对话的上传口只在任务上记一行「待发送」（``uploads.hold``：不交识别、不扣费、没有上传时刻，对话里不出卡片）；带着它的消息发出时
    记上时刻（``uploads.sent``，卡片排在这条消息后面），之后才交产品识别（``uploads.start``，后台或识别工具当场）。没发出就移除的
    删掉那一行（``uploads.drop``），从头到尾不识别。"""

    def setUp(self):
        super().setUp()
        self.task = tasks.create("CO-1", "2026-10")["name"]
        self.doc = frappe.get_doc("Pearnly Express Operator Task", self.task)
        before = STATE["now"]
        self.addCleanup(STATE.__setitem__, "now", before)

    @staticmethod
    def note(*keys):
        return "看看\n\n[Attached file, mounted read-only in the sandbox:\n" + "".join(
            f"- {key}.pdf → /mnt/session/uploads/{key}/{key}.pdf\n" for key in keys) + "]"

    def send(self, text):
        """输入框点发送（``sessions.send`` 同样两步：认出消息带着的几份 ``files.ids_in``，交给唯一入口 ``files.commit`` → ``commit``）。"""
        keys = [row.request_key for row in self.doc.uploads if f"/uploads/{row.request_key}/" in text]
        return uploads.commit(self.task, keys)

    def shown(self):
        feed = importlib.import_module("pearnly_core.express_operator.feed")
        return [e["input"]["filename"] for e in feed.project(self.doc, None, "UTC") if e.get("name") == feed.UPLOAD]

    def test_a_file_in_the_composer_is_only_held_until_the_message_is_sent(self):
        view = uploads.hold(self.task, "bill.pdf", 6, "upl_1")
        self.assertEqual(self.product.intakes, [])  # 选中只上传：不交识别、不扣费
        self.assertEqual((view["batch"], view["uploaded_at"]), ("", ""))
        self.assertEqual([(r.request_key, r.batch, r.uploaded_at) for r in self.doc.uploads], [("upl_1", "", None)])
        self.assertEqual(self.shown(), [])  # 还在输入框里：对话里没有上传卡片
        self.assertEqual(uploads.read(self.task)["uploads"], [])  # 也不算任务里的上传
        self.assertEqual(uploads.start(self.task, "upl_1", b"%PDF-x"), "")  # 没发出的交不了识别
        self.assertEqual(self.product.intakes, [])
        self.assertEqual(self.send("看看这张"), [])  # 不带它的消息不算
        STATE["now"] = datetime.datetime(2026, 11, 4, 16, 5)
        self.assertEqual(self.send(self.note("upl_1")), ["upl_1"])
        self.assertEqual(self.shown(), ["bill.pdf"])
        self.assertEqual(self.doc.uploads[0].uploaded_at, STATE["now"])  # 发出那一刻：卡片排在这条消息后面
        # 发出了、后台还没交上：卡片是「排队中」，不是「读不到」
        self.assertEqual(uploads.read(self.task)["uploads"][0]["state"], "queued")
        feed = importlib.import_module("pearnly_core.express_operator.feed")
        self.assertEqual([v["state"] for v in feed.upload_states(self.doc).values()], ["queued"])
        self.assertTrue(uploads.waiting(self.task, "upl_1"))
        # 这时才交识别
        self.assertEqual(uploads.start(self.task, "upl_1", b"%PDF-x"), "B-upl_1")
        self.assertEqual(self.product.intakes, [("CO-1", "bill.pdf", 6, "upl_1")])
        self.assertEqual((self.doc.uploads[0].batch, self.doc.uploads[0].source), ("B-upl_1", "SRC-upl_1"))
        self.assertFalse(uploads.waiting(self.task, "upl_1"))
        # 再来一次（后台与识别工具都来了）：回原来那个，不再交
        self.assertEqual(uploads.start(self.task, "upl_1", b"%PDF-x"), "B-upl_1")
        self.assertEqual(len(self.product.intakes), 1)
        self.assertEqual(uploads.batch_of(self.task, "upl_1"), "B-upl_1")
        self.assertEqual(self.send(self.note("upl_1")), [])  # 再发一遍同一句不重记

    def test_commit_is_the_one_way_in_and_can_be_called_again(self):
        # 接缝（引导卡上提交与输入框点发送同一个入口）：交出才记时刻；再交同几份不重记时刻，还没交上识别的照样回（后台重排无害）
        uploads.hold(self.task, "a.pdf", 6, "upl_1")
        uploads.hold(self.task, "b.pdf", 6, "upl_2")
        self.assertEqual(uploads.commit(self.task, []), [])
        self.assertEqual(uploads.commit(self.task, ["upl_9"]), [])  # 不认识的不算
        STATE["now"] = datetime.datetime(2026, 11, 4, 16, 5)
        self.assertEqual(uploads.commit(self.task, ["upl_1"]), ["upl_1"])
        first = self.doc.uploads[0].uploaded_at
        STATE["now"] = datetime.datetime(2026, 11, 4, 16, 9)
        self.assertEqual(uploads.commit(self.task, ["upl_1"]), ["upl_1"])
        self.assertEqual(self.doc.uploads[0].uploaded_at, first)
        self.assertIsNone(self.doc.uploads[1].uploaded_at)  # 没交出的那份还是「待发送」
        self.assertEqual(self.product.intakes, [])  # 入口本身不识别：提交后由后台交
        uploads.start(self.task, "upl_1", b"x")
        self.assertEqual(uploads.commit(self.task, ["upl_1"]), [])
        self.assertEqual(len(self.product.intakes), 1)

    def test_a_file_removed_before_sending_is_never_recognized(self):
        uploads.hold(self.task, "a.pdf", 6, "upl_1")
        uploads.hold(self.task, "b.pdf", 6, "upl_2")
        self.assertTrue(uploads.drop(self.task, "upl_1"))
        self.assertEqual([r.request_key for r in self.doc.uploads], ["upl_2"])
        self.assertFalse(uploads.drop(self.task, "upl_1"))  # 已删的、不认识的
        self.assertEqual(self.send(self.note("upl_1", "upl_2")), ["upl_2"])
        self.assertFalse(uploads.drop(self.task, "upl_2"))  # 已发出的不删
        self.assertEqual(uploads.start(self.task, "upl_1", b"x"), "")
        self.assertEqual(uploads.start(self.task, "upl_2", b"x"), "B-upl_2")
        self.assertEqual([i[3] for i in self.product.intakes], ["upl_2"])  # 移除的那份从头到尾没交识别

    def test_several_files_in_one_message_each_start_once(self):
        for key in ("upl_1", "upl_2", "upl_3"):
            uploads.hold(self.task, f"{key}.pdf", 6, key)
        self.assertEqual(self.send(self.note("upl_1", "upl_3")), ["upl_1", "upl_3"])
        for key in ("upl_1", "upl_3", "upl_1"):
            uploads.start(self.task, key, b"x")
        self.assertEqual([i[3] for i in self.product.intakes], ["upl_1", "upl_3"])
        self.assertEqual([r.batch for r in self.doc.uploads], ["B-upl_1", "", "B-upl_3"])  # 没带上的那份还在输入框里

    def test_a_start_that_fails_shows_failed_and_can_start_again(self):
        uploads.hold(self.task, "bill.pdf", 6, "upl_1")
        self.send(self.note("upl_1"))
        self.product.deferred = True  # 原件存放处一时连不上
        self.assertEqual(uploads.start(self.task, "upl_1", b"x"), "")
        row = uploads.read(self.task)["uploads"][0]
        self.assertEqual((row["state"], row["code"]), ("failed", "upload.deferred"))
        self.product.deferred = False
        self.product.accept = False  # 产品不收（例如还没选账套）
        uploads.start(self.task, "upl_1", b"x")
        self.assertEqual(uploads.read(self.task)["uploads"][0]["code"], "no_target")
        self.product.allowed = {"CO-2"}  # 发出前这家公司不能代录了
        self.assertEqual(uploads.start(self.task, "upl_1", b"x"), "")
        self.assertEqual(uploads.read(self.task)["uploads"][0]["code"], "start_refused")
        self.product.allowed = {"CO-1"}
        self.product.broken = True  # 产品读文件出了意外（11-14 实验栈：坏 PDF 让那一行一直停在排队中）
        self.assertEqual(uploads.start(self.task, "upl_1", b"x"), "")
        self.assertEqual(uploads.read(self.task)["uploads"][0]["code"], "start_failed")
        self.product.broken = False
        self.product.accept = True  # 下次再来照样重交
        self.assertEqual(uploads.start(self.task, "upl_1", b"x"), "B-upl_1")
        self.assertEqual(self.doc.uploads[0].start_code, "")

    def test_hold_refuses_like_intake_and_skips_what_the_product_does_not_take(self):
        self.product.install(intake=False)  # 产品不收上传：文件照常只进对话，任务上不记
        self.assertIsNone(uploads.hold(self.task, "bill.pdf", 1, "upl_2"))
        self.assertEqual(self.doc.uploads, [])
        self.product.install()
        self.product.allowed = {"CO-2"}
        self.assertIsNone(uploads.hold(self.task, "bill.pdf", 1, "upl_3"))  # 这家公司现在不能代录：不记
        self.product.allowed = {"CO-1"}
        frappe.session.user = "b@example.com"
        with self.assertRaises(DoesNotExistError_):
            uploads.hold(self.task, "bill.pdf", 1, "upl_4")  # 别人的任务
        with self.assertRaises(DoesNotExistError_):
            uploads.drop(self.task, "upl_4")
        self.assertEqual(self.product.intakes, [])


class UploadStatusTests(Base):
    """B2：每份上传此刻的状态，五种都能显示（上传中在页面，其余四种来自这里）。"""

    def setUp(self):
        super().setUp()
        self.task = tasks.create("CO-1", "2026-10")["name"]
        for key in ("q", "r", "d", "f", "x"):
            upload("CO-1", key, self.task)

    def test_each_state_comes_back_in_upload_order(self):
        self.product.status = {
            "B-q": {"state": "queued", "page_count": 12, "code": "insufficient_balance"},
            "B-r": {"state": "reading", "pages_done": 3, "page_count": 12},
            "B-d": {"state": "done", "pages_done": 0, "page_count": 12, "documents": [
                {"doc_id": "h1", "ref": "IV-1", "date": "2026-10-03", "party": "Makro", "waiting": True},
                {"doc_id": "h2", "ref": "IV-2", "date": "2026-09-30", "party": "Makro", "waiting": True},
                {"doc_id": "h3", "ref": "IV-3", "date": "2026-10-09", "party": "Lotus", "waiting": False},
                {"doc_id": "h4", "ref": "", "date": "", "party": "", "waiting": True}]},
            "B-f": {"state": "failed", "page_count": 1, "code": "provider_failed"},
        }  # B-x：产品读不到（删了、没权限了）
        out = api.task_uploads(self.task)
        self.assertEqual((out["task"], out["period"]), (self.task, "2026-10"))
        by = {row["request_key"]: row for row in out["uploads"]}
        self.assertEqual([row["request_key"] for row in out["uploads"]], ["q", "r", "d", "f", "x"])
        self.assertEqual((by["q"]["state"], by["q"]["code"]), ("queued", "insufficient_balance"))
        self.assertEqual((by["r"]["state"], by["r"]["pages_done"], by["r"]["page_count"]), ("reading", 3, 12))
        self.assertEqual((by["d"]["state"], by["d"]["pages_done"]), ("done", 12))
        self.assertEqual([(d["doc_id"], d["in_period"], d["listed"]) for d in by["d"]["documents"]],
                         [("h1", True, True), ("h2", False, False), ("h3", True, False), ("h4", False, False)])
        self.assertEqual((by["f"]["state"], by["f"]["code"]), ("failed", "provider_failed"))
        self.assertEqual((by["x"]["state"], by["x"]["code"]), ("failed", shapes.UNAVAILABLE))
        self.assertEqual(self.product.asked[-1], ("CO-1", "2026-10", ["B-q", "B-r", "B-d", "B-f", "B-x"]))

    def test_only_the_named_batches_are_read_again(self):
        self.product.status = {"B-r": {"state": "reading", "pages_done": 5, "page_count": 12}}
        out = api.task_uploads(self.task, '["B-r"]')
        self.assertEqual(self.product.asked[-1], ("CO-1", "2026-10", ["B-r"]))
        by = {row["request_key"]: row for row in out["uploads"]}
        self.assertEqual((by["r"]["state"], by["r"]["pages_done"]), ("reading", 5))
        self.assertEqual({by[key]["state"] for key in ("q", "d", "f", "x")}, {""})  # 列出但没现读
        with self.assertRaises(ValidationError_):
            api.task_uploads(self.task, '{"B-r": 1}')

    def test_only_the_creator_reads_the_uploads(self):
        frappe.session.user = "b@example.com"
        with self.assertRaises(DoesNotExistError_):
            api.task_uploads(self.task)
        frappe.session.user = "Guest"
        with self.assertRaises(PermissionError_):
            api.task_uploads(self.task)
        self.assertEqual(self.product.asked, [])

    def test_shape_rules(self):
        self.assertEqual(shapes.upload_view(Row(), {"state": "nonsense"}, "2026-10")["state"], "failed")
        row = shapes.upload_view(Row(), {"state": "reading", "pages_done": 99, "page_count": 3}, "2026-10")
        self.assertEqual((row["pages_done"], row["page_count"]), (3, 3))  # 读到第几页不超过总页数
        row = shapes.upload_view(Row(), {"state": "done", "page_count": 2, "code": "x", "documents": [{"ref": "no id"}]}, "")
        self.assertEqual((row["code"], row["documents"]), ("", []))


class CoworkUploadStateTests(unittest.TestCase):
    """Cowork 的识别记录折成上传状态（与录入工作台等候页同一个判据），识别出的单带「在不在资料里」。"""

    @classmethod
    def setUpClass(cls):
        scope = types.ModuleType("pearnly_cowork.access.scope")
        access = types.ModuleType("pearnly_cowork.access")
        access.scope = scope
        cls.source = _load("cowork_operator_source_code_cc",
                           ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py",
                           {"pearnly_cowork": types.ModuleType("pearnly_cowork"), "pearnly_cowork.access": access,
                            "pearnly_cowork.access.scope": scope})

    def test_phases_and_queue_states_map_to_the_card_states(self):
        state = self.source.upload_state
        self.assertEqual(state({"state": "queued", "page_count": 12, "pages_done": 0, "reading": False})["state"], "queued")
        self.assertEqual(state({"state": "deferred", "page_count": 12, "last_code": "insufficient_balance"}),
                         {"state": "queued", "pages_done": 0, "page_count": 12, "code": "insufficient_balance"})
        self.assertEqual(state({"state": "running", "page_count": 12, "pages_done": 3, "reading": True}),
                         {"state": "reading", "pages_done": 3, "page_count": 12, "code": ""})
        self.assertEqual(state({"state": "saved", "page_count": 12, "pages_done": 12})["state"], "done")
        self.assertEqual(state({"state": "not_invoice", "page_count": 1})["state"], "done")
        for failed in ("failed", "uncertain", "cancelled"):
            self.assertEqual(state({"state": failed, "page_count": 1, "last_code": ""}),
                             {"state": "failed", "pages_done": 0, "page_count": 1, "code": failed})
        self.assertEqual(state({"state": "failed", "page_count": 1, "last_code": "provider_failed"})["code"],
                         "provider_failed")

    def test_uploads_reads_each_batch_and_the_recognized_documents(self):
        projects = {"B1": {"state": "saved", "page_count": 3, "history_records": ["h1", "h2", "h3"]},
                    "B2": {"state": "queued", "page_count": 3, "reading": False},
                    "B3": {"state": "running", "page_count": 3, "pages_done": 1, "reading": True},
                    "B4": {"state": "failed", "page_count": 1, "last_code": "provider_failed"}}

        def detail(name):
            if name == "gone":
                raise DoesNotExistError_(name)
            if name == "theirs":
                raise PermissionError_(name)
            return projects[name]

        ocr = types.ModuleType("pearnly_cowork.ocr.execution.service")
        ocr.detail = detail
        tools = types.ModuleType("pearnly_cowork.assistant.tools")
        tools.PUSHED_OR_ON_ITS_WAY = ["pending", "success"]
        # 方向按 `tools.judged_direction`（声明的优先，没声明按推送同一套税号判据；判据本身在 test_cowork_assistant_tools）
        tools.direction_anchors = lambda: None
        tools.judged_direction = lambda page, *args, **kwargs: str((page or {}).get("direction") or "")
        history = types.ModuleType("pearnly_core.express_rules.contracts.history")
        history.primary_page_fields = lambda pages: pages[0]["fields"] if pages else {}
        STATE["tables"] = {"Cowork OCR History": [
            Row(name="h1", invoice_no="IV-1", invoice_date=datetime.date(2026, 10, 3), seller_name="Makro",
                buyer_name="Us", last_push_status=None, pages=[{"fields": {"direction": "purchase"}}]),
            Row(name="h2", invoice_no="IV-2", invoice_date=datetime.date(2026, 10, 4), seller_name="Us",
                buyer_name="Shop", last_push_status="success", pages=[{"fields": {"direction": "sales"}}]),
            Row(name="h3", invoice_no="IV-3", invoice_date=datetime.date(2026, 10, 5), seller_name="Makro",
                buyer_name="Us", last_push_status=None, guide_rejected=1, pages=[{"fields": {"direction": "purchase"}}])]}
        parents = {name: types.ModuleType(name) for name in (
            "pearnly_cowork", "pearnly_cowork.assistant", "pearnly_cowork.ocr", "pearnly_cowork.ocr.execution",
            "pearnly_core.express_rules", "pearnly_core.express_rules.contracts")}
        parents["pearnly_cowork.assistant"].tools = tools
        parents["pearnly_cowork.ocr.execution"].service = ocr
        parents["pearnly_core.express_rules.contracts"].history = history
        with mock.patch.dict(sys.modules, {**parents, "pearnly_cowork.ocr.execution.service": ocr,
                                           "pearnly_cowork.assistant.tools": tools,
                                           "pearnly_core.express_rules.contracts.history": history}):
            out = self.source.uploads("CO-1", "2026-10", ["B1", "B2", "B3", "B4", "gone", "theirs", "B1"])
        self.assertEqual(set(out), {"B1", "B2", "B3", "B4"})  # 读不到的不回
        # 五种情形（12-04 拼车）：排队中、识别中照实说；识别完的单：等着录的、已推的（不在等）、引导卡上拒绝的（不在等、标已拒绝）；失败照旧
        self.assertEqual((out["B2"]["state"], out["B3"]["state"], out["B4"]["state"], out["B4"]["code"]),
                         ("queued", "reading", "failed", "provider_failed"))
        self.assertEqual(out["B1"]["documents"], [
            {"doc_id": "h1", "ref": "IV-1", "date": "2026-10-03", "party": "Makro", "waiting": True},
            {"doc_id": "h2", "ref": "IV-2", "date": "2026-10-04", "party": "Shop", "waiting": False},
            {"doc_id": "h3", "ref": "IV-3", "date": "2026-10-05", "party": "Makro", "waiting": False, "rejected": True}])


class CoworkStopTests(unittest.TestCase):
    """12-22：代录点停止，排队中的推送当场撤回（录入页「撤回」同一条路）；电脑正在写的记撤回中；别的不动。"""

    def test_only_operator_pushes_still_queued_are_withdrawn(self):
        scope, access = types.ModuleType("pearnly_cowork.access.scope"), types.ModuleType("pearnly_cowork.access")
        access.scope = scope
        source = _load("cowork_operator_source_stop", ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py",
                       {"pearnly_cowork": types.ModuleType("pearnly_cowork"), "pearnly_cowork.access": access,
                        "pearnly_cowork.access.scope": scope})
        docs = {"queued": ("pending", True), "writing": ("pending", True), "late": ("pending", True), "waiting": ("", False), "other": ("pending", True), "taken": ("pending", True),
                "direct": ("pending", False), "done": ("success", False), "held": ("manual", True)}
        called = []

        def withdraw(record):
            called.append(record)
            if record == "R-late":
                raise source.frappe.ValidationError("settled")
            return {"status": "cancelled" if record == "R-queued" else "leased"}

        read = []
        storage = types.SimpleNamespace(read=lambda name: read.append(name) or Row(name=name, last_push_status=docs[name][0], last_push_record="R-" + name))
        service = types.SimpleNamespace(operator_owned=lambda doc: docs[doc["name"]][1], withdraw=withdraw)
        with mock.patch.dict(sys.modules, {"pearnly_cowork": types.ModuleType("pearnly_cowork"),
                                           "pearnly_cowork.history": types.SimpleNamespace(storage=storage),
                                           "pearnly_cowork.push": types.ModuleType("pearnly_cowork.push"),
                                           "pearnly_cowork.push.application": types.SimpleNamespace(service=service)}), \
                mock.patch.object(source.frappe, "ValidationError", ValueError, create=True), \
                mock.patch.object(source.frappe, "get_all", lambda doctype, filters=None, **kw: [
                    name for name in filters["name"][1] if docs[name][0]], create=True), \
                mock.patch.object(source.frappe, "db", types.SimpleNamespace(get_value=lambda doctype, record, field: json.dumps(
                    {"entry_mode": "operator", "operator": {"batch": {"id": {"R-other": "T-B", "R-taken": "T-OLD"}.get(record, "T-A")}}})), create=True), \
                mock.patch("pearnly_core.express_operator.tasks.running", lambda name: name == "T-B"), \
                mock.patch.object(source.frappe, "clear_messages", lambda: None, create=True):
            out = source.withdraw("CO-1", list(docs), task="T-A")
        self.assertEqual(out.pop("taken"), "writing")     # 原任务已收尾、这个任务接手的：照撤
        self.assertEqual(out.pop("other"), "withdrawn")   # 别的代录任务交的：不碰它的推送（下面 called 里没有），这个任务里照记已停止
        self.assertNotIn("waiting", read)  # 从没推过的不逐张读（停止时没轮到的几百张都在里面，D-176）
        self.assertEqual(out, {"queued": "withdrawn", "writing": "writing", "late": "settled", "waiting": "withdrawn",
                               "direct": "settled", "done": "settled", "held": "settled"})
        self.assertEqual(sorted(called), ["R-late", "R-queued", "R-taken", "R-writing"])


class CoworkElsewhereTests(unittest.TestCase):
    """A 线 11-15：这个月以外还等着录的单按月计数，与资料区同一个列表（`tools.list_documents` 的 waiting、按公司账套），只换日期。"""

    def test_other_months_are_counted_before_and_after_this_month_page_by_page(self):
        scope = types.ModuleType("pearnly_cowork.access.scope")
        access = types.ModuleType("pearnly_cowork.access")
        access.scope = scope
        source = _load("cowork_operator_source_elsewhere",
                       ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py",
                       {"pearnly_cowork": types.ModuleType("pearnly_cowork"), "pearnly_cowork.access": access,
                        "pearnly_cowork.access.scope": scope})
        calls = []
        pages = {("to", 0): ([{"invoice_date": "2026-06-02"}, {"invoice_date": "2026-06-30"}], 2),
                 ("to", 2): ([{"invoice_date": "2026-05-09"}, {"invoice_date": None}], None),
                 ("from", 0): ([{"invoice_date": "2026-11-01"}], None)}

        def list_documents(given):
            calls.append(given)
            side = "to" if "invoice_date_to" in given else "from"
            rows, following = pages[(side, given["offset"])]
            return json.dumps({"documents": rows, "next_offset": following})

        tools = types.ModuleType("pearnly_cowork.assistant.tools")
        tools.LIST_MAX, tools.list_documents = 2, list_documents
        parents = {"pearnly_cowork": types.ModuleType("pearnly_cowork"),
                   "pearnly_cowork.assistant": types.ModuleType("pearnly_cowork.assistant")}
        parents["pearnly_cowork.assistant"].tools = tools
        with mock.patch.dict(sys.modules, {**parents, "pearnly_cowork.assistant.tools": tools}):
            out = source.elsewhere("CO-1", "2026-10")
            self.assertTrue(all(c["own_only"] is True for c in calls))  # 只数进本人待录的（用户 12-04），在库里筛
            self.assertEqual(out, [{"month": "2026-11", "count": 1}, {"month": "2026-06", "count": 2},
                                   {"month": "2026-05", "count": 1}])
            self.assertEqual([(c.get("invoice_date_to"), c.get("invoice_date_from"), c["offset"]) for c in calls],
                             [("2026-09-30", None, 0), ("2026-09-30", None, 2), (None, "2026-11-01", 0)])
            self.assertTrue(all(c["company"] == "CO-1" and c["push_state"] == "waiting" for c in calls))
            tools.list_documents = lambda given: json.dumps({"status": "failed", "reason": "no_company"})
            self.assertEqual(source.elsewhere("CO-1", "2026-10"), [])


class SharedUploadStateTests(unittest.TestCase):
    """A 批 1：上传卡片状态的判法在共用层一份（``shapes.upload_state``），Cowork（识别记录）与 ERP（收单记录 + 共用识别队列，
    ``shapes.work_state``）都用它，两边同样的情形得到同样的卡片。"""

    @classmethod
    def setUpClass(cls):
        cls.shapes = _load("operator_shapes_code_cc", ROOT / "apps/pearnly_core/pearnly_core/express_operator/shapes.py")

    def test_the_guide_reading_line_gets_the_real_page_and_ticket_counts(self):
        # 12-14 用户：引导卡识别 70 页的文件十来分钟一直「识别中 0/1」（按份数），录入工作台同时是「第 n/70 页」：同一来源的页数带上
        progress = self.shapes.guide_progress
        self.assertEqual(progress({"state": "reading", "pages_done": 12, "page_count": 70}), {"pages_done": 12, "page_count": 70})
        self.assertEqual(progress({"state": "reading", "pages_done": 99, "page_count": 70})["pages_done"], 70)
        self.assertEqual(progress({"state": "reading", "pages_done": 70, "page_count": 70, "checked": 3, "to_check": 19}),
                         {"pages_done": 70, "page_count": 70, "checked": 3, "to_check": 19})   # 各页读完、逐页重读
        self.assertEqual(progress({"state": "reading", "pages_done": 0, "page_count": 1}), {})     # 单页没有逐页进度
        self.assertEqual(progress({"state": "reading", "pages_done": 0, "page_count": 0}), {})     # 没有页数（ERP 整份读）
        self.assertEqual(progress({"state": "queued", "page_count": 70}), {})
        self.assertEqual(progress({"state": "done", "page_count": 70, "documents": [{}, {}, {}]}), {"documents": 3})
        self.assertEqual(progress(None), {})

    def test_erp_intake_states_match_the_cowork_card(self):
        work = self.shapes.work_state
        # ERP 收单记录读到哪了（共用识别进度）：同 Cowork 一样带页数
        self.assertEqual(work("queued", "running", pages={"pages_done": 63, "page_count": 70, "checked": 0, "to_check": 0}),
                         {"state": "reading", "pages_done": 63, "page_count": 70, "code": ""})
        self.assertEqual(work("queued", "deferred", pages={"pages_done": 35, "page_count": 70})["state"], "reading")  # 读到一半暂缓
        self.assertEqual(work("ready", "succeeded", pages={"pages_done": 70, "page_count": 70})["state"], "done")
        self.assertEqual(work("queued", "queued"), {"state": "queued", "pages_done": 0, "page_count": 0, "code": ""})
        self.assertEqual(work("queued", "running")["state"], "reading")
        self.assertEqual(work("ready", "succeeded")["state"], "done")
        self.assertEqual(work("confirmed", "succeeded")["state"], "done")
        # 12-04 拼车：引导卡上拒绝了的收单（rejected）是识别完了的，不落成「排队中」（CC 原来说「还在排队识别」）
        self.assertEqual(work("rejected", "succeeded")["state"], "done")
        self.assertEqual(work("rejected", "")["state"], "done")
        view = self.shapes.document_view
        self.assertEqual(view({"doc_id": "I:1", "date": "2026-12-01", "waiting": False, "rejected": True}, "2026-12"),
                         {"doc_id": "I:1", "ref": "", "date": "2026-12-01", "party": "", "in_period": True, "listed": False,
                          "rejected": True})
        self.assertNotIn("rejected", view({"doc_id": "I:2", "date": "2026-12-01", "waiting": True}, "2026-12"))
        self.assertEqual(work("failed", "succeeded", "This is not a purchase or sales document"),
                         {"state": "failed", "pages_done": 0, "page_count": 0, "code": "This is not a purchase or sales document"})
        for failed in ("failed", "uncertain", "cancelled"):
            self.assertEqual(work("queued", failed), {"state": "failed", "pages_done": 0, "page_count": 0, "code": failed})
        self.assertEqual(work("failed", "", "")["code"], "unavailable")
        cowork = _load("cowork_operator_source_shared",
                       ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py",
                       {"pearnly_cowork": types.ModuleType("pearnly_cowork"),
                        "pearnly_cowork.access": types.SimpleNamespace(scope=types.ModuleType("scope")),
                        "pearnly_cowork.access.scope": types.ModuleType("scope"),
                        "pearnly_core.express_operator.shapes": self.shapes,
                        "pearnly_core.express_operator": types.SimpleNamespace(shapes=self.shapes)})
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py").read_text(encoding="utf-8")
        self.assertIn("shapes.upload_state(", source)  # Cowork 也走共用的判法
        self.assertEqual(cowork.upload_state({"state": "uncertain", "page_count": 1}), work("queued", "uncertain") | {"page_count": 1})

    def test_only_a_product_that_declares_regroup_lets_a_document_be_dragged(self):
        """A 批 2：资料区能不能拖、能拖到哪几组由站点给（``moves``）；产品没声明改分组（ERP）一律不能拖（原来页面照样让拖，
        放下才报错弹回）。只认已知的组、去掉自己这组。"""
        moves = self.shapes.moves
        row = {"group": "purchase", "moves": ["expense", "sales", "purchase", "nowhere", "sales"]}
        self.assertEqual(moves(row, True), ["expense", "sales"])
        self.assertEqual(moves(row, False), [])
        self.assertEqual(moves({"group": "purchase"}, True), [])
        api = (ROOT / "apps/pearnly_core/pearnly_core/express_operator/api.py").read_text(encoding="utf-8")
        self.assertIn("shapes.moves(row, movable)", api)
        page = (ROOT / "frontend/assistant/src/components/tool-uis/operator-steps.tsx").read_text(encoding="utf-8")
        self.assertIn("disabled: !doc.moves?.length", page)
        self.assertNotIn("ENTRY_GROUPS", page)  # 页面不再自己定哪几组能拖


class ProgressEventTests(unittest.TestCase):
    """B5：识别排队、开始读、读到第几页、有结论都已推给提交人（同一个事件，`reference` 是识别任务号 = 上传的 `batch`），
    这次不另加推送。"""

    def test_recognition_pushes_reading_pages_and_conclusion_to_the_submitter(self):
        store = (ROOT / "apps/pearnly_cowork/pearnly_cowork/ocr/execution/store.py").read_text(encoding="utf-8")
        work = (CORE / "execution/work.py").read_text(encoding="utf-8")
        self.assertIn('"reading": True', store)
        self.assertIn("reading.note(KIND, name, page - 1, checking=checking, user=user)", store)
        shared = (CORE / "execution/reading.py").read_text(encoding="utf-8")
        self.assertIn('frappe.publish_realtime("pearnly_ocr_work", {"kind": kind, "reference": reference, "pages_done": now["pages_done"],', shared)
        self.assertIn('frappe.publish_realtime("pearnly_ocr_work", {"kind": owner.kind, "reference": owner.reference,', work)
        self.assertIn('"status": status}, user=owner.user', work)
        self.assertIn("_push(name, status)", work)
        workflow = (ROOT / "apps/pearnly_cowork/pearnly_cowork/ocr/execution/workflow.py").read_text(encoding="utf-8")
        self.assertIn("core_work.notify_result()", workflow)  # 结果入库就推「有结论」


class PrecheckTargetTests(Base):
    """B4：预检回包带写进哪份账套，共用层合成一份或几份。"""

    def test_one_account_set_for_every_document(self):
        target = {"account_set": "S:\\69EXP\\ABC", "account_set_title": "ABC 69", "account_set_path": "S:\\69EXP\\ABC",
                  "connection": "C1", "connection_title": "Office"}
        self.product.precheck_rows = [{"doc_id": "h1", "state": "ready", "target": target},
                                      {"doc_id": "h2", "state": "choose", "needed": [], "target": target},
                                      {"doc_id": "h3", "state": "blocked", "message": "x"}]
        out = api.precheck("CO-1", '["h1", "h2", "h3"]')
        self.assertEqual(out["target"], {**target, "count": 2})
        self.assertEqual(out["targets"], [out["target"]])
        self.assertEqual(out["documents"][0]["target"], target)
        self.assertNotIn("target", out["documents"][2])  # 判不出的单不带

    def test_several_account_sets_are_listed_and_target_is_none(self):
        one = {"account_set": "A", "account_set_title": "", "account_set_path": "S:\\A", "connection": "C1"}
        two = {"account_set": "B", "account_set_title": "Book B", "connection": "C1", "writers": ["pc-2", "pc-1", "pc-2"]}
        self.product.precheck_rows = [{"doc_id": "h1", "state": "ready", "target": one},
                                      {"doc_id": "h2", "state": "ready", "target": two},
                                      {"doc_id": "h3", "state": "ready", "target": two},
                                      {"doc_id": "h4", "state": "blocked", "target": None}]
        out = api.precheck("CO-1", ["h1", "h2", "h3", "h4"])
        self.assertIsNone(out["target"])
        self.assertEqual([(t["account_set"], t["account_set_title"], t["count"]) for t in out["targets"]],
                         [("B", "Book B", 2), ("A", "S:\\A", 1)])  # 没有名称写位置，不写账套键（内部编号）
        self.assertEqual(out["targets"][0]["writers"], ["pc-1", "pc-2"])
        self.assertIsNone(out["documents"][3]["target"])

    def test_only_the_card_shown_while_entering_offers_to_void_what_was_left(self):
        """D-19：写入中停下的补问卡（``stopped`` = 它的任务）多一题【作废】；开始前那张带着任务，不问。"""
        left = {"h1": {"docnum": "RR0000045", "batch": "t1", "computer": "PC-1"}}
        self.product.precheck_rows = [{"doc_id": "h1", "state": "ready"}, {"doc_id": "h2", "state": "ready"}]
        with mock.patch.object(api.tasks, "_own", lambda name: types.SimpleNamespace(name=name, get=lambda key: [])), \
                mock.patch.object(api.products, "left_empty", lambda company, ids: {k: v for k, v in left.items() if k in ids}), \
                mock.patch.object(api, "_in_task_conversation", lambda company, task="": contextlib.nullcontext()), \
                mock.patch.object(api, "again_of", lambda task: []):
            one, two = api.precheck("CO-1", ["h1", "h2"], stopped="t1")["documents"]
            self.assertEqual((one["state"], one["needed"][0]["kind"], one["needed"][0]["subject"], two["state"]),
                             ("choose", "operator_void", "RR0000045", "ready"))
            self.assertEqual([doc["state"] for doc in api.precheck("CO-1", ["h1", "h2"], task="t1")["documents"]], ["ready", "ready"])
            for old in ({}, {"stopped": "t2"}):   # 旧页面不带；别的任务的卡
                self.assertEqual([doc["state"] for doc in api.precheck("CO-1", ["h1", "h2"], **old)["documents"]], ["ready", "ready"])

    def test_no_target_and_no_permission(self):
        self.product.precheck_rows = [{"doc_id": "h1", "state": "blocked"}]
        out = api.precheck("CO-1", ["h1"])
        self.assertEqual((out["targets"], out["target"]), ([], None))
        with self.assertRaises(PermissionError_):
            api.precheck("CO-9", ["h1"])

    def test_the_start_card_precheck_runs_in_the_task_conversation(self):
        # 测试机1 11-13：代录开始卡按网页口径（按单据日期）预检，本对话账套已定还问「账套」、选项露内部编号。页面带上任务号时，
        # 预检在这个任务的对话里做（产品按本对话账套准备，同对话里的工具），不再出账套那一题；只认本人这个任务、同一家公司
        seen = []
        if not hasattr(frappe, "local"):
            frappe.local = types.SimpleNamespace()
            self.addCleanup(delattr, frappe, "local")
        STATE["attrs"]["p.precheck"] = lambda company, ids: seen.append(
            dict(getattr(frappe.local, "pearnly_assistant", None) or {})) or {"documents": []}
        before = getattr(frappe.local, "pearnly_assistant", None)
        with mock.patch.object(api.tasks, "read", lambda name: {"company": "CO-1", "session_id": "op_" + name}):
            api.precheck("CO-1", ["h1"], task="t1")
            api.precheck("CO-1", ["h1"])  # 没给任务：照旧（网页口径）
            with self.assertRaises(Throw):
                api.precheck("CO-2", ["h1"], task="t1")  # 任务不是这家公司的
        self.assertEqual([item.get("session_id") for item in seen], ["op_t1", None])
        self.assertEqual(getattr(frappe.local, "pearnly_assistant", None), before)  # 用完还原

    def test_the_already_entered_question_looks_at_the_book_the_task_writes_into(self):
        """独立审查 12-28（D-201）：预检、写入计划、交单都按本对话账套查「已入账」，只有这题没进对话、照票上的去向查——答了「不入账」照样写。"""
        from pearnly_core.express_operator import guide_start

        if not hasattr(frappe, "local"):
            frappe.local = types.SimpleNamespace()
            self.addCleanup(delattr, frappe, "local")
        seen, task = [], types.SimpleNamespace(name="t1", company="CO-1", status="preparing")
        listed = lambda doc: seen.append((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id")) or []  # noqa: E731
        with mock.patch.object(api.tasks, "_own", lambda name: task, create=True), mock.patch.object(guide_start, "listed_entered", listed), \
                mock.patch.object(api.tasks, "read", lambda name: {"company": "CO-1", "session_id": "op_" + name}):
            self.assertEqual(api.entered_questions("t1"), {"questions": [], "book": ""})
            self.assertEqual(api.answer_entered("t1", []), {"answered": 0})
        self.assertEqual(seen, ["op_t1", "op_t1"])

    def test_the_start_card_answers_are_saved_in_the_same_task_conversation(self):
        # 11-17 回归（erp.cc.operator.intake.sales）：开始卡在任务对话里预检，引导口径出了收入科目题；记答案时不在那段对话里，
        # 按网页口径重判没有这一题，答案静默丢掉，写入计划仍判未定。记答案与预检同一段对话
        seen = []
        if not hasattr(frappe, "local"):
            frappe.local = types.SimpleNamespace()
            self.addCleanup(delattr, frappe, "local")
        stub = types.ModuleType("pearnly_core.write_precheck.products")
        stub.remember = lambda company, answers: seen.append(
            dict(getattr(frappe.local, "pearnly_assistant", None) or {})) or {"saved": 1}
        package = sys.modules.get("pearnly_core.write_precheck") or types.ModuleType("pearnly_core.write_precheck")
        before = getattr(frappe.local, "pearnly_assistant", None)
        with mock.patch.dict(sys.modules, {"pearnly_core.write_precheck": package, "pearnly_core.write_precheck.products": stub}), \
                mock.patch.object(package, "products", stub, create=True), \
                mock.patch.object(api.tasks, "read", lambda name: {"company": "CO-1", "session_id": "op_" + name}):
            api.remember("CO-1", {"h1": [{"kind": "account", "subject": "revenue", "value": "41-01"}]}, task="t1")
            api.remember("CO-1", {"h1": [{"kind": "account", "subject": "revenue", "value": "41-01"}]})  # 网页口径照旧
            with self.assertRaises(Throw):
                api.remember("CO-2", {"h1": []}, task="t1")  # 任务不是这家公司的
        self.assertEqual([item.get("session_id") for item in seen], ["op_t1", None])
        self.assertEqual(getattr(frappe.local, "pearnly_assistant", None), before)

    def test_erp_takes_the_account_set_its_preparation_picked(self):
        stubs = {name: types.ModuleType(name) for name in (
            "pearnly_erp_portal", "pearnly_erp_portal.access", "pearnly_erp_portal.access.guard",
            "pearnly_erp_portal.express", "pearnly_erp_portal.express.contracts", "pearnly_erp_portal.express.push",
            "pearnly_erp_portal.express.api", "pearnly_erp_portal.express.facts", "pearnly_erp_portal.express.precheck", "pearnly_erp_portal.express.walk_in",
            "pearnly_erp_portal.masters",
            "pearnly_erp_portal.masters.company", "pearnly_core.cc_desktop", "pearnly_core.cc_desktop.jobs")}
        stubs["pearnly_core.cc_desktop"].__path__ = [str(ROOT / "apps/pearnly_core/pearnly_core/cc_desktop")]  # 纯规则用真的
        guard = stubs["pearnly_erp_portal.access.guard"]
        guard.has = lambda capability, user=None: True
        guard.scope_filters = lambda *args, **kwargs: {}
        stubs["pearnly_erp_portal.access"].guard = guard
        contracts = stubs["pearnly_erp_portal.express.contracts"]
        contracts.CHOICE, contracts.READING = "choice_needed", "reading"
        contracts.MASTERS_WAITS = ("reading",)
        contracts.UNKNOWN_DOCUMENT, contracts.UNKNOWN_DOCUMENT_LOG = "unknown_document", "Write precheck: unknown document kind"
        push = stubs["pearnly_erp_portal.express.push"]
        push.PURCHASE, push.SALES = "Pearnly Purchase", "Pearnly Sales"
        push.company_of = lambda doctype, name: "CO-1"
        book = {"key": "BK-69", "label": "ABC 69", "path": "S:\\69EXP\\ABC", "writers": ["pc-1"]}
        prepared = {"PUR-1": {"payload": {}, "book": book}, "PUR-2": {"hold": "choice_needed:item", "book": book,
                                                                       "needed": []},
                    "PUR-3": {"hold": "express.account_set_missing"}}
        # 写账前置判定（11-05）：同一次准备的结论原样交回，这里只看写进哪份账套
        precheck = stubs["pearnly_erp_portal.express.precheck"]
        precheck.collect_document = lambda doctype, name: {"result": prepared[name], "items": [], "data": None}
        precheck.document_view = lambda doc_id, doctype, name, found=None: {"doc_id": doc_id}
        precheck.menu_item = lambda company, doctype, name: None  # 没停在定制菜单的子菜单（修法 D 见 test_erp_operator_menu_choice）
        precheck.dialog_item = lambda company, doctype, name: None  # 没停在中途框（1.12.23 ③）
        stubs["pearnly_erp_portal.express.api"]._options = lambda item, data: []
        stubs["pearnly_erp_portal.express.facts"].load = lambda key: None
        express = stubs["pearnly_erp_portal.express"]
        express.contracts, express.push = contracts, push
        express.api, express.facts = stubs["pearnly_erp_portal.express.api"], stubs["pearnly_erp_portal.express.facts"]
        express.precheck = precheck
        stubs["pearnly_erp_portal.masters"].company = stubs["pearnly_erp_portal.masters.company"]
        stubs["pearnly_core.cc_desktop"].jobs = stubs["pearnly_core.cc_desktop.jobs"]
        operator = _load("erp_operator_code_cc", ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py",
                         stubs)
        logged = []
        with mock.patch.dict(sys.modules, stubs), mock.patch.object(frappe.db, "get_value", lambda *a, **k: None), \
                mock.patch.object(frappe.db, "sql_list", lambda *a, **k: [], create=True), \
                mock.patch.object(frappe, "log_error", lambda title=None, message=None, **kw: logged.append(title), create=True):
            out = operator.precheck("CO-1", ["P:PUR-1", "P:PUR-2", "P:PUR-3", "X:bad"])
        by = {row["doc_id"]: row for row in out["documents"]}
        expected = {"account_set": "BK-69", "account_set_title": "ABC 69", "account_set_path": "S:\\69EXP\\ABC",
                    "connection": "", "connection_title": "", "writers": ["pc-1"]}
        self.assertEqual((by["P:PUR-1"]["state"], by["P:PUR-1"]["target"]), ("ready", expected))
        self.assertEqual((by["P:PUR-2"]["state"], by["P:PUR-2"]["target"]), ("choose", expected))
        self.assertNotIn("target", by["P:PUR-3"])  # 没选出账套
        # 认不得的编号种类是契约缺口：单独报码、记日志，不当成没有权限（11-16 H3「找不到就报没有权限」按类）
        self.assertEqual((by["X:bad"]["state"], by["X:bad"]["reason"]), ("blocked", contracts.UNKNOWN_DOCUMENT))
        self.assertEqual(logged, [contracts.UNKNOWN_DOCUMENT_LOG])
        self.assertIsNone(operator.book_target({"label": "no key"}))
        # 没有账套名写位置，没有位置就空着；账套键（book_key）是内部编号，不当名称（测试机1 11-13）
        self.assertEqual(operator.book_target({"key": "K", "path": "S:\\K"})["account_set_title"], "S:\\K")
        self.assertEqual(operator.book_target({"key": "K"})["account_set_title"], "")

    def test_cowork_takes_the_account_set_its_push_preparation_froze(self):
        """代录预检（`assistant.precheck_source.operator_check`）的账套与推送准备同一个 `_express_context`；每种结论都带上，挡下的（如票面税号与账套不符）也带。"""
        path = ROOT / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        found = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        # 代录预检在写账前置判定里（`assistant.precheck_source`）：取数、账套与挡单照旧走推送服务这几个函数
        self.assertNotIn("operator_check", found)
        checking = (ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/precheck_source.py").read_text(encoding="utf-8")
        parts = {node.name: ast.get_source_segment(checking, node) for node in ast.parse(checking).body
                 if isinstance(node, ast.FunctionDef)}
        self.assertIn('return document(history, posting_kind, conversation=True, operator=True)["legacy"]', parts["operator_check"])
        check = parts["document"] + parts["_legacy"]
        self.assertIn('found = service._express_context(doc, loaded, doc.push_account_set or None)\n'
                      '        target = service._operator_target(', check)
        self.assertLess(check.index("target = service._operator_target("), check.index("_require_matching_account("))
        for line in ('return {"state": "ready", "target": target}', '"target": target}',
                     '**({"target": target} if target else {})', 'return {"state": "choose", "needed": needed, "target": target}'):
            self.assertIn(line, check)
        namespace = {}
        exec(compile(ast.Module(body=[found["_operator_target"]], type_ignores=[]), str(path), "exec"), namespace)
        doc = Row(push_connection="C1")
        loaded = types.SimpleNamespace(doc=Row(label="Office Express"))
        made = namespace["_operator_target"](doc, loaded, {
            "target": types.SimpleNamespace(account_set="S:\\69EXP\\ABC"),
            "account_row": {"label": "ABC 69", "attributes": {"path": "S:\\69EXP\\ABC"}}})
        self.assertEqual(made, {"account_set": "S:\\69EXP\\ABC", "account_set_title": "ABC 69",
                                "account_set_path": "S:\\69EXP\\ABC", "connection": "C1",
                                "connection_title": "Office Express"})
        bare = namespace["_operator_target"](doc, types.SimpleNamespace(doc=Row()), {
            "target": types.SimpleNamespace(account_set="K"), "account_row": None})
        self.assertEqual((bare["account_set_title"], bare["account_set_path"], bare["connection_title"]), ("", "", ""))
        pathed = namespace["_operator_target"](doc, types.SimpleNamespace(doc=Row()), {
            "target": types.SimpleNamespace(account_set="K"), "account_row": {"label": "", "attributes": {"path": "S:\\K"}}})
        self.assertEqual(pathed["account_set_title"], "S:\\K")  # 没有名称写位置，不写账套键


class PendingMonthTests(unittest.TestCase):
    """B3：待处理按「公司 · 月份」，带本人这家这个月最近的对话。"""

    def setUp(self):
        STATE.update(queries=[], tables={})
        frappe.session.user = "a@example.com"
        self.engine = "claude"
        config = types.SimpleNamespace(engine_code=lambda: self.engine)
        package = types.ModuleType("pearnly_core.assistant")
        modules = {"pearnly_core.assistant": package}
        for name in ("ask", "config", "context", "contracts", "engine", "engines", "notices", "prefs", "projects", "relay",
                     "sidebar", "titles", "toolrun", "tools", "waits"):
            setattr(package, name, types.SimpleNamespace())
        package.config, package.contracts = config, assistant_contracts
        package.context = types.SimpleNamespace(SESSION="Pearnly Assistant Session")
        self.off = set()  # 不能代录的公司（账本是 MR.ERP，`projects.no_operator`）
        package.projects.no_operator = lambda refs, user: self.off & set(refs)
        self.sessions = _load("assistant_sessions_code_cc", CORE / "assistant/sessions.py", modules)

    def test_a_company_that_cannot_be_operated_says_so_on_its_row(self):
        # 12-22：代录模式的侧栏不出账本是 MR.ERP 的公司的占位行，页面靠这一项知道；能代录的不带这个键
        self.off, self.engine = {"CO-2"}, ""
        found = self.sessions.pending_months([{"company": "CO-1", "month": "2026-10"}, {"company": "CO-2", "month": "2026-10"}])
        self.assertEqual([(row["company"], row.get("operator")) for row in found], [("CO-1", None), ("CO-2", False)])

    def test_counts_by_company_and_month(self):
        items = [{"company": "CO-1", "month": "2026-10"}, {"company": "CO-1", "month": "2026-10"},
                 {"company": "CO-1", "month": "2026-09"}, {"company": "CO-2", "month": "2026-10"},
                 {"company": None, "month": "2026-10"}, {"company": "CO-1", "month": "2026-1"}]
        self.assertEqual(assistant_contracts.pending_months(items), [
            {"company": "CO-1", "month": "2026-10", "count": 2, "parties": [], "files": []},
            {"company": "CO-1", "month": "2026-09", "count": 1, "parties": [], "files": []},
            {"company": "CO-2", "month": "2026-10", "count": 1, "parties": [], "files": []}])
        self.assertEqual(assistant_contracts.pending_months([]), [])

    def test_placeholder_title_sources(self):
        # 侧栏三处 11-07：占位行按内容起名（对方名称，张数多的在前，最多 3 个；没有对方时第一个文件名），不写死月份
        items = [{"company": "CO-1", "month": "2026-10", "counterparty": "Makro", "filename": "a.pdf"},
                 {"company": "CO-1", "month": "2026-10", "counterparty": " BJC  Big C ", "filename": "b.pdf"},
                 {"company": "CO-1", "month": "2026-10", "counterparty": "BJC Big C", "filename": ""},
                 {"company": "CO-1", "month": "2026-10", "counterparty": "Lotus"},
                 {"company": "CO-1", "month": "2026-10", "counterparty": "7-Eleven"},
                 {"company": "CO-2", "month": "2026-10", "counterparty": "", "filename": "scan 01.jpg"}]
        out = assistant_contracts.pending_months(items)
        self.assertEqual(out[0]["parties"], ["BJC Big C", "Makro", "Lotus"])
        self.assertEqual(out[0]["files"], ["a.pdf"])
        self.assertEqual((out[1]["parties"], out[1]["files"]), ([], ["scan 01.jpg"]))

    def test_latest_own_open_conversation_of_that_company_and_month(self):
        session = lambda sid, project, period, modified, **extra: Row(  # noqa: E731
            name="r" + sid, session_id=sid, project=project, period=period, user=extra.get("user", "a@example.com"),
            engine_code=extra.get("engine", "claude"), archived=extra.get("archived", 0),
            operator_task=extra.get("operator_task"), modified=modified)
        STATE["tables"]["Pearnly Assistant Session"] = [
            session("old", "CO-1", "2026-10", "2026-10-01"), session("new", "CO-1", "2026-10", "2026-10-20"),
            session("archived", "CO-1", "2026-10", "2026-10-30", archived=1),
            session("task", "CO-1", "2026-10", "2026-10-31", operator_task="t001"),
            session("theirs", "CO-2", "2026-10", "2026-10-31", user="b@example.com"),
            session("engine", "CO-2", "2026-10", "2026-10-31", engine="other"),
            session("sep", "CO-1", "2026-09", "2026-09-05")]
        items = [{"company": "CO-1", "month": "2026-10"}, {"company": "CO-1", "month": "2026-09"},
                 {"company": "CO-2", "month": "2026-10"}]
        self.assertEqual(self.sessions.pending_months(items), [
            {"company": "CO-1", "month": "2026-10", "count": 1, "parties": [], "files": [], "conversation": "new"},
            {"company": "CO-1", "month": "2026-09", "count": 1, "parties": [], "files": [], "conversation": "sep"},
            {"company": "CO-2", "month": "2026-10", "count": 1, "parties": [], "files": [], "conversation": ""}])
        doctype, filters, order, limit = STATE["queries"][-1]
        self.assertEqual((doctype, order, limit), ("Pearnly Assistant Session", "modified desc, name desc",
                                                   self.sessions.MONTH_SCAN))  # 一次查询、有上限
        self.assertEqual(filters["user"], "a@example.com")

    def test_no_user_or_no_engine_means_no_conversation_and_no_query(self):
        items = [{"company": "CO-1", "month": "2026-10"}]
        frappe.session.user = "Guest"
        self.assertEqual(self.sessions.pending_months(items)[0]["conversation"], "")
        frappe.session.user = "a@example.com"
        self.engine = ""
        self.assertEqual(self.sessions.pending_months(items)[0]["conversation"], "")
        self.assertEqual(self.sessions.pending_months([]), [])
        self.assertEqual(STATE["queries"], [])


class StartTakesTheWholeListTests(Base):
    """第 4 项（主会话 11-10）：开始卡的资料一页 50 张，点开始只交页面已加载的那几页，第 51 张起悄悄漏掉（发布窗口全量流程
    实验栈积到 51 张、只交 50）。开始由服务端按这家公司这个月的完整待录清单交：去掉人移到「不入账」的、结果不明还没标的、
    同一张票已写进 Express 的（人点了「再录一次」的照交），不看页面加载了几页。"""

    TOTAL = 120

    def setUp(self):
        super().setUp()
        self.submitted = []
        rows = [{"doc_id": f"D{n:03d}", "group": "skip" if n == 7 else "purchase"} for n in range(1, self.TOTAL + 1)]
        states = {"D010": {"state": "blocked", "reason": tasks.RESULT_UNKNOWN}, "D060": {"state": "written", "docnum": "RR1"},
                  "D061": {"state": "written", "docnum": "RR2"}}

        def sources(company, period, offset, limit):
            page = rows[offset:offset + limit]
            following = offset + len(page)
            return {"documents": [dict(row) for row in page], "next_offset": following if following < len(rows) else None,
                    "total": len(rows)}

        def submit(company, doc_ids, batch, computer, answers):
            self.submitted.append((company, list(doc_ids), dict(batch)))
            return [{"doc_id": doc_id, "status": "sent"} for doc_id in doc_ids]

        STATE["hooks"]["pearnly_express_operator"].update(sources="p.sources", submit="p.submit", precheck="p.precheck")
        STATE["attrs"].update({"p.sources": sources, "p.submit": submit,
                               "p.precheck": lambda company, ids, **kw: {"documents": [
                                   {"doc_id": doc_id, **states.get(doc_id, {"state": "ready"})} for doc_id in ids]}})
        self.task = tasks.create("CO-1", "2026-10")["name"]

    def test_every_document_waiting_this_month_is_handed_in_not_only_the_loaded_page(self):
        # 11-11 一句话下令：交哪些单由写入计划按 `waiting` 的完整清单定（D061 用户说了再录一次），开始时整份交给任务
        wanted = [f"D{n:03d}" for n in range(1, self.TOTAL + 1) if n not in (7, 10, 60)]
        planned, _groups, skipped = api.waiting("CO-1", "2026-10", ["D061"])
        self.assertEqual(planned, wanted)  # 第 51 张起也在
        self.assertEqual(sorted(item["doc_id"] for item in skipped), ["D007", "D010", "D060"])
        out = api.hand_in("CO-1", self.task, planned, again=["D061"])
        company, handed, batch = self.submitted[-1]
        self.assertEqual(handed, wanted)  # 第 51 张起也交了；D061 用户说了再录一次照交
        self.assertEqual(batch["total"], len(wanted))
        self.assertEqual(batch["again"], ["D061"])
        self.assertEqual(len(out["results"]), len(wanted))
        doc = frappe.get_doc("Pearnly Express Operator Task", self.task)
        self.assertEqual(len(doc.documents), len(wanted))

    def entered(self, task=None):
        """开始前卡的「已入账」题（整份清单）。"""
        return api.entered_questions(task or self.task)["questions"]

    def reasons(self, task=None):
        again = api.again_of(task or self.task)
        planned, _groups, skipped = api.waiting("CO-1", "2026-10", again, task=task or self.task)
        return planned, {item["doc_id"]: item["reason"] for item in skipped if item["doc_id"] in ("D060", "D061")}

    def test_the_start_card_asks_about_every_entered_ticket_of_the_month_even_on_later_pages(self):
        # 用户 12-23「两个入口保持一致」：D060、D061 在第二页，页面还没加载也问；两张起先出总题
        whole, *each = self.entered()
        self.assertEqual((whole["kind"], whole["docs"], [q["docs"] for q in each]),
                         ("operator_again_all", ["D060", "D061"], [["D060"], ["D061"]]))

    def test_the_task_is_read_the_way_a_real_document_allows(self):
        # 实验栈 12-23：真的任务记录不能用下标取字段（替身是字典，能取）——卡片整张出不来
        from pearnly_core.express_operator import guide_start
        real = frappe.get_doc(tasks.DOCTYPE, self.task)
        only_get = type("Document", (), {"get": lambda _self, key, default=None: real.get(key, default)})()
        self.assertEqual(guide_start.listed_entered(only_get)[0]["docs"], ["D060", "D061"])

    def test_until_answered_an_entered_ticket_is_neither_written_nor_skipped(self):
        planned, why = self.reasons()
        self.assertEqual(why, {"D060": "held", "D061": "held"})
        self.assertNotIn("D060", planned)

    def test_the_answers_on_the_start_card_decide_what_the_plan_writes(self):
        whole, first, second = self.entered()
        done = api.answer_entered(self.task, json.dumps([{"key": whole["key"], "value": "each"}, {"key": first["key"], "value": "again"},
                                                         {"key": second["key"], "value": "skip"}]))
        self.assertEqual(done, {"answered": 2})
        self.assertEqual(self.entered(), [])  # 答过不再问
        planned, why = self.reasons()
        self.assertIn("D060", planned)
        self.assertEqual(why, {"D061": "already_entered"})

    def test_one_answer_for_all_covers_every_listed_ticket(self):
        whole = self.entered()[0]
        api.answer_entered(self.task, json.dumps([{"key": whole["key"], "value": "again"}]))
        self.assertEqual(api.again_of(self.task), ["D060", "D061"])

    def test_an_answer_to_a_question_that_changed_is_not_recorded(self):
        whole = self.entered()[0]
        tasks.leave_out(self.task, "skip", ["D061"])  # 题变成只剩一张
        self.assertEqual([q["kind"] for q in self.entered()], ["operator_again"])
        self.assertEqual(api.answer_entered(self.task, json.dumps([{"key": whole["key"], "value": "again"}])), {"answered": 0, "changed": True})
        self.assertEqual(api.again_of(self.task), [])

    def test_writing_again_is_only_for_the_book_it_was_answered_for(self):
        """第二轮独立审查（D-201）：在 A 本答的「再写一次」原来换到 B 本仍放行，不再问就在 B 本写出第二张。"""
        with mock.patch.object(tasks, "_ledger_id", lambda name: self.book):
            self.book = "A"
            whole = self.entered()[0]
            api.answer_entered(self.task, json.dumps([{"key": whole["key"], "value": "again"}]))
            self.assertEqual(api.again_of(self.task), ["D060", "D061"])
            self.book = "B"
            self.assertEqual((api.again_of(self.task), tasks.entered_choices(self.task)), ([], {}))
            self.assertTrue(self.entered())  # 重新问
            tasks.choose_entered(self.task, {"D060": "skip"})  # 在 B 本答的，不带上 A 本的
            self.assertEqual(tasks.entered_choices(self.task), {"D060": "skip"})
            frappe.get_doc(tasks.DOCTYPE, self.task).entered_choices = '{"D061": "again"}'  # 以前存的不知道答的是哪一本：重新问
            self.assertEqual(api.again_of(self.task), [])
            # 页面上的题是按 A 本出的、答的时候已经换到 B 本：不收，换新题
            row = json.dumps([{"key": self.entered()[0]["key"], "value": "again"}])
            self.assertEqual(api.answer_entered(self.task, row, "A"), {"answered": 0, "changed": True})
            self.assertEqual(api.entered_questions(self.task)["book"], "B")
            self.assertTrue(api.answer_entered(self.task, row, "B")["answered"])

    def same_ticket(self, *groups):
        """D-209：``groups`` 每组几张是同一张票。"""
        keys = {doc_id: {"key": group[0], "ref": "IV-" + group[0]} for group in groups for doc_id in group}
        STATE["hooks"]["pearnly_express_operator"].update(tickets="p.tickets")
        STATE["attrs"]["p.tickets"] = lambda company, ids: {doc_id: keys[doc_id] for doc_id in ids if doc_id in keys}

    def asked(self):
        return {q["docs"][0]: (q["title_key"], q["detail"]) for q in self.entered() if q["kind"] == "operator_again"}

    def why(self, *doc_ids):
        planned, _groups, skipped = api.waiting("CO-1", "2026-10", api.again_of(self.task), task=self.task)
        reasons = {item["doc_id"]: item["reason"] for item in skipped}
        return [("write" if doc_id in planned else reasons.get(doc_id)) for doc_id in doc_ids]

    def test_two_of_the_same_ticket_in_one_batch_ask_before_the_second_is_written(self):
        # D-209：同一批里两张相同的票，原来查重只认已写成的，两张都写进账本
        self.same_ticket(["D001", "D080"])
        self.assertEqual(self.asked()["D080"], ("guide.q.operator_twin", ""))
        self.assertNotIn("D001", self.asked())
        self.assertEqual(self.why("D001", "D080"), ["write", "held"])   # 没答之前第二张不写
        tasks.choose_entered(self.task, {"D080": "skip"})
        self.assertEqual(self.why("D001", "D080"), ["write", "same_ticket"])
        tasks.leave_out(self.task, "skip", ["D001"])
        self.assertEqual(self.why("D080"), [api.LEFT_OUT])   # 答过不入账：相同的那张不写了也不悄悄写它

    def test_writing_it_again_lets_both_through_whichever_is_handed_first(self):
        self.same_ticket(["D001", "D080"])
        tasks.choose_entered(self.task, {"D080": "again"})
        self.assertNotIn("D080", self.asked())
        self.assertEqual(self.why("D001", "D080"), ["write", "write"])
        api.hand_in("CO-1", self.task, ["D080", "D001"], again=["D080"])
        # 先交的那张进了队列，后交的不能被当成重复跳过；没被问过的 D001 不记成「再写一次」，别处写成的同一张票照旧拦它（代码审查）
        self.assertEqual((self.submitted[-1][2]["again"], self.submitted[-1][2]["mates"]), (["D080"], {"D001": ["D080"]}))
        self.assertEqual(api.again_of(self.task), ["D080"])
        row = next(r for r in frappe.get_doc(tasks.DOCTYPE, self.task).documents if r.doc_id == "D001")
        row.state, row.reason = "not_done", "choice_needed"
        tasks.answer(self.task, "D001", [{"kind": "x", "value": "1"}])   # 中途停下、作答再交：放行还在
        self.assertEqual((self.submitted[-1][2].get("again"), self.submitted[-1][2]["mates"]), (None, {"D001": ["D080"]}))

    def test_the_card_of_the_first_copy_still_asks_what_it_lacks_after_the_second_was_written(self):
        # 代码审查：第二张答了再写一次、先写成了，停在选物料的第一张被标成已入账，题出不来，只剩「重试」来回停
        self.same_ticket(["D001", "D080"])
        tasks.choose_entered(self.task, {"D080": "again"})
        api.hand_in("CO-1", self.task, ["D080", "D001"], again=["D080"])
        row = next(r for r in frappe.get_doc(tasks.DOCTYPE, self.task).documents if r.doc_id == "D001")
        row.state, row.reason = "not_done", "choice_needed"
        asked = []
        STATE["attrs"]["p.precheck"] = lambda company, ids, again=(), mates=None: asked.append(mates) or {"documents": [
            {"doc_id": i, "state": "choose" if (mates or {}).get(i) else "written", "docnum": "RR-1", "needed": [{"kind": "x"}]} for i in ids]}
        [found] = api.precheck("CO-1", ["D001"], stopped=self.task)["documents"]
        self.assertEqual((found["state"], asked[-1]), ("choose", {"D001": ["D080"]}))
        self.assertIn("D001", api.waiting("CO-1", "2026-10", ["D080"], task=self.task)[0])

    def test_a_third_copy_is_asked_about_even_after_the_second_was_answered(self):
        # D-209 独立审查：三张相同，第二张答了再写一次、第一张这次不录，第三张没人同意就写了出去
        self.same_ticket(["D001", "D080", "D090"])
        tasks.choose_entered(self.task, {"D080": "again"})
        self.assertEqual(self.why("D001", "D080", "D090"), ["write", "write", "held"])
        tasks.leave_out(self.task, "skip", ["D001"])
        self.assertEqual(self.why("D080", "D090"), ["write", "held"])
        self.assertIn("D090", self.asked())
        from pearnly_core.express_operator import same_ticket
        self.assertEqual(same_ticket.mates("CO-1", ["D001", "D080", "D090"], ["D080"]), {"D001": ["D080"], "D090": ["D080"]})

    def test_a_ticket_answered_not_to_enter_can_still_be_written_when_the_user_names_it(self):
        # 代码审查：B 答过不入账，相同的 A 后来不录了，用户点名写 B：没有题可答、也交不进去
        self.same_ticket(["D001", "D080"])
        tasks.choose_entered(self.task, {"D080": "skip"})
        tasks.leave_out(self.task, "skip", ["D001"])
        self.assertEqual(self.why("D080"), [api.LEFT_OUT])   # 没点名：照人说的不写
        api.hand_in("CO-1", self.task, ["D080"])
        self.assertEqual(self.submitted[-1][1], ["D080"])

    def test_redoing_a_ticket_answered_not_to_enter_asks_again(self):
        self.same_ticket(["D001", "D080"])
        tasks.choose_entered(self.task, {"D080": "skip"})
        self.assertEqual(tasks.refused(self.task), ["D080"])
        tasks.leave_out(self.task, "retry", ["D080"])
        self.assertEqual(tasks.refused(self.task), [])
        self.assertIn("D080", self.asked())

    def test_the_same_copy_is_the_unasked_one_whatever_the_order_of_the_list(self):
        # 流程 erp.cc.guide.operator-same-ticket-twice：引导卡与待录清单次序相反，答了再写一次，没问过的那张交单时被当成要问的、没写
        from pearnly_core.express_operator import same_ticket
        self.same_ticket(["D001", "D080"])
        for order in (["D001", "D080"], ["D080", "D001"]):
            self.assertEqual(list(same_ticket.repeats("CO-1", order)), ["D080"])
            self.assertEqual(same_ticket.repeats("CO-1", order, again=["D080"]), {})

    def test_a_copy_that_cannot_be_written_or_is_already_a_copy_does_not_make_the_other_one_ask(self):
        # D-209 独立审查：两张互相问，全选不入账就一张都不写。D060 产品已说写过，D010 结果不明写不了
        self.same_ticket(["D060", "D070"], ["D010", "D020"])
        self.assertEqual(self.why("D070", "D020"), ["write", "write"])

    def test_this_conversations_own_document_comes_before_the_months_list(self):
        self.same_ticket(["D001", "D080"])
        with mock.patch.object(api, "_own", lambda task: {"D080"}):
            self.assertEqual(self.why("D001", "D080"), ["held", "write"])
            self.assertIn("D001", self.asked())   # 卡上问的与计划里待选择的是同一张

    def test_a_plan_for_named_documents_compares_only_those(self):
        self.same_ticket(["D001", "D080"])
        planned, _groups, _skipped = api.waiting("CO-1", "2026-10", [], task=self.task, among={"D080"})
        self.assertIn("D080", planned)   # 只写这一张：另一张这次不写，没有第二张可问

    def test_a_ticket_waiting_in_another_open_task_is_asked_about_too(self):
        self.same_ticket(["D001", "X1"], ["D002", "X2"])
        with mock.patch.object(tasks, "waiting_documents", lambda: [{"task": "T9", "doc_id": "X1", "reason": "waiting_for_cc"},
                                                                     {"task": "T8", "doc_id": "X2", "reason": "waiting_for_cc"}]), \
                mock.patch.object(tasks, "_ledger_id", lambda name: "B" if name == "T8" else "A"), \
                mock.patch.object(frappe, "get_all", lambda doctype, **k: ["T8", "T9"] if doctype == tasks.DOCTYPE else []):
            from pearnly_core.express_operator import same_ticket
            found = same_ticket.repeats("CO-1", ["D001", "D002"], task=self.task)
        self.assertEqual(found, {"D001": {"ref": "IV-D001", "reason": "already_queued"}})   # 写另一本账套的那张不算

    def test_the_question_says_how_the_other_one_stands(self):
        STATE["hooks"]["pearnly_express_operator"].update(written="p.written")
        STATE["attrs"]["p.written"] = lambda company, ids: [row for row in (
            {"doc_id": "D003", "ref": "IV3", "docnum": "", "reason": "already_queued"},
            {"doc_id": "D060", "ref": "IV60", "docnum": "RR1"}) if row["doc_id"] in ids]
        whole = self.entered()[0]
        self.assertEqual(whole["title_key"], "guide.q.operator_twin")   # 里面有没写完的，总题不说「已入账」
        self.assertEqual({k: v[0] for k, v in self.asked().items()}, {"D003": "guide.q.operator_twin", "D060": "guide.q.operator_again"})

    def test_a_task_from_before_the_column_keeps_skipping_without_a_question_answered(self):
        # 升级前建的任务没有这一栏（NULL）：没答也照原来的自动跳过，不卡在「待选择」；答了照答的
        frappe.get_doc(tasks.DOCTYPE, self.task).entered_choices = None
        planned, why = self.reasons()
        self.assertEqual(why, {"D060": "already_entered", "D061": "already_entered"})
        self.assertIn("D001", planned)
        whole = self.entered()[0]
        api.answer_entered(self.task, json.dumps([{"key": whole["key"], "value": "again"}]))
        self.assertEqual(self.reasons()[1], {})

    def test_the_product_is_told_which_tickets_to_judge_as_not_entered(self):
        seen = []
        STATE["attrs"]["p.precheck"] = lambda company, ids, again=(): seen.append(list(again)) or {"documents": []}
        api.precheck("CO-1", ["D060"], task=self.task)
        whole = self.entered_all_again()
        api.precheck("CO-1", ["D060"], task=self.task)
        self.assertEqual((seen[0], seen[-1]), ([], whole))

    def entered_all_again(self):
        tasks.choose_entered(self.task, {"D060": "again", "D061": "again"})
        return ["D060", "D061"]

    def test_a_task_hands_in_only_documents_still_waiting_on_the_whole_list(self):
        # 计划里有、开始前已不在待录清单里的（期间被移到不入账等）不交
        out = api.hand_in("CO-1", self.task, ["D001", "D007", "D200"])
        self.assertEqual(self.submitted[-1][1], ["D001"])
        # 没交的两张带原因（12-14 拼车补验 P4：原来只在一张都没交时才回，结果卡上只写「已跳过」）
        self.assertEqual(sorted(item["doc_id"] for item in out["skipped"]), ["D007", "D200"])
        self.assertTrue(all(item["reason"] for item in out["skipped"]))

    def test_the_pinned_computer_of_the_hand_in_is_kept_on_the_task(self):
        # 12-22 真机：同一本账套挂两台，单子落到另一台——产品钉的那台记在任务上，重交仍交回它
        submit = STATE["attrs"]["p.submit"]
        STATE["attrs"]["p.submit"] = lambda *args: [{**row, "computer": "D-1"} for row in submit(*args)]
        with mock.patch.object(tasks, "attach") as attach:
            api.hand_in("CO-1", self.task, ["D001"])
        self.assertEqual(attach.call_args.args[3], "D-1")

    def test_an_expired_task_is_not_handed_in(self):
        # B04：已失效的代录任务（7 天没动作 / 新任务已含同一张票）交单服务端拒，一张都不交
        planned, _groups, _skipped = api.waiting("CO-1", "2026-10", [])
        with mock.patch.object(tasks, "expired", return_value=True):
            with self.assertRaises(ValidationError_):
                api.hand_in("CO-1", self.task, planned)
        self.assertEqual(self.submitted, [])

    def test_the_page_cannot_start_writing(self):
        # 用户 11-10 / 主会话批复②：开始只由用户在对话里一句话下令（写入计划），页面没有开始接口
        source = (ROOT / "apps/pearnly_core/pearnly_core/express_operator/api.py").read_text(encoding="utf-8")
        head = source[:source.index("\ndef start(")]
        self.assertFalse(head.rstrip().endswith(")") and "@frappe.whitelist" in head.rstrip().splitlines()[-1])
        self.assertIn("\ndef hand_in(", source)
        shared = (ROOT / "frontend/assistant/src/components/tool-uis/operator-shared.ts").read_text(encoding="utf-8")
        self.assertNotIn('API + "start"', shared)

    def test_nothing_waiting_is_refused_instead_of_starting_an_empty_task(self):
        # 11-30 起不再是笼统的「请求无效」：一张都不在待录清单里，回结构化状态与逐张原因，不建空批次
        STATE["attrs"]["p.sources"] = lambda company, period, offset, limit: {"documents": [], "next_offset": None}
        out = api.start("CO-1", ["D001"], task=self.task)
        self.assertEqual(out["status"], api.NOTHING_HANDED_IN)
        self.assertEqual(out["skipped"], [{"doc_id": "D001", "reason": api.NOT_WAITING}])
        self.assertEqual(self.submitted, [])



class HandsInByBatches(Base):
    """12-22 限制整改 G-15：一次 201–1000 张原来开始时整批「请求无效」。先当场交一批，其余记成排队、由后台接着按批交完；答案先记下。"""

    def setUp(self):
        super().setUp()
        self.submitted, self.queued, self.remembered = [], [], {}
        self.rows = [{"doc_id": f"D{n:04d}", "group": "purchase"} for n in range(450)]
        self.ids = [row["doc_id"] for row in self.rows]

        def sources(company, period, offset, limit):
            page = self.rows[offset:offset + limit]
            following = offset + len(page)
            return {"documents": [dict(row) for row in page], "next_offset": following if following < len(self.rows) else None}

        def submit(company, doc_ids, batch, computer, answers):
            self.submitted.append((list(doc_ids), dict(batch), dict(answers or {})))
            return [{"doc_id": doc_id, "status": "sent"} for doc_id in doc_ids]

        STATE["hooks"]["pearnly_express_operator"].update(sources="p.sources", submit="p.submit", precheck="p.precheck",
                                                          status="p.status")
        STATE["attrs"].update({"p.sources": sources, "p.submit": submit,
                               "p.status": lambda company, ids: [{"doc_id": i, "state": "queued"} for i in ids],
                               "p.precheck": lambda company, ids, again=(): {"documents": [{"doc_id": i, "state": "ready"} for i in ids]}})
        self.task = tasks.create("CO-1", "2026-10")["name"]
        self.locked = False
        lock = types.SimpleNamespace(acquire=lambda blocking=True: not self.locked, release=lambda: None)
        held = self.remembered
        cache = types.SimpleNamespace(lock=lambda *a, **k: lock, hgetall=lambda key: {field.encode(): value for field, value in (held.get(key) or {}).items()},
                                         hset=lambda key, field, value: held.setdefault(key, {}).__setitem__(field, value),
                                         hdel=lambda key, fields: [held.get(key, {}).pop(f, None) for f in ([fields] if isinstance(fields, str) else fields)],
                                         expire_key=lambda key, seconds: None)
        for patcher in (mock.patch.object(frappe, "enqueue", lambda job, **kw: self.queued.append((job, kw)), create=True),
                        mock.patch.object(frappe, "cache", cache, create=True),
                        mock.patch.object(frappe, "set_user", lambda user: None, create=True),
                        mock.patch.object(frappe.local, "site", "s", create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def waiting(self):
        return [row.doc_id for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents
                if row.reason == tasks.HANDING_IN]

    def test_450_documents_go_in_by_batches_and_none_is_refused(self):
        out = api.hand_in("CO-1", self.task, self.ids, again=["D0449"], answers={"D0300": [{"kind": "payment", "value": "cash"}]})
        self.assertEqual(len(out["results"]), 450)
        self.assertEqual((len(self.submitted[0][0]), len(self.waiting()), len(self.queued)), (200, 250, 1))
        self.assertNotIn("D0449", self.submitted[0][0])         # 说了再录一次的也分批（D-100），放行跟着它那一批走
        self.assertEqual(self.waiting_after_settle(), 250)       # 页面收尾不抢着交
        while self.queued:                                       # 后台一趟接一趟
            job, kw = self.queued.pop()
            self.queued.clear()
            self.assertEqual(job, tasks.HAND_JOB)
            tasks.hand_next(kw["name"])
        given = {doc_id: rows for _ids, _batch, answers in self.submitted for doc_id, rows in answers.items()}
        self.assertEqual(given["D0300"], [{"kind": "payment", "value": "cash"}])   # 同意过的答案随那一批交
        self.assertEqual([len(ids) for ids, _batch, _answers in self.submitted], [200] + [20] * 12 + [10])
        self.assertEqual({doc_id for _ids, batch, _answers in self.submitted for doc_id in batch.get("again") or ()}, {"D0449"})
        # 第几张、共几张按整次数：桌面版录到最后一张才收尾、退出 Express，不是每一小批退一次
        self.assertEqual({batch["total"] for _ids, batch, _answers in self.submitted}, {450})
        self.assertEqual([batch.get("offset", 0) for _ids, batch, _answers in self.submitted], [0, *range(200, 450, 20)])
        self.assertEqual(sorted(i for ids, _batch, _answers in self.submitted for i in ids), self.ids)   # 不重不漏
        self.assertEqual(self.waiting(), [])
        self.assertEqual(frappe.get_doc("Pearnly Express Operator Task", self.task).status, "queued")

    def test_what_was_answered_for_one_book_is_not_handed_in_for_another(self):
        """第三轮独立审查（D-201）：分批交到一半人换了账套，留着的「再写一次」原来照样放行，在新的那本写出第二张；答案也会按新的那本记。"""
        book = {"id": "A"}
        with mock.patch.object(tasks, "_ledger_id", lambda name: book["id"]):
            api.hand_in("CO-1", self.task, self.ids, again=["D0210", "D0449"], answers={"D0300": [{"kind": "payment", "value": "cash"}]})
            book["id"] = "B"
            while self.waiting():
                tasks.hand_next(self.task)
        self.assertEqual(sorted(i for ids, _batch, _answers in self.submitted for i in ids), self.ids)  # 单照交，由产品按 B 本查有没有写过
        self.assertFalse([batch["again"] for _ids, batch, _answers in self.submitted[1:] if batch.get("again")])
        self.assertFalse([answers for _ids, _batch, answers in self.submitted[1:] if answers])

    def test_the_book_the_user_agreed_on_goes_with_the_batch_and_is_kept_when_it_changes_on_the_way(self):
        """第四轮审查：当场交的那批途中换了账套，停在等电脑的那张原来把放行记成新账套的，之后带着它在新的那本写第二张。"""
        book, submit = {"id": "A"}, STATE["attrs"]["p.submit"]

        def switching(company, ids, batch, computer, answers):
            self.assertFalse(tasks.moved(batch))
            book["id"] = "B"
            self.assertTrue(tasks.moved(batch))
            return [{**row, "status": "waiting_for_cc"} if row["doc_id"] == "D0001" else row for row in submit(company, ids, batch, computer, answers)]

        STATE["attrs"]["p.submit"] = switching
        with mock.patch.object(tasks, "_ledger_id", lambda name: book["id"]):
            api.hand_in("CO-1", self.task, ["D0001", "D0002"], again=["D0001"])
            self.assertEqual(self.submitted[0][1]["book"], "A")
            self.assertEqual(tasks._held(self.task), {})      # B 本不认
            book["id"] = "A"
            self.assertTrue(tasks._held(self.task)["D0001"]["again"])
        self.assertFalse(tasks.moved({"task": self.task}))    # 没带的照旧

    def test_answers_on_a_card_drawn_for_another_book_are_not_recorded(self):
        """第四轮审查：开着的卡按 A 本出题，换到 B 本以后再答，A 本的科目、物料会记进 B 本。"""
        rows = {"D0001": [{"kind": "account", "subject": "x", "value": "5100"}]}
        with mock.patch.object(tasks, "_ledger_id", lambda name: "B"), mock.patch.object(tasks, "answer") as one, mock.patch.object(tasks, "answer_many") as many:
            self.assertEqual(api.precheck("CO-1", ["D0001"], stopped=self.task)["book"], "B")
            self.assertNotIn("book", api.precheck("CO-1", ["D0001"]))
            self.assertEqual(api.remember("CO-1", rows, self.task, "A"), {"saved": 0, "changed": True})
            self.assertEqual(api.task_answer(self.task, "D0001", rows["D0001"], "A"), {"changed": True})
            self.assertEqual(api.task_answer_many(self.task, rows, "A"), {"changed": True})
            one.assert_not_called(), many.assert_not_called()
            api.task_answer(self.task, "D0001", [], "A")               # 「重试」没有答案：照交
            api.task_answer(self.task, "D0001", rows["D0001"], "B")
            api.task_answer(self.task, "D0001", rows["D0001"])         # 旧页面不带
            api.task_answer_many(self.task, rows, "B")
            self.assertEqual((one.call_count, many.call_count), (3, 1))
            self.assertEqual((one.call_args_list[1].args[-1], many.call_args.args[-1]), ("B", "B"))  # 核过的那一本一路带到交单

    def test_the_book_the_plan_was_checked_against_is_the_one_answers_count_for(self):
        """第五轮审查：写入计划核完账套、到交单取账套之间换了，「再写一次」原来会标成新的那本；已交过的任务再交、撞冲突重来也一样。"""
        with mock.patch.object(tasks, "_ledger_id", lambda name: "B"):
            api.hand_in("CO-1", self.task, ["D0001"], again=["D0001"], book="A")
            self.assertEqual(self.submitted[-1][1]["book"], "A")
            doc = frappe.get_doc(tasks.DOCTYPE, self.task)
            for row in doc.documents:
                row.state, row.reason = "not_done", "choice_needed:account"
            tasks.rehand(doc, ["D0001"], {}, ["D0001"], book="A")
            self.assertEqual((self.submitted[-1][1]["book"], tasks.moved(self.submitted[-1][1])), ("A", True))

    def test_a_release_kept_while_the_computer_gets_ready_ends_when_the_book_changes(self):
        """同上：说了「再写一次」的停在等电脑，这时换了账套，任务收尾自动重交——不带放行。换回来的仍算数。"""
        book = {"id": "A"}
        with mock.patch.object(tasks, "_ledger_id", lambda name: book["id"]):
            tasks.hold(self.task, ["D0001"], {"D0001": [{"kind": "account", "value": "5100"}]}, ["D0001"])
            self.assertTrue(tasks._held(self.task)["D0001"]["again"])
            book["id"] = "B"
            self.assertEqual(tasks._held(self.task), {})
            tasks.hold(self.task, ["D0002"], None, ["D0002"], "A")  # 早先对 A 本答的、换了以后才留：仍记 A 本
            self.assertEqual(tasks._held(self.task), {})
            book["id"] = "A"
            self.assertEqual(sorted(tasks._held(self.task)), ["D0001", "D0002"])

    def choosing_books(self):
        """D-211：对话的账套此刻是 ``self.book``；记下每批交单时写的是哪本。"""
        self.book, self.wrote = "A", []
        submit = STATE["attrs"]["p.submit"]

        def writes(company, doc_ids, batch, computer, answers):
            for doc_id in doc_ids:
                self.wrote.append((doc_id, (ledger._held_for({"operator_task": batch["id"]}) or self.book)))
                if len(self.wrote) == self.switch_at:
                    self.book = "B"   # 一批交到一半，用户在右栏换了账套
            return submit(company, doc_ids, batch, computer, answers)

        def chosen(session, wanted, by=""):
            self.book = wanted
            return {"status": "set", "ledger": wanted}

        from pearnly_core.assistant import ledger
        STATE["attrs"]["p.submit"], self.switch_at, self.pulled = writes, 0, []
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": self.pulled.extend(ids) or {i: "withdrawn" for i in ids}
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "queued" if i in dict(self.wrote) else "cancelled"} for i in ids]  # 没交出去的产品说已取消
        for name, value in (("of_task", lambda task: {"id": ledger._held_for({"operator_task": task}) or self.book, "options": [{"id": "A", "label": "T.8"}, {"id": "B", "label": "T.9"}, {"id": "C", "label": "T.10"}]}),
                            ("same", lambda project, left, right: left == right), ("choose", chosen)):
            patcher = mock.patch.object(ledger, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_background(self):
        while self.queued:
            _job, kw = self.queued.pop()
            self.queued.clear()
            tasks.hand_next(kw["name"])

    def stopped_for_book(self):
        return [row.doc_id for row in frappe.get_doc(tasks.DOCTYPE, self.task).documents if str(row.reason).startswith("choice_needed:operator_ledger")]

    def switched_midway(self, at=210):
        """450 张，交到第 ``at`` 张时换成 B 本；后台跑完。"""
        self.choosing_books()
        self.switch_at = at
        api.hand_in("CO-1", self.task, self.ids, answers={"D0300": [{"kind": "party", "value": "A-ONLY"}]})
        self.run_background()

    def test_changing_the_account_set_midway_stops_the_rest_and_asks_once(self):
        # D-211：原来剩下的直接写进新选的那本；这一批交到一半换的，也仍写进开始时那本
        self.stops_after(210, 220)

    def test_changing_it_within_the_first_batch_keeps_that_batch_in_one_account_set(self):
        self.stops_after(10, 200)

    def stops_after(self, at, done):
        self.switched_midway(at)
        self.assertEqual({book for _doc, book in self.wrote}, {"A"})
        self.assertEqual((len(self.wrote), len(self.stopped_for_book())), (done, 450 - done))
        self.assertEqual(sorted(self.pulled), self.stopped_for_book())   # 产品那边也标停，不会自己按直写写出去
        self.assertEqual(frappe.get_doc(tasks.DOCTYPE, self.task).status, "queued")   # 交出去的照录
        rows = api.precheck("CO-1", self.stopped_for_book(), stopped=self.task)["documents"]
        self.assertEqual(len(rows), 450 - done)
        [need] = {json.dumps(row["needed"], ensure_ascii=False) for row in rows}   # 一题
        need = json.loads(need)[0]
        self.assertEqual((need["kind"], [o["name"] for o in need["options"]], need["current"]), ("account_set", ["T.8", "T.9"], ""))
        self.assertTrue(need["label"].startswith("T.8 · "))

    def answer_book(self, value):
        stopped = self.stopped_for_book()
        subject = api.precheck("CO-1", stopped[:1], stopped=self.task)["documents"][0]["needed"][0]["subject"]
        self.wrote.clear(), self.submitted.clear()
        self.switch_at = 0
        tasks.answer_many(self.task, {doc_id: [{"kind": "account_set", "subject": subject, "value": value}] for doc_id in stopped})
        self.run_background()
        return stopped

    def given(self):
        return {doc_id: rows for _ids, _batch, answers in self.submitted for doc_id, rows in answers.items() if rows}

    def test_answering_the_first_account_set_puts_the_conversation_back_and_goes_on(self):
        self.switched_midway()
        stopped = self.answer_book("A")
        self.assertEqual((self.book, sorted(self.wrote)), ("A", [(doc_id, "A") for doc_id in stopped]))
        self.assertEqual(self.given(), {"D0300": [{"kind": "party", "value": "A-ONLY"}]})   # 原来同意过的答案还在，账套那题不交给产品
        self.assertEqual(self.stopped_for_book(), [])

    def test_answering_the_new_account_set_writes_there_without_the_old_answers(self):
        self.switched_midway()
        stopped = self.answer_book("B")
        self.assertEqual((self.book, sorted(self.wrote)), ("B", [(doc_id, "B") for doc_id in stopped]))
        self.assertEqual(self.given(), {})   # 按 A 本答的编码不带进 B 本

    def test_nothing_is_written_until_the_account_set_is_answered(self):
        self.switched_midway()
        stopped, self.switch_at = self.stopped_for_book(), 0
        self.wrote.clear()
        tasks.settle(self.task)
        tasks.answer_many(self.task, {doc_id: [] for doc_id in stopped})   # 旧页面点【重试】、没答这一题
        self.run_background()
        self.assertEqual((self.wrote, self.stopped_for_book()), ([], stopped))
        self.book = "A"   # 人自己换回来了：不用问
        self.assertEqual(api.precheck("CO-1", stopped[:1], stopped=self.task)["documents"][0]["state"], "ready")
        tasks.answer_many(self.task, {doc_id: [] for doc_id in stopped})
        self.run_background()
        self.assertEqual(sorted(self.wrote), [(doc_id, "A") for doc_id in stopped])

    def test_the_answer_on_the_card_wins_over_a_change_made_while_it_was_open(self):
        # 独立审查：题开着时右栏又换回 A，点卡上的 B，原来写进 A；换成了第三本时点 B，原来停着没有出口
        for between in ("A", "C"):
            with self.subTest(between=between):
                self.setUp()
                self.switched_midway()
                subject = api.precheck("CO-1", self.stopped_for_book()[:1], stopped=self.task)["documents"][0]["needed"][0]["subject"]
                stopped, self.book, self.switch_at = self.stopped_for_book(), between, 0
                self.wrote.clear()
                tasks.answer_many(self.task, {doc_id: [{"kind": "account_set", "subject": subject, "value": "B"}] for doc_id in stopped})
                self.run_background()
                self.assertEqual((self.book, {book for _doc, book in self.wrote}, len(self.wrote)), ("B", {"B"}, len(stopped)))

    def test_an_account_set_that_cannot_be_chosen_any_more_is_asked_again_on_a_new_card(self):
        self.switched_midway()
        stopped = self.stopped_for_book()
        from pearnly_core.assistant import ledger
        self.wrote.clear()
        reason = lambda: frappe.get_doc(tasks.DOCTYPE, self.task).documents[-1].reason  # noqa: E731
        before = reason()
        with mock.patch.object(ledger, "choose", lambda *a, **k: {"status": "refused"}):
            tasks.answer_many(self.task, {doc_id: [{"kind": "account_set", "subject": "@handedA", "value": "A"}] for doc_id in stopped})
        self.assertEqual((self.wrote, self.stopped_for_book()), ([], stopped))
        self.assertNotEqual(reason(), before)   # 原因变了，记下新的时刻，页面出新卡，不停在已答的那张

    def test_a_refresh_while_a_batch_is_being_handed_in_does_not_stop_what_is_already_going(self):
        # 独立审查：后台正交一批时换了账套，同时来一次收尾：已交进 A 的被标成待选账套，没人再管
        self.choosing_books()
        api.hand_in("CO-1", self.task, self.ids)
        submit = STATE["attrs"]["p.submit"]

        def meanwhile(company, doc_ids, batch, computer, answers):
            self.book = "B"
            with mock.patch.object(frappe.local, "pearnly_held_ledger", None, create=True):   # 收尾在另一个进程里，没有这一趟钉着的账套
                tasks.settle(self.task)
            return submit(company, doc_ids, batch, computer, answers)

        STATE["attrs"]["p.submit"] = meanwhile
        tasks.hand_next(self.task)
        rows = {row.doc_id: (row.state, row.reason) for row in frappe.get_doc(tasks.DOCTYPE, self.task).documents}
        self.assertEqual({rows[doc_id] for doc_id, _book in self.wrote}, {("queued", "")})
        self.assertEqual((len(self.wrote), len(self.stopped_for_book()), set(self.pulled) & {doc for doc, _book in self.wrote}), (220, 230, set()))

    def test_documents_already_handed_in_are_pulled_back_or_followed_when_the_switch_came_meanwhile(self):
        # 复核：等电脑的正交进 A 时换成 B，另一趟收尾把它们标成待选账套；后来交进去的没人撤，答 B 也照样写进 A
        self.choosing_books()
        rows = lambda: {row.doc_id: row for row in frappe.get_doc(tasks.DOCTYPE, self.task).documents}  # noqa: E731
        api.hand_in("CO-1", self.task, self.ids[:4])
        for row in rows().values():
            row.state, row.reason = "not_done", "choice_needed:operator_ledger"
        done = {"D0000": "withdrawn", "D0001": "writing", "D0002": "settled", "D0003": "withdrawn"}
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": {i: done[i] for i in ids}
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "saved", "docnum": "RR9"} for i in ids]
        doc = frappe.get_doc(tasks.DOCTYPE, self.task)
        tasks._reclaim(doc, {"D0000", "D0001", "D0002"})
        self.assertEqual([(rows()[i].state, rows()[i].docnum or "") for i in self.ids[:4]],
                         [("not_done", ""), ("queued", ""), ("saved", "RR9"), ("not_done", "")])

    def test_a_retry_that_starts_over_does_not_ask_about_what_the_first_pass_handed_in(self):
        # 复核：点【重试】交进 A，途中换成 B、保存撞冲突整笔重来：上一遍已交出去的照排队算，不说待选
        self.choosing_books()
        api.hand_in("CO-1", self.task, self.ids[:2])
        for row in frappe.get_doc(tasks.DOCTYPE, self.task).documents:
            row.state, row.reason = "not_done", "read_failed"
        self.book = "B"
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "queued" if i == "D0000" else "cancelled"} for i in ids]
        tasks.answer_many(self.task, {"D0000": [], "D0001": []})
        self.assertEqual([(row.state, row.reason) for row in frappe.get_doc(tasks.DOCTYPE, self.task).documents],
                         [("queued", ""), ("not_done", "choice_needed:operator_ledger")])

    def test_the_account_set_the_plan_named_is_the_one_written_and_kept_with_the_approvals(self):
        # 独立审查：计划复述 A、判定途中换成 B，原来 450 张全进 B；A 本答的「再写一次」记到了 B 名下
        self.choosing_books()
        judge = STATE["attrs"]["p.precheck"]
        STATE["attrs"]["p.precheck"] = lambda company, ids: setattr(self, "book", "B") or judge(company, ids)
        api.hand_in("CO-1", self.task, self.ids, again=["D0003"], book="A")
        self.run_background()
        self.assertEqual({book for _doc, book in self.wrote}, {"A"})
        self.assertEqual(len(self.stopped_for_book()), 250)
        self.assertEqual(api.again_of(self.task), [])   # 此刻是 B 本：A 本的放行不算
        self.book = "A"
        self.assertEqual(api.again_of(self.task), ["D0003"])

    def test_documents_queued_before_the_upgrade_are_covered_from_the_next_batch(self):
        self.choosing_books()
        api.hand_in("CO-1", self.task, self.ids)
        for row in frappe.get_doc(tasks.DOCTYPE, self.task).documents:
            row.handed_ledger = ""
        self.switch_at = 215
        self.run_background()
        self.assertEqual(({book for _doc, book in self.wrote}, len(self.stopped_for_book())), ({"A"}, 230))

    def test_a_document_waiting_for_the_computer_is_asked_about_too(self):
        # 同类：电脑没好的等好了自动再交，中途换了账套同样停下问
        self.choosing_books()
        submit = STATE["attrs"]["p.submit"]
        STATE["attrs"]["p.submit"] = lambda company, ids, *a: [{"doc_id": i, "status": "waiting_for_cc"} for i in ids]
        api.hand_in("CO-1", self.task, self.ids[:3])
        STATE["attrs"]["p.submit"], self.book = submit, "B"
        tasks.settle(self.task)
        self.assertEqual((self.wrote, self.stopped_for_book()), ([], self.ids[:3]))

    def waiting_after_settle(self):
        tasks.settle(self.task)
        self.assertEqual(len(self.submitted), 1)
        return len(self.waiting())

    def refusing(self, error):
        """D0205 排着时被删了 / 撞上冲突：产品逐张交、逐张落库，交到它报错；前面几张已经交上，再交回「已在路上」。"""
        submit, handed = STATE["attrs"]["p.submit"], set()

        def refuse(company, doc_ids, batch, computer, answers):
            out = []
            for doc_id in doc_ids:
                if doc_id == "D0205":
                    raise error
                out += [{"doc_id": doc_id, "status": "already_pending"}] if doc_id in handed else \
                    submit(company, [doc_id], batch, computer, answers)
                handed.add(doc_id)
            return out

        STATE["attrs"]["p.submit"] = refuse

    def rows_of(self):
        return {row.doc_id: row for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents}

    def finish_handing(self):
        while self.waiting():
            tasks.hand_next(self.task)

    def test_a_document_the_user_skips_before_its_turn_is_never_handed_in(self):
        api.hand_in("CO-1", self.task, self.ids)
        out = tasks.push_control(self.task, "skip", ["D0400", "D0010"])
        self.assertEqual([item["doc_id"] for item in out["queued"]], ["D0400", "D0010"])
        self.assertEqual([item["doc_id"] for item in tasks.take_controls(self.task)], ["D0010"])   # 电脑手里没有的不交给电脑
        self.finish_handing()
        self.assertNotIn("D0400", [i for ids, _batch, _answers in self.submitted for i in ids])
        self.assertEqual((self.rows_of()["D0400"].state, self.rows_of()["D0010"].state), ("cancelled", "queued"))

    def test_a_document_skipped_at_the_moment_it_is_handed_in_is_taken_back_and_the_others_stay(self):
        api.hand_in("CO-1", self.task, self.ids)
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        taken = []
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": taken.extend(ids) or {i: "withdrawn" for i in ids}
        submit = STATE["attrs"]["p.submit"]

        def skipping(company, ids, *rest):
            if "D0205" in ids:
                tasks.push_control(self.task, "skip", ["D0205"])
            return submit(company, ids, *rest)

        STATE["attrs"]["p.submit"] = skipping
        self.finish_handing()
        self.assertEqual((set(taken), self.rows_of()["D0205"].state), ({"D0205"}, "cancelled"))
        self.assertEqual({row.state for doc_id, row in self.rows_of().items() if doc_id != "D0205"}, {"queued"})

    def test_answers_of_an_earlier_round_do_not_come_back(self):
        old, new = [{"kind": "account", "value": "X"}], [{"kind": "account", "value": "Y"}]
        api.hand_in("CO-1", self.task, self.ids, answers={i: old for i in self.ids})
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, computer, answers: self.submitted.append((list(ids), batch, dict(answers))) or [
            {"doc_id": i, "status": "failed", "reason": tasks.CHOICE_NEEDED + ":account"} for i in ids]
        self.finish_handing()
        self.submitted.clear()
        tasks.answer(self.task, "D0300", new)          # 一张改答 Y，同一问的其余一起交回：照产品刚记下的，不带旧的 X
        self.finish_handing()
        given = {i: answers.get(i) for _ids, _batch, answers in self.submitted for i in _ids}
        self.assertEqual((given.pop("D0300"), set(map(str, given.values()))), (new, {"None"}))

    def test_while_the_computer_is_off_only_a_few_are_tried_and_the_rest_follow_once_it_is_back(self):
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, *rest: self.submitted.append((list(ids), dict(batch), {})) or [
            {"doc_id": i, "status": tasks.WAITING_FOR_CC} for i in ids]
        api.hand_in("CO-1", self.task, self.ids, again=self.ids)
        self.finish_handing()
        self.submitted.clear()
        tasks.settle(self.task)
        self.assertEqual([len(ids) for ids, _batch, _answers in self.submitted], [tasks.HAND_STEP] * 2)   # 头 20 张，再从后面匀着 20 张
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, *rest: self.submitted.append((list(ids), dict(batch), {})) or [
            {"doc_id": i, "status": "sent"} for i in ids]
        self.submitted.clear()
        tasks.settle(self.task)
        self.finish_handing()
        self.assertEqual({row.reason for row in self.rows_of().values()}, {""})
        self.assertEqual(sorted(i for ids, _batch, _answers in self.submitted for i in ids), self.ids)
        self.assertEqual(sorted(i for _ids, batch, _answers in self.submitted for i in batch["again"]), self.ids)   # 等着的也还记得「再写一次」

    def mark(self):
        """库里此刻的单据行；``back`` 照它还原（替身的任务是同一个对象，回滚要自己还原）。"""
        seen = {i: (row.state, row.reason) for i, row in self.rows_of().items()}

        def back():
            for i, row in self.rows_of().items():
                row.state, row.reason = seen[i]
        return back

    def off(self, only=None):
        """电脑没准备好：``only`` 给了就只有这几张等着。"""
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, computer, answers: self.submitted.append((list(ids), dict(batch), dict(answers))) or [
            {"doc_id": i, "status": tasks.WAITING_FOR_CC if only is None or i in only else "sent"} for i in ids]

    def test_the_first_ones_being_stuck_does_not_hold_back_the_others(self):
        self.off()
        api.hand_in("CO-1", self.task, self.ids)
        self.finish_handing()
        self.off(only=set(self.ids[:30]))       # 前 30 张要写的那份账套还没好，别的好了
        tasks.settle(self.task)
        self.finish_handing()
        self.assertEqual({i for i, row in self.rows_of().items() if row.reason}, set(self.ids[:30]))

    def test_the_computer_back_with_many_waiting_is_told_the_whole_count(self):
        self.off()
        api.hand_in("CO-1", self.task, self.ids)
        self.finish_handing()
        self.submitted.clear()
        self.off(only=set())
        tasks.settle(self.task)
        self.finish_handing()
        self.assertEqual({batch["total"] for _ids, batch, _answers in self.submitted}, {450})

    def test_stop_then_continue_keeps_the_answers_and_enter_again(self):
        given = [{"kind": "payment", "value": "cash"}]
        api.hand_in("CO-1", self.task, self.ids, again=["D0400"], answers={"D0300": given})
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": {i: "withdrawn" for i in ids}
        tasks.push_control(self.task, tasks.STOP, [])
        self.submitted.clear()
        tasks.resume(self.task)
        self.finish_handing()
        self.assertEqual({i: answers[i] for _ids, _batch, answers in self.submitted for i in answers if answers[i]}, {"D0300": given})
        self.assertEqual([i for _ids, batch, _answers in self.submitted for i in batch.get("again") or ()], ["D0400"])

    def test_a_save_that_collides_does_not_forget_enter_again(self):
        self.off()
        api.hand_in("CO-1", self.task, self.ids[:3], again=["D0001"])
        pending, save, self.submitted[:] = [], tasks._save, []
        self.off(only=set())
        back = self.mark()

        def collide(doc):
            if len(self.submitted) == 1:
                back()
                pending.clear()                 # 回滚：提交后才做的都不做了
                raise frappe.TimestampMismatchError("saved meanwhile")
            return save(doc)

        with mock.patch.object(frappe.db, "after_commit", types.SimpleNamespace(add=pending.append)), mock.patch.object(tasks, "_save", collide):
            tasks.settle(self.task)
        self.assertEqual([batch.get("again") for _ids, batch, _answers in self.submitted], [["D0001"], ["D0001"]])

    def test_a_document_skipped_while_waiting_ones_are_tried_again_is_taken_back(self):
        self.off()
        api.hand_in("CO-1", self.task, self.ids[:3])
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        taken, state = [], {}
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": taken.extend(ids) or {i: "withdrawn" for i in ids}

        def skipping(company, ids, *rest):
            if not state:
                state["skipped"] = True         # 交单途中产品提交、放开了任务行：用户这时说跳过，收尾那一遍保存就撞上
                tasks.push_control(self.task, "skip", ["D0001"])
                state["back"] = self.mark()
            return [{"doc_id": i, "status": "sent"} for i in ids]

        STATE["attrs"]["p.submit"] = skipping
        save = tasks._save

        def collide(doc):
            if "back" in state:
                state.pop("back")()
                raise frappe.TimestampMismatchError("saved meanwhile")
            return save(doc)

        with mock.patch.object(tasks, "_save", collide):
            tasks.settle(self.task)
        self.assertEqual((set(taken), self.rows_of()["D0001"].state), ({"D0001"}, "cancelled"))

    def test_a_skipped_document_the_product_refused_stays_skipped_and_can_be_redone(self):
        api.hand_in("CO-1", self.task, self.ids)
        submit = STATE["attrs"]["p.submit"]

        def refusing(company, ids, *rest):
            if "D0205" in ids:
                tasks.push_control(self.task, "skip", ["D0205"])
            return [item if item["doc_id"] != "D0205" else {"doc_id": "D0205", "status": "failed", "reason": tasks.CHOICE_NEEDED + ":account"}
                    for item in submit(company, ids, *rest)]

        STATE["attrs"]["p.submit"] = refusing
        self.finish_handing()
        self.assertEqual(self.rows_of()["D0205"].state, "cancelled")   # 不拿用户说过不录的单来问
        STATE["attrs"]["p.submit"] = submit
        tasks.answer(self.task, "D0205", [])                                      # 改主意：重做照样能交
        self.assertEqual(self.rows_of()["D0205"].state, "queued")

    def test_a_stopped_document_retried_alone_keeps_the_answer_it_was_given(self):
        given = [{"kind": "payment", "value": "cash"}]
        api.hand_in("CO-1", self.task, self.ids, answers={"D0300": given})
        tasks.push_control(self.task, tasks.STOP, [])
        tasks.answer(self.task, "D0300", [])      # 【重试】不带答案
        self.assertEqual(self.submitted[-1][2], {"D0300": given})

    def test_a_document_an_interrupted_round_already_queued_is_taken_back_when_stopped(self):
        api.hand_in("CO-1", self.task, self.ids)
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        taken = []
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": taken.extend(ids) or {i: "withdrawn" for i in ids}

        def stopping(company, ids, *rest):
            tasks.push_control(self.task, "skip", ["D0205"])
            return [{"doc_id": i, "status": "already_queued"} for i in ids]   # 上一趟中断前就交上了

        STATE["attrs"]["p.submit"] = stopping
        tasks.hand_next(self.task)
        self.assertIn("D0205", taken)

    def test_a_skipped_document_the_computer_was_on_does_not_come_back_with_continue(self):
        api.hand_in("CO-1", self.task, self.ids[:3])
        row = self.rows_of()["D0001"]
        row.state, row.reason = "queued", tasks.WAITING_FOR_CC
        tasks.push_control(self.task, "skip", ["D0001"])
        row.state = "queued"                      # 正好在录：撤不回，等它停下
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "not_done", "reason": tasks.STOPPED_REASON} for i in ids]
        tasks.settle(self.task)
        self.assertEqual({i: r.state for i, r in self.rows_of().items()}, {"D0000": "not_done", "D0001": "cancelled", "D0002": "not_done"})
        self.submitted.clear()
        tasks.resume(self.task)
        self.assertEqual(self.submitted[0][0], ["D0000", "D0002"])

    def test_stopping_after_an_interrupted_round_takes_back_what_it_had_already_queued(self):
        api.hand_in("CO-1", self.task, self.ids)
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        asked, there = [], {"D0205": "withdrawn", "D0206": "writing", "D0207": "settled"}      # 后台交到一半进程没了：产品那边有，任务还记着没交
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": asked.extend(ids) or {i: there.get(i, "withdrawn") for i in ids}
        tasks.push_control(self.task, tasks.STOP, [])
        self.assertLessEqual({"D0205", "D0206"}, set(asked))
        # D-176：没轮到交的也全部去撤——其中可能有原来就停着、等电脑好了会按直写写出去的单，只改任务行的话停止以后照样写进账套
        self.assertEqual((set(self.ids) - set(asked), len(asked)), (set(), len(self.ids)))
        rows = self.rows_of()
        self.assertEqual((rows["D0205"].reason, rows["D0206"].state, rows["D0206"].reason), (tasks.STOPPED_REASON, "queued", ""))
        self.assertEqual((rows["D0207"].state, rows["D0207"].reason), ("queued", ""))   # 没了回执、电脑正在核：等它的结论

    def test_a_batch_that_ends_waiting_for_a_computer_when_the_user_stops_is_marked_too(self):
        """D-176 复审：后台正交着的一批，交单途中点了停止，这批随后停在「等电脑」、盖掉了刚标的已停止：也要再撤一遍，不然电脑好了照直写写出去。"""
        api.hand_in("CO-1", self.task, self.ids)
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        asked, state = [], {}
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": (asked.extend(ids) if state else None) or {i: "withdrawn" for i in ids}

        def stopping(company, ids, *rest):
            tasks.push_control(self.task, tasks.STOP, [])
            state["stopped"] = True
            return [{"doc_id": i, "status": tasks.WAITING_FOR_CC} for i in ids]

        STATE["attrs"]["p.submit"] = stopping
        tasks.hand_next(self.task)
        self.assertEqual(asked, self.ids[200:220])
        self.assertEqual({row.reason for row in self.rows_of().values() if row.state == "not_done"}, {tasks.STOPPED_REASON})

    def stopped_while_handing_back(self, act, status=None, breaks=False):
        """D-223：``act`` 交回去的途中（产品提交、放开了任务行）用户点停止，保存撞上、整笔重来。回停止之后又交给产品的单。
        ``status``：点停止那一刻库里任务的状态（交完才存，库里还是交之前的）；``breaks``：产品交到一半自己撞死锁抛出。"""
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        taken, state, after = [], {}, []
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": (taken.extend(ids) if state else None) or {i: "withdrawn" for i in ids}

        def stopping(company, ids, *rest):
            if state:
                after.extend(ids)
            else:
                state["on"], doc = True, frappe.get_doc(tasks.DOCTYPE, self.task)
                doc.status = status or doc.status
                doc.documents[:] = [row for row in doc.documents if row.doc_id in self.ids[:3]]   # 新交的行还没存下
                tasks.push_control(self.task, tasks.STOP, [])
                taken.clear()
                rows = self.mark()
                kept = {key: doc.get(key) for key in ("status", "stopping_at", "controls", "finished_at")}   # 停止存下的，回滚后读到的就是它
                state["back"] = lambda: (rows(), doc.update(kept))
                if breaks:
                    state.pop("back")()
                    raise frappe.QueryDeadlockError("1213")
            return [{"doc_id": i, "status": "sent"} for i in ids]

        STATE["attrs"]["p.submit"] = stopping
        save, space = tasks._save, {}
        exec(compile("def check_if_latest(error):\n    raise error\n", "/x/frappe/model/document.py", "exec"), space)  # 按文件与函数名认

        def collide(doc):
            if "back" in state:
                state.pop("back")()
                space["check_if_latest"](frappe.TimestampMismatchError("saved meanwhile"))
            return save(doc)

        with mock.patch.object(tasks, "_save", collide), mock.patch("pearnly_core.transaction.conflicts.time.sleep", lambda seconds: None):
            self.said = act()
        return after, taken

    def choosing(self, *doc_ids):
        api.hand_in("CO-1", self.task, self.ids[:3])
        for doc_id in doc_ids:
            self.rows_of()[doc_id].state, self.rows_of()[doc_id].reason = "not_done", "choice_needed:item"

    def test_a_stop_is_kept_when_the_stored_task_still_waits_for_the_person(self):
        # 独立审查：库里任务还是「需要处理」，停止被直接作罢，照样全交
        self.choosing(*self.ids[:3])
        after, taken = self.stopped_while_handing_back(lambda: api.hand_in("CO-1", self.task, self.ids[:3]), status="attention")
        self.assertEqual((after, sorted(taken), self.said["results"], self.said["status"]), ([], self.ids[:3], [], api.NOTHING_HANDED_IN))
        self.assertEqual({item["reason"] for item in self.said["skipped"]}, {"stopped"})
        self.assertEqual(frappe.get_doc(tasks.DOCTYPE, self.task).status, "attention")

    def test_what_was_handed_in_before_the_product_broke_off_is_taken_back(self):
        # 独立审查：产品逐张提交，第二张撞死锁整个抛出，第一张已交上却没人记得
        self.choosing("D0000", "D0001")
        given = [{"kind": "x", "subject": "s", "value": "1"}]
        after, taken = self.stopped_while_handing_back(lambda: api.task_answer_many(self.task, {"D0000": given, "D0001": given}), breaks=True)
        self.assertEqual((after, set(taken) >= {"D0000", "D0001"}), ([], True))
        self.assertEqual({self.rows_of()[i].reason for i in self.ids[:2]}, {tasks.STOPPED_REASON})

    def test_continue_takes_back_the_ones_waiting_for_the_computer_too(self):
        self.choosing()
        first, second, third = (self.rows_of()[i] for i in self.ids[:3])
        first.state, first.reason, first.done_at = "not_done", tasks.STOPPED_REASON, "2026-01-01 00:00:00"
        second.state, second.reason, second.queued_at = "queued", tasks.WAITING_FOR_CC, "2026-01-02 00:00:00"
        third.state = "saved"
        after, taken = self.stopped_while_handing_back(lambda: api.task_resume(self.task))
        self.assertIn("D0001", taken)
        self.assertNotIn("D0001", after)

    def test_a_document_added_and_stopped_keeps_what_the_card_shows(self):
        self.choosing()
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "queued", "ref": "R-" + i} for i in ids]
        after, _taken = self.stopped_while_handing_back(lambda: api.hand_in("CO-1", self.task, ["D0005"]))
        row = self.rows_of()["D0005"]
        self.assertEqual((after, row.reason, row.ref, bool(row.doc_group)), ([], tasks.STOPPED_REASON, "R-D0005", True))

    def test_a_stop_during_the_first_hand_in_takes_everything_back(self):
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        taken, submit = [], STATE["attrs"]["p.submit"]
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": taken.extend(ids) or {i: "withdrawn" for i in ids}
        STATE["attrs"]["p.submit"] = lambda *args: (tasks.push_control(self.task, tasks.STOP, []), submit(*args))[1]
        out = api.hand_in("CO-1", self.task, self.ids)
        self.assertEqual((out["results"], out["status"], set(taken)), ([], api.NOTHING_HANDED_IN, set(self.ids)))
        self.assertEqual({row.reason for row in self.rows_of().values()}, {tasks.STOPPED_REASON})
        STATE["attrs"]["p.submit"] = submit
        self.assertTrue(api.hand_in("CO-1", self.task, self.ids[:2])["results"])   # 之后再写照交

    def _in_turn(self, before=lambda doc_id: None):
        """产品真用的那一圈（`in_turn.hand`）：``before(单)`` 在交每一张之前跑；回 (真交出去的单, 撤回的单)。"""
        from pearnly_core.express_operator import in_turn

        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        handed, taken = [], []

        def one(index, doc_id):
            before(doc_id)
            handed.append(doc_id)
            return {"doc_id": doc_id, "status": "sent"}
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": taken.extend(ids) or {i: "withdrawn" for i in ids}
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, computer, answers=None: in_turn.hand(company, ids, batch, one, "t")
        return handed, taken

    def test_a_stop_in_the_middle_of_a_hand_in_leaves_the_rest_unhanded(self):
        # 原来要等这一批（最多 200 张）全交完才一起撤，这段时间电脑领走的照写
        stop_at = self.ids[2]
        handed, taken = self._in_turn(lambda doc_id: tasks.push_control(self.task, tasks.STOP, []) if doc_id == stop_at else None)
        out = api.hand_in("CO-1", self.task, self.ids)
        self.assertEqual(handed, self.ids[:3])                       # 点停止时正在交的那张交完，后面的不再交
        self.assertEqual((out["results"], out["status"]), ([], api.NOTHING_HANDED_IN))
        self.assertTrue(set(handed) <= set(taken))
        self.assertEqual({row.reason for row in self.rows_of().values()}, {tasks.STOPPED_REASON})
        handed, _taken = self._in_turn()
        self.addCleanup(STATE.update, now=STATE["now"])
        STATE["now"] += datetime.timedelta(seconds=5)
        self.assertTrue(api.hand_in("CO-1", self.task, self.ids[:2])["results"])   # 之后再写照交
        self.assertEqual(handed, self.ids[:2])

    def test_every_document_waits_its_turn_and_reads_again_after_it(self):
        """两个任务同一瞬间各交同一张票：同一家公司一张一张来，拿到以后先结束读快照再查、落定以后才放开（D-209 的「已知」）。锁用不了照旧交。"""
        from pearnly_core.express_operator import in_turn

        seen = []

        class Turn:
            def __init__(self, key, **how):
                seen.append(("lock", key.rpartition(":")[2]))

            def acquire(self, blocking=True):
                seen.append(("acquire",))
                return True

            def release(self):
                seen.append(("release",))
        cache = types.SimpleNamespace(lock=Turn, get=lambda key: None)
        commit = frappe.db.commit
        with mock.patch.object(frappe, "cache", cache, create=True), \
                mock.patch.object(frappe.db, "commit", lambda: (seen.append(("commit",)), commit())[1]):
            in_turn.hand("CO-1", ["A", "B"], {}, lambda index, doc_id: seen.append(("hand", index, doc_id)) or {"doc_id": doc_id, "status": "sent"}, "t")
        one = lambda index, doc_id: [("commit",), ("lock", "CO-1"), ("acquire",), ("commit",), ("hand", index, doc_id), ("commit",), ("release",)]  # noqa: E731
        self.assertEqual(seen, one(1, "A") + one(2, "B"))

        def broken(*_args, **_how):
            raise ConnectionError("no redis")
        with mock.patch.object(frappe, "cache", types.SimpleNamespace(lock=broken), create=True), mock.patch.object(frappe, "log_error", lambda **k: None, create=True):
            self.assertEqual(in_turn.hand("CO-1", ["A"], {"offset": 4}, lambda index, doc_id: {"doc_id": doc_id, "status": index}, "t"), [{"doc_id": "A", "status": 5}])

    def queue(self, taken=lambda key: False):
        """按公司排队的那把锁与「有人在等」的记号，时间自己走（``self.clock``）；``taken(锁名)`` 真 = 别处正拿着。"""
        from pearnly_core.express_operator import in_turn

        self.clock, self.slept, self.notes, case = 0.0, [], {}, self

        class Turn:
            def __init__(self, key, timeout):
                self.key = key

            def acquire(self, blocking=True):
                return blocking is False and not taken(self.key)

            def locked(self):
                return False

            def release(self):
                pass

        def sleep(seconds):
            case.slept.append(seconds)
            case.clock += seconds
        for patcher in (mock.patch.object(frappe.cache, "lock", Turn),
                        mock.patch.object(frappe.cache, "get", lambda key: self.notes.get(key, ("", 0))[0].encode() if self.notes.get(key, ("", 0))[1] > self.clock else None, create=True),
                        mock.patch.object(frappe.cache, "set", lambda key, value, px: self.notes.__setitem__(key, (value, self.clock + px / 1000)), create=True),
                        mock.patch.object(in_turn, "time", types.SimpleNamespace(monotonic=lambda: self.clock, sleep=sleep)),
                        mock.patch.object(frappe.local, "pearnly_operator_turn", "me", create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        return in_turn

    def test_the_one_handing_in_steps_aside_for_someone_waiting_but_not_for_nobody(self):
        """D-245：交完一张马上又拿锁的，等的那边抢不到。有人在等就停得比它试两次还久；没人等、等的是自己刚才留下的，不停。"""
        in_turn, self.said = self.queue(), []
        one = lambda index, doc_id: {"doc_id": doc_id, "status": "sent"}  # noqa: E731
        for note, stops in ((None, []), ("me", []), ("other", [in_turn.GIVE_WAY_SECONDS] * 2)):
            with self.subTest(note=note):
                self.slept.clear()
                self.notes.clear()
                if note:
                    self.notes[in_turn._key("CO-1") + ":waiting"] = (note, self.clock + 99)
                in_turn.hand("CO-1", ["A", "B", "C"], {}, one, "t")
                self.assertEqual(self.slept, stops)
        self.assertGreater(in_turn.GIVE_WAY_SECONDS, 2 * in_turn.POLL_SECONDS)
        self.assertGreater(in_turn.WAITING_MS / 1000, in_turn.GIVE_WAY_SECONDS)

    def test_someone_whose_turn_does_not_come_is_not_handed_in_without_it_and_keeps_the_answer(self):
        """D-245：原来等满 15 秒不拿锁照交，同一张票又能同时交两张。现在排着等后台接着交，答案与「再写一次」都留着。"""
        api.hand_in("CO-1", self.task, self.ids[:3])
        busy = [True]
        in_turn = self.queue(lambda key: busy[0] and "operator_ticket" in key)
        handed, _taken = self._in_turn()
        given = {}
        real = STATE["attrs"]["p.submit"]
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, computer, answers=None: (given.update(answers or {}), real(company, ids, batch, computer, answers))[1]
        answer = [{"kind": "payment", "value": "cash"}]
        for row in self.rows_of().values():
            row.state, row.reason = "not_done", "choice_needed:payment"
        api.task_answer(self.task, "D0000", answer)
        self.assertEqual(handed, [])
        self.assertTrue(self.notes)                                            # 等着的时候留了记号，别人才让得出来
        self.assertEqual([(row.state, row.reason) for row in self.rows_of().values()], [("queued", tasks.HANDING_IN)] + [("not_done", "choice_needed:payment")] * 2)
        self.assertIn(tasks.HAND_JOB, [job for job, _kw in self.queued])
        given.clear()
        tasks.hand_next(self.task)                                              # 还没轮到：不空转，等下一分钟
        self.assertEqual((handed, len([s for s in self.slept if s == in_turn.POLL_SECONDS]) < 700), ([], True))
        busy[0] = False
        given.clear()
        tasks.hand_next(self.task)
        self.assertEqual((handed, given.get("D0000")), (["D0000"], answer))
        self.assertEqual((self.rows_of()["D0000"].state, self.rows_of()["D0000"].reason), ("queued", ""))
        self.assertFalse(tasks._held(self.task))                                # 交出去了才清

    def test_the_first_hand_in_whose_turn_does_not_come_keeps_everything_for_later(self):
        busy = [True]
        self.queue(lambda key: busy[0] and "operator_ticket" in key)
        handed, _taken = self._in_turn()
        answer = [{"kind": "payment", "value": "cash"}]
        out = api.hand_in("CO-1", self.task, self.ids[:3], again=["D0002"], answers={"D0001": answer})
        self.assertEqual((handed, [row["status"] for row in out["results"]]), ([], [tasks.HANDING_IN] * 3))
        held = tasks._held(self.task)
        self.assertEqual((held["D0001"]["answers"], held["D0002"]["again"]), (answer, True))
        self.assertIn(tasks.HAND_JOB, [job for job, _kw in self.queued])
        busy[0] = False
        tasks.hand_next(self.task)
        self.assertEqual(sorted(handed), self.ids[:3])

    def test_a_batch_of_no_task_says_to_try_again(self):
        in_turn = self.queue(lambda key: True)
        out = in_turn.hand("CO-1", ["A", "B"], {}, mock.Mock(side_effect=AssertionError("handed in")), "t")
        self.assertEqual([(row["status"], row["reason"]) for row in out], [("failed", "Please try again later")] * 2)

    def test_the_background_stays_off_a_task_a_person_is_answering(self):
        """D-245：后台还在接着交、每批存一次任务，人答一张会反复撞上。"""
        api.hand_in("CO-1", self.task, self.ids)
        self.submitted.clear()
        with mock.patch.object(tasks, "_written_by_person", lambda name: len(self.submitted) >= 2):
            tasks.hand_next(self.task)
        self.assertEqual((len(self.submitted), len(self.waiting())), (2, 210))   # 手上这批交完就让开
        self.finish_handing()
        self.assertEqual(self.waiting(), [])

    def stops_at(self, nth, act):
        """交第 ``nth`` 张的途中点停止，之后时间接着走；回真交出去的单。停止只经「看停止」那一处看到（不真的存任务），看的是起点对不对。"""
        at = []

        def before(_doc_id):
            STATE["now"] += datetime.timedelta(seconds=1)
            if len(handed) == nth - 1:
                at.append(STATE["now"])
            STATE["now"] += datetime.timedelta(seconds=1)
        handed, _taken = self._in_turn(before)
        with mock.patch.object(tasks, "stopped_after", lambda name, since: bool(at) and at[0] >= since):
            act()
        self.assertTrue(at)
        return handed

    def test_a_stop_during_the_first_part_of_one_action_is_seen_by_the_parts_after_it(self):
        """D-245：答完一张、接着带交其余：交那一张的途中点的停止，第二次交单原来重新取起点、判成没停过，其余照交。"""
        given = [{"kind": "payment", "value": "cash"}]
        asked, waits = ("not_done", "choice_needed:payment"), ("queued", tasks.WAITING_FOR_CC)
        for way, (row_is, nth, act) in {
                "answer": (asked, 1, lambda: api.task_answer(self.task, "D0000", given)),
                "answer_many": (asked, 1, lambda: api.task_answer_many(self.task, {"D0000": given})),
                # 收尾先交 20 张探路，再匀着交一次；锁住任务以后才定起点
                "settle": (waits, 3, lambda: tasks.settle(self.task))}.items():
            with self.subTest(way=way):
                self.doCleanups()
                self.setUp()
                self.addCleanup(STATE.update, now=STATE["now"])
                api.hand_in("CO-1", self.task, self.ids[:60])
                for row in self.rows_of().values():
                    row.state, row.reason = row_is
                self.assertEqual(len(self.stops_at(nth, act)), nth)

    def watched(self, act):
        """这次操作定下的起点（``[(任务, 时刻)]``）；每看一次时钟走 1 秒。"""
        from pearnly_core.express_operator import in_turn

        seen, real = [], in_turn.watch
        with mock.patch.object(in_turn, "watch", lambda task, since: (seen.append((task, since)), real(task, since))[1]):
            act()
        return seen

    def test_every_way_of_handing_in_settles_from_when_a_stop_counts(self):
        """D-245：收尾在锁住任务以后、后台在每批读任务之前、第一次写入用点「写入」的那一刻；别的任务留下的起点不算。"""
        from pearnly_core.express_operator import in_turn

        self.addCleanup(STATE.update, now=STATE["now"])
        since = STATE["now"] - datetime.timedelta(seconds=9)
        self.assertEqual(self.watched(lambda: api.hand_in("CO-1", self.task, self.ids, since=since)), [(self.task, since)])
        STATE["now"] += datetime.timedelta(seconds=5)
        self.assertEqual(self.watched(lambda: tasks.settle(self.task)), [(self.task, STATE["now"])])
        self.assertEqual(set(self.watched(lambda: tasks.hand_next(self.task))), {(self.task, STATE["now"])})
        asked = []
        with mock.patch.object(tasks, "stopped_after", lambda name, at: asked.append((name, at))):
            in_turn.watch("other", since)
            in_turn._stop_watch({"task": self.task})()
            in_turn.watch(self.task, since)
            in_turn._stop_watch({"task": self.task})()
        self.assertEqual(asked, [(self.task, STATE["now"]), (self.task, since)])

    def test_a_document_stopped_for_an_older_cc_is_handed_in_again_by_the_same_button(self):
        """D-252 重试闭环（两产品同一处）：CC 版本旧停下的那张，更新后点【重试】就再交，答过的照用，不用重新传票。"""
        api.hand_in("CO-1", self.task, self.ids[:2], again=["D0000"])
        self.rows_of()["D0000"].state, self.rows_of()["D0000"].reason = "not_done", "payload_version_outdated"
        self.submitted.clear()
        api.task_answer(self.task, "D0000", [])
        self.assertEqual([(ids, batch["id"], batch.get("again")) for ids, batch, _answers in self.submitted], [(["D0000"], self.task, ["D0000"])])
        self.assertEqual((self.rows_of()["D0000"].state, self.rows_of()["D0000"].reason), ("queued", ""))

    def test_the_others_wait_when_the_one_answered_did_not_get_its_turn(self):
        """D-245 审查：答案还没被产品记下，别的先交会就同一题再停一次；也不让人再多等 15 秒。"""
        given = [{"kind": "payment", "value": "cash"}]
        for way, act in {"answer": lambda: api.task_answer(self.task, "D0000", given), "many": lambda: api.task_answer_many(self.task, {"D0000": given})}.items():
            with self.subTest(way=way):
                self.doCleanups()
                self.setUp()
                api.hand_in("CO-1", self.task, self.ids[:3])
                for row in self.rows_of().values():
                    row.state, row.reason = "not_done", "choice_needed:payment"
                in_turn = self.queue(lambda key: "operator_ticket" in key)
                handed, _taken = self._in_turn()
                act()
                self.assertEqual((handed, [(row.state, row.reason) for row in self.rows_of().values()]),
                                 ([], [("queued", tasks.HANDING_IN)] + [("not_done", "choice_needed:payment")] * 2))
                self.assertLess(self.clock, in_turn.WAIT_SECONDS + 1)

    def test_writing_again_says_which_ones_are_not_handed_in_yet(self):
        """D-245 审查：交过一次的任务再点「写入」没轮到：回「排着等交」，结果卡才知道还没交，不拿上一次停下的原因说失败。"""
        api.hand_in("CO-1", self.task, self.ids[:2])
        for row in self.rows_of().values():
            row.state, row.reason = "not_done", "choice_needed:payment"
        self.queue(lambda key: "operator_ticket" in key)
        self._in_turn()
        out = api.hand_in("CO-1", self.task, self.ids[:2])
        self.assertEqual([row["status"] for row in out["results"]], [tasks.HANDING_IN] * 2)

    def test_a_stop_while_the_documents_are_still_checked_hands_in_nothing(self):
        # 独立审查：点了「写入」、还在逐张核对时停止，比 hand_in 早，原来当成以前的停止
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": {i: "withdrawn" for i in ids}
        for started in (False, True):
            with self.subTest(started=started):
                since = STATE["now"]
                self.addCleanup(STATE.update, now=since)
                if started:
                    self.setUp()
                    STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
                    self.choosing(*self.ids[:3])
                    frappe.get_doc(tasks.DOCTYPE, self.task).status = "attention"
                tasks.push_control(self.task, tasks.STOP, [])
                handed = len(self.submitted)
                STATE["now"] = since + datetime.timedelta(seconds=5)
                out = api.hand_in("CO-1", self.task, self.ids[:3], since=since)
                self.assertEqual((out["results"], out["status"], len(self.submitted)), ([], api.NOTHING_HANDED_IN, handed))

    def test_skipping_one_waiting_for_the_computer_during_continue_takes_it_back(self):
        self.choosing()
        first, second, third = (self.rows_of()[i] for i in self.ids[:3])
        first.state, first.reason, first.done_at = "not_done", tasks.STOPPED_REASON, "2026-01-01 00:00:00"
        second.state, second.reason, second.queued_at = "queued", tasks.WAITING_FOR_CC, "2026-01-02 00:00:00"
        third.state = "saved"
        control = tasks.push_control
        with mock.patch.object(tasks, "push_control", lambda name, _action, _ids: control(name, "skip", ["D0001"])):
            _after, taken = self.stopped_while_handing_back(lambda: api.task_resume(self.task))
        self.assertIn("D0001", taken)
        self.assertEqual(self.rows_of()["D0001"].state, "cancelled")

    def test_continue_takes_back_the_ones_stopped_for_another_account_set(self):
        # 独立审查：交的途中换了账套、别处把等着的停下来问写进哪本，这边随后交进了原来那本：撤回来
        from pearnly_core.express_operator import book_change
        self.choosing()
        first, second, third = (self.rows_of()[i] for i in self.ids[:3])
        first.state, first.reason, first.done_at = "not_done", tasks.STOPPED_REASON, "2026-01-01 00:00:00"
        second.state, second.reason, second.queued_at = "queued", tasks.WAITING_FOR_CC, "2026-01-02 00:00:00"
        third.state = "saved"

        def elsewhere(_name, _action, _ids):
            second.state, second.reason = "not_done", book_change.REASON
        with mock.patch.object(tasks, "push_control", elsewhere):
            _after, taken = self.stopped_while_handing_back(lambda: api.task_resume(self.task))
        self.assertIn("D0001", taken)

    def test_continue_that_collides_without_a_stop_takes_nothing_back(self):
        # 独立审查：没人点停止，「继续」撞冲突重来，把自己刚交上的当成要停的撤掉
        self.choosing()
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        taken, state, save, space = [], {}, tasks._save, {}
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": taken.extend(ids) or {i: "writing" for i in ids}
        exec(compile("def check_if_latest(error):\n    raise error\n", "/x/frappe/model/document.py", "exec"), space)
        for doc_id in self.ids[:3]:
            row = self.rows_of()[doc_id]
            row.state, row.reason, row.done_at = "not_done", tasks.STOPPED_REASON, "2026-01-01 00:00:00"
        frappe.get_doc(tasks.DOCTYPE, self.task).status = "attention"
        rows = self.mark()

        def collide(doc):
            if not state:
                state["on"] = True
                rows()
                doc.status = "attention"
                space["check_if_latest"](frappe.TimestampMismatchError("saved meanwhile"))
            return save(doc)

        with mock.patch.object(tasks, "_save", collide), mock.patch("pearnly_core.transaction.conflicts.time.sleep", lambda seconds: None):
            api.task_resume(self.task)
        self.assertEqual((taken, {self.rows_of()[i].state for i in self.ids[:3]}), ([], {"queued"}))

    def test_after_a_stop_each_document_is_told_as_it_is(self):
        seen = {"documents": [{"doc_id": "A", "state": "queued"}, {"doc_id": "B", "state": "saved", "docnum": "RR1"}, {"doc_id": "C", "state": "not_done", "reason": tasks.RESULT_UNKNOWN},
                              {"doc_id": "D", "state": "not_done", "reason": tasks.STOPPED_REASON}, {"doc_id": "E", "state": "not_done", "reason": "choice_needed:item"}]}
        going, rest = tasks.told(seen, ["A", "B", "C", "D", "E", "F"])
        self.assertEqual([item["doc_id"] for item in going], ["A"])
        self.assertEqual([item["reason"] for item in rest], ["already_entered", "last_write_result_unknown", "stopped", "choice_needed:item", "stopped"])

    def test_a_stop_while_preparing_does_not_hold_back_a_later_start(self):
        tasks.push_control(self.task, tasks.STOP, [])
        frappe.get_doc(tasks.DOCTYPE, self.task).stopping_at = "2026-01-01 00:00:00"
        self.assertTrue(api.hand_in("CO-1", self.task, self.ids[:2])["results"])
        self.assertFalse(frappe.get_doc(tasks.DOCTYPE, self.task).stopping_at)

    def test_a_stop_while_documents_are_handed_back_is_kept(self):
        given = [{"kind": "x", "subject": "s", "value": "1"}]
        for act in (lambda: api.task_answer(self.task, "D0001", given), lambda: api.task_answer_many(self.task, {"D0001": given}),
                    lambda: api.hand_in("CO-1", self.task, ["D0001"]), lambda: api.task_resume(self.task)):
            with self.subTest(act=act):
                self.setUp()
                api.hand_in("CO-1", self.task, self.ids[:3])
                row = self.rows_of()["D0001"]
                row.state, row.reason = "not_done", tasks.STOPPED_REASON if "task_resume" in act.__code__.co_names else "choice_needed:item"
                row.done_at = "2026-01-01 00:00:00"
                for other in self.ids[1:3]:
                    self.rows_of()[other].queued_at = "2026-01-02 00:00:00"
                after, taken = self.stopped_while_handing_back(act)
                rows = self.rows_of()
                self.assertEqual(after, [])                      # 停止以后一张都不再交
                self.assertIn("D0001", taken)                    # 第一遍已交出去的撤回来
                self.assertEqual({rows[i].reason for i in self.ids[:3]}, {tasks.STOPPED_REASON})

    def test_a_stop_from_before_does_not_hold_back_a_later_answer(self):
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": {i: "withdrawn" for i in ids}
        api.hand_in("CO-1", self.task, self.ids[:3])
        tasks.push_control(self.task, tasks.STOP, [])
        api.task_resume(self.task)                                    # 停过以后再点「继续」照样交
        self.assertEqual({self.rows_of()[i].state for i in self.ids[:3]}, {"queued"})

    def test_waiting_ones_tried_again_while_the_user_stops_are_marked_too(self):
        """D-176 复审：每分钟收尾先把等电脑的再交一次，这一刻点了停止、收尾那一遍保存撞上重来：这几张同样再撤一遍。"""
        self.off()
        api.hand_in("CO-1", self.task, self.ids[:3])
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        asked, state = [], {}
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": (asked.extend(ids) if "stopped" in state else None) or {i: "withdrawn" for i in ids}

        def stopping(company, ids, *rest):
            if not state:
                tasks.push_control(self.task, tasks.STOP, [])
                state["stopped"], state["back"] = True, self.mark()
            return [{"doc_id": i, "status": tasks.WAITING_FOR_CC} for i in ids]

        STATE["attrs"]["p.submit"] = stopping
        save = tasks._save

        def collide(doc):
            if "back" in state:
                state.pop("back")()
                raise frappe.TimestampMismatchError("saved meanwhile")
            return save(doc)

        with mock.patch.object(tasks, "_save", collide):
            tasks.settle(self.task)
        self.assertEqual((asked, {row.reason for row in self.rows_of().values()}), (self.ids[:3], {tasks.STOPPED_REASON}))

    def test_stopping_leaves_alone_what_another_open_task_already_handed_in(self):
        """D-176 独立审查：A 任务里没轮到的单，后来在 B 任务里先交了：停 A 不替 B 撤；B 已经收掉的不算。"""
        api.hand_in("CO-1", self.task, self.ids)
        self.rows_of()["D0002"].reason = tasks.WAITING_FOR_CC            # A 里在等电脑、B 里已经交出去的，同样不替 B 撤
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        asked = []
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": asked.extend(ids) or {i: "withdrawn" for i in ids}
        real = frappe.get_all

        def get_all(doctype, filters=None, **kw):
            if doctype == tasks.DOCUMENT and "doc_id" in (filters or {}):
                self.assertEqual(filters["parent"], ["in", ["B", "OLD"]])
                return [types.SimpleNamespace(parent=parent, doc_id=doc_id) for parent, doc_id in (("B", "D0400"), ("B", "D0002"), ("OLD", "D0401"), ("B", "D0003")) if doc_id in filters["doc_id"][1]]
            if doctype == tasks.DOCTYPE and "creation" in (filters or {}):
                return [types.SimpleNamespace(name="B"), types.SimpleNamespace(name="OLD")]   # 比 A 新的两个任务
            return ["B"] if doctype == tasks.DOCTYPE and "name" in (filters or {}) else real(doctype, filters=filters, **kw)

        with mock.patch.object(frappe, "get_all", get_all):
            tasks.push_control(self.task, tasks.STOP, [])
        self.assertEqual(set(self.ids) - set(asked), {"D0400", "D0002"})   # D0003 是 A 自己交出去的：照撤
        self.assertEqual((self.rows_of()["D0002"].state, self.rows_of()["D0400"].state), ("not_done", "not_done"))
        self.assertEqual({row.reason for row in self.rows_of().values() if row.state == "not_done"}, {tasks.STOPPED_REASON})

    def test_what_an_interrupted_round_really_wrote_is_told_and_an_older_entry_is_not(self):
        api.hand_in("CO-1", self.task, self.ids, again=["D0206"])
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": {i: "settled" for i in ids}
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "saved", "docnum": "RR1"} for i in ids]
        out = tasks.push_control(self.task, "skip", ["D0205", "D0206"])
        self.assertEqual(([item["doc_id"] for item in out["queued"]], out["already_entered"]), (["D0206"], [{"doc_id": "D0205", "docnum": "RR1"}]))
        rows = self.rows_of()
        self.assertEqual((rows["D0205"].state, rows["D0205"].docnum), ("saved", "RR1"))
        self.assertEqual(rows["D0206"].state, "cancelled")                 # 说了再写一次的：那是上一次写的
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "queued"} for i in ids]
        tasks.push_control(self.task, "skip", ["D0208"])                   # 没了回执、电脑正在核：等它的结论，不说成跳过
        self.assertEqual((self.rows_of()["D0208"].state, self.rows_of()["D0208"].reason), ("queued", ""))

    def test_several_skipped_documents_are_redone_in_one_batch_and_an_expired_task_says_so(self):
        self.off()
        api.hand_in("CO-1", self.task, self.ids[:5])
        tasks.push_control(self.task, "skip", self.ids[:3])
        self.submitted.clear()
        with mock.patch.object(tasks, "expired", lambda doc: True):
            self.assertEqual(tasks.push_control(self.task, "retry", self.ids[:3])["queued"], [])
        self.assertEqual(self.submitted, [])
        tasks.push_control(self.task, "retry", self.ids[:3])
        self.assertEqual([(ids, batch["total"]) for ids, batch, _answers in self.submitted], [(self.ids[:3], 3)])

    def test_a_document_skipped_here_goes_in_at_once_when_the_user_changes_their_mind(self):
        self.off()
        api.hand_in("CO-1", self.task, self.ids[:1])
        tasks.push_control(self.task, "skip", ["D0000"])
        self.assertEqual(self.rows_of()["D0000"].state, "cancelled")
        self.off(only=set())
        tasks.push_control(self.task, "retry", ["D0000"])                  # 电脑从没见过这一批，不会来取指令
        self.assertEqual((self.rows_of()["D0000"].state, self.rows_of()["D0000"].reason, tasks.take_controls(self.task)), ("queued", "", []))

    def test_every_waiting_document_gets_its_turn_within_minutes(self):
        self.off()
        api.hand_in("CO-1", self.task, self.ids[:300])
        self.finish_handing()
        self.submitted.clear()
        start = tasks.now_datetime()
        for minute in range(14):
            with mock.patch.object(tasks, "now_datetime", lambda minute=minute: start + datetime.timedelta(minutes=minute)):
                tasks.settle(self.task)
        self.assertEqual({i for ids, _batch, _answers in self.submitted for i in ids}, set(self.ids[:300]))

    def test_an_interrupted_round_is_picked_up_by_the_minute_sweep(self):
        api.hand_in("CO-1", self.task, self.ids)
        self.queued.clear()                             # 后台那一趟没跑成（部署重启、超时）
        with mock.patch.object(tasks, "waiting_documents", lambda: [{"task": self.task, "doc_id": i, "reason": tasks.HANDING_IN} for i in self.waiting()]):
            tasks.sweep()
        self.assertEqual([(job, kw["name"]) for job, kw in self.queued], [(tasks.HAND_JOB, self.task)])
        self.assertIn("pearnly_core.express_operator.tasks.sweep", (ROOT / "apps/pearnly_core/pearnly_core/hooks.py").read_text(encoding="utf-8"))

    def test_more_than_200_documents_stopped_by_one_question_can_be_answered_together(self):
        api.hand_in("CO-1", self.task, self.ids)
        STATE["attrs"]["p.submit"] = lambda company, ids, *rest: [{"doc_id": i, "status": "failed", "reason": tasks.CHOICE_NEEDED + ":account"} for i in ids]
        self.finish_handing()
        for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents:
            row.state, row.reason = "not_done", tasks.CHOICE_NEEDED + ":account"
        asked = []
        STATE["attrs"]["p.precheck"] = lambda company, ids: asked.append(len(ids)) or {"documents": [{"doc_id": i, "state": "ready"} for i in ids]}
        self.assertEqual(len(api.precheck("CO-1", self.ids)["documents"]), 450)
        self.assertEqual(asked, [200, 200, 50])
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, computer, answers: self.submitted.append((list(ids), batch, dict(answers))) or [
            {"doc_id": i, "status": "sent"} for i in ids]
        self.submitted.clear()
        api.task_answer_many(self.task, {i: [{"kind": "account", "value": "Y"}] for i in self.ids})
        self.finish_handing()
        self.assertEqual(sorted(i for ids, _batch, _answers in self.submitted for i in ids), self.ids)
        self.assertEqual(sum(1 for ids, _batch, answers in self.submitted for i in ids if answers.get(i)), 450)

    def test_a_void_picked_on_a_document_handed_in_later_goes_with_it_and_not_among_the_answers(self):
        # 一次答完的超过一批：留给后台交的那几张也要带着要作废的单号，否则那台电脑另录一张、空单头留在 Express 里（12-27）
        api.hand_in("CO-1", self.task, self.ids)
        self.finish_handing()
        for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents:
            row.state, row.reason = "not_done", "[OPERATOR_PARTIAL_SAVED] RR" + row.doc_id
        STATE["hooks"]["pearnly_express_operator"]["left_empty"] = "p.left"
        STATE["attrs"]["p.left"] = lambda company, ids: {i: {"docnum": "RR" + i, "computer": "PC-1", "batch": self.task} for i in ids}
        self.submitted.clear()
        account = {"kind": "account", "subject": "x", "value": "Y"}
        api.task_answer_many(self.task, {i: [{"kind": "operator_void", "subject": "RR" + i, "value": "void"}, account] for i in self.ids})
        self.assertEqual(len(self.waiting()), 250)
        self.finish_handing()
        void = {doc_id: found for _ids, batch, _answers in self.submitted for doc_id, found in (batch.get("void") or {}).items()}
        self.assertEqual(void, {i: {"docnum": "RR" + i, "computer": "PC-1"} for i in self.ids})
        self.assertTrue(all(set(batch["void"]) == set(ids) for ids, batch, _answers in self.submitted))
        self.assertEqual({doc_id: rows for _ids, _batch, answers in self.submitted for doc_id, rows in answers.items()}, {i: [account] for i in self.ids})

    def test_a_document_deleted_while_it_waits_does_not_hold_up_the_ones_behind_it(self):
        api.hand_in("CO-1", self.task, self.ids)
        self.refusing(ValidationError_("gone"))
        with mock.patch.object(frappe, "log_error", lambda *a, **k: None, create=True):
            while self.queued:
                _job, kw = self.queued.pop()
                self.queued.clear()
                tasks.hand_next(kw["name"])
        rows = {row.doc_id: (row.state, row.reason) for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents}
        self.assertEqual(rows.pop("D0205"), ("not_done", "read_failed"))
        self.assertEqual((set(rows.values()), len(rows)), ({("queued", "")}, 449))
        handed = [i for ids, _batch, _answers in self.submitted for i in ids]
        self.assertEqual(len(handed), len(set(handed)))

    def test_a_conflict_is_not_blamed_on_the_document_and_the_next_round_tries_again(self):
        api.hand_in("CO-1", self.task, self.ids)
        self.refusing(frappe.TimestampMismatchError("busy"))
        with self.assertRaises(frappe.TimestampMismatchError):
            tasks.hand_next(self.task)
        self.assertEqual(len(self.waiting()), 250)
        # 冲突过去了：前面 5 张上一趟已交上，不算没交成
        STATE["attrs"]["p.submit"] = lambda company, ids, *rest: [
            {"doc_id": i, "status": "already_queued" if i < "D0205" else "sent"} for i in ids]
        while self.waiting():
            tasks.hand_next(self.task)
        self.assertEqual({row.state for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents}, {"queued"})

    def test_a_ticket_entered_elsewhere_while_it_waited_is_asked_about_not_silently_skipped(self):
        # D-209 独立审查：排着的这段时间里别处写成了同一张票。用户 11-10「一律问、不默认替用户定」：停下问同一题，不悄悄跳过
        api.hand_in("CO-1", self.task, self.ids)
        self.stopped_there = []
        sessions_now = lambda: (getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id")  # noqa: E731
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": self.stopped_there.extend(ids) or {i: "withdrawn" for i in ids}
        STATE["attrs"]["p.submit"] = lambda company, ids, *rest: [
            {"doc_id": i, "status": "written", "reason": "RR0000007"} if i == "D0205" else {"doc_id": i, "status": "sent"} for i in ids]
        while self.waiting():
            tasks.hand_next(self.task)
        rows = {row.doc_id: (row.state, row.reason) for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents}
        self.assertEqual(rows.pop("D0205"), ("not_done", "choice_needed:operator_again"))
        self.assertEqual(set(rows.values()), {("queued", "")})
        STATE["hooks"]["pearnly_express_operator"]["written"] = "p.written"
        twin = [{"doc_id": "D0205", "ref": "IV5", "docnum": "RR0000007"}]
        spoken = []
        STATE["attrs"]["p.written"] = lambda company, ids: spoken.append(sessions_now()) or twin
        self.assertEqual(self.stopped_there, ["D0205"])   # 问着的时候产品那边也标停：不会电脑一好就照直写写出去
        [row] = api.precheck("CO-1", ["D0205"], stopped=self.task)["documents"]
        [need] = row["needed"]
        self.assertEqual((need["kind"], need["label"], [o["code"] for o in need["options"]]),
                         ("operator_again", "IV5 · RR0000007", ["skip", "again"]))
        batches = []
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, *rest: batches.append(batch) or [
            {"doc_id": i, "status": "sent" if i in batch.get("again", ()) else "written", "reason": "RR0000007"} for i in ids]
        state = lambda: next((r.state, r.reason) for r in frappe.get_doc(tasks.DOCTYPE, self.task).documents if r.doc_id == "D0205")  # noqa: E731
        tasks.answer(self.task, "D0205", [])   # 没答这一题点了重试：接着问
        self.assertEqual(state(), ("not_done", "choice_needed:operator_again"))
        answer = [{"kind": "operator_again", "subject": "D0205", "value": "again"}]
        tasks.answer(self.task, "D0205", answer)
        self.assertEqual((state(), batches[-1]["again"]), (("queued", ""), ["D0205"]))
        twin.clear()   # 另一张没写成了：不问，照常再交
        frappe.get_doc(tasks.DOCTYPE, self.task).documents[205].update(state="not_done", reason="choice_needed:operator_again")
        self.assertEqual(api.precheck("CO-1", ["D0205"], stopped=self.task)["documents"][0]["state"], "ready")
        tasks.answer(self.task, "D0205", [{**answer[0], "value": "skip"}])
        self.assertEqual(state()[0], "skipped")
        self.assertEqual(tasks.entered_choices(self.task)["D0205"], "skip")   # 记着：之后说继续写入不再问一遍
        self.assertEqual(set(spoken), {frappe.get_doc(tasks.DOCTYPE, self.task).session_id})   # 在任务的对话里核，查的是要写进的那一本

    def test_the_card_judges_a_ticket_approved_again_as_not_entered(self):
        # 复核：答过再写一次的停在选物料，补问卡没带放行，判成已写过，物料题出不来
        api.hand_in("CO-1", self.task, self.ids[:2], again=["D0001"])
        seen = []
        STATE["attrs"]["p.precheck"] = lambda company, ids, again=(): seen.append(list(again)) or {"documents": []}
        api.precheck("CO-1", ["D0001"], stopped=self.task)
        self.assertEqual(seen, [["D0001"]])

    def test_the_computer_pinned_by_a_later_round_is_kept_on_the_task(self):
        api.hand_in("CO-1", self.task, self.ids)
        STATE["attrs"]["p.submit"] = lambda company, ids, *rest: [{"doc_id": i, "status": "sent", "computer": "PC-2"} for i in ids]
        tasks.hand_next(self.task)
        self.assertEqual(frappe.get_doc("Pearnly Express Operator Task", self.task).computer, "PC-2")

    def test_two_rounds_at_once_do_not_hand_in_the_same_documents_twice(self):
        api.hand_in("CO-1", self.task, self.ids)
        self.locked = True    # 上一趟还在交
        tasks.hand_next(self.task)
        self.assertEqual((len(self.submitted), len(self.waiting())), (1, 250))

    def test_stopping_the_task_hands_in_nothing_more_and_continue_picks_them_up(self):
        api.hand_in("CO-1", self.task, self.ids)
        tasks.push_control(self.task, tasks.STOP, [])
        tasks.hand_next(self.task)
        self.assertEqual((len(self.submitted), self.waiting()), (1, []))
        left = [row for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents if row.state == "not_done"]
        self.assertEqual((len(left), {tasks._batch_stopped(row.reason) for row in left}), (250, {True}))

    def stopped_midway(self, withdraw):
        """后台正交着一批时点了停止（那一刻这一批还没交成，停止没撤到它们）。"""
        api.hand_in("CO-1", self.task, self.ids)
        state = {}
        STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
        STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": {i: withdraw(i) if state else "withdrawn" for i in ids}
        submit = STATE["attrs"]["p.submit"]

        def stopping(*args):
            tasks.push_control(self.task, tasks.STOP, [])
            state["stopped"] = True
            return submit(*args)

        STATE["attrs"]["p.submit"] = stopping
        tasks.hand_next(self.task)
        self.assertEqual([len(ids) for ids, _batch, _answers in self.submitted], [200, 20])   # 后面的不再交
        return frappe.get_doc("Pearnly Express Operator Task", self.task)

    def test_a_batch_being_handed_in_when_the_user_stops_is_withdrawn_too(self):
        doc = self.stopped_midway(lambda doc_id: "withdrawn")
        self.assertEqual({(row.state, row.reason) for row in doc.documents}, {("not_done", tasks.STOPPED_REASON)})
        self.assertEqual(doc.status, "attention")

    def test_what_the_computer_already_took_from_that_batch_gets_the_stop(self):
        doc = self.stopped_midway(lambda doc_id: "writing" if doc_id == "D0200" else "withdrawn")
        self.assertEqual([row.doc_id for row in doc.documents if row.state == "queued"], ["D0200"])
        self.assertEqual((doc.status, [c["action"] for c in tasks.take_controls(self.task)]), ("running", [tasks.STOP]))
        self.assertTrue(doc.stopping_at)  # 对话显示正在停止，同点停止那一刻手上就有单的

    def test_documents_not_handed_in_yet_are_never_asked_about_so_asking_again_does_not_drop_them(self):
        """还没交出去的（排着等交、等电脑）产品那边没有这一件，会回「已取消」：再点写入、点重试时问了，这几张就再也不交了。"""
        api.hand_in("CO-1", self.task, self.ids)
        doc = frappe.get_doc("Pearnly Express Operator Task", self.task)
        doc.documents[0].reason = tasks.WAITING_FOR_CC
        STATE["attrs"]["p.status"] = lambda company, ids: [{"doc_id": i, "state": "cancelled"} for i in ids]
        wanted = [doc.documents[0].doc_id, "D0440"]
        self.assertEqual(tasks.rehand(doc, wanted), ([], [{"doc_id": i, "reason": "already_queued"} for i in wanted]))
        for doc_id in wanted:
            tasks.answer(self.task, doc_id, [])
        self.assertEqual({row.state for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents}, {"queued"})
        self.assertEqual(len(self.submitted), 1)

    def test_exactly_200_go_in_at_once(self):
        api.hand_in("CO-1", self.task, self.ids[:200])
        self.assertEqual((len(self.submitted), self.queued, self.waiting()), (1, [], []))

    def test_more_than_a_month_can_hold_says_so(self):
        self.rows = [{"doc_id": f"D{n:04d}", "group": "purchase"} for n in range(1001)]
        with self.assertRaises(ValidationError_) as said:
            api.source_rows("CO-1", "2026-10")
        self.assertIn(api.SOURCES_TOO_MANY, str(said.exception))


class ListedDocumentsStayListedTests(Base):
    """代录列出快照（主会话 11-24）：列出阶段不锁；列出过的单之后被直写写进账本，资料清单、给模型的准备中清单、写入计划都如实给出
    「已入账 · 单号」、开始时跳过，不从清单里凭空消失（L3 首跑：ERP 每分钟那一轮把排队中的单直写掉，代录清单时有时无）。"""

    def setUp(self):
        super().setUp()
        self.submitted = []
        self.rows = [{"doc_id": f"D{n}", "group": "purchase"} for n in range(1, 4)]
        self.state = {}

        def sources(company, period, offset, limit):
            page = self.rows[offset:offset + limit]
            following = offset + len(page)
            return {"documents": [dict(row) for row in page], "next_offset": following if following < len(self.rows) else None,
                    "total": len(self.rows)}

        def status(company, doc_ids):
            return [{"doc_id": doc_id, **({"ref": f"PO-{doc_id}", "party": "T001"} if doc_id in self.state else {}),
                     **self.state.get(doc_id, {"state": "queued"})} for doc_id in doc_ids]

        def submit(company, doc_ids, batch, computer, answers):
            self.submitted.append(list(doc_ids))
            return [{"doc_id": doc_id, "status": "sent"} for doc_id in doc_ids]

        STATE["hooks"]["pearnly_express_operator"].update(sources="p.sources", submit="p.submit", precheck="p.precheck",
                                                          status="p.status")
        STATE["attrs"].update({"p.sources": sources, "p.submit": submit, "p.status": status,
                               "p.precheck": lambda company, ids: {"documents": [{"doc_id": i, "state": "ready"} for i in ids]}})
        self.task = tasks.create("CO-1", "2026-10")["name"]

    def written_directly(self, doc_id, docnum):
        # 产品 sources 只给还没交进写账的单：直写写成后它从现查里消失，status 说已入账
        self.rows = [row for row in self.rows if row["doc_id"] != doc_id]
        self.state[doc_id] = {"state": "saved", "docnum": docnum}

    def test_a_listed_document_written_directly_shows_as_entered_with_its_number_and_is_skipped(self):
        planned, _groups, skipped = api.waiting("CO-1", "2026-10", [], task=self.task)
        self.assertEqual(planned, ["D1", "D2", "D3"])
        self.written_directly("D2", "RR0000101")
        planned, _groups, skipped = api.waiting("CO-1", "2026-10", [], task=self.task)
        self.assertEqual(planned, ["D1", "D3"])
        # 另带单号与对方（快照里记的）：写入计划卡逐张列（12-04）
        self.assertEqual(skipped, [{"doc_id": "D2", "reason": "already_entered", "docnum": "RR0000101", "ref": "PO-D2", "party": "T001"}])
        page = api.documents("CO-1", "2026-10", task=self.task)
        self.assertEqual([row["doc_id"] for row in page["documents"]], ["D1", "D3"])
        self.assertEqual(page["gone"], [{"doc_id": "D2", "group": "purchase", "ref": "PO-D2", "party": "T001",
                                         "state": "saved", "docnum": "RR0000101", "result_unknown": False, "moves": []}])
        api.hand_in("CO-1", self.task, ["D1", "D2", "D3"])
        self.assertEqual(self.submitted[-1], ["D1", "D3"])  # 已被直写的不再交代录

    def test_the_model_sees_entered_documents_while_preparing(self):
        tools = importlib.import_module("pearnly_core.express_operator.tools")
        view = tasks.read(self.task)
        self.assertNotIn("entered", tools._preparing(view))
        self.written_directly("D3", "RR0000102")
        out = tools._preparing(view)
        self.assertEqual([row["doc_id"] for row in out["waiting"]], ["D1", "D2"])
        self.assertEqual(out["entered"], [{"doc_id": "D3", "ref": "PO-D3", "party": "T001", "docnum": "RR0000102"}])
        self.rows = [row for row in self.rows if row["doc_id"] != "D2"]
        self.state["D2"] = {"state": "not_done", "docnum": ""}
        self.assertEqual(tools._preparing(view)["left"], [{"doc_id": "D2", "ref": "PO-D2", "party": "T001", "state": "not_done"}])

    def test_documents_read_from_files_sent_here_are_marked_apart_from_older_waiting_ones(self):
        # 12-03 窗口 5：一批里有旧挂单时，CC 把旧挂单的日期说成用户刚交那张的；本对话交的票识别出的单要标出来
        tools = importlib.import_module("pearnly_core.express_operator.tools")
        uploads = importlib.import_module("pearnly_core.express_operator.uploads")
        view = tasks.read(self.task)
        saved = uploads.read
        uploads.read = lambda name, batches=None: {"uploads": [{"filename": "bill.pdf", "state": "done",
                                                                "documents": [{"doc_id": "D2", "ref": "PO-D2"}]}]}
        try:
            out = tools._preparing(view)
        finally:
            uploads.read = saved
        self.assertEqual({row["doc_id"]: bool(row.get("sent_here")) for row in out["waiting"]},
                         {"D1": False, "D2": True, "D3": False})
        self.assertIn("sent_here", tools.NEXT_PREPARING)

    def test_every_listed_document_that_left_shows_its_state_and_new_ones_still_come_in(self):
        # 主会话 11-24：列出过的单任何情况下都不凭空消失——没录成、取消、读不到也照现状列出；读不到的记日志
        api.documents("CO-1", "2026-10", task=self.task)
        self.rows = [{"doc_id": "D9", "group": "sales"}]
        self.state.update({"D1": {"state": "not_done", "docnum": ""}, "D2": {"state": "cancelled", "docnum": ""},
                           "D3": {"state": "unknown"}})
        page = api.documents("CO-1", "2026-10", task=self.task)
        self.assertEqual([row["doc_id"] for row in page["documents"]], ["D9"])
        self.assertEqual([(row["doc_id"], row["state"], row["docnum"]) for row in page["gone"]],
                         [("D1", "not_done", ""), ("D2", "cancelled", ""), ("D3", "unknown", "")])
        self.assertIn("Operator listed document state unknown", STATE.get("errors", []))
        _planned, _groups, skipped = api.waiting("CO-1", "2026-10", [], task=self.task)
        self.assertEqual([(row["doc_id"], row["reason"], row.get("state")) for row in skipped],
                         [("D1", "no_longer_waiting", "not_done"), ("D2", "no_longer_waiting", "cancelled"),
                          ("D3", "no_longer_waiting", "unknown")])

    def test_only_the_first_page_carries_entered_and_without_a_task_nothing_is_remembered(self):
        api.documents("CO-1", "2026-10", task=self.task)
        self.written_directly("D1", "RR1")
        self.assertNotIn("gone", api.documents("CO-1", "2026-10", offset=1, task=self.task))
        self.assertNotIn("gone", api.documents("CO-1", "2026-10"))
        doc = frappe.get_doc("Pearnly Express Operator Task", self.task)
        self.assertEqual(json.loads(doc.get("listed")), {"D1": "purchase", "D2": "purchase", "D3": "purchase"})

    def test_documents_on_later_pages_are_not_read_back_one_by_one(self):
        # code-review 11-24：只拿一页比时，后几页的单会被当成「不在了」逐张读现状；先按全月清单核，只读真离开的
        self.rows = [{"doc_id": f"D{n}", "group": "purchase"} for n in range(1, 8)]
        api.documents("CO-1", "2026-10", limit=3, task=self.task)
        api.documents("CO-1", "2026-10", offset=3, limit=4, task=self.task)
        asked = []
        status = STATE["attrs"]["p.status"]
        STATE["attrs"]["p.status"] = lambda company, ids: asked.append(list(ids)) or status(company, ids)
        self.written_directly("D6", "RR6")
        page = api.documents("CO-1", "2026-10", limit=3, task=self.task)
        self.assertEqual(asked, [["D6"]])
        self.assertEqual([row["doc_id"] for row in page["gone"]], ["D6"])

    def test_changing_the_month_or_company_clears_what_was_listed(self):
        api.documents("CO-1", "2026-10", task=self.task)
        tasks.update(self.task, period="2026-11")
        self.assertFalse(frappe.get_doc("Pearnly Express Operator Task", self.task).get("listed"))
        self.written_directly("D1", "RR1")   # 十月那张被写掉：十一月的清单里不算「列出过」
        self.assertEqual(api.documents("CO-1", "2026-11", task=self.task).get("gone"), [])

    def cowork_like_precheck(self):
        # Cowork 判定开头结束读快照（`precheck_source.document` → `transaction.snapshot.require_clean`）：调用方有没提交的写就拒
        from pearnly_core.transaction import snapshot

        def precheck(company, ids):
            snapshot.require_clean("precheck_source.document")
            return {"documents": [{"doc_id": i, "state": "ready"} for i in ids]}

        STATE["attrs"]["p.precheck"] = precheck

    def test_a_document_that_came_in_after_the_list_was_opened_is_handed_in_on_confirm(self):
        # 11-25 回归（main 4eb0b2499）：资料清单开着时又进来一张新票、不刷新就点确定 → 交单（`waiting`）第一次把它记进快照，
        # 没提交的这一笔让 Cowork 判定拒绝（PendingWrites），结果卡「未完成」。记完快照提交后再判
        self.cowork_like_precheck()
        api.documents("CO-1", "2026-10", task=self.task)   # 页面先列出 D1–D3（POST 请求收尾提交）
        frappe.db.commit()
        self.rows.append({"doc_id": "D4", "group": "purchase"})  # 之后进来一张，页面没刷新
        api.hand_in("CO-1", self.task, ["D1", "D2", "D3", "D4"])
        self.assertEqual(self.submitted[-1], ["D1", "D2", "D3", "D4"])
        self.assertEqual(json.loads(frappe.get_doc("Pearnly Express Operator Task", self.task).get("listed"))["D4"], "purchase")

    def test_the_write_plan_records_a_new_document_and_commits_before_the_check(self):
        # 写入计划（`make` → `waiting`）第一次见到这张，同上
        self.cowork_like_precheck()
        self.rows.append({"doc_id": "D5", "group": "purchase"})
        planned, _groups, _skipped = api.waiting("CO-1", "2026-10", [], task=self.task)
        self.assertEqual(planned, ["D1", "D2", "D3", "D5"])

    def test_an_unreadable_listed_document_logs_and_still_reaches_the_check(self):
        # 记快照之后读不到现状的单记一条错误日志（`listed.gone`，Error Log 也是一笔写）：同样在判定前提交（审计 11-25 A3）
        self.cowork_like_precheck()
        api.documents("CO-1", "2026-10", task=self.task)
        frappe.db.commit()
        self.rows = [row for row in self.rows if row["doc_id"] != "D3"]
        self.state["D3"] = {"state": "unknown"}
        log = frappe.log_error

        def logged(**kwargs):
            frappe.db.transaction_writes += 1
            return log(**kwargs)

        with mock.patch.object(frappe, "log_error", logged):
            planned, _groups, skipped = api.waiting("CO-1", "2026-10", [], task=self.task)
        self.assertEqual(planned, ["D1", "D2"])
        self.assertEqual([(row["doc_id"], row.get("state")) for row in skipped], [("D3", "unknown")])

    def test_the_list_and_the_model_list_leave_committing_to_their_request(self):
        # 资料清单（POST）与给模型的准备中清单（工具）记完就结束：由请求 / 工具收尾提交，记快照本身不提交
        tools = importlib.import_module("pearnly_core.express_operator.tools")
        commits = len(STATE.get("commits", []))
        api.documents("CO-1", "2026-10", task=self.task)
        tools._preparing(tasks.read(self.task))
        self.assertEqual(len(STATE.get("commits", [])), commits)
        self.assertEqual(json.loads(frappe.get_doc("Pearnly Express Operator Task", self.task).get("listed")),
                         {"D1": "purchase", "D2": "purchase", "D3": "purchase"})

    def test_a_started_task_no_longer_records_what_it_lists(self):
        api.hand_in("CO-1", self.task, ["D1", "D2", "D3"])
        doc = frappe.get_doc("Pearnly Express Operator Task", self.task)
        before = doc.get("listed")
        self.rows.append({"doc_id": "D4", "group": "purchase"})
        api.documents("CO-1", "2026-10", task=self.task)
        self.assertEqual(frappe.get_doc("Pearnly Express Operator Task", self.task).get("listed"), before)

class HandInAgainTests(Base):
    """11-30 云端真机（DG-TEST-2106-01）：代录任务第一次交单有一张没录成（收单记录的行物料只是预选），补答后同一任务里再建计划、
    再点「写入」，`api.start` 见任务不在准备中一律「请求无效」，写账件建不出来，CC 照着又问同一题。交过一次的任务按单分流：
    没录成的带着答案在任务里重交，在排 / 已入账 / 不在任务里的跳过并给原因；一张都没交时回结构化状态。"""

    def setUp(self):
        Base.setUp(self)
        self.submitted, self.answers = [], []
        self.rows = [{"doc_id": f"D{n}", "group": "purchase"} for n in range(1, 4)]
        self.state = {}
        self.fail = {"D2"}

        def sources(company, period, offset, limit):
            page = self.rows[offset:offset + limit]
            return {"documents": [dict(row) for row in page], "next_offset": None, "total": len(self.rows)}

        def status(company, doc_ids):
            return [{"doc_id": doc_id, **self.state.get(doc_id, {"state": "queued"})} for doc_id in doc_ids]

        def submit(company, doc_ids, batch, computer, answers):
            self.submitted.append(list(doc_ids))
            self.answers.append(dict(answers or {}))
            return [{"doc_id": doc_id, "status": "failed", "reason": "Some lines have no product yet"}
                    if doc_id in self.fail else {"doc_id": doc_id, "status": "sent"} for doc_id in doc_ids]

        STATE["hooks"]["pearnly_express_operator"].update(sources="p.sources", submit="p.submit", precheck="p.precheck",
                                                          status="p.status")
        STATE["attrs"].update({"p.sources": sources, "p.submit": submit, "p.status": status,
                               "p.precheck": lambda company, ids: {"documents": [{"doc_id": i, "state": "ready"} for i in ids]}})
        self.task = tasks.create("CO-1", "2026-10")["name"]
        first = api.hand_in("CO-1", self.task, ["D1", "D2", "D3"])
        self.assertEqual([row["status"] for row in first["results"]], ["sent", "failed", "sent"])
        self.assertEqual(frappe.get_doc("Pearnly Express Operator Task", self.task).status, "queued")

    def test_a_document_not_entered_is_handed_in_again_with_the_answers_and_the_rest_say_why(self):
        self.fail = set()
        line = [{"kind": "item", "subject": "erp-intake:LI-2:0", "value": "@new", "label": "ACER", "remember": False}]
        out = api.hand_in("CO-1", self.task, ["D1", "D2", "D9"], answers={"D2": line})
        self.assertEqual(self.submitted[-1], ["D2"])  # 只重交没录成的那张
        self.assertEqual(self.answers[-1], {"D2": line})  # 带着写入计划交来的答案
        self.assertEqual(out["results"], [{"doc_id": "D2", "status": "queued"}])
        self.assertEqual(out["skipped"], [{"doc_id": "D1", "reason": "already_queued"},
                                          {"doc_id": "D9", "reason": tasks.NOT_IN_TASK}])
        self.assertNotIn("status", out)
        rows = {row.doc_id: row for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents}
        self.assertEqual((rows["D2"].state, rows["D2"].reason), ("queued", ""))

    def test_still_not_entered_keeps_its_reason_and_entered_or_unknown_ones_are_not_handed_in(self):
        self.state = {"D1": {"state": "saved", "docnum": "RR1"}}
        out = api.hand_in("CO-1", self.task, ["D1", "D2"])
        self.assertEqual(self.submitted[-1], ["D2"])
        self.assertEqual(out["results"], [{"doc_id": "D2", "status": "not_done", "reason": "Some lines have no product yet"}])
        self.assertEqual(out["skipped"], [{"doc_id": "D1", "reason": "already_entered", "docnum": "RR1"}])
        doc = frappe.get_doc("Pearnly Express Operator Task", self.task)
        next(row for row in doc.documents if row.doc_id == "D2").reason = tasks.RESULT_UNKNOWN
        doc.save()
        self.state["D2"] = {"state": "not_done", "reason": tasks.RESULT_UNKNOWN}  # 产品那边此刻也还没核对出来
        out = api.hand_in("CO-1", self.task, ["D2"])
        self.assertEqual(out["status"], api.NOTHING_HANDED_IN)  # 结果不明要人先在 Express 核对，不重交
        self.assertEqual(out["skipped"], [{"doc_id": "D2", "reason": "last_write_result_unknown"}])

    def test_a_skipped_twin_is_written_only_when_the_other_is_gone_or_the_user_said_enter_it_again(self):
        # 同一张票已写进 Express 的（交单回执 written，行「已跳过」）：由产品此刻再查——还在就照旧跳过、说是哪张；
        # 用户说了「再录一次」的放行（batch.again）。相同的那张后来不在了，点名写它要写得进去（代码审查：原来一律回「已跳过」）
        doc = frappe.get_doc("Pearnly Express Operator Task", self.task)
        next(row for row in doc.documents if row.doc_id == "D3").state = "skipped"
        doc.save()
        batches = []
        submit = STATE["attrs"]["p.submit"]
        STATE["attrs"]["p.submit"] = lambda company, ids, *rest: [{"doc_id": i, "status": "written", "reason": "RR-9"} for i in ids]
        out = api.hand_in("CO-1", self.task, ["D3"])
        self.assertEqual((out["results"], out["skipped"]), ([], [{"doc_id": "D3", "reason": "already_entered", "docnum": "RR-9"}]))
        STATE["attrs"]["p.submit"] = submit
        self.assertEqual(api.hand_in("CO-1", self.task, ["D3"])["results"], [{"doc_id": "D3", "status": "queued"}])
        next(row for row in frappe.get_doc("Pearnly Express Operator Task", self.task).documents if row.doc_id == "D3").state = "skipped"
        STATE["attrs"]["p.submit"] = lambda company, ids, batch, computer, answers: batches.append(dict(batch)) or submit(
            company, ids, batch, computer, answers)
        out = api.hand_in("CO-1", self.task, ["D3"], again=["D3"])
        self.assertEqual(out["results"], [{"doc_id": "D3", "status": "queued"}])
        self.assertEqual(batches[-1]["again"], ["D3"])

    def test_nothing_left_to_hand_in_is_a_status_not_invalid_request(self):
        out = api.hand_in("CO-1", self.task, ["D1", "D3"])
        self.assertEqual(out["status"], api.NOTHING_HANDED_IN)
        self.assertEqual({item["reason"] for item in out["skipped"]}, {"already_queued"})
        self.assertEqual(len(self.submitted), 1)  # 只有 setUp 那一次

    def test_the_status_word_the_write_plan_reads_is_the_one_the_api_returns(self):
        source = (ROOT / "apps/pearnly_core/pearnly_core/assistant/write_plan.py").read_text(encoding="utf-8")
        self.assertIn("operator_api.NOTHING_HANDED_IN", source)
        self.assertEqual(api.NOTHING_HANDED_IN, "nothing_handed_in")  # 写入计划测试里的假模块用同一个词


class CollidingHandInTests(Base):
    """12-23：代录对话里点「写入」交单途中，产品逐张自己提交、放掉了任务行锁，后台收尾恰好也存了同一条任务，保存前比对对不上
    （``TimestampMismatchError``）：整笔重来（同重试 / 继续 / 作答）。每张始终只有一件写账、结果算已交、任务行是排队。

    这里的任务按真事务的样子：每次读出的是副本，存的时候与库里的修改时间比（Frappe ``check_if_latest``，按文件与函数名认），
    ``collide`` 次交单各在产品交完那一刻让后台先存一次。"""

    ALREADY = "already_queued"

    def setUp(self):
        HandInAgainTests.setUp(self)
        self.jobs, self.collide, self.midway, self.settled = {}, 0, False, False
        self.calls = 0
        code = compile("def check_if_latest(error):\n    raise error\n", "/x/frappe/model/document.py", "exec")
        space = {}
        exec(code, space)
        live, copy = frappe.get_doc, __import__("copy")

        def get_doc(arg, name=None, for_update=False):
            found = live(arg, name, for_update=for_update)
            if isinstance(arg, dict):
                return found
            mine = copy.deepcopy(found)
            seen = found.get("version_no") or 0

            def save():
                if (found.get("version_no") or 0) != seen:
                    space["check_if_latest"](frappe.TimestampMismatchError("has been modified after you have opened it"))
                fresh = copy.deepcopy(dict(mine))
                fresh["version_no"] = seen + 1
                found.clear()
                found.update(fresh)
                mine["version_no"] = seen + 1
            object.__setattr__(mine, "save", save)
            return mine

        frappe.get_doc = get_doc
        self.addCleanup(setattr, frappe, "get_doc", live)
        sleeper = mock.patch("pearnly_core.transaction.conflicts.time.sleep", lambda seconds: None)
        sleeper.start()
        self.addCleanup(sleeper.stop)

        def submit(company, doc_ids, batch, computer, answers):
            self.calls += 1
            out = []
            for index, doc_id in enumerate(doc_ids):
                if self.jobs.get(doc_id):
                    out.append({"doc_id": doc_id, "status": self.ALREADY})
                    continue
                self.jobs[doc_id] = self.jobs.get(doc_id, 0) + 1   # 交进写账队列并提交
                self.rows = [row for row in self.rows if row["doc_id"] != doc_id]   # 交过的不在待录清单里了
                out.append({"doc_id": doc_id, "status": "sent", "computer": "PC-1"})
                if self.midway and self.collide and index == 0:
                    self.collide -= 1
                    raise frappe.QueryDeadlockError("1020")
            if self.collide:
                self.collide -= 1
                found = live(tasks.DOCTYPE, self.task)
                if self.settled:   # 收尾时问到产品：已排上了（原来记着结果不明、已有一件的行）
                    for row in found["documents"]:
                        if row["doc_id"] in self.jobs:
                            row["state"], row["reason"] = "queued", ""
                found["version_no"] = (found.get("version_no") or 0) + 1   # 后台收尾先存了
            return out

        STATE["attrs"]["p.submit"] = submit

    def row(self, doc_id):
        doc = next(row for row in STATE["tasks"] if row["name"] == self.task)
        return next((row for row in doc["documents"] if row["doc_id"] == doc_id), None)

    def handed(self, *doc_ids):
        out = api.hand_in("CO-1", self.task, list(doc_ids))
        self.assertEqual({doc_id: self.jobs.get(doc_id) for doc_id in doc_ids}, {doc_id: 1 for doc_id in doc_ids})
        self.assertEqual({row["doc_id"]: row["status"] for row in out["results"]}, {doc_id: "queued" for doc_id in doc_ids})
        self.assertFalse(out.get("skipped"))
        for doc_id in doc_ids:
            self.assertEqual((self.row(doc_id)["state"], self.row(doc_id)["reason"]), ("queued", ""), doc_id)

    def test_a_document_not_entered_is_handed_in_once_when_the_task_was_saved_meanwhile(self):
        for collisions, already in ((0, "already_queued"), (1, "already_queued"), (3, "already_queued"), (1, "already_pending")):
            with self.subTest(collisions=collisions, already=already):   # ERP 一种码，Cowork 另两种（`tasks.ALREADY`）
                self.doCleanups()
                self.setUp()
                self.ALREADY = already
                self.collide = collisions
                self.handed("D2")

    def test_a_document_newly_added_to_a_started_task_is_not_left_out_on_the_retry(self):
        self.rows.append({"doc_id": "D9", "group": "purchase"})
        self.collide = 1
        self.handed("D2", "D9")
        self.assertEqual(self.row("D9")["doc_group"], "purchase")

    def test_a_document_the_wrap_up_already_marked_queued_counts_as_handed_in_not_skipped(self):
        """第二遍时后台收尾已把第一遍排上的行改成排队：不当成「早就在排」跳过，对话里不说「一张都没交」。"""
        self.rows.append({"doc_id": "D9", "group": "purchase"})
        self.collide, self.settled = 1, True
        self.handed("D2", "D9")

    def test_one_that_was_already_waiting_before_is_still_reported_as_waiting(self):
        self.collide, self.settled = 1, True
        out = api.hand_in("CO-1", self.task, ["D1", "D2"])
        self.assertEqual(out["skipped"], [{"doc_id": "D1", "reason": "already_queued"}])
        self.assertEqual([row["doc_id"] for row in out["results"]], ["D2"])

    def test_enter_again_leaves_one_ledger_job_however_often_it_is_handed_in(self):
        """「再写一次」：撞上重来、或同一下又点一次，都只有一件写账。"""
        self.collide = 2
        api.hand_in("CO-1", self.task, ["D2"], again=["D2"])
        out = api.hand_in("CO-1", self.task, ["D2"], again=["D2"])
        self.assertEqual(self.jobs, {"D2": 1})
        self.assertEqual(out["skipped"], [{"doc_id": "D2", "reason": "already_queued"}])

    def asked_again(self, count):
        """``count`` 张停下等人选的；产品每次都说还差别的、逐张提交，每提交一张后台收尾就来一趟（D-243 真机：TEST2 里没有这件物料）。"""
        self.rows = []
        doc = next(row for row in STATE["tasks"] if row["name"] == self.task)
        blank = doc["documents"][0]
        doc["documents"][:] = [type(blank)({**blank, "doc_id": f"D{n}", "state": "not_done", "reason": "choice_needed:item"}) for n in range(count)]
        doc["status"] = "attention"
        locked, self.refreshed, self.queued = {}, [], []

        class Lock:
            def __init__(self, key, timeout):   # 一定带过期：请求被杀后收尾不能一直让着
                self.key = key
                assert timeout

            def acquire(self, blocking=True):
                return not locked.get(self.key) and locked.setdefault(self.key, True)

            def locked(self):
                return bool(locked.get(self.key))

            def release(self):
                locked.pop(self.key)

        def submit(company, doc_ids, batch, computer, answers):
            for _doc_id in doc_ids:
                self.refreshed.append(tasks.settle(self.task)["status"])
            return [{"doc_id": doc_id, "status": "failed", "reason": "choice_needed:warehouse"} for doc_id in doc_ids]

        STATE["attrs"]["p.submit"] = submit
        self.later = []   # 提交之后才做的
        for patcher in (mock.patch.object(frappe.cache, "lock", Lock), mock.patch.object(frappe.db, "after_commit", types.SimpleNamespace(add=self.later.append)),
                        mock.patch("pearnly_core.transaction.queue._enqueue_latest", lambda job, job_id, kw: self.queued.append((job, kw)))):
            patcher.start()
            self.addCleanup(patcher.stop)
        return locked

    def followed(self):
        """补排的收尾：``(没等提交就排的, 提交之后排的)`` 各几趟。"""
        def count():
            return len([1 for job, kw in self.queued if job == tasks.REFRESH_JOB and kw["task"] == self.task])
        now = count()
        for job in self.later:
            job()
        return now, count() - now

    def test_answers_that_lead_to_another_question_are_taken_while_the_wrap_up_runs(self):
        """D-243：答了又停在别的题上的，每次重来都再提交、后台再来收尾：原来每次都撞，用尽回「请稍后重试」，答不进去。"""
        given = [{"kind": "item", "subject": "x", "value": "P1", "label": "P1"}]
        ways = {"many": lambda: api.task_answer_many(self.task, {f"D{n}": given for n in range(3)}),
                "one": lambda: api.task_answer(self.task, "D0", given), "resume": lambda: api.task_resume(self.task),
                "hand_in": lambda: api.hand_in("CO-1", self.task, ["D0", "D1", "D2"]),
                "redo": lambda: tasks.push_control(self.task, "retry", ["D0", "D1", "D2"])}
        for way, act in ways.items():
            with self.subTest(way=way):
                self.doCleanups()
                self.setUp()
                locked = self.asked_again(3)
                if way == "resume":
                    for row in next(row for row in STATE["tasks"] if row["name"] == self.task)["documents"]:
                        row["reason"] = tasks.STOPPED_REASON
                if way == "redo":   # 用户说过不录、又改口要录的
                    doc = next(row for row in STATE["tasks"] if row["name"] == self.task)
                    doc["left_out"] = '["D0", "D1", "D2"]'
                    for row in doc["documents"]:
                        row.update(state="cancelled", reason="")
                act()
                self.assertEqual({self.row(f"D{n}")["reason"] for n in range(3)}, {"choice_needed:warehouse"})
                self.assertEqual(len(self.refreshed), 3)                       # 一遍就成，没有重来
                self.assertEqual(locked, {})
                self.assertEqual(self.followed(), (0, 1))                       # 途中没收的尾，存好提交之后补一趟

    def test_the_mark_is_taken_off_and_the_wrap_up_still_follows_when_the_answer_fails(self):
        locked = self.asked_again(1)
        STATE["attrs"]["p.submit"] = mock.Mock(side_effect=ValidationError_("no"))
        with self.assertRaises(ValidationError_):
            api.task_answer(self.task, "D0", [])
        self.assertEqual((locked, self.followed()), ({}, (1, 0)))   # 没存成的不会再提交：当场排

    def test_a_second_window_answering_leaves_the_mark_to_the_first_and_still_has_the_wrap_up_follow(self):
        locked = self.asked_again(1)
        key = tasks._writing_lock(self.task).key
        locked[key] = True
        api.task_answer(self.task, "D0", [])
        self.assertEqual((locked, self.followed()), ({key: True}, (0, 1)))

    def test_a_stopped_document_still_waiting_for_the_computer_is_taken_back_though_a_person_is_answering(self):
        """审查（12-29）：收尾再交、仍在等电脑的那张，途中点了停止、保存撞上要重来，这时用户又在答别的：不能让开，要再撤一遍。"""
        for step, status in (("waiting", tasks.WAITING_FOR_CC), ("sent", "sent")):
            with self.subTest(step=step):
                self.doCleanups()
                self.setUp()
                locked, taken = self.asked_again(1), []
                doc = next(row for row in STATE["tasks"] if row["name"] == self.task)
                doc["documents"][0].update(state="queued", reason=tasks.WAITING_FOR_CC)
                doc["status"] = "queued"
                STATE["hooks"]["pearnly_express_operator"]["withdraw"] = "p.withdraw"
                STATE["attrs"]["p.withdraw"] = lambda company, ids, task="": taken.append(list(ids)) or {i: "withdrawn" for i in ids}

                def submit(company, ids, *_rest):
                    if not taken:
                        tasks.push_control(self.task, tasks.STOP, [])
                        locked[tasks._writing_lock(self.task).key] = True
                    return [{"doc_id": i, "status": status} for i in ids]

                STATE["attrs"]["p.submit"] = submit
                tasks.settle(self.task)
                self.assertEqual(taken, [["D0"], ["D0"]])   # 停止时一遍，交单落定之后再一遍

    def test_a_cache_that_is_away_does_not_stop_a_person_from_answering(self):
        self.asked_again(1)
        STATE["attrs"]["p.submit"] = lambda company, ids, *_rest: [{"doc_id": i, "status": "sent"} for i in ids]
        with mock.patch.object(frappe.cache, "lock", mock.Mock(side_effect=OSError("redis"))):
            api.task_answer(self.task, "D0", [])
            self.assertEqual(tasks.settle(self.task)["documents"][0]["state"], "queued")

    def test_too_many_collisions_ask_to_try_again_later(self):
        self.collide = 9
        with self.assertRaises(ValidationError_) as caught:
            api.hand_in("CO-1", self.task, ["D2"])
        self.assertEqual(str(caught.exception), "Please try again later")
        self.assertEqual(self.jobs, {"D2": 1})

    def test_the_first_hand_in_that_stops_half_way_counts_what_was_already_queued(self):
        self.task = tasks.create("CO-1", "2026-10")["name"]
        self.jobs.clear()
        self.rows = [{"doc_id": f"D{n}", "group": "purchase"} for n in range(1, 4)]
        self.collide, self.midway = 1, True
        out = api.hand_in("CO-1", self.task, ["D1", "D2", "D3"])
        self.assertEqual(self.jobs, {"D1": 1, "D2": 1, "D3": 1})
        self.assertEqual([row["status"] for row in out["results"]], ["queued", "sent", "sent"])
        self.assertFalse(out.get("skipped"))
        self.assertEqual([self.row(f"D{n}")["state"] for n in range(1, 4)], ["queued"] * 3)

    def test_the_first_hand_in_records_the_task_again_without_submitting_twice(self):
        self.task = tasks.create("CO-1", "2026-10")["name"]
        self.jobs.clear()
        self.calls = 0
        self.rows = [{"doc_id": f"D{n}", "group": "purchase"} for n in range(1, 4)]
        attach, once = tasks.attach, []

        def colliding(*args, **kwargs):
            if not once:
                once.append(1)
                raise frappe.QueryDeadlockError("1020")
            return attach(*args, **kwargs)

        with mock.patch.object(tasks, "attach", colliding):
            out = api.hand_in("CO-1", self.task, ["D1", "D2", "D3"])
        self.assertEqual((self.calls, [row["status"] for row in out["results"]]), (1, ["sent"] * 3))
        doc = next(row for row in STATE["tasks"] if row["name"] == self.task)
        self.assertEqual((doc["computer"], [row["state"] for row in doc["documents"]]), ("PC-1", ["queued"] * 3))


if __name__ == "__main__":
    unittest.main()
