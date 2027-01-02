"""Cowork 的 CC 只写本对话账套（A 线 11-12）：R2-5 线上事故回放与写入闸、识别、推荐、代录、定时任务。

R2-5（生产只读查清）：公司 Cowork 有 T.7(2024)、T.8(2025，次年段到 2026-12-31)、T.9(2025 同期)；对话 2026-10、右栏账套 T.8；
票据日期 2026-06。模型没走「待选账套」，按公司资料 / 录入选项里的账套与期间自己判，单据目标一直是 not chosen yet，最后在
cowork_push_documents 里自己填了一本。修法：识别时目标落到本对话账套；推送不收模型另填的（与本对话账套不同就拒，回包只列它）；
没填或填 T.8 照本对话账套写。同公司另一本的票执行时改投本对话账套，别家公司的不改投。定时任务保存仍按公司判。

替身同 test_cc_write_scope（写入闸真模块、工具真模块、推送服务替身）；本对话账套由 ``self.ledger`` 给（共用层另有测试）。
"""
import json
import sys
import types
import unittest
from unittest import mock

import test_cc_write_scope as base

frappe, tools, write_scope = base.frappe, base.tools, base.write_scope
T7 = "c:\\pearnlyexpress\\70exp\\t7sincer"
T8 = "c:\\pearnlyexpress\\70exp\\t8sincer"
T9 = "c:\\pearnlyexpress\\70exp\\t9sincer"
OTHER = base.B_REAL  # 别家公司的真账套
BOOKS = [{"connection": "EXP1", "key": T7, "label": "T.7", "period": "2024"},
         {"connection": "EXP1", "key": T8, "label": "T.8", "period": "2025"},
         {"connection": "EXP1", "key": T9, "label": "T.9", "period": "2025"}]
OPTIONS = [{"id": "EXP1|" + T8, "label": "T.8", "covers": True}, {"id": "EXP1|" + T9, "label": "T.9", "covers": True},
           {"id": "EXP1|" + T7, "label": "T.7", "covers": False}]
CHOSEN_T8 = {"status": "set", "id": "EXP1|" + T8, "label": "T.8", "options": OPTIONS}
UNDECIDED = {"status": "needed", "id": "", "label": "", "options": OPTIONS}


class _Ledger(base._Conversation):
    filed = "CO-T"

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(base.SETS, {"CO-T": [dict(item) for item in BOOKS]})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ledger = dict(CHOSEN_T8)
        # R2-5 的票：没有目标（识别时模型没给）、票据日期 2026-06
        vars(self.doc).update(push_connection="", push_account_set="", invoice_date="2026-06-15")
        allowed = mock.patch.object(tools.direct_push, "permitted", lambda names: (list(names), []))
        allowed.start()
        self.addCleanup(allowed.stop)
        # 识别批次记本对话所在的公司（`tools._filed_company`，12-14）：桩库没有会话表，直接给本对话的公司
        filed = mock.patch.object(tools, "_filed_company", lambda: self.filed)
        filed.start()
        self.addCleanup(filed.stop)

    def _pushed(self, **tool_input):
        return json.loads(tools.push_documents({"documents": ["H1"], **tool_input}))["results"][0]


