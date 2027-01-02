"""提交前的写账判定与推送按同一个对方记、找「要人选一次」的答案（12-02 真机 SI2569-000014）。

现象：LINE 销售散客、票上新物料，开始前答「全部新建并出库」，保存后单子停在 choice_needed:item、没排写账件。提交前的判定
（`push.form_document`）只看表单选的客户：散客没选 → 按名称记答案；提交时 `sales.entry._buyer` 按名称认到已有客户档（税号 13 个 0），
推送（`push._party`）按档的税号找 → 键不同、当没答过。修法：判定按提交时同一个认法找「会挂上的档」（`submitted_customer` /
`submitted_supplier`，只查不建），与推送共用 `push.party_of`。

在锁定的 Frappe 运行时里跑（候选离线车道）；库、主档认法、账套资料都换成替身。
"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import frappe

from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_erp_portal.express import push
from pearnly_erp_portal.purchasing import entry as purchase_entry
from pearnly_erp_portal.sales import entry as sales_entry

COMPANY = "CO-1"
WALKIN = "ลูกค้าทั่วไป"
ZEROS = "0000000000000"
VALID_TAX = "0105561116001"  # 校验位正确
CUSTOMERS = {
    "CUS-WALKIN": {"express_code": "C-0001", "customer_name": WALKIN, "tax_id": ZEROS, "branch_no": None},
    "CUS-NOTAX": {"express_code": "", "customer_name": "Somchai", "tax_id": None, "branch_no": None},
}
SUPPLIERS = {"SUP-1": {"express_code": "S-1", "supplier_name": "ร้านเดิม", "tax_id": VALID_TAX, "branch_no": None}}


def _db_value(doctype, name, fields=None, as_dict=False, **_kwargs):
    rows = {"ERP Customer": CUSTOMERS, "ERP Supplier": SUPPLIERS}.get(doctype, {})
    row = rows.get(name)
    if row is None:
        return None
    if isinstance(fields, (list, tuple)):
        return frappe._dict({field: row.get(field) for field in fields})
    return row.get(fields)


def _sales_doc(customer, buyer_name):
    return frappe._dict({"customer": customer, "buyer_name": buyer_name})


def _item_key(direction, party, item="น้ำแข็งหลอด"):
    return choice_rules.item_subject(direction, party["tax_id"], party["name"], item)


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(frappe, "local", SimpleNamespace(site="t", lang="th"), create=True))
        self.enterContext(patch.object(frappe, "db", SimpleNamespace(get_value=_db_value), create=True))
        self.by_name = {}
        self.enterContext(patch("pearnly_erp_portal.masters.selection.match_party",
                                side_effect=lambda kind, name, **kw: None if kw.get("tax_id") else self.by_name.get(name)))
        self.enterContext(patch("pearnly_erp_portal.masters.selection.unlinked_party", return_value=None))
        # 同税号几个档（12-14）：默认各税号只有一个档（库换成替身，不真查）
        self.several_patch = self.enterContext(patch("pearnly_erp_portal.masters.selection.several_by_tax", return_value=False))
        self.booked = None
        self.enterContext(patch("pearnly_erp_portal.express.book_match.party_values",
                                side_effect=lambda *a, **kw: self.booked))
        self.claim = self.enterContext(patch("pearnly_erp_portal.express.book_match.party", return_value=None))
        self.enterContext(patch.object(sales_entry, "_unknown_buyers", return_value={"Unknown buyer"}))
        self.enterContext(patch.object(push, "_walk_in_names", return_value={WALKIN, "Unknown buyer"}))


class Sales(Base):
    def test_walk_in_found_by_name_uses_the_master_tax_on_both_sides(self):
        """12-02：没选客户的散客，提交时按名称认到税号 13 个 0 的档 → 判定也按这份档的税号记物料题，推送照它找得到。"""
        self.by_name[WALKIN] = "CUS-WALKIN"
        payload = {"buyer_name": WALKIN, "party_type": "anonymous"}
        before = push.party_of(push.SALES, sales_entry.submitted_customer(payload, COMPANY), WALKIN)
        after = push._party(push.SALES, _sales_doc("CUS-WALKIN", WALKIN))
        self.assertEqual(before, after)
        self.assertEqual(before["tax_id"], ZEROS)
        self.assertEqual(_item_key("sales", before), f"sales|{ZEROS}|น้ำแข็งหลอด")
        self.assertEqual(_item_key("sales", before), _item_key("sales", after))

    def test_walk_in_without_a_master_is_keyed_by_name_on_both_sides(self):
        payload = {"buyer_name": WALKIN, "party_type": "anonymous"}
        self.assertIsNone(sales_entry.submitted_customer(payload, COMPANY))
        before = push.party_of(push.SALES, None, WALKIN)
        after = push._party(push.SALES, _sales_doc(None, WALKIN))
        self.assertEqual(before, after)
        self.assertTrue(_item_key("sales", before).startswith("sales|name:"))

    def test_selected_customer_without_tax_ignores_the_tax_read_off_the_bill(self):
        """选了没有税号的客户、识别读出了税号：推送按档（空税号）找，判定不再按识别的税号记。"""
        payload = {"customer": "CUS-NOTAX", "buyer_name": "Somchai", "buyer_tax_id": VALID_TAX}
        before = push.party_of(push.SALES, sales_entry.submitted_customer(payload, COMPANY), "Somchai")
        self.assertEqual(before, push._party(push.SALES, _sales_doc("CUS-NOTAX", "Somchai")))
        self.assertEqual(before["tax_id"], "")

    def test_walk_in_with_a_tax_and_no_master_is_keyed_by_name_on_both_sides(self):
        """散客、识别读出了税号、ERP 与账套里都认不到：提交时不建档（推送按名称），判定不再按识别的税号记。"""
        payload = {"buyer_name": WALKIN, "party_type": "anonymous", "buyer_tax_id": VALID_TAX}
        self.assertIsNone(sales_entry.submitted_customer(payload, COMPANY))
        before = push.party_of(push.SALES, sales_entry.submitted_customer(payload, COMPANY), WALKIN)
        self.assertEqual(before, push._party(push.SALES, _sales_doc(None, WALKIN)))
        self.assertEqual(before["tax_id"], "")

    def test_new_person_customer_drops_the_tax_like_the_master_save(self):
        """随单将建的个人客户：落库时不存税号（`erp_customer.normalize`），判定同样不按税号记。"""
        payload = {"buyer_name": "นาย ก", "party_type": "person", "buyer_tax_id": VALID_TAX}
        row = sales_entry.submitted_customer(payload, COMPANY)
        self.assertEqual(row.customer_name, "นาย ก")
        self.assertIsNone(row.tax_id)

    def test_new_company_customer_keeps_the_tax(self):
        payload = {"buyer_name": "บริษัท ข จำกัด", "party_type": "company", "buyer_tax_id": VALID_TAX}
        row = sales_entry.submitted_customer(payload, COMPANY)
        self.assertEqual(row.tax_id, VALID_TAX)

    def test_book_match_is_read_not_claimed_before_submit(self):
        """ERP 里没有、本单账套里同税号唯一一条：判定按那条的字段算，不认领、不建档。"""
        self.booked = ("BOOK", {"express_code": "C-9", "customer_name": "บริษัท ค", "tax_id": VALID_TAX, "branch_no": None})
        payload = {"buyer_name": "บริษัท ค", "party_type": "anonymous", "buyer_tax_id": VALID_TAX}
        row = sales_entry.submitted_customer(payload, COMPANY)
        self.assertEqual((row.express_code, row.tax_id), ("C-9", VALID_TAX))
        self.claim.assert_not_called()

    def test_unknown_buyer_is_not_a_master(self):
        payload = {"buyer_name": "Unknown buyer", "party_type": "person"}
        self.assertIsNone(sales_entry.submitted_customer(payload, COMPANY))


class Purchase(Base):
    def test_supplier_found_by_name_uses_its_tax_on_both_sides(self):
        """采购同类：没选供应商、票面没税号，提交时按名称认到带税号的档 → 判定与推送都按档的税号。"""
        self.by_name["ร้านเดิม"] = "SUP-1"
        payload = {"supplier_name": "ร้านเดิม", "supplier_tax_id": ""}
        before = push.party_of(push.PURCHASE, purchase_entry.submitted_supplier(payload, COMPANY), "ร้านเดิม",
                               payload["supplier_tax_id"], "")
        doc = frappe._dict({"supplier": "SUP-1", "supplier_name": "ร้านเดิม", "supplier_tax_id": "",
                            "supplier_branch_no": ""})
        after = push._party(push.PURCHASE, doc)
        self.assertEqual(before, after)
        self.assertEqual(before["tax_id"], VALID_TAX)

    def test_book_match_is_read_not_claimed_before_submit(self):
        self.booked = ("BOOK", {"express_code": "S-9", "supplier_name": "ร้านใหม่", "tax_id": VALID_TAX, "branch_no": None})
        row = purchase_entry.submitted_supplier({"supplier_name": "ร้านใหม่", "supplier_tax_id": VALID_TAX}, COMPANY)
        self.assertEqual(row.express_code, "S-9")
        self.claim.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class IntakeAnswerFollowsTheTicket(Base):
    """12-22 三星真机：销售收单在 LINE 上答过「选择客户」（同税号两个档），点「保存」又让人选。答案按票号记，销售单号提交时才分配：
    出卡前按预排的号、保存时没有号，别的单先提交预排的号还会变。提交前改按收单记，提交时转记到单据自己的键上。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch("pearnly_erp_portal.express.book_match.answer_book", return_value=("BK", True)))   # 答案记在哪一本名下（12-29）
        self.store = {}
        self.enterContext(patch.object(push.choices, "chosen", side_effect=lambda company, kind, subject, book=None: self.store.get(subject, "")))
        self.enterContext(patch.object(push.choices, "remember",
                                       side_effect=lambda company, kind, subject, value, label="", book=None: self.store.__setitem__(subject, value)))
        self.enterContext(patch.object(push.choices, "labels_of", return_value={}))
        self.enterContext(patch.object(push, "enabled", return_value=True))

    def face(self, number, ticket="", name="Twin"):
        party = {"name": name, "tax_id": VALID_TAX}
        return push.contracts.document(ref="preflight", direction="sales", doc_date="2026-12-22", number=number, company={"tax_id": VALID_TAX},
                                       party=party, paid=False, has_vat=False, total=30, vat=0, ticket=ticket,
                                       lines=[{"name": "x", "qty": 1, "amount": 30}])

    def subject(self, doc):
        return choice_rules.party_document_subject(push.contracts.pages(doc)[0]["fields"], "sales")

    def test_the_key_does_not_move_with_the_expected_number(self):
        asked = self.subject(self.face("SI-0041", "LI-1"))
        self.assertEqual({self.subject(self.face(number, "LI-1")) for number in ("SI-0042", "", "-")}, {asked})
        self.assertNotEqual(self.subject(self.face("SI-0041", "LI-2")), asked)  # 只管这一张
        self.assertEqual(push.contracts.pages(self.face("SI-0041", "LI-1"))[0]["fields"]["invoice_number"], "SI-0041")  # 给人看的号照旧

    def submit(self, name="Twin"):
        with patch.object(push, "document", return_value=self.face("SI-0042", name=name)), \
                patch.object(frappe, "db", SimpleNamespace(get_value=lambda *a, **k: COMPANY), create=True):
            return push.carry_party_answer("LI-1", push.SALES, "SAL-1")

    def test_the_answer_is_carried_to_the_document_when_it_is_submitted(self):
        self.store[self.subject(self.face("SI-0041", "LI-1"))] = "C-2"
        self.assertTrue(self.submit())
        self.assertEqual(self.store[self.subject(self.face("SI-0042"))], "C-2")

    def test_nothing_is_carried_without_an_answer_or_for_another_buyer(self):
        self.assertFalse(self.submit())
        self.store[self.subject(self.face("SI-0041", "LI-1"))] = "C-2"
        self.assertFalse(self.submit(name="Someone else"))
        self.assertNotIn(self.subject(self.face("SI-0042", name="Someone else")), self.store)


