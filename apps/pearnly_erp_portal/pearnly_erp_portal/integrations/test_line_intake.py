"""ERP LINE intake regressions (user-approved flow of 2026-09-25).

Runs in the pinned Frappe runtime via unittest. No Site, database, credentials, OCR,
outbound LINE or DMS call is used: collaborators are replaced and network is blocked.
"""
import contextlib
import copy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import frappe

from pearnly_core.write_precheck import contracts as precheck_card
from pearnly_erp_portal.integrations import line_out, handlers, intake, line_flow, line_questions


def _same(text, *args, **kwargs):
    return text


class Base(unittest.TestCase):
    def setUp(self):
        self.replies = []
        self.sessions = {}
        self.roles = {"buyer": {"purchase.write", "integration.read"}}
        self.enterContext(patch.object(frappe, "_", _same, create=True))
        for module in (handlers, intake, line_flow, line_questions):
            self.enterContext(patch.object(module, "_", _same))
        self.enterContext(patch("pearnly_core.line_ui.question._", _same))
        self.enterContext(patch.object(frappe, "session", SimpleNamespace(user="Guest"), create=True))
        # sql：这家公司能选的对方档条数（`line_flow._more_parties`），1 条 = 按钮里已列全
        self.enterContext(patch.object(frappe, "db", Mock(**{"get_value.return_value": None, "sql.return_value": [[1]]}),
                                       create=True))
        self.enterContext(patch.object(frappe, "throw", side_effect=self.reject))
        # 本人动了这张、原图的 180 天重新算（真库上的样子在 `scripts/test-erp-retention-native.py`）
        self.touched = self.enterContext(patch.object(intake, "touch"))
        self.enterContext(patch.object(frappe, "set_user", lambda user: setattr(frappe.session, "user", user)))
        # 卡片保存 / 取消整笔重来（`conflicts.retried`，11-28 B ②）：替身里没有请求上下文的 frappe.local.flags
        from pearnly_core.transaction import conflicts

        self.enterContext(patch.object(conflicts, "_error_message", return_value=conflicts._UNSET))
        self.enterContext(patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.replies.append(messages) or True))
        self.enterContext(patch("pearnly_core.line.reply_or_push",
                                side_effect=lambda to, messages, token="", **kw: self.replies.append(messages) or True))
        # 12-18 触发式：识别的结果经等结果回执回（还在等用令牌回，兜底回过进待取箱）；离线替身里当作还在等、直接回
        self.enterContext(patch("pearnly_core.line_ui.receipt.deliver",
                                side_effect=lambda key, to, messages, token="": self.replies.append(messages) or True))
        self.enterContext(patch("pearnly_core.line_ui.receipt.start", return_value=False))
        self.enterContext(patch("pearnly_core.line_ui.receipt.claim", return_value=""))
        self.enterContext(patch("pearnly_core.line_session.get_session", side_effect=lambda uid: self.sessions.get(uid)))
        self.enterContext(patch("pearnly_core.line_session.set_session",
                                side_effect=lambda uid, state, payload, ttl_minutes=None: self.sessions.__setitem__(uid, {"state": state, "payload": dict(payload)})))
        self.enterContext(patch("pearnly_core.line_session.clear_session", side_effect=lambda uid, **kw: self.sessions.pop(uid, None)))
        # 同一个人的串行块（Redis 锁，④ 第二期识别完出题进块）：离线单线程，直接放行
        self.enterContext(patch("pearnly_core.line_session.serialized", side_effect=lambda uid, **kw: contextlib.nullcontext()))
        # 没出卡的名单（`line_ui.waiting`，12-22）：不淘汰的 Redis 用内存替身
        self.kept = {}

        def command(name, key, *args):
            if name == "SET":
                self.kept[key] = args[0]
            return self.kept.get(key) if name == "GET" else self.kept.pop(key, None) if name == "DEL" else None

        self.enterContext(patch("pearnly_core.line_ui.outbox._store",
                                return_value=SimpleNamespace(make_key=lambda key: key, execute_command=command)))
        self.enterContext(patch("pearnly_core.line_ui.waiting._bound", return_value="buyer"))
        self.enterContext(patch("pearnly_erp_portal.access.guard.has",
                                side_effect=lambda capability, user=None: capability in self.roles.get(user or frappe.session.user, set())))
        # 菜单卡（12-01，`line_chat_menu.card`）：词条原样、图标与网页入口用测试站点地址
        from pearnly_erp_portal.integrations import line_chat_menu, line_menu

        self.enterContext(patch.object(line_menu, "_", _same))
        self.enterContext(patch.object(line_chat_menu, "_", _same))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))
        self.network = self.enterContext(patch("requests.sessions.Session.request",
                                               side_effect=AssertionError("External network forbidden")))
        # 识别任务的检查点（④ #12，`execution.work.checkpoint`）：替身按一份 Work 的检查点存在内存里
        self.checkpoints = {}
        self.enterContext(patch("pearnly_core.execution.work.checkpoint", side_effect=self._checkpoint))
        # 选完公司先问账套（12-18，`express.book_choice`）：默认这家不用问；要问的场景在 `BookFirst` 里给
        self.book_question = None
        self.enterContext(patch.object(line_flow, "nowdate", return_value="2026-12-18"))
        self.enterContext(patch("pearnly_erp_portal.express.book_choice.question",
                                side_effect=lambda company, day: self.book_question))
        # 同期挂几本（记没记住都列，12-19）：默认这家同期只有一本；`BookFirst` 里给
        self.same_books = None
        self.enterContext(patch("pearnly_erp_portal.express.book_choice.same_period",
                                side_effect=lambda company, day: self.same_books))

    def _checkpoint(self, key, state=None, body=None):
        if state is None:
            return self.checkpoints.get(key)
        self.checkpoints[key] = {"state": state, "body": body}
        return self.checkpoints[key]

    @staticmethod
    def reject(message, exception=frappe.ValidationError, **kwargs):
        raise exception(message)

    def last_text(self):
        return self.replies[-1][0]["text"]

    def card(self):
        """最后一次回复里的菜单卡（12-01 起「เมนู」「请先选择类型」都回它）：(标题, 各项点下去的 postback 数据 / 网址)。"""
        message = self.replies[-1][0]
        self.assertEqual(message["type"], "flex")
        head, _separator, *rows = message["contents"]["body"]["contents"]
        rows = [row for row in rows if "action" in row]
        return (head["contents"][-1]["contents"][0]["text"],
                [row["action"].get("data") or row["action"].get("uri") for row in rows])

    def buttons(self):
        return [item["action"] for item in self.replies[-1][0]["quickReply"]["items"]]


class Flow(Base):
    def setUp(self):
        super().setUp()
        self.companies = ["CO-1"]
        self.enterContext(patch("pearnly_erp_portal.masters.company.allowed_companies",
                                side_effect=lambda user=None: list(self.companies)))
        self.enterContext(patch.object(line_flow, "_options", side_effect=self.options))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))

    def options(self, step, payload, user):
        return {"entry": [("upload", "Upload and recognise")],
                "company": [("CO-1", "Alpha"), ("CO-2", "Beta")],
                "party": [(line_flow.FROM_DOCUMENT, "From the document"), (line_flow.FALLBACK, "General supplier"),
                          ("SUP-1", "Acme")],
                "paid": [("1", "Paid"), ("0", "Unpaid")],
                "method": [("cash", "Cash"), ("transfer", "Transfer")]}[step]

    def tap(self, action):
        handlers.handle({"type": "postback", "source": {"userId": "U1"}, "replyToken": "r",
                         "postback": {"data": action["data"]}})

    def test_steps_run_in_order_and_skip_single_company(self):
        """11-06 按行选物料与库存：上传前不再问「服务 / 库存商品」和仓库（识别后按行预选，`line_items`）。"""
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap(self.buttons()[0])                        # Upload and recognise
            self.assertEqual(self.buttons()[0]["label"], "1. From the document")
            self.assertTrue(self.buttons()[-1]["data"].startswith("a=erp&s=cancel&t="))
            self.assertEqual(self.buttons()[1]["label"], "2. General supplier")
            self.tap(self.buttons()[2])                        # Acme
            self.tap(self.buttons()[0])                        # Paid
            self.tap(next(b for b in self.buttons() if "transfer" in b["data"]))
        payload = self.sessions["U1"]["payload"]
        self.assertEqual(payload, {"direction": "purchase", "entry": "upload", "company": "CO-1", "party": "SUP-1",
                                   "is_paid": 1, "payment_method": "transfer"})
        self.assertTrue(line_flow.ready(payload))
        self.assertIn("Please upload a PDF or image", self.last_text())

    def send_image(self):
        handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                         "message": {"type": "image", "id": "M1"}})

    def test_a_document_sent_before_the_questions_are_answered_asks_the_current_one_again(self):
        # 用户 11-25 批：方向已选、后面的题没答完就发文件 → 不回「请先选择类型」，把当前那一题连按钮重新问一遍
        self.companies = ["CO-1", "CO-2"]
        receive = self.enterContext(patch.object(intake, "receive"))
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            asked = self.replies[-1]
            self.send_image()
        receive.assert_not_called()
        plain = lambda messages: [[message["text"], [item["action"]["label"] for item in message["quickReply"]["items"]]] for message in messages]
        self.assertEqual(plain(self.replies[-1]), plain(asked))  # 同一题（选公司）、同一组按钮
        self.assertEqual([b["data"] for b in self.buttons()][:2], ["a=erp&s=company&v=CO-1", "a=erp&s=company&v=CO-2"])
        self.assertNotIn("Choose a type first", self.last_text())

    def test_the_menu_card_while_an_upload_step_waits_asks_that_step_again(self):
        """真机 12-01 第 6 行：停在上传前的按钮题时打「เมนู」（选供应商那步）或认不出的话（已付 / 未付那步，打的字不是搜索），
        卡后把那一步连按钮再问一遍，会话不动，按钮照样能点。"""
        def say(word):
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "text", "text": word}})

        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap(self.buttons()[0])                       # Upload and recognise → 选供应商
            for word in ("เมนู", "hello"):
                asked, = self.replies[-1]
                before = json.loads(json.dumps(self.sessions["U1"]))
                with patch.object(line_flow, "search", return_value=False):  # 打的字不是供应商关键字
                    say(word)
                card, again = self.replies[-1]
                self.assertEqual((card["type"], again), ("flex", asked), word)
                self.assertEqual(self.sessions["U1"], before)
                buttons = [item["action"] for item in again["quickReply"]["items"]]
                self.tap(buttons[2] if word == "เมนู" else buttons[0])  # 重问的按钮能点：Acme，再「已付」
        self.assertEqual((self.sessions["U1"]["payload"]["party"], self.sessions["U1"]["payload"]["is_paid"]), ("SUP-1", 1))

    def test_a_type_no_longer_permitted_offers_the_types_this_account_has(self):
        self.roles["buyer"] |= {"sales.write"}
        receive = self.enterContext(patch.object(intake, "receive"))
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.roles["buyer"].discard("purchase.write")   # 答题中被取消了采购权限
            self.send_image()
        receive.assert_not_called()
        self.assertEqual(self.card(), ("Choose a type first", ["a=mode:sales"]))

    def test_a_stale_button_after_the_type_expired_offers_the_types_again(self):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=erp&s=paid&v=0"})  # 会话已过期（没有方向）时点了旧按钮
        self.assertEqual(self.card(), ("Choose a type first", ["a=mode:purchase"]))

    def received(self):
        """交识别的那几张（`intake.receive` 替身记下的消息号与按的选择，及当时的会话用户）。"""
        calls = []
        self.enterContext(patch.object(intake, "receive", side_effect=lambda **kw: calls.append(
            {"user": frappe.session.user, **kw})))
        return calls

    def test_a_document_before_a_type_is_kept_and_recognised_once_the_choices_are_made(self):
        """12-10 走查 O1：没选类型先发图 → 菜单卡照旧；图留在会话里（不下载、不识别）；点采购后不再问「上传识别 / 手动录入」，
        答完最后一题直接按这组选择交识别，不再请用户上传，回到 Guest。"""
        calls = self.received()
        download = self.enterContext(patch("pearnly_core.line.download_message_content"))
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
            self.assertEqual(self.card(), ("Choose a type first", ["a=mode:purchase"]))
            self.assertEqual(calls, [])
            self.tap({"data": "a=mode:purchase"})
            self.assertTrue(self.buttons()[0]["data"].startswith("a=erp&s=party"))  # 单一公司已选上，跳过上传方式这一问
            self.tap(self.buttons()[2])                        # Acme
            self.tap(self.buttons()[0])                        # Paid
            replies = len(self.replies)
            self.tap(next(b for b in self.buttons() if "transfer" in b["data"]))
        download.assert_not_called()
        self.assertEqual(len(self.replies), replies)  # 没回「请上传 PDF 或图片」：识别完的卡用这次的令牌回
        self.assertEqual([(c["line_message_id"], c["user"], c["sent_by"], c["choices"]["party"], c["choices"]["payment_method"])
                          for c in calls], [("M1", "buyer", "buyer", "SUP-1", "transfer")])
        self.assertEqual(frappe.session.user, "Guest")
        self.assertNotIn("held_files", self.sessions["U1"]["payload"])
        self.assertTrue(line_flow.ready(self.sessions["U1"]["payload"]))

    def test_several_documents_and_a_pdf_sent_first_are_all_recognised_in_order(self):
        calls = self.received()
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
            self.send_image()  # LINE 重送同一条：只留一份
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "file", "id": "M2", "fileName": "bill.pdf"}})
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "image", "id": "M3"}})
            self.tap({"data": "a=mode:purchase"})
            self.tap(self.buttons()[0])                        # From the document
            self.tap(self.buttons()[1])                        # Unpaid
        self.assertEqual([(c["line_message_id"], c["media_type"], c["filename"]) for c in calls],
                         [("M1", "image", "line-M1.jpg"), ("M2", "file", "bill.pdf"), ("M3", "image", "line-M3.jpg")])

    def test_a_document_while_the_upload_way_is_asked_skips_that_question(self):
        """方向已选、停在「上传识别 / 手动录入」时发了图：就是上传识别，直接问下一题；图照样留着。"""
        self.companies = ["CO-1", "CO-2"]
        calls = self.received()
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.assertEqual(self.buttons()[0]["data"], "a=erp&s=entry&v=upload")
            self.send_image()
            self.assertEqual([b["data"] for b in self.buttons()][:2], ["a=erp&s=company&v=CO-1", "a=erp&s=company&v=CO-2"])
            self.tap(self.buttons()[1])                        # Beta
            self.tap(self.buttons()[0])                        # From the document
            self.tap(self.buttons()[1])                        # Unpaid
        self.assertEqual([(c["line_message_id"], c["choices"]["company"]) for c in calls], [("M1", "CO-2")])

    def test_cancel_drops_the_documents_kept_before_the_choices(self):
        calls = self.received()
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
            self.tap({"data": "a=mode:purchase"})
            self.tap(self.buttons()[-1])                       # 【取消】
            self.tap({"data": "a=mode:purchase"})
            self.tap(self.buttons()[0])                        # Upload and recognise（没有留着的文件：照旧问）
            self.tap(self.buttons()[0])
            self.tap(self.buttons()[1])
        self.assertEqual(calls, [])
        self.assertIn("Please upload a PDF or image", self.last_text())

    def test_a_document_does_not_replace_another_flow_s_session(self):
        """会话正归收款（不在等凭证那一步）时发的图：不留、不动收款的会话，照旧回菜单卡。"""
        self.sessions["U1"] = {"state": "erp_collection", "payload": {"step": "invoices"}}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
        self.assertEqual(self.sessions["U1"], {"state": "erp_collection", "payload": {"step": "invoices"}})
        self.assertEqual(self.card(), ("Choose a type first", ["a=mode:purchase"]))

    def test_an_account_without_document_roles_keeps_nothing(self):
        self.roles["buyer"] = {"integration.read", "count.write"}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
        self.assertNotIn("U1", self.sessions)

    def test_kept_documents_are_refused_when_the_type_is_no_longer_permitted_at_upload(self):
        """留着的文件交识别前照旧按此刻的权限判（`intake.receive_line`）：答题中被取消采购权限 → 不识别。"""
        calls = self.received()
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
            self.tap({"data": "a=mode:purchase"})
            self.tap(self.buttons()[0])
            self.roles["buyer"].discard("purchase.write")
            self.tap(self.buttons()[1])                        # Unpaid
        self.assertEqual(calls, [])
        self.assertEqual(self.last_text(), "This account cannot send documents")

    def test_several_companies_are_offered_as_numbered_buttons(self):
        self.companies = ["CO-1", "CO-2"]
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode%3Apurchase"})           # the old menu's encoding
            self.tap({"data": "a=erp&s=entry&v=upload"})
        self.assertEqual([b["label"] for b in self.buttons()], ["1. Alpha", "2. Beta", "Cancel"])

    def test_a_typed_number_picks_that_numbered_choice(self):
        """12-03 线上真机：选公司时打「5」不是选第 5 项，而被当关键字搜、回了另一份「找到 9 个」。列着序号时打数字＝点第几个按钮
        （全角、泰文数字一样认）；超出列表的数字照旧当关键字找。"""
        self.companies = ["CO-1", "CO-2"]

        def say(word):
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "text", "text": word}})

        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            with patch.object(line_flow, "_searchable", return_value=[]) as searched:
                say("2")
            searched.assert_not_called()
            self.assertEqual(self.sessions["U1"]["payload"]["company"], "CO-2")
            self.assertTrue(self.last_text().startswith("Beta\n"))           # 下一问第一行是选中的那家
            with patch.object(line_flow, "_searchable", return_value=[]) as searched:
                say("๙")                                                      # 只有 3 项：不是序号，照旧找
            searched.assert_called_once()
            self.assertNotIn("party", self.sessions["U1"]["payload"])
            kept = dict(self.sessions["U1"]["payload"])
            with patch.object(line_flow, "_searchable", return_value=[("SUP-9", "Ninth", ["01", ""])]):
                say("01")                                                     # 正好是一个编码：按编码认，不当第 1 个（12-29）
            self.assertEqual(self.sessions["U1"]["payload"]["party"], "SUP-9")
            self.sessions["U1"]["payload"] = dict(kept)
            with patch.object(line_flow, "_searchable", return_value=[]):
                say("03")                                                     # 没有这个编码：照旧是第 3 个
            self.assertEqual(self.sessions["U1"]["payload"]["party"], "SUP-1")
            self.sessions["U1"]["payload"] = dict(kept)
            say("３.")
        self.assertEqual(self.sessions["U1"]["payload"]["party"], "SUP-1")

    def test_similar_company_names_stay_distinguishable_within_the_20_character_buttons(self):
        """录制问题 #26：按钮去掉通用词，提问里列出带编号的全名。"""
        self.companies = ["CO-1", "CO-2"]
        names = [("CO-1", "บริษัท เดโม่ เทรดดิ้ง จำกัด"), ("CO-2", "บริษัท เดโม่ เทคโนโลยี จำกัด (มหาชน)")]
        with patch.object(line_flow, "_options", side_effect=lambda step, payload, user:
                          names if step == "company" else self.options(step, payload, user)), \
                patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
        self.assertEqual([b["label"] for b in self.buttons()], ["1. เดโม่ เทรดดิ้ง", "2. เดโม่ เทคโนโลยี", "Cancel"])
        self.assertEqual(self.last_text().splitlines()[1:],
                         ["1. บริษัท เดโม่ เทรดดิ้ง จำกัด", "2. บริษัท เดโม่ เทคโนโลยี จำกัด (มหาชน)"])
        self.assertEqual(line_flow.short_name("Acme Co., Ltd."), "Acme")
        self.assertEqual(line_flow.short_name("บริษัท จำกัด"), "บริษัท จำกัด")

    def test_stale_or_forged_answers_do_not_advance(self):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=paid&v=1"})             # not the current step
            self.assertEqual(self.last_text(), "This option is no longer current")
            self.tap({"data": "a=erp&s=party&v=SUP-404"})      # not an offered value
            self.assertEqual(self.last_text(), "This option is no longer current")
        self.assertNotIn("party", self.sessions["U1"]["payload"])

    def test_unpaid_skips_method(self):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            for data in ("a=mode:purchase", "a=erp&s=entry&v=upload", "a=erp&s=party&v=%40doc", "a=erp&s=paid&v=0"):
                self.tap({"data": data})
        payload = self.sessions["U1"]["payload"]
        self.assertEqual((payload["is_paid"], payload["payment_method"], payload.get("warehouse")), (0, "", None))
        self.assertTrue(line_flow.ready(payload))

    def test_manual_entry_is_a_link_to_the_blank_native_page(self):
        """与卡片「编辑」、菜单「盘点」一样经 LINE 入口：LINE 里未登录时走绑定的 LINE 免密登录。"""
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
        upload, manual, cancel = self.buttons()
        self.assertEqual((upload["label"], upload["data"]), ("Upload and recognise", "a=erp&s=entry&v=upload"))
        self.assertEqual(manual, {"type": "uri", "label": "Enter manually",
                                  "uri": "https://testerp.pearnly.com/api/method/pearnly_core.account.line_login.enter"
                                         "?to=%2Fdesk%2Fpearnly-purchase%2Fnew%3Fentry%3Dmanual"})  # 新建页默认手动录入
        self.assertTrue(cancel["data"].startswith("a=erp&s=cancel&t="))
        with patch("pearnly_core.line_binding.user_of", return_value="seller"):
            self.roles["seller"] = {"sales.write", "integration.read"}
            self.tap({"data": "a=mode:sales"})
        self.assertEqual(self.buttons()[1]["uri"], "https://testerp.pearnly.com/api/method/"
                         "pearnly_core.account.line_login.enter?to=%2Fdesk%2Fpearnly-sales%2Fnew%3Fentry%3Dmanual")

    def test_role_and_binding_are_checked_before_any_step(self):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:sales"})
        self.assertEqual(self.last_text(), "This account cannot send documents")
        with patch("pearnly_core.line_binding.user_of", return_value=None):
            self.tap({"data": "a=mode:purchase"})
        self.assertEqual(self.last_text(), "Bind this account first")
        self.assertNotIn("U1", self.sessions)

    def test_cancel_clears_the_choices(self):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap(self.buttons()[-1])
        self.assertNotIn("U1", self.sessions)
        self.assertEqual(self.last_text(), "Cancelled")

    def test_buttons_of_an_earlier_question_do_not_change_or_drop_the_current_choice(self):
        """D-42（12-23）：上一轮、前几步那几条上的按钮（含【取消】，含这版之前没带号的）：已选的不变，先发的、还没识别的文件不丢，当前这一步
        再问一次；眼前那条上的照常。"""
        self.companies = ["CO-1", "CO-2"]
        self.received()
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            old = [button for button in self.buttons() if button["type"] == "postback"]
            self.send_image()                                  # 先发的文件留着：不再问「上传识别 / 手动录入」，直接问公司
            self.tap({"data": "a=mode:purchase"})
            old += self.buttons()
            self.tap(self.buttons()[1])                        # Beta
            state = {key: value for key, value in self.sessions["U1"]["payload"].items() if key != "turn"}
            self.assertIn("held_files", state)
            for button in [*old, {"data": "a=erp&s=cancel"}]:
                self.tap(button)
                self.assertEqual(self.replies[-1][0]["text"].splitlines()[0] if "cancel" not in button["data"]
                                 else self.replies[-2][0]["text"], "This option is no longer current")
                self.assertEqual({key: value for key, value in self.sessions["U1"]["payload"].items() if key != "turn"}, state)
            self.tap(self.buttons()[-1])                       # 重新问的那条上的【取消】照常
        self.assertNotIn("U1", self.sessions)

    def test_collection_events_go_to_the_collection_flow_before_other_typed_words(self):
        """收款（11-11）：按钮 ``a=col``、停在收款里打的字（含「1」这种金额，不当成选采购）、等凭证时发的图都交给 `line_collection`。"""
        from pearnly_erp_portal.integrations import line_collection

        self.roles["buyer"] = {"purchase.write", "integration.read", "collection.write"}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"), \
                patch.object(line_collection, "answer") as answer, \
                patch.object(line_collection, "text", return_value=True) as typed, \
                patch.object(line_collection, "wants_voucher", return_value=True), \
                patch.object(line_collection, "receive_voucher") as voucher:
            handlers.handle({"type": "postback", "source": {"userId": "U1"}, "replyToken": "r", "webhookEventId": "E1",
                             "postback": {"data": "a=col&s=start"}})
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r", "webhookEventId": "E2",
                             "message": {"type": "text", "text": "1"}})
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "image", "id": "M1"}})
            # 收款日期那一步的日历（12-16）：选的日期在 postback.params.date，一并交给收款
            handlers.handle({"type": "postback", "source": {"userId": "U1"}, "replyToken": "r", "webhookEventId": "E3",
                             "postback": {"data": "a=col&s=pick", "params": {"date": "2026-10-03"}}})
        self.assertEqual(answer.call_args_list, [call("U1", "buyer", "a=col&s=start", "r", "E1", picked=""),
                                                 call("U1", "buyer", "a=col&s=pick", "r", "E3", picked="2026-10-03")])
        typed.assert_called_once_with("U1", "buyer", "1", "r", "E2")
        voucher.assert_called_once()
        self.assertNotIn("U1", self.sessions)  # 没有进采购的选择

    def test_a_document_before_a_type_offers_collections_to_collectors(self):
        """还没选类型就发文件：标题为「请先选择类型」的菜单卡，项按岗位（收款员只有收款；用户 11-25 批，12-01 起回卡片）。"""
        self.roles["buyer"] = {"integration.read", "collection.write"}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
        self.assertEqual(self.card(), ("Choose a type first", ["a=col&s=start"]))
        self.assertNotIn("U1", self.sessions)  # 只有收款：不留文件（收款有自己的会话，留了也用不上）

    def test_a_document_from_an_account_without_document_roles_is_refused_without_the_card(self):
        """审查 12-01：只有盘点岗位的账号没有可选的类型，发图回「此账号不能发送单据」，不出标题为「请先选择类型」的卡。"""
        self.roles["buyer"] = {"integration.read", "count.write"}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.send_image()
        self.assertEqual(self.replies[-1], [{"type": "text", "text": "This account cannot send documents"}])

    def test_unfollow_unbinds_and_resyncs_the_menu(self):
        """删除 / 屏蔽官方号：解绑这个 LINE、按权限重挂菜单，不回消息（与 Cowork 同一做法）。"""
        self.enterContext(patch("pearnly_core.line.user_language", return_value="th"))
        with patch("pearnly_core.line_binding.unbind") as unbind, \
                patch("pearnly_erp_portal.integrations.line_menu.request_sync") as sync:
            self.assertTrue(handlers.handle({"type": "unfollow", "source": {"userId": "U1"}}))
        unbind.assert_called_once_with("U1")
        sync.assert_called_once_with("U1")
        self.assertEqual(self.replies, [])


class BookFirst(Base):
    """选完公司就问同期几本账套写进哪本（用户 12-18：识别后不再出账套题）；一本 / 已选过 / 跨年各一本不问（`express.book_choice`）。"""

    BOOKS = [{"code": "K1", "name": "69TESTA · S:\\2569\\EXP69\\69TESTA", "short": "69TESTA"},
             {"code": "K2", "name": "69TESTB · S:\\2569\\EXP69\\69TESTB", "short": "69TESTB"}]

    options, tap = Flow.options, Flow.tap

    def setUp(self):
        super().setUp()
        self.companies = ["CO-1"]
        self.enterContext(patch("pearnly_erp_portal.masters.company.allowed_companies",
                                side_effect=lambda user=None: list(self.companies)))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))
        self.chosen = []
        self.enterContext(patch("pearnly_erp_portal.express.book_choice.choose",
                                side_effect=lambda company, key, day: self.chosen.append((company, key, day)) or {"chosen": key}))
        self.enterContext(patch.object(line_flow, "_options", side_effect=lambda step, payload, user:
                                       list(payload["books"].items()) if step == "book" else self.options(step, payload, user)))
        self.roles["buyer"] = {"purchase.write", "integration.read"}

    def say(self, word):
        handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                         "message": {"type": "text", "text": word}})

    def test_several_books_are_asked_right_after_the_company_and_remembered(self):
        self.book_question = {"subject": "year:2025-12-21", "options": self.BOOKS}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})       # 只有一家公司：直接到账套
            self.assertEqual(self.last_text().splitlines(), ["Choose the account set", "1. " + self.BOOKS[0]["name"],
                                                             "2. " + self.BOOKS[1]["name"]])
            self.assertEqual([b["label"] for b in self.buttons()], ["1", "2", "Cancel"])  # 只放序号（真机 12-18，同 Cowork）
            self.tap(self.buttons()[1])
            self.assertEqual(self.chosen, [("CO-1", "K2", "2026-12-18")])  # 记进「公司 × 会计年度」那份记忆
            self.book_question = None                                    # 记住了：之后再看这家不用问
            self.assertEqual(self.buttons()[0]["label"], "1. From the document")   # 接着问对方
            self.tap(self.buttons()[2])
            self.tap(self.buttons()[1])                                  # Unpaid
        payload = self.sessions["U1"]["payload"]
        self.assertEqual((payload["book"], payload["party"]), ("K2", "SUP-1"))
        self.assertTrue(line_flow.ready(payload))

    def test_the_choice_is_made_as_the_bound_user_not_guest(self):
        """真机 12-18：记住的账套 ``chosen_by`` 记成了 Guest（webhook 是 Guest）。上传前那几步整体以绑定的账号做（同收款 `acting`、
        识别后的题 `_as`），做完还原成 Guest；记住时会话用户是他。"""
        self.book_question = {"subject": "year:2025-12-21", "options": self.BOOKS}
        seen = []
        with patch("pearnly_erp_portal.express.book_choice.choose",
                   side_effect=lambda company, key, day: seen.append(frappe.session.user) or {"chosen": key}), \
                patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.tap(self.buttons()[0])                                   # 按钮
            self.assertEqual(seen, ["buyer"])
            self.sessions.clear()
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.say("1")                                                 # 打序号
        self.assertEqual(seen, ["buyer", "buyer"])
        self.assertEqual(frappe.session.user, "Guest")                    # 做完还原

    def test_one_book_or_already_chosen_is_not_asked(self):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
        self.assertEqual(self.buttons()[0]["label"], "1. From the document")
        self.assertNotIn("books", self.sessions["U1"]["payload"])
        self.assertEqual(self.chosen, [])

    def test_an_old_button_or_a_book_not_offered_is_refused(self):
        self.book_question = {"subject": "year:2025-12-21", "options": self.BOOKS}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.tap({"data": "a=erp&s=book&v=K9"})
            self.assertEqual(self.last_text(), "This option is no longer current")
            self.tap({"data": "a=erp&s=party&v=SUP-1"})                # 跳过账套那一步的旧按钮
            self.assertEqual(self.last_text(), "This option is no longer current")
        self.assertEqual(self.chosen, [])
        self.assertNotIn("book", self.sessions["U1"]["payload"])

    def test_a_book_typed_by_its_folder_name_is_chosen_and_one_typed_wrong_asks(self):
        self.book_question = {"subject": "year:2025-12-21", "options": self.BOOKS}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.say("69testb")                                          # 打账套目录名（不分大小写）＝选这本
        self.assertEqual(self.chosen, [("CO-1", "K2", "2026-12-18")])
        self.assertEqual(self.buttons()[0]["label"], "1. From the document")

    def test_typing_a_book_name_at_the_company_step_chooses_that_book(self):
        """选公司时打的是这家同期几本里某一本的目录名：用户已点名这本，直接记住、不再问（主会话 12-18）。"""
        self.companies = ["CO-1", "CO-2"]
        self.book_question = {"subject": "year:2025-12-21", "options": self.BOOKS}
        rows = [("CO-1", "Alpha", ["CO-1", "69TESTA", "K1", "69TESTB", "K2"]), ("CO-2", "Beta", ["CO-2"])]
        real = line_flow._searchable
        with patch.object(line_flow, "_searchable", side_effect=lambda step, payload, user, text:
                          rows if step == "company" else real(step, payload, user, text)), \
                patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.say("69TESTA")
        payload = self.sessions["U1"]["payload"]
        self.assertEqual((payload["company"], payload["book"]), ("CO-1", "K1"))
        self.assertEqual(self.chosen, [("CO-1", "K1", "2026-12-18")])
        self.assertEqual(self.buttons()[0]["label"], "1. From the document")   # 没再问账套

    def test_a_book_name_matching_several_companies_is_chosen_once_one_of_them_is_picked(self):
        """真机 12-18 第 5 步：打的账套名 TEST2 对上两家公司 → 列出两家；选了其中一家（点按钮或打序号），这家名为 TEST2 的账套唯一 →
        直接当选定、不再问；那家名为该词的账套不止一本时照旧问。"""
        self.companies = ["CO-1", "CO-2"]
        books = [{"code": "K1", "name": "TEST · C:\\PearnlyExpress\\69EXP\\TEST", "short": "TEST"},
                 {"code": "K2", "name": "TEST2 · S:\\2569\\EXP69\\TEST2", "short": "TEST2 2569"}]
        self.book_question = {"subject": "year:2025-12-21", "options": books}
        rows = [("CO-1", "Pearnly", ["CO-1", "TEST", "K1", "TEST2", "K2"]), ("CO-2", "Other", ["CO-2", "TEST2", "K9"])]
        real = line_flow._searchable
        for choose in ({"data": "a=erp&s=company&v=CO-1"}, "1"):
            self.sessions.clear()
            self.chosen.clear()
            with patch.object(line_flow, "_searchable", side_effect=lambda step, payload, user, text:
                              rows if step == "company" else real(step, payload, user, text)), \
                    patch("pearnly_core.line_binding.user_of", return_value="buyer"):
                self.tap({"data": "a=mode:purchase"})
                self.tap({"data": "a=erp&s=entry&v=upload"})
                self.say("TEST2")
                self.assertIn("Found 2. Tap the number to choose:", self.last_text())
                self.tap(choose) if isinstance(choose, dict) else self.say(choose)
            payload = self.sessions["U1"]["payload"]
            self.assertEqual((payload["company"], payload.get("book")), ("CO-1", "K2"), choose)
            self.assertEqual(self.chosen, [("CO-1", "K2", "2026-12-18")])
            self.assertEqual(self.buttons()[0]["label"], "1. From the document")   # 没再问账套
        # 那家里叫 TEST 的有两本（C 盘副本与 S 盘）：不唯一，照旧问
        self.sessions.clear()
        self.chosen.clear()
        twins = [dict(books[0]), {"code": "K3", "name": "TEST · S:\\2569\\EXP69\\TEST", "short": "TEST 2569"}]
        self.book_question = {"subject": "year:2025-12-21", "options": twins}
        rows = [("CO-1", "Pearnly", ["CO-1", "TEST", "K1", "K3"]), ("CO-2", "Other", ["CO-2", "TEST"])]
        with patch.object(line_flow, "_searchable", side_effect=lambda step, payload, user, text:
                          rows if step == "company" else real(step, payload, user, text)), \
                patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.say("TEST")
            self.tap({"data": "a=erp&s=company&v=CO-1"})
        self.assertEqual(self.chosen, [])
        self.assertEqual(self.last_text().splitlines()[0], "Choose the account set")

    def _remembered_test_then_typed(self, word):
        """公司 Pearnly 同期挂 TEST / TEST2、已记住 TEST（不再问账套）；选公司那步打 ``word``，列出两家后点 Pearnly。"""
        self.companies = ["CO-1", "CO-2"]
        books = [{"code": "K1", "name": "TEST · S:\\2569\\EXP69\\TEST", "short": "TEST"},
                 {"code": "K2", "name": "TEST2 · S:\\2569\\EXP69\\TEST2", "short": "TEST2"}]
        self.book_question = None                                          # 已记住：不问
        self.same_books = {"subject": "year:2025-12-21", "options": books, "chosen": "K1"}
        rows = [("CO-1", "Pearnly", ["CO-1", "TEST", "K1", "TEST2", "K2"]), ("CO-2", "Other", ["CO-2", "TEST", "TEST2"])]
        real = line_flow._searchable
        self.sessions.clear()
        self.chosen.clear()
        with patch.object(line_flow, "_searchable", side_effect=lambda step, payload, user, text:
                          rows if step == "company" else real(step, payload, user, text)), \
                patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.say(word)
            self.tap({"data": "a=erp&s=company&v=CO-1"})
        return self.sessions["U1"]["payload"]

    def test_a_typed_book_other_than_the_remembered_one_is_used_and_remembered(self):
        """12-19 真机：Pearnly 已记住 TEST，选公司那步打「TEST2」→ 点 Pearnly，原来照记住的 TEST 往下走（录错账套）。打的字唯一命中
        同期另一本：用打的这本、照「问一次记住」换记忆；第一行写「公司名 · 这本」。"""
        payload = self._remembered_test_then_typed("TEST2")
        self.assertEqual(payload.get("book"), "K2")
        self.assertEqual(self.chosen, [("CO-1", "K2", "2026-12-18")])
        self.assertEqual(self.buttons()[0]["label"], "1. From the document")   # 接着问对方
        with patch("frappe.db.get_value", return_value="Pearnly"):
            self.assertEqual(line_flow.company_line("CO-1", "K2"), "Pearnly · TEST2")

    def test_typing_the_remembered_book_or_a_word_in_both_changes_nothing(self):
        payload = self._remembered_test_then_typed("TEST")                 # 就是记住的那本
        self.assertEqual((payload.get("book"), self.chosen), (None, []))
        payload = self._remembered_test_then_typed("TES")                  # 两本都含：不唯一，不换
        self.assertEqual((payload.get("book"), self.chosen), (None, []))

    def test_with_one_book_in_the_period_the_company_line_is_just_the_name(self):
        """同期只有一本（含跨年几本，`same_period` 回 None）：第一行、汇总照旧只写公司名，不添账套名。"""
        self.same_books = None
        with patch("frappe.db.get_value", return_value="Pearnly"):
            self.assertEqual(line_flow.company_line("CO-1"), "Pearnly")
        self.same_books = {"subject": "year:2025-12-21", "chosen": "K1",
                           "options": [{"code": "K1", "name": "TEST", "short": "TEST"},
                                       {"code": "K2", "name": "TEST2", "short": "TEST2"}]}
        with patch("frappe.db.get_value", return_value="Pearnly"):
            self.assertEqual(line_flow.company_line("CO-1"), "Pearnly · TEST")        # 没给：按记住的
            self.assertEqual(line_flow.company_line("CO-1", "K2"), "Pearnly · TEST2")

    def test_more_than_twelve_books_are_found_by_typing_not_cut(self):
        many = [{"code": f"K{i}", "name": f"69BOOK{i:02d}", "short": f"69BOOK{i:02d}"} for i in range(1, 15)]
        self.book_question = {"subject": "year:2025-12-21", "options": many}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.assertEqual(self.last_text().splitlines(), ["Choose the account set",
                                                             "Type the account set name or folder name to find it"])
            self.say("69BOOK14")                                         # 第 14 本：不截断，打名称照样选得到
        self.assertEqual(self.chosen, [("CO-1", "K14", "2026-12-18")])

    def test_without_the_write_right_the_book_is_not_remembered(self):
        self.book_question = {"subject": "year:2025-12-21", "options": self.BOOKS}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.tap({"data": "a=mode:purchase"})
            self.tap({"data": "a=erp&s=entry&v=upload"})
            self.roles["buyer"] = {"integration.read"}
            with self.assertRaises(frappe.ValidationError):
                line_flow.answer("U1", "buyer", "a=erp&s=book&v=K1", "r")
        self.assertEqual(self.chosen, [])


