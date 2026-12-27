"""远程控制的网页接口（ADR-030）。都要站点会话；写操作带 CSRF。权限在 `service` 里核。

电脑这一边（带本机设备密钥，只进请求体）：register / ticket / computer / unbind / disconnect / disable
控制端这一边（Cookie 只用来分清是哪台设备，页面脚本读不到）：bind / devices / connect / offer / alive / end / note / rename / remove
"""
from functools import partial

import frappe
from frappe import _

from pearnly_core.remote import rules, service
from pearnly_core.transaction import conflicts

COOKIE = "pearnly_remote_phone"
COOKIE_SECONDS = 400 * 86400  # 浏览器允许的最长


def _phone() -> str:
    return frappe.request.cookies.get(COOKIE) or ""


def _known() -> str:
    """这台控制端的 Cookie；第一次来的给一个新的。"""
    phone = _phone()
    return phone if rules.phone_digest(frappe.local.site, phone) else rules.new_phone()


def _agent() -> str:
    return frappe.request.headers.get("User-Agent") or ""


def _keep(value):
    """每次用到都续期。只有服务器读得到，只随本站请求带。"""
    frappe.local.cookie_manager.set_cookie(COOKIE, value, max_age=COOKIE_SECONDS, httponly=True, secure=True, samesite="Lax")


def _run(operation, *args):
    try:
        result = conflicts.retried(operation, *args)
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        frappe.throw(_("cc_desktop.busy"))
    except rules.RemoteError as error:
        frappe.throw(_(error.code))
    frappe.db.commit()
    return result


@frappe.whitelist(methods=["POST"])
def register(device_key=None, device_name=None):
    return _run(service.register, device_key, device_name)


@frappe.whitelist(methods=["POST"])
def ticket(device_key=None):
    return _run(service.ticket, device_key)


@frappe.whitelist(methods=["POST"])
def computer(device_key=None):
    return _run(service.computer, device_key)


@frappe.whitelist(methods=["POST"])
def unbind(device_key=None, account=None):
    return _run(service.unbind_here, device_key, account)


@frappe.whitelist(methods=["POST"])
def disconnect(device_key=None):
    return _run(service.disconnect_here, device_key)


@frappe.whitelist(methods=["POST"])
def disable(device_key=None):
    return _run(service.disable_here, device_key)


@frappe.whitelist(methods=["POST"])
def bind(ticket=None):
    phone = _known()
    device = service.redeem(ticket)
    result = _run(service.bind, device, phone, _agent())
    _keep(phone)
    return result


@frappe.whitelist(methods=["POST"])
def devices(device_key=None):
    phone = _known()
    found = _run(service.devices, phone, device_key)
    _keep(phone)
    return found


@frappe.whitelist(methods=["POST"])
def connect(computer=None, key=None, after=None):
    phone = _known()
    result = _run(service.connect, computer, phone, _agent(), key, after)
    _keep(phone)
    return result


@frappe.whitelist(methods=["POST"])
def offer(session=None):
    return _run(service.offer, session, _phone())


@frappe.whitelist(methods=["POST"])
def alive(session=None, link=None, relay_kb=None, direct_kb=None, switches=None):
    return _run(partial(service.alive, link=link, relay_kb=relay_kb, direct_kb=direct_kb, switches=switches), session, _phone())


@frappe.whitelist(methods=["POST"])
def end(session=None, link=None, relay_kb=None, direct_kb=None, switches=None):
    return _run(partial(service.end, link=link, relay_kb=relay_kb, direct_kb=direct_kb, switches=switches), session, _phone())


@frappe.whitelist(methods=["POST"])
def note(session=None, action=None, path=None):
    return _run(service.note, session, _phone(), action, path)


@frappe.whitelist(methods=["POST"])
def rename(computer=None, name=None):
    return _run(service.rename, computer, name)


@frappe.whitelist(methods=["POST"])
def remove(computer=None):
    return _run(service.remove, computer)