class WebFormPick(Base):
    """12-14：同税号几个客户 / 供应商档时，网页表单（识别后 / LINE 卡片「编辑」打开）客户 / 供应商栏留空、必填，提交必须选一个；
    不再按税号建 / 用不挂码的本地档。LINE、CC 提交不受影响（那里按票面记号出题、答案逐张记）。"""

    def setUp(self):
        super().setUp()
        self.several = True
        self.several_patch.side_effect = lambda kind, tax, **kw: bool(tax) and self.several
        self.enterContext(patch("pearnly_erp_portal.masters.selection._", side_effect=lambda text: text))

        def throw(message, *args, **kwargs):
            raise frappe.ValidationError(message)

        self.enterContext(patch.object(frappe, "throw", side_effect=throw))

    def test_sales_web_submit_without_a_customer_is_refused(self):
        payload = {"buyer_name": "เมเจอร์ โบว์ล", "buyer_tax_id": VALID_TAX, "buyer_branch_no": "00005"}
        with self.assertRaises(frappe.ValidationError):
            sales_entry._customer_key(dict(payload), COMPANY, pick=True)
        sales_entry._customer_key(dict(payload), COMPANY)  # LINE / CC：照旧（写账时按记号问）
        self.assertEqual(sales_entry._customer_key({**payload, "customer": "CUS-WALKIN"}, COMPANY, pick=True)[0],
                         "CUS-WALKIN")  # 选了：照选的
        self.several = False
        sales_entry._customer_key(dict(payload), COMPANY, pick=True)  # 只有一个档：照旧自动配

    def test_purchase_web_submit_without_a_supplier_is_refused(self):
        payload = {"supplier_name": "ร้านเดิม", "supplier_tax_id": VALID_TAX, "supplier_branch_type": "head_office"}
        with self.assertRaises(frappe.ValidationError):
            purchase_entry._supplier_key(dict(payload), COMPANY, pick=True)
        purchase_entry._supplier_key(dict(payload), COMPANY)
        self.assertEqual(purchase_entry._supplier_key({**payload, "supplier": "SUP-1"}, COMPANY, pick=True)[0], "SUP-1")

    def test_recognition_does_not_preselect_one_of_several_customers(self):
        from pearnly_erp_portal.sales import recognition

        found = {"buyer_name": "เมเจอร์ โบว์ล", "buyer_tax_id": VALID_TAX, "buyer_branch_no": "00005"}
        with patch("pearnly_erp_portal.masters.selection.match_party", return_value="CUS-WALKIN") as match:
            self.assertIsNone(recognition._customer(dict(found), COMPANY))  # 分店号恰好对上一条也不预选
            match.assert_not_called()
            self.several = False
            self.assertEqual(recognition._customer(dict(found), COMPANY), "CUS-WALKIN")

    def test_line_and_cc_submits_do_not_link_one_of_several_by_branch(self):
        # LINE 卡片「保存」、CC 收单（不带 pick）：分店号恰好对上一条也不挂它（每批必选、不预选），用不挂码的本地档、写账时按记号问
        with patch("pearnly_erp_portal.masters.selection.match_party", return_value="CUS-WALKIN") as match:
            payload = {"buyer_name": "เมเจอร์ โบว์ล", "buyer_tax_id": VALID_TAX, "buyer_branch_no": "00005"}
            self.assertEqual(sales_entry._customer_key(dict(payload), COMPANY), (None, None))
            supplier = {"supplier_name": "ร้านเดิม", "supplier_tax_id": VALID_TAX, "supplier_branch_type": "branch",
                        "supplier_branch_no": "00005"}
            self.assertEqual(purchase_entry._supplier_key(dict(supplier), COMPANY), (None, None))
            match.assert_not_called()
            self.claim.assert_not_called()  # 账套里同税号 + 分店唯一的那条也不认领


