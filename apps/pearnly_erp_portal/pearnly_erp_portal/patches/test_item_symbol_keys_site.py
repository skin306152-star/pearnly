"""补丁 v1_40（D-119 换键）在真库上：换键、撞键、没有原名、别的键不动、重跑不变。整段在一个事务里，跑完回滚。"""
import unittest

import frappe

from pearnly_core.express_rules.push import choices as rules
from pearnly_erp_portal.express import choices
from pearnly_erp_portal.patches import v1_40_item_symbol_keys as patch
from pearnly_erp_portal.products import line_memory
from pearnly_erp_portal.purchasing import category_memory

CO, TAX = "D119 TEST CO", "0105536080112"
HEAD = f"purchase|{TAX}|"


def put(doctype, name, modified="2026-12-01 00:00:00", **values):
    row = {"name": name, "owner": "Administrator", "modified_by": "Administrator", "creation": modified, "modified": modified, **values}
    frappe.db.sql("INSERT INTO `tab{}` ({}) VALUES ({})".format(doctype, ", ".join(f"`{key}`" for key in row), ", ".join(["%s"] * len(row))),
                  tuple(row.values()))


def choice(kind, subject, value, label="", modified="2026-12-01 00:00:00"):
    put(choices.CHOICE, choices._name(CO, kind, subject), modified, company=CO, kind=kind, subject=subject, value=value, label=label)


class ItemSymbolKeys(unittest.TestCase):
    def setUp(self):
        frappe.db.rollback()
        frappe.db.delete("Patch Log", {"patch": patch.PATCH})
        self.addCleanup(frappe.db.rollback)

    def saved(self):
        return {(row.kind, row.subject): row.value for row in frappe.get_all(
            choices.CHOICE, filters={"company": CO}, fields=["kind", "subject", "value"], limit_page_length=0)}

    def test_answers_move_to_the_new_key(self):
        choice("item", HEAD + "ท่อ12นิ้ว", "P-HALF", "ท่อ 1/2 นิ้ว")
        choice("item", HEAD + "ท่อ34นิ้ว", "P34", "ท่อ 34 นิ้ว")
        choice("negallow", HEAD + "ท่อ12นิ้ว", "Y", "ท่อ 1/2 นิ้ว")
        choice("location", HEAD + "สาย15sq", "OLD", "สาย 1.5 sq")                                  # 新键上已有更晚的：留新的
        choice("location", HEAD + "สาย1.5sq", "NEW", "สาย 1.5 sq", "2026-12-20 00:00:00")
        choice("unit", HEAD + "กล่อง12", "01")                                                      # 没存原名：删
        choice("account", HEAD + "ค่าขนส่ง20", "53-01", "ร้านเหล็ก")                              # 记下的是对方名：删
        choice("account", HEAD[:-1], "53-02", "ร้าน 1/2")
        choice("party", HEAD + "00000|ร้าน12", "S12", "ร้าน 1/2")
        choice("item", "stock|PRD-0012", "P12", "ท่อ 1/2")
        want = {("item", HEAD + "ท่อ1/2นิ้ว"): "P-HALF", ("item", HEAD + "ท่อ34นิ้ว"): "P34", ("negallow", HEAD + "ท่อ1/2นิ้ว"): "Y",
                ("location", HEAD + "สาย1.5sq"): "NEW", ("account", HEAD[:-1]): "53-02", ("party", HEAD + "00000|ร้าน12"): "S12",
                ("item", "stock|PRD-0012"): "P12"}
        patch.execute()
        self.assertEqual(self.saved(), want)
        self.assertEqual(choices.chosen(CO, "item", rules.item_subject("purchase", TAX, "", "ท่อ 1 / 2 นิ้ว"), ""), "P-HALF")
        self.assertEqual(choices.chosen(CO, "item", rules.item_subject("purchase", TAX, "", "ท่อ 12 นิ้ว"), ""), "")
        # 上线后新记的（没有原名）、再跑一遍：不删、不动
        choice("item", HEAD + "ท่อ12นิ้ว", "P12")
        frappe.get_doc({"doctype": "Patch Log", "patch": patch.PATCH}).insert(ignore_permissions=True)
        patch.execute()
        self.assertEqual(self.saved(), {**want, ("item", HEAD + "ท่อ12นิ้ว"): "P12"})

    def test_line_and_category_memory(self):
        old = HEAD + "ท่อ12นิ้ว"
        put(line_memory.MEMORY, line_memory.memory_name(CO, old), company=CO, direction="purchase", subject=old, item_key="ท่อ12นิ้ว",
            item_name="ท่อ 1/2 นิ้ว", item_type="service")
        put(category_memory.MEMORY, category_memory.memory_name("D119-S", "ท่อ12นิ้ว"), supplier="D119-S", item_key="ท่อ12นิ้ว", item_name="ท่อ 1/2 นิ้ว")
        patch.execute()
        self.assertEqual(line_memory.remembered(CO, "purchase", TAX, "", "ท่อ 1/2 นิ้ว"), {"product": None, "item_type": "service"})
        self.assertIsNone(line_memory.remembered(CO, "purchase", TAX, "", "ท่อ 12 นิ้ว"))
        self.assertIsNotNone(line_memory.agreed(CO, "purchase", "ท่อ 1/2 นิ้ว"))
        self.assertIsNone(line_memory.agreed(CO, "purchase", "ท่อ 12 นิ้ว"))
        self.assertTrue(frappe.db.exists(category_memory.MEMORY, category_memory.memory_name("D119-S", category_memory.item_key("ท่อ 1/2 นิ้ว"))))
        self.assertFalse(frappe.db.exists(category_memory.MEMORY, category_memory.memory_name("D119-S", "ท่อ12นิ้ว")))


if __name__ == "__main__":
    unittest.main()
