"""识别后规整（`pearnly_core.tax_documents.printed_parties`，2026-12-14）：本方名称、分店号、全空明细行。
每条规则：成功、不触发、边界；再核 ERP 的 Claude 路线、推送明细闸、复核提示都认同一个判定。所有值都是占位值。"""
import sys
import types
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

from pearnly_core.tax_documents import printed_parties as pp  # noqa: E402

OWN = "0105500000001"
OTHER = "0105500000002"
OWN_NAME = "บริษัท ตัวอย่าง จำกัด"


def doc(**fields):
    base = {"seller_name": "บริษัท ตัวอย่าง จำกัด (สะกดอีกแบบ)", "seller_tax": OWN, "seller_branch": "00001",
            "buyer_name": "บมจ.ลูกค้า ตัวอย่าง (สำนักงานใหญ่)", "buyer_tax": OTHER, "buyer_branch": "00000",
            "notes": "Customer Code 0001", "subtotal": "100.00", "vat": "7.00", "total": "107.00",
            "lines": [{"description": "สินค้า ก", "qty": "10.00", "unit_price": "10.00", "amount": "100.00"}]}
    return base | fields


class OwnName(unittest.TestCase):
    def test_sales_seller_takes_the_master_name(self):
        out = pp.settle(doc(), OWN, OWN_NAME)
        self.assertEqual(out["seller_name"], OWN_NAME)
        self.assertEqual(out["buyer_name"], doc()["buyer_name"])  # 对方不动

    def test_purchase_buyer_takes_the_master_name(self):
        out = pp.settle(doc(seller_tax=OTHER, seller_name="ร้าน ผู้ขาย", buyer_tax=OWN, buyer_name="ตัวอย่าง"), OWN, OWN_NAME)
        self.assertEqual((out["buyer_name"], out["seller_name"]), (OWN_NAME, "ร้าน ผู้ขาย"))

    def test_tax_mismatch_or_missing_leaves_names(self):
        printed = doc()["seller_name"]
        self.assertEqual(pp.settle(doc(), OTHER[:-1] + "9", OWN_NAME)["seller_name"], printed)  # 税号不一致
        self.assertEqual(pp.settle(doc(seller_tax=None), OWN, OWN_NAME)["seller_name"], printed)  # 读不到
        self.assertEqual(pp.settle(doc(), OWN, "")["seller_name"], printed)  # 没有主档名称
        self.assertEqual(pp.settle(doc(), "0" * 13, OWN_NAME)["seller_name"], printed)  # 全 0 不算本公司

    def test_the_input_is_not_changed(self):
        original = doc()
        pp.settle(original, OWN, OWN_NAME)
        self.assertEqual(original, doc())


