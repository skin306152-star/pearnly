"""ERP 同税号几个对方档：识别后 / LINE 卡片「编辑」打开时那一格（客户、供应商两个方向），12-15 主会话：采购方向逐入口补用例。

这几处嵌在要 Frappe 的大函数里（识别要扣费入口、编辑页要读卡片），这里是**源码断言**、不是行为用例：钉住两个方向的接线不被改丢。
行为由 `express/test_party_identity.py`（销售 `_customer` 不预选、采购网页提交不选供应商被拒）与流程 `erp.*` 覆盖。

- 识别后：销售 `sales/recognition` 与采购 `purchasing/recognition` 都按各自的方向算 ``party_several``（客户 / 供应商）；
  采购识别结果不带预选的供应商（`category_memory.matched_supplier` 只用来填分类，认不出、有歧义都当没有）。
- 页面：销售单、采购单的表单都按 ``party_several`` 把对方栏留空、必填并聚焦（识别后与 LINE 卡片「编辑」打开两处）。
- LINE 卡片「编辑」打开（`integrations/intake.open_for_edit`）：按卡片方向取供应商 / 客户与对应税号算 ``party_several``，已挂档的不算。

    python3 tests/test_erp_party_several_wiring.py
"""
import pathlib
import unittest

APP = pathlib.Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal/pearnly_erp_portal"


def read(path):
    return (APP / path).read_text(encoding="utf-8")


class Recognition(unittest.TestCase):
    def test_both_directions_flag_several_records_of_their_own_party(self):
        self.assertIn('several_by_tax("customer", contracts.buyer_tax(result.get("buyer_tax_id")), company=company)',
                      read("sales/recognition.py"))
        purchase = read("purchasing/recognition.py")
        self.assertIn('party_several=bool(company) and several_by_tax("supplier", result.get("supplier_tax_id"), company=company)',
                      purchase)
        # 采购识别结果里没有预选的供应商：页面供应商栏由人选（几个档时留空必填）
        self.assertNotIn('result["supplier"] =', purchase)
        self.assertNotIn('"supplier": supplier', purchase)

    def test_the_supplier_matched_for_categories_is_never_one_of_several(self):
        memory = read("purchasing/category_memory.py")
        body = memory[memory.index("def matched_supplier("):]
        self.assertIn("只认唯一匹配；认不出、有歧义都当没有", body[:400])


class Pages(unittest.TestCase):
    def test_both_forms_leave_the_party_empty_and_required_after_recognition_and_on_line_edit(self):
        sales, purchase = read("public/desk/sales-form.js"), read("public/desk/purchase-form.js")
        # 拍照时被回收、重载后填回来的（`lost`）已经选好就留着；平常打开照旧留空（12-28）
        self.assertIn("await state.party_choice.require(state.party_several, result.buyer_tax_id);", sales)
        self.assertIn("if (editable && doc.party_several && !(lost && form.get_value(\"customer\"))) await state.party_choice.require(true, doc.buyer_tax_id);", sales)
        self.assertIn("const several = Boolean(result.party_several);", purchase)
        self.assertIn("await state.party_choice.require(several, result.supplier_tax_id);", purchase)
        self.assertIn("if (editable && doc.party_several && !(lost && form.get_value(\"supplier\"))) await state.party_choice.require(true, doc.supplier_tax_id);", purchase)


class LineEdit(unittest.TestCase):
    def test_line_card_edit_flags_several_records_by_the_cards_direction(self):
        intake = read("integrations/intake.py")
        self.assertIn('party, tax = (("supplier", form.get("supplier_tax_id")) if doc.direction == "purchase"\n'
                      '                  else ("customer", form.get("buyer_tax_id")))', intake)
        self.assertIn('several = not form.get(party) and several_by_tax(party, tax, company=doc.company)', intake)
        # 卡片上已经选过是哪个档：照填，不再当「还没选」（12-22；行为见流程 erp.line.sales-several）
        self.assertIn('form[party], several = answered, False', intake)
        self.assertIn('form["party_several"] = several', intake)


if __name__ == "__main__":
    unittest.main()
