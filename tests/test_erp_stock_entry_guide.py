"""ERP 库存四单的引导式（出库、调拨、物料调整、入库；声明 `inventory.cc_stock_guides` + 产品函数 `inventory.stock_guide`）：
用共用引擎 `assistant.guide.run` 真实现走一遍。评估：``docs/work/2026-11-19-cc-guided-stock-entries-评估.md`` 第 11 节。

不连库、不出网：替身 frappe（仓、物料、结存、单据、File 放内存表）；建单服务（`inventory.api.api_create_stock_entry`）、写账前置判定
（`express.api.preflight`）、按台（`inventory.serials`）、对话文件（`assistant.files`）、原件层（`originals.registered`）、当前公司、
权限都是替身。建单服务按 ERP 界面窗口「按行选仓」之后的载荷形状收（行上带 ``warehouse``；调拨单头一出一进）。

断言的是应有状态：
- 菜单：四项各按自己的功能出；代录不出；只对接了 Express 的公司出（MR.ERP、没接账本、还没挂公司都不出，点了也开不了）；
- 步骤：用途只出库、入库有；调入仓只调拨有；增加 / 减少只调整有；单价只入库与调整增加有；日期进「已定」（对话月份里的今天 / 月末）；
- 选项：出库 / 调拨只列有结存的「物料 · 仓库」（调拨只列调出仓的），按原码核；调入仓不能等于调出仓；仓与物料都是推荐排第一、不预选；
- 按台：出库、调整减少逐行选在库的台、入库登记新台、入库退库收回已售的台；台数不等于数量不收；交服务的行带着台；
- 账套：缺簿时问一次（照网页弹窗同一个判定）、记下后第二次不问；不缺就进「已定」；
- 附件：对话里交的文件确定时存成私有登记 File、随建单一起挂（同一键只存一次），超过上限不收；
- 确定前不建单（草稿只是字符串）；确定只建一张（双击、重放、同一键已建过回那一张）；服务拒了退回对应那一步并回滚；
  换了对话公司，引导失效；结果卡：ERP 单号 + Express 写入状态与单号。

    python3 tests/test_erp_stock_entry_guide.py
"""
import contextlib
import datetime
import importlib
import json
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

HOOKS, LOGGED, STATE, TABLES = {}, [], {}, {}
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


# ── 内存表与原生查询替身（只认这里用到的几种写法）──────────────────────────────


def _conditions(filters):
    if isinstance(filters, dict):
        return [(key, *(value if isinstance(value, list) else ["=", value])) for key, value in filters.items()]
    return [tuple(item) for item in filters or ()]


def _test(row, field, op, value):
    have = row.get(field)
    if op == "=":
        return have == value
    if op == "in":
        return have in value
    if op == ">":
        return have is not None and float(have) > float(value)
    if op == "like":
        return str(value).strip("%").casefold() in str(have or "").casefold()
    raise AssertionError(op)


def get_all(doctype, filters=None, fields=None, or_filters=None, order_by=None, limit_page_length=None, pluck=None, **_kwargs):
    rows = [row for row in TABLES.get(doctype, []) if all(_test(row, *cond) for cond in _conditions(filters))]
    if or_filters:
        rows = [row for row in rows if any(_test(row, *cond) for cond in _conditions(or_filters))]
    if order_by and order_by.startswith("product_name"):
        rows.sort(key=lambda row: row.get("product_name") or "")
    rows = rows[:limit_page_length] if limit_page_length else rows
    if pluck:
        return [row[pluck] for row in rows]
    return [{key: row.get(key) for key in fields} if fields else dict(row) for row in rows]


def get_value(doctype, filters, fields=None, as_dict=False):
    filters = filters if isinstance(filters, dict) else {"name": filters}
    rows = get_all(doctype, filters=filters)
    if not rows:
        return None
    row = rows[0]
    if isinstance(fields, (list, tuple)):
        return {key: row.get(key) for key in fields} if as_dict else [row.get(key) for key in fields]
    return row.get(fields or "name")


frappe.get_all = get_all
frappe.get_list = get_all
frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda: STATE["rollbacks"].append(1), get_value=get_value)


def _flt(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, flt=_flt, nowdate=lambda: STATE["today"],
                                     now_datetime=lambda: datetime.datetime(2026, 11, 19, 10, 5, 0))
frappe.publish_realtime = lambda *args, **kwargs: None
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


_module("pearnly_core.assistant.contracts", REALTIME_EVENT="pearnly_assistant_event")
_module("pearnly_core.assistant.write_plan", _iso=lambda moment: moment.isoformat() + "Z")
_module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: capability in STATE["caps"],
        cost_visible=lambda user=None: STATE["cost_visible"])


@contextlib.contextmanager
def _acting(company, user=None):
    STATE["acting"].append(company or "CO-1")
    try:
        yield company or None
    finally:
        STATE["acting"].pop()


_module("pearnly_erp_portal.masters.company", acting=_acting,
        active_company=lambda user=None: STATE["acting"][-1] if STATE["acting"] else "CO-1")
_module("pearnly_erp_portal.inventory.warehouses",
        names_of=lambda company=None, include_inactive=True: [row["name"] for row in TABLES["ERP Warehouse"]
                                                               if row["company"] == (STATE["acting"][-1] if STATE["acting"] else "CO-1")
                                                               and (include_inactive or row["is_active"])],
        label=lambda row: " · ".join(part for part in (row.get("warehouse_code"), row.get("warehouse_name")) if part),
        prefill_for=lambda kind, company, user=None, context=None: STATE["prefills"].append((kind, company)) or {
            "warehouse": STATE["last_warehouse"], "reason": "last"})
_module("pearnly_erp_portal.inventory.documents", PURPOSES={"in": ("return", "other"), "out": ("internal_use", "damage", "other")},
        default_unit_cost=lambda product, warehouse, unit=None: {"P1": "12.50"}.get(product))
_module("pearnly_erp_portal.inventory.attachments", LIMIT=10)
_module("pearnly_erp_portal.products.service")
from pearnly_erp_portal.masters import search_rules as _rules  # noqa: E402  纯逻辑：真规则


def _warehouse_matching(names, text):
    """`warehouses.matching` 的替身：同真实现用 `search_rules` 比仓的字段与显示的「编号 · 名称」。"""
    rows = {row["name"]: row for row in TABLES["ERP Warehouse"]}
    found = _rules.words(" ".join(str(text or "").split()))
    label = sys.modules["pearnly_erp_portal.inventory.warehouses"].label
    return [name for name in names if not found or _rules.row_matches(rows.get(name), text, _rules.WAREHOUSE)
            or _rules.text_matches(label(rows.get(name) or {}), found)]


sys.modules["pearnly_erp_portal.inventory.warehouses"].matching = _warehouse_matching
# `link_search.or_filters` 的替身：真字段（`search_rules.fields`），内存表替身按「包含」比
_or_filters = lambda doctype, text: [
    [field, "like", f"%{' '.join(str(text).split())}%"] for field in _rules.fields(doctype)] if str(text or "").strip() else None
_module("pearnly_erp_portal.express.push", STOCK="ERP Stock Entry")
_module("pearnly_erp_portal.masters.link_search", or_filters=_or_filters,
        masters=lambda doctype, filters, text: (filters, _or_filters(doctype, text)))


def _search_units(doctype=None, txt="", searchfield=None, start=0, page_len=20, filters=None):
    wanted = json.loads(filters) if isinstance(filters, str) else (filters or {})
    status = ["sold", "issued"] if wanted.get("status") == "returnable" else [wanted.get("status") or "in_stock"]
    rows = [row for row in UNITS if row["product"] == wanted.get("product") and row["status"] in status
            and (not wanted.get("warehouse") or row["warehouse"] == wanted["warehouse"])]
    return [(row["name"], row["serial_no"], "") for row in rows][start:start + page_len]


_module("pearnly_erp_portal.inventory.serials", RETURNABLE="returnable", IN_STOCK="in_stock", search_units=_search_units,
        tracked=lambda products, company: {name for name in products if name == "P2"})


