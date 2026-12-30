"""CC 桌面版多台电脑第 3 批（ADR-021，方案 2.5、2.6、2.10、第 5 节第 4–8 条）：写账分派、领取 v2、锁口径 v2、准备证据 v2、
池的状态。

- 纯函数：分派规则 `companion.route_contracts`（排头、谁的活谁的电脑做——10-16 取代三档顺序与 120 秒换手、按账套黏住、
  载荷版本、`attended`），
  位置替换 `push.express.wire_location`，锁口径 `push.native.contracts.writer_identities`（v1 / v2、公司锁），
  本单用到的主档行 `push.express.referenced`，领取报文的可选键 `companion.queue_contracts`；
- 编排：`companion.transport.lease` v2（每份账套只在这台能写的单里看排头、等锁 / 要更新就跳过看下一份、确定失效才隔离、
  每台同时一件、下发副本换成这台的写法、账本里冻结的载荷不变、电脑行最后记 ``index_pending``）与回执后的两件事；
  `companion.pool.state`（按人）；推送账本的确认 / 领取判据（`push.native.service`，按录入人 / 读文件夹的电脑）。

不连库、不依赖 Frappe：纯函数直接导入，编排模块在替身模块上加载（`unittest.mock`）。真实 Site 上的加锁、并发、HTTP 链与
真机在第 7 批联调。
"""
from pathlib import Path
import ast
import importlib.util
import json
import re
import pathlib
import sys
import types
import unittest
from datetime import datetime, timedelta
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_cowork/pearnly_cowork"
sys.path.insert(0, str(ROOT / "apps/pearnly_cowork"))
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.cc_desktop.wire import queue_contracts, route_contracts as rc  # noqa: E402
from pearnly_core.cc_desktop.wire.route_contracts import Account, Job, Peer  # noqa: E402
from pearnly_core.express_rules.push import wire_location  # noqa: E402
from pearnly_core.express_rules.push.referenced import used_masters  # noqa: E402
from pearnly_cowork.push.native.contracts import (  # noqa: E402
    LOCK_SCHEME, PushLedgerError, ReservationContext, digest, frozen_values, writer_identities)

NOW = datetime(2026, 10, 16, 3, 0, 0)
A, B, C = "CCD-A", "CCD-B", "CCD-C"
ME, OTHER = "me@example.com", "other@example.com"


def job(actor=ME, version=1, key="k1", name="CWP-1", route_device=""):
    return Job(name, key, actor, version, route_device)


MINE, THEIRS = frozenset({ME}), frozenset({OTHER})


# ── 分派规则（纯函数）──────────────────────────────────────────────────────────


class Routing(unittest.TestCase):
    """用户 10-16「谁的活谁的电脑做」（ADR-021 第 50–55 条）：只由录入人自己登录过 CC 的电脑写，定时任务只由读文件夹的
    那台写；同事的电脑等多久都不领，没有档位、没有 120 秒换手。"""

    def test_only_the_entry_users_own_computers_write_never_a_colleagues_however_long_it_waits(self):
        peers = {A: Peer(users=MINE, online=True), B: Peer(users=THEIRS, online=True), C: Peer(users=MINE)}
        reach = [A, B, C]
        self.assertEqual(rc.decide(A, job(), reach, peers, Account(), NOW), (True, rc.OWN, ""))
        self.assertEqual(rc.decide(B, job(), reach, peers, Account(), NOW).reason, rc.NOT_MINE)
        # 他自己的另一台电脑也写（他有几台就几台都算他的）
        self.assertEqual(rc.decide(C, job(), reach, peers, Account(), NOW), (True, rc.OWN, ""))
        # 他的电脑都关着：同事在线也不接；排多久都一样（没有排队时刻，判据里根本没有时间）
        peers = {A: Peer(users=MINE), B: Peer(users=THEIRS, online=True)}
        self.assertEqual(rc.decide(B, job(), [A, B], peers, Account(), NOW + timedelta(days=3)).reason, rc.NOT_MINE)
        self.assertFalse(hasattr(rc, "HANDOFF_SECONDS") or hasattr(rc, "tier") or hasattr(rc, "queued"))

    def test_routing_follows_who_signed_in_on_the_computer_not_who_registered_it(self):
        # D7：归属按在这台电脑上登录过 CC 的人；登记人只管权限，根本不进分派。共用的一台电脑：每个登录过的人都算
        peers = {A: Peer(users=frozenset({OTHER}), online=True), B: Peer(users=frozenset({ME, OTHER}), online=True)}
        self.assertTrue(rc.decide(B, job(), [A, B], peers, Account(), NOW).take)
        self.assertTrue(rc.decide(B, job(actor=OTHER), [A, B], peers, Account(), NOW).take)
        self.assertFalse(rc.decide(A, job(), [A, B], peers, Account(), NOW).take)

    def test_a_computer_nobody_signed_in_on_writes_everyones_work_during_the_transition(self):
        # 第 50 条过渡口径：补丁建的旧电脑、1.6 及更早、只认过电脑还没打开过对话页的，照旧谁的单都写（不弹框）
        peers = {A: Peer(online=True)}
        self.assertEqual(rc.decide(A, job(), [A], peers, Account(), NOW), (True, rc.OWN, ""))
        self.assertEqual(rc.decide(A, job(actor=OTHER), [A], peers, Account(), NOW), (True, rc.OWN, ""))
        self.assertTrue(rc.owns(A, Peer(), ME) and not rc.owns(A, Peer(users=THEIRS), ME))

    def test_a_scheduled_task_is_written_only_by_the_computer_that_reads_its_folder(self):
        peers = {A: Peer(users=MINE, online=True), B: Peer(users=THEIRS, online=True), C: Peer(online=True)}
        scheduled = job(route_device=B)
        self.assertEqual(rc.decide(B, scheduled, [A, B, C], peers, Account(), NOW), (True, rc.READER, ""))
        # 负责人自己的电脑、没有登录记录的电脑都不接
        self.assertEqual(rc.decide(A, scheduled, [A, B, C], peers, Account(), NOW).reason, rc.NOT_MINE)
        self.assertEqual(rc.decide(C, scheduled, [A, B, C], peers, Account(), NOW).reason, rc.NOT_MINE)
        # 读文件夹的那台够不到这份账套：谁都不写（确认那一步就按「没有能写的电脑」拒，`has_writer`）
        self.assertEqual(rc.decide(B, scheduled, [A, C], peers, Account(), NOW).reason, rc.UNREACHABLE)

    def test_only_a_computer_that_reaches_the_account_set_may_take_it(self):
        peers = {A: Peer(users=MINE, online=True), B: Peer(users=MINE, online=True)}
        self.assertEqual(rc.decide(B, job(), [A], peers, Account(), NOW).reason, rc.UNREACHABLE)
        # 没装 Express、只读文件夹的成员：没有可达行，永远领不到写入
        self.assertFalse(rc.decide(B, job(), [], peers, Account(), NOW).take)

    def test_payload_version_is_judged_among_the_entry_users_own_computers_only(self):
        peers = {A: Peer(users=MINE, online=True, payload_version=1), C: Peer(users=MINE, payload_version=3),
                 B: Peer(users=THEIRS, online=True, payload_version=3)}
        # 他自己的另一台（关着）支持：等它开机，不隔离
        self.assertEqual(rc.decide(A, job(version=2), [A, B, C], peers, Account(), NOW).reason, rc.VERSION)
        self.assertEqual(rc.decide(C, job(version=2), [A, B, C], peers, Account(), NOW), (True, rc.OWN, ""))
        # 他的电脑没有一台支持：等不来（同事的新版不算），界面「需更新」、领取时转人工
        peers[C] = peers[C]._replace(payload_version=1)
        self.assertEqual(rc.decide(A, job(version=2), [A, B, C], peers, Account(), NOW).reason, rc.NEEDS_UPDATE)
        self.assertTrue(rc.needs_update(2, [A, C], peers))
        # 没报过最高版本的旧版不拦（与今天预检同一口径）
        self.assertTrue(rc.supports(Peer(), 3))
        self.assertFalse(rc.needs_update(2, [], peers))

    def test_an_account_set_whose_master_index_is_pending_sticks_to_its_writer(self):
        account = Account(uid="c8d5876c:42")
        peers = {A: Peer(users=MINE, online=True, index_pending=frozenset()),
                 B: Peer(users=MINE, online=True, index_pending=frozenset({"c8d5876c:42"}))}
        self.assertEqual(rc.decide(B, job(), [A, B], peers, account, NOW), (True, rc.STICKY, ""))
        self.assertEqual(rc.decide(A, job(), [A, B], peers, account, NOW).reason, rc.STUCK)
        # 那台离线：解除，回到他自己的电脑写
        peers[B] = peers[B]._replace(online=False)
        self.assertEqual(rc.decide(A, job(), [A, B], peers, account, NOW), (True, rc.OWN, ""))
        # 黏住的那台自己要更高的载荷版本：等，不让给别人写坏顺序
        peers[B] = Peer(users=MINE, online=True, payload_version=1, index_pending=frozenset({"c8d5876c:42"}))
        self.assertEqual(rc.decide(B, job(version=2), [A, B], peers, account, NOW).reason, rc.VERSION)

    def test_a_colleagues_computer_holding_the_account_set_only_blocks_it_never_takes_the_job(self):
        account = Account(uid="u:1")
        peers = {A: Peer(users=MINE, online=True, index_pending=frozenset()),
                 B: Peer(users=THEIRS, online=True, index_pending=frozenset({"u:1"}))}
        self.assertEqual(rc.decide(A, job(), [A, B], peers, account, NOW).reason, rc.STUCK)
        self.assertEqual(rc.decide(B, job(), [A, B], peers, account, NOW).reason, rc.NOT_MINE)

    def test_old_desktops_stick_by_their_last_write_for_two_minutes(self):
        peers = {A: Peer(users=MINE, online=True), B: Peer(users=MINE, online=True)}  # 旧版：不报 index_pending
        recent = Account(uid="u", last_writer=B, last_written_at=NOW - timedelta(seconds=60))
        self.assertEqual(rc.sticky_holder(recent, [A, B], peers, NOW), B)
        self.assertFalse(rc.decide(A, job(), [A, B], peers, recent, NOW).take)
        old = recent._replace(last_written_at=NOW - timedelta(seconds=rc.STICKY_SECONDS))
        self.assertEqual(rc.sticky_holder(old, [A, B], peers, NOW), "")
        # 新版报了 index_pending（空的）：以它为准，不再按「最近写过」近似
        peers[B] = peers[B]._replace(index_pending=frozenset())
        self.assertEqual(rc.sticky_holder(recent, [A, B], peers, NOW), "")

    def test_only_each_account_sets_queue_head_is_considered(self):
        rows = [{"name": "1", "account_key": "s1"}, {"name": "2", "account_key": "s1"},
                {"name": "3", "account_key": "s2"}, {"name": "4", "account_key": "s1"}, {"name": "5", "account_key": ""}]
        self.assertEqual([row["name"] for row in rc.heads(rows)], ["1", "3"])
        self.assertEqual(len(rc.heads([{"account_key": str(i)} for i in range(80)])), rc.MAX_HEADS)

    def test_attended_only_for_the_entry_users_own_computer_and_never_for_a_scheduled_task(self):
        # 第 55 条：询问框只看服务端的 attended，不再看常驻
        self.assertTrue(rc.attended(job(), Peer(users=MINE)))
        self.assertFalse(rc.attended(job(route_device=A), Peer(users=MINE)))
        self.assertFalse(rc.attended(job(), Peer()))   # 没有登录记录的电脑：替谁写都不弹框
        self.assertFalse(hasattr(Peer(), "always_on") or hasattr(Job("n", "k", ME), "queued_at"))


# ── 下发副本的位置、锁口径、本单用到的主档 ─────────────────────────────────────────────


class StandIn(unittest.TestCase):
    """替写的共用判据（用户 11-17 定稿「公司里只要有一台开着 CC、够得到那本账套、登录人有权限的电脑，任何成员提交的单就能写」，
    `route_contracts.decide` 的 ``stand_in`` / `pick_user`）：两产品同一条。"""

    def test_a_colleagues_online_computer_writes_only_while_the_submitter_has_none_online(self):
        peers = {A: Peer(users=MINE, online=False), B: Peer(users=THEIRS, online=True)}
        reach = [A, B]
        # 我的 A 关着：B 来领、上面有能替写的人 → 替我写（route stand_in）
        self.assertEqual(rc.decide(B, job(), reach, peers, Account(), NOW, stand_in=OTHER), (True, rc.STAND_IN, ""))
        # B 上没有能替写的人：不领
        self.assertEqual(rc.decide(B, job(), reach, peers, Account(), NOW), (False, "", rc.NOT_MINE))
        # 我的 A 在线：由 A 写，B 不替
        peers[A] = peers[A]._replace(online=True)
        self.assertEqual(rc.decide(B, job(), reach, peers, Account(), NOW, stand_in=OTHER), (False, "", rc.NOT_MINE))
        self.assertEqual(rc.decide(A, job(), reach, peers, Account(), NOW), (True, rc.OWN, ""))
        # 定时任务只归读文件夹的那台，不替
        self.assertEqual(rc.decide(B, job(route_device=C), [A, B, C], peers, Account(), NOW, stand_in=OTHER)[0], False)

    def test_the_one_who_stands_in_is_the_inviter_first_then_by_name_among_people_who_may(self):
        users = {"zed@x.com", "ann@x.com", "bob@x.com"}
        self.assertEqual(rc.pick_user(users, lambda user: True), "ann@x.com")
        self.assertEqual(rc.pick_user(users, lambda user: True, inviter="zed@x.com"), "zed@x.com")
        self.assertEqual(rc.pick_user(users, lambda user: user != "ann@x.com"), "bob@x.com")
        self.assertEqual(rc.pick_user(users, lambda user: False), "")
        self.assertEqual(rc.pick_user(set(), lambda user: True), "")


class WriterRuleShared(unittest.TestCase):
    """旧件闸与「状态 → 显示」（两产品同一份，主会话 11-17）。"""

    def test_only_jobs_queued_after_the_switch_may_be_written_by_someone_else(self):
        since = "2026-11-18T00:00:00Z"
        self.assertTrue(rc.stand_in_open(datetime(2026, 11, 18, 1, 0), since))   # 库里存 UTC、不带时区
        self.assertTrue(rc.stand_in_open("2026-11-18 00:00:00", since))
        self.assertFalse(rc.stand_in_open(datetime(2026, 11, 17, 23, 59), since))
        self.assertTrue(rc.stand_in_open(datetime(2026, 11, 18, 1, 0), None))    # 没配（新开户站点）：全部件都能替
        self.assertTrue(rc.stand_in_open(None, ""))
        self.assertFalse(rc.stand_in_open(None, since))
        self.assertFalse(rc.stand_in_open(datetime(2026, 11, 18, 1, 0), "not a time"))  # 配了却读不出：宁可不替
        self.assertEqual((rc.db_time(None), rc.db_time(since), rc.db_time("x")),
                         ("1970-01-01 00:00:00.000000", "2026-11-18 00:00:00.000000", "9999-12-31 23:59:59.999999"))
        # 同一秒里：早于切换时刻的件不进排头（与领单复核同一精度）
        self.assertLess("2026-11-18 00:00:00.041874", rc.db_time("2026-11-18T00:00:00.5+00:00"))
        self.assertFalse(rc.stand_in_open("2026-11-18 00:00:00.041874", "2026-11-18T00:00:00.5+00:00"))

    def test_the_state_to_text_table(self):
        status = lambda **kw: rc.writer_status(**{"online": False, "writers_known": False, "computers": False, **kw})
        self.assertEqual(status(online=True, writers_known=True, computers=True), rc.WRITER_CONNECTED)
        self.assertEqual(status(writers_known=True, computers=True), rc.WRITER_OFFLINE)
        self.assertEqual(status(computers=True), rc.WRITER_NO_WRITER)
        self.assertEqual(status(), rc.WRITER_MISSING)
        self.assertEqual(status(writers_known=True, computers=True, needs_update=True), rc.WRITER_NEEDS_UPDATE)


class Location(unittest.TestCase):
    FROZEN = {"account_set": r"\\srv\s\X\BOOK", "account_dir": r"\\srv\s\X\BOOK", "account_root": r"\\srv\s\X",
              "account_company": "ABC", "account_set_row": 3, "lines": [{"acc": "1100"}]}

    def test_the_copy_carries_this_computers_spelling_and_the_folder_id(self):
        sent = wire_location.localize(self.FROZEN, path=r"Z:\X\BOOK", root=r"Z:\X", row=7, uid="vol:9")
        self.assertEqual({key: sent[key] for key in wire_location.LOCATION_KEYS},
                         {"account_set": r"Z:\X\BOOK", "account_dir": r"Z:\X\BOOK", "account_root": r"Z:\X",
                          "account_set_row": 7})
        self.assertEqual((sent["account_uid"], sent["account_company"]), ("vol:9", "ABC"))
        self.assertEqual(self.FROZEN["account_set"], r"\\srv\s\X\BOOK")  # 账本里冻结的一字不动
        sent["lines"][0]["acc"] = "9"
        self.assertEqual(self.FROZEN["lines"][0]["acc"], "1100")

    def test_no_spelling_no_change_and_no_folder_id_no_key(self):
        self.assertEqual(wire_location.localize(self.FROZEN, path=""), self.FROZEN)
        self.assertNotIn("account_uid", wire_location.localize(self.FROZEN, path=r"S:\X\BOOK", root=r"S:\X"))
        self.assertEqual(wire_location.localize(self.FROZEN, path=r"S:\X\BOOK", row="x")["account_set_row"], 0)


class LockScheme(unittest.TestCase):
    def setUp(self):
        self.context = ReservationContext("actor", "WS", "", "history", 1, "CONN", r"\\srv\s\x\book",
                                          connection_revision=1)
        self.v1 = {"endpoint_id": "CONN", "account_set": r"\\srv\s\x\book", "root_key": r"\\srv\s\x",
                   "binding_generation": 0, "adapter": "express"}

    def test_v2_takes_no_connection_lock_and_the_same_account_lock_as_v1(self):
        old = dict(writer_identities(self.context, self.v1))
        new = dict(writer_identities(self.context, {**self.v1, "lock_scheme": LOCK_SCHEME}))
        self.assertEqual(sorted(old.values()), ["account", "endpoint"])
        self.assertEqual(list(new.values()), ["account"])  # D6：不再锁整条连接
        account = next(name for name, kind in old.items() if kind == "account")
        self.assertIn(account, new)  # 与部署前在途的旧记录取同一把（规范根 + 规范键，公式不变）
        self.assertEqual(account, digest(["account", "WS", r"\\srv\s\x", r"\\srv\s\x\book"]))

    def test_a_content_key_adds_the_company_lock_shared_by_copies(self):
        target = {**self.v1, "lock_scheme": LOCK_SCHEME, "company_key": "0105559000001|00000|2026-01-01"}
        mine = dict(writer_identities(self.context, target))
        self.assertEqual(sorted(mine.values()), ["account", "company"])
        # 同公司同期的另一份拷贝（另一份登记、另一条连接）：账套锁不同，公司锁相同
        copy = ReservationContext("actor", "WS", "", "h2", 1, "CONN-2", r"\\acc-02\c$\exp\book", connection_revision=1)
        theirs = dict(writer_identities(copy, {**target, "endpoint_id": "CONN-2", "root_key": r"\\acc-02\c$\exp"}))
        self.assertEqual({k for k, v in mine.items() if v == "company"}, {k for k, v in theirs.items() if v == "company"})
        self.assertFalse({k for k, v in mine.items() if v == "account"} & set(theirs))

    def test_the_scheme_is_frozen_with_the_record_and_only_for_express(self):
        values = frozen_values(self.context, {**self.v1, "lock_scheme": LOCK_SCHEME, "company_key": ""}, {},
                               "prepared", "", [])
        self.assertEqual(json.loads(values["target_json"])["lock_scheme"], LOCK_SCHEME)
        for bad in ({"lock_scheme": 3}, {"lock_scheme": LOCK_SCHEME, "adapter": "mrerp"}, {"company_key": 5}):
            with self.subTest(bad=bad), self.assertRaises(PushLedgerError):
                frozen_values(self.context, {**self.v1, **bad}, {}, "prepared", "", [])


