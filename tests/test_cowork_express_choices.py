"""账套选择（`push/express/choices.py`）：压测里系统猜不准的几类，要人选一次、记住后同类自动套用。"""
import unittest
from pathlib import Path

from pearnly_core.express_rules.push import choices as C

BIGC = "0107536000633"
SUPPLIER = "0105536080112"
CUSTOMERS = [{"code": "BIG C", "name": "บิ๊กซี ซูเปอร์เซ็นเตอร์", "tax_id": BIGC, "branch": "00000"},
             {"code": "BIG C -001", "name": "บิ๊กซี (สาขา-พลับพลาไชย)", "tax_id": BIGC, "branch": "00000"},
             {"code": "BIG C -002", "name": "บิ๊กซี (สาขา-ซอยประชุม)", "tax_id": BIGC, "branch": "00000"},
             {"code": "พ003", "name": "พาวเวอร์วัน", "tax_id": "0105562132302", "branch": "00000"}]
UNSOLD = [{**row, "cash": "0"} for row in CUSTOMERS]  # 电脑报过现销张数、一张都没有（D-199）
SUPPLIERS = [{"code": "B004", "name": "BANGCHAK GREENNET CO.,LTD.", "tax_id": SUPPLIER, "branch": "00000"}]
PRODUCTS = [{"code": "น้ำแข็งแพ็ค", "name": "น้ำแข็งแพ็ค", "kind": "stock"},
            {"code": "DM-R22", "name": "DM-น้ำยา R22", "kind": "stock"}]
ACCOUNTS = [{"code": "53-05-02-00", "name": "ค่าน้ำมัน"}, {"code": "11-04-02-00", "name": "ซื้อ"}]
CONFIG = {"reported_customers": CUSTOMERS, "reported_suppliers": SUPPLIERS, "reported_products": PRODUCTS,
          "reported_accounts": ACCOUNTS}


def sale(**fields):
    return {"buyer_name": "บมจ.บิ๊กซี ซูเปอร์เซ็นเตอร์ (สาขา-ซอยประชุม)", "buyer_tax": BIGC, "buyer_branch": "00000",
            "items": [{"name": "น้ำแข็งหลอด", "qty": "40", "price": "6.7", "subtotal": "268"}],
            "payment_status": "unpaid", **fields}  # 付款写明：这里看的是别的题


def purchase(**fields):
    return {"seller_name": "BANGCHAK GREENNET CO.,LTD.", "seller_tax": SUPPLIER, "seller_branch": "00000",
            "buyer_name": "บริษัท ของเรา จำกัด", "buyer_tax": "0105500000123", "document_type": "tax_invoice", "vat": "20.48",
            "total_amount": "313.00", **fields}


def kinds(result):
    return [item["kind"] for item in result["needed"]]


