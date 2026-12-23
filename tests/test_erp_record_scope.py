"""ERP 看谁的记录：采购、销售、收银、收款（用户 12-23）默认只看自己的，勾了「看全部记录」与主账号看全部（用户 12-15）；库存、盘点不分人。

开关是 Frappe 原生权限行的 If Owner（`access.guard.own_only`，行由 `access.setup.own_rows` 写）。这里用真的 guard 与
采购 / 销售 / 收银的原生权限钩子，替身只换框架（权限表、角色、会话）与公司（原生 User Permission 那一层）。
"""
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps" / "pearnly_erp_portal"))
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))

PERMS = {}  # 表 → [原生权限行]
ROLES = {}  # 人 → 角色
COMPANIES = {}  # 人 → 授权公司（原生 User Permission）
CAPS = {}  # 人 → 勾了的功能


def perm(role, if_owner=0, permlevel=0, read=1):
    return types.SimpleNamespace(role=role, if_owner=if_owner, permlevel=permlevel, read=read)


class PermissionError(Exception):
    pass


def _install():
    frappe = types.ModuleType("frappe")
    frappe._ = lambda text: text
    frappe.session = types.SimpleNamespace(user="a@x")
    frappe.PermissionError = PermissionError
    frappe.get_meta = lambda doctype: types.SimpleNamespace(permissions=PERMS.get(doctype, []))
    frappe.get_roles = lambda user=None: list(ROLES.get(user or frappe.session.user, ()))
    frappe.db = types.SimpleNamespace(escape=lambda value: "'" + str(value) + "'")
    frappe.throw = lambda message, exc=Exception: (_ for _ in ()).throw(exc(message))
    sys.modules["frappe"] = frappe
    return frappe


frappe = _install()
from pearnly_erp_portal.access import guard, rules  # noqa: E402

companies = types.ModuleType("pearnly_erp_portal.masters.company")
companies.allowed_companies = lambda user=None: list(COMPANIES.get(user or frappe.session.user, ()))
companies.active_company = lambda user=None: (COMPANIES.get(user or frappe.session.user) or [""])[0]
sys.modules["pearnly_erp_portal.masters.company"] = companies
import pearnly_erp_portal.masters as masters  # noqa: E402

masters.company = companies
from pearnly_erp_portal.purchasing import access as purchase_access  # noqa: E402
from pearnly_erp_portal.sales import access as sales_access  # noqa: E402

PURCHASE, SALES = "Purchase Document", "ERP Sales Document"


def doc(doctype, owner, company="CO-1", **extra):
    return types.SimpleNamespace(doctype=doctype, owner=owner, company=company,
                                 get=lambda key, _d=None: {"company": company, **extra}.get(key), **extra)


class Base(unittest.TestCase):
    def setUp(self):
        for table in (PERMS, ROLES, COMPANIES, CAPS):
            table.clear()
        frappe.session.user = "a@x"
        for doctype, role in ((PURCHASE, "ERP Purchase"), (SALES, "ERP Sales")):
            PERMS[doctype] = [perm(rules.ADMIN_ROLE), perm(role)]
        ROLES.update({"a@x": {"ERP Purchase", "ERP Sales"}, "b@x": {"ERP Purchase", "ERP Sales"},
                      "boss@x": {rules.ADMIN_ROLE}, "nobody@x": set()})
        COMPANIES.update({"a@x": ["CO-1"], "b@x": ["CO-1"], "boss@x": ["CO-1", "CO-2"], "nobody@x": ["CO-1"]})
        CAPS.update({"a@x": {"purchase.read", "purchase.write", "sales.read", "sales.write"},
                     "b@x": {"purchase.read", "purchase.write", "sales.read", "sales.write"},
                     "boss@x": {"purchase.read", "purchase.write", "sales.read", "sales.write"}, "nobody@x": set()})
        patcher = mock.patch.object(guard, "has", lambda capability, user=None:
                                    capability in CAPS.get(user or frappe.session.user, set()))
        patcher.start()
        self.addCleanup(patcher.stop)


