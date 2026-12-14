"""供应商名录。停用而不是删除；历史单据继续指向它。"""

import frappe
from frappe import _

from pearnly_core.desk import list_filters
from pearnly_erp_portal.access import guard, listing
from pearnly_erp_portal.masters import tax_ids

DOCTYPE = "ERP Supplier"

NAME_REQUIRED = "A supplier needs a name"
NOT_FOUND = "Supplier not found"
INVALID = "Invalid value"

FIELDS = ("name", "supplier_name", "tax_id", "branch_type", "branch_no",
          "address", "phone", "note", "is_active", "express_code")


def _clean(value, limit=300):
    if value in (None, ""):
        return None
    value = str(value).strip()
    if not value:
        return None
    if len(value) > limit:
        frappe.throw(_(INVALID))
    return value


def create_supplier(*, supplier_name, tax_id=None, branch_type="head", branch_no=None,
                    address=None, phone=None, note=None):
    # 只建：「供应商」菜单与录采购的人都能建（采购单里就地新建，12-10 走查 O2）；改 / 停用仍要 suppliers.write
    guard.require("suppliers.create")
    supplier_name = _clean(supplier_name)
    if not supplier_name:
        frappe.throw(_(NAME_REQUIRED))
    branch_type = "branch" if branch_type == "branch" else "head"
    tax_ids.require_valid(_clean(tax_id, 30), format_message="supplier.lookup.invalid_format")
    doc = frappe.get_doc({
        "doctype": DOCTYPE,
        "supplier_name": supplier_name,
        "tax_id": _clean(tax_id, 30),
        "branch_type": branch_type,
        "branch_no": _clean(branch_no, 20) if branch_type == "branch" else None,
        "address": _clean(address, 2000),
        "phone": _clean(phone, 50),
        "note": note,
        "is_active": 1,
    })
    doc.insert()
    frappe.db.commit()
    return {"name": doc.name}


# 列表按页取（接了 Express 的公司供应商成千上万，一次取全拖慢页面，10-25 testerp 1.76 万）。
# 搜索框认的字段同全部供应商搜索框（`masters.search_rules`，S3 12-14：原来少记录号、分店，电话不认去横线、不拆多词）
SORT_FIELDS = {field: field for field in ("supplier_name", "tax_id", "branch_type", "phone", "address", "is_active")}


def _filters(q, include_inactive):
    from pearnly_erp_portal.masters import link_search  # 用时才导入：模块要在没有完整 Frappe 的离线测试里也能导入

    return ([] if include_inactive else [["is_active", "=", 1]]), link_search.or_filters(DOCTYPE, str(q or "").strip()[:140])


def list_suppliers(*, q=None, include_inactive=False, limit=50, start=0, sort_by=None, sort_order=None) -> list[dict]:
    guard.require("suppliers.read")
    filters, or_filters = _filters(q, include_inactive)
    return frappe.get_list(
        DOCTYPE, filters=filters, or_filters=or_filters, fields=list(FIELDS),
        order_by=listing.order_by(sort_by, sort_order, SORT_FIELDS, "supplier_name asc"),
        limit_start=int(start or 0), limit_page_length=int(limit),
    )


def count_suppliers(*, q=None, include_inactive=False) -> int:
    """列表总数（页脚与「加载更多」用）：跟着权限走，同商品列表的计数。"""
    guard.require("suppliers.read")
    filters, or_filters = _filters(q, include_inactive)
    return list_filters.count(DOCTYPE, filters, or_filters)


def update_supplier(name, **changes):
    guard.require("suppliers.write")
    if not name or not frappe.db.exists(DOCTYPE, name):
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    from pearnly_erp_portal.masters import access as master_access

    doc = master_access.require_master(frappe.get_doc(DOCTYPE, name))
    if "supplier_name" in changes:
        cleaned = _clean(changes["supplier_name"])
        if not cleaned:
            frappe.throw(_(NAME_REQUIRED))
        doc.supplier_name = cleaned
    for field, limit in (("tax_id", 30), ("branch_no", 20), ("address", 2000), ("phone", 50)):
        if field in changes:
            if field == "tax_id":
                tax_ids.require_valid(_clean(changes[field], limit), previous=doc.tax_id,
                                      format_message="supplier.lookup.invalid_format")
            doc.set(field, _clean(changes[field], limit))
    if "branch_type" in changes:
        doc.branch_type = "branch" if changes["branch_type"] == "branch" else "head"
    if "is_active" in changes:
        doc.is_active = 1 if changes["is_active"] in (True, 1, "1", "true") else 0
    if "note" in changes:
        doc.note = changes["note"]
    doc.save()
    frappe.db.commit()
    return {"name": doc.name}


def set_supplier_active(name, active):
    return update_supplier(name, is_active=active)
