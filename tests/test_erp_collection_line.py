"""收款第 3 步：ERP 的 LINE 收款入口（富菜单「收款」→ 选公司 → 找客户 → 勾发票 → 方式与金额 → 凭证 → 确认卡 → 放行 → 结果）。

不连库、不出网：沿用第 2 步的 Frappe 替身（`test_erp_collection`：内存表、NLTTEST 收款类型、快照里 2100883 两张发票
IV1 1000 / IV2 500、2100900 一张 IV3 50），LINE 传输层、会话、绑定、不淘汰的状态存储换成记录器。走真实的
`integrations.line_collection` 与 `collection.service`：服务端的权限、预留、版本、撤回都是真的。

覆盖：每一步的状态、客户超过 12 个、发票多选与合计、组合 / 折扣 / 部分（哪张留余额、逐张输入）、超收重输、转账缺凭证、
【确认】按钮与打字确认、卡片版本变了重出卡、撤回、权限（无岗位、伪造按钮）、富菜单第 4 格；放行后先三个点、回执到了用这次的回复令牌
回结果、等不到回「录入中」（`pearnly_core.line_ui.receipt`，计时器换成不睡的假计时器，用户 11-22），全程不推送；电脑还在读时同样等、
读好了接着回下一步。
"""
import contextlib
import json
import pathlib
import sys
import threading
import time
import types
import unittest
from unittest import mock
from urllib.parse import parse_qs

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_erp_collection as T  # noqa: E402  装好 Frappe 替身与第 2 步的数据

frappe = T.frappe
frappe.set_user = lambda user: setattr(frappe.session, "user", user)
frappe.local.lang = "zh"
frappe.get_traceback = lambda *a, **k: ""
frappe.db.get_single_value = lambda doctype, field: "th"


class FakeLine(types.ModuleType):
    """`pearnly_core.line` 的记录器：回复、推送、三个点、下载都只记下来。"""

    def __init__(self):
        super().__init__("pearnly_core.line")
        self.USER_LANGUAGES = ("th", "zh", "en", "ja")
        self.reset()

    def reset(self):
        self.replies, self.pushes, self.loading, self.content = [], [], [], b"\x89PNG voucher"

    def reply(self, token, messages):
        self.replies.append((token, messages))
        return True

    def reply_or_push(self, to, messages, reply_token="", **kwargs):
        self.replies.append((reply_token or "push:" + to, messages))
        return True

    def push(self, to, messages, **kwargs):
        self.pushes.append((to, messages))
        return True

    def start_loading(self, user_id, seconds=30):
        self.loading.append(user_id)
        return True

    def reply_sender(self, token):
        """计时线程用的回复（`line_receipt` 到点回兜底）：同样记进 replies。"""
        return lambda messages: self.replies.append((token, messages)) or True

    def download_message_content(self, message_id, **kwargs):
        return self.content

    def user_language(self, user_id, default=None):
        return "zh"

    @contextlib.contextmanager
    def batch(self, to, reply_token=""):
        yield


LINE = FakeLine()
SESSIONS = {}
session_module = types.ModuleType("pearnly_core.line_session")
session_module.get_session = lambda uid: SESSIONS.get(uid)
TTLS = []
session_module.set_session = lambda uid, state, payload, ttl_minutes=None: (TTLS.append(ttl_minutes), SESSIONS.__setitem__(
    uid, {"state": state, "payload": json.loads(json.dumps(payload))}))
session_module.clear_session = lambda uid, **kw: SESSIONS.pop(uid, None)
session_module.serialized = lambda uid, **kw: contextlib.nullcontext()  # 同一个人的串行块（Redis 锁）：离线单线程不用锁


def _consume_nonce(uid, expect_state, nonce):
    """同 `line_session.consume_nonce`：态对、号对才原子清号并回原载荷；否则 None（绝不写）。"""
    sess = SESSIONS.get(uid)
    payload = (sess or {}).get("payload") or {}
    if not sess or sess.get("state") != expect_state or not payload.get("nonce") or payload.get("nonce") != nonce:
        return None
    session_module.set_session(uid, expect_state, {**payload, "nonce": None})
    return payload


session_module.consume_nonce = _consume_nonce
session_module.verify_nonce = lambda sess, nonce, expect_state="reviewing": bool(
    sess and sess.get("state") == expect_state and nonce and (sess.get("payload") or {}).get("nonce") == nonce)
BOUND = {"U1": "a@x", "U2": "b@x", "U9": "nobody@x"}
binding_module = types.ModuleType("pearnly_core.line_binding")
binding_module.user_of = lambda uid: BOUND.get(uid)
binding_module.binding_of = lambda uid: types.SimpleNamespace(user=BOUND[uid]) if uid in BOUND else None
login_module = types.ModuleType("pearnly_core.account.line_login")
login_module.entry_url = lambda path: "https://testerp.pearnly.com/api/method/enter?to=" + path


class FakeRedis:
    def __init__(self):
        self.values = {}

    def make_key(self, key):
        return "site|" + key

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def delete(self, key):
        self.values.pop(key, None)

    def getdel(self, key):
        return self.values.pop(key, None)

    # 同 Frappe ``RedisWrapper``：集合类方法自己 make_key（传未加前缀的名）
    def sadd(self, key, member):
        self.values.setdefault(self.make_key(key), set()).add(member)

    def smembers(self, key):
        return set(self.values.get(self.make_key(key)) or ())

    def expire(self, key, seconds):
        return True


REDIS = FakeRedis()
try:
    import requests  # noqa: F401  富菜单模块顶层导入它；CI 的纯 Python 里可能没有
except ImportError:
    sys.modules["requests"] = types.ModuleType("requests")
state_module = types.ModuleType("pearnly_core.execution.state")
state_module.store = lambda: REDIS
sys.modules.update({"pearnly_core.line": LINE, "pearnly_core.line_session": session_module,
                    "pearnly_core.line_binding": binding_module, "pearnly_core.account.line_login": login_module,
                    "pearnly_core.execution.state": state_module})
import pearnly_core  # noqa: E402

pearnly_core.line, pearnly_core.line_session, pearnly_core.line_binding = LINE, session_module, binding_module

from pearnly_core.line_ui import receipt as line_receipt  # noqa: E402
from pearnly_erp_portal.collection import contracts as C, service  # noqa: E402
from pearnly_erp_portal.integrations import line_collection as flow, line_collection_cards as cards  # noqa: E402

C1 = "2100883"
frappe.get_attr = lambda path: __import__("importlib").import_module(path.rsplit(".", 1)[0]).__dict__[path.rsplit(".", 1)[1]]


class Timers:
    """不睡的计时器（`line_receipt.Timer`）：start 只记下，``fire`` 才到点回兜底。"""

    def __init__(self):
        self.made = []

    def __call__(self, seconds, function):
        timer = types.SimpleNamespace(seconds=seconds, function=function, daemon=False)
        timer.start = lambda: None
        self.made.append(timer)
        return timer


class Base(T.Base):
    def setUp(self):
        super().setUp()
        LINE.reset()
        SESSIONS.clear()
        REDIS.values.clear()
        self.enqueued = []
        enqueue = mock.patch.object(frappe, "enqueue", side_effect=lambda path, **kw: self.enqueued.append((path, kw)))
        enqueue.start()
        self.addCleanup(enqueue.stop)
        # 共用通道的「在等 Express 关闭」（express-wait-display 11-12 的约定，那支未合入前用替身）：缺省不在等
        waits = mock.patch("pearnly_core.cc_desktop.jobs.book_express_wait", create=True,
                           side_effect=lambda key, moment=None: {"waiting": False, "since": None})
        waits.start()
        self.addCleanup(waits.stop)
        T.ALLOWED["a@x"] = ["CO-1"]
        frappe.session.user = "Guest"  # webhook 是 Guest，按绑定的账号调服务
        T.S.table("Pearnly LINE Binding").update({"B1": {"name": "B1", "user": "a@x", "status": "active",
                                                          "line_user_id": "U1"}})
        # 电脑按客户读未收发票：缺省当场读好（D-123 起先等读完再出卡）；测等待、读不到的用例自己换
        asked = T.snapshot.request
        read = mock.patch.object(T.snapshot, "request", return_value="ready",
                                 side_effect=lambda *args, **kw: (asked(*args, **kw), mock.DEFAULT)[1])  # 照样真发一件
        self.read = read.start()
        self.addCleanup(read.stop)
        self.timers = Timers()
        timer = mock.patch.object(line_receipt, "Timer", self.timers)
        timer.start()
        self.addCleanup(timer.stop)

    def timeout(self):
        """等结果的计时到点：回兜底（只有那一轮的「待回」还在时）。"""
        for timer in list(self.timers.made):
            timer.function()

    # 出确认卡前的「收款日期」一步（12-16）：别的用例不测它，到了这一步就按日历选今天（打开时停在的那天）接着走；
    # 测这一步的用例（:class:`PickStep`）关掉
    AUTO_PICK = True

    # ── 假事件 ──
    def tap(self, data, uid="U1", event="evt-1", picked=""):
        """点眼前那条消息上的按钮：选发票卡的按钮带这一次选客户的号（D-42），用例里不重复写；点旧按钮的用 :meth:`tap_old`。"""
        if data.startswith(("a=col&s=inv&", "a=col&s=invoices")) and "&k=" not in data and self.step(uid):
            data += "&k=" + str(self.payload(uid).get("sheet") or "")
        flow.answer(uid, BOUND.get(uid), data, "r-" + event, event, picked=picked)
        self._auto_pick(uid, event)

    def tap_old(self, data):
        """点以前那条消息上的按钮（数据原样）：当前这一笔不动，照当前这一步再问一次。"""
        before = {key: value for key, value in self.payload().items() if key != "turn"}
        flow.answer("U1", "a@x", data, "r-old", "evt-old")
        self.assertEqual({key: value for key, value in self.payload().items() if key != "turn"}, before, data)

    def type(self, text, uid="U1", event="evt-2"):
        out = flow.text(uid, BOUND.get(uid), text, "r-" + event, event)
        self._auto_pick(uid, event)
        return out

    def _auto_pick(self, uid, event):
        if not self.AUTO_PICK or self.step(uid) != "pick":
            return
        action = next(item["action"] for item in self.last()[-1]["quickReply"]["items"]
                      if item["action"]["type"] == "datetimepicker")
        flow.answer(uid, BOUND.get(uid), action["data"], "r-" + event, event, picked=action["initial"])

    def last(self):
        return LINE.replies[-1][1]

    def last_text(self):
        return "\n".join(message.get("text", "") for message in self.last() if message.get("type") == "text")

    def buttons(self):
        for message in reversed(self.last()):
            if message.get("quickReply"):
                return [item["action"] for item in message["quickReply"]["items"]]
        return []

    def flex_buttons(self):
        out = []

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "button" or (node.get("type") == "box" and node.get("action")):
                    out.append(node["action"])  # 发票行整行可点（box 自带 postback，NLT 12-03 #12）
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk([message for message in self.last() if message.get("type") == "flex"])
        return out

    def step(self, uid="U1"):
        return (SESSIONS.get(uid) or {}).get("payload", {}).get("step")

    def payload(self, uid="U1"):
        return SESSIONS[uid]["payload"]

    def to_invoices(self, picks=("IV1", "IV2")):
        self.tap("a=col&s=start")
        self.type(C1)
        for docnum in picks:
            self.tap(f"a=col&s=inv&v={docnum}")
        self.tap("a=col&s=invoices&v=done")

    def pick(self, label):
        action = next(item for item in self.buttons() if item["label"] == label or item["label"].endswith(". " + label))
        self.tap(action["data"])

    def card_button(self, label):
        return next(item for item in self.flex_buttons() if item["label"] == label)


class FreshInvoices(Base):
    """D-123（12-26 三星真机）：客户 5 张未收，发票卡按上次读到的只列 4 张。先等读完再出卡；读不到时照列上次的、写明原因与时刻、由人点。"""

    KEY = "erp:col-read:U1"

    def wait(self, code=C1, event="evt-w"):
        """选好客户、电脑还在读：什么都不回，只有三个点。"""
        self.tap("a=col&s=start")
        self.read.return_value = "reading"
        replies = len(LINE.replies)
        self.type(code, event=event)
        self.assertEqual(len(LINE.replies), replies)
        self.assertTrue(line_receipt.pending(self.KEY))

    def new_invoice(self, docnum="IV9", customer=C1):
        """电脑读回了刚开的一张。"""
        table = T.S.table("ERP Receivable Snapshot")
        row = next(row for row in table.values() if row["customer"] == customer)
        table["SNAP-" + docnum] = {**row, "name": "SNAP-" + docnum, "docnum": docnum}
        self.read.return_value = "ready"

    def card(self):
        return json.dumps(self.last(), ensure_ascii=False)

    def test_an_invoice_issued_since_the_last_read_is_on_the_card(self):
        self.wait()
        self.assertEqual(LINE.loading[-1], "U1")
        line_receipt.resume(self.KEY)  # 叫醒了但还在读：接着等
        self.assertTrue(line_receipt.pending(self.KEY))
        self.new_invoice()
        line_receipt.resume(self.KEY)
        self.assertEqual((LINE.replies[-1][0], sorted(self.payload()["order"])), ("r-evt-w", ["IV1", "IV2", "IV9"]))
        self.assertNotIn("Last read", self.card())
        self.assertNotIn("Refresh", [item["label"] for item in self.buttons()])
        self.assertFalse(LINE.pushes)
        replies = len(LINE.replies)
        self.timeout()
        self.assertEqual(len(LINE.replies), replies)

    def test_the_only_invoice_of_the_last_read_is_not_picked_while_a_second_one_is_being_read(self):
        self.wait("2100900")
        self.new_invoice(customer="2100900")
        line_receipt.resume(self.KEY)
        self.assertEqual((self.step(), self.payload()["picked"], len(self.payload()["order"])), ("invoices", [], 2))

    def test_when_the_read_does_not_finish_the_last_read_is_listed_with_its_time(self):
        self.wait("2100900")
        self.timeout()
        self.assertEqual((LINE.replies[-1][0], self.step(), self.payload()["picked"]), ("r-evt-w", "invoices", []))
        self.assertRegex(self.card(), r"Reading from Express · Last read \d\d/\d\d/25\d\d \d\d:\d\d")
        self.assertEqual([item["label"] for item in self.buttons()], ["Refresh", "Change customer", "Cancel"])
        self.tap("a=col&s=inv&v=IV3")  # 卡上照样能勾、能往下走；勾了以后那一行还在
        self.assertIn("Last read", self.card())
        self.tap("a=col&s=invoices&v=done")
        self.assertEqual((self.step(), self.payload()["picked"]), ("method", ["IV3"]))

    def test_refresh_reads_again_and_keeps_what_was_ticked(self):
        self.wait()
        self.timeout()
        self.tap("a=col&s=inv&v=IV2")
        self.new_invoice()
        self.tap(self.buttons()[0]["data"], event="evt-r")
        self.assertEqual((self.payload()["picked"], len(self.payload()["order"])), (["IV2"], 3))
        self.assertNotIn("Last read", self.card())

    def test_no_computer_lists_the_last_read_and_never_picks_the_only_invoice(self):
        for state, reason in (("offline", "No computer connected"), ("outdated", "CC Desktop needs an update"),
                              ("failed", "Could not read the account set")):
            with self.subTest(state=state):
                self.read.return_value = state
                self.tap("a=col&s=start")
                self.type("2100900")
                self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", []))
                self.assertIn(reason + " · Last read ", self.card())
                self.assertFalse(line_receipt.pending(self.KEY))

    def test_a_failed_read_with_nothing_listed_is_not_no_open_invoices(self):
        T.S.table("ERP Customer")["X1"] = {"name": "X1", "express_company": "CO-1", "express_code": "99001",
                                          "customer_name": "shop one", "is_active": 1}
        self.read.return_value = "failed"
        self.tap("a=col&s=start")
        self.type("99001")
        self.assertIn("Could not read the account set", self.last_text())
        self.assertNotIn("No open invoices", self.last_text())

    def test_a_read_the_computer_reports_failed_is_not_asked_again_until_the_wait_ends(self):
        self.wait()
        asked = self.read.call_count
        with mock.patch.object(service, "read_failed", return_value=True):
            line_receipt.resume(self.KEY)
        self.assertEqual((self.read.call_count, LINE.replies[-1][0], self.step()), (asked, "r-evt-w", "invoices"))
        self.assertIn("Could not read the account set · Last read ", self.card())

    def test_read_failed_is_the_state_of_the_last_request_for_that_customer(self):
        from pearnly_core.cc_desktop import requests
        frappe.session.user = "a@x"
        for made, failed in ((None, False), ({"status": "done"}, False), ({"status": "failed"}, True)):
            with mock.patch.object(requests, "latest", create=True, return_value=made) as latest:
                self.assertEqual(service.read_failed("CO-1", C1), failed)
        self.assertEqual(latest.call_args.args[1], T.snapshot.request_key(latest.call_args.args[1].split(":")[1], C1))

    def test_the_reply_after_the_read_is_sent_inside_the_person_s_own_block(self):
        """读会话、写会话、回复同在本人的串行块里；刚回过兜底（令牌已取走）就整笔退回，不留一张发不出去的卡。"""
        self.wait()
        self.read.return_value = "ready"
        inside, sent = [], []

        @contextlib.contextmanager
        def block(uid, **kw):
            inside.append(uid)
            yield
            inside.pop()
        real = line_receipt.settle
        with mock.patch.object(session_module, "serialized", block), \
                mock.patch.object(line_receipt, "settle", side_effect=lambda *a: (sent.append(list(inside)), real(*a))[1]):
            line_receipt.resume(self.KEY)
        self.assertEqual((sent, LINE.replies[-1][0]), ([["U1"]], "r-evt-w"))
        self.wait(event="evt-x")
        self.read.return_value = "ready"
        replies = len(LINE.replies)
        with mock.patch.object(line_receipt, "settle", return_value=False), mock.patch.object(frappe.db, "rollback") as back:
            line_receipt.resume(self.KEY)
        back.assert_called_once_with()
        self.assertEqual(len(LINE.replies), replies)

    def test_what_is_typed_or_tapped_while_reading(self):
        """等着读时：找不到的字说一句、接着等；另一位客户换过去；旧按钮说已失效、接着等；【取消】不再回发票。"""
        self.wait()
        self.type("zzqq", event="evt-z")
        self.assertTrue(line_receipt.pending(self.KEY))
        self.new_invoice()
        line_receipt.resume(self.KEY)
        self.assertEqual(LINE.replies[-1][0], "r-evt-z")
        self.assertIn("No match for “zzqq”", self.last_text())
        self.assertEqual(len(self.payload()["order"]), 3)
        for act in (lambda: self.type("ลุงชัย", event="evt-o"), lambda: self.tap("a=col&s=customer&v=2100900", event="evt-o")):
            self.wait()
            act()
            self.read.return_value = "ready"
            line_receipt.resume(self.KEY)
            self.assertEqual((LINE.replies[-1][0], self.payload()["customer"], self.step()), ("r-evt-o", "2100900", "method"))
        self.wait()
        self.tap("a=col&s=method&v=%40cash", event="evt-old")
        self.read.return_value = "ready"
        line_receipt.resume(self.KEY)
        self.assertIn("This option is no longer", self.last_text())  # 读好后那条仍说刚才点的已失效
        self.wait()
        self.type("cancel")
        self.assertEqual(self.last_text(), "Cancelled")
        replies = len(LINE.replies)
        line_receipt.resume(self.KEY)
        self.timeout()
        self.assertEqual(len(LINE.replies), replies)

    def test_an_invoice_number_typed_while_reading_is_ticked(self):
        self.wait()
        self.type("IV2")
        self.read.return_value = "ready"
        line_receipt.resume(self.KEY)
        self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", ["IV2"]))

    def test_the_menu_card_while_reading_does_not_list_the_last_read(self):
        self.wait()
        self.assertEqual(flow.ask_again("U1", "a@x"), [])
        self.assertTrue(line_receipt.pending(self.KEY))