class R2_5ReplayTests(_Ledger):
    def test_recognition_without_a_target_lands_on_the_conversation_account_set(self):
        admitted = []
        with mock.patch.object(tools, "_admit", lambda file_id, choices: admitted.append(dict(choices)) or {
                "file": file_id, "status": "saved"}), \
                mock.patch.object(tools, "_adapter_of", lambda connection: "express" if connection == "EXP1" else ""):
            out = json.loads(tools.recognize_attachments({"files": ["file_abc"]}))
            tools.recognize_attachments({"files": ["file_def"], "target": "none"})
        self.assertEqual(out["results"][0]["status"], "saved")
        self.assertEqual([(c["target"], c["connection"], c["account_set_key"]) for c in admitted],
                         [("express", "EXP1", T8), ("express", "EXP1", T8)])

    def test_the_model_filling_in_t9_is_refused_and_only_t8_is_offered(self):
        out = self._pushed(connection="EXP1", account_set_key=T9)
        self.assertEqual((out["status"], out["reason"]), ("failed", write_scope.NOT_THIS_LEDGER))
        self.assertEqual(out["allowed_account_sets"], [{"connection": "EXP1", "key": T8, "label": "T.8"}])
        self.assertNotIn("Two of them covering the same date", out["note"])
        self.assertEqual(self.submitted, [])
        self.assertEqual(self.failures, [])  # 票上不留模型填的那本

    def test_t8_or_nothing_writes_into_t8(self):
        for given in ({"account_set_key": T8}, {"connection": "EXP1", "account_set_key": T8.upper()}, {}):
            self.submitted.clear()
            out = self._pushed(**given)
            self.assertNotIn(out.get("reason"), (write_scope.NOT_THIS_LEDGER, write_scope.NOT_THIS_COMPANY))
            self.assertEqual(len(self.submitted), 1, given)
            name, connection, _key, _version, _revision, account_set = self.submitted[0][:6]
            self.assertEqual((connection, account_set), ("EXP1", T8), given)

    def test_a_document_aimed_at_another_book_of_this_company_goes_to_t8_when_pushed(self):
        vars(self.doc).update(push_connection="EXP1", push_account_set=T9)  # 网页 / LINE 选过 T.9
        out = self._pushed()
        self.assertNotIn(out.get("reason"), (write_scope.NOT_THIS_LEDGER, write_scope.NOT_THIS_COMPANY))
        self.assertEqual(self.submitted[0][5], T8)

    def test_an_account_set_that_cannot_be_read_stops_instead_of_writing_where_the_ticket_pointed(self):
        """D-216：对话选的是 T.8，交单那一刻账套名单读出错，原来退回票上的 T.9、写进没选的那本。直写与代录都停下，不写。"""
        vars(self.doc).update(push_connection="EXP1", push_account_set=T9)
        self.ledger = None
        with mock.patch.object(write_scope, "_filed", base.REAL_FILED), \
                mock.patch.object(write_scope.frappe.db, "get_value", lambda *a, **k: "CO-T", create=True):
            self.assertEqual(self._pushed()["reason"], write_scope.LEDGER_NEEDED)
            self.assertEqual(write_scope.aim(None, None, "EXP1", T9, company="CO-T", task="T1")["reason"], write_scope.LEDGER_NEEDED)
        with mock.patch.object(write_scope, "_filed", base.REAL_FILED), \
                mock.patch.object(write_scope.frappe.db, "get_value", lambda *a, **k: None, create=True):
            self.assertIsNone(write_scope.aim(None, None, "EXP1", T9, company="CO-T", task="T1"))   # 任务没有对话的旧单照旧
        self.assertEqual(self.submitted, [])

    def test_a_document_aimed_at_another_companys_book_is_not_retargeted(self):
        vars(self.doc).update(push_connection="EXP1", push_account_set=OTHER)
        out = self._pushed()
        self.assertEqual(out["reason"], write_scope.NOT_THIS_COMPANY)
        self.assertEqual(out["allowed_account_sets"], [{"connection": "EXP1", "key": T8, "label": "T.8"}])
        self.assertEqual(self.submitted, [])

    def test_another_connection_is_refused_too(self):
        out = self._pushed(connection="MR1")
        self.assertIn(out["reason"], (write_scope.NOT_THIS_LEDGER, write_scope.NOT_THIS_COMPANY))
        self.assertEqual(self.submitted, [])


class PlacedTests(_Ledger):
    """D-315：本对话账套是系统按对话月份自动摆上的（``placed``），没人选过。"""

    def setUp(self):
        super().setUp()
        self.ledger = {**CHOSEN_T8, "placed": {"project": "CO-T"}}
        ledger = sys.modules["pearnly_core.assistant.ledger"]
        ledger.fits = lambda found, day: not found.get("placed") or day == "2026-06-15"

    def test_a_document_of_a_month_that_uses_another_book_asks_and_is_not_written(self):
        vars(self.doc).update(invoice_date="2026-12-20")
        for given in ({}, {"connection": "EXP1", "account_set_key": T8}):
            out = self._pushed(**given)
            self.assertEqual((out["status"], out["reason"]), ("failed", write_scope.LEDGER_NEEDED), given)
            self.assertEqual([item["label"] for item in out["allowed_account_sets"]], ["T.8", "T.9", "T.7"])
        self.assertEqual(write_scope.aim(None, None, "", "", day="2026-12-20")["reason"], write_scope.LEDGER_NEEDED)
        self.assertEqual(self.submitted, [])
        self.assertEqual(self.failures, [])

    def test_the_operator_hand_in_asks_too(self):
        self.task_ledgers["T1"] = self.ledger
        self.assertEqual(write_scope.aim(None, None, "", "", company="CO-T", task="T1", day="2026-12-20")["reason"], write_scope.LEDGER_NEEDED)
        self.assertEqual(write_scope.aim(None, None, "", "", company="CO-T", task="T1", day="2026-06-15")["key"], T8)

    def test_the_month_that_uses_it_and_a_book_someone_chose_are_written(self):
        self._pushed()
        self.assertEqual(self.submitted[0][5], T8)
        self.submitted.clear()
        self.ledger = dict(CHOSEN_T8)
        vars(self.doc).update(invoice_date="2026-12-20")
        self._pushed()
        self.assertEqual(self.submitted[0][5], T8)

    def test_a_date_outside_the_period_is_left_to_the_express_check_but_asked_for_mrerp(self):
        """Express 推送有期间判据，照它说；MR.ERP 推送没有，系统摆上的那个年度不问就写进去了。"""
        for adapter, want in (("express", T8), ("mrerp", None)):
            sets = [{**item, "adapter": adapter, "period_start": "2026-01-01", "period_end": "2026-12-31"} for item in BOOKS]
            with self.subTest(adapter=adapter), mock.patch.dict(base.SETS, {"CO-T": sets}):
                found = write_scope.aim(None, None, "", "", day="2027-01-05")
                self.assertEqual(found.get("key"), want)
                self.assertEqual(found.get("reason"), None if want else write_scope.LEDGER_NEEDED)


