"""MR.ERP 结果不明的单系统自己先按单号去找（A15 丙案前三步，12-28）：几点看、看到什么算什么。不连网、不连 Redis。

    python3 tests/test_mrerp_recheck.py
"""
import contextlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
try:
    import requests  # noqa: F401
except ModuleNotFoundError:
    sys.modules["requests"] = types.ModuleType("requests")
try:
    from pearnly_core import session_lock
except ModuleNotFoundError:
    session_lock = types.ModuleType("pearnly_core.session_lock")
    session_lock.SessionLockUnavailable = type("SessionLockUnavailable", (RuntimeError,), {})
    session_lock.account_lock = None
    sys.modules["pearnly_core.session_lock"] = session_lock

from pearnly_core.mrerp import account, session_cache  # noqa: E402
from pearnly_core.mrerp.push import recheck as R  # noqa: E402
from pearnly_core.mrerp.session import SessionError, lock_key  # noqa: E402

LEASE = {"system_url": "http://mrerp", "username": "u", "password": "p"}
SENT = R.sent_of("aptran", 67, "IV-9", "107.00")


class Store(dict):
    def set(self, name, value, ex=None, nx=False):
        if nx and name in self:
            return
        self[name] = value
        self.ttl = ex

    def delete(self, name):
        self.pop(name, None)


def row(docno, amount, day="01/01/2569"):
    return f"<p><span>{docno}</span><span>{day}</span><span>ABC</span><span>{amount}</span></p>"


