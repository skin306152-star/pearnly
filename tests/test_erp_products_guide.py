"""ERP 物料卡的引导式：`products.cc_guide` 声明 + `products.guide` 产品函数，用共用引擎 `assistant.guide.run` 真实现走一遍；
`products.cc_tools.products` 打字只读工具；`products.guide.create_inline` 行内新建物料。替身 frappe 与物料页同一组网页函数、分类、
主档按公司口径、Express 锁定字段。

断言的是应有状态：
- 菜单：能管物料的人见「物料」；三种账本的公司都给；代录不给；
- 新建：转调网页 `create_product`，交的字段同网页弹窗（条码 / 二维码一格按码型落一列、另一列清空；VAT 是 1 / 0；分类给了才交）；
  没名称时复核卡挡住（网页同一句）；
- 编辑：选项是网页列表同一个查询（本对话公司下、服务端搜索翻页、含已停用）；子题下是现值；只交答了的格；状态改了才调
  资料与状态一次存（`update_product` 带 ``is_active``，12-24）；改成停用画成允许卡；
- 锁定字段：Express 同步来的物料，Express 里有的那几格不出题、状态只给现在那一个；绕过来交锁定格时服务端拒，原因原样退回；
- 分类：新建 / 改名 / 停用转调分类小弹窗同一组；重名的拒、原因退回名称那一步；
- 隔离：别家公司的 Express 档列不出、核码不过、确定退回；本人不能用的对话公司拒；没权限时网页函数拒；
- 打字工具只读；行内新建物料在给定公司下转调同一个 `create_product`。

    python3 tests/test_erp_products_guide.py
"""
import contextlib
import datetime
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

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
PRODUCT, CATEGORY = "ERP Product", "ERP Product Category"
TABLES = {PRODUCT: "products", CATEGORY: "categories"}
LOCKED = ("product_name", "code", "internal_code", "barcode", "qr_payload", "base_unit", "unit", "unit_price", "is_active")


def _exists(doctype, name):
    return bool(name) and name in STATE[TABLES[doctype]]


def _get_value(doctype, name, fields, as_dict=False):
    row = STATE[TABLES[doctype]].get(name)
    if row is None:
        return None
    if isinstance(fields, str):
        return row.get(fields)
    picked = {field: row.get(field) for field in fields}
    return picked if as_dict else tuple(picked.values())


def _get_list(doctype, filters=None, fields=None, order_by=None, limit_start=0, limit_page_length=20):
    assert doctype == CATEGORY and limit_page_length, "categories are read a page at a time"
    rows = sorted(STATE["categories"].values(), key=lambda row: row["category_name"])
    for key, test in (filters or {}).items():
        if isinstance(test, list) and test[0] == "in":
            rows = [row for row in rows if row[key] in test[1]]
        elif isinstance(test, list) and test[0] == "like":
            rows = [row for row in rows if test[1].strip("%").casefold() in row[key].casefold()]
        else:
            rows = [row for row in rows if row[key] == test]
    return [{field: row[field] for field in fields} for row in rows[limit_start:limit_start + limit_page_length]]


frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda: STATE["rollbacks"].append(1), exists=_exists,
                                  get_value=_get_value)
frappe.get_list = _get_list
frappe.utils = types.SimpleNamespace(get_datetime=lambda value: value, now_datetime=lambda: datetime.datetime(2026, 11, 30, 10, 5))
frappe.publish_realtime = lambda *args, **kwargs: None
sys.modules["frappe"] = frappe


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


def _require(capability):
    if capability not in STATE["caps"]:
        raise PermissionError("Not permitted")


_module("pearnly_core.assistant.contracts", REALTIME_EVENT="pearnly_assistant_event")
_module("pearnly_core.assistant.write_plan", _iso=lambda moment: moment.isoformat() + "Z")
_module("pearnly_core.assistant.direct_push")
_module("pearnly_core.assistant.projects", of_session=lambda session: ("CO-1", "2026-11"))
_module("pearnly_erp_portal.masters.cc_service")
_module("pearnly_erp_portal.masters.company_notes")
_module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: capability in STATE["caps"], require=_require)


