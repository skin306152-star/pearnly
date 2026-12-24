"""账本变化即时同步（评估与主会话审定 docs/work/2026-11-22-ledger-instant-sync.md）：不连库的检查。

- 共用约定 `pearnly_core.ledger_sync.contracts`：Express 表名 → 类别、心跳 ``ledger_changes`` 的净化（只认这台电脑报过的账套、
  认识的表，``*`` 当全部）、一条变化的规范形状；
- 共用机器通道心跳（`cc_desktop.machine`）：变化交给产品、出错不挡心跳；回复带要盯的账套（只这台电脑够得到的、本机路径），
  按电脑缓存；
- ERP 一侧（`express.live`）：按账套找现用它的公司，主档类 → 当场排读，应收 → 在用收款的账套整本刷新；要盯的 = 已接公司的
  现用账套。
"""
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()

from pearnly_core.ledger_sync import contracts as L  # noqa: E402


class Contracts(unittest.TestCase):
    def test_express_table_names_map_to_kinds(self):
        self.assertEqual(L.table_kind("ARMAS.DBF"), L.CUSTOMER)
        self.assertEqual(L.table_kind(r"\\fileserver\d$\ACCOUNT\70EXP\test\stloc.cdx"), L.STOCK)
        self.assertEqual(L.table_kind("ARTRN.DBF"), L.RECEIVABLE)
        self.assertEqual(L.table_kind("PEARNLY.LCK"), "")
        self.assertEqual(L.table_kind("LIS1122.TMP"), "")

    def test_only_known_books_and_tables_are_taken(self):
        raw = [{"key": "k1", "tables": ["ARMAS.DBF", "junk.tmp"]},
               {"key": "k2", "tables": ["*"]},
               {"key": "stranger", "tables": ["ARMAS"]},
               {"key": "k1", "tables": ["ARTRN"]},
               {"key": "k3", "tables": ["PEARNLY.LCK"]},
               "bad", {"key": "k1", "tables": "ARMAS"}]
        found = L.express_changes(raw, ["k1", "k2", "k3"])
        self.assertEqual(found, {"k1": {L.CUSTOMER, L.RECEIVABLE}, "k2": set(L.KINDS)})
        self.assertEqual(L.express_changes(raw, []), {})
        self.assertEqual(L.express_changes("nope", ["k1"]), {})

    def test_charts_and_stock_groups_are_settings_and_doc_books_are_not_watched(self):
        self.assertEqual(L.table_kind("GLACC.DBF"), L.SETTINGS)
        self.assertEqual(L.table_kind("isacc.cdx"), L.SETTINGS)
        self.assertEqual(L.table_kind("ISRUN.DBF"), "")   # 流水号每张单都变：不收

    def test_a_heartbeat_with_many_books_is_not_cut_short(self):
        keys = [f"k{i}" for i in range(600)]
        found = L.express_changes([{"key": key, "tables": ["ARMAS"]} for key in keys], keys)
        self.assertEqual(len(found), 600)
        too_many = L.express_changes([{"key": "k1", "tables": ["ARMAS"] + ["junk"] * 100}], ["k1"])
        self.assertEqual(too_many, {"k1": set(L.KINDS)})   # 表名多得离谱：整本当全部变了，不截断丢掉

    def test_a_change_has_one_shape_for_every_ledger(self):
        self.assertEqual(L.change(L.MRERP, "15:1", ["customer", "nope"], L.PROBE),
                         {"ledger": "mrerp", "book_key": "15:1", "kinds": ["customer"], "source": "probe"})
        self.assertEqual(L.change(L.EXPRESS_CLOUD, "x", ["*"], L.WATCH)["kinds"], sorted(L.KINDS))
        with self.assertRaises(ValueError):
            L.change("sap", "x", [], L.WATCH)
        with self.assertRaises(ValueError):
            L.change(L.EXPRESS, "x", [], "guess")

    def test_the_shared_package_stays_free_of_the_framework(self):
        import ast
        for path in (ROOT / "apps/pearnly_core/pearnly_core/ledger_sync").glob("*.py"):
            names = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names |= {alias.name.split(".")[0] for alias in node.names}
                elif isinstance(node, ast.ImportFrom):
                    names.add((node.module or "").split(".")[0])
            self.assertFalse(names & {"frappe", "requests", "pearnly_erp_portal", "pearnly_cowork"}, path.name)


