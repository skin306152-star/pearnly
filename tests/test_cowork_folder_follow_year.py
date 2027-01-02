"""定时任务跨年度自动换账套（T1，2026-10-15）的离线检查。

任务记下公司主档与分店，到点按单据日期取这家公司覆盖那天的账套；取不到、多于一份、没有电脑够得到就停下等人。
这里把真实的 `companies.tasks` / `companies.service` / `companies.identity` / `folder_intake.follow` /
`folder_intake.push` 串起来跑（Frappe、连接目录、推送服务、写账池用内存替身，沿用 `test_cowork_companies` 的那一套），
覆盖成功、停下与权限三种路径，以及旧任务补公司的补丁。

注意 Express 测试数据里 T8、T9 的会计期间相同（都是 2025 年）：用例不假定一个年度只有一份账套。
"""
import importlib.util
import json
import pathlib
import sys
import types
import unittest
from datetime import date, datetime
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_cowork_companies as env  # noqa: E402  内存里的 Frappe 与连接目录替身（导入时装好）

ROOT, APP = env.ROOT, env.APP
frappe, connections, service, identity = env.frappe, env.connections, env.service, env.identity
tasks = importlib.import_module("pearnly_cowork.companies.tasks")
current_book = importlib.import_module("pearnly_cowork.companies.current_book")
left_over = importlib.import_module("pearnly_cowork.companies.left_over")
policy_rules = importlib.import_module("pearnly_cowork.contracts.document_policy")
folder_contracts = importlib.import_module("pearnly_cowork.folder_intake.contracts")
pending = env.pending
HISTORY, RULE, FILE = "Cowork OCR History", "Cowork Folder Intake Rule", "Cowork Folder Intake File"
TAX = env.TAX
HOOKS = {"cowork_task_company": ["pearnly_cowork.companies.tasks.company_of"],
         "cowork_task_books": ["pearnly_cowork.companies.tasks.books_of"]}
# 同一家公司三个年度：T7 = 2024，T8 / T9 = 2025（同期，测试账套就是这样），Y26 = 2026
T7, T8, T9, Y26 = "S:\\70EXP\\T7SINCER", "S:\\70EXP\\T8SINCER", "S:\\70EXP\\T9SINCER", "S:\\70EXP\\Y26SINCER"


def _key(path):
    return path.lower()


def remember(part, chosen, *candidates, workspace="WS1", seen=None):
    """这家公司（`TAX` 总公司）对这一组同期候选选过现用的 ``chosen``（存进工作空间的 ``document_policy``，键规则同
    `contracts.document_policy.current_book_key`）。``seen``（``{账套路径: 最新录入}``）给了就同时记回答时各候选的最新录入
    （用户 10-18 加重问）；不给是旧存储的样子。"""
    key = policy_rules.current_book_key(f"tax:{TAX}", "00000", part, [_key(path) for path in candidates])
    table = frappe.db.tables.setdefault("Cowork Workspace", {})
    found = table.setdefault(workspace, env.Row(name=workspace, document_policy="{}"))
    stored = json.loads(found["document_policy"])
    stored[key] = _key(chosen)
    if seen is not None:
        stored[policy_rules.current_book_seen_key(key)] = policy_rules.book_marks(
            {_key(path): mark for path, mark in seen.items()})
    found["document_policy"] = json.dumps(stored)
    return key


def wrote(path, at, connection="C1"):
    """池登记上这份账套最近一次经 CC 桌面版写成的时刻（`connections.service.account_sets_written` 的替身）。"""
    connections.written[(connection, _key(path))] = at


def entered(path, mark, connection="C1"):
    """CC 桌面版报的录入标记（GLJNL.DBF 表头 ``YYYY-MM-DD/记录数``，`connections.service.account_sets_entered` 的替身，E3）。"""
    connections.entered[(connection, _key(path))] = mark


def row(path, label, start, end, **extra):
    return env.express_row(path, label, start=start, end=end, year=label[-4:], **extra)


def _load(name, path, modules):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, modules):
        spec.loader.exec_module(module)
    return module


class Pool:
    """写账池替身：哪些账套有电脑够得到（`push.native.service.has_writer`）、各份账套读到的科目 / 部门。"""

    def __init__(self):
        self.writers, self.masters, self.asked, self.cloud = set(), {}, [], set()

    def has_writer(self, connection, key, *, actor, route_device=""):
        self.asked.append((connection, key, actor, route_device))
        return (connection, key) in self.writers

    def route_device(self, connection, key, reader):
        """同 `push.native.service.route_device`（真函数在 `test_cowork_express_dispatch` 里守着）：云端 Express 的账不钉。"""
        return "" if key in self.cloud else reader

    def reported_masters(self, doc, key):
        return self.masters.get(key)


class Push:
    """推送服务替身：记下每次推往的账套与这次带的默认值；票上的原因 / 去向（`push_state`）也记下。"""

    def __init__(self):
        self.submitted, self.failures, self.retargeted, self.views = [], [], [], []
        self.writer_state = "ready"

    def choices_view(self, history, connection, account_set, posting_kind, fixed=None):
        # 12-05 起多仓账套没记过仓的行定时任务也停下进待处理（用户「a吧，进待处理就好了」），不再传 ask_location=False
        self.views.append(account_set)
        return {"needed": list(getattr(self, "needed", {}).get(history, [])), "account_set": account_set, "wait": getattr(self, "wait", {}).get(history)}

    def assess(self, history, connection, account_set, posting_kind, **kwargs):
        """推 Express 之前的判定（第 3 期）：这里只看换账套，票都判成 A 类、照推。"""
        return {"assessed": True, "class": "A", "tier": "L0", "action": "push", "codes": "", "proposal": None,
                "checked_at": None, "automation": {"class": "A", "tier": "L0", "trigger": "task", "reasons": []}}

    def submit(self, history, connection, key, version, revision, account_set, *args, fixed=None, route_device="",
               automation=None, unattended=False):
        self.submitted.append((history, account_set, fixed))
        self.unattended = getattr(self, "unattended", []) + [unattended]
        self.routes = getattr(self, "routes", []) + [route_device]
        return {"status": "prepared", "name": f"CWP-{len(self.submitted)}", "revision": 1}

    def record_failure(self, history, reason, **going):
        self.failures.append((history, reason, going))

    def retarget(self, history, connection, account_set):
        self.retargeted.append((history, connection, account_set))


def load_follow(pool):
    preparation = types.SimpleNamespace(reported_masters=pool.reported_masters)
    return _load("t1_folder_follow", APP / "folder_intake/follow.py", {
        "pearnly_cowork.connections": types.SimpleNamespace(service=connections, access=env.connection_access,
                                                            preparation=preparation),
        "pearnly_cowork.connections.preparation": preparation,
        "pearnly_cowork.push.native": types.SimpleNamespace(service=types.SimpleNamespace(has_writer=pool.has_writer,
                                                                                          route_device=pool.route_device)),
        "pearnly_cowork.push.native.service": types.SimpleNamespace(has_writer=pool.has_writer,
                                                                    route_device=pool.route_device)})


def load_push(follow, fake):
    confirm = types.SimpleNamespace(confirm=lambda *args: None)
    destinations = types.SimpleNamespace(of=lambda adapter: confirm, ready=lambda adapter, result: True,
                                         READY="ready", UNREACHABLE="unreachable", MISSING="missing",
                                         writer_state=lambda adapter, connection, device="": fake.writer_state,
                                         route_device=lambda adapter, connection, account, reader: (
                                             "" if adapter != "express" else follow.ledger.route_device(connection, account, reader)))
    application = types.SimpleNamespace(choices_view=fake.choices_view, submit=fake.submit,
                                        submission_failed=lambda *a: None, cancel_prepared=lambda *a: None,
                                        assess=fake.assess)
    push_state = types.SimpleNamespace(record_failure=fake.record_failure, retarget=fake.retarget,
                                       record_assessment=lambda history, **kwargs: None)
    return _load("t1_folder_push", APP / "folder_intake/push.py", {
        "pearnly_cowork.folder_intake.destinations": destinations,
        "pearnly_cowork.folder_intake.follow": follow,
        "pearnly_cowork.history": types.SimpleNamespace(push_state=push_state),
        "pearnly_cowork.history.push_state": push_state,
        "pearnly_cowork.push.application": types.SimpleNamespace(service=application),
        "pearnly_cowork.push.application.service": application})


class Base(unittest.TestCase):
    CATALOG = (row(T7, "SINCER 2567", "2024-01-01", "2024-12-31"),
               row(T8, "SINCER 2568", "2025-01-01", "2025-12-31"),
               row(Y26, "SINCER 2569", "2026-01-01", "2026-12-31"))
    SEED = T8

    def setUp(self):
        env.reset(C1=[dict(item) for item in self.CATALOG])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        self.company = env.make("C1", self.SEED)["id"]
        env.fresh_request()
        self.pool, self.fake = Pool(), Push()
        self.pool.writers = {("C1", _key(path)) for path in (T7, T8, T9, Y26)}
        self.follow = load_follow(self.pool)
        self.push = load_push(self.follow, self.fake)

    def rule(self, **extra):
        values = {"name": "R1", "connection": "C1", "account_set_key": T8, "company": self.company,
                  "company_branch": "00000", "posting_kind": "service", "defaults_json": "{}",
                  # 任务头一个月照推（MR.ERP 没有档位，满一个月只提议，`folder_intake.push._mrerp_window`）
                  "creation": datetime.now()}
        values.update(extra)
        return env.Row(values)

    def ticket(self, name, day):
        frappe.db.tables.setdefault(HISTORY, {})[name] = env.Row(
            name=name, invoice_date=day, edit_count=0, last_push_status="", last_push_record="", record_version=1,
            source_file="SF-" + name)
        return name

    def send(self, rule, history, final=True, entry=None):
        env.fresh_request()
        entry = entry or types.SimpleNamespace(name="E1", filename="bill.pdf")
        return self.push.push_one(entry, rule, history, 0, final=final)


class WarehouseStopTests(Base):
    def test_a_multi_warehouse_line_never_remembered_stops_into_pending_and_the_rest_of_the_batch_goes_on(self):
        """用户 12-05「a吧，进待处理就好了」：定时任务遇到多仓账套里这一行没记过仓的票，停在「要人选」（choice_needed:location）进待处理，
        不再悄悄写主仓；同批别的票照推。待处理里当场选了按这件东西记住（`choices._locations`，tests/test_cowork_express_choices.py）。"""
        rule = self.rule()
        held, other = self.ticket("H1", date(2025, 12, 20)), self.ticket("H2", date(2025, 12, 21))
        self.fake.needed = {held: [{"kind": "location", "subject": "purchase|0105555000011|ice", "label": "Ice",
                                    "current": "", "options": [{"code": "01"}, {"code": "30"}]}]}
        first, second = self.send(rule, held), self.send(rule, other)
        self.assertEqual([item[0] for item in self.fake.submitted], [other])
        self.assertEqual([(item[0], item[1]) for item in self.fake.failures], [(held, "choice_needed:location")])
        self.assertEqual(second["status"], "sent")
        self.assertNotEqual(first["status"], "sent")

    def test_units_that_cannot_be_read_are_tried_again_before_that_ticket_alone_stops(self):
        rule, held, other = self.rule(), self.ticket("H1", date(2025, 12, 20)), self.ticket("H2", date(2025, 12, 21))
        self.fake.wait = {held: {"state": "failed", "catalog": True, "message": "read failed"}}
        entry = types.SimpleNamespace(name="E1", filename="bill.pdf")
        got = [self.push.push_one(entry, rule, held, attempt, final=False)["status"] for attempt in range(4)]
        self.assertEqual(got, ["retry", "retry", "retry", "failed"])
        self.assertEqual(self.send(rule, other)["status"], "sent")
        self.fake.wait = {held: {"state": "failed", "message": "chart"}}   # 科目表读不到的照旧当场停
        self.assertEqual(self.push.push_one(entry, rule, held, 0, final=False)["status"], "failed")

    def test_a_ticket_whose_unit_does_not_fit_stops_alone_and_goes_on_once_answered(self):
        """用户 12-30「把能进的进了，要定的进待处理，不耽误其它的」：一批夹一张票面单位对不上的，前后几张照推，只有它停在「要人选」
        （choice_needed:unit）；待处理里能当场选；答过换算后同一个入口续写。"""
        rule = self.rule()
        names = [self.ticket(f"H{day}", date(2025, 12, day)) for day in (20, 21, 22)]
        self.fake.needed = {names[1]: [{"kind": "unit", "subject": "unit|purchase|P1|โหล", "label": "Tea", "current": "",
                                        "options": [{"code": "ชน"}, {"code": "factor", "entry": {}}]}]}
        self.assertEqual([self.send(rule, name)["status"] for name in names], ["sent", "held", "sent"])
        self.assertEqual([item[0] for item in self.fake.submitted], [names[0], names[2]])
        ((history, reason, going),) = self.fake.failures
        self.assertEqual((history, reason, going["account_set"]), (names[1], "choice_needed:unit", _key(T8)))
        row = env.Row(name=names[1], last_push_reason=reason, last_push_status="", push_connection="C1", push_account_set=T8)
        self.assertEqual(pending.classify(row, None), "choice_needed")
        self.assertEqual(pending.choice_kinds(reason), ["unit"])
        self.assertEqual(folder_contracts.ticket_state({"status": "held", "reason": reason}, ""), ("stopped", "choice:unit"))
        self.fake.needed = {}  # 答了换算：同一张同一个入口接着推
        self.assertEqual(self.send(rule, names[1])["status"], "sent")
        self.assertEqual([item[0] for item in self.fake.submitted], [names[0], names[2], names[1]])