class Branch(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual([pp.branch_number(v) for v in ("1", "สาขาที่ 18", "00002", "สำนักงานใหญ่", "Head Office", None, "",
                                                         "สาขา-ตัวอย่าง", "123456")],
                         ["00001", "00018", "00002", "00000", "00000", "", "", "", ""])

    def test_same_rule_as_the_push(self):
        from pearnly_core.express_rules.push.field_clean import clean_branch_no
        for value in ("1", "สาขาที่ 18", "สำนักงานใหญ่", "hq", "本社", "สาขา-ตัวอย่าง", "", None, "1234567"):
            self.assertEqual(clean_branch_no(value), pp.branch_number(value))

    def test_head_office_name_with_a_branch_word_after_the_tax_id(self):
        """自相矛盾的印法（12-14 线上）：名称后写「(สำนักงานใหญ่)」，税号后又印「สาขา-…」文字、没有分店号。
        口径：没有数字分店号就不是可识别的分店（泰国税票分店须印 5 位分店号），名称明写总公司 → 00000；文字移到备注。"""
        out = pp.settle(doc(buyer_branch="สาขา-ตัวอย่าง"), OWN, OWN_NAME)
        self.assertEqual(out["buyer_branch"], "00000")
        self.assertIn("สาขา-ตัวอย่าง", out["notes"])
        self.assertIn("Customer Code 0001", out["notes"])
        # 同一张票读成 00000 的那几批：结果一样
        self.assertEqual(pp.settle(doc(), OWN, OWN_NAME)["buyer_branch"], "00000")

    def test_text_without_head_office_name_stays_blank(self):
        out = pp.settle(doc(buyer_branch="สาขา-ตัวอย่าง", buyer_name="บริษัท ลูกค้า จำกัด", notes=None), OWN, OWN_NAME)
        self.assertIsNone(out["buyer_branch"])  # 定不了：留空，不猜
        self.assertEqual(out["notes"], "สาขา-ตัวอย่าง")

    def test_printed_number_wins_over_the_name(self):
        out = pp.settle(doc(buyer_branch="สาขาที่ 3"), OWN, OWN_NAME)
        self.assertEqual(out["buyer_branch"], "00003")

    def test_untouched_when_nothing_to_settle(self):
        out = pp.settle(doc(buyer_name="บริษัท ลูกค้า จำกัด", buyer_branch=None), OWN, OWN_NAME)
        self.assertIsNone(out["buyer_branch"])
        self.assertEqual(out["notes"], "Customer Code 0001")
        # 名称里的「HQ」不算总公司（普通商号里会有）
        self.assertIsNone(pp.settle(doc(buyer_name="HQ Supplies", buyer_branch=None))["buyer_branch"])

    def test_both_sides_use_the_same_rule(self):
        out = pp.settle(doc(seller_branch="สำนักงานใหญ่", seller_name="ร้าน ผู้ขาย (สำนักงานใหญ่)", seller_tax=OTHER,
                            buyer_tax=OWN), OWN, OWN_NAME)
        self.assertEqual(out["seller_branch"], "00000")
        out = pp.settle(doc(seller_branch="สาขา-อื่น", seller_name="ร้าน ผู้ขาย (สำนักงานใหญ่)", seller_tax=OTHER), "", "")
        self.assertEqual(out["seller_branch"], "00000")


class BlankLines(unittest.TestCase):
    BLANK = {"description": None, "qty": "0.00", "unit_price": None, "amount": None, "code": "0"}

    def test_blank_line_is_dropped(self):
        out = pp.settle(doc(lines=doc()["lines"] + [self.BLANK]))
        self.assertEqual(len(out["lines"]), 1)
        self.assertTrue(pp.blank_line({"name": "", "qty": "0", "price": "", "subtotal": ""}))

    def test_gift_and_incomplete_lines_are_kept(self):
        gift = {"description": "ของแถม", "qty": "1", "unit_price": "0", "amount": "0"}
        no_name = {"description": None, "qty": "1", "unit_price": "5.00", "amount": "5.00"}
        coded = {"description": None, "qty": "0", "amount": None, "code": "A12"}
        for line in (gift, no_name, coded):
            self.assertFalse(pp.blank_line(line))
        self.assertEqual(len(pp.settle(doc(lines=[gift, no_name, coded]))["lines"]), 3)

    def test_odd_values_are_not_blank(self):
        self.assertFalse(pp.blank_line({"description": None, "qty": "abc"}))
        self.assertFalse(pp.blank_line("text"))
        self.assertEqual(pp.without_blank_lines(None), None)


class SameJudgementEverywhere(unittest.TestCase):
    """推送的明细闸、复核提示认同一个全空行判定；去掉后剩下的行照旧对税前额。"""
    ROW = {"name": "สินค้า ก", "qty": "10.00", "price": "10.00", "subtotal": "100.00"}
    BLANK = {"name": "", "qty": "0.00", "price": "", "subtotal": ""}

    def fields(self, items, subtotal="100.00"):
        return {"items": items, "subtotal": subtotal, "vat": "7.00", "total_amount": "107.00"}

    def test_push_gate(self):
        from pearnly_core.express_rules.push import common
        out = common.extract_line_items(self.fields([self.ROW, self.BLANK]), Decimal("100.00"))
        self.assertEqual((out["status"], len(out["items"])), (common.ITEMS_OK, 1))
        # 去掉后对不上照旧转人工
        out = common.extract_line_items(self.fields([self.ROW, self.BLANK]), Decimal("150.00"))
        self.assertEqual(out["status"], common.ITEMS_MISMATCH)
        # 只有全空行 = 没读到明细（表头模式），不是不完整
        self.assertEqual(common.extract_line_items(self.fields([self.BLANK]), Decimal("100.00"))["status"], common.ITEMS_EMPTY)
        # 真缺品名的行照旧不完整
        missing = {"name": "", "qty": "1", "price": "5", "subtotal": "5"}
        self.assertEqual(common.extract_line_items(self.fields([self.ROW, missing]), Decimal("105.00"))["status"],
                         common.ITEMS_INCOMPLETE)

    def test_push_keeps_original_row_numbers(self):
        from pearnly_core.express_rules.push import common
        seen = []
        common.extract_line_items(self.fields([self.BLANK, self.ROW]), Decimal("100.00"),
                                  item_mode=lambda idx, item: seen.append(idx) or common.ITEM_MODE_NONSTOCK)
        self.assertEqual(seen, [1])

    def test_push_entry_sees_the_same_rows(self):
        """旧记录：复核页逐行声明了过账类型，原件自带的全空行没有声明。推送入口先去掉全空行，不因它停在「要声明过账类型」。"""
        from pearnly_core.express_rules.contracts.push import item_posting_kinds
        fields = self.fields([dict(self.ROW, posting_kind="service"), self.BLANK])
        self.assertEqual(item_posting_kinds(fields["items"]), [])  # 不去掉：判声明不全
        cleaned = pp.fields_without_blank_lines(fields)
        self.assertEqual(item_posting_kinds(cleaned["items"]), ["service"])
        plain = self.fields([self.ROW])
        self.assertIs(pp.fields_without_blank_lines(plain), plain)  # 没有全空行原样回
        for path in ("express_rules/push/mapper.py", "express_rules/push/sales_mapper.py", "express_rules/push/choices.py"):
            source = (ROOT / "apps/pearnly_core/pearnly_core" / path).read_text(encoding="utf-8")
            self.assertIn("fields_without_blank_lines(fields", source, path)

    def test_review_hint(self):
        from pearnly_core.express_rules.contracts.line_items import review_status
        self.assertIsNone(review_status(self.fields([self.ROW, self.BLANK])))
        self.assertEqual(review_status(self.fields([self.ROW, self.BLANK], subtotal="150.00")), "mismatch")
        self.assertEqual(review_status(self.fields([self.ROW, {"name": "", "qty": "1", "price": "5", "subtotal": "5"}])),
                         "incomplete")


class ErpRoute(unittest.TestCase):
    def setUp(self):
        sys.modules.setdefault("frappe", types.ModuleType("frappe"))
        from pearnly_erp_portal.recognition import claude as erp_claude
        self.erp = erp_claude

    def test_purchase(self):
        read = {"doc_kind": "tax_invoice"}
        printed = doc(seller_tax=OTHER, seller_name="ร้าน ผู้ขาย (สำนักงานใหญ่)", seller_branch="สาขา-ตัวอย่าง", buyer_tax=OWN,
                      buyer_name="ตัวอย่าง", lines=doc()["lines"] + [BlankLines.BLANK])
        raw = self.erp.to_raw(read, printed, "purchase", OWN, OWN_NAME)
        self.assertEqual((raw["buyer_name"], raw["supplier_branch_type"], len(raw["lines"])), (OWN_NAME, "head_office", 1))
        # 没有本公司名称：照旧用读到的
        self.assertEqual(self.erp.to_raw(read, printed, "purchase", OWN)["buyer_name"], "ตัวอย่าง")

    def test_sales(self):
        raw = self.erp.to_raw({"doc_kind": "tax_invoice"}, doc(buyer_branch="สาขา-ตัวอย่าง"), "sales")
        self.assertEqual(raw["buyer_branch"], "00000")


class CoworkOwnCompany(unittest.TestCase):
    """Cowork 识别的本公司按这次上传所属的公司（`ocr.execution.own_company`，12-14）：事务所型租户（工作空间税号空或是事务所的）
    下，客户公司的采购票、销售票照 12-03 的口径判。"""
    FIRM = "0105500000009"

    def setUp(self):
        from unittest import mock
        frappe = types.ModuleType("frappe")
        frappe.local = types.SimpleNamespace(site="tenant.example.test")
        self.workspace = {"tax_id": self.FIRM, "display_name": "สำนักงานบัญชี ตัวอย่าง"}
        frappe.db = types.SimpleNamespace(get_value=lambda doctype, name, fields: (self.workspace["tax_id"],
                                                                                   self.workspace["display_name"]))
        frappe.get_hooks = lambda name: ["companies.own_identity"] if name == "cowork_ocr_own_company" else []

        def own_identity(connection, account_set):  # 同 `companies.tasks.own_identity`：账套 → 唯一一家公司主档
            found = self.owner.get((connection, account_set))
            if not found:
                return None
            row = self.companies[found["company"]]
            return row["tax_id"], row["legal_name"] or row["title"]
        frappe.get_attr = lambda path: own_identity
        self.owner = {("CONN-1", "set-a"): {"company": "C1", "branch": ""}}
        self.companies = {"C1": {"tax_id": OWN, "legal_name": OWN_NAME, "title": "ตัวอย่าง"}}
        self.enterContext(mock.patch.dict(sys.modules, {"frappe": frappe}))
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "own_company_under_test", ROOT / "apps/pearnly_cowork/pearnly_cowork/ocr/execution/own_company.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def batch(self, **fields):
        return {"workspace": "W", "target_connection": "CONN-1", "target_account_set": "set-a"} | fields

    def test_the_company_of_the_chosen_account_set(self):
        self.assertEqual(self.module.of(self.batch()), (OWN, OWN_NAME))
        for firm_tax in ("", self.FIRM):  # 事务所型：工作空间税号空或是事务所的，都不顶替客户公司
            self.workspace["tax_id"] = firm_tax
            self.assertEqual(self.module.of(self.batch())[0], OWN)

    def test_company_without_tax_is_not_replaced_by_the_firm(self):
        self.companies["C1"] = {"tax_id": "", "legal_name": "", "title": "ร้าน ตัวอย่าง"}
        self.assertEqual(self.module.of(self.batch()), ("", "ร้าน ตัวอย่าง"))

    def test_without_account_set_falls_back_to_the_workspace(self):
        self.assertEqual(self.module.of(self.batch(target_account_set="")), (self.FIRM, "สำนักงานบัญชี ตัวอย่าง"))
        self.assertEqual(self.module.of(self.batch(target_account_set="set-x")), (self.FIRM, "สำนักงานบัญชี ตัวอย่าง"))
        self.workspace["display_name"] = "tenant.example.test"  # 没起名的默认站点名不当公司名
        self.assertEqual(self.module.of(self.batch(target_connection=""))[1], "")

    def test_the_hook_is_registered_to_the_companies_lookup(self):
        hooks = (ROOT / "apps/pearnly_cowork/pearnly_cowork/hooks.py").read_text(encoding="utf-8")
        self.assertIn('cowork_ocr_own_company = ["pearnly_cowork.companies.tasks.own_identity"]', hooks)
        tasks = (ROOT / "apps/pearnly_cowork/pearnly_cowork/companies/tasks.py").read_text(encoding="utf-8")
        self.assertIn("def own_identity(connection, account_set_key)", tasks)

    def test_client_company_purchase_and_sales(self):
        """客户公司采购：票面买方栏没读出税号、本公司税号印在别处 → 补成本公司、判完整税票；销售：卖方即本公司，名称用主档。"""
        from pearnly_core.tax_documents import claude_kinds, codes
        own_tax, own_name = self.module.of(self.batch())
        slip = {"seller_tax": OTHER, "seller_name": "ปั๊ม ตัวอย่าง", "notes": f"เลขผู้เสียภาษีผู้ซื้อ {OWN}", "vat": "7.00",
                "total": "107.00", "lines": []}
        self.assertEqual(claude_kinds.document_type("fuel_receipt", slip, own_tax), codes.TAX_INVOICE)
        self.assertEqual(claude_kinds.document_type("fuel_receipt", slip, self.FIRM), codes.SIMPLIFIED_TAX_INVOICE)  # 改前
        sale = pp.settle(doc(seller_name="ตัวอย่าง สะกดอีกแบบ"), own_tax, own_name)
        self.assertEqual(sale["seller_name"], OWN_NAME)


if __name__ == "__main__":
    unittest.main()
