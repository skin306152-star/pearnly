"""Cowork 引导卡同一份对话文件再交（主会话 12-14 晚：改月份后卡失效、重开一张再交同几份）：回原来那份，不重识别、不扣费。

逐行（`assistant.guide_documents.intake` → `assistant.operator_source.intake` → `files.service.create` / `ocr.execution.service.submit`）：
- 原件名按（工作区，请求键 = 对话文件编号）定，同一份再交回原来那件原件；
- 识别任务名按原件定；``submit`` 先查「交过没有」（`_admitted`）：同样口径回原来那份——不查余额、不建新的识别、不重置失败的；
- 口径不同（这次按对话账套定的去向变了：改了月份 / 账套后另一本账套覆盖）拒收：「此原件已有参数不同的识别任务」，同样不重识别、不扣费，
  卡上照这句说不收（此口径未改，报主会话）。

离线：原件、识别任务、计费都用替身。
"""
import unittest
from types import SimpleNamespace
from unittest import mock

import frappe

from pearnly_cowork.ocr.execution import service


class Resend(unittest.TestCase):
    def setUp(self):
        self.source = SimpleNamespace(name="CWS-1", sha256="h", workspace="W", client="", kind="pdf", page_count=25,
                                      binding_complete=0)
        self.enterContext(mock.patch.object(service.scope, "require"))
        self.enterContext(mock.patch.object(service.scope, "require_scope"))
        self.enterContext(mock.patch.object(service.files, "require_full"))
        self.enterContext(mock.patch.object(frappe, "get_doc", return_value=self.source))
        self.enterContext(mock.patch.object(frappe, "session", SimpleNamespace(user="acc@x"), create=True))
        self.enterContext(mock.patch.object(frappe, "db", mock.Mock(**{"exists.return_value": True}), create=True))
        self.balance = self.enterContext(mock.patch.object(service, "balance"))
        self.work = self.enterContext(mock.patch.object(service.work, "submit"))
        self.created = self.enterContext(mock.patch.object(service.store, "create"))

    def earlier(self, connection, account_set):
        fingerprint = service.store.digest([self.source.name, self.source.sha256, "acc@x", "file_1:ocr", None, None, None,
                                            connection, account_set])
        found = SimpleNamespace(name="B-1", request_fingerprint=fingerprint)
        self.enterContext(mock.patch.object(service.store, "read", return_value=found))
        self.enterContext(mock.patch.object(service.store, "project", side_effect=lambda doc: {"name": doc.name}))

    def test_the_same_file_again_gives_back_the_earlier_task_without_reading_or_charging(self):
        self.earlier("C1", "K1")
        found = service.submit("CWS-1", "file_1:ocr", connection="C1", account_set_key="K1")
        self.assertEqual(found, {"name": "B-1"})
        self.balance.assert_not_called()      # 不查余额（不扣费）
        self.work.assert_not_called()         # 不建新的识别
        self.created.assert_not_called()

    def test_the_same_file_with_another_target_is_refused_without_reading_or_charging(self):
        self.earlier("C1", "K1")
        def throw(message, exc=frappe.ValidationError, **kwargs):
            raise exc(message)

        with mock.patch.object(service, "_", lambda text: text), mock.patch.object(frappe, "throw", throw), \
                self.assertRaises(frappe.ValidationError) as raised:
            service.submit("CWS-1", "file_1:ocr", connection="C1", account_set_key="K2")
        self.assertIn("different parameters", str(raised.exception))
        self.balance.assert_not_called()
        self.work.assert_not_called()


if __name__ == "__main__":
    unittest.main()