class Documents(Base):
    def setUp(self):
        super().setUp()
        # 会话已过期时识别完照旧直接出卡；出卡前核「写不了、又没得选」与要人处理的原因（`intake.card_notes`）这里没有可判的
        self.enterContext(patch.object(intake, "card_notes", return_value=("", "", None)))

    def event(self):
        return {"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                "message": {"type": "image", "id": "M1"}}

    def test_document_before_choices_is_refused_without_download(self):
        download = self.enterContext(patch("pearnly_core.line.download_message_content"))
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            handlers.handle(self.event())
        # 用户 11-25 批：「请先选择类型」带与菜单同一组项（按这个账号的权限：这里只有采购）；12-01 起是菜单卡，不再是文字 + 快捷回复
        self.assertEqual(self.card(), ("Choose a type first", ["a=mode:purchase"]))
        download.assert_not_called()

    def test_the_type_buttons_follow_the_accounts_permissions(self):
        self.roles["buyer"] |= {"sales.write", "collection.write"}
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            handlers.handle(self.event())
        self.assertEqual(self.card(), ("Choose a type first", ["a=mode:purchase", "a=mode:sales", "a=col&s=start"]))

    def test_ready_document_is_received_as_the_bound_user_and_guest_restored(self):
        self.sessions["U1"] = {"state": line_flow.STATE, "payload": {"direction": "purchase", "entry": "upload", "company": "CO-1",
            "party": "@doc", "is_paid": 0, "payment_method": "", "item_kind": "service"}}
        download = self.enterContext(patch("pearnly_core.line.download_message_content", return_value=b"file"))
        seen = {}
        receive = self.enterContext(patch.object(intake, "receive",
                                    side_effect=lambda **kw: seen.update(user=frappe.session.user, **kw)))
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            handlers.handle(self.event())
        receive.assert_called_once()
        self.assertEqual((seen["user"], seen["sent_by"], seen["choices"]["company"]), ("buyer", "buyer", "CO-1"))
        self.assertEqual(frappe.session.user, "Guest")
        # 回调里不下载（09-25 发图 499）：只登记排队，识别任务里再取。
        download.assert_not_called()
        self.assertEqual((seen["content"], seen["line_message_id"]), (None, "M1"))

    def test_the_recognition_job_fetches_the_document_once(self):
        from pearnly_core import line

        doc = _doc(status=intake.QUEUED, language="th", source_file_name=None, source_file=None, line_message_id="M1")
        # 与 Frappe `Document.update(d)` 同一签名（传字典）：09-26 用关键字参数写错，测试替身没拦住。
        doc.update = lambda values: [setattr(doc, key, value) for key, value in values.items()]
        doc.get = lambda key, default=None: getattr(doc, key, default)
        doc.save = lambda **kw: None
        doc.reload = lambda: None
        stored = SimpleNamespace(name="FILE-9", file_url="/private/files/x.jpg")
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda *a, **kw: doc if a and a[0] == intake.DOCTYPE
                                       else SimpleNamespace(insert=lambda **k: stored), create=True))
        self.enterContext(patch("pearnly_core.line_binding.user_of", return_value="buyer"))
        download = self.enterContext(patch.object(line, "download_message_content", return_value=b"img"))
        seen = {}
        self.enterContext(patch.object(intake, "_recogniser", return_value=SimpleNamespace(
            recognise=lambda files, **kw: seen.setdefault("files", files) and {"lines": []})))
        self.enterContext(patch.object(intake, "totals", return_value={}))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_cards.preview", return_value={}))
        intake.run("LI-1", "U1", filename="line-M1.jpg")
        download.assert_called_once_with("M1", max_bytes=intake.MAX_BYTES)
        self.assertEqual((doc.source_file_name, seen["files"]), ("FILE-9", [{"file": "FILE-9", "kind": "bill"}]))

    def test_each_document_in_a_file_gets_its_own_record_and_card(self):
        from pearnly_core import line

        doc = _doc(status=intake.QUEUED, language="th")
        doc.reload = lambda: None
        doc.save = lambda **kw: None
        inserted = []

        def get_doc(value, name=None, **kwargs):
            if isinstance(value, dict) and value.get("doctype") == "File":
                return SimpleNamespace(insert=lambda **kw: SimpleNamespace(name="FILE-X", file_url="/private/files/x.jpg"))
            if isinstance(value, dict):
                return SimpleNamespace(insert=lambda **kw: inserted.append(value) or SimpleNamespace(
                    **value, get=value.get, name=f"NEW-{len(inserted)}"))
            if value == "File":
                return SimpleNamespace(get_content=lambda encodings=None: b"img", file_name="a.jpg")
            return doc

        self.enterContext(patch.object(frappe, "get_doc", side_effect=get_doc, create=True))
        self.enterContext(patch("pearnly_core.line_binding.user_of", return_value="buyer"))
        self.enterContext(patch.object(intake, "totals", return_value={}))
        self.enterContext(patch.object(intake, "_recogniser", return_value=SimpleNamespace(
            recognise=lambda files, **kw: {"doc_no": "A", "lines": [], "additional": [{"doc_no": "B", "lines": []},
                                                                                 {"doc_no": "C", "lines": []}]})))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_cards.preview",
                                side_effect=lambda card, data, totals: data["doc_no"]))
        intake.run("LI-1", "U1")
        siblings = [row for row in inserted if row.get("doctype") == intake.DOCTYPE]
        self.assertEqual([json.loads(row["result"])["doc_no"] for row in siblings], ["B", "C"])
        self.assertEqual({row["status"] for row in siblings}, {intake.READY})
        self.assertEqual(self.replies[-1], ["A", "B", "C"])
        self.assertNotIn("additional", json.loads(doc.result))

    def test_a_document_that_cannot_be_fetched_fails_and_says_so(self):
        from pearnly_core import line

        doc = _doc(status=intake.QUEUED, language="th", source_file_name=None, line_message_id="M1")
        self.enterContext(patch.object(frappe, "get_doc", return_value=doc, create=True))
        self.enterContext(patch("pearnly_core.line_binding.user_of", return_value="buyer"))
        self.enterContext(patch.object(line, "download_message_content", side_effect=RuntimeError("expired")))
        self.enterContext(patch.object(frappe, "log_error", create=True))
        dropped = self.enterContext(patch.object(intake, "_drop"))
        self.assertEqual(intake.run("LI-1", "U1"), {"failed": "download_failed", "notified": True})
        dropped.assert_called_once_with(doc, intake.FAILED, "download_failed")
        self.assertEqual(self.last_text(), "Could not store this document")

    def _run_line_file(self, size, declared=True):
        """识别任务从 LINE 取一份 `size` 字节的文件：返回 (run 的结果, 存下的字节数或 None, 失败原因或 None)。"""
        doc = _doc(status=intake.QUEUED, language="th", source_file_name=None, source_file=None, line_message_id="M1")
        doc.update = lambda values: [setattr(doc, key, value) for key, value in values.items()]
        doc.get = lambda key, default=None: getattr(doc, key, default)
        doc.save = lambda **kw: None
        doc.reload = lambda: None
        stored = []
        self.enterContext(patch.object(frappe, "get_doc", return_value=doc, create=True))
        self.enterContext(patch("pearnly_core.line_binding.user_of", return_value="buyer"))
        self.enterContext(patch("pearnly_core.line.requests.get", return_value=_Media(size, declared)))
        self.enterContext(patch("pearnly_core.line._headers", return_value={}))
        self.enterContext(patch.object(intake, "_store", side_effect=lambda content, name: stored.append(len(content))
                                       or SimpleNamespace(name="FILE-9", file_url="/private/files/x.pdf")))
        self.enterContext(patch.object(intake, "_recogniser", return_value=SimpleNamespace(
            recognise=lambda files, **kw: {"lines": []})))
        self.enterContext(patch.object(intake, "totals", return_value={}))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_cards.preview", return_value={}))
        logged = self.enterContext(patch.object(frappe, "log_error", create=True))
        dropped = self.enterContext(patch.object(intake, "_drop"))
        outcome = intake.run("LI-1", "U1", filename="line-M1.pdf")
        reason = dropped.call_args.args[2] if dropped.called else None
        return outcome, (stored[0] if stored else None), reason, logged

    def test_a_line_file_of_exactly_the_shared_upload_limit_is_stored(self):
        # 11-11：与网页、CC 对话、CC 桌面版文件夹同一个上限（原来按下载函数默认的 20MB）
        self.assertEqual(intake.MAX_BYTES, 44 * 1024 * 1024)
        outcome, stored, reason, _logged = self._run_line_file(intake.MAX_BYTES)
        self.assertEqual((stored, reason), (intake.MAX_BYTES, None), outcome)

    def test_a_line_file_over_the_limit_fails_and_says_how_large(self):
        # 原来 20MB 起只回「没能保存这份文件」；现在超 44MB 回四语词条 upload.tooLarge，记 too_large，不记错误日志
        for declared in (True, False):
            with self.subTest(declared=declared):
                self.replies.clear()
                outcome, stored, reason, logged = self._run_line_file(intake.MAX_BYTES + 1, declared)
                self.assertEqual((outcome, stored, reason), ({"failed": "too_large", "notified": True}, None, "too_large"))
                logged.assert_not_called()
                self.assertEqual(self.last_text(), "upload.tooLarge")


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


def _raise(message, exc=Exception):
    raise exc(message)


def _doc(**values):
    base = dict(name="LI-1", direction="purchase", company="CO-1", party="SUP-1", is_paid=1,
                payment_method="transfer", item_kind="goods", warehouse="WH-1", status="ready",
                purchase=None, sales_document=None, line_user_id="U1", source_file_name="FILE-1", sent_by="buyer", source_file="/private/files/a.jpg",
                result=json.dumps({"doc_no": "INV-1", "doc_date": "2026-09-25", "supplier_name": "Acme",
                                   "lines": [{"description": "Soap", "qty": 2, "unit_price": 10}]}))
    base.update(values)
    return SimpleNamespace(**base, get=lambda key, default=None: base.get(key, default))


class Payload(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(intake, "_file_name", return_value="FILE-1"))

    def test_purchase_payload_uses_the_chosen_masters_and_stock_choice(self):
        payload = intake.build_payload(_doc())
        self.assertEqual((payload["company"], payload["supplier"], payload["is_paid"], payload["payment_method"]),
                         ("CO-1", "SUP-1", 1, "transfer"))
        self.assertEqual((payload["update_stock"], payload["auto_create_product"]), (1, 1))
        self.assertEqual(payload["lines"][0]["item_type"], "goods")
        self.assertEqual(payload["lines"][0]["warehouse"], "WH-1")
        self.assertEqual(payload["attachments"], [{"file": "FILE-1", "kind": "bill"}])
        self.assertNotIn("company", json.loads(_doc().result))  # OCR never chooses the company

    def test_purchase_from_document_and_service_does_not_touch_stock(self):
        payload = intake.build_payload(_doc(party="@doc", item_kind="service", warehouse=None))
        self.assertNotIn("supplier", payload)
        self.assertEqual(payload["supplier_name"], "Acme")
        self.assertEqual((payload["update_stock"], payload["lines"][0]["item_type"]), (0, "service"))
        self.assertNotIn("warehouse", payload["lines"][0])

    def test_fallback_parties_ignore_the_document_party(self):
        purchase = intake.build_payload(_doc(party="@any", result=json.dumps({"doc_no": "INV-1",
            "supplier_name": "Shop", "supplier_tax_id": "0105", "lines": []})))
        self.assertEqual((purchase["supplier_name"], "supplier" in purchase, "supplier_tax_id" in purchase),
                         ("General supplier", False, False))
        sales = intake.build_payload(_doc(direction="sales", party="@any", result=json.dumps(
            {"buyer_name": "Somchai", "address": "Bangkok", "lines": []})))
        self.assertEqual((sales["buyer_name"], sales["party_type"], "customer" in sales, "address" in sales),
                         ("Walk-in customer", "anonymous", False, False))

    def test_sales_payload_is_unpaid_and_a_receipt_without_a_customer_is_a_walk_in_sale(self):
        doc = _doc(direction="sales", party="@doc", is_paid=0, payment_method="",
                   result=json.dumps({"doc_date": "2026-09-25", "lines": [{"description": "Soap", "qty": 1, "unit_price": 5}]}))
        payload = intake.build_payload(doc)
        self.assertEqual((payload["is_paid"], payload["paid_amount"], payload["buyer_name"]), (0, 0, "Walk-in customer"))
        self.assertEqual(payload["lines"][0]["warehouse"], "WH-1")


    def test_old_records_with_printed_spellings_post_as_numbers_and_keep_the_percentage_discount(self):
        # 主会话 11-19：「1,234.50」的数量 / 单价 / 凑整入账报值无效；销售的「฿」单价、整单折扣静默变 0；识别出的百分比折扣被丢掉
        purchase = intake.build_payload(_doc(party="@doc", item_kind="service", warehouse=None, result=json.dumps(
            {"doc_no": "INV-1", "supplier_name": "Acme", "rounding": "(0.25)", "wht_rate": "3%",
             "lines": [{"description": "A", "qty": "1,234.50", "unit_price": "1,234.50", "vat_rate": "7%"}]})))
        line = purchase["lines"][0]
        self.assertEqual((line["qty"], line["unit_price"], line["vat_rate"], purchase["rounding"], purchase["wht_rate"]),
                         (1234.5, 1234.5, 7.0, -0.25, 3.0))
        sales = intake.build_payload(_doc(direction="sales", party="@any", result=json.dumps(
            {"vat_rate": "7%", "header_discount": "฿50",
             "lines": [{"description": "Soap", "qty": "1,000", "unit_price": "฿5", "discount_pct": "10%"}]})))
        line = sales["lines"][0]
        self.assertEqual((line["qty"], line["unit_price"], line["discount_pct"], sales["header_discount"], sales["vat_rate"]),
                         (1000.0, 5.0, 10.0, 50.0, 7.0))

    def test_paid_sales_takes_the_document_date_and_vat_mode(self):
        # 定·09-25：付款日期取单据日期（09-26 实测记成了当天）；含税小票不再加一次 VAT。
        doc = _doc(direction="sales", party="@any", payment_method="cash", result=json.dumps(
            {"doc_date": "2026-05-27", "price_includes_vat": True,
             "lines": [{"description": "Tweezers", "qty": 1, "unit_price": 79}]}))
        payload = intake.build_payload(doc)
        self.assertEqual((payload["payment_date"], payload["price_includes_vat"]), ("2026-05-27", True))

    def test_a_ticket_unit_the_item_does_not_have_stays_until_someone_says_how_to_record_it(self):
        """12-23 D-39：票面单位不在物料单位表里，不替人换（12-14 曾换成基本单位、数量照原样：2 打写成 2 个）。没答过照票面留着；答了按哪个
        单位记就写那个单位；填了换算的仍写票面单位（库存与写账件按换算算）。在单位表里的、新物料的照旧。"""
        product = SimpleNamespace(name="P-1", base_unit="แพค", unit="แพค", units=[SimpleNamespace(unit_name="กล่อง")])
        self.enterContext(patch.object(frappe.db, "exists", create=True, side_effect=lambda doctype, name=None: name == "P-1"))
        self.enterContext(patch.object(frappe, "get_doc", create=True, side_effect=lambda doctype, name: product))
        chosen = json.dumps({"lines": [{"item_type": "goods", "product": "P-1", "decided": True},
                                       {"item_type": "goods", "product": "P-1", "decided": True},
                                       {"item_type": "goods", "product": None, "new": True, "decided": True}],
                             "warehouse": "WH-1"})
        rows = [{"description": "Paper A4", "qty": 3, "unit": "รีม", "unit_price": 10},
                {"description": "Paper A4 box", "qty": 1, "unit": "กล่อง", "unit_price": 50},
                {"description": "New thing", "qty": 2, "unit": "ชิ้น", "unit_price": 5}]
        for direction, face in (("purchase", {"supplier_name": "Acme"}), ("sales", {"buyer_name": "Big C"})):
            for told, wanted in (("", "รีม"), ("แพค", "แพค"), ("factor:5", "รีม"), ("factor:0", "รีม"), ("โหล", "รีม")):
                doc = _doc(direction=direction, party="@doc", line_choices=chosen,
                           result=json.dumps({**face, "doc_no": "INV-1", "doc_date": "2026-12-14", "lines": rows}))
                with self.subTest(direction=direction, told=told), \
                        patch("pearnly_erp_portal.products.ticket_units.answer_of", return_value=told):
                    lines = intake.build_payload(doc)["lines"]
                    self.assertEqual([(line.get("unit"), line.get("qty")) for line in lines], [(wanted, 3), ("กล่อง", 1), ("ชิ้น", 2)])

    def test_every_way_a_ticket_is_handed_in_builds_its_lines_through_the_one_payload(self):
        """问题 D 的换法只在 `build_payload` 一处：LINE 复核卡保存（`save_card`）、LINE「编辑」打开网页（`open_for_edit`）、CC 引导直写 / 代录交单
        （`submit_chat`）都从它取行，四条路同一个结果；人在网页上自己选单位（`submit` 交来的表单）不经它，照旧严格。"""
        import ast
        import inspect

        tree = ast.parse(inspect.getsource(intake))
        calls = {node.name: {sub.func.id for sub in ast.walk(node) if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)}
                 for node in tree.body if isinstance(node, ast.FunctionDef)}
        for name in ("save_card", "open_for_edit", "submit_chat"):
            self.assertIn("build_payload", calls[name], name)
        self.assertIn("_build_payload", calls["build_payload"])  # 部门在外层带上，取行仍只有里面这一处
        self.assertIn("_ticket_units", calls["_build_payload"])
        self.assertFalse({"build_payload", "_build_payload"} & calls["submit"])

    def test_fallback_names_are_stored_in_the_channel_language(self):
        seen = []
        self.enterContext(patch.object(intake, "channel_language", return_value="th"))
        self.enterContext(patch.object(intake, "_", lambda text, lang=None: seen.append(lang) or text))
        intake.build_payload(_doc(direction="sales", party="@any", result=json.dumps({"lines": []})))
        self.assertEqual(seen, ["th"])


class ChosenPayload(Base):
    """11-06 按行选物料与库存：识别后每行的选择存在票上（`line_items`），建单按行带上入库与否、物料、新建、仓位；
    有入库行才带单头仓；不再交整张的 update_stock / auto_create_product。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(intake, "_file_name", return_value="FILE-1"))

    def chosen(self, direction="purchase"):
        rows = [{"description": "Soap", "qty": 2, "unit_price": 10}, {"description": "Freight", "qty": 1, "unit_price": 50},
                {"description": "New box", "qty": 1, "unit_price": 5}]
        choices = {"warehouse": "WH-2", "location_asked": True, "lines": [
            {"item_type": "goods", "product": "P-SOAP", "location": "A1", "decided": True, "new": False},
            {"item_type": "service", "product": None, "location": None, "decided": True, "new": False},
            {"item_type": "goods", "product": None, "location": None, "decided": True, "new": True}]}
        return _doc(direction=direction, item_kind=None, warehouse=None, line_choices=json.dumps(choices),
                    result=json.dumps({"doc_no": "INV-1", "doc_date": "2026-09-25", "supplier_name": "Acme", "lines": rows}))

    def test_purchase_lines_carry_each_choice(self):
        payload = intake.build_payload(self.chosen())
        # 改版前存下的票（11-19 以前）行上带着仓位：不再交给提交（库存只到仓库）
        self.assertEqual([(row["item_type"], row.get("product"), row.get("new_item"), row.get("location"))
                          for row in payload["lines"]],
                         [("goods", "P-SOAP", None, None), ("service", None, None, None), ("goods", None, 1, None)])
        self.assertEqual(payload["warehouse"], "WH-2")
        self.assertNotIn("update_stock", payload)
        self.assertNotIn("auto_create_product", payload)

    def made(self, *rows):
        """收票以后别的票随单建出的物料（`selection.made_since`）。"""
        self.enterContext(patch("pearnly_erp_portal.masters.selection.made_since",
                                side_effect=lambda company, since, mine=(): list(rows) if since == "2026-12-25 00:10:00" else []))

    def test_new_goes_in_with_the_time_the_ticket_came_in(self):
        """D-106：人答「新建」之后、同一批别的票已经建出的同一件接着用，按这张票收进来的时刻认。"""
        self.made()
        for direction in ("purchase", "sales"):
            doc = self.chosen(direction)
            doc.creation = "2026-12-25 00:10:00"
            self.assertEqual([row.get("new_item") for row in intake.build_payload(doc)["lines"]], [None, None, "2026-12-25 00:10:00"])

    def test_the_payload_itself_uses_the_item_the_batch_made(self):
        self.made({"name": "P-BOX", "product_name": "new  BOX", "unit": "box"})
        for direction in ("purchase", "sales"):
            doc = self.chosen(direction)
            doc.creation = "2026-12-25 00:10:00"
            line = intake.build_payload(doc)["lines"][2]
            self.assertEqual((line.get("product"), line.get("new_item")), ("P-BOX", None))

    def test_the_answer_new_becomes_the_item_another_ticket_of_the_batch_made(self):
        from pearnly_erp_portal.integrations import line_items

        self.made({"name": "P-BOX", "product_name": "New box", "unit": "box"})
        doc, stored = self.chosen(), {}
        doc.creation = "2026-12-25 00:10:00"
        before = json.loads(doc.line_choices)
        with patch.object(line_items, "_store", lambda name, value, settled=(): stored.update(value, settled=list(settled))), \
                patch.object(line_items, "_stored", lambda name: json.dumps(stored)), \
                patch("pearnly_erp_portal.products.rewritten.in_old", return_value=set()):   # 没有改过名的物料
            self.assertEqual(line_items.refresh(doc), "")
        after = json.loads(doc.line_choices)
        self.assertEqual((after["lines"][2]["product"], after["lines"][2]["new"], after["lines"][2]["decided"]), ("P-BOX", False, True))
        self.assertEqual((after["lines"][:2], stored["settled"]), (before["lines"][:2], [2]))

    def test_an_item_matched_in_the_background_never_replaces_new_just_answered(self):
        from pearnly_erp_portal.integrations import line_items

        answered = {"lines": [{"item_type": "goods", "product": None, "new": True, "decided": True}], "warehouse": None}
        found = {"lines": [{"item_type": "goods", "product": "P-OLD", "new": False, "decided": True}], "warehouse": None}
        for settled, wanted in (((), None), ((0,), "P-OLD")):
            saved = {}
            with patch.object(frappe.db, "get_value", return_value=json.dumps(answered)), \
                    patch.object(line_items, "_save_choices", lambda name, value: saved.update(value)):
                line_items._store("LI-1", found, settled)
            self.assertEqual(saved["lines"][0]["product"], wanted)

    def test_sales_lines_carry_each_choice(self):
        payload = intake.build_payload(self.chosen("sales"))
        self.assertEqual([row["item_type"] for row in payload["lines"]], ["goods", "service", "goods"])
        self.assertEqual(payload["warehouse"], "WH-2")

    def test_record_only_documents_carry_no_warehouse(self):
        doc = self.chosen()
        choices = json.loads(doc.line_choices)
        for row in choices["lines"]:
            row["item_type"] = "service"
        doc = _doc(item_kind=None, warehouse=None, line_choices=json.dumps(choices), result=doc.result)
        self.assertNotIn("warehouse", intake.build_payload(doc))


class Judge:
    """替身写账前置判定（共用出题器 `line_ask` 的后台）：每张 ``I:<记录>`` 的项按 ``docs`` 给；记住的答案下次取卡时成为已定；
    ``refuse`` 里的值记答时被产品拒。"""

    def __init__(self, docs=None):
        self.docs, self.memory, self.records, self.refuse, self.serial = dict(docs or {}), {}, [], set(), 0
        self.facts = {}  # doc_id → {state, reason}：判定判出写不了 / 等电脑的单

    def card(self, company, doc_ids):
        merged = []
        for doc_id in doc_ids:
            items = []
            for raw in self.docs.get(doc_id) or ():
                found = self.memory.get((raw["kind"], raw["subject"]))
                items.append({**raw, "value": found, "source": precheck_card.REMEMBERED} if found else dict(raw))
            merged.append({"doc_id": doc_id, "items": items, **self.facts.get(doc_id, {})})
        return precheck_card.merge(merged)

    def record(self, company, doc_ids, answers):
        self.records.append((company, list(doc_ids), list(answers)))
        before = self.card(company, doc_ids)
        if any(answer["value"] in self.refuse for answer in answers):
            return {"refused": "Not accepted"}
        expanded, errors = precheck_card.expand(before, answers)
        if errors:
            return {**before, "errors": errors}
        for rows in expanded.values():
            for row in rows:
                self.memory[(row["kind"], row["subject"])] = row["value"]
        return {**self.card(company, doc_ids), "writable": list(doc_ids), "held": []}

    def search(self, company, doc_id, kind, txt, start, page_length):
        return {"options": [], "more": False}

    def allowed(self, user, company):
        return user == "buyer"

    def user(self):
        return frappe.session.user

    def text(self, key):
        return key

    def token(self):
        self.serial += 1
        return f"t{self.serial}"


# Express 要人选的一项（小票税额抵不抵，推荐「记费用」）
VAT = {"kind": "vat", "label": "Freight", "options": [{"code": "expense"}, {"code": "claim"}], "value": "expense",
       "source": precheck_card.RULE}


class LineItemsBase(Base):
    """识别后先问完再出卡（用户 11-19，`line_questions`）：定不了的行问一次，整批 / 逐项 / 选已有 / 取消；有入库行、仓定不下来才
    问仓库，同一批沿用；接着问写账前置判定剩下的项（共用出题器）；全部问完才出卡。一批几张一次只问一张；旧按钮、别人的票无效。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch("pearnly_erp_portal.express.book_match.answer_book", return_value=("BK", True)))   # 答案记在哪一本名下（12-29）
        from pearnly_erp_portal.integrations import line_items

        self.items = line_items
        self.enterContext(patch.object(line_items, "_", _same))
        # 点「选已有物料」先取这家公司的物料 13 件判多少（`_product_list`）：缺省给 13 件（多于 12 件 → 请打字找）
        self.product_list = [(f"P-{index}", f"C{index} Box") for index in range(13)]
        self.enterContext(patch.object(line_items, "_product_list", side_effect=lambda doc: list(self.product_list)))
        self.docs = {}
        self.enterContext(patch.object(line_items, "_doc", side_effect=lambda name: self.docs[name]))
        self.enterContext(patch.object(line_items, "_locked_doc", side_effect=lambda name: self.docs[name]))
        self.enterContext(patch.object(line_questions, "_doc", side_effect=lambda name: self.docs[name]))
        self.enterContext(patch.object(line_items, "_save_choices",
                                       side_effect=lambda name, value: setattr(self.docs[name], "line_choices", json.dumps(value))))
        self.enterContext(patch.object(line_questions, "_card", side_effect=lambda doc, stop="", result=None:
                                       {"card": doc.name, **({"stop": stop} if stop else {})}))
        self.cancelled = []
        self.enterContext(patch.object(intake, "cancel_card", side_effect=lambda name: self.cancelled.append(name)
                                       or {"cancelled": True}))
        self.judge = Judge()
        self.enterContext(patch("pearnly_core.write_precheck.line_ask._default", side_effect=lambda: self.judge))
        # 出卡时核「写不了、又没得选」的那句原因（`intake.stopped_reason`）用同一份替身判定
        self.enterContext(patch("pearnly_core.write_precheck.api.card", side_effect=self.judge.card))
        self.enterContext(patch.object(line_items, "_prefill", return_value=None))
        # 答了的行同时写账本那边的存货对照记忆（评估 12-10 ④）：记到这里看，不碰记忆表
        self.express_items = []
        self.enterContext(patch("pearnly_erp_portal.express.choices.chosen", return_value=""))
        self.enterContext(patch("pearnly_erp_portal.express.choices.remember",
                                side_effect=lambda *args, **more: self.express_items.append(args)))
        # 记过的仓（`line_memory.remembered_warehouse`，评估 12-10 第 15 节）：这组默认没记过
        self.enterContext(patch("pearnly_erp_portal.products.line_memory.remembered_warehouse", return_value=None))
        # 按行推荐（`operator.line_choice` 读科目表与行历史）：这组默认没有推荐，要测推荐排第一的用例自己给
        self.enterContext(patch.object(line_items, "_recommended", return_value={}))
        # 出卡前「能写的电脑都关着」那句只对接 Express 的公司判（`intake.writer_reason`）：这组默认没接，要测的那条自己打开
        from pearnly_erp_portal.express import push as express_push
        self.enterContext(patch.object(express_push, "linked", return_value=False))
        self.enterContext(patch.object(line_items, "_warehouses", return_value=[("WH-1", "Main"), ("WH-2", "Shop")]))
        self.enterContext(patch.object(line_items, "_usable_warehouse", return_value=True))
        self.enterContext(patch.object(line_items, "asks_negallow", side_effect=lambda company: self.express_book))  # 12-18：写 Express 的公司才问
        self.express_book = True
        # 仓建了仓位清单也不问仓位（11-19 只问仓库）：清单在这里照样给，追问不该去读它
        self.locations = ["A1", "B2"]
        self.enterContext(patch("pearnly_erp_portal.inventory.positions.listed", side_effect=lambda w: list(self.locations)))
        frappe.db.exists.return_value = True
        # 上传时的会话：上传前的几步都选好了（`line_flow.ready`）
        self.sessions["U1"] = {"state": line_flow.STATE, "payload": {"direction": "purchase", "entry": "upload", "company": "CO-1",
                                                                     "party": "@doc", "is_paid": 0, "payment_method": ""}}
        self.roles["buyer"] = {"purchase.write", "purchase.read", "integration.read"}

    def add(self, name, lines, warehouse=None):
        choices = {"warehouse": warehouse, "lines": lines}
        doc = _doc(name=name, party="@doc", item_kind=None, warehouse=None, line_choices=json.dumps(choices), result=json.dumps(
            {"doc_no": name, "supplier_name": "Acme",
             "lines": [{"description": f"Item {index + 1}"} for index in range(len(lines))]}))
        doc.reload = lambda: None
        doc.get = lambda key, default=None: getattr(doc, key, default)
        self.docs[name] = doc
        return doc

    @staticmethod
    def row(decided=False, item_type="goods", product=None):
        return {"item_type": item_type, "product": product, "decided": decided, "new": False}

    def tap(self, data):
        """点眼前那条上的按钮：物料 / 仓库题的按钮带这一次提问的号（D-42），用例里不重复写；点旧按钮的用 :meth:`tap_old`。"""
        if data.startswith("a=erp_item&") and "&q=" not in data:
            data += "&q=" + str((((self.sessions.get("U1") or {}).get("payload") or {}).get("items") or {}).get("q") or "")
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            handlers.handle({"type": "postback", "source": {"userId": "U1"}, "replyToken": "r", "postback": {"data": data}})

    def tap_old(self, data):
        """点以前那条上的按钮：什么都不记、不取消，回已失效，后面重带当前这道题。回重带的题。"""
        state = lambda: copy.deepcopy((self.sessions["U1"]["payload"], [doc.line_choices for doc in self.docs.values()], self.cancelled,
                                       self.judge.records))
        before = state()
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            handlers.handle({"type": "postback", "source": {"userId": "U1"}, "replyToken": "r", "postback": {"data": data}})
        self.assertEqual(state(), before, data)
        self.assertEqual(self.replies[-1][0]["text"], "This option is no longer current")
        return self.replies[-1][-1]

    def begin(self, *names):
        """识别任务里（以发单人身份）交进来的几张：回这次要发的消息。"""
        frappe.session.user = "buyer"
        try:
            return line_questions.begin("U1", list(names))
        finally:
            frappe.session.user = "Guest"

    def press(self, message, index):
        self.tap(message["quickReply"]["items"][index]["action"]["data"])

    def negallow(self, name, index, value="nn"):
        """新建物料接着问的「允许负库存」（12-17）：点「否」（nn，不写）或「是」（ny）。"""
        question = self.replies[-1][-1]
        self.assertEqual(question["text"].splitlines()[1], "express.item.negallow")
        self.tap(f"a=erp_item&v={value}&n={name}&i={index}")

    def say(self, text):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "text", "text": text}})

    def labels(self, message):
        return [item["action"]["label"] for item in message["quickReply"]["items"]]

    def lines(self, name):
        return json.loads(self.docs[name].line_choices)["lines"]

    def waiting(self):
        return [row["name"] for row in json.loads(self.kept.get("pearnly:line:waiting:erp_intake:U1") or "[]")]

    def ready_count(self, _doctype, filters):
        return sum(self.docs[name].status == "ready" for name in filters["name"][1])


class Lacking(Base):
    """采购收单缺供应商、单号（D-134，同 Cowork D-122）：只说提交 / 写账一定停的。"""

    def lacking(self, linked=False, party="@doc", direction="purchase", known=None, amends=None, **result):
        from pearnly_erp_portal.express import push

        with patch.object(push, "linked", return_value=linked), \
                patch("pearnly_erp_portal.purchasing.entry.submitted_supplier", return_value=known):
            return intake.lacking(_doc(party=party, direction=direction, amends=amends, result=json.dumps({"has_vat": 1, **result})))

    def test_supplier(self):
        self.assertEqual(self.lacking(doc_no="1"), ["supplier_missing"])
        self.assertEqual(self.lacking(doc_no="1", supplier_name=" ", supplier_tax_id="0105550000001"), ["supplier_missing"])
        self.assertEqual(self.lacking(doc_no="1", supplier_tax_id="0105550000001", known={"supplier_name": "Acme"}), [])  # 按税号认得出
        self.assertEqual(self.lacking(doc_no="1", supplier_name="Acme"), [])
        for party in ("SUP-1", "@any"):
            self.assertEqual(self.lacking(party=party, doc_no="1"), [])
        self.assertEqual(self.lacking(direction="sales"), [])  # 销售有题可选
        self.assertEqual(self.lacking(amends="PUR-1"), [])  # 「修改」沿用原单

    def test_number_only_where_the_express_push_stops_on_it(self):
        self.assertEqual(self.lacking(linked=True), ["supplier_missing", "invoice_no_missing"])
        self.assertEqual(self.lacking(linked=True, supplier_name="Acme"), ["invoice_no_missing"])
        self.assertEqual(self.lacking(supplier_name="Acme"), [])  # 没接 Express：ERP 照收
        self.assertEqual(self.lacking(linked=True, supplier_name="Acme", has_vat=0), [])
        self.assertEqual(self.lacking(linked=True, supplier_name="Acme", slip_vat={"vat": "7"}), [])

    def test_text_and_the_reason_from_the_judgement(self):
        said = []
        with patch("pearnly_erp_portal.express.pending.known_label", side_effect=lambda reason: said.append(reason) or "Missing"):
            self.assertEqual(intake.lacking_text([]), "")
            self.assertEqual(intake.lacking_text(["supplier_missing"]), "Missing")
            found = {"not_writable": [{"reason": "low_confidence:invoice_no_missing"}]}
            self.assertEqual(intake.stopped_reason(None, found), "Missing")
        self.assertEqual(said, ["low_confidence:supplier_missing", "low_confidence:invoice_no_missing"])
        self.assertEqual(intake.stopped_reason(None, {"not_writable": [{"reason": "not_ready"}]}), "")


