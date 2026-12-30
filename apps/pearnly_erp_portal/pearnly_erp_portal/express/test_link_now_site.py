"""「接上时刻」在真库上（12-30 D-268）：人选定账套从此算接上，只写一次；选好账套的对话里开始的单算数。整段在一个事务里，跑完回滚。"""
import unittest
from datetime import timedelta
from unittest import mock

import frappe
from frappe.utils import get_datetime, now_datetime

from pearnly_erp_portal.express import conversation, masters, push
from pearnly_erp_portal.patches.test_item_symbol_keys_site import put

CO, SID = "D268 TEST CO", "d268-test-session"


class LinkNow(unittest.TestCase):
    def setUp(self):
        frappe.db.rollback()
        self.addCleanup(frappe.db.rollback)
        put("ERP Company", CO, company_name=CO, tax_id="0105536080112", is_active=1, express_enabled=1)
        self.queue = self.enterContext(mock.patch.object(masters, "queue"))

    def linked(self):
        return frappe.db.get_value("ERP Company", CO, ["express_linked_at", "express_pos_from"])

    def test_it_is_written_once_and_only_for_a_company_that_takes_express(self):
        first = get_datetime("2026-10-21 09:00:00")
        for now in (first, get_datetime("2026-10-22 09:00:00")):
            with mock.patch.object(frappe.utils, "now_datetime", return_value=now):
                push.link_now(CO)
        self.assertEqual((get_datetime(self.linked()[0]), str(self.linked()[1])), (first, "2026-10-21"))
        self.queue.assert_called_once_with(CO)
        self.assertEqual([push.counts_from(CO, first + timedelta(seconds=step)) for step in (-1, 0)], [False, True])
        frappe.db.set_value("ERP Company", CO, {"express_enabled": 0, "express_linked_at": None})
        push.link_now(CO)
        self.assertIsNone(self.linked()[0])

    def test_a_document_begun_in_a_conversation_with_a_chosen_book_counts(self):
        opened = now_datetime() - timedelta(minutes=5)
        put(conversation.SESSION, SID, session_id=SID, operator_task="d268-task")
        frappe.db.set_value(conversation.SESSION, SID, "creation", opened, update_modified=False)
        chosen = {"status": "set", "key": "a" * 40, "label": "", "options": []}
        for pin, wanted in ((chosen, True), ({**chosen, "status": "needed", "key": ""}, False), (None, False)):
            for scope in (conversation.for_session(SID), conversation.for_task("d268-task")):
                with self.subTest(pin=pin), scope, mock.patch.object(conversation, "pinned", return_value=pin):
                    self.assertEqual(push.counts_from(CO, now_datetime()), wanted)
                    self.assertFalse(push.counts_from(CO, opened - timedelta(minutes=1)))   # 对话开始以前的单
        self.assertFalse(push.counts_from(CO, now_datetime()))   # 不在对话里


if __name__ == "__main__":
    unittest.main()
