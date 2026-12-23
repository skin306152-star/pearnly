"""生产起法的后台进程：任务跑得完、不在 Redis 留跟踪登记、别的进程改了缓存看得到新值（2026-12-24 登录慢）。

只在 dms-snapshot-lab.yml 里跑（真站点、真 Redis、镜像里的 Frappe）。命令不在这里另写一份：从 infrastructure/production/compose.yml
取每个 fork 型后台服务的 command，只加 ``--burst --quiet``（跑完队列就退出）。回归实验室的流程用 `bench worker` 起后台，走不到这层覆盖，
所以由这条检查守着。对照组用原生 `bench worker`：它必须留下登记，否则说明 Frappe / Redis 已经变了，这层覆盖该重新核对。
"""
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import threading
import time
import unittest
import uuid

import yaml

import frappe
from frappe.utils.background_jobs import get_queue

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker_tracking_jobs as jobs  # noqa: E402

lab = runpy.run_path(str(Path(__file__).with_name("test-dms-snapshot-store-native.py")))
COMPOSE = Path("/workspace/production-compose.yml")
MODULE = "pearnly_core.execution.worker"
NATIVE = ["bench", "worker", "--queue", "default"]
JOBS = 5


def fill(text):
    """compose 的 ``${NAME:-默认}`` 取默认值。"""
    return re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", str(text))


def production_commands():
    """{服务名: 命令}：经 worker.py 起、每个任务 fork 一个进程的后台服务（不 fork 的识别道除外），同一条命令只留一个。"""
    found = {}
    for name, service in yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"].items():
        command = [fill(part) for part in service.get("command") or []] if isinstance(service.get("command"), list) else []
        no_fork = str((service.get("environment") or {}).get("FRAPPE_BACKGROUND_WORKERS_NOFORK") or "") == "1"
        if MODULE in command and not no_fork and command not in found.values():
            found[name] = command
    return found


def queue_of(command):
    return command[command.index("--queue") + 1].split(",")


class WorkerTracking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # ERP 那条单独的道要先登记队列（同线上 configure-erp-runtime.py）
        runpy.run_path(str(Path(__file__).parent / "production/configure-erp-runtime.py"))["install"](
            lab["BENCH"] / "sites/common_site_config.json")
        lab["connect"]()
        for key in jobs.HOT:
            frappe.cache.set_value(key, key)
        jobs.touch()  # 本进程自己的登记先留好，后面的差值只来自后台进程

    @classmethod
    def tearDownClass(cls):
        for key in jobs.HOT:
            frappe.cache.delete_value(key)
        frappe.db.rollback()
        frappe.destroy()

    def items(self):
        return frappe.cache.info("stats")["tracking_total_items"]

    def enqueue(self, queue, method, **kwargs):
        # 任务函数按对象排（worker 从 PYTHONPATH 导入），不是产品代码
        job = frappe.enqueue(method, queue=queue, job_id="worker-tracking-" + uuid.uuid4().hex, timeout=60, **kwargs)
        self.addCleanup(job.delete)
        return job

    def run_worker(self, command, quiet=True):
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent), "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run([*command, "--burst", *(["--quiet"] if quiet else [])], cwd=lab["BENCH"], env=env,
                              capture_output=True, text=True, timeout=180)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-2000:])

    def finished(self, queue, job):
        job = get_queue(queue).fetch_job(job.id)
        self.assertEqual(job.get_status(refresh=True), "finished", job.exc_info)
        return job.return_value()

    def test_every_forking_production_worker_finishes_its_jobs_and_leaves_no_registrations(self):
        commands = production_commands()
        lanes = {queue for command in commands.values() for queue in queue_of(command)}
        self.assertEqual(lanes, {"short", "default", "long", "dms_sync", "erp_masters"}, commands)
        for name, command in commands.items():
            with self.subTest(service=name):
                queue, before = queue_of(command)[0], self.items()
                queued = [self.enqueue(queue, jobs.touch) for _ in range(JOBS)]
                self.run_worker(command)
                for job in queued:
                    self.assertEqual(self.finished(queue, job), list(jobs.HOT))
                self.assertEqual(self.items() - before, 0, "后台任务在 Redis 留下了跟踪登记")

    def test_the_native_worker_still_leaves_them_so_the_override_is_still_needed(self):
        before = self.items()
        queued = [self.enqueue("default", jobs.touch) for _ in range(JOBS)]
        self.run_worker(NATIVE)
        for job in queued:
            self.finished("default", job)
        self.assertGreaterEqual(self.items() - before, JOBS)

    def test_a_running_job_sees_what_another_process_writes(self):
        for name, command in production_commands().items():
            with self.subTest(service=name):
                queue, key, ready = queue_of(command)[0], "worker_tracking_" + uuid.uuid4().hex, uuid.uuid4().hex
                frappe.cache.set_value(key, "old")
                job = self.enqueue(queue, jobs.watch, key=key, ready=ready)
                worker = threading.Thread(target=self.run_worker, args=(command,))
                worker.start()
                try:
                    deadline = time.monotonic() + 90
                    while not frappe.cache.exists(ready) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(frappe.cache.exists(ready), "任务没跑起来")
                    frappe.cache.set_value(key, "new")
                finally:
                    worker.join()
                    frappe.cache.delete_value([key, ready])
                self.assertEqual(self.finished(queue, job), ["old", "new"], "任务里读到的一直是旧值")


if __name__ == "__main__":
    unittest.main(verbosity=2)