class LineItems(LineItemsBase):
    """同上（:class:`LineItemsBase` 的替身）：识别后先问完再出卡的各条。"""

    def test_a_ticket_without_a_supplier_gets_its_card_with_the_reason_and_no_questions(self):
        """D-134：原来照问仓库、出带「保存」的卡。排着的下一张照常问。"""
        self.add("LI-1", [self.row()]).result = json.dumps({"doc_no": "LI-1", "lines": [{"description": "Item 1"}]})
        self.add("LI-2", [self.row()])
        with patch.object(intake, "lacking_text", side_effect=",".join):
            card, question = self.begin("LI-1", "LI-2")
        self.assertEqual(card, {"card": "LI-1", "stop": "supplier_missing"})
        self.assertIn("LI-2", question["text"])

    def test_documents_without_a_card_outlive_the_session(self):
        self.express_book = False
        # 12-22 限制整改 H10：排队只存在 30 分钟的会话里，会话过期后没出卡的票永远不出卡、网页和 CC 也列不出，只能重发再扣一次费
        for name in ("LI-1", "LI-2", "LI-3"):
            # 各张品名不同：同一批答过的物料会沿用，品名一样就不再问
            self.add(name, [self.row()], warehouse="WH-1").result = json.dumps(
                {"doc_no": name, "supplier_name": "Acme", "lines": [{"description": "Goods of " + name}]})
        question = self.begin("LI-1", "LI-2", "LI-3")[-1]
        self.assertEqual(self.waiting(), ["LI-1", "LI-2", "LI-3"])
        self.press(question, 0)   # 第 1 张答完出卡，停在第 2 张
        self.assertIn({"card": "LI-1"}, self.replies[-1])
        self.assertEqual(self.waiting(), ["LI-2", "LI-3"])
        old = self.replies[-1][-1]
        self.sessions.clear()     # 过了 30 分钟
        frappe.db.count.side_effect = self.ready_count
        line_out.reply_or_push("U1", [{"type": "text", "text": "Saved"}])
        self.assertEqual([message["text"] for message in self.replies[-1]], ["Saved", "{0} more documents".format(2)])
        self.press(self.replies[-1][-1], 0)   # 【继续】：从没出卡的那张重新问
        self.assertIn("LI-2", self.replies[-1][-1]["text"])
        self.assertEqual(self.waiting(), ["LI-2", "LI-3"])
        self.sessions.clear()
        self.press(old, 0)        # 点了过期的旧按钮：同样接着问，不只回一句失效
        self.assertIn("LI-2", self.replies[-1][-1]["text"])
        self.press(self.replies[-1][-1], 0)
        self.press(self.replies[-1][-1], 0)
        self.assertIn({"card": "LI-3"}, self.replies[-1])
        self.assertEqual(self.waiting(), [])
        line_out.reply_or_push("U1", [{"type": "text", "text": "Saved"}])
        self.assertEqual(len(self.replies[-1]), 1)   # 都出过卡了：不再带

    def test_a_collection_started_in_the_middle_does_not_lose_the_documents(self):
        self.express_book = False
        for name in ("LI-1", "LI-2"):
            # 各张品名不同：同一批答过的物料会沿用，品名一样就不再问
            self.add(name, [self.row()], warehouse="WH-1").result = json.dumps(
                {"doc_no": name, "supplier_name": "Acme", "lines": [{"description": "Goods of " + name}]})
        old = self.begin("LI-1", "LI-2")[-1]
        frappe.db.count.side_effect = self.ready_count
        self.sessions["U1"] = {"state": "erp_collection", "payload": {"step": "customer"}}   # 点了「收款」：会话换成收款的
        self.press(old, 0)        # 收款办到一半点了旧按钮：不动收款的会话
        self.assertEqual(self.sessions["U1"]["state"], "erp_collection")
        line_out.reply_or_push("U1", [{"type": "text", "text": "Next"}])
        self.assertEqual(len(self.replies[-1]), 1)
        self.sessions.clear()     # 收款办完
        self.docs["LI-1"].status = "cancelled"   # 期间这张已在别处处理掉
        line_out.reply_or_push("U1", [{"type": "text", "text": "Done"}])
        self.press(self.replies[-1][-1], 0)
        self.assertIn("LI-2", self.replies[-1][-1]["text"])
        self.assertEqual(self.waiting(), ["LI-2"])

    def test_a_document_with_every_line_decided_and_a_warehouse_asks_nothing(self):
        self.add("LI-1", [self.row(True, product="P1"), self.row(True, "service")], warehouse="WH-1")
        self.assertEqual(self.begin("LI-1"), [{"card": "LI-1"}])  # 没有题：直接出卡
        self.assertNotIn(line_questions.WAITING, self.sessions["U1"]["payload"])

    def test_undecided_lines_are_listed_with_four_buttons(self):
        self.add("LI-1", [self.row(True, product="P1"), self.row(), self.row()], warehouse="WH-1")
        messages = self.begin("LI-1")
        self.assertEqual(len(messages), 1)  # 只有提问，卡片等问完
        question = messages[0]
        self.assertEqual(question["text"].splitlines(), ["choice.why.erp_intake", "Acme · LI-1", "choice.ask.erp_item · choice.scope.supplier", "erp.line.items.new", "2. Item 2", "3. Item 3"])
        self.assertEqual(self.labels(question), [key[:20] for key in ("erp.line.items.allNewIn", "erp.line.items.allNone",
                                                                      "erp.line.items.each", "Cancel")])

    def test_a_multi_warehouse_company_is_not_prefilled_from_the_person_s_last_warehouse(self):
        # 12-05 主会话：多仓只认这一批 LINE 里人选过的仓；「本人上次 / 卖货仓」不作数，留空照出仓题。单仓照旧填那一个
        doc = self.add("LI-1", [self.row(True, product="P1")])
        with patch.object(self.items, "_prefill", return_value="WH-2"), \
                patch.object(self.items, "_usable_warehouse", side_effect=lambda name, company: bool(name)):
            value = {"lines": [self.row(True, product="P1")], "warehouse": None}
            self.items._place(doc, value, {})
            self.assertIsNone(value["warehouse"])                                   # 两个仓：不按本人上次填
            self.items._place(doc, value, {"batch_warehouse": "WH-1"})
            self.assertEqual(value["warehouse"], "WH-1")                            # 这一批人选过的照用
            with patch.object(self.items, "_warehouses", return_value=[("WH-2", "Shop")]):
                value = {"lines": [self.row(True, product="P1")], "warehouse": None}
                self.items._place(doc, value, {})
                self.assertEqual(value["warehouse"], "WH-2")                        # 单仓照旧

    def test_a_line_recognised_as_a_service_is_still_asked_with_record_only_first(self):
        # 12-05 真机第 5 格：运输票的服务行识别时就成了「只记账」、不问。现在识别给的只是推荐：仍问，「全部只记账」排第一
        self.add("LI-1", [self.row(item_type="service")], warehouse="WH-1")
        with patch.object(self.items, "_recommended", return_value={0: "none"}):
            messages = self.begin("LI-1")
        self.assertEqual(len(messages), 1)
        self.assertEqual(self.labels(messages[0]), [key[:20] for key in ("erp.line.items.allNone", "erp.line.items.allNewIn",
                                                                         "erp.line.items.each", "Cancel")])
        self.tap("a=erp_item&v=all_none&n=LI-1")
        self.assertEqual([(row["item_type"], row["decided"]) for row in self.lines("LI-1")], [("service", True)])
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])

    def test_all_new_marks_the_undecided_lines_and_replies_the_updated_card(self):
        self.add("LI-1", [self.row(True, product="P1"), self.row()], warehouse="WH-1")
        self.begin("LI-1")
        self.tap("a=erp_item&v=all_new&n=LI-1")
        self.negallow("LI-1", 1)
        self.assertEqual([(row["item_type"], row["new"], row["decided"]) for row in self.lines("LI-1")],
                         [("goods", False, True), ("goods", True, True)])
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])
        self.assertNotIn(self.items.ASKING, self.sessions["U1"]["payload"])
        # 答一次两份都写（评估 12-10 ④）：「全部新建」的那一行账本那边的存货对照记成「新建」，账本不再问同一行
        from pearnly_core.express_rules.push import choices as rules

        self.assertEqual([(args[1], args[3]) for args in self.express_items], [("item", rules.NEW), ("negallow", "N")])

    def test_one_by_one_with_record_only_and_an_existing_item(self):
        self.add("LI-1", [self.row(), self.row()], warehouse="WH-1")
        self.begin("LI-1")
        self.tap("a=erp_item&v=each&n=LI-1")
        self.assertEqual(self.labels(self.replies[-1][0]), [key[:20] for key in ("erp.line.items.newIn", "erp.line.tag.none",
                                                                                 "erp.line.items.pick", "Cancel")])
        self.tap("a=erp_item&v=none&n=LI-1&i=0")
        self.tap("a=erp_item&v=pick&n=LI-1&i=1")
        self.assertEqual(self.replies[-1][0]["text"].splitlines(),
                         ["Choose the item", "Type the item name, code or barcode to find it"])
        with patch.object(self.items, "_products", return_value=[("P-9", "C9 Box", False, False), ("P-8", "C8 Bag", False, False)]):
            self.say("bo")
        self.assertTrue(self.replies[-1][0]["text"].startswith("Found 2."))
        frappe.db.get_value.return_value = {"express_code": "", "express_stock": 0}
        self.tap("a=erp_item&v=o&n=LI-1&i=1&k=0")
        frappe.db.get_value.return_value = None
        self.assertEqual([(row["item_type"], row["product"]) for row in self.lines("LI-1")],
                         [("service", None), ("goods", "P-9")])
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])

    def test_items_found_only_by_forgiving_a_letter_are_said_to_be_similar(self):
        """12-27 D-137：「选已有物料」搜到的都是错一个字才对上的，上面写明、不替人选；有真对得上的不写。"""
        self.add("LI-1", [self.row(), self.row()], warehouse="WH-1")
        self.begin("LI-1")
        self.tap("a=erp_item&v=each&n=LI-1")
        self.tap("a=erp_item&v=pick&n=LI-1&i=0")
        with patch.object(self.items, "_products", lambda _doc, txt: [("P-9", "PP01 Copy paper", False, txt == "copypapr")]):
            self.say("copypapr")
            self.assertEqual(self.replies[-1][0]["text"].splitlines()[0], "No exact match. Similar names:")
            for typed in ("paper", "papers"):  # papers：按分类名零错字对上的，编码、品名里没有（12-27 D-141）
                self.say(typed)
                self.assertNotIn("Similar names", self.replies[-1][0]["text"])

    def test_pick_lists_up_to_twelve_items_and_asks_to_type_from_thirteen(self):
        """12-18「超过 12 个才让输入匹配」：点「选已有物料」先取这家公司的物料 13 件判多少，不超过 12 件直接列序号按钮（点、打序号都行），
        13 件起才请打字。"""
        self.product_list = [(f"P-{index}", f"C{index} Box") for index in range(12)]
        self.add("LI-1", [self.row(), self.row()], warehouse="WH-1")
        self.begin("LI-1")
        self.tap("a=erp_item&v=each&n=LI-1")
        self.tap("a=erp_item&v=pick&n=LI-1&i=0")
        listed = self.replies[-1][0]
        self.assertEqual(listed["text"].splitlines()[:2], ["Choose the item", "1. C0 Box"])
        self.assertNotIn("find it", listed["text"])
        self.assertEqual(self.labels(listed), [str(index) for index in range(1, 13)] + ["Cancel"])
        self.assertEqual(self.sessions["U1"]["payload"][self.items.ASKING]["offered"][-1], "P-11")
        frappe.db.get_value.return_value = {"express_code": "", "express_stock": 0}
        self.say("12")  # 列着序号时打数字＝点第 12 件
        frappe.db.get_value.return_value = None
        self.assertEqual(self.lines("LI-1")[0]["product"], "P-11")
        self.product_list.append(("P-12", "C12 Box"))
        self.tap("a=erp_item&v=pick&n=LI-1&i=1")
        prompt = self.replies[-1][0]
        self.assertEqual(prompt["text"].splitlines(), ["Choose the item", "Type the item name, code or barcode to find it"])
        self.assertEqual(self.labels(prompt), ["Cancel"])

    def test_too_many_items_found_lists_the_first_twelve_then_asks_for_more_letters(self):
        """NLT 12-03 #11：结果太多原来只请多打几个字、不列；现在先列前 12 个可点（打序号也行），末行再请多打几个字。"""
        self.add("LI-1", [self.row(), self.row()], warehouse="WH-1")
        self.begin("LI-1")
        self.tap("a=erp_item&v=each&n=LI-1")
        self.tap("a=erp_item&v=pick&n=LI-1&i=0")
        found = [(f"P-{index}", f"C{index} Box", False, False) for index in range(13)]  # `_products` 最多取 12 + 1
        with patch.object(self.items, "_products", return_value=found):
            self.say("box")
        text = self.replies[-1][0]["text"].splitlines()
        self.assertEqual((text[0], len(text), text[-1]),
                         ("Found 12+. Tap the number to choose:", 14, "Too many matches; type a few more letters to narrow it down"))
        self.assertEqual(len(self.sessions["U1"]["payload"][self.items.ASKING]["offered"]), 12)

    def test_a_typed_number_after_a_search_picks_that_item_when_the_session_is_read_fresh(self):
        """12-03 拼车真机 #9：列出找到的物料后打「4」被当新关键字、点「4」回此选项已失效——`search` 重读会话后把列出的那几件记在了
        旧的那份上，存回去的没有。线上会话每次从 Redis 读出新的一份：这里让每次读都是独立的一份，同线上。"""
        import copy

        read = line_flow.choices
        with patch.object(line_flow, "choices", side_effect=lambda uid: copy.deepcopy(read(uid))):
            self.add("LI-1", [self.row(), self.row()], warehouse="WH-1")
            self.begin("LI-1")
            self.tap("a=erp_item&v=each&n=LI-1")
            self.tap("a=erp_item&v=none&n=LI-1&i=0")
            self.tap("a=erp_item&v=pick&n=LI-1&i=1")
            found = [(f"P-{index}", f"C{index} Box", False, False) for index in range(13)]
            with patch.object(self.items, "_products", return_value=found):
                self.say("box")
            self.assertEqual(len(self.sessions["U1"]["payload"][self.items.ASKING]["offered"]), 12)
            frappe.db.get_value.return_value = {"express_code": "", "express_stock": 0}
            self.say("4")
            frappe.db.get_value.return_value = None
        self.assertEqual([row["product"] for row in self.lines("LI-1")], [None, "P-3"])

    def test_the_warehouse_is_asked_only_for_stock_lines_and_kept_for_the_batch(self):
        self.add("LI-1", [self.row(True, product="P1")])
        self.add("LI-2", [self.row(True, product="P2")])
        question, = self.begin("LI-1", "LI-2")
        self.assertEqual(self.labels(question), ["1. Main", "2. Shop", "Cancel"])
        self.tap("a=erp_item&v=w&n=LI-1&k=1")
        self.assertEqual(json.loads(self.docs["LI-1"].line_choices)["warehouse"], "WH-2")
        self.assertEqual(self.sessions["U1"]["payload"]["batch_warehouse"], "WH-2")
        # 排着的第二张沿用这次选的仓、不再问：两张逐张出卡
        self.assertEqual(json.loads(self.docs["LI-2"].line_choices)["warehouse"], "WH-2")
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}, {"card": "LI-2"}])

    def test_only_the_warehouse_is_asked_never_a_location(self):
        """11-19 只问仓库（一张票问一次，各行同仓；要逐行不同仓在「编辑」里改）：仓定了、仓建了仓位清单也不问仓位，
        行上不记仓位，记忆也不再带仓位。"""
        self.add("LI-1", [self.row(True, product="P1"), self.row(True, product="P2")], warehouse="WH-1")
        self.assertEqual(self.begin("LI-1"), [{"card": "LI-1"}])
        self.assertTrue(all("location" not in row for row in self.lines("LI-1")))
        self.assertNotIn("location_asked", json.loads(self.docs["LI-1"].line_choices))
        self.add("LI-2", [self.row(True, product="P1")])
        question, = self.begin("LI-2")
        self.assertEqual(self.labels(question), ["1. Main", "2. Shop", "Cancel"])
        self.tap("a=erp_item&v=w&n=LI-2&k=0")
        self.assertEqual(self.replies[-1], [{"card": "LI-2"}])  # 选了仓就回卡片，不接着问仓位
        self.tap("a=erp_item&v=l&n=LI-2&k=0")  # 老版本提问留下的仓位按钮：不认
        self.assertEqual(self.last_text(), "This option is no longer current")

    def test_documents_are_asked_one_at_a_time_and_cancel_moves_on(self):
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.add("LI-2", [self.row()], warehouse="WH-1")
        question, = self.begin("LI-1")
        # 排在 LI-1 后面：回「排队中」，后面紧跟 LI-1 在问的那道题（快捷回复只挂在最后一条上，11-19 真机），不出卡、不问 LI-2
        queued, = self.begin("LI-2")
        # 只回「排队中」，LI-1 那道题的按钮挂在这一句上（12-03 拼车 E9：一次发 5 张时同一道题不再连出 5 遍）
        self.assertEqual(queued["text"], "line.queue.waiting")
        self.assertEqual(self.labels(queued), self.labels(question))
        self.tap("a=erp_item&v=all_new&n=LI-2")               # 不是当前这张：无效
        self.assertEqual(self.last_text(), "This option is no longer current")
        self.tap("a=erp_item&v=cancel&n=LI-1")
        # 取消 = 这张作废（同卡片「取消」），回「已取消」，接着问下一张；作废的这张不出卡
        self.assertEqual(self.cancelled, ["LI-1"])
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Cancelled"})
        self.assertTrue(self.replies[-1][1]["text"].startswith("choice.why.erp_intake\nAcme · LI-2"))  # 描述句在第一行（12-17）
        self.assertNotIn({"card": "LI-1"}, [message for reply in self.replies for message in reply])

    def test_more_queued_cards_than_one_reply_holds_are_released_in_batches(self):
        """11-30 副本真机：答题期间排了 ≥ 6 张，答完一次放出超过 5 张卡，多出 1 次收费推送。一次回复放到第 4 张卡，第 5 条是
        「还有 N 张」+【继续】，点了用那次的回复令牌放下一批（主会话 12-03）。"""
        from pearnly_core.line_ui import more as line_more

        self.enterContext(patch.object(line_more, "_", lambda text, *a, **k: text))
        self.add("LI-1", [self.row()], warehouse="WH-1")
        names = [f"LI-{index}" for index in range(2, 9)]
        for name in names:
            self.add(name, [self.row(True, product="P1")], warehouse="WH-1")
        self.begin("LI-1")
        for name in names:
            self.begin(name)                                   # 都排在 LI-1 后面
        sent = []   # 每次往 LINE 发：带没带回复令牌、几条（超过 5 条或没令牌 = 收费推送，已知问题 #8）

        def record(to, messages, token="", **kw):
            sent.append((token, len(messages)))
            self.replies.append(messages)
            return True

        with patch("pearnly_core.line.reply_or_push", side_effect=record), \
                patch("pearnly_core.line.reply", side_effect=lambda token, messages: record("", messages, token)), \
                patch("pearnly_core.line.push", side_effect=AssertionError("no paid push")):
            self.tap("a=erp_item&v=all_new&n=LI-1")
            self.negallow("LI-1", 0)
            first = self.replies[-1]
            self.press(first[4], 0)
        self.assertTrue(sent and all(token and count <= 5 for token, count in sent), sent)   # 全用回复令牌、每次不超过 5 条
        # 每张按真实条数装（共用 `line_ui.more.fill`，12-18）：都是一条的卡，一页 4 张 + 「还有 N 张」
        self.assertEqual(len(first), 5)
        self.assertEqual(first[:4], [{"card": name} for name in ("LI-1", "LI-2", "LI-3", "LI-4")])
        self.assertEqual(first[4]["text"], "{0} more documents".format(4))
        self.assertEqual(first[4]["quickReply"]["items"][0]["action"]["data"], "a=erp_item&v=more&n=4")
        self.assertEqual(self.replies[-1][:4], [{"card": name} for name in ("LI-5", "LI-6", "LI-7", "LI-8")])
        self.assertEqual(len(self.replies[-1]), 4)             # 放完了：不再有「还有」
        self.tap("a=erp_item&v=more")                          # 旧的【继续】
        self.assertEqual(self.last_text(), "This option is no longer current")

    def arrives_meanwhile(self, name):
        """另一张识别完、在本次读会话之后写回会话时排进来（`begin` 的那次写）：直接改存着的会话。"""
        stored = self.sessions["U1"]["payload"]
        self.sessions["U1"] = {**self.sessions["U1"], "payload": {
            **stored, line_questions.WAITING: list(stored.get(line_questions.WAITING) or []) + [name]}}

    def test_a_document_queued_while_another_is_being_queued_is_not_lost(self):
        """12-03 拼车 E9：一次发 5 张，第 2 张（LI-231194）排进去后被同时排队的另一张整份写回盖掉，一直不出卡。写回前再读会话、
        并上别人刚排进来的，答完在问的那张后两张都出卡。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.add("LI-3", [self.row(True, product="P3")], warehouse="WH-1")
        self.begin("LI-1")
        asked = line_questions.open_question
        with patch.object(line_questions, "open_question", side_effect=lambda user: self.arrives_meanwhile("LI-3") or asked(user)):
            queued, = self.begin("LI-2")
        self.assertEqual(queued["text"], "line.queue.waiting")
        self.assertEqual(self.sessions["U1"]["payload"][line_questions.WAITING], ["LI-2", "LI-3"])
        self.press(queued, 1)                             # LI-1 全部只记账
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}, {"card": "LI-2"}, {"card": "LI-3"}])
        self.assertNotIn(line_questions.WAITING, self.sessions["U1"]["payload"])

    def test_a_document_queued_while_an_answer_is_handled_comes_out_after_it(self):
        """答题那次事件读会话之后、写回之前排进来的票，同一次回复里接着出卡（不在写回时盖掉）。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.begin("LI-1")
        precheck = line_questions._precheck
        with patch.object(line_questions, "_precheck",
                          side_effect=lambda payload, doc: self.arrives_meanwhile("LI-2") or precheck(payload, doc)):
            self.tap("a=erp_item&v=all_none&n=LI-1")
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}, {"card": "LI-2"}])
        self.assertNotIn(line_questions.WAITING, self.sessions["U1"]["payload"])

    def test_another_person_s_document_is_not_answered(self):
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.begin("LI-1")
        self.docs["LI-1"].sent_by = "someone-else"
        self.tap("a=erp_item&v=all_none&n=LI-1")
        self.assertEqual(self.last_text(), "This option is no longer current")
        self.assertFalse(self.lines("LI-1")[0]["decided"])

    # ── 旧按钮（D-42，12-23）──

    def two_documents(self):
        """LI-1 出过的每条题走完、正问到 LI-2 的同一步；回 LI-1 那几条上全部的按钮数据。"""
        self.express_book = False
        self.product_list = [("P-1", "A-1 Box small"), ("P-2", "A-2 Box big")]
        for name in ("LI-1", "LI-2"):
            self.add(name, [self.row()]).result = json.dumps(
                {"doc_no": name, "supplier_name": "Acme", "lines": [{"description": "Goods of " + name}]})
        asked = [self.begin("LI-1", "LI-2")[-1]]
        self.press(asked[-1], 2)                       # 逐项
        asked.append(self.replies[-1][-1])
        self.press(asked[-1], 2)                       # 选已有
        asked.append(self.replies[-1][-1])
        self.press(asked[-1], 1)                       # 第 2 件 → 问仓
        asked.append(self.replies[-1][-1])
        self.press(asked[-1], 1)                       # 第 2 个仓 → 出卡，轮到 LI-2
        self.assertEqual(self.sessions["U1"]["payload"]["items"]["intake"], "LI-2")
        return [item["action"]["data"] for message in asked for item in message["quickReply"]["items"]]

    def test_buttons_of_the_document_before_never_answer_or_cancel_the_one_being_asked(self):
        self.enterContext(patch.object(frappe.db, "get_value", return_value={}))
        old = self.two_documents()
        for step in range(3):                          # LI-2 的整张、逐项、选已有
            question = self.replies[-1][-1]
            for data in old:
                self.assertEqual(self.tap_old(data), question)
            self.press(question, [2, 2, 1][step])
        self.assertEqual((self.lines("LI-2")[0]["product"], self.lines("LI-1")[0]["product"], self.cancelled), ("P-2", "P-2", []))

    def test_a_card_button_of_another_document_only_touches_that_document(self):
        """卡片上的按钮一直能点：正问着 LI-2，点 LI-1 卡上的【保存】【取消】【查看结果】，只动 LI-1，LI-2 的题原样在等。"""
        self.two_documents()
        held, lines = copy.deepcopy(self.sessions["U1"]["payload"]), self.docs["LI-2"].line_choices
        question = self.replies[-1][-1]
        touched = []
        with patch.object(intake, "save_card", side_effect=lambda name: touched.append(("save", name)) or {"cancelled": True}), \
                patch.object(handlers, "_show_result", side_effect=lambda name, token: touched.append(("result", name))):
            for action in ("erp_save", "erp_cancel", "erp_result"):
                self.tap(f"a={action}&n=LI-1")
                self.assertEqual((self.sessions["U1"]["payload"], self.docs["LI-2"].line_choices), (held, lines), action)
        self.assertEqual((touched, self.cancelled), ([("save", "LI-1"), ("result", "LI-1")], ["LI-1"]))
        self.press(question, 0)                        # LI-2 的题照旧能答
        self.assertTrue(self.lines("LI-2")[0]["decided"])

    def test_a_number_from_an_earlier_search_does_not_choose_another_product_or_warehouse(self):
        """同一张票里换了搜索词：点上一组的序号不记成新一组的第几个；重带的题是眼前这一组，打的序号也认它。"""
        self.enterContext(patch.object(frappe.db, "get_value", return_value={}))
        self.express_book = False
        found = {"box": [("P-1", "A-1", False, False), ("P-2", "A-2", False, False)],
                 "cup": [("P-8", "Z-8", False, False), ("P-9", "Z-9", False, False)]}
        self.enterContext(patch.object(self.items, "_products", side_effect=lambda doc, text: found.get(text, [])))
        self.add("LI-1", [self.row()])
        self.press(self.begin("LI-1")[-1], 2)
        self.press(self.replies[-1][-1], 2)
        self.say("box")
        old = [item["action"]["data"] for item in self.replies[-1][-1]["quickReply"]["items"]]
        self.say("cup")
        question = self.replies[-1][-1]
        for data in old:
            self.assertEqual(self.tap_old(data), question)
        self.say("nothing")                            # 没找到：上一组不再认
        self.tap_old(question["quickReply"]["items"][0]["action"]["data"])
        self.say("cup")
        self.say("2")
        self.assertEqual(self.lines("LI-1")[0]["product"], "P-9")
        shops = {"north": [("WH-1", "N1"), ("WH-2", "N2")], "south": [("WH-8", "S1"), ("WH-9", "S2")]}
        with patch.object(line_flow, "find", side_effect=lambda step, payload, user, text: (None, shops[text])), \
                patch.object(line_flow, "similar_to", return_value=False):
            self.say("north")
            old = [item["action"]["data"] for item in self.replies[-1][-1]["quickReply"]["items"]]
            self.say("south")
            question = self.replies[-1][-1]
            for data in old:
                self.assertEqual(self.tap_old(data), question)
        self.press(question, 1)
        self.assertEqual(json.loads(self.docs["LI-1"].line_choices)["warehouse"], "WH-9")

    def test_a_question_open_since_before_the_buttons_had_numbers_is_asked_again(self):
        """这版上线时正答到一半：会话里的题没有号。点了（含【取消】）回已失效、随即重带能点的题；打的字照常认。"""
        self.express_book = False
        for index in (0, -1):
            self.cancelled.clear()
            self.sessions["U1"]["payload"].pop("items", None)
            self.add("LI-1", [self.row()], warehouse="WH-1")
            question = self.begin("LI-1")[-1]
            self.sessions["U1"]["payload"]["items"].pop("q")
            data = question["quickReply"]["items"][index]["action"]["data"].split("&q=")[0]
            with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
                handlers.handle({"type": "postback", "source": {"userId": "U1"}, "replyToken": "r", "postback": {"data": data}})
            self.assertEqual((self.replies[-1][0]["text"], self.cancelled, self.lines("LI-1")[0]["decided"]),
                             ("This option is no longer current", [], False))
            self.press(self.replies[-1][-1], 1)
            self.assertTrue(self.lines("LI-1")[0]["decided"])

    def other_taps(self, data):
        """另一个绑定了自己账号的 LINE 用户（乙，U2）点这个按钮；回乙收到的消息。"""
        before = len(self.replies)
        with patch("pearnly_core.line_binding.user_of", side_effect={"U1": "buyer", "U2": "someone"}.get):
            handlers.handle({"type": "postback", "source": {"userId": "U2"}, "replyToken": "r2", "postback": {"data": data}})
        return [message for batch in self.replies[before:] for message in batch]

    def test_another_line_user_cannot_answer_or_cancel_the_question_before_the_card(self):
        """甲（U1）的票正等着答，乙（U2）拿到甲的按钮去点（物料题、写账判定的题，选项与【取消】；乙没有会话、有自己的会话、正答着自己的票、
        甲的会话过期只剩名单）：不记答案、不取消，甲的题原样在等、照旧能答；乙收到的话里没有甲的票。"""
        self.enterContext(patch("pearnly_core.line_ui.waiting._bound", side_effect={"U1": "buyer", "U2": "someone"}.get))
        self.roles["someone"] = set(self.roles["buyer"])
        self.judge.allowed = lambda user, company: True   # 乙对这家公司同样有权限：不靠「没权限」挡下
        self.express_book = False
        mine = {"state": line_flow.STATE, "payload": {"direction": "purchase", "entry": "upload", "company": "CO-1",
                                                      "party": "@doc", "is_paid": 0, "payment_method": ""}}
        for stage in ("items", "precheck"):
            for other in ("no session", "own session", "own question", "expired"):
                with self.subTest(stage=stage, other=other):
                    self.docs.clear()
                    self.kept.clear()
                    self.judge.docs, self.judge.records, self.judge.memory, self.cancelled[:] = {}, [], {}, []
                    self.sessions.clear()
                    self.sessions["U1"] = copy.deepcopy(mine)
                    if other != "no session":
                        self.sessions["U2"] = copy.deepcopy(mine)
                    if stage == "items":
                        self.add("LI-1", [self.row()], warehouse="WH-1")
                    else:
                        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
                        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "LI-1|freight"}]
                    question = self.begin("LI-1")[-1]
                    if other == "own question":
                        self.add("LI-2", [self.row()], warehouse="WH-1").sent_by = "someone"
                        frappe.session.user = "someone"
                        line_questions.begin("U2", ["LI-2"])
                        frappe.session.user = "Guest"
                    if other == "expired":
                        self.sessions.pop("U1")
                    held, waiting = copy.deepcopy(self.sessions.get("U1")), self.waiting()
                    self.assertEqual(waiting, ["LI-1"])
                    lines = self.docs["LI-1"].line_choices
                    for button in question["quickReply"]["items"]:
                        said = self.other_taps(button["action"]["data"])
                        self.assertEqual(said[0]["text"], "This option is no longer current", button)
                        self.assertNotIn("LI-1", json.dumps(said, ensure_ascii=False))
                        self.assertEqual((self.judge.records, self.cancelled, self.docs["LI-1"].line_choices, self.docs["LI-1"].status,
                                          self.sessions.get("U1"), self.waiting()), ([], [], lines, "ready", held, waiting))
                    self.press(question, 1)             # 甲点自己的：过期的从这张重新问，没过期的当场记下、出卡
                    if other == "expired":
                        self.press(self.replies[-1][-1], 1)
                    self.assertIn({"card": "LI-1"}, self.replies[-1])

    # ── 写账前置判定的题：出卡前问完（用户 11-19，共用出题器 `line_ask`）──

    def all_messages(self):
        return [message for reply in self.replies for message in reply]

    def test_express_items_are_asked_in_line_after_the_lines_and_the_card_comes_last(self):
        self.add("LI-1", [self.row(True, product="P1"), self.row()], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "LI-1|freight"}]
        self.begin("LI-1")
        self.tap("a=erp_item&v=all_new&n=LI-1")          # 先答物料
        self.negallow("LI-1", 1)
        question, = self.replies[-1]                     # 接着是 Express 要人选的那一题，不是卡
        self.assertEqual(question["text"].splitlines(), ["Acme · LI-1", "Freight"])
        self.assertEqual(self.labels(question), ["expense", "claim", "Cancel"])  # 推荐排第一
        self.assertNotIn({"card": "LI-1"}, self.all_messages())
        self.press(question, 1)
        self.assertEqual(self.judge.records, [("CO-1", ["I:LI-1"], [{"key": precheck_card.item_key("vat", "LI-1|freight"),
                                                                     "value": "claim"}])])
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])  # 问完才出卡，卡在最后
        self.assertFalse(line_questions.line_ask.asking(self.sessions["U1"]["payload"]))

    def test_the_supplier_code_is_asked_before_the_lines_then_the_rest(self):
        """12-14 用户：同税号几个供应商档时的「供应商编号」是这张票的主档，识别完先问它（同 CC 卡顺序），再问物料，最后其余；
        答过的不再问。"""
        self.add("LI-1", [self.row(True, product="P1"), self.row()], warehouse="WH-1")
        party = {"kind": "party", "subject": "purchase|0105550000001|grp:-", "label": "Acme",
                 "options": [{"code": "S001", "name": "Acme"}, {"code": "S002", "name": "Acme"}]}
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "LI-1|freight"}, party]
        first, = self.begin("LI-1")
        # 第一题：供应商编号（替身翻译原样回键时标题退为对方名称，`line_ask._snapshot`）
        self.assertEqual(first["text"].splitlines(), ["Acme · LI-1", "Acme"])
        self.assertEqual(self.labels(first), ["S001 · Acme", "S002 · Acme", "Cancel"])  # 不预选
        self.press(first, 1)
        self.assertIn("a=erp_item", json.dumps(self.replies[-1]))  # 再问物料
        self.tap("a=erp_item&v=all_new&n=LI-1")
        self.negallow("LI-1", 1)
        question, = self.replies[-1]
        self.assertEqual(question["text"].splitlines(), ["Acme · LI-1", "Freight"])  # 最后其余，供应商编号不再问
        self.press(question, 0)
        self.assertEqual([answer[0]["value"] for _company, _docs, answer in self.judge.records], ["S002", "expense"])
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])
        self.assertNotIn(line_questions.HEAD, self.sessions["U1"]["payload"])

    def test_a_failing_head_still_asks_the_lines_then_sends_the_card_logging_once(self):
        """开头那段（账套组 + 对方档）判定出错：物料照问，之后不再判定、照出卡；日志只记一次。"""
        self.add("LI-1", [self.row(True, product="P1"), self.row()], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "LI-1|freight"}]
        with patch.object(self.judge, "card", side_effect=RuntimeError("boom")), \
                patch.object(line_questions.frappe, "log_error") as log:
            self.begin("LI-1")
            self.tap("a=erp_item&v=all_new&n=LI-1")
            self.negallow("LI-1", 1)
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])
        failed = [c for c in log.call_args_list if c.kwargs.get("title") == "ERP LINE precheck question failed"]
        self.assertEqual(len(failed), 1)
        self.assertNotIn(line_questions.HEAD, self.sessions["U1"]["payload"])

    def test_mr_erp_items_are_asked_in_line_before_the_card(self):
        """11-19：MR.ERP 公司导入前要人定的（导入菜单）同样出卡前在 LINE 里问完。"""
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{"kind": "mrerp_menu", "subject": "purchase", "label": "purchase",
                                      "options": [{"code": "HP", "name": "HP"}, {"code": "RR", "name": "RR"}]}]
        question, = self.begin("LI-1")
        self.assertEqual(self.labels(question), ["HP", "RR", "Cancel"])
        self.press(question, 1)
        self.assertEqual(self.judge.records[-1][2], [{"key": precheck_card.item_key("mrerp_menu", "purchase"), "value": "RR"}])
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])

    def test_the_queued_reply_carries_the_open_item_question_and_its_buttons_work(self):
        """11-19 真机：票 A 的新物料题在等答时发票 B，只回「排队中」，A 的按钮就没了。现在后面紧跟 A 的题，点它照样往下走。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.begin("LI-1")
        queued, = self.begin("LI-2")
        self.assertEqual(queued["text"], "line.queue.waiting")       # 按钮挂在「排队中」这一句上，是 LI-1 那道题的
        self.press(queued, 0)                             # 全部新建并入库
        self.negallow("LI-1", 0)
        self.assertEqual(self.lines("LI-1")[0]["new"], True)
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}, {"card": "LI-2"}])

    def test_a_new_item_asks_allow_negative_stock_once_per_name_in_the_session(self):
        """12-17：新建并入库的行问「允许负库存」（是 = Y 写进收单行与 Express 物料记忆；否 = N 不写），在问仓之前；旧按钮无效；
        同一会话里同名的下一张照记、不再问。"""
        self.add("LI-1", [self.row(), self.row()])
        self.begin("LI-1")
        self.tap("a=erp_item&v=all_new&n=LI-1")
        self.tap("a=erp_item&v=ny&n=LI-1&i=1")              # 不是当前那一行：不生效
        self.assertEqual(self.last_text(), "This option is no longer current")
        self.negallow("LI-1", 0, "ny")
        self.negallow("LI-1", 1)
        self.assertEqual([row.get("negallow") for row in self.lines("LI-1")], ["Y", "N"])
        self.assertEqual([(args[1], args[3]) for args in self.express_items if args[1] == "negallow"], [("negallow", "Y"), ("negallow", "N")])
        self.assertIn("Choose the warehouse", self.replies[-1][-1]["text"])  # 之后才问仓
        self.press(self.replies[-1][-1], 0)
        self.add("LI-2", [self.row()], warehouse="WH-1")    # 同一会话，同名 Item 1：照记 Y、不问
        self.begin("LI-2")
        self.tap("a=erp_item&v=all_new&n=LI-2")
        self.assertEqual(self.lines("LI-2")[0].get("negallow"), "Y")
        self.assertEqual(self.replies[-1], [{"card": "LI-2"}])

    def test_a_company_not_writing_express_is_not_asked_allow_negative_stock(self):
        """12-18：接 MR.ERP、没接账本的公司物料上没有「允许负库存」：新建并入库后直接问仓，不出这一题、不记。"""
        self.express_book = False
        self.add("LI-1", [self.row()])
        self.begin("LI-1")
        self.tap("a=erp_item&v=all_new&n=LI-1")
        self.assertIn("Choose the warehouse", self.replies[-1][-1]["text"])
        # 第一行是描述句（12-19 真机：仓库题第一行没有描述句；同物料那一步），第二行「对方 · 单号」
        self.assertEqual(self.replies[-1][-1]["text"].split("\n")[0], frappe._("choice.why.erp_location_in"))
        self.assertNotIn("negallow", self.lines("LI-1")[0])
        self.assertEqual([args for args in self.express_items if args[1] == "negallow"], [])

    def test_the_same_item_answered_once_in_a_batch_is_not_asked_again(self):
        """「问一次记住」（12-03 拼车 E9）：同一批里先答了的物料（同对方同品名），排着的票轮到时照这个答案定下、不再问；
        别的物料照问。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.add("LI-2", [self.row()], warehouse="WH-1")                            # 同一件（Item 1）
        self.add("LI-3", [self.row(True, product="P1"), self.row()], warehouse="WH-1")   # 第 2 行是另一件（Item 2）
        self.begin("LI-1")
        self.begin("LI-2")
        self.begin("LI-3")
        self.tap("a=erp_item&v=all_none&n=LI-1")
        released = self.replies[-1]
        self.assertEqual(released[:2], [{"card": "LI-1"}, {"card": "LI-2"}])        # LI-2 沿用「只记账」，直接出卡
        self.assertEqual((self.lines("LI-2")[0]["item_type"], self.lines("LI-2")[0]["decided"]), ("service", True))
        self.assertTrue(released[2]["text"].startswith("choice.why.erp_intake\nAcme · LI-3"))              # LI-3 的 Item 2 是另一件：照问
        self.assertIn("2. Item 2", released[2]["text"])
        self.tap("a=erp_item&v=all_none&n=LI-3")                                     # 这一批答完
        # 下一批（没有排着、也没在问的时候来的票）：上一批的答案不沿用，照问
        self.add("LI-4", [self.row()], warehouse="WH-1")
        question, = self.begin("LI-4")
        self.assertTrue(question["text"].startswith("choice.why.erp_intake\nAcme · LI-4"))
        self.assertFalse(self.lines("LI-4")[0].get("decided"))

    def test_unrelated_words_while_an_item_question_waits_ask_it_again(self):
        """11-19 真机：答物料题时打「x」回「请点击下方菜单开始」，题再也找不回来。现在重发这道题（按钮照样能点）。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        question, = self.begin("LI-1")
        self.say("x")
        again, = self.replies[-1]
        self.assertEqual((again["text"], self.labels(again)), (question["text"], self.labels(question)))
        self.press(again, 0)
        self.negallow("LI-1", 0)
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])

    def test_unrelated_words_while_a_precheck_question_waits_ask_it_again(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        question, = self.begin("LI-1")
        self.say("x")
        miss, again = self.replies[-1]
        self.assertEqual(miss["text"], "No match for “x”")
        self.assertEqual((again["text"], self.labels(again)), (question["text"], self.labels(question)))
        self.press(again, 1)                              # 重出的按钮能点
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])
        self.say("เมนู")                                  # 没题在等答：菜单词照常交给菜单
        self.assertNotEqual(self.replies[-1], [again])

    def test_words_typed_while_an_item_question_waits_never_bring_the_menu_card(self):
        """12-01：兜底回菜单卡只在所有答题处理器都不认领之后——答题中打的普通字是答案，不出卡。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.begin("LI-1")
        self.say("x")
        self.assertNotIn("flex", [message.get("type") for message in self.replies[-1]])

    def test_numbers_typed_while_an_item_question_waits_are_answers_not_menu_numbers(self):
        """12-01 卡片编号：答题中打的数字（数量、编号等）是答案，不当卡片编号、不出卡。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        self.begin("LI-1")
        with patch.object(line_flow, "start") as start:
            for number in ("1", "3", "4"):
                self.say(number)
                self.assertNotIn("flex", [message.get("type") for message in self.replies[-1]])
        start.assert_not_called()

    def test_words_typed_while_a_precheck_question_waits_never_bring_the_menu_card(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        self.begin("LI-1")
        self.say("x")
        self.assertNotIn("flex", [message.get("type") for message in self.replies[-1]])

    def test_the_menu_word_while_a_question_waits_shows_the_card_then_the_question_again(self):
        """12-01：答题中打「เมนู」出菜单卡，会话不动，那道题在卡后重新带上（按钮照样能点）。"""
        self.add("LI-1", [self.row()], warehouse="WH-1")
        question, = self.begin("LI-1")
        self.say("เมนู")
        card, again = self.replies[-1]
        self.assertEqual(card["type"], "flex")
        self.assertEqual((again["text"], self.labels(again)), (question["text"], self.labels(question)))
        self.press(again, 0)
        self.negallow("LI-1", 0)
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])

    def other_card(self, action):
        """点另一张（已出卡的）卡片上的按钮：保存回「已过账」、取消回「已取消」。"""
        with patch.object(intake, "save_card", return_value={"name": "PD-1", "system_no": "PE-1"}), \
                patch.object(frappe, "get_doc", side_effect=lambda doctype, name=None: self.docs[name], create=True), \
                patch("pearnly_erp_portal.integrations.line_cards.saved", return_value={"type": "text", "text": "Posted · PE-1"}):
            self.tap(f"a={action}&n=LI-1")
        return self.replies[-1]

    def test_the_reply_exit_reads_the_same_session_keys(self):
        from pearnly_erp_portal.integrations import line_out

        self.assertEqual((line_out.STATE, line_out.ITEMS, line_out.PRECHECK),
                         (line_flow.STATE, self.items.ASKING, line_questions.line_ask.KEY))

    def test_replies_to_another_card_carry_the_open_item_question(self):
        """11-19 真机：B 的物料题在等答时点 A 卡「保存」，「已过账」成了最后一条，B 的按钮看不见了。现在末尾重带 B 的题，点它照样走。"""
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.add("LI-2", [self.row()], warehouse="WH-1")
        card, question = self.begin("LI-1", "LI-2")
        self.assertEqual(card, {"card": "LI-1"})
        posted, again = self.other_card("erp_save")
        self.assertEqual(posted["text"], "Posted · PE-1")
        self.assertEqual((again["text"], self.labels(again)), (question["text"], self.labels(question)))
        cancelled, again = self.other_card("erp_cancel")
        self.assertEqual((cancelled["text"], again["text"]), ("Cancelled", question["text"]))
        self.press(again, 0)
        self.negallow("LI-2", 0)
        self.assertEqual(self.replies[-1], [{"card": "LI-2"}])  # 问完不再重带

    def test_replies_to_another_card_carry_the_open_precheck_question(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.judge.docs["I:LI-2"] = [{**VAT, "subject": "two"}]
        card, question = self.begin("LI-1", "LI-2")
        posted, again = self.other_card("erp_save")
        self.assertEqual(posted["text"], "Posted · PE-1")
        self.assertEqual(again, question)                 # 同一题、同一组按钮（已发的那组仍有效）
        self.press(question, 1)
        self.assertEqual(self.judge.records[-1][1:], (["I:LI-2"], [{"key": precheck_card.item_key("vat", "two"), "value": "claim"}]))
        self.assertEqual(self.replies[-1], [{"card": "LI-2"}])

    def test_the_inventory_account_group_is_asked_before_the_card(self):
        """11-19 真机：账套里已有库存品、挂得最多的组不合格，新建库存品写账时才停下。判定现在出这一题（合格的组里选、按账套记住）。"""
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{"kind": "stock_group", "subject": "BOOK-1", "label": "69EXP\\TEST",
                                      "options": [{"code": "DM", "name": "DM · 11-04-01-00"}, {"code": "ST10", "name": "ST10"}]}]
        question, = self.begin("LI-1")
        self.assertEqual(self.labels(question), ["DM · 11-04-01-00", "ST10", "Cancel"])
        self.press(question, 0)
        self.assertEqual(self.judge.records[-1][2], [{"key": precheck_card.item_key("stock_group", "BOOK-1"), "value": "DM"}])
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])

    def test_no_fit_inventory_account_group_says_why_and_the_card_has_no_save(self):
        """没有合格的组可选（只能会计在 Express 里改科目）：卡底写那句现有原因，不放「保存」。"""
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.facts["I:LI-1"] = {"state": "not_writable", "reason": "stock_acc_group_missing"}
        self.assertEqual(self.begin("LI-1"), [{"card": "LI-1", "stop": "express.error.STOCK_ACC_GROUP_UNFIT"}])

    def test_a_wait_a_person_must_clear_is_said_before_the_card_and_save_stays(self):
        """12-03 B 下半截：判定在等要人处理的事（没有能写的电脑、电脑没开…）：卡前先说那句原因，卡上「保存」照留；在读的不说。"""
        from pearnly_erp_portal.express import pending

        self.enterContext(patch.object(pending, "_", _same))  # 候选车道没有翻译缓存
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.facts["I:LI-1"] = {"state": "waiting", "reason": "express.masters_offline", "wait": "offline"}
        first, card = self.begin("LI-1")
        self.assertEqual(card, {"card": "LI-1"})
        self.assertEqual(first["type"], "text")
        self.assertIn("express.reason.offline", first["text"])

    def test_a_computer_that_is_off_is_said_before_the_card_even_when_the_masters_are_read(self):
        """12-03 真机 1a：主档早已读过、能写这本账套的电脑都关着：出卡前先说「电脑离线」，卡上「保存」照留。"""
        from pearnly_erp_portal.express import pending, push

        self.enterContext(patch.object(pending, "_", _same))
        self.enterContext(patch.object(push, "linked", return_value=True))
        self.enterContext(patch.object(self.items, "_book", return_value={"key": "BK-1"}))
        self.enterContext(patch.object(push, "idle_note", return_value="express.cc_desktop_offline"))
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        first, card = self.begin("LI-1")
        self.assertEqual((first["text"], card), ("express.reason.offline", {"card": "LI-1"}))

    def test_only_new_and_expense_are_kept_for_a_book_that_is_away(self):
        """D-289：选过的账套不在时答的「新建」「记费用」记在它名下、回来不再问；选已有物料的编码核不了是不是那本里的，不记。"""
        doc = self.add("LI-1", [{**self.row(True), "new": True}, self.row(True, "service"), self.row(True, product="P1")], warehouse="WH-1")
        with patch("pearnly_erp_portal.express.book_codes.code_in", return_value="PN01"), \
                patch.object(frappe.db, "get_value", return_value=frappe._dict(express_code="PN01")), \
                patch("pearnly_erp_portal.express.item_codes.written"):
            self.assertEqual(self.items.remember_express_items(doc, [0, 1, 2]), 3)
            self.express_items.clear()
            with patch("pearnly_erp_portal.express.book_match.answer_book", return_value=("BK", False)):
                self.assertEqual(self.items.remember_express_items(doc, [0, 1, 2]), 2)
        self.assertEqual([args[3] for args in self.express_items], ["__new__", "__expense__"])

    def test_a_ticket_still_reading_its_masters_asks_after_the_read_instead_of_a_bare_card(self):
        """12-03 E11-B：主档还在读（判定等待、会自己好）：不直接出卡，先说「对方 · 单号 / 正在读取」并挂在主档读完上；读完接着问
        剩下的题（抵不抵…）再出卡。每张只等一次，第二次照出卡。"""
        from pearnly_core.line_ui import receipt as line_receipt

        self.enterContext(patch.object(line_questions, "_", _same))  # 候选车道没有翻译缓存
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.facts["I:LI-1"] = {"state": "waiting", "reason": "express.masters_reading", "wait": "reading"}
        watched = []
        self.enterContext(patch.object(line_questions, "_read_topic", return_value="cc-request:erp_masters:BK-1"))
        on_mrerp = self.enterContext(patch.object(line_questions, "_on_mrerp", return_value=False))
        self.enterContext(patch.object(line_receipt, "watch", side_effect=lambda key, to, **kw: watched.append((key, to, kw))
                                       or True))
        sent = []
        self.enterContext(patch.object(line_questions, "send", side_effect=lambda to, messages, token="": sent.append(messages)))
        note, = self.begin("LI-1")
        self.assertIn("express.reason.reading", note["text"])
        on_mrerp.return_value = True  # 接 MR.ERP 的说在读 MR.ERP（D-301）
        self.assertIn("Reading from MR.ERP", line_questions._reading(self.docs["LI-1"])["text"])
        self.assertEqual(self.labels(note), ["Continue"])  # 12-18：读完不推，点【继续】接着问
        (key, _to, kw), = watched
        self.assertEqual(kw["topics"], ["cc-request:erp_masters:BK-1"])
        self.assertEqual(kw["args"]["name"], "LI-1")
        # 读完：账套里认出了，这张还有一题（小票税额抵不抵）
        self.judge.facts.clear()
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        frappe.session.user = "buyer"
        before = len(sent)
        try:
            line_questions.read_done(**kw["args"])
            self.assertEqual(len(sent), before)  # 读完不发（不推送）
            line_questions.more(kw["args"]["line_user_id"], "tok-continue")  # 点那句的【继续】
        finally:
            frappe.session.user = "Guest"
        question, = sent[-1]
        self.assertEqual(self.labels(question)[0], "expense")
        self.press(question, 0)
        self.assertEqual(sent[-1], [{"card": "LI-1"}])  # 答完出卡（`send` 在这条里换成了记录）
        # 同一张再判出在读（例如又读一次）：不再挂，照出卡
        self.judge.facts["I:LI-1"] = {"state": "waiting", "reason": "express.masters_reading", "wait": "reading"}
        payload = line_flow.choices("U1")
        self.assertEqual(line_questions._finished(payload, self.docs["LI-1"]), [{"card": "LI-1"}])
        self.assertEqual(len(watched), 1)

    def test_a_ticket_with_nothing_to_ask_gets_its_card_at_once(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s", "value": "claim", "source": precheck_card.REMEMBERED}]
        self.assertEqual(self.begin("LI-1"), [{"card": "LI-1"}])
        self.assertEqual(self.judge.records, [])

    def test_a_recommendation_not_tapped_does_not_move_on(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        question, = self.begin("LI-1")
        self.assertEqual(self.labels(question)[0], "expense")
        self.say("ok")                                    # 不是编号、也不是搜索题：回没找到并重问这一题
        self.assertEqual(self.replies[-1][0]["text"], "No match for “{0}”".replace("{0}", "ok"))
        self.assertEqual(self.replies[-1][1]["text"], question["text"])
        self.assertEqual(self.judge.records, [])          # 推荐只是推荐：没点不记、不出卡
        self.assertNotIn({"card": "LI-1"}, self.all_messages())

    def test_a_refused_answer_says_why_and_asks_again(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        self.judge.refuse.add("claim")
        question, = self.begin("LI-1")
        self.press(question, 1)
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Not accepted"})
        self.assertEqual(self.labels(self.replies[-1][1]), self.labels(question))
        self.assertNotIn({"card": "LI-1"}, self.all_messages())
        self.press(self.replies[-1][1], 0)
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])

    def test_cancel_on_a_precheck_question_voids_the_ticket(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        question, = self.begin("LI-1")
        self.press(question, len(question["quickReply"]["items"]) - 1)  # 「取消」
        self.assertEqual(self.cancelled, ["LI-1"])
        self.assertEqual(self.replies[-1], [{"type": "text", "text": "Cancelled"}])
        self.assertNotIn({"card": "LI-1"}, self.all_messages())
        self.press(question, 0)                           # 取消后旧按钮无效
        self.assertEqual(self.last_text(), "This option is no longer current")
        self.assertEqual(self.judge.records, [])

    def test_a_new_ticket_while_answering_waits_and_answers_stay_on_their_own_ticket(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "one"}]
        self.judge.docs["I:LI-2"] = [{**VAT, "subject": "two"}]
        asked, = self.begin("LI-1")
        first, = self.begin("LI-2")                       # 答题中来的新票：排队，不出卡、不插题；LI-1 那道题的按钮挂在「排队中」上
        self.assertEqual(first["text"], "line.queue.waiting")
        self.assertEqual(self.labels(first), self.labels(asked))
        self.press(first, 0)                              # 重出的这一组按钮照样能点
        self.assertEqual(self.judge.records[-1][1], ["I:LI-1"])  # 答案只记给 LI-1
        card, second = self.replies[-1]
        self.assertEqual(card, {"card": "LI-1"})
        self.assertEqual(second["text"].splitlines()[0], "Acme · LI-2")
        self.press(first, 1)                              # LI-1 的旧按钮点在 LI-2 的题上：无效，不串单
        self.assertEqual(self.last_text(), "This option is no longer current")
        self.assertEqual(len(self.judge.records), 1)
        self.press(second, 1)
        self.assertEqual(self.judge.records[-1][1:], (["I:LI-2"], [{"key": precheck_card.item_key("vat", "two"),
                                                                     "value": "claim"}]))
        self.assertEqual(self.replies[-1], [{"card": "LI-2"}])

    def test_an_expired_session_asks_again_and_a_settled_document_is_left_alone(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        question, = self.begin("LI-1")
        self.sessions.pop("U1")                           # 30 分钟过了
        self.press(question, 0)
        self.assertEqual(self.replies[-1][-1]["text"], question["text"])   # 旧答案不认，这一题重新问（12-22）
        self.assertEqual(self.judge.records, [])
        self.docs["LI-1"].status = "cancelled"            # 已在别处处理掉
        frappe.db.count.side_effect = self.ready_count
        self.sessions.pop("U1")
        self.press(question, 0)
        self.assertEqual(self.replies[-1], [{"type": "text", "text": "This option is no longer current"}])
        self.assertNotIn("U1", self.sessions)             # 不重建会话（别的流程的会话不被盖掉）
        self.assertEqual(self.judge.records, [])
        self.assertNotIn({"card": "LI-1"}, self.all_messages())

    def test_choosing_purchase_again_keeps_the_open_question(self):
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.judge.docs["I:LI-1"] = [{**VAT, "subject": "s"}]
        question, = self.begin("LI-1")
        with patch("pearnly_erp_portal.masters.company.allowed_companies", return_value=["CO-1", "CO-2"]), \
                patch.object(line_flow, "_options", return_value=[("upload", "Upload and recognise")]), \
                patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"):
            self.tap("a=mode:purchase")                   # 答题中又点菜单「ซื้อ」重选
            self.tap("a=erp&s=cancel")                    # 再取消重选
        self.press(question, 0)
        self.assertEqual(self.replies[-1], [{"card": "LI-1"}])


class AskBeforeSave(LineItemsBase):
    """D-115（12-25 三星）：同一批两张票同一个新品名、单位写得不一样，第二张出卡时单位题还没有（那件物料是第一张保存才建出来的）；
    点「保存」原来只回「单位 · 品名」+【编辑】，不说要做什么。应有：照出卡前那套在 LINE 里接着问这道题，答完照常保存（不再出卡、不用再点）；
    LINE 里问不出题的（只能在编辑页定的）照旧回要定的项 +【编辑】。"""

    UNIT = {"kind": "unit", "subject": "erp-intake:LI-1:0:unit", "label": "Lock LK25C",
            "options": [{"code": "กล่อง", "name": "กล่อง"}, {"code": "อัน", "name": "อัน"}]}

    def setUp(self):
        super().setUp()
        self.saved = []
        self.preflight_needed = []

        def save(name):
            open_items = intake.unanswered(self.docs[name])
            if open_items:
                return {"needed": open_items, "open": True}
            if self.preflight_needed:
                return {"needed": list(self.preflight_needed)}
            self.saved.append(name)
            return {"name": "PD-1", "system_no": "PE-0001"}

        self.enterContext(patch.object(intake, "save_card", side_effect=save))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda doctype, name=None, **kw: self.docs[name]))
        from pearnly_erp_portal.integrations import line_cards

        self.enterContext(patch.object(line_cards, "result", side_effect=lambda doc, result=None, final=False, name="":
                                       {"saved": doc.name}))
        self.enterContext(patch.object(line_cards, "_", _same))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))
        self.add("LI-1", [self.row(True, product="P1")], warehouse="WH-1")
        self.docs["LI-1"].sent_by, self.docs["LI-1"].line_user_id = "buyer", "U1"
        self.assertEqual(self.begin("LI-1"), [{"card": "LI-1"}])   # 出卡时还没有单位题
        self.judge.docs["I:LI-1"] = [dict(self.UNIT)]              # 同一批另一张保存、建出了这件物料

    def save(self):
        self.tap("a=erp_save&n=LI-1")
        return self.replies[-1]

    def test_save_asks_the_open_unit_in_line_and_saves_once_it_is_answered(self):
        question, = self.save()
        self.assertEqual(self.labels(question), ["กล่อง", "อัน", "Cancel"])   # 已有的单位题，不是「编辑」
        self.assertEqual(self.saved, [])
        self.press(question, 1)
        self.assertEqual(self.judge.records[-1][2], [{"key": precheck_card.item_key("unit", self.UNIT["subject"]), "value": "อัน"}])
        self.assertEqual(self.saved, ["LI-1"])                    # 答完照常保存，不再出卡、不用再点
        self.assertIn({"saved": "LI-1"}, self.replies[-1])
        self.assertNotIn({"card": "LI-1"}, self.replies[-1])
        self.assertNotIn(line_questions.SAVE_AFTER, self.sessions["U1"]["payload"])

    def test_save_asks_even_after_the_line_session_ran_out(self):
        self.sessions.pop("U1")
        question, = self.save()
        self.assertEqual(self.labels(question), ["กล่อง", "อัน", "Cancel"])
        self.press(question, 0)
        self.assertEqual(self.saved, ["LI-1"])

    def test_cancel_on_the_question_cancels_the_card_as_before(self):
        question, = self.save()
        self.press(question, 2)
        self.assertEqual((self.cancelled, self.saved), (["LI-1"], []))
        self.assertNotIn(line_questions.SAVE_AFTER, self.sessions["U1"]["payload"])

    def test_a_ticket_that_waits_for_the_ledger_once_answered_is_saved_not_parked(self):
        # 审查（12-25）：答完时判定是「在等电脑读主档」，出卡前那套会先挂着等读完；保存时接着问的不挂（不丢卡、不留到别的票那一步才存），
        # 就此保存（ERP 单据保存即入账，Express 那边读到后自己补写）
        question, = self.save()
        self.judge.facts["I:LI-1"] = {"state": "waiting", "reason": "Reading the chart of accounts"}
        self.judge.docs["I:LI-1"] = []
        with patch.object(self.judge, "record", side_effect=lambda company, doc_ids, answers: {
                **self.judge.card(company, doc_ids), "writable": [], "held": []}):
            self.press(question, 0)
        self.assertEqual(self.saved, ["LI-1"])
        self.assertIn({"saved": "LI-1"}, self.replies[-1])
        self.assertNotIn(line_questions.READING, self.sessions["U1"]["payload"])

    def test_other_tickets_queued_meanwhile_still_get_their_card_after_the_save(self):
        # 审查（12-25）：保存这一步里别的票照常接着开始（出卡 / 出题），不被保存那一步吞掉
        question, = self.save()
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.docs["LI-2"].sent_by = "buyer"
        payload = self.sessions["U1"]["payload"]
        payload[line_questions.WAITING] = ["LI-2"]
        self.press(question, 0)
        self.assertEqual(self.saved, ["LI-1"])
        self.assertEqual(self.replies[-1][:2], [{"saved": "LI-1"}, {"card": "LI-2"}])

    def test_a_linked_company_waits_for_the_write_receipt_like_the_card_save_with_the_next_ticket_after_the_result(self):
        # 接 Express 的公司：存下后照卡片「保存」等写账回执（先三个点，结果用这次的回复令牌回；等不到回「录入中」、记欠条），
        # 排着的下一张照常开始，它的卡跟在结果 / 兜底后面一起回（回复令牌只能用一次）
        from pearnly_erp_portal.integrations import line_cards

        question, = self.save()
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.docs["LI-2"].sent_by = "buyer"
        self.sessions["U1"]["payload"][line_questions.WAITING] = ["LI-2"]
        with patch.object(line_cards, "result", return_value=None), \
                patch.object(line_cards, "recorded", return_value=("Purchase Document", "PD-1")), \
                patch("pearnly_core.line_ui.receipt.start", return_value=True) as start:
            self.press(question, 0)
        self.assertEqual(self.saved, ["LI-1"])
        key, to, token, fallback = start.call_args.args
        self.assertEqual((to, token), ("U1", "r"))                               # 这次的回复令牌交给等回执
        self.assertEqual(fallback[0]["quickReply"]["items"][0]["action"]["label"], "View result")
        self.assertEqual(fallback[1:], [{"card": "LI-2"}])
        self.assertEqual(start.call_args.kwargs["args"]["then"], [{"card": "LI-2"}])
        self.assertTrue(start.call_args.kwargs["owed"])                          # 回了兜底记欠条，没写成的之后推一次
        self.assertIsNone(getattr(frappe.local, line_questions.AWAITING, None))
        doc = self.docs["LI-1"]
        with patch.object(line_cards, "result", return_value={"saved": "PD-1"}), \
                patch.object(frappe, "get_doc", return_value=doc):
            self.assertEqual(line_cards.resume("LI-1", "PD-1", [{"card": "LI-2"}]), [{"saved": "PD-1"}, {"card": "LI-2"}])

    def busy_save(self):
        """正在答 LI-2 的单位题时点 LI-1 的「保存」。回 LI-2 的那道题。"""
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.docs["LI-2"].sent_by, self.docs["LI-2"].line_user_id = "buyer", "U1"
        self.judge.docs["I:LI-2"] = [dict(self.UNIT, subject="erp-intake:LI-2:0:unit", label="Second item")]
        asked = self.begin("LI-2")[-1]
        self.save()
        return asked

    def test_save_while_another_ticket_is_being_asked_queues_it_and_saves_after_its_own_answers(self):
        # D-124（12-26 三星）：正在答别的票时点「保存」，原来只回「单位 · 品名」，【编辑】又被在问的那道题顶掉
        asked = self.busy_save()
        self.assertEqual([(row["text"], self.labels(row)) for row in self.replies[-1]], [("line.queue.waiting", self.labels(asked))])
        payload = self.sessions["U1"]["payload"]
        self.assertEqual((payload[line_questions.WAITING], payload[line_questions.SAVE_AFTER]), (["LI-1"], ["LI-1"]))
        self.save()                                              # 再点一次：不排两遍
        self.assertEqual(self.sessions["U1"]["payload"][line_questions.WAITING], ["LI-1"])
        self.press(asked, 1)                                     # LI-2 答完出卡，接着问 LI-1
        self.assertEqual(self.replies[-1][0], {"card": "LI-2"})
        self.assertIn("Lock LK25C", self.replies[-1][-1]["text"])
        self.assertEqual(self.saved, [])
        self.press(self.replies[-1][-1], 0)
        self.assertEqual(self.saved, ["LI-1"])                   # 问完就存，不再出它的卡
        self.assertIn({"saved": "LI-1"}, self.replies[-1])
        self.assertNotIn({"card": "LI-1"}, self.replies[-1])
        self.assertNotIn(line_questions.SAVE_AFTER, self.sessions["U1"]["payload"])

    def test_save_on_the_ticket_being_asked_shows_its_question_again(self):
        question, = self.save()
        again, = self.save()
        self.assertEqual((again["text"], self.labels(again)), (question["text"], self.labels(question)))
        self.assertFalse(self.sessions["U1"]["payload"].get(line_questions.WAITING))

    def test_a_queued_save_cancelled_from_its_card_is_neither_asked_nor_saved(self):
        asked = self.busy_save()
        self.gone("LI-1", intake.CANCELLED)
        self.press(asked, 1)
        self.assertEqual((self.replies[-1], self.saved), ([{"card": "LI-2"}], []))
        self.assertNotIn(line_questions.SAVE_AFTER, self.sessions["U1"]["payload"])

    def test_one_reply_waits_for_one_write_receipt_and_the_next_queued_save_starts_on_continue(self):
        # 一个回复令牌只等得了一张的写账回执：同一步里第二张问完要保存的停在「还有 N 张」+【继续】，点了再存，不把前一张的结果弄丢
        from pearnly_erp_portal.integrations import line_cards

        asked = self.busy_save()
        self.add("LI-3", [self.row(True, product="P3")], warehouse="WH-1")
        self.docs["LI-3"].sent_by, self.docs["LI-3"].line_user_id = "buyer", "U1"
        payload = self.sessions["U1"]["payload"]
        payload[line_questions.WAITING], payload[line_questions.SAVE_AFTER] = ["LI-1", "LI-3"], ["LI-1", "LI-3"]
        self.judge.docs["I:LI-1"] = []                           # 轮到时两张都没有题了
        with patch.object(line_cards, "result", return_value=None), \
                patch.object(line_cards, "recorded", return_value=("Purchase Document", "PD-1")), \
                patch("pearnly_core.line_ui.receipt.start", return_value=True) as start:
            self.press(asked, 1)
            self.assertEqual(self.saved, ["LI-1"])
            then = start.call_args.kwargs["args"]["then"]
            self.assertEqual((then[0], self.labels(then[-1]), len(then)), ({"card": "LI-2"}, ["Continue"], 2))
            self.press(then[-1], 0)
            self.assertEqual((self.saved, start.call_count), (["LI-1", "LI-3"], 2))
        self.assertNotIn(line_questions.SAVE_AFTER, self.sessions["U1"]["payload"])

    def gone(self, name, status):
        """这张从题以外的地方处理掉了（卡片上点「取消」、网页上提交）。"""
        self.docs[name].status = status

    def test_cancelling_from_the_card_takes_the_open_question_with_it(self):
        # D-120（12-26 三星）：出了单位题不答，往上在这张卡上点「取消」——票作废了，题还在：之后每条回复都带着它，点选项永远回「已失效」加同一题
        frappe.db.count.side_effect = lambda doctype, filters: sum(self.docs[name].status == filters["status"] for name in filters["name"][1])
        question, = self.save()
        with patch.object(intake, "cancel_card", side_effect=lambda name: self.gone(name, intake.CANCELLED) or {"cancelled": True}):
            self.tap("a=erp_cancel&n=LI-1")
        self.assertEqual(self.replies[-1], [{"type": "text", "text": "Cancelled"}])           # 不再带着那道题
        self.press(question, 0)                                                                # 旧按钮：回已失效，也不再带
        self.assertEqual([row["text"] for row in self.replies[-1]], ["This option is no longer current"])
        self.assertEqual((self.saved, self.judge.records), ([], []))
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
        self.assertEqual(self.begin("LI-2"), [{"card": "LI-2"}])                               # 后来的票照常出卡，不排在死题后面
        self.assertNotIn(line_questions.SAVE_AFTER, self.sessions["U1"]["payload"])

    def test_a_ticket_submitted_on_the_web_meanwhile_does_not_leave_its_question_behind(self):
        for status in (intake.CONFIRMED, intake.CANCELLED):
            with self.subTest(status=status):
                self.docs["LI-1"].status = intake.READY
                self.save()
                self.gone("LI-1", status)
                self.assertIsNone(line_questions.open_question("U1"))
                self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1")
                self.assertEqual(self.begin("LI-2"), [{"card": "LI-2"}])

    def test_an_item_question_goes_with_its_ticket_too(self):
        self.add("LI-3", [self.row()], warehouse="WH-1")
        self.assertIn("quickReply", self.begin("LI-3")[-1])                                     # 物料题在等答
        self.gone("LI-3", intake.CANCELLED)
        self.add("LI-4", [self.row(True, product="P2")], warehouse="WH-1")
        self.assertEqual(self.begin("LI-4"), [{"card": "LI-4"}])

    def page_after_a_waiting_save(self, queued):
        """答完就保存、在等写账回执，后面还排着 ``queued`` 张：LINE 一次最多回 5 条，结果 / 兜底占一条，这一页一条都不能被截掉。"""
        from pearnly_erp_portal.integrations import line_cards

        question, = self.save()
        names = [f"LI-{index + 2}" for index in range(queued)]
        for name in names:
            self.add(name, [self.row(True, product="P2")], warehouse="WH-1")
            self.docs[name].sent_by = "buyer"
        self.sessions["U1"]["payload"][line_questions.WAITING] = list(names)
        with patch.object(line_cards, "result", return_value=None), \
                patch.object(line_cards, "recorded", return_value=("Purchase Document", "PD-1")), \
                patch("pearnly_core.line_ui.receipt.start", return_value=True) as start:
            self.press(question, 0)
        fallback, then = start.call_args.args[3], start.call_args.kwargs["args"]["then"]
        self.assertEqual(fallback[1:], then)
        self.assertLessEqual(len(fallback), 5)
        payload = self.sessions["U1"]["payload"]
        kept = [row["card"] for row in payload.get(line_questions.CARRY) or []] + list(payload.get(line_questions.WAITING) or [])
        self.assertEqual([row["card"] for row in then if "card" in row] + kept, names)   # 一张都不少：出了的加留着的
        self.assertEqual("quickReply" in then[-1], bool(kept))                           # 有留着的，最后一条是【继续】

    def test_four_tickets_after_a_save_that_waits_fit_with_the_result(self):
        self.page_after_a_waiting_save(4)

    def test_five_tickets_after_a_save_that_waits_leave_room_for_the_result(self):
        self.page_after_a_waiting_save(5)   # 审查（12-26）：原来 5 张卡加结果 6 条，第 5 张被截掉、再也看不到

    def test_six_tickets_after_a_save_that_waits_keep_the_continue_button(self):
        self.page_after_a_waiting_save(6)

    def test_a_failure_while_asking_on_save_still_answers_what_is_needed_with_edit(self):
        with patch.object(line_questions, "_head", side_effect=RuntimeError("boom")), \
                patch.object(line_questions.frappe, "log_error") as log:
            reply, = self.save()
        self.assertEqual(reply["quickReply"]["items"][0]["action"]["label"], "Edit")
        self.assertEqual(self.saved, [])
        self.assertEqual([c.kwargs.get("title") for c in log.call_args_list].count("ERP LINE save question failed"), 1)

    def test_what_line_cannot_ask_still_says_what_is_needed_with_edit(self):
        # Express 那侧提交前才判出的（`express.api.preflight`），出卡前那套问不出题：照旧回要定的项 +【编辑】，会话不动
        self.judge.docs["I:LI-1"] = []
        self.preflight_needed = [{"kind": "account", "label": "Freight"}]
        before = copy.deepcopy(self.sessions["U1"])
        reply, = self.save()
        self.assertEqual(reply["text"], "express.kind.account · Freight")
        self.assertEqual(reply["quickReply"]["items"][0]["action"]["label"], "Edit")
        self.assertEqual(self.sessions["U1"], before)
        self.assertEqual(self.saved, [])


class AskHeld(LineItemsBase):
    """保存以后写账停在「要人选」（12-27 三星，D-142：公司第一次推 MR.ERP，导入菜单那时才读得到；D-138：对方档要现读才知道）：原来只回
    「失败 · 待选择 · …」+【编辑】，再点「保存」还是同一句。应有：在 LINE 里把题接着问出来，答完照原来的路径再写、回结果。"""

    MENU = {"kind": "mrerp_menu", "subject": "purchase", "label": "purchase", "options": [{"code": "68", "name": "68 · ซื้อ"}, {"code": "454", "name": "454 · ซื้อ 2"}]}
    FAILED = {"type": "text", "text": "Failed · Needs a choice"}

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.express import precheck
        from pearnly_erp_portal.integrations import line_cards

        self.enterContext(patch.object(line_cards, "_", _same))
        self.cards, self.held, self.again = line_cards, {"PD-1"}, []

        def resume(company, doc_ids):
            self.again.append((company, list(doc_ids)))
            self.held.discard("PD-1")

        self.enterContext(patch.object(precheck, "held_for_choice", side_effect=lambda _doctype, name: name in self.held))
        self.enterContext(patch.object(precheck, "resume", side_effect=resume))
        self.enterContext(patch.object(line_cards, "result", side_effect=lambda doc, result=None, final=False, name="":
                                       self.FAILED if self.held else {"saved": doc.name}))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda doctype, name=None, **kw: self.docs[name]))
        self.start = self.enterContext(patch("pearnly_core.line_ui.receipt.start", return_value=True))
        self.enterContext(patch("pearnly_core.line_ui.receipt.pending", return_value=True))  # 登记是替身：当还在等
        self.settled = self.enterContext(patch("pearnly_core.line_ui.receipt.settle"))
        self.saved_doc("LI-1", "PD-1")
        self.judge.docs["I:LI-1"] = [dict(self.MENU)]

    def saved_doc(self, name, purchase):
        doc = self.add(name, [self.row(True, product="P1")], warehouse="WH-1")
        doc.status, doc.purchase, doc.sent_by, doc.line_user_id = intake.CONFIRMED, purchase, "buyer", "U1"
        return doc

    def resume(self, then=()):
        frappe.session.user = "buyer"
        try:
            return self.cards.resume("LI-1", "PD-1", then)
        finally:
            frappe.session.user = "Guest"

    def test_the_question_takes_the_place_of_the_failure_and_the_answer_writes_again(self):
        question, = self.resume()
        self.assertEqual(self.labels(question)[-1], "Cancel")
        self.assertIn("454", question["text"] + "".join(self.labels(question)))
        self.press(question, 1)
        self.assertEqual(self.judge.records[-1][2], [{"key": precheck_card.item_key("mrerp_menu", "purchase"), "value": "454"}])
        self.assertEqual(self.again, [("CO-1", ["P:PD-1"])])         # 照待处理里答完的那条路再写，不是再存一张
        self.assertEqual(self.start.call_args.args[0], "erp:doc:Purchase Document:PD-1")  # 这一步的回复等它的结果
        self.settled.assert_called_once()
        self.assertEqual(self.settled.call_args.args[1], [{"saved": "LI-1"}])
        self.assertEqual(self.cancelled, [])

    def test_a_push_after_the_fallback_and_the_view_result_button_ask_it_too(self):
        frappe.db.get_value.return_value = {"ledger_state": "held", "ledger_reason": "choice_needed:mrerp"}
        frappe.db.get_value.return_value = frappe._dict(frappe.db.get_value.return_value) if hasattr(frappe, "_dict") else SimpleNamespace(
            get=lambda key, default=None: {"ledger_state": "held", "ledger_reason": "choice_needed:mrerp"}.get(key, default))
        frappe.session.user = "buyer"
        try:
            question, = self.cards.owed("LI-1", "PD-1")
        finally:
            frappe.session.user = "Guest"
        self.assertEqual(self.labels(question)[-1], "Cancel")
        self.sessions.pop("U1")                                      # 会话过期以后点【查看结果】：照样问
        self.tap("a=erp_result&n=LI-1")
        self.assertEqual(self.labels(self.replies[-1][-1]), self.labels(question))

    def test_nothing_to_ask_here_keeps_the_reason_and_edit(self):
        self.judge.docs["I:LI-1"] = []
        before = copy.deepcopy(self.sessions)
        self.assertEqual(self.resume(), [self.FAILED])
        self.assertEqual((self.sessions, self.again), (before, []))
        self.held.clear()                                            # 写成了：照旧回结果，不动会话
        self.assertEqual(self.resume([{"card": "LI-2"}]), [{"saved": "LI-1"}, {"card": "LI-2"}])

    def test_answered_elsewhere_a_tap_writes_it_again(self):
        """D-151：这一题在网页上（或同一家的另一张单上）答过了，这张还停着：点【查看结果】、已存过再点「保存」都接着写、等它的结果；
        自动回结果的那几处不写（写了又停在同一处时不会来回重写）。"""
        self.judge.memory[("mrerp_menu", "purchase")] = "454"
        self.assertEqual((self.resume(), self.again), ([self.FAILED], []))
        self.tap("a=erp_result&n=LI-1")
        self.assertEqual(self.again, [("CO-1", ["P:PD-1"])])
        self.assertEqual(self.start.call_args.args[0], "erp:doc:Purchase Document:PD-1")
        self.assertEqual(self.settled.call_args.args[1], [{"saved": "LI-1"}])
        self.held.add("PD-1")
        with patch.object(intake, "save_card", return_value={"name": "PD-1", "duplicate": True}):
            self.tap("a=erp_save&n=LI-1")
        self.assertEqual(len(self.again), 2)
        self.assertIsNone(getattr(frappe.local, line_questions.AWAITING, None))
        self.held.add("PD-1")
        with patch.object(intake, "cancel_card", return_value={"name": "PD-1", "duplicate": True}):
            self.tap("a=erp_cancel&n=LI-1")
        self.assertEqual(len(self.again), 2)                         # 点「取消」绝不写账

    def test_save_tapped_again_on_a_failed_write_sends_it_again(self):
        """D-165：写账失败、确定没写进去的，再点卡片「保存」就再交一次、等它的结果（原来只把旧的失败再说一遍）；【查看结果】、「取消」不交，
        不能再交的（结果不明、没有权限）与出错的照旧回此刻的结果。"""
        from pearnly_erp_portal.express import api, precheck

        self.enterContext(patch.object(precheck, "held_for_choice", return_value=False))   # 不是停在「要人选」：真失败
        self.judge.docs["I:LI-1"] = []
        sent = []

        def resend(doctype, name, _seen=None):
            sent.append((doctype, name))
            self.held.discard("PD-1")
            ledger["state"] = "queued"
            return True

        ledger = {"state": "failed"}
        self.enterContext(patch.object(frappe.db, "get_value", side_effect=lambda doctype, name, field, **kw: ledger["state"] if isinstance(field, str) else {"ledger_state": ledger["state"]}))
        with patch.object(api, "resend", side_effect=resend) as send, patch.object(frappe, "log_error") as logged, \
                patch.object(frappe, "get_traceback", return_value=""), \
                patch.object(intake, "save_card", return_value={"name": "PD-1", "duplicate": True}), \
                patch.object(intake, "cancel_card", return_value={"name": "PD-1", "duplicate": True}):
            self.tap("a=erp_result&n=LI-1")
            self.tap("a=erp_cancel&n=LI-1")
            self.assertEqual((sent, self.replies[-1][0]), ([], self.FAILED))
            self.tap("a=erp_save&n=LI-1")
            self.assertEqual(sent, [("Purchase Document", "PD-1")])
            self.assertEqual(self.start.call_args.args[0], "erp:doc:Purchase Document:PD-1")
            self.assertEqual(self.settled.call_args.args[1], [{"saved": "LI-1"}])
            self.assertIsNone(getattr(frappe.local, line_questions.AWAITING, None))
            self.held.add("PD-1")
            ledger["state"] = "failed"
            for refused in ([False], frappe.PermissionError("no"), RuntimeError("busy")):
                send.side_effect = refused
                replies = len(self.replies)
                self.tap("a=erp_save&n=LI-1")
                self.assertEqual((len(self.replies), self.replies[-1][0]), (replies + 1, self.FAILED), refused)
            self.assertEqual([call.kwargs.get("title") for call in logged.call_args_list].count("ERP LINE save again failed"), 1)   # 没有权限的不算出错
            # 放回排队以后撞锁、或连点两次第二下没交成：单已在路上，照「保存」等结果，不回旧的「失败」
            ledger["state"], send.side_effect, count = "queued", [False], self.settled.call_count
            replies = len(self.replies)
            self.tap("a=erp_save&n=LI-1")
            self.assertEqual((self.settled.call_count, len(self.replies)), (count + 1, replies))

    def test_saving_again_that_starts_over_keeps_what_it_saw_first(self):
        """独立审查（12-28）：第一次在锁上等超时、整笔重来，这中间单被人推了又撤回：重来时不许把「已撤回」当成新点的一次——点的时候
        看到的样子在重来的外面记下，变了就不交。"""
        from pearnly_erp_portal.express import api, precheck

        self.enterContext(patch.object(precheck, "held_for_choice", return_value=False))
        self.judge.docs["I:LI-1"] = []
        row, seen = {"ledger_state": "failed", "ledger_reason": "x", "ledger_job": "J1"}, []
        found = lambda doctype, name, field, **kw: row["ledger_state"] if isinstance(field, str) else SimpleNamespace(  # noqa: E731
            get=dict(row).get, **row)

        def resend(doctype, name, was=None):
            seen.append((was.get("ledger_state"), was.get("ledger_reason"), was.get("ledger_job")))
            if len(seen) == 1:
                row.update(ledger_state="held", ledger_reason="express.withdrawn", ledger_job=None)
                raise RuntimeError("lock")
            return False

        def retried(change, *args, busy=False):
            try:
                return change(*args)
            except RuntimeError:
                return change(*args)

        with patch.object(api, "resend", side_effect=resend), patch.object(frappe.db, "get_value", side_effect=found), \
                patch("pearnly_core.transaction.conflicts.retried", side_effect=retried), \
                patch.object(intake, "save_card", return_value={"name": "PD-1", "duplicate": True}):
            self.tap("a=erp_save&n=LI-1")
        self.assertEqual(seen, [("failed", "x", "J1")] * 2)
        self.assertEqual(self.replies[-1][0], self.FAILED)

    def test_a_tap_does_not_write_what_is_not_settled(self):
        """还差题的照旧出题；判定在等电脑、写不了的照旧回原因；接着写出错的回此刻的结果。"""
        self.tap("a=erp_result&n=LI-1")
        self.assertEqual((self.labels(self.replies[-1][-1])[-1], self.again), ("Cancel", []))
        self.sessions.pop("U1")
        self.judge.docs["I:LI-1"] = []
        self.judge.facts["I:LI-1"] = {"state": precheck_card.WAITING, "reason": "masters_wait"}
        self.tap("a=erp_result&n=LI-1")
        self.assertEqual((self.replies[-1][0], self.again), (self.FAILED, []))
        from pearnly_erp_portal.express import precheck

        self.judge.facts.clear()
        with patch.object(precheck, "resume", side_effect=RuntimeError("busy")), patch.object(frappe, "log_error") as logged, \
                patch.object(frappe, "get_traceback", return_value=""):
            self.tap("a=erp_result&n=LI-1")
        self.assertIn("ERP LINE write after the answer failed", [call.kwargs.get("title") for call in logged.call_args_list])
        self.assertEqual(self.replies[-1][0], self.FAILED)

    def test_cancel_leaves_the_document_and_says_its_result(self):
        question, = self.resume()
        self.press(question, len(self.labels(question)) - 1)
        self.assertEqual((self.cancelled, self.again), ([], []))     # 单已存成：不作废
        self.assertIn(self.FAILED, self.replies[-1])
        self.assertFalse(line_questions.line_ask.asking(self.sessions["U1"]["payload"]))

    def test_while_another_ticket_is_asked_it_waits_its_turn(self):
        self.add("LI-2", [self.row(True, product="P2")], warehouse="WH-1").sent_by = "buyer"
        self.judge.docs["I:LI-2"] = [dict(VAT, subject="purchase|x")]
        asked = self.begin("LI-2")[-1]
        self.assertEqual(self.resume(), [self.FAILED])               # 先告诉结果，题排在后面
        self.assertEqual(self.sessions["U1"]["payload"][line_questions.WAITING], ["LI-1"])
        self.press(asked, 0)
        self.assertEqual(self.replies[-1][0], {"card": "LI-2"})
        self.press(self.replies[-1][-1], 0)
        self.assertEqual(self.again, [("CO-1", ["P:PD-1"])])

    def test_a_write_that_cannot_be_queued_still_answers(self):
        """审查（12-27）：答完重新排写账时撞冲突、出错：不能一句话都没有；答案已记下，单还停着，之后照样接着来。"""
        from pearnly_erp_portal.express import precheck

        question, = self.resume()
        with patch.object(precheck, "resume", side_effect=RuntimeError("busy")), patch.object(frappe, "log_error") as logged, \
                patch.object(frappe, "get_traceback", return_value=""):
            self.press(question, 1)
        self.assertIn("ERP LINE write after the answer failed", [call.kwargs.get("title") for call in logged.call_args_list])
        self.assertIn(self.FAILED, self.replies[-1])
        self.assertEqual(len(self.judge.records), 1)

    def test_settled_elsewhere_meanwhile_the_question_is_gone(self):
        question, = self.resume()
        self.held.clear()                                            # 在网页上选过、已写进去
        self.press(question, 0)
        self.assertEqual((self.again, self.judge.records), ([], []))
        self.assertEqual(self.replies[-1], [{"saved": "LI-1"}])      # 回这张此刻的结果，不说「该选项已失效」（D-186）
        self.docs["LI-1"].sent_by = "other"                          # 不是本人的：不给看
        self.press(question, 0)
        self.assertEqual(self.replies[-1][0]["text"], "This option is no longer current")

    def test_a_number_typed_after_it_was_settled_elsewhere_is_left_to_the_menu(self):
        self.resume()
        self.held.clear()
        before = len(self.replies)
        frappe.session.user = "buyer"
        try:
            self.assertFalse(line_questions.text("U1", "buyer", "1", "tok"))   # 数字同时是菜单卡上的编号
        finally:
            frappe.session.user = "Guest"
        self.assertEqual(len(self.replies), before)

    def test_an_item_button_tapped_after_the_document_was_saved_on_the_web_tells_the_result(self):
        from pearnly_erp_portal.integrations import line_items

        payload = {line_items.ASKING: {"intake": "LI-1", "step": "row", "i": 0, "q": "Q1"}}
        line_flow.keep("U1", payload)
        self.held.clear()                                            # 网页上已存成单、写完
        frappe.session.user = "buyer"
        try:
            line_items.answer("U1", "buyer", "a=erp_item&v=new&i=0&n=LI-0&q=Q0", "tok")   # 更早那张的按钮：照旧已失效
            self.assertEqual(self.replies[-1][0]["text"], "This option is no longer current")
            line_items.answer("U1", "buyer", "a=erp_item&v=new&i=0&n=LI-1&q=Q1", "tok")
        finally:
            frappe.session.user = "Guest"
        self.assertEqual(self.replies[-1], [{"saved": "LI-1"}])


class Language(Base):
    def test_replies_follow_the_phone_language_and_restore_the_site_language(self):
        from pearnly_core import line

        frappe.local.lang = "th"
        seen = []
        self.enterContext(patch.object(line, "user_language", return_value="zh"))
        self.enterContext(patch.object(handlers, "_handle", side_effect=lambda event: seen.append(frappe.local.lang)))
        handlers.handle({"type": "follow", "source": {"userId": "U1"}})
        self.assertEqual((seen, frappe.local.lang), (["zh"], "th"))

    def test_phone_language_is_read_from_the_line_profile(self):
        from pearnly_core import line

        cache = {}
        self.enterContext(patch.object(frappe, "cache", Mock(**{"get_value.side_effect": cache.get,
            "set_value.side_effect": lambda key, value, expires_in_sec=None: cache.__setitem__(key, value)}), create=True))
        def reply(status, body):
            return Mock(status_code=status, json=Mock(return_value=body))

        self.enterContext(patch.object(line, "_headers", return_value={}))
        for tag, expected in (("zh-Hant", "zh"), ("ja", "ja"), ("ko", "th"), (None, "th")):
            cache.clear()
            with patch("requests.get", return_value=reply(200, {"language": tag} if tag else {})) as profile:
                self.assertEqual(line.user_language("U1", default="th"), expected)
                self.assertEqual(line.user_language("U1", default="th"), expected)
                profile.assert_called_once()  # 第二次走缓存
        cache.clear()
        with patch("requests.get", return_value=reply(429, {})) as profile:
            self.assertEqual(line.user_language("U1", default="th"), "th")
            self.assertEqual(line.user_language("U1", default="th"), "th")
            self.assertEqual(profile.call_count, 2)  # 没问到不记缓存

    def test_japanese_typed_words_are_understood(self):
        # 11-08 补日文：手打的菜单、解绑、采购 / 销售词也认日文（同按钮上的字与 DMS、Cowork）
        self.assertTrue(handlers._is_unbind("連携解除"))
        from pearnly_core.line_ui import menu_card

        self.assertTrue(menu_card.is_menu_word("メニュー"))
        self.assertEqual((line_flow.DIRECTION_WORDS["仕入"], line_flow.DIRECTION_WORDS["売上"]), ("purchase", "sales"))

    def test_unsupported_phone_language_uses_the_bound_account_language(self):
        # 用户 2026-11-08（主会话转）：跟手机 LINE 语言不变；手机语言不在四种里（韩文）或问不到时，
        # 已绑定的用网页个人资料的语言，未绑定的才回落站点语言
        from pearnly_core import line, line_binding

        cache = {}
        self.enterContext(patch.object(frappe, "cache", Mock(**{"get_value.side_effect": cache.get,
            "set_value.side_effect": lambda key, value, expires_in_sec=None: cache.__setitem__(key, value)}), create=True))
        self.enterContext(patch.object(line, "_headers", return_value={}))
        bound = {"U1": "somchai@example.com"}
        self.enterContext(patch.object(line_binding, "user_of", side_effect=bound.get))
        self.enterContext(patch.object(frappe.db, "get_value", side_effect=lambda doctype, name, field=None, *a, **k:
                                       "ja" if (doctype, name, field) == ("User", "somchai@example.com", "language") else None))

        def phone(tag):
            cache.clear()
            body = {"language": tag} if tag else {}
            return patch("requests.get", return_value=Mock(status_code=200, json=Mock(return_value=body)))

        with phone("ko"):
            self.assertEqual(line.user_language("U1", default="th"), "ja")
            self.assertEqual(line.user_language("U1", default="th"), "ja")  # 走缓存也一样
        with phone(None):
            self.assertEqual(line.user_language("U1", default="th"), "ja")
        with phone("zh-Hant"):
            self.assertEqual(line.user_language("U1", default="th"), "zh")  # 手机语言在四种里：照旧跟手机
        with phone("ko"):
            self.assertEqual(line.user_language("U2", default="th"), "th")  # 没绑定：回落
        cache.clear()
        with patch("requests.get", return_value=Mock(status_code=429, json=Mock(return_value={}))):
            self.assertEqual(line.user_language("U1", default="th"), "ja")  # 问不到 LINE 也先用账号语言

    def test_the_card_uses_the_language_recorded_when_the_document_arrived(self):
        self.enterContext(patch.object(intake, "card_notes", return_value=("", "", None)))
        from pearnly_core import line

        seen = {}
        doc = _doc(status=intake.QUEUED, language="zh")
        doc.reload = lambda: None
        doc.save = lambda **kw: None
        self.enterContext(patch.object(frappe, "get_doc", return_value=doc, create=True))
        self.enterContext(patch("pearnly_core.line_binding.user_of", return_value="buyer"))
        self.enterContext(patch.object(line, "user_language", side_effect=AssertionError("must not ask LINE")))
        self.enterContext(patch.object(intake, "_file_name", return_value="FILE-1"))
        self.enterContext(patch.object(intake, "totals", return_value={}))
        self.enterContext(patch.object(intake, "_recogniser", return_value=SimpleNamespace(
            recognise=lambda files, **kw: seen.setdefault("lang", frappe.local.lang) and {"lines": []})))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_cards.preview", return_value={}))
        self.enterContext(patch.object(frappe.db, "commit", create=True))
        intake.run("LI-1", "U1")
        self.assertEqual(seen["lang"], "zh")


# 卡片第 6 行「使用手册」（用户 12-01）：人人都有，点下去是共用教程目录（`pearnly_core.line_ui.tutorials`）
MANUAL_ROW = ("User manual", {"type": "postback", "data": "a=tut", "displayText": "User manual", "label": "User manual"})


class MenuCard(Base):
    """聊天里的菜单卡（用户 2026-12-01「和 dms 一样的那种」）：项与判据同富菜单，没权限的项不画；打菜单词、认不出的话、绑定成功时回。"""

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.integrations import line_chat_menu, line_menu

        self.line_menu, self.chat_menu = line_menu, line_chat_menu
        self.enterContext(patch.object(line_menu, "_", _same))
        self.enterContext(patch.object(line_chat_menu, "_", _same))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))

    def action(self, name):
        """富菜单上这一格的动作（卡片上同一项必须一模一样）。"""
        return next(area["action"] for area in self.line_menu.payload(name, None)["areas"])

    def say(self, text, user="buyer"):
        with patch("pearnly_core.line_binding.user_of", return_value=user):
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "text", "text": text}})
        return self.replies[-1] if self.replies else None

    @staticmethod
    def rows(message):
        body = message["contents"]["body"]["contents"]
        return [(row["contents"][2]["contents"][0]["text"], row["action"]) for row in body[2:] if "action" in row]

    @staticmethod
    def numbers(message):
        return [row["contents"][1]["text"] for row in message["contents"]["body"]["contents"][2:] if "action" in row]

    def test_rows_carry_the_rich_menu_cell_wording_and_the_card_ends_with_the_menu_word_hint(self):
        """12-01：标题、说明小字与富菜单格子同一份声明（`line_menu.TEXT`），底部一句同 DMS 菜单卡。"""
        self.roles["buyer"] = {"integration.read", "purchase.write"}
        message, = self.say("เมนู")
        *_head, row, manual, hint = message["contents"]["body"]["contents"]
        self.assertEqual([text["text"] for text in manual["contents"][2]["contents"]], list(self.line_menu.TEXT["manual"]))
        self.assertEqual([text["text"] for text in row["contents"][2]["contents"]], list(self.line_menu.TEXT["purchase"]))
        self.assertEqual(hint["text"], "Type menu to bring up this menu any time")

    def test_menu_words_reply_the_card_with_the_permitted_rich_menu_items(self):
        self.roles["buyer"] = {"integration.read", "count.write", "collection.write"}
        for word in ("เมนู", " Menu ", "เมน", "メニュー", "菜單"):
            message, = self.say(word)
            self.assertEqual((message["type"], message["altText"]), ("flex", "ERP menu"))
            self.assertEqual(self.rows(message), [
                ("Stock count", self.action("stocktake")),
                ("Record collections", {"type": "postback", "data": "a=col&s=start", "displayText": "Record collections",
                                        "label": "Record collections"}), MANUAL_ROW])
        self.assertEqual(self.sessions, {})               # 菜单不动会话
        icon = message["contents"]["body"]["contents"][2]["contents"][0]["contents"][0]["url"]
        self.assertEqual(icon, "https://testerp.pearnly.com/assets/pearnly_erp_portal/images/line-menu/card/stocktake.png?v=2")

    def test_card_items_follow_the_rich_menu_order_and_actions(self):
        self.roles["buyer"] = {"integration.read", "purchase.write", "sales.write", "count.write", "collection.write"}
        message = self.chat_menu.card("buyer")
        areas = self.line_menu.payload("purchase+sales+stocktake+collection", "th")["areas"]
        self.assertEqual([action for _title, action in self.rows(message)], [area["action"] for area in areas])
        self.assertEqual([title for title, _action in self.rows(message)],
                         ["Record purchases", "Record sales", "Stock count", "Record collections", "User manual"])

    def test_unrecognised_words_reply_the_card(self):
        self.roles["buyer"] = {"integration.read", "purchase.write"}
        message, = self.say("hello")
        self.assertEqual(self.rows(message), [("Record purchases", self.action("purchase")), MANUAL_ROW])

    def test_accounts_without_any_item_keep_the_old_sentences(self):
        self.roles["buyer"] = {"integration.read"}
        self.assertEqual(self.say("เมนู"), [{"type": "text", "text": "This account cannot send documents"}])
        self.assertEqual(self.say("hello"), [{"type": "text", "text": "Tap the menu to start"}])

    def test_answers_and_other_words_are_not_menu_words(self):
        from pearnly_core.line_ui import menu_card

        for word in ("เมนูอาหาร ร้านดี", "menus", "1", "ซื้อ", "เริ่มใหม่", "เมนูของร้านค้า"):
            self.assertFalse(menu_card.is_menu_word(word), word)

    def test_binding_reply_carries_the_card(self):
        self.roles["buyer"] = {"integration.manage", "integration.read", "sales.write"}
        with patch("pearnly_core.line_binding.consume_bind_code", return_value={"user": "buyer"}), \
                patch("pearnly_core.line.get_profile", return_value={}), \
                patch("pearnly_core.line_binding.bind"), \
                patch.object(handlers, "_display_name", return_value="Somchai"), \
                patch.object(self.line_menu, "request_sync"):
            bound, card = self.say("123456", user=None)
        self.assertEqual(bound, {"type": "text", "text": "Bound to Somchai"})
        self.assertEqual(self.rows(card), [("Record sales", self.action("sales")), MANUAL_ROW])

    def test_a_short_name_like_the_menu_word_goes_to_the_search_it_answers(self):
        """审查 12-01：选公司 / 对方时打的名称（如「เมนา」）是答案，不被当成菜单词（菜单词只认整句）。"""
        self.roles["buyer"] = {"integration.read", "purchase.write"}
        with patch.object(line_flow, "search", return_value=True) as search, \
                patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            handlers.handle({"type": "message", "source": {"userId": "U1"}, "replyToken": "r",
                             "message": {"type": "text", "text": "เมนา"}})
        search.assert_called_once_with("U1", "buyer", "เมนา", "r")
        self.assertEqual(self.replies, [])                # 搜索接走了，没有回菜单卡

    def test_numbers_are_the_rich_menu_cell_positions_and_missing_items_leave_gaps(self):
        """用户 12-01「编号也加上」：编号 = 富菜单格子位置（采购 1、销售 2、盘点 3、收款 4），看不到的项不显示、编号不重排。"""
        self.roles["buyer"] = {"integration.read", "purchase.write", "sales.write", "count.write", "collection.write"}
        self.assertEqual(self.numbers(self.say("เมนู")[0]), ["1", "2", "3", "4", "6"])  # 第 6 格「使用手册」人人都有（12-01）
        self.roles["buyer"] = {"integration.read", "collection.write"}
        self.assertEqual(self.numbers(self.say("เมนู")[0]), ["4", "6"])
        self.roles["buyer"] = {"integration.read", "sales.write", "collection.write"}
        self.assertEqual(self.numbers(self.say("เมนู")[0]), ["2", "4", "6"])

    def test_typing_a_number_does_what_tapping_that_item_does(self):
        self.roles["buyer"] = {"integration.read", "purchase.write", "sales.write", "count.write", "collection.write"}
        with patch.object(line_flow, "start") as start:
            self.say("1")
            self.say(" 2 ")
        self.assertEqual([call.args[2] for call in start.call_args_list], ["purchase", "sales"])
        message, = self.say("3")                          # 盘点开网页：回只有这一行的卡，点了即开
        self.assertEqual(self.rows(message), [("Stock count", self.action("stocktake"))])
        self.assertEqual(self.numbers(message), ["3"])
        from pearnly_erp_portal.integrations import line_collection

        with patch.object(line_collection, "answer") as answer:
            self.say("4")
        self.assertEqual(answer.call_args.args[2], "a=col&s=start")

    def test_numbers_typed_while_the_upload_choices_are_half_done_are_not_menu_numbers(self):
        """审查 12-01：停在「已付 / 未付」这类按钮题时打的数字是给这一步的，不当卡片编号（不重开、不跳去盘点 / 收款）。"""
        self.roles["buyer"] = {"integration.read", "purchase.write", "count.write", "collection.write"}
        self.sessions["U1"] = {"state": line_flow.STATE, "payload": {"direction": "purchase", "entry": "upload", "company": "CO-1",
                                                                     "party": "@doc"}}
        from pearnly_erp_portal.integrations import line_collection

        with patch.object(line_flow, "start") as start, patch.object(line_collection, "answer") as answer:
            for number in ("1", "3", "4"):
                self.say(number)
        start.assert_not_called()
        answer.assert_not_called()
        self.assertEqual(self.sessions["U1"]["payload"]["party"], "@doc")

    def test_a_number_without_that_item_is_answered_like_unrecognised_words(self):
        self.roles["buyer"] = {"integration.read", "sales.write"}
        with patch.object(line_flow, "start") as start:
            for word in ("1", "4", "5", "0", "๑"):
                message, = self.say(word)
                self.assertEqual(self.numbers(message), ["2", "6"], word)  # 回整张卡（只有销售与使用手册）
        start.assert_not_called()

    def tap(self, data, user="buyer"):
        with patch("pearnly_core.line_binding.user_of", return_value=user):
            handlers.handle({"type": "postback", "source": {"userId": "U1"}, "replyToken": "r", "postback": {"data": data}})
        return self.replies[-1] if self.replies else None

    def catalog(self, *topics):
        from pearnly_core.line_ui import tutorials

        cat = {"version": 1, "categories": [{"cell": "collection", "topics": list(topics)}]}
        return patch.object(tutorials, "load", return_value=cat)

    @staticmethod
    def topic(code, youtube="https://youtu.be/x"):
        return {"code": code, "title": {lang: f"{lang} {code}" for lang in ("th", "zh", "en", "ja")}, "youtube": youtube}

    def test_the_user_manual_opens_categories_then_numbered_videos_that_open_youtube(self):
        """用户 12-01（三个产品统一）：「使用手册」→ 选功能（只有收款也出这一步）→ 带编号的视频 → 点了打开 YouTube；
        12-02 晚：两步都是一条文字 + 快捷按钮，没有卡片。
        不需要那一项的权限（只有采购的人也能看收款教程），不动会话；没填 YouTube 地址的视频不显示。"""
        self.roles["buyer"] = {"integration.read", "purchase.write"}
        with self.catalog(self.topic("cc", "https://youtu.be/cc"), self.topic("web", ""), self.topic("line", "https://youtu.be/ln")):
            features, = self.tap("a=tut")
            self.assertEqual(features["text"], "Choose an item to continue\n1 Record collections")
            self.assertEqual([item["action"] for item in features["quickReply"]["items"]],
                             [{"type": "postback", "data": "a=tut&c=collection", "displayText": "Record collections",
                               "label": "1 Record collections"}])
            topics, = self.tap("a=tut&c=collection")       # 12-02：一条文字 + 快捷按钮，点了开 YouTube
            self.assertEqual(topics["text"], "Choose a topic to play its video\n1 th cc\n2 th line")
            self.assertEqual([item["action"] for item in topics["quickReply"]["items"]],
                             [{"type": "uri", "label": "1 th cc", "uri": "https://youtu.be/cc"},
                              {"type": "uri", "label": "2 th line", "uri": "https://youtu.be/ln"}])
            again, = self.say("6")                                                 # 打「6」= 点第 6 格
            self.assertEqual(again, features)
        self.assertEqual(self.sessions, {})

    def test_a_category_of_its_own_shows_with_its_own_name(self):
        """12-02：不对应菜单格、目录自带四语名的分类（如「仓库与库存」）按目录里的名称出在选功能那一步，点了出它的视频。"""
        from pearnly_core.line_ui import tutorials

        self.roles["buyer"] = {"integration.read", "purchase.write"}
        own = {"code": "warehouse", "name": {lang: f"{lang} warehouse" for lang in tutorials.LANGS},
               "topics": [self.topic("w", "https://youtu.be/w")]}
        with patch.object(tutorials, "load", return_value={"version": 1, "categories": [own]}):
            features, = self.tap("a=tut")
            button, = [item["action"] for item in features["quickReply"]["items"]]
            self.assertEqual((button["data"], button["label"]), ("a=tut&c=warehouse", "1 th warehouse"))
            topics, = self.tap("a=tut&c=warehouse")
        self.assertEqual([item["action"]["uri"] for item in topics["quickReply"]["items"]], ["https://youtu.be/w"])

    def test_the_user_manual_without_playable_videos_replies_the_menu_card(self):
        """主会话 12-01：入口照常在第 6 格（富菜单图只能随发布更新），目录里还没有可播的视频时点进去回主菜单卡，不出「暂未上线」。"""
        self.roles["buyer"] = {"integration.read", "sales.write"}
        from pearnly_core.line_ui import tutorials

        with patch.object(tutorials, "load", return_value=None):
            card, = self.tap("a=tut")
        self.assertEqual(self.numbers(card), ["2", "6"])

    def test_the_user_manual_needs_a_bound_account_with_line_enabled(self):
        self.assertEqual(self.tap("a=tut", user=None), [{"type": "text", "text": "Bind this account first"}])
        self.roles["buyer"] = {"purchase.write"}
        self.assertEqual(self.tap("a=tut"), [{"type": "text", "text": "LINE is not enabled for this account"}])

    def test_the_user_manual_during_a_collection_is_not_followed_by_that_step(self):
        """看手册不动会话，但两步（文字 + 快捷按钮）后面都不接重出的题：快捷按钮只挂在最后一条消息上，接了题按钮就被盖掉
        （主会话 12-03）。题照旧在等答，打「เมนู」照常重出。"""
        from pearnly_erp_portal.integrations import line_collection, line_flow

        self.roles["buyer"] = {"integration.read", "collection.write"}
        step = {"type": "text", "text": "Type the customer name, code, tax ID, phone or document number to find it"}
        with self.catalog(self.topic("cc")), patch.object(line_collection, "ask_again", return_value=[step]) as again, \
                patch.object(line_flow, "ask_again", return_value=[step]):
            features, = self.tap("a=tut")
            self.assertEqual(features["quickReply"]["items"][0]["action"]["data"], "a=tut&c=collection")
            topics, = self.tap("a=tut&c=collection")
        again.assert_not_called()
        self.assertEqual(topics["quickReply"]["items"][0]["action"]["uri"], "https://youtu.be/x")

    def test_the_user_manual_while_a_recognised_question_waits_keeps_its_buttons_last(self):
        """12-03 修：识别后有题在等答（按行选物料 / 写账判定）时，`line_out` 会在回复末尾重带那道题；使用手册两步不重带
        （`question=False`）——原来主题那一步的 YouTube（uri）按钮会被重带的题盖掉。别的回复照旧重带。"""
        from pearnly_erp_portal.integrations import line_out, line_questions

        self.roles["buyer"] = {"integration.read", "purchase.write"}
        question = {"type": "text", "text": "Which item?", "quickReply": {"items": [
            {"type": "action", "action": {"type": "postback", "data": "a=q&v=1", "label": "1"}}]}}
        with self.catalog(self.topic("cc")), patch.object(line_out, "_waiting", return_value=True), \
                patch.object(line_questions, "open_question", return_value=question) as reopened:
            features, = self.tap("a=tut")
            topics, = self.tap("a=tut&c=collection")
            words, again = self.say("hello")                    # 没带快捷按钮的回复照旧在末尾重带题
        reopened.assert_called_once()
        self.assertEqual(again, question)
        self.assertEqual([item["action"]["type"] for item in features["quickReply"]["items"]], ["postback"])
        self.assertEqual([item["action"]["type"] for item in topics["quickReply"]["items"]], ["uri"])

    def test_a_saved_card_s_background_result_ends_with_the_question_still_waiting(self):
        """12-22（Cowork 三星真机，ERP 同类）：保存后的写账结论由 `line_ui.receipt` 直接回、不经 `line_out`，等答的题的按钮会被顶掉；
        现经 hooks ``pearnly_line_open_question`` 重带。"""
        from pearnly_erp_portal import hooks
        from pearnly_erp_portal.integrations import line_out, line_questions

        self.assertEqual(hooks.pearnly_line_open_question, ["pearnly_erp_portal.integrations.line_out.with_question"])
        question = {"type": "text", "text": "Which item?", "quickReply": {"items": [
            {"type": "action", "action": {"type": "postback", "data": "a=q&v=1", "label": "1"}}]}}
        result = {"type": "text", "text": "Succeeded · RR1"}
        with patch.object(line_out, "_waiting", return_value=True), \
                patch.object(line_questions, "open_question", return_value=question):
            self.assertEqual(line_out.with_question("U1", [result]), [result, question])

    def test_the_menu_card_during_a_collection_is_followed_by_that_step(self):
        """真机 12-01：收款答题中打「เมนู」，卡后接收款当前这一步（`line_collection.ask_again`，同一次回复）。"""
        from pearnly_erp_portal.integrations import line_collection

        self.roles["buyer"] = {"integration.read", "collection.write"}
        step = {"type": "text", "text": "Type the customer name, code, tax ID, phone or document number to find it"}
        with patch.object(line_collection, "ask_again", return_value=[step]) as again:
            card, asked = self.say("เมนู")
        again.assert_called_once_with("U1", "buyer")
        self.assertEqual((card["type"], asked), ("flex", step))

    def test_tapping_a_rich_menu_cell_shows_its_title(self):
        """用户 12-01「统一」：富菜单每格点下去聊天里显示的字 = 这一格的标题（同格子图、卡片，同一份声明 `TEXT`）。"""
        for name, area in zip(self.line_menu.FUNCTIONS, self.line_menu.payload("+".join(self.line_menu.FUNCTIONS), "th")["areas"]):
            action = area["action"]
            self.assertEqual(action.get("displayText", action["label"]), self.line_menu.TEXT[name][0], name)
            self.assertEqual(action["label"], self.line_menu.TEXT[name][0][:20], name)

    def test_typed_old_and_new_names_go_to_the_same_item(self):
        """改显示字后，用户手打的旧叫法（ซื้อ / ขาย / รับชำระหนี้ 及各语言、方向词）和新标题都进同一项（同点那一格）。"""
        thai = {"Buy": "ซื้อ", "Sell": "ขาย", "Collections": "รับชำระหนี้", "Record purchases": "บันทึกการซื้อ",
                "Record sales": "บันทึกการขาย", "Record collections": "บันทึกรับชำระ", "Stock count": "ตรวจนับสต็อก"}
        chinese = {"Buy": "采购", "Collections": "收款", "Record purchases": "采购录入", "Record collections": "收款录入"}
        books = {"th": thai, "zh": chinese}
        self.enterContext(patch.object(self.chat_menu, "_", lambda text, lang=None, **k: books.get(lang, {}).get(text, text)))
        self.roles["buyer"] = {"integration.read", "purchase.write", "sales.write", "count.write", "collection.write"}
        expect = {"purchase": ["ซื้อ", "บันทึกการซื้อ", "采购", "采购录入", "Buy", "record purchases", "仕入", "1"],
                  "sales": ["ขาย", "บันทึกการขาย", "sell", "売上", "2"],
                  "stocktake": ["ตรวจนับสต็อก", "Stock count", "3"],
                  "collection": ["รับชำระหนี้", "บันทึกรับชำระ", "收款", "收款录入", "Collections", "4"]}
        for name, typed in expect.items():
            for word in typed:
                picked = self.chat_menu.chosen("buyer", word)
                self.assertEqual(picked and picked[0], name, word)
        from pearnly_erp_portal.integrations import line_collection

        with patch.object(line_collection, "answer") as answer, patch.object(line_flow, "start") as start:
            self.say("รับชำระหนี้")
            self.say("บันทึกการซื้อ")
        self.assertEqual(answer.call_args.args[2], "a=col&s=start")
        self.assertEqual(start.call_args.args[2], "purchase")
        self.assertIsNone(self.chat_menu.chosen("buyer", "บันทึก"))       # 只认整句

    def test_follow_does_not_send_the_card(self):
        handlers.handle({"type": "follow", "source": {"userId": "U1"}, "replyToken": "r"})
        self.assertEqual(self.replies[-1], [{"type": "text", "text": "Send the code from the ERP page to bind"}])


class RichMenu(Base):
    def test_tiles_follow_permissions_and_stocktake_opens_the_native_page(self):
        from pearnly_erp_portal.integrations import line_menu

        self.enterContext(patch.object(line_menu, "_", _same))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))
        self.assertEqual(len(line_menu.VARIANTS), 15)  # 11-11 第 4 格收款
        areas = line_menu.payload("purchase+stocktake", "zh")["areas"]
        # 销售那格是锁、不可点；右下第 6 格「使用手册」人人都有（12-01）
        self.assertEqual([(area["bounds"]["x"], area["bounds"]["y"]) for area in areas], [(0, 0), (1666, 0), (1666, 843)])
        self.assertEqual(areas[2]["action"], {"type": "postback", "data": "a=tut", "displayText": "User manual", "label": "User manual"})
        self.assertEqual(areas[0]["action"]["data"], "a=mode:purchase")
        self.assertEqual(areas[1]["action"], {"type": "uri", "label": "Stock count",
                         "uri": "https://testerp.pearnly.com/api/method/pearnly_core.account.line_login.enter?to=%2Fdesk%2Fpearnly-stock-count"})
        self.roles["buyer"] = {"integration.read", "purchase.write", "count.write"}
        self.assertEqual(line_menu.wanted_variant("buyer"), "purchase+stocktake")
        self.roles["buyer"] = {"purchase.write"}
        self.assertEqual(line_menu.wanted_variant("buyer"), "")

    def test_menu_image_is_composed_from_the_tiles_for_each_language(self):
        import io
        from pathlib import Path

        from PIL import Image

        from pearnly_erp_portal.integrations import line_menu

        root = Path(line_menu.__file__).resolve().parents[1]
        self.enterContext(patch.object(frappe, "get_app_path", create=True,
                                       side_effect=lambda app, *parts: str(root.joinpath(*parts))))
        for language in line_menu.LANGUAGES:
            image = line_menu._image("purchase+sales+stocktake", language)
            self.assertEqual(Image.open(io.BytesIO(image)).size, (2500, 1686))
        self.assertEqual(line_menu._image("sales", "th"), line_menu._image("sales", "th"))  # 同内容同散列，重发复用

    def test_each_user_gets_the_menu_of_their_phone_language(self):
        from pearnly_erp_portal.integrations import line_menu

        menus = {line_menu.key(language, variant): f"{language}/{variant}"
                 for language in line_menu.LANGUAGES for variant in line_menu.VARIANTS}
        self.enterContext(patch.object(frappe, "conf", {line_menu.CONFIG: menus}, create=True))
        self.enterContext(patch("pearnly_core.line_binding.binding_of", return_value=SimpleNamespace(user="buyer")))
        self.roles["buyer"] = {"integration.read", "sales.write"}
        self.assertEqual(line_menu.wanted_menu("U1", "ja")[1], "ja/sales")
        self.enterContext(patch.object(frappe, "conf", {line_menu.CONFIG: {"both": "old", "sales": "old"}}, create=True))
        self.assertIsNone(line_menu.wanted_menu("U1", "ja")[0])  # 旧的三套泰文发布：不碰官方号


class Recognition(unittest.TestCase):
    def test_percent_discounts_become_amounts(self):
        # 09-26 采购票面「20.00%」被整个丢掉，合计多记 16,963.20。
        from pearnly_erp_portal.purchasing import recognition

        clean = recognition.clean_result({"lines": [
            {"description": "A", "qty": 48, "unit_price": 589, "discount": "20.00%"},
            {"description": "B", "qty": "60", "unit_price": "589.00", "discount": "1,000"},
            {"description": "C", "qty": 1, "unit_price": 10, "discount": "n/a"}],
            "discount_total": "10%"})
        self.assertEqual([row["discount"] for row in clean["lines"]], [5654.4, 1000.0, 0])
        self.assertEqual(clean["discount_total"], round((48 * 589 * 0.8 + 60 * 589 - 1000 + 10) * 0.1, 2))

    def test_vat_included_sales_prices_are_not_taxed_again(self):
        from pearnly_erp_portal.sales import entry

        base = {"has_vat": 1, "vat_rate": 7, "lines": [{"description": "Cool Betty Inliner", "qty": 1, "unit_price": 290},
                {"description": "Eyelash Curler", "qty": 1, "unit_price": 120},
                {"description": "Tweezers", "qty": 1, "unit_price": 79}]}
        included = entry._calculate({**base, "price_includes_vat": 1})
        self.assertEqual((included["grand_total"], included["vat_amount"]), ("489.00", "31.99"))
        self.assertEqual(entry._calculate(base)["grand_total"], "523.23")

    def test_sideways_photo_with_orientation_is_turned_upright_locally(self):
        import io

        from PIL import Image

        from pearnly_core import ocr

        def jpeg(orientation=None):
            out, image = io.BytesIO(), Image.new("RGB", (40, 20), "white")
            exif = image.getexif()
            if orientation:
                exif[0x0112] = orientation
            image.save(out, "JPEG", exif=exif)
            return out.getvalue()

        turned, mime = ocr.upright(jpeg(6), "image/jpeg")
        self.assertEqual((Image.open(io.BytesIO(turned)).size, mime), ((20, 40), "image/jpeg"))
        plain = jpeg()
        self.assertIs(ocr.upright(plain, "image/jpeg")[0], plain)
        self.assertEqual(ocr.upright(b"%PDF-1.4", "application/pdf"), (b"%PDF-1.4", "application/pdf"))


class Amounts(unittest.TestCase):
    def test_amount_only_lines_get_a_unit_price(self):
        # 09-26：小票只印「数量 + 金额」，单价全成了 0，整张单金额为 0。
        from pearnly_erp_portal.purchasing import recognition
        from pearnly_erp_portal.sales import contracts

        mapped = contracts.map_recognised({"doc_no": "02000137", "lines": [
            {"description": "Clinicare", "qty": 2, "amount": "940.00"},
            {"description": "Tweezers", "qty": 1, "unit_price": 79, "amount": 79},
            {"description": "Gift", "qty": 1}]})
        self.assertEqual([row["unit_price"] for row in mapped["lines"]], [470.0, 79.0, 0])
        self.assertEqual(mapped["doc_no"], "02000137")
        clean = recognition.clean_result({"lines": [{"description": "Tyre", "qty": 2, "unit_price": None, "amount": "1,500"}]})
        self.assertEqual(clean["lines"][0]["unit_price"], 750.0)
        self.assertNotIn("amount", clean["lines"][0])


class Checks(unittest.TestCase):
    """旧线上发票硬闸 / 软标注（`recognition.checks`），数字取自 09-26 真机那几张。"""

    def test_consistent_documents_pass(self):
        from pearnly_erp_portal.recognition import checks

        # กิจสยามยานยนต์ 税票：含税 7,500，税前 7,009.35 + VAT 490.65。
        printed = {"subtotal": "7,009.35", "discount": "0.00", "vat": "490.65", "total": "7,500.00"}
        self.assertEqual(checks.printed_issues(printed, [6400, 750, 350], seller_tax="0105542027023",
                                               buyer_tax="0105546015062"), [])
        self.assertEqual(checks.computed_issues(printed, "7500.00"), [])
        # Sister Makeup 含税小票（ABB）：明细和 2,768 = 合计，大于税前小计也放行。
        receipt = {"subtotal": "2,586.92", "vat": "181.08", "total": "2,768.00"}
        self.assertEqual(checks.printed_issues(receipt, [390, 390, 940, 79, 189, 780]), [])

    def test_a_vat_inclusive_amount_read_as_subtotal_is_not_a_mismatch(self):
        from pearnly_erp_portal.recognition import checks

        # 09-26 实测：模型把「รวมเป็นเงิน 7,500」当小计，VAT 490.65、合计 7,500 —— 票面本身是平的。
        self.assertEqual(checks.printed_issues({"subtotal": 7500, "discount": 0, "vat": 490.65, "total": 7500},
                                               [6400, 750, 350]), [])
        self.assertEqual(checks.printed_issues({"subtotal": 67852.8, "discount": 0, "vat": 4438.97,
                                                "total": 67852.8}, [22617.6, 28272, 16963.2]), [])

    def test_a_printed_line_amount_below_qty_times_price_is_a_discount(self):
        from pearnly_erp_portal.purchasing import recognition

        clean = recognition.clean_result({"lines": [
            {"description": "A", "qty": 6, "unit_price": 589, "amount": "2,827.20"},
            {"description": "B", "qty": 2, "unit_price": 589},
            {"description": "C", "qty": 1, "unit_price": 100, "amount": 100}]})
        self.assertEqual([row.get("discount") for row in clean["lines"]], [706.8, None, None])

    def test_percent_discount_column_becomes_an_amount(self):
        from pearnly_erp_portal.purchasing import recognition

        clean = recognition.clean_result({"lines": [{"description": "A", "qty": 48, "unit_price": 589,
                                                     "discount": None, "discount_percent": 20}]})
        self.assertEqual(clean["lines"][0]["discount"], 5654.4)

    def test_the_two_real_failures_are_caught(self):
        from pearnly_erp_portal.recognition import checks

        # NBC：票面合计 67,852.80，丢了 20% 折扣算出 84,816.00。
        self.assertEqual(checks.computed_issues({"total": "67,852.80"}, "84816.00"), ["computed_total"])
        # กิจสยามยานยนต์：合计对上了，但读成「无 VAT」—— 入账会少记 490.65 的税。
        self.assertEqual(checks.computed_issues({"total": "7500", "vat": "490.65"}, "7500.00", "0.00"), ["computed_vat"])
        self.assertEqual(checks.computed_issues({"total": "7500", "vat": "490.65"}, "7500.00", "490.65"), [])
        # 小票只印金额：单价全 0，算出 0，票面 2,768。
        self.assertEqual(checks.computed_issues({"total": "2768"}, "0.00"), ["computed_total"])

    def test_old_hard_gates(self):
        from pearnly_erp_portal.recognition import checks

        self.assertIn("total_missing", checks.printed_issues({"subtotal": "100"}, []))
        self.assertIn("printed_math", checks.printed_issues({"subtotal": "100", "vat": "7", "total": "120"}, []))
        self.assertIn("vat_ratio", checks.printed_issues({"subtotal": "100", "vat": "10", "total": "110"}, []))
        self.assertIn("negative", checks.printed_issues({"subtotal": "-100", "vat": "-7", "total": "-107"}, []))
        self.assertIn("same_tax_id", checks.printed_issues({"total": "1"}, [], seller_tax="0105555167627",
                                                           buyer_tax="0105-555-167627"))
        self.assertIn("tax_id_checksum", checks.printed_issues({"total": "1"}, [], seller_tax="0105555167628"))
        self.assertIn("total_below_line", checks.printed_issues({"total": "50"}, [100]))
        self.assertIn("line_sum", checks.printed_issues({"subtotal": "100", "total": "100"}, [80, 80]))
        # 折扣印在表尾：折前明细和 − 折扣 = 小计，不误杀（旧线上 f003 实案）。
        self.assertEqual(checks.printed_issues({"subtotal": "110", "discount": "5", "vat": "7.35",
                                                "total": "112.35"}, [60, 55]), [])

    def test_vat_mode_comes_from_the_printed_numbers(self):
        from pearnly_erp_portal.purchasing import recognition
        from pearnly_erp_portal.recognition import checks

        printed = {"subtotal": 7009.35, "vat": 490.65, "total": 7500}
        self.assertEqual(checks.vat_mode(printed, 7500), "inclusive")
        self.assertEqual(checks.vat_mode(printed, "7009.35"), "exclusive")
        self.assertIsNone(checks.vat_mode(printed, 1000))
        self.assertIsNone(checks.vat_mode({"total": 100}, 100))
        # 模型读成「无 VAT、不含税」，票面数字说它是含税的 —— 用票面的。
        result = recognition._structured({"has_vat": False, "price_mode": "exclusive", "printed": printed,
                                          "document_type": "tax_invoice", "buyer_tax_id": "0105546015062", "lines": [
            {"description": "Tyre", "qty": 1, "unit_price": 6400, "vat_rate": None, "discount": None},
            {"description": "Tube", "qty": 1, "unit_price": 750},
            {"description": "Flap", "qty": 1, "unit_price": 350}]})
        self.assertEqual((result["has_vat"], result["price_mode"]), (True, "inclusive"))
        self.assertEqual(recognition.review(result), [])

    def test_a_document_without_item_lines_gets_one_line_from_its_printed_amounts(self):
        # 10-23 验收：保险单只印了小计 / 增值税 / 合计、没有明细，卡片金额全是空。按票面税前额补一行服务。
        from pearnly_erp_portal.purchasing import recognition as purchase

        printed = {"subtotal": "32841.04", "vat": "2298.87", "total": "35139.91"}
        result = purchase._structured({"printed": printed, "lines": [], "notes": "เบี้ยประกันภัยรถยนต์\nกรมธรรม์ 1",
                                       "supplier_name": "วิริยะประกันภัย", "document_type": "tax_invoice",
                                       "buyer_tax_id": "0105546015062", "has_vat": True})
        self.assertEqual([(row["description"], row["qty"], row["unit_price"], row["item_type"], row.get("vat_rate"))
                          for row in result["lines"]], [("เบี้ยประกันภัยรถยนต์", 1, 32841.04, "service", 7)])
        self.assertEqual(purchase._structured({"printed": {}, "lines": [], "notes": "x"})["lines"], [])  # 没印金额不补

    def test_tax_ids_that_lost_the_leading_zero_are_restored_only_when_the_check_digit_agrees(self):
        # 用户 2026-09-30：识别出 12 位税号补回开头的 0，补完要过 MOD-11 校验位才补（与 Cowork 同一个共用函数）。
        from pearnly_erp_portal.purchasing import recognition as purchase
        from pearnly_erp_portal.sales import recognition as sales

        lines = [{"description": "Tyre", "qty": 1, "unit_price": 100}]
        bought = purchase._structured({"lines": lines, "supplier_tax_id": "105546015062", "buyer_tax_id": "105546015063"})
        self.assertEqual((bought["supplier_tax_id"], bought["buyer_tax_id"]), ("0105546015062", "105546015063"))
        sold = sales._structured({"lines": lines, "seller_tax_id": "105546015062", "buyer_tax_id": "0105546015062"})
        self.assertEqual((sold["seller_tax_id"], sold["buyer_tax_id"]), ("0105546015062", "0105546015062"))

    def test_abbreviated_tax_invoices_do_not_claim_input_vat(self):
        from pearnly_erp_portal.purchasing import entry, recognition

        # 09-26 真机 7-Eleven 小票（ใบกำกับภาษีอย่างย่อ，VAT Included）：记成 122.43 + 进项税 8.57。
        lines = [{"description": "ข้าวผัดกะเพราหมู", "qty": 1, "unit_price": 47},
                 {"description": "LPขนมปังฟักทองลูกเก", "qty": 1, "unit_price": 35},
                 {"description": "Hซินเซน น้ำส้มคั้น", "qty": 1, "unit_price": 49}]
        raw = {"doc_kind": "purchase_invoice", "has_vat": True, "price_mode": "inclusive",
               "document_type": "simplified_tax_invoice", "lines": lines,
               "printed": {"subtotal": 122.43, "vat": 8.57, "total": 131}}
        result = recognition._structured(raw)
        self.assertIs(result["has_vat"], False)
        self.assertEqual(recognition.review(result), [])
        totals = entry._calculate({"lines": result["lines"], "has_vat": result["has_vat"],
                                   "price_mode": result["price_mode"]})
        self.assertEqual((str(totals["vat_amount"]), str(totals["grand_total"])), ("0.00", "131.00"))
        self.assertEqual([str(row["line_total"]) for row in totals["lines"]], ["47.00", "35.00", "49.00"])
        # 票面标题认得出就以标题为准：模型说是完整税票，标题写着「อย่างย่อ」照样不抵。
        titled = recognition._structured({**raw, "document_type": "tax_invoice",
                                          "document_title": "ใบเสร็จรับเงิน/ใบกำกับภาษีอย่างย่อ"})
        self.assertEqual((titled["document_type"], titled["document_type_basis"], titled["has_vat"]),
                         ("simplified_tax_invoice", "title", False))
        # 完整税票：印了 VAT、写明买方才记进项税；缺买方不记，原因只留在检查代码里（不在卡上显示）。
        full = recognition._structured({**raw, "document_type": "tax_invoice", "buyer_tax_id": "0105546015062"})
        self.assertIs(full["has_vat"], True)
        self.assertEqual(recognition.review(full), [])
        anonymous = recognition._structured({**raw, "document_type": "tax_invoice"})
        self.assertIs(anonymous["has_vat"], False)
        self.assertIn("tax_invoice_without_buyer", recognition.review(anonymous))
        # 认不出票种：不记进项税，交人看；这类原因只标注，不触发换模型重读（不多花识别费）。
        unknown = recognition._structured({**raw, "document_type": None})
        self.assertEqual((unknown["document_type"], unknown["has_vat"]), ("other", False))
        self.assertIn("document_type_unknown", recognition.review(unknown))
        from pearnly_erp_portal.recognition import checks

        self.assertEqual(checks.hard(recognition.review(unknown)), [])

    def test_corpus_receipts_without_quantities_or_with_discount_rows_still_add_up(self):
        from pearnly_erp_portal.purchasing import recognition

        base = {"document_type": "simplified_tax_invoice", "document_title": "ใบกำกับภาษีอย่างย่อ"}
        # 语料 9c2c…：小票不印数量 —— 当 1 件，合计与票面一致。
        no_qty = recognition._structured({**base, "printed": {"subtotal": 204.67, "vat": 14.33, "total": 219}, "lines": [
            {"description": "น้ำเปล่า", "qty": 2, "unit_price": 7}, {"description": "ข้าวกะเพรา", "qty": None, "unit_price": 75},
            {"description": "กาแฟดำ", "unit_price": 50}, {"description": "มักกะโรนี", "amount": 80}]})
        self.assertEqual([row["qty"] for row in no_qty["lines"]], [2, 1, 1, 1])
        self.assertEqual(recognition.review(no_qty), [])
        # 语料 fd54…：折扣行没有单价、只有折扣 —— 并进整单折扣，不算商品。
        coupon = recognition._structured({**base, "printed": {"total": 278}, "lines": [
            {"description": "มันหวาน", "qty": 1, "unit_price": 29}, {"description": "น้ำดื่ม", "qty": 2, "unit_price": 7},
            {"description": "นมโปร", "qty": 3, "unit_price": 49}, {"description": "อเมริกาโน่", "qty": 2, "unit_price": 45},
            {"description": "ส่วนลดโปรเทีนโปรคืนสูง", "qty": 1, "unit_price": None, "discount": 2}]})
        self.assertEqual((len(coupon["lines"]), coupon["discount_total"]), (4, 2.0))
        self.assertEqual(recognition.review(coupon), [])
        # 语料 2470…：模型把同一笔折扣既读成一行、又读进整单折扣 —— 不重复扣。
        twice = recognition._structured({**base, "discount_total": 5, "printed": {"total": 110}, "lines": [
            {"description": "อเมริกาโน่เย็น", "qty": 2, "unit_price": 45}, {"description": "ข้าวโพด", "qty": 1, "unit_price": 25},
            {"description": "ส่วนลดข้าวโพด", "qty": 1, "unit_price": 5}]})
        self.assertEqual((len(twice["lines"]), twice["discount_total"]), (2, 5))
        self.assertEqual(recognition.review(twice), [])

    def test_withholding_on_the_printed_total_is_carried_to_the_lines(self):
        from pearnly_erp_portal.purchasing import entry, recognition
        from pearnly_erp_portal.recognition import checks

        # 语料 v2_007：1,946 + VAT 136.22 − 3% 预扣 58.38 = 实付 2,023.84，模型没读出预扣税率。
        raw = {"document_type": "tax_invoice", "buyer_tax_id": "0105546015062",
               "printed": {"subtotal": 1946, "vat": 136.22, "total": 2023.84}, "lines": [
                   {"description": "ค่าซ่อมเครื่องพิมพ์", "qty": 4, "unit_price": 154},
                   {"description": "กระดาษ A4", "qty": 1, "unit_price": 183},
                   {"description": "หมึกพิมพ์", "qty": 2, "unit_price": 212},
                   {"description": "กาแฟ", "qty": 3, "unit_price": 241}]}
        result = recognition._structured(raw)
        self.assertEqual({row["wht_rate"] for row in result["lines"]}, {3.0})
        totals = entry._calculate({"lines": result["lines"], "has_vat": True, "price_mode": result["price_mode"]})
        self.assertEqual((str(totals["grand_total"]), str(totals["net_payable"])), ("2082.22", "2023.84"))
        self.assertNotIn("printed_math", recognition.review(result))
        # 等式不成立（或几档都说得通）就不猜。
        self.assertIsNone(checks.withholding_rate(1000, 70, 1051))
        self.assertEqual(checks.withholding_rate(1000, 70, 1000, wht_amount=30), 3)
        self.assertEqual(checks.money("(183.82)"), -checks.money("183.82"))
        # 语料 v2_006：5% 折扣与 5% 预扣的算式凑巧相同 —— 扣了折扣已经平，就不是预扣税。
        discounted = recognition._structured({**raw, "discount_total": 63.5,
            "printed": {"subtotal": 1270, "discount": 63.5, "vat": 84.46, "total": 1290.96},
            "lines": [{"description": "a", "qty": 3, "unit_price": 137}, {"description": "b", "qty": 4, "unit_price": 166},
                      {"description": "c", "qty": 1, "unit_price": 195}]})
        self.assertFalse(any(row.get("wht_rate") for row in discounted["lines"]))
        # 语料 v2_005：整张单只有一行 0 元「ส่วนลดคูปอง」—— 照常留作一行。
        zero = recognition._structured({"document_type": "tax_invoice", "printed": {"total": 0},
                                        "lines": [{"description": "ส่วนลดคูปองเต็มจำนวน", "qty": 1, "unit_price": 0}]})
        self.assertEqual(len(zero["lines"]), 1)

    def test_a_missed_bill_discount_is_derived_only_when_the_printed_vat_confirms_it(self):
        from pearnly_erp_portal.purchasing import entry, recognition

        # 语料 Giffarine（ADR-013）：3.1 把整单折扣 3,162 读成 0；票面 VAT 631.18 = 9,648 × 7/107 印证折后金额。
        lines = [{"description": "Giffarine A", "qty": 40, "unit_price": 300}, {"description": "Giffarine B", "qty": 6,
                                                                                    "unit_price": 135}]
        raw = {"document_type": "tax_invoice", "buyer_tax_id": "0105567178203", "discount_total": 0,
               "printed": {"subtotal": 9016.82, "discount": 0, "vat": 631.18, "total": 9648}, "lines": lines}
        result = recognition._structured(raw)
        self.assertEqual(result["discount_total"], 3162.0)
        totals = entry._calculate({"lines": result["lines"], "has_vat": True, "price_mode": result["price_mode"],
                                   "discount_total": result["discount_total"]})
        self.assertEqual((str(totals["vat_amount"]), str(totals["grand_total"])), ("631.18", "9648.00"))
        self.assertEqual(recognition.review(result), [])
        # 票面 VAT 对不上折后金额：不猜，照常标红。
        unproven = recognition._structured({**raw, "printed": {"subtotal": 9016.82, "vat": 700, "total": 9648}})
        self.assertFalse(unproven.get("discount_total"))
        self.assertIn("computed_total", recognition.review(unproven))

    def test_ocr_text_confirms_our_company_as_buyer_and_recovers_a_misread_tax_id(self):
        from pearnly_erp_portal.purchasing import recognition

        # 语料 SM 采购税票：3.1 没读到买方 → 判成「没写买方、不抵进项」；Vision 原文里印着本公司税号。
        raw = {"document_type": "tax_invoice", "supplier_tax_id": "0107542000017",
               "printed": {"subtotal": 2407.48, "vat": 168.52, "total": 2576},
               "lines": [{"description": "อุปกรณ์สำนักงาน", "qty": 1, "unit_price": 2576}]}
        result = recognition._structured(raw)
        issues = recognition.review(result)
        self.assertEqual((result["has_vat"], "tax_invoice_without_buyer" in issues, "tax_id_checksum" in issues),
                         (False, True, True))
        text = "ใบกำกับภาษี\nเลขประจำตัวผู้เสียภาษี 0107542000011\nลูกค้า บริษัท ซิสเตอร์ เมคอัพ\nTax ID 0105567178203\n2,576.00"
        fixed, found = recognition._anchor(result, issues, text, "0105567178203")
        self.assertEqual((fixed["buyer_tax_id"], fixed["supplier_tax_id"], fixed["has_vat"], found),
                         ("0105567178203", "0107542000011", True, []))
        # 买卖读反：本公司税号被读进卖方 —— 挪到买方，卖方取原文里另一个合法税号。
        swapped = recognition._structured({**raw, "supplier_tax_id": "0105567178203"})
        fixed, found = recognition._anchor(swapped, recognition.review(swapped), text, "0105567178203")
        self.assertEqual((fixed["buyer_tax_id"], fixed["supplier_tax_id"], fixed["has_vat"]),
                         ("0105567178203", "0107542000011", True))
        # 原文里没有本公司税号：不改。
        same, found = recognition._anchor(result, issues, "no tax id here 2,576.00", "0105567178203")
        self.assertIs(same, result)

    def test_vision_is_only_called_when_the_checks_ask_for_it(self):
        from pearnly_core import ocr
        from pearnly_erp_portal.purchasing import recognition

        clean = [({"lines": []}, [], "m")]
        with patch.object(ocr, "text_from_image") as vision:
            self.assertIs(recognition._anchor_with_ocr(clean, [(b"x", "image/jpeg")], "CO-1"), clean)
            flagged = [({"lines": []}, ["computed_total"], "m")]
            recognition._anchor_with_ocr(flagged, [(b"x", "image/jpeg")], "CO-1")
            pdf = [({"lines": []}, ["tax_id_checksum"], "m")]
            recognition._anchor_with_ocr(pdf, [(b"%PDF", "application/pdf")], "CO-1")
        vision.assert_not_called()

    def test_credit_notes_are_not_recorded_as_purchases(self):
        from pearnly_erp_portal.purchasing import recognition
        from pearnly_erp_portal.recognition import policy

        result = recognition._structured({"document_type": "credit_note", "document_title": "ใบลดหนี้",
                                          "printed": {"total": "(349.89)", "vat": "(22.89)"},
                                          "lines": [{"description": "น้ำดื่ม", "qty": 2, "unit_price": -48}]})
        with patch.object(recognition.guard, "require"), \
                patch("pearnly_core.ocr.is_configured", return_value=True), \
                patch.object(recognition.files, "upload", return_value=frappe._dict(file_name="a.jpg",
                             get_content=lambda encodings=None: b"x")), \
                patch.object(recognition.billing, "pages", return_value=1), \
                patch.object(recognition.billing, "gate"), patch.object(recognition.billing, "charge") as charge, \
                patch.object(policy, "read_all", return_value=[(result, [], "m")]), \
                patch("pearnly_core.ocr.orient", side_effect=lambda content, mime: (content, mime)), \
                patch.object(recognition.frappe, "throw", side_effect=_raise), patch.object(recognition, "_", str):
            with self.assertRaises(policy.UnsupportedDocument):
                recognition.recognise([{"file": "F", "kind": "bill"}])
        charge.assert_not_called()

    def test_debit_notes_are_not_recorded_as_purchases(self):
        from pearnly_erp_portal.purchasing import recognition
        from pearnly_erp_portal.recognition import claude as claude_route, policy

        # Claude 路线：种类 debit_note 被票种码记作税票，靠 to_raw 带的标记认出；谷歌路线靠标题
        raw = claude_route.to_raw({"doc_kind": "debit_note"}, {"invoice_number": "SSIEB05001", "total": "107",
                                                                "subtotal": "100", "vat": "7", "lines": []}, "purchase")
        self.assertEqual(raw["document_type"], "tax_invoice")
        for source in ({**raw, "lines": []}, {"document_type": "tax_invoice", "document_title": "ใบเพิ่มหนี้/ใบกำกับภาษี",
                                              "printed": {"total": "107"}, "lines": []}):
            with patch.object(recognition, "_vat_line_name", return_value="VAT"):  # 不可抵进项行的名称走翻译，离线没有缓存
                result = recognition._structured(source)
            self.assertTrue(result.get("debit_note"))
            with patch.object(recognition.guard, "require"), \
                    patch("pearnly_core.ocr.is_configured", return_value=True), \
                    patch.object(recognition.files, "upload", return_value=frappe._dict(file_name="a.jpg",
                                 get_content=lambda encodings=None: b"x")), \
                    patch.object(recognition.billing, "pages", return_value=1), \
                    patch.object(recognition.billing, "gate"), patch.object(recognition.billing, "charge") as charge, \
                    patch.object(policy, "read_all", return_value=[(result, [], "m")]), \
                    patch("pearnly_core.ocr.orient", side_effect=lambda content, mime: (content, mime)), \
                    patch.object(recognition.frappe, "throw", side_effect=_raise), patch.object(recognition, "_", str):
                with self.assertRaises(policy.UnsupportedDocument):
                    recognition.recognise([{"file": "F", "kind": "bill"}])
            charge.assert_not_called()
        # 普通税票不带标记
        with patch.object(recognition, "_vat_line_name", return_value="VAT"):
            self.assertNotIn("debit_note", recognition._structured({"document_type": "tax_invoice", "document_title": "ใบกำกับภาษี",
                                                                    "printed": {"total": "107"}, "lines": []}))

    def test_credit_and_debit_notes_are_not_recorded_as_sales(self):
        from pearnly_erp_portal.recognition import claude as claude_route, policy
        from pearnly_erp_portal.sales import recognition

        doc = {"invoice_number": "SSINB05001", "total": "107", "subtotal": "100", "vat": "7", "buyer_name": "CP ALL",
               "lines": [{"description": "น้ำแข็งยูนิต", "qty": "1", "unit_price": "100", "amount": "100"}]}
        # 票种留在识别结果上（以前 `map_recognised` 丢掉，贷项单建成普通销售）
        plain = recognition._structured(claude_route.to_raw({"doc_kind": "tax_invoice"}, doc, "sales"))
        self.assertIn(plain["document_type"], ("tax_invoice", "receipt"))  # 没有买方税号时按收据（`claude_kinds.document_type`）
        self.assertNotIn("debit_note", plain)
        self.assertEqual(recognition._structured(claude_route.to_raw({"doc_kind": "credit_note"}, doc, "sales"))["document_type"],
                         "credit_note")
        for kind in ("credit_note", "debit_note"):
            result = recognition._structured(claude_route.to_raw({"doc_kind": kind}, doc, "sales"))
            with self.subTest(kind=kind), patch.object(recognition.guard, "require"), \
                    patch("pearnly_core.ocr.is_configured", return_value=True), \
                    patch.object(recognition.files, "upload", return_value=frappe._dict(file_name="a.jpg",
                                 get_content=lambda encodings=None: b"x")), \
                    patch.object(recognition.files, "content_hash", return_value="h"), \
                    patch.object(recognition.billing, "pages", return_value=1), \
                    patch.object(recognition.billing, "gate"), patch.object(recognition.billing, "charge") as charge, \
                    patch.object(policy, "read_all", return_value=[(result, [], "m")]), \
                    patch("pearnly_core.ocr.orient", side_effect=lambda content, mime: (content, mime)), \
                    patch.object(recognition.frappe, "throw", side_effect=_raise), patch.object(recognition, "_", str):
                with self.assertRaises(policy.UnsupportedDocument):
                    recognition.recognise([{"file": "F", "kind": "bill"}])
                charge.assert_not_called()

    def test_a_note_inside_a_file_of_sales_is_dropped_and_the_rest_kept(self):
        """审查：只查第一张时，同一文件里排在后面的贷项 / 借项单成了 additional、LINE 出卡照普通销售录。逐张去掉，留下的照常。"""
        from pearnly_erp_portal.recognition import claude as claude_route, policy
        from pearnly_erp_portal.sales import recognition

        doc = {"invoice_number": "IV001", "total": "107", "subtotal": "100", "vat": "7", "buyer_name": "CP ALL",
               "lines": [{"description": "น้ำแข็งยูนิต", "qty": "1", "unit_price": "100", "amount": "100"}]}
        invoice = recognition._structured(claude_route.to_raw({"doc_kind": "tax_invoice"}, doc, "sales"))
        credit = recognition._structured(claude_route.to_raw({"doc_kind": "credit_note"}, {**doc, "invoice_number": "CN1"},
                                                             "sales"))
        with patch.object(recognition.guard, "require"), \
                patch("pearnly_core.ocr.is_configured", return_value=True), \
                patch.object(recognition.files, "upload", return_value=frappe._dict(file_name="a.jpg", get_content=lambda encodings=None: b"x")), \
                patch.object(recognition.files, "content_hash", return_value="h"), \
                patch.object(recognition.files, "combined_hash", return_value="h"), \
                patch.object(recognition.billing, "pages", return_value=1), \
                patch.object(recognition.billing, "gate"), patch.object(recognition.billing, "charge") as charge, \
                patch.object(policy, "read_all", return_value=[(credit, [], "m"), (invoice, [], "m")]), \
                patch.object(recognition, "_customer", return_value=None), patch.object(recognition, "_several", return_value=False), \
                patch("pearnly_core.ocr.orient", side_effect=lambda content, mime: (content, mime)), \
                patch.object(recognition.frappe, "throw", side_effect=_raise), patch.object(recognition, "_", str):
            out = recognition.recognise([{"file": "F", "kind": "bill"}], prefill=False)
        self.assertEqual((out["doc_no"], out["additional"]), ("IV001", []))
        charge.assert_called_once()

    def test_non_claimable_vat_added_on_top_is_part_of_the_cost(self):
        from pearnly_erp_portal.integrations import intake
        from pearnly_erp_portal.purchasing import entry, recognition

        # 语料 e402…：自助餐收据（不能抵进项），票面 2,544 + VAT 178.08 = 2,722。
        # 行名按站点语言翻译：离线容器没有翻译缓存，这里不测翻译本身。
        translate = patch.object(recognition, "_", lambda message, lang=None: message)
        translate.start()
        self.addCleanup(translate.stop)
        raw = {"document_type": "receipt", "document_title": "ใบเสร็จรับเงิน", "rounding": -0.08,
               "printed": {"subtotal": 2544, "vat": 178.08, "total": 2722}, "lines": [
                   {"description": "Buffet Premium 799", "qty": 3, "unit_price": 799},
                   {"description": "เครื่องดื่มรีฟิล", "qty": 3, "unit_price": 49}]}
        result = recognition._structured(raw)
        recognition._finish(result)  # 归组后会再跑一次：不重复加
        vat_rows = [row for row in result["lines"] if row.get(recognition.NON_CLAIMABLE_VAT)]
        self.assertEqual((result["has_vat"], len(vat_rows), vat_rows[0]["unit_price"], vat_rows[0]["item_type"]),
                         (False, 1, 178.08, "service"))
        totals = entry._calculate({"lines": result["lines"], "has_vat": False, "price_mode": result.get("price_mode"),
                                   "rounding": result.get("rounding")})
        self.assertEqual(str(totals["grand_total"]), "2722.00")
        self.assertEqual(recognition.review(result), [])
        # LINE 里选了「库存商品」：这一行仍是服务、不进仓库。
        doc = _doc(item_kind="goods", result=json.dumps(result))
        with patch.object(intake, "_fallback_name", return_value="x"):
            rows = intake.build_payload(doc)["lines"]
        self.assertEqual([(row["item_type"], "warehouse" in row) for row in rows],
                         [("goods", True), ("goods", True), ("service", False)])
        # 含税价的简式税票明细里已含 VAT：不加这一行。
        abb = recognition._structured({"document_type": "simplified_tax_invoice", "printed": {"vat": 8.57, "total": 131},
                                       "lines": [{"description": "x", "qty": 1, "unit_price": 131}]})
        self.assertFalse(any(row.get(recognition.NON_CLAIMABLE_VAT) for row in abb["lines"]))

    def test_printed_dates_are_converted_by_code(self):
        from datetime import date

        from pearnly_erp_portal.recognition import dates

        today = date(2026, 9, 26)
        self.assertEqual(dates.printed("10/05/2569", today), "2026-05-10")   # 佛历四位
        self.assertEqual(dates.printed("07/05/2026", today), "2026-05-07")   # 公历四位
        self.assertEqual(dates.printed("19/05/69", today), "2026-05-19")     # 两位：只有佛历说得通
        self.assertEqual(dates.printed("07.05.26", today), "2026-05-07")     # 两位：只有公历说得通
        self.assertEqual(dates.printed("2569-05-27", today), "2026-05-27")
        self.assertIsNone(dates.printed("10 พ.ค. 69", today))               # 泰文月份：交给模型
        self.assertIsNone(dates.printed("31/02/2026", today))
        # 到期日：模型照抄了票面「19/05/69」—— 按单据日期之后换算；已是 ISO 原样；换不出不填。
        self.assertEqual(dates.due("19/05/69", "2026-05-19"), "2026-05-19")
        self.assertEqual(dates.due("18/06/69", "2026-05-19"), "2026-06-18")
        self.assertEqual(dates.due("2026-06-18", "2026-05-19"), "2026-06-18")
        self.assertIsNone(dates.due("30 วัน", "2026-05-19"))

    def test_dates_are_soft(self):
        from datetime import date

        from pearnly_erp_portal.recognition import checks

        today = date(2026, 9, 26)
        self.assertEqual(checks.date_issues("2026-09-28", today), ["date_future"])
        self.assertEqual(checks.date_issues("2016-05-07", today), ["date_old"])  # 佛历年份读错十年
        self.assertEqual(checks.date_issues("2026-05-07", today), [])
        self.assertEqual(checks.hard(["date_old", "computed_total"]), ["computed_total"])


class Escalation(unittest.TestCase):
    """ADR-013：3.1 读 → 金额 / 结构对不上才 3.1 带提示复核 → 站点开关打开才升级（默认关）。"""

    def read(self, answers, review, upgrade=None):
        from pearnly_core import ocr

        from pearnly_erp_portal.recognition import policy

        calls = []

        self.last_prompts = []

        def fake(prompt, images, *, model, thinking=None, **kw):
            calls.append((model, thinking, "failed these checks" in prompt))
            self.last_prompts.append(prompt)
            self.assertEqual(kw.get("max_tokens"), policy.MAX_OUTPUT_TOKENS)
            return answers[len(calls) - 1]

        vision = patch.object(ocr, "text_from_image", return_value=None)
        if not isinstance(ocr.text_from_image, Mock):  # 调用方自己替换了原文时不覆盖
            vision.start()
            self.addCleanup(vision.stop)
        with patch.object(ocr, "json_from_images", side_effect=fake), \
                patch.object(policy, "escalation", return_value=upgrade), \
                patch.object(frappe, "logger", return_value=Mock(), create=True):
            result = policy.read("P", [(b"x", "image/jpeg")], structured=lambda raw: raw if "lines" in raw else None,
                                 review=review, label="t")
        return result, calls

    def test_a_clean_first_read_is_not_read_again(self):
        (result, issues, model), calls = self.read([{"lines": [], "n": 1}], lambda r: [])
        self.assertEqual(calls, [("gemini-3.1-flash-lite", {"thinkingLevel": "MINIMAL"}, False)])
        self.assertEqual((result["n"], issues, model), (1, [], "gemini-3.1-flash-lite"))

    def test_amounts_that_do_not_add_up_get_a_hinted_recheck_with_the_same_cheap_model(self):
        answers = [{"lines": [], "n": 1, "printed": {"total": 10}}, {"lines": [], "n": 2}]
        (result, issues, model), calls = self.read(answers, lambda r: ["computed_total"] if r["n"] == 1 else ["date_old"])
        self.assertEqual(calls, [("gemini-3.1-flash-lite", {"thinkingLevel": "MINIMAL"}, False),
                                 ("gemini-3.1-flash-lite", {"thinkingLevel": "LOW"}, True)])
        self.assertEqual((result["n"], issues, model), (2, ["date_old"], "gemini-3.1-flash-lite"))
        # 复核没有改善：保留第一次。
        (result, _issues, _model), _calls = self.read(answers, lambda r: ["computed_total"])
        self.assertEqual(result["n"], 1)

    def test_problems_a_reread_does_not_fix_are_only_flagged(self):
        # 语料实测：税号校验位不过，3.8 重读多半还是错 —— 只标红（采购识别另用 OCR 原文核对）；软标注同样不重读。
        for issues in (["tax_id_checksum"], ["date_old"], ["credit_note"], ["tax_invoice_without_buyer"]):
            with self.subTest(issues):
                (_result, got, _model), calls = self.read([{"lines": [], "n": 1}], lambda r, i=issues: i)
                self.assertEqual((len(calls), got), (1, issues))

    def test_an_unreadable_photo_goes_straight_to_the_ocr_text_read(self):
        from pearnly_core import ocr

        # 语料实测：严重退化的照片让模型重复输出、写满上限；看图复核会同样失控，直接「原图 + 原文」读。
        with patch.object(ocr, "text_from_image", return_value="TOTAL 98.00"):
            (result, issues, model), calls = self.read([None, {"lines": [], "n": 2}], lambda r: [])
        self.assertEqual((len(calls), calls[1][2], result["n"]), (2, False, 2))
        self.assertIn("OCR transcript", self.last_prompts[1])
        (result, _issues, _model), calls = self.read([None], lambda r: [])  # 没有原文：不再花钱
        self.assertEqual((len(calls), result), (1, None))

    def test_a_recheck_that_still_fails_reads_the_image_with_its_ocr_text(self):
        from pearnly_core import ocr

        from pearnly_erp_portal.recognition import policy

        # 语料 NBC 逐行折扣 / Giffarine 整单折扣：看图两次都对不上，「原图 + OCR 原文」读对。
        answers = [{"lines": [], "n": 1}, {"lines": [], "n": 2}, {"lines": [], "n": 3}]
        review = lambda r: [] if r["n"] == 3 else ["computed_total"]
        with patch.object(ocr, "text_from_image", return_value="TOTAL 67,852.80") as vision:
            (result, issues, model), calls = self.read(answers, review)
        vision.assert_called_once()
        self.assertEqual((result["n"], issues, len(calls)), (3, [], 3))
        with patch.object(ocr, "text_from_image", return_value=None):
            (result, _issues, _model), calls = self.read(answers[:2], review)
        self.assertEqual((result["n"], len(calls)), (1, 2))  # 没有原文：不再读

    def test_the_site_switch_upgrades_only_high_value_documents_that_still_fail(self):
        big = {"lines": [], "n": 1, "printed": {"total": 80000}}
        answers = [big, dict(big, n=2), {"lines": [], "n": 3}]
        review = lambda r: [] if r["n"] == 3 else ["computed_total"]
        (result, _issues, model), calls = self.read(answers, review, upgrade=("gemini-3.8-flash", 50000))
        self.assertEqual(([c[0] for c in calls], result["n"], model),
                         (["gemini-3.1-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash"], 3, "gemini-3.8-flash"))
        small = {"lines": [], "n": 1, "printed": {"total": 300}}
        (_result, _issues, _model), calls = self.read([small, dict(small, n=2)], review,
                                                      upgrade=("gemini-3.8-flash", 50000))
        self.assertEqual(len(calls), 2)  # 金额不到下限：不升级
        (_result, _issues, _model), calls = self.read([big, dict(big, n=2)], review)
        self.assertEqual(len(calls), 2)  # 默认没有开关：不升级

    def test_a_pdf_with_a_text_layer_is_read_as_text_first(self):
        from pearnly_core import ocr

        from pearnly_erp_portal.recognition import inputs, policy

        sent = []

        def fake(prompt, images, *, model, thinking=None, **kw):
            sent.append((model, "PAGE TEXT" in prompt, len(images)))
            return {"lines": [], "n": len(sent)}

        pdf = [(b"%PDF", "application/pdf")]
        with patch.object(ocr, "json_from_images", side_effect=fake), \
                patch.object(policy, "escalation", return_value=None), \
                patch.object(frappe, "logger", return_value=Mock(), create=True), \
                patch.object(inputs, "pdf_text", return_value=(1, "PAGE TEXT " * 40)):
            policy.read("P", pdf, structured=lambda raw: raw, review=lambda r: ["computed_total"] if r["n"] == 1 else [],
                        label="t")
        # 首读只给文字、不传原件；金额对不上，复核读 PDF 原件。
        self.assertEqual(sent, [("gemini-3.1-flash-lite", True, 0), ("gemini-3.1-flash-lite", False, 1)])
        with patch.object(inputs, "pdf_text", return_value=(3, "short")):
            self.assertIsNone(inputs.text_path(pdf))  # 文字太少（扫描件）：照常传原件

    def test_pdf_page_limit(self):
        from pearnly_erp_portal.recognition import inputs

        # 上限是三产品原件上传的共用上限（12-03 起 128，原 50；盘点 2026-11-08 P0-3；旧线上 20）：上限页数照常读，多一页拒
        from pearnly_core.originals import rules

        self.assertEqual(inputs.MAX_PAGES, rules.MAX_PDF_PAGES)
        within = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "x")] * inputs.MAX_PAGES)
        over = SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda: "x")] * (inputs.MAX_PAGES + 1))
        with patch("pypdf.PdfReader", return_value=within, create=True), \
                patch.object(frappe, "throw", side_effect=frappe.ValidationError, create=True), \
                patch.object(frappe, "_", _same, create=True):
            self.assertEqual(inputs.pdf_text(b"%PDF")[0], inputs.MAX_PAGES)
        with patch("pypdf.PdfReader", return_value=over, create=True), \
                patch.object(frappe, "throw", side_effect=frappe.ValidationError, create=True), \
                patch.object(frappe, "_", _same, create=True):
            with self.assertRaises(frappe.ValidationError):
                inputs.pdf_text(b"%PDF")

    def read_all(self, pages, answers, review=lambda result: [], progress=None):
        from pearnly_core import ocr

        from pearnly_erp_portal.recognition import inputs, policy

        calls = []

        def fake(prompt, images, *, model, thinking=None, **kw):
            calls.append(model)
            return answers[len(calls) - 1]

        with patch.object(ocr, "json_from_images", side_effect=fake), \
                patch.object(frappe, "logger", return_value=Mock(), create=True), \
                patch.object(inputs, "pdf_pages", return_value=pages), \
                patch.object(inputs, "text_path", return_value=None):
            documents = policy.read_all("P", [(b"%PDF", "application/pdf")], structured=lambda raw: dict(raw),
                                        review=review, label="t", fields=("doc_no", "supplier_name"), progress=progress)
        return documents, calls

    def test_web_wait_screen_hears_each_page_as_it_is_read(self):
        # 用户 2026-09-30「按页分进度，不要按份」：多页 PDF 逐页读，每读完一页回报一次（含读不出的页）。
        heard = []
        a1 = {"doc_no": "A1", "lines": [{"n": 1}], "printed": {"total": 30}}
        self.read_all([b"p1", b"p2", b"p3"], [dict(a1), None, None, dict(a1)],
                      progress=lambda done, total: heard.append((done, total)))
        self.assertEqual(heard, [(0, 3), (1, 3), (2, 3), (3, 3)])

    def test_progress_is_kept_per_user_and_a_bad_key_reports_nothing(self):
        from pearnly_erp_portal.recognition import progress

        store = {}
        cache = Mock(set_value=lambda key, value, expires_in_sec=None: store.__setitem__(key, value),
                     get_value=lambda key: store.get(key))
        # 进度与结果在不淘汰的状态存储（`pearnly_core.execution.state`，2026-10-02 网页识别改后台）；推送这里不管
        with patch("pearnly_core.execution.state.store", return_value=cache), \
                patch.object(frappe, "publish_realtime", Mock(), create=True), \
                patch.object(frappe, "session", Mock(user="a@example.com"), create=True):
            self.assertIsNone(progress.reporter("x"))
            self.assertIsNone(progress.reporter(None))
            progress.reporter("k" * 24)(2, 5)
            self.assertEqual(progress.read("k" * 24), {"state": "running", "done": 2, "total": 5})
            self.assertEqual(progress.read("../other"), {})
        with patch("pearnly_core.execution.state.store", return_value=cache), \
                patch.object(frappe, "session", Mock(user="b@example.com"), create=True):
            self.assertEqual(progress.read("k" * 24), {})

    def test_pages_are_read_one_by_one_and_grouped_by_document_number(self):
        # 旧线上 13 页撞限流：逐页读、按单号归组；续页没合计不触发升级。
        answers = [{"doc_no": "A1", "supplier_name": "S", "lines": [{"n": 1}], "printed": {}},
                   {"doc_no": "", "lines": [{"n": 2}], "printed": {"total": 30}},
                   {"doc_no": "B7", "lines": [{"n": 3}], "printed": {"total": 5}}]
        missing = lambda result: [] if (result.get("printed") or {}).get("total") else ["total_missing"]
        documents, calls = self.read_all([b"p1", b"p2", b"p3"], answers, review=missing)
        self.assertEqual(calls, ["gemini-3.1-flash-lite"] * 3)
        self.assertEqual([(d["doc_no"], [row["n"] for row in d["lines"]], d["printed"].get("total"), codes)
                          for d, codes, _model in documents],
                         [("A1", [1, 2], 30, []), ("B7", [3], 5, [])])

    def test_recognition_asks_the_shared_reader_to_keep_stacked_documents(self):
        seen = []
        from pearnly_core import ocr

        from pearnly_erp_portal.recognition import inputs, policy

        def fake(prompt, images, *, model, thinking=None, **kw):
            seen.append(kw.get("stacked"))
            return {"doc_no": "A1", "lines": [], "printed": {"total": 1}}

        with patch.object(ocr, "json_from_images", side_effect=fake), \
                patch.object(frappe, "logger", return_value=Mock(), create=True), \
                patch.object(inputs, "text_path", return_value=None):
            policy.read_all("P", [(b"x", "image/jpeg")], structured=lambda raw: dict(raw), review=lambda r: [],
                            label="t", fields=("doc_no",))
        self.assertEqual(seen, ["additional_documents"])  # 读法里每次调用都带，这里首读就过了

    def test_an_unreadable_page_marks_the_document_before_it_instead_of_vanishing(self):
        # 2026-09-28 压测：一页模型复读失控（单号后一长串 0），几次都读不出；旧做法静默跳过，那页上的单据就漏了。
        a1 = {"doc_no": "A1", "lines": [{"n": 1}], "printed": {"total": 30}}
        b7 = {"doc_no": "B7", "lines": [{"n": 3}], "printed": {"total": 5}}
        documents, calls = self.read_all([b"p1", b"p2", b"p3"], [dict(a1), None, None, dict(b7)])
        self.assertEqual(len(calls), 4)  # 读不出的那页照旧带提示复核一次
        self.assertEqual([(d["doc_no"], d.get("unread_pages"), codes) for d, codes, _model in documents],
                         [("A1", [2], ["page_unread"]), ("B7", None, [])])
        documents, _calls = self.read_all([b"p1", b"p2"], [None, None, dict(a1)])
        self.assertEqual([(d["doc_no"], d.get("unread_pages"), codes) for d, codes, _model in documents],
                         [("A1", [1], ["page_unread"])])
        continued = {"doc_no": "", "lines": [{"n": 2}], "printed": {}}
        documents, _calls = self.read_all([b"p1", b"p2", b"p3"], [dict(a1), dict(continued), None, None])
        self.assertEqual([(d["doc_no"], d.get("unread_pages"), codes) for d, codes, _model in documents],
                         [("A1", [3], ["page_unread"])])

    def test_a_single_result_wrapped_in_an_array_is_read(self):
        from pearnly_core import ocr

        replies = []

        def post(url, headers, payload, timeout_s, model):
            return Mock(status_code=200, json=Mock(return_value={"candidates": [
                {"content": {"parts": [{"text": replies.pop(0)}]}}]}))

        self.enterContext(patch.object(ocr, "backend", return_value="aistudio"))
        self.enterContext(patch.object(ocr, "api_key", return_value="k"))
        self.enterContext(patch.object(ocr, "endpoint", return_value="https://x/{model}"))
        self.enterContext(patch.object(ocr, "_post_with_backoff", side_effect=post))
        self.enterContext(patch.object(frappe, "logger", return_value=Mock(), create=True))
        stacked = '[{"doc_no": "A1"}, {"doc_no": "A2", "additional_documents": [{"doc_no": "A3"}]}]'
        for text, key, expected in (
                ('[{"doc_no": "A1"}]', None, {"doc_no": "A1"}), ('{"doc_no": "A1"}', None, {"doc_no": "A1"}),
                # 一张图几张单写成数组（2026-09-28 压测实测）：ERP 给了 stacked 就第一张作主、其余进附加单据；
                # DMS 身份证等不传 stacked 的照旧按读不出。
                (stacked, "additional_documents",
                 {"doc_no": "A1", "additional_documents": [{"doc_no": "A2"}, {"doc_no": "A3"}]}),
                (stacked, None, None), ("[1]", "additional_documents", None), ("[]", None, None),
                ('"text"', None, None), ("broken", None, None)):
            with self.subTest(text=text, key=key):
                replies.append(text)
                self.assertEqual(ocr.json_from_images("P", [(b"x", "image/jpeg")], model="m", stacked=key), expected)

    def test_several_documents_on_one_image_become_separate_documents(self):
        answers = [{"doc_no": "R1", "lines": [], "additional_documents": [{"doc_no": "R2", "lines": []}]}]
        documents, calls = self.read_all([], answers)
        self.assertEqual([d["doc_no"] for d, _codes, _model in documents], ["R1", "R2"])
        self.assertTrue(all("additional_documents" not in d for d, _codes, _model in documents))

    def test_thinking_is_sent_only_when_asked(self):
        from pearnly_core import ocr

        sent = {}

        def post(url, headers, payload, timeout_s, model):
            sent.update(payload["generationConfig"])
            return Mock(status_code=200, json=Mock(return_value={"candidates": [
                {"content": {"parts": [{"text": "{}"}]}}]}))

        self.enterContext(patch.object(ocr, "backend", return_value="aistudio"))
        self.enterContext(patch.object(ocr, "api_key", return_value="k"))
        self.enterContext(patch.object(ocr, "endpoint", return_value="https://x/{model}"))
        self.enterContext(patch.object(ocr, "_post_with_backoff", side_effect=post))
        ocr.json_from_images("P", [(b"x", "image/jpeg")], model="gemini-3.8-flash", thinking=ocr.thinking_for("gemini-3.8-flash"))
        self.assertEqual(sent["thinkingConfig"], {"thinkingLevel": "LOW"})
        sent.clear()
        ocr.json_from_images("P", [(b"x", "image/jpeg")], model="gemini-3.8-flash")
        self.assertNotIn("thinkingConfig", sent)  # DMS 等不传的调用照旧


class WebRecognition(unittest.TestCase):
    def test_busy_provider_gives_a_plain_message_on_the_web_only(self):
        from pearnly_core.execution.errors import Deferred

        from pearnly_erp_portal.recognition import policy

        def busy():
            raise Deferred("provider_429", 10)

        with patch.object(frappe, "throw", side_effect=RuntimeError, create=True) as thrown, \
                patch.object(frappe, "_", _same, create=True):
            with self.assertRaises(RuntimeError):
                policy.for_web(busy)
        self.assertIn("busy", thrown.call_args.args[0])
        with self.assertRaises(Deferred):
            busy()  # LINE 队列那条路不包：限流要原样交给队列重试


class Billing(Base):
    """按套餐扣：开工前查余额，识别成功才报账，按物理页，B 档（用户 2026-09-26）。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(intake, "card_notes", return_value=("", "", None)))  # 出卡前核原因：这里没有可判的

    def test_units_are_physical_pages(self):
        from pearnly_erp_portal.recognition import billing, inputs

        with patch.object(inputs, "pdf_page_count", return_value=13):
            self.assertEqual(billing.pages([(b"%PDF", "application/pdf"), (b"img", "image/jpeg")]), 14)

    def test_gate_says_insufficient_balance_but_never_blames_the_user_for_our_outage(self):
        from pearnly_core import billing_client
        from pearnly_core.execution.errors import Deferred

        from pearnly_erp_portal.recognition import billing

        self.enterContext(patch.object(billing, "_", _same))
        self.enterContext(patch.object(frappe, "throw", side_effect=lambda msg, exc=None: (_ for _ in ()).throw(
            (exc or frappe.ValidationError)(msg)), create=True))
        with patch.object(billing_client, "status", return_value={"allowed": False, "error_code": "insufficient_balance"}):
            with self.assertRaises(billing.InsufficientBalance):
                billing.gate(1)
        with patch.object(billing_client, "status", return_value={"allowed": False, "error_code": "lookup_error"}):
            with self.assertRaises(Deferred):
                billing.gate(1)
        with patch.object(billing_client, "status", return_value={"allowed": True}) as status:
            billing.gate(3)
        status.assert_called_once_with("pdf", 3, tier="B")

    def test_line_charges_once_per_intake_and_tells_the_sender_to_top_up(self):
        from pearnly_erp_portal.recognition import billing

        doc = _doc(status=intake.QUEUED, language="th")
        doc.reload = lambda: None
        doc.save = lambda **kw: None
        self.enterContext(patch.object(frappe, "get_doc", return_value=doc, create=True))
        self.enterContext(patch("pearnly_core.line_binding.user_of", return_value="buyer"))
        seen = {}
        self.enterContext(patch.object(intake, "_recogniser", return_value=SimpleNamespace(
            recognise=lambda files, **kw: seen.update(kw) or {"lines": []})))
        self.enterContext(patch.object(intake, "totals", return_value={}))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_cards.preview", return_value={}))
        intake.run("LI-1", "U1")
        self.assertEqual(seen["billing_reference"], "erp.line_intake:LI-1")

        def broke(files, **kw):
            raise billing.InsufficientBalance("Top up please")

        doc.status = intake.QUEUED
        self.checkpoints.clear()  # 另一张、另一份 Work（检查点按 Work 存）
        self.enterContext(patch.object(intake, "_recogniser", return_value=SimpleNamespace(recognise=broke)))
        self.enterContext(patch.object(intake, "_drop"))
        intake.run("LI-1", "U1")
        self.assertEqual(self.last_text(), "Top up please")


