"""ERP 采购 / 销售引导的产品函数（``pearnly_erp_portal.express.guide_documents``，documents 出题源点名）：替身走一遍。

断言的是应有状态：
- 交识别：方向按菜单上点的业务（不猜），请求键 = 对话文件编号（同一份不重复识别、不重复收费），带上这段对话；交不进去的回原因；
- 识别到哪：同代录资料区的状态，识别完带出这份文件里每张票（``I:``），还有在读的回 ``wait``；
- 复核：收单记录的识别结果 → 共用复核契约的票面（对方 / 税号 / 分店按方向取，合计按网页同一算法算）；改单号、对方、日期、明细的
  数量 / 单价写回记录；合计、税额、明细金额不让改；已提交的不能改；
- 确定（直写）：在这段对话里提交（排直写带上对话）；有没定的行、付款没点过也没记住的这一张留下、结果行带现成的那句；
  付款按对方记住过的照记住的提交；提交被拒的这一张留下、原因原样，其余照常；
- 结果：提交了的按单据写账状态（已入账带单号 / 在写），没提交的留下带原因。

    python3 tests/test_erp_guide_documents.py
"""
import contextlib
import importlib.util
import json
import sys
import types
import unittest
from unittest import mock
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

frappe = types.ModuleType("frappe")
frappe._ = lambda text: {"Payment not chosen yet": "未选付款方式", "Some lines have no product yet": "有行未定物料"}.get(text, text)
frappe.local = types.SimpleNamespace(pearnly_assistant=None)
frappe.PermissionError, frappe.DoesNotExistError = PermissionError, LookupError
frappe.ValidationError = type("ValidationError", (Exception,), {})
COMMITS = []
frappe.db = types.SimpleNamespace(commit=lambda: COMMITS.append("commit"), rollback=lambda: COMMITS.append("rollback"),
                                  get_value=None)
frappe.clear_messages = lambda: None
frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
frappe.QueryTimeoutError = type("QueryTimeoutError", (Exception,), {})
LOGGED = []
frappe.log_error = lambda title="", **kw: LOGGED.append(title)


def _throw(message, exc=ValueError):
    raise exc(message)


frappe.throw = _throw
sys.modules.setdefault("frappe", frappe)
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