class UndecidedTests(_Ledger):
    def setUp(self):
        super().setUp()
        self.ledger = dict(UNDECIDED)

    def test_writing_before_the_account_set_is_decided_asks_once(self):
        for given in ({}, {"account_set_key": T8}):
            out = self._pushed(**given)
            self.assertEqual((out["status"], out["reason"]), ("failed", write_scope.LEDGER_NEEDED))
            self.assertEqual([item["label"] for item in out["allowed_account_sets"]], ["T.8", "T.9", "T.7"])
            self.assertNotIn("id", out["allowed_account_sets"][0])  # 不给本对话账套编号，CC 按名称设（A 线 11-15）
            self.assertIn("pearnly_conversation_ledger", out["note"])
        self.assertEqual(self.submitted, [])

    def test_a_chosen_account_set_no_longer_connected_asks_instead_of_writing_another(self):
        """12-04 拼车 O2（写错账套，ERP 同类）：对话选的那本此刻不在可选里——共用层回未定 + ``missing``（原来按默认换成剩下的一本）。
        Cowork 照未定停下问，不写别的哪一本，也不按模型给的另一本写。"""
        self.ledger = {**UNDECIDED, "missing": "gone-identity"}
        for given in ({}, {"account_set_key": T8}):
            out = self._pushed(**given)
            self.assertEqual((out["status"], out["reason"]), ("failed", write_scope.LEDGER_NEEDED))
        self.assertEqual(self.submitted, [])

    def test_no_account_set_to_choose_says_so_instead_of_asking_from_an_empty_list(self):
        """12-05：本对话公司这个月一本可选的都没有（共用层 ``none``）——原来回 ledger_needed + 空名单，叫模型从空名单里问。
        现在回 no_account_set（同写入计划的跳过原因），不写；判定（`precheck_source._aimed`）照这个原因列写不了。"""
        self.ledger = {"status": "none", "id": "", "label": "", "options": []}
        for given in ({}, {"account_set_key": T8}):
            out = self._pushed(**given)
            self.assertEqual((out["status"], out["reason"]), ("failed", write_scope.NO_ACCOUNT_SET))
            self.assertEqual(out["allowed_account_sets"], [])
            self.assertNotIn("pearnly_conversation_ledger", out["note"])
        self.assertEqual(self.submitted, [])
        self.assertEqual(write_scope.NO_ACCOUNT_SET, "no_account_set")
        self.assertEqual(write_scope.pinned()["status"], "none")
        refused = write_scope.aim(None, None)
        self.assertEqual(refused["reason"], write_scope.NO_ACCOUNT_SET)

    def test_recognition_is_not_blocked_and_gets_no_target(self):
        admitted = []
        with mock.patch.object(tools, "_admit", lambda file_id, choices: admitted.append(dict(choices)) or {
                "file": file_id, "status": "saved"}):
            tools.recognize_attachments({"files": ["file_abc"]})
        self.assertEqual(admitted[0]["account_set_key"], None)


