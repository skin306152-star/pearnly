# -*- coding: utf-8 -*-
"""写一份账套期间，在账套目录里锁住一个锁文件（1.11.0，ADR-025）。

同一份 Express 账套可能同时有两个站点派单：事务所的 Cowork（会计推识别的票）和客户的 Pearnly ERP（外地员工开的单）。两个站点
各自的写者锁互不相识，所以互斥放在电脑这一侧：写之前独占锁住账套目录里的 ``PEARNLY.LCK``（网络盘上同样有效：Windows 的
字节锁经 SMB 传到文件服务器），锁不到就说明另一台电脑上的 CC 桌面版正在写这份账套 —— 按「等账套」回报（不算失败、不烧重试
次数），过一会儿服务端再派。同一台电脑本来就一件一件写（单线程），锁只挡别的电脑。

锁文件只是一个空文件，不是 Express 的表；Express 自己不看它。账套目录不可写、建不了锁文件时不挡（写 DBF 一样会失败，由写入
那边照常报错）。

公平（12-04 两台实测：一台连写，另一台每 5 秒试一次总撞不上空档、饿了 10 分钟）：锁不到时在本机按 0.2–1 秒随机退避重试，
最多 :data:`WAIT_SECONDS` 秒才回「等账套」；本进程刚放开同一份账套、紧接着又要写时，先让出 0.3–1.5 秒随机间隔再抢，让在等的那台先拿。
"""

from __future__ import annotations

import os
import random
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict

from .logger import get_logger

log = get_logger(__name__)

LOCK_NAME = "PEARNLY.LCK"
ERR_WRITER_BUSY = "ACCOUNT_WRITER_BUSY"
WAIT_SECONDS = 30.0          # 锁不到时本机最多等这么久（随机退避重试）再回「等账套」
RETRY_SECONDS = (0.2, 1.0)   # 每次重试前随机等这么久
YIELD_WINDOW = 2.0           # 本进程放开同一份账套不到这么久又要写：先让一下
YIELD_SECONDS = (0.3, 1.5)   # 让出的随机间隔
_released: Dict[str, float] = {}


class Busy(Exception):
    """别的电脑正在写这份账套。"""


def _lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


@contextmanager
def held(account_dir: str, *, wait: float = None):
    """``with held(账套目录):`` 期间别的电脑锁不到；本机随机退避重试 ``wait``（缺省 :data:`WAIT_SECONDS`）秒仍锁不到抛 :class:`Busy`。"""
    wait = WAIT_SECONDS if wait is None else wait
    path = Path(str(account_dir or "")) / LOCK_NAME
    key = os.path.normcase(str(path))
    last = _released.get(key)
    if last is not None and time.monotonic() - last < YIELD_WINDOW:
        time.sleep(random.uniform(*YIELD_SECONDS))   # 刚写完这份账套又要写：让在等的那台先拿
    try:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o666)
    except OSError as error:
        log.info("建不了账套锁文件（目录不可写？），不挡写入: %s", error)
        yield
        return
    try:
        deadline = time.monotonic() + max(0.0, wait)
        while True:
            try:
                _lock(fd)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Busy(str(path)) from None
                time.sleep(random.uniform(*RETRY_SECONDS))
        try:
            yield
        finally:
            _unlock(fd)
            _released[key] = time.monotonic()
    finally:
        os.close(fd)
