"""远程控制在 Cowork 连接通道上怎么找电脑、怎么把请求交给它（函数约定见 `pearnly_core.remote.channel`，ADR-030）。

一台电脑可能在几条连接上各有一把密钥：发请求时挑此刻在线的那条（Express 优先，它每 3 秒领一次单，叫醒最快）。
谁能连由 `pearnly_core.remote.service` 核，这里只负责送到。
"""
import frappe

from pearnly_core.cc_desktop.wire import request_contracts as contracts
from pearnly_core.remote import rules
from pearnly_cowork.companion import contracts as credential_contracts
from pearnly_cowork.companion import credentials, devices, request_service, request_store
from pearnly_cowork.companion.request_access import REQUEST, read


def digest_of(device_key) -> str:
    try:
        return credential_contracts.device_digest(frappe.local.site, device_key)
    except credential_contracts.CredentialError:
        return ""


def by_digest(digest) -> str:
    found = devices.find(digest) if digest else None
    return found if found and not devices.retired(found) else ""


def retired(digest) -> bool:
    found = devices.find(digest) if digest else None
    return bool(found and devices.retired(found))


def device_of(device_key) -> str:
    found = by_digest(digest_of(device_key))
    return found if found and _connections([found]).get(found) else ""


def usable(device) -> bool:
    """有一把密钥此刻真认得过：连接启用着、签发的人还能用这条连接（认证时也这样核）。"""
    for row in frappe.get_all(credentials.DOCTYPE, filters={"device": device, "revoked_at": ["is", "not set"]},
                              fields=["connection", "issuer", "active_key"], limit_page_length=20):
        if not row.active_key:
            continue
        doc = frappe.get_doc(credentials.CONNECTION, row.connection)  # loop-query: 一台电脑通常一两条连接
        if doc.enabled and credentials.issuer_valid(doc, row.issuer):  # loop-query: 同上
            return True
    return False


def _connections(names) -> dict:
    """``{电脑: [(连接, ERP 种类)]}``：有有效密钥、连接启用着的；Express 在前。"""
    names = sorted({name for name in names if name})
    if not names:
        return {}
    marks = ", ".join(["%s"] * len(names))
    rows = frappe.db.sql(f"""SELECT DISTINCT k.device, k.connection, c.adapter FROM `tab{credentials.DOCTYPE}` k
        JOIN `tab{credentials.CONNECTION}` c ON c.name = k.connection
        WHERE k.device IN ({marks}) AND k.revoked_at IS NULL AND COALESCE(k.active_key, '') <> '' AND c.enabled = 1""",
                         tuple(names), as_dict=True)
    found = {}
    for row in sorted(rows, key=lambda row: (row.adapter != "express", row.connection)):
        found.setdefault(row.device, []).append((row.connection, row.adapter))
    return found


def _peers(ways) -> dict:
    """``{(连接, 电脑): 池里的情况}``。一个人绑过的电脑所在的连接，通常一两条。"""
    found = {}
    for connection in sorted({connection for items in ways.values() for connection, _adapter in items}):
        for device, peer in credentials.pool_peers(connection).items():  # loop-query: 每条连接一次，通常一两条
            found[(connection, device)] = peer
    return found


def info(names) -> dict:
    ways = _connections(names)
    peers, found = _peers(ways), {}
    for device, items in ways.items():
        seen = [peers[(connection, device)] for connection, _adapter in items if (connection, device) in peers]
        if not seen:
            continue
        moments = [peer["last_seen"] for peer in seen if peer.get("last_seen")]
        found[device] = {"label": next((peer["label"] for peer in seen if peer.get("label")), device),
                         "online": any(peer.get("online") for peer in seen), "last_seen": max(moments) if moments else None,
                         "version": next((peer["version"] for peer in seen if peer.get("version")), "")}
    return found


def send(device, request_key, params, actor) -> str:
    ways = _connections([device])
    peers = _peers(ways)
    online = [connection for connection, _adapter in ways.get(device, ()) if (peers.get((connection, device)) or {}).get("online")]
    if not online:
        return ""
    return request_service.create(rules.KIND, online[0], params, request_key, target_device=device, actor=actor)["request"]


def _own(request):
    """只认远程控制的请求；没有回 None。权限已由 `pearnly_core.remote.service` 按连接记录核过。"""
    if not request or frappe.db.get_value(REQUEST, request, "kind") not in contracts.REMOTE_KINDS:
        return None
    return read(request)


def state(request) -> tuple:
    row = _own(request)
    if row is None:
        return "expired", ""
    view = request_service.view(row)
    return view["status"], view["code"]


def take(request):
    row = _own(request)
    content = request_store.read(row.name) if row is not None and row.status == "done" else None
    if content is not None:
        request_service._remove(row.name)
    return content


def drop(request) -> None:
    row = _own(request)
    if row is not None:
        request_service._remove(row.name)
