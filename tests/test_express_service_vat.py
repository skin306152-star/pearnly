"""服务品进项税口径（`express_rules.push.service_vat`，10-29）：这本账套的历史定得了的不问，定不了才问一次、按「这本账套 ×
这家供应商」记住，记过的写进载荷 ``srv_vattyp``（载荷 13）。"""
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "apps/pearnly_core")]

from pearnly_core.express_rules.push import choices as C  # noqa: E402
from pearnly_core.express_rules.push import service_vat as V  # noqa: E402

TAX = "0105536080112"
NAME = "BANGCHAK GREENNET CO.,LTD."


def supplier(srv, code="B004", tax=TAX):
    return {"code": code, "name": NAME, "tax_id": tax, "branch": "00000", "srv": srv}


def config(*rows):
    return {"reported_suppliers": list(rows), "reported_accounts": [{"code": "53-05-02-00", "name": "ค่าน้ำมัน"}]}


def purchase(**fields):
    # 写明买方的完整税票（可抵进项）：映射器走进项车道、载荷带税额，桌面版才按口径写
    return {"seller_name": NAME, "seller_tax": TAX, "seller_branch": "00000", "document_type": "tax_invoice",
            "buyer_tax": "0105561000017", "buyer_name": "บริษัท ผู้ซื้อ จำกัด", "vat": "20.48", "total_amount": "313.00", "payment_status": "unpaid",
            "items": [{"name": "ค่าบริการ", "qty": "1", "price": "292.52", "subtotal": "292.52",
                       "posting_kind": "service"}], **fields}


def needed(result):
    return [item for item in result["needed"] if item["kind"] == V.KIND]


def resolve(fields, conf, remembered=None, **kwargs):
    return C.resolve(fields, direction="purchase", posting_kind=None, config=conf, remembered=remembered or {},
                     account_resolved=True, **kwargs)


class Rule(unittest.TestCase):
    def test_rule(self):
        self.assertEqual(V.basis(has_vat=False, cash=False, service=True, supplier="2"), V.NO_VAT)
        self.assertEqual(V.basis(has_vat=True, cash=True, service=True, supplier="2"), V.ACCRUAL)
        self.assertEqual(V.basis(has_vat=True, cash=False, service=False, supplier="2"), V.ACCRUAL)
        self.assertEqual(V.basis(has_vat=True, cash=False, service=True, supplier="2", book="12"), V.CASH_BASIS)
        # 这家两种都有：不退到整本看，问
        self.assertIsNone(V.basis(has_vat=True, cash=False, service=True, supplier="12", book="1"))
        self.assertEqual(V.basis(has_vat=True, cash=False, service=True, supplier="12", chosen="cash_basis"), "2")
        # 这家没有历史（"0"）：看整本
        self.assertEqual(V.basis(has_vat=True, cash=False, service=True, supplier="0", book="2"), "2")
        self.assertIsNone(V.basis(has_vat=True, cash=False, service=True, supplier="", book="12"))
        self.assertEqual(V.book_verdict(["1", "0", "2", ""]), "12")
        self.assertIn(V.KIND, C.KINDS)  # 账套记忆按 KINDS 存取、列出（KINDS 写成字面量，Cowork 文件夹任务照抄它）


