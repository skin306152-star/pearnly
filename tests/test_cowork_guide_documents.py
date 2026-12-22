"""Cowork 采购 / 销售引导的产品函数（``pearnly_cowork.assistant.guide_documents``，documents 出题源点名）：替身走一遍。

与 ERP 同一组签名、同一条路；断言的是应有状态：
- 交识别：代录资料区同一个入口（请求键 = 对话文件编号），回识别批次；交不进去的回原因；
- 识别到哪：同代录资料区，识别完带出识别出的单，还有在读的回 ``wait``；
- 复核：单据主页 → 共用复核契约的票面（采购的对方是卖方、销售的是买方）；改一格写回主页（带版本号）、记一条改动（依据 = 复核卡）；
  别人刚改过（版本对不上）不覆盖；契约之外的格拒；
- 确定（直写）：CC 推送工具同一个服务函数，在这段对话里调（写入计划的门照样过）；
- 结果：推送状态与账本单号一次取回（已入账带单号、在写、没成带原因）。

    python3 tests/test_cowork_guide_documents.py
"""
import importlib.util
import json
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

frappe = types.ModuleType("frappe")
frappe._ = lambda text: text
frappe.local = types.SimpleNamespace(pearnly_assistant=None)
frappe.PermissionError, frappe.DoesNotExistError = PermissionError, LookupError
frappe.ValidationError = type("ValidationError", (Exception,), {})
frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda: None)
frappe.clear_messages = lambda: None


def _throw(message, exc=ValueError):
    raise exc(message)


frappe.throw = _throw
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


CALLS = {"intake": [], "push": [], "record": [], "update": []}
for package in ("pearnly_cowork", "pearnly_cowork.assistant", "pearnly_cowork.history", "pearnly_cowork.push", "pearnly_cowork.push.application"):
    _module(package)
STOPS = {}     # 票 → 推送前票面停在哪的原因码（`push.application.service.face_stop` 的替身）
EXPENSED = []  # 税额并进成本的票（`push.application.service.expensed_vat_reader` 的替身）
sys.modules["pearnly_cowork.push.application"].service = _module(
    "pearnly_cowork.push.application.service", face_stop=lambda doc, adapter="": STOPS.get(str(doc.name), ""), expensed_vat_reader=lambda: lambda doc, fields, direction: str(doc.get("name")) in EXPENSED)
# 推送结果不明的判法（同 `push.lifecycle.result_unknown`：manual + 结果不明原因）
_module("pearnly_cowork.push.lifecycle", result_unknown=lambda status, reason: status == "manual" and "UNKNOWN" in str(reason))
sys.modules["pearnly_cowork.push"].lifecycle = sys.modules["pearnly_cowork.push.lifecycle"]
operator_source = _module("pearnly_cowork.assistant.operator_source")
OWN_TAX = "0105561000038"   # 本公司税号（判方向替身：票上声明的优先，再看卖方 / 买方是不是本公司，同 `tools.judged_direction`）
tools = _module("pearnly_cowork.assistant.tools", CHOICE_PREFIX="choice_needed:", MRERP_SETUP_CODES=("ERR_MRERP_MENU_CHOICE_REQUIRED",), _primary=lambda pages: 0, _reason=lambda code: f"why:{code}",
                direction_anchors=lambda: None,
                judged_direction=lambda page, *_a: page.get("direction") or (
                    "sales" if page.get("seller_tax") == OWN_TAX else "purchase" if page.get("buyer_tax") == OWN_TAX else ""))
document_checks = _module("pearnly_cowork.assistant.document_checks",
                          record=lambda *a, **kw: CALLS["record"].append((a, kw)))
storage = _module("pearnly_cowork.history.storage", DOCTYPE="Cowork OCR History")
push_state = _module("pearnly_cowork.history.push_state", REJECTED_FIELD="guide_rejected")
_module("pearnly_core.assistant.files", attachment=lambda file_id: (f"{file_id}.pdf", b"%PDF"))
TASKS = {}  # 会话 → 挂着的代录任务（代录对话）
UPLOADED = []
_module("pearnly_core.assistant.sessions", owned=lambda session_id: {"operator_task": TASKS.get(session_id, "")})
_module("pearnly_core.express_operator")
_module("pearnly_core.express_operator.uploads",
        record=lambda task, key, filename, size, result: UPLOADED.append((task, key, filename, size, result.get("name"))))
