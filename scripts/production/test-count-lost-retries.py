"""`count-lost-retries.py`：条件与迁移补丁同一条（用 sqlite 真跑那句 SQL）、会话只读、读不成要说出来；deploy.sh 只报告不拦。"""
import contextlib
import importlib.util
import io
import re
import sqlite3
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("count_lost_retries", HERE / "count-lost-retries.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Count(unittest.TestCase):
    def test_only_leased_pinned_jobs_that_lost_their_reason_are_counted(self):
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE `tabPearnly CC Job` (status, reason, route_device, fence)")
        db.executemany("INSERT INTO `tabPearnly CC Job` VALUES (?, ?, ?, ?)", [
            ("queued", "", "PC", 1), ("queued", None, "PC", 3),                    # 人点了重试
            ("manual", "cc_desktop.actor_not_allowed", "PC", 1),                   # 重试后派不出去
            ("queued", "", "PC", 0), ("queued", "", None, 2), ("queued", "", "", 2),  # 只钉着没领走过；没钉
            ("queued", "cc_desktop.result_unknown", "PC", 1), ("manual", "cc_desktop.result_unknown", "PC", 1),  # 原因还在
            ("queued", "ACCOUNT_BUSY_LOCKED", "PC", 1), ("manual", "[FIELD_TOO_LONG]", None, 1),  # 没写进去
            ("leased", "", "PC", 2), ("success", "", "PC", 1), ("cancelled", "", "PC", 1)])
        self.assertEqual(db.execute(module.SQL).fetchone(), (2, 1))

    def test_the_condition_is_the_one_of_the_patch(self):
        patch = (HERE.parents[1] / "apps/pearnly_core/pearnly_core/patches/v0_0_13_lost_jobs_keep_reason.py").read_text(encoding="utf-8")
        jobs = (HERE.parents[1] / "apps/pearnly_core/pearnly_core/cc_desktop/jobs.py").read_text(encoding="utf-8")
        outdated = re.search(r'^OUTDATED = "(.+)"', jobs, re.M).group(1)
        self.assertIn('REFUSED = (jobs.OUTDATED, "cc_desktop.actor_not_allowed")', patch)
        self.assertIn(f"('{outdated}', 'cc_desktop.actor_not_allowed')", module.SQL)

    def test_it_only_reads(self):
        self.assertIn("SET SESSION TRANSACTION READ ONLY", module.READER)
        self.assertNotRegex(module.READER + module.SQL, r"(?i)\b(update|insert|delete)\b|commit\(|set_value")

    def run_main(self, **result):
        out = io.StringIO()
        with mock.patch.object(module.subprocess, "run", lambda *a, **k: types.SimpleNamespace(**result)), contextlib.redirect_stdout(out):
            self.assertEqual(module.main(["web"]), 0)
        return out.getvalue().strip()

    def test_a_container_that_cannot_be_read_says_so(self):
        self.assertEqual(self.run_main(returncode=0, stdout="noise\n__LOST a.site 0 0\n"), "__LOST a.site 0 0")
        self.assertEqual(self.run_main(returncode=1, stdout=""), "__LOST web 出错 没读到")


if __name__ == "__main__":
    unittest.main()
