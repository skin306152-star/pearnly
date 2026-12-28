"""「选择客户」里直接点现金客户（`express.walk_in`，用户 12-28 D-199）：收单的「客户」题、CC 卡的暂答、LINE 上传前的「选择客户」。

在锁定的 Frappe 运行时里跑（候选离线车道）；不连库，账套资料与记住的选择换成替身。"""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import frappe

from pearnly_erp_portal.express import choices, masters, operator, walk_in
from pearnly_erp_portal.express.test_operator_intake import Base
from pearnly_erp_portal.integrations import line_flow

BOOK = {"key": "K"}
SUBJECT = "sales|walkin|K"
TWO = [{"code": "C-1", "name": "Somchai"}, {"code": "K-1", "name": "ขายสด"}, {"code": "K-2", "name": "ลูกค้าเงินสด"}]
FACE = {"document_type": "tax_invoice", "doc_no": "IV-1", "doc_date": "2026-12-28", "buyer_name": "", "buyer_tax_id": ""}
CASH = [("@any:K-1", "K-1"), ("@any:K-2", "K-2")]
ONLY = [("@any", "")]
LOOKS = {"code": "A-1", "name": "บริษัท เงินสดทันใจ จำกัด"}  # 一家真客户，名称里有「เงินสด」


class WalkIn(Base):
    def setUp(self):
        super().setUp()
        self.customers, self.kept, self.made, self.placeholder = TWO, {}, {}, "散客"
        self.enterContext(patch("pearnly_erp_portal.express.facts.load", side_effect=lambda key: None if self.customers is None else {"customers": self.customers}))
        self.enterContext(patch("pearnly_erp_portal.express.facts.reported", side_effect=lambda data: {"reported_customers": data["customers"]}))
        self.enterContext(patch.object(choices, "chosen", side_effect=lambda company, kind, subject: self.kept.get((kind, subject), "")))
        self.enterContext(patch.object(choices, "remember", side_effect=lambda company, kind, subject, value, label="": self.kept.update({(kind, subject): value})))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_items._book", side_effect=lambda doc, result: BOOK))
        self.enterContext(patch("pearnly_erp_portal.integrations.intake._fallback_name", side_effect=lambda direction: self.placeholder))
        # ERP 客户档：认领按编码，同一个编码同一条
        self.enterContext(patch.object(masters, "party_values", side_effect=lambda doctype, company, raw: {"express_code": raw["code"]}))
        self.enterContext(patch.object(masters, "_claimed", side_effect=lambda doctype, company, code, values: self.made.get(code)))
        self.enterContext(patch.object(masters, "claim", side_effect=lambda doctype, company, book, values: self.made.setdefault(values["express_code"], "CUS-" + values["express_code"])))
        self.doc = SimpleNamespace(name="LI-1", direction="sales", party="@doc", company="CO-1", is_paid=1, payment_method="cash", source="line",
                                   line_choices=json.dumps({"lines": [], "payment_decided": True}), result=json.dumps(FACE), session_id="")

    def offered(self):
        item = next(item for item in operator.intake_items("CO-1", self.doc, FACE) if item["kind"] == "party")
        return [(row["code"], row["ref"]) for row in item["options"]]

    def test_several_cash_customers_are_offered_instead_of_walk_in(self):
        self.assertEqual(self.offered(), CASH)
        self.kept[("party", SUBJECT)] = "K-2"
        self.assertEqual(self.offered(), ONLY)  # 已记住：点「散客」就完
        self.kept.clear()
        for customers in (TWO[:2], TWO[:1], [], None, [LOOKS]):  # 唯一一个、一个都没有（自动新建）、客户表没读回、只有名称像的
            self.customers = customers
            self.assertEqual(self.offered(), ONLY, customers)
        self.customers = [*TWO, {"code": "G-9", "name": "ลูกค้าทั่วไป"}]
        self.assertEqual(self.offered(), CASH)
        self.placeholder = "ลูกค้าทั่วไป"  # 泰文站：散客单上写的就是它，本来就记到 G-9
        self.assertEqual(self.offered(), ONLY)
        with patch("pearnly_erp_portal.integrations.line_items._book", return_value=None):  # 接 MR.ERP、选不出账套
            self.assertEqual(self.offered(), ONLY)

    def test_walk_in_stays_when_something_else_could_be_meant_or_there_are_too_many(self):
        self.customers = [LOOKS, {"code": "G-9", "name": "ลูกค้าทั่วไป"}]
        self.assertEqual(self.offered(), [("@any:G-9", "G-9"), *ONLY])  # 只是名称像的真公司不列
        self.customers = [{"code": f"K-{index:02d}", "name": "ขายสด"} for index in range(12)]
        self.assertEqual((len(self.offered()), self.offered()[-1]), (walk_in.SHOWN + 1, ONLY[0]))

    def answer(self, value, name="LI-1"):
        self.doc.name, self.doc.line_choices = name, json.dumps({"lines": []})
        with patch.object(frappe, "get_doc", return_value=self.doc, create=True), patch.object(self.db, "set_value", create=True) as written, \
                patch.object(operator, "_own_customer", side_effect=lambda company, value: value in ("@any", "CUS-1")):
            operator.apply_intake_answers("CO-1", name, [{"kind": "party", "subject": f"erp-intake:{name}:customer", "value": value}])
        return written.call_args.args[2]["party"]

    def test_the_ticket_gets_the_customer_itself_and_the_first_one_settles_the_account_set(self):
        """独立审查 12-28：同一张卡上两张票点了不同的现金客户，原来都写到后点的那个；单上按占位名认档、从编辑页提交也会丢掉点的那个。
        现在点了就是选了那个客户档，跟着单据走。"""
        self.assertEqual([self.answer("@any:K-1", "LI-1"), self.answer("@any:K-2", "LI-2")], ["CUS-K-1", "CUS-K-2"])
        self.assertEqual(self.kept, {("party", SUBJECT): "K-1"})

    def test_an_explicit_answer_on_the_same_card_is_the_one_remembered(self):
        """复审 12-28：同一张卡里收据明确答了「散客记到哪个客户档」，税票的点选不抢先记，不然那张收据的答案交不进去。"""
        with walk_in.answering({"I:LI-1": [{"subject": "erp-intake:LI-1:customer"}], "I:LI-2": [{"subject": SUBJECT, "value": "K-2"}]}):
            self.assertEqual((self.answer("@any:K-1"), self.kept), ("CUS-K-1", {}))
        self.answer("@any:K-1")
        self.assertEqual(self.kept, {("party", SUBJECT): "K-1"})

    def test_other_answers_settle_nothing(self):
        for value in ("CUS-1", "@any"):  # 普通客户、「散客」：只管这一张，不记散客档
            self.assertEqual((self.answer(value), self.kept), (value, {}))
        self.customers = [*TWO, LOOKS]
        for value in ("@any:C-1", "@any:NOPE", "@any:", "@any:A-1"):  # 不是现金客户的硬答：拒，什么都不记
            with self.assertRaises(frappe.ValidationError):
                self.answer(value)
        with patch.object(masters, "claim", return_value=None), self.assertRaises(frappe.ValidationError):  # 认领不成：不悄悄当散客
            self.answer("@any:K-1")
        self.assertEqual((self.kept, self.made), ({}, {}))

    def test_the_card_judges_with_the_tapped_cash_customer_before_it_is_handed_in(self):
        ask = lambda value: operator.assume_on("CO-1", self.doc, [{"kind": "party", "subject": "erp-intake:LI-1:customer", "value": value}])  # noqa: E731
        given, taken, _lines = ask("@any:K-2")  # ERP 里还没有这个档：先按散客、当作答了记到它，不建档
        self.assertEqual((given, taken, self.doc.party), ({"party": {SUBJECT: "K-2"}}, {("party", "erp-intake:LI-1:customer")}, "@any"))
        self.made["K-2"] = "CUS-K-2"
        given, taken, _lines = ask("@any:K-2")
        self.assertEqual((given, self.doc.party), (None, "CUS-K-2"))
        self.assertEqual(self.kept, {})  # 暂答不记
        self.doc.party = "@doc"
        with patch.object(operator, "_own_customer", return_value=False):
            self.assertEqual((ask("@any:C-1")[1], self.doc.party), (set(), "@doc"))

    def test_the_line_step_before_the_upload_offers_the_same(self):
        payload = {"company": "CO-1", "direction": "sales", "entry": "upload", "offered": {"party": ["CUS-9"], "typed": "x"}}
        with patch("pearnly_erp_portal.express.book_match.book_for", return_value=BOOK), patch.object(line_flow, "recent_parties", return_value=[]), \
                patch.object(line_flow, "_", side_effect=lambda text: text), patch.object(line_flow, "nowdate", return_value="2026-12-28"):
            offered = lambda **more: [key for key, _label in line_flow._options("party", {**payload, **more}, "u")]  # noqa: E731
            self.assertEqual(offered(), ["@doc", "@any:K-1", "@any:K-2"])
            self.assertEqual(offered(direction="purchase"), ["@doc", "@any"])
            with patch.object(line_flow, "choices", return_value=dict(payload)), patch.object(line_flow, "_next") as again:
                line_flow.answer("U1", "u", "a=erp&s=party&v=%40any%3AGONE", "t")  # 旧按钮：照此刻的选项再问一次，上次找出来的名单不再算序号
            self.assertEqual(again.call_args.kwargs["note"], "This option is no longer current")
            self.assertNotIn("offered", again.call_args.args[2])
            payload.pop("offered")
            with patch.object(line_flow, "choices", return_value=dict(payload)), patch.object(line_flow, "_next") as following:
                line_flow.search("U1", "u", "3", "t")  # 打序号：下一问第一行写着选的是谁
            self.assertEqual((following.call_args.args[2]["party"], following.call_args.kwargs["note"]), ("CUS-K-2", "K-2 ลูกค้าเงินสด"))
            self.assertEqual((self.kept, offered()), ({("party", SUBJECT): "K-2"}, ["@doc", "@any"]))
            with patch("pearnly_erp_portal.access.guard.has", return_value=False), self.assertRaises(frappe.ValidationError):
                line_flow._take(payload, "party", "@any:K-1", "u")

    def test_the_prefix_is_the_walk_in_option(self):
        self.assertEqual((walk_in.FALLBACK, walk_in.PREFIX), (line_flow.FALLBACK, line_flow.FALLBACK + ":"))


del Base

if __name__ == "__main__":
    unittest.main()