class Together(Base):
    """同一个人的两条同时处理（连点、LINE 补发、群里同时发）：都在本人的串行块里读会话、改、写回，后到的读到前一条写完的。"""

    def setUp(self):
        super().setUp()
        lock, self.inside = threading.RLock(), []
        real_get, real_set, real_clear = session_module.get_session, session_module.set_session, session_module.clear_session

        @contextlib.contextmanager
        def block(uid, **kw):
            with lock:
                self.inside.append(uid)
                try:
                    yield
                finally:
                    self.inside.pop()

        def get(uid):
            self.outside.extend([] if self.inside else ["get"])
            found = json.loads(json.dumps(real_get(uid)))
            time.sleep(self.slow)  # 读和写之间留空：没排队的两条会读到同一份
            return found

        def keep(real, name):
            return lambda *args, **kw: (self.outside.extend([] if self.inside else [name]), real(*args, **kw))[1]
        self.outside, self.slow = [], 0
        for name, value in (("serialized", block), ("get_session", get), ("set_session", keep(real_set, "set")),
                            ("clear_session", keep(real_clear, "clear"))):
            patch = mock.patch.object(session_module, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def both(self, *actions):
        """两条几乎同时到，各在一个线程里处理。"""
        self.slow, errors, gate = 0.02, [], threading.Barrier(len(actions))

        def run(action):
            gate.wait()
            try:
                action()
            except Exception as error:  # noqa: BLE001
                errors.append(error)
        threads = [threading.Thread(target=run, args=(action,)) for action in actions]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.slow = 0
        self.assertEqual(errors, [])

    def button(self, label):
        return next(item["data"] for item in self.buttons() if item["label"] == label)

    def to_second_amount(self):
        """录好一种（现金 100），正在填第二种的金额。"""
        self.to_invoices(("IV1",))
        self.pick("Cash")
        self.type("100")
        self.tap("a=col&s=more&v=method")
        self.pick("…SCB/ออมทรัพย์")

    def test_change_customer_tapped_twice_at_once_goes_back_once(self):
        self.to_invoices(("IV1",))
        data, before = self.button("Change customer"), len(LINE.replies)
        self.both(*[lambda: flow.answer("U1", "a@x", data, "r-same", "evt-same")] * 2)
        said = ["\n".join(message.get("text", "") for message in messages) for _token, messages in LINE.replies[before:]]
        self.assertEqual(sorted("This option is no longer" in text for text in said), [False, True])
        self.assertEqual((self.step(), self.payload().get("picked")), ("customer", None))
        self.assertEqual(self.outside, [])

    def test_change_method_tapped_twice_at_once_keeps_the_method_already_entered(self):
        self.to_second_amount()
        data, before = self.button("Change method"), len(LINE.replies)
        self.both(*[lambda: flow.answer("U1", "a@x", data, "r-same", "evt-same")] * 2)
        said = ["\n".join(message.get("text", "") for message in messages) for _token, messages in LINE.replies[before:]]
        self.assertEqual(sorted("This option is no longer" in text for text in said), [False, True])
        self.assertEqual((self.step(), str(flow._cash(self.payload()))), ("method", "100.00"))

    def test_two_invoices_ticked_at_once_are_both_ticked(self):
        self.tap("a=col&s=start")
        self.type(C1)
        sheet = self.payload()["sheet"]
        self.both(*[lambda docnum=docnum: flow.answer("U1", "a@x", f"a=col&s=inv&v={docnum}&k={sheet}", "r-" + docnum, "evt-" + docnum)
                    for docnum in ("IV1", "IV2")])
        self.assertEqual(self.payload()["picked"], ["IV1", "IV2"])

    def test_every_entry_reads_and_writes_the_session_inside_the_block(self):
        self.to_second_amount()
        self.type("zzqq")
        flow.ask_again("U1", "a@x")
        self.tap(self.button("Change customer"))
        self.read.return_value = "reading"
        self.type(C1)
        self.read.return_value = "ready"
        line_receipt.resume("erp:col-read:U1")
        self.type("cancel")
        self.assertEqual(self.outside, [])


class Steps(Base):
    def test_choosing_the_company_warms_up_its_receivables_after_asking_for_the_customer(self):
        """11-15 真机：首次读发票要点「刷新」。定下公司就请电脑预热（`service.warm`），在问客户之后排，不挡回复。"""
        with mock.patch.object(service, "warm") as warm:
            self.tap("a=col&s=start")
        self.assertEqual(self.step(), "customer")
        warm.assert_called_once_with(self.payload()["company"], None)

    def test_each_step_is_asked_in_order_and_a_cash_collection_reaches_the_card(self):
        self.tap("a=col&s=start")
        self.assertEqual(self.step(), "customer")  # 只有一家公司：跳过
        # 客户不超过 12 位：直接列序号按钮（12-18「超过 12 个才让输入匹配」），打字照样找
        self.assertEqual(self.last_text().splitlines(), ["Choose the customer", "1. 2100883 ร้านป้าแดง", "2. 2100900 ร้านลุงชัย"])
        self.type("ร้าน")
        self.assertEqual([item["label"] for item in self.buttons()], ["1. ร้านป้าแดง", "2. ร้านลุงชัย", "Cancel"])
        self.tap("a=col&s=customer&v=" + C1)
        self.assertEqual((self.step(), self.payload()["order"]), ("invoices", ["IV1", "IV2"]))
        self.assertEqual([item["label"] for item in self.flex_buttons()], ["Select", "Select", "Next step"])
        self.tap("a=col&s=invoices&v=done")
        self.assertIn("Choose at least one invoice", self.last_text())
        self.tap("a=col&s=inv&v=IV1")
        self.tap("a=col&s=inv&v=IV2")
        self.tap("a=col&s=invoices&v=done")
        self.assertEqual(self.step(), "method")
        # 11-13：方式名开头相同（เงินโอนเข้าบัญชี SCB/…），截到 20 字后原来两两一样；现在序号 + 不同的那段，列表里写全名
        self.assertEqual([item["label"] for item in self.buttons()],
                         ["1. Cash", "2. …SCB/ออมทรัพย์", "3. …BBL/ออมทรัพย์", "4. …BBL/กระแส", "5. …SCB/กระแส",
                          "6. …KB/CA", "Change customer", "Cancel"])
        self.assertIn("2. เงินโอนเข้าบัญชี SCB/ออมทรัพย์", self.last_text())
        self.pick("Cash")
        self.assertEqual((self.step(), self.buttons()[0]["label"]), ("amount", "1,500.00"))
        self.type("1,500")
        self.assertEqual(self.step(), "card")
        name = self.payload()["name"]
        record = T.S.table("ERP Collection")[name]
        self.assertEqual((record["status"], str(record["cash"]), record["source"], record["collector"]),
                         (C.DRAFT, "1500.00", "line", "a@x"))
        self.assertEqual([item["label"] for item in self.flex_buttons()], ["Save", "Edit", "Cancel"])
        self.assertEqual(parse_qs(self.card_button("Save")["data"]),
                         {"a": ["col"], "s": ["ok"], "n": [name], "ver": ["1"], "k": [self.payload()["nonce"]]})
        self.assertTrue(self.card_button("Edit")["uri"].endswith("/desk/pearnly-collections/" + name))  # 11-14 起只有「收款」一页
        self.assertEqual(frappe.session.user, "Guest")  # 做完还原

    def test_an_exact_code_with_one_open_invoice_skips_the_invoice_card(self):
        """用户 12-18 真机：客户编号打全、只有一张未收的，不出只有一项的选发票卡、不用再点【下一步】，直接问收款方式。"""
        self.tap("a=col&s=start")
        self.type("2100900")
        self.assertEqual((self.step(), self.payload()["picked"]), ("method", ["IV3"]))
        self.assertIn("1 selected · total 50.00", self.last_text())
        self.assertFalse(self.flex_buttons())  # 这一次回复里没有选发票卡
        self.pick("Cash")
        self.type("50")
        self.assertEqual(self.step(), "card")  # 确认卡照旧要点【保存】才写
        record = T.S.table("ERP Collection")[self.payload()["name"]]
        self.assertEqual((record["status"], str(record["cash"])), (C.DRAFT, "50.00"))

    def test_one_open_invoice_skips_the_invoice_card_however_the_customer_was_chosen(self):
        """用户 12-22 真机：按名称搜到再点客户，仍出只有一张的选发票卡。客户怎么定下来的都一样：直接问收款方式，写明是哪位、哪一张。"""
        ways = {
            "part of the name": lambda: self.type("ลุงชัย"),
            "invoice number": lambda: self.type("iv3"),
            "button on the opening list": lambda: self.pick("ร้านลุงชัย"),
            "number on the opening list": lambda: self.type("2"),
            "button on the search result": lambda: (self.type("ร้าน"), self.pick("ร้านลุงชัย")),
            "number on the search result": lambda: (self.type("ร้าน"), self.type("2")),
            "invoice number typed on another customer's card": lambda: (self.type(C1), self.type("IV3")),
        }
        for way, choose in ways.items():
            with self.subTest(way):
                self.tap("a=col&s=start")
                choose()
                self.assertEqual((self.step(), self.payload()["customer"], self.payload()["picked"]), ("method", "2100900", ["IV3"]))
                self.assertFalse(self.flex_buttons())
                self.assertEqual(self.last_text().split("\n")[:4],
                                 ["2100900 ร้านลุงชัย", "IV3 · 03/10/2569 · Due 50.00", "1 selected · total 50.00",
                                  "Choose the collection method"])
                self.pick("Cash")
                self.type("50")
                self.assertEqual(self.step(), "card")  # 照旧要点【保存】才写
                self.assertIn("IV3", json.dumps(self.last(), ensure_ascii=False))
                self.tap("a=col&s=cancel")

    def test_a_name_matching_one_customer_with_several_invoices_goes_to_the_invoice_card(self):
        self.tap("a=col&s=start")
        self.type("ป้าแดง")  # 只对上一位：不列「找到 1 个」
        self.assertEqual((self.step(), self.payload()["customer"], self.payload()["picked"]), ("invoices", C1, []))
        self.assertEqual([item["label"] for item in self.flex_buttons()], ["Select", "Select", "Next step"])

    def test_an_invoice_number_ticks_that_invoice_when_the_customer_has_several(self):
        """点名了哪张就先勾上哪张，不替他进下一步（可能还要一起收别的）。"""
        self.tap("a=col&s=start")
        self.type("iv2")
        self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", ["IV2"]))
        self.assertEqual([item["label"] for item in self.flex_buttons()], ["Select", "Selected", "Next step"])
        self.tap("a=col&s=start")
        self.type("IV1 IV3")  # 两位客户：先选客户，点名的那张照样勾上
        self.assertEqual(self.step(), "customer")
        self.pick("ร้านป้าแดง")
        self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", ["IV1"]))
        self.tap("a=col&s=start")
        self.type("nothing like it")
        self.type(C1)  # 后来改打编号：不带上次的
        self.assertEqual(self.payload()["picked"], [])

    def test_a_short_number_or_a_word_on_the_invoice_card_never_switches_the_customer_by_itself(self):
        """评审：序号打错、在选发票卡上打金额，会按税号 / 电话片段对上不相干的一位——列出来让人点，不直接选上。"""
        T.S.table("ERP Customer")["X1"] = {"name": "X1", "express_company": "CO-1", "express_code": "77500",
                                          "customer_name": "shop one", "is_active": 1}
        self.tap("a=col&s=start")
        self.type("775")
        self.assertEqual((self.step(), [item["label"] for item in self.buttons()]), ("customer", ["1. shop one", "Cancel"]))
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV1")
        self.type("ลุงชัย")
        self.assertEqual((self.step(), self.payload()["customer"], self.payload()["picked"]), ("customer", C1, ["IV1"]))

    def test_a_part_of_a_number_ticks_only_when_one_invoice_has_it(self):
        self.assertEqual(flow._named("0042", ["IV0000042"]), ["IV0000042"])
        self.assertEqual(flow._named("0042", ["IV0000042", "IV0000142X0042"]), [])
        self.assertEqual(flow._named("c1 iv1 IV2", ["IV1", "IV2"]), ["IV1", "IV2"])

    def test_the_only_invoice_left_is_not_swapped_in_for_the_one_that_was_named(self):
        """点名的那张已不在（刚收清）、只剩另一张：不替人换成没说过的那张，出卡让他看。"""
        real = service.open_invoices
        left = lambda *args, **kw: {**(found := real(*args, **kw)),  # noqa: E731
                                    "items": [row for row in found["items"] if row["docnum"] != "IV1"]}
        with mock.patch.object(service, "open_invoices", side_effect=left):
            self.tap("a=col&s=start")
            self.type("IV1")
        self.assertEqual((self.step(), self.payload()["order"], self.payload()["picked"]), ("invoices", ["IV2"], []))

    def test_no_open_invoices_names_the_customer(self):
        T.S.table("ERP Customer")["X1"] = {"name": "X1", "express_company": "CO-1", "express_code": "99001",
                                          "customer_name": "shop one", "is_active": 1}
        self.tap("a=col&s=start")
        with mock.patch.object(T.snapshot, "request", return_value="ready"):
            self.type("shop")
        self.assertEqual(self.last_text().split("\n")[:2], ["shop one", "No open invoices"])

    def test_one_open_invoice_read_while_waiting_goes_on_to_the_method_question(self):
        """选客户时电脑还在读、读好了只有一张：等到的那条回复直接是收款方式；收款方式也还在读，就出卡、那张已勾好。"""
        real = service.open_invoices
        reading = lambda *args, **kw: {**real(*args, **kw), "items": [], "refresh": "reading"}  # noqa: E731
        for methods_reading in (False, True):
            with self.subTest(methods_reading=methods_reading):
                self.tap("a=col&s=start")
                with mock.patch.object(service, "open_invoices", side_effect=reading):
                    self.type("ลุงชัย", event="evt-w")
                self.assertEqual(self.step(), "customer")
                with contextlib.ExitStack() as stack:
                    if methods_reading:
                        stack.enter_context(mock.patch.object(
                            service, "_catalog", side_effect=C.CollectionError("express.masters_reading")))
                    line_receipt.resume("erp:col-read:U1")
                self.assertEqual(LINE.replies[-1][0], "r-evt-w")
                self.assertEqual(self.payload()["picked"], ["IV3"])
                if methods_reading:
                    self.assertEqual((self.step(), [item["label"] for item in self.flex_buttons()]),
                                     ("invoices", ["Selected", "Next step"]))
                    self.tap("a=col&s=invoices&v=done")
                self.assertEqual(self.step(), "method")
                self.assertIn("2100900 ร้านลุงชัย\nIV3 · 03/10/2569 · Due 50.00\n", self.last_text())

    def test_a_single_collection_method_is_not_asked(self):
        """同类：只有一种收款方式能选时不问，直接问金额，问句里写着是哪一种。"""
        only_cash = {"cash": True, "transfers": [], "discount": None}
        with mock.patch.object(service, "methods", return_value=only_cash):
            self.tap("a=col&s=start")
            self.type("ลุงชัย")
        self.assertEqual((self.step(), self.payload()["pending"]), ("amount", "@cash"))
        self.assertEqual(self.last_text().split("\n"),
                         ["2100900 ร้านลุงชัย", "IV3 · 03/10/2569 · Due 50.00", "1 selected · total 50.00", "Enter the amount for Cash"])

    def test_a_draft_refused_with_one_of_the_picked_invoices_left_says_why_and_goes_on(self):
        """建草稿时别人刚收走一张、剩下勾过的一张：说原因，接着问那张的收款方式。"""
        self.to_invoices(("IV1", "IV2"))
        self.pick("Cash")
        real = service.open_invoices
        left = lambda *args, **kw: {**(found := real(*args, **kw)),  # noqa: E731
                                    "items": [row for row in found["items"] if row["docnum"] != "IV1"]}
        with mock.patch.object(service, "open_invoices", side_effect=left), \
                mock.patch.object(service, "create_draft", side_effect=C.CollectionError(C.OVER_COLLECTED, {"available": {"IV1": "0.00"}})):
            self.type("1500")
        self.assertEqual((self.step(), self.payload()["picked"]), ("method", ["IV2"]))
        self.assertEqual([message["type"] for message in self.last()], ["text", "text"])
        self.assertIn("IV2", self.last()[1]["text"])
        self.assertIn("1 selected · total 500.00", self.last()[1]["text"])

    def test_a_typed_number_picks_that_numbered_choice(self):
        """12-03 线上真机：列着序号时打数字被当关键字搜。打序号＝点第几个按钮（找到的客户、收款方式），超出列表的照旧当关键字。"""
        self.tap("a=col&s=start")
        self.type("ร้าน")
        self.assertEqual([item["label"] for item in self.buttons()][:2], ["1. ร้านป้าแดง", "2. ร้านลุงชัย"])
        self.type("1")
        self.assertEqual((self.step(), self.payload()["customer"]), ("invoices", C1))
        self.tap("a=col&s=inv&v=IV1")
        self.tap("a=col&s=invoices&v=done")
        self.assertEqual(self.step(), "method")
        self.type("๑")                                   # 泰文数字 1 = Cash
        self.assertEqual((self.step(), self.payload()["pending"]), ("amount", "@cash"))

    def test_more_than_twelve_customers_asks_for_more_letters_and_an_exact_code_picks_directly(self):
        for index in range(15):
            T.S.table("ERP Customer")[f"X{index}"] = {"name": f"X{index}", "express_company": "CO-1",
                                                      "express_code": f"99{index:03d}", "customer_name": f"shop {index}",
                                                      "is_active": 1}
        self.tap("a=col&s=start")
        self.type("shop")
        # NLT 12-03 #11：先列前 12 个可点（可打序号），末行再请多打几个字
        lines = self.last_text().split("\n")
        self.assertEqual((lines[0], len(lines), lines[-1]),
                         ("Found 15. Tap the number to choose:", 14, "Too many matches; type a few more letters to narrow it down"))
        self.assertEqual(len(self.buttons()), 13)  # 12 个 + 取消
        self.assertEqual(self.step(), "customer")
        self.type("nothing like it")
        self.assertIn("No match for “nothing like it”", self.last_text())
        replies = len(LINE.replies)
        self.read.return_value = "reading"
        self.type("99007", event="evt-7")  # 整串编号：直接选上（快照里还没有这位客户的发票：请电脑读，先三个点）
        self.assertEqual((self.step(), self.payload()["customer"]), ("customer", "99007"))
        self.assertEqual(len(LINE.replies), replies)  # 不先回过程文字
        self.assertTrue(line_receipt.pending("erp:col-read:U1"))
        self.timeout()  # 等不到读好：原句「正在读取」+【刷新】
        self.assertEqual(LINE.replies[-1][0], "r-evt-7")
        self.assertEqual(self.last_text(), "Reading from Express")
        self.assertEqual(self.buttons()[0]["data"], "a=col&s=customer&v=99007")

    def test_invoices_read_while_waiting_are_the_reply(self):
        """选了客户、电脑还在读：读好了（共用通道交回那件，按请求号叫醒）接着回下一步，用选客户那次的回复令牌（用户 11-22）。"""
        T.S.table("ERP Customer")["X1"] = {"name": "X1", "express_company": "CO-1", "express_code": "99001",
                                          "customer_name": "shop one", "is_active": 1}
        self.tap("a=col&s=start")
        with mock.patch.object(T.snapshot, "request", return_value="reading"):
            self.type("99001", event="evt-8")
        found = json.loads(REDIS.values["site|pearnly:line:receipt:erp:col-read:U1"])
        self.assertEqual(found["args"], {"line_user_id": "U1", "step": "customer", "value": "99001"})
        topics = [key for key, value in REDIS.values.items() if isinstance(value, set) and "erp:col-read:U1" in value]
        book = topics[0].split(":")[-2] if topics else ""
        self.assertEqual(topics, ["site|pearnly:line:receipt-topic:cc-request:" + T.snapshot.request_key(book, "99001")])
        with mock.patch.object(T.snapshot, "request", return_value="reading"):
            line_receipt.resume("erp:col-read:U1")  # 叫醒了但还在读：不回，接着等
        self.assertTrue(line_receipt.pending("erp:col-read:U1"))
        with mock.patch.object(T.snapshot, "request", return_value="ready"):
            line_receipt.resume("erp:col-read:U1")
        self.assertEqual(LINE.replies[-1][0], "r-evt-8")
        self.assertIn("No open invoices", self.last_text())
        replies = len(LINE.replies)
        self.timeout()
        self.assertEqual(len(LINE.replies), replies)  # 结果回过了：不再回「正在读取」

    def test_methods_read_while_waiting_continue_with_the_method_question(self):
        """勾完发票点【下一步】、收款方式要的主档电脑还在读：先三个点，读好了接着问收款方式；等不到回「正在读取」+【查看结果】
        （点了接着出这一步，用户 11-22）。"""
        real = service._catalog
        reading = C.CollectionError("express.masters_reading")
        with mock.patch.object(service, "_catalog", side_effect=reading):
            self.tap("a=col&s=start")
            self.type(C1)
            self.tap("a=col&s=inv&v=IV1")
            replies = len(LINE.replies)
            self.tap("a=col&s=invoices&v=done", event="evt-n")
            self.assertEqual(len(LINE.replies), replies)  # 不先回「正在读取」
            self.assertEqual(self.step(), "invoices")
            line_receipt.resume("erp:col-read:U1")  # 叫醒了还在读：接着等
            self.assertEqual(len(LINE.replies), replies)
        with mock.patch.object(service, "_catalog", side_effect=real):
            line_receipt.resume("erp:col-read:U1")
        self.assertEqual(LINE.replies[-1][0], "r-evt-n")
        self.assertIn("Choose the collection method", self.last_text())
        self.assertEqual(self.step(), "method")
        self.assertIn("site|pearnly:line:receipt-topic:cc-request:erp_masters:", "".join(
            key for key, value in REDIS.values.items() if isinstance(value, set)))  # 主档那件读好时按请求号叫醒

    def test_methods_still_reading_after_the_wait_offer_view_result(self):
        reading = C.CollectionError("express.masters_reading")
        with mock.patch.object(service, "_catalog", side_effect=reading):
            self.tap("a=col&s=start")
            self.type(C1)
            self.tap("a=col&s=inv&v=IV1")
            self.tap("a=col&s=invoices&v=done", event="evt-n")
            self.timeout()
        self.assertEqual(LINE.replies[-1][0], "r-evt-n")
        self.assertEqual(self.last_text(), "Reading from Express")
        self.assertEqual([item["label"] for item in self.buttons()], ["View result", "Change customer", "Cancel"])
        self.tap(self.buttons()[0]["data"], event="evt-v")  # 【查看结果】：主档读好了就接着问收款方式
        self.assertIn("Choose the collection method", self.last_text())

    def test_a_customer_that_cannot_be_read_now_says_why_not_no_open_invoices(self):
        # 11-12 三星实测：读不到（电脑没连 / 要更新）时说「没有未收清的发票」会误导收款员
        T.S.table("ERP Customer")["X1"] = {"name": "X1", "express_company": "CO-1", "express_code": "99001",
                                          "customer_name": "shop one", "is_active": 1}
        for state, text in (("offline", "No computer connected"), ("outdated", "CC Desktop needs an update")):
            with mock.patch.object(T.snapshot, "request", return_value=state):
                self.tap("a=col&s=start")
                self.type("99001")
                self.assertIn(text, self.last_text())
                self.assertNotIn("No open invoices", self.last_text())
                self.pick("Cancel")

    def test_more_invoices_than_one_card_holds(self):
        # 限制整改 M10（12-22）：原来只取前 50 张，不说还有，打第 51 张的单号也对不上
        rows = [{"docnum": f"IV6900{n:03}", "available": "10.00", "doc_date": "2026-01-01", "rectyp": "3"} for n in range(80)]
        found = {"items": rows, "refresh": "ready"}
        with mock.patch.object(service, "open_invoices", return_value=found):
            self.tap("a=col&s=start")
            self.type(C1)
            card = json.dumps(self.last(), ensure_ascii=False)
            self.assertLess(len(card.encode()), 50_000)  # LINE：一条 carousel 最多 50KB
            self.assertEqual(len([item for item in self.flex_buttons() if "s=inv&" in item["data"]]), 50)
            self.assertEqual(card.count("30 more items"), 1)
            self.assertNotIn("IV6900079", card)
            self.type("IV6900079")
            card = json.dumps(self.last(), ensure_ascii=False)
            self.assertEqual(self.payload()["picked"], ["IV6900079"])
            self.assertIn("IV6900079", card)  # 勾上的一定列出来
            self.assertIn("1 selected · total 10.00", card)
            SESSIONS["U1"]["payload"]["picked"] = [row["docnum"] for row in rows[:50]]
            self.type("IV6900079")  # 满 50 张再勾：当场说，不加进去
            self.assertEqual(self.last_text(), "At most 50 invoices")
            self.assertEqual(len(self.payload()["picked"]), 50)
            SESSIONS["U1"]["payload"]["picked"] = ["IV6900079"]
            self.tap("a=col&s=inv&v=IV6900000")
            self.assertEqual(len([item for item in self.flex_buttons() if "s=inv&" in item["data"]]), 50)

    def test_picking_invoices_toggles_and_shows_the_running_total(self):
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV2")
        footer = json.dumps(self.last(), ensure_ascii=False)
        self.assertIn("1 selected · total 500.00", footer)
        self.tap("a=col&s=inv&v=IV1")
        self.assertIn("2 selected · total 1,500.00", json.dumps(self.last(), ensure_ascii=False))
        self.assertEqual([item["label"] for item in self.flex_buttons()], ["Selected", "Selected", "Next step"])
        self.tap("a=col&s=inv&v=IV2")
        self.assertEqual(self.payload()["picked"], ["IV1"])
        self.tap("a=col&s=inv&v=IV3")  # 别的客户的发票：不是这一步给的
        self.assertEqual(self.last_text(), "This option is no longer current")

    def test_typing_on_the_invoice_step_picks_a_listed_invoice_or_switches_customer(self):
        """NLT 12-03 #10：选发票那步打字原来只把同一张卡原样再发一次。打列表里的单号＝点这一行；打别的客户（编号、名称、发票号）＝
        换过去；都对不上，卡上面说找不到；还是这位客户的，勾的不动。"""
        self.tap("a=col&s=start")
        self.type(C1)
        self.type("iv2")
        self.assertEqual(self.payload()["picked"], ["IV2"])
        self.type("ร้านป้า")                              # 还是这位客户：勾的不动、照出卡
        self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", ["IV2"]))
        self.type("no such thing")
        self.assertEqual((self.last()[0]["text"], self.last()[1]["type"]), ("No match for “no such thing”", "flex"))
        self.assertEqual(self.payload()["picked"], ["IV2"])
        self.type("IV3")                                  # 别的客户的发票号：换到那位客户，只有这一张就直接问收款方式（12-22）
        self.assertEqual((self.step(), self.payload()["customer"], self.payload()["order"], self.payload()["picked"]),
                         ("method", "2100900", ["IV3"], ["IV3"]))
        self.tap("a=col&s=start")
        self.type(C1)
        self.type("ร้าน")                                 # 对上好几位：回到选客户、列出来点
        self.assertEqual((self.step(), [item["label"] for item in self.buttons()][:2]), ("customer", ["1. ร้านป้าแดง", "2. ร้านลุงชัย"]))
        self.type("1")
        self.assertEqual((self.step(), self.payload()["customer"]), ("invoices", C1))
        self.tap("a=col&s=inv&v=IV1")
        self.type("ร้าน")                                 # 列出来以后点回同一位客户：勾过的还在
        self.type("1")
        self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", ["IV1"]))

    def test_four_or_more_letters_of_a_listed_invoice_number_pick_it_when_only_one_has_them(self):
        """评审：打单号的一段（同客户栏 4 个字起）原来落到找客户、又找回这位客户，卡原样重发、没有提示。"""
        T.snapshot.replace("CO-1", T.BOOK["key"], [{"docnum": "IV0000042", "customer": C1, "net": "9", "remaining": "9"}],
                           "2026-11-11T03:00:00+00:00", customer=C1, offsets=False)
        self.tap("a=col&s=start")
        self.type(C1)
        self.assertIn("IV0000042", self.payload()["order"])
        self.type("0042")
        self.assertEqual(self.payload()["picked"], ["IV0000042"])

    def test_typing_something_unexpected_on_a_button_step_says_no_match_before_asking_again(self):
        """NLT 12-03 #10 同类：按钮那几步（收款方式等）打了对不上的字，原来不说就重问；现在先说没有这位客户（12-26：原来只说「找不到」，
        看不出找的是什么），带【更换客户】【取消】再问这一步。"""
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV1")
        self.tap("a=col&s=invoices&v=done")
        self.type("hello")
        self.assertEqual(self.step(), "method")
        self.assertEqual(self.last_text().split("\n")[0], "No customer matches “hello”")
        self.assertEqual([item["label"] for item in self.buttons()][-2:], ["Change customer", "Cancel"])
        self.assertIn("Choose the collection method", self.last_text())

    def test_an_invoice_row_is_tapped_as_a_whole_and_its_state_wraps_instead_of_being_cut(self):
        """NLT 12-03 #12：选中后按钮字被截成「เลือก…」（按钮字不换行、只占一行的 1/3）。改成整行可点、右边的状态是能换行的字。"""
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV1")
        rows = []

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "box" and node.get("action"):
                    rows.append(node)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(self.last())
        self.assertEqual([parse_qs(row["action"]["data"])["v"] for row in rows], [["IV1"], ["IV2"]])
        for row, label in zip(rows, ("Selected", "Select")):
            state = row["contents"][-1]
            self.assertEqual((state["type"], state["contents"][0]["text"], state["contents"][0]["wrap"]), ("box", label, True))
        self.assertNotIn('"type": "button", "style": "primary", "height": "sm", "color": "#6B3FF2", "action": {"type": "postback", '
                         '"label": "Selected"', json.dumps(self.last()))

    def test_invoice_balances_already_reserved_by_another_collector_are_shown_net(self):
        T.Base.draft(self, "600", user="b@x")
        frappe.session.user = "b@x"
        made = service.listed("CO-1")["items"][0]
        service.release(made["name"], made["version"], "line:other")
        frappe.session.user = "Guest"
        self.tap("a=col&s=start")
        self.type(C1)
        self.assertEqual(self.payload()["due"], {"IV1": "400.00", "IV2": "500.00"})

    def test_twelve_customers_are_buttons_thirteen_ask_to_type(self):
        """12-18「超过 12 个才让输入匹配」：问客户前先取 13 位判多少（`service.customers` 空词），不超过 12 位直接列序号按钮，
        13 位起请打字（第二行照 `service.customers` 实际认的字段）。"""
        rows = [{"code": f"C{n:02d}", "name": f"Shop {n:02d}", "tax_id": ""} for n in range(1, 14)]

        def customers(count):
            def found(company, q="", start=0, limit=12):
                hit = [row for row in rows[:count] if q.casefold() in (row["code"] + row["name"]).casefold()]
                return {"items": hit[start:start + limit], "total": len(hit)}
            return found

        with mock.patch.object(service, "customers", side_effect=customers(12)):
            self.tap("a=col&s=start")
            self.assertEqual(self.last_text().splitlines()[:2], ["Choose the customer", "1. C01 Shop 01"])
            self.assertNotIn("find it", self.last_text())
            self.assertEqual(len(self.buttons()), 13)  # 12 位 + 取消
            with mock.patch.object(flow, "_pick_customer") as picked:
                self.type("12")                         # 列着序号时打数字＝点第 12 位
            self.assertEqual(picked.call_args.args[2], "C12")
        self.tap("a=col&s=cancel&v=" + (self.payload().get("turn") or ""))
        with mock.patch.object(service, "customers", side_effect=customers(13)):
            self.tap("a=col&s=start")
            self.assertEqual(self.last_text().splitlines(),
                             ["Choose the customer", "Type the customer name, code, tax ID, phone or document number to find it"])
            self.assertEqual([item["label"] for item in self.buttons()], ["Cancel"])
            with mock.patch.object(flow, "_pick_customer") as picked:
                self.type("C13")                        # 编号打全：直接选上
            self.assertEqual(picked.call_args.args[2], "C13")

    def test_stale_buttons_from_another_step_ask_the_current_step_again(self):
        # 卡片有效期 A7：旧步骤的按钮不跳步，吃下、照当前这一步再问
        self.tap("a=col&s=start")
        before = dict(self.payload())
        self.tap("a=col&s=method&v=%40cash")
        # 先说一句已失效（同采购、销售），同一次回复里接着当前这一步
        self.assertEqual((self.last_text().splitlines()[:2], self.step()), (["This option is no longer current", "Choose the customer"], "customer"))
        self.assertEqual(self.payload(), before)
        self.to_invoices(("IV1",))
        self.tap("a=col&s=customer&v=" + C1)  # 方式那一步点了客户按钮：再问方式
        self.assertEqual(self.step(), "method")
        self.assertIn("Choose the collection method", self.last_text())
        self.pick("Cash")
        self.type("1000")
        self.assertEqual(self.step(), "card")
        self.tap("a=col&s=more&v=later")  # 卡片那一步点了旧按钮：重出当前卡
        self.assertEqual(self.step(), "card")
        self.assertIn("Save", [item["label"] for item in self.flex_buttons()])

    def test_ask_again_gives_the_current_step_for_the_menu_card_without_sending(self):
        """真机 12-01：收款答题中打「เมนู」回菜单卡，卡后把当前这一步重新出一次（`ask_again` 只拼消息、不发送，调用方拼进同一次回复）。"""
        self.assertEqual(flow.ask_again("U1", "a@x"), [])               # 没在收款里
        self.tap("a=col&s=start")
        asked, sent = self.last(), len(LINE.replies)
        again = flow.ask_again("U1", "a@x")
        self.assertEqual((again, len(LINE.replies), self.step()), (asked, sent, "customer"))
        self.to_invoices(("IV1",))
        self.assertEqual(self.step(), "method")
        asked, sent = self.last(), len(LINE.replies)
        self.assertEqual([m.get("text") for m in flow.ask_again("U1", "a@x")], [m.get("text") for m in asked])
        self.assertEqual((len(LINE.replies), self.step()), (sent, "method"))
        self.pick("Cash")                                                  # 重问后照常接着答
        self.type("1000")
        self.assertEqual(self.step(), "card")
        self.assertEqual(flow.ask_again("U1", "nobody@x"), [])            # 没有收款岗位的账号：不重问

    def test_an_old_cancel_asks_the_current_step_again(self):
        self.tap("a=col&s=start")
        old_cancel = next(item["data"] for item in self.buttons() if item["label"] == "Cancel")
        self.type(C1)
        self.tap(old_cancel)
        self.assertEqual(self.step(), "invoices")
        self.assertIn("Next step", [item["label"] for item in self.flex_buttons()])

    def test_a_button_after_the_session_ended_says_expired(self):
        self.tap("a=col&s=start")
        SESSIONS.clear()
        self.tap("a=col&s=customer&v=" + C1)
        self.assertEqual(self.last_text(), "This item has expired. Please start again.")

    def test_cancel_clears_the_session(self):
        self.tap("a=col&s=start")
        self.pick("Cancel")
        self.assertEqual((self.last_text(), SESSIONS.get("U1")), ("Cancelled", None))
        self.assertFalse(self.type("anything"))  # 不在收款里：交给别的处理


class GoingBack(Base):
    """12-26 真实对话：唯一匹配直接到收款方式，看不出是哪位客户、哪一张；到了这步想换客户只能重发菜单命令。"""

    def labels(self):
        return [item["label"] for item in self.buttons()]

    def one(self):
        """2100900 只有一张未收：打编号直接到收款方式。"""
        self.tap("a=col&s=start")
        self.type("2100900")
        self.assertEqual(self.step(), "method")

    def test_the_method_question_opens_with_the_customer_and_each_invoice(self):
        self.to_invoices()
        self.assertEqual(self.last_text().split("\n")[:5],
                         ["2100883 ร้านป้าแดง", "IV1 · 01/10/2569 · Due 1,000.00", "IV2 · 05/10/2569 · Due 500.00",
                          "2 selected · total 1,500.00", "Choose the collection method"])
        self.pick("Cash")  # 方式刚问过、明细刚列过：金额这一问只留客户与合计
        self.assertEqual(self.last_text().split("\n"),
                         ["2100883 ร้านป้าแดง", "2 selected · total 1,500.00", "Enter the amount for Cash"])

    def test_many_invoices_list_five_and_count_the_rest(self):
        payload = {"customer": "C", "customer_name": "N", "picked": [f"IV{n}" for n in range(1, 9)],
                   "due": {f"IV{n}": "10.00" for n in range(1, 9)}, "dates": {f"IV{n}": "2026-10-01" for n in range(1, 9)}, "kinds": {"IV2": "5"}}
        self.assertEqual(flow._status_line(payload, detail=True).split("\n"),
                         ["C N", "IV1 · 01/10/2569 · Due 10.00", "IV2 · Credit Note · 01/10/2569 · Due -10.00",
                          *(f"IV{n} · 01/10/2569 · Due 10.00" for n in (3, 4, 5)),
                          "3 more items", "8 selected · total 60.00"])

    def test_change_customer_and_cancel_are_on_every_step_after_the_customer(self):
        ends = ["Change customer", "Cancel"]
        self.AUTO_PICK = False
        self.tap("a=col&s=start")
        self.assertEqual(self.labels()[-1:], ["Cancel"])
        self.assertNotIn("Change customer", self.labels())
        self.type(C1)
        self.assertEqual((self.step(), self.labels()), ("invoices", ends))
        self.tap("a=col&s=inv&v=IV1")
        self.tap("a=col&s=inv&v=IV2")
        self.tap("a=col&s=invoices&v=done")
        self.assertEqual((self.step(), self.labels()[-2:]), ("method", ends))
        self.pick("…BBL/กระแส")
        self.assertEqual((self.step(), self.labels()), ("amount", ["1,500.00", "Change method", *ends]))
        self.type("700")
        self.assertEqual((self.step(), self.labels()), ("voucher", ["Change method", *ends]))
        self.type("hello")  # 等照片时打字：照样要照片
        self.assertEqual((self.step(), self.labels()), ("voucher", ["Change method", *ends]))
        flow.store_voucher("U1", "a@x", "m1", "s.jpg", self.payload()["voucher_for"], "r-v")
        self.assertEqual((self.step(), self.labels()[-2:]), ("more", ends))
        self.pick("Collect later")
        self.assertEqual((self.step(), self.labels()[-2:]), ("split", ends))
        self.pick("Enter each")
        self.assertEqual((self.step(), self.labels()[-2:]), ("each", ends))
        self.type("700")
        self.type("0")
        self.assertEqual((self.step(), self.labels()), ("pick", ["Pick a date", *ends]))

    def test_change_customer_starts_the_customer_step_again_without_the_old_answers(self):
        self.to_invoices(("IV1",))
        self.pick("Cash")
        old = next(item for item in self.buttons() if item["label"] == "Change customer")["data"]
        self.pick("Change customer")
        self.assertEqual((self.step(), self.last_text().split("\n")[0]), ("customer", "Choose the customer"))
        for key in ("customer", "picked", "pending", "cash", "methods", "due"):
            self.assertNotIn(key, self.payload())
        self.type("2100900")
        self.assertEqual((self.step(), self.payload()["picked"]), ("method", ["IV3"]))
        self.tap_old(old)  # 旧消息上的【更换客户】不动正在录的
        self.assertIn("This option is no longer current", self.last_text())
        self.tap("a=col&s=cancel&v=" + self.payload()["turn"])
        self.tap(old)
        self.assertEqual(self.last_text(), flow.EXPIRED)

    def test_another_customer_typed_at_the_method_or_amount_step_switches(self):
        for step in ("method", "amount"):
            with self.subTest(step):
                self.one()
                if step == "amount":
                    self.pick("Cash")
                self.type("ป้าแดง")  # 系统直接选上的那位，没录过别的：只对上一位就换过去
                self.assertEqual((self.step(), self.payload()["customer"], self.payload()["picked"]), ("invoices", C1, []))
                self.assertNotIn("pending", self.payload())
        self.to_invoices(("IV1",))
        self.type("ลุงชัย")  # 自己勾过发票的：列出来点，不直接换
        self.assertEqual((self.step(), self.labels()[:1]), ("customer", ["1. ร้านลุงชัย"]))
        self.pick("ร้านลุงชัย")
        self.assertEqual((self.step(), self.payload()["customer"]), ("method", "2100900"))

    def test_numbers_and_confirm_words_are_never_looked_up_as_a_customer(self):
        for typed in ("5,625.00", "2100883", "5625 บาท", "๕๖๒๕", "0812345678", "ok"):
            with self.subTest(typed):
                self.one()
                with mock.patch.object(service, "customers", side_effect=AssertionError("searched")):
                    self.type(typed)
                self.assertEqual((self.step(), self.payload()["customer"]), ("method", "2100900"))
                self.assertEqual(self.last_text().split("\n")[0], "2100900 ร้านลุงชัย")  # 不说「找不到」，照这一步再问
        self.pick("Cash")
        with mock.patch.object(service, "customers", side_effect=AssertionError("searched")):
            for typed in ("9,999", "50 บาท"):
                self.type(typed)
                self.assertEqual(self.step(), "amount")

    def test_a_word_no_customer_has_keeps_the_step(self):
        self.one()
        self.pick("Cash")
        self.type("hello")
        self.assertEqual((self.step(), self.last_text().split("\n")), ("amount", ["Enter a valid amount", "Enter the amount for Cash"]))
        self.assertEqual(self.labels(), ["50.00", "Change method", "Change customer", "Cancel"])
        self.type("ลุงชัย")  # 还是这位客户
        self.assertEqual((self.step(), self.payload()["customer"]), ("amount", "2100900"))

    def test_after_money_was_entered_a_typed_word_does_not_switch_the_customer(self):
        self.to_invoices(("IV1",))
        self.pick("Cash")
        self.type("400")
        self.pick("Add a method")
        self.type("ลุงชัย")
        self.assertEqual((self.step(), self.payload()["customer"], self.payload()["cash"]), ("method", C1, "400.00"))
        self.assertIn("Change customer", self.labels())

    def test_a_method_can_be_typed_by_name(self):
        self.one()
        self.type("cash")
        self.assertEqual((self.step(), self.payload()["pending"]), ("amount", "@cash"))
        self.one()
        self.type("SCB")  # 两种：不猜，照这一步再问
        self.assertEqual((self.step(), self.last_text().split("\n")[0]), ("method", "2100900 ร้านลุงชัย"))

    def test_change_method_drops_only_the_one_being_entered(self):
        self.to_invoices(("IV1",))
        self.pick("Cash")
        self.pick("Change method")
        self.assertEqual((self.step(), self.payload()["methods"]), ("method", []))
        self.pick("Cash")
        self.type("400")
        self.pick("Add a method")
        self.pick("…BBL/กระแส")
        self.pick("600.00")  # 全额按钮：直接进下一步
        self.assertEqual(self.step(), "voucher")
        self.pick("Change method")
        self.assertEqual((self.step(), self.payload()["cash"], self.payload()["methods"]), ("method", "400.00", []))
        flow.store_voucher("U1", "a@x", "m1", "s.jpg", "TB", "r-v")  # 换了方式以后才到的照片：不挂
        self.assertEqual((self.step(), self.payload()["methods"]), ("method", []))
        self.assertIn("Received 400.00 · due 600.00", self.last_text())
        self.tap("a=col&s=cancel&v=" + self.payload()["turn"])

    def test_change_method_while_entering_a_discount_goes_back_to_the_choices(self):
        self.to_invoices(("IV1",))
        self.pick("Cash")
        self.type("400")
        self.pick("Discount")
        self.pick("Change method")
        self.assertEqual((self.step(), self.labels()[:3]), ("more", ["Add a method", "Discount", "Collect later"]))

    def test_cancel_can_be_typed(self):
        for typed in ("ยกเลิก", " Cancel "):
            self.one()
            self.type(typed)
            self.assertEqual((self.last_text(), self.step()), ("Cancelled", None))

    def test_change_customer_while_a_draft_waits_for_its_slip_drops_the_draft(self):
        name = self._draft_without_slip()
        self.pick("Change customer")
        self.assertEqual(self.step(), "customer")
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.WITHDRAWN)

    def _draft_without_slip(self):
        frappe.session.user = "a@x"
        try:
            card = service.create_draft("CO-1", C1, [{"docnum": "IV1", "amount": "1000"}],
                                        methods=[{"prefix": "TB", "amount": "1000", "voucher": ""}], source="line")
            flow._show_card("U1", {}, card, "r-card")
        finally:
            frappe.session.user = "Guest"
        self.assertEqual((self.step(), self.labels()), ("voucher", ["Change customer", "Cancel"]))
        return card["name"]

    def test_twelve_methods_leave_room_for_both_buttons_and_the_last_is_typed(self):
        rows = {"cash": False, "discount": None, "transfers": [{"prefix": f"T{n:02d}", "name": f"Bank {n:02d}", "label": f"Bank {n:02d}"}
                                                               for n in range(1, 13)]}
        with mock.patch.object(service, "methods", return_value=rows):
            self.one()
            self.assertEqual((len(self.labels()), self.labels()[-2:]), (13, ["Change customer", "Cancel"]))
            self.assertIn("12. Bank 12", self.last_text())
            self.type("12")
        self.assertEqual((self.step(), self.payload()["pending"]), ("amount", "T12"))