@contextlib.contextmanager
def _acting(company, user=None):
    if company and company not in STATE["allowed"]:
        raise PermissionError("Not permitted")
    STATE["acting"].append(company)
    try:
        yield company or None
    finally:
        STATE["acting"].pop()


_module("pearnly_erp_portal.masters.company", acting=_acting, allowed_companies=lambda user=None: list(STATE["allowed"]),
        unit_tracking=lambda company: company in STATE.get("unit_companies", ()),
        company_type=lambda company: "vehicle" if company in STATE.get("unit_companies", ()) else "")
_module("pearnly_erp_portal.masters.access", OWNER="express_company",
        usable=lambda owner, company: not owner or not company or owner == company)
_module("pearnly_erp_portal.masters.cc_tools", filed=lambda: STATE["acting"][-1] if STATE["acting"] else "")


def _visible():
    """网页列表的权限钩子：本地档 + 当前公司（acting）的 Express 档。"""
    company = STATE["acting"][-1] if STATE["acting"] else ""
    return [row for row in STATE["products"].values() if not row.get("express_company") or row["express_company"] == company]


def _labelled(row):
    out = dict(row)
    out["category_name"] = (STATE["categories"].get(row.get("category")) or {}).get("category_name", "")
    return out


def list_products(*, search=None, include_inactive=False, start=0, limit=50, **_kwargs):
    _require("products.view")
    STATE["listed"].append((search, include_inactive, start, limit))
    rows = [row for row in _visible() if include_inactive or row["is_active"]]
    rows = [row for row in rows if not search or search.casefold() in (row["product_name"] + row["code"]).casefold()]
    rows.sort(key=lambda row: row["product_name"])
    return [_labelled(row) for row in rows[start:start + limit]]


def count_products(*, search=None, include_inactive=False, **_kwargs):
    return len(list_products(search=search, include_inactive=include_inactive, limit=10_000))


def _get(name):
    row = STATE["products"].get(name)
    if row is None:
        raise LookupError("Product not found")
    if row.get("express_company") and row["express_company"] not in STATE["allowed"]:
        raise PermissionError("Not permitted")
    return row


def get_product(name):
    _require("products.view")
    return {**_labelled(_get(name)), "units": []}


def create_product(**fields):
    _require("products.manage")
    if STATE.get("refuse"):
        raise ValueError(STATE["refuse"])
    STATE["writes"].append(("create", None, dict(fields), list(STATE["acting"])))
    return {"name": "P-NEW"}


def update_product(name, **changes):
    _require("products.manage")
    row = _get(name)
    if row.get("express_code") and any(key in LOCKED and changes[key] != row.get(key) for key in changes):
        raise ValueError("Maintained in Express")          # `express.locks.guard` 同一份清单
    STATE["writes"].append(("update", name, dict(changes)))
    return {"name": name}


def set_active(name, active):
    _require("products.manage")
    row = _get(name)
    if row.get("express_code") and bool(active) != bool(row["is_active"]):
        raise ValueError("Maintained in Express")
    STATE["writes"].append(("active", name, active))
    return {"name": name, "is_active": bool(active)}


_module("pearnly_erp_portal.products.service", DOCTYPE=PRODUCT, list_products=list_products, count_products=count_products,
        get_product=get_product, create_product=create_product, update_product=update_product, set_active=set_active)


def _cat_create(category_name):
    _require("products.manage")
    if any(row["category_name"] == category_name for row in STATE["categories"].values()):
        raise ValueError("This category already exists")
    STATE["writes"].append(("category", None, category_name))
    return {"name": "CAT-NEW", "category_name": category_name, "is_active": 1}


def _cat_update(name, *, category_name=None, is_active=None):
    _require("products.manage")
    STATE["writes"].append(("category", name, category_name, is_active))
    return {"name": name, "category_name": category_name or STATE["categories"][name]["category_name"]}


