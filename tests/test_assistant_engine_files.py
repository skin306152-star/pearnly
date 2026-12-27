"""传到引擎文件库的附件随对话删（D-130，`pearnly_core.assistant.engine_files`）。库用 sqlite 真跑那几句 SQL，引擎是替身，不连外部。"""
import datetime
import importlib.util
import pathlib
import sqlite3
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
ASSISTANT = ROOT / "apps/pearnly_core/pearnly_core/assistant"
NOW = datetime.datetime(2026, 12, 27, 12)


class _Row(dict):
    __getattr__ = dict.get


class _Callbacks(list):
    add = list.append

    def run(self):
        found, self[:] = list(self), []
        for callback in found:
            callback()


class _Site:
    """一个站点：两张表、提交 / 回滚回调、排队的任务。"""

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = lambda cursor, row: _Row(zip([c[0] for c in cursor.description], row))
        self.db.execute("CREATE TABLE `tabPearnly Assistant Engine File` (name PRIMARY KEY, session_id, key_tag, tries, creation, modified)")
        self.db.execute("CREATE TABLE `tabPearnly Assistant Session` (name, session_id)")
        self.db.commit()
        self.after_commit, self.after_rollback = _Callbacks(), _Callbacks()
        self.jobs, self.errors, self.queue_down = [], [], False

    # frappe.db
    def exists(self, doctype, filters):
        (field, value), = filters.items()
        return self.db.execute(f"SELECT name FROM `tab{doctype}` WHERE {field}=?", (value,)).fetchone()

    def sql(self, query, values, as_dict=False):
        return self.db.execute(query.replace("%s", "?"), values).fetchall()

    def set_value(self, doctype, name, field, value):
        self.db.execute(f"UPDATE `tab{doctype}` SET {field}=?, modified=? WHERE name=?", (value, str(NOW), name))

    def delete(self, doctype, filters):
        self.db.execute(f"DELETE FROM `tab{doctype}` WHERE name=?", (filters["name"],))

    def commit(self):
        self.db.commit()
        self.after_rollback.clear()
        self.after_commit.run()

    def rollback(self):
        self.db.rollback()
        self.after_commit.clear()
        self.after_rollback.run()

    # frappe
    def get_doc(self, values):
        def insert(ignore_permissions=False, ignore_if_duplicate=False):
            self.db.execute("INSERT OR IGNORE INTO `tabPearnly Assistant Engine File` VALUES (?, ?, ?, 0, ?, ?)",
                            (values["engine_file"], values["session_id"], values["key_tag"], str(NOW), str(NOW)))
        return types.SimpleNamespace(insert=insert)

    def get_all(self, doctype, filters, fields, order_by, limit_page_length):
        return self.db.execute(f"SELECT {', '.join(fields)} FROM `tab{doctype}` WHERE session_id=? ORDER BY {order_by} LIMIT ?",
                               (filters["session_id"], limit_page_length)).fetchall()

    def enqueue(self, method, queue=None, timeout=None, **kwargs):
        if self.queue_down:
            raise ConnectionError("redis")
        self.jobs.append((method.rsplit(".", 1)[1], kwargs))

    def files(self):
        return [row.name for row in self.db.execute("SELECT name FROM `tabPearnly Assistant Engine File` ORDER BY name")]

    def put(self, name, session, days=3, key_tag="claude:now"):
        when = str(NOW - datetime.timedelta(days=days))
        self.db.execute("INSERT INTO `tabPearnly Assistant Engine File` VALUES (?, ?, ?, 0, ?, ?)", (name, session, key_tag, when, when))
        self.db.commit()


