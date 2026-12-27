"""远程控制中转的计量与月度上限（infrastructure/remote-relay/meter.py）：重启不丢数、跨月归零、软硬两道线。"""
import hashlib
import hmac
import importlib.util
import pathlib
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

PATH = pathlib.Path(__file__).resolve().parents[1] / "infrastructure/remote-relay/meter.py"
spec = importlib.util.spec_from_file_location("remote_relay_meter", PATH)
meter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(meter)
GB = meter.GB


class Metering(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path, self.month = pathlib.Path(folder.name) / "usage.json", "2026-12"

    def make(self):
        return meter.Meter(self.path, 7, 9, month=lambda: self.month)

    def test_restarts_of_the_relay_or_the_meter_lose_nothing(self):
        first = self.make()
        first.seen(2 * GB)
        first.seen(3 * GB)
        first.seen(GB)  # 中转重启过，计数从 0 重来
        self.assertEqual(first.state()["sent_gb"], 4)
        again = self.make()
        again.seen(GB)
        self.assertEqual(again.state()["sent_gb"], 5)

    def test_soft_line_closes_hard_line_stops_and_a_new_month_reopens(self):
        made = self.make()
        made.seen(7 * GB)
        self.assertEqual((made.state()["open"], made.may_run()), (False, True))
        made.seen(9 * GB)
        self.assertFalse(made.may_run())
        self.month = "2027-01"
        self.assertEqual((made.state()["open"], made.may_run(), made.state()["sent_gb"]), (True, True, 0))

    def test_a_broken_record_stops_it_instead_of_starting_from_zero(self):
        self.path.write_text("{")
        with self.assertRaises(ValueError):
            self.make()


class Passes(unittest.TestCase):
    """站点签的通行证（pearnly_core/remote/rules.py）中转这边认；过期、改过、别的钥匙签的、总钥匙本身都不认。"""

    def test_the_site_signs_what_the_relay_accepts(self):
        path = PATH.parents[2] / "apps/pearnly_core/pearnly_core/remote/rules.py"
        spec = importlib.util.spec_from_file_location("remote_rules", path)
        rules = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rules)
        now, master = datetime(2026, 12, 27, 9, 0), "m" * 32
        made = rules.relay_pass(master, "site\nuser\nsession", now)
        at = now.replace(tzinfo=timezone.utc).timestamp()
        good = lambda value, seconds=0, key=master: meter.pass_ok(key, value, now=lambda: at + seconds)
        self.assertTrue(good(made) and good(made, rules.RELAY_PASS_SECONDS - 1))
        self.assertFalse(good(made, rules.RELAY_PASS_SECONDS))
        self.assertFalse(good(made, key="x" * 32))
        kind, until, who, sign = made.split(".")
        for bad in (master, "", None, made[:-1], f"{kind}.{int(until) + 9999}.{who}.{sign}", f"{kind}.{until}.{'0' * 16}.{sign}", f"p1.\u0661.{who}.{sign}", "é.é.é.é", "p1.1.a.é"):
            self.assertFalse(good(bad), bad)
        self.assertNotIn("user", made)
        self.assertEqual(rules.relay_pass("", "x", now), "")

    def test_a_phone_sends_it_in_the_address_and_a_computer_in_the_header(self):
        self.assertEqual(meter.shown_pass({"X-Forwarded-Uri": "/relay?token=p1.a.b.c"}), "p1.a.b.c")
        self.assertEqual(meter.shown_pass({"Authorization": "Bearer p1.a.b.c"}), "p1.a.b.c")
        self.assertEqual(meter.shown_pass({}), "")

    def test_the_proxy_asks_with_the_original_query_attached(self):
        # 12-27 上线时撞见：Caddy 的 forward_auth 把 ?token= 接在 /allow 后面，按整个地址比就把对的也拒了
        server = ThreadingHTTPServer(("127.0.0.1", 0), meter.handler("m" * 32, lambda: {}))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        until = int(time.time()) + 60
        body = f"p1.{until}.abc"
        good = body + "." + hmac.new(b"m" * 32, body.encode(), hashlib.sha256).hexdigest()

        def ask(path, headers):
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", headers=headers)
            try:
                return urllib.request.urlopen(request, timeout=5).status
            except urllib.error.HTTPError as error:
                return error.code

        self.assertEqual(ask(f"/allow?token={good}", {"X-Forwarded-Uri": f"/relay?token={good}"}), 200)
        self.assertEqual(ask("/allow", {"Authorization": f"Bearer {good}"}), 200)
        self.assertEqual(ask("/allow?token=x", {"X-Forwarded-Uri": "/relay?token=x"}), 401)
        self.assertEqual(ask("/allow", {"Authorization": "Bearer " + "m" * 32}), 401)
        self.assertEqual(ask("/usage", {"Authorization": "Bearer " + good}), 401)
        self.assertEqual(ask("/usage", {"Authorization": "Bearer " + "m" * 32}), 200)


if __name__ == "__main__":
    unittest.main()
