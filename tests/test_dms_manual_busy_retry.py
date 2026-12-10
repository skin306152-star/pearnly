"""A busy upstream session must be retried with a delay, never parked.

2026-09-25 lesson, reproduced against the live tenant: the operator's own action
holds the single shared DMS session, so the refresh registered by the catch-up
always loses the lock. The old code wrote `waiting` and stopped -- and nothing
re-queues a `waiting` request, so the cache stopped updating for good while the
nightly job kept skipping that dataset as "already running".
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))


class ManualBusyRetryTests(unittest.TestCase):
    def setUp(self):
        self.frappe = types.ModuleType("frappe")
        self.frappe.db = types.SimpleNamespace(commit=Mock(), rollback=Mock())
        self.frappe.get_attr = Mock()
        self.frappe.log_error = Mock()
        self.frappe._ = lambda text: text
        self.store = types.ModuleType("pearnly_dms.snapshots.store")
        self.store.DT = "DMS Read Snapshot"
        self.store.SnapshotUnavailable = type("SnapshotUnavailable", (Exception,), {})

        self.modules = patch.dict(sys.modules, {
            "frappe": self.frappe,
            "pearnly_dms.snapshots.store": self.store,
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        sys.modules.pop("pearnly_dms.snapshots.manual", None)
        self.manual = importlib.import_module("pearnly_dms.snapshots.manual")

        self.req = {"id": "req-1", "state": "queued", "retries": 0,
                    "busy_waits": 0, "params": {}}
        self.manual.assert_active = Mock(side_effect=lambda *a, **k: dict(self.req))
        self.manual._collector = Mock(return_value={"method": "pearnly_dms.x.collect"})
        self.manual._update = Mock(return_value=True)
        self.manual._enqueue = Mock()

    def _execute(self, result, *, busy_waits=0, dataset="vehicles", reader="authority"):
        self.req = {**self.req, "busy_waits": busy_waits}
        self.frappe.get_attr = Mock(return_value=Mock(return_value=result))
        return self.manual.execute("EP-00001", dataset, reader, "req-1", 0)

    def _values(self):
        return self.manual._update.call_args.args[4]

    def test_busy_schedules_another_attempt_with_a_delay(self):
        out = self._execute({"ok": False, "busy": True, "error_code": "ERR_DMS_SNAPSHOT_BUSY"})

        self.assertEqual(out, {"ok": True, "state": "queued"})
        self.manual._enqueue.assert_called_once()
        self.assertEqual(self._values()["state"], "queued")
        self.assertEqual(self._values()["busy_waits"], 1)
        self.assertEqual(self._values()["error_code"], "",
                         "还在等账号时不该让操作员看见一个并不存在的失败")

    def test_the_retry_is_bounded_not_unlimited(self):
        self._execute({"ok": False, "busy": True}, busy_waits=self.manual.BUSY_ATTEMPTS - 1)
        self.manual._enqueue.assert_called_once()

    def test_giving_up_fails_loudly_so_the_nightly_can_pick_it_up(self):
        out = self._execute({"ok": False, "busy": True, "error_code": "ERR_DMS_SNAPSHOT_BUSY"},
                            busy_waits=self.manual.BUSY_ATTEMPTS)

        self.assertEqual(out, {"ok": False, "state": "failed"})
        self.assertEqual(self._values()["state"], "failed")
        self.assertEqual(self._values()["error_code"], "ERR_DMS_SNAPSHOT_BUSY")
        self.manual._enqueue.assert_not_called()

    def test_a_transport_retry_still_re_enqueues(self):
        out = self._execute({"ok": False, "error_code": "ERR_DMS_SNAPSHOT_RETRY"})

        self.assertEqual(out, {"ok": True, "state": "queued"})
        self.manual._enqueue.assert_called_once()
        self.assertEqual(self._values()["retries"], 1)



class ReadFailureVisibleTests(ManualBusyRetryTests):
    """2026-12-10 ris：客户、地址两组从 10-22 起每晚失败 47 天，只留了一个笼统的错误码，
    Error Log 里什么都没有。整组读取终态失败必须写 Error Log，带组名、错误码和原因。"""

    def _logged(self):
        self.frappe.log_error.assert_called_once()
        kwargs = self.frappe.log_error.call_args.kwargs
        return kwargs["title"], kwargs["message"]

    def test_terminal_failure_is_written_to_the_error_log_with_its_reason(self):
        out = self._execute({"ok": False, "error_code": "ERR_DMS_SNAPSHOT_INCOMPLETE",
                             "raw_error": "DMS snapshot incomplete: invalid customer page\n"},
                            dataset="customers")
        self.assertEqual(out, {"ok": False, "state": "failed"})
        title, message = self._logged()
        self.assertIn("customers", title)
        self.assertIn("code=ERR_DMS_SNAPSHOT_INCOMPLETE", message)
        self.assertIn("reason=DMS snapshot incomplete: invalid customer page", message)
        self.assertNotIn("\n", message)

    def test_every_full_read_group_reports_the_same_way(self):
        for dataset in ("vehicles", "company", "customers", "geo"):
            with self.subTest(dataset=dataset):
                self.frappe.log_error.reset_mock()
                self._execute({"ok": False, "error_code": "ERR_DMS_UNREACHABLE"}, dataset=dataset)
                self.assertIn(dataset, self._logged()[0])

    def test_resumable_retry_is_not_a_failure_yet(self):
        self._execute({"ok": False, "error_code": "ERR_DMS_SNAPSHOT_RETRY"})
        self.frappe.log_error.assert_not_called()

    def test_menu_queries_keep_their_own_failure_notice(self):
        self._execute({"ok": False, "error_code": "ERR_DMS_UNREACHABLE"}, dataset="query.abc", reader="sales")
        self.frappe.log_error.assert_not_called()

    def test_a_collector_exception_is_reported_with_its_reason(self):
        failure = type("DmsClientError", (Exception,), {"error_code": "ERR_DMS_SNAPSHOT_INCOMPLETE"})
        self.frappe.get_attr = Mock(return_value=Mock(
            side_effect=failure("DMS snapshot exceeds storage budget")))
        out = self.manual.execute("EP-00001", "customers", "authority", "req-1", 0)
        self.assertEqual(out["error_code"], "ERR_DMS_SNAPSHOT_INCOMPLETE")
        self.assertIn("reason=DmsClientError: DMS snapshot exceeds storage budget", self._logged()[1])

    def test_an_unexpected_exception_is_reported_by_type_only(self):
        self.frappe.get_attr = Mock(return_value=Mock(side_effect=ValueError("customer 1234 Somchai")))
        self.manual.execute("EP-00001", "customers", "authority", "req-1", 0)
        message = self._logged()[1]
        self.assertIn("reason=ValueError", message)
        self.assertNotIn("Somchai", message)

    def test_error_log_trouble_never_changes_the_read_outcome(self):
        self.frappe.log_error = Mock(side_effect=RuntimeError("no site"))
        out = self._execute({"ok": False, "error_code": "ERR_DMS_UNREACHABLE"})
        self.assertEqual(out, {"ok": False, "state": "failed"})


if __name__ == "__main__":
    unittest.main()