_module("pearnly_erp_portal.products.categories", create=_cat_create, update=_cat_update,
        spec=lambda label, attribute: " · ".join(part for part in (label, attribute) if part))

FILES = {"F1": ("items.xlsx", b"XLSX"), "F2": ("units.xlsx", b"UNITS")}


def _attachment(file_id):
    if STATE["session_seen"] is not None:
        STATE["session_seen"].append(frappe.local.pearnly_assistant.get("session_id"))
    return FILES[file_id]


_module("pearnly_core.assistant.files", attachment=_attachment)


def _parse_products(data, aliases):
    if STATE.get("bad_file"):
        raise ValueError("not_a_workbook")
    return [{"product_name": "A"}, {"product_name": "B"}], [{"row": 4, "error": "name_required"}]


def _import_products(data):
    _require("products.manage")
    STATE["imported"].append(data)
    return {"created": 2, "failed": 1, "errors": [{"row": 4, "error": "A product needs a name"}]}


_module("pearnly_erp_portal.products.workbook", parse_workbook=_parse_products, header_aliases=lambda labels: labels)
sys.modules["pearnly_erp_portal.products.service"].__dict__.update(
    _label_texts=lambda: {}, IMPORT_BAD_FILE="That file could not be read; please use the template",
    IMPORT_ERRORS={"not_a_workbook": "That file is not an Excel workbook"}, import_products=_import_products)


def _turn_on(product, units, kind=None):
    STATE["writes"].append(("serials", product, len(units), kind, list(STATE["acting"])))
    return {"name": product, "track_serial": 1, "registered": len(units)}


_module("pearnly_erp_portal.inventory.serials", parse_workbook=lambda data: [{"serial_no": "V1"}, {"serial_no": "V2"}],
        turn_on=_turn_on)

from pearnly_core.assistant.guide import registry, run  # noqa: E402
from pearnly_erp_portal.products import cc_guide, cc_tools, guide  # noqa: E402

SESSION = "S1"


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


def _product(name, title, **extra):
    return {"name": name, "product_name": title, "code": f"C-{name}", "internal_code": "", "express_code": "", "barcode": "",
            "qr_payload": "", "unit": "pc", "base_unit": "pc", "unit_price": 0, "price_set": 0, "default_cost": 0, "cost_set": 0,
            "min_stock": None, "vat_applicable": 1, "attribute": "", "category": "", "is_active": 1, "express_company": "", **extra}


def _codes(found):
    return {key: value["code"] for key, value in found["refused"].items()}


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(caps={"products.view", "products.manage"}, allowed={"CO-1", "CO-2"}, acting=[], listed=[], writes=[],
                     rollbacks=[], imported=[], session_seen=[],
                     categories={"CAT-1": {"name": "CAT-1", "category_name": "Tyres", "is_active": 1},
                                 "CAT-2": {"name": "CAT-2", "category_name": "Old stuff", "is_active": 0}},
                     products={row["name"]: row for row in [
                         _product("P-1", "Brake pad", barcode="885001", unit_price=120, price_set=1, category="CAT-1"),
                         _product("P-2", "Chain", is_active=0),
                         _product("P-X", "Synced oil", express_code="OIL01", internal_code="OIL01", express_company="CO-1",
                                  unit_price=250, price_set=1),
                         _product("P-9", "Other co oil", express_code="OIL09", express_company="CO-2"),
                         *[_product(f"P-L{n:02d}", f"Local {n:02d}") for n in range(30)]]})
        HOOKS["pearnly_guides"] = ["pearnly_erp_portal.products.cc_guide.GUIDES"]
        self.docs, self.clock = {}, [0]
        self.now = {"session_id": SESSION, "mode": "chat", "company": "CO-1", "ledger": "BOOK", "period": "2026-11",
                    "stopped_at": None}
        run._insert, run._locked, run._save, run._open_runs, run._conversation, run._announce = (
            self.insert, self.locked, self.save, self.open_runs, lambda session_id: dict(self.now), lambda doc: None)
        saved = run._commit_files
        run._commit_files = lambda session_id, by_step: next(
            (key for key, ids in by_step.items() if any(i not in FILES for i in ids)), "")
        self.addCleanup(lambda: setattr(run, "_commit_files", saved))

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

    @staticmethod
    def subs(found, step="fields"):
        return {sub["key"]: sub for sub in Base.questions(found)[step]["questions"]}

    @staticmethod
    def lines(found):
        return {line["key"]: line["value"] for line in found["review"]["lines"]}

    def walk(self, *answers):
        name = run.start(SESSION, "products")["run"]
        found = None
        for given in answers:
            found = run.answer(name, given)
        return name, found