import pearnly_core.assistant as _assistant  # noqa: E402
_assistant.files = sys.modules["pearnly_core.assistant.files"]
_assistant.sessions = sys.modules["pearnly_core.assistant.sessions"]
sys.modules["pearnly_core.express_operator"].uploads = sys.modules["pearnly_core.express_operator.uploads"]
# 上传状态的形状判法是纯函数（`shapes.guide_progress`）：用真的
import importlib.util as _util  # noqa: E402
_shapes_spec = _util.spec_from_file_location("pearnly_core.express_operator.shapes", Path(__file__).resolve().parents[1]
                                             / "apps/pearnly_core/pearnly_core/express_operator/shapes.py")
_shapes = _util.module_from_spec(_shapes_spec)
sys.modules["pearnly_core.express_operator.shapes"] = _shapes
_shapes_spec.loader.exec_module(_shapes)
sys.modules["pearnly_core.express_operator"].shapes = _shapes
sys.modules["pearnly_cowork.assistant"].operator_source = operator_source
sys.modules["pearnly_cowork.assistant"].tools = tools
sys.modules["pearnly_cowork.assistant"].document_checks = document_checks
sys.modules["pearnly_cowork.history"].storage = storage
sys.modules["pearnly_cowork.history"].push_state = push_state
tools.PUSHED_OR_ON_ITS_WAY = ["pending", "success"]

# 「已拒绝」标记是真模块（引导卡与单据页共用），只把它用到的 storage / push_state 换成上面的替身
_rspec = importlib.util.spec_from_file_location(
    "pearnly_cowork.history.rejection", ROOT / "apps/pearnly_cowork/pearnly_cowork/history/rejection.py")
rejection = importlib.util.module_from_spec(_rspec)
sys.modules["pearnly_cowork.history.rejection"] = rejection
_rspec.loader.exec_module(rejection)
sys.modules["pearnly_cowork.history"].rejection = rejection

_spec = importlib.util.spec_from_file_location(
    "pearnly_cowork.assistant.guide_documents", ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/guide_documents.py")
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)

CTX = {"session": "S1", "business": "purchase", "company": "CC-1", "run": "RUN1"}
FIELDS = {"direction": "purchase", "invoice_number": "IV-1", "date": "2026-11-01", "seller_name": "ISUZU",
          "seller_tax": "0105536000000", "seller_branch": "00000", "buyer_name": "Us", "subtotal": "100.00", "vat": "7.00",
          "total_amount": "107.00", "items": [{"name": "Paper", "qty": "2", "price": "50", "subtotal": "100", "posting_kind": "stock"}]}


class Row(dict):
    __getattr__ = dict.get


class Base(unittest.TestCase):
    def setUp(self):
        for calls in CALLS.values():
            calls.clear()
        self.docs = {"H1": {"name": "H1", "record_version": 3, "pages": [{"fields": json.loads(json.dumps(FIELDS))}]}}
        self.history = {"H1": Row(name="H1", invoice_no="IV-1", last_push_status="success", last_push_reason="", last_push_record="PR1"),
                        "H2": Row(name="H2", last_push_status="failed", last_push_reason="choice_needed:account", last_push_record=""),
                        "H4": Row(name="H4", last_push_status="manual", last_push_reason="ERP_CONFIRMED_PUSH_RESULT_UNKNOWN",
                                  last_push_record="PR4")}
        storage.read = lambda name, for_update=False: (Row(self.docs[name]) if type(self.docs[name]) is dict else self.docs[name]) if name in self.docs else (_ for _ in ()).throw(LookupError())
        storage.project = dict   # 投影是普通字典：要整张单据的（`service.face_stop`）拿它就错
        storage.update_pages = self.update_pages
        operator_source.intake = self.intake
        operator_source.uploads = lambda company, period, batches: {
            "P1": {"state": "done", "code": "", "documents": [{"doc_id": "H1"}, {"doc_id": "H2"}]}, "P2": {"state": "reading", "code": "", "pages_done": 12, "page_count": 70}}
        tools.push_documents = self.push
        frappe.get_all = self.get_all

    def intake(self, company, filename, content, request_key):
        CALLS["intake"].append((company, filename, request_key))
        if request_key == "BAD":
            raise frappe.ValidationError("cowork.company.pending.no_target")
        return {"accepted": True, "source": "SRC", "name": f"P-{request_key}"}

    def update_pages(self, name, pages, version):
        if str(version) != str(self.docs[name]["record_version"]):
            raise frappe.ValidationError("changed")
        CALLS["update"].append((name, pages[0]["fields"]))
        self.docs[name] = {**self.docs[name], "pages": pages, "record_version": self.docs[name]["record_version"] + 1}
        return self.docs[name]

    def push(self, tool_input):
        CALLS["push"].append((tool_input, (frappe.local.pearnly_assistant or {}).get("session_id")))
        return json.dumps({"results": [{"document": "H1", "status": "queued"},
                                       {"document": "H2", "status": "needs_choice", "reason": "写入前要选"}]})

    def get_all(self, doctype, filters=None, fields=None, limit_page_length=None, **kw):
        names = filters["name"][1]
        if doctype == G.HISTORY:
            return [self.history[name] for name in names if name in self.history]
        return [Row(name="PR1", external_docnum="RR0009")] if "PR1" in names else []


