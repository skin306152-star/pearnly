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
        self.assertEqual(self.codes("cement 50"), ["C-2", "C-1", "C-50"])   # 同一栏里的先于编码 + 名称跨两栏凑齐的
        self.assertEqual(self.codes("50 cement"), ["C-1", "C-2", "C-50"])

    def test_every_word_is_needed_and_marks_are_plain_text(self):
        self.assertEqual(self.codes("cement 99"), [])
        self.assertEqual(self.codes("%"), [])
        self.assertEqual(self.codes("  "), [row["code"] for row in ROWS])

    def test_a_legal_prefix_typed_together_is_split(self):
        self.assertTrue(text_search.matches(["บริษัท ลีฟ จำกัด"], "บริษัทลีฟ"))


PARTIES = [("CP-001", "บริษัท ซี.พี.ฟู้ดสโตร์ จำกัด", "0105500000011"), ("CP-003", "บริษัท ซีพี ออลล์ จำกัด (มหาชน)", "0107500000021"),
           ("CP-005", "ห้างหุ้นส่วนจำกัด ซีรีย์ พีเค การค้า", ""), ("CP-006", "บริษัท พีซี อินเตอร์ฟู้ด จำกัด", ""),
           ("SM-001", "บริษัท สมชายการค้า จำกัด", "0105500000061"), ("SM-002", "ห้างหุ้นส่วนจำกัด สมชาย การค้า", ""),
           ("RC-001", "ร้านข้าวสารเจ๊แดง", ""), ("RC-002", "ร้านขาวสะอาดซักรีด", ""), ("HO-001", "บริษัท โฮมโปรดักส์ เซ็นเตอร์ จำกัด (มหาชน)", ""),
           ("TY-001", "TOYO SEIKO (THAILAND) CO., LTD.", ""), ("JP-1", "ﾀｲﾖｰ産業株式会社", ""), ("CN-1", "永盛（泰国）有限公司", ""), ("กข-0012", "ร้านทองแท้", "")]
GOODS = [("G1", "ท่อ PVC 1/2 นิ้ว"), ("G2", "ท่อ PVC 12 นิ้ว"), ("G3", "น้ำดื่มสิงห์ 1.5 ลิตร"), ("G4", "ปูนซีเมนต์ตราเสือ 50 กก.")]


class Relevance(unittest.TestCase):
    """12-26：按相关度打分。每条规则有对得上的，也有不该出的。"""

    def codes(self, text, rows=PARTIES):
        return [hit.row[0] for hit in text_search.found(rows, text, lambda row: row)]

    def check(self, cases, rows=PARTIES):
        for text, wanted in cases:
            with self.subTest(text=text):
                self.assertEqual(self.codes(text, rows), wanted)

    def test_tones_marks_spaces_and_width_do_not_matter(self):
        self.check([("ซีพี", ["CP-001", "CP-003"]), ("ซี.พี. ฟูดส์", ["CP-001"]), ("ซีพีออล", ["CP-003"]), ("สมชายการค้า", ["SM-001", "SM-002"]),
                    ("ＴＯＹＯ", ["TY-001"]), ("Toyo-Seiko", ["TY-001"]), ("タイヨー", ["JP-1"]), ("永盛(泰国)", ["CN-1"]), ("ดู", []), ("ดี", [])])

    def test_short_words_must_stand_together_or_alone(self):
        self.check([("ซี พี", ["CP-001", "CP-003"])])   # 不带出「ซีรีย์ พีเค」「พีซี อินเตอร์ฟู้ด」

    def test_the_same_tone_marks_come_first(self):
        self.check([("ขาว", ["RC-002", "RC-001"]), ("ข้าว", ["RC-001", "RC-002"])])

    def test_typos_by_length_and_only_when_nothing_else_is_found(self):
        self.check([("โฮมโปรดัคส์", ["HO-001"]), ("toyx", []), ("toyo seikx", ["TY-001"]), ("สมชายการคา", ["SM-001", "SM-002"]), ("ไม่มีบริษัทนี้", [])])

    def test_the_company_type_typed_leaves_out_the_other_type(self):
        self.check([("หจก.สมชาย", ["SM-002"]), ("บจก สมชายการค้า", ["SM-001"]), ("สมชาย", ["SM-001", "SM-002"]),
                    ("บริษัท ทองแท้", ["กข-0012"])])   # 一家公司类型对的都没有：照样列出，由人点

    def test_a_name_that_only_begins_like_a_company_type_is_whole(self):
        rows = [("1", "รานีการค้า"), ("2", "บริษัท รานีเทรดดิ้ง จำกัด"), ("3", "ร้านอาหารไทย")]
        self.check([("รานี", ["1", "2"]), ("อาหาร", ["3"]), ("ร้านอาหาร", ["3"])], rows)

    def test_codes_and_tax_ids_ignore_separators(self):
        self.check([("กข0012", ["กข-0012"]), ("cp001", ["CP-001"]), ("0-1055-00000-06-1", ["SM-001"]), ("๐๑๐๕๕๐๐๐๐๐๐๖๑", ["SM-001"]), ("cp002", [])])

    def test_marks_between_digits_count(self):
        self.check([("ท่อ 1/2", ["G1"]), ("ท่อ 12", ["G2"]), ("1.5 ลิตร", ["G3"]), ("15 ลิตร", []), ("นำดื่ม สิงห์", ["G3"]), ("ปูน ตราเสือ", ["G4"])], GOODS)

    def test_only_a_plain_single_match_is_taken_for_the_user(self):
        def only(text):
            row = text_search.only(text_search.found(PARTIES, text, lambda row: row))
            return row and row[0]
        for text, taken in (("โฮมโปรดักส์", "HO-001"), ("โฮมโปรดัคส์", None), ("โฮมโปรดักส", "HO-001"), ("สมชาย", None), ("ข้าวสาร", "RC-001"),
                            ("ขาวสาร", None), ("cp-001", "CP-001"), ("cp001", None), ("บริษัท ทองแท้", None)):
            with self.subTest(text=text):
                self.assertEqual(only(text), taken)

    def test_candidates_are_never_fewer_than_the_matches(self):
        """库里按 ``stems`` / ``pieces`` 取候选：搜得到的一定在里面。"""
        for rows in (PARTIES, GOODS):
            for text in ("ซี.พี. ฟูดส์", "โฮมโปรดัคส์", "toyo seikx", "ท่อ 1/2", "หจก.สมชาย", "กข0012", "永盛 泰国"):
                query = text_search.Query(text)
                for hit in text_search.found(rows, text, lambda row: row):
                    hay = text_search.squeeze(" ".join(hit.row))
                    wanted = query.pieces if hit.score[0] else query.stems
                    self.assertTrue((any if hit.score[0] else all)(text_search.squeeze(part) in hay for part in wanted) or query.code in hay, text)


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
