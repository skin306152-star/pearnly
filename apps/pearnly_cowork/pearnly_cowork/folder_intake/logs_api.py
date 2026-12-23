"""取电脑日志的网页接口（Cowork 的连接通道；NLT #9）。形状同共用机器通道那份（`pearnly_core.cc_desktop.logs_api`），
CC 网页按产品声明的 ``connect.logs`` 前缀调。权限、文件名、审计、下载响应用共用层 `pearnly_core.cc_desktop.logs` 同一份。

  POST /api/method/pearnly_cowork.folder_intake.logs_api.start     {device, connection, hours} → {request, status} 或 {reason}
  GET  /api/method/pearnly_cowork.folder_intake.logs_api.status    ?request=
  GET  /api/method/pearnly_cowork.folder_intake.logs_api.download  ?request=                   → zip（记审计）

哪台电脑、在不在线、版本都按本站启用的连接上的电脑（`folder_intake.rules.site_computers`）判，列表里没有的一律按无权拒。
"""
import frappe
from frappe import _

from pearnly_core.cc_desktop import logs
from pearnly_core.cc_desktop.wire import request_contracts as contracts
from pearnly_cowork.companion import request_service

KIND = logs.KIND


def computers() -> list:
    """管理员能取日志的电脑：核过管理员就列本站启用的连接上的全部电脑（同 ERP）；我们自己的脚本也用它。"""
    from pearnly_cowork.folder_intake import rules

    if not frappe.db.get_value("User", logs.require_admin(), "enabled"):
        frappe.throw(_("Not Permitted"), frappe.PermissionError)  # 停用的账号照旧拒（原来借「连接」的列表时那边核）
    return rules.site_computers()


def _computer(device, connection):
    """列表里的那台电脑；没给连接时（我们自己的脚本）按电脑找，只连着一条连接才认。"""
    rows = [row for row in computers() if row.get("id") == device and (not connection or row.get("connection") == connection)]
    if len(rows) != 1:
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return rows[0]


@frappe.whitelist(methods=["POST"])
def start(device=None, hours=None, connection=None):
    user = logs.require_admin()
    try:
        params = contracts.log_params(hours)
    except contracts.ContractError:
        frappe.throw(_("companion.on_demand_invalid"))
    row = _computer(device, connection)
    connection = row["connection"]
    if not contracts.supports(row.get("version"), contracts.minimum(KIND)):
        return {"reason": "update_needed"}
    if not row.get("online"):
        return {"reason": "offline"}
    key = logs.request_key(user, connection, device, params["hours"])
    found = request_service.find(KIND, connection, key)
    if found and found["status"] in ("requested", "leased"):
        return found
    if found:
        request_service.drop(found["request"])  # 上一份做完了：换一份新的
    result = request_service.create(KIND, connection, params, key, target_device=device)
    frappe.db.commit()
    return result


def _own(name):
    user = logs.require_admin()
    view = request_service.status(name)  # 只认本人发起的（`request_service._own`）
    if view.get("kind") != KIND:
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return user, view


@frappe.whitelist(methods=["GET"])
def status(request=None):
    return _own(request)[1]


def taken(request):
    """发起人取走读好的那份：``(字节, 文件名)``，记审计并提交（GET 里也留下）。下载不删，7 天内可再下。"""
    user, _view = _own(request)
    content, _meta = request_service.result(request)
    device = frappe.db.get_value(request_service.REQUEST, request, "target_device") or ""
    label = next((row.get("device") for row in computers() if row.get("id") == device), "") or device  # 电脑名同「连接」列表
    logs.audit(user, label, device, request)
    frappe.db.commit()  # 审计在 GET 里也要留下（Frappe GET 不自动提交）
    return content, logs.filename(label)


def sweep():
    """（每天）取来的日志 7 天后连同文件删掉，不靠下一次有人在同一条连接上建请求。"""
    request_service.sweep_kind(KIND)
    frappe.db.commit()


@frappe.whitelist(methods=["GET"])
def download(request=None):
    logs.serve(*taken(request))
