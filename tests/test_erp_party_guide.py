"""ERP 往来对象（供应商、客户）的引导式：`masters.cc_guide_party` 声明 + `masters.guide_party` 产品函数，用共用引擎 `assistant.guide.run`
真实现走一遍；`masters.cc_tools.parties` 打字只读工具。替身 frappe 与供应商页 / 客户页同一组网页函数、税务局查询、主档按公司口径。

断言的是应有状态：
- 菜单：能写供应商的人见「供应商」，能管客户的人见「客户」；
- 新建：转调网页 `create_supplier` / `create_customer`，交的字段同网页弹窗；填了税号、没填名称地址的按税务局登记带出（网页「查询」同一个）；
  查不到不挡、复核卡税号一行写原因；没名称、税务局也没有时复核卡挡住（网页同一句）；
- 编辑：选项是网页列表同一个查询（本对话公司下、服务端搜索翻页、含已停用）；推荐现值点了才算；只交答了的字段；
  改成停用画成允许卡；
- 隔离：别家公司的账本档列不出、核码不过、确定退回；本人不能用的对话公司拒；没权限时网页函数拒、原因原样退回；
- 打字工具只读、两种对象同一形状。

    python3 tests/test_erp_party_guide.py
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
DOCTYPES = {"ERP Supplier": "suppliers", "ERP Customer": "customers"}


class Rec(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)


def _exists(doctype, name):
    return name in STATE[DOCTYPES[doctype]]


def _get_doc(doctype, name):
    return Rec(STATE[DOCTYPES[doctype]][name])


frappe.db = types.SimpleNamespace(commit=lambda: None, rollback=lambda: STATE["rollbacks"].append(1), exists=_exists)
frappe.get_doc = _get_doc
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
_module("pearnly_core.assistant.direct_push")
_module("pearnly_core.assistant.projects", of_session=lambda session: ("CO-1", "2026-11"))
_module("pearnly_erp_portal.masters.cc_service")
_module("pearnly_erp_portal.masters.company_notes")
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


_module("pearnly_erp_portal.masters.company", acting=_acting, allowed_companies=lambda user=None: list(STATE["allowed"]))


def _require_master(doc, user=None):
    if doc.get("express_company") and doc["express_company"] not in STATE["allowed"]:
        raise PermissionError("Not permitted")
    return doc


_module("pearnly_erp_portal.masters.access", OWNER="express_company",
        usable=lambda owner, company: not owner or not company or owner == company, require_master=_require_master)


def _visible(table):
    """网页列表的权限钩子（`masters.access.master_query`）：本地档 + 当前公司（acting）的账本档。"""
    company = STATE["acting"][-1] if STATE["acting"] else ""
    return [row for row in STATE[table].values() if not row.get("express_company") or row["express_company"] == company]


def _lister(table, name_field, capability):
    def list_rows(*, q=None, include_inactive=False, limit=50, start=0, **_kwargs):
        if capability not in STATE["caps"]:
            raise PermissionError("Not permitted")
        STATE["listed"].append((table, q, include_inactive, start, limit))
        rows = [row for row in _visible(table) if include_inactive or row["is_active"]]
        rows = [row for row in rows if not q or q.casefold() in (row[name_field] + (row.get("tax_id") or "")).casefold()]
        rows.sort(key=lambda row: row[name_field])
        return [dict(row) for row in rows[start:start + limit]]
    return list_rows


def _writer(table, capability, kind):
    def write(name=None, **fields):
        if capability not in STATE["caps"]:
            raise PermissionError("Not permitted")
        if STATE.get("refuse"):
            raise ValueError(STATE["refuse"])
        STATE["writes"].append((table, kind, name, dict(fields)))
        return {"name": name or "NEW-1"}
    return write


_module("pearnly_erp_portal.purchasing.suppliers",
        list_suppliers=_lister("suppliers", "supplier_name", "suppliers.read"),
        create_supplier=lambda **fields: _writer("suppliers", "suppliers.write", "create")(**fields),
        update_supplier=lambda name, **fields: _writer("suppliers", "suppliers.write", "update")(name, **fields))
_module("pearnly_erp_portal.masters.customers",
        list_customers=_lister("customers", "customer_name", "customers.read"),
        create_customer=lambda **fields: _writer("customers", "customers.manage", "create")(**fields),
        update_customer=lambda name, **fields: _writer("customers", "customers.manage", "update")(name, **fields))


def _lookup(tax_id, branch=0, *, failed_for=0):
    assert failed_for  # 卡上几步都要查：没问到的要记住一会儿（12-23）
    STATE["lookups"].append(tax_id)
    return STATE["rd"].get(tax_id) or {"ok": False, "error": "not_found"}


_module("pearnly_erp_portal.masters.rd", lookup=_lookup)
_module("pearnly_erp_portal.masters.tax_ids", CHECKSUM="A tax ID failed its check digit")

from pearnly_core.assistant.guide import registry, run  # noqa: E402
from pearnly_erp_portal.masters import cc_guide_party, cc_tools, guide_party  # noqa: E402

SESSION = "S1"
RD_HIT = {"ok": True, "data": {"tax_id": "9990000000011", "name": "Siam Paper Co., Ltd.", "address": "1 Rama IV, Bangkok",
                               "branch_no": 3}}


def _codes(found):
    return {key: value["code"] for key, value in found["refused"].items()}


class Doc(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


def _supplier(name, title, **extra):
    return {"name": name, "supplier_name": title, "tax_id": "", "branch_type": "head", "branch_no": "", "phone": "", "address": "",
            "note": "", "is_active": 1, "express_company": "", **extra}


def _customer(name, title, **extra):
    return {"name": name, "customer_name": title, "party_type": "company", "tax_id": "", "contact_phone": "", "address": "",
            "note": "", "is_active": 1, "express_company": "", **extra}


class Base(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        frappe.local.pearnly_party_lookup = None          # 每个请求一份（真站点是 frappe.local）
        STATE.update(caps={"suppliers.read", "suppliers.write", "customers.read", "customers.manage"}, allowed={"CO-1", "CO-2"},
                     acting=[], listed=[], writes=[], lookups=[], rollbacks=[], rd={"9990000000011": RD_HIT},
                     suppliers={row["name"]: row for row in [
                         _supplier("SUP-1", "Alpha Trading", tax_id="9990000000022", phone="02-111"),
                         _supplier("SUP-2", "Beta Ink", is_active=0),
                         _supplier("SUP-9", "Other Co Supplier", express_company="CO-2", express_code="V009"),
                         *[_supplier(f"SUP-L{n:02d}", f"Local {n:02d}") for n in range(30)]]},
                     customers={row["name"]: row for row in [
                         _customer("CUS-1", "Gamma Retail", contact_phone="081"),
                         _customer("CUS-9", "Other Co Customer", express_company="CO-2")]})
        HOOKS["pearnly_guides"] = ["pearnly_erp_portal.masters.cc_guide_party.GUIDES"]
        self.docs, self.clock = {}, [0]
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

    @staticmethod
    def lines(found):
        return {line["key"]: line["value"] for line in found["review"]["lines"]}

    def walk(self, business, *answers):
        name = run.start(SESSION, business)["run"]
        found = None
        for given in answers:
            found = run.answer(name, given)
        return name, found


class Declaration(Base):
    def test_every_dotted_path_points_at_a_function(self):
        for found in cc_guide_party.GUIDES:
            for step in found["steps"]:
                for key in ("options", "default", "check", "apply", "facts"):
                    if key in step:
                        self.assertTrue(callable(_get_attr(step[key])), step[key])
            for key in ("allowed", "draft", "review", "confirm", "result"):
                self.assertTrue(callable(_get_attr(found[key])), found[key])

    def test_the_menu_follows_the_supplier_and_customer_write_rights(self):
        self.assertEqual(registry.offered()["chat"], ["supplier", "customer"])
        self.assertEqual(registry.offered()["operator"], [])          # 代录不做主档
        STATE["caps"].discard("customers.manage")
        self.assertEqual(registry.offered()["chat"], ["supplier"])
        STATE["caps"].discard("suppliers.write")
        self.assertEqual(registry.offered()["chat"], [])


class NewSupplier(Base):
    def test_a_tax_id_brings_the_registration_as_recommendations_and_fills_a_blank_address(self):
        name, found = self.walk("supplier", {"action": "new"})
        asked = self.questions(found)
        self.assertEqual(list(asked), ["tax_id", "branch_type"])                 # 第二张卡
        self.assertEqual((asked["branch_type"]["preselected"], asked["tax_id"].get("preselected")), ("head", None))
        found = run.answer(name, {"tax_id": "9990000000011", "branch_type": "branch"})
        asked = self.questions(found)
        self.assertEqual(list(asked), ["name", "branch_no", "phone", "address", "note"])   # 第三张卡
        self.assertEqual((asked["name"]["preselected"], asked["address"]["preselected"], asked["branch_no"]["preselected"]),
                         ("Siam Paper Co., Ltd.", "1 Rama IV, Bangkok", "3"))
        self.assertEqual(asked["name"].get("value"), None)                       # 推荐、点了才算
        found = run.answer(name, {"name": "Siam Paper Co., Ltd.", "branch_no": "3", "phone": "02-999"})
        self.assertEqual(found["status"], "reviewing")
        lines = self.lines(found)
        self.assertEqual((lines["address"], lines["branch_type"], lines["phone"]), ("1 Rama IV, Bangkok", "supplier.branch", "02-999"))
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("suppliers", "create", None, {
            "supplier_name": "Siam Paper Co., Ltd.", "tax_id": "9990000000011", "branch_type": "branch", "branch_no": "3",
            "phone": "02-999", "address": "1 Rama IV, Bangkok"})])
        self.assertEqual((done["result"]["status"], done["result"]["docnum"]), ("entered", "Siam Paper Co., Ltd."))
        self.assertEqual(STATE["acting"], [])

    def test_what_the_user_typed_wins_over_the_registration(self):
        name, found = self.walk("supplier", {"action": "new"}, {"tax_id": "9990000000011", "branch_type": "head"},
                                {"name": "Siam Paper (HQ)", "address": "Head office, Silom"})
        run.confirm(name, found["version"])
        fields = STATE["writes"][0][3]
        self.assertEqual((fields["supplier_name"], fields["branch_type"], fields["address"], fields["branch_no"]),
                         ("Siam Paper (HQ)", "head", "Head office, Silom", ""))   # 总部交空编号

    def test_a_tax_id_not_found_does_not_stop_the_supplier_and_says_why(self):
        name, found = self.walk("supplier", {"action": "new"}, {"tax_id": "9990000000099", "branch_type": "head"})
        self.assertNotIn("preselected", self.questions(found)["name"])
        found = run.answer(name, {"name": "Small Shop"})
        self.assertEqual(self.lines(found)["tax_id"], "9990000000099 · supplier.lookup.not_found")
        self.assertTrue(found["review"]["ready"])
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"][0][3], {"supplier_name": "Small Shop", "tax_id": "9990000000099", "branch_type": "head",
                                                 "branch_no": ""})

    def test_without_a_tax_id_nothing_is_looked_up_and_the_name_is_required(self):
        name, found = self.walk("supplier", {"action": "new"}, {"branch_type": "head"})
        self.assertTrue(self.questions(found)["name"]["required"])
        self.assertEqual(found["status"], "asking")
        self.assertEqual(STATE["lookups"], [])

    def test_the_registration_is_looked_up_once_per_request_even_when_unreachable(self):
        STATE["rd"]["9990000000033"] = {"ok": False, "error": "rd_unreachable"}
        name, found = self.walk("supplier", {"action": "new"}, {"tax_id": "9990000000033", "branch_type": "head"}, {"name": "Y"})
        self.assertEqual(STATE["lookups"], ["9990000000033"])                    # 几个推荐、复核同一次请求里只查一次
        self.assertEqual(self.lines(found)["tax_id"], "9990000000033 · supplier.lookup.rd_unreachable")

    def test_editing_a_branch_supplier_to_head_office_clears_the_old_branch_number(self):
        STATE["suppliers"]["SUP-1"].update(branch_type="branch", branch_no="00003")
        name, found = self.walk("supplier", {"action": "edit"}, {"party": "SUP-1"}, {"branch_type": "head"}, {"name": "Alpha Trading"})
        run.confirm(name, found["version"])
        self.assertEqual((STATE["writes"][0][3]["branch_type"], STATE["writes"][0][3]["branch_no"]), ("head", ""))

    def test_the_branch_number_is_asked_only_for_a_branch(self):
        name, found = self.walk("supplier", {"action": "new"}, {"branch_type": "head"})
        self.assertNotIn("branch_no", self.questions(found))

    def test_a_refused_tax_id_goes_back_to_the_tax_id_with_the_page_sentence(self):
        STATE["refuse"] = "supplier.lookup.invalid_format"
        name, found = self.walk("supplier", {"action": "new"}, {"tax_id": "12", "branch_type": "head"}, {"name": "X"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["tax_id"]["text"], "supplier.lookup.invalid_format")
        self.assertEqual(STATE["rollbacks"], [1])


class EditSupplier(Base):
    def test_options_are_the_page_list_of_this_company_with_search_paging_and_disabled_ones(self):
        found = guide_party.party_options({"business": "supplier", "company": "CO-1", "answers": {}}, page_length=20)
        codes = [row["code"] for row in found["options"]]
        self.assertEqual((len(codes), found["more"]), (20, True))
        self.assertIn("SUP-2", codes)
        self.assertNotIn("SUP-9", codes)                                         # 别家公司的账本档列不出
        self.assertEqual(dict((row["code"], row.get("note")) for row in found["options"])["SUP-2"], "supplier.inactive")
        self.assertEqual(STATE["listed"][-1], ("suppliers", None, True, 0, 21))
        searched = guide_party.party_options({"business": "supplier", "company": "CO-1", "answers": {}}, txt="alpha")
        self.assertEqual([row["code"] for row in searched["options"]], ["SUP-1"])

    def test_editing_suggests_current_values_and_sends_only_the_answered_fields(self):
        name, found = self.walk("supplier", {"action": "edit"})
        self.assertEqual(list(self.questions(found)), ["party"])
        found = run.answer(name, {"party": "SUP-1"})
        asked = self.questions(found)
        self.assertEqual(list(asked), ["tax_id", "branch_type"])
        self.assertEqual((asked["tax_id"]["preselected"], asked["branch_type"]["preselected"]), ("9990000000022", "head"))
        found = run.answer(name, {"branch_type": "head"})
        asked = self.questions(found)
        self.assertEqual(list(asked), ["name", "phone", "address", "note", "status"])   # 跳过的税号不再问（12-22）
        self.assertEqual((asked["name"]["preselected"], asked["name"].get("value")), ("Alpha Trading", None))   # 推荐、点了才算
        self.assertEqual((asked["phone"]["preselected"], asked["status"]["preselected"]), ("02-111", "active"))
        found = run.answer(name, {"name": "Alpha Trading", "phone": "02-222"})
        self.assertEqual(found["consent"], "confirm")
        self.assertEqual(self.lines(found)["party"], "Alpha Trading")
        self.assertEqual(self.lines(found)["tax_id"], "9990000000022")   # 没改的列此刻的值，点了能回去改
        shown = {row["code"]: row["name"] for row in guide_party.status_options({})["options"]}
        self.assertEqual(self.lines(found)["status"], shown["active"])   # 写选项的名称，不写码
        done = run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("suppliers", "update", "SUP-1",
                                            {"supplier_name": "Alpha Trading", "branch_type": "head", "branch_no": "",
                                             "phone": "02-222"})])
        self.assertEqual(done["result"]["docnum"], "Alpha Trading")
        self.assertEqual(STATE["lookups"], [])                                   # 编辑不查税务局

    def _off(self, party, status):
        return self.walk("supplier", {"action": "edit"}, {"party": party}, {"branch_type": "head"},
                         {"name": "N", "status": status})

    def test_turning_a_supplier_off_draws_the_allow_card(self):
        name, found = self._off("SUP-1", "inactive")
        self.assertEqual(found["consent"], "allow")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"][-1][3]["is_active"], 0)

    def test_turning_one_back_on_is_a_plain_confirm(self):
        name, found = self._off("SUP-2", "active")
        self.assertEqual(found["consent"], "confirm")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"][-1][3]["is_active"], 1)


class Isolation(Base):
    def test_another_companys_ledger_supplier_is_not_accepted(self):
        name = run.start(SESSION, "supplier")["run"]
        run.answer(name, {"action": "edit"})
        self.assertEqual(_codes(run.answer(name, {"party": "SUP-9"})), {"party": "not offered"})

    def test_the_other_company_sees_its_own_ledger_supplier(self):
        found = guide_party.party_options({"business": "supplier", "company": "CO-2", "answers": {}}, txt="other")
        self.assertEqual([row["code"] for row in found["options"]], ["SUP-9"])

    def test_a_conversation_company_the_user_cannot_use_is_refused(self):
        with self.assertRaises(PermissionError):
            guide_party.party_options({"business": "supplier", "company": "CO-7", "answers": {}})

    def test_a_supplier_moved_out_of_reach_meanwhile_goes_back_to_the_pick(self):
        name, found = self.walk("supplier", {"action": "edit"}, {"party": "SUP-1"}, {"branch_type": "head"}, {"name": "A"})
        STATE["suppliers"]["SUP-1"]["express_company"] = "CO-2"
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [])

    def test_without_the_right_nothing_is_written(self):
        name, found = self.walk("supplier", {"action": "new"}, {"branch_type": "head"}, {"name": "X"})
        STATE["caps"].discard("suppliers.write")
        with self.assertRaises(PermissionError):
            run.confirm(name, found["version"])                                  # 引擎按菜单同一判据拒
        self.assertEqual(STATE["writes"], [])

    def test_the_page_function_refusal_comes_back_with_its_reason(self):
        STATE["refuse"] = "Not permitted"
        name, found = self.walk("supplier", {"action": "new"}, {"branch_type": "head"}, {"name": "X"})
        back = run.confirm(name, found["version"])
        self.assertEqual(back["card"]["returned"]["name"]["text"], "Not permitted")


class Customers(Base):
    def test_a_new_company_customer_gets_the_registration_and_uses_the_customer_fields(self):
        name, found = self.walk("customer", {"action": "new"})
        asked = self.questions(found)
        self.assertEqual((list(asked), asked["party_type"]["preselected"]), (["party_type", "tax_id"], "company"))
        found = run.answer(name, {"party_type": "company", "tax_id": "9990000000011"})
        self.assertEqual(list(self.questions(found)), ["name", "phone", "address", "note"])
        self.assertEqual(self.questions(found)["name"]["preselected"], "Siam Paper Co., Ltd.")
        found = run.answer(name, {"name": "Siam Paper Co., Ltd.", "phone": "089"})
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("customers", "create", None, {
            "customer_name": "Siam Paper Co., Ltd.", "party_type": "company", "tax_id": "9990000000011", "contact_phone": "089",
            "address": "1 Rama IV, Bangkok"})])

    def test_a_person_is_not_looked_up(self):
        name, found = self.walk("customer", {"action": "new"}, {"party_type": "person", "tax_id": "9990000000011"},
                                {"name": "Somchai"})
        self.assertEqual(STATE["lookups"], [])
        self.assertEqual(self.lines(found)["party_type"], "client.party.person")

    def test_editing_a_customer_sends_the_customer_fields(self):
        name, found = self.walk("customer", {"action": "edit"}, {"party": "CUS-1"}, {"party_type": "company"})
        self.assertEqual(self.questions(found)["phone"]["preselected"], "081")
        found = run.answer(name, {"name": "Gamma Retail", "phone": "082", "status": "inactive"})
        self.assertEqual(found["consent"], "allow")
        run.confirm(name, found["version"])
        self.assertEqual(STATE["writes"], [("customers", "update", "CUS-1", {
            "customer_name": "Gamma Retail", "party_type": "company", "contact_phone": "082", "is_active": 0})])

    def test_another_companys_ledger_customer_is_not_accepted(self):
        name = run.start(SESSION, "customer")["run"]
        run.answer(name, {"action": "edit"})
        self.assertEqual(_codes(run.answer(name, {"party": "CUS-9"})), {"party": "not offered"})


class TypedTool(Base):
    def test_lists_suppliers_or_customers_read_only_in_one_shape(self):
        STATE["acting"].append("CO-1")
        found = json.loads(cc_tools.parties({"kind": "supplier", "search": "alpha"}))
        self.assertEqual(found["parties"][0]["id"], "SUP-1")
        self.assertEqual(set(found["parties"][0]), {"id", "name", "tax_id", "branch_no", "phone", "address", "active", "ledger_code"})
        found = json.loads(cc_tools.parties({"kind": "customer"}))
        self.assertEqual([row["id"] for row in found["parties"]], ["CUS-1"])
        self.assertEqual(STATE["writes"], [])
        tool = next(item for item in cc_tools.TOOLS if item["name"] == "erp_parties")
        self.assertNotIn("approval", tool)


if __name__ == "__main__":
    unittest.main()