class Amounts(Base):
    def test_overcollection_is_refused_and_asked_again(self):
        self.to_invoices()
        self.pick("Cash")
        self.type("2000")
        self.assertIn("More than the amount due 1,500.00. Enter the amount again", self.last_text())
        self.type("abc")
        self.assertIn("Enter a valid amount", self.last_text())
        self.type("1.234")
        self.assertIn("Enter a valid amount", self.last_text())
        self.assertEqual((self.step(), self.payload()["cash"]), ("amount", "0"))

    def test_cash_plus_transfer_with_a_voucher_and_a_discount(self):
        self.to_invoices()
        self.pick("Cash")
        self.type("1000")
        self.assertEqual(self.step(), "more")
        self.assertIn("Received 1,000.00 · due 500.00", self.last_text())
        self.assertEqual([item["label"] for item in self.buttons()], ["Add a method", "Discount", "Collect later", "Change customer", "Cancel"])
        self.tap("a=col&s=more&v=method")
        self.assertNotIn("Cash", [item["label"] for item in self.buttons()])  # 现金已用过
        self.tap("a=col&s=method&v=BB")
        self.type("400")
        self.assertEqual((self.step(), self.last_text()), ("voucher", "Send a photo of the transfer slip"))
        self.type("ok")  # 等凭证时打字：再请发照片
        self.assertEqual(self.last_text(), "Send a photo of the transfer slip")
        flow.receive_voucher("U1", "a@x", {"type": "image", "id": "M1"}, "r-img")
        path, kwargs = self.enqueued[-1]
        self.assertEqual((path, kwargs["prefix"], LINE.loading), ("pearnly_erp_portal.integrations.line_collection.store_voucher",
                                                                  "BB", ["U1"]))
        flow.store_voucher(**{key: value for key, value in kwargs.items() if key not in ("queue", "enqueue_after_commit")})
        self.assertEqual(self.step(), "more")
        voucher = self.payload()["methods"][0]["voucher"]
        self.assertTrue(voucher)
        self.assertEqual((T.S.table("File")[voucher]["owner"], T.S.table("File")[voucher]["is_private"]), ("a@x", 1))
        self.tap("a=col&s=more&v=discount")
        self.type("100")
        self.assertEqual(self.step(), "card")
        frappe.session.user = "a@x"
        card = service.card(self.payload()["name"])
        frappe.session.user = "Guest"
        self.assertTrue(card["ready"])
        self.assertEqual((card["cash"], card["transfer"], card["discount"], card["total"]),
                         ("1000.00", "400.00", "100.00", "1500.00"))
        self.assertEqual([(row["prefix"], row["amount"], bool(row["voucher"])) for row in card["methods"]],
                         [("BB", "400.00", True), ("DC", "100.00", False)])

    def test_collect_later_with_the_balance_on_a_chosen_invoice(self):
        self.to_invoices()
        self.pick("Cash")
        self.type("1200")
        self.tap("a=col&s=more&v=later")
        self.assertEqual(self.step(), "split")
        self.assertEqual([item["label"] for item in self.buttons()], ["Oldest first", "IV1", "IV2", "Enter each", "Change customer", "Cancel"])
        self.tap("a=col&s=split&v=IV1")
        self.assertEqual(self.step(), "card")
        rows = {row["docnum"]: str(row["amount"]) for row in T.S.table("ERP Collection Invoice").values()}
        self.assertEqual(rows, {"IV1": "700.00", "IV2": "500.00"})

    def test_collect_later_oldest_first(self):
        self.to_invoices()
        self.pick("Cash")
        self.type("1200")
        self.tap("a=col&s=more&v=later")
        self.tap("a=col&s=split&v=%40oldest")
        rows = {row["docnum"]: str(row["amount"]) for row in T.S.table("ERP Collection Invoice").values()}
        self.assertEqual(rows, {"IV1": "1000.00", "IV2": "200.00"})

    def test_collect_later_each_invoice_typed_and_a_wrong_total_starts_again(self):
        self.to_invoices()
        self.pick("Cash")
        self.type("1200")
        self.tap("a=col&s=more&v=later")
        self.tap("a=col&s=split&v=%40each")
        self.assertIn("Enter the amount for IV1", self.last_text())
        self.type("100")
        self.type("100")
        self.assertIn("Total 200.00 does not match 1,200.00", self.last_text())
        self.assertEqual((self.step(), self.payload()["at"]), ("each", 0))
        self.type("1100")
        self.assertIn("More than the amount due 1,000.00", self.last_text())
        self.type("900")
        self.assertIn("300.00", [item["label"] for item in self.buttons()])  # 最后一张给出剩下的那个数
        self.type("300")
        self.assertEqual(self.step(), "card")
        rows = {row["docnum"]: str(row["amount"]) for row in T.S.table("ERP Collection Invoice").values()}
        self.assertEqual(rows, {"IV1": "900.00", "IV2": "300.00"})

    def test_amount_buttons_of_the_invoice_before_do_not_fill_the_next_one(self):
        """D-42（12-23）：逐张填金额，按钮只有一个数，第 1 张的旧按钮原来会填到第 2 张。"""
        self.to_invoices()
        self.pick("Cash")
        self.type("1200")
        self.tap("a=col&s=more&v=later")
        self.tap("a=col&s=split&v=%40each")
        old = [item["data"] for item in self.buttons() if "s=each" in item["data"]]
        self.tap(old[0])                               # IV1 = 1000
        for data in (*old, "a=col&s=each&v=200"):       # 含没带号的（这版之前发出去的）
            self.tap_old(data)
            self.assertIn("Enter the amount for IV2", self.last_text())
        self.tap(next(item["data"] for item in self.buttons() if item["label"] == "200.00"))
        self.assertEqual(self.step(), "card")
        rows = {row["docnum"]: str(row["amount"]) for row in T.S.table("ERP Collection Invoice").values()}
        self.assertEqual(rows, {"IV1": "1000.00", "IV2": "200.00"})

    def test_buttons_of_the_collection_before_do_not_move_the_new_one(self):
        """上一笔的金额按钮、选发票卡上的【下一步】与发票行：新的一笔不动，照当前这一步再问；眼前那条上的照常。"""
        self.tap("a=col&s=start")
        self.type(C1)
        sheet = [item["data"] for item in self.flex_buttons()]
        self.tap("a=col&s=inv&v=IV2")
        self.tap("a=col&s=invoices&v=done")
        self.pick("Cash")
        amount = self.buttons()[0]["data"]
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV1")
        for data in (*sheet, "a=col&s=inv&v=IV1", "a=col&s=invoices&v=done", "a=col&s=invoices"):
            self.tap_old(data)
            self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", ["IV1"]))
        card = {item["label"]: item["data"] for item in self.flex_buttons()}
        self.tap("a=col&s=inv&v=IV2")
        self.tap(card["Next step"])                    # 同一张卡上勾完接着点【下一步】：勾选换了步号，照样认
        self.assertEqual((self.step(), self.payload()["picked"]), ("method", ["IV1", "IV2"]))
        self.pick("Cash")
        self.tap_old(amount)
        self.assertIn("Enter the amount for", self.last_text())
        self.tap(self.buttons()[0]["data"])
        self.assertEqual(self.step(), "card")

    def test_buttons_of_every_earlier_step_leave_the_current_step_alone(self):
        """走到问收款方式时，前面每一步那几条上的按钮（选客户、发票卡、【取消】）都不动这一笔。"""
        self.tap("a=col&s=start")
        old = [item["data"] for item in self.buttons()]
        self.type(C1)
        old += [item["data"] for item in self.flex_buttons()]
        self.tap("a=col&s=inv&v=IV1")
        self.tap("a=col&s=invoices&v=done")
        self.assertEqual(self.step(), "method")
        for data in old:
            sent = len(LINE.replies)
            self.tap_old(data)
            self.assertEqual((self.step(), len(LINE.replies) - sent), ("method", 1))
            self.assertEqual([message.get("text", "").splitlines()[0] for message in self.last()][0], "This option is no longer current")
        self.pick("Cash")   # 点眼前的不说这句
        self.assertNotIn("no longer current", self.last_text())

    def test_an_invoice_card_open_since_before_the_numbers_is_shown_again(self):
        """这版上线时正停在选发票卡上：卡上的按钮没带号，点了重出一张能点的卡，不卡住。"""
        self.tap("a=col&s=start")
        self.type(C1)
        SESSIONS["U1"]["payload"].pop("sheet")
        flow.answer("U1", "a@x", "a=col&s=inv&v=IV1", "r-old", "evt-old")
        self.assertEqual(self.payload()["picked"], [])
        flow.answer("U1", "a@x", self.flex_buttons()[0]["data"], "r-new", "evt-new")
        self.assertEqual(self.payload()["picked"], ["IV1"])

    def test_a_single_invoice_partly_collected_goes_straight_to_the_card(self):
        self.to_invoices(("IV1",))
        self.pick("Cash")
        self.type("250")
        self.tap("a=col&s=more&v=later")
        self.assertEqual(self.step(), "card")
        self.assertEqual([str(row["amount"]) for row in T.S.table("ERP Collection Invoice").values()], ["250.00"])

    def test_a_transfer_without_a_voucher_asks_for_the_photo_before_any_card(self):
        # 用户 11-19「问完再出卡」：缺凭证时只要照片，收到后才出确认卡（卡发出后不再追问）
        frappe.session.user = "a@x"
        made = service.create_draft("CO-1", C1, [{"docnum": "IV2", "amount": "500"}],
                                    methods=[{"prefix": "BB", "amount": "500"}])
        frappe.session.user = "Guest"
        self.assertFalse(made["ready"])
        flow._show_card("U1", {}, made, "r-x")
        self.assertEqual(self.flex_buttons(), [])
        self.assertEqual(self.last_text(), "Send a photo of the transfer slip")
        self.assertEqual([item["action"]["label"] for item in self.last()[-1]["quickReply"]["items"]], ["Change customer", "Cancel"])
        self.assertEqual((self.step(), self.payload()["voucher_for"]), ("voucher", "BB"))
        self.type("ok")  # 等凭证时打字：再请发照片，仍不出卡
        self.assertEqual((self.flex_buttons(), self.last_text()), ([], "Send a photo of the transfer slip"))
        self.tap(f"a=col&s=ok&n={made['name']}&ver=1")  # 伪造的【确认】：服务端照样拒
        self.assertEqual(T.S.table("ERP Collection")[made["name"]]["status"], C.DRAFT)
        flow.receive_voucher("U1", "a@x", {"type": "image", "id": "M2"}, "r-img")
        _path, kwargs = self.enqueued[-1]
        flow.store_voucher(**{key: value for key, value in kwargs.items() if key not in ("queue", "enqueue_after_commit")})
        self.assertEqual(self.step(), "card")
        self.assertEqual(self.payload()["version"], 2)
        self.assertIn("Save", [item["label"] for item in self.flex_buttons()])


    def _two_slips(self):
        """连发两张：两张都在等凭证那一步收到，后台先后处理。"""
        for message in ("M1", "M2"):
            flow.receive_voucher("U1", "a@x", {"type": "image", "id": message}, f"r-{message}")
        jobs = [{key: value for key, value in kwargs.items() if key not in ("queue", "enqueue_after_commit")}
                for _path, kwargs in self.enqueued[-2:]]
        flow.store_voucher(**jobs[0])
        return jobs[1]

    def test_the_second_slip_photo_is_answered_and_the_first_stays(self):
        # 限制整改 M38（12-22）：原来第二张存完就删、不回话
        self.to_invoices(("IV2",))
        self.tap(next(item["data"] for item in self.buttons() if "BB" in item["data"]))
        self.type("500")
        second = self._two_slips()
        self.assertEqual(self.step(), "pick")
        kept = [row["voucher"] for row in self.payload()["methods"]]
        flow.store_voucher(**second)
        self.assertIn("the first photo is used", self.last_text())
        self.assertIn("datetimepicker", json.dumps(self.last()))  # 当前这一步再问一遍，按钮不被这句盖掉
        self.assertEqual(([row["voucher"] for row in self.payload()["methods"]], self.step()), (kept, "pick"))
        self._auto_pick("U1", "evt-img")  # 第二张更晚才处理到，确认卡已经出了：照样说，卡再出一张
        self.assertEqual(self.step(), "card")
        flow.store_voucher(**second)
        self.assertIn("the first photo is used", self.last_text())
        self.assertIn("Save", [item["label"] for item in self.flex_buttons()])

    def test_the_buttons_of_a_part_payment_stay_after_the_second_slip(self):
        self.to_invoices(("IV1",))
        self.tap(next(item["data"] for item in self.buttons() if "BB" in item["data"]))
        self.type("400")
        second = self._two_slips()
        self.assertEqual(self.step(), "more")
        labels = [item["label"] for item in self.buttons()]
        flow.store_voucher(**second)
        self.assertIn("the first photo is used", self.last_text())
        self.assertEqual([item["label"] for item in self.buttons()], labels)

    def test_a_slip_that_arrives_after_cancelling_says_nothing(self):
        self.to_invoices(("IV2",))
        self.tap(next(item["data"] for item in self.buttons() if "BB" in item["data"]))
        self.type("500")
        second = self._two_slips()
        SESSIONS.pop("U1")
        replies = len(LINE.replies)
        flow.store_voucher(**second)
        self.assertEqual(len(LINE.replies), replies)

    def test_a_deadlock_while_the_slip_goes_into_the_draft_is_retried_whole(self):
        # 11-28 并发窗口实测：别笔草稿正在改时放行，改草稿那路被回滚（1213）；LINE 补凭证同样整笔重来，凭证文件先提交
        frappe.session.user = "a@x"
        made = service.create_draft("CO-1", C1, [{"docnum": "IV2", "amount": "500"}], methods=[{"prefix": "BB", "amount": "500"}])
        frappe.session.user = "Guest"
        flow._show_card("U1", {}, made, "r-x")
        flow.receive_voucher("U1", "a@x", {"type": "image", "id": "M2"}, "r-img")
        _path, kwargs = self.enqueued[-1]
        real, left = T.service._own, [1]

        def own(name, for_update=False):
            if for_update and left[0]:
                left[0] -= 1
                raise frappe.QueryDeadlockError("1213 Deadlock found when trying to get lock")
            return real(name, for_update=for_update)
        replies = len(LINE.replies)
        with mock.patch.object(T.service, "_own", side_effect=own), mock.patch("pearnly_core.transaction.conflicts.time.sleep"):
            flow.store_voucher(**{key: value for key, value in kwargs.items() if key not in ("queue", "enqueue_after_commit")})
        self.assertEqual((left[0], self.step(), self.payload()["version"]), (0, "card", 2))
        self.assertIn("Save", [item["label"] for item in self.flex_buttons()])
        self.assertEqual(len(LINE.replies) - replies, 1)