class Referenced(unittest.TestCase):
    MASTERS = {
        "reported_accounts": [{"code": "1100", "name": "Cash"}, {"code": "5300", "name": "Exp"},
                              {"code": "9999", "name": "Unused"}],
        "reported_suppliers": [{"code": "S1", "name": "Kaew", "tax_id": "0105599210021"},
                               {"code": "S2", "name": "Other", "tax_id": "0105599999999"}],
        "reported_customers": [{"code": "C1", "name": "Buyer"}],
        "reported_products": [{"code": "P1", "name": "Soap"}, {"code": "P2", "name": "Rice"}],
        "reported_departments": [{"code": "BKK", "name": "Bangkok"}, {"code": "CNX", "name": "Chiang Mai"}],
        "reported_stock_acc_groups": [{"acccod": "LJ", "fit": True}, {"acccod": "ST", "fit": True}],
        "catalog_fingerprint": {"stock_master_count": 4},
    }

    def test_only_the_rows_this_payload_uses(self):
        payload = {"lines": [{"acc": "1100"}, {"acc": "5300"}], "items_account": "5300", "stock_acccod": "LJ",
                   "supplier": {"code": "S1", "name": "Kaew"}, "depcod": "BKK",
                   "items": [{"code": "P1", "name": "x"}, {"name": " rice "}]}
        used = used_masters(payload, self.MASTERS)
        self.assertEqual([row["code"] for row in used["accounts"]], ["1100", "5300"])
        self.assertEqual([row["code"] for row in used["supplier"]], ["S1"])
        self.assertEqual([row["code"] for row in used["products"]], ["P1"])  # 没有代码的「rice」由写入端按名字找
        self.assertEqual([row["code"] for row in used["departments"]], ["BKK"])
        self.assertEqual([row["acccod"] for row in used["stock_acc_groups"]], ["LJ"])
        self.assertEqual(used["customer"], [])
        # 没用到的行变了：这一份不变（领取照常）；用到的变了：变（照旧转人工）
        changed = {**self.MASTERS, "reported_accounts": [*self.MASTERS["reported_accounts"][:2], {"code": "9999"}]}
        self.assertEqual(used_masters(payload, changed), used)
        renamed = {**self.MASTERS, "reported_accounts": [{"code": "1100", "name": "Petty"}]}
        self.assertNotEqual(used_masters(payload, renamed), used)

    def test_a_new_party_or_item_created_by_an_earlier_document_does_not_change_the_basis(self):
        # 12-14 G：同一张图拆出 3 张、同一新油站：第 1 张写成建出供应商后，其余领取时判「用到的变了」→「推送目标已变更」。
        # 要新建的对方 / 存货（没有代码）不取主档行：写入端按税号（名字）先找再建、复用第 1 张建的（CC 桌面版 12-04 起），
        # 所以后来出现同税号的档，这一份不变，其余照常领取；有代码的对方 / 存货照旧按代码核
        payload = {"supplier": {"code": "", "tax_id": "0105599210021", "name": "Kaew New", "supplier_new": True},
                   "items": [{"name": "Rice"}]}
        before = {**self.MASTERS, "reported_suppliers": self.MASTERS["reported_suppliers"][1:],
                  "reported_products": self.MASTERS["reported_products"][:1]}
        self.assertEqual(used_masters(payload, before), used_masters(payload, self.MASTERS))
        self.assertEqual(used_masters(payload, self.MASTERS)["supplier"], [])
        self.assertEqual(used_masters(payload, self.MASTERS)["products"], [])
        nameless = {"customer": {"code": "", "name": "BUYER"}, "direction": "sales"}
        self.assertEqual(used_masters(nameless, self.MASTERS)["customer"], [])
        coded = {"supplier": {"code": "S1"}}
        renamed = {**self.MASTERS, "reported_suppliers": [{"code": "S1", "name": "Kaew Renamed", "tax_id": "0105599210021"}]}
        self.assertNotEqual(used_masters(coded, renamed), used_masters(coded, self.MASTERS))

    COUNTS = {**MASTERS, "reported_stock_acc_groups": [{"acccod": "LJ", "stock_acc_name": "Stock", "fit": True, "used_by": 5}],
              "reported_warehouses": [{"code": "01", "name": "Main", "main": "1"}],
              "reported_customers": [{"code": "C1", "name": "Buyer", "tax_id": "0105500000001", "branch": "00000", "srv": "0"}],
              "reported_suppliers": [{"code": "S1", "name": "Kaew", "tax_id": "0105599210021", "branch": "00000", "srv": "0", "ivt": "0"}]}
    SALE = {"items": [{"name": "New", "loccod": "01"}], "stock_acccod": "LJ", "customer": {"code": "C1"}}
    BUY = {"items": [{"name": "New", "loccod": "01"}], "stock_acccod": "LJ", "supplier": {"code": "S1"}}

    def _after(self, key, **changes):
        """这一类主档的那一行改成 ``changes`` 之后的整份主档。"""
        return {**self.COUNTS, key: [{**self.COUNTS[key][0], **changes}]}

    def test_a_figure_counted_from_the_ledgers_own_documents_does_not_change_the_basis(self):
        """12-23 D-29：前一张单新建了一件库存品，科目组「N 个商品在用」加 1，后面要新建库存品的单领单时判「推送目标已变更」。逐栏：在用件数、
        仓库用没用过、对方的服务品税口径历史、供应商小票抵扣历史，变了都不停（理由见 `referenced.COUNTED`）；旧算法（``counted``）认得出。"""
        for payload, key, change in ((self.SALE, "reported_stock_acc_groups", {"used_by": 6}), (self.BUY, "reported_stock_acc_groups", {"used_by": 6}),
                                     (self.SALE, "reported_warehouses", {"used": "1"}), (self.BUY, "reported_warehouses", {"used": "1"}),
                                     (self.SALE, "reported_customers", {"srv": "1"}), (self.BUY, "reported_suppliers", {"srv": "12"}),
                                     (self.BUY, "reported_suppliers", {"ivt": "1"})):
            after = self._after(key, **change)
            self.assertEqual(used_masters(payload, after), used_masters(payload, self.COUNTS), change)
            self.assertNotEqual(used_masters(payload, after, counted=True), used_masters(payload, self.COUNTS, counted=True), change)

    def test_a_desktop_that_starts_reporting_item_units_does_not_stop_queued_documents(self):
        """D-44（12-23）：桌面版更新后目录里的物料多出单位几栏，正排着的单（含按旧算法记的指纹）照常领；物料改名照旧停。"""
        payload = {"items": [{"name": "Tea", "code": "P1"}]}
        before = {**self.COUNTS, "reported_products": [{"code": "P1", "name": "Tea", "kind": "stock"}]}
        after = {**before, "reported_products": [{**before["reported_products"][0], "unit": "ชน", "sale_unit": "พค", "sale_factor": "7",
                                                  "purchase_unit": "ลง", "purchase_factor": "12", "count_unit": "กล", "count_factor": "6"}]}
        for counted in (False, True):
            self.assertEqual(used_masters(payload, after, counted=counted), used_masters(payload, before, counted=counted))
        renamed = {**after, "reported_products": [{**after["reported_products"][0], "name": "Coffee"}]}
        self.assertNotEqual(used_masters(payload, renamed), used_masters(payload, before))

    def test_a_customer_whose_cash_sales_are_counted_does_not_stop_queued_documents(self):
        """独立审查 12-28（D-199）：桌面版更新后客户行多出现销张数、之后每录一张现销都会变，正排着的销售单（含旧指纹）照常领；改名照旧停。"""
        now = self._after("reported_customers", cash="3")
        for counted in (False, True):
            for after in (now, self._after("reported_customers", cash="4")):
                self.assertEqual(used_masters(self.SALE, after, counted=counted), used_masters(self.SALE, self.COUNTS, counted=counted))
        self.assertTrue(used_masters(self.SALE, now)["customer"])
        self.assertNotEqual(used_masters(self.SALE, self._after("reported_customers", cash="3", name="Other")), used_masters(self.SALE, self.COUNTS))

    def test_a_group_warehouse_or_party_that_really_changed_still_changes_the_basis(self):
        """真该停的照旧停：科目组不合格了 / 改名 / 没了，仓库改名 / 没了，对方改名 / 换税号 / 换分店 / 没了。（账套上报里没有单独的「税口径
        设置」一栏，``srv`` / ``ivt`` 都是历史；人选的口径冻结在载荷里。）"""
        for payload, key, change in ((self.SALE, "reported_stock_acc_groups", {"fit": False}),
                                     (self.BUY, "reported_stock_acc_groups", {"stock_acc_name": "Other"}),
                                     (self.SALE, "reported_warehouses", {"name": "Renamed"}),
                                     (self.SALE, "reported_customers", {"name": "Renamed"}),
                                     (self.SALE, "reported_customers", {"tax_id": "0105500000002"}),
                                     (self.BUY, "reported_suppliers", {"branch": "00001"})):
            self.assertNotEqual(used_masters(payload, self._after(key, **change)), used_masters(payload, self.COUNTS), change)
        for payload, key in ((self.SALE, "reported_stock_acc_groups"), (self.BUY, "reported_warehouses"),
                             (self.SALE, "reported_customers"), (self.BUY, "reported_suppliers")):
            self.assertNotEqual(used_masters(payload, {**self.COUNTS, key: []}), used_masters(payload, self.COUNTS), key)

    def test_only_cowork_compares_the_masters_when_a_computer_claims(self):
        """同类核对（12-23）：领单时比「本单用到的主档」的只有 Cowork 的推送账本一处；ERP 写账件的领取（`cc_desktop.jobs`，采购、销售、
        收款、出入库、盘点、收银日汇总都走它）没有这道核对。"""
        users = {str(path.relative_to(ROOT)) for path in (ROOT / "apps").rglob("*.py")
                 if "test" not in path.name and re.search(r"\bused_(?:facts|masters)\b", path.read_text(encoding="utf-8"))}
        self.assertEqual(users, {"apps/pearnly_core/pearnly_core/express_rules/push/referenced.py",
                                 "apps/pearnly_cowork/pearnly_cowork/connections/preparation.py",   # 只在说明里提到
                                 "apps/pearnly_cowork/pearnly_cowork/push/native/service.py"})

    def test_an_older_writer_still_watches_a_new_party_and_item(self):
        # 主会话 12-14：不能假设线上没有 CC 桌面版 1.12.27 以前的电脑（它们写新建对方前不先找）。旧版来领（watch_new）照旧按税号
        # （没有按名字）盯着、存货按名字盯着：同批第 1 张建出对方后，旧版领第 2 张照旧转人工，不建重复档。准备时两种算法指纹相同
        payload = {"supplier": {"code": "", "tax_id": "0105599210021", "name": "Kaew New", "supplier_new": True},
                   "items": [{"name": "Rice"}]}
        before = {**self.MASTERS, "reported_suppliers": self.MASTERS["reported_suppliers"][1:],
                  "reported_products": self.MASTERS["reported_products"][:1]}
        self.assertEqual(used_masters(payload, before, watch_new=True), used_masters(payload, before))
        after = used_masters(payload, self.MASTERS, watch_new=True)
        self.assertEqual(([row["code"] for row in after["supplier"]], [row["code"] for row in after["products"]]), (["S1"], ["P2"]))
        self.assertNotEqual(after, used_masters(payload, before, watch_new=True))
        nameless = {"customer": {"code": "", "name": "BUYER"}, "direction": "sales"}
        self.assertEqual([row["code"] for row in used_masters(nameless, self.MASTERS, watch_new=True)["customer"]], ["C1"])

    def test_the_lease_watches_new_masters_only_for_writers_older_than_the_reuse(self):
        # 领单时按来领那台的 CC 桌面版版本选算法（同自动推的旧版核对 `_automation_old_writer`）：1.12.27 起写入端复用已建的档
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/push/native/service.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        picked = [node for node in tree.body if (isinstance(node, ast.FunctionDef) and node.name == "_watch_new")
                  or (isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "REUSES_NEW_MASTERS_VERSION" for t in node.targets))]
        rules = types.SimpleNamespace(version_tuple=lambda value: tuple(int(p) for p in str(value).split(".")))
        space: dict = {}
        with mock.patch.dict(sys.modules, {"pearnly_cowork.push.automation": types.SimpleNamespace(rules=rules),
                                           "pearnly_cowork.push.automation.rules": rules}):
            exec(compile(ast.Module(body=picked, type_ignores=[]), "service.py", "exec"), space)
            watch = space["_watch_new"]
            for version, expected in (("1.12.26", True), ("1.12.9", True), ("", True), (None, True), ("1.12.27", False),
                                      ("1.12.28", False), ("1.13.0", False)):
                self.assertIs(watch(types.SimpleNamespace(version=version)), expected, version)
        self.assertIn("used_facts(payload, facts, watch_new=watch, masters_unread=unread)", source)
        self.assertIn("mode='lease', payload=payload, adapter=adapter", source)

    def test_pos_receipt_accounts_and_bad_inputs(self):
        payload = {"pos": {"transfers": [{"acc": "9999", "amount": "10"}]}}
        self.assertEqual([row["code"] for row in used_masters(payload, self.MASTERS)["accounts"]], ["9999"])
        self.assertEqual(used_masters(None, None)["accounts"], [])


class WireKeys(unittest.TestCase):
    def test_lease_request_takes_index_pending_only_when_well_formed(self):
        self.assertEqual(queue_contracts.lease_request({}), {"max": 10, "agent_id": None})
        self.assertEqual(queue_contracts.lease_request({"index_pending": ["b", "a", "a"]})["index_pending"], ["a", "b"])
        self.assertEqual(queue_contracts.lease_request({"index_pending": []})["index_pending"], [])
        for bad in ("a", [1], [""], ["x" * 201], ["a"] * (queue_contracts.MAX_INDEX_PENDING + 1)):
            self.assertNotIn("index_pending", queue_contracts.lease_request({"index_pending": bad}), bad)

    def test_jobs_keep_four_keys_and_may_add_attended(self):
        log_id = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
        record = {"history": "H1", "invoice_no": "INV", "frozen_payload": {"a": 1}}
        plain = queue_contracts.job(log_id, record)
        self.assertEqual(set(plain), {"log_id", "history_id", "invoice_no", "payload"})
        marked = queue_contracts.job(log_id, record, False)
        self.assertIs(marked["attended"], False)
        reply = queue_contracts.lease_response([plain, marked])
        self.assertEqual([set(row) - set(plain) for row in reply["jobs"]], [set(), {"attended"}])
        for bad in ({**plain, "extra": 1}, {key: plain[key] for key in ("log_id", "payload")}):
            with self.assertRaises(queue_contracts.QueueContractError):
                queue_contracts.lease_response([bad])
        with self.assertRaises(queue_contracts.QueueContractError):
            queue_contracts.job(log_id, record, "yes")


