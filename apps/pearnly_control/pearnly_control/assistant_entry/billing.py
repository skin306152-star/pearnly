"""计费服务给智能体入口站点的内部查询接口（ADR-019）。

只在计费站点上可用，走 compose 内网，用专用令牌（由计费服务根密钥派生，见 `contracts.entry_token`）：
与产品站点的计费令牌、管理令牌都分开，拿到它也只能做这几种只读查询。
"""
import secrets

import frappe
from frappe import _

from pearnly_control.assistant_entry import contracts, registry, routes

HEADER = "X-Pearnly-Assistant-Entry"


def _authorize():
    if not frappe.conf.get("pearnly_billing_only"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    from pearnly_control import billing_api

    root = billing_api.service_token(create=False)
    actual = frappe.get_request_header(HEADER) or ""
    if not root or not actual or not secrets.compare_digest(contracts.entry_token(root), actual):
        frappe.throw(_("Invalid service token"), frappe.AuthenticationError)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def resolve(action: str, payload=None):
    _authorize()
    payload = frappe.parse_json(payload) or {}
    try:
        if action == "issuers":
            return {"pools": registry.pools_for(payload.get("login"), payload.get("site") or "")}
        if action == "sites":
            subject = str(payload.get("subject") or "").strip()
            if not subject:
                raise contracts.ContractError("missing subject")
            return {"sites": registry.sites_for(payload.get("issuer"), subject, str(payload.get("username") or "")),
                    "others": registry.other_products(payload.get("issuer"), payload.get("login"))}
        if action == "route":
            # 引擎回调转发（`assistant_entry.webhook`）：这段远端会话属于哪个站点
            return {"site": routes.site_for(payload.get("session"))}
    except contracts.ContractError:
        pass
    frappe.throw(_("Not permitted"), frappe.PermissionError)
