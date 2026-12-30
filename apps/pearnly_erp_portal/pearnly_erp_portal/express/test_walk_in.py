"""「选择客户」里直接点现金客户（`express.walk_in`，用户 12-28 D-199）：收单的「客户」题、CC 卡的暂答、LINE 上传前的「选择客户」。

在锁定的 Frappe 运行时里跑（候选离线车道）；不连库，账套资料与记住的选择换成替身。"""
import json
import unittest
from unittest.mock import Mock, patch

import frappe

from pearnly_core.express_rules.push import choices as rules
from pearnly_erp_portal.express import choices, facts, masters, operator, walk_in
from pearnly_erp_portal.express.test_operator_intake import Base
from pearnly_erp_portal.integrations import line_flow

BOOK = {"key": "K"}
REAL = masters.party_values  # 字段照真的算：替身盖住过一次（要先过 `contracts.party`）
SUBJECT = "sales|walkin|K"
TWO = [{"code": "C-1", "name": "Somchai"}, {"code": "K-1", "name": "ขายสด"}, {"code": "K-2", "name": "ลูกค้าเงินสด"}]
FACE = {"document_type": "tax_invoice", "doc_no": "IV-1", "doc_date": "2026-12-28", "buyer_name": "", "buyer_tax_id": ""}
CASH = [("@any:K-1", "K-1"), ("@any:K-2", "K-2")]
ONLY = [("@any", "")]
LOOKS = {"code": "A-1", "name": "บริษัท เงินสดทันใจ จำกัด"}  # 一家真客户，名称里有「เงินสด」


class Deadlock(Exception):
    """1213：不借 ``frappe`` 的那个，几个模块一起跑时它可能被别的用例换掉。"""