class Wording(Base):
    def test_the_discount_prompt_and_the_next_button_read_naturally(self):
        # 11-12 三星实测：「输入折扣金额的金额」重复，「下一个」应为「下一步」
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV1")
        self.assertIn("Next step", [item["label"] for item in self.flex_buttons()])
        self.tap("a=col&s=invoices&v=done")
        self.pick("Cash")
        self.type("900")
        self.pick("Discount")
        self.assertIn("Enter the discount amount", self.last_text())
        self.assertNotIn("Enter the amount for", self.last_text())


def _deadlock_first(times=1):
    """放行第一把锁（本笔用到的快照行，`snapshot.lock`）先撞 ``times`` 次死锁（实验栈 1213），之后照常。"""
    left, real = [times], T.service.snapshot.lock

    def lock(book_key, docnums):
        if left[0]:
            left[0] -= 1
            raise frappe.QueryDeadlockError("1213 Deadlock found when trying to get lock")
        return real(book_key, docnums)
    return mock.patch.object(T.service.snapshot, "lock", side_effect=lock)


class Release(Base):
    def card(self):
        self.to_invoices(("IV1",))
        self.pick("Cash")
        self.type("1000")
        return self.payload()["name"]

    def test_an_invoice_another_collector_took_first_says_already_collected_once(self):
        # 11-12 三星实测：别的收款员先收了同一张，点【确认】回了两遍「超过未收金额，请重新输入」
        name = self.card()
        with mock.patch.object(T.service, "reserved", return_value={"IV1": T.Decimal("1000")}):
            self.tap(self.card_button("Save")["data"], event="evt-9")
        text = self.last_text()
        self.assertIn("Already collected. Current balance:", text)
        self.assertIn("IV1 0.00", text)
        self.assertNotIn("More than the amount due", text)
        self.assertEqual(text.count("Already collected"), 1)
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], "draft")

    def test_the_confirm_button_releases_the_shown_version_with_the_event_as_consent(self):
        name = self.card()
        self.tap(self.card_button("Save")["data"], event="evt-9")
        record = T.S.table("ERP Collection")[name]
        self.assertEqual((record["status"], record["consent_ref"]), (C.QUEUED, "line:evt-9"))
        self.assertIsNone(SESSIONS.get("U1"))
        # 放行后先三个点、记下在等这笔的结果（用这次的回复令牌）；不占后台进程睡等、不另回一句
        self.assertTrue(line_receipt.pending("erp:col:" + name))
        self.assertEqual(LINE.loading, ["U1"])
        self.assertEqual(LINE.replies[-1][0] != "r-evt-9", True)
        self.assertNotIn("pearnly_erp_portal.integrations.line_collection.await_result", [path for path, _kw in self.enqueued])

    def test_a_deadlock_on_release_is_retried_whole_one_job_one_reply(self):
        # 11-28 退货减项 × B ②：放行撞冲突整笔重来（`service.release_retried`），不另回一句、不多排写账件
        name = self.card()
        replies = len(LINE.replies)
        with _deadlock_first(), mock.patch("pearnly_core.transaction.conflicts.time.sleep"):
            self.tap(self.card_button("Save")["data"], event="evt-9")
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.QUEUED)
        self.assertEqual(len(self.jobs.rows), 1)
        self.assertEqual(LINE.loading, ["U1"])
        self.assertLessEqual(len(LINE.replies) - replies, 1)

    def test_conflicts_every_time_show_the_card_again_with_try_again_later(self):
        name = self.card()
        with _deadlock_first(10), mock.patch("pearnly_core.transaction.conflicts.time.sleep"):
            self.tap(self.card_button("Save")["data"], event="evt-9")
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.DRAFT)
        self.assertEqual(self.jobs.rows, {})
        self.assertIn("Please try again later", json.dumps(LINE.replies[-1], ensure_ascii=False))
        self.assertIn("Save", [item["label"] for item in self.flex_buttons()])  # 新确认号的卡，可以再点

    def test_typed_confirm_words_release_too(self):
        for word in (" OK ", "ยืนยัน", "确认", "確認", "o k"):
            with self.subTest(word=word):
                SESSIONS.clear()
                T.S.table("ERP Collection").clear()
                T.S.table("ERP Collection Invoice").clear()
                T.S.table("ERP Collection Payment").clear()
                name = self.card()
                self.type(word, event="evt-t")
                self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.QUEUED)
        self.assertFalse(flow.is_confirm("okay"))

    def test_other_text_on_the_card_shows_the_card_again(self):
        name = self.card()
        self.type("what")
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.DRAFT)
        self.assertIn("Save", [item["label"] for item in self.flex_buttons()])

    def test_a_card_changed_after_it_was_shown_is_shown_again_not_released(self):
        name = self.card()
        old = self.card_button("Save")["data"]
        frappe.session.user = "a@x"
        service.update_draft(name, 1, [{"docnum": "IV1", "amount": "900"}], cash="900")  # 网页弹窗里改过
        frappe.session.user = "Guest"
        self.tap(old)
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.DRAFT)
        self.assertIn("The collection changed. Check it again", self.last_text())
        self.assertEqual(parse_qs(self.card_button("Save")["data"])["ver"], ["2"])
        self.type("ok")  # 打字确认用会话里新卡的版本
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.QUEUED)

    def test_withdraw_before_it_is_written(self):
        name = self.card()
        save = self.card_button("Save")["data"]
        self.tap(self.card_button("Cancel")["data"])
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.WITHDRAWN)
        self.assertIn("Cancelled", self.last_text())  # 状态词「已取消」（用户 11-22）
        self.assertIsNone(SESSIONS.get("U1"))
        # 取消后再点同一张卡的【保存】：什么都不做，回「单号 · 已取消」（11-19 真机：原来不回话）
        replies = len(LINE.replies)
        self.tap(save, event="evt-7")
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.WITHDRAWN)
        self.assertEqual(len(LINE.replies), replies + 1)
        self.assertIn("Cancelled", self.last_text())

    def test_withdraw_after_release_from_the_pending_message(self):
        name = self.card()
        self.tap(self.card_button("Save")["data"])
        self.timeout()  # 等不到写入：用这次的回复令牌回「录入中」
        self.assertEqual(LINE.replies[-1][0], "r-evt-1")
        self.assertIn("Entering", self.last_text())
        self.assertEqual([item["label"] for item in self.buttons()], ["View result", "Withdraw"])
        withdraw = self.buttons()[1]["data"]
        self.tap(withdraw)
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.WITHDRAWN)
        before = len(LINE.replies)
        self.tap(withdraw)  # 同一个撤回号再点：不回话
        self.assertEqual(len(LINE.replies), before)

    def test_withdraw_while_it_is_being_written_says_withdrawing(self):
        # 12-03 NLT #8：写入中撤不了（退回排队 30 秒又被派出去）。现在点了记「撤回中」，这一轮没写进去就撤掉
        name = self.card()
        self.tap(self.card_button("Save")["data"])
        self.timeout()
        withdraw = self.buttons()[1]["data"]
        self.jobs.report("J-" + name, "leased")  # 电脑领走、正在写
        self.tap(withdraw, event="evt-w")
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.WRITING)
        # 12-04 真机：先三个点等这一轮的结论，等不到才回「撤回中」
        self.assertTrue(line_receipt.pending("erp:col:" + name))
        self.jobs.report("J-" + name, "cancelled", reason="collection.withdrawn")  # 这一轮没写进去：通道撤掉
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.WITHDRAWN)
        flow.notify(name)
        self.assertEqual(LINE.replies[-1][0], "r-evt-w")  # 用点撤回那次的令牌回结论
        self.assertIn(" · Cancelled", self.last_text())  # 已撤回的状态词（同网页「收款」页）
        self.assertEqual(LINE.pushes, [])

    def _withdrawing_past_the_wait(self):
        name = self.card()
        self.tap(self.card_button("Save")["data"])
        self.timeout()
        withdraw = self.buttons()[1]["data"]
        self.jobs.report("J-" + name, "leased")
        self.timers.made.clear()
        self.tap(withdraw, event="evt-w")
        self.timeout()  # 这一轮还没完：回「撤回中」
        self.assertEqual(LINE.replies[-1][0], "r-evt-w")
        self.assertIn("Withdrawing", self.last_text())
        return name

    def _withdrawn_told(self, report):
        """回过「撤回中」之后有了结论：失败才推送；已撤回 / 写成不推，进本人的待取箱（12-18 用户定）。回 (推送, 进箱)。"""
        from unittest import mock

        held = []
        name = self._withdrawing_past_the_wait()
        with mock.patch("pearnly_core.line_ui.outbox.hold", side_effect=lambda to, rows, lasting=True: held.append((to, rows)) or True):
            report(name)
            flow.notify(name)
            flow.notify(name)
        return name, held

    def test_withdrawn_after_the_withdrawing_reply_waits_for_the_next_action(self):
        name, held = self._withdrawn_told(lambda name: self.jobs.report("J-" + name, "cancelled", reason="collection.withdrawn"))
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.WITHDRAWN)
        self.assertEqual(LINE.pushes, [])
        self.assertEqual(len(held), 1)  # 只告诉一次
        self.assertIn(" · Cancelled", held[0][1][0]["text"])

    def test_written_after_the_withdrawing_reply_waits_for_the_next_action(self):
        # 撤不及、这一轮写成了：本人以为撤了——成功不推（12-18），下次在 LINE 里有动作时告诉「成功 · RE 号」
        _name, held = self._withdrawn_told(lambda name: self.jobs.report("J-" + name, "success", docnum="RE2403099"))
        self.assertEqual(LINE.pushes, [])
        self.assertEqual(len(held), 1)
        self.assertIn("Succeeded · RE2403099", held[0][1][0]["text"])


