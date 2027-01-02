"""Cowork LINE 出卡前把题问完（`line.ask`，用户 11-19「所有问题问完 … 然后保存编辑或者取消，一气呵成」；评估
docs/work/2026-11-19-line-ask-all-before-card-评估.md 第 1、3、4、7、10 节）。

真跑编排（`line.ask`）、按行追问（`line.items`）与共用出题器（`pearnly_core.write_precheck.line_ask`）；判定换成替身（同
tests/test_write_precheck_line_ask.py：``contracts.merge`` 合卡、记住的答案下次变成已定），卡片、作废、LINE 发送换成记录。

- 「仅识别」、没有题的票直接出卡；有题的问完才出卡，卡在最后、带答过的结果；不再「卡片 + 追问一起发」；
- 账套、存货科目组、Express 对应项（对方档打字搜）都在 LINE 问完才出卡；推荐项排第一，但没点不往下走；
- 先问按行追问（新物料 / 仓），再问判定剩下的；答完一律出卡（不回「已保存」）；
- 提问里取消 = 卡片「取消」（`line.save.drop`），回「已取消」、接着问下一张；
- 答题中来新票排在后面，答案只记给当前这一张；会话过期不出卡；判定出错照出卡；
- 归不上公司主档的票（主会话 11-19：不能有 LINE 问不了）：先问写进哪本账套、再问剩下的、最后出卡；一本可写的账套都没有只回一句事实、
  不出带「保存」的卡。
"""
import contextlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "apps" / "pearnly_cowork"))
sys.path.insert(0, str(root / "apps" / "pearnly_core"))

from pearnly_core.write_precheck import contracts as c  # noqa: E402
from pearnly_core.line_ui import more as line_more  # noqa: E402
from pearnly_core.write_precheck import line_ask  # noqa: E402
from pearnly_cowork.line import ask, cards, flow, handlers, items, save  # noqa: E402

TEXTS = {"guide.q.account_set": "Account set", "guide.q.payment": "Payment", "guide.q.party": "Counterparty", "guide.q.supplier": "Supplier Code", "guide.q.customer": "Customer Code", "guide.q.current_book": "Account set",
         "guide.option.payment.cash": "Cash", "guide.option.payment.credit": "Credit",
         "express.item.negallow.yes": "Yes", "express.item.negallow.no": "No"}
BOOK = {"kind": "current_book", "subject": "K1|K2", "label": "",
        "options": [{"code": "K1", "name": "69EXP · TEST"}, {"code": "K2", "name": "69EXP · TEST2"}]}
GROUP = {"kind": "stock_group", "subject": "s:\\69exp\\test", "label": "Inventory account group",
         "options": [{"code": "1", "name": "1 · 1141 · สินค้า"}, {"code": "2", "name": "2 · 1142 · วัตถุดิบ"}]}
PARTY = {"kind": "party", "subject": "purchase|0105550000001", "label": "ABC", "search": "parties",
         "value": "__new__", "value_label": "New", "source": c.RULE}
PAY = {"kind": "payment", "subject": "purchase|0105550000001", "label": "ABC", "value": "credit", "source": c.RULE,
       "options": [{"code": "cash"}, {"code": "credit"}]}

PAY_OPEN = {key: value for key, value in PAY.items() if key not in ("value", "source")}


class Backend:
    """替身判定（出题器的 backend）：每张票的项按 ``docs`` 给；记住的答案下次取卡时是已定。"""

    def __init__(self, docs):
        self.docs, self.memory, self.records, self.serial = docs, {}, [], 0
        self.waits = {}  # 等电脑读科目表的票：原因句与等待状态码
        self.parties = [{"code": "S001", "name": "ABC Co"}, {"code": "S002", "name": "ABD Co"}]

    def card(self, company, doc_ids):
        merged = []
        for doc_id in doc_ids:
            if doc_id in self.waits:
                reason, wait = self.waits[doc_id]
                merged.append({"doc_id": doc_id, "state": c.WAITING, "reason": reason, "wait": wait})
                continue
            rows = []
            for raw in self.docs.get(doc_id) or ():
                found = self.memory.get((raw["kind"], raw["subject"]))
                rows.append({**raw, "value": found, "source": c.REMEMBERED} if found else dict(raw))
            merged.append({"doc_id": doc_id, "items": rows})
        return c.merge(merged)

    def record(self, company, doc_ids, answers):
        self.records.append((company, list(doc_ids), list(answers)))
        expanded, errors = c.expand(self.card(company, doc_ids), answers)
        if errors:
            return {"errors": errors}
        for rows in expanded.values():
            for row in rows:
                self.memory[(row["kind"], row["subject"])] = row["value"]
        return self.card(company, doc_ids)

    def search(self, company, doc_id, kind, txt, start, page_length):
        rows = [row for row in self.parties if txt.lower() in (row["code"] + row["name"]).lower()]
        return {"options": rows[start:start + page_length], "more": False}

    def allowed(self, user, company):
        return True

    def user(self):
        return "a@x"

    def text(self, key):
        return TEXTS.get(key, key)

    def token(self):
        self.serial += 1
        return f"t{self.serial}"