class Walk(Base):
    def test_files_go_through_the_operator_upload_entry_with_the_file_id_as_key(self):
        found = G.intake(CTX, ["F1", "F1", "BAD"])
        self.assertEqual((found["batches"], list(found["refused"])), (["P-F1"], ["BAD"]))
        self.assertEqual(CALLS["intake"][0], ("CC-1", "F1.pdf", "F1"))
        found = G.uploads(CTX, ["P1", "P2", "PX"])
        self.assertEqual((found["doc_ids"], found["wait"]), (["H1", "H2"], True))
        # 引导卡识别那一行的真数（12-14：70 页的文件一直「识别中 0/1」）：在读的写到第几页，读完的写识别出几张
        self.assertEqual((found["files"][0]["documents"], found["files"][1]["pages_done"], found["files"][1]["page_count"]), (2, 12, 70))
        # 没识别成的那份：录入工作台同一句（12-14 补验：引导卡只写「失败」）；没有词条的码说「识别失败，请重试。」、不上卡（12-22）
        words = {"ocr.invalid_pdf": "无法读取该 PDF 文件。"}
        operator_source.uploads = lambda company, period, batches: {
            "P1": {"state": "failed", "code": "ocr.invalid_pdf"}, "P2": {"state": "failed", "code": "ocr.provider_http_error"}}
        from pearnly_core.execution import reasons

        words["intake.error.workflow_error"] = "识别失败，请重试。"
        with mock.patch.object(reasons, "_", lambda text: words.get(text, text)):
            lines = G.uploads(CTX, ["P1", "P2"])["files"]
        self.assertEqual([line.get("reason_text") for line in lines], ["无法读取该 PDF 文件。", "识别失败，请重试。"])

    def test_a_ticket_whose_direction_cannot_be_judged_takes_the_chosen_business(self):
        # 12-25 D-113：选了「采购」，买卖双方都不是本公司的税票方向是空的，推 MR.ERP 抵不抵、付款一题不出，写入停在「请选择进项或销项」
        others = {**FIELDS, "seller_tax": "0105536000000", "buyer_tax": "0105524008811", "buyer_name": "Other Co"}
        others.pop("direction")
        own_sale = {**others, "seller_tax": OWN_TAX}
        self.docs.update({"H5": {"name": "H5", "record_version": 1, "pages": [{"fields": others}]},
                          "H6": {"name": "H6", "record_version": 1, "pages": [{"fields": own_sale}]}})
        declared, commits = [], []
        storage.declare_direction = lambda names, direction: declared.append((list(names), direction)) or list(names)
        operator_source.uploads = lambda company, period, batches: {
            "P1": {"state": "done", "code": "", "documents": [{"doc_id": "H1"}, {"doc_id": "H5", "undirected": True}, {"doc_id": "H6"}]}}
        # 方向由 `operator_source.uploads` 一次查出：识别进度每几秒取一次，这里一张都不再读（一次可以交几百份）
        storage.read = lambda *a, **kw: self.fail("the reading progress reads a ticket on every poll")
        with mock.patch.object(frappe.db, "commit", lambda: commits.append(1)):
            found = G.uploads(CTX, ["P1"])
        # 判不出的写上这次的业务；票上已声明的（H1）、按税号判得出的（H6 本公司开的销售票，由「业务对不上」一题问）不写
        self.assertEqual((found["doc_ids"], declared, commits), (["H1", "H5", "H6"], [(["H5"], "purchase")], [1]))
        declared.clear()
        G.uploads({**CTX, "business": "sales"}, ["P1"])
        self.assertEqual(declared, [(["H5"], "sales")])
        # 卡片「只看」那一次不写；不是采购 / 销售的引导不写
        declared.clear()
        from pearnly_core.write_precheck import peek
        with mock.patch.object(peek, "active", lambda: True):
            G.uploads(CTX, ["P1"])
        G.uploads({**CTX, "business": "documents"}, ["P1"])
        self.assertEqual(declared, [])
        # 写不上（票正被人改着）不让识别进度出错
        def busy(names, direction):
            raise frappe.ValidationError("changed")
        storage.declare_direction = busy
        self.assertEqual(G.uploads(CTX, ["P1"])["doc_ids"], ["H1", "H5", "H6"])

    def test_files_given_in_an_operator_conversation_are_recorded_on_its_task(self):
        """P4 11-24：代录对话里经引导交的文件同资料区上传一样记进代录任务（别月的票才交得进这次代录）；直写对话不记。"""
        UPLOADED.clear()
        G.intake(CTX, ["F1"])
        self.assertEqual(UPLOADED, [])
        TASKS["S1"] = "T1"
        self.addCleanup(TASKS.clear)
        G.intake(CTX, ["F2", "BAD"])
        self.assertEqual([(task, key, name) for task, key, name, _size, _batch in UPLOADED], [("T1", "F2", "F2.pdf")])

    def test_the_face_uses_the_seller_on_purchases_and_the_buyer_on_sales(self):
        [row] = G.review(CTX, ["H1", "NOPE"])["rows"]
        self.assertEqual((row["face"]["party_name"], row["face"]["total"], row["face"]["lines"][0]["unit_price"]),
                         ("ISUZU", "107.00", "50"))
        self.docs["H1"]["pages"][0]["fields"]["direction"] = "sales"
        self.assertEqual(G.review(CTX, ["H1"])["rows"][0]["face"]["party_name"], "Us")

    def test_a_ticket_the_push_stops_on_for_want_of_a_party_marks_that_cell(self):
        """A10（12-28）：缺供应商的，卡上「供应商」那格标着、可填，这一张先不写；别的原因、已写明的不多标。"""
        self.addCleanup(STOPS.clear)
        for reason, blocked in (("low_confidence:supplier_missing", ["party_name"]), ("low_confidence:customer_missing,invoice_no_missing", ["party_name"]),
                                ("amounts_not_consistent", []), ("", [])):
            STOPS["H1"] = reason
            [row] = G.review(CTX, ["H1"])["rows"]
            self.assertEqual(row["blocking"], blocked, reason)
            self.assertIn("party_name", row["editable"])

    def test_vat_that_goes_into_the_cost_is_shown_as_what_will_be_written(self):
        # 12-23：卡上税额 7.00、写进去 0；ERP 一直显示要写的数
        EXPENSED.append("H1")
        self.addCleanup(EXPENSED.clear)
        [row] = G.review(CTX, ["H1"])["rows"]
        self.assertEqual((row["face"]["vat"], row["face"]["subtotal"]), ("0.00", row["face"]["total"]))
        self.assertFalse({"vat", "subtotal"} & set(row["editable"]))

    def test_a_sales_ticket_without_a_declared_direction_shows_the_buyer_as_the_other_party(self):
        # 12-03 测试机 C2：交识别时方向空，销售票复核卡「对方」显示成本公司（卖方）
        fields = self.docs["H1"]["pages"][0]["fields"]
        fields.update(direction="", seller_name="Us", seller_tax=OWN_TAX, buyer_name="Client", buyer_tax="0105536000001")
        [row] = G.review(CTX, ["H1"])["rows"]
        self.assertEqual((row["direction"], row["face"]["party_name"], row["face"]["party_tax"]), ("sales", "Client", "0105536000001"))
        fields.update(seller_tax="", buyer_tax="")                  # 判不出：按这次引导的业务
        self.assertEqual(G.review({**CTX, "business": "sales"}, ["H1"])["rows"][0]["face"]["party_name"], "Client")
        self.assertEqual(G.review(CTX, ["H1"])["rows"][0]["face"]["party_name"], "Us")
        fields.update(seller_tax=OWN_TAX)
        G.edit(CTX, "H1", "party_name", "Client Co")                # 改「对方」写回买方
        self.assertEqual((CALLS["update"][-1][1]["buyer_name"], CALLS["update"][-1][1]["seller_name"]), ("Client Co", "Us"))

    def test_an_edit_goes_back_onto_the_main_page_with_a_change_record(self):
        found = G.edit(CTX, "H1", "party_name", "ISUZU CO")
        self.assertEqual(CALLS["update"][-1][1]["seller_name"], "ISUZU CO")
        self.assertEqual(CALLS["record"][-1][1]["basis"], G.BASIS)
        self.assertEqual(found["face"]["party_name"], "ISUZU CO")
        G.edit(CTX, "H1", "lines.0.qty", "3")
        self.assertEqual(CALLS["update"][-1][1]["items"][0]["qty"], "3")
        self.assertEqual(CALLS["update"][-1][1]["items"][0]["posting_kind"], "stock")  # 别的列不动
        self.assertRaises(Exception, G.edit, CTX, "H1", "notes", "x")  # 契约之外的格

    def test_a_ticket_judged_a_debit_note_can_have_its_type_changed_on_the_card(self):
        """用户 12-22「都能改」：判成借项的票复核卡上多一格「单据类型」，这一张不写；改成税务发票即放开，只改金额不放开。"""
        fields = self.docs["H1"]["pages"][0]["fields"]
        self.assertNotIn("doc_type", G.review(CTX, ["H1"])["rows"][0])  # 普通票的卡不变
        fields.update(document_type="tax_invoice", doc_kind="debit_note")
        [row] = G.review(CTX, ["H1"])["rows"]
        self.assertEqual((row["doc_type"]["value"], row["blocking"]), ("debit_note", ["doc_type"]))
        self.assertEqual(G.edit(CTX, "H1", "total", "900.00")["blocking"], ["doc_type"])
        found = G.edit(CTX, "H1", "doc_type", "tax_invoice")
        self.assertEqual((found["doc_type"]["value"], found["blocking"]), ("tax_invoice", []))
        self.assertEqual(CALLS["update"][-1][1]["document_type_manual"], "tax_invoice")
        (_name, before, after, keys), _kw = CALLS["record"][-1]
        self.assertEqual((before["document_type"], after["document_type"], keys), ("debit_note", "tax_invoice", ["document_type"]))
        self.assertRaises(Exception, G.edit, CTX, "H1", "doc_type", "anything")

    def test_lines_can_be_added_and_removed_on_the_recognized_result(self):
        """P3 共用复核卡加行 / 删行：Cowork 改识别结果同样能用，写回单据主页、记一条改动。"""
        [row] = G.review(CTX, ["H1"])["rows"]
        self.assertIn("lines.add", row["editable"])
        self.assertIn("lines.0.remove", row["editable"])
        found = G.edit(CTX, "H1", "lines.add", "")
        self.assertEqual(CALLS["update"][-1][1]["items"][-1], {"name": "", "qty": "", "price": "", "subtotal": ""})
        self.assertEqual(len(found["face"]["lines"]), 2)
        self.assertTrue(CALLS["record"][-1][1]["items_changed"])
        G.edit(CTX, "H1", "lines.1.description", "Pen")
        found = G.edit(CTX, "H1", "lines.0.remove", "")
        self.assertEqual([item["name"] for item in CALLS["update"][-1][1]["items"]], ["Pen"])
        self.assertEqual([line["description"] for line in found["face"]["lines"]], ["Pen"])
        self.assertRaises(Exception, G.edit, CTX, "H1", "lines.4.remove", "")

    def test_the_printed_unit_is_shown_and_can_be_put_right(self):
        """12-24：复核卡明细带票面单位，能改（同网页复核页）；清空 = 票面没写，记录里不留这一键；改数量不动单位。"""
        [row] = G.review(CTX, ["H1"])["rows"]
        self.assertEqual(row["face"]["lines"][0]["unit"], "")
        self.assertIn("lines.0.unit", row["editable"])
        found = G.edit(CTX, "H1", "lines.0.unit", "ลัง")
        self.assertEqual((found["face"]["lines"][0]["unit"], CALLS["update"][-1][1]["items"][0]["unit"]), ("ลัง", "ลัง"))
        self.assertEqual(G.edit(CTX, "H1", "lines.0.qty", "4")["face"]["lines"][0]["unit"], "ลัง")
        self.assertEqual(G.edit(CTX, "H1", "lines.0.unit", " ")["face"]["lines"][0]["unit"], "")
        self.assertNotIn("unit", CALLS["update"][-1][1]["items"][0])

    def test_a_document_changed_meanwhile_is_not_overwritten(self):
        original = storage.update_pages
        storage.update_pages = lambda name, pages, version: original(name, pages, "1")
        self.assertEqual(G.edit(CTX, "H1", "doc_no", "IV-9"), {"refused": "changed"})

    def test_confirm_uses_the_push_tool_service_inside_the_conversation(self):
        found = G.confirm(CTX, ["H1", "H2"], "guide:RUN1:4")
        self.assertEqual(CALLS["push"], [({"documents": ["H1", "H2"]}, "S1")])
        self.assertEqual([(d["doc_id"], d["status"]) for d in found["docs"]], [("H1", "queued"), ("H2", "held")])
        self.assertIsNone(frappe.local.pearnly_assistant)  # 出来还原

    def test_confirm_pushes_every_agreed_document_in_batches(self):
        # 12-14：引导一次确定超过推送工具一次能推的张数（PUSH_MAX 20），原来只推前 20 张、后面的悄悄留下（结果卡「留下」不带原因）。
        # 同意写的全部按批推出，结果每张都在
        from pearnly_core.assistant import direct_push

        def push(tool_input):
            CALLS["push"].append((tool_input, None))
            return json.dumps({"results": [{"document": name, "status": "queued"} for name in tool_input["documents"]]})

        tools.push_documents = push
        for total, sizes in ((25, [20, 5]), (70, [20, 20, 20, 10]), (20, [20])):
            CALLS["push"].clear()
            ids = [f"H{n}" for n in range(1, total + 1)]
            found = G.confirm(CTX, ids, "guide:RUN1:4")
            self.assertEqual([len(call[0]["documents"]) for call in CALLS["push"]], sizes)
            self.assertTrue(all(len(call[0]["documents"]) <= direct_push.PUSH_MAX for call in CALLS["push"]))
            self.assertEqual([d["doc_id"] for d in found["docs"]], ids)
            self.assertTrue(all(d["status"] == "queued" for d in found["docs"]))

    def test_results_read_the_push_state_and_the_ledger_number_at_once(self):
        found = G.result(CTX, ["H1", "H2", "H3"])
        rows = {row["doc_id"]: row for row in found["rows"]}
        self.assertEqual((rows["H1"]["status"], rows["H1"]["docnum"]), ("entered", "RR0009"))
        self.assertEqual(rows["H1"]["doc_no"], "IV-1")   # 结果行写票面号，不写内部编号（主会话 11-25）
        self.assertEqual((rows["H2"]["status"], rows["H2"]["reason_text"]), ("failed", "why:choice_needed:account"))
        self.assertTrue(rows["H2"]["choose"])   # 推送时停在要人选：引导卡转回出题（车 2，12-18）
        self.assertNotIn("choose", rows["H1"])
        self.assertEqual(rows["H3"]["status"], "failed")
        self.assertNotIn("choose", rows["H3"])
        # MR.ERP 推送时才读到的导入菜单、停在单位要选的同样转回出题（12-24 D-70）
        self.assertTrue(G._needs_choice("ERR_MRERP_MENU_CHOICE_REQUIRED: 2 menus"))
        self.assertTrue(G._needs_choice("[UNIT_CHOICE] the unit of a new item needs a choice"))
        self.assertTrue(G._needs_choice("[SUPPLIER_BRANCH_AMBIGUOUS] the party needs a choice among the records already in MR.ERP"))  # D-104
        self.assertFalse(G._needs_choice("[PERIOD_LOCKED] closed") or G._needs_choice(None))
        self.assertFalse(found["wait"])

    def test_a_document_the_operator_stopped_on_is_failed_not_skipped(self):
        import types
        from unittest import mock

        self.history["H6"] = Row(name="H6", last_push_status="manual", last_push_reason="[OPERATOR_ITEM_MISSING] PN1", last_push_record="")
        feed = types.SimpleNamespace(reason_line=lambda raw, translate: "words:" + raw)
        with mock.patch.dict(sys.modules, {"pearnly_core.express_operator": types.SimpleNamespace(feed=feed),
                                           "pearnly_core.express_operator.feed": feed}):
            row = G.result(CTX, ["H6"])["rows"][0]
        self.assertEqual((row["status"], row["reason_text"]), ("failed", "words:[OPERATOR_ITEM_MISSING] PN1"))

    def test_a_push_waiting_for_computers_that_are_off_says_so_and_does_not_spin(self):
        # 12-04 真机 6：推出去在等电脑、能写的电脑都关着：说「电脑离线」、这一行不转圈，页面不为它重取；电脑在线的照常转圈
        import types
        from unittest import mock

        self.history["H5"] = Row(name="H5", last_push_status="pending", last_push_reason="", last_push_record="")
        card_save = types.SimpleNamespace(_idle_reason=lambda name: "Computer offline")
        stubs = {"pearnly_cowork.push.application": types.SimpleNamespace(card_save=card_save),
                 "pearnly_cowork.push.application.card_save": card_save}
        with mock.patch.dict(sys.modules, stubs):
            found = G.result(CTX, ["H5"])
            self.assertEqual((found["rows"][0]["reason_text"], found["rows"][0]["wait"], found["wait"]),
                             ("Computer offline", False, False))
            card_save._idle_reason = lambda name: ""
            found = G.result(CTX, ["H5"])
        self.assertNotIn("wait", found["rows"][0])
        self.assertTrue(found["wait"])

    def test_a_result_unknown_push_is_its_own_kind_not_failed(self):
        # 结果不明（账本里可能有）单独一类：不算失败、也不算跳过（主会话 11-25，算失败会让人重录）
        rows = {row["doc_id"]: row for row in G.result(CTX, ["H4"])["rows"]}
        self.assertEqual(rows["H4"]["status"], "unconfirmed")


