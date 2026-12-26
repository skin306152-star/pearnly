"""补丁 v0_0_37（D-119 换键）在真库上：账套记住的选择、公司规则、分类记忆。整段在一个事务里，跑完回滚。"""
import unittest

import frappe

from pearnly_core.express_rules.push import choices as rules
from pearnly_cowork.companies import rules as company_rules
from pearnly_cowork.contracts import recognized_names
from pearnly_cowork.history import categories, names
from pearnly_cowork.patches import v0_0_37_item_symbol_keys as patch
from pearnly_cowork.push import choices

CONN, BOOK, TAX = "D119-CONN", "d119-book", "0105536080112"
HEAD = f"purchase|{TAX}|"


def put(doctype, name, **values):
    row = {"name": name, "owner": "Administrator", "modified_by": "Administrator", "creation": "2026-12-01", "modified": "2026-12-01", **values}
    frappe.db.sql("INSERT INTO `tab{}` ({}) VALUES ({})".format(doctype, ", ".join(f"`{key}`" for key in row), ", ".join(["%s"] * len(row))),
                  tuple(row.values()))


def choice(kind, subject, value, label="", at="2026-12-01 00:00:00"):
    name = choices._key(CONN, BOOK, kind, subject)
    put(choices.DOCTYPE, name, input_key=name, connection=CONN, account_set=BOOK, kind=kind, subject=subject, value=value, label=label, chosen_at=at)


class ItemSymbolKeys(unittest.TestCase):
    def setUp(self):
        frappe.db.rollback()
        frappe.db.delete("Patch Log", {"patch": patch.PATCH})
        self.addCleanup(frappe.db.rollback)

    def saved(self):
        return {(row.kind, row.subject): row.value for row in frappe.db.sql(
            f"SELECT name, input_key, kind, subject, value FROM `tab{choices.DOCTYPE}` WHERE connection=%s", CONN, as_dict=True)
            if row.name == row.input_key == choices._key(CONN, BOOK, row.kind, row.subject)}

    def test_answers_and_company_rules(self):
        choice("item", HEAD + "ท่อ12", "P-HALF", "ท่อ 1/2")
        choice("item", HEAD + "ท่อ34", "P?")
        choice("location", HEAD + "สาย15", "02", "สาย 1.5")
        choice("location", HEAD + "สาย1.5", "01", "สาย 1.5", "2026-11-01 00:00:00")   # 新键上的更早：换成晚的
        choice("payment", HEAD[:-1], "cash", "ร้าน 1/2")
        want = {("item", HEAD + "ท่อ1/2"): "P-HALF", ("location", HEAD + "สาย1.5"): "02", ("payment", HEAD[:-1]): "cash"}
        old = company_rules.rule_key("D119-CO", "item", HEAD + "ท่อ12", "00001")
        put(company_rules.CHOICE, old, input_key=old, company="D119-CO", kind="item", subject=HEAD + "ท่อ12", subject_label="ท่อ 1/2", branch="00001",
            value="P-HALF", set_at="2026-12-01")
        patch.execute()
        self.assertEqual(self.saved(), want)
        self.assertEqual(choices.remembered(CONN, BOOK)["item"], {rules.item_subject("purchase", TAX, "", "ท่อ 1/2"): "P-HALF"})
        new = company_rules.rule_key("D119-CO", "item", HEAD + "ท่อ1/2", "00001")
        self.assertEqual(frappe.db.sql(f"SELECT name, input_key, subject FROM `tab{company_rules.CHOICE}` WHERE company='D119-CO'"),
                         ((new, new, HEAD + "ท่อ1/2"),))
        frappe.get_doc({"doctype": "Patch Log", "patch": patch.PATCH}).insert(ignore_permissions=True)
        choice("item", HEAD + "ท่อ12", "P12")
        patch.execute()
        self.assertEqual(self.saved(), {**want, ("item", HEAD + "ท่อ12"): "P12"})

    def test_a_newer_row_without_a_time_is_no_duplicate_key(self):
        choice("item", HEAD + "ท่อ12", "NEW", "ท่อ 1/2")
        choice("item", HEAD + "ท่อ1/2", "OLD", "ท่อ 1/2", None)
        patch.execute()
        self.assertEqual(self.saved(), {("item", HEAD + "ท่อ1/2"): "NEW"})

    def test_a_skipped_run_still_drops_what_cannot_be_told(self):
        frappe.get_doc({"doctype": "Patch Log", "patch": patch.PATCH, "skipped": 1}).insert(ignore_permissions=True)
        choice("item", HEAD + "ท่อ12", "P?")
        patch.execute()
        self.assertEqual(self.saved(), {})

    def test_item_name_memory(self):
        key = names._key("D119-WS", "item", TAX, "50.00", "ท่อ12")
        put(names.MEMORY, key, record_key=key, workspace="D119-WS", kind="item", tax_id=TAX, price="50.00", value="ท่อ 1/2")
        patch.execute()
        new = names._key("D119-WS", "item", TAX, "50.00", recognized_names.item_key("ท่อ 1 / 2"))  # 换个写法再补：还是这一行
        self.assertEqual(frappe.db.sql(f"SELECT name, record_key, value FROM `tab{names.MEMORY}` WHERE workspace='D119-WS'"),
                         ((new, new, "ท่อ 1/2"),))

    def test_category_memory(self):
        for item, category in (("ท่อ 1/2", "A"), ("", "B")):
            key = categories._key("D119-WS", "", "ร้าน 1/2", "item", "ท่อ12") if item else categories._key("D119-WS", "", "ร้าน 1/2")
            put(categories.MEMORY, key, record_key=key, workspace="D119-WS", client="", seller_name="ร้าน 1/2", item_name=item, category=category)
        patch.execute()
        self.assertEqual(categories._memory("D119-WS", "", "ร้าน 1/2", "ท่อ 1/2"), "A")
        self.assertEqual(categories._memory("D119-WS", "", "ร้าน 1/2", "ท่อ 12"), "B")  # 没记过这件：退回同一卖方


if __name__ == "__main__":
    unittest.main()
