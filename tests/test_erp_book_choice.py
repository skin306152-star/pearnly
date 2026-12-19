"""ERP 选完公司就问同期几本账套（`express.book_choice`，用户 12-18）：判据与识别后挑账套同一条（`target.pick` /
`mrerp.catalog.pick` → `account_match.for_day`），选了记进「公司 × 会计年度」那份记忆，识别后按票面日期挑到这个年度时直接用。

Run with Frappe installed (candidate image). No Site, database or network: 账套名单、记忆、公司行都是替身。
"""
import unittest
from unittest.mock import patch

import frappe  # noqa: F401  （候选镜像里才有）

from pearnly_erp_portal.express import book_choice, choices, contracts, target

TAX = "0105555000001"
COMPANY = {"name": "CO-1", "company_name": "Alpha", "tax_id": TAX, "branch": "00000"}


def book(key, folder, start, end, next_end=None, writable=True):
    return {"key": key, "label": folder, "path": "S:\\2569\\EXP69\\" + folder, "root": "S:\\2569\\EXP69",
            "period_start": start, "period_end": end, "next_end": next_end, "writable": writable,
            "writers": ["PC-1"] if writable else [], "tax_id": TAX, "branch": "00000", "company": "Alpha"}


SAME_A = book("K1", "69TESTA", "2026-01-01", "2026-12-31", "2027-12-31")
SAME_B = book("K2", "69TESTB", "2026-01-01", "2026-12-31", "2027-12-31")
LAST_YEAR = book("K0", "68TEST", "2025-01-01", "2025-12-31", "2026-12-31")
NO_PERIOD = book("KX", "69COPY", None, None)


