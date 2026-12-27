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
    """客户 / 供应商列表页、CC「列出客户 / 供应商」、客户 / 供应商引导卡（都经 `link_search.or_filters`）：库里取候选，再按共用规则定。"""

    stored = False   # 这个站点还没加上存好的那一列：现算，列名都在查询里

    def search(self, text, rows, doctype="ERP Customer"):
        from pearnly_erp_portal.masters import link_search

        sql = []

        def run(query, values, as_dict=False):
            sql.append((query, values))
            return [frappe._dict(row) for row in rows]

        with mock.patch.object(link_search.frappe, "get_meta", return_value=Meta()), \
                mock.patch.object(link_search.search_column, "ready", return_value=self.stored), \
                mock.patch.object(link_search.access, "master_query", return_value="(`tabERP Customer`.`express_company` = 'CO-1')"), \
                mock.patch.object(link_search.frappe, "db", mock.Mock(sql=mock.Mock(side_effect=run))):
            return link_search.or_filters(doctype, text), sql

    def test_every_searched_column_is_in_the_candidates_and_the_scope_is_kept(self):
        from pearnly_erp_portal.masters import search_rules

        found, sql = self.search("081 234 5678", [{"name": "CUST-7", "customer_name": "ลีฟ", "contact_phone": "081-234-5678"},
                                                  {"name": "CUST-8", "customer_name": "Other", "contact_phone": "099"}])
        self.assertEqual(found, [["name", "in", ["CUST-7"]]])       # 候选只会多取，定不定由共用规则
        query, values = sql[0]
        for column in search_rules.fields("ERP Customer"):
            self.assertIn(f"`{column}`", query)
        self.assertIn("'CO-1'", query)                              # 范围同列表的权限钩子（本人当前公司 + 本地档）
        self.assertEqual((values["code"], values["take"]), ("%0812345678%", 500))

    def test_typos_are_looked_for_only_when_nothing_else_is_found(self):
        found, sql = self.search("somchai", [{"name": "S1", "customer_name": "Somchai Trading"}])
        self.assertEqual((found, len(sql)), ([["name", "in", ["S1"]]], 1))
        found, sql = self.search("semchia", [{"name": "S1", "customer_name": "Somchat Trading"}])
        self.assertEqual((found, len(sql)), ([["name", "in", [""]]], 2))      # 差两处：7 个字只容一处
        found, sql = self.search("somchai", [{"name": "S1", "customer_name": "Somchat Trading"}])
        self.assertEqual((found, len(sql)), ([["name", "in", ["S1"]]], 2))

    def test_a_table_without_the_owner_column_is_scoped_by_the_given_company(self):
        from pearnly_erp_portal.masters import link_search

        with mock.patch.object(link_search, "or_filters", wraps=link_search.or_filters) as asked, \
                mock.patch.object(link_search.search_column, "ready", return_value=True), \
                mock.patch.object(link_search.frappe, "get_meta", return_value=Meta()), \
                mock.patch.object(link_search.access, "master_query", side_effect=AssertionError), \
                mock.patch.object(link_search.frappe, "db", mock.Mock(sql=mock.Mock(return_value=[]))) as db:
            link_search.masters("ERP Department", [["company", "=", "CO-1"], ["is_active", "=", 1]], "ฝ่ายขาย")
        self.assertEqual(asked.call_args.kwargs["within"], {"company": "CO-1", "is_active": 1})
        query, values = db.sql.call_args_list[0].args
        self.assertIn("`company` = %(w_company)s", query)
        self.assertEqual(values["w_company"], "CO-1")

    def test_a_full_page_of_similar_names_is_still_listed(self):
        close = [{"name": f"S{at}", "customer_name": "Somchat Trading"} for at in range(500)]
        from pearnly_erp_portal.masters import link_search

        with mock.patch.object(link_search, "_candidates", side_effect=lambda *a, typos=False, **k: [frappe._dict(row) for row in close] if typos else []), \
                mock.patch.object(link_search.frappe, "get_meta", return_value=Meta()), \
                mock.patch.object(link_search.access, "master_query", return_value=""):
            found = link_search.or_filters("ERP Customer", "somchai")
        self.assertEqual(len(found[0][2]), 500)

    def test_the_stored_column_is_read_once_it_is_there(self):
        self.stored = True
        query = self.search("somchai", [])[1][0][0]
        self.assertIn("`search_key` as hay", query)
        self.assertNotIn("regexp_replace", query)

    def test_nothing_typed_filters_nothing(self):
        found, sql = self.search("  - ", [])
        self.assertEqual((found, sql), (None, []))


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


class SimilarNames(unittest.TestCase):
    """搜出来的几个档是不是都靠容错字（`link_search.similar`）：按可搜的全部几栏判，含分类名、售卖单位条码（12-27 D-141）。"""

    def test_a_category_or_a_unit_barcode_is_a_plain_match(self):
        from pearnly_erp_portal.masters import link_search

        product = {"name": "P-1", "product_name": "Cable HDMI", "code": "P-000101", "category": "CAT-1"}
        tables = {"ERP Product": [product], "ERP Product Category": [("CAT-1", "Cables")], "ERP Product Unit": []}

        def get_all(doctype, filters=None, **_kwargs):
            if "Unit" in doctype:
                return [{"name": "U"}] if "885000" in str(filters) else []
            return tables["ERP Product Category"] if "Categor" in doctype else [link_search.frappe._dict(product)]

        with mock.patch.object(link_search.frappe, "get_all", get_all, create=True), \
                mock.patch.object(link_search, "_searched_columns", return_value=["name", "product_name", "code"]):
            found = {typed: link_search.similar("ERP Product", ["P-1"], typed) for typed in ("cables", "cable", "885000", "cablle", "", "P-000101")}
        self.assertEqual(found, {"cables": False, "cable": False, "885000": False, "cablle": True, "": False, "P-000101": False})
        self.assertFalse(link_search.similar("ERP Product", [], "x"))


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
            self.assertEqual(or_filters.call_args.args, ("ERP Customer", "0812345678"))
            self.assertFalse(or_filters.call_args.kwargs["owned"])   # 没有公司的人照旧不按公司分
            self.assertIs(get_all.call_args.kwargs["or_filters"], searched)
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
            # 是不是靠容错字才对上由搜的这一步说（LINE 写「名称相近」）：按税号零错字对上的不算，尽管名称里没有打的字（12-27 D-141）
            self.assertEqual([precheck.search_rows("book", "purchase", "parties", typed)["similar"] for typed in ("0105536", "acme", "tradng", "")],
                             [False, False, True, False])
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