class PureModules(unittest.TestCase):
    def test_the_new_contracts_import_no_framework(self):
        for path in (Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/cc_desktop/wire/route_contracts.py", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/push/wire_location.py",
                     Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/push/referenced.py", APP / "push/native/contracts.py",
                     Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/cc_desktop/wire/queue_contracts.py"):
            tree = ast.parse(path.read_text())
            names = {alias.name.split(".")[0] for node in ast.walk(tree)
                     if isinstance(node, (ast.Import, ast.ImportFrom))
                     for alias in (node.names if isinstance(node, ast.Import) else [types.SimpleNamespace(
                         name=node.module or "")])}
            self.assertFalse(names & {"frappe", "pymysql"}, path.name)


# ── 编排：领取 v2（替身模块上加载真 `companion/transport.py`）──────────────────────────────


class Record(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


def _row(name, key, *, actor=ME, created=0, version=1, route_device=None):
    return Record(name=name, account_key=key, actor=actor, entered_by=actor, created_at=NOW + timedelta(seconds=created),
                  route_device=route_device, payload_version=version)


class _Rejected(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class _Unavailable(Exception):
    pass


class _Permission(Exception):
    pass


def _load(name, path, modules):
    with mock.patch.dict(sys.modules, modules):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class Transport(unittest.TestCase):
    """一台电脑来领：每份账套只看排头、跳过不归它的、等锁的看下一份、确定失效才隔离、每台一件、副本换成它的写法。"""

    def setUp(self):
        self.calls = []
        self.pending = []
        self.busy = False
        self.reach = {"s1": Record(account_key="s1", path=r"Z:\X\S1", root=r"Z:\X", registry_row=2),
                      "s2": Record(account_key="s2", path=r"Z:\X\S2", root=r"Z:\X", registry_row=5)}
        self.reachers = {"s1": [A, B], "s2": [A, B]}
        self.peers = {A: {"users": {ME}, "online": True}, B: {"users": {OTHER}, "online": True}}
        self.outcome = {}
        self.registrations = {"s1": {"uid": "vol:1"}, "s2": {"uid": "vol:2"}}
        self.locks_taken = set()
        # 丢在电脑手里的单（ADR-021 11-02 修订）：这台电脑领过、还「领取中」或过期成结果不明的；过期了的别人的；还在场的电脑
        self.mine, self.expired, self.present, self.records = [], [], set(), {}
        self.redeliverable = True
        self.version = "1.8.0"
        self.queries = []
        self.scopes = []
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.PermissionError = _Permission
        frappe.ValidationError = _Unavailable
        frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
        frappe.throw = lambda message, exc=Exception: (_ for _ in ()).throw(exc(message))
        frappe.parse_json = json.loads
        frappe.log_error = lambda *args, **kwargs: None  # 回执后补一句推送结论（push_followup）失败只记日志
        frappe.db = types.SimpleNamespace(savepoint=lambda name: None, rollback=lambda **kw: None, sql=self.sql,
                                          get_value=lambda doctype, name, field, as_dict=False: types.SimpleNamespace(
                                              device_owner="owner@example.com", companion_version=self.version))
        frappe.conf = {}  # 没配替写的切换时刻（`route_contracts.WRITER_RULE_SINCE`）：谁的件都不替写
        frappe.get_doc = lambda doctype, name, for_update=False: Record(
            name=name, connection="CONN", workspace="WS", client="", branch="legacy", binding_generation=0,
            actor=ME, history="H-" + name, history_version=1, account_key=self.key_of(name), connection_revision=1,
            **self.records.get(name, {}))
        ledger = types.SimpleNamespace(
            RECORD="Cowork Push Record", DispatchRejected=_Rejected, LeaseUnavailable=_Unavailable,
            now_utc=lambda value=None: NOW, lease=self.lease, quarantine_pending=self.quarantine,
            lock_busy=lambda name, context: name in self.locks_taken,
            first_book=lambda connection, device: lambda task: getattr(self, "first", ""),
            refuse_redelivery=lambda name: self.calls.append(("refuse", name)),
            UNKNOWN_REASON="ERP_CONFIRMED_PUSH_RESULT_UNKNOWN",
            redeliverable=lambda row, device: self.redeliverable and row.written_by_device == device,
            extend=lambda name, *, context, adapter, now=None: self.calls.append(("extend", name)),
            recover_expired=lambda name, *, context, adapter, now=None, lost=False: self.calls.append(
                ("recover", name, lost)),
            trusted_adapter_context=lambda connection, owner, generation, **kw: types.SimpleNamespace(
                connection=connection, owner=owner, **kw))
        credentials = types.SimpleNamespace(
            revalidate=lambda context: context, device_of=lambda name: {"KEY-A": A}.get(name),
            pool_peers=lambda connection, now=None: {name: dict(peer) for name, peer in self.peers.items()})
        # 排头按这台电脑上登录过 CC 的人取（`devices.signed_in_of`，与 `pool_peers` 的 users 同一来源）
        devices = types.SimpleNamespace(DOCTYPE="Cowork CC Desktop Device",
                                        signed_in_of=lambda device: frozenset(self.peers.get(device, {}).get("users") or ()),
                                        links=lambda names: {},
                                        member=lambda *a, **k: types.SimpleNamespace(selected=""),
                                        note_index_pending=lambda device, uids: self.calls.append(("index", device, uids)))
        # 领取时连接行锁着：每份账套的可达与登记一次批量取回，不逐份查（第 3 批审查）
        # 替写（用户 11-17 定稿）：``self.stand_in_ok`` 里的人此刻能用这条连接（默认没有：不替）
        self.stand_in_ok = set()
        pool = types.SimpleNamespace(
            stand_in_user=lambda doc, users, actor: next(
                (user for user in sorted(users or ()) if user != actor and user in self.stand_in_ok), ""),
            writable_reach=lambda connection, device: dict(self.reach) if device == A else {},
            reachers_of=lambda connection, keys, writable=False: (
                self.queries.append("reachers_of") or {key: list(self.reachers.get(key, [])) for key in keys}),
            registrations_of=lambda connection, keys: (
                self.queries.append("registrations_of") or {key: self.registrations[key] for key in keys
                                                             if key in self.registrations}))
        delivery_store = types.SimpleNamespace(owner=lambda credential: "companion:owner",
                                               create=lambda credential, claim: Record(
                                                   name="1b4e28ba-2fa1-11d2-883f-0016d3cca427"))
        stub = types.SimpleNamespace
        heads = _load("pearnly_cowork.companion.queue_heads", APP / "companion/queue_heads.py",
                      {"frappe": frappe, "pearnly_core.cc_desktop.wire.route_contracts": rc})
        modules = {
            "frappe": frappe,
            "pearnly_cowork.companion.queue_heads": heads,
            "pearnly_cowork.connections.pool": pool,
            "pearnly_cowork.connections.refresh": stub(lease=lambda *a, **k: None),
            "pearnly_cowork.push.native.service": ledger,
            "pearnly_cowork.push.lifecycle": stub(error_code=lambda error: (str(error or "")[1:].split("]")[0]
                                                                            if str(error or "").startswith("[") else "")),
            "pearnly_cowork.companion.credentials": credentials,
            "pearnly_cowork.companion.delivery_store": delivery_store,
            "pearnly_cowork.companion.devices": devices,
            "pearnly_cowork.companion.receipt_auth": stub(),
            "pearnly_cowork.companion.request_service": stub(
                presence=lambda connection, device: {"seen": device in self.present}),
        }
        self.transport = _load("pearnly_cowork.companion._transport_under_test", APP / "companion/transport.py", modules)
        # 替写的切换时刻（`writer_rule.current`）：读这份替身的站点配置
        self.transport.writer_rule = types.SimpleNamespace(
            current=lambda: str(self.transport.frappe.conf.get(rc.WRITER_RULE_SINCE) or ""))
        self.credential = types.SimpleNamespace(connection="CONN", workspace="WS", client="", credential_id="KEY-A",
                                                token_generation=1, issuer=ME)

    def test_an_older_cc_that_stays_on_the_first_account_set_is_not_given_the_next_one(self):
        """D-252：1.12.49 换了账套仍录进第一本：不派，请人更新；会换的那一版、没换过的、直写的照派。"""
        operator = json.dumps({"entry_mode": "operator", "operator": {"batch": {"id": "T1"}}})
        for version, first, payload, given in (("1.12.49", "s2", operator, False), ("1.12.49", "s1", operator, True), ("1.12.49", "", operator, True),
                                               ("1.12.79", "s2", operator, True), ("1.12.78", "s2", operator, False), ("1.12.90", "s2", operator, False), ("1.12.80", "s2", operator, False), ("1.12.49", "s2", "{}", True)):
            with self.subTest(version=version, first=first, payload=payload):
                self.setUp()
                self.version, noted = version, []
                self.peers[A]["payload_version"] = {"1.12.78": 31, "1.12.79": 31, "1.12.80": None}.get(version, 26)   # 1.12.90 = 退回包：旧代码、更大的版本号；没报过载荷版本的照旧版算
                cache = types.SimpleNamespace(get=lambda key: None, set=lambda key, value, **how: noted.append((key.split(":")[1:], value)))
                self.first = first
                self.pending = [_row("CWP-1", "s1")]
                self.records = {"CWP-1": {"payload_json": payload}}
                book = self.transport.written_book
                with mock.patch.object(book.frappe, "cache", cache, create=True), mock.patch.object(book.frappe, "local", types.SimpleNamespace(site="s"), create=True):
                    jobs_out = self.run_lease()["jobs"]
                self.assertEqual(len(jobs_out), int(given))
                self.assertEqual(("quarantine", "CWP-1", "payload_version_outdated") in self.calls, not given)
                sent = (["pearnly_operator_sent_book", "T1", A, "s1"], r"Z:\X\S1")
                self.assertEqual([row for row in noted if "sent_book" in row[0][0]], [sent] if given and payload == operator else [])

    def test_the_same_document_goes_on_once_the_computer_is_updated(self):
        """D-252 重试闭环：旧版 CC 停下的那张，更新后点原来的【重试】（同一任务、同一张另起一条）：派给它、录进要写的那本。部署清空过缓存也一样。"""
        operator = json.dumps({"entry_mode": "operator", "operator": {"batch": {"id": "T1"}}})
        cache = types.SimpleNamespace(get=lambda key: None, set=lambda *a, **k: None)
        for version, name, given in (("1.12.49", "CWP-1", False), ("1.12.79", "CWP-2", True)):
            self.setUp()
            self.version, self.first = version, "s2"
            self.peers[A]["payload_version"] = 31
            self.pending = [_row(name, "s1")]
            self.records = {name: {"payload_json": operator}}
            book = self.transport.written_book
            with self.subTest(version=version), mock.patch.object(book.frappe, "cache", cache, create=True), \
                    mock.patch.object(book.frappe, "local", types.SimpleNamespace(site="s"), create=True):
                jobs_out = self.run_lease()["jobs"]
                self.assertEqual([job["payload"]["account_dir"] for job in jobs_out], [r"Z:\X\S1"] if given else [])
                self.assertEqual(("quarantine", name, "payload_version_outdated") in self.calls, not given)

    def test_a_lost_document_is_not_sent_again_to_an_older_cc_that_would_enter_it_into_the_first_account_set(self):
        """D-252 审查：部署前派给 1.12.49 的那张丢了，重发给它会录进第一本：不重发，问人。没换过的照重发。"""
        operator = json.dumps({"entry_mode": "operator", "operator": {"batch": {"id": "T1"}}})
        for version, first, again in (("1.12.49", "s2", False), ("1.12.49", "s1", True), ("1.12.90", "s2", False)):   # 1.12.90 = 退回包
            with self.subTest(version=version, first=first):
                self.setUp()
                self.version, self.first = version, first
                self.peers[A]["payload_version"] = 26
                self.mine = [Record(name="CWP-9", account_key="s1", owner_id="companion:owner")]
                self.records = {"CWP-9": dict(status="leased", written_by_device=A, write_route=rc.OWN, payload_json=operator, writer="", entered_by=ME, route_device="", created_at=0)}
                book = self.transport.written_book
                cache = types.SimpleNamespace(get=lambda key: None, set=lambda *a, **k: None)
                with mock.patch.object(book.frappe, "cache", cache, create=True), mock.patch.object(book.frappe, "local", types.SimpleNamespace(site="s"), create=True):
                    self.run_lease()
                self.assertEqual([call for call in self.calls if call[0] == "lease" and call[-1] == "redeliver"] != [], again)
                self.assertEqual(("refuse", "CWP-9") in self.calls, not again)

    def key_of(self, name):
        return next((row.account_key for row in [*self.pending, *self.mine] if row.name == name), "")

    def sql(self, query, values=(), as_dict=False):
        q = " ".join(query.split())
        if "r.written_by_device=%s AND (r.status='leased'" in q:
            self.queries.append("mine")
            return [Record(row) for row in self.mine]
        if "written_by_device=%s" in q:
            return [("CWP-BUSY",)] if self.busy else []
        if "MIN(r2.created_at)" in q:
            # 每份账套在这台能写的单里各取排头（真查询的语义在 `QueueHeadsQuery` 里用 SQLite 跑过）
            self.queries.append("heads")
            self.scopes.append({key: values[key] for key in ("everyone", "device", "anyone", "users", "since")})
            wanted, first = set(values["keys"]), {}
            for row in sorted(self.pending, key=lambda r: (r.created_at, r.name)):
                created = str(getattr(row, "created_at", "") or "")
                owned = (row.route_device == values["device"] if row.route_device
                         else values["anyone"] or row.entered_by in values["users"]
                         or bool(values.get("since")) and created >= values["since"])
                if row.account_key in wanted and owned:
                    first.setdefault(row.account_key, row)
            return sorted(first.values(), key=lambda r: (r.created_at, r.name))
        if "payload_json FROM" in q:
            return [Record(name=name, payload_json=json.dumps({"payload_version": 2})) for name in values[0]]
        if "status='leased' AND r.lease_expires_at<=%s" in q:
            return [Record(row) for row in self.expired]
        if "c.adapter='mrerp'" in q:
            # MR.ERP 代录开着（11-22 起）：没有 Express 单可领时再看派给这台的 MR.ERP 代录单（`mrerp_jobs.heads`）；这组只造 Express 单
            self.queries.append("mrerp_heads")
            return []
        raise AssertionError("unexpected query: " + q)

    def lease(self, name, *, context, adapter, now=None, redeliver=False, writer=""):
        self.calls.append(("lease", name, adapter.route, adapter.device) + (("redeliver",) if redeliver else ())
                          + ((("writer", writer),) if writer else ()))
        outcome = self.outcome.get(name, "leased")
        if outcome == "waiting":
            return {"leased": False, "reason": "waiting_lock", "record": {}}
        if isinstance(outcome, Exception):
            raise outcome
        payload = {"account_set": "\\\\srv\\s\\x\\" + name, "account_dir": "\\\\srv\\s\\x\\" + name,
                   "account_root": r"\\srv\s\x", "account_set_row": 1, **getattr(self, "extra", {})}
        self.frozen = payload
        return {"leased": True, "record": {"name": name, "history": "H-" + name, "invoice_no": "INV",
                                           "frozen_payload": payload}, "fence": 1, "attempt_token": "t"}

    def quarantine(self, name, *, context, adapter, reason):
        self.calls.append(("quarantine", name, reason))

    def run_lease(self, body=None):
        return self.transport.lease(self.credential, body or {})

    def test_reported_operator_targets_reach_the_routing_peers_and_express_leases_as_before(self):
        # 代录目标分路（ADR-026 第 1 步）：池里报的 targets 带进派单的 Peer；旧版不报是 None；Express 的单照以前派
        self.peers[A]["targets"] = frozenset({"express"})
        peers = self.transport._peers("CONN", A, {}, NOW)
        self.assertEqual((peers[A].targets, peers[B].targets), (frozenset({"express"}), None))
        self.pending = [_row("CWP-1", "s1")]
        self.assertEqual(len(self.run_lease()["jobs"]), 1)
        self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], ["CWP-1"])

    def test_a_colleagues_head_does_not_block_my_work_in_the_same_account_set(self):
        # 用户 10-16：s1 最早的是同事录的、同事的电脑关着；A 只在它能写的单里取排头，照样写 s1 里 A 自己的单
        self.peers[B]["online"] = False
        self.pending = [_row("CWP-1", "s1", actor=OTHER), _row("CWP-2", "s1", created=1),
                        _row("CWP-3", "s2", created=2)]
        reply = self.run_lease()
        self.assertEqual([call[:3] for call in self.calls if call[0] == "lease"], [("lease", "CWP-2", rc.OWN)])
        self.assertEqual(self.scopes[-1], {"everyone": 0, "device": A, "anyone": 0, "users": (ME,), "since": ""})
        self.assertTrue(reply["jobs"][0]["attended"])

    def test_a_job_carries_the_conversation_it_was_pushed_from_only_for_a_computer_its_pusher_signed_in_to(self):
        # CC 桌面版 1.12.23 ⑨：领单每件可带推送来自的那段对话（push_followup.origin_session 按这台电脑登录过的人过滤）
        asked, pusher = [], [ME]
        followup = types.SimpleNamespace(origin_session=lambda product, record, users: asked.append(
            (product, record, tuple(users))) or ("sess-0001" if pusher[0] in users else ""))
        package = types.SimpleNamespace(push_followup=followup)
        self.pending = [_row("CWP-1", "s1")]
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant": package,
                                           "pearnly_core.assistant.push_followup": followup}):
            reply = self.run_lease()
        self.assertEqual(reply["jobs"][0]["session"], "sess-0001")
        self.assertEqual([(product, users) for product, _record, users in asked], [("cowork", (ME,))])
        pusher[0] = OTHER  # 这张是同事在他的对话里推的，同事没登录过这台
        self.pending = [_row("CWP-2", "s2", created=1)]
        with mock.patch.dict(sys.modules, {"pearnly_core.assistant": package,
                                           "pearnly_core.assistant.push_followup": followup}):
            reply = self.run_lease()
        self.assertNotIn("session", reply["jobs"][0])  # 推的人没登录过这台：不带

    def test_a_book_waiting_for_express_to_close_rests_while_other_books_are_handed_out(self):
        # 11-12：排头上次回报「Express 开着这本账套」不满 30 秒 → 这本先不派（以前放回即可再领，电脑连着领同一张、别的账套领不到）
        from pearnly_core.cc_desktop.wire import ack_rules
        self.pending = [_row("CWP-1", "s1"), _row("CWP-2", "s2", created=1)]
        self.records["CWP-1"] = {"status": "pending", "reason": ack_rules.EXPRESS_OPEN,
                                 "updated_at": NOW - timedelta(seconds=ack_rules.EXPRESS_OPEN_REST_SECONDS - 1)}
        self.assertEqual(len(self.run_lease()["jobs"]), 1)
        self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], ["CWP-2"])
        self.calls.clear()
        self.pending = [_row("CWP-1", "s1")]
        self.assertEqual(self.run_lease()["jobs"], [])               # 只剩它：这一轮不派
        self.records["CWP-1"]["updated_at"] = NOW - timedelta(seconds=ack_rules.EXPRESS_OPEN_REST_SECONDS)
        self.assertEqual(len(self.run_lease()["jobs"]), 1)           # 歇够了照常派
        self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], ["CWP-1"])

    def test_a_book_another_computer_is_writing_or_out_of_reach_rests_the_same_way(self):
        # 11-25 两台电脑实测：别的电脑锁着这本 / 暂时够不到，与 Express 开着同一套歇法（以前马上再派，约 1.5 秒一次）
        from pearnly_core.cc_desktop.wire import ack_rules
        for code in (ack_rules.WRITER_BUSY, ack_rules.UNREACHABLE):
            with self.subTest(code=code):
                self.calls.clear()
                self.pending = [_row("CWP-1", "s1")]
                self.records["CWP-1"] = {"status": "pending", "reason": code,
                                         "updated_at": NOW - timedelta(seconds=ack_rules.EXPRESS_OPEN_REST_SECONDS - 1)}
                self.assertEqual(self.run_lease()["jobs"], [])
                self.records["CWP-1"]["updated_at"] = NOW - timedelta(seconds=ack_rules.EXPRESS_OPEN_REST_SECONDS)
                self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], [])
                self.assertEqual(len(self.run_lease()["jobs"]), 1)
                self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], ["CWP-1"])

    def test_a_colleagues_job_is_written_here_while_his_own_computer_is_off(self):
        # 用户 11-17 定稿：这台上我能替同事写、同事自己够得到这本的电脑都关着 → 这台替他写（route stand_in，记下替写的我）；
        # 他自己的电脑在线 → 不替，等它写；单上的录入人不变（推送记录的 actor / entered_by 不改）
        self.stand_in_ok = {ME}
        self.reachers = {"s1": [A, B]}
        self.peers[B]["online"] = False
        self.pending = [_row("CWP-1", "s1", actor=OTHER)]
        # 旧件闸（主会话 11-17）：这件排在切换时刻（存量站点迁移时写上）之前 → 不替，照旧等他自己的电脑
        self.transport.frappe.conf = {rc.WRITER_RULE_SINCE: "2999-01-01T00:00:00Z"}
        self.assertEqual(self.run_lease()["jobs"], [])
        self.transport.frappe.conf = {}  # 没配（新开户站点）：全部件都能替
        self.calls.clear()
        self.assertEqual(len(self.run_lease()["jobs"]), 1)
        self.assertEqual([call for call in self.calls if call[0] == "lease"],
                         [("lease", "CWP-1", rc.STAND_IN, A, ("writer", ME))])
        self.assertEqual((self.scopes[-1]["anyone"], self.scopes[-1]["since"]), (0, "1970-01-01 00:00:00.000000"))
        self.calls.clear()
        self.peers[B]["online"] = True
        self.assertEqual(self.run_lease()["jobs"], [])

    def test_a_colleagues_job_is_never_taken_however_long_it_has_waited(self):
        self.pending = [_row("CWP-1", "s1", actor=OTHER, created=-86400)]
        self.assertEqual(self.run_lease()["jobs"], [])
        self.assertFalse([call for call in self.calls if call[0] == "lease"])

    def test_a_scheduled_task_goes_only_to_the_computer_that_reads_its_folder(self):
        self.pending = [_row("CWP-1", "s1", actor=OTHER, route_device=A), _row("CWP-2", "s2", route_device=B)]
        reply = self.run_lease()
        self.assertEqual([call[:4] for call in self.calls if call[0] == "lease"], [("lease", "CWP-1", rc.READER, A)])
        self.assertIs(reply["jobs"][0]["attended"], False)   # 定时任务：没人在电脑前，不弹询问框

    def test_a_computer_nobody_signed_in_on_writes_everyones_jobs_without_a_popup(self):
        self.peers[A]["users"] = set()
        self.pending = [_row("CWP-1", "s1", actor=OTHER)]
        reply = self.run_lease()
        self.assertEqual(self.scopes[-1]["anyone"], 1)
        self.assertEqual([call[:3] for call in self.calls if call[0] == "lease"], [("lease", "CWP-1", rc.OWN)])
        self.assertIs(reply["jobs"][0]["attended"], False)

    def test_the_heads_payload_is_localized_and_the_frozen_copy_is_untouched(self):
        self.pending = [_row("CWP-1", "s1", actor=OTHER), _row("CWP-3", "s2", created=2)]
        reply = self.run_lease()
        self.assertEqual([call[:3] for call in self.calls if call[0] == "lease"], [("lease", "CWP-3", rc.OWN)])
        job_ = reply["jobs"][0]
        self.assertTrue(job_["attended"])
        self.assertEqual((job_["payload"]["account_set"], job_["payload"]["account_root"],
                          job_["payload"]["account_set_row"], job_["payload"]["account_uid"]),
                         (r"Z:\X\S2", r"Z:\X", 5, "vol:2"))
        self.assertEqual(self.frozen["account_set"], r"\\srv\s\x\CWP-3")  # 冻结的那份没被改

    def test_a_pack_line_goes_as_pieces_to_an_older_desktop_and_as_printed_to_a_newer_one(self):
        # D-45（12-23）：Express 没有这个包装、带换算的赊销行，旧版写出来数量 × 单价对不上行金额；按领单那台的版本交，冻结的不动
        line = {"name": "Tea", "code": "P1", "qty": "2.00", "unit": "โหล", "unit_price": "120.00", "amount": "240.00",
                "item_mode": "stock_sale", "factor": "12"}
        self.extra = {"direction": "sales", "items": [{**line, "base_unit": "ชน"}]}
        for version, qty, unit, price in ((26, "24", "ชน", "10.0000"), (None, "24", "ชน", "10.0000"), (28, "2.00", "โหล", "120.00")):
            self.peers[A]["payload_version"] = version
            self.pending = [_row("CWP-1", "s1")]
            sent = self.run_lease()["jobs"][0]["payload"]["items"][0]
            self.assertEqual((sent["qty"], sent["unit"], sent["unit_price"], sent["amount"]), (qty, unit, price, "240.00"), version)
            self.assertNotIn("base_unit", sent)
            self.assertEqual(self.frozen["items"], [{**line, "base_unit": "ชน"}])

    def test_waiting_for_a_lock_moves_on_to_the_next_account_set(self):
        self.pending = [_row("CWP-1", "s1"), _row("CWP-2", "s2", created=1)]
        self.outcome = {"CWP-1": "waiting"}
        reply = self.run_lease()
        self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], ["CWP-1", "CWP-2"])
        self.assertEqual(len(reply["jobs"]), 1)

    def test_only_a_definite_rejection_is_quarantined_and_the_rest_still_flows(self):
        self.pending = [_row("CWP-1", "s1"), _row("CWP-2", "s2", created=1)]
        self.outcome = {"CWP-1": _Rejected("push.native_target_changed")}
        reply = self.run_lease()
        self.assertIn(("quarantine", "CWP-1", "push.native_target_changed"), self.calls)
        self.assertEqual(len(reply["jobs"]), 1)
        self.calls.clear()
        self.outcome = {"CWP-1": _Permission("lost")}
        self.run_lease()
        self.assertIn(("quarantine", "CWP-1", "companion.queue_access_revoked"), self.calls)
        # 要录入人另一台电脑才有的 CC 桌面版：跳过，从不隔离
        self.calls.clear()
        self.outcome = {}
        self.peers[A]["payload_version"] = 1
        self.peers[B] = {"users": {ME}, "online": False, "payload_version": 2}
        self.pending = [_row("CWP-9", "s1", version=2)]
        self.assertEqual(self.run_lease()["jobs"], [])
        self.assertFalse([call for call in self.calls if call[0] in ("quarantine", "lease")])

    def test_a_head_none_of_the_entry_users_computers_can_write_goes_to_manual_and_the_queue_behind_it_flows(self):
        # 第 3 批审查：录入人够得到它的电脑都只支持载荷版本 1，v2 的排头既领不走也不隔离时，同一账套后面的 v1 单全被堵住；
        # 以前在准备时就拦下（同一个原因码 / 词条）。同事的新版不算（它不替他写）；旧版不报最高版本的不算（不拦）
        self.peers[A]["payload_version"] = 1
        self.peers[B]["payload_version"] = 3
        self.pending = [_row("CWP-9", "s1", version=2), _row("CWP-10", "s1", created=1), _row("CWP-11", "s2", created=2)]
        reply = self.run_lease()
        self.assertIn(("quarantine", "CWP-9", "payload_version_outdated"), self.calls)
        self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], ["CWP-11"])
        self.assertEqual(len(reply["jobs"]), 1)
        self.calls.clear()
        self.peers[B] = {"users": {ME}, "online": False, "payload_version": None}
        self.pending = [_row("CWP-9", "s1", version=2)]
        self.run_lease()
        self.assertFalse([call for call in self.calls if call[0] == "quarantine"])

    def test_a_head_that_needs_a_newer_cc_does_not_wait_for_the_lock(self):
        """等不来的排头，锁被占着也照样转人工，不跟着等。"""
        self.peers[A]["payload_version"] = 1
        self.pending, self.locks_taken = [_row("CWP-9", "s1", version=2)], {"CWP-9"}
        self.run_lease()
        self.assertIn(("quarantine", "CWP-9", "payload_version_outdated"), self.calls)

    def test_heads_and_pool_rows_are_read_in_batches_and_a_busy_lock_skips_the_full_lease(self):
        # 第 3 批审查：连接行锁着时不逐份账套查；锁被占的排头不做整份重核（`ledger.lock_busy` 不加锁先看一眼）
        self.pending = [_row("CWP-1", "s1"), _row("CWP-2", "s2", created=1)]
        self.locks_taken = {"CWP-1"}
        reply = self.run_lease()
        self.assertEqual(self.queries, ["heads", "reachers_of", "registrations_of"])
        self.assertEqual([call[1] for call in self.calls if call[0] == "lease"], ["CWP-2"])
        self.assertEqual(len(reply["jobs"]), 1)

    def test_old_records_without_a_payload_version_are_read_back_in_one_query(self):
        self.peers[A]["payload_version"] = 1
        self.peers[B] = {"users": {ME}, "online": True, "payload_version": 2}
        self.pending = [_row("CWP-1", "s1", version=None)]
        self.assertEqual(self.run_lease()["jobs"], [])  # 冻结载荷要 2，A 只支持 1、他的另一台 B 支持：轮不到 A
        self.assertFalse([call for call in self.calls if call[0] in ("quarantine", "lease")])

    def lost(self, name="CWP-9", key="s1", status="leased"):
        self.version = "1.12.11"  # 认得 task_key 的版本才重发
        self.mine = [Record(name=name, account_key=key, owner_id="companion:old")]
        self.records[name] = {"status": status, "written_by_device": A, "entered_by": ME, "write_route": rc.OWN,
                              "result_unknown": int(status == "manual"), "reason": ""}

    def test_a_computer_that_comes_back_gets_its_lost_job_first_with_the_same_key(self):
        """CC 被结束 / 重启后第一次来领：手上那件还「领取中」，先重发给它（锁不放、不看别的排头），带同一条推送记录的稳定键，
        本机按它认写过没有（ADR-021 11-02 修订）。"""
        self.lost()
        self.pending = [_row("CWP-1", "s1")]
        jobs = self.run_lease()["jobs"]
        self.assertEqual([call for call in self.calls if call[0] == "lease"], [("lease", "CWP-9", rc.OWN, A, "redeliver")])
        self.assertEqual(jobs[0]["task_key"], queue_contracts.task_key("CWP-9"))
        self.assertNotIn("heads", self.queries)
        self.assertNotIn("CWP-9", jobs[0]["task_key"])  # 不透明：不暴露账本记录号
        self.assertEqual(queue_contracts.task_key("CWP-9"), queue_contracts.task_key("CWP-9"))

    def test_an_unknown_job_whose_book_is_being_written_waits_and_the_computer_takes_the_next_one(self):
        """结果不明的重发时，同账套别的单正写着（锁已放开，用户 12-26）：不发、不改成问人，这台接着领别的；下一轮再发。"""
        self.lost(status="manual")
        self.outcome["CWP-9"] = "waiting"
        self.pending = [_row("CWP-2", "s2")]
        jobs = self.run_lease()["jobs"]
        self.assertEqual([j["task_key"] for j in jobs], [queue_contracts.task_key("CWP-2")])
        self.assertFalse([call for call in self.calls if call[0] in ("recover", "refuse")])

    def test_an_old_cc_desktop_never_gets_a_lost_job_again(self):
        """认不出重发的同一条记录的旧版（按投递号记账）：不重发，照旧等租约到期转结果不明，不会写第二张。"""
        self.lost()
        self.version = "1.12.10"
        self.pending = [_row("CWP-1", "s1")]
        self.run_lease()
        self.assertNotIn("mine", self.queries)
        self.assertFalse([call for call in self.calls if call[0] == "recover" or call[-1] == "redeliver"])

    def test_a_lost_job_that_cannot_go_back_is_left_to_people_and_the_queue_flows(self):
        """重发次数满了（或失权、目标变了）：这件转人工 + 结果不明（`recover_expired(lost=True)`），这台照常领后面的。"""
        self.lost()
        self.redeliverable = False
        self.pending = [_row("CWP-2", "s2")]
        jobs = self.run_lease()["jobs"]
        self.assertIn(("recover", "CWP-9", True), self.calls)
        self.assertEqual([j["task_key"] for j in jobs], [queue_contracts.task_key("CWP-2")])

    def test_a_lost_job_on_an_account_set_out_of_reach_waits(self):
        self.lost(key="s9")
        self.assertEqual(self.run_lease()["jobs"], [])
        self.assertFalse([call for call in self.calls if call[0] in ("lease", "recover")])

    def test_an_expired_lease_of_a_computer_still_present_is_extended_never_unknown(self):
        """代录一张单暂停超过租约：写账线这期间不来，但那台电脑的按需请求线程 90 秒内来过——续租约，不判结果不明；那台电脑
        真不在了才转结果不明。"""
        self.expired = [Record(name="CWP-7", owner_id="companion:b", written_by_device=B),
                        Record(name="CWP-8", owner_id="companion:c", written_by_device="PC-GONE")]
        self.present = {B}
        self.run_lease()
        self.assertIn(("extend", "CWP-7"), self.calls)
        self.assertIn(("recover", "CWP-8", False), self.calls)
        self.assertNotIn(("recover", "CWP-7", False), self.calls)

    def test_one_lease_per_computer_at_a_time(self):
        self.pending = [_row("CWP-1", "s1")]
        self.busy = True
        self.assertEqual(self.run_lease()["jobs"], [])
        self.assertFalse([call for call in self.calls if call[0] == "lease"])

    def test_a_computer_that_reaches_nothing_never_gets_a_write(self):
        self.credential.credential_id = "KEY-LEGACY"  # 没挂电脑的旧密钥：按密钥编号算一台，它够不到任何账套
        self.pending = [_row("CWP-1", "s1", created=-3600)]
        self.assertEqual(self.run_lease()["jobs"], [])
        self.assertIn(("index", None, None), self.calls)

    def test_the_computers_index_pending_is_recorded_last(self):
        self.run_lease({"index_pending": ["vol:2"]})
        self.assertEqual(self.calls[-1], ("index", A, ["vol:2"]))

    def test_a_uid_mismatch_marks_the_reach_stale_and_asks_for_a_full_report(self):
        marked, full, written = [], [], []
        self.transport.account_pool = types.SimpleNamespace(
            mark_stale=lambda c, d, k: marked.append((c, d, k)) or True,
            note_written=lambda c, k, d, at: written.append((c, k, d)))
        self.transport.credentials = types.SimpleNamespace(device_of=lambda name: A,
                                                           request_full_report=lambda name: full.append(name))
        row = Record(connection="CONN", account_key="s1")
        delivery = Record(credential_id="KEY-A")
        self.transport._after_ack(row, delivery, {"error": "[ERR_ACCOUNT_UID_MISMATCH] folder id differs"},
                                  {"status": "pending"})
        self.assertEqual((marked, full), ([("CONN", A, "s1")], ["KEY-A"]))
        self.transport._after_ack(row, delivery, {"error": "[ERR_OTHER] x"}, {"status": "pending"})
        self.assertEqual(len(marked), 1)
        self.transport._after_ack(row, delivery, {"error": None}, {"status": "success"})
        self.assertEqual(written, [("CONN", "s1", A)])
        self.assertEqual(queue_contracts.ERR_ACCOUNT_UID_MISMATCH, "ERR_ACCOUNT_UID_MISMATCH")