class Heartbeat(unittest.TestCase):
    def setUp(self):
        from pearnly_core.cc_desktop import machine
        self.machine = machine
        store = {}
        cache = types.SimpleNamespace(get_value=store.get,
                                      set_value=lambda key, value, expires_in_sec=None: store.__setitem__(key, value),
                                      delete_value=lambda key: store.pop(key, None))
        self.store = store
        self.errors = []
        self.calls = []
        rows = {"k1": types.SimpleNamespace(path=r"S:\70EXP\T9", root=r"S:\70EXP"),
                "k2": types.SimpleNamespace(path=r"C:\PearnlyExpress\70EXP\X", root="")}
        patches = [mock.patch.object(frappe, "cache", cache, create=True),
                   mock.patch.object(frappe, "log_error", lambda **kw: self.errors.append(kw), create=True),
                   mock.patch.object(frappe, "get_traceback", lambda: "", create=True),
                   mock.patch.object(frappe.db, "savepoint", lambda name: None, create=True),
                   mock.patch.object(frappe.db, "rollback", lambda save_point=None: self.calls.append(("rollback",)),
                                     create=True),
                   mock.patch.object(machine.books, "readable", lambda device: rows)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.context = types.SimpleNamespace(device="PCD-1")

    def test_changes_reach_the_product_for_known_books_only(self):
        with mock.patch.object(self.machine.products, "ledger_changed",
                               lambda device, changes: self.calls.append((device, changes))):
            self.machine._changes(self.context, {"ledger_changes": [{"key": "k1", "tables": ["STMAS.DBF"]},
                                                                    {"key": "zz", "tables": ["ARMAS"]}]})
            self.machine._changes(self.context, {})  # 旧版 CC 桌面版不带：什么都不做
        self.assertEqual(self.calls, [("PCD-1", {"k1": {L.PRODUCT}})])

    def test_a_product_error_never_breaks_the_heartbeat(self):
        def broken(device, changes):
            raise RuntimeError("boom")

        with mock.patch.object(self.machine.products, "ledger_changed", broken):
            self.machine._changes(self.context, {"ledger_changes": [{"key": "k1", "tables": ["*"]}]})
        self.assertEqual(self.calls, [("rollback",)])
        self.assertEqual(len(self.errors), 1)

    def test_the_watch_list_is_this_computers_paths_and_is_cached(self):
        asked = []
        with mock.patch.object(self.machine.products, "watch_books", lambda device: asked.append(device) or ["k1", "k9"]):
            first = self.machine._watch_reply("PCD-1")
            second = self.machine._watch_reply("PCD-1")
            self.machine.forget_watch("PCD-1")
            self.machine._watch_reply("PCD-1")
        self.assertEqual(first, [{"key": "k1", "path": r"S:\70EXP\T9", "root": r"S:\70EXP"}])  # k9 这台够不着
        self.assertEqual(first, second)
        self.assertEqual(asked, ["PCD-1", "PCD-1"])


class ErpSide(unittest.TestCase):
    def setUp(self):
        from pearnly_erp_portal.express import live
        self.live = live
        self.kicked, self.receivables = [], []
        masters = types.SimpleNamespace(kick=self.kicked.append, linked_companies=lambda: [
            types.SimpleNamespace(name="CO-1"), types.SimpleNamespace(name="CO-2"), types.SimpleNamespace(name="CO-3")])
        push = types.SimpleNamespace(linked=lambda company: company != "CO-OFF")
        express = sys.modules.get("pearnly_erp_portal.express")
        patches = [mock.patch.object(express, "masters", masters, create=True),
                   mock.patch.object(express, "push", push, create=True),
                   mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.masters": masters,
                                                 "pearnly_erp_portal.express.push": push}),
                   mock.patch.object(live, "_receivables", lambda company, book: self.receivables.append(company)),
                   mock.patch.object(live, "_current", lambda row: {"CO-1": {"key": "k1"}, "CO-2": {"key": "k2"},
                                                                    "CO-OFF": {"key": "k1"}}.get(row.name)),
                   mock.patch.object(frappe.db, "get_value", lambda *a, **k: 0, create=True)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_master_kinds_read_now_and_receivables_refresh(self):
        companies = {"k1": [(types.SimpleNamespace(name="CO-1"), {"key": "k1"}),
                            (types.SimpleNamespace(name="CO-OFF"), {"key": "k1"})],
                     "k2": [(types.SimpleNamespace(name="CO-2"), {"key": "k2"})]}
        with mock.patch.object(self.live, "_companies_of", lambda key: companies.get(key, [])):
            self.live.ledger_changed("PCD-1", {"k1": {L.CUSTOMER, L.RECEIVABLE}, "k2": {L.RECEIVABLE}, "k9": {L.STOCK}})
        self.assertEqual(self.kicked, ["CO-1"])          # 断开的公司不排
        self.assertEqual(self.receivables, ["CO-1", "CO-2"])

    def test_masters_handed_in_are_landed_at_once_for_companies_reading_that_book(self):
        queued = []
        companies = {"k1": [(types.SimpleNamespace(name="CO-1"), {"key": "k1"}),
                            (types.SimpleNamespace(name="CO-IDLE"), {"key": "k1"})]}
        states = {"CO-1": "reading", "CO-IDLE": "ready"}
        masters = sys.modules["pearnly_erp_portal.express.masters"]
        with mock.patch.object(self.live, "_companies_of", lambda key: companies.get(key, [])), \
                mock.patch.object(frappe.db, "get_value", lambda doctype, name, field: states[name], create=True), \
                mock.patch.object(masters, "READING", "reading", create=True), \
                mock.patch.object(masters, "enqueue", lambda company, wait: queued.append((company, wait)), create=True):
            self.live.request_done("express_masters", "k1")
            self.live.request_done("express_marks", "k1")   # 看标记照旧由每分钟那一轮比
        self.assertEqual(queued, [("CO-1", 0)])

    def test_the_watch_list_is_the_current_book_of_each_linked_company(self):
        self.assertEqual(self.live.watch_books("PCD-1"), ["k1", "k2"])  # CO-3 没有现用账套（同期几份没选过）


    def test_books_read_before_are_watched_when_this_computer_reports_them(self):
        """12-18：读过（存着账套资料）、这台电脑报着的账套也盯，不设时限；没读过的、这台电脑没报的不盯。"""
        from pearnly_core.cc_desktop import books
        from pearnly_erp_portal.express import facts

        with mock.patch.object(books, "readable", lambda device: {"k1": 1, "old": 1, "never": 1}), \
                mock.patch.object(facts, "exists", lambda key: key in {"k1", "old", "elsewhere"}):
            self.assertEqual(self.live.watch_books("PCD-1"), ["k1", "k2", "old"])

    def test_a_read_book_no_company_uses_is_only_read_again(self):
        """读过、非现用的那本报主档变了：只请电脑重读（存资料），不排哪家公司的同步；只报应收的、没读过的不管。"""
        from pearnly_erp_portal.express import facts

        refreshed = []
        masters = sys.modules["pearnly_erp_portal.express.masters"]
        with mock.patch.object(self.live, "_companies_of", lambda key: []), \
                mock.patch.object(facts, "exists", lambda key: key == "old"), \
                mock.patch.object(masters, "refresh", refreshed.append, create=True):
            self.live.ledger_changed("PCD-1", {"old": {L.CUSTOMER}, "never": {L.CUSTOMER}})
            self.live.ledger_changed("PCD-1", {"old": {L.RECEIVABLE}})
        self.assertEqual((refreshed, self.kicked), (["old"], []))

    def test_a_read_book_handed_in_is_stored_not_landed(self):
        from pearnly_erp_portal.express import facts

        jobs = []
        masters = sys.modules["pearnly_erp_portal.express.masters"]
        with mock.patch.object(self.live, "_companies_of", lambda key: []), \
                mock.patch.object(facts, "exists", lambda key: key == "old"), \
                mock.patch.object(masters, "lane", lambda: "erp_masters", create=True), \
                mock.patch.object(masters, "_job_id", lambda name, key: f"{name}:{key}", create=True), \
                mock.patch("pearnly_core.transaction.queue.enqueue_latest", lambda method, **kw: jobs.append((method, kw["book_key"]))):
            self.live.request_done("express_masters", "old")
            self.live.request_done("express_masters", "never")
        self.assertEqual(jobs, [("pearnly_erp_portal.express.masters.store", "old")])


