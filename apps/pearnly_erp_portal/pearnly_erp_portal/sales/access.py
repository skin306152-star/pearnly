"""Record ownership also applies to native forms, files and PDF downloads."""
import frappe
from frappe import _

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.masters import company as companies

DOCTYPE = "ERP Sales Document"


def get_document(name, *, write=False, lock=False):
    if lock:
        # 先加锁、再做任何普通读（11-28 B ③，同采购 `purchasing.access.get_document`）
        frappe.db.sql(f"select name from `tab{DOCTYPE}` where name=%s for update", (name,))
    guard.require("sales.write" if write else "sales.read")
    doc = frappe.get_doc(DOCTYPE, name)
    if document_permission(doc, "write" if write else "read", frappe.session.user) is False:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc.check_permission("write" if write else "read")
    return doc


def document_permission(doc, ptype="read", user=None, **kwargs):
    user = user or frappe.session.user
    if not guard.has("sales.read" if ptype in ("read", "print", "export", "select") else "sales.write", user):
        return False
    if doc.get("company") and doc.company not in companies.allowed_companies(user):
        return False
    if guard.own_only(DOCTYPE, user) and doc.owner != user:
        return False
    return True


def query_conditions(user=None):
    user = user or frappe.session.user
    # 「看全部记录」那一行原生读权限只放宽看谁的，不替代功能：列表不走 `document_permission`，没有功能在这里挡（12-24）
    if not guard.has("sales.read", user):
        return "1=0"
    conditions = ["`tabERP Sales Document`.`company` = " + frappe.db.escape(companies.active_company(user))]
    if guard.own_only(DOCTYPE, user):
        conditions.append("`tabERP Sales Document`.`owner` = " + frappe.db.escape(user))
    return " and ".join(conditions)
