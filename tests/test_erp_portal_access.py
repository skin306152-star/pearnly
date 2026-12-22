"""Offline checks for the ERP portal access rules.

No Frappe, no Site, no network: `access.rules` must stay pure. The role names are
compared against the product's own feature catalogue (`features.json`, ADR-009)
that the control plane reads and turns into roles, so a rename on either side fails
here instead of silently granting nothing.
"""
import ast
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_erp_portal"))
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))  # 税号校验位与识别共用 `pearnly_core.tax_documents`

from pearnly_erp_portal.access import rules  # noqa: E402
from pearnly_erp_portal.products import contracts  # noqa: E402
from pearnly_erp_portal.products import workbook as product_workbook  # noqa: E402
from pearnly_erp_portal.purchasing import contracts as purchase_contracts  # noqa: E402
from pearnly_erp_portal.inventory import contracts as stock_contracts  # noqa: E402
from pearnly_erp_portal.inventory import workbook as stock_workbook  # noqa: E402
from pearnly_erp_portal.cashier import contracts as cashier_contracts  # noqa: E402
from pearnly_erp_portal.masters import contracts as master_contracts  # noqa: E402
from pearnly_erp_portal.sales import contracts as sales_contracts  # noqa: E402

CATALOG = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/features.json"
SHARED = ROOT / "apps/pearnly_control/pearnly_control/features.py"


def _catalog():
    return json.loads(CATALOG.read_text())


