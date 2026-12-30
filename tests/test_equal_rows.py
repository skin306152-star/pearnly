"""12-26 D-118：库里「等于」不论泰文声调，拿名称 / 编码取到的行自动用上之前要按原字核一遍（`desk.equal_rows`）。

Run with Frappe installed. No Site: the fake database compares like utf8mb4_unicode_ci (tone marks and case do not count).
"""
import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from pearnly_core.desk import equal_rows, text_search
from pearnly_erp_portal.masters import selection
from pearnly_erp_portal.products import codes, line_memory, service

MARKS = dict.fromkeys(map(ord, "็่้๊๋์"))
TIGER, SHIRT = "ปูนตราเสือ", "ปูนตราเสื้อ"


def loose(value):
    return str(value or "").translate(MARKS).casefold().rstrip()


class Same(unittest.TestCase):
    def test_tone_marks_make_another_name_but_case_width_and_spaces_do_not(self):
        for first, second in ((TIGER, SHIRT), ("ผ้าขาว", "ผ้าข้าว"), ("ท่อ 1/2", "ท่อ 12"), ("1.5", "15")):
            self.assertFalse(text_search.same(first, second), (first, second))
        for first, second in (("ABC  Co", "abc co"), ("ＡＢ", "ab"), ("a\u00a0b", "a b"), ("น้ำ", "น\u0e4d\u0e49า"), ("น้ำ", "น\u0e49\u0e4dา"), ("ปูน\u200bตราเสือ", TIGER),
                              ("0108850001000019\x1d21A", "010885000100001921A"), ("ก\nข", "ก ข")):
            self.assertTrue(text_search.same(first, second), (first, second))


class Database(unittest.TestCase):
    """``get_all`` 按库的「等于」取数。"""

    def setUp(self):
        self.table = {}
        self.enterContext(mock.patch.object(frappe, "get_all", self.get_all))

    def get_all(self, doctype, filters=None, fields=None, or_filters=None, pluck=None, **_kwargs):
        def hit(row, key, value):
            if isinstance(value, (list, tuple)):
                return {"is": lambda: not row.get(key), "in": lambda: any(loose(row.get(key)) == loose(v) for v in value[1])}[value[0]]()
            return loose(row.get(key)) == loose(value)
        rows = [frappe._dict(row) for row in self.table.get(doctype, ()) if all(hit(row, *item) for item in (filters or {}).items())]
        return [row[pluck] for row in rows] if pluck else rows