class QueueHeadsQuery(unittest.TestCase):
    """排头查询本身（`companion.queue_heads.Q_HEADS`）在 SQLite 上跑：每份账套各取排头，一份账套积压再多也看得到别的
    账套；与领取同一套过滤（第 3 批审查 3、7）。MariaDB 上的执行计划与锁在第 7 批压测时量。"""

    def setUp(self):
        import sqlite3

        frappe = types.ModuleType("frappe")
        frappe.db = types.SimpleNamespace(sql=self.sql)
        frappe.parse_json = json.loads
        self.heads = _load("pearnly_cowork.companion._queue_heads_under_test", APP / "companion/queue_heads.py",
                           {"frappe": frappe, "pearnly_core.cc_desktop.wire.route_contracts": rc})
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE `tabCowork Push Record` (name, account_key, actor, entered_by, writer, route_device, created_at, "
                        "payload_version, payload_json, connection, workspace, client, branch, binding_generation, "
                        "status, result_unknown, history, reason, written_by_device, updated_at)")
        self.db.execute("CREATE TABLE `tabCowork OCR History` (name, source)")
        self.serial = 0

    def sql(self, query, values=(), as_dict=False):
        import re

        args = {}
        if isinstance(values, dict):
            for key, value in values.items():
                if isinstance(value, tuple):
                    marks = [f":{key}_{i}" for i in range(len(value))]
                    query = query.replace(f"%({key})s", "(" + ",".join(marks) + ")")
                    args.update({mark[1:]: item for mark, item in zip(marks, value)})
                else:
                    args[key] = value
            query = re.sub(r"%\((\w+)\)s", r":\1", query)
        else:
            marks = [f":v{i}" for i in range(len(values[0]))]
            query = query.replace("%s", "(" + ",".join(marks) + ")", 1)
            args = {mark[1:]: item for mark, item in zip(marks, values[0])}
        return [Record(dict(row)) for row in self.db.execute(query, args).fetchall()]

    def add(self, key, *, created, source="", status="pending", connection="CONN", client="", unknown=0, version=1,
            actor=ME, entered_by=None, route_device=None, writer="", payload=None):
        self.serial += 1
        name = f"CWP-{self.serial:05d}"
        self.db.execute("INSERT INTO `tabCowork OCR History` VALUES (?, ?)", ("H" + name, source))
        self.db.execute("INSERT INTO `tabCowork Push Record` VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (name, key, actor, actor if entered_by is None else entered_by, writer, route_device,
                         f"2026-10-16 03:{created // 60:02d}:{created % 60:02d}", version,
                         json.dumps(payload or {"payload_version": 3}), connection, "WS", client, "legacy", 0, status, unknown,
                         "H" + name, "", None, None))
        return name

    def test_a_backlog_in_one_account_set_does_not_hide_the_others(self):
        for second in range(0, 3000):
            self.add("s1", created=second % 3000)
        late = self.add("s2", created=3500)
        found = self.heads.heads("CONN", "WS", "", ["s1", "s2"])
        self.assertEqual([row.account_key for row in found], ["s1", "s2"])
        self.assertEqual(found[1].name, late)
        self.assertNotIn("LIMIT", self.heads.Q_HEADS)

    def test_the_same_filters_as_the_lease_and_ties_take_the_first_name(self):
        self.add("s1", created=1, source="erp_web")       # 内部 ERP 来源：不经电脑
        self.add("s1", created=2, unknown=1)               # 结果不明：不是排头
        self.add("s1", created=3, connection="OTHER")      # 别的连接
        self.add("s1", created=4, client="C1")             # 别的客户
        self.add("s1", created=5, status="manual")
        first = self.add("s1", created=6, version=None)
        self.add("s1", created=6)
        found = self.heads.heads("CONN", "WS", "", ["s1"])
        self.assertEqual([row.name for row in found], [first])
        # 没有载荷版本列的旧行：读回冻结的载荷
        self.assertEqual(self.heads.payload_versions(found), {first: 3})
        self.assertEqual(self.heads.heads("CONN", "WS", "", []), [])

    def test_each_computer_sees_the_heads_of_only_the_jobs_it_may_write(self):
        # 用户 10-16（第 51 条）：同事的单排在前面、同事的电脑关着时，我的电脑照样看到同一份账套里我的单
        theirs = self.add("s1", created=1, actor=OTHER)
        mine = self.add("s1", created=2)
        scheduled = self.add("s1", created=3, actor=OTHER, route_device="CCD-R")
        legacy = self.add("s2", created=4, actor=OTHER, entered_by="")   # 这一批之前的行没有录入人：按 actor
        names = lambda **kw: [row.name for row in self.heads.heads("CONN", "WS", "", ["s1", "s2"], **kw)]
        self.assertEqual(names(), [theirs, legacy])                                  # 不筛（内部核对）
        self.assertEqual(names(device=A, users={ME}), [mine])
        self.assertEqual(names(device=B, users={OTHER}), [theirs, legacy])
        self.assertEqual(names(device="CCD-R", users={ME}), [mine])                    # 冻结给它的那张不是 s1 最早的
        self.assertEqual(names(device="CCD-R", users=frozenset()), [theirs, legacy])  # 没有登录记录：谁的都写
        self.assertEqual(names(device="CCD-R"), [scheduled])                          # 池的状态按电脑：只看冻结给它的
        self.assertEqual(names(user=ME), [mine])                                       # 池的状态按人：只看他自己的
        self.assertEqual(names(user=OTHER), [theirs, legacy])

    def test_a_computer_that_may_stand_in_sees_everyones_jobs_but_not_other_computers_folder_tasks(self):
        # 用户 11-17 定稿：这台上有能替别人写的登录人（``stand_in``）就看所有不是定时任务的单，替不替由 decide 在领单时判
        theirs = self.add("s1", created=1, actor="phone@example.com")
        self.add("s1", created=2, actor=OTHER, route_device="CCD-R")
        names = lambda **kw: [row.name for row in self.heads.heads("CONN", "WS", "", ["s1"], **kw)]
        self.assertEqual(names(device=B, users={OTHER}), [])
        self.assertEqual(names(device=B, users={OTHER}, since="2026-10-16 03:00:00"), [theirs])
        self.assertEqual(names(device=B, users={OTHER}, since="2026-10-16 03:00:02"), [])  # 切换前排的别人的单：不替，也不挡排头
        self.assertEqual(names(user=OTHER), [])  # 池的状态按人：只看他自己的单

    def test_a_cloud_computer_does_not_stand_in_for_operator_documents(self):
        # 12-22 代录不含云端：别人的代录单不进云端那台的排头，也不挡后面的直写；钉在它上面的旧件照旧看得到
        payload = {"entry_mode": "operator", "operator": {}}
        self.add("s1", created=1, actor="phone@example.com", payload=payload)
        direct = self.add("s1", created=2, actor="phone@example.com")
        pinned = self.add("s2", created=1, actor=OTHER, route_device=B, payload=payload)
        like = _load("_operator_contracts", ROOT / "apps/pearnly_core/pearnly_core/express_operator/contracts.py", {}).OPERATOR_LIKE
        found = self.heads.heads("CONN", "WS", "", ["s1", "s2"], device=B, users={OTHER}, since="2026-10-16 03:00:00", not_like=like)
        self.assertEqual({row.name for row in found}, {direct, pinned})


# ── 推送账本的判据（替身模块上加载真 `push/native/service.py`）──────────────────────────────


class RouteFieldGuard(unittest.TestCase):
    """推送记录的身份字段不可改；唯一例外是 `documents.reroute` 改 ``route_device``（同一台电脑改挂，10-16 审查）。"""

    def setUp(self):
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text

        class Denied(Exception):
            pass

        def throw(message, exc=None):
            raise Denied(message)

        frappe.throw, frappe.PermissionError = throw, Denied
        model = types.ModuleType("frappe.model")
        document = types.ModuleType("frappe.model.document")

        class Document:
            def __init__(self, **values):
                self.__dict__.update(values)
                self.flags = types.SimpleNamespace(cowork_push_native=None, cowork_push_reroute=None)
                self.before = None

            def get(self, key):
                return self.__dict__.get(key)

            def get_doc_before_save(self):
                return self.before

            def is_new(self):
                return False

            def save(self, ignore_permissions=False):
                self.validate()
                return self

        document.Document = Document
        self.denied = Denied
        self.documents = _load("pearnly_cowork.push.native._documents_under_test", APP / "push/native/documents.py",
                               {"frappe": frappe, "frappe.model": model, "frappe.model.document": document})

    def _row(self):
        row = self.documents.PushDocument(doctype="Cowork Push Record", name="CWP-1", record_id="CWP-1",
                                          route_device="OLD", connection="CONN")
        row.before = {"doctype": "Cowork Push Record", "record_id": "CWP-1", "route_device": "OLD",
                      "connection": "CONN"}
        return row

    def test_only_reroute_may_change_the_frozen_computer(self):
        row = self._row()
        self.documents.reroute(row, "NEW")
        self.assertEqual(row.route_device, "NEW")
        row = self._row()
        row.route_device = "NEW"
        with self.assertRaises(self.denied):
            self.documents.persist(row)
        row = self._row()
        row.connection = "OTHER"
        with self.assertRaises(self.denied):
            self.documents.reroute(row, "NEW")  # 其余身份字段照旧不可改


class _Fail(Exception):
    pass


def account_pool_owned(peers, actor, *, device=""):
    """真 `connections.pool.owned`（不连库的那一段）。"""
    from pearnly_core.cc_desktop.wire.route_contracts import serves

    if device:
        return {device: peers[device]} if device in peers else {}
    return {name: peer for name, peer in peers.items() if serves((peer or {}).get("users"), actor)}


def stand_ins_of(writers, lost=()):
    """`connections.pool.stand_ins` 的替身（真函数在 `test_cowork_express_account_sets` 里守着；同一口径：不是本人的、能写这份账套的
    电脑，上面有能替写的登录人——不是本人、不在 ``lost``（此刻不能用这条连接）里，按共用层 `route_contracts.pick_user` 取）。"""
    def stand_ins(doc, key, actor, *, peers=None, readable=False):
        peers = peers or {}
        mine = account_pool_owned(peers, actor)
        found = {}
        for device in writers(doc, key, peers=peers):
            if device not in mine:
                user = rc.pick_user((peers[device] or {}).get("users"), lambda u: u != actor and u not in lost)
                if user:
                    found[device] = user
        return found
    return stand_ins


ALL = ["reported_accounts", "reported_suppliers", "reported_customers", "reported_products", "reported_departments",
       "reported_warehouses", "reported_stock_acc_groups"]