def _stale_save():
    """Frappe 保存前比对抛的那一种 TimestampMismatchError（`conflicts._stale_save` 按 frappe/model/document.py 的 check_if_latest 认）。"""
    namespace = {"frappe": frappe}
    exec(compile("def check_if_latest():\n    raise frappe.TimestampMismatchError('modified after you opened it')\n",
                 "frappe/model/document.py", "exec"), namespace)
    namespace["check_if_latest"]()


class _Card:
    """一张收单记录的替身：按名字加锁读回同一张；``conflicts`` 次保存先撞保存前比对，撞了就退回上次存下的样子（同整笔回滚）。"""

    def __init__(self, conflicts=0, **values):
        self.__dict__.update(dict(name="LI-1", direction="purchase", company="CO-1", party="SUP-1", status=intake.QUEUED,
                                  sent_by="buyer", line_user_id="U1", language="th", line_message_id="M1",
                                  source_file_name="FILE-1", source_file="/private/files/a.jpg", result=None), **values)
        self.conflicts, self.saves = conflicts, []
        self._kept = self._fields()

    def _fields(self):
        return {key: value for key, value in self.__dict__.items() if key not in ("conflicts", "saves", "_kept")}

    def get(self, key, default=None):
        return self.__dict__.get(key, default)

    def update(self, values):
        self.__dict__.update(values)

    def reload(self):
        pass

    def save(self, **kwargs):
        if self.conflicts:
            self.conflicts -= 1
            self.__dict__.update(self._kept)
            _stale_save()
        self._kept = self._fields()
        self.saves.append({"status": self.status, "source_file_name": self.source_file_name})