class OperatorTests(_Ledger):
    filed = None  # 代录交单不在对话线程里：公司与任务由批次信息明传

    def test_an_operator_task_writes_into_its_conversations_account_set(self):
        self.task_ledgers["TK1"] = dict(CHOSEN_T8)
        vars(self.doc).update(push_connection="EXP1", push_account_set=T9)
        tools._push_one("H1", operator={"company": "CO-T", "task": "TK1", "index": 1, "doc": "H1"})
        self.assertEqual(self.submitted[0][5], T8)
        self.submitted.clear()
        self.task_ledgers["TK1"] = dict(UNDECIDED)
        out = tools._push_one("H1", operator={"company": "CO-T", "task": "TK1", "index": 1, "doc": "H1"})
        self.assertEqual(out["reason"], write_scope.LEDGER_NEEDED)
        self.assertEqual(self.submitted, [])

    def test_the_documents_go_to_the_pinned_computer_and_stop_when_none_of_his_can_write(self):
        # 12-22：入队时钉在他自己的电脑上；他的电脑没有一台能写这份账套就停下说明，不落到同事的电脑上
        operator = {"company": "CO-T", "task": "TK1", "index": 1, "doc": "H1"}
        self.task_ledgers["TK1"] = dict(CHOSEN_T8)
        vars(self.doc).update(push_connection="EXP1", push_account_set=T9)
        asked = []
        with mock.patch.object(tools.destinations, "pin", lambda connection, key, chosen="": asked.append((connection, key, chosen)) or "PC-ME"):
            tools._push_one("H1", route_device="PC-OLD", operator=operator)
        self.assertEqual((asked, len(self.submitted)), ([("EXP1", T8, "PC-OLD")], 1))
        self.submitted.clear()
        with mock.patch.object(tools.destinations, "pin", lambda connection, key, chosen="": None), \
                mock.patch.object(tools.push_state, "record_failure", create=True) as noted:
            out = tools._push_one("H1", operator=operator)
        self.assertEqual((out["status"], out["reason"], self.submitted), ("failed", "push.no_writer", []))
        self.assertEqual(noted.call_args.args[:2], ("H1", "push.no_writer"))

    def test_a_document_voiding_what_was_left_goes_only_to_the_computer_that_left_it(self):
        # D-19：别的电脑没有这一批的开录记录，作废不了，还会另录一张
        operator = {"company": "CO-T", "task": "TK1", "index": 1, "doc": "H1", "void": {"H1": {"docnum": "RR0000045", "computer": "PC-LEFT"}}}
        self.task_ledgers["TK1"] = dict(CHOSEN_T8)
        vars(self.doc).update(push_connection="EXP1", push_account_set=T9)
        asked = []
        with mock.patch.object(tools.destinations, "pin", lambda connection, key, chosen="": asked.append(chosen) or "PC-LEFT"):
            tools._push_one("H1", route_device="PC-OLD", operator=operator)
        self.assertEqual((asked, len(self.submitted)), (["PC-LEFT"], 1))
        self.submitted.clear()
        with mock.patch.object(tools.destinations, "pin", lambda connection, key, chosen="": "PC-OTHER"), \
                mock.patch.object(tools.push_state, "record_failure", create=True):
            out = tools._push_one("H1", operator=operator)
        self.assertEqual((out["status"], out["reason"], self.submitted), ("failed", "push.no_writer", []))

    def test_an_old_batch_without_a_task_is_checked_by_company_as_before(self):
        vars(self.doc).update(push_connection="EXP1", push_account_set=T9)
        tools._push_one("H1", operator={"company": "CO-T", "index": 1, "doc": "H1"})
        self.assertEqual(self.submitted[0][5], T9)


class CompanyLevelTests(_Ledger):
    def test_a_folder_task_for_another_book_of_this_company_is_still_saved(self):
        # 定时任务以后自己按日期选当年账套写（跟随公司），保存时仍按公司判，不因本对话账套是 T.8 被拒
        task = {"title": "T", "connection": "EXP1", "account_set_key": T9, "direction": "purchase",
                "reader": "PC|EXP1", "root_id": "r1", "folder": "x", "run_day": "1", "run_time": "08:00"}
        self.assertIsNone(json.loads(tools.folder_task_refusal(dict(task)) or "null"))
        refused = json.loads(tools.folder_task_refusal({**task, "account_set_key": OTHER}))
        self.assertEqual(refused["reason"], write_scope.NOT_THIS_COMPANY)

    def test_outside_a_conversation_nothing_is_pinned(self):
        frappe.local.pearnly_assistant = None
        self.assertIsNone(write_scope.pinned())
        self.assertIsNone(write_scope.check("EXP1", T9))


