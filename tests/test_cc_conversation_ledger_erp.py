"""ERP 的 CC 只写本对话账套（A 线 11-12，D2：直写、代录、Cowork、ERP 一套）与写入只走计划的 ERP 推送入口（B 线下沉）。

- `target.pick(..., wanted)`：给了本对话账套就用名单里那一本，不按票据日期另判；不在这家名单里 → 没有账套；没电脑能写照旧。
- provider `masters.cc_projects.ledgers`：这家这个月覆盖的账套在前，恰好一本即默认，多本按记过的「这家这一年用哪套」，一本都不
  覆盖退最新一本可写的；不接 Express 的公司不用本对话账套（None）。
- `express.conversation.wanted`：只在 CC 对话 / 代录任务里、对话挂的就是这家时给。
- ERP 版 R2-5：本对话账套 T.8（2025，次年段到 2026-12-31）、同期 T.9、票据日期 2026-06 → 写进 T.8，不问。
- 「没有账套」不再算等电脑：不在会自己好的原因里（计划跳过写「没有账套」），网页的单仍每分钟再看（新年度账套报上来就接着写）。
- `push.send` 在 CC 对话里执行（直写，非代录）只推已开始计划里的单；代录交单、网页、每分钟重试不受影响。
- 票面合计在对话里只改数（`printed.set_total(release=False)`）。

替身同 test_erp_express_direct（共用通道的账套表用内存替身，写账规则真的）；对话与本对话账套由 ``self.pin`` 给（共用层另有测试）。
"""
import json
import sys
import types
import unittest
from unittest import mock

import test_erp_express_direct as base

fake, frappe, E, books, channel = base.fake, base.frappe, base.E, base.books, base.channel
from pearnly_erp_portal.express import choices, conversation, target  # noqa: E402

T7_PATH = r"S:\2567\EXP67\T7NIEX12"
T8_PATH = r"S:\2568\EXP68\T8NIEX12"
T9_PATH = r"C:\PearnlyExpress\70EXP\T9NIEX12"
COMPANY = dict(base.COMPANY)  # CO-00001，税号 OWN，分店 00012


def _utils(case):
    """写账模块从 frappe.utils 导入（同 test_erp_express_direct.PushModule）。"""
    utils = types.ModuleType("frappe.utils")
    utils.now_datetime = utils.nowdate = lambda: "2026-10-24"
    patcher = mock.patch.dict(sys.modules, {"frappe.utils": utils})
    patcher.start()
    case.addCleanup(patcher.stop)


def year(path, uid, start, end, next_end=None, writable=True):
    row = base.book(path=path, uid=uid, start=start, end=end)
    row.update(next_end=next_end, writable=writable)
    return row


class _Books(base.Base):
    """R2-5 的三本：T.7（2024）、T.8 与 T.9（都是 2025，次年段到 2026-12-31）。"""

    def setUp(self):
        super().setUp()
        self.t7, self.t8, self.t9 = self.computer([
            year(T7_PATH, "vsn:7/7", "2024-01-01", "2024-12-31", "2025-12-31"),
            year(T8_PATH, "vsn:8/8", "2025-01-01", "2025-12-31", "2026-12-31"),
            year(T9_PATH, "vsn:9/9", "2025-01-01", "2025-12-31", "2026-12-31")])
        fake.STATE.db.table("ERP Company")[COMPANY["name"]] = {**COMPANY, "express_enabled": 1}


class _Conversation(_Books):
    """CC 对话里执行（直写对话挂着 CO-00001），本对话账套由 ``self.pin`` 给。"""

    def setUp(self):
        super().setUp()
        self.pin = {"status": "set", "id": self.t8, "label": "T.8", "options": []}
        self.filed = COMPANY["name"]
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        self.addCleanup(setattr, frappe.local, "pearnly_assistant", None)
        patcher = mock.patch.object(conversation, "_conversation_of",
                                    lambda task: (self.filed, self.pin) if conversation.session() or task else ("", None))
        patcher.start()
        self.addCleanup(patcher.stop)


class PickTests(_Books):
    def test_the_wanted_book_is_used_whichever_book_the_date_would_pick(self):
        # 本年、次年段里的日期都写进这本，不按日期另选同期的 T.9（期间外的见下一条：Express 会拒，不写）
        for day in ("2026-06-15", "2025-03-01", "2026-12-31", "2025-01-01"):
            picked = target.pick(COMPANY, day, self.t8)
            self.assertEqual((picked["book"]["key"], picked["reason"]), (self.t8, ""), day)
        # 没给：同期两本照旧停下要人选一次（网页 / LINE 的现状不动）
        self.assertEqual(target.pick(COMPANY, "2026-06-15")["reason"], E.SEVERAL_BOOKS)

    def test_a_wanted_book_not_of_this_company_is_no_book_and_undecided_is_ledger_needed(self):
        picked = target.pick(COMPANY, "2026-06-15", "not-a-book-of-this-company")
        self.assertEqual((picked["book"], picked["reason"], picked.get("missing")), (None, E.NO_BOOK, True))
        # 按日期选、一本都不覆盖的「没有账套」不带 ``missing``（判定照旧说「没有账套」）
        self.assertNotIn("missing", target.pick(COMPANY, "2031-06-15"))
        picked = target.pick(COMPANY, "2026-06-15", "")
        self.assertEqual((picked["book"], picked["reason"]), (None, conversation.LEDGER_NEEDED))

    def test_a_wanted_book_no_computer_can_write_stops_as_before(self):
        self.computer([year(T7_PATH, "vsn:7/7", "2024-01-01", "2024-12-31", "2025-12-31", writable=False),
                       year(T8_PATH, "vsn:8/8", "2025-01-01", "2025-12-31", "2026-12-31")])
        picked = target.pick(COMPANY, "2025-06-15", self.t7)  # T.7 的次年段（期间内）
        self.assertEqual((picked["book"]["key"], picked["reason"]), (self.t7, E.NO_WRITER))

    def test_a_wanted_book_whose_fiscal_period_misses_the_date_is_not_written(self):
        """Express 原生录单拒期间外的日期（Message#70 วันที่ไม่อยู่ในงวด）：本对话账套 T.8（2025、次年段到 2026-12-31），票据日期
        2027-01-05 → 不写、原因期间不符（同 Cowork `account_match.conflict`）；次年段里的 2026-06-09、本年的照写。不另判别的账套。"""
        for day in ("2027-01-05", "2024-12-31"):
            picked = target.pick(COMPANY, day, self.t8)
            self.assertEqual((picked["book"]["key"], picked["reason"]), (self.t8, E.PERIOD_OUTSIDE), day)
        for day in ("2026-06-09", "2025-03-01", "2026-12-31"):
            self.assertEqual(target.pick(COMPANY, day, self.t8)["reason"], "", day)
        # 期间外的日期不会自己变：不进每分钟那一轮、不算等电脑
        self.assertNotIn(E.PERIOD_OUTSIDE, E.POLL_REASONS)
        self.assertNotIn(E.PERIOD_OUTSIDE, E.RETRY_REASONS)

    def test_a_wanted_book_without_a_reported_period_is_not_held(self):
        row = base.book(path=T8_PATH, uid="vsn:8/8")
        row.update(period_start=None, period_end=None)
        key, = self.computer([row])
        self.assertEqual(target.pick(COMPANY, "2031-01-05", key)["reason"], "")

    def test_current_reads_the_wanted_book(self):
        self.assertEqual(target.current(COMPANY, "2026-06-15", self.t9)["key"], self.t9)
        self.assertIsNone(target.current(COMPANY, "2026-06-15", "nope"))


