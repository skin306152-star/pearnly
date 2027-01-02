"""只能用于远程控制的电脑（ADR-030；用户 12-27「有 CC 账号的人都能用」，主会话定服务端判死）。

产品的机器通道只给能写账的人登记电脑。没有写账权限的人启用远程控制时，这台电脑记在自己这张表里：

- **领不到任何读账、写账、代录的活**：密钥是另一种前缀（``prc_``），两条机器通道都不认；它只有 `remote.machine` 的三个接口，
  收得到的只有「开、关远程控制」。它也不在通道的电脑表里，所以不出现在账套与电脑选择里、不参加派活；
- **请求走 Redis 的一格**，不进按需请求表：一台电脑同一时刻至多一件，到点自己没了（「开」``rules.CONNECT_SECONDS``，「关」``rules.CLOSE_SECONDS``）；
- **自动转正**：能写账的人后来在这台电脑上登录 CC，电脑按产品自己的办法登记好（同一把本机设备密钥）。这边认出是同一台，把添加过它的
  账号与正在进行的连接一起搬到正式那台名下，删掉这一行，回给电脑「不用再问了」。人不用重装、不用重扫。反过来（登记人都失权了）
  启用页会再走一次 :func:`register`，绑定搬回来。
"""
from __future__ import annotations

import json

import frappe

from pearnly_core.cc_desktop import contracts
from pearnly_core.cc_desktop.documents import new, persist, remove
from pearnly_core.remote import documents, rules
from pearnly_core.transaction import keyed

DOCTYPE = "Pearnly Remote Computer"
_BOX, _ANSWER = "pearnly:remote_box:", "pearnly:remote_answer:"
_TAKE = "local v = redis.call('get', KEYS[1]); if v then redis.call('del', KEYS[1]) end; return v"
_FIELDS = ["name", "computer_label", "device_digest", "channel_digest", "token_digest", "version", "last_seen_at"]


def ours(device) -> bool:
    return rules.is_computer(device)


def _digest(device_key) -> str:
    return contracts.device_digest(frappe.local.site, contracts.device_key(device_key))


def find(device_key) -> str:
    try:
        return frappe.db.get_value(DOCTYPE, {"device_digest": _digest(device_key)}, "name") or ""
    except contracts.ChannelError:
        return ""


def register(device_key, label, *, user, channel_digest, moment) -> dict:
    """这台电脑登记成只能远程控制；已经登记过的换一把新密钥（本机丢了才会再来要）。密钥只在这里给一次。"""
    values = {"computer_label": contracts.text(label, maximum=140, optional=True), "channel_digest": channel_digest,
              "registered_by": user, "registered_at": moment}
    # 同一台电脑的另一次登记（重发、连点）同一刻先建好了：换成这一次的密钥，不报「已存在」
    return keyed.write(lambda taken: _register(_digest(device_key), values, taken))


def _register(digest, values, taken) -> dict:
    name = frappe.db.get_value(DOCTYPE, {"device_digest": digest}, "name", for_update=taken)  # 别人刚建的，普通读还看不到
    token = rules.computer_token(name or (name := rules.new_computer()))
    values = {**values, "token_digest": rules.token_digest(token)}
    if taken or frappe.db.exists(DOCTYPE, name):
        doc = frappe.get_doc(DOCTYPE, name, for_update=True)
        doc.update(values)  # overwrite-ok: 整份换成这一次登记的，不是读出再算；行已锁
        persist(doc)
    else:
        new(DOCTYPE, name, {"device_digest": digest, **values})
    return {"device": name, "token": token}


def authenticate(token):
    """机器密钥 → 这一行；不认回 None。"""
    parsed = rules.parse_computer_token(token)
    row = parsed and frappe.db.get_value(DOCTYPE, parsed[0], _FIELDS, as_dict=True)
    return row if row and contracts.digest_matches(row.token_digest, parsed[1]) else None


def touch(row, version, moment) -> bool:
    """来问就算在线。3 秒一次的询问不必次次写：超过半分钟才写一次，写了回 True（顺带看要不要转正）。"""
    if row.last_seen_at and (moment - row.last_seen_at).total_seconds() < rules.SEEN_WRITE_SECONDS and row.version == version:
        return False
    frappe.db.set_value(DOCTYPE, row.name, {"last_seen_at": moment, "version": version}, update_modified=False)  # overwrite-ok: 报到时刻，后写的为准
    return True


