"""Cowork LINE「发单据进 ERP」（用户 2026-09-26：照 ERP 新做法）：快捷回复逐步选、只认当前一步、收单进网页同一条链。"""
import contextlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "apps" / "pearnly_cowork"))
sys.path.insert(0, str(root / "apps" / "pearnly_core"))

from pearnly_cowork.line import flow, handlers, intake  # noqa: E402
MRERP = {"name": "CON-M", "adapter": "mrerp", "enabled": 1}
EXPRESS = {"name": "CON-X", "adapter": "express", "enabled": 1}
# MR.ERP 一家公司两个年度；Express 两个年度文件夹里三份（其中一份写不进）。
MRERP_BOOKS = [{"source_id": "15:1", "label": "2567", "attributes": {"company": "A", "company_name": "Alpha"}},
               {"source_id": "16:1", "label": "2568", "attributes": {"company": "A", "company_name": "Alpha"}}]
EXPRESS_BOOKS = [
    {"source_id": r"s:\2568\exp68\68acme", "label": "68ACME AUDITED",
     "attributes": {"root_label": "68EXP", "row": 1, "company": "Acme", "writable": True}},
    {"source_id": r"s:\2569\exp69\69acme", "label": "69ACME DATA",
     "attributes": {"root_label": "69EXP", "row": 1, "company": "Acme", "writable": True}},
    {"source_id": r"s:\2569\exp69\69old", "label": "69ACME OLD",
     "attributes": {"root_label": "69EXP", "row": 2, "company": "Acme", "writable": False}},
]


class _Media:
    """LINE 下载服务器的回复替身：流式给 `size` 个字节；`declared` 为假时不带 Content-Length（逐块累加时才发现超了）。"""

    def __init__(self, size, declared=True):
        self.size, self.status_code = size, 200
        self.headers = {"Content-Length": str(size)} if declared else {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk):
        block, left = b"\0" * chunk, self.size
        while left > 0:
            yield block[:min(chunk, left)]
            left -= chunk


