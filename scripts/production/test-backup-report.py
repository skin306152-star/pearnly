"""`backup-report.py`：缺一天、传晚、少文件、改动记录断过都要说出来；没读到不说「按时」。不联网。"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("backup_report", Path(__file__).resolve().parent / "backup-report.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
NOW = dt.datetime(2026, 12, 27, 9, 0, tzinfo=module.BANGKOK)  # 周日
FILES = ("manifest.json", "SHA256SUMS", "secrets.tar.gz.enc", "db-_a.sql.gz", "files-a.tar.gz")


def healthy():
    rows = []
    for back in range(8):
        day = NOW.date() - dt.timedelta(days=back)
        at = dt.datetime.combine(day, dt.time(2, 5), module.BANGKOK)
        rows += [(f"daily/{day}/{name}", 1000, at) for name in FILES]
        if day.isoweekday() == 7:
            rows += [(f"weekly/{day}/{name}", 1000, at) for name in FILES]
    at = NOW - dt.timedelta(days=8)
    while at <= NOW:
        rows.append((f"binlog/x/{at.isoformat()}", 10, at))
        at += dt.timedelta(minutes=5)
    return rows


class BackupReport(unittest.TestCase):
    def todo(self, rows, now=NOW):
        return module.report(rows, now)[1]

    def test_a_week_on_time(self):
        table, todo = module.report(healthy(), NOW)
        self.assertEqual((todo, len(table)), ([], 9))

    def test_before_three_todays_copy_is_not_expected_yet(self):
        early = NOW.replace(hour=2, minute=0)
        rows = [row for row in healthy() if row[2] <= early]
        self.assertEqual(module.due_days(early, 7)[-1], dt.date(2026, 12, 26))
        self.assertEqual(self.todo(rows, early), [])

    def test_missing_late_and_incomplete_copies(self):
        rows = [row for row in healthy() if not row[0].startswith("daily/2026-12-22/") and row[0] != "daily/2026-12-23/manifest.json"]
        rows = [(name, 0 if name == "daily/2026-12-24/db-_a.sql.gz" else size, at + dt.timedelta(hours=2 if "daily/2026-12-25/" in name else 0))
                for name, size, at in rows]
        self.assertEqual(self.todo(rows), ["每日备份 2026-12-22：缺", "每日备份 2026-12-23：不完整：缺 manifest.json",
                                          "每日备份 2026-12-24：不完整：db-_a.sql.gz 是空的", "每日备份 2026-12-25：晚了（应在 03:00 前）"])

    def test_a_copy_that_is_suddenly_much_smaller_is_named(self):
        rows = [(name, 90000 if name.endswith("db-_a.sql.gz") and name.startswith("daily/") and "12-27" not in name else size, at)
                for name, size, at in healthy()]
        self.assertEqual(self.todo(rows), ["每日备份 2026-12-27：比前一天小 95%，主要是 db-_a.sql.gz 从 0.1 到 0.0 MB"])

    def test_change_records_that_stopped_in_the_middle_or_at_the_end(self):
        hole = NOW - dt.timedelta(days=2)
        rows = [row for row in healthy() if not (row[0].startswith("binlog/") and hole < row[2] < hole + dt.timedelta(minutes=40))]
        self.assertEqual(self.todo(rows), ["改动记录 12-25 09:00 到 12-25 09:40 没有新的一份"])
        rows = [row for row in healthy() if not row[0].startswith("binlog/") or row[2] < NOW - dt.timedelta(hours=1)]
        self.assertEqual(len(self.todo(rows)), 1)
        self.assertEqual(len(self.todo([row for row in healthy() if not row[0].startswith("binlog/")])), 1)

    def test_nothing_read_is_not_reported_as_on_time(self):
        for failure in (OSError("no gcloud"), module.subprocess.CalledProcessError(1, "gcloud")):
            with mock.patch.object(module, "listed", side_effect=failure), contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(module.main([]), 2)
            self.assertIn("没读到", out.getvalue())
        with tempfile.NamedTemporaryFile("w", suffix=".json") as handle:
            json.dump([], handle)
            handle.flush()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(module.main(["--from", handle.name]), 2)


if __name__ == "__main__":
    unittest.main()
