"""推往 MR.ERP 没写进去之后自动再试（12-26）：哪种错误再试、哪种等账号、哪种交给人；导入请求发出过的一律结果不明、绝不再试。

最要紧的一条按「每一个请求处都断一次」核：假 MR.ERP 站点上把一次导入的第 1、2……N 个请求分别弄断，断在单据导入请求之前的才带 ``again``，
从那个请求起（含它自己）都是结果不明、不带。不连真实系统、不碰数据库；要生产镜像的依赖（requests / openpyxl），在候选检查里跑。
"""
import contextlib
import pathlib
import socket
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
try:
    import requests
    import test_cowork_mrerp_push as fake
    from pearnly_core.cc_desktop.wire import ack_rules
    from pearnly_core.mrerp import account as mrerp_account, kick_mark, session_cache
    from pearnly_core.mrerp.push import again, execute, failure, models, receipt, stock, stock_form
    from pearnly_core.mrerp.session import SessionError
    from pearnly_core.session_lock import SessionLockUnavailable
except ImportError as exc:
    raise unittest.SkipTest(f"needs the Frappe bench environment: {exc}")

SECRETS, TARGET = {"username": "u", "password": "fakepw"}, {"account_set": "15:1"}


class Cut(fake.FakeMrErp):
    """第 ``at`` 个请求断线；``how`` 换成别的（503、超时）。"""

    def __init__(self, at=0, how=None, **kw):
        super().__init__(**kw)
        self.at, self.how, self.seen, self.imports = at, how or requests.ConnectionError("reset"), 0, 0

    def __call__(self, session, method, url, **kwargs):
        self.seen += 1
        module = url.replace(fake.BASE, "").strip("/").split("/")[0]
        if url.endswith("/component/importpc.php") and module in fake.LISTING:
            self.imports += 1
        if self.seen == self.at:
            if isinstance(self.how, Exception):
                raise self.how
            return fake.response(url, "busy", self.how)
        return super().__call__(session, method, url, **kwargs)


@contextlib.contextmanager
def net(site, lock=None, marked=False):
    def send(session, method, url, **kwargs):
        r = site(session, method, url, **kwargs)
        for hook in session.hooks["response"]:
            hook(r)
        return r

    @contextlib.contextmanager
    def locked(*args, **kwargs):
        if lock:
            raise lock
        yield True

    with patch.object(requests.Session, "request", autospec=True, side_effect=send), \
            patch.object(socket, "getaddrinfo", return_value=fake.PUBLIC), patch.object(mrerp_account, "account_lock", locked), \
            patch.object(kick_mark, "state", lambda account: {"at": "x"} if marked else None), \
            patch.object(kick_mark, "mark", lambda account: None), patch.object(session_cache, "get", lambda key: ""), \
            patch.object(session_cache, "put", lambda *a: None), patch.object(session_cache, "drop", lambda *a: None):
        yield site


def invoice():
    return execute.execute({"histories": [fake.purchase()], "mappings": {"_own_tax_id": fake.OWN, "_mrerp_defaults": dict(fake.CHOSEN)}},
                           TARGET, SECRETS, fake.BASE, fake.TODAY)


def money():
    return receipt.execute({"number": "C1", "date": "2026-09-26", "money": {"kind": "cash", "amount": "1.00"}, "bills": [],
                            "notes": ["", "", "C1"], "defaults": {}}, TARGET, SECRETS, fake.BASE)


def goods():
    return stock.execute({"kind": "in", "number": "S1", "date": "2026-09-26", "lines": [], "defaults": {}}, TARGET, SECRETS, fake.BASE)


def moved():
    with patch.object(stock_form, "check", lambda entry: ""):
        return stock_form.execute({"kind": stock_form.TRANSFER, "number": "T1", "date": "2026-09-26", "lines": [], "defaults": {}},
                                  TARGET, SECRETS, fake.BASE, fake.TODAY)


WRITERS = {"invoice": invoice, "receipt": money, "stock": goods, "stock_form": moved}