class Ledger(unittest.TestCase):
    """确认不要密钥、有电脑够得到才能确认；证据 v1 一律不再成立；领取只核本单用到的；锁口径 v2 还让着同账套的旧单；
    问责记在写入尝试与记录上；进入排队的时刻。"""

    def setUp(self):
        self.reach = {"k1": [A]}
        self.presence = {A: {"users": {ME}}, B: {"users": {OTHER}}}
        self.registered = {"k1": {"content_key": "0105|00000|2026-01-01"}}
        self.revalidated = []
        self.sql = []
        self.persisted = []
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.ValidationError = _Fail
        frappe.PermissionError = _Permission
        frappe.QueryDeadlockError = type("QueryDeadlockError", (Exception,), {})
        frappe.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
        frappe.DoesNotExistError = type("DoesNotExistError", (Exception,), {})

        def throw(message, exc=None):
            raise (exc or _Fail)(message)

        frappe.throw = throw
        frappe.conf = {"pearnly_product": "cowork", "pearnly_cowork_erp_push_enabled": True}
        frappe.local = types.SimpleNamespace(message_log=[])
        frappe.session = types.SimpleNamespace(user=ME)
        self.values = {}
        self.writer_calls = []
        frappe.get_doc = lambda doctype, name: Record(name=name)
        frappe._dict = Record
        frappe.db = types.SimpleNamespace(
            savepoint=lambda name: None, rollback=lambda **kw: None,
            sql=lambda q, values=(), as_dict=False: self.sql.append((" ".join(q.split()), values)) or self.older,
            get_value=lambda doctype, name, field, for_update=False, as_dict=False: (
                Record({item: self.values.get((name, item)) for item in field}) if as_dict
                else self.values.get((name, field))))
        self.older = []

        def revalidate(loaded, target, evidence, *, mode="confirm", used=None):
            self.revalidated.append((mode, used(self.facts) if used else None))

        stub = types.SimpleNamespace
        self.lost = set()

        def writers(doc, key, peers=None):
            self.writer_calls.append((doc.name, key, tuple(sorted(peers or ()))))
            return [d for d in self.reach.get(key, []) if d in peers] if self.registered.get(key) else []

        modules = {
            "frappe": frappe,
            "pearnly_cowork.access": stub(scope=stub(), own_company=stub()), "pearnly_cowork.access.scope": stub(),
            "pearnly_cowork.access.own_company": stub(),  # 准备时按公司定的本方税号（12-14）：这里的冻结目标都没带 own_tax_basis
            "pearnly_cowork.history": stub(push_state=stub()), "pearnly_cowork.history.push_state": stub(),
            "pearnly_cowork.push.native.completion": stub(),
            "pearnly_cowork.connections.service": stub(),
            "pearnly_cowork.connections.access": stub(),
            "pearnly_cowork.connections.pool": stub(
                ACCOUNT_SET="Cowork Express Account Set",
                registration=lambda c, key: self.registered.get(key),
                # 真判据（登记、可达可写、密钥、签发人）在 `test_cowork_express_account_sets` 里守着；这里只看接线：
                # 只在替这张单干活的电脑里找（`owned`，真函数）
                presence=lambda connection: self.presence,
                owned=account_pool_owned,
                reachers=lambda connection, key: list(self.reach.get(key, [])),
                writers=writers,
                stand_ins=stand_ins_of(writers, self.lost)),
            "pearnly_cowork.connections.preparation": stub(revalidate=revalidate,
                                                           basis=lambda used: json.dumps(used, sort_keys=True)),
            "pearnly_cowork.push.native.documents": stub(TYPES=("Cowork Push Record", "Cowork Push Attempt",
                                                                "Cowork Push Writer Lock"),
                                                         persist=lambda doc: self.persisted.append(doc)),
        }
        self.ledger = _load("pearnly_cowork.push.native._service_under_test", APP / "push/native/service.py", modules)
        self.masters = {"reported_accounts": [{"code": "1100"}, {"code": "9999"}]}
        self.facts = {"mappings": {"accounts": [{"erp_type": "express", "pearnly_category": "fuel", "erp_code": "1100"},
                                                {"erp_type": "express", "pearnly_category": "rent", "erp_code": "5200"}],
                                   "clients": [{"erp_type": "express", "client_id": "", "erp_code": "C01"}]},
                      "supplier_profiles": {"0105": {"default_payment": "cash"}},
                      "bank_index": [{"amount": "10.00"}], "reported_config": self.masters}
        self.context = ReservationContext(ME, "WS", "", "H1", 1, "CONN", "k1", connection_revision=1)
        self.loaded = types.SimpleNamespace(revision=1, endpoint={"binding_generation": 0},
                                            evidence=types.SimpleNamespace(snapshot={}))

    def target(self, version=2, **extra):
        return {"adapter": "express", "account_set": "k1", "root_key": "r", "own_tax_id": "",
                "preparation_evidence": {"version": version, "query": {}}, **extra}

    def test_v1_evidence_never_dispatches_again(self):
        with mock.patch.object(self.ledger, "_validate_target", return_value=None):
            for mode in ("confirm", "lease"):
                with self.subTest(mode=mode), self.assertRaises(self.ledger.DispatchRejected):
                    self.ledger._dispatch_target(self.context, self.loaded, self.target(version=1), mode=mode,
                                                 payload={})
        self.assertEqual(self.revalidated, [])

    def test_lease_checks_only_the_rows_the_payload_uses(self):
        payload = {"lines": [{"acc": "1100"}]}
        with mock.patch.object(self.ledger, "_validate_target", return_value=None):
            self.ledger._dispatch_target(self.context, self.loaded, self.target(), mode="lease", payload=payload)
            self.ledger._dispatch_target(self.context, self.loaded, self.target(), mode="confirm")
        lease, confirm = self.revalidated
        self.assertEqual(lease[0], "lease")
        self.assertEqual([row["code"] for row in lease[1]["masters"]["accounts"]], ["1100"])
        # 第 3 批审查：映射只留映射到本单科目的行（改一条无关映射不再把整队单转人工）；银行流水窗口不核
        self.assertEqual([row["erp_code"] for row in lease[1]["mappings"]["accounts"]], ["1100"])
        self.assertEqual(lease[1]["mappings"]["clients"], self.facts["mappings"]["clients"])
        self.assertEqual(lease[1]["supplier_profiles"], self.facts["supplier_profiles"])
        self.assertEqual(set(lease[1]), {"mappings", "supplier_profiles", "masters"})
        self.assertEqual(confirm, ("confirm", None))

    def test_confirm_with_the_payload_checks_the_rows_it_uses(self):
        """确认带上冻结的载荷（`confirm` 传）：资料整份变了而本单用到的没变也能确认（12-14 IV69/00827）；同领取挑同一份行。"""
        payload = {"lines": [{"acc": "1100"}]}
        with mock.patch.object(self.ledger, "_validate_target", return_value=None):
            self.ledger._dispatch_target(self.context, self.loaded, self.target(), mode="lease", payload=payload)
            self.ledger._dispatch_target(self.context, self.loaded, self.target(), mode="confirm", payload=payload)
        lease, confirm = self.revalidated
        self.assertEqual(confirm[0], "confirm")
        self.assertEqual(confirm[1], lease[1])
        self.assertEqual(self.ledger.basis_hash(self.facts, payload), json.dumps(lease[1], sort_keys=True))
        unrelated = json.loads(json.dumps(self.facts))
        unrelated["mappings"]["accounts"][1]["erp_code"] = "5300"
        unrelated["bank_index"] = []
        self.assertEqual(self.ledger.basis_hash(unrelated, payload), self.ledger.basis_hash(self.facts, payload))
        changed = json.loads(json.dumps(self.facts))
        changed["mappings"]["accounts"][0]["erp_code"] = "1200"  # 本单用到的那条映射改了
        self.assertNotEqual(self.ledger.basis_hash(changed, payload), self.ledger.basis_hash(self.facts, payload))

    def test_a_writer_is_one_of_the_entry_users_own_computers_that_reaches_the_account_set(self):
        self.assertTrue(self.ledger.has_writer("CONN", "k1", actor=ME))
        self.assertEqual(self.writer_calls[-1], ("CONN", "k1", (A,)))  # 与池的状态同一个判据，只在他的电脑里找
        # 他的电脑都够不到这份账套，公司里我的电脑够得到、我能用这条连接：能写（用户 11-17 定稿，谁先上线谁写，领单时判）
        self.assertTrue(self.ledger.has_writer("CONN", "k1", actor=OTHER))
        self.lost.add(ME)  # 能替写的人此刻不能用这条连接：谁都写不了
        self.assertFalse(self.ledger.has_writer("CONN", "k1", actor=OTHER))
        self.lost.clear()
        self.reach = {"k1": [A, B]}
        self.assertTrue(self.ledger.has_writer("CONN", "k1", actor=OTHER))
        # 定时任务：只看读文件夹的那台
        self.assertTrue(self.ledger.has_writer("CONN", "k1", actor=ME, route_device=B))
        self.reach = {"k1": [A]}
        self.assertFalse(self.ledger.has_writer("CONN", "k1", actor=ME, route_device=B))
        self.assertFalse(self.ledger.has_writer("CONN", "k1", actor=ME, route_device="CCD-GONE"))
        # 一台电脑都没有（未连接）、没人够得到、没登记
        self.presence = {}
        self.assertFalse(self.ledger.has_writer("CONN", "k1", actor=ME))
        self.presence = {A: {"users": {ME}}}
        self.reach = {}
        self.assertFalse(self.ledger.has_writer("CONN", "k1", actor=ME))
        self.reach, self.registered = {"k1": [A]}, {}
        self.assertFalse(self.ledger.has_writer("CONN", "k1", actor=ME))

    def test_a_scheduled_ticket_is_pinned_to_the_folder_reader_unless_the_ledger_is_the_cloud_computers(self):
        # 12-22：读文件夹的那台（B）与写账的电脑分开——云端 Express 的账（A 是云端那台）不钉，负责人的单由云端那台领
        self.presence = {A: {"users": {ME}, "cloud": True, "online": False}, B: {"users": {OTHER}}}
        self.reach = {"k1": [A]}
        self.assertEqual(self.ledger.route_device("CONN", "k1", B), "")
        self.assertTrue(self.ledger.has_writer("CONN", "k1", actor=ME, route_device=self.ledger.route_device("CONN", "k1", B)))
        self.reach = {"k1": [A, B]}   # 读文件夹的那台自己也够得到：照旧由它写
        self.assertEqual(self.ledger.route_device("CONN", "k1", B), B)
        self.reach = {"k1": [A]}
        # 本地 Express 的账照旧钉读文件夹的那台：够得到、够不到（照旧停在「够不到」）、一台都够不到
        self.presence[A]["cloud"] = False
        self.assertEqual(self.ledger.route_device("CONN", "k1", B), B)
        self.reach = {"k1": [A, B]}
        self.assertEqual(self.ledger.route_device("CONN", "k1", B), B)
        self.reach = {}
        self.assertEqual(self.ledger.route_device("CONN", "k1", B), B)
        self.assertEqual(self.ledger.route_device("CONN", "k1", None), "")   # 没记电脑的旧任务：照旧按负责人自己的电脑

    def test_still_confirmable_needs_v2_evidence_and_a_writer_of_its_own(self):
        row = Record(target_json=json.dumps(self.target(version=1)), actor=ME, entered_by=ME)
        self.assertFalse(self.ledger._still_confirmable(row, self.context, self.loaded))
        row = Record(target_json=json.dumps(self.target()), actor=ME, entered_by=ME)
        with mock.patch.object(self.ledger, "_validate_target", return_value=None):
            self.assertTrue(self.ledger._still_confirmable(row, self.context, self.loaded))
            # 同事的那份准备：只有我的电脑够得到，他自己一台能写的都没有 → 兜底交给我（用户 11-17），能确认
            self.assertTrue(self.ledger._still_confirmable(Record(row, actor=OTHER, entered_by=OTHER), self.context,
                                                           self.loaded))
            self.lost.add(ME)  # 兜底的人不能用这条连接：确认不了
            self.assertFalse(self.ledger._still_confirmable(Record(row, actor=OTHER, entered_by=OTHER), self.context,
                                                            self.loaded))
            self.lost.clear()
            # 定时任务冻结的读文件夹电脑够不到
            self.assertFalse(self.ledger._still_confirmable(Record(row, route_device=B), self.context, self.loaded))
            self.reach = {}
            self.assertFalse(self.ledger._still_confirmable(row, self.context, self.loaded))

    # ---- 12-15 a：科目表从没读到时排的队，读回后不算「目标已变」，由一处主档把关核 ----

    def _strict(self):
        """按真 `preparation.revalidate` 的领取判据：``basis(used(事实))`` 与准备时的指纹不同就拒。"""
        def revalidate(loaded, target, evidence, *, mode="confirm", used=None):
            self.revalidated.append((mode, used(self.facts) if used else None))
            if used is None or json.dumps(used(self.facts), sort_keys=True) != evidence.get("basis_hash"):
                raise _Fail("connection.preparation_incomplete")
        return mock.patch.object(self.ledger.preparation_sources, "revalidate", revalidate)

    def _prepared_without_chart(self, payload, **extra):
        before = {**self.facts, "reported_config": {}}
        target = self.target(**extra)
        target["preparation_evidence"]["basis_hash"] = self.ledger.basis_hash(
            before, payload, masters_unread=extra.get(self.ledger.MASTERS_UNREAD) or ())
        return target

    def test_the_unread_basis_leaves_the_masters_out(self):
        payload = {"lines": [{"acc": "1100"}]}
        empty = {**self.facts, "reported_config": {}}
        everything = list(self.ledger.MASTER_LISTS)
        self.assertEqual(self.ledger.basis_hash(empty, payload, masters_unread=everything),
                         self.ledger.basis_hash(self.facts, payload, masters_unread=everything))
        # 只没读到科目表：科目那一类不进指纹，别的类照核（部门改了照样变）
        only = ["reported_accounts"]
        self.assertEqual(self.ledger.basis_hash(empty, payload, masters_unread=only),
                         self.ledger.basis_hash(self.facts, payload, masters_unread=only))
        self.assertNotEqual(self.ledger.basis_hash(empty, payload), self.ledger.basis_hash(self.facts, payload))
        changed = json.loads(json.dumps(self.facts))
        changed["mappings"]["accounts"][0]["erp_code"] = "1200"   # 主档以外的照核
        self.assertNotEqual(self.ledger.basis_hash(changed, payload, masters_unread=everything),
                            self.ledger.basis_hash(self.facts, payload, masters_unread=everything))

    def test_a_queued_push_prepared_without_a_chart_leases_after_the_chart_is_read(self):
        payload = {"lines": [{"acc": "1100"}]}
        unread = list(self.ledger.MASTER_LISTS)
        target = self._prepared_without_chart(payload, **{self.ledger.MASTERS_UNREAD: unread})
        with mock.patch.object(self.ledger, "_validate_target", return_value=None), self._strict():
            self.assertEqual(self.ledger._dispatch_target(self.context, self.loaded, target, mode="lease", payload=payload),
                             unread)
            # 确认（12-14 本单用到的判据）同一个算法
            self.ledger._dispatch_target(self.context, self.loaded, target, mode="confirm", payload=payload)
        self.assertEqual([set(used["masters"].values()) for _mode, used in self.revalidated], [{None}, {None}])

    def test_an_old_queued_push_without_the_mark_is_recognised_by_its_empty_masters_basis(self):
        # 主会话 12-15：部署前已排着的旧形状记录（没有标记）按新规则走得通
        payload = {"lines": [{"acc": "1100"}]}
        target = self._prepared_without_chart(payload)
        self.assertNotIn(self.ledger.MASTERS_UNREAD, target)
        with mock.patch.object(self.ledger, "_validate_target", return_value=None), self._strict():
            self.assertEqual(self.ledger._dispatch_target(self.context, self.loaded, target, mode="lease", payload=payload),
                             list(self.ledger.MASTER_LISTS))      # 旧记录：认作全部没读到
            # 人确认不走兜底：照旧整份 / 本单用到的核
            with self.assertRaises(self.ledger.DispatchRejected):
                self.ledger._dispatch_target(self.context, self.loaded, target, mode="confirm", payload=payload)
            # 主档以外真变了（本单用到的映射改了）：照旧目标已变
            self.facts["mappings"]["accounts"][0]["erp_code"] = "1200"
            with self.assertRaises(self.ledger.DispatchRejected):
                self.ledger._dispatch_target(self.context, self.loaded, target, mode="lease", payload=payload)

    def test_a_push_queued_before_the_counts_left_the_basis_still_leases(self):
        """部署时正排着的单（12-23 以前准备，指纹里带「N 个商品在用」）：没变过的照常领；变过的照那时的结果转人工，新准备的不受影响。"""
        self.masters["reported_stock_acc_groups"] = [{"acccod": "LJ", "name": "Stock", "fit": True, "used_by": 5}]
        payload = {"lines": [{"acc": "1100"}], "stock_acccod": "LJ", "items": [{"name": "New"}]}
        old, new = self.target(), self.target()
        old["preparation_evidence"]["basis_hash"] = json.dumps(self.ledger.used_facts(payload, self.facts, counted=True), sort_keys=True)
        new["preparation_evidence"]["basis_hash"] = self.ledger.basis_hash(self.facts, payload)
        self.assertNotEqual(old["preparation_evidence"]["basis_hash"], new["preparation_evidence"]["basis_hash"])
        lease = lambda target: self.ledger._dispatch_target(self.context, self.loaded, target, mode="lease", payload=payload)
        with mock.patch.object(self.ledger, "_validate_target", return_value=None), self._strict():
            self.assertEqual((lease(old), lease(new)), ([], []))
            self.masters["reported_stock_acc_groups"][0]["used_by"] = 6
            self.assertEqual(lease(new), [])
            with self.assertRaises(self.ledger.DispatchRejected):
                lease(old)
            self.masters["reported_stock_acc_groups"].clear()   # 科目组真没了：照旧停
            with self.assertRaises(self.ledger.DispatchRejected):
                lease(new)

    def test_a_push_prepared_with_the_chart_still_rejects_a_changed_row(self):
        payload = {"lines": [{"acc": "1100"}]}
        target = self.target()
        target["preparation_evidence"]["basis_hash"] = self.ledger.basis_hash(self.facts, payload)
        with mock.patch.object(self.ledger, "_validate_target", return_value=None), self._strict():
            self.assertEqual(self.ledger._dispatch_target(self.context, self.loaded, target, mode="lease", payload=payload), [])
            self.masters["reported_accounts"][0]["name"] = "Renamed"
            with self.assertRaises(self.ledger.DispatchRejected):
                self.ledger._dispatch_target(self.context, self.loaded, target, mode="lease", payload=payload)

    def _gate(self, config, *, unread=(), pending=None, payload=None, state=None, watch_new=False, version="", target=None):
        target = {**(target or {}), **({self.ledger.PARTY_UNREAD: pending} if pending else {})}
        ensured = []
        pool = self.ledger.account_pool
        with mock.patch.object(pool, "facts", lambda connection, key: config, create=True), \
                mock.patch.object(pool, "masters", lambda found: found, create=True), \
                mock.patch.object(self.ledger.connections, "ensure_account_masters", create=True,
                                  new=lambda *a, **k: ensured.append(a) or (state or {})), \
                mock.patch.object(self.ledger, "_party_manual", lambda row, reason, now, **k: {"manual": reason}), \
                mock.patch.object(self.ledger, "project", lambda row: {"name": row.name}):
            result = self.ledger.masters_gate(Record(name="CWP-1", connection="CONN", actor=ME), target, self.context,
                                              unread=unread, payload=payload, watch_new=watch_new, version=version)
        return result, ensured

    def test_the_masters_gate_rejects_any_coded_master_the_read_lists_lack(self):
        # code-review：读回后不只核科目——部门、存货、仓、存货科目组、有码的对方都要在读回的表里
        read = {"reported_accounts": [{"code": "1100"}], "reported_suppliers": [], "reported_customers": [],
                "reported_departments": [{"code": "CNX"}], "reported_products": [{"code": "P1"}]}
        for payload in ({"lines": [{"acc": "1100"}], "depcod": "BKK"},
                        {"lines": [{"acc": "1100"}], "items": [{"code": "P9", "name": "x"}]},
                        {"lines": [{"acc": "1100"}], "supplier": {"code": "S9"}}):
            with self.subTest(payload=payload), self.assertRaises(self.ledger.DispatchRejected):
                self._gate(read, unread=ALL, payload=payload)
        ok = {"lines": [{"acc": "1100"}], "depcod": "CNX", "items": [{"code": "P1"}, {"name": "new"}]}
        self.assertEqual(self._gate(read, unread=ALL, payload=ok), (None, []))
        # 准备时没读到、此刻仍没读到的表（旧版不报仓）：不核、不等
        self.assertEqual(self._gate(read, unread=ALL, payload={**ok, "items": [{"code": "P1", "loccod": "W9"}]}), (None, []))

    def test_an_older_writer_still_cannot_create_a_party_that_appeared_after_the_read(self):
        # code-review：1.12.27 以前的电脑写新建对方前不先找；读回后已有同税号的档，旧版来领照旧转人工（同 12-14 G 的盯法）
        read = {"reported_accounts": [{"code": "1100"}], "reported_customers": [],
                "reported_suppliers": [{"code": "S1", "tax_id": "0105599210021"}]}
        payload = {"lines": [{"acc": "1100"}], "supplier": {"code": "", "tax_id": "0105599210021", "supplier_new": True}}
        self.assertEqual(self._gate(read, unread=ALL, payload=payload), (None, []))          # 新版：写入端先找再建
        with self.assertRaises(self.ledger.DispatchRejected):
            self._gate(read, unread=ALL, payload=payload, watch_new=True)

    def test_the_masters_gate_passes_when_every_used_account_is_in_the_read_chart(self):
        chart = {"reported_accounts": [{"code": "1100"}, {"code": "5300"}], "reported_suppliers": [],
                 "reported_customers": []}
        self.assertEqual(self._gate(chart, unread=ALL, payload={"lines": [{"acc": "1100"}, {"acc": "5300"}]}), (None, []))
        self.assertEqual(self._gate(chart, payload={"lines": [{"acc": "X"}]}), (None, []))   # 不是这种单：不核

    def test_the_masters_gate_rejects_an_account_the_read_chart_really_lacks(self):
        chart = {"reported_accounts": [{"code": "1100"}], "reported_suppliers": [], "reported_customers": []}
        with self.assertRaises(self.ledger.DispatchRejected) as raised:
            self._gate(chart, unread=ALL, payload={"lines": [{"acc": "1100"}, {"acc": "5300"}]})
        self.assertEqual(raised.exception.code, "push.native_target_changed")

    def test_the_masters_gate_hands_over_as_before_when_only_the_masters_were_never_read(self):
        # 12-16 主会话定：只因主档 / 科目表从没读到，领单时不等、不请读、不转人工，照常交（同 main 原行为）
        payload = {"lines": [{"acc": "1100"}], "depcod": "BKK", "items": [{"code": "P9", "loccod": "W9"}]}
        for config in ({}, {"reported_accounts": [], "reported_suppliers": [], "reported_customers": []}):
            with self.subTest(config=config):
                self.assertEqual(self._gate(config, unread=ALL, payload=payload, state={"state": "offline"}), (None, []))

    def test_the_masters_gate_still_checks_the_lists_read_since_while_the_chart_stays_unread(self):
        # 科目表仍没读到时不核科目，但此刻已读到的类别（这里是部门）照样核本单点名的码
        read = {"reported_suppliers": [], "reported_customers": [], "reported_departments": [{"code": "CNX"}]}
        self.assertEqual(self._gate(read, unread=ALL, payload={"lines": [{"acc": "9999"}], "depcod": "CNX"}), (None, []))
        with self.assertRaises(self.ledger.DispatchRejected):
            self._gate(read, unread=ALL, payload={"lines": [{"acc": "9999"}], "depcod": "BKK"})

    def test_the_masters_gate_waits_for_unread_parties_and_hands_unreadable_ones_to_a_person(self):
        pending = [{"direction": "purchase", "tax": "0105"}]
        for state, expected in (({"state": "offline", "present": False}, "waiting_masters"),
                                ({"state": "reading", "present": False}, "waiting_masters"),
                                ({"state": "failed"}, {"manual": "cowork.masters.failed"}),
                                ({"state": "update_needed"}, {"manual": "cowork.masters.update_needed"}),
                                ({"state": "unavailable"}, {"manual": "cowork.masters.unavailable"})):
            with self.subTest(state=state):
                result, ensured = self._gate({}, pending=pending, state=state)
                self.assertEqual(result.get("reason") if expected == "waiting_masters" else result,
                                 expected)
                self.assertEqual(len(ensured), 1)
        # 科目表有、对方资料没读到：看对方资料那一块（合并头原对方把关，同一处）
        pending = [{"direction": "purchase", "tax": "0105"}]
        result, _ = self._gate({"reported_accounts": [{"code": "1100"}]}, pending=pending,
                               state={"state": "ready", "party_state": "offline"})
        self.assertEqual(result["reason"], "waiting_masters")

    def test_a_push_judged_on_an_older_desktops_list_is_checked_again_when_an_updated_one_takes_it(self):
        """D-235：准备时目录没有物料单位，电脑更新后来领：先等它读回目录，再核票面单位；认不出的要人选，不照写成箱。"""
        line = {"code": "P1", "name": "Tea", "qty": "24.00", "unit": "ชิ้น", "item_mode": "stock_sale"}
        payload = {"direction": "sales", "items": [line]}
        express = {"adapter": "express"}
        units = [{"code": "กล", "name": "กล่อง"}, {"code": "ชน", "name": "ชิ้น"}]
        old = {"reported_products": [{"code": "P1", "name": "Tea", "kind": "stock"}]}
        new = {"_catalog_version": "1.12.78", "reported_units": units, "reported_products": [
            {"code": "P1", "name": "Tea", "kind": "stock", "unit": "กล"}]}
        gate = lambda config, **more: self._gate(config, **{"payload": payload, "version": "1.12.78", "target": express, **more})
        for state in ("reading", "offline"):
            result, ensured = gate(old, state={"catalog_state": state})
            self.assertEqual((result["reason"], len(ensured)), ("waiting_masters", 1))
        self.assertEqual(gate(old, state={"catalog_state": "failed"})[0], {"manual": "cowork.masters.failed"})
        self.assertEqual(gate(old, state={"state": "ready"}), (None, [("CONN", "k1")]))          # 新版刚读过也没有：不一直等
        for target in (express, {**express, "automation": {"class": "A"}}, {**express, "automation": {"class": "A"}, "catalog_judged": True}):                       # 没人在场的自动推同样核（用户 12-30）
            self.assertEqual(gate(new, target=target), ({"manual": "choice_needed:unit"}, []))
        self.assertEqual(gate(new, payload={**payload, "items": [{**line, "unit": "กล่อง"}]}), (None, []))
        packed = {**new, "reported_products": [{**new["reported_products"][0], "sale_unit": "ชน", "sale_factor": "12"}]}
        self.assertEqual(gate(packed), (None, []))                                               # 物料自己有这个包装：电脑写得对
        bought = {"direction": "purchase", "items": [{**line, "item_mode": "stock_item"}]}
        self.assertEqual(gate(new, payload=bought)[0], {"manual": "choice_needed:unit"})
        self.assertEqual(gate({**new, "_catalog_version": "partial:1.12.78"}, state={"catalog_state": "failed"})[0], {"manual": "cowork.masters.failed"})
        for state in ("reading", "offline"):                                                      # 主档从没读到过
            self.assertEqual(gate({}, state={"present": False, "state": state})[0]["reason"], "waiting_masters")
        created = {"code": "", "name": "Brand new", "qty": "1.00", "unit": "ถัง", "item_mode": "stock_item"}
        self.assertEqual(gate(new, payload={"direction": "purchase", "items": [created]}), (None, []))    # 新物料的单位题不在领单时拦
        self.assertEqual(gate(old, payload={**payload, "items": [{**line, "unit_code": "ชน"}]}), (None, []))  # 人选过单位的不用核
        for more in ({"version": "1.12.49"}, {"version": ""}, {"target": {**express, "catalog_judged": True}},
                     {"target": {"adapter": "mrerp"}},
                     {"payload": {**payload, "items": [{**line, "factor": "0.0833"}]}}, {"payload": {**payload, "items": [{**line, "unit": ""}]}},
                     {"payload": {**payload, "items": [{**line, "item_mode": "expense"}]}}):
            with self.subTest(more=more):
                self.assertEqual(gate(old, **more), (None, []))

    def test_the_masters_gate_asks_a_person_to_pick_among_several_parties_of_one_tax_id(self):
        pending = [{"direction": "purchase", "tax": "0105599210021"}]
        several = {"reported_accounts": [{"code": "1100"}], "reported_customers": [],
                   "reported_suppliers": [{"code": "S1", "tax_id": "0105599210021", "branch": "00000"},
                                          {"code": "S2", "tax_id": "0105599210021", "branch": "00001"}]}
        self.assertEqual(self._gate(several, unread=ALL, pending=pending, payload={"lines": [{"acc": "1100"}]})[0],
                         {"manual": "choice_needed:party"})
        one = {**several, "reported_suppliers": several["reported_suppliers"][:1]}
        self.assertEqual(self._gate(one, unread=ALL, pending=pending, payload={"lines": [{"acc": "1100"}]})[0], None)

    def test_a_walk_in_sale_queued_before_the_customers_were_read_is_settled_when_the_computer_claims_it(self):
        """12-23：散客单在客户表没读到、电脑离线时照旧排队；读回后自己接着判：唯一的散客档就写，没有或有几个转人工选一次；还没读回继续等。"""
        pending = [{"direction": "sales", "tax": "walkin"}]
        read = lambda *rows: {"reported_accounts": [{"code": "1100"}], "reported_suppliers": [], "reported_customers": [{"code": "C-9", "name": "Somchai"}, *rows]}
        payload = {"lines": [{"acc": "1100"}], "customer": {"code": "เงินสด", "name": "เงินสด"}}
        own, named, other = {"code": "เงินสด", "name": "เงินสด"}, {"code": "K-1", "name": "ขายสด"}, {"code": "K-2", "name": "ลูกค้าทั่วไป"}
        for rows, expected in (([own], None), ([named], {"manual": "choice_needed:party"}), ([], {"manual": "choice_needed:party"}), ([other], {"manual": "choice_needed:party"}),
                               ([own, named], None), ([named, {"code": "K-3", "name": "เงินสด"}], {"manual": "choice_needed:party"})):
            with self.subTest(rows=rows):
                self.assertEqual(self._gate(read(*rows), unread=ALL, pending=pending, payload=payload)[0], expected)
        day = [{**pending[0], "day": True}]  # 收银日汇总（D-54）：没有散客档的照新建
        self.assertEqual(self._gate(read(), pending=day, payload=payload)[0], None)
        for rows in ([other], [{"code": "G-2", "name": "เงินสดหน้าร้าน"}]):
            self.assertEqual(self._gate(read(*rows), pending=day, payload=payload)[0], {"manual": "choice_needed:party"}, rows)
        self.assertEqual(self._gate({}, pending=pending, state={"state": "offline"})[0]["reason"], "waiting_masters")
        self.assertEqual(self._gate({}, pending=pending, state={"state": "failed"})[0], {"manual": "cowork.masters.failed"})

    # ---- 12-15 b：同一请求号回放出走不通的旧准备，换派生号重新准备 ----

    def _retire(self, row, superseded=False, attempts=()):
        with mock.patch.object(self.ledger, "_authorize", lambda context: self.loaded), \
                mock.patch.object(self.ledger, "_history", lambda context: Record()), \
                mock.patch.object(self.ledger, "_record", lambda name, context: row), \
                mock.patch.object(self.ledger, "_supersede_pristine",
                                  lambda r, context, loaded: self.superseded.append(context.account_key) or superseded):
            self.older = list(attempts)
            return self.ledger.retire_replayed(self.context, row.name)

    def test_a_replayed_preparation_that_never_went_out_and_no_longer_works_is_replaced(self):
        self.superseded = []
        base = dict(name="CWP-1", actor=ME, account_key="k9", fence=0, active_attempt=None, result_unknown=0)
        self.assertTrue(self._retire(Record(base, status="cancelled")))
        self.assertTrue(self._retire(Record(base, status="prepared"), superseded=True))
        self.assertFalse(self._retire(Record(base, status="prepared"), superseded=False))   # 还能确认：照旧回放
        self.assertEqual(self.superseded, ["k9", "k9"])     # 按这条记录自己的账套判

    def test_a_record_that_went_out_is_never_replaced(self):
        # 主会话 12-15：电脑已领走而回执没回来（结果不明）绝不替换，同一张同一意图不写两次
        self.superseded = []
        base = dict(name="CWP-1", actor=ME, account_key="k1", fence=0, active_attempt=None, result_unknown=0)
        for row in (Record(base, status="pending"), Record(base, status="leased", fence=1, active_attempt="A1"),
                    Record(base, status="manual", result_unknown=1, fence=1),
                    Record(base, status="manual", result_unknown=1),
                    Record(base, status="success", fence=1), Record(base, status="prepared", fence=1),
                    Record(base, status="cancelled", active_attempt="A1")):
            with self.subTest(row=row):
                self.assertFalse(self._retire(row, superseded=True))
        self.assertFalse(self._retire(Record(base, status="cancelled"), attempts=[("CWPA-1",)]))  # 有过写入尝试
        self.assertEqual(self.superseded, [])
        with self.assertRaises(_Fail):
            self._retire(Record(base, status="cancelled", actor=OTHER))

    def test_the_successor_key_is_fixed_by_the_key_and_the_record(self):
        first = self.ledger.successor_key("k", "CWP-1")
        self.assertEqual(first, self.ledger.successor_key("k", "CWP-1"))      # 连点两下同一个号
        self.assertNotEqual(first, self.ledger.successor_key("k", "CWP-2"))
        self.assertNotEqual(first, self.ledger.successor_key("k2", "CWP-1"))
        self.assertEqual(len(first), 64)

    def test_the_writer_scope_freezes_scheme_two_and_the_content_key(self):
        self.assertEqual(self.ledger.writer_scope("CONN", "k1"),
                         {"lock_scheme": LOCK_SCHEME, "company_key": "0105|00000|2026-01-01"})
        self.assertEqual(self.ledger.writer_scope("CONN", "none")["company_key"], "")

    def test_scheme_two_still_waits_for_an_older_record_of_the_same_account_set(self):
        row = Record(name="CWP-2", connection="CONN", account_key="k1", workspace="WS")
        self.assertFalse(self.ledger._older_writer(row, {"lock_scheme": None}))
        self.assertEqual(self.sql, [])  # v1 记录：endpoint 锁本来就串行，不查
        self.older = [("CWP-1",)]
        self.assertTrue(self.ledger._older_writer(row, {"lock_scheme": LOCK_SCHEME}))
        query, values = self.sql[-1]
        self.assertIn("r.status='leased'", query)
        self.assertNotIn("result_unknown", query)  # 只让着正在写的，结果不明的不挡（用户 12-26）
        self.assertTrue(query.endswith("FOR UPDATE"))
        self.assertEqual(values, ("CONN", "k1", "CWP-2"))

    def test_scheme_two_also_waits_for_an_open_record_of_the_same_company_by_the_current_registration(self):
        # 第 3 批审查 6：冻结的公司锁为空（准备时登记没有内容键）或部署前的 v1 记录（本来没有公司锁）时，按这份账套现在
        # 登记的内容键再核一次同工作空间里正在写的记录；别的连接的记录不加锁读
        row = Record(name="CWP-2", connection="CONN", account_key="k1", workspace="WS")
        answers = iter([[], [("CWP-OTHER-COPY",)]])
        self.ledger.frappe.db.sql = lambda q, values=(), as_dict=False: (
            self.sql.append((" ".join(q.split()), values)) or next(answers))
        self.assertTrue(self.ledger._older_writer(row, {"lock_scheme": LOCK_SCHEME, "company_key": ""}))
        query, values = self.sql[-1]
        self.assertIn("a.content_key=%s", query)
        self.assertFalse(query.endswith("FOR UPDATE"))
        self.assertEqual(values, ("WS", "0105|00000|2026-01-01", "CWP-2"))
        # 登记没有内容键：只按账套键核
        self.sql.clear()
        self.registered["k1"] = {"content_key": ""}
        self.ledger.frappe.db.sql = lambda q, values=(), as_dict=False: self.sql.append((q, values)) or []
        self.assertFalse(self.ledger._older_writer(row, {"lock_scheme": LOCK_SCHEME}))
        self.assertEqual(len(self.sql), 1)

    def test_a_look_before_the_lease_reads_the_locks_without_locking(self):
        target = self.target(lock_scheme=LOCK_SCHEME, company_key="0105|00000|2026-01-01")
        self.values.update({("CWP-1", "target_json"): json.dumps(target), ("CWP-1", "connection"): "CONN",
                            ("CWP-1", "account_key"): "k1", ("CWP-1", "workspace"): "WS"})
        self.older = [("LOCK",)]
        self.assertTrue(self.ledger.lock_busy("CWP-1", context=self.context))
        query, values = self.sql[-1]
        self.assertIn("COALESCE(holder,'')<>''", query)
        self.assertEqual(len(values[0]), 2)  # 账套锁 + 公司锁
        self.assertFalse(any(q.endswith("FOR UPDATE") for q, _ in self.sql))
        self.older = []
        self.assertFalse(self.ledger.lock_busy("CWP-1", context=self.context))
        self.assertFalse(self.ledger.lock_busy("CWP-NONE", context=self.context))

    def test_a_moved_computer_takes_over_its_frozen_scheduled_jobs_and_a_retired_ones_go_to_people(self):
        """10-16 审查：定时任务的单冻结了读文件夹的电脑（``route_device``）。同一台电脑的旧记录改挂到新记录时（1.6 升 1.7.0
        就会走到），这条连接上还没写完的跟过去，新记录领得到；电脑退役（移除、旧电脑密钥用完）时，还在排队的转人工
        （``push.no_writer``），不永远排着。先不加锁挑（``route_device`` 没有索引），再按主键逐张锁住复核。"""
        rows = {"CWP-1": Record(name="CWP-1", connection="CONN", route_device="OLD", status="pending", revision=2),
                "CWP-2": Record(name="CWP-2", connection="CONN", route_device="OLD", status="leased", revision=1),
                "CWP-3": Record(name="CWP-3", connection="CONN", route_device="OTHER", status="pending", revision=1),
                "CWP-4": Record(name="CWP-4", connection="CONN", route_device="OLD", status="success", revision=5)}
        self.older = [(name,) for name in rows]
        rerouted = []
        with mock.patch.object(self.ledger, "_current", side_effect=lambda doctype, name: rows[name]), \
                mock.patch.object(self.ledger.ledger_documents, "reroute", create=True,
                                  side_effect=lambda row, device: rerouted.append((row.name, device))
                                  or row.update(route_device=device)):
            self.assertEqual(self.ledger.reroute("CONN", "OLD", "NEW"), 2)
            self.assertEqual(self.ledger.reroute("CONN", "SAME", "SAME"), 0)
        self.assertEqual(rerouted, [("CWP-1", "NEW"), ("CWP-2", "NEW")])
        self.assertEqual((rows["CWP-1"].revision, rows["CWP-1"].status), (3, "pending"))  # 只换这一列，不改状态
        query, values = self.sql[-1]
        self.assertNotIn("FOR UPDATE", query)
        self.assertEqual(values, ("OLD", ("prepared", "pending", "leased"), "CONN"))
        rows = {"CWP-5": Record(name="CWP-5", route_device="GONE", status="pending", result_unknown=0),
                "CWP-6": Record(name="CWP-6", route_device="GONE", status="pending", result_unknown=1),
                "CWP-7": Record(name="CWP-7", route_device="ELSE", status="pending", result_unknown=0)}
        self.older = [(name,) for name in rows]
        saved = []
        with mock.patch.object(self.ledger, "_current", side_effect=lambda doctype, name: rows[name]), \
                mock.patch.object(self.ledger, "_save_record", side_effect=lambda row, t, **k: saved.append(row.name)):
            self.assertEqual(self.ledger.release_route("GONE"), 1)
            self.assertEqual(self.ledger.release_route(""), 0)
        self.assertEqual(saved, ["CWP-5"])
        self.assertEqual((rows["CWP-5"].status, rows["CWP-5"].reason), ("manual", "push.no_writer"))
        self.assertEqual(rows["CWP-6"].status, "pending")  # 结果不明的不碰（另由人核对）
        query, values = self.sql[-1]
        self.assertNotIn("FOR UPDATE", query)
        self.assertEqual(values, ("GONE", ("pending",)))
        # 在一条连接上断开（没退役，12-22）：只转这条连接上的代录单；定时任务的等它重新连上
        operator = json.dumps({"entry_mode": "operator"})
        rows = {"CWP-8": Record(name="CWP-8", route_device="LEFT", status="pending", result_unknown=0, payload_json=operator),
                "CWP-9": Record(name="CWP-9", route_device="LEFT", status="pending", result_unknown=0, payload_json="{}"),
                "CWP-10": Record(name="CWP-10", route_device="LEFT", status="pending", result_unknown=1, payload_json=operator)}
        self.older = [(name,) for name in rows]
        with mock.patch.object(self.ledger, "_current", side_effect=lambda doctype, name: rows[name]), \
                mock.patch.object(self.ledger, "_save_record", side_effect=lambda row, t, **k: None):
            self.assertEqual(self.ledger.release_operators("CONN", "LEFT"), 1)
            self.assertEqual(self.ledger.release_operators("", "LEFT"), 0)
        self.assertEqual([(row.status, getattr(row, "reason", None)) for row in rows.values()][0], ("manual", "push.no_writer"))
        self.assertEqual([rows["CWP-9"].status, rows["CWP-10"].status], ["pending", "pending"])
        self.assertEqual(self.sql[-1][1], ("LEFT", ("pending",), "CONN"))

    def test_payload_version_outdated_is_a_quarantine_reason(self):
        with self.assertRaisesRegex(_Fail, "push.native_request_invalid"):
            self.ledger.quarantine_pending("CWP-1", context=self.context, adapter=None, reason="anything")
        with mock.patch.object(self.ledger, "_receipt_scope", side_effect=_Fail("scoped")), \
                self.assertRaisesRegex(_Fail, "scoped"):
            self.ledger.quarantine_pending("CWP-1", context=self.context, adapter=None,
                                           reason="payload_version_outdated")

    def _confirm(self, target, **extra):
        row = Record(name="CWP-1", status="prepared", revision=1, result_unknown=0, actor=ME, confirmation_request=None,
                     account_key="k1", connection="CONN", entered_by=ME, **extra)
        self.values[("CWP-1", "target_json")] = json.dumps(target)
        saved = []
        with mock.patch.object(self.ledger, "_authorize", return_value=self.loaded), \
                mock.patch.object(self.ledger, "_history", return_value=Record(record_version=1)), \
                mock.patch.object(self.ledger, "_locks", return_value=[]), \
                mock.patch.object(self.ledger, "_record", return_value=row), \
                mock.patch.object(self.ledger, "_dispatch_record"), \
                mock.patch.object(self.ledger, "_dispatch_target") as dispatch, \
                mock.patch.object(self.ledger, "project", side_effect=lambda r: dict(r)), \
                mock.patch.object(self.ledger, "_save_record", side_effect=lambda r, t, **k: saved.append(t)):
            result = self.ledger.confirm("CWP-1", context=self.context, expected_revision=1, request_key="rk")
        self.confirmed = row
        return result, dispatch, saved

    def test_confirm_needs_no_key_only_one_of_the_entry_users_computers_that_reaches_the_account_set(self):
        result, dispatch, saved = self._confirm(self.target())
        self.assertEqual(result["status"], "pending")
        self.assertNotIn("queued_at", result)   # 没有 120 秒换手，不再记排队时刻
        self.assertEqual(len(saved), 1)
        self.assertEqual(dispatch.call_args.kwargs, {"mode": "confirm", "payload": {}})  # 带冻结载荷：资料换版只核本单用到的
        # 我的电脑都够不到、只有同事的够得到：照样排队（用户 11-17 定稿），谁写在领单时判，排队时不记写账人
        self.reach = {"k1": [B]}
        self.assertEqual(self._confirm(self.target())[0]["status"], "pending")
        self.assertFalse(getattr(self.confirmed, "writer", ""))
        # 能替写的人不能用这条连接：拒（push.no_writer：「没有可写入该账套的电脑」）
        self.lost.add(OTHER)
        with self.assertRaisesRegex(_Fail, "push.no_writer"):
            self._confirm(self.target())
        self.lost.clear()
        # 定时任务：按读文件夹的那台判，不看负责人自己的电脑
        self.assertEqual(self._confirm(self.target(), route_device=B)[0]["status"], "pending")
        self.reach = {"k1": [A]}
        with self.assertRaisesRegex(_Fail, "push.no_writer"):
            self._confirm(self.target(), route_device=B)
        self.reach = {}
        with self.assertRaisesRegex(_Fail, "push.no_writer"):
            self._confirm(self.target())
        self.reach = {"k1": [A]}
        with self.assertRaisesRegex(_Fail, "push.native_target_changed"):
            self._confirm(self.target(version=1))

    def test_lease_records_which_computer_writes_and_why(self):
        row = Record(name="CWP-1", status="pending", result_unknown=0, fence=0, workspace="WS", client="",
                     connection="CONN", binding_generation=0, payload_json='{"a": 1}', target_json="{}")
        self.values[("CWP-1", "target_json")] = json.dumps(self.target(lock_scheme=LOCK_SCHEME))
        self.values[("CWP-1", "payload_json")] = '{"lines": [{"acc": "1100"}]}'
        adapter = self.ledger.trusted_adapter_context("CONN", "companion:x", 0, device=A, device_owner=OTHER,
                                                      route=rc.READER)
        made = []
        with mock.patch.object(self.ledger, "_dispatch_context", return_value=self.loaded), \
                mock.patch.object(self.ledger, "_dispatch_target", return_value=False) as dispatch, \
                mock.patch.object(self.ledger, "_locks", return_value=[]), \
                mock.patch.object(self.ledger, "_record", return_value=row), \
                mock.patch.object(self.ledger, "_dispatch_record"), \
                mock.patch.object(self.ledger, "_new", side_effect=lambda doctype, name, **v: made.append(v) or Record(
                    name=name, **v)), \
                mock.patch.object(self.ledger, "project", side_effect=lambda r: dict(r)), \
                mock.patch.object(self.ledger, "_save_record"):
            claim = self.ledger.lease("CWP-1", context=self.context, adapter=adapter)
            # 来领那台交给核对（按它的版本选是否盯着要新建的对方，12-14 G）
            self.assertEqual(dispatch.call_args.kwargs, {"mode": "lease", "payload": {"lines": [{"acc": "1100"}]},
                                                         "adapter": adapter})
            self.assertEqual((made[0]["device"], made[0]["device_owner"], made[0]["route"]), (A, OTHER, rc.READER))
            self.assertEqual((row.written_by_device, row.write_route), (A, rc.READER))
            self.assertTrue(claim["leased"])
            # 同一账套键上有正在写的别的记录：等（v2 不锁整条连接，旧单冻结的根可能不同）
            row.status = "pending"
            self.older = [("CWP-0",)]
            self.assertEqual(self.ledger.lease("CWP-1", context=self.context, adapter=adapter)["reason"], "waiting_lock")

    def test_a_job_returned_to_the_queue_waits_for_its_own_computers_again(self):
        row = Record(name="CWP-1", status="leased", wire_attempt=1, branch="legacy", failure_count=0, fence=1)
        attempt = Record(status="leased")
        self.values[("CWP-1", "target_json")] = json.dumps(self.target(lock_scheme=LOCK_SCHEME))
        adapter = self.ledger.trusted_adapter_context("CONN", "companion:x", 0)
        with mock.patch.object(self.ledger, "_receipt_scope"), \
                mock.patch.object(self.ledger, "_locks", return_value=[]), \
                mock.patch.object(self.ledger, "_record", return_value=row), \
                mock.patch.object(self.ledger, "_attempt", return_value=attempt), \
                mock.patch.object(self.ledger, "project", side_effect=lambda r: dict(r)), \
                mock.patch.object(self.ledger, "_save_record"):
            result = self.ledger.ack("CWP-1", context=self.context, adapter=adapter, fence=1, attempt_token="t",
                                     success=False, outcome="waiting_lock",
                                     error="[ERR_ACCOUNT_UID_MISMATCH] folder id differs")
        self.assertEqual(result["status"], "pending")
        self.assertNotIn("queued_at", row)   # 没有换手计时：退回排队后照旧只等它自己的电脑

    def _half(self, meta, *, outcome="waiting_lock", attempt=None, row=None, error="[OPERATOR_NETWORK_DOWN] network_down"):
        """代录断网回执走一遍真 ``ack``：回 (给电脑的结果, 记录, 尝试, 锁)。"""
        row = row or Record(name="CWP-1", status="leased", wire_attempt=1, branch="legacy", failure_count=0, fence=1, result_unknown=0,
                            written_by_device=A, active_attempt="AT", reason="")
        attempt = attempt or Record(status="leased", fence=1)
        lock = Record(name="LOCK", holder="CWP-1", holder_fence=int(row.fence))
        self.values[("CWP-1", "target_json")] = json.dumps(self.target(lock_scheme=LOCK_SCHEME))
        adapter = self.ledger.trusted_adapter_context("CONN", "companion:x", 0)
        with mock.patch.object(self.ledger, "_receipt_scope"), \
                mock.patch.object(self.ledger, "_locks", return_value=[lock]), \
                mock.patch.object(self.ledger, "_record", return_value=row), \
                mock.patch.object(self.ledger, "_attempt", return_value=attempt), \
                mock.patch.object(self.ledger, "project", side_effect=lambda r: dict(r)), \
                mock.patch.object(self.ledger, "_save_record") as saved:
            result = self.ledger.ack("CWP-1", context=self.context, adapter=adapter, fence=int(row.fence), attempt_token="t", success=False,
                                     outcome=outcome, error=error, meta=meta)
        self.saves = saved.call_count
        return result, row, attempt, lock

    def test_an_operator_document_cut_off_half_way_frees_the_book_and_goes_back_only_to_its_own_computer(self):
        """12-22：代录录明细时服务器断了（``meta.operator.maybe_written``）：同租约过期——结果不明，放开写者锁（用户 12-26），只重发给原电脑。"""
        half = {"operator": {"batch": "b1", "maybe_written": True}}
        for outcome, status in (("waiting_lock", "pending"), ("needs_review", "manual")):
            with self.subTest(outcome=outcome):
                result, row, attempt, lock = self._half(half, outcome=outcome)
                self.assertEqual((row.status, row.result_unknown, row.reason), ("manual", 1, self.ledger.UNKNOWN_REASON))
                self.assertEqual((attempt.status, lock.holder, self.saves), ("unknown", None, 1))
                self.assertTrue(result["kept_unknown"])
                reply = queue_contracts.ack_response(result)      # 回给电脑的照这一轮本来的结论
                self.assertEqual((reply["status"], reply["stage"]), (status, outcome))
                with mock.patch.object(self.ledger, "lost_attempts", return_value=1):
                    self.assertTrue(self.ledger.redeliverable(row, A))
                    self.assertFalse(self.ledger.redeliverable(row, B))
                again, *_ = self._half(half, outcome=outcome, row=row, attempt=attempt)   # 回执重发：不再动
                self.assertEqual((queue_contracts.ack_response(again)["status"], self.saves), (status, 0))

    def _wrote(self, wrote, *, row=None, attempt=None, first="k1", checked=False, kept=False, payload=None, sent=""):
        """代录报写成了（``wrote``：回执说录进了哪本的本机写法）：真 ``ack``，这张要写的是 k1。``first``：这个任务在这台第一次录的是哪本，
        ``kept`` 真 = 只在推送记录里有（缓存清空了、部署前录的）；``sent``：派单时发给它的写法。"""
        payload = payload or {"entry_mode": "operator", "operator": {"batch": {"id": "T1"}}}
        row = row or Record(name="CWP-1", status="leased", wire_attempt=1, branch="legacy", failure_count=0, fence=1, result_unknown=0, history="H-1",
                            written_by_device=A, active_attempt="AT", reason="", connection="CONN", account_key="k1", payload_json=json.dumps(payload))
        attempt = attempt or Record(name="AT", status="leased", fence=1)
        lock = Record(name="LOCK", holder="CWP-1", holder_fence=1)
        self.values[("CWP-1", "target_json")] = json.dumps(self.target(lock_scheme=LOCK_SCHEME))
        paths = {r"S:\A": "k1", r"S:\B": "k2"}
        notes = {"first_book": "" if kept else first, "sent_book": sent}
        cache = types.SimpleNamespace(get=lambda key: next((value.encode() for name, value in notes.items() if name in key and value), None), set=lambda *a, **k: None)
        text = json.dumps(payload)
        earlier = [Record(payload="{}", book="k9"), Record(payload=text.replace('"T1"', '"T10"'), book="k8"),   # 直写的、别的任务的不算
                   *([Record(payload=text, book=first)] if first else []), Record(payload=text, book="k1")]
        with mock.patch.object(self.ledger.frappe, "get_all", lambda *a, **k: earlier, create=True), mock.patch.multiple(self.ledger, _receipt_scope=mock.Mock(), _locks=mock.Mock(return_value=[lock]), _record=mock.Mock(return_value=row),
                                 _attempt=mock.Mock(return_value=attempt), project=lambda r: dict(r), _save_record=mock.DEFAULT, _merge_new_masters=mock.Mock(),
                                 _checked_by_person=mock.Mock(return_value=checked), _written_check=mock.Mock(return_value=None),
                                 completion=mock.Mock()) as made, \
                mock.patch.object(self.ledger.account_pool, "canonical", lambda connection, device, path: paths.get(path, ""), create=True), \
                mock.patch.object(self.ledger.account_pool, "writable_reach", lambda connection, device: dict.fromkeys(getattr(self, "reported", ("k1", "k2"))), create=True), \
                mock.patch.object(self.ledger.written_book.frappe, "cache", cache, create=True), \
                mock.patch.object(self.ledger.written_book.frappe, "local", types.SimpleNamespace(site="s"), create=True), \
                mock.patch.object(self.ledger.frappe, "log_error", mock.Mock(), create=True):
            result = self.ledger.ack("CWP-1", context=self.context, adapter=self.ledger.trusted_adapter_context("CONN", "companion:x", 0), fence=1,
                                     attempt_token="t", success=True, express_docnum="HP0000334",
                                     meta={"operator": {"batch": "T1", **({"account_dir": wrote} if wrote else {})}})
        self.saves = made["_save_record"].call_count
        return result, row, attempt, lock

    def test_a_document_operated_into_the_other_account_set_is_not_a_success(self):
        """D-252（12-29 真机）：停止、换账套、继续，后两张录进了第一本，两端都报成功。同 ERP `test_cc_desktop_channel`。"""
        for wrote, first, good in ((r"S:\A", "k2", True), (None, "k1", True), (None, "", True), (r"Q:\?", "k1", True),
                                   (r"S:\B", "k1", False), (r"S:\B", "", False), (None, "k2", False), (r"Q:\?", "k2", False)):
            with self.subTest(wrote=wrote, first=first):
                kept = self._wrote(wrote, first=first, kept=True)[1]   # 缓存清空了（部署）、部署前录的：查推送记录，结论一样
                self.assertEqual(kept.status, "success" if good else "manual")
                result, row, attempt, lock = self._wrote(wrote, first=first)
                if good:
                    self.assertEqual((row.status, row.external_docnum), ("success", "HP0000334"))
                    continue
                self.assertEqual((row.status, row.result_unknown, row.reason, attempt.status, lock.holder), ("manual", 1, self.ledger.WROTE_ELSEWHERE, "unknown", None))
                self.assertFalse(getattr(row, "external_docnum", None))
                self.assertEqual(json.loads(attempt.response_json)["meta"]["wrote_elsewhere"], {"book": wrote or "", "docnum": "HP0000334", "absent": wrote == r"S:\B"})
                self.assertTrue(result["kept_unknown"])
                self.assertEqual(queue_contracts.ack_response(result)["status"], "success")   # 电脑那边照常收尾，不重录
                with mock.patch.object(self.ledger, "lost_attempts", return_value=1):
                    self.assertFalse(self.ledger.redeliverable(row, A))                        # 直接问人，不再交给电脑
                self._wrote(wrote, first=first, row=row, attempt=attempt)                      # 回执重发：不再动
                self.assertEqual((row.status, self.saves), ("manual", 0))

    def test_the_first_account_set_is_the_earliest_one_this_computer_was_given(self):
        """同 ERP：第一本 = 这条连接上这台电脑领过的最早那条，别的电脑、别的连接、别的任务的都不算。"""
        text = lambda task: json.dumps({"entry_mode": "operator", "operator": {"batch": {"id": task}}})  # noqa: E731
        table = [("CONN", B, "T1", "k9", 1), ("OTHER", A, "T1", "k8", 2), ("CONN", A, "T1", "k1", 4), ("CONN", A, "T1", "k2", 5), ("CONN", A, "T2", "k7", 3)]

        def get_all(_doctype, filters, fields, order_by, limit_page_length):
            rows = [Record(connection=c, written_by_device=d, payload_json=text(t), account_key=k, created_at=at) for c, d, t, k, at in table]
            rows = [row for row in rows if all(getattr(row, key) == value for key, value in filters.items() if not isinstance(value, list))
                    and filters["payload_json"][1].strip("%") in row.payload_json]
            rows.sort(key=lambda row: row.created_at, reverse=order_by.endswith("desc"))
            return [Record(payload=row.payload_json, book=row.account_key) for row in rows[:limit_page_length]]

        with mock.patch.object(self.ledger.frappe, "get_all", get_all, create=True):
            for device, task, book in ((A, "T1", "k1"), (B, "T1", "k9"), (A, "T2", "k7"), (A, "T9", "")):
                with self.subTest(device=device, task=task):
                    self.assertEqual(self.ledger.first_book("CONN", device)(task), book)

    def test_a_document_already_in_the_other_account_set_is_asked_about_once(self):
        """同 ERP：在原来那本已经录过、CC 没有再录的，记结果不明、写明在哪本，不给点了又原样拦一次的【继续】。"""
        operator = json.dumps({"entry_mode": "operator", "operator": {"batch": {"id": "T1"}}})
        whole = {"account_dir": r"S:\A", "docnum": "HP0000334"}
        for there, payload, asked in ((whole, operator, True), ({"account_dir": r"S:\A"}, operator, False), (None, operator, False), (whole, "{}", False)):
            with self.subTest(there=there, payload=payload):
                row = Record(name="CWP-1", status="leased", wire_attempt=1, branch="legacy", failure_count=0, fence=1, result_unknown=0, history="H-1", connection="CONN",
                             account_key="k2", written_by_device=A, active_attempt="AT", reason="", payload_json=payload)
                with mock.patch.object(self.ledger.frappe, "log_error", mock.Mock(), create=True), mock.patch.object(self.ledger, "_written_earlier"), \
                        mock.patch.object(self.ledger.account_pool, "canonical", lambda connection, device, path: {r"S:\A": "k1"}.get(path, ""), create=True), \
                        mock.patch.object(self.ledger.account_pool, "writable_reach", lambda connection, device: {"k1": 1, "k2": 1}, create=True):
                    result, row, _attempt, _lock = self._half({"operator": {"batch": "T1", **({"written_in": there} if there else {})}}, outcome="needs_review", row=row,
                                                              error="[OPERATOR_COMPANY_MISMATCH] already entered")
                self.assertEqual((row.status, row.reason == self.ledger.WROTE_ELSEWHERE), ("manual", asked))
                if asked:
                    reply = queue_contracts.ack_response(result)
                    self.assertEqual((reply["status"], reply["stage"]), ("manual", "needs_review"))
                    self.assertEqual(self.ledger.written_book.told(json.loads(row.response_json)["meta"]), {"docnum": "HP0000334", "book": r"S:\A", "absent": True})

    def test_what_a_person_is_told_about_the_document_in_the_other_account_set(self):
        """两产品的 ``status`` 都从存下的回执取：单号与账套写目录的最后两级；说不全的不写。"""
        told = self.ledger.written_book.told
        for book, said in (("\\\\srv\\d$\\ACCOUNT\\69EXP\\TEST", "69EXP\\TEST"), ("S:\\69EXP\\TEST\\", "69EXP\\TEST"), ("S:/69EXP/TEST", "69EXP\\TEST")):
            self.assertEqual(told({"wrote_elsewhere": {"book": book, "docnum": "HP1"}}), {"docnum": "HP1", "book": said, "absent": False})
        noted = self.ledger.written_book.noted   # 要写的那本里也留着没录完的：不说没有（同 ERP）
        for unsure in (False, True):
            meta = {"operator": {"written_in": {"account_dir": r"S:\B", "docnum": "HP1", **({"unsure": True} if unsure else {})}}}
            self.assertEqual(noted(meta, "", "k1", lambda path: "k2", lambda: True)["absent"], not unsure)
        for found in ({}, None, {"wrote_elsewhere": {"book": "", "docnum": "HP1"}}, {"wrote_elsewhere": {"book": "S:\\A", "docnum": ""}}, {"wrote_elsewhere": "x"}):
            self.assertEqual(told(found), {})
        _result, row, _attempt, _lock = self._wrote(r"S:\B")
        self.assertEqual(told(json.loads(row.response_json)["meta"]), {"docnum": "HP0000334", "book": r"S:\B", "absent": True})   # 票上那条记录就取得到
        self.reported = ("k2",)   # 领单后文件号变了，要写的那个键电脑已不报：认出的「另一本」可能就是它，不说没有
        _result, row, _attempt, _lock = self._wrote(r"S:\B")
        self.assertFalse(told(json.loads(row.response_json)["meta"])["absent"])

    def test_the_way_the_account_set_was_written_when_it_was_handed_over_still_counts(self):
        """领单以后心跳报上文件号、规范键变了：回执说的正是派单时发给它的那个写法，就是要写的那本。"""
        self.assertEqual(self._wrote(r"S:\B", first="k2", sent="s:/b/")[1].status, "success")
        self.assertEqual(self._wrote(r"S:\B", first="k2", sent=r"S:\A")[1].status, "manual")

    def test_operating_mrerp_has_no_account_set_on_the_computer_to_compare(self):
        other = {"entry_mode": "operator", "operator": {"batch": {"id": "T1"}, "target": "mrerp"}}
        self.assertEqual(self._wrote(r"S:\B", first="k2", payload=other)[1].status, "success")

    def test_a_person_who_checked_is_not_overruled_by_a_document_in_the_other_account_set(self):
        row = Record(name="CWP-1", status="manual", result_unknown=0, reason="", fence=1, wire_attempt=1, branch="legacy", failure_count=0, history="H-1", connection="CONN",
                     account_key="k1", written_by_device=A, active_attempt="AT", payload_json=json.dumps({"entry_mode": "operator", "operator": {"batch": {"id": "T1"}}}))
        for status in ("finished", "unknown"):
            self._wrote(r"S:\B", row=row, attempt=Record(name="AT", status=status, fence=1), checked=True)
            self.assertEqual((row.status, self.saves), ("manual", 0), status)

    def test_a_half_document_waiting_for_the_book_rests_and_is_not_counted_as_lost(self):
        """录到一半的再派回原电脑时账套被占着 / 够不到：不占锁，歇够了才重发、不计次数（同别的等账套）。"""
        half = {"operator": {"maybe_written": True}}
        for error, waits in (("[ACCOUNT_BUSY_LOCKED] open", True), ("[ACCOUNT_WRITER_BUSY] busy", True),
                             ("[ACCOUNT_SET_UNREACHABLE] later", True), ("[OPERATOR_NETWORK_DOWN] network_down", False)):
            with self.subTest(error=error):
                _result, row, attempt, lock = self._half(half, error=error)
                self.assertEqual((row.status, row.result_unknown, attempt.status, lock.holder), ("manual", 1, "unknown", None))
                self.assertEqual(attempt.get("outcome"), "waiting_lock" if waits else None)
                self.assertEqual(json.loads(attempt.get("response_json") or "{}").get("meta", {}).get("waiting_for"),
                                 error[1:error.index("]")] if waits else None)   # 后面排着的据此说明在等什么
                self.assertIsNone(row.get("response_json"))
                self.values.update({("AT", key): attempt.get(key) for key in ("status", "outcome", "completed_at")})
                counted = []
                self.ledger.frappe.db.count = lambda doctype, filters: counted.append(filters) or 0
                self.assertEqual(self.ledger.redeliverable(row, A), not waits)
                self.assertEqual(counted[0]["outcome"], ["is", "not set"])
                if waits:
                    self.values[("AT", "completed_at")] = attempt.completed_at - timedelta(seconds=31)
                    self.assertTrue(self.ledger.redeliverable(row, A))

    def _unknown(self, holder, *, status="manual"):
        """结果不明的 CWP-1 与它要的那把锁（此刻归 ``holder``）。"""
        row = Record(name="CWP-1", status=status, result_unknown=int(status == "manual"), reason=self.ledger.UNKNOWN_REASON, fence=1, wire_attempt=0,
                     branch="legacy", failure_count=0, workspace="WS", client="", connection="CONN", account_key="k1", binding_generation=0,
                     payload_json="{}", target_json="{}", written_by_device=A, active_attempt="AT", document_key="D")
        return row, Record(name="LOCK", holder=holder, holder_fence=7 if holder else 0)

    def _again(self, row, lock, *, version="", redeliver=True):
        self.values[("CWP-1", "target_json")] = json.dumps(self.target(lock_scheme=LOCK_SCHEME))
        self.values[("CWP-1", "payload_json")] = "{}"
        adapter = self.ledger.trusted_adapter_context("CONN", "companion:x", 0, device=A, version=version)
        with mock.patch.multiple(self.ledger, _dispatch_context=mock.Mock(return_value=self.loaded), _dispatch_target=mock.Mock(return_value=()),
                                 _locks=mock.Mock(return_value=[lock]), _record=mock.Mock(return_value=row), _dispatch_record=mock.Mock(),
                                 redeliverable=mock.Mock(return_value=True), _current=mock.Mock(return_value=Record(status="unknown", fence=1, started_at=getattr(self, "started", None))),
                                 _new=lambda doctype, name, **v: Record(name=name, **v), project=lambda r: dict(r), _save_record=mock.Mock()):
            self.saves = self.ledger._save_record
            return self.ledger.lease("CWP-1", context=self.context, adapter=adapter, redeliver=redeliver)

    def test_an_unknown_write_sent_back_takes_the_book_again_or_waits_for_the_one_being_written(self):
        """结果不明的放开了锁（用户 12-26）：重发给原电脑时重新取；别的单正写着就等它，仍是结果不明，不抢、不改成问人。"""
        row, lock = self._unknown("CWP-9")
        got = self._again(row, lock)
        self.assertEqual((got["leased"], got["reason"]), (False, "waiting_lock"))
        self.assertEqual((row.status, row.result_unknown, row.fence, lock.holder, lock.holder_fence), ("manual", 1, 1, "CWP-9", 7))
        self.older = [("CWP-8",)]                      # 锁空着，按账套键核到别的在写
        row, lock = self._unknown(None)
        self.assertEqual(self._again(row, lock)["reason"], "waiting_lock")
        self.older = []
        for holder in (None, "CWP-1"):                 # 空着的；升级前留在它名下的
            row, lock = self._unknown(holder)
            self.assertTrue(self._again(row, lock)["leased"])
            self.assertEqual((row.status, row.result_unknown, row.fence, lock.holder, lock.holder_fence), ("leased", 0, 2, "CWP-1", 2))
        row, lock = self._unknown("CWP-9", status="leased")   # 还领取中的，锁必须在它名下
        with self.assertRaises(self.ledger.LeaseUnavailable):
            self._again(row, lock)

    def test_an_unknown_write_sent_back_or_a_new_one_asks_for_the_units_with_the_version_of_the_computer(self):
        """D-235：重发的也核票面单位。要等目录就等着，仍是结果不明；认不出单位的不重发、改问人写没写进去，不当成没写过的让人再推。"""
        for held, status, minutes, waits in (("waiting_masters", "manual", 90, True), ("waiting_masters", "leased", 90, True),
                                             ("choice_needed:unit", "manual", 5, False), ("cowork.masters.failed", "manual", 5, True), ("cowork.masters.failed", "leased", 5, True),
                                             ("cowork.masters.failed", "leased", 31, False)):   # 读不到的最多等半小时
            with self.subTest(held=held, status=status, minutes=minutes):
                self.started = self.ledger.now_utc() - timedelta(minutes=minutes)
                row, lock = self._unknown("CWP-1", status=status)
                lock.holder_fence = 1
                gate = mock.Mock(return_value=held)
                with mock.patch.object(self.ledger, "_catalog_gate", gate):
                    if waits:
                        got = self._again(row, lock, version="1.12.78")
                        self.assertEqual((got["leased"], got["reason"]), (False, "waiting_masters"))
                    else:
                        with self.assertRaises(self.ledger.DispatchRejected):
                            self._again(row, lock, version="1.12.78")
                self.assertEqual(gate.call_args.args[-1], "1.12.78")
                self.assertEqual(row.fence, 1)
                if waits:   # 等着时一律是结果不明、不占锁，后面的单照常写；仍只重发给原来那台
                    self.assertEqual((row.status, row.result_unknown, row.reason), ("manual", 1, self.ledger.UNKNOWN_REASON))
                    self.assertEqual(self.saves.call_count, 1 if status == "leased" else 0)   # 转了就要存下；已经是的不重复存
                    if status == "leased":
                        self.assertIsNone(lock.holder)
                else:
                    self.assertEqual(row.status, status)
        row, lock = self._unknown(None, status="pending")
        row.result_unknown = 0
        gate = mock.Mock(return_value={"leased": False, "reason": "waiting_masters"})
        with mock.patch.multiple(self.ledger, masters_gate=gate, _automation_human_only=mock.Mock(return_value=False),
                                 _automation_stale=mock.Mock(return_value=False), _automation_old_writer=mock.Mock(return_value=False)):
            self.assertFalse(self._again(row, lock, version="1.12.78", redeliver=False)["leased"])
        self.assertEqual(gate.call_args.kwargs["version"], "1.12.78")

    def test_a_book_no_longer_valid_on_the_connection_is_set_aside_not_left_failing_every_poll(self):
        line = {"code": "P1", "name": "Tea", "qty": "24.00", "unit": "ชิ้น", "item_mode": "stock_sale"}
        with mock.patch.object(self.ledger.account_pool, "facts", lambda *a: {}, create=True), \
                mock.patch.object(self.ledger.connections, "ensure_account_masters", create=True,
                                  side_effect=self.ledger.frappe.ValidationError("x")), \
                self.assertRaises(self.ledger.DispatchRejected):
            self.ledger.masters_gate(Record(name="CWP-1", connection="CONN", actor=ME), {"adapter": "express"}, self.context,
                                     payload={"direction": "sales", "items": [line]}, version="1.12.78")

    def test_a_late_receipt_or_a_person_settling_an_unknown_write_leaves_the_lock_of_the_one_being_written(self):
        for how in ("receipt", "person"):
            with self.subTest(how=how):
                row, lock = self._unknown("CWP-9")
                self.values[("CWP-1", "target_json")] = json.dumps(self.target(lock_scheme=LOCK_SCHEME))
                adapter = self.ledger.trusted_adapter_context("CONN", "companion:x", 0)
                attempt = Record(status="unknown", fence=1)
                with mock.patch.multiple(self.ledger, _receipt_scope=mock.Mock(), _history=mock.Mock(), _locks=mock.Mock(return_value=[lock]),
                                         _record=mock.Mock(return_value=row), _attempt=mock.Mock(return_value=attempt),
                                         _current=mock.Mock(return_value=attempt), _written_earlier=mock.Mock(), project=lambda r: dict(r),
                                         _save_record=mock.Mock(), _context=mock.Mock()), \
                        mock.patch.object(self.ledger.connections, "read_to_settle", create=True):
                    if how == "receipt":
                        self.ledger.ack("CWP-1", context=self.context, adapter=adapter, fence=1, attempt_token="t", success=False,
                                        outcome="needs_review", error="[X] no")
                    else:
                        self.ledger.resolve_unknown("CWP-1", context=self.context, entered=False)
                self.assertEqual((row.status, row.result_unknown, attempt.status), ("manual", 0, "finished"))
                self.assertEqual((lock.holder, lock.holder_fence), ("CWP-9", 7))

    def test_a_document_not_started_or_from_an_older_cc_desktop_goes_back_to_the_queue_as_before(self):
        for meta in ({"operator": {"batch": "b1"}}, {"operator": {"maybe_written": "yes"}}, None):
            with self.subTest(meta=meta):
                result, row, attempt, lock = self._half(meta)
                self.assertEqual((row.status, row.result_unknown, attempt.status, lock.holder), ("pending", 0, "finished", None))
                self.assertEqual(result["status"], "pending")

    def test_a_direct_write_that_may_already_be_in_the_book_is_kept_unknown_counted_and_only_for_its_own_computer(self):
        """A14（12-27）：直写回执说上一次留下的认不清（``meta.maybe_written`` 是对象）、要人处理：结果不明、放开写者锁、只重发给原电脑，
        每次都计一次，上次的单号留在这次尝试上。回执里的错误码就算是等账套那几个，只要结论是要人处理就照计。"""
        direct = {"maybe_written": {"docnum": "IV0000009", "why": "rows_moved", "extra": "x" * 500}}
        for outcome, error, status in (("needs_review", "[WRITE_UNDO_INCOMPLETE] not settled", "manual"),
                                       ("needs_review", "[ACCOUNT_BUSY_LOCKED] open", "manual")):
            with self.subTest(outcome=outcome, error=error):
                result, row, attempt, lock = self._half(direct, outcome=outcome, error=error)
                self.assertEqual((row.status, row.result_unknown, row.reason), ("manual", 1, self.ledger.UNKNOWN_REASON))
                self.assertEqual((attempt.status, attempt.get("outcome"), lock.holder, self.saves), ("unknown", None, None, 1))
                self.assertEqual(json.loads(attempt.response_json)["meta"]["maybe_written"], {"docnum": "IV0000009", "why": "rows_moved"})
                self.assertTrue(result["kept_unknown"])
                self.assertEqual(queue_contracts.ack_response(result)["status"], status)   # 回给电脑的照这一轮本来的结论
                self.values.update({("AT", key): attempt.get(key) for key in ("status", "outcome", "completed_at")})
                counted = []
                self.ledger.frappe.db.count = lambda doctype, filters: counted.append(filters) or len(counted)
                self.assertTrue(self.ledger.redeliverable(row, A))                 # 丢过 1 次：原电脑再领
                self.assertFalse(self.ledger.redeliverable(row, B))
                self.assertEqual((counted[0]["status"], counted[0]["outcome"]), ("unknown", ["is", "not set"]))   # 这一次算数
                self.ledger.frappe.db.count = lambda doctype, filters: self.ledger.MAX_REDELIVERIES
                self.assertFalse(self.ledger.redeliverable(row, A))                # 满上限：不再发，等人核对
                again, *_ = self._half(direct, outcome=outcome, error=error, row=row, attempt=attempt)   # 回执重发：不再动
                self.assertEqual((queue_contracts.ack_response(again)["status"], self.saves), (status, 0))

    def test_a_direct_unknown_that_is_only_waiting_for_the_book_rests_uncounted_and_stays_with_its_computer(self):
        """上次的写入程序还在跑 = 账套正忙（主会话 12-27）：电脑按「等账套」回、带着结果不明那一栏。同代录录到一半又在等账套：结果不明、
        只重发给原电脑，但这一次不计（记了「在等什么」与歇的起点），上次的单号照样留着。"""
        direct = {"maybe_written": {"docnum": "IV0000009", "why": "runner_running"}}
        result, row, attempt, lock = self._half(direct, outcome="waiting_lock", error="[ACCOUNT_BUSY_LOCKED] the earlier write is still running")
        self.assertEqual((row.status, row.result_unknown, row.reason), ("manual", 1, self.ledger.UNKNOWN_REASON))
        self.assertEqual((attempt.status, attempt.get("outcome"), lock.holder), ("unknown", "waiting_lock", None))
        meta = json.loads(attempt.response_json)["meta"]
        self.assertEqual((meta["maybe_written"], meta["waiting_for"]),
                         ({"docnum": "IV0000009", "why": "runner_running"}, "ACCOUNT_BUSY_LOCKED"))
        self.assertTrue(result["kept_unknown"])
        self.assertEqual(queue_contracts.ack_response(result)["status"], "pending")

    def test_a_refusal_whose_note_has_another_shape_goes_on_as_before(self):
        for meta in ({"maybe_written": True}, {"maybe_written": "IV0000009"}, {}):
            with self.subTest(meta=meta):
                result, row, attempt, lock = self._half(meta, error="[ACCOUNT_BUSY_LOCKED] open")
                self.assertEqual((row.status, row.result_unknown, attempt.status, lock.holder), ("pending", 0, "finished", None))
                self.assertNotIn("kept_unknown", result)

    def test_a_lost_write_sent_back_stays_unknown_until_its_computer_has_looked(self):
        """D-228：上一次结果不明、重发回原电脑的这一次，它还没去核就回「等账套」等：仍是结果不明、只重发给它，不回排队交给别的电脑。"""
        before = "CWPA-" + self.ledger.digest(["CWP-1", 1])[:48]
        self.values[(before, "status")] = "unknown"
        for outcome, error, rests in (("waiting_lock", "[ACCOUNT_SET_UNREACHABLE] later", True), ("waiting_lock", "[ACCOUNT_WRITER_BUSY] busy", True),
                                      ("waiting_lock", "[ERR_ACCOUNT_UID_MISMATCH] other folder", False),
                                      (None, "[NO_ACCOUNT_SELECTION] not registered", False), (None, "[ERR_PAYLOAD_VERSION] 31", False)):
            with self.subTest(error=error):
                row = Record(name="CWP-1", status="leased", wire_attempt=1, branch="legacy", failure_count=0, fence=2, result_unknown=0,
                             written_by_device=A, active_attempt="AT", reason="")
                result, row, attempt, lock = self._half(None, outcome=outcome, error=error, row=row, attempt=Record(status="leased", fence=2))
                self.assertEqual((row.status, row.result_unknown, row.reason), ("manual", 1, self.ledger.UNKNOWN_REASON))
                self.assertEqual((attempt.status, attempt.get("outcome"), lock.holder), ("unknown", "waiting_lock" if rests else None, None))
                self.assertTrue(result["kept_unknown"])

    def test_a_lost_write_its_computer_has_looked_at_or_a_settled_one_goes_on_as_before(self):
        name = "CWPA-" + self.ledger.digest(["CWP-1", 1])[:48]
        for before, error, status in (("unknown", "[DBF_WRITE_FAILED] rolled back", "pending"), ("unknown", "[PERIOD_LOCKED] closed", "manual"), ("unknown", "boom", "pending"),
                                      ("finished", "[NO_ACCOUNT_SELECTION] not registered", "manual"), ("finished", "boom", "pending")):
            with self.subTest(before=before, error=error):
                self.values[(name, "status")] = before
                row = Record(name="CWP-1", status="leased", wire_attempt=1, branch="legacy", failure_count=0, fence=2, result_unknown=0,
                             written_by_device=A, active_attempt="AT", reason="")
                with mock.patch.object(self.ledger, "_written_earlier"):
                    result, row, attempt, _lock = self._half(None, outcome=None, error=error, row=row, attempt=Record(status="leased", fence=2))
                self.assertEqual((row.status, row.result_unknown, attempt.status), (status, 0, "finished"))
                self.assertNotIn("kept_unknown", result)

    def test_an_mrerp_adapter_carries_no_computer(self):
        adapter = self.ledger.trusted_adapter_context("CONN", "server:mrerp", 0)
        self.assertEqual((adapter.device, adapter.device_owner, adapter.route), ("", "", ""))


