"""LINE 事件按用户一条道（`pearnly_core.line_lane`，④ 11-28）与会话根函数（`line_session.serialized / set_session / update_session`）。

Run with Frappe installed. No Site, Redis or network: the handful of lane / event statements run against an in-memory table,
LINE requests are recorded. Real threads against MariaDB are the lab flow's job (`scripts/flows/line_lane_lab.py`).
"""
import base64
import hashlib
import hmac
import json
import threading
import types
import unittest
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta
from unittest.mock import patch

import frappe

from pearnly_core import line, line_session
from pearnly_core.line_lane import lane as line_lane

USER = "U" + "a" * 32
OTHER = "U" + "b" * 32
SECRET = "lane-secret"  # scan: fake


class Cursor:
    rowcount = 0


class LaneDB:
    """Only the statements line_lane issues; anything else fails the test."""

    def __init__(self):
        self.events, self.lanes, self._cursor = {}, {}, Cursor()
        self.commits = self.rollbacks = 0
        self.log = []

    # native IO
    def exists(self, doctype, name):
        table = self.events if doctype == line_lane.EVENT else self.lanes
        return name in table

    def get_value(self, doctype, name, fields, as_dict=False):
        row = self.events.get(name) or {}
        return frappe._dict({key: row.get(key) for key in fields}) if as_dict else None

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1
        self.log.append("rollback")

    def sql(self, query, values=(), as_dict=False):
        q = " ".join(query.split())
        cur = self._cursor
        if q.startswith("update `tabPearnly LINE Lane` set holder=%s, lease_until=%s"):
            holder, lease, _now, name, now = values
            lane = self.lanes[name]
            cur.rowcount = 0
            if lane.get("lease_until") is None or lane["lease_until"] < now:
                lane.update(holder=holder, lease_until=lease)
                cur.rowcount = 1
            return ()
        if q.startswith("update `tabPearnly LINE Lane` set lease_until=%s"):
            lease, _now, name, holder = values
            lane = self.lanes.get(name) or {}
            cur.rowcount = int(lane.get("holder") == holder)
            if cur.rowcount:
                lane["lease_until"] = lease
            return ()
        if q.startswith("update `tabPearnly LINE Lane` set holder=null"):
            _now, name, holder = values
            lane = self.lanes.get(name) or {}
            if lane.get("holder") == holder:
                lane.update(holder=None, lease_until=None)
            return ()
        if q.startswith("select name from `tabPearnly LINE Event` where line_user_id=%s and status='queued'"):
            rows = sorted((row for row in self.events.values()
                           if row["line_user_id"] == values[0] and row["status"] == "queued"),
                          key=lambda row: (row["line_timestamp"], row["set_index"], row["arrived_at"], row["name"]))
            return [(rows[0]["name"],)] if rows else []
        if q.startswith("select name, content, replied from `tabPearnly LINE Event` where line_user_id=%s"):
            user, now = values
            return [frappe._dict(name=row["name"], content=row["content"], replied=row.get("replied", 0))
                    for row in self.events.values() if row["line_user_id"] == user
                    and row["status"] == "processing" and row["lease_until"] and row["lease_until"] < now]
        if q.startswith("update `tabPearnly LINE Event` set status='failed', detail=%s, replied=%s"):
            detail, answered, _now, name = values
            row = self.events[name]
            cur.rowcount = int(row["status"] == "processing")
            if cur.rowcount:
                row.update(status="failed", detail=detail, replied=answered, content=None, lease_until=None)
            return ()
        if q.startswith("update `tabPearnly LINE Event` set status=%s, attempts=attempts+1"):
            status, lease, _now, name = values
            row = self.events[name]
            cur.rowcount = int(row["status"] == "queued")
            if cur.rowcount:
                row.update(status=status, lease_until=lease, attempts=row["attempts"] + 1)
            return ()
        if q.startswith("update `tabPearnly LINE Event` set status=%s, detail=%s, replied=%s, content=null"):
            status, detail, answered, _now, name = values
            row = self.events[name]
            if row["status"] == "processing":
                row.update(status=status, detail=detail, replied=answered, content=None, lease_until=None)
            return ()
        if q.startswith("update `tabPearnly LINE Event` set content=null where name=%s"):
            self.events[values[0]]["content"] = None
            return ()
        raise AssertionError("Unexpected SQL: " + q)


class Doc(frappe._dict):
    def insert(self, **kwargs):
        db = frappe.db
        if self.doctype == line_lane.EVENT:
            name = kwargs.get("set_name") or self.event_id
            if name in db.events:
                return self
            db.events[name] = {"name": name, "lease_until": None, "detail": "", **{
                key: value for key, value in self.items() if key != "doctype"}}
        else:
            db.lanes.setdefault(self.line_user_id, {"holder": None, "lease_until": None})
        return self