class EveryRequest(unittest.TestCase):
    def test_only_a_break_before_the_import_request_is_tried_again(self):
        with net(Cut()) as whole:
            self.assertEqual(invoice()["status"], "success")
        kinds = []
        for at in range(1, whole.seen + 1):
            for how in (requests.ConnectionError("reset"), requests.ReadTimeout("slow"), 503):
                with self.subTest(at=at, how=str(how)), net(Cut(at, how)) as site:
                    out = invoice()
                    kinds.append(out["status"])
                    if site.imports:  # 单据导入请求发出过（断的就是它，或在它之后）
                        self.assertEqual((out["status"], out.get("again")), ("unknown", None))
                    else:
                        self.assertEqual((out["status"], out.get("again")), ("failed", again.RETRY))
        self.assertGreater(kinds.count("unknown"), 0)
        self.assertGreater(kinds.count("failed"), 0)


class Kinds(unittest.TestCase):
    def test_the_four_writers_agree(self):
        for name, run in WRITERS.items():
            for label, site, options, code, kind in (
                    ("unreachable", Cut(1), {}, "ERR_TECHNICAL", again.RETRY),
                    ("server error", Cut(3, 503), {}, "ERR_TECHNICAL", again.RETRY),
                    ("wrong password", Cut(password="other"), {}, "ERR_AUTH", None),
                    ("account busy", Cut(), {"lock": SessionLockUnavailable("waited")}, "ERR_SESSION_LOCK", again.WAIT),
                    ("signed in elsewhere", Cut(), {"marked": True}, "ERR_MRERP_ACCOUNT_IN_USE", None)):
                with self.subTest(writer=name, case=label), net(site, **options):
                    out = run()
                    self.assertEqual((out["status"], out.get("again")), ("failed", kind))
                    self.assertTrue(out["reason"].startswith(code + ":"), out["reason"])
                    self.assertEqual(out["reason"].count(code), 1)

    def test_refused_uploads_and_wrong_addresses_go_to_a_person(self):
        with net(Cut(upload_error="ผิดพลาด")):
            self.assertNotIn("again", invoice())
        for error in (requests.exceptions.InvalidURL("x"), requests.TooManyRedirects("x")):
            with self.subTest(error=type(error).__name__), net(Cut(1, error)):
                self.assertNotIn("again", invoice())
        with net(Cut()), patch.object(socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]):
            self.assertNotIn("again", invoice())
        with net(Cut()), patch.object(socket, "getaddrinfo", side_effect=OSError("no name")):
            self.assertEqual(invoice().get("again"), again.RETRY)

    def test_once_sent_no_error_is_ever_tried_again(self):
        errors = [SessionError("ERR_TECHNICAL", "x", temporary=True), SessionLockUnavailable("x"), ValueError("x"),
                  *(kind("x") for kind in (models.MRERPTechnicalError, models.MRERPAuthError, models.MRERPBusinessError))]
        for error in errors:
            error.temporary = True
            with self.subTest(error=type(error).__name__):
                out = failure.outcome(error, sent=True)
                self.assertEqual((out["status"], out.get("again")), ("unknown", None))
                self.assertEqual(again.stage(out), "needs_review")


class Rule(unittest.TestCase):
    def test_three_attempts_one_and_five_minutes_apart(self):
        lost, busy = {"status": "failed", "again": again.RETRY}, {"status": "failed", "again": again.WAIT}
        attempt, states = 1, []
        for _ in range(3):
            step = ack_rules.acknowledgement(branch="legacy", attempt=attempt, success=False, outcome=again.stage(lost), error="ERR_TECHNICAL: x")
            states.append(step.status)
            attempt = step.attempt
        self.assertEqual(states, ["pending", "pending", "manual"])
        step = ack_rules.acknowledgement(branch="legacy", attempt=1, success=False, outcome=again.stage(busy), error="ERR_SESSION_LOCK: x")
        self.assertEqual((step.status, step.attempt), ("pending", 1))  # 等账号不计次
        now = datetime(2026, 12, 26, 12)
        for number, seconds in ((1, 0), (2, 60), (3, 300)):
            self.assertEqual(again.delay(number), seconds)
            self.assertTrue(again.due(number, now - timedelta(seconds=seconds), now))
            if seconds:
                self.assertFalse(again.due(number, now - timedelta(seconds=seconds - 1), now))
        self.assertTrue(again.due(3, None, now))

    def test_waiting_for_the_account_is_shorter_than_the_lease(self):
        from pearnly_core.mrerp.push import transport

        self.assertLess(transport.LOCK_WAIT_SECONDS, ack_rules.LEASE_SECONDS)


if __name__ == "__main__":
    unittest.main()
