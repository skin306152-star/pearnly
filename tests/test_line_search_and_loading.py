"""LINE 选择超过 12 项改打字找（用户 2026-10-24；Cowork 上传前的存货科目组一步 11-06 随整批入账方式去掉），以及等结果时统一显示官方三个点。

Run with Frappe installed. No Site, Redis or network: database reads, LINE requests and saving are replaced.
"""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pearnly_core import line
from pearnly_erp_portal.integrations import line_flow

USER = "U" + "a" * 32
OTHER = "U" + "b" * 32


def setUpModule():
    # 选完公司先问账套（12-18，`express.book_choice`）：这组测试不涉及，这家今天不用问
    for stand_in in (patch.object(line_flow, "nowdate", return_value="2026-12-18"),
                     patch("pearnly_erp_portal.express.book_choice.question", return_value=None),
                     # 同期挂几本（12-19，认打的账套名、公司名后带写进的那本）：这组测试的公司同期只有一本
                     patch("pearnly_erp_portal.express.book_choice.same_period", return_value=None)):
        stand_in.start()
        unittest.addModuleCleanup(stand_in.stop)


class ErpFind(unittest.TestCase):
    ROWS = [
        ("CO-1", "บริษัท สยามพลาสติก จำกัด", ["CO-1", "สยามพลาสติก", "0105551000001"]),
        ("CO-2", "บริษัท สยามพลาสติก จำกัด (00001)", ["CO-2", "", "0105551000001"]),
        ("CO-3", "ห้างหุ้นส่วนจำกัด พลาสติกไทย", ["CO-3", "", "0105551000003"]),
        ("CO-4", "Siam Steel Co., Ltd.", ["CO-4", "SSC", "0105551000004"]),
    ]

    def find(self, text):
        with patch.object(line_flow, "_searchable", return_value=self.ROWS):
            return line_flow.find("company", {}, "u@example.com", text)

    def test_an_exact_code_selects_without_listing(self):
        self.assertEqual(self.find("CO-3"), ("CO-3", []))
        self.assertEqual(self.find("ssc"), ("CO-4", []))
        self.assertEqual(self.find("0105551000004"), ("CO-4", []))

    def test_a_tax_number_shared_by_branches_lists_the_branches(self):
        self.assertEqual(self.find("0105551000001"), (None, [self.ROWS[0][:2], self.ROWS[1][:2]]))

    def test_a_name_matches_by_contained_words_with_closest_first(self):
        exact, hits = self.find("พลาสติก")
        self.assertIsNone(exact)
        self.assertEqual([key for key, _label in hits], ["CO-3", "CO-1", "CO-2"])
        self.assertEqual([key for key, _label in self.find("siam steel")[1]], ["CO-4"])
        self.assertEqual(self.find("ไม่มีชื่อนี้"), (None, []))

    def test_the_full_registered_name_finds_the_company(self):
        """12-26 D-117：打公司全名（「บริษัท … จำกัด」带空格）原来一家都找不到。"""
        for text, wanted in (("บริษัท สยามพลาสติก จำกัด", ["CO-1", "CO-2"]), ("บริษัท สยามพลาสติก", ["CO-1", "CO-2"]),
                             ("สยามพลาสติก จำกัด", ["CO-1", "CO-2"]), ("ห้างหุ้นส่วนจำกัด พลาสติกไทย", ["CO-3"]),
                             ("Siam Steel Co., Ltd.", ["CO-4"]), ("siam steel co.,ltd.", ["CO-4"]),
                             ("บริษัทสยามพลาสติก จำกัด", ["CO-1", "CO-2"])):
            exact, hits = self.find(text)
            self.assertIsNone(exact, text)
            self.assertEqual([key for key, _label in hits], wanted, text)

    def test_a_public_company_is_found_however_its_type_is_spaced(self):
        rows = [("CO-5", "บริษัท ซีพี ออลล์ จำกัด (มหาชน)", ["CO-5"]), ("CO-6", "บริษัท ซีพี ออลล์ จำกัด", ["CO-6"])]
        for text in ("บริษัท ซีพี ออลล์ จำกัด (มหาชน)", "บริษัท ซีพี ออลล์ จำกัด(มหาชน)", "บริษัท ซีพี ออลล์ (มหาชน)"):
            self.assertEqual(line_flow.match(rows, text), (None, [rows[0][:2]]), text)

    def test_another_company_type_with_the_same_name_is_not_taken(self):
        # 类型不同的是另一家：一个类型对的都没有时列出来由人点，不直接选上（`certain`）
        for text, listed in (("บริษัท พลาสติกไทย จำกัด", ["CO-3"]), ("ห้างหุ้นส่วนจำกัด สยามพลาสติก", ["CO-1", "CO-2"])):
            self.assertEqual([key for key, _label in self.find(text)[1]], listed)
            self.assertFalse(line_flow.certain(self.ROWS, text), text)
        self.assertEqual(self.find("บริษัท ไม่มีชื่อนี้ จำกัด"), (None, []))

    def test_only_a_company_type_lists_the_companies_of_that_type(self):
        self.assertEqual([key for key, _label in self.find("บริษัท")[1]], ["CO-1", "CO-2"])

    def test_only_a_plain_single_match_is_taken_for_the_user(self):
        for text, taken in (("siam steel", True), ("Siam Stel", False), ("พลาสติกไทย", True), ("พล่าสติกไทย", False), ("พลาสติก", False),
                            ("ไม่มีชื่อนี้", False), ("3", False)):
            self.assertIs(line_flow.certain(self.ROWS, text), taken, text)
        self.assertEqual([key for key, _label in self.find("Siam Stel")[1]], ["CO-4"])   # 错一个字的照样列出来

    def test_a_partial_code_never_selects(self):
        self.assertEqual(self.find("CO-")[0], None)