class OwnOnlyFollowsNativeIfOwner(Base):
    def test_default_is_the_whole_company(self):
        self.assertFalse(guard.own_only(PURCHASE, "a@x"))
        self.assertEqual(guard.scope_filters(PURCHASE, "a@x"), {})

    def test_a_role_ticked_if_owner_sees_only_own(self):
        PERMS[PURCHASE] = [perm(rules.ADMIN_ROLE), perm("ERP Purchase", if_owner=1)]
        self.assertTrue(guard.own_only(PURCHASE, "a@x"))
        self.assertEqual(guard.scope_filters(PURCHASE, "a@x"), {"owner": "a@x"})
        PERMS["ERP Sale"] = [perm("ERP Purchase", if_owner=1)]
        self.assertEqual(guard.scope_filters("ERP Sale", "a@x"), {"cashier": "a@x"}, "收银小票按收银员认，网页与 CC 同一列")
        self.assertFalse(guard.own_only(SALES, "a@x"), "只勾采购那张表，销售不受影响")

    def test_another_role_without_if_owner_still_opens_everything(self):
        PERMS[PURCHASE] = [perm("ERP Purchase", if_owner=1), perm("ERP Sales")]
        self.assertFalse(guard.own_only(PURCHASE, "a@x"))

    def test_admins_and_superuser_always_see_everything(self):
        PERMS[PURCHASE] = [perm(rules.ADMIN_ROLE, if_owner=1)]
        self.assertFalse(guard.own_only(PURCHASE, "boss@x"))
        self.assertFalse(guard.own_only(PURCHASE, "Administrator"))

    def test_higher_permlevels_do_not_count(self):
        PERMS[PURCHASE] = [perm("ERP Purchase", if_owner=1), perm("ERP Purchase", permlevel=1)]
        self.assertTrue(guard.own_only(PURCHASE, "a@x"))


class CollectionsFollowTheCollector(Base):
    """收款接同一处判断：真的 `guard`、真的列表条件；岗位行勾了 If Owner，「看全部记录」一行不带。单张的 `service.can_read` 用同一个
    `guard.in_scope`，在 `test_erp_collection` 逐个动作核。"""

    def setUp(self):
        super().setUp()
        PERMS["ERP Collection"] = [perm(rules.ADMIN_ROLE), perm(rules.COLLECTOR_ROLE, if_owner=1), perm(rules.ALL_RECORDS_ROLE)]
        ROLES.update({"a@x": {rules.COLLECTOR_ROLE}, "b@x": {rules.COLLECTOR_ROLE}, "all@x": {rules.COLLECTOR_ROLE, rules.ALL_RECORDS_ROLE},
                      "only@x": {rules.ALL_RECORDS_ROLE}, "manager@x": {rules.COLLECTOR_ROLE, "ERP Menu team"}})
        COMPANIES.update({user: ["CO-1"] for user in ("all@x", "only@x", "manager@x")})
        CAPS.update({user: {"collection.view", "collection.write"} for user in ("a@x", "b@x", "all@x", "boss@x", "manager@x")})
        CAPS["only@x"] = set()

    def test_one_and_the_list_agree_for_everyone(self):
        from pearnly_erp_portal.collection import access

        mine = {"company": "CO-1", "owner": "someone@x", "collector": "a@x"}  # 按收款员认，不按录入人
        # manager@x：只勾了「团队管理」、没勾「看全部记录」的，同采购 / 销售只看自己的（主会话 12-23）；only@x：没有收款功能
        for user, sees in (("a@x", True), ("b@x", False), ("manager@x", False), ("all@x", True), ("boss@x", True)):
            self.assertEqual(guard.in_scope("ERP Collection", mine, user), sees, user)
        own = " and `tabERP Collection`.`collector` = "
        self.assertTrue(access.record_query("b@x").endswith(own + "'b@x'"))
        self.assertNotIn(own, access.record_query("all@x") + access.record_query("boss@x"))
        self.assertEqual(access.record_query("only@x"), "1=0")
        self.assertEqual(guard.scope_filters("ERP Collection", "a@x"), {"collector": "a@x"})


