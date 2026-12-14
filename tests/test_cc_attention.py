"""叫人的统一判据（``pearnly_core.assistant.attention``，总设计 15.2）：人正看着那段对话就不叫，不在才叫。

断言的是应有状态：正看着不叫、不在才记提醒；没续上（过了 75 秒）算不在；多台设备任一在看都不叫；看的是别的对话照叫；
隐藏时报一次「不在」立即生效；坏的设备号不收；缓存读不出照旧叫人；推送发前再判（记下提醒之后人回到了那段对话就不推）。

替身 frappe（内存缓存）、替身提醒，不连库。

    python3 tests/test_cc_attention.py
"""
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

CACHE, POSTED = {}, []


class Cache:
    broken = False

    def get_value(self, key):
        if self.broken:
            raise ConnectionError("redis down")
        return CACHE.get(key)

    def set_value(self, key, value, expires_in_sec=None):
        CACHE[key] = value


frappe = types.ModuleType("frappe")
frappe._ = lambda text: text
frappe.cache = Cache()
frappe.session = types.SimpleNamespace(user="u@example.com")


def _throw(message, exc=ValueError):
    raise exc(message)


frappe.throw = _throw
PUBLISHED = []
frappe.publish_realtime = lambda event, message, user=None, **extra: PUBLISHED.append((event, message, user))
sys.modules["frappe"] = frappe
notices = types.ModuleType("pearnly_core.assistant.notices")
notices.post = lambda user, kind, text, dedup_key, **extra: (
    POSTED.append((user, kind, text, dedup_key, extra)) or {"name": f"N{len(POSTED)}", "created": True})
sys.modules["pearnly_core.assistant.notices"] = notices
import pearnly_core.assistant as assistant_package  # noqa: E402

assistant_package.notices = notices
from pearnly_core.assistant import attention  # noqa: E402

USER = "u@example.com"


class AttentionTests(unittest.TestCase):
    def setUp(self):
        CACHE.clear(), POSTED.clear()
        frappe.cache.broken = False

    def test_someone_looking_at_the_conversation_is_not_called(self):
        attention.seen("S1", True, "dev-a")
        self.assertTrue(attention.watching(USER, "S1"))
        self.assertEqual(attention.call(USER, "S1", "guide", "Waiting", "guide:RUN1:3"), {"called": False, "reason": "watching"})
        self.assertEqual(POSTED, [])

    def test_someone_not_looking_is_called_once_on_that_conversation(self):
        attention.seen("S2", True, "dev-a")
        found = attention.call(USER, "S1", "guide", "Waiting", "guide:RUN1:3", title="Collections")
        self.assertEqual(found, {"called": True, "notice": "N1"})
        self.assertEqual(POSTED[0][:4], (USER, "guide", "Waiting", "guide:RUN1:3"))
        self.assertEqual(POSTED[0][4]["conversation"], "S1")

    def test_a_device_that_stopped_renewing_counts_as_away(self):
        attention.seen("S1", True, "dev-a", now=1000)
        self.assertTrue(attention.watching(USER, "S1", now=1000 + attention.FRESH_SECONDS))
        self.assertFalse(attention.watching(USER, "S1", now=1001 + attention.FRESH_SECONDS))

    def test_any_device_looking_is_enough_and_hiding_takes_effect_at_once(self):
        attention.seen("S1", True, "phone", now=1000)
        attention.seen("S9", True, "desk", now=1000)
        self.assertTrue(attention.watching(USER, "S1", now=1001))
        attention.seen("S1", False, "phone", now=1002)
        self.assertFalse(attention.watching(USER, "S1", now=1003))
        self.assertTrue(attention.watching(USER, "S9", now=1003))

    def test_another_person_looking_does_not_stop_the_call(self):
        attention.seen("S1", True, "dev-a", user="other@example.com")
        self.assertFalse(attention.watching(USER, "S1"))

    def test_a_bad_device_id_or_a_guest_is_refused(self):
        self.assertRaises(ValueError, attention.seen, "S1", True, "../x")
        self.assertRaises(ValueError, attention.seen, "S1", True, "dev", user="Guest")

    def test_a_cache_that_cannot_be_read_calls_rather_than_misses(self):
        frappe.cache.broken = True
        self.assertFalse(attention.watching(USER, "S1"))
        self.assertTrue(attention.call(USER, "S1", "guide", "Waiting", "k")["called"])