class LineFlowTest(unittest.TestCase):
    def setUp(self):
        self.session, self.replies = {}, []
        store = self.session

        def set_session(user, state, payload, ttl_minutes=None):
            store[user] = {"state": state, "payload": payload}

        patches = [
            mock.patch.object(flow, "_", side_effect=lambda text, *a, **k: text),
            mock.patch.object(flow.line_session, "serialized", lambda user, **kwargs: contextlib.nullcontext()),
            mock.patch.object(flow.line_session, "get_session", side_effect=lambda user: store.get(user)),
            mock.patch.object(flow.line_session, "set_session", side_effect=set_session),
            mock.patch.object(flow.line_session, "clear_session", side_effect=lambda user: store.pop(user, None)),
            mock.patch.object(flow.line, "reply", side_effect=lambda token, messages: self.replies.append(messages[0])),
            mock.patch.object(flow, "_connections", return_value={"mrerp": MRERP}),
            mock.patch("pearnly_cowork.connections.service.targets", side_effect=lambda name: {
                "account_sets": EXPRESS_BOOKS if name == "CON-X" else self.books}),
            mock.patch.object(flow, "_last_used", side_effect=lambda payload, rows: self.last_used),
        ]
        refresh = mock.patch("pearnly_cowork.connections.service.request_refresh")
        self.refresh = refresh.start()
        self.addCleanup(refresh.stop)
        # 选定账套后请电脑读这份账套：同一时刻只排一个、不打断正在读的（`ensure_account_masters`）
        read = mock.patch("pearnly_cowork.connections.service.ensure_account_masters")
        self.read = read.start()
        self.addCleanup(read.stop)
        # 存货科目组：默认小助手还没读过这份账套（不问）；各测试按需改。
        self.stock_view = {"known": False, "groups": [], "chosen": None}
        stock = mock.patch("pearnly_cowork.connections.service.stock_acc_group",
                           side_effect=lambda name, key: self.stock_view)
        choose = mock.patch("pearnly_cowork.connections.service.choose_stock_acc_group")
        stock.start()
        self.choose = choose.start()
        self.addCleanup(stock.stop)
        self.addCleanup(choose.stop)
        # 按批预选部门（12-15，`connections.batch_fields`）：默认这份账套没有部门主档（不出这一步，同以前）；各测试按需改
        from pearnly_cowork.connections import batch_fields

        self.batch_fields = batch_fields
        self.department_view = batch_fields.judge(None, None, "purchase")
        self.skip = False
        patches += [mock.patch.object(batch_fields, "view", side_effect=lambda *a, **k: self.department_view),
                    mock.patch.object(batch_fields, "skip_on_line", side_effect=lambda *a, **k: self.skip)]
        self.books, self.last_used = MRERP_BOOKS, ""
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def last(self):
        return self.replies[-1]

    def labels(self):
        return [item["action"]["label"] for item in self.last()["quickReply"]["items"]]

    def tap(self, label):
        items = self.last()["quickReply"]["items"]
        data = next(item["action"]["data"] for item in items if item["action"]["label"] == label[:20])
        flow.answer("U1", data, "tok")

    def test_target_lists_ready_ones_and_says_why_others_are_not(self):
        flow.start("U1", "tok")
        self.assertEqual(self.labels(), ["MR.ERP", "intake.target.recognizeOnly"[:20], "Cancel"])
        self.assertIn("• company.connect.expressLocal: connect.state.notConnected", self.last()["text"])

    def search(self, text):
        return flow.search("U1", text, "tok")

    def test_mrerp_sales_picks_one_of_a_few_account_sets_by_number(self):
        """用户 10-24：账套不超过 12 份直接列出来按序号点，不出关键字提示。"""
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.assertEqual(self.last()["text"].splitlines(), ["Choose the account set", "1. A · Alpha · 2567", "2. A · Alpha · 2568"])
        self.assertEqual(self.labels(), ["1", "2", "Cancel"])
        self.tap("2")
        self.assertTrue(self.last()["text"].startswith("Purchase or sales?"))
        self.tap("intake.dir.sales")
        self.tap("Credit")
        payload = flow.choices("U1")
        self.assertTrue(flow.ready(payload))
        self.assertEqual((payload["connection"], payload["account_set_key"], payload["direction"], payload["payment"]),
                         ("CON-M", "16:1", "sales", "credit"))
        self.assertIn("MR.ERP · A · Alpha · 2568 · intake.dir.sales · Credit", self.last()["text"])

    def express_books(self, rows):
        """目标换成 Express、目录是 ``rows``，走到选账套那一步。"""
        for patch in (mock.patch.object(flow, "_connections", return_value={"express": EXPRESS}),
                      mock.patch.object(flow, "_state", return_value=(True, "")),
                      mock.patch("pearnly_cowork.connections.service.targets", side_effect=lambda name: {"account_sets": rows})):
            patch.start()
            self.addCleanup(patch.stop)
        flow.start("U1", "tok")
        self.tap("company.connect.expressLocal")

    LEFT = {"source_id": r"c:\69exp\test", "label": "Test Co", "left_over": True,
            "attributes": {"root_label": "69EXP", "company": "Test Co", "tax_id": "0105536082808", "writable": True}}

    def test_the_only_express_book_left_is_listed_with_its_place_when_the_company_uses_another_one(self):
        """D-222：连接上只剩一本、这家用的是另一本（``left_over``）：列出来带位置请人点，不直接选上；没有这个标记的照旧直接选上。"""
        self.express_books([self.LEFT])
        self.assertIn(r"1. 69EXP · Test Co · c:\69exp\test", self.last()["text"])
        self.assertNotIn("account_set_key", flow.choices("U1"))
        self.tap("1")
        self.assertEqual(flow.choices("U1")["account_set_key"], self.LEFT["source_id"])
        self.express_books([{key: value for key, value in self.LEFT.items() if key != "left_over"}])
        self.assertEqual(flow.choices("U1")["account_set_key"], self.LEFT["source_id"])
        self.assertTrue(self.last()["text"].startswith("Purchase or sales?"))

    def test_typing_the_tax_id_does_not_take_the_book_left_when_the_company_uses_another_one(self):
        """D-222 真机（12-31）：连接上还有别家的账套，打税号只对上剩下的那本：以前直接选上，单写进了另一本。"""
        for typed in ("0105536082808", "test"):
            with self.subTest(typed=typed):
                self.express_books([*EXPRESS_BOOKS, self.LEFT])
                self.assertTrue(self.search(typed))
                self.assertNotIn("account_set_key", flow.choices("U1"))
                self.assertIn(r"1. 69EXP · Test Co · c:\69exp\test", self.last()["text"])
        self.tap("1")
        payload = flow.choices("U1")
        self.assertEqual((payload["account_set_key"], payload["account_label"]), (self.LEFT["source_id"], r"69EXP · Test Co · c:\69exp\test"))

    def test_typing_the_tax_id_still_takes_the_only_match_without_asking(self):
        self.express_books([*EXPRESS_BOOKS, {key: value for key, value in self.LEFT.items() if key != "left_over"}])
        self.assertTrue(self.search("0105536082808"))
        self.assertEqual(flow.choices("U1")["account_set_key"], self.LEFT["source_id"])

    def test_no_match_asks_again_and_words_outside_the_step_are_not_taken(self):
        self.assertFalse(self.search("2568"))  # 还没开始选
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.assertTrue(self.search("zzz"))
        self.assertIn("No account set matches", self.last()["text"])
        self.assertNotIn("account_set_key", flow.choices("U1"))

    def many_books(self, count=13):
        return [{"source_id": f"{index}:1", "label": f"25{index:02d}", "attributes": {"company": "A", "company_name": "Alpha"}}
                for index in range(1, count + 1)]

    def test_more_than_twelve_account_sets_ask_for_a_word_with_last_used_as_a_button(self):
        """超过 12 份：先请用户打名称关键字（不提编号），上次用的一开始就给按钮。"""
        self.books, self.last_used = self.many_books(), "3:1"
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.assertEqual(self.last()["text"].splitlines()[:2],  # 超过 12 份也有第一行「选择账套」（12-18）
                         ["Choose the account set", "Type the company name, tax ID or account set to find it"])
        self.assertIn("Last used: A · Alpha · 2503", self.last()["text"])
        self.assertEqual(self.labels(), ["Last used", "Cancel"])
        self.tap("Last used")
        self.assertEqual(flow.choices("U1")["account_set_key"], "3:1")

    def test_typed_matches_are_listed_up_to_twelve_more_ask_for_more_letters_none_asks_again(self):
        self.books = self.many_books()
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.assertTrue(self.search("Alpha"))   # 13 份都匹配：先列前 12 份可点，末行再请多打几个字（NLT 12-03 #11）
        self.assertEqual(self.last()["text"].splitlines()[-1], "Too many matches; type a few more letters to narrow it down")
        self.assertEqual(self.labels(), [str(index) for index in range(1, 13)] + ["Cancel"])
        self.assertTrue(self.search("251"))   # 2510–2513 → 4 份，列序号
        self.assertEqual(self.labels(), ["1", "2", "3", "4", "Cancel"])
        self.assertTrue(self.search("zzz"))
        self.assertIn("No account set matches", self.last()["text"])
        self.assertEqual(self.last()["text"].splitlines()[1:3],
                         ["Choose the account set", "Type the company name, tax ID or account set to find it"])

    def test_a_word_matching_one_account_set_takes_it_and_names_it_on_the_next_question(self):
        """用户 12-22：结果唯一不再列只有一项的单子让人点；选上的是哪份写在下一问的第一行。"""
        self.books = self.many_books()
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.assertTrue(self.search("2507"))
        self.assertEqual(self.last()["text"].splitlines()[:2], ["A · Alpha · 2507", "Purchase or sales?"])
        self.assertEqual(flow.choices("U1")["account_set_key"], "7:1")

    def test_a_single_account_set_is_taken_without_asking(self):
        self.books = MRERP_BOOKS[:1]
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.assertTrue(self.last()["text"].startswith("Purchase or sales?"))
        self.assertEqual(flow.choices("U1")["account_set_key"], "15:1")

    def test_express_search_hides_unwritable_books_then_goes_straight_to_upload(self):
        """11-06 按行选物料：Express 上传前不再问整批服务 / 存货（也就没有存货科目组一步），识别后按行追问（`line.items`）。"""
        with mock.patch.object(flow, "_connections", return_value={"express": EXPRESS}), \
                mock.patch.object(flow, "_state", return_value=(True, "")):
            flow.start("U1", "tok")
            self.tap("company.connect.expressLocal")  # 本地 Express（12-16）
            self.search("acme")
            self.assertEqual(self.last()["text"].splitlines()[1:],
                             ["1. 69EXP · 69ACME DATA（Acme）", "2. 68EXP · 68ACME AUDITED（Acme）"])
            self.tap("2")
            self.tap("intake.dir.purchase")
            payload = flow.choices("U1")
        self.assertTrue(flow.ready(payload))
        self.assertTrue(self.last()["text"].endswith("the text the right way up and the whole page in frame."))
        self.assertEqual((payload["connection"], payload["account_set_key"], payload.get("posting_kind")),
                         ("CON-X", r"s:\2568\exp68\68acme", None))
        # 选定 Express 账套就让助手读这份账套的主档（推送前的库存检查用）；MR.ERP 不需要。
        self.assertEqual(self.read.call_args.args, ("CON-X", r"s:\2568\exp68\68acme"))
        self.refresh.assert_not_called()
        self.choose.assert_not_called()

    def _express_to_direction(self):
        flow.start("U1", "tok")
        self.tap("company.connect.expressLocal")  # 本地 Express（12-16 改名，ELC）
        self.search("acme")
        self.tap("2")
        self.tap("intake.dir.sales")

    def test_express_asks_the_department_after_the_direction_with_the_preselect_first(self):
        """12-15：Express 账套有部门主档 → 进项 / 销项后问部门，推荐（按历史预填）排第一、「不记部门」其次；选了之后汇总带部门，
        这组选择发几张都按它。"""
        self.department_view = self.batch_fields.judge(
            [{"code": "MIN", "name": "มิน"}, {"code": "SUTI", "name": "สุธี"}], {"IV": {"SUTI": 96, "": 4}}, "sales")
        with mock.patch.object(flow, "_connections", return_value={"express": EXPRESS}), \
                mock.patch.object(flow, "_state", return_value=(True, "")):
            self._express_to_direction()
            self.assertEqual(self.last()["text"].splitlines()[0], "Choose the department")
            self.assertEqual(self.labels()[:3], ["SUTI สุธี", "cowork.department.none"[:20], "MIN มิน"])  # 按钮标签 20 字（替身不翻译、显示词条键）
            self.tap("SUTI สุธี")
            payload = flow.choices("U1")
        self.assertTrue(flow.ready(payload))
        self.assertEqual((payload["department"], payload["department_label"]), ("SUTI", "SUTI สุธี"))
        self.assertIn("cowork.choice.department: SUTI สุธี", self.last()["text"])

    def test_a_book_without_departments_never_asks_and_records_none(self):
        """用户 12-18：账套一个部门都没有，LINE 不出部门这一步、不摆「不记部门」，票上不记部门（写入自动不记）。"""
        for departments in (None, []):
            self.department_view = self.batch_fields.judge(departments, None, "sales")
            with mock.patch.object(flow, "_connections", return_value={"express": EXPRESS}), \
                    mock.patch.object(flow, "_state", return_value=(True, "")):
                self._express_to_direction()
                payload = flow.choices("U1")
            self.assertTrue(flow.ready(payload))
            self.assertNotEqual(self.last()["text"].splitlines()[0], "Choose the department")
            buttons = [item["action"]["label"] for item in (self.last().get("quickReply") or {}).get("items") or ()]
            self.assertNotIn("cowork.department.none"[:20], buttons)
            self.assertFalse(payload.get("department"))

    def test_express_skips_the_step_for_a_book_that_basically_never_fills_it(self):
        """用户 12-15：基本不填部门的账套 LINE 不出这一步、按「不记部门」录，汇总写明（跳不跳过由 `batch_fields.skip_on_line` 定）。"""
        self.department_view = self.batch_fields.judge([{"code": "MIN", "name": ""}], {"IV": {"": 100}}, "sales")
        self.skip = True
        with mock.patch.object(flow, "_connections", return_value={"express": EXPRESS}), \
                mock.patch.object(flow, "_state", return_value=(True, "")):
            self._express_to_direction()
            payload = flow.choices("U1")
        self.assertTrue(flow.ready(payload))
        self.assertEqual(payload["department"], self.batch_fields.NONE)
        self.assertIn("cowork.choice.department: cowork.department.none", self.last()["text"])

    def test_more_than_twelve_departments_are_found_by_typing(self):
        self.department_view = self.batch_fields.judge(
            [{"code": f"D{n:02d}", "name": f"แผนก{n}"} for n in range(13)], None, "sales")
        with mock.patch.object(flow, "_connections", return_value={"express": EXPRESS}), \
                mock.patch.object(flow, "_state", return_value=(True, "")):
            self._express_to_direction()
            self.assertIn("Type the department name or code to find it", self.last()["text"])
            self.assertEqual(self.labels(), ["cowork.department.none"[:20], "Cancel"])
            self.search("D1")
            self.assertIn("3. D12 แผนก12", self.last()["text"])
            # 抬头是「找到 N 个部门」，不是账套搜索那一条（12-17 真机：写成「找到 9 个账套」）
            self.assertEqual(self.last()["text"].splitlines()[0], "Found 3 departments. Tap the number to choose:")
            self.search("D12")  # 只对上一个：直接选上（12-22），汇总里写着是哪个
            self.assertIn("D12 แผนก12", self.last()["text"])
            payload = flow.choices("U1")
        self.assertEqual(payload["department"], "D12")
        self.assertTrue(flow.ready(payload))

    def test_mrerp_choice_does_not_ask_for_an_account_read(self):
        self.books = MRERP_BOOKS[:1]
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.refresh.assert_not_called()
        self.read.assert_not_called()

    def test_mrerp_purchase_asks_cash_or_credit(self):
        # 11-14 起 MR.ERP 现购照写：进项与销项一样问现金 / 赊账
        self.books = MRERP_BOOKS[:1]
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.tap("intake.dir.purchase")
        self.assertNotIn("payment", flow.choices("U1"))
        self.tap("Cash")
        self.assertEqual(flow.choices("U1")["payment"], "cash")
        self.assertTrue(flow.ready(flow.choices("U1")))

    def test_recognize_only_asks_direction_only(self):
        flow.start("U1", "tok")
        self.tap("intake.target.recognizeOnly")
        self.tap("intake.dir.purchase")
        payload = flow.choices("U1")
        self.assertTrue(flow.ready(payload))
        self.assertNotIn("connection", payload)

    def test_old_button_is_rejected(self):
        flow.start("U1", "tok")
        stale = self.last()["quickReply"]["items"][0]["action"]["data"]
        self.tap("MR.ERP")
        question = self.last()
        for data in (stale, "a=cowork&s=year&v=9", "a=cowork&s=cancel"):
            before = flow.choices("U1")
            flow.answer("U1", data, "tok")
            self.assertEqual(self.replies[-2]["text"], "This option is no longer current")
            self.assertEqual(self.last(), question)              # 接着把当前这一步原样再问一次，按钮照样能点
            self.assertEqual(flow.choices("U1"), before)
        self.tap("2")
        self.assertEqual(flow.choices("U1")["account_set_key"], "16:1")

    def test_a_number_from_an_earlier_search_does_not_choose_another_account_set(self):
        """D-42：换了搜索词，点上一组结果的序号原来会选成新一组里的那本，整批票进错账套。选中的、打的序号都只认此刻这一组。"""
        self.books = self.many_books(25)
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        self.search("251")                       # 2510–2519
        old = self.last()["quickReply"]["items"]
        self.search("252")                       # 2520–2525
        question = self.last()
        for button in old:                       # 含【取消】
            flow.answer("U1", button["action"]["data"], "tok")
            self.assertEqual(self.replies[-2]["text"], "This option is no longer current")
            self.assertEqual(self.last(), question)
            self.assertNotIn("account_set_key", flow.choices("U1"))
        flow.ask_again("U1", "tok")              # 打「เมนู」后重问：还是这一组，按钮对得上
        self.assertEqual(self.last(), question)
        self.search("2")                         # 打序号：此刻这一组的第 2 份
        chosen = flow.choices("U1")
        self.assertIn(chosen["account_label"], question["text"].splitlines()[2])
        flow.answer("U1", old[0]["action"]["data"], "tok")   # 已经选好再点旧的：选定的不变
        self.assertEqual(flow.choices("U1"), chosen)

    def test_an_old_cancel_does_not_drop_the_new_choice_or_the_documents_kept_with_it(self):
        """旧那条上的【取消】：不清正在选的，也不丢先发的、还没识别的文件（D-42）。"""
        flow.start("U1", "tok")
        old = self.last()["quickReply"]["items"][-1]["action"]["data"]
        self.held_received()
        flow.not_ready("U1", {"type": "image", "id": "M1"}, "tok")
        flow.start("U1", "tok")
        before = flow.choices("U1")
        flow.answer("U1", old, "tok")
        self.assertEqual(flow.choices("U1"), before)
        self.assertIn("held_files", before)
        self.tap("Cancel")                       # 眼前这条上的照常
        self.assertEqual(flow.choices("U1"), {})

    def test_a_choice_half_made_before_the_buttons_had_numbers_is_asked_again(self):
        """这版上线那一刻正选到一半：旧按钮没带号，点了回已失效、随即重新问这一步，新按钮能点，不会卡住。"""
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        payload = {key: value for key, value in flow.choices("U1").items() if key not in ("turn", "asked")}
        flow.line_session.set_session("U1", flow.STATE, payload)
        flow.answer("U1", "a=cowork&s=account&v=1", "tok")
        self.assertEqual(self.replies[-2]["text"], "This option is no longer current")
        self.assertNotIn("account_set_key", flow.choices("U1"))
        self.tap("2")
        self.assertEqual(flow.choices("U1")["account_set_key"], "16:1")

    def test_ask_again_repeats_the_waiting_step_without_writing_the_session(self):
        """真机 12-01 第 6 行（Cowork 同类）：回菜单卡时停在上传前某一步，把这一步连按钮再问一遍，会话一个字不改。"""
        import copy

        flow.start("U1", "tok")
        asked = self.last()
        before = copy.deepcopy(self.session["U1"])
        self.assertTrue(flow.ask_again("U1", "tok"))
        self.assertEqual(self.last(), asked)
        self.assertEqual(self.session["U1"], before)
        self.session.clear()
        self.assertFalse(flow.ask_again("U1", "tok"))          # 没在选：不重问

    def held_received(self):
        """交识别的那几张（`intake.receive` 替身记下的参数）。"""
        from pearnly_cowork.line import intake

        calls = []
        patch = mock.patch.object(intake, "receive", side_effect=lambda **kw: calls.append(kw))
        patch.start()
        self.addCleanup(patch.stop)
        user = mock.patch.object(flow.frappe, "session", mock.Mock(user="a@x"), create=True)
        user.start()
        self.addCleanup(user.stop)
        return calls

    def test_a_document_before_the_choices_is_kept_and_recognised_once_they_are_made(self):
        """12-10 走查 O1（Cowork 同类）：没点菜单先发图 → 留在会话里（不识别）；选完不再请上传，直接按这组选择交识别。"""
        calls = self.held_received()
        self.assertFalse(flow.not_ready("U1", {"type": "image", "id": "M1"}, "tok"))  # 还没开始选：调用方照旧请点菜单
        self.assertFalse(flow.not_ready("U1", {"type": "file", "id": "M2", "fileName": "a.pdf"}, "tok"))
        self.assertEqual(calls, [])
        flow.start("U1", "tok")
        self.tap("intake.target.recognizeOnly")
        replies = len(self.replies)
        self.tap("intake.dir.purchase")
        self.assertEqual(len(self.replies), replies)  # 没回「请上传 PDF 或图片」
        self.assertEqual([(c["message"]["id"], c["bound"], c["choices"]["direction"]) for c in calls],
                         [("M1", "a@x", "purchase"), ("M2", "a@x", "purchase")])
        self.assertEqual(calls[1]["message"]["fileName"], "a.pdf")
        payload = flow.choices("U1")
        self.assertTrue(flow.ready(payload))
        self.assertNotIn("held_files", payload)

    def test_a_document_while_choosing_asks_the_waiting_step_again_and_is_kept(self):
        calls = self.held_received()
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        asked = self.last()
        self.assertTrue(flow.not_ready("U1", {"type": "image", "id": "M1"}, "tok"))
        self.assertEqual(self.last(), asked)
        self.tap("2")
        self.tap("intake.dir.sales")
        self.tap("Credit")
        self.assertEqual([(c["message"]["id"], c["choices"]["account_set_key"], c["choices"]["payment"]) for c in calls],
                         [("M1", "16:1", "credit")])

    def test_a_kept_document_that_cannot_be_queued_says_so_and_the_rest_go_on(self):
        from pearnly_cowork.line import intake

        self.held_received()
        calls = []

        def receive(**kw):
            if kw["message"]["id"] == "M1":
                raise RuntimeError("queue down")
            calls.append(kw["message"]["id"])
        logged = mock.patch.object(flow.frappe, "log_error", create=True)
        logged.start()
        self.addCleanup(logged.stop)
        traceback = mock.patch.object(flow.frappe, "get_traceback", return_value="tb", create=True)
        traceback.start()
        self.addCleanup(traceback.stop)
        flow.not_ready("U1", {"type": "image", "id": "M1"}, "tok")
        flow.not_ready("U1", {"type": "image", "id": "M2"}, "tok")
        with mock.patch.object(intake, "receive", side_effect=receive):
            flow.start("U1", "tok")
            self.tap("intake.target.recognizeOnly")
            self.tap("intake.dir.purchase")
        self.assertEqual(calls, ["M2"])
        self.assertEqual(self.last()["text"], "Could not store this document")

    def test_documents_sent_while_waiting_for_the_account_list_are_not_lost(self):
        """读好了接着回用的是等之前那份选择（`resume_accounts`）：等的时候又发来的文件照样交识别。"""
        calls = self.held_received()
        flow.not_ready("U1", {"type": "image", "id": "M1"}, "tok")
        flow.start("U1", "tok")
        self.tap("intake.target.recognizeOnly")
        stale = dict(flow.choices("U1"))                       # 等之前记下的那份（只有 M1）
        flow.not_ready("U1", {"type": "image", "id": "M2"}, "tok")
        stale["direction"] = "purchase"
        stale.pop("offered", None)
        flow._next("U1", stale, "")
        self.assertEqual([c["message"]["id"] for c in calls], ["M1", "M2"])
        self.assertNotIn("held_files", flow.choices("U1"))

    def test_cancel_drops_the_kept_documents_and_other_flows_are_left_alone(self):
        calls = self.held_received()
        flow.not_ready("U1", {"type": "image", "id": "M1"}, "tok")
        flow.start("U1", "tok")
        self.tap("Cancel")
        self.assertEqual(flow.choices("U1"), {})
        self.session["U1"] = {"state": "other", "payload": {"x": 1}}
        self.assertFalse(flow.not_ready("U1", {"type": "image", "id": "M2"}, "tok"))
        self.assertEqual(self.session["U1"], {"state": "other", "payload": {"x": 1}})
        flow.start("U1", "tok")
        self.tap("intake.target.recognizeOnly")
        self.tap("intake.dir.purchase")
        self.assertEqual(calls, [])
        self.assertIn("Please upload a PDF or image", self.last()["text"])

    def test_cancel_clears_the_session(self):
        flow.start("U1", "tok")
        self.tap("Cancel")
        self.assertEqual(flow.choices("U1"), {})

    def test_questions_in_progress_survive_a_restart_and_a_cancel_of_the_upload_choices(self):
        """识别后在问的题（`line.ask`，11-19）也在这个会话里：重新点菜单、选目标、取消上传前的选择都不打断它们。"""
        asking = {"tickets": {"current": {"name": "H1"}, "queue": []}, "precheck_ask": {"current": {"id": "t1"}},
                  "items": {"history": "H1"}}
        self.session["U1"] = {"state": flow.STATE, "payload": {"target": "mrerp", "connection": "CON-M", **asking}}
        flow.start("U1", "tok")
        self.tap("MR.ERP")
        payload = flow.choices("U1")
        self.assertEqual({key: payload[key] for key in flow.ASKING_KEYS}, asking)
        self.assertEqual(payload["target"], "mrerp")
        self.tap("Cancel")
        self.assertEqual(flow.choices("U1"), asking)

    def test_postback_data_parsing(self):
        self.assertTrue(flow.is_start("action=cowork_erp_start"))
        self.assertTrue(flow.is_step("a=cowork&s=target&v=0"))
        self.assertFalse(flow.is_step("a=work&c=home"))