class _InvalidJobOperation(Exception):
    """RQ ``rq.exceptions.InvalidJobOperation`` 的替身（本测试不装 RQ）。"""


class TouchQueued(unittest.TestCase):
    """用时再核（`live.touch`）：去重时撞上同名旧任务刚过期（RQ 抛 InvalidJobOperation，11-28 生产 Error Log）→ 不带去重补排一次、
    不记错误日志；别的出错照旧记。"""

    def setUp(self):
        from pearnly_erp_portal.express import live
        self.live, self.calls, self.logged = live, [], []
        self.failures = []
        rq_exceptions = sys.modules.get("rq.exceptions")
        self.invalid = getattr(rq_exceptions, "InvalidJobOperation", None) or _InvalidJobOperation
        rq = sys.modules.get("rq") or types.ModuleType("rq")
        exceptions = rq_exceptions or types.SimpleNamespace(InvalidJobOperation=self.invalid)

        def enqueue(method, **kwargs):
            self.calls.append(kwargs)
            if self.failures:
                raise self.failures.pop(0)

        express = sys.modules.get("pearnly_erp_portal.express")
        masters = types.SimpleNamespace(lane=lambda: "erp-masters")
        patches = [mock.patch.dict(sys.modules, {"rq": rq, "rq.exceptions": exceptions,
                                                 "pearnly_erp_portal.express.masters": masters}),
                   mock.patch.object(express, "masters", masters, create=True),
                   mock.patch.object(frappe, "enqueue", enqueue, create=True),
                   mock.patch.object(frappe, "log_error", lambda **kw: self.logged.append(kw.get("title")), create=True),
                   mock.patch.object(frappe, "local", types.SimpleNamespace(site="t.example"), create=True)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        frappe.cache.delete_value(live.TOUCH_KEY + "CO-1")

    def test_a_just_expired_old_job_is_queued_again_without_deduplication(self):
        self.failures = [self.invalid("Failed to retrieve status for job: erp-ledger-touch")]
        self.live.touch("CO-1")
        self.assertEqual([call.get("deduplicate") for call in self.calls], [True, None])
        self.assertEqual({call["job_id"] for call in self.calls}, {"erp-ledger-touch:t.example:CO-1"})
        self.assertEqual(self.calls[1]["company"], "CO-1")
        self.assertEqual(self.logged, [])
        self.live.touch("CO-1")  # 120 秒内不再排
        self.assertEqual(len(self.calls), 2)

    def test_any_other_failure_is_still_logged(self):
        self.failures = [RuntimeError("redis down")]
        self.live.touch("CO-1")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.logged, ["ERP ledger check-at-use not queued"])

    def test_a_failing_second_try_is_logged(self):
        self.failures = [self.invalid("expired"), RuntimeError("redis down")]
        self.live.touch("CO-1")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.logged, ["ERP ledger check-at-use not queued"])

