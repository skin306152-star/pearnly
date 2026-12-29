"""CC 桌面版「问一次就能写」的拒写，服务端在所有人在场的入口都先出题（12-04 主会话：Cowork LINE 赊购文具票存下去在电脑上拒写
SERVICE_VAT_BASIS_CHOICE；原因是那一题只在 ERP 与 CC 对话里问）。

`ack_rules.NEEDS_PERSON_CODES`（桌面版拒写、重试结论一样、要人处理的码）逐个归类：
- :data:`ONE_ANSWER`：人选一次就能写 —— 共用写账规则在 ``guided=False``（LINE、网页复核、人点的推送、定时任务）时也出对应的题；
- :data:`NOT_ONE_ANSWER`：要人在 Express / 单据里改、或只在引导式载荷里出现（引导卡按回执出题）——写明原因。
新加的拒写码不归类，这里就红。服务品口径的逐例一致另在 tests/test_companion_contract.py（`ServiceVatAskedWhereTheDesktopRefuses`）。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_core")]

from pearnly_core.cc_desktop.wire import ack_rules  # noqa: E402
from pearnly_core.express_rules.push import choices, stock_acc_group  # noqa: E402
from pearnly_core.express_rules.push import common  # noqa: E402

ONE_ANSWER = {
    "SUPPLIER_BRANCH_AMBIGUOUS": "party", "CUSTOMER_BRANCH_AMBIGUOUS": "party",
    "SUPPLIER_DUP_SUSPECTED": "party", "CUSTOMER_DUP_SUSPECTED": "party",
    "SERVICE_VAT_BASIS_CHOICE": "service_vat",
    "STOCK_ACC_GROUP_UNFIT": "stock_group",
}
NOT_ONE_ANSWER = {
    # 只在引导式载荷 21 里出现：回执 meta.choice 带候选，引导卡照它出题（`ack_rules.CHOICE_CODES`）
    **{code: "guided payload only" for code in (*common.GUIDED_CHOICE_CODES, *common.GUIDED_REFUSAL_CODES)},
    # 要人改单据 / 票面、或在 Express 里改档案、科目、设置，选一次解决不了
    **{code: "fix the document or Express" for code in (
        "FIELD_TOO_LONG", "PAYLOAD_INVALID", "ACCOUNT_DIR_NOT_ALLOWED", "ACCOUNT_COMPANY_MISMATCH", "DUPLICATE_CONTENT_DIFFERS",
        "PRIOR_DOC_STILL_IN_ERP", "NO_ACCOUNT_SELECTION", "JOURNAL_BOOK_NOT_FOUND", "ACCOUNT_NOT_POSTABLE", "POS_INVALID",
        "ITEM_GROUP_ACCOUNT_MISSING", "PERIOD_LOCKED", "STOCK_INSUFFICIENT", "QTY_DECIMALS", "REINDEX_UNAVAILABLE", "STOCK_ITEM_NOT_FOUND", "SERVICE_ITEM_NOT_FOUND",
        "VOID_DOCUMENT_CHANGED", "VOID_DOCUMENT_NOT_FOUND", "REFUND_ORIGINAL_NOT_FOUND", "REFUND_ORIGINAL_CHANGED",
        "REFUND_LINE_NOT_FOUND", "REFUND_EXCEEDS_ORIGINAL", "REFUND_CUSTOMER_NOT_COPIED", "SUPPLIER_NOT_IN_APMAS",
        "CUSTOMER_NOT_IN_ARMAS", "WALK_IN_CUSTOMER_UNCLEAR", "ERR_LOCATION", "STOCK_IN_FAILED", "ACCOUNT_CODE_IS_STOCK_ITEM")},
    # 收款单（载荷 20）：发票余额、发票、收款方式、现金 / 存款科目，要人核对或在 Express 设
    **{code: "collection receipt" for code in ("already_collected", "invoice_not_found", "receipt_type_invalid",
                                               "cash_account_missing", "deposit_account_missing")},
}
TAX, NAME = "0105536080112", "BANGCHAK GREENNET CO.,LTD."


def purchase(**fields):
    return {"seller_name": NAME, "seller_tax": TAX, "seller_branch": "00000", "document_type": "tax_invoice",
            "buyer_tax": "0105561000017", "buyer_name": "บริษัท ผู้ซื้อ จำกัด", "vat": "20.48", "subtotal": "292.52",
            "total_amount": "313.00", "payment_status": "unpaid",
            "items": [{"name": "ค่าบริการ", "qty": "1", "price": "292.52", "subtotal": "292.52", "posting_kind": "service"}],
            **fields}


def kinds(fields, config, direction="purchase"):
    found = choices.resolve(fields, direction=direction, posting_kind=None, config=config, remembered={},
                            account_resolved=True)  # 不传 guided：LINE、网页复核、人点的推送、定时任务
    return [item["kind"] for item in found["needed"]]


class EveryRefusalIsClassified(unittest.TestCase):
    def test_each_needs_person_code_is_one_answer_or_named_otherwise(self):
        self.assertEqual(set(ONE_ANSWER) | set(NOT_ONE_ANSWER), set(ack_rules.NEEDS_PERSON_CODES))
        self.assertEqual(set(ONE_ANSWER) & set(NOT_ONE_ANSWER), set())


class OneAnswerRefusalsAreAskedWithoutGuided(unittest.TestCase):
    def test_branch_ambiguous_party(self):
        rows = [{"code": "S1", "name": NAME, "tax_id": TAX, "branch": "00001"},
                {"code": "S2", "name": NAME, "tax_id": TAX, "branch": "00002"}]
        self.assertIn(ONE_ANSWER["SUPPLIER_BRANCH_AMBIGUOUS"], kinds(purchase(), {"reported_suppliers": rows}))
        sale = {"buyer_name": NAME, "buyer_tax": TAX, "buyer_branch": "00000", "vat": "0", "items": []}
        self.assertIn(ONE_ANSWER["CUSTOMER_BRANCH_AMBIGUOUS"], kinds(sale, {"reported_customers": rows}, "sales"))

    def test_near_name_suspected_duplicate(self):
        # 名称相近（写法不同）才是疑似重复；完全同名桌面版直接用那个档（逐例见 test_companion_contract）
        rows = [{"code": "S9", "name": "BANGCHAK GREENNET CO LTD", "tax_id": "", "branch": ""}]
        self.assertIn(ONE_ANSWER["SUPPLIER_DUP_SUSPECTED"], kinds(purchase(seller_tax=""), {"reported_suppliers": rows}))
        sale = {"buyer_name": NAME, "buyer_tax": "", "vat": "0", "items": []}
        self.assertIn(ONE_ANSWER["CUSTOMER_DUP_SUSPECTED"], kinds(sale, {"reported_customers": rows}, "sales"))

    def test_service_vat_basis(self):
        rows = [{"code": "S1", "name": NAME, "tax_id": TAX, "branch": "00000", "srv": "12"}]
        self.assertIn(ONE_ANSWER["SERVICE_VAT_BASIS_CHOICE"], kinds(purchase(), {"reported_suppliers": rows}))

    def test_stock_account_group(self):
        """存货科目组不在 `resolve` 里判：推送 / 提交前试算按 `stock_acc_group.new_item_group` 停在「要人选」（Cowork、ERP 都不分入口）。"""
        payload = {"items": [{"item_mode": "stock_item", "code": "", "name": "New item"}]}
        config = {"reported_stock_acc_groups": [{"acccod": "DM", "fit": True, "used_by": 17},
                                                {"acccod": "ST10", "fit": True, "used_by": 1}],
                  "catalog_fingerprint": {"stock_master_count": 37}}
        found = stock_acc_group.new_item_group(payload, config)
        self.assertEqual(found.fail_reason, stock_acc_group.REASON_ACC_GROUP_REQUIRED)


if __name__ == "__main__":
    unittest.main()