class LineHandlerTest(unittest.TestCase):
    def setUp(self):
        self.replies = []
        for patch in [
            mock.patch.object(handlers, "_", side_effect=lambda text, *a, **k: text),
            mock.patch.object(handlers, "_reply", side_effect=lambda token, text: self.replies.append(text)),
            # 菜单卡（12-01）整条消息经 line.reply：记成消息本身
            mock.patch.object(handlers.line, "reply", side_effect=lambda token, messages: self.replies.extend(messages)),
            # 上传前的选择（打数字是否当卡片编号看它，12-01）：默认没有进行中的
            mock.patch.object(handlers.flow, "choices", return_value={}),
            mock.patch.object(handlers.flow, "ask_again", return_value=False),  # 卡后重问上传前那一步（12-01）另有用例
            mock.patch.object(handlers.binding, "enabled", return_value=True),
            mock.patch.object(handlers.flow, "allowed", return_value=True),
            mock.patch.object(handlers.menu, "request_sync"),
            mock.patch.object(handlers, "_as", side_effect=lambda user, work: work()),
        ]:
            patch.start()
            self.addCleanup(patch.stop)

    def event(self, **extra):
        return {"type": "message", "replyToken": "tok", **extra}

    def test_words_typed_while_choosing_the_account_set_go_to_the_search(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.flow, "search", return_value=True) as search:
            handlers._handle(self.event(message={"type": "text", "text": "LJ land"}), "U1")
        search.assert_called_once_with("U1", "LJ land", "tok")
        self.assertEqual(self.replies, [])

    def test_follow_asks_for_the_binding_code_and_unfollow_unbinds(self):
        self.assertTrue(handlers._handle({"type": "follow", "replyToken": "tok"}, "U1"))
        self.assertEqual(self.replies, ["Send the code from the Cowork page to bind"])
        with mock.patch.object(handlers.line_binding, "unbind") as unbind:
            self.assertTrue(handlers._handle({"type": "unfollow"}, "U1"))
        unbind.assert_called_once_with("U1")
        handlers.menu.request_sync.assert_called_with("U1")

    def test_japanese_unbind_word_is_understood(self):
        # 11-08 补日文：DMS 早就认「連携解除」，Cowork 同一组
        self.assertIn("連携解除", handlers.UNBIND_WORDS)
        self.assertTrue(handlers.menu_card.is_menu_word("メニュー"))

    def test_item_buttons_and_words_go_to_the_item_questions_first(self):
        """11-06 按行选物料：识别后按行追问的按钮（a=cowork_item）交出卡前的提问（`line.ask`，11-19 起编排按行追问与写账前置判定）；
        在「选已有存货」这一步打的字给它找存货——没重新点菜单（不在选账套这一步）时选账套那一步不接。"""
        from pearnly_cowork.line import ask

        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(ask, "step") as answer, \
                mock.patch.object(ask, "text", return_value=True) as search, \
                mock.patch.object(handlers.flow, "search", return_value=False) as account_search:
            self.assertTrue(handlers._handle({"type": "postback", "replyToken": "tok",
                                              "postback": {"data": "a=cowork_item&v=each"}}, "U1"))
            handlers._handle(self.event(message={"type": "text", "text": "ice"}), "U1")
        answer.assert_called_once_with("U1", "a=cowork_item&v=each", "tok")
        search.assert_called_once_with("U1", "ice", "tok")
        account_search.assert_called_once_with("U1", "ice", "tok")
        self.assertEqual(self.replies, [])

    def menu_ready(self, variant):
        self.enterContext(mock.patch.object(handlers.menu, "_", side_effect=lambda text, *a, **k: text))
        self.enterContext(mock.patch.object(handlers.chat_menu, "_", side_effect=lambda text, *a, **k: text))
        self.enterContext(mock.patch.object(handlers.menu.frappe.utils, "get_url", return_value="https://t.example"))
        self.enterContext(mock.patch.object(handlers.menu, "wanted_variant", return_value=variant))

    def say(self, text, user="a@x"):
        from pearnly_cowork.line import ask

        with mock.patch.object(handlers.line_binding, "user_of", return_value=user), \
                mock.patch.object(handlers.flow, "search", return_value=False), \
                mock.patch.object(ask, "text", return_value=False):
            handlers._handle(self.event(message={"type": "text", "text": text}), "U1")
        return self.replies[-1] if self.replies else None

    @staticmethod
    def rows(message):
        return [(row["contents"][2]["contents"][0]["text"], row["action"])
                for row in message["contents"]["body"]["contents"][2:] if "action" in row]

    @staticmethod
    def numbers(message):
        return [row["contents"][1]["text"] for row in message["contents"]["body"]["contents"][2:] if "action" in row]

    def test_rows_carry_the_rich_menu_cell_wording_and_the_card_ends_with_the_menu_word_hint(self):
        self.menu_ready("work")
        *_head, row, hint = self.say("เมนู")["contents"]["body"]["contents"]
        self.assertEqual([text["text"] for text in row["contents"][2]["contents"]], list(handlers.menu.TEXT["work"]))
        self.assertEqual(hint["text"], "Type menu to bring up this menu any time")

    @staticmethod
    def action(name):
        """富菜单上这一格的动作（卡片上同一项必须一模一样）。"""
        return handlers.menu.payload(name, None)["areas"][0]["action"]

    def tap(self, data, user="a@x"):
        with mock.patch.object(handlers.line_binding, "user_of", return_value=user):
            handlers._handle({"type": "postback", "replyToken": "tok", "postback": {"data": data}}, "U1")
        return self.replies

    def test_the_user_manual_cell_stays_locked_until_cowork_has_videos(self):
        """主会话 12-02：Cowork 这批不放视频，第 6 格「使用手册」继续锁着（富菜单图不变、卡片不画、打「6」不认）。"""
        self.menu_ready("intake+stocktake+work")
        self.assertFalse(handlers.menu.MANUAL_SHOWN)
        self.assertEqual(len(handlers.menu.payload("intake+stocktake+work", "th")["areas"]), 3)
        self.assertEqual(self.numbers(self.say("6")), ["1", "2", "3"])  # 同认不出的话：回整张卡

    def test_the_user_manual_opens_categories_then_videos_that_open_youtube_without_needing_intake(self):
        """用户 12-01：三个产品统一「使用手册」→ 选功能 → 带编号的视频 → 打开 YouTube；打开第 6 格后只有工作协调的人也能看。
        12-02 晚：两步都是一条文字 + 快捷按钮，没有卡片。"""
        from pearnly_core.line_ui import tutorials

        self.menu_ready("work")
        self.enterContext(mock.patch.object(handlers.menu, "MANUAL_SHOWN", True))
        topic = {"code": "a", "title": {lang: "t" for lang in tutorials.LANGS}, "youtube": "https://youtu.be/a"}
        cat = {"version": 1, "categories": [{"cell": "stocktake", "topics": [topic]}]}
        self.assertEqual(self.numbers(self.say("เมนู")), ["3", "6"])
        self.replies.clear()
        with mock.patch.object(tutorials, "load", return_value=cat), mock.patch.object(handlers.flow, "allowed", return_value=False):
            features, = self.tap("a=tut")
            self.assertEqual(features["text"], "Choose an item to continue\n1 " + handlers.menu.TEXT["stocktake"][0])
            self.assertEqual([item["action"]["data"] for item in features["quickReply"]["items"]], ["a=tut&c=stocktake"])
            self.replies.clear()
            topics, = self.tap("a=tut&c=stocktake")       # 12-02：一条文字 + 快捷按钮，点了开 YouTube
        self.assertEqual(topics["text"], "Choose a topic to play its video\n1 t")
        self.assertEqual(topics["quickReply"]["items"], [{"type": "action", "action": {"type": "uri", "label": "1 t",
                                                                                        "uri": "https://youtu.be/a"}}])

    def test_a_category_of_its_own_shows_with_its_own_name(self):
        """12-02：不对应菜单格、目录自带四语名的分类（如「银行对账」）按目录里的名称出在选功能那一步，点了出它的视频。
        答题中点开也不接重出的题（快捷按钮只挂在最后一条，主会话 12-03）。"""
        from pearnly_core.line_ui import tutorials

        self.menu_ready("intake")
        self.enterContext(mock.patch.object(handlers.menu, "MANUAL_SHOWN", True))
        own = {"code": "bank", "name": {lang: f"{lang} bank" for lang in tutorials.LANGS},
               "topics": [{"code": "a", "title": {lang: "t" for lang in tutorials.LANGS}, "youtube": "https://youtu.be/b"}]}
        with mock.patch.object(tutorials, "load", return_value={"version": 1, "categories": [own]}):
            again = self.enterContext(mock.patch.object(handlers.flow, "ask_again"))
            features, = self.tap("a=tut")
            button, = [item["action"] for item in features["quickReply"]["items"]]
            self.assertEqual((button["data"], button["label"]), ("a=tut&c=bank", "1 th bank"))
            self.replies.clear()
            topics, = self.tap("a=tut&c=bank")
            again.assert_not_called()
        self.assertEqual(topics["quickReply"]["items"][0]["action"]["uri"], "https://youtu.be/b")

    def test_the_user_manual_without_videos_replies_the_menu_card(self):
        from pearnly_core.line_ui import tutorials

        self.menu_ready("intake")
        with mock.patch.object(tutorials, "load", return_value={"version": 0, "categories": []}):
            card, = self.tap("a=tut")
        self.assertEqual(self.numbers(card), ["1"])
        self.replies.clear()
        self.assertEqual(self.tap("a=tut", user=None), ["Bind this account first"])

    def test_menu_words_reply_the_card_with_the_permitted_rich_menu_items(self):
        """12-01「和 dms 一样的那种」：菜单卡的项与判据同富菜单（`menu.wanted_variant`），没权限的项不画；不再只给「发单据进 ERP」。"""
        self.menu_ready("stocktake+work")
        for word in ("เมนู", "เมน", "MENU", "菜單"):
            message = self.say(word)
            self.assertEqual((message["type"], message["altText"]), ("flex", "Cowork menu"))
            self.assertEqual(self.rows(message), [("Stock count", self.action("stocktake")),
                                                  ("Task Management", self.action("work"))])
        icon = message["contents"]["body"]["contents"][2]["contents"][0]["contents"][0]["url"]
        self.assertEqual(icon, "https://t.example/assets/pearnly_cowork/images/line-menu/card/stocktake.png?v=2")

    def test_card_items_follow_the_rich_menu_order_and_actions(self):
        self.menu_ready("intake+stocktake+work")
        areas = handlers.menu.payload("intake+stocktake+work", "th")["areas"]
        self.assertEqual([action for _title, action in self.rows(handlers.chat_menu.card("a@x"))],
                         [area["action"] for area in areas])

    def test_unrecognised_words_reply_the_card(self):
        self.menu_ready("intake")
        self.assertEqual(self.rows(self.say("hello")), [("Purchase & sales entry", self.action("intake"))])

    def test_accounts_without_any_item_keep_the_old_sentences(self):
        self.menu_ready("")
        self.assertEqual(self.say("เมนู"), {"type": "text", "text": "This account cannot send documents"})
        self.assertEqual(self.say("hello"), {"type": "text", "text": "Tap the menu to start"})

    def test_numbers_are_the_rich_menu_cell_positions_and_missing_items_leave_gaps(self):
        """用户 12-01「编号也加上」：编号 = 富菜单格子位置（发单据 1、盘点 2、任务 3），看不到的项不显示、编号不重排。"""
        self.menu_ready("intake+stocktake+work")
        self.assertEqual(self.numbers(self.say("เมนู")), ["1", "2", "3"])
        self.menu_ready("work")
        self.assertEqual(self.numbers(self.say("เมนู")), ["3"])

    def test_typing_a_number_does_what_tapping_that_item_does(self):
        self.menu_ready("intake+stocktake")
        with mock.patch.object(handlers.flow, "start") as start:
            self.say("1")
        start.assert_called_once_with("U1", "tok")
        message = self.say("2")                           # 盘点开网页：回只有这一行的卡，点了即开
        self.assertEqual((self.rows(message), self.numbers(message)), ([("Stock count", self.action("stocktake"))], ["2"]))
        message = self.say("3")                           # 这个账号没有任务：同认不出的话，回整张卡
        self.assertEqual(self.numbers(message), ["1", "2"])

    def test_numbers_typed_while_the_upload_choices_are_half_done_are_not_menu_numbers(self):
        """审查 12-01：停在上传前某一步（如选进销项）时打的数字是给这一步的，不当卡片编号、不从头重来。"""
        self.menu_ready("intake+stocktake+work")
        with mock.patch.object(handlers.flow, "choices", return_value={"target": "none"}), \
                mock.patch.object(handlers.flow, "start") as start:
            message = self.say("1")
        start.assert_not_called()
        self.assertEqual(self.numbers(message), ["1", "2", "3"])  # 同认不出的话：回整张卡，会话不动

    def test_numbers_answering_a_question_are_not_menu_numbers(self):
        from pearnly_cowork.line import ask

        self.menu_ready("intake+stocktake+work")
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.flow, "search", return_value=False), \
                mock.patch.object(ask, "text", return_value=True) as answer, \
                mock.patch.object(handlers.flow, "start") as start:
            handlers._handle(self.event(message={"type": "text", "text": "1"}), "U1")
        answer.assert_called_once()
        start.assert_not_called()
        self.assertEqual(self.replies, [])

    def test_the_menu_card_is_followed_by_the_waiting_upload_step(self):
        self.menu_ready("intake")
        with mock.patch.object(handlers.flow, "ask_again") as again:
            self.say("เมนู")
            self.say("hello")
        self.assertEqual([call.args for call in again.call_args_list], [("U1", "tok"), ("U1", "tok")])

    def test_tapping_a_rich_menu_cell_shows_its_title_and_typing_it_goes_there(self):
        """用户 12-01「统一」：富菜单每格点下去显示的字 = 标题；手打标题同点那一格。"""
        self.menu_ready("intake+stocktake+work")
        for name, area in zip(handlers.menu.FUNCTIONS, handlers.menu.payload("intake+stocktake+work", "th")["areas"]):
            action = area["action"]
            self.assertEqual(action.get("displayText", action["label"]), handlers.menu.TEXT[name][0], name)
        with mock.patch.object(handlers.flow, "start") as start:
            self.say("Purchase & sales entry")
        start.assert_called_once_with("U1", "tok")
        self.assertEqual(self.numbers(self.say("task management")), ["3"])

    def test_stickers_keep_the_old_sentence(self):
        self.menu_ready("intake")
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"):
            handlers._handle(self.event(message={"type": "sticker", "id": "s1"}), "U1")
        self.assertEqual(self.replies, ["Tap the menu to start"])

    def test_words_answering_a_question_never_bring_the_card(self):
        """12-01：兜底回卡只在所有答题处理器都不认领之后——答题中打的字是答案。"""
        from pearnly_cowork.line import ask

        self.menu_ready("intake")
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.flow, "search", return_value=False), \
                mock.patch.object(ask, "text", return_value=True):
            handlers._handle(self.event(message={"type": "text", "text": "ice"}), "U1")
        self.assertEqual(self.replies, [])

    def test_the_menu_word_while_a_question_waits_shows_the_card_and_keeps_the_session(self):
        from pearnly_cowork.line import ask

        self.menu_ready("intake")
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(ask, "text", return_value=True) as answer, \
                mock.patch.object(handlers.flow.line_session, "set_session") as write, \
                mock.patch.object(handlers.flow.line_session, "clear_session") as clear:
            handlers._handle(self.event(message={"type": "text", "text": "เมนู"}), "U1")
        answer.assert_not_called()
        write.assert_not_called()
        clear.assert_not_called()
        self.assertEqual(self.replies[-1]["type"], "flex")

    def test_binding_reply_carries_the_card(self):
        self.menu_ready("work")
        with mock.patch.object(handlers.line_binding, "consume_bind_code", return_value={"user": "a@x"}), \
                mock.patch.object(handlers.line, "get_profile", return_value={}), \
                mock.patch.object(handlers.line_binding, "bind"), \
                mock.patch("pearnly_core.account.names.display_name", return_value="Somchai"):
            with mock.patch.object(handlers.line_binding, "user_of", return_value=None):
                handlers._handle(self.event(message={"type": "text", "text": "123456"}), "U1")
        bound, card = self.replies
        self.assertEqual(bound, {"type": "text", "text": "Bound to Somchai"})
        self.assertEqual(self.rows(card), [("Task Management", self.action("work"))])

    def test_menu_tap_needs_binding(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value=None):
            handlers._handle({"type": "postback", "replyToken": "tok",
                              "postback": {"data": flow.START}}, "U1")
        self.assertEqual(self.replies, ["Bind this account first"])

    def test_menu_tap_starts_flow(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.flow, "start") as start:
            handlers._handle({"type": "postback", "replyToken": "tok", "postback": {"data": flow.START}}, "U1")
        start.assert_called_once_with("U1", "tok")

    def test_old_coordination_tile_answers(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"):
            self.assertTrue(handlers._handle({"type": "postback", "replyToken": "tok",
                                              "postback": {"data": "a=work&c=home"}}, "U1"))
        self.assertEqual(self.replies, ["This channel is not open yet"])

    def test_document_before_choices_asks_for_the_menu(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.flow, "choices", return_value={}), \
                mock.patch.object(handlers.flow, "not_ready", return_value=False) as not_ready, \
                mock.patch.object(handlers.intake, "receive") as receive:
            handlers._handle(self.event(message={"type": "image", "id": "m1"}), "U1")
        receive.assert_not_called()
        not_ready.assert_called_once_with("U1", {"type": "image", "id": "m1"}, "tok")  # 文件留在会话里（O1）
        self.assertEqual(self.replies, ["Tap Purchase & sales entry in the menu first"])  # 名字取富菜单第 1 格的标题

    def test_document_while_choosing_only_asks_the_waiting_step_again(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.flow, "choices", return_value={"target": "mrerp"}), \
                mock.patch.object(handlers.flow, "not_ready", return_value=True), \
                mock.patch.object(handlers.intake, "receive") as receive:
            handlers._handle(self.event(message={"type": "image", "id": "m1"}), "U1")
        receive.assert_not_called()
        self.assertEqual(self.replies, [])  # 那一步由 `flow.not_ready` 重问，不再说「先点菜单」

    def test_document_after_choices_is_queued_as_the_bound_user(self):
        ready = {"target": "none", "direction": "purchase"}
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.flow, "choices", return_value=ready), \
                mock.patch.object(handlers.intake, "receive") as receive:
            handlers._handle(self.event(message={"type": "file", "id": "m2", "fileName": "a.pdf"}), "U1")
        self.assertEqual(receive.call_args.kwargs["bound"], "a@x")
        self.assertEqual(receive.call_args.kwargs["choices"], ready)