class ErpFindByLedgerAndTaxNumber(unittest.TestCase):
    """11-15 真机：LINE 收款选公司按税号「没有找到」、泰文名的公司要打泰文。采购 / 销售 / 收款选公司同一份（`line_flow.match`）：
    税号、账套目录名整串相同直接选上；税号、目录名的一部分也找得到，名称命中的排在只靠编号命中的前面。"""
    ROWS = [
        ("CO-7", "บริษัท เดโม่ ทู จำกัด", ["CO-7", "", "0105599210021", "DEMO02", "book-demo02"]),
        ("CO-8", "บริษัท เดโม่ วัน จำกัด", ["CO-8", "", "0105599210013", "DEMO01", "book-demo01"]),
        ("CO-9", "Demo Trading", ["CO-9", "", "0105599210099"]),
    ]

    def test_the_full_tax_number_or_ledger_folder_selects_the_company(self):
        self.assertEqual(line_flow.match(self.ROWS, "0105599210021"), ("CO-7", []))
        self.assertEqual(line_flow.match(self.ROWS, "demo02"), ("CO-7", []))
        self.assertEqual(line_flow.match(self.ROWS, " DEMO01 "), ("CO-8", []))

    def test_part_of_the_tax_number_or_folder_lists_the_matches_with_code_hits_first(self):
        self.assertEqual([key for key, _label in line_flow.match(self.ROWS, "9921002")[1]], ["CO-7"])
        self.assertEqual([key for key, _label in line_flow.match(self.ROWS, "demo")[1]], ["CO-7", "CO-8", "CO-9"])   # 编号开头的在名称开头的前面

    def test_company_rows_carry_the_tax_number_and_the_ledger_folders(self):
        from pearnly_core.cc_desktop import books

        company = SimpleNamespace(name="CO-7", company_name="บริษัท เดโม่ ทู จำกัด", short_name="", tax_id="0105599210021",
                                  branch="00000")
        found = [{"key": "k-2569", "path": "C:\\ACCOUNT\\70EXP\\DEMO02"}, {"key": "k-2568", "path": "C:/ACCOUNT/69EXP/DEMO02/"}]
        with patch.object(line_flow.frappe, "get_all", return_value=[company]), \
                patch.object(books, "for_company", return_value=found):
            rows = line_flow.company_rows(["CO-7"])
        self.assertEqual(rows, [("CO-7", "บริษัท เดโม่ ทู จำกัด", ["CO-7", "0105599210021", "DEMO02", "k-2569", "k-2568"], ["00000"])])


