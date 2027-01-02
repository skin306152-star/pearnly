"""本对话账套的共用层（A 线 11-12，R2-5：右栏显示 T.8，CC 却按票据日期另判写哪本、问了答了没记成目标）：
`pearnly_core.assistant.ledger` 与会话读写里接它的几处。

公司 + 月份 + 分店定出一本，存在会话 `project_ledger`；存的仍可选就用存的（用户选过的不被冲掉），失效了按产品默认补算；改月份时
选过的仍可选就保留，否则重算；CC 只能设用户在最近一张提问卡上选的那本；产品没声明、provider 出错一律当作没有，不挡发话。
Frappe 与引擎用 test_assistant 的替身（同一套会话表内存替身）。
"""
import datetime
import json
import sys
import types
import unittest
from unittest import mock

import test_assistant as base

frappe, contracts, _Row = base.frappe, base.contracts, base._Row
# 会话读写还导入个人排列（test_assistant 由排列的测试先载入，这里单独跑时自己载入）
setattr(sys.modules["pearnly_core.assistant"], "prefs",
        sys.modules.get("pearnly_core.assistant.prefs") or base._load("pearnly_core.assistant.prefs",
                                                                       base.CORE / "assistant/prefs.py"))
T7, T8, T9 = "EXP1|c:\\pearnlyexpress\\70exp\\t7sincer", "EXP1|c:\\pearnlyexpress\\70exp\\t8sincer", \
    "EXP1|c:\\pearnlyexpress\\70exp\\t9sincer"


class _LedgerProvider(base._Provider):
    """Cowork provider 的替身，另声明本对话账套：``books[(公司, 月份)] = (可选, 默认)``。"""

    LEDGER = True

    def __init__(self):
        super().__init__()
        self.books = {}
        self.broken = False
        self.cloud = set()
        self.calls = []

    def ledgers(self, ref, period, scope, user, mode=""):
        self.calls.append((ref, period, scope, user))
        if self.broken:
            raise RuntimeError("catalog")
        if ref in getattr(self, "unused", ()):
            return None  # 这家不用本对话账套（ERP 不接 Express 的公司）
        options, default = self.books.get((ref, period), ([], ""))
        if mode == "operator":  # 代录：产品只给能代录的（不含云端 Express，12-22）
            options = [item for item in options if item[0] not in self.cloud]
            default = default if default not in self.cloud else ""
        return {"options": [{"id": key, "label": label, "covers": covers} for key, label, covers in options],
                "default": default}


SAME_PERIOD = ([(T8, "T.8", True), (T9, "T.9", True), (T7, "T.7", False)], "")  # 同期两本、没记住现用的：未定
CHOSEN_T8 = ([(T8, "T.8", True), (T9, "T.9", True), (T7, "T.7", False)], T8)   # 记住了 T.8
ONLY_T7 = ([(T7, "T.7", True)], T7)                                            # 2024 年的月份：只有 T.7 覆盖


