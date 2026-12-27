"""Cowork 推送结果不明的票此刻怎么办（`push.recheck`，用户 12-24 与 ERP 一份判据）：原来那台电脑能核的由它核，核不了的问人。

    python3 tests/test_cowork_push_recheck.py
"""
import ast
import importlib.util
import json
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_core")]
APP = ROOT / "apps/pearnly_cowork/pearnly_cowork"
from pearnly_core.express_rules.targets.identity import normalize_express_account_key  # noqa: E402

KEY = normalize_express_account_key("//srv/acc/69exp/test")


class Row(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


STATE = types.SimpleNamespace(rows={}, lost=0, peers={}, reach={KEY}, queries=[], expired=[], recovered=[], commits=0, earlier=False, broken=(), errors=[], waiting=[])


def _module(name, **values):
    module = types.ModuleType(name)
    module.__dict__.update(values)
    sys.modules[name] = module
    parent, _, child = name.rpartition(".")
    if parent in sys.modules:
        setattr(sys.modules[parent], child, module)
    return module


frappe = types.ModuleType("frappe")
frappe.log_error = lambda title="", message="": STATE.errors.append(title)
frappe.get_traceback = lambda *a, **k: ""
frappe.whitelist = lambda **k: (lambda fn: fn)
frappe.clear_messages = lambda: None
frappe.get_doc = lambda doctype, name: Row(STATE.rows[name])
frappe.db = types.SimpleNamespace(
    get_value=lambda doctype, name, fields, as_dict=False, for_update=False: Row(STATE.rows[name]) if as_dict else "R1" if name == "H1" else None,
    sql_list=lambda query, values: STATE.queries.append(" ".join(query.split())) or list(STATE.expired),
    commit=lambda: setattr(STATE, "commits", STATE.commits + 1), rollback=lambda: None)
frappe._ = lambda text: text
sys.modules["frappe"] = frappe
for package in ("pearnly_cowork", "pearnly_cowork.connections", "pearnly_cowork.push", "pearnly_cowork.push.native"):
    _module(package, __path__=[])
_module("pearnly_cowork.connections.pool", presence=lambda connection: STATE.peers,
        writable_reach=lambda connection, device: STATE.reach)
_module("pearnly_cowork.push.native.contracts", ReservationContext=lambda *a, **k: (a, k))
_module("pearnly_cowork.push.native.service", RECORD="Cowork Push Record", UNKNOWN_REASON="ERP_CONFIRMED_PUSH_RESULT_UNKNOWN",
        lost_attempts=lambda row: STATE.lost, now_utc=lambda: "NOW", trusted_adapter_context=lambda *a: a,
        allow_redelivery=lambda name: STATE.rows[name].update(withdraw_requested=0),
        written_earlier=lambda row: STATE.earlier, recover_expired=lambda name, **k: _recover(name))


def _recover(name):
    if name in STATE.broken:
        raise RuntimeError("bad row")
    STATE.recovered.append(name)


TOLD = []
_module("pearnly_core.express_operator", __path__=[])
_module("pearnly_core.express_operator.tasks", DOCUMENT="Task Document", OPEN_STATES=("pending", "queued"))
_module("pearnly_core.express_operator.feed", receipt=TOLD.append)
frappe.db.sql = lambda query, values, as_dict=False: STATE.queries.append(" ".join(query.split())) or [Row(r) for r in STATE.waiting]
spec = importlib.util.spec_from_file_location("pearnly_cowork.push.recheck", APP / "push/recheck.py")
recheck = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recheck)


