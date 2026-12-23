"""开户改首页的次序（``provisioning.leave_setup_wizard`` / ``finalize_site``）：先改好再有后台任务，缓存里就不会留旧值（2026-12-24）。

只在 dms-snapshot-lab.yml 里跑（真库、真 Redis、真后台进程）。任务先开事务读一次库（MariaDB 可重复读：之后一直是这份快照），
收尾提交并清完缓存时才让它读默认值、写回缓存——次序由信号排死，不靠碰运气。两种次序都跑：先改首页再有任务（现在的开户）；
任务先开跑、收尾才改（以前的次序，作对照：旧值确实会留在缓存里，次序不能改回去）。
"""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
import uuid

import frappe
from frappe.utils.background_jobs import get_queue

sys.path.insert(0, str(Path(__file__).resolve().parent))
import worker_tracking_jobs as jobs  # noqa: E402

lab = runpy.run_path(str(Path(__file__).with_name("test-dms-snapshot-store-native.py")))
WORKER = ["env/bin/python", "-m", "pearnly_core.execution.worker", "--queue", "default", "--burst", "--quiet"]


def stored_home():
    return frappe.db.sql("select defvalue from tabDefaultValue where parent='__default' and defkey='desktop:home_page'")[0][0]


class FinalizeSite(unittest.TestCase):
    def setUp(self):
        lab["connect"]()
        self.addCleanup(frappe.destroy)
        frappe.db.set_default("desktop:home_page", "setup-wizard")
        frappe.db.commit()
        frappe.clear_cache()

    def finalize_while_a_job_holds_its_snapshot(self):
        """任务拿好快照 → 收尾 → 收尾清完缓存那一刻任务读默认值并写回。回：任务看到的值、收尾的结果、缓存里最后的值。"""
        from pearnly_core import provisioning

        ready, go = "finalize_ready_" + uuid.uuid4().hex, "finalize_go_" + uuid.uuid4().hex
        job = frappe.enqueue(jobs.refill_defaults_from_an_old_snapshot, queue="default", job_id=ready, timeout=60,
                             ready=ready, go=go)
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent), "PYTHONDONTWRITEBYTECODE": "1"}
        worker = threading.Thread(target=subprocess.run, args=(WORKER,), kwargs={"cwd": lab["BENCH"], "env": env, "timeout": 120})
        worker.start()
        self.addCleanup(worker.join)
        deadline = time.monotonic() + 60
        while not frappe.cache.exists(ready):
            self.assertLess(time.monotonic(), deadline, "任务没跑起来")
            time.sleep(0.02)
        clear = frappe.clear_cache

        def clear_then_let_the_job_read(*args, **kwargs):
            clear(*args, **kwargs)
            if sys._getframe(1).f_code.co_name != "finalize_site":   # 只在收尾提交后自己清的那一次放行，之前框架顺带清的不算
                return
            frappe.cache.set_value(go, 1)
            until = time.monotonic() + 10
            while get_queue("default").fetch_job(job.id).get_status(refresh=True) == "started" and time.monotonic() < until:
                time.sleep(0.01)

        with patch.object(frappe, "clear_cache", clear_then_let_the_job_read):
            result = provisioning.finalize_site()
        worker.join()
        seen = get_queue("default").fetch_job(job.id).return_value()
        frappe.destroy()
        lab["connect"]()
        return seen, result["home_page"], frappe.db.get_default("desktop:home_page")

    def test_leaving_the_wizard_before_any_job_keeps_the_cache_right(self):
        from pearnly_core import provisioning

        provisioning.leave_setup_wizard()
        self.assertEqual(self.finalize_while_a_job_holds_its_snapshot(), ("desktop",) * 3)

    def test_the_old_order_leaves_the_wizard_in_the_cache_but_does_not_fail_the_step(self):
        seen, result, cached = self.finalize_while_a_job_holds_its_snapshot()
        self.assertEqual((seen, cached), ("setup-wizard", "setup-wizard"), "没撞上，这条对照不说明问题")
        self.assertEqual((result, stored_home()), ("desktop", "desktop"))   # 核对读数据库，不把别人写回的缓存当成没做好
        frappe.clear_cache()

    def test_it_still_fails_when_the_database_does_not_hold_the_new_value(self):
        from pearnly_core import provisioning

        with patch.object(frappe.db, "set_default"):
            with self.assertRaises(frappe.ValidationError):
                provisioning.finalize_site()


if __name__ == "__main__":
    unittest.main(verbosity=2)
