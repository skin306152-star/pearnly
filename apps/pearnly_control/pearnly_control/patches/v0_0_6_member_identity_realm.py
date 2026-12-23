"""员工登记补上账号池：用户名 / 邮箱改成「同一个池内唯一」（2026-12-24），没记池的行唯一约束管不到。

没记池的是 2026-10-18 之前建的，当时按产品默认的池建号（`member_service._pool_of`）。没配账号池的环境（本机样板）跳过。
原来是全表唯一，补上池之后不会有重复。"""
import frappe

from pearnly_control.account.member_provider import MemberError, MemberProvider

IDENTITY = "Pearnly Member Identity"


def execute():
    for product in ("erp", "cowork"):
        filters = {"product": product, "realm": ("is", "not set")}
        if not frappe.db.exists(IDENTITY, filters):
            continue
        try:
            realm = MemberProvider(product).realm
        except MemberError:
            continue
        frappe.db.set_value(IDENTITY, filters, "realm", realm, update_modified=False)