class LedgerTests(unittest.TestCase):
    OWNER = base.ProjectTests.OWNER

    def setUp(self):
        base.ProjectTests.setUp(self)
        self.provider = _LedgerProvider()
        sys.modules["fake_company_provider"] = self.provider
        self.ledger = sys.modules["pearnly_core.assistant.ledger"]
        self.provider.books = {("co_abc1", "2026-09"): CHOSEN_T8, ("co_abc1", "2026-10"): SAME_PERIOD,
                               ("co_abc1", "2024-05"): ONLY_T7, ("co_abc1", ""): CHOSEN_T8}
        frappe.session.user = self.OWNER
        self.row = self.db.rows[1]  # r2：挂在 co_abc1、2026-09、分店 00012
        patcher = mock.patch.object(frappe.local, "pearnly_assistant", None, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _ledger_writes(self):
        return [(name, values[self.ledger.FIELD], modified) for name, values, modified in self.db.writes
                if self.ledger.FIELD in values]

    # ── current ─────────────────────────────────────────────────────────────
    def test_a_stored_ledger_still_offered_is_kept(self):
        self.row["project_ledger"] = T9  # 用户在右栏选的 T.9（不是默认的 T.8）
        found = self.ledger.current(self.row)
        self.assertEqual((found["status"], found["id"], found["label"]), ("set", T9, "T.9"))
        self.assertEqual(self._ledger_writes(), [])
        self.assertEqual(self.provider.calls[-1], ("co_abc1", "2026-09", "00012", self.OWNER))

    def test_a_ledger_no_longer_offered_is_not_swapped_for_the_default_and_comes_back(self):
        """12-04 拼车 O2（写错账套）：对话选的那本此刻不在可选里（位置去掉、电脑不再报）——原来按默认算、存下，名单只剩另一本时
        对话账套就成了那一本、写进了它。现在：回未定 + ``missing``（存的那本），不存、不冲掉；它回来就又是它。没定过的照旧按默认。"""
        self.row["project_ledger"] = "EXP1|gone"  # 选过的那本此刻不在可选里
        modified = str(self.row.modified)
        found = self.ledger.current(self.row)
        self.assertEqual((found["status"], found["id"], found["missing"]), ("needed", "", "EXP1|gone"))
        self.assertEqual([item["id"] for item in found["options"]], [T8, T9, T7])  # 照列可选，请人选
        self.assertEqual(self._ledger_writes(), [])  # 不存：不把用户选的冲成空或别的一本
        self.assertEqual((self.row["project_ledger"], str(self.row.modified)), ("EXP1|gone", modified))
        self.assertIn("not connected right now", self.ledger.note(found))
        self.assertIn("Do not write to any other account set", self.ledger.note(found))
        # 它回来了（又在可选里）：就是它
        self.row["project_ledger"] = T9
        self.assertEqual((self.ledger.current(self.row)["status"], self.ledger.current(self.row)["id"]), ("set", T9))
        # 没定过的（空）：照旧按默认算并存下
        self.row["project_ledger"] = ""
        found = self.ledger.current(self.row)
        self.assertEqual((found["status"], found["id"]), ("set", T8))
        self.assertEqual(self._ledger_writes()[-1], ("r2", T8, False))

    def test_an_old_ledger_id_is_mapped_once_when_read_and_a_plan_with_it_is_not_changed(self):
        # 账套身份跨电脑（A 线 11-12）：Cowork 编号从「连接|键」改成与电脑无关的编号；11-12 以前存下的旧编号读时经 provider 的
        # canonical_ledger 映射成新编号并存下（只映射一次），写入计划里记着旧编号的不判 ledger_changed
        self.provider.canonical_ledger = lambda ref, value: {"OLD|t8": T8}.get(value, value)
        self.row["project_ledger"] = "OLD|t9-gone"
        found = self.ledger.current(self.row)  # 映射不出：同失效，未定 + missing，不换成默认（12-04 O2）
        self.assertEqual((found["status"], found["id"], found["missing"]), ("needed", "", "OLD|t9-gone"))
        self.row["project_ledger"] = "OLD|t8"
        self.row["period"] = "2026-10"  # 同期两本、没有默认：映射不出就会变成未定
        found = self.ledger.current(self.row)
        self.assertEqual((found["status"], found["id"]), ("set", T8))
        self.assertEqual(self._ledger_writes()[-1], ("r2", T8, False))
        self.assertTrue(self.ledger.same("co_abc1", "OLD|t8", T8))
        self.assertTrue(self.ledger.same("co_abc1", T8, T8))
        self.assertFalse(self.ledger.same("co_abc1", "OLD|t8", T9))
        del self.provider.canonical_ledger  # 产品没声明映射（ERP）：只按原样比
        self.assertFalse(self.ledger.same("co_abc1", "OLD|t8", T8))

    def test_an_old_id_from_an_open_page_or_kept_in_the_conversation_stays_the_same_book(self):
        """12-23：编号换了写法时，开着的页面手里还是旧编号、对话里存的也可能是旧编号——新建、改月份、选账套都认回同一本；
        改月份时不因存的是旧写法就换成默认；映射后仍不在可选里的照旧拒绝。"""
        self.provider.canonical_ledger = lambda ref, value: {"OLD|t8": T8, "OLD|t9": T9}.get(value, value)
        self.assertEqual(self.ledger.initial("co_abc1", "2026-10", "", self.OWNER, "OLD|t9"), T9)
        self.row["project_ledger"] = "OLD|t9"
        self.assertEqual(self.ledger.kept(self.row, "co_abc1", "2026-09", ""), T9)  # 默认是 T.8，不被冲掉
        self.assertEqual(self.ledger.kept(self.row, "co_abc1", "2026-10", "", "OLD|t8"), T8)
        for call in (lambda: self.ledger.initial("co_abc1", "2024-05", "", self.OWNER, "OLD|t9"),
                     lambda: self.ledger.kept(self.row, "co_abc1", "2024-05", "", "OLD|t9")):
            with self.assertRaises(contracts.ContractError):
                call()
        self.row["engine_code"] = base.CLAUDE
        self.assertEqual(self.ledger.choose("sesn_abc001", "OLD|t8")["ledger"], T8)
        self.assertEqual(self.ledger.choose("sesn_abc001", "OLD|gone")["status"], "refused")

    def test_no_ledger_without_a_company_a_declaration_or_a_working_provider(self):
        self.assertIsNone(self.ledger.current(self.db.rows[0]))  # 「最近」
        self.provider.broken = True
        self.assertIsNone(self.ledger.current(self.row))
        self.assertIn("Assistant ledger options failed", self.logged)
        self.provider.broken = False
        # 产品声明了、但这家不用本对话账套（ERP 不接 Express 的公司回 None）：当作没有，说明里也不叫 CC 问账套
        self.provider.unused = {"co_abc1"}
        self.assertIsNone(self.ledger.current(self.row))
        self.provider.unused = set()
        plain = base._Provider()
        sys.modules["fake_company_provider"] = plain  # 没声明 LEDGER（DMS）
        self.assertIsNone(self.ledger.current(self.row))
        self.assertEqual(self._ledger_writes(), [])

    def test_an_old_conversation_gets_its_ledger_when_it_speaks_and_the_note_says_it(self):
        # 老对话（字段新加，没存）发话时：公司说明后接账套说明段，并补算存下
        self.row["project_ledger"] = ""
        text, noted = self.projects.note(self.row, self.OWNER)
        self.assertIn("<company>ABC", text)
        self.assertIn("This conversation's account set is T.8", text)
        self.assertIn("never ask which account set", text)
        self.assertIn("Never choose an account set by the document date", text)
        self.assertEqual(self._ledger_writes(), [("r2", T8, False)])
        # 账套换了：说明变了、哈希变了，重带
        self.row["project_noted"] = noted
        self.row["project_ledger"] = T9
        text2, noted2 = self.projects.note(self.row, self.OWNER)
        self.assertIn("This conversation's account set is T.9", text2)
        self.assertNotIn(T9, text2)  # 已定时也只说名称（A 线 11-15）
        self.assertNotEqual(noted2, noted)
        # 未定：列出这个月的几本、问一次再用工具设
        self.row.update(period="2026-10", project_ledger="", project_noted="")
        text3, _noted = self.projects.note(self.row, self.OWNER)
        self.assertIn("not decided yet", text3)
        # 引导式录入第 1 期（与 A 线的接缝约定，docs/work/2026-11-12-cc-book-identity.md）：账套题改由引导卡出，说明叫模型调 pearnly_guide、不自己问
        self.assertIn("pearnly_guide", text3)
        self.assertNotIn("ask_user", text3)
        self.assertIn("T.8 (covers this month)", text3)
        self.assertNotIn(T8, text3)  # 给 CC 的说明只给名称，不给账套编号（内部编号，CC 会复述给人；A 线 11-15）
        # provider 出错：只带产品说明，不挡发话
        self.provider.broken = True
        text4, _noted = self.projects.note(self.row, self.OWNER)
        self.assertNotIn("conversation_account_set", text4)
        self.assertIn("<company>ABC", text4)

    def test_an_account_set_without_a_name_is_not_offered_by_its_id(self):
        """没有名称的账套不列：账套编号是内部编号，既不当名称显示，也不进给 CC 的说明（A 线 11-15）。"""
        self.provider.books[("co_abc1", "2026-11")] = ([(T8, "T.8", True), (T9, "", True), (T7, "  ", False)], "")
        found = self.ledger.options_of("co_abc1", "2026-11", "", self.OWNER, self.provider)
        self.assertEqual([(item["id"], item["label"]) for item in found["options"]], [(T8, "T.8")])
        self.row.update(period="2026-11", project_ledger="", project_noted="")
        text, _noted = self.projects.note(self.row, self.OWNER)
        self.assertIn("Account sets: T.8 (covers this month)", text)
        for key in (T8, T9, T7):
            self.assertNotIn(key, text)

    # ── 建、移 ────────────────────────────────────────────────────────────────
    def test_a_new_conversation_stores_the_ledger_when_one_can_be_decided(self):
        summary, doc = base.ProjectTests._create(self, project="co_abc1", period="2026-09", scope="00012")
        self.assertEqual((doc.project_ledger, summary["ledger"]), (T8, T8))
        _summary, doc = base.ProjectTests._create(self, project="co_abc1", period="2026-10")
        self.assertEqual(doc.project_ledger, "")  # 同期两本：未定，发话前问一次
        _summary, doc = base.ProjectTests._create(self)
        self.assertEqual(doc.project_ledger, "")

    # ── 新建页（测试机1 11-12：还没建会话时选不了账套，只能等 CC 问）─────────────────────────────────────────
    def test_the_new_page_reads_the_default_and_the_options_without_writing(self):
        writes = len(self.db.writes)
        out = self.sessions.ledger_options("co_abc1", "2026-09", "00012")
        self.assertEqual(out["default"], T8)
        self.assertEqual([(item["id"], item["label"], item["covers"]) for item in out["options"]],
                         [(T8, "T.8", True), (T9, "T.9", True), (T7, "T.7", False)])
        self.assertEqual(self.provider.calls[-1], ("co_abc1", "2026-09", "00012", self.OWNER))
        self.assertEqual(self.sessions.ledger_options("co_abc1", "2026-10", "")["default"], "")  # 同期两本：未定
        self.assertEqual(len(self.db.writes), writes)
        # 本人不能用的公司：同建对话的落点判据（projects.placement），拒绝
        with self.assertRaises(frappe.PermissionError):
            self.sessions.ledger_options("co_gone9", "2026-09", "")
        with self.assertRaises(frappe.PermissionError):
            self.sessions.ledger_options("", "2026-09", "")
        # 产品没有本对话账套（DMS）、provider 出错：空，不挡新建
        self.provider.broken = True
        self.assertEqual(self.sessions.ledger_options("co_abc1", "2026-09", ""), {"default": "", "options": []})
        self.provider.broken = False
        sys.modules["fake_company_provider"] = base._Provider()
        self.assertEqual(self.sessions.ledger_options("co_abc1", "2026-09", ""), {"default": "", "options": []})
        api_source = (base.CORE / "assistant/api.py").read_text(encoding="utf-8")
        self.assertIn('@frappe.whitelist(methods=["GET"])\ndef ledger_options(project, period=None, scope=None, mode=None):', api_source)

    def test_a_new_conversation_keeps_the_ledger_picked_on_the_new_page(self):
        # 同期两本、没记住（按函数是未定）：新建页选了 T.9 → 存 T.9，第一句之前账套就定了
        summary, doc = base.ProjectTests._create(self, project="co_abc1", period="2026-10", ledger=T9)
        self.assertEqual((doc.project_ledger, summary["ledger"]), (T9, T9))
        # 能定默认（T.8）时选了另一本：照选的
        _summary, doc = base.ProjectTests._create(self, project="co_abc1", period="2026-09", scope="00012", ledger=T9)
        self.assertEqual(doc.project_ledger, T9)
        # 不在这家这个月可选的里：同 move 口径按请求错误拒绝，不开远端会话、不建
        for wrong in ("EXP1|gone", T9):
            opened = []
            api = types.SimpleNamespace(open=lambda handle, metadata: opened.append(1) or ("sesn_new001", "idle"))
            period = "2024-05" if wrong == T9 else "2026-10"  # 2024 年只有 T.7
            with mock.patch.object(self.sessions.engine, "adapter", return_value=api), \
                    mock.patch.object(self.sessions.engine, "prepared", lambda api: {}), \
                    self.assertRaises(frappe.ValidationError):
                self.sessions.create(project="co_abc1", period=period, ledger=wrong)
            self.assertEqual(opened, [])
        # 没给：照函数算
        _summary, doc = base.ProjectTests._create(self, project="co_abc1", period="2026-09", scope="00012")
        self.assertEqual(doc.project_ledger, T8)

    def _operator(self):
        made = []
        tasks = types.ModuleType("pearnly_core.express_operator.tasks")
        tasks.create = lambda company, period, title, scope="", ledger="": made.append(
            (company, period, scope, ledger)) or {"name": "task0001", "session_id": "op_task0001"}
        products = types.ModuleType("pearnly_core.express_operator.products")
        products.enabled = lambda: True
        products.allowed = lambda user, company: company == "co_abc1"
        package = types.ModuleType("pearnly_core.express_operator")
        products.reason_text = lambda code: code
        package.tasks, package.products = tasks, products
        package.contracts = types.SimpleNamespace(OPERATOR_CLOUD="operator_cloud")
        patcher = mock.patch.dict(sys.modules, {"pearnly_core.express_operator": package,
                                                "pearnly_core.express_operator.tasks": tasks,
                                                "pearnly_core.express_operator.products": products})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.db.rows.append(_Row({"name": "r8", "session_id": "op_task0001", "user": self.OWNER,
                                  "engine_code": base.CLAUDE, "archived": 0, "starred": 0, "title": "op",
                                  "project": "co_abc1", "period": "2026-10", "operator_task": "task0001",
                                  "remote_ids": "[]", "project_ledger": T9,
                                  "modified": datetime.datetime(2026, 10, 15, 9, 0),
                                  "creation": datetime.datetime(2026, 10, 15, 9, 0)}))
        return made

    def test_a_new_operator_conversation_keeps_the_ledger_picked_on_the_new_page(self):
        made = self._operator()
        self.sessions.create(project="co_abc1", period="2026-10", mode="operator", ledger=T9)
        self.assertEqual(made, [("co_abc1", "2026-10", "", T9)])
        # 不在可选里：拒绝，不建任务
        with self.assertRaises(frappe.ValidationError):
            self.sessions.create(project="co_abc1", period="2024-05", mode="operator", ledger=T9)
        self.assertEqual(len(made), 1)
        # 没给：任务会话照函数算（open_operator 里），这里不带
        self.sessions.create(project="co_abc1", period="2026-09", mode="operator")
        self.assertEqual(made[-1], ("co_abc1", "2026-09", "", ""))

    def test_a_cloud_ledger_is_never_offered_in_operator_mode_and_an_old_choice_is_refused(self):
        """12-22 用户定：代录不含云端 Express，直写照旧。早先选着云端账套的代录对话：不能代录，改选本地的就能录。"""
        made = self._operator()
        self.provider.cloud = {T9}
        self.assertEqual([item["id"] for item in self.sessions.ledger_options("co_abc1", "2026-10", "")["options"]], [T8, T9, T7])
        offered = self.sessions.ledger_options("co_abc1", "2026-10", "", mode="operator")
        self.assertEqual([item["id"] for item in offered["options"]], [T8, T7])
        with self.assertRaisesRegex(frappe.ValidationError, "operator_cloud"):  # 没刷新的旧页面选着云端那本
            self.sessions.create(project="co_abc1", period="2026-10", mode="operator", ledger=T9)
        self.assertEqual(made, [])
        row = next(row for row in self.db.rows if row.get("operator_task") == "task0001")  # 存着 T.9
        self.assertEqual(self.ledger.operator_refusal_of(task="task0001"), "operator_cloud")
        found = self.ledger.of_task("task0001")
        self.assertEqual((found["status"], found["missing"], [item["id"] for item in found["options"]]), ("needed", T9, [T8, T7]))
        row["project_ledger"] = T8
        self.assertEqual(self.ledger.operator_refusal_of(session_id="op_task0001"), "")
        row.update(project_ledger=T9, operator_task="")  # 直写对话照写云端
        self.assertEqual((self.ledger.operator_refusal_of(session_id="op_task0001"), self.ledger.of_session("op_task0001")["id"]), ("", T9))

    def test_the_operator_session_stores_the_ledger_it_was_given(self):
        inserted = []

        class Doc(_Row):
            def insert(self, ignore_permissions=False):
                inserted.append(self)
                return self

        task = _Row({"name": "task0042", "owner": self.OWNER, "company": "co_abc1", "period": "2026-10", "title": ""})
        with mock.patch.object(self.sessions.frappe, "get_doc", lambda data: Doc(data), create=True), \
                mock.patch.object(self.sessions.frappe.db, "exists", lambda *a, **k: False, create=True):
            self.sessions.open_operator(task, scope="", ledger_id=T9)
            self.sessions.open_operator(_Row({**task, "name": "task0043"}), scope="")
        self.assertEqual([(doc.session_id, doc.project_ledger) for doc in inserted],
                         [("op_task0042", T9), ("op_task0043", "")])  # 没给：照函数（同期两本，未定）
        source = (base.CORE / "express_operator/tasks.py").read_text(encoding="utf-8")
        self.assertIn('def create(company, period, company_title: str = "", scope: str = "", ledger: str = "") -> dict:',
                      source)
        self.assertIn("sessions.open_operator(doc, scope=scope, ledger_id=ledger)", source)

    def test_moving_the_month_keeps_the_chosen_ledger_while_offered_else_recomputes(self):
        self.row["project_ledger"] = T9  # 用户选过 T.9
        with mock.patch.object(self.sessions, "owned", lambda sid, allow_archived=False: self.row):
            out = self.sessions.move("sesn_abc001", "co_abc1", period="2026-10", scope="00012")
            self.assertEqual(out["ledger"], T9)  # 新月份 T.9 仍可选：保留，不被默认冲掉
            self.assertEqual(self.db.writes[-1][1]["project_ledger"], T9)
            self.assertEqual(self.pushed[-1][0]["ledger"], T9)
            out = self.sessions.move("sesn_abc001", "co_abc1", period="2024-05", scope="00012")
            self.assertEqual(out["ledger"], T7)  # 2024 年只有 T.7：按新默认重算
            self.assertEqual(self.db.writes[-1][1]["project_ledger"], T7)
            # 右栏下拉选了一本：要在新的可选里
            out = self.sessions.move("sesn_abc001", "co_abc1", period="2026-10", scope="00012", ledger_id=T8)
            self.assertEqual((out["ledger"], self.row.project_ledger), (T8, T8))
            with self.assertRaises(frappe.ValidationError):
                self.sessions.move("sesn_abc001", "co_abc1", period="2024-05", scope="00012", ledger_id=T9)
        self.assertEqual(contracts.project_change("move", session="sesn_abc001", project="co_abc1", period="2026-10",
                                                  scope="", ledger=T8)["ledger"], T8)
        self.assertNotIn("ledger", contracts.project_change("move", session="sesn_abc001", project="co_abc1"))
        self.assertEqual(contracts.project_change("move", session="sesn_abc001", project="", ledger=T8)["ledger"], "")

    def test_a_ledger_the_month_put_there_by_itself_is_not_carried_into_another_month(self):
        """D-312（01-02 真写）：先停在没有账套覆盖的月份，自动摆上剩下的那本；换到有覆盖的月份，那个月说不出用哪本、该请人选，
        原来却沿用自动摆上的，写进了没人选过的账套。人点过的照旧留着。"""
        defaults = {"2027-01": T9, "2026-10": "", "2026-09": T8}
        options = [{"id": T8, "label": "T.8", "covers": True}, {"id": T9, "label": "T.9", "covers": True}]
        self.provider.ledgers = lambda ref, period, scope, user, *mode: {"options": options, "default": defaults[period]}
        with mock.patch.object(self.sessions, "owned", lambda sid, allow_archived=False: self.row):
            for start, stored, by, to, want, whose in (
                    ("2027-01", T9, "system", "2026-10", "", ""),            # 自动摆上的：新月份没有默认 → 未定，请人选
                    ("2027-01", T9, "system", "2026-09", T8, "system"),      # 自动摆上的：新月份有默认 → 用它，仍是系统摆的
                    ("2027-01", T9, "person", "2026-10", T9, "person"),      # 人点过的：仍可选就留着，恰好是原来那个月的默认也留着
                    ("2026-10", T9, "system", "2026-09", T8, "system"),      # 摆上以后那个月的默认变了（账套名单变过）：照旧算系统摆的
                    ("2027-01", T9, "", "2026-10", "", ""),                  # 以前的对话没记谁定的：是原来那个月的默认 = 系统摆的
                    ("2027-01", T8, "", "2026-10", T8, "person"),            # 同上：不是默认 = 人点的
                    ("2027-01", T9, "system", "2027-01", T9, "system")):     # 月份没变
                with self.subTest(start=start, stored=stored, by=by, to=to):
                    self.row.update(period=start, project_scope="", project_ledger=stored, project_ledger_by=by)
                    self.assertEqual(self.sessions.move("sesn_abc001", "co_abc1", period=to, scope="")["ledger"], want)
                    self.assertEqual(self.db.writes[-1][1]["project_ledger_by"], whose)
            self.row.update(period="2026-10", project_ledger="", project_ledger_by="")
            self.assertEqual(self.ledger.resolved(self.row)["status"], "needed")

    def test_a_ledger_nobody_chose_is_checked_against_the_month_of_the_document(self):
        """D-315（01-02 真写）：对话停在当月，自动摆上 T.9；直接传别的月份的票。按票的月份该用的正是它才写，否则停下问；人选过的照写。"""
        defaults = {"2027-01": T9, "2026-12": "", "2026-11": T8, "2026-09": T9, "2020-01": T9}
        self.provider.ledgers = lambda ref, period, scope, user, *mode: None if period == "2026-08" else {
            "options": [{"id": item, "label": item[-4:], "covers": period[:4] == "2026"} for item in (T8, T9)], "default": defaults[period]}
        self.row.update(period="2027-01", project_scope="", project_ledger=T9, operator_task="")
        reuse = types.SimpleNamespace(once=lambda key, work: work())
        patcher = mock.patch.dict(sys.modules, {"pearnly_core.express_rules": types.ModuleType("pearnly_core.express_rules"),
                                                "pearnly_core.express_rules.push": types.SimpleNamespace(reuse=reuse)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for by, day, fits in (("system", "2026-12-20", False),    # 那个月说不出用哪本
                              ("system", "2026-11-20", False),    # 那个月该用另一本：也不自己改投
                              ("system", "2026-09-20", True),     # 那个月就是它
                              ("system", "2020-01-05", True),     # 那个月没有账套覆盖：由会计期间判据停下
                              ("system", "2026-08-05", False),    # 那个月的账套读不出来
                              ("system", "", True), ("person", "2026-12-20", True), ("", "2026-12-20", False)):
            with self.subTest(by=by, day=day):
                self.row["project_ledger_by"] = by
                found = self.ledger.resolved(self.row)
                self.assertEqual((found["status"], found["id"]), ("set", T9))
                self.assertIs(self.ledger.fits(found, day), fits)
        # 卡上、CC 工具选了一次（哪怕选的就是摆着的那本）：算人选的，不再问
        self.row.update(project_ledger_by="system", engine_code=base.CLAUDE)
        self.assertEqual(self.ledger.choose("sesn_abc001", T9, by="guide")["status"], "set")
        self.assertEqual((self.db.writes[-1][1]["project_ledger"], self.db.writes[-1][1]["project_ledger_by"]), (T9, "person"))

    def test_who_chose_the_ledger_of_a_new_conversation(self):
        for chosen, picked, by in ((T8, False, "system"), (T8, True, "person"), (T9, False, "person"), ("", False, "")):   # 默认是 T.8
            with self.subTest(chosen=chosen, picked=picked):
                self.assertEqual(self.ledger.started_by("co_abc1", "2026-09", "", self.OWNER, chosen, picked=picked), by)
        self.provider.broken = True   # 名单读不出：没说是人点的就算系统摆的，写账前还会核
        self.assertEqual(self.ledger.started_by("co_abc1", "2026-09", "", self.OWNER, T8), "system")
        self.assertEqual(self.ledger.started_by("co_abc1", "2026-09", "", self.OWNER, T8, picked=True), "person")

    def test_the_page_reads_the_options_without_writing(self):
        self.row["project_ledger"] = ""
        self.row["engine_code"] = base.CLAUDE
        writes = len(self.db.writes)
        out = self.ledger.view("sesn_abc001")
        self.assertEqual(out["current"], T8)
        self.assertEqual([(item["id"], item["covers"]) for item in out["options"]], [(T8, True), (T9, True), (T7, False)])
        self.assertEqual(len(self.db.writes), writes)

    def test_no_account_set_to_choose_is_none_not_undecided(self):
        """12-05 testerp：这家这个月一本可选的都没有（候选为空）——原来同「有候选没定」一样回 needed，写入侧报「未选账套」、卡上
        却不出题（没得选），卡停在灰按钮。现在单独一种 ``none``：右栏读接口带上、给 CC 的说明说没有账套、不叫它问。"""
        self.provider.books[("co_abc1", "2026-12")] = ([], "")
        self.row.update(period="2026-12", project_ledger="", engine_code=base.CLAUDE)
        found = self.ledger.current(self.row)
        self.assertEqual((found["status"], found["id"], found["options"]), (self.ledger.NONE, "", []))
        self.assertEqual(self._ledger_writes(), [])
        # 右栏那一行照服务端翻好的「没有账套」显示（共用原因表那一句，同引导卡，不另造字）
        with mock.patch.object(frappe, "_", side_effect=lambda text, *a, **k: "没有账套" if text == "guide.reason.no_account_set" else text):
            self.assertEqual(self.ledger.view("sesn_abc001"), {"current": "", "options": [], "status": "none", "text": "没有账套"})
        note = self.ledger.note(found)
        self.assertIn("no account set", note)
        self.assertIn("Do not ask which account set", note)
        self.assertNotIn("pearnly_guide", note)
        # 有可选、没定的照旧是 needed（卡上问账套题）
        self.row["period"] = "2026-10"
        self.assertEqual(self.ledger.current(self.row)["status"], self.ledger.NEEDED)
        self.assertEqual(self.ledger.view("sesn_abc001")["status"], "needed")
        self.assertNotIn("text", self.ledger.view("sesn_abc001"))

    def test_a_chosen_ledger_gone_with_nothing_left_stays_undecided_with_missing(self):
        """选定的那本没连上、此刻一本都不剩：仍按「选定的未连接」说（``missing``），不改说成没有账套。"""
        self.provider.books[("co_abc1", "2026-12")] = ([], "")
        self.row.update(period="2026-12", project_ledger="EXP1|gone")
        found = self.ledger.current(self.row)
        self.assertEqual((found["status"], found["missing"]), (self.ledger.NEEDED, "EXP1|gone"))
        self.assertIn("not connected right now", self.ledger.note(found))

    def test_a_ledger_picked_on_the_page_is_handed_to_the_product_to_remember_but_not_one_cc_set(self):
        # 11-28 真机：在选择器里选了 Z1，再选一次公司又回到默认——人选的交给产品记住（问一次记住）
        self.row.update(period="2026-10", project_ledger="")
        kept = []
        self.provider.remember_ledger = lambda ref, period, ledger_id, user: kept.append((ref, period, ledger_id))
        self.assertEqual(self.ledger.choose("sesn_abc001", T9)["status"], "set")
        self.assertEqual(kept, [("co_abc1", "2026-10", T9)])
        self.assertEqual(self._tool(T8, ["T.8"])["status"], "set")   # CC 按提问卡设的不记（只记人在选择器里选的）
        self.assertEqual(kept, [("co_abc1", "2026-10", T9)])
        # 引导卡上答的账套题（单据、收款、Cowork 文件夹任务、回读）只设本对话、不记（12-16 主会话：卡上选一次不改公司现用账套）
        self.assertEqual(self.ledger.choose("sesn_abc001", T8, by="guide")["status"], "set")
        self.assertEqual(kept, [("co_abc1", "2026-10", T9)])
        self.assertEqual(self.ledger.current(self.row)["id"], T8)

    # ── CC 设账套 ──────────────────────────────────────────────────────────────
    def _tool(self, ledger, answers):
        frappe.local.pearnly_assistant = {"session_id": "sesn_abc001"}
        with mock.patch.object(self.sessions.toolrun, "last_answers", lambda sid: answers):
            return json.loads(self.ledger.tool_choose({"ledger": ledger}))

    def test_cc_sets_only_the_ledger_the_user_picked_on_the_latest_card(self):
        self.row.update(period="2026-10", project_ledger="")
        self.assertEqual(self._tool(T9, None), {"status": "refused", "reason": "not_chosen_by_user"})  # 没答过
        self.assertEqual(self._tool(T9, ["T.8"]), {"status": "refused", "reason": "not_chosen_by_user"})  # 选的是另一本
        self.assertEqual(self._tool("EXP1|t99", ["T.99"]), {"status": "refused", "reason": "not_an_option"})
        self.assertEqual(self._ledger_writes(), [])
        self.assertEqual(self._tool(T9, ["T.9"]), {"status": "set", "ledger": T9, "label": "T.9"})
        self.assertEqual(self._ledger_writes(), [("r2", T9, False)])
        self.assertEqual(self.pushed[-1][0], {"type": "pearnly.project", "op": "move", "session_id": "sesn_abc001",
                                              "project": "co_abc1", "period": "2026-10", "scope": "00012",
                                              "ledger": T9})
        # 名称也认（模型把名称当编号传）
        self.assertEqual(self._tool("T.8", ["T.8"])["ledger"], T8)
        # 没有本对话账套的产品 / 没挂公司的对话
        sys.modules["fake_company_provider"] = base._Provider()
        self.assertEqual(self._tool(T9, ["T.9"]), {"status": "refused", "reason": "not_available"})
        frappe.local.pearnly_assistant = None
        self.assertEqual(json.loads(self.ledger.tool_choose({"ledger": T9}))["reason"], "no_conversation")

    def test_the_tool_is_shared_by_both_products(self):
        tool = next(item for item in self.sessions.tools.CORE_TOOLS if item["name"] == "pearnly_conversation_ledger")
        self.assertEqual(tool["handler"], "pearnly_core.assistant.ledger.tool_choose")
        self.assertNotIn("modes", tool)  # 直写、代录都要（代录会话的账套同样只问一次）
        self.assertNotIn("approval", tool)
        self.assertIn("ask_user", tool["description"])

    def test_of_session_and_of_task(self):
        frappe.local.pearnly_assistant = {"session_id": "sesn_abc001"}
        self.row["project_ledger"] = T9
        self.assertEqual(self.ledger.of_session()["id"], T9)
        frappe.local.pearnly_assistant = None
        self.assertIsNone(self.ledger.of_session())
        self.db.rows.append(_Row({"name": "r9", "session_id": "op_task0009", "user": self.OWNER,
                                  "engine_code": base.CLAUDE, "archived": 0, "project": "co_abc1",
                                  "period": "2026-09", "project_ledger": "", "operator_task": "task0009",
                                  "modified": datetime.datetime(2026, 10, 15, 9, 0)}))
        self.assertEqual(self.ledger.of_task("task0009")["id"], T8)
        self.assertIsNone(self.ledger.of_task("task0404"))

    def test_looking_up_the_ledger_never_writes(self):
        # 11-25：of_session / of_task 是写账判定、写入计划、工具里「此刻写哪本」的查找，调用方随后进只读判定（Cowork 判定开头结束读
        # 快照，没提交的写就拒：写入计划开始被拒、逐张判时漏到下一张）。补算（旧写法映射、存的失效按默认）只算不存，存留给发消息那条路
        self.provider.canonical_ledger = lambda ref, value: {"OLD|t8": T8}.get(value, value)
        frappe.local.pearnly_assistant = {"session_id": "sesn_abc001"}
        try:
            for stored, wanted in (("OLD|t8", T8), ("EXP1|gone", ""), ("", T8)):  # 失效的不换成默认（12-04 O2）
                self.row["project_ledger"] = stored
                writes = len(self.db.writes)
                self.assertEqual(self.ledger.of_session()["id"], wanted)
                self.assertEqual(len(self.db.writes), writes)
                self.assertEqual(self.row["project_ledger"], stored)
        finally:
            frappe.local.pearnly_assistant = None
        self.db.rows.append(_Row({"name": "r9", "session_id": "op_task0009", "user": self.OWNER,
                                  "engine_code": base.CLAUDE, "archived": 0, "project": "co_abc1",
                                  "period": "2026-09", "project_ledger": "OLD|t8", "operator_task": "task0009",
                                  "modified": datetime.datetime(2026, 10, 15, 9, 0)}))
        writes = len(self.db.writes)
        self.assertEqual(self.ledger.of_task("task0009")["id"], T8)
        self.assertEqual(len(self.db.writes), writes)
        # 发消息那条写路径照旧补算存下（`current` 默认 store）
        self.row["project_ledger"] = "OLD|t8"
        self.ledger.current(self.row)
        self.assertEqual(self._ledger_writes()[-1], ("r2", T8, False))


if __name__ == "__main__":
    unittest.main()
