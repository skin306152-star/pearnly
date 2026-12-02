"""共用冲突层的 ``busy``（12-02 取号等锁，`docs/work/2026-12-02-series-lock-评估.md` 第 15 节）：建单入口遇等锁超时 1205 时，
本次调用锁等待缩到 8 秒、整笔回滚重来最多 3 次，用尽回「请稍后重试」；锁等待结束时复原；不带 ``busy`` 的照旧不重来 1205。"""
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATH = ROOT / "apps/pearnly_core/pearnly_core/transaction/conflicts.py"


class QueryDeadlockError(Exception):
    pass


class QueryTimeoutError(Exception):
    pass


class TimestampMismatchError(Exception):
    pass


class ValidationError(Exception):
    pass


class _DB:
    def __init__(self):
        self.wait, self.sets, self.rollbacks = 50, [], 0

    def sql(self, query, *args):
        if query.startswith("select @@session.innodb_lock_wait_timeout"):
            return [[self.wait]]
        if query.startswith("set session innodb_lock_wait_timeout"):
            self.wait = int(query.rsplit("=", 1)[1])
            self.sets.append(self.wait)
            return []
        raise AssertionError(query)

    def rollback(self):
        self.rollbacks += 1


def _frappe():
    module = types.ModuleType("frappe")
    module.QueryDeadlockError, module.QueryTimeoutError = QueryDeadlockError, QueryTimeoutError
    module.TimestampMismatchError, module.ValidationError = TimestampMismatchError, ValidationError
    module.local = types.SimpleNamespace(message_log=[])
    module.flags = {}
    module.db = _DB()
    module._ = lambda text: text

    def throw(message):
        raise ValidationError(message)

    module.throw = throw
    return module


class Busy(unittest.TestCase):
    def setUp(self):
        self.frappe = _frappe()
        self.patch = mock.patch.dict(sys.modules, {"frappe": self.frappe})
        self.patch.start()
        spec = importlib.util.spec_from_file_location("conflicts_under_test", PATH)
        self.conflicts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.conflicts)
        self.sleeps = []
        self.conflicts.time = types.SimpleNamespace(sleep=self.sleeps.append)

    def tearDown(self):
        self.patch.stop()

    def failing(self, times, error=QueryTimeoutError):
        calls = []

        def run():
            calls.append(self.frappe.db.wait)  # 每次进来时的锁等待
            if len(calls) <= times:
                raise error("Lock wait timeout exceeded")
            return "made"

        return run, calls

    def test_a_lock_timeout_is_retried_with_a_short_wait_and_the_wait_is_restored(self):
        run, calls = self.failing(2)
        self.assertEqual(self.conflicts.attempt(run, busy=True), "made")
        self.assertEqual(calls, [8, 8, 8])
        self.assertEqual(self.frappe.db.rollbacks, 2)
        self.assertEqual(len(self.sleeps), 2)
        self.assertEqual(self.frappe.db.wait, 50)   # 复原

    def test_three_timeouts_answer_try_again_later_and_restore_the_wait(self):
        run, calls = self.failing(99)
        with self.assertRaises(ValidationError) as caught:
            self.conflicts.attempt(run, busy=True)
        self.assertEqual(str(caught.exception), self.conflicts.BUSY)
        self.assertEqual(len(calls), self.conflicts.BUSY_TRIES)
        self.assertEqual(self.frappe.db.wait, 50)
        self.assertLessEqual(self.conflicts.BUSY_TRIES * self.conflicts.BUSY_WAIT + sum(self.conflicts.BUSY_BACKOFF) * 1.5, 26)

    def test_without_busy_a_lock_timeout_is_not_retried_and_the_wait_is_untouched(self):
        run, calls = self.failing(1)
        with self.assertRaises(QueryTimeoutError):
            self.conflicts.attempt(run)
        self.assertEqual((calls, self.frappe.db.sets, self.frappe.db.rollbacks), ([50], [], 0))

    def test_deadlocks_still_get_their_own_tries_under_busy(self):
        run, calls = self.failing(3, QueryDeadlockError)
        self.assertEqual(self.conflicts.retried(run, busy=True), "made")
        self.assertEqual(len(calls), 4)

    def test_other_errors_pass_through_and_the_wait_is_restored(self):
        def run():
            raise ValidationError("bad")

        with self.assertRaises(ValidationError):
            self.conflicts.retried(run, busy=True)
        self.assertEqual((self.frappe.db.wait, self.frappe.db.rollbacks), (50, 0))

    def test_the_wrapped_function_keeps_its_own_arguments(self):
        self.assertEqual(self.conflicts.retried(lambda a, b=0: a + b, 1, b=2, busy=True), 3)

    def test_busy_is_a_lock_timeout_or_the_exhausted_try_again_later(self):
        self.assertTrue(self.conflicts.is_busy(QueryTimeoutError("x")))
        self.assertTrue(self.conflicts.is_busy(ValidationError(self.conflicts.BUSY)))
        self.assertFalse(self.conflicts.is_busy(ValidationError("Warehouse not found")))
        self.assertFalse(self.conflicts.is_busy(QueryDeadlockError("x")))


if __name__ == "__main__":
    unittest.main()