class Declaration(Base):
    def test_every_dotted_path_points_at_a_function(self):
        for found in cc_guide.GUIDES:
            for step in found["steps"]:
                for key in ("options", "default", "check", "apply", "facts"):
                    if key in step:
                        self.assertTrue(callable(_get_attr(step[key])), step[key])
            for key in ("allowed", "draft", "review", "confirm", "result"):
                self.assertTrue(callable(_get_attr(found[key])), found[key])

    def test_the_menu_follows_the_product_manage_right_on_every_ledger(self):
        self.assertEqual(registry.offered()["chat"], ["products"])
        self.assertEqual(registry.offered()["operator"], [])          # 代录不做主档
        self.assertEqual(cc_guide.GUIDES[0]["ledgers"], ["express_local", "express_cloud", "mrerp"])   # 物料页不按账本隐藏新建
        STATE["caps"].discard("products.manage")
        self.assertEqual(registry.offered()["chat"], [])


class NewProduct(Base):
    def test_a_new_product_sends_the_page_dialog_fields(self):
        name, found = self.walk({"action": "new"})
        asked = self.questions(found)
        self.assertEqual(list(asked), ["fields", "category"])
        subs = self.subs(found)
        self.assertEqual(list(subs), ["code_value", "product_name", "attribute", "internal_code", "unit", "base_unit",
                                      "unit_price", "default_cost", "min_stock", "vat_applicable", "image_url", "stock_card"])
        self.assertEqual([(subs[key]["input"], subs[key]["required"]) for key in ("image_url", "stock_card")], [("photo", False)] * 2)
        self.assertTrue(subs["product_name"]["required"])
        self.assertFalse(subs["unit"]["required"])
        self.assertNotIn("facts", subs["unit"])
        self.assertEqual([row["code"] for row in asked["category"]["options"]], ["CAT-1"])   # 只列在用的分类
        found = run.answer(name, {"fields": {"product_name": "  Spark  plug ", "code_value": "QR 中文 1", "unit": "box",
                                             "unit_price": "45.50", "vat_applicable": "0"}, "category": "CAT-1"})
        self.assertEqual(found["status"], "reviewing")
        self.assertEqual(found["consent"], "confirm")
        self.assertEqual(self.lines(found)["category"], "Tyres")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("create", None, {
            "product_name": "Spark plug", "qr_payload": "QR 中文 1", "barcode": "", "unit": "box", "unit_price": "45.50",
            "vat_applicable": 0, "category": "CAT-1"}, ["CO-1"])])
        self.assertEqual((done["result"]["status"], done["result"]["docnum"]), ("entered", "Spark plug"))
        self.assertEqual(STATE["acting"], [])

    def test_the_two_pictures_are_stored_and_sent_like_the_page_does(self):
        """物料图片、库存卡（用户 01-02）：同物料页弹窗，可不答；交了的存好再交地址，文件编号不落进物料。"""
        from pearnly_erp_portal.products import guide

        stored = []
        keep = mock.Mock(photos_check=lambda ctx, given: "stock_photo_type" if "file_bad" in given.values() else "",
                         photo_names=lambda ctx: {"file_a": "a.jpg", "file_b": "b.jpg"},
                         item_photos=lambda ctx, given: stored.append(given) or {key: f"/private/files/{one}" for key, one in given.items()})
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.inventory.stock_guide": keep}), \
                mock.patch.object(sys.modules["pearnly_erp_portal.inventory"], "stock_guide", keep, create=True):
            ctx = {"session": SESSION, "answers": {}}
            self.assertEqual(guide.photos_check(ctx, {"stock_card": "file_bad"}), "stock_photo_type")
            self.assertEqual(guide.photos_check(ctx, {"product_name": "Nut"}), "")
            values = {"action": "new", "fields": {"product_name": "Nut", "image_url": "file_a", "stock_card": "file_b"}}
            self.assertEqual(guide._payload(values), {"product_name": "Nut"})
            self.assertEqual(guide._stored_photos(ctx, values), {"image_url": "/private/files/file_a", "stock_card": "/private/files/file_b"})
            self.assertEqual(guide._stored_photos(ctx, {"action": "edit", "changes": {"unit": "box"}}), {})
        self.assertEqual(stored, [{"image_url": "file_a", "stock_card": "file_b"}])

    def test_a_barcode_shaped_code_goes_to_the_barcode_column(self):
        name, found = self.walk({"action": "new"}, {"fields": {"product_name": "Nut", "code_value": "8850012"}})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"][0][2], {"product_name": "Nut", "barcode": "8850012", "qr_payload": ""})

    def test_the_name_is_required_on_a_new_product(self):
        name = run.start(SESSION, "products")["run"]
        found = run.answer(name, {"action": "new"})
        self.assertTrue(self.questions(found)["fields"]["required"])
        self.assertEqual(_codes(run.answer(name, {"fields": {"unit": "pc"}})), {"fields": "incomplete"})
        values = {"action": "new", "fields": {"unit": "pc"}}             # 绕过来的：复核卡同样挡住（网页同一句）
        found = guide.review({"company": "CO-1", "answers": values}, "d")
        self.assertEqual((found["ready"], found["problem_text"]), (False, "A product needs a name"))

    def test_a_disabled_category_is_not_accepted(self):
        name = run.start(SESSION, "products")["run"]
        run.answer(name, {"action": "new"})
        self.assertEqual(_codes(run.answer(name, {"category": "CAT-2", "fields": {"product_name": "X"}})), {"category": "not offered"})

    def test_a_code_taken_comes_back_to_the_fields_with_the_page_sentence(self):
        STATE["refuse"] = "This barcode already exists"
        name, found = self.walk({"action": "new"}, {"fields": {"product_name": "Nut", "code_value": "885001"}})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["fields"]["text"], "This barcode already exists")
        self.assertEqual(STATE["rollbacks"], [1])