class EngineFiles(unittest.TestCase):
    def setUp(self):
        self.site = site = _Site()
        log = types.SimpleNamespace(error=site.errors.append, warning=site.errors.append)
        frappe = types.ModuleType("frappe")
        frappe.db, frappe.get_doc, frappe.get_all, frappe.enqueue = site, site.get_doc, site.get_all, site.enqueue
        frappe.logger = lambda name: log
        frappe.log_error = lambda title, message: site.errors.append((title, message))
        frappe.utils = types.SimpleNamespace(now_datetime=lambda: NOW, add_to_date=lambda when, hours: str(when + datetime.timedelta(hours=hours)))
        self.deleted, self.answers = [], {}

        def delete_file(name):
            self.deleted.append(name)
            answer = self.answers.get(name, True)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.config = types.SimpleNamespace(unavailable=lambda: "")
        engine = types.SimpleNamespace(key_tag=lambda: "claude:now", adapter=lambda: types.SimpleNamespace(delete_file=delete_file))
        assistant = types.ModuleType("pearnly_core.assistant")
        assistant.engine, assistant.config = engine, self.config
        spec = importlib.util.spec_from_file_location("engine_files_under_test", ASSISTANT / "engine_files.py")
        self.module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"frappe": frappe, "pearnly_core": types.ModuleType("pearnly_core"),
                                           "pearnly_core.assistant": assistant}):
            spec.loader.exec_module(self.module)

    def work(self):
        """后台把排着的任务跑完。"""
        while self.site.jobs:
            name, kwargs = self.site.jobs.pop(0)
            getattr(self.module, name)(**kwargs)
            self.site.commit()

    def test_deleting_a_conversation_deletes_what_it_sent_and_nothing_else(self):
        for conversation, name in (("s1", "file_a"), ("s1", "file_b"), ("s2", "file_c")):
            self.module.record(conversation, name)
        self.module.record("s1", "file_a")  # 同一份记两次只有一行
        self.site.db.execute("INSERT INTO `tabPearnly Assistant Session` VALUES ('row2', 's2')")
        self.site.commit()
        self.assertEqual(self.site.files(), ["file_a", "file_b", "file_c"])
        self.module.forget("s1")
        self.assertEqual((self.site.jobs, self.deleted), ([], []))  # 提交之前什么都不做
        self.site.commit()
        self.work()
        self.assertEqual((sorted(self.deleted), self.site.files()), (["file_a", "file_b"], ["file_c"]))

    def test_a_rolled_back_deletion_deletes_nothing(self):
        self.site.put("file_a", "s1")
        self.module.forget("s1")
        self.site.rollback()
        self.site.commit()
        self.assertEqual((self.site.jobs, self.deleted, self.site.files()), ([], [], ["file_a"]))

    def test_a_conversation_that_is_still_there_keeps_its_files(self):
        self.site.put("file_a", "s1")
        self.site.db.execute("INSERT INTO `tabPearnly Assistant Session` VALUES ('row1', 's1')")
        self.module.clear("s1")
        self.module.sweep()
        self.assertEqual((self.deleted, self.site.files()), ([], ["file_a"]))

    def test_an_upload_whose_transaction_rolled_back_is_still_recorded(self):
        self.module.record("s1", "file_a")
        self.site.rollback()
        self.assertEqual(self.site.files(), [])
        self.work()
        self.assertEqual(self.site.files(), ["file_a"])
        self.site.rollback()  # 已提交的不再补记
        self.assertEqual(self.site.jobs, [])

    def test_what_could_not_be_deleted_stays_and_is_tried_again_the_next_day(self):
        self.site.put("file_a", "s1")
        self.site.put("file_b", "s1", days=2)
        self.answers = {"file_a": ConnectionError("down")}
        self.module.clear("s1")
        self.assertEqual(self.site.files(), ["file_a"])
        self.answers = {"file_a": False}  # 那边已经没有了：算删掉，不报错
        self.site.errors.clear()
        self.module.sweep()
        self.assertEqual((self.site.files(), self.site.errors), ([], []))

    def test_an_engine_that_is_down_is_not_asked_for_every_file(self):
        for n in range(6):
            self.site.put(f"file_{n}", "s1", days=9 - n)
        self.answers = {f"file_{n}": ConnectionError("down") for n in range(6)}
        self.module.sweep()
        self.assertEqual((self.deleted, len(self.site.files())), (["file_0", "file_1", "file_2"], 6))
        self.deleted.clear()
        self.module.sweep()  # 没删成的排到后面，不挡别的
        self.assertEqual(self.deleted, ["file_3", "file_4", "file_5"])

    def test_the_daily_round_is_bounded_and_leaves_fresh_uploads_alone(self):
        self.site.put("file_new", "gone", days=0)
        for n in range(5):
            self.site.put(f"file_{n}", "gone")
        self.module.BATCH = 3
        self.module.sweep()
        self.assertEqual(len(self.deleted), 3)
        self.module.sweep()
        self.assertEqual(self.site.files(), ["file_new"])

    def test_a_file_sent_with_an_earlier_key_is_reported_once_and_not_tried_for_ever(self):
        self.site.put("file_a", "s1", key_tag="claude:before")
        self.answers = {"file_a": False}
        self.module.sweep()
        self.assertEqual((self.site.files(), self.site.errors), ([], [("Assistant file left under a previous key", "file_a")]))

    def test_a_queue_that_is_down_does_not_undo_the_deletion_and_the_daily_round_picks_it_up(self):
        self.site.put("file_a", "s1")
        self.site.queue_down = True
        self.module.forget("s1")
        self.site.commit()
        self.assertEqual((self.deleted, len(self.site.errors)), ([], 1))
        self.module.sweep()
        self.assertEqual(self.site.files(), [])

    def test_a_site_without_an_engine_keeps_the_rows(self):
        self.site.put("file_a", "s1")
        self.config.unavailable = lambda: "off"
        self.module.sweep()
        self.assertEqual((self.deleted, self.site.files()), ([], ["file_a"]))


class Adapter(unittest.TestCase):
    """官方文档：`client.files.delete(file_id)`（DELETE /v1/files/{id}，不带 beta 头）；编号不存在或无权是 404。"""

    def setUp(self):
        sdk = types.ModuleType("anthropic")
        sdk.APIStatusError = type("APIStatusError", (Exception,), {"status_code": 500})
        base = types.ModuleType("pearnly_core.assistant.engines.base")
        base.Adapter = object
        engines = types.ModuleType("pearnly_core.assistant.engines")
        engines.base = base
        spec = importlib.util.spec_from_file_location("adapter_under_test", ASSISTANT / "engines/anthropic_managed_agents.py")
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"anthropic": sdk, "pearnly_core": types.ModuleType("pearnly_core"),
                                           "pearnly_core.assistant": types.ModuleType("pearnly_core.assistant"),
                                           "pearnly_core.assistant.engines": engines, "pearnly_core.assistant.engines.base": base}):
            spec.loader.exec_module(module)
        self.sdk, self.files = sdk, mock.Mock()
        self.adapter = object.__new__(module.Adapter)
        self.adapter.api = types.SimpleNamespace(files=self.files)

    def _status(self, code):
        error = self.sdk.APIStatusError(str(code))
        error.status_code = code
        return error

    def test_only_not_found_counts_as_gone(self):
        self.assertTrue(self.adapter.delete_file("file_a"))
        self.files.delete.assert_called_once_with("file_a")
        for code in (404, 410):
            self.files.delete.side_effect = self._status(code)
            self.assertFalse(self.adapter.delete_file("file_a"))
        for code in (400, 401, 403, 429, 500):  # 400：账号停用、加密钥匙不可用——文件还在
            self.files.delete.side_effect = self._status(code)
            with self.assertRaises(self.sdk.APIStatusError):
                self.adapter.delete_file("file_a")


if __name__ == "__main__":
    unittest.main()
