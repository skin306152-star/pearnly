"""LINE 上要等结果的动作（``pearnly_core.line_ui.receipt``，用户 11-22）：先三个点，结果到了用这次的回复令牌回结果，等不到回兜底。

断言的是应有状态：结果先到 → 计时线程到点不回；计时先到 → 结果回不了（settle 回 False）；同一动作只回一次、令牌只用一次；
又点了一次（同一个键新一轮）旧计时器不抢新一轮的；叫醒只在有人在等、登记了接着回的函数时排任务；接着回的函数回 None 就继续等；
loading 开满 60 秒、兜底在第 55 秒（原生动画到头前，用户 11-23）；记不下「待回」当场回兜底。计时器换成不睡的假计时器，不真等。

守门（:class:`ProcessWordsGuard`）：ERP / Cowork 的 LINE 处理器拿到结果之前不回过程文字（录入中、正在读取…）——这些词条只许出现在
交给 ``line_receipt.start`` 的兜底消息里（登记的兜底函数与它们的调用方），或【查看结果】答此刻状态的地方。状态词表：网页
（`transactions.js`、`collections.js`）与 LINE 回执同一张（:class:`StatusWordTables`）。

替身 frappe（内存 Redis、记录排的任务）、替身 LINE 传输层，不连库、不出网。

    python3 tests/test_line_receipt.py
"""
import contextlib
import json
import sys
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))


class Redis:
    """不淘汰 Redis 的替身：set / get / getdel（原子取走）/ sadd / smembers / expire。"""

    def __init__(self):
        self.values, self.sets, self.broken, self.lives = {}, {}, False, {}

    def make_key(self, key):
        return "site|" + key

    def set(self, key, value, ex=None, nx=False):
        if self.broken:
            raise ConnectionError("redis down")
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def getdel(self, key):
        return self.values.pop(key, None)

    # 同 Frappe RedisWrapper：sadd / smembers 自己加站点前缀；set / get / expire / ttl 是 redis 原生的、传什么用什么
    def sadd(self, key, member):
        self.sets.setdefault(self.make_key(key), set()).add(member)

    def smembers(self, key):
        return set(self.sets.get(self.make_key(key), ()))

    def expire(self, key, seconds):
        self.lives[key] = seconds
        return True

    def ttl(self, key):
        return self.lives.get(key, -1 if key in self.sets else -2)

    def delete(self, key):
        return 1 if self.values.pop(key, None) is not None else 0

    def execute_command(self, name, key, *args):
        """待取箱（`line_ui.outbox`，12-18）用到的几条原生命令。"""
        rows = self.values.setdefault(key, []) if name in ("RPUSH", "LPUSH", "LPOP", "LLEN") else None
        if name == "RPUSH":
            rows.append(args[0])
        elif name == "LPUSH":
            rows.insert(0, args[0])
        elif name == "LPOP":
            return rows.pop(0) if rows else None
        elif name == "LLEN":
            return len(rows)
        elif name in ("HSET", "HDEL", "HGETALL"):
            table = self.values.setdefault(key, {})
            if name == "HSET":
                table[args[0]] = str(args[1])
            elif name == "HDEL":
                table.pop(args[0], None)
            else:
                return dict(table)
        return 1

    def exists(self, *names):
        # 同 Frappe ``RedisWrapper.exists``：自己再 make_key 一次（传已加前缀的完整键就查不到，12-04 真机 #5 的根因）
        return sum(int(self.make_key(name) in self.values) for name in names)


REDIS = Redis()
ENQUEUED, ERRORS = [], []
frappe = types.ModuleType("frappe")
frappe.local = types.SimpleNamespace(lang="zh")
frappe.session = types.SimpleNamespace(user="a@x")
frappe.enqueue = lambda path, **kwargs: ENQUEUED.append((path, kwargs))
frappe.set_user = lambda user: setattr(frappe.session, "user", user)
frappe.get_attr = lambda path: RESUMERS[path]


class Db:
    """数据库的替身：提交后才跑登记的回调（同 Frappe ``CallbackManager``：跑的时候新加的接着跑），回滚就丢掉。``steps`` 记次序。"""

    def __init__(self):
        self.steps, self.queue = [], []
        self.after_commit = types.SimpleNamespace(add=self.queue.append)

    def commit(self):
        self.steps.append("commit")
        while self.queue:
            self.queue.pop(0)()

    def rollback(self):
        self.steps.append("rollback")
        self.queue.clear()


frappe.db = Db()
frappe.log_error = lambda **kwargs: ERRORS.append(kwargs)
frappe._ = lambda text, *a, **k: text
frappe.get_traceback = lambda *a, **k: "tb"
HOOKS = {}
frappe.get_hooks = lambda name=None: HOOKS.get(name, [])
sys.modules["frappe"] = frappe


class Line(types.ModuleType):
    """`pearnly_core.line` 的记录器：回复、三个点、给计时线程用的回复都记下；同一张令牌回第二次算被拒。"""

    def __init__(self):
        super().__init__("pearnly_core.line")
        self.reset()

    def reset(self):
        self.sent, self.loading, self.used, self.pushed = [], [], set(), []

    def push(self, to, messages, retry_key="", allow=""):
        self.pushed.append((to, messages, retry_key))
        return True

    def _send(self, token, messages):
        if token in self.used:
            return False  # LINE：用过的令牌被拒
        self.used.add(token)
        self.sent.append((token, messages))
        return True

    def reply(self, token, messages):
        return self._send(token, messages)

    def reply_sender(self, token):
        return lambda messages: self._send(token, messages)

    def start_loading(self, user_id, seconds=30):
        self.loading.append((user_id, seconds))
        return True


