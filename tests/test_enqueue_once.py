"""按任务名去重排后台任务（12-03 #9，`pearnly_core.transaction.queue.enqueue_once`）。

- 撞上同名旧任务刚过期（RQ 抛 ``InvalidJobOperation``）→ 不带去重补排一次、参数原样；别的异常原样抛给调用方；补排也失败照样抛。
- 会撞上的 5 处（代录回执刷新、AI 用量、ERP 点读 MR.ERP 菜单 / 目录、Cowork 点读 MR.ERP 菜单）与 `express.live.touch` 都经它。
- 防复发：`scripts/check-enqueue-dedupe.py` 数直接写的 ``deduplicate=True``，超出基线失败。

替身 frappe / rq，不连 Redis。

    python3 tests/test_enqueue_once.py
"""
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]


class InvalidJobOperation(Exception):
    pass


def _load(path, name, modules):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


class EnqueueOnce(unittest.TestCase):
    def setUp(self):
        self.calls, self.failures = [], []
        frappe = types.ModuleType("frappe")

        def enqueue(method, **kwargs):
            self.calls.append((method, kwargs))
            if self.failures:
                raise self.failures.pop(0)
            return "job"

        frappe.enqueue = enqueue
        rq = types.ModuleType("rq")
        exceptions = types.ModuleType("rq.exceptions")
        exceptions.InvalidJobOperation = InvalidJobOperation
        self.modules = {"frappe": frappe, "rq": rq, "rq.exceptions": exceptions}
        self.queue = _load("apps/pearnly_core/pearnly_core/transaction/queue.py", "shared_queue", self.modules)

    def run_once(self, **kwargs):
        with mock.patch.dict(sys.modules, self.modules):
            return self.queue.enqueue_once("m.run", job_id="j1", queue="short", task="T1", **kwargs)

    def test_a_plain_call_deduplicates(self):
        self.assertEqual(self.run_once(enqueue_after_commit=True), "job")
        self.assertEqual(self.calls, [("m.run", {"job_id": "j1", "deduplicate": True, "queue": "short", "task": "T1",
                                                 "enqueue_after_commit": True})])

    def test_a_just_expired_old_job_is_queued_again_without_deduplication(self):
        self.failures = [InvalidJobOperation("Failed to retrieve status for job: j1")]
        self.assertEqual(self.run_once(), "job")
        self.assertEqual([call[1].get("deduplicate") for call in self.calls], [True, None])
        self.assertEqual(self.calls[1], ("m.run", {"job_id": "j1", "queue": "short", "task": "T1"}))

    def test_other_failures_reach_the_caller(self):
        self.failures = [RuntimeError("redis down")]
        with self.assertRaises(RuntimeError):
            self.run_once()
        self.assertEqual(len(self.calls), 1)
        self.failures = [InvalidJobOperation("expired"), RuntimeError("redis down")]
        with self.assertRaises(RuntimeError):
            self.run_once()


class CallersUseIt(unittest.TestCase):
    SITES = {
        "apps/pearnly_core/pearnly_core/express_operator/feed.py": 'job_id=f"pearnly-operator-feed:{name}"',
        "apps/pearnly_core/pearnly_core/assistant/usage.py": 'job_id=f"assistant-usage-{remote}"',
        "apps/pearnly_erp_portal/pearnly_erp_portal/mrerp/choices.py": 'job_id=f"erp-mrerp-menus::',
        "apps/pearnly_erp_portal/pearnly_erp_portal/mrerp/catalog.py": 'job_id=f"erp-mrerp-catalog::{name}"',
        "apps/pearnly_cowork/pearnly_cowork/connections/mrerp_menu_reader.py": 'job_id=f"cowork-mrerp-menus::',
        "apps/pearnly_erp_portal/pearnly_erp_portal/express/live.py": 'job_id=f"erp-ledger-touch:',
    }

    def test_the_collidable_sites_go_through_enqueue_once(self):
        for path, job in self.SITES.items():
            source = (ROOT / path).read_text(encoding="utf-8")
            with self.subTest(path=path):
                call = source[source.index(job) - 400:source.index(job)]
                self.assertIn("queue.enqueue_once(", call)
                self.assertNotIn("deduplicate=True", source)
                self.assertNotIn("InvalidJobOperation", source)  # live.touch 自己那段已删


class Gate(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("check_enqueue_dedupe", ROOT / "scripts/check-enqueue-dedupe.py")
        self.check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.check)

    def test_new_direct_dedupe_is_refused_and_fewer_is_fine(self):
        self.assertEqual(self.check.compare({"a.py": 2}, {"a.py": 1}), ["a.py: 基线 1 → 现在 2"])
        self.assertEqual(self.check.compare({"b.py": 1}, {}), ["b.py: 基线 0 → 现在 1"])
        self.assertEqual(self.check.compare({"a.py": 1}, {"a.py": 2}), [])

    def test_the_repository_is_within_its_baseline(self):
        self.assertEqual(self.check.main([]), 0)


if __name__ == "__main__":
    unittest.main()
