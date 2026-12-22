"""S3 客户 / 供应商搜索（12-14）：各入口认的字段同一份（`masters.search_rules`）。

Run with Frappe installed. No Site, Redis or network: the database calls are replaced.
"""
import unittest
from unittest import mock

import frappe


class Meta:
    def has_field(self, column):
        return True


class ListPaths(unittest.TestCase):
    """客户 / 供应商列表页、CC「列出客户 / 供应商」、客户 / 供应商引导卡（都经 `link_search.or_filters`）。"""

    def test_every_searched_column_and_the_phone_by_its_digits(self):
        from pearnly_erp_portal.masters import link_search, search_rules

        sql = []

        def run(query, values, pluck=False):
            sql.append((query, values))
            return ["CUST-00007"]

        with mock.patch.object(link_search.frappe, "get_meta", return_value=Meta()), \
                mock.patch.object(link_search.access, "master_query", return_value="(`tabERP Customer`.`express_company` is null or `tabERP Customer`.`express_company` = 'CO-1')"), \
                mock.patch.object(link_search.frappe, "db", mock.Mock(sql=mock.Mock(side_effect=run))):
            found = link_search.or_filters("ERP Customer", "0812345678")
        self.assertEqual([item[0] for item in found[:-1]], list(search_rules.fields("ERP Customer")))
        self.assertEqual({item[2] for item in found[:-1]}, {"%0812345678%"})
        self.assertEqual(found[-1], ["name", "in", ["CUST-00007"]])
        query, values = sql[0]
        self.assertIn("replace(", query)               # 去横线、空格等再比
        self.assertIn("'CO-1'", query)                 # 范围同列表的权限钩子（本人当前公司 + 本地档）
        self.assertEqual((values["phone"], values["limit"]), ("%0812345678%", 50))

    def test_words_are_not_a_phone(self):
        from pearnly_erp_portal.masters import link_search

        with mock.patch.object(link_search.frappe, "get_meta", return_value=Meta()), \
                mock.patch.object(link_search.frappe, "db", mock.Mock()) as db:
            found = link_search.or_filters("ERP Supplier", "nbc bangna")
        db.sql.assert_not_called()
        self.assertEqual([item[0] for item in found],
                         ["name", "supplier_name", "express_code", "tax_id", "phone", "branch_no", "branch_name"])
        self.assertEqual({item[2] for item in found}, {"%nbc%bangna%"})


class LinePartyChoice(unittest.TestCase):
    """LINE 录单选客户 / 供应商：库里按电话、简称、分店、联系人、邮箱找到的几条不在 `match` 里又被筛掉，但只有编码、税号整串相同才直接选上。"""

    ROWS = [("CUST-1", "ร้าน ลีฟทดสอบ", ["C-0042", "0105555167627"],
             ["CUST-1", "081-234-5678", "Leaf", "00003", "Somchai", "buyer@leaf.example"]),
            ("CUST-2", "NBC Trading", ["C-0099", "0105536012345"], ["CUST-2", "", "", "", "", ""])]

    def test_found_by_the_other_columns(self):
        from pearnly_erp_portal.integrations import line_flow

        for typed in ("0812345678", "081 234 5678", "leaf", "somchai", "buyer@leaf", "00003"):
            exact, found = line_flow.match(self.ROWS, typed)
            self.assertIsNone(exact, typed)
            self.assertEqual([key for key, _label in found], ["CUST-1"], typed)

    def test_only_a_code_or_tax_id_picks_at_once(self):
        from pearnly_erp_portal.integrations import line_flow

        self.assertEqual(line_flow.match(self.ROWS, "c-0042")[0], "CUST-1")
        self.assertEqual(line_flow.match(self.ROWS, "0105536012345")[0], "CUST-2")
        self.assertIsNone(line_flow.match(self.ROWS, "Leaf")[0])   # 简称整串相同也只列出来点
        # 公司、仓库仍是三项一行
        self.assertEqual(line_flow.match([("CO-1", "Acme", ["0105555000001"])], "0105555000001")[0], "CO-1")


