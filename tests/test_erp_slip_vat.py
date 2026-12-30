#!/usr/bin/env python3
"""ERP 小票 / 简易税票的税额抵不抵进项挪到提交前问（用户 12-03，评估 docs/work/2026-12-03-precheck-vat-history-评估.md 4.2）。不连库。

- 识别（`purchasing.recognition`）：要问的带 ``slip_vat``；按答案重算 —— 抵按税票记（不补「不可抵扣的增值税」行），记费用照旧；
- 收单组提交参数（`integrations.intake.build_payload`）：答过（按供应商记住）就按答案，没答的带着「要问」；
- 提交前的写账判定（`express.contracts.document` / `pages`）：没答的按票面的票种与税额出共用那道题，答完不再出。
"""
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()
for _name in ("pearnly_erp_portal.purchasing.files", "pearnly_erp_portal.recognition.billing",
              "pearnly_erp_portal.recognition.originals", "pearnly_erp_portal.recognition.policy",
              "pearnly_erp_portal.recognition.progress", "pearnly_core.originals.registered"):
    sys.modules.setdefault(_name, types.ModuleType(_name))  # 同 test_erp_recognised_numbers：识别外围不进本测试
if not hasattr(type(frappe.db), "get_single_value"):  # 「不可抵扣的增值税」行按站点语言取名
    type(frappe.db).get_single_value = lambda self, *args, **kwargs: "th"

from pearnly_core.express_rules.push import choices as choice_rules  # noqa: E402
from pearnly_erp_portal.express import choices as express_choices, contracts  # noqa: E402
from pearnly_erp_portal.purchasing import recognition  # noqa: E402

recognition._ = lambda text, *args, **kwargs: text  # 替身的 _() 不收 lang

STATION = "0105500000999"  # 虚构的油站


def slip(**overrides):
    """一张不含税价另加 VAT 的简易税票（识别出口的形状）。"""
    result = {"doc_no": "TI-0001", "supplier_name": "ปั๊ม ก", "supplier_tax_id": STATION, "document_type": "simplified_tax_invoice",
              "has_vat": True, "read_has_vat": True, "price_mode": "exclusive",
              "printed": {"subtotal": "940.65", "vat": "65.85", "total": "1006.50"},
              "lines": [{"item_type": "service", "description": "ดีเซล", "qty": 30, "unit_price": 31.355}]}
    result.update(overrides)
    return result