LINE = Line()
state = types.ModuleType("pearnly_core.execution.state")
state.store = lambda: REDIS
language = types.ModuleType("pearnly_core.execution.language")
language.use = lambda lang: contextlib.nullcontext(lang)
sys.modules.update({"pearnly_core.line": LINE, "pearnly_core.execution.state": state,
                    "pearnly_core.execution.language": language})
import pearnly_core  # noqa: E402
import pearnly_core.execution  # noqa: E402

pearnly_core.line = LINE
pearnly_core.execution.state, pearnly_core.execution.language = state, language
from pearnly_core.line_ui import receipt as line_receipt  # noqa: E402

RESUMERS = {}


class Timers:
    """不睡的计时器：start 只记下，测试里 ``fire()`` 才到点。"""

    def __init__(self):
        self.made = []

    def __call__(self, seconds, function):
        timer = types.SimpleNamespace(seconds=seconds, function=function, daemon=False, started=False)
        timer.start = lambda: setattr(timer, "started", True)
        self.made.append(timer)
        return timer

    def fire(self, index=-1):
        self.made[index].function()


FALLBACK = [{"type": "text", "text": "录入中"}]
RESULT = [{"type": "text", "text": "成功 · RE-1"}]


class LineReceiptTest(unittest.TestCase):
    def setUp(self):
        REDIS.values.clear()
        REDIS.sets.clear()
        REDIS.lives.clear()
        REDIS.broken = False
        LINE.reset()
        frappe.db.steps.clear()
        frappe.db.queue.clear()
        ENQUEUED.clear()
        ERRORS.clear()
        RESUMERS.clear()
        self.timers = Timers()
        self.original = line_receipt.Timer
        line_receipt.Timer = self.timers
        self.addCleanup(setattr, line_receipt, "Timer", self.original)

    def test_the_result_first_means_the_timer_sends_nothing(self):
        self.assertTrue(line_receipt.start("erp:col:RC-1", "U1", "tok-1", FALLBACK))
        self.assertEqual(LINE.loading, [("U1", 60)])
        self.assertTrue(self.timers.made[0].daemon and self.timers.made[0].started)
        self.assertEqual(self.timers.made[0].seconds, line_receipt.WAIT_SECONDS)
        self.assertTrue(line_receipt.pending("erp:col:RC-1"))
        self.assertTrue(line_receipt.settle("erp:col:RC-1", RESULT))
        self.assertFalse(line_receipt.pending("erp:col:RC-1"))
        self.timers.fire()
        self.assertEqual(LINE.sent, [("tok-1", RESULT)])

    def test_every_background_result_ends_with_the_question_still_waiting(self):
        """12-22 三星真机：点另一张卡的「保存」，结果回来成了最后一条，在等答的题的按钮没了。三条后台出口（settle、deliver、欠条推送）
        都在末尾重带；进待取箱的不带；末尾本身在等人点的、满 5 条的不带；只打开网页的【编辑】不算题。"""
        question = {"type": "text", "text": "Q", "quickReply": {"items": [{"action": {"type": "postback", "data": "x"}}]}}
        edit = {"type": "text", "text": "失败", "quickReply": {"items": [{"action": {"type": "uri", "uri": "https://t"}}]}}
        HOOKS["pearnly_line_open_question"] = ["product.with_question"]
        self.addCleanup(HOOKS.clear)
        RESUMERS["product.with_question"] = lambda to, messages: [*messages, question] if to == "U1" else messages
        for index, (sent, expected) in enumerate(((RESULT, [*RESULT, question]), ([edit], [edit, question]),
                                                  ([question], [question]), (RESULT * 5, RESULT * 5))):
            line_receipt.start(f"k{index}", "U1", f"tok-{index}", FALLBACK)
            line_receipt.settle(f"k{index}", sent)
            self.assertEqual(LINE.sent[-1], (f"tok-{index}", expected))
        line_receipt.start("d1", "U1", "tok-d1", FALLBACK)
        line_receipt.deliver("d1", "U1", RESULT)
        self.assertEqual(LINE.sent[-1], ("tok-d1", [*RESULT, question]))
        with unittest.mock.patch("pearnly_core.line_ui.outbox.hold", return_value=True) as hold:
            line_receipt.deliver("d2", "U1", RESULT)  # 兜底回过了：进待取箱
        self.assertEqual(hold.call_args.args, ("U1", RESULT))
        RESUMERS["product.owed"] = lambda **kwargs: [edit]
        line_receipt.start("o1", "U1", "tok-o1", FALLBACK, owed="product.owed", args={"name": "RC"})
        self.timers.fire()
        line_receipt.resume_owed("o1")
        self.assertEqual(LINE.pushed[-1][1], [edit, question])
        RESUMERS["product.with_question"] = lambda *a: 1 / 0  # 重带出错不挡结果
        line_receipt.start("e1", "U1", "tok-e1", FALLBACK)
        self.assertTrue(line_receipt.settle("e1", RESULT))
        self.assertEqual(LINE.sent[-1], ("tok-e1", RESULT))

    def test_the_timer_first_means_the_result_is_not_sent(self):
        line_receipt.start("erp:col:RC-1", "U1", "tok-1", FALLBACK)
        self.timers.fire()
        self.assertFalse(line_receipt.settle("erp:col:RC-1", RESULT))
        self.assertEqual(LINE.sent, [("tok-1", FALLBACK)])

    def test_only_one_answer_and_the_token_is_used_once(self):
        line_receipt.start("k", "U1", "tok-1", FALLBACK)
        self.assertTrue(line_receipt.settle("k", RESULT))
        self.assertFalse(line_receipt.settle("k", RESULT))
        self.timers.fire()
        self.assertEqual([token for token, _messages in LINE.sent], ["tok-1"])

    def test_a_new_round_on_the_same_key_is_not_taken_by_the_old_timer(self):
        line_receipt.start("k", "U1", "tok-1", FALLBACK)
        line_receipt.start("k", "U1", "tok-2", FALLBACK)
        self.timers.fire(0)  # 第一轮的计时器到点：不是它那一轮，不回、还给第二轮
        self.assertEqual(LINE.sent, [])
        self.assertTrue(line_receipt.pending("k"))
        self.assertTrue(line_receipt.settle("k", RESULT))
        self.assertEqual(LINE.sent, [("tok-2", RESULT)])

    def test_nothing_starts_without_a_token_or_a_key(self):
        self.assertFalse(line_receipt.start("k", "U1", "", FALLBACK))
        self.assertFalse(line_receipt.start("", "U1", "tok", FALLBACK))
        self.assertEqual((LINE.loading, self.timers.made), ([], []))

    def test_forget_ends_a_wait_without_any_reply(self):
        # DMS 11-23：任务做完、没有要说的，取走「待回」，到点不回兜底
        self.assertTrue(line_receipt.start("dms:a", "U1", "tok-f", FALLBACK))
        self.assertTrue(line_receipt.forget("dms:a"))
        self.assertFalse(line_receipt.pending("dms:a"))
        self.assertFalse(line_receipt.forget("dms:a"))
        self.timers.fire()
        self.assertEqual(LINE.sent, [])

    def test_loading_runs_the_full_sixty_seconds_and_the_fallback_comes_before_it_ends(self):
        # 用户 11-23：原生动画到头前还没结果才兜底；令牌实测 55 秒仍送达，「待回」要活过兜底那一刻
        self.assertEqual((line_receipt.LOADING_SECONDS, line_receipt.WAIT_SECONDS), (60, 55))
        self.assertLess(line_receipt.WAIT_SECONDS, line_receipt.LOADING_SECONDS)
        self.assertGreater(line_receipt.LIFE_SECONDS, line_receipt.WAIT_SECONDS)

    def test_when_the_wait_cannot_be_noted_the_fallback_is_sent_at_once(self):
        REDIS.broken = True
        self.assertTrue(line_receipt.start("k", "U1", "tok-1", FALLBACK))
        self.assertEqual(LINE.sent, [("tok-1", FALLBACK)])
        self.assertEqual(self.timers.made, [])

    def test_wake_queues_a_resume_only_while_someone_waits_with_a_resumer(self):
        line_receipt.wake("k")
        line_receipt.start("k", "U1", "tok-1", FALLBACK)
        line_receipt.wake("k")  # 没登记接着回的函数：等兜底
        frappe.db.commit()
        self.assertEqual(ENQUEUED, [])
        line_receipt.start("k2", "U1", "tok-2", FALLBACK, resume="product.resume", args={"name": "RC-1"},
                           topics=["cc-request:erp_masters:B1"])
        job = ("pearnly_core.line_ui.receipt.resume", {"queue": "short", "enqueue_after_commit": True, "key": "k2"})
        line_receipt.wake("k2")
        self.assertEqual(ENQUEUED, [])  # 提交之后才看有没有人在等、才排
        frappe.db.commit()
        self.assertEqual(ENQUEUED, [job])
        line_receipt.wake_topic("cc-request:erp_masters:B1")
        line_receipt.wake_topic("cc-request:other")
        frappe.db.commit()
        self.assertEqual(ENQUEUED, [job, job])
        line_receipt.wake("k2")
        frappe.db.rollback()  # 结论没落成：不叫
        frappe.db.commit()
        self.assertEqual(len(ENQUEUED), 2)
        # 过期落在集合本身（12-04：之前 expire 落在另一个键上，主题集合永不过期）
        topic = REDIS.make_key("pearnly:line:receipt-topic:cc-request:erp_masters:B1")
        self.assertIn(topic, REDIS.sets)
        self.assertEqual(REDIS.lives.get(topic), line_receipt.LIFE_SECONDS)

    def test_a_result_that_lands_around_the_note_is_never_missed_by_both_sides(self):
        """12-28 D-198（三星真机：保存后立刻停下的单等满 55 秒）：结论写了还没提交时登记等待——提交后叫醒看得到；登记之前已提交——
        登记之后结束读视图再看一次就看得到。"""
        line_receipt.wake("k")  # 落库处：结论写了，还没提交
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume")
        frappe.db.commit()
        self.assertEqual([kwargs["key"] for _path, kwargs in ENQUEUED], ["k"])
        frappe.db.steps.clear()
        line_receipt.start("k2", "U1", "tok-2", FALLBACK, resume="product.resume")
        line_receipt.recheck("k2", lambda: frappe.db.steps.append("look") or RESULT)
        self.assertEqual(frappe.db.steps, ["commit", "look"])  # 先结束登记之前的读视图，再看
        self.assertEqual(LINE.sent, [("tok-2", RESULT)])
        line_receipt.start("k3", "U1", "tok-3", FALLBACK, resume="product.resume")
        line_receipt.recheck("k3", lambda: None)  # 还没好：接着等
        self.assertTrue(line_receipt.pending("k3"))
        ENQUEUED.clear()
        line_receipt.recheck("k3")  # 接着回的那一步要从头走：排一次短任务，由它自己判
        self.assertEqual([kwargs["key"] for _path, kwargs in ENQUEUED], ["k3"])

    def test_an_answer_already_given_by_the_second_look_is_not_kept_for_later_again(self):
        """登记之后、再看之前落库的：再看一次、叫醒的短任务都会来算。同一时刻只让一边算（收款退回的卡两边各出一张，回出去的那张可能已被
        另一张作废）；一边回了，另一边不再算、也不当成「兜底回过了」放进待取箱说第二遍。"""
        looked = []

        def resumer():
            line_receipt.recheck("k", lambda: looked.append(1) or RESULT)  # 短任务正在算：登记的一方不等、不另算
            return RESULT

        RESUMERS["product.resume"] = resumer
        with unittest.mock.patch("pearnly_core.line_ui.outbox.hold", return_value=True) as hold:
            line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume")
            line_receipt.resume("k")
            self.assertEqual((LINE.sent, hold.call_count, looked), ([("tok-1", RESULT)], 0, []))
            RESUMERS["product.resume"] = lambda: looked.append(2) or RESULT
            line_receipt.start("k", "U1", "tok-3", FALLBACK, resume="product.resume")
            line_receipt.recheck("k", lambda: RESULT)
            line_receipt.resume("k")  # 反过来：登记的一方已经回了，短任务不再算
            self.assertEqual((LINE.sent[-1], hold.call_count, looked), (("tok-3", RESULT), 0, []))
            LINE.used.add("tok-4")  # LINE 拒了这张令牌：结果进待取箱，不丢
            RESUMERS["product.resume"] = lambda: RESULT
            line_receipt.start("k", "U1", "tok-4", FALLBACK, resume="product.resume")
            line_receipt.resume("k")
            self.assertEqual(hold.call_args.args, ("U1", RESULT))
            self.assertFalse([key for key in REDIS.values if "receipt-turn" in key])  # 算完就放开
            RESUMERS["product.resume"] = lambda: self.timers.fire() or RESULT  # 真回过兜底的照旧进待取箱
            line_receipt.start("k", "U1", "tok-2", FALLBACK, resume="product.resume")
            line_receipt.resume("k")
            self.assertEqual((LINE.sent[-1], hold.call_args.args), (("tok-2", FALLBACK), ("U1", RESULT)))

    def test_an_error_in_the_second_look_leaves_the_wait(self):
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume")
        line_receipt.recheck("k", lambda: 1 / 0)
        self.assertEqual((len(ERRORS), line_receipt.pending("k"), LINE.sent), (1, True, []))

    def test_a_queue_that_is_down_does_not_fail_the_landing(self):
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume")
        line_receipt.wake("k")
        with unittest.mock.patch.object(frappe, "enqueue", side_effect=ConnectionError("queue down")):
            frappe.db.commit()  # 结果已落库：只是等到兜底，不报错

    def test_resume_runs_as_the_sender_and_settles_only_when_there_is_an_answer(self):
        seen = []
        answers = [None, RESULT]

        def resumer(name):
            seen.append((name, frappe.session.user))
            return answers.pop(0)

        RESUMERS["product.resume"] = resumer
        frappe.session.user = "a@x"
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume", args={"name": "RC-1"})
        frappe.session.user = "Administrator"  # 回执在电脑的请求 / 后台任务里
        line_receipt.resume("k")  # 还没好：不回，接着等
        self.assertEqual(LINE.sent, [])
        self.assertTrue(line_receipt.pending("k"))
        line_receipt.resume("k")
        self.assertEqual(LINE.sent, [("tok-1", RESULT)])
        self.assertEqual(seen, [("RC-1", "a@x"), ("RC-1", "a@x")])
        self.assertEqual(frappe.session.user, "Administrator")  # 做完还原
        self.timers.fire()
        self.assertEqual(len(LINE.sent), 1)

    def test_a_watch_without_a_reply_token_wakes_the_product_which_pushes_itself(self):
        """12-03 E11-B：识别完那一刻没有回复令牌：只登记等谁叫醒、叫醒后跑产品的函数（它自己推送、回 None）；没有三个点、没有兜底计时。"""
        seen = []
        RESUMERS["product.read_done"] = lambda name: seen.append((name, frappe.session.user))
        frappe.session.user = "a@x"
        self.assertTrue(line_receipt.watch("erp:intake-read:LI-1", "U1", resume="product.read_done", args={"name": "LI-1"},
                                           topics=["cc-request:erp_masters:B1"]))
        self.assertEqual((LINE.loading, self.timers.made), ([], []))
        frappe.session.user = "Administrator"
        line_receipt.wake_topic("cc-request:erp_masters:B1")
        frappe.db.commit()
        self.assertEqual([kwargs["key"] for _path, kwargs in ENQUEUED], ["erp:intake-read:LI-1"])
        line_receipt.resume("erp:intake-read:LI-1")
        self.assertEqual((seen, LINE.sent), ([("LI-1", "a@x")], []))
        # 同一主题上后来一个 70 秒的等待不把 10 分钟的挤短（12-03 审查）
        line_receipt.start("k-save", "U1", "tok-9", FALLBACK, resume="product.resume", topics=["cc-request:erp_masters:B1"])
        self.assertEqual(REDIS.ttl("site|" + line_receipt._TOPIC + "cc-request:erp_masters:B1"), line_receipt.WATCH_SECONDS)
        self.assertTrue(line_receipt.forget("erp:intake-read:LI-1"))
        self.assertFalse(line_receipt.watch("", "U1", resume="x"))
        self.assertFalse(line_receipt.watch("k", "U1", resume=""))
        REDIS.broken = True
        self.assertFalse(line_receipt.watch("k", "U1", resume="x"))  # 记不下：调用方照旧当场出

    def test_a_failing_resumer_is_logged_and_leaves_the_fallback(self):
        RESUMERS["product.resume"] = lambda **kwargs: 1 / 0
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume")
        line_receipt.resume("k")
        self.assertEqual(len(ERRORS), 1)
        self.timers.fire()
        self.assertEqual(LINE.sent, [("tok-1", FALLBACK)])

    def test_after_the_fallback_a_failure_is_pushed_once_and_a_success_is_not(self):
        # 12-03 NLT #6：兜底「录入中」之后失败了，收款员以为已入账。回过兜底的欠着结论：失败推送一次，成功不推
        answers = {"RC-1": [None, RESULT], "RC-2": [[]]}
        RESUMERS["product.owed"] = lambda name: answers[name].pop(0)
        for key, name, token in (("k1", "RC-1", "tok-1"), ("k2", "RC-2", "tok-2")):
            line_receipt.start(key, "U1", token, FALLBACK, resume="product.resume", owed="product.owed",
                               args={"name": name})
            self.timers.fire()
        self.assertTrue(line_receipt.owes("k1") and line_receipt.owes("k2"))
        found = json.loads(REDIS.values["site|pearnly:line:receipt-owed:k1"])
        self.assertEqual((found["token"], found["to"]), ("", "U1"))  # 令牌不留：之后只能推送
        line_receipt.wake("k1")  # 没人在等、欠着：排推送的短任务
        frappe.db.commit()
        self.assertEqual(ENQUEUED[-1][0], "pearnly_core.line_ui.receipt.resume_owed")
        line_receipt.resume_owed("k1")  # 还没结论：欠条留着
        self.assertEqual(LINE.pushed, [])
        self.assertTrue(line_receipt.owes("k1"))
        line_receipt.resume_owed("k1")
        self.assertEqual([(to, messages) for to, messages, _key in LINE.pushed], [("U1", RESULT)])
        self.assertEqual(LINE.pushed[0][2], line_receipt.retry_key("k1", RESULT))  # 去重键：重跑也只算一条
        self.assertFalse(line_receipt.owes("k1"))
        line_receipt.resume_owed("k1")  # 销过账：不再推
        line_receipt.resume_owed("k2")  # 成功：不推，销账
        self.assertEqual(len(LINE.pushed), 1)
        self.assertFalse(line_receipt.owes("k2"))
        ENQUEUED.clear()
        line_receipt.wake("k2")
        frappe.db.commit()
        self.assertEqual(ENQUEUED, [])

    def test_no_debt_without_an_owed_function_or_when_the_result_came_in_time(self):
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume")
        self.timers.fire()
        self.assertFalse(line_receipt.owes("k"))  # 没登记 owed：和以前一样，下次进入时告诉
        line_receipt.start("k2", "U1", "tok-2", FALLBACK, owed="product.owed")
        line_receipt.settle("k2", RESULT)
        self.timers.fire()
        self.assertFalse(line_receipt.owes("k2"))  # 结论赶上了回复：不欠

    def test_a_result_told_another_way_drops_the_debt(self):
        RESUMERS["product.owed"] = lambda name: RESULT
        line_receipt.start("k", "U1", "tok-1", FALLBACK, owed="product.owed", args={"name": "RC-1"})
        self.timers.fire()
        self.assertTrue(line_receipt.drop_owed("k"))  # 点了【查看结果】
        line_receipt.resume_owed("k")
        self.assertEqual(LINE.pushed, [])

    def test_a_resume_that_loses_the_race_to_the_fallback_pushes_instead(self):
        # 回执到时还在等、排的短任务跑起来前计时线程回了兜底：回复令牌已用过，结论改走欠条推送，不丢
        RESUMERS["product.resume"] = lambda name: RESULT
        RESUMERS["product.owed"] = lambda name: RESULT
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume", owed="product.owed",
                           args={"name": "RC-1"})
        line_receipt.wake("k")
        frappe.db.commit()
        self.assertEqual(len(ENQUEUED), 1)
        self.timers.fire()
        line_receipt.resume("k")
        self.assertEqual(LINE.sent, [("tok-1", FALLBACK)])
        self.assertEqual([(to, messages) for to, messages, _key in LINE.pushed], [("U1", RESULT)])

    def test_a_failing_owed_function_keeps_the_debt(self):
        RESUMERS["product.owed"] = lambda name: 1 / 0
        line_receipt.start("k", "U1", "tok-1", FALLBACK, owed="product.owed", args={"name": "RC-1"})
        self.timers.fire()
        line_receipt.resume_owed("k")
        self.assertEqual(len(ERRORS), 1)
        self.assertTrue(line_receipt.owes("k"))

    def test_a_failed_push_keeps_the_debt_for_the_next_landing(self):
        RESUMERS["product.owed"] = lambda name: RESULT
        line_receipt.start("k", "U1", "tok-1", FALLBACK, owed="product.owed", args={"name": "RC-1"})
        self.timers.fire()
        LINE.push = lambda to, messages, retry_key="": False  # LINE 推不出去（网络、额度）
        try:
            line_receipt.resume_owed("k")
        finally:
            del LINE.push
        self.assertTrue(line_receipt.owes("k"))  # 欠条放回去，下次落库再推
        line_receipt.resume_owed("k")
        self.assertEqual(len(LINE.pushed), 1)

    def test_the_debt_is_noted_before_the_wait_is_taken_and_dropped_if_the_result_won(self):
        # 结论恰在兜底那一刻落库：先记欠条再取「待回」，落库处看得到；结果抢先回了就把欠条销掉
        line_receipt.start("k", "U1", "tok-1", FALLBACK, owed="product.owed")
        original = REDIS.getdel
        seen = []
        REDIS.getdel = lambda key: seen.append(line_receipt.owes("k")) or original(key)
        try:
            self.timers.fire()
        finally:
            REDIS.getdel = original
        self.assertEqual(seen, [True])
        line_receipt.start("k2", "U1", "tok-2", FALLBACK, owed="product.owed")
        line_receipt.settle("k2", RESULT)
        self.timers.fire()
        self.assertFalse(line_receipt.owes("k2"))

    def test_a_new_round_drops_the_old_debt(self):
        line_receipt.start("k", "U1", "tok-1", FALLBACK, owed="product.owed")
        self.timers.fire()
        line_receipt.start("k", "U1", "tok-2", FALLBACK, owed="product.owed")
        self.assertFalse(line_receipt.owes("k"))

    def test_the_wait_record_carries_the_language_and_the_sender(self):
        frappe.local.lang, frappe.session.user = "th", "b@x"
        line_receipt.start("k", "U1", "tok-1", FALLBACK, resume="product.resume")
        found = json.loads(REDIS.values["site|pearnly:line:receipt:k"])
        self.assertEqual((found["lang"], found["user"], found["to"]), ("th", "b@x", "U1"))