class ThreeKindsOnTheNativeHooks(Base):
    """采购、销售的原生钩子（网页单张、打印、附件、`get_list`）：同事录的看得到 / 未授权公司看不到 / 没勾功能看不到。"""

    def test_a_colleagues_document_is_visible(self):
        for access, doctype in ((purchase_access, PURCHASE), (sales_access, SALES)):
            self.assertTrue(access.document_permission(doc(doctype, "b@x"), "read", "a@x"))
            self.assertTrue(access.document_permission(doc(doctype, "b@x"), "write", "a@x"))
            self.assertNotIn("owner", access.query_conditions("a@x"))

    def test_an_unauthorized_company_is_not(self):
        for access, doctype in ((purchase_access, PURCHASE), (sales_access, SALES)):
            self.assertFalse(access.document_permission(doc(doctype, "a@x", company="CO-2"), "read", "a@x"))
            self.assertTrue(access.document_permission(doc(doctype, "b@x", company="CO-2"), "read", "boss@x"))

    def test_without_the_feature_nothing_is(self):
        for access, doctype in ((purchase_access, PURCHASE), (sales_access, SALES)):
            self.assertFalse(access.document_permission(doc(doctype, "b@x"), "read", "nobody@x"))
            self.assertFalse(access.document_permission(doc(doctype, "nobody@x"), "read", "nobody@x"))

    def test_without_the_feature_the_native_list_is_empty_too(self):
        """列表不走单张的钩子（12-24 审查）：只勾「看全部记录」、没勾采购 / 销售的人，原生列表、导出、搜索框也一张都没有。"""
        ROLES["all@x"], COMPANIES["all@x"], CAPS["all@x"] = {rules.ALL_RECORDS_ROLE}, ["CO-1"], {"cashier.read", "sales.read"}
        for doctype in (PURCHASE, SALES):
            PERMS[doctype] = [perm(rules.ADMIN_ROLE), perm("ERP Purchase", if_owner=1), perm(rules.ALL_RECORDS_ROLE)]
        self.assertEqual(purchase_access.query_conditions("all@x"), "1=0")
        self.assertNotEqual(sales_access.query_conditions("all@x"), "1=0", "有这个功能的照旧看全部")
        self.assertNotIn("owner", sales_access.query_conditions("all@x"))
        for access in (purchase_access, sales_access):
            self.assertEqual(access.query_conditions("nobody@x"), "1=0")

    def test_every_table_the_all_records_role_opens_asks_for_the_feature(self):
        """「看全部记录」给了原生读权限的每张表（:data:`rules.PERSONAL`，以后加的也算）：登记的列表条件与单张权限都先核功能。"""
        import ast
        import importlib

        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/hooks.py").read_text(encoding="utf-8")
        found = {"has_permission": {}, "permission_query_conditions": {}}
        names = {"_doctype": None}

        def constant(node):
            return names["_doctype"] if isinstance(node, ast.Name) and node.id == "_doctype" else getattr(node, "value", None)

        def read(body):
            for node in body:
                if isinstance(node, ast.For) and getattr(node.target, "id", "") == "_doctype" and isinstance(node.iter, ast.Tuple):
                    for item in node.iter.elts:
                        names["_doctype"] = item.value
                        read(node.body)
                elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Subscript) \
                        and getattr(node.targets[0].value, "id", "") in found and isinstance(node.value, ast.Constant):
                    found[node.targets[0].value.id][constant(node.targets[0].slice)] = node.value.value
                elif isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in found and isinstance(node.value, ast.Dict):
                    found[node.targets[0].id].update({key.value: value.value for key, value in zip(node.value.keys, node.value.values)})
        read(ast.parse(source).body)
        # 收款的单张权限在 `collection.service.can_read`，那个模块要真框架才装得上：只取它那一个函数与两个常量的原文来跑
        # （真的 guard、替身公司），不另写一份判定
        tree = ast.parse((ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/collection/service.py").read_text(encoding="utf-8"))
        named = lambda node: {getattr(each, "id", "") for target in node.targets
                              for each in (target.elts if isinstance(target, ast.Tuple) else [target])}
        wanted = [node for node in tree.body if (isinstance(node, ast.FunctionDef) and node.name == "can_read")
                  or (isinstance(node, ast.Assign) and named(node) & {"DOCTYPE", "VIEW"})]
        self.assertEqual(len(wanted), 3, "collection.service 里的 can_read、DOCTYPE、VIEW 换了写法")
        service = types.ModuleType("pearnly_erp_portal.collection.service")
        service.__dict__.update(frappe=frappe, guard=guard, companies=companies)
        exec(compile(ast.Module(body=wanted, type_ignores=[]), "collection/service.py", "exec"), service.__dict__)
        self.enterContext(mock.patch.dict(sys.modules, {"pearnly_erp_portal.collection.service": service}))
        for doctype in rules.PERSONAL:
            with self.subTest(doctype):
                module, name = found["permission_query_conditions"][doctype].rsplit(".", 1)
                query = getattr(importlib.import_module(module), name)
                extra = {"doctype": doctype} if "doctype" in query.__code__.co_varnames[:query.__code__.co_argcount] else {}
                self.assertEqual(query("nobody@x", **extra), "1=0")
                module, name = found["has_permission"][doctype].rsplit(".", 1)
                self.assertFalse(getattr(importlib.import_module(module), name)(doc(doctype, "nobody@x"), "read", "nobody@x"))

    def test_if_owner_narrows_the_hooks_to_own(self):
        PERMS[PURCHASE] = [perm(rules.ADMIN_ROLE), perm("ERP Purchase", if_owner=1)]
        self.assertFalse(purchase_access.document_permission(doc(PURCHASE, "b@x"), "read", "a@x"))
        self.assertTrue(purchase_access.document_permission(doc(PURCHASE, "a@x"), "read", "a@x"))
        self.assertIn("`owner` = 'a@x'", purchase_access.query_conditions("a@x"))
        self.assertTrue(purchase_access.document_permission(doc(PURCHASE, "b@x"), "read", "boss@x"))


class OwnRowsAreWritten(unittest.TestCase):
    """`setup.own_rows`：每个岗位的行都勾 If Owner，主账号的不动，「看全部记录」一行不带、不能建；重跑不变，不给任何人发角色。"""

    def test_rows(self):
        table = {doctype: [{"name": f"{doctype}-{role}", "role": role, "if_owner": 0} for role in
                           ("ERP Purchase", "ERP Menu purchase", rules.ADMIN_ROLE, rules.SYSTEM_ADMIN_ROLE)] for doctype in rules.PERSONAL}

        def grant(doctype, role, perms, permlevel=0):
            rows = [row for row in table[doctype] if row["role"] == role]
            rows[0].update(perms) if rows else table[doctype].append({"name": f"{doctype}-{role}", "role": role, "if_owner": 0, **perms})

        provisioning = types.ModuleType("pearnly_core.provisioning")
        provisioning._grant, provisioning._ensure_role = grant, lambda role: None
        with mock.patch.dict(sys.modules, {"pearnly_core.provisioning": provisioning}):
            sys.modules.pop("pearnly_erp_portal.access.setup", None)
            from pearnly_erp_portal.access import setup

            def get_all(doctype, filters, pluck):
                return [row["name"] for doctype in filters["parent"][1] for row in table[doctype] if row["role"] not in filters["role"][1] and not row["if_owner"]]

            def set_value(doctype, name, field, value):
                next(row for rows in table.values() for row in rows if row["name"] == name)[field] = value

            db = types.SimpleNamespace(exists=lambda *a: True, set_value=set_value)
            with mock.patch.object(frappe, "db", db), mock.patch.object(frappe, "get_all", get_all, create=True), \
                    mock.patch.object(frappe, "clear_cache", lambda: None, create=True):
                setup.own_rows()
                once = repr(table)
                setup.own_rows()
        self.assertEqual(repr(table), once)
        self.assertIn("ERP Collection", rules.PERSONAL)  # 收款员只看自己的（用户 12-23，11-14 的「看全部」作废）
        for doctype, rows in table.items():
            found = {row["role"]: row for row in rows}
            self.assertEqual({role: row["if_owner"] for role, row in found.items()},
                             {"ERP Purchase": 1, "ERP Menu purchase": 1, rules.ADMIN_ROLE: 0, rules.SYSTEM_ADMIN_ROLE: 0,
                              rules.ALL_RECORDS_ROLE: 0})
            # 收款的写只走服务层：看全部的人在原生入口上也只读
            self.assertEqual((found[rules.ALL_RECORDS_ROLE].get("write", 0), found[rules.ALL_RECORDS_ROLE].get("create", 0)),
                             (0 if doctype == "ERP Collection" else 1, 0), doctype)
        hooks = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/hooks.py").read_text(encoding="utf-8")
        ready = next(line for line in hooks.splitlines() if line.startswith("pearnly_tenant_ready"))
        self.assertIn("access.setup.own_rows", ready)  # 开户 / 后开通功能：控制面后建的岗位行当场勾上


class IntakeFollowsTheDocument(Base):
    """还没建成单据的收单记录（LINE / CC / 网页）：原生接口按对应单据同一口径，只看自己的看自己交的。"""

    def test_own_and_all(self):
        from pearnly_erp_portal.integrations import access

        PERMS[PURCHASE] = [perm(rules.ADMIN_ROLE), perm("ERP Purchase", if_owner=1)]
        row = types.SimpleNamespace(get={"direction": "purchase", "sent_by": "b@x"}.get)
        self.assertFalse(access.record_permission(row, "read", "a@x"))
        self.assertTrue(access.record_permission(row, "read", "b@x"))
        self.assertTrue(access.record_permission(row, "read", "boss@x"))
        self.assertFalse(access.record_permission(row, "read", "nobody@x"))
        self.assertIn("'purchase' and `tabERP LINE Intake`.sent_by = 'a@x'", access.record_query("a@x"))
        self.assertNotIn("sent_by", access.record_query("boss@x"))
        self.assertEqual(access.record_query("nobody@x"), "1=0")


class OneJudgmentInTheSource(unittest.TestCase):
    """看谁的只在 `guard.own_only` 一处判：各域不再自己按角色写死本人（owner / cashier）。"""

    def test_no_domain_hardcodes_whose_records(self):
        app = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
        for path in app.rglob("*.py"):
            if path.name.startswith("test_"):
                continue
            text = path.read_text(encoding="utf-8")
            words = ("record_scope", "scope_filters()", "scope_filters(user)")
            if path.parent.name not in ("access", "team"):
                words += ("ALL_RECORDS",)  # 角色只在权限登记与团队勾选两处出现，业务域一律问 `guard`
            for word in words:
                self.assertNotIn(word, text, f"{path.relative_to(ROOT)}: {word}")

    def test_cashier_operations_stay_with_the_drawer_owner(self):
        # 结班、往班里收款：谁的钱箱谁动（加管理员），主会话 12-04；看班次走 `own_only`
        text = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/cashier/shifts.py").read_text(encoding="utf-8")
        self.assertIn("rules.ADMIN_ROLES", text)
        self.assertIn("def _visible_shift", text)

    def test_migrations_keep_a_ticked_if_owner(self):
        text = (ROOT / "apps/pearnly_core/pearnly_core/provisioning.py").read_text(encoding="utf-8")
        grant = text[text.index("def _grant("):text.index("def ensure_product_workspace")]
        self.assertNotIn('"if_owner": 0', grant)

    def test_express_callers_scope_by_the_documents_own_type(self):
        # 各取数处带的是这张单自己的类型（`kind.doctype` / 循环里的 `doctype`），不是写死一种：写死会让某岗位勾的 If Owner 在别处不生效
        express = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express"
        calls = {path.name: [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if "scope_filters(" in line
                             and not line.strip().startswith(("#", "-", "`"))]
                 for path in express.glob("*.py") if not path.name.startswith("test_")}
        for name, lines in calls.items():
            for line in lines:
                if "guard.scope_filters(" in line:
                    argument = line.split("guard.scope_filters(", 1)[1].split(")", 1)[0].split(",")[0].strip()
                    self.assertIn(argument, ("doctype", "kind.doctype"), f"{name}: {line}")

    def test_cowork_export_receipts_are_not_limited_to_the_pusher(self):
        text = (ROOT / "apps/pearnly_cowork/pearnly_cowork/push/export_facts.py").read_text(encoding="utf-8")
        body = text[text.index("def for_histories"):]
        self.assertNotIn("actor=%s", body)
        self.assertNotIn("row.actor", body)

    def test_revoking_a_grant_also_removes_a_row_ticked_if_owner(self):
        # 收回某岗位对一张表的权限时不看 If Owner：勾成只看自己的那行也要收回（review 12-04）
        text = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/access/setup.py").read_text(encoding="utf-8")
        body = text[text.index("def sync_roles"):text.index("def own_rows")]
        self.assertNotIn('"if_owner": 0', body)


if __name__ == "__main__":
    unittest.main()
