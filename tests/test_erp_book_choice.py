"""ERP 选完公司就问同期几本账套（`express.book_choice`，用户 12-18）：判据与识别后挑账套同一条（`target.pick` /
`mrerp.catalog.pick` → `account_match.for_day`），选了记进「公司 × 会计年度」那份记忆，识别后按票面日期挑到这个年度时直接用。

Run with Frappe installed (candidate image). No Site, database or network: 账套名单、记忆、公司行都是替身。
"""
import json
import re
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
        self.enterContext(patch.object(choices, "years_chosen", side_effect=lambda company: [
            (subject[5:], value) for (_company, kind, subject), value in self.memory.items() if kind == choices.ACCOUNT_SET]))
        self.enterContext(patch.object(choices, "years_written", side_effect=lambda company: [
            (subject[5:], value) for (_company, kind, subject), value in self.memory.items() if kind == choices.WRITTEN_BOOK]))
        self.ledger = {"express_enabled": 1}
        self.enterContext(patch.object(choices, "company_ledger", side_effect=lambda company: self.ledger))
        self.enterContext(patch.object(target, "EXPRESS_KEY", re.compile("K.")))
        self.enterContext(patch("pearnly_core.cc_desktop.books.find", side_effect=lambda key: next((b for b in self.books if b["key"] == key), None)))
        self.enterContext(patch.object(choices, "remember", side_effect=lambda company, kind, subject, value, label="":
                                       self.memory.__setitem__((company, kind, subject), value)))
        self.enterContext(patch.object(book_choice.push, "linked", return_value=True))
        self.linked = self.enterContext(patch.object(book_choice.push, "link_now"))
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
        self.linked.assert_called_once_with("CO-1")   # 选定就算接上，之后收的票就写（D-268）
        self.assertEqual(self.memory, {("CO-1", choices.ACCOUNT_SET, "year:2026-01-01"): "K2"})
        self.assertIsNone(book_choice.question("CO-1", "2026-12-18"))
        found = target.pick(frappe._dict(COMPANY), "2026-03-05")          # 识别后按票面日期挑：同一会计年度
        self.assertEqual((found["reason"], found["book"]["key"]), ("", "K2"))

    def test_the_book_left_does_not_stand_in_for_the_one_chosen(self):
        """D-213：选过 K2，它不在名单里了、同期只剩 K1：原来不问就写进 K1。停下问；K2 回来照旧用它；答了 K1 就记住。"""
        company = frappe._dict(COMPANY)
        self.memory[("CO-1", choices.ACCOUNT_SET, "year:2026-01-01")] = "K2"
        self.books = [LAST_YEAR, SAME_A]
        found = target.pick(company, "2026-03-05")
        self.assertEqual((found["book"], found["reason"], [o["code"] for o in found["options"]]), (None, contracts.SEVERAL_BOOKS, ["K1"]))
        self.assertIsNone(target.current(company, "2026-03-05"))   # 主档也不读剩下那本
        self.assertEqual(target.masters_choice(company, "2026-03-05")["subject"], "year:2026-01-01")
        self.assertIsNone(book_choice.question("CO-1", "2026-03-05"))   # LINE 收票前不问：票照收，存成单等它回来
        self.assertEqual(target.pick(company, "2025-03-05")["book"]["key"], "K0")   # 别的年度没选过，照旧
        self.books = [SAME_A, SAME_B]
        self.assertEqual(target.pick(company, "2026-03-05")["book"]["key"], "K2")
        self.books = [SAME_A]
        book_choice.choose("CO-1", "K1", "2026-03-05")
        self.assertEqual((target.pick(company, "2026-03-05")["book"]["key"], target.current(company, "2026-03-05")["key"]), ("K1", "K1"))

    def test_the_chosen_book_is_missed_even_when_the_one_left_starts_on_another_day(self):
        """独立审查：记法取剩下那本的期初，期初不同、或剩下的是去年那本，就查不到选过的，照样顶替。"""
        company = frappe._dict(COMPANY)
        self.memory[("CO-1", choices.ACCOUNT_SET, "year:2026-01-01")] = "K2"
        half = book("K5", "69HALF", "2025-07-01", "2026-06-30", "2027-06-30")
        for left, day, asked in ((half, "2026-03-05", True), (half, "2025-08-05", False),   # 选过的那本不管 2025 年 8 月
                                 (LAST_YEAR, "2026-03-05", True), (LAST_YEAR, "2025-03-05", False)):
            self.books = [left]
            self.assertEqual(target.pick(company, day)["reason"], contracts.SEVERAL_BOOKS if asked else "", (left["key"], day))
        book_choice.choose("CO-1", "K0", "2026-03-05")   # 答了剩下那本：不再问
        self.assertEqual(target.pick(company, "2026-03-05")["book"]["key"], "K0")
        self.memory = {("CO-1", choices.ACCOUNT_SET, "year:2026-01-01"): "K1"}   # 选过的还在名单里（只是不含这一天）：不问
        self.books = [SAME_A, LAST_YEAR]
        self.assertEqual(target.pick(company, "2025-03-05")["book"]["key"], "K0")

    def test_a_new_conversation_does_not_default_to_the_book_left(self):
        from pearnly_erp_portal.masters import cc_projects
        row = frappe._dict(name="CO-1")
        with patch.object(cc_projects, "_covering", side_effect=lambda ref, period, mode="": (row, list(self.books), list(self.books), "2026-03-01")):
            self.memory[("CO-1", choices.ACCOUNT_SET, "year:2026-01-01")] = "K2"
            self.books = [SAME_A]
            self.assertEqual(cc_projects.ledgers("CO-1", "2026-03", "", "u")["default"], "")
            cc_projects.remember_ledger("CO-1", "2026-03", "K1")   # 人选了剩下那本：记住，下次默认就是它
            self.assertEqual(cc_projects.ledgers("CO-1", "2026-03", "", "u")["default"], "K1")
            self.memory.clear()
            self.assertEqual(cc_projects.ledgers("CO-1", "2026-03", "", "u")["default"], "K1")   # 没选过、只有一本：照旧

    def test_when_the_chosen_book_is_back_the_question_offers_it_too(self):
        """独立审查：只剩一本时停下的题存着那时的选项，选过的那本回来了页面仍只能选剩下的。记法也按此刻的名单：答哪本就写哪本。"""
        from pearnly_erp_portal.express import api
        half = book("K5", "69HALF", "2025-07-01", "2026-06-30", "2027-06-30")
        self.memory[("CO-1", choices.ACCOUNT_SET, "year:2026-01-01")] = "K2"
        self.books = [SAME_B, half]
        row = frappe._dict(company="CO-1", day="2026-03-05",
                           ledger_needed='[{"kind": "account_set", "subject": "year:2025-07-01", "options": [{"code": "K5", "name": "x"}]}]')
        [item] = api._needed(row)
        self.assertEqual((item["subject"], [option["code"] for option in item["options"]]), ("year:2026-01-01", ["K2", "K5"]))
        choices.remember("CO-1", item["kind"], item["subject"], "K5")
        self.assertEqual(target.pick(frappe._dict(COMPANY), "2026-03-05")["book"]["key"], "K5")
        self.books = []   # 一本都没有：照存的
        self.assertEqual([option["code"] for option in api._needed(row)[0]["options"]], ["K5"])

    def test_only_a_book_a_person_chose_is_written_by_itself(self):
        """D-213（主会话 12-28）：选过的那本回来了自己写进它；绝不自动写剩下那本；从没选过的不自动写。"""
        company, chosen = frappe._dict(COMPANY), ("CO-1", choices.ACCOUNT_SET, "year:2026-01-01")
        pick = lambda: target.pick(company, "2026-03-05")  # noqa: E731
        for memory, books, hold, back in (
                ({chosen: "K2"}, [SAME_A], contracts.BOOK_AWAY, None),                       # 只剩另一本：等
                ({chosen: "K2"}, [SAME_A, book("K3", "69C", "2026-01-01", "2026-12-31", None)], contracts.BOOK_AWAY, None),   # 剩两本也是等
                ({chosen: "K2"}, [], None, None),                                          # 一本都没有：照旧「没有账套」，接着等
                ({chosen: "K2"}, [SAME_A, SAME_B], None, True),                            # 回来了
                ({chosen: "K1"}, [SAME_A], None, True),                                    # 人改选了剩下那本
                ({}, [SAME_A], None, False),                                               # 选择被人删了：只剩一本也不自己写
                ({}, [SAME_A, SAME_B], "choice_needed:account_set", False)):               # 从没选过
            with self.subTest(memory=memory, books=[item["key"] for item in books]):
                self.memory, self.books = dict(memory), books
                found = pick()
                if hold:
                    self.assertEqual(target.hold_of(found), hold)
                self.assertIs(choices.returned(found), back)
        self.assertIn(contracts.BOOK_AWAY, contracts.POLL_REASONS)
        self.assertNotIn("choice_needed:account_set", contracts.POLL_REASONS)
        self.assertTrue(contracts.needs_person(contracts.HELD, contracts.BOOK_AWAY))      # 等的时候在「待处理」里看得见
        self.assertEqual(contracts.ledger_word(contracts.HELD, contracts.BOOK_AWAY), contracts.ENTERING)   # 自己会接着写：同「没有能写的电脑」

    def test_the_book_left_does_not_stand_in_for_the_one_always_written(self):
        """D-309：只连着 K2 时就开始写，从没被问过；后来多连了同名的 K1，K2 又不见了。原来不问就写进 K1。"""
        company, day = frappe._dict(COMPANY), "2026-03-05"
        self.books = [SAME_B]
        self.assertEqual(target.pick(company, day)["book"]["key"], "K2")              # 从没写过：只有一本，照旧直接用
        target.wrote("CO-1", "K2", day)
        self.assertEqual(self.memory, {("CO-1", choices.WRITTEN_BOOK, "year:2026-01-01"): "K2"})
        self.assertEqual((target.pick(company, day)["reason"], target.masters_choice(company, day)), ("", None))
        self.books = [SAME_A]
        held = target.pick(company, day)
        self.assertEqual((held["book"], target.hold_of(held), held["subject"]), (None, contracts.BOOK_AWAY, "year:2026-01-01"))
        self.assertIsNone(target.current(company, day))                                # 主档也不读剩下那本
        self.assertEqual(held["away"], "K2")                                           # 这时答的题记在等的那本名下，它回来不再问（D-322）
        self.assertIsNone(book_choice.question("CO-1", day))                           # LINE 收票前不问：存成单等它回来
        self.assertEqual(target.pick(company, "2025-03-05")["reason"], contracts.NO_BOOK)
        asked = json.dumps([{"kind": choices.ACCOUNT_SET, "options": held["options"]}])
        self.assertIsNone(choices.returned(held, asked))
        self.books = [SAME_B]                                                          # 它回来了、只有它：自己接着写
        self.assertTrue(choices.returned(target.pick(company, day), asked))
        self.books = [SAME_A, SAME_B]                                                  # 两本都在、没选过：等人选
        self.assertIs(choices.returned(target.pick(company, day), asked), False)
        self.books = [SAME_A]
        book_choice.choose("CO-1", "K1", day)                                          # 人选了剩下那本：记住，不再问
        self.assertEqual(target.pick(company, day)["book"]["key"], "K1")

    def test_a_book_of_the_ledger_used_before_is_not_the_usual_one(self):
        """换过账本的公司：以前那种账本的账套永远不在现在的名单里，记了会把单全拦下。"""
        for ledger, key, noted in (({"mrerp_enabled": 1, "mrerp_connection": "M"}, "K2", False), ({"mrerp_enabled": 1, "mrerp_connection": "M"}, "1069", True),
                                   ({"express_enabled": 1}, "1069", False), ({}, "K2", True), ({"mrerp_connection": "M"}, "K2", False)):
            with self.subTest(ledger=ledger, key=key):
                self.ledger, self.memory = ledger, {}
                target.wrote("CO-1", key, "2026-03-05")
                self.assertEqual(bool(self.memory), noted)

    def test_a_document_waiting_is_never_written_into_the_book_it_was_asked_about(self):
        """停着等 K2 的单，题里列着剩下的 K1；期间有人在对话里点名写进 K1：停着的仍不自己写进 K1（Express、MR.ERP 的巡检都带着题来问）。"""
        company, day = frappe._dict(COMPANY), "2026-03-05"
        self.books = [SAME_B]
        target.wrote("CO-1", "K2", day)
        self.books = [SAME_A]
        asked = json.dumps([{"kind": choices.ACCOUNT_SET, "options": target.pick(company, day)["options"]}])
        target.wrote("CO-1", "K1", day)
        self.assertFalse(choices.returned(target.pick(company, day), asked))

    def test_writing_into_the_book_left_makes_it_the_usual_one(self):
        company, day = frappe._dict(COMPANY), "2026-03-05"
        self.books = [SAME_A, SAME_B]
        target.wrote("CO-1", "K2", day)
        target.wrote("CO-1", "K1", day)                                                # 对话里点名写进 K1：最近写的是它
        self.assertEqual(self.memory, {("CO-1", choices.WRITTEN_BOOK, "year:2026-01-01"): "K1"})
        self.books = [SAME_A]
        self.assertEqual(target.pick(company, day)["book"]["key"], "K1")
        self.books = []                                                                # 写完那本就撤了：仍记在原来那一年名下
        target.wrote("CO-1", "K2", day)
        self.assertEqual(self.memory, {("CO-1", choices.WRITTEN_BOOK, "year:2026-01-01"): "K2"})

    def test_this_years_written_book_is_missed_when_only_last_years_is_left(self):
        company, day = frappe._dict(COMPANY), "2026-03-05"
        self.books = [SAME_B, LAST_YEAR]
        target.wrote("CO-1", "K2", day)
        target.wrote("CO-1", "K0", "2025-03-05")
        self.books = [LAST_YEAR]
        self.assertEqual(target.hold_of(target.pick(company, day)), contracts.BOOK_AWAY)
        self.assertEqual(target.pick(company, "2025-03-05")["book"]["key"], "K0")      # 去年的单照写去年那本
        self.memory.pop(("CO-1", choices.WRITTEN_BOOK, "year:2026-01-01"))             # 今年还没写过、去年写的就是它（次年段）：照写
        self.assertEqual(target.pick(company, day)["book"]["key"], "K0")

    def test_last_years_book_does_not_stand_in_for_this_years(self):
        """独立审查：2025 选过 C 盘副本（含次年段），2026 选的是服务器那本；夜里只剩 C 盘那本时，不问就把 2026 的单写进去。"""
        year = lambda n: ("CO-1", choices.ACCOUNT_SET, f"year:{n}-01-01")  # noqa: E731
        company, day = frappe._dict(COMPANY), "2026-03-05"
        self.memory = {year(2025): "K0", year(2026): "K2"}
        self.books = [LAST_YEAR]
        found = target.pick(company, day)
        self.assertEqual((target.hold_of(found), found["subject"], choices.returned(found)), (contracts.BOOK_AWAY, "year:2026-01-01", None))
        self.assertEqual(target.pick(company, "2025-03-05")["book"]["key"], "K0")        # 2025 的单照 2025 选的
        book_choice.choose("CO-1", "K0", day)                                             # 人改选：记在 2026 名下，不动 2025 的
        self.assertEqual(self.memory, {year(2025): "K0", year(2026): "K0"})
        self.assertEqual(target.pick(company, day)["book"]["key"], "K0")
        # 今年从没选过、去年选的那本也不在：问，答案记在今年名下
        self.memory, self.books = {year(2025): "K9"}, [LAST_YEAR]
        self.assertEqual((target.pick(company, day)["asks"], target.pick(company, day)["subject"]), ("away", "year:2026-01-01"))
        # 今年还没建账、去年选的还在：照去年选的
        self.memory, self.books = {year(2025): "K0"}, [LAST_YEAR, book("K6", "68COPY", "2025-01-01", "2025-12-31", "2026-12-31")]
        self.assertEqual(target.pick(company, day)["book"]["key"], "K0")

    def test_a_year_nobody_chose_for_is_asked_once_even_when_both_books_are_back(self):
        """主会话 12-28 定，有意如此：去年选过服务器那本，今年只有服务器一本、从没问过；夜里只剩 C 盘那本停下，早上都回来也不自动写进「今年唯一的那本」。
        答过一次，今年不再停。"""
        last_real = book("K9", "68REAL", "2025-01-01", "2025-12-31", "2026-12-31")
        company, day = frappe._dict(COMPANY), "2026-03-05"
        self.memory = {("CO-1", choices.ACCOUNT_SET, "year:2025-01-01"): "K9"}
        self.books = [LAST_YEAR]
        self.assertEqual(target.hold_of(target.pick(company, day)), contracts.BOOK_AWAY)
        self.books = [SAME_B, LAST_YEAR, last_real]
        found = target.pick(company, day)
        self.assertEqual((found["book"]["key"], choices.returned(found)), ("K2", False))
        [item] = [book_choice.as_of_now("CO-1", day, {"kind": choices.ACCOUNT_SET, "subject": "year:2026-01-01", "options": []})]
        self.assertEqual((item["subject"], [option["code"] for option in item["options"]]), ("year:2026-01-01", ["K2"]))
        choices.remember("CO-1", choices.ACCOUNT_SET, item["subject"], "K2")
        self.assertTrue(choices.returned(target.pick(company, day)))
        self.books = [LAST_YEAR]                                    # 之后夜里再只剩 C 盘那本：等着，早上回来自动写
        self.assertEqual(choices.returned(target.pick(company, day)), None)
        self.books = [SAME_B, LAST_YEAR]
        self.assertTrue(choices.returned(target.pick(company, day)))

    def test_the_book_chosen_last_year_is_back_after_its_year_was_closed(self):
        """独立审查：选过的服务器那本在原位置做了年结（同一本、期间变成今年），夜里只剩 C 盘旧的那本；早上回来的就是在等的那本，自动写。"""
        company, day = frappe._dict(COMPANY), "2026-01-10"
        self.memory = {("CO-1", choices.ACCOUNT_SET, "year:2025-01-01"): "K2"}
        self.books = [LAST_YEAR]
        held = target.pick(company, day)
        self.assertEqual(target.hold_of(held), contracts.BOOK_AWAY)
        needed = json.dumps([{"kind": choices.ACCOUNT_SET, "options": held["options"]}])
        self.books = [SAME_B, LAST_YEAR]
        self.assertTrue(choices.returned(target.pick(company, day), needed))
        self.memory = {("CO-1", choices.ACCOUNT_SET, "year:2025-01-01"): "K1"}    # 停下时就剩着的那本，去年选过它也不算
        self.books = [SAME_A]
        self.assertFalse(choices.returned(target.pick(company, day), json.dumps([{"kind": choices.ACCOUNT_SET, "options": [{"code": "K1"}]}])))

    def test_a_choice_of_another_year_does_not_let_the_book_left_be_written(self):
        """独立审查：剩下那本往年被选过，今年的选择被人删了：不自己写。"""
        self.memory = {("CO-1", choices.ACCOUNT_SET, "year:2025-01-01"): "K1"}
        self.books = [SAME_A]
        found = target.pick(frappe._dict(COMPANY), "2026-03-05")
        self.assertEqual((found["book"]["key"], choices.returned(found, '[{"kind": "account_set", "options": [{"code": "K1"}]}]')), ("K1", False))
        self.assertIsNone(choices.returned({"book": None, "reason": contracts.NO_TAX}))   # 税号一时没有：接着等

    def test_the_mrerp_book_left_does_not_stand_in_either(self):
        from pearnly_erp_portal.mrerp import catalog
        rows = [{"key": key, "label": key, "period_start": "2026-01-01", "period_end": "2026-12-31", "next_end": None} for key in ("M1", "M2")]
        self.memory[("CO-1", choices.ACCOUNT_SET, "year:2026-01-01")] = "M2"
        for books, want in ((rows, ("M2", "")), (rows[:1], (None, contracts.SEVERAL_BOOKS))):
            with patch.object(catalog, "books_of", return_value=books):
                found = catalog.pick("CO-1", "2026-03-05")
            self.assertEqual(((found["book"] or {}).get("key"), found["reason"]), want)

    def test_a_period_of_several_years_remembers_each_year(self):
        """D-332（01-02 接 MR.ERP 真写）：本年期间一段 2023 到 2026。写成的记在 2023 名下，2026 年的单认不出自己一直写的是哪本，那本不见了不问就写进剩下的。"""
        from pearnly_erp_portal.mrerp import catalog
        def row(key, start="2023-01-01", end="2026-12-31"): return {"key": key, "label": key, "period_start": start, "period_end": end, "next_end": None}
        def pick(day, *books):
            with patch.object(catalog, "books_of", return_value=list(books)):
                return catalog.pick("CO-1", day)
        mine, other, later = row("M1"), row("M2"), row("M3", "2025-01-01")
        self.enterContext(patch.object(target, "of_ledger", return_value=True))
        target.wrote("CO-1", "M1", "2025-12-20", mine)
        self.assertEqual(self.memory, {("CO-1", choices.WRITTEN_BOOK, "year:2025-01-01"): "M1"})
        self.assertTrue(pick("2026-01-05", mine)["usual"])
        for left in (other, later):   # 新一年的第一张单也认得出；剩下那本从哪一天起不要紧
            self.assertEqual((pick("2026-01-05", left)["book"], pick("2026-01-05", left)["asks"]), (None, contracts.BOOK_GONE))
            self.assertEqual(pick("2026-01-05", left)["subject"], "year:2026-01-01")
        for kind in (choices.WRITTEN_BOOK, choices.ACCOUNT_SET):   # 以前记在期间起始日名下的，接着认
            self.memory.clear()
            self.memory[("CO-1", kind, "year:2023-01-01")] = "M1"
            self.assertEqual(pick("2026-03-05", mine)["book"]["key"], "M1")
            self.assertEqual([pick("2026-03-05", left)["book"] for left in (other, later)], [None, None])
            self.assertEqual(pick("2026-03-05", other)["away"], "M1")
        self.assertEqual(pick("2026-03-05", mine, other)["book"]["key"], "M1")   # 选过的不多问一次
        choices.remember("CO-1", choices.ACCOUNT_SET, "year:2026-01-01", "M2")      # 人选了剩下那本
        self.assertEqual(pick("2026-03-05", other)["book"]["key"], "M2")
        self.assertEqual(pick("2026-03-05", mine, other)["book"]["key"], "M2")
        self.assertEqual(pick("2025-03-05", mine, other)["book"]["key"], "M1")   # 只改这一年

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
        with patch("pearnly_erp_portal.mrerp.catalog.day_books", return_value=rows), patch("pearnly_erp_portal.mrerp.catalog.books_of", return_value=rows):
            same = book_choice.same_period("CO-1", "2026-12-18")
        self.assertEqual([(row["code"], row["name"]) for row in same["options"]], [("M1", "Alpha 2026 (1)"), ("M2", "Alpha 2026 (2)")])



class TentativeChoice(unittest.TestCase):
    def test_a_tentative_answer_counts_while_judging(self):
        """引导卡里点了还没确定的（`choices.assuming`）：记在今年名下的也认，不再出同一题；出了这个范围就不算。"""
        rows = [frappe._dict(subject="year:2025-01-01", value="K0", ledger="", modified=None)]
        with patch.object(frappe, "get_all", return_value=rows), patch.object(choices, "_other_ledger", return_value=lambda row: False):
            with choices.assuming("CO-1", {choices.ACCOUNT_SET: {"year:2026-01-01": "K1"}}):
                self.assertEqual(choices.years_chosen("CO-1"), [("2025-01-01", "K0"), ("2026-01-01", "K1")])
                self.assertEqual(choices.years_chosen("CO-2"), [("2025-01-01", "K0")])
            self.assertEqual(choices.years_chosen("CO-1"), [("2025-01-01", "K0")])


if __name__ == "__main__":
    unittest.main()
