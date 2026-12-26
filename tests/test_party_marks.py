"""同税号几个对方档：不猜、每批必选、不记忆（12-14 生产错配与用户新口径，docs/work/2026-12-14-party-file-choice.md）。

`express_rules.push.choices.resolve` 的对方档一段：同税号只有一个档照旧；几个档时只认这张票自己答过的（键带这张票），
任何记住的对应、旧的总店键、写法回退一律不用、不预选；一批里按票面客户编号 / 分店原文并题，没读出来的合成一题；
对方资料从未读回整批停。测试数据全是占位值。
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
    return {"buyer_name": "Customer X (Head Office)", "buyer_tax": TAX, "buyer_branch": "00000",
            "invoice_number": number, **fields}


def purchase(number="RR-1", **fields):
    return {"seller_name": "Supplier S", "seller_tax": SUP, "seller_branch": "", "invoice_number": number,
            "document_type": "tax_invoice", **fields}


def party_of(result):
    return next((item for item in result["needed"] if item["kind"] == "party"), None)


def run(fields, remembered=None, direction="sales", config=CONFIG):
    return C.resolve(fields, direction=direction, posting_kind="service", config=config,
                     remembered={"party": dict(remembered or {})}, account_resolved=True)


class PartyEveryBatch(unittest.TestCase):
    def test_one_party_with_the_tax_id_is_used_without_asking(self):
        self.assertIsNone(party_of(run(sale(buyer_tax="0100000000003", buyer_name="Customer Y"))))

    def test_several_parties_are_asked_grouped_by_printed_customer_code_without_preselect(self):
        first, second = run(sale("IV-1", buyer_customer_no="0017")), run(sale("IV-2", buyer_customer_no=" 0017 "))
        question = party_of(first)
        self.assertEqual(question["subject"], f"sales|{TAX}|grp:ref:0017")
        self.assertEqual(party_of(second)["subject"], question["subject"])  # 一批里同一编号一题（产品按 kind + subject 并题）
        self.assertEqual(question["record_subject"], f"sales|{TAX}|doc:IV-1|{C.norm_name('Customer X (Head Office)')}")
        self.assertEqual([row["code"] for row in question["options"]], ["X-000", "X-001", "X-002"])
        self.assertEqual((question["current"], question["mark"]), ("", "0017"))
        self.assertIn("0017", question["label"])
        self.assertEqual(party_of(run(sale("IV-3", buyer_customer_no="0052")))["subject"], f"sales|{TAX}|grp:ref:0052")

    def test_documents_without_a_mark_form_their_own_question(self):
        self.assertEqual(party_of(run(sale("IV-4")))["subject"], f"sales|{TAX}|grp:-")
        self.assertEqual(party_of(run(sale("IV-5", buyer_branch_text="สาขา-ซอยประชุม")))["subject"],
                         f"sales|{TAX}|grp:br:tx:ซอยประชุม")

    def test_no_remembered_answer_is_used_for_several_parties(self):
        """12-14 生产：旧键 方向|税号|00000|名称 记着一个分店的答案，之后所有分店的票都静默套上它。新口径：任何记住的都不用。"""
        legacy = C.party_subject("sales", TAX, "00000", "Customer X (Head Office)")
        result = run(sale("IV-9", buyer_customer_no="0017"),
                     {legacy: "X-001", f"sales|{TAX}|ref:0017": "X-002", f"sales|{TAX}|grp:ref:0017": "X-002"})
        self.assertNotIn("party", result["applied"])
        self.assertIsNotNone(party_of(result))

    def test_the_answer_for_this_document_applies_only_to_it_and_is_shown(self):
        question = party_of(run(sale("IV-10", buyer_customer_no="0017")))
        answered = run(sale("IV-10", buyer_customer_no="0017"), {question["record_subject"]: "X-002"})
        self.assertEqual(answered["applied"]["party"], "X-002")
        item = C.party_review_item(answered["party_review"], "sales", "chosen")
        self.assertEqual((item["subject"], item["value_label"]),
                         (question["record_subject"], "X-002 · Customer X (สาขา-Branch B)"))
        other = run(sale("IV-11", buyer_customer_no="0017"), {question["record_subject"]: "X-002"})
        self.assertIsNotNone(party_of(other))  # 别的票（下一批）照样问

    def test_an_answer_is_void_once_the_party_on_the_document_changes(self):
        question = party_of(run(sale("IV-12")))
        self.assertIsNotNone(party_of(run(sale("IV-12", buyer_name="Customer Z"), {question["record_subject"]: "X-001"})))

    def test_a_chosen_code_no_longer_in_express_asks_again(self):
        question = party_of(run(sale("IV-13")))
        self.assertIsNotNone(party_of(run(sale("IV-13"), {question["record_subject"]: "X-999"})))

    def test_supplier_side_groups_by_branch_and_ignores_customer_codes(self):
        question = party_of(run(purchase(buyer_customer_no="0017", seller_branch_text="สาขาที่ ๐๐๐๑๒"), direction="purchase"))
        self.assertEqual(question["subject"], f"purchase|{SUP}|grp:br:no:00012")
        self.assertEqual([row["code"] for row in question["options"]], ["S-012", "S-034"])
        self.assertEqual(party_of(run(purchase(seller_branch="00034"), direction="purchase"))["subject"],
                         f"purchase|{SUP}|grp:br:no:00034")

    def test_parties_never_read_hold_the_batch_and_an_empty_read_does_not(self):
        held = run(sale("IV-14"), config={"reported_accounts": []})
        self.assertEqual((party_of(held)["unread"], held["applied"].get("party")), (True, None))
        self.assertIsNone(party_of(run(sale("IV-14"), config={"reported_customers": []})))

    def test_new_on_this_document_is_rewritten_under_its_own_key(self):
        key = party_of(run(sale("IV-15")))["record_subject"]
        result = run(sale("IV-15"), {key: C.NEW})
        self.assertEqual((result["applied"]["party"], result["applied"]["party_subject"]), (C.NEW, key))
        payload = C.apply_to_payload({"direction": "sales", "customer": {"tax_id": TAX, "name": "Customer X"}, "items": []},
                                     result["applied"], CUSTOMERS)
        self.assertEqual(payload["customer"]["choice_subject"], key)
        self.assertEqual(C.written_new_party({key: C.NEW, "other": C.NEW}, payload, "X-003"), [(key, "X-003")])
        linked = run(sale("IV-15", party_code="X-NEW"), {key: C.NEW})
        self.assertEqual(linked["applied"]["party"], "X-NEW")  # ERP 写成后挂上的码（主档还没读回），不再新建

    def test_the_refused_party_question_is_the_same_question(self):
        refused = C.refused_party_question(sale("IV-16", buyer_customer_no="0017"), "sales", CONFIG, {}, [])
        self.assertEqual((refused["subject"], refused["options"][-1]["code"]), (f"sales|{TAX}|grp:ref:0017", C.NEW))
        self.assertTrue(refused["record_subject"].startswith(f"sales|{TAX}|doc:IV-16|"))

    def test_no_recommendation_among_several(self):
        from pearnly_core.write_precheck import preselect

        rows = [{"code": "X-000", "branch": "00000"}, {"code": "X-012", "branch": "00012"}]
        self.assertEqual(preselect.party(rows, {"X-000": 9}, "00000"), "")
        self.assertEqual(preselect.party(rows, {"X-000": 9}, "00012"), "")

    def test_marks_normalise(self):
        self.assertEqual(C.customer_ref("０ ０１７"), "0017")
        self.assertEqual(C.branch_mark("สำนักงานใหญ่"), "no:00000")
        self.assertEqual(C.branch_mark("Branch No. 18"), "no:00018")
        self.assertEqual(C.branch_mark("", "00034"), "no:00034")
        self.assertEqual(C.branch_mark("", ""), "")
        self.assertEqual(C.branch_mark("สาขา-พระราม 2"), "tx:พระราม2")  # 地名里的数字不当分店号
        self.assertEqual(C.branch_mark("สาขาที่ 00018 (บางนา)"), "no:00018")
        self.assertTrue(C.is_document_subject(f"sales|{TAX}|doc:IV-1|x"))
        self.assertFalse(C.is_document_subject(f"sales|{TAX}|00000|x"))

    def test_new_for_the_same_name_with_another_tax_is_not_the_record_turned_down(self):
        """完全同名、税号是别家的档列出来让人定，人答「新建」：写 Express 也照新建，不挂回那个档（12-26 审查，与导入 MR.ERP 同一处）；
        建出来以后（带票面这个税号）认建出来的那个。"""
        ours, theirs = "0105561000038", "0105561000046"
        config = {**CONFIG, "reported_customers": [{"code": "A1", "name": "Same Co", "tax_id": theirs, "branch": "00000"}]}
        ticket = sale(buyer_name="Same Co", buyer_tax=ours)
        asked = party_of(run(ticket, config=config))
        self.assertEqual([option["code"] for option in asked["options"]], ["A1", C.NEW])
        answers = {asked["subject"]: C.NEW}
        self.assertEqual(run(ticket, answers, config=config)["applied"]["party"], C.NEW)
        made = {"code": "N1", "name": "Same Co", "tax_id": ours, "branch": "00000"}
        config = {**config, "reported_customers": [*config["reported_customers"], made]}
        self.assertEqual(run(ticket, answers, config=config)["applied"]["party"], "N1")


if __name__ == "__main__":
    unittest.main()