def _preflight(doctype, payload, answers=None, name=None):
    STATE["preflights"].append((doctype, json.loads(payload), json.loads(answers) if answers else None))
    if answers:
        STATE["book_saved"] = True
        return {"needed": []}
    if STATE["needs_book"] and not STATE["book_saved"]:
        return {"needed": [{"kind": "doc_book", "subject": "stock|out", "label": "Book",
                            "options": [{"code": "JU", "name": "JU Stock"}, {"code": "JV", "name": "JV Other"}], "current": "JU"}]}
    return {"needed": []}


_module("pearnly_erp_portal.express.api", preflight=_preflight)


def _create(**kwargs):
    from pearnly_erp_portal.express import conversation

    STATE["created"].append(kwargs)
    # 建单、提交那一刻是否带着这段对话（`push.queue` 按它把本对话账套记在单上、后台写账按它准备）
    STATE.setdefault("created_in", []).append(
        (str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or ""), conversation.carried()))
    if STATE.get("refuse"):
        raise ValueError(STATE["refuse"])
    number = len(TABLES["ERP Stock Entry"]) + 1
    row = {"name": f"SE{number}", "doc_no": f"IS{number}", "status": "submitted", "dedupe_key": kwargs.get("dedupe_key"),
           "ledger_state": "queued", "ledger_docnum": "", "ledger_reason": ""}
    TABLES["ERP Stock Entry"].append(row)
    return {"name": row["name"], "doc_no": row["doc_no"], "status": row["status"]}


_module("pearnly_erp_portal.inventory.api", api_create_stock_entry=_create)


def _shrink(content, filename, edge):
    STATE["shrunk"].append((filename, edge))
    return content, filename


_module("pearnly_core.desk.upload", shrink_image=_shrink)


def _attachment(file_id):
    if file_id not in STATE["chat_files"]:
        raise ValueError("This attachment is not in this conversation.")
    STATE["read_files"].append(file_id)
    return f"{file_id}.png", b"png"


_module("pearnly_core.assistant.files", attachment=_attachment,
        attachments=lambda: [{"file_id": key, "filename": STATE["names"].get(key, key + ".png")} for key in STATE["chat_files"]])


def _put(original_id, filename, content, **fields):
    row = {"name": f"FILE-{len(TABLES['File']) + 1}", "file_name": original_id + ".bin", "owner": frappe.session.user}
    TABLES["File"].append(row)
    return types.SimpleNamespace(name=row["name"])


_module("pearnly_core.originals.registered", put=_put)


def _original_id(direction, request_key):
    import hashlib
    import re

    STATE["original_ids"].append((direction, request_key))
    assert re.fullmatch(r"[A-Za-z0-9-]{8,64}", request_key), request_key   # 同网页上传的幂等键写法
    return "ERO-" + hashlib.sha256(f"{direction}|{request_key}".encode()).hexdigest()[:48]


_module("pearnly_erp_portal.recognition.originals", original_id=_original_id)
_module("stock_guide_test_ledger", of=lambda session_id: STATE["ledger_kind"])

_module("pearnly_erp_portal.masters.document_department", kind_of=lambda direction: "stock_" + direction,
        options=lambda company: [{"code": code, "name": name} for code, name in (STATE.get("departments") or {}).items()],
        offered=lambda company, kind, day=None, warehouse=None: (STATE.get("offered") or {}).get((kind, warehouse)))

from pearnly_core.assistant.guide import registry, run  # noqa: E402
from pearnly_erp_portal.inventory import cc_stock_guides, stock_guide  # noqa: E402

SESSION = "S1"
UNITS = [{"name": "U1", "serial_no": "VIN0001", "product": "P2", "warehouse": "WH1", "status": "in_stock"},
         {"name": "U2", "serial_no": "VIN0002", "product": "P2", "warehouse": "WH1", "status": "in_stock"},
         {"name": "U9", "serial_no": "VIN0009", "product": "P2", "warehouse": "WH1", "status": "sold"}]
P1_WH1, P1_WH2, P2_WH1 = "n:WH1|P1", "n:WH2|P1", "s:WH1|P2"


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


def _codes(found):
    return {key: value["code"] for key, value in (found.get("refused") or {}).items()}


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(caps={"stock.out", "stock.transfer", "stock.adjust", "stock.in"}, cost_visible=True, acting=[], prefills=[],
                     last_warehouse="", rollbacks=[], created=[], preflights=[], needs_book=False, book_saved=False,
                     chat_files={"F1", "F2"}, read_files=[], original_ids=[], shrunk=[], names={}, ledger_kind="express_local", today="2026-11-19")
        TABLES.clear()
        TABLES.update({
            "ERP Warehouse": [{"name": "WH1", "warehouse_name": "Main", "warehouse_code": "01", "express_code": "", "company": "CO-1",
                               "is_active": 1},
                              {"name": "WH2", "warehouse_name": "Back", "warehouse_code": "02", "express_code": "", "company": "CO-1",
                               "is_active": 1},
                              {"name": "WH9", "warehouse_name": "Other", "warehouse_code": "09", "express_code": "", "company": "CO-2",
                               "is_active": 1}],
            "ERP Product": [{"name": "P1", "product_name": "Apple", "internal_code": "A01", "base_unit": "pcs", "unit": "pcs",
                             "is_active": 1, "serial_kind": ""},
                            {"name": "P2", "product_name": "Bike", "internal_code": "B01", "base_unit": "unit", "unit": "unit",
                             "is_active": 1, "serial_kind": "vehicle"},
                            {"name": "P3", "product_name": "Cherry", "internal_code": "C01", "base_unit": "kg", "unit": "kg",
                             "is_active": 0, "serial_kind": ""}],
            "ERP Stock Balance": [{"warehouse": "WH1", "product": "P1", "qty_on_hand": 10},
                                  {"warehouse": "WH2", "product": "P1", "qty_on_hand": 3},
                                  {"warehouse": "WH1", "product": "P2", "qty_on_hand": 2},
                                  {"warehouse": "WH2", "product": "P3", "qty_on_hand": 0}],
            "ERP Stock Entry": [], "File": [],
            "ERP Company": [{"name": "CO-1", "company_name": "Flow Trading"}],
        })
        HOOKS.clear()
        HOOKS.update({"pearnly_guides": ["pearnly_erp_portal.inventory.cc_stock_guides.GUIDES"],
                      "pearnly_guide_ledger": ["stock_guide_test_ledger.of"]})
        self.docs, self.clock = {}, [0]
        self.now = {"session_id": SESSION, "mode": "chat", "company": "CO-1", "ledger": "BOOK", "period": "2026-11",
                    "stopped_at": None}
        self.attached = {"F1", "F2"}
        self._saved = {name: getattr(run, name) for name in
                       ("_insert", "_locked", "_save", "_open_runs", "_conversation", "_announce", "_commit_files")}
        run._insert, run._locked, run._save, run._open_runs, run._conversation, run._announce = (
            self.insert, self.locked, self.save, self.open_runs, lambda session_id: dict(self.now), lambda doc: None)
        run._commit_files = lambda session_id, by_step: next(
            (key for key, ids in by_step.items() if any(i not in self.attached for i in ids)), "")
        self.addCleanup(lambda: [setattr(run, name, value) for name, value in self._saved.items()])

    def tick(self):
        self.clock[0] += 1
        return datetime.datetime(2026, 11, 19, 10, 0, self.clock[0])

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

    @staticmethod
    def codes(question):
        return [row["code"] for row in question["options"]]

    def walk(self, business, *answers):
        name = run.start(SESSION, business)["run"]
        found = None
        for given in answers:
            found = run.answer(name, given)
        return name, found


