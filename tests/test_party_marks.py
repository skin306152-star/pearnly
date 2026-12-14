"""同税号几个对方档：不猜、按票面记号问一次、记住（12-14 生产错配，docs/work/2026-12-14-party-file-choice.md）。

`express_rules.push.choices.resolve` 的对方档一段：同税号只有一个档照旧；几个档时只认人确认过的对应，按票面客户编号（销项）或
分店记；没有记号的票单独问、不记；对方资料从未读回整批停。测试数据全是占位值。
"""
import unittest

from pearnly_core.express_rules.push import choices as C

TAX = "0100000000001"
SUP = "0100000000002"
CUSTOMERS = [{"code": "X-000", "name": "Customer X", "tax_id": TAX, "branch": "00000"},
             {"code": "X-001", "name": "Customer X (สาขา-Branch A)", "tax_id": TAX, "branch": "00000"},
             {"code": "X-002", "name": "Customer X (สาขา-Branch B)", "tax_id": TAX, "branch": "00000"},
             {"code": "Y-001", "name": "Customer Y", "tax_id": "0100000000003", "branch": "00000"}]
SUPPLIERS = [{"code": "S-012", "name": "Supplier S", "tax_id": SUP, "branch": "00012"},
             {"code": "S-034", "name": "Supplier S", "tax_id": SUP, "branch": "00034"}]
CONFIG = {"reported_customers": CUSTOMERS, "reported_suppliers": SUPPLIERS, "reported_products": [],
          "reported_accounts": []}


def sale(number="IV-1", **fields):
    return {"buyer_name": "Customer X (สำนักงานใหญ่)", "buyer_tax": TAX, "buyer_branch": "00000",
            "invoice_number": number, **fields}


def purchase(number="RR-1", **fields):
    return {"seller_name": "Supplier S", "seller_tax": SUP, "seller_branch": "", "invoice_number": number,
            "document_type": "tax_invoice", **fields}


def party_of(result):
    return next((item for item in result["needed"] if item["kind"] == "party"), None)


def run(fields, remembered=None, direction="sales", config=CONFIG):
    return C.resolve(fields, direction=direction, posting_kind="service", config=config,
                     remembered={"party": dict(remembered or {})}, account_resolved=True)


