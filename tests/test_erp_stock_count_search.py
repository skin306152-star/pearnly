"""盘点录入框、盘点明细、LINE 手机盘点认同一套物料字段（12-10 polymer：录入框按系统编码 P-… 搜得到、明细里搜不到；
12-12 S1：全部物料搜索框的字段只在 `masters.search_rules` 定义一次）。

录入框的服务端查询 `count_products` 用 `link_search.text_condition`（名称、全部码、特性、记录号、分类名、单位条码）；
明细行带 `search_values`（物料现在的可搜字段）与 `unit_barcodes`，服务端 `list_items(q=…)`（`_row_found`）与网页明细搜索框
（`stocktake.js` 的 `detail_found`）同一口径；LINE 手机盘点手打的字对不上码时按同一查询找。

Run with Frappe installed. No Site, Redis or network: database reads are replaced.
"""
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
DESK = APP / "public/desk/stocktake.js"
LINE_PAGE = APP / "www/stocktake.html"


def frappe_dict(**values):
    import frappe

    return frappe._dict(values)


class Meta:
    def has_field(self, field):
        return True


class StockCountSearch(unittest.TestCase):
    def _entry_query(self, txt, product=None):
        from pearnly_erp_portal.inventory import count
        from pearnly_erp_portal.masters import link_search

        seen = []

        def sql(query, params, as_dict=False):
            seen.append((query, params))
            return []

        task = types.SimpleNamespace(name="STC-1", warehouse="WH-1")
        with mock.patch.object(count.guard, "require"), mock.patch.object(count, "_get", return_value=task), \
                mock.patch.object(count, "count_company", return_value="CO-1"), \
                mock.patch.object(link_search.frappe, "get_meta", return_value=Meta()), \
                mock.patch.object(count.frappe, "db", types.SimpleNamespace(sql=sql)):
            count.count_products(count="STC-1", txt=txt, product=product)
        return seen[-1]

    def test_entry_search_uses_the_one_product_definition(self):
        from pearnly_erp_portal.masters import search_rules

        query, params = self._entry_query("P-000226")
        self.assertEqual(params["like"], "%P-000226%")
        self.assertEqual(params["text"], "P-000226")
        for field in search_rules.fields(search_rules.PRODUCT):
            self.assertIn(f"`tabERP Product`.`{field}` like %(like)s", query)
        self.assertIn("`tabERP Product`.`category` in (select `name` from `tabERP Product Category` where `category_name` like %(like)s)", query)
        self.assertIn("`tabERP Product`.`name` in (select `parent` from `tabERP Product Unit` where `parenttype` = 'ERP Product' "
                      "and `barcode` = %(text)s)", query)

    def test_entry_search_takes_percent_and_underscore_literally_and_words_in_order(self):
        _query, params = self._entry_query(" oak   50%_x ")
        self.assertEqual(params["like"], "%oak%50\\%\\_x%")

    def test_nothing_typed_lists_everything_in_scope_and_a_picked_product_is_checked(self):
        query, params = self._entry_query("")
        self.assertNotIn("like", params)
        self.assertIn("and 1=1", query)
        query, params = self._entry_query("oak", product="PRD-9")
        self.assertEqual(params["product"], "PRD-9")
        self.assertIn("`tabERP Product`.name = %(product)s", query)

    def test_rows_carry_the_current_fields_and_unit_barcodes_for_the_detail_search(self):
        from pearnly_erp_portal.inventory import count

        product = {"name": "PRD-1", "category": "CAT-1", "attribute": "Light brown", "product_name": "TRMB09 Natural Oak 2.8m",
                   "code": "P-000226", "internal_code": "TC-FT-0028-000000-00", "express_code": None,
                   "barcode": "TC001278", "qr_payload": None}

        def get_all(doctype, **kwargs):
            if doctype == "ERP Product Unit":
                return [frappe_dict(parent="PRD-1", barcode="BOX-12")]
            return [frappe_dict(**product)]

        row = frappe_dict(product="PRD-1", product_name="old name", code="TC-FT-0028-000000-00", barcode="TC001278")
        with mock.patch.object(count.frappe, "get_all", side_effect=get_all), \
                mock.patch.object(count.product_categories, "names", return_value={"CAT-1": "Flooring"}):
            count._with_specs([row], searchable=True)
            plain = frappe_dict(product="PRD-1")
            count._with_specs([plain])
        self.assertNotIn("search_values", plain)  # LINE 手机页按物料取行不带
        self.assertIn("P-000226", row.search_values)
        self.assertIn("TRMB09 Natural Oak 2.8m", row.search_values)
        self.assertIn("PRD-1", row.search_values)
        self.assertEqual(row.unit_barcodes, ["BOX-12"])
        self.assertEqual(row.category, "Flooring")
        row.actual_positions = "1A01 · A-3 (2)"
        words = lambda text: count.search_rules.words(text)  # noqa: E731
        for typed in ("p-000226", "natural oak", "flooring", "light", "PRD-1", "box-12", "old name", "1a01", "oak p-000226",
                      "name TC-FT"):  # 跨两格的整串（以前整串包含能搜到）照样搜到
            self.assertTrue(count._row_found(row, words(typed)), typed)
        for typed in ("oak trmb09", "oak natural"):  # 不论先后（12-22）
            self.assertTrue(count._row_found(row, words(typed)), typed)
        for typed in ("box-1", "dark", "oak dark"):  # 单位条码只认完全相同；少一个词不算
            self.assertFalse(count._row_found(row, words(typed)), typed)

    def test_desk_detail_search_uses_the_same_rule(self):
        text = DESK.read_text(encoding="utf-8")
        self.assertIn("function detail_found(r, q)", text)
        self.assertIn("...(r.search_values || [])", text)
        self.assertIn("(r.unit_barcodes || [])", text)
        self.assertIn("(!q || detail_found(r, q))", text)

    def test_line_page_searches_typed_text_but_scans_only_exact_codes(self):
        page = LINE_PAGE.read_text(encoding="utf-8")
        self.assertIn("lookup(code, '', true)", page)                      # 点「查询」= 手打
        self.assertIn("startCamera((code) => lookup(code))", page)        # 相机扫码不带 typed
        self.assertIn("typed: typed ? 1 : 0", page)
        self.assertIn("t('stock.field.search')", page)

    def test_line_lookup_falls_back_to_the_entry_search_only_when_typed(self):
        from pearnly_erp_portal.inventory import line_mobile

        counts = line_mobile.counts
        hits = [frappe_dict(name="PRD-1", product_name="Oak A", attribute="", code="P-1", internal_code=""),
                frappe_dict(name="PRD-2", product_name="Oak B", attribute="", code="P-2", internal_code="TC-2")]
        with mock.patch.object(line_mobile, "as_ticket_user"), \
                mock.patch.object(counts, "count_company", return_value="CO-1"), \
                mock.patch.object(counts, "products_of_code", return_value=[]), \
                mock.patch.object(counts, "unit_of_code", return_value=None), \
                mock.patch.object(counts, "count_products", return_value=hits) as search:
            scanned = line_mobile.api_line_stocktake_lookup(name="STC-1", code="oak")
            typed = line_mobile.api_line_stocktake_lookup(name="STC-1", code="oak", typed="1")
        self.assertEqual(scanned, {})                     # 相机扫码：对不上码就是没有（出新建），不模糊找
        search.assert_called_once_with(count="STC-1", txt="oak", page_len=line_mobile.TEXT_MATCHES)
        self.assertEqual([row["name"] for row in typed["candidates"]], ["PRD-1", "PRD-2"])
        self.assertEqual(typed["candidates"][1]["code"], "TC-2")


if __name__ == "__main__":
    unittest.main()