class Declaration(Base):
    def test_four_menu_items_in_more_for_direct_write_on_express_with_every_path_defined(self):
        guides = {guide["id"]: guide for guide in cc_stock_guides.GUIDES}
        self.assertEqual(list(guides), ["stock_out", "stock_transfer", "stock_adjust", "stock_in"])
        self.assertEqual([guide["order"] for guide in guides.values()], [61, 62, 63, 64])
        for guide in guides.values():
            self.assertEqual((guide["icon"], guide["modes"], guide["ledgers"], guide["source"], guide["writes"]),
                             ("boxes", ["chat"], ["express_local", "express_cloud"], "form", True))
            self.assertNotIn("tool", guide)
            self.assertIn("review", guide)
            for key in ("allowed", "draft", "review", "confirm", "result", "note"):
                self.assertTrue(callable(_get_attr(guide[key])), guide[key])
            for step in guide["steps"]:
                for key in ("options", "default", "check", "apply"):
                    if key in step:
                        self.assertTrue(callable(_get_attr(step[key])), step[key])
            rules = {step["key"]: step["rule"] for step in guide["steps"]}
            # 对象每次明选（不记不预选）；日期、账套、单价（同网页带出均价，可改）后台定；部门不出必答题
            self.assertTrue(all(rules[key] == "always" for key in rules if key not in ("day", "warehouse", "book", "prices", "department")), guide["id"])
            self.assertEqual((rules["day"], rules["book"], rules.get("prices", "auto")), ("auto", "auto", "auto"))
        keys = {name: [step["key"] for step in guide["steps"]] for name, guide in guides.items()}
        self.assertEqual([name for name, found in keys.items() if "purpose" in found], ["stock_out", "stock_in"])
        self.assertEqual([name for name, found in keys.items() if "to_warehouse" in found], ["stock_transfer"])
        self.assertEqual([name for name, found in keys.items() if "plus" in found and "minus" in found], ["stock_adjust"])
        self.assertEqual([name for name, found in keys.items() if "prices" in found], ["stock_adjust", "stock_in"])

    def test_each_item_follows_its_own_function_and_none_in_hands_on_entry(self):
        self.assertEqual(registry.offered(), {"chat": ["stock_out", "stock_transfer", "stock_adjust", "stock_in"], "operator": []})
        STATE["caps"] = {"stock.out"}
        self.assertEqual(registry.offered(), {"chat": ["stock_out"], "operator": []})
        STATE["caps"] = set()
        self.assertEqual(registry.offered(), {"chat": [], "operator": []})

    def test_only_companies_on_express_see_them_and_others_cannot_start_them(self):
        for kind, shown in (("express_local", True), ("express_cloud", True), ("mrerp", False), ("none", False),
                            ("no_company", False)):
            STATE["ledger_kind"] = kind
            self.assertEqual(registry.offered(registry.ledger_of(SESSION))["chat"],
                             ["stock_out", "stock_transfer", "stock_adjust", "stock_in"] if shown else [], kind)
        STATE["ledger_kind"] = "none"   # 纯 ERP 公司（没接 Express）：菜单上没有，直接开也拒
        with self.assertRaises(ValueError):
            run.start(SESSION, "stock_out")
        self.assertEqual(self.docs, {})


class Steps(Base):
    def test_first_cards_by_direction_and_the_day_is_decided(self):
        expected = {"stock_out": ["purpose", "warehouse", "rows", "note", "file"],
                    "stock_transfer": ["warehouse", "note", "file"],
                    "stock_adjust": ["warehouse", "plus", "minus", "note", "file"],
                    "stock_in": ["purpose", "warehouse", "rows", "note", "file"]}
        for business, keys in expected.items():
            found = run.start(SESSION, business)
            self.assertEqual(list(self.questions(found)), keys, business)
            decided = {item["key"]: item["value"] for item in found["card"]["decided"]}
            # 调整的增加 / 减少都可不答：还没有物料时账套判定没有要问的，先进「已定」
            self.assertEqual(decided, {"day": "2026-11-19", **({"book": {"ready": "1"}} if business == "stock_adjust" else {})}, business)

    def test_the_day_is_the_month_end_of_another_month_and_must_stay_in_that_month(self):
        self.now["period"] = "2026-10"
        name = run.start(SESSION, "stock_out")["run"]
        self.assertEqual(stock_guide.day_default({"period": "2026-10"})["value"], "2026-10-31")
        self.assertEqual(_codes(run.answer(name, {"day": "2026-11-02"})), {"day": "stock_day_period"})
        self.assertNotIn("refused", run.answer(name, {"day": "2026-10-05"}))

    def test_purposes_are_those_of_the_web_page(self):
        found = run.start(SESSION, "stock_out")
        self.assertEqual(self.codes(self.questions(found)["purpose"]), ["internal_use", "damage", "other"])
        found = run.start(SESSION, "stock_in")
        self.assertEqual(self.codes(self.questions(found)["purpose"]), ["return", "other"])


