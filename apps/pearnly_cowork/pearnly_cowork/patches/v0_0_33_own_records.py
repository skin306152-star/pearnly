"""Cowork「只看自己的记录」（用户 12-15，评估 `docs/work/2026-12-15-cowork-own-records-评估.md` 第 14 节第 5、6 步）。

权限行随 DocType 定义走（功能角色勾 If Owner、「看全部记录」与主账号不带）。站点上有人在原生「角色权限管理」改过这几张表时，生效的是
Custom DocPerm 那一份、定义里的改不进去，这里把同样的几行补到那一份上：功能角色补 If Owner，「看全部记录」补一行。
**不给任何人勾「看全部记录」**（用户 12-15：老员工也只看自己的）。另补识别记录表按所有者的索引。重跑无副作用。
"""
import frappe

from pearnly_cowork.access import menu
from pearnly_cowork.pearnly_cowork.doctype.cowork_ocr_history.cowork_ocr_history import on_doctype_update
from pearnly_core.provisioning import _ensure_role

# 表 → (只看自己的功能角色, 「看全部记录」在这张表上的权限)
TABLES = {
    "Cowork OCR History": (("Cowork Intake", "Cowork OCR History"), ("read", "write")),
    "Cowork Source File": (("Cowork Intake", "Cowork OCR History"), ("read",)),
    "Cowork Bank Reconciliation": (("Cowork Bank Reconciliation",), ("read", "write")),
    "Cowork Income Reconciliation": (("Cowork Income Reconciliation",), ("read", "write")),
    "Cowork VAT Check": (("Cowork VAT Check",), ("read", "write")),
}


def execute():
    _ensure_role(menu.ALL_RECORDS_ROLE)
    for doctype, (roles, granted) in TABLES.items():
        if not frappe.db.exists("Custom DocPerm", {"parent": doctype}):
            continue
        for name in frappe.get_all("Custom DocPerm", filters={"parent": doctype, "role": ["in", roles], "permlevel": 0,  # loop-query: 五张表
                                                              "if_owner": 0}, pluck="name"):
            frappe.db.set_value("Custom DocPerm", name, "if_owner", 1)  # loop-query: 每张表一两行
        if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": menu.ALL_RECORDS_ROLE, "permlevel": 0}):  # loop-query: 五张表
            frappe.get_doc({"doctype": "Custom DocPerm", "parent": doctype, "parenttype": "DocType", "parentfield": "permissions",
                            "role": menu.ALL_RECORDS_ROLE, "permlevel": 0, **{key: 1 for key in granted}}).insert(ignore_permissions=True)
        frappe.clear_cache(doctype=doctype)
    on_doctype_update()