class Rights(Base):
    def test_no_collector_post_gets_no_steps(self):
        self.tap("a=col&s=start", uid="U9")
        self.assertEqual(self.last_text(), "This account cannot record collections")
        self.assertIsNone(SESSIONS.get("U9"))

    def test_a_forged_button_on_someone_else_s_collection_is_refused_by_the_server(self):
        name = Release.card(self)
        nonce = self.payload()["nonce"]
        for data in (f"a=col&s=ok&n={name}&ver=1", f"a=col&s=wd&n={name}", f"a=col&s=ok&n={name}&ver=1&k={nonce}",
                     f"a=col&s=wd&n={name}&k={nonce}", f"a=col&s=wd&n={name}&p=1&k={nonce}"):
            self.tap(data, uid="U2")  # 别人的会话里没有这张卡：不认；不是他录的，旧卡 / 伪造的点了也不作废它
            self.assertIn(self.last_text(), ("This item has expired. Please start again.",
                                             "This account cannot record collections"))
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.DRAFT)
        self.assertEqual(self.payload()["nonce"], nonce)

    def test_losing_the_post_mid_flow_stops_typed_answers(self):
        self.tap("a=col&s=start")
        T.ROLES["a@x"] = set()
        try:
            self.assertTrue(self.type(C1))
            self.assertEqual(self.last_text(), "This account cannot record collections")
        finally:
            T.ROLES["a@x"] = {"collection.write"}