class ReplyDoneTests(unittest.TestCase):
    """12-04 E12 真机：切走 / 最小化后回复完成不弹。服务端在一轮结束时判，没人看着才叫：推给页面、记下供桌面版心跳取。"""

    def setUp(self):
        CACHE.clear(), POSTED.clear(), PUBLISHED.clear()
        frappe.cache.broken = False

    def test_nobody_looking_pushes_and_keeps_it_for_the_desktop(self):
        item = attention.reply_done(USER, "S1", title="对话甲", text="2 + 3 = 5", now=1000.0)
        self.assertEqual((item["session"], item["title"], item["text"]), ("S1", "对话甲", "2 + 3 = 5"))
        [(event, message, user)] = PUBLISHED
        self.assertEqual((message["session_id"], message["event"]["type"], user), ("S1", attention.REPLY_DONE, USER))
        self.assertEqual(attention.away_since(USER, 0, now=1001.0), [item])
        self.assertEqual(attention.away_since(USER, 1000.0, now=1001.0), [])       # 取过的之后不再给
        self.assertEqual(POSTED, [])                                                # 不记提醒表：不进对话卡片、不推手机

    def test_someone_looking_is_not_called(self):
        attention.seen("S1", True, "dev-a", now=1000.0)
        self.assertIsNone(attention.reply_done(USER, "S1", now=1001.0))
        self.assertEqual((PUBLISHED, attention.away_since(USER, 0, "dev-a", now=1001.0)), ([], []))

    def test_only_the_device_last_in_use_gets_it(self):
        attention.seen("S1", True, "dev-a", now=1000.0)
        attention.seen("S1", True, "dev-b", now=1010.0)      # 最后在用的是 b
        attention.seen("S1", False, "dev-b", now=1020.0)     # 都切走了
        attention.seen("S1", False, "dev-a", now=1020.0)
        item = attention.reply_done(USER, "S1", now=1030.0)
        self.assertEqual(item["device"], "dev-b")
        self.assertEqual(PUBLISHED[-1][1]["event"]["device"], "dev-b")   # 页面按它判：不是这页就不弹
        self.assertEqual(len(attention.away_since(USER, 0, "dev-b", now=1031.0)), 1)
        self.assertEqual(attention.away_since(USER, 0, "dev-a", now=1031.0), [])
        # 之后换到 a 用：完成时目标是 b 的那条不补给 a（review：换电脑不成批补弹别处早已弹过的）
        attention.seen("S2", True, "dev-a", now=1040.0)
        self.assertEqual(attention.away_since(USER, 0, "dev-a", now=1041.0), [])

    def test_a_reply_finishing_just_before_the_page_reports_hidden_still_calls(self):
        # 12-04 真机：发完马上最小化、很快回完——回完那一刻页面还没报「看不见」（300 毫秒后才报），服务端当时算有人看着
        attention.seen("S1", True, "dev-a", now=1000.0)
        self.assertIsNone(attention.reply_done(USER, "S1", title="T", text="5", now=1001.0))
        self.assertEqual(PUBLISHED, [])
        attention.seen("S1", False, "dev-a", now=1001.5)        # 随即报看不见：补叫一次
        [(event, message, user)] = PUBLISHED
        self.assertEqual((message["event"]["title"], message["event"]["text"], message["event"]["device"]), ("T", "5", "dev-a"))
        self.assertEqual(len(attention.away_since(USER, 0, "dev-a", now=1002.0)), 1)
        attention.seen("S1", False, "dev-a", now=1002.0)        # 只叫一次
        self.assertEqual(len(PUBLISHED), 1)

    def test_switching_away_later_or_to_another_conversation_does_not_call(self):
        attention.seen("S1", True, "dev-a", now=1000.0)
        attention.reply_done(USER, "S1", now=1001.0)
        attention.seen("S2", True, "dev-a", now=1001.5)         # 看着时切到别的对话：看过了，不补叫
        attention.seen("S2", False, "dev-a", now=1002.0)
        attention.seen("S1", True, "dev-a", now=1010.0)
        attention.reply_done(USER, "S1", now=1011.0)
        attention.seen("S1", False, "dev-a", now=1011.0 + attention.LATE_GRACE + 1)   # 回完好几秒后才切走：看过了
        self.assertEqual(PUBLISHED, [])

    def test_a_new_page_on_a_new_conversation_is_the_device_in_use(self):
        # 12-14 F / O7：先在页 a 看过旧对话 S0；重开页面（页 b）停在新对话（还没编号）看得见 → 提问建出 S1、马上切走。
        # 原来只在开着对话时记「最后在用」，记的还是 a：回复完成事件带 a，页 b 与桌面版心跳都按编号过滤掉、不弹
        attention.seen("S0", True, "dev-a", now=1000.0)
        attention.seen("S0", False, "dev-a", now=1005.0)        # a 关掉 / 切走
        attention.seen("", True, "dev-b", now=1100.0)           # b 打开，新对话，看得见
        self.assertFalse(attention.watching(USER, "S1", now=1100.0))
        self.assertEqual(attention.last_device(USER), "dev-b")
        attention.seen("", False, "dev-b", now=1101.5)          # 提问后 1.5 秒切走，那时还没报到 S1
        item = attention.reply_done(USER, "S1", now=1110.0)
        self.assertEqual((item["device"], PUBLISHED[-1][1]["event"]["device"]), ("dev-b", "dev-b"))
        self.assertEqual(len(attention.away_since(USER, 0, "dev-b", now=1111.0)), 1)
        self.assertEqual(attention.away_since(USER, 0, "dev-a", now=1111.0), [])

    def test_a_new_conversation_shown_counts_as_leaving_the_one_before(self):
        # 开着 S1 很快回完（挂着）→ 随即点「新对话」（看得见、没编号）：同原来报「看不见」一样补叫一次；看着别的对话不补
        attention.seen("S1", True, "dev-a", now=1000.0)
        attention.reply_done(USER, "S1", title="T", text="5", now=1001.0)
        attention.seen("", True, "dev-a", now=1001.5)
        self.assertEqual(len(PUBLISHED), 1)
        self.assertFalse(attention.watching(USER, "S1", now=1001.5))

    def test_never_seen_any_device_gives_it_to_every_computer(self):
        attention.reply_done(USER, "S1", now=1000.0)
        self.assertEqual(len(attention.away_since(USER, 0, "dev-a", now=1001.0)), 1)
        self.assertEqual(len(attention.away_since(USER, 0, "", now=1001.0)), 1)

    def test_first_heartbeat_takes_the_last_two_minutes_by_the_server_clock(self):
        attention.reply_done(USER, "S-old", now=1000.0)
        attention.reply_done(USER, "S-new", now=1200.0)
        got = attention.away_since(USER, -1, now=1250.0)    # 桌面版刚启动：不比两边时钟，按服务端取最近 START_GRACE 秒
        self.assertEqual([item["session"] for item in got], ["S-new"])

    def test_heartbeat_reply_returns_the_server_mark(self):
        frappe.db = types.SimpleNamespace(get_value=lambda *args, **kwargs: 1)
        self.assertEqual(attention.heartbeat_reply(USER, {"kind": "old"}), {})       # 旧版不带 away_after：不多回
        reply = attention.heartbeat_reply(USER, {"away_after": -1, "attention_device": "dev-a"})
        self.assertEqual((reply["away"], reply["mute_sounds"]), ([], True))
        self.assertLess(abs(reply["away_now"] - (attention.time.time() - attention.AWAY_OVERLAP)), 5)

    def test_old_ones_drop_and_at_most_twenty_are_kept(self):
        for k in range(25):
            attention.reply_done(USER, f"S{k}", now=1000.0 + k)
        kept = attention.away_since(USER, 0, now=1100.0)
        self.assertEqual((len(kept), kept[0]["session"], kept[-1]["session"]), (attention.AWAY_MAX, "S5", "S24"))
        self.assertEqual(attention.away_since(USER, 0, now=1024.0 + attention.AWAY_KEEP + 1), [])


class PushDecidesBeforeSending(unittest.TestCase):
    def test_send_notice_checks_attention_before_sending(self):
        source = (ROOT / "apps/pearnly_core/pearnly_core/assistant/push.py").read_text(encoding="utf-8")
        body = source[source.index("def send_notice"):]
        body = body[:body.index("\ndef ", 1)] if "\ndef " in body[1:] else body
        self.assertLess(body.index("attention.watching(row.user, row.session_id)"), body.index("return send("))

    def test_the_page_report_only_takes_the_users_own_conversation(self):
        # 接口守卫：报「在看哪段」时这段对话要是本人的（同 notices_seen 走 sessions.owned），别人的、不存在的编号拒；空编号 = 没在看哪段
        api = (ROOT / "apps/pearnly_core/pearnly_core/assistant/api.py").read_text(encoding="utf-8")
        body = api.split("def attention_seen(", 1)[1].split("\n\n\n", 1)[0]
        self.assertIn("if session_id:\n        sessions.owned(session_id, allow_archived=True)", body)
        self.assertLess(body.index("sessions.owned("), body.index("return attention.seen("))


if __name__ == "__main__":
    unittest.main()