class LaneCase(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.db = LaneDB()
        self.dispatched, self.pushed, self.logged = [], [], []
        self.local = types.SimpleNamespace(site="lane.test", lang="th", response=frappe._dict(), request=None, db=self.db)
        self.patch(frappe, "local", self.local, create=True)
        self.patch(frappe, "db", self.db, create=True)
        self.patch(frappe, "get_doc", lambda data: Doc(data))
        self.patch(frappe, "set_user", lambda user: setattr(self, "user", user))
        self.patch(frappe, "session", types.SimpleNamespace(user="Guest"), create=True)
        self.patch(frappe, "log_error", lambda **kwargs: (self.db.log.append("log_error"), self.logged.append(kwargs)))
        self.patch(frappe, "_", lambda text, *a, **k: text)
        self.patch(line, "user_language", lambda user, default=None: "th")
        self.patch(line, "push", lambda to, messages, retry_key="": self.pushed.append((to, messages, retry_key)) or True)
        self.patch(line, "_count", lambda kind: self.dispatched.append(("count", kind)))
        self.patch(line_session, "serialized", lambda user, **kw: nullcontext())
        self.patch(line, "_dispatch_with_feedback", self.dispatch)
        self.fail_on, self.reply_on, self.marks = set(), set(), set()
        self.patch(line_lane, "_mark_for", lambda name: lambda: self.marks.add(name))
        self.patch(line_lane, "replied", lambda name: name in self.marks)
        self.alive = {}
        self.patch(line_lane, "_alive_holder", lambda user: self.alive.get(user, ""))
        self.patch(line_lane, "_keep_alive", lambda user, holder, locks=None: (lambda: None))

    def patch(self, owner, name, value, **kwargs):
        return self.stack.enter_context(patch.object(owner, name, value, **kwargs))

    def dispatch(self, event, waited=0.0):
        mid = (event.get("message") or {}).get("id") or (event.get("postback") or {}).get("data")
        self.dispatched.append(mid)
        if mid in self.reply_on:
            line._lane_sent()  # what _post_reply does before it sends
        if mid in self.fail_on:
            self.db.log.append("handler-raised")
            raise RuntimeError("handler broke")
        return True

    def event(self, mid, ts, user=USER, index=None, **extra):
        message = {"id": mid, "type": "image"}
        if index is not None:
            message["imageSet"] = {"id": "set", "index": index, "total": 3}
        return {"type": "message", "webhookEventId": "evt-" + mid, "timestamp": ts, "replyToken": "rt-" + mid,
                "source": {"type": "user", "userId": user}, "message": message, **extra}

    def queue(self, *events, arrived=None):
        arrived = arrived or line_lane.utcnow()
        for i, event in enumerate(events):
            line_lane.store(event, line_lane.user_of(event), arrived + timedelta(microseconds=i))


class Receiving(LaneCase):
    def test_only_the_fields_handlers_read_are_kept(self):
        event = self.event("m1", 1000, index=2)
        event["message"].update(contentProvider={"type": "line"}, duration=12, text="hi")
        event.update(deliveryContext={"isRedelivery": True}, extra="x")
        content = line_lane.content_of(event)
        self.assertEqual(set(content), {"type", "timestamp", "webhookEventId", "replyToken", "source", "message",
                                        "deliveryContext"})
        self.assertNotIn("contentProvider", content["message"])
        self.assertEqual(content["message"]["imageSet"]["index"], 2)

    def test_a_redelivered_event_id_is_stored_once(self):
        self.assertTrue(line_lane.store(self.event("m1", 1000), USER))
        self.assertFalse(line_lane.store(self.event("m1", 1000), USER))
        row = self.db.events["evt-m1"]
        self.assertEqual((row["status"], row["line_timestamp"], row["set_index"]), ("queued", 1000, 0))

    def test_only_one_to_one_events_have_a_user(self):
        """群聊、多人聊天的不处理（用户 12-26）；没写来源类型的按一对一。"""
        for kind in ("group", "room"):
            self.assertFalse(line_lane.one_to_one({"source": {"type": kind, "userId": USER}}))
            self.assertEqual(line_lane.user_of({"source": {"type": kind, "userId": USER}}), "")
        self.assertTrue(line_lane.one_to_one({"source": {"userId": USER}}))
        self.assertEqual(line_lane.user_of({"source": {"userId": USER}}), USER)
        self.assertTrue(line_lane.one_to_one({}))


class Draining(LaneCase):
    def test_events_run_one_by_one_in_line_time_then_image_set_order(self):
        self.queue(self.event("c", 3000), self.event("b2", 2000, index=2), self.event("a", 1000),
                   self.event("b1", 2000, index=1))
        line_lane.start(USER)  # no after_response: drained in place
        self.assertEqual(self.dispatched, ["a", "b1", "b2", "c"])
        self.assertEqual({row["status"] for row in self.db.events.values()}, {"done"})
        self.assertTrue(all(row["content"] is None for row in self.db.events.values()))
        self.assertIsNone(self.db.lanes[USER]["holder"])

    def test_the_first_event_in_a_background_run_keeps_the_users_language(self):
        """已知问题 #7 同类：道在短队列任务里排空时（`lane.run`），任务用户是 Guest。处理入口按本人 LINE 语言设好中文后，
        锁定版 Frappe 第一次翻译按任务用户重设语言（站点泰文），这个任务的第一条事件就整条回成泰文。开头标「已定」后不再被冲掉。"""
        self.local.job = types.SimpleNamespace(user="Guest", lang_resolved=False)
        spoken = []

        def frappe_like(text, *a, **k):   # 同 frappe.utils.translations._ 的行为
            job = getattr(frappe.local, "job", None)
            if job is not None and not job.lang_resolved:
                frappe.local.lang = "th"   # set_user_lang(Guest) → 站点语言
                job.lang_resolved = True
            return f"[{frappe.local.lang}]{text}"

        def handler(event, waited=0.0):
            frappe.local.lang = "zh"       # 产品入口：line.user_language(本人)
            spoken.append(frappe_like("reply"))
            return True

        self.patch(frappe, "_", frappe_like)
        self.patch(line, "_dispatch_with_feedback", handler)
        self.queue(self.event("a", 1000), self.event("b", 2000))
        line_lane.run(USER)
        self.assertEqual(spoken, ["[zh]reply", "[zh]reply"])

    def test_a_held_lane_is_left_to_its_holder(self):
        self.queue(self.event("a", 1000))
        line_lane.acquire(USER, "other-run")
        line_lane.start(USER)
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.db.events["evt-a"]["status"], "queued")

    def test_a_failing_handler_rolls_back_before_logging_and_the_next_event_still_runs(self):
        self.fail_on.add("a")
        self.queue(self.event("a", 1000), self.event("b", 2000))
        line_lane.start(USER)
        self.assertEqual(self.dispatched, ["a", "b"])
        self.assertEqual(self.db.events["evt-a"]["status"], "failed")
        self.assertEqual(self.db.events["evt-b"]["status"], "done")
        order = self.db.log
        self.assertLess(order.index("handler-raised"), order.index("rollback"))
        self.assertLess(order.index("rollback"), order.index("log_error"))

    def test_a_handler_that_fails_before_answering_tells_the_sender_once(self):
        self.fail_on.add("a")
        self.queue(self.event("a", 1000))
        line_lane.start(USER)
        self.assertEqual(self.db.events["evt-a"]["status"], "failed")
        self.assertEqual([(to, m[0]["text"]) for to, m, _k in self.pushed], [(USER, "Please try again later")])

    def test_a_handler_that_fails_after_answering_is_not_followed_by_a_retry_message(self):
        self.fail_on.add("a")
        self.reply_on.add("a")
        self.queue(self.event("a", 1000))
        line_lane.start(USER)
        self.assertEqual((self.db.events["evt-a"]["status"], self.db.events["evt-a"]["replied"]), ("failed", 1))
        self.assertEqual(self.pushed, [])

    def test_a_holder_still_running_a_long_event_keeps_the_lane(self):
        self.queue(self.event("a", 1000))
        self.alive[USER] = "busy-holder"  # its lease ran out but it still reports alive
        line_lane.start(USER)
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.db.events["evt-a"]["status"], "queued")

    def test_a_process_on_its_way_out_releases_the_lane_after_the_current_event(self):
        self.queue(self.event("a", 1000), self.event("b", 2000))

        def dispatch(event, waited=0.0):
            self.dispatched.append(event["message"]["id"])
            line_lane._stopping.set()
            return True

        try:
            with patch.object(line, "_dispatch_with_feedback", dispatch):
                line_lane.start(USER)
        finally:
            line_lane._stopping.clear()
        self.assertEqual(self.dispatched, ["a"])
        self.assertEqual(self.db.events["evt-b"]["status"], "queued")
        self.assertIsNone(self.db.lanes[USER]["holder"])

    def interrupt(self, name):
        self.db.events[name].update(status="processing", lease_until=line_lane.utcnow() - timedelta(seconds=1))

    def test_an_interrupted_event_nobody_answered_is_never_replayed_and_the_sender_is_told_once(self):
        self.queue(self.event("a", 1000), self.event("b", 2000))
        self.interrupt("evt-a")
        line_lane.start(USER)
        line_lane.start(USER)  # a second pass does not tell again
        self.assertNotIn("a", self.dispatched)
        self.assertIn(("count", "lane_interrupted"), self.dispatched)
        self.assertEqual((self.db.events["evt-a"]["status"], self.db.events["evt-a"]["replied"]), ("failed", 0))
        self.assertEqual(self.db.events["evt-b"]["status"], "done")
        self.assertEqual([(to, m[0]["text"]) for to, m, _k in self.pushed], [(USER, "Please try again later")])

    def test_an_interrupted_event_that_already_answered_the_sender_is_left_alone(self):
        self.queue(self.event("a", 1000))
        self.interrupt("evt-a")
        self.marks.add("evt-a")  # the handler had sent its reply before the process went away
        line_lane.start(USER)
        self.assertEqual((self.db.events["evt-a"]["status"], self.db.events["evt-a"]["replied"]), ("failed", 1))
        self.assertEqual(self.pushed, [])

    def test_a_reply_from_the_handler_marks_the_event_answered_and_a_push_to_someone_else_does_not(self):
        self.reply_on.add("a")
        self.queue(self.event("a", 1000), self.event("b", 2000))

        def dispatch(event, waited=0.0):
            mid = event["message"]["id"]
            if mid == "a":
                line._lane_sent()
            else:
                line._lane_sent(OTHER)  # notifying another member is not an answer to this sender
            return True

        with patch.object(line, "_dispatch_with_feedback", dispatch):
            line_lane.start(USER)
        self.assertEqual((self.db.events["evt-a"]["replied"], self.db.events["evt-b"]["replied"]), (1, 0))

    def test_an_event_queued_too_long_is_expired_and_the_sender_is_told_once(self):
        self.queue(self.event("old", 1000), arrived=line_lane.utcnow() - timedelta(seconds=line_lane.EXPIRE_SECONDS + 5))
        self.queue(self.event("new", 2000))
        line_lane.start(USER)
        self.assertEqual([d for d in self.dispatched if isinstance(d, str)], ["new"])
        self.assertIn(("count", "lane_expired"), self.dispatched)
        self.assertEqual(self.db.events["evt-old"]["status"], "expired")
        self.assertEqual(len(self.pushed), 1)
        to, messages, key = self.pushed[0]
        self.assertEqual((to, messages[0]["text"]), (USER, "Please try again later"))
        self.assertTrue(key)

    def test_an_event_that_lands_while_the_lane_is_released_is_picked_up(self):
        self.queue(self.event("a", 1000))
        real_release = line_lane.release

        def release_then_arrive(user, holder):
            real_release(user, holder)
            if "evt-late" not in self.db.events:
                self.queue(self.event("late", 5000))

        with patch.object(line_lane, "release", release_then_arrive):
            line_lane.start(USER)
        self.assertEqual(self.dispatched, ["a", "late"])

    def test_the_lane_stops_when_another_run_took_it_over(self):
        self.queue(self.event("a", 1000), self.event("b", 2000))

        def steal(event, waited=0.0):
            self.dispatched.append(event["message"]["id"])
            self.db.lanes[USER].update(holder="sweeper")
            return True

        with patch.object(line, "_dispatch_with_feedback", steal):
            line_lane.start(USER)
        self.assertEqual(self.dispatched, ["a"])
        self.assertEqual(self.db.events["evt-b"]["status"], "queued")

    def test_after_a_real_request_the_lane_drains_in_its_own_thread(self):
        callbacks = []
        self.local.request = types.SimpleNamespace(after_response=types.SimpleNamespace(add=callbacks.append))
        self.queue(self.event("a", 1000))
        started = []
        with patch.object(line_lane, "_spawn", lambda *args: started.append(args)):
            line_lane.start(USER)
            self.assertEqual((self.dispatched, started), ([], []))  # nothing runs before the response is out
            callbacks[0]()
        site, _path, user, holder = started[0]
        self.assertEqual((site, user, self.db.lanes[USER]["holder"]), ("lane.test", USER, holder))

    def test_a_full_thread_pool_hands_the_lane_to_the_short_queue(self):
        queued = []
        self.patch(frappe, "enqueue", lambda method, **kw: queued.append((method, kw)))
        line_lane.acquire(USER, "h")
        slots = threading.BoundedSemaphore(1)
        slots.acquire()
        with patch.object(line_lane, "_slots", slots):
            line_lane._spawn("lane.test", ".", USER, "h")
        self.assertIsNone(self.db.lanes[USER]["holder"])
        self.assertEqual(queued[0][0], "pearnly_core.line_lane.lane.run")
        self.assertTrue(queued[0][1]["deduplicate"])


