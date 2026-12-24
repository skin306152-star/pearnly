# -*- coding: utf-8 -*-
"""按需请求做得久时的续租（12-24）：读大账套要复制、解码好几分钟到几十分钟，领到的租约（``request_contract.LEASE_SECONDS``）到期后
服务端会把这件收回、交给别的电脑重读。

- 读的那一层每读完一块调一次 :func:`tick`：有进展、又快到该续的时候才向服务端续一次，不另起线程、不定时醒；卡在一次读上不动就不续，
  租约照常到期。没在做按需请求的线程（写账、代录）调用什么都不做。
- 续租就是交一个空块（``request_worker``）：服务端每收一块都续一次，旧服务端同样认。
- 续的时候连不上服务器不影响读，过一会儿再续；服务端说这件已收回（:class:`LeaseLost`）就停下不再读。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Callable

# 没续上（网络断了一下）隔这么久再续；一直连不上每次加倍，最多隔 RETRY_MAX_SECONDS：每次要等几秒，不能总停在这上面；
# 也不能隔太久——正常续租的间隔是租约的三分之一，跟着它会跨过租约到期那一刻，服务器早就好了还是被收回重读
RETRY_SECONDS = 15.0
RETRY_MAX_SECONDS = 60.0
_CURRENT = threading.local()


class LeaseLost(BaseException):
    """这件已被服务端收回（超时、取消）：不用再读、也不用交。不算 ``Exception``：读表的各处把意外当「副本坏了，重读」，这一种要直接停。"""


@contextmanager
def renewing(renew: Callable[[], bool], every: float, *, clock: Callable[[], float] = time.monotonic):
    """这个线程接下来做的是一件按需请求：每有进展且离上次续租满 ``every`` 秒就调一次 ``renew``（回 ``False`` = 已收回）。"""
    _CURRENT.value = [renew, float(every), clock, clock() + float(every), 0]
    try:
        yield
    finally:
        _CURRENT.value = None


def tick() -> None:
    """又读完一块。"""
    state = getattr(_CURRENT, "value", None)
    if state is None:
        return
    renew, every, clock, due, failed = state
    if clock() < due:
        return
    try:
        kept = renew()
    except Exception:  # noqa: BLE001 — 续不上不影响读；真收回了最后交结果时服务端会说
        state[3] = clock() + min(RETRY_SECONDS * 2 ** min(failed, 10), RETRY_MAX_SECONDS, every)
        state[4] = failed + 1
        return
    if not kept:
        raise LeaseLost()
    state[3], state[4] = clock() + every, 0