def _base_roles():
    """The base roles are cross-product policy and stay in the control plane."""
    tree = ast.parse(SHARED.read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "BASE_ROLES" for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError(f"BASE_ROLES not found in {SHARED}")


class RoleParity(unittest.TestCase):
    def test_admin_role_matches_control_plane(self):
        self.assertEqual(rules.ADMIN_ROLE, _catalog()["admin_role"])

    def test_base_role_is_granted_by_control_plane(self):
        self.assertIn(rules.BASE_ROLE, _base_roles())

    def test_feature_roles_match_control_plane(self):
        expected = {item["code"]: item["role"] for item in _catalog()["features"] if item["role"]}
        self.assertTrue(expected, "control plane must enforce at least one ERP feature")
        for code, role in expected.items():
            with self.subTest(code=code):
                self.assertEqual(rules.FEATURE_ROLES.get(code), role)

    def test_every_capability_points_at_a_real_feature(self):
        for capability, features in rules.CAPABILITY_FEATURES.items():
            with self.subTest(capability=capability):
                self.assertTrue(features, "a capability must name at least one feature")
                for feature in features:
                    self.assertIn(feature, rules.FEATURE_ROLES)


class Capabilities(unittest.TestCase):
    def test_purchase_requires_the_feature_role(self):
        self.assertEqual(rules.required_roles("purchase.read"), ("ERP Purchase",))
        self.assertTrue(rules.can({"ERP Purchase"}, "purchase.read"))
        self.assertTrue(rules.can({"ERP Purchase"}, "purchase.write"))
        self.assertFalse(rules.can({"Desk User"}, "purchase.read"))

    def test_unknown_capability_is_denied(self):
        self.assertEqual(rules.required_roles("purchase.delete"), ())
        self.assertFalse(rules.can({"ERP Admin", "ERP Purchase"}, "purchase.delete"))

    def test_admin_role_alone_grants_no_business_capability(self):
        self.assertFalse(rules.can({rules.ADMIN_ROLE}, "purchase.read"))


class RecordScope(unittest.TestCase):
    """看谁的记录不再按角色写死（用户 11-14 / 12-04）：管理员判据只剩「是不是管理员」，可见范围在 `guard.own_only`
    （原生 If Owner，`tests/test_erp_record_scope.py`）。"""

    def test_admin_roles_only_say_who_is_admin(self):
        self.assertEqual(rules.ADMIN_ROLES, (rules.ADMIN_ROLE, rules.SYSTEM_ADMIN_ROLE))

    def test_no_role_table_decides_whose_records_are_seen(self):
        for name in ("record_scope", "ALL_RECORDS", "OWN_RECORDS", "ALL_RECORDS_ROLES"):
            self.assertFalse(hasattr(rules, name), name)


class TeamRoles(unittest.TestCase):
    def test_team_management_is_admin_only(self):
        self.assertEqual(rules.required_roles("team.manage"), (rules.ADMIN_ROLE,))
        self.assertTrue(rules.can({rules.ADMIN_ROLE}, "team.manage"))
        self.assertFalse(rules.can({"ERP Purchase"}, "team.manage"))

    def test_only_roles_present_on_the_site_are_assignable(self):
        present = ["ERP Purchase", "Desk User", "System Manager"]
        self.assertEqual(rules.assignable_roles(present), ("ERP Purchase",))
        self.assertTrue(rules.is_assignable("ERP Purchase", present))
        # 平台角色与产品管理员角色永不外发
        self.assertFalse(rules.is_assignable("System Manager", present))
        self.assertFalse(rules.is_assignable(rules.ADMIN_ROLE, [rules.ADMIN_ROLE]))

    def test_nothing_is_assignable_without_purchased_roles(self):
        self.assertEqual(rules.assignable_roles(["Desk User"]), ())


class ProductContracts(unittest.TestCase):
    def test_blank_price_stays_blank(self):
        # 旧线上强调过：0 当默认值会让"没设价"与"真的 ฿0"在库里变成同一个值。
        self.assertIsNone(contracts.decimal_or_none(None))
        self.assertIsNone(contracts.decimal_or_none(""))
        self.assertEqual(str(contracts.decimal_or_none("0")), "0")

    def test_negative_or_junk_price_is_rejected(self):
        for value in ("-1", "abc", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                contracts.decimal_or_none(value)

    def test_unit_factor_must_be_positive(self):
        self.assertEqual(str(contracts.unit_factor(12)), "12")
        for value in (0, -3, None, "x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                contracts.unit_factor(value)

    def test_name_is_required_and_bounded(self):
        self.assertEqual(contracts.require_name("  สินค้า  "), "สินค้า")
        with self.assertRaises(ValueError):
            contracts.require_name("   ")
        with self.assertRaises(ValueError):
            contracts.require_name("x" * (contracts.MAX_NAME + 1))

    def test_costs_are_masked_without_the_role(self):
        """成本连同"设过没有"的标记一起清 —— 否则看不到成本的人会读到一个"未设"的假答案。"""
        row = {"name": "PRD-1", "default_cost": "12", "cost_set": 1}
        masked = contracts.mask_costs(dict(row), False)
        self.assertIsNone(masked["default_cost"])
        self.assertIsNone(masked["cost_set"])
        self.assertEqual(masked["name"], "PRD-1")
        self.assertEqual(contracts.mask_costs(dict(row), True), row)

    def test_the_next_product_code_continues_the_series(self):
        """编码由系统发：接着已有最大号往下排，认不出的编码（人手填的别家规则）不参与计数。"""
        self.assertEqual(contracts.next_code([]), "P-000001")
        self.assertEqual(
            contracts.next_code(["P-000001", "P-000010", "手工码", "", "P-ABC"]), "P-000011")
        self.assertEqual(contracts.next_code([None, "P-000999"]), "P-001000")

    def test_import_headers_cover_field_names_legacy_words_and_labels(self):
        """表头认三套：字段名、旧表格里的写法、界面标签（四语）。"""
        aliases = product_workbook.header_aliases({"ชื่อสินค้า": "product_name",
                                                  "售價": "unit_price"})
        self.assertEqual(aliases["product_name"], "product_name")
        self.assertEqual(aliases["name_th"], "product_name")
        self.assertEqual(aliases["ชื่อสินค้า"], "product_name")
        self.assertEqual(aliases["售價"], "unit_price")
        # 批次 / 有效期已删（10-29）：老表里那两列不再认，导入时略过
        self.assertNotIn("track_expiry", aliases)
        self.assertNotIn("批次", aliases)

    def test_the_downloaded_template_parses_back_to_its_own_columns(self):
        """模板闭环：表头就是界面那几句，认回来必须还是同一批字段、同一个顺序。"""
        labels = {key: field for field, key in product_workbook.FIELD_LABELS}
        aliases = product_workbook.header_aliases(labels)
        headers = product_workbook.template_headers(lambda key: key)
        self.assertEqual(headers, [key for _field, key in product_workbook.FIELD_LABELS])
        for (field, _key), header in zip(product_workbook.FIELD_LABELS, headers):
            self.assertEqual(aliases[header.strip().lower()], field)
        self.assertEqual(len(set(product_workbook.FIELD_LABELS)), len(product_workbook.FIELD_LABELS))

    def test_the_template_has_one_merged_code_column(self):
        """条码与二维码在界面与模板上都是**一格**（用户 2026-09-22 口径）。"""
        fields = [field for field, _key in product_workbook.FIELD_LABELS]
        self.assertIn("code_value", fields)
        self.assertNotIn("barcode", fields)
        self.assertNotIn("qr_payload", fields)

    def test_the_merged_code_column_routes_by_shape_on_import(self):
        """合并的那一列按内容形状落回两列：短 ASCII 是条码，中文/长串是二维码内容。"""
        aliases = product_workbook.header_aliases()
        columns = {0: aliases["商品名称"], 1: aliases["条码/二维码"]}
        for value, column in (("8850000009912", "barcode"),
                              ("00123456", "barcode"),
                              ("https://shop.example/p/1", "qr_payload"),
                              ("盘点 QR 001", "qr_payload"),
                              ("A" * 120, "qr_payload")):
            with self.subTest(value=value[:20]):
                record = product_workbook._record(["テスト商品", value], columns)
                self.assertEqual(record.get(column), value)
                self.assertNotIn("code_value", record)

    def test_a_legacy_two_column_sheet_still_imports(self):
        """老表还是两列（条码 / 二维码内容）：照旧各落各的，不被合并列吃掉。"""
        aliases = product_workbook.header_aliases()
        columns = {0: aliases["商品名称"], 1: aliases["barcode"], 2: aliases["qr_payload"]}
        self.assertEqual(columns[1], "barcode")
        self.assertEqual(columns[2], "qr_payload")
        record = product_workbook._record(["旧表商品", "8850000009912", "QR-旧值"], columns)
        self.assertEqual(record["barcode"], "8850000009912")
        self.assertEqual(record["qr_payload"], "QR-旧值")
        # 合并列与具体列同时在：具体那一列说话（谁写的更明确就听谁的）。
        columns = {0: aliases["商品名称"], 1: aliases["barcode"],
                   2: aliases["条码/二维码"]}
        record = product_workbook._record(["両方", "00123456", "盘点 QR 001"], columns)
        self.assertEqual(record["barcode"], "00123456")
        self.assertEqual(record["qr_payload"], "盘点 QR 001")

    def test_the_shared_shape_rule_matches_the_frontend(self):
        """前端 `desk/products.js` 的 BARCODE_SHAPE 与这里必须同一张表（两处要一起改）。"""
        for value, column in ((None, "barcode"), ("", "barcode"), ("8850000009912", "barcode"),
                              ("00123456", "barcode"), ("abc-123", "barcode"),
                              ("https://shop.example/p/1", "qr_payload"),
                              ("盘点 QR 001", "qr_payload"), ("A" * 101, "qr_payload"),
                              ("A" * 100, "barcode")):
            with self.subTest(value=str(value)[:20]):
                self.assertEqual(contracts.code_field(value), column)

    def test_the_shown_code_falls_back_to_the_qr_payload(self):
        """界面与表格上显示的"码"：条码优先，没有条码时才用二维码内容。"""
        self.assertEqual(contracts.shown_code({"barcode": "BC-1", "qr_payload": "QR-1"}), "BC-1")
        self.assertEqual(contracts.shown_code({"barcode": None, "qr_payload": "QR-1"}), "QR-1")
        self.assertEqual(contracts.shown_code({"barcode": "", "qr_payload": None}), "")
        self.assertEqual(contracts.shown_code(None), "")

    def test_the_stocktake_sheet_accepts_the_merged_column_name(self):
        """盘点表的同义列：商品那边的码合并成一格后，盘点表表头也跟着认这一句。"""
        aliases = stock_workbook.header_aliases()
        self.assertEqual(aliases["条码/二维码"], "barcode")
        self.assertEqual(aliases["barcode / qr code"], "barcode")
        self.assertEqual(aliases["条码"], "barcode")

    def test_every_template_label_exists_in_the_language_pack(self):
        """模板表头取自语言包：包里缺哪一条，模板上就会露出键名。"""
        table = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/i18n/messages.tsv").read_text(encoding="utf-8")
        keys = {line.split("\t")[-1].strip() for line in table.splitlines() if "\t" in line}
        for _field, key in product_workbook.FIELD_LABELS:
            self.assertIn(key, keys)

    def test_stock_role_sees_cost_but_a_shop_role_does_not(self):
        self.assertTrue(rules.cost_visible({rules.FEATURE_ROLES["warehouses"]}))
        self.assertTrue(rules.cost_visible({rules.ADMIN_ROLE}))
        self.assertFalse(rules.cost_visible({rules.FEATURE_ROLES["products"]}))
        self.assertFalse(rules.cost_visible(set()))

    def test_product_capabilities_follow_the_products_feature(self):
        role = rules.FEATURE_ROLES["products"]
        self.assertTrue(rules.can({role}, "products.view"))
        self.assertTrue(rules.can({role}, "products.manage"))
        self.assertFalse(rules.can({rules.FEATURE_ROLES["cashier"]}, "products.manage"))

    def test_stock_role_may_view_products_but_not_manage_them(self):
        # 库存岗位做入库/出库要先看得到商品，但商品主数据仍归商品岗位。
        stock = rules.FEATURE_ROLES["warehouses"]
        self.assertTrue(rules.can({stock}, "products.view"))
        self.assertFalse(rules.can({stock}, "products.manage"))


class PurchaseAmounts(unittest.TestCase):
    def test_totals_follow_the_legacy_shape(self):
        # 旧线上实测过的一组：小计 100、VAT 7、WHT 5 → 净应付 102。
        totals = purchase_contracts.compute_totals(
            lines=[{"qty": 1, "unit_price": 100, "vat_rate": 7}],
            has_vat=True, doc_kind="service", wht_amount=5,
        )
        self.assertEqual(str(totals["subtotal"]), "100.00")
        self.assertEqual(str(totals["vat_amount"]), "7.00")
        self.assertEqual(str(totals["grand_total"]), "107.00")
        self.assertEqual(str(totals["net_payable"]), "102.00")

    def test_wht_can_come_from_a_rate(self):
        totals = purchase_contracts.compute_totals(
            lines=[{"qty": 2, "unit_price": 50}], has_vat=False, doc_kind="service",
            wht_rate=3,
        )
        self.assertEqual(str(totals["wht_amount"]), "3.00")
        self.assertEqual(str(totals["net_payable"]), "97.00")

    def test_line_discount_and_document_adjustments(self):
        totals = purchase_contracts.compute_totals(
            lines=[{"qty": 3, "unit_price": 10, "discount": 5}],
            has_vat=False, doc_kind="goods", discount_total=2, rounding="0.5",
        )
        self.assertEqual(str(totals["subtotal"]), "25.00")
        self.assertEqual(str(totals["net_payable"]), "23.50")

    def test_bad_lines_are_rejected(self):
        cases = [
            ([], True, "lines"),
            ([{"qty": 0, "unit_price": 10}], False, "greater than 0"),
            ([{"qty": 1, "unit_price": -1}], False, "invalid"),
            ([{"qty": 1, "unit_price": 10, "discount": 20}], False, "exceeds"),
        ]
        for lines, has_vat, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                purchase_contracts.compute_totals(lines=lines, has_vat=has_vat, doc_kind="goods")

    def test_payment_status_follows_the_amount(self):
        status = purchase_contracts.payment_status
        self.assertEqual(status(0, "102.00"), "unpaid")
        self.assertEqual(status("50", "102.00"), "partial")
        self.assertEqual(status("102", "102.00"), "paid")
        self.assertEqual(status("150", "102.00"), "paid")

    def test_only_allowed_status_transitions(self):
        can = purchase_contracts.can_transition
        self.assertTrue(can("draft", "submitted"))
        self.assertTrue(can("draft", "void"))
        self.assertTrue(can("submitted", "void"))
        self.assertFalse(can("submitted", "draft"))
        self.assertFalse(can("void", "draft"))
        self.assertFalse(can("void", "submitted"))

    def test_duplicate_key_needs_both_supplier_and_doc_no(self):
        key = purchase_contracts.duplicate_key
        self.assertEqual(key("ACME", "IV-1"), "acme:iv-1")
        # 单据类型不进判据：同一家供应商的同一个单号就是同一张单。
        self.assertEqual(key("ACME", "IV-1"), key("ACME", "iv-1"))
        self.assertIsNone(key("ACME", ""))
        self.assertIsNone(key("", "IV-1"))


class StockRollingCost(unittest.TestCase):
    """滚动加权成本：口径照旧线上 rolling.py，重点是"成本未知不变成零"。"""

    def test_opening_with_zero_qty_has_no_cost(self):
        bal = stock_contracts.opening_balance(0, 100)
        self.assertEqual(bal.qty, 0)
        self.assertIsNone(bal.unit)
        self.assertIsNone(bal.value)

    def test_opening_establishes_cost(self):
        bal = stock_contracts.opening_balance(10, "12.50")
        self.assertEqual(str(bal.qty), "10")
        self.assertEqual(str(bal.value), "125.00")
        self.assertEqual(str(bal.unit), "12.50")

    def test_purchase_averages_the_cost(self):
        bal = stock_contracts.opening_balance(10, 10)          # 100
        bal, detail = stock_contracts.receive_priced(bal, 10, 20)  # +200
        self.assertEqual(str(bal.qty), "20")
        self.assertEqual(str(bal.value), "300.00")
        self.assertEqual(str(bal.unit), "15.00")
        self.assertEqual(str(detail["amount"]), "200.00")

    def test_issue_uses_the_current_unit_cost_without_repricing(self):
        bal = stock_contracts.opening_balance(20, 15)              # 300
        bal, detail = stock_contracts.issue(bal, 5)
        self.assertEqual(str(bal.qty), "15")
        self.assertEqual(str(detail["unit_price"]), "15.00")
        self.assertEqual(str(detail["amount"]), "75.00")
        self.assertEqual(str(bal.value), "225.00")
        self.assertEqual(str(bal.unit), "15.00")

    def test_unknown_cost_never_becomes_zero(self):
        # 从未确立成本：出库只减数量，金额与单价必须留空。
        bal, detail = stock_contracts.issue(stock_contracts.ZERO_BALANCE, 3)
        self.assertEqual(str(bal.qty), "-3")
        self.assertIsNone(bal.unit)
        self.assertIsNone(bal.value)
        self.assertIsNone(detail["amount"])
        self.assertIsNone(detail["unit_price"])

    def test_return_in_uses_current_cost_and_keeps_the_average(self):
        bal = stock_contracts.opening_balance(10, 10)
        bal, _ = stock_contracts.issue(bal, 4)          # 60
        bal, _ = stock_contracts.receive_at_cost(bal, 4)  # +40 → 100
        self.assertEqual(str(bal.qty), "10")
        self.assertEqual(str(bal.value), "100.00")
        self.assertEqual(str(bal.unit), "10.00")

    def test_count_movement_settles_to_the_counted_quantity(self):
        bal = stock_contracts.opening_balance(10, 5)
        bal, _ = stock_contracts.apply_move(bal, -4)
        self.assertEqual(str(bal.qty), "6")
        bal, _ = stock_contracts.apply_move(bal, 4)
        self.assertEqual(str(bal.qty), "10")

    def test_signed_qty_follows_the_movement_type(self):
        signed = stock_contracts.signed_qty
        self.assertEqual(str(signed("purchase_in", 5)), "5")
        self.assertEqual(str(signed("stock_out", 5)), "-5")
        self.assertEqual(str(signed("adjust", -2)), "-2")
        with self.assertRaises(ValueError):
            signed("nonsense", 1)

    def test_negative_quantity_is_rejected_for_directional_types(self):
        with self.assertRaises(ValueError):
            stock_contracts.signed_qty("purchase_in", -1)

    def test_signed_base_is_the_only_quantity_carried(self):
        # 方向只由符号表达：落库的数量直接就是滚存用的数量。
        self.assertEqual(str(stock_contracts.signed_base("stock_out", 3, 2)), "-6")
        self.assertEqual(str(stock_contracts.signed_base("purchase_in", 3, 12)), "36")
        self.assertEqual(str(stock_contracts.signed_base("adjust", -4, 1)), "-4")

    def test_replaying_stored_movements_is_stable(self):
        # 同一份流水实时记一次、事后重算一次，结果必须一致（这是"结存可由流水重建"的前提）。
        movements = [
            {"movement_type": "opening", "qty_base": 10, "cost_known": True, "unit_cost": 10},
            {"movement_type": "stock_in", "qty_base": 5, "cost_known": True, "unit_cost": 20},
            {"movement_type": "stock_out", "qty_base": -3, "cost_known": True, "unit_cost": 20},
            {"movement_type": "count", "qty_base": 4, "cost_known": True, "unit_cost": 1},
        ]
        final, rows = stock_contracts.roll(stock_contracts.ZERO_BALANCE, movements)
        self.assertEqual(str(final.qty), "16")
        # 出库按当时均价 13.33 计价后，入库 4 件 @1 元把均价拉低。
        self.assertEqual(str(rows[1]["bal_qty"]), "15")
        self.assertEqual(str(rows[2]["bal_qty"]), "12")
        self.assertAlmostEqual(float(rows[2]["bal_unit_cost"]), 13.33, places=2)

    def test_unit_conversion_uses_the_factor(self):
        self.assertEqual(str(stock_contracts.to_base(2, 12)), "24")
        for bad in (0, -1, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                stock_contracts.to_base(1, bad)

    def test_opening_date_splits_movements(self):
        movements = [
            {"posting_date": "2026-08-31", "movement_type": "opening", "qty_base": 5,
             "cost_known": True, "unit_cost": 10},
            {"posting_date": "2026-09-01", "movement_type": "stock_in", "qty_base": 3,
             "cost_known": True, "unit_cost": 10},
            {"posting_date": "2026-09-10", "movement_type": "stock_out", "qty_base": -1,
             "cost_known": True, "unit_cost": 10},
        ]
        before, period = stock_contracts.movements_before(movements, "2026-09-01")
        # 期内从 date_from 当天算起，期初是它之前的结转。
        self.assertEqual([m["qty_base"] for m in before], [5])
        self.assertEqual([m["qty_base"] for m in period], [3, -1])




class CashierSettlement(unittest.TestCase):
    """付款结算与找零：口径照旧线上 payment_settlement.py，一条都不放宽。"""

    def test_cash_payment_with_change(self):
        payments, paid, change = cashier_contracts.settle(
            [{"method": "cash", "amount": 100}], 87)
        self.assertEqual(str(paid), "100.00")
        self.assertEqual(str(change), "13.00")
        self.assertEqual(payments[0]["method"], "cash")

    def test_qr_is_normalised_to_promptpay(self):
        payments, _, _ = cashier_contracts.settle([{"method": "qr", "amount": 50}], 50)
        self.assertEqual(payments[0]["method"], "promptpay")

    def test_exact_non_cash_payment_is_fine(self):
        _, paid, change = cashier_contracts.settle([{"method": "card", "amount": 50}], 50)
        self.assertEqual((str(paid), str(change)), ("50.00", "0.00"))

    def test_non_cash_overpay_is_rejected(self):
        # 非现金多付不给找零：要么是错，要么得改单。
        with self.assertRaises(cashier_contracts.SettlementError) as ctx:
            cashier_contracts.settle([{"method": "card", "amount": 60}], 50)
        self.assertEqual(ctx.exception.detail, "noncash_overpay")

    def test_underpayment_is_rejected(self):
        with self.assertRaises(cashier_contracts.SettlementError) as ctx:
            cashier_contracts.settle([{"method": "cash", "amount": 40}], 50)
        self.assertEqual(ctx.exception.detail, "underpaid")

    def test_split_payment_may_change_from_the_cash_part(self):
        _, paid, change = cashier_contracts.settle(
            [{"method": "card", "amount": 50}, {"method": "cash", "amount": 60}], 100)
        self.assertEqual((str(paid), str(change)), ("110.00", "10.00"))

    def test_zero_total_takes_no_payment(self):
        self.assertEqual(cashier_contracts.settle([], 0), ([], 0, 0))
        with self.assertRaises(cashier_contracts.SettlementError) as ctx:
            cashier_contracts.settle([{"method": "cash", "amount": 10}], 0)
        self.assertEqual(ctx.exception.detail, "zero_total")

    def test_bad_payment_rows_are_rejected(self):
        cases = [
            ([{"method": "crypto", "amount": 10}], "method"),
            ([{"method": "cash", "amount": 0}], "amount"),
            ([{"method": "cash", "amount": -5}], "amount"),
            ([{"method": "cash", "amount": "10.555"}], "amount"),
            (["cash"], "payment"),
        ]
        for payments, detail in cases:
            with self.subTest(detail=detail), self.assertRaises(
                    cashier_contracts.SettlementError) as ctx:
                cashier_contracts.settle(payments, 10)
            self.assertEqual(ctx.exception.detail, detail)

    def test_sale_totals_apply_discount_and_vat(self):
        # 行净额 2×50−10 = 90；单据折扣 5 → 应税 85；VAT 7% = 5.95；合计 90.95。
        totals = cashier_contracts.sale_totals(
            [{"qty": 2, "unit_price": 50, "discount": 10}], discount_total=5, vat_rate=7)
        self.assertEqual(str(totals["subtotal"]), "90.00")
        self.assertEqual(str(totals["discount_total"]), "5.00")
        self.assertEqual(str(totals["vat_amount"]), "5.95")
        self.assertEqual(str(totals["grand_total"]), "90.95")

    def test_sale_totals_reject_non_positive_qty_and_big_discounts(self):
        with self.assertRaises(cashier_contracts.SettlementError):
            cashier_contracts.sale_totals([{"qty": 0, "unit_price": 10}])
        with self.assertRaises(cashier_contracts.SettlementError):
            cashier_contracts.sale_totals([], )
        with self.assertRaises(cashier_contracts.SettlementError):
            cashier_contracts.sale_totals([{"qty": 1, "unit_price": 10, "discount": 20}])
        with self.assertRaises(cashier_contracts.SettlementError):
            cashier_contracts.sale_totals([{"qty": 1, "unit_price": 10}], discount_total=20)

    def test_shift_cash_expectation_and_difference(self):
        # 备用金 500 + 现金实收 1000 − 找零 60 = 1440
        expected = cashier_contracts.shift_expected(500, 1000, 60)
        self.assertEqual(str(expected), "1440.00")
        self.assertEqual(str(cashier_contracts.shift_difference(1400, expected)), "-40.00")
        self.assertEqual(str(cashier_contracts.shift_difference(1500, expected)), "60.00")


class BuyerNormalisation(unittest.TestCase):
    """买方归一化：类型决定哪些字段有意义，不该有的值一律清掉。"""

    def test_company_keeps_tax_id_and_branch(self):
        clean = master_contracts.normalize_buyer({
            "customer_name": "ACME", "party_type": "company", "tax_id": "0105",
            "branch_type": "branch", "branch_no": "00001"})
        self.assertEqual(clean["tax_id"], "0105")
        self.assertEqual((clean["branch_type"], clean["branch_no"]), ("branch", "00001"))

    def test_company_head_office_drops_the_branch_number(self):
        clean = master_contracts.normalize_buyer({
            "customer_name": "ACME", "party_type": "company", "branch_type": "hq",
            "branch_no": "00001"})
        self.assertIsNone(clean["branch_no"])

    def test_person_and_anonymous_drop_tax_id_and_branch(self):
        for party in ("person", "foreign", "anonymous"):
            with self.subTest(party=party):
                clean = master_contracts.normalize_buyer({
                    "customer_name": "Walk-in", "party_type": party, "tax_id": "0105",
                    "branch_type": "branch", "branch_no": "1"})
                self.assertIsNone(clean["tax_id"])
                self.assertIsNone(clean["branch_type"])
                self.assertIsNone(clean["branch_no"])

    def test_unknown_party_type_falls_back_to_company(self):
        clean = master_contracts.normalize_buyer({"customer_name": "X", "party_type": "nonsense"})
        self.assertEqual(clean["party_type"], "company")

    def test_overlong_values_are_rejected(self):
        with self.assertRaises(ValueError):
            master_contracts.normalize_buyer({"customer_name": "x" * 300})

    def test_fiscal_month_bounds(self):
        self.assertTrue(master_contracts.fiscal_month_ok(1))
        self.assertTrue(master_contracts.fiscal_month_ok("12"))
        self.assertFalse(master_contracts.fiscal_month_ok(0))
        self.assertFalse(master_contracts.fiscal_month_ok(13))
        self.assertFalse(master_contracts.fiscal_month_ok("jan"))


class TaxIds(unittest.TestCase):
    """录制问题 #11：公司 / 供应商 / 客户与采购识别同一套泰国税号校验。"""

    def test_thirteen_digits_must_pass_the_check_digit(self):
        self.assertEqual(master_contracts.tax_id_problem("0105599999999"), master_contracts.TAX_ID_CHECKSUM)
        for good in ("0735527000289", "0-7355-27000-28-9", "0105555400542 ", "", None):
            self.assertIsNone(master_contracts.tax_id_problem(good), good)

    def test_own_company_needs_a_thai_tax_id_but_foreign_parties_may_differ(self):
        for other in ("12345", "GB123456789", "01055554005420"):
            self.assertEqual(master_contracts.tax_id_problem(other, thai_required=True), master_contracts.TAX_ID_FORMAT)
            self.assertIsNone(master_contracts.tax_id_problem(other))


class StockSearch(unittest.TestCase):
    """录制问题 #1：库存页「按名称或条码搜」—— 名称、编码、条码、二维码内容任一包含关键字都命中（12-12 起字段同全部物料搜索框，
    `masters.search_rules.row_matches`）。"""

    def test_name_code_barcode_and_qr_content_all_match(self):
        from pearnly_erp_portal.masters import search_rules

        def matches(row, query):
            return search_rules.row_matches(row, query, search_rules.PRODUCT)

        product = {"name": "PRD-00042", "product_name": "Matcha Latte", "code": "P-0007", "barcode": "8850001112223",
                   "qr_payload": "https://example.test/item/42", "internal_code": "TC-FT-0028", "category_name": "Drinks",
                   "attribute": "Green"}
        for query in ("matcha", "p-0007", "8850001112223", "item/42", "tc-ft", "drinks", "green", "prd-00042",
                      "matcha latte", "matcha  latte", "latte matcha", "green p-0007", "", None):  # 不论先后、可以跨栏（12-22）
            self.assertTrue(matches(product, query), query)
        self.assertFalse(matches(product, "8850009999999"))
        self.assertFalse(matches(product, "latte mocha"))  # 每个词都要有
        self.assertFalse(matches({}, "x"))


class IntegrationBinding(unittest.TestCase):
    """LINE：团队管理里逐人勾选（`ERP LINE`）才开通，租户管理员本人默认可用（用户 2026-09-25）。"""

    def test_the_line_switch_opens_it(self):
        for capability in ("integration.read", "integration.manage"):
            with self.subTest(capability=capability):
                self.assertTrue(rules.can({rules.LINE_ROLE}, capability))
                self.assertTrue(rules.can({rules.ADMIN_ROLE}, capability))

    def test_a_business_job_alone_does_not_open_it(self):
        for feature, role in rules.FEATURE_ROLES.items():
            with self.subTest(feature=feature):
                self.assertFalse(rules.can({role}, "integration.read"))
                self.assertFalse(rules.can({role}, "integration.manage"))
        from pearnly_erp_portal.access import menu
        self.assertFalse(rules.can(set(menu.roles()) - {menu.role("team")}, "integration.read"))

    def test_without_the_switch_there_is_nothing_to_bind(self):
        self.assertFalse(rules.can({"Desk User"}, "integration.read"))
        self.assertEqual(rules.required_roles("integration.read"),
                         rules.required_roles("integration.manage"))

    def test_the_line_switch_carries_no_document_rights(self):
        for capability in ("purchase.write", "sales.write", "products.view"):
            with self.subTest(capability=capability):
                self.assertFalse(rules.can({rules.LINE_ROLE}, capability))

    def test_unbind_word_list_keeps_the_words_the_user_types(self):
        """解绑是**用户手打的词**，翻了就等于这个功能不存在（登记在 keep-cjk）。"""
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/integrations"
                  / "handlers.py").read_text()
        tree = ast.parse(source)
        words = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "UNBIND_WORDS" for t in node.targets
            ):
                words = ast.literal_eval(node.value)
        self.assertIsNotNone(words, "UNBIND_WORDS must stay a literal list of words")
        # 与 DMS 通道收同一批词：老用户按旧话术打字也必须能解绑。
        for word in ("ยกเลิกการผูก", "ยกเลิกการเชื่อมต่อ", "解绑", "unbind"):
            self.assertIn(word, words)


class SalesDocuments(unittest.TestCase):
    """销项单据契约：金额与确认前的闸。本仓不做税务发票（用户 2026-09-23）。"""

    def test_vat_is_added_on_top_of_the_net(self):
        totals = sales_contracts.compute_totals(
            [{"description": "A", "qty": 1, "unit_price": "1000"}], vat_rate=7)
        self.assertEqual(str(totals["subtotal"]), "1000.00")
        self.assertEqual(str(totals["vat_amount"]), "70.00")
        self.assertEqual(str(totals["grand_total"]), "1070.00")

    def test_vat_inclusive_price_is_unwound(self):
        totals = sales_contracts.compute_totals(
            [{"description": "A", "qty": 1, "unit_price": "107"}], vat_rate=7,
            price_includes_vat=True)
        self.assertEqual(str(totals["vat_amount"]), "7.00")
        self.assertEqual(str(totals["net_after_vat"]), "100.00")
        self.assertEqual(str(totals["grand_total"]), "107.00")

    def test_line_percentage_discount(self):
        totals = sales_contracts.compute_totals(
            [{"description": "A", "qty": 2, "unit_price": "100", "discount_pct": 10}],
            vat_rate=0)
        self.assertEqual(str(totals["lines"][0]["discount"]), "20.00")
        self.assertEqual(str(totals["lines"][0]["line_total"]), "180.00")

    def test_header_discount_is_spread_over_the_taxable_base(self):
        totals = sales_contracts.compute_totals(
            [{"description": "A", "qty": 1, "unit_price": "100"},
             {"description": "B", "qty": 1, "unit_price": "100"}],
            vat_rate=7, header_discount_amount=20)
        self.assertEqual(str(totals["header_discount"]), "20.00")
        self.assertEqual(str(totals["vat_base"]), "180.00")
        self.assertEqual(str(totals["grand_total"]), "192.60")

    def test_discounts_never_push_a_line_or_the_document_below_zero(self):
        line = sales_contracts.compute_totals(
            [{"description": "A", "qty": 1, "unit_price": "200", "discount": 500}], vat_rate=0)
        self.assertEqual(str(line["lines"][0]["line_total"]), "0.00")
        head = sales_contracts.compute_totals(
            [{"description": "A", "qty": 1, "unit_price": "200"}], vat_rate=0,
            header_discount_pct=200)
        self.assertEqual(str(head["header_discount"]), "200.00")

    def test_wht_is_not_part_of_the_amounts_any_more(self):
        totals = sales_contracts.compute_totals(
            [{"description": "A", "qty": 1, "unit_price": "1000"}], vat_rate=7)
        self.assertNotIn("wht_amount", totals)
        self.assertNotIn("net_payable", totals)

    def test_only_a_receipt_is_gated_on_amount(self):
        # 收据不要求已收款：去掉税票之后，收据同时承担现金卖货与赊账两种情形。
        self.assertEqual(sales_contracts.confirm_gates(
            {"doc_kind": sales_contracts.RECEIPT, "grand_total": 0}), ["zero_amount"])
        self.assertEqual(sales_contracts.confirm_gates(
            {"doc_kind": sales_contracts.RECEIPT, "grand_total": 107,
             "payment_status": "unpaid"}), [])
        self.assertEqual(sales_contracts.confirm_gates(
            {"doc_kind": sales_contracts.RECEIPT, "grand_total": 107,
             "payment_status": "paid", "payment_method": "cash",
             "payment_date": "2026-09-21"}), [])

    def test_the_collection_status_follows_the_received_amount(self):
        status = sales_contracts.payment_status_for
        self.assertEqual(status(0, 107), "unpaid")
        self.assertEqual(status(40, 107), "partial")
        self.assertEqual(status(107, 107), "paid")
        self.assertEqual(status(200, 107), "paid")
        self.assertEqual(sales_contracts.PAYMENT_METHODS, ("cash", "transfer", "promptpay", "other"))

    def test_a_quotation_is_not_gated(self):
        self.assertEqual(sales_contracts.confirm_gates(
            {"doc_kind": sales_contracts.QUOTATION, "grand_total": 0}), [])

    def test_the_catalogue_carries_no_tax_document_kinds(self):
        """用户 2026-09-23 去掉开票侧：单据类型里不能再出现税票与冲正单。"""
        self.assertEqual(sales_contracts.DOC_KINDS, ("quotation", "receipt"))
        for gone in ("tax_invoice", "tax_invoice_simple", "tax_invoice_receipt",
                     "credit_note", "debit_note"):
            with self.subTest(kind=gone):
                self.assertNotIn(gone, sales_contracts.DOC_KINDS)

    def test_the_statuses_are_the_records_lifecycle(self):
        self.assertEqual(sales_contracts.STATUSES, ("draft", "submitted", "void"))
        self.assertEqual(sales_contracts.EDITABLE_STATUSES, (sales_contracts.DRAFT,))


class SalesDocumentActions(unittest.TestCase):
    """状态 × 动作：只有草稿能改，确认之后只能作废（没有红冲/补开/转票）。"""

    def test_draft_can_be_edited_and_confirmed_but_not_voided(self):
        actions = sales_contracts.allowed_actions(sales_contracts.DRAFT)
        self.assertIn("edit", actions)
        self.assertIn("confirm", actions)
        self.assertNotIn("void", actions)

    def test_a_confirmed_document_can_only_be_voided(self):
        self.assertEqual(sales_contracts.allowed_actions(sales_contracts.SUBMITTED), ("void",))
        for gone in ("edit", "credit_note", "debit_note", "pdf", "convert"):
            self.assertNotIn(gone, sales_contracts.allowed_actions(sales_contracts.SUBMITTED))

    def test_a_voided_document_allows_nothing(self):
        self.assertEqual(sales_contracts.allowed_actions(sales_contracts.VOID), ())

    def test_an_unknown_status_allows_nothing(self):
        self.assertEqual(sales_contracts.allowed_actions("nonsense"), ())
        self.assertFalse(sales_contracts.can("nonsense", "confirm"))
        self.assertTrue(sales_contracts.can(sales_contracts.DRAFT, "confirm"))


class SalesDocumentDownstream(unittest.TestCase):
    """销售单的来源与唯一自动下游（出库）。"""

    def test_only_a_confirmed_receipt_moves_stock(self):
        self.assertTrue(sales_contracts.should_post_stock(sales_contracts.RECEIPT,
                                                          sales_contracts.SUBMITTED))
        for status in (sales_contracts.DRAFT, sales_contracts.VOID):
            with self.subTest(status=status):
                self.assertFalse(sales_contracts.should_post_stock(sales_contracts.RECEIPT,
                                                                   status))

    def test_a_quotation_never_moves_stock(self):
        self.assertFalse(sales_contracts.should_post_stock(sales_contracts.QUOTATION,
                                                           sales_contracts.SUBMITTED))

    def test_the_three_sources_are_named(self):
        self.assertEqual(sales_contracts.SOURCES,
                         ("pos", "ocr", "manual"))


class RecognisedDocumentMapping(unittest.TestCase):
    """识别结果 → 建单字段（纯函数）。模型返回什么形状都在这里看得见。"""

    def test_a_printed_document_maps_through(self):
        mapped = sales_contracts.map_recognised({
            "doc_no": "R-1", "doc_date": "2026-09-21", "buyer_name": "ACME",
            "buyer_type": "company", "buyer_address": "Bangkok", "has_vat": True,
            "vat_rate": 7,
            "lines": [{"description": "item", "qty": 2, "unit_price": "100"}]})
        self.assertEqual(mapped["doc_kind"], sales_contracts.RECEIPT)
        self.assertEqual(mapped["party_type"], "company")
        self.assertEqual(mapped["address"], "Bangkok")
        self.assertEqual(len(mapped["lines"]), 1)
        self.assertEqual(mapped["vat_rate"], 7)

    def test_tax_document_fields_are_not_part_of_the_shape(self):
        """去掉开票侧之后，识别结果里带的税号/分店/预扣税不再进建单字段。"""
        mapped = sales_contracts.map_recognised({
            "buyer_tax_id": "0105550000001", "buyer_branch_type": "branch",
            "buyer_branch_no": "00002", "wht_rate": 3})
        for gone in ("tax_id", "branch_type", "branch_no", "wht_rate"):
            with self.subTest(field=gone):
                self.assertNotIn(gone, mapped)

    def test_unknown_values_fall_back_instead_of_leaking_in(self):
        mapped = sales_contracts.map_recognised({"buyer_type": "nonsense"})
        self.assertEqual(mapped["party_type"], "company")

    def test_empty_and_description_less_lines_are_dropped(self):
        mapped = sales_contracts.map_recognised(
            {"lines": [{"description": "  "}, {"qty": 2}, {"description": "ok"}]})
        self.assertEqual([line["description"] for line in mapped["lines"]], ["ok"])

    def test_the_seller_name_stands_in_when_no_buyer_is_printed(self):
        mapped = sales_contracts.map_recognised({"seller_name": "Shop Co"})
        self.assertEqual(mapped["buyer_name"], "Shop Co")

    def test_totals_are_never_taken_from_the_model(self):
        """金额一律我们自己算：识别结果里带 total 也必须被忽略。"""
        mapped = sales_contracts.map_recognised(
            {"lines": [{"description": "x", "qty": 2, "unit_price": "10"}],
             "grand_total": 999, "vat_amount": 999})
        self.assertNotIn("grand_total", mapped)
        totals = sales_contracts.compute_totals(mapped["lines"], vat_rate=7)
        self.assertEqual(str(totals["grand_total"]), "21.40")

    def test_the_source_file_and_hash_are_kept(self):
        mapped = sales_contracts.map_recognised({}, source_file="/private/x.pdf",
                                                image_sha256="abc")
        self.assertEqual(mapped["source_file"], "/private/x.pdf")
        self.assertEqual(mapped["image_sha256"], "abc")


def _has_openpyxl() -> bool:
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        return False
    return True


# 解析层本身不连库，但读 xlsx 要 openpyxl —— 它只在 bench 环境里装着（宿主没有），
# 所以这份用例在宿主上明确跳过，真正的执行证据在实验室探针里（那边有这个库）。
@unittest.skipUnless(_has_openpyxl(), "openpyxl is only installed in the bench environment")
class ProductWorkbookImport(unittest.TestCase):
    """Excel 导入的解析层（纯规则，不连库）：表头别名、逐行校验、空行跳过。"""

    def _book(self, rows):
        import io

        import openpyxl

        book = openpyxl.Workbook()
        sheet = book.active
        for row in rows:
            sheet.append(list(row))
        buffer = io.BytesIO()
        book.save(buffer)
        return buffer.getvalue()

    def test_headers_are_matched_by_alias(self):
        data = self._book([["商品名称", "รหัส", "单价", "条码"],
                           ["ผงซักฟอก", "P-1", "25.5", "8850000000001"]])
        rows, errors = product_workbook.parse_workbook(data)
        self.assertEqual(errors, [])
        self.assertEqual(rows[0]["product_name"], "ผงซักฟอก")
        self.assertEqual(rows[0]["code"], "P-1")
        self.assertEqual(str(rows[0]["unit_price"]), "25.5")
        self.assertEqual(rows[0]["barcode"], "8850000000001")

    def test_a_sheet_without_a_name_column_is_rejected(self):
        data = self._book([["编码", "单价"], ["P-1", "25"]])
        with self.assertRaises(ValueError):
            product_workbook.parse_workbook(data)

    def test_bad_numbers_and_missing_names_become_row_errors(self):
        data = self._book([["名称", "单价"],
                           ["ok", "10"],
                           ["not-a-number", "abc"],
                           ["", "5"]])
        rows, errors = product_workbook.parse_workbook(data)
        self.assertEqual([row["product_name"] for row in rows], ["ok"])
        self.assertEqual([error["row"] for error in errors], [3, 4])

    def test_blank_rows_are_skipped(self):
        data = self._book([["名称"], ["a"], [None, None], ["b"]])
        rows, errors = product_workbook.parse_workbook(data)
        self.assertEqual(len(rows), 2)
        self.assertEqual(errors, [])

    def test_flags_accept_the_usual_truthy_words(self):
        data = self._book([["名称", "vat", "批次"],
                           ["a", "ใช่", "1"],
                           ["b", "no", ""]])
        rows, _errors = product_workbook.parse_workbook(data)
        self.assertIs(rows[0]["vat_applicable"], True)
        self.assertNotIn("track_batch", rows[0])
        self.assertIs(rows[1]["vat_applicable"], False)

    def test_a_non_workbook_is_rejected(self):
        with self.assertRaises(ValueError):
            product_workbook.parse_workbook(b"not an xlsx")


if __name__ == "__main__":
    unittest.main()