class SeveralPartiesStopTests(Base):
    def test_several_customer_or_supplier_records_stop_into_pending_in_both_directions(self):
        """同税号几个对方档（12-14 每批必选、不记忆）：定时任务不替人挑，停在「要人选」（choice_needed:party）进待处理，不推；
        同批别的票照推。客户、供应商两个方向同样（12-15 主会话：采购方向逐入口补用例）。题目由推送服务按共用规则出
        （`choices.several_party_question`，tests/test_party_several_gate.py）；这里核定时任务这一层不越过它。"""
        from pearnly_core.express_rules.push import choices as rules
        for direction, codes in (("sales", ("C-1", "C-2")), ("purchase", ("S-1", "S-2"))):
            with self.subTest(direction):
                self.setUp()
                side = "buyer" if direction == "sales" else "seller"
                fields = {f"{side}_tax": "0105555000011", f"{side}_name": "Sample Mart", "invoice_number": "IV-1"}
                rule = self.rule()
                held, other = self.ticket("H1", date(2025, 12, 20)), self.ticket("H2", date(2025, 12, 21))
                self.fake.needed = {held: [{"kind": "party", "subject": rules.party_group_subject(fields, direction),
                                            "record_subject": rules.party_document_subject(fields, direction),
                                            "options": [{"code": code, "name": "Sample Mart"} for code in codes]}]}
                first, second = self.send(rule, held), self.send(rule, other)
                self.assertEqual([item[0] for item in self.fake.submitted], [other])
                self.assertEqual([(item[0], item[1]) for item in self.fake.failures], [(held, "choice_needed:party")])
                self.assertEqual(first["status"], "held")
                self.assertEqual(second["status"], "sent")

class CompanyOfTests(Base):
    """保存任务时由服务端按所选账套反查公司与分店（`companies.tasks.company_of`）。"""

    def test_an_account_set_of_one_company_names_it_and_its_branch(self):
        self.assertEqual(tasks.company_of("C1", T7), {"company": self.company, "branch": "00000"})
        self.assertEqual(tasks.company_of("C1", T8.lower() + "\\"), {"company": self.company, "branch": "00000"})

    def test_unknown_account_sets_and_connections_are_not_guessed(self):
        self.assertIsNone(tasks.company_of("C1", "S:\\70EXP\\NOPE"))
        self.assertIsNone(tasks.company_of("C2", T8))
        self.assertIsNone(tasks.company_of("C1", ""))

    def test_an_account_set_belonging_to_two_companies_stays_fixed(self):
        """没有税号的账套：同一连接同名称按名称建的主档有两家（库里已有的脏数据）→ 对不上唯一一家，不记。"""
        env.reset(C1=[row(T8, "NONAME 2568", "2025-01-01", "2025-12-31", tax=None, company="ร้านไม่มีเลข")])
        first = env.make("C1", T8)["id"]
        frappe.db.tables["Cowork Company"]["dup"] = env.Row(dict(frappe.db.tables["Cowork Company"][first],
                                                                 name="dup", identity="name:other"))
        env.fresh_request()
        self.assertIsNone(tasks.company_of("C1", T8))

    def test_a_person_who_cannot_use_the_connection_gets_nothing(self):
        connections.users["C1"] = {"someone@example.com"}
        env.fresh_request()
        self.assertIsNone(tasks.company_of("C1", T8))
        self.assertIsNone(tasks.books_of(self.company, "C1", "2025-05-01") or None)

    def test_switching_task_owners_in_one_background_run_never_reuses_the_last_owners_catalog(self):
        """后台推进在同一个任务里换着负责人推（`pump._as` 不清 companies 的请求内缓存）。"""
        connections.users["C1"] = {"a@example.com"}
        self.assertEqual(len(tasks.books_of(self.company, "C1")), 3)
        frappe.session.user = "b@example.com"  # 不清缓存直接换人
        self.assertEqual(tasks.books_of(self.company, "C1"), [])
        self.assertIsNone(tasks.company_of("C1", T8))

    def test_a_deleted_company_has_no_books(self):
        self.assertIsNone(tasks.books_of("gone", "C1", "2025-05-01"))
        self.assertEqual([item["key"] for item in tasks.books_of(self.company, "C1", "2025-05-01")], [_key(T8)])


class PureRuleTests(unittest.TestCase):
    """`identity.for_day` / `identity.for_branch`：覆盖那天、按分店。"""

    def book(self, key, start, end, branch="00000"):
        return {"key": key, "period_start": start, "period_end": end, "branch": branch}

    def test_the_day_must_fall_in_the_fiscal_period(self):
        books = [self.book("a", "2025-01-01", "2025-12-31"), self.book("b", "2026-01-01", "2026-12-31")]
        self.assertEqual([item["key"] for item in identity.for_day(books, "2025-12-31")], ["a"])
        self.assertEqual([item["key"] for item in identity.for_day(books, "2026-01-01")], ["b"])
        self.assertEqual(identity.for_day(books, "2027-01-01"), [])
        self.assertEqual(identity.for_day(books, ""), [])
        self.assertEqual(identity.for_day(books, "15/01/2026"), [])
        self.assertEqual([item["key"] for item in identity.for_day(books, date(2026, 3, 1))], ["b"])

    def test_a_period_starting_mid_month_is_checked_to_the_day(self):
        books = [self.book("a", "2024-07-16", "2025-07-15"), self.book("b", "2025-07-16", "2026-07-15")]
        self.assertEqual([item["key"] for item in identity.for_day(books, "2025-07-10")], ["a"])
        self.assertEqual([item["key"] for item in identity.for_day(books, "2025-07-20")], ["b"])

    def test_next_year_goes_into_the_old_book_until_the_new_one_exists(self):
        """用户 2026-10-16：新年度账套还没建时，下一年的单记进旧账套的次年段（认 next_end）；建好就推往新账套；两份同期停下。"""
        old = dict(self.book("a", "2025-01-01", "2025-12-31"), next_end="2026-12-31")
        new = dict(self.book("b", "2026-01-01", "2026-12-31"), next_end="2027-12-31")
        twin = dict(self.book("c", "2025-01-01", "2025-12-31"), next_end="2026-12-31")
        keys = lambda found: [item["key"] for item in found]  # noqa: E731
        self.assertEqual(keys(identity.for_day([old, new], "2026-03-01")), ["b"])        # 新账套已建
        self.assertEqual(keys(identity.for_day([old], "2026-03-01")), ["a"])             # 未建：旧账套次年段
        self.assertEqual(keys(identity.for_day([old, twin], "2026-03-01")), ["a", "c"])  # 两份同期：调用方停下
        self.assertEqual(identity.for_day([old], "2027-01-01"), [])                     # 晚于次年段
        self.assertEqual(identity.for_day([self.book("a", "2025-01-01", "2025-12-31")], "2026-03-01"), [])  # 没报次年段
        # 新账套已建、但期间没报上来（ISPRD 读不到）：核不了「还没建」，停下（审查处理 10-16）
        self.assertEqual(identity.for_day([old, self.book("b", "", "")], "2026-03-01"), [])

    def test_a_month_in_the_next_year_period_is_covered_by_the_old_book(self):
        """月结台账、主档页、档位统计按月取账套（`identity.covering`）同一规则：某个分店没有本年覆盖这个月的账套时，用这个
        分店次年段含这个月的旧账套（审查处理 10-16：原先只认本年，次年那几个月归不到账套，档位统计、回读核对都漏掉）。"""
        old = dict(self.book("a", "2025-01-01", "2025-12-31"), next_end="2026-12-31")
        new = dict(self.book("b", "2026-01-01", "2026-12-31"), next_end="2027-12-31")
        b12 = dict(self.book("c", "2026-01-01", "2026-12-31", "00012"), next_end="2027-12-31")
        keys = lambda found: [item["key"] for item in found]  # noqa: E731
        self.assertEqual(keys(identity.covering([old], "2026-02")), ["a"])
        self.assertEqual(keys(identity.covering([old, new], "2026-02")), ["b"])
        self.assertEqual(keys(identity.covering([old, b12], "2026-02")), ["a", "c"])   # 按分店各取各的
        self.assertEqual(keys(identity.covering([old], "2025-12")), ["a"])
        self.assertEqual(identity.covering([old], "2027-01"), [])
        self.assertEqual(identity.covering([old, self.book("b", "", "")], "2026-02"), [])
        self.assertEqual(identity.covering([old], "2026-13"), [])
        self.assertEqual(identity.covering([old], ""), [])

    def test_books_nobody_can_write_are_not_candidates(self):
        """10-20 测试机 D10 第 5 步：同期两份里一份写不进（目录标 writable=false：没有电脑能写、目录已不在）不算候选，
        只剩一份就是它、不用选；都写不进原样回（调用方按「没有电脑能访问」停下）。按期间选（`for_day`）不看写不写得进：
        新年度账套已建但写不进时不退回旧账套的次年段。"""
        keys = lambda found: [item["key"] for item in found]  # noqa: E731
        t8 = dict(self.book("t8", "2025-01-01", "2025-12-31"), next_end="2026-12-31", writable=False)
        t9 = dict(self.book("t9", "2025-01-01", "2025-12-31"), next_end="2026-12-31", writable=True)
        self.assertEqual(keys(identity.for_day([t8, t9], "2025-01-07")), ["t8", "t9"])
        self.assertEqual(keys(identity.writable_first(identity.for_day([t8, t9], "2025-01-07"))), ["t9"])
        self.assertEqual(keys(identity.writable_first(identity.for_day([t8, t9], "2026-01-08"))), ["t9"])
        both = [t8, dict(t9, writable=False)]
        self.assertEqual(keys(identity.writable_first(both)), ["t8", "t9"])
        new = dict(self.book("y26", "2026-01-01", "2026-12-31"), writable=False)
        self.assertEqual(keys(identity.writable_first(identity.for_day([dict(t9), new], "2026-03-01"))), ["y26"])
        self.assertEqual(keys(identity.writable_first([t8])), ["t8"])

    def test_books_without_a_period_never_cover_a_day(self):
        self.assertEqual(identity.for_day([self.book("a", "", "")], "2025-01-01"), [])

    def test_branch_filter(self):
        books = [self.book("hq", "2026-01-01", "2026-12-31"), self.book("b12", "2026-01-01", "2026-12-31", "00012"),
                 self.book("old", "2024-01-01", "2024-12-31", "")]
        self.assertEqual([item["key"] for item in identity.for_branch(books, "00012")], ["b12"])
        self.assertEqual([item["key"] for item in identity.for_branch(books, "")], ["hq", "b12", "old"])
        # 这家公司只报过一个分店号：没报分店号的旧年度账套也算它的
        single = [self.book("hq", "2026-01-01", "2026-12-31"), self.book("old", "2024-01-01", "2024-12-31", "")]
        self.assertEqual([item["key"] for item in identity.for_branch(single, "00000")], ["hq", "old"])


