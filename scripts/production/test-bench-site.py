"""站点脚本的共用起步（`bench_site.py`）：先进 sites 再初始化；每个起站点的脚本都经它，或自己先换目录。
真容器里从别的目录执行每个脚本，在实验栈跑过（记录见 docs/work/2026-12-22-erp-own-records.md）。"""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_site  # noqa: E402

THROUGH_IT = ("cc-logs.py", "count-cowork-no-writer.py", "count-erp-queued-no-computer.py", "grant-all-records.py",
              "list-erp-mrerp-no-account-set.py", "list-erp-same-name-items.py",
              "purge-unused-ledger-companies.py", "requeue-erp-masters.py")


class Start(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.chdir, os.getcwd())

    def start(self, folder, **kwargs):
        seen = []
        frappe = types.SimpleNamespace(init=lambda site, sites_path: seen.append(("init", site, sites_path, os.getcwd())),
                                       connect=lambda: seen.append(("connect", os.getcwd())))
        with mock.patch.dict(sys.modules, {"frappe": frappe}):
            self.assertIs(bench_site.start("a.site", folder, **kwargs), frappe)
        return seen

    def test_it_is_in_sites_before_the_framework_starts(self):
        with tempfile.TemporaryDirectory() as folder:
            sites = os.path.realpath(folder)
            self.assertEqual(self.start(sites), [("init", "a.site", sites, sites), ("connect", sites)])
            os.chdir(os.path.dirname(sites))
            self.assertEqual(self.start(os.path.basename(sites), connect=False), [("init", "a.site", sites, sites)])  # 给相对路径也行
            os.chdir("/")

    def test_every_site_script_enters_sites_first(self):
        for path in sorted(HERE.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            if path.name.startswith("test-") or path.name == "bench_site.py" or "frappe.init(" not in text:
                continue
            self.assertIn("os.chdir(", text.split("frappe.init(", 1)[0], f"{path.name}：起站点前没进 sites，用 bench_site.start")
        for name in THROUGH_IT:
            text = (HERE / name).read_text(encoding="utf-8")
            self.assertEqual((text.count("bench_site.start("), text.count("frappe.init(")), (1, 0), name)


if __name__ == "__main__":
    unittest.main()
