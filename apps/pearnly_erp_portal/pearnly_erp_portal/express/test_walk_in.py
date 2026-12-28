"""「选择客户」里直接点现金客户（`express.walk_in`，用户 12-28 D-199）：收单的「客户」题、CC 卡的暂答、LINE 上传前的「选择客户」。

在锁定的 Frappe 运行时里跑（候选离线车道）；不连库，账套资料与记住的选择换成替身。"""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import frappe

from pearnly_erp_portal.express import choices, operator, walk_in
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
        self.customers, self.kept = TWO, {}
        self.enterContext(patch("pearnly_erp_portal.express.facts.load", side_effect=lambda key: None if self.customers is None else {"customers": self.customers}))
        self.enterContext(patch("pearnly_erp_portal.express.facts.reported", side_effect=lambda data: {"reported_customers": data["customers"]}))
        self.enterContext(patch.object(choices, "chosen", side_effect=lambda company, kind, subject: self.kept.get((kind, subject), "")))
        self.enterContext(patch.object(choices, "remember", side_effect=lambda company, kind, subject, value, label="": self.kept.update({(kind, subject): value})))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_items._book", side_effect=lambda doc, result: BOOK))
        self.doc = SimpleNamespace(name="LI-1", direction="sales", party="@doc", company="CO-1", is_paid=1, payment_method="cash", source="line",
                                   line_choices=json.dumps({"lines": [], "payment_decided": True}), result=json.dumps(FACE), session_id="")

    def question(self):
        return next(item for item in operator.intake_items("CO-1", self.doc, FACE) if item["kind"] == "party")

    def offered(self):
        return [(row["code"], row["ref"]) for row in self.question()["options"]]

    def test_several_cash_customers_are_offered_instead_of_walk_in(self):
        self.assertEqual(self.offered(), CASH)
        self.kept[("party", SUBJECT)] = "K-2"
        self.assertEqual(self.offered(), ONLY)  # 已记住：点「散客」就完
        self.kept.clear()
        for customers in (TWO[:2], TWO[:1], [], None):  # 唯一一个、一个都没有（自动新建）、客户表没读回
            self.customers = customers
            self.assertEqual(self.offered(), ONLY, customers)
        with patch("pearnly_erp_portal.integrations.line_items._book", return_value=None):  # 接 MR.ERP、选不出账套
            self.assertEqual(self.offered(), ONLY)

    def test_walk_in_stays_next_to_names_that_only_look_like_it_and_when_there_are_too_many(self):
        self.customers = [LOOKS]
        self.assertEqual(self.offered(), [("@any:A-1", "A-1"), *ONLY])
        self.customers = [LOOKS, {"code": "G-9", "name": "ลูกค้าทั่วไป"}]
        self.assertEqual(self.offered(), [("@any:G-9", "G-9"), ("@any:A-1", "A-1"), *ONLY])
        self.customers = [{"code": f"K-{index:02d}", "name": "ขายสด"} for index in range(12)]
        self.assertEqual((len(self.offered()), self.offered()[-1]), (walk_in.SHOWN + 1, ONLY[0]))

    def answer(self, value, name="LI-1"):
        self.doc.name, self.doc.line_choices = name, json.dumps({"lines": []})
        with patch.object(frappe, "get_doc", return_value=self.doc, create=True), patch.object(self.db, "set_value", create=True) as written, \
                patch.object(operator, "_own_customer", side_effect=lambda company, value: value in ("@any", "CUS-1")):
            operator.apply_intake_answers("CO-1", name, [{"kind": "party", "subject": f"erp-intake:{name}:customer", "value": value}])
        return written.call_args.args[2]["party"]

    def test_each_ticket_keeps_its_own_and_only_the_first_settles_the_account_set(self):
        """独立审查 12-28：同一张卡上两张票点了不同的现金客户，原来都写到后点的那个。"""
        self.assertEqual([self.answer("@any:K-1", "LI-1"), self.answer("@any:K-2", "LI-2")], ["@any", "@any"])
        self.assertEqual(self.kept, {("party", "sales|walkin|doc:LI-1"): "K-1", ("party", SUBJECT): "K-1", ("party", "sales|walkin|doc:LI-2"): "K-2"})
        walk_in.carry("CO-1", "LI-2", "RE-7")  # 提交成单据：换成单据的键
        self.assertEqual(self.kept[("party", "sales|walkin|doc:RE-7")], "K-2")
        walk_in.carry("CO-1", "LI-3", "RE-8")
        self.assertNotIn(("party", "sales|walkin|doc:RE-8"), self.kept)

    def test_a_name_that_only_looks_like_a_cash_customer_is_for_this_ticket_only(self):
        self.customers = [*TWO, LOOKS][:1] + [LOOKS]
        self.assertEqual((self.answer("@any:A-1"), self.kept), ("@any", {("party", "sales|walkin|doc:LI-1"): "A-1"}))

    def test_other_answers_settle_nothing(self):
        for value in ("CUS-1", "@any"):  # 普通客户、「散客」：只管这一张，不记散客档
            self.assertEqual((self.answer(value), self.kept), (value, {}))
        for value in ("@any:C-1", "@any:NOPE", "@any:"):  # 不是散客档的硬答：拒，什么都不记
            with self.assertRaises(frappe.ValidationError):
                self.answer(value)
        self.assertEqual(self.kept, {})

    def test_the_card_judges_with_the_tapped_cash_customer_before_it_is_handed_in(self):
        ask = lambda value: operator.assume_on("CO-1", self.doc, [{"kind": "party", "subject": "erp-intake:LI-1:customer", "value": value}])  # noqa: E731
        given, taken, _lines = ask("@any:K-2")
        self.assertEqual((given, taken, self.doc.party), ({"party": {"sales|walkin|doc:LI-1": "K-2"}}, {("party", "erp-intake:LI-1:customer")}, "@any"))
        self.assertEqual(self.kept, {})  # 暂答不记
        self.doc.party = "@doc"
        with patch.object(operator, "_own_customer", return_value=False):
            self.assertEqual((ask("@any:C-1")[1], self.doc.party), (set(), "@doc"))

    def test_the_line_step_before_the_upload_offers_the_same(self):
        payload = {"company": "CO-1", "direction": "sales", "entry": "upload"}
        with patch("pearnly_erp_portal.express.book_match.book_for", return_value=BOOK), patch.object(line_flow, "recent_parties", return_value=[]), \
                patch.object(line_flow, "_", side_effect=lambda text: text), patch.object(line_flow, "nowdate", return_value="2026-12-28"):
            offered = lambda **more: [key for key, _label in line_flow._options("party", {**payload, **more}, "u")]  # noqa: E731
            self.assertEqual(offered(), ["@doc", "@any:K-1", "@any:K-2"])
            self.assertEqual(offered(direction="purchase"), ["@doc", "@any"])
            self.customers = [*TWO, LOOKS]
            self.assertEqual(offered(), ["@doc", "@any:K-1", "@any:K-2"])  # 有标准的，只是像的本来就不算
            self.customers = [LOOKS]
            self.assertEqual(offered(), ["@doc", "@any"])  # 还没有票：不列只是像的
            self.customers = TWO
            with patch.object(line_flow, "choices", return_value=dict(payload)), patch.object(line_flow, "_next") as again:
                line_flow.answer("U1", "u", "a=erp&s=party&v=%40any%3AGONE", "t")  # 旧按钮：照此刻的选项再问一次
            self.assertEqual(again.call_args.kwargs["note"], "This option is no longer current")
            with patch.object(line_flow, "choices", return_value=dict(payload)), patch.object(line_flow, "_next") as following:
                line_flow.search("U1", "u", "3", "t")  # 打序号：下一问第一行写着选的是谁
            self.assertEqual((following.call_args.args[2]["party"], following.call_args.kwargs["note"]), ("@any", "K-2 ลูกค้าเงินสด"))
            self.assertEqual((self.kept, offered()), ({("party", SUBJECT): "K-2"}, ["@doc", "@any"]))
            with patch("pearnly_erp_portal.access.guard.has", return_value=False), self.assertRaises(frappe.ValidationError):
                line_flow._take(payload, "party", "@any:K-1", "u")

    def test_the_prefix_is_the_walk_in_option(self):
        self.assertEqual((walk_in.FALLBACK, walk_in.PREFIX), (line_flow.FALLBACK, line_flow.FALLBACK + ":"))


del Base

if __name__ == "__main__":
    unittest.main()