class CrossYearPushTests(Base):
    def test_two_years_push_each_ticket_into_its_own_year(self):
        rule = self.rule()
        old, new = self.ticket("H1", date(2025, 12, 20)), self.ticket("H2", date(2026, 1, 5))
        first, second = self.send(rule, old), self.send(rule, new)
        self.assertEqual([item[1] for item in self.fake.submitted], [_key(T8), _key(Y26)])
        self.assertEqual((first["status"], first["account_set"], first["account_label"]),
                         ("sent", _key(T8), "SINCER 2568"))
        self.assertEqual((second["status"], second["account_set"], second["account_label"]),
                         ("sent", _key(Y26), "SINCER 2569"))
        # 选到的账套抄到票上（票上、CC、待处理页按实际那份显示）
        self.assertEqual(self.fake.retargeted, [("H1", "C1", _key(T8)), ("H2", "C1", _key(Y26))])
        # 推送仍走同一个推送服务：期间、税号、分店的硬闸在 `account_match`，这里不放宽也不绕过
        self.assertEqual(self.fake.views, [_key(T8), _key(Y26)])

    def test_only_the_old_year_on_file_stops_the_new_year_ticket(self):
        env.reset(C1=[dict(self.CATALOG[0]), dict(self.CATALOG[1])])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T8)["id"]
        result = self.send(self.rule(company=company), self.ticket("H3", date(2026, 2, 1)))
        self.assertEqual(result, {"status": "held", "reason": folder_contracts.ACCOUNT_SET_NONE})
        self.assertEqual(self.fake.failures, [("H3", folder_contracts.ACCOUNT_SET_NONE, {})])
        self.assertEqual((self.fake.submitted, self.fake.retargeted), ([], []))

    def test_two_account_sets_for_the_same_period_stop_until_the_company_picks_one(self):
        """Express 测试数据：T8 与 T9 都是 2025 年。不按名称、不按新旧、不按最近有录入去猜：没选过停下；这家公司选过这一组
        现用的那份就推往它（有意变化，用户 2026-10-17「按公司问一次」；原先一律停下）。"""
        env.reset(C1=[dict(item) for item in self.CATALOG] + [row(T9, "SINCER 2568 (2)", "2025-01-01", "2025-12-31")])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T8)["id"]
        result = self.send(self.rule(company=company), self.ticket("H4", date(2025, 6, 30)))
        self.assertEqual(result, {"status": "held", "reason": folder_contracts.ACCOUNT_SET_AMBIGUOUS})
        self.assertEqual(self.fake.submitted, [])
        # 2026 年的票照样推往唯一的那份
        self.assertEqual(self.send(self.rule(company=company), self.ticket("H5", date(2026, 6, 30)))["account_set"],
                         _key(Y26))
        remember("cy", T9, T8, T9)
        result = self.send(self.rule(company=company), self.ticket("H6", date(2025, 6, 30)))
        self.assertEqual((result["status"], result["account_set"]), ("sent", _key(T9)))
        self.assertEqual(self.fake.retargeted[-1], ("H6", "C1", _key(T9)))

    def test_next_year_ticket_without_a_new_book_goes_into_the_old_books_next_year(self):
        """有意变化（用户 2026-10-16）：原先「没有覆盖这一天的账套就停下」；现在新年度账套还没建时推往旧账套的次年段。"""
        env.reset(C1=[dict(self.CATALOG[0]), row(T8, "SINCER 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31")])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T8)["id"]
        result = self.send(self.rule(company=company), self.ticket("H3", date(2026, 2, 1)))
        self.assertEqual((result["status"], result["account_set"]), ("sent", _key(T8)))
        self.assertEqual(self.fake.submitted[-1][1], _key(T8))

    def test_next_year_ticket_goes_to_the_new_book_once_it_exists(self):
        catalog = [dict(self.CATALOG[0]), row(T8, "SINCER 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31"),
                   row(Y26, "SINCER 2569", "2026-01-01", "2026-12-31", next_end="2027-12-31")]
        env.reset(C1=catalog)
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T8)["id"]
        result = self.send(self.rule(company=company), self.ticket("H3", date(2026, 2, 1)))
        self.assertEqual((result["status"], result["account_set"]), ("sent", _key(Y26)))

    def test_two_old_books_with_the_same_next_year_stop_until_the_company_picks_one(self):
        """本年与次年段分开问（SINCERE：2025 用一份、2026 可能用另一份）：本年选过的不带到次年段的单。"""
        catalog = [row(T8, "SINCER 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31"),
                   row(T9, "SINCER 2568 (2)", "2025-01-01", "2025-12-31", next_end="2026-12-31")]
        env.reset(C1=catalog)
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T8)["id"]
        result = self.send(self.rule(company=company), self.ticket("H3", date(2026, 2, 1)))
        self.assertEqual(result, {"status": "held", "reason": folder_contracts.ACCOUNT_SET_AMBIGUOUS})
        self.assertEqual(self.fake.submitted, [])
        remember("cy", T8, T8, T9)
        result = self.send(self.rule(company=company), self.ticket("H4", date(2026, 2, 1)))
        self.assertEqual(result["reason"], folder_contracts.ACCOUNT_SET_AMBIGUOUS)
        self.assertEqual(self.send(self.rule(company=company), self.ticket("H5", date(2025, 2, 1)))["account_set"],
                         _key(T8))
        remember("ny", T9, T8, T9)
        result = self.send(self.rule(company=company), self.ticket("H6", date(2026, 2, 1)))
        self.assertEqual((result["status"], result["account_set"]), ("sent", _key(T9)))

    def test_a_ticket_without_a_date_stops(self):
        result = self.send(self.rule(), self.ticket("H6", None))
        self.assertEqual(result["reason"], folder_contracts.ACCOUNT_SET_NONE)
        self.assertEqual(self.fake.submitted, [])

    def test_a_cloud_ledger_is_asked_and_pushed_without_the_folder_reader(self):
        # 12-22：读文件夹的那台够不到云端 Express 的账，照推、不钉它；本地的账照旧钉
        self.pool.cloud = {_key(Y26)}
        result = self.send(self.rule(reader_device="PC-READ"), self.ticket("H7", date(2026, 3, 3)))
        self.assertEqual((result["status"], self.pool.asked[-1][3], self.fake.routes[-1]), ("sent", "", ""))
        self.pool.cloud = set()
        result = self.send(self.rule(reader_device="PC-READ"), self.ticket("H8", date(2026, 3, 3)))
        self.assertEqual((result["status"], self.pool.asked[-1][3], self.fake.routes[-1]), ("sent", "PC-READ", "PC-READ"))

    def test_an_unreachable_account_set_stops_with_its_name(self):
        self.pool.writers.discard(("C1", _key(Y26)))
        result = self.send(self.rule(), self.ticket("H7", date(2026, 3, 3)))
        self.assertEqual(result, {"status": "held", "reason": folder_contracts.ACCOUNT_SET_UNREACHABLE,
                                  "account_set": _key(Y26), "account_label": "SINCER 2569"})
        self.assertEqual(self.fake.failures, [("H7", folder_contracts.ACCOUNT_SET_UNREACHABLE,
                                               {"connection": "C1", "account_set": _key(Y26)})])
        self.assertEqual(self.fake.submitted, [])
        # 负责人一台电脑都没有（电脑没连上）：不是这份账套的问题，过一会儿再推；最后一次照样停下
        self.fake.writer_state = "missing"
        self.fake.failures.clear()
        self.assertEqual(self.send(self.rule(), "H7", final=False), {"status": "retry", "reason": self.push.OFFLINE})
        self.assertEqual(self.fake.failures, [])
        self.assertEqual(self.send(self.rule(), "H7", final=True)["status"], "held")
        # 读文件夹的那台在、却一份能写的账套都够不到（10-16 审查）：不是暂时的，第一次就停在「访问不到」，不重试
        self.fake.writer_state = "unreachable"
        self.assertEqual(self.send(self.rule(), "H7", final=False)["reason"], folder_contracts.ACCOUNT_SET_UNREACHABLE)

    def test_reachability_is_judged_by_the_computer_that_reads_the_folder(self):
        # 用户 10-16（ADR-021 第 51 条）：跟到的账套够不够得到按读这个文件夹的那台电脑判（只有它写），推送也冻结它；
        # 旧任务没记电脑时按负责人（当前身份）自己的电脑
        self.send(self.rule(reader_device="CCD-R"), self.ticket("H8", date(2026, 3, 3)))
        self.assertEqual(self.pool.asked[-1], ("C1", _key(Y26), frappe.session.user, "CCD-R"))
        self.assertEqual(self.fake.routes[-1], "CCD-R")   # 文件行没记电脑（替身 entry 没有）：用任务上的
        self.send(self.rule(), self.ticket("H9", date(2026, 3, 3)))
        self.assertEqual((self.pool.asked[-1][3], self.fake.routes[-1]), ("", ""))
        # 10-16 审查：文件行记的电脑优先于任务上的（任务改由别的电脑读，在途的票仍由读它的那台写），判够不够得到与冻结的是同一台
        self.send(self.rule(reader_device="CCD-NEW"), self.ticket("H10", date(2026, 3, 3)),
                  entry=types.SimpleNamespace(name="E-OLD", filename="b.pdf", reader_device="CCD-OLD"))
        self.assertEqual((self.pool.asked[-1][3], self.fake.routes[-1]), ("CCD-OLD", "CCD-OLD"))

    def test_a_catalog_row_marked_not_writable_is_unreachable(self):
        env.reset(C1=[dict(self.CATALOG[1]), row(Y26, "SINCER 2569", "2026-01-01", "2026-12-31", writable=False)])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T8)["id"]
        result = self.send(self.rule(company=company), self.ticket("H8", date(2026, 3, 3)))
        self.assertEqual(result["reason"], folder_contracts.ACCOUNT_SET_UNREACHABLE)

    def test_two_books_with_the_same_name_are_told_apart_on_the_card(self):
        """12-18 真机 B：同一账套在 P: 与本机两份、都叫同一个名：待选账套的两项字不同（同 CC 账套下拉 `identity.ledger_labels`，年度文件夹 /
        位置），选项值是各自的键——点第 2 份就是第 2 份（前端按字对回编码，同名永远对回第一份）。"""
        books = [{"key": "p:\\69exp\\nlttest", "label": "NLT", "year_label": "69EXP", "writable": True},
                 {"key": "c:\\pearnlyexpress\\69exp\\nlttest", "label": "NLT", "year_label": "69EXP", "writable": True}]
        with mock.patch.object(pending, "account_set_stop", lambda row: True), \
                mock.patch.object(pending, "_stop_scope", lambda row: {"books": books}):
            found = pending.account_set_options(env.Row(name="H9", invoice_date="2025-01-07"))
        labels = [item["label"] for item in found["account_sets"]]
        self.assertEqual(len(set(labels)), 2, labels)
        self.assertEqual([item["key"] for item in found["account_sets"]], [book["key"] for book in books])

    def test_a_twin_book_nobody_can_write_is_not_asked_about(self):
        """10-20 测试机 D10 第 5 步：T8 目录改名后目录里多出一行写不进的 T8（另一个键），两张票停在「多份账套」、候选是它 + T9。
        写不进的不算候选：只剩 T9 就推往它（本年、次年段都一样）；第 4 步记住的是原来那一组（T8、T9），这一组不同、不起作用。
        记住的那份写不进时停下（同一句「没有电脑能访问」，它写得进了自动接着推，D-222），不改推没选的那份；两份都写不进也是「没有电脑能访问」，不是「多份」。"""
        ghost = "\\\\desktop-mn2brkr\\c$\\70exp\\t8sincer"
        env.reset(C1=[row(ghost, "SINCER 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31", writable=False),
                      row(T9, "SINCER 2568 (2)", "2025-01-01", "2025-12-31", next_end="2026-12-31")])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T9)["id"]
        remember("cy", T9, T8, T9)
        remember("ny", T9, T8, T9)
        rule = self.rule(company=company, account_set_key=T9)
        first = self.send(rule, self.ticket("H1", date(2025, 1, 7)))
        second = self.send(rule, self.ticket("H2", date(2026, 1, 8)))
        self.assertEqual([(item["status"], item["account_set"]) for item in (first, second)],
                         [("sent", _key(T9)), ("sent", _key(T9))])
        # 已经停在「多份账套」的旧票：待处理页可换的账套只列写得进的 T9（选它照样记成这一组现用的）
        patcher = mock.patch.object(pending, "_task_company", lambda found: (company, "00000"))
        patcher.start()
        self.addCleanup(patcher.stop)
        stopped = env.Row(name="H0", invoice_date="2025-01-07", push_connection="C1", push_account_set=T9,
                          last_push_reason=folder_contracts.ACCOUNT_SET_AMBIGUOUS, last_push_status="")
        self.assertEqual(pending.account_set_options(stopped),
                         {"account_sets": [{"key": _key(T9), "label": "(2) · SINCER 2568 (2)"}], "current": ""})  # 同 CC 账套下拉：年度文件夹 · 名称
        self.assertEqual(pending.current_book_choice(stopped, T9)["value"], _key(T9))
        self.assertIsNone(pending.account_set_pick(stopped, ghost))
        # 记住的是写不进的那份：停在「没有电脑能访问」（带上它），不改推 T9
        catalog = connections.catalogs["C1"]
        remember("cy", ghost, ghost, T9)
        result = self.send(rule, self.ticket("H3", date(2025, 1, 7)))
        self.assertEqual((result["reason"], result["account_set"]),
                         (folder_contracts.ACCOUNT_SET_AWAY, _key(ghost)))
        self.assertEqual(self.send(rule, self.ticket("H4", date(2026, 1, 8)))["account_set"], _key(T9))   # 次年段没选过
        # 两份都写不进、没选过：不是「要选哪份」，是没有电脑能访问
        catalog[1]["attributes"]["writable"] = False
        result = self.send(rule, self.ticket("H5", date(2026, 1, 8)))
        self.assertEqual(result, {"status": "held", "reason": folder_contracts.ACCOUNT_SET_UNREACHABLE})

    def test_a_task_owner_who_lost_the_connection_stops_instead_of_guessing(self):
        connections.users["C1"] = {"someone@example.com"}
        result = self.send(self.rule(), self.ticket("H9", date(2025, 3, 3)))
        self.assertEqual(result["reason"], folder_contracts.ACCOUNT_SET_NONE)
        self.assertEqual(self.fake.submitted, [])


class BranchTests(Base):
    CATALOG = (row(Y26, "SINCER 2569", "2026-01-01", "2026-12-31"),
               row("S:\\70EXP\\B12", "SINCER สาขา 12 2569", "2026-01-01", "2026-12-31", branch="00012"))
    SEED = Y26

    def test_the_task_branch_picks_that_branch_set(self):
        self.pool.writers.add(("C1", _key("S:\\70EXP\\B12")))
        result = self.send(self.rule(account_set_key="S:\\70EXP\\B12", company_branch="00012"),
                           self.ticket("H1", date(2026, 5, 1)))
        self.assertEqual(result["account_set"], _key("S:\\70EXP\\B12"))
        result = self.send(self.rule(account_set_key=Y26, company_branch="00000"), self.ticket("H2", date(2026, 5, 1)))
        self.assertEqual(result["account_set"], _key(Y26))
        self.assertEqual(tasks.company_of("C1", "S:\\70EXP\\B12"), {"company": self.company, "branch": "00012"})

    def test_no_branch_on_a_company_with_two_branches_stops(self):
        result = self.send(self.rule(company_branch=""), self.ticket("H3", date(2026, 5, 1)))
        self.assertEqual(result["reason"], folder_contracts.ACCOUNT_SET_AMBIGUOUS)

    def test_no_branch_on_two_branches_is_never_remembered_as_one_in_use(self):
        """第五轮后审查：任务没记分店时候选跨了分店（各分店各有现用的账套），不当成「两份同期」问、也不记；只换这一张，
        之后同样的单 T1 照旧停下（不然没印分店的收据会推进另一个分店的账套）。"""
        patcher = mock.patch.object(pending, "_task_company", lambda row: (self.company, ""))
        patcher.start()
        self.addCleanup(patcher.stop)
        history = env.Row(name="H4", invoice_date="2026-05-01", push_connection="C1", push_account_set=Y26,
                          last_push_reason=folder_contracts.ACCOUNT_SET_AMBIGUOUS, last_push_status="")
        self.assertEqual(sorted(item["key"] for item in pending.account_sets_for(history)),
                         sorted([_key(Y26), _key("S:\\70EXP\\B12")]))  # 这一张照样能换
        self.assertIsNone(pending.current_book_choice(history, "S:\\70EXP\\B12"))
        self.assertEqual(pending.current_book_options(history), [])
        result = self.send(self.rule(company_branch=""), self.ticket("H5", date(2026, 5, 1)))
        self.assertEqual(result["reason"], folder_contracts.ACCOUNT_SET_AMBIGUOUS)