class LineCardTest(unittest.TestCase):
    """卡片照 ERP：进项绿、只列卖方、明细逐行、合计用主题色、只有一个复核按钮。"""

    def card(self, direction="purchase", payment="", pending=None, **written):
        from pearnly_cowork.line import cards

        fields = {"direction": direction, "invoice_number": "IV6906-00001", "date_raw": "1/6/2569",
                  "date": "2026-06-01", "document_type": "tax_invoice", "seller_name": "S Co", "seller_tax": "0105527028626",
                  "buyer_name": "B Co", "subtotal": "1370.00", "vat": "95.90", "total_amount": "1465.90",
                  "items": [{"name": "ข้อต่อ", "qty": "2", "price": "60.00", "subtotal": "120.00"}], **written}
        record = mock.Mock(pages=__import__("json").dumps([{"fields": fields}]), total_amount="1465.90")
        record.name = "CWH-1"
        with mock.patch.object(cards, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(cards.frappe.utils, "get_url", return_value="https://t.example"):
            return cards.preview(record, {"target": "识别后导出", "direction": direction, "mode": "", "payment": payment, **(pending or {})})

    def test_the_payment_method_is_what_was_answered_when_the_document_does_not_say(self):
        """12-22：付款方式答了「赊账」，卡上还是「-」（答案记在账套里，不在票面上）。人在这张单上改的最先，票面写的最后。"""
        shown = lambda **kwargs: (texts := self.texts(self.card(**kwargs)))[texts.index("Payment method") + 1]  # noqa: E731
        self.assertEqual(shown(), "-")
        self.assertEqual(shown(payment="credit"), "Credit")
        self.assertEqual(shown(payment="credit", posting_payment_manual="cash"), "Cash")
        self.assertEqual(shown(payment_method="transfer"), "Transfer")
        # 12-24 审查：税票页写账期、收据页写已付并成一张：写进去是已付，卡上不能写赊
        self.assertEqual(shown(payment_method="เครดิต 30 วัน", payment_status="paid"), "Cash")
        self.assertEqual(shown(payment_method="เครดิต 30 วัน", payment_status="credit"), "Credit")

    def texts(self, card):
        found = []

        def walk(node):
            if isinstance(node, dict):
                if node.get("type") == "text":
                    found.append(node["text"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
        walk(card)
        return found

    def test_purchase_card(self):
        card = self.card()
        bubble = card["contents"]
        self.assertEqual(bubble["header"]["backgroundColor"], "#16873E")
        texts = self.texts(card)
        self.assertIn("S Co", texts)
        self.assertNotIn("B Co", texts)
        self.assertIn("1. ข้อต่อ", texts)
        self.assertIn("1,465.90", texts)
        self.assertIn("01/06/2569", texts)
        self.assertIn("Transaction type", texts)
        self.assertIn("Tax Invoice", texts)
        buttons = bubble["footer"]["contents"]
        self.assertEqual(len(buttons), 3)  # 保存 / 编辑 / 取消（11-19）
        # 经免密入口：LINE 里未登录直接走 LINE 登录（2026-09-30 Cowork 接入）。
        self.assertEqual(buttons[1]["action"]["uri"],
                         "https://t.example/api/method/pearnly_core.account.line_login.enter"
                         "?to=%2Fdesk%2Fpearnly-intake%2Fnew%2FCWH-1")

    def test_menu_web_pages_open_through_the_line_sign_in_entry(self):
        from pearnly_cowork.line import menu

        with mock.patch.object(menu, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(menu.frappe.utils, "get_url", return_value="https://t.example"):
            areas = menu.payload("intake+stocktake+work", "th")["areas"]
        uris = [area["action"].get("uri") for area in areas if area["action"]["type"] == "uri"]
        entry = "https://t.example/api/method/pearnly_core.account.line_login.enter?to="
        self.assertEqual(uris, [entry + "%2Fdesk%2Fpearnly-stocktake", entry + "%2Fdesk%2Fpearnly-work"])

    def test_the_card_says_what_will_be_written(self):
        """12-24：付款方式、税额写真正要写进账本的，另列供应商编号、科目、部门；行上带对到的物料，品名对不上的行不带。"""
        effect = {"payment": "credit", "party": {"code": "S1", "name": "ACME"}, "vat_expensed": "95.90", "department": {"code": "D1"},
                  "lines": [{"name": "ข้อต่อ", "item": {"code": "P1"}}]}
        texts = self.texts(self.card(pending={"effect": effect}))
        after = lambda label: texts[texts.index(label) + 1]  # noqa: E731
        self.assertEqual((after("VAT"), after("Subtotal"), after("Payment method")), ("0.00", "1,465.90", "guide.option.payment.credit"))
        self.assertEqual((after("guide.q.supplier"), after("guide.q.department")), ("S1 · ACME", "D1"))
        self.assertIn("2 × 60.00 · P1", texts)
        effect["lines"][0]["name"] = "other"
        self.assertIn("2 × 60.00", self.texts(self.card(pending={"effect": effect})))

    def test_each_line_says_the_printed_unit(self):
        """同 ERP 卡：数量后面写票面单位，票面没写的不留空格（12-24）。"""
        from pearnly_cowork.line import cards

        with mock.patch.object(cards, "_", side_effect=lambda text, *a, **k: text):
            detail = lambda **row: cards._items([{"name": "A", "qty": "2", "price": "60", "subtotal": "120", **row}], 1)["contents"][2]["text"]
            self.assertEqual((detail(unit="ลัง"), detail(unit=""), detail()), ("2 ลัง × 60.00", "2 × 60.00", "2 × 60.00"))

    def test_sales_card_lists_the_buyer(self):
        texts = self.texts(self.card("sales"))
        self.assertIn("B Co", texts)
        self.assertNotIn("S Co", texts)

    def test_erp_card_shows_the_chosen_account_set(self):
        """推到 ERP 的票在卡片上写上传前选定的账套（票上记的那份）。"""
        from pearnly_cowork.line import cards

        record = mock.MagicMock(pages="[]", total_amount="1.00")
        record.name = "CWH-2"
        record.get.side_effect = lambda key, default=None: {"intake_target": "express", "push_connection": "CON-X",
                                                            "push_account_set": r"s:\2569\exp69\6902asc"}.get(key, default)
        with mock.patch.object(cards, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(cards.frappe.utils, "get_url", return_value="https://t.example"), \
                mock.patch("pearnly_cowork.connections.directory.account_label",
                           return_value="69EXP · 6902 ASIA-SPORT") as label:
            texts = self.texts(cards.preview(record, {"target": "Express"}))
        self.assertIn("intake.target.accountSet", texts)
        self.assertIn("69EXP · 6902 ASIA-SPORT", texts)
        label.assert_called_once_with("CON-X", r"s:\2569\exp69\6902asc")


class LineCardSaveTest(unittest.TestCase):
    """卡片「保存」（用户 11-18）：推往 ERP 的票在「编辑」上方多一个「保存」，点了直接推送（同录入页「提交」）；
    要人定的项不推，回现有原因 + 快捷回复「编辑」。"""

    def setUp(self):
        from pearnly_cowork.line import save as line_save
        from pearnly_cowork.push.application import card_save as save

        self.line_save, self.save = line_save, save
        from pearnly_cowork.push import address_note

        self.address_notes = {}  # 推送记录名 → 新建的对方档地址没写全的那句（`push.address_note`，12-22）
        noted = mock.patch.object(address_note, "many", side_effect=lambda names: dict(self.address_notes))
        noted.start()
        self.addCleanup(noted.stop)
        self.record = mock.MagicMock(pages="[]", total_amount="1.00", record_version=3, posting_kind="")
        self.record.name = "CWH-3"
        self.values = {"intake_target": "express", "push_connection": "CON-X", "push_account_set": "ACC-1",
                       "last_push_status": "", "last_push_record": ""}
        self.record.get.side_effect = lambda key, default=None: self.values.get(key, default)
        self.record.push_connection = "CON-X"
        self.after = {"last_push_status": "pending", "last_push_reason": ""}
        self.view = {"needed": []}
        self.exists = True
        for patch in [
            mock.patch.object(save, "_", side_effect=lambda text, *a, **k: text),
            mock.patch.object(save.storage, "read", side_effect=lambda name: self.record),
            mock.patch.object(save.connections, "adapter_of", return_value="express"),
            mock.patch.object(save.application, "choices_view", side_effect=lambda *a, **k: self.view),
            mock.patch.object(save.export_facts, "reason_text", side_effect=lambda reason: "T:" + str(reason)),
            mock.patch.object(save.conflicts, "retried", side_effect=lambda function, *a, **k: function(*a, **k)),
            mock.patch.object(save.storage, "complete"),
            mock.patch.object(save.removal, "delete"),
            mock.patch.object(save.frappe, "db", mock.Mock(**{"get_value.side_effect": self.get_value,
                                                              "exists.side_effect": lambda *a, **k: self.exists}), create=True),
            mock.patch.object(save.frappe, "session", mock.Mock(user="a@x"), create=True),
        ]:
            patch.start()
            self.addCleanup(patch.stop)
        self.submit = mock.patch.object(save.application, "submit",
                                        return_value={"status": "prepared", "name": "PR-1", "revision": 1}).start()
        self.confirm = mock.patch.object(save.application, "confirm", return_value={"status": "pending"}).start()
        self.idle = mock.patch.object(save, "_idle_reason", return_value="").start()  # 能写的电脑在线（各条按需改）
        self.record_rows = []  # 这张票的推送记录，最近的在前（`push.native.service.taken_back` 读第一条）
        from pearnly_cowork.push.native import service as ledger
        mock.patch.object(ledger.frappe, "get_all", side_effect=self.records, create=True).start()
        self.addCleanup(mock.patch.stopall)

    def records(self, doctype, filters=None, fields=None, pluck=None, **kw):
        found = [row for row in self.record_rows if all(getattr(row, key) == value for key, value in filters.items() if key != "history")][:1]
        return [getattr(row, pluck) for row in found] if pluck else found

    def get_value(self, doctype, name, fields=None, as_dict=False):
        if doctype == self.save.HISTORY:
            return getattr(self, "owner", "a@x") if fields == "owner" else self.after
        if doctype == "Cowork Push Record":
            return "EX-1" if fields == "external_docnum" else None
        # 连接的版本号按真实 DocType 名取（11-19 真机：写成不存在的「Cowork Connection」，保存直接抛错、LINE 不回话）
        self.assertEqual(doctype, "Cowork ERP Connection")
        return 7

    def test_push_and_recognize_only_cards_have_save_edit_cancel(self):
        from pearnly_cowork.line import cards

        with mock.patch.object(cards, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(cards.frappe.utils, "get_url", return_value="https://t.example"), \
                mock.patch("pearnly_cowork.connections.directory.account_label", return_value="69EXP"):
            for target in ("express", "none"):
                self.values["intake_target"] = target
                buttons = cards.preview(self.record, {"target": "x"})["contents"]["footer"]["contents"]
                self.assertEqual((buttons[0]["action"]["data"], buttons[0]["style"], buttons[0]["color"]),
                                 ("a=cowork_save&n=CWH-3", "primary", "#16873E"))
                self.assertEqual((buttons[1]["style"], buttons[1]["action"]["type"]), ("secondary", "uri"))
                self.assertEqual((buttons[2]["style"], buttons[2]["action"]["data"]),
                                 ("secondary", "a=cowork_cancel&n=CWH-3"))

    def test_only_the_uploader_can_save_or_cancel_the_card(self):
        """用户 12-04：卡片「保存 / 取消」只认上传人；别人点（群里、看得到同事的单）拒绝，什么都不推、不删。"""
        self.owner = "b@x"
        self.values["staged"] = 1
        for action in (self.save.save, self.save.cancel):
            with mock.patch.object(self.save.frappe, "throw", side_effect=PermissionError) as throw:
                with self.assertRaises(PermissionError):
                    action("CWH-3")
            throw.assert_called_once()
        self.submit.assert_not_called()
        self.save.removal.delete.assert_not_called()
        self.owner = "a@x"
        self.assertEqual(self.save.save("CWH-3"), {"sent": True})

    def test_save_pushes_and_confirms_like_the_intake_page(self):
        self.assertEqual(self.save.save("CWH-3"), {"sent": True})
        args = self.submit.call_args
        self.assertEqual(args.args[:6], ("CWH-3", "CON-X", args.args[2], 3, 7, "ACC-1"))
        self.assertTrue(args.kwargs["manual"])
        self.assertEqual(self.confirm.call_args.args[:2], ("PR-1", 1))
        self.assertEqual(self.confirm.call_args.args[2], "confirm:" + args.args[2])

    def test_save_stops_when_the_stock_group_is_not_chosen_the_same_rule_the_questions_use(self):
        """兜底（旧卡、题没答完）：推送试算判出新建库存品的存货科目组还没定（选择项视图的 ``stock_group``：几个合格的要选、一个都没有）
        → 不推，回那句现有原因；出卡前的提问（`assistant.precheck_source`）照同一份出题 / 说原因。"""
        for reason in ("stock_acc_group_required", "stock_acc_group_missing"):
            self.view = {"needed": [], "stock_group": {"reason": reason, "groups": []}}
            self.assertEqual(self.save.save("CWH-3"), {"stop": "intake.error.STOCK_ACC_GROUP_UNFIT"})
        self.view = {"needed": []}
        self.assertEqual(self.save.stock_group_stop(self.view), "")
        self.submit.reset_mock()
        self.assertEqual(self.save.save("CWH-3"), {"sent": True})

    def test_a_card_held_for_a_fact_has_no_save_button(self):
        """写不进又没得选（账套里一个合格的存货科目组都没有，11-19；借项单，12-22）：卡底写原因、不放「保存」，只剩编辑、取消。"""
        from pearnly_cowork.line import cards

        with mock.patch.object(cards, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(cards.frappe.utils, "get_url", return_value="https://t.example"), \
                mock.patch("pearnly_cowork.connections.directory.account_label", return_value="69EXP"):
            bubble = cards.preview(self.record, {"target": "x"}, stop="debit note reason")["contents"]
        buttons = bubble["footer"]["contents"]
        self.assertEqual(bubble["body"]["contents"][-1]["text"], "debit note reason")
        self.assertEqual([(b["action"]["type"], b["action"].get("data")) for b in buttons],
                         [("uri", None), ("postback", "a=cowork_cancel&n=CWH-3")])

    def test_save_stops_when_a_choice_is_needed(self):
        self.view = {"needed": [{"kind": "account"}]}
        # 还要人选：带 ``open``，LINE 卡片一侧先在 LINE 里接着问（D-116，`line.ask.ask_before_save`），问不了才回这句 +【编辑】
        self.assertEqual(self.save.save("CWH-3"), {"stop": "T:choice_needed", "open": True})
        self.submit.assert_not_called()

    def test_save_stops_without_an_account_set_and_on_a_failed_push(self):
        self.values["push_account_set"] = ""
        self.assertEqual(self.save.save("CWH-3"), {"stop": "Choose the year and account set first."})
        self.values["push_account_set"] = "ACC-1"
        self.submit.return_value = {"status": "failed", "reason": "push.disabled"}
        self.assertEqual(self.save.save("CWH-3"), {"stop": "T:push.disabled"})
        self.confirm.assert_not_called()

    def test_save_again_does_not_push_what_was_not_fully_undone(self):
        """D-165 同类：写到一半没撤干净的，Express 里可能留着一部分：随手再点「保存」不重推，回原因；普通失败照旧重推。"""
        self.values.update(last_push_status="failed", last_push_reason="[WRITE_UNDO_INCOMPLETE] x")
        self.assertEqual(self.save.save("CWH-3"), {"stop": "T:[WRITE_UNDO_INCOMPLETE] x"})
        self.submit.assert_not_called()
        self.values["last_push_reason"] = "[WRITE_FAILED] x"
        self.assertEqual(self.save.save("CWH-3"), {"sent": True})
        self.submit.assert_called_once()

    def test_recognize_only_save_completes_the_record(self):
        self.values["intake_target"] = "none"
        self.assertEqual(self.save.save("CWH-3"), {"saved": True})
        self.save.storage.complete.assert_called_once_with([{"name": "CWH-3", "record_version": 3}])
        self.submit.assert_not_called()

    def test_cancel_deletes_an_untouched_draft_and_a_later_save_only_says_cancelled(self):
        self.values["staged"] = 1
        self.after = {"last_push_status": "", "last_push_reason": "", "last_push_record": ""}
        self.assertEqual(self.save.cancel("CWH-3"), {"cancelled": True})
        self.save.removal.delete.assert_called_once_with(["CWH-3"])
        self.exists = False
        self.assertEqual(self.save.save("CWH-3"), {"cancelled": True})
        self.assertEqual(self.save.cancel("CWH-3"), {"cancelled": True})
        self.submit.assert_not_called()
        self.assertEqual(self.save.removal.delete.call_count, 1)

    def test_cancel_after_save_or_push_keeps_the_record(self):
        self.values.update(staged=0)
        self.assertEqual(self.save.cancel("CWH-3"), {"kept": True})
        self.values.update(staged=1)
        for status in ("pending", "success"):
            self.after = {"last_push_status": status, "last_push_reason": "", "last_push_record": "PR-1"}
            self.assertEqual(self.save.cancel("CWH-3"), {"kept": True})
        self.save.removal.delete.assert_not_called()

    def test_cancel_after_a_refused_save_deletes_the_record_and_says_cancelled(self):
        """12-03 拼车真机：保存被拒（明细合计对不上，推送记录 manual / items_mismatch，从没写进 Express）后在同一张卡点「取消」，
        原来票上有推送状态就一律不动、回「已保存」。被拒 / 失败的照常删、回「已取消」；结果不明的仍不动（账本里可能已有）。"""
        from pearnly_cowork.push import unknown

        self.values.update(staged=1, last_push_status="failed")
        self.after = {"last_push_status": "failed", "last_push_reason": "items_mismatch", "last_push_record": "PR-1"}
        self.save.removal.delete.return_value = {"deleted": 1, "skipped": 0}
        with mock.patch.object(unknown, "records", return_value={}), mock.patch.object(unknown, "is_unknown", return_value=False), \
                mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text):
            self.assertEqual(self.save.cancel("CWH-3"), {"cancelled": True})
            result, message = self.line_save._save("CWH-3", cancel=True)
        self.assertEqual(message["text"], "Cancelled")
        self.save.removal.delete.reset_mock()
        with mock.patch.object(unknown, "records", return_value={}), mock.patch.object(unknown, "is_unknown", return_value=True):
            self.assertEqual(self.save.cancel("CWH-3"), {"kept": True})
        self.save.removal.delete.assert_not_called()
        # 删的那一刻正好在推送（列表删除跳过）：不动
        self.save.removal.delete.return_value = {"deleted": 0, "skipped": 1}
        with mock.patch.object(unknown, "records", return_value={}), mock.patch.object(unknown, "is_unknown", return_value=False):
            self.assertEqual(self.save.cancel("CWH-3"), {"kept": True})

    def test_cancelling_a_pushed_card_answers_its_result_not_saved(self):
        """取消时这张已推出去：回它此刻的结果（成功 · 单号 / 录入中），不说「已保存」。已完成（仅识别）的仍回已保存。"""
        self.values.update(staged=1)
        with mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text):
            self.after = {"last_push_status": "success", "last_push_reason": "", "last_push_record": "PR-1"}
            self.assertEqual(self.line_save._save("CWH-3", cancel=True)[1]["text"], "Succeeded · EX-1")
            self.address_notes = {"PR-1": "S9: Bangkok"}  # 新建的对方档地址没写全：成功照说，另起一行说没写进去的那一截
            self.assertEqual(self.line_save._save("CWH-3", cancel=True)[1]["text"], "Succeeded · EX-1\nS9: Bangkok")
            self.address_notes = {}
            self.after = {"last_push_status": "pending", "last_push_reason": "", "last_push_record": "PR-1"}
            self.assertIsNone(self.line_save._save("CWH-3", cancel=True)[1])  # 同「保存」等回执：三个点，等不到才回录入中
            self.values.update(staged=0)
            self.after = {"last_push_status": "", "last_push_reason": "", "last_push_record": ""}
            self.assertEqual(self.line_save._save("CWH-3", cancel=True)[1]["text"], "Saved")

    def test_a_pushed_card_is_not_pushed_twice(self):
        self.values["last_push_status"] = "success"
        self.assertEqual(self.save.save("CWH-3")["stop"], "T:already_success")
        self.submit.assert_not_called()

    def test_line_reaches_push_only_through_card_save(self):
        """架构登记 line → push（11-19 主会话批）只为卡片「保存」「取消」：line 域只许导入 `push.application.card_save`、只调它的
        `save` / `cancel`，与保存后读结果的 `outcome`（11-22 LINE 回执）。"""
        import ast

        base = root / "apps" / "pearnly_cowork" / "pearnly_cowork" / "line"
        found = set()
        for path in base.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("pearnly_cowork.push"):
                    found |= {(node.module, alias.name) for alias in node.names}
                elif isinstance(node, ast.Import):
                    found |= {(alias.name, "") for alias in node.names if alias.name.startswith("pearnly_cowork.push")}
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "card_save":
                    found.add(("card_save.", node.attr))
        self.assertEqual(found, {("pearnly_cowork.push.application", "card_save"), ("card_save.", "save"),
                                 ("card_save.", "cancel"), ("card_save.", "outcome")})  # outcome：保存后的回执（11-22）

    def test_an_unexpected_error_answers_failed(self):
        replies = []
        with mock.patch.object(self.save, "save", side_effect=RuntimeError("boom")), \
                mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(self.line_save.frappe, "log_error", create=True) as log, \
                mock.patch.object(self.line_save.frappe, "get_traceback", return_value="t", create=True), \
                mock.patch.object(self.line_save.frappe, "clear_messages", create=True), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: replies.append(messages)):
            self.line_save.reply("CWH-3", "tok")
        self.assertEqual(replies, [[{"type": "text", "text": "Failed"}]])
        log.assert_called_once()

    def _waited(self, **extra):
        """点「保存」：回 (交给 line_receipt.start 的参数, 当场回的)。"""
        from pearnly_core.line_ui import receipt as line_receipt

        replies = []
        with mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch("pearnly_core.account.line_login.entry_url", side_effect=lambda path: "https://t" + path), \
                mock.patch.object(line_receipt, "start", return_value=True) as start, \
                mock.patch.object(line_receipt, "settle") as settle, \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: replies.append(messages)):
            self.line_save.reply("CWH-3", "tok", **extra)
        self.settled = settle
        return start, replies

    def resume(self, unknown=frozenset(), **extra):
        # 推送记录标没标结果不明（`push.unknown.records` 读库，这里按参数给）
        with mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch("pearnly_core.account.line_login.entry_url", side_effect=lambda path: "https://t" + path), \
                mock.patch("pearnly_cowork.push.unknown.records", side_effect=lambda names: frozenset(unknown) & set(names)):
            return self.line_save.resume("CWH-3", **extra)

    def test_save_waits_for_the_push_receipt_and_answers_with_the_result(self):
        """用户 11-22：推出去了先三个点、不先回「录入中」；推送回执落库时回「成功 · Express 单号」/「失败 · 原因」+【编辑】，
        等不到才回「录入中」+【查看结果】。"""
        start, replies = self._waited()
        self.assertEqual(replies, [])
        key, user, token, fallback = start.call_args.args
        self.assertEqual((key, token), ("cowork:save:CWH-3", "tok"))
        self.assertEqual(fallback[0]["text"], "Entering")
        self.assertEqual([item["action"]["data"] for item in fallback[0]["quickReply"]["items"]], ["a=cowork_result&n=CWH-3"])
        self.assertEqual(start.call_args.kwargs["resume"], "pearnly_cowork.line.save.resume")
        self.settled.assert_not_called()  # 回执还没到
        self.assertIsNone(self.resume())  # 叫醒了还在录入：接着等
        self.after = {"last_push_status": "success", "last_push_reason": "", "last_push_record": "PR-1"}
        self.assertEqual(self.resume(), [{"type": "text", "text": "Succeeded · EX-1"}])
        self.after = {"last_push_status": "manual", "last_push_reason": "push.disabled", "last_push_record": "PR-1"}
        failed = self.resume()[0]
        self.assertEqual(failed["text"], "Failed · T:push.disabled")
        self.assertEqual([item["action"]["type"] for item in failed["quickReply"]["items"]], ["uri"])
        # 主会话 11-25：推送记录标了结果不明（原因可能是 ERR_TECHNICAL 之类）→「结果不明」+ 只有【查看结果】，不说失败、不给【编辑】
        self.after = {"last_push_status": "manual", "last_push_reason": "ERR_TECHNICAL", "last_push_record": "PR-1"}
        unknown = self.resume(unknown={"PR-1"})[0]
        self.assertEqual(unknown["text"], "Result unknown")
        self.assertEqual([item["action"]["type"] for item in unknown["quickReply"]["items"]], ["postback"])

    def test_the_outcome_says_when_the_push_stopped_for_a_choice(self):
        """D-138：推送停下是要人选的（菜单、单位、对方档，两种账本）带 ``choice``；别的失败不带。"""
        for reason, choice in (("choice_needed:item", True), ("[UNIT_CHOICE] x", True), ("[CUSTOMER_DUP_SUSPECTED] the party needs a choice among the records already in MR.ERP", True),
                               ("[SUPPLIER_BRANCH_AMBIGUOUS] x", True), ("[ERR_MRERP_MENU_CHOICE_REQUIRED] impaptran", True), ("ERR_MRERP_DEFAULT_CHANGED: ap_account", True),
                               ("push.disabled", False), ("[WRITE_FAILED] x", False)):
            self.after = {"last_push_status": "manual", "last_push_reason": reason, "last_push_record": "PR-1"}
            with mock.patch("pearnly_cowork.push.unknown.records", return_value=frozenset()):
                self.assertEqual(self.save.outcome("CWH-3").get("choice", False), choice, reason)

    def test_after_the_fallback_a_failure_is_pushed_and_a_success_is_not(self):
        """12-03 NLT #6：回了兜底「录入中」之后推送有了结论：失败、结果不明推送一次（`line_receipt.resume_owed` 调 `owed`）；成功不推，
        交回 ``{"hold": [...]}`` 进本人的待取箱（12-18）。"""
        start, _replies = self._waited()
        self.assertEqual(start.call_args.kwargs["owed"], "pearnly_cowork.line.save.owed")

        def owed(unknown=frozenset()):
            with mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text), \
                    mock.patch("pearnly_core.account.line_login.entry_url", side_effect=lambda path: "https://t" + path), \
                    mock.patch("pearnly_cowork.push.unknown.records", side_effect=lambda names: frozenset(unknown) & set(names)):
                return self.line_save.owed("CWH-3")

        self.assertIsNone(owed())  # 还在录入
        self.after = {"last_push_status": "success", "last_push_reason": "", "last_push_record": "PR-1"}
        self.assertTrue(owed()["hold"][0]["text"].startswith("Succeeded"))  # 成功不推（12-18）：进待取箱，下次在 LINE 里有动作时告诉
        self.after = {"last_push_status": "manual", "last_push_reason": "push.disabled", "last_push_record": "PR-1"}
        self.assertEqual(owed()[0]["text"], "Failed · T:push.disabled")
        self.after = {"last_push_status": "manual", "last_push_reason": "ERR_TECHNICAL", "last_push_record": "PR-1"}
        self.assertEqual(owed(unknown={"PR-1"})[0]["text"], "Result unknown")

    def test_computers_that_are_off_are_said_at_once_instead_of_waiting(self):
        """12-03 真机 5b：推出去在等电脑写、能替这张写的电脑都关着：当场回「录入中 · 电脑离线」+【查看结果】，不等 55 秒兜底。"""
        self.idle.return_value = "intake.agent.state.offline"
        start, replies = self._waited()
        start.assert_not_called()  # 不等：当场回
        told, = replies[0]
        self.assertEqual(told["text"], "Entering\nintake.agent.state.offline")
        self.assertEqual([item["action"]["data"] for item in told["quickReply"]["items"]], ["a=cowork_result&n=CWH-3"])

    def test_a_receipt_already_there_is_the_answer_at_once(self):
        self.after = {"last_push_status": "success", "last_push_reason": "", "last_push_record": "PR-1"}
        start, replies = self._waited()
        start.assert_not_called()
        self.assertEqual(replies, [[{"type": "text", "text": "Succeeded · EX-1"}]])

    def test_a_chart_still_being_read_waits_and_the_fallback_offers_edit_and_view_result(self):
        self.view = {"needed": [], "wait": {"state": "reading", "message": "cowork.masters.reading"}}
        self.after = {"last_push_status": "", "last_push_reason": ""}  # 还没推
        self.confirm.side_effect = lambda *a, **k: self.after.update(last_push_status="pending") or {"status": "pending"}
        start, replies = self._waited()
        self.assertEqual(replies, [])  # 不先回「正在读取科目表」
        fallback = start.call_args.args[3][0]
        self.assertEqual(fallback["text"], "cowork.masters.reading")
        self.assertEqual([item["action"]["type"] for item in fallback["quickReply"]["items"]], ["uri", "postback"])
        self.assertEqual(start.call_args.kwargs["topics"], ["cowork:refresh:CON-X"])  # 连接读完时叫醒
        self.submit.assert_not_called()
        self.assertIsNone(self.resume())  # 叫醒了还在读：接着等
        self.view = {"needed": []}
        self.assertIsNone(self.resume())  # 读好了：接着保存，推出去了等回执
        self.submit.assert_called_once()

    def take_back(self, name):
        """推送 ``name`` 被人撤回：记录转已撤销，票上清回「没推」（`push_state.withdrawn`）。"""
        self.record_rows.insert(0, mock.Mock(status="cancelled", reason="push.withdrawn"))
        self.record_rows[0].name = name
        self.after = {"last_push_status": None, "last_push_reason": "", "last_push_record": None}

    def test_a_push_taken_back_while_line_waits_is_not_pushed_again(self):
        """D-172 同类：点「保存」推出去、还在等回执时有人撤回：票上清回「没推」，和在等科目表的看着一样，原来续办又替他推了一次。
        现在回「已撤回」；早先撤回过、人又点「保存」的照推，等科目表读好照样接着保存。"""
        start, _replies = self._waited()
        before = start.call_args.kwargs["args"]["before"]
        self.submit.reset_mock()
        self.take_back("PR-1")
        self.assertEqual([m["text"] for m in self.resume(before=before)], ["T:push.withdrawn"])
        self.submit.assert_not_called()
        self.view = {"needed": [], "wait": {"state": "reading", "message": "reading"}}   # 人看到以后又点「保存」，这回在等科目表
        start, _replies = self._waited()
        self.assertEqual(start.call_args.kwargs["args"]["before"], "PR-1")
        self.view = {"needed": []}
        self.confirm.side_effect = lambda *a, **k: self.after.update(last_push_status="pending") or {"status": "pending"}
        self.assertIsNone(self.resume(before="PR-1"))
        self.submit.assert_called_once()
        self.take_back("PR-2")                                                          # 续办推出去的那次又被撤回
        self.assertEqual([m["text"] for m in self.resume(before="PR-1")], ["T:push.withdrawn"])
        self.assertEqual([m["text"] for m in self.resume()], ["T:push.withdrawn"])       # 上线那一刻正在等的没记下：也不替他推
        self.submit.assert_called_once()

    def test_saving_again_after_it_was_taken_back_is_a_new_request(self):
        """D-177：撤回以后人又点「保存」：请求号带上撤掉的那条，不再拿回已撤的旧记录；连点两次仍是同一个号。"""
        key = lambda: self.submit.call_args.args[2]  # noqa: E731
        self.save.save("CWH-3")
        first = key()
        self.take_back("PR-1")
        self.save.save("CWH-3")
        second = key()
        self.save.save("CWH-3")
        self.assertEqual((first == second, second == key()), (False, True))
        self.record_rows.insert(0, mock.Mock(status="cancelled", reason="push.no_writer"))   # 新的这次确认失败、没交出去：不退回最初那个号
        self.save.save("CWH-3")
        self.assertEqual(second, key())
        # 判题途中才被人撤回的：照点的那一刻的号，拿回已撤的那条、停下
        self.save.application.choices_view.side_effect = lambda *a, **k: self.take_back("PR-9") or self.view
        self.save.save("CWH-3")
        self.assertEqual(second, key())

    def test_view_result_of_a_push_taken_back_says_so_and_does_not_push(self):
        """D-172 同类：先回了「录入中」，之后被人撤回；点【查看结果】只说已撤回（原来当成还没推，又推一次）。还没推过的照旧接着保存。"""
        self.take_back("PR-1")
        replies = []
        with mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text), mock.patch.object(self.line_save, "reply") as again, \
                mock.patch("pearnly_core.account.line_login.entry_url", side_effect=lambda path: "https://t" + path), \
                mock.patch.object(self.line_save.frappe, "session", mock.Mock(user="a@x"), create=True), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: replies.append(messages)):
            self.line_save.show("CWH-3", "tok")
            again.assert_not_called()
            self.assertEqual([m["text"] for m in replies[0]], ["T:push.withdrawn"])
            self.record_rows.clear()
            self.line_save.show("CWH-3", "tok")
            again.assert_called_once()

    def test_questions_answered_after_someone_took_the_push_back_do_not_push(self):
        """D-172 同类：在 LINE 里答着题，别人在网页答完推了又撤回；答完最后一题不替他再推。"""
        self.take_back("PR-1")
        start, replies = self._waited(ask=False, before="")
        start.assert_not_called()
        self.submit.assert_not_called()
        self.assertEqual([m["text"] for m in replies[0]], ["T:push.withdrawn"])
        self.confirm.side_effect = lambda *a, **k: self.after.update(last_push_status="pending") or {"status": "pending"}
        for before in ("PR-1", None):                                                   # 问之前就撤回的、上线前问着没记的：照存
            self.submit.reset_mock()
            self.after = {"last_push_status": None, "last_push_reason": "", "last_push_record": None}
            self._waited(ask=False, before=before)
            self.submit.assert_called_once()

    def test_view_result_answers_only_the_sender_with_the_current_state(self):
        replies = []
        with mock.patch.object(self.line_save, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: replies.append(messages)), \
                mock.patch.object(self.line_save.frappe, "session", mock.Mock(user="a@x"), create=True):
            self.line_save.show("CWH-3", "tok")
            self.owner = "b@x"
            self.line_save.show("CWH-3", "tok2")
        self.assertEqual(replies[0][0]["text"], "Entering")
        self.assertEqual(replies[1], [{"type": "text", "text": "Not permitted"}])

    def test_the_push_state_hook_wakes_the_wait(self):
        from pearnly_core.line_ui import receipt as line_receipt

        with mock.patch.object(line_receipt, "wake") as wake:
            self.line_save.pushed("CWH-3")
        wake.assert_called_once_with("cowork:save:CWH-3")

    def test_handler_routes_the_view_result_button(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.binding, "enabled", return_value=True), \
                mock.patch.object(handlers.flow, "allowed", return_value=True), \
                mock.patch.object(handlers, "_as", side_effect=lambda user, work: work()), \
                mock.patch.object(self.line_save, "show") as show:
            self.assertTrue(handlers._handle({"type": "postback", "replyToken": "tok",
                                              "postback": {"data": "a=cowork_result&n=CWH-3"}}, "U1"))
        show.assert_called_once_with("CWH-3", "tok")

    def test_handler_routes_the_save_button(self):
        with mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(handlers.binding, "enabled", return_value=True), \
                mock.patch.object(handlers.flow, "allowed", return_value=True), \
                mock.patch.object(handlers, "_as", side_effect=lambda user, work: work()), \
                mock.patch.object(self.line_save, "reply") as reply:
            self.assertTrue(handlers._handle({"type": "postback", "replyToken": "tok",
                                              "postback": {"data": "a=cowork_save&n=CWH-3"}}, "U1"))
        reply.assert_called_once_with("CWH-3", "tok", cancel=False)


