"""一台电脑上任一份 Express 账套的主档（2026-10-13 生产录制：推往电脑没选的账套 DEMO02 / DEMO03，CC 拿到 0 个科目、
95 张定时任务票卡在「要人选」）。不连库、不依赖 Frappe：连接域的真代码跑在一个内存里的小 Frappe 替身上。

- 读的请求：电脑选的账套与目录照旧交给任何版本；别的账套只要在 '@endpoint' 目录里、可写，就交给读得了它的 CC 桌面端
  （`refresh.ANY_ACCOUNT_SET_MIN_VERSION`），旧版不交、照实说要升级；目录里没有的不交给电脑、直接失败；同一时刻只租一个；
- 读完：主档存进那份账套自己的账套资料（ADR-021 第 2 批起，`pool.facts`；以前是那份账套的目录快照），不盖电脑所选账套
  的那份，上报记录里不再存任何账套的主档；
- 读的人：推送准备（含证据）、要人选的项、定时任务的科目 / 部门、存货科目组都按账套从账套资料取；
- 要用时自动请电脑读：同一份账套同一时刻只排一个，不打断正在读的；读到前是「正在读」，不是空列表；
  读过很久了在后台再读、照旧先用；刚读失败的照实说、过一阵再试；电脑离线 / 不在电脑的可写账套里照实说。
"""
import pathlib
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import cowork_pool_fake as fake  # noqa: E402

fake.install()
DB, Doc = fake.DB, fake.Doc

from pearnly_cowork.connections import (  # noqa: E402
    account_masters, collector, model, pool, preparation, refresh, state)
from pearnly_cowork.connections.reports import plan_report  # noqa: E402

EXP = r"C:\ACCOUNT\70EXP"
SETS = {name: EXP + "\\" + name for name in ("DATAZ", "DEMO01", "DEMO02", "DEMO03")}
KEYS = {name: path.lower() for name, path in SETS.items()}
NOW = datetime(2026, 10, 13, 3, 0, 0)  # 站点存的是 UTC 裸时间


def chart(prefix, count):
    return [{"code": f"{prefix}{i:02d}-00", "name": f"Account {prefix}{i}", "type": "5"} for i in range(count)]


