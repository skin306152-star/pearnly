"""长事务分段提交（`pearnly_core.transaction.segments`，12-02 取号等锁）：满条数或拿锁超时先到就提交，提交后跑 ``after``；
主档同步、盘点导入、期初批量都经它分段（实验栈前后对比见 docs/work/2026-12-02-series-lock.md）。"""
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATH = ROOT / "apps/pearnly_core/pearnly_core/transaction/segments.py"
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"


class Segments(unittest.TestCase):
    def setUp(self):
        self.commits = []
        frappe = types.ModuleType("frappe")
        frappe.db = types.SimpleNamespace(commit=lambda: self.commits.append(self.now))
        self.patch = mock.patch.dict(sys.modules, {"frappe": frappe})
        self.patch.start()
        spec = importlib.util.spec_from_file_location("segments_under_test", PATH)
        self.segments = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.segments)
        self.now = 0.0
        self.segments.time = types.SimpleNamespace(monotonic=lambda: self.now)

    def tearDown(self):
        self.patch.stop()

    def test_a_segment_ends_at_the_row_count(self):
        after = []
        segment = self.segments.Segments(rows=3, seconds=99, after=lambda: after.append(True))
        ends = [segment.advance() for _ in range(7)]
        self.assertEqual(ends, [False, False, True, False, False, True, False])
        self.assertEqual((len(self.commits), len(after)), (2, 2))

    def test_a_segment_ends_when_it_has_held_the_lock_long_enough(self):
        segment = self.segments.Segments(rows=1000, seconds=0.5)
        self.now = 0.2
        self.assertFalse(segment.advance())
        self.now = 0.6
        self.assertTrue(segment.advance())   # 生产写一笔慢：按时间先到
        self.now = 0.9
        self.assertFalse(segment.advance())  # 计时从上次提交起
        self.assertTrue(segment.advance(full=True))

    def test_the_long_writers_go_through_segments(self):
        masters = (ERP / "express/masters.py").read_text(encoding="utf-8")
        stock = masters.split("def _stock(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("segment = Segments(rows=STOCK_COMMIT_EVERY)", stock)
        self.assertIn("segment.advance()", stock.split("stock.apply_movement(", 1)[1])
        self.assertIn("frappe.flags.express_sync_segments.advance()", masters.split("def _written(", 1)[1].split("\ndef ", 1)[0])
        count = (ERP / "inventory/count.py").read_text(encoding="utf-8").split("def apply_import(", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("Segments(after=lambda: count_state.lock_task(count))", count)
        opening = (ERP / "inventory/opening_batch.py").read_text(encoding="utf-8")
        self.assertIn("segmented=True", opening.split("def submit(", 1)[1].split("\ndef ", 1)[0])
        self.assertNotIn("segmented=True", opening.split("def with_product(", 1)[1].split("\ndef ", 1)[0])


if __name__ == "__main__":
    unittest.main()
