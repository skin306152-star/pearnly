"""ERP 收银查询的引导式（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）：`cashier.cc_guide` 声明 + `cashier.guide` 产品函数，用共用引擎
`assistant.guide.run` 真实现走一遍；`cashier.cc_tools.cashier` 打字只读工具。替身是收银三页同一组服务函数（按当前公司取、员工只看本人的班）。

断言的是应有状态：
- 菜单同侧栏收银三页：有收银读取任一能力、且能用的公司有一家开了收银台才出；只直写；各项按各页的能力码列；
- 当前班次 / 班次汇总回汇总事实（笔数、毛额、净额、应有现金，同一组词）；没开班写「尚未开班」；
- 班次选项与导出只取本对话公司的（别家公司的班选不了、不进导出）；导出 = 交班记录页同一个 workbook，按日期筛出的那几个班；
  一个都没有不出文件；收银记录笔数用收银记录页同一组筛选（搜索词 = 页面搜索框的 q）；
- 别人的班、不能用的对话公司：服务原句退回；打字工具只读。

    python3 tests/test_erp_cashier_guide.py
"""
import contextlib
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
frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, now_datetime=lambda: datetime.datetime(2026, 11, 30, 10, 5))
frappe.publish_realtime = lambda *args, **kwargs: None
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


_module("pearnly_core.assistant.contracts", REALTIME_EVENT="pearnly_assistant_event")
_module("pearnly_core.assistant.write_plan", _iso=lambda moment: moment.isoformat() + "Z")
_module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: capability in STATE["caps"])


@contextlib.contextmanager
def _acting(company, user=None):
    if company and company not in STATE["allowed"]:
        raise PermissionError("Not permitted")
    STATE["acting"].append(company)
    try:
        yield company or None
    finally:
        STATE["acting"].pop()


_module("pearnly_erp_portal.masters.company", acting=_acting, pos_enabled_any=lambda user=None: STATE["pos"])


def _here():
    """收银台按当前公司（acting）取：别家公司的班次 / 小票一律取不到（同 `terminals.scope_filter`）。"""
    return STATE["acting"][-1] if STATE["acting"] else ""


def _need(*codes):
    if not any(code in STATE["caps"] for code in codes):
        raise PermissionError("Not permitted")


def _summary_of(shift):
    return {"shift": {"name": shift["name"], "status": shift["status"], "terminal": "T1"}, "sales_count": 3, "refund_count": 1,
            "gross": 300, "net": 250, "expected_cash": 1250}


def current_shift(terminal=None):
    _need("cashier.read")
    return next((_summary_of(row) for row in STATE["shifts"] if row["company"] == _here() and row["status"] == "open"
                 and row["cashier"] == frappe.session.user), None)


def summary(name, own_only=True):
    _need("cashier.read", "shifts.read")
    found = next((row for row in STATE["shifts"] if row["name"] == name and row["company"] == _here()), None)
    if not found:
        raise LookupError("Shift not found")
    if own_only and found["cashier"] != frappe.session.user and not STATE.get("admin"):
        raise PermissionError("This shift belongs to someone else")
    return _summary_of(found)


def list_shifts(*, date_from=None, date_to=None, names=None, limit=50, start=0, **_kwargs):
    _need("shifts.read")
    STATE["listed"].append((date_from, date_to, names, start, limit))
    rows = [row for row in STATE["shifts"] if row["company"] == _here()]
    if names is not None:
        rows = [row for row in rows if row["name"] in names]
    if date_from and date_to:
        rows = [row for row in rows if date_from <= row["opened_at"][:10] <= date_to]
    rows = sorted(rows, key=lambda row: row["opened_at"], reverse=True)
    return [dict(row, cashier_name="Aom") for row in (rows[start:] if not limit else rows[start:start + limit])]


_module("pearnly_erp_portal.cashier.shifts", current_shift=current_shift, summary=summary, list_shifts=list_shifts)


def _receipts(query):
    _need("receipts.read")
    STATE["queried"].append(dict(query))
    return [row for row in STATE["receipts"] if row["company"] == _here()
            and all(row.get(key) == query[key] for key in ("sale_type", "status") if query.get(key))
            and (not query.get("q") or query["q"] in row["receipt_no"])]


_module("pearnly_erp_portal.cashier.sales", count_sales=lambda **query: len(_receipts(query)),
        list_sales=lambda start=0, limit=50, **query: _receipts(query)[start:start + limit],
        get_sale=lambda name: next(dict(row) for row in STATE["receipts"] if row["name"] == name))


def _workbook(names=None):
    STATE["exported"].append(list(names or []))
    return {"filename": "Shift Records.xlsx", "content": b"xlsx"}