class QueuedTooLong(Base):
    """排队满 6 小时判失败的，照识别失败那句请本人重发（限制整改 M40，12-22：原来不说）；不是从 LINE 来的没有人可回。"""

    def test_the_sender_is_asked_to_send_it_again(self):
        rows = [frappe._dict(name="LI-1", source_file_name="", status=intake.QUEUED, line_user_id="U1", language="zh"),
                frappe._dict(name="LI-2", source_file_name="", status=intake.QUEUED, line_user_id="", language="")]
        with patch.object(frappe, "get_all", return_value=rows), patch.object(intake, "_drop") as drop, \
                patch.object(intake, "add_to_date"), patch.object(intake, "now_datetime"), \
                patch.object(intake.line_out, "deliver") as deliver:
            intake.expire_stale()
        self.assertEqual([call.args[0].name for call in drop.call_args_list], ["LI-1", "LI-2"])
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.args[:2], (intake.recog_key("LI-1"), "U1"))


class SaveConflict(Base):
    """④ #12：识别任务记结果 / 记原件撞保存前比对（关快照隔离后另一路在识别期间改过这张）只重来库内那一段：识别、扣费、取件、上传都
    只做一次；用尽按队列稍后再来，重跑从检查点取回结果；记不上的原件登记删掉。"""

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.integrations import line_out

        self.enterContext(patch.object(intake, "card_notes", return_value=("", "", None)))
        self.enterContext(patch.object(intake, "totals", return_value={}))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_cards.preview", return_value={}))
        self.enterContext(patch("pearnly_core.line_binding.user_of", return_value="buyer"))
        self.enterContext(patch("pearnly_core.transaction.conflicts.time.sleep"))
        self.enterContext(patch("pearnly_core.transaction.conflicts._drop_messages"))  # 替身里没有 frappe.local.flags
        self.enterContext(patch.object(frappe, "log_error", create=True))
        self.enterContext(patch.object(intake.line_items, "prepare"))
        self.sent = self.enterContext(patch.object(line_questions, "send"))
        # 12-18：识别完的消息经 `line_out.deliver`（等结果回执）回；替身转给 ``self.sent`` 记 (收件人, 消息, 令牌)
        self.enterContext(patch.object(line_out, "deliver", side_effect=lambda key, to, messages, token="": self.sent(to, messages, token)))
        self.enterContext(patch.object(line_questions, "begin", return_value=[{"type": "flex"}]))
        self.enterContext(patch.object(line_out, "reply_or_push"))
        self.recognised, self.charges = [], []

        def recognise(files, **kw):
            self.recognised.append(files)
            self.charges.append(kw["billing_reference"])  # 识别成功才报账（同一 reference 只扣一次）
            return {"doc_no": "INV-9", "lines": []}

        self.enterContext(patch.object(intake, "_recogniser", return_value=SimpleNamespace(recognise=recognise)))
        self.deleted = []
        self.enterContext(patch.object(frappe, "delete_doc", side_effect=lambda doctype, name, **kw: self.deleted.append(
            (doctype, name)), create=True))
        frappe.db.exists.return_value = True

    def card(self, card):
        self.locked = []

        def get_doc(*args, **kwargs):
            if args and args[0] == intake.DOCTYPE:
                self.locked.append(kwargs.get("for_update", False))
                return card
            raise AssertionError(args)

        self.enterContext(patch.object(frappe, "get_doc", side_effect=get_doc, create=True))
        return card

    def test_a_stale_save_after_recognition_records_the_result_without_recognising_again(self):
        card = self.card(_Card(conflicts=1))
        self.assertEqual(intake.run("LI-1", "U1"), {})
        self.assertEqual((card.status, json.loads(card.result)["doc_no"]), (intake.READY, "INV-9"))
        self.assertEqual((len(self.recognised), self.charges), (1, ["erp.line_intake:LI-1"]))
        self.sent.assert_called_once()  # 发 LINE 在记结果提交之后，只一次
        # 开头判状态与记结果都是加锁读（关快照隔离后普通读可能还是取消之前的样子）
        self.assertTrue(self.locked and all(self.locked), self.locked)

    def test_exhausted_record_defers_and_the_rerun_takes_the_checkpoint(self):
        from pearnly_core.execution.errors import Deferred
        from pearnly_core.transaction import conflicts

        card = self.card(_Card(conflicts=conflicts.ATTEMPTS))
        with self.assertRaises(Deferred):
            intake.run("LI-1", "U1")
        self.assertEqual(card.status, intake.QUEUED)  # 替身里没有真回滚：状态没写成待提交就是没记上
        self.sent.assert_not_called()
        intake.run("LI-1", "U1")  # 队列稍后再来：同一份 Work 的检查点里有结果
        self.assertEqual((card.status, len(self.recognised), len(self.charges)), (intake.READY, 1, 1))
        self.sent.assert_called_once()

    def test_a_card_cancelled_during_recognition_is_not_turned_back_to_ready(self):
        card = self.card(_Card())
        original = intake._recogniser.return_value.recognise

        def cancelled_meanwhile(files, **kw):
            card.status = intake.CANCELLED
            return original(files, **kw)

        intake._recogniser.return_value.recognise = cancelled_meanwhile
        self.assertEqual(intake.run("LI-1", "U1"), {"cancelled": "not_queued"})
        self.assertEqual((card.status, card.saves), (intake.CANCELLED, []))
        self.sent.assert_not_called()

    def fetching(self, conflicts):
        from pearnly_core import line

        card = self.card(_Card(conflicts=conflicts, source_file_name=None, source_file=None))
        self.download = self.enterContext(patch.object(line, "download_message_content", return_value=b"img"))
        self.stored = self.enterContext(patch.object(intake, "_store", return_value=SimpleNamespace(
            name="ERO-F1.bin", file_url="/private/files/ERO-F1.bin")))
        return card

    def test_a_stale_save_after_fetching_records_the_file_without_downloading_again(self):
        card = self.fetching(1)
        self.assertEqual(intake.run("LI-1", "U1", filename="line-M1.jpg"), {})
        self.assertEqual((self.download.call_count, self.stored.call_count), (1, 1))
        self.assertEqual((card.source_file_name, card.status, self.deleted), ("ERO-F1.bin", intake.READY, []))
        self.assertEqual(self.recognised, [[{"file": "ERO-F1.bin", "kind": "bill"}]])

    def test_exhausted_file_record_deletes_the_uploaded_registration(self):
        from pearnly_core.execution.errors import Deferred
        from pearnly_core.transaction import conflicts

        card = self.fetching(conflicts.ATTEMPTS)
        with self.assertRaises(Deferred):
            intake.run("LI-1", "U1", filename="line-M1.jpg")
        # 存放处那份：登记 File 删掉时排提交后任务删（`originals.registered.RegisteredFile.on_trash`）
        self.assertEqual(self.deleted, [("File", "ERO-F1.bin")])
        self.assertEqual((card.source_file_name, self.recognised, self.charges), (None, [], []))

    def test_a_failed_file_record_deletes_the_uploaded_registration_and_raises(self):
        """④ code-review 6：记原件那一段抛的不是冲突（校验失败、等锁超时）：File 已先提交，登记删掉再原样抛（不留孤儿）。"""
        card = self.fetching(0)

        def broken(**kwargs):
            raise frappe.ValidationError("bad value")

        card.save = broken
        with self.assertRaises(frappe.ValidationError):
            intake._fetch(card, "line-M1.jpg")
        self.assertEqual(self.deleted, [("File", "ERO-F1.bin")])


