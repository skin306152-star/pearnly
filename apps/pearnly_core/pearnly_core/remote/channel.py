"""远程控制怎么找到一台电脑、怎么把请求交给它。

电脑有两条机器通道：共用通道（ERP，本模块）与 Cowork 的连接通道。请求走通道上现有的「定向给一台电脑」的按需请求
（`wire.request_contracts.REMOTE_KINDS`），唤醒搭在现有的领单回复里，不另开任何定时查询。

产品的通道不是共用这条时，在 ``hooks.py`` 声明 ``pearnly_remote_channel = "<模块路径>"``，模块提供同名的几个函数：

- ``device_of(device_key)`` → 电脑编号，认不出回空串；
- ``digest_of(device_key)`` → 产品电脑表里认这台电脑用的摘要；``by_digest(摘要)`` → 电脑编号（移除过的不算）；``retired(摘要)`` → 被移除过；
- ``usable(device)`` → 这台此刻真连得上（密钥有效、签发的人还有权限）；用不了的改走 `remote.computers`；
- ``info(devices)`` → ``{电脑: {"label", "online", "last_seen", "version"}}``，已移除的不在里面；
- ``send(device, request_key, params, actor)`` → 请求号，交不出去回空串；
- ``state(request)`` → ``(状态, 失败码)``；``take(request)`` → 结果字节或 None；``drop(request)``。
"""
import importlib

import frappe

from pearnly_core.cc_desktop import contracts, devices, documents, requests
from pearnly_core.remote import rules

HOOK = "pearnly_remote_channel"


def current():
    paths = [value for value in frappe.get_hooks(HOOK) or [] if isinstance(value, str) and value]
    return importlib.import_module(paths[-1]) if paths else importlib.import_module(__name__)


def device_of(device_key) -> str:
    try:
        return devices.by_device_key(device_key)
    except contracts.ChannelError:
        return ""


def digest_of(device_key) -> str:
    try:
        return contracts.device_digest(frappe.local.site, contracts.device_key(device_key))
    except contracts.ChannelError:
        return ""


def _row(digest):
    return frappe.db.get_value(documents.DEVICE, {"device_digest": digest}, ["name", "retired_at"], as_dict=True) if digest else None


def by_digest(digest) -> str:
    row = _row(digest)
    return row.name if row and not row.retired_at else ""


def retired(digest) -> bool:
    row = _row(digest)
    return bool(row and row.retired_at)


def usable(device) -> bool:
    row = frappe.db.get_value(documents.DEVICE, device, ["token_digest", "issued_by", "retired_at"], as_dict=True)
    return bool(row and row.token_digest and not row.retired_at and devices.issuer_valid(row.issued_by))


def info(names) -> dict:
    names = sorted({name for name in names if name})
    if not names:
        return {}
    moment = devices.now()
    rows = frappe.get_all(documents.DEVICE, filters={"name": ["in", names], "retired_at": ["is", "not set"]},
                          fields=["name", "device_label", "last_seen_at", "token_digest", "companion_version"], limit_page_length=len(names))
    return {row.name: {"label": row.device_label or row.name, "last_seen": row.last_seen_at, "version": row.companion_version or "",
                       "online": bool(row.token_digest) and contracts.online(row.last_seen_at, moment)} for row in rows}


def send(device, request_key, params, actor) -> str:
    return requests.create(rules.KIND, request_key, params, actor=actor, target_device=device)["request"]


def state(request) -> tuple:
    found = requests.status(request)
    return (found["status"], found["code"]) if found else ("expired", "")


def take(request):
    found = requests.take(request)
    return found[0] if found else None


def drop(request) -> None:
    requests.drop(request)
