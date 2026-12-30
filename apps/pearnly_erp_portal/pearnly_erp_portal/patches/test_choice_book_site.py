"""答案按账套记（12-30）在真库上：补丁 v1_43、按账套读写、加锁读。整段在一个事务里，跑完回滚。"""
import unittest
from unittest import mock

import frappe

from pearnly_erp_portal.express import choices
from pearnly_erp_portal.patches import v1_43_choice_book as patch
from pearnly_erp_portal.patches.test_item_symbol_keys_site import put

CO, OTHER, ONE, TWO = "D267 TEST CO", "D267 OTHER CO", "a" * 40, "b" * 40


class ChoiceBook(unittest.TestCase):
    def setUp(self):
        frappe.db.rollback()
        self.addCleanup(frappe.db.rollback)
        for name in (CO, OTHER):
            put("ERP Company", name, company_name=name, tax_id="0105536080112", is_active=1, express_enabled=1)
        self.books = {CO: [ONE], OTHER: [ONE, TWO]}
        self.enterContext(mock.patch.object(patch.target, "books_of", lambda row: [{"key": key} for key in self.books[row["name"]]]))

    def old(self, company, kind, subject, value, **more):
        put(choices.CHOICE, choices._name(company, kind, subject), company=company, kind=kind, subject=subject, value=value, **more)

    def saved(self, company=CO):
        return {row.value: row.book or "" for row in frappe.get_all(choices.CHOICE, filters={"company": company}, fields=["value", "book"], limit_page_length=0)}

    def test_old_answers_go_to_the_only_book_and_nowhere_when_there_were_two(self):
        for company in (CO, OTHER):
            self.old(company, "account", "purchase|x", "51", ledger="express")
            self.old(company, "item", "purchase|x|y", "P1", book="")
            self.old(company, choices.STOCK_GROUP, TWO, "ST", ledger="express")
            self.old(company, choices.ACCOUNT_SET, "year:2026-01-01", ONE)
        before = frappe.db.get_value(choices.CHOICE, choices._name(CO, "account", "purchase|x"), "modified")
        for _twice in range(2):
            patch.execute()
        self.assertEqual(self.saved(), {"51": ONE, "P1": ONE, "ST": TWO, ONE: ""})
        self.assertEqual(self.saved(OTHER), {"51": "", "P1": "", "ST": TWO, ONE: ""})
        self.assertEqual(choices.chosen(CO, "account", "purchase|x", ONE), "51")
        self.assertEqual(frappe.db.get_value(choices.CHOICE, choices._name(CO, "account", "purchase|x", ONE), "modified"), before)
        self.assertEqual((choices.remembered(OTHER, ONE), choices.remembered(OTHER, TWO)), ({}, {choices.STOCK_GROUP: {TWO: "ST"}}))

    def test_a_document_written_into_another_book_counts_as_connected(self):
        """单据上记过的账套：采购单按公司，出入库单没有公司栏、按仓库的公司。"""
        for doctype, place in ((patch.push.PURCHASE, {"company": CO}), (patch.push.STOCK, {"warehouse": "D267-WH"})):
            with self.subTest(doctype=doctype):
                frappe.db.rollback()
                self.setUp()
                put("ERP Warehouse", "D267-WH", warehouse_name="D267", company=CO)
                put(doctype, "D267-DOC", ledger_book=TWO, **place)
                self.old(CO, "account", "purchase|x", "51", ledger="express")
                patch.execute()
                self.assertEqual(self.saved(), {"51": ""})

    def test_each_book_keeps_its_own_and_the_locked_read_goes_by_it(self):
        for key, value in ((ONE, "__new__"), (TWO, "__new__"), ("", "__new__")):
            choices.remember(CO, "party", "purchase|x", value, book=key)
        self.assertEqual(len(self.saved_rows()), 3)
        self.assertTrue(choices.replace(CO, "party", "purchase|x", "__new__", "S1", "express", ONE))
        self.assertEqual([choices.locked_values(CO, "party", "__new__", key) for key in (ONE, TWO, "")], [{}, {"purchase|x": "__new__"}, {"purchase|x": "__new__"}])
        self.assertEqual([choices.chosen(CO, "party", "purchase|x", key) for key in (ONE, TWO)], ["S1", "__new__"])
        self.assertEqual(choices.under(CO, "party", "purchase|", TWO), ["purchase|x"])
        self.assertEqual({row["book"] for row in choices.listing(CO)}, {ONE, TWO})
        choices.remember(CO, "party", "purchase|x", "S2", book=ONE)
        self.assertEqual(len(self.saved_rows()), 3)

    def saved_rows(self):
        return frappe.get_all(choices.CHOICE, filters={"company": CO}, pluck="name", limit_page_length=0)


if __name__ == "__main__":
    unittest.main()