class DepartmentSameAsSaved(Base):
    """D-105 同类（12-25）：载荷没给部门的收单（CC、LINE）存单时取账本建议（`document_department.settle`），写进 Express 带它；
    提交前的判定（`push.form_document`，「会怎么写进 Express」也从这里来）原来不带部门。两边按同一个判法、同一组参数定：
    修改原单照原单（同 `purchasing.entry.post`）；网页表单（部门栏就在表单上）照旧不带；这一刻判不出的不带、不拦。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(purchase_entry, "preview", return_value={"lines": [{"line_total": 100}], "grand_total": 107,
                                                                                 "vat_amount": 7}))
        self.enterContext(patch.object(push, "_lines", return_value=[{"stock": False, "warehouse": "", "loccod": ""}]))
        self.enterContext(patch.object(push, "_unfit", return_value={}))
        self.enterContext(patch.object(push, "_term_days", return_value=0))
        self.enterContext(patch.object(push, "_matched_product", return_value=None))
        self.enterContext(patch("pearnly_erp_portal.inventory.warehouses.receiving", return_value=True))
        self.enterContext(patch.object(frappe, "clear_messages", create=True))
        self.advice = self.enterContext(patch("pearnly_erp_portal.masters.document_department.advice", return_value=(None, False)))
        self.enterContext(patch("pearnly_erp_portal.masters.document_department.ledger_code",
                                side_effect=lambda name: {"DEP-1": "01", "DEP-OLD": "09"}.get(name, "")))
        self.active = {"DEP-1"}

        def choose(company, value, keep=None):
            if value and value not in self.active and value != keep:
                raise frappe.ValidationError("This department is not available")
            return value or None

        self.enterContext(patch("pearnly_erp_portal.masters.document_department.choose", side_effect=choose))
        self.originals = {}
        self.enterContext(patch.object(frappe, "db", SimpleNamespace(
            get_value=lambda doctype, name, fields=None, as_dict=False, **kw: self.originals.get(name)
            if doctype == push.PURCHASE else _db_value(doctype, name, fields, as_dict)), create=True))

    def body(self, **payload):
        return push.form_document(push.PURCHASE, {"supplier_name": "ร้านเดิม", "doc_date": "2026-12-25", "is_paid": 0, "intake": "LI-1",
                                                  "lines": [{"description": "A", "item_type": "goods", "warehouse": "WH-2"}],
                                                  **payload}, COMPANY)

    def test_an_offered_department_is_judged_as_it_will_be_written(self):
        from pearnly_erp_portal.masters import document_department

        self.advice.return_value = ("DEP-1", False)
        self.assertEqual(self.body().get("department"), "01")
        # 建议按单据日期、单头仓（没给就第一条有仓的行）取，同存单
        self.assertEqual(self.advice.call_args.args, (COMPANY, document_department.PURCHASE, "2026-12-25", "WH-2"))
        saved = frappe._dict(document_department.settle(COMPANY, document_department.PURCHASE, day="2026-12-25", warehouse="WH-2"))
        self.assertEqual(self.body().get("department"), document_department.wire(saved))

    def test_a_ledger_that_seldom_uses_departments_is_judged_as_none(self):
        from pearnly_core.express_rules.push.choices import DEPARTMENT_NONE

        self.advice.return_value = (None, True)
        self.assertEqual(self.body().get("department"), DEPARTMENT_NONE)

    def test_a_department_chosen_on_the_card_wins_and_none_offered_is_not_sent(self):
        self.advice.return_value = ("DEP-1", False)
        self.assertEqual(self.body(department="DEP-1").get("department"), "01")
        self.advice.return_value = (None, False)
        self.assertNotIn("department", self.body())

    def test_an_amendment_keeps_the_original_department_like_saving_does(self):
        # 原单挂着已停用的部门：存单照留（keep），判定也照它，不报「部门不可用」；原单没部门、没清空过的照旧不带
        self.advice.return_value = ("DEP-1", False)
        self.originals["PD-1"] = frappe._dict(department="DEP-OLD", department_cleared=0)
        self.assertEqual(self.body(amends="PD-1").get("department"), "09")
        self.originals["PD-2"] = frappe._dict(department=None, department_cleared=0)
        self.assertNotIn("department", self.body(amends="PD-2"))

    def test_a_department_no_longer_available_is_left_out_not_refused(self):
        self.assertNotIn("department", self.body(department="DEP-GONE"))

    def test_a_web_form_is_judged_as_before(self):
        self.advice.return_value = ("DEP-1", False)
        payload = {"supplier_name": "ร้านเดิม", "doc_date": "2026-12-25", "is_paid": 0,
                   "lines": [{"description": "A", "item_type": "goods", "warehouse": "WH-2"}]}
        self.assertNotIn("department", push.form_document(push.PURCHASE, payload, COMPANY))
        self.advice.assert_not_called()