class LedgersTests(_Books):
    """provider：本对话账套可选的几本与默认（同 Cowork `companies.provider.ledgers` 的形状）。"""

    def setUp(self):
        super().setUp()
        _utils(self)
        from pearnly_erp_portal.masters import cc_projects
        self.projects = cc_projects

    def ledgers(self, period):
        return self.projects.ledgers(COMPANY["name"], period, "", "staff@x")

    def test_two_books_covering_the_month_have_no_default_unless_remembered(self):
        found = self.ledgers("2025-06")
        self.assertEqual(found["default"], "")
        self.assertEqual([(item["id"], item["covers"]) for item in found["options"]],
                         [(self.t8, True), (self.t9, True), (self.t7, False)])
        self.assertEqual(found["options"][0]["label"], target.option_name(books.find(self.t8)))
        # 记过「这家这一年用哪套」（同网页选一次）：就是它
        with mock.patch.object(choices, "chosen", lambda company, kind, subject: self.t9
                               if (kind, subject) == (choices.ACCOUNT_SET, "year:2025-01-01") else ""):
            self.assertEqual(self.ledgers("2025-06")["default"], self.t9)

    def test_one_book_covering_the_month_is_the_default(self):
        found = self.ledgers("2024-06")
        self.assertEqual(found["default"], self.t7)
        self.assertEqual([item["covers"] for item in found["options"]], [True, False, False])

    def test_no_book_covering_the_month_does_not_guess_between_two_of_the_newest_year(self):
        """最新那一年有两本、没选过：说不出用哪本，空着请人选（D-315；原来随便摆一本，直接传那一年的票就写了进去）。只剩一本可写的照旧摆上。"""
        found = self.ledgers("2031-01")
        self.assertEqual(found["default"], "")
        self.assertTrue(all(not item["covers"] for item in found["options"]))
        self.assertEqual(len(found["options"]), 3)

    def test_a_company_that_chose_its_book_of_the_newest_year_keeps_it_when_no_book_covers_the_month(self):
        """01-02 真写：2026 年度选过其中一本，对话停在还没有账套的 1 月，传 12 月的票又问一次。选过哪本就摆哪本，不多问。"""
        for key in (self.t8, self.t9):
            choices.remember(COMPANY["name"], choices.ACCOUNT_SET, "year:2025-01-01", key, "")
            self.assertEqual(self.ledgers("2031-01")["default"], key)
        choices.remember(COMPANY["name"], choices.ACCOUNT_SET, "year:2026-01-01", self.t8, "")   # 次年段那一年选的：以最近那一年为准
        self.assertEqual(self.ledgers("2031-01")["default"], self.t8)

    def test_a_choice_made_only_for_the_following_year_is_kept_too(self):
        """01-02 真写第二轮：账套本年段到 2025-12、次年段到 2026-12，只在 2026 年选过。拿本年段末月去查没选过，又多问了一次。"""
        choices.remember(COMPANY["name"], choices.ACCOUNT_SET, "year:2026-01-01", self.t9, "")
        self.assertEqual(self.ledgers("2025-12")["default"], "")
        self.assertEqual(self.ledgers("2026-12")["default"], self.t9)
        self.assertEqual(self.ledgers("2027-01")["default"], self.t9)

    def test_books_without_a_reported_period_are_not_guessed_between(self):
        """几本都没报会计期间：分不出哪本最新，空着请人选（D-315）；只有一本照旧摆上。"""
        for span in ({"period_end": None}, {"period_end": "2025-12-31", "next_end": "2026-12-31"}):   # 都没报；只报了期末（不许来回问停不下来）
            for listed, want in ((["k1", "k2"], ""), (["k1"], "k1")):
                found = [{"key": key, "path": "C:\\" + key, "label": "Same name", "writable": 1, "period_start": None, **span} for key in listed]
                with mock.patch.object(books, "for_company", lambda *a, **k: found):
                    self.assertEqual(self.ledgers("2026-11")["default"], want)

    def _template_and_test(self):
        # 11-28 真机：云端 Z1（TEST）与 Express 空白模板（DAT）同税号同分店同年度，这个月都不覆盖时默认落到了 DAT
        def book(key, path, label):
            return {"key": key, "path": path, "label": label, "writable": 1,
                    "period_start": "2021-01-01", "period_end": "2021-12-31"}
        return [book("k-dat", "D:\\W\\ExpressI-Cloud\\DAT", "Z.blank"), book("k-test", "D:\\W\\ExpressI-Cloud\\TEST", "Z1.test")]

    def test_the_express_blank_template_is_never_the_default(self):
        with mock.patch.object(books, "for_company", lambda *a, **k: self._template_and_test()):
            found = self.ledgers("2026-11")
        self.assertEqual(found["default"], "k-test")
        self.assertEqual({item["id"] for item in found["options"]}, {"k-dat", "k-test"})   # 仍列出，只是不当默认

    def test_a_blank_template_someone_chose_is_used_and_otherwise_is_not_asked_about(self):
        with mock.patch.object(books, "for_company", lambda *a, **k: self._template_and_test()):
            self.assertEqual(self.ledgers("2021-06")["default"], "k-test")   # 没选过：不为模板问人
            choices.remember(COMPANY["name"], choices.ACCOUNT_SET, "year:2021-01-01", "k-dat", "DAT")
            self.assertEqual(self.ledgers("2021-06")["default"], "k-dat")    # 选过的就是它，不换成旁边那本

    def test_the_current_book_by_date_is_never_the_blank_template_when_two_cover_the_day(self):
        # 12-16 云端真机：同期 DAT（空白模板）与 TEST 都覆盖票面日期、这家没选过，写入前预检把 DAT 标了「推荐」
        with mock.patch.object(books, "for_company", lambda *a, **k: self._template_and_test()), \
                mock.patch.object(choices, "chosen", lambda *a, **k: ""):
            self.assertEqual(target.current(COMPANY, "2021-06-25")["key"], "k-test")

    def test_a_ledger_picked_once_becomes_the_default_when_no_book_covers_the_month(self):
        saved = {}
        with mock.patch.object(books, "for_company", lambda *a, **k: self._template_and_test()), \
                mock.patch("pearnly_erp_portal.express.push.link_now") as linked, \
                mock.patch.object(choices, "remember", lambda company, kind, subject, value, label="":
                                  saved.update({(kind, subject): value})), \
                mock.patch.object(choices, "chosen", lambda company, kind, subject: saved.get((kind, subject), "")):
            self.projects.remember_ledger(COMPANY["name"], "2026-11", "k-dat")
            self.assertEqual(saved, {(choices.ACCOUNT_SET, self.projects.FALLBACK_SUBJECT): "k-dat"})
            self.assertEqual(self.ledgers("2026-11")["default"], "k-dat")   # 人选的就是它（问一次记住）
            linked.assert_called_once_with(COMPANY["name"])   # 从此算接上（D-268）
            self.projects.remember_ledger(COMPANY["name"], "2026-11", "not-this-companys")
            self.assertEqual(self.ledgers("2026-11")["default"], "k-dat")

    def test_no_month_uses_this_month(self):
        with mock.patch.object(self.projects, "_this_month", lambda: "2024-06"):
            self.assertEqual(self.ledgers("")["default"], self.t7)

    def test_a_company_not_on_express_has_no_conversation_account_set(self):
        fake.STATE.db.table("ERP Company")[COMPANY["name"]]["express_enabled"] = 0
        self.assertIsNone(self.ledgers("2025-06"))
        fake.STATE.db.table("ERP Company")[COMPANY["name"]]["express_enabled"] = 1
        self.assertTrue(self.projects.LEDGER)


