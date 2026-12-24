"""货品采购里记在通用费用物料上的明细行（共用层 `pearnly_core.mrerp`，`new_units.EXPENSE_LINE`；12-25 D-114，主会话定 B）。

ERP 采购答「记入费用」、票面价外另加 VAT 时识别补一行「不可抵扣的增值税」（151 + 10.57）。写 MR.ERP 原来把它当新物料：问单位、按品名建档
（PG691225-843529 两行，物料档多出「ภาษีซื้อที่ขอคืนไม่ได้」）。同类只一套记法：这一行挂 Cowork 费用采购那件通用费用物料 EXPENSE
（同一段建法、只建一次），货品行照常；单位题、按品名建档都不看这一行。纯函数与替身，不连网、不要 Frappe。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.mrerp import new_units  # noqa: E402
from pearnly_core.mrerp.push import autocreate  # noqa: E402
from pearnly_core.mrerp.push.xlsx import fmt, purchase  # noqa: E402

VAT = "ภาษีซื้อที่ขอคืนไม่ได้"
FIELDS = {"direction": "purchase", "seller_tax": "0105561000046", "seller_name": "Shop", "buyer_tax": "0105561000038",
          "subtotal": "161.57", "vat": "0", "total_amount": "161.57",
          "items": [{"name": "UM24C", "qty": "2", "unit_price": "75.5", "amount": "151.00", "unit": "BOX"},
                    {"name": VAT, "qty": "1", "unit_price": "10.57", "amount": "10.57", new_units.EXPENSE_LINE: True}]}
HISTORY = {"id": "ERP-1", "direction": "purchase", "fields": FIELDS}


class Adapter:
    """导入那一侧的替身：记下建了哪些物料、是不是按费用物料建的。"""

    def __init__(self):
        self.module = type("M", (), {"expense": False, "doc_type": "purchase"})()
        self.made = []

    def create_products(self, products, mappings, expense=None):
        self.made.append(([row["name"] for row in products], expense))
        return {row["code"]: True for row in products}


class ExpenseLine(unittest.TestCase):
    def test_the_line_is_not_asked_a_unit(self):
        observed = {"unit": [{"code": "PCS", "name": "ชิ้น"}, {"code": "BOX", "name": "กล่อง"}], "items": new_units.item_marks({"inpdupdata": []})}
        bare = {**FIELDS, "items": [dict(FIELDS["items"][0], unit=""), FIELDS["items"][1]]}
        units, needed = new_units.judge(bare, "purchase", observed=observed, remembered={})
        self.assertEqual([item["label"] for item in needed], ["UM24C"])  # 只问那件货，不为税那一行问
        self.assertEqual(new_units.subjects(FIELDS, "purchase"), new_units.subjects({**FIELDS, "items": FIELDS["items"][:1]}, "purchase"))

    def test_only_the_shared_expense_item_is_made_for_it(self):
        adapter, mappings = Adapter(), {}
        autocreate.provision_products(adapter, [HISTORY], mappings)
        made = {tuple(names): expense for names, expense in adapter.made}
        self.assertEqual(made, {("UM24C",): None, ("ค่าใช้จ่าย",): True})  # 货按品名建；税那一行不建，只确保通用费用物料那一件
        self.assertNotIn(VAT, [name for names, _ in adapter.made for name in names])
        # 没有这种行的货品单不碰费用物料
        adapter = Adapter()
        autocreate.provision_products(adapter, [{**HISTORY, "fields": {**FIELDS, "items": FIELDS["items"][:1]}}], {})
        self.assertEqual([expense for _names, expense in adapter.made], [None])

    def test_the_import_writes_it_on_the_expense_item_and_the_goods_as_they_are(self):
        mappings = {"products": [{"item_name": "UM24C", "erp_code": "P1"}], "_mrerp_expense_item_code": "EXP9"}
        rows = purchase._detail_rows(HISTORY, mappings)
        self.assertEqual([(row["code"], row["amount"]) for row in rows], [("P1", 151.0), ("EXP9", 10.57)])
        self.assertEqual(purchase._detail_rows(HISTORY, {"products": mappings["products"]})[1]["code"], purchase.EXPENSE_ITEM_CODE_DEFAULT)
        self.assertEqual(fmt.mrerp_tax_kind(HISTORY, purchase=True), fmt.OUTSIDE)  # 单据不带 VAT：นอกระบบ，不进进项税报告


if __name__ == "__main__":
    unittest.main()
