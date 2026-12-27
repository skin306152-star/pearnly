"""远程控制开没开、谁此刻还能连（页面声明、两条机器通道领取请求时都问这一处）。只依赖 frappe 与本域的纯约定。"""
import frappe

from pearnly_core.remote import documents, rules


API = "pearnly_core.remote.api."


def relay() -> dict:
    """中转的地址与令牌（站点配置，全平台一份，开通时写）。"""
    return {"url": str(frappe.conf.get("pearnly_remote_relay_url") or ""), "token": str(frappe.conf.get("pearnly_remote_relay_token") or "")}


def declared() -> dict:
    """产品给对话页的 `connect` 声明里带上它：中转配好了才有「远程控制」入口，没有承接的入口不开放。"""
    return {"remote": API} if relay()["url"] else {}


def enabled(user) -> bool:
    return bool(user) and user not in ("Guest", "Administrator") and bool(frappe.db.get_value("User", user, "enabled"))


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