class Rejected(Base):
    """引导卡「拒绝」：单据上单独的「已拒绝」标记（不动识别字段），撤回清掉；推成 / 在推的、看不到的不动。"""

    class Doc(dict):
        __getattr__ = dict.get

        def check_permission(self, ptype):
            if self.get("locked"):
                raise PermissionError(ptype)

    def setUp(self):
        super().setUp()
        self.marks = []
        self.docs = {"H2": self.Doc(name="H2", last_push_status="failed"), "H1": self.Doc(name="H1", last_push_status="success"),
                     "H3": self.Doc(name="H3", locked=True)}
        frappe.db.set_value = lambda doctype, name, field, value, update_modified=True: (self.marks.append((name, field, value)),
                                                                     self.docs[name].__setitem__(field, value))

    def test_only_waiting_documents_are_marked_and_restore_clears_the_mark(self):
        self.assertEqual(G.reject(CTX, ["H2", "H1", "H3", "NOPE"]), {"doc_ids": ["H2"]})
        self.assertEqual(self.marks, [("H2", "guide_rejected", 1)])
        self.assertEqual(G.reject(CTX, ["H2"]), {"doc_ids": []})   # 已标过的不再记一次
        self.assertEqual(G.restore(CTX, ["H2", "H1"]), {"doc_ids": ["H2"]})
        self.assertEqual(self.docs["H2"]["guide_rejected"], 0)


