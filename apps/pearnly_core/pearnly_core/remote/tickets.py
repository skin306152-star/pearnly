"""绑定手机用的一次性票（二维码里的内容，ADR-030）：做法同 `cc_desktop.login_tickets`——Redis 里只存摘要、5 分钟、取出即作废。

票绑住「站点 + 哪台电脑 + 哪个人」。拿到票的手机还必须登录同一站点的同一个账号才绑得上；票里没有任何连接密码。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets

TTL_SECONDS = 300
_TICKET = re.compile(r"^rcb_[A-Za-z0-9_-]{32,64}$")
_PREFIX = "pearnly:remote_bind:"
_TAKE = "local v = redis.call('get', KEYS[1]); if v then redis.call('del', KEYS[1]) end; return v"


def valid(value) -> bool:
    return isinstance(value, str) and bool(_TICKET.fullmatch(value))


def key_of(ticket: str) -> str:
    return _PREFIX + hashlib.sha256(ticket.encode("ascii")).hexdigest()


def issue(*, site: str, device: str, user: str) -> str:
    from pearnly_core.execution import state

    ticket = "rcb_" + secrets.token_urlsafe(32)
    store = state.store()
    store.set(store.make_key(key_of(ticket)), json.dumps({"site": site, "device": device, "user": user}, sort_keys=True),
              ex=TTL_SECONDS)
    return ticket


def redeem(ticket, *, site: str, user: str) -> str:
    """取出并作废，回电脑编号；格式不对、过期、用过、不是这个站点或这个人的都回空串（不说哪一项不对）。"""
    from pearnly_core.execution import state

    if not valid(ticket):
        return ""
    store = state.store()
    raw = store.eval(_TAKE, 1, store.make_key(key_of(ticket)))
    try:
        found = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw) if raw else None
    except (TypeError, ValueError):
        found = None
    if not isinstance(found, dict) or found.get("site") != site or found.get("user") != user:
        return ""
    return str(found.get("device") or "")
