"""盘点录入框、盘点明细认同一套物料字段（12-10 polymer：录入框按系统编码 P-… 搜得到、明细里搜不到；
12-12 S1：全部物料搜索框的字段只在 `masters.search_rules` 定义一次）。

录入框的服务端查询 `count_products` 用 `link_search.listed`（同全部物料搜索框一套规则；打了字就在全公司的物料里找，12-31）；
明细行带 `search_values`（物料现在的可搜字段）与 `unit_barcodes`，服务端 `list_items(q=…)`（`_row_found`）与网页明细搜索框
（`stocktake.js` 的 `detail_found`）同一口径。

Run with Frappe installed. No Site, Redis or network: database reads are replaced.
"""
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
DESK = APP / "public/desk/stocktake.js"


def frappe_dict(**values):
    import frappe

    return frappe._dict(values)


class Meta:
    def has_field(self, field):
        return True


class StockCountSearch(unittest.TestCase):
    def _entry_query(self, txt, answer=()):
        """录入框一次查询：回 ``(交给共用搜索的参数, 回的行)``。"""
        from pearnly_erp_portal.inventory import count

        seen = {}

        def listed(doctype, where, values, text, order, columns, **options):
            seen.update(doctype=doctype, where=where, values=values, text=text, order=order, columns=columns, **options)
            return list(answer)

        task = frappe_dict(name="STC-1", warehouse="WH-1")
        with mock.patch.object(count.guard, "require"), mock.patch.object(count, "_get", return_value=task), \
                mock.patch.object(count, "count_company", return_value="CO-1"), \
                mock.patch.object(count.link_search, "listed", listed):
            rows = count.search_count_products(count="STC-1", txt=txt)
        return seen, rows

    def test_typing_searches_every_item_the_enter_key_would_find(self):
        # 12-31 线上：表没导进去，按编码打字下拉一条不出，回车却认到
        seen, _rows = self._entry_query(" 16-062-04 ")
        self.assertEqual((seen["doctype"], seen["text"]), ("ERP Product", "16-062-04"))
        self.assertIn("or is_active = 1)", seen["where"][1])
        self.assertNotIn("qty_on_hand", " ".join(seen["where"]))
        self.assertIn("express_company = %(company)s", seen["where"][0])
        self.assertIn("tabERP Stock Count Item", seen["order"][0])  # 同样像的：这份盘点的、这个仓在库的先列
        self.assertIn("qty_on_hand > 0", seen["order"][1])

    def test_a_count_from_a_sheet_is_searched_by_what_the_sheet_says(self):
        from pearnly_erp_portal.inventory import count

        rows = [frappe_dict(product="PRD-1", product_name="Their seal", code="T-1", barcode="", sheet_warehouse="WH-001"),
                frappe_dict(product="PRD-1", product_name="Their seal", code="T-1", barcode="", sheet_warehouse="Shed 2"),
                frappe_dict(product="PRD-2", product_name="Pump", code="T-2", barcode="", sheet_warehouse="WH-001")]

        def specs(found, searchable):
            for row in found:
                row.update(search_values=[], unit_barcodes=["BOX-2"] if row.product == "PRD-2" else [], category="", attribute="")

        def names(typed):
            with mock.patch.object(count.frappe, "get_all", return_value=[frappe_dict(**row) for row in rows]), \
                    mock.patch.object(count, "_with_specs", specs):
                return [row.name for row in count._sheet_products("STC-1", typed)]

        self.assertEqual(names(""), ["PRD-1", "PRD-2"])
        self.assertEqual(names("their seal"), ["PRD-1"])
        self.assertEqual(names("T-2"), ["PRD-2"])
        self.assertEqual(names("BOX-2"), ["PRD-2"])
        self.assertEqual(names("nothing like it"), [])

    def test_nothing_typed_lists_this_count_and_the_stock_here(self):
        seen, _rows = self._entry_query("")
        self.assertIn("qty_on_hand > 0", seen["where"][1])
        self.assertIsNone(seen["otherwise"])

    def test_a_code_no_text_matches_is_looked_up_the_way_enter_does(self):
        from pearnly_erp_portal.inventory import count

        seen, _rows = self._entry_query("08850001000019")
        with mock.patch.object(count, "products_of_code", return_value=[{"name": "PRD-9"}]) as by_code:
            self.assertEqual(seen["otherwise"](), ["PRD-9"])
        by_code.assert_called_once_with("08850001000019", "CO-1")

    def test_the_second_line_shows_the_code_people_know(self):
        _seen, rows = self._entry_query("seal", [frappe_dict(name="PRD-1", product_name="SEAL", code="P-000001", internal_code=None,
                                                             express_code="16-062-04", barcode="885")])
        self.assertEqual(rows, [["PRD-1", "SEAL", "16-062-04 · 885"]])

    def test_a_company_that_counts_unit_by_unit_also_lists_the_units(self):
        from pearnly_erp_portal.inventory import count, serials

        asked = []

        def get_all(doctype, **options):
            asked.append((doctype, options.get("filters")))
            if doctype == serials.DOCTYPE:
                return [frappe_dict(name="SRL-1", product="PRD-1", serial_no="MNTBB7A96P6000123", secondary_no="YS23", color="")]
            return [("PRD-1", "Navara")]

        def search(tracking):
            with mock.patch.object(count.guard, "require"), mock.patch.object(count, "_get"), \
                    mock.patch.object(count, "count_company", return_value="CO-1"), \
                    mock.patch.object(count.companies, "unit_tracking", return_value=tracking), \
                    mock.patch.object(count, "listed_units", return_value={}), \
                    mock.patch.object(count.document_search, "documents", lambda _doctype, filters, _text: (filters, None)), \
                    mock.patch.object(count.frappe, "get_all", get_all):
                return count.search_count_units(count="STC-1", txt="P6000123")

        self.assertEqual(search(True), [["SRL-1", "MNTBB7A96P6000123", "Navara · YS23"]])
        self.assertEqual(asked[0][1], {"company": "CO-1", "status": serials.IN_STOCK})
        self.assertEqual(search(False), [])

    def test_listed_asks_for_the_code_only_when_no_plain_match(self):
        from pearnly_erp_portal.masters import link_search

        hit, coded = frappe_dict(name="PRD-1"), frappe_dict(name="PRD-9")
        for found, total, plain, wanted in (([hit], 1, {"PRD-1": (True, False)}, ["PRD-1"]), ([hit], 1, {"PRD-1": (False, True)}, ["PRD-9"]),
                                            ([], 0, {}, ["PRD-9"]), ([hit], None, {}, ["PRD-1"])):
            with mock.patch.object(link_search, "_found", return_value=(found, total, plain)), \
                    mock.patch.object(link_search.frappe, "get_all", return_value=[coded]):
                rows = link_search.listed("ERP Product", [], {}, "x", [], [], otherwise=lambda: ["PRD-9"])
            self.assertEqual([row.name for row in rows], wanted)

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


if __name__ == "__main__":
    unittest.main()