class Results(Base):
    def released(self):
        name = Release.card(self)
        self.tap(self.card_button("Save")["data"])
        return name

    def test_written_within_the_wait_is_replied_with_the_receipt_number_and_not_pushed(self):
        name = self.released()
        self.jobs.report("J-" + name, "success", docnum="RE2403080",
                         meta={"invoices": [{"docnum": "IV1", "remaining_after": "0.00"}]})
        self.assertIn(("pearnly_erp_portal.integrations.line_collection.notify", name),
                      [(path, kw.get("name")) for path, kw in self.enqueued])
        flow.notify(name)  # 回执提交后的短任务：还在等，用放行那次的回复令牌回结果
        self.assertEqual(LINE.pushes, [])
        self.assertEqual(LINE.replies[-1][0], "r-evt-1")
        self.assertIn("Succeeded · RE2403080", self.last_text())
        replies = len(LINE.replies)
        self.timeout()  # 计时到点：结果已经回过，不再回「录入中」
        flow.notify(name)
        self.assertEqual((len(LINE.replies), LINE.pushes), (replies, []))  # 同一结果只说一次、令牌只用一次

    def test_written_after_the_wait_is_not_pushed_and_is_told_by_reply(self):
        # 11-13 用户定：写成不推送。「录入中」带【查看结果】；下次进「收款」先用回复列出上次之后写成 / 失败的
        name = self.released()
        self.timeout()
        self.assertEqual(LINE.replies[-1][0], "r-evt-1")
        self.assertIn("Entering", self.last_text())
        self.assertFalse(line_receipt.pending("erp:col:" + name))
        view_result = self.buttons()[0]
        self.assertEqual((view_result["label"], parse_qs(view_result["data"])["s"]), ("View result", ["res"]))
        self.tap(view_result["data"], event="evt-r1")  # 还没写成：照实再说一遍录入中
        self.assertIn("Entering", self.last_text())
        self.jobs.report("J-" + name, "success", docnum="RE2403081")
        replies = len(LINE.replies)
        flow.notify(name)
        self.assertEqual((LINE.pushes, len(LINE.replies)), ([], replies))  # 没人在等：成功路径 0 条推送、不回话
        self.tap(view_result["data"], event="evt-r2")
        self.assertEqual(LINE.replies[-1][0], "r-evt-r2")
        self.assertIn("Succeeded · RE2403081", self.last_text())
        self.tap("a=col&s=start", event="evt-m1")  # 看过了：进菜单不再列
        self.assertNotIn("RE2403081", self.last_text())
        self.assertEqual(LINE.pushes, [])

    def test_the_menu_lists_what_was_written_or_failed_since_last_time_once(self):
        name = self.released()
        self.timeout()
        self.jobs.report("J-" + name, "success", docnum="RE2403082")
        flow.notify(name)
        self.tap("a=col&s=start", event="evt-m1")
        self.assertEqual(LINE.replies[-1][0], "r-evt-m1")  # 用回复，不推送
        text = self.last_text()
        self.assertIn("Succeeded · RE2403082", text)
        self.assertIn("Choose the customer", text)  # 接着照常问客户
        self.tap("a=col&s=start", event="evt-m2")
        self.assertNotIn("RE2403082", self.last_text())
        self.assertEqual(LINE.pushes, [])

    def test_a_failure_after_the_fallback_is_pushed_once_and_not_told_again(self):
        # 12-03 NLT #6：回了兜底「录入中」之后失败了，收款员以为已入账——推送一次（只推失败 / 结果不明 / 退回，成功不推）；
        # 推过的进「收款」不再列。原因按码给文案，不露 CC 的原文（#7）
        name = self.released()
        self.timeout()
        self.jobs.report("J-" + name, "manual", reason="[WRITE_FAILED] BB has no account")
        flow.notify(name)
        flow.notify(name)
        self.assertEqual(len(LINE.pushes), 1)
        self.assertEqual(LINE.pushes[0][0], "U1")
        self.assertIn("Failed · Could not record this collection", LINE.pushes[0][1][0]["text"])
        self.assertNotIn("BB has no account", LINE.pushes[0][1][0]["text"])
        self.tap("a=col&s=start", event="evt-m1")
        self.assertNotIn("Failed · Could not record this collection", self.last_text())  # 推过了：菜单不再列
        other = Release.card(self)
        self.tap(self.card_button("Save")["data"], event="evt-c2")
        self.jobs.report("J-" + other, "manual", reason="[WRITE_FAILED] while waiting")
        flow.notify(other)  # 还在等：用放行那次的令牌回失败
        self.assertEqual(LINE.replies[-1][0], "r-evt-c2")
        self.assertIn("Failed · Could not record this collection", self.last_text())
        self.assertEqual(len(LINE.pushes), 1)  # 还在等的那笔用回复，不另推送

    def test_waiting_for_express_is_said_in_the_pending_reply_only(self):
        # 等 Express 关闭（约定：`cc_desktop.jobs.book_express_wait`，express-wait-display 11-12）：当场的回复（免费）带现成那句，
        # 不另推送说原因；排队里的原因码不抄到收款记录上
        for index, waiting in enumerate((True, False)):
            if index:
                self.tap(self.buttons()[1]["data"], event="evt-wd")  # 撤回上一笔，发票余额放回来
            name = Release.card(self)
            book = T.S.table("ERP Collection")[name]["book_key"]
            with mock.patch("pearnly_core.cc_desktop.jobs.book_express_wait", create=True,
                            side_effect=lambda key, moment=None: {"waiting": waiting and key == book, "since": None}):
                self.tap(self.card_button("Save")["data"], event=f"evt-w{index}")
            self.jobs.report("J-" + name, "queued", reason="ACCOUNT_BUSY_LOCKED")
            self.assertEqual((T.S.table("ERP Collection")[name]["status"], T.S.table("ERP Collection")[name]["reason"]),
                             (C.QUEUED, ""))
            self.timeout()
            self.assertEqual(LINE.replies[-1][0], f"r-evt-w{index}")
            self.assertIn("Entering", self.last_text())
            self.assertEqual("express.error.ACCOUNT_BUSY_LOCKED" in self.last_text(), waiting)
        self.assertEqual(LINE.pushes, [])


class Returned(Base):
    """写前被电脑拒（一行没写，主会话 11-14 审定 7 个码）：原卡带原因还回、换新确认号（卡片有效期规则 A9）。"""

    def released(self):
        name = Release.card(self)
        self.old = self.card_button("Save")["data"]
        self.tap(self.old)
        return name

    def refuse(self, name, reason="[already_collected] invoice paid", job=None):
        self.jobs.report(job or "J-" + name, "manual", reason=reason,
                         meta={"invoices": [{"docnum": "IV1", "remaining": "200.00"}]})
        flow.notify(name)

    def test_the_card_comes_back_with_each_current_balance_and_a_new_confirm(self):
        name = self.released()
        self.refuse(name)
        self.assertEqual(LINE.replies[-1][0], "r-evt-1")  # 还在等：用放行那次的回复令牌还回原卡（不推送）
        self.assertIn("Already collected. Current balance:", self.last_text())  # CC 的小写码对上了（11-14 前对不上）
        self.assertIn("IV1 200.00", self.last_text())
        self.assertEqual((self.step(), self.payload()["name"], self.payload()["version"]), ("card", name, 2))
        # 余额不够这次收：卡上照规则不出【确认】，改了（卡片【编辑】/ 网页 / CC）再确认；确认号已换新
        self.assertEqual([item for item in self.flex_buttons() if item["label"] == "Save"], [])
        self.assertNotIn(self.payload()["nonce"], self.old)
        replies = len(LINE.replies)
        self.tap(self.old, event="evt-old")  # 用过的旧卡：不回话、不放行
        self.assertEqual((len(LINE.replies), T.S.table("ERP Collection")[name]["status"]), (replies, C.DRAFT))
        flow.notify(name)
        self.assertEqual(len(LINE.replies), replies)  # 同一次退回只还一次

    def test_a_returned_card_can_be_released_again_as_a_new_write(self):
        name = self.released()
        self.refuse(name, "[receipt_type_invalid] TR has no account")  # Express 里把方式设好了：原样再确认
        self.assertIn("Failed · Could not record this collection", self.last_text())  # 原因按码给文案（替身没有译文：说通用那句），不露原文
        self.tap(self.card_button("Save")["data"], event="evt-new")
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.QUEUED)
        self.assertEqual(self.jobs.rows["J-" + name + "-1"]["request_key"], "erp:receipt:" + name + ":1")
        self.refuse(name, job="J-" + name)  # 上一件迟到的回执：不改、不还回
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.QUEUED)
        self.refuse(name, job="J-" + name + "-1")  # 第二次被拒（这一件）：照样还回
        self.assertEqual((self.step(), self.payload()["version"]), ("card", 3))
        self.assertEqual(LINE.replies[-1][0], "r-evt-new")

    def test_returned_after_the_wait_comes_back_on_view_result(self):
        name = self.released()
        self.timeout()  # 等不到：回「录入中」+【查看结果】【撤回】
        view_result = self.buttons()[0]["data"]
        replies = len(LINE.replies)
        self.refuse(name)
        # 没人在等、回过兜底：退回的卡推送一次（12-03 NLT #6），不回话
        self.assertEqual((len(LINE.replies), len(LINE.pushes)), (replies, 1))
        self.assertIn("Already collected. Current balance:", LINE.pushes[0][1][0]["text"])
        flow.notify(name)
        self.assertEqual(len(LINE.pushes), 1)  # 同一次退回只推一次
        self.tap(view_result, event="evt-r")
        self.assertEqual(LINE.replies[-1][0], "r-evt-r")
        self.assertIn("Already collected. Current balance:", self.last_text())
        self.assertEqual((self.step(), self.payload()["name"], self.payload()["version"]), ("card", name, 2))

    def test_a_collector_busy_with_another_collection_only_hears_the_reason(self):
        name = self.released()
        self.tap("a=col&s=start", event="evt-m")  # 已经在录下一笔
        self.type(C1, event="evt-c")
        before = (self.step(), self.payload().get("name"))
        self.refuse(name)
        self.assertIn("Already collected. Current balance:", self.last_text())
        self.assertEqual((self.step(), self.payload().get("name")), before)  # 正在录的那笔不动
        self.assertEqual(self.flex_buttons(), [])
        self.assertEqual(T.S.table("ERP Collection")[name]["status"], C.DRAFT)  # 草稿留着：网页、CC 照样能放

    def test_while_waiting_the_returned_card_is_the_reply(self):
        name = Release.card(self)
        self.tap(self.card_button("Save")["data"])
        self.jobs.report("J-" + name, "manual", reason="[cash_account_missing] no cash account")
        flow.notify(name)
        self.assertEqual(LINE.pushes, [])
        self.assertEqual(LINE.replies[-1][0], "r-evt-1")
        self.assertIn("Failed · Could not record this collection", self.last_text())
        self.assertEqual(self.step(), "card")

    def test_the_same_draft_is_seen_alike_in_line_the_web_list_and_cc(self):
        """网页「收款」页、CC 对话、LINE 三处看到的是同一条草稿、同一个状态与版本（主会话 11-14）。"""
        from pearnly_erp_portal.collection import api, cc_tools

        name = self.released()
        self.refuse(name)
        frappe.session.user = "a@x"
        web = api.api_collection(name)  # 「收款」页点开那一笔
        opened = api.api_collection_card(name)["card"]
        chat = json.loads(cc_tools.status({"collection": name}))
        seen = {(row["status"], row["version"], row["returned"], row["reason"]) for row in (web, opened, chat)}
        self.assertEqual(seen, {(C.DRAFT, 2, True, "[already_collected] invoice paid")})
        self.assertEqual(self.payload()["version"], 2)  # LINE 新卡上的也是这个版本

    def test_a_plain_failure_says_the_reason(self):
        name = self.released()
        self.jobs.report("J-" + name, "manual", reason="[WRITE_FAILED] BB has no account")
        flow.notify(name)
        self.assertEqual(LINE.pushes, [])
        self.assertIn("Failed · Could not record this collection", self.last_text())  # 认不出的码不露原文（12-03 NLT #7）

    def test_a_failure_offers_retry_and_a_second_failure_is_told_again(self):
        """12-26：失败那条带【重试】：原来那一笔再写一次，等结果同放行（三个点、用这次的令牌回）；再失败照样告诉；已经在排的再点只回状态。"""
        name = self.released()
        self.jobs.report("J-" + name, "manual", reason="[WRITE_FAILED] disk")
        flow.notify(name)
        button = LINE.replies[-1][1][-1]["quickReply"]["items"][0]["action"]
        self.assertEqual((button["label"], button["data"]), ("Retry", f"a=col&s=rt&n={name}"))
        replies = len(LINE.replies)
        self.tap(button["data"], event="evt-r1")
        self.assertEqual((self.jobs.rows["J-" + name]["status"], len(LINE.replies)), ("queued", replies))  # 等着，先不回
        self.jobs.report("J-" + name, "manual", reason="[WRITE_FAILED] disk")
        flow.notify(name)
        self.assertEqual(LINE.replies[-1][0], "r-evt-r1")
        self.assertIn("Failed · ", self.last_text())
        self.tap(button["data"], event="evt-r2")
        self.tap(button["data"], event="evt-r3")  # 点两下：不另交，回此刻的状态
        self.assertEqual(len(self.jobs.rows), 1)
        self.assertIn("Entering", self.last_text())
        self.jobs.report("J-" + name, "success", docnum="RE7")
        flow.notify(name)
        self.assertIn("Succeeded · RE7", self.last_text())
        self.assertNotIn("quickReply", LINE.replies[-1][1][-1])

    def test_cc_records_are_not_pushed_to_line(self):
        frappe.session.user = "a@x"
        made = service.create_draft("CO-1", C1, [{"docnum": "IV2", "amount": "500"}], cash="500", source="cc")
        service.release(made["name"], made["version"], "cc:7")
        self.jobs.report("J-" + made["name"], "success", docnum="RE1")
        self.assertNotIn("pearnly_erp_portal.integrations.line_collection.notify", [path for path, _kw in self.enqueued])
        flow.notify(made["name"])
        self.assertEqual(LINE.pushes, [])


class Cards(Base):
    def test_the_confirm_card_repeats_company_book_customer_each_invoice_methods_and_total(self):
        frappe.session.user = "a@x"
        made = service.create_draft("CO-1", C1, [{"docnum": "IV1", "amount": "1000"}, {"docnum": "IV2", "amount": "300"}],
                                    cash="1000", methods=[{"prefix": "DC", "amount": "300"}])
        text = json.dumps(cards.confirm(made, edit_url="https://x"), ensure_ascii=False)
        for part in ("นิภา", "NLTTEST", "2100883 ร้านป้าแดง", "IV1", "1,000.00", "IV2", "300.00", "ส่วนลดเงินสด",
                     "1,300.00"):
            self.assertIn(part, text)
        self.assertLess(len(json.dumps(cards.invoices({"order": [f"IV{i}" for i in range(50)], "picked": [],
                                                        "due": {f"IV{i}": "1000.00" for i in range(50)},
                                                        "dates": {}, "customer": C1}))), 50 * 1024)


EXPIRED = "This item has expired. Please start again."