class Products(Base):
    def test_purchase_created_items_take_our_running_code_not_the_printed_one(self):
        from pearnly_erp_portal.products import purchase, service

        created = []
        item = SimpleNamespace(name="PRD-9", code="P-000099", barcode=None, base_unit="pcs", unit="pcs", is_active=1)

        def get_doc(value, name=None):
            if isinstance(value, dict):
                created.append(value)
                return SimpleNamespace(insert=lambda **kw: None, name="PRD-9")
            return item

        self.enterContext(patch("pearnly_erp_portal.access.guard.require"))
        self.enterContext(patch.object(frappe, "get_all", return_value=[], create=True))
        self.enterContext(patch.object(frappe, "get_doc", side_effect=get_doc, create=True))
        self.enterContext(patch.object(service, "_allocate_code", return_value="P-000099"))
        self.enterContext(patch.object(service, "_assert_unique"))
        self.enterContext(patch("pearnly_erp_portal.masters.new_master.settle"))  # 同名新件核对要另开数据库连接，单测在 tests/test_erp_one_new_item.py
        line = purchase.resolve({"description": "Cushion 01", "code": "110814SX001", "qty": 48,
                                 "unit": "pcs", "unit_price": 589, "line_total": 22617.6})
        self.assertEqual(created[0]["code"], "P-000099")
        self.assertEqual((line["product"], line["code"]), ("PRD-9", "P-000099"))