class CollectionCompanyTyped(unittest.TestCase):
    """收款选公司打字走同一份匹配：按税号直接选上那家。"""

    def test_a_tax_number_picks_the_company(self):
        from pearnly_erp_portal.integrations import line_collection

        payload = {"step": "company", "companies": {"CO-7": "บริษัท เดโม่ ทู จำกัด", "CO-8": "บริษัท เดโม่ วัน จำกัด"}}
        with patch.object(line_flow, "company_rows", return_value=ErpFindByLedgerAndTaxNumber.ROWS[:2]), \
                patch.object(line_collection, "_pick_company") as picked:
            line_collection._type_company(USER, payload, "0105599210021", "token")
        # 打字选中的下一问第一行是选中的那家（11-15 真机：按税号选中后不回显）
        picked.assert_called_once_with(USER, payload, "CO-7", "token", note="บริษัท เดโม่ ทู จำกัด")

    def test_purchase_typed_tax_number_echoes_the_company_in_the_next_question(self):
        payload = {"direction": "purchase", "entry": "upload"}
        with patch.object(line_flow, "choices", return_value=payload), \
                patch.object(line_flow, "_pending", return_value="company"), \
                patch.object(line_flow, "_searchable", return_value=ErpFindByLedgerAndTaxNumber.ROWS), \
                patch.object(line_flow, "_next") as asked:
            self.assertTrue(line_flow.search("Uline", USER, "0105599210021", "token"))
        self.assertEqual(payload["company"], "CO-7")
        asked.assert_called_once_with("Uline", USER, payload, "token", note="บริษัท เดโม่ ทู จำกัด")


class ErpChoiceTiers(unittest.TestCase):
    """用户 10-24：≤12 个直接列按钮、不出关键字提示；>12 个先打关键字；找到 ≤12 列序号，>12 请多打几个字，0 说没找到再问；
    编号整串直接选上；当前公司 / 上次用的一开始就给按钮。"""

    def setUp(self):
        self.asked = []
        self.enterContext(patch.object(line_flow, "_ask", side_effect=lambda token, text, items, payload: self.asked.append((text, items))))
        self.enterContext(patch.object(line_flow, "_save"))
        self.enterContext(patch.object(line_flow, "_", side_effect=lambda text: text))

    def companies(self, count):
        return [(f"CO-{index}", f"Company {index}") for index in range(1, count + 1)]

    def test_up_to_twelve_companies_are_buttons_without_a_word_prompt(self):
        payload = {"direction": "purchase", "entry": "upload"}
        with patch.object(line_flow, "_pending", return_value="company"), \
                patch.object(line_flow, "_options", return_value=self.companies(12)), \
                patch.object(line_flow, "_ask_search") as search:
            line_flow._next(USER, "u@example.com", payload, "r")
        search.assert_not_called()
        text, items = self.asked[-1]
        self.assertEqual(len(items), 12)
        self.assertNotIn("Type a word", text)

    def test_more_than_twelve_companies_ask_for_a_word(self):
        payload = {"direction": "purchase", "entry": "upload"}
        with patch.object(line_flow, "_pending", return_value="company"), \
                patch.object(line_flow, "_options", return_value=self.companies(13)), \
                patch.object(line_flow, "_ask_search") as search:
            line_flow._next(USER, "u@example.com", payload, "r")
        search.assert_called_once()

    def run_search(self, found, exact=None):
        payload = {"direction": "purchase", "entry": "upload"}
        with patch.object(line_flow, "choices", return_value=payload), \
                patch.object(line_flow, "_pending", return_value="company"), \
                patch.object(line_flow, "_searchable", return_value=[(exact, "Company 7", [exact])] if exact else []), \
                patch.object(line_flow, "match", return_value=(exact, found)), \
                patch.object(line_flow, "_next") as again:
            self.assertTrue(line_flow.search(USER, "u@example.com", "Company", "r"))
        return payload, again

    def test_typed_matches_up_to_twelve_are_listed_more_ask_for_more_letters(self):
        self.run_search(self.companies(12))
        text, items = self.asked[-1]
        self.assertEqual(len(items), 12)
        self.assertTrue(text.startswith("Found 12."))
        payload, _again = self.run_search(self.companies(13))  # 先列前 12 个可点，末行再请多打几个字（NLT 12-03 #11）
        text, items = self.asked[-1]
        self.assertEqual((len(items), text.splitlines()[0], text.splitlines()[-1]),
                         (12, "Found 13. Tap the number to choose:", "Too many matches; type a few more letters to narrow it down"))
        self.assertEqual(len(payload["offered"]["company"]), 12)

    def test_no_match_asks_again_and_an_exact_code_is_taken(self):
        _payload, again = self.run_search([])
        self.assertEqual(again.call_args.kwargs["note"], "No match for “Company”")
        payload, again = self.run_search([], exact="CO-7")
        self.assertEqual(payload["company"], "CO-7")
        self.assertEqual(again.call_args.kwargs["note"], "Company 7")  # 打字直接命中：下一问先回显选中的那家（11-15）

    def test_a_word_matching_one_choice_takes_it_and_names_it(self):
        """用户 12-22：结果唯一不再列「找到 1 个」让人点（公司、账套、供应商 / 客户同一处）。"""
        rows = [("CO-1", "Alpha", ["T1"]), ("CO-2", "Beta", ["T2"])]
        payload = {"direction": "purchase", "entry": "upload"}
        with patch.object(line_flow, "choices", return_value=payload), \
                patch.object(line_flow, "_pending", return_value="company"), \
                patch.object(line_flow, "_searchable", return_value=rows), \
                patch.object(line_flow, "_named_book"), \
                patch.object(line_flow, "with_book", side_effect=lambda label, *_rest: label), \
                patch.object(line_flow, "_next") as again:
            self.assertTrue(line_flow.search(USER, "u@example.com", "bet", "r"))
        self.assertEqual((payload["company"], again.call_args.kwargs["note"]), ("CO-2", "Beta"))

    def test_the_party_word_prompt_only_when_not_all_parties_are_buttons(self):
        payload = {"direction": "purchase", "entry": "upload", "company": "CO-1"}
        options = [("doc", "From the document"), ("fallback", "General supplier"), ("SUP-1", "One"), ("SUP-2", "Two")]
        for more, expected in ((False, False), (True, True)):
            with patch.object(line_flow, "_pending", return_value="party"), \
                    patch.object(line_flow, "_options", return_value=options), \
                    patch.object(line_flow, "_more_parties", return_value=more):
                line_flow._next(USER, "u@example.com", payload, "r")
            self.assertEqual("Type the supplier name, code, tax ID or phone to find it" in self.asked[-1][0], expected)