class AskOnlyWhenHistoryCannotDecide(unittest.TestCase):
    def test_a_consistent_supplier_is_not_asked(self):
        for srv in ("1", "2"):
            self.assertEqual(needed(resolve(purchase(), config(supplier(srv), supplier("12", "X", "0")))), [], srv)

    def test_a_mixed_supplier_is_asked_once_then_remembered_into_the_payload(self):
        result = resolve(purchase(), config(supplier("12")))
        [item] = needed(result)
        self.assertEqual([option["code"] for option in item["options"]], ["accrual", "cash_basis"])
        again = resolve(purchase(), config(supplier("12")), remembered={V.KIND: {item["subject"]: "cash_basis"}})
        self.assertEqual(needed(again), [])
        payload = {"direction": "purchase", "payload_version": 5}
        C.apply_to_payload(payload, again["applied"])
        self.assertEqual((payload[V.PAYLOAD_KEY], payload["payload_version"]), ("2", V.PAYLOAD_VERSION))

    def test_a_new_supplier_follows_the_book(self):
        other = supplier("2", "X", "0105500000000")
        self.assertEqual(needed(resolve(purchase(), config(other))), [])
        self.assertEqual(len(needed(resolve(purchase(), config(other, supplier("1", "Y", "0105500000001"))))), 1)

    def test_cash_stock_only_no_vat_and_old_catalogs_are_not_asked(self):
        mixed = config(supplier("12"))
        self.assertEqual(needed(resolve(purchase(payment_status="paid"), mixed)), [])
        stock = purchase(items=[{"name": "น้ำมัน", "qty": "1", "price": "1", "subtotal": "292.52", "posting_kind": "stock"}])
        self.assertEqual(needed(resolve(stock, mixed)), [])
        self.assertEqual(needed(resolve(purchase(vat="0"), mixed)), [])
        old = config({k: v for k, v in supplier("12").items() if k != "srv"})
        self.assertEqual(needed(resolve(purchase(), old)), [])

    def test_a_company_wide_memory_keys_the_book(self):
        """ERP 按公司记：归类键带账套键，同一家供应商在另一本账套要另问。"""
        [item] = needed(resolve(purchase(), config(supplier("12")), book="BOOK-A"))
        self.assertTrue(item["subject"].startswith("BOOK-A|"))
        other = resolve(purchase(), config(supplier("12")), remembered={V.KIND: {item["subject"]: "accrual"}},
                        book="BOOK-B")
        self.assertEqual(len(needed(other)), 1)

    def test_every_entry_asks_and_a_remembered_choice_is_applied(self):
        """12-04（真机：Cowork LINE 赊购文具票保存后在电脑上拒写 SERVICE_VAT_BASIS_CHOICE）：原来只有 ERP（``ask_service_vat``）和
        CC 对话（引导模式）问，现在不分入口都问（参数已删）；记过的照用。"""
        [item] = needed(resolve(purchase(), config(supplier("12"))))
        self.assertEqual(len(needed(resolve(purchase(), config(supplier("12")), guided=False))), 1)
        quiet = resolve(purchase(), config(supplier("12")), remembered={V.KIND: {item["subject"]: "accrual"}})
        self.assertEqual((needed(quiet), quiet["applied"][V.KIND]), ([], "accrual"))

    def test_the_three_inputs_follow_the_desktop(self):
        """判据对齐 CC 桌面版（逐例见 tests/test_companion_contract.py）：明细对不上（不写明细）= 有服务品（库存行也问）；走费用车道 = 没税。"""
        mixed = config(supplier("12"))
        stock = [{"name": "น้ำมัน", "qty": "1", "price": "292.52", "subtotal": "292.52", "posting_kind": "stock"}]
        self.assertEqual(needed(resolve(purchase(items=stock, subtotal="292.52"), mixed)), [])
        self.assertEqual(len(needed(resolve(purchase(items=stock, subtotal="100.00"), mixed))), 1)  # 对不上：桌面版不写明细
        # 走费用车道的票（没写买方、简易税票、小票选了不抵）：载荷税额是 0，桌面版不按口径写，不问
        self.assertEqual(needed(resolve(purchase(buyer_tax="", buyer_name=""), mixed)), [])
        self.assertEqual(needed(resolve(purchase(document_type="receipt"), mixed)), [])

    def test_sales_payloads_carry_it_only_when_chosen(self):
        """有意变化（主会话 11-12，引导式第 1 期）：以前销项载荷从不带口径（CC 桌面版写死 1）；现在销项也按账套历史定 / 人选一次，
        选了才带同名键 ``srv_vattyp``（``2`` 盖 21，见 tests/test_express_rules_guided.py）。没选的销项载荷与以前相同。"""
        payload = {"direction": "sales", "payload_version": 1}
        C.apply_to_payload(payload, {V.KIND: "cash_basis"})
        self.assertEqual(payload[V.PAYLOAD_KEY], "2")
        untouched = {"direction": "sales", "payload_version": 1}
        C.apply_to_payload(untouched, {})
        self.assertNotIn(V.PAYLOAD_KEY, untouched)


if __name__ == "__main__":
    unittest.main()