class WantedTests(_Conversation):
    def test_only_in_a_conversation_filed_under_this_company(self):
        self.assertEqual(conversation.wanted(COMPANY), self.t8)
        self.pin = {"status": "needed", "id": "", "label": "", "options": []}
        self.assertEqual(conversation.wanted(COMPANY), "")
        self.filed = "CO-OTHER"
        self.assertIsNone(conversation.wanted(COMPANY))
        self.filed = COMPANY["name"]
        frappe.local.pearnly_assistant = None
        self.assertIsNone(conversation.wanted(COMPANY))  # 网页 / LINE / 每分钟重试：照日期

    def test_an_operator_task_uses_its_conversation(self):
        frappe.local.pearnly_assistant = None
        with conversation.for_task("TK1"):
            self.assertEqual(conversation.wanted(COMPANY), self.t8)
        self.assertIsNone(conversation.wanted(COMPANY))


    def test_a_document_of_an_operator_task_uses_that_tasks_conversation_without_a_recorded_book(self):
        # 12-16 云端真机：代录交单不经 `push.queue`，单上没记 ``ledger_book``；出卡片的地方没有对话上下文，按日期另挑、出了「这家
        # 这一年用哪套」的题，答题时又按对话判、整批回「没记下」。单归一个代录任务时按那个任务那段对话的账套
        frappe.local.pearnly_assistant = None
        row = {"ledger_book": None, "ledger_book_from": "", "ledger_task": "TK1"}
        self.assertEqual(conversation.recorded_for(row, COMPANY), self.t8)
        self.assertEqual(conversation.recorded_for({**row, "ledger_book": self.t9, "ledger_book_from": conversation.FROM_CONVERSATION},
                                                   COMPANY), self.t9)   # 单上记过的为准
        self.assertEqual(conversation.recorded_for({**row, "ledger_task": ""}, COMPANY), "")   # 不归代录任务：照旧按日期
        self.pin = {"status": "needed", "id": "", "label": "", "options": []}
        self.assertEqual(conversation.recorded_for(row, COMPANY), "")   # 任务那段对话还没定账套：不替它定
        self.filed = "CO-OTHER"
        self.pin = {"status": "set", "id": self.t8, "label": "T.8", "options": []}
        self.assertEqual(conversation.recorded_for(row, COMPANY), "")   # 任务挂的不是这家

    def test_a_book_nobody_chose_asks_when_the_date_would_use_another_wherever_it_is_prepared(self):
        """D-315：系统按对话月份摆上的 T.8，这张的日期该用的不是它 → 停下问，不写、也不改投；人选过的照写。对话里、代录任务、离开对话后按任务
        重新准备（单上没记账套的代录单）、表单整份复制后再判，都是同一个结论。"""
        import copy

        from pearnly_core.assistant import ledger
        days = []
        placed = {"status": "set", "id": self.t8, "label": "T.8", "options": [], "placed": {"project": COMPANY["name"]}}
        row = {"ledger_book": None, "ledger_book_from": "", "ledger_task": "TK1"}
        with mock.patch.object(ledger, "fits", lambda found, day: days.append(str(day)) or str(day) == "2026-06-15", create=True):
            for where in ("conversation", "task", "recorded", "copied"):
                for pin, day, want in ((placed, "2026-06-15", (self.t8, "")), (placed, "2026-03-01", (None, conversation.LEDGER_NEEDED)),
                                       ({**placed, "placed": None}, "2026-03-01", (self.t8, ""))):
                    with self.subTest(where=where, day=day, placed=bool(pin["placed"])):
                        self.pin = pin
                        frappe.local.pearnly_assistant = {"session_id": "sesn_1"} if where == "conversation" else None
                        if where == "task":
                            with conversation.for_task("TK1"):
                                wanted = conversation.wanted_for(COMPANY)
                        elif where == "conversation":
                            wanted = conversation.wanted_for(COMPANY)
                        else:
                            kept = conversation.recorded_for(row, COMPANY)
                            body = {E.CONVERSATION_BOOK: kept}
                            wanted = conversation.wanted_for(COMPANY, (copy.deepcopy(body) if where == "copied" else body)[E.CONVERSATION_BOOK])
                        picked = target.pick(COMPANY, day, wanted)
                        self.assertEqual(((picked["book"] or {}).get("key"), picked["reason"]), want)
            # 期间外的日期照旧说期间不符，不问账套
            self.pin = placed
            self.assertEqual(target.pick(COMPANY, "2027-01-05", conversation.recorded_for(row, COMPANY))["reason"], E.PERIOD_OUTSIDE)
        self.assertNotIn("2027-01-05", days)

    def test_a_background_write_carried_from_a_guide_confirm_uses_that_conversation(self):
        # 引导「确定」时提交、排进后台的那件（`push.queue` 带来的对话）：后台没有请求上下文，照样按那段对话的本对话账套
        frappe.local.pearnly_assistant = None
        with conversation.for_session("sesn_1"):
            self.assertEqual(conversation.session(), "sesn_1")
            self.assertEqual(conversation.wanted(COMPANY), self.t8)
        self.assertEqual(conversation.session(), "")
        self.assertIsNone(conversation.wanted(COMPANY))


class R2_5ReplayTests(_Conversation):
    """ERP 版 R2-5：本对话账套 T.8、同期 T.9、票据日期落在 T.8 的次年段（2026-06）→ 写进 T.8，不问哪套。"""

    def test_the_document_goes_into_the_conversation_account_set(self):
        self.masters(self.t8)
        result = self.prepare(base.doc(date="2026-06-15"))
        self.assertNotIn("hold", result, result)
        self.assertEqual(result["book"]["key"], self.t8)
        self.assertEqual(result["payload"]["account_set"], T8_PATH)

    def test_outside_the_conversation_it_still_asks_once_between_the_two(self):
        frappe.local.pearnly_assistant = None
        result = self.prepare(base.doc(date="2026-06-15"))
        self.assertEqual(result["hold"], E.CHOICE + ":" + choices.ACCOUNT_SET)

    def test_a_date_outside_the_conversation_account_sets_period_holds_on_the_period(self):
        self.masters(self.t8)
        result = self.prepare(base.doc(date="2027-01-05"))
        self.assertEqual((result.get("hold"), result["book"]["key"]), (E.PERIOD_OUTSIDE, self.t8))
        self.assertNotIn("payload", result)

    def test_a_conversation_account_set_no_longer_connected_holds_and_never_writes_the_other_one(self):
        """12-04 拼车 O2（写错账套）：对话建在 T.8，之后 T.8 不再连着（共用层回未定 + ``missing``）——原来按默认换成剩下的一本、
        写了进去。现在仍按 T.8 交：不在名单里 → 停在「没有账套」，不写 T.9（同期、按日期本来会选的那本）。"""
        self.masters(self.t9)
        self.pin = {"status": "needed", "id": "", "label": "", "options": [{"id": self.t9, "label": "T.9"}],
                    "missing": "gone-t8"}
        self.assertEqual(conversation.wanted(COMPANY), "gone-t8")
        pin = conversation.pinned(COMPANY)
        self.assertEqual((pin["status"], pin["key"], pin["missing"]), ("set", "gone-t8", True))
        result = self.prepare(base.doc(date="2026-06-15"))
        self.assertEqual((result["hold"], result.get("book")), (E.NO_BOOK, None))
        self.assertNotIn("payload", result)  # 不写 T.9

    def test_an_undecided_conversation_account_set_holds_on_ledger_needed(self):
        self.pin = {"status": "needed", "id": "", "label": "", "options": []}
        self.assertEqual(self.prepare(base.doc(date="2026-06-15"))["hold"], conversation.LEDGER_NEEDED)

    def test_no_account_set_to_choose_holds_on_no_book_not_on_ledger_needed(self):
        """12-05 testerp：这家这个月一本可选的都没有（共用层 ``none``）——原来回空串、停在「未选账套」，卡上却没得选。现在照实
        停在「没有账套」（不带 ``missing``：不是选定的那本没连上），判定报 no_account_set。"""
        self.pin = {"status": "none", "id": "", "label": "", "options": []}
        pin = conversation.pinned(COMPANY)
        self.assertEqual((pin["status"], pin["key"]), (conversation.NONE, ""))
        self.assertTrue(conversation.none(pin))
        self.assertEqual(conversation.wanted(COMPANY), conversation.NO_LEDGER)
        result = self.prepare(base.doc(date="2026-06-15"))
        self.assertEqual(result["hold"], E.NO_BOOK)
        self.assertNotIn("missing", result)
        self.assertNotIn("payload", result)
        _utils(self)
        from pearnly_core.write_precheck import contracts as card
        from pearnly_erp_portal.express import precheck
        self.assertEqual(precheck._state(result), (card.NOT_WRITABLE, precheck.NO_ACCOUNT_SET))
        fake.STATE.db.table("Purchase Document")["PUR-9"] = {"name": "PUR-9", "company": COMPANY["name"],
                                                              "doc_date": "2026-06-15"}
        with mock.patch.object(precheck.push, "_company", lambda name: COMPANY):
            self.assertEqual(precheck._book_of("Purchase Document", "PUR-9", COMPANY["name"]), "")  # 不把记号当账套键

    def test_an_operator_hand_in_outside_the_chat_writes_the_tasks_set_without_asking_between_the_two(self):
        # 12-01 变基（A1+B 代录交单只标排队 + 主档认领并列问一次）：代录交单在代录请求里、不在对话工具里，按任务认会话；
        # 同期 T.8 / T.9 并列也不问「选账套」，写进任务会话那本；任务会话解析不出 → 停在「本对话账套未定」
        frappe.local.pearnly_assistant = None
        self.masters(self.t8)
        with conversation.for_task("TK1"):
            result = self.prepare(base.doc(date="2026-06-15"))
            self.assertNotIn("hold", result, result)
            self.assertEqual(result["book"]["key"], self.t8)
            self.pin = None  # 任务挂的就是这家、却解析不出本对话账套（`pinned` 对接 Express 的公司回「未定」）
            self.assertEqual(self.prepare(base.doc(date="2026-06-15"))["hold"], conversation.LEDGER_NEEDED)

    def test_the_stock_entry_and_the_search_use_it_too(self):
        _utils(self)
        from pearnly_erp_portal.express import precheck, stock_entry
        body = {"date": "2026-06-15", "lines": [{"product": "P1"}]}
        from pearnly_core.cc_desktop import requests
        with mock.patch.object(requests, "waiting", lambda kind, book_key, **kw: None):  # 有电脑能读（12-03 分码）
            result = stock_entry.prepare(body, COMPANY, lambda company, chosen: self.reads.append(chosen["key"]))
        self.assertEqual(result.get("hold"), E.READING)
        self.assertEqual(self.reads, [self.t8])  # 读的是 T.8 的主档，不是停在「同期两份」
        fake.STATE.db.table("Purchase Document")["PUR-1"] = {"name": "PUR-1", "company": COMPANY["name"],
                                                              "ledger_book": self.t9, "doc_date": "2026-06-15"}
        with mock.patch.object(precheck.push, "_company", lambda name: COMPANY):
            # 记过的 ledger_book（网页按日期选的 T.9）：对话里以本对话账套为准
            self.assertEqual(precheck._book_of("Purchase Document", "PUR-1", COMPANY["name"]), self.t8)
            frappe.local.pearnly_assistant = None
            self.assertEqual(precheck._book_of("Purchase Document", "PUR-1", COMPANY["name"]), self.t9)