class AnySetCatalog(unittest.TestCase):
    def setUp(self):
        DB.clear()
        self.now = NOW
        self.version = "1.5.1"
        self.doc = Doc(doctype="Cowork ERP Connection", name="CONN", workspace="W", client="", adapter="express",
                       enabled=1, binding_generation=0, record_revision=1, projection_heads="{}", report_json="{}",
                       config_json=model.dumps({"account_set": SETS["DEMO01"], "account_dir": SETS["DEMO01"],
                                                "express_root": EXP}))
        DB.docs["Cowork ERP Connection"] = {"CONN": self.doc}
        # 补丁建的「旧电脑」：旧版 CC 桌面版，账套按路径认（ADR-021）
        self.pc = fake.Computer(self.doc, "CCD-OLD")
        # 目录照真实形状带客户与供应商（CC 桌面版 09-28 起都报）：缺对方资料的账套会另请电脑读（`account_masters._party_state`，
        # 12-15），那一类在 ``PartyLists`` 里单测
        self.heartbeat(accounts=chart("1111", 149), catalog={"products": [], "customers": [], "suppliers": [],
                                                              "departments": [{"code": "HQ", "name": "Head"}]})

    # ── 心跳（真 plan_report + collector.ingest）────────────────────────────────────────

    def heartbeat(self, *, accounts=None, catalog=None, refresh=None, error=None, version=None):
        body = {"account_set": SETS["DEMO01"], "account_dir": SETS["DEMO01"], "express_root": EXP,
                "companion_version": version or self.version,
                "account_sets": [{"code": name, "path": path, "root": EXP, "writable": True, "company": name}
                                 for name, path in SETS.items()]}
        if accounts is not None:
            body["accounts"] = accounts
        if catalog is not None:
            body["catalog"] = catalog
        if refresh:
            body.update(master_refresh_request_id=refresh["request_id"], master_refresh_scope=refresh["scope_kind"],
                        master_refresh_account_set=refresh["account_set_key"], master_refresh_error=error)
        return self.pc.report(body, self.now)

    def test_open_guide_cards_are_told_only_when_the_list_really_changed(self):
        # 12-22：开着的 CC 引导卡再取一次；例行心跳名单没变不推
        from pearnly_core.assistant.guide import run as guide_run
        from unittest import mock

        told = []
        with mock.patch.object(guide_run, "ledgers_changed", lambda: told.append(1)):
            self.heartbeat()
            self.assertEqual(told, [])
            with mock.patch.dict(SETS, {"DEMO09": EXP + "\\DEMO09"}):
                self.heartbeat()
            self.assertEqual(told, [1])

    def lease(self, selected=None, now=None):
        return self.pc.lease(now or self.now, selected)

    def refreshes(self, status=None):
        rows = DB.docs.get("Cowork ERP Refresh", {}).values()
        return [row for row in rows if status is None or row.status == status]

    def read_demo02(self):
        """电脑读完 DEMO02：心跳带回它的科目表与目录（顶层所选仍是 DEMO01）。"""
        leased = self.lease(SETS["DEMO01"])
        self.assertEqual((leased["scope_kind"], leased["account_set_key"]), ("account_set", KEYS["DEMO02"]))
        self.heartbeat(accounts=chart("5300", 37), refresh=leased,
                       catalog={"products": [{"code": "P1", "name": "Soap", "kind": "stock"}], "customers": [],
                                "suppliers": [{"code": "S1", "name": "Kaew", "tax_id": "0105599210021"}],
                                "departments": [{"code": "BKK", "name": "Bangkok"}],
                                "isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]})
        return leased

    # ── 租读的请求 ─────────────────────────────────────────────────────────────────────

    def test_an_account_set_the_computer_did_not_select_is_read_by_a_new_desktop(self):
        state_ = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual((state_["state"], state_.get("requested")), ("reading", True))
        leased = self.lease(SETS["DEMO01"])
        self.assertEqual(leased["account_set_key"], KEYS["DEMO02"])
        # 同一时刻只租一个：另一份账套的请求等这一个读完
        account_masters.ensure(self.doc, KEYS["DEMO03"], "owner@example.com", self.now)
        self.assertIsNone(self.lease(SETS["DEMO01"]))
        # 轮询领任务（没有心跳的所选）按这台电脑上次报的所选判：一样只租这一个
        self.assertIsNone(self.lease())

    def test_the_poll_lease_hands_it_as_well(self):
        """电脑每拍领任务时（`companion/transport.lease`，没有心跳的所选）同样交出去：一般比下一次心跳早。"""
        account_masters.ensure(self.doc, KEYS["DEMO03"], "owner@example.com", self.now)
        leased = self.lease()
        self.assertEqual((leased["scope_kind"], leased["account_set_key"]), ("account_set", KEYS["DEMO03"]))

    def test_an_old_desktop_keeps_reading_only_its_own_account_set(self):
        self.heartbeat(version="1.2.4")
        state_ = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual(state_["state"], "update_needed")  # 不排请求：排了也不会交给它
        self.assertEqual(self.refreshes(), [])
        # 已经排着的（升级前排的）也不交给旧版；它自己选的那份照旧交
        refresh.create(self.doc, "account_set", KEYS["DEMO02"], state.scope(KEYS["DEMO02"], "express")[2],
                       actor="owner@example.com", identity="R-OLD", signature="x", now=self.now)
        self.assertIsNone(self.lease(SETS["DEMO01"]))
        refresh.create(self.doc, "account_set", KEYS["DEMO01"], state.scope(KEYS["DEMO01"], "express")[2],
                       actor="owner@example.com", identity="R-OWN", signature="y", now=self.now)
        self.assertEqual(self.lease(SETS["DEMO01"])["account_set_key"], KEYS["DEMO01"])
        self.assertTrue(refresh.reads_any_account_set("1.3.0"))
        self.assertFalse(refresh.reads_any_account_set("1.2.4"))
        self.assertFalse(refresh.reads_any_account_set(""))

    def test_a_request_for_an_account_set_outside_the_directory_never_reaches_the_computer(self):
        other = r"d:\elsewhere\book"
        refresh.create(self.doc, "account_set", other, state.scope(other, "express")[2], actor="owner@example.com",
                       identity="R-OUT", signature="z", now=self.now)
        self.assertIsNone(self.lease(SETS["DEMO01"]))
        row = DB.docs["Cowork ERP Refresh"]["R-OUT"]
        self.assertEqual((row.status, row.error_code), ("failed", "ERR_ACCOUNT_SET_UNAVAILABLE"))

    # ── 读完存哪、谁来读 ───────────────────────────────────────────────────────────────

    def test_a_completed_read_is_stored_with_that_account_sets_own_facts(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.doc.report_json = model.dumps({**model.parse(self.doc.report_json), "_account_caches": {"x": {}}})
        self.read_demo02()
        done = self.refreshes("succeeded")
        self.assertEqual(len(done), 1)
        heads = state.heads(self.doc)
        head = heads[state.scope(KEYS["DEMO02"], "express")[2]]
        self.assertEqual(head["status"], "fresh")
        snapshot = DB.docs["Cowork ERP Snapshot"][head["snapshot_id"]]
        self.assertEqual((snapshot.scope_kind, snapshot.scope_key), ("account_set", KEYS["DEMO02"]))
        body = model.parse(snapshot.body)
        self.assertEqual(len(body["masters"]["accounts"]), 37)  # 网页 / LINE 的下拉照旧
        self.assertNotIn("reported", body)
        self.assertEqual(done[0].result_revision, snapshot.projection_revision)
        facts = pool.facts("CONN", KEYS["DEMO02"])
        self.assertEqual(facts["reported_suppliers"][0]["tax_id"], "0105599210021")
        self.assertEqual((facts["_device"], facts["_routine"]), ("CCD-OLD", False))
        self.assertNotIn("companion_version", facts)  # 版本属于电脑，不属于账套
        # 电脑所选账套（DEMO01）的那份不被盖掉；上报记录里不再存任何账套的主档
        self.assertEqual(len(pool.facts("CONN", KEYS["DEMO01"])["reported_accounts"]), 149)
        report = model.parse(self.doc.report_json)
        self.assertNotIn("reported_accounts", report)
        self.assertNotIn("_account_caches", report)
        # 第 3 批：上报记录也不再存上报绑定与版本（证据 v2 不绑密钥，版本属于各台电脑），两台轮流上报不来回重写连接行
        self.assertEqual(set(report), set())

    def test_who_checks_a_value_is_told_which_masters_were_cut(self):
        # 审查 12-22：核值的地方（公司规则、定时任务默认）按键取主档，没报全的标记没跟着给，把「没读到」当成没有
        from unittest import mock
        from pearnly_cowork.connections import pool
        facts = {"reported_accounts": [{"code": "1"}], "reported_suppliers": [{"code": "S1"}], "reported_departments": [],
                 "reported_catalog_incomplete": ["suppliers"], "reported_accounts_incomplete": True}
        with mock.patch.object(pool, "facts", return_value=facts):
            everything = preparation.reported_masters(self.doc, KEYS["DEMO01"], keys=preparation.ALL_MASTER_LISTS)
            self.assertEqual((everything["reported_catalog_incomplete"], everything["reported_accounts_incomplete"]), (["suppliers"], True))
            self.assertNotIn("reported_catalog_incomplete", preparation.reported_masters(self.doc, KEYS["DEMO01"]))  # 没要那几张
        with mock.patch.object(pool, "facts", return_value={**facts, "reported_catalog_incomplete": [], "reported_accounts_incomplete": False}):
            whole = preparation.reported_masters(self.doc, KEYS["DEMO01"], keys=preparation.ALL_MASTER_LISTS)
            self.assertFalse({"reported_catalog_incomplete", "reported_accounts_incomplete"} & set(whole))

    def test_every_reader_takes_the_account_sets_own_masters(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.read_demo02()
        found = preparation.reported_masters(self.doc, KEYS["DEMO02"])
        self.assertEqual((len(found["reported_accounts"]), found["reported_departments"][0]["code"]), (37, "BKK"))
        self.assertEqual(len(preparation.reported_masters(self.doc, KEYS["DEMO01"])["reported_accounts"]), 149)
        self.assertEqual(preparation.reported_stock_groups(self.doc, KEYS["DEMO02"])[0]["acccod"], "ST01")
        self.assertIsNone(preparation.reported_masters(self.doc, KEYS["DEMO03"]))  # 没读过是「不知道」
        self.assertEqual(account_masters.view(self.doc, KEYS["DEMO02"], self.now)["state"], "ready")
        # 换了密钥（重新配对、换一台电脑）：资料属于这份账套，不属于读它的那把密钥（ADR-021，同一份物理账套）
        self.doc.report_credential = "NEW"
        self.assertEqual(len(preparation.reported_masters(self.doc, KEYS["DEMO02"])["reported_accounts"]), 37)

    def test_warehouses_are_stored_with_the_account_set_and_an_old_desktop_leaves_them_alone(self):
        """仓库表（CC 桌面版 1.12.18 起随目录报，11-08 Cowork 选仓）：存进这份账套的账套资料，只留已知键；旧版不报这个键时不写空表。"""
        rows = [{"code": "01", "name": "Main", "main": "1", "used": "1", "extra": "x"}, {"code": "30", "name": "Branch", "used": "1"}]
        self.heartbeat(catalog={"products": [], "customers": [], "warehouses": rows})
        stored = pool.facts("CONN", KEYS["DEMO01"])["reported_warehouses"]
        self.assertEqual(stored, [{"code": "01", "name": "Main", "main": "1", "used": "1"},
                                  {"code": "30", "name": "Branch", "used": "1"}])
        self.now += timedelta(minutes=30)
        self.heartbeat(catalog={"products": [], "customers": []})  # 旧版不报：保留上次读到的
        self.assertEqual(pool.facts("CONN", KEYS["DEMO01"])["reported_warehouses"], stored)
        self.assertEqual(preparation.reported_masters(self.doc, KEYS["DEMO01"], keys=preparation.ALL_MASTER_LISTS)
                         ["reported_warehouses"], stored)

    def test_push_preparation_for_a_set_the_computer_did_not_select_uses_its_own_masters(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.read_demo02()
        loaded = types.SimpleNamespace(doc=types.SimpleNamespace(name="CONN"), revision=1,
                                       access=types.SimpleNamespace(user_id="owner@example.com"))
        target = types.SimpleNamespace(account_set=SETS["DEMO02"], root_key=EXP, endpoint_id="CONN",
                                       user_id="owner@example.com", tenant_id="testcowork.pearnly.com",
                                       binding_generation=0)
        facts, evidence = preparation.collect(loaded, target, seller_tax="0105599210021", invoice_date="2026-10-01")
        self.assertEqual(len(facts["reported_config"]["reported_accounts"]), 37)
        self.assertEqual(facts["reported_config"]["reported_suppliers"][0]["code"], "S1")
        self.assertNotIn("companion_version", facts["reported_config"])  # 载荷版本在领取时按领取的电脑判
        self.assertEqual(evidence["states"]["reported_config"], "present")
        # 证据 v2 不绑任何电脑或密钥（ADR-021 第 3 批）：只认这份账套
        self.assertEqual((evidence["version"], evidence["route"]), (2, {"connection": "CONN", "account_key": KEYS["DEMO02"]}))
        self.assertNotIn("credential", evidence)
        # 确认发送时重核：同一份资料，证据一致
        preparation.revalidate(loaded, target, evidence)

    # ── 要用时自动请电脑读 ─────────────────────────────────────────────────────────────

    def test_asking_again_while_reading_does_not_queue_or_interrupt(self):
        first = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        again = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertTrue(first["requested"])
        self.assertEqual((again["state"], again.get("requested")), ("reading", None))
        leased = self.lease(SETS["DEMO01"])
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual([row.status for row in self.refreshes()], ["leased"])  # 正在读的不被顶掉
        self.assertEqual(self.refreshes()[0].lease_handle, leased["request_id"])

    def test_old_masters_are_read_again_in_the_background_and_still_used(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.read_demo02()
        self.assertIsNone(account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com",
                                                 self.now + timedelta(minutes=5)).get("requested"))
        later = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now + timedelta(minutes=31))
        self.assertEqual((later["state"], later.get("requested")), ("ready", True))
        self.assertEqual(len(preparation.reported_masters(self.doc, KEYS["DEMO02"])["reported_accounts"]), 37)
        # 电脑所选那份由它自己按期上报（每 30 分钟带一次目录），不另排
        self.now += timedelta(hours=5)
        self.heartbeat(accounts=chart("1111", 149))
        self.assertIsNone(account_masters.ensure(self.doc, KEYS["DEMO01"], "owner@example.com",
                                                 self.now + timedelta(minutes=40)).get("requested"))

    def test_an_empty_chart_read_keeps_the_good_masters(self):
        # 12-14 erpcowork：资料超过 30 分钟，看卡时后台重读，一台电脑回「成功」但科目表 0 条，整份盖掉好的资料，
        # 出题卡变成「电脑读不到科目表」。空科目表的一次读不记、不盖，原来那份照用；这次读按失败收尾
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.read_demo02()
        self.now += timedelta(minutes=31)
        again = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual((again["state"], again.get("requested")), ("ready", True))
        leased = self.lease(SETS["DEMO01"])
        self.heartbeat(accounts=[], refresh=leased, catalog={"products": [], "customers": [], "suppliers": [],
                                                              "departments": []})
        self.assertEqual(len(preparation.reported_masters(self.doc, KEYS["DEMO02"])["reported_accounts"]), 37)
        self.assertEqual(pool.facts("CONN", KEYS["DEMO02"])["reported_suppliers"][0]["code"], "S1")
        row = next(row for row in self.refreshes() if row.account_set_key == KEYS["DEMO02"] and row.status != "succeeded")
        self.assertEqual((row.status, row.error_code), ("failed", "ERR_CHART_EMPTY"))
        self.assertEqual(account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)["state"], "ready")

    def test_an_empty_chart_read_with_nothing_before_says_it_could_not_be_read(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        leased = self.lease(SETS["DEMO01"])
        self.heartbeat(accounts=[], refresh=leased, catalog={"products": [], "customers": [], "suppliers": [], "departments": []})
        found = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now + timedelta(minutes=2))
        self.assertEqual((found["state"], found["error_code"]), ("failed", "ERR_CHART_EMPTY"))
        self.assertIsNone(pool.facts("CONN", KEYS["DEMO02"]))

    def test_a_failed_read_is_reported_and_retried_later(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        leased = self.lease(SETS["DEMO01"])
        self.heartbeat(refresh=leased, error="ERR_TARGET_CATALOG_SCAN_FAILED")
        soon = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now + timedelta(minutes=2))
        self.assertEqual((soon["state"], soon["error_code"], soon.get("requested")),
                         ("failed", "ERR_TARGET_CATALOG_SCAN_FAILED", None))
        later = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now + timedelta(minutes=11))
        self.assertEqual((later["state"], later.get("requested")), ("reading", True))

    def test_a_late_reply_for_an_expired_read_is_dropped_and_the_heartbeat_still_counts(self):
        """11-06 测试机：读账套时断网休眠，租约到期；醒来电脑照旧交这份回执。以前整份心跳回 connection.refresh_stale（417），
        电脑只在上报成功后才清这条请求，于是每拍重报、永远报不进来。现在只丢这份回执和它读回的那份账套的目录与主档，
        这一拍照收（在线、账套名单），回复里不再派这条请求，电脑自己清掉。"""
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        leased = self.lease(SETS["DEMO01"])
        self.assertEqual(leased["account_set_key"], KEYS["DEMO02"])
        before = pool.facts("CONN", KEYS["DEMO01"])["reported_accounts"]
        self.now = NOW + timedelta(hours=20)  # 第二天下午醒来
        result = self.heartbeat(accounts=chart("5300", 37), refresh=leased,
                                catalog={"products": [{"code": "P1", "name": "Soap", "kind": "stock"}], "customers": [],
                                         "suppliers": [], "departments": []})
        self.assertTrue(result["ok"])
        self.assertNotIn("master_refresh", result)
        row = self.refreshes()[0]
        self.assertEqual((row.status, row.error_code), ("failed", "ERR_REFRESH_LEASE_EXPIRED"))
        # 过期回执读回的目录与主档一样也不记：那份账套只记「读取失败（租约到期）」、没有目录，所选账套的主档没被盖
        head = state.heads(self.doc)[state.scope(KEYS["DEMO02"], "express")[2]]
        self.assertEqual((head["status"], head["error_code"], head.get("snapshot_id")),
                         ("error", "ERR_REFRESH_LEASE_EXPIRED", None))
        self.assertFalse(pool.facts("CONN", KEYS["DEMO02"]))
        self.assertEqual(pool.facts("CONN", KEYS["DEMO01"])["reported_accounts"], before)
        # 下一拍（电脑已清掉请求）照常
        self.now += timedelta(minutes=1)
        self.assertTrue(self.heartbeat(accounts=chart("1111", 149))["ok"])

    def test_a_reply_for_a_read_this_site_never_handed_out_is_dropped_too(self):
        """回执对不上任何一条刷新（切过站点、记录已清）：同上，不整份拒收。"""
        for scope, key in (("account_set", KEYS["DEMO02"]), ("endpoint", "@endpoint")):
            result = self.heartbeat(refresh={"request_id": "gone-" + scope, "scope_kind": scope, "account_set_key": key},
                                    catalog={"products": [], "customers": [], "suppliers": [], "departments": []})
            self.assertTrue(result["ok"])
            self.assertNotIn("master_refresh", result)
        self.assertNotIn(state.scope(KEYS["DEMO02"], "express")[2], state.heads(self.doc))
        self.assertEqual(refresh.current_completion(self.doc, None, "CRED", 1, self.now), (None, False))
        with self.assertRaises(Exception):
            refresh.validate_completion(self.doc, {"request_id": "gone", "scope": "endpoint"}, "CRED", 1, self.now)

    def test_offline_and_unlisted_account_sets_are_said_plainly(self):
        self.pc.report({"offline": True}, self.now)
        self.assertEqual(account_masters.ensure(self.doc, KEYS["DEMO03"], "owner@example.com", self.now)["state"],
                         "offline")
        self.heartbeat()
        self.assertEqual(account_masters.view(self.doc, r"c:\account\70exp\gone", self.now)["state"], "unavailable")
        self.assertEqual(account_masters.view(self.doc, KEYS["DEMO01"], self.now)["state"], "ready")



class PartyLists(unittest.TestCase):
    """有科目表、没读到客户 / 供应商（12-15 复现：CC 桌面端按期上报所选账套时科目表每拍带、目录 30 分钟一次，刚换所选账套的
    这份只有科目表；以前判「主档好了」、不请电脑读，推送报「正在读科目表」最长等 30 分钟，同税号几个档判不了）。科目表照用，
    对方资料另给 ``party_state``，当场请电脑按账套读一次；读回后没有 ``party_state``。"""
    setUp, heartbeat, lease = AnySetCatalog.setUp, AnySetCatalog.heartbeat, AnySetCatalog.lease

    def switched(self):
        # 人在 CC 里把所选换成 DEMO02：这一拍只带它的科目表（目录还没到时候）
        body = {"account_set": SETS["DEMO02"], "account_dir": SETS["DEMO02"], "express_root": EXP,
                "companion_version": self.version, "accounts": chart("5300", 37),
                "account_sets": [{"code": name, "path": path, "root": EXP, "writable": True, "company": name}
                                 for name, path in SETS.items()]}
        self.pc.report(body, self.now)

    def test_a_switched_account_set_with_only_its_chart_asks_the_computer_to_read_its_parties(self):
        self.switched()
        found = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual((found["state"], found["party_state"], found.get("requested")), ("ready", "reading", True))
        again = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual((again["party_state"], again.get("requested")), ("reading", None))   # 在读，不再排
        leased = self.lease(SETS["DEMO02"])
        self.assertEqual((leased["scope_kind"], leased["account_set_key"]), ("account_set", KEYS["DEMO02"]))
        self.heartbeat(accounts=chart("5300", 37), refresh=leased,
                       catalog={"products": [], "customers": [], "suppliers": [{"code": "S1", "name": "Kaew"}]})
        done = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual((done["state"], done.get("party_state")), ("ready", None))

    def test_a_failed_party_read_is_said_and_read_again_later(self):
        self.switched()
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.heartbeat(refresh=self.lease(SETS["DEMO02"]), error="ERR_TARGET_CATALOG_SCAN_FAILED")
        soon = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now + timedelta(minutes=2))
        self.assertEqual((soon["state"], soon["party_state"], soon["error_code"], soon.get("requested")),
                         ("ready", "failed", "ERR_TARGET_CATALOG_SCAN_FAILED", None))
        later = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now + timedelta(minutes=11))
        self.assertEqual((later["party_state"], later.get("requested")), ("reading", True))   # 不会一直停在「读不到」或「在读」

    def test_offline_says_offline_and_still_queues_the_read(self):
        self.switched()
        self.pc.report({"offline": True}, self.now)
        found = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.assertEqual((found["state"], found["party_state"], found.get("requested")), ("offline", "offline", True))

    def test_an_old_desktop_must_be_updated_unless_it_is_its_own_selection(self):
        self.version = "1.2.4"   # 读不了别的账套的旧版（`refresh.reads_any_account_set`）
        self.switched()   # 它自己选的：等它按期上报的目录
        self.assertEqual(account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)["party_state"],
                         "reading")
        self.heartbeat(accounts=chart("1111", 149))   # 换回 DEMO01：DEMO02 只能升级
        found = account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now + timedelta(hours=2))
        self.assertEqual(found["party_state"], "update_needed")   # 科目表读久了照旧另排重读（原有行为），对方资料只能升级

    def test_the_wait_uses_the_party_state_only_when_a_party_was_never_read(self):
        import ast
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        wanted = [node for node in tree.body if (isinstance(node, ast.Assign) and any(
            getattr(target, "id", "") in ("MASTERS_TEXT", "MASTERS_ON", "CHART_KINDS") for target in node.targets))
            or (isinstance(node, ast.FunctionDef) and node.name in ("masters_message", "masters_wait"))]
        space = {"_": lambda key: key, "frappe": types.SimpleNamespace(local=types.SimpleNamespace(lang="zh"))}
        exec(compile(ast.Module(body=wanted, type_ignores=[]), str(path), "exec"), space)
        wait = space["masters_wait"]
        party = [{"kind": "party", "unread": True}]
        masters = {"state": "ready", "party_state": "reading"}
        self.assertEqual(wait(masters, party), {"state": "reading", "message": "cowork.masters.reading"})
        self.assertEqual(wait({**masters, "party_state": "offline"}, party)["message"], "cowork.masters.offline")
        self.assertEqual(wait({"state": "ready", "party_state": "failed", "error_code": "E"}, party),
                         {"state": "failed", "message": "cowork.masters.failed", "error_code": "E"})
        self.assertIsNone(wait(masters, [{"kind": "party"}]))                     # 对方已定 / 已读到：不等
        self.assertIsNone(wait(masters, [{"kind": "payment"}]))                   # 科目表照用
        self.assertEqual(wait({"state": "ready"}, party)["state"], "update_needed")   # 都算读到却没有：只有太旧的版本

    def test_reading_or_offline_queues_the_party_for_the_lease_gate(self):
        # 12-15 主会话定 A：电脑离线时这一题不问不等、照旧排队，领单时再判（`native.service.masters_gate`）
        import ast
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        wanted = [node for node in tree.body if (isinstance(node, ast.Assign) and any(
            getattr(target, "id", "") == "QUEUE_STATES" for target in node.targets))
            or (isinstance(node, ast.FunctionDef) and node.name == "defer_unread")]
        space = {}
        exec(compile(ast.Module(body=wanted, type_ignores=[]), str(path), "exec"), space)
        defer = space["defer_unread"]
        def needed():
            return [{"kind": "party", "unread": True, "subject": "sales|0105561000021|00000|bigc"},
                    {"kind": "party", "unread": True, "subject": "sales|0105561000021|00017|bigc"},
                    {"kind": "payment", "subject": "sales|0105561000021"}]
        for masters in ({"state": "ready", "party_state": "offline"}, {"state": "offline"}):
            items = needed()
            self.assertEqual(defer(items, masters), [{"direction": "sales", "tax": "0105561000021"}])
            self.assertEqual([item["kind"] for item in items], ["payment"])     # 别的题照问
        # 在读（电脑在线）照旧等、读回后当场问；读不到 / 要更新等出不了结果的照旧等、照实说
        for masters in ({"state": "ready", "party_state": "reading"}, {"state": "reading"},
                        {"state": "ready", "party_state": "failed"}, {"state": "update_needed"}, {"state": "unavailable"}):
            items = needed()
            self.assertEqual((defer(items, masters), len(items)), ([], 3))     # 出不了结果的照旧等、照实说
        self.assertEqual(defer([{"kind": "payment"}], {"state": "offline"}), [])
        # 12-23：散客记到哪个客户档，读回了就判得出，照旧排队；没读到客户的票一定要人选，不延后
        from pearnly_core.express_rules.push import choices as rules
        space["choice_rules"] = rules
        walk_in = [{"kind": "party", "unread": True, "missing": True, "subject": "sales|walkin|"}]
        self.assertEqual((defer(walk_in, {"state": "offline"}), walk_in), ([{"direction": "sales", "tax": "walkin"}], []))
        missing = [{"kind": "party", "unread": True, "missing": True, "subject": "sales||doc:h1|"}]
        self.assertEqual((defer(missing, {"state": "offline"}), len(missing)), ([], 1))


