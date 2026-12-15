"""团队管理的授予判据（`pearnly_core.desk.grants`，用户 12-15）：管理员只能发自己有的、发不了「团队管理」，
授予者范围外的存量原样保留、只拦新增；授权按维度表达，以后加维度不改签名。ERP 团队服务接入它的实站用例在
`apps/pearnly_erp_portal/pearnly_erp_portal/access/test_entry_permissions.py` 的 `test_delegated_manager_*`。
"""
import importlib.util
from pathlib import Path
import unittest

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
        self.assertIn("grants.grantable(", source)
        self.assertIn("grants.merge(", source)
        self.assertEqual(source.count("= _clean_roles(roles"), 2)  # add_member、set_member_roles
        self.assertIn('"grantable": menu.role(key) in mine', source)

    def test_dialog_only_draws_grantable_roles(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/team.js").read_text(encoding="utf-8")
        self.assertIn("role.grantable !== false", source)
        self.assertNotIn("count < data.roles.filter(", source)


if __name__ == "__main__":
    unittest.main()
