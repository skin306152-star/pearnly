"""ERP 待处理的引导式（总表 ERP-D-PD，`express.cc_guide_pending` 声明 + `express.guide_pending` 产品函数）：共用引擎真实现走一遍。

断言的是应有状态：有任一种写账本单据开单权的人才见「待处理」；清单按本对话公司、五种单都列（12-22，码 P: / S: / D: / T: / C:）、
没有开单权的不列、能搜索；确定后把那张单交给单据引导（业务按单据类型），从判定卡接着走；单据源核不过退回选单那一步。

    python3 tests/test_erp_pending_guide.py
"""
import datetime
import importlib
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

HOOKS, LOGGED = {}, []
frappe = types.ModuleType("frappe")
frappe._ = lambda text: text
frappe.get_hooks = lambda name: HOOKS.get(name, [])


def _get_attr(path):
    module, _dot, attr = path.rpartition(".")
    return getattr(importlib.import_module(module), attr)


frappe.get_attr = _get_attr
frappe.log_error = lambda title="", message="": LOGGED.append(title)
frappe.session = types.SimpleNamespace(user="a@x")
frappe.local = types.SimpleNamespace(site="s1")
frappe.DoesNotExistError = LookupError
frappe.PermissionError = PermissionError
frappe.ValidationError = ValueError
frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
frappe.clear_messages = lambda: None


def _throw(message, exc=ValueError):
    raise exc(message)


frappe.throw = _throw
STATE = {}
frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda: STATE["rollbacks"].append(1))
frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, now_datetime=lambda: datetime.datetime(2026, 11, 16, 10, 5))  # 放太久失效（run._idle）：同测试里的时钟
frappe.publish_realtime = lambda *args, **kwargs: None
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


_module("pearnly_core.assistant.contracts", REALTIME_EVENT="pearnly_assistant_event")
_module("pearnly_core.assistant.write_plan", _iso=lambda moment: moment.isoformat() + "Z")





ITEMS = [{"doctype": "Purchase Document", "document": "PD-1", "invoice_no": "IV1", "counterparty": "Seller A",
          "reason_label": "Choose a value", "amount": "1,070.00", "date": "2026-11-02", "company": "CO-1"},
         {"doctype": "ERP Sales Document", "document": "SD-2", "invoice_no": "IV2", "counterparty": "Buyer B",
          "reason_label": "Result unknown", "amount": "500.00", "date": "2026-11-03", "company": "CO-1"},
         {"doctype": "ERP Stock Entry", "document": "SE-3", "invoice_no": "", "counterparty": "", "reason_label": "x",
          "amount": "", "date": "", "company": "CO-1"}]


def _pending(company=None, limit=None, search=None):
    STATE["asked"].append((company, search))
    rows = [dict(row) for row in ITEMS if (not search or search.casefold() in f"{row['invoice_no']} {row['counterparty']}".casefold())]
    return {"items": rows, "count": len(rows)}


_module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: STATE["write"],
        require=lambda capability: STATE["required"].append(capability))
_module("pearnly_erp_portal.integrations.intake", DIRECTION_CAPABILITY={"purchase": "purchase.write", "sales": "sales.write"})
PREFIXES = {"Purchase Document": "P", "ERP Sales Document": "S", "ERP Stock Entry": "T"}
_module("pearnly_erp_portal.express.pending", pending=_pending,
        writable=lambda user=None: STATE["writable"] if STATE["write"] else (),
        precheck_id=lambda doctype, name: f"{PREFIXES[doctype]}:{name}",
        guide_of=lambda doc: {"P": "purchase", "S": "sales", "T": "posted"}.get(str(doc).partition(":")[0], ""),
        listed=lambda companies=None, search=None: _pending((companies or [None])[0], None, search)["items"])
_module("pearnly_erp_portal.express.guide_documents",
        direction_of=lambda doc: {"P": "purchase", "S": "sales"}.get(str(doc).partition(":")[0]))


# ── 单据维护（documents）用到的网页函数：列表查询、导出工作簿、删草稿、对话文件、本对话公司 ──
import contextlib  # noqa: E402