class When(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.enterContext(mock.patch.object(session_cache, "_store", lambda: self.store))
        self.name = R.key("s1", "Purchase Document", "P1")

    def test_it_looks_three_times_and_then_leaves_it_to_a_person(self):
        self.assertTrue(R.note(self.name, {"status": "unknown", "recheck": SENT}, now=1000, book="B"))
        for at, state in ((1060, R.ABSENT), (1360, R.UNREADABLE), (2260, R.ABSENT)):
            self.assertIsNone(R.due(self.name, now=at - 1), at)
            entry = R.due(self.name, now=at)
            self.assertEqual((entry["sent"]["number"], entry["book"]), ("IV-9", "B"))
            R.after(self.name, entry, state, now=at)
        self.assertIsNone(R.due(self.name, now=2900))
        self.assertEqual(self.store, {})

    def test_found_ends_it_and_a_busy_account_does_not_use_up_a_turn(self):
        R.note(self.name, {"status": "unknown", "recheck": SENT}, now=0)
        R.after(self.name, R.due(self.name, now=60), R.BUSY, now=60)
        self.assertEqual(R.due(self.name, now=61)["step"], 0)
        R.after(self.name, R.due(self.name, now=120), R.FOUND, now=120)
        self.assertEqual(self.store, {})
        R.note(self.name, {"status": "unknown", "recheck": SENT}, now=0)
        R.after(self.name, R.due(self.name, now=3599), R.BUSY, now=R.WINDOW)   # 一直忙：过了一小时不再留
        self.assertLessEqual(self.store.ttl, R.WINDOW)

    def test_only_an_unknown_that_can_be_looked_up_is_noted(self):
        for outcome in ({"status": "failed", "recheck": SENT}, {"status": "success"}, {"status": "unknown"}, {"status": "unknown", "recheck": None}):
            self.assertFalse(R.note(self.name, outcome), outcome)
        with mock.patch.object(session_cache, "_store", side_effect=RuntimeError("no redis")), self.assertLogs(R.logger, "ERROR"):
            self.assertFalse(R.note(self.name, {"status": "unknown", "recheck": SENT}))
            self.assertIsNone(R.due(self.name))


class Look(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.enterContext(mock.patch.object(session_cache, "_store", lambda: self.store))
        self.account = lock_key(LEASE["system_url"], LEASE["username"])

    def look(self, listing="", page="<html></html>", sent=SENT, error=None, status=200, entry=None, now=60):
        calls = []

        @contextlib.contextmanager
        def use(*_a, manual, login, **_k):
            self.assertFalse(manual or login)      # 不算人点的；也不重新登录：会把正在 MR.ERP 里核的人踢下线
            if error:
                raise error
            yield types.SimpleNamespace(base="http://mrerp", select=lambda *a, **k: None, request=lambda method, path, data=None, **_k: calls.append(
                (path, data)) or types.SimpleNamespace(status_code=status, text=listing if path.endswith("showdata.php") else page))

        with mock.patch.object(account, "use", use):
            return R.look(LEASE, "15:1", {"sent": sent, **(entry or {"at": 0, "step": 0})}, now=now), calls

    def test_the_document_with_the_same_amount_is_found_in_its_own_menu(self):
        found, calls = self.look(row("PGIV-9", "107.00") + row("PGIV-90", "5.00"))
        self.assertEqual((found["state"], found["docnum"], found["verify"]["state"]), (R.FOUND, "PGIV-9", "ok"))
        self.assertEqual((calls[0][0], calls[1][1]["searchdataval"]), ("aptran/allview.php?idmenu=67", "IV-9"))

    def test_another_document_with_the_number_is_not_taken_for_it(self):
        for listing in (row("PGIV-9", "999.00"), row("PGIV-9", "107.00") + row("PNIV-9", "107.00"), '<p id="nodata">No Data</p>', row("PGIV-90", "107.00")):
            self.assertEqual(self.look(listing)[0], {"state": R.ABSENT}, listing)

    def test_no_amount_to_compare_goes_by_our_own_number_and_the_date(self):
        """两个站点接同一本账套会同号：日期也要对。"""
        listing = row("SI-7", "0.00", "28/12/2569")
        for day, wanted in (("2026-12-28", {"state": R.FOUND, "docnum": "SI-7"}), ("2026-12-27", {"state": R.ABSENT}), (None, {"state": R.ABSENT})):
            self.assertEqual(self.look(listing, sent=R.sent_of("stktranrec", 1, "7", date=day))[0], wanted, day)

    def test_the_receipt_of_a_found_document_says_what_a_written_one_says(self):
        sent = {**SENT, "doc_type": "purchase", "mrerp_menu": "ซื้อเชื่อ", "codes": {"party": "V1"}}
        self.assertEqual(R.meta_of(sent, {"verify": {"state": "ok"}}),
                         {"doc_type": "purchase", "mrerp_menu": "ซื้อเชื่อ", "codes": {"party": "V1"}, "verify": {"state": "ok"}})
        self.assertEqual(R.meta_of(SENT, {}), {})

    def test_a_list_that_cannot_be_read_is_not_an_answer(self):
        self.assertEqual(self.look("")[0], {"state": R.DOWN})                           # 空页
        self.assertEqual(self.look(row("PGIV-9", "107.00"), status=404)[0], {"state": R.DOWN})
        self.assertEqual(self.look(page="กรุณากำหนดการเชื่อมโยง")[0], {"state": R.UNREADABLE})
        self.assertEqual(self.look(error=SessionError("ERR_TECHNICAL", "timeout"))[0], {"state": R.UNREADABLE})
        self.assertEqual(self.look(error=SessionError("NO_SESSION", ""))[0], {"state": R.UNREADABLE})   # 会话已不在：不登录
        self.assertEqual(self.look(error=account.Marked())[0], {"state": R.BUSY})
        self.assertEqual(self.look(error=session_lock.SessionLockUnavailable("busy"))[0], {"state": R.BUSY})
        with mock.patch.object(account, "use", side_effect=AssertionError("no login")):
            self.assertEqual(R.look({**LEASE, "password": ""}, "15:1", {"sent": SENT}), {"state": R.UNREADABLE})

    DOWN = SessionError("ERR_TECHNICAL", "timeout", temporary=True)

    def seen(self, now, step=0, at=0, early=False, **what):
        """这一次看到 ``what`` 以后，后面的单此刻排不排。"""
        self.look(**what, entry={"at": at, "step": step, **({"early": True} if early else {})}, now=now)
        return R.held(self.account, now=now)

    def test_a_list_mrerp_cannot_give_holds_what_comes_after_until_the_third_look(self):
        """用户 12-27 夜定（第 4 步）：列表读不了 → 同一账号后面的单排着 → 最多到第 3 次回查放开；不是锁，没人去看也自己过期。"""
        form = R.sent_of("stktranmod", 5, "ST-1")
        for broken in ({"error": self.DOWN}, {"listing": ""}, {"page": ""}, {"listing": row("PGIV-9", "107.00"), "status": 404},
                       {"sent": form, "page": "alert('Error : x')"}, {"sent": R.sent_of("stktrant", 5, "ST-1"), "listing": ""}):
            self.store.clear()
            self.assertFalse(R.held(self.account))
            self.assertEqual(self.look(**broken)[0]["state"], R.DOWN)
            self.assertTrue(R.held(self.account), broken)
            self.assertFalse(R.held(lock_key(LEASE["system_url"], "other")))
            self.assertEqual(self.store.ttl, 1260 - 60)
            self.store.ttl = "kept"
            self.assertTrue(self.seen(360, 1, **broken))
            self.assertTrue(self.seen(900, 2, early=True, **broken))
            self.assertFalse(self.seen(1260, 2, **broken), broken)
        self.assertFalse(self.seen(1300, **broken))                                             # 第一次去看就已经过了那个点：不再排
        self.assertEqual(self.look('<p id="nodata">No Data</p>', page='<p id="nodata">No Data</p>', sent=form)[0], {"state": R.ABSENT})

    def test_documents_that_became_unknown_in_the_same_round_do_not_extend_it(self):
        self.assertTrue(self.seen(60, error=self.DOWN))
        self.assertTrue(self.seen(960, at=900, error=self.DOWN))                                # 已在途的第二张，第 15 分钟不明
        self.assertFalse(self.seen(1260, 2, error=self.DOWN))
        self.assertFalse(self.seen(1270, 1, at=900, error=self.DOWN))                           # 这一轮到点了：第二张再看不到也不重新排
        self.assertTrue(self.seen(1400, at=1340, error=self.DOWN))                              # 放开以后发出去的又不明：新的一轮

    def test_a_list_that_reads_again_lets_them_go_at_once(self):
        for listing in ('<p id="nodata">No Data</p>', row("PGIV-9", "107.00"), row("PGIV-9", "999.00")):
            self.assertTrue(self.seen(60, error=self.DOWN))
            self.assertFalse(self.seen(240, 1, early=True, listing=listing), listing)

    def test_while_they_wait_the_list_is_tried_every_three_minutes_without_using_up_a_turn(self):
        name = R.key("s1", "Purchase Document", "P1")
        R.note(name, {"status": "unknown", "recheck": SENT}, now=0)
        R.after(name, R.due(name, now=60), R.DOWN, now=60)
        self.assertIsNone(R.due(name, now=239))
        entry = R.due(name, now=240)
        self.assertEqual((entry["early"], entry["step"]), (True, 1))
        R.after(name, entry, R.DOWN, now=240)
        self.assertEqual((R.due(name, now=300), R.due(name, now=360).get("early"), R.due(name, now=360)["step"]), (None, None, 1))
        R.after(name, R.due(name, now=420), R.ABSENT, now=420)
        self.assertIsNone(R.due(name, now=1259))
        self.assertEqual(R.due(name, now=1260)["step"], 2)

    def test_what_comes_after_gives_way_to_the_first_look(self):
        """一次交了很多张：去看的任务排在它们后面，不让就一张接一张都发完了。"""
        R.doubt(self.account, now=0)
        self.assertEqual([R.held(self.account, now=at) for at in (0, 59, 60)], [False, False, True])
        self.assertEqual(self.store.ttl, 60 + R.YIELD)
        self.assertFalse(self.seen(90, error=SessionError("ERR_NO_SESSION", "")))                # 看过了，说不上坏没坏：不再让
        R.doubt(self.account, now=0)
        self.assertTrue(self.seen(90, error=self.DOWN))

    def test_a_person_who_checked_in_mrerp_lets_them_go(self):
        name = R.key("s1", "Purchase Document", "P1")
        R.note(name, {"status": "unknown", "recheck": SENT}, now=0)
        entry = R.due(name, now=60)
        with mock.patch.object(account, "use", side_effect=self.DOWN):
            R.after(name, entry, R.look(LEASE, "15:1", entry, now=60)["state"], now=60)
        self.assertTrue(R.held(self.account))
        self.assertNotIn("mrerp|", json.dumps(self.store))                                       # 用户名不进存着的东西
        R.settled(name)
        self.assertEqual((R.held(self.account), self.store), (False, {}))
        R.settled(name)

    def test_not_being_able_to_look_changes_nothing(self):
        cannot = [{"error": error} for error in (SessionError("ERR_NO_SESSION", ""), SessionError("ERR_AUTH", ""), SessionError("ERR_ACCOUNT_IN_USE", ""),
                                                 RuntimeError("x"), account.Marked())] + [{"page": "กรุณากำหนดการเชื่อมโยง"}]
        for what in cannot:
            self.assertFalse(self.seen(60, **what), what)
        self.seen(60, error=self.DOWN)
        for what in cannot:
            self.assertTrue(self.seen(360, 1, **what), what)
        self.assertFalse(self.seen(1260, 2, **cannot[0]))                                        # 到了第 3 次，看不看得成都放开
        with mock.patch.object(session_cache, "_store", side_effect=RuntimeError("no redis")):
            self.assertFalse(R.held(self.account))

    def test_an_interrupted_import_counts_from_when_it_was_found_out(self):
        name = R.key("s1", "Purchase Document", "P1")
        R.remember(name, SENT, now=0)
        R.restart(name, now=900)
        self.assertEqual((R.due(name, now=959), R.due(name, now=960)["at"]), (None, 900))
        R.restart("nothing")



if __name__ == "__main__":
    unittest.main()
