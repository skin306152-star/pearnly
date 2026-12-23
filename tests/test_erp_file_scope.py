"""原生文件列表跟着所挂单据的列表条件走（D-47，12-23）：看不到那张单，也列不出它附件的文件名与地址。

真的 `access.files.file_query` 与各域的列表条件；替身只换框架（同 `test_erp_record_scope`）。能不能真的挡住由实验栈流程
`erp.collections.own` 用真登录核。
"""
import re
import unittest
from unittest import mock

import test_erp_record_scope as T  # noqa: E402  同一套替身
from pearnly_erp_portal.access import files, rules

frappe = T.frappe
HOOKS = (T.ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/hooks.py").read_text(encoding="utf-8")
PEOPLE = {"Purchase Document": "owner", "ERP Sales Document": "owner", "ERP Collection": "collector"}
QUERIES = {"Purchase Document": "pearnly_erp_portal.purchasing.access.query_conditions",
           "ERP Sales Document": "pearnly_erp_portal.sales.access.query_conditions",
           "ERP Collection": "pearnly_erp_portal.collection.access.record_query",
           "ERP LINE Intake": "pearnly_erp_portal.integrations.access.record_query",
           "ERP Sale": "pearnly_erp_portal.cashier.access.record_query",
           "ERP Shift": "pearnly_erp_portal.cashier.access.record_query"}


def attribute(path):
    import importlib

    module, name = path.rsplit(".", 1)
    return getattr(importlib.import_module(module), name)


def call(function, user, doctype=None):
    return function(user, doctype) if function.__name__ == "record_query" and "cashier" in function.__module__ else function(user)


class FilesFollowTheDocument(T.Base):
    def setUp(self):
        super().setUp()
        for doctype, role in (("Purchase Document", "ERP Purchase"), ("ERP Sales Document", "ERP Sales"), ("ERP Collection", rules.COLLECTOR_ROLE)):
            T.PERMS[doctype] = [T.perm(rules.ADMIN_ROLE), T.perm(role, if_owner=1), T.perm(rules.ALL_RECORDS_ROLE)]
        for user in ("a@x", "b@x", "all@x", "boss@x"):
            T.CAPS[user] = {"purchase.read", "sales.read", "collection.view"}
            T.COMPANIES.setdefault(user, ["CO-1"])
        T.ROLES["a@x"] = T.ROLES["b@x"] = {"ERP Purchase", "ERP Sales", rules.COLLECTOR_ROLE}
        T.ROLES["all@x"] = T.ROLES["a@x"] | {rules.ALL_RECORDS_ROLE}
        for name, value in (("get_hooks", lambda key, default=None: {k: [v] for k, v in QUERIES.items()}),
                            ("get_attr", attribute), ("call", call)):
            patcher = mock.patch.object(frappe, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def part(self, doctype, user):
        """这类单据的附件那一段条件（到下一类为止）。"""
        query = files.file_query(user)
        start = query.index(f"attached_to_doctype = '{doctype}'")
        rest = query[start:]
        return rest[:rest.find(" or (`tabFile`.attached_to_doctype")] if " or (`tabFile`.attached_to_doctype" in rest else rest

    def test_a_person_who_sees_only_their_own_gets_only_their_own_files(self):
        for doctype, column in PEOPLE.items():
            with self.subTest(doctype):
                own = f"`tab{doctype}`.`{column}` = 'b@x'"
                self.assertIn(f"attached_to_name in (select `tab{doctype}`.name from `tab{doctype}` where ", self.part(doctype, "b@x"))
                self.assertIn(own, self.part(doctype, "b@x"))
                for user in ("all@x", "boss@x"):
                    self.assertNotIn(f"`{column}` =", self.part(doctype, user))
                    self.assertIn("CO-1", self.part(doctype, user))  # 公司范围照旧
        self.assertIn("sent_by = 'b@x'", self.part("ERP LINE Intake", "b@x"))
        self.assertNotIn("sent_by", self.part("ERP LINE Intake", "boss@x"))

    def test_recognised_documents_of_another_company_are_not_listed(self):
        """收单记录的列表条件里没有公司（框架按授权公司另加）：文件列表自己补上，看全部的人与主账号也只到授权的公司（12-24）。"""
        for user in ("b@x", "all@x", "boss@x"):
            T.COMPANIES[user] = ["CO-1"]
            self.assertIn("ifnull(`tabERP LINE Intake`.`company`, '') in ('', 'CO-1')", self.part("ERP LINE Intake", user))
        T.COMPANIES["boss@x"] = ["CO-1", "CO-2"]
        self.assertIn("in ('', 'CO-1', 'CO-2')", self.part("ERP LINE Intake", "boss@x"))

    def test_receipts_and_shifts_follow_their_own_list(self):
        """「看全部记录」管的每张表都在名单里；没有收银功能的人一个都不列（12-24）。"""
        self.assertLessEqual(set(rules.PERSONAL), set(files.ATTACHED))
        for doctype in ("ERP Sale", "ERP Shift"):
            self.assertIn(f"from `tab{doctype}` where (1=0)", self.part(doctype, "all@x"))

    def test_someone_without_any_company_still_lists_other_files(self):
        """授权的公司都停用了：单据的列表条件取当前公司会抛没有权限；这几类一个都不列，任务卡片等别的附件照常，不能整条报错。"""
        def refused(user=None):
            raise frappe.PermissionError("No company is available for this account")

        with mock.patch.object(T.companies, "active_company", refused), mock.patch.object(frappe, "clear_last_message", lambda: None, create=True):
            query = files.file_query("b@x")
        self.assertTrue(query.startswith("(COALESCE("))
        self.assertIn("where 1=0)", query)

    def test_listing_files_does_not_ask_the_books_to_check_the_masters(self):
        from pearnly_erp_portal.masters import access

        with mock.patch.object(access, "master_query", side_effect=AssertionError("touches the books")):
            self.assertIn("`tabERP Product`.`express_company` = 'CO-1'", self.part("ERP Product", "b@x"))

    def test_other_files_and_the_superuser_are_untouched(self):
        self.assertEqual(files.file_query("Administrator"), "")
        self.assertTrue(files.file_query("b@x").startswith("(COALESCE(`tabFile`.attached_to_doctype, '') not in ('Purchase Document', "))


class EveryAttachedDocumentIsCovered(unittest.TestCase):
    def test_each_one_has_its_own_list_condition(self):
        """没登记列表条件的单据等于不收窄。登记有三种写法：逐个赋值、几张一起循环、`update({...})`；这里只认登记过条件的那几段。"""
        direct = set(re.findall(r'permission_query_conditions\["([^"]+)"\]', HOOKS))
        for names, body in re.findall(r"for _doctype(?:, _query)? in \((.*?)\):\n((?:    [^\n]*\n)+)", HOOKS, re.S):
            if "permission_query_conditions[_doctype]" in body:
                direct |= set(re.findall(r'"([A-Z][^"]+)"', names))
        for block in re.findall(r"permission_query_conditions(?:\.update\(| = )\{(.*?)\}", HOOKS, re.S):
            direct |= set(re.findall(r'"([^"]+)":', block))
        self.assertLessEqual(set(files.ATTACHED), direct | set(files.QUIET))

    def test_the_file_list_goes_through_it(self):
        self.assertRegex(HOOKS, r'"File": \["pearnly_erp_portal\.work\.access\.file_query", "pearnly_erp_portal\.access\.files\.file_query"\]')

    def test_every_place_that_attaches_a_file_is_in_the_list(self):
        """业务代码里往上挂附件的单据类型都要在名单里（新加一种忘了登记就红）。任务卡片按看板判；公司标志是公开资料。"""
        app = T.ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
        found = set()
        for path in app.rglob("*.py"):
            if path.name.startswith("test_"):
                continue
            text = path.read_text(encoding="utf-8")
            names = dict(re.findall(r'^([A-Z_]+) = "([^"]+)"', text, re.M))
            for value in re.findall(r'"?attached_to_doctype"?\s*(?:==|:|=|!=)\s*([\w".]+(?: [A-Z][\w ]+")?)', text):
                value = value.strip()
                found.add(value.strip('"') if value.startswith('"') else names.get(value.split(".")[-1], ""))
        found -= {"", "ERP Work Card", "ERP Company"}
        self.assertLessEqual(found, set(files.ATTACHED))
        self.assertLessEqual({"ERP Collection", "ERP Stock Entry", "ERP Product"}, found)  # 扫描本身认得出常见写法


if __name__ == "__main__":
    unittest.main()
