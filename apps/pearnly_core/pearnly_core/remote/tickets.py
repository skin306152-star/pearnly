"""绑定控制端用的一次性票（二维码里的内容，ADR-030）：做法同 `cc_desktop.login_tickets`——Redis 里只存摘要、5 分钟、取出即作废。

票绑住「站点 + 哪台电脑 + 哪个人」。拿到票的手机还必须登录同一站点的同一个账号才绑得上；票里没有任何连接密码。

没法扫码的（电脑的浏览器）输 6 位代码：和二维码是同一张票的另一个入口，用掉一个另一个也作废。代码短，所以只在发票的那个人名下认，
并且同一个人 `TRY_SECONDS` 内最多试 `TRIES` 次。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from typing import Optional

TTL_SECONDS = 300
_TICKET = re.compile(r"^rcb_[A-Za-z0-9_-]{32,64}$")
_PREFIX = "pearnly:remote_bind:"
TRIES, TRY_SECONDS = 5, 300
_CODE = re.compile(r"^\d{6}$")
_CODE_PREFIX, _TRIES_PREFIX = "pearnly:remote_code:", "pearnly:remote_code_tries:"
_COUNT = "local n = redis.call('incr', KEYS[1]); if n == 1 then redis.call('expire', KEYS[1], %d) end; return n" % TRY_SECONDS
_TAKE = "local v = redis.call('get', KEYS[1]); if v then redis.call('del', KEYS[1]) end; return v"


def valid(value) -> bool:
    return isinstance(value, str) and bool(_TICKET.fullmatch(value))


def key_of(ticket: str) -> str:
    return _PREFIX + hashlib.sha256(ticket.encode("ascii")).hexdigest()


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def issue(*, site: str, device: str, user: str) -> str:
    from pearnly_core.execution import state

    ticket = "rcb_" + secrets.token_urlsafe(32)
    store = state.store()
    store.set(store.make_key(key_of(ticket)), json.dumps({"site": site, "device": device, "user": user}, sort_keys=True),
              ex=TTL_SECONDS)
    return ticket


def issue_code(ticket: str, *, site: str, user: str) -> str:
    """这张票的 6 位代码。"""
    from pearnly_core.execution import state

    store = state.store()
    while True:
        code = f"{secrets.randbelow(10 ** 6):06d}"
        # 同一个人两台电脑恰好同一个号：换一个，不让后来的盖掉前面的
        if store.set(store.make_key(_CODE_PREFIX + _digest(site, user, code)), key_of(ticket), ex=TTL_SECONDS, nx=True):
            return code


def redeem(ticket, *, site: str, user: str) -> str:
    """取出并作废，回电脑编号；格式不对、过期、用过、不是这个站点或这个人的都回空串（不说哪一项不对）。"""
    from pearnly_core.execution import state

    return _take(state.store(), key_of(ticket), site, user) if valid(ticket) else ""


def redeem_code(code, *, site: str, user: str) -> Optional[str]:
    """同 :func:`redeem`，凭 6 位代码。试得太多回 ``None``（不再看对不对）。"""
    from pearnly_core.execution import state

    store, tries = state.store(), _TRIES_PREFIX + _digest(site, user)
    if int(store.eval(_COUNT, 1, store.make_key(tries))) > TRIES:
        return None
    key = store.eval(_TAKE, 1, store.make_key(_CODE_PREFIX + _digest(site, user, code))) if isinstance(code, str) and _CODE.fullmatch(code) else None
    device = _take(store, key.decode("ascii") if isinstance(key, bytes) else key, site, user) if key else ""
    if device:
        store.eval(_TAKE, 1, store.make_key(tries))
    return device


def _take(store, key: str, site: str, user: str) -> str:
    raw = store.eval(_TAKE, 1, store.make_key(key))
    try:
        found = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw) if raw else None
    except (TypeError, ValueError):
        found = None
    if not isinstance(found, dict) or found.get("site") != site or found.get("user") != user:
        return ""
    return str(found.get("device") or "")
