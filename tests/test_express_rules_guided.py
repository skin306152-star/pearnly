"""CC 引导式录入：共用写账规则在引导模式（``choices.resolve(guided=True)``）下按覆盖表 A 类出题，不再静默默认。

覆盖表 ``docs/work/2026-11-12-cc-guided-entry-express-coverage.md`` 第 5 节：
- A1 现购 / 赊购判不出（付款状态是别的值）一律出题，不落默认 RR；
- A3 服务品进项税口径历史定不了时出题（以前 Cowork 不问，电脑端拒写转人工）；
- A6 多仓账套库存行定不了仓时出题（人在场的入口）；
- A7 明细对不上（mismatch / incomplete）时出「明细」题，不静默只记表头；
- A9 没有同税号档、但有同名档时出「对方」题（疑似重复），以前电脑端转人工；
- A12 销售没有付款信号时出「现销还是赊销」题，不静默默认赊销；
- A14 销售收入科目：记过的照用，没记过出题（连接默认只作预选），不静默落默认只打「待核」。

不给 ``guided``（LINE、网页、定时、自动推）时与以前完全一样。

    python3 tests/test_express_rules_guided.py
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import choices  # noqa: E402

TAX = "0105550000001"
NAME = "Synthetic Supplier"


def purchase(**extra):
    return {"seller_name": NAME, "seller_tax": TAX, **extra}


def sales(**extra):
    return {"buyer_name": "Synthetic Customer", "buyer_tax": "0105550000002", **extra}


def resolve(fields, direction="purchase", config=None, remembered=None, **kw):
    return choices.resolve(fields, direction=direction, posting_kind=kw.pop("posting_kind", None), config=config or {},
                           remembered=remembered or {}, **kw)


def kinds(result):
    return [item["kind"] for item in result["needed"]]


class A1PurchasePayment(unittest.TestCase):
    def test_other_status_is_asked_when_guided(self):
        fields = purchase(payment_status="partial")
        self.assertNotIn("payment", kinds(resolve(fields)))          # 以前：落默认 RR，不问
        self.assertIn("payment", kinds(resolve(fields, guided=True)))

    def test_the_question_never_comes_with_a_guess(self):
        """用户 12-23「都不预选」（盖过主会话 11-12 按票种预选）：票上没写付款，收据、完整税票都不带值。"""
        for kind in ("receipt", "tax_invoice", ""):
            item = next(i for i in resolve(purchase(payment_status="partial", document_type=kind), guided=True)["needed"] if i["kind"] == "payment")
            self.assertEqual((item["current"], "source" in item), ("", False), kind)

    def test_written_or_remembered_is_not_asked(self):
        self.assertNotIn("payment", kinds(resolve(purchase(payment_status="paid"), guided=True)))
        key = choices.supplier_subject("purchase", TAX, NAME)
        self.assertNotIn("payment", kinds(resolve(purchase(payment_status="partial"), guided=True,
                                                  remembered={"payment": {key: "cash"}})))


class A3ServiceVat(unittest.TestCase):
    def test_the_service_vat_question_is_asked_with_or_without_guided(self):
        # 12-04：桌面版会拒写的口径题不分入口都问（原来只有 ``ask_service_vat or guided``）
        import inspect
        source = inspect.getsource(choices.resolve)
        self.assertNotIn("ask_service_vat", source)
        self.assertIn("_service_vat(fields, posting_kind, config, applied, needed,", source)


class TaskPresetServiceVat(unittest.TestCase):
    """12-17 真机：定时任务的赊购服务票每张停在「服务税口径」。任务预设经 ``fixed`` 进来就照用、写进载荷；没设照旧停下问。"""
    FIELDS = purchase(vat="7.00", payment_status="credit", document_type="tax_invoice", buyer_tax="0105550000005",
                      items=[{"name": "Service", "amount": "100"}])
    CONFIG = {"reported_suppliers": [
        {"code": "S1", "name": NAME, "tax_id": TAX, "branch": "00000", "srv": ""},
        {"code": "S2", "name": "B", "tax_id": "0105550000009", "branch": "00000", "srv": "1"},
        {"code": "S3", "name": "C", "tax_id": "0105550000008", "branch": "00000", "srv": "2"}]}

    def test_the_task_preset_answers_the_service_vat_question(self):
        asked = resolve(self.FIELDS, posting_kind="service", config=self.CONFIG, book="BK1")
        self.assertIn(choices.service_vat.KIND, kinds(asked))
        for code, written in (("accrual", "1"), ("cash_basis", "2")):
            with self.subTest(code=code):
                done = resolve(self.FIELDS, posting_kind="service", config=self.CONFIG, book="BK1",
                               fixed={choices.service_vat.KIND: code})
                self.assertNotIn(choices.service_vat.KIND, kinds(done))
                payload = choices.apply_to_payload({"direction": "purchase"}, done["applied"])
                self.assertEqual(payload[choices.service_vat.PAYLOAD_KEY], written)


class A6Location(unittest.TestCase):
    CONFIG = {"reported_warehouses": [{"code": "01", "main": "1", "used": "1"}, {"code": "02", "used": "1"}],
              "reported_products": [{"code": "ICE01", "name": "Ice", "kind": "stock"}]}

    def test_multi_warehouse_line_is_asked_on_every_entry(self):
        # 12-05 用户「a吧，进待处理就好了」：不只引导模式，所有入口都按行问（不出题的入口停在待处理，不再写主仓）
        fields = purchase(items=[{"name": "Ice", "qty": "1", "subtotal": "10"}])
        self.assertIn("location", kinds(resolve(fields, config=self.CONFIG, posting_kind="stock")))
        self.assertIn("location", kinds(resolve(fields, config=self.CONFIG, posting_kind="stock", guided=True)))


class A7Detail(unittest.TestCase):
    def test_mismatched_detail_is_asked_without_preselect(self):
        fields = purchase(invoice_number="INV-1")
        self.assertNotIn("detail", kinds(resolve(fields, items_status="mismatch")))
        result = resolve(fields, items_status="mismatch", guided=True)
        item = next(item for item in result["needed"] if item["kind"] == "detail")
        self.assertEqual(item["current"], "")
        self.assertEqual([o["code"] for o in item["options"]], list(choices.DETAIL_VALUES))

    def test_status_is_worked_out_when_not_given(self):
        """调用方（Cowork 推送评估、ERP 准备）不给对账状态时规则自己按映射器的对账闸算：行合计对不上税前额就问。"""
        bad = purchase(subtotal="100.00", items=[{"name": "A", "qty": "1", "subtotal": "60"}])
        good = purchase(subtotal="100.00", items=[{"name": "A", "qty": "1", "subtotal": "100"}])
        self.assertIn("detail", kinds(resolve(bad, guided=True)))
        self.assertNotIn("detail", kinds(resolve(good, guided=True)))
        self.assertNotIn("detail", kinds(resolve(bad)))

    def test_consistent_detail_is_not_asked(self):
        self.assertNotIn("detail", kinds(resolve(purchase(), items_status="ok", guided=True)))


class A7AmountOnlyInThePayload(unittest.TestCase):
    """A7 答了「只记金额」（``config["choices"]["detail"]``，resolve 读进 applied）：载荷按 Express 现有的表头写法——不带明细行、
    不入库，明细状态改成 empty（写账准备不再停在 items_mismatch / items_incomplete），读到的原状态留作追溯；答「不入账」与没答的照旧。"""
    CONFIG = {"account_set": "DATAT", "revenue_acc": "41-01-01-00", "vat_output_acc": "21-05-01-00",
                               "ar_acc": "11-03-01-00"}
    HISTORY = {"id": "s1", "invoice_date": "2015-12-31", "invoice_no": "IV581231-002", "total_amount": "107.00",
               "fields": {"buyer_name": "Synthetic Customer", "subtotal": "100.00", "vat": "7.00", "invoice_number": "IV581231-002",
                          "items": [{"name": "Paper", "qty": "1", "price": "40", "subtotal": "40"}]}}  # 行合计 40 ≠ 税前 100

    def build(self, detail=None):
        from datetime import date
        from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload
        config = dict(self.CONFIG, **({"choices": {"detail": detail}} if detail else {}))
        result = build_express_sales_payload(self.HISTORY, config=config, today=date(2026, 9, 21))
        self.assertTrue(result.ok, result.reason)
        return result.payload

    def test_amount_only_writes_the_header_way(self):
        self.assertEqual(self.build()["items_status"], "mismatch")
        payload = self.build("amount_only")
        self.assertEqual((payload["items_status"], payload["items"], payload["items_status_read"], payload["detail_choice"]),
                         ("empty", [], "mismatch", "amount_only"))
        self.assertEqual(payload["base_amount"], self.build()["base_amount"])  # 表头金额不变

    def test_skip_and_unanswered_keep_the_stop(self):
        self.assertEqual(self.build("skip")["items_status"], "mismatch")
        self.assertNotIn("detail_choice", self.build())

    def test_a_consistent_detail_is_not_touched_by_the_answer(self):
        payload = {"items_status": "ok", "items": [{"name": "A"}]}
        choices.apply_to_payload(payload, {"detail": "amount_only"})
        self.assertEqual((payload["items_status"], payload["items"]), ("ok", [{"name": "A"}]))


class A9SameName(unittest.TestCase):
    """A9 疑似重复（12-04 改成同 CC 桌面版的判法，`choices.suspected_duplicates`）：完全同名桌面版直接用那个档、不问；名称相近
    （写法不同）桌面版拒写疑似重复，所有入口都问选已有档还是新建。"""
    CONFIG = {"reported_suppliers": [{"code": "S001", "name": NAME, "tax_id": "", "branch": ""}]}
    NEAR = {"reported_suppliers": [{"code": "S001", "name": NAME + " Co.", "tax_id": "", "branch": ""}]}  # 相似度 ≥ 0.9

    def test_exact_name_is_used_by_the_desktop_and_not_asked(self):
        self.assertNotIn("party", kinds(resolve(purchase(seller_tax=""), config=self.CONFIG)))
        self.assertNotIn("party", kinds(resolve(purchase(seller_tax=""), config=self.CONFIG, guided=True)))

    def test_a_near_name_is_asked_without_guided(self):
        result = resolve(purchase(seller_tax=""), config=self.NEAR)
        item = next(item for item in result["needed"] if item["kind"] == "party")
        self.assertIn("S001", [o["code"] for o in item["options"]])
        self.assertIn(choices.NEW, [o["code"] for o in item["options"]])


class RememberedNewParty(unittest.TestCase):
    """12-04 审查：对方档答了「新建」按对方记住，以后每张都带 confirmed_new（CC 桌面版跳过查重）建一个重复档。账套里已经有这一档时
    按档用、不再新建；还没有（主档还没读回）才照「新建」。"""

    def test_a_remembered_new_uses_the_record_once_it_exists(self):
        key = choices.party_subject("purchase", TAX, "00000", NAME)
        remembered = {"party": {key: choices.NEW}}
        fields = purchase(seller_branch="00000")
        first = resolve(fields, config={"reported_suppliers": []}, remembered=remembered)
        self.assertEqual(first["applied"]["party"], choices.NEW)
        made = {"reported_suppliers": [{"code": "S77", "name": NAME, "tax_id": TAX, "branch": "00000"}]}
        second = resolve(fields, config=made, remembered=remembered)
        self.assertEqual(second["applied"]["party"], "S77")
        payload = {"direction": "purchase", "supplier": {"code": "", "name": NAME}}
        choices.apply_to_payload(payload, second["applied"])
        self.assertEqual(payload["supplier"]["code"], "S77")
        self.assertNotIn("confirmed_new", payload["supplier"])


class NewPartyWritten(unittest.TestCase):
    """12-04 审查（窗口期）：第一张按「新建」写成、主档还没读回时，同一对方的第二张不能再带 confirmed_new 新建。写成回执带回的码
    经共用 `written_new_party` 改写记忆（两产品收回执都调）；ERP 单上的对方档已挂上那个码时按码写。"""

    def setUp(self):
        self.key = choices.party_subject("purchase", TAX, "00000", NAME)
        self.fields = purchase(seller_branch="00000")
        first = resolve(self.fields, config={"reported_suppliers": []}, remembered={"party": {self.key: choices.NEW}})
        self.payload = {"direction": "purchase", "supplier": {"code": "", "name": NAME, "tax_id": TAX, "branch": "00000"}}
        choices.apply_to_payload(self.payload, first["applied"])

    def test_the_receipt_code_replaces_the_remembered_new_and_the_next_payload_does_not_create_again(self):
        self.assertTrue(self.payload["supplier"]["confirmed_new"])
        rewritten = choices.written_new_party({self.key: choices.NEW, "purchase|0105550000999|00000|x": choices.NEW},
                                              self.payload, "S77")
        self.assertEqual(rewritten, [(self.key, "S77")])  # 只改同一对方的
        memory = {"party": dict(rewritten)}
        second = resolve(self.fields, config={"reported_suppliers": []}, remembered=memory)  # 主档还没读回
        payload = {"direction": "purchase", "supplier": {"code": "", "name": NAME, "tax_id": TAX, "branch": "00000"}}
        choices.apply_to_payload(payload, second["applied"])
        self.assertNotIn("confirmed_new", payload["supplier"])  # 桌面版照税号找到刚建的那一档
        pinned = resolve({**self.fields, "party_code": "S77"}, config={"reported_suppliers": []},
                         remembered={"party": {self.key: choices.NEW}})
        self.assertEqual(pinned["applied"]["party"], "S77")  # ERP：单上的对方档已挂码

    def test_nothing_changes_without_a_code_or_when_the_party_was_not_new(self):
        self.assertEqual(choices.written_new_party({self.key: choices.NEW}, self.payload, ""), [])
        plain = {"direction": "purchase", "supplier": {"code": "S1", "name": NAME, "tax_id": TAX, "branch": "00000"}}
        self.assertEqual(choices.written_new_party({self.key: choices.NEW}, plain, "S1"), [])


class RefusedPartyQuestion(unittest.TestCase):
    """12-05：CC 桌面版按疑似重复拒写（服务端目录还没读回电脑那边刚建的相近档，写账规则判不出要问），这张单在所有人在场的入口都能当场
    选「已有档 / 确认新建」：共用 `refused_party_question` 补出对方档题；选了按既有口径记住，重推的载荷照选的写。"""

    def test_refused_dup_gets_the_party_question_and_answers_drive_the_next_payload(self):
        fields = purchase(seller_tax="", seller_branch="00000")
        config = {"reported_suppliers": [{"code": "S9", "name": NAME + " Group", "tax_id": "", "branch": ""},
                                         {"code": "X1", "name": "Other", "tax_id": "", "branch": ""}]}
        decided = resolve(fields, config=config)
        self.assertNotIn("party", kinds(decided))  # 写账规则自己不问（不算疑似重复）
        question = choices.refused_party_question(fields, "purchase", config, decided["applied"], decided["needed"])
        self.assertEqual([o["code"] for o in question["options"]], ["S9", choices.NEW])  # 名称包含的在前，末尾新建
        for answer, expected in (("S9", ("S9", None)), (choices.NEW, ("", True))):
            again = resolve(fields, config=config, remembered={"party": {question["subject"]: answer}})
            payload = {"direction": "purchase", "supplier": {"code": "", "name": NAME}}
            choices.apply_to_payload(payload, again["applied"])
            self.assertEqual((payload["supplier"]["code"], payload["supplier"].get("confirmed_new")), expected)
            self.assertIsNone(choices.refused_party_question(fields, "purchase", config, again["applied"], again["needed"]))

    def test_only_refusals_one_party_answer_fixes_are_listed(self):
        from pearnly_core.cc_desktop.wire import ack_rules

        self.assertTrue(choices.PARTY_REFUSALS <= ack_rules.NEEDS_PERSON_CODES)


class A12SalesPayment(unittest.TestCase):
    def test_a_tax_invoice_without_a_payment_is_asked_at_every_entry_and_a_receipt_is_not(self):
        """用户 12-23「和采购一样问」：盖过 11-17「网页、定时任务按票种写成赊销」。收据是钱已收的凭据，照旧现销、不问。"""
        for guided in (False, True):
            self.assertIn("payment", kinds(resolve(sales(document_type="tax_invoice"), "sales", guided=guided)))
            self.assertIn("payment", kinds(resolve(sales(), "sales", guided=guided)))
        for kind in ("receipt", "simplified_tax_invoice"):
            for guided in (False, True):  # CC 对话里也不问（用户 12-23；原来只有这里多问一下）
                self.assertNotIn("payment", kinds(resolve(sales(document_type=kind), "sales", guided=guided)))
                self.assertIn("payment", kinds(resolve(sales(document_type=kind, payment_method="ค้างชำระ"), "sales", guided=guided)))
        key = choices.supplier_subject("sales", "0105550000002", "Synthetic Customer")
        self.assertNotIn("payment", kinds(resolve(sales(document_type="tax_invoice"), "sales", remembered={"payment": {key: "credit"}})))
        self.assertNotIn("payment", kinds(resolve(sales(document_type="tax_invoice"), "sales", fixed={"payment": "cash"})))
        # 这家在税票上答过赊销：收据仍是现销，不套；任务默认照用
        receipt = resolve(sales(document_type="receipt"), "sales", remembered={"payment": {key: "credit"}})
        self.assertEqual((kinds(receipt), receipt["applied"].get("payment")), (kinds(resolve(sales(document_type="receipt"), "sales")), None))
        self.assertEqual(resolve(sales(document_type="receipt"), "sales", fixed={"payment": "credit"})["applied"]["payment"], "credit")

    def test_written_is_not_asked(self):
        self.assertNotIn("payment", kinds(resolve(sales(payment_status="paid"), "sales", guided=True)))

    def test_the_sales_question_never_comes_with_a_guess(self):
        found = resolve(sales(document_type="tax_invoice"), "sales", guided=True)["needed"]
        self.assertEqual(next(i for i in found if i["kind"] == "payment")["current"], "")

    def test_remembered_is_applied(self):
        key = choices.supplier_subject("sales", "0105550000002", "Synthetic Customer")
        result = resolve(sales(), "sales", guided=True, remembered={"payment": {key: "cash"}})
        self.assertNotIn("payment", kinds(result))
        self.assertEqual(result["applied"].get("payment"), "cash")


class RememberedEveryBasis(unittest.TestCase):
    """主会话 11-17 定 C：口径只管问不问，记下的所有口径都用——对话里答过的，网页 / LINE / 后台再推（push.poll、再写一次、
    待处理重推、代录重交）也照用；没记过的照旧（网页口径不问、落默认）。改前这三处网页口径一律不读记忆。"""
    CONFIG = {"revenue_acc": "41-01", "reported_accounts": [{"code": "41-01"}, {"code": "41-02"}]}
    CUSTOMER = choices.supplier_subject("sales", "0105550000002", "Synthetic Customer")

    def test_a_remembered_revenue_account_is_used_outside_the_conversation(self):
        result = resolve(sales(), "sales", config=self.CONFIG, remembered={"account": {choices.REVENUE_SUBJECT: "41-02"}})
        self.assertEqual((result["applied"].get("account"), result["applied"].get("account_from")), ("41-02", "remembered"))
        self.assertNotIn("account", kinds(result))

    def test_a_remembered_revenue_account_no_longer_in_the_chart_falls_back_to_the_default(self):
        result = resolve(sales(), "sales", config=self.CONFIG, remembered={"account": {choices.REVENUE_SUBJECT: "41-99"}})
        self.assertNotIn("account", result["applied"])  # 照旧交 mapper 落连接默认 41-01
        self.assertNotIn("account", kinds(result))       # 网页口径不问

    def test_a_remembered_cash_or_credit_sale_is_used_outside_the_conversation(self):
        result = resolve(sales(), "sales", remembered={"payment": {self.CUSTOMER: "cash"}})
        self.assertEqual(result["applied"].get("payment"), "cash")
        self.assertNotIn("payment", kinds(result))

    def test_a_remembered_sales_service_vat_is_used_outside_the_conversation(self):
        fields = sales(vat="7.00", items=[{"name": "Service", "amount": "100"}])
        subject = choices.sales_service_vat_subject("BK1")
        config = {"reported_customers": [{"code": "C1", "srv": "1"}, {"code": "C2", "srv": "2"}]}
        guided = resolve(fields, "sales", config=config, guided=True, book="BK1")
        self.assertIn(choices.service_vat.KIND, kinds(guided))
        remembered = {choices.service_vat.KIND: {subject: "accrual"}}
        web = resolve(fields, "sales", config=config, book="BK1", remembered=remembered)
        self.assertEqual(web["applied"].get(choices.service_vat.KIND), "accrual")
        # 12-18 起没记过的不分入口都问（网页、LINE 同引导模式）
        self.assertIn(choices.service_vat.KIND, kinds(resolve(fields, "sales", config=config, book="BK1")))


class A7DetailAnswerOnEveryBasis(unittest.TestCase):
    """A7 明细对不上：答过的存在记忆里（键带票号），所有口径都用，不再出题；「只记金额」交 apply_to_payload 写成表头。
    改前：引导口径只出题、从不读已答的值（答完写账又停在「要人选」），网页口径不读。"""
    FIELDS = sales(invoice_number="IV-9", subtotal="100.00", total_amount="107.00",
                   items=[{"name": "A", "amount": "60"}])  # 明细合计 60 对不上税前 100 → mismatch

    def subject(self):
        found = resolve(self.FIELDS, "sales", guided=True)
        return next(item["subject"] for item in found["needed"] if item["kind"] == "detail")

    def test_an_amount_only_answer_is_used_on_every_basis_and_not_asked_again(self):
        remembered = {"detail": {self.subject(): choices.DETAIL_AMOUNT_ONLY}}
        for guided in (True, False):
            result = resolve(self.FIELDS, "sales", guided=guided, remembered=remembered)
            self.assertNotIn("detail", kinds(result), guided)
            self.assertEqual(result["applied"].get("detail"), choices.DETAIL_AMOUNT_ONLY, guided)

    def test_a_skip_answer_is_kept_and_the_payload_is_left_to_stop(self):
        remembered = {"detail": {self.subject(): choices.DETAIL_SKIP}}
        result = resolve(self.FIELDS, "sales", remembered=remembered)
        self.assertEqual(result["applied"].get("detail"), choices.DETAIL_SKIP)
        payload = {"items": [{"name": "A"}], "items_status": "mismatch"}
        choices.apply_to_payload(payload, result["applied"])
        self.assertEqual(payload["items_status"], "mismatch")  # 不动：准备那一步照旧按 items_mismatch 停下

    def test_the_card_remembers_a_detail_answer_but_it_stays_a_per_document_kind(self):
        from pearnly_core.write_precheck import contracts as card

        item = card.normalize_item({"kind": "detail", "subject": self.subject(), "options": [{"code": "skip"}]})
        self.assertTrue(item["remember"])
        self.assertIn("detail", card.PER_DOCUMENT_KINDS)


class EveryKindAnswerIsUsed(unittest.TestCase):
    """守门（主会话 11-17：「题有出、答案没人用」）：共用规则 ``resolve`` 会问的每一类，造一张会问它的单，答一次（记下第一个选项）
    再判——引导口径、网页口径都不再问。新加一类没在这里造场景，测试失败（不允许只断言出题）。"""
    ACCOUNTS = [{"code": "41-01"}, {"code": "52-01"}, {"code": "11-01"}]
    SCENARIOS = {
        "party": (purchase(), "purchase", {"config": {"reported_suppliers": [
            {"code": "S1", "name": NAME, "tax_id": TAX, "branch": "00000"},
            {"code": "S2", "name": NAME, "tax_id": TAX, "branch": "00000"}]}}),
        "account": (purchase(), "purchase", {"config": {"reported_accounts": ACCOUNTS}}),
        "payment": (sales(), "sales", {}),
        "vat": (purchase(document_type="receipt", vat="7.00", payment_status="paid"), "purchase", {}),
        "receipt": (purchase(), "purchase", {"config": {"reported_accounts": ACCOUNTS}, "receipts": [("promptpay", "PromptPay")]}),
        "service_vat": (sales(vat="7.00", items=[{"name": "Service", "amount": "100"}]), "sales",
                        {"config": {"reported_customers": [{"code": "C1", "srv": "1"}, {"code": "C2", "srv": "2"}]}, "book": "BK1"}),
        "pay_method": (purchase(payment_method="โอนเงิน"), "purchase", {"config": {"reported_pay_methods": {"purchase": [
            {"prefix": "TN", "code": "03", "name": "T", "account": "11-02", "account_class": "bank"},
            {"prefix": "SA", "code": "04", "name": "S", "account": "11-03", "account_class": "bank"}], "cash_account": "11-01"}}}),
        "detail": (sales(invoice_number="IV-9", subtotal="100.00", total_amount="107.00", items=[{"name": "A", "amount": "60"}]),
                   "sales", {}),
    }
    # 不经 resolve 出题的类（只读记忆、从不问；或由别的通道问）
    NOT_ASKED = {"department": "整份账套一个，只读不问（用户 10-08）",
                 "item": "存货对照要账套目录，另有 test_express_rules_line_choice 从作答到载荷",
                 "location": "多仓定仓另有 test_express_rules_line_choice / 仓位用例"}

    def answer(self, item):
        options = [o.get("code") for o in item.get("options") or () if o.get("code")]
        return options[0] if options else (item.get("current") or "41-01")

    def test_every_kind_has_a_scenario(self):
        self.assertEqual(set(choices.KINDS) | {choices.DETAIL}, set(self.SCENARIOS) | set(self.NOT_ASKED))

    def test_an_answered_question_is_not_asked_again_on_any_basis(self):
        for kind, (fields, direction, extra) in self.SCENARIOS.items():
            with self.subTest(kind=kind):
                first = resolve(fields, direction, guided=True, **dict(extra))
                asked = [item for item in first["needed"] if item["kind"] == kind]
                self.assertTrue(asked, f"{kind}: the scenario does not ask it")
                # 答案记在题给的键上：同税号几个对方档时是这张票自己的键（``record_subject``，12-14 每批必选），其余是归类键
                remembered = {kind: {item.get("record_subject") or item["subject"]: self.answer(item) for item in asked}}
                for guided in (True, False):
                    again = resolve(fields, direction, guided=guided, remembered=remembered, **dict(extra))
                    self.assertNotIn(kind, kinds(again), (kind, guided))


class PayloadCarriesTheAnswer(unittest.TestCase):
    """守门（主会话 11-17 / 11-19，部署前条件）：每一类答了以后，载荷里那一栏就是答的值——从作答（``applied``，即 ``resolve`` 读到的
    记忆 / 卡上答的）一直到映射器 / ``apply_to_payload`` 出的载荷。新加一类没在 ``WHERE`` 登记断言，测试失败。"""
    # 类 → 断言它的用例（本类里的方法，或别的文件里已有的那条）
    WHERE = {
        "party": "test_party", "item": "test_item", "account": "test_account", "payment": "test_payment",
        "vat": "test_vat", "department": "test_department", "service_vat": "test_service_vat",
        "location": "test_location", "detail": "test_detail",
        "pay_method": "tests/test_express_pay_method.py::test_only_a_plain_cash_document_carries_it",
        "receipt": "tests/test_express_rules_pos_refund.py::test_a_non_cash_refund_keeps_the_receiving_account_of_the_sale",
    }
    BASE = {"account_set": "TEST", "fallback_acc": "51-01", "vat_input_acc": "11-05", "ap_acc": "21-02", "cash_acc": "11-01"}

    def purchase_payload(self, choices_):
        from datetime import date
        from pearnly_core.express_rules.push.mapper import build_express_payload

        fields = {"seller_name": NAME, "seller_tax": TAX, "subtotal": "100.00", "vat": "7.00", "invoice_number": "SYN-9",
                  "document_type": "receipt"}
        history = {"id": "h9", "invoice_date": "2026-09-28", "invoice_no": "SYN-9", "total_amount": "107.00", "fields": fields}
        result = build_express_payload(history, config={**self.BASE, "choices": choices_}, today=date(2026, 9, 28))
        self.assertTrue(result.ok, result.reason)
        return result.payload

    def test_every_kind_has_a_payload_assertion(self):
        self.assertEqual(set(self.WHERE), set(choices.KINDS) | {choices.DETAIL})
        for kind, where in self.WHERE.items():
            if "::" in where:
                path, name = where.split("::")
                self.assertIn(f"def {name}(", (ROOT / path).read_text(encoding="utf-8"), kind)
            else:
                self.assertTrue(callable(getattr(self, where, None)), kind)

    def test_account(self):
        lines = self.purchase_payload({"account": "53-01"})["lines"]
        self.assertIn(("53-01", "D"), [(line["acc"], line["side"]) for line in lines])

    def test_payment(self):
        self.assertEqual(self.purchase_payload({"payment": "cash"})["doctype"], "HP")
        self.assertEqual(self.purchase_payload({"payment": "credit"})["doctype"], "RR")

    def test_vat(self):
        claim = [line["acc"] for line in self.purchase_payload({"vat": "claim", "payment": "cash"})["lines"]]
        expense = [line["acc"] for line in self.purchase_payload({"vat": "expense", "payment": "cash"})["lines"]]
        self.assertIn("11-05", claim)        # 抵进项：进项税一行
        self.assertNotIn("11-05", expense)   # 不抵：并进费用

    def test_party(self):
        payload = choices.apply_to_payload({"direction": "purchase", "supplier": {}}, {"party": "S2"})
        self.assertEqual(payload["supplier"]["code"], "S2")

    def test_item(self):
        payload = choices.apply_to_payload({"direction": "purchase", "items": [{"name": "Ice", "item_mode": "stock_item"}]},
                                           {"items": {choices.norm_name("Ice"): "P-001"}})
        self.assertEqual(payload["items"][0]["code"], "P-001")

    def test_department(self):
        self.assertEqual(choices.apply_to_payload({"direction": "purchase"}, {"department": "D1"})["depcod"], "D1")

    def test_location(self):
        payload = choices.apply_to_payload({"direction": "purchase", "items": [{"name": "Ice", "item_mode": "stock_item"}]},
                                           {"locations": {choices.norm_name("Ice"): "02"}})
        self.assertEqual(payload["items"][0]["loccod"], "02")

    def test_service_vat(self):
        payload = choices.apply_to_payload({"direction": "purchase"}, {choices.service_vat.KIND: "accrual"})
        self.assertEqual(payload[choices.service_vat.PAYLOAD_KEY], choices.service_vat.chosen_value("accrual"))

    def test_detail(self):
        payload = choices.apply_to_payload({"direction": "sales", "items": [{"name": "A"}], "items_status": "mismatch"},
                                           {"detail": choices.DETAIL_AMOUNT_ONLY})
        self.assertEqual((payload["items"], payload["items_status"], payload["detail_choice"]),
                         ([], "empty", choices.DETAIL_AMOUNT_ONLY))


class GuidedOnlyGatesAsking(unittest.TestCase):
    """守门（主会话 11-17 定 C）：``resolve`` 里条件带 ``guided`` 的分支只许决定出不出题，不许在里面读记忆（``chosen(``）——
    读记忆在引导分支里 = 别的口径用不上对话里答过的，后台再推落默认值（记错科目）。"""

    def test_no_memory_read_sits_under_a_guided_condition(self):
        import ast

        source = (ROOT / "apps/pearnly_core/pearnly_core/express_rules/push/choices.py").read_text(encoding="utf-8")
        resolve_fn = next(node for node in ast.parse(source).body
                          if isinstance(node, ast.FunctionDef) and node.name == "resolve")
        found = []
        for node in ast.walk(resolve_fn):
            if isinstance(node, ast.If) and "guided" in ast.unparse(node.test):
                for inner in (n for stmt in node.body for n in ast.walk(stmt)):
                    if isinstance(inner, ast.Call) and ast.unparse(inner.func) == "chosen":
                        found.append(f"line {inner.lineno}: {ast.unparse(node.test)}")
        self.assertEqual(found, [])


class A14Revenue(unittest.TestCase):
    CONFIG = {"revenue_acc": "41-01", "reported_accounts": [{"code": "41-01"}, {"code": "41-02"}]}

    def test_connection_default_is_only_a_proposal(self):
        self.assertNotIn("account", kinds(resolve(sales(), "sales", config=self.CONFIG)))
        result = resolve(sales(), "sales", config=self.CONFIG, guided=True)
        item = next(item for item in result["needed"] if item["kind"] == "account")
        self.assertEqual(item["subject"], choices.REVENUE_SUBJECT)
        self.assertEqual(item["current"], "41-01")

    def test_remembered_revenue_account_is_applied(self):
        result = resolve(sales(), "sales", config=self.CONFIG, guided=True,
                         remembered={"account": {choices.REVENUE_SUBJECT: "41-02"}})
        self.assertNotIn("account", kinds(result))
        self.assertEqual(result["applied"]["account"], "41-02")

    def test_mapped_account_is_not_asked(self):
        self.assertNotIn("account", kinds(resolve(sales(), "sales", config=self.CONFIG, guided=True,
                                                  account_resolved=True)))


class A12SalesMapperHonoursAnswer(unittest.TestCase):
    """销项映射认引导卡上的答案（``config["choices"]["payment"]``），同进项。"""
    CONFIG = {"account_set": "DATAT", "revenue_acc": "41-01-01-00", "vat_output_acc": "21-05-01-00", "ar_acc": "11-03-01-00"}
    HISTORY = {"id": "s1", "invoice_date": "2015-12-31", "invoice_no": "IV581231-001", "total_amount": "107.00",
               "fields": {"buyer_name": "Synthetic Customer", "subtotal": "100.00", "vat": "7.00",
                          "invoice_number": "IV581231-001"}}

    def build(self, payment=None, source="remembered", key="doctype"):
        from datetime import date
        from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload
        config = dict(self.CONFIG, **({"choices": {"payment": payment, "payment_from": source}} if payment else {}))
        result = build_express_sales_payload(self.HISTORY, config=config, today=date(2026, 9, 21))
        self.assertTrue(result.ok, result.reason)
        return result.payload[key]

    def test_what_decided_the_payment_is_recorded_as_it_was(self):
        # 12-23：原来记住的 / 任务默认的都写成本票人工裁决，CC 说成「你选的」；进项一直是对的
        self.assertEqual([self.build("credit", source, "doctype_src") for source in ("remembered", "task_default", "company_rule")],
                         ["remembered", "task_default", "company_rule"])

    def test_a_sale_whose_payment_cannot_be_read_is_asked_at_every_entry(self):
        for method, kind, asked in (("ไม่ใช่เงินสด", "tax_invoice", True), ("□ เงินสด □ โอน", "tax_invoice", True), ("", "tax_invoice", True), ("", "receipt", False),
                                    ("ชำระผ่านธนาคาร", "receipt", False), ("unpaid", "receipt", True), ("unpaid", "tax_invoice", False)):
            result = resolve(sales(document_type=kind, payment_method=method, payment_status=""), "sales")
            self.assertEqual("payment" in kinds(result), asked, (method, kind))

    def test_answer_cash_makes_hs(self):
        self.assertEqual(self.build(), "IV")
        self.assertEqual(self.build("cash"), "HS")
        self.assertEqual(self.build("credit"), "IV")


class SalesServiceVat(unittest.TestCase):
    """主会话 11-12：赊销带服务品时销项税口径按这本账套的销项历史定（客户档读回的口径串并集），定不了问一次、按账套记住；
    以前直写写死 1、代录 Express 弹框引擎不认。客户档没带口径串（CC 桌面版还没报）时不问。"""

    def config(self, *srv):
        return {"reported_customers": [{"code": f"C{i}", "name": f"c{i}", "srv": v} for i, v in enumerate(srv)]}

    def fields(self):
        return sales(vat="7", items=[{"name": "Service fee", "qty": "1", "subtotal": "100"}])

    def test_mixed_history_is_asked_once_per_book(self):
        result = resolve(self.fields(), "sales", config=self.config("1", "2"), guided=True, book="T9")
        item = next(i for i in result["needed"] if i["kind"] == "service_vat")
        self.assertEqual(item["subject"], choices.sales_service_vat_subject("T9"))
        self.assertEqual([o["code"] for o in item["options"]], ["accrual", "cash_basis"])

    def test_one_way_history_decides(self):
        result = resolve(self.fields(), "sales", config=self.config("2", "2", "0"), guided=True)
        self.assertNotIn("service_vat", kinds(result))
        # 定下的口径要上载荷（CC 桌面版销项不自己读历史，不带就写 1）；非引导入口同样照历史写
        self.assertEqual(result["applied"]["service_vat"], "2")
        self.assertEqual(resolve(self.fields(), "sales", config=self.config("1"))["applied"]["service_vat"], "1")

    def test_remembered_is_applied(self):
        result = resolve(self.fields(), "sales", config=self.config("1", "2"), guided=True, book="T9",
                         remembered={"service_vat": {choices.sales_service_vat_subject("T9"): "cash_basis"}})
        self.assertEqual(result["applied"]["service_vat"], "cash_basis")

    def test_no_history_reported_is_not_asked(self):
        self.assertNotIn("service_vat", kinds(resolve(self.fields(), "sales", config=self.config(), guided=True)))

    def test_cash_sale_is_not_asked(self):
        self.assertNotIn("service_vat", kinds(resolve(sales(vat="7", payment_status="paid"), "sales",
                                                      config=self.config("1", "2"), guided=True)))

    def test_every_entry_asks_when_the_history_is_mixed(self):
        # 12-18 主会话：销项这道题不分入口都问（同 12-04 进项）；原来非引导入口静默写 1
        result = resolve(self.fields(), "sales", config=self.config("1", "2"))
        self.assertIn("service_vat", kinds(result))
        self.assertNotIn("service_vat", result["applied"])

    def test_a_task_preset_answers_it_without_asking(self):
        # 定时任务 / 文件夹的服务税口径预设经 ``fixed`` 进来，销项与进项同一个字段
        result = resolve(self.fields(), "sales", config=self.config("1", "2"), fixed={"service_vat": "cash_basis"})
        self.assertNotIn("service_vat", kinds(result))
        self.assertEqual(result["applied"]["service_vat"], "cash_basis")

    def test_the_history_survives_the_report_sanitizer(self):
        # 12-18：服务端净化客户档（`report_rules.CUSTOMER_KEYS`，ERP `express.facts` / Cowork `connections.reports` 都走它）
        # 原来丢掉 srv，上面几条直接塞配置测不到；这里从 CC 报的原样行走一遍净化再判
        from pearnly_core.cc_desktop.wire import report_rules
        raw = [{"code": "C1", "name": "c1", "tax_id": "", "srv": "1"}, {"code": "C2", "name": "c2", "srv": "2"}]
        config = {"reported_customers": report_rules.sanitize_catalog(raw, report_rules.CUSTOMER_KEYS)}
        self.assertEqual([row.get("srv") for row in config["reported_customers"]], ["1", "2"])
        self.assertIn("service_vat", kinds(resolve(self.fields(), "sales", config=config, guided=True, book="T9")))


class SalesServiceVatPayload(unittest.TestCase):
    """销项口径的载荷（与 CC 桌面版窗口 11-12 对定）：沿用 ``srv_vattyp``、不进 GUIDED_KEYS；销项单带 ``2`` 才盖 21，``1`` 与旧写法相同不盖。"""

    def payload(self, **extra):
        return {"direction": "sales", "doctype": "IV", "payload_version": 1, "items": [], **extra}

    def test_answer_goes_on_the_sales_payload(self):
        made = choices.apply_to_payload(self.payload(), {"service_vat": "cash_basis"})
        self.assertEqual(made["srv_vattyp"], "2")

    def test_two_is_version_21_and_one_is_not(self):
        from pearnly_core.express_rules.push import common
        self.assertEqual(common.finalize_payload(self.payload(srv_vattyp="2"))["payload_version"], 21)
        self.assertLess(common.finalize_payload(self.payload(srv_vattyp="1"))["payload_version"], 21)
        self.assertNotIn("srv_vattyp", common.GUIDED_KEYS["header"])

    def test_purchase_unchanged(self):
        made = choices.apply_to_payload({"direction": "purchase", "payload_version": 1}, {"service_vat": "cash_basis"})
        self.assertEqual((made["srv_vattyp"], made["payload_version"]), ("2", 13))


class ProductsPassGuided(unittest.TestCase):
    """两产品把「在 CC 对话里」交给共用规则：Cowork 推送评估 → ``push/express/decide.decide(guided=)``，ERP ``express/prepare``。"""

    def test_cowork_decide_passes_it_on(self):
        sys.path.insert(0, str(ROOT / "apps/pearnly_cowork"))
        from pearnly_cowork.push.express import decide
        seen = {}
        original = choices.resolve

        def spy(*args, **kw):
            seen.update(kw)
            return original(*args, **kw)

        choices.resolve = spy
        try:
            decide.decide(purchase(payment_status="partial"), direction="purchase", posting_kind=None, config={},
                          remembered={}, guided=True)
        finally:
            choices.resolve = original
        self.assertTrue(seen.get("guided"))

    def test_both_products_read_the_shared_switch(self):
        cowork = (ROOT / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py").read_text(encoding="utf-8")
        erp = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/prepare.py").read_text(encoding="utf-8")
        for source in (cowork, erp):
            self.assertIn("guided=assistant_guided.active()", source)


class NotGuidedUnchanged(unittest.TestCase):
    def test_without_guided_nothing_new_is_asked(self):
        for fields, direction in ((purchase(payment_status="partial"), "purchase"), (sales(), "sales")):
            self.assertEqual(resolve(fields, direction), resolve(fields, direction, guided=False))


if __name__ == "__main__":
    unittest.main()