class OptionsTests(_Ledger):
    """录入选项、待选账套在对话里只给本对话账套并明说它是写入目标（R2-5 的模型按录入选项里的账套自己判）。"""

    def setUp(self):
        super().setUp()
        search = types.ModuleType("pearnly_cowork.connections.account_search")
        search.usable = lambda adapter, rows: rows
        search.label = lambda adapter, row: row["label"]
        search.labels = lambda adapter, rows: [search.label(adapter, row) for row in rows]
        search.search = lambda adapter, rows, query: []
        patches = [mock.patch.dict(sys.modules, {"pearnly_cowork.connections.account_search": search}),
                   mock.patch.object(tools.connections, "targets", lambda name: {"account_sets": [
                       {"source_id": T7, "label": "T.7"}, {"source_id": T8, "label": "T.8"},
                       {"source_id": T9, "label": "T.9"}, {"source_id": OTHER, "label": "69SINCER"}]}),
                   mock.patch.object(tools.connections, "records", lambda *a: [
                       {"name": "EXP1", "adapter": "express", "enabled": True, "label": "Office", "main": True}]),
                   mock.patch.object(tools, "_adapter_of", lambda connection: "express"),
                   mock.patch.object(tools, "_last_used", lambda: {"target": "express", "connection": "EXP1",
                                                                    "account_set_key": T9, "direction": "purchase"})]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_intake_options_suggest_only_the_conversation_account_set(self):
        out = json.loads(tools.intake_options({}))
        self.assertEqual((out["suggested"]["account_set_key"], out["suggested"]["conversation_account_set"]), (T8, True))
        self.assertEqual([item["key"] for item in out["targets"][0]["account_sets"]], [T8])
        self.assertIn("without asking", out["note"])
        # 未定：照公司列出（给提问卡用），推荐上次用的
        self.ledger = dict(UNDECIDED)
        out = json.loads(tools.intake_options({}))
        self.assertEqual({item["key"] for item in out["targets"][0]["account_sets"]}, {T7, T8, T9})
        self.assertNotIn("conversation_account_set", out["suggested"] or {})

    def test_a_stopped_document_offers_only_the_conversation_account_set(self):
        pending = types.SimpleNamespace(
            account_set_stop=lambda row: True,
            account_set_options=lambda row: {"account_sets": [{"key": T8, "label": "T.8"}, {"key": T9, "label": "T.9"}],
                                             "current": T9})
        doc = {"name": "H1", "push_connection": "EXP1", "push_account_set": T9, "invoice_date": "2026-06-15",
               "last_push_reason": "cowork.folder.account_set_ambiguous"}
        companies = types.SimpleNamespace(pending=pending, identity=sys.modules["pearnly_cowork.companies.identity"],
                                          service=sys.modules["pearnly_cowork.companies.service"],
                                          provider=sys.modules["pearnly_cowork.companies.provider"])
        with mock.patch.dict(sys.modules, {"pearnly_cowork.companies": companies,
                                           "pearnly_cowork.companies.pending": pending}), \
                mock.patch.object(tools, "_stopped", lambda doc: True):
            stop = tools._stop_target(doc)
        self.assertEqual((stop["push_account_set"], stop["conversation_account_set"]), (T8, True))
        self.assertEqual(stop["account_set_options"], [{"key": T8, "label": "T.8"}])
        self.assertNotIn("account_set_remembered", stop)


class AskedForAnotherBookTests(_Ledger):
    """测试机1 11-12（四条交单路按类查全，Cowork 版）：票上记着的「要人选」（choice_needed:…）是推往另一本时问的，而这段对话的
    账套已定（T.8）：那一问对这段对话不算数（推的时候按 T.8 重新判），详情、列单都不拿它给模型看；推往 T.8 时问的照实给话。"""

    def _detail(self, account_set):
        doc = {"name": "H1", "push_connection": "EXP1", "push_account_set": account_set, "last_push_status": "manual",
               "last_push_reason": "choice_needed:account", "invoice_date": "2026-06-15", "pages": []}
        with mock.patch.object(tools, "_stop_target", lambda doc, cache=None: None), \
                mock.patch.object(tools, "_current_book_options", lambda doc: []), \
                mock.patch.object(tools, "_automation_of", lambda name: None), \
                mock.patch.object(tools, "_written_of", lambda *a: None), \
                mock.patch.object(tools.document_checks, "checks", lambda doc, fields: None, create=True), \
                mock.patch.object(tools.document_checks, "recent", lambda name: [], create=True), \
                mock.patch.object(tools, "_account_named", lambda out, *a, **k: out):
            return tools._detail(doc)

    def test_a_question_asked_for_another_book_is_not_shown_in_the_conversation(self):
        elsewhere = self._detail(T9)
        self.assertNotIn("push_reason", elsewhere)
        self.assertNotIn("push_status", elsewhere)
        here = self._detail(T8)
        self.assertEqual((here["push_status"], here["push_reason"]), ("manual", tools._reason("choice_needed:account")))
        self.assertTrue(tools.asked_for_another_book({"push_connection": "EXP1", "push_account_set": T9,
                                                     "last_push_reason": "choice_needed:account"}))
        self.assertFalse(tools.asked_for_another_book({"push_connection": "EXP1", "push_account_set": T9,
                                                      "last_push_reason": "cowork.folder.account_set_ambiguous"}))
        self.ledger = None  # 不在对话里 / 没有本对话账套：照旧
        self.assertEqual(self._detail(T9)["push_reason"], tools._reason("choice_needed:account"))