class ErpNoMatch(unittest.TestCase):
    def test_no_match_asks_the_step_again_with_its_own_buttons(self):
        # 验收 10-24：没找到后只剩「取消」，最近用过的供应商按钮没了；改为照这一步原来的问法与按钮再问
        payload = {"direction": "purchase", "entry": "upload", "company": "CO-1"}
        with patch.object(line_flow, "choices", return_value=payload), \
                patch.object(line_flow, "_pending", return_value="party"), \
                patch.object(line_flow, "_options", return_value=[]), \
                patch.object(line_flow, "_searchable", return_value=[]), \
                patch.object(line_flow, "_", side_effect=lambda text: text), \
                patch.object(line_flow, "_next") as again:
            # 「13」没有对应的序号（此刻没列选项），照旧当关键字找
            self.assertTrue(line_flow.search(USER, "u@example.com", "13", "r"))
        again.assert_called_once_with(USER, "u@example.com", payload, "r", note="No match for “13”")


class ErpLastWarehouse(unittest.TestCase):
    """验收问题 20：表名写成 "ERP Line Intake"（实际 "ERP LINE Intake"），选「库存商品」后 LINE 没有回复。
    11-06 起 LINE 识别预填仓走 `line_items._prefill` → `warehouses.prefill_for`（按这张票的公司）：这条路读写收单记录
    都要用注册名，预填按这张票自己的公司取。"""

    def test_the_line_path_reads_the_intake_by_its_registered_name_and_prefills_for_its_company(self):
        import json
        from pathlib import Path

        from pearnly_erp_portal.integrations import intake, line_items
        from pearnly_erp_portal.inventory import warehouses

        doctype = Path(intake.__file__).resolve().parents[1] / "pearnly_erp_portal/doctype/erp_line_intake/erp_line_intake.json"
        self.assertEqual(json.loads(doctype.read_text(encoding="utf-8"))["name"], intake.DOCTYPE)
        with patch.object(line_items.frappe, "get_doc", return_value="DOC") as read, \
                patch.object(line_items.frappe, "db", SimpleNamespace(set_value=Mock())) as db:
            self.assertEqual(line_items._doc("LI-1"), "DOC")
            line_items._save_choices("LI-1", {"lines": []})
        self.assertEqual(read.call_args.args, (intake.DOCTYPE, "LI-1"))
        self.assertEqual(db.set_value.call_args.args[:3], (intake.DOCTYPE, "LI-1", "line_choices"))
        card = SimpleNamespace(direction="purchase", company="CO-1", sent_by="u@example.com")
        with patch.object(warehouses, "prefill_for", return_value={"warehouse": "WH-1", "reason": "sole"}) as prefill:
            self.assertEqual(line_items._prefill(card), "WH-1")
        prefill.assert_called_once_with("purchase", "CO-1")