class WalkIn(Base):
    def setUp(self):
        super().setUp()
        self.customers, self.kept, self.made, self.placeholder = TWO, {}, {}, "散客"
        self.enterContext(patch("pearnly_erp_portal.express.facts.load", side_effect=lambda key: None if self.customers is None else {"customers": self.customers}))
        self.enterContext(patch("pearnly_erp_portal.express.facts.reported", side_effect=lambda data: {"reported_customers": data["customers"]}))
        self.enterContext(patch.object(choices, "chosen", side_effect=lambda company, kind, subject, book=None: self.kept.get((kind, subject), "")))
        self.enterContext(patch.object(choices, "remember", side_effect=lambda company, kind, subject, value, label="", book=None: self.kept.update({(kind, subject): value})))
        self.enterContext(patch("pearnly_erp_portal.integrations.line_items._book", side_effect=lambda doc, result: BOOK))
        self.enterContext(patch("pearnly_erp_portal.integrations.intake._fallback_name", side_effect=lambda direction: self.placeholder))
        # ERP 客户档：认领按编码，同一个编码同一条
        self.enterContext(patch.object(masters, "party_values", side_effect=lambda doctype, company, item: {**REAL(doctype, company, item)}))
        self.enterContext(patch.object(masters, "_claimed", side_effect=lambda doctype, company, code, values: self.made.get(code)))
        self.enterContext(patch.object(masters, "claim", side_effect=lambda doctype, company, book, values: self.made.setdefault(values["express_code"], "CUS-" + values["express_code"])))
        self.doc = frappe._dict(name="LI-1", direction="sales", party="@doc", company="CO-1", is_paid=1, payment_method="cash", source="line",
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

    def test_a_customer_table_with_unreadable_rows_is_not_taken_as_having_no_cash_customer(self):
        """读回资料的真形状（`masters._land` 把 meta 存在 read_meta 里）：有读坏的行时不自动用 เงินสด。"""
        for meta, sure in (({}, True), ({"bad_rows": {"STMAS": 3}}, True), ({"bad_rows": {"ARMAS": 1}}, False)):
            config = facts._reported({"customers": [{"code": "C-1", "name": "Somchai", "cash": "0"}], facts.READ_META: meta})
            self.assertEqual(rules._no_walk_in(config, []), sure, meta)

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
        """三审 12-28：ERP 里还没有这个档时，原来按「散客」判、交上去按认领的那个档算，按对方记的题键对不上，整批被拒。判定与提交用同一份字段。"""
        from pearnly_erp_portal.integrations import intake
        from pearnly_erp_portal.sales import entry

        ask = lambda value: operator.assume_on("CO-1", self.doc, [{"kind": "party", "subject": "erp-intake:LI-1:customer", "value": value}])  # noqa: E731
        given, taken, _lines = ask("@any:K-2")
        self.assertEqual((given, taken, self.doc.party), (None, {("party", "erp-intake:LI-1:customer")}, "@any"))
        self.assertEqual((self.kept, self.made), ({}, {}))  # 暂答不记、不建档
        with patch.object(intake, "_ticket_units", side_effect=lambda lines, *where: lines), patch.object(intake, "_file_name", return_value=""), \
                patch.object(intake, "_place", return_value={}), patch.object(intake.line_items, "received", return_value=None):
            payload = intake.build_payload(self.doc)
        row = entry.submitted_customer(payload, "CO-1")
        self.assertEqual((payload["buyer_name"], row.express_code, row.customer_name), ("ลูกค้าเงินสด", "K-2", "ลูกค้าเงินสด"))
        self.made["K-2"] = "CUS-K-2"
        given, taken, _lines = ask("@any:K-2")
        self.assertEqual((given, self.doc.party, self.doc.assumed_customer), (None, "CUS-K-2", None))
        self.doc.party = "@doc"
        with patch.object(operator, "_own_customer", return_value=False):
            self.assertEqual((ask("@any:C-1")[1], self.doc.party), (set(), "@doc"))

    def test_the_line_step_before_the_upload_offers_the_same(self):
        payload = {"company": "CO-1", "direction": "sales", "entry": "upload", "offered": {"party": ["CUS-9"], "typed": "x"}}
        with patch("pearnly_erp_portal.express.book_match.book_for", return_value=BOOK), patch.object(line_flow, "recent_parties", return_value=[]), \
                patch.object(line_flow, "_", side_effect=lambda text: text), patch.object(line_flow, "nowdate", return_value="2026-12-28"), \
                patch.object(line_flow, "company_line", return_value="Co"):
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
            chosen = following.call_args.args[2]
            self.assertEqual((chosen["party"], following.call_args.kwargs["note"]), ("@any:K-2", "K-2 ลูกค้าเงินสด"))
            self.assertIn("K-2 ลูกค้าเงินสด", line_flow.summary({**chosen, "is_paid": 1}))
        self.assertEqual((self.kept, self.made), ({}, {}))  # 还没有票：什么都不记、不建档

    def test_what_was_tapped_before_the_upload_is_settled_in_the_book_the_ticket_goes_to(self):
        """三审 12-28：上传前按今天的账套认领，年初补发去年的票会把同一个编码拿到去年那本里，写给另一家客户。"""
        self.doc.doctype = "ERP LINE Intake"
        self.db.set_value = Mock()
        self.doc.party = "@any:K-2"
        walk_in.settle_intake(self.doc, FACE)
        self.assertEqual((self.doc.party, self.kept), ("CUS-K-2", {("party", SUBJECT): "K-2"}))
        self.kept.clear()
        self.customers = [{"code": "K-2", "name": "บริษัท อื่น จำกัด"}, {"code": "K-7", "name": "ขายสด"}, {"code": "K-8", "name": "ขายสด"}]  # 去年那本：同码是别家
        self.doc.party = "@any:K-2"
        walk_in.settle_intake(self.doc, FACE)
        self.assertEqual((self.doc.party, self.kept), ("@any", {}))
        self.db.set_value.reset_mock()
        for party in ("@doc", "@any", "CUS-1", ""):
            self.doc.party = party
            walk_in.settle_intake(self.doc, FACE)
            self.assertEqual(self.doc.party, party)
        self.db.set_value.assert_not_called()

    @staticmethod
    def no_site():
        """冲突重试（`transaction.conflicts`）在站外跑：它读的站点消息、锁等待换成空的。"""
        import contextlib
        from types import SimpleNamespace

        from pearnly_core.transaction import conflicts

        fake = SimpleNamespace(local=SimpleNamespace(message_log=[], flags=SimpleNamespace()), db=frappe.db, QueryDeadlockError=Deadlock,
                               QueryTimeoutError=type("Timeout", (Exception,), {}), TimestampMismatchError=type("Stale", (Exception,), {}))
        return patch.multiple(conflicts, frappe=fake, _LockWait=lambda seconds: contextlib.nullcontext(), _error_message=lambda: None, _drop_messages=lambda *a: None)

    def test_the_customer_is_claimed_and_committed_before_the_results_are_kept(self):
        """代码审查 12-28：一次传几张、几路同时识别，认领在记结果的长事务里，别的几路看不到，各建一条同编码的客户。"""
        import contextlib
        from types import SimpleNamespace

        steps = []

        @contextlib.contextmanager
        def lock(key, **_):
            steps.append(("lock", key))
            yield
            steps.append("free")

        store = SimpleNamespace(make_key=lambda key: key, lock=lock)
        self.db.commit = lambda: steps.append("commit")
        with patch("pearnly_core.execution.state.store", return_value=store), self.no_site(), \
                patch.object(masters, "claim", side_effect=lambda *a: steps.append(("claim", a[3]["express_code"])) or "CUS"):
            self.doc.party = "@any:K-2"
            walk_in.claim_ahead(self.doc, [FACE, FACE])
            self.assertEqual(steps, [("lock", "erp_walk_in_claim:CO-1:@any:K-2"), "commit", ("claim", "K-2"), ("claim", "K-2"), "commit", "free"])
            self.assertEqual((self.doc.party, self.kept), ("@any:K-2", {}))  # 只认领，记哪个档仍由记结果那一步定
            for party in ("@any", "@doc", "CUS-1"):
                self.doc.party = party
                walk_in.claim_ahead(self.doc, [FACE])
        self.assertEqual(len(steps), 6)

    def test_a_collision_while_claiming_ahead_does_not_void_the_paid_recognition(self):
        """独立审查 12-28：提前认领原来在冲突重试外面，撞上死锁整张收单判失败、要用户重发重扣费。撞上就重来，用尽交给记结果那段再认。"""
        import contextlib
        from types import SimpleNamespace

        from pearnly_core.transaction import conflicts

        store = SimpleNamespace(make_key=lambda key: key, lock=lambda key, **_: contextlib.nullcontext())
        self.db.commit, self.db.rollback = Mock(), Mock()
        self.doc.party = "@any:K-2"
        with patch("pearnly_core.execution.state.store", return_value=store), patch("time.sleep"), self.no_site():
            for side, calls in (([Deadlock("1213"), "CUS"], 2), (Deadlock("1213"), None)):
                with patch.object(masters, "claim", side_effect=side) as claim:
                    walk_in.claim_ahead(self.doc, [FACE])  # 不抛
                self.assertTrue(claim.call_count == calls if calls else claim.call_count > 1)
        self.assertTrue(self.db.rollback.called)
        self.db.rollback.side_effect = RuntimeError("gone")
        with patch("pearnly_core.execution.state.store", return_value=store), patch("time.sleep"), self.no_site(), \
                patch.object(masters, "claim", side_effect=Deadlock("1213")), self.assertRaises(conflicts.RollbackFailed):
            walk_in.claim_ahead(self.doc, [FACE])  # 连接坏了：交给收单那边稍后再来

    def test_a_cash_customer_picked_drops_the_buyer_printed_on_the_ticket(self):
        """代码审查 12-28：上传前点了现金客户，票上印着一家公司：单上原来写着那家的名称、地址，挂的却是现金客户。同点「散客」，不用票面买方。"""
        from pearnly_erp_portal.integrations import intake

        rows = {"CUS-K": frappe._dict(customer_name="ขายสด", party_type="person", express_code="K-1"),
                "CUS-R": frappe._dict(customer_name="บริษัท เงินสดทันใจ จำกัด", party_type="company", express_code="A-1"),
                "CUS-N": frappe._dict(customer_name="ขายสด", party_type="person", express_code=None)}
        face = {**FACE, "buyer_name": "บริษัท ก จำกัด", "address": "1 ถนน"}
        self.doc.result = json.dumps(face)
        with patch.object(self.db, "get_value", side_effect=lambda doctype, name, *a, **k: rows.get(name), create=True), \
                patch.object(intake, "_ticket_units", side_effect=lambda lines, *where: lines), patch.object(intake, "_file_name", return_value=""), \
                patch.object(intake, "_place", return_value={}), patch.object(intake.line_items, "received", return_value=None):
            for party, buyer, address in (("CUS-K", "ขายสด", None), ("CUS-R", "บริษัท ก จำกัด", "1 ถนน"), ("CUS-N", "บริษัท ก จำกัด", "1 ถนน")):
                self.doc.party = party
                payload = intake._build_payload(self.doc, face)
                self.assertEqual((payload["customer"], payload["buyer_name"], payload.get("address")), (party, buyer, address))

    def test_a_tapped_cash_customer_still_counts_when_nothing_is_left_to_choose(self):
        """代码审查 12-28：出卡以后账套里多了编码「เงินสด」、不用再挑了，原来整张卡「请求无效」。点的就是它，照记这张；散客记到哪不改。"""
        self.customers = [*TWO, {"code": "เงินสด", "name": "เงินสด"}]
        self.assertEqual((self.answer("@any:K-1"), self.kept), ("CUS-K-1", {}))

    def test_an_answer_handed_in_with_an_operator_batch_wins_too(self):
        with patch.object(operator, "_submit", side_effect=lambda *args: walk_in._ANSWERED.get()):
            self.assertEqual(operator.submit("CO-1", [], {}, "", {"I:LI-2": [{"subject": SUBJECT, "value": "K-2"}]}), {SUBJECT})
        self.assertEqual(walk_in._ANSWERED.get(), frozenset())

    def test_a_customer_only_the_last_receipt_brought_back_can_be_tapped(self):
        new = {"code": "K-9", "name": "Cash"}
        with patch("pearnly_erp_portal.express.facts.reported", side_effect=lambda data: {"reported_customers": [*data["customers"], new]}):
            self.assertEqual(self.answer("@any:K-9"), "CUS-K-9")

    def test_the_prefix_is_the_walk_in_option(self):
        self.assertEqual((walk_in.FALLBACK, walk_in.PREFIX), (line_flow.FALLBACK, line_flow.FALLBACK + ":"))


del Base

if __name__ == "__main__":
    unittest.main()