class EditProduct(Base):
    def test_options_are_the_page_list_of_this_company_with_search_paging_and_disabled_ones(self):
        found = guide.product_options({"company": "CO-1", "answers": {}}, page_length=20)
        codes = [row["code"] for row in found["options"]]
        self.assertEqual((len(codes), found["more"]), (20, True))
        self.assertEqual(STATE["listed"][-1], (None, True, 0, 21))
        page = guide.product_options({"company": "CO-1", "answers": {}}, txt="o", page_length=50)
        codes = [row["code"] for row in page["options"]]
        self.assertIn("P-X", codes)
        self.assertNotIn("P-9", codes)                                  # 别家公司的 Express 档列不出
        self.assertEqual(dict((row["code"], row.get("note")) for row in guide.product_options(
            {"company": "CO-1", "answers": {}}, txt="chain")["options"])["P-2"], "C-P-2 · product.inactive")

    def test_editing_shows_current_values_and_sends_only_the_answered_fields(self):
        name, found = self.walk({"action": "edit"})
        self.assertEqual(list(self.questions(found)), ["product"])
        found = run.answer(name, {"product": "P-1"})
        asked = self.questions(found)
        self.assertEqual(list(asked), ["changes", "category", "status"])
        self.assertFalse(asked["changes"]["required"])
        self.assertTrue(asked["status"]["required"])
        subs = self.subs(found, "changes")
        self.assertEqual((subs["code_value"]["facts"], subs["unit_price"]["facts"], subs["vat_applicable"]["facts"]),
                         (["885001"], ["120"], ["express.option.yes"]))
        self.assertNotIn("facts", subs["default_cost"])                 # 没设过的成本没有现值（不是 0）
        self.assertFalse(subs["product_name"]["required"])
        self.assertEqual((asked["category"]["preselected"], asked["status"]["preselected"]), ("CAT-1", "active"))
        found = run.answer(name, {"changes": {"unit_price": "130", "code_value": "885001"}, "status": "active"})
        self.assertEqual(found["consent"], "confirm")
        self.assertEqual(self.lines(found)["product"], "Brake pad")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("update", "P-1", {"unit_price": "130", "barcode": "885001"})])   # 没动过的码写回原列
        self.assertEqual(done["result"]["docnum"], "Brake pad")

    def test_turning_a_product_off_draws_the_allow_card_and_is_saved_with_the_other_changes(self):
        name, found = self.walk({"action": "edit"}, {"product": "P-1"}, {"status": "inactive"})
        self.assertEqual(found["consent"], "allow")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("update", "P-1", {"is_active": 0})])

    def test_editing_a_disabled_product_and_keeping_it_disabled_is_not_an_allow_card(self):
        name, found = self.walk({"action": "edit"}, {"product": "P-2"})
        status = self.questions(found)["status"]
        self.assertEqual(({row["code"] for row in status["options"]}, status["preselected"]),
                         ({"active", "still_inactive"}, "still_inactive"))
        found = run.answer(name, {"changes": {"attribute": "Steel"}, "status": "still_inactive"})
        self.assertEqual(found["consent"], "confirm")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("update", "P-2", {"attribute": "Steel"})])   # 状态没变，不带 is_active

    def test_turning_one_back_on_is_a_plain_confirm(self):
        name, found = self.walk({"action": "edit"}, {"product": "P-2"}, {"status": "active"})
        self.assertEqual(found["consent"], "confirm")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("update", "P-2", {"is_active": 1})])