class Recognition(unittest.TestCase):
    def finished(self, **overrides):
        result = slip(**overrides)
        recognition._finish(result)
        return result

    def test_an_unanswered_slip_is_marked_to_ask_and_kept_as_not_claimed(self):
        result = self.finished()
        self.assertEqual(result[recognition.SLIP_VAT], {"document_type": "simplified_tax_invoice", "vat": "65.85"})
        self.assertFalse(result["has_vat"])
        self.assertTrue(any(row.get(recognition.NON_CLAIMABLE_VAT) for row in result["lines"]))

    def test_claim_records_it_as_a_tax_invoice_and_expense_stays_as_today(self):
        result = self.finished()
        claimed = recognition.with_vat_choice(result, recognition.VAT_CLAIM)
        self.assertTrue(claimed["has_vat"])
        self.assertFalse(any(row.get(recognition.NON_CLAIMABLE_VAT) for row in claimed["lines"]))
        self.assertEqual(claimed[recognition.VAT_CHOICE], "claim")
        expensed = recognition.with_vat_choice(result, recognition.VAT_EXPENSE)
        self.assertFalse(expensed["has_vat"])
        self.assertTrue(any(row.get(recognition.NON_CLAIMABLE_VAT) for row in expensed["lines"]))
        self.assertFalse(result.get(recognition.VAT_CHOICE))  # 原结果不动
        self.assertIs(recognition.with_vat_choice(result, ""), result)

    def test_no_question_without_a_13_digit_seller_tax_printed_vat_or_on_a_full_tax_invoice(self):
        self.assertNotIn(recognition.SLIP_VAT, self.finished(supplier_tax_id="12345"))
        # 没读出单号的不问（按税票记要有单号，选抵会提交失败），照不抵
        unnumbered = self.finished(doc_no="")
        self.assertNotIn(recognition.SLIP_VAT, unnumbered)
        self.assertFalse(unnumbered["has_vat"])
        self.assertNotIn(recognition.SLIP_VAT, self.finished(printed={"total": "1006.50"}, has_vat=False,
                                                              read_has_vat=False))
        full = self.finished(document_type="tax_invoice", buyer_tax_id="0105500000123")
        self.assertNotIn(recognition.SLIP_VAT, full)
        self.assertTrue(full["has_vat"])

    def test_a_tax_invoice_whose_buyer_was_not_read_is_asked_for_that_document_only(self):
        """12-23：原来一声不响记成不抵。没单号也问（选了抵再补）；不看、也不改这家供应商记住的。"""
        bill = self.finished(document_type="tax_invoice", doc_no="")
        self.assertEqual(bill[recognition.SLIP_VAT]["undecided"], "tax_invoice_without_buyer")
        self.assertFalse(bill["has_vat"])
        self.assertEqual(self.finished(document_type="other")[recognition.SLIP_VAT]["undecided"], "document_type_unknown")
        self.assertEqual(express_choices.slip_subject(bill), "")
        first, second = (express_choices.slip_subject(bill, name) for name in ("LI-1", "LI-2"))
        self.assertTrue(choice_rules.is_document_subject(first))
        self.assertNotEqual(first, second)
        with mock.patch.object(express_choices, "chosen", lambda company, kind, key, book: "claim" if key in (
                first, choice_rules.supplier_subject("purchase", STATION, "ปั๊ม ก")) else ""):
            self.assertEqual([express_choices.slip_answer("CO-1", bill, name) for name in ("LI-1", "LI-2", "")], ["claim", "", ""])
        self.assertTrue(recognition.with_vat_choice(bill, "claim")["has_vat"])

    def test_a_tax_invoice_made_out_to_another_company_is_asked_and_not_claimed_until_answered(self):
        """D-52（12-23）：买方是别家公司，原来照抵。没答先不抵；抵 / 记费用照答案；是本公司、没填税号的照旧。"""
        own, other = "0105546015062", "0105561000071"
        bill = self.finished(document_type="tax_invoice", buyer_tax_id=other, buyer_name="Other Co")
        self.assertTrue(bill["has_vat"])
        asked = recognition._against_own(bill, own)
        self.assertEqual((asked[recognition.SLIP_VAT]["undecided"], asked["has_vat"]), ("tax_invoice_other_buyer", False))
        self.assertEqual([recognition.with_vat_choice(asked, answer)["has_vat"] for answer in ("claim", "expense")], [True, False])
        self.assertEqual(recognition.web_question(asked)[recognition.SLIP_VAT]["why"], "choice.why.vat_other_buyer")
        for buyer, tax in ((own, own), (other, ""), ("0105546015070", own)):
            kept = recognition._against_own(self.finished(document_type="tax_invoice", buyer_tax_id=buyer, buyer_name="Co"), tax)
            self.assertEqual((recognition.SLIP_VAT in kept, kept["has_vat"]), (False, True))

    def test_the_web_asks_once_after_recognition(self):
        bill = recognition.web_question(self.finished(document_type="tax_invoice"))[recognition.SLIP_VAT]
        self.assertEqual((bill["ask"], bill["value"], bill["adds_line"], bill["why"]), (1, "", 1, "choice.why.vat_buyer"))
        slip_ = recognition.web_question(self.finished())[recognition.SLIP_VAT]
        self.assertEqual((slip_["value"], slip_["why"]), ("expense", "choice.why.vat"))
        known = recognition.web_question(self.finished(document_type="tax_invoice"), "claim")  # 这家在 Express 一贯抵
        self.assertEqual((known["has_vat"], known[recognition.SLIP_VAT]["value"], known[recognition.SLIP_VAT]["adds_line"]), (True, "claim", 1))
        # 12-24 审查：认不出含税 / 不含税的，选抵时按含税价算；页面要跟着改，不然表单默认的不含税再加一次税
        unknown = self.finished(price_mode=None, printed={"total": "107", "vat": "7"},
                                lines=[{"item_type": "service", "description": "x", "qty": 1, "unit_price": 105}])
        self.assertEqual(recognition.with_vat_choice(unknown, "claim")["price_mode"], "inclusive")
        self.assertEqual(recognition.web_question(unknown)[recognition.SLIP_VAT]["price_mode"], "inclusive")
        self.assertNotIn("price_mode", slip_)
        answered = recognition.with_vat_choice(self.finished(), "claim")
        self.assertIs(recognition.web_question(answered), answered)  # 记过的不再问

    def test_the_question_is_the_shared_one(self):
        self.assertTrue(choice_rules.slip_vat_question("simplified_tax_invoice", "1.00", STATION))
        self.assertTrue(choice_rules.slip_vat_question("receipt", "1.00", STATION))
        self.assertFalse(choice_rules.slip_vat_question("tax_invoice", "1.00", STATION))
        self.assertFalse(choice_rules.slip_vat_question("receipt", "0", STATION))


