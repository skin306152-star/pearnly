"""团队管理的授予判据（`pearnly_core.desk.grants`，用户 12-15）：管理员只能发自己有的、发不了「团队管理」，
授予者范围外的存量原样保留、只拦新增；授权按维度表达，以后加维度不改签名。ERP 团队服务接入它的实站用例在
`apps/pearnly_erp_portal/pearnly_erp_portal/access/test_entry_permissions.py` 的 `test_delegated_manager_*`。
"""
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("grants", ROOT / "apps/pearnly_core/pearnly_core/desk/grants.py")
grants = importlib.util.module_from_spec(spec)
spec.loader.exec_module(grants)

TEAM = "ERP Menu team"
ROLES = ("ERP Menu purchase", "ERP Menu sales", "ERP Menu cashier", TEAM, "ERP LINE")
RESERVED = {"roles": (TEAM,)}


def roles_for(held, owner=False):
    return grants.grantable({"roles": ROLES}, {"roles": held}, owner=owner, reserved=RESERVED)["roles"]


class Grantable(unittest.TestCase):
    def test_owner_grants_everything_assignable_including_team(self):
        self.assertEqual(roles_for((), owner=True), ROLES)

    def test_manager_grants_only_what_they_hold_and_never_team(self):
        self.assertEqual(roles_for({"ERP Menu purchase", TEAM, "Desk User", "ERP LINE"}),
                         ("ERP Menu purchase", "ERP LINE"))

    def test_held_role_that_is_not_assignable_is_not_grantable(self):
        self.assertEqual(roles_for({"ERP Admin", "System Manager"}), ())

    def test_each_dimension_follows_the_same_rule(self):
        got = grants.grantable({"roles": ROLES, "companies": ("A", "B", "C")},
                               {"roles": {"ERP Menu sales"}, "companies": {"B"}}, owner=False, reserved=RESERVED)
        self.assertEqual(got, {"roles": ("ERP Menu sales",), "companies": ("B",)})

    def test_open_dimension_empty_means_unlimited(self):
        """原生 User Permission：没设 = 不限。授予者在这一维不限，就能发这一维的全部。"""
        got = grants.grantable({"companies": ("A", "B")}, {"companies": ()}, owner=False, open_dims=("companies",))
        self.assertEqual(got["companies"], ("A", "B"))
        got = grants.grantable({"companies": ("A", "B")}, {"companies": ()}, owner=False)
        self.assertEqual(got["companies"], ())


class Merge(unittest.TestCase):
    allowed = {"roles": ("ERP Menu purchase",)}

    def merge(self, wanted, existing):
        result, refused = grants.merge({"roles": wanted}, {"roles": existing}, self.allowed)
        return result["roles"], refused["roles"]

    def test_in_scope_follows_the_form(self):
        self.assertEqual(self.merge(["ERP Menu purchase"], set()), (["ERP Menu purchase"], []))
        self.assertEqual(self.merge([], {"ERP Menu purchase"}), ([], []))

    def test_new_out_of_scope_value_is_refused(self):
        self.assertEqual(self.merge(["ERP Menu purchase", "ERP Menu sales"], set())[1], ["ERP Menu sales"])
        self.assertEqual(self.merge([TEAM], set())[1], [TEAM])

    def test_existing_out_of_scope_values_stay_whether_or_not_the_form_sends_them(self):
        existing = {"ERP Menu sales", TEAM, "ERP Menu purchase"}
        result, refused = self.merge(["ERP Menu purchase"], existing)
        self.assertEqual((set(result), refused), (existing, []))
        result, refused = self.merge(["ERP Menu sales", TEAM], existing)
        self.assertEqual((set(result), refused), ({"ERP Menu sales", TEAM}, []))

    def test_manager_cannot_remove_team_from_someone(self):
        result, _refused = self.merge([], {TEAM, "ERP Menu purchase"})
        self.assertIn(TEAM, result)
        self.assertNotIn("ERP Menu purchase", result)

    def test_duplicates_and_spaces_are_cleaned(self):
        self.assertEqual(self.merge([" ERP Menu purchase", "ERP Menu purchase"], set()), (["ERP Menu purchase"], []))

    def test_only_dimensions_in_the_form_are_returned(self):
        result, refused = grants.merge({"roles": []}, {"roles": (), "companies": ("A",)}, self.allowed)
        self.assertEqual((set(result), set(refused)), ({"roles"}, {"roles"}))