class DocumentPartyCell(unittest.TestCase):
    """采购 / 销售单的供应商 / 客户格：没公司时打字也走同一份字段（原来另有一份只认名称、编码、税号）。"""

    def test_typed_without_a_company(self):
        from pearnly_erp_portal.masters import selection

        searched = [["searched"]]
        with mock.patch.object(selection.guard, "require"), \
                mock.patch.object(selection.companies, "allowed_companies", return_value=[]), \
                mock.patch.object(selection.companies, "active_company", side_effect=frappe.PermissionError), \
                mock.patch("pearnly_erp_portal.masters.link_search.or_filters", return_value=searched) as or_filters, \
                mock.patch.object(selection.frappe, "get_all", return_value=[]) as get_all:
            selection.api_choices("customer", "sales", txt="0812345678")
            or_filters.assert_called_once_with("ERP Customer", "0812345678")
            self.assertIs(get_all.call_args.kwargs["or_filters"], searched)
            with mock.patch.object(selection.frappe, "get_list", side_effect=frappe.PermissionError), \
                    mock.patch.object(selection.frappe, "get_meta", return_value=Meta()):
                selection.api_choices("customer", "sales", txt="acme trading")   # 两个词先看有没有按先后的：不要主档权限
            self.assertIsNone(get_all.call_args.kwargs["or_filters"])
            selection.api_choices("supplier", "purchase", txt="C-0042", scan=1)   # 回车按名称、编码完全相同
            self.assertEqual(get_all.call_args.kwargs["or_filters"],
                             [["supplier_name", "=", "C-0042"], ["express_code", "=", "C-0042"], ["tax_id", "=", "C-0042"],
                              ["name", "=", "C-0042"]])


class LedgerParties(unittest.TestCase):
    """待处理 / 代录选账套里的对方（`express.precheck.search_rows`）：编码、名称、税号、分店号；回给卡片的只有编码、名称。"""

    def test_found_by_tax_id_and_branch(self):
        from pearnly_erp_portal.express import precheck

        reported = {"reported_suppliers": [{"code": "S1", "name": "NBC Trading", "tax_id": "0105536012345", "branch": "00012"},
                                           {"code": "S2", "name": "Acme", "tax_id": "0105555000001", "branch": "00000"}]}
        with mock.patch.object(precheck.facts, "load", return_value={}), \
                mock.patch.object(precheck.facts, "reported", return_value=reported):
            for typed, codes in (("0105536", ["S1"]), ("00012", ["S1"]), ("nbc s1", ["S1"]), ("s1 nbc", ["S1"]), ("acme", ["S2"])):
                found = precheck.search_rows("book", "purchase", "parties", typed)
                self.assertEqual([row["code"] for row in found["options"]], codes, typed)
            first = precheck.search_rows("book", "purchase", "parties", "")["options"]
            self.assertEqual(first[0], {"code": "S1", "name": "NBC Trading"})
            self.assertEqual(first[-1]["code"], "__new__")  # 「新建」在已有档之后（提问重做 12-16，各入口同一位置）


class CoworkLedgerParties(unittest.TestCase):
    def test_found_by_tax_id_and_branch(self):
        from pearnly_core.write_precheck import contracts as card

        row = {"code": "S1", "name": "NBC Trading", "tax_id": "0105536012345", "branch": "00012"}
        for typed in ("0105536", "00012", "nbc s1", "s1 nbc", "trading nbc", ""):
            self.assertEqual(card.searched([row], typed, True), [row], typed)
        self.assertEqual(card.searched([row], "nbc s2", True), [])
        self.assertEqual(card.searched([row], "0105536"), [])   # 科目、存货只比编码、名称


if __name__ == "__main__":
    unittest.main()