DOCS = {"purchase": [{"name": "PD-1", "doc_no": "IV1", "supplier_name": "Seller A", "doc_date": "2026-11-02", "grand_total": 1070,
                      "status": "draft", "company": "CO-1"},
                     {"name": "PD-4", "doc_no": "IV4", "supplier_name": "Seller D", "doc_date": "2026-11-20", "grand_total": 30,
                      "status": "submitted", "company": "CO-1"},
                     {"name": "PD-5", "doc_no": "IV5", "supplier_name": "Seller E", "doc_date": "2026-10-20", "grand_total": 9,
                      "status": "draft", "company": "CO-1"},
                     {"name": "PD-6", "doc_no": "IV6", "supplier_name": "Other Co", "doc_date": "2026-11-21", "grand_total": 9,
                      "status": "draft", "company": "CO-2"}],
        "sales": [{"name": "SD-2", "doc_no": "", "system_no": "SI-2", "buyer_name": "Buyer B", "doc_date": "2026-11-03",
                   "grand_total": 500, "status": "draft", "company": "CO-1", "source": "cc"},
                  {"name": "POS-7", "doc_no": "", "system_no": "SI-7", "buyer_name": "", "doc_date": "2026-11-04",
                   "grand_total": 50, "status": "submitted", "company": "CO-1", "source": "pos"}]}
ACTING = []


@contextlib.contextmanager
def _acting(company):
    if company and company not in ("CO-1", "CO-2"):
        raise PermissionError("Not permitted")
    ACTING.append(company)
    try:
        yield company
    finally:
        ACTING.pop()


def _scope(params, direction):
    company = ACTING[-1] if ACTING else "CO-1"
    month = (params or {}).get("month") or ""
    # 网页筛选条件（只认本测试用到的「字段 != 值」）
    rules = [(field, value) for field, op, value in (params or {}).get("conditions") or () if op == "!="]
    return [row for row in DOCS[direction] if row["company"] == company and str(row["doc_date"]).startswith(month)
            and all(row.get(field) != value for field, value in rules)]


def _records(direction):
    def query(params=None):
        STATE["queries"].append((direction, dict(params or {})))
        return ([["scope", "=", (ACTING[-1] if ACTING else "CO-1"), (params or {}).get("month"), direction,
                  (params or {}).get("conditions") or []]], None, "doc_date")

    def rows(params=None, *, start=0, limit=20, **kwargs):
        STATE["queries"].append((direction, dict(params or {})))
        text = str((params or {}).get("q") or "").casefold()
        found = [dict(row) for row in _scope(params, direction)
                 if not text or text in f"{row.get('doc_no')} {row.get('supplier_name') or row.get('buyer_name')}".casefold()]
        return found[start:start + limit] if limit else found[start:]
    return _module(f"pearnly_erp_portal.{'sales' if direction == 'sales' else 'purchasing'}.records", query=query, rows=rows,
                   FIELDS=("name", "status"), DOCTYPE="ERP Sales Document")


def _holds(row, condition):
    """原生条件（``[字段, 运算符, 值]``，或嵌套 ``[条件, "and"/"or", 条件…]``，或隐含「且」的条件表）对这一行成不成立。"""
    if condition and isinstance(condition[0], str) and condition[0] == "scope":
        return True
    if len(condition) == 3 and isinstance(condition[0], str) and isinstance(condition[1], str) and condition[1] not in ("and", "or"):
        field, op, value = condition
        have = row.get(field)
        if op == "=":
            return have == value
        if op == "!=":
            return have != value
        if op in ("in", "not in"):
            return (have in value) == (op == "in")
        if op == "is":
            return bool(have) == (value == "set")
        if op in ("like", "not like"):
            return str(have or "").startswith(value.rstrip("%").replace("\\_", "_")) == (op == "like")
        raise AssertionError(condition)
    if len(condition) > 1 and condition[1] in ("and", "or"):
        parts, words = condition[0::2], set(condition[1::2])
        return (any if words == {"or"} else all)(_holds(row, part) for part in parts)
    return all(_holds(row, part) for part in condition)


def _scoped(filters):
    """条件里那条 scope（假 `records.query` 放的：本公司、这个月、方向、网页条件），嵌套也找得到。"""
    for item in filters:
        if isinstance(item, list) and item and item[0] == "scope":
            return item
        if isinstance(item, list) and item and isinstance(item[0], list):
            found = _scoped(item)
            if found:
                return found
    return None


def _get_list(doctype, filters=None, or_filters=None, limit_start=0, limit_page_length=0, **kwargs):
    direction = "sales" if doctype == "ERP Sales Document" else "purchase"
    scope = _scoped(filters)
    STATE.setdefault("lists", []).append((direction, filters))
    text = str(next((item[1] for item in or_filters or () if item[0] == "q"), "")).casefold()
    found = [dict(row) for row in _scope({"month": scope[3], "conditions": scope[5]}, direction) if _holds(row, filters)
             and (not text or text in f"{row.get('doc_no')} {row.get('supplier_name') or row.get('buyer_name')}".casefold())]
    return found[limit_start:limit_start + limit_page_length] if limit_page_length else found[limit_start:]


