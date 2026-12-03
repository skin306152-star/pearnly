"""取电脑日志只给管理员（NLT #9）：判据单独一份、只依赖 frappe，产品声明菜单（`connect.logs`）与两条通道领请求时都用它，
不用为判一个角色把整条机器通道导进来（`logs` 依赖通道的表与存放）。"""
import frappe
from frappe import _

ADMIN_ROLES = ("System Manager", "ERP Admin", "Cowork Admin")


def is_admin(user=None) -> bool:
    user = user or frappe.session.user
    if not user or user == "Guest":
        return False
    return bool(set(ADMIN_ROLES) & set(frappe.get_roles(user)))


def require_admin() -> str:
    user = frappe.session.user
    if not is_admin(user):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return user