class WaitingBubble(unittest.TestCase):
    """官方三个点：处理超过 `FEEDBACK_DELAY` 才发，回复一定排在它后面；立即能回的不发。"""

    def setUp(self):
        self.calls, self.lock = [], threading.Lock()

        def post(url, **kwargs):
            if url.endswith("/chat/loading/start"):
                time.sleep(0.2)  # LINE 来回
            with self.lock:
                self.calls.append(url.rsplit("/", 2)[-2] + "/" + url.rsplit("/", 1)[-1])
            return Mock(status_code=200, text="", headers={})

        self.enterContext(patch.object(line.requests, "post", side_effect=post))
        self.enterContext(patch.object(line, "can_send", return_value=True))
        self.enterContext(patch.object(line, "mirroring", return_value=False))
        self.enterContext(patch.object(line, "_headers", return_value={}))
        self.enterContext(patch.object(line, "_count"))
        self.enterContext(patch.object(line, "FEEDBACK_DELAY", 0.1))

    def run_event(self, handler, kind="message", source_type="user"):
        event = {"type": kind, "source": {"type": source_type, "userId": USER}, "replyToken": "r"}
        with patch.object(line.frappe, "get_hooks", return_value=["h"]), \
                patch.object(line.frappe, "get_attr", return_value=handler):
            return line._dispatch_with_feedback(event)

    def test_an_instant_reply_shows_no_bubble(self):
        self.assertTrue(self.run_event(lambda event: line.reply("r", [{"type": "text", "text": "ok"}])))
        self.assertEqual(self.calls, ["message/reply"])

    def test_a_button_answered_at_once_shows_no_bubble_either(self):
        # 12-16：按钮也走计时，不一到就发（一到就发时秒回的菜单要多等三个点那一个来回）
        self.assertTrue(self.run_event(lambda event: line.reply("r", [{"type": "text", "text": "ok"}]), kind="postback"))
        self.assertEqual(self.calls, ["message/reply"])

    def test_a_slow_reply_comes_after_the_bubble(self):
        def slow(event):
            time.sleep(0.15)  # 计时已到、三个点请求还在路上
            return line.reply("r", [{"type": "text", "text": "ok"}])

        self.assertTrue(self.run_event(slow))
        self.assertEqual(self.calls, ["loading/start", "message/reply"])

    def test_pushing_to_someone_else_does_not_cancel_the_bubble(self):
        def notify_other(event):
            line.push(OTHER, [{"type": "text", "text": "fyi"}], allow="dms-booking-receipt")  # 登记的推送例外才真推（12-18）
            time.sleep(0.4)
            return True

        self.run_event(notify_other)
        self.assertEqual(self.calls, ["message/push", "loading/start"])

    def test_groups_and_follow_events_get_no_bubble(self):
        self.run_event(lambda event: time.sleep(0.3) or True, source_type="group")
        self.run_event(lambda event: time.sleep(0.3) or True, kind="follow")
        self.assertEqual(self.calls, [])
        self.assertIsNone(line.frappe.local.pearnly_line_feedback)


if __name__ == "__main__":
    unittest.main()