class Outlet(unittest.TestCase):
    def setUp(self):
        STATE.rows = {"R1": {"name": "R1", "connection": "C1", "account_key": KEY, "status": "manual", "result_unknown": 1, "actor": "a",
                             "reason": "ERP_CONFIRMED_PUSH_RESULT_UNKNOWN", "written_by_device": "PC-1", "withdraw_requested": 0, "history": "H1",
                             "history_version": 1, "connection_revision": 1, "workspace": "W", "lease_owner": "o"}}
        STATE.lost, STATE.peers, STATE.reach = 1, {"PC-1": {"online": True, "version": "1.12.49"}}, {KEY}
        STATE.queries, STATE.expired, STATE.recovered = [], [], []
        STATE.earlier, STATE.broken, STATE.errors, STATE.waiting = False, (), [], []
        TOLD.clear()

    def test_the_computer_that_had_it_checks_by_itself_and_a_person_is_asked_only_when_it_cannot(self):
        self.assertEqual(recheck.outlet("R1"), "checking")             # 它来领单就会重发给它
        self.assertEqual(recheck.again("H1"), "R1")
        STATE.rows["R1"]["withdraw_requested"] = 1
        self.assertEqual(recheck.outlet("R1"), "recheck")              # 人点过撤回：点【重试】才去核
        self.assertEqual((recheck.again("H1"), recheck.outlet("R1")), ("R1", "checking"))
        for name, change in (("lost three times", lambda: setattr(STATE, "lost", 3)),
                             ("offline", lambda: STATE.peers["PC-1"].update(online=False)),
                             ("removed", lambda: STATE.peers.clear()),
                             ("cannot tell a re-sent job", lambda: STATE.peers["PC-1"].update(version="1.0.0")),
                             ("no longer reaches the books", lambda: STATE.reach.clear()),
                             ("written by the server", lambda: STATE.rows["R1"].update(written_by_device="")),
                             ("an earlier push of it did land", lambda: setattr(STATE, "earlier", True)),
                             ("a re-send was refused", lambda: STATE.rows["R1"].update(reason="ERP_CONFIRMED_PUSH_RESULT_UNKNOWN: redeliver_refused")),
                             ("an old mark that is never re-sent", lambda: STATE.rows["R1"].update(reason="ERR_MRERP_LEGACY_MENU_UNVERIFIED"))):
            for stopped in (0, 1):
                with self.subTest(name=name, stopped=stopped):
                    self.setUp()
                    STATE.rows["R1"]["withdraw_requested"] = stopped
                    change()
                    self.assertEqual((recheck.outlet("R1"), recheck.again("H1")), ("ask", ""))

    def test_another_account_set_is_not_the_same_destination(self):
        for connection, account_set, other in (("C1", None, False), ("C1", KEY, False), ("C2", None, True), ("C1", "//srv/acc/69exp/other", True)):
            self.assertEqual(recheck.elsewhere("R1", connection, account_set), other)

    def test_what_is_not_an_unknown_result_has_no_outlet(self):
        for change in ({"status": "success"}, {"status": "leased"}, {"result_unknown": 0}):
            self.setUp()
            STATE.rows["R1"].update(change)
            self.assertEqual((recheck.outlet("R1"), recheck.again("H1")), ("", ""))
        self.assertEqual(recheck.outlet(None), "")

    def test_list_rows_carry_the_outlet_only_when_unknown(self):
        rows = [{"push_unknown": 1, "last_push_record": "R1"}, {"push_unknown": 1, "last_push_record": None}, {"last_push_record": "R1"}]
        recheck.mark(rows)
        self.assertEqual([row.get("push_outlet") for row in rows], ["checking", "ask", None])


class Sweep(unittest.TestCase):
    setUp = Outlet.setUp

    def test_an_expired_write_is_taken_back_without_another_computer_and_an_idle_sweep_is_two_indexed_queries(self):
        self.assertEqual((recheck.sweep(), len(STATE.queries), STATE.recovered, TOLD), (0, 2, [], []))
        self.assertIn("WHERE status='leased' AND lease_expires_at<=%s", STATE.queries[1])
        self.assertIn("WHERE r.status='manual'", STATE.queries[0])
        spec = json.loads((APP / "pearnly_cowork/doctype/cowork_push_record/cowork_push_record.json").read_text(encoding="utf-8"))
        self.assertEqual(next(f.get("search_index") for f in spec["fields"] if f["fieldname"] == "status"), 1)  # 不扫全表
        STATE.expired = ["R1"]
        self.assertEqual((recheck.sweep(), STATE.recovered), (0, []))       # 那台还在线：由它自己续租约
        STATE.peers["PC-1"]["online"] = False
        self.assertEqual((recheck.sweep(), STATE.recovered), (1, ["R1"]))

    def test_an_operator_task_still_showing_it_as_being_entered_is_told_once_its_computer_is_gone(self):
        STATE.waiting = [{"name": "R1", "history": "H1"}]
        recheck.sweep()
        self.assertEqual(TOLD, [])             # 那台在线：等它核
        STATE.peers["PC-1"]["online"] = False
        recheck.sweep()
        self.assertEqual(TOLD, [["H1"]])

    def test_one_bad_record_does_not_stop_the_rest(self):
        STATE.rows["R0"], STATE.expired, STATE.broken = dict(STATE.rows["R1"], name="R0"), ["R0", "R1"], ("R0",)
        STATE.peers["PC-1"]["online"] = False
        self.assertEqual((recheck.sweep(), STATE.recovered, len(STATE.errors)), (1, ["R1"], 1))

    def test_it_runs_in_the_existing_push_round(self):
        runner = (APP / "push/mrerp/runner.py").read_text(encoding="utf-8")
        self.assertIn("recheck.sweep()", runner[runner.index("def sweep():"):runner.index("def _context(")])