import ast  # noqa: E402
import re  # noqa: E402

sys.path.insert(0, str(ROOT / "apps/pearnly_erp_portal"))
ERP = "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/"
COWORK = "apps/pearnly_cowork/pearnly_cowork/line/"
# 拿到结果之前不许回的过程词条（评估 2026-11-22 第 13 栏守门）
PROCESS = {"Entering", "Reading from Express", "Reading from MR.ERP", "Recorded · pending write",
           "Reading the company list from the ERP. Tap the menu again in a moment.", "cowork.masters.reading"}
# 过程词条只许写在这些兜底函数里（文件 → 函数）
BUILDERS = {ERP + "line_cards.py": {"entering"}, ERP + "line_collection.py": {"_result_messages"},
            # 第一张写进某本账套的票先读再问：那句 +【继续】，挂在 line_receipt.watch 上，同 Express 的「正在读取」（12-18、D-301）
            ERP + "line_questions.py": {"_reading"},
            COWORK + "save.py": {"_entering"}, COWORK + "flow.py": {"_wait_accounts"}}
# 兜底函数（与「正在读取」那句的取法）只许这些函数用：把它交给 line_receipt.start 的，或【查看结果】答此刻状态的
CALLERS = {"entering": {"result", "_await"},  # result：只在 final（再点保存 / 查看结果）时回录入中
           # owed_release：回过兜底之后、只在已失败 / 退回时推结果（12-03 NLT #6），不会是「录入中」
           # resume_withdraw / owed_withdraw：撤回中之后有了结论才回（已撤回 / 成功 / 失败，12-04）
           "_result_messages": {"_await_result", "resume_release", "_show_result", "owed_release", "resume_withdraw",
                                "owed_withdraw"},
           # _outcome：推出去在等电脑、能写的电脑都关着时当场回「录入中 · 电脑离线」——这是要人处理的结论，不是过程（12-03 B 下半截，
           # 同 ERP result 对要人处理的等待当场回）
           # _sent_elsewhere：点旧按钮时那张已在别处推出去，答它此刻的状态（D-186）
           "_entering": {"reply", "show", "_outcome", "_sent_elsewhere"}, "_wait_accounts": {"_ask_account"},
           "_wait_read": {"_pick_customer", "_answer_invoices_done"},
           # old_read_text：等不到时列的是上次读到的发票，卡上写明还在读、上次几点读的（D-123，12-26）
           "reading_text": {"_pick_customer", "old_read_text"}}