def info(names) -> dict:
    names = sorted({name for name in names if name})
    if not names:
        return {}
    moment = documents.now()
    rows = frappe.get_all(DOCTYPE, filters={"name": ["in", names]}, fields=_FIELDS, limit_page_length=len(names))
    return {row.name: {"label": row.computer_label or row.name, "last_seen": row.last_seen_at, "version": row.version or "",
                       "online": rules.computer_online(row.last_seen_at, moment)} for row in rows}


def move(old, new_device) -> None:
    """同一台电脑换了登记：添加过它的账号、没结束的连接跟着走；同一个账号两边都有的只留一条。"""
    if not old or not new_device or old == new_device:
        return
    for name in frappe.get_all(documents.LINK, filters={"device": old}, pluck="name", limit_page_length=0):  # bounded: 添加过一台电脑的账号，都是扫码加的
        doc = frappe.get_doc(documents.LINK, name, for_update=True)  # loop-query: 同上，通常一两个
        kept = frappe.db.get_value(documents.LINK, {"device": new_device, "user": doc.user}, "name")  # loop-query: 同上
        if kept:
            for session in frappe.get_all(documents.SESSION, filters={"binding": name, "status": ["in", list(rules.LIVE)]}, pluck="name", limit_page_length=50):  # loop-query: 同上
                frappe.db.set_value(documents.SESSION, session, "binding", kept, update_modified=False)  # loop-query: 没结束的至多一两件；跟到留下的那一行，不然会当成已移除而断开
            remove(documents.LINK, name)
        else:
            doc.device = new_device
            persist(doc)
    for name in frappe.get_all(documents.SESSION, filters={"device": old, "status": ["in", list(rules.LIVE)]}, pluck="name", limit_page_length=50):
        frappe.db.set_value(documents.SESSION, name, "device", new_device, update_modified=False)  # loop-query: 一台电脑没结束的连接，至多一两件
    if ours(old):
        remove(DOCTYPE, old)


# ── 请求：Redis 里的一格 ──────────────────────────────────────────────────────


def _store():
    from pearnly_core.execution import state

    return state.store()


def _take(prefix, key):
    store = _store()
    raw = store.eval(_TAKE, 1, store.make_key(prefix + key))
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def send(device, params, actor) -> str:
    """放进这台电脑的那一格（新的盖掉没取走的旧的），回请求号。提交以后才放：电脑随时来取，取早了还查不到这一次连接，会当成没权限。"""
    request = rules.new_name()
    box = json.dumps({"id": request, "actor": actor, "params": params})
    # 「关」多留一会儿：电脑连不上站点时最久五分钟才来问一次，早早没了它就一直开着
    kept = rules.CLOSE_SECONDS if params.get("action") == rules.CLOSE else rules.CONNECT_SECONDS

    def put():
        store = _store()
        store.set(store.make_key(_ANSWER + request), json.dumps({"status": "requested"}), ex=rules.CONNECT_SECONDS)
        store.set(store.make_key(_BOX + device), box, ex=kept)

    frappe.db.after_commit.add(put)
    return request


def next_request(device):
    """电脑来取：``{"id", "actor", "params"}`` 或 None；取走就没了。"""
    found = _take(_BOX, device)
    if found:
        store = _store()
        store.set(store.make_key(_ANSWER + found["id"]), json.dumps({"status": "leased", "device": device}), ex=rules.CONNECT_SECONDS)
    return found


def _answer(request) -> dict:
    store = _store()
    raw = store.get(store.make_key(_ANSWER + rules.name(request)))
    return json.loads(raw) if raw else {}


def complete(device, request, content="", code="") -> bool:
    """电脑交回结果或失败码；不是交给它的那一件、已经过期的不收。"""
    if _answer(request).get("device") != device:
        return False
    store, said = _store(), {"status": "done", "content": content} if content else {"status": "failed", "code": code or "failed"}
    store.set(store.make_key(_ANSWER + request), json.dumps(said), ex=rules.CONNECT_SECONDS)
    return True


def state(request) -> tuple:
    found = _answer(request) if request else {}
    return found.get("status") or "expired", found.get("code") or ""


def take(request):
    found = _take(_ANSWER, rules.name(request)) if request else None
    return found["content"].encode("utf-8") if found and found.get("content") else None


def drop(request) -> None:
    if request:
        _take(_ANSWER, rules.name(request))


__all__ = ["DOCTYPE", "authenticate", "complete", "drop", "find", "info", "move", "next_request", "ours", "register", "send", "state", "take", "touch"]