class LineAnnounceTest(unittest.TestCase):
    def announce(self, pending, arrive=None, user="a@x"):
        """识别完一份：回 (交给出卡前提问的参数, 发出去的)。"""
        cache = {intake._PENDING + "CWS-1": pending}
        fake = mock.Mock(get_value=cache.get, delete_value=lambda key: cache.pop(key, None))
        sent = []
        with mock.patch.object(intake.frappe, "cache", fake), mock.patch("pearnly_core.execution.state.store", return_value=fake), \
                mock.patch.object(intake.frappe, "local", mock.Mock(lang="zh")), \
                mock.patch.object(intake.frappe, "session", mock.Mock(user="Guest"), create=True), \
                mock.patch.object(intake.frappe, "set_user", create=True), \
                mock.patch.object(intake.frappe, "db", mock.Mock(), create=True), \
                mock.patch.object(intake.frappe, "clear_messages", create=True), \
                mock.patch.object(intake.frappe, "log_error", create=True), \
                mock.patch.object(intake.frappe, "get_traceback", return_value="t", create=True), \
                mock.patch.object(intake.line_binding, "user_of", return_value=user), \
                mock.patch("pearnly_cowork.line.cards.previews", side_effect=lambda records, pending: [
                    {"type": "flex", "card": name} for name in records]), \
                mock.patch("pearnly_cowork.line.ask.arrive", side_effect=arrive or (lambda user, records, pending: [
                    {"type": "text", "text": "question"}])) as asked, \
                mock.patch("pearnly_core.line_ui.receipt.deliver", side_effect=lambda key, to, messages, token="", lasting=True: sent.append(
                    (to, messages, token))):  # 12-18：结果经等结果回执回（还在等用令牌回，兜底回过进待取箱）
            intake.announce("CWS-1", "saved", ["H1"])
            intake.announce("CWS-1", "saved", ["H1"])  # 只通知一次
        return asked.call_args_list, sent

    def test_only_the_first_announcement_is_sent(self):
        calls, sent = self.announce({"line_user_id": "U1", "language": "th", "reply_token": "tok", "push": False})
        self.assertEqual(sent, [("U1", [{"type": "text", "text": "question"}], "tok")])
        self.assertEqual(len(calls), 1)

    def test_a_push_document_goes_to_the_questions_and_its_card_comes_last(self):
        """11-19「所有问题问完 … 一气呵成」：推往 ERP 的票交出卡前的提问（`line.ask.arrive`），不再「卡片 + 追问一起发」。"""
        pending = {"line_user_id": "U1", "language": "th", "reply_token": "tok", "push": True, "target": "Express",
                   "direction": "purchase", "mode": ""}
        calls, sent = self.announce(pending)
        self.assertEqual(calls[0].args[:2], ("U1", ["H1"]))
        self.assertTrue(calls[0].args[2]["push"])
        self.assertEqual(sent, [("U1", [{"type": "text", "text": "question"}], "tok")])

    def test_a_failing_question_step_or_an_unbound_user_still_gets_the_cards(self):
        pending = {"line_user_id": "U1", "language": "th", "reply_token": "tok", "target": "Express"}  # 部署前记下的（没有 push）
        calls, sent = self.announce(pending, arrive=mock.Mock(side_effect=RuntimeError("boom")))
        self.assertTrue(calls[0].args[2]["push"])
        self.assertEqual(sent, [("U1", [{"type": "flex", "card": "H1"}], "tok")])
        calls, sent = self.announce(dict(pending), user=None)
        self.assertEqual((calls, sent), ([], [("U1", [{"type": "flex", "card": "H1"}], "tok")]))

    def test_uploads_not_from_line_are_ignored(self):
        fake = mock.Mock(get_value=lambda key: None)
        with mock.patch.object(intake.frappe, "cache", fake), mock.patch("pearnly_core.execution.state.store", return_value=fake), \
                mock.patch.object(intake.line, "reply_or_push") as send:
            intake.announce("CWS-2", "saved", ["H1"])
        send.assert_not_called()

    def test_a_line_file_is_recognised_as_a_line_source(self):
        """LINE 进来的票落成 ``cowork_line``（12-18；原来所有入口都落 manual）：入口在受理时说，记在任务单上，落票时照抄。"""
        import json as _json

        from pearnly_core.express_rules.contracts.history import SOURCES
        from pearnly_cowork.ocr.execution import store

        with mock.patch("pearnly_cowork.ocr.execution.service.submit", return_value={"state": "queued"}) as submit:
            self._admit_line_file(10, submitter=submit)
        self.assertEqual(submit.call_args.kwargs["history_source"], "cowork_line")
        # 任务单字段的取值与票上的同一份；建后不可改；落票读任务单（空＝部署前建的任务单，按 manual）
        doctype = root / "apps/pearnly_cowork/pearnly_cowork/pearnly_cowork/doctype/cowork_ocr_batch/cowork_ocr_batch.json"
        field = next(f for f in _json.loads(doctype.read_text())["fields"] if f["fieldname"] == "history_source")
        self.assertEqual(set(field["options"].split("\n")), {"", *SOURCES})  # 空＝部署前建的任务单
        self.assertIn("history_source", store.IMMUTABLE)
        workflow = (root / "apps/pearnly_cowork/pearnly_cowork/ocr/execution/workflow.py").read_text()
        self.assertIn('source=doc.get("history_source") or "manual"', workflow)
        self.assertNotIn('source="manual"', workflow)
        service = (root / "apps/pearnly_cowork/pearnly_cowork/ocr/execution/service.py").read_text()
        self.assertIn('history_source="manual"', service)  # 其余入口不传：网页、CC、文件夹任务仍是 manual
        self.assertIn('"history_source": history_source', service)

    def test_a_line_receipt_written_leaves_no_unsent_notification(self):
        """来源记成 cowork_line 后写成功不攒「待发通知」记录（12-18 主会话：没有发送方、LINE 不走主动推送）。"""
        from types import SimpleNamespace

        from pearnly_cowork.push.native import completion

        row = SimpleNamespace(response_json="{}", target_json="{}", connection="CON-X", branch="v2", history="H1",
                              name="P1", payload_json="{}", completion_json=None)
        for source in ("cowork_line", "manual"):
            with mock.patch.object(completion, "_written_new_party"), mock.patch.object(completion, "_written_line_accounts"), \
                    mock.patch.object(completion.stock_effects, "apply", return_value=None), \
                    mock.patch.object(completion.frappe, "get_doc", return_value=SimpleNamespace(source=source)), \
                    mock.patch.object(completion, "persist") as persist:
                completion.success(row, None)
            persist.assert_not_called()
            self.assertIsNone(json.loads(row.completion_json)["notification_event"])

    def _admit_line_file(self, size, declared=True, submitter=None):
        """LINE 发来一份 `size` 字节的文件走到 `_admit`：返回 (存原件收到的字节数或 None, 回给用户的话)。"""
        stored, said = [], []
        with mock.patch("pearnly_core.line.requests.get", return_value=_Media(size, declared)), \
                mock.patch("pearnly_core.line._headers", return_value={}), \
                mock.patch.object(intake.frappe, "_", side_effect=lambda text, *a, **k: text, create=True), \
                mock.patch.object(intake.frappe, "db", mock.Mock(), create=True), \
                mock.patch.object(intake.frappe, "log_error", create=True), \
                mock.patch.object(intake, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(intake, "_say", side_effect=lambda user, text, token, key="": said.append(text)), \
                mock.patch.object(intake, "_remember"), \
                mock.patch("pearnly_cowork.access.scope.default_workspace", return_value="WS-1"), \
                mock.patch("pearnly_cowork.files.service.create",
                           side_effect=lambda ws, name, content, key: stored.append(len(content)) or {"name": "CWS-1"}), \
                (contextlib.nullcontext() if submitter else
                 mock.patch("pearnly_cowork.ocr.execution.service.submit", return_value={"state": "queued"})):
            intake._admit("U1", "m1", "a.pdf", {}, "th", "tok")
        return (stored[0] if stored else None), said

    def test_a_line_file_of_exactly_the_shared_upload_limit_is_stored(self):
        # 11-11：与网页、CC 对话、CC 桌面版文件夹同一个上限（原来按下载函数默认的 20MB）
        from pearnly_core.originals.rules import UPLOAD_MAX_BYTES

        self.assertEqual(UPLOAD_MAX_BYTES, 44 * 1024 * 1024)
        self.assertEqual(self._admit_line_file(UPLOAD_MAX_BYTES), (UPLOAD_MAX_BYTES, []))

    def test_a_line_file_over_the_limit_is_not_stored_and_says_how_large(self):
        # 原来 20MB 起只回「没能保存这份文件」；现在超 44MB 回四语词条 upload.tooLarge（「文件超过 44 MB」）
        from pearnly_core.originals.rules import UPLOAD_MAX_BYTES

        for declared in (True, False):
            self.assertEqual(self._admit_line_file(UPLOAD_MAX_BYTES + 1, declared), (None, ["upload.tooLarge"]), declared)

    def test_changed_binding_does_not_download_or_charge(self):
        with mock.patch.object(intake.line_binding, "user_of", return_value="other@x"), \
                mock.patch.object(intake.line, "download_message_content") as download:
            intake.store("U1", "a@x", "m1", "a.jpg", {}, "th")
        download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