# 这些函数必须真的交给 line_receipt.start（兜底只在等不到时发）
WAITERS = {ERP + "handlers.py": {"_await"}, ERP + "line_collection.py": {"_await_result", "_wait_read"},
           COWORK + "save.py": {"reply"}, COWORK + "flow.py": {"_wait_accounts"}}


def _line_files():
    return sorted([*(ROOT / ERP).glob("line_*.py"), ROOT / ERP / "handlers.py", *(ROOT / COWORK).glob("*.py")])


def _functions(tree):
    """每个函数（含嵌套）→ 它自己那一层用到的字面量、名字、属性名、调用的 line_receipt.start。"""
    out = {}

    def visit(node, owner):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.setdefault(child.name, {"strings": set(), "names": set(), "starts": False})
                visit(child, child.name)
                continue
            if owner:
                info = out[owner]
                if isinstance(child, ast.Constant) and isinstance(child.value, str):
                    info["strings"].add(child.value)
                elif isinstance(child, ast.Name):
                    info["names"].add(child.id)
                elif isinstance(child, ast.Attribute):
                    info["names"].add(child.attr)
                    if child.attr == "start" and isinstance(child.value, ast.Name) and child.value.id == "line_receipt":
                        info["starts"] = True
            visit(child, owner)

    visit(tree, None)
    return out


