"""手机盘点页的票据（限制整改 M39，12-22）：在用就续期，停下 30 分钟才失效；从打开算起最长一个工作日；解绑、停用立刻失效。不连库，要 Frappe（生产镜像里跑）。"""
import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]

from pearnly_erp_portal.inventory import line_mobile as page  # noqa: E402


class Store:
    def __init__(self, clock):
        self.clock, self.rows = clock, {}

    def set_value(self, key, value, expires_in_sec=None):
        self.rows[key] = (dict(value), self.clock() + expires_in_sec)

    def get_value(self, key):
        value, until = self.rows.get(key, (None, 0))
        return value if until > self.clock() else None


class Ticket(unittest.TestCase):
    def setUp(self):
        self.now, self.bound = 1_000_000, "staff@example.com"
        store = Store(lambda: self.now)
        for patcher in (mock.patch.object(page.pearnly_state, "store", return_value=store),
                        mock.patch.object(page.time, "time", side_effect=lambda: self.now),
                        mock.patch.object(page, "binding_user", side_effect=lambda _line: self.bound),
                        mock.patch.object(page, "_", side_effect=lambda text: text),
                        mock.patch.object(page.frappe, "throw", side_effect=lambda text, kind: (_ for _ in ()).throw(kind(text))),
                        mock.patch.object(page.frappe, "db", mock.Mock(exists=lambda *_a, **_k: True), create=True),
                        mock.patch.object(page.frappe, "session", mock.Mock(user="staff@example.com"), create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ticket = page.issue("U1", "staff@example.com")

    def used_after(self, seconds):
        self.now += seconds
        return page.as_ticket_user(self.ticket)

    def test_a_ticket_in_use_outlives_thirty_minutes(self):
        for _ in range(8):
            self.assertEqual(self.used_after(25 * 60), "staff@example.com")

    def test_thirty_idle_minutes_end_it(self):
        with self.assertRaises(page.frappe.AuthenticationError):
            self.used_after(30 * 60 + 1)

    def test_a_working_day_is_the_longest(self):
        with self.assertRaises(page.frappe.AuthenticationError):
            for _ in range(40):
                self.used_after(20 * 60)
        self.assertLessEqual(self.now - 1_000_000, page.LIFE_SECONDS + 20 * 60)

    def test_unbinding_ends_it_at_once(self):
        self.assertEqual(self.used_after(60), "staff@example.com")
        self.bound = ""
        with self.assertRaises(page.frappe.PermissionError):
            self.used_after(60)

    def auth(self, verify):
        with mock.patch.object(page.line, "verify_id_token", side_effect=verify):
            return page.api_line_stocktake_auth(id_token="token")

    def test_an_expired_line_sign_in_is_not_an_unbound_account(self):
        """D-65：令牌过期以前也回「未绑定」，页面因此不知道该重新登录。"""
        with self.assertRaises(page.frappe.AuthenticationError):
            self.auth(lambda _token: None)
        self.bound = ""
        with self.assertRaises(page.frappe.PermissionError):
            self.auth(lambda _token: {"sub": "U1"})

    def test_line_being_down_is_neither(self):
        def down(_token):
            raise page.line.LineUnreachable("HTTP 500")

        with self.assertRaises(page.Unreachable) as raised:
            self.auth(down)
        self.assertEqual(raised.exception.http_status_code, 503)

    def test_a_valid_sign_in_gets_a_ticket(self):
        got = self.auth(lambda _token: {"sub": "U1"})
        self.assertEqual(page.resolve(got["ticket"])["user"], "staff@example.com")


if __name__ == "__main__":
    unittest.main()
