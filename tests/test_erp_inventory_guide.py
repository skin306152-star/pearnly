"""ERP「库存」引导与打字的库存工具（评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 1 期）：用共用引擎真实现走一遍。

断言的是应有状态：
- 菜单：能看库存的人才见「库存」；
- 一开卡就能确定（仓库、物料都可空 = 全部），显示方式默认按仓库进「已定」；按物料看时不问物料；仓只列本公司的；
- 确定在本对话公司下调库存页导出同一个 带图的 `stock_sheet.step` 一次，只带填了的筛选（按物料看不带物料），文件放进对话；
  业务拒绝退回仓库那一步、带原因；
- `erp_stock_lookup`：照库存页的分页取一页（不一次取全），回总数与下一页的 offset，只给声明的几栏；没挂公司不查；拒绝回原因；
- `erp_stock_guide`：只开库存类那几张卡（在本对话），不认得的业务、不在对话里都不开。

    python3 tests/test_erp_inventory_guide.py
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
for app in ("pearnly_core", "pearnly_erp_portal", "pearnly_cowork"):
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
frappe.db = types.SimpleNamespace(commit=lambda: STATE["commits"].append(1), rollback=lambda: STATE["rollbacks"].append(1))
frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, now_datetime=lambda: datetime.datetime(2026, 11, 30, 10, 5))
frappe.publish_realtime = lambda *args, **kwargs: None
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


_module("pearnly_core.assistant.contracts", REALTIME_EVENT="pearnly_assistant_event", UPLOAD_MAX_BYTES=44 * 1024 ** 2)
_module("pearnly_core.assistant.write_plan", _iso=lambda moment: moment.isoformat() + "Z")
_module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: capability in STATE["caps"])


@contextlib.contextmanager
def _acting(company, user=None):
    STATE["acting"].append(company)
    yield company or None


_module("pearnly_erp_portal.masters.company", acting=_acting)
_module("pearnly_erp_portal.masters.cc_tools", filed=lambda: STATE["filed"])
PRODUCTS = [{"name": f"P{n}", "product_name": f"Item {n}", "description": f"C{n}"} for n in range(30)]
# `link_search.or_filters` 的替身（真字段见 `test_master_search_rules`）：这里只按品名包含比
_or_filters = lambda doctype, text: [
    ["product_name", "like", str(text).strip()]] if str(text or "").strip() else None
_module("pearnly_erp_portal.masters.link_search", or_filters=_or_filters,
        masters=lambda doctype, filters, text: (filters, _or_filters(doctype, text)))


class Row(dict):
    __getattr__ = dict.get


def _get_list(doctype, filters=None, or_filters=None, fields=None, order_by=None, limit_start=0, limit_page_length=0):
    rows = PRODUCTS
    if filters:
        rows = [row for row in rows if row["name"] in filters["name"][1]]
    if or_filters:
        rows = [row for row in rows if or_filters[0][2].casefold() in row["product_name"].casefold()]
    rows = rows[limit_start:]
    return [Row(row) for row in (rows[:limit_page_length] if limit_page_length else rows)]


frappe.get_list = _get_list
_module("pearnly_erp_portal.inventory.count", _warehouse_labels=lambda names: {name: f"{name} name" for name in names})
_module("pearnly_erp_portal.inventory.warehouses", names_of=lambda company=None, include_inactive=True: ["WH1", "WH2"],
        matching=lambda names, text: [name for name in names if str(text or "").strip().casefold() in f"{name} name".casefold()])


def _export_step(args):
    STATE["exported"].append(args["args"])
    STATE["limit"] = args["limit"]
    return b"xlsx"


def _export_size(**kwargs):
    if STATE.get("refuse"):
        raise PermissionError(STATE["refuse"])
    return FAKE.size()


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_module("pearnly_erp_portal.inventory.api", stock_export_size=_export_size)
_module("pearnly_erp_portal.inventory.stock_sheet", step=_export_step, HERE="pearnly_erp_portal.inventory.stock_sheet.", FILENAME="stock.xlsx", CONTENT_TYPE=XLSX)
ROWS = [{"name": f"B{n}", "product": f"P{n}", "product_name": f"Item {n}", "internal_code": f"I{n}", "barcode": None,
         "warehouse": "WH1", "warehouse_name": "Main", "unit": "pc", "qty_on_hand": float(n), "company_qty": float(n),
         "min_stock": 0.0, "status": "ok", "cost_known": True, "unit_cost": None, "value": None} for n in range(1, 121)]


def _overview(start=0, limit=200, **query):
    STATE["overview"].append({"start": start, "limit": limit, **query})
    if STATE.get("refuse"):
        raise PermissionError(STATE["refuse"])
    return ROWS[start:start + limit]


def _count(**query):
    STATE["counted"].append(query)
    return len(ROWS)


_module("pearnly_erp_portal.inventory.stock", stock_overview=_overview, stock_count=_count)
_module("pearnly_core.assistant.files", add_to_conversation=lambda name, content, mime: STATE["added"].append((name, mime)) or f"/mnt/session/uploads/F1/{name}",
        resolve=lambda path: path.split("/")[-2])

import guide_export_fake as export_fake  # noqa: E402
from guide_export_fake import FAKE  # noqa: E402

export_fake.install()

from pearnly_core.assistant.guide import registry, run  # noqa: E402
from pearnly_erp_portal.inventory import cc_tools  # noqa: E402

SESSION = "S1"


def _codes(found):
    return {key: value["code"] for key, value in found["refused"].items()}


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(caps={"inventory.read"}, acting=[], exported=[], added=[], overview=[], counted=[], commits=[], rollbacks=[],
                     filed="CO-1")
        HOOKS["pearnly_guides"] = ["pearnly_erp_portal.inventory.cc_guide_inventory.GUIDES"]
        frappe.local.pearnly_assistant = {"session_id": SESSION}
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


class InventoryCard(Base):
    def test_menu_follows_stock_reading(self):
        self.assertEqual(registry.offered()["chat"], ["inventory"])
        STATE["caps"] = set()
        self.assertEqual(registry.offered()["chat"], [])

    def test_asks_the_warehouse_first_with_all_on_top_and_the_view_decided(self):
        found = run.start(SESSION, "inventory")
        self.assertFalse(found["card"]["ready"])   # 仓库必答：卡不会一开就跳到确定
        self.assertEqual(list(self.questions(found)), ["warehouse", "product"])
        self.assertEqual({item["key"]: item["value"] for item in found["card"]["decided"]}, {"view": "position"})
        self.assertEqual([row["code"] for row in self.questions(found)["warehouse"]["options"]], ["all", "WH1", "WH2"])
        self.assertEqual(_codes(run.answer(found["run"], {"warehouse": "WH9"})), {"warehouse": "not offered"})
        self.assertTrue(run.answer(found["run"], {"warehouse": "all"})["card"]["ready"])

    def test_by_product_does_not_ask_for_a_product(self):
        name = run.start(SESSION, "inventory")["run"]
        found = run.answer(name, {"view": "product"})
        self.assertEqual(list(self.questions(found)), ["warehouse"])
        self.assertEqual(self.questions(found)["warehouse"]["options"][0]["code"], "all")

    def test_confirming_exports_once_with_only_the_filters_given_and_files_it(self):
        name = run.start(SESSION, "inventory")["run"]
        found = run.answer(name, {"warehouse": "WH2", "product": "P3"})
        done = run.confirm(name, found["version"])
        run.confirm(name, found["version"])
        # 带图的不管几行都在后台做，卡上等；做的时候就知道对话最多收多大
        self.assertEqual(STATE["exported"], [])
        shown = export_fake.goes_to_the_background(self, run, done, STATE["added"], "pearnly_erp_portal.inventory.stock_sheet.step", "CO-1")
        self.assertEqual(STATE["exported"], [{"warehouse": "WH2", "product": "P3"}])
        self.assertEqual(STATE["limit"], 44 * 1024 ** 2)
        self.assertEqual(STATE["added"], [("stock.xlsx", XLSX)])
        self.assertEqual((shown["status"], shown["files"]), ("entered", [{"file": "F1", "name": "stock.xlsx"}]))
        self.assertIn("CO-1", STATE["acting"])

    def test_a_file_too_big_for_the_conversation_says_why_on_the_card(self):
        found = run.answer(run.start(SESSION, "inventory")["run"], {"warehouse": "all"})
        done = run.confirm(found["run"], found["version"])
        FAKE.jobs["JOB1"].update(status="failed", error="The file is over 44 MB")
        shown = run.view(FAKE.docs[done["run"]])["result"]
        self.assertEqual((shown["status"], shown["reason_text"], STATE["added"]), ("failed", "The file is over 44 MB", []))

    def test_by_product_exports_the_totals_without_a_product(self):
        name = run.start(SESSION, "inventory")["run"]
        found = run.answer(name, {"view": "product", "warehouse": "all"})   # 「全部」= 不带仓库（同页面留空）
        run.confirm(name, found["version"])
        FAKE.work()
        self.assertEqual(STATE["exported"], [{"view": "product"}])

    def test_a_refused_export_goes_back_to_the_warehouse(self):
        STATE["refuse"] = "Not permitted"
        found = run.answer(run.start(SESSION, "inventory")["run"], {"warehouse": "WH1"})
        back = run.confirm(found["run"], found["version"])
        self.assertEqual(back["card"]["returned"]["warehouse"]["text"], "Not permitted")
        self.assertEqual(STATE["added"], [])


class StockLookup(Base):
    def test_one_page_from_the_stock_page_query_with_total_and_next_offset(self):
        found = json.loads(cc_tools.stock_lookup({"search": " item ", "warehouse": "WH1", "limit": 500}))
        self.assertEqual(STATE["overview"], [{"start": 0, "limit": cc_tools.LOOKUP_MAX, "q": "item", "warehouse": "WH1", "view": None}])
        self.assertEqual(STATE["counted"], [{"q": "item", "warehouse": "WH1", "view": None}])
        self.assertEqual((len(found["rows"]), found["total"], found["next_offset"]), (50, 120, 50))
        self.assertEqual(set(found["rows"][0]), set(cc_tools.LOOKUP_KEEP))
        self.assertEqual(STATE["acting"], ["CO-1"])   # 明确在本对话公司下查，不靠工具上下文退回本人当前公司
        last = json.loads(cc_tools.stock_lookup({"offset": 100, "view": "product"}))
        self.assertEqual((len(last["rows"]), "next_offset" in last), (20, False))
        self.assertEqual(STATE["overview"][-1]["view"], "product")

    def test_not_filed_or_refused_reads_nothing(self):
        STATE["filed"] = ""
        self.assertEqual(json.loads(cc_tools.stock_lookup({}))["reason"], cc_tools.NO_COMPANY)
        self.assertEqual(STATE["overview"], [])
        STATE["filed"], STATE["refuse"] = "CO-1", "Not permitted"
        self.assertEqual(json.loads(cc_tools.stock_lookup({})), {"status": "not_read", "reason": "Not permitted"})


class OpenCard(Base):
    def test_opens_the_card_in_this_conversation(self):
        found = json.loads(cc_tools.open_card({"business": "inventory"}))
        self.assertEqual((found["status"], found["run"]), ("opened", "RUN1"))
        self.assertEqual(self.docs["RUN1"].business, "inventory")

    def test_unknown_business_no_conversation_or_refused_opens_nothing(self):
        self.assertEqual(json.loads(cc_tools.open_card({"business": "purchase"}))["reason"], "unknown_business")
        STATE["caps"] = set()
        self.assertEqual(json.loads(cc_tools.open_card({"business": "inventory"}))["status"], "not_opened")
        frappe.local.pearnly_assistant = {}
        self.assertEqual(json.loads(cc_tools.open_card({"business": "inventory"}))["reason"], cc_tools.NOT_IN_CONVERSATION)
        self.assertEqual(self.docs, {})

    def test_every_card_it_opens_is_declared_by_the_product(self):
        import ast

        hooks = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/hooks.py").read_text(encoding="utf-8")
        tree = ast.parse(hooks)
        paths = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                     and any(getattr(t, "id", "") == "pearnly_guides" for t in node.targets))
        declared = {guide["id"] for path in paths for guide in _get_attr(path)}
        self.assertLessEqual(set(cc_tools.CARDS), declared)


if __name__ == "__main__":
    unittest.main()
