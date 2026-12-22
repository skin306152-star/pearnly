"""主档按打的字找的规则（`masters/search_rules.py`）：选择框、LINE 选客户 / 供应商、收款选客户同一份（11-15 真机）。

No Frappe needed: the module is pure.
"""
import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps" / "pearnly_erp_portal" / "pearnly_erp_portal"
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))  # 共用的比法 `pearnly_core.desk.text_search`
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
                      "flooring", "PRD-00042", "trmb09 oak", "oak trmb09", ""):  # 不论先后（12-22）
            self.assertTrue(rules.row_matches(self.PRODUCT, typed, rules.PRODUCT), typed)
        for typed in ("oak dark", "P-999", "dark"):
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


class Parties(unittest.TestCase):
    """12-14 S3 客户 / 供应商：全部入口（选择框、单据客户 / 供应商格、LINE、收款、列表页、CC、收银台客户框）认同一份字段。"""

    CUSTOMER = {"name": "CUST-00007", "customer_name": "ร้าน ลีฟทดสอบ 1115", "express_code": "C-0042", "tax_id": "0105555167627",
                "contact_phone": "081-234-5678", "short_name": "Leaf", "branch_no": "00003", "contact_person": "Somchai",
                "contact_email": "buyer_01@leaf.example"}
    SUPPLIER = {"name": "SUP-00011", "supplier_name": "NBC Trading", "express_code": "S-77", "tax_id": "0105536012345",
                "phone": "02 555 0101", "branch_no": "00012", "branch_name": "Bangna"}

    def test_customer_and_supplier_fields(self):
        self.assertEqual(rules.fields("ERP Customer"), ("name", "customer_name", "express_code", "tax_id", "contact_phone",
                                                         "short_name", "branch_no", "contact_person", "contact_email"))
        self.assertEqual(rules.fields("ERP Supplier"), ("name", "supplier_name", "express_code", "tax_id", "phone",
                                                         "branch_no", "branch_name"))
        # 选择框下拉的说明列 = 名称后的前三列：账本编码、税号、电话（`link_search.search`）
        for doctype in ("ERP Customer", "ERP Supplier"):
            self.assertEqual(rules.columns(doctype)[1:4][:2], ("express_code", "tax_id"))

    def test_a_customer_is_found_by_any_of_its_fields(self):
        for typed in ("ลีฟ", "ร้านลีฟ", "C-0042", "0105555", "081-234", "leaf", "00003", "somchai", "buyer_01@leaf", "CUST-00007"):
            self.assertTrue(rules.row_matches(self.CUSTOMER, typed, "ERP Customer"), typed)
        for typed in ("bangna", "C-9"):
            self.assertFalse(rules.row_matches(self.CUSTOMER, typed, "ERP Customer"), typed)

    def test_a_supplier_is_found_by_branch_too(self):
        for typed in ("nbc", "S-77", "00012", "bangna", "02 555", "SUP-00011"):
            self.assertTrue(rules.row_matches(self.SUPPLIER, typed, "ERP Supplier"), typed)
        self.assertFalse(rules.row_matches(self.SUPPLIER, "somchai", "ERP Supplier"))

    def test_a_ledger_party_row(self):
        # 账套读回的对方档：编码、名称、核心名、税号、分店号、电话（不论横线），几个词不论先后都要有；没有的键不比
        row = {"code": "C001", "name": "ร้าน ลีฟทดสอบ", "core": "ลีฟทดสอบ", "tax_id": "0105555167627", "branch": "00003",
               "phone": "081-234-5678"}
        for typed in ("c001", "ร้านลีฟ", "ลีฟ c001", "c001 ลีฟ", "0105555", "00003", "0812345678", "081 234", ""):
            self.assertTrue(rules.ledger_party_matches(row, typed), typed)
        for typed in ("c002", "ลีฟ c002", "0899999999"):
            self.assertFalse(rules.ledger_party_matches(row, typed), typed)
        self.assertTrue(rules.ledger_party_matches({"code": "S1", "name": "NBC"}, "nbc"))   # 上报的对方档没有电话、核心名
        self.assertEqual(rules.LEDGER_PARTY, ("code", "name", "core", "tax_id", "branch", "phone"))


class Documents(unittest.TestCase):
    """12-22 S4：每类单据、按台记录的搜索字段只在 `search_rules.DOCUMENTS` 定义一次（各入口用 ``document_filters``）。"""

    def test_a_document_is_found_by_every_number_party_and_tax_id(self):
        found = rules.document_filters("Purchase Document", "iv69")
        self.assertEqual([row[0] for row in found], ["name", "system_no", "doc_no", "ledger_docnum", "supplier_name",
                                                     "supplier_tax_id", "summary"])
        self.assertTrue(all(row[1:] == ["like", "%iv69%"] for row in found))
        self.assertIn("customer.tax_id", [row[0] for row in rules.document_filters("ERP Sales Document", "iv69")])

    def test_what_every_entry_found_before_is_still_searched(self):
        before = {"Purchase Document": {"supplier_name", "doc_no", "system_no", "summary", "supplier_tax_id", "ledger_docnum"},
                  "ERP Sales Document": {"buyer_name", "system_no", "summary", "note", "ledger_docnum"},
                  "ERP Sale": {"receipt_no", "note", "customer.customer_name"},
                  "ERP Collection": {"customer", "customer_name", "invoice_summary", "docnum"},
                  "ERP Stock Entry": {"doc_no", "ledger_docnum"}, "ERP POS Day Summary": {"ledger_docnum"},
                  "ERP Stock Count": {"title", "ledger_docnum"}, "ERP Serial No": {"serial_no", "secondary_no", "color"}}
        self.assertEqual(set(before), set(rules.DOCUMENTS))
        for doctype, columns in before.items():
            self.assertLessEqual({"name", *columns}, {row[0] for row in rules.document_filters(doctype, "x")}, doctype)

    def test_the_serial_fields_are_the_doctype_search_fields(self):
        meta = json.loads((APP / "pearnly_erp_portal/doctype/erp_serial_no/erp_serial_no.json").read_text())
        self.assertEqual(rules.DOCUMENTS["ERP Serial No"], tuple(meta["search_fields"].split(",")))

    def test_a_tax_id_typed_with_dashes_is_also_compared_by_its_digits(self):
        found = rules.document_filters("Purchase Document", "0-1055-61000-01")
        self.assertIn(["supplier_tax_id", "like", "%0105561000" + "01%"], found)
        self.assertEqual([row for row in rules.document_filters("Purchase Document", "12-3") if row[2] == "%123%"], [])
        self.assertEqual(rules.tax_digits("IV-10556"), "")

    def test_a_loaded_tax_id_is_compared_by_digits_on_both_sides(self):
        for value in ("0105561000" + "012", "0-1055-61000-" + "01-2", "0 1055 61000 " + "01 2"):
            for text in ("55610", "0-1055-61", "1055 6100"):
                self.assertTrue(rules.tax_matches(value, text), (value, text))
        for value, text in ((None, "55610"), ("0105561000" + "012", "99999"), ("0105561000" + "012", "0105"), ("0105561000" + "012", "IV-55610")):
            self.assertFalse(rules.tax_matches(value, text), (value, text))

    def test_words_wildcards_and_nothing_typed(self):
        self.assertEqual(rules.document_filters("ERP Sale", " 50%  a_b ")[0][2], "%50\\%%a\\_b%")
        for nothing in ("", "   ", None):
            self.assertIsNone(rules.document_filters("ERP Sale", nothing))


if __name__ == "__main__":
    unittest.main()