class Names(Database):
    def product(self, name, title, **values):
        self.table.setdefault("ERP Product", []).append({"name": name, "product_name": title, "is_active": 1, "express_company": "CO", **values})

    def test_a_product_whose_name_differs_only_by_a_tone_mark_is_not_taken(self):
        self.product("P-TIGER", TIGER)
        self.assertEqual(selection.match_product(SHIRT, "CO"), (None, 0))
        self.assertEqual(selection.match_product(TIGER, "CO"), ("P-TIGER", 1))
        self.product("P-SHIRT", SHIRT)
        self.assertEqual(selection.match_product(SHIRT, "CO"), ("P-SHIRT", 1))  # 原来算两件像的，要人选

    def test_a_party_is_not_taken_by_a_name_that_differs_by_a_tone_mark(self):
        for kind, doctype, title in (("supplier", "ERP Supplier", "supplier_name"), ("customer", "ERP Customer", "customer_name")):
            self.table[doctype] = [{"name": "ONE", title: "ร้านขาว", "is_active": 1, "express_company": "CO"}]
            self.assertIsNone(selection.match_party(kind, "ร้านข้าว", company="CO"))
            self.assertEqual(selection.match_party(kind, "ร้านขาว", company="CO"), "ONE")
            # 本公司那条只是像，本地档才是同一个字：不能被它挡住
            self.table[doctype].append({"name": "TWO", title: "ร้านข้าว", "is_active": 1, "express_company": ""})
            self.assertEqual(selection.match_party(kind, "ร้านข้าว", company="CO"), "TWO")

    def test_the_tax_id_still_outranks_the_spelling(self):
        self.table["ERP Supplier"] = [{"name": "ONE", "supplier_name": "ร้านขาว", "tax_id": "0105500000011", "is_active": 1, "express_company": "CO"}]
        self.assertEqual(selection.match_party("supplier", "ร้านข้าว", tax_id="0105500000011", company="CO"), "ONE")

    def test_a_remembered_line_of_another_item_is_not_used(self):
        self.table[line_memory.MEMORY] = [{"name": "M", "company": "CO", "direction": "purchase", "item_key": TIGER, "product": "P-TIGER",
                                           "item_type": "goods"}]
        with mock.patch.object(line_memory, "_product", return_value=SimpleNamespace(name="P-TIGER")):
            self.assertIsNone(line_memory.agreed("CO", "purchase", SHIRT))
            self.assertEqual(line_memory.agreed("CO", "purchase", TIGER), {"product": "P-TIGER", "item_type": "goods"})

    def test_codes_with_thai_letters_are_told_apart(self):
        self.product("P-1", "ก", code="ข้าว1", barcode="", internal_code="", express_code="", qr_payload="")
        self.assertEqual(codes.candidates("ขาว1", "CO"), [])
        self.assertEqual([row["name"] for row in codes.candidates("ข้าว1", "CO")], ["P-1"])
        self.assertEqual(equal_rows.first("ERP Product", "code", "ขาว1", {"express_company": "CO"}), None)

    def test_the_unit_barcode_and_the_qr_text_are_compared_as_written_too(self):
        self.product("P-1", "ก", code="", barcode="", internal_code="", express_code="", qr_payload="กล่องข้าว1")
        self.product("P-2", "ข", code="", barcode="", internal_code="", express_code="", qr_payload="")
        self.table[codes.UNIT] = [{"parent": "P-2", "parenttype": codes.PRODUCT, "barcode": "ลังข้าว1"}]
        for value, name, kind in (("กล่องข้าว1", "P-1", "qr_payload"), ("ลังข้าว1", "P-2", codes.UNIT_BARCODE)):
            self.assertEqual(codes.candidates(value.replace("้", ""), "CO"), [], value)
            row, = codes.candidates(value, "CO")
            self.assertEqual((row["name"], row["matched_by"]), (name, kind))

    def test_many_names_at_once_give_each_its_own_rows_whatever_else_is_on_the_document(self):
        """一张单几百行一次取回：每个名称取到的与单独取的一样，不受同一张单上别的写法影响；最近改过的在前。"""
        names = (TIGER, SHIRT, "สี ขาว", "สี  ขาว", "Bolt")
        for index, title in enumerate((*names, TIGER, "BOLT")):
            self.product(f"P-{index}", title, modified=f"2026-12-0{index + 1}")
        found = equal_rows.many("ERP Product", "product_name", [*names, "", None, "ไม่มี"], {"express_company": "CO"})
        self.assertEqual({name: [row["name"] for row in rows] for name, rows in found.items()},
                         {TIGER: ["P-5", "P-0"], SHIRT: ["P-1"], "สี ขาว": ["P-2"], "สี  ขาว": ["P-3"], "Bolt": ["P-6", "P-4"], "ไม่มี": []})
        self.assertEqual([row["name"] for row in equal_rows.many("ERP Product", "product_name", [TIGER], limit=1)[TIGER]], ["P-5"])

    def test_a_name_with_many_records_does_not_push_out_another_and_a_scanner_mark_is_no_space(self):
        for index in range(120):
            self.product(f"P-{index}", TIGER, modified=f"2026-12-01 00:{index // 60:02d}:{index % 60:02d}")
        self.product("P-AB", "A\x1dB", modified="2026-11-01")
        asked, real = [], frappe.get_all
        with mock.patch.object(frappe, "get_all", lambda *a, **k: asked.append(k.get("limit_page_length")) or real(*a, **k)):
            found = equal_rows.many("ERP Product", "product_name", [TIGER, "A\x1dB", "AB"], {"express_company": "CO"})
        self.assertEqual((asked, len(found[TIGER]), found[TIGER][0]["name"], [row["name"] for row in found["AB"]]), ([0], equal_rows.LIMIT, "P-119", ["P-AB"]))

    def test_a_conversion_filled_in_for_a_name_that_differs_by_a_tone_mark_is_not_used(self):
        """换算按品名记的那一类：「เสื้อ」一包 = 12，不能拿去算「เสือ」。"""
        from pearnly_erp_portal.express import choices
        from pearnly_erp_portal.products import ticket_units

        shirt, tiger = (ticket_units.new_subject(name, "แพ็ค", "ชิ้น") for name in (SHIRT, TIGER))
        self.table[choices.CHOICE] = [{"name": "C", "company": "CO", "kind": ticket_units.KIND, "subject": shirt, "value": "factor:12", "modified": "2026-12-01"}]
        self.assertEqual((choices.given_anywhere("CO", ticket_units.KIND, tiger), choices.given_anywhere("CO", ticket_units.KIND, shirt)), ([], ["factor:12"]))

    def test_an_empty_name_reads_nothing(self):
        with mock.patch.object(frappe, "get_all", side_effect=AssertionError):
            self.assertEqual(equal_rows.rows("ERP Product", "product_name", "  "), [])

    def test_the_sql_condition_keeps_the_index_and_adds_the_strict_comparison(self):
        self.assertEqual(equal_rows.sql("`code`"), "(`code` = %s AND `code` COLLATE utf8mb4_uca1400_as_ci = %s)")
        sent = []
        with mock.patch.object(frappe, "db", SimpleNamespace(sql=lambda query, values: sent.append((query, values)) or [["P-1"]])):
            self.assertEqual(service.find("code", "ข้าว1", "CO"), "P-1")
        self.assertEqual(sent[0][1], ("ข้าว1", "ข้าว1", "CO"))
        self.assertEqual(sent[0][0].count("%s"), 3)


class CoworkBuyer(Database):
    def test_the_learned_buyer_of_another_name_is_not_used(self):
        from pearnly_cowork.masters import clients

        self.table[clients.MEMORY] = [{"name": "M", "workspace": "W", "buyer_name": "ร้านขาว", "buyer_tax": "", "client": "C"}]
        with mock.patch.object(frappe, "db", SimpleNamespace(exists=lambda *a: True, get_value=lambda *a: "ร้านขาว")):
            self.assertIsNone(clients.memory_row("W", "ร้านข้าว", ""))
            self.assertEqual(clients.memory_row("W", "ร้านขาว", "")["client_id"], "C")


if __name__ == "__main__":
    unittest.main()
