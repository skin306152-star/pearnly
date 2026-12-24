"""写入前给人看的「会怎么写」（`pearnly_core.express_rules.push.effect`，12-24）：从写账件里取，说不准的不给。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "pearnly_core"))
from pearnly_core.express_rules.push import effect as E  # noqa: E402

REPORTED = {"reported_suppliers": [{"code": "S1", "name": "ACME"}], "reported_accounts": [{"code": "5301", "name": "Fuel"}, {"code": "5302", "name": "Rent"}],
            "reported_products": [{"code": "P1", "name": "Ice"}], "reported_departments": [{"code": "D1", "name": "Shop"}],
            "reported_payment_types": [{"prefix": "TN", "name": "Transfer BBL"}]}


def bought(**more):
    return {"direction": "purchase", "doctype": "RR", "supplier": {"code": "S1", "name": "ACME CO", "supplier_new": False}, "vat_amount": "7.00", "doc_lane": "goods",
            "items_account": "5301", "items": [{"name": "Fuel", "item_mode": "direct_account"}], **more}


def shown(payload, direction="purchase"):
    rows = E.rows(E.effect(payload, REPORTED), direction, lambda key: key, [item["name"] for item in payload["items"]])
    return {row["key"]: row["value"] for row in rows.get("head") or ()}, rows.get("lines")


class Effect(unittest.TestCase):
    def test_what_is_certain_is_shown_with_its_name(self):
        head, lines = shown(bought(depcod="D1", srv_vattyp="2"))
        self.assertEqual(head, {"payment": "guide.option.payment.credit", "party": "S1 · ACME", "account": "5301 · Fuel",
                                "service_vat": "guide.option.service_vat.cash_basis", "department": "D1 · Shop"})
        self.assertIsNone(lines)   # 整张同一个科目：写在上面一次，行下不重复
        head, _lines = shown(bought(doctype="HP", pay_method={"prefix": "TN", "account": "1112"}, srv_vattyp="1"))
        self.assertEqual((head["payment"], "service_vat" in head), ("TN · Transfer BBL", False))

    def test_different_accounts_and_items_go_under_their_own_line(self):
        head, lines = shown(bought(items=[{"name": "a", "item_mode": "direct_account", "account": "5301"}, {"name": "b", "item_mode": "direct_account", "account": "5302"},
                                          {"name": "Ice", "code": "P1", "item_mode": "stock_item"}, {"name": "new", "item_mode": "stock_item"}]))
        self.assertNotIn("account", head)
        self.assertEqual(lines, ["5301 · Fuel", "5302 · Rent", "P1 · Ice", ""])   # 没有编码的物料写的时候才定：不说

    def test_what_the_computer_decides_when_writing_is_left_out(self):
        head, _lines = shown(bought(supplier={"name": "NEW CO", "supplier_new": True}, items=[{"name": "Ice", "code": "P1", "item_mode": "stock_item"}]))
        self.assertEqual(head, {"payment": "guide.option.payment.credit"})   # 对方没编码、库存行的科目、没选过的部门
        sale = {"direction": "sales", "doctype": "HS", "customer": {"code": "C1", "customer_new": False}, "items_account": "4101",
                "items": [{"name": "Ice", "code": "P1", "item_mode": "stock_sale", "cost_choice": "none"}]}
        head, lines = shown(sale, "sales")
        self.assertEqual((head, lines), ({"payment": "guide.option.payment.cash", "party": "C1"}, ["P1 · Ice · guide.q.cost_basis · guide.option.cost_basis.none"]))

    def test_lines_are_only_put_where_they_belong(self):
        found = E.effect(bought(items=[{"name": "a", "item_mode": "direct_account", "account": "5301"}, {"name": "b", "item_mode": "direct_account", "account": "5302"}]), REPORTED)
        lines = lambda names: E.rows(found, "purchase", str, names).get("lines")
        self.assertEqual(lines(["A ", "b"]), ["5301 · Fuel", "5302 · Rent"])
        self.assertEqual(lines(["a", "c"]), ["5301 · Fuel", ""])     # 那一行品名不同：不挂
        self.assertIsNone(lines(["a", "", "b"]))                     # 画面多一行空行：整张不挂
        self.assertIsNone(lines(None))

    def test_tax_folded_into_cost(self):
        head, _lines = shown(bought(doc_lane="expense", vat_amount="0.00", vat_capitalized="1234.5"))
        self.assertEqual(head["vat_expensed"], "1,234.50")
        self.assertNotIn("vat_expensed", shown(bought(doc_lane="expense", vat_capitalized="0.00"))[0])

    def test_the_default_stock_account_of_a_purchase_is_not_promised(self):
        """期末盘存制的账套，电脑写的时候把默认存货科目换成购货科目：没人选过科目的采购不说。"""
        for items in ([], [{"name": "a", "item_mode": "direct_account"}]):
            self.assertNotIn("account", shown(bought(items=items, account_source="config_default"))[0])

    def test_the_service_vat_basis_follows_the_history_like_the_computer_does(self):
        basis = lambda srv, **more: E.effect(bought(**more), {**REPORTED, "reported_suppliers": [{"code": "S1", "srv": srv}, {"code": "S2", "srv": "12"}]}).get("service_vat")
        self.assertEqual((basis("1", srv_vattyp="2"), basis("2", srv_vattyp="1")), ("accrual", "cash_basis"))   # 历史一贯：选过的不作数
        self.assertEqual((basis("12", srv_vattyp="2"), basis("", srv_vattyp="2"), basis("12")), ("cash_basis", "cash_basis", None))
        self.assertIsNone(basis("2", items=[{"name": "Ice", "code": "P1", "item_mode": "stock_item"}]))
        self.assertIsNone(basis("2", vat_amount="0.00"))
        self.assertIsNone(E.effect(bought(srv_vattyp="2"), {}).get("service_vat"))   # 没读过供应商档：不知道历史

    def test_a_long_name_still_finds_its_line(self):
        long = "x" * 70
        found = E.effect(bought(items=[{"name": long[:50], "item_mode": "direct_account", "account": "5301"}, {"name": "b", "item_mode": "direct_account", "account": "5302"}]), REPORTED)
        self.assertEqual(E.rows(found, "purchase", str, [long, "b"])["lines"], ["5301 · Fuel", "5302 · Rent"])

    def test_a_document_without_lines_goes_to_its_one_account(self):
        self.assertEqual(shown(bought(items=[]))[0]["account"], "5301 · Fuel")

    def test_only_plain_purchases_and_sales(self):
        for payload in (None, {}, {"histories": []}, bought(doctype="SR"), {**bought(), "direction": "sales", "doctype": "HS", "pos": {}, "refund": {"x": 1}},
                        {"direction": "sales", "doctype": "HS", "pos": {"x": 1}}):
            self.assertIsNone(E.effect(payload, REPORTED), payload)
        self.assertEqual(E.rows(None, "purchase", str), {})

    def test_operator_entry_says_only_what_express_will_not_decide_itself(self):
        found = E.effect(bought(doctype="HP", depcod="D1", pay_method={"prefix": "TN"}, items=[{"name": "Ice", "code": "P1", "item_mode": "stock_item"}]), REPORTED)
        rows = E.rows(E.operated(found), "purchase", lambda key: key, ["ice "])
        self.assertEqual(([row["key"] for row in rows["head"]], rows["lines"]), (["party", "department"], ["P1 · Ice"]))
        self.assertEqual([row["key"] for row in E.rows(E.operated(E.effect(bought())), "purchase", str)["head"]], ["payment", "party"])


if __name__ == "__main__":
    unittest.main()