class LockedFields(Base):
    def test_a_synced_product_asks_only_the_erp_own_fields_and_keeps_its_status(self):
        name, found = self.walk({"action": "edit"}, {"product": "P-X"})
        self.assertEqual(list(self.subs(found, "changes")), ["attribute", "default_cost", "min_stock", "vat_applicable", "image_url", "stock_card"])
        self.assertEqual([row["code"] for row in self.questions(found)["status"]["options"]], ["active"])
        found = run.answer(name, {"changes": {"min_stock": "5", "attribute": "1L"}, "status": "active"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("update", "P-X", {"attribute": "1L", "min_stock": "5"})])

    def test_a_locked_field_cannot_be_answered(self):
        name = run.start(SESSION, "products")["run"]
        run.answer(name, {"action": "edit"})
        run.answer(name, {"product": "P-X"})
        self.assertEqual(_codes(run.answer(name, {"changes": {"product_name": "Renamed"}})), {"changes": "not offered"})
        self.assertEqual(_codes(run.answer(name, {"status": "inactive"})), {"status": "not offered"})

    def test_a_locked_change_slipped_through_is_refused_by_the_page_function(self):
        values = {"action": "edit", "product": "P-X", "changes": {"unit_price": "1"}}
        back = guide.confirm({"company": "CO-1", "answers": values}, values, "", "confirm")
        self.assertEqual(back, {"returned": {"changes": {"reason": "product_refused", "text": "Maintained in Express"}}})
        self.assertEqual(STATE["writes"], [])