class PlanGateTests(_Ledger):
    """写入只走计划下沉到推送入口（A 线 B）：CC 对话里直写（非代录）的每一张都要在本对话已开始的计划里，绕过推送工具的路
    （判定卡 resume、选现用账套当场推）也拦得住；代录交单、网页、定时任务不经这里。"""

    def setUp(self):
        super().setUp()
        self.planned = set()
        refused = lambda name: {"document": name, "status": "not_pushed", "reason": "not_started", "note": "plan"}
        patcher = mock.patch.object(tools.direct_push, "permitted", lambda names: (
            [name for name in names if name in self.planned], [refused(name) for name in names if name not in self.planned]))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_direct_push_in_a_conversation_needs_a_started_plan(self):
        out = tools._push_one("H1")
        self.assertEqual((out["status"], out["reason"]), ("not_pushed", "not_started"))
        self.assertEqual((self.submitted, self.failures), ([], []))  # 票上什么都不留
        self.planned.add("H1")
        tools._push_one("H1")
        self.assertEqual(len(self.submitted), 1)

    def test_operator_hand_in_and_pages_are_not_gated(self):
        self.task_ledgers["TK1"] = dict(CHOSEN_T8)
        tools._push_one("H1", operator={"company": "CO-T", "task": "TK1", "index": 1, "doc": "H1"})
        self.assertEqual(len(self.submitted), 1)
        frappe.local.pearnly_assistant = None  # 网页待处理 / 定时任务（票上有去向）
        vars(self.doc).update(push_connection="EXP1", push_account_set=T8)
        tools._push_one("H1")
        self.assertEqual(len(self.submitted), 2)


class CurrentBookTests(_Ledger):
    """B2：在对话里选「现用账套」只记下选择（同组接着判），不当场推；推送交回计划。网页 / 复核页照旧当场推。"""

    def setUp(self):
        super().setUp()
        self.pushed, self.remembered = [], []
        pending = types.SimpleNamespace(account_set_stop=lambda row: True,
                                        current_book_options=lambda row: [{"key": T8, "label": "T.8"},
                                                                          {"key": T9, "label": "T.9"}])
        pending_api = types.SimpleNamespace(
            push_to_account_set=lambda name, key, posting_kind=None: self.pushed.append(key) or (
                {"document": name, "status": "sent", "current_book": key}, {"document": name, "status": "sent"}),
            remember_current_book=lambda doc, key: self.remembered.append(key) or {"current_book": key, "settled": 0})
        self.doc = {"name": "H1", "push_connection": "EXP1", "push_account_set": T9, "last_push_status": "",
                    "last_push_reason": "cowork.folder.account_set_ambiguous", "invoice_date": "2026-06-15"}
        tools.storage.read = lambda name: self.doc
        companies = types.SimpleNamespace(pending=pending, identity=sys.modules["pearnly_cowork.companies.identity"],
                                          service=sys.modules["pearnly_cowork.companies.service"],
                                          provider=sys.modules["pearnly_cowork.companies.provider"])
        patches = [mock.patch.dict(sys.modules, {"pearnly_cowork.companies": companies,
                                                 "pearnly_cowork.companies.pending": pending,
                                                 "pearnly_cowork.assistant.pending_api": pending_api}),
                   mock.patch.object(sys.modules["pearnly_cowork.assistant"], "pending_api", pending_api, create=True),
                   mock.patch.object(tools.storage, "project", lambda doc: doc, create=True)]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_choosing_the_current_book_in_a_conversation_only_records_it(self):
        out = json.loads(tools._choose_current_book("H1", T8))
        self.assertEqual((out["status"], out["current_book"]), ("saved", T8))
        self.assertEqual((self.remembered, self.pushed), ([T8], []))
        self.assertIn("pearnly_write_plan", out["note"])

    def test_outside_a_conversation_it_still_pushes_on_the_spot(self):
        frappe.local.pearnly_assistant = None
        json.loads(tools._choose_current_book("H1", T8))
        self.assertEqual((self.remembered, self.pushed), ([], [T8]))


UNC = "\\\\accserver\\d$\\account\\69exp\\test"
MAPPED = "p:\\69exp\\test"
BID = "f0d9eb730fc68b32b827ebf17cd4422e3e4fc13b"
ONE_BOOK = [{"connection": "EXP1", "key": UNC, "label": "TEST", "period": "2026", "identity": BID,
             "places": [("EXP1", UNC), ("EXP2", MAPPED)]}]