TWINS = [{"code": "S1", "name": "Kaew HQ", "tax_id": "0105599210021", "branch": "00000"},
         {"code": "S2", "name": "Kaew Korat", "tax_id": "0105599210021", "branch": "00017"}]
FULL = {"products": [{"code": "P1", "name": "Soap", "kind": "stock"}, {"code": "P2", "name": "Rice", "kind": "stock"}],
        "customers": [{"code": "C1", "name": "Big C", "tax_id": "0105561000021", "branch": "00000"}],
        "suppliers": TWINS, "departments": [{"code": "BKK", "name": "Bangkok"}],
        "warehouses": [{"code": "01", "name": "Main", "main": "1", "used": "1"}],
        "isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}],
        "fingerprint": {"stock_master_count": 2, "stcrd_lines": 40, "stcrd_lines_moving_stock": 30}}
# CC 桌面版 1.12.27 读不了表时的样子：客户 / 物料 / 部门 / 仓库 / 存货科目组报空表、库存品数报 0，回执照样成功
BROKEN = {"products": [], "customers": [], "suppliers": TWINS[:1], "departments": [], "warehouses": [],
          "isacc_candidates": [], "fingerprint": {"stock_master_count": 0, "stcrd_lines": 40, "stcrd_lines_moving_stock": 30}}