class LineAskTest(unittest.TestCase):
    def setUp(self):
        self.store, self.sent, self.dropped, self.saved, self.tokens = {}, [], [], [], []
        self.backend = Backend({})
        self.rows = {}  # 按行追问：每张票推送侧给的行
        self.company = "CO-1"
        self.refused = set()  # 一本可写的账套都没有的票
        self.held = set()  # 题问完写不进又没得选的票（账套里一个合格的存货科目组都没有）
        self.stopped = set()  # 票面推之前一定会停的票（借项单……，12-22）：一开始就知道
        store = self.store
        self.kept, self.settled = {}, set()  # 没出卡的名单（`line_ui.waiting`，12-22）；已在网页处理掉的票

        def command(name, key, *args):
            if name == "SET":
                self.kept[key] = args[0]
            return self.kept.get(key) if name == "GET" else self.kept.pop(key, None) if name == "DEL" else None

        def set_session(user, state, payload, ttl_minutes=None):
            store[user] = {"state": state, "payload": json.loads(json.dumps(payload))}

        side = mock.Mock(rows=lambda history: self.rows.get(history, []), title=lambda history: "ABC · " + history,
                         save=lambda history, answers: self.saved.append((history, answers)), search=lambda *a: [])
        redis = mock.Mock(make_key=lambda key: key, execute_command=command)
        self.taken = {}  # 停在「被人撤回了」的票 → 撤掉的推送记录
        patches = [
            mock.patch.object(save, "taken_back", side_effect=lambda name: self.taken.get(name, "")),
            mock.patch("pearnly_core.line_ui.outbox._store", return_value=redis),
            mock.patch("pearnly_core.line_ui.waiting._bound", return_value="a@x"),
            mock.patch("pearnly_core.line_ui.outbox._acting", return_value="a@x"),
            mock.patch.object(ask, "_open", side_effect=lambda rows: [row for row in rows if row["name"] not in self.settled]),
            mock.patch.object(flow.line_session, "serialized", lambda user, **kwargs: contextlib.nullcontext()),
            mock.patch.object(flow.line_session, "get_session", side_effect=lambda user: store.get(user)),
            mock.patch.object(flow.line_session, "set_session", side_effect=set_session),
            mock.patch.object(ask, "_", side_effect=lambda text, *a, **k: text),
            mock.patch.object(ask.question, "_", side_effect=lambda text, *a, **k: text),
            mock.patch.object(items, "_", side_effect=lambda text, *a, **k: TEXTS.get(text, text)),
            mock.patch.object(line_more, "_", side_effect=lambda text, *a, **k: text),
            mock.patch.object(items, "_side", side_effect=lambda name: getattr(side, name)),
            mock.patch.object(line_ask, "_default", return_value=self.backend),
            mock.patch("pearnly_cowork.assistant.precheck_source.line_ticket",
                       side_effect=lambda name, finished=False: {
                           "company": self.company, "heading": "ABC · " + name,
                           **({"refused": "cowork.company.not_in_catalog"} if name in self.refused else {}),
                           **({"hold": "intake.error.STOCK_ACC_GROUP_UNFIT"} if finished and name in self.held else {}),
                           **({"hold": "intake.error.debit_note", "company": ""} if name in self.stopped else {})}),
            mock.patch.object(cards, "previews", side_effect=lambda records, pending, answered=None, held=None: [
                {"type": "flex", "card": name, "answered": list((answered or {}).get(name) or ()),
                 **({"stop": held[name]} if name in (held or {}) else {})} for name in records]),
            mock.patch.object(save, "drop", side_effect=self.dropped.append),
            mock.patch.object(ask.line, "reply_or_push",
                              side_effect=lambda to, messages, token="": self.sent.append(messages) or self.tokens.append(token)),
            # 出卡前提问与出卡一律用回复令牌（12-18：一次放不下的翻页，不推送）
            mock.patch.object(ask.line, "push", side_effect=AssertionError("no paid push")),
        ]
        self.status = {}  # 票 → 推送状态（在网页上推出去的）
        patches.append(mock.patch.object(ask.frappe, "db", mock.Mock(
            get_value=lambda doctype, name, field, **kwargs: self.status.get(name, "")), create=True))
        patches.append(mock.patch.object(save, "_outcome", side_effect=lambda name: {
            "success": {"type": "text", "text": "Succeeded · RR1"}}.get(self.status.get(name))))
        patches.append(mock.patch.object(save, "_entering", side_effect=lambda name, why="": {
            "type": "text", "text": "Entering", "quickReply": {"items": [{"action": {"label": "View result", "data": "a=cowork_result&n=" + name}}]}}))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    # ── 帮手 ──

    def arrive(self, *records, push=True):
        messages = ask.arrive("U1", list(records), {"direction": "purchase", "target": "Express", "mode": "", "push": push})
        ask.send("U1", messages, "tok")
        return messages

    def last(self):
        return self.sent[-1][-1]

    def labels(self, message=None):
        return [row["action"]["label"] for row in (message or self.last())["quickReply"]["items"]]

    def tap(self, label, message=None):
        rows = (message or self.last())["quickReply"]["items"]
        ask.step("U1", next(row["action"]["data"] for row in rows if row["action"]["label"] == label), "tok")

    def type(self, words):
        return ask.text("U1", words, "tok")

    def payload(self):
        return (self.store.get("U1") or {}).get("payload") or {}

    def cards_sent(self):
        return [message for batch in self.sent for message in batch if message.get("type") == "flex"]

    # ── 出卡的时机 ──

    def test_a_document_still_reading_its_chart_asks_after_the_read_instead_of_a_bare_card(self):
        """12-03 E11-B：科目表还在读（会自己好）：不直接出卡，先说那句原因、挂在这条连接读完上；读完接着问剩下的题再出卡。
        每张只等一次。要人处理的等待（电脑离线）照旧出卡。"""
        from pearnly_core.line_ui import receipt as line_receipt

        watched = []
        self.enterContext(mock.patch.object(ask, "_connection", return_value="EXP1"))
        self.enterContext(mock.patch.object(line_receipt, "watch",
                                            side_effect=lambda key, to, **kw: watched.append((key, to, kw)) or True))
        self.enterContext(mock.patch.object(line_receipt, "forget", return_value=True))
        self.backend.waits = {"H1": ("Reading the chart of accounts", c.WAIT_READING)}
        messages = self.arrive("H1")
        # 等读取那句带【继续】（12-18：读完不推送，点了接着问）
        self.assertEqual([m["text"] for m in messages], ["Reading the chart of accounts"])
        self.assertEqual(self.labels(messages[-1]), ["Continue"])
        (key, to, kw), = watched
        self.assertEqual((to, kw["topics"], kw["args"]), ("U1", ["cowork:refresh:EXP1", "cowork:mrerp-masters:EXP1"], {"line_user_id": "U1", "name": "H1"}))
        self.tap("Continue", messages[-1])                     # 还没读完就点：再说一次那句 +【继续】
        self.assertEqual((self.last()["text"], self.labels()), ("Reading the chart of accounts", ["Continue"]))
        # 读完：这张还有一题；不推、不发，点【继续】才接着问
        self.backend.waits = {}
        self.backend.docs = {"H1": [PAY]}
        sent = len(self.sent)
        ask.read_done(**kw["args"])
        self.assertEqual(len(self.sent), sent)
        self.tap("Continue")
        self.assertEqual(self.last()["text"].splitlines()[:2], ["ABC · H1", "Payment"])
        self.assertEqual(self.cards_sent(), [])
        # 电脑离线（要人处理）不挂：直接出卡
        self.backend.waits = {"H2": ("Computer offline", c.WAIT_OFFLINE)}
        self.store.clear()
        self.kept.clear()
        self.assertEqual([m.get("card") for m in self.arrive("H2")], ["H2"])
        self.assertEqual(len(watched), 1)

    def test_recognize_only_cards_go_straight_out_without_a_session(self):
        self.backend.docs = {"H1": [BOOK]}
        messages = self.arrive("H1", "H2", push=False)
        self.assertEqual([m["card"] for m in messages], ["H1", "H2"])
        self.assertEqual(self.store, {})
        self.assertEqual(self.backend.records, [])

    def test_a_document_without_questions_gets_its_card_straight_away(self):
        messages = self.arrive("H1")
        self.assertEqual(messages, [{"type": "flex", "card": "H1", "answered": []}])
        self.assertIsNone(self.payload()["tickets"]["current"])

    def test_questions_come_first_and_the_card_last_with_the_answers(self):
        self.backend.docs = {"H1": [PAY]}
        messages = self.arrive("H1")
        self.assertEqual(len(messages), 1)  # 只有题，卡还没出（不再「卡片 + 追问一起发」）
        self.assertEqual(messages[0]["text"].splitlines(), ["ABC · H1", "Payment", "ABC"])
        self.assertEqual(self.labels(), ["Credit", "Cash", "Cancel"])  # 推荐项排第一
        self.tap("Cash")
        self.assertEqual(self.sent[-1], [{"type": "flex", "card": "H1",
                                          "answered": [{"label": "Payment · ABC", "value": "Cash"}]}])
        self.assertEqual(self.backend.records[-1], (self.company, ["H1"], [{"key": c.item_key("payment", PAY["subject"]),
                                                                         "value": "cash"}]))

    def test_account_set_stock_group_and_counterparty_are_asked_in_line_before_the_card(self):
        self.backend.docs = {"H1": [BOOK, GROUP, PARTY]}
        self.arrive("H1")
        self.assertIn("Account set", self.last()["text"])
        self.assertEqual(self.labels(), ["69EXP · TEST", "69EXP · TEST2", "Cancel"])  # 「做不做」类不预选
        self.tap("69EXP · TEST2")
        self.assertEqual(self.labels(), ["New", "Cancel"])  # 对方档：预选（新建）作第一个按钮，可打字找
        self.assertTrue(self.type("abd"))
        self.assertIn("1. S002 ABD Co", self.last()["text"])
        self.tap("1")
        self.assertIn("Inventory account group", self.last()["text"])
        self.assertEqual(self.labels(), ["1 · 1141 · สินค้า", "2 · 1142 · วัตถุดิบ", "Cancel"])
        self.assertEqual(self.cards_sent(), [])
        self.tap("2 · 1142 · วัตถุดิบ")
        card = self.cards_sent()
        self.assertEqual(len(card), 1)
        self.assertEqual(card[0]["answered"], [{"label": "Account set", "value": "69EXP · TEST2"},
                                               {"label": "Supplier Code · ABC", "value": "S002 ABD Co"},
                                               {"label": "Inventory account group", "value": "2 · 1142 · วัตถุดิบ"}])
        self.assertEqual([row[2][0]["value"] for row in self.backend.records], ["K2", "S002", "2"])

    def test_a_recommendation_that_was_not_tapped_does_not_move_on(self):
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        self.assertTrue(self.type("whatever"))  # 打别的字：回没找到、重问这一题
        self.assertEqual(self.sent[-1][0]["text"], "No match for “whatever”")
        question = self.last()
        ask.step("U1", "a=precheck&b=old&n=1&q=x&k=0", "tok")  # 旧按钮：无效，后面重带当前这道题
        self.assertEqual(self.sent[-1], [{"type": "text", "text": "This option is no longer current"}, question])
        self.assertEqual((self.backend.records, self.cards_sent()), ([], []))
        self.tap("Credit", question)  # 点了推荐项才算
        self.assertEqual(len(self.cards_sent()), 1)

    # ── 取消、排队、过期、出错 ──

    def test_cancel_drops_the_document_like_the_card_cancel_and_moves_to_the_next(self):
        self.backend.docs = {"H1": [PAY], "H2": [{**PAY, "subject": "purchase|2"}]}
        self.arrive("H1")
        question = self.last()
        self.assertEqual(question["text"].splitlines()[0], "ABC · H1")
        queued, = self.arrive("H2")  # 正在问 H1：H2 排在后面，只回「排队中」，H1 那道题的按钮挂在这句上
        self.assertEqual((queued["text"], queued["quickReply"]), ("line.queue.waiting", question["quickReply"]))
        self.tap("Cancel")
        self.assertEqual(self.dropped, ["H1"])
        self.assertEqual(self.sent[-1][0], {"type": "text", "text": "Cancelled"})
        self.assertEqual(self.last()["text"].splitlines()[0], "ABC · H2")  # 接着问排着的下一张
        self.assertEqual((self.backend.records, self.cards_sent()), ([], []))

    def test_a_new_document_while_answering_waits_and_answers_stay_on_their_own_document(self):
        self.backend.docs = {"H1": [PAY], "H2": [GROUP]}
        self.arrive("H1")
        question = self.last()
        # 排队：只回「排队中」，H1 那道题的按钮挂在这句上，不整道题再发一遍（D-74：一次发 4 张连出 4 遍）
        self.assertEqual(self.arrive("H2"), [{"type": "text", "text": "line.queue.waiting", "quickReply": question["quickReply"]}])
        self.type("abc xyz")
        self.assertEqual(self.last()["text"].splitlines()[-3:], question["text"].splitlines()[-3:])  # 打了别的字：重出的是题，不是「排队中」
        self.tap("Cash")
        batch = self.sent[-1]
        self.assertEqual(batch[0]["card"], "H1")  # 先出 H1 的卡
        self.assertEqual(batch[-1]["text"].splitlines()[:2], ["ABC · H2", "Inventory account group"])  # 再问 H2
        self.tap("1 · 1141 · สินค้า")
        self.assertEqual(self.sent[-1][0]["card"], "H2")
        self.assertEqual([row[1] for row in self.backend.records], [["H1"], ["H2"]])
        self.assertEqual(self.sent[-1][0]["answered"], [{"label": "Inventory account group", "value": "1 · 1141 · สินค้า"}])

    def test_a_question_nobody_saw_yet_comes_whole_with_the_next_document(self):
        """第一张识别太久、兜底已回过：题在待取箱里、本人没看见。下一张好了时出整道题，不能只回「排队中」挂着没见过的按钮。"""
        self.backend.docs = {"H1": [PAY], "H2": [GROUP]}
        self.arrive("H1")
        question = self.last()
        with mock.patch("pearnly_core.line_ui.outbox.withdraw", return_value=[question]) as withdraw:
            self.assertEqual(self.arrive("H2"), [question])
        withdraw.assert_called_once_with("U1", question)

    def arrives_meanwhile(self, name):
        """另一张识别完、在本次读会话之后写回会话时排进来（`arrive` 的那次写）：直接改存着的会话。"""
        payload = json.loads(json.dumps(self.payload()))
        payload["tickets"]["queue"].append({"name": name, "card": {"direction": "purchase", "target": "Express", "mode": ""},
                                            "answers": []})
        self.store["U1"] = {**self.store["U1"], "payload": payload}

    def test_a_document_queued_while_another_is_being_queued_is_not_lost(self):
        """同 ERP 12-03 拼车 E9：两张同时排队，后写回的整份盖掉先排进来的那张、它一直不出卡。写回前再读会话并上它。"""
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        choices, reads = flow.choices, []

        def read_then_another_arrives(user):
            payload = choices(user)
            if not reads:
                self.arrives_meanwhile("H3")  # 本次读过之后、写回之前
            reads.append(user)
            return payload

        with mock.patch.object(ask.flow, "choices", side_effect=read_then_another_arrives):
            self.arrive("H2")
        self.assertEqual([ticket["name"] for ticket in self.payload()["tickets"]["queue"]], ["H2", "H3"])
        self.tap("Cash")
        self.assertEqual([message["card"] for message in self.sent[-1]], ["H1", "H2", "H3"])

    def test_a_document_queued_while_an_answer_is_handled_comes_out_after_it(self):
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        settle = ask._settle
        with mock.patch.object(ask, "_settle", side_effect=lambda payload, outcome, messages: (
                self.arrives_meanwhile("H2") or settle(payload, outcome, messages))):
            self.tap("Cash")
        self.assertEqual([message["card"] for message in self.sent[-1]], ["H1", "H2"])
        self.assertEqual(self.payload()["tickets"]["queue"], [])

    def test_item_questions_come_first_then_the_rest_then_one_card(self):
        self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"}]}
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        self.assertEqual(self.last()["text"].splitlines(), ["choice.why.item_expense", "ABC · H1", "choice.ask.item", "cowork.line.items.new", "1. Box"])
        self.tap("cowork.line.items.al")  # 标签截到 20 字
        self.assertEqual(self.saved, [("H1", [{"kind": "item", "subject": "purchase|t|box", "value": "__new__", "label": "Box"}])])
        self.assertNotIn("Saved", [m.get("text") for m in self.sent[-1]])  # 不再只回「已保存」
        self.assertEqual(self.last()["text"].splitlines(), ["ABC · H1", "express.item.negallow", "Box"])  # 新建的接着问允许负库存（12-17）
        self.tap("No")
        self.assertIn("Payment", self.last()["text"])  # 接着问判定剩下的
        self.tap("Credit")
        self.assertEqual(self.cards_sent()[0]["answered"], [{"label": "Box", "value": "cowork.line.items.newOne"},
                                                            {"label": "Payment · ABC", "value": "Credit"}])

    def test_the_counterparty_code_comes_before_the_item_questions_then_the_rest(self):
        """12-14 用户：同税号几个供应商档时的「供应商编号」是这张票的主档，识别完先问它，再问存货对照，再问其余（同 CC 卡顺序）。"""
        several = {"kind": "party", "subject": "purchase|0105550000001|grp:-", "label": "ABC",
                   "options": [{"code": "S001", "name": "ABC Co"}, {"code": "S002", "name": "ABC Co"}]}
        self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"}]}
        self.backend.docs = {"H1": [PAY, several]}
        self.arrive("H1")
        self.assertEqual(self.last()["text"].splitlines()[:2], ["ABC · H1", "Supplier Code"])  # 第一题：对方档
        self.assertEqual(self.labels(), ["S001 · ABC Co", "S002 · ABC Co", "Cancel"])  # 不预选、按钮「代码 · 名称」
        self.tap("S002 · ABC Co")
        self.assertEqual(self.last()["text"].splitlines(), ["choice.why.item_expense", "ABC · H1", "choice.ask.item", "cowork.line.items.new", "1. Box"])  # 再问存货
        self.tap("cowork.line.items.al")
        self.tap("No")  # 新建的允许负库存（12-17）
        self.assertIn("Payment", self.last()["text"])  # 最后其余判定，答过的对方档不再问
        self.tap("Credit")
        self.assertEqual(self.cards_sent()[0]["answered"], [{"label": "Supplier Code · ABC", "value": "S002 · ABC Co"},
                                                            {"label": "Box", "value": "cowork.line.items.newOne"},
                                                            {"label": "Payment · ABC", "value": "Credit"}])
        self.assertEqual([row[2][0]["value"] for row in self.backend.records], ["S002", "credit"])

    def test_without_a_counterparty_question_the_item_questions_still_come_first(self):
        self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"}]}
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        self.assertIn("cowork.line.items.new", self.last()["text"])  # 付款不在开头这段：照旧先问存货

    def test_a_typed_number_picks_the_numbered_item_or_warehouse(self):
        """12-03 线上真机（ERP 同类）：列着序号时打数字被当关键字搜。找到的存货、要选的仓：打序号＝点第几个按钮。"""
        self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"},
                            {"kind": "location", "subject": "loc", "label": "Warehouse",
                             "options": [{"code": "01", "name": "Main"}, {"code": "02", "name": "Back"}]}]}
        self.backend.docs = {"H1": [PAY]}
        found = [{"code": "B-1", "name": "Box small"}, {"code": "B-2", "name": "Box big"}]
        side = items._side
        with mock.patch.object(items, "_side", side_effect=lambda name: (lambda *a: found) if name == "search" else side(name)):
            self.arrive("H1")
            self.tap("cowork.line.items.ea")
            self.tap("cowork.line.items.pi")
            self.assertTrue(self.type("box"))
            self.assertIn("2. B-2 Box big", self.last()["text"])
            self.assertTrue(self.type("2"))
            self.assertIn("1. 01 Main", self.last()["text"])
            self.assertTrue(self.type("๒"))
        self.assertEqual([answer["value"] for _history, answers in self.saved for answer in answers], ["B-2", "02"])
        self.assertIn("Payment", self.last()["text"])  # 两题都答了：接着问判定剩下的

    def test_too_many_items_found_lists_the_first_twelve_then_asks_for_more_letters(self):
        """NLT 12-03 #11（ERP 同类）：结果太多原来只请多打几个字、不列；现在先列前 12 个（按钮 12 个 + 取消），末行再请多打几个字。"""
        self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"}]}
        self.backend.docs = {"H1": [PAY]}
        found = [{"code": f"B-{index}", "name": f"Box {index}"} for index in range(13)]
        side = items._side
        with mock.patch.object(items, "_side", side_effect=lambda name: (lambda *a: found) if name == "search" else side(name)):
            self.arrive("H1")
            self.tap("cowork.line.items.ea")
            self.tap("cowork.line.items.pi")
            self.assertTrue(self.type("box"))
        lines = self.last()["text"].splitlines()
        self.assertEqual((len(lines), lines[-1]), (14, "Too many matches; type a few more letters to narrow it down"))
        self.assertIn("12. B-11 Box 11", lines)
        self.assertEqual(len(self.last()["quickReply"]["items"]), 13)

    def test_cancel_in_the_item_question_drops_the_document_too(self):
        self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"}]}
        self.arrive("H1")
        self.tap("Cancel")
        self.assertEqual((self.dropped, self.sent[-1]), (["H1"], [{"type": "text", "text": "Cancelled"}]))
        self.assertEqual(self.cards_sent(), [])

    def test_words_unrelated_to_the_question_send_the_current_question_again(self):
        """有题在等答时打了与答题无关的字（ERP 11-19 真机：只回通用提示、题找不回来）：新物料段重发当前这道题；写账判定段回没找到并
        重问这一题。按钮都在最后一条上、照样有效。"""
        self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"}]}
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        question = self.last()
        self.assertTrue(self.type("hello"))
        self.assertEqual(self.sent[-1], [question])
        self.tap("cowork.line.items.al", self.sent[-1][-1])
        neg = self.last()  # 新建的允许负库存（12-17）：打了无关的字照样重发这一题
        self.assertTrue(self.type("hello"))
        self.assertEqual(self.sent[-1], [neg])
        self.tap("No")
        self.assertIn("Payment", self.last()["text"])
        self.assertTrue(self.type("hello"))
        self.assertEqual(self.sent[-1][0]["text"], "No match for “hello”")
        self.assertIn("Payment", self.last()["text"])
        self.tap("Cash")
        self.assertEqual([m["card"] for m in self.cards_sent()], ["H1"])
        self.assertFalse(self.type("hello"))  # 没有题在等答：交给别的处理

    def test_a_save_or_cancel_on_another_card_while_answering_ends_with_the_current_question(self):
        """统一出口（ERP 11-19 真机：等答时点另一张卡的保存，回复成了最后一条、题的按钮看不见）：这次回给这个人的消息末尾重带当前
        这道题，按钮照样能点；回复本身就是那道题不重复。"""
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        question = self.last()
        posted = []

        def card_reply(name, token, cancel=False):  # 卡片「保存」/「取消」照常回一句（`line.save.reply`）
            ask.line.reply(token, [{"type": "text", "text": "Cancelled" if cancel else "Entering"}])

        with mock.patch.object(handlers, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(handlers.frappe, "conf", {"pearnly_product": "cowork"}, create=True), \
                mock.patch.object(handlers.line, "user_language", return_value="th"), \
                mock.patch.object(handlers.menu, "ensure"), \
                mock.patch.object(handlers.binding, "enabled", return_value=True), \
                mock.patch.object(handlers.flow, "allowed", return_value=True), \
                mock.patch.object(handlers, "_as", side_effect=lambda user, work: work()), \
                mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(save, "reply", side_effect=card_reply), \
                mock.patch.object(ask.line, "_post_reply", side_effect=lambda token, messages: posted.append(messages)
                                  or (True, 200, "")):
            for data in ("a=cowork_save&n=H9", "a=cowork_cancel&n=H8"):
                self.assertTrue(handlers.handle({"type": "postback", "replyToken": "tok", "source": {"userId": "U1"},
                                                 "postback": {"data": data}}))
            self.assertTrue(handlers.handle({"type": "message", "replyToken": "tok", "source": {"userId": "U1"},
                                             "message": {"type": "text", "text": "hello"}}))
        self.assertEqual(posted[0], [{"type": "text", "text": "Entering"}, question])
        self.assertEqual(posted[1], [{"type": "text", "text": "Cancelled"}, question])
        # 无关文字：回复本身以那道题结尾（`ask.text`：没找到 + 重问），出口不再多带一份
        self.assertEqual(len(posted), 2)
        self.assertEqual(sum(bool(m.get("quickReply")) for m in self.sent[-1]), 1)
        self.assertEqual(self.sent[-1][-1]["text"], question["text"])
        question = self.sent[-1][-1]
        rows = question["quickReply"]["items"]  # 当前这道题照样能点
        ask.step("U1", next(r["action"]["data"] for r in rows if r["action"]["label"] == "Cash"), "tok")
        self.assertEqual([m["card"] for m in self.cards_sent()], ["H1"])

    def test_an_expired_session_asks_the_question_again(self):
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        question = self.last()
        self.store.clear()  # 30 分钟过了
        self.tap("Cash", question)
        self.assertEqual((self.last()["text"], self.cards_sent(), self.backend.records), (question["text"], [], []))
        self.store.clear()
        self.settled = {"H1"}  # 期间在网页处理掉了：没有要出卡的，不重建会话
        self.tap("Cash", question)
        self.assertEqual(self.sent[-1], [{"type": "text", "text": "This option is no longer current"}])
        self.assertEqual((self.cards_sent(), self.backend.records, self.store), ([], [], {}))

    def test_documents_without_a_card_are_offered_after_the_next_reply(self):
        # 12-22 限制整改 H10 / M18（同 ERP）：排队只在 30 分钟会话里，过期后没出卡的票再也不出
        self.backend.docs = {"H1": [PAY], "H2": [PAY]}
        self.arrive("H1", "H2", "H3")
        self.store.clear()
        batch = {"messages": [{"type": "text", "text": "Saved"}]}
        with mock.patch.object(ask.line, "_collects", return_value=batch):
            ask.reattach("U1")
            self.assertEqual([m["text"] for m in batch["messages"]], ["Saved", "{0} more documents".format(3)])
            self.store["U1"] = {"state": "another_flow", "payload": {"step": "x"}}
            other = {"messages": [{"type": "text", "text": "Saved"}]}
            with mock.patch.object(ask.line, "_collects", return_value=other):
                ask.reattach("U1")
            self.assertEqual(len(other["messages"]), 1)  # 在办别的流程：不插话
        self.store.clear()
        # 后台结果（另一张卡的保存结论）回来也带，不只 webhook 里的回复（同 ERP）
        self.assertEqual(ask.with_question("U1", [{"type": "text", "text": "Saved"}]), batch["messages"])
        ask.step("U1", batch["messages"][-1]["quickReply"]["items"][0]["action"]["data"], "tok")
        self.tap("Cash")
        self.assertEqual([m["card"] for m in self.cards_sent()], ["H1", "H2", "H3"])
        self.assertEqual(self.kept, {})

    def test_a_failed_read_of_the_waiting_list_does_not_wipe_it(self):
        # 审查 12-22：那一次读不到名单时，写回不能把没读到的几张盖掉
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        self.store.clear()
        self.backend.docs = {"H2": [PAY]}
        with mock.patch("pearnly_core.line_ui.waiting._bound", side_effect=RuntimeError("db")):
            self.arrive("H2")
        self.assertEqual([row["name"] for row in json.loads(next(iter(self.kept.values())))], ["H2", "H1"])
        self.tap("Cash")
        self.assertEqual([m["card"] for m in self.cards_sent()], ["H2", "H1"])
        self.assertEqual(self.kept, {})

    def test_a_failing_precheck_or_an_unattributed_company_still_sends_the_card(self):
        self.backend.docs = {"H1": [PAY], "H2": [PAY]}
        with mock.patch.object(ask.frappe, "db", mock.Mock(), create=True), \
                mock.patch.object(ask.frappe, "clear_messages", create=True), \
                mock.patch.object(ask.frappe, "log_error", create=True) as log, \
                mock.patch.object(ask.frappe, "get_traceback", return_value="t", create=True), \
                mock.patch.object(self.backend, "card", side_effect=RuntimeError("boom")):
            self.assertEqual([m["card"] for m in self.arrive("H1")], ["H1"])
        log.assert_called_once()
        self.company = ""  # 归不上公司：不问
        self.assertEqual([m["card"] for m in self.arrive("H2")], ["H2"])

    def test_an_unattributed_document_is_asked_its_account_set_then_the_rest_then_gets_its_card(self):
        """归不上公司主档：判定先只出「写进哪本账套」（同一份判定），答了（同一套记答）再判出剩下的题，问完才出卡。"""
        ledger = {"kind": "account_set", "subject": "H1", "label": "",
                  "options": [{"code": "K69", "name": "69EXP · ACME"}, {"code": "K68", "name": "68EXP · ACME"}]}
        self.company = "ticket:H1"
        backend = self.backend
        whole = backend.card

        def card(company, doc_ids):  # 账套没答之前只有这一题；答了以后才有剩下的
            backend.docs = {"H1": [ledger] if ("account_set", "H1") not in backend.memory else [ledger, PAY]}
            return whole(company, doc_ids)

        with mock.patch.object(backend, "card", side_effect=card):
            self.arrive("H1")
            self.assertIn("Account set", self.last()["text"])
            self.assertEqual(self.labels(), ["69EXP · ACME", "68EXP · ACME", "Cancel"])  # 「做不做」类：不预选
            self.assertEqual(self.cards_sent(), [])
            self.tap("68EXP · ACME")
            self.assertIn("Payment", self.last()["text"])
            self.assertEqual(self.cards_sent(), [])
            self.tap("Cash")
        self.assertEqual(self.cards_sent()[0]["answered"], [{"label": "Account set", "value": "68EXP · ACME"},
                                                            {"label": "Payment · ABC", "value": "Cash"}])
        self.assertEqual([(row[0], row[2][0]["value"]) for row in backend.records], [("ticket:H1", "K68"), ("ticket:H1", "cash")])

    def test_no_writable_account_set_answers_the_fact_and_sends_no_save_card(self):
        self.refused = {"H1"}
        self.backend.docs = {"H2": [PAY]}
        messages = self.arrive("H1", "H2")
        self.assertEqual(messages[0], {"type": "text", "text": "cowork.company.not_in_catalog"})  # 一句事实（现有词条）
        self.assertIn("Payment", messages[-1]["text"])  # 接着问下一张
        self.tap("Cash")
        self.assertEqual([m["card"] for m in self.cards_sent()], ["H2"])  # H1 没有带「保存」的卡
        self.assertEqual(self.dropped, [])  # 不删（票照常在网页列表里）

    def test_no_fit_stock_group_puts_the_reason_at_the_bottom_of_a_card_without_save(self):
        """题问完再判一次（11-19）：账套里一个合格的存货科目组都没有，写不进也没得选 → 卡底写那句现有原因、不放「保存」；
        有合格组、要选的出题（推荐挂得最多的，见 test_account_set_stock_group_and_counterparty_are_asked_in_line_before_the_card）。"""
        self.held = {"H1"}
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        self.tap("Cash")
        self.assertEqual(self.sent[-1], [{"type": "flex", "card": "H1", "stop": "intake.error.STOCK_ACC_GROUP_UNFIT",
                                          "answered": [{"label": "Payment · ABC", "value": "Cash"}]}])
        self.assertEqual([m["card"] for m in self.arrive("H2")], ["H2"])  # 其余照常带「保存」
        self.assertNotIn("stop", self.cards_sent()[-1])

    def test_a_document_its_face_will_stop_gets_its_card_at_once_and_the_next_goes_on(self):
        """12-22：借项 / 贷项单这类票面原因推之前一定停 → 不问题，直接出带原因、不带「保存」的卡；排着的下一张照常问。"""
        self.stopped = {"H1"}
        self.backend.docs = {"H1": [PAY], "H2": [PAY]}
        self.rows = {"H1": [{"label": "x"}]}
        messages = self.arrive("H1", "H2")
        self.assertEqual(messages[0], {"type": "flex", "card": "H1", "answered": [], "stop": "intake.error.debit_note"})
        self.assertIn("Payment", messages[-1]["text"])
        self.assertIn("H2", messages[-1]["text"])
        self.assertEqual(self.dropped, [])

    # ── 一次回复放不下：「还有 N 张」+【继续】（12-18，不推送） ──

    def more_data(self, message=None):
        return (message or self.last())["quickReply"]["items"][0]["action"]["data"]

    def replied_within_five(self):
        """每次都经回复令牌发、每次不超过 5 条（LINE 一次回复的上限）；推送已在 setUp 里禁掉。"""
        self.assertTrue(all(self.tokens), self.tokens)
        self.assertTrue(all(len(batch) <= 5 for batch in self.sent), [len(batch) for batch in self.sent])

    def tap_until_done(self):
        for _page in range(10):
            if not (self.last().get("quickReply") and "Continue" in self.labels()):
                return
            self.tap("Continue")

    def test_seven_cards_come_out_page_by_page_on_continue_without_push(self):
        """一个 PDF 识别出 7 张没有题的票：第一页 4 张卡 + 「还有 3 张」【继续】，点了用那次的令牌出下一页，直到出完；全程不推送。"""
        names = [f"H{index}" for index in range(1, 8)]
        first = self.arrive(*names)
        self.assertEqual([m.get("card") for m in first[:4]], ["H1", "H2", "H3", "H4"])
        self.assertEqual(first[4]["text"], "{0} more documents".format(3))
        self.assertEqual(self.labels(first[4]), ["Continue"])
        self.assertEqual(self.more_data(first[4]), "a=cowork_item&v=more&n=3")
        self.assertEqual(len(first), 5)
        self.tap("Continue")
        self.assertEqual([m.get("card") for m in self.sent[-1]], ["H5", "H6", "H7"])  # 出完了：不再有「还有」
        self.assertEqual([m["card"] for m in self.cards_sent()], names)
        self.assertEqual(self.payload()["tickets"]["queue"], [])
        self.replied_within_five()
        ask.step("U1", "a=cowork_item&v=more&n=3", "tok")  # 已放完再点旧的【继续】
        self.assertEqual(self.last(), {"type": "text", "text": "This option is no longer current"})

    def test_a_question_keeps_its_buttons_on_the_last_message_and_the_rest_wait(self):
        """有题的那张停在题上、题是最后一条，不出【继续】（快捷回复只挂最后一条）；答完接着翻页出排着的。这时点旧的【继续】回已失效、
        重带这道题，不出卡。"""
        self.backend.docs = {"H5": [PAY]}
        first = self.arrive(*[f"H{index}" for index in range(1, 8)])
        self.assertEqual(self.more_data(first[-1]), "a=cowork_item&v=more&n=3")
        self.tap("Continue")
        self.assertEqual(self.last()["text"].splitlines()[:2], ["ABC · H5", "Payment"])
        self.assertNotIn("Continue", self.labels())
        cards_before = len(self.cards_sent())
        ask.step("U1", self.more_data(first[-1]), "tok")  # 旧的【继续】
        self.assertEqual(self.sent[-1][0], {"type": "text", "text": "This option is no longer current"})
        self.assertEqual(self.last()["text"].splitlines()[:2], ["ABC · H5", "Payment"])  # 题的按钮仍在最后一条
        self.assertEqual(len(self.cards_sent()), cards_before)
        self.tap("Cash")
        self.assertEqual([m.get("card") for m in self.sent[-1]], ["H5", "H6", "H7"])
        self.replied_within_five()

    def test_a_held_card_carries_its_own_reason_and_takes_one_place_on_the_page(self):
        """12-22：原因写在卡底，录不了的一张也只占一条，一页照样 4 张（原来先一句原因、再一张卡，要整张留到下一页）。"""
        self.held = {"H4"}
        self.backend.docs = {"H4": [PAY]}
        self.backend.memory[(PAY["kind"], PAY["subject"])] = "cash"  # 记住了：不再问，直接出（原因 + 卡）
        first = self.arrive(*[f"H{index}" for index in range(1, 8)])
        self.assertEqual([m.get("card") for m in first[:4]], ["H1", "H2", "H3", "H4"])
        self.assertEqual(first[3]["stop"], "intake.error.STOCK_ACC_GROUP_UNFIT")
        self.assertEqual(self.more_data(first[4]), "a=cowork_item&v=more&n=3")
        self.tap("Continue")
        self.assertEqual([m.get("card") for m in self.sent[-1]], ["H5", "H6", "H7"])
        self.assertEqual([m["card"] for m in self.cards_sent()], [f"H{index}" for index in range(1, 8)])
        self.replied_within_five()

    def test_every_document_with_a_reason_still_fits_one_reply(self):
        self.held = {f"H{index}" for index in range(1, 8)}
        self.backend.docs = {f"H{index}": [PAY] for index in range(1, 8)}
        self.backend.memory[(PAY["kind"], PAY["subject"])] = "cash"
        self.arrive(*[f"H{index}" for index in range(1, 8)])
        self.tap_until_done()
        self.assertEqual(len(self.cards_sent()), 7)
        self.replied_within_five()

    def test_recognize_only_pages_too(self):
        """「仅识别」一次 7 张：同样翻页，不推送、不问题。"""
        self.backend.docs = {"H1": [BOOK]}
        first = self.arrive(*[f"H{index}" for index in range(1, 8)], push=False)
        self.assertEqual(self.more_data(first[-1]), "a=cowork_item&v=more&n=3")
        self.tap_until_done()
        self.assertEqual([m["card"] for m in self.cards_sent()], [f"H{index}" for index in range(1, 8)])
        self.assertEqual(self.backend.records, [])
        self.replied_within_five()

    def test_a_recognize_only_ticket_finished_on_the_web_while_paging_still_gets_its_card(self):
        # 没出过卡的票不能一声不响地少一张（12-26 流程 cowork.line.lane 翻页格）：只有卡片「保存」排进来的才因已处理而跳过
        self.settled.add("H7")
        self.arrive(*[f"H{n}" for n in range(1, 8)], push=False)
        for _page in range(7):
            rows = (self.last().get("quickReply") or {}).get("items") or []
            if not rows:
                break
            ask.step("U1", rows[-1]["action"]["data"], "tok")
        self.assertEqual([row["card"] for page in self.sent for row in page if row.get("card")],
                         [f"H{n}" for n in range(1, 8)])

    def test_recognize_only_cards_still_come_straight_out_while_a_question_waits(self):
        self.backend.docs = {"H1": [PAY]}
        self.arrive("H1")
        self.assertEqual([m["card"] for m in self.arrive("H9", push=False)], ["H9"])

    def test_continue_after_the_session_expired_goes_on_with_the_rest(self):
        first = self.arrive(*[f"H{index}" for index in range(1, 8)])
        self.store.clear()  # 30 分钟过期
        ask.step("U1", self.more_data(first[-1]), "tok")
        self.assertEqual([m["card"] for m in self.cards_sent()], [f"H{index}" for index in range(1, 8)])  # 装不下留着的那张也在
        ask.step("U1", self.more_data(first[-1]), "tok")
        self.assertEqual(self.sent[-1], [{"type": "text", "text": "This option is no longer current"}])

    def test_the_continue_button_reaches_the_asker(self):
        self.assertTrue(ask.is_step("a=cowork_item&v=more&n=4"))

    # ── 入口与依赖 ──

    def test_the_question_buttons_and_typed_words_reach_the_asker(self):
        self.assertEqual(ask.STEP, "a=" + line_ask.ACTION)  # 产品地图按这个字面量认入口
        self.assertTrue(ask.is_step("a=precheck&b=t1&n=1&q=x&k=0"))
        self.assertTrue(ask.is_step("a=cowork_item&v=each"))
        self.assertFalse(ask.is_step("a=cowork_save&n=H1"))
        with mock.patch.object(handlers, "_", side_effect=lambda text, *a, **k: text), \
                mock.patch.object(handlers.binding, "enabled", return_value=True), \
                mock.patch.object(handlers.flow, "allowed", return_value=True), \
                mock.patch.object(handlers, "_as", side_effect=lambda user, work: work()), \
                mock.patch.object(handlers.line_binding, "user_of", return_value="a@x"), \
                mock.patch.object(ask, "step") as step, \
                mock.patch.object(ask, "text", return_value=True) as typed, \
                mock.patch.object(handlers.flow, "search", return_value=False) as account_search:
            for data in ("a=precheck&b=t1&n=1&q=x&k=0", "a=cowork_item&v=each"):
                self.assertTrue(handlers._handle({"type": "postback", "replyToken": "tok", "postback": {"data": data}}, "U1"))
            handlers._handle({"type": "message", "replyToken": "tok", "message": {"type": "text", "text": "abc"}}, "U1")
        self.assertEqual([call.args[1] for call in step.call_args_list], ["a=precheck&b=t1&n=1&q=x&k=0", "a=cowork_item&v=each"])
        account_search.assert_called_once_with("U1", "abc", "tok")  # 只在重新点菜单、停在选账套时才接
        typed.assert_called_once_with("U1", "abc", "tok")

    def test_a_background_result_and_an_edit_only_reply_keep_the_question_last(self):
        """12-22 三星真机：另一张卡的保存结果回来后，等答的题的按钮没了。后台结果经 hooks 重带；webhook 里最后一条只有【编辑】也重带；
        使用手册的按钮留在最后、不重带。"""
        self.backend.docs["H1"] = [PAY_OPEN]
        self.arrive("H1")
        question = self.last()
        result = {"type": "text", "text": "Succeeded · RR1"}
        self.assertEqual(ask.with_question("U1", [result]), [result, question])
        self.assertEqual(ask.with_question("U2", [result]), [result])  # 没题在等答
        hooks = (root / "apps/pearnly_cowork/pearnly_cowork/hooks.py").read_text(encoding="utf-8")
        self.assertIn('pearnly_line_open_question = ["pearnly_cowork.line.ask.with_question"]', hooks)
        edit = {"type": "text", "text": "Failed", "quickReply": {"items": [{"type": "action", "action": {"type": "uri", "uri": "https://t"}}]}}
        for batch, expected in (({"messages": [edit]}, [edit, question]), ({"messages": [question]}, [question]),
                                ({"messages": [edit], "own_buttons": True}, [edit])):
            with mock.patch.object(ask.line, "_collects", return_value=batch):
                ask.reattach("U1")
            self.assertEqual(batch["messages"], expected)

    def test_the_card_gets_the_payment_this_document_will_be_entered_with(self):
        with mock.patch("pearnly_cowork.assistant.precheck_source.line_ticket",
                        side_effect=lambda name, finished=False: {"company": "CO-1", "heading": name,
                                                                  **({"payment": "credit"} if finished else {})}), \
                mock.patch.object(cards, "previews", return_value=[]) as previews:
            self.arrive("H1")
        self.assertEqual(previews.call_args.args[1]["payment"], "credit")

    def test_another_line_user_cannot_answer_or_cancel_the_question_before_the_card(self):
        """甲（U1）的票正等着答，乙（U2）拿到甲的按钮去点（选物料、写账判定的题，选项与【取消】；乙没有会话、正答着自己的票、甲的会话过期
        只剩名单）：不记答案、不取消，甲的题原样在等、照旧能答；乙收到的话里没有甲的票。这里没有单独核上传人，只靠会话与没出卡的名单
        都按 LINE 用户分。"""
        accounts = {"U1": "a@x", "U2": "b@x"}
        acting = self.enterContext(mock.patch("pearnly_core.line_ui.outbox._acting", return_value="a@x"))
        self.enterContext(mock.patch("pearnly_core.line_ui.waiting._bound", side_effect=accounts.get))
        listed = "pearnly:line:waiting:" + flow.STATE + ":U1"
        self.assertEqual(listed, "pearnly:line:waiting:cowork_intake:U1")
        for stage in ("items", "precheck"):
            for other in ("no session", "own question", "expired"):
                with self.subTest(stage=stage, other=other):
                    self.store.clear()
                    self.kept.clear()
                    self.saved.clear()
                    self.dropped.clear()
                    self.backend.records, self.backend.memory = [], {}
                    self.rows = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box"}]} if stage == "items" else {}
                    self.backend.docs = {"H1": [] if stage == "items" else [PAY], "H2": [GROUP]}
                    self.arrive("H1")
                    question = self.last()
                    if other == "own question":
                        acting.return_value = "b@x"
                        ask.arrive("U2", ["H2"], {"direction": "purchase", "target": "Express", "mode": "", "push": True})
                    if other == "expired":
                        self.store.pop("U1")
                    held, names = json.dumps(self.store.get("U1")), self.kept[listed]
                    self.assertEqual([row["name"] for row in json.loads(names)], ["H1"])
                    acting.return_value = "b@x"
                    for button in question["quickReply"]["items"]:
                        ask.step("U2", button["action"]["data"], "tok2")
                        self.assertEqual(self.sent[-1][0], {"type": "text", "text": "This option is no longer current"}, button)
                        self.assertNotIn("H1", json.dumps(self.sent[-1], ensure_ascii=False))
                        self.assertEqual((self.backend.records, self.saved, self.dropped, json.dumps(self.store.get("U1")),
                                          self.kept.get(listed)), ([], [], [], held, names))
                    acting.return_value = "a@x"
                    ask.step("U1", question["quickReply"]["items"][1]["action"]["data"], "tok")  # 甲点自己的：当场记下、出卡
                    if other == "expired":              # 过期的先从这张重新问
                        ask.step("U1", self.last()["quickReply"]["items"][1]["action"]["data"], "tok")
                    self.assertEqual([message["card"] for message in self.sent[-1] if message.get("type") == "flex"], ["H1"])

    # ── 旧按钮（D-42，12-23）──

    def press(self, message, index):
        """点这条消息上的第 ``index`` 个按钮（-1 是【取消】）。"""
        ask.step("U1", message["quickReply"]["items"][index]["action"]["data"], "tok")
        return self.last()

    def two_tickets(self, second=("Cup",)):
        """H1 问物料 Box、H2 问物料 Cup，一次发两张；回 H1 的第一题。"""
        self.store.clear()
        self.kept.clear()
        self.saved.clear()
        self.dropped.clear()
        self.sent.clear()
        item = lambda name: {"kind": "item", "subject": "purchase|t|" + name, "label": name}
        place = lambda *codes: {"kind": "location", "subject": "loc", "label": "Warehouse", "options": [{"code": c, "name": c} for c in codes]}
        self.rows = {"H1": [item("Box"), place("01", "02")], "H2": [*map(item, second), place("08", "09")]}
        self.arrive("H1", "H2")
        return self.last()

    def stays_put(self, old):
        """正问着 H2，点 ``old`` 那条上的每个按钮：不记答案、不取消，回已失效，再出一次 H2 这道题。"""
        question, saved = self.last(), list(self.saved)
        for index in range(len(old["quickReply"]["items"])):
            self.press(old, index)
            self.assertEqual(self.sent[-1], [{"type": "text", "text": "This option is no longer current"}, question], index)
            self.assertEqual((self.saved, self.dropped, self.payload()["tickets"]["current"]["name"]), (saved, [], "H2"))

    def test_buttons_of_the_ticket_before_never_answer_or_cancel_the_one_being_asked(self):
        """上一张票每一步上的按钮（整张、逐项、允许负库存、选已有的序号、仓、【取消】），问到下一张的同一步时点：下一张不动，照常能答。"""
        find = lambda history, *a: [{"code": f"{history}-{n}", "name": f"{history} item {n}"} for n in (1, 2)]
        side = items._side
        self.enterContext(mock.patch.object(items, "_side", side_effect=lambda name: find if name == "search" else side(name)))
        # 每条路：在 H1 上依次点第几个按钮，点到哪一条的按钮拿来当旧按钮
        paths = {"whole": [1, 0], "row": [2, 1, 0], "listed": [2, 2, 1, 0], "negallow": [0, 1, 0]}
        for name, path in paths.items():
            for step in range(len(path)):
                with self.subTest(path=name, step=step):
                    message = self.two_tickets()
                    old = None
                    for at, index in enumerate(path):
                        old = message if at == step else old
                        message = self.press(message, index)
                    for index in path[:step]:   # H2 走到同一步
                        message = self.press(message, index)
                    self.stays_put(old)
                    for index in path[step:]:   # 眼前这道题照常能答完
                        message = self.press(message, index)
                    self.assertEqual([card["card"] for card in self.cards_sent()], ["H1", "H2"])
                    self.assertEqual({history for history, _answers in self.saved}, {"H1", "H2"})

    def test_a_card_button_of_another_ticket_only_touches_that_ticket(self):
        """卡片上的按钮一直能点：正问着 H2，点 H1 卡上的【保存】【取消】【查看结果】，只动 H1，H2 的题原样在等、照常能答。"""
        self.press(self.press(self.two_tickets(), 1), 0)
        question, held = self.last(), self.payload()
        self.assertEqual(held["tickets"]["current"]["name"], "H2")
        touched = []
        with mock.patch.object(handlers.binding, "enabled", return_value=True), \
                mock.patch.object(handlers, "_usable", return_value=True), \
                mock.patch.object(handlers, "_as", side_effect=lambda user, work: work()), \
                mock.patch.object(save, "reply", side_effect=lambda name, token, cancel=False: touched.append((name, cancel))), \
                mock.patch.object(save, "show", side_effect=lambda name, token: touched.append((name, "show"))):
            for action in ("cowork_save", "cowork_cancel", "cowork_result"):
                self.assertTrue(handlers._postback("U1", "a@x", f"a={action}&n=H1", "tok"))
                self.assertEqual(self.payload(), held, action)
        self.assertEqual(touched, [("H1", False), ("H1", True), ("H1", "show")])
        self.press(question, 1)
        self.assertEqual(self.saved[-1][0], "H2")

    def test_a_number_from_an_earlier_search_does_not_choose_another_item(self):
        """同一张票里换了搜索词：点上一组的序号不记成新一组的第几个；打的序号认眼前这一组。"""
        found = {"": [], "box": ["B-1", "B-2"], "cup": ["C-1", "C-2"]}
        find = lambda history, text, *a: [{"code": code, "name": code} for code in found[text]]
        side = items._side
        self.enterContext(mock.patch.object(items, "_side", side_effect=lambda name: find if name == "search" else side(name)))
        self.press(self.press(self.two_tickets(), 2), 2)   # 逐项 → 选已有：请打字
        self.type("box")
        old = self.last()
        self.type("cup")
        question = self.last()
        self.press(old, 0)
        self.assertEqual(self.sent[-1], [{"type": "text", "text": "This option is no longer current"}, question])
        self.assertEqual(self.saved, [])
        self.type("2")
        self.assertEqual(self.saved[-1][1][0]["value"], "C-2")

    def test_a_question_open_since_before_the_buttons_had_numbers_is_asked_again(self):
        """这版上线那一刻正答到一半：会话里的题、按钮都没有号。点了（含【取消】）回已失效、随即重出这一项，新按钮能点，不卡到会话过期。"""
        for deep in (False, True):
            for index in (0, -1):
                message = self.two_tickets()
                if deep:
                    message = self.press(message, 2)
                payload = self.payload()
                payload["items"].pop("q")
                stripped = json.loads(json.dumps(message))
                for item in stripped["quickReply"]["items"]:
                    item["action"]["data"] = item["action"]["data"].split("&n=")[0]
                payload["tickets"]["current"]["prompt"] = stripped
                self.store["U1"]["payload"] = payload
                self.press(stripped, index)
                self.assertEqual((self.sent[-1][0]["text"], self.saved, self.dropped), ("This option is no longer current", [], []))
                self.assertEqual(self.last()["text"], message["text"])
                self.press(self.last(), 1)
                self.assertEqual(self.saved[-1][0], "H1")

    # ── 卡片「保存」时还要人选（D-116，同 ERP D-115） ──

    def save_card(self, name="H1"):
        """点卡上的「保存」：判定替身里还有没定的项就回「需要选择」+ ``open``（同 `card_save.save`），否则记成推出去了。"""
        pushed = self.pushed = getattr(self, "pushed", [])

        def saved(name, cancel=False):
            card = self.backend.card(self.company, [name])
            if any(item.get("source") != c.REMEMBERED for item in c.items_of(card)):
                return {"stop": "choice_needed", "open": True}, save._stopped(name, "choice_needed")
            pushed.append(name)
            return {"saved": True}, {"type": "text", "text": "Saved"}

        with mock.patch.object(save, "_save", side_effect=saved), mock.patch.object(save, "_line_user", return_value="U1"), \
                mock.patch.object(ask, "_card_of", return_value={"target": "Express"}), \
                mock.patch.object(save, "_edit", return_value={"type": "action", "action": {"type": "uri", "label": "Edit", "uri": "x"}}), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            save.reply(name, "tok")

    def tap_saving(self, label, message=None):
        """点题的按钮；这一步问完要保存的照卡片「保存」存（记进 ``pushed``）。"""
        with mock.patch.object(save, "_save", side_effect=lambda name, cancel=False: (
                self.pushed.append(name) or {"saved": True}, {"type": "text", "text": "Saved"})), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            self.tap(label, message)

    def busy_save(self):
        """H1 的卡已出；正在答 H2 的题时点 H1 的「保存」（这时 H1 也有一道没答的题）。回 H2 的那道题。"""
        self.arrive("H1")
        self.backend.docs = {"H2": [dict(PAY_OPEN, subject="purchase|2")]}
        self.arrive("H2")
        asked = self.last()
        self.backend.docs["H1"] = [PAY_OPEN]
        self.save_card()
        return asked

    def test_save_while_another_ticket_is_being_asked_queues_it_and_saves_after_its_own_answers(self):
        # D-124（12-26 三星，ERP 同一处）：正在答别的票时点「保存」，原来只回「需要选择」，【编辑】又被在问的那道题顶掉
        asked = self.busy_save()
        self.assertEqual([(row["text"], self.labels(row)) for row in self.sent[-1]], [("line.queue.waiting", self.labels(asked))])
        state = self.payload()["tickets"]
        self.assertEqual((state["current"]["name"], state["current"]["prompt"], [row["name"] for row in state["queue"]]),
                         ("H2", asked, ["H1"]))              # 在问的不变，重带的仍是整道题，不是「排队中」那句
        self.tap_saving("Cash", asked)                       # H2 答完出卡，接着问 H1
        self.assertEqual(self.sent[-1][0]["card"], "H2")
        self.assertIn("H1", self.last()["text"])
        self.assertEqual(self.pushed, [])
        self.tap_saving("Credit")
        self.assertEqual(self.pushed, ["H1"])                # 问完就存，不再出它的卡
        self.assertEqual(self.sent[-1], [{"type": "text", "text": "Saved"}])
        self.assertEqual([row["card"] for row in self.cards_sent()], ["H1", "H2"])

    def test_a_ticket_taken_back_while_its_questions_were_open_is_not_saved_at_the_end(self):
        """D-172 同类：点「保存」后在 LINE 里答题，期间别人推了又撤回：答完不推，回已撤回；问之前就撤回的照存（人点了「保存」就是要推）。"""
        from pearnly_cowork.push.application import card_save

        for name, before, after, pushed in (("H1", "", "PR-1", False), ("H2", "PR-0", "PR-0", True), ("H3", "PR-0", "PR-1", False)):
            self.pushed = []
            self.taken[name] = before
            self.backend.docs = {name: [dict(PAY_OPEN, subject="purchase|" + name)]}
            self.save_card(name)
            self.taken[name] = after
            with mock.patch.object(card_save, "outcome", return_value={"status": "", "docnum": "", "reason": "taken back"}), \
                    mock.patch.object(save, "_edit", return_value={"type": "action", "action": {"type": "uri", "label": "Edit", "uri": "x"}}):
                self.tap_saving("Cash")
            self.assertEqual(self.pushed, [name] if pushed else [], name)
            self.assertEqual(self.sent[-1][0]["text"], "Saved" if pushed else "taken back", name)
        # 题开着时被撤回、人看到后又点了一次「保存」：从这时算起，答完照推
        self.pushed, self.taken["H4"] = [], ""
        self.backend.docs = {"H4": [dict(PAY_OPEN, subject="purchase|H4")]}
        self.save_card("H4")
        self.taken["H4"] = "PR-1"
        self.save_card("H4")
        self.tap_saving("Cash")
        self.assertEqual(self.pushed, ["H4"])

    def test_save_tapped_again_on_the_ticket_being_asked_or_queued_does_not_queue_it_twice(self):
        self.busy_save()
        self.save_card()
        self.assertEqual([row["name"] for row in self.payload()["tickets"]["queue"]], ["H1"])
        prompt = self.payload()["tickets"]["current"]["prompt"]
        self.save_card("H2")                                 # 在问的就是它：再出这道题
        self.assertEqual(self.sent[-1], [prompt])
        self.assertEqual([row["name"] for row in self.payload()["tickets"]["queue"]], ["H1"])

    def test_a_queued_save_cancelled_from_its_card_is_neither_asked_nor_saved(self):
        asked = self.busy_save()
        self.settled.add("H1")
        self.tap_saving("Cash", asked)
        self.assertEqual([row.get("card") for row in self.sent[-1]], ["H2"])
        self.assertEqual((self.pushed, self.payload()["tickets"]["queue"], self.payload()["tickets"]["current"]), ([], [], None))

    def test_a_queued_save_with_nothing_left_to_ask_gets_its_card_when_the_reply_already_says_something(self):
        asked = self.busy_save()
        self.backend.docs["H1"] = []                         # 别处记住了答案：轮到时一道题都不剩
        self.arrive("H3")
        self.tap_saving("Cash", asked)                       # 这一步已有 H2 的卡要回：出 H1 的卡，后面的照常
        self.assertEqual([row.get("card") for row in self.sent[-1]], ["H2", "H1", "H3"])
        self.assertEqual(self.pushed, [])
        self.assertIsNone(getattr(ask.frappe.local, ask.SAVING, None))

    def test_a_queued_save_with_nothing_left_to_ask_and_nothing_else_to_say_is_saved_and_the_rest_stays_queued(self):
        self.busy_save()
        self.backend.docs["H1"] = []
        self.arrive("H3")
        self.settled.add("H2")                               # 在问的那张在别处处理掉了：点【继续】，这一步没有别的话
        with mock.patch.object(save, "_save", side_effect=lambda name, cancel=False: (
                self.pushed.append(name) or {"saved": True}, {"type": "text", "text": "Saved"})), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            ask.step("U1", "a=cowork_item&v=more&n=1", "tok")
        self.assertEqual(self.pushed, ["H1"])                # 就此保存，停在它上面；H3 还排着
        self.assertEqual([row["name"] for row in self.payload()["tickets"]["queue"]], ["H3"])

    def test_a_ticket_arriving_meanwhile_gives_the_queued_save_its_card(self):
        self.busy_save()
        self.backend.docs["H1"] = []
        self.settled.add("H2")
        self.arrive("H3")                                    # 识别完那一步不替人保存：两张都出卡
        self.assertEqual([row.get("card") for row in self.sent[-1]], ["H1", "H3"])
        self.assertEqual(self.pushed, [])
        self.assertIsNone(getattr(ask.frappe.local, ask.SAVING, None))

    def test_save_with_a_choice_still_open_asks_it_in_line_and_saves_once_answered(self):
        self.arrive("H1")                                   # 出卡时没有题
        self.backend.docs = {"H1": [PAY_OPEN]}              # 出卡以后才有一道要人选的（例如另一张刚改了记住的）
        self.save_card()
        self.assertEqual(self.labels(), ["Cash", "Credit", "Cancel"])   # 已有的那道题，不是「需要选择」+【编辑】
        self.assertEqual(self.pushed, [])
        self.assertTrue(self.payload()["tickets"]["current"]["save"])
        with mock.patch.object(save, "_save", side_effect=lambda name, cancel=False: (
                self.pushed.append(name) or {"saved": True}, {"type": "text", "text": "Saved"})), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            self.tap("Cash")
        self.assertEqual(self.pushed, ["H1"])                # 答完照卡片「保存」存，不再出卡、不用再点
        self.assertEqual(self.sent[-1], [{"type": "text", "text": "Saved"}])
        self.assertIsNone(self.payload()["tickets"]["current"])
        self.assertIsNone(getattr(ask.frappe.local, ask.SAVING, None))

    def test_a_save_that_still_needs_a_choice_after_the_answers_says_so_with_edit_instead_of_asking_again(self):
        # 审查（12-25）：问完以后那一次保存仍判出要人选（LINE 问不出来的），照旧回「需要选择」+【编辑】，不再从头问一遍（同 ERP）
        self.arrive("H1")
        self.backend.docs = {"H1": [PAY_OPEN]}
        self.save_card()
        stuck = lambda name, cancel=False: ({"stop": "choice_needed", "open": True}, {"type": "text", "text": "choice_needed",
                                            "quickReply": {"items": [{"action": {"label": "Edit"}}]}})
        with mock.patch.object(save, "_save", side_effect=stuck), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            self.tap("Cash")
        self.assertEqual(self.sent[-1][0]["text"], "choice_needed")
        self.assertIsNone(self.payload()["tickets"]["current"])

    def test_a_save_question_taken_up_again_after_the_session_ran_out_ends_with_its_card_not_a_silent_save(self):
        # 审查（12-25 两轮）：会话过期后从名单接回来的，按普通票问完出卡（人再点一次保存）；不在排队那一步悄悄存、也不丢卡
        self.arrive("H1")
        self.backend.docs = {"H1": [PAY_OPEN]}
        self.save_card()
        self.store.pop("U1")                                 # 会话过期
        ask.step("U1", "a=cowork_item&v=more&n=1", "tok")   # 点【继续】：从名单接回来重新问
        self.tap("Cash")
        self.assertEqual(self.pushed, [])
        self.assertEqual(self.cards_sent()[-1]["card"], "H1")
        self.assertIsNone(getattr(ask.frappe.local, ask.SAVING, None))

    def test_asking_on_save_clears_stale_asking_and_other_copies_of_the_ticket(self):
        # 审查（12-25）：残留的提问状态先清掉（同 `_run`）；这张在等读取 / 排队里的副本拿掉，问完存了不再出卡
        self.arrive("H1")
        self.backend.docs = {"H9": [PAY_OPEN]}
        self.arrive("H9")                                   # 另一张开始问……
        payload = self.payload()
        self.assertTrue(line_ask.asking(payload))
        payload["tickets"]["current"] = None                # ……之后它没了（上一张出错），出题器里留着它的题
        payload["tickets"]["reading"] = [{"name": "H1", "card": {}, "answers": [], "read_at": 0}]
        payload["tickets"]["queue"] = [{"name": "H1", "card": {}, "answers": []}]
        self.store["U1"]["payload"] = payload
        self.backend.docs = {"H1": [PAY_OPEN]}
        self.save_card()
        self.assertEqual(self.labels(), ["Cash", "Credit", "Cancel"])
        self.assertIn("H1", self.last()["text"])            # 问的是这张的题，不是残留的那张
        state = self.payload()["tickets"]
        self.assertEqual((state["reading"], state["current"]["name"]), ([], "H1"))
        self.assertNotIn("H1", [row["name"] for row in state["queue"]])   # 被打断的 H9 照常从名单接回来排着

    def test_a_choice_found_after_the_chart_is_read_is_asked_with_the_waiting_reply(self):
        # 审查（12-25）：保存时在等科目表，读好以后判出要人选：续办（`save.resume`）回那道题（用等着的那张回复令牌），不回「需要选择」+【编辑】
        self.arrive("H1")
        self.backend.docs = {"H1": [PAY_OPEN]}
        with mock.patch.object(save, "_outcome", return_value=False), \
                mock.patch.object(save, "_save", side_effect=lambda name, cancel=False: (
                    {"stop": "choice_needed", "open": True}, {"type": "text", "text": "choice_needed"})), \
                mock.patch.object(ask, "_card_of", return_value={"target": "Express"}):
            asked = save.resume("H1", "U1")
        self.assertEqual(self.labels(asked[-1]), ["Cash", "Credit", "Cancel"])
        self.assertTrue(self.payload()["tickets"]["current"]["save"])

    def test_a_push_that_stopped_for_a_choice_asks_it_instead_of_saying_failed(self):
        """12-27 三星 D-138：推 MR.ERP 遇到同名客户停下，原来回「失败 · …相似客户」，再点一次「保存」才出题。应有：结果直接换成那道题，答完
        照「保存」再推；正在答别的票先回这句、题排在后面；LINE 里问不出的、不是要人选的照旧回原因 +【编辑】。"""
        from pearnly_cowork.push.application import card_save

        failed = {"type": "text", "text": "Failed"}
        self.arrive("H1")
        found = {"status": "failed", "docnum": "", "reason": "x", "choice": True}
        with mock.patch.object(card_save, "outcome", side_effect=lambda _name: dict(found)), mock.patch.object(save, "_outcome", return_value=failed), \
                mock.patch.object(ask, "_card_of", return_value={"target": "MR.ERP"}):
            self.assertEqual(save.resume("H1", "U1"), [failed])                # 没有题可问
            self.backend.docs = {"H1": [PAY_OPEN]}
            self.assertEqual(save.resume("H1"), [failed])                      # 不知道问谁
            for told in (save.resume, save.owed):
                asked = told("H1", "U1")
                self.assertEqual(self.labels(asked[-1]), ["Cash", "Credit", "Cancel"], told)
            found.pop("choice")
            self.assertEqual(save.resume("H1", "U1"), [failed])
        # 推送当场就停下、没有等回执的（审查 12-27）：点「保存」这一次就出题
        found["choice"] = True
        with mock.patch.object(card_save, "outcome", side_effect=lambda _name: dict(found)), mock.patch.object(save, "_save", return_value=({"stop": "x"}, failed)), \
                mock.patch.object(save, "_line_user", return_value="U1"), mock.patch.object(ask, "_card_of", return_value={"target": "MR.ERP"}), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            save.reply("H1", "tok")
            self.assertEqual(self.labels(self.sent[-1][-1]), ["Cash", "Credit", "Cancel"])
            asked = self.sent[-1]
            save.reply("H1", "tok", ask=False)
            self.assertEqual(self.sent[-1], [failed])
        found.pop("choice")
        self.pushed = []
        self.tap_saving("Credit", asked[-1])
        self.assertEqual(self.pushed, ["H1"])
        self.backend.docs = {"H2": [dict(PAY_OPEN, subject="purchase|2")], "H1": [dict(PAY_OPEN, subject="purchase|3")]}
        self.arrive("H2")
        found["choice"] = True
        with mock.patch.object(card_save, "outcome", side_effect=lambda _name: dict(found)), mock.patch.object(save, "_outcome", return_value=failed), \
                mock.patch.object(ask, "_card_of", return_value={"target": "MR.ERP"}):
            self.assertEqual(save.resume("H1", "U1"), [failed])
        state = self.payload()["tickets"]
        self.assertEqual((state["current"]["name"], [row["name"] for row in state["queue"]]), ("H2", ["H1"]))

    def test_view_result_pushes_again_once_the_question_was_answered_elsewhere(self):
        """D-151：题在网页上答过了、票还停在「要人选」：点【查看结果】照「保存」接着推；还差题的照旧出题，在等电脑的、别的失败照旧回原因。"""
        from pearnly_cowork.push.application import card_save

        failed, found, saved = {"type": "text", "text": "Failed"}, {"status": "failed", "docnum": "", "reason": "x", "choice": True}, []
        self.arrive("H1")
        with mock.patch.object(card_save, "outcome", side_effect=lambda _name: dict(found)), mock.patch.object(save, "_outcome", return_value=failed), \
                mock.patch.object(save, "reply", side_effect=lambda name, token: saved.append(name)), mock.patch.object(save, "_line_user", return_value="U1"), \
                mock.patch.object(ask, "_card_of", return_value={"target": "MR.ERP"}), mock.patch("pearnly_core.line_ui.receipt.drop_owed"), \
                mock.patch.object(save.frappe, "db", mock.Mock(get_value=lambda *a, **k: "u"), create=True), mock.patch.object(save.frappe, "session", mock.Mock(user="u"), create=True), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            self.backend.docs = {"H1": [PAY_OPEN]}
            save.show("H1", "tok")
            self.assertEqual((self.labels(self.sent[-1][-1]), saved), (["Cash", "Credit", "Cancel"], []))
            self.backend.docs = {"H1": []}
            save.show("H1", "tok")
            self.assertEqual(saved, ["H1"])
            found.pop("choice")
            save.show("H1", "tok")
            self.assertEqual((self.sent[-1], saved), ([failed], ["H1"]))

    def test_the_card_of_a_save_question_is_worked_out_from_the_record(self):
        from pearnly_cowork.push.application import line_items

        record = {"intake_target": "mrerp", "pages": json.dumps([{"fields": {"direction": "purchase", "payment_method": "credit"}}])}
        with mock.patch("pearnly_cowork.history.storage.read", return_value=record):
            head = line_items.card_head("H1")
        self.assertEqual(head, {"target": "mrerp", "direction": "purchase", "payment": "credit"})
        with mock.patch.object(items, "_side", side_effect=lambda name: (lambda history: head) if name == "card_head" else None), \
                mock.patch.object(flow, "_", side_effect=lambda text, *a, **k: text):
            self.assertEqual(ask._card_of("H1"), {"direction": "purchase", "target": "MR.ERP", "mode": "Credit"})

    def test_save_that_line_cannot_ask_still_says_choice_needed_with_edit(self):
        self.arrive("H1")
        before = json.loads(json.dumps(self.payload()))
        with mock.patch.object(save, "_save", side_effect=lambda name, cancel=False: (
                {"stop": "choice_needed", "open": True}, {"type": "text", "text": "choice_needed",
                                                         "quickReply": {"items": [{"action": {"label": "Edit"}}]}})), \
                mock.patch.object(save, "_line_user", return_value="U1"), \
                mock.patch.object(ask, "_card_of", return_value={"target": "Express"}), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            save.reply("H1", "tok")                         # 判定替身里没有题：出卡前那套问不出
        self.assertEqual(self.sent[-1][0]["text"], "choice_needed")
        self.assertEqual(self.labels(self.sent[-1][0]), ["Edit"])
        self.assertEqual(self.payload(), before)            # 会话不动

    def test_cancel_on_the_question_drops_the_ticket_as_before(self):
        self.arrive("H1")
        self.backend.docs = {"H1": [PAY_OPEN]}
        self.save_card()
        self.tap("Cancel")
        self.assertEqual((self.dropped, self.pushed), (["H1"], []))

    def test_a_ticket_settled_elsewhere_takes_its_open_question_with_it(self):
        # D-120（12-26 三星，ERP 同一处）：出了题不答，往上在卡片上点「取消」、或在网页上推掉：题不留着，后来的票不排在它后面
        self.arrive("H1")
        self.backend.docs = {"H1": [PAY_OPEN]}
        self.save_card()
        question = self.last()
        self.settled.add("H1")
        self.assertEqual(ask.with_question("U1", [{"type": "text", "text": "Cancelled"}]), [{"type": "text", "text": "Cancelled"}])
        self.tap("Cash", question)                           # 旧按钮：回已失效，不再带着那道题
        self.assertEqual([row["text"] for row in self.sent[-1]], ["This option is no longer current"])
        self.assertEqual((self.pushed, self.backend.records), ([], []))
        self.arrive("H2")
        self.assertEqual(self.last()["card"], "H2")
        self.assertIsNone(self.payload()["tickets"]["current"])

    def test_a_late_answer_tells_what_became_of_a_ticket_sent_from_the_web(self):
        # 12-28 三星：网页先答完推出去，LINE 晚一步点原来的选项，说「已失效」人会以为没存（D-186 的 Cowork 一半）
        for status, said in (("success", "Succeeded · RR1"), ("pending", "Entering")):
            for queued in (True, False):
                with self.subTest(status=status, queued=queued):
                    self.store.clear(); self.settled.clear(); self.status.clear()
                    self.backend.docs = {"H1": [PAY_OPEN]}
                    self.arrive("H1", *(["H2"] if queued else []))   # H2 排在 H1 的题后面
                    question = self.last()
                    self.settled.add("H1"); self.status["H1"] = status
                    self.assertFalse(self.type("1"))         # 打的数字同时是菜单卡上的编号：不当成答题
                    self.tap("Cash", question)
                    self.assertEqual(self.sent[-1][0]["text"], said)
                    self.assertEqual([row.get("card") for row in self.sent[-1][1:]], ["H2"] if queued else [])   # 接着出排着的
                    self.assertEqual("quickReply" in self.sent[-1][0], status == "pending" and not queued)
                    self.assertEqual(self.backend.records, [])
                    self.assertIsNone(self.payload()["tickets"]["current"])

    def test_a_late_item_answer_tells_it_too_but_only_for_that_ticket(self):
        self.rows["H1"] = [{"kind": "item", "subject": "s", "label": "New thing"}]
        self.arrive("H1")
        question = self.last()
        self.settled.add("H1"); self.status["H1"] = "success"
        data = question["quickReply"]["items"][0]["action"]["data"]
        kept = json.loads(json.dumps(self.store))
        ask.step("U1", data.replace("H1", "H0"), "tok")      # 更早那张的按钮：照旧已失效
        self.assertEqual(self.sent[-1][0]["text"], "This option is no longer current")
        self.store.clear(); self.store.update(kept)
        ask.step("U1", data, "tok")
        self.assertEqual([row["text"] for row in self.sent[-1]], ["Succeeded · RR1"])

    def test_the_next_ticket_comes_out_when_the_one_being_asked_was_settled_elsewhere(self):
        self.backend.docs = {"H1": [PAY_OPEN]}
        self.arrive("H1")
        self.arrive("H2")                                    # 排在 H1 的题后面
        self.settled.add("H1")
        self.arrive("H3")
        self.assertEqual([row["card"] for row in self.sent[-1]], ["H2", "H3"])

    def test_a_save_question_finished_by_typing_also_saves(self):
        self.arrive("H1")
        self.backend.docs = {"H1": [PAY_OPEN]}
        self.save_card()
        with mock.patch.object(save, "_save", side_effect=lambda name, cancel=False: (
                self.pushed.append(name) or {"saved": True}, {"type": "text", "text": "Saved"})), \
                mock.patch("pearnly_core.line.reply", side_effect=lambda token, messages: self.sent.append(messages) or True):
            self.assertTrue(self.type("1"))                 # 打编号答
        self.assertEqual(self.pushed, ["H1"])

    # ── 边界 ──

    def test_line_reaches_assistant_only_through_line_ticket(self):
        """架构登记 line → assistant（11-19）只为出卡前的提问：line 域只许导入 `assistant.precheck_source`、只调它的 `line_ticket`。"""
        import ast

        base = root / "apps" / "pearnly_cowork" / "pearnly_cowork" / "line"
        found = set()
        for path in base.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("pearnly_cowork.assistant"):
                    found |= {(node.module, alias.name) for alias in node.names}
                elif isinstance(node, ast.Import):
                    found |= {(alias.name, "") for alias in node.names if alias.name.startswith("pearnly_cowork.assistant")}
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "precheck_source":
                    found.add(("precheck_source.", node.attr))
        self.assertEqual(found, {("pearnly_cowork.assistant", "precheck_source"), ("precheck_source.", "line_ticket")})


if __name__ == "__main__":
    unittest.main()
