"""盘点明细的搜索框与录入框认同一套字段（12-10 polymer：录入框按系统编码 P-… 搜得到、明细里搜不到）。

字段只在 `products.codes.SEARCH_FIELDS` 一处定义：名称 + 认码的全部码（系统编码、内部编码、Express 编码、条码、二维码）。
录入框的服务端查询 `search_count_products` 逐列 like；明细行带 `search_text`（物料现在的名称与全部码），
服务端 `list_items(q=…)` 与网页明细搜索框（`stocktake.js`）都拿它比。

Run with Frappe installed. No Site, Redis or network: database reads are replaced.
"""
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
DESK = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/stocktake.js"


class StockCountSearch(unittest.TestCase):
    def test_search_fields_are_the_name_and_every_product_code(self):
        from pearnly_erp_portal.products import codes

        self.assertEqual(codes.SEARCH_FIELDS[0], "product_name")
        self.assertEqual(set(codes.SEARCH_FIELDS[1:]), set(codes.FIELDS))
        self.assertIn("code", codes.SEARCH_FIELDS)  # 系统编码 P-…：录入框一直认，明细以前不认

    def test_entry_search_likes_every_search_field(self):
        from pearnly_erp_portal.inventory import count
        from pearnly_erp_portal.products import codes

        seen = []

        def sql(query, params, as_dict=False):
            seen.append((query, params))
            return []

        task = types.SimpleNamespace(name="STC-1", warehouse="WH-1")
        with mock.patch.object(count.guard, "require"), mock.patch.object(count, "_get", return_value=task), \
                mock.patch.object(count, "count_company", return_value="CO-1"), \
                mock.patch.object(count.frappe, "db", types.SimpleNamespace(sql=sql)):
            count.search_count_products(count="STC-1", txt="P-000226")
        query, params = seen[-1]
        self.assertEqual(params["like"], "%P-000226%")
        for field in codes.SEARCH_FIELDS:
            self.assertIn(f"`tabERP Product`.`{field}` like %(like)s", query)

    def test_rows_carry_the_current_name_and_codes_for_the_detail_search(self):
        from pearnly_erp_portal.inventory import count

        product = {"name": "PRD-1", "category": None, "attribute": None, "product_name": "TRMB09 Natural Oak 2.8m",
                   "code": "P-000226", "internal_code": "TC-FT-0028-000000-00", "express_code": None,
                   "barcode": "TC001278", "qr_payload": None}
        row = frappe_dict(product="PRD-1", product_name="old name", code="TC-FT-0028-000000-00", barcode="TC001278")
        with mock.patch.object(count.frappe, "get_all", return_value=[frappe_dict(**product)]), \
                mock.patch.object(count.product_categories, "names", return_value={}):
            count._with_specs([row], searchable=True)
            plain = frappe_dict(product="PRD-1")
            count._with_specs([plain])
        self.assertNotIn("search_text", plain)  # LINE 手机页按物料取行不带
        self.assertIn("P-000226", row.search_text)
        self.assertIn("TRMB09 Natural Oak 2.8m", row.search_text)
        self.assertNotIn("None", row.search_text)

    def test_desk_detail_search_matches_search_text(self):
        text = DESK.read_text(encoding="utf-8")
        self.assertIn("r.actual_positions,r.search_text].join(\" \")", text)


def frappe_dict(**values):
    import frappe

    return frappe._dict(values)


if __name__ == "__main__":
    unittest.main()