class Options(Base):
    def test_coded_book_choices_get_their_existing_words_not_the_code(self):
        """账套那一步的子题不带类（页面翻不了）：只给编码的固定选项按 ``guide.option.<类>.<码>`` 出字，翻不出才显示编码（12-15）。"""
        words = {"guide.option.service_vat.accrual": "Accrual basis"}
        item = {"kind": "service_vat"}
        with mock.patch.object(stock_guide.frappe, "_", lambda text: words.get(text, text)):
            self.assertEqual(stock_guide._option_name(item, {"code": "accrual"}), "Accrual basis")
            self.assertEqual(stock_guide._option_name(item, {"code": "odd"}), "odd")
            self.assertEqual(stock_guide._option_name(item, {"code": "accrual", "name": "Given"}), "Given")

    def test_out_lists_every_active_product_by_warehouse_like_the_web_page_without_stock(self):
        found = run.start(SESSION, "stock_out")
        self.assertEqual(self.codes(self.questions(found)["warehouse"]), ["WH1", "WH2"])  # 选项只有本公司的仓
        rows = self.questions(found)["rows"]
        # 同网页出库页的物料下拉：在架物料都能选（结存 0 也能出，服务端允许负库存），照这家公司仓的顺序
        self.assertEqual(self.codes(rows), [P1_WH1, P2_WH1, P1_WH2, "s:WH2|P2"])
        # 网页出库页不取结存：选项只有「物料 · 仓库」，没有结存
        self.assertEqual(rows["options"][0], {"code": P1_WH1, "name": "Apple · 01 · Main"})
        self.assertTrue(STATE["acting"] == [])  # 每次都在本对话公司下执行，出来还原

    def test_several_warehouses_are_asked_with_none_recommended_even_when_one_was_used_last_time(self):
        """用户 12-04「都不推荐默认仓」、D-85：四张库存卡多仓时不标推荐、不预选，记过本人上次的仓也一样；不去问网页的预填。"""
        for last in ("", "WH2"):
            for business in ("stock_out", "stock_transfer", "stock_adjust", "stock_in"):
                with self.subTest(business=business, last=last):
                    STATE.update(last_warehouse=last, prefills=[])
                    found = run.start(SESSION, business)
                    warehouse = self.questions(found)["warehouse"]
                    self.assertEqual((self.codes(warehouse), "preselected" in warehouse, "value" in warehouse), (["WH1", "WH2"], False, False))
                    self.assertNotIn("warehouse", [item["key"] for item in found["card"]["decided"]])
                    self.assertEqual(STATE["prefills"], [])

    def test_the_only_warehouse_is_used_without_asking(self):
        """只有一个启用仓：不问、直接用它，列在「已定」里。"""
        for row in TABLES["ERP Warehouse"]:
            if row["name"] == "WH2":
                row["is_active"] = 0
        for business in ("stock_out", "stock_transfer", "stock_adjust", "stock_in"):
            with self.subTest(business=business):
                found = run.start(SESSION, business)
                self.assertNotIn("warehouse", self.questions(found))
                self.assertEqual({item["key"]: item["value"] for item in found["card"]["decided"]}.get("warehouse"), "WH1")
        name, found = self.walk("stock_out", {"rows": [{"code": P1_WH1, "amount": "1"}], "purpose": "damage"})
        run.confirm(name, found["version"])
        self.assertEqual((STATE["created"][0]["warehouse"], STATE["created"][0]["lines"][0]["warehouse"]), ("WH1", "WH1"))

    def test_the_department_follows_the_warehouse_only_once_one_is_chosen(self):
        """部门的建议可跟仓走（Express 仓绑了部门）：多仓没选仓时不拿哪个仓去定；选了照那个仓定，改仓跟着改；单仓一开卡就照它定。"""
        from pearnly_erp_portal.masters import document_department

        STATE["departments"] = {"D1": "01 · ขาย", "D2": "02 · คลัง"}
        bound = lambda company, kind, day=None, warehouse=None: {"WH1": "D1", "WH2": "D2"}.get(warehouse)  # noqa: E731
        decided = lambda found: {item["key"]: item["value"] for item in found["card"]["decided"]}  # noqa: E731
        with mock.patch.object(document_department, "offered", bound):
            for business in ("stock_out", "stock_in", "stock_adjust"):
                with self.subTest(business=business):
                    STATE["last_warehouse"] = "WH2"
                    first = run.start(SESSION, business)
                    self.assertNotIn(decided(first).get("department"), ("D1", "D2"))
                    self.assertNotIn("department", self.questions(first))
                    self.assertEqual(decided(run.answer(first["run"], {"warehouse": "WH2"})).get("department"), "D2")
                    self.assertEqual(decided(run.answer(first["run"], {"warehouse": "WH1"})).get("department"), "D1")
            for row in TABLES["ERP Warehouse"]:
                if row["name"] == "WH2":
                    row["is_active"] = 0
            self.assertEqual(decided(run.start(SESSION, "stock_out")).get("department"), "D1")

    def test_a_product_without_stock_can_be_issued(self):
        name = run.start(SESSION, "stock_out")["run"]
        self.assertNotIn("refused", run.answer(name, {"warehouse": "WH2", "rows": [{"code": "s:WH2|P2", "amount": "1"}]}))

    def test_codes_are_checked_against_this_company_and_tracking(self):
        name = run.start(SESSION, "stock_out")["run"]
        for code in ("n:WH9|P1", "n:WH2|P3", "n:WH1|P2", "s:WH1|P1", "n:WH1|P9", "WH1|P1"):
            self.assertEqual(_codes(run.answer(name, {"rows": [{"code": code, "amount": "1"}]})), {"rows": "not offered"}, code)
        self.assertEqual(STATE["created"], [])

    def test_search_finds_by_name_or_code(self):
        ctx = {"business": "stock_out", "company": "CO-1", "answers": {"warehouse": "WH1"}}
        self.assertEqual([row["code"] for row in stock_guide.item_options(ctx, txt="b01")["options"]], [P2_WH1, "s:WH2|P2"])
        ctx["business"] = "stock_in"
        self.assertEqual([row["code"] for row in stock_guide.item_options(ctx, txt="apple")["options"]], [P1_WH1, P1_WH2])
        page = stock_guide.item_options(ctx, start=0, page_length=3)
        self.assertEqual(([row["code"] for row in page["options"]], page["more"]), ([P1_WH1, "s:WH1|P2", P1_WH2], True))

    def test_transfer_lists_only_the_source_warehouse_and_another_destination(self):
        name, found = self.walk("stock_transfer", {"warehouse": "WH1"})
        self.assertEqual(self.codes(self.questions(found)["to_warehouse"]), ["WH2"])
        self.assertEqual(self.codes(self.questions(found)["rows"]), [P1_WH1, P2_WH1])
        self.assertEqual(_codes(run.answer(name, {"to_warehouse": "WH1"})), {"to_warehouse": "not offered"})
        self.assertEqual(_codes(run.answer(name, {"rows": [{"code": P1_WH2, "amount": "1"}]})), {"rows": "not offered"})


class Walk(Base):
    def out_to_review(self, **extra):
        return self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "2"}, {"code": P1_WH2, "amount": "1"}],
                                       "purpose": "damage", "note": "broken", **extra})

    def test_review_then_confirm_creates_and_submits_one_entry_with_a_warehouse_per_line(self):
        name, found = self.out_to_review()
        self.assertEqual(found["status"], "reviewing")
        self.assertEqual(STATE["created"], [])                    # 确定之前不建单
        self.assertTrue(self.docs[name].draft.startswith("out@"))
        lines = {line["key"]: line["value"] for line in found["review"]["lines"]}
        self.assertEqual((lines["day"], lines["warehouse"], lines["purpose"], lines["note"]),
                         ("2026-11-19", "01 · Main", "stock.purpose.damage", "broken"))
        rows = found["review"]["tables"][0]["rows"]
        self.assertEqual([(row["name"], row["amount"]) for row in rows], [("Apple · 01 · Main", "2"), ("Apple · 02 · Back", "1")])
        done = run.confirm(name, found["version"])
        self.assertEqual(done["status"], "done")
        made = STATE["created"]
        self.assertEqual(len(made), 1)
        self.assertEqual({key: made[0][key] for key in ("direction", "posting_date", "warehouse", "purpose", "reason", "submit")},
                         {"direction": "out", "posting_date": "2026-11-19", "warehouse": "WH1", "purpose": "damage",
                          "reason": "broken", "submit": 1})
        self.assertEqual(made[0]["lines"], [{"product": "P1", "qty": 2.0, "warehouse": "WH1"},
                                            {"product": "P1", "qty": 1.0, "warehouse": "WH2"}])
        self.assertEqual(made[0]["dedupe_key"], f"cc:guide:{name}:{found['version']}")
        self.assertEqual(made[0]["attachments"], [])
        # 结果卡：ERP 单号；排队写 Express 时页面过一会儿再取
        self.assertEqual((done["result"]["status"], done["result"]["docnum"], done["result"]["wait"]), ("queued", "IS1", True))
        TABLES["ERP Stock Entry"][0].update(ledger_state="written", ledger_docnum="OU6900001")
        self.assertEqual({key: run.view(self.docs[name])["result"][key] for key in ("status", "docnum", "ledger_docnum")},
                         {"status": "entered", "docnum": "IS1 · OU6900001", "ledger_docnum": "OU6900001"})
        # 原因按网页单据页同一张词条表给人看（`express.pending.reason_label`），不直接出码
        from pearnly_erp_portal.express import pending

        TABLES["ERP Stock Entry"][0].update(ledger_state="failed", ledger_reason="express.locked")
        self.assertEqual((run.view(self.docs[name])["result"]["status"], run.view(self.docs[name])["result"]["reason_text"]),
                         ("failed", pending.reason_label("failed", "express.locked")))
        # 停下但会自己再试的（主档在读）：同网页「录入中」，结果卡等着，不是失败
        TABLES["ERP Stock Entry"][0].update(ledger_state="held", ledger_reason="express.masters_reading")
        found = run.view(self.docs[name])["result"]
        self.assertEqual((found["status"], found.get("wait"), found["reason_text"]), ("queued", None, "express.reason.reading"))

    def test_the_department_is_decided_never_asked_and_can_be_changed(self):
        """12-22：公司没有部门时卡上、复核上都不出；有就先定好（建议值或不记）进「已定」，可改。"""
        _name, found = self.out_to_review()
        self.assertNotIn("department", [line["key"] for line in found["review"]["lines"]])
        STATE["departments"] = {"D1": "01 · ขาย", "D2": "02 · คลัง"}
        name, found = self.out_to_review()
        line = next(line for line in found["review"]["lines"] if line["key"] == "department")
        self.assertEqual((line["value"], line["step"]), ("guide.option.department.__none__", "department"))
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][-1]["department"], "", "没有建议：不记")
        STATE["offered"] = {("stock_out", "WH1"): "D2"}
        name, found = self.out_to_review()
        self.assertIn("02 · คลัง", [line["value"] for line in found["review"]["lines"]])
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][-1]["department"], "D2")
        steps = {guide["id"]: [step["key"] for step in guide["steps"]] for guide in cc_stock_guides.GUIDES}
        self.assertEqual({key for key, keys in steps.items() if "department" in keys}, {"stock_out", "stock_transfer", "stock_in", "stock_adjust"})

    def test_the_entry_is_created_inside_this_conversation_so_its_book_goes_on_the_entry(self):
        # 12-03 拼车真机：对话选 TEST2，确定时没带对话，提交排直写时单上没记本对话账套、后台按日期写进了 TEST
        name, found = self.out_to_review()
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created_in"], [(SESSION, SESSION)])
        self.assertIsNone(getattr(frappe.local, "pearnly_assistant", None))   # 出来还原

    def test_the_same_confirm_twice_and_a_replayed_key_create_one_entry(self):
        name, found = self.out_to_review()
        run.confirm(name, found["version"])
        again = run.confirm(name, found["version"])
        self.assertEqual((len(STATE["created"]), again["result"]["docnum"]), (1, "IS1"))
        # 确定办到一半（单已建好、运行没记下）再来一次同一键：回那一张，不再建
        consent = f"guide:{name}:{found['version']}"
        ctx = {"business": "stock_out", "company": "CO-1", "run": name, "answers": {}}
        replay = stock_guide.confirm(ctx, {"day": "2026-11-19", "rows": []}, "", consent)
        self.assertEqual((replay["name"], len(STATE["created"])), ("SE1", 1))

    def test_changing_an_answer_in_review_makes_a_new_draft_and_still_no_entry(self):
        name, found = self.out_to_review()
        first = self.docs[name].draft
        found = run.answer(name, {"rows": [{"code": P1_WH1, "amount": "5"}]}, found["version"])
        self.assertEqual(found["status"], "reviewing")
        self.assertNotEqual(self.docs[name].draft, first)
        self.assertEqual(STATE["created"], [])

    def test_a_refusal_by_the_service_sends_back_to_that_step_and_rolls_back(self):
        name, found = self.walk("stock_transfer", {"warehouse": "WH1"}, {"to_warehouse": "WH2", "rows": [{"code": P1_WH1, "amount": "1"}]})
        self.assertEqual(found["status"], "reviewing")
        made = None
        STATE["refuse"] = "The destination warehouse must differ from the source warehouse"
        made = run.confirm(name, found["version"])
        self.assertEqual((made["outcome"], made["status"]), ("refused", "asking"))
        self.assertEqual(list(made["card"]["returned"]), ["to_warehouse"])
        self.assertIn("to_warehouse", self.questions(made))
        self.assertEqual(STATE["rollbacks"], [1])
        self.assertEqual(STATE["created"][0]["to_warehouse"], "WH2")
        self.assertNotIn("purpose", STATE["created"][0])

    def test_other_refusals_go_back_to_the_products(self):
        name, found = self.out_to_review()
        STATE["refuse"] = "Quantity cannot be 0"
        made = run.confirm(name, found["version"])
        self.assertEqual(list(made["card"]["returned"]), ["rows"])

    def test_a_new_conversation_company_ends_the_guide(self):
        name, _found = self.walk("stock_out", {"warehouse": "WH1"})
        self.now["company"] = "CO-2"
        found = run.answer(name, {"rows": [{"code": P1_WH1, "amount": "1"}]})
        self.assertEqual((found["status"], found["reason"]), ("expired", "company"))
        self.assertEqual(STATE["created"], [])