class Record(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def save(self, ignore_permissions=False):
        STATE["saved"].append(json.loads(self["result"]))


STATE = {"saved": []}
RECEIVED, SUBMITTED, SESSIONS = [], [], []
_module("pearnly_erp_portal")
_module("pearnly_erp_portal.express")
_module("pearnly_erp_portal.integrations")
intake = _module("pearnly_erp_portal.integrations.intake", DOCTYPE="ERP LINE Intake", READY="ready", CONFIRMED="confirmed", REJECTED="rejected",
                 recognized=lambda doc: bool(doc.get("source_file_name") or doc.get("file_hash")),
                 supplier_missing=lambda doc, result: doc.get("direction") == "purchase" and not result.get("supplier_name"),
                 FAILED="failed", SOURCE_CC="cc", DIRECTION_CAPABILITY={"purchase": "purchase.write", "sales": "sales.write"})
for _part in ("purchasing", "recognition"):   # 票面合计的判据用真的（纯函数）；从改数到写账载荷见 test_erp_review_card_totals.py
    _module(f"pearnly_erp_portal.{_part}").__path__ = [str(ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal" / _part)]
sys.modules["pearnly_erp_portal"].__path__ = []
sys.modules["pearnly_erp_portal.express"].__path__ = [str(ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express")]
_module("pearnly_erp_portal.access")
CAPABLE = {"purchase.write", "sales.write"}
sys.modules["pearnly_erp_portal.access"].guard = _module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: capability in CAPABLE)
operator = _module("pearnly_erp_portal.express.operator", UNDECIDED_LINES_TEXT="Some lines have no product yet",
                   NO_PAYMENT_TEXT="Payment not chosen yet", NO_WAREHOUSE_TEXT="Choose the warehouse")
_module("pearnly_core.assistant.files", attachment=lambda file_id: (f"{file_id}.pdf", b"%PDF"))
import pearnly_core.assistant as _assistant  # noqa: E402
_assistant.files = sys.modules["pearnly_core.assistant.files"]


@contextlib.contextmanager
def _for_session(session_id):
    SESSIONS.append(session_id)
    yield


_module("pearnly_erp_portal.express.conversation", for_session=_for_session)
KINDS = {"purchase": types.SimpleNamespace(doctype="Purchase Document"), "sales": types.SimpleNamespace(doctype="ERP Sales Document")}
OUTCOMES = {}
_module("pearnly_erp_portal.express.cc_tools", KINDS=KINDS, WITH_OPERATOR="with_operator", _outcome=lambda kind, name: OUTCOMES[name])
# 这家公司接了哪种账本（`express.push.enabled` / `mrerp.push.handles`）：默认接着 Express
LEDGER = {"express": True, "mrerp": False}
LOOKUPS = []
_module("pearnly_erp_portal.express.push", enabled=lambda company: LOOKUPS.append(company) or LEDGER["express"])
_module("pearnly_erp_portal.mrerp")
_module("pearnly_erp_portal.mrerp.push", handles=lambda company: LEDGER["mrerp"])
sys.modules["pearnly_erp_portal.express"].push = sys.modules["pearnly_erp_portal.express.push"]
sys.modules["pearnly_erp_portal.mrerp"].push = sys.modules["pearnly_erp_portal.mrerp.push"]
sys.modules["pearnly_erp_portal.express"].conversation = sys.modules["pearnly_erp_portal.express.conversation"]
sys.modules["pearnly_erp_portal.express"].cc_tools = sys.modules["pearnly_erp_portal.express.cc_tools"]
sys.modules["pearnly_erp_portal.express"].operator = operator
sys.modules["pearnly_erp_portal.integrations"].intake = intake
RELINED = []   # 行选择预选（line_memory.suggest）被叫到的行


def _choices_of(doc):
    value = json.loads(doc.get("line_choices") or "null")
    return value if isinstance(value, dict) and isinstance(value.get("lines"), list) else None


sys.modules["pearnly_erp_portal.integrations"].line_items = _module(
    "pearnly_erp_portal.integrations.line_items", choices_of=_choices_of,
    _party=lambda doc, result: (result.get("supplier_tax_id") or "", result.get("supplier_name") or ""),
    chosen_line=lambda found: {**{key: found.get(key) for key in ("item_type", "product", "decided")}, "new": False},
    _place=lambda doc, value, payload: value.update(warehouse=value.get("warehouse") or "WH-1"))
_module("pearnly_erp_portal.products").__path__ = [str(ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/products")]
_module("pearnly_erp_portal.products.line_memory", suggest=lambda row, **kw: RELINED.append((row["description"], kw["party_name"])) or
        {"item_type": "goods", "product": "PRD-" + row["description"], "decided": False})

# 部门（12-22）：公司的部门清单与提交时会取的那个；默认没有部门
DEPARTMENTS, OFFERED = {}, {}


def _choose(company, value, keep=None):
    if value and value not in DEPARTMENTS and value != keep:
        raise ValueError("This department is not available")
    return value or None


_module("pearnly_erp_portal.masters")
sys.modules["pearnly_erp_portal.masters"].document_department = _module(
    "pearnly_erp_portal.masters.document_department", used=lambda company: bool(DEPARTMENTS), choose=_choose,
    options=lambda company: [{"code": code, "name": name} for code, name in DEPARTMENTS.items()],
    labels=lambda names: {name: "old " + name for name in names if name})
intake.DEPARTMENT = "erp_department"
intake.department_of = lambda doc, result: result.get("erp_department", OFFERED.get(doc.name)) or None

_spec = importlib.util.spec_from_file_location(
    "pearnly_erp_portal.express.guide_documents", ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/guide_documents.py")
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)

CTX = {"session": "S1", "user": "u@x", "business": "purchase", "company": "CO-1", "ledger": "B1", "period": "2026-11",
       "answers": {}, "run": "RUN1", "draft": ""}
RESULT = {"doc_no": "IV-1", "doc_date": "2026-11-01", "supplier_name": "ISUZU", "supplier_tax_id": "0105536000000",
          "supplier_branch_no": "00000", "lines": [{"description": "Paper", "qty": "2", "unit": "รีม", "unit_price": "50"}]}


class Base(unittest.TestCase):
    def setUp(self):
        RECEIVED.clear(), SUBMITTED.clear(), SESSIONS.clear(), COMMITS.clear(), STATE["saved"].clear(), OUTCOMES.clear(), RELINED.clear()
        LEDGER.update(express=True, mrerp=False), LOOKUPS.clear()
        frappe.session = types.SimpleNamespace(user="u@x")
        frappe.get_all = self.get_all
        self.records = {"LI-1": Record(name="LI-1", status="ready", direction="purchase", company="CO-1", modified="t1",
                                       source="cc", sent_by="u@x",
                                       result=json.dumps(RESULT), purchase=None, sales_document=None,
                                       line_choices=json.dumps({"lines": [{"decided": True}], "payment_decided": True}))}
        self.settled = True
        frappe.db.get_value = self.get_value
        frappe.get_doc = lambda doctype, name: self.records[name]
        intake._owned = lambda name, lock=False: self.records[name]
        intake.totals = lambda doc, result: {"subtotal": "100.00", "vat_amount": "7.00", "grand_total": "107.00"}
        intake.receive_chat = self.receive
        intake.submit_chat = self.submit
        operator._intake = lambda company, doc_id: self.records.get(doc_id.partition(":")[2]) if company == "CO-1" else None
        operator.settle_payment = lambda company, name, record=None: self.settled
        self.remembered = ""
        operator.remembered_payment = lambda company, record: self.remembered
        self.no_warehouse = False
        operator._warehouse_missing = lambda company, chosen: self.no_warehouse
        operator.unit_left = lambda company, doc: doc.name in self.unit_open   # 单位还没定的那几张
        self.unit_open = set()
        operator.uploads = lambda company, period, batches: {
            "LI-1": {"state": "done", "code": "", "documents": [{"doc_id": "I:LI-1"}, {"doc_id": "I:LI-2"}]},
            "LI-3": {"state": "reading", "code": ""}}

    def get_all(self, doctype, filters=None, fields=None, limit_page_length=None, **kw):
        names = set(filters["name"][1])
        if "source" not in filters:  # 结果行按单据类型取单号（`guide_documents._numbers`）
            return [row for row in self.records.values() if row.name in names]
        return [row for row in self.records.values() if row.name in names and row.source == filters["source"]
                and row.sent_by == filters["sent_by"] and row.company == filters["company"]]

    def get_value(self, doctype, name, fields=None, as_dict=False, **kw):
        row = self.records[name]
        if isinstance(fields, list):
            return Record({key: row.get(key) for key in fields})
        return row.get(fields)

    def receive(self, **kwargs):
        RECEIVED.append(kwargs)
        return {"name": "LI-9", "status": "failed", "reason": "queue_busy"} if kwargs["request_key"] == "BAD" else \
            {"name": f"LI-{len(RECEIVED)}", "status": "queued"}

    def submit(self, name):
        if name == "LI-BAD":
            raise frappe.ValidationError("Supplier is required")
        SUBMITTED.append((name, list(SESSIONS)))
        return {"name": "PO-7"}


class Intake(Base):
    def test_the_direction_is_the_business_and_the_file_id_is_the_request_key(self):
        found = G.intake(CTX, ["F1", "F1", "BAD"])
        self.assertEqual(found, {"batches": ["LI-1"], "refused": {"BAD": "queue_busy"}})
        self.assertEqual([(r["direction"], r["request_key"], r["session_id"], r["company"]) for r in RECEIVED],
                         [("purchase", "F1", "S1", "CO-1"), ("purchase", "BAD", "S1", "CO-1")])
        self.assertRaises(ValueError, G.intake, {**CTX, "business": "collection"}, ["F1"])
        RECEIVED.clear()
        G.intake({**CTX, "guessed": True}, ["F2"])   # 输入框交票没点业务：不定方向，ERP 先按采购读、卖方是本公司改读销售
        self.assertEqual(RECEIVED[0]["direction"], "")

    def test_a_file_that_cannot_be_stored_is_refused_with_its_reason_and_the_rest_go_on(self):
        # 12-03 窗口 5：坏 PDF 存原件时被 Frappe 文件检查读坏，原来整次交文件 500
        saved = self.receive

        def receive(**kwargs):
            if kwargs["request_key"] == "BROKEN":
                raise frappe.ValidationError("This file cannot be read")
            return saved(**kwargs)

        from pearnly_erp_portal.integrations import intake
        intake.receive_chat = receive
        try:
            found = G.intake(CTX, ["BROKEN", "F1"])
        finally:
            intake.receive_chat = self.receive
        self.assertEqual(found["refused"], {"BROKEN": "This file cannot be read"})
        self.assertEqual(len(found["batches"]), 1)

    def test_uploads_bring_the_tickets_of_each_file_and_wait_while_reading(self):
        found = G.uploads(CTX, ["LI-1", "LI-3", "LI-X"])
        self.assertEqual(found["doc_ids"], ["I:LI-1", "I:LI-2"])
        self.assertTrue(found["wait"])
        self.assertEqual([f["state"] for f in found["files"]], ["done", "reading", "failed"])
        self.assertEqual(found["files"][0].get("documents"), 2)   # 识别出几张票（引导卡那一行按张数说，不按份数）

    def test_a_file_that_was_not_read_says_the_records_reason(self):
        # 12-03 窗口 5 拼车：空白页 PDF 识别不成，收单记录写着「该文件不是采购或销售单据」，卡上原来只剩「失败」
        operator.uploads = lambda company, period, batches: {
            "LI-5": {"state": "failed", "code": "not_document", "message": "该文件不是采购或销售单据"}}
        [line] = G.uploads(CTX, ["LI-5"])["files"]
        self.assertEqual((line["state"], line["reason"], line["reason_text"]), ("failed", "not_document", "该文件不是采购或销售单据"))


class Review(Base):
    def test_the_face_comes_from_the_recognized_result_with_web_totals(self):
        [row] = G.review(CTX, ["I:LI-1", "I:NOPE"])["rows"]
        face = row["face"]
        self.assertEqual((face["party_name"], face["party_tax"], face["date"], face["total"]), ("ISUZU", "0105536000000",
                                                                                            "2026-11-01", "107.00"))
        self.assertEqual(face["lines"][0]["amount"], "100")
        self.assertEqual((face["lines"][0]["unit"], "lines.0.unit" in row["editable"]), ("รีม", False))   # 票面单位只看（12-24）
        self.assertEqual(G.edit(CTX, "I:LI-1", "lines.0.unit", "ลัง"), {"refused": "computed"})
        self.assertEqual(row["blocking"], [])
        self.assertIn("doc_no", row["editable"])
        self.assertIn("lines.0.qty", row["editable"])
        self.assertNotIn("total", row["editable"])  # 合计按网页算法算，页面画成只读
        self.assertNotIn("lines.0.amount", row["editable"])

    def test_a_name_typed_after_walk_in_was_chosen_counts(self):
        """先答了散客 / 现金客户（采购：一般供应商），再在卡上写对方名称或税号：原来入账时照旧换成散客，写的不起作用（12-29）。"""
        flow = _module("pearnly_erp_portal.integrations.line_flow", FALLBACK="@any", FROM_DOCUMENT="@doc")
        walk_in = _module("pearnly_erp_portal.express.walk_in", cash_customer=lambda party: {"customer_name": "เงินสด"} if party == "CUS-CASH" else None)
        sys.modules["pearnly_erp_portal.integrations"].line_flow, sys.modules["pearnly_erp_portal.express"].walk_in = flow, walk_in
        doc = self.records["LI-1"]
        for direction, party, field, value, after in (
                ("sales", "@any", "party_name", "ABC", "@doc"), ("sales", "CUS-CASH", "party_name", "ABC", "@doc"),
                ("sales", "CUS-CASH", "party_tax", "0105536000001", "@doc"), ("sales", "CUS-REAL", "party_name", "ABC", "CUS-REAL"),
                ("sales", "CUS-CASH", "party_name", "", "CUS-CASH"), ("sales", "CUS-CASH", "doc_no", "IV-2", "CUS-CASH"),
                ("purchase", "@any", "party_name", "ABC", "@doc"), ("purchase", "SUP-1", "party_name", "ABC", "SUP-1")):
            with self.subTest(direction=direction, party=party, field=field, value=value):
                doc.update(direction=direction, party=party, result=json.dumps(RESULT))
                G.edit(CTX, "I:LI-1", field, value)
                self.assertEqual(doc.party, after)

    def test_edits_go_back_onto_the_record_and_computed_cells_do_not_change(self):
        G.edit(CTX, "I:LI-1", "doc_no", "IV-9")
        G.edit(CTX, "I:LI-1", "lines.0.qty", "3")
        self.assertEqual((STATE["saved"][-1]["doc_no"], STATE["saved"][-1]["lines"][0]["qty"]), ("IV-9", "3"))
        self.assertEqual(G.edit(CTX, "I:LI-1", "total", "1"), {"refused": G.COMPUTED})
        self.assertEqual(G.edit(CTX, "I:LI-1", "lines.0.amount", "1"), {"refused": G.COMPUTED})
        # 12-04 真机 E9：数量 / 单价不是数字不存、回「金额无效」（存进去取卡和确定都会出错）；说明照存
        saved = len(STATE["saved"])
        self.assertEqual(G.edit(CTX, "I:LI-1", "lines.0.qty", "abc"), {"refused": G.AMOUNT_INVALID})
        self.assertEqual(G.edit(CTX, "I:LI-1", "lines.0.unit_price", "1,2x"), {"refused": G.AMOUNT_INVALID})
        self.assertEqual(len(STATE["saved"]), saved)
        G.edit(CTX, "I:LI-1", "lines.0.qty", "2.5")
        self.assertEqual(STATE["saved"][-1]["lines"][0]["qty"], "2.5")
        self.records["LI-1"].status = "confirmed"
        self.assertEqual(G.edit(CTX, "I:LI-1", "doc_no", "x"), {"refused": G.NOT_AVAILABLE})
        self.assertRaises(PermissionError, G.edit, CTX, "I:NOPE", "doc_no", "x")


    def test_the_department_is_a_choice_on_every_document_and_absent_when_the_company_has_none(self):
        """12-22：公司有部门才出这一格；没动过的显示提交时会取的那个，改了写回记录，清空就是不记；别家的拒。"""
        found = G.review(CTX, ["I:LI-1"])
        self.assertNotIn("choices", found)
        self.assertNotIn("department", found["rows"][0]["face"])
        self.addCleanup(DEPARTMENTS.clear)
        self.addCleanup(OFFERED.clear)
        DEPARTMENTS.update(D1="01 · ขาย", D2="02 · คลัง")
        OFFERED["LI-1"] = "D1"
        found = G.review(CTX, ["I:LI-1"])
        self.assertEqual(found["rows"][0]["face"]["department"], "D1")
        self.assertIn("department", found["rows"][0]["editable"])
        self.assertEqual([row["code"] for row in found["choices"]["department"]["options"]], ["", "D1", "D2"])
        self.assertEqual(G.edit(CTX, "I:LI-1", "department", "D2")["face"]["department"], "D2")
        self.assertEqual(STATE["saved"][-1]["erp_department"], "D2")
        self.assertEqual(G.edit(CTX, "I:LI-1", "department", "")["face"]["department"], "", "清空 = 不记，不再取建议的")
        self.assertRaises(ValueError, G.edit, CTX, "I:LI-1", "department", "D9")

    def test_a_number_the_web_algorithm_cannot_compute_is_not_stored(self):
        # 12-14 拼车补验 P1：数量改成 0 存进票，之后取卡、确定、改都「值无效」，卡刷新后整张消失、改不回。网页同一算法算不出的不存
        from decimal import Decimal
        intake.totals = lambda doc, result: {} if any(Decimal(str(line.get("qty") or 0)) <= 0 for line in result["lines"]) \
            else {"grand_total": "107.00"}
        saved = len(STATE["saved"])
        self.assertEqual(G.edit(CTX, "I:LI-1", "lines.0.qty", "0"), {"refused": G.AMOUNT_INVALID})
        self.assertEqual(G.edit(CTX, "I:LI-1", "lines.0.qty", "-1"), {"refused": G.AMOUNT_INVALID})
        self.assertEqual(len(STATE["saved"]), saved)
        G.edit(CTX, "I:LI-1", "lines.0.qty", "4")
        self.assertEqual(STATE["saved"][-1]["lines"][0]["qty"], "4")
        # 原来就算不出的（以前存进去的坏票）照样能改：改成算得出的数存下，改不好也不拦着
        self.records["LI-1"].result = json.dumps({**json.loads(self.records["LI-1"].result), "lines": [
            {"description": "Pen", "qty": "0", "unit_price": "100"}]})
        G.edit(CTX, "I:LI-1", "lines.0.qty", "3")
        self.assertEqual(STATE["saved"][-1]["lines"][0]["qty"], "3")

    def test_a_manual_ticket_without_a_party_or_a_named_line_does_not_go_on(self):
        record = self.records["LI-1"]
        record.result = json.dumps({"doc_no": "IV-1", "doc_date": "2026-11-01", "lines": []})
        self.assertEqual(G.review(CTX, ["I:LI-1"])["rows"][0]["blocking"], ["party_name", "lines"])   # 手工新建：没有文件
        record.source_file_name = "F-1"   # 识别来的：没有明细照旧，缺供应商提交不了、同样标出来（D-134）
        record.result = json.dumps({**json.loads(record.result), "printed": {"total": 107}})
        self.assertEqual(G.review(CTX, ["I:LI-1"])["rows"][0]["blocking"], ["party_name"])
        record.result = json.dumps({**json.loads(record.result), "supplier_name": "Acme"})
        self.assertEqual(G.review(CTX, ["I:LI-1"])["rows"][0]["blocking"], [])

    def test_lines_can_be_added_and_removed_and_each_line_choice_follows(self):
        [row] = G.review(CTX, ["I:LI-1"])["rows"]
        self.assertIn("lines.add", row["editable"])
        self.assertIn("lines.0.remove", row["editable"])
        record = self.records["LI-1"]
        G.edit(CTX, "I:LI-1", "lines.add", "")
        self.assertEqual(STATE["saved"][-1]["lines"][-1], {"description": "", "qty": "1", "unit_price": "0"})   # 网页新明细默认
        # 判定卡的行题跟着明细：加的行还没名称，不选不问（同识别时没名称的行）
        self.assertEqual(json.loads(record.line_choices)["lines"], [{"decided": True}, None])
        G.edit(CTX, "I:LI-1", "lines.1.description", "Pen")
        chosen = json.loads(record.line_choices)
        self.assertEqual(chosen["lines"][1], {"item_type": "goods", "product": "PRD-Pen", "decided": False, "new": False})
        self.assertEqual((RELINED, chosen["warehouse"]), ([("Pen", "ISUZU")], "WH-1"))   # 同识别时的预选与预填仓
        G.edit(CTX, "I:LI-1", "lines.1.description", "Pencil")        # 已选过的不重选
        self.assertEqual(len(RELINED), 1)
        G.edit(CTX, "I:LI-1", "lines.0.remove", "")
        self.assertEqual([line["description"] for line in STATE["saved"][-1]["lines"]], ["Pencil"])
        self.assertEqual([line["product"] for line in json.loads(record.line_choices)["lines"]], ["PRD-Pen"])
        self.assertRaises(ValueError, G.edit, CTX, "I:LI-1", "lines.5.remove", "")
        record.line_choices = None                                     # 改版前识别的票没存选择：不动
        G.edit(CTX, "I:LI-1", "lines.add", "")
        self.assertIsNone(record.line_choices)


class RejectRestore(Base):
    """引导卡「拒绝」：还等着提交的收单记录标 rejected（不删源文件），撤回回 ready（识别结果都在，不重识别）；已提交的、别人的不动。"""

    def setUp(self):
        super().setUp()
        operator._submitted = lambda row: ("Purchase", row.purchase) if row.purchase else None
        self.records["LI-2"] = Record(self.records["LI-1"], name="LI-2", purchase="PO-1", status="ready")

    def test_ready_records_are_rejected_and_restored_and_submitted_ones_are_left(self):
        self.assertEqual(G.reject(CTX, ["I:LI-1", "I:LI-2", "I:NOPE", "D:X"]), {"doc_ids": ["I:LI-1"]})
        self.assertEqual((self.records["LI-1"].status, self.records["LI-2"].status), ("rejected", "ready"))
        self.assertEqual(G.reject(CTX, ["I:LI-1"]), {"doc_ids": []})   # 已拒绝的不再算一次
        self.assertEqual(G.restore(CTX, ["I:LI-1"]), {"doc_ids": ["I:LI-1"]})
        self.assertEqual(self.records["LI-1"].status, "ready")
        self.assertEqual(json.loads(self.records["LI-1"].result), RESULT)   # 识别结果原样

    def test_another_companys_record_is_not_touched(self):
        self.assertEqual(G.reject({**CTX, "company": "CO-2"}, ["I:LI-1"]), {"doc_ids": []})
        self.assertEqual(self.records["LI-1"].status, "ready")


class Confirm(Base):
    def test_submitted_inside_the_conversation_one_by_one(self):
        found = G.confirm(CTX, ["I:LI-1"], "guide:RUN1:5")
        self.assertEqual(found["docs"], [{"doc_id": "I:LI-1", "status": "queued", "document": "PO-7"}])
        self.assertEqual(SUBMITTED, [("LI-1", ["S1"])])  # 提交时带着这段对话（排直写按它写）

    def test_a_ticket_already_in_erp_is_pushed_again_instead_of_only_reported_as_a_duplicate(self):
        """12-24 D-70：写入时停在要人选、答完再确定：不再建单，把那一张 ERP 单照对话推送重新交去写（原来只回「已有这张」，一直停着）。"""
        pushed = []
        tools = sys.modules["pearnly_erp_portal.express.cc_tools"]
        for status, wanted in (("sent", "queued"), ("needs_choice", "held")):
            pushed.clear()
            with mock.patch.object(intake, "submit_chat", lambda name: {"name": "PO-7", "duplicate": True}), mock.patch.object(
                    tools, "_push_one", lambda document, given: pushed.append(document) or {"status": status}, create=True):  # noqa: B023
                [row] = G.confirm(CTX, ["I:LI-1"], "guide:RUN1:9")["docs"]
            self.assertEqual((pushed, row["doc_id"], row["status"], row["document"]), (["P:PO-7"], "I:LI-1", wanted, "PO-7"))

    def test_a_ticket_already_in_erp_is_still_listed_for_review_and_cannot_be_edited_there(self):
        """D-70：答完停下的题回到复核，这一张要列着（原来不列，写入键一直灰）；票面照 ERP 单据，卡上不改。"""
        self.records["LI-1"].update(status="confirmed", purchase="PO-7")
        asked = []
        with mock.patch.object(G, "_document_row", lambda doc_id: asked.append(doc_id) or ("kind", "doc")), \
                mock.patch.object(G, "_document_review", lambda doc_id, kind, doc: {"doc_id": doc_id, "face": {}, "editable": []}):
            found = G.review(CTX, ["I:LI-1"])
        # 行照真的 `_document_review` 带着票面（``face``）：复核卡要从它看这张记的部门
        self.assertEqual((asked, found["rows"]), (["P:PO-7"], [{"doc_id": "I:LI-1", "face": {}, "editable": []}]))

    def test_a_payment_nobody_clicked_holds_that_ticket_with_the_existing_words(self):
        self.settled = False
        self.records["LI-1"].line_choices = json.dumps({"lines": [{"decided": True}]})
        [row] = G.confirm(CTX, ["I:LI-1"], "guide:RUN1:5")["docs"]
        self.assertEqual((row["status"], row["reason"], row["reason_text"]), ("held", G.PAYMENT_UNDECIDED, "未选付款方式"))
        self.assertEqual(SUBMITTED, [])
        [row] = G.result(CTX, ["I:LI-1"])["rows"]
        self.assertEqual((row["status"], row["reason_text"]), ("held", "未选付款方式"))  # 结果行可见

    def test_a_ticket_whose_unit_is_open_is_not_submitted_and_its_row_asks_for_a_choice(self):
        # D-106：同一批前一张刚建出的物料，单位和这张写的不一样：不拿去撞「单位未定义」，卡片转回出题
        self.unit_open = {"LI-1"}
        self.records["LI-1"].line_choices = json.dumps({"lines": [{"decided": True}], "payment_decided": True})
        [row] = G.confirm(CTX, ["I:LI-1"], "guide:RUN1:5")["docs"]
        self.assertEqual((row["status"], row["reason"], SUBMITTED), ("held", G.UNIT_UNDECIDED, []))
        [row] = G.result(CTX, ["I:LI-1"])["rows"]
        self.assertEqual((row["status"], row.get("choose")), ("held", True))

    def test_a_refused_submission_with_a_remembered_payment_is_not_reported_as_payment_not_chosen(self):
        # 12-14 线上实测 A：对方付款记住了（提交前写回记录），提交被网页同一个入账函数拒了、整张回滚（付款写回一起回滚）。
        # 结果行按记录现状重推原因时，记住的付款同提交前一样算已定，不再误报「未选付款方式」（真正的原因由引擎按确定时那句给）
        self.records["LI-BAD"] = Record({**self.records["LI-1"], "name": "LI-BAD",
                                         "line_choices": json.dumps({"lines": [{"decided": True}]})})
        self.remembered = "cash"
        [row] = G.confirm(CTX, ["I:LI-BAD"], "guide:RUN1:5")["docs"]
        self.assertEqual((row["status"], row["reason_text"]), ("failed", "Supplier is required"))
        [row] = G.result(CTX, ["I:LI-BAD"])["rows"]
        self.assertEqual(row["status"], "held")
        self.assertNotIn("reason_text", row)
        self.remembered = ""   # 没记住、也没点过：结果行照旧说「未选付款方式」
        [row] = G.result(CTX, ["I:LI-BAD"])["rows"]
        self.assertEqual(row["reason_text"], "未选付款方式")

    def test_a_stock_line_with_no_warehouse_is_held_not_written_to_the_main_one(self):
        # 12-05 真机 HP691205-009：多仓公司新物料、卡上没问仓，提交后按主仓写了。没仓留下等人选
        self.no_warehouse = True
        self.records["LI-1"].line_choices = json.dumps({"lines": [{"decided": True, "item_type": "goods"}]})
        [row] = G.confirm(CTX, ["I:LI-1"], "guide:RUN1:5")["docs"]
        self.assertEqual((row["status"], row["reason"]), ("held", G.WAREHOUSE_UNDECIDED))
        self.assertEqual(SUBMITTED, [])

    def test_an_undecided_line_and_a_refused_submission_hold_only_that_ticket(self):
        self.records["LI-2"] = Record({**self.records["LI-1"], "name": "LI-2",
                                       "line_choices": json.dumps({"lines": [{"decided": False}], "payment_decided": True})})
        self.records["LI-BAD"] = Record({**self.records["LI-1"], "name": "LI-BAD"})
        docs = {row["doc_id"]: row for row in G.confirm(CTX, ["I:LI-2", "I:LI-BAD", "I:LI-1"], "guide:RUN1:5")["docs"]}
        self.assertEqual((docs["I:LI-2"]["reason"], docs["I:LI-2"]["reason_text"]), (G.UNDECIDED_LINES, "有行未定物料"))
        self.assertEqual((docs["I:LI-BAD"]["status"], docs["I:LI-BAD"]["reason_text"]), ("failed", "Supplier is required"))
        self.assertEqual(docs["I:LI-1"]["status"], "queued")
        self.assertIn("rollback", COMMITS)


    def _failing(self, *errors):
        """LI-2 前几次提交抛这几个错，之后照常；LI-1 照常。"""
        self.records["LI-2"] = Record({**self.records["LI-1"], "name": "LI-2"})
        left, submit = list(errors), self.submit

        def failing(name):
            if name == "LI-2" and left:
                raise left.pop(0)
            return submit(name)

        intake.submit_chat = failing
        LOGGED.clear()

    def test_a_database_conflict_on_one_ticket_is_tried_again(self):
        self._failing(frappe.QueryDeadlockError(1213, "Deadlock found"))
        with mock.patch("time.sleep"):
            docs = G.confirm(CTX, ["I:LI-1", "I:LI-2"], "guide:RUN1:5")["docs"]
        self.assertEqual([row["status"] for row in docs], ["queued", "queued"])
        self.assertEqual([name for name, _session in SUBMITTED], ["LI-1", "LI-2"])

    def test_a_ticket_that_keeps_failing_does_not_hide_the_one_already_entered(self):
        """12-23 实验栈：第 2 张撞死锁，整张卡写「处理出错」，看不出第 1 张已经入账。"""
        for errors, said in (([frappe.QueryDeadlockError(1213, "Deadlock found")] * 9, "Please try again later"),
                             ([RuntimeError("list index out of range")], "")):
            SUBMITTED.clear()
            self._failing(*errors)
            with mock.patch("time.sleep"), mock.patch.object(frappe, "throw", lambda message: _throw(message, frappe.ValidationError)):
                first, second = G.confirm(CTX, ["I:LI-1", "I:LI-2"], "guide:RUN1:5")["docs"]
            self.assertEqual((first["status"], second["status"], second["doc_id"]), ("queued", "failed", "I:LI-2"))
            self.assertEqual(second["reason_text"], said)       # 程序自己的报错原文不上卡
            self.assertEqual(LOGGED, [] if said else ["ERP guide submit failed"])

    def test_waiting_for_a_lock_with_nothing_entered_yet_goes_back_to_the_confirm_step(self):
        self._failing(*[frappe.QueryTimeoutError(1205, "Lock wait timeout")] * 9)
        with mock.patch("time.sleep"), mock.patch.object(frappe, "throw", lambda message: _throw(message, frappe.ValidationError)):
            self.assertRaises(frappe.ValidationError, G.confirm, CTX, ["I:LI-2"], "guide:RUN1:5")
            self.assertEqual(SUBMITTED, [])


class Result(Base):
    def test_submitted_tickets_report_the_ledger_state(self):
        self.records["LI-1"].update(status="confirmed", purchase="PO-7")
        OUTCOMES["PO-7"] = {"status": "entered", "docnum": "RR0001"}
        [row] = G.result(CTX, ["I:LI-1"])["rows"]
        self.assertEqual((row["status"], row["docnum"], row["document"]), ("entered", "RR0001", "PO-7"))
        OUTCOMES["PO-7"] = {"status": "queued"}
        found = G.result(CTX, ["I:LI-1"])
        self.assertEqual((found["rows"][0]["status"], found["wait"]), ("queued", True))
        OUTCOMES["PO-7"] = {"status": "needs_choice", "reason": "写入前要选"}
        held = G.result(CTX, ["I:LI-1"])["rows"][0]
        self.assertEqual((held["status"], held["choose"]), ("held", True))  # 后台准备停在要选：引导卡转回出题（车 2，12-18）
        # 12-04 真机 6：排队中而能写的电脑都关着（`cc_tools._outcome` 带 note / person）：这一行说原因、不转圈，页面不为它重取
        OUTCOMES["PO-7"] = {"status": "queued", "cc_desktop_online": False, "note": "Computer offline", "person": True}
        found = G.result(CTX, ["I:LI-1"])
        row = found["rows"][0]
        self.assertEqual((row["status"], row["reason_text"], row["wait"], found["wait"]),
                         ("queued", "Computer offline", False, False))

    def test_a_ticket_the_operator_stopped_on_is_failed_with_its_reason_not_skipped(self):
        # 12-20 真机：代录停下，结果卡写「单据在代录中 · 已跳过」；重试写成后同一张卡重取，按写账现状变「成功 + 单号」
        self.records["LI-1"].update(status="confirmed", purchase="PO-7")
        self.records["PO-7"] = Record(name="PO-7", ledger_reason="[OPERATOR_WAREHOUSE_MISSING] 77")
        OUTCOMES["PO-7"] = {"status": "with_operator", "reason": "In an Express proxy entry"}
        feed = types.SimpleNamespace(reason_line=lambda raw, translate: "words:" + raw)
        with mock.patch.dict(sys.modules, {"pearnly_core.express_operator": types.SimpleNamespace(feed=feed),
                                           "pearnly_core.express_operator.feed": feed}):
            row = G.result(CTX, ["I:LI-1"])["rows"][0]
        self.assertEqual((row["status"], row["reason_text"]), ("failed", "words:[OPERATOR_WAREHOUSE_MISSING] 77"))
        OUTCOMES["PO-7"] = {"status": "entered", "docnum": "IV0000586"}
        row = G.result(CTX, ["I:LI-1"])["rows"][0]
        self.assertEqual((row["status"], row["docnum"]), ("entered", "IV0000586"))

    def test_a_company_without_any_ledger_is_done_once_the_ticket_is_in_erp(self):
        """主会话 11-24 定：没接任何账本的公司，直写对话里 CC 收单判可写（判定 `precheck.check`，test_operator_intake 守），确定后
        只存进 ERP（同 LINE），不排写账；结果卡这一张是办完了（ERP 单号），不是按写账状态判成的「未完成 · not_for_express」。"""
        self.records["LI-1"].update(status="confirmed", purchase="PO-7")
        self.records["PO-7"] = Record(name="PO-7", ledger_state="", system_no="PE-0007")
        LEDGER.update(express=False, mrerp=False)
        found = G.result(CTX, ["I:LI-1", "I:LI-1"])
        self.assertEqual([(row["status"], row.get("docnum"), row["document"]) for row in found["rows"]],
                         [("entered", "PE-0007", "PO-7")])
        self.assertFalse(found["wait"])
        self.assertEqual(LOOKUPS, ["CO-1"])  # 一次结果按公司只判一次
        # 确定：照网页同一个入账函数提交（提交里接了账本才排写账），这张不因为没账本被留下
        self.records["LI-1"].update(status="ready", purchase=None)
        self.assertEqual([doc["status"] for doc in G.confirm(CTX, ["I:LI-1"], "guide:RUN1:1")["docs"]], ["queued"])
        self.assertEqual([name for name, _ in SUBMITTED], ["LI-1"])
        # 接着 Express 的、账本是 MR.ERP 的照写账状态判（不会因为 ledger_state 还空就说办完）
        self.records["LI-1"].update(status="confirmed", purchase="PO-7")
        OUTCOMES["PO-7"] = {"status": "queued"}
        for express, mrerp in ((True, False), (False, True)):
            LEDGER.update(express=express, mrerp=mrerp)
            self.assertEqual(G.result(CTX, ["I:LI-1"])["rows"][0]["status"], "queued", (express, mrerp))


class MenuPermissionTests(unittest.TestCase):
    """12-22 真机：只有采购权限的人菜单上仍有「销售」，交了文件才说没有权限。两项各看各的开单权。"""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("cc_guides_under_test",
                                                      ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/cc_guides.py")
        self.guides = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.guides)
        kept = set(CAPABLE)
        self.addCleanup(lambda: (CAPABLE.clear(), CAPABLE.update(kept)))

    def seen(self, user, *capable):
        CAPABLE.clear()
        CAPABLE.update(capable)
        # 只办交来的单的（``handed``）不上菜单（`registry.menu`，由 tests/test_cc_guide_registry.py 守）
        return [guide["id"] for guide in self.guides.GUIDES if not guide.get("handed")
                and getattr(self.guides, guide["allowed"].rpartition(".")[2])(user)]

    def test_each_business_shows_only_to_who_may_enter_it(self):
        self.assertEqual(self.seen("a@x.th", "purchase.write"), ["purchase"])
        self.assertEqual(self.seen("a@x.th", "sales.write"), ["sales"])
        self.assertEqual(self.seen("a@x.th", "purchase.write", "sales.write"), ["purchase", "sales"])
        self.assertEqual(self.seen("a@x.th", "purchase.read", "sales.read"), [])  # 只能看不能录的
        self.assertEqual(self.seen("Guest", "purchase.write"), [])
        self.assertEqual(self.seen("", "purchase.write"), [])


if __name__ == "__main__":
    unittest.main()
