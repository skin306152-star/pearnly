"""收单记录（``ERP LINE Intake``：LINE、CC 与网页识别还没建成单据的票）的原生读权限（hooks）。

服务层都按本人取、写都 ``ignore_permissions``；这里只管原生接口：谁能看这个方向的单，就按那张单据同一口径看收单记录——只看自己的
（用户 12-15）看自己交的（``sent_by``），看全部的看全部。
"""
import frappe

from pearnly_erp_portal.access import guard

DOCTYPE = "ERP LINE Intake"
KINDS = {"purchase": ("purchase.read", "Purchase Document"), "sales": ("sales.read", "ERP Sales Document")}


def record_permission(doc, ptype="read", user=None, **kwargs):
    user = user or frappe.session.user
    if user == "Administrator":
        return True
    capability, doctype = KINDS.get(doc.get("direction")) or KINDS["purchase"]
    return bool(guard.has(capability, user) and (doc.get("sent_by") == user or not guard.own_only(doctype, user)))


def record_query(user=None):
    user = user or frappe.session.user
    if user == "Administrator":
        return ""
    table, me, parts = f"`tab{DOCTYPE}`", frappe.db.escape(user), []
    for direction, (capability, doctype) in KINDS.items():
        if guard.has(capability, user):
            own = f" and {table}.sent_by = {me}" if guard.own_only(doctype, user) else ""
            parts.append(f"({table}.direction = {frappe.db.escape(direction)}{own})")
    return f"({' or '.join(parts)})" if parts else "1=0"