frappe.get_list = _get_list
_module("pearnly_erp_portal.masters.document_search",
        documents=lambda doctype, filters, text, read=None: (filters, [["q", text]] if text else None))
_module("pearnly_erp_portal.masters.company", acting=_acting)
_records("purchase")
_records("sales")
_module("pearnly_erp_portal.sales.contracts", SOURCES=("pos", "ocr", "manual"), SOURCE_POS="pos")


def _deleter(direction):
    def delete_drafts(names):
        STATE["deleted"].append((direction, ACTING[-1], sorted(names)))
        return {"deleted": len(names)}
    return delete_drafts


_module("pearnly_erp_portal.purchasing.entry", delete_drafts=_deleter("purchase"))
_module("pearnly_erp_portal.sales.entry", delete_drafts=_deleter("sales"))
_module("pearnly_erp_portal.purchasing.output",
        workbook=lambda params=None: STATE["exported"].append(("purchase", ACTING[-1], dict(params))) or b"xlsx", export_size=lambda params=None: FAKE.size())
_module("pearnly_erp_portal.sales.output",
        workbook=lambda params=None: STATE["exported"].append(("sales", ACTING[-1], dict(params))) or b"xlsx", export_size=lambda params=None: FAKE.size())
_module("pearnly_core.assistant.files",
        add_to_conversation=lambda name, content, mime, origin="tool": STATE["files"].append(name) or f"/mnt/session/outputs/{name}",
        resolve=lambda path: "F1")

import guide_export_fake as export_fake  # noqa: E402
from guide_export_fake import BIG, FAKE  # noqa: E402

export_fake.install()

from pearnly_core.assistant.guide import registry, run  # noqa: E402
from pearnly_erp_portal.express import guide_pending as guide  # noqa: E402

SESSION = "S1"


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(write=True, writable=tuple(PREFIXES), asked=[], started=[], rollbacks=[], required=[], queries=[], deleted=[], exported=[], files=[])
        HOOKS["pearnly_guides"] = ["pearnly_erp_portal.express.cc_guide_pending.GUIDES"]
        self.docs, self.clock = {}, [0]
        FAKE.reset(self.docs)
        self.now = {"session_id": SESSION, "mode": "chat", "company": "CO-1", "ledger": "BOOK", "period": "2026-11",
                    "stopped_at": None}
        run._insert, run._locked, run._save, run._open_runs, run._conversation, run._announce = (
            self.insert, self.locked, self.save, self.open_runs, lambda session_id: dict(self.now), lambda doc: None)
        self.real_start = run.start

        def start(session_id, business, doc_ids=None, at="asking", **kwargs):
            if doc_ids is None:
                return self.real_start(session_id, business)
            STATE["started"].append((session_id, business, doc_ids, at))
            if STATE.get("refuse"):
                raise PermissionError(STATE["refuse"])
            return {"run": "RUN9"}
        run.start = start
        self.addCleanup(setattr, run, "start", self.real_start)

    def tick(self):
        self.clock[0] += 1
        return datetime.datetime(2026, 11, 16, 10, 0, self.clock[0])

    def insert(self, values):
        doc = Doc(values, name=f"RUN{len(self.docs) + 1}", modified=self.tick())
        self.docs[doc.name] = doc
        return doc

    def locked(self, name):
        doc = self.docs.get(name)
        return doc if doc and doc.user == frappe.session.user else None

    def save(self, doc):
        doc.modified = self.tick()

    def open_runs(self, session_id):
        return [d.name for d in self.docs.values() if d.session_id == session_id and d.status in run.OPEN]