class FakeCache:
    """Redis as the repeat marker uses it: make_key / GET / SET with EX."""

    def __init__(self):
        self.store, self.down = {}, False

    def make_key(self, key):
        return "site|" + key

    def execute_command(self, command, key, *args):
        if self.down:
            raise ConnectionError("redis down")
        if command == "GET":
            return self.store.get(key)
        if command == "SET":
            self.store[key] = args[0].encode() if isinstance(args[0], str) else args[0]
            return True
        raise AssertionError(command)


class RepeatTaps(LaneCase):
    """同一个人连点同一个按钮 / 连发同一句（12-16 实况）：没看到上一下的回复就又点的，静默丢掉。"""

    T0 = 1765871970875  # 12-16 14:59:30.875 那一下（毫秒）

    def setUp(self):
        super().setUp()
        self.cache = FakeCache()
        self.patch(frappe, "cache", lambda: self.cache)
        self.clock = [self.T0 / 1000]
        self.patch(line_lane.time, "time", lambda: self.clock[0])

    def ran(self):
        return [item for item in self.dispatched if not isinstance(item, tuple)]

    def tap(self, key, ts, data="a=col&s=start", **extra):
        return {"type": "postback", "webhookEventId": "evt-" + key, "timestamp": ts, "replyToken": "rt-" + key,
                "source": {"type": "user", "userId": USER}, "postback": {"data": data, **extra}}

    def text(self, key, ts, words):
        return {"type": "message", "webhookEventId": "evt-" + key, "timestamp": ts, "replyToken": "rt-" + key,
                "source": {"type": "user", "userId": USER}, "message": {"id": key, "type": "text", "text": words}}

    def run_one(self, event, finished_after_ms):
        """排进道、排空；处理完的时刻 = 点下 + finished_after_ms。"""
        self.queue(event)
        self.clock[0] = (event["timestamp"] + finished_after_ms) / 1000
        line_lane.start(USER)

    def test_three_taps_of_the_menu_before_the_reply_run_once_and_a_tap_20_seconds_later_runs_again(self):
        # 12-16 实况：14:59:30.875 / 33.011 / 35.182 三下，第一下 34.353 处理完；15:00:57 再点照常
        self.run_one(self.tap("t1", self.T0), 3478)
        self.run_one(self.tap("t2", self.T0 + 2136), 2125)
        self.run_one(self.tap("t3", self.T0 + 4307), 1202)
        self.run_one(self.tap("t4", self.T0 + 26148), 3377)
        self.assertEqual(self.dispatched.count("a=col&s=start"), 2)
        self.assertEqual([self.db.events["evt-" + k]["status"] for k in ("t1", "t2", "t3", "t4")],
                         ["done", "ignored", "ignored", "done"])
        self.assertEqual(self.db.events["evt-t2"]["detail"], "repeat")
        self.assertEqual(self.dispatched.count(("count", "lane_repeat")), 2)

    def test_a_double_tap_on_cancel_answers_once_and_a_later_tap_still_gets_the_status(self):
        cancel = "a=col&s=cancel&v=turn1"
        self.run_one(self.tap("c1", self.T0, cancel), 3583)
        self.run_one(self.tap("c2", self.T0 + 825, cancel), 4806)
        self.run_one(self.tap("c3", self.T0 + 15000, cancel), 600)  # 隔一段再点：照 11-19 回状态
        self.assertEqual(self.dispatched.count(cancel), 2)
        self.assertEqual(self.db.events["evt-c2"]["status"], "ignored")

    def test_a_tap_after_the_reply_was_seen_runs(self):
        self.run_one(self.tap("r1", self.T0, "action=show_result&k=x"), 500)
        self.run_one(self.tap("r2", self.T0 + 500 + line_lane.REPEAT_GRACE_SECONDS * 1000, "action=show_result&k=x"), 300)
        self.assertEqual(self.dispatched.count("action=show_result&k=x"), 2)

    def test_a_different_button_in_between_is_not_a_repeat(self):
        self.run_one(self.tap("a1", self.T0, "a=x"), 400)
        self.run_one(self.tap("b1", self.T0 + 300, "a=y"), 400)
        self.run_one(self.tap("a2", self.T0 + 600, "a=x"), 400)
        self.assertEqual(self.ran(), ["a=x", "a=y", "a=x"])

    def test_different_dates_from_the_same_picker_are_different_commands(self):
        self.run_one(self.tap("d1", self.T0, "a=col&s=date", params={"date": "2026-12-01"}), 400)
        self.run_one(self.tap("d2", self.T0 + 300, "a=col&s=date", params={"date": "2026-12-02"}), 400)
        self.assertEqual(self.dispatched.count("a=col&s=date"), 2)

    def test_the_same_words_sent_twice_before_the_reply_run_once(self):
        self.run_one(self.text("w1", self.T0, " เมนู "), 1500)
        self.run_one(self.text("w2", self.T0 + 700, "เมนู"), 400)
        self.assertEqual(self.ran(), ["w1"])

    def test_photos_sent_together_are_all_taken_and_break_a_repeat(self):
        self.queue(self.event("p1", self.T0), self.event("p2", self.T0 + 1), self.event("p3", self.T0 + 2))
        line_lane.start(USER)
        self.run_one(self.tap("x1", self.T0 + 10, "a=x"), 300)
        self.run_one(self.event("p4", self.T0 + 20), 300)
        self.run_one(self.tap("x2", self.T0 + 30, "a=x"), 300)
        self.assertEqual(self.ran(), ["p1", "p2", "p3", "a=x", "p4", "a=x"])

    def test_without_redis_every_tap_runs(self):
        self.cache.down = True
        self.run_one(self.tap("n1", self.T0), 1000)
        self.run_one(self.tap("n2", self.T0 + 200), 1000)
        self.assertEqual(self.dispatched.count("a=col&s=start"), 2)

    def test_a_dropped_tap_keeps_the_lane_order_and_the_next_event_runs(self):
        self.run_one(self.tap("o1", self.T0), 2000)
        self.queue(self.tap("o2", self.T0 + 500), self.event("o3", self.T0 + 600))
        line_lane.start(USER)
        self.assertEqual(self.ran(), ["a=col&s=start", "o3"])
        self.assertIsNone(self.db.lanes[USER]["holder"])
        self.assertTrue(all(row["content"] is None for row in self.db.events.values()))

    def test_the_marker_keeps_a_digest_not_the_words(self):
        self.run_one(self.text("s1", self.T0, "ลูกค้า ABC"), 300)
        stored = b"".join(self.cache.store.values()).decode()
        self.assertNotIn("ABC", stored)