class AccountLabels(Base):
    """收款方式按钮换成「银行简称 + 账号末 4 位」（CC 桌面版上报 receipt_types[].bank_account / uses，契约
    `tests/test_companion_contract.py::ReceiptContract::test_receipt_types_carry_their_bank_account_and_uses`，11-13）。"""

    ACCOUNTS = {"TR": ({"code": "S1", "bank": "ธนาคารไทยพาณิชย์", "short": "SCB/SA", "number": "123-4-56789", "via": "shortnam"}, 40),
                "SC": ({"code": "S1", "bank": "ธนาคารไทยพาณิชย์", "short": "SCB/SA", "number": "123-4-56789", "via": "account"}, 900),
                "BB": ({"code": "B1", "bank": "กรุงเทพ", "short": "", "number": "", "via": "shortnam"}, 0),
                "TB": ({"code": "B2", "bank": "", "short": "", "number": "777-0-01234", "via": "shortnam"}, 0)}

    def setUp(self):
        super().setUp()
        rows = []
        for row in T.TYPES:
            found = self.ACCOUNTS.get(row["prefix"])
            rows.append(dict(row, bank_account=found[0], uses=found[1]) if found else dict(row, uses=0))
        patcher = mock.patch.dict(T.FACTS, {"receipt_types": rows})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_method_buttons_show_the_bank_and_the_last_four_digits(self):
        self.to_invoices(("IV1",))
        labels = [item["label"] for item in self.buttons()]
        # TR、SC 进同一户头 S1：只列原生用得多的 SC；BB 没账号：只写银行名；TB 户头没名字：照旧方式名；KB 没报户头：方式名
        self.assertEqual(labels, ["1. Cash", "2. กรุงเทพ", "3. …BBL/กระแส", "4. SCB/SA ·6789", "5. …KB/CA", "Change customer", "Cancel"])
        self.assertIn("4. SCB/SA ·6789", self.last_text())
        self.assertNotIn("TR", [parse_qs(item["data"]).get("v", [""])[0] for item in self.buttons()])
        self.pick("SCB/SA ·6789")
        self.assertIn("Enter the amount for SCB/SA ·6789", self.last_text())
        self.type("1000")
        flow.receive_voucher("U1", "a@x", {"type": "image", "id": "M1"}, "r-img")
        _path, kwargs = self.enqueued[-1]
        flow.store_voucher(**{key: value for key, value in kwargs.items() if key not in ("queue", "enqueue_after_commit")})
        self.assertEqual(self.step(), "pick")  # 凭证之后先问收款日期，再出卡
        self._auto_pick("U1", "evt-img")
        card = json.dumps(self.last(), ensure_ascii=False)
        self.assertIn("SCB/SA ·6789", card)  # 确认卡上的方式行同一个名字（11-13 真机：卡上仍是方式名）
        self.assertNotIn("เงินโอนเข้าบัญชี SCB/กระแส", card)

    def test_the_edit_dialog_still_lists_every_method(self):
        frappe.session.user = "a@x"
        made = service.create_draft("CO-1", C1, [{"docnum": "IV2", "amount": "500"}], methods=[{"prefix": "TR", "amount": "500"}])
        prefixes = [row["prefix"] for row in service.edit_choices(made["name"])["methods"]["transfers"]]
        frappe.session.user = "Guest"
        self.assertIn("TR", prefixes)  # 草稿里用了被收起的那种：改草稿的弹窗照样有它
        self.assertIn("SC", prefixes)

    def test_label_rules(self):
        label = C.account_label
        self.assertEqual(label({"name": "x", "bank_account": {"short": " กรุงศรี ", "bank": "กรุงศรีอยุธยา", "number": "151-1-43016"}}),
                         "กรุงศรี ·3016")
        self.assertEqual(label({"name": "x", "bank_account": {"short": "", "bank": "K Bank", "number": "12"}}), "K Bank ·12")
        self.assertEqual(label({"name": "เงินโอน", "bank_account": None}), "เงินโอน")
        tie = C.listed([{"code": "12", "prefix": "B", "name": "b", "uses": 3, "bank_account": {"code": "A", "short": "X"}},
                        {"code": "05", "prefix": "A", "name": "a", "uses": 3, "bank_account": {"code": "A", "short": "X"}}])
        self.assertEqual([row["prefix"] for row in tie], ["A"])  # 次数平了取编号小的



class CardLife(Base):
    """确认卡的有效期（共享笔记「卡片有效期规则-对照与整改-11-13」B 节，照 DMS：一卡一个一次性确认号、出新卡旧卡作废、120 分钟）。"""

    def card(self, docnum="IV1", amount="1000"):
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap(f"a=col&s=inv&v={docnum}")
        self.tap("a=col&s=invoices&v=done")
        self.pick("Cash")
        self.type(amount)
        self.assertEqual(self.step(), "card")
        return self.payload()["name"], self.card_button("Save")["data"], self.card_button("Cancel")["data"]

    def status(self, name):
        return T.S.table("ERP Collection")[name]["status"]

    def test_an_old_card_cannot_write_again_after_a_new_collection_was_started(self):
        # B1：重开一笔后点旧卡【确认】——版本对得上、余额够，原来会再写一张
        old, old_ok, old_wd = self.card()
        new, _ok, _wd = self.card(docnum="IV2", amount="500")
        self.assertEqual(self.status(old), C.WITHDRAWN)  # 旧草稿作废
        before = dict(SESSIONS["U1"]["payload"])
        self.tap(old_ok, event="evt-old")
        self.assertEqual(self.last_text(), EXPIRED)
        self.assertEqual((self.status(old), self.status(new)), (C.WITHDRAWN, C.DRAFT))
        self.assertEqual(SESSIONS["U1"]["payload"], before)  # 会话不被改回旧草稿
        self.tap(old_wd, event="evt-old-wd")
        self.assertEqual((self.last_text(), self.status(new)), (EXPIRED, C.DRAFT))  # B3：旧卡撤不掉新的
        self.assertFalse(line_receipt.pending("erp:col:" + old))

    def test_an_old_card_does_not_erase_a_collection_being_entered(self):
        # B5：新收款录到一半点旧卡，进度不丢
        old, old_ok, _wd = self.card()
        self.tap("a=col&s=start")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV2")
        self.assertEqual(self.status(old), C.WITHDRAWN)
        before = json.loads(json.dumps(SESSIONS["U1"]))
        self.tap(old_ok, event="evt-old")
        self.assertEqual(self.last_text(), EXPIRED)
        self.assertEqual(SESSIONS["U1"], before)

    def test_tapping_confirm_twice_writes_once_and_the_second_tap_gets_no_reply(self):
        # B7：连点【确认】
        name, ok, wd = self.card()
        self.tap(ok, event="evt-a")
        self.assertEqual(self.status(name), C.QUEUED)
        replies = len(LINE.replies)
        self.tap(ok, event="evt-b")
        self.tap(wd, event="evt-c")
        self.assertEqual(len(LINE.replies), replies)
        self.assertEqual(self.status(name), C.QUEUED)
        self.assertEqual(len(self.timers.made), 1)  # 只等一轮

    def test_a_card_shown_again_retires_the_earlier_card_of_the_same_draft(self):
        name, old_ok, old_wd = self.card()
        self.type("what")  # 卡片那一步打了别的字：重出卡，换新号
        new_ok = self.card_button("Save")["data"]
        self.assertNotEqual(new_ok, old_ok)
        self.tap(old_ok, event="evt-old")
        self.assertEqual((self.last_text(), self.status(name)), (EXPIRED, C.DRAFT))  # 同一笔的新卡还在：草稿不作废
        self.tap(old_wd, event="evt-old-wd")
        self.assertEqual(self.status(name), C.DRAFT)
        self.tap(new_ok, event="evt-new")
        self.assertEqual(self.status(name), C.QUEUED)

    def test_the_withdraw_on_the_current_card_works(self):
        name, _ok, wd = self.card()
        self.tap(wd)
        self.assertEqual(self.status(name), C.WITHDRAWN)
        self.assertIsNone(SESSIONS.get("U1"))

    def test_a_card_is_valid_for_120_minutes_and_then_its_draft_is_discarded(self):
        name, ok, _wd = self.card()
        self.assertEqual(TTLS[-1], 120)  # 卡片那一步的会话活 120 分钟（其余步 30 分钟续期照旧）
        issued = T.datetime.fromisoformat(self.payload()["issued"])
        with mock.patch.object(frappe.utils, "now_datetime", return_value=issued + T.timedelta(minutes=121)):
            self.tap(ok, event="evt-late")
        self.assertEqual((self.last_text(), self.status(name)), (EXPIRED, C.WITHDRAWN))
        self.assertIsNone(SESSIONS.get("U1"))
        self.type("ok")  # 打字确认也不行
        self.assertEqual(self.status(name), C.WITHDRAWN)

    def test_an_expired_session_retires_the_card_and_its_draft(self):
        name, ok, _wd = self.card()
        SESSIONS.clear()  # 会话过期
        self.tap(ok, event="evt-late")
        self.assertEqual((self.last_text(), self.status(name)), (EXPIRED, C.WITHDRAWN))

    def test_the_picked_date_stays_when_it_is_released_the_next_day(self):
        # B2（11-13）原来是「隔天确认记确认那天」；12-16 起出卡前每笔都选收款日期，选了今天也算选定：隔天确认照选的写
        name, ok, _wd = self.card()
        record = T.S.table("ERP Collection")[name]
        self.assertEqual((str(record["doc_date"]), record["date_chosen"]), ("2026-11-11", 1))
        with mock.patch.object(service, "nowdate", return_value="2026-11-12"):
            self.tap(ok, event="evt-next-day")
        record = T.S.table("ERP Collection")[name]
        self.assertEqual((record["status"], str(record["doc_date"])), (C.QUEUED, "2026-11-11"))

    def test_cancel_only_from_the_current_step_and_it_discards_the_draft(self):
        # B6：【取消】原来清整个会话、不撤草稿；旧消息上的【取消】也会抹掉正在录的
        self.tap("a=col&s=start")
        old_cancel = next(item["data"] for item in self.buttons() if item["label"] == "Cancel")
        self.type(C1)
        self.tap("a=col&s=inv&v=IV1")
        self.tap("a=col&s=invoices&v=done")
        self.tap(old_cancel)
        self.assertEqual(self.step(), "method")  # 旧的【取消】不动当前这一步，照它再问
        self.assertIn("Choose the collection method", self.last_text())
        frappe.session.user = "a@x"
        made = service.create_draft("CO-1", C1, [{"docnum": "IV2", "amount": "500"}],
                                    methods=[{"prefix": "BB", "amount": "500"}])
        frappe.session.user = "Guest"
        flow._show_card("U1", {}, made, "r-x")  # 缺凭证：卡上等照片
        self.assertEqual(self.step(), "voucher")
        self.pick("Cancel")
        self.assertEqual(self.last_text(), "Cancelled")
        self.assertIsNone(SESSIONS.get("U1"))
        self.assertEqual(self.status(made["name"]), C.WITHDRAWN)  # 没放行的草稿一并作废

    def test_the_card_color_is_its_own(self):
        from pearnly_erp_portal.integrations import line_cards

        self.card()
        header = next(m for m in self.last() if m.get("type") == "flex")["contents"]["header"]
        colors = line_cards.COLORS
        self.assertEqual(header["backgroundColor"], colors["collection"])
        self.assertEqual(len({colors["purchase"], colors["sales"], colors["collection"]}), 3)


class VoucherAfterCancel(Base):
    """④ 第二期 L8：后台取图、存凭证期间本人点了取消 / 换了一笔——不按取图前读到的会话把流程写活，刚存的凭证删掉，不回话。"""

    def test_a_voucher_that_arrives_after_the_step_moved_on_is_removed_and_not_attached(self):
        self.to_invoices(("IV2",))
        self.tap(next(item["data"] for item in self.buttons() if "BB" in item["data"]))
        self.type("500")
        self.assertEqual(self.step(), "voucher")
        flow.receive_voucher("U1", "a@x", {"type": "image", "id": "M1"}, "r-img")
        _path, kwargs = self.enqueued[-1]
        kwargs = {key: value for key, value in kwargs.items() if key not in ("queue", "enqueue_after_commit")}
        files_before = set(T.S.table("File"))
        moved = {**SESSIONS["U1"], "payload": {**SESSIONS["U1"]["payload"], "step": "more"}}
        moved["payload"].pop("voucher_for", None)

        def download(message_id, **kw):
            SESSIONS["U1"] = json.loads(json.dumps(moved))  # 下载这几秒里本人在 LINE 上点了别的
            return LINE.content

        deleted, replies = [], len(LINE.replies)
        with mock.patch.object(LINE, "download_message_content", side_effect=download), \
                mock.patch.object(frappe, "delete_doc", side_effect=lambda doctype, name, **kw: (
                    deleted.append(name), T.S.table(doctype).pop(name, None)), create=True):
            flow.store_voucher(**kwargs)
        self.assertEqual(self.step(), "more")
        self.assertFalse(any(row.get("voucher") for row in self.payload()["methods"]))
        self.assertEqual(len(deleted), 1)
        self.assertEqual(set(T.S.table("File")), files_before)
        self.assertEqual(len(LINE.replies), replies)


class VoucherLanguage(Base):
    """11-13 真机：发凭证图后的那条回复变泰文。后台任务的默认语言是站点语言（泰文）：语言要在换身份之后设，没带就按 LINE 现取。"""

    def setUp(self):
        super().setUp()
        tagged = lambda text, *a, **k: f"[{frappe.local.lang}]{text}"  # noqa: E731
        for module in (flow, cards):
            patcher = mock.patch.object(module, "_", tagged)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_voucher(self, language):
        self.to_invoices(("IV2",))
        self.tap(next(item["data"] for item in self.buttons() if "BB" in item["data"]))
        self.type("500")
        self.assertEqual(self.step(), "voucher")
        flow.receive_voucher("U1", "a@x", {"type": "image", "id": "M1"}, "r-img")
        _path, kwargs = self.enqueued[-1]
        kwargs = {key: value for key, value in kwargs.items() if key not in ("queue", "enqueue_after_commit")}
        kwargs["language"] = language
        worker = mock.patch.object(frappe, "set_user", side_effect=lambda user: (
            setattr(frappe.session, "user", user), setattr(frappe.local, "lang", "th")))
        with worker:  # 后台任务：换身份时语言回到站点语言
            frappe.local.lang = "th"
            if getattr(self, "job_user", None):  # 后台任务的 job（排任务时的会话用户，这一任务里还没定过语言）
                frappe.local.job = types.SimpleNamespace(user=self.job_user, lang_resolved=False)
            try:
                flow.store_voucher(**kwargs)
            finally:
                frappe.local.__dict__.pop("job", None)
        texts = json.dumps(self.last(), ensure_ascii=False)
        self.assertIn("[zh]", texts)
        self.assertNotIn("[th]", texts)

    def test_the_reply_after_the_voucher_keeps_the_user_language(self):
        self.run_voucher("zh")

    def test_without_a_language_it_asks_line_not_the_site_default(self):
        self.run_voucher("")

    def test_the_first_translation_in_a_job_does_not_reset_the_language(self):
        # 11-13 真机取证（共享笔记「收款-凭证后语言-取证-11-13」）：锁定版 Frappe 的 `_()` 在后台任务里第一次调用时按排任务的会话用户
        # （webhook 是 Guest → 站点语言泰文）重设 local.lang，盖掉我们设的语言。这里照它的行为模拟
        def frappe_like(text, *a, **k):
            job = getattr(frappe.local, "job", None)
            if job is not None and not job.lang_resolved:
                frappe.local.lang = "th"
                job.lang_resolved = True
            return f"[{frappe.local.lang}]{text}"

        for module in (flow, cards):
            patcher = mock.patch.object(module, "_", frappe_like)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.job_user = "Guest"
        self.run_voucher("zh")


class RichMenu(unittest.TestCase):
    def test_the_fourth_tile_is_collections_for_collectors(self):
        from pearnly_erp_portal.integrations import line_menu

        self.assertEqual(line_menu.FUNCTIONS[3], "collection")
        self.assertEqual(len(line_menu.VARIANTS), 15)
        with mock.patch("frappe.utils.get_url", create=True, return_value="https://x"), \
                mock.patch.object(line_menu, "_", lambda text, lang=None: text):
            areas = line_menu.payload("collection", "th")["areas"]
        self.assertEqual(len(areas), 2)                    # 收款 + 右下第 6 格「使用手册」（人人都有，12-01）
        self.assertEqual((areas[0]["bounds"]["x"], areas[0]["bounds"]["y"]), (0, 843))
        self.assertEqual(areas[0]["action"]["data"], "a=col&s=start")
        self.assertEqual(((areas[1]["bounds"]["x"], areas[1]["bounds"]["y"]), areas[1]["action"]["data"]), ((1666, 843), "a=tut"))
        roles = {"integration.read", "collection.write"}
        with mock.patch("pearnly_erp_portal.access.guard.has", side_effect=lambda capability, user=None: capability in roles):
            self.assertEqual(line_menu.wanted_variant("a@x"), "collection")
            roles.discard("collection.write")
            self.assertEqual(line_menu.wanted_variant("a@x"), "")
        tiles = pathlib.Path(line_menu.__file__).resolve().parents[1] / "public/images/line-menu/tiles"
        for language in line_menu.LANGUAGES:
            self.assertTrue((tiles / f"collection-{language}.png").is_file())


class BookStep(Base, T.TwoBooks):
    """同期两本账套（A10，11-12）：LINE 没有对话，选完公司问一次用哪本，按公司 × 会计年度记住（与 ERP 单据同一份记忆）。"""

    def test_two_books_are_asked_once_after_the_company_and_the_answer_is_remembered(self):
        self.tap("a=col&s=start")
        self.assertEqual(self.step(), "book")
        self.assertIn("Choose the account set", self.last_text())
        self.assertIn("1. TEST · " + T.TEST26["path"], self.last_text())  # 同名两本：名称 + 位置
        # 按钮只放序号，同名的副本与真账靠问句里的编号全名区分（真机 12-18：位置截到 20 字后分不清；同 Cowork 账套步）
        self.assertEqual([item["label"] for item in self.buttons()], ["1", "2", "Cancel"])
        self.assertIn("2. TEST · ", self.last_text())
        self.tap(self.buttons()[1]["data"])
        self.assertEqual(self.step(), "customer")
        self.type(C1)
        self.assertEqual(self.step(), "method")  # 这本里只有一张未收：编号打全直接问方式（12-18）
        self.assertIn(T.snapshot.request_key(T.TEST26_COPY["key"], C1), self.requests.made)
        SESSIONS.clear()
        self.tap("a=col&s=start")
        self.assertEqual(self.step(), "customer")  # 记住了：不再问

    def test_a_book_that_is_not_offered_is_refused(self):
        self.tap("a=col&s=start")
        self.tap("a=col&s=book&v=" + T.TEST25["key"])
        self.assertEqual(self.step(), "book")
        self.assertIn("This option is no longer current", self.last_text())
        self.type("TEST")
        self.assertEqual(self.step(), "book")  # 打字不算选