class Pending(Base):
    def test_menu_follows_writing_any_ledger_document(self):
        self.assertEqual(registry.offered()["chat"], ["pending", "documents"])
        self.assertEqual(registry.offered()["operator"], ["documents"])
        STATE["write"] = False
        self.assertEqual(registry.offered()["chat"], [])

    def test_documents_of_this_company_the_person_may_write_are_offered(self):
        found = run.start(SESSION, "pending")
        options = found["card"]["questions"][0]["options"]
        self.assertEqual([row["code"] for row in options], ["P:PD-1", "S:SD-2", "T:SE-3"])   # 12-22：出入库、日汇总、盘点也列
        STATE["writable"] = ("ERP Sales Document",)
        self.assertEqual([row["code"] for row in guide.item_options({"company": "CO-1"})["options"]], ["S:SD-2"])   # 没有开单权的不列
        STATE["writable"] = tuple(PREFIXES)
        self.assertEqual(STATE["asked"][-1], ("CO-1", None))
        self.assertEqual([row["code"] for row in guide.item_options({"company": "CO-1"}, txt="buyer")["options"]], ["S:SD-2"])

    def test_confirming_hands_the_document_to_its_documents_guide(self):
        name = run.start(SESSION, "pending")["run"]
        found = run.answer(name, {"item": "S:SD-2"})
        self.assertEqual(found["review"]["tables"][0]["rows"][0]["name"], "IV2 · Buyer B")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["started"], [(SESSION, "sales", ["S:SD-2"], "asking")])
        self.assertEqual(done["result"]["next"], {"run": "RUN9", "business": "sales"})

    def test_a_document_the_documents_source_refuses_goes_back(self):
        STATE["refuse"] = "Not permitted"
        name = run.start(SESSION, "pending")["run"]
        found = run.answer(name, {"item": "P:PD-1"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["item"]["text"], "Not permitted")

    def test_a_stock_entry_is_handed_to_the_posted_documents_guide_under_its_precheck_id(self):
        name = run.start(SESSION, "pending")["run"]
        found = run.answer(name, {"item": "T:SE-3"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["started"], [(SESSION, "posted", ["T:SE-3"], "asking")])

    def test_a_number_that_is_not_on_the_list_is_not_accepted(self):
        name = run.start(SESSION, "pending")["run"]
        self.assertEqual({key: value["code"] for key, value in run.answer(name, {"item": "M:SE-3"})["refused"].items()}, {"item": "not offered"})  # 拒收照引擎形状 {格: {code, text}}，只比码


class Documents(Base):
    """单据维护（总表第 14 行）：对话公司 + 对话月份里一个方向的全部单据；处理交单据引导、导出整月列表、删除只删草稿。"""

    def opened(self, action, direction):
        name = run.start(SESSION, "documents")["run"]
        found = run.answer(name, {"action": action})
        found = run.answer(name, {"direction": direction})
        return name, found

    def test_list_is_this_company_this_month_this_direction_searched_on_the_server(self):
        options = guide.document_options({"company": "CO-1", "period": "2026-11", "answers": {"direction": "purchase"}})["options"]
        self.assertEqual([row["code"] for row in options], ["P:PD-1", "P:PD-4"])   # 10 月的、别家公司的不列
        self.assertEqual(options[0]["name"], "IV1 · Seller A")
        found = guide.document_options({"company": "CO-1", "period": "2026-11", "answers": {"direction": "purchase"}}, txt="seller d")
        self.assertEqual([row["code"] for row in found["options"]], ["P:PD-4"])
        self.assertEqual(STATE["queries"][-1], ("purchase", {"month": "2026-11"}))   # 打的字在列表同一个查询之后、服务端找
        sales = guide.document_options({"company": "CO-1", "period": "2026-11", "answers": {"direction": "sales"}})
        self.assertEqual(STATE["queries"][-1][1]["conditions"], [["source", "!=", "pos"]])   # 收银小票不是 S: 单，其余来源都列
        self.assertEqual([row["name"] for row in sales["options"]], ["SI-2 · Buyer B"])   # CC 收单列、收银小票不列
        page = guide.document_options({"company": "CO-1", "period": "2026-11", "answers": {"direction": "purchase"}}, page_length=1)
        self.assertTrue(page["more"])

    def test_no_month_in_the_conversation_is_asked_with_the_direction_except_for_a_new_one(self):
        """D-96：没定月份时原来给空清单、不说缺什么。"""
        self.now["period"] = ""
        for action, asked in (("handle", ["direction", "period"]), ("void", ["direction", "period"]), ("print", ["direction", "period"]),
                              ("amend", ["direction", "period"]), ("delete", ["direction", "period"]), ("export", ["direction", "period"]),
                              ("new", ["direction"])):
            with self.subTest(action):
                found = run.answer(run.start(SESSION, "documents")["run"], {"action": action})
                self.assertEqual([q["key"] for q in found["card"]["questions"]], asked)

    def test_chosen_codes_outside_the_company_or_month_are_not_returned(self):
        ctx = {"company": "CO-1", "period": "2026-11", "answers": {"direction": "purchase"}}
        self.assertEqual([row["code"] for row in guide.document_options(ctx, codes=["P:PD-5", "P:PD-6", "S:SD-2", "P:PD-1"])["options"]],
                         ["P:PD-1"])

    def test_another_users_company_is_refused(self):
        with self.assertRaises(PermissionError):
            guide.document_options({"company": "CO-9", "period": "2026-11", "answers": {"direction": "purchase"}})

    def test_handle_hands_the_document_to_its_documents_guide(self):
        name, found = self.opened("handle", "sales")
        found = run.answer(name, {"item": "S:SD-2"})
        self.assertEqual(found["review"]["tables"][0]["rows"][0]["name"], "SI-2 · Buyer B")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["started"], [(SESSION, "sales", ["S:SD-2"], "asking")])
        self.assertEqual(done["result"]["docnum"], "SI-2 · Buyer B")

    def test_export_is_the_whole_month_list_of_the_web_export_into_the_conversation(self):
        name, found = self.opened("export", "purchase")
        self.assertEqual(found["review"]["tables"], [])
        self.assertEqual(found["consent"], "confirm")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["exported"], [("purchase", "CO-1", {"month": "2026-11"})])
        self.assertEqual(STATE["files"], ["purchase-2026-11.xlsx"])
        self.assertEqual(done["result"]["status"], "ready")
        self.assertEqual(done["result"]["files"][0]["file"], "F1")

    def test_more_than_a_thousand_documents_go_to_the_background_like_the_page(self):
        for direction, package in (("purchase", "purchasing"), ("sales", "sales")):
            FAKE.jobs.clear()
            STATE["files"].clear()
            STATE["exported"].clear()
            FAKE.rows = BIG
            name, found = self.opened("export", direction)
            done = run.confirm(name, found["version"])
            shown = export_fake.goes_to_the_background(self, run, done, STATE["files"], f"pearnly_erp_portal.{package}.output.workbook", "CO-1")
            self.assertEqual((shown["status"], STATE["exported"]), ("ready", [(direction, "CO-1", {"month": "2026-11"})]))

    def test_delete_asks_consent_and_deletes_only_drafts_like_the_web(self):
        name, found = self.opened("delete", "purchase")
        found = run.answer(name, {"items": ["P:PD-1", "P:PD-4"]})
        self.assertTrue(found["review"]["tables"][0]["rows"])
        self.assertEqual(found["consent"], "allow")    # 删除走允许卡（只有「允许」）
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["deleted"], [("purchase", "CO-1", ["PD-1"])])
        self.assertEqual(done["result"]["status"], "ready")
        self.assertEqual(done["result"]["reason_text"], "intake.delete.done · Only Draft documents can be deleted")

    def test_skipped_documents_say_why_each_was_skipped(self):
        name, found = self.opened("delete", "purchase")
        found = run.answer(name, {"items": ["P:PD-1", "P:PD-4"]})
        DOCS["purchase"][0]["doc_date"] = "2026-10-01"     # 确定前那张被改到别的月份：查不到
        self.addCleanup(DOCS["purchase"][0].__setitem__, "doc_date", "2026-11-02")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["deleted"], [])
        self.assertEqual(done["result"]["reason_text"], "Only Draft documents can be deleted · Not found")

    def test_nothing_deleted_when_none_is_a_draft(self):
        name, found = self.opened("delete", "purchase")
        found = run.answer(name, {"items": ["P:PD-4"]})
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["deleted"], [])
        self.assertEqual(done["result"]["status"], "held")
        self.assertEqual(done["result"]["reason_text"], "Only Draft documents can be deleted")


