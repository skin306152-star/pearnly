# -*- coding: utf-8 -*-
"""这台电脑上有没有**别的程序**正连着 CC 存的那台云端主机（用户 12-26：CC 与会计共用一个云端账号，会计偶尔在同一台电脑上用服务商的
登录程序登进去）。有就是会计正在用：CC 不去连、不把她挤下线；她关掉以后 CC 自己连回去（``tomo_bridge``）。

只读本机的 TCP 连接表（``GetExtendedTcpTable``，普通权限）：对方地址与端口是这台云端主机、不是本进程的，就算有。不认程序名字与窗口
（服务商换版本、改名都一样认得），不读那个程序的任何内容；日志只记「有 / 没有」。CC 自己的云端连接在本进程里（内嵌控件）或它起的
后台画面子进程里（``screen``），按进程号排除。别的电脑上有没有人登着，这里看不到。读不了（不是 Windows、接口出错、域名解析不出）一律当「没有」，照没有这个判断的样子走。
"""
from __future__ import annotations

import os
import socket
import struct
import sys
from typing import Callable, Iterable, Optional

from ..logger import get_logger

log = get_logger(__name__)

ESTABLISHED = 5          # MIB_TCP_STATE_ESTAB
_ALL_BY_PID = 5          # TCP_TABLE_OWNER_PID_ALL
_AF_INET = 2
_TOO_SMALL = 122         # ERROR_INSUFFICIENT_BUFFER


def windows_table() -> list:
    """``[(状态, 对方地址, 对方端口, 进程号)]``（IPv4）。不是 Windows 回空；取不到抛 ``OSError``。"""
    if sys.platform != "win32":
        return []
    import ctypes

    api = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = ctypes.c_ulong(0)
    for _ in range(5):   # 两次调用之间连接数会变，按它说的大小再取
        buffer = ctypes.create_string_buffer(max(4, size.value))
        code = api(buffer, ctypes.byref(size), False, _AF_INET, _ALL_BY_PID, 0)
        if code == 0:
            return parse(buffer.raw)
        if code != _TOO_SMALL:
            raise OSError(f"GetExtendedTcpTable {code}")
    raise OSError("GetExtendedTcpTable keeps growing")


def parse(data: bytes) -> list:
    """``MIB_TCPTABLE_OWNER_PID``：4 字节行数 + 每行 6 个 4 字节（状态、本地地址、本地端口、对方地址、对方端口、进程号）；地址按网络序
    存着，端口在低 16 位、网络序。"""
    count, = struct.unpack_from("<I", data)
    rows = []
    for index in range(count):
        state, _la, _lp, address, port, pid = struct.unpack_from("<IIIIII", data, 4 + index * 24)
        rows.append((state, socket.inet_ntoa(struct.pack("<I", address)), socket.ntohs(port & 0xFFFF), pid))
    return rows


def addresses(host: str) -> set:
    try:
        return {item[4][0] for item in socket.getaddrinfo(host, None, socket.AF_INET)}
    except OSError:
        return set()


def in_use(host: str, port: int, *, table: Callable[[], Iterable] = windows_table, resolve: Callable[[str], set] = addresses,
           pid: Optional[int] = None, pids: Iterable = ()) -> bool:
    """本机有别的程序正连着 ``host:port``。``pids``：CC 自己另起的进程（后台画面子进程，``screen.own_pids``），同本进程一样不算。"""
    mine = {os.getpid() if pid is None else pid, *pids}
    try:
        busy = [row for row in table() if row[0] == ESTABLISHED and row[2] == int(port) and row[3] not in mine]
        return bool(busy) and bool(resolve(host) & {row[1] for row in busy})
    except Exception as exc:  # noqa: BLE001 - 看不了就当没有
        log.info("看本机有没有别的程序连着云端失败：%s", type(exc).__name__)
        return False


__all__ = ["ESTABLISHED", "addresses", "in_use", "parse", "windows_table"]
