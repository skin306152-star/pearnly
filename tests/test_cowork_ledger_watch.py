"""Cowork 接上 CC 桌面版的账套盯守（`connections.ledger_watch`，12-15）：电脑报某本账套变了 → 在用的当场请它按账套读、
读的时候又变了读完再读、Cowork 不用的类不读、没人用的只记下变化；要盯的名单是在用、够得到的账套（本机路径与数据根）。

借 `test_cowork_any_set_catalog` 的心跳与租读替身（真 `plan_report` + `collector.ingest`）。
"""
import pathlib
import sys
import unittest
from datetime import timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_cowork_any_set_catalog as base  # noqa: E402  （装好替身）

from pearnly_cowork.connections import account_masters, ledger_watch  # noqa: E402

KEYS, SETS, EXP, DB = base.KEYS, base.SETS, base.EXP, base.DB


class LedgerWatch(unittest.TestCase):
    def setUp(self):
        base.fake.CACHE.values.clear()
        base.AnySetCatalog.setUp(self)

    heartbeat = base.AnySetCatalog.heartbeat
    lease = base.AnySetCatalog.lease
    refreshes = base.AnySetCatalog.refreshes
    read_demo02 = base.AnySetCatalog.read_demo02

    def changes(self, key, *tables, now=None):
        return ledger_watch.receive(self.doc, self.pc.device, [{"key": key, "tables": list(tables)}], now or self.now)

    def test_a_change_to_the_selected_set_is_read_at_once_even_though_its_masters_are_fresh(self):
        before = account_masters.ensure(self.doc, KEYS["DEMO01"], "", self.now)
        self.assertNotIn("requested", before)   # 所选、刚报过：平时不另排
        asked = self.changes(KEYS["DEMO01"], "ISTAB", now=self.now + timedelta(seconds=5))
        self.assertEqual(asked, [KEYS["DEMO01"]])
        self.assertEqual(len(self.refreshes("requested")), 1)
        # 在读时又报一次：不再排、不打断
        self.assertEqual(self.changes(KEYS["DEMO01"], "ARMAS", now=self.now + timedelta(seconds=9)), [])
        self.assertEqual(len(self.refreshes()), 1)

    def test_tables_cowork_does_not_use_are_not_read(self):
        self.assertEqual(self.changes(KEYS["DEMO01"], "STCRD", "ARTRN", "STLOC"), [])
        self.assertIsNone(ledger_watch.changed_at("CONN", KEYS["DEMO01"]))
        self.assertEqual(self.refreshes(), [])

    def test_a_set_nobody_uses_is_only_marked_and_read_when_someone_uses_it(self):
        self.assertEqual(self.changes(KEYS["DEMO03"], "APMAS"), [])
        self.assertIsNotNone(ledger_watch.changed_at("CONN", KEYS["DEMO03"]))
        self.assertEqual(self.refreshes(), [])
        used = account_masters.ensure(self.doc, KEYS["DEMO03"], "owner@example.com", self.now + timedelta(minutes=1))
        self.assertTrue(used.get("requested"))

    def test_a_set_read_minutes_ago_is_read_again_when_it_changes(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.read_demo02()
        five = self.now + timedelta(minutes=5)
        self.assertIsNone(account_masters.ensure(self.doc, KEYS["DEMO02"], "", five).get("requested"))  # 30 分钟内不补读
        self.assertEqual(self.changes(KEYS["DEMO02"], "GLACC", now=five), [KEYS["DEMO02"]])

    def test_a_change_during_a_read_is_read_again_after_it_and_only_once(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)   # 请读（变化之前）
        self.assertEqual(self.changes(KEYS["DEMO02"], "ISTAB", now=self.now + timedelta(seconds=3)), [])  # 在读：只记下
        self.read_demo02()
        later = self.now + timedelta(seconds=40)
        self.assertEqual(ledger_watch.settle(self.doc, self.pc.device, later), [KEYS["DEMO02"]])   # 读完再读一次
        self.assertEqual(ledger_watch.settle(self.doc, self.pc.device, later + timedelta(seconds=60)), [])  # 不会每拍都读

    def test_a_set_somebody_waits_for_is_read_before_the_ones_the_watch_queued(self):
        # D-190：盯守先排了 DEMO02，人后要 DEMO03：先读 DEMO03；人要的正是排着的 DEMO02 时，把它提到前面
        def queue(name, actor, seconds):
            return account_masters.ensure(self.doc, KEYS[name], actor, self.now + timedelta(seconds=seconds))

        self.assertTrue(queue("DEMO02", "", 0).get("requested"))
        self.assertTrue(queue("DEMO03", "owner@example.com", 5).get("requested"))
        actors = lambda: {row.account_set_key: row.actor for row in self.refreshes("requested")}
        self.assertEqual(actors(), {KEYS["DEMO02"]: "", KEYS["DEMO03"]: "owner@example.com"})
        leased = self.lease(SETS["DEMO01"], self.now + timedelta(seconds=30))
        self.assertEqual(leased["account_set_key"], KEYS["DEMO03"])
        self.assertTrue(queue("DEMO02", "owner@example.com", 31).get("requested"))   # 提到前面：调用方照样提交
        self.assertEqual(actors(), {KEYS["DEMO02"]: "owner@example.com"})
        self.assertNotIn("requested", queue("DEMO02", "owner@example.com", 32))      # 已经记了人：不再动

    def test_pressing_refresh_on_a_set_the_watch_queued_moves_it_forward(self):
        # D-190：人点「重新读取」并到自动排着的那件上：记上他，不是只把时刻改新、反而排到最后
        import types
        from unittest import mock

        with mock.patch.dict(sys.modules, {"frappe.utils.password": types.SimpleNamespace(
                get_decrypted_password=None)}), mock.patch.object(sys.modules["frappe"], "whitelist", lambda *a, **k: (lambda fn: fn), create=True):
            from pearnly_cowork.connections import service

        account_masters.ensure(self.doc, KEYS["DEMO02"], "", self.now)
        with mock.patch.object(service.access, "require_connection", lambda doc, **kw: "owner@example.com"), \
                mock.patch.object(service, "_collector_available", lambda doc: True):
            service.request_refresh("CONN", "k-1", KEYS["DEMO02"])
        self.assertEqual([row.actor for row in self.refreshes("requested")], ["owner@example.com"])

    def test_a_scope_whose_last_read_is_gone_can_still_be_used(self):
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.read_demo02()
        DB.docs["Cowork ERP Refresh"].clear()   # 那次读的行不在了：当没排着，不报错
        found = account_masters.ensure(self.doc, KEYS["DEMO01"], "owner@example.com", self.now)
        self.assertEqual(found["state"], "ready")
        account_masters.refresh.wanted(self.doc, account_masters.state.scope(KEYS["DEMO02"], "express")[2], "owner@example.com")

    def test_a_failed_read_after_the_change_does_not_loop(self):
        self.changes(KEYS["DEMO01"], "ISTAB", now=self.now + timedelta(seconds=5))
        leased = self.lease(SETS["DEMO01"], self.now + timedelta(seconds=6))
        self.heartbeat(refresh=leased, error="ERR_ACCOUNT_UNREADABLE")
        self.assertEqual(ledger_watch.settle(self.doc, self.pc.device, self.now + timedelta(minutes=1)), [])
        self.assertIsNone(ledger_watch.changed_at("CONN", KEYS["DEMO01"]))   # 变化之后已经请过一次：记号清掉

    def test_a_change_reported_while_a_read_fails_is_read_once_after_the_failure(self):
        # 12-17 D6 同类核对：断开那一刻报的「全部」排的读失败（服务器不在）；重连后的「全部」赶上它还在读，只记下了。
        # 下一拍心跳（settle）见变化晚于那次请读、那次已失败 → 再请读一次，之后不再每拍都读
        self.changes(KEYS["DEMO01"], "*", now=self.now + timedelta(seconds=5))                 # 断开：请读
        self.assertEqual(self.changes(KEYS["DEMO01"], "*", now=self.now + timedelta(seconds=8)), [])   # 重连：在读，只记下
        leased = self.lease(SETS["DEMO01"], self.now + timedelta(seconds=9))
        self.heartbeat(refresh=leased, error="ERR_ACCOUNT_UNREADABLE")                       # 断开那次读失败
        later = self.now + timedelta(minutes=1)
        self.assertEqual(ledger_watch.settle(self.doc, self.pc.device, later), [KEYS["DEMO01"]])
        self.assertEqual(ledger_watch.settle(self.doc, self.pc.device, later + timedelta(seconds=60)), [])

    def test_unknown_sets_and_shapes_are_ignored(self):
        self.assertEqual(ledger_watch.receive(self.doc, self.pc.device, [{"key": r"c:\elsewhere", "tables": ["ARMAS"]},
                                                                          "bad", {"key": KEYS["DEMO01"]}], self.now), [])
        self.assertEqual(self.refreshes(), [])

    def test_the_watch_list_is_the_sets_in_use_with_this_computers_paths(self):
        found = ledger_watch.watch_books(self.doc, self.pc.device, self.now)
        self.assertEqual(found, [{"key": KEYS["DEMO01"], "path": SETS["DEMO01"], "root": EXP}])
        account_masters.ensure(self.doc, KEYS["DEMO02"], "owner@example.com", self.now)
        self.read_demo02()   # 新多了一份在用的账套资料：名单缓存清掉，下一拍就带上
        keys = {item["key"] for item in ledger_watch.watch_books(self.doc, self.pc.device, self.now)}
        self.assertEqual(keys, {KEYS["DEMO01"], KEYS["DEMO02"]})
        ledger_watch.forget("CONN")
        self.assertEqual(ledger_watch.watch_books(self.doc, self.pc.device, self.now + timedelta(days=31)), [])
        self.assertEqual(ledger_watch.watch_books(self.doc, "CCD-OTHER", self.now), [])   # 别的电脑够不到：不给它

    def test_the_heartbeat_step_replies_the_list_and_a_failing_change_never_blocks_it(self):
        from unittest import mock

        step = ledger_watch.heartbeat_step
        base.fake.DB.savepoint = getattr(base.fake.DB, "savepoint", lambda name: None)
        body = {"ledger_changes": [{"key": KEYS["DEMO01"], "tables": ["ISTAB"]}]}
        found = step(self.doc, self.pc.device, body, False, self.now)
        self.assertEqual([item["key"] for item in found], [KEYS["DEMO01"]])
        self.assertEqual(len(self.refreshes("requested")), 1)
        self.assertIsNone(step(self.doc, self.pc.device, body, True, self.now))   # 离线那拍不带名单
        logged = []
        with mock.patch.object(ledger_watch, "receive", side_effect=RuntimeError("broken")), \
                mock.patch.object(base.fake.DB, "rollback", lambda **kw: None, create=True), \
                mock.patch.object(sys.modules["frappe"], "log_error", lambda **kw: logged.append(kw["title"])), \
                mock.patch.object(sys.modules["frappe"], "get_traceback", lambda: "tb", create=True):
            again = step(self.doc, self.pc.device, body, False, self.now)
        self.assertEqual([item["key"] for item in again], [KEYS["DEMO01"]])   # 收变化出错：名单照给
        self.assertEqual(logged, ["Cowork ledger watch failed"])


class MrerpCheckAtUse(unittest.TestCase):
    """Cowork 的 MR.ERP 用时再核（12-15）：打开选项时 120 秒内只排一次、只用热会话（不登录）、没热会话什么都不写。"""

    def setUp(self):
        import types
        from unittest import mock

        password = types.ModuleType("frappe.utils.password")
        password.get_decrypted_password = lambda *a, **k: "secret"
        service = types.ModuleType("pearnly_cowork.connections.service")   # 真模块拖进网页接口；这里只要两个存结果的口子
        service.observe_mrerp_menus = service.observe_mrerp_masters = lambda *a, **k: None
        menu_read = types.ModuleType("pearnly_core.mrerp.menu_read")   # 真读取要网络库；这里替身在用例里换
        menu_read.read = lambda *a, **k: (None, None, "ERR_NO_SESSION", None)
        sys.modules.pop("pearnly_cowork.connections.mrerp_menu_reader", None)
        patcher = mock.patch.dict(sys.modules, {"frappe.utils.password": password,
                                                "pearnly_cowork.connections.service": service,
                                                "pearnly_core.mrerp.menu_read": menu_read})
        patcher.start()
        self.addCleanup(patcher.stop)
        base.fake.CACHE.values.clear()
        from pearnly_cowork.connections import mrerp_menu_reader

        self.reader = mrerp_menu_reader

    def test_queued_once_and_never_logs_in(self):
        from unittest import mock

        queued = []
        from pearnly_cowork.connections import mrerp_warm

        with mock.patch("pearnly_core.transaction.queue.enqueue_once", lambda method, **kw: queued.append(kw)):
            mrerp_warm.warm_soon("MR-1", "C1:DB", "owner@example.com")
            mrerp_warm.warm_soon("MR-1", "C1:DB", "owner@example.com")
        self.assertEqual(len(queued), 1)
        self.assertEqual((queued[0]["warm"], queued[0]["manual"]), (True, False))
        self.assertTrue(queued[0]["job_id"].startswith("cowork-mrerp-warm::"))   # 不与人点的那次去重撞在一起

    def test_no_warm_session_writes_nothing(self):
        from unittest import mock

        doc = base.Doc(name="MR-1", adapter="mrerp", enabled=1, config_json="{}", workspace="W", client="")
        seen, wrote = [], []
        with mock.patch.object(self.reader.state, "read", lambda *a, **k: doc), \
                mock.patch.object(self.reader.access, "require_connection", lambda *a, **k: "owner@example.com"), \
                mock.patch.object(self.reader, "read", lambda lease, key, manual, login: seen.append(login) or
                                  (None, None, "ERR_NO_SESSION", None)), \
                mock.patch.object(self.reader.service, "observe_mrerp_menus", lambda *a, **k: wrote.append(a)), \
                mock.patch.object(base.fake.DB, "commit", lambda: None, create=True), \
                mock.patch.object(base.fake.DB, "rollback", lambda: None, create=True), \
                mock.patch.object(sys.modules["frappe"], "set_user", lambda user: None, create=True):
            self.reader.run("MR-1", "C1:DB", "owner@example.com", warm=True)
        self.assertEqual((seen, wrote), ([False], []))

    def test_warm_read_with_menus_but_no_masters_keeps_the_masters(self):
        # 用时再核菜单读成、主档那页没读成：菜单照存，主档默认值不记成出错（补审 12-15）
        from unittest import mock

        doc = base.Doc(name="MR-1", adapter="mrerp", enabled=1, config_json="{}", workspace="W", client="")
        menus, masters = [], []
        with mock.patch.object(self.reader.state, "read", lambda *a, **k: doc), \
                mock.patch.object(self.reader.access, "require_connection", lambda *a, **k: "owner@example.com"), \
                mock.patch.object(self.reader, "read", lambda lease, key, manual, login: ([{"menu": 1}], None, None, "ERR_MASTERS")), \
                mock.patch.object(self.reader.service, "observe_mrerp_menus", lambda *a, **k: menus.append(a)), \
                mock.patch.object(self.reader.service, "observe_mrerp_masters", lambda *a, **k: masters.append(a)), \
                mock.patch.object(base.fake.DB, "commit", lambda: None, create=True), \
                mock.patch.object(base.fake.DB, "rollback", lambda: None, create=True), \
                mock.patch.object(sys.modules["frappe"], "set_user", lambda user: None, create=True):
            self.reader.run("MR-1", "C1:DB", "owner@example.com", warm=True)
        self.assertEqual((len(menus), masters), (1, []))

    def test_not_queued_keeps_the_next_open_free_to_try(self):
        # 排队失败不占 120 秒：下一次打开照样再排（补审 12-15）
        from unittest import mock

        from pearnly_cowork.connections import mrerp_warm

        def fail(method, **kw):
            raise RuntimeError("queue down")

        queued = []
        with mock.patch.object(sys.modules["frappe"], "log_error", lambda *a, **k: None, create=True):
            with mock.patch("pearnly_core.transaction.queue.enqueue_once", fail):
                mrerp_warm.warm_soon("MR-1", "C1:DB", "owner@example.com")
            with mock.patch("pearnly_core.transaction.queue.enqueue_once", lambda method, **kw: queued.append(kw)):
                mrerp_warm.warm_soon("MR-1", "C1:DB", "owner@example.com")
        self.assertEqual(len(queued), 1)


if __name__ == "__main__":
    unittest.main()
