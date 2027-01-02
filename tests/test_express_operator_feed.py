"""代录事件源（共用层 `express_operator.feed`，统一对话框架，评估 2026-11-04 第 14 节，主会话 11-04 审定）：代录任务就是一段
标准对话会话，任务记录投影成统一对话事件。这里守住：

- 每种状态的事件（R3：任务状态 × 单据状态 × 原因级别全排列，对照 14.1 / 14.10）；
- 重放一致（同一份记录两次投影逐条相同）、增量（锚点时间之后的，加上不按时间筛的几类）；
- 时间（交进队列 / 有结论的时刻只按与库里的差别记，交回队列留着上一轮的结论时刻，页面据此收口上一轮的卡片）；
- 权限（只推会话主人，别人读不到这个任务的事件、报告）；
- 停止（任务控制 stop 只在等电脑 / 进行中可记）、回执后的只读入口只排还可能变的任务；
- 两个补丁（旧任务补建会话、手排顺序换成会话编号）幂等；
- 业务调用不变：一个任务从建到收尾，`products.submit` / `products.status` 的调用次数与参数与改造前逐字相同。

    python3 tests/test_express_operator_feed.py
"""
import contextlib
import copy
import datetime
import importlib.util
import itertools
import json
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "apps/pearnly_core/pearnly_core"
TZ = "Asia/Bangkok"
T0 = datetime.datetime(2026, 11, 4, 9, 0)