class HeldMasters(unittest.TestCase):
    """12-20：线上 CC 桌面版 1.12.27 读主档时某张表读不了（被独占、读到一半出错、那一刻文件不在），把客户 / 供应商 / 物料里的个别表
    报成空列表、回执照样成功；科目表不空就照样落、盖掉好的那份并发布空下拉，「同税号几个档必须选」那道题在空窗内失效。
    按表防护：这次带来的某张是空表、这份账套原来那份不空（有 → 空）又说不准的不落、不发布，沿用上次，其余照落。真清空的三个出口：
    1.12.49 起客户 / 供应商 / 物料读不到会报失败，报的空当场照落；其余的连续读空满一天照落；网页「重新读取」请的那一次照落。"""
    heartbeat, lease = AnySetCatalog.heartbeat, AnySetCatalog.lease

    def setUp(self):
        AnySetCatalog.setUp(self)
        fake.LOGS.clear()

    def read(self, catalog, *, accounts=None, force=False):
        """请电脑按账套读 DEMO02，电脑读完交回（顶层所选仍是 DEMO01）。"""
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now, force=force)
        leased = self.lease(SETS["DEMO01"])
        self.assertEqual(leased["account_set_key"], KEYS["DEMO02"])
        self.heartbeat(accounts=chart("5300", 37) if accounts is None else accounts, refresh=leased, catalog=catalog)
        self.now += timedelta(minutes=31)   # 下一次请读不嫌「刚读过」
        return [row for row in DB.docs["Cowork ERP Refresh"].values() if row.lease_handle == leased["request_id"]
                or row.name == leased["request_id"]]

    def facts(self, name="DEMO02"):
        return pool.facts("CONN", KEYS[name])

    def snapshot(self, name="DEMO02"):
        head = state.heads(self.doc)[state.scope(KEYS[name], "express")[2]]
        return model.parse(DB.docs["Cowork ERP Snapshot"][head["snapshot_id"]].body)

    def test_a_table_that_went_empty_keeps_the_last_one_and_the_rest_still_lands(self):
        self.read(FULL)
        seen = []
        fake._HOOKS["cowork_account_masters_read"] = ["fake.masters_read"]
        fake._ATTRS["fake.masters_read"] = lambda connection, account, values: seen.append(sorted(values))
        self.addCleanup(fake._HOOKS.pop, "cowork_account_masters_read", None)
        self.read(BROKEN, accounts=chart("5300", 38))
        found = self.facts()
        self.assertEqual([row["code"] for row in found["reported_products"]], ["P1", "P2"])
        self.assertEqual(found["reported_customers"][0]["code"], "C1")
        self.assertEqual(found["reported_departments"][0]["code"], "BKK")
        self.assertEqual(found["reported_warehouses"][0]["code"], "01")
        self.assertEqual(found["reported_stock_acc_groups"][0]["acccod"], "ST01")
        self.assertEqual(found["catalog_fingerprint"]["stock_master_count"], 2)   # 物料沿用：同一次读出的库存品数 0 不落
        self.assertEqual([row["code"] for row in found["reported_suppliers"]], ["S1"])  # 有 → 有（少了一条）照落
        self.assertEqual(len(found["reported_accounts"]), 38)                       # 科目表照落
        # 下拉（目录快照）：物料 / 客户沿用上次，科目照新的
        masters = self.snapshot()["masters"]
        self.assertEqual(sorted(row["source_id"] for row in masters["products"]), ["P1", "P2"])
        self.assertEqual([row["source_id"] for row in masters["customers"]], ["C1"])
        self.assertEqual(len(masters["accounts"]), 38)
        # 读回钩子（同税号几个档删旧记忆）只拿到这次真落下的几项
        self.assertNotIn("reported_customers", seen[-1])
        self.assertIn("reported_suppliers", seen[-1])
        # 痕迹：哪张表这次为空、沿用上次
        self.assertEqual(fake.LOGS[-1][0], "pearnly_cowork")
        self.assertIn("empty=reported_customers,reported_departments,reported_products,reported_stock_acc_groups,"
                      "reported_warehouses", fake.LOGS[-1][1])
        # 读这一次照成功收尾：不判「读不到」、不换电脑
        self.assertEqual(account_masters.view(self.doc, KEYS["DEMO02"], self.now)["state"], "ready")
        self.assertEqual({row.status for row in self.refreshes()}, {"succeeded"})

    def refreshes(self):
        return list(DB.docs.get("Cowork ERP Refresh", {}).values())

    def test_a_kept_table_stays_marked_as_cut(self):
        """旧版只报了客户的前一段（没报全）；下一次空读沿用那份客户，也要照旧说没报全，不能变成「账套里没有这位客户」。"""
        self.read({**FULL, "truncated": ["customers", "suppliers"]})
        self.assertEqual(self.facts()["reported_catalog_incomplete"], ["customers", "suppliers"])
        self.read({**BROKEN, "truncated": []})
        found = self.facts()
        self.assertEqual(found["reported_customers"][0]["code"], "C1")      # 沿用上次 → 标记一起沿用
        self.assertEqual(found["reported_catalog_incomplete"], ["customers"])  # 供应商这次照落、报全了
        self.read({**FULL, "truncated": []})
        self.assertEqual(self.facts()["reported_catalog_incomplete"], [])

    def test_the_several_party_question_still_comes_after_a_table_went_empty(self):
        from pearnly_core.express_rules.push import choices as rules

        self.read(FULL)
        self.read({**BROKEN, "suppliers": []})
        config = pool.masters(self.facts())
        self.assertEqual(len(rules.several_party_rows(config, "purchase", "0105599210021")), 2)
        self.assertEqual(rules.several_party_taxes(config)["purchase"], {"0105599210021"})

    def test_empty_to_empty_empty_to_full_and_full_to_full_land_as_before(self):
        # setUp 的例行上报：所选账套 DEMO01 的物料 / 客户 / 供应商本来就是空的
        self.heartbeat(accounts=chart("1111", 149), catalog={"products": [], "customers": [], "suppliers": []})
        self.assertEqual((self.facts("DEMO01")["reported_products"], self.facts("DEMO01")["reported_suppliers"]), ([], []))
        self.heartbeat(accounts=chart("1111", 149), catalog={"products": [], "customers": [], "suppliers": TWINS})
        self.assertEqual(len(self.facts("DEMO01")["reported_suppliers"]), 2)
        self.heartbeat(accounts=chart("1111", 149), catalog={"products": [], "customers": [], "suppliers": TWINS[1:]})
        self.assertEqual([row["code"] for row in self.facts("DEMO01")["reported_suppliers"]], ["S2"])
        self.assertEqual(fake.LOGS, [])
        # 例行上报（所选账套）一样防：有 → 空不落
        self.heartbeat(accounts=chart("1111", 149), catalog={"products": [], "customers": [], "suppliers": []})
        self.assertEqual([row["code"] for row in self.facts("DEMO01")["reported_suppliers"]], ["S2"])
        self.assertEqual(len(fake.LOGS), 1)

    def test_a_reread_asked_on_the_page_lands_an_emptied_table(self):
        # 账套里真把供应商删光了：网页「重新读取」请的那一次照落；只认那一次
        self.read(FULL)
        self.read({**FULL, "suppliers": []}, force=True)
        self.assertEqual(self.facts()["reported_suppliers"], [])
        self.assertEqual(fake.LOGS, [])
        self.read(FULL)
        self.read({**FULL, "suppliers": []})   # 之后自动的读又照防
        self.assertEqual(len(self.facts()["reported_suppliers"]), 2)
        self.assertEqual(len(fake.LOGS), 1)

    def test_a_new_desktop_reporting_the_three_masters_empty_is_believed_at_once(self):
        # 1.12.49 起这三张读不到报失败，报空就是账套里真清空了；部门 / 仓库 / 存货科目组读坏了仍给空表，先沿用
        self.version = "1.12.49"
        self.read(FULL)
        self.read({**BROKEN, "suppliers": []})
        found = self.facts()
        self.assertEqual((found["reported_customers"], found["reported_suppliers"], found["reported_products"]), ([], [], []))
        self.assertEqual(found["catalog_fingerprint"]["stock_master_count"], 0)
        self.assertEqual((self.snapshot()["masters"]["customers"], self.snapshot()["masters"]["products"]), ([], []))
        self.assertEqual(found["reported_departments"][0]["code"], "BKK")
        self.assertIn("empty=reported_departments,reported_stock_acc_groups,reported_warehouses", fake.LOGS[-1][1])

    def test_an_empty_unit_table_keeps_the_last_one(self):
        """单位表同仓库、部门：读坏了也给空表。先沿用上次（否则新物料的单位题没有选项、整张停在电脑上），连续读空满一天或人点「重新读取」才照落。"""
        self.version = "1.12.49"
        units = [{"code": "01", "name": "ชิ้น", "short": "PC"}]
        self.read({**FULL, "units": units})
        self.assertEqual([row["code"] for row in self.facts()["reported_units"]], ["01"])
        self.read({**FULL, "units": []})
        self.assertEqual([row["code"] for row in self.facts()["reported_units"]], ["01"])
        self.assertIn("empty=reported_units", fake.LOGS[-1][1])
        self.now += timedelta(hours=24)
        self.read({**FULL, "units": []})
        self.assertEqual(self.facts()["reported_units"], [])
        self.read({**FULL, "units": units})
        self.read(FULL)   # 旧版不带单位表：不动
        self.assertEqual([row["code"] for row in self.facts()["reported_units"]], ["01"])
        self.read({**FULL, "units": []}, force=True)
        self.assertEqual(self.facts()["reported_units"], [])

    def test_a_table_that_stays_empty_for_a_day_is_believed(self):
        self.version = "1.12.49"
        self.read(FULL)
        self.read({**FULL, "departments": []})
        self.now += timedelta(hours=20)
        self.read({**FULL, "departments": []})
        self.assertEqual(self.facts()["reported_departments"][0]["code"], "BKK")   # 还不满一天
        self.read(FULL)                                                            # 中间读回过一次不空：重新计时
        self.now += timedelta(hours=5)
        self.read({**FULL, "departments": []})
        self.assertEqual(self.facts()["reported_departments"][0]["code"], "BKK")
        self.now += timedelta(hours=24)
        self.read({**FULL, "departments": []})
        self.assertEqual(self.facts()["reported_departments"], [])
        self.assertEqual({key: value for key, value in pool.fact_notes("CONN", KEYS["DEMO02"]).items() if value}, {})
        self.read(FULL)
        self.assertEqual(self.facts()["reported_departments"][0]["code"], "BKK")

    def test_an_old_desktop_never_clears_the_three_masters_until_it_is_updated(self):
        # 1.12.27 可能一直读坏同一张表：空多久都不作数；升级后的第一次读回照落
        self.version = "1.12.27"
        self.read(FULL)
        for _ in range(3):
            self.now += timedelta(hours=24)
            self.read({**FULL, "customers": [], "warehouses": []})
        self.assertEqual(self.facts()["reported_customers"][0]["code"], "C1")
        self.assertEqual(self.facts()["reported_warehouses"], [])
        self.version = "1.12.49"
        self.read({**FULL, "customers": []})
        self.assertEqual(self.facts()["reported_customers"], [])

    def test_an_empty_chart_still_fails_and_keeps_everything(self):
        self.read(FULL)
        self.read(BROKEN, accounts=[])
        self.assertEqual(len(self.facts()["reported_accounts"]), 37)
        self.assertEqual(len(self.facts()["reported_products"]), 2)
        failed = [row for row in self.refreshes() if row.status == "failed"]
        self.assertEqual([row.error_code for row in failed], ["ERR_CHART_EMPTY"])

    def test_a_read_failure_reported_by_a_new_desktop_is_handled_as_before(self):
        # CC 桌面版 1.12.49 起读不了主档按原因报读失败、不交目录（9b376fa56）：照旧按失败收尾，资料不动
        self.read(FULL)
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        leased = self.lease(SETS["DEMO01"])
        self.heartbeat(refresh=leased, error="ERR_TABLE_LOCKED", version="1.12.49")
        row = next(row for row in self.refreshes() if row.status == "failed")
        self.assertEqual(row.error_code, "ERR_TABLE_LOCKED")
        self.assertEqual(len(self.facts()["reported_products"]), 2)
        self.assertEqual(fake.LOGS, [])


