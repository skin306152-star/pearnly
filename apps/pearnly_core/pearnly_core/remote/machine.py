"""只能远程控制的电脑来问的三个接口（ADR-030）。身份只认请求头里的 ``prc_`` 密钥：不带网页会话、不切成任何人的身份。

``next``（3 秒一次，只有这种电脑才问）/ ``complete`` / ``leave``。产品的两条机器通道不认这把密钥，这里也不认它们的。
"""
import frappe

from pearnly_core.remote import access, computers, documents, route, rules
from pearnly_core.transaction import conflicts

HEADER = "X-Pearnly-Remote"


def _computer():
    row = computers.authenticate(frappe.request.headers.get(HEADER))
    if row is None:
        raise frappe.AuthenticationError
    return row


def _version(value) -> str:
    return value[:40] if isinstance(value, str) else ""


def _next(version) -> dict:
    row, moment = _computer(), documents.now()
    # overwrite-ok: 报到时刻，后写的为准
    if computers.touch(row, _version(version), moment) and route.settle(row):
        return {"leave": True}  # 这台已经按产品的办法登记好了：以后走那条线
    found = computers.next_request(row.name)
    if not found:
        return {"request": None}
    if not access.ready(found["actor"], row.name, found["params"], moment):
        computers.complete(row.name, found["id"], code="actor_not_allowed")
        return {"request": None}
    return {"request": {"id": found["id"], "params": found["params"]}}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def next(version=None):
    result = conflicts.retried(_next, version)
    frappe.db.commit()
    return result


@frappe.whitelist(allow_guest=True, methods=["POST"])
def complete(request=None, content=None, code=None):
    row = _computer()
    try:
        content = rules.answer(content)
        return {"ok": computers.complete(row.name, rules.name(request), content, rules.code(code))}
    except rules.RemoteError:
        return {"ok": False}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def leave():
    """电脑上停用了远程控制：这把密钥作废。绑过的手机由停用那一步在站点上删（`service.disable_here`）。"""
    computers.remove(computers.DOCTYPE, _computer().name)
    frappe.db.commit()
    return {"ok": True}
