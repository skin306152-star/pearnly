"""实操任务（共用层 `express_operator.tasks`，主会话 10-27 审定）：只给创建人本人看、改；准备中才能改公司、月份；交单写进任务、
状态转等电脑空闲；收尾以产品回执为准推出状态；列表服务端分页；交出去还没收尾的不能删。

    python3 tests/test_express_operator_tasks.py
"""
import contextlib
import datetime
import importlib.util
import sys
import types
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class _Row(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def set(self, key, value):
        self[key] = [_Row(v) for v in value] if key == "documents" else value


class _Throw(Exception):
    pass


class PermissionError_(_Throw):
    pass


class DoesNotExistError_(_Throw):
    pass


class QueryDeadlockError_(Exception):  # MariaDB 1020「记录已变」（读快照之后别处提交改过这一行）
    pass


class TimestampMismatchError_(_Throw):
    pass


def _fake_frappe(state):
    frappe = types.ModuleType("frappe")
    frappe.local = types.SimpleNamespace(message_log=[], flags=types.SimpleNamespace())
    frappe._dict = _Row
    frappe.PermissionError, frappe.DoesNotExistError = PermissionError_, DoesNotExistError_
    frappe.QueryDeadlockError, frappe.TimestampMismatchError = QueryDeadlockError_, TimestampMismatchError_
    frappe.clear_messages = lambda: None
    frappe.session = types.SimpleNamespace(user="a@example.com")
    held = {}
    frappe.cache = types.SimpleNamespace(hgetall=lambda key: {field.encode(): value for field, value in (held.get(key) or {}).items()},
                                         hset=lambda key, field, value: held.setdefault(key, {}).__setitem__(field, value),
                                         hdel=lambda key, fields: [held.get(key, {}).pop(f, None) for f in ([fields] if isinstance(fields, str) else fields)],
                                         expire_key=lambda key, seconds: None)
    frappe.conf = {"pearnly_product": "cowork"}

    def throw(message, exc=None):
        raise (exc or _Throw)(message)

    frappe.throw = throw
    frappe._ = lambda text: text

    def test(value, cond):
        if not isinstance(cond, list):
            return value == cond
        op, arg = cond
        if op == "in":
            return value in arg
        if op == "not in":
            return value not in arg
        if op == "<":
            return value is not None and value < arg
        if op == ">":
            return value is not None and value > arg
        if op == "is":
            return bool(value) == (arg == "set")
        raise AssertionError(f"filter {op!r} not stubbed")

    def match(row, filters):
        return all(test(row.get(k), v) for k, v in filters.items())

    class Doc(_Row):
        def __init__(self, data):
            super().__init__(data)
            self["flags"] = types.SimpleNamespace(ignore_permissions=False)
            self.set("documents", data.get("documents") or [])

        def insert(self):
            assert self.flags.ignore_permissions
            state["seq"] += 1
            self.update(name=f"t{state['seq']:03d}", owner=frappe.session.user, starred=self.get("starred") or 0,
                        creation=state["now"], modified=state["now"] + datetime.timedelta(seconds=state["seq"]))
            state["rows"].append(self)
            return self

        def append(self, key, value):
            row = _Row(value)
            self.setdefault(key, []).append(row)
            return row

        def save(self):
            assert self.flags.ignore_permissions
            state["seq"] += 1
            self["modified"] = state["now"] + datetime.timedelta(seconds=state["seq"])

    def get_doc(arg, name=None, for_update=False):
        if isinstance(arg, dict):
            return Doc(arg)
        return next(row for row in state["rows"] if row["name"] == name)

    def get_value(doctype, filters, field, for_update=False, as_dict=False):
        if for_update and state.get("stale"):
            state["stale"] -= 1  # 加锁读撞上旧快照（MariaDB 1020）：这一次报错，回滚后的当前读照常
            raise QueryDeadlockError_("Record has changed since last read")
        rows = state["sessions"] if doctype == "Pearnly Assistant Session" else state["rows"]
        found = [row for row in rows if match(row, filters)]
        if not found:
            return None
        return _Row({f: found[0].get(f) for f in field}) if isinstance(field, list) else found[0].get(field)

    def exists(doctype, filters):
        return any(match(row, filters) for row in state["sessions"])

    def set_value(doctype, name, values, value=None, update_modified=True):
        values = {values: value} if isinstance(values, str) else values
        rows = state["sessions"] if doctype == "Pearnly Assistant Session" else state["rows"]
        next(row for row in rows if row["name"] == name).update(values)

    def get_all(doctype, filters=None, fields=None, order_by="", limit_start=0, limit_page_length=20, pluck=None):
        if pluck:
            return [row[pluck] for row in get_all(doctype, filters, [pluck], order_by, limit_start, limit_page_length)]
        if doctype == "Pearnly Express Operator Task Document":  # 子表：每行带 parent / parenttype
            rows = [_Row(parent=row["name"], parenttype="Pearnly Express Operator Task", **doc)
                    for row in state["rows"] for doc in row.get("documents") or []]
            return [_Row({f: row.get(f) for f in fields}) for row in rows if match(row, filters or {})]
        limit_page_length = limit_page_length or len(state["rows"])
        found = sorted((row for row in state["rows"] if match(row, filters or {})), key=lambda r: r["modified"],
                       reverse="desc" in order_by)
        return [_Row({f: row.get(f) for f in fields}) for row in found[limit_start:limit_start + limit_page_length]]

    def delete_doc(doctype, name, ignore_permissions=False, force=False):
        assert ignore_permissions
        state["rows"][:] = [row for row in state["rows"] if row["name"] != name]

    frappe.get_doc, frappe.get_all, frappe.delete_doc = get_doc, get_all, delete_doc
    frappe.publish_realtime = lambda event, message, user=None, after_commit=False: state["pushed"].append(
        (event, message, user, after_commit))
    frappe.db = types.SimpleNamespace(get_value=get_value, exists=exists, set_value=set_value,
                                      commit=lambda: state.__setitem__("commits", state.get("commits", 0) + 1),
                                      rollback=lambda: state.__setitem__("rollbacks", state.get("rollbacks", 0) + 1),
                                      after_commit=types.SimpleNamespace(add=lambda job: job()))
    frappe.parse_json = lambda text: __import__("json").loads(text) if isinstance(text, str) else text
    frappe.as_json = lambda value: __import__("json").dumps(value, default=str)
    utils = types.ModuleType("frappe.utils")
    utils.now_datetime = lambda: state["now"]
    frappe.utils = utils
    return frappe, utils


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.state = {"rows": [], "sessions": [], "seq": 0, "now": datetime.datetime(2026, 10, 27, 20, 0), "pushed": [],
                      "fed": []}
        self.listed = set()  # 产品自己的待处理里此刻列着的单（products.pending_documents）
        self.submitted = []
        self.allowed = {"CO-1"}
        self.statuses = {}
        frappe, utils = _fake_frappe(self.state)
        products = types.ModuleType("pearnly_core.express_operator.products")
        products.allowed = lambda user, company: company in self.allowed
        products.pending_documents = lambda: set(self.listed)
        self.refused = {}  # 账本不能代录的公司 → 原因码（products.unavailable，12-22 MR.ERP）
        products.unavailable = lambda company, user: self.refused.get(company, "")
        self.cloud_tasks = {}  # 对话选着云端账套的任务 → 原因码
        products.task_refusal = lambda task: self.cloud_tasks.get(task, "")
        products.unavailable_text = lambda company, user: self.refused.get(company, "")
        products.reason_text = lambda reason: ""  # 产品没声明 reason_text（同真模块：回空串）
        products.computer_words = lambda company, user: ""  # 本人有能写的电脑（同真模块：能写回空串）
        products.status = lambda company, ids: [{"doc_id": i, **self.statuses.get(i, {"state": "queued"})} for i in ids]
        self.withdrawn, self.asked_back = {}, []
        products.withdraw = lambda company, ids, task="": self.asked_back.append(list(ids)) or dict(self.withdrawn)
        self.submitted_in = []
        products.submit = lambda company, ids, batch, computer, answers: self.submitted_in.append(self.within[0]) or self.submitted.append(
            (company, list(ids), batch, computer, answers)) or [{"doc_id": i, "status": "sent"} for i in ids]
        products.waiting_on = lambda company, user, computer="": self.offline.get(computer, "")
        self.offline = {}  # 钉的那台关着时它的名称（设备号 → 名称）
        package = types.ModuleType("pearnly_core.express_operator")
        package.products = products
        self.voids = {}  # 点了【作废】的（`left_empty.take` 核过站点存下的回执）
        contracts_spec = importlib.util.spec_from_file_location(
            "op_contracts", ROOT / "apps/pearnly_core/pearnly_core/express_operator/contracts.py")
        package.contracts = importlib.util.module_from_spec(contracts_spec)
        contracts_spec.loader.exec_module(package.contracts)  # 纯规则，无框架
        sessions = types.ModuleType("pearnly_core.assistant.sessions")
        sessions.SESSION = "Pearnly Assistant Session"

        def create_session():
            sid = f"sesn_{len(self.state['sessions']) + 1}"
            self.state["sessions"].append(_Row(name=f"s{sid}", session_id=sid, user=frappe.session.user, title=""))
            return {"id": sid}

        sessions.create = create_session

        def open_operator(task, scope="", ledger_id=""):
            # 统一对话框架：建任务即建会话（op_<任务号>，同 sessions.open_operator）
            sid = f"op_{task['name']}"
            self.state["sessions"].append(_Row(name=f"s{sid}", session_id=sid, user=task["owner"], operator_task=task["name"],
                                              title=task.get("title") or task.get("company_title") or task.get("company")))
            return sid

        sessions.open_operator = open_operator
        feed = types.ModuleType("pearnly_core.express_operator.feed")
        feed.stamp = lambda doc, before, now: None
        feed.stored_rows = lambda name: {}
        feed.publish = lambda doc: self.state["fed"].append((doc["name"], doc.get("session_id")))
        package.feed = feed
        sessions.delete = lambda sid: self.state["sessions"].__setitem__(
            slice(None), [row for row in self.state["sessions"] if row["session_id"] != sid])
        assistant = types.ModuleType("pearnly_core.assistant")
        self.ledger = ""  # 任务对话的账套（留着的答案与放行只对答的那本算数）
        assistant.ledger = types.SimpleNamespace(of_task=lambda name: {"id": self.ledger})
        assistant.sessions = sessions
        # 重交在任务的对话里做（`assistant.guided.within`）：记下交单时所在的对话
        self.within = [""]
        guided = types.ModuleType("pearnly_core.assistant.guided")

        @contextlib.contextmanager
        def within(session_id):
            before, self.within[0] = self.within[0], str(session_id or "")
            try:
                yield
            finally:
                self.within[0] = before

        guided.within = within
        assistant.guided = guided
        assistant.titles = types.SimpleNamespace(PLACEHOLDER="placeholder")
        for key in ("pearnly_core.transaction", "pearnly_core.transaction.conflicts"):
            self.addCleanup(lambda key=key, old=sys.modules.get(key): sys.modules.pop(key, None) if old is None else sys.modules.__setitem__(key, old))
        conflicts_spec = importlib.util.spec_from_file_location("pearnly_core.transaction.conflicts", ROOT / "apps/pearnly_core/pearnly_core/transaction/conflicts.py")
        transaction = types.ModuleType("pearnly_core.transaction")
        transaction.conflicts = importlib.util.module_from_spec(conflicts_spec)
        sys.modules.update({"pearnly_core.transaction": transaction, "pearnly_core.transaction.conflicts": transaction.conflicts})
        self.load_conflicts = lambda: conflicts_spec.loader.exec_module(transaction.conflicts)   # 替身 frappe 装好后再载
        self.saved = {k: sys.modules.get(k) for k in ("frappe", "frappe.utils", "pearnly_core", "pearnly_core.express_operator",
                                                       "pearnly_core.express_operator.products",
                                                       "pearnly_core.express_operator.contracts", "pearnly_core.assistant",
                                                       "pearnly_core.express_operator.feed",
                                                       "pearnly_core.assistant.sessions", "pearnly_core.assistant.guided",
                                                       "pearnly_core.express_operator.tasks")}
        sys.modules.update({"frappe": frappe, "frappe.utils": utils, "pearnly_core": types.ModuleType("pearnly_core"),
                            "pearnly_core.express_operator": package, "pearnly_core.express_operator.products": products,
                            "pearnly_core.express_operator.contracts": package.contracts,
                            "pearnly_core.express_operator.feed": feed,
                            "pearnly_core.assistant": assistant, "pearnly_core.assistant.sessions": sessions,
                            "pearnly_core.assistant.guided": guided})
        assistant.ledger = types.SimpleNamespace(of_task=lambda name: {}, same=lambda project, left, right: left == right,
                                                 held=lambda task, book: contextlib.nullcontext())
        package.in_turn = types.SimpleNamespace(watch=lambda task, since: None)   # 逐张排队（`in_turn`）：自己的用例在 test_express_operator_code_cc
        change = importlib.util.spec_from_file_location("op_book_change", ROOT / "apps/pearnly_core/pearnly_core/express_operator/book_change.py")
        package.book_change = importlib.util.module_from_spec(change)
        change.loader.exec_module(package.book_change)
        twins = importlib.util.spec_from_file_location("op_same_ticket", ROOT / "apps/pearnly_core/pearnly_core/express_operator/same_ticket.py")
        package.same_ticket = importlib.util.module_from_spec(twins)
        twins.loader.exec_module(package.same_ticket)
        spec = importlib.util.spec_from_file_location(
            "op_tasks", ROOT / "apps/pearnly_core/pearnly_core/express_operator/tasks.py")
        self.tasks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tasks)
        self.load_conflicts()
        products.left_empty = lambda company, ids: {i: self.voids[i] for i in ids if i in self.voids}  # 站点存着的回执
        package.__path__ = []
        real = importlib.util.spec_from_file_location("op_left_empty", ROOT / "apps/pearnly_core/pearnly_core/express_operator/left_empty.py")
        package.left_empty = importlib.util.module_from_spec(real)
        real.loader.exec_module(package.left_empty)
        self.frappe = frappe
        self.package = package

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    def test_only_the_creator_sees_and_changes_a_task_and_only_on_this_product(self):
        made = self.tasks.create("CO-1", "2026-10", "Siam")
        self.assertEqual((made["status"], made["period"], made["product"]), ("preparing", "2026-10", "cowork"))
        self.assertEqual([t["name"] for t in self.tasks.listing()["tasks"]], [made["name"]])
        self.frappe.session.user = "b@example.com"
        self.assertEqual(self.tasks.listing()["tasks"], [])
        with self.assertRaises(DoesNotExistError_):
            self.tasks.update(made["name"], title="mine")
        self.frappe.session.user = "a@example.com"
        self.frappe.conf["pearnly_product"] = "erp"
        with self.assertRaises(DoesNotExistError_):
            self.tasks.read(made["name"])  # 同一个人在 ERP 站点看不到 Cowork 的任务
        self.frappe.conf["pearnly_product"] = "cowork"
        with self.assertRaises(PermissionError_):
            self.tasks.create("CO-2", "2026-10")  # 产品不认的公司不能建

    def test_a_company_whose_ledger_cannot_be_operated_is_refused_and_its_waiting_tasks_are_closed(self):
        # 12-22 用户定：代录不含 MR.ERP。旧页面、直接调接口的由服务端拒并说原因；上线时已排着队的给出结论
        self.allowed.add("CO-M")
        self.refused["CO-M"] = "operator_mrerp"
        with self.assertRaisesRegex(_Throw, "operator_mrerp"):
            self.tasks.create("CO-M", "2026-10")
        made = self.tasks.create("CO-1", "2026-10")
        with self.assertRaisesRegex(_Throw, "operator_mrerp"):
            self.tasks.update(made["name"], company="CO-M")
        self.assertEqual(self.tasks.read(made["name"])["company"], "CO-1")
        self.refused.clear()
        waiting, running, preparing = (self.tasks.create("CO-M", "2026-10")["name"] for _ in range(3))
        self.tasks.attach(made["name"], [{"doc_id": "h0", "status": "sent"}], {}, "", None)
        self.tasks.attach(waiting, [{"doc_id": "h1", "status": "sent"}, {"doc_id": "h2", "status": "waiting_for_cc"},
                                    {"doc_id": "h4", "status": "failed", "reason": "x"}], {}, "", None)
        self.tasks.attach(running, [{"doc_id": "h3", "status": "sent"}, {"doc_id": "h5", "status": "sent"}], {}, "", None)
        self.refused["CO-M"] = "operator_mrerp"
        self.frappe.set_user = lambda user: setattr(self.frappe.session, "user", user)
        self.frappe.conf.pop("pearnly_product")  # 没配产品的站点，迁移照样跑得完
        self.assertEqual(self.tasks.close_refused(["h0", "h1", "h5"]), 2)
        self.frappe.conf["pearnly_product"] = "cowork"
        out = self.tasks.read(waiting)
        self.assertEqual((out["status"], bool(out["finished_at"])), ("attention", True))
        self.assertEqual([(d["doc_id"], d["state"], d["reason"]) for d in out["documents"]],
                         [("h1", "not_done", "operator_mrerp"), ("h2", "not_done", "operator_mrerp"), ("h4", "not_done", "x")])
        half = self.tasks.read(running)  # h3 电脑已领走（产品没撤回）：不动，任务照旧等它的回执
        self.assertEqual((half["status"], [d["state"] for d in half["documents"]]), ("queued", ["queued", "not_done"]))
        self.assertEqual([self.tasks.read(name)["status"] for name in (made["name"], preparing)], ["queued", "preparing"])
        self.assertEqual(self.tasks.close_refused(["h1", "h5"]), 0)
        self.assertEqual(self.frappe.session.user, "a@example.com")  # 逐个任务换成主人算名单，算完换回来
        # 公司另有本地账套、任务的对话选着云端那本：同样收尾，原因是云端
        self.cloud_tasks[made["name"]] = "operator_cloud"
        self.assertEqual(self.tasks.close_refused(["h0"]), 1)
        self.assertEqual([(d["state"], d["reason"]) for d in self.tasks.read(made["name"])["documents"]], [("not_done", "operator_cloud")])
        # 主人已停用 / 失权：按他的名单算不出原因，刚撤回的单照样收尾；没撤回的不动
        self.cloud_tasks.clear()
        lost = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(lost, [{"doc_id": "h8", "status": "sent"}, {"doc_id": "h9", "status": "waiting_for_cc"}], {}, "", None)
        self.assertEqual(self.tasks.close_refused(["h8"], "operator_cloud"), 1)
        self.assertEqual([(d["state"], d["reason"]) for d in self.tasks.read(lost)["documents"]],
                         [("not_done", "operator_cloud"), ("queued", "waiting_for_cc")])
        self.assertEqual(self.tasks.delete(waiting), {"deleted": waiting})

    def test_rename_and_pin_anytime_but_company_and_month_only_while_preparing(self):
        made = self.tasks.create("CO-1", "2026-10")
        out = self.tasks.update(made["name"], title=" 10 月进项 ", starred="1", period="2026-9")
        self.assertEqual((out["title"], out["starred"], out["period"]), ("10 月进项", True, "2026-09"))
        self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "sent"}], {"h1": "expense"}, "", None)
        with self.assertRaises(_Throw):
            self.tasks.update(made["name"], period="2026-08")
        self.assertFalse(self.tasks.update(made["name"], starred="0")["starred"])

    def test_start_records_each_document_and_settle_follows_the_product(self):
        made = self.tasks.create("CO-1", "2026-10")
        out = self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "sent"}, {"doc_id": "h2", "status": "queued"},
                                               {"doc_id": "h3", "status": "needs_choice", "reason": ""}],
                                {"h1": "purchase"}, "CCD-1", None)
        self.assertEqual(out["status"], "queued")
        self.assertEqual([(d["doc_id"], d["state"], d["reason"]) for d in out["documents"]],
                         [("h1", "queued", ""), ("h2", "queued", ""), ("h3", "not_done", "needs_choice")])
        with self.assertRaises(_Throw):
            self.tasks.delete(made["name"])  # 交出去还没收尾：不能删
        self.assertEqual(self.tasks.mark_running(made["name"])["status"], "running")
        self.statuses = {"h1": {"state": "saved", "docnum": "RR0000009", "ref": "INV-1", "party": "Siam"}}
        half = self.tasks.settle(made["name"])
        self.assertEqual(half["status"], "running")  # h2 还在队列：不收尾
        self.statuses["h2"] = {"state": "saved", "docnum": "RR0000010", "voided_docnum": "RR0000008"}
        done = self.tasks.settle(made["name"])
        self.assertEqual(done["status"], "attention")  # h3 交单时就没收：需要你处理
        self.assertEqual([(d["state"], d["docnum"], d["voided_docnum"]) for d in done["documents"]][:2],
                         [("saved", "RR0000009", ""), ("saved", "RR0000010", "RR0000008")])
        self.assertTrue(done["finished_at"])
        self.assertEqual(self.tasks.delete(made["name"]), {"deleted": made["name"]})

    def test_settling_and_reporting_running_redo_once_on_a_stale_snapshot(self):
        # 11-17 验收：电脑领单那一刻 CC 查进度报出错——查进度先读了任务（有了读快照），这期间电脑页面报「开始录了」并提交，
        # 加锁读撞 MariaDB 1020。调用方此前只读：回滚这份旧快照、按当前状态再做一次；连撞两次照常报出去
        made = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "sent"}], {}, "CCD-1", None)
        self.state["stale"] = 1
        self.assertEqual(self.tasks.mark_running(made["name"])["status"], "running")
        self.assertEqual(self.state.get("rollbacks"), 1)
        self.statuses = {"h1": {"state": "saved", "docnum": "RR0000011"}}
        self.state["stale"] = 1
        self.assertEqual(self.tasks.settle(made["name"])["status"], "finished")
        self.assertEqual(self.state.get("rollbacks"), 2)
        self.state["stale"] = 2
        with self.assertRaises(QueryDeadlockError_):
            self.tasks.settle(made["name"])

    def test_every_document_waiting_for_the_computer_is_listed_however_many_tasks_wait(self):
        """12-22 限制整改 H5：原来全站只取 200 行，后面的任务电脑好了也不叫醒；已结束的任务里留着的不算。"""
        for index in range(3):
            made = self.tasks.create(f"CO-{index}", "2026-10") if f"CO-{index}" in self.allowed else None
            if made is None:
                self.allowed.add(f"CO-{index}")
                made = self.tasks.create(f"CO-{index}", "2026-10")
            self.tasks.attach(made["name"], [{"doc_id": f"d{index}-{n}", "status": "waiting_for_cc", "reason": "reading"}
                                             for n in range(150)], {}, "", None)
        found = self.tasks.waiting_documents()
        self.assertEqual((len(found), len({row["task"] for row in found})), (450, 3))
        self.assertEqual([self.tasks.running(name) for name in (found[0]["task"], "nope", "")], [True, False, False])
        self.assertEqual([self.tasks.awaits(ids) for ids in (["d0-7"], ["x", "d2-149"], ["nope"], [])], [True, True, False, False])
        next(row for row in self.state["rows"] if row["name"] == found[0]["task"])["status"] = "stopped"
        self.assertFalse(self.tasks.awaits(["d%s-7" % next(n for n in range(3) if found[0]["doc_id"].startswith(f"d{n}-"))]))
        self.assertEqual(len(self.tasks.waiting_documents()), 300)

    def test_a_document_belongs_to_the_newest_task_that_has_it(self):
        """独立审查（12-28）：甲任务里等电脑的 h3，后来又在乙任务里。停乙：h3 照撤（原来认作甲的、没撤），电脑好了甲也不再交它——不然用户停了的单
        照样录进账套。甲里别的单照交。反过来停甲：乙里的不碰。"""
        def waiting(ids):
            made = self.tasks.create("CO-1", "2026-10")
            self.tasks.attach(made["name"], [{"doc_id": i, "status": "waiting_for_cc", "reason": "reading"} for i in ids], {}, "", None)
            self.state["now"] += datetime.timedelta(minutes=5)
            return made["name"]

        for later in (True, False):
            self.state["rows"].clear()
            old, new = waiting(["h2", "h3"]), waiting(["h3", "h4"])
            self.withdrawn, self.asked_back[:] = {i: "withdrawn" for i in ("h2", "h3", "h4")}, []
            self.tasks.push_control(new if later else old, self.tasks.STOP, [])
            self.assertEqual(self.asked_back, [["h3", "h4"]] if later else [["h2"]])
            stopped = next(row for row in self.state["rows"] if row["name"] == (new if later else old))
            # 停旧任务：被乙接走的 h3 早已记成跳过，不算这次停下的
            self.assertEqual({row["reason"] for row in stopped["documents"]}, {self.tasks.STOPPED_REASON} if later else {self.tasks.STOPPED_REASON, ""})
            self.submitted.clear()
            self.tasks.settle(old if later else new)
            self.assertEqual([call[1] for call in self.submitted], [["h2"]] if later else [["h3", "h4"]])

    def test_a_document_taken_over_does_not_come_back_when_the_newer_task_is_deleted(self):
        """复审（12-28）：乙收下 h3 的那一刻，甲里的 h3 就了结（记成跳过）：停乙、再删乙，甲收尾也不把用户停了的单又交出去；甲里没有还排着的行，
        不占着这张单。甲里别的单照旧等。"""
        def task(ids, status="waiting_for_cc"):
            made = self.tasks.create("CO-1", "2026-10")
            self.tasks.attach(made["name"], [{"doc_id": i, "status": status, "reason": ""} for i in ids], {}, "", None)
            self.state["now"] += datetime.timedelta(minutes=5)
            return made["name"]

        old, other = task(["h2", "h3"]), task(["h9"])
        new = task(["h3", "h4"])
        rows = {row["name"]: {r["doc_id"]: (r["state"], r["reason"]) for r in row["documents"]} for row in self.state["rows"]}
        self.assertEqual((rows[old], rows[other]), ({"h2": ("queued", "waiting_for_cc"), "h3": ("cancelled", "")}, {"h9": ("queued", "waiting_for_cc")}))
        self.assertNotIn(("h3", old), {(row["doc_id"], row["task"]) for row in self.tasks.waiting_documents()})
        self.withdrawn = {i: "withdrawn" for i in ("h3", "h4")}
        self.tasks.push_control(new, self.tasks.STOP, [])
        self.state["rows"][:] = [row for row in self.state["rows"] if row["name"] != new]
        self.submitted.clear()
        self.tasks.settle(old)
        self.assertEqual([call[1] for call in self.submitted], [["h2"]])
        # 旧任务的后台刚把 h7 交出去、还没记回任务：新任务交时产品说已有一件，这一件是旧任务的，不接管（不然旧任务随即把它撤掉，两边都没录）
        mine = task(["h7"])
        task(["h7"], "already_queued")
        self.assertEqual([(r["state"], r["reason"]) for r in next(row for row in self.state["rows"] if row["name"] == mine)["documents"]], [("queued", "waiting_for_cc")])
        only = task(["h5"])
        task(["h5"])                                                   # 单都被接走了的旧任务就此收尾，不一直挂着「排队」
        self.assertEqual(next(row for row in self.state["rows"] if row["name"] == only)["status"], "stopped")

    LEFT = {"docnum": "RR0000045", "computer": "PC-1"}

    def _void_clicked(self, **result):
        """空单头停着、点了【作废】；这一次交单得到 ``result``。站点上停着的那件随之放掉，回执再也找不到。"""
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": "h1", "status": "sent"}], {}, "", None)
        self.statuses = {"h1": {"state": "not_done", "reason": "[OPERATOR_PARTIAL_SAVED] RR0000045", "docnum": "RR0000045",
                                "left": {"docnum": "RR0000045", "voided": [], "empty": True}}}
        self.tasks.settle(name)
        self.voids = {"h1": {**self.LEFT, "batch": name}}
        self.result = result
        self.tasks.products.submit = lambda company, ids, batch, computer, answers: self.submitted.append(
            (company, list(ids), batch, computer, answers)) or [{"doc_id": i, **self.result} for i in ids]
        self.tasks.answer(name, "h1", [{"kind": "operator_void", "subject": "RR0000045", "value": "void", "label": ""}])
        self.assertEqual(self.submitted[-1][2]["void"], {"h1": self.LEFT})
        self.assertEqual(self.submitted[-1][4], {"h1": []})   # 产品不认这一题：混在答案里会整批拒「没有记下」（12-27 流程 left-void）
        self.voids, self.result = {}, {"status": "sent"}
        return name

    def _void_sent(self):
        return self.submitted[-1][2].get("void")

    def test_a_void_that_did_not_reach_the_computer_goes_with_every_later_hand_in(self):
        """12-25 审查：点了【作废】、这一次没到电脑上，原来再交就不带了，录出第二张、空单头一直留在 Express 里。"""
        # 准备时又停在另一道题：答完那题再交照样带着
        name = self._void_clicked(status="needs_choice", reason="choice_needed:party")
        self.assertEqual(self.tasks.voids_of(name), {"h1": self.LEFT})
        self.tasks.answer(name, "h1", [{"kind": "party", "subject": "s", "value": "v", "label": ""}])
        self.assertEqual(self._void_sent(), {"h1": self.LEFT})
        # 排上了又点停止、撤回：继续时带着
        self.withdrawn = {"h1": "withdrawn"}
        self.tasks.push_control(name, "stop", [])
        self.tasks.resume(name)
        self.assertEqual(self._void_sent(), {"h1": self.LEFT})
        # 那台要先更新、登录没成：回执没说到空单头，再交还带着
        for reason in ("payload_version_outdated", "[OPERATOR_LOGIN_FAILED]"):
            self.statuses = {"h1": {"state": "not_done", "reason": reason}}
            self.tasks.settle(name)
            self.tasks.answer(name, "h1", [])
            self.assertEqual(self._void_sent(), {"h1": self.LEFT}, reason)
        # 电脑还没读完账套：先排着，自动再交也带着
        name = self._void_clicked(status="waiting_for_cc", reason="reading")
        self.tasks.settle(name)
        self.assertEqual(self._void_sent(), {"h1": self.LEFT})

    def test_a_void_stops_riding_once_the_computer_has_spoken_or_retry_is_picked(self):
        for told in ({"docnum": "", "voided": ["RR0000045"]}, {"docnum": "RR0000045", "voided": [], "empty": False}):
            name = self._void_clicked(status="sent")
            self.statuses = {"h1": {"state": "not_done", "reason": "[OPERATOR_X]", "left": told}}
            self.tasks.settle(name)
            self.assertEqual(self.tasks.voids_of(name), {})
            self.tasks.answer(name, "h1", [])
            self.assertIsNone(self._void_sent(), told)
        name = self._void_clicked(status="sent")
        self.statuses = {"h1": {"state": "saved", "docnum": "RR0000046"}}
        self.tasks.settle(name)
        self.assertEqual(self.tasks.voids_of(name), {})
        name = self._void_clicked(status="needs_choice", reason="choice_needed:party")
        self.tasks.answer(name, "h1", [{"kind": "operator_void", "subject": "RR0000045", "value": "retry", "label": ""}])
        self.assertIsNone(self._void_sent())
        self.assertEqual(self.tasks.voids_of(name), {})

    def test_the_receipt_from_before_the_click_does_not_clear_the_void(self):
        """这次没真交出去（在读科目表、那台电脑没报上来），产品报的仍是点【作废】之前那条回执；电脑领走、没走到作废就停的回执也一样。"""
        name = self._void_clicked(status="waiting_for_cc", reason="express.no_writer")
        self.withdrawn = {"h1": "settled"}
        self.tasks.push_control(name, "stop", [])
        self.assertEqual(self.tasks.voids_of(name), {"h1": self.LEFT})
        self.tasks.answer(name, "h1", [])
        self.assertEqual(self._void_sent(), {"h1": self.LEFT})

    def test_a_document_waiting_for_the_computer_waits_in_the_queue_and_goes_in_once_it_can(self):
        """线上 11-10（testcowork 代录 t4n5b25940）：点开始时电脑还没读到这份账套的科目表，产品回 waiting_for_cc，任务当场记
        「未完成」收尾成需要你处理，之后再没人交它。照「电脑关了就排队」：记成排队、原因是等电脑，任务等着；之后每次收尾
        （页面、CC 查状态、电脑读完账套资料后的刷新）先把这几张再交一次，交上了照常排队，还在等就继续等。"""
        made = self.tasks.create("CO-1", "2026-10")
        out = self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "waiting_for_cc", "reason": "reading"},
                                               {"doc_id": "h2", "status": "sent"}], {}, "", None)
        self.assertEqual(out["status"], "queued")
        self.assertEqual([(d["doc_id"], d["state"], d["reason"]) for d in out["documents"]],
                         [("h1", "queued", "waiting_for_cc"), ("h2", "queued", "")])
        # 产品此刻对没推过的单会说「已取消」：等电脑的不拿这个结论，先再交一次
        self.statuses = {"h1": {"state": "cancelled"}, "h2": {"state": "saved", "docnum": "RR1"}}
        waiting = self.tasks.products.submit
        self.tasks.products.submit = lambda company, ids, batch, computer, answers: self.submitted.append(
            (company, list(ids), batch, computer, answers)) or [{"doc_id": i, "status": "waiting_for_cc", "reason": "offline"}
                                                                for i in ids]
        still = self.tasks.settle(made["name"])
        self.assertEqual(self.submitted[-1][1], ["h1"])
        self.assertEqual(still["status"], "queued")
        self.assertEqual([(d["state"], d["reason"]) for d in still["documents"]], [("queued", "waiting_for_cc"), ("saved", "")])
        self.tasks.products.submit = waiting  # 电脑读到了：交上
        moved = self.tasks.settle(made["name"])
        self.assertEqual(self.submitted[-1][1:3], (["h1"], {"id": made["name"], "total": 1, "start_at": 0, "task": made["name"], "book": ""}))
        self.assertEqual([(d["state"], d["reason"]) for d in moved["documents"]][0], ("queued", ""))
        self.statuses["h1"] = {"state": "saved", "docnum": "RR2"}
        self.assertEqual(self.tasks.settle(made["name"])["status"], "finished")

    def test_a_queued_document_records_which_unknown_one_blocks_it_until_it_moves(self):
        # 同一份账套里一张结果不明的单持着写者锁、人还没核对：排着的这张记下是哪张（「单号 · 对方」），页面照它写；
        # 不再被挡、或已定下来，就清掉（ADR-021 11-02 修订）
        made = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(made["name"], [{"doc_id": "h2", "status": "sent"}], {}, "", None)
        self.statuses = {"h2": {"state": "queued", "blocked_by": {"doc_id": "h1", "ref": "INV-1", "party": "Siam"}}}
        self.assertEqual(self.tasks.settle(made["name"])["documents"][0]["blocked_by"], "INV-1 · Siam")
        self.statuses = {"h2": {"state": "queued"}}
        self.assertEqual(self.tasks.settle(made["name"])["documents"][0]["blocked_by"], "")
        self.statuses = {"h2": {"state": "saved", "docnum": "RR9", "blocked_by": {"ref": "x"}}}
        self.assertEqual(self.tasks.settle(made["name"])["documents"][0]["blocked_by"], "")

    def test_a_queued_document_records_that_it_waits_for_one_a_person_must_finish(self):
        made = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(made["name"], [{"doc_id": "h2", "status": "sent"}], {}, "", None)
        row = lambda **status: [self.statuses.update(h2=status), self.tasks.settle(made["name"])["documents"][0]][1]
        held = row(state="queued", waiting="held_before", blocked_by={"doc_id": "h1", "ref": "INV-1", "party": "Siam"})
        self.assertEqual((held["state"], held["reason"], held["blocked_by"]), ("queued", "held_before", "INV-1 · Siam"))
        busy = row(state="queued", waiting="account_busy")
        self.assertEqual((busy["reason"], busy["blocked_by"]), ("account_busy", ""))
        self.assertEqual(row(state="queued", waiting="something else")["reason"], "")
        row(state="queued", waiting="account_busy")
        done = row(state="saved", docnum="RR9")
        self.assertEqual((done["state"], done["reason"], done["blocked_by"]), ("saved", "", ""))

    def test_an_unknown_result_is_asked_again_until_someone_checks_it(self):
        # CC 重启打断、站点定成结果不明的单：人在 Express 核对之前一直「需要处理」，核对后再收尾就按核对的结论（10-29 测试机）
        made = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "sent"}], {}, "", None)
        self.statuses = {"h1": {"state": "not_done", "reason": "push.result_unknown"}}
        self.assertEqual(self.tasks.settle(made["name"])["status"], "attention")
        self.statuses = {"h1": {"state": "saved", "docnum": "RR7"}}
        done = self.tasks.settle(made["name"])
        self.assertEqual((done["status"], done["documents"][0]["docnum"]), ("finished", "RR7"))
        self.statuses = {"h1": {"state": "not_done", "reason": "other"}}
        self.tasks.update(made["name"], title="x")
        self.assertEqual(self.tasks.settle(made["name"])["documents"][0]["state"], "saved")  # 定了的不再问

    def test_a_document_that_went_into_the_other_account_set_keeps_where_it_went(self):
        """D-252：结果不明、其实录进了另一本：任务行记下单号与账套，人才知道去哪本作废；之后有了别的结论就清掉。"""
        made = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "sent"}])
        self.statuses = {"h1": {"state": "not_done", "reason": "push.result_unknown", "elsewhere": {"docnum": "HP0000334", "book": "69EXP\\TEST"}}}
        self.assertEqual(self.tasks.settle(made["name"])["documents"][0]["blocked_by"], "in: HP0000334 · 69EXP\\TEST")
        self.statuses["h1"]["elsewhere"]["absent"] = True   # 认得出是另一本：所选的那本里没有它
        self.assertEqual(self.tasks.settle(made["name"])["documents"][0]["blocked_by"], "only in: HP0000334 · 69EXP\\TEST")
        self.statuses = {"h1": {"state": "saved", "docnum": "HP0000340"}}
        self.assertEqual(self.tasks.settle(made["name"])["documents"][0]["blocked_by"], "")

    LOST = "cc_desktop.result_unknown"  # ERP 单据上记的结果不明（写账通道的码）

    def _lost_task(self):
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": "h1", "status": "sent"}], {}, "CCD-1", None)
        self.statuses = {"h1": {"state": "not_done", "reason": self.LOST}}
        self.assertEqual(self.tasks.settle(name)["status"], "attention")
        return name

    already = "already_queued"

    def _refusing(self, now):
        """交的那一刻产品才说这张已有一件、没有另交（ERP `push.send` 的 ``already_queued``），现状变成 ``now``。"""
        def submit(company, ids, batch, computer, answers):
            self.submitted.append(list(ids))
            self.statuses = {i: now for i in ids}
            return [{"doc_id": i, "status": self.already} for i in ids]

        self.package.products.submit = submit

    def test_a_late_receipt_reaches_the_task_of_an_erp_document_too(self):
        # 12-23 真机：停止后电脑补交了 RR0000677，单据已写入，对话一直「失败 1 张」、看不到单号
        name = self._lost_task()
        self.statuses = {"h1": {"state": "saved", "docnum": "RR0000677"}}
        done = self.tasks.settle(name)
        self.assertEqual((done["status"], done["documents"][0]["state"], done["documents"][0]["docnum"]), ("finished", "saved", "RR0000677"))
        self.assertEqual(done["documents"][0]["reason"], "")      # 「结果不明」不成立了，不留在行上

    def test_the_number_left_in_the_ledger_goes_with_its_own_receipt_only(self):
        """12-23 真机 D-19：Express 里留了一张未存完的单，任务记下那张的单号；再交一次停在别的原因上、没留下单，旧单号不跟着说。"""
        name = self._lost_task()
        self.statuses = {"h1": {"state": "not_done", "reason": "[OPERATOR_PARTIAL_SAVED] RR2400220", "docnum": "RR2400220"}}
        self.assertEqual(self.tasks.settle(name)["documents"][0]["docnum"], "RR2400220")
        self.package.products.submit = lambda company, ids, *_a, **_k: [{"doc_id": i, "status": "held", "reason": "choice_needed:item"} for i in ids]
        row = self.tasks.answer(name, "h1", [])["documents"][0]
        self.assertEqual((row["state"], row["reason"], row["docnum"]), ("not_done", "choice_needed:item", ""))
        self.statuses = {"h1": {"state": "not_done", "reason": "[OPERATOR_PARTIAL_SAVED] RR2400220", "docnum": "RR2400220"}}
        self.package.products.submit = lambda company, ids, *_a, **_k: [{"doc_id": i, "status": self.tasks.WAITING_FOR_CC} for i in ids]
        row = self.tasks.answer(name, "h1", [])["documents"][0]
        self.assertEqual((row["state"], row["docnum"]), ("queued", ""))  # 又排上了：这次还没有结果

    def test_an_unknown_one_sent_back_from_its_own_page_waits_again(self):
        name = self._lost_task()
        self.statuses = {"h1": {"state": "queued"}}
        out = self.tasks.settle(name)
        self.assertEqual((out["status"], out["documents"][0]["state"], out["finished_at"]), ("queued", "queued", ""))

    def test_a_retry_of_a_document_already_written_returns_its_number(self):
        saved = {"state": "saved", "docnum": "RR0000677"}
        for late in (False, True):  # 点之前已写成；交的那一刻才写成
            for many in (False, True):
                name = self._lost_task()
                self.submitted.clear()
                self._refusing(saved)
                if not late:
                    self.statuses = {"h1": saved}
                retry = (lambda: self.tasks.answer_many(name, {"h1": []})) if many else (lambda: self.tasks.answer(name, "h1", []))
                for _again in range(2):  # 旧页面上再点一次：还是那个单号，不再交
                    out = retry()
                    self.assertEqual((out["status"], out["documents"][0]["state"], out["documents"][0]["docnum"]),
                                     ("finished", "saved", "RR0000677"))
                self.assertEqual(len(self.submitted), int(late))

    def test_a_retry_of_a_document_already_waiting_stays_queued(self):
        for late in (False, True):
            name = self._lost_task()
            self._refusing({"state": "queued"})
            if not late:
                self.statuses = {"h1": {"state": "queued"}}
            out = self.tasks.answer(name, "h1", [])
            self.assertEqual((out["status"], out["documents"][0]["state"]), ("queued", "queued"))

    def test_continue_taken_twice_follows_the_push_in_both_products(self):
        # 12-23 Cowork 流程：点继续、保存时撞上后台收尾整笔重来，第二遍产品说已有一件（Cowork already_pending / already_success）：
        # 照现状写排队 / 已入账，不停在失败
        for code, now, state in (("already_queued", {"state": "queued"}, "queued"), ("already_pending", {"state": "queued"}, "queued"),
                                 ("already_success", {"state": "saved", "docnum": "RR1"}, "saved")):
            name = self.tasks.create("CO-1", "2026-10")["name"]
            self.tasks.attach(name, [{"doc_id": "h1", "status": "failed", "reason": self.tasks.STOPPED_REASON}], {}, "CCD-1", None)
            self.statuses, self.already = {"h1": {"state": "not_done", "reason": self.tasks.STOPPED_REASON}}, code
            self._refusing(now)
            out = self.tasks.resume(name)
            self.assertEqual((out["documents"][0]["state"], out["status"]), (state, "queued" if state == "queued" else "finished"), code)

    def test_a_retry_that_was_already_taken_returns_the_task(self):
        # 保存时撞上后台收尾、整笔重来：第一遍已经排上了，第二遍看到的是排队——不报「请求无效」、不另交；连点两次同样
        name = self._lost_task()
        self.tasks.answer(name, "h1", [])
        self.assertEqual(len(self.submitted), 1)
        self.statuses = {"h1": {"state": "queued"}}
        out = self.tasks.answer(name, "h1", [])
        self.assertEqual((out["status"], out["documents"][0]["state"], len(self.submitted)), ("queued", "queued", 1))

    def test_a_task_left_at_already_queued_heals_when_it_is_read_again(self):
        # 改之前点过重试的任务：记着 already_queued
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": "h1", "status": "already_queued"}], {}, "", None)
        self.statuses = {"h1": {"state": "saved", "docnum": "RR0000677"}}
        self.assertEqual(self.tasks.settle(name)["documents"][0]["docnum"], "RR0000677")

    def test_the_write_plan_is_told_a_document_was_already_entered(self):
        for refusing in (False, True):
            name = self._lost_task()
            doc = next(row for row in self.state["rows"] if row["name"] == name)
            self.statuses = {"h1": {"state": "saved", "docnum": "RR0000677"}}
            if refusing:  # 交的那一刻才写成
                doc["documents"][0]["reason"] = "[OPERATOR_STOPPED] stopped"
                self._refusing(self.statuses["h1"])
            handed, skipped = self.tasks.rehand(doc, ["h1"])
            self.assertEqual((handed, skipped), ([], [{"doc_id": "h1", "reason": "already_entered", "docnum": "RR0000677"}]))
            self.assertEqual((doc["status"], doc["documents"][0]["docnum"]), ("finished", "RR0000677"))

    def test_the_same_ticket_sent_into_a_started_task_is_skipped_with_the_earlier_number(self):
        # D-24：交过一次的任务里又交同一张票，产品回 written（原因是那张的单号）：跳过，不是没录成
        name = self._lost_task()
        doc = next(row for row in self.state["rows"] if row["name"] == name)
        self.package.products.submit = lambda company, ids, *_a, **_k: [{"doc_id": i, "status": "written", "reason": "RR0000685"} for i in ids]
        handed, skipped = self.tasks.rehand(doc, ["h9"], {}, (), fresh=["h9"], groups={"h9": "purchase"})
        self.assertEqual((handed, skipped), ([], [{"doc_id": "h9", "reason": "already_entered", "docnum": "RR0000685"}]))
        row = next(row for row in doc["documents"] if row["doc_id"] == "h9")
        self.assertEqual((row["state"], row["reason"]), ("skipped", "RR0000685"))

    def test_the_write_plan_puts_a_task_back_to_waiting_when_the_document_is_being_checked(self):
        name = self._lost_task()
        doc = next(row for row in self.state["rows"] if row["name"] == name)
        self.statuses = {"h1": {"state": "queued"}}               # 单据页已交回去核
        self.assertEqual(self.tasks.rehand(doc, ["h1"]), ([], [{"doc_id": "h1", "reason": "already_queued"}]))
        self.assertEqual((doc["status"], self.submitted), ("queued", []))

    def test_a_document_handed_back_remembers_which_button_was_pressed(self):
        name = self._lost_task()
        doc = next(row for row in self.state["rows"] if row["name"] == name)
        doc["documents"][0]["reason"] = "[OPERATOR_STOPPED] stopped"
        self.tasks.rehand(doc, ["h1"])                             # 新卡 / 写入计划上的「写入」
        self.assertEqual(doc["documents"][0]["handed_by"], "write")
        doc["documents"][0].update(state="not_done", reason="[OPERATOR_STOPPED] stopped")
        self.tasks._resubmit(doc, doc["documents"][:1], by=None)   # 后台再交：不是人点的，不改
        self.assertEqual(doc["documents"][0]["handed_by"], "write")
        self.tasks._resubmit(doc, doc["documents"][:1])            # 卡上自己的「继续」/「重试」
        self.assertEqual(doc["documents"][0]["handed_by"], "")

    def test_a_document_asked_for_again_that_was_not_handed_in_is_not_taken_for_entered(self):
        # 用户说了「再录一次」、这次停下要人选：产品那边还是上一次的已入账，不能当成录好了
        name = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(name, [{"doc_id": "h1", "status": "needs_choice", "reason": "choice_needed:item"}], {}, "", None)
        self.statuses = {"h1": {"state": "saved", "docnum": "RR1"}}
        self.assertEqual(self.tasks.settle(name)["documents"][0]["state"], "not_done")

    def test_a_stop_while_one_is_in_hand_is_noted_until_it_is_handed_in_again(self):
        # 12-23 D-27：点停止后手上这张录完才停，对话要当场看得出收到了（`feed` 按 stopping_at 写「正在停止」）
        name = self._started()
        doc = next(row for row in self.state["rows"] if row["name"] == name)
        self.withdrawn = {"h1": "writing", "h2": "withdrawn"}
        self.tasks.push_control(name, self.tasks.STOP, [])
        self.assertTrue(doc["stopping_at"])
        self.statuses = {"h1": {"state": "saved", "docnum": "RR1"}, "h2": {"state": "not_done", "reason": self.tasks.STOPPED_REASON}}
        self.assertEqual(self.tasks.settle(name)["status"], "attention")
        self.tasks.resume(name)
        self.assertFalse(doc["stopping_at"])                      # 点了继续：不再说正在停止
        self.withdrawn = {"h2": "withdrawn"}
        self.statuses = {}
        # 手上没有在录的：当场就停了、任务收掉，不出「正在停止」（`feed` 只在排队、在录时写）；时刻照记，正在交回去的那一趟靠它认（D-223）
        self.tasks.push_control(name, self.tasks.STOP, [])
        self.assertEqual(doc["status"], "attention")
        self.assertTrue(doc["stopping_at"])

    def test_all_entered_finishes_and_a_cancelled_one_stops(self):
        first = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(first["name"], [{"doc_id": "h1", "status": "sent"}], {}, "", None)
        self.statuses = {"h1": {"state": "saved", "docnum": "RR1"}}
        self.assertEqual(self.tasks.settle(first["name"])["status"], "finished")
        second = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(second["name"], [{"doc_id": "h2", "status": "sent"}], {}, "", None)
        self.statuses = {"h2": {"state": "cancelled"}}
        self.assertEqual(self.tasks.settle(second["name"])["status"], "stopped")

    def test_the_list_pages_newest_first(self):
        names = [self.tasks.create("CO-1", "2026-10")["name"] for _ in range(3)]
        self.tasks.update(names[0], title="touched")  # 改过的排到最前
        page = self.tasks.listing(0, 2)
        self.assertEqual([t["name"] for t in page["tasks"]], [names[0], names[2]])
        self.assertEqual(page["next"], 2)
        self.assertEqual([t["name"] for t in self.tasks.listing(2, 2)["tasks"]], [names[1]])
        self.assertIsNone(self.tasks.listing(2, 2)["next"])


    def _started(self, title=""):
        made = self.tasks.create("CO-1", "2026-10", title)
        self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "sent"}, {"doc_id": "h2", "status": "sent"},
                                         {"doc_id": "h3", "status": "needs_choice"}], {}, "CCD-1", None)
        return made["name"]

    def test_a_task_gets_one_conversation_kept_out_of_the_sidebar_and_its_note_names_the_task(self):
        name = self._started("<b>Siam</b> & Co")
        first = self.tasks.thread(name)
        self.assertEqual(self.tasks.thread(name), first)  # 第二次不再建
        self.assertEqual(len(self.state["sessions"]), 1)
        session = self.state["sessions"][0]
        self.assertEqual((session["operator_task"], session["title"]), (name, "<b>Siam</b> & Co"))
        self.assertEqual(self.tasks.read(name)["session_id"], first["session_id"])
        note = self.tasks.thread_note(name)
        self.assertIn(f'id="{name}"', note)
        self.assertIn("&lt;b&gt;Siam&lt;/b&gt; &amp; Co", note)  # 租户输入的公司名转义后才进系统消息
        self.frappe.session.user = "b@example.com"
        self.assertEqual(self.tasks.thread_note(name), "")  # 别人的任务不带说明
        with self.assertRaises(DoesNotExistError_):
            self.tasks.thread(name)

    def test_skip_and_redo_are_kept_only_for_documents_of_the_task_until_the_computer_takes_them(self):
        name = self._started()
        out = self.tasks.push_control(name, "skip", ["h2"])
        self.assertEqual(([c["doc_id"] for c in out["queued"]], out["computer"]), (["h2"], "CCD-1"))
        self.tasks.push_control(name, "retry", ["h3"])
        for bad in (("delete", ["h1"]), ("skip", ["x9"]), ("skip", [])):
            with self.assertRaises(_Throw):
                self.tasks.push_control(name, *bad)
        self.assertEqual([(c["action"], c["doc_id"]) for c in self.tasks.take_controls(name)], [("skip", "h2"), ("retry", "h3")])
        self.assertEqual(self.tasks.take_controls(name), [])  # 取走即清空
        draft = self.tasks.create("CO-1", "2026-11")
        with self.assertRaises(_Throw):
            self.tasks.push_control(draft["name"], "skip", ["h1"])  # 准备中没有可控的单
        self.allowed.clear()
        with self.assertRaises(PermissionError_):
            self.tasks.push_control(name, "skip", ["h1"])  # 公司权限收回后不再收

    def test_stopping_while_waiting_for_the_computer_takes_the_documents_back_at_once(self):
        """12-22 真机：等电脑时点停止只记下等电脑来取，电脑一上线先领单，照样录进账套。"""
        name = self._started()
        self.withdrawn = {"h1": "withdrawn", "h2": "withdrawn"}
        self.tasks.push_control(name, "retry", ["h3"])  # 之前交代的重做也作罢
        self.submitted.clear()
        self.assertEqual(self.tasks.push_control(name, "stop", [])["queued"], [])
        task = self.tasks.read(name)
        self.assertEqual({d["state"] for d in task["documents"]}, {"not_done"})
        self.assertEqual([d["reason"] for d in task["documents"]][:2], ["[OPERATOR_STOPPED]"] * 2)
        self.assertEqual(self.asked_back, [["h1", "h2"]])  # 只撤没定下来的
        self.assertNotIn(task["status"], ("queued", "running"))
        self.assertEqual(self.tasks.take_controls(name), [])
        self.tasks.settle(name)  # 电脑上线后的收尾：不再交、不再问成排队
        self.assertEqual(self.submitted, [])
        self.tasks.resume(name)  # 人点了「继续」才再交
        self.assertEqual(len(self.submitted), 1)

    def test_stopping_a_task_that_stays_open_still_tells_the_computer(self):
        """任务在录、单还没登记上来：没有东西可撤，也推不出「已停」，停止必须交给执行的那台电脑（流程 cc.operator.stop）。"""
        name = self._started()
        doc = sys.modules["frappe"].get_doc(self.tasks.DOCTYPE, name)
        doc.documents, doc.status = [], "running"
        doc.save()
        self.assertEqual([c["action"] for c in self.tasks.push_control(name, "stop", [])["queued"]], ["stop"])
        self.assertEqual([c["action"] for c in self.tasks.take_controls(name)], ["stop"])

    def test_stopping_with_one_document_in_the_computers_hands_still_tells_that_computer(self):
        made = self.tasks.create("CO-1", "2026-10")
        name = made["name"]
        self.tasks.attach(name, [{"doc_id": f"h{n}", "status": "sent"} for n in (1, 2, 3)], {}, "CCD-1", None)
        self.withdrawn = {"h1": "writing", "h2": "withdrawn", "h3": "settled"}
        self.statuses = {"h3": {"state": "saved", "docnum": "RR3"}}
        self.tasks.push_control(name, "retry", ["h2"])  # 之前交代的重做作罢：电脑取到的只有停止，不会把刚撤回的又交出去
        self.assertEqual([c["action"] for c in self.tasks.push_control(name, "stop", [])["queued"]], ["stop"])
        states = {d["doc_id"]: d["state"] for d in self.tasks.read(name)["documents"]}
        self.assertEqual(states, {"h1": "queued", "h2": "not_done", "h3": "saved"})
        self.assertEqual([c["action"] for c in self.tasks.take_controls(name)], ["stop"])

    def test_an_answer_resubmits_only_a_not_done_document_into_the_same_task(self):
        name = self._started()
        self.statuses = {"h1": {"state": "saved", "docnum": "RR1"}, "h2": {"state": "saved", "docnum": "RR2"}}
        self.assertEqual(self.tasks.settle(name)["status"], "attention")
        kept = self.tasks.answer(name, "h1", [{"kind": "account", "subject": "x", "value": "1"}])  # 已入账的不再交，回单号
        self.assertEqual((kept["documents"][0]["state"], kept["documents"][0]["docnum"], self.submitted), ("saved", "RR1", []))
        choice = [{"kind": "supplier", "subject": "Siam", "value": "S001", "label": "Siam Co"}]
        out = self.tasks.answer(name, "h3", choice)
        self.assertEqual(self.submitted, [("CO-1", ["h3"], {"id": name, "total": 1, "start_at": 0, "task": name, "book": ""}, "CCD-1", {"h3": choice})])
        self.assertEqual((out["status"], out["documents"][2]["state"], out["finished_at"]), ("queued", "queued", ""))
        # 重交进任务的对话（与开始卡出题、写入计划判定同一口径，11-17）
        self.assertEqual(self.submitted_in, [self.tasks.read(name)["session_id"]])
        self.assertTrue(self.submitted_in[0])

    def test_the_task_remembers_the_computer_its_documents_were_pinned_to(self):
        # 12-22：产品入队时钉的那台记在任务上，之后重交、作答都带着它；开始时没钉上的，重交时钉上了也记下
        self.assertEqual(self.tasks.computer_of([{"doc_id": "a"}, {"doc_id": "b", "computer": "D-1"}]), "D-1")
        self.assertEqual(self.tasks.computer_of([]), "")
        made = self.tasks.create("CO-1", "2026-10")["name"]
        self.tasks.attach(made, [{"doc_id": "h1", "status": "failed", "reason": "x"}], {}, "", None)
        products = self.package.products
        before = products.submit
        products.submit = lambda company, ids, batch, computer, answers: before(company, ids, batch, computer, answers) and [
            {"doc_id": i, "status": "sent", "computer": computer or "D-2"} for i in ids]
        self.tasks.answer(made, "h1", [])
        self.assertEqual((self.submitted[-1][3], self.tasks.read(made)["computer"]), ("", "D-2"))
        self.statuses = {"h1": {"state": "not_done", "reason": "y"}}
        self.tasks.settle(made)
        self.tasks.answer(made, "h1", [])
        self.assertEqual(self.submitted[-1][3], "D-2")
        # 原来那台够不到这本账了，产品改钉另一台：任务跟着记，不停在旧的那台上
        products.submit = lambda company, ids, batch, computer, answers: [{"doc_id": i, "status": "sent", "computer": "D-3"} for i in ids]
        self.tasks.settle(made)
        self.tasks.answer(made, "h1", [])
        self.assertEqual(self.tasks.read(made)["computer"], "D-3")

    def test_a_task_idle_for_seven_days_expires_and_its_cards_cannot_send_anything(self):
        # 设计 2026-11-09 2.3（主会话 11-09 定）+ 用户 11-13「卡片有效期照 DMS」：还有没处理的单、7 天没有任何动作 → 已失效；
        # 失效的任务里点卡片（作答 / 重试 / 继续）服务端不交单，回 expired（状态，不是报错）；判定在读的时候做，不加定时任务
        name = self._started()
        self.statuses = {"h3": {"state": "not_done", "reason": "choice_needed:party"}}
        self.tasks.settle(name)
        self.assertFalse(self.tasks.read(name)["expired"])
        self.state["now"] += datetime.timedelta(days=7, minutes=1)
        self.submitted.clear()
        choice = [{"kind": "party", "subject": "x", "value": "S1", "label": "S1"}]
        out = self.tasks.answer(name, "h3", choice)
        self.assertTrue(out["expired"])
        self.assertEqual(self.submitted, [])
        self.assertTrue(self.tasks.answer_many(name, {"h3": choice})["expired"])
        self.assertTrue(self.tasks.read(name)["expired"])
        self.assertEqual(self.submitted, [])

    def test_a_new_task_holding_the_same_document_expires_the_old_one(self):
        # 2.3 第二个条件：同一公司开了新的同类代录任务、已包含旧任务里没处理的票 → 旧任务失效（新任务照常）
        old = self._started()
        self.statuses = {"h3": {"state": "not_done", "reason": "choice_needed:party"}}
        self.tasks.settle(old)
        self.state["now"] += datetime.timedelta(hours=1)
        new = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(new["name"], [{"doc_id": "h3", "status": "sent"}], {}, "CCD-1", None)
        self.assertTrue(self.tasks.read(old)["expired"])
        self.assertFalse(self.tasks.read(new["name"])["expired"])
        # 新任务只含旧任务已录好的票：旧任务不失效
        other = self._started()
        self.statuses = {"h3": {"state": "not_done", "reason": "choice_needed:party"}, "h1": {"state": "saved", "docnum": "RR1"}}
        self.tasks.settle(other)
        self.state["now"] += datetime.timedelta(hours=1)
        later = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(later["name"], [{"doc_id": "h1", "status": "sent"}], {}, "CCD-1", None)
        self.assertFalse(self.tasks.read(other)["expired"])

    def test_a_conversation_whose_task_expired_is_listed_for_its_waiting_cards(self):
        # B04：卡片执行记录读的时候按「这段对话挂着的代录任务已失效」现算「已失效」（`sessions._operator_expired`）
        name = self._started()
        self.statuses = {"h3": {"state": "not_done", "reason": "choice_needed:party"}}
        self.tasks.settle(name)
        session = self.tasks.thread(name)["session_id"]
        self.assertEqual(self.tasks.expired_sessions([session]), set())
        self.state["now"] += datetime.timedelta(days=7, minutes=1)
        self.assertEqual(self.tasks.expired_sessions([session, "other"]), {session})
        self.assertEqual(self.tasks.expired_sessions([]), set())

    def test_a_finished_task_never_expires(self):
        made = self.tasks.create("CO-1", "2026-10")
        name = made["name"]
        self.tasks.attach(name, [{"doc_id": f"h{i}", "status": "sent"} for i in (1, 2)], {}, "CCD-1", None)
        self.statuses = {f"h{i}": {"state": "saved", "docnum": f"RR{i}"} for i in (1, 2)}
        self.assertEqual(self.tasks.settle(name)["status"], "finished")
        self.state["now"] += datetime.timedelta(days=30)
        self.assertFalse(self.tasks.read(name)["expired"])

    def test_starting_names_every_document_even_those_held_on_the_spot(self):
        """11-08 生产：当场停下等人选的单一直没有单号与对方，任务卡只能写内部编号。交单时就向产品要一次单号与对方。"""
        self.statuses = {f"h{i}": {"state": "not_done", "ref": f"IV69/0075{i}", "party": "Big C"} for i in (1, 2, 3)}
        name = self._started()
        rows = {row["doc_id"]: (row.get("ref"), row.get("party")) for row in self.tasks.read(name)["documents"]}
        self.assertEqual(rows, {f"h{i}": (f"IV69/0075{i}", "Big C") for i in (1, 2, 3)})

    def test_one_answer_sends_back_every_document_waiting_for_a_choice(self):
        """11-08 生产事故：同一客户在 24 张上各停一次、要答 24 遍。答了其中一张：这张带答案交回（产品记下），同一任务里别的
        「要人选」的一起交回（不重带答案，照记下的用），别的原因停下的不动。"""
        name = self._started()
        self.statuses = {"h1": {"state": "not_done", "reason": "choice_needed:party"},
                         "h2": {"state": "not_done", "reason": "choice_needed:party,item"},
                         "h3": {"state": "not_done", "reason": "[OPERATOR_STOPPED] stopped"}}
        self.tasks.settle(name)
        self.submitted.clear()
        choice = [{"kind": "party", "subject": "sales|0107536000633|00000", "value": "BIGC-002", "label": "Big C"}]
        out = self.tasks.answer(name, "h1", choice)
        self.assertEqual([(c[1], c[4]) for c in self.submitted], [(["h1"], {"h1": choice}), (["h2"], {})])
        self.assertEqual([d["state"] for d in out["documents"]], ["queued", "queued", "not_done"])

    def test_a_document_already_in_express_is_skipped_not_held(self):
        """用户 11-09：同一张票已写进 Express 的默认跳过——产品交单回 written（原因带单号），任务里记「已跳过」，不是要人处理的。"""
        made = self.tasks.create("CO-1", "2026-10")
        out = self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "sent"},
                                               {"doc_id": "h2", "status": "written", "reason": "IV69/00753"}], {}, "", None)
        self.assertEqual([(d["state"], d["reason"]) for d in out["documents"]], [("queued", ""), ("skipped", "IV69/00753")])

    def test_one_card_answers_several_documents_at_once(self):
        """11-08：同一题的几张合成一张卡，一次交来各张的答案（answer_many）；别的原因停下的不动，不认识的单整批拒。"""
        name = self._started()
        self.statuses = {"h1": {"state": "not_done", "reason": "choice_needed:party"},
                         "h2": {"state": "not_done", "reason": "choice_needed:party"},
                         "h3": {"state": "not_done", "reason": "[OPERATOR_STOPPED] stopped"}}
        self.tasks.settle(name)
        self.submitted.clear()
        choice = [{"kind": "party", "subject": "sales|0107536000633|00000", "value": "BIGC-002", "label": "Big C"}]
        out = self.tasks.answer_many(name, {"h1": choice, "h2": choice})
        self.assertEqual([(c[1], c[4]) for c in self.submitted], [(["h1", "h2"], {"h1": choice, "h2": choice})])
        self.assertEqual([d["state"] for d in out["documents"]], ["queued", "queued", "not_done"])
        with self.assertRaises(_Throw):
            self.tasks.answer_many(name, {"zz": choice})

    def test_one_card_skips_documents_that_moved_on_while_it_was_open(self):
        """12-18：卡开着时其中一张已往前走（别的设备单张交回了、已在队列）：只交其余几张，不整张拒；全都往前走了就不交、回此刻的任务。"""
        name = self._started()
        self.statuses = {"h1": {"state": "not_done", "reason": "choice_needed:party"},
                         "h2": {"state": "not_done", "reason": "[OPERATOR_STOPPED] stopped"}}
        self.tasks.settle(name)
        choice = [{"kind": "party", "subject": "sales|0107536000633|00000", "value": "BIGC-002", "label": "Big C"}]
        self.tasks.answer(name, "h1", choice)                     # 另一台设备上先答了 h1
        self.submitted.clear()
        out = self.tasks.answer_many(name, {"h1": choice, "h2": choice})
        self.assertEqual([(c[1], c[4]) for c in self.submitted], [(["h2"], {"h2": choice})])
        self.assertEqual([d["state"] for d in out["documents"]][:2], ["queued", "queued"])
        self.submitted.clear()
        out = self.tasks.answer_many(name, {"h1": choice, "h2": choice})
        self.assertEqual(self.submitted, [])
        self.assertIn("documents", out)

    def test_a_retry_resubmits_a_document_the_computer_skipped_or_held_with_no_answers(self):
        # 单张「重试」走作答同一条路（answers 空）：CC 停止跳过的单在站点上是「未完成」（原因 [OPERATOR_STOPPED]）；任务还记着
        # 排队的先问产品一次（CC 回执了、任务还没收尾）；结果不明的不重交（要人先在 Express 核对）
        name = self._started()
        self.statuses = {"h1": {"state": "not_done", "reason": "[OPERATOR_STOPPED] stopped"}}
        out = self.tasks.answer(name, "h1", [])
        self.assertEqual(self.submitted, [("CO-1", ["h1"], {"id": name, "total": 1, "start_at": 0, "task": name, "book": ""}, "CCD-1", {"h1": []})])
        self.assertEqual(out["documents"][0]["state"], "queued")
        self.statuses = {"h2": {"state": "not_done", "reason": "push.result_unknown"}}
        out = self.tasks.answer(name, "h2", [])  # 点的这会儿原来那台电脑核不了了：不交、不报错，卡按此刻的样子改成问人（12-24）
        self.assertEqual((out["documents"][1]["state"], out["documents"][1]["reason"], len(self.submitted)), ("not_done", "push.result_unknown", 1))
        self.statuses = {"h2": {"state": "saved", "docnum": "RR2"}}
        self.assertEqual(self.tasks.answer(name, "h2", [])["documents"][1]["docnum"], "RR2")  # 已入账的不再交，回单号
        self.assertEqual(len(self.submitted), 1)

    def _stopped_batch(self):
        """CC 登录失败整批停：h1 卡住（登录失败）、h2 停止跳过、h3 交单时就要人选（与整批停无关）。"""
        name = self._started()
        self.statuses = {"h1": {"state": "not_done", "reason": "[OPERATOR_LOGIN_FAILED] login window"},
                         "h2": {"state": "not_done", "reason": "[OPERATOR_STOPPED] stopped"}}
        return name

    def test_resume_hands_back_only_the_documents_the_batch_stop_left_undone(self):
        name = self._stopped_batch()
        out = self.tasks.resume(name)                              # 没收尾也先以站点为准收尾一次
        self.assertEqual(self.submitted, [("CO-1", ["h1", "h2"], {"id": name, "total": 2, "start_at": 0, "task": name, "book": ""}, "CCD-1", {})])
        self.assertEqual([(d["doc_id"], d["state"]) for d in out["documents"]],
                         [("h1", "queued"), ("h2", "queued"), ("h3", "not_done")])
        self.assertEqual((out["status"], out["finished_at"]), ("queued", ""))
        self.statuses = {}
        with self.assertRaises(_Throw):
            self.tasks.resume(name)                                # 已交回、还在队列：不再交

    def test_resume_is_only_for_the_owner_of_a_stopped_task_with_something_to_hand_back(self):
        # 测试替身不回滚：每种拒绝各用一个新任务（真站点 frappe.throw 整个请求回滚）
        name = self._stopped_batch()
        self.statuses["h2"] = {"state": "queued"}
        with self.assertRaises(_Throw):
            self.tasks.resume(name)                                # 还有单在路上：任务没停下
        name = self._stopped_batch()
        self.statuses["h1"] = {"state": "saved", "docnum": "RR1"}
        self.statuses["h2"] = {"state": "not_done", "reason": "[OPERATOR_PARTY_MISSING] x"}
        with self.assertRaises(_Throw):
            self.tasks.resume(name)                                # 没有因整批停没录成的单（要人处理的单走单张重试）
        name = self._stopped_batch()
        self.frappe.session.user = "b@example.com"
        with self.assertRaises(DoesNotExistError_):
            self.tasks.resume(name)                                # 别人的任务
        self.frappe.session.user = "a@example.com"
        self.allowed.clear()
        with self.assertRaises(PermissionError_):
            self.tasks.resume(name)                                # 公司权限收回
        self.allowed.add("CO-1")
        draft = self.tasks.create("CO-1", "2026-11")
        with self.assertRaises(_Throw):
            self.tasks.resume(draft["name"])                       # 准备中没有可继续的
        self.assertEqual(self.submitted, [])
        self.statuses = {"h1": {"state": "not_done", "reason": "[OPERATOR_NETWORK_DOWN] x"},
                         "h2": {"state": "not_done", "reason": "[OPERATOR_PARTY_MISSING] x"}}
        self.assertEqual(self.tasks.resume(name)["documents"][0]["state"], "queued")
        self.assertEqual(self.submitted[-1][1], ["h1"])            # 只交整批停留下的那张
        self.assertEqual(self.tasks.RESUMABLE, self.package.contracts.BATCH_STOPPERS | {"stopped"})

    def test_the_tools_number_documents_in_task_order_and_refuse_ones_outside_it(self):
        import json

        sys.modules["pearnly_core.express_operator"].tasks = self.tasks
        spec = importlib.util.spec_from_file_location(
            "op_tools", ROOT / "apps/pearnly_core/pearnly_core/express_operator/tools.py")
        tools = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tools)
        name = self._started()
        self.statuses = {"h1": {"state": "saved", "docnum": "RR1"}}
        seen = json.loads(tools.status({"task": name}))
        self.assertEqual([(d["n"], d["doc_id"], d["state"]) for d in seen["documents"]],
                         [(1, "h1", "saved"), (2, "h2", "queued"), (3, "h3", "not_done")])
        self.assertEqual(seen["counts"], {"saved": 1, "queued": 1, "not_done": 1})
        done = json.loads(tools.control({"task": name, "action": "skip", "documents": ["2"]}))
        self.assertEqual([c["doc_id"] for c in done["queued"]], ["h2"])  # 「第 2 张」对上任务里的第二张
        # 执行电脑只在关着时给名称，设备号不给模型（12-22）
        self.assertEqual((seen["computer"], done["computer"]), ("", ""))
        self.offline = {"CCD-1": "OFFICE-PC"}
        self.assertEqual(json.loads(tools.status({"task": name}))["computer"], "OFFICE-PC")
        # 不在任务里的单：不抛错，回 not_in_task（12-03 拼车：开始前跳过的票，任务后说「那张也录」报请求无效）
        self.package.api = types.SimpleNamespace(source_rows=lambda company, period: [
            {"doc_id": "h9", "group": "purchase", "ref": "INV-9"}, {"doc_id": "h8", "group": "skip", "ref": "INV-8"}])
        sys.modules["pearnly_core.express_operator.api"] = self.package.api
        self.addCleanup(sys.modules.pop, "pearnly_core.express_operator.api", None)
        self.state["rows"][-1]["left_out"] = json.dumps(["h9"])  # 开始前说过不录
        out = json.loads(tools.control({"task": name, "action": "retry", "documents": ["9", "INV-9", "INV-8"]}))
        self.assertEqual(self.tasks.left_out(self.state["rows"][-1]), [])  # 要录：拿回，下一份写入计划会列它
        self.assertIn("whether to enter them now", out["note"])
        self.assertEqual((out["status"], out["not_in_task"]), ("not_in_task", ["9", "INV-9", "INV-8"]))
        self.assertEqual(out["still_waiting"], [{"doc_id": "h9", "ref": "INV-9"}])  # 「不入账」组的不算待录
        self.assertNotIn("queued", out)
        mixed = json.loads(tools.control({"task": name, "action": "skip", "documents": ["1", "INV-9"]}))
        self.assertEqual(([c["doc_id"] for c in mixed["queued"]], mixed["not_in_task"]), (["h1"], ["INV-9"]))
        self.assertEqual({t["name"] for t in tools.TOOLS}, set(tools.STEP_NAMES))
        # 没录成的原因交给模型的是产品给的那句话（测试机1 11-12：模型把「choice_needed:account_set」原样说给用户），码另放
        # reason_code；产品没声明 reason_text、给不出话的照原样
        # （第 3 张交单时停在要人选，任务记的原因是码 needs_choice；ERP 记的是 choice_needed:account_set 这类）
        self.tasks.products.reason_text = lambda reason: "Choose before writing" if reason == "needs_choice" else ""
        seen = json.loads(tools.status({"task": name}))
        third = seen["documents"][2]
        self.assertEqual((third["reason"], third["reason_code"]), ("Choose before writing", "needs_choice"))
        self.assertNotIn("reason_code", seen["documents"][0])
        self.tasks.products.reason_text = lambda reason: ""
        self.assertEqual(json.loads(tools.status({"task": name}))["documents"][2]["reason"], "needs_choice")

    def test_before_the_task_starts_the_status_lists_what_it_will_enter_and_the_dropped_files(self):
        # 11-16 H3：准备中的任务里 CC 只看得到「还没录」，不知道放进来的票已识别，叫用户去采购页上传。准备中的状态带上待录的单
        # （产品 sources，同写入计划那份清单）与对话里放进来的每一份此刻识别到哪（uploads.read）
        import json

        sys.modules["pearnly_core.express_operator"].tasks = self.tasks
        asked = []
        self.tasks.products.sources = lambda company, period, offset, limit: asked.append((company, period, offset, limit)) or {
            "documents": [{"doc_id": "I:LI-1", "kind": "purchase", "group": "purchase", "date": "2026-10-03", "party": "Siam",
                           "ref": "INV-1", "total": "107.00", "stopped": ""},
                          {"doc_id": "P:PI-9", "kind": "purchase", "group": "skip", "ref": "X"}],
            "total": 2}
        uploads = types.ModuleType("pearnly_core.express_operator.uploads")
        uploads.read = lambda name: {"task": name, "uploads": [
            {"filename": "h3.jpg", "state": "done", "batch": "B1",
             "documents": [{"doc_id": "I:LI-1", "ref": "INV-1", "party": "Siam", "date": "2026-10-03", "waiting": True}]}]}
        sys.modules["pearnly_core.express_operator.uploads"] = uploads
        self.package.uploads = uploads
        self.addCleanup(sys.modules.pop, "pearnly_core.express_operator.uploads", None)
        # 列出快照（`listed`）照真模块记在任务上（替身 frappe 的 set_value）
        sys.modules["pearnly_core.express_operator.tasks"] = self.tasks
        self.package.tasks = self.tasks
        listed_spec = importlib.util.spec_from_file_location(
            "pearnly_core.express_operator.listed", ROOT / "apps/pearnly_core/pearnly_core/express_operator/listed.py")
        self.package.listed = importlib.util.module_from_spec(listed_spec)
        listed_spec.loader.exec_module(self.package.listed)
        sys.modules["pearnly_core.express_operator.listed"] = self.package.listed
        self.addCleanup(sys.modules.pop, "pearnly_core.express_operator.listed", None)
        spec = importlib.util.spec_from_file_location(
            "op_tools", ROOT / "apps/pearnly_core/pearnly_core/express_operator/tools.py")
        tools = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tools)
        made = self.tasks.create("CO-1", "2026-10")
        seen = json.loads(tools.status({"task": made["name"]}))
        self.assertEqual(asked, [("CO-1", "2026-10", 0, tools.WAITING_SHOWN)])
        self.assertEqual(seen["waiting"], [{"doc_id": "I:LI-1", "kind": "purchase", "date": "2026-10-03", "party": "Siam",
                                            "ref": "INV-1", "total": "107.00", "sent_here": True}])  # 移到「不入账」的不列；对话里交的标出来
        self.assertEqual(seen["waiting_total"], 2)
        self.assertEqual(seen["uploads"], [{"filename": "h3.jpg", "state": "done", "documents": [
            {"doc_id": "I:LI-1", "ref": "INV-1", "party": "Siam", "date": "2026-10-03"}]}])
        self.assertIn("never send the user elsewhere to upload", seen["next"])
        self.assertNotIn("no_computer", seen)  # 本人有能写的电脑
        # 本人一台能写的电脑都没有：给模型单据页同一句，照话告诉用户，不说「已交给电脑」（11-16 H 组）
        self.tasks.products.computer_words = lambda company, user: "CC Desktop not connected"
        self.assertEqual(json.loads(tools.status({"task": made["name"]}))["no_computer"], "CC Desktop not connected")
        self.tasks.products.computer_words = lambda company, user: ""
        # 开始以后不再带这两项（任务里的单以 documents 为准）
        name = self._started()
        self.assertNotIn("waiting", json.loads(tools.status({"task": name})))

    def _tools(self, sources):
        """tools 模块，产品的待录清单换成 ``sources``（同 `api.source_rows` 那份）；准备中的状态读到的同一份。"""
        sys.modules["pearnly_core.express_operator"].tasks = self.tasks
        self.package.api = types.SimpleNamespace(source_rows=lambda company, period: [dict(row) for row in sources])
        sys.modules["pearnly_core.express_operator.api"] = self.package.api
        self.addCleanup(sys.modules.pop, "pearnly_core.express_operator.api", None)
        self.tasks.products.sources = lambda company, period, offset, limit: {"documents": [dict(r) for r in sources],
                                                                              "total": len(sources)}
        self.package.uploads = types.SimpleNamespace(read=lambda name: {"uploads": []})
        self.package.listed = types.SimpleNamespace(remember=lambda name, company, rows: {}, gone=lambda *a, **k: [])
        spec = importlib.util.spec_from_file_location(
            "op_tools", ROOT / "apps/pearnly_core/pearnly_core/express_operator/tools.py")
        tools = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tools)
        return tools

    def test_before_the_start_skip_leaves_a_waiting_document_out_of_this_task_and_redo_puts_it_back(self):
        # 12-03 拼车 O2：代录还没开始时让 CC 跳过待录的几张，两次「请求无效」、写入计划卡住（control 只认已交的单、
        # push_control 准备中一律拒）。准备中跳过记在任务上（left_out，票本身不动），重做拿回；认不出的照实回，不笼统拒
        import json

        tools = self._tools([{"doc_id": "I:LI-1", "group": "purchase", "ref": "INV-1", "party": "Siam"},
                             {"doc_id": "I:LI-2", "group": "purchase", "ref": "INV-2"},
                             {"doc_id": "I:LI-3", "group": "purchase", "ref": "SAME"}, {"doc_id": "I:LI-4", "group": "purchase", "ref": "SAME"},
                             {"doc_id": "P:PI-9", "group": "skip", "ref": "X"}])
        made = self.tasks.create("CO-1", "2026-10")
        name = made["name"]
        out = json.loads(tools.control({"task": name, "action": "skip", "documents": ["INV-1", "I:LI-2", "NOPE", "X"]}))
        self.assertEqual((out["status"], out["left_out"], out["not_waiting"]),
                         ("left_out", ["I:LI-1", "I:LI-2"], ["NOPE", "X"]))  # 票号、单号都认；不在待录清单的（含「不入账」组）照实回
        seen = json.loads(tools.status({"task": name}))
        self.assertEqual([row["doc_id"] for row in seen["waiting"]], ["I:LI-3", "I:LI-4"])
        self.assertEqual(seen["waiting_total"], 3)  # 「不入账」组那张仍算在资料总数里（同原口径）
        self.assertEqual([row["doc_id"] for row in seen["left_out"]], ["I:LI-1", "I:LI-2"])
        self.assertEqual(seen["left_out"][0]["ref"], "INV-1")
        self.assertIn("left_out", seen["next"])
        back = json.loads(tools.control({"task": name, "action": "retry", "documents": ["I:LI-2"]}))
        self.assertEqual((back["status"], back["left_out"]), ("put_back", ["I:LI-1"]))
        self.assertEqual([row["doc_id"] for row in json.loads(tools.status({"task": name}))["waiting"]], ["I:LI-2", "I:LI-3", "I:LI-4"])
        again = json.loads(tools.control({"task": name, "action": "retry", "documents": ["I:LI-2"]}))
        self.assertEqual((again["status"], again["not_waiting"]), ("not_waiting", ["I:LI-2"]))  # 没说过不录的：不算拿回
        none = json.loads(tools.control({"task": name, "action": "skip", "documents": ["ZZ"]}))
        self.assertEqual((none["status"], none["not_waiting"]), ("not_waiting", ["ZZ"]))  # 一张都认不出：不记、不抛
        both = json.loads(tools.control({"task": name, "action": "skip", "documents": ["SAME"]}))
        self.assertEqual((both["status"], both["several"]), ("not_waiting", {"SAME": ["I:LI-3", "I:LI-4"]}))  # 同号几张：不猜
        self.assertEqual(self.tasks.left_out(self.state["rows"][0]), ["I:LI-1"])
        with self.assertRaises(_Throw):
            tools.control({"task": name, "action": "delete", "documents": ["I:LI-1"]})
        # 已交给电脑的任务照旧走 push_control（按编号），left_out 只给准备中的任务
        started = self._started()
        done = json.loads(tools.control({"task": started, "action": "skip", "documents": ["2"]}))
        self.assertEqual([c["doc_id"] for c in done["queued"]], ["h2"])
        # 12-25：撞上后台正在存同一个任务，整笔重来，不报错
        real, tried = self.tasks.push_control, []

        def busy_once(*args):
            tried.append(args)
            if len(tried) == 1:
                raise sys.modules["frappe"].QueryDeadlockError("changed since it was read")
            return real(*args)

        with mock.patch.object(self.tasks, "push_control", busy_once):
            done = json.loads(tools.control({"task": started, "action": "skip", "documents": ["2"]}))
        self.assertEqual((len(tried), [c["doc_id"] for c in done["queued"]]), (2, ["h2"]))
        with self.assertRaises(_Throw):
            self.tasks.leave_out(started, "skip", ["h1"])
        self.allowed.clear()
        with self.assertRaises(PermissionError_):
            self.tasks.leave_out(name, "skip", ["I:LI-2"])  # 公司权限收回后不再收

    def test_a_started_task_takes_in_a_document_still_waiting_that_the_user_now_wants_entered(self):
        # 12-03 拼车：开始前说过不录的票，任务结束后在同一对话说「那张也录」→ 请求无效。CC 问过、用户同意现在录：写入计划只列这张，
        # 开始时作为新的一行交进同一任务（调用方按待录清单认过的 fresh）；不在清单里的照旧 not_in_task
        name = self._started()
        self.statuses = {d: {"state": "saved", "docnum": "RR" + d} for d in ("h1", "h2", "h3")}
        self.assertIn(self.tasks.settle(name)["status"], ("finished", "attention"))
        self.tasks.products.status = lambda company, ids: [{"doc_id": i, **self.statuses.get(i, {"state": "queued"}),
                                                            "ref": "INV-" + i} for i in ids]
        doc = self.frappe.get_doc(self.tasks.DOCTYPE, name)
        results, skipped = self.tasks.rehand(doc, ["h4", "h5"], {}, (), fresh=["h4"], groups={"h4": "purchase"})
        self.assertEqual(results, [{"doc_id": "h4", "status": "queued"}])
        self.assertEqual(skipped, [{"doc_id": "h5", "reason": self.tasks.NOT_IN_TASK}])
        self.assertEqual(self.submitted[-1][1], ["h4"])
        view = self.tasks.read(name)
        self.assertEqual(view["status"], "queued")
        row = [r for r in view["documents"] if r["doc_id"] == "h4"][0]
        self.assertEqual((row["state"], row["doc_group"], row["ref"]), ("queued", "purchase", "INV-h4"))

    def test_put_back_takes_documents_out_of_left_out_after_the_start(self):
        made = self.tasks.create("CO-1", "2026-10")
        self.tasks.leave_out(made["name"], "skip", ["a", "b"])
        self.tasks.attach(made["name"], [{"doc_id": "c", "status": "sent"}], {}, "CCD-1", None)
        self.assertEqual(self.tasks.put_back(made["name"], ["a"]), ["b"])
        self.assertEqual(self.tasks.left_out(self.state["rows"][0]), ["b"])

    def test_attention_lists_tasks_that_need_you_counting_each_document_once(self):
        # 主会话 11-03：「待处理」里的代录一组只算「需要你处理」的任务；任务里没录成的单都已在产品自己的待处理里列着的不另算
        first = self.tasks.create("CO-1", "2026-10")
        self.tasks.attach(first["name"], [{"doc_id": "h1", "status": "needs_choice"}], {}, "", None)
        second = self.tasks.create("CO-1", "2026-09")
        self.tasks.attach(second["name"], [{"doc_id": "h2", "status": "needs_choice"}, {"doc_id": "h3", "status": "sent"}], {}, "", None)
        self.tasks.create("CO-1", "2026-08")                                           # 准备中：不算
        out = self.tasks.attention()
        self.assertEqual(out["total"], 1)                                              # second 还有排着的：等电脑空闲，不算
        self.assertEqual(([t["name"] for t in out["tasks"]], out["companies"]), ([first["name"]], {"CO-1": 1}))
        self.assertNotIn("documents", out["tasks"][0])
        self.listed = {"h1"}                                                           # h1 已在产品的待处理里：同一张单只算一次
        self.assertEqual(self.tasks.attention(), {"total": 0, "companies": {}, "tasks": []})
        self.frappe.session.user = "b@example.com"
        self.listed = set()
        self.assertEqual(self.tasks.attention()["total"], 0)                           # 只给本人
        self.frappe.session.user = "a@example.com"
        self.frappe.conf["pearnly_product"] = "erp"
        self.assertEqual(self.tasks.attention()["total"], 0)                           # 只在本站产品

    def test_every_change_is_announced_to_the_owner_after_commit(self):
        made = self.tasks.create("CO-1", "2026-10")
        self.tasks.update(made["name"], title="进项")
        self.tasks.attach(made["name"], [{"doc_id": "h1", "status": "needs_choice"}], {}, "", None)
        self.tasks.delete(made["name"])
        pushed = self.state["pushed"]
        self.assertEqual({(event, user, after) for event, _m, user, after in pushed},
                         {(self.tasks.EVENT, "a@example.com", True)})
        self.assertEqual([m["op"] for _e, m, _u, _a in pushed], ["upsert", "upsert", "upsert", "delete"])
        self.assertEqual([m["task"]["status"] for _e, m, _u, _a in pushed[:3]], ["preparing", "preparing", "attention"])
        self.assertNotIn("documents", pushed[2][1]["task"])
        self.assertEqual(pushed[3][1], {"op": "delete", "name": made["name"]})
        # 每次保存（不含删除）同时把代录会话里新出现的事件推给会话主人（feed.publish，统一对话框架 14.2）
        self.assertEqual(self.state["fed"], [(made["name"], f"op_{made['name']}")] * 3)

    def test_deleting_a_task_deletes_its_conversation(self):
        name = self._started()
        self.tasks.thread(name)
        self.statuses = {d: {"state": "saved"} for d in ("h1", "h2")}
        self.tasks.settle(name)
        self.tasks.delete(name)
        self.assertEqual(self.state["sessions"], [])


if __name__ == "__main__":
    unittest.main()