class Remembered(unittest.TestCase):
    def setUp(self):
        fake.STATE.db = fake.DB()

    def test_the_answer_is_remembered_per_supplier(self):
        result = slip()
        recognition._finish(result)
        self.assertEqual(express_choices.slip_answer("CO-1", result), "")
        subject = express_choices.slip_subject(result)
        self.assertEqual(subject, choice_rules.supplier_subject("purchase", STATION, ""))
        with mock.patch.object(express_choices, "chosen", lambda company, kind, key, book: "claim" if key == subject else ""):
            self.assertEqual(express_choices.slip_answer("CO-1", result), "claim")
            self.assertEqual(express_choices.slip_answer("", result), "")
            self.assertEqual(express_choices.slip_answer("CO-1", {**result, recognition.SLIP_VAT: None}), "")

    def test_the_web_suggests_claim_only_on_a_consistent_express_history(self):
        result = {"supplier_tax_id": STATION, "supplier_branch_type": "head_office", "doc_date": "2026-11-01"}
        rows = [{"code": "P-002", "tax_id": STATION, "branch": "00000", "ivt": "Y"}]
        from pearnly_erp_portal.express import book_match, facts
        for history, expected in (("Y", "claim"), ("NY", ""), ("0", "")):
            with mock.patch.object(book_match, "book_for", lambda company, day: {"key": "BOOK"}), \
                    mock.patch.object(facts, "load", lambda key: {"read": True}), \
                    mock.patch.object(facts, "reported", lambda data: {"reported_suppliers": [{**rows[0], "ivt": history}]}):
                self.assertEqual(express_choices.slip_suggestion("CO-1", result), expected)
        with mock.patch.object(book_match, "book_for", lambda company, day: None):
            self.assertEqual(express_choices.slip_suggestion("CO-1", result), "")


class Precheck(unittest.TestCase):
    def body(self, slip_vat, has_vat=False):
        return contracts.document(ref="preflight", direction="purchase", doc_date="2026-11-01", number="TI-1",
                                  company={"tax_id": "0105500000123", "branch": "00000"},
                                  party={"code": "", "name": "ปั๊ม ก", "tax_id": STATION, "branch": "00000"},
                                  paid=True, has_vat=has_vat, total="1006.50", vat="0",
                                  lines=[{"name": "ดีเซล", "qty": "30", "amount": "1006.50"}], slip=slip_vat)

    def test_an_unanswered_slip_asks_the_shared_question_before_submitting(self):
        body = contracts.checked(self.body({"document_type": "simplified_tax_invoice", "vat": "65.85"}))
        fields = contracts.pages(body)[0]["fields"]
        self.assertEqual((fields["document_type"], fields["vat"], fields["subtotal"], fields["total_amount"]),
                         ("simplified_tax_invoice", "65.85", "940.65", "1006.50"))
        result = choice_rules.resolve(fields, direction="purchase", posting_kind="service", config={}, remembered={},
                                      account_resolved=True)
        self.assertIn("vat", [item["kind"] for item in result["needed"]])

    def test_no_slip_no_question(self):
        fields = contracts.pages(contracts.checked(self.body(None)))[0]["fields"]
        self.assertEqual((fields["document_type"], fields["vat"]), ("receipt", "0.00"))