class Categories(Base):
    def test_a_new_category_uses_the_category_dialog_function(self):
        name, found = self.walk({"action": "category_new"})
        self.assertEqual(list(self.questions(found)), ["group_name"])
        found = run.answer(name, {"group_name": "Filters"})
        self.assertEqual(self.lines(found)["group_name"], "Filters")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("category", None, "Filters")])
        self.assertEqual(done["result"]["docnum"], "Filters")

    def test_renaming_and_disabling_a_category(self):
        name, found = self.walk({"action": "category_edit"})
        self.assertEqual([row["code"] for row in self.questions(found)["group"]["options"]], ["CAT-2", "CAT-1"])   # 含已停用
        found = run.answer(name, {"group": "CAT-1"})
        asked = self.questions(found)
        self.assertEqual((asked["group_name"]["preselected"], asked["status"]["preselected"]), ("Tyres", "active"))
        found = run.answer(name, {"group_name": "Tyres & tubes", "status": "inactive"})
        self.assertEqual(found["consent"], "allow")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("category", "CAT-1", "Tyres & tubes", 0)])

    def test_a_duplicate_name_comes_back_to_the_name(self):
        name, found = self.walk({"action": "category_new"}, {"group_name": "Tyres"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["group_name"]["text"], "This category already exists")


class Isolation(Base):
    def test_another_companys_synced_product_is_not_accepted(self):
        name = run.start(SESSION, "products")["run"]
        run.answer(name, {"action": "edit"})
        self.assertEqual(_codes(run.answer(name, {"product": "P-9"})), {"product": "not offered"})

    def test_the_other_company_sees_its_own_synced_product(self):
        found = guide.product_options({"company": "CO-2", "answers": {}}, txt="other")
        self.assertEqual([row["code"] for row in found["options"]], ["P-9"])

    def test_a_conversation_company_the_user_cannot_use_is_refused(self):
        with self.assertRaises(PermissionError):
            guide.product_options({"company": "CO-7", "answers": {}})

    def test_a_product_moved_out_of_reach_meanwhile_goes_back_to_the_pick(self):
        name, found = self.walk({"action": "edit"}, {"product": "P-1"}, {"changes": {"unit": "set"}, "status": "active"})
        STATE["products"]["P-1"]["express_company"] = "CO-2"
        back = run.confirm(name, found["version"])
        self.assertIn("product", back["card"]["returned"])
        self.assertEqual(STATE["writes"], [])

    def test_without_the_right_nothing_is_written(self):
        name, found = self.walk({"action": "new"}, {"fields": {"product_name": "X"}})
        STATE["caps"].discard("products.manage")
        with self.assertRaises(PermissionError):
            run.confirm(name, found["version"])                         # 引擎按菜单同一判据拒
        self.assertEqual(STATE["writes"], [])

    def test_the_page_function_refusal_comes_back_with_its_reason(self):
        values = {"action": "new", "fields": {"product_name": "X"}}
        STATE["caps"].discard("products.manage")
        back = guide.confirm({"company": "CO-1", "answers": values}, values, "", "confirm")
        self.assertEqual(back["returned"]["fields"]["text"], "Not permitted")


class Import(Base):
    def test_import_reads_the_conversation_file_reviews_the_row_count_and_calls_the_page_import(self):
        name, found = self.walk({"action": "import"})
        self.assertEqual(list(self.questions(found)), ["file"])
        found = run.answer(name, {"file": ["F1"]})
        self.assertEqual(found["status"], "reviewing")
        lines = self.lines(found)
        self.assertEqual((lines["file"], lines["rows"]), ("items.xlsx", "3"))
        self.assertEqual(STATE["writes"], [])                        # 复核前不写
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["imported"], [b"XLSX"])                # 网页同一个 import_products，同一份字节
        self.assertEqual(set(STATE["session_seen"]), {SESSION})       # 只按本对话取文件
        self.assertEqual(done["result"]["docnum"], "product.notice.imported")
        self.assertEqual(done["result"]["reason_text"], "guide.products.skipped · 4: A product needs a name")

    def test_an_unreadable_file_stops_the_review_with_the_page_sentence(self):
        STATE["bad_file"] = True
        name, found = self.walk({"action": "import"}, {"file": ["F1"]})
        self.assertEqual((found["review"]["ready"], found["review"]["problem_text"]),
                         (False, "That file is not an Excel workbook"))

    def test_one_file_at_a_time(self):
        name = run.start(SESSION, "products")["run"]
        run.answer(name, {"action": "import"})
        self.assertEqual(_codes(run.answer(name, {"file": ["F1", "F2"]})), {"file": "products_one_file"})

    def test_unit_registration_is_only_for_unit_tracking_companies(self):
        codes = [row["code"] for row in guide.action_options({"company": "CO-1", "answers": {}})["options"]]
        self.assertNotIn("serial_import", codes)
        STATE["unit_companies"] = {"CO-1"}
        codes = [row["code"] for row in guide.action_options({"company": "CO-1", "answers": {}})["options"]]
        self.assertIn("serial_import", codes)

    def test_unit_registration_turns_tracking_on_with_the_file_units(self):
        STATE["unit_companies"] = {"CO-1"}
        name, found = self.walk({"action": "serial_import"}, {"product": "P-1"})
        asked = self.questions(found)
        self.assertEqual((list(asked), asked["kind"]["preselected"]), (["kind", "file"], "vehicle"))
        found = run.answer(name, {"kind": "device", "file": ["F1"]})
        self.assertEqual(self.lines(found)["rows"], "2")
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("serials", "P-1", 2, "device", ["CO-1"])])   # 在本对话公司下认仓
        self.assertIn("serial.track · 2", done["result"]["docnum"])