class SourceFile(Base):
    def test_the_card_uses_its_own_file_record_not_a_shared_url(self):
        # The same photo sent twice gets two File records sharing one file_url; looking the
        # file up by URL returned the earlier card's attached copy and recognition was refused.
        self.assertEqual(intake._file_name(_doc(source_file_name="FILE-2")), "FILE-2")

    def test_the_source_file_is_never_auto_attached_to_the_intake_record(self):
        # Frappe attaches Files referenced by Attach fields to the saved record; an attached
        # file is no longer the uploader's own unattached upload, so recognition refused it.
        from pathlib import Path

        meta = json.loads((Path(intake.__file__).parents[1] / "pearnly_erp_portal" / "doctype"
                           / "erp_line_intake" / "erp_line_intake.json").read_text())
        types = {f["fieldname"]: f["fieldtype"] for f in meta["fields"]}
        self.assertNotIn("Attach", {types["source_file"], types["source_file_name"]})
        self.assertFalse([name for name, kind in types.items() if kind in ("Attach", "Attach Image")])


class Web(Base):
    """卡片「编辑」打开网页端原生页 → 提交入账（用户 2026-09-25）。"""

    def setUp(self):
        super().setUp()
        self.doc = _doc()
        self.enterContext(patch.object(frappe, "db", Mock(), create=True))
        frappe.db.exists.return_value = True
        frappe.db.get_value.side_effect = lambda doctype, name, fields=None, **kw: (
            frappe._dict(name="FILE-1", file_name="a.jpg", file_url="/private/files/a.jpg") if doctype == "File"
            else "Acme Co" if doctype == "ERP Supplier"
            else name if doctype == intake.DOCTYPE and kw.get("for_update") else None)  # `_owned(lock=True)` 的加锁读
        self.enterContext(patch.object(frappe, "get_doc", side_effect=lambda doctype, name=None, **kw: self.doc))
        self.enterContext(patch.object(intake, "_file_name", return_value="FILE-1"))
        self.enterContext(patch.object(intake, "now", lambda: "2026-09-25 23:00:00"))
        self.active = self.enterContext(patch("pearnly_erp_portal.masters.company.active_company", return_value="CO-1"))
        self.switch = self.enterContext(patch("pearnly_erp_portal.masters.company.set_active_company"))
        self.allowed = self.enterContext(patch("pearnly_erp_portal.masters.company.allowed_companies",
                                               return_value=["CO-1", "CO-2"]))
        frappe.session.user = "buyer"
        self.roles["buyer"] |= {"purchase.write"}

    def test_only_the_sender_can_open_or_submit(self):
        frappe.session.user = "someone-else"
        self.roles["someone-else"] = {"purchase.write"}
        with self.assertRaises(frappe.PermissionError):
            intake.open_for_edit("LI-1")
        with self.assertRaises(frappe.PermissionError):
            intake.submit("LI-1", {})

    def test_opening_or_pressing_the_card_counts_as_activity_even_when_it_was_not_saved(self):
        intake.open_for_edit("LI-1")
        self.touched.assert_called_once_with("LI-1")
        self.touched.reset_mock()
        with patch.object(intake, "save_card", side_effect=frappe.ValidationError("missing")), \
                patch.object(handlers.line_cards, "stopped", return_value={"type": "text", "text": "missing"}):
            handlers._save_card("LI-1", "tok")
        self.touched.assert_called_once_with("LI-1")

    def test_a_ticket_whose_image_is_gone_is_still_submitted_without_it(self):
        """放了 180 天没提交、原图已清：照识别结果提交，不带一个空附件（带了就报「找不到文件」）。"""
        with patch.object(intake, "_file_name", return_value=""), \
                patch("pearnly_erp_portal.purchasing.entry.post", return_value={"name": "PD-1"}) as post:
            intake.submit("LI-1", {"attachments": []})
        self.assertEqual(post.call_args.args[0]["attachments"], [])
        self.assertIn("ocr_review", post.call_args.args[0])

    def test_open_prefills_the_native_form_with_choices_and_source_file(self):
        opened = intake.open_for_edit("LI-1")
        form = opened["doc"]
        self.assertEqual((opened["intake"], opened["company"]), ("LI-1", "CO-1"))
        self.assertEqual((form["supplier"], form["supplier_name"], form["is_paid"], form["payment_method"]),
                         ("SUP-1", "Acme Co", 1, "transfer"))
        self.assertEqual((form["doc_no"], form["lines"][0]["item_type"], form["lines"][0]["warehouse"]),
                         ("INV-1", "goods", "WH-1"))
        self.assertEqual(form["attachments"], [{"file": "FILE-1", "file_name": "a.jpg",
                         "file_url": "/private/files/a.jpg", "kind": "bill", "intake": True}])
        self.assertNotIn("company", form)
        self.switch.assert_not_called()

    def test_open_does_not_hand_recognition_check_reasons_to_the_page(self):
        # 用户 2026-10-02：录入侧不出识别后的错误提示；检查代码只留在结果里供重读 / 升级用。
        self.doc = _doc(result=json.dumps({**json.loads(_doc().result), "review": ["computed_total", "date_old"]}))
        opened = intake.open_for_edit("LI-1")
        self.assertNotIn("review", opened)
        self.assertNotIn("review", opened["doc"])
        self.assertNotIn("ocr_review", opened["doc"])  # 识别标记提交时服务端补（11-03），页面只有票面合计

    def test_open_hands_the_card_company_to_the_page_without_changing_the_users_company(self):
        # 线上 6（11-15）：原来打开就把本人网页的当前公司写成卡片那家；现在只把那家交给这一页（`company.page_company`）
        self.active.return_value = "CO-2"
        self.assertEqual(intake.open_for_edit("LI-1")["company"], "CO-1")
        self.switch.assert_not_called()

    def test_a_card_of_a_company_the_sender_can_no_longer_use_is_refused(self):
        self.allowed.return_value = ["CO-2"]
        with self.assertRaises(frappe.PermissionError):
            intake.open_for_edit("LI-1")

    def test_recorded_card_opens_the_record(self):
        self.doc.status, self.doc.purchase = "confirmed", "PD-1"
        opened = intake.open_for_edit("LI-1")
        self.assertEqual((opened["direction"], opened["recorded"], opened["company"]), ("purchase", "PD-1", "CO-1"))

    def test_submit_posts_once_with_the_card_company_and_file_and_no_line_reply(self):
        seen = {}

        def post(payload, *, request_id, finalize, allow_duplicate, pick_party=False):
            seen.update(payload=payload, request_id=request_id, allow_duplicate=allow_duplicate, pick_party=pick_party)
            finalize({"name": "PD-1"})
            return {"name": "PD-1"}

        self.enterContext(patch("pearnly_erp_portal.purchasing.entry.post", side_effect=post))
        result = intake.submit("LI-1", {"company": "CO-9", "doc_no": "INV-9", "lines": [],
                                        "attachments": [{"file": "EXTRA", "kind": "payment_proof"}]})
        self.assertEqual(result, {"name": "PD-1"})
        self.assertEqual((seen["request_id"], seen["allow_duplicate"]), ("line-intake:LI-1", True))
        self.assertFalse(seen["pick_party"])  # 卡片「保存」也走这里：不要求网页式必选（同税号几个档在 LINE 里按记号问）
        self.assertEqual((seen["payload"]["company"], seen["payload"]["source"], seen["payload"]["doc_no"]),
                         ("CO-1", "line", "INV-9"))
        self.assertEqual([row["file"] for row in seen["payload"]["attachments"]], ["FILE-1", "EXTRA"])
        # 识别标记按这张卡的识别结果补上（写账前核对票面合计，`express.contracts.printed_hold`）
        self.assertEqual(json.loads(seen["payload"]["ocr_review"])["codes"], json.loads(self.doc.result).get("review") or [])
        args = frappe.db.set_value.call_args.args
        self.assertEqual((args[1], args[2]["purchase"], args[2]["status"]), ("LI-1", "PD-1", "confirmed"))
        self.assertEqual(self.replies, [])

    def test_submitted_card_is_not_recorded_twice(self):
        self.doc.status, self.doc.purchase = "confirmed", "PD-1"
        post = self.enterContext(patch("pearnly_erp_portal.purchasing.entry.post"))
        self.assertEqual(intake.submit("LI-1", {}), {"name": "PD-1", "duplicate": True})
        post.assert_not_called()