class OldTaskTests(Base):
    def test_a_task_without_a_company_pushes_to_its_fixed_account_set(self):
        called = []
        frappe.hooks = {"cowork_task_books": ["t1_spy.books"], "cowork_task_company": ["t1_spy.company"]}
        sys.modules["t1_spy"] = types.SimpleNamespace(books=lambda *a: called.append(a), company=lambda *a: called.append(a))
        try:
            result = self.send(self.rule(company="", company_branch=""), self.ticket("H1", date(2026, 5, 1)))
        finally:
            sys.modules.pop("t1_spy", None)
        self.assertEqual(result, {"status": "sent", "record": "CWP-1"})  # 去向里没有新加的两项
        self.assertEqual([item[1] for item in self.fake.submitted], [T8])  # 2026 的票照旧推往固定的 2568（硬闸会拦）
        self.assertEqual((called, self.fake.retargeted, self.pool.asked), ([], [], []))

    def test_a_deleted_company_falls_back_to_the_fixed_account_set(self):
        result = self.send(self.rule(company="gone"), self.ticket("H2", date(2025, 5, 1)))
        self.assertEqual([item[1] for item in self.fake.submitted], [T8])
        self.assertNotIn("account_set", result)


class CurrentBookTests(Base):
    """两份同期账套按公司按年度问一次哪份是现用的（数字会计员第 3 期，用户 2026-10-17）：键里含候选组合，新建了账套、组合
    变了重新问；选的已不在候选里不用；待处理当场选（`pending.current_book_choice`）算出的键正是 T1 读的那个。"""
    CATALOG = (row(T8, "SINCER 2568", "2025-01-01", "2025-12-31"),
               row(T9, "SINCER 2568 (2)", "2025-01-01", "2025-12-31"),
               row(Y26, "SINCER 2569", "2026-01-01", "2026-12-31"))

    def test_a_new_book_in_the_same_period_asks_again(self):
        remember("cy", T9, T8, T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H1", date(2025, 6, 30)))["account_set"], _key(T9))
        T10 = "S:\\70EXP\\T10SINCER"
        env.reset(C1=[dict(item) for item in self.CATALOG] + [row(T10, "SINCER 2568 (3)", "2025-01-01", "2025-12-31")])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["C1"].update(adapter="express", record_revision=1)
        company = env.make("C1", T8)["id"]
        remember("cy", T9, T8, T9)
        self.pool.writers.add(("C1", _key(T10)))
        result = self.send(self.rule(company=company), self.ticket("H2", date(2025, 6, 30)))
        self.assertEqual(result, {"status": "held", "reason": folder_contracts.ACCOUNT_SET_AMBIGUOUS})

    def test_a_choice_outside_the_candidates_is_not_used(self):
        key = remember("cy", T9, T8, T9)
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = json.dumps({key: _key(Y26)})
        result = self.send(self.rule(), self.ticket("H1", date(2025, 6, 30)))
        self.assertEqual(result["reason"], folder_contracts.ACCOUNT_SET_AMBIGUOUS)
        # 别的工作空间存的不算
        frappe.db.tables["Cowork Workspace"] = {"WS2": env.Row(name="WS2", document_policy=json.dumps({key: _key(T9)}))}
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["reason"],
                         folder_contracts.ACCOUNT_SET_AMBIGUOUS)

    def test_a_newer_entry_in_the_book_not_chosen_asks_again(self):
        """用户 10-18 加重问：记住回答时同时记下各候选的最新录入（池登记上最近一次经 CC 桌面版写成的时刻）。之后没有新录入照用；
        选中的那份自己有新录入照用；没被选中的那份有了更晚的录入就当没选过、停下再问（仍不自动挑它）；再答一次照新的用。"""
        wrote(T8, datetime(2026, 10, 1, 8, 0))
        wrote(T9, datetime(2026, 10, 2, 9, 0))
        remember("cy", T9, T8, T9, seen={T8: "2026-10-01T08:00:00", T9: "2026-10-02T09:00:00"})
        self.assertEqual(self.send(self.rule(), self.ticket("H1", date(2025, 6, 30)))["account_set"], _key(T9))
        wrote(T9, datetime(2026, 10, 5, 9, 0))
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["account_set"], _key(T9))
        wrote(T8, datetime(2026, 10, 5, 10, 0))
        result = self.send(self.rule(), self.ticket("H3", date(2025, 6, 30)))
        self.assertEqual(result, {"status": "held", "reason": folder_contracts.ACCOUNT_SET_AMBIGUOUS})
        # 只在这一组有记住的回答、回答时记了标记时才查池登记：两份一次查询
        self.assertIn(("C1", (_key(T8), _key(T9))), connections.written_asked)
        # 再答一次（`pending.current_book_choice` 记下当时的最新录入）：照新的回答用；之后旧的那份再写也照样重问
        remember("cy", T8, T8, T9, seen={T8: "2026-10-05T10:00:00", T9: "2026-10-05T09:00:00"})
        self.assertEqual(self.send(self.rule(), self.ticket("H4", date(2025, 6, 30)))["account_set"], _key(T8))
        wrote(T9, datetime(2026, 10, 6, 9, 0))
        self.assertEqual(self.send(self.rule(), self.ticket("H5", date(2025, 6, 30)))["reason"],
                         folder_contracts.ACCOUNT_SET_AMBIGUOUS)

    def test_an_entry_made_straight_in_express_into_the_book_not_chosen_asks_again(self):
        """第 3 期 E3（CC 桌面版 1.9.1）：会计不经 Pearnly 直接在 Express 录进没被选中的那份，CC 桌面版报的录入标记
        （GLJNL.DBF 表头的记录数 / 日期）变了也重问：同一天多录一笔（记录数变）、日期更晚都算；选中的那份变了不算；
        回答时没记录入标记（1.9.1 之前的回答、旧版 CC 桌面版）只比经 Pearnly 写成的时刻，不因升级多问。"""
        entered(T8, "2026-10-05/120")
        entered(T9, "2026-10-05/300")
        remember("cy", T9, T8, T9, seen={T8: "~2026-10-05/120", T9: "~2026-10-05/300"})
        self.assertEqual(self.send(self.rule(), self.ticket("H1", date(2025, 6, 30)))["account_set"], _key(T9))
        entered(T9, "2026-10-06/305")                       # 选中的那份有新录入：照用
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["account_set"], _key(T9))
        entered(T8, "2026-10-05/121")                       # 没被选中的那份同一天多录一笔：重问
        self.assertEqual(self.send(self.rule(), self.ticket("H3", date(2025, 6, 30)))["reason"],
                         folder_contracts.ACCOUNT_SET_AMBIGUOUS)
        remember("cy", T9, T8, T9, seen={T8: "~2026-10-05/121", T9: "~2026-10-06/305"})
        self.assertEqual(self.send(self.rule(), self.ticket("H4", date(2025, 6, 30)))["account_set"], _key(T9))
        entered(T8, "2026-10-07/121")                       # 记录数没变、日期更晚（改了已录的单）：也重问
        self.assertEqual(self.send(self.rule(), self.ticket("H5", date(2025, 6, 30)))["reason"],
                         folder_contracts.ACCOUNT_SET_AMBIGUOUS)
        # 回答时没有录入标记（1.9.1 之前记的）：此刻有了也不比，只看经 Pearnly 写成的时刻
        remember("cy", T9, T8, T9, seen={T8: "", T9: ""})
        self.assertEqual(self.send(self.rule(), self.ticket("H6", date(2025, 6, 30)))["account_set"], _key(T9))
        # 现在记回答时，两样一起记下（`pending` 同一条 `current_book.seen_of`）
        wrote(T8, datetime(2026, 10, 1, 8, 0))
        self.assertEqual(current_book.marks([{"connection": "C1", "key": _key(T8)}, {"connection": "C1", "key": _key(T9)}]),
                         {_key(T8): "2026-10-01T08:00:00.000000~2026-10-07/121", _key(T9): "~2026-10-06/305"})

    def test_a_book_without_entries_at_the_answer_asks_again_once_it_has_one(self):
        remember("cy", T9, T8, T9, seen={T8: "", T9: ""})
        self.assertEqual(self.send(self.rule(), self.ticket("H1", date(2025, 6, 30)))["account_set"], _key(T9))
        wrote(T8, datetime(2026, 10, 5, 10, 0))
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["reason"],
                         folder_contracts.ACCOUNT_SET_AMBIGUOUS)

    def test_an_answer_stored_without_marks_is_still_used(self):
        """向后兼容：10-18 之前记的回答没有标记，另一份有了录入照旧用、不重问，也不查池登记；标记认不得、记的不是这一组
        候选（坏数据）同样当没有。"""
        key = remember("cy", T9, T8, T9)
        wrote(T8, datetime(2026, 10, 5, 10, 0))
        self.assertEqual(self.send(self.rule(), self.ticket("H1", date(2025, 6, 30)))["account_set"], _key(T9))
        self.assertEqual(connections.written_asked, [])
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        for bad in (policy_rules.book_marks({_key(T8): "", "s:\\70exp\\other": ""}), "not marks"):
            table["document_policy"] = json.dumps({key: _key(T9), policy_rules.current_book_seen_key(key): bad})
            self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["account_set"], _key(T9))
        self.assertEqual(connections.written_asked, [])

    def test_choosing_on_the_stopped_ticket_writes_the_key_the_task_reads(self):
        # 出这张票的任务（`folder_intake.push.source_rules` 要整套推送模块，这里直接给任务记的公司与分店）
        patcher = mock.patch.object(pending, "_task_company", lambda row: (self.company, "00000"))
        patcher.start()
        self.addCleanup(patcher.stop)
        history = env.Row(name="H1", invoice_date="2025-06-30", push_connection="C1", push_account_set=T8,
                          last_push_reason=folder_contracts.ACCOUNT_SET_AMBIGUOUS, last_push_status="")
        wrote(T8, datetime(2026, 10, 1, 8, 0))
        found = pending.current_book_choice(history, T9)
        self.assertEqual(found, {"workspace": "WS1", "key": remember("cy", T9, T8, T9), "value": _key(T9),
                                 "seen": policy_rules.book_marks({_key(T8): "2026-10-01T08:00:00", _key(T9): ""}),
                                 "years": [f"current_book_year|tax:{TAX}|00000|C1|2025-01-01"], "drop": []})
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["account_set"], _key(T9))
        # 列可换的账套时列全这一组（选了另一份就是改选），不按记住的筛；CC 详情给的「现用账套」候选同这一组
        self.assertEqual(sorted(item["key"] for item in pending.account_sets_for(history)), [_key(T8), _key(T9)])
        self.assertEqual(sorted(item["key"] for item in pending.current_book_options(history)), [_key(T8), _key(T9)])
        # 只有一份、选的不在候选里、不是停在待选账套的单：不记
        self.assertIsNone(pending.current_book_choice(history, Y26))
        self.assertIsNone(pending.current_book_choice(env.Row(history, invoice_date="2026-03-01"), Y26))
        self.assertIsNone(pending.current_book_choice(env.Row(history, last_push_reason="push.failed"), T9))

    def test_the_key_is_one_per_company_branch_part_and_set_of_candidates(self):
        key = policy_rules.current_book_key("tax:1", "00000", "cy", ["b", "a"])
        self.assertEqual(key, policy_rules.current_book_key("tax:1", "00000", "cy", ["a", "b", "a"]))
        self.assertTrue(key.startswith("current_book|tax:1|00000|cy|") and len(key.rsplit("|", 1)[1]) == 12)
        for other in (policy_rules.current_book_key("tax:2", "00000", "cy", ["a", "b"]),
                      policy_rules.current_book_key("tax:1", "00001", "cy", ["a", "b"]),
                      policy_rules.current_book_key("tax:1", "00000", "ny", ["a", "b"]),
                      policy_rules.current_book_key("tax:1", "00000", "cy", ["a", "b", "c"])):
            self.assertNotIn(other, ("", key))
        for empty in (policy_rules.current_book_key("", "00000", "cy", ["a", "b"]),
                      policy_rules.current_book_key("tax:1", "00000", "cy", ["a", "a"]),
                      policy_rules.current_book_key("tax:1", "00000", "later", ["a", "b"]),
                      policy_rules.current_book_key("x" * 240, "00000", "cy", ["a", "b"])):
            self.assertEqual(empty, "")
        self.assertEqual(policy_rules.current_book({key: "b"}, key, ["a", "b"]), "b")
        self.assertIsNone(policy_rules.current_book({key: "c"}, key, ["a", "b"]))
        self.assertIsNone(policy_rules.current_book({}, key, ["a", "b"]))
        # 存储只留认得的：键前缀、键长、值是非空的账套键（同字段里的商品单入账方式照旧）
        kept = policy_rules.normalize({key: "b", "current_book|x": "", "current_book|y": 5, "goods_posting|tax:1": "stock",
                                       "current_book|" + "z" * 240: "b", "payment_evidence": "skip"})
        self.assertEqual(kept, {key: "b", "goods_posting|tax:1": "stock", "payment_evidence": "skip"})
        # 段按日期落在候选的本年还是次年段：各份不在同一段不问
        books = [{"key": "a", "period_start": "2025-01-01", "period_end": "2025-12-31", "next_end": "2026-12-31",
                  "branch": "00000"},
                 {"key": "b", "period_start": "2026-01-01", "period_end": "2026-12-31", "branch": "00000"}]
        self.assertEqual(current_book.key_of("tax:1", "2026-03-01", books), "")
        self.assertEqual(current_book.key_of("tax:1", "2025-03-01", books[:1] * 2), "")
        # 跨分店不问（第五轮后审查）；同一分店时按分店筛过与没筛（任务没记分店、自动推按那一行的分店）算出同一个键
        same = [{"key": "a", "period_start": "2025-01-01", "period_end": "2025-12-31", "branch": "00000"},
                {"key": "b", "period_start": "2025-01-01", "period_end": "2025-12-31", "branch": ""}]
        self.assertEqual(current_book.key_of("tax:1", "2025-03-01", [same[0], {**same[1], "branch": "00001"}]), "")
        key = current_book.key_of("tax:1", "2025-03-01", same)
        self.assertTrue(key.startswith("current_book|tax:1|00000|cy|"))
        self.assertEqual(current_book.key_of("tax:1", "2025-03-01", identity.for_branch(same, "00000")), key)


