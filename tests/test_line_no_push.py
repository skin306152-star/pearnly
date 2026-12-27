"""LINE 不主动推送（用户 12-18「按不产生额度做，尽量做成触发式」）：回复令牌用不了时进本人的待取箱，下次有动作时回；推送只许
`pearnly_core.line.PUSH_ALLOWED` 登记的两类（保存后结论晚到的失败 / 结果不明、DMS 订车回执）。

- 静态守卫：全仓 `apps/` 里真正调 LINE 推送接口的只有共用层；带 ``allow=`` 的推送调用点只许登记的名字、只在登记的文件里——以后谁新加
  一处推送，这里先红；
- 发送出口：没有令牌 / 令牌被拒 / 一次超过 5 条的余下部分都不推、进待取箱；登记的例外照推；
- 待取箱：按先后放出、换绑作废、回话前补上放得下的几整条（回话本身排最后、一模一样的不重复）、【查看结果】翻页；
- 评估 3.1–3.5 五组「改后」的消息顺序（识别 80 秒、几张共用一张令牌、读取（在产品用例）、凭证取图慢、保存后结论晚到）。

Run with Frappe installed. No Site, Redis or network: store, HTTP and binding are replaced.
"""
import ast
import json
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from pearnly_core import line
from pearnly_core.line_ui import more, outbox, receipt

ROOT = Path(__file__).resolve().parents[1]
# 带 allow= 的推送只许在这些文件里、用这些名字（与 `line.PUSH_ALLOWED` 一一对应）
ALLOWED_SITES = {
    "saved-result-late": {"apps/pearnly_core/pearnly_core/line_ui/receipt.py"},
    "dms-booking-unknown": {"apps/pearnly_dms/pearnly_dms/booking/recovery.py"},
    "dms-booking-retry": {"apps/pearnly_dms/pearnly_dms/booking/claim_recovery.py"},
    "dms-attachment-failed": {"apps/pearnly_dms/pearnly_dms/booking/delivery.py"},
    "dms-booking-receipt": {"apps/pearnly_dms/pearnly_dms/booking/delivery.py"},
    "dms-page-done": {"apps/pearnly_dms/pearnly_dms/line/page_reply.py"},
}


class Store:
    """不淘汰 Redis 的替身：只认 outbox / receipt 用到的命令。"""

    def __init__(self):
        self.lists, self.hashes, self.values = {}, {}, {}

    def make_key(self, key):
        return "site|" + key

    def execute_command(self, name, key, *args):
        if name == "RPUSH":
            self.lists.setdefault(key, []).append(args[0])
            return len(self.lists[key])
        if name == "LPUSH":
            self.lists.setdefault(key, []).insert(0, args[0])
            return len(self.lists[key])
        if name == "LPOP":
            rows = self.lists.get(key) or []
            return rows.pop(0) if rows else None
        if name == "LREM":
            rows = self.lists.get(key) or []
            if args[1] not in rows:
                return 0
            rows.remove(args[1])
            return 1
        if name == "LINSERT":
            rows = self.lists.get(key) or []
            if args[1] not in rows:
                return -1
            rows.insert(rows.index(args[1]) + (args[0] == "AFTER"), args[2])
            return len(rows)
        if name == "LLEN":
            return len(self.lists.get(key) or [])
        if name == "LRANGE":
            rows = self.lists.get(key) or []
            return list(rows[args[0]:] if args[1] == -1 else rows[args[0]:args[1] + 1])
        if name == "HSET":
            self.hashes.setdefault(key, {})[args[0]] = str(args[1])
            return 1
        if name == "HDEL":
            return int(self.hashes.get(key, {}).pop(args[0], None) is not None)
        if name == "HGETALL":
            return dict(self.hashes.get(key) or {})
        if name == "EXPIRE":
            self.ttl = getattr(self, "ttl", {})
            self.ttl[key] = args[0]
            return 1
        raise AssertionError(name)

    def set(self, key, value, ex=None, nx=False):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def getdel(self, key):
        return self.values.pop(key, None)

    def delete(self, key):
        return 1 if self.values.pop(key, None) is not None else 0

    def sadd(self, key, member):
        pass

    def expire(self, key, seconds):
        return True