class VoidAndPrint(Base):
    """作废、打印（评估 2026-11-30-cc-erp-parity-docs P2，主会话 11-30）：作废只列已提交、还没写进账本（没接账本 / 录入中）的单，
    要原因、走允许卡、转调网页同一个 entry.cancel；打印放 PDF 进对话（打印格式走框架原生，凭证走网页同一个 output.voucher）。"""

    EXTRA = {"purchase": [
        {"name": "PD-7", "doc_no": "IV7", "supplier_name": "Seller W", "doc_date": "2026-11-05", "grand_total": 70, "status": "submitted",
         "company": "CO-1", "ledger_state": "written", "ledger_docnum": "RR0007", "stock_posted_at": "2026-11-05", "wht_amount": 0},
        {"name": "PD-8", "doc_no": "IV8", "supplier_name": "Seller Q", "doc_date": "2026-11-06", "grand_total": 80, "status": "submitted",
         "company": "CO-1", "ledger_state": "queued", "wht_amount": 3, "stock_posted_at": "2026-11-06"},
        {"name": "PD-9", "doc_no": "IV9", "supplier_name": "Seller U", "doc_date": "2026-11-07", "grand_total": 90, "status": "submitted",
         "company": "CO-1", "ledger_state": "held", "ledger_reason": "cc_desktop.result_unknown"},
        {"name": "PD-10", "doc_no": "IV10", "supplier_name": "Seller V", "doc_date": "2026-11-08", "grand_total": 9, "status": "void",
         "company": "CO-1"}],
        "sales": [{"name": "SD-3", "doc_no": "", "system_no": "SI-3", "buyer_name": "Buyer C", "doc_date": "2026-11-09",
                   "grand_total": 300, "status": "submitted", "company": "CO-1", "source": "manual"}]}

    def setUp(self):
        super().setUp()
        for direction, rows in self.EXTRA.items():
            DOCS[direction].extend(dict(row) for row in rows)
            self.addCleanup(lambda d=direction, n=len(rows): [DOCS[d].pop() for _ in range(n)])
        STATE.update(cancelled=[], vouchers=[], printed=[])
        for direction in ("purchase", "sales"):
            module = sys.modules[f"pearnly_erp_portal.{'sales' if direction == 'sales' else 'purchasing'}.entry"]
            module.cancel = (lambda d: lambda name, reason=None: STATE["cancelled"].append((d, ACTING[-1], name, reason))
                             or {"name": name, "status": "void"})(direction)
        sys.modules["pearnly_erp_portal.purchasing.output"].voucher = \
            lambda name, kind: STATE["vouchers"].append((name, kind)) or {"file": "FILE-1", "file_url": "/private/files/x.pdf"}
        _module("frappe.www.printview", get_html_and_style=lambda doctype, name, print_format: STATE["printed"].append(
            (doctype, name, print_format, True, ACTING[-1])) or {"html": "<p>doc</p>", "style": "p{}"})
        _module("frappe.utils.pdf", get_pdf=lambda html, options=None: b"%PDF")
        frappe.get_doc = lambda doctype, name: types.SimpleNamespace(get_content=lambda encodings=None: b"%PDF-voucher")
        STATE["jobs"] = {}

        class Row(dict):
            __getattr__ = dict.get

        def get_value(doctype, name, field, as_dict=False, for_update=False):
            row = next((row for rows in DOCS.values() for row in rows if row["name"] == name), {})
            return Row({key: row.get(key) for key in field}) if as_dict else row.get(field)

        frappe.db.get_value = get_value
        frappe.db.sql = lambda query, values, as_dict=False: [  # 这张单的写账件（`express.written`）
            Row(name=job, reason="", **STATE["jobs"][job]) for job in (get_value(values[0], values[1], "ledger_job"),) if job in STATE["jobs"]]
        _module("pearnly_core.cc_desktop.jobs", JOB="Pearnly CC Job", unknown=lambda job: job.get("unknown", False), orphaned=lambda job: False)

    def opened(self, action, direction):
        name = run.start(SESSION, "documents")["run"]
        run.answer(name, {"action": action})
        return name, run.answer(name, {"direction": direction})

    @staticmethod
    def codes(found, key="item"):
        return [row["code"] for row in {q["key"]: q for q in found["card"]["questions"]}[key]["options"]]

    def test_void_lists_only_submitted_documents_not_yet_in_a_ledger(self):
        name, found = self.opened("void", "purchase")
        # PD-4 没接账本、PD-8 录入中；PD-7 已写进、PD-9 结果不明、PD-1 草稿、PD-10 已作废都不列
        self.assertEqual(self.codes(found), ["P:PD-4", "P:PD-8"])
        refused = run.answer(name, {"item": "P:PD-7"})["refused"]
        self.assertEqual({key: value["code"] for key, value in refused.items()}, {"item": "not offered"})

    def test_void_list_pages_on_the_server_when_the_newest_cannot_be_voided(self):
        # D-108：一页以上都已写进账本时，能作废的仍在第一页；下一页从已列出的张数起算，接着列
        written = [{"name": f"PD-W{index}", "doc_no": f"W{index}", "supplier_name": "Seller W", "doc_date": "2026-11-20",
                    "grand_total": 1, "status": "submitted", "company": "CO-1", "ledger_state": "written", "ledger_docnum": f"RR{index}"}
                   for index in range(25)]
        DOCS["purchase"][:0] = written
        self.addCleanup(lambda: [DOCS["purchase"].remove(row) for row in written])
        ctx = {"company": "CO-1", "period": "2026-11", "answers": {"direction": "purchase", "action": "void"}}
        first = guide.document_options(ctx, page_length=1)
        self.assertEqual(([row["code"] for row in first["options"]], first["more"]), (["P:PD-4"], True))
        following = guide.document_options(ctx, start=len(first["options"]), page_length=1)
        self.assertEqual(([row["code"] for row in following["options"]], following["more"]), (["P:PD-8"], False))
        printed = guide.document_options({**ctx, "answers": {"direction": "purchase", "action": "print"}}, page_length=50)
        self.assertNotIn("P:PD-1", [row["code"] for row in printed["options"]])   # 打印同样在查询里筛：草稿不列

    def test_void_asks_a_reason_draws_the_allow_card_and_calls_the_web_cancel(self):
        name, found = self.opened("void", "purchase")
        found = run.answer(name, {"item": "P:PD-8"})
        self.assertEqual([q["key"] for q in found["card"]["questions"]], ["reason"])
        found = run.answer(name, {"reason": "Wrong  supplier"})
        self.assertEqual(found["consent"], "allow")
        self.assertIn(("reason", "Wrong supplier"), [(line["key"], line["value"]) for line in found["review"]["lines"]])
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["cancelled"], [("purchase", "CO-1", "PD-8", "Wrong supplier")])
        self.assertEqual((done["result"]["status"], done["result"]["docnum"], done["result"]["reason_text"]),
                         ("ready", "IV8 · Seller Q", "trade.state.void"))

    def test_a_document_written_to_the_ledger_meanwhile_is_not_voided(self):
        name, found = self.opened("void", "sales")
        self.assertEqual(self.codes(found), ["S:SD-3"])
        found = run.answer(name, {"item": "S:SD-3"})
        found = run.answer(name, {"reason": "dup"})
        DOCS["sales"][-1].update(ledger_state="written", ledger_docnum="IV0003")   # 确定前电脑写进了账本
        run.confirm(name, found["version"])
        self.assertEqual(STATE["cancelled"], [])

    def test_a_document_the_computer_is_writing_is_not_voided(self):
        DOCS["purchase"][-3]["ledger_job"] = "JOB-8"            # PD-8 录入中
        STATE["jobs"]["JOB-8"] = {"status": "leased"}
        name, found = self.opened("void", "purchase")
        run.answer(name, {"item": "P:PD-8"})
        found = run.answer(name, {"reason": "dup"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["cancelled"], [])
        STATE["jobs"]["JOB-8"] = {"status": "queued"}            # 还在排队：照常作废（排队的件由 entry.cancel 撤掉）
        name, found = self.opened("void", "purchase")
        run.answer(name, {"item": "P:PD-8"})
        found = run.answer(name, {"reason": "dup"})
        run.confirm(name, found["version"])
        self.assertEqual([row[2] for row in STATE["cancelled"]], ["PD-8"])

    def test_print_offers_what_the_web_offers_for_that_document(self):
        name, found = self.opened("print", "purchase")
        self.assertEqual(self.codes(found), ["P:PD-4", "P:PD-7", "P:PD-8", "P:PD-9", "P:PD-10"])   # 已提交或已作废
        found = run.answer(name, {"item": "P:PD-8"})
        self.assertEqual(self.codes(found, "kind"), ["receipt", "substitute_receipt", "wht_cert"])
        found = run.answer(name, {"kind": "receipt"})
        self.assertEqual(found["consent"], "confirm")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["printed"], [("Purchase Document", "PD-8", "Pearnly Purchase Goods Receipt", True, "CO-1")])
        self.assertEqual(STATE["files"], ["IV8-receipt.pdf"])
        self.assertEqual(done["result"]["status"], "ready")

    def test_a_voided_document_prints_only_its_receipt_and_vouchers_need_submitted(self):
        name, found = self.opened("print", "purchase")
        found = run.answer(name, {"item": "P:PD-10"})
        self.assertEqual(self.codes(found, "kind"), [])                       # 没入库的作废单：网页菜单也没有收货单
        name, found = self.opened("print", "purchase")
        found = run.answer(name, {"item": "P:PD-4"})
        self.assertEqual(self.codes(found, "kind"), ["substitute_receipt"])  # 没入库、没有预扣税

    def test_a_voucher_comes_from_the_web_voucher_function_into_the_conversation(self):
        name, found = self.opened("print", "purchase")
        run.answer(name, {"item": "P:PD-8"})
        found = run.answer(name, {"kind": "wht_cert"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["vouchers"], [("PD-8", "wht_cert")])
        self.assertEqual(STATE["files"], ["IV8-wht_cert.pdf"])

    def test_sales_print_is_the_sales_document_format(self):
        name, found = self.opened("print", "sales")
        run.answer(name, {"item": "S:SD-3"})
        found = run.answer(name, {"kind": "document"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["printed"][0][:3], ("ERP Sales Document", "SD-3", "Pearnly Sales Document"))


class NewAndAmend(VoidAndPrint):
    """新建、修改（评估 2026-11-30-cc-erp-parity-docs P3，主会话 11-30）：新建 = 建一张空白票、修改 = 只有采购、只列同作废判据的单；
    都交采购 / 销售引导先在复核卡上填票面（``at=fill``）。提交前写进了账本的那张不改。"""

    def setUp(self):
        super().setUp()
        intake = sys.modules["pearnly_erp_portal.integrations.intake"]
        STATE.update(blank=[], amend=[])
        intake.receive_blank = lambda company, direction, session_id="": STATE["blank"].append((company, direction, session_id)) or \
            {"name": "LI-NEW", "status": "ready"}
        intake.receive_amend = lambda name, session_id="": STATE["amend"].append((name, session_id, ACTING[-1])) or \
            {"name": "LI-AM", "status": "ready"}
        single = frappe.db.get_value

        def get_value(doctype, name, field, as_dict=False, for_update=False):
            if isinstance(field, list):
                row = next((row for rows in DOCS.values() for row in rows if row["name"] == name), None)
                return Doc({key: row.get(key) for key in field}) if row else None
            return single(doctype, name, field)
        frappe.db.get_value = get_value

    def test_new_builds_a_blank_ticket_and_hands_it_to_the_guide_to_fill_in_first(self):
        name, found = self.opened("new", "sales")
        self.assertEqual(found["consent"], "confirm")
        self.assertEqual([table["key"] for table in found["review"]["tables"]], [])   # 新建不选单
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["blank"], [("CO-1", "sales", SESSION)])
        self.assertEqual(STATE["started"], [(SESSION, "sales", ["I:LI-NEW"], "fill")])
        self.assertEqual((done["result"]["status"], done["result"]["docnum"], done["result"]["next"]),
                         ("ready", "New", {"run": "RUN9", "business": "sales"}))

    def test_amend_is_purchase_only_and_lists_what_void_lists(self):
        name = run.start(SESSION, "documents")["run"]
        found = run.answer(name, {"action": "amend"})
        self.assertEqual(self.codes(found, "direction"), ["purchase"])        # 网页销售单没有「修改」
        found = run.answer(name, {"direction": "purchase"})
        self.assertEqual(self.codes(found), ["P:PD-4", "P:PD-8"])            # 同作废：已提交、还没写进账本
        found = run.answer(name, {"item": "P:PD-8"})
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["amend"], [("PD-8", SESSION, "CO-1")])
        self.assertEqual(STATE["started"], [(SESSION, "purchase", ["I:LI-AM"], "fill")])
        self.assertEqual(done["result"]["docnum"], "IV8 · Seller Q")
        self.assertTrue(guide.amendable("PD-8"))
        self.assertFalse(guide.amendable("PD-7"))                            # 已写进账本
        self.assertFalse(guide.amendable("PD-10"))                           # 已作废

    def test_a_document_written_or_being_written_meanwhile_is_not_amended(self):
        name, found = self.opened("amend", "purchase")
        found = run.answer(name, {"item": "P:PD-8"})
        DOCS["purchase"][-3].update(ledger_job="JOB-8")
        STATE["jobs"]["JOB-8"] = {"status": "leased"}                        # 电脑已领走在写
        run.confirm(name, found["version"])
        self.assertEqual((STATE["amend"], STATE["started"]), ([], []))
        self.assertFalse(guide.amendable("PD-8"))

    def test_a_document_that_may_already_be_written_is_not_amended_while_it_shows_as_entering(self):
        """电脑领走后没回执、又排着的：单据显示「录入中」，但账本里可能已有这张。原来放行，新单照写成第二张（12-24 实验栈两张）。"""
        DOCS["purchase"][-3].update(ledger_job="JOB-8")
        STATE["jobs"]["JOB-8"] = {"status": "queued", "unknown": True}
        self.assertFalse(guide.amendable("PD-8"))
        STATE["jobs"]["JOB-8"] = {"status": "queued"}
        self.assertTrue(guide.amendable("PD-8"))


if __name__ == "__main__":
    unittest.main()