_module("pearnly_erp_portal.cashier.output", workbook=_workbook, export_size=lambda names=None: FAKE.size())
def _resolve(path):
    """真站点取文件地址只认这段对话的文件（出了对话拒）：替身照样要求对话上下文还在。"""
    if not (getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id"):
        raise PermissionError("Not permitted")
    return path


_module("pearnly_core.assistant.files", add_to_conversation=lambda name, content, kind: STATE["files"].append(name) or f"/files/{name}",
        resolve=_resolve)

import guide_export_fake as export_fake  # noqa: E402
from guide_export_fake import BIG, FAKE  # noqa: E402

export_fake.install()

from pearnly_core.assistant.guide import registry, run  # noqa: E402
from pearnly_erp_portal.cashier import cc_guide, cc_tools, guide  # noqa: E402

SESSION = "S1"


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


def _codes(found):
    return {key: value["code"] for key, value in found["refused"].items()}


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(caps={"cashier.read", "shifts.read", "receipts.read"}, allowed={"CO-1", "CO-2"}, pos=True, acting=[],
                     listed=[], queried=[], exported=[], files=[], rollbacks=[],
                     shifts=[{"name": "SH-1", "company": "CO-1", "status": "open", "cashier": "a@x", "opened_at": "2026-11-30 08:00"},
                             {"name": "SH-0", "company": "CO-1", "status": "closed", "cashier": "a@x", "opened_at": "2026-11-02 08:00"},
                             {"name": "SH-B", "company": "CO-1", "status": "closed", "cashier": "b@x", "opened_at": "2026-11-10 08:00"},
                             {"name": "SH-OLD", "company": "CO-1", "status": "closed", "cashier": "a@x", "opened_at": "2026-10-20 08:00"},
                             {"name": "SH-9", "company": "CO-2", "status": "closed", "cashier": "a@x", "opened_at": "2026-11-05 08:00"}],
                     receipts=[{"name": "R1", "receipt_no": "RC-001", "company": "CO-1", "sale_type": "sale", "status": "completed"},
                               {"name": "R2", "receipt_no": "RC-002", "company": "CO-1", "sale_type": "refund", "status": "completed"},
                               {"name": "R3", "receipt_no": "RC-003", "company": "CO-1", "sale_type": "sale", "status": "void"},
                               {"name": "R9", "receipt_no": "RC-009", "company": "CO-2", "sale_type": "sale", "status": "completed"}])
        HOOKS["pearnly_guides"] = ["pearnly_erp_portal.cashier.cc_guide.GUIDES"]
        self.docs, self.clock = {}, [0]
        FAKE.reset(self.docs)
        self.now = {"session_id": SESSION, "mode": "chat", "company": "CO-1", "ledger": "BOOK", "period": "2026-11",
                    "stopped_at": None}
        run._insert, run._locked, run._save, run._open_runs, run._conversation, run._announce = (
            self.insert, self.locked, self.save, self.open_runs, lambda session_id: dict(self.now), lambda doc: None)

    def tick(self):
        self.clock[0] += 1
        return datetime.datetime(2026, 11, 30, 10, 0, self.clock[0])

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

    @staticmethod
    def questions(found):
        return {q["key"]: q for q in found["card"]["questions"]}

    def walk(self, *answers):
        name = run.start(SESSION, "cashier")["run"]
        found = None
        for given in answers:
            found = run.answer(name, given)
        return name, found

    def finish(self, *answers):
        name, found = self.walk(*answers)
        return run.confirm(name, found["version"])


class Declaration(Base):
    def test_paths_resolve_and_the_menu_follows_the_cashier_pages(self):
        found = cc_guide.GUIDES[0]
        for step in found["steps"]:
            for key in ("options", "default", "check"):
                if key in step:
                    self.assertTrue(callable(_get_attr(step[key])), step[key])
        for key in ("allowed", "draft", "confirm", "result"):
            self.assertTrue(callable(_get_attr(found[key])), found[key])
        self.assertFalse(found["writes"])
        self.assertEqual(registry.offered()["chat"], ["cashier"])
        self.assertEqual(registry.offered()["operator"], [])
        STATE["pos"] = False                                  # 能用的公司都没开收银台：同侧栏，不出
        self.assertEqual(registry.offered()["chat"], [])
        STATE.update(pos=True, caps=set())
        self.assertEqual(registry.offered()["chat"], [])

    def test_actions_follow_each_page_capability(self):
        STATE["caps"] = {"receipts.read"}
        self.assertEqual([row["code"] for row in guide.action_options({})["options"]], ["receipts"])
        STATE["caps"] = {"shifts.read"}
        self.assertEqual([row["code"] for row in guide.action_options({})["options"]], ["summary", "shifts"])


class Shifts(Base):
    def test_current_shift_gives_the_summary_facts(self):
        done = self.finish({"action": "current"})
        self.assertEqual((done["result"]["status"], done["result"]["docnum"]), ("entered", "SH-1"))
        self.assertIn("trade.salesCount 3", done["result"]["reason_text"])
        self.assertIn("trade.expectedCash 1,250.00", done["result"]["reason_text"])
        self.assertEqual(STATE["acting"], [])

    def test_no_open_shift_says_so(self):
        STATE["shifts"][0]["status"] = "closed"
        done = self.finish({"action": "current"})
        self.assertEqual((done["result"]["status"], done["result"]["reason_text"]), ("held", "trade.noShift"))

    def test_summary_lists_this_company_shifts_only_and_reads_one(self):
        name, found = self.walk({"action": "summary"})
        self.assertEqual([row["code"] for row in self.questions(found)["shift"]["options"]], ["SH-1", "SH-B", "SH-0", "SH-OLD"])
        self.assertIn("SH-9", [row["name"] for row in STATE["shifts"]])
        self.assertEqual(_codes(run.answer(name, {"shift": "SH-9"})), {"shift": "not offered"})   # 别家公司的班
        found = run.answer(name, {"shift": "SH-0"})
        done = run.confirm(name, found["version"])
        self.assertEqual(done["result"]["docnum"], "SH-0")
        self.assertIn("trade.state.closed", done["result"]["reason_text"])

    def test_someone_elses_shift_is_refused_with_the_page_reason(self):
        name, found = self.walk({"action": "summary"}, {"shift": "SH-B"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["action"]["text"], "This shift belongs to someone else")

    def test_shift_export_uses_the_conversation_month_and_the_page_workbook(self):
        name, found = self.walk({"action": "shifts"})
        asked = self.questions(found)
        self.assertEqual((asked["date_from"]["preselected"], asked["date_to"]["preselected"]), ("2026-11-01", "2026-11-30"))
        found = run.answer(name, {"date_from": "2026-11-01", "date_to": "2026-11-30"})
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["exported"], [["SH-1", "SH-B", "SH-0"]])     # 本公司、这个月；别家与上个月的不在
        self.assertEqual(done["result"]["files"], [{"file": "/files/Shift Records.xlsx", "name": "Shift Records.xlsx"}])

    def test_more_than_a_thousand_shifts_go_to_the_background_like_the_page(self):
        FAKE.rows = BIG
        done = self.finish({"action": "shifts"}, {"date_from": "2026-11-01", "date_to": "2026-11-30"})
        self.assertEqual(STATE["exported"], [])
        shown = export_fake.goes_to_the_background(self, run, done, STATE["files"], "pearnly_erp_portal.cashier.output.workbook", "CO-1")
        self.assertEqual((shown["docnum"], STATE["exported"]), ("Shift Records.xlsx", [["SH-1", "SH-B", "SH-0"]]))

    def test_no_shift_in_range_gives_no_file(self):
        done = self.finish({"action": "shifts"}, {"date_from": "2025-01-01", "date_to": "2025-01-31"})
        self.assertEqual((done["result"]["status"], STATE["exported"], STATE["files"]), ("held", [], []))

    def test_dates_out_of_order_go_back(self):
        name, found = self.walk({"action": "shifts"})
        self.assertEqual(_codes(run.answer(name, {"date_from": "2026-11-20", "date_to": "2026-11-01"})),
                         {"date_to": "trade.export.error.dateOrder"})


class Dates(Base):
    def test_dates_must_be_answered_before_exporting(self):
        name, found = self.walk({"action": "shifts"})
        self.assertFalse(found["card"]["ready"])                          # 推荐本对话月份、点了才算：没答不能确定（否则导出全部）
        self.assertEqual(STATE["exported"], [])


class Receipts(Base):
    def test_receipts_count_with_the_page_filters(self):
        done = self.finish({"action": "receipts"}, {"date_from": "2026-11-01", "date_to": "2026-11-30", "sale_type": "sale",
                                                    "status": "completed", "search": "RC-0"})
        self.assertEqual(STATE["queried"][-1], {"date_from": "2026-11-01", "date_to": "2026-11-30", "sale_type": "sale",
                                                "status": "completed", "q": "RC-0"})
        self.assertEqual(done["result"]["reason_text"], "guide.fact.cashier.receipts")   # 替身翻译原样；份数由 format 带入
        self.assertEqual(done["result"]["docnum"], "nav.posReceipts")

    def test_a_conversation_company_the_user_cannot_use_is_refused(self):
        self.now["company"] = "CO-X"
        name, found = self.walk({"action": "current"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["action"]["text"], "Not permitted")


class TypedTool(Base):
    def test_the_cashier_tool_reads_only(self):
        STATE["acting"].append("CO-1")                        # 工具执行期间当前公司 = 对话公司（acting_filed）
        self.assertEqual(json.loads(cc_tools.cashier({"kind": "current_shift"}))["shift"]["shift"]["name"], "SH-1")
        out = json.loads(cc_tools.cashier({"kind": "receipts", "sale_type": "sale"}))
        self.assertEqual((out["total"], [row["name"] for row in out["receipts"]]), (2, ["R1", "R3"]))
        self.assertEqual([row["name"] for row in json.loads(cc_tools.cashier({"kind": "shifts"}))["shifts"]][:1], ["SH-1"])
        STATE["caps"] = set()
        self.assertIn("error", json.loads(cc_tools.cashier({"kind": "shifts"})))
        self.assertEqual([tool["name"] for tool in cc_tools.TOOLS], ["erp_cashier"])
        self.assertFalse(any(tool.get("approval") for tool in cc_tools.TOOLS))


if __name__ == "__main__":
    unittest.main()