class PartyMarks(unittest.TestCase):
    def test_one_party_with_the_tax_id_is_used_without_asking(self):
        result = run(sale(buyer_tax="0100000000003", buyer_name="Customer Y"))
        self.assertIsNone(party_of(result))

    def test_several_parties_ask_once_per_customer_number_and_apply_what_was_chosen(self):
        first, second = run(sale("IV-1", buyer_customer_no="0017")), run(sale("IV-2", buyer_customer_no=" 0017 "))
        question = party_of(first)
        self.assertEqual(question["subject"], f"sales|{TAX}|ref:0017")
        self.assertEqual(party_of(second)["subject"], question["subject"])  # 同一编号一组一题（产品按 kind + subject 并题）
        self.assertEqual([row["code"] for row in question["options"]], ["X-000", "X-001", "X-002"])
        self.assertEqual((question["current"], question["mark"]), ("", "0017"))  # 不预选
        chosen = run(sale("IV-3", buyer_customer_no="0017"), {question["subject"]: "X-002"})
        self.assertIsNone(party_of(chosen))
        self.assertEqual(chosen["applied"]["party"], "X-002")
        other = run(sale("IV-4", buyer_customer_no="0052"), {question["subject"]: "X-002"})
        self.assertEqual(party_of(other)["subject"], f"sales|{TAX}|ref:0052")  # 别的编号另问，不套

    def test_the_old_head_office_answer_is_not_applied_to_several_parties(self):
        """12-14 生产：旧键 方向|税号|00000|名称 记着一个分店的答案，之后所有分店的票都静默套上它。"""
        legacy = C.party_subject("sales", TAX, "00000", "Customer X (สำนักงานใหญ่)")
        result = run(sale("IV-9", buyer_customer_no="0017"), {legacy: "X-001"})
        self.assertNotIn("party", result["applied"])
        self.assertEqual(party_of(result)["subject"], f"sales|{TAX}|ref:0017")
        variant = run(sale("IV-9", buyer_name="Customer X (สำนักงานใหญ่ )"), {legacy: "X-001"})  # 写法回退也不用
        self.assertNotIn("party", variant["applied"])

    def test_a_document_without_a_mark_asks_alone_and_is_not_remembered(self):
        # 只印「总部」、分店号分不开这几个档（都是 00000）：没有记号，这张单独问
        result = run(sale("IV-5"))
        question = party_of(result)
        self.assertEqual(question["subject"], f"sales|{TAX}|doc:IV-5")
        self.assertTrue(C.is_document_subject(question["subject"]))
        self.assertNotIn("mark", question)
        answered = run(sale("IV-5"), {question["subject"]: "X-001"})
        self.assertEqual(answered["applied"]["party"], "X-001")
        self.assertIsNotNone(party_of(run(sale("IV-6"), {question["subject"]: "X-001"})))  # 别的票不套这张的答案

    def test_a_missing_customer_number_is_not_borrowed_once_the_tax_id_uses_numbers(self):
        known = {f"sales|{TAX}|ref:0017": "X-002"}
        result = run(sale("IV-7", buyer_branch_text="สาขา-Branch B"), known)
        self.assertEqual(party_of(result)["subject"], f"sales|{TAX}|doc:IV-7")
        self.assertNotIn("party", result["applied"])

    def test_branch_text_is_a_mark_when_there_is_no_customer_number(self):
        first = run(sale("IV-8", buyer_branch_text="สาขา-ซอยประชุม"))
        subject = party_of(first)["subject"]
        self.assertEqual(subject, f"sales|{TAX}|br:tx:ซอยประชุม")
        self.assertEqual(party_of(run(sale("IV-9", buyer_branch_text="สาขา - ซอยประชุม"))) ["subject"], subject)
        self.assertEqual(run(sale("IV-9", buyer_branch_text="สาขา ซอยประชุม"), {subject: "X-002"})["applied"]["party"],
                         "X-002")

    def test_changing_one_document_does_not_change_the_remembered_answer(self):
        known = {f"sales|{TAX}|ref:0017": "X-002", f"sales|{TAX}|doc:IV-10": "X-001"}
        self.assertEqual(run(sale("IV-10", buyer_customer_no="0017"), known)["applied"]["party"], "X-001")
        self.assertEqual(run(sale("IV-11", buyer_customer_no="0017"), known)["applied"]["party"], "X-002")

    def test_the_matched_record_is_shown_as_decided_and_a_change_only_touches_this_document(self):
        result = run(sale("IV-15", buyer_customer_no="0017"), {f"sales|{TAX}|ref:0017": "X-002"})
        item = C.party_review_item(result["party_review"], "sales", "remembered")
        self.assertEqual((item["subject"], item["value"], item["value_label"]),
                         (f"sales|{TAX}|doc:IV-15", "X-002", "X-002 · Customer X (สาขา-Branch B)"))
        self.assertEqual([row["code"] for row in item["options"]], ["X-000", "X-001", "X-002"])
        self.assertNotIn("party_review", result["applied"])
        self.assertIsNone(C.party_review_item(run(sale(buyer_tax="0100000000003", buyer_name="Customer Y")).get("party_review"),
                                              "sales", "remembered"))  # 只有一个档：不另列

    def test_a_remembered_new_party_with_the_code_already_linked_uses_that_code(self):
        subject = f"sales|{TAX}|ref:0099"
        result = run(sale("IV-16", buyer_customer_no="0099", party_code="X-NEW"), {subject: C.NEW})
        self.assertEqual(result["applied"]["party"], "X-NEW")  # ERP 写成后挂上的码（主档还没读回），不再新建

    def test_no_recommendation_from_a_head_office_branch_among_several(self):
        from pearnly_core.write_precheck import preselect

        rows = [{"code": "X-000", "branch": "00000"}, {"code": "X-012", "branch": "00012"}]
        self.assertEqual(preselect.party(rows, {"X-000": 9}, "00000"), "")
        self.assertEqual(preselect.party(rows, {"X-000": 9}, "00012"), "X-012")

    def test_a_chosen_code_no_longer_in_express_asks_again(self):
        result = run(sale("IV-12", buyer_customer_no="0017"), {f"sales|{TAX}|ref:0017": "X-999"})
        self.assertIsNotNone(party_of(result))

    def test_supplier_side_uses_the_branch_and_ignores_customer_numbers(self):
        result = run(purchase(buyer_customer_no="0017", seller_branch_text="สาขาที่ ๐๐๐๑๒"), direction="purchase")
        question = party_of(result)
        self.assertEqual(question["subject"], f"purchase|{SUP}|br:no:00012")
        self.assertEqual([row["code"] for row in question["options"]], ["S-012", "S-034"])
        done = run(purchase("RR-2", seller_branch="12"), {question["subject"]: "S-012"}, direction="purchase")
        self.assertEqual(done["applied"]["party"], "S-012")

    def test_an_old_answer_for_a_definite_branch_number_still_counts(self):
        legacy = C.party_subject("purchase", SUP, "00034", "Supplier S")
        done = run(purchase(seller_branch="00034"), {legacy: "S-034"}, direction="purchase")
        self.assertEqual(done["applied"]["party"], "S-034")

    def test_parties_never_read_hold_the_batch_and_an_empty_read_does_not(self):
        held = run(sale("IV-13", buyer_customer_no="0017"), {f"sales|{TAX}|ref:0017": "X-002"},
                   config={"reported_accounts": []})
        self.assertEqual((party_of(held)["unread"], held["applied"].get("party")), (True, None))
        empty = run(sale("IV-13"), config={"reported_customers": []})
        self.assertIsNone(party_of(empty))

    def test_a_remembered_new_party_is_rewritten_under_the_question_that_chose_it(self):
        subject = f"sales|{TAX}|ref:0099"
        result = run(sale("IV-14", buyer_customer_no="0099"), {subject: C.NEW, f"sales|{TAX}|ref:0100": C.NEW})
        self.assertEqual((result["applied"]["party"], result["applied"]["party_subject"]), (C.NEW, subject))
        payload = C.apply_to_payload({"direction": "sales", "customer": {"tax_id": TAX, "name": "Customer X"}, "items": []},
                                     result["applied"], CUSTOMERS)
        self.assertEqual(payload["customer"]["choice_subject"], subject)
        rewritten = C.written_new_party({subject: C.NEW, f"sales|{TAX}|ref:0100": C.NEW}, payload, "X-003")
        self.assertEqual(rewritten, [(subject, "X-003")])  # 另一个编号记的「新建」不动

    def test_marks_normalise(self):
        self.assertEqual(C.customer_ref("０ ０１７"), "0017")
        self.assertEqual(C.branch_mark("สำนักงานใหญ่"), "no:00000")
        self.assertEqual(C.branch_mark("Branch No. 18"), "no:00018")
        self.assertEqual(C.branch_mark("", "00034"), "no:00034")
        self.assertEqual(C.branch_mark("", ""), "")
        self.assertEqual(C.branch_mark("สาขา-พระราม 2"), "tx:-พระราม2".replace("-", ""))  # 地名里的数字不当分店号
        self.assertEqual(C.branch_mark("สาขาที่ 00018 (บางนา)"), "no:00018")
        self.assertEqual(C.branch_mark("00018"), "no:00018")
        self.assertEqual(C.party_marks({"buyer_customer_no": "0017"}, "purchase"), ("", ""))


if __name__ == "__main__":
    unittest.main()