class NoBookTests(unittest.TestCase):
    """A9：「没有账套」不是等电脑。计划与判定如实报「没有账套」，不再永远等电脑；网页的单仍每分钟再看。"""

    def test_no_book_is_not_a_reason_that_fixes_itself(self):
        self.assertNotIn(E.NO_BOOK, E.RETRY_REASONS)
        self.assertTrue(E.needs_person(E.HELD, E.NO_BOOK))
        self.assertIn(E.NO_BOOK, E.POLL_REASONS)  # 网页 / LINE 的单：电脑报了新年度账套就接着写
        for reason in E.RETRY_REASONS:
            self.assertIn(reason, E.POLL_REASONS)

    def test_the_precheck_reports_no_account_set_and_ledger_needed_as_not_writable(self):
        _utils(self)
        from pearnly_core.write_precheck import contracts as card
        from pearnly_erp_portal.express import precheck
        self.assertEqual(precheck._state({"hold": E.NO_BOOK}), (card.NOT_WRITABLE, precheck.NO_ACCOUNT_SET))
        self.assertEqual(precheck.NO_ACCOUNT_SET, "no_account_set")
        # 12-04 O2 第二轮：对话选定的那本没连接（`target.pick` 的 ``missing``）→ 卡上说那本没连接，不说笼统的「没有账套」
        self.assertEqual(precheck._state({"hold": E.NO_BOOK, "missing": True}),
                         (card.NOT_WRITABLE, target.recorded_missing_text()))
        self.assertEqual(precheck._state({"hold": conversation.LEDGER_NEEDED}),
                         (card.NOT_WRITABLE, conversation.LEDGER_NEEDED))
        self.assertEqual(precheck._state({"hold": E.NO_WRITER}), (card.WAITING, E.NO_WRITER))
        # 期间不符：判定 / 计划如实报（同 Cowork 推送的原因码），不归等电脑
        self.assertEqual(precheck._state({"hold": E.PERIOD_OUTSIDE}), (card.NOT_WRITABLE, precheck.PERIOD_MISMATCH))
        self.assertEqual(precheck.PERIOD_MISMATCH, "account_period_mismatch")
        from pearnly_core.assistant import write_plan
        self.assertEqual(write_plan.SKIP_PERIOD_MISMATCH, precheck.PERIOD_MISMATCH)

    def test_the_period_reason_has_words_in_four_languages(self):
        from pearnly_erp_portal.express import pending
        key = pending.REASONS[E.PERIOD_OUTSIDE]
        rows = [line.split("\t") for line in (base.ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/i18n/messages.tsv")
                .read_text(encoding="utf-8").splitlines()]
        words = next((row[:4] for row in rows if len(row) >= 5 and row[4] == key), None)
        self.assertTrue(words and all(words), key)


class PlanGateTests(base.PushModule):
    """写入只走计划下沉到 ERP 推送入口：`push.send` 在 CC 对话里执行（直写）要 `write_plan.permit` 放行那张单。"""

    LINKED = "2026-10-20 00:00:00"

    def setUp(self):
        super().setUp()
        base.LinkStates.link_fixture(self)
        fake.STATE.db.table("ERP Company")["CO-1"].update(express_enabled=1, express_linked_at=self.LINKED)
        db = fake.STATE.db
        db.table("Purchase Document")["PUR-1"] = {"name": "PUR-1", "status": "submitted", "doc_kind": "purchase_invoice",
                                                  "company": "CO-1", "creation": "2026-10-21 09:00:00",
                                                  "ledger_state": E.QUEUED, "owner": "staff@x"}
        db.table("ERP Stock Entry")["SE-1"] = {"name": "SE-1", "status": "submitted", "direction": "in",
                                               "warehouse": "W1", "creation": "2026-10-21 09:00:00",
                                               "ledger_state": E.QUEUED, "owner": "staff@x"}
        self.permitted = set()
        self.asked = []
        from pearnly_core.assistant import write_plan

        def permit(ids):
            self.asked.append(list(ids))
            return [i for i in ids if i in self.permitted], {i: "not_started" for i in ids if i not in self.permitted}

        patcher = mock.patch.object(write_plan, "permit", permit)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.prepared = []
        patcher = mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body: self.prepared.append(
            doctype) or ({"hold": E.READING, "book": {}}, None, None))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.push, "document", lambda doctype, name: {"ref": name, "number": name,
                                                                                  "lines": [1]})
        patcher.start()
        self.addCleanup(patcher.stop)
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        self.addCleanup(setattr, frappe.local, "pearnly_assistant", None)
        # 这段对话 / 这个代录任务挂的是这家、本对话账套已定（交单硬拦只在拿不到它时停下，见下面那条）
        self.pin = {"status": "set", "key": "K-1", "label": "T.8", "options": []}
        patcher = mock.patch.object(conversation, "pinned", lambda row, task=None: self.pin)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_push_in_a_conversation_that_cannot_resolve_its_account_set_stops_instead_of_picking_by_date(self):
        """11-30 云端真机（管钱底线「只写对话选中的账套」）：对话 / 代录里交单却拿不到这家的本对话账套 → 停在「本对话账套未定」，
        不准备、不按单据日期另选一本写；网页、每分钟巡检不在对话里，照旧。"""
        self.pin = None
        self.permitted.add("P:PUR-1")
        out = self.push.send("Purchase Document", "PUR-1", operator={"id": "b1", "task": "TK1"})
        self.assertEqual((out["status"], out["reason"]), ("held", conversation.LEDGER_NEEDED))
        self.assertEqual(self.prepared, [])
        frappe.local.pearnly_assistant = None
        fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="")
        self.assertEqual(self.push.send("Purchase Document", "PUR-1")["status"], "held")  # 网页路径：照旧准备
        self.assertEqual(self.prepared, ["Purchase Document"])

    def test_a_direct_push_in_a_conversation_without_a_started_plan_is_refused(self):
        out = self.push.send("Purchase Document", "PUR-1")
        self.assertEqual((out["status"], out["reason"]), ("not_pushed", "not_started"))
        self.assertEqual(self.prepared, [])
        self.assertEqual(fake.STATE.db.table("Purchase Document")["PUR-1"]["ledger_state"], E.QUEUED)  # 单据不动
        self.permitted.add("P:PUR-1")
        self.assertEqual(self.push.send("Purchase Document", "PUR-1")["status"], "held")
        self.assertEqual(self.prepared, ["Purchase Document"])

    def test_a_stock_entry_is_found_by_either_of_its_document_ids(self):
        self.permitted.add("M:SE-1")  # erp_list_documents 给的写法；判定卡是 T:
        self.assertNotEqual(self.push.send("ERP Stock Entry", "SE-1")["status"], "not_pushed")
        self.assertIn("T:SE-1", self.asked[-1])

    def test_operator_hand_in_the_web_and_the_minute_retry_are_not_gated(self):
        self.assertNotEqual(self.push.send("Purchase Document", "PUR-1", operator={"id": "b1", "task": "TK1"})["status"],
                            "not_pushed")
        frappe.local.pearnly_assistant = None
        fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="")
        self.assertNotEqual(self.push.send("Purchase Document", "PUR-1")["status"], "not_pushed")
        self.assertEqual(self.asked, [])

    def test_an_operator_hand_in_prepares_with_the_tasks_conversation_account_set(self):
        seen = []
        with mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body: seen.append(
                conversation._TASK.get()) or ({"hold": E.READING, "book": {}}, None, None)):
            frappe.local.pearnly_assistant = None
            self.push.send("Purchase Document", "PUR-1", operator={"id": "b1", "task": "TK1"})
        self.assertEqual(seen, ["TK1"])
        self.assertEqual(conversation._TASK.get(), "")


    def test_an_operator_hand_in_prepares_again_a_document_the_web_left_on_a_choice(self):
        # 测试机1 11-12 按类查全（ERP 代录交单）：网页按日期停在「同期两本选哪本」（held、choice_needed:account_set、没写账件）的单，
        # 代录交单照样按任务会话的本对话账套重新准备，不因网页那一问停下
        fake.STATE.db.table("Purchase Document")["PUR-1"].update(
            ledger_state=E.HELD, ledger_reason="choice_needed:account_set", ledger_job=None, ledger_book=None,
            ledger_needed='[{"kind": "account_set", "subject": "year:2025-01-01"}]')
        seen = []
        with mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body: seen.append(
                conversation._TASK.get()) or ({"hold": E.READING, "book": {}}, None, None)):
            frappe.local.pearnly_assistant = None
            self.push.send("Purchase Document", "PUR-1", operator={"id": "b1", "task": "TK1"})
        self.assertEqual(seen, ["TK1"])

    def test_a_document_submitted_from_a_guided_intake_passes_by_the_intake_record_in_the_plan(self):
        # 引导「确定」的写入计划记的是收单记录 ``I:<记录>``；提交出的采购单按它认
        fake.STATE.db.table("ERP LINE Intake")["INT-1"] = {"name": "INT-1", "source": "cc", "purchase": "PUR-1"}
        self.permitted.add("I:INT-1")
        self.assertNotEqual(self.push.send("Purchase Document", "PUR-1")["status"], "not_pushed")
        self.assertIn("I:INT-1", self.asked[-1])

    def test_queue_carries_the_guide_conversation_into_the_background_send(self):
        queued = []
        with mock.patch.object(frappe, "enqueue", lambda method, **kwargs: queued.append(kwargs), create=True), \
                mock.patch.object(self.push, "_eligible", lambda doctype, doc: True):
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state="")
            with conversation.for_session("sesn_1"):
                self.push.queue("Purchase Document", "PUR-1")
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state="")
            self.push.queue("Purchase Document", "PUR-1")  # 网页 / LINE / 代录开录时提交的：不带
        self.assertEqual([item.get("session") for item in queued], ["sesn_1", None])
        seen = []
        frappe.local.pearnly_assistant = None
        self.permitted.add("P:PUR-1")
        with mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body: seen.append(
                conversation.session()) or ({"hold": E.READING, "book": {}}, None, None)):
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state=E.QUEUED)
            self.push.send("Purchase Document", "PUR-1", session="sesn_1")
        self.assertEqual(seen, ["sesn_1"])          # 后台按那段对话准备（本对话账套）
        self.assertIn("P:PUR-1", self.asked[-1])  # 也过写入计划的门
        self.assertEqual(conversation.session(), "")

    def test_a_document_submitted_while_the_operator_hands_in_gets_no_background_direct_send(self):
        # 11-30 云端真机（22:57）：代录交单把收单记录提交成单时，提交后那件后台直写准备抢在代录之前跑——对话外按日期选账套，
        # 同期两本停在「选账套」推荐现用那本；同期只有一本时还会排出直写写账件，把代录挤成 already_queued。代录交单范围里只标排队、
        # 不排后台件（紧接着按任务交代录）；范围外照旧排
        queued = []
        with mock.patch.object(frappe, "enqueue", lambda method, **kwargs: queued.append(kwargs), create=True), \
                mock.patch.object(self.push, "_eligible", lambda doctype, doc: True):
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state="")
            with conversation.operator_handing_in():
                self.assertTrue(conversation.handing_in())
                self.push.queue("Purchase Document", "PUR-1")
            self.assertFalse(conversation.handing_in())
            self.assertEqual(queued, [])  # 没有后台直写那件：不会对话外选账套，也不会排出直写写账件
            self.assertEqual(fake.STATE.db.table("Purchase Document")["PUR-1"]["ledger_state"], E.QUEUED)  # 照样标排队
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state="")
            self.push.queue("Purchase Document", "PUR-1")  # 网页 / LINE 提交：照旧排
        self.assertEqual(len(queued), 1)

    def test_the_hand_in_that_follows_the_quiet_queue_writes_only_the_conversation_set_or_stops(self):
        # A1+B 与主档认领叠加（12-01 变基）：代录交单范围里提交只标排队、不排后台件；紧接着的代录交单按任务会话的本对话账套准备
        # （不在「选账套」停下）；任务拿不到本对话账套 → 停在「本对话账套未定」，不退回按日期另选
        queued = []
        with mock.patch.object(frappe, "enqueue", lambda method, **kwargs: queued.append(kwargs), create=True), \
                mock.patch.object(self.push, "_eligible", lambda doctype, doc: True):
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state="", ledger_job=None)
            with conversation.operator_handing_in():
                self.push.queue("Purchase Document", "PUR-1")
        self.assertEqual(queued, [])
        self.assertEqual(fake.STATE.db.table("Purchase Document")["PUR-1"]["ledger_state"], E.QUEUED)
        frappe.local.pearnly_assistant = None  # 交单在代录请求里，不在对话工具里：按任务认会话
        seen = []
        with mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body: seen.append(
                conversation.wanted({"name": COMPANY["name"]})) or ({"hold": E.READING, "book": {}}, None, None)):
            self.push.send("Purchase Document", "PUR-1", operator={"id": "b1", "task": "TK1"})
            self.assertEqual(seen, ["K-1"])  # 按本对话账套准备，没停在选账套
            self.pin = {"status": "needed", "key": "", "label": "", "options": []}  # 挂的是这家、账套未定
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="")
            self.push.send("Purchase Document", "PUR-1", operator={"id": "b1", "task": "TK1"})
            self.assertEqual(seen, ["K-1", ""])  # 交给 `target.pick` 的是「未定」→ ledger_needed（R2_5 那组钉住）
            self.pin = None  # 任务的会话挂的不是这家
            fake.STATE.db.table("Purchase Document")["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="")
            out = self.push.send("Purchase Document", "PUR-1", operator={"id": "b1", "task": "TK1"})
        self.assertEqual((out["status"], out["reason"]), ("held", conversation.LEDGER_NEEDED))
        self.assertEqual(seen, ["K-1", ""])  # 硬拦：不准备

    def test_the_operator_submits_the_intake_record_inside_the_hand_in_scope(self):
        source = (base.ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py").read_text(encoding="utf-8")
        body = source[source.index("def _submit_intake("):source.index("def _partial_docnums(")]
        self.assertIn("with conversation.for_task(task), conversation.operator_handing_in():\n                chat_intake.submit_chat(row.name)", body)


class RecordedBookTests(_Books):
    """12-02 单上记账套兜底（管钱底线「只写对话选中的账套」）：对话外准备一张对话里建的单，写单上记的本对话账套，不按日期另挑。

    两本不同年度：T.7（2024，次年段到 2025-12-31）、T.8（2025，这家这一年选过它）。票据日期 2025-06-15 按日期选的是 T.8
    （本年期间优先），对话里选的是 T.7（期间也覆盖这一天，Express 收得下）——对话外重试必须仍写 T.7。"""

    DAY = "2025-06-15"

    def setUp(self):
        super().setUp()
        frappe.local.pearnly_assistant = None  # 对话外：每分钟巡检、「再写一次」、答题后重准备都不在对话里
        # 2025 年度 T.8 / T.9 同期，这家选过 T.8：按日期就是 T.8（选过的那本）
        choices.remember(COMPANY["name"], choices.ACCOUNT_SET, "year:2025-01-01", self.t8, "T.8")

    def test_by_date_the_other_year_would_be_picked(self):
        self.assertEqual(target.pick(COMPANY, self.DAY)["book"]["key"], self.t8)

    def test_outside_the_conversation_a_recorded_book_is_written_not_the_dated_one(self):
        self.masters(self.t7)
        result = self.prepare(base.doc(date=self.DAY, **{E.CONVERSATION_BOOK: self.t7}))
        self.assertNotIn("hold", result, result)
        self.assertEqual((result["book"]["key"], result["payload"]["account_set"]), (self.t7, T7_PATH))

    def test_two_books_of_one_year_write_the_recorded_one_not_the_remembered_one(self):
        self.masters(self.t9)
        day = "2026-06-15"  # T.8 / T.9 同期：按日期写这家选过的 T.8
        self.assertEqual(target.pick(COMPANY, day)["book"]["key"], self.t8)
        result = self.prepare(base.doc(date=day, **{E.CONVERSATION_BOOK: self.t9}))
        self.assertNotIn("hold", result, result)
        self.assertEqual(result["book"]["key"], self.t9)

    def test_a_recorded_book_no_longer_connected_or_out_of_period_stops_instead_of_picking_by_date(self):
        result = self.prepare(base.doc(date=self.DAY, **{E.CONVERSATION_BOOK: "gone"}))
        self.assertEqual((result["hold"], result.get("book")), (E.NO_BOOK, None))
        result = self.prepare(base.doc(date="2027-03-01", **{E.CONVERSATION_BOOK: self.t7}))
        self.assertEqual((result["hold"], result["book"]["key"]), (E.PERIOD_OUTSIDE, self.t7))

    def test_inside_a_conversation_its_own_account_set_still_comes_first(self):
        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        with mock.patch.object(conversation, "_conversation_of",
                               lambda task: (COMPANY["name"], {"status": "set", "id": self.t8, "label": "T.8"})):
            self.assertEqual(conversation.wanted_for(COMPANY, self.t7), self.t8)
        frappe.local.pearnly_assistant = None
        self.assertEqual(conversation.wanted_for(COMPANY, self.t7), self.t7)
        self.assertIsNone(conversation.wanted_for(COMPANY, ""))  # 没记：按日期（网页 / LINE / 旧单照旧）

    def test_only_a_book_recorded_by_the_conversation_counts(self):
        # 准备停下时按日期写上的 ledger_book（没有来由）不算：旧单重试照旧按日期，不被钉在当时那本
        self.assertEqual(conversation.recorded({"ledger_book": self.t7, "ledger_book_from": "conversation"}), self.t7)
        for row in ({"ledger_book": self.t7}, {"ledger_book": self.t7, "ledger_book_from": ""}, {}, None,
                    types.SimpleNamespace(ledger_book=self.t7, ledger_book_from=None)):
            self.assertEqual(conversation.recorded(row), "", row)

    def test_the_stock_entry_the_needed_items_and_the_precheck_use_the_recorded_book(self):
        _utils(self)
        from pearnly_erp_portal.express import precheck, prepare, stock_entry
        body = {"date": self.DAY, "lines": [{"product": "P1"}], E.CONVERSATION_BOOK: self.t7}
        from pearnly_core.cc_desktop import requests
        with mock.patch.object(requests, "waiting", lambda kind, book_key, **kw: None):  # 有电脑能读（12-03 分码）
            held = stock_entry.prepare(body, COMPANY, lambda c, chosen: self.reads.append(chosen["key"])).get("hold")
        self.assertEqual(held, E.READING)
        self.assertEqual(self.reads, [self.t7])
        seen = []
        with mock.patch.object(prepare.target, "pick", lambda row, day, wanted=None: seen.append(wanted) or {"book": None}):
            prepare.party_needed(base.doc(date=self.DAY, **{E.CONVERSATION_BOOK: self.t7}), COMPANY)
            prepare.service_vat_needed(base.doc(date=self.DAY, **{E.CONVERSATION_BOOK: self.t7}), COMPANY)
            prepare.group_needed(base.doc(date=self.DAY, **{E.CONVERSATION_BOOK: self.t7}), COMPANY)
            prepare.party_needed(base.doc(date=self.DAY), COMPANY)
        self.assertEqual(seen, [self.t7, self.t7, self.t7, None])
        table = fake.STATE.db.table("Purchase Document")
        table["PUR-9"] = {"name": "PUR-9", "company": COMPANY["name"], "doc_date": self.DAY, "ledger_book": self.t7,
                          "ledger_book_from": "conversation"}
        with mock.patch.object(precheck.push, "_company", lambda name: COMPANY):
            self.assertEqual(precheck._book_of("Purchase Document", "PUR-9", COMPANY["name"]), self.t7)
            table["PUR-9"].update(ledger_book=None, ledger_book_from=None)
            self.assertEqual(precheck._book_of("Purchase Document", "PUR-9", COMPANY["name"]), self.t8)  # 没记：按日期

    def test_the_pos_day_refund_and_exempt_mode_read_the_recorded_book(self):
        from pearnly_erp_portal.express import pos_day
        seen = []
        with mock.patch.object(target, "pick", lambda row, day, wanted=None: seen.append(wanted) or {"book": None}):
            pos_day._cross_year(COMPANY["name"], "2024-12-30", self.DAY, self.t7)
            pos_day._exempt_mode(COMPANY["name"], self.DAY, self.t7)
            pos_day._exempt_mode(COMPANY["name"], self.DAY)
        self.assertEqual(seen, [None, self.t7, self.t7, None])  # 原 HS 那本按原单日期，退货 / 免税看的那本按单上记的

    def test_the_original_year_book_of_a_cross_year_refund_is_picked_by_its_date_even_inside_a_conversation(self):
        """已知问题 #1（12-04）：跨年退货交给 CC 桌面版的原年度账套位置（``against_book``）按原单日期选，与判跨年的那一步同一本；
        本对话账套只管退货写进哪本——以前在 CC 对话 / 代录里取成了本对话账套（退货当期那本），CC 复制客户档时转人工。"""
        from pearnly_erp_portal.express import pos_day
        books = {"2024-12-30": {"key": "T7", "path": T7_PATH}, self.DAY: {"key": self.t8, "path": "T8"}}
        seen = []

        def pick(row, day, wanted=None):
            seen.append(wanted)
            return {"book": {"key": wanted, "path": "CONVERSATION"} if wanted else books[str(day)]}

        frappe.local.pearnly_assistant = {"session_id": "sesn_1"}
        try:
            with mock.patch.object(conversation, "_conversation_of",
                                   lambda task: (COMPANY["name"], {"status": "set", "id": self.t8, "label": "T.8"})), \
                    mock.patch.object(target, "pick", pick):
                self.assertTrue(pos_day._cross_year(COMPANY["name"], "2024-12-30", self.DAY))
                self.assertEqual(pos_day._book_path(COMPANY["name"], "2024-12-30"), T7_PATH)
        finally:
            frappe.local.pearnly_assistant = None
        self.assertEqual(seen, [None, self.t8, None])  # 原单那本两处都按日期；退货那本按本对话账套
        seen.clear()
        with mock.patch.object(target, "pick", pick):   # 对话外（夜间 1:20 / 重试）：照旧按日期，单上记的只管退货那本
            self.assertTrue(pos_day._cross_year(COMPANY["name"], "2024-12-30", self.DAY, self.t8))
            self.assertEqual(pos_day._book_path(COMPANY["name"], "2024-12-30"), T7_PATH)
        self.assertEqual(seen, [None, self.t8, None])
        seen.clear()
        with mock.patch.object(target, "pick", pick):   # 原 HS 建单时记了本对话账套（同期几本里选的那本）：原单那本就是它
            self.assertTrue(pos_day._cross_year(COMPANY["name"], "2024-12-30", self.DAY, "", self.t7))
            self.assertEqual(pos_day._book_path(COMPANY["name"], "2024-12-30", self.t7), T7_PATH)
        self.assertEqual(seen, [None])   # 写进过哪本就是哪本，不按日期重新挑

    def test_the_book_of_the_original_is_followed_when_it_moved_and_waited_for_when_it_is_gone(self):
        # 代码审查（12-28）：账套搬到新服务器后编号变了，退货单一直停在「没有账套」。认接替它的那本；没有的回空，由调用方停下等
        from pearnly_erp_portal.express import pos_day
        heir = {"key": "NEW7", "path": T7_PATH, "period_start": "2024-01-01", "period_end": "2024-12-31"}
        this_year = {"key": "NOW", "path": T8_PATH, "period_start": "2025-01-01", "period_end": "2025-12-31"}
        for listed, want in (([heir, this_year], heir), ([this_year], {}), ([heir, {**heir, "key": "COPY"}], {})):
            with mock.patch.object(target, "named", lambda row, key: None), mock.patch.object(target, "books_of", lambda row: listed):
                self.assertEqual(pos_day._original_book(COMPANY["name"], "2024-12-30", "OLD7"), want)
                if len(listed) == 2 and not want:   # 同一本又挂了副本：用这家这一年选过的那本
                    with mock.patch.object(target, "pick", lambda row, day: {"book": listed[1]}):
                        self.assertEqual(pos_day._original_book(COMPANY["name"], "2024-12-30", "OLD7"), listed[1])


    def test_a_recorded_book_that_is_not_connected_is_named_on_the_pending_list(self):
        # 停下要看得见原因：单上记的本对话账套没连接 ≠ 日期不在已连接各本的期间里（那句会误导：别的账套可能正好覆盖这天）
        from pearnly_erp_portal.express import pending
        row = {"name": "PUR-1", "company": COMPANY["name"], "doctype": "Purchase Document", "ledger_state": E.HELD,
               "ledger_reason": E.NO_BOOK, "number": "PUR-1", "party": "", "total": None, "date": self.DAY,
               "direction": "", "recorded": True}
        dated = {COMPANY["name"]: lambda day: "dated " + day}
        self.assertEqual(pending._item(row, dated)["reason_label"], target.recorded_missing_text())
        self.assertEqual(pending._item({**row, "recorded": False}, dated)["reason_label"], "dated " + self.DAY)


class DirectPushRefusalTests(_Conversation):
    """对话里让 CC 直接推（`cc_tools._ledger_refusal`）：系统摆上的账套与写账准备同一个结论，说「未定」才问，期间不符的不问账套。"""

    def test_only_an_undecided_account_set_asks(self):
        _utils(self)
        sys.modules["frappe.utils"].__getattr__ = lambda name: (lambda *a, **k: None)   # 只为能导入，这条不用它们
        from pearnly_core.assistant import ledger
        from pearnly_erp_portal.express import cc_tools
        self.pin = {"status": "set", "id": self.t8, "label": "T.8", "options": [{"id": self.t8, "label": "T.8", "covers": True}],
                    "placed": {"project": COMPANY["name"]}}
        table = fake.STATE.db.table("Purchase Document")
        row = types.SimpleNamespace(company=COMPANY["name"])
        with mock.patch.object(cc_tools.push, "_company", lambda name: COMPANY), \
                mock.patch.object(cc_tools.mrerp_push, "handles", lambda company: False), \
                mock.patch.object(ledger, "fits", lambda found, day: day == "2026-06-15", create=True):
            for day, asks in (("2026-06-15", False), ("2026-03-01", True), ("2027-01-05", False)):   # 合适 / 该用另一本 / 期间外
                table["PUR-7"] = {"name": "PUR-7", "company": COMPANY["name"], "doc_date": day}
                with self.subTest(day=day):
                    found = cc_tools._ledger_refusal("P:PUR-7", row)
                    self.assertEqual(bool(found), asks)
                    if asks:
                        self.assertEqual([item["label"] for item in found["allowed_account_sets"]], ["T.8"])


class RecordedBookPushTests(base.PushModule):
    """建单时记、准备时读、停下不抹（`push.queue` / `document` / `_send` / `poll`）。"""

    LINKED = "2026-10-20 00:00:00"

    def setUp(self):
        super().setUp()
        base.LinkStates.link_fixture(self)
        fake.STATE.db.table("ERP Company")["CO-1"].update(express_enabled=1, express_linked_at=self.LINKED)
        self.table = fake.STATE.db.table("Purchase Document")
        self.table["PUR-1"] = {"name": "PUR-1", "status": "submitted", "doc_kind": "purchase_invoice", "company": "CO-1",
                               "creation": "2026-10-21 09:00:00", "ledger_state": "", "owner": "staff@x"}
        self.pin = {"status": "set", "key": "K-1", "label": "T.7", "options": []}
        self.inside = False
        patcher = mock.patch.object(conversation, "pinned", lambda row, task=None: self.pin if (
            self.inside or conversation._TASK.get()) else None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.queued = []
        for patcher in (mock.patch.object(frappe, "enqueue", lambda method, **kw: self.queued.append(kw), create=True),
                        mock.patch.object(self.push, "_eligible", lambda doctype, doc: True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def queue(self):
        self.table["PUR-1"].update(ledger_state="", ledger_book=None, ledger_book_from=None, ledger_task=None)
        self.push.queue("Purchase Document", "PUR-1")
        return {key: self.table["PUR-1"].get(key) for key in ("ledger_state", "ledger_book", "ledger_book_from")}

    def test_a_document_built_in_a_conversation_records_its_account_set_when_queued(self):
        self.inside = True
        self.assertEqual(self.queue(), {"ledger_state": E.QUEUED, "ledger_book": "K-1", "ledger_book_from": "conversation"})

    def test_a_book_nobody_chose_is_recorded_only_when_the_date_uses_it(self):
        """D-315：不合适的不记在单上——记了，离开对话后重试会当成人选的写进去。"""
        from pearnly_core.assistant import ledger
        self.inside = True
        self.pin = {"status": "set", "key": "K-1", "label": "T.7", "options": [], "placed": {"project": "CO-1"}}
        self.table["PUR-1"]["doc_date"] = "2026-12-20"
        for fits, book in ((False, None), (True, "K-1")):
            with mock.patch.object(ledger, "fits", lambda found, day: fits, create=True):
                self.assertEqual(self.queue()["ledger_book"], book)
                self.assertIs(self.push._fits(self.pin, "Purchase Document", "PUR-1"), fits)

    def test_a_conversation_account_set_no_longer_connected_is_still_the_one_recorded(self):
        """12-04 O2：对话选的那本此刻没连上（`pinned` 的 ``missing``）：单上记的仍是它，不是剩下的那本；之后对话外的重试、名单变化
        重判都只认它，停在「没有账套」、待处理说「对话中选定的账套未连接」（`pending._no_book_label` → `target.recorded_missing_text`）。"""
        self.inside = True
        self.pin = {"status": "set", "key": "K-GONE", "label": "", "options": [{"id": "K-2", "label": "B"}], "missing": True}
        self.assertEqual(self.queue(), {"ledger_state": E.QUEUED, "ledger_book": "K-GONE", "ledger_book_from": "conversation"})
        self.assertEqual(conversation.recorded(self.table["PUR-1"]), "K-GONE")

    def test_the_operator_hand_in_records_the_tasks_account_set(self):
        with conversation.for_task("TK1"), conversation.operator_handing_in():
            self.assertEqual(self.queue()["ledger_book"], "K-1")
        self.assertEqual(self.table["PUR-1"]["ledger_task"], "TK1")
        self.assertEqual(self.queued, [])

    def test_web_line_and_an_undecided_conversation_record_nothing(self):
        self.assertEqual(self.queue(), {"ledger_state": E.QUEUED, "ledger_book": None, "ledger_book_from": None})
        self.inside = True
        self.pin = {"status": "needed", "key": "", "label": "", "options": []}
        self.assertEqual(self.queue(), {"ledger_state": E.QUEUED, "ledger_book": None, "ledger_book_from": None})

    def test_the_document_body_carries_only_a_conversation_book(self):
        with mock.patch.object(self.push, "_document", lambda doctype, name: {"ref": name}):
            self.table["PUR-1"].update(ledger_book="K-1", ledger_book_from="conversation")
            self.assertEqual(self.push.document("Purchase Document", "PUR-1"), {"ref": "PUR-1", E.CONVERSATION_BOOK: "K-1"})
            self.table["PUR-1"].update(ledger_book_from=None)  # 按日期写上的（旧单）：不带，准备照旧按日期
            self.assertEqual(self.push.document("Purchase Document", "PUR-1"), {"ref": "PUR-1"})

    def held(self, recorded, book=None, reason=E.NO_BOOK):
        self.table["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="", ledger_job=None, ledger_book="K-1",
                                   ledger_book_from="conversation" if recorded else None)
        with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": name, "number": name, "lines": [1]}), \
                mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body: (
                    {"hold": reason, "book": book}, None, None)):
            out = self.push.send("Purchase Document", "PUR-1")
        return out, self.table["PUR-1"].get("ledger_book")

    def test_a_hold_does_not_wipe_the_recorded_book(self):
        self.assertEqual(self.held(True), ({"status": "held", "reason": E.NO_BOOK}, "K-1"))
        self.assertEqual(self.held(False), ({"status": "held", "reason": E.NO_BOOK}, None))  # 旧单照旧
        # 这次准备用了别的那本（另一段对话里再交，本对话账套优先）停下要人选：记这次用的那本，网页按它列选项、答题
        self.assertEqual(self.held(True, {"key": "K-2"}, "choice_needed:account"),
                         ({"status": "held", "reason": "choice_needed:account"}, "K-2"))

    def test_a_web_correction_of_a_conversation_purchase_keeps_its_account_set(self):
        self.table["PUR-0"] = {"name": "PUR-0", "ledger_book": "K-1", "ledger_book_from": "conversation"}
        self.table["PUR-1"]["corrected_from"] = "PUR-0"
        self.assertEqual(self.queue(), {"ledger_state": E.QUEUED, "ledger_book": "K-1", "ledger_book_from": "conversation"})
        self.table["PUR-0"]["ledger_book_from"] = None  # 原单是按日期写的：新单照旧按日期
        self.assertEqual(self.queue(), {"ledger_state": E.QUEUED, "ledger_book": None, "ledger_book_from": None})

    def test_the_operator_hand_in_records_its_task_in_the_same_write_as_the_queue(self):
        # 同一次 set_value（同一事务）：提交出错整笔回滚时单上不会只剩归属；代录交单外（引导、网页）不记任务
        writes = []
        real = frappe.db.set_value
        with mock.patch.object(frappe.db, "set_value", lambda doctype, name, values=None, *a, **kw: writes.append(
                dict(values) if isinstance(values, dict) else values) or real(doctype, name, values, *a, **kw)):
            with conversation.for_task("TK1"), conversation.operator_handing_in():
                self.queue()
        self.assertEqual([{k: v for k, v in w.items() if k != "ledger_queued_at"} for w in writes if isinstance(w, dict) and "ledger_task" in w],
                         [{"ledger_state": E.QUEUED, "ledger_reason": "", "ledger_target": E.LEDGER_EXPRESS, "ledger_book": "K-1",
                           "ledger_book_from": "conversation", "ledger_task": "TK1"}])
        self.table["PUR-1"]["ledger_task"] = None
        with conversation.for_task("TK1"):  # 任务里、但不是交单提交（例：任务对话里引导确定）
            self.queue()
        self.inside = True
        self.queue()
        self.assertIsNone(self.table["PUR-1"].get("ledger_task"))

    def test_handing_in_again_moves_the_document_to_the_current_task_only_when_it_changed(self):
        writes = []
        real = frappe.db.set_value
        self.table["PUR-1"]["ledger_task"] = "TK1"
        with mock.patch.object(frappe.db, "set_value", lambda *a, **kw: writes.append(a[2:]) or real(*a, **kw)):
            self.push.claim_task("Purchase Document", "PUR-1", "TK1")  # rehand / 继续：同一任务不改
            self.assertEqual(writes, [])
            with mock.patch.object(self.push, "task_open", lambda task: task == "TK1"):
                self.push.claim_task("Purchase Document", "PUR-1", "TK2")  # 旧任务还开着：仍归它
            self.assertEqual(writes, [])
            self.push.claim_task("Purchase Document", "PUR-1", "TK2")  # 旧任务结束后在新任务里再交
            self.push.claim_task("ERP Stock Entry", "SE-9", "TK2")      # 收单记录不建库存单：不记
            self.push.claim_task("Purchase Document", "PUR-1", "")
        self.assertEqual(self.table["PUR-1"]["ledger_task"], "TK2")
        self.assertEqual(len(writes), 1)

    def test_the_minute_poll_leaves_a_document_of_an_open_operator_task_to_that_task(self):
        prepared, open_tasks = [], {"TK1"}
        self.table["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="", ledger_job=None, ledger_book="K-1",
                                   ledger_book_from="conversation", ledger_task="TK1")
        with mock.patch.object(self.push, "_document", lambda doctype, name: {"ref": name, "number": name, "lines": [1]}), \
                mock.patch.object(self.push, "task_open", lambda task: task in open_tasks), \
                mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body: prepared.append(
                    conversation.wanted_for({"name": "CO-1"}, body.get(E.CONVERSATION_BOOK))) or (
                    {"hold": E.READING, "book": {}}, None, None)):
            # 任务没结束（提交到代录拿锁之间、或交单请求中途出错留下的）：巡检不抢
            self.assertEqual(self.push.send("Purchase Document", "PUR-1", poll=True)["status"], "skipped")
            self.assertEqual(prepared, [])
            # 不是巡检（人点「再写一次」、答题后）照常准备，不受任务归属影响
            self.push.send("Purchase Document", "PUR-1")
            # 任务完成 / 停止 / 失效：巡检接走，写单上那本
            open_tasks.clear()
            self.table["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="")
            self.push.send("Purchase Document", "PUR-1", poll=True)
            # 网页的单（没有任务、没有对话账套）：照旧按日期
            self.table["PUR-1"].update(ledger_state=E.QUEUED, ledger_reason="", ledger_task=None, ledger_book_from=None)
            self.push.send("Purchase Document", "PUR-1", poll=True)
        self.assertEqual(prepared, ["K-1", "K-1", None])

    def test_a_task_is_open_until_finished_stopped_expired_or_gone(self):
        from pearnly_core.express_operator import tasks
        state = {"status": "preparing", "expired": False, "exists": True}
        with mock.patch.object(frappe.db, "exists", lambda doctype, name=None: state["exists"], create=True), \
                mock.patch.object(frappe, "get_doc", lambda doctype, name=None, **kw: types.SimpleNamespace(
                    status=state["status"]), create=True), \
                mock.patch.object(tasks, "expired", lambda doc: state["expired"]):
            for status in ("preparing", "queued", "running", "attention"):
                state["status"] = status
                self.assertTrue(self.push.task_open("TK1"), status)
            for status in tasks.FINAL:
                state["status"] = status
                self.assertFalse(self.push.task_open("TK1"), status)
            state.update(status="preparing", expired=True)  # 现有失效判法（7 天没动静、同公司开了更新的任务）
            self.assertFalse(self.push.task_open("TK1"))
            state.update(expired=False, exists=False)
            self.assertFalse(self.push.task_open("TK1"))
            self.assertFalse(self.push.task_open(""))

    def test_the_source_field_is_written_only_by_queue_and_the_task_only_by_queue_and_claim(self):
        """``ledger_book_from`` 只在 `push.queue` 写（别处绕过就会出现按日期记的账套被当作对话定的）；``ledger_task`` 只在
        `push.queue`（交单提交时）与 `push.claim_task`（交单前改到当前任务）写。"""
        def writes(field):
            found = []
            for path in (base.ROOT / "apps").rglob("*.py"):
                if "/tests/" in str(path) or path.name.startswith("test_"):
                    continue
                text = path.read_text(encoding="utf-8")
                for marker in (f'"{field}":', f"{field}=", f"'{field}':", f"{field} =", f'"{field}", ', f'["{field}"] ='):
                    start = 0
                    while (at := text.find(marker, start)) >= 0:
                        line = text[text.rfind("\n", 0, at) + 1:text.find("\n", at)]
                        if "set_value" in line or marker.endswith(":") or "=" in marker:
                            found.append((path.name, text[text.rfind("\ndef ", 0, at) + 5:].split("(", 1)[0]))
                        start = at + 1
            return sorted(set(found))
        self.assertEqual(writes("ledger_book_from"), [("push.py", "queue")])
        self.assertEqual(writes("ledger_task"), [("push.py", "claim_task"), ("push.py", "queue")])

class PrintedTotalTests(base.Base):
    """B3：对话里改票面合计只改数，不当场推（推送交回计划）；网页照旧当场重新写账。"""

    def setUp(self):
        super().setUp()
        _utils(self)
        fake.STATE.db.table("Purchase Document")["PUR-1"] = {
            "name": "PUR-1", "status": "submitted", "printed_total": 0, "ledger_state": E.HELD,
            "ledger_reason": E.PRINTED_TOTAL_MISSING, "ledger_job": None}
        self.sent = []
        from pearnly_erp_portal.express import printed, push
        self.printed = printed
        for target_, name, value in ((push, "send", lambda doctype, name, operator=None: self.sent.append(name)),
                                     (frappe.db, "commit", lambda: None), (frappe, "as_json", json.dumps),
                                     (frappe, "get_doc", lambda values, *a, **k: types.SimpleNamespace(
                                         insert=lambda **kw: None))):  # 版本记录、改动依据不在这里测
            patcher = mock.patch.object(target_, name, value, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_release_false_only_changes_the_number(self):
        out = self.printed.set_total("Purchase Document", "PUR-1", "107.00", basis="page 1", by="cc", release=False)
        row = fake.STATE.db.table("Purchase Document")["PUR-1"]
        self.assertEqual((out["released"], self.sent, row["printed_total"]), (False, [], 107.0))
        self.assertEqual((row["ledger_state"], row["ledger_reason"]), (E.HELD, E.PRINTED_TOTAL_MISSING))
        out = self.printed.set_total("Purchase Document", "PUR-1", "107.00", basis="page 1")
        self.assertEqual((out["released"], self.sent), (True, ["PUR-1"]))


if __name__ == "__main__":
    unittest.main()