class Book(Base):
    def test_a_missing_book_is_asked_once_and_remembered_for_the_company(self):
        STATE["needs_book"] = True
        name, found = self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "1"}]})
        book = self.questions(found)["book"]
        self.assertEqual([(q["key"], q["input"], q.get("preselected")) for q in book["questions"]], [("q1", "choice", "JU")])
        self.assertEqual(_codes(run.answer(name, {"book": {"q1": "ZZ"}})), {"book": "not offered"})
        found = run.answer(name, {"book": {"q1": "JU"}})
        self.assertEqual(found["status"], "reviewing")
        answered = [entry for entry in STATE["preflights"] if entry[2]]
        self.assertEqual(answered[0][0], "ERP Stock Entry")
        self.assertEqual(answered[0][2], [{"kind": "doc_book", "subject": "stock|out", "value": "JU"}])
        self.assertEqual((answered[0][1]["direction"], answered[0][1]["lines"]), ("out", [{"product": "P1"}]))
        # 第二次：记住了，不再问（进「已定」）
        _name, found = self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "1"}]})
        self.assertEqual(found["status"], "reviewing")

    def test_no_missing_book_is_decided(self):
        name, found = self.walk("stock_in", {"warehouse": "WH1"})
        self.assertNotIn("book", self.questions(found))
        found = run.answer(name, {"rows": [{"code": P2_WH1, "amount": "1"}]})   # P2 带不出单价：单价照旧要答
        self.assertIn("book", {item["key"] for item in found["card"]["decided"]})
        self.assertIn("prices", self.questions(found))


class Units(Base):
    def test_out_picks_in_stock_units_one_per_quantity(self):
        name, found = self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P2_WH1, "amount": "2"}]})
        units = self.questions(found)["units"]["questions"]
        self.assertEqual([(q["key"], q["input"], [row["code"] for row in q["options"]]) for q in units], [("r1", "multi", ["U1", "U2"])])
        self.assertEqual(_codes(run.answer(name, {"units": {"r1": ["U1"]}})), {"units": "stock_units_mismatch"})
        self.assertEqual(_codes(run.answer(name, {"units": {"r1": ["U9", "U1"]}})), {"units": "not offered"})
        found = run.answer(name, {"units": {"r1": ["U1", "U2"]}})
        self.assertEqual(found["status"], "reviewing")
        self.assertEqual(found["review"]["tables"][0]["rows"][0]["note"], "U1, U2")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][0]["lines"], [{"product": "P2", "qty": 2.0, "warehouse": "WH1",
                                                         "serials": [{"serial": "U1"}, {"serial": "U2"}]}])

    def test_in_registers_new_units_and_a_return_takes_back_sold_ones(self):
        name, found = self.walk("stock_in", {"warehouse": "WH1", "rows": [{"code": P2_WH1, "amount": "2"}]})
        units = self.questions(found)["units"]["questions"]
        # 同网页登记弹窗：每台问主号（必填）、副号、颜色
        self.assertEqual([(q["key"], q["input"], q["required"]) for q in units],
                         [("r1_1", "text", True), ("r1_1_secondary", "text", False), ("r1_1_color", "text", False),
                          ("r1_2", "text", True), ("r1_2_secondary", "text", False), ("r1_2_color", "text", False)])
        self.assertTrue(units[0]["title"].startswith("serial.vehicle.primary 1 · Bike"))
        self.assertTrue(units[1]["title"].startswith("serial.vehicle.secondary 1 · Bike"))
        self.assertTrue(units[2]["title"].startswith("serial.color 1 · Bike"))
        self.assertEqual(_codes(run.answer(name, {"units": {"r1_1": "VINX", "r1_2": "vinx"}})), {"units": "stock_units_mismatch"})
        found = run.answer(name, {"units": {"r1_1": "VIN1001", "r1_1_secondary": "ENG1", "r1_1_color": "Red", "r1_2": "VIN1002"},
                                  "prices": [{"code": P2_WH1, "amount": "800"}]})
        self.assertEqual(found["status"], "reviewing")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][0]["lines"][0]["serials"],
                         [{"serial_no": "VIN1001", "secondary_no": "ENG1", "color": "Red"},
                          {"serial_no": "VIN1002", "secondary_no": "", "color": ""}])
        name, found = self.walk("stock_in", {"purpose": "return", "warehouse": "WH1", "rows": [{"code": P2_WH1, "amount": "1"}]})
        units = self.questions(found)["units"]["questions"]
        self.assertEqual([[row["code"] for row in q["options"]] for q in units], [["U9"]])

    def test_twenty_units_come_in_on_one_card_and_more_than_the_card_takes_is_said_at_the_quantity(self):
        # 限制整改 M12：原来 17 台起（每台三格、最多 50 题）后面的台没有格子可填，台数永远对不上
        name, found = self.walk("stock_in", {"warehouse": "WH1", "rows": [{"code": P2_WH1, "amount": "20"}]})
        self.assertEqual(len(self.questions(found)["units"]["questions"]), 60)
        found = run.answer(name, {"units": {f"r1_{n}": f"VIN{n:04d}" for n in range(1, 21)}, "prices": [{"code": P2_WH1, "amount": "800"}]})
        self.assertEqual(found["status"], "reviewing")
        run.confirm(name, found["version"])
        self.assertEqual(len(STATE["created"][0]["lines"][0]["serials"]), 20)
        for business, step in (("stock_in", "rows"), ("stock_adjust", "plus"), ("stock_adjust", "minus"), ("stock_out", "rows")):
            name, _found = self.walk(business, {"warehouse": "WH1"})
            for amount, want in (("201", {step: "stock_units_limit"}), ("200", {})):
                self.assertEqual(_codes(run.answer(name, {step: [{"code": P2_WH1, "amount": amount}]})), want, (business, amount))

    def test_changing_a_return_into_a_receipt_looks_at_the_quantities_again(self):
        # 收回按行算（每行 200 台）、登记新台按整张单算：改了用途，已填的数量要重新看，不留一题填不完的
        name, _found = self.walk("stock_in", {"purpose": "return", "warehouse": "WH1"})
        rows = [{"code": P2_WH1, "amount": "150"}, {"code": P2_WH1.replace("WH1", "WH2"), "amount": "150"}]
        self.assertEqual(_codes(run.answer(name, {"rows": rows})), {})
        self.assertEqual(_codes(run.answer(name, {"purpose": "other"})), {"purpose": "stock_units_limit"})

    def test_every_unit_in_stock_can_be_picked(self):
        # 原来只列前 200 台
        more = [{"name": f"X{n}", "serial_no": f"X{n}", "product": "P2", "status": "in_stock", "warehouse": "WH1"} for n in range(230)]
        UNITS.extend(more)
        try:
            _name, found = self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P2_WH1, "amount": "1"}]})
            self.assertEqual(len(self.questions(found)["units"]["questions"][0]["options"]), 232)
        finally:
            del UNITS[-len(more):]

    def test_adjust_registers_increases_and_picks_decreases(self):
        name, found = self.walk("stock_adjust", {"warehouse": "WH1", "plus": [{"code": P2_WH1, "amount": "1"}],
                                                 "minus": [{"code": P2_WH1, "amount": "1"}, {"code": P1_WH1, "amount": "3"}]})
        asked = self.questions(found)
        self.assertEqual([q["key"] for q in asked["plus_units"]["questions"]], ["r1_1", "r1_1_secondary", "r1_1_color"])
        self.assertEqual([(q["key"], q["input"]) for q in asked["minus_units"]["questions"]], [("r1", "multi")])
        self.assertIn("prices", asked)
        found = run.answer(name, {"plus_units": {"r1_1": "VIN2001"}, "minus_units": {"r1": ["U2"]}, "prices": [{"code": P2_WH1, "amount": "900"}]})
        self.assertEqual(found["status"], "reviewing")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][0]["lines"], [
            {"product": "P2", "qty": 1.0, "warehouse": "WH1", "unit_cost": "900", "unit_cost_manual": 1, "serials": [{"serial_no": "VIN2001", "secondary_no": "", "color": ""}]},
            {"product": "P2", "qty": -1.0, "warehouse": "WH1", "serials": [{"serial": "U2"}]},
            {"product": "P1", "qty": -3.0, "warehouse": "WH1"}])


