#!/usr/bin/env python3
"""开户次序（离线，读源码）：首页在 new_site 里就从设置向导改掉，早于任何会排后台任务的步骤；收尾早于建用户。

次序反了，先开跑的后台任务会把旧首页写回缓存（docs/work/2026-12-24-login-speed.md，行为由 scripts/test-finalize-site-native.py 测）。
"""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


def calls(node):
    return [getattr(call.func, "id", getattr(call.func, "attr", "")) for call in ast.walk(node) if isinstance(call, ast.Call)]


class OpeningOrder(unittest.TestCase):
    def test_new_site_leaves_the_wizard_before_anything_else(self):
        tree = ast.parse((ROOT / "infrastructure/production/site-step.py").read_text(encoding="utf-8"))
        branch = next(node for node in ast.walk(tree) if isinstance(node, ast.If) and ast.unparse(node.test) == "action == 'new_site'")
        first = next(statement for statement in branch.body if not isinstance(statement, ast.ImportFrom))
        self.assertEqual(calls(first), ["leave_setup_wizard"])

    def test_the_site_is_finalized_before_the_first_user_is_created(self):
        text = (ROOT / "apps/pearnly_control/pearnly_control/provisioning.py").read_text(encoding="utf-8")
        steps = [text.index(f'"action": "{name}", "status": "pending"') for name in ("new_site", "install_app", "finalize_site", "bind_user")]
        self.assertEqual(steps, sorted(steps))

    def test_the_regression_lab_opens_sites_in_the_same_order(self):
        users = (ROOT / "scripts/regression/lab_users.py").read_text(encoding="utf-8")
        self.assertLess(users.index("provisioning.finalize_site()"), users.index('"doctype": "User"'))
        opened = (ROOT / "scripts/regression/lab_init.py").read_text(encoding="utf-8")
        self.assertLess(opened.index("leave_setup_wizard()"), opened.index('"install-app"'))


if __name__ == "__main__":
    unittest.main()
