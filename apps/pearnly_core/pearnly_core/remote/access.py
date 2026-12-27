"""远程控制开没开、谁此刻还能连（页面声明、两条机器通道领取请求时都问这一处）。只依赖 frappe 与本域的纯约定。"""
import json
import urllib.request

import frappe

from pearnly_core.remote import documents, rules


API = "pearnly_core.remote.api."
OPEN_KEY = "pearnly_remote_relay_open"


def relay() -> dict:
    """中转的地址与令牌（站点配置，全平台一份，开通时写）。"""
    return {"url": str(frappe.conf.get("pearnly_remote_relay_url") or ""), "token": str(frappe.conf.get("pearnly_remote_relay_token") or "")}


def _usage(url) -> dict:
    asked = urllib.request.Request(url, headers={"Authorization": "Bearer " + relay()["token"]})
    with urllib.request.urlopen(asked, timeout=2) as answer:
        return json.loads(answer.read())


def relay_open() -> bool:
    """中转这个月还有没有额度（`infrastructure/remote-relay/meter.py`）。只在有人连接、连着报到时问，结果留 5 分钟；
    问不到当还有：真到了硬上限，中转自己会停。"""
    url = str(frappe.conf.get("pearnly_remote_relay_usage_url") or "")
    if not url:
        return True
    kept = frappe.cache.get_value(OPEN_KEY)
    if kept is None:
        try:
            kept = int(_usage(url).get("open") is not False)
        except (OSError, ValueError, AttributeError):
            frappe.logger("remote").warning("relay usage not read")  # 不用 log_error：它会把带令牌的局部变量写进错误日志
            kept = 1
        frappe.cache.set_value(OPEN_KEY, kept, expires_in_sec=300)
    return bool(int(kept))


def declared() -> dict:
    """产品给对话页的 `connect` 声明里带上它：中转配好了才有「远程控制」入口，没有承接的入口不开放。"""
    return {"remote": API} if relay()["url"] and enabled(frappe.session.user) else {}


def enabled(user) -> bool:
    """账号没停用，并且产品此刻还许他把电脑连上来（收回了录入权限的人，手机也连不上）。"""
    from pearnly_core.remote import channel

    return (bool(user) and user not in ("Guest", "Administrator") and bool(frappe.db.get_value("User", user, "enabled"))
            and channel.current().allowed(user))


def ready(actor, device, params, now) -> bool:
    """``open``：这次连接还在等、绑定还在、人没停用；``close`` 一律交（关掉总是可以）。"""
    if not isinstance(params, dict):
        return False
    if params.get("action") == rules.CLOSE:
        return True
    row = frappe.db.get_value(documents.SESSION, params.get("session"), ["user", "device", "binding", "status", "requested_at",
                                                                         "alive_at"], as_dict=True)
    return bool(row and row.user == actor and row.device == device and row.status == "requested"
                and rules.live(row.status, row.requested_at, row.alive_at, now)
                and frappe.db.get_value(documents.BINDING, row.binding, "name") and enabled(actor))