class Adjust(Base):
    def test_nothing_to_adjust_is_sent_back_to_the_increase(self):
        name, found = self.walk("stock_adjust", {"warehouse": "WH1"})
        self.assertEqual(found["status"], "asking")
        self.assertEqual(found["card"]["returned"]["plus"]["reason"], "stock_no_lines")
        found = run.answer(name, {"minus": [{"code": P1_WH1, "amount": "4"}]})
        self.assertEqual(found["status"], "reviewing")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][0]["lines"], [{"product": "P1", "qty": -4.0, "warehouse": "WH1"}])

    def test_prices_only_for_increases_decided_for_people_who_see_costs_and_editable(self):
        # 看得到成本、各行都带得出价：单价自动定（进「已定」），复核里列出来、指回那一步；确定照带出价、不算人改过
        name, found = self.walk("stock_adjust", {"warehouse": "WH1", "plus": [{"code": P1_WH2, "amount": "2"}]})
        self.assertEqual(found["status"], "reviewing")
        prices = [table for table in found["review"]["tables"] if table["key"] == "prices"][0]
        self.assertEqual((prices["step"], [(row["code"], row["amount"]) for row in prices["rows"]]), ("prices", [(P1_WH2, "12.50")]))
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][-1]["lines"], [{"product": "P1", "qty": 2.0, "warehouse": "WH2", "unit_cost": "12.50",
                                                          "unit_cost_manual": 0}])
        # 人改了单价（0 也收，赠品等）：只收选了的那几行，记成人改过
        name, found = self.walk("stock_adjust", {"warehouse": "WH1", "plus": [{"code": P1_WH2, "amount": "2"}]})
        self.assertEqual(_codes(run.answer(name, {"prices": [{"code": P1_WH1, "amount": "3"}]})), {"prices": "not offered"})
        found = run.answer(name, {"prices": [{"code": P1_WH2, "amount": "0"}]})
        self.assertEqual(found["status"], "reviewing")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][-1]["lines"][0]["unit_cost_manual"], 1)
        # 看不到成本：没有推荐，照旧要答
        STATE["cost_visible"] = False
        name, found = self.walk("stock_adjust", {"warehouse": "WH1", "plus": [{"code": P1_WH2, "amount": "2"}]})
        self.assertNotIn("preselected", self.questions(found)["prices"])

    def test_one_row_without_a_price_keeps_the_question_and_manual_is_judged_per_row(self):
        # 有一行带不出价（这个仓没进过货）：整题照旧要答，不让那一行悄悄空着过账
        documents = sys.modules["pearnly_erp_portal.inventory.documents"]
        before = documents.default_unit_cost
        documents.default_unit_cost = lambda product, warehouse, unit=None: "12.50" if warehouse == "WH1" else None
        try:
            name, found = self.walk("stock_in", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "1"}, {"code": P1_WH2, "amount": "1"}]})
            self.assertEqual(found["status"], "asking")
            self.assertIn("prices", self.questions(found))
            # 照带出价答的那行不算人改过（同网页），算不出价那行是人填的
            found = run.answer(name, {"prices": [{"code": P1_WH1, "amount": "12.50"}, {"code": P1_WH2, "amount": "8"}]})
            self.assertEqual(found["status"], "reviewing")
            run.confirm(name, found["version"])
        finally:
            documents.default_unit_cost = before
        self.assertEqual([(line["warehouse"], line["unit_cost_manual"]) for line in STATE["created"][-1]["lines"]], [("WH1", 0), ("WH2", 1)])


class Files(Base):
    def test_conversation_files_are_stored_once_and_bound_with_the_entry(self):
        name, found = self.walk("stock_in", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "1"}], "file": ["F1", "F2"]},
                                {"prices": [{"code": P1_WH1, "amount": "10"}]})
        self.assertEqual(found["status"], "reviewing")
        self.assertEqual(TABLES["File"], [])                       # 确定之前不存
        run.confirm(name, found["version"])
        self.assertEqual(STATE["created"][0]["attachments"], ["FILE-1", "FILE-2"])
        self.assertEqual(STATE["created"][0]["lines"], [{"product": "P1", "qty": 1.0, "warehouse": "WH1", "unit_cost": "10",
                                                         "unit_cost_manual": 1}])
        self.assertTrue(all(row["file_name"].startswith("ERO-") and row["owner"] == "a@x" for row in TABLES["File"]))
        # 原件 id 走网页上传同一个公开入口（方向 stock_in，幂等键由这次引导 + 对话文件编号算出）
        self.assertEqual([direction for direction, _key in STATE["original_ids"]], ["stock_in", "stock_in"])
        # 同一次引导同一份文件再存一次：认出上次那条，不再读、不再存
        ctx = {"business": "stock_in", "run": name, "session": SESSION}
        self.assertEqual(stock_guide._stored_files(ctx, ["F1"]), ["FILE-1"])
        self.assertEqual((len(TABLES["File"]), STATE["read_files"]), (2, ["F1", "F2"]))

    def test_files_not_in_this_conversation_and_too_many_are_refused(self):
        name = run.start(SESSION, "stock_out")["run"]
        self.assertEqual(_codes(run.answer(name, {"file": ["F9"]})), {"file": "not in this conversation"})
        self.attached = {f"F{n}" for n in range(11)}
        self.assertEqual(_codes(run.answer(name, {"file": [f"F{n}" for n in range(11)]})), {"file": "stock_files_limit"})