class CrossComputerTests(_Ledger):
    """账套身份跨电脑（A 线 11-12）：测试机1 以 UNC、测试机2 以映射盘 P: 报同一本 69EXP\\TEST，两台各配一条连接
    （EXP1、EXP2）；公司那边已合成一本（``places`` 两处）。写入闸认得两处写法，推送写进这位用户自己能写的那一处。"""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(base.SETS, {"CO-T": [dict(item) for item in ONE_BOOK]})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ledger = {"status": "set", "id": BID, "label": "TEST",
                       "options": [{"id": BID, "label": "TEST", "covers": True}]}
        self.serving = ("EXP2", MAPPED)  # 这位用户此刻能写的只有测试机2 那一处
        patcher = mock.patch.object(write_scope, "_serving", lambda places, user: self.serving)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(write_scope, "_operator_computer", lambda task="": None)  # 这里都是直写
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_either_spelling_of_the_one_book_passes_the_gate(self):
        for connection, key in (("EXP1", UNC), ("EXP2", MAPPED), ("EXP2", MAPPED.upper())):
            self.assertIsNone(write_scope.check(connection, key), (connection, key))
        refused = write_scope.check("EXP1", T9)
        self.assertEqual(refused["reason"], write_scope.NOT_THIS_COMPANY)

    def test_a_push_without_a_target_goes_to_the_place_this_users_computer_can_write(self):
        out = self._pushed()
        self.assertNotIn(out.get("reason"), (write_scope.NOT_THIS_LEDGER, write_scope.NOT_THIS_COMPANY))
        self.assertEqual(self.submitted[0][1], "EXP2")
        self.assertEqual(self.submitted[0][5], MAPPED)
        self.serving = ("EXP1", UNC)  # 换成测试机1 在线
        self.submitted.clear()
        self._pushed()
        self.assertEqual((self.submitted[0][1], self.submitted[0][5]), ("EXP1", UNC))

    def test_a_document_queued_on_the_picked_place_waits_there_when_that_computer_drops(self):
        # 挑中的那台（测试机2）领单前掉线：单子留在它那条连接上等，不改派到另一处（另一条连接有自己的写者锁，改派会让同一张单
        # 在两处排队、可能写两次）；再推回 already_pending，不另交
        self._pushed()
        self.assertEqual(self.submitted[0][1], "EXP2")
        vars(self.doc).update(last_push_status="pending", push_connection="EXP2", push_account_set=MAPPED)
        self.serving = ("EXP1", UNC)  # 测试机2 掉线、测试机1 在线
        self.submitted.clear()
        out = self._pushed()
        self.assertEqual(out["status"], "already_pending")
        self.assertEqual(self.submitted, [])

    def test_an_old_id_stored_before_still_names_the_book(self):
        self.ledger = {**self.ledger, "id": "EXP2|" + MAPPED}
        pin = write_scope.pinned()
        self.assertEqual((pin["status"], pin["identity"]), ("set", BID))
        self.assertEqual(sorted(pin["places"]), [("EXP1", UNC), ("EXP2", MAPPED)])


