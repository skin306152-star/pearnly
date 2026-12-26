"""登录里挪到响应之后做的事：零 IO。"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pearnly_core import identity
from pearnly_core.account import after_response


class AfterResponse(unittest.TestCase):
    def setUp(self):
        self.later, self.native = [], MagicMock()
        self.native.local = SimpleNamespace(site="a.test", request=SimpleNamespace(
            after_response=SimpleNamespace(add=self.later.append)))
        p = patch.object(after_response, "frappe", self.native)
        p.start()
        self.addCleanup(p.stop)
        p = patch("builtins.print")
        self.printed = p.start()
        self.addCleanup(p.stop)

    def line(self):
        return json.loads(self.printed.call_args.args[0])

    def test_it_runs_only_after_the_response(self):
        job = MagicMock()
        after_response.run("x", job)
        job.assert_not_called()
        self.later[0]()
        job.assert_called_once_with()
        self.assertEqual((self.line()["what"], self.line()["outcome"]), ("x", "done"))

    def test_without_a_request_it_runs_at_once(self):
        self.native.local = SimpleNamespace(site="a.test")
        job = MagicMock()
        after_response.run("x", job)
        job.assert_called_once_with()

    def test_a_failure_is_rolled_back_and_logged_without_its_text(self):
        after_response.run("x", MagicMock(side_effect=ConnectionError("refresh_token=secret")))
        self.later[0]()
        self.native.db.rollback.assert_called_once_with()
        logged = self.native.logger.return_value.warning.call_args.args[0]
        self.assertIn("ConnectionError", logged)
        self.assertNotIn("secret", logged + self.printed.call_args.args[0])

    def test_sign_in_builds_the_start_caches_after_the_response(self):
        # 只换这一个方法；Frappe 改了名字这里会先红（那时登录又会等它，或缓存不再建）
        self.assertTrue(callable(identity.LoginManager.setup_boot_cache))
        manager = object.__new__(identity.LoginManager)
        self.native.local.login_manager = manager
        with patch.object(identity, "frappe", self.native), \
                patch.object(identity.LoginManager, "setup_boot_cache") as native, \
                patch.object(identity.LoginManager, "login_as", lambda self, user: self.setup_boot_cache()):
            identity._login_as("a@example.test")
            native.assert_not_called()
            self.later[0]()
            native.assert_called_once_with()
        self.assertIs(self.native.local.login_manager, manager)


if __name__ == "__main__":
    unittest.main()
