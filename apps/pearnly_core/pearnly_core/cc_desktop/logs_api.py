"""取电脑日志的网页接口（共用机器通道，ERP 等；NLT #9）。Cowork 有同形状的一份（`pearnly_cowork.folder_intake.logs_api`），
CC 网页按产品声明的 ``connect.logs`` 前缀调；权限都在 `logs` 里核（只给管理员）。

  POST /api/method/pearnly_core.cc_desktop.logs_api.start     {device, hours}      → {request, status} 或 {reason}
  GET  /api/method/pearnly_core.cc_desktop.logs_api.status    ?request=            → {request, status, code, …}
  GET  /api/method/pearnly_core.cc_desktop.logs_api.download  ?request=            → zip（记审计）
"""
import frappe

from pearnly_core.cc_desktop import logs
from pearnly_core.transaction import conflicts


@frappe.whitelist(methods=["POST"])
def start(device=None, hours=None, connection=None):
    try:
        result = conflicts.retried(logs.start, device, hours)
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        frappe.throw(frappe._("cc_desktop.busy"))
    frappe.db.commit()
    return result


@frappe.whitelist(methods=["GET"])
def status(request=None):
    return logs.status(request)


@frappe.whitelist(methods=["GET"])
def download(request=None):
    logs.download(request)
