"""DMS 扫描页的身份证照片只留 7 天（用户 12-26）：每 5 分钟清，不靠有人上传；一轮有上限，排在后面的也删得到。真目录、真文件。"""
import ast
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
DMS = ROOT / "apps/pearnly_dms/pearnly_dms"
DAY = 86400


def load():
    cards = types.ModuleType("pearnly_dms.line.cards")
    line = types.ModuleType("pearnly_dms.line")
    line.cards = cards
    with mock.patch.dict(sys.modules, {"frappe": types.ModuleType("frappe"), "pearnly_dms": types.ModuleType("pearnly_dms"),
                                       "pearnly_dms.line": line, "pearnly_dms.line.cards": cards}):
        module = types.ModuleType("scan")
        sys.modules["scan"] = module
        exec(compile((DMS / "intake/scan.py").read_text(encoding="utf-8"), "scan.py", "exec"), module.__dict__)
    return module


class Purge(unittest.TestCase):
    def setUp(self):
        self.scan = load()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.photos = self.root / "dms-id-scan"
        self.photos.mkdir()
        self.enterContext(mock.patch.object(self.scan, "_directory", lambda: self.photos))

    def photo(self, name, days, where=None):
        path = (where or self.photos) / name
        path.write_bytes(b"\xff\xd8\xff")
        os.utime(path, (time.time() - days * DAY,) * 2)
        return path

    def left(self):
        return sorted(path.name for path in self.photos.iterdir())

    def test_only_photos_past_seven_days_go_and_only_in_this_folder(self):
        self.photo("old", 7.01)
        self.photo("young", 6.99)
        self.photo("now", 0)
        beside = self.photo("other-file", 30, self.root)
        (self.photos / "folder").mkdir()
        os.utime(self.photos / "folder", (0, 0))
        (self.photos / "link").symlink_to(beside)
        self.assertEqual(self.scan.purge_expired(), 1)
        self.assertEqual(self.left(), ["folder", "link", "now", "young"])
        self.assertTrue(beside.exists())
        self.assertEqual(self.scan.purge_expired(), 0)

    def test_expired_ones_behind_hundreds_of_young_ones_are_reached(self):
        for index in range(450):
            self.photo(f"young{index:03}", 1)
        self.photo("zz-old", 8)
        # 目录给出的次序由文件系统定：固定成过期的排在最后
        entries = sorted(os.scandir(self.photos), key=lambda entry: entry.name)
        listing = mock.MagicMock()
        listing.__iter__.return_value = iter(entries)
        with mock.patch.object(self.scan.os, "scandir", return_value=listing):
            self.assertEqual(self.scan.purge_expired(), 1)
        self.assertEqual(len(self.left()), 450)

    def test_a_round_is_bounded_and_the_next_one_goes_on(self):
        for index in range(450):
            self.photo(f"old{index}", 10)
        self.assertEqual([self.scan.purge_expired() for _round in range(4)], [200, 200, 50, 0])
        self.assertEqual(self.left(), [])

    def test_one_that_cannot_be_deleted_does_not_hold_up_the_rest(self):
        for index in range(210):
            self.photo(f"stuck{index}", 10)
        self.photo("fine", 10)
        unlink = os.unlink

        def refuse(path):
            if "stuck" in path:
                raise PermissionError(path)
            unlink(path)

        with mock.patch.object(self.scan.os, "unlink", refuse):
            self.assertEqual(self.scan.purge_expired(), 1)
        self.assertFalse((self.photos / "fine").exists())
        self.assertEqual(self.scan.purge_expired(), 200)

    def test_a_site_that_never_used_the_scan_page(self):
        self.photos.rmdir()
        self.assertEqual(self.scan.purge_expired(), 0)


class Wiring(unittest.TestCase):
    def test_the_five_minute_job_runs_it_and_uploads_do_not(self):
        tree = ast.parse((DMS / "hooks.py").read_text(encoding="utf-8"))
        cron = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                    and getattr(node.targets[0], "id", "") == "scheduler_events")
        jobs = {key.value: [getattr(item, "value", None) for item in value.elts]
                for key, value in zip(cron.values[0].keys, cron.values[0].values)}
        self.assertIn("pearnly_dms.intake.scan.purge_expired", jobs["*/5 * * * *"])
        self.assertEqual((DMS / "intake/scan.py").read_text(encoding="utf-8").count("purge_expired"), 2)


if __name__ == "__main__":
    unittest.main()
