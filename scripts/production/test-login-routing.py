"""Routing contracts without a database or identity-provider dependency."""
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

frappe = types.ModuleType("frappe")
frappe._ = lambda text: text
frappe.conf = {"pearnly_product": "dms"}
# 租户站点登录后去第一个有权限的页面（09-24，fd7d1bc48）；挑页面归 `desk.navigation`，这里只给一个看得出产品的地址
navigation = types.ModuleType("pearnly_core.desk.navigation")
navigation.entry_route = lambda product: f"/desk/first-page-of-{product}"
modules = {"frappe": frappe, "pearnly_core": types.ModuleType("pearnly_core"),
           "pearnly_core.desk": types.ModuleType("pearnly_core.desk"), "pearnly_core.desk.navigation": navigation}
path = Path(__file__).resolve().parents[2] / "apps/pearnly_core/pearnly_core/workspace.py"
spec = importlib.util.spec_from_file_location("workspace", path)
workspace = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, modules):
    spec.loader.exec_module(workspace)


class Routing(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules, modules))
        frappe.conf["pearnly_product"] = "dms"

    def test_product_entry(self):
        for product in ("dms", "erp", "cowork"):
            frappe.conf["pearnly_product"] = product
            for path in (None, "", "/", "/login", "/desk", "/app/"):
                self.assertEqual(workspace.resolve_after_login(path), f"/desk/first-page-of-{product}")

    def test_deep_link(self):
        self.assertEqual(workspace.resolve_after_login("/pearnly-app/roster"), "/pearnly-app/roster")
        self.assertEqual(workspace.resolve_after_login("/desk/user/me"), "/desk/user/me")

    def test_no_external_redirect(self):
        for path in ("https://evil.invalid", "//evil.invalid", "/\\evil.invalid", "/x\n"):
            self.assertEqual(workspace.resolve_after_login(path), "/desk/first-page-of-dms")


if __name__ == "__main__":
    unittest.main()