def text(value, buttons=False):
    message = {"type": "text", "text": value}
    if buttons:
        message["quickReply"] = {"items": [{"type": "action", "action": {"type": "postback", "label": "x", "data": "a=x"}}]}
    return message


class Base(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.replies, self.pushes, self.used = [], [], set()
        self.account = "a@x"
        same = lambda value, *a, **k: value  # noqa: E731
        for module in (outbox, more):
            self.enterContext(patch.object(module, "_", side_effect=same))
        self.enterContext(patch("pearnly_core.line_ui.question._", side_effect=same))
        self.enterContext(patch.object(outbox, "_store", return_value=self.store))
        self.enterContext(patch.object(receipt, "_store", return_value=self.store))
        self.enterContext(patch.object(outbox, "_account", side_effect=lambda user: self.account))
        self.enterContext(patch.object(line, "_count"))
        self.enterContext(patch.object(line, "_lane_sent"))
        self.enterContext(patch.object(line, "_feedback_settle"))
        self.enterContext(patch.object(line, "mirroring", return_value=False))
        self.enterContext(patch.object(line, "_headers", return_value={}))
        self.enterContext(patch.object(line, "start_loading"))

        def post_reply(token, messages):
            if token in self.used or token == "dead":
                return False, 400, "Invalid reply token"
            self.used.add(token)
            self.replies.append((token, list(messages)))
            return True, 200, ""

        self.enterContext(patch.object(line, "_post_reply", side_effect=post_reply))

        class Response:
            status_code, headers = 200, {}

        def post(url, headers=None, json=None, timeout=None):
            self.pushes.append((url, (headers or {}).get("X-Line-Retry-Key"), json["messages"]))
            return Response()

        self.enterContext(patch.object(line.requests, "post", side_effect=post))
        line.frappe.local.pearnly_line_batch = None
        line.frappe.local.session = types.SimpleNamespace(user="a@x")
        line.frappe.local.lang = "th"
        self.timers = []

        class Timer:
            def __init__(timer, seconds, function):
                timer.function, timer.daemon = function, False

            def start(timer):
                self.timers.append(timer.function)

        self.enterContext(patch.object(receipt, "Timer", Timer))
        self.enterContext(patch.object(line, "reply_sender", side_effect=lambda token: (
            lambda messages: post_reply(token, messages)[0])))

    def box(self, user="U1"):
        return [json.loads(row)["messages"] for row in self.store.lists.get("site|" + outbox._BOX + user, [])]


class NoPushInTheCode(unittest.TestCase):
    def test_only_the_shared_sender_calls_the_push_api(self):
        found = [path for path in ROOT.glob("apps/**/*.py") if "/v2/bot/message/push" in path.read_text(encoding="utf-8")]
        self.assertEqual([str(path.relative_to(ROOT)) for path in found], ["apps/pearnly_core/pearnly_core/line.py"])

    def test_pushes_that_may_still_go_out_are_only_the_two_registered_ones(self):
        """带 ``allow=`` 的调用只许登记的名字、只在登记的文件里；名字表与 `line.PUSH_ALLOWED` 一致。不带 ``allow`` 的推送进待取箱、不推。"""
        self.assertEqual(set(line.PUSH_ALLOWED), set(ALLOWED_SITES))
        used = {}
        for path in ROOT.glob("apps/**/*.py"):
            if "/tests/" in str(path) or path.name.startswith("test_"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                for keyword in node.keywords:
                    if keyword.arg == "allow" and name in ("push", "push_text", "send", "flush", "_in_chunks"):
                        if isinstance(keyword.value, ast.Constant):
                            used.setdefault(keyword.value.value, set()).add(str(path.relative_to(ROOT)))
        self.assertEqual(used, ALLOWED_SITES)


class Sender(Base):
    def test_a_push_outside_the_allowed_list_goes_to_the_outbox(self):
        self.assertTrue(line.push("U1", [text("hello")]))
        self.assertEqual(self.pushes, [])
        self.assertEqual(self.box(), [[text("hello")]])

    def test_an_allowed_push_still_goes_out(self):
        self.assertTrue(line.push("U1", [text("failed")], retry_key="k", allow="saved-result-late"))
        self.assertEqual([(url.rsplit("/", 1)[-1], key) for url, key, _rows in self.pushes], [("push", "k")])
        self.assertEqual(self.box(), [])

    def test_no_token_or_a_refused_token_holds_instead_of_pushing(self):
        line.reply_or_push("U1", [text("a")], "")
        line.reply_or_push("U1", [text("b")], "dead")
        self.assertEqual(self.pushes, [])
        self.assertEqual(self.box(), [[text("a")], [text("b")]])

    def test_more_than_five_reply_five_and_hold_the_rest(self):
        rows = [text(str(index)) for index in range(7)]
        line.reply_or_push("U1", rows, "tok")
        self.assertEqual([len(messages) for _token, messages in self.replies], [5])
        self.assertEqual(self.box(), [rows[5:]])
        self.assertEqual(self.pushes, [])

    def test_a_reaction_that_replies_takes_what_fits_from_the_outbox_first(self):
        outbox.hold("U1", [text("result 1")])
        outbox.hold("U1", [text("question", buttons=True)])   # 以按钮收尾：不补在前面，留给【查看结果】
        with line.batch("U1", "tok"):
            line.reply("tok", [text("menu", buttons=True)])
        self.assertEqual(self.replies, [("tok", [text("result 1"), text("menu", buttons=True)])])
        self.assertEqual(self.box(), [[text("question", buttons=True)]])

    def test_what_cannot_be_put_first_gets_a_view_result_button_on_the_reply(self):
        """主会话 12-18：箱子里以按钮收尾的（如 DMS 编辑页回落存进来的卡）补不到前面时，回话最后一条挂【查看结果】，入口看得见。"""
        outbox.hold("U1", [text("card", buttons=True)])
        with line.batch("U1", "tok"):
            line.reply("tok", [text("menu")])
        (token, sent), = self.replies
        self.assertEqual(sent[-1]["text"], "menu")
        self.assertEqual(sent[-1]["quickReply"]["items"][0]["action"]["data"], "a=line_outbox")
        self.assertEqual(self.box(), [[text("card", buttons=True)]])

    def test_an_empty_box_adds_no_button(self):
        with line.batch("U1", "tok"):
            line.reply("tok", [text("menu")])
        self.assertEqual(self.replies, [("tok", [text("menu")])])

    def test_the_same_message_already_in_the_reply_is_not_repeated(self):
        outbox.hold("U1", [text("Succeeded · IV01")])
        with line.batch("U1", "tok"):
            line.reply("tok", [text("Succeeded · IV01")])
        self.assertEqual(self.replies, [("tok", [text("Succeeded · IV01")])])
        self.assertEqual(self.box(), [])

    def test_the_question_of_the_reply_is_not_left_behind_in_the_box(self):
        """箱子里存着的是同一道题（按钮一样）、文字不同的那句「排队中」：回话末尾已是这道题，不留着过后再出来。"""
        question = text("question", buttons=True)
        outbox.hold("U1", [{**question, "text": "line.queue.waiting"}])
        self.assertEqual(outbox.take("U1", 4, skip=[question]), [])
        self.assertEqual(self.box(), [])
        outbox.hold("U1", [text("Succeeded · IV01", buttons=True)])     # 结果带着一样的通用按钮：没告诉过，留着
        self.assertEqual(outbox.take("U1", 4, skip=[question]), [])
        self.assertEqual(self.box(), [[text("Succeeded · IV01", buttons=True)]])

    def test_a_question_nobody_saw_is_withdrawn_once(self):
        question, other = text("question", buttons=True), {**text("other"), "quickReply": {"items": [
            {"action": {"type": "postback", "data": "a=other"}}]}}
        outbox.hold("U1", [text("result")])
        outbox.hold("U1", [text("card"), question])
        self.assertEqual(outbox.withdraw("U1", other), [])            # 别的题：不动
        self.assertEqual(outbox.withdraw("U1", text("result")), [])   # 不是题：不动
        self.assertEqual(outbox.withdraw("U1", {**question, "text": "line.queue.waiting"}), [text("card"), question])  # 认按钮，整条取出
        self.assertEqual(outbox.withdraw("U1", question), [])
        self.assertEqual(self.box(), [[text("result")]])

    def test_a_reaction_that_says_nothing_leaves_the_outbox_alone(self):
        outbox.hold("U1", [text("result")])
        with line.batch("U1", "tok"):
            pass
        self.assertEqual(self.replies, [])
        self.assertEqual(self.box(), [[text("result")]])

    def test_view_result_pages_the_outbox_in_order(self):
        for index in range(6):
            outbox.hold("U1", [text(f"card {index}")])
        event = {"type": "postback", "replyToken": "t1", "source": {"userId": "U1"}, "postback": {"data": "a=line_outbox"}}
        with patch.object(line, "user_language", return_value="th"), patch.object(line.frappe, "get_hooks", return_value=[]):
            with line.batch("U1", "t1"):
                self.assertTrue(line._dispatch(event))
        (token, page), = self.replies
        self.assertEqual([m["text"] for m in page[:4]], ["card 0", "card 1", "card 2", "card 3"])
        self.assertEqual(page[4]["quickReply"]["items"][0]["action"]["data"], "a=line_outbox&n=2")
        self.assertEqual(self.box(), [[text("card 4")], [text("card 5")]])

    def test_entries_of_a_rebound_account_are_dropped(self):
        outbox.hold("U1", [text("old account")])
        self.account = "b@x"
        self.assertEqual(outbox.view("U1"), [text("Nothing to show")])

    def test_view_while_still_working_says_entering_with_the_button(self):
        outbox.expect("U1", "k1")
        self.assertEqual(outbox.view("U1"), outbox.waiting_messages())
        outbox.done("U1", "k1")
        self.assertEqual(outbox.view("U1"), [text("Nothing to show")])


class AnsweredQuestionTest(Base):
    """题已经不在问了（答完、票取消、会话过期），箱子里还带着它按钮的话不再出（D-133，12-27 三星真机：题早答完，十几分钟后取消另一张，
    「已取消」下面还挂【查看结果】，点开是「排队中」+ 过期的题按钮）。ERP、Cowork 同一条路；没声明题按钮的产品（DMS）不动。"""

    QUEUED = "line.queue.waiting"

    def setUp(self):
        super().setUp()
        self.open = None  # 产品此刻在等答的题
        self.asked_as = []
        hooks = {"pearnly_line_question_actions": ["precheck", "erp_item"], "pearnly_line_open_question": ["product.with_question"]}

        def with_question(user, messages):
            self.asked_as.append((user, line.frappe.local.session.user))
            if isinstance(self.open, Exception):
                raise self.open
            return [*messages, *([self.open] if self.open else [])]

        self.enterContext(patch.object(line.frappe, "get_hooks", side_effect=lambda name=None: hooks.get(name) or []))
        self.enterContext(patch.object(line.frappe, "get_attr", side_effect=lambda path: with_question))
        self.enterContext(patch.object(line.frappe, "set_user", side_effect=lambda user: setattr(line.frappe.local.session, "user", user)))
        self.hooks = hooks

    @staticmethod
    def ask(value, *data):
        return {"type": "text", "text": value, "quickReply": {"items": [
            {"type": "action", "action": {"type": "postback", "label": "x", "data": row}} for row in data]}}

    def react(self, token, *messages):
        with line.batch("U1", token):
            line.reply(token, list(messages))
        return self.replies[-1][1]

    def view(self, token="v1"):
        with patch.object(line, "user_language", return_value="th"):
            self.assertTrue(line._outbox_view({"type": "postback", "replyToken": token, "source": {"userId": "U1"},
                                               "postback": {"data": "a=line_outbox"}}))
        return self.replies[-1][1]

    def test_queued_of_an_answered_question_leaves_no_view_result_behind(self):
        outbox.hold("U1", [self.ask(self.QUEUED, "a=precheck&b=t1&n=3&q=x&k=0")])
        self.assertEqual(self.react("t1", text("Cancelled")), [text("Cancelled")])
        self.assertEqual(self.box(), [])
        self.assertEqual(self.asked_as, [("U1", "a@x")])

    def test_queued_of_an_earlier_question_goes_when_the_next_one_is_asked(self):
        outbox.hold("U1", [self.ask(self.QUEUED, "a=precheck&b=t1&n=3&q=x&k=0")])
        following = self.ask("Select the unit", "a=precheck&b=t1&n=4&q=u&k=0")
        self.assertEqual(self.react("t1", following), [following])
        self.assertEqual((self.box(), self.asked_as), ([], []))  # 回话末尾就是在问的题：不必再问产品

    def test_a_card_held_with_an_answered_question_still_comes_without_the_dead_buttons(self):
        outbox.hold("U1", [text("first")])
        outbox.hold("U1", [text("card"), self.ask("Select the unit", "a=erp_item&d=1&v=each")])
        outbox.hold("U1", [text("last")])
        self.assertEqual(self.react("t1", text("Cancelled")), [text("first"), text("card"), text("last"), text("Cancelled")])

    def test_view_result_shows_the_question_being_asked_instead_of_the_answered_one(self):
        outbox.hold("U1", [text("card"), self.ask("Old question", "a=precheck&b=t1&n=3&q=x&k=0")])
        self.open = self.ask("Select the unit", "a=precheck&b=t1&n=4&q=u&k=0")
        self.assertEqual(self.view(), [text("card"), self.open])
        outbox.hold("U1", [self.ask(self.QUEUED, "a=precheck&b=t1&n=3&q=x&k=0")])
        self.assertEqual(self.view("v2"), [self.open])
        self.open = None
        self.assertEqual(self.view("v3"), [text("Nothing to show")])

    def test_the_open_question_and_a_continue_button_that_still_works_are_kept(self):
        self.open = self.ask("Select the unit", "a=precheck&b=t1&n=4&q=u&k=0")
        outbox.hold("U1", [text("card"), self.open])
        self.assertEqual(self.react("t1", text("Saved")), [{**text("Saved"), "quickReply": outbox.button()}])
        self.assertEqual(self.view(), [text("card"), self.open])
        self.open = self.ask("2 more", "a=erp_item&v=more&n=2")
        reading = self.ask("Reading", "a=erp_item&v=more&n=r")  # 等主档那句的【继续】：张数不同也照样能接着办
        outbox.hold("U1", [reading])
        self.assertEqual(self.view("v2"), [reading])

    def test_other_buttons_are_never_dropped_and_a_failed_look_up_keeps_everything(self):
        other = self.ask("Choose the date", "a=col&s=date")
        outbox.hold("U1", [other])
        self.react("t1", text("Cancelled"))
        self.assertEqual((self.box(), self.asked_as), ([[other]], []))
        queued = self.ask(self.QUEUED, "a=precheck&b=t1&n=3&q=x&k=0")
        outbox.hold("U2", [queued])
        self.open = RuntimeError("database")
        with line.batch("U2", "t2"):
            line.reply("t2", [text("Cancelled")])
        self.assertEqual(self.box("U2"), [[queued]])
        self.hooks.clear()  # DMS：没声明题按钮
        with line.batch("U2", "t3"):
            line.reply("t3", [text("Cancelled")])
        self.assertEqual(self.box("U2"), [[queued]])

    def test_a_question_put_in_while_this_event_is_handled_is_left_for_the_next_one(self):
        """处理这次事件时后台刚放进来的题：本次事务可能还读不到它的会话，不拿旧会话判它过期。"""
        queued = self.ask("Select the unit", "a=precheck&b=t2&n=1&q=u&k=0")
        with line.batch("U1", "t1"):
            line.reply("t1", [text("Cancelled")])
            outbox.hold("U1", [queued])
        self.assertEqual(self.box(), [[queued]])

    def test_the_products_declare_every_question_button(self):
        for app, actions in {"pearnly_erp_portal": ("integrations/line_items.py", ["precheck", "erp_item"]),
                             "pearnly_cowork": ("line/items.py", ["precheck", "cowork_item"])}.items():
            root = ROOT / "apps" / app / app
            self.assertIn(f"pearnly_line_question_actions = {json.dumps(actions[1])}", (root / "hooks.py").read_text(encoding="utf-8"))
            self.assertIn(f'ACTION = "{actions[1][1]}"', (root / actions[0]).read_text(encoding="utf-8"))
        from pearnly_core.write_precheck import line_ask

        self.assertEqual(line_ask.ACTION, "precheck")


class Keeping(Base):
    """别处看不到的结果留 90 天（用户 12-26），网页列表里看得到的留 7 天（`line_ui.outbox` 文件头）。"""

    def later(self, seconds):
        now = outbox.time.time()
        return patch.object(outbox.time, "time", return_value=now + seconds)

    def ttl(self, user="U1"):
        return getattr(self.store, "ttl", {}).get("site|" + outbox._BOX + user, "unset")

    def test_a_result_seen_nowhere_else_is_kept_for_ninety_days(self):
        outbox.hold("U1", [text("ERP ticket card")])
        self.assertEqual((self.ttl(), outbox.LASTING_SECONDS), (90 * 86400, 90 * 86400))
        with self.later(outbox.LASTING_SECONDS + 60):
            self.assertEqual(outbox.count("U1"), 0)
        with self.later(outbox.LASTING_SECONDS - 60):
            self.assertEqual(outbox.count("U1"), 1)
            self.assertEqual(outbox.view("U1"), [text("ERP ticket card")])

    def test_an_entry_from_before_the_limit_counts_from_when_it_was_put_in(self):
        """12-26 之前放进的没写期限：从放进那一刻算 90 天；再放新的时到期的顺手去掉。"""
        now = outbox.time.time()
        full = "site|" + outbox._BOX + "U1"
        for days in (91, 89):
            self.store.execute_command("RPUSH", full, json.dumps({"messages": [text(str(days))], "by": "a@x",
                                                                  "at": now - days * 86400, "until": None}))
        self.assertEqual(outbox.count("U1"), 1)
        outbox.hold("U1", [text("new")], lasting=False)
        self.assertEqual(self.box(), [[text("89")], [text("new")]])
        self.assertAlmostEqual(self.ttl(), outbox.KEEP_SECONDS, delta=2)

    def test_putting_an_entry_back_does_not_start_its_time_again(self):
        outbox.hold("U1", [text("old")])
        with self.later(80 * 86400):
            taken = []
            outbox.take("U1", 5, entries=taken)
            outbox.restore("U1", taken)
            self.assertAlmostEqual(self.ttl(), 10 * 86400, delta=2)

    def test_a_result_on_a_web_list_expires_after_the_keep_time(self):
        outbox.hold("U1", [text("Cowork card")], lasting=False)
        self.assertEqual(self.ttl(), outbox.KEEP_SECONDS)
        with self.later(outbox.KEEP_SECONDS - 60):
            self.assertEqual(outbox.count("U1"), 1)
        with self.later(outbox.KEEP_SECONDS + 60):
            self.assertEqual(outbox.count("U1"), 0)
            self.assertEqual(outbox.view("U1"), [text("Nothing to show")])

    def test_one_lasting_entry_keeps_the_whole_box_and_expired_ones_are_skipped(self):
        outbox.hold("U1", [text("Cowork card")], lasting=False)
        outbox.hold("U1", [text("ERP ticket card")])
        self.assertEqual(self.ttl(), outbox.LASTING_SECONDS)
        with self.later(outbox.KEEP_SECONDS + 60):
            self.assertEqual(outbox.count("U1"), 1)
            with line.batch("U1", "tok"):
                line.reply("tok", [text("menu", buttons=True)])
        self.assertEqual(self.replies, [("tok", [text("ERP ticket card"), text("menu", buttons=True)])])

    def test_the_rest_of_a_page_keeps_its_own_expiry(self):
        outbox.hold("U1", [text(f"part {index}") for index in range(6)], lasting=False)
        page = outbox.view("U1")
        self.assertEqual(page[-1]["quickReply"]["items"][0]["action"]["data"], "a=line_outbox&n=1")
        (row,) = self.store.lists["site|" + outbox._BOX + "U1"]
        self.assertIsNotNone(json.loads(row)["until"])

    def test_a_failed_reply_puts_the_taken_entries_back_unchanged(self):
        """code-review 12-18：补在回话前面的原条，回复没发出去时原样放回最前面（期限、操作账号不变），这次的回话排后面。"""
        outbox.hold("U1", [text("Cowork card")], lasting=False)
        before = self.store.lists["site|" + outbox._BOX + "U1"][0]
        line.frappe.local.session = types.SimpleNamespace(user="Guest")
        with line.batch("U1", "dead"):
            line.reply("dead", [text("menu")])
        rows = self.store.lists["site|" + outbox._BOX + "U1"]
        self.assertEqual(json.loads(rows[0]), json.loads(before))
        self.assertEqual(self.box(), [[text("Cowork card")], [text("menu")]])
        self.assertEqual(self.pushes, [])

    def test_erp_question_is_carried_once_at_the_end_of_one_event(self):
        """code-review 12-18：ERP 同一事件里回了两次，等答的题只在最后带一次（webhook 整段合成一次发）。"""
        try:
            from pearnly_erp_portal.integrations import line_out
        except ImportError as exc:
            self.skipTest(str(exc))
        question = text("question", buttons=True)
        with patch.object(line_out, "_waiting", return_value=True), \
                patch("pearnly_erp_portal.integrations.line_questions.open_question", return_value=question), \
                line_out.receiving("U1"), line.batch("U1", "tok"):
            line_out.reply("tok", [text("reason")])
            line_out.reply("tok", [text("menu")])
        self.assertEqual(self.replies, [("tok", [text("reason"), text("menu"), question])])

    def test_erp_webhook_replies_take_the_outbox_first_like_cowork_and_dms(self):
        """主会话 12-18 决定 ①：ERP 的 webhook 也经共用合并发送块，任何要回话的动作先放出待取箱（同 Cowork、DMS）。"""
        try:
            from pearnly_erp_portal.integrations import handlers, line_out
        except ImportError as exc:  # 裸 python3 没有 ERP 依赖：候选检查在镜像里跑
            self.skipTest(str(exc))
        outbox.hold("U1", [text("ERP ticket card")])
        event = {"type": "message", "replyToken": "tok", "source": {"userId": "U1"}, "message": {"type": "text", "text": "x"}}
        with patch.object(handlers.line, "user_language", return_value="th"), \
                patch.object(handlers.line_menu, "ensure"), patch.object(handlers.intake, "channel_language", return_value="th"), \
                patch.object(line_out, "_with_question", side_effect=lambda user, messages: list(messages)), \
                patch.object(handlers, "_handle", side_effect=lambda event: line_out.reply("tok", [text("menu", buttons=True)])):
            handlers.handle(event)
        self.assertEqual(self.replies, [("tok", [text("ERP ticket card"), text("menu", buttons=True)])])
        self.assertEqual(self.box(), [])


class AfterChanges(Base):
    """评估 3.1–3.5 的「改后」消息顺序（共用层这一段；产品的接法在各自用例里）。"""

    def start(self, key, token):
        return receipt.start(key, "U1", token, outbox.waiting_messages(), expect=True)

    def test_3_1_recognition_slower_than_the_token_says_entering_then_view_result(self):
        self.start("cowork:recog:1", "t1")
        self.timers.pop()()                                     # 55 秒到：还没识别完
        self.assertEqual(self.replies, [("t1", outbox.waiting_messages())])
        receipt.deliver("cowork:recog:1", "U1", [text("card 1")])   # 80 秒识别完：不推，进待取箱
        self.assertEqual(self.pushes, [])
        self.assertEqual(outbox.view("U1"), [text("card 1")])      # 点【查看结果】
        self.start("cowork:recog:2", "t2")
        receipt.deliver("cowork:recog:2", "U1", [text("card 2")])   # 30 秒就好：直接用令牌回
        self.assertEqual(self.replies[-1], ("t2", [text("card 2")]))
        self.timers.pop()()                                     # 计时到点：已回过，不回兜底
        self.assertEqual(len(self.replies), 2)

    def test_3_2_several_documents_sharing_one_token(self):
        for name in ("a", "b", "c"):
            self.start(f"cowork:recog:{name}", "t1")
        receipt.deliver("cowork:recog:a", "U1", [text("card a")])
        self.assertEqual(self.replies, [("t1", [text("card a")] + outbox.waiting_messages())])  # 其余还在做：带「录入中」+【查看结果】
        receipt.deliver("cowork:recog:b", "U1", [text("card b")])   # 令牌用过了：进待取箱
        for fire in self.timers:
            fire()                                              # 到点的兜底都回不了（令牌已用），不推
        receipt.deliver("cowork:recog:c", "U1", [text("card c")])
        self.assertEqual(self.pushes, [])
        self.assertEqual(outbox.view("U1"), [text("card b"), text("card c")])

    def test_3_4_voucher_slower_than_the_token_gives_its_reply_to_view_result(self):
        self.start("erp:voucher:9", "t1")
        self.timers.pop()()
        self.assertEqual(receipt.claim("erp:voucher:9", "U1"), "")   # 取图存好时令牌已用于兜底
        with line.batch("U1", ""):                               # 接着问下一步：没有令牌，进待取箱
            line.reply_or_push("U1", [text("Choose the next step", buttons=True)], "")
        self.assertEqual(self.pushes, [])
        self.assertEqual(outbox.view("U1"), [text("Choose the next step", buttons=True)])

    def test_3_5_late_failure_is_pushed_but_late_success_waits(self):
        results = {"fail": [text("Failed · reason")], "ok": {"hold": [text("Succeeded · IV01")]}}
        for name in ("fail", "ok"):
            self.store.values[self.store.make_key(receipt._OWED + name)] = json.dumps(
                {"to": "U1", "owed": "owed.fn", "args": {"name": name}, "user": "", "lang": ""})
        with patch.object(receipt.frappe, "get_attr", return_value=lambda name: results[name]), \
                patch.object(receipt.frappe, "set_user"):
            receipt.resume_owed("fail")
            receipt.resume_owed("ok")
        self.assertEqual([rows for _url, _key, rows in self.pushes], [[text("Failed · reason")]])
        self.assertEqual(self.box(), [[text("Succeeded · IV01")]])


class Fill(unittest.TestCase):
    def test_a_document_ending_with_its_own_button_ends_the_page(self):
        queue = [[text("reading", buttons=True)], [text("card")]]
        page, carry = more.fill([], lambda: queue.pop(0), lambda: False, lambda: len(queue), str)
        self.assertEqual(page, [text("reading", buttons=True)])
        self.assertIsNone(carry)
        self.assertEqual(len(queue), 1)


if __name__ == "__main__":
    unittest.main()