class Photos(Base):
    """逐行的物料图片（岳父 12-27）：不按台管理的各行一题、可不答；确定时缩小存成行图，交给服务的行带着 File 名。"""

    def test_each_plain_line_takes_its_own_photo_and_the_others_go_without(self):
        name, found = self.walk("stock_in", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "1"}, {"code": P1_WH2, "amount": "2"},
                                                                          {"code": P2_WH1, "amount": "1"}]})
        asked = self.questions(found)["photos"]
        # 按台管理的那一行不出（车型、机型，一台一个样）
        self.assertEqual([(sub["key"], sub["input"], sub["required"]) for sub in asked["questions"]], [("p1", "photo", False), ("p2", "photo", False)])
        self.assertEqual([sub["title"] for sub in asked["questions"]], ["Apple · 01 · Main · 1", "Apple · 02 · Back · 2"])
        self.assertFalse(asked["required"])

    def test_photos_are_stored_small_on_confirm_and_sent_with_their_lines(self):
        name, found = self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "2"}, {"code": P1_WH2, "amount": "1"}]},
                                {"photos": {"p2": "F1"}, "file": ["F1"]})
        self.assertEqual(found["status"], "reviewing")
        self.assertEqual({line["key"]: line["value"] for line in found["review"]["lines"]}["photos"], "1")
        self.assertEqual(TABLES["File"], [])
        run.confirm(name, found["version"])
        lines = STATE["created"][0]["lines"]
        self.assertNotIn("photo", lines[0])
        # 同一份文件又是附件又是物料图片：各存一条
        self.assertEqual({lines[1]["photo"], *STATE["created"][0]["attachments"]}, {"FILE-1", "FILE-2"})
        self.assertEqual(STATE["shrunk"], [("F1.png", stock_guide.PHOTO_EDGE)])

    def test_the_same_file_on_two_lines_is_stored_once_per_line(self):
        name, found = self.walk("stock_adjust", {"warehouse": "WH1", "plus": [{"code": P1_WH1, "amount": "2"}], "minus": [{"code": P1_WH2, "amount": "1"}]},
                                {"plus_photos": {"p1": "F1"}, "minus_photos": {"p1": "F1"}})
        run.confirm(name, found["version"])
        self.assertEqual(sorted(line["photo"] for line in STATE["created"][0]["lines"]), ["FILE-1", "FILE-2"])

    def test_a_file_that_is_not_an_image_or_not_here_is_refused(self):
        STATE["names"]["F2"] = "slip.pdf"
        name, _found = self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "2"}]})
        self.assertEqual(_codes(run.answer(name, {"photos": {"p1": "F2"}})), {"photos": "stock_photo_type"})
        self.assertEqual(_codes(run.answer(name, {"photos": {"p1": "F9"}})), {"photos": "not in this conversation"})
        self.assertEqual(_codes(run.answer(name, {"photos": {"p7": "F1"}})), {"photos": "not offered"})

    def test_changing_the_lines_drops_the_photos_chosen_for_them(self):
        name, found = self.walk("stock_out", {"warehouse": "WH1", "rows": [{"code": P1_WH1, "amount": "2"}]}, {"photos": {"p1": "F1"}})
        found = run.answer(name, {"rows": [{"code": P1_WH2, "amount": "1"}]})
        self.assertNotIn("photos", json.loads(self.docs[name].answers))