class Webhook(LaneCase):
    def post(self, events, signature=None):
        body = json.dumps({"events": events}).encode()
        sig = signature or base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()
        self.patch(frappe, "request", types.SimpleNamespace(get_data=lambda: body), create=True)
        self.patch(frappe, "get_request_header", lambda name: sig if name == "X-Line-Signature" else None)
        self.patch(frappe, "conf", {"pearnly_line_channel_secret": SECRET, "pearnly_line_channel_id": "1"})
        return line.webhook()

    def test_one_to_one_events_are_only_stored_then_drained_per_user(self):
        starts = []
        with patch.object(line_lane, "start", starts.append):
            result = self.post([self.event("a", 1000), self.event("b", 2000, user=OTHER), self.event("c", 3000)])
        self.assertEqual(result, {"ok": True})
        self.assertEqual(self.dispatched, [])
        self.assertEqual(starts, [USER, OTHER])
        self.assertEqual({row["status"] for row in self.db.events.values()}, {"queued"})
        arrived = [self.db.events["evt-a"]["arrived_at"], self.db.events["evt-c"]["arrived_at"]]
        self.assertLess(arrived[0], arrived[1])

    def test_a_bad_signature_stores_nothing(self):
        result = self.post([self.event("a", 1000)], signature="bad")
        self.assertEqual(result, {"ok": False, "error": "bad_signature"})
        self.assertEqual(self.db.events, {})

    def crowd(self, name, kind, body, user=USER):
        """群聊 / 多人聊天里的一条。"""
        room = {"group": {"groupId": "C1"}, "room": {"roomId": "R1"}}[kind]
        return {"webhookEventId": "evt-" + name, "timestamp": 1000, "replyToken": "rt-" + name,
                "source": {"type": kind, **room, **({"userId": user} if user else {})}, **body}

    def test_nothing_said_in_a_group_reaches_any_product(self):
        """三个产品的文字、图片、按钮，和进群 / 退群通知：不分发、不占坑、不落行、不起道，只记条数。"""
        text = {"type": "message", "message": {"type": "text", "id": "t", "text": "เมนู"}}
        image = {"type": "message", "message": {"type": "image", "id": "i"}}
        taps = {"erp": "a=mode:purchase", "cowork": "action=cowork_erp_start", "dms": "action=menu_booking",
                "outbox": "a=line_outbox"}
        bodies = {"text": text, "image": image, "join": {"type": "join"}, "leave": {"type": "leave"},
                  **{name: {"type": "postback", "postback": {"data": data}} for name, data in taps.items()}}
        starts, claims = [], []
        self.patch(line_lane, "start", starts.append)
        self.patch(line, "_claim_event", lambda event_id, source: claims.append(event_id) or False)
        for kind in ("group", "room"):
            for name, body in bodies.items():
                with self.subTest(kind=kind, event=name):
                    user = "" if name in ("join", "leave") else USER
                    self.dispatched.clear()
                    self.assertEqual(self.post([self.crowd(kind + name, kind, body, user)]), {"ok": True})
                    self.assertEqual(self.dispatched, [("count", "group_skipped")])
                    self.assertEqual((starts, claims, self.db.events, self.db.lanes), ([], [], {}, {}))

    def test_one_to_one_events_around_a_group_event_are_still_queued(self):
        starts = []
        text = {"type": "message", "message": {"type": "text", "id": "t", "text": "เมนู"}}
        with patch.object(line_lane, "start", starts.append):
            self.post([self.event("a", 1000), self.crowd("g", "group", text), self.event("b", 2000)])
        self.assertEqual(sorted(self.db.events), ["evt-a", "evt-b"])
        self.assertEqual(starts, [USER])

    def test_an_event_without_a_source_is_still_handled_on_the_spot(self):
        """没有来源的（账号关联失败）不是群聊：照旧占坑、当场分发。"""
        claims = []
        self.patch(line, "_claim_event", lambda event_id, source: claims.append(event_id) or True)
        self.patch(line, "_finish_event", lambda *a: None)
        self.post([{"type": "accountLink", "webhookEventId": "evt-link", "postback": {"data": "link"}}])
        self.assertEqual((claims, self.dispatched), (["evt-link"], ["link"]))

    def test_a_redelivered_event_is_not_queued_again(self):
        starts = []
        with patch.object(line_lane, "start", starts.append):
            self.post([self.event("a", 1000)])
            self.db.events["evt-a"]["status"] = "done"
            self.post([self.event("a", 1000, deliveryContext={"isRedelivery": True})])
        self.assertEqual(starts, [USER])
        self.assertEqual(self.db.events["evt-a"]["status"], "done")