class DeviceRouting(unittest.TestCase):
    """读账套资料派给哪台（用户 12-14，12-14 erpcowork：一台读回空科目表，整本账套 10 分钟判「读不到」、25 张一起卡住，
    另一台电脑明明读得到）。两台都够得到 DEMO02：A（CCD-OLD）、B（CCD-B），模拟电脑走真心跳与领读接口。

    空科目表判失败（``ERR_CHART_EMPTY``）由 `collector.ingest` 交给 `refresh.finish`（修复窗口 fix-guide-held 的改动）；这里直接
    以电脑报的错误码走同一个 ``finish``，换台只认「这次读失败了」。"""

    def setUp(self):
        DB.clear()
        self.now, self.version = NOW, "1.5.1"
        self.doc = Doc(doctype="Cowork ERP Connection", name="CONN", workspace="W", client="", adapter="express",
                       enabled=1, binding_generation=0, record_revision=1, projection_heads="{}", report_json="{}",
                       config_json=model.dumps({"account_set": SETS["DEMO01"], "account_dir": SETS["DEMO01"],
                                                "express_root": EXP}))
        DB.docs["Cowork ERP Connection"] = {"CONN": self.doc}
        self.a = fake.Computer(self.doc, "CCD-OLD")
        self.b = fake.Computer(self.doc, "CCD-B", credential="CRED-B")
        for pc in (self.a, self.b):
            self.beat(pc, accounts=chart("1111", 149), catalog={"products": [], "customers": [], "departments": []})
        self.pages = {}
        attention = types.SimpleNamespace(last_device=lambda user: self.pages.get(user, ""))
        self.modules = {"pearnly_core.assistant": types.SimpleNamespace(attention=attention),
                        "pearnly_core.assistant.attention": attention}

    def beat(self, pc, *, accounts=None, catalog=None, refresh=None, error=None):
        self.pc = pc
        return AnySetCatalog.heartbeat(self, accounts=accounts, catalog=catalog, refresh=refresh, error=error)

    def lease(self, pc):
        from unittest import mock

        with mock.patch.dict(sys.modules, self.modules):
            return pc.lease(self.now, SETS["DEMO01"])

    def ask(self):
        return account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)

    def row(self):
        return [row for row in DB.docs["Cowork ERP Refresh"].values() if row.scope_kind == "account_set"][0]

    def test_a_failed_or_empty_read_moves_to_the_other_computer_instead_of_holding_the_whole_book(self):
        self.ask()
        leased = self.lease(self.a)
        self.assertEqual(leased["account_set_key"], KEYS["DEMO02"])
        self.beat(self.a, refresh=leased, error="ERR_CHART_EMPTY")
        self.assertEqual(self.row().status, "requested")
        self.assertEqual(self.ask()["state"], "reading")       # 不是「读不到」：换一台在读
        self.assertIsNone(self.lease(self.a))                  # 读坏的这台不再领这份
        again = self.lease(self.b)
        self.assertEqual(again["account_set_key"], KEYS["DEMO02"])
        self.beat(self.b, accounts=chart("5300", 37), refresh=again,
                  catalog={"products": [], "customers": [], "departments": []})
        self.assertEqual(self.ask()["state"], "ready")

    def test_a_computer_that_failed_takes_it_again_once_the_untried_one_is_gone(self):
        # 审查第 1 条：换给的那台关机了，读坏过的这台不能永远跳过、让这份一直挂在「正在读」
        self.ask()
        self.beat(self.a, refresh=self.lease(self.a), error="ERR_TARGET_CATALOG_SCAN_FAILED")
        self.assertIsNone(self.lease(self.a))
        fake.PRESENCE["CONN"]["CCD-B"] = {**fake.PRESENCE["CONN"]["CCD-B"], "online": False}
        again = self.lease(self.a)
        self.assertEqual(again["account_set_key"], KEYS["DEMO02"])
        self.beat(self.a, refresh=again, error="ERR_TARGET_CATALOG_SCAN_FAILED")
        found = self.ask()
        self.assertEqual((found["state"], found["error_code"]), ("failed", "ERR_TARGET_CATALOG_SCAN_FAILED"))

    def test_when_every_computer_failed_it_says_so(self):
        self.ask()
        self.beat(self.a, refresh=self.lease(self.a), error="ERR_TARGET_CATALOG_SCAN_FAILED")
        self.beat(self.b, refresh=self.lease(self.b), error="ERR_TARGET_CATALOG_SCAN_FAILED")
        found = self.ask()
        self.assertEqual((found["state"], found["error_code"]), ("failed", "ERR_TARGET_CATALOG_SCAN_FAILED"))
        self.assertEqual(found["computers"], ["CCD-B", "CCD-OLD"])   # 读过它的电脑（没有电脑名时用编号），卡片带上

    def test_the_card_names_the_computers_when_it_knows_them(self):
        # 用户 12-14 批准：读不到 / 要升级的那句带上电脑名（新键 *_on）；认不出电脑时照旧用原来的那句（原键也是存着的原因码）
        import ast
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        wanted = [node for node in tree.body if (isinstance(node, ast.Assign) and any(
            getattr(target, "id", "") in ("MASTERS_TEXT", "MASTERS_ON") for target in node.targets))
            or (isinstance(node, ast.FunctionDef) and node.name == "masters_message")]
        texts = {"cowork.masters.failed_on": "读不到：{0}", "cowork.masters.failed": "读不到",
                 "cowork.masters.update_needed_on": "要更新：{0}", "cowork.masters.reading": "正在读"}
        local = types.SimpleNamespace(lang="zh")
        space = {"_": lambda key: texts.get(key, key), "frappe": types.SimpleNamespace(local=local)}
        exec(compile(ast.Module(body=wanted, type_ignores=[]), str(path), "exec"), space)
        message = space["masters_message"]
        self.assertEqual(message({"state": "failed", "computers": ["KORN", "MRERP10"]}), "读不到：KORN、MRERP10")
        self.assertEqual(message({"state": "failed"}), "读不到")
        self.assertEqual(message({"state": "update_needed", "computers": ["PC"]}), "要更新：PC")
        self.assertEqual(message({"state": "reading", "computers": ["PC"]}), "正在读")
        local.lang = "th"
        self.assertEqual(message({"state": "failed", "computers": ["A", "B"]}), "读不到：A, B")

    # ── D-235（12-29）：目录是旧版 CC 报的、电脑已经更新 ──
    OLD = {"products": [{"code": "P1", "name": "Tea", "kind": "stock"}], "customers": [], "suppliers": [], "departments": []}
    NEW = {**OLD, "products": [{"code": "P1", "name": "Tea", "kind": "stock", "unit": "กล"}], "units": [{"code": "กล", "name": "กล่อง", "short": ""}]}

    def read(self, pc, catalog):
        leased = self.lease(pc)
        self.assertEqual(leased["account_set_key"], KEYS["DEMO02"])
        self.beat(pc, accounts=chart("5300", 37), refresh=leased, catalog=catalog)

    def old_read(self):
        """DEMO02 的目录是 1.12.49 读的（没有物料单位）。"""
        self.version = "1.12.49"
        for pc in (self.a, self.b):
            self.beat(pc)
        self.ask()
        self.read(self.a, self.OLD)
        self.assertNotIn("catalog_state", self.ask())          # 只有旧版电脑：照旧，不等、不拦
        self.now += timedelta(minutes=2)

    def test_a_list_read_by_the_older_desktop_is_read_again_once_the_computer_is_updated(self):
        self.old_read()
        self.version = "1.12.78"
        self.beat(self.a)                                      # 原地更新后连上，没点「重新读取」
        found = self.ask()
        self.assertEqual((found["state"], found["catalog_state"], found.get("requested")), ("ready", "reading", True))
        self.assertNotIn("requested", self.ask())              # 在读：不重复排
        self.version = "1.12.49"
        self.beat(self.b)
        self.assertIsNone(self.lease(self.b))                  # 旧版不领这一件：读回来还是缺
        self.version = "1.12.78"
        leased = self.beat(self.a)["master_refresh"]           # 新版下一次报到就领到
        self.beat(self.a, accounts=chart("5300", 37), refresh=leased, catalog=self.NEW)
        self.assertNotIn("catalog_state", self.ask())
        self.assertEqual(pool.facts("CONN", KEYS["DEMO02"])["reported_products"][0]["unit"], "กล")
        # 还有一台旧版在报：盖不掉新版读到的单位，也不再等
        self.version = "1.12.49"
        self.beat(self.b)
        self.now += timedelta(minutes=31)
        refresh.create(self.doc, "account_set", KEYS["DEMO02"], state.scope(KEYS["DEMO02"], "express")[2],
                       actor="", identity="R-B", signature="b", now=self.now - timedelta(minutes=1))
        self.read(self.b, {**self.OLD, "products": [*self.OLD["products"], {"code": "P2", "name": "New", "kind": "stock"}]})
        self.assertEqual([row.get("unit") for row in pool.facts("CONN", KEYS["DEMO02"])["reported_products"]], ["กล", None])
        # 旧版带来了新的库存品，说不出它的单位：请新版再读一次；读回来就不再等
        self.assertEqual(self.ask()["catalog_state"], "reading")
        self.version = "1.12.78"
        self.now += timedelta(minutes=2)
        self.read(self.a, {**self.NEW, "products": [*self.NEW["products"], {"code": "P2", "name": "New", "kind": "stock", "unit": "กล"}]})
        self.assertNotIn("catalog_state", self.ask())
        self.version = "1.12.49"                               # 旧版再报同样的码：不再重读
        self.beat(self.b)
        self.now += timedelta(minutes=31)
        refresh.create(self.doc, "account_set", KEYS["DEMO02"], state.scope(KEYS["DEMO02"], "express")[2],
                       actor="", identity="R-C", signature="c", now=self.now - timedelta(minutes=1))
        self.read(self.b, {**self.OLD, "products": [*self.OLD["products"], {"code": "P2", "name": "New", "kind": "stock"}]})
        self.assertNotIn("catalog_state", self.ask())
        self.assertTrue(refresh.full_catalog(pool.facts("CONN", KEYS["DEMO02"])["_catalog_version"]))

    def test_an_older_computer_that_reports_a_shorter_list_makes_it_incomplete_again(self):
        self.version = "1.12.78"
        self.beat(self.a)
        self.ask()
        self.read(self.a, {**self.NEW, "products": [*self.NEW["products"], {"code": "P2", "name": "Far", "kind": "stock", "unit": "กล"}]})
        self.assertNotIn("catalog_state", self.ask())
        self.version = "1.12.49"
        self.beat(self.b)
        self.now += timedelta(minutes=31)
        refresh.create(self.doc, "account_set", KEYS["DEMO02"], state.scope(KEYS["DEMO02"], "express")[2],
                       actor="", identity="R-E", signature="e", now=self.now - timedelta(minutes=1))
        self.read(self.b, self.OLD)
        self.assertEqual(self.ask()["catalog_state"], "reading")

    def test_a_list_read_without_the_unit_table_is_not_taken_as_complete(self):
        self.old_read()
        self.version = "1.12.78"
        self.beat(self.a)
        self.ask()
        self.read(self.a, {**self.OLD, "units": []})           # 新版读回了物料，单位表没读到
        self.assertFalse(refresh.full_catalog(pool.facts("CONN", KEYS["DEMO02"])["_catalog_version"]))
        self.assertEqual(self.ask()["catalog_state"], "failed")
        self.now += timedelta(minutes=11)
        self.assertEqual(self.ask()["catalog_state"], "reading")
        self.read(self.a, self.NEW)
        self.assertTrue(refresh.full_catalog(pool.facts("CONN", KEYS["DEMO02"])["_catalog_version"]))

    def test_the_older_computer_still_reads_while_the_updated_one_is_off(self):
        self.old_read()
        self.version = "1.12.78"
        self.beat(self.a)
        fake.PRESENCE["CONN"]["CCD-OLD"] = {**fake.PRESENCE["CONN"]["CCD-OLD"], "online": False}
        self.assertEqual(self.ask()["catalog_state"], "offline")
        self.version = "1.12.49"
        self.beat(self.b)
        self.now += timedelta(minutes=31)
        refresh.create(self.doc, "account_set", KEYS["DEMO02"], state.scope(KEYS["DEMO02"], "express")[2],
                       actor="", identity="R-D", signature="d", now=self.now - timedelta(minutes=1))
        self.assertIsNotNone(self.lease(self.b))

    def test_an_updated_computer_that_is_off_or_cannot_read_says_so_and_never_loops(self):
        self.old_read()
        self.version = "1.12.78"
        self.beat(self.a)
        fake.PRESENCE["CONN"]["CCD-OLD"] = {**fake.PRESENCE["CONN"]["CCD-OLD"], "online": False}
        self.assertEqual(self.ask()["catalog_state"], "offline")
        fake.PRESENCE["CONN"]["CCD-OLD"] = {**fake.PRESENCE["CONN"]["CCD-OLD"], "online": True}
        self.assertEqual(self.ask()["catalog_state"], "reading")
        self.beat(self.a, refresh=self.lease(self.a), error="ERR_TARGET_CATALOG_SCAN_FAILED")   # 旧版那台不算能接手的
        found = self.ask()
        self.assertEqual((found["catalog_state"], found["error_code"]), ("failed", "ERR_TARGET_CATALOG_SCAN_FAILED"))
        self.now += timedelta(minutes=11)
        self.assertEqual(self.ask()["catalog_state"], "reading")
        self.read(self.a, {**self.NEW, "products": [], "truncated": []})   # 新版读回物料是空的：这几版读不到会报失败，空就是真空
        self.assertNotIn("catalog_state", self.ask())

    def test_the_computer_the_asker_is_at_reads_first(self):
        fake.PRESENCE["CONN"]["CCD-B"] = {**fake.PRESENCE["CONN"]["CCD-B"], "users": frozenset({"owner@example.com"}),
                                          "page": "page-b"}
        fake.PRESENCE["CONN"]["CCD-OLD"] = {**fake.PRESENCE["CONN"]["CCD-OLD"],
                                            "users": frozenset({"owner@example.com"})}
        self.pages["owner@example.com"] = "page-b"
        self.ask()
        self.assertIsNone(self.lease(self.a))                  # 先让给他在用的这台（最多 15 秒）
        self.assertEqual(self.lease(self.b)["account_set_key"], KEYS["DEMO02"])

    def test_a_read_whose_computer_went_quiet_moves_on(self):
        self.ask()
        self.lease(self.a)
        self.now += timedelta(seconds=refresh.LEASE_SECONDS + 1)
        fake.PRESENCE["CONN"]["CCD-OLD"] = {**fake.PRESENCE["CONN"]["CCD-OLD"], "online": False}
        self.assertEqual(self.lease(self.b)["account_set_key"], KEYS["DEMO02"])


if __name__ == "__main__":
    unittest.main()