class ProcessWordsGuard(unittest.TestCase):
    def test_process_words_are_only_in_the_registered_fallbacks(self):
        for path in _line_files():
            relative = str(path.relative_to(ROOT))
            for name, info in _functions(ast.parse(path.read_text(encoding="utf-8"))).items():
                for word in info["strings"] & PROCESS:
                    with self.subTest(file=relative, function=name, word=word):
                        self.assertIn(name, BUILDERS.get(relative, set()),
                                      "拿到结果之前不回过程文字：放进交给 line_receipt.start 的兜底消息（并登记在 BUILDERS）")

    def test_the_fallbacks_are_used_only_by_waiters_and_status_answers(self):
        for path in _line_files():
            relative = str(path.relative_to(ROOT))
            for name, info in _functions(ast.parse(path.read_text(encoding="utf-8"))).items():
                for used in info["names"] & set(CALLERS):
                    if used == name:
                        continue
                    with self.subTest(file=relative, function=name, uses=used):
                        self.assertIn(name, CALLERS[used], "兜底只许交给 line_receipt.start，或在【查看结果】里答此刻状态")

    def test_the_waiters_hand_the_fallback_to_line_receipt(self):
        for relative, names in WAITERS.items():
            found = _functions(ast.parse((ROOT / relative).read_text(encoding="utf-8")))
            for name in names:
                with self.subTest(file=relative, function=name):
                    self.assertTrue(found[name]["starts"], "要等结果的入口经 line_receipt.start 发三个点、记待回、起计时")

    def test_every_wait_looks_again_after_it_is_noted(self):
        """D-198：登记了 ``resume`` 的 ``line_receipt.start``（结果由别处落库叫醒），同一个函数里必须接 ``line_receipt.recheck``；只登记不再看，
        结果落在登记前后那一刻就两头错过。没有 ``resume`` 的（识别、DMS：结果由自己排的任务直接回）不需要。"""
        calls = lambda node, name: [call for call in ast.walk(node) if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)  # noqa: E731
                                    and call.func.attr == name and ast.unparse(call.func.value) in ("line_receipt", "receipt", "_receipt()")]
        seen = set()
        for path in sorted((ROOT / "apps").glob("**/*.py")):
            if path.name.startswith("test_") or "receipt" not in (text := path.read_text(encoding="utf-8")):
                continue
            for function in ast.walk(ast.parse(text)):
                if isinstance(function, ast.FunctionDef) and any(
                        keyword.arg == "resume" for call in calls(function, "start") for keyword in call.keywords):
                    seen.add(function.name)
                    with self.subTest(file=str(path.relative_to(ROOT)), function=function.name):
                        self.assertTrue(calls(function, "recheck"), "登记等待之后要接 line_receipt.recheck")
        self.assertLessEqual({"_await", "_await_result", "_withdraw_reply", "_wait_read", "reply", "_wait_accounts"}, seen)

    def test_the_guard_sees_a_process_word_replied_at_once(self):
        """守门自己的反例：webhook 里当场回「录入中」会被认出来。"""
        bad = 'def _save(token):\n    line.reply(token, [{"type": "text", "text": _("Entering")}])\n'
        found = _functions(ast.parse(bad))
        self.assertEqual(found["_save"]["strings"] & PROCESS, {"Entering"})
        self.assertNotIn("_save", set().union(*BUILDERS.values()))
        self.assertFalse(found["_save"]["starts"])


