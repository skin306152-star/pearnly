"""主档按打的字找的规则（`masters/search_rules.py`）：选择框、LINE 选客户 / 供应商、收款选客户同一份（11-15 真机）。

No Frappe needed: the module is pure.
"""
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps" / "pearnly_erp_portal" / "pearnly_erp_portal"
spec = importlib.util.spec_from_file_location("search_rules", APP / "masters" / "search_rules.py")
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


class SearchRules(unittest.TestCase):
    def test_columns_are_the_doctype_search_fields_with_the_title_first(self):
        # 物料、客户、供应商、仓库：搜索框认的列 = DocType 的 search_fields（原生 Link 框同一份），名称列在前
        self.assertEqual(set(rules.TITLE_OF), set(rules.COLUMNS))
        for doctype, title in rules.TITLE_OF.items():
            folder = doctype.lower().replace(" ", "_")
            meta = json.loads((APP / "pearnly_erp_portal" / "doctype" / folder / f"{folder}.json").read_text())
            fields = [field.strip() for field in meta["search_fields"].split(",") if field.strip()]
            self.assertEqual(rules.columns(doctype), tuple(dict.fromkeys([title, *fields])), doctype)

    def test_several_words_must_all_be_there_in_order(self):
        self.assertEqual(rules.pattern("  rice   co "), "%rice%co%")

    def test_a_phone_is_compared_by_its_digits(self):
        # 11-15 真机：库里 081-234-5678，打 0812345678 搜不到；反过来也一样
        self.assertEqual(rules.phone_digits("0812345678"), "0812345678")
        self.assertEqual(rules.phone_digits(" 081-234 5678 "), "0812345678")
        self.assertEqual(rules.phone_digits("+66 (81) 234.5678"), "66812345678")
        self.assertEqual(rules.phone_digits("ร้าน 081"), "")   # 夹着字的不当电话
        self.assertEqual(rules.phone_digits("12"), "")
        expr = rules.phone_column("contact_phone")
        for mark in ("-", " ", ".", "(", ")"):
            self.assertIn(f"'{mark}', ''", expr)
        self.assertIn("ifnull(`contact_phone`, '')", expr)
        self.assertEqual(set(rules.PHONES), {"ERP Customer", "ERP Supplier"})
        for doctype, columns in rules.PHONES.items():
            self.assertTrue(set(columns) <= set(rules.columns(doctype)), doctype)

    def test_a_prefix_typed_together_with_the_name_still_finds_the_full_name(self):
        # 主档显示名是「前缀 + 空格 + 核心名」（CC 桌面版 1.12.22 报 PRENAM）；人常连着打
        self.assertEqual(rules.pattern("ร้านลีฟ"), "%ร้าน%ลีฟ%")
        self.assertEqual(rules.pattern("บริษัทเอบีซี จำกัด"), "%บริษัท%เอบีซี%จำกัด%")
        self.assertEqual(rules.pattern("หจก.ทอง"), "%หจก.%ทอง%")
        self.assertEqual(rules.pattern("ร้าน"), "%ร้าน%")  # 只打前缀不拆
        stored = ["ร้าน ลีฟทดสอบ 1115", "ร้านลีฟทดสอบ 1115"]
        for typed in ("ร้านลีฟ", "ร้าน ลีฟ", "ลีฟทดสอบ"):
            like = ".*".join(map(re.escape, rules.pattern(typed).strip("%").split("%")))  # ``like`` 的「%」= 任意串
            for name in stored:
                self.assertRegex(name, like, typed)


class OneDefinition(unittest.TestCase):
    """12-12 S1 物料 / S2 仓库：全部搜索框认的字段只在 `search_rules` 定义一次（`link_search` 生成 SQL / ``or_filters``，
    已取回的行用 `row_matches`）。"""

    PRODUCT = {"name": "PRD-00042", "product_name": "TRMB09 Natural Oak 2.8m", "code": "P-000226",
               "internal_code": "TC-FT-0028-000000-00", "express_code": "EX-77", "barcode": "TC001278",
               "qr_payload": "https://example.test/q/9", "attribute": "Light brown", "category_name": "Flooring"}
    WAREHOUSE = {"name": "WH-00003", "warehouse_name": "1A01-ลาดพร้าว71", "warehouse_code": "2A01", "express_code": "01"}

    def test_product_fields_cover_every_code_and_the_record_name(self):
        fields = rules.fields(rules.PRODUCT)
        for column in ("name", "product_name", "code", "internal_code", "express_code", "barcode", "qr_payload", "attribute"):
            self.assertIn(column, fields)
        self.assertIn(rules.CATEGORY_NAME, rules.row_fields(rules.PRODUCT))
        self.assertEqual(rules.PRODUCT_CATEGORY, ("ERP Product Category", "category_name"))
        self.assertEqual(rules.PRODUCT_UNIT_BARCODE, ("ERP Product Unit", "barcode"))

    def test_a_product_is_found_by_any_of_its_fields(self):
        for typed in ("trmb09", "natural oak", "P-000226", "p-0002", "TC-FT-0028", "ex-77", "TC001278", "q/9", "light",
                      "flooring", "PRD-00042", "trmb09 oak", ""):
            self.assertTrue(rules.row_matches(self.PRODUCT, typed, rules.PRODUCT), typed)
        for typed in ("oak trmb09", "P-999", "dark"):
            self.assertFalse(rules.row_matches(self.PRODUCT, typed, rules.PRODUCT), typed)

    def test_a_warehouse_is_found_by_name_code_express_code_and_record_name(self):
        self.assertEqual(rules.fields(rules.WAREHOUSE), ("name", "warehouse_name", "warehouse_code", "express_code"))
        for typed in ("1A01", "ลาดพร้าว", "2a01", "01", "WH-00003"):
            self.assertTrue(rules.row_matches(self.WAREHOUSE, typed, rules.WAREHOUSE), typed)
        self.assertFalse(rules.row_matches(self.WAREHOUSE, "3B02", rules.WAREHOUSE))

    def test_what_a_whole_phrase_found_before_is_still_found(self):
        # 主会话 12-12 (a)：以前按整串包含（或单列包含）能搜到的，多词按序后照样搜到——多词按序只放宽、不收紧
        values = list(self.PRODUCT.values()) + list(self.WAREHOUSE.values())
        for value in values:
            for begin in range(0, len(value), 3):
                for end in range(begin + 1, len(value) + 1, 4):
                    typed = value[begin:end]
                    if typed.strip():
                        self.assertTrue(rules.text_matches(value, rules.words(" ".join(typed.split()))), (value, typed))
                        like = ".*".join(map(re.escape, rules.pattern(typed).strip("%").replace("\\", "").split("%")))
                        self.assertRegex(value.casefold(), like.casefold(), (value, typed))

    def test_percent_and_underscore_are_taken_literally(self):
        # 统一转义：打的 % _ \ 当字面量（以前只有盘点两处转义；以前把它们当通配符的入口这一点是有意收紧）
        self.assertEqual(rules.pattern("50%"), "%50\\%%")
        self.assertEqual(rules.pattern("P_01"), "%P\\_01%")
        self.assertEqual(rules.pattern("a\\b"), "%a\\\\b%")
        self.assertTrue(rules.text_matches("SALE 50% OFF", ["50%"]))
        self.assertFalse(rules.text_matches("P-01", ["P_01"]))


if __name__ == "__main__":
    unittest.main()