# ── 池的状态（`companion.pool`）────────────────────────────────────────────────────


class PoolState(unittest.TestCase):
    """池的状态按人（第 51–53 条，用户 10-16）：只看替这件活干的电脑——他自己登录过 CC 的，或定时任务读文件夹的那台。"""

    def setUp(self):
        self.peers = {A: {"online": False, "payload_version": 1, "issuers": {ME}, "users": {ME}},
                      B: {"online": True, "payload_version": None, "issuers": {OTHER}, "users": {OTHER}}}
        self.valid = {ME, OTHER}
        self.reachers = {"s1": [A, B], "s2": [A], "s3": [B]}
        self.head = None
        frappe = types.ModuleType("frappe")
        frappe.get_doc = lambda doctype, name: Record(name=name, adapter=self.adapter, workspace="WS", client="")
        frappe.parse_json = json.loads
        frappe.session = types.SimpleNamespace(user=ME)

        def sql(q, values=(), as_dict=False):
            self.queries.append((q, values))
            if "MIN(r2.created_at)" in q and self.head:
                return [Record(name="CWP-1", account_key=values["keys"][0], payload_version=self.head)]
            return []

        frappe.db = types.SimpleNamespace(sql=sql, get_value=lambda *a, **k: "{}")
        self.adapter = "express"
        self.queries = []

        def writers(doc, key=None, *, peers=None):
            # 真判据在 `test_cowork_express_account_sets`；这里按同一口径给出，看 state 怎么用它
            devices = self.reachers.get(key, []) if key else {d for ds in self.reachers.values() for d in ds}
            return [d for d in sorted(devices) if d in peers and peers[d]["issuers"] & self.valid]

        self.lost = set()
        pool = types.SimpleNamespace(writers=writers, owned=account_pool_owned, stand_ins=stand_ins_of(writers, self.lost))
        credentials = types.SimpleNamespace(pool_peers=lambda c, now=None: self.peers)
        self.devices = types.SimpleNamespace(DOCTYPE="Cowork CC Desktop Device")
        heads = _load("pearnly_cowork.companion.queue_heads", APP / "companion/queue_heads.py",
                      {"frappe": frappe, "pearnly_core.cc_desktop.wire.route_contracts": rc})
        modules = {"frappe": frappe, "pearnly_cowork.connections.pool": pool,
                   "pearnly_cowork.connections.access": types.SimpleNamespace(require_connection=lambda doc, lock: None),
                   "pearnly_cowork.companion.credentials": credentials,
                   "pearnly_cowork.companion.devices": self.devices,
                   "pearnly_cowork.companion.queue_heads": heads}
        self.pool = _load("pearnly_cowork.companion._pool_under_test", APP / "companion/pool.py", modules)

    def test_an_account_set_reported_only_by_cloud_computers_is_cloud(self):
        # 12-22 代录不含云端：按电脑心跳报的连接类型判；有一台本地的、没挂电脑的旧密钥都算本地；没有云端电脑不查可达表
        frappe = self.pool.frappe
        self.pool.account_pool.REACH = "Cowork Express Reach"
        frappe.db.exists = lambda doctype, filters: None
        self.assertEqual((self.pool.cloud_places(), self.queries), (set(), []))
        frappe.db.exists = lambda doctype, filters: "CCD-X"
        frappe.db.sql = lambda q, values=(): [("C1", "a", "cloud"), ("C1", "a", "cloud"), ("C1", "b", "cloud"), ("C1", "b", ""), ("C2", "a", "")]
        self.assertEqual(self.pool.cloud_places(), {("C1", "a")})

    def state(self, key=None, user=ME, **kw):
        found = dict(self.pool.state("CONN", key, user=user, **kw))
        status = found.pop("status")  # 两产品同一张「状态 → 显示」（`route_contracts.writer_status`）：与其余几项一致
        self.assertEqual(status, rc.writer_status(**{k: found[k] for k in ("online", "writers_known", "computers",
                                                                          "needs_update")}))
        return found

    def test_my_own_computer_offline_and_a_colleagues_online_means_it_can_be_written_now(self):
        # 用户 11-17 定稿：我的电脑关着、同事够得到这本的电脑在线 → 由它替我写（在线，不再说「您的电脑离线」）；
        # 都关着 → 「电脑离线（仍可选）」，waiting_on 是在等的电脑（我的与能替我写的，哪台先上线谁写）
        self.peers[A]["label"] = "PC-ME"
        self.assertEqual(self.state("s1"), {"online": True, "writers_known": True, "needs_update": False,
                                            "computers": True})
        self.assertEqual(self.state("s2"), {"online": False, "writers_known": True, "needs_update": False,
                                            "computers": True, "waiting_on": ["PC-ME"]})  # 同事够不到 s2：只是离线
        self.peers[B]["online"] = False
        self.assertEqual(self.state("s1")["waiting_on"], ["CCD-B", "PC-ME"])  # 谁的电脑都不在线：离线，等先上线的
        self.lost.add(OTHER)  # 同事此刻不能用这条连接：不替我写
        self.peers[B]["online"] = True
        self.assertFalse(self.state("s1")["online"])
        self.lost.clear()
        self.peers[A]["online"] = True
        self.assertTrue(self.state("s1")["online"])
        self.assertEqual(self.state("s1"), {"online": True, "writers_known": True, "needs_update": False,
                                            "computers": True})

    def test_only_a_colleagues_computer_reaches_it_goes_to_that_office_computer(self):
        # 账套只在别人电脑上（s3 只有 B 够得到）：我有电脑，但没有能写的 → 兜底交给同事的电脑（用户 11-17），按那台说状态
        self.assertEqual(self.state("s3"), {"online": True, "writers_known": True, "needs_update": False,
                                            "computers": True})
        self.peers[B]["online"] = False
        self.assertEqual(self.state("s3"), {"online": False, "writers_known": True, "needs_update": False,
                                            "computers": True, "waiting_on": ["CCD-B"]})  # 那台关着：离线，等它上线
        self.assertEqual(self.state("s3", user=OTHER)["writers_known"], True)

    def test_no_computer_of_my_own_goes_to_an_office_computer_or_reads_as_not_connected(self):
        # 我一台登录过 CC 的电脑都没有（同事的有）→ 兜底交给同事够得到这本的电脑（用户 11-17）
        self.assertEqual(self.state("s1", user="new@example.com"),
                         {"online": True, "writers_known": True, "needs_update": False, "computers": True})
        self.assertEqual(self.state("s-none", user="new@example.com"),
                         {"online": False, "writers_known": False, "needs_update": False, "computers": False})
        self.peers = {}
        self.assertEqual(self.state(), {"online": False, "writers_known": False, "needs_update": False,
                                        "computers": False})

    def test_a_computer_nobody_signed_in_on_counts_for_everyone_during_the_transition(self):
        self.peers[B]["users"] = set()
        self.assertEqual(self.state("s3", user="new@example.com")["writers_known"], True)
        self.assertTrue(self.state("s3", user="new@example.com")["online"])

    def test_a_scheduled_task_asks_about_the_computer_that_reads_its_folder(self):
        self.assertEqual(self.state("s3", device=B)["writers_known"], True)
        self.assertEqual(self.state("s2", device=B)["writers_known"], False)
        self.assertEqual(self.state("s2", device="CCD-GONE")["computers"], False)

    def test_a_computer_whose_issuer_lost_access_is_no_writer(self):
        self.valid = {OTHER}
        self.assertEqual(self.state("s2")["writers_known"], False)

    def test_needs_update_when_none_of_my_writers_supports_my_heads_payload_version(self):
        self.head = 2
        self.lost.add(OTHER)  # 同事不能替我写
        self.assertTrue(self.state("s1")["needs_update"])   # 只有我的 A（v1）：等不来
        self.lost.clear()
        self.assertFalse(self.state("s1")["needs_update"])  # 能替我写的 B 没报过最高版本：不拦
        # 与电脑领取时看同一张排头（`queue_heads.Q_HEADS`，同一套过滤），只看我自己的单
        self.assertTrue(all(q == self.pool.queue_heads.Q_HEADS for q, _v in self.queries))
        self.assertEqual(self.queries[-1][1]["users"], (ME,))
        self.state("s3", device=B)
        self.assertEqual((self.queries[-1][1]["device"], self.queries[-1][1]["users"]), (B, ("",)))

    def test_for_user_asks_for_the_signed_in_user(self):
        self.assertEqual(self.pool.for_user("CONN", "s3")["writers_known"], True)  # 兜底交给同事的电脑（11-17）
        self.assertEqual(self.pool.for_user("CONN", "s3")["online"], self.peers[B]["online"])
        self.pool.frappe.session.user = OTHER
        self.assertEqual(self.pool.for_user("CONN", "s3")["writers_known"], True)
        self.assertEqual(self.pool.for_user("CONN", "s2", device=B)["writers_known"], False)

    def test_mrerp_only_asks_whether_a_folder_reader_is_online(self):
        self.adapter = "mrerp"
        self.assertEqual(self.state(),
                         {"online": True, "writers_known": True, "needs_update": False, "computers": True})


if __name__ == "__main__":
    unittest.main()