class ServingTests(unittest.TestCase):
    """挑执行的那一处：替这件活干的电脑——这位用户自己的，加上公司里能替他写的别人的（用户 11-17 定稿，`connections.pool.stand_ins`：
    别人的、能写这本、上面有此刻仍能用这条连接的登录人）——在线的在前、同样在线或同样关着时自己的在前；
    哪一处都没有回第一处（推送那边照旧说没有能写的电脑）。"""

    def _pick(self, presence, writers, may=()):
        owned = lambda peers, actor, device="": {k: v for k, v in peers.items() if actor in v.get("users", ())}  # noqa: E731
        can_write = lambda doc, key, peers=None: [d for d in sorted(peers or {}) if d in writers.get(doc.name, ())]  # noqa: E731

        def stand_ins(doc, key, actor, peers=None, readable=False):
            mine = owned(peers or {}, actor)
            return {d: next(iter(sorted(peers[d]["users"] & set(may)))) for d in can_write(doc, key, peers)
                    if d not in mine and peers[d]["users"] & set(may)}

        pool = types.SimpleNamespace(presence=lambda connection: presence.get(connection, {}), owned=owned,
                                     writers=can_write, stand_ins=stand_ins)
        with mock.patch.object(write_scope, "_pool", lambda: pool), \
                mock.patch.object(write_scope.frappe, "get_doc", lambda doctype, name: types.SimpleNamespace(name=name),
                                  create=True):
            return write_scope._serving([("EXP1", UNC), ("EXP2", MAPPED)], "me@x")

    def _cloud(self, places):
        """只由云端 Express 报来的那几处（`companies.service.cloud_places`）。"""
        return mock.patch.dict(sys.modules, {"pearnly_cowork.companies": types.SimpleNamespace(
            service=types.SimpleNamespace(cloud_places=lambda: places))})

    def test_an_operator_task_is_placed_by_its_own_computer_and_direct_writes_as_before(self):
        # 12-22：代录按钉哪台电脑挑那一处；他自己没有电脑能写、或不是代录，照旧
        two = {"places": [("EXP1", UNC), ("EXP2", MAPPED)]}
        own = [("EXP1", UNC)]
        pool = types.SimpleNamespace(operating_place=lambda places, user, chosen="": own[0] if chosen == "PC-1" else None)
        with mock.patch.object(write_scope, "_pool", lambda: pool), \
                self._cloud(set()), \
                mock.patch.object(write_scope, "_serving", lambda places, user: ("EXP2", MAPPED)), \
                mock.patch.object(write_scope, "_operator_computer", lambda task="": {"TK1": "PC-1", "TK2": ""}.get(task)):
            self.assertEqual(write_scope.place(two, task="TK1"), ("EXP1", UNC))
            self.assertEqual(write_scope.place(two, task="TK2"), ("EXP2", MAPPED))
            self.assertEqual(write_scope.place(two), ("EXP2", MAPPED))

    def test_an_operator_task_never_goes_to_a_place_only_a_cloud_computer_reports(self):
        # 12-23：同一本账本地、云端各报一处。只用手机的成员没有自己的电脑：照旧挑会落到在线的云端那处，云端那台不领代录单、一直等。
        # 直写照旧能写云端；全在云端的（早先选的）不改挑法，由别处说不能代录
        two = {"places": [("EXP1", UNC), ("EXP2", MAPPED)]}
        asked = []
        pool = types.SimpleNamespace(operating_place=lambda places, user, chosen="": asked.append(list(places)))
        for cloud, task, wanted in (({("EXP2", MAPPED)}, "TK2", ("EXP1", UNC)), ({("EXP2", MAPPED)}, "", ("EXP2", MAPPED)),
                                    ({("EXP1", UNC), ("EXP2", MAPPED)}, "TK2", ("EXP2", MAPPED)), (set(), "TK2", ("EXP2", MAPPED))):
            with mock.patch.object(write_scope, "_pool", lambda: pool), self._cloud(cloud), \
                    mock.patch.object(write_scope, "_serving", lambda places, user: tuple(places[-1])), \
                    mock.patch.object(write_scope, "_operator_computer", lambda task="": {"TK2": ""}.get(task)):
                self.assertEqual(write_scope.place(two, task=task), wanted, (cloud, task))
        self.assertEqual(asked[0], [("EXP1", UNC)])

    def test_the_online_computer_of_this_user_wins(self):
        presence = {"EXP1": {"PC1": {"users": {"me@x"}, "online": False}},
                    "EXP2": {"PC2": {"users": {"me@x"}, "online": True}}}
        self.assertEqual(self._pick(presence, {"EXP1": {"PC1"}, "EXP2": {"PC2"}}), ("EXP2", MAPPED))

    def test_a_colleagues_online_computer_is_picked_only_when_its_user_may_stand_in(self):
        presence = {"EXP1": {"PC1": {"users": {"me@x"}, "online": False}},
                    "EXP2": {"PC2": {"users": {"other@x"}, "online": True}}}
        writers = {"EXP1": {"PC1"}, "EXP2": {"PC2"}}
        self.assertEqual(self._pick(presence, writers, may={"other@x"}), ("EXP2", MAPPED))  # 同事的在线、他能替写
        self.assertEqual(self._pick(presence, writers), ("EXP1", UNC))  # 同事不能用这条连接：排在我自己（关着）的那处

    def test_this_users_own_computer_comes_before_a_colleagues_whichever_connection_is_first(self):
        # 12-23：同一本账经两条连接合成一本后这里才真有两处。同事那条排在前面时：都在线写自己的（同一条连接上的规矩），
        # 都关着排在自己那条上等，不排到同事那条上（自己的电脑上线也领不到）
        writers = {"EXP1": {"PC1"}, "EXP2": {"PC2"}}
        for mine, theirs, wanted in ((True, True, ("EXP2", MAPPED)), (False, False, ("EXP2", MAPPED)), (False, True, ("EXP1", UNC))):
            presence = {"EXP1": {"PC1": {"users": {"other@x"}, "online": theirs}}, "EXP2": {"PC2": {"users": {"me@x"}, "online": mine}}}
            self.assertEqual(self._pick(presence, writers, may={"other@x"}), wanted, (mine, theirs))

    def test_with_no_computer_of_this_user_a_colleagues_place_or_else_the_first(self):
        presence = {"EXP2": {"PC2": {"users": {"other@x"}, "online": True}}}
        self.assertEqual(self._pick(presence, {"EXP2": {"PC2"}}, may={"other@x"}), ("EXP2", MAPPED))
        self.assertEqual(self._pick(presence, {"EXP2": {"PC2"}}), ("EXP1", UNC))


if __name__ == "__main__":
    unittest.main()