class _Row(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


class _Throw(Exception):
    pass


class PermissionError_(_Throw):
    pass


class DoesNotExistError_(_Throw):
    pass


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


TASK = "Pearnly Express Operator Task"
DOC = "Pearnly Express Operator Task Document"
SESSION = "Pearnly Assistant Session"


def _env(test, tasks_path=CORE / "express_operator/tasks.py"):
    """一套假 frappe（库里存的是保存时的快照，读出来是副本，同 Frappe）+ 产品桩，装上共用层的契约、形状、任务、事件源。
    回 (tasks, feed, state)；``state["calls"]`` 记下对产品 submit / status 的每一次调用。"""
    state = {"db": {}, "sessions": [], "seq": 0, "child": 0, "now": T0, "pushed": [], "enqueued": [], "calls": [],
             "statuses": {}, "user": "a@example.com", "allowed": {"CO-1"}, "logged": []}
    frappe = types.ModuleType("frappe")
    frappe._dict = _Row
    frappe.PermissionError, frappe.DoesNotExistError = PermissionError_, DoesNotExistError_
    frappe.session = types.SimpleNamespace(user="a@example.com")
    frappe.conf = {"pearnly_product": "cowork"}
    frappe.local = types.SimpleNamespace()
    frappe.flags = types.SimpleNamespace()
    frappe.response = {}

    def throw(message, exc=None):
        raise (exc or _Throw)(message)

    frappe.throw = throw
    frappe._ = lambda text: text
    frappe.whitelist = lambda **kw: (lambda fn: fn)
    frappe.log_error = lambda **kw: state["logged"].append(kw.get("title"))

    def match(row, filters):
        for key, wanted in (filters or {}).items():
            value = row.get(key)
            if isinstance(wanted, list):
                op, arg = wanted
                if op == "in" and value not in arg:
                    return False
                if op == "is" and bool(value) != (arg == "set"):
                    return False
            elif value != wanted:
                return False
        return True

    class Doc(_Row):
        def __init__(self, data):
            super().__init__(data)
            self["flags"] = types.SimpleNamespace(ignore_permissions=False)
            self.set("documents", data.get("documents") or [])
            self.set("uploads", data.get("uploads") or [])

        def set(self, key, value):
            self[key] = [v if isinstance(v, _Row) else _Row(v) for v in value] if key in ("documents", "uploads") else value

        def append(self, key, value):
            row = _Row(value)
            self[key].append(row)
            return row

        def _store(self):
            for key in ("documents", "uploads"):
                for index, row in enumerate(self[key], start=1):
                    if not row.get("name"):
                        state["child"] += 1
                        row["name"] = f"row{state['child']:03d}"
                    row["idx"] = index
            snapshot = copy.deepcopy({k: v for k, v in self.items() if k != "flags"})
            state["db"][self["name"]] = snapshot

        def insert(self):
            assert self.flags.ignore_permissions
            state["seq"] += 1
            self.update(name=f"tk{state['seq']:04d}", owner=frappe.session.user, starred=self.get("starred") or 0,
                        creation=state["now"], modified=state["now"])
            self["_doc_before_save"] = None
            self._store()
            return self

        def save(self):
            assert self.flags.ignore_permissions
            self["_doc_before_save"] = _load_doc(self["name"])
            self["modified"] = state["now"]
            self._store()

        def get_doc_before_save(self):
            return self.get("_doc_before_save")

    def _load_doc(name):
        stored = state["db"].get(name)
        if stored is None:
            raise DoesNotExistError_(name)
        doc = Doc({k: v for k, v in copy.deepcopy(stored).items() if k not in ("documents", "uploads", "_doc_before_save")})
        doc.set("documents", copy.deepcopy(stored.get("documents") or []))
        doc.set("uploads", copy.deepcopy(stored.get("uploads") or []))
        return doc

    def get_doc(arg, name=None):
        return Doc(arg) if isinstance(arg, dict) else _load_doc(name)

    def get_value(doctype, filters, field, for_update=False, as_dict=False):
        if doctype == SESSION:
            rows = state["sessions"]
        else:
            rows = list(state["db"].values())
            if isinstance(filters, str):
                filters = {"name": filters}
        found = [row for row in rows if match(row, filters)]
        if not found:
            return None
        return _Row({f: found[0].get(f) for f in field}) if isinstance(field, list) else found[0].get(field)

    def exists(doctype, filters):
        rows = state["sessions"] if doctype == SESSION else list(state["db"].values())
        filters = {"name": filters} if isinstance(filters, str) else filters
        return any(match(row, filters) for row in rows)

    def set_value(doctype, name, values, value=None, update_modified=True):
        values = {values: value} if isinstance(values, str) else values
        if doctype == SESSION:
            rows = state["sessions"]
        else:
            rows = list(state["db"].values())
        filters = name if isinstance(name, dict) else {"name": name}
        for row in rows:
            if match(row, filters):
                row.update(values)

    def get_all(doctype, filters=None, fields=None, order_by="", limit_start=0, limit_page_length=20, pluck=None,
                distinct=False, **_kw):
        if doctype == DOC:
            rows = [_Row(parent=task["name"], parenttype=TASK, **doc) for task in state["db"].values()
                    for doc in task.get("documents") or []]
        elif doctype == SESSION:
            rows = state["sessions"]
        else:
            rows = sorted(state["db"].values(), key=lambda r: r["modified"], reverse="desc" in (order_by or ""))
        found = [row for row in rows if match(row, filters)]
        if pluck:
            values = [row.get(pluck) for row in found]
            return list(dict.fromkeys(values)) if distinct else values
        return [_Row({f: row.get(f) for f in fields}) for row in found]

    def delete_doc(doctype, name, ignore_permissions=False, force=False):
        state["db"].pop(name, None)

    frappe.get_doc, frappe.get_all, frappe.delete_doc = get_doc, get_all, delete_doc
    frappe.publish_realtime = lambda event, message, user=None, after_commit=False: state["pushed"].append(
        (event, message, user, after_commit))
    frappe.enqueue = lambda method, **kw: state["enqueued"].append((method, kw))
    frappe.set_user = lambda user: setattr(frappe.session, "user", user)
    held = {}
    frappe.cache = types.SimpleNamespace(hgetall=lambda key: {field.encode(): value for field, value in (held.get(key) or {}).items()},
                                         hset=lambda key, field, value: held.setdefault(key, {}).__setitem__(field, value),
                                         hdel=lambda key, fields: [held.get(key, {}).pop(f, None) for f in ([fields] if isinstance(fields, str) else fields)],
                                         expire_key=lambda key, seconds: None)
    frappe.db = types.SimpleNamespace(get_value=get_value, exists=exists, set_value=set_value,
                                      commit=lambda: state.setdefault("commits", []).append(1),
                                      after_commit=types.SimpleNamespace(add=lambda job: job()))  # 替身里「提交后」当场就到
    frappe.parse_json = lambda text: json.loads(text) if isinstance(text, str) else text
    frappe.as_json = lambda value: json.dumps(value, default=str)
    utils = types.ModuleType("frappe.utils")
    utils.now_datetime = lambda: state["now"]
    utils.get_system_timezone = lambda: TZ
    frappe.utils = utils
    background = types.ModuleType("frappe.utils.background_jobs")
    background.get_job = lambda job_id: None
    utils.background_jobs = background

    products = types.ModuleType("pearnly_core.express_operator.products")
    products.allowed = lambda user, company: company in state["allowed"]
    products.enabled = lambda: True
    products.unavailable = products.unavailable_text = lambda company, user: ""  # 账本都能代录（12-22 MR.ERP 才不能）
    products.pending_documents = lambda: set()

    def status(company, ids):
        state["calls"].append(("status", company, list(ids)))
        return [{"doc_id": i, **state["statuses"].get(i, {"state": "queued"})} for i in ids]

    def submit(company, ids, batch, computer, answers):
        state["calls"].append(("submit", company, list(ids), dict(batch), computer, copy.deepcopy(answers)))
        return [{"doc_id": i, "status": "sent"} for i in ids]

    products.status, products.submit = status, submit
    products.waiting_on = lambda company, user, computer="": state.get("waiting_on", {}).get((company, user, computer) if computer else (company, user), "")
    # 本人此刻没有能写的电脑时那一句（产品 computer_state + reason_text；默认能写，回空串）
    products.computer_words = lambda company, user: state.get("computer", {}).get((company, user), "")
    products.withdraw = lambda company, ids, task="": {}
    products.reason_text = lambda reason: "words:" + str(reason)[:20]  # 产品给原因的那一句（替身：带上原因开头便于核）
    products.uploads = lambda company, period, batches: dict(state.get("ocr") or {})

    sessions = types.ModuleType("pearnly_core.assistant.sessions")
    sessions.SESSION = SESSION

    def open_operator(task, scope="", ledger_id=""):
        sid = f"op_{task['name']}"
        state["sessions"].append(_Row(name=f"s{sid}", session_id=sid, user=task["owner"], operator_task=task["name"]))
        return sid

    sessions.open_operator = open_operator
    sessions.delete = lambda sid: state["sessions"].__setitem__(
        slice(None), [row for row in state["sessions"] if row["session_id"] != sid])

    names = ("frappe", "frappe.utils", "frappe.utils.background_jobs", "pearnly_core", "pearnly_core.express_operator", "pearnly_core.assistant",
             "pearnly_core.assistant.contracts", "pearnly_core.assistant.guided", "pearnly_core.assistant.sessions",
             "pearnly_core.express_operator.contracts",
             "pearnly_core.express_operator.products", "pearnly_core.express_operator.shapes",
             "pearnly_core.express_operator.choice_points",
             "pearnly_core.express_operator.tasks", "pearnly_core.express_operator.feed",
             "pearnly_core.transaction", "pearnly_core.transaction.queue", "pearnly_core.execution")
    saved = {k: sys.modules.get(k) for k in names}

    def restore():
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    test.addCleanup(restore)
    package = types.ModuleType("pearnly_core.express_operator")
    assistant = types.ModuleType("pearnly_core.assistant")
    assistant.ledger = types.SimpleNamespace(of_task=lambda name: None)
    sys.modules.update({"frappe": frappe, "frappe.utils": utils, "frappe.utils.background_jobs": background, "pearnly_core": types.ModuleType("pearnly_core"),
                        "pearnly_core.express_operator": package, "pearnly_core.assistant": assistant,
                        "pearnly_core.assistant.sessions": sessions, "pearnly_core.express_operator.products": products})
    assistant.sessions = sessions
    # 对话页面的语言（`notices.language`）：``state["page"]`` 是那段对话页面的，没有的用账号语言 ``state["account"]``
    assistant.notices = types.SimpleNamespace(language=lambda user, conversation="": state.get("page", {}).get(conversation)
                                              or state.get("account", ""))
    sys.modules["pearnly_core.execution"] = types.SimpleNamespace(
        language=_load("feed_language", CORE / "execution/language.py"))
    package.products = products
    assistant.contracts = _load("pearnly_core.assistant.contracts", CORE / "assistant/contracts.py")
    assistant.guided = _load("pearnly_core.assistant.guided", CORE / "assistant/guided.py")  # 任务重交进任务的对话
    package.contracts = _load("pearnly_core.express_operator.contracts", CORE / "express_operator/contracts.py")
    package.choice_points = _load("pearnly_core.express_operator.choice_points", CORE / "express_operator/choice_points.py")
    package.shapes = _load("pearnly_core.express_operator.shapes", CORE / "express_operator/shapes.py")
    assistant.ledger = types.SimpleNamespace(of_task=lambda name: {}, same=lambda project, left, right: left == right,
                                             held=lambda task, book: contextlib.nullcontext())
    package.in_turn = types.SimpleNamespace(watch=lambda task, since: None)
    package.book_change = _load("pearnly_core.express_operator.book_change", CORE / "express_operator/book_change.py")
    package.same_ticket = _load("pearnly_core.express_operator.same_ticket", CORE / "express_operator/same_ticket.py")
    package.tasks = _load("pearnly_core.express_operator.tasks", tasks_path)
    transaction = types.ModuleType("pearnly_core.transaction")
    sys.modules["pearnly_core.transaction"] = transaction
    transaction.queue = _load("pearnly_core.transaction.queue", CORE / "transaction/queue.py")  # 去重排队（12-03 #9）
    package.feed = _load("pearnly_core.express_operator.feed", CORE / "express_operator/feed.py")
    state["frappe"] = frappe
    return package.tasks, package.feed, state


# ── 投影用的任务记录（纯数据）───────────────────────────────────────────────────
def _task(status="preparing", docs=(), uploads=(), **extra):
    started = None if status == "preparing" else T0 + datetime.timedelta(minutes=5)
    return _Row(name="tk0001", owner="a@example.com", company="CO-1", company_title="Siam", period="2026-10",
                status=status, creation=T0, started_at=started, finished_at=extra.pop("finished_at", None),
                message_at=extra.pop("message_at", T0),
                computer="CCD-1", session_id="op_tk0001", documents=[_Row(d) for d in docs],
                uploads=[_Row(u) for u in uploads], **extra)


def _doc(n, state, reason="", **extra):
    queued = T0 + datetime.timedelta(minutes=5)
    done = queued + datetime.timedelta(minutes=n) if state not in ("pending", "queued") else None
    return {"name": f"row{n:03d}", "doc_id": f"H-{n}", "doc_group": "purchase", "state": state, "reason": reason,
            "ref": f"IV{n}", "party": "Siam Supply", "queued_at": queued, "done_at": done, **extra}


# 原因级别：自动、自动报告、要人、整批停（登录）、因停止跳过、结果不明、产品自己的码
REASONS = {"auto": "[OPERATOR_SCREEN_LOCKED] locked", "auto_reported": "[OPERATOR_DUPLICATE_REF] dup",
           "human": "[OPERATOR_PARTY_MISSING] no party", "batch": "[OPERATOR_LOGIN_MISSING] no login",
           "stopped": "[OPERATOR_STOPPED] stopped", "unknown": "push.result_unknown", "product": "needs_choice"}
DOC_STATES = ("pending", "queued", "saved", "not_done", "cancelled", "skipped")


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.tasks, self.feed, self.state = _env(self)
        self.chat = sys.modules["pearnly_core.assistant.contracts"]

    def project(self, task, uploads=None):
        return self.feed.project(task, uploads, TZ)

    def check_shape(self, events):
        ids = [event["id"] for event in events]
        self.assertEqual(len(ids), len(set(ids)), ids)
        for event in events:
            self.assertRegex(event["id"], self.chat.OPAQUE_ID.pattern)
            self.assertTrue(event["id"].startswith("pop_tk0001_") or event["id"].startswith("ptoolrun_pop_tk0001_"),
                            event["id"])
            self.assertTrue(event["processed_at"].endswith("Z"))
        self.assertEqual([e["processed_at"] for e in events], sorted(e["processed_at"] for e in events))
        json.dumps(events)  # 能原样推给页面
        statuses = [e for e in events if e["type"].startswith("session.status_")]
        self.assertEqual(len(statuses), 1)
        self.assertIs(events[-1]["type"].startswith("session.status_") or events[-1]["type"] == "pearnly.progress", True)
        uses = {e["id"]: e for e in events if e["type"] in ("agent.tool_use", "agent.custom_tool_use")}
        for event in events:
            if event["type"] in ("agent.tool_result", "pearnly.progress") and event.get("tool_use_id"):
                self.assertIn(event["tool_use_id"], uses)
            if event["type"] == "agent.tool_result":
                self.assertEqual(uses[event["tool_use_id"]]["type"], "agent.tool_use")  # 卡片的结果走 custom_tool_result
        for name in {e["name"] for e in uses.values()}:
            self.assertIn(name, self.feed.TOOL_NAMES)
        return {e["id"]: e for e in events}, statuses[0]

    def test_every_task_state_document_state_and_reason_level_has_its_events(self):
        # R3：任务状态 × 单据状态 × 原因级别全排列
        for status, doc_state, (level, reason) in itertools.product(
                self.tasks.STATUSES, DOC_STATES, REASONS.items()):
            if status == "preparing":
                docs = []
            else:
                docs = [_doc(1, doc_state, reason if doc_state == "not_done" else ""), _doc(2, "saved")]
            with self.subTest(status=status, doc=doc_state, level=level):
                events = self.project(_task(status, docs))
                by_id, run = self.check_shape(events)
                start = "pop_tk0001_start"
                self.assertEqual(by_id[start]["name"], "operator_start")
                if status == "preparing":
                    # 11-11 一句话下令：开始前卡片只展示，不停着等人点（开始走写入计划），模型空闲、输入框可打字
                    self.assertEqual(run["stop_reason"], {"type": "end_turn"})
                    self.assertNotIn(f"ptoolrun_{start}_awaiting_approval", by_id)
                    self.assertNotIn(start + "_r", by_id)
                    continue
                self.assertEqual(by_id[start + "_r"]["type"], "user.custom_tool_result")
                self.assertIn(f"ptoolrun_{start}_done", by_id)
                self.assertEqual(json.loads(by_id["pop_tk0001_sources_r"]["content"][0]["text"]),
                                 {"total": 2, "groups": {"purchase": 2}})
                step = "pop_tk0001_drow001"
                self.assertEqual((by_id[step]["name"], by_id[step]["input"]["n"], by_id[step]["input"]["doc_id"]),
                                 ("operator_document", 1, "H-1"))
                results = [e for e in events if e.get("tool_use_id") == step and e["type"] == "agent.tool_result"]
                progress = [e for e in events if e.get("tool_use_id") == step and e["type"] == "pearnly.progress"]
                cards = [e for e in events if e["type"] == "agent.custom_tool_use" and e["id"] != start]
                if doc_state in ("pending", "queued"):
                    self.assertEqual((len(results), [p["label"] for p in progress]), (0, ["queued"]))
                    self.assertEqual(cards, [])
                else:
                    self.assertEqual((len(results), progress), (1, []))
                    value = json.loads(results[0]["content"][0]["text"])
                    self.assertEqual(value["state"], doc_state)
                    # 结果不明不算失败（D-34：步骤标题按这个标记数「n 个失败」）
                    self.assertEqual(results[0]["is_error"], doc_state == "not_done" and level != "unknown")
                    if doc_state == "not_done":
                        code = {"auto": "screen_locked", "auto_reported": "duplicate_ref", "human": "party_missing",
                                "batch": "login_missing", "stopped": "stopped", "unknown": "push.result_unknown",
                                "product": "needs_choice"}[level]
                        self.assertEqual((value["reason"], value["result_unknown"]), (code, level == "unknown"))
                        self.assertEqual(value["level"], {"auto": "auto", "auto_reported": "auto_reported"}.get(level, "human"))
                if doc_state == "not_done" and level in ("batch", "stopped"):
                    if status in ("attention", "stopped"):
                        self.assertEqual([c["name"] for c in cards], ["operator_resume"])
                        self.assertEqual((cards[0]["input"]["reason"], cards[0]["input"]["doc_ids"]),
                                         ("login_missing" if level == "batch" else "stopped", ["H-1"]))
                    else:
                        self.assertEqual(cards, [])
                elif doc_state == "not_done":
                    self.assertEqual([c["name"] for c in cards], ["operator_choose"])
                    self.assertEqual(cards[0]["input"]["doc_id"], "H-1")
                for card in cards:
                    self.assertIn(f"ptoolrun_{card['id']}_awaiting_approval", by_id)
                if status in ("queued", "running"):
                    self.assertEqual(run["type"], "session.status_running")
                    label = "waiting_computer" if status == "queued" else "entering"
                    whole = [e for e in events if e["type"] == "pearnly.progress" and not e["tool_use_id"]]
                    self.assertEqual([(p["label"], p["total"]) for p in whole], [(label, 2)])
                    self.assertEqual(self.feed.run_state(events)["status"], "running")
                else:
                    want = [c["id"] for c in cards]
                    self.assertEqual(run["stop_reason"], {"type": "requires_action", "event_ids": want} if want
                                     else {"type": "end_turn"})
                    self.assertEqual(self.feed.run_state(events)["status"], "requires_action" if want else "idle")
                    ends = [e for e in events if e["type"] == "agent.message"]
                    if doc_state in ("pending", "queued"):
                        self.assertEqual(ends, [])
                    else:
                        self.assertEqual(ends[0]["operator"]["kind"], status)
                        self.assertEqual(ends[0]["operator"]["report"]["url"],
                                         "/api/method/pearnly_core.express_operator.feed.report?name=tk0001")

    def test_a_document_waiting_for_the_computer_says_so_on_its_step(self):
        """线上 11-10：等电脑（科目表还没读到 / 电脑不在线）的单排着，步骤行写明在等 CC 桌面版；交上以后换回「排队」（编号不同，
        页面认最新的那条）。"""
        def progress(rows):
            events = self.project(_task("queued", rows))
            return [(e["id"], e["label"]) for e in events if e.get("type") == "pearnly.progress" and "_d" in e["id"]]
        waiting = progress([_doc(1, "queued", "waiting_for_cc")])
        self.assertEqual([label for _id, label in waiting], ["waiting_for_cc"])
        sent = progress([_doc(1, "queued")])
        self.assertEqual([label for _id, label in sent], ["queued"])
        self.assertNotEqual(waiting[0][0], sent[0][0])

    def test_an_unknown_one_that_turns_out_written_leaves_nothing_open_on_the_page(self):
        # 12-23 实验栈：迟到的回执补上单号后，步骤行照旧写结果不明（行上留着旧原因），「没有入账 / 已入账」那张还开着等人
        for why in ("push.result_unknown", "cc_desktop.result_unknown"):
            before = _task("attention", [{**_doc(1, "not_done", why), "done_at": T0 + datetime.timedelta(minutes=8)}])
            after = {**_task("finished", [{**_doc(1, "saved", why, docnum="RR1"), "done_at": T0 + datetime.timedelta(minutes=15)}])}
            card = next(e["id"] for e in self.project(before) if e["type"] == "agent.custom_tool_use" and "docs" in e["input"])
            row = next(json.loads(e["content"][0]["text"]) for e in self.project(after) if e["type"] == "agent.tool_result"
                       and "docnum" in e["content"][0]["text"])
            self.assertEqual((row["state"], row["docnum"], row["reason"], row["result_unknown"]), ("saved", "RR1", "", False))
            self.state["pushed"].clear()
            self.feed.publish(_Row({**after, "session_id": "S-1", "get_doc_before_save": lambda before=before: before}))
            closed = [p["event"] for _e, p, *_k in self.state["pushed"] if p["event"].get("custom_tool_use_id") == card]
            self.assertEqual([json.loads(e["content"][0]["text"]) for e in closed], [{"merged": True}])

    def test_a_stop_while_one_is_in_hand_says_stopping_until_it_is_done(self):
        # 12-23 D-27：点了停止、手上这张还没录完，整段进度当场换成「正在停止」（执行电脑的 CC 窗口没开时任务还记着排队，也一样）
        self.state["waiting_on"] = {("CO-1", "a@example.com", "CCD-1"): "PC-ME"}
        at = T0 + datetime.timedelta(minutes=9)
        whole = lambda status, docs, **extra: [e for e in self.project(_task(status, docs, **extra))
                                               if e["type"] == "pearnly.progress" and not e["tool_use_id"]]
        for status in ("queued", "running"):
            before, = whole(status, [_doc(1, "queued")])
            after, = whole(status, [_doc(1, "queued")], stopping_at=at)
            self.assertEqual((after["label"], after["detail"]), ("stopping", ""))
            self.assertNotEqual(after["id"], before["id"])                    # 新编号才会推给页面
            self.assertGreater(after["processed_at"], before["processed_at"])  # 时间在后，页面才换上
        self.assertEqual(whole("attention", [_doc(1, "saved", docnum="RR1")], stopping_at=at), [])
        # 正录第 1 张、第 2 张因停止撤回：写「第 1/2 张」，撤回的不算录过；录完的照数
        rest = _doc(2, "not_done", REASONS["stopped"])
        self.assertEqual([(e["done"], e["total"]) for e in whole("running", [_doc(1, "queued"), rest], stopping_at=at)], [(0, 2)])
        self.assertEqual([(e["done"], e["total"]) for e in whole("running", [_doc(1, "saved"), rest, _doc(3, "queued")], stopping_at=at)], [(1, 3)])

    def test_a_task_waiting_for_the_computer_names_the_owners_computer(self):
        # A 线 11-12：任务排着等电脑时，整段进度带上在等的本人电脑名称（产品钩子 waiting_on，按任务主人；同事的电脑不算），
        # 页面写「等待电脑 · 名称」；在录、产品没给时不带
        self.state["waiting_on"] = {("CO-1", "a@example.com", "CCD-1"): "PC-ME"}
        whole = lambda status: [e for e in self.project(_task(status, [_doc(1, "queued")]))
                                if e["type"] == "pearnly.progress" and not e["tool_use_id"]]
        self.assertEqual([(e["label"], e["detail"]) for e in whole("queued")], [("waiting_computer", "PC-ME")])
        self.assertEqual([e["detail"] for e in whole("running")], [""])
        self.state["waiting_on"] = {}
        self.assertEqual([e["detail"] for e in whole("queued")], [""])
        # 11-16 H 组：任务主人一台能写的电脑都没有（未连接 / 够不到账套 / 只有同事的在线）时不只写「等待电脑」，带上单据页同一句
        self.state["computer"] = {("CO-1", "a@example.com"): "CC Desktop not connected"}
        self.assertEqual([e["detail"] for e in whole("queued")], ["CC Desktop not connected"])
        # 排队的那张单的步骤行同样写「等待电脑 · 为什么」（页面 progressText 的 waiting_computer），不只「排队」
        rows = [e for e in self.project(_task("queued", [_doc(1, "queued")]))
                if e["type"] == "pearnly.progress" and e["tool_use_id"]]
        self.assertEqual([(e["label"], e["detail"]) for e in rows], [("waiting_computer", "CC Desktop not connected")])
        self.assertEqual([(e["label"], e["detail"]) for e in self.project(_task("running", [_doc(1, "queued")]))
                          if e["type"] == "pearnly.progress" and e["tool_use_id"]], [("queued", "")])  # 在录时照旧
        self.state["waiting_on"] = {("CO-1", "a@example.com", "CCD-1"): "PC-ME"}  # 本人有电脑在等（关着）：照旧写电脑名
        self.assertEqual([e["detail"] for e in whole("queued")], ["PC-ME"])
        # 12-22：任务钉了一台（CCD-1）只看那台：他别的电脑关着不算在等
        self.state["waiting_on"], self.state["computer"] = {("CO-1", "a@example.com"): "PC-OTHER"}, {}
        self.assertEqual([e["detail"] for e in whole("queued")], [""])

    def test_the_end_is_in_the_language_of_the_conversation_page_live_and_on_replay(self):
        """12-22 用户定：对话里服务端写的话跟那段对话页面的语言（账号是泰文、页面是中文时，收尾那句以前是泰文）；实时推送与整段重放
        取同一处，步骤行里「在等哪台电脑」也同一种语言，写完不影响这次请求自己的语言。"""
        self.state.update(account="th", page={"S-1": "zh"}, now=T0 + datetime.timedelta(minutes=6))
        local = self.feed.frappe.local
        local.lang = "en"
        self.feed._ = lambda text, lang=None: f"{lang or local.lang}:{text}"
        self.feed.products.computer_words = lambda company, user: f"{local.lang}:computer"
        done = {**_task("finished", [_doc(1, "saved", docnum="HP1")]), "session_id": "S-1", "get_doc_before_save": lambda: None}
        said = lambda events: next(e for e in events if e["type"] == "agent.message")["content"][0]["text"]
        self.assertTrue(said(self.project(_Row(done))).startswith("zh:"))
        self.feed.publish(_Row(done))
        self.assertTrue(said([message["event"] for _event, message, *_rest in self.state["pushed"]]).startswith("zh:"))
        self.state["pushed"].clear()
        self.feed.publish(_Row({**_task("queued", [_doc(1, "queued")]), "session_id": "S-1", "get_doc_before_save": lambda: None}))
        details = {message["event"].get("detail") for _event, message, *_rest in self.state["pushed"]} - {None, ""}
        self.assertEqual(details, {"zh:computer"})
        self.assertEqual(local.lang, "en")
        self.state["page"] = {}
        self.assertTrue(said(self.project(_Row(done))).startswith("th:"))  # 没记着页面语言：账号语言

    def test_the_number_left_in_the_ledger_is_on_the_card_and_in_the_closing_line(self):
        """12-23 真机 D-19：Express 里留了一张未存完的单，卡上与收尾那句都不说是哪张，人不知道去处理哪一张。单号自成一项
        （两产品 ``status`` 按回执给，写在 ``docnum``），说明只是同一个单号时不重复；没留下的不带；已停止的那一段同样带。"""
        partial = "[OPERATOR_PARTIAL_SAVED] RR2400220"
        cards = lambda docs, status="attention": [e["input"] for e in self.project(_task(status, docs))
                                                  if e.get("name") in (self.feed.CHOOSE, self.feed.RESUME)]
        card = cards([_doc(1, "not_done", partial, docnum="RR2400220"), _doc(2, "not_done", REASONS["human"])])[-1]
        self.assertEqual([(d["reason"], d.get("docnum"), d["detail"]) for d in card["docs"]][0], ("partial_saved", "RR2400220", ""))
        self.assertNotIn("docnum", card["docs"][1])
        said = "[OPERATOR_PARTIAL_SAVED] Message#. 4653"
        self.assertEqual(cards([_doc(1, "not_done", said, docnum="IV1")])[-1]["detail"], "")  # 说明是开发诊断，不上卡（12-22）；单号照带
        halted = cards([_doc(1, "not_done", REASONS["batch"], docnum="RR9")])[-1]
        self.assertEqual(halted.get("docnum"), "RR9")
        words = {"operator.end.not_done": "未完成 {0} 张：{1}", "operator.report.reason.partial_saved": "未存完的单",
                 "operator.report.reason.party_missing": "没有此对方"}
        docs = [{"row": _Row(_doc(n, "not_done", reason, docnum=number)), "state": "not_done"} for n, reason, number in (
            (1, partial, "RR1"), (2, REASONS["human"], ""), (3, partial, "RR2"))]
        self.assertEqual(self.feed.end_text(docs, "attention", lambda text: words.get(text, text)),
                         "未完成 3 张：未存完的单 RR1, RR2, 没有此对方")

    def test_the_reason_on_a_card_is_in_the_page_language_live_and_on_replay(self):
        """同一处真机：重试一次后卡上的原因变成账号语言（泰文）。实时推送与整段重放都跟那段对话页面的语言。"""
        self.state.update(account="th", page={"S-1": "zh"}, now=T0 + datetime.timedelta(minutes=6))
        local = self.feed.frappe.local
        local.lang = "th"
        self.feed._ = lambda text, lang=None: text
        self.feed.products.reason_text = lambda raw: f"{local.lang}:{raw}"
        task = _Row({**_task("attention", [_doc(1, "not_done", REASONS["human"])]), "session_id": "S-1",
                     "get_doc_before_save": lambda: _Row(_task("queued", [_doc(1, "queued")]))})
        texts = lambda events: {e["input"]["docs"][0]["reason_text"][:3] for e in events if e.get("name") == self.feed.CHOOSE}
        self.feed.publish(task)
        self.assertEqual(texts([message["event"] for _event, message, *_rest in self.state["pushed"]]), {"zh:"})
        self.feed.task_of, self.feed.upload_states = lambda row: task, lambda doc: {}
        self.assertEqual(texts(self.feed.events({"session_id": "S-1"})), {"zh:"})
        self.assertEqual(local.lang, "th")

    def test_the_end_says_the_ledger_numbers_and_what_was_not_done(self):
        # 主会话 11-19 方案 A：写成后模型那一轮早已结束，收尾那句由服务端按任务记录定（单号、没写成的张数与原因），不调模型
        words = {"intake.notice.created": "已录入：{0}", "operator.end.not_done": "未完成 {0} 张：{1}", "operator.end.stopped": "已停止",
                 "operator.report.reason.party_missing": "Express 中没有此对方", "operator.report.reason.unknown": "需要处理"}
        self.feed._ = lambda text, lang=None: words.get(text, text)
        said = lambda status, docs: next(e for e in self.project(_task(status, docs))
                                          if e["type"] == "agent.message")["content"][0]["text"]
        docs = [_doc(1, "saved", docnum="HP0000090"), _doc(2, "saved", docnum="HP0000091"),
                _doc(3, "not_done", REASONS["human"]), _doc(4, "not_done", REASONS["product"]), _doc(5, "skipped")]
        self.assertEqual(said("attention", docs), "已录入：HP0000090, HP0000091 · 未完成 2 张：Express 中没有此对方, words:" + REASONS["product"][:20])
        # 产品那一套的码照产品给的说（D-253，原来一律「需要处理」）：报告、收尾同一句；产品也说不出的才是「需要处理」
        rows = self.feed.report_rows(_task("attention", [_doc(1, "not_done", REASONS["product"])]), self.feed._)
        self.assertEqual(rows[1][5], "words:" + REASONS["product"][:20])
        # Cowork 没有词条的码会原样给回来：不露码；给回来的单号、整句照说
        with mock.patch.object(self.feed.products, "reason_text", lambda raw: str(raw)):
            for raw, shown in (("already_pending", "需要处理"), ("low_confidence:vendor_missing", "需要处理"), ("RR0000012", "RR0000012"),
                               ("Lock wait timeout", "Lock wait timeout")):
                self.assertEqual(said("attention", [_doc(1, "not_done", raw)]), "未完成 1 张：" + shown)
        with mock.patch.object(self.feed.products, "reason_text", lambda raw: ""):
            self.assertEqual(said("attention", docs), "已录入：HP0000090, HP0000091 · 未完成 2 张：Express 中没有此对方, 需要处理")
        self.assertEqual(said("finished", [_doc(1, "saved", docnum="RR0000012")]), "已录入：RR0000012")  # 账本上的号原样，不写死前缀
        self.assertEqual(said("stopped", [_doc(1, "saved", docnum="HP0000090"), _doc(2, "skipped", REASONS["stopped"])]),
                         "已停止 · 已录入：HP0000090")
        self.assertEqual(said("finished", [_doc(1, "skipped")]), "")  # 只有跳过的：页面照张数写一句
        # 结果不明单独数，不算进失败（主会话 11-25：账本里可能有，算失败会让人重录）
        self.feed._ = lambda text, lang=None: {**words, "operator.end.result_unknown": "结果不明 {0} 张"}.get(text, text)
        self.assertEqual(said("attention", [_doc(1, "not_done", REASONS["unknown"]), _doc(2, "not_done", REASONS["human"])]),
                         "结果不明 1 张 · 未完成 1 张：Express 中没有此对方")
        rows = self.feed.report_rows(_task("attention", [_doc(1, "not_done", REASONS["unknown"])]), lambda text: text)
        self.assertEqual((rows[1][3], rows[1][5]), ("operator.report.reason.result_unknown", ""))
        # ERP 单据上记的是写账通道的码，同样不算失败（12-23 真机：写成「失败 1 张：需要处理」）
        self.assertEqual(said("attention", [_doc(1, "not_done", "cc_desktop.result_unknown")]), "结果不明 1 张")
        # 录进了另一本账套的（D-252）：步骤行、待答卡、结果卡、报告都写明录进了哪本、几号；没有的不多写
        self.feed._ = lambda text, lang=None: {**words, "operator.wrote_elsewhere": "已录入账套 {1}，单号 {0}", "operator.not_in_the_selected_book": "所选账套中没有此单"}.get(text, text)
        gone = _doc(1, "not_done", "push.result_unknown", blocked_by="only in: HP0000334 · 69EXP\\TEST")
        line = "已录入账套 69EXP\\TEST，单号 HP0000334 · 所选账套中没有此单"
        shown = self.project(_task("attention", [gone]))
        steps = [json.loads(event["content"][0]["text"]) for event in shown if event["type"] == "agent.tool_result" and "elsewhere" in str(event["content"])]
        self.assertEqual([step["elsewhere"] for step in steps], [line])
        card = next(event for event in shown if event.get("name") == "operator_choose")
        self.assertTrue(card["input"]["docs"][0]["reason_text"].endswith(line))
        self.assertEqual(self.feed.report_rows(_task("attention", [gone]), self.feed._)[1][5], line)
        self.assertNotIn("elsewhere", str(self.project(_task("attention", [_doc(1, "not_done", "push.result_unknown")]))))
        # 认不出是不是所选的那本：只说录进了哪本，不说所选的那本里没有
        self.assertEqual(self.feed.wrote_elsewhere({**gone, "blocked_by": "in: HP0000334 · 69EXP\\TEST"}), "已录入账套 69EXP\\TEST，单号 HP0000334")
        # 同一栏排队时记「被哪张、谁家的单挡着」：没清掉也不能把对方写成账套
        self.assertEqual(self.feed.wrote_elsewhere(_doc(1, "not_done", "push.result_unknown", blocked_by="IV0000009 · บริษัท ก")), "")
        shown = self.project(_task("attention", [_doc(1, "not_done", "cc_desktop.result_unknown")]))
        row = next(json.loads(e["content"][0]["text"]) for e in shown if e["type"] == "agent.tool_result"
                   and "docnum" in e["content"][0]["text"])
        self.assertTrue(row["result_unknown"])                    # 单据那一行也是「结果不明」
        card = next(e for e in shown if e["type"] == "agent.custom_tool_use" and "docs" in e["input"])
        self.assertFalse(card["input"]["docs"][0]["result_unknown"])  # 卡上仍是【重试】：交回原来那台电脑核
        self.feed._ = lambda text, lang=None: words.get(text, text)
        # 一张单只出一次：同一份记录（回执重放、重交后没变）投影出同一编号、同一句
        task = _task("finished", [_doc(1, "saved", docnum="HP0000090")])
        first = [e for e in self.project(task) if e["type"] == "agent.message"]
        again = [e for e in self.project(copy.deepcopy(task)) if e["type"] == "agent.message"]
        self.assertEqual(first, again)
        self.assertEqual(len(first), 1)

    def test_the_same_record_projects_to_the_same_events_twice(self):
        task = _task("attention", [_doc(1, "saved", docnum="HP01"), _doc(2, "not_done", REASONS["batch"]),
                                   _doc(3, "not_done", REASONS["human"]), _doc(4, "queued", blocked_by="IV9 · X")],
                     uploads=[{"name": "up1", "request_key": "k1", "filename": "a.pdf", "size": 10, "batch": "OCR-1",
                               "uploaded_at": T0 + datetime.timedelta(minutes=1)}])
        states = {"up1": {"state": "reading", "pages_done": 2, "page_count": 5}}
        first, again = self.project(task, states), self.project(copy.deepcopy(task), copy.deepcopy(states))
        self.assertEqual(first, again)
        self.assertEqual(json.dumps(first, sort_keys=True), json.dumps(again, sort_keys=True))

    def test_a_queued_document_says_what_it_waits_for(self):
        """D-16（12-22 真机）：前面一张停在半路、Express 留着等人，后面的单原来只写「排队」。"""
        def line(**kw):
            task = _task("running", [_doc(1, "queued", **kw)])
            event, = [e for e in self.project(task) if e["type"] == "pearnly.progress" and e["tool_use_id"].endswith("_d" + "1")] or \
                [e for e in self.project(task) if e["type"] == "pearnly.progress" and e["label"] not in ("entering", "waiting_computer")]
            return event, self.feed.report_rows(task, lambda text: text)[1][5]

        plain, _reason = line()
        held, reason = line(reason="held_before", blocked_by="IV9 · X")
        self.assertEqual((held["label"], held["detail"], reason), ("held", "IV9 · X", "IV9 · X · operator.report.reason.unknown"))
        busy, reason = line(reason="account_busy")
        self.assertEqual((busy["label"], busy["detail"], reason), ("account_busy", "", "operator.report.reason.account_busy"))
        self.assertEqual(len({plain["id"], held["id"], busy["id"]}), 3)  # 换了说法要推得出去（只推新编号）

    def test_the_start_card_follows_the_users_first_message(self):
        """11-08 生产：资料与开始前卡片锚在建任务那一刻，排在用户第一句之前；11-09 发布前流程：单多时卡片很高，用户的话和回复被
        挤出视口；锚成「建任务 + 2 秒」时卡片是未来的时刻，页面先收到未来的「等你点开始」，后到的「本轮结束」被当成旧的丢掉，
        状态行停在「正在执行」。改：第一句发出前不出这两张卡；发出后锚在第一句（与文件）之后，不用未来的时刻；整段重放再垫在
        引擎记下的第一句之后。"""
        ids = lambda events: [e["id"] for e in events]
        fresh = self.project(_task("preparing", message_at=None))
        self.assertNotIn("pop_tk0001_start", ids(fresh))
        self.assertNotIn("pop_tk0001_sources", ids(fresh))
        self.assertEqual(self.feed.run_state(fresh)["status"], "idle")
        said = T0 + datetime.timedelta(seconds=7)
        events = self.project(_task("preparing", message_at=said))
        start = next(e for e in events if e["id"] == "pop_tk0001_start")
        self.assertGreater(start["processed_at"], self.feed._iso(said, TZ))
        self.assertLess(start["processed_at"], self.feed._iso(said + datetime.timedelta(seconds=1), TZ))
        self.assertEqual(self.feed.run_state(events)["awaiting_approval"], [])  # 只展示，不等人点（11-11）
        self.assertEqual(self.feed.run_state(events)["status"], "idle")
        up = {"name": "up1", "request_key": "k1", "filename": "a.pdf", "size": 10, "batch": "OCR-1",
              "uploaded_at": said + datetime.timedelta(seconds=1)}
        events = self.project(_task("preparing", uploads=[up], message_at=said))
        order = ids(events)
        self.assertLess(order.index("pop_tk0001_uup1"), order.index("pop_tk0001_start"))
        self.assertLess(order.index("pop_tk0001_uup1"), order.index("pop_tk0001_sources"))
        self.assertEqual(events, self.project(_task("preparing", uploads=[up], message_at=said)))
        engine = said + datetime.timedelta(seconds=3)  # 引擎记下的第一句比本站记的晚
        replay = self.feed.project(_task("preparing", message_at=said), None, TZ, engine)
        start = next(e for e in replay if e["id"] == "pop_tk0001_start")
        self.assertGreater(start["processed_at"], self.feed._iso(engine, TZ))

    def test_the_start_card_keeps_its_own_line_after_start(self):
        """11-08 生产：点开始后没收的 24 张原地回填进开始前卡片，同一批单在这里、各自的卡、结尾各出一遍。改：交单结论只写张数，
        没录成的只在它自己那一步出现。"""
        held = [_doc(n, "not_done", "choice_needed:party", done_at=T0 + datetime.timedelta(minutes=5)) for n in (1, 2)]
        answer = next(e for e in self.project(_task("attention", held))
                      if e["type"] == "user.custom_tool_result" and e.get("custom_tool_use_id") == "pop_tk0001_start")
        body = json.loads(answer["content"][0]["text"])
        self.assertEqual((body.get("not_sent"), body.get("held")), ([], 2))

    def test_upload_steps_follow_the_recognition_state(self):
        up = {"name": "up1", "request_key": "k1", "filename": "a.pdf", "size": 10, "batch": "OCR-1", "source": "f1",
              "uploaded_at": T0 + datetime.timedelta(minutes=1)}
        task = _task("preparing", uploads=[up])
        use = "pop_tk0001_uup1"
        bare = {e["id"]: e for e in self.project(task)}
        self.assertEqual((bare[use]["name"], bare[use]["input"]["filename"]), ("operator_upload", "a.pdf"))
        self.assertFalse([e for e in bare.values() if e.get("tool_use_id") == use])  # 推送时不读识别状态
        checking = self.project(task, {"up1": {"state": "reading", "pages_done": 12, "page_count": 12, "checked": 0, "to_check": 5}})
        self.assertIn(("checking_pages", 0, 5), [(e["label"], e["done"], e["total"]) for e in checking if e["type"] == "pearnly.progress"])
        reading = self.project(task, {"up1": {"state": "reading", "pages_done": 3, "page_count": 12}})
        progress = [e for e in reading if e.get("tool_use_id") == use]
        self.assertEqual([(p["type"], p["label"], p["done"], p["total"]) for p in progress],
                         [("pearnly.progress", "reading_pages", 3, 12)])
        done = self.project(task, {"up1": {"state": "done", "page_count": 2,
                                           "documents": [{"doc_id": "H-1", "ref": "IV1"}]}})
        result = next(e for e in done if e.get("tool_use_id") == use)
        self.assertEqual((result["id"], result["is_error"], json.loads(result["content"][0]["text"])["documents"][0]["doc_id"]),
                         (use + "_rdone", False, "H-1"))
        failed = next(e for e in self.project(task, {"up1": {"state": "failed", "code": "unavailable"}})
                      if e.get("tool_use_id") == use)
        self.assertEqual((failed["id"], failed["is_error"]), (use + "_rfailed", True))
        # 页面「一步的状态 = processed_at 最新的那条」：结果晚于进度
        self.assertGreater(result["processed_at"], progress[0]["processed_at"])

    def test_increments_keep_what_came_after_the_anchor_and_the_few_kinds_without_times(self):
        task = _task("running", [_doc(1, "saved"), _doc(2, "saved"), _doc(9, "queued")],
                     uploads=[{"name": "up1", "batch": "OCR-1", "uploaded_at": T0}])
        events = self.project(task, {"up1": {"state": "done", "page_count": 1, "documents": []}})
        anchor = datetime.datetime(2026, 11, 4, 2, 14, tzinfo=datetime.timezone.utc)  # 曼谷 09:14 之后（第 2 张 09:12 已过）
        later = self.feed.since(events, anchor, "pop_tk0001_u", slack=datetime.timedelta(0))
        ids = {e["id"] for e in later}
        self.assertNotIn("pop_tk0001_drow001", ids)
        self.assertFalse(any(i.startswith("pop_tk0001_drow001_r") for i in ids))
        self.assertTrue({"pop_tk0001_uup1", "pop_tk0001_uup1_rdone"} <= ids)  # 上传各步：识别状态没有时间，一律带
        self.assertTrue(any(e["type"] == "session.status_running" for e in later))
        self.assertTrue(any(e["type"] == "pearnly.progress" and not e["tool_use_id"] for e in later))
        self.assertEqual(self.feed.since(events, anchor - datetime.timedelta(hours=1), "pop_tk0001_u"), events)

    def test_a_requeued_document_closes_its_card_and_shows_progress_newer_than_the_old_result(self):
        first = _doc(1, "not_done", REASONS["human"])
        before = self.project(_task("attention", [first]))
        card = next(e for e in before if e["type"] == "agent.custom_tool_use" and e["name"] == "operator_choose")
        again = dict(first, state="queued", reason="", queued_at=first["done_at"] + datetime.timedelta(minutes=3))
        after = {e["id"]: e for e in self.project(_task("queued", [again]))}
        self.assertEqual(after[card["id"] + "_r"]["custom_tool_use_id"], card["id"])
        self.assertIn(f"ptoolrun_{card['id']}_done", after)
        old = next(e for e in before if e["type"] == "agent.tool_result" and e["tool_use_id"] == "pop_tk0001_drow001")
        fresh = [e for e in after.values() if e["type"] == "pearnly.progress" and e["tool_use_id"] == "pop_tk0001_drow001"]
        self.assertGreater(fresh[0]["processed_at"], old["processed_at"])

    def test_documents_stopped_in_one_round_share_one_card(self):
        # 12-16 用户真机：4 张票同一轮写入冒出 4 张卡、同一个框问两遍。同一轮停下的（要人选、框、选公司、一般失败、结果不明）并成一张，
        # 整批停的照旧走继续卡、不进这张
        docs = [_doc(1, "not_done", REASONS["human"]), _doc(2, "not_done", "[OPERATOR_DIALOG_CHOICE] box"),
                _doc(3, "not_done", "[OPERATOR_COMPANY_PICK] pick"), _doc(4, "not_done", REASONS["unknown"]),
                _doc(5, "not_done", REASONS["auto"])]
        events = self.project(_task("attention", docs))
        self.check_shape(events)
        cards = [e for e in events if e["type"] == "agent.custom_tool_use" and e["name"] == "operator_choose"]
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual([d["doc_id"] for d in card["input"]["docs"]], ["H-1", "H-2", "H-3", "H-4", "H-5"])
        self.assertEqual([d["reason"] for d in card["input"]["docs"]][1:4], ["dialog_choice", "company_pick", "push.result_unknown"])
        self.assertTrue(card["input"]["docs"][3]["result_unknown"])
        self.assertEqual(card["input"]["doc_id"], "H-1")  # 旧页面照第一张画
        run = [e for e in events if e["type"].startswith("session.status_")][0]
        self.assertEqual(run["stop_reason"], {"type": "requires_action", "event_ids": [card["id"]]})
        # 排在开始那一行之后
        start = next(e for e in events if e.get("name") == "operator_start")
        self.assertGreater(card["processed_at"], start["processed_at"])

    def test_a_document_stopping_later_in_the_round_joins_the_card(self):
        one = _doc(1, "not_done", REASONS["human"])
        before = self.project(_task("running", [one, _doc(2, "queued")]))
        first = next(e for e in before if e.get("name") == "operator_choose")
        after = self.project(_task("attention", [one, _doc(2, "not_done", "[OPERATOR_DIALOG_CHOICE] box")]))
        self.check_shape(after)
        cards = [e for e in after if e.get("name") == "operator_choose"]
        self.assertEqual(len(cards), 1)
        self.assertNotEqual(cards[0]["id"], first["id"])  # 页面按编号去重：换新编号才画得出并进来的那张
        self.assertEqual(len(cards[0]["input"]["docs"]), 2)
        merged = next(e for e in after if e["type"] == "user.custom_tool_result" and e["custom_tool_use_id"] == first["id"])
        self.assertEqual(json.loads(merged["content"][0]["text"]), {"merged": True})

    def test_answering_the_round_closes_its_card_and_what_is_left_gets_a_new_one(self):
        docs = [_doc(1, "not_done", REASONS["unknown"]), _doc(2, "not_done", REASONS["human"])]
        card = next(e for e in self.project(_task("attention", docs)) if e.get("name") == "operator_choose")
        handed = dict(docs[1], state="queued", reason="", queued_at=docs[1]["done_at"] + datetime.timedelta(minutes=2))
        after = self.project(_task("queued", [docs[0], handed]))
        self.check_shape(after)
        closed = next(e for e in after if e["type"] == "user.custom_tool_result" and e["custom_tool_use_id"] == card["id"])
        self.assertEqual(json.loads(closed["content"][0]["text"]), {"answered": True})
        left = [e for e in after if e.get("name") == "operator_choose"]
        self.assertEqual([d["doc_id"] for d in left[0]["input"]["docs"]], ["H-1"])
        # 剩下那张的卡不与交回前出过的编号重名（那些页面已收掉，重名就画不出来）
        self.assertNotEqual(left[0]["id"], card["id"])
        self.assertNotEqual(left[0]["id"], "pop_tk0001_round_" + str(self.feed._ms(docs[0]["done_at"])))

    def test_the_card_closes_when_its_last_document_was_checked_rather_than_handed_back(self):
        # 卡的编号来自最后停下那张；那张是结果不明、核对成已入账（不交回），另一张交回：这张卡照样收口（别的页签不再挂着等）
        docs = [_doc(1, "not_done", REASONS["human"]), _doc(2, "not_done", REASONS["unknown"])]
        card = next(e for e in self.project(_task("attention", docs)) if e.get("name") == "operator_choose")
        handed = dict(docs[0], state="queued", reason="", queued_at=docs[1]["done_at"] + datetime.timedelta(minutes=2))
        after = self.project(_task("queued", [handed, dict(docs[1], state="saved", reason="")]))
        self.check_shape(after)
        self.assertFalse([e for e in after if e.get("name") == "operator_choose"])
        closed = next(e for e in after if e["type"] == "user.custom_tool_result" and e["custom_tool_use_id"] == card["id"])
        self.assertEqual(json.loads(closed["content"][0]["text"]), {"answered": True})

    def test_a_document_done_in_the_same_save_does_not_close_the_live_card(self):
        # 同一次保存里一张已入账、一张停下（两张停下时刻相同）：已入账那张的收口不能把正在等的卡收掉
        docs = [_doc(1, "saved"), _doc(2, "not_done", REASONS["human"])]
        docs[0]["done_at"] = docs[1]["done_at"]
        events = self.project(_task("attention", docs))
        card = next(e for e in events if e.get("name") == "operator_choose")
        self.assertFalse([e for e in events if e["type"] == "user.custom_tool_result" and e["custom_tool_use_id"] == card["id"]])

    def test_a_resumed_batch_closes_the_resume_card(self):
        stuck = [_doc(1, "not_done", REASONS["batch"]), _doc(2, "not_done", REASONS["stopped"])]
        before = self.project(_task("stopped", stuck))
        card = next(e for e in before if e["type"] == "agent.custom_tool_use" and e["name"] == "operator_resume")
        self.assertEqual((card["name"], card["input"]["reason"], card["input"]["doc_ids"]),
                         ("operator_resume", "login_missing", ["H-1", "H-2"]))
        moved = [dict(d, state="queued", reason="", queued_at=d["done_at"] + datetime.timedelta(minutes=9)) for d in stuck]
        after = {e["id"]: e for e in self.project(_task("queued", moved))}
        self.assertEqual(after[card["id"] + "_r"]["type"], "user.custom_tool_result")
        # 收成一行写人点的是哪个按钮（用户 12-24）：这张卡自己的「继续」不带，新卡上的「写入」带 ``by``
        said = lambda events: json.loads(events[card["id"] + "_r"]["content"][0]["text"])  # noqa: E731
        self.assertEqual(said(after), {"resumed": True})
        written = {e["id"]: e for e in self.project(_task("queued", [dict(d, handed_by="write") for d in moved]))}
        self.assertEqual(said(written), {"resumed": True, "by": "write"})

    def test_a_document_left_out_by_stop_says_stopped_like_the_card_above(self):
        """用户 12-24：点了停止没录的那张，收尾句、报告与上方的卡同一个词；原来落到「需要处理」。"""
        docs = self.feed._docs(_task("attention", [_doc(1, "not_done", REASONS["stopped"])]))
        self.assertIn("operator.end.stopped", self.feed.end_text(docs, "attention", lambda text: "{0}|{1}" if text == "operator.end.not_done" else text))
        self.assertEqual(self.feed._reason_text("stopped", str), "operator.end.stopped")

    def waiting(self, page, task):
        """一直开着的页面（事件按编号去重、先到的为准）上此刻等人的卡：``[(工具名, input)]``。哪几张还开着以状态事件的名单为准（页面
        `reducer.ts` 的 ``withListedCards``：名单里没有的收掉，收掉过又列回来的重新打开）；后面还有一张开着的、含同几张单的卡就让位
        （`operator-shared.ts` 的 ``laterRound``）。"""
        events = self.project(task)
        for event in events:
            page.setdefault(event["id"], event)
        status = [e for e in events if e["type"] in ("session.status_idle", "session.status_running")][-1]
        live = status.get("operator_cards") or status.get("stop_reason", {}).get("event_ids") or []
        cards = sorted((e for e in page.values() if e.get("name") in ("operator_choose", "operator_resume")
                        and e["type"] == "agent.custom_tool_use" and e["id"] in live), key=lambda e: e["processed_at"])
        ids = lambda e: {d["doc_id"] for d in e["input"].get("docs", [])} | set(  # noqa: E731
            e["input"].get("doc_ids") or e["input"].get("stopped", {}).get("doc_ids") or [])
        return [(e["name"], e["input"]) for n, e in enumerate(cards) if not any(ids(e) & ids(later) for later in cards[n + 1:])]

    def test_a_late_receipt_leaves_the_card_of_the_other_document(self):
        """D-78：第一张等人处理，第二张结果不明、并成一张新卡，再由迟到的回执补成已入账：第一张那张卡还在（开着的页面、刚打开的页面）。"""
        first, second = _doc(1, "not_done", REASONS["human"]), _doc(2, "not_done", REASONS["unknown"])
        second["done_at"] = first["done_at"] + datetime.timedelta(minutes=2)
        page = {}
        for docs, status, want in (([first, dict(second, state="queued", reason="", done_at=None)], "running", ["H-1"]),
                                   ([first, second], "attention", ["H-1", "H-2"]),
                                   ([first, dict(second, state="saved", reason="", docnum="RR1")], "attention", ["H-1"])):
            for seen in (page, {}):
                self.assertEqual([[d["doc_id"] for d in given["docs"]] for _name, given in self.waiting(seen, _task(status, docs))], [want])

    def test_documents_waiting_for_a_person_and_stopped_ones_share_one_card(self):
        """12-23：点停止后一张结果不明、两张已停止，原来同时出【重试】【继续】两张待答卡。并成一张；点哪个按钮，另一段留着；一直开着的
        页面与刚打开的页面都只有一张。先后停下、同一次保存里停下都算。"""
        later = datetime.timedelta(minutes=1)
        for gap in (0, 3, -3):
            with self.subTest(gap=gap):
                lost, *halted = [_doc(1, "not_done", REASONS["unknown"]), _doc(2, "not_done", REASONS["stopped"]),
                                 _doc(3, "not_done", REASONS["stopped"])]
                at = lost["done_at"] + datetime.timedelta(minutes=10)
                lost["done_at"] = at
                for doc in halted:
                    doc["done_at"] = at + datetime.timedelta(minutes=gap)
                back = lambda doc, n: dict(doc, state="queued", reason="", queued_at=at + datetime.timedelta(minutes=4) + n * later)  # noqa: E731

                def look(page, task, want):
                    self.check_shape(self.project(task))
                    for seen in (page, {}):  # 一直开着的、刚打开的
                        cards = self.waiting(seen, task)
                        self.assertEqual([(name, [d["doc_id"] for d in given.get("docs", [])] or given["doc_ids"],
                                           given.get("stopped", {}).get("doc_ids")) for name, given in cards], want)

                both = [("operator_choose", ["H-1"], ["H-2", "H-3"])]
                asked, resume = [("operator_choose", ["H-1"], None)], [("operator_resume", ["H-2", "H-3"], None)]
                # 先点【继续】：只剩等人处理的那张；它再停下又并回来
                page = {}
                self.waiting(page, _task("running", [lost, *[dict(d, state="queued", reason="", done_at=None) for d in halted]]))
                look(page, _task("attention", [lost, *halted]), both)
                card = next(e for e in page.values() if e.get("name") == "operator_choose" and e["input"].get("stopped"))
                self.assertEqual((card["input"]["stopped"]["reason"], [d["doc_id"] for d in card["input"]["stopped"]["docs"]]),
                                 ("stopped", ["H-2", "H-3"]))
                moved = [back(d, 0) for d in halted]
                look(page, _task("queued", [lost, *moved]), asked)
                again = [dict(d, state="not_done", reason=REASONS["stopped"], done_at=d["queued_at"] + later) for d in moved]
                look(page, _task("attention", [lost, *again]), both)
                # 先处理等人的那张：已停止的留着、照样能继续；它又停下时并回一张
                page = {}
                look(page, _task("attention", [lost, *halted]), both)
                handed = back(lost, 0)
                look(page, _task("queued", [handed, *halted]), resume)
                once = dict(handed, state="not_done", reason=REASONS["unknown"], done_at=handed["queued_at"] + later)
                look(page, _task("attention", [once, *halted]), both)
                handed = back(once, 3)
                look(page, _task("queued", [handed, *halted]), resume)
                look(page, _task("queued", [handed, *[back(d, 4) for d in halted]]), [])
                # 结果不明的核对成已入账（不交回）：已停止的留着
                page = {}
                look(page, _task("attention", [lost, *halted]), both)
                look(page, _task("attention", [dict(lost, state="saved", reason="", done_at=at + 5 * later), *halted]), resume)

    def test_stopped_documents_are_not_offered_while_the_rest_is_still_being_entered(self):
        """整批停的那几张在别的单还没录完、人也没交回过什么时不出（同原来）：只有等人处理的那张。"""
        docs = [_doc(1, "not_done", REASONS["human"]), _doc(2, "not_done", REASONS["stopped"]), _doc(3, "queued")]
        cards = self.waiting({}, _task("running", docs))
        self.assertEqual([(name, "stopped" in given) for name, given in cards], [("operator_choose", False)])

    def test_old_tasks_without_times_still_project_in_order(self):
        # R5：旧任务的子表没有时间：按开始时刻加序号排
        docs = [dict(_doc(n, "saved"), queued_at=None, done_at=None) for n in (1, 2, 3)]
        events = self.project(_task("finished", docs, finished_at=T0 + datetime.timedelta(hours=1)))
        self.check_shape(events)
        steps = [e["input"]["n"] for e in events if e["type"] == "agent.tool_use" and e["name"] == "operator_document"]
        self.assertEqual(steps, [1, 2, 3])


class DetailTests(unittest.TestCase):
    """代录停下的说明：整段记在单据行；上卡的只有账本自己的话、查不到的码与停在哪一步（12-22 起模型的话不上卡）。CC 回执
    ``[OPERATOR_X] ai: <结论> · <步骤>: <问题>`` 整段记在单据行，单据结果、停下等人的卡片、整批停的卡片都带 ``detail``（可能为空）；
    旧版 CC 开头的本机截图路径不给页面；产品自己的原因码没有说明。"""

    def setUp(self):
        self.tasks, self.feed, self.state = _env(self)

    def stopped(self, reason):
        made = self.tasks.create("CO-1", "2026-10", "Siam")
        self.tasks.attach(made["name"], [{"doc_id": "H-1", "status": "sent"}], {}, "CCD-1", None)
        self.state["statuses"] = {"H-1": {"state": "not_done", "reason": reason}}
        self.tasks.settle(made["name"])
        task = self.state["db"][made["name"]]
        return task, self.feed.project(task, None, TZ)

    def test_the_whole_ai_conclusion_reaches_the_document_result_and_the_card(self):
        conclusion = "ai: 未能打开「RR - ซื้อเงินเชื่อ」单据窗口，已停止操作。\n" + "已尝试按 Alt 打开菜单。" * 120 + " · form_open: 画面不对"
        self.assertGreater(len(conclusion), 1400)
        task, events = self.stopped("[OPERATOR_UNKNOWN_SCREEN] " + conclusion)
        self.assertEqual(task["documents"][0]["reason"], "[OPERATOR_UNKNOWN_SCREEN] " + conclusion)
        card = next(e for e in events if e.get("name") == self.feed.CHOOSE)
        # 模型的话不上卡（12-22：与事实不符、不随用户语言）；卡上是产品那一句 + 停在哪一步，整段原文只留在单据行
        self.assertEqual((card["input"]["reason"], card["input"]["detail"]), ("unknown_screen", ""))
        self.assertEqual(card["input"]["stop"], {"step": "menu"})
        # 卡上照产品那一句说原因（11-16 真机 H5：卡上只有「重试」不说为什么）
        self.assertEqual(card["input"]["reason_text"], "words:[OPERATOR_UNKNOWN_SC")
        result = next(e for e in events if e["type"] == "agent.tool_result" and "_rnot_done_" in e["id"])
        self.assertEqual(json.loads(result["content"][0]["text"])["detail"], "")

    def test_the_model_is_not_given_the_words_of_the_entry_model(self):
        said = "[OPERATOR_UNKNOWN_SCREEN] ai: 菜单下没有这张单据 · form_open: screen wrong: x"
        self.assertEqual(self.feed.model_reason(said), "[OPERATOR_UNKNOWN_SCREEN]")
        self.assertEqual(self.feed.model_reason("[OPERATOR_ITEM_MISSING] PN00001"), "[OPERATOR_ITEM_MISSING] PN00001")
        for other in ("choice_needed:party", "[STOCK_INSUFFICIENT] A@01 need 1 have 0", ""):
            self.assertEqual(self.feed.model_reason(other), other)
        self.assertEqual(self.feed.model_reason(None), "")

    def test_a_stopped_document_says_it_was_stopped(self):
        self.assertEqual(self.feed.reason_line("[OPERATOR_STOPPED]", str), "operator.end.stopped")
        # 半截单（12-26）：后面带要人去 Express 里做什么
        self.assertEqual(self.feed.reason_line("[OPERATOR_PARTIAL_SAVED] HP1", str),
                         "operator.report.reason.partial_saved · operator.report.next.partial_saved")
        # 付款方式挂银行户头的（CC 说明以 bank ledger 开头）另带核对银行流水；别的原因碰巧有这几个字不算
        self.assertEqual(self.feed.next_step("[OPERATOR_PARTIAL_SAVED] bank ledger · HP1"), "partial_saved_bank")
        self.assertEqual(self.feed.next_step("[OPERATOR_PARTIAL_SAVED] HP1 bank ledger"), "partial_saved")
        self.assertEqual(self.feed.next_step("[OPERATOR_UNKNOWN_SCREEN] bank ledger"), "")

    def test_only_what_express_shows_is_said_not_the_program_s_own_notes(self):
        """D-288（12-31 真机，人换了公司）：对话里露出选公司那一步的内部记录；1.12.83 及以前的 CC 这样报，服务端也滤掉。"""
        shown = "บริษัท ก (P:\\69EXP\\TEST2) by BIT"
        for raw, said in (
                (shown + " | {'ok': True, 'row': 43, 'search': 'skipped', 'name': '9.บริษัท ข'} | wanted P:\\69EXP\\TEST", shown),
                (shown + " | {'ok': True, 'row': 43, 'name': '9.บริษัท", shown),   # 截断过的
                ("book files held in another account set | {'row': 1, 'name': 'บริษัท ข'} | wanted P:\\x", ""),
                (shown + " | wanted P:\\บัญชี\\TEST | press: ปุ่ม | book holders: none บัญชี", shown),   # 账套路径本身带泰文
                (shown, shown)):
            self.assertEqual(self.feed.reason_detail("[OPERATOR_COMPANY_MISMATCH] " + raw), said)
        self.assertEqual(self.feed.reason_detail("[OPERATOR_UNKNOWN_SCREEN] express shows P:\\บัญชี | wanted P:\\x | book holders: none"), "P:\\บัญชี")
        self.assertEqual(self.feed.reason_detail("[OPERATOR_ITEM_MISSING] A | B"), "A | B")   # 查不到的码原样给

    def test_an_old_computer_s_screenshot_path_is_not_shown_and_product_codes_have_no_detail(self):
        old = "[OPERATOR_UNKNOWN_SCREEN] C:\\Users\\skin3\\AppData\\Local\\CC\\operator\\b1\\need-human.png · form_open: ai: 没打开"
        self.assertEqual(self.feed.reason_detail(old), "")
        # 模型写的话、步骤诊断都不上卡；AI 没接上 / 没给答案整段是诊断
        real = ("[OPERATOR_UNKNOWN_SCREEN] ai: 未能达成目标，停止操作。原因：菜单下没有这张单据。 · "
                "form_open: screen wrong: 已打开的是 IO - ขายเงินเชื่อ-OTHER-IO 窗口")
        self.assertEqual(self.feed.reason_detail(real), "")
        self.assertEqual(self.feed.stop_at(real), {"step": "menu"})
        for none in ("ai not connected · form_open: x", "ai unavailable: http 502 · line1: y", "ai gave no answer · z: q"):
            self.assertEqual(self.feed.reason_detail("[OPERATOR_UNKNOWN_SCREEN] " + none), "")
        self.assertEqual(self.feed.reason_detail("[OPERATOR_LOGIN_MISSING] no login"), "")
        # 账本自己的话（弹窗原文，去掉按钮字）与查不到的码照给；12-20 真机：查找框只有按钮字，等于没有说明
        for raw, shown in (("[OPERATOR_ITEM_MISSING] ตกลง ยกเลิก ค้นหา", ""), ("[OPERATOR_ITEM_MISSING] PN00001", "PN00001"),
                           ("[OPERATOR_NEGATIVE_STOCK] PN00002 · 01 · 5 > 1", "PN00002 · 01 · 5 > 1"),
                           ("[OPERATOR_PERIOD_OUTSIDE] Message#. 70 วันที่ไม่อยู่ในงวด &ตกลง", "Message#. 70 วันที่ไม่อยู่ในงวด"),
                           ("[OPERATOR_UNKNOWN_SCREEN] ai: 说了什么 · line2.qty: unknown dialog: ยอดไม่ตรง &ตกลง", "ยอดไม่ตรง"),
                           ("[OPERATOR_LEFT_OPEN] unknown_screen: ai: ภาษาไทย", ""),
                           ("[OPERATOR_MENU_CHOICE] IV: ขายเงินเชื่อ-A | ขายเงินเชื่อ-B", "")):
            self.assertEqual(self.feed.reason_detail(raw), shown, raw)
        self.assertEqual(self.feed.stop_at("[OPERATOR_UNKNOWN_SCREEN] stopped · line2.qty: lookup box"), {"step": "line", "line": 2})
        self.assertEqual(self.feed.stop_at("[OPERATOR_UNKNOWN_SCREEN] ai: x · header.วันที่: y"), {"step": "header"})
        self.assertEqual(self.feed.stop_at("[OPERATOR_ITEM_MISSING] PN00001"), {})
        for code in ("needs_choice", "push.result_unknown", ""):
            self.assertEqual(self.feed.reason_detail(code), "")
        _task, events = self.stopped("[OPERATOR_LOGIN_MISSING] " + "登录" * 400)
        card = next(e for e in events if e.get("name") == self.feed.RESUME)
        self.assertEqual(card["input"]["detail"], "")


class StampTests(unittest.TestCase):
    def setUp(self):
        self.tasks, self.feed, self.state = _env(self)

    def test_times_follow_what_changed_against_the_stored_rows(self):
        now = T0 + datetime.timedelta(minutes=10)
        doc = _task("queued", [])
        doc.documents = [_Row(doc_id="H-1", state="queued"), _Row(doc_id="H-2", state="not_done", reason="needs_choice")]
        self.feed.stamp(doc, {}, now)
        self.assertEqual([(r.queued_at, r.done_at) for r in doc.documents], [(now, None), (now, now)])
        doc.documents[0].name, doc.documents[1].name = "a", "b"
        stored = {"a": _Row(state="queued", reason="", docnum=""), "b": _Row(state="not_done", reason="needs_choice")}
        later = now + datetime.timedelta(minutes=5)
        doc.documents[0].state, doc.documents[0].docnum = "saved", "HP01"
        self.feed.stamp(doc, stored, later)
        self.assertEqual((doc.documents[0].done_at, doc.documents[1].done_at), (later, now))  # 没变的不动
        stored = {"a": _Row(state="saved", reason="", docnum="HP01"), "b": _Row(state="not_done", reason="needs_choice")}
        doc.documents[1].state, doc.documents[1].reason = "queued", ""  # 交回队列：新的排队时刻，上一轮的结论时刻留着
        again = later + datetime.timedelta(minutes=1)
        self.feed.stamp(doc, stored, again)
        self.assertEqual((doc.documents[1].queued_at, doc.documents[1].done_at), (again, now))
        stored["b"] = _Row(state="queued", reason="")
        doc.documents[1].state = "saved"
        end = again + datetime.timedelta(minutes=1)
        self.feed.stamp(doc, stored, end)
        self.assertEqual(doc.documents[1].done_at, end)
        # 结论变了（结果不明核对成已入账）也记
        stored["b"] = _Row(state="not_done", reason="push.result_unknown")
        doc.documents[1].state, doc.documents[1].done_at = "saved", now
        self.feed.stamp(doc, stored, end)
        self.assertEqual(doc.documents[1].done_at, end)


class LifecycleTests(unittest.TestCase):
    """一个任务从建到收尾：业务调用不变；保存时只推会话主人、只推新出现的事件；停止；回执入口；报告；权限。"""

    def setUp(self):
        self.tasks, self.feed, self.state = _env(self)

    def tick(self, minutes=1):
        self.state["now"] = self.state["now"] + datetime.timedelta(minutes=minutes)

    def run_task(self, tasks):
        state = self.state
        made = tasks.create("CO-1", "2026-10", "Siam")
        name = made["name"]
        self.tick()
        tasks.attach(name, [{"doc_id": "H-1", "status": "sent"}, {"doc_id": "H-2", "status": "sent"},
                            {"doc_id": "H-3", "status": "needs_choice"}], {"H-1": "purchase"}, "CCD-1", None)
        self.tick()
        tasks.mark_running(name)
        self.tick()
        state["statuses"] = {"H-1": {"state": "saved", "docnum": "HP01"},
                             "H-2": {"state": "not_done", "reason": "[OPERATOR_LOGIN_MISSING] no login"}}
        tasks.settle(name)
        self.tick()
        tasks.answer(name, "H-3", [{"kind": "party", "subject": "S", "value": "new", "label": "S"}])
        self.tick()
        state["statuses"] = {"H-3": {"state": "saved", "docnum": "HP03"}}
        tasks.settle(name)
        self.tick()
        tasks.resume(name)
        self.tick()
        state["statuses"] = {"H-2": {"state": "saved", "docnum": "HP02"}}
        tasks.settle(name)
        return name

    def test_a_task_from_start_to_finish_calls_the_product_exactly_as_before(self):
        name = self.run_task(self.tasks)
        self.assertEqual(self.tasks.read(name)["status"], "finished")
        # 改造前（3d46f2ae0 的 tasks.py）同一过程逐字记下的调用；改造只加时间与事件，不改交单与回执
        self.assertEqual(self.state["calls"], [
            # 11-08 生产事故起：交单时先问一次单号与对方（当场停下的单原来一直没有，任务卡只能写内部编号），只读，不交单
            ("status", "CO-1", ["H-1", "H-2", "H-3"]),
            ("status", "CO-1", ["H-1", "H-2"]),
            # 批次信息带任务号（A 线 11-12：产品按任务会话的本对话账套写），其余逐字不变
            ("submit", "CO-1", ["H-3"], {"id": name, "total": 1, "start_at": 0, "task": name, "book": ""}, "CCD-1",
             {"H-3": [{"kind": "party", "subject": "S", "value": "new", "label": "S"}]}),
            ("status", "CO-1", ["H-3"]),
            ("submit", "CO-1", ["H-2"], {"id": name, "total": 1, "start_at": 0, "task": name, "book": ""}, "CCD-1", {}),
            ("status", "CO-1", ["H-2"]),
        ])

    def test_every_save_pushes_only_new_events_to_the_owner_of_the_conversation(self):
        name = self.run_task(self.tasks)
        chat = sys.modules["pearnly_core.assistant.contracts"]
        pushed = [(m, user, after) for event, m, user, after in self.state["pushed"] if event == chat.REALTIME_EVENT]
        self.assertTrue(pushed)
        self.assertEqual({(m["session_id"], user, after) for m, user, after in pushed}, {(f"op_{name}", "a@example.com", True)})
        ids = [m["event"]["id"] for m, _u, _a in pushed]
        import collections
        twice = [i for i, n in collections.Counter(ids).items() if n > 1]
        # 只推这次新出现的：同一条只在它消失后又出现时再推一次（整批停的「继续」卡片在别的单重交、任务回到等电脑空闲时
        # 不在投影里，那几张录完又回来；页面按编号去重）
        self.assertEqual(sorted(twice), sorted([i for i in twice if f"pop_{name}_resume_" in i]))
        self.assertLessEqual(len(twice), 2)
        # 推过的事件 ⊆ 最后的整段投影 + 中途的（等人的卡片、进度）：最终整段里的单据结果都推过
        final = self.feed.project(self.state["frappe"].get_doc(TASK, name), None, TZ)
        results = {e["id"] for e in final if e["type"] == "agent.tool_result" and "_drow" in e["id"]}
        self.assertTrue(results <= set(ids))
        self.assertTrue(any(i.startswith(f"pop_{name}_resume_") for i in ids))
        self.assertTrue(any(i.endswith("_r") and f"pop_{name}_resume_" in i for i in ids))  # 继续后那张卡收口

    def test_the_step_row_carries_the_product_s_words_for_its_own_codes(self):
        """D-253：步骤行由页面按码取词，产品写账那一套的码它不认识，只写「需要处理」：结果里带服务端的那一句。代录自己的码照旧由页面说。"""
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": f"H-{n}", "status": "sent"} for n in range(1, 4)], {}, "CCD-1", None)
        self.state["statuses"] = {"H-1": {"state": "not_done", "reason": REASONS["product"]}, "H-2": {"state": "not_done", "reason": REASONS["human"]},
                                  "H-3": {"state": "not_done", "reason": "cc_desktop.result_unknown"}}
        self.tasks.settle(name)
        rows = [json.loads(e["content"][0]["text"]) for e in self.feed.project(self.tasks._own(name)) if e["type"] == "agent.tool_result" and "_drow" in e["id"]]
        self.assertEqual([row.get("message") for row in rows], ["words:" + REASONS["product"][:20], None, None])

    def test_the_result_card_reads_the_same_rows_as_the_steps(self):
        """D-35：引导结果卡取任务的单据行（同步骤行、收尾那句）；没定下来的不给；别人的对话读不到。"""
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": f"H-{n}", "status": "sent"} for n in range(1, 6)], {}, "CCD-1", None)
        self.state["statuses"] = {"H-1": {"state": "saved", "docnum": "RR1"}, "H-2": {"state": "not_done", "reason": REASONS["human"]},
                                  "H-3": {"state": "not_done", "reason": "cc_desktop.result_unknown"},
                                  "H-4": {"state": "not_done", "reason": REASONS["human"], "docnum": "RR4"}, "H-5": {"state": "queued"}}
        self.tasks.settle(name)
        ids = [f"H-{n}" for n in range(1, 6)]
        reason = self.feed._reason_text("party_missing", lambda text: text)
        self.assertEqual(self.feed.outcomes(f"op_{name}", ids), {
            "H-1": {"status": "entered", "docnum": "RR1"}, "H-2": {"status": "failed", "reason_text": reason},
            "H-3": {"status": "unconfirmed", "reason_text": "words:cc_desktop.result_un"},
            "H-4": {"status": "failed", "reason_text": f"{reason} RR4"}})
        self.assertEqual(self.feed.outcomes(f"op_{name}", ["H-1"]), {"H-1": {"status": "entered", "docnum": "RR1"}})
        self.assertEqual((self.feed.outcomes("", ids), self.feed.outcomes(f"op_{name}", [])), ({}, {}))
        # 录进了另一本账套的（D-252）：结果卡同样写明哪本、几号
        self.state["statuses"] = {"H-5": {"state": "not_done", "reason": "cc_desktop.result_unknown", "elsewhere": {"docnum": "HP0000334", "book": "69EXP\\TEST"}}}
        self.tasks.settle(name)
        self.feed._ = lambda text, lang=None: {"operator.wrote_elsewhere": "已录入账套 {1}，单号 {0}", "operator.not_in_the_selected_book": "所选账套中没有此单"}.get(text, text)
        self.assertTrue(self.feed.outcomes(f"op_{name}", ["H-5"])["H-5"]["reason_text"].endswith("已录入账套 69EXP\\TEST，单号 HP0000334"))
        self.state["frappe"].session.user = "b@example.com"
        self.assertEqual(self.feed.outcomes(f"op_{name}", ids), {})

    def test_the_waiting_card_keeps_its_number_once_the_others_are_entered(self):
        """D-36（12-23 真机）：一张待处理、一张已停止，点继续、录成后，待处理那张卡的编号变回已收掉的那个，页面当成答过。"""
        for first, second in ((REASONS["human"], REASONS["stopped"]), (REASONS["stopped"], REASONS["human"])):
            with self.subTest(first=first):
                self.setUp()
                name = self.tasks.create("CO-1", "2026-10")["name"]
                self.tasks.attach(name, [{"doc_id": d, "status": "sent"} for d in ("H-1", "H-2")], {}, "CCD-1", None)
                seen = lambda: self.feed.project(self.state["frappe"].get_doc(TASK, name), None, TZ)  # noqa: E731
                self.tick()
                self.state["statuses"] = {"H-1": {"state": "not_done", "reason": first}}
                self.tasks.settle(name)
                self.tick()
                self.state["statuses"]["H-2"] = {"state": "not_done", "reason": second}
                self.tasks.settle(name)
                self.tick()
                halted = "H-1" if first == REASONS["stopped"] else "H-2"
                self.state["statuses"][halted] = {"state": "queued"}
                self.tasks.resume(name)
                running = next(e for e in seen() if e["type"] == "session.status_running")
                self.tick()
                self.state["statuses"][halted] = {"state": "saved", "docnum": "RR1"}
                self.tasks.settle(name)
                self.assertEqual(self.feed.awaiting(seen()), running["operator_cards"])
                self.assertEqual(len(running["operator_cards"]), 1)

    def test_continue_pressed_twice_hands_in_once(self):
        """确定 / 点继续后页面还没换掉旧卡的那一两秒里再点一次【继续】：不会多交一件（主会话 12-23 要求坐实）。"""
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": "H-1", "status": "sent"}], {}, "CCD-1", None)
        self.tick()
        self.state["statuses"] = {"H-1": {"state": "not_done", "reason": REASONS["stopped"]}}
        self.tasks.settle(name)
        self.tick()
        self.state["statuses"] = {"H-1": {"state": "queued"}}
        self.state["calls"].clear()
        self.tasks.resume(name)
        for _again in range(2):
            with self.assertRaises(_Throw):
                self.tasks.resume(name)
        self.assertEqual([call[2] for call in self.state["calls"] if call[0] == "submit"], [["H-1"]])

    def test_stop_is_handed_to_the_computer_only_while_the_task_is_queued_or_running(self):
        name = self.tasks.create("CO-1", "2026-10")["name"]
        # 准备中没有可停的：不交给电脑，只记下时刻——正在交的那一趟交完才存，靠它收回（D-223）
        self.assertEqual(self.tasks.push_control(name, "stop", [])["queued"], [])
        self.assertEqual(self.tasks.take_controls(name), [])
        self.tick()
        self.tasks.attach(name, [{"doc_id": "H-1", "status": "sent"}], {}, "CCD-1", None)
        out = self.tasks.push_control(name, "stop", [])
        self.assertEqual(([(c["action"], c["doc_id"]) for c in out["queued"]], out["computer"]), ([("stop", "")], "CCD-1"))
        self.assertEqual([c["action"] for c in self.tasks.take_controls(name)], ["stop"])
        with self.assertRaises(_Throw):
            self.tasks.push_control(name, "delete", ["H-1"])
        self.assertNotIn("stop", self.tasks.CONTROL_ACTIONS)  # 给模型的工具照旧只有跳过 / 重做

    def test_what_was_stopped_can_still_be_resumed_after_another_document_was_handed_back(self):
        """12-23：等人处理的单与已停止的单在同一张卡上：先点了【重试】、它又排上了，剩下已停止的照样能【继续】，只交那几张；再点一次不交。"""
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": doc, "status": "sent"} for doc in ("H-1", "H-2", "H-3")], {}, "CCD-1", None)
        self.state["statuses"] = {"H-1": {"state": "not_done", "reason": REASONS["human"]},
                                  **{doc: {"state": "not_done", "reason": REASONS["stopped"]} for doc in ("H-2", "H-3")}}
        later = lambda: self.state.update(now=self.state["now"] + datetime.timedelta(minutes=1))  # noqa: E731
        later()
        self.tasks.settle(name)
        later()
        self.tasks.answer(name, "H-1", [])
        self.state["statuses"] = {doc: {"state": "queued"} for doc in ("H-1", "H-2", "H-3")}
        self.state["calls"].clear()
        later()
        self.tasks.resume(name)
        self.assertEqual([call[2] for call in self.state["calls"] if call[0] == "submit"], [["H-2", "H-3"]])
        with self.assertRaises(_Throw):
            self.tasks.resume(name)

    def test_receipts_queue_one_refresh_per_task_that_can_still_change(self):
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": "H-1", "status": "sent"}], {}, "CCD-1", None)
        done = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(done, [{"doc_id": "H-9", "status": "sent"}], {}, "CCD-1", None)
        self.state["statuses"] = {"H-9": {"state": "saved"}}
        self.tasks.settle(done)
        self.feed.receipt("H-1")
        self.feed.receipt(["H-9", "nope"])
        self.assertEqual([(m, kw["task"], kw["job_id"], kw["deduplicate"]) for m, kw in self.state["enqueued"]],
                         [(self.feed.RECEIPT_JOB, name, f"pearnly-operator-feed:{name}", True)])  # 经共用 enqueue_latest 提交后去重排
        # 后台以任务主人身份收尾（同页面的 task_settle）
        self.state["frappe"].session.user = "Administrator"
        self.state["statuses"] = {"H-1": {"state": "saved"}}
        self.feed.refresh(name)
        self.assertEqual((self.state["frappe"].session.user, self.tasks.read(name)["status"]), ("a@example.com", "finished"))

    def test_only_the_owner_reads_the_task_events_and_report(self):
        name = self.tasks.create("CO-1", "2026-10")["name"]
        row = _Row(operator_task=name, user="a@example.com")
        self.assertEqual(self.feed.events(row), [])  # 第一句还没发出：还没有卡片
        self.assertTrue(self.tasks.message_sent(name))
        self.assertFalse(self.tasks.message_sent(name))  # 只记第一句
        self.assertTrue(self.feed.events(row))
        self.state["frappe"].session.user = "b@example.com"
        self.assertEqual(self.feed.events(_Row(operator_task=name, user="b@example.com")), [])
        with self.assertRaises(DoesNotExistError_):
            self.feed.report(name)

    def test_the_report_has_the_same_columns_as_the_page_export(self):
        name = self.run_task(self.tasks)
        frappe = self.state["frappe"]
        doc = frappe.get_doc(TASK, name)
        doc.documents[1].update(state="not_done", reason="[OPERATOR_PARTY_MISSING] x", voided_docnum="HP77")
        rows = self.feed.report_rows(doc, lambda key: key)
        self.assertEqual(rows[0], [f"operator.report.column.{k}" for k in ("ref", "party", "total", "status", "number",
                                                                          "reason", "time")])
        self.assertEqual(rows[1][3:6], ["operator.report.state.saved", "HP01", "operator.report.match"])
        self.assertEqual(rows[2][3], "operator.report.state.notDone")
        self.assertEqual(rows[2][5], "operator.report.reason.party_missing · operator.report.voided")
        self.feed.report(name)
        body = frappe.response["filecontent"].decode("utf-8")
        self.assertTrue(body.startswith("﻿"))
        self.assertEqual((frappe.response["type"], frappe.response["filename"]), ("download", "Siam 2026-10.csv"))
        self.assertEqual(len(body.strip().split("\r\n")), 4)
        tsv = (CORE / "i18n/messages.tsv").read_text(encoding="utf-8")
        keys = {line.split("\t")[4] for line in tsv.splitlines() if line.count("\t") >= 4}
        mod = sys.modules["pearnly_core.express_operator.contracts"]
        wanted = ({f"operator.report.column.{k}" for k in self.feed.REPORT_COLUMNS}
                  | {f"operator.report.state.{v}" for v in self.feed.STATE_KEY.values()}
                  | {f"operator.report.reason.{code}" for code in mod.REASONS}
                  | {"operator.report.reason.unknown", "operator.report.reason.result_unknown", "operator.report.match",
                     "operator.report.mismatch", "operator.report.voided"})
        self.assertEqual(wanted - keys, set())  # 每个用到的词条都在术语表里（四种语言）


class PatchTests(unittest.TestCase):
    def setUp(self):
        self.tasks, self.feed, self.state = _env(self)

    def test_old_tasks_get_one_conversation_each_and_running_it_again_adds_none(self):
        frappe = self.state["frappe"]
        for _ in range(3):
            self.tasks.create("CO-1", "2026-10")
        first = sorted(self.state["db"])[0]
        self.state["db"][first]["session_id"] = ""  # 旧任务：没有会话
        self.state["sessions"][:] = [s for s in self.state["sessions"] if s["operator_task"] != first]
        second = sorted(self.state["db"])[1]
        self.state["db"][second]["session_id"] = "sesn_typed"  # 在任务里打过字的（对话框甲建的会话）
        self.state["sessions"][:] = [s for s in self.state["sessions"] if s["operator_task"] != second]
        self.state["sessions"].append(_Row(name="sx", session_id="sesn_typed", user="a@example.com",
                                           operator_task=sorted(self.state["db"])[1]))
        patch = _load("v0_0_9_operator_task_sessions", CORE / "patches/v0_0_9_operator_task_sessions.py")
        frappe.db.table_exists = lambda name: True
        config = types.ModuleType("pearnly_core.assistant.config")
        config.engine_code = lambda: "claude"
        sys.modules["pearnly_core.assistant.config"] = config
        sys.modules["pearnly_core.assistant"].config = config
        self.addCleanup(sys.modules.pop, "pearnly_core.assistant.config", None)
        patch.execute()
        patch.execute()
        tasks = sorted(self.state["db"].values(), key=lambda t: t["name"])
        sessions = {s["session_id"]: s for s in self.state["sessions"]}
        self.assertEqual(len(sessions), len(tasks))  # 任务数 = 代录会话数
        self.assertEqual([t["session_id"] for t in tasks], [f"op_{tasks[0]['name']}", "sesn_typed", f"op_{tasks[2]['name']}"])
        self.assertEqual({sessions[t["session_id"]]["operator_task"] for t in tasks}, {t["name"] for t in tasks})

    def test_hand_order_moves_from_task_ids_to_conversation_ids_once(self):
        patch = _load("v0_0_10_operator_order_into_sessions", CORE / "patches/v0_0_10_operator_order_into_sessions.py")
        prefs = {"order": {"companies": ["CO-1"], "pinned": ["sesn_a"], "group:CO-1": {"keys": ["sesn_b", "sesn_c"], "at": 5,
                                                                                         "top": {"n": 1, "at": 5}}},
                 "view": {"sort": "updated"},
                 "operator": {"order/companies": ["CO-2", "CO-1"], "order/pinned": ["t2", "gone"],
                              "order/group:CO-1": {"keys": ["t3", "t1"], "at": 9},
                              "order/group:CO-2": {"keys": ["t4"], "at": 3}, "cards/folds": {"x": 1}}}
        session_of = {"t1": "op_t1", "t2": "op_t2", "t3": "op_t3", "t4": "op_t4"}
        merged = patch.merge(prefs, session_of)
        self.assertNotIn("operator", merged)
        self.assertEqual(merged["view"], {"sort": "updated"})
        order = merged["order"]
        self.assertEqual(order["companies"], ["CO-1", "CO-2"])
        self.assertEqual(order["pinned"], ["sesn_a", "op_t2"])  # 删了的任务丢掉
        self.assertEqual(order["group:CO-1"], {"keys": ["sesn_b", "sesn_c", "op_t3", "op_t1"], "at": 9,
                                               "top": {"n": 1, "at": 5}})  # 各自的先后不变
        self.assertEqual(order["group:CO-2"], {"keys": ["op_t4"], "at": 3})
        self.assertEqual(patch.merge(merged, session_of), merged)  # 再跑一次不变


if __name__ == "__main__":
    unittest.main()