class CardSave(Web):
    """卡片「保存」（用户 11-18）：不进编辑页直接提交，同编辑页的提交；要人定的项 / 提交时的报错不入账，回原因 + 「编辑」。"""

    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.integrations import line_cards

        self.enterContext(patch.object(line_cards, "_", _same))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))
        self.linked = self.enterContext(patch("pearnly_erp_portal.express.push.linked", return_value=False))
        # 出卡前问的同一份写账前置判定（`intake.unanswered`）：默认都答过了
        self.judged, self.judged_fact = [], {}
        self.card = self.enterContext(patch("pearnly_core.write_precheck.api.card",
                                            side_effect=lambda company, doc_ids: precheck_card.merge(
                                                [{"doc_id": doc_ids[0], "items": list(self.judged), **self.judged_fact}])))
        self.preflight = self.enterContext(patch("pearnly_erp_portal.express.api.preflight", return_value={"needed": []}))
        self.seen = {}

        def post(payload, *, request_id, finalize, allow_duplicate, pick_party=False):
            self.seen.update(payload=payload, request_id=request_id)
            finalize({"name": "PD-1"})
            return {"name": "PD-1", "status": "submitted", "system_no": "PE-0001"}

        self.post = self.enterContext(patch("pearnly_erp_portal.purchasing.entry.post", side_effect=post))

    def press(self):
        handlers._postback("U1", "buyer", "a=erp_save&n=LI-1", "tok")
        return self.replies[-1][0]

    def test_save_and_cancel_end_the_callback_read_view_retry_whole_and_commit_before_replying(self):
        # 11-28 B ②：回调开头读过绑定、权限（读视图已建），锁卡片前先提交；撞冲突整笔重来；回 LINE 前已提交
        from pearnly_core.transaction import conflicts

        seen = []
        for act in (None, intake.cancel_card):
            frappe.db.commit.reset_mock()
            calls = []

            def recorded(name, calls=calls):
                calls.append(frappe.db.commit.call_count)
                if len(calls) == 1:
                    raise frappe.QueryDeadlockError("deadlock")
                return {"cancelled": True}

            target = "cancel_card" if act else "save_card"
            with patch.object(intake, target, side_effect=recorded), patch.object(conflicts.time, "sleep"), \
                    patch.object(conflicts, "_drop_messages"), \
                    patch("pearnly_core.line.reply", side_effect=lambda token, messages: seen.append(
                        (target, frappe.db.commit.call_count)) or True):
                handlers._save_card("LI-1", "tok", getattr(intake, target) if act else None)
            self.assertEqual(calls, [1, 1], target)  # 两次都在开头那次提交之后；第一次撞死锁整笔重来
            self.assertEqual(seen[-1], (target, 2))  # 回 LINE 时已提交第二次

    def test_save_posts_the_card_through_the_edit_page_submit(self):
        reply = self.press()
        self.assertEqual(reply, {"type": "text", "text": "Succeeded · PE-0001"})
        self.assertEqual(self.seen["request_id"], "line-intake:LI-1")  # 同编辑页的请求号：两边只入一次
        payload = self.seen["payload"]
        self.assertEqual((payload["company"], payload["source"], payload["supplier"], payload["lines"][0]["warehouse"]),
                         ("CO-1", "line", "SUP-1", "WH-1"))
        self.assertEqual(payload["attachments"][0]["file"], "FILE-1")
        self.preflight.assert_not_called()  # 没接 Express：不判

    def test_save_is_judged_on_the_payload_the_card_was_asked_with(self):
        # 12-22：销售答过客户、保存又让人选——判定用的入参与出卡前不是同一个
        self.linked.return_value = True
        with patch("pearnly_erp_portal.express.operator.intake_payload", return_value={"judged": 1}):
            self.press()
        self.assertEqual(self.preflight.call_args.args, ("Purchase Document", {"judged": 1}))

    def test_a_sales_answer_goes_with_the_card_and_the_edit_page_keeps_what_was_picked_there(self):
        self.doc.direction = "sales"
        self.roles["buyer"] |= {"sales.write"}
        with patch("pearnly_erp_portal.express.push.carry_party_answer") as carry, \
                patch("pearnly_erp_portal.express.push.carry_cost_answers") as costs, \
                patch("pearnly_erp_portal.sales.entry.post", side_effect=self.post.side_effect):
            intake.submit("LI-1", {"lines": []}, pick_party=True)
            carry.assert_not_called()
            costs.assert_called_once_with("LI-1", "ERP Sales Document", "PD-1")
            intake.submit("LI-1", {"lines": []})
        carry.assert_called_once_with("LI-1", "ERP Sales Document", "PD-1")
        self.assertEqual(costs.call_count, 2)

    def test_save_does_not_post_when_express_needs_a_person(self):
        self.linked.return_value = True
        self.preflight.return_value = {"needed": [{"kind": "account", "subject": "x", "label": "Freight", "options": [],
                                                   "current": ""}, {"kind": "party", "subject": "y", "label": "", "options": []}]}
        reply = self.press()
        self.post.assert_not_called()
        self.assertEqual(self.preflight.call_args.args[0], "Purchase Document")
        self.assertEqual(reply["text"], "express.kind.account · Freight\nSupplier")
        self.assertEqual(reply["quickReply"]["items"][0]["action"]["type"], "uri")

    def test_save_does_not_post_while_a_question_is_unanswered(self):
        """判定里还有没定的项（推荐没点过的同样算）就不提交：先在 LINE 里接着问（D-115）；问不了的照旧回原因 + 「编辑」。"""
        self.judged = [{**VAT, "subject": "s"}, {"kind": "location", "subject": "erp-intake:LI-1:warehouse",
                                                  "label": "Warehouse", "options": [{"code": "WH-1", "name": "Main"}]}]
        # LINE 里接着问（D-115，`AskBeforeSave` 那组走真的出题器）；这里问不了（返回 False）时照旧回原因 + 「编辑」
        with patch.object(line_questions, "ask_before_save", return_value=False) as ask:
            reply = self.press()
        self.assertEqual(ask.call_args.args[1:], ("LI-1", "tok"))
        self.post.assert_not_called()
        self.preflight.assert_not_called()
        self.assertEqual(self.card.call_args.args, ("CO-1", ["I:LI-1"]))
        self.assertEqual(sorted(reply["text"].splitlines()), ["Warehouse", "express.kind.vat · Freight"])
        self.assertEqual(reply["quickReply"]["items"][0]["action"]["label"], "Edit")
        self.judged = [{**VAT, "subject": "s", "value": "claim", "source": precheck_card.REMEMBERED}]  # 答过了：照常提交
        self.assertEqual(self.press(), {"type": "text", "text": "Succeeded · PE-0001"})

    def test_save_does_not_post_without_a_fit_inventory_account_group(self):
        """旧卡：判定判出账套里没有合格的存货科目组（只能在 Express 里改）：不入账，回现有原因 + 「编辑」。"""
        self.judged_fact = {"state": "not_writable", "reason": "stock_acc_group_missing"}
        reply = self.press()
        self.post.assert_not_called()
        self.assertEqual(reply["text"], "express.error.STOCK_ACC_GROUP_UNFIT")
        self.assertEqual(reply["quickReply"]["items"][0]["action"]["label"], "Edit")

    def test_save_says_what_is_missing_before_anything_is_asked(self):
        """D-134（12-27 三星）：缺供应商的旧卡点保存，回「费用科目 · …」，没说缺供应商。"""
        self.doc.party = "@doc"
        self.doc.result = json.dumps({"doc_no": "INV-1", "has_vat": 1, "lines": [{"description": "Soap", "qty": 2, "unit_price": 10}]})
        self.judged = [{**VAT, "subject": "s"}]
        with patch.object(intake, "lacking_text", side_effect=",".join), patch.object(line_questions, "ask_before_save") as ask:
            reply = self.press()
        self.post.assert_not_called()
        ask.assert_not_called()
        self.assertEqual(reply["text"], "supplier_missing")
        self.assertEqual(reply["quickReply"]["items"][0]["action"]["label"], "Edit")

    def test_save_reports_the_submit_error_with_edit(self):
        self.post.side_effect = frappe.ValidationError("Choose the warehouse")
        reply = self.press()
        self.assertEqual(reply["text"], "Choose the warehouse")
        self.assertEqual(reply["quickReply"]["items"][0]["action"]["label"], "Edit")
        frappe.db.rollback.assert_called()

    def test_only_the_sender_can_save(self):
        self.roles["someone"] = {"purchase.write", "integration.read"}
        handlers._postback("U2", "someone", "a=erp_save&n=LI-1", "tok")
        self.post.assert_not_called()
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Not permitted"})

    def test_only_the_sender_can_cancel(self):
        """乙（U2）拿到甲（U1）那张卡的【取消】去点：拒绝，单据状态不动、源文件没删；甲自己照样能取消。"""
        self.roles["someone"] = {"purchase.write", "integration.read"}
        removed = self.enterContext(patch.object(frappe, "delete_doc", create=True))
        handlers._postback("U2", "someone", "a=erp_cancel&n=LI-1", "tok")
        self.assertEqual(self.replies[-1], [{"type": "text", "text": "Not permitted"}])
        self.assertEqual(self.doc.status, "ready")
        removed.assert_not_called()
        frappe.db.set_value.assert_not_called()
        frappe.db.get_value.side_effect = lambda doctype, name, fields=None, **kw: name if kw.get("for_update") else None
        handlers._postback("U1", "buyer", "a=erp_cancel&n=LI-1", "tok")
        self.assertEqual(self.replies[-1], [{"type": "text", "text": "Cancelled"}])
        self.assertEqual(removed.call_args.args[:2], ("File", "FILE-1"))
        self.assertEqual(frappe.db.set_value.call_args.args[2]["status"], "cancelled")

    def test_cancel_does_nothing_and_a_later_save_only_says_cancelled(self):
        drop = self.enterContext(patch.object(intake, "_drop"))
        handlers._postback("U1", "buyer", "a=erp_cancel&n=LI-1", "tok")
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Cancelled"})
        self.assertEqual(drop.call_args.args[1], "cancelled")
        self.doc.status = "cancelled"
        self.assertEqual(self.press(), {"type": "text", "text": "Cancelled"})
        handlers._postback("U1", "buyer", "a=erp_cancel&n=LI-1", "tok")
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Cancelled"})
        self.post.assert_not_called()
        self.assertEqual(drop.call_count, 1)

    def test_cancel_after_save_keeps_the_record(self):
        self.doc.status, self.doc.purchase = "confirmed", "PD-1"
        drop = self.enterContext(patch.object(intake, "_drop"))
        handlers._postback("U1", "buyer", "a=erp_cancel&n=LI-1", "tok")
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Succeeded · PD-1"})
        drop.assert_not_called()

    def test_an_unexpected_error_answers_failed_and_posts_nothing(self):
        self.enterContext(patch.object(frappe, "log_error", create=True))
        self.enterContext(patch.object(frappe, "get_traceback", return_value="trace", create=True))
        self.post.side_effect = RuntimeError("boom")
        self.assertEqual(self.press(), {"type": "text", "text": "Failed"})
        frappe.db.rollback.assert_called()

    def test_recognised_percent_rates_are_numbers_when_the_card_is_saved(self):
        # 11-19 真机：识别结果的税率是「7%」字样，卡片「保存」报「值无效」、卡片合计全是「-」
        result = json.loads(self.doc.result)
        result["lines"] = [{**row, "vat_rate": "7%", "wht_rate": "3.00 %"} for row in result.get("lines") or [{}]]
        self.doc.result = json.dumps({**result, "vat_rate": "7 %"})
        self.press()
        line = self.seen["payload"]["lines"][0]
        self.assertEqual((line["vat_rate"], line["wht_rate"]), (7.0, 3.0))
        self.assertEqual(intake._tidy_numbers("purchase", {"lines": [{"vat_rate": "n/a", "wht_rate": 1}]})["lines"], [{"wht_rate": 1.0}])

    def express_row(self, state, reason="", docnum="", needed=None):
        """接了 Express：提交出来的单此刻的账本栏（`line_cards.result` 读的那几栏）。"""
        row = frappe._dict(name="PD-1", system_no="PE-0001", ledger_state=state, ledger_reason=reason, ledger_docnum=docnum,
                           ledger_needed=json.dumps(needed) if needed is not None else None)
        other = getattr(self, "_other_values", None) or frappe.db.get_value.side_effect
        self._other_values = other
        frappe.db.get_value.side_effect = lambda doctype, name, fields=None, **kw: (
            row if doctype == "Purchase Document" and isinstance(fields, list) else other(doctype, name, fields, **kw))

    def test_a_linked_company_waits_for_the_write_receipt(self):
        """用户 11-22：接了 Express 的公司提交后还在排写账：先三个点、不先回「已入账」；回执到了回「成功 · Express 单号」，
        没写成回「失败 · 原因」+【编辑】；等不到回「录入中」+【查看结果】。"""
        from pearnly_core.line_ui import receipt as line_receipt
        from pearnly_erp_portal.express import pending
        from pearnly_erp_portal.integrations import line_cards

        self.linked.return_value = True
        self.express_row("queued")
        start = self.enterContext(patch.object(line_receipt, "start", return_value=True))
        settle = self.enterContext(patch.object(line_receipt, "settle"))
        before = len(self.replies)
        handlers._postback("U1", "buyer", "a=erp_save&n=LI-1", "tok")
        self.assertEqual(len(self.replies), before)
        key, _user, token, fallback = start.call_args.args
        self.assertEqual((key, token), ("erp:doc:Purchase Document:PD-1", "tok"))
        # 同一张单：等结果的键 = 回执叫醒的键（`express.pending.line_key`），接着回的短任务也带上这个名字
        self.assertEqual(key, pending.line_key("Purchase Document", "PD-1"))
        self.assertEqual(start.call_args.kwargs["args"], {"intake": "LI-1", "name": "PD-1"})
        self.assertEqual(fallback[0]["text"], "Entering")
        self.assertEqual(fallback[0]["quickReply"]["items"][0]["action"]["data"], "a=erp_result&n=LI-1")
        settle.assert_not_called()
        resume = lambda: line_cards.resume("LI-1", "PD-1")  # noqa: E731  回执叫醒的短任务（`line_receipt.resume` 按 args 调）
        self.assertIsNone(resume())  # 还在排：接着等
        self.express_row("held", "express.masters_reading")
        self.assertIsNone(resume())  # 主档在读、会自己好：还算在录入，接着等
        # 排队中而能写的电脑都关着 / 没连 CC（交进队列时就记下，`push.idle_note`）：同样当场回原因（12-03 真机）
        for reason, why in (("express.cc_desktop_offline", "express.reason.offline"),
                            ("express.cc_desktop_not_connected", "No computer connected")):
            self.express_row("queued", reason)
            told, = resume()
            self.assertEqual(told["text"], "Entering\n" + why, reason)
        # 12-03 B 下半截（有意的行为变化）：停在要人处理的等待上（没有能写的电脑 / 电脑没开 / 要更新 / 读失败）当场回
        # 「录入中 · 原因」+【查看结果】，不干等 55 秒；状态词不变（每分钟自己再试）
        for reason, why in (("express.no_writer", "express.reason.noWriter"), ("express.masters_offline", "express.reason.offline"),
                            ("express.masters_update_needed", "CC Desktop needs an update"),
                            ("express.masters_failed", "company.syncExpress.failed"),
                            # 等选过的那本账套回来（D-213）：LINE 里没处可选，不写「选择账套」（用户 12-28 同意）
                            ("choice_needed:account_set:away", "Waiting for the account set to connect")):
            self.express_row("held", reason)
            told, = resume()
            self.assertEqual(told["text"], "Entering\n" + why, reason)
            self.assertEqual(told["quickReply"]["items"][0]["action"]["data"], "a=erp_result&n=LI-1")
        self.express_row("written", docnum="HP6911-0001")
        self.assertEqual(resume(), [{"type": "text", "text": "Succeeded · HP6911-0001"}])
        self.express_row("mismatch", docnum="HP6911-0001")
        self.assertEqual(resume()[0]["text"], "Failed · express.reason.mismatch")
        self.express_row("failed", "[WRITE_FAILED] no account")
        failed = resume()[0]
        self.assertTrue(failed["text"].startswith("Failed · "), failed["text"])
        self.assertEqual(failed["quickReply"]["items"][0]["action"]["label"], "Edit")
        # 12-02 真机：停在「要人选」的单原因写「待选择」+ 要选的项（题目 + 项名），不只「待处理」；按钮仍是【编辑】
        self.express_row("held", "choice_needed:item", needed=[
            {"kind": "item", "subject": "sales|0000000000000|a", "label": "น้ำแข็งหลอด"},
            {"kind": "item", "subject": "sales|0000000000000|b", "label": "ของใหม่ 1202C"},
            {"kind": "stock_group", "subject": "book", "label": "9.นิว ลิงค์"}])
        words = {"guide.reason.held": "Needs a choice", "guide.q.item": "Product", "guide.q.stock_group": "Stock account group"}
        with patch.object(line_cards, "_", side_effect=lambda text, *a, **k: words.get(text, text)):
            held = resume()[0]
        self.assertEqual(held["text"], "Failed · Needs a choice · Product น้ำแข็งหลอด, ของใหม่ 1202C · Stock account group 9.นิว ลิงค์")
        self.assertEqual(held["quickReply"]["items"][0]["action"]["label"], "Edit")
        self.express_row("held", "choice_needed:item", needed=[])
        self.assertEqual(resume()[0]["text"], "Failed · Pending")  # 读不到要选的项：照旧

    def test_after_the_fallback_only_an_unwritten_result_is_pushed(self):
        """12-03 NLT #6：回了兜底「录入中」之后才有结论：没写成的推送一次（`line_receipt.resume_owed` 调 `owed`），写成的不推。"""
        from pearnly_core.line_ui import receipt as line_receipt
        from pearnly_erp_portal.integrations import line_cards

        self.linked.return_value = True
        self.express_row("queued")
        start = self.enterContext(patch.object(line_receipt, "start", return_value=True))
        handlers._postback("U1", "buyer", "a=erp_save&n=LI-1", "tok")
        self.assertEqual(start.call_args.kwargs["owed"], "pearnly_erp_portal.integrations.line_cards.owed")
        owed = lambda: line_cards.owed("LI-1", "PD-1")  # noqa: E731
        self.assertIsNone(owed())  # 还在排
        self.express_row("held", "express.no_writer")
        self.assertIsNone(owed())  # 每分钟自己再试：还算在录入
        self.express_row("written", docnum="HP6911-0001")
        self.assertEqual(list(owed()), ["hold"])  # 写成：不推，进本人的待取箱（12-18）
        self.express_row("failed", "[WRITE_FAILED] 写入失败：索引重建超时")
        pushed = owed()
        self.assertEqual(len(pushed), 1)
        self.assertTrue(pushed[0]["text"].startswith("Failed · "), pushed[0]["text"])
        self.assertNotIn("索引", pushed[0]["text"])  # 不露 CC 的原文（#7）

    def test_view_result_answers_the_sender_with_the_current_state(self):
        self.doc.status, self.doc.purchase = "confirmed", "PD-1"
        self.express_row("queued")
        handlers._postback("U1", "buyer", "a=erp_result&n=LI-1", "tok")
        self.assertEqual(self.replies[-1][0]["text"], "Entering")
        self.express_row("written", docnum="HP6911-0002")
        handlers._postback("U1", "buyer", "a=erp_result&n=LI-1", "tok2")
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Succeeded · HP6911-0002"})
        self.roles["someone"] = {"purchase.write", "integration.read"}
        handlers._postback("U2", "someone", "a=erp_result&n=LI-1", "tok3")
        self.assertEqual(self.replies[-1][0], {"type": "text", "text": "Not permitted"})

    def test_a_saved_card_is_not_recorded_twice(self):
        self.doc.status, self.doc.purchase = "confirmed", "PD-1"
        frappe.db.get_value.side_effect = lambda doctype, name, fields=None, **kw: (
            "PE2569-000020" if (doctype, fields) == ("Purchase Document", "system_no") else None)
        # 再点回的是同一个系统号（11-19 真机：原来第二次显示内部名）
        self.assertEqual(self.press(), {"type": "text", "text": "Succeeded · PE2569-000020"})
        self.post.assert_not_called()


class CardShape(Base):
    def card(self, doc, result, totals):
        from pearnly_erp_portal.integrations import line_cards

        masters = {"ERP Company": {"company_name": "Sister Makeup Co., Ltd.", "tax_id": "0105567178203"},
                   "ERP Supplier": {"supplier_name": "NBC", "tax_id": "0105555167627", "branch_type": "head"}}

        def get_value(doctype, name=None, fields=None, as_dict=False):
            row = masters.get(doctype, {})
            return row if as_dict else (row.get(fields) if isinstance(fields, str) else "Main")

        self.enterContext(patch.object(frappe, "db", Mock(**{"get_value.side_effect": get_value}), create=True))
        self.enterContext(patch.object(line_cards, "_", _same))
        self.enterContext(patch("frappe.utils.get_url", return_value="https://testerp.pearnly.com"))
        return line_cards.preview(doc, result, totals)

    def test_the_card_says_what_will_be_written(self):
        """12-24：付款方式、税额写真正要写进账本的，另列供应商编号、科目；行上带对到的物料。判定没出写账件的照旧。"""
        from pearnly_erp_portal.integrations import line_cards

        doc = _doc()
        result = json.loads(doc.result)
        totals = {"grand_total": "107.00", "vat_amount": "7.00"}
        plain = self.rows(self.card(doc, result, totals))
        self.assertEqual((plain["VAT"], "guide.q.supplier" in plain), ("7.00", False))
        names = [row.get("description") for row in result["lines"]]
        effect = {"payment": "credit", "party": {"code": "S1", "name": "NBC"}, "vat_expensed": "7.00", "account": {"code": "5301", "name": "Fuel"},
                  "department": {"code": "D1"}, "lines": [{"name": name, "item": {"code": f"P{at}"}} for at, name in enumerate(names)]}
        card = line_cards.preview(doc, result, totals, effect=effect)
        shown = self.rows(card)
        self.assertEqual((shown["VAT"], shown["Subtotal"], shown["Payment method"]), ("0.00", "107.00", "guide.option.payment.credit"))
        self.assertEqual((shown["guide.q.supplier"], shown["guide.q.account"], shown["guide.effect.vat_expensed"]), ("S1 · NBC", "5301 · Fuel", "7.00"))
        self.assertNotIn("guide.q.department", shown)
        self.assertIn(" · P0", json.dumps(card, ensure_ascii=False))

    def test_the_card_keeps_the_printed_tax_id_of_a_chosen_party_without_one(self):
        """12-27 三星：选了没有税号的客户 / 供应商，票面税号在卡上变成「-」。档上有的用档上的。"""
        from pearnly_erp_portal.integrations import line_cards

        for direction, printed_key, name in (("sales", "buyer_tax_id", "customer_name"), ("purchase", "supplier_tax_id", "supplier_name")):
            doc = _doc(direction=direction, party="REC-1", result=json.dumps({printed_key: "0105561000054"}))
            for tax, wanted in (("", "0105561000054"), ("0105561116001", "0105561116001")):
                with patch.object(frappe, "db", Mock(**{"get_value.return_value": {name: "ก", "tax_id": tax}}), create=True):
                    self.assertEqual(line_cards._chosen_party(doc)["tax_id"], wanted, (direction, tax))
        doc = _doc(direction="sales", party="REC-1", result=json.dumps({"buyer_tax_id": "0105561000055"}))  # 校验位不对：账上不带，卡上也不写
        with patch.object(frappe, "db", Mock(**{"get_value.return_value": {"customer_name": "ก", "tax_id": ""}}), create=True):
            self.assertEqual(line_cards._chosen_party(doc)["tax_id"], "")

    def test_a_card_that_cannot_be_written_has_no_save(self):
        from pearnly_erp_portal.integrations import line_cards

        doc = _doc()
        result = json.loads(doc.result)
        self.card(doc, result, {})
        bare = line_cards.preview(doc, result, {}, stop="why it cannot be entered")
        self.assertEqual(bare["contents"]["body"]["contents"][-1]["text"], "why it cannot be entered")
        self.assertEqual([button["action"]["label"] for button in bare["contents"]["footer"]["contents"]], ["Edit", "Cancel"])

    @staticmethod
    def rows(card):
        # 顶层的横排行就是「左标签 · 右值」那些字段行；明细在底下那个框里。
        return {row["contents"][0]["text"]: row["contents"][1]["text"]
                for row in card["contents"]["body"]["contents"] if row.get("layout") == "horizontal"}

    def test_card_follows_the_old_layout_and_has_only_an_edit_link(self):
        # 11-06 按行选物料与库存：整张一行「物料类型」去掉，有入库行时列单头仓，每行标入库 / 新建 · 入库
        doc = _doc(line_choices=json.dumps({"warehouse": "WH-1", "lines": [
            {"item_type": "goods", "product": "P" if i % 2 else None} for i in range(12)]}))
        result = {**json.loads(doc.result), "doc_kind": "purchase_invoice",
                  "lines": [{"description": f"Item {i}", "qty": 1, "unit_price": 10} for i in range(12)]}
        card = self.card(doc, result, {"grand_total": "107.00", "vat_amount": "7.00", "discount_total": "0",
                                       "lines": [{"line_total": "10.00", "discount": "0"}] * 12})
        header = card["contents"]["header"]["contents"]
        self.assertEqual((header[0]["text"], card["contents"]["header"]["backgroundColor"]),
                         ("Review document · Buy", "#16873E"))
        rows = self.rows(card)
        labels = [label for label in rows]
        self.assertEqual(labels[:4], ["Company", "Transaction type", "Documents", "Warehouse"])
        self.assertEqual(rows["Warehouse"], "WH-1")  # 替身里仓库没有名称：显示编号
        # 采购只列卖方；金额与付款在明细下面（用户 2026-09-26）。
        self.assertEqual(labels[4:], ["Document no.", "Date", "Document type", "Seller", "Seller tax ID",
                         "Seller branch", "Seller address", "Notes",
                         "Subtotal", "Discount", "VAT", "WHT amount", "Document total", "Currency", "Payment method"])
        body = card["contents"]["body"]["contents"]
        items_at = next(i for i, row in enumerate(body) if row.get("layout") == "vertical" and "contents" in row
                        and any("Items" in str(part.get("text", "")) for part in row["contents"]))
        subtotal_at = next(i for i, row in enumerate(body) if row.get("layout") == "horizontal"
                           and row["contents"][0]["text"] == "Subtotal")
        self.assertLess(items_at, subtotal_at)
        self.assertEqual((rows["Date"], rows["Seller"], rows["Subtotal"], rows["Document total"]),
                         ("25/09/2569", "NBC", "100.00", "107.00"))
        text = json.dumps(card, ensure_ascii=False)
        for i in range(12):  # 商品名称全部显示（用户 2026-09-26）
            self.assertIn(f"{i + 1}. Item {i}", text)
        self.assertIn("1 × 10.00 · erp.line.tag.newIn", text)
        self.assertIn("1 × 10.00 · trade.groupIn", text)
        old = self.card(_doc(), result, {})  # 改版前识别的票没有每行选择：不列仓库、不标
        self.assertNotIn("Warehouse", self.rows(old))
        self.assertNotIn("trade.groupIn", json.dumps(old))
        footer = card["contents"]["footer"]["contents"]
        self.assertEqual(len(footer), 3)  # 三个实底：保存（业务色）/ 编辑（灰）/ 取消（灰）（用户 11-18、11-19）
        self.assertEqual(footer[0]["action"], {"type": "postback", "label": "Save", "displayText": "Save",
                                               "data": "a=erp_save&n=LI-1"})
        self.assertEqual((footer[0]["style"], footer[0]["color"], footer[1]["style"]), ("primary", "#16873E", "secondary"))
        self.assertEqual((footer[2]["style"], footer[2]["action"]["data"]), ("secondary", "a=erp_cancel&n=LI-1"))
        self.assertEqual(footer[1]["action"], {"type": "uri", "label": "Edit",
                         "uri": "https://testerp.pearnly.com/api/method/pearnly_core.account.line_login.enter?to=%2Fdesk%2Fpearnly-purchase%2Fline%2FLI-1"})

    def test_card_shows_no_recognition_check_box(self):
        # 用户 2026-10-02：识别没过检查也不在卡上画红框写原因，卡片照常从「公司」开始。
        doc = _doc()
        result = {**json.loads(doc.result), "review": ["computed_total", "tax_id_checksum", "date_old"]}
        card = self.card(doc, result, {"grand_total": "107.00", "vat_amount": "7.00"})
        text = json.dumps(card, ensure_ascii=False)
        self.assertNotIn("Please check this document before submitting", text)
        self.assertNotIn("#D93025", text)
        for reason in ("The items do not add up to the printed total", "A tax ID failed its check digit",
                       "The document date is more than 5 years old"):
            self.assertNotIn(reason, text)
        first = card["contents"]["body"]["contents"][0]
        self.assertEqual(first["contents"][0]["text"], "Company")

    def test_long_documents_stay_within_the_line_bubble_limit(self):
        doc = _doc()
        name = "เอสเอ็มเอ็กซ์อาร์ ดิวอี้สกินคุชชั่น 01พิงค์ไอวอรี่ 12 กรัม"
        lines = [{"description": name, "qty": 48, "unit": "ชิ้น", "unit_price": 589, "discount": 5654.4}] * 60
        card = self.card(doc, {"lines": lines}, {"grand_total": "1", "vat_amount": "0",
                                                  "lines": [{"line_total": "22617.60", "discount": "5654.40"}] * 60})
        text = json.dumps(card, ensure_ascii=False)
        self.assertLessEqual(len(text.encode()), 28 * 1024)
        self.assertIn("more items", text)

    def test_card_names_an_abbreviated_tax_invoice(self):
        card = self.card(_doc(), {"doc_kind": "purchase_invoice", "document_type": "simplified_tax_invoice",
                                  "lines": []}, {})
        self.assertEqual(self.rows(card)["Document type"], "Abbreviated Tax Invoice")

    def test_sales_card_shows_our_company_as_seller_and_the_fallback_buyer(self):
        doc = _doc(direction="sales", party="@any")
        card = self.card(doc, {"doc_date": "2026-05-27", "lines": []}, {})
        rows = self.rows(card)
        self.assertEqual((rows["Transaction type"], rows["Buyer"], rows["Payment method"]), ("Sell", "Walk-in customer", "Transfer"))
        self.assertNotIn("Seller", rows)  # 销售不列卖方（就是我方公司）
        self.assertEqual(card["contents"]["header"]["backgroundColor"], "#B11B50")
        self.assertIn("No items were read", json.dumps(card))

    def test_old_card_postbacks_are_not_handled(self):
        with patch("pearnly_core.line_binding.user_of", return_value="buyer"):
            self.assertFalse(handlers.handle({"type": "postback", "source": {"userId": "U1"},
                                              "postback": {"data": "a=card&op=confirm&i=LI-1&n=n1"}}))



class ProfileBinding(Base):
    """录制问题 #8：租户没配 LINE 渠道时，个人资料页的 LINE 块只说一句，不去发码（发码会弹错误框）。"""

    def test_status_says_whether_the_channel_is_configured(self):
        from pearnly_erp_portal.integrations import binding

        self.roles["buyer"] = {"integration.read"}
        with patch.object(frappe, "session", SimpleNamespace(user="buyer")):
            for configured in (False, True):
                with patch("pearnly_core.line.is_configured", return_value=configured):
                    self.assertEqual(binding.status(), {"bound": False, "channel": configured,
                                                        "display_name": None, "bound_at": None})


if __name__ == "__main__":
    unittest.main(verbosity=2)