class WebSubmit(unittest.TestCase):
    """网页：Tax Invoice 勾选就是答案，提交时服务端重排「不可抵扣的增值税」行并按供应商记住；LINE / CC 交来的不记。"""

    def payload(self, has_vat, source="ocr", lines=None, mode="exclusive"):
        return {"supplier_tax_id": STATION, "supplier_name": "ปั๊ม ก", "has_vat": has_vat, "price_mode": mode,
                "source": source, "slip_vat": {"document_type": "simplified_tax_invoice", "vat": "65.85"},
                "lines": lines if lines is not None else [{"item_type": "service", "description": "ดีเซล", "qty": 30,
                                                            "unit_price": 31.355}]}

    def run_fit(self, payload, company="CO-1"):
        saved = []
        with mock.patch.object(express_choices, "remember", lambda *args, **kwargs: saved.append(args)):
            out = recognition.fit_slip(payload, company)
        return out, saved

    def test_a_slip_without_a_supplier_is_not_remembered(self):
        _out, saved = self.run_fit({**self.payload(1), "supplier_name": "", "supplier_tax_id": ""})
        self.assertEqual(saved, [])
        slip = {"supplier_name": "", "supplier_tax_id": "", "slip_vat": {}}
        self.assertTrue(choice_rules.is_document_subject(express_choices.slip_subject(slip, "R1")))

    def test_ticked_means_claim_and_drops_the_vat_line(self):
        vat_line = {"item_type": "service", "description": "Non-claimable VAT", "qty": 1, "unit_price": 65.85}
        out, saved = self.run_fit(self.payload(1, lines=[self.payload(1)["lines"][0], vat_line]))
        self.assertEqual([row["description"] for row in out["lines"]], ["ดีเซล"])
        self.assertNotIn("slip_vat", out)
        self.assertEqual(saved, [("CO-1", "vat", choice_rules.supplier_subject("purchase", STATION, ""), "claim")])

    def test_unticked_means_expense_and_puts_the_vat_line_back_once(self):
        out, saved = self.run_fit(self.payload(0))
        self.assertEqual([row["description"] for row in out["lines"]], ["ดีเซล", "Non-claimable VAT"])
        again, _ = self.run_fit({**out, "slip_vat": {"vat": "65.85"}})
        self.assertEqual(len(again["lines"]), 2)  # 再交一次不会补两行
        self.assertEqual(saved[0][3], "expense")
        inclusive, _ = self.run_fit(self.payload(0, mode="inclusive"))
        self.assertEqual(len(inclusive["lines"]), 1)  # 含税价的明细本来就含 VAT
        # 预选「抵」时含税 / 不含税认不出被当成含税，但明细合计 + 税额对上票面合计 → 取消勾选照样补回那一行
        guessed, _ = self.run_fit({**self.payload(0, mode="inclusive"), "printed_total": 1006.50})
        self.assertEqual(len(guessed["lines"]), 2)

    def test_line_and_cc_submissions_are_not_remembered_and_plain_payloads_untouched(self):
        for source in ("line", "cc"):
            _out, saved = self.run_fit(self.payload(0, source=source))
            self.assertEqual(saved, [])
        plain = {"has_vat": 1, "lines": [{"description": "x"}]}
        self.assertEqual(self.run_fit(dict(plain))[0], plain)

    def test_an_answer_for_one_document_is_applied_but_not_remembered(self):
        payload = self.payload(1)
        payload["slip_vat"] = {"document_type": "tax_invoice", "vat": "65.85", "undecided": "tax_invoice_without_buyer"}
        out, saved = self.run_fit(payload)
        self.assertEqual((saved, [row["description"] for row in out["lines"]]), ([], ["ดีเซล"]))

    def test_the_web_precheck_does_not_ask_again(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/push.py").read_text()
        self.assertIn('payload.get("source") in ("line", "cc")', source)
        entry = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/purchasing/entry.py").read_text()
        self.assertIn("payload = recognition.fit_slip(payload, company)", entry)
        form = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/purchase-form.js").read_text()
        self.assertIn("slip_vat: state.slip_vat", form)


class WithoutExpress(unittest.TestCase):
    def test_companies_without_express_ask_the_same_question_before_the_card(self):
        """没接 Express / 账本是 MR.ERP：出卡前的题里同一道「抵不抵」，按供应商记、推荐记费用；答案在写回收单时记住。"""
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py").read_text()
        own_view = source.split("def intake_own_view", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("_slip_item(company, doc, result)", own_view)
        item = source.split("def _slip_item", 1)[1].split("\ndef ", 1)[0]
        for needle in ("choices.slip_answer(company, result, doc.name, ", "choices.slip_subject(result, doc.name)",
                       'value = suggested or ("" if undecided else recognition.VAT_EXPENSE)', "card.RULE"):
            self.assertIn(needle, item)
        # 接了 Express 的同样由收单自己出（12-03 E11-B：判定在等电脑 / 读主档时整张不出题），推荐按 Express 历史；交判定不再带 slip_vat
        self.assertIn("choices.slip_suggestion(company, result)", item)
        self.assertIn("card.HISTORY", item)
        precheck = source.split("def _intake_precheck", 1)[1].split("\ndef ", 1)[0]
        self.assertIn("if slip and state != card.CHECK:", precheck)
        payload = source.split("def intake_payload", 1)[1].split("\ndef ", 1)[0]
        self.assertIn('payload.pop("slip_vat", None)', payload)
        apply = source.split("def apply_intake_answers", 1)[1].split("\ndef ", 1)[0]
        # 答案写在这条收单上（只管这一张的也照用），要记住的才按供应商记；按识别的卖方税号或选定档的归类键都认
        self.assertIn("chosen[choices.SLIP_CHOICE] = value", apply)
        self.assertIn('if answer.get("remember") is not False:', apply.split("chosen[choices.SLIP_CHOICE] = value", 1)[1])
        self.assertIn('startswith("purchase|")', apply)
        intake = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/intake.py").read_text()
        self.assertIn("(chosen or {}).get(express_choices.SLIP_CHOICE) or express_choices.slip_answer", intake)


class Intake(unittest.TestCase):
    def test_build_payload_carries_the_question_or_applies_the_answer(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/intake.py").read_text()
        self.assertIn("recognition.with_vat_choice(result, answer)", source)
        self.assertIn("payload[recognition.SLIP_VAT] = result[recognition.SLIP_VAT]", source)
        recognise = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/purchasing/recognition.py").read_text()
        self.assertIn("_answered(_against_own(doc, own_tax), company, prefill)", recognise)  # 网页（prefill）才按 Express 历史预选


if __name__ == "__main__":
    unittest.main()
