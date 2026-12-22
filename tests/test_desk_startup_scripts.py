"""`public/desk/errors.js` 按各自定义的名字判断 Frappe 的启动脚本到没到；名字要是在锁定的 Frappe 里不存在，每次打开页面都会白白
重新载入两次。这里在镜像里核：六个 bundle 都在 Desk 的加载清单里，编译好的文件里确实定义了那个名字。

Run in the candidate image. No Site or network.
"""
import re
import unittest
from pathlib import Path

import frappe.hooks

ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(frappe.__file__).parent / "public" / "dist" / "js"
DEFINED = {"libs.bundle": r"window\.jQuery\s*=", "desk.bundle": r"frappe\.provide\s*=", "list.bundle": r"frappe\.views\.BaseList\s*=",
           "form.bundle": r"frappe\.ui\.form\.Form\s*=", "controls.bundle": r"frappe\.ui\.form\.Control\s*=",
           "report.bundle": r"frappe\.views\.ReportView\s*="}


class DeskStartupScripts(unittest.TestCase):
    def test_every_checked_name_is_defined_by_its_bundle(self):
        source = (ROOT / "apps/pearnly_core/pearnly_core/public/desk/errors.js").read_text()
        self.assertEqual(re.findall(r'"(\w+\.bundle)": \(\) =>', source), list(DEFINED))
        for name, pattern in DEFINED.items():
            with self.subTest(name=name):
                self.assertIn(name + ".js", frappe.hooks.app_include_js)
                built = [path for path in ASSETS.glob(name + ".*.js")]
                self.assertEqual(len(built), 1, built)
                self.assertRegex(built[0].read_text(), pattern)


if __name__ == "__main__":
    unittest.main()
