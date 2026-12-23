"""智能体入口站点的接口（ADR-019）。都是访客接口：入口页本来就在登录之前；只做解析、限流后交给 `entry`。"""
import frappe
from frappe.rate_limiter import rate_limit

from pearnly_control.assistant_entry import contracts, entry


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=30, seconds=60)
def start(login, site="", product=""):
    try:
        return entry.start(login, site, str(product or ""))
    except contracts.ContractError:
        frappe.throw(frappe._("Enter your username or email."))


@frappe.whitelist(allow_guest=True, methods=["GET"])
# 一次登录最多回来三次（静默确认、结束旧登录后再确认、密码页通过），同一办公室出口的人共用这个额度
@rate_limit(limit=180, seconds=60)
def callback(code=None, state=None, error=None, iss=None, **_ignored):
    entry.callback(code=code, state=state, error=error, iss=iss)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def choose(pick, site):
    try:
        entry.choose(pick, site)
    except contracts.ContractError:
        frappe.throw(frappe._("Not permitted"), frappe.PermissionError)