class MenuPermissionTests(unittest.TestCase):
    def test_purchase_and_sales_show_only_to_who_has_document_entry(self):
        # 12-22：两项都没写权限，没勾录入的人菜单上仍看得到
        import importlib.util
        from unittest import mock

        spec = importlib.util.spec_from_file_location("cowork_guides_under_test",
                                                      ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/guides.py")
        guides = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guides)
        asked = []
        scope = types.ModuleType("pearnly_cowork.access.scope")
        scope.allowed = lambda feature, user=None: asked.append((feature, user)) or user == "clerk@x.th"
        access = types.ModuleType("pearnly_cowork.access")
        access.scope = scope
        with mock.patch.dict(sys.modules, {"pearnly_cowork.access": access, "pearnly_cowork.access.scope": scope}):
            self.assertTrue(guides.allowed("clerk@x.th"))
            self.assertFalse(guides.allowed("recon@x.th"))
        self.assertEqual(asked, [("intake", "clerk@x.th"), ("intake", "recon@x.th")])
        self.assertEqual({guide["id"]: guide["allowed"] for guide in guides.GUIDES},
                         {"purchase": "pearnly_cowork.assistant.guides.allowed", "sales": "pearnly_cowork.assistant.guides.allowed"})


if __name__ == "__main__":
    unittest.main()
