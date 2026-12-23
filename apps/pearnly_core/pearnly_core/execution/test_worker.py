"""后台 worker 入口：父进程预导入后交给原生 worker。离线：不连站点、不连 Redis。"""
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from pearnly_core.execution import worker


class Worker(unittest.TestCase):
    def test_product_lists_come_from_their_own_hooks_after_the_frappe_list(self):
        hooks = types.SimpleNamespace(pearnly_worker_preload=["x.jobs", "frappe.recorder"])
        with patch.object(worker.importlib, "import_module", side_effect=lambda name: {
                "app_a.hooks": hooks}.get(name) or (_ for _ in ()).throw(ImportError(name))):
            names = worker.modules(["app_a", "app_missing"])
        self.assertEqual(names[:len(worker.FRAPPE_PRELOAD)], list(worker.FRAPPE_PRELOAD))
        self.assertEqual(names[len(worker.FRAPPE_PRELOAD):], ["x.jobs"])  # 去重，缺 hooks 的 App 跳过

    def test_a_module_that_fails_to_import_is_skipped_not_fatal(self):
        sys.modules["pearnly_preload_ok"] = types.ModuleType("pearnly_preload_ok")
        try:
            with patch.object(worker.gc, "freeze") as freeze:
                loaded = worker.preload(["pearnly_preload_ok", "pearnly_preload_missing_module"])
        finally:
            del sys.modules["pearnly_preload_ok"]
        self.assertEqual(loaded, 1)
        freeze.assert_called_once()

    def start(self, argv):
        with patch.object(worker, "preload", return_value=0) as preload, \
                patch.object(worker, "modules", return_value=[]) as modules, \
                patch.object(worker.os, "chdir"), \
                patch.object(worker, "broadcast_tracking") as self.broadcast, \
                patch("frappe.utils.background_jobs.start_worker") as single, \
                patch("frappe.utils.background_jobs.start_worker_pool") as pool:
            worker.main(argv)
        preload.assert_called_once()
        return types.SimpleNamespace(start_worker=single, start_worker_pool=pool), modules

    def test_without_num_workers_it_is_the_native_single_worker(self):
        jobs, modules = self.start(["--queue", "short,default", "--preload", "pearnly_cowork"])
        jobs.start_worker.assert_called_once_with(queue="short,default", quiet=False, burst=False)
        jobs.start_worker_pool.assert_not_called()
        modules.assert_called_once_with(["pearnly_cowork"])

    def test_with_num_workers_it_is_the_native_pool(self):
        jobs, modules = self.start(["--queue", "long", "--num-workers", "2", "--burst"])
        jobs.start_worker_pool.assert_called_once_with(queue="long", num_workers=2, quiet=False, burst=True)
        jobs.start_worker.assert_not_called()
        modules.assert_called_once_with([])

    def test_only_forking_workers_use_broadcast_tracking(self):
        pool = ["--queue", "long", "--num-workers", "2"]
        for argv, nofork, used in ((["--queue", "short"], "", 1), (pool, "", 1), (pool, "1", 0)):
            with patch.dict(worker.os.environ, {"FRAPPE_BACKGROUND_WORKERS_NOFORK": nofork}):
                self.start(argv)
            self.assertEqual(self.broadcast.call_count, used, (argv, nofork))

    def test_broadcast_only_adds_one_word_to_the_native_tracking_command(self):
        # 升级 Frappe 后原生命令或内部名字变了，这里先红：核对后再决定还要不要这层覆盖
        from frappe.utils import redis_wrapper

        mixin = redis_wrapper._ClientTrackingMixin
        native, holder = mixin._enable_client_tracking, types.SimpleNamespace(_invalidator_id=7)
        plain, broadcast = MagicMock(), MagicMock()
        with patch.object(mixin, "_enable_client_tracking", native):
            worker.broadcast_tracking()
            mixin._enable_client_tracking(holder, broadcast)
        native(holder, plain)
        plain.send_command.assert_called_once_with("CLIENT", "TRACKING", "ON", "redirect", 7, "NOLOOP")
        broadcast.send_command.assert_called_once_with("CLIENT", "TRACKING", "ON", "redirect", 7, "NOLOOP", "BCAST")
        broadcast.read_response.assert_called_once_with()

    def test_the_threaded_ocr_queue_uses_the_relaying_worker_class(self):
        from frappe.utils import background_jobs
        from pearnly_core.execution.ocr_worker import OcrWorker

        native = background_jobs.FrappeWorkerNoFork
        for env, expected in (({"PEARNLY_OCR_THREADS": "8", "FRAPPE_BACKGROUND_WORKERS_NOFORK": "1"}, OcrWorker),
                              ({"PEARNLY_OCR_THREADS": "1", "FRAPPE_BACKGROUND_WORKERS_NOFORK": "1"}, native),
                              ({"PEARNLY_OCR_THREADS": "8"}, native)):
            with patch.object(background_jobs, "FrappeWorkerNoFork", native), patch.dict(worker.os.environ, env, clear=True):
                jobs, _ = self.start(["--queue", "ocr", "--num-workers", "4"])
                self.assertIs(background_jobs.FrappeWorkerNoFork, expected)
            jobs.start_worker_pool.assert_called_once_with(queue="ocr", num_workers=4, quiet=False, burst=False)
        self.assertIs(background_jobs.FrappeWorkerNoFork, native)


if __name__ == "__main__":
    unittest.main()
