"""取一台电脑的 CC 桌面版日志（多产品共用，NLT #9，12-03）：管理员在 CC 网页「设置 → 连接」的电脑那一行「···」→「取日志」，
请那台电脑把最近几小时的日志打包交回（按需请求 ``companion_logs``，`wire.request_contracts`），交回后下载。

- 谁能用：本站管理员（``ADMIN_ROLES``）——发起、看状态、下载都在服务端核，前端只是按声明出菜单；
- 存哪：同其他按需请求，站点私有目录（`store`），``KEEP_SECONDS``（7 天）后随下一次建请求删；同一人对同一台电脑同一时段
  再点一次就换掉上一份；
- 下载记一条原生审计（Activity Log：谁、什么时候、哪台电脑）；
- 内容：密钥类在电脑上抹掉，账套路径、公司名照留（主会话 12-03 定：看得到的只有这个租户的管理员和我们）。

两条通道各有一份发起 / 状态 / 结果（ERP 走本模块下半截的共用机器通道；Cowork 走 `pearnly_cowork.folder_intake.logs_api`），
权限、文件名、审计、下载响应都用这里同一份。
"""
import hashlib
from datetime import timedelta
import re

import frappe
from frappe import _

from pearnly_core.cc_desktop import contracts as desktop_contracts
from pearnly_core.cc_desktop import devices, documents, requests
from pearnly_core.cc_desktop.wire import request_contracts as contracts

KIND = "companion_logs"
ADMIN_ROLES = ("System Manager", "ERP Admin", "Cowork Admin")
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


# ── 两条通道共用 ─────────────────────────────────────────────────────────────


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


def request_key(*parts) -> str:
    """同一人、同一台电脑、同一时段一个请求号：再点一次换掉上一份（不堆一堆）。"""
    return "logs:" + hashlib.sha256(repr(parts).encode("utf-8")).hexdigest()[:40]


def filename(label, moment) -> str:
    safe = _UNSAFE.sub("-", str(label or "computer")).strip("-")[:60] or "computer"
    return f"cc-logs-{safe}-{moment:%Y%m%d-%H%M}.zip"


def audit(user, label, device, request) -> None:
    """原生审计：谁、什么时候（Activity Log 自带时间）、取了哪台电脑的日志。"""
    frappe.get_doc({"doctype": "Activity Log", "subject": f"CC logs downloaded: {label} ({device})",
                    "status": "Success", "user": user, "full_name": user,
                    "content": f"request={request}"}).insert(ignore_permissions=True)


def serve(content: bytes, name: str) -> None:
    frappe.local.response.filename = name
    frappe.local.response.filecontent = content
    frappe.local.response.type = "download"


# ── 共用机器通道（ERP 等接 ADR-025 通道的产品） ─────────────────────────────────


def _device(name):
    row = frappe.db.get_value(documents.DEVICE, name, ["name", "device_label", "companion_version", "last_seen_at",
                                                       "retired_at"], as_dict=True) if isinstance(name, str) and name else None
    if not row or row.retired_at:
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return row


def start(device, hours) -> dict:
    """请 ``device`` 交最近 ``hours`` 小时的日志。电脑没开 / 版本太旧回 ``{reason}``（不建请求）；否则回 ``{request, status}``。"""
    user = require_admin()
    try:
        params = contracts.log_params(hours)
    except contracts.ContractError:
        frappe.throw(_("cc_desktop.request_invalid"))
    row = _device(device)
    if not contracts.supports(row.companion_version, contracts.minimum(KIND)):
        return {"reason": "update_needed"}
    if not desktop_contracts.online(row.last_seen_at, devices.now()):
        return {"reason": "offline"}
    key = request_key(user, row.name, params["hours"])
    found = requests.find(KIND, key)
    if found and found["status"] in ("requested", "leased"):
        return found
    return requests.create(KIND, key, params, actor=user, target_device=row.name)


def _own(name):
    user = require_admin()
    row = requests.record(name) if isinstance(name, str) else None
    if not row or row.kind != KIND or row.actor != user:
        frappe.throw(_("Not Permitted"), frappe.PermissionError)
    return user, row


def status(name) -> dict:
    _user, row = _own(name)
    return requests.status(row.name)


def taken(name):
    """发起人取走读好的那份：``(字节, 文件名)``，记审计并提交（GET 里也留下）。下载不删，7 天内可再下。"""
    user, row = _own(name)
    content, _meta = requests.result(name)
    if content is None:
        frappe.throw(_("cc_desktop.request_invalid"))
    label = frappe.db.get_value(documents.DEVICE, row.target_device, "device_label") or row.target_device
    audit(user, label, row.target_device, name)
    frappe.db.commit()  # 审计在 GET 里也要留下（Frappe GET 不自动提交）
    return content, filename(label, devices.now())  # 文件名里的时间用 UTC，同表里


def download(name) -> None:
    content, name_on_disk = taken(name)
    serve(content, name_on_disk)


def sweep():
    """（每天）共用机器通道上取来的日志 7 天后连同文件删掉，不靠下一次有人建请求时顺手删。"""
    edge = devices.now() - timedelta(seconds=contracts.KEEP_SECONDS)
    for name in frappe.get_all(documents.REQUEST, filters={"kind": KIND, "requested_at": ["<", edge]}, pluck="name",
                               limit=500):
        requests.drop(name)
    frappe.db.commit()


def computers() -> list:
    """我们自己用（`scripts/production/cc-logs.py`）：本站没移除的电脑，``[{id, device, version, online}]``。"""
    require_admin()
    moment = devices.now()
    rows = frappe.get_all(documents.DEVICE, filters={"retired_at": ["is", "not set"]},
                          fields=["name", "device_label", "companion_version", "last_seen_at"], limit_page_length=500)
    return [{"id": row.name, "device": row.device_label or row.name, "version": row.companion_version or "",
             "online": bool(desktop_contracts.online(row.last_seen_at, moment))} for row in rows]