class Loading(unittest.TestCase):
    def test_an_event_that_waited_in_the_lane_shows_the_dots_at_once(self):
        seen = []
        with patch.object(line, "_feedback_begin", lambda event, delay=line.FEEDBACK_DELAY: seen.append(delay)), \
                patch.object(line, "_dispatch", lambda event: True), patch.object(line, "_feedback_settle", lambda: None), \
                patch.object(frappe, "local", types.SimpleNamespace(), create=True):
            line._dispatch_with_feedback({})
            line._dispatch_with_feedback({}, waited=5)
        self.assertEqual(seen[0], line.FEEDBACK_DELAY)
        self.assertLessEqual(seen[1], 0)


class ValueCache:
    def __init__(self):
        self.values = {}

    def get_value(self, key):
        return self.values.get(key)

    def set_value(self, key, value, expires_in_sec=None):
        self.values[key] = value


class LanguageCache(unittest.TestCase):
    """手机语言：一小时内用缓存；过了先用问过的、排短任务重问，不挡回复；从没问过的当场问（12-16）。"""

    def setUp(self):
        self.cache, self.asked, self.queued = ValueCache(), [], []
        stack = ExitStack()
        self.addCleanup(stack.close)

        def get(url, **kwargs):
            self.asked.append(url)
            return types.SimpleNamespace(status_code=self.status, json=lambda: {"language": "zh-Hant"})

        self.status = 200
        stack.enter_context(patch.object(frappe, "cache", self.cache, create=True))
        stack.enter_context(patch.object(line.requests, "get", get))
        stack.enter_context(patch.object(line, "_headers", lambda: {}))
        stack.enter_context(patch.object(line, "_fallback_language", lambda user, default: default or "th"))
        from pearnly_core.transaction import queue

        stack.enter_context(patch.object(queue, "enqueue_once",
                                         lambda method, job_id, **kw: self.queued.append((method, job_id, kw))))

    def test_within_the_hour_the_cache_answers(self):
        self.cache.values[line._LANGUAGE_KEY + USER] = "ja"
        self.assertEqual(line.user_language(USER), "ja")
        self.assertEqual((self.asked, self.queued), ([], []))

    def test_after_the_hour_the_known_language_answers_at_once_and_a_short_job_asks_again(self):
        self.cache.values[line._LANGUAGE_KNOWN_KEY + USER] = "en"
        self.assertEqual(line.user_language(USER), "en")
        self.assertEqual(self.asked, [])
        self.assertEqual([(m, kw) for m, _j, kw in self.queued], [("pearnly_core.line.refresh_language",
                                                                  {"queue": "short", "user_id": USER})])
        line.refresh_language(USER)
        self.assertEqual(self.cache.values[line._LANGUAGE_KEY + USER], "zh")
        self.assertEqual(line.user_language(USER), "zh")

    def test_someone_never_asked_is_asked_on_the_spot_and_both_copies_are_kept(self):
        self.assertEqual(line.user_language(USER), "zh")
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.cache.values[line._LANGUAGE_KNOWN_KEY + USER], "zh")

    def test_a_failed_ask_keeps_nothing_and_falls_back(self):
        self.status = 429
        self.assertEqual(line.user_language(USER, default="en"), "en")
        self.assertEqual(self.cache.values, {})

    def test_a_language_without_translations_is_remembered_as_none(self):
        self.cache.values[line._LANGUAGE_KNOWN_KEY + USER] = "-"
        self.assertEqual(line.user_language(USER, default="en"), "en")
        self.assertEqual(len(self.queued), 1)