class Choices(unittest.TestCase):
    def test_several_customers_with_one_tax_id_are_asked_and_the_answer_applies_to_that_document(self):
        first = C.resolve(sale(), direction="sales", posting_kind="stock", config=CONFIG, remembered={})
        party = next(item for item in first["needed"] if item["kind"] == "party")
        self.assertEqual([row["code"] for row in party["options"]], ["BIG C", "BIG C -001", "BIG C -002"])
        # 票面品名（客户的叫法）对不上 Express 存货名 → 也问一次
        item = next(item for item in first["needed"] if item["kind"] == "item")
        # 同税号几个档：答案记在这张票自己的键上（12-14 每批必选，不跨批）
        remembered = {"party": {party["record_subject"]: "BIG C -002"}, "item": {item["subject"]: "น้ำแข็งแพ็ค"}}
        second = C.resolve(sale(), direction="sales", posting_kind="stock", config=CONFIG, remembered=remembered)
        self.assertEqual(second["needed"], [])
        self.assertEqual(second["applied"]["party"], "BIG C -002")
        payload = {"direction": "sales", "customer": {"code": "", "customer_new": True},
                   "items": [{"name": "น้ำแข็งหลอด", "item_mode": "stock_sale"}], "payload_version": 1}
        C.apply_to_payload(payload, second["applied"])
        self.assertEqual(payload["customer"], {"code": "BIG C -002", "customer_new": False})
        self.assertEqual((payload["items"][0]["code"], payload["payload_version"]), ("น้ำแข็งแพ็ค", 2))

    def test_the_same_customer_read_with_a_slightly_different_name_is_not_asked_again(self):
        """11-08 生产：同一个客户，识别一张读成「ซูเปอร์」、一张读成「ซุเปอร์」，归类键带名称就成了两个，又问了一遍。
        同税号同分店记过、只有一个值就照用；记过两个不同的照常问。12-14 起只在同税号**至多一个档**时这样（几个档时见
        `PartyMarks`：写法回退正是 12-14 把一个分店的答案套到别的分店的那一步）。"""
        one = {**CONFIG, "reported_customers": [{"code": "BIG C", "name": "บิ๊กซี ซูเปอร์เซ็นเตอร์", "tax_id": BIGC,
                                                  "branch": "00001"}]}
        first = C.resolve(sale(), direction="sales", posting_kind="stock", config=one, remembered={})
        party = next(item for item in first["needed"] if item["kind"] == "party")
        remembered = {"party": {party["subject"]: "BIG C"}}
        variant = sale(buyer_name="บมจ.บิ๊กซี ซุเปอร์เซ็นเตอร์ (สาขา-ซอยประชุม)")
        again = C.resolve(variant, direction="sales", posting_kind="stock", config=one, remembered=remembered)
        self.assertNotIn("party", kinds(again))
        self.assertEqual(again["applied"]["party"], "BIG C")
        mixed = {"party": {party["subject"]: "BIG C", party["subject"].rsplit("|", 1)[0] + "|other": "BIG C -9"}}
        unsure = C.resolve(variant, direction="sales", posting_kind="stock", config=one, remembered=mixed)
        self.assertIn("party", kinds(unsure))  # 同税号同分店记过两个不同的：照常问，不猜
        # 同税号几个档：写法不同的旧答案不再套（12-14）
        several = C.resolve(variant, direction="sales", posting_kind="stock", config=CONFIG,
                            remembered={"party": {C.party_subject("sales", BIGC, "00000", sale()["buyer_name"]): "BIG C -002"}})
        self.assertIn("party", kinds(several))

    def test_a_branch_the_record_does_not_have_asks_instead_of_creating_a_duplicate(self):
        # 压测：分店 00113 读成 00013，小助手按分店找不到就新建了 B010
        result = C.resolve(purchase(seller_branch="00013", posting_payment_manual="credit"), direction="purchase",
                           posting_kind="service", config=CONFIG, remembered={})
        self.assertIn("party", kinds(result))
        # 选「新建」：照票面新建，不再拦
        subject = next(item["subject"] for item in result["needed"] if item["kind"] == "party")
        chosen = C.resolve(purchase(seller_branch="00013", posting_payment_manual="credit"), direction="purchase",
                           posting_kind="service", config=CONFIG,
                           remembered={"party": {subject: C.NEW}, "account": {C.supplier_subject(
                               "purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD."): "53-05-02-00"}})
        self.assertEqual(chosen["needed"], [])
        payload = {"direction": "purchase", "supplier": {"code": "", "supplier_new": True}, "items": []}
        C.apply_to_payload(payload, chosen["applied"])
        self.assertTrue(payload["supplier"]["confirmed_new"])

    def test_a_single_matching_party_and_known_item_names_do_not_ask(self):
        fields = sale(buyer_name="พาวเวอร์วัน", buyer_tax="0105562132302",
                      items=[{"name": "น้ำแข็งแพ็ค", "qty": "1", "subtotal": "5"}])
        self.assertEqual(C.resolve(fields, direction="sales", posting_kind="stock", config=CONFIG,
                                   remembered={})["needed"], [])

    def test_a_service_purchase_needs_its_expense_account_and_payment_once(self):
        result = C.resolve(purchase(), direction="purchase", posting_kind="service", config=CONFIG, remembered={})
        self.assertEqual(sorted(kinds(result)), ["account", "payment"])
        # 科目映射（分类 → 科目）已定就不问科目
        mapped = C.resolve(purchase(), direction="purchase", posting_kind="service", config=CONFIG,
                           remembered={}, account_resolved=True)
        self.assertEqual(kinds(mapped), ["payment"])
        # 票上会计改过付款方式：不问，并交给调用方按这家记下
        explicit = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase",
                             posting_kind="service", config=CONFIG, remembered={}, account_resolved=True)
        self.assertEqual((explicit["needed"], explicit["applied"]["remember_payment"]), ([], "credit"))

    def test_a_receipt_with_vat_asks_whether_to_claim_it(self):
        result = C.resolve(purchase(document_type="receipt", posting_payment_manual="credit"), direction="purchase",
                           posting_kind="service", config=CONFIG, remembered={}, account_resolved=True)
        self.assertEqual(kinds(result), ["vat"])

    def test_the_vat_question_carries_the_suppliers_express_history(self):
        # 12-03：这家在 Express 里有税额的单的抵扣口径串（CC 桌面版上报 ivt）带在题上，卡片据此推荐；旧版没报的不带
        slip = purchase(document_type="simplified_tax_invoice", posting_payment_manual="credit")
        claimed = {**CONFIG, "reported_suppliers": [{**SUPPLIERS[0], "ivt": "Y"}]}
        for config, want in ((claimed, "Y"), (CONFIG, None)):
            result = C.resolve(slip, direction="purchase", posting_kind="service", config=config, remembered={},
                               account_resolved=True)
            question = next(item for item in result["needed"] if item["kind"] == "vat")
            self.assertEqual(question.get("history"), want)
        # 记住过的照旧直接用，不再问
        subject = C.supplier_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.")
        kept = C.resolve(slip, direction="purchase", posting_kind="service", config=claimed,
                         remembered={"vat": {subject: "expense"}}, account_resolved=True)
        self.assertEqual((kinds(kept), kept["applied"]["vat"]), ([], "expense"))

    def test_a_remembered_value_that_left_express_is_asked_again(self):
        subject = C.supplier_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.")
        result = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                           config=CONFIG, remembered={"account": {subject: "99-99-99-99"}})
        needed = next(item for item in result["needed"] if item["kind"] == "account")
        self.assertEqual(needed["current"], "99-99-99-99")

    def test_an_applied_account_says_whether_it_was_remembered_or_the_task_default(self):
        # 测试窗口第 2 轮（F19 后续）：科目哪来的一并给出（写进载荷 account_source）
        subject = C.supplier_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.")
        plain = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                          config=CONFIG, remembered={"account": {subject: "53-05-02-00"}})
        ruled = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                          config=CONFIG, remembered={"account": {subject: "53-05-02-00"}},
                          fixed={"account": "11-04-02-00"})
        self.assertEqual((plain["applied"]["account"], plain["applied"]["account_from"]), ("53-05-02-00", "remembered"))
        self.assertEqual((ruled["applied"]["account"], ruled["applied"]["account_from"]), ("11-04-02-00", "task_default"))
        mapped = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                           config=CONFIG, remembered={}, account_resolved=True)
        self.assertNotIn("account_from", mapped["applied"])  # 科目映射定的由映射器记 category_map

    def test_department_is_not_asked_but_a_remembered_one_is_used(self):
        # 用户 2026-10-08：部门不再问（没选过由小助手取单据簿默认部门或不记）；以前选过 / 自动录入规则设的照用
        config = {**CONFIG, "reported_departments": [{"code": "SUTI", "name": "สาขาที่ 1"},
                                                     {"code": "HQ", "name": "สำนักงานใหญ่"}]}
        result = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                           config=config, remembered={}, account_resolved=True)
        self.assertEqual(kinds(result), [])
        self.assertNotIn("department", result["applied"])
        done = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                         config=config, remembered={"department": {"*": "SUTI"}}, account_resolved=True)
        payload = C.apply_to_payload({"direction": "purchase", "supplier": {}, "items": []}, done["applied"])
        self.assertEqual((payload["depcod"], payload["payload_version"]), ("SUTI", 2))

    def test_without_reported_masters_nothing_is_asked(self):
        # 部门没报上来：不拦。对方资料从未读回（12-14 用户定）：不知道同税号有几个档，整批停在等主档（``unread``），不套记忆、
        # 不交电脑自己找；读回了确实 0 条照旧（新账套第一张单走新建）
        result = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                           config={}, remembered={"party": {"x": "B004"}}, account_resolved=True)
        self.assertEqual([(item["kind"], item.get("unread")) for item in result["needed"]], [("party", True)])
        self.assertNotIn("party", result["applied"])
        empty = C.resolve(purchase(posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                          config={"reported_suppliers": []}, remembered={}, account_resolved=True)
        self.assertEqual(empty["needed"], [])

    def test_names_compare_without_legal_forms(self):
        self.assertEqual(C.norm_name("บมจ.บิ๊กซี ซูเปอร์เซ็นเตอร์"), C.norm_name("บิ๊กซี\xa0ซูเปอร์เซ็นเตอร์ จำกัด (มหาชน)"))


class FolderRuleDefaults(unittest.TestCase):
    """自动录入规则的默认值只管这条规则的票：当这张票的选择用、优先于账套记过的，不进账套记忆（用户 2026-10-08）。"""

    def test_rule_values_win_for_this_document_only(self):
        subject = C.supplier_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.")
        remembered = {"payment": {subject: "credit"}}
        plain = C.resolve(purchase(), direction="purchase", posting_kind="service", config=CONFIG,
                          remembered=remembered, account_resolved=True)
        ruled = C.resolve(purchase(), direction="purchase", posting_kind="service", config=CONFIG,
                          remembered=remembered, account_resolved=True, fixed={"payment": "cash", "vat": "claim"})
        self.assertEqual(plain["applied"].get("payment"), "credit")
        self.assertEqual(ruled["applied"].get("payment"), "cash")
        # 哪来的一并给出（写进载荷 doctype_src，CC 推送结果据此说清，验收 F19）
        self.assertEqual(plain["applied"].get("payment_from"), "remembered")
        self.assertEqual(ruled["applied"].get("payment_from"), "task_default")
        self.assertNotIn("payment", {item["kind"] for item in ruled["needed"]})


class PaymentWrittenOnTheInvoice(unittest.TestCase):
    """票面写明现购 / 赊购就照票面；任务默认值与这家记过的只管票面没写的（10-09 实测）。"""

    def test_written_cash_beats_the_task_default_and_the_remembered_choice(self):
        subject = C.supplier_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.")
        for written in ({"payment_status": "paid"}, {"payment_method": "เงินสด"}, {"payment_status": "credit"}):
            result = C.resolve(purchase(**written), direction="purchase", posting_kind="service", config=CONFIG,
                               remembered={"payment": {subject: "credit"}}, account_resolved=True,
                               fixed={"payment": "cash" if written.get("payment_status") == "credit" else "credit"})
            self.assertNotIn("payment", result["applied"], written)
            self.assertNotIn("payment", {item["kind"] for item in result["needed"]})

    def test_unwritten_payment_takes_the_task_default(self):
        result = C.resolve(purchase(), direction="purchase", posting_kind="service", config=CONFIG,
                           remembered={}, account_resolved=True, fixed={"payment": "cash"})
        self.assertEqual(result["applied"].get("payment"), "cash")


WAREHOUSES = [{"code": "01", "name": "คลังหลัก", "main": "1", "used": "1"}, {"code": "02", "name": "คลัง 2"},
              {"code": "30", "name": "สาขา", "used": "1"}]
ICE = "น้ำแข็งแพ็ค"


class Locations(unittest.TestCase):
    """多仓账套的库存行进哪个仓（11-08，评估 docs/work/2026-11-07-cowork-express-warehouse-评估.md 第 6 节 0–4 条）。"""

    def resolve(self, config_extra=None, remembered=None, location="", **fields):
        config = {**CONFIG, "reported_warehouses": WAREHOUSES, **(config_extra or {})}
        items = [{"name": ICE, "qty": "2", "price": "10", "subtotal": "20", **({"location": location} if location else {})}]
        return C.resolve(purchase(posting_payment_manual="credit", items=items, **fields), direction="purchase",
                         posting_kind="stock", config=config, remembered=remembered or {})

    def subject(self):
        return C.item_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.", ICE)

    def test_one_warehouse_in_use_or_an_old_cc_asks_nothing(self):
        # 第 0 条：在用的仓（代码表模板自带的 02 没动过）不到两个、旧版 CC 不报仓库 → 不问、不带仓码
        for extra in ({"reported_warehouses": WAREHOUSES[:2]}, {"reported_warehouses": None}):
            result = self.resolve(extra)
            self.assertNotIn("location", kinds(result))
            self.assertNotIn("locations", result["applied"])

    def test_an_unsettled_line_is_asked_by_line_without_recommending_a_warehouse(self):
        # 按这一行问（归类键同存货对照，答了按这件东西记住），只列在用的仓；不预选主仓（用户 12-04「都不推荐默认仓」）。
        # 原来问一次整本账套的默认仓（``*``）、预选主仓
        item = next(item for item in self.resolve()["needed"] if item["kind"] == "location")
        self.assertEqual((item["subject"], item["label"], item["current"]), (self.subject(), ICE, ""))
        self.assertEqual([row["code"] for row in item["options"]], ["01", "30"])

    def test_every_entry_asks_so_unattended_pushes_stop_instead_of_writing_the_main_warehouse(self):
        # 用户 12-05「a吧，进待处理就好了」：自动推 / 定时任务 / 文件夹收单不再悄悄写主仓，停在「要人选」进待处理
        # （11-08「不问就照写主仓」作废；参数 ask_location 已删）
        result = self.resolve()
        self.assertEqual((kinds(result), result["applied"].get("locations")), (["location"], None))
        answered = self.resolve(remembered={"location": {self.subject(): "30"}})  # 待处理里当场选了、按这件东西记住
        self.assertEqual((kinds(answered), answered["applied"]["locations"]), ([], {C.item_norm(ICE): "30"}))

    def test_order_is_line_pick_then_line_memory_and_the_old_book_default_no_longer_decides(self):
        # 12-05 用户定 A：整本账套的旧默认仓（``*``）不再用来定仓，只认行上自带的与按这件东西记住的；没有就问
        line_memory = {"location": {self.subject(): "30", "*": "01"}}
        self.assertIn("location", kinds(self.resolve(remembered={"location": {"*": "30"}})))
        self.assertEqual(self.resolve(remembered=line_memory)["applied"]["locations"], {C.item_norm(ICE): "30"})
        picked = self.resolve(remembered={"location": {"*": "30"}}, location="01")
        # 人在这一行选了主仓：不带仓码（载荷同以前），并按这一行记下
        self.assertNotIn("locations", picked["applied"])
        self.assertEqual(picked["applied"]["remember_locations"], {self.subject(): {"value": "01", "label": ICE}})
        self.assertEqual(picked["needed"], [])

    def test_a_remembered_warehouse_that_left_express_is_asked_again(self):
        result = self.resolve(remembered={"location": {self.subject(): "99"}})
        self.assertIn("location", kinds(result))

    def test_the_payload_carries_the_code_on_stock_lines_only(self):
        applied = self.resolve(remembered={"location": {self.subject(): "30"}})["applied"]
        payload = {"direction": "purchase", "supplier": {"code": "B004"}, "payload_version": 1,
                   "items": [{"name": ICE, "item_mode": "stock_item"}, {"name": ICE, "item_mode": "expense"}]}
        C.apply_to_payload(payload, applied)
        self.assertEqual([item.get("loccod") for item in payload["items"]], ["30", None])

    def test_a_stock_line_with_no_settled_warehouse_never_becomes_a_payload(self):
        # 交单前兜底（12-05 真机 HP691205-015）：多仓里有库存行没定仓，不出载荷（不按主仓写），任何入口漏问都兜得住
        applied = self.resolve(remembered={"location": {self.subject(): "30"}})["applied"]
        payload = {"direction": "purchase", "items": [{"name": "ของอื่น", "item_mode": "stock_item"}]}
        with self.assertRaises(C.LocationUndecided):
            C.apply_to_payload(payload, applied)
        main = self.resolve(remembered={"location": {"*": "30"}}, location="01")["applied"]   # 人选了主仓：定了，照写
        C.apply_to_payload({"direction": "purchase", "items": [{"name": ICE, "item_mode": "stock_item"}]}, main)
        own = {"direction": "purchase", "items": [{"name": "ของอื่น", "item_mode": "stock_item", "loccod": "30"}]}
        C.apply_to_payload(own, applied)                                                       # 行上自带仓：照写

    def test_the_guard_matches_long_names_and_covers_lines_the_rule_did_not_see(self):
        # 代码审查 12-05：长品名按前 50 字对上已定的仓；规则一行库存行都没认出来时，多仓照样核载荷里的库存行
        long = "น้ำแข็ง" * 12
        applied = {"multi_warehouse": True, "location_settled": {C.item_norm(long[:50]): "30"},
                   "locations": {C.item_norm(long[:50]): "30"}}
        payload = {"direction": "purchase", "items": [{"name": long, "item_mode": "stock_item"}]}
        C.apply_to_payload(payload, applied)
        self.assertEqual(payload["items"][0]["loccod"], "30")
        result = C.resolve(purchase(posting_payment_manual="credit", items=[]), direction="purchase", posting_kind=None,
                           config={**CONFIG, "reported_warehouses": WAREHOUSES}, remembered={}, account_resolved=True)
        self.assertTrue(result["applied"].get("multi_warehouse"))
        with self.assertRaises(C.LocationUndecided):
            C.apply_to_payload({"direction": "purchase", "items": [{"name": "X", "item_mode": "stock_item"}]},
                               result["applied"])

    def test_an_open_item_question_is_answered_before_its_warehouse_is_asked(self):
        # 存货对照还在问（行没声明、名字对不上）：答了才知道是不是库存行，这一轮不问仓；答成存货重判再按行问（12-05 起按行问）
        items = [{"name": "ของใหม่", "qty": "1", "price": "5", "subtotal": "5"}]
        result = C.resolve(purchase(posting_payment_manual="credit", items=items), direction="purchase", posting_kind=None,
                           config={**CONFIG, "reported_warehouses": WAREHOUSES}, remembered={}, account_resolved=True,
                           undeclared_lines=True)
        self.assertEqual(kinds(result), ["item"])
        key = C.item_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.", "ของใหม่")
        again = C.resolve(purchase(posting_payment_manual="credit", items=items), direction="purchase", posting_kind=None,
                          config={**CONFIG, "reported_warehouses": WAREHOUSES}, remembered={"item": {key: C.NEW}},
                          account_resolved=True, undeclared_lines=True)
        self.assertEqual(kinds(again), ["location"])


class ExpenseAccountAfterItem(unittest.TestCase):
    """费用科目题等物料题（12-22）：没声明的行名字对不上时，物料题答了「记费用」才问科目；选「新建」成库存品，科目题不该留在卡上。"""

    PARTY = ("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.")
    ONE = [{"name": "ของใหม่", "qty": "1", "price": "5", "subtotal": "5"}]

    FULL = {"buyer_tax": BIGC, "buyer_name": "บิ๊กซี", "invoice_number": "NG-1", "subtotal": "292.52"}   # 完整税票：科目按行问
    SLIP = {"document_type": "simplified_tax_invoice", "vat": ""}   # 简易税票：科目按整家对方问

    def resolve(self, items, remembered=None, fields=None, **more):
        return C.resolve(purchase(posting_payment_manual="credit", items=items, **(self.FULL if fields is None else fields)),
                         direction="purchase", posting_kind=None, config=CONFIG, remembered=remembered or {}, undeclared_lines=True, **more)

    def test_the_account_waits_for_the_item_and_comes_after_it(self):
        result = self.resolve(self.ONE)
        self.assertEqual(kinds(result), ["item", "account"])   # 一次只出一题的入口照这个顺序：先物料
        item, account = result["needed"]
        self.assertEqual(account["when"], {"kind": "item", "subject": item["subject"], "value": C.EXPENSE})
        self.assertTrue(C.conditional(account, result["needed"]))
        self.assertFalse(C.conditional(item, result["needed"]))
        # 简易税票只有一行时同样等
        self.assertEqual(self.resolve(self.ONE, fields=self.SLIP)["needed"][1]["when"]["value"], C.EXPENSE)

    def test_after_the_item_is_answered_only_an_expense_line_is_asked(self):
        key = C.item_subject(*self.PARTY, "ของใหม่")
        self.assertEqual(kinds(self.resolve(self.ONE, {"item": {key: C.NEW}})), [])
        asked = self.resolve(self.ONE, {"item": {key: C.EXPENSE}})
        self.assertEqual(kinds(asked), ["account"])
        self.assertNotIn("when", asked["needed"][0])

    def test_each_line_waits_for_its_own_item(self):
        items = [*self.ONE, {"name": "ของใหม่ 2", "qty": "1", "price": "5", "subtotal": "5"}]
        first = C.item_subject(*self.PARTY, "ของใหม่")
        result = self.resolve(items, {"item": {first: C.EXPENSE}})
        waits = {row["label"]: "when" in row for row in result["needed"] if row["kind"] == "account"}
        self.assertEqual(waits, {"ของใหม่": False, "ของใหม่ 2": True})

    def test_the_account_for_the_whole_document_waits_for_every_item(self):
        # 用户 12-22：费用科目题都等物料题答完。简易税票科目按整家对方问：几行都还没定时等全部，答完有一行记费用才问
        two = [*self.ONE, {"name": "ของใหม่ 2", "qty": "1", "price": "5", "subtotal": "5"}]
        first, second = (C.item_subject(*self.PARTY, row["name"]) for row in two)
        ask = lambda **item: self.resolve(two, {"item": {{"a": first, "b": second}[key]: value for key, value in item.items()}}, fields=self.SLIP)["needed"]
        needed = ask()
        self.assertEqual([row["kind"] for row in needed], ["item", "item", "account"])
        self.assertEqual(needed[2]["when"], {"kind": "item", "subjects": [first, second], "value": C.EXPENSE})
        self.assertTrue(C.conditional(needed[2], needed))
        self.assertFalse(C.conditional(needed[2], [needed[2]]))
        # 一行已定记费用：科目一定要问，但仍等另一行的物料答完（答什么都问）
        needed = ask(a=C.EXPENSE)
        self.assertEqual(needed[-1]["when"], {"kind": "item", "subjects": [second]})
        # 一行已定库存、另一行没定：还不知道有没有费用行，只问物料；答「记费用」后重判再问（下一条断言）
        self.assertEqual([row["kind"] for row in ask(a=C.NEW)], ["item"])
        # 都答完：有一行记费用就问、不再带条件；都是库存不问
        self.assertEqual([("when" in row, row["kind"]) for row in ask(a=C.NEW, b=C.EXPENSE)], [(False, "account")])
        self.assertEqual(ask(a=C.NEW, b=C.NEW), [])

    def test_the_supplier_account_answered_once_is_still_remembered(self):
        # 「问一次记住」的供应商费用科目照旧：记过的只作这一行的预选（12-14 逐行按物料定科目）；公司规则定了的直接用、不问
        accounts = [row["code"] for row in CONFIG["reported_accounts"]]
        party = C.supplier_subject(*self.PARTY)
        key = C.item_subject(*self.PARTY, "ของใหม่")
        for answered in ({}, {"item": {key: C.EXPENSE}}):
            result = self.resolve(self.ONE, {**answered, "account": {party: accounts[0]}})
            account = next(row for row in result["needed"] if row["kind"] == "account")
            self.assertEqual(account["current"], accounts[0])
            ruled = self.resolve(self.ONE, {**answered, "account": {party: accounts[0]}}, party_account_ruled=True)
            self.assertNotIn("account", kinds(ruled))
            self.assertEqual(ruled["applied"]["account"], accounts[0])
            # 简易税票（科目按整家对方问）：记过的直接用，不问
            simple = self.resolve(self.ONE, {**answered, "account": {party: accounts[0]}}, fields=self.SLIP)
            self.assertNotIn("account", kinds(simple))
            self.assertEqual(simple["applied"]["account"], accounts[0])
        # 这一行记过的科目：物料答「记费用」后直接用，不再问
        settled = self.resolve(self.ONE, {"item": {key: C.EXPENSE}, "account": {key: accounts[0]}})
        self.assertEqual(kinds(settled), [])


class NonStockSameName(unittest.TestCase):
    """测试机 11-09（shots/13）：销货明细「ค่าบริการหน้าร้าน 7-11」与 Express 的非库存品（码 ค่าบริการ）同名，卡片预选「走库存」
    重判后却问「Express 中尚无商品资料」、推荐新建（会建出重复物料）。同名比对只看了库存品；非库存品同名同样是「Express 有这件」。"""

    CATALOG = PRODUCTS + [{"code": "ค่าบริการ", "name": "ค่าบริการหน้าร้าน 7-11", "kind": "non_stock"}]
    WAREHOUSES = [{"code": "01", "name": "คลังสำนักงานใหญ่", "used": "1", "main": "1"},
                  {"code": "02", "name": "คลังขายส่ง", "used": "1"}]

    def resolve(self, posting_kind, **more):
        items = [{"name": "ค่าบริการหน้าร้าน 7-11", "qty": "1", "price": "5000", "subtotal": "5000"}]
        config = {**CONFIG, "reported_products": self.CATALOG, "reported_warehouses": self.WAREHOUSES}
        return C.resolve(sale(items=items), direction="sales", posting_kind=posting_kind, config=config,
                         remembered={"party": {}}, **more)

    def test_a_preselected_stock_batch_does_not_ask_for_a_non_stock_item_express_already_has(self):
        result = self.resolve("stock")
        self.assertNotIn("item", kinds(result))
        self.assertNotIn("location", kinds(result))  # 这一行不动库存：不问出库仓
        self.assertEqual(result["applied"]["kinds"], {C.item_norm("ค่าบริการหน้าร้าน 7-11"): "service"})

    def test_undeclared_lines_settle_the_same_way(self):
        result = self.resolve(None, undeclared_lines=True)
        self.assertEqual([kind for kind in kinds(result) if kind != "party"], [])
        self.assertEqual(result["applied"]["kinds"], {C.item_norm("ค่าบริการหน้าร้าน 7-11"): "service"})

    def test_a_line_the_user_declared_stock_still_asks(self):
        items = [{"name": "ค่าบริการหน้าร้าน 7-11", "qty": "1", "price": "5000", "subtotal": "5000", "posting_kind": "stock"}]
        config = {**CONFIG, "reported_products": self.CATALOG}
        result = C.resolve(sale(items=items), direction="sales", posting_kind=None, config=config, remembered={})
        self.assertIn("item", kinds(result))


class SameNameSeveralItems(unittest.TestCase):
    """12-15 69SINCER：商品档里两件都叫「น้ำแข็งยูนิต」（ยูนิต 按袋、น้ำแข็งยูนิต 按公斤），以前「Express 有同名存货、照名找」不问，
    桌面版照名取了按公斤那件。同名两件以上且其中有库存品：出存货题、不预选，选了才写码（评估 docs/work/2026-12-18-gaps-711-评估.md 一）。"""

    NAME = "น้ำแข็งยูนิต"
    TWO = PRODUCTS + [{"code": "ยูนิต", "name": "น้ำแข็งยูนิต", "kind": "stock"},
                      {"code": "น้ำแข็งยูนิต", "name": "น้ำแข็งยูนิต", "kind": "stock"}]

    def resolve(self, catalog, posting_kind="stock", remembered=None, **more):
        items = [{"name": self.NAME, "qty": "500", "price": "6.07", "subtotal": "3035"}]
        config = {**CONFIG, "reported_products": catalog}
        return C.resolve(sale(items=items), direction="sales", posting_kind=posting_kind, config=config,
                         remembered={"party": {}, **(remembered or {})}, **more)

    def item(self, result):
        return next((item for item in result["needed"] if item["kind"] == "item"), None)

    def test_two_stock_items_with_one_name_are_asked_without_a_preselection(self):
        for posting_kind, more in (("stock", {}), (None, {"undeclared_lines": True}), (None, {})):
            with self.subTest(posting_kind=posting_kind, more=more):
                question = self.item(self.resolve(self.TWO, posting_kind, **more))
                self.assertIsNotNone(question)
                self.assertEqual(question["current"], "")

    def test_the_answer_writes_that_code(self):
        subject = self.item(self.resolve(self.TWO))["subject"]
        result = self.resolve(self.TWO, remembered={"item": {subject: "ยูนิต"}})
        self.assertIsNone(self.item(result))
        payload = {"direction": "sales", "items": [{"name": self.NAME, "item_mode": "stock_sale"}], "payload_version": 1}
        C.apply_to_payload(payload, result["applied"])
        self.assertEqual(payload["items"][0]["code"], "ยูนิต")

    def test_one_item_with_that_name_is_still_found_by_name(self):
        one = PRODUCTS + [{"code": "ยูนิต", "name": "น้ำแข็งยูนิต", "kind": "stock"}]
        self.assertIsNone(self.item(self.resolve(one)))

    def test_a_stock_and_a_non_stock_item_with_one_name_are_asked(self):
        mixed = PRODUCTS + [{"code": "ยูนิต", "name": "น้ำแข็งยูนิต", "kind": "stock"},
                            {"code": "S-ยูนิต", "name": "น้ำแข็งยูนิต", "kind": "non_stock"}]
        self.assertIsNotNone(self.item(self.resolve(mixed)))

    def test_only_non_stock_items_with_one_name(self):
        """非库存品全同名：销售的服务行问（12-18「非库存行对不上改出题」，选了带码）；采购费用行照旧（先问科目，落「编码 = 科目码」那件）。"""
        both = PRODUCTS + [{"code": "S1", "name": "น้ำแข็งยูนิต", "kind": "non_stock"},
                           {"code": "S2", "name": "น้ำแข็งยูนิต", "kind": "non_stock"}]
        self.assertIsNotNone(self.item(self.resolve(both, None, undeclared_lines=True)))
        items = [{"name": self.NAME, "qty": "1", "price": "100", "subtotal": "100"}]
        bought = C.resolve(purchase(items=items, posting_payment_manual="credit"), direction="purchase", posting_kind="service",
                           config={**CONFIG, "reported_products": both}, remembered={"party": {}})
        self.assertIsNone(self.item(bought))


class SalesServiceLineChosen(unittest.TestCase):
    """12-18 用户定「非库存行对不上改出题」：销售服务行在账套里对不上（没有同名、或同名几件）就出存货题（不预选、不给「记费用」），
    选了已有的带码、选新建标 new、只有一件同名的标 name；CC 桌面版只按人定的写（载荷 26），不再按票面品名直接新建服务品。"""

    CATALOG = PRODUCTS + [{"code": "SRV01", "name": "ค่าติดตั้ง", "kind": "non_stock"}]

    def resolve(self, label, remembered=None, posting_kind="service", **line):
        items = [{"name": label, "qty": "1", "price": "300", "subtotal": "300", **line}]
        return C.resolve(sale(items=items), direction="sales", posting_kind=posting_kind,
                         config={**CONFIG, "reported_products": self.CATALOG}, remembered={"party": {}, **(remembered or {})})

    @staticmethod
    def question(result):
        return next((item for item in result["needed"] if item["kind"] == "item"), None)

    def payload(self, result, label):
        payload = {"direction": "sales", "items": [{"name": label, "item_mode": "non_stock_item"}], "payload_version": 1}
        C.apply_to_payload(payload, result["applied"])
        from pearnly_core.express_rules.push import common

        return common.finalize_payload(payload)

    def test_an_unknown_service_is_asked_without_expense_or_preselection(self):
        question = self.question(self.resolve("ค่าติดตั้งแอร์ 2 เครื่อง"))
        self.assertEqual((question["current"], question["expense"], question["non_stock"]), ("", False, True))

    def test_the_answers_reach_the_line(self):
        label = "ค่าติดตั้งแอร์ 2 เครื่อง"
        subject = self.question(self.resolve(label))["subject"]
        for value, want in ((C.NEW, {"item_choice": "new"}), ("SRV01", {"item_choice": "code", "code": "SRV01"})):
            with self.subTest(value=value):
                result = self.resolve(label, {"item": {subject: value}})
                self.assertIsNone(self.question(result))
                line = self.payload(result, label)
                self.assertEqual({k: line["items"][0].get(k) for k in want}, want)
                self.assertEqual(line["payload_version"], 26)

    def test_a_line_marked_record_only_offers_no_stock_item(self):
        """12-23 夜间真机：行上写明只记账（ERP 的单每行都写明、Cowork 复核页逐行选「服务」）却选了库存品，答案没用上、电脑另建一件。
        主会话 12-23 定：这种行只列非库存品与新建；以前记着的库存品不算数、重问。没写明的行照旧两种都能选，选了库存品带码出库。"""
        label = "ค่าติดตั้งแอร์ 2 เครื่อง"
        stock = PRODUCTS[0]["code"]
        question = self.question(self.declared(label))
        offered = [row["code"] for row in C.items_in(self.CATALOG, C.item_range(question))]
        self.assertEqual((C.item_range(question), offered), (C.ITEMS_SERVICE, ["SRV01"]))
        again = self.declared(label, {"item": {question["subject"]: stock}})
        self.assertEqual(self.question(again)["subject"], question["subject"])
        self.assertFalse(again["applied"].get("items"))
        before = C.item_subject("sales", BIGC, "", label)  # 12-23 以前按「对方 × 品名」一个键记的
        self.assertEqual(self.question(self.declared(label, {"item": {before: stock}}))["subject"], question["subject"])
        self.assertEqual(self.declared(label, {"item": {before: "SRV01"}})["applied"]["services"],
                         {C.item_norm(label): {"choice": "code", "code": "SRV01"}})  # 还能用的照用，不重问
        for batch in ("service", None):
            with self.subTest(batch=batch):
                asked = self.question(self.resolve(label, posting_kind=batch))
                self.assertEqual(C.item_range(asked), C.ITEMS_ALL)
                result = self.resolve(label, {"item": {asked["subject"]: stock}}, posting_kind=batch)
                self.assertEqual((result["applied"]["items"], result["applied"]["kinds"]),
                                 ({C.item_norm(label): stock}, {C.norm_name(label): "stock"}))

    def declared(self, label, remembered=None):
        items = [{"name": label, "qty": "1", "price": "300", "subtotal": "300", "posting_kind": "service"}]
        return C.resolve(sale(items=items), direction="sales", posting_kind=None,
                         config={**CONFIG, "reported_products": self.CATALOG}, remembered={"party": {}, **(remembered or {})})

    def test_the_same_goods_shipped_on_one_line_and_record_only_on_another_are_asked_apart(self):
        """同一品名一行出库、一行只记账（一张票里，或一批单并在一张卡上）：能选的物料不同，各问各的、各写各的，不共用一个答案。"""
        label = "ของใหม่"
        items = [{"name": label, "qty": "1", "price": "100", "subtotal": "100", "posting_kind": kind} for kind in ("stock", "service")]

        def resolve(answers):
            return C.resolve(sale(items=items), direction="sales", posting_kind=None,
                             config={**CONFIG, "reported_products": self.CATALOG}, remembered={"party": {}, "item": answers})

        ship, record = [item for item in resolve({})["needed"] if item["kind"] == "item"]
        self.assertEqual((C.item_range(ship), C.item_range(record)), (C.ITEMS_STOCK, C.ITEMS_SERVICE))
        self.assertNotEqual(ship["subject"], record["subject"])
        applied = resolve({ship["subject"]: PRODUCTS[0]["code"], record["subject"]: "SRV01"})["applied"]
        payload = {"direction": "sales", "payload_version": 1, "items": [{"name": label, "item_mode": "stock_sale"},
                                                                         {"name": label, "item_mode": "non_stock_item"}]}
        C.apply_to_payload(payload, applied)
        self.assertEqual([row.get("code") for row in payload["items"]], [PRODUCTS[0]["code"], "SRV01"])

    def test_whatever_is_offered_and_chosen_reaches_the_sales_line(self):
        """选了什么就用什么（主会话 12-23）：行上写没写明 × 整批声明 × 记账画像 × 品名在账套里对得上几件，题上列出的每一件选了都在写账
        内容的那一行上，一件也不丢——丢了电脑就按品名找第一件或另建一件。同名非库存品挂着收入科目的那种原来就丢（行先补了科目）。"""
        import itertools
        from datetime import date

        from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload

        catalog = [{"code": "ST1", "name": "ice", "kind": "stock"},
                   {"code": "SV1", "name": "fee", "kind": "non_stock", "income": "41-09"},
                   {"code": "TW1", "name": "twin", "kind": "non_stock", "income": "41-09"},
                   {"code": "TW2", "name": "twin", "kind": "non_stock", "income": "41-09"},
                   {"code": "MX1", "name": "mix", "kind": "stock"}, {"code": "MX2", "name": "mix", "kind": "non_stock", "income": "41-09"}]
        base = {"account_set": "DATAT", "revenue_acc": "41-01-00-00", "vat_output_acc": "21-04", "ar_acc": "11-02",
                "reported_products": catalog}
        written = 0
        for own, other, batch, mode, per_line, (name, second) in itertools.product(
                ("", "service"), ("", "service", "stock"), (None, "service"), ("non_stock", "stock"), (False, True),
                itertools.permutations(("unknown", "ice", "fee", "twin", "mix"), 2)):
            lines = [{"name": text, "qty": "1", "price": "50", "subtotal": "50", **({"posting_kind": kind} if kind else {})}
                     for text, kind in ((name, own), (second, other))]
            fields = {"buyer_name": "x", "buyer_tax": "0105551234567", "subtotal": "100", "vat": "7", "items": lines}
            config = {**base, "posting_profile": {"posting_mode": mode}}

            def resolve(answers):
                return C.resolve(fields, direction="sales", posting_kind=batch, config=config,  # noqa: B023 当场调用
                                 remembered={"item": answers}, undeclared_lines=per_line)  # noqa: B023

            asked = [item for item in resolve({})["needed"] if item["kind"] == "item"]
            for picks in itertools.product(*[[row["code"] for row in C.items_in(catalog, C.item_range(item))] for item in asked]):
                result = resolve({item["subject"]: code for item, code in zip(asked, picks)})
                case = (own, other, batch, mode, per_line, name, second, picks)
                self.assertEqual([item for item in result["needed"] if item["kind"] == "item"], [], case)
                built = build_express_sales_payload(
                    {"id": "h", "invoice_date": "2026-12-15", "invoice_no": "S1", "total_amount": "107", "fields": fields},
                    config={**config, "choices": result["applied"]}, today=date(2026, 12, 23), posting_kind=batch)
                if not built.ok:
                    continue  # 停下交人（记账画像要复核等）：没写，不算丢
                codes = {item["name"]: item.get("code") for item in built.payload["items"]}
                for item, code in zip(asked, picks):
                    self.assertEqual(codes[item["label"]], code, case)
                    written += 1
        self.assertGreater(written, 500)

    def test_all_new_marks_every_line(self):
        """LINE「全部新建」逐行记 NEW（`line.items` 的 all_new 对每一行各存一条）：每一条服务行都标 new，不只第一行。"""
        labels = ("ค่าติดตั้งแอร์", "ค่าล้างแอร์")
        items = [{"name": label, "qty": "1", "price": "300", "subtotal": "300"} for label in labels]
        config = {**CONFIG, "reported_products": self.CATALOG}
        first = C.resolve(sale(items=items), direction="sales", posting_kind="service", config=config, remembered={"party": {}})
        subjects = [item["subject"] for item in first["needed"] if item["kind"] == "item"]
        self.assertEqual(len(subjects), 2)
        result = C.resolve(sale(items=items), direction="sales", posting_kind="service", config=config,
                           remembered={"party": {}, "item": {subject: C.NEW for subject in subjects}})
        payload = {"direction": "sales", "items": [{"name": label, "item_mode": "non_stock_item"} for label in labels],
                   "payload_version": 1}
        C.apply_to_payload(payload, result["applied"])
        self.assertEqual([line.get("item_choice") for line in payload["items"]], ["new", "new"])

    def test_the_one_item_with_that_name_needs_no_question(self):
        result = self.resolve("ค่าติดตั้ง")
        self.assertIsNone(self.question(result))
        line = self.payload(result, "ค่าติดตั้ง")["items"][0]
        self.assertEqual((line["item_choice"], line["code"]), ("name", "SRV01"))

    def test_the_one_item_matched_by_a_loose_name_carries_its_code(self):
        """这里判同名去标点、去法人词，CC 桌面版按名找只去空白（12-19 甲骨文回放 3 本账「.รายได้ค่าเช่า…」在电脑上找不到、
        停 SERVICE_ITEM_NOT_FOUND）：「同名那件」带上那件的码，电脑照码取。"""
        for label in (".ค่าติดตั้ง", "ค่าติดตั้ง.", "ค่าติดตั้ง - ", "บริษัท ค่าติดตั้ง"):
            with self.subTest(label=label):
                result = self.resolve(label)
                self.assertIsNone(self.question(result))
                line = self.payload(result, label)["items"][0]
                self.assertEqual((line["item_choice"], line["code"]), ("name", "SRV01"))

    def test_erp_lines_with_an_income_account_or_code_are_left_alone(self):
        for line in ({"account": "41-02-00-00"}, {"code": "SRV01"}):
            self.assertIsNone(self.question(self.resolve("ค่าติดตั้งแอร์", **line)))

    def test_new_on_an_undeclared_sale_stays_a_service(self):
        """不按行问的销售（周期制账套、没声明过账类型）：题是服务行出的，答「新建」= 新建服务物料，重判时不改成新建库存品。"""
        label = "ค่าติดตั้งแอร์ 2 เครื่อง"
        subject = self.question(self.resolve(label, posting_kind=None))["subject"]
        result = self.resolve(label, {"item": {subject: C.NEW}}, posting_kind=None)
        self.assertIsNone(self.question(result))
        self.assertNotIn(C.item_norm(label), result["applied"].get("items") or {})
        self.assertNotEqual((result["applied"].get("kinds") or {}).get(C.item_norm(label)), "stock")
        self.assertEqual(self.payload(result, label)["items"][0]["item_choice"], "new")

    def test_a_direct_account_profile_asks_nothing(self):
        """画像按直接科目记、没声明过账类型的销售行：映射器写成科目码品的直接科目行，选物料用不上，不出题。"""
        items = [{"name": "ค่าติดตั้งแอร์", "qty": "1", "price": "300", "subtotal": "300"}]
        config = {**CONFIG, "reported_products": self.CATALOG, "posting_profile": {"posting_mode": "direct_account"}}
        result = C.resolve(sale(items=items), direction="sales", posting_kind=None, config=config, remembered={"party": {}})
        self.assertIsNone(self.question(result))


class MapperFailWords(unittest.TestCase):
    """12-05 主会话：共用映射器的每个失败码（``fail("…")``、存货科目组两个、记账画像要复核）在两产品都有一句话：Cowork 网页列表 /
    结果表 / LINE 用 ``intake.error.<码>``，ERP 待处理 / LINE / 单据用 ``express.fail.<码>``。缺了会把原码给人看。"""

    def test_every_mapper_fail_code_has_words_in_both_products(self):
        import pathlib
        import re as _re

        root = pathlib.Path(__file__).resolve().parents[1]
        push = root / "apps/pearnly_core/pearnly_core/express_rules/push"
        codes = set()
        for name in ("mapper.py", "sales_mapper.py"):
            codes |= set(_re.findall(r'fail\("([a-z_]+)"', (push / name).read_text(encoding="utf-8")))
        codes |= {"stock_acc_group_missing", "stock_acc_group_required", "posting_needs_review"}

        def keys(app):
            rows = (root / f"apps/{app}/{app}/i18n/messages.tsv").read_text(encoding="utf-8").splitlines()
            return {row.split("\t")[4] for row in rows if len(row.split("\t")) >= 5}

        cowork, erp = keys("pearnly_cowork"), keys("pearnly_erp_portal")
        self.assertIn("location_not_chosen", codes)
        self.assertEqual({c for c in codes if f"intake.error.{c}" not in cowork}, set())
        self.assertEqual({c for c in codes if f"express.fail.{c}" not in erp}, set())


class SeveralPartiesIgnoreOldRules(unittest.TestCase):
    """12-14 线上：同税号两个客户档、票面都印总店 00000，两条全公司规则（对象名只差一个字的写法）都指同一档，账套记忆因写法
    不同没命中，结果整批按公司规则配了同一个档。同税号几个档时：公司规则（全公司 / 分店）、账套记忆（含写法回退）都不再定对方，
    每张票照样出题；只认这张票自己的答案（``record_subject``）。单档税号的旧规则照旧生效。走 Cowork 推送真实判定入口
    `push.express.decide.decide`（网页、CC、LINE、自动推送、文件夹任务同一个）。"""

    TAX = "0100000000001"
    PARTIES = [{"code": "C-1", "name": "Sample Mart (Branch A)", "tax_id": TAX, "branch": "00000"},
               {"code": "C-2", "name": "Sample Mart (Branch B)", "tax_id": TAX, "branch": "00000"}]

    @staticmethod
    def _decide(fields, remembered, rules, branch="", config=None):
        import pathlib
        import sys
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_cowork"))
        from pearnly_cowork.push.express import decide
        return decide.decide(fields, direction="sales", posting_kind="service", config=config, remembered=remembered,
                             rules=rules, branch=branch)[0]

    def _sale(self, name="Sample Mart Supercenter", number="INV-1"):
        return {"buyer_name": name, "buyer_tax": self.TAX, "buyer_branch": "00000", "invoice_number": number,
                "payment_status": "unpaid"}

    def _rules(self, branch=""):
        spelled = ("Sample Mart Supercenter", "Sample Mart Supercentre")
        return [{"kind": "party", "subject": C.party_subject("sales", self.TAX, "00000", name), "value": "C-1",
                 "branch": branch} for name in spelled]

    def test_two_company_rules_spelled_differently_no_longer_pick_the_party(self):
        config = {"reported_customers": self.PARTIES}
        for branch, scope in (("", ""), ("00012", "00012")):
            for name in ("Sample Mart Supercenter", "Sample Mart Supercentre", "Sample Mart Super Center"):
                memory = {"party": {C.party_subject("sales", self.TAX, "00000", "Sample Mart Supercenter"): "C-2"}}
                decision = self._decide(self._sale(name), memory, self._rules(scope), branch, config)
                self.assertNotIn("party", decision["applied"], (branch, name))
                party = [item for item in decision["needed"] if item["kind"] == "party"]
                self.assertEqual(len(party), 1)
                self.assertEqual([row["code"] for row in party[0]["options"]], ["C-1", "C-2"])
                self.assertEqual(party[0]["current"], "")  # 不预选
                self.assertNotIn("party", decision.get("decided_by") or {})
                self.assertFalse(decision.get("company_rules"))

    def test_only_this_documents_answer_counts_and_it_does_not_carry_to_the_next_document(self):
        config = {"reported_customers": self.PARTIES}
        first = self._decide(self._sale(), {}, self._rules(), config=config)
        asked = next(item for item in first["needed"] if item["kind"] == "party")
        answered = {"party": {asked["record_subject"]: "C-2"}}
        same = self._decide(self._sale(), answered, self._rules(), config=config)
        self.assertEqual((same["applied"]["party"], same["decided_by"].get("party")), ("C-2", "remembered"))
        self.assertFalse(same.get("company_rules"))
        other = self._decide(self._sale(number="INV-2"), answered, self._rules(), config=config)
        self.assertNotIn("party", other["applied"])
        self.assertIn("party", kinds(other))

    def test_a_tax_id_with_one_record_still_follows_the_old_company_rule(self):
        config = {"reported_customers": self.PARTIES[:1]}
        decision = self._decide(self._sale("Sample Mart Super Center"), {}, self._rules(), config=config)
        self.assertEqual((decision["applied"]["party"], decision["decided_by"]["party"]), ("C-1", "company_rule"))
        self.assertNotIn("party", kinds(decision))


class Undecided(unittest.TestCase):
    """12-23 用户：程序无法 100% 决定的事，写入前交给人。答案只管这一张，不看这家 / 这个任务记过的。"""

    def ask(self, fields, direction="purchase", config=CONFIG, remembered=None, **kwargs):
        return C.resolve(C.ticket_fields(fields, kwargs.pop("ticket", "T1")), direction=direction, posting_kind="service",
                         config=config, remembered=remembered or {}, account_resolved=True, **kwargs)

    def bill(self, **fields):
        return purchase(**{"buyer_name": "", "buyer_tax": "", "posting_payment_manual": "credit", **fields})

    def test_a_tax_invoice_whose_buyer_was_not_read_is_asked_for_that_document_only(self):
        supplier = C.supplier_subject("purchase", SUPPLIER, "BANGCHAK GREENNET CO.,LTD.")
        asked = self.ask(self.bill(), remembered={"vat": {supplier: "claim"}}, fixed={"vat": "claim"})
        [item] = asked["needed"]
        self.assertEqual((item["kind"], C.is_document_subject(item["subject"]), item["undecided"]),
                         ("vat", True, "tax_invoice_without_buyer"))
        from pearnly_core.express_rules.push import question_context
        from pearnly_core.write_precheck import preselect
        context = question_context.question_context(item, self.bill(), "purchase")
        self.assertEqual((context["why"], context["scope"]), ("choice.why.vat_buyer", "ticket"))
        self.assertEqual(preselect.propose(item)[0], "")
        self.assertEqual(preselect.propose({**item, "history": "Y"})[0], "claim")  # 这家在 Express 一贯这么记
        for answer in C.VAT_VALUES:
            done = self.ask(self.bill(), remembered={"vat": {item["subject"]: answer}})
            self.assertEqual((done["needed"], done["applied"]["vat"], done["applied"]["vat_subject"]), ([], answer, item["subject"]))
        self.assertEqual(kinds(self.ask(self.bill(), ticket="T2", remembered={"vat": {item["subject"]: "claim"}})), ["vat"])

    def test_a_tax_invoice_made_out_to_another_company_is_asked_for_that_document_only(self):
        """D-52（12-23）：买方是别家公司照抵、不提示。读到完整、过校验位、又不是本公司的税号才问；读不清的不算别家。"""
        own, other = "0105546015062", "0105561000071"
        ask = lambda buyer, owns, ticket="T1", **kw: self.ask({**C.ticket_fields(self.bill(buyer_name="Other Co", buyer_tax=buyer), ticket, owns)},
                                                              ticket=ticket, **kw)
        [item] = ask(other, (own,))["needed"]
        self.assertEqual((item["kind"], item["undecided"], C.is_document_subject(item["subject"])), ("vat", "tax_invoice_other_buyer", True))
        from pearnly_core.express_rules.push import question_context
        from pearnly_core.write_precheck import preselect
        self.assertEqual(question_context.why_key(item, {}, "purchase"), "choice.why.vat_other_buyer")
        self.assertEqual((preselect.propose(item)[0], preselect.propose({**item, "history": "Y"})[0]), ("", "claim"))
        for answer in C.VAT_VALUES:
            done = ask(other, (own,), remembered={"vat": {item["subject"]: answer}})
            self.assertEqual((done["needed"], done["applied"]["vat"]), ([], answer))
        self.assertEqual(kinds(ask(other, (own,), ticket="T2", remembered={"vat": {item["subject"]: "claim"}})), ["vat"])
        for buyer, owns, why in ((own, (own,), "本公司"), ("0105546015070", (own,), "差两位以内算读错"), (other, (), "没填税号比不了"),
                                 (other, ("0000000000000",), "占位税号"), ("0105561000072", (own,), "校验位不对"), ("01055610", (own,), "不完整"),
                                 (other, (own, other), "账套自己上报的就是它")):
            self.assertEqual(kinds(ask(buyer, owns)), [], why)

    def test_what_is_and_is_not_asked(self):
        for fields, asked in (({"document_type": "other", "buyer_name": "Us Co", "buyer_tax": "0105500000123"}, True),
                              ({"vat": ""}, False), ({"posting_item_type_manual": "goods"}, False), ({"doc_kind": "debit_note"}, False),
                              ({"buyer_name": "ลูกค้า"}, True), ({"buyer_name": "Us Co"}, False), ({"document_type": ""}, False)):
            self.assertEqual("vat" in kinds(self.ask(self.bill(**fields))), asked, fields)

    def test_the_card_shows_the_tax_that_will_be_written(self):
        bill, slip = C.ticket_fields(self.bill(), "T1"), purchase(document_type="receipt")
        self.assertFalse(C.expensed_vat(bill, {}))  # 还等人答：照票面
        self.assertEqual([C.expensed_vat(fields, {C.vat_subject(fields): answer}) for fields in (bill, slip) for answer in C.VAT_VALUES],
                         [False, True, False, True])
        self.assertEqual([C.expensed_vat(purchase(**more), {}) for more in ({}, {"posting_item_type_manual": "expense"})], [False, True])

    def sold(self, **fields):
        return {"document_type": "tax_invoice", "vat": "7", "subtotal": "100", "total_amount": "107", "invoice_number": "S1", **fields}

    def test_a_purchase_whose_supplier_was_not_read_keeps_its_answers_to_itself(self):
        """D-87：没读到供应商的票原来都记在「名字为空」那一个键，下一张同样没读到的照上一张的答案写、不再问。"""
        def ask(ticket, remembered=None):
            return C.resolve(C.ticket_fields(bill, ticket), direction="purchase", posting_kind="service", config=CONFIG, remembered=remembered or {})

        for tax in ("", "01055"):  # 没读到、读了一半
            bill = purchase(seller_name="", seller_tax=tax)
            first = {item["kind"]: item["subject"] for item in ask("T1")["needed"]}
            self.assertLessEqual({"payment", "account"}, set(first))
            self.assertTrue(all(C.is_document_subject(first[kind]) for kind in ("payment", "account")), first)
            answers = {"payment": {first["payment"]: "credit", "purchase|name:": "credit"},
                       "account": {first["account"]: "53-01", "purchase|name:": "53-01"}}  # 旧的空名字记忆也不再认
            self.assertEqual(ask("T1", answers)["applied"].get("payment"), "credit")
            again = ask("T2", answers)
            self.assertLessEqual({"payment", "account"}, set(kinds(again)))
            self.assertNotIn("payment", again["applied"])
        for name, tax in (("Shop A", ""), ("", SUPPLIER)):  # 读到名称或税号的照旧按这家记
            self.assertEqual(C.answer_subject(C.ticket_fields(purchase(seller_name=name, seller_tax=tax), "T1"), "purchase"),
                             C.supplier_subject("purchase", tax, name))

    def test_a_supplier_picked_on_an_erp_document_is_known_even_when_its_name_is_only_a_sign(self):
        """ERP 采购单的供应商是人选定的档（``party_code`` 这一格在）：名称是「-」、没税号也照旧按对方记，与 ERP 记科目的键一致。"""
        fields = {**purchase(seller_name="-", seller_tax=""), "party_code": ""}
        self.assertEqual(C.answer_subject(C.ticket_fields(fields, "T1"), "purchase"), C.supplier_subject("purchase", "", "-"))
        fields.pop("party_code")
        self.assertTrue(C.is_document_subject(C.answer_subject(C.ticket_fields(fields, "T1"), "purchase")))

    def test_a_sales_receipt_does_not_take_the_payment_a_task_presets(self):
        """用户 12-24：收据不吃预设，一律现销；印着「未付」的照问；税票照吃预设。"""
        sale = {"buyer_name": "Somchai", "buyer_tax": "0105562132302"}
        for kind in ("receipt", "simplified_tax_invoice"):
            for preset in C.PAYMENT_VALUES:
                got = C.resolve(self.sold(document_type=kind, **sale), direction="sales", posting_kind="service", config=CONFIG, remembered={},
                                fixed={"payment": preset})
                self.assertEqual(("payment" in got["applied"], "payment" in kinds(got)), (False, False), (kind, preset))
        unpaid = C.resolve(self.sold(document_type="receipt", payment_method="unpaid", **sale), direction="sales", posting_kind="service",
                           config=CONFIG, remembered={}, fixed={"payment": "credit"})
        self.assertIn("payment", kinds(unpaid))
        invoice = C.resolve(self.sold(**sale), direction="sales", posting_kind="service", config=CONFIG, remembered={}, fixed={"payment": "credit"})
        self.assertEqual((invoice["applied"]["payment"], invoice["applied"]["payment_from"]), ("credit", "task_default"))
        self.assertEqual(C.task_fixed({"payment": "credit", "vat": "claim"}, {"document_type": "receipt"}, "purchase"), {"payment": "credit", "vat": "claim"})

    def test_a_tax_invoice_whose_customer_was_not_read_stops_for_a_person(self):
        asked = self.ask(self.sold(), "sales")
        item, payment = asked["needed"]  # 付款没写的税票同时问现销 / 赊销（用户 12-23），没读到客户的只管这一张
        self.assertEqual((payment["kind"], payment["current"], C.is_document_subject(payment["subject"])), ("payment", "", True))
        self.assertEqual((item["kind"], item["missing"], C.is_document_subject(item["subject"])), ("party", True, True))
        codes = [row["code"] for row in item["options"]]
        self.assertEqual((codes[-1], C.NEW in codes), ("เงินสด", False))  # 现金客户由人点；没有名字不给新建
        from pearnly_core.write_precheck import preselect
        self.assertEqual(preselect.propose({**item, "options": item["options"][:1]})[0], "")
        done = self.ask(self.sold(), "sales", remembered={"party": {item["subject"]: "พ003"}, "payment": {payment["subject"]: "credit"}})
        self.assertEqual((done["needed"], done["applied"]["party"]), ([], "พ003"))
        payload = {"direction": "sales", "customer": {"code": "เงินสด", "name": "เงินสด", "tax_id": ""}, "items": [],
                   "lines": [{"desc": "เงินสด"}, {"desc": "ภาษีขาย"}]}
        C.apply_to_payload(payload, done["applied"], CUSTOMERS)
        self.assertEqual((payload["customer"]["code"], payload["customer"]["name"], payload["customer"]["tax_id"], payload["lines"][0]["desc"]),
                         ("พ003", "พาวเวอร์วัน", "0105562132302", "พาวเวอร์วัน"))
        self.assertEqual(kinds(self.ask(self.sold(), "sales", ticket="T2", remembered={"party": {item["subject"]: "พ003"}})), ["party", "payment"])
        self.assertTrue(self.ask(self.sold(), "sales", config={})["needed"][0]["unread"])  # 客户表没读到：等，不当散客写

    def test_a_walk_in_sale_goes_to_the_account_sets_own_walk_in_customer_or_asks_once(self):
        """Cowork 与 ERP 一套（主会话 12-23）。只有一个散客档就用它；有几个问一次、按账套记住；一个都没有照标准新建「เงินสด」、不问
        （用户 12-28「同意」，取代 12-23 的「没有就问一次」）。"""
        receipt = self.sold(document_type="receipt")
        for fields, walk_in in ((receipt, True), ({**receipt, "buyer_name": "เงินสด"}, True), ({**receipt, "buyer_name": "ลูกค้า"}, True),
                                ({**receipt, "buyer_name": "Somchai"}, False), ({**receipt, "buyer_tax": "0105562132302"}, False),
                                (self.sold(), False), ({**receipt, "payment_method": "เครดิต 30 วัน"}, False), (self.sold(buyer_name="เงินสด"), True)):
            self.assertEqual(C.walk_in_sale(fields), walk_in, fields)
        cash = [{"code": "K-1", "name": "ขายสด"}, {"code": "K-2", "name": "ลูกค้าเงินสด"}]
        def sell(rows, remembered=None):
            return self.ask({**receipt, "walk_in": True}, "sales", config={**CONFIG, "reported_customers": [*CUSTOMERS, *rows]}, remembered=remembered)
        one = sell(cash[:1])
        self.assertEqual((one["needed"], one["applied"]["party"]), ([], "K-1"))
        [item] = sell(cash)["needed"]
        codes = [row["code"] for row in item["options"]]
        self.assertEqual((item["kind"], C.is_document_subject(item["subject"]), C.NEW in codes, "เงินสด" in codes), ("party", False, False, False))
        picked = sell(cash, {"party": {item["subject"]: codes[-1]}})
        self.assertEqual((picked["needed"], picked["applied"]["party"]), ([], codes[-1]))

    def test_an_account_set_without_a_cash_customer_gets_the_standard_one_without_asking(self):
        fields = {**self.sold(document_type="receipt"), "walk_in": True}
        ask = lambda config, **kw: self.ask(fields, "sales", config={**CONFIG, **config}, **kw)
        none = ask({"reported_customers": UNSOLD})
        self.assertEqual((none["needed"], none["applied"]["party"]), ([], "เงินสด"))
        payload = {"direction": "sales", "customer": {"code": "", "name": "ลูกค้าทั่วไป", "tax_id": ""}, "lines": [{"desc": "ลูกค้าทั่วไป"}]}
        C.apply_to_payload(payload, none["applied"], UNSOLD)
        self.assertEqual((payload["customer"]["code"], payload["customer"]["name"], payload["lines"][0]["desc"]), ("เงินสด",) * 3)  # 建的是标准那一个
        # D-248：程序定的带记号，电脑端写前再看一眼有没有人记过现销；人选了补上的那一项、定得下来的不带
        self.assertIs(payload["customer"][C.AUTO_WALK_IN], True)
        for config, remembered in (({"reported_customers": UNSOLD}, {"party": {C.walk_in_subject(): "เงินสด"}}),
                                   ({"reported_customers": [*UNSOLD, {"code": "K-1", "name": "ขายสด"}]}, None)):
            told = {"direction": "sales", "customer": {"code": "", "name": "x", "tax_id": ""}, "lines": []}
            C.apply_to_payload(told, ask(config, **({"remembered": remembered} if remembered else {}))["applied"], config["reported_customers"])
            self.assertTrue(told["customer"]["code"])
            self.assertNotIn(C.AUTO_WALK_IN, told["customer"])
        kept = ask({"reported_customers": UNSOLD}, remembered={"party": {C.walk_in_subject(): "พ003"}})
        self.assertEqual((kept["needed"], kept["applied"]["party"]), ([], "พ003"))  # 以前答过的照答的
        # 不能当成「没有」的：客户表没读回（等）、没报全（问）、只有名称像的（问）
        self.assertTrue(self.ask(fields, "sales", config={})["needed"][0]["unread"])
        for config in ({"reported_customers": UNSOLD, "reported_catalog_incomplete": ["customers"]},
                       {"reported_customers": UNSOLD, "reported_customers_unsure": True},
                       *({"reported_customers": [*UNSOLD, {"code": "G-2", "name": name}]} for name in (
                           "เงินสดหน้าร้าน", "ลูกค้าปลีก", "ลูกค้าจร", "ลูกค้าหน้าร้าน", "Walk-in", "Cash - counter", "ลูกค้า เงิน สด 2"))):
            found = ask(config)
            self.assertEqual((kinds(found), "party" in found["applied"]), (["party"], False), config)
        # 排队时客户表还没读到、写着「เงินสด」的单，电脑来领时同一个判法
        for config, settled in (({"reported_customers": UNSOLD}, True), ({"reported_customers": UNSOLD, "reported_catalog_incomplete": ["customers"]}, False),
                                ({"reported_customers": [{"code": "K-1", "name": "ขายสด"}]}, False), ({"reported_customers": [{"code": "เงินสด", "name": "x"}]}, True)):
            self.assertEqual(C.walk_in_settled(config), settled, config)
        # 没读到客户的完整税票照旧问，不自动记散客
        self.assertEqual(kinds(self.ask(self.sold(), "sales", config={**CONFIG, "reported_customers": UNSOLD}))[0], "party")

    def test_a_kept_cash_customer_is_asked_again_once_the_book_has_several_and_not_that_code(self):
        """12-29 独立审查：账套里没有现金客户时选过补上的「เงินสด」、按账套记住；之后 Express 里新建了两个别的现金客户，电脑端定不了是哪个会停下，
        服务端照旧给「เงินสด」就每张散客票都停、不出题。这时重新问；只有一个的、有这个码的、收银日汇总照旧。"""
        receipt = {**self.sold(document_type="receipt"), "walk_in": True}
        rows = lambda *names: {**CONFIG, "reported_customers": [*CUSTOMERS, *({"code": f"K-{n}", "name": name} for n, name in enumerate(names))]}  # noqa: E731
        kept = {"party": {C.walk_in_subject(): "เงินสด"}}
        for config, fields, asks in ((rows("ขายสด", "ลูกค้าเงินสด"), receipt, True), (rows("ขายสด", "ร้านขายสด"), receipt, True), (rows("ขายสด"), receipt, False), (rows(), receipt, False),
                                     ({"reported_customers": [*rows("ขายสด", "ลูกค้าเงินสด")["reported_customers"], {"code": "เงินสด", "name": "x"}]}, receipt, False),
                                     (rows("ขายสด", "ลูกค้าเงินสด"), {**receipt, "walk_in": C.POS_DAY}, False)):
            got = self.ask(fields, "sales", config={**CONFIG, **config}, remembered=kept)
            found = [item for item in got["needed"] if item["kind"] == "party"]
            self.assertEqual((bool(found), got["applied"].get("party")), (asks, None if asks else "เงินสด"), (config["reported_customers"][-2:], fields["walk_in"]))
            if asks:
                self.assertTrue({"K-0", "K-1"} <= {option["code"] for option in found[0]["options"]})

    def test_no_walk_in_customer_is_only_certain_when_everything_says_so(self):
        """用户 12-28「拿不准就问一次，按历史推荐」：五条缺一条就问；旧版 CC 没报现销张数也问、不推荐。"""
        receipt = {**self.sold(document_type="receipt"), "walk_in": True}
        row = lambda code, cash="0", name="", tax="": {"code": code, "name": name or "Somchai " + code, "tax_id": tax, **({} if cash is None else {"cash": cash})}  # noqa: E731
        ask = lambda rows, **more: self.ask(receipt, "sales", config={**CONFIG, "reported_customers": rows, **more})  # noqa: E731
        party = lambda found: next((item for item in found["needed"] if item["kind"] == "party"), None)  # noqa: E731
        few = [row("C-1"), row("C-2"), {"code": "C-3", "name": "刚由回执带回"}]
        self.assertEqual((party(ask(few)), ask(few)["applied"]["party"]), (None, "เงินสด"))
        many = [row(f"C-{index:02d}") for index in range(C.FEW_CUSTOMERS + 1)]
        self.assertIsNone(party(ask(many[:-1])))
        for rows, more in ((many, {}), ([row("C-1", None)], {}), ([], {}), (few, {"reported_catalog_incomplete": ["customers"]}),
                           (few, {"reported_customers_unsure": True}), ([*few, row("G-2", name="ลูกค้าหน้าร้าน")], {})):
            asked = party(ask(rows, **more))
            self.assertIsNotNone(asked, (rows[:2], more))
            self.assertFalse([option for option in asked["options"] if option.get("hint")])
            self.assertFalse(C.walk_in_settled({"reported_customers": rows, **more}))
        # 有人记过现销：问，记得最多的那个排第一、只标推荐，题上没有默认值
        asked = party(ask([row("C-1", "3"), row("C-2", "40"), row("C-3", "900", tax="0105546015062"), row("C-4")]))
        self.assertEqual([(option["code"], option.get("hint")) for option in asked["options"]],
                         [("C-2", True), ("C-1", None), ("C-3", None), ("C-4", None), ("เงินสด", None)])
        self.assertEqual(asked["current"], "")
        for rows in ([row("C-1", "3"), row("C-2", "3")], [row("C-3", "9", tax="0105546015062")], [row("C-1", "x")], []):
            self.assertEqual(C.usual_walk_in(rows), "", rows)
        # 几个名称明确的：推荐现销最多的那个；收银日汇总照旧（D-54）：一个都没有就建、不看这几条，要问的不推荐
        two = [row("K-1", "2", "ขายสด"), row("K-2", "8", "ลูกค้าเงินสด")]
        self.assertEqual([option["code"] for option in party(ask(two))["options"]][:2], ["K-2", "K-1"])
        day = {"document_type": "simplified_tax_invoice", "posting_payment_manual": "cash", "walk_in": C.POS_DAY}
        asked = party(self.ask(day, "sales", config={**CONFIG, "reported_customers": two}))
        self.assertFalse([option for option in asked["options"] if option.get("hint")])
        # 完整税票没读到客户：问的是这张票的客户，不推荐
        asked = party(self.ask(self.sold(), "sales", config={**CONFIG, "reported_customers": [row("C-1", "5")]}))
        self.assertFalse([option for option in asked["options"] if option.get("hint")])

    def test_a_general_customer_does_not_carry_the_tax_id_printed_on_the_ticket(self):
        """独立审查 12-28：选了「ลูกค้าทั่วไป」，单上名称换了、税号仍是票面那家公司的，税票报表出现「散客名 + 别家税号」。"""
        for name in ("ขายสด", "ลูกค้าทั่วไป", "Walk-in customer"):
            self.assertEqual(C.kept_tax("", BIGC, name), "", name)
        for name in ("Somchai", "บริษัท เงินสดทันใจ จำกัด", ""):
            self.assertEqual(C.kept_tax("", BIGC, name), BIGC, name)
        self.assertEqual(C.kept_tax("", BIGC, "หน้าร้าน", C.WALK_IN_CODE), "")  # 名称是别的叫法，编码就是现金客户
        self.assertEqual(C.kept_tax("", BIGC, "หน้าร้าน", "A001"), BIGC)

    def test_the_cash_customers_to_choose_from(self):
        row = lambda code, name: {"code": code, "name": name}
        for rows, codes in (([], []), ([row("K-1", "ขายสด")], []), ([row("เงินสด", "เงินสด"), row("K-1", "ขายสด")], []),
                            ([row("K-1", "ขายสด"), row("K-2", "ลูกค้าเงินสด")], ["K-1", "K-2"]), ([row("G-2", "เงินสดหน้าร้าน")], [])):
            self.assertEqual([item["code"] for item in C.walk_in_choices({"reported_customers": [row("C-1", "Somchai"), *rows]})], codes, rows)
        self.assertEqual(C.walk_in_choices({}), [])

    def test_picking_one_of_several_cash_customers_for_a_ticket_settles_the_account_set(self):
        """用户 12-28：没读到客户的税票，几个现金客户排最前，点一个就完成并按账套记住；点普通客户只管这一张。"""
        cash = [{"code": "K-1", "name": "ขายสด"}, {"code": "K-2", "name": "ลูกค้าเงินสด"}]
        config = {**CONFIG, "reported_customers": [*CUSTOMERS, *cash]}
        [item] = [row for row in self.ask(self.sold(), "sales", config=config)["needed"] if row["kind"] == "party"]
        self.assertEqual([row["code"] for row in item["options"]][:2], ["K-1", "K-2"])
        pick = lambda value, fields=None, subject=item["subject"]: C.picked_walk_in(fields or self.sold(), config, subject, value)
        self.assertTrue(pick("K-2"))
        self.assertFalse(pick(CUSTOMERS[0]["code"]))
        self.assertFalse(pick("K-2", self.sold(buyer_name="Somchai")))  # 票上写着客户的：不当成定散客档
        self.assertFalse(pick("K-2", subject=C.walk_in_subject()))
        self.assertFalse(C.picked_walk_in(self.sold(), {"reported_customers": [*CUSTOMERS, cash[0]]}, item["subject"], "K-1"))  # 唯一一个本来就定得下来

    def test_a_real_company_with_cash_in_its_name_is_never_settled_as_the_walk_in_customer(self):
        """独立审查 12-28：「บริษัท เงินสดทันใจ จำกัด」是一家真客户，票上选了它只管这一张；不许以后的散客票都写给它，也不排到最前。"""
        real = {"code": "A-1", "name": "บริษัท เงินสดทันใจ จำกัด"}
        config = {**CONFIG, "reported_customers": [*CUSTOMERS, real, {"code": "G-9", "name": "ลูกค้าทั่วไป"}]}
        [item] = [row for row in self.ask(self.sold(), "sales", config=config)["needed"] if row["kind"] == "party"]
        self.assertEqual(item["options"][0]["code"], "G-9")
        self.assertEqual([C.picked_walk_in(self.sold(), config, item["subject"], code) for code in ("A-1", "G-9")], [False, True])
        self.assertEqual([row["code"] for row in C.walk_in_choices(config)], ["G-9"])
        # 只有它：收据照旧问，有标准的「เงินสด」可选，它不排到前面
        rows = [{"code": "0-1", "name": "Aaa"}, real]
        [asked] = self.ask({**self.sold(document_type="receipt"), "walk_in": True}, "sales", config={**CONFIG, "reported_customers": rows})["needed"][:1]
        self.assertEqual(([row["code"] for row in asked["options"]], C.walk_in_choices({"reported_customers": rows})), (["0-1", "A-1", "เงินสด"], []))

    def test_the_general_customer_the_document_names_leaves_nothing_to_choose(self):
        """复审 12-28：单上写的散客名就是账套里的「ลูกค้าทั่วไป」时，散客本来就记到它：不列现金客户给人点，免得点了改掉。"""
        rows = [{"code": "G-9", "name": "ลูกค้าทั่วไป"}, {"code": "K-1", "name": "ขายสด"}, {"code": "K-2", "name": "ลูกค้าเงินสด"}]
        codes = lambda name: [row["code"] for row in C.walk_in_choices({"reported_customers": rows}, name)]  # noqa: E731
        self.assertEqual((codes("ลูกค้าทั่วไป"), codes("散客"), codes("")), ([], ["K-1", "K-2"], ["K-1", "K-2"]))

    def test_a_point_of_sale_day_never_creates_a_second_walk_in_customer(self):
        """D-54（12-23）：日汇总一律写「เงินสด」，账套里有别的散客档时电脑端会再建一个。唯一的用它、有几个或说不准的问一次；一个都没有照新建、不停。"""
        day = {"document_type": "simplified_tax_invoice", "posting_payment_manual": "cash", "walk_in": C.POS_DAY}
        row = lambda code, name: {"code": code, "name": name}
        for rows, party, asked in (([row("K-1", "ขายสด")], "K-1", 0), ([row("G-1", "ลูกค้าทั่วไป")], "G-1", 0), ([row("เงินสด", "เงินสด")], "เงินสด", 0),
                                   ([row("เงินสด", "เงินสด"), row("ล002", "ลูกค้าทั่วไป")], "เงินสด", 0),  # 69EXP\\TEST 的样子
                                   ([row("CASH", "เงินสด"), row("ล-0035", "ลูกค้าทั่วไป")], "CASH", 0),  # NLTTEST 的样子
                                   ([row("K-1", "Cash Sale"), row("G-2", "เงินสดหน้าร้าน")], "K-1", 0),
                                   ([row("เงินสด", "เงินสด"), row("CASH", "ขายสด")], "เงินสด", 0),
                                   ([row("G-1", "ลูกค้าทั่วไป"), row("G-2", "เงินสดหน้าร้าน")], None, 1), ([row("G-3", "สวัสดิ์ขนส่ง")], None, 0),
                                   ([], None, 0), ([row("K-1", "ขายสด"), row("K-2", "ลูกค้าเงินสด")], None, 1), ([row("G-2", "เงินสดหน้าร้าน")], None, 1)):
            config = {**CONFIG, "reported_customers": [row("C-1", "Somchai"), *rows]}
            got = self.ask(day, "sales", config=config)
            questions = [item for item in got["needed"] if item["kind"] == "party"]
            self.assertEqual((got["applied"].get("party"), len(questions)), (party, asked), rows)
            if asked:
                again = self.ask(day, "sales", config=config, remembered={"party": {questions[0]["subject"]: rows[0]["code"]}})
                self.assertEqual((again["needed"], again["applied"]["party"]), ([], rows[0]["code"]))
        self.assertTrue(self.ask(day, "sales", config={})["needed"][0]["unread"])  # 客户表没读到：等

    def test_the_cash_customer_is_offered_only_when_the_account_set_has_none(self):
        """代码审查 12-23：账套里有两个现金客户、又另列一个「เงินสด」，选了它电脑端认不出唯一的一个，会新建第三个。"""
        for names, missing in (((), True), (("ลูกค้าทั่วไป",), True), (("ลูกค้าเงินสด", "ขายเงินสด"), False), (("Cash Sale",), False)):
            rows = [{"code": f"K-{index}", "name": name} for index, name in enumerate(names)]
            self.assertEqual(C.cash_customer_missing(rows), missing, names)
            self.assertEqual(C.WALK_IN_CODE in [row["code"] for row in C.customer_options(rows)], missing, names)
        self.assertFalse(C.cash_customer_missing([{"code": C.WALK_IN_CODE, "name": "x"}]))

    def test_the_card_compares_the_buyer_with_the_tax_id_the_account_set_reports(self):
        """代码审查 12-23：公司主档没填税号、只有账套报了税号时，准备推送问抵扣、写税额 0，卡片却照票面显示税额。"""
        import ast
        import types
        path = Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py"
        wanted = {"_account_tax", "_own_tax_ids", "_reported_tax", "expensed_vat_reader"}
        body = [node for node in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(node, ast.FunctionDef) and node.name in wanted]
        self.assertEqual({node.name for node in body}, wanted)
        ns, own, other = types.SimpleNamespace, "0105562132302", "0105599210021"
        doc = {"name": "T1", "workspace": "W", "push_connection": "C", "push_account_set": "K"}
        fields = {"document_type": "tax_invoice", "vat": "7.00", "subtotal": "100", "total_amount": "107", "seller_name": "S",
                  "buyer_name": "บริษัท อื่น จำกัด", "buyer_tax": other}
        class Refused(Exception):
            pass
        answered = {"vat": {C.vat_subject(C.ticket_fields(fields, "T1", (own,))): "expense"}}
        def facts(adapter, tax):
            def read(connection):
                if tax is None:
                    raise Refused
                return {"adapter": adapter, "account_sets": [{"source_id": "K", "attributes": {"tax_id": tax}}]}
            return read
        for adapter, company_tax, reported, expensed in (("express", "", own, True), ("express", own, "", True), ("express", "", "", False),
                                                         ("express", "", other, False), ("mrerp", "", own, False), ("express", "", None, False)):
            space = {"choice_rules": C, "clean_tax_id": lambda value: str(value or ""), "normalize_express_account_key": str,
                     "connections": ns(account_set_facts=facts(adapter, reported)), "own_company": ns(resolve=lambda *a, **k: (company_tax, "N", "CO1")),
                     "frappe": ns(ValidationError=Refused, PermissionError=Refused, DoesNotExistError=Refused, clear_messages=lambda: None),
                     "choice_store": ns(remembered=lambda *a: answered), "_company_rules": lambda *a: (None, True),
                     "decide_rules": ns(company_choices=ns(overlay=lambda kept, rules, branch: (kept, {})))}
            exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), space)  # noqa: S102
            self.assertEqual(space["expensed_vat_reader"]()(doc, fields, "purchase"), expensed, (adapter, company_tax, reported))

    def test_the_cash_customer_names_are_the_ones_the_computer_recognises(self):
        import ast
        tree = ast.parse((Path(__file__).resolve().parents[1] / "companion/src/companion/master_create.py").read_text(encoding="utf-8"))
        names = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign) and node.targets[0].id == "_CASH_NAMES")
        self.assertEqual(set(C.CASH_CUSTOMER_NAMES), set(names))

    def test_a_sale_that_names_the_general_customer_stays_on_that_record(self):
        """ERP 的「散客」单上写「ลูกค้าทั่วไป」：账套里正好有这个档就是它，另有「เงินสด」也不改写过去（原来写对的不许变）。"""
        rows = [{"code": "เงินสด", "name": "เงินสด"}, {"code": "ล002", "name": "ลูกค้าทั่วไป"}]
        for name, customers, party in (("ลูกค้าทั่วไป", rows, "ล002"), ("ลูกค้าทั่วไป", rows[:1], "เงินสด"), ("Walk-in customer", rows, "เงินสด"), ("", rows, "เงินสด")):
            got = self.ask({**self.sold(document_type="receipt", buyer_name=name), "walk_in": True}, "sales", config={**CONFIG, "reported_customers": customers})
            self.assertEqual((got["needed"], got["applied"]["party"]), ([], party), name)

    def test_an_answer_stays_when_another_walk_in_customer_appears_later(self):
        config = {**CONFIG, "reported_customers": [{"code": "เงินสด", "name": "เงินสด"}, {"code": "K-1", "name": "VIP"}]}
        done = self.ask({**self.sold(document_type="receipt"), "walk_in": True}, "sales", config=config, remembered={"party": {"sales|walkin|": "K-1"}})
        self.assertEqual((done["needed"], done["applied"]["party"]), ([], "K-1"))

    def test_a_walk_in_sale_is_not_asked_unless_it_is_on_credit(self):
        for fields, asked in (({"document_type": "receipt"}, []), ({"document_type": "simplified_tax_invoice"}, []),
                              ({"buyer_name": "เงินสด"}, ["payment"]), ({"buyer_name": "Somchai"}, ["payment"]),
                              ({"document_type": "receipt", "payment_method": "เครดิต 30 วัน"}, ["party", "payment"]),
                              ({"document_type": "receipt", "date": "2026-06-01", "due_date": "2026-07-01"}, ["party", "payment"])):
            self.assertEqual(kinds(self.ask(self.sold(**fields), "sales")), asked, fields)


if __name__ == "__main__":
    unittest.main()