class MrerpSyncButton(unittest.TestCase):
    """公司页「同步 MR.ERP」（同「同步 Express」，管理员）：人点的入口——排整读、清被踢标记照常登录、做完推给本人。"""

    def test_the_mrerp_sync_button_reads_as_a_manual_entry(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/mrerp/api.py").read_text(encoding="utf-8")
        body = source[source.index("def sync_company("):source.index("def detach(")]
        self.assertIn("connection.require_admin()", body)  # 服务端拦，不靠前端隐藏
        self.assertIn("masters.start(company)", body)
        masters = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/mrerp/masters.py").read_text(encoding="utf-8")
        start = masters[masters.index("def start("):masters.index("def probe_soon(")]
        self.assertIn("queue(company, notify=frappe.session.user, manual=True)", start)
        page = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/company.js").read_text(encoding="utf-8")
        self.assertIn('MRERP + "sync_company"', page)
        self.assertIn('t("company.syncMrerp")', page)

    def test_the_warm_read_after_a_probe_never_logs_in(self):
        masters = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/mrerp/masters.py").read_text(encoding="utf-8")
        probe = masters[masters.index("def probe_soon("):masters.index("def run(")]
        self.assertIn("master_export.probe(lease", probe)
        self.assertIn("manual=False, warm=True", probe)
        self.assertIn("login=not warm", masters)


if __name__ == "__main__":
    unittest.main()