class SessionDB:
    """`Pearnly LINE Session` with a version column, plus a read view that can lag behind (MariaDB without snapshot isolation)."""

    def __init__(self):
        self.rows, self.version, self.reads = {}, 0, []

    def put(self, user, state, payload):
        self.version += 1
        self.rows[user] = {"name": user, "line_user_id": user, "state": state, "payload": json.dumps(payload),
                           "expires_at": "2999-01-01 00:00:00", "modified": "v%d" % self.version, "creation": "c"}

    def exists(self, doctype, name):
        return name in self.rows

    def sql(self, query, values, as_dict=False):
        self.reads.append("for update" in query)
        row = self.rows.get(values[0])
        return [frappe._dict(row)] if row else []

    def get_value(self, doctype, filters, fields="name", as_dict=False):
        user = filters.get("line_user_id") if isinstance(filters, dict) else filters
        row = self.rows.get(user)
        if not row:
            return None
        return row.get(fields) if isinstance(fields, str) else tuple(row.get(f) for f in fields)

    def set_value(self, doctype, name, values):
        self.version += 1
        self.rows[name].update(values, modified="v%d" % self.version)

    def delete(self, doctype, filters):
        self.rows.pop(filters["line_user_id"], None)

    def commit(self):
        pass


class SessionRoot(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.db = SessionDB()
        self.locks = []
        self.local = types.SimpleNamespace()
        self.stack.enter_context(patch.object(frappe, "local", self.local, create=True))
        self.stack.enter_context(patch.object(frappe, "db", self.db, create=True))
        store = types.SimpleNamespace(make_key=lambda key: key, lock=self.lock)
        self.stack.enter_context(patch.object(line_session.pearnly_state, "store", lambda: store))
        self.stack.enter_context(patch.object(frappe.utils, "get_datetime", lambda value=None: (
            datetime.fromisoformat(str(value)) if value else datetime(2026, 11, 28))))
        self.stack.enter_context(patch.object(line_session, "_expires_at", lambda ttl: "2999-01-01 00:00:00"))

    def lock(self, key, timeout, blocking_timeout, **kw):
        test = self
        test.lock_options = kw

        class Lock:
            def acquire(self):
                test.locks.append(("acquire", key))
                return True

            def release(self):
                test.locks.append(("release", key))

            def extend(self, seconds, replace_ttl=False):
                test.locks.append(("extend", key, seconds, replace_ttl))
                return True

        return Lock()

    def stale_doc(self, user):
        """A normal read from an older read view: the version it saw is behind the row."""
        old = dict(self.db.rows[user])
        doc = types.SimpleNamespace(**old)
        return doc

    def test_the_block_is_reentrant_and_reads_with_a_lock_inside_only(self):
        self.db.put(USER, "s", {"a": 1})
        with patch.object(frappe, "get_doc", lambda dt, name: types.SimpleNamespace(**self.db.rows[name])):
            line_session.get_session(USER)
            with line_session.serialized(USER):
                with line_session.serialized(USER):
                    line_session.get_session(USER)
                line_session.get_session(USER)
        self.assertEqual(self.db.reads, [True, True])  # outside: plain get_value + get_doc, no SQL
        self.assertEqual([kind for kind, _ in self.locks], ["acquire", "release"])

    def test_a_write_after_a_stale_read_is_refused_not_silently_overwriting(self):
        self.db.put(USER, "s", {"mine": 1})
        stale = self.stale_doc(USER)
        with patch.object(frappe, "get_doc", lambda dt, name: stale):
            session = line_session.get_session(USER)  # normal read, records v1
        self.db.put(USER, "s", {"mine": 1, "theirs": 2})  # someone else commits v2
        with self.assertRaises(frappe.TimestampMismatchError):
            line_session.set_session(USER, "s", {**session["payload"], "more": 3})
        self.assertIn("theirs", json.loads(self.db.rows[USER]["payload"]))

    def test_a_long_event_keeps_its_serial_lock(self):
        # Review 11-30: the lock lives 60 s; the lane's keep-alive (another thread) renews the locks the event
        # holds, so a background path cannot enter the block while a slow event is still running.
        with line_session.serialized(USER):
            locks = line_session.serial_locks()
            line_session.refresh(locks)
        line_session.refresh(locks)  # after the block: nothing held, nothing renewed
        self.assertEqual(self.lock_options, {"thread_local": False})
        self.assertEqual([entry[0] for entry in self.locks], ["acquire", "extend", "release"])
        self.assertEqual(self.locks[1][2:], (line_session.SERIAL_SECONDS, True))

    def test_inside_the_block_the_latest_value_is_read_and_written_back(self):
        self.db.put(USER, "s", {"a": 1})
        self.db.put(USER, "s", {"a": 1, "b": 2})
        with line_session.serialized(USER):
            session = line_session.get_session(USER)
            line_session.set_session(USER, "s", {**session["payload"], "c": 3})
            again = line_session.get_session(USER)
            line_session.set_session(USER, "s", {**again["payload"], "d": 4})
        self.assertEqual(json.loads(self.db.rows[USER]["payload"]), {"a": 1, "b": 2, "c": 3, "d": 4})

    def test_update_session_changes_under_the_lock(self):
        self.db.put(USER, "s", {"queue": ["x"]})
        out = line_session.update_session(USER, lambda s: ("s", {"queue": s["payload"]["queue"] + ["y"]}))
        self.assertEqual(out["payload"]["queue"], ["x", "y"])
        self.assertEqual(json.loads(self.db.rows[USER]["payload"])["queue"], ["x", "y"])
        untouched = line_session.update_session(USER, lambda s: None)
        self.assertEqual(untouched["payload"]["queue"], ["x", "y"])
        with patch.object(line_session, "clear_session", lambda user: self.db.rows.pop(user)):
            self.assertIsNone(line_session.update_session(USER, lambda s: line_session.CLEAR))
        self.assertNotIn(USER, self.db.rows)


if __name__ == "__main__":
    unittest.main()
