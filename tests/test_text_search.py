"""打几个词怎么算搜到（12-22 用户「都按建议」）：ERP、Cowork 全部搜索框同一条规则——先按先后找，找不到再不论先后。"""
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps" / name) for name in ("pearnly_core", "pearnly_erp_portal", "pearnly_cowork")]

from pearnly_core.desk import text_search  # noqa: E402
from pearnly_cowork.access import search_rules as cowork  # noqa: E402
from pearnly_erp_portal.masters import search_rules as erp  # noqa: E402

ROWS = [{"code": "C-50", "name": "Bag of cement"}, {"code": "C-1", "name": "50 kg cement"}, {"code": "C-2", "name": "cement 50 kg"},
        {"code": "C-3", "name": "Sand"}]


class Pick(unittest.TestCase):
    def codes(self, text):
        return [row["code"] for row in text_search.pick(ROWS, text, lambda row: (row["code"], row["name"]))]

    def test_words_in_the_typed_order_come_first_then_any_order_and_across_fields(self):
        self.assertEqual(self.codes("cement 50"), ["C-2", "C-50", "C-1"])
        self.assertEqual(self.codes("50 cement"), ["C-1", "C-50", "C-2"])

    def test_every_word_is_needed_and_marks_are_plain_text(self):
        self.assertEqual(self.codes("cement 99"), [])
        self.assertEqual(self.codes("%"), [])
        self.assertEqual(self.codes("  "), [row["code"] for row in ROWS])

    def test_a_legal_prefix_typed_together_is_split(self):
        self.assertTrue(text_search.matches(["บริษัท ลีฟ จำกัด"], "บริษัทลีฟ"))


class SameRule(unittest.TestCase):
    def test_both_products_take_the_shared_rule(self):
        self.assertIs(erp.pattern, text_search.pattern)
        self.assertIs(erp.words, text_search.words)
        self.assertIs(cowork.pattern, text_search.pattern)

    def test_the_loose_step_needs_every_word_in_some_column(self):
        self.assertIsNone(erp.loose_document_filters("Purchase Document", "one"))
        found = erp.loose_document_filters("ERP Stock Entry", "a_1 b")
        self.assertEqual(found[1], "and")
        self.assertEqual(found[0], [["name", "like", "%a\\_1%"], "or", ["doc_no", "like", "%a\\_1%"], "or", ["ledger_docnum", "like", "%a\\_1%"]])
        self.assertIsNone(cowork.loose_document_filters("one"))
        self.assertEqual(cowork.loose_document_filters("a b")[1], "and")

    def test_sql_conditions_of_the_cowork_stocktake(self):
        ordered, loose, values = cowork.sql_conditions(("name", "title"), "a b", prefix="t.")
        self.assertEqual(ordered, "t.`name` LIKE %(like)s OR t.`title` LIKE %(like)s")
        self.assertIn(" AND ", loose)
        self.assertEqual(values, {"like": "%a%b%", "like_0": "%a%", "like_1": "%b%"})
        self.assertEqual(cowork.sql_conditions(("name",), "a")[1], "")


class Lists(unittest.TestCase):
    """列表保留人选的排序：范围里有按先后的就只列它们，一条都没有才放宽。"""

    def run_search(self, hits, filters, text="a b"):
        asked = []
        frappe = types.SimpleNamespace(get_all=lambda doctype, **kwargs: asked.append(kwargs) or hits)
        with mock.patch.dict(sys.modules, {"frappe": frappe}):
            sys.modules.pop("pearnly_erp_portal.masters.document_search", None)
            document_search = importlib.import_module("pearnly_erp_portal.masters.document_search")
            out = document_search.documents("ERP Stock Entry", filters, text)
        sys.modules.pop("pearnly_erp_portal.masters.document_search", None)
        return out, asked

    def test_typed_order_found_keeps_the_strict_condition(self):
        (filters, or_filters), asked = self.run_search(["X"], {"company": "CO"})
        self.assertEqual(filters, {"company": "CO"})
        self.assertEqual(or_filters, erp.document_filters("ERP Stock Entry", "a b"))
        self.assertEqual(asked[0]["filters"], {"company": "CO"})   # 只在这个范围里看有没有

    def test_nothing_in_order_widens_inside_the_same_scope(self):
        loose = erp.loose_document_filters("ERP Stock Entry", "a b")
        for given, expected in (({"company": "CO", "day": [">=", "d"]}, [["company", "=", "CO"], "and", ["day", ">=", "d"], "and", loose]),
                                ([["company", "=", "CO"]], [["company", "=", "CO"], "and", loose]),
                                ([["company", "=", "CO"], "and", ["x", "=", 1]], [[["company", "=", "CO"], "and", ["x", "=", 1]], "and", loose]),
                                ([], [loose])):
            (filters, or_filters), _asked = self.run_search([], given)
            self.assertEqual((filters, or_filters), (expected, None))

    def test_one_word_asks_nothing_more(self):
        (filters, or_filters), asked = self.run_search([], {"company": "CO"}, "a")
        self.assertEqual((filters, asked), ({"company": "CO"}, []))
        self.assertTrue(or_filters)


if __name__ == "__main__":
    unittest.main()
