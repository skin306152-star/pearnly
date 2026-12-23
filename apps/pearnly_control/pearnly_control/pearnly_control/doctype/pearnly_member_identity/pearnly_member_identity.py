import frappe
from frappe import _
from frappe.model.document import Document

from pearnly_control.account.member_service import _CAPABILITY


class PearnlyMemberIdentity(Document):
    def validate(self):
        if self.flags.member_identity_capability is not _CAPABILITY or not self.is_new():
            frappe.throw(_("Not permitted"), frappe.PermissionError)

    def on_trash(self):
        frappe.throw(_("Not permitted"), frappe.PermissionError)


def on_doctype_update():
    """用户名、邮箱在一个账号池（realm）内唯一，不是全平台唯一：不同产品的池里可以有同名的人（用户 2026-12-23）。
    与身份服务同一条规则（同一个池里用户名、邮箱各自唯一，不分大小写）。`subject` 是身份服务全库唯一的编号，仍是全表唯一。"""
    frappe.db.add_unique("Pearnly Member Identity", ["realm", "username"])
    frappe.db.add_unique("Pearnly Member Identity", ["realm", "email"])