class ErpTeamUsesTheSharedJudgment(unittest.TestCase):
    """ERP 团队服务所有改岗位的入口都经同一判据：新增员工、编辑岗位（批量停用 / 重置密码不改岗位）。"""

    def test_team_service_routes_roles_through_grants(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/team/service.py").read_text(encoding="utf-8")
        self.assertIn("team_policy.scope(", source)
        self.assertIn("team_policy.manages(", source)
        self.assertIn("grants.merge(", source)
        self.assertEqual(source.count("= _clean_roles(roles"), 2)  # add_member、set_member_roles
        self.assertIn('"grantable": menu.role(key) in mine', source)

    def test_native_saves_go_through_the_same_policy(self):
        """第 2 步：原生 `User.validate` 与 `User Permission` 的 validate / on_trash 都经共用判据，两个产品各自声明。"""
        hooks = (ROOT / "apps/pearnly_core/pearnly_core/hooks.py").read_text(encoding="utf-8")
        self.assertIn('"validate": "pearnly_core.desk.team_policy.check_user_permission"', hooks)
        self.assertIn('"on_trash": "pearnly_core.desk.team_policy.check_user_permission"', hooks)
        permissions = (ROOT / "apps/pearnly_core/pearnly_core/desk/permissions.py").read_text(encoding="utf-8")
        self.assertIn("team_policy.check_user(doc)", permissions)
        for app in ("pearnly_erp_portal", "pearnly_cowork"):
            source = (ROOT / f"apps/{app}/{app}/hooks.py").read_text(encoding="utf-8")
            self.assertIn(f'pearnly_team_policy = ["{app}.team.policy.declare"]', source)

    def test_dialog_only_draws_grantable_roles(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/team.js").read_text(encoding="utf-8")
        self.assertIn("role.grantable !== false", source)
        self.assertNotIn("count < data.roles.filter(", source)


class CoworkThreeTiers(unittest.TestCase):
    """第 4 步（用户 12-15）：Cowork 三层——「团队管理」角色、团队页放开给它、对话框按能发的画、连接一维经同一判据。"""

    def test_team_role_is_declared_once_and_opens_the_team_page(self):
        cowork = ROOT / "apps/pearnly_cowork/pearnly_cowork"
        menu = (cowork / "access/menu.py").read_text(encoding="utf-8")
        self.assertIn('TEAM_ROLE = "Cowork Team"', menu)
        self.assertIn('"team": (None, TEAM_ROLE, "pearnly-team")', menu)
        self.assertIn("TEAM_ROLE)", menu.split("OWN_ROLES = ")[1].splitlines()[0])
        hooks = (cowork / "hooks.py").read_text(encoding="utf-8")
        self.assertIn("'pearnly-team': {'any_role': ['Cowork Team', 'Cowork Admin']}", hooks)
        self.assertIn("('User Settings', ['user', 'pearnly-team'])", hooks)

    def test_policy_reserves_team_and_counts_connections(self):
        policy = (ROOT / "apps/pearnly_cowork/pearnly_cowork/team/policy.py").read_text(encoding="utf-8")
        self.assertIn('"manager_roles": (menu.TEAM_ROLE,)', policy)
        self.assertIn('"reserved": {"roles": (menu.TEAM_ROLE,)}', policy)
        self.assertIn('"connections": tuple(row["name"] for row in connections.team_rows())', policy)
        service = (ROOT / "apps/pearnly_cowork/pearnly_cowork/team/service.py").read_text(encoding="utf-8")
        self.assertIn("team_policy.manages(", service)
        self.assertIn("grants.merge(", service)
        self.assertNotIn("require_admin()", service)
        # 连接名单只经连接域一处写（设置里的名单同一个函数）
        connections = (ROOT / "apps/pearnly_cowork/pearnly_cowork/connections/service.py").read_text(encoding="utf-8")
        self.assertEqual(connections.count("_apply_members(doc, flag, "), 3)  # 定义一处 + 设置名单、团队页各调一次

    def test_dialog_only_draws_what_the_operator_can_grant(self):
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/public/desk/team.js").read_text(encoding="utf-8")
        self.assertIn("role.grantable !== false", source)
        self.assertIn("item.grantable !== false", source)
        self.assertIn("locked && row.is_admin", source)


ALLOWED = {"roles": ("ERP Menu purchase", "ERP LINE"), "companies": ("A",)}


def manages(target, owner=False, target_owner=False, allowed=ALLOWED):
    return grants.manages(target, allowed, owner=owner, target_owner=target_owner, reserved=RESERVED,
                          open_dims=("companies",))


class Manages(unittest.TestCase):
    """第 2 步「能管谁」：对方授权全落在授予者范围内才能管；不管别的管理员；主账号谁都管不了。"""

    def test_manager_manages_people_fully_within_scope(self):
        self.assertTrue(manages({"roles": ["ERP Menu purchase"], "companies": ["A"]}))
        self.assertTrue(manages({"roles": [], "companies": ["A"]}))

    def test_role_outside_scope_blocks(self):
        self.assertFalse(manages({"roles": ["ERP Menu purchase", "ERP Menu sales"], "companies": ["A"]}))

    def test_other_manager_is_never_managed_by_a_manager(self):
        self.assertFalse(manages({"roles": ["ERP Menu purchase", TEAM], "companies": ["A"]}))

    def test_company_outside_scope_or_unlimited_blocks(self):
        self.assertFalse(manages({"roles": ["ERP Menu purchase"], "companies": ["A", "B"]}))
        self.assertFalse(manages({"roles": ["ERP Menu purchase"], "companies": []}))

    def test_owner_manages_everyone_but_another_owner(self):
        self.assertTrue(manages({"roles": [TEAM, "ERP Menu sales"], "companies": []}, owner=True))
        self.assertFalse(manages({"roles": []}, owner=True, target_owner=True))

    def test_unlimited_manager_still_cannot_manage_unlimited_people(self):
        """管理员公司「不限」时能发全部公司，但对方「不限」比任何指定公司都宽，仍归主账号管。"""
        allowed = grants.grantable({"roles": ("ERP Menu purchase",), "companies": ("A", "B")},
                                   {"roles": ("ERP Menu purchase",), "companies": ()}, owner=False,
                                   reserved=RESERVED, open_dims=("companies",))
        self.assertTrue(manages({"roles": ["ERP Menu purchase"], "companies": ["A", "B"]}, allowed=allowed))
        self.assertFalse(manages({"roles": ["ERP Menu purchase"], "companies": []}, allowed=allowed))



class PolicyRuns(unittest.TestCase):
    """`desk.team_policy` 用替身声明真跑一遍：原生保存与团队页同一判据的成功、越权两条路。"""

    def setUp(self):
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.PermissionError = type("PermissionError", (Exception,), {})
        frappe.session = types.SimpleNamespace(user="mgr")
        frappe.flags = types.SimpleNamespace(in_install=False, in_migrate=False, in_patch=False)
        frappe.conf = {"pearnly_product": "erp"}

        def throw(message, kind=Exception):
            raise kind(message)

        frappe.throw = throw
        self.people = {"boss": {"roles": ["ERP Admin"], "companies": []},
                       "mgr": {"roles": [TEAM, "ERP Menu purchase"], "companies": ["A"]},
                       "staff": {"roles": ["ERP Menu purchase"], "companies": ["A"]}}
        spec = {"owner_roles": ("ERP Admin",), "manager_roles": (TEAM,), "member_roles": ROLES,
                "assignable": {"roles": ROLES, "companies": ("A", "C")}, "reserved": RESERVED,
                "open_dims": ("companies",), "dimensions": {"ERP Company": "companies"},
                "held": lambda user: self.people.get(user, {"roles": [], "companies": []})}
        frappe.get_hooks = lambda name: ["declare"]
        frappe.get_attr = lambda path: lambda: spec
        desk = types.ModuleType("pearnly_core.desk")
        desk.grants = grants
        core = types.ModuleType("pearnly_core")
        core.desk = desk
        patcher = mock.patch.dict(sys.modules, {"frappe": frappe, "pearnly_core": core, "pearnly_core.desk": desk,
                                                "pearnly_core.desk.grants": grants})
        patcher.start()
        self.addCleanup(patcher.stop)
        loaded = importlib.util.spec_from_file_location("team_policy_run", ROOT / "apps/pearnly_core/pearnly_core/desk/team_policy.py")
        self.policy = importlib.util.module_from_spec(loaded)
        sys.modules["team_policy_run"] = self.policy
        self.addCleanup(sys.modules.pop, "team_policy_run", None)
        loaded.loader.exec_module(self.policy)
        self.frappe = frappe

    def can(self, name, user="mgr"):
        return self.policy.manages(self.policy.scope(user), name, self.people[name])

    def test_a_stopped_company_outside_scope_still_counts_as_a_grant(self):
        self.assertTrue(self.can("staff"))
        self.people["staff"]["companies"] = ["A", "STOPPED"]   # 停用的公司不在可发清单里，但授权还在他身上
        self.assertFalse(self.can("staff"))
        self.assertTrue(self.can("staff", "boss"))
        self.people["staff"]["companies"] = []                 # 不限
        self.assertFalse(self.can("staff"))

    def test_native_saves_are_refused_outside_scope(self):
        row = lambda role: types.SimpleNamespace(role=role)
        before = types.SimpleNamespace(roles=[row("ERP Menu purchase")])

        def user_doc(name, *roles):
            return types.SimpleNamespace(name=name, roles=[row(role) for role in roles], is_new=lambda: False,
                                         get_doc_before_save=lambda: before)

        denied = self.frappe.PermissionError
        self.policy.check_user(user_doc("staff", "ERP Menu purchase", "ERP Menu purchase"))
        for role in ("ERP Menu sales", TEAM, "ERP Admin"):
            with self.assertRaises(denied):
                self.policy.check_user(user_doc("staff", "ERP Menu purchase", role))
        self.frappe.session.user = "staff"
        with self.assertRaises(denied):
            self.policy.check_user(user_doc("mgr", TEAM))
        self.frappe.session.user = "boss"
        self.policy.check_user(user_doc("staff", "ERP Menu purchase", TEAM))

    def test_company_rows_are_refused_outside_scope_and_never_widen(self):
        permission = lambda user, value: types.SimpleNamespace(user=user, allow="ERP Company", for_value=value)
        denied, check = self.frappe.PermissionError, self.policy.check_user_permission
        check(permission("staff", "A"))
        for doc, method in ((permission("staff", "C"), None), (permission("mgr", "C"), None),
                            (permission("staff", "A"), "on_trash"), (permission("mgr", "A"), "on_trash")):
            with self.assertRaises(denied):
                check(doc, method)


if __name__ == "__main__":
    unittest.main()