class ChosenBookAwayTests(Base):
    """D-222（12-29，同 ERP 的 D-213）：同期两份选过 T8，T8 不见了、只剩 T9：不拿 T9 顶替，停下等人；T8 回来了照旧用它；人选了 T9 就记住。
    从没选过的不受影响。"""

    WAIT = {"status": "held", "reason": folder_contracts.ACCOUNT_SET_AWAY}

    def setUp(self):
        super().setUp()
        self.choose(T8)

    def catalog(self, *paths):
        """这台电脑此刻报上来的账套（T8、T9 同是 2025 年，次年段到 2026）。"""
        connections.catalogs["C1"] = [row(path, f"SINCER {number} 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31")
                                      for number, path in enumerate(paths, 8)]
        service.forget_cache()

    def choose(self, book, day="2025-06-30", paths=(T8, T9)):
        """人在停着的单上选 ``book``，照真的存法记下。"""
        self.catalog(*paths)
        with mock.patch.object(pending, "_task_company", lambda row: (self.company, "00000")):
            found = pending.current_book_choice(self.stopped(day), book)
        if found:
            self.record(found)
        return found

    def stopped(self, day="2025-06-30", reason=folder_contracts.ACCOUNT_SET_AWAY):
        return env.Row(name="H1", invoice_date=day, push_connection="C1", push_account_set=T8, last_push_reason=reason, last_push_status="")

    def record(self, found):
        """照真的那一处记（`history.document_policy.record`），调用方式同 `pending_api._remember`。"""
        frappe.db.tables.setdefault("Cowork Workspace", {}).setdefault("WS1", env.Row(name="WS1", document_policy="{}"))
        store = self.store()
        store.record(found["workspace"], found["key"], found.get("stored") or found["value"], seen=found.get("seen") or "",
                     years=found.get("years") or (), drop=found.get("drop") or ())

    @staticmethod
    def store():
        module = _load("d222_policy_store", APP / "history/document_policy.py", {
            "pearnly_cowork.history": types.SimpleNamespace(storage=None), "pearnly_cowork.history.storage": types.SimpleNamespace()})
        module._audit = lambda *args: None
        return module

    def years(self):
        return {key: value for key, value in json.loads(frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"]).items()
                if key.startswith("current_book_year|")}

    def test_the_one_left_is_never_used_and_the_chosen_one_is_used_again_when_back(self):
        self.catalog(T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30))), self.WAIT)
        self.assertEqual(self.fake.submitted, [])
        self.catalog(T8, T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H3", date(2025, 6, 30)))["account_set"], _key(T8))
        self.catalog(T8)   # 只有选过的那份回来：也是它
        self.assertEqual(self.send(self.rule(), self.ticket("H4", date(2025, 6, 30)))["account_set"], _key(T8))

    def test_a_company_that_never_chose_uses_its_only_book_as_before(self):
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.catalog(T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["account_set"], _key(T9))

    def test_answering_with_the_one_left_is_remembered_and_the_old_one_still_wins_when_both_are_back(self):
        found = self.choose(T9, paths=(T9,))
        self.assertEqual((found["value"], found["key"]), (_key(T9), f"current_book_year|tax:{TAX}|00000|C1|2025-01-01"))
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))["account_set"], _key(T9))
        with mock.patch.object(pending, "_task_company", lambda row: (self.company, "00000")):   # 同组停着的别的单认得出同一项
            self.assertEqual(pending.current_book_choice(self.stopped("2025-07-01"), T9), found)
        self.catalog(T8, T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H3", date(2025, 6, 30)))["account_set"], _key(T8))

    def test_next_years_documents_follow_the_choice_of_their_own_year(self):
        self.catalog(T9)   # 2026 年的单落在 T9 的次年段；2025 年选的是 T8，它不见了：同样停下，答案记在 2026 年名下
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2026, 1, 8))), self.WAIT)
        found = self.choose(T9, day="2026-01-08", paths=(T9,))
        self.assertEqual(found["key"], f"current_book_year|tax:{TAX}|00000|C1|2026-01-01")
        self.assertEqual(self.send(self.rule(), self.ticket("H3", date(2026, 1, 8)))["account_set"], _key(T9))
        self.assertEqual(self.send(self.rule(), self.ticket("H4", date(2025, 6, 30))), self.WAIT)   # 去年的没答，仍停
        connections.catalogs["C1"].append(row(Y26, "SINCER 2569", "2026-01-01", "2026-12-31"))      # 新年度账套建好
        service.forget_cache()
        self.assertEqual(self.send(self.rule(), self.ticket("H5", date(2026, 1, 8)))["account_set"], _key(Y26))

    def test_a_book_nobody_can_write_does_not_hand_the_company_over_to_a_third_one(self):
        third = "S:\\70EXP\\T10SINCER"
        self.catalog(T8, third)   # 选过 T8；组合变了、T8 写不进：不因为只有第三份写得进就换到它
        connections.catalogs["C1"][0]["attributes"]["writable"] = False
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30))), self.WAIT)

    def test_a_choice_on_another_branch_says_nothing_here_and_one_on_another_connection_asks_once(self):
        policy = json.loads(frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"])
        year = next(key for key in policy if key.startswith("current_book_year|"))
        # 别的连接上选过、这条没记过（选的人用不了这条连接）：先停下问，不写剩下那本；答过只管这条连接
        for other, sent in ((year.replace("|C1|", "|C9|"), False), (year.replace("|00000|", "|00001|"), True)):
            with self.subTest(other=other):
                moved = {(other if key == year else key): value for key, value in policy.items()}
                frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = json.dumps(moved)
                self.catalog(T9)
                result = self.send(self.rule(), self.ticket("H2", date(2025, 6, 30)))
                self.assertEqual(result.get("account_set"), _key(T9)) if sent else self.assertEqual(result, self.WAIT)
                if not sent:
                    self.choose(T9, paths=(T9,))
                    self.assertEqual(self.send(self.rule(), self.ticket("H3", date(2025, 6, 30)))["account_set"], _key(T9))
                    self.assertEqual(self.years()[other], moved[other])

    def test_an_answer_leaves_what_was_chosen_among_other_books_on_another_connection(self):
        """复审（12-29）：C2 上是另一组（T8、T10，选了 T10），在 C1 上答题不能把它删掉。"""
        third = "S:\\70EXP\\T10SINCER"
        connections.catalogs["C2"] = [row(T8, "SINCER 8", "2025-01-01", "2025-12-31"), row(third, "SINCER 10", "2025-01-01", "2025-12-31")]
        self.addCleanup(connections.catalogs.pop, "C2", None)
        connections.adapters["C2"] = connections.adapters.get("C1", "express")
        kept = f"current_book_year|tax:{TAX}|00000|C2|2025-01-01"
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        table["document_policy"] = json.dumps({**json.loads(table["document_policy"]), kept: "|" + _key(third)})
        self.choose(T9)
        self.assertEqual(self.years()[kept], "|" + _key(third))

    def test_another_years_choice_on_this_connection_does_not_hide_the_one_made_elsewhere(self):
        """第三轮复审（12-29）：这条连接上只选过别的年度，2025 年的是别的连接上选的：仍要停下。"""
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        table["document_policy"] = json.dumps({f"current_book_year|tax:{TAX}|00000|C1|2027-01-01": "|" + _key(T9),
                                               f"current_book_year|tax:{TAX}|00000|C9|2025-01-01": "|" + _key(T8)})
        self.catalog(T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30))), self.WAIT)

    def test_a_choice_without_a_branch_moves_to_the_branch_reported_with_the_tax_id(self):
        moved = policy_rules.renamed({"current_book|name:x||cy|0123456789ab": "t8", "current_book_year|name:x||C1|2025-01-01": "cy:0123456789ab|t8"},
                                     "name:x", "tax:1", "00000")
        # 年度那一项仍不带分店号（报税号的可能是另一个分店的账套），各分店都认
        self.assertEqual(moved, {"current_book|tax:1|00000|cy|0123456789ab": "t8", "current_book_year|tax:1||C1|2025-01-01": "cy:0123456789ab|t8"})
        self.assertEqual(policy_rules.current_book_year_keys(moved, "current_book|tax:1|00000|cy|0123456789ab"),
                         ["current_book_year|tax:1||C1|2025-01-01"])

    def test_the_tax_id_first_reported_by_another_branch_does_not_free_the_book_left(self):
        """第四轮复审（12-29）：按名称选了 T8；别的分店 00001 的账套先报税号；T8 不见、T9 报出 00000：仍要停下。答了 T9 只管 00000。"""
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        table["document_policy"] = json.dumps(policy_rules.renamed({"current_book_year|name:x||C1|2025-01-01": "cy:0123456789ab|" + _key(T8)},
                                                                   "name:x", f"tax:{TAX}", "00001"))
        self.catalog(T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30))), self.WAIT)
        self.choose(T9, paths=(T9,))
        self.assertEqual(self.send(self.rule(), self.ticket("H3", date(2025, 6, 30)))["account_set"], _key(T9))
        self.assertEqual(len(self.years()), 2)          # 没有分店号的那一项还在：别的分店照旧认它
        self.assertEqual(policy_rules.current_book_years(self.years(), f"tax:{TAX}", "00001", "C1", "2025-06-30"), [("2025-01-01", _key(T8))])

    def test_choosing_again_replaces_the_answer_kept_without_a_branch(self):
        """第五轮复审（12-29）：T8 报分店号、T9 不报。T8 不见时改选了 T9（没有分店号）；两本都回来又选 T8；T8 再不见：停下，不写 T9。"""
        catalog = self.catalog
        books = lambda: [{**item, "branch": "" if _key(item["key"]) == _key(T9) else item["branch"]} for item in tasks.books_of(self.company, "C1")]

        def answer(book):
            found = current_book.answer("WS1", f"tax:{TAX}", "2025-06-30", books(), _key(book), current_book.listed_of(books()), books())
            self.record(found)

        catalog(T9)
        answer(T9)
        self.assertEqual(self.years(), {f"current_book_year|tax:{TAX}||C1|2025-01-01": "|" + _key(T9)})
        catalog(T8, T9)
        answer(T8)
        self.assertEqual([value.partition("|")[2] for value in self.years().values()], [_key(T8)])
        catalog(T9)
        self.assertEqual(current_book.pick("WS1", f"tax:{TAX}", "2025-06-30", books(), current_book.listed_of(books()))[0].get("away"), _key(T8))

    def test_a_period_of_several_years_remembers_each_year(self):
        """D-332（01-02 接 MR.ERP 真写）：本年期间一段 2023 到 2026。选过的记在期间起始日名下，2026 年的票认不出，那本不见了不问就写进剩下的。"""
        def book(key, start="2023-01-01"): return {"key": key, "connection": "C1", "branch": "", "period_start": start, "period_end": "2026-12-31", "next_end": None}
        mine, other, later, who = book("6:1"), book("7:1"), book("8:1", "2025-01-01"), "mrerp:C1:TEST"
        both, name = [mine, other], f"current_book_year|{who}||C1|"
        self.assertIn(name + "2026-01-01", current_book.answer("WS1", who, "2026-03-05", both, "6:1", current_book.listed_of(both), both)["years"])
        for stored in ({name + "2026-01-01": "|6:1"}, {name + "2023-01-01": "|6:1"}, {name + "2025-01-01": "|6:1", name + "2023-01-01": "|7:1"}):
            with mock.patch.object(current_book, "policy", lambda workspace, stored=stored: stored):
                pick = lambda *books: current_book.pick("WS1", who, "2026-03-05", books, current_book.listed_of(books))
                self.assertTrue(pick(mine)[0].get("recalled"))
                for left in (other, later):
                    self.assertEqual(pick(left)[0].get("away"), "6:1")
                answered = current_book.answer("WS1", who, "2026-03-05", [other], "7:1", current_book.listed_of([other]))
                self.assertEqual((answered["key"], answered["stored"]), (name + "2026-01-01", "|7:1"))   # 改选只记这一年
        with mock.patch.object(current_book, "policy", lambda workspace: {name + "2023-01-01": "|6:1", name + "2026-01-01": "|7:1"}):
            self.assertTrue(current_book.pick("WS1", who, "2026-03-05", [other], {"7:1"})[0].get("recalled"))
        # 这条连接上只记过 2023 年的，今年的是在别的连接上改选的：听今年的
        with mock.patch.object(current_book, "policy", lambda workspace: {name + "2023-01-01": "|6:1", f"current_book_year|{who}||C2|2026-01-01": "|7:1"}):
            self.assertEqual(current_book.chosen_for("WS1", who, "2026-03-05", both, {"6:1", "7:1"}), ("2026-01-01", "7:1", False))

    def test_a_choice_without_a_branch_still_counts_on_days_the_branchs_own_one_does_not_cover(self):
        stored = {f"current_book_year|tax:{TAX}||C1|2025-04-01": "|t8", f"current_book_year|tax:{TAX}|00000|C1|2025-01-01": "|t9"}
        years = lambda day: sorted(book for _start, book in policy_rules.current_book_years(stored, f"tax:{TAX}", "00000", "C1", day))
        self.assertEqual((years("2025-06-30"), years("2026-02-01")), (["t9"], ["t8", "t9"]))

    def test_this_years_choice_made_elsewhere_comes_before_last_years_made_here(self):
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        table["document_policy"] = json.dumps({f"current_book_year|tax:{TAX}|00000|C1|2025-01-01": "|" + _key(T9),
                                               f"current_book_year|tax:{TAX}|00000|C9|2026-01-01": "|" + _key(T8)})
        self.catalog(T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2026, 1, 8))), self.WAIT)

    def test_two_different_answers_for_the_same_year_ask_instead_of_taking_one(self):
        """第六轮复审（12-29）：C8 选了 T8、C9 选了 T9，C1 没选过、只剩 T9：问人；答过以后认 C1 自己的。"""
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        for number, (one, other) in enumerate((("2025-01-01", "2025-01-01"), ("2025-01-01", "2025-04-01"), ("2025-04-01", "2025-01-01"))):
            for day in (date(2025, 6, 30), date(2026, 5, 8)):   # 次年段看上一年选的
                with self.subTest(one=one, other=other, day=day):
                    table["document_policy"] = json.dumps({f"current_book_year|tax:{TAX}|00000|C8|{one}": "|" + _key(T8),
                                                           f"current_book_year|tax:{TAX}|00000|C9|{other}": "|" + _key(T9)})
                    self.catalog(T9)
                    self.assertEqual(self.send(self.rule(), self.ticket(f"H2-{number}-{day}", day)), self.WAIT)
                    self.choose(T9, day=str(day), paths=(T9,))
                    self.assertEqual(self.send(self.rule(), self.ticket(f"H3-{number}-{day}", day))["account_set"], _key(T9))

    def test_a_tax_id_filled_in_without_a_new_identity_changes_nothing_else(self):
        """第四轮复审（12-29）：MR.ERP 只补税号、不换身份。"""
        told = []
        with mock.patch.object(frappe, "hooks", {**HOOKS, "cowork_company_renamed": ["test.renamed"]}), \
                mock.patch.object(frappe, "get_attr", lambda path: lambda *args: told.append(args)):
            row = {"name": self.company, "identity": f"tax:{TAX}"}
            self.assertTrue(service._autofill(row, {"tax_id": TAX}))
            self.assertEqual(told, [])
            self.assertTrue(service._autofill(row, {"identity": "tax:new", "tax_id": TAX}))
            self.assertEqual(told, [("WS1", f"tax:{TAX}", "tax:new", "")])

    def test_the_upgrade_patch_moves_only_choices_that_are_surely_this_companys_and_goes_on_after_a_failure(self):
        patch = _load("d222_patch_moves", APP / "patches/v0_0_38_current_book_years.py", {})
        row = lambda tax, name, own="": {"adapter": "express", "seed_connection": "C1", "name_key": name, "branch": "",
                                         "identity": own or f"tax:{tax}"}
        alias = lambda name: patch.identity.name_identity("C1", name)
        rows = {"A": row(1, "a"), "X": row(0, "x", alias("x")), "Y": row(2, "x"), "P": row(3, "p"), "Q": row(4, "p"), "Z": row(5, "z")}
        moved, undone = [], []

        def rename(workspace, old, new, branch):
            if new == "tax:1":
                raise RuntimeError("lock wait")
            moved.append((old, new))

        store = types.SimpleNamespace(company_renamed=rename)
        with mock.patch.dict(sys.modules, {"pearnly_cowork.history": types.SimpleNamespace(document_policy=store),
                                           "pearnly_cowork.history.document_policy": store}), \
                mock.patch.object(patch.frappe, "get_all", lambda *a, **k: list(rows)), \
                mock.patch.object(patch.service, "get", rows.get), \
                mock.patch.object(patch.frappe.db, "get_value", lambda *a, **k: "WS1"), \
                mock.patch.object(patch.frappe.db, "savepoint", lambda name: None, create=True), \
                mock.patch.object(patch.frappe.db, "rollback", lambda **k: undone.append(k), create=True), \
                mock.patch.object(patch.frappe, "log_error", lambda **k: None, create=True), \
                mock.patch.object(patch.frappe, "get_traceback", lambda: "", create=True), \
                mock.patch.object(patch.frappe, "clear_messages", lambda: None, create=True):
            patch._follow_identities()
        self.assertEqual((moved, len(undone)), ([(alias("z"), "tax:5")], 1))

    def test_the_choice_follows_a_company_that_later_reports_its_tax_id(self):
        old, new = "name:express:C1:x", f"tax:{TAX}"
        policy = json.loads(frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"])
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        table["document_policy"] = json.dumps({**{key.replace(new, old): value for key, value in policy.items()}, "goods_posting|" + old: "stock"})
        self.store().company_renamed("WS1", old, new)
        self.assertEqual(json.loads(table["document_policy"]), {**policy, "goods_posting|" + old: "stock"})   # 入账方式按各身份认，不搬
        service_source = (APP / "companies/service.py").read_text(encoding="utf-8")
        self.assertIn('frappe.get_hooks("cowork_company_renamed")', service_source)

    def test_a_ticket_waiting_for_the_chosen_book_is_not_sent_after_the_choice_was_forgotten(self):
        self.catalog(T9)
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        name = self.ticket("H2", date(2025, 6, 30))
        frappe.db.tables[HISTORY][name]["last_push_reason"] = folder_contracts.ACCOUNT_SET_AWAY
        self.assertEqual(self.send(self.rule(), name), self.WAIT)

    def test_a_ticket_that_becomes_a_proposal_once_the_book_is_back_no_longer_reads_as_waiting_for_it(self):
        self.catalog(T8, T9)
        for action, kept in (("propose", False), ("stop", False), ("push", None)):
            with self.subTest(action=action):
                name = self.ticket("H-" + action, date(2025, 6, 30))
                frappe.db.tables[HISTORY][name]["last_push_reason"] = folder_contracts.ACCOUNT_SET_AWAY
                self.fake.failures.clear()
                judged = {"assessed": True, "class": "B", "tier": "L0", "action": action, "codes": "", "proposal": {}, "checked_at": None,
                          "automation": {}}
                self.push.push_state.record_assessment = lambda *args, **kwargs: None
                with mock.patch.object(self.push.application, "assess", lambda *args, **kwargs: judged):
                    result = self.send(self.rule(), name)
                self.assertEqual(result["status"], "sent" if action == "push" else "held")
                self.assertEqual(self.fake.failures, [] if action == "push" else [(name, "", {})])

    def test_the_automatic_judgement_sees_two_books_and_the_page_lists_the_one_left(self):
        automation = importlib.import_module("pearnly_cowork.companies.automation")
        self.catalog(T9)
        catalog = connections.catalogs["C1"]
        self.assertEqual(automation.day_books("C1", catalog[0], "2025-06-30", catalog), [_key(T9), _key(T8)])
        with mock.patch.object(pending, "_task_company", lambda row: (self.company, "00000")):
            self.assertEqual([item["key"] for item in pending.account_sets_for(self.stopped())], [_key(T9)])
            # 只剩这一本：名字带位置，看得出是另一处的同名账套（D-297）
            self.assertTrue(pending.account_sets_for(self.stopped())[0]["label"].endswith(" · " + _key(T9)))
            self.assertEqual([item["key"] for item in pending.current_book_options(self.stopped())], [_key(T9)])
        self.choose(T9, paths=(T9,))
        self.assertEqual(automation.day_books("C1", catalog[0], "2025-06-30", catalog), [_key(T9)])

    def test_the_new_conversation_asks_instead_of_defaulting_to_the_one_left(self):
        provider = importlib.import_module("pearnly_cowork.companies.provider")
        default = lambda: provider.ledgers(self.company, "2025-06", "", "a@example.com")
        self.assertTrue(default()["default"])
        self.assertFalse([item for item in default()["options"] if _key(T9) in item["label"]])
        self.catalog(T9)
        found = default()
        self.assertEqual((found["default"], len(found["options"])), ("", 1))
        self.assertTrue(found["options"][0]["label"].endswith(" · " + _key(T9)), found)   # D-297
        saved = []
        hooks = {**HOOKS, "cowork_remember_policy": ["test.record"]}
        with mock.patch.object(frappe, "hooks", hooks), mock.patch.object(
                frappe, "get_attr", lambda path: lambda *args, **more: saved.append(args)):
            provider.remember_ledger(self.company, "2025-06", found["options"][0]["id"])
        self.assertEqual(saved, [("WS1", f"current_book_year|tax:{TAX}|00000|C1|2025-01-01", "|" + _key(T9))])
        self.record({"workspace": "WS1", "key": saved[0][1], "value": saved[0][2]})
        self.assertEqual(default()["default"], found["options"][0]["id"])
        self.assertNotIn(_key(T9), default()["options"][0]["label"])   # 选过它以后就是用着的那本，不再带

    def left(self):
        return left_over.keys("C1", "express", connections.catalogs["C1"], connections.registered_books("C1"))

    def wrote(self, *paths):
        """登记上写成过的账套，最近的在后；从目录消失后登记仍在。"""
        rows = {item["source_id"]: item for item in (row(T7, "SINCER 7 2567", "2024-01-01", "2024-12-31", next_end="2025-12-31"),
                                                     *(row(path, path[-8:], "2025-01-01", "2025-12-31", next_end="2026-12-31") for path in (T8, T9)))}
        connections.wrote["C1"] = [{"key": _key(path), "label": rows[path]["label"], "uid": "", "attributes": rows[path]["attributes"],
                                    "at": datetime(2026, 12, 1 + index)} for index, path in enumerate(paths)]
        self.addCleanup(connections.wrote.pop, "C1", None)

    def test_the_book_left_is_marked_wherever_a_person_picks_one(self):
        """D-222（12-31 真机）：选过 T8、只剩 T9：选账套的地方认得出 T9 是剩下的，不替人选；T8 回来、或改选了 T9 就不算。"""
        self.assertEqual(self.left(), {})
        self.choose(T8)
        self.assertEqual(self.left(), {})
        self.catalog(T9)
        self.assertEqual(self.left(), {T9: _key(T8)})
        self.assertEqual(left_over.settled(self.company, "2025-06"), ("C1", _key(T8)))
        self.choose(T9, paths=(T9,))
        self.assertEqual(self.left(), {})
        self.assertEqual(left_over.settled(self.company, "2025-06"), ("C1", _key(T9)))

    def test_the_chosen_book_that_cannot_be_written_leaves_the_other_one_marked(self):
        self.choose(T8)
        for item in connections.catalogs["C1"]:
            if item["source_id"] == T8:
                item["attributes"]["writable"] = False
        self.assertEqual(self.left(), {T9: _key(T8)})

    def test_a_company_that_never_chose_goes_by_the_book_it_was_last_written_into(self):
        """LINE 里点选的账套不记成公司的选择：一直写 T8、T8 不见了，剩下的 T9 一样不替人选；写过 T9 以后不再问。"""
        provider = importlib.import_module("pearnly_cowork.companies.provider")
        default = lambda: provider.ledgers(self.company, "2025-06", "", "a@example.com")["default"]
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.wrote(T9, T8)
        self.assertEqual(self.left(), {})
        self.catalog(T9)
        self.assertTrue(self.left().get(T9) == _key(T8) and default() == "")
        self.assertEqual(left_over.settled(self.company, "2025-06"), ("C1", _key(T8)))
        self.wrote(T8, T9)
        self.assertEqual(self.left(), {})
        self.assertTrue(default())
        self.wrote(T7)   # 上一年的那本删了，今年的是新开的：期间不重叠，不问
        self.assertEqual(self.left(), {})
        self.assertIsNone(left_over.settled(self.company, "2025-06"))

    def test_a_task_never_writes_into_the_book_left_when_the_company_never_chose_but_used_another_one(self):
        """12-31：没人选过，一直写的 T8 不见了、只剩 T9：没人在场不写 T9，停下；人在待处理选一次 T9 就记住，同组的照写。"""
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        table["document_policy"] = "{}"
        automation = importlib.import_module("pearnly_cowork.companies.automation")
        self.wrote(T8)
        self.catalog(T9)
        self.assertEqual(self.send(self.rule(), self.ticket("H1", date(2025, 6, 30))), self.WAIT)
        self.assertEqual(self.fake.submitted, [])
        left = connections.catalogs["C1"][0]
        self.assertEqual(sorted(automation.day_books("C1", left, "2025-06-30", connections.catalogs["C1"])), sorted([_key(T8), _key(T9)]))
        self.choose(T9, paths=(T9,))
        self.assertEqual(list(self.years().values()), ["|" + _key(T9)])
        self.assertEqual((self.follow.choose(self.rule(), "H1")["key"], self.follow.choose(self.rule(), "H1")["recalled"]), (_key(T9), True))

    def test_both_ways_a_company_comes_to_never_have_chosen_stop_the_same(self):
        """主会话 12-31：只在 LINE 点选过（两本都在，写的一直是 T8）；原来只有 T8、后来多了 T9。T8 不见了都停，不写 T9。"""
        for name, before in (("picked in LINE only", (T8, T9)), ("one book, then another one", (T8,))):
            with self.subTest(name):
                frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
                self.catalog(*before)
                self.wrote(T8)
                self.catalog(T8, T9)
                self.catalog(T9)
                self.fake.submitted.clear()
                self.assertEqual(self.send(self.rule(), self.ticket("H1", date(2025, 6, 30))), self.WAIT)
                self.assertEqual(self.fake.submitted, [])

    def test_a_book_of_no_branch_still_there_is_not_counted_as_gone(self):
        """审查（12-31）：任务按分店筛掉的那本（没报分店号）还在目录里、最近写过：不算不见了。"""
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.wrote(T8)
        connections.wrote["C1"][0]["attributes"]["branch"] = ""
        self.catalog(T8, T9)
        for item in connections.catalogs["C1"]:
            if item["source_id"] == T8:
                item["attributes"]["branch"] = ""
        connections.catalogs["C1"].append(row(T7, "SINCER 7 2567", "2024-01-01", "2024-12-31", branch="00001"))
        found = tasks.books_of(self.company, "C1", "2025-06-30", "00000")
        self.assertFalse(any(item.get("away") for item in found), found)

    def test_picking_the_book_left_for_a_task_is_remembered_for_the_years_it_covers(self):
        """任务表单里人选了剩下的 T9：记成它管的那一年与次年段（不看今天是哪个月，几个分店各管各的），到点不再停；还没不见的不记。"""
        provider = importlib.import_module("pearnly_cowork.companies.provider")
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.wrote(T8)
        hooked = lambda: mock.patch.multiple(frappe, get_hooks=lambda name=None: ["x"] if name == "cowork_remember_policy" else [],
                                             get_attr=lambda path: lambda workspace, key, value, drop=(): self.store().record(workspace, key, value, drop=drop))
        self.catalog(T8, T9)
        with hooked():
            provider.remember_picked(self.company, "C1", T9)
        self.assertEqual(self.years(), {})
        self.catalog(T9)
        connections.catalogs["C1"].append(row("S:\\70EXP\\B2", "SINCER 2 2568", "2025-01-01", "2025-12-31", branch="00001"))
        service.forget_cache()
        with hooked():
            provider.remember_picked(self.company, "C1", T9)
        self.assertEqual(self.years(), {f"current_book_year|tax:{TAX}|00000|C1|2025-01-01": "|" + _key(T9)})   # 次年段跟着它，不必另记
        for day in (date(2025, 6, 30), date(2026, 2, 1)):
            self.assertEqual(self.send(self.rule(), self.ticket(f"H{day.year}", day))["account_set"], _key(T9))

    def test_a_conversation_pick_of_the_book_left_is_remembered_too(self):
        provider = importlib.import_module("pearnly_cowork.companies.provider")
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.wrote(T8)
        self.catalog(T9)
        saved, book = [], service.listed_books(service.get(self.company), None)[0]
        with mock.patch.multiple(frappe, get_hooks=lambda name=None: ["x"], get_attr=lambda path: lambda *args, **more: saved.append(args)):
            provider.remember_ledger(self.company, "2025-06", book["identity"])
        self.assertEqual(saved, [("WS1", f"current_book_year|tax:{TAX}|00000|C1|2025-01-01", "|" + _key(T9))])

    def test_cc_details_offer_the_choice_when_nothing_was_ever_chosen(self):
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.catalog(T9)
        with mock.patch.object(pending, "_task_company", lambda row: (self.company, "00000")):
            self.assertEqual([item["key"] for item in pending.current_book_options(self.stopped())], [_key(T9)])

    def test_a_task_of_a_company_with_one_book_is_not_stopped(self):
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.catalog(T9)
        for wrote in ((), (T9,), (T7,)):     # 没写过、写的就是它、写过去年那本
            self.wrote(*wrote)
            self.assertEqual(self.send(self.rule(), self.ticket("H" + str(len(wrote) + len(self.fake.submitted)), date(2025, 6, 30)))["account_set"], _key(T9))

    def test_the_same_book_reported_from_another_place_is_not_another_one(self):
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        self.wrote(T8)
        connections.wrote["C1"][0]["uid"] = "vol:1"
        self.catalog(T9)
        next(item for item in connections.catalogs["C1"] if item["source_id"] == T9)["attributes"]["book_uid"] = "vol:1"
        service.forget_cache()
        self.assertEqual(self.left(), {})

    def test_a_chosen_book_that_only_changed_its_path_is_still_there(self):
        """审查（12-31）：选过 T8，同一本（文件号一样）现在报成另一个写法：不算不见了，去向记此刻的写法。"""
        moved = "\\\\server\\70exp\\t8sincer"
        self.wrote(T8)
        connections.wrote["C1"][0].update(uid="vol:1", at=None)
        self.catalog(T9)
        connections.catalogs["C1"].append(row(moved, "SINCER 8 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31"))
        connections.catalogs["C1"][-1]["attributes"]["book_uid"] = "vol:1"
        service.forget_cache()
        self.assertEqual(self.left(), {})
        self.assertEqual(left_over.settled(self.company, "2025-06"), ("C1", moved))

    def test_the_book_used_on_another_connection_keeps_its_own_connection(self):
        connections.catalogs["C2"] = [row(T8, "SINCER 8 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31")]
        self.addCleanup(connections.catalogs.pop, "C2", None)
        connections.adapters["C2"] = "express"
        self.catalog(T9)
        # 只是路径相同（另一台电脑上的同一个盘符）：不是选过的那本
        self.assertEqual(left_over.settled(self.company, "2025-06"), ("C1", _key(T8)))
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        table["document_policy"] = table["document_policy"].replace("|C1|", "|C2|")   # 当初就是在 C2 上选的
        self.assertEqual(left_over.settled(self.company, "2025-06"), ("C2", _key(T8)))

    def test_the_chosen_book_without_its_period_still_marks_the_one_left(self):
        self.wrote(T8)
        for name in ("period_start", "period_end", "next_end"):
            next(item for item in connections.catalogs["C1"] if item["source_id"] == T8)["attributes"].pop(name, None)
        with mock.patch.object(frappe.utils, "nowdate", lambda: "2025-06-30", create=True):
            self.assertEqual(self.left(), {T9: _key(T8)})

    def test_the_book_last_written_is_only_kept_for_months_it_covers_and_when_every_one_left_points_to_it(self):
        frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = "{}"
        this_year = {"key": _key(Y26), "label": "SINCER 2569", "uid": "", "at": datetime(2026, 12, 9),
                     "attributes": row(Y26, "SINCER 2569", "2026-01-01", "2026-12-31")["attributes"]}
        connections.wrote["C1"] = [this_year]
        self.addCleanup(connections.wrote.pop, "C1", None)
        self.catalog(T9)
        self.assertIsNone(left_over.settled(self.company, "2025-06"))          # 去年的票：今年那本不管这个月
        self.assertEqual(left_over.settled(self.company, "2026-06"), ("C1", _key(Y26)))
        self.wrote("S:\\70EXP\\T7SINCER", T8)
        self.catalog(T9, "S:\\70EXP\\T10SINCER")                              # 剩下两本：都指向不见了的 T8
        self.assertEqual(left_over.settled(self.company, "2025-06"), ("C1", _key(T8)))

    def test_a_book_left_whose_period_could_not_be_read_is_still_marked(self):
        self.choose(T8)
        self.catalog(T9)
        for name in ("period_start", "period_end", "next_end"):
            next(item for item in connections.catalogs["C1"] if item["source_id"] == T9)["attributes"].pop(name, None)
        with mock.patch.object(frappe.utils, "nowdate", lambda: "2025-06-30", create=True):
            self.assertEqual(self.left(), {T9: _key(T8)})

    def test_a_chosen_book_whose_period_could_not_be_read_counts_as_away(self):
        """独立审查（12-29）：T8 还在名单里、这次没读到会计期间：说不出它管不管这一天，不能当没选过去写 T9。"""
        self.catalog(T8, T9)
        for name in ("period_start", "period_end", "next_end"):
            connections.catalogs["C1"][0]["attributes"].pop(name, None)
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30))), self.WAIT)
        self.assertEqual(self.fake.submitted, [])

    def test_an_answer_replaces_the_old_one_when_branch_or_start_day_are_written_differently(self):
        """独立审查（12-29）：答案记在原来那一项的年度名下、旧的作废：不然选了 T9 仍一直停；之后改选 T8 再不见，又写进 T9。"""
        connections.catalogs["C1"] = [row(T9, "SINCER 9 2568", "2025-01-01", "2025-12-31", next_end="2026-12-31", branch="")]
        service.forget_cache()
        for start, number in (("2025-01-01", "00000"), ("2025-04-01", "00000"), ("2025-01-01", "")):
            with self.subTest(start=start, number=number):
                key = f"current_book_year|tax:{TAX}|{number}|C1|{start}"
                frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"] = json.dumps({key: "|" + "z" + _key(T8)})
                with mock.patch.object(pending, "_task_company", lambda found: (self.company, "")):
                    self.assertEqual(self.send(self.rule(company_branch=""), self.ticket("H2", date(2025, 6, 30))), self.WAIT)
                    self.record(pending.current_book_choice(self.stopped(), T9))
                # 旧的没有分店号：留着（可能说的是别的分店），这个分店认自己新答的
                self.assertEqual(len(self.years()), 1 if number else 2, self.years())
                self.assertEqual(self.send(self.rule(company_branch=""), self.ticket("H3", date(2025, 6, 30)))["account_set"], _key(T9))

    def test_a_choice_is_remembered_on_every_connection_that_reports_the_same_two_books(self):
        connections.catalogs["C2"] = [dict(item) for item in connections.catalogs["C1"]]
        self.addCleanup(connections.catalogs.pop, "C2", None)
        connections.adapters["C2"] = connections.adapters.get("C1", "express")
        frappe.db.tables["Cowork ERP Connection"]["C2"] = env.Row(frappe.db.tables["Cowork ERP Connection"]["C1"], name="C2")
        service.forget_cache()
        self.choose(T8)
        self.assertEqual(sorted(key.split("|")[3] for key in self.years()), ["C1", "C2"])
        self.choose(T9)
        self.assertEqual(set(self.years().values()), {next(iter(self.years().values()))})
        self.assertTrue(next(iter(self.years().values())).endswith(_key(T9)))

    def test_the_chosen_one_of_three_that_is_away_also_waits_for_it(self):
        third = "S:\\70EXP\\T10SINCER"
        self.choose(T8, paths=(T8, T9, third))
        self.catalog(T9, third)
        self.assertEqual(self.send(self.rule(), self.ticket("H2", date(2025, 6, 30))), self.WAIT)

    def test_forgetting_the_choice_forgets_its_year(self):
        group = next(key for key in json.loads(frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"]) if key.startswith("current_book|"))
        self.assertEqual(len(self.years()), 1)
        self.assertEqual(self.store().forget("WS1", group), 1)
        self.assertEqual(self.years(), {})

    def test_the_upgrade_patch_writes_the_year_and_keeps_everything_else(self):
        table = frappe.db.tables["Cowork Workspace"]["WS1"]
        year = self.years()
        before = {key: value for key, value in json.loads(table["document_policy"]).items() if key not in year}
        table["document_policy"] = json.dumps({**before, "unknown_key": "kept"})
        self.catalog(T8, T9)
        patch = _load("d222_patch", APP / "patches/v0_0_38_current_book_years.py", {})
        for _ in range(2):
            patch._fill("WS1", {f"tax:{TAX}": tasks.books_of(self.company, "C1")})
            self.assertEqual(json.loads(table["document_policy"]), {**before, **year, "unknown_key": "kept"})

    def test_choices_made_before_the_upgrade_get_their_year_once_and_go_with_their_group(self):
        policy = json.loads(frappe.db.tables["Cowork Workspace"]["WS1"]["document_policy"])
        year = next(key for key in policy if key.startswith("current_book_year|"))
        group = next(key for key in policy if key.startswith("current_book|"))
        old = {group: policy[group]}
        self.catalog(T8, T9)
        books = tasks.books_of(self.company, "C1")
        self.assertEqual(current_book.years_of(f"tax:{TAX}", books, old), {year: policy[year]})
        self.assertEqual(current_book.years_of(f"tax:{TAX}", books, policy), {})
        self.assertEqual(policy_rules.current_book_year_keys(policy, group), [year])
        self.assertEqual(policy_rules.current_book_year_keys({year: "|" + _key(T9)}, group), [])   # 只剩一份时另答的，不是这一组记的


class DefaultsTests(Base):
    def test_task_defaults_follow_only_where_the_codes_exist(self):
        rule = self.rule(defaults_json=json.dumps({"account": "5300", "payment": "cash", "department": "HQ"}))
        self.pool.masters = {_key(Y26): {"reported_accounts": [{"code": "5300"}], "reported_departments": []}}
        self.send(rule, self.ticket("H1", date(2026, 5, 1)))  # 新年度：科目在、部门不在 → 部门不用
        self.send(rule, self.ticket("H2", date(2025, 5, 1)))  # 任务存下的那份：原样
        self.pool.masters = {}
        self.send(rule, self.ticket("H3", date(2026, 5, 2)))  # 新年度科目表还没读到：科目、部门都先不用
        fixed = [item[2] for item in self.fake.submitted]
        self.assertEqual(fixed[0], {"account": "5300", "payment": "cash"})
        self.assertEqual(fixed[1], {"account": "5300", "payment": "cash", "department": "HQ"})
        self.assertEqual(fixed[2], {"payment": "cash"})

    def test_a_human_repush_into_another_year_of_the_company_keeps_the_task_defaults(self):
        rule = self.rule(defaults_json=json.dumps({"payment": "credit"}))
        frappe.db.tables[RULE] = {"R1": env.Row(rule)}
        frappe.db.tables[FILE] = {"F1": env.Row(name="F1", rule="R1", source_file="SF-H1", histories_json='["H1"]')}
        self.ticket("H1", date(2026, 5, 1))
        env.fresh_request()
        self.assertEqual(self.push.fixed_for("H1", "C1", Y26), {"payment": "credit"})
        self.assertEqual(self.push.fixed_for("H1", "C1", "S:\\70EXP\\OTHERCO"), {})
        frappe.db.tables[RULE]["R1"].update(company="")
        self.assertEqual(self.push.fixed_for("H1", "C1", Y26), {})  # 不跟随的任务：只认自己的那份


class TicketTargetTests(unittest.TestCase):
    def test_retarget_replaces_the_recognised_target_once(self):
        env.reset()
        frappe.db.tables[HISTORY] = {"H1": env.Row(name="H1", push_connection="C1", push_account_set=T8)}
        writes = []
        original = frappe.db.set_value
        frappe.db.set_value = lambda *a, **k: writes.append(a) or original(*a, **k)
        push_state = _load("t1_push_state", APP / "history/push_state.py", {})
        push_state.retarget("H1", "C1", _key(Y26))
        push_state.retarget("H1", "C1", _key(Y26))
        push_state.retarget("H1", "", _key(Y26))
        self.assertEqual(frappe.db.tables[HISTORY]["H1"]["push_account_set"], _key(Y26))
        self.assertEqual(len(writes), 1)


class ResultTests(unittest.TestCase):
    def test_stopped_tickets_count_as_waiting_for_an_account_set(self):
        for code in folder_contracts.ACCOUNT_SET_STOPS:
            self.assertEqual(folder_contracts.ticket_state({"status": "held", "reason": code}, ""),
                             ("stopped", "account_set"))
        self.assertEqual(folder_contracts.ticket_state({"status": "held", "reason": "choice_needed:account"}, ""),
                         ("stopped", "choice:account"))
        self.assertEqual(folder_contracts.ticket_state({"status": "held", "reason": code}, "success"), ("pushed", ""))

    def test_results_name_the_account_sets_actually_used(self):
        files = [{"outcome_json": json.dumps({"H1": {"status": "sent", "account_set": "a", "account_label": "ABC 2568"},
                                              "H2": {"status": "sent", "account_set": "b", "account_label": "ABC 2569"},
                                              "H3": {"status": "sent", "account_set": "b", "account_label": "ABC 2569"},
                                              "_retry": {"H4": 1}, "H5": {"status": "sent", "record": "x"}})}]
        self.assertEqual(folder_contracts.account_sets(files), [
            {"account_set_key": "b", "account_label": "ABC 2569", "tickets": 2},
            {"account_set_key": "a", "account_label": "ABC 2568", "tickets": 1}])
        self.assertEqual(folder_contracts.account_sets([{"outcome_json": '{"H1": {"status": "sent"}}'}]), [])

    def test_reason_codes_have_three_languages(self):
        import csv

        with open(APP / "i18n/messages.tsv", encoding="utf-8") as handle:
            rows = {line["key"]: line for line in csv.DictReader(handle, delimiter="\t") if line.get("key")}
        for code in folder_contracts.ACCOUNT_SET_STOPS:
            self.assertTrue(all(rows[code][lang].strip() for lang in ("en", "zh", "th", "ja")), code)
        source = (APP / "folder_intake/briefs.py").read_text(encoding="utf-8")
        self.assertIn('found["stop_reasons"].get("account_set")', source)


class PatchTests(Base):
    """旧任务补公司（`v0_0_23_folder_task_company`）：唯一对上一家才补，对不上留空，可重复执行。"""

    def run_patch(self):
        rules = frappe.db.tables[RULE]
        frappe.db.has_column = lambda doctype, column: True
        frappe.db.sql = lambda query, values=None, as_dict=False: [
            env.Row(name=item["name"], connection=item["connection"], account_set_key=item["account_set_key"],
                    rule_owner=item["rule_owner"]) for item in sorted(rules.values(), key=lambda x: x["name"])
            if not item.get("company") and item.get("account_set_key") and item.get("rule_owner")
            and frappe.db.tables["Cowork ERP Connection"].get(item["connection"], {}).get("adapter") == "express"]
        writes = []
        original = frappe.db.set_value
        frappe.db.set_value = lambda *a, **k: writes.append(a) or original(*a, **k)
        patch = _load("t1_patch", APP / "patches/v0_0_23_folder_task_company.py", {})
        patch.execute()
        frappe.db.set_value = original
        return writes

    def test_backfill_is_unique_only_and_repeatable(self):
        frappe.db.tables["Cowork ERP Connection"]["M1"].update(adapter="mrerp")
        frappe.db.tables[RULE] = {
            "R1": env.Row(name="R1", connection="C1", account_set_key=T7, rule_owner="a@example.com", company=""),
            "R2": env.Row(name="R2", connection="C1", account_set_key="S:\\70EXP\\GONE", rule_owner="a@example.com",
                          company=""),
            "R3": env.Row(name="R3", connection="M1", account_set_key="2569", rule_owner="a@example.com", company=""),
            "R4": env.Row(name="R4", connection="C1", account_set_key=Y26, rule_owner="nobody@example.com", company=""),
            "R5": env.Row(name="R5", connection="C1", account_set_key=T8, rule_owner="a@example.com", company="KEEP",
                          company_branch="00000")}
        connections.users["C1"] = {"a@example.com"}  # R4 的负责人用不了这条连接：读不到目录，留空
        first = self.run_patch()
        rules = frappe.db.tables[RULE]
        self.assertEqual({name: (item.get("company"), item.get("company_branch")) for name, item in rules.items()}, {
            "R1": (self.company, "00000"), "R2": ("", None), "R3": ("", None), "R4": ("", None), "R5": ("KEEP", "00000")})
        self.assertEqual(len(first), 1)
        self.assertEqual(self.run_patch(), [])  # 再跑一次：没有新写入，结果不变
        self.assertEqual(rules["R1"]["company"], self.company)
        self.assertEqual(frappe.session.user, "a@example.com")  # 按负责人算完还原身份

    def test_patch_is_listed_after_the_model_sync(self):
        listed = (APP / "patches.txt").read_text(encoding="utf-8")
        self.assertGreater(listed.index("v0_0_23_folder_task_company"), listed.index("[post_model_sync]"))
        doctype = json.loads((APP / "pearnly_cowork/doctype/cowork_folder_intake_rule/cowork_folder_intake_rule.json")
                             .read_text(encoding="utf-8"))
        fields = {item["fieldname"]: item for item in doctype["fields"]}
        self.assertEqual((fields["company"]["fieldtype"], fields["company"]["read_only"]), ("Data", 1))
        self.assertEqual(fields["company_branch"]["read_only"], 1)
        hooks = (APP / "hooks.py").read_text(encoding="utf-8")
        for name, targets in HOOKS.items():
            self.assertIn(f"{name} = {json.dumps(targets)}", hooks)


def mr_row(key, label, start=None, end=None, tax=None):
    attributes = {"comidyear": key.split(":")[0], "seldb": key.split(":")[1], "company": "001", "company_name": "MR Co"}
    if start:
        attributes.update(period_start=start, period_end=end)
    if tax:
        attributes["tax_id"] = tax
    return {"source_id": key, "label": label, "active": True, "attributes": attributes}


class MrErpFollowTests(Base):
    """MR.ERP 定时任务跟随公司当年账套（2026-10-19）：刷新账套时读到每个年度库的会计期间后，到点按单据日期换年度库，
    服务器直接写、不看电脑；年度库还没读到期间照旧推往固定账套，不停下；旧任务由补丁补公司；主档按读到的总店税号补税号。"""

    YEARS = (mr_row("12:3", "TEST2019", "2019-01-01", "2019-12-31", TAX), mr_row("13:4", "TEST2020", "2020-01-01",
                                                                                "2020-12-31", TAX))

    def setUp(self):
        super().setUp()
        env.reset(M1=[dict(item) for item in self.YEARS])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["M1"].update(adapter="mrerp", record_revision=1)
        self.company = env.make("M1", "12:3")["id"]
        env.fresh_request()
        self.pool, self.fake = Pool(), Push()
        self.follow = load_follow(self.pool)
        self.push = load_push(self.follow, self.fake)

    def mr_rule(self, **extra):
        return self.rule(connection="M1", account_set_key="12:3", company=self.company, company_branch="",
                         posting_kind="", payment="credit", **extra)

    def test_saving_names_the_company_and_tickets_go_to_their_own_year(self):
        self.assertEqual(tasks.company_of("M1", "13:4"), {"company": self.company, "branch": ""})
        self.assertEqual([item["key"] for item in tasks.books_of(self.company, "M1", "2020-05-01")], ["13:4"])
        self.send(self.mr_rule(), self.ticket("H1", "2020-03-01"))
        self.send(self.mr_rule(), self.ticket("H2", "2019-11-30"))
        self.assertEqual([item[1] for item in self.fake.submitted], ["13:4", "12:3"])
        self.assertEqual(self.pool.asked, [])  # MR.ERP 由服务器写：不问哪台电脑够得到

    def test_years_without_fiscal_periods_keep_the_fixed_account_set(self):
        env.reset(M1=[mr_row("12:3", "TEST2019"), mr_row("13:4", "TEST2020")])
        frappe.hooks = dict(HOOKS)
        frappe.db.tables["Cowork ERP Connection"]["M1"].update(adapter="mrerp", record_revision=1)
        self.company = env.make("M1", "12:3")["id"]
        env.fresh_request()
        self.assertIsNone(tasks.books_of(self.company, "M1", "2020-05-01"))
        self.send(self.mr_rule(), self.ticket("H1", "2020-03-01"))
        self.assertEqual([item[1] for item in self.fake.submitted], ["12:3"])
        self.assertEqual(self.fake.failures, [])

    def test_the_company_master_gets_the_head_office_tax_id_only_when_empty_and_valid(self):
        found = service.detail(self.company)
        self.assertEqual(found["company"]["tax_id"], TAX)
        self.assertEqual([item["period_start"] for item in found["account_sets"]], ["2020-01-01", "2019-01-01"])
        self.assertEqual(found["period_set"], None)  # 默认这个月（2026）没有覆盖的年度
        self.assertEqual(service.detail(self.company, "2020-02")["period_set"]["key"], "13:4")
        # 已有的税号不覆盖；读到的不是有效税号不补
        frappe.db.tables["Cowork Company"][self.company]["tax_id"] = "0105548064214"
        env.fresh_request()
        self.assertEqual(service.detail(self.company)["company"]["tax_id"], "0105548064214")
        env.reset(M1=[mr_row("12:3", "TEST2019", tax="8888888888888")])
        other = env.make("M1", "12:3")["id"]
        env.fresh_request()
        self.assertEqual(service.detail(other)["company"]["tax_id"], "")
        self.assertEqual(frappe.db.tables["Cowork Company"][other]["identity"], "mrerp:M1:001")  # 身份不变

    def test_old_mrerp_tasks_get_their_company_from_the_patch(self):
        frappe.db.tables[RULE] = {
            "R1": env.Row(name="R1", connection="M1", account_set_key="12:3", rule_owner="a@example.com", company=""),
            "R2": env.Row(name="R2", connection="M1", account_set_key="99:9", rule_owner="a@example.com", company="")}
        frappe.db.has_column = lambda doctype, column: True
        frappe.db.sql = lambda query, values=None, as_dict=False: [
            env.Row(name=item["name"], connection=item["connection"], account_set_key=item["account_set_key"],
                    rule_owner=item["rule_owner"]) for item in frappe.db.tables[RULE].values()
            if not item.get("company") and "'mrerp'" in query]
        patch = _load("mrerp_task_patch", APP / "patches/v0_0_24_mrerp_task_company.py", {})
        patch.execute()
        rules = frappe.db.tables[RULE]
        self.assertEqual((rules["R1"]["company"], rules["R1"].get("company_branch")), (self.company, ""))
        self.assertEqual(rules["R2"]["company"], "")
        listed = (APP / "patches.txt").read_text(encoding="utf-8")
        self.assertGreater(listed.index("v0_0_24_mrerp_task_company"), listed.index("v0_0_23_folder_task_company"))

if __name__ == "__main__":
    unittest.main()