class DayStep(Base, T.TwoBooks):
    """今天不在这家任何一本账套的期间里（11-15 线上 นิว ลิงค์）：选公司后问收款日期（佛历，同卡片），快捷回复是各本期间的最后一天，
    也可以打日期；账套跟着日期走，确认卡写出收款日期，写入用这个日期。"""

    def setUp(self):
        super().setUp()
        self.books = [T.OLD]
        T.snapshot.replace("CO-1", T.OLD["key"], T.OPEN, "2026-11-11T03:00:00+00:00")

    def test_the_date_is_asked_and_carried_to_the_card(self):
        self.tap("a=col&s=start")
        self.assertEqual(self.step(), "day")
        self.assertIn("Choose the collection date", self.last_text())
        self.assertIn("Accounting period: 01/01/2567–31/12/2568 OLD", self.last_text())
        self.assertEqual([item["label"] for item in self.buttons()], ["31/12/2567 OLD", "Cancel"])
        self.tap(self.buttons()[0]["data"])
        self.assertEqual((self.step(), self.payload()["day"]), ("customer", "2024-12-31"))
        self.type(C1)
        self.assertEqual((self.step(), self.payload()["picked"]), ("method", ["IV1"]))  # 只有一张：不出选发票卡（12-18）
        self.assertIn(T.snapshot.request_key(T.OLD["key"], C1), self.requests.made)
        self.tap("a=col&s=method&v=@cash")
        self.type("1000")
        self.assertEqual(self.step(), "card")
        row = T.S.table("ERP Collection")[self.payload()["name"]]
        self.assertEqual((str(row["doc_date"]), row["book_key"]), ("2024-12-31", T.OLD["key"]))
        self.assertIn("31/12/2567", str(self.last()))

    def test_more_than_twelve_periods_are_all_listed_and_any_date_can_be_typed(self):
        """期间多于 12 段（主会话 12-18）：问句里列全部、按钮给最近 12 段、明说可以打日期；不在按钮里的日期打字照样认。"""
        periods = [{"key": f"P{index:02d}", "label": f"Y{index:02d}", "short": f"Y{index:02d}", "start": f"20{index:02d}-01-01",
                    "end": f"20{index:02d}-12-31", "last": f"20{index:02d}-12-31"} for index in range(1, 15)]
        asked = {"day": "2026-12-18", "periods": periods}
        with mock.patch.object(service, "day_options", side_effect=lambda c, d=None: None if d == "2024-06-15" else asked):
            self.tap("a=col&s=start")
            self.assertEqual((self.step(), len(self.payload()["periods"])), ("day", 14))   # 不截断
            self.assertIn("Y01", self.last_text())
            self.assertIn("Type the date, e.g. 31/12/2569", self.last_text())
            labels = [item["label"] for item in self.buttons()]
            self.assertEqual((len(labels), labels[0].endswith("Y03"), labels[-1]), (13, True, "Cancel"))  # 最近 12 段
            self.type("2024-06-15")                                          # 不在按钮里的日期：打字照样认（这家真账套 OLD 的期间里）
        self.assertEqual((self.step(), self.payload()["day"]), ("customer", "2024-06-15"))

    def test_a_typed_date_is_read_and_a_wrong_one_is_asked_again(self):
        self.tap("a=col&s=start")
        self.type("abc")
        self.assertEqual(self.step(), "day")
        self.assertIn("No match for “abc”", self.last_text())
        self.type("2026-01-05")  # 期间外
        self.assertEqual(self.step(), "day")
        self.type("15/06/2567")
        self.assertEqual((self.step(), self.payload()["day"]), ("customer", "2024-06-15"))
        self.assertNotIn("No match", self.last_text())  # 认对了的日期：问客户那一步不带「没找到」


class BookSearch(Base, T.TwoBooks):
    """同期超过 12 本（主会话 12-18）：不再悄悄只列前 12 本，改请打名称找（同选公司、LINE 采购 / 销售选账套）。"""

    def setUp(self):
        super().setUp()
        self.books = [dict(T.TEST26, key=f"{index:02d}" * 20, label=f"BK{index:02d}",
                           path=rf"S:\2569\EXP69\BK{index:02d}") for index in range(1, 15)]

    def test_more_than_twelve_books_are_found_by_typing(self):
        self.tap("a=col&s=start")
        self.assertEqual(self.step(), "book")
        self.assertEqual(len(self.payload()["books"]), 14)                 # 不截断
        self.assertIn("Type the account set name or folder name to find it", self.last_text())
        self.assertEqual([item["label"] for item in self.buttons()], ["Cancel"])
        self.type("1")                                                       # 没列序号：不当第几本
        self.assertEqual(self.step(), "book")
        self.type("BK1")                                                     # BK10–BK14 都含：列出来按序号点
        self.assertIn("Found 5. Tap the number to choose:", self.last_text())
        self.type("5")
        self.assertEqual(self.step(), "customer")
        SESSIONS.clear()
        self.tap("a=col&s=start")
        self.assertEqual(self.step(), "customer")                           # 记住了

    def test_a_folder_name_typed_in_full_is_chosen_at_once(self):
        self.tap("a=col&s=start")
        self.type("bk14")
        self.assertEqual(self.step(), "customer")


class BookButtons(Base, T.TwoBooks):
    def test_books_in_different_folders_show_the_folder_name(self):
        self.books = [T.TEST26, dict(T.TEST26, key="e" * 40, path=r"\\Accserver\d$\ACCOUNT\69EXP\TEST2", label="TEST")]
        self.tap("a=col&s=start")
        self.assertEqual([item["label"] for item in self.buttons()], ["1", "2", "Cancel"])  # 按钮只放序号
        self.assertIn("2. TEST · " + self.books[1]["path"], self.last_text())   # 问句里是全名


class MrErpLedger(Base):
    """账本是 MR.ERP 的公司：收款导入菜单在账套之后按按钮问一次；一笔只收一种钱（选过现金或一个银行就不再加），折扣照旧。"""

    def test_several_receipt_menus_are_asked_once_and_remembered(self):
        chosen = []
        menus = {"options": [{"code": "169", "name": "รับชำระหนี้"}, {"code": "171", "name": "รับชำระ-2"}]}
        with mock.patch.object(service, "menu_options", side_effect=lambda c, d=None: None if chosen else menus), \
                mock.patch.object(service, "choose_menu", side_effect=lambda c, v, d=None: chosen.append(v) or {"chosen": v}):
            self.tap("a=col&s=start")
            self.assertEqual(self.step(), "menu")
            self.assertIn("Choose the MR.ERP collection menu", self.last_text())
            self.tap("a=col&s=menu&v=999")
            self.assertEqual((self.step(), chosen), ("menu", []))  # 没给的不收
            self.tap("a=col&s=menu&v=171")
            self.assertEqual((self.step(), chosen), ("customer", ["171"]))

    def test_more_than_twelve_receipt_menus_are_found_by_typing(self):
        """多于 12 个导入菜单（主会话 12-18）：不再只列前 12 个，请打名称找；只剩一个直接选上。"""
        chosen = []
        menus = {"options": [{"code": str(100 + index), "name": f"รับชำระ-{index:02d}"} for index in range(1, 15)]}
        with mock.patch.object(service, "menu_options", side_effect=lambda c, d=None: None if chosen else menus), \
                mock.patch.object(service, "choose_menu", side_effect=lambda c, v, d=None: chosen.append(v) or {"chosen": v}):
            self.tap("a=col&s=start")
            self.assertEqual((self.step(), len(self.payload()["menus"])), ("menu", 14))   # 不截断
            self.assertIn("Type the menu name or code to find it", self.last_text())
            self.assertEqual([item["label"] for item in self.buttons()], ["Cancel"])
            self.type("รับชำระ-1")                                           # 10–14：列出来按序号点
            self.assertIn("Found 5. Tap the number to choose:", self.last_text())
            self.type("5")
            self.assertEqual((self.step(), chosen), ("customer", ["114"]))

    def test_one_money_method_then_no_more_methods(self):
        payload = {"catalog": {"cash": True, "transfers": [{"prefix": "1112-01", "name": "กรุงเทพ"}], "discount": None,
                               "single": True}, "cash": "100.00", "methods": []}
        self.assertEqual(flow._unused(payload), [])
        payload["cash"] = "0"
        self.assertEqual([key for key, _label in flow._unused(payload)], [flow.CASH, "1112-01"])
        payload["methods"] = [{"prefix": "1112-01", "role": C.TRANSFER, "amount": "1.00"}]
        self.assertEqual(flow._unused(payload), [])
        payload["catalog"].pop("single")  # Express：照旧还能加现金
        self.assertEqual([key for key, _label in flow._unused(payload)], [flow.CASH])


class MrErpResultLines(unittest.TestCase):
    """账本是 MR.ERP 的收款（view 带 ``ledger``）：LINE 的结果句不说 Express，用状态词 + 单号 / 原因；Express 的照旧。"""

    def test_written_and_failed_name_no_express_on_mrerp(self):
        written = {"status": C.WRITTEN, "docnum": "FR0001", "ledger": "mrerp"}
        self.assertEqual(flow._status_text(written), "Succeeded · FR0001")
        self.assertEqual(flow._status_text({**written, "ledger": None}), "Succeeded · FR0001")  # 状态词两种账本同一句（11-22）
        failed = {"status": C.FAILED, "reason": "mrerp.importing", "ledger": "mrerp"}
        text = flow._status_text(failed)
        self.assertTrue(text.startswith("Failed · "), text)
        self.assertNotIn("Express", text)


class Offsets(Base):
    """退货 / 减项进收款（11-28，docs/work/2026-11-28-credit-note-assessment.md）：抵减单列在发票下面、标类型、未收带负号，
    默认不勾；勾了从合计里扣；正好抵平不问方式直接出卡；只勾抵减单或抵减大于发票照原因停在勾单这一步。"""

    def setUp(self):
        super().setUp()
        T.snapshot.replace("CO-1", T.BOOK["key"], [
            {"docnum": "IV1", "rectyp": "3", "docdat": "2026-10-01", "customer": C1, "salesman": "S1",
             "department": "CPI", "net": "1000.00", "received": "0.00", "remaining": "1000.00"},
            {"docnum": "IV2", "rectyp": "3", "docdat": "2026-10-05", "customer": C1, "salesman": "S2",
             "department": "", "net": "800.00", "received": "300.00", "remaining": "500.00"},
            {"docnum": "SR1", "rectyp": "5", "docdat": "2026-09-01", "customer": C1, "net": "300.00", "received": "0.00",
             "remaining": "300.00"},
            {"docnum": "AI1", "rectyp": "0", "docdat": "2026-09-02", "customer": C1, "net": "500.00", "received": "0.00",
             "remaining": "500.00"}], "2026-11-11T03:10:00+00:00")

    def rows(self):
        return {row["docnum"]: (str(row["amount"]), row.get("rectyp") or "")
                for row in T.S.table("ERP Collection Invoice").values()}

    def test_offsets_are_listed_after_the_invoices_with_their_kind_and_a_minus(self):
        self.tap("a=col&s=start")
        self.type(C1)
        self.assertEqual(self.payload()["order"], ["IV1", "IV2", "SR1", "AI1"])
        listed = json.dumps(self.last(), ensure_ascii=False)
        self.assertIn("Credit Note · ", listed)
        self.assertIn("Due -300.00", listed)
        self.assertIn("Deposit · ", listed)
        self.assertEqual(self.payload()["picked"], [])

    def test_a_credit_note_comes_off_and_the_rest_is_collected(self):
        self.to_invoices(("IV2", "SR1"))
        self.assertIn("2 selected · total 200.00", self.last_text())
        self.pick("Cash")
        self.type("200")
        self.assertEqual(self.step(), "card")
        self.assertEqual(self.rows(), {"IV2": ("500.00", "3"), "SR1": ("300.00", "5")})
        card = json.dumps(self.last(), ensure_ascii=False)
        self.assertIn("-300.00", card)

    def test_a_full_offset_goes_straight_to_the_card_without_a_method(self):
        self.to_invoices(("IV2", "AI1"))
        self.assertEqual(self.step(), "card")
        self.assertEqual(self.rows(), {"IV2": ("500.00", "3"), "AI1": ("500.00", "0")})

    def test_one_invoice_with_an_offset_still_shows_the_card(self):
        """一张发票加抵减单：抵不抵要人定，照旧出卡；打抵减单号点名的先勾上。"""
        real = service.open_invoices
        left = lambda *args, **kw: {**(found := real(*args, **kw)),  # noqa: E731
                                    "items": [row for row in found["items"] if row["docnum"] in ("IV2", "SR1")]}
        with mock.patch.object(service, "open_invoices", side_effect=left):
            self.tap("a=col&s=start")
            self.type(C1)
            self.assertEqual((self.step(), self.payload()["order"], self.payload()["picked"]), ("invoices", ["IV2", "SR1"], []))
            self.tap("a=col&s=start")
            self.type("SR1")
            self.assertEqual((self.step(), self.payload()["picked"]), ("invoices", ["SR1"]))

    def test_only_offsets_stay_on_the_invoice_step(self):
        self.to_invoices(("SR1",))
        self.assertIn("Choose at least one invoice", self.last_text())
        self.assertEqual(self.step(), "invoices")

    def test_offsets_above_the_invoices_go_to_the_card_paying_the_difference_back_in_cash(self):
        # 原生 69EXP 测试账套 TEST 的 RE0000034（11-28）：差额退现金、现金记负数，不问方式
        self.to_invoices(("IV2", "SR1", "AI1"))
        self.assertEqual(self.step(), "card")
        card = json.dumps(self.last(), ensure_ascii=False)
        self.assertIn("-300.00", card)

    def test_collect_later_keeps_ticked_offsets_whole(self):
        self.to_invoices(("IV1", "IV2", "SR1"))
        self.pick("Cash")
        self.type("900")
        self.tap("a=col&s=more&v=later")
        self.tap("a=col&s=split&v=%40oldest")
        self.assertEqual(self.rows(), {"IV1": ("1000.00", "3"), "IV2": ("200.00", "3"), "SR1": ("300.00", "5")})


class PickStep(Base):
    """12-16 NLT：发完凭证（现金也一样）后、出确认卡前选收款日期：LINE 原生日历，打开停在今天、最晚今天、最早这笔账套期间起；
    可以选以前的，以所选为准；也可以打日期。今天 = 2026-11-11。"""

    AUTO_PICK = False

    def to_pick(self):
        self.to_invoices(("IV1",))
        self.pick("Cash")
        self.type("1000")
        self.assertEqual(self.step(), "pick")

    def picker(self):
        return next(item for item in self.buttons() if item["type"] == "datetimepicker")

    def test_the_calendar_opens_on_today_and_stops_at_today(self):
        self.to_pick()
        self.assertEqual(self.last_text(), "Choose the collection date")  # 不另写会计期间（用户 12-18 真机），范围只靠日历限
        action = self.picker()
        self.assertEqual({key: action[key] for key in ("label", "mode", "initial", "min", "max")},
                         {"label": "Pick a date", "mode": "date", "initial": "2026-11-11", "min": "2026-01-01",
                          "max": "2026-11-11"})
        self.assertEqual([item["label"] for item in self.buttons()], ["Pick a date", "Change customer", "Cancel"])

    def test_an_earlier_date_is_written_as_picked(self):
        self.to_pick()
        self.tap(self.picker()["data"], picked="2026-10-03")
        self.assertEqual(self.step(), "card")
        record = T.S.table("ERP Collection")[self.payload()["name"]]
        self.assertEqual((str(record["doc_date"]), record["date_chosen"]), ("2026-10-03", 1))
        self.assertIn("03/10/2569", json.dumps(self.last(), ensure_ascii=False))
        ok = next(item["action"]["data"] for item in self._card_buttons() if "s=ok" in item["action"]["data"])
        with mock.patch.object(service, "nowdate", return_value="2026-11-12"):
            self.tap(ok, event="evt-next-day")
        record = T.S.table("ERP Collection")[record["name"]]
        self.assertEqual((record["status"], str(record["doc_date"])), (C.QUEUED, "2026-10-03"))

    def _card_buttons(self):
        out = []

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "button":
                    out.append(node)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(self.last())
        return out

    def test_a_date_after_today_or_outside_the_book_is_asked_again(self):
        self.to_pick()
        self.tap(self.picker()["data"], picked="2026-11-12")
        self.assertEqual(self.step(), "pick")
        self.assertIn("The collection date cannot be later than today", self.last_text())
        self.type("12/11/2569")  # 佛历打的也一样
        self.assertIn("The collection date cannot be later than today", self.last_text())
        self.type("abc")
        self.assertIn("No match for “abc”", self.last_text())
        self.type("31/12/2568")  # 这笔的发票在 2569 那本：前一年不在这本期间里
        self.assertEqual(self.step(), "pick")
        self.assertIn("No match", self.last_text())
        self.assertFalse(T.S.table("ERP Collection"))
        self.type("3/10/2569")
        self.assertEqual(self.step(), "card")
        self.assertEqual(str(T.S.table("ERP Collection")[self.payload()["name"]]["doc_date"]), "2026-10-03")

    def test_a_book_without_a_period_still_gets_a_calendar_up_to_today(self):
        # 审查 12-17：这本没报期间时不发空的 min / max（LINE 会拒整条回复），打字也不会一直「找不到」
        blank = {"book": "x", "start": "", "end": "", "initial": "", "periods": []}
        with mock.patch.object(service, "day_range", return_value=blank):
            self.to_pick()
            action = self.picker()
            self.assertEqual({key: action.get(key) for key in ("initial", "min", "max")},
                             {"initial": "2026-11-11", "min": None, "max": "2026-11-11"})
            self.type("3/10/2569")
        self.assertEqual(self.step(), "card")
        self.assertEqual(str(T.S.table("ERP Collection")[self.payload()["name"]]["doc_date"]), "2026-10-03")

    def test_an_old_calendar_after_the_card_does_not_change_the_date(self):
        self.to_pick()
        old = self.picker()["data"]
        self.tap(old, picked="2026-10-03")
        name = self.payload()["name"]
        self.tap(old, picked="2026-09-01", event="evt-old")
        self.assertEqual(self.step(), "card")
        self.assertEqual(str(T.S.table("ERP Collection")[name]["doc_date"]), "2026-10-03")


if __name__ == "__main__":
    unittest.main()