class ImportRefusals(Base):
    def test_a_unit_shortfall_comes_back_as_plain_text(self):
        STATE["unit_companies"] = {"CO-1"}
        name, found = self.walk({"action": "serial_import"}, {"product": "P-1"}, {"kind": "vehicle", "file": ["F2"]})
        serials = sys.modules["pearnly_erp_portal.inventory.serials"]
        before = serials.turn_on
        serials.turn_on = lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("Main &amp; Co · CO-1: 2 / 3<br>Store B: 0 / 1"))
        self.addCleanup(setattr, serials, "turn_on", before)
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["file"]["text"], "Main & Co · CO-1: 2 / 3 · Store B: 0 / 1")

    def test_a_product_already_tracked_by_unit_stops_at_the_review(self):
        STATE["unit_companies"] = {"CO-1"}
        STATE["products"]["P-1"]["track_serial"] = 1
        name, found = self.walk({"action": "serial_import"}, {"product": "P-1"}, {"kind": "vehicle", "file": ["F2"]})
        self.assertEqual((found["review"]["ready"], found["review"]["problem_text"]), (False, "guide.products.already_tracked"))


class TypedToolAndInline(Base):
    def test_lists_and_reads_products_read_only(self):
        STATE["acting"].append("CO-1")
        found = json.loads(cc_tools.products({"search": "brake"}))
        self.assertEqual((found["products"][0]["id"], found["total"]), ("P-1", 1))
        self.assertEqual(found["products"][0]["default_cost"], None)    # 没设过的成本是空
        self.assertEqual(json.loads(cc_tools.products({}))["next_start"], 20)
        one = json.loads(cc_tools.products({"product": "P-X"}))["product"]
        self.assertEqual((one["ledger_synced"], one["unit_price"]), (True, 250))
        self.assertEqual(json.loads(cc_tools.products({"product": "P-9"}))["reason"], "not_found")   # 别家公司的
        self.assertEqual(STATE["writes"], [])
        self.assertNotIn("approval", cc_tools.TOOLS[0])

    def test_inline_create_goes_through_the_same_create_product_in_the_given_company(self):
        done = guide.create_inline("CO-2", product_name=" New  bolt ", unit="pc", unit_price="5", code_value="885999")
        self.assertEqual(done, {"name": "P-NEW", "label": "New bolt"})
        self.assertEqual(STATE["writes"], [("create", None, {
            "product_name": " New  bolt ", "unit": "pc", "unit_price": "5", "vat_applicable": True, "barcode": "885999",
            "qr_payload": ""}, ["CO-2"])])
        with self.assertRaises(PermissionError):
            guide.create_inline("CO-7", product_name="X")


if __name__ == "__main__":
    unittest.main()