class StatusWordTables(unittest.TestCase):
    """状态词（用户 11-22：录入中 / 成功 / 失败 / 已取消）网页与 LINE 同一张表。"""

    @staticmethod
    def _js_table(path, name):
        page = (ROOT / path).read_text(encoding="utf-8")
        table = page.split(f"const {name} = {{", 1)[1].split("};", 1)[0]
        return dict(re.findall(r'(\w+):\s*"([^"]+)"', table))

    def test_documents_use_the_same_words_on_the_web_and_in_line(self):
        from pearnly_erp_portal.express import contracts

        self.assertEqual(self._js_table("apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js", "LEDGER_WORDS"),
                         contracts.LEDGER_WORDS)
        self.assertEqual({contracts.ledger_word(state) for state in ("written", "handled")}, {"Succeeded"})
        self.assertEqual({contracts.ledger_word(state) for state in ("held", "failed", "mismatch", "detached")}, {"Failed"})
        self.assertEqual(contracts.ledger_word("queued"), "Entering")
        # LINE 等结果：排队中、停在每分钟会自己再试的原因上都还在录入；其余停下、失败、写成都是结论
        self.assertFalse(contracts.ledger_settled("queued", ""))
        self.assertFalse(contracts.ledger_settled("held", contracts.NO_WRITER))

    def test_auto_retry_reasons_are_entering_on_the_web_and_in_line(self):
        """主会话 11-22：录入中 = 交出去还在路上。停在每分钟自己会再试的原因上（没有账套、没有能写的电脑、主档在读、退货单的原 HS
        还没写成）网页和 LINE 都是「录入中」、LINE 接着等；失败只给要人处理的。"""
        from pearnly_erp_portal.express import contracts

        page = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js").read_text(encoding="utf-8")
        web = re.findall(r'"([^"]+)"', page.split("const AUTO_RETRY = [", 1)[1].split("];", 1)[0])
        self.assertEqual(set(web), set(contracts.AUTO_RETRY_REASONS))
        person = re.findall(r'"([^"]+)"', page.split("const NEEDS_PERSON_WAIT = [", 1)[1].split("];", 1)[0])
        self.assertEqual(set(person), set(contracts.NEEDS_PERSON_WAIT))  # 列表悬浮说原因的那几种（12-03）
        queued = re.findall(r'"([^"]+)"', page.split("const QUEUED_PERSON_WAITS = [", 1)[1].split("];", 1)[0])
        self.assertEqual(set(queued), set(contracts.QUEUED_PERSON_WAITS))
        self.assertEqual(set(contracts.AUTO_RETRY_REASONS), {contracts.NO_BOOK, contracts.NO_WRITER, contracts.READING,
                                                             contracts.REFUND_WAITING, contracts.MASTERS_OFFLINE,
                                                             contracts.MASTERS_UPDATE, contracts.MASTERS_FAILED, contracts.BOOK_AWAY})
        self.assertTrue(contracts.waiting_on_person("held", contracts.BOOK_AWAY))  # LINE 上当场回「录入中 · 选择账套」，不当成失败（D-213）
        for reason in contracts.AUTO_RETRY_REASONS:
            with self.subTest(reason=reason):
                self.assertEqual(contracts.ledger_word("held", reason), "Entering")
                self.assertFalse(contracts.ledger_settled("held", reason))
        for reason in ("choice_needed:party", contracts.SEVERAL_BOOKS, contracts.WAREHOUSE_UNMAPPED, "[WRITE_FAILED] x"):
            with self.subTest(reason=reason):
                self.assertEqual(contracts.ledger_word("held", reason), "Failed")
                self.assertTrue(contracts.ledger_settled("held", reason))
        self.assertEqual(contracts.ledger_word("failed", contracts.NO_WRITER), "Failed")  # 只看停下（held）的原因
        self.assertIn('p.ledger_word(info.state, info.reason)', page)
        for name in ("purchase.js", "sales.js", "pos-receipts.js", "stock-entry.js"):
            text = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk" / name).read_text(encoding="utf-8")
            with self.subTest(page=name):
                self.assertIn("ledger_reason", text)  # 列表按原因分录入中 / 失败
        self.assertTrue(contracts.ledger_settled("held", "choice_needed:party"))
        self.assertTrue(contracts.ledger_settled("written", ""))
        self.assertTrue(contracts.ledger_settled("mismatch", ""))

    def test_result_unknown_is_its_own_word_on_the_web_and_in_line(self):
        """结果不明（写没写进去不知道）不并进失败（主会话 11-25）：CC 桌面版写到一半断了、MR.ERP 发出后查不到，网页与 LINE 同一档。"""
        from pearnly_erp_portal.express import contracts
        from pearnly_erp_portal.mrerp import contracts as mrerp_contracts

        jobs = (ROOT / "apps/pearnly_core/pearnly_core/cc_desktop/jobs.py").read_text(encoding="utf-8")  # 运行框架模块，按源码读常量
        lost = re.search(r'^LOST = "([^"]+)"', jobs, re.M).group(1)
        self.assertEqual(set(contracts.UNKNOWN_REASONS), {lost, mrerp_contracts.UNKNOWN})
        page = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js").read_text(encoding="utf-8")
        web = re.findall(r'"([^"]+)"', page.split("const UNKNOWN_REASONS = [", 1)[1].split("];", 1)[0])
        self.assertEqual(set(web), set(contracts.UNKNOWN_REASONS))
        self.assertIn('__("Result unknown")', page)
        for reason in (lost, mrerp_contracts.UNKNOWN + ": ERR_TECHNICAL"):
            with self.subTest(reason=reason):
                self.assertEqual(contracts.ledger_word("held", reason), "Result unknown")
                self.assertTrue(contracts.ledger_settled("held", reason))  # 有结论（LINE 不再等），只是不说失败
        self.assertEqual(contracts.ledger_word("failed", lost), "Failed")  # 只看停下（held）的原因

    def test_collections_use_the_same_words_on_the_web_and_in_line(self):
        from pearnly_erp_portal.collection import contracts

        self.assertEqual(self._js_table("apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/collections.js", "STATUS_WORDS"),
                         contracts.STATUS_WORDS)
        self.assertEqual([contracts.status_word(status) for status in ("queued", "writing", "written", "failed", "withdrawn")],
                         ["Entering", "Entering", "Succeeded", "Failed", "Cancelled"])
        # 状态筛选下拉的每一档（DocType 选项，含只作筛选值的 result_unknown）都有状态词，不显示原码（labels，list.js）
        doctype = json.loads((ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/pearnly_erp_portal/doctype/erp_collection/"
                              "erp_collection.json").read_text(encoding="utf-8"))
        options = next(f["options"] for f in doctype["fields"] if f["fieldname"] == "status").split("\n")
        self.assertIn(contracts.RESULT_UNKNOWN_STATUS, options)
        self.assertEqual({o for o in options if o} - set(contracts.STATUS_WORDS), set())
        self.assertEqual(contracts.STATUS_WORDS[contracts.RESULT_UNKNOWN_STATUS], "Result unknown")
        # 结果不明（主会话 11-25）：网页与 LINE 同一档，不说失败；LINE 回执先判它再判失败
        self.assertEqual(contracts.status_word("failed", "cc_desktop.result_unknown"), "Result unknown")
        self.assertEqual(contracts.status_word("failed", "mrerp.result_unknown: ERR_TECHNICAL"), "Result unknown")
        line = (ROOT / (ERP + "line_collection.py")).read_text(encoding="utf-8")
        text = line.split("def _status_text(", 1)[1].split("\ndef ", 1)[0]
        self.assertLess(text.index("contracts.result_unknown("), text.index("_failed_text(view)"))

    def test_line_entering_names_the_computer_it_waits_for_on_its_own_line(self):
        """11-25：排队中钉在一台不在线的电脑上，LINE 回执「录入中」不变，另起一行写单据页同一句「等待电脑 · 名称」。"""
        text = (ROOT / (ERP + "line_cards.py")).read_text(encoding="utf-8")
        self.assertIn('text = "\\n".join(part for part in (_("Entering"), why) if part)', text)
        self.assertIn("pending.reason_label(state, reason) if express_contracts.waiting_computer_of(reason) is not None else", text)
        self.assertIn("return entering(doc, why) if final else None", text)

    def test_a_result_unknown_save_is_not_called_failed_on_line(self):
        """主会话 11-25：结果不明（账本里可能有、还没核对）回「结果不明」+【查看结果】，不说失败、不给【编辑】（改了再存会重推）。"""
        cowork = (ROOT / "apps/pearnly_cowork/pearnly_cowork/push/application/card_save.py").read_text(encoding="utf-8")
        outcome = cowork.split("def outcome(", 1)[1].split("\ndef ", 1)[0]
        self.assertLess(outcome.index("unknown.is_unknown("), outcome.index('"status": "failed"'))  # 判据同录入列表
        save = (ROOT / "apps/pearnly_cowork/pearnly_cowork/line/save.py").read_text(encoding="utf-8")
        unknown = save.split('found["status"] == "unknown"', 1)[1].split("\n    if ", 1)[0]
        self.assertIn('_("Result unknown")', unknown)
        self.assertNotIn("_stopped", unknown)
        erp = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_cards.py").read_text(encoding="utf-8")
        result = erp.split("def result(doc", 1)[1].split("\ndef ", 1)[0]
        self.assertLess(result.index("express_contracts.result_unknown(state, reason)"), result.index("ledger_word("))  # 判据同网页状态表
        self.assertNotIn("stopped(", erp.split("def result_unknown(doc", 1)[1].split("\ndef ", 1)[0])

    def test_the_line_cards_use_the_web_words(self):
        """ERP 采购 / 销售列表的 Express 列、收银记录、出入库都走 `p.ledger_word`，不再各写一张。"""
        for name in ("purchase-fields.js", "sales-fields.js", "pos-receipts.js", "stock-entry.js"):
            page = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk" / name).read_text(encoding="utf-8")
            with self.subTest(page=name):
                self.assertIn("p.ledger_word(", page)
                self.assertNotIn('"express.state.written"', page)


if __name__ == "__main__":
    unittest.main()