class BookChoice(unittest.TestCase):
    def setUp(self):
        self.books = []
        self.memory = {}
        self.mrerp = False
        self.enterContext(patch("pearnly_core.cc_desktop.books.for_company", side_effect=lambda tax, branch=None: list(self.books)))
        self.enterContext(patch.object(choices, "chosen", side_effect=lambda company, kind, subject:
                                       self.memory.get((company, kind, subject), "")))
        self.enterContext(patch.object(choices, "remember", side_effect=lambda company, kind, subject, value, label="":
                                       self.memory.__setitem__((company, kind, subject), value)))
        self.enterContext(patch.object(book_choice.push, "linked", return_value=True))
        self.enterContext(patch.object(book_choice, "_mrerp", side_effect=lambda company: self.mrerp))
        self.enterContext(patch.object(book_choice, "_row", return_value=frappe._dict(COMPANY)))
        self.enterContext(patch.object(frappe, "throw", side_effect=frappe.ValidationError))
        self.enterContext(patch.object(book_choice, "_", side_effect=lambda text, *a, **k: text))

    def test_two_books_of_the_same_period_are_asked_with_short_names(self):
        self.books = [SAME_A, SAME_B]
        asked = book_choice.question("CO-1", "2026-12-18")
        self.assertEqual(asked["subject"], "year:2026-01-01")
        self.assertEqual([(row["code"], row["short"]) for row in asked["options"]], [("K1", "69TESTA"), ("K2", "69TESTB")])

    def test_after_choosing_the_document_of_that_year_uses_it_and_is_not_asked_again(self):
        self.books = [SAME_A, SAME_B]
        book_choice.choose("CO-1", "K2", "2026-12-18")
        self.assertEqual(self.memory, {("CO-1", choices.ACCOUNT_SET, "year:2026-01-01"): "K2"})
        self.assertIsNone(book_choice.question("CO-1", "2026-12-18"))
        found = target.pick(frappe._dict(COMPANY), "2026-03-05")          # 识别后按票面日期挑：同一会计年度
        self.assertEqual((found["reason"], found["book"]["key"]), ("", "K2"))

    def test_one_book_per_year_is_not_asked(self):
        self.books = [LAST_YEAR, SAME_A]                                  # 68 一本、69 一本
        self.assertIsNone(book_choice.question("CO-1", "2026-12-18"))

    def test_a_document_of_another_year_is_picked_by_its_own_date(self):
        """主会话 12-18 (a)：选的是 69 年度那本，票是 68 年度的 → 按那一年的日期照旧挑（68 只有一本就直接写）。"""
        self.books = [book("K0", "68TEST", "2025-01-01", "2025-12-31"), SAME_A, SAME_B]
        book_choice.choose("CO-1", "K1", "2026-12-18")
        found = target.pick(frappe._dict(COMPANY), "2025-06-30")
        self.assertEqual((found["reason"], found["book"]["key"]), ("", "K0"))

    def test_a_book_without_a_reported_period_is_left_to_after_recognition(self):
        self.books = [SAME_A, NO_PERIOD]
        self.assertIsNone(book_choice.question("CO-1", "2026-12-18"))

    def test_only_the_books_asked_can_be_chosen(self):
        self.books = [SAME_A, SAME_B]
        with self.assertRaises(frappe.ValidationError):
            book_choice.choose("CO-1", "K0", "2026-12-18")
        self.assertEqual(self.memory, {})

    def test_a_company_without_a_ledger_is_not_asked(self):
        self.books = [SAME_A, SAME_B]
        with patch.object(book_choice.push, "linked", return_value=False):
            self.assertIsNone(book_choice.question("CO-1", "2026-12-18"))

    def test_mrerp_books_use_the_same_memory(self):
        """账本是 MR.ERP：同一份「同期两本选一次」记忆（`mrerp.catalog.pick`）。MR.ERP 一家公司一个年度一般只有一本，同期两本只在
        同一家在两条连接 / 两个公司代码各开了一份时出现。"""
        self.mrerp = True
        several = {"book": None, "reason": contracts.SEVERAL_BOOKS, "subject": "year:2026-01-01",
                   "options": [{"code": "M1", "name": "Alpha 2026 (1)"}, {"code": "M2", "name": "Alpha 2026 (2)"}]}
        with patch("pearnly_erp_portal.mrerp.catalog.pick", return_value=several) as pick:
            asked = book_choice.question("CO-1", "2026-12-18")
            book_choice.choose("CO-1", "M2", "2026-12-18")
        pick.assert_called_with("CO-1", "2026-12-18")
        self.assertEqual([row["code"] for row in asked["options"]], ["M1", "M2"])
        self.assertEqual(self.memory, {("CO-1", choices.ACCOUNT_SET, "year:2026-01-01"): "M2"})

    def test_a_remembered_company_can_switch_to_another_book_of_the_same_period(self):
        """12-19：记住了 TEST（K1）、LINE 选公司时点名同期的 TEST2（K2）→ 换成 K2 并记住（同在账套题上点它）；同期之外的照旧拒。"""
        self.books = [SAME_A, SAME_B, LAST_YEAR]
        book_choice.choose("CO-1", "K1", "2026-12-18")
        same = book_choice.same_period("CO-1", "2026-12-18")
        self.assertEqual((same["chosen"], [row["code"] for row in same["options"]]), ("K1", ["K1", "K2"]))
        self.assertEqual(book_choice.short_of("CO-1", "2026-12-18"), "69TESTA")
        book_choice.choose("CO-1", "K2", "2026-12-18")
        self.assertEqual(self.memory, {("CO-1", choices.ACCOUNT_SET, "year:2026-01-01"): "K2"})
        self.assertEqual(book_choice.short_of("CO-1", "2026-12-18"), "69TESTB")
        self.assertEqual(book_choice.short_of("CO-1", "2026-12-18", "K1"), "69TESTA")
        with self.assertRaises(frappe.ValidationError):
            book_choice.choose("CO-1", "K0", "2026-12-18")                 # 跨年那本不是同期
        self.assertEqual(self.memory, {("CO-1", choices.ACCOUNT_SET, "year:2026-01-01"): "K2"})

    def test_one_book_in_the_period_has_no_same_period_list_and_no_short_name(self):
        self.books = [LAST_YEAR, SAME_A]
        self.assertIsNone(book_choice.same_period("CO-1", "2026-12-18"))
        self.assertEqual(book_choice.short_of("CO-1", "2026-12-18"), "")
        with patch.object(book_choice.push, "linked", return_value=False):
            self.books = [SAME_A, SAME_B]
            self.assertIsNone(book_choice.same_period("CO-1", "2026-12-18"))

    def test_mrerp_same_period_books_come_from_the_catalog(self):
        self.mrerp = True
        rows = [{"key": "M1", "label": "Alpha 2026 (1)", "period_start": "2026-01-01"},
                {"key": "M2", "label": "Alpha 2026 (2)", "period_start": "2026-01-01"}]
        with patch("pearnly_erp_portal.mrerp.catalog.day_books", return_value=rows):
            same = book_choice.same_period("CO-1", "2026-12-18")
        self.assertEqual([(row["code"], row["name"]) for row in same["options"]], [("M1", "Alpha 2026 (1)"), ("M2", "Alpha 2026 (2)")])


if __name__ == "__main__":
    unittest.main()