class NotPushedAgainBeforeItIsChecked(unittest.TestCase):
    """没核对前不另推，换一份账套也不行：推送入口按票上最近那一条看（录入页、LINE、定时任务、CC 同一个 `prepare`）。"""

    def held(self, record=None, **ticket):
        tree = ast.parse((APP / "push/native/service.py").read_text(encoding="utf-8"))
        body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "unresolved"]
        locks = []
        fake = types.SimpleNamespace(db=types.SimpleNamespace(
            get_value=lambda doctype, name, fields, as_dict, for_update: locks.append(for_update) or (Row(record) if record else None)))
        space = {"frappe": fake, "RECORD": "Cowork Push Record", "_current": lambda doctype, name: Row(record), "project": dict}
        exec(compile(ast.Module(body=body, type_ignores=[]), "service.py", "exec"), space)
        out = space["unresolved"](types.SimpleNamespace(**{"last_push_status": "manual", "last_push_record": "R1", **ticket}))
        return out, locks

    def test_only_an_unchecked_unknown_result_is_given_back_instead_of_a_new_push(self):
        unknown = {"name": "R1", "status": "manual", "result_unknown": 1, "account_key": KEY}
        out, locks = self.held(unknown)
        self.assertEqual((out["name"], out["status"], out["blocked_by"], out["blocked_reason"]), ("R1", "manual", "R1", "unknown"))
        self.assertEqual(locks, [True])                                        # 照加锁读的现值判
        for name, record, ticket in (("checked: not posted", {**unknown, "result_unknown": 0}, {}),
                                     ("stopped for another reason", {**unknown, "result_unknown": 0, "reason": "choice_needed:item"}, {}),
                                     ("the record is gone", None, {}),
                                     ("it was written after all", {**unknown, "status": "success"}, {}),
                                     ("never pushed", unknown, {"last_push_status": None, "last_push_record": None}),
                                     ("withdrawn", unknown, {"last_push_status": None})):
            with self.subTest(name):
                self.assertIsNone(self.held(record, **ticket)[0])

    def test_sending_a_prepared_one_and_settling_on_a_disabled_connection(self):
        source = (APP / "push/native/service.py").read_text(encoding="utf-8")
        confirm = source[source.index("\ndef confirm("):source.index("\ndef activate(")]
        self.assertLess(confirm.index("history = _history(context)"), confirm.index("if unresolved(history):"))
        self.assertLess(confirm.index("'replayed': True"), confirm.index("if unresolved(history):"))   # 确认过的照旧回放
        self.assertLess(confirm.index("if unresolved(history):"), confirm.index("row.status, row.reason = 'pending', ''"))
        settle = source[source.index("\ndef resolve_unknown("):source.index("\ndef cancel_prepared(")]
        self.assertIn("connections.read_to_settle(", settle)
        self.assertNotIn("_authorize(", settle)                                # 停用的连接也得了结得掉
        reader = (APP / "connections/service.py").read_text(encoding="utf-8")
        reader = reader[reader.index("def read_to_settle("):reader.index("def preparation_for_target(")]
        self.assertIn("access.require_connection(doc, actor=actor, enabled=False)", reader)   # 角色与使用名单照旧核

    def test_a_person_who_checked_lets_the_waiting_ones_go(self):
        """A15 第 4 步：MR.ERP 连列表都读不了时后面的先排着；人核过了就放开。发出后中断、由巡检转成不明的从转的那一刻起算几点去看。"""
        service = (APP / "push/application/service.py").read_text(encoding="utf-8")
        settle = service[service.index("\ndef resolve_unknown("):service.index("\ndef cancel_prepared(")]
        self.assertLess(settle.index("ledger.resolve_unknown("), settle.index("runner.settled(name)"))
        runner = (APP / "push/mrerp/runner.py").read_text(encoding="utf-8")
        sweep = runner[runner.index("\ndef sweep("):]
        self.assertLess(sweep.index("ledger.recover_expired("), sweep.index("mrerp_recheck.restart(_mark(row.name))"))

    def test_it_is_looked_at_before_anything_that_could_replace_the_reason_on_the_ticket(self):
        source = (APP / "push/application/service.py").read_text(encoding="utf-8")
        body = source[source.index("def prepare("):]
        at = body.index("ledger.unresolved(doc)")
        self.assertLess(body.index("for_update=True)"), at)                    # 票已锁住
        self.assertLess(body.index("ledger.lookup_request("), at)              # 同一请求号照旧回放
        for later in ("storage.conflict()", "Choose the year and account set first.", "push.adapter_not_connected", "_prepare_mrerp("):
            self.assertLess(at, body.index(later), later)


if __name__ == "__main__":
    unittest.main()