class Actions(Base):
    """第 2 期：四单卡对已有单的操作（作废 / 提交草稿 / 删草稿 / 添加、移除附件 / 打印），都转调网页库存单页同一组接口。"""

    def setUp(self):
        super().setUp()
        HOOKS["pearnly_guides"] = ["pearnly_erp_portal.inventory.cc_stock_guides.GUIDES", "pearnly_erp_portal.inventory.cc_guide_entries.GUIDES"]
        TABLES["ERP Stock Entry"] = [
            {"name": "SE-OUT-1", "doc_no": "IS1", "direction": "out", "status": "submitted", "posting_date": "2026-11-18",
             "warehouse": "WH1", "lines": [{"product": "P1"}]},
            {"name": "SE-OUT-2", "doc_no": "IS2", "direction": "out", "status": "void", "posting_date": "2026-11-17", "warehouse": "WH1"},
            {"name": "SE-ADJ-D", "doc_no": "IA9", "direction": "adjust", "status": "draft", "posting_date": "2026-11-16",
             "warehouse": "WH1", "lines": [{"product": "P1"}, {"product": "P2"}]},
            {"name": "SE-IN-1", "doc_no": "IR1", "direction": "in", "status": "submitted", "posting_date": "2026-11-15", "warehouse": "WH1"},
            # 历史盘点 AD 单：方向是出库、归物料调整（`entry_kind`），网页在物料调整列表里
            {"name": "SE-AD-OLD", "doc_no": "AD1", "direction": "out", "ref_type": "count", "status": "draft", "posting_date": "2026-11-14",
             "warehouse": "WH1"},
            # 别家公司的出库单：本对话公司的卡上不认
            {"name": "SE-OUT-B", "doc_no": "IS9", "direction": "out", "status": "submitted", "posting_date": "2026-11-18", "warehouse": "WH9"},
        ]
        STATE.update(calls=[], files_on={"SE-ADJ-D": [{"name": "FA", "file_name": "slip.png"}, {"name": "FB", "file_name": "b.pdf"}]},
                      added=[])
        documents = sys.modules["pearnly_erp_portal.inventory.documents"]

        def kind(row):
            return "adjust" if row["direction"] == "adjust" or row.get("ref_type") == "count" else row["direction"]

        def entry_filters(direction=None, **_kwargs):
            # 同网页列表：这种单（调整含 AD 单）、本对话公司的仓
            names = [row["name"] for row in TABLES["ERP Stock Entry"] if kind(row) == direction and row["warehouse"] != "WH9"]
            return [["name", "in", names]], []

        def get_entry(name):
            row = dict(next(row for row in TABLES["ERP Stock Entry"] if row["name"] == name))
            return {**row, "kind": kind(row)}

        documents._entry_filters, documents.get_entry, documents.LIST_FIELDS = entry_filters, get_entry, (
            "name", "doc_no", "direction", "status", "posting_date", "warehouse", "to_warehouse", "reason", "ref_type")
        frappe.db.exists = lambda doctype, name: any(row["name"] == name for row in TABLES.get(doctype, []))
        sys.modules["pearnly_erp_portal.inventory.warehouses"].company_of = lambda name: "CO-2" if name == "WH9" else "CO-1"
        api = sys.modules["pearnly_erp_portal.inventory.api"]

        def call(label):
            def run_it(*args, **kwargs):
                from pearnly_erp_portal.express import conversation

                STATE["calls"].append((label, args, kwargs))
                STATE.setdefault("called_in", []).append(
                    (str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or ""),
                     conversation.carried()))
                if STATE.get("refuse"):
                    raise ValueError(STATE["refuse"])
                return {"ok": True}
            return run_it

        api.api_void_stock_entry = call("void")
        api.api_submit_stock_entry = call("submit")
        api.api_delete_stock_entry_draft = call("delete")
        api.api_add_stock_entry_files = call("add_files")
        api.api_remove_stock_entry_file = call("remove_file")
        sys.modules["pearnly_erp_portal.inventory.attachments"].files = lambda name: STATE["files_on"].get(name, [])
        _module("pearnly_erp_portal.printing.pdf", PDF="application/pdf",
                format_pdf=lambda doctype, name, fmt: STATE["calls"].append(("pdf", (doctype, name, fmt), {})) or b"%PDF")
        files = sys.modules["pearnly_core.assistant.files"]
        files.add_to_conversation = lambda name, content, mime: STATE["added"].append((name, mime)) or f"/mnt/session/uploads/F9/{name}"
        files.resolve = lambda path: path.split("/")[-2]

    def test_a_separate_card_lists_the_actions_and_only_the_ticked_kinds(self):
        self.assertIn("stock_entries", registry.offered()["chat"])
        found = run.start(SESSION, "stock_entries")
        self.assertEqual(list(self.questions(found)), ["action"])
        self.assertEqual(self.codes(self.questions(found)["action"]), ["void", "submit_draft", "delete_draft", "attach", "detach", "print"])
        found = run.answer(found["run"], {"action": "print"})
        self.assertEqual(sorted(self.codes(self.questions(found)["direction"])), ["adjust", "in", "out", "transfer"])   # 四种单都能打印
        STATE["caps"] = {"stock.transfer"}   # 只勾了调拨：照样能打印，哪种单只列调拨
        name = run.start(SESSION, "stock_entries")["run"]
        found = run.answer(name, {"action": "print"})
        self.assertEqual(self.codes(self.questions(found)["direction"]), ["transfer"])
        STATE["caps"] = {"stock.in"}   # 只勾了入库：哪种单只列入库
        name = run.start(SESSION, "stock_entries")["run"]
        found = run.answer(name, {"action": "void"})
        self.assertEqual(self.codes(self.questions(found)["direction"]), ["in"])

    def test_void_lists_only_submitted_of_this_kind_goes_through_allow_and_calls_the_web_void(self):
        name, found = self.walk("stock_entries", {"action": "void"}, {"direction": "out"})
        self.assertEqual(list(self.questions(found)), ["item"])
        self.assertEqual(self.codes(self.questions(found)["item"]), ["SE-OUT-1"])
        self.assertEqual(_codes(run.answer(name, {"item": "SE-IN-1"})), {"item": "not offered"})
        self.assertEqual(_codes(run.answer(name, {"item": "SE-OUT-B"})), {"item": "not offered"})   # 别家公司的单号
        found = run.answer(name, {"item": "SE-OUT-1"})
        self.assertEqual((found["status"], found["consent"]), ("reviewing", "allow"))
        self.assertEqual([line["key"] for line in found["review"]["lines"]], ["action", "direction", "item"])
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["calls"], [("void", (), {"name": "SE-OUT-1"})])
        self.assertEqual(STATE["created"], [])

    def test_a_draft_is_submitted_with_its_own_lines_checked_for_the_book(self):
        name, found = self.walk("stock_entries", {"action": "submit_draft"}, {"direction": "adjust"})
        self.assertEqual(sorted(self.codes(self.questions(found)["item"])), ["SE-AD-OLD", "SE-ADJ-D"])   # 历史 AD 草稿也在、也能选
        self.assertEqual(_codes(run.answer(name, {"item": "SE-AD-OLD"})), {})
        found = run.answer(name, {"item": "SE-ADJ-D"})
        self.assertEqual((found["status"], found.get("consent")), ("reviewing", "confirm"))
        self.assertEqual(STATE["preflights"][-1][1]["lines"], [{"product": "P1"}, {"product": "P2"}])   # 草稿上的明细
        run.confirm(name, found["version"])
        self.assertEqual(STATE["calls"], [("submit", (), {"name": "SE-ADJ-D"})])
        self.assertEqual(STATE["called_in"], [(SESSION, SESSION)])   # 提交草稿也在本对话里（排直写记本对话账套）

    def test_deleting_a_draft_asks_allow_and_reports_one_deleted(self):
        name, found = self.walk("stock_entries", {"action": "delete_draft"}, {"direction": "adjust"}, {"item": "SE-ADJ-D"})
        self.assertEqual(found["consent"], "allow")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["calls"], [("delete", ("SE-ADJ-D",), {})])
        self.assertEqual(done["result"].get("deleted"), 1)

    def test_attach_stores_conversation_files_and_detach_removes_the_picked_ones(self):
        name, found = self.walk("stock_entries", {"action": "attach"}, {"direction": "out"}, {"item": "SE-OUT-1"}, {"file": ["F1"]})
        self.assertEqual(found["status"], "reviewing")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["calls"][-1][0], "add_files")
        self.assertEqual(json.loads(STATE["calls"][-1][1][1]), ["FILE-1"])
        # 移除附件只有草稿（同网页：已提交的只能加不能删）
        name, found = self.walk("stock_entries", {"action": "detach"}, {"direction": "out"})
        self.assertEqual(self.codes(self.questions(found)["item"]), [])
        name, found = self.walk("stock_entries", {"action": "detach"}, {"direction": "adjust"}, {"item": "SE-ADJ-D"})
        self.assertEqual(self.codes(self.questions(found)["files"]), ["FA", "FB"])
        found = run.answer(name, {"files": ["FB"]})
        self.assertEqual(found["consent"], "allow")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["calls"][-1], ("remove_file", ("SE-ADJ-D", "FB"), {}))
        self.assertEqual(done["result"].get("deleted"), 1)

    def test_print_uses_the_web_format_and_files_the_pdf(self):
        name, found = self.walk("stock_entries", {"action": "print"}, {"direction": "out"})
        self.assertEqual(sorted(self.codes(self.questions(found)["item"])), ["SE-OUT-1", "SE-OUT-2"])   # 已提交或已作废
        found = run.answer(name, {"item": "SE-OUT-2"})
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["calls"], [("pdf", ("ERP Stock Entry", "SE-OUT-2", "Pearnly Goods Issue Slip"), {})])
        self.assertEqual(done["result"]["files"], [{"file": "F9", "name": "IS2.pdf"}])

    def test_print_picks_the_format_by_the_entrys_own_direction(self):
        TABLES["ERP Stock Entry"] += [
            {"name": "SE-ADJ-1", "doc_no": "IA1", "direction": "adjust", "status": "submitted", "posting_date": "2026-11-18", "warehouse": "WH1"},
            {"name": "SE-TF-1", "doc_no": "TF1", "direction": "transfer", "status": "submitted", "posting_date": "2026-11-18",
             "warehouse": "WH1", "to_warehouse": "WH2"}]
        next(row for row in TABLES["ERP Stock Entry"] if row["name"] == "SE-AD-OLD")["status"] = "submitted"
        for kind, item, print_format in (("transfer", "SE-TF-1", "Pearnly Stock Transfer"), ("adjust", "SE-ADJ-1", "Pearnly Stock Adjustment"),
                                         ("adjust", "SE-AD-OLD", "Pearnly Goods Issue Slip")):  # 历史盘点 AD 单方向是出库
            STATE["calls"].clear()
            name, found = self.walk("stock_entries", {"action": "print"}, {"direction": kind}, {"item": item})
            run.confirm(name, found["version"])
            self.assertEqual(STATE["calls"], [("pdf", ("ERP Stock Entry", item, print_format), {})])

    def test_an_entry_that_changed_before_confirm_goes_back_and_a_refusal_keeps_the_service_words(self):
        name, found = self.walk("stock_entries", {"action": "void"}, {"direction": "out"}, {"item": "SE-OUT-1"})
        TABLES["ERP Stock Entry"][0]["status"] = "void"   # 网页上刚被别人作废
        back = run.confirm(name, found["version"])
        self.assertIn("item", back["card"]["returned"])
        self.assertEqual(STATE["calls"], [])
        TABLES["ERP Stock Entry"][0]["status"] = "submitted"
        STATE["refuse"] = "stock.countEntryVoid"
        name, found = self.walk("stock_entries", {"action": "void"}, {"direction": "out"}, {"item": "SE-OUT-1"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["item"]["text"], "stock.countEntryVoid")


if __name__ == "__main__":
    unittest.main()
