# -*- coding: utf-8 -*-
"""账套占用探测:写盘前先确认能独占,避免占用时白跑备份/写盘/回滚一整轮。

Express 用 FoxPro/DBF 多用户共享打开账套;而 companion 写完要重建 CDX 索引(REINDEX
必须独占)。只要别处(另一台电脑、服务器、或残留进程)还开着账套,独占就拿不到——此时
若照常 备份→写盘→重建索引→失败回滚,在老旧 SMB1 上一来一回几十次文件拷贝,既慢又会被
云端每分钟重试刷成风暴。

本模块提供一个极廉价(~0.1s)的预探测:用 Win32 CreateFile 以「不允许共享」打开账套里
的哨兵表(ISRUN.DBF)。能打开=当前无人占用,可安全写盘+重建索引;打开报「共享冲突」=
账套被占用,调用方据此弹窗交用户(重试/终止),完全跳过昂贵的写盘回滚。

写账前用 :func:`exclusive_tables`（12-03 照写）：各写路走共享增量写（``shared_write.commit``），Express 单据窗口共享打开着照写；
只有表被**独占**（Express 重算 / 期末 / 重建索引 / PACK）时不写、回「等账套」。以前写前独占试开整组表、有人共享打开就等（``busy_tables``，
11-12）已随旧的备份 / 重建索引写法一起去掉。:func:`is_account_busy` 留给「Express 开着这本账套吗」的判断（代录、托盘询问框）。
"""
from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

# 写盘第一张表 = ISRUN(增号);Express 开账套时同样开着它 → 当占用哨兵。
SENTINEL_TABLE = "ISRUN.DBF"

# CreateFile 常量(独占打开 = dwShareMode 0;只读访问足够探测占用)。
_GENERIC_READ = 0x80000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
# 占用特征错误码:别处已开着该文件,独占打开被拒。
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33


def busy_from_winerror(err: int) -> bool:
    """Win32 错误码 → 是否「账套被占用」。共享/锁冲突=占用;其余(不存在等)非占用。"""
    return err in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION)


_PROBE_EXTS = (".DBF", ".CDX")


def _files(folder: Path) -> dict:
    """账套目录里的文件 → ``{大写文件名: 路径}``。一次列目录（``os.scandir`` 的属性随目录项一起回来，不逐个文件再问一次）：
    网络盘上 NLT 那种五六百个文件的目录，逐个 ``is_file`` 要两秒（12-03 MRERP03 实测 562 次、2.0 秒）。"""
    with os.scandir(folder) as entries:
        return {entry.name.upper(): Path(entry.path) for entry in entries if entry.is_file()}


_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ_WRITE = 0x1 | 0x2


def _shared_error(path) -> int:
    """以「读写 + 共享读写」打开 ``path``（共享增量写 runner 打开表的方式）后立即关闭：成功回 0，否则回 Win32 错误码。非 Windows 恒 0。"""
    if sys.platform != "win32":
        return 0
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                       wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    invalid = ctypes.cast(-1, wintypes.HANDLE).value
    handle = create(str(path), _GENERIC_READ | _GENERIC_WRITE, _FILE_SHARE_READ_WRITE, None, _OPEN_EXISTING,
                    _FILE_ATTRIBUTE_NORMAL, None)
    if handle == invalid:
        return ctypes.get_last_error()
    kernel32.CloseHandle(handle)
    return 0


def exclusive_tables(account_dir: str | Path, tables) -> list:
    """这几张表里有哪些现在被别处**独占**（共享打开都不让）：逐张以共享增量写自己打开的方式（读写 + 共享读写）试开 ``.DBF`` 与
    ``.CDX``，共享 / 锁冲突算独占。Express 单据窗口是共享打开（不拦，照写）；重算、期末结账、重建索引、PACK 这类维护动作独占打开（拦）。
    文件不存在的不试；别的错误不算（交正常写盘路径如实暴露）；只探测不持有句柄；返回被独占的表名（按传入顺序去重）。
    文件名按账套目录里实际的大小写找。各写路共享增量写用（``shared_write.commit``，12-03 照写）。
    本机有 Express 停在重算画面时，传入的表全部算被独占（不开文件，见下）。"""
    if not account_dir:
        return []
    from . import express_busy

    if express_busy.showing() or express_busy.refused():
        # 本机有 Express 停在「重算结存」画面（D-145）：它一按下就逐张独占，那一刻有人开着就崩。画面开着就当整组都被独占，
        # 连探测也不去开文件；写路照「等账套」稍后再写，画面关了自己恢复。这件事里读表被拦过一次的同样算（画面刚关也一样）：
        # 被拦的那次读多半已被吞成缺省值，照它写会写错科目
        return list(dict.fromkeys(str(t).upper() for t in tables or ()))
    folder = Path(account_dir)
    try:
        present = _files(folder)
    except OSError:
        return []
    held = []
    for table in dict.fromkeys(str(t).upper() for t in tables or ()):
        for ext in _PROBE_EXTS:
            path = present.get(table + ext)
            if path is not None and busy_from_winerror(_shared_error(path)):
                held.append(table)
                break
    return held


def is_account_busy(account_dir: str | Path, sentinel: str = SENTINEL_TABLE) -> bool:
    """以独占方式试开哨兵表:打不开且是共享冲突 → 账套被占用(True)。

    非 Windows / 路径缺失 / 哨兵不存在 / 其它错误 → False(不拦,交正常写盘路径如实暴露)。
    成功打开立即关闭句柄(只探测,不持有)。
    """
    if sys.platform != "win32" or not account_dir:
        return False
    from . import express_busy

    if express_busy.showing():   # 本机 Express 在重算画面：不去独占试开（D-145）；探不了，按没占着回
        return False
    # 哨兵不存在 → CreateFile 返回 FILE/PATH_NOT_FOUND,busy_from_winerror 归 False,无需额外 stat。
    path = Path(account_dir) / sentinel
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    invalid = ctypes.cast(-1, wintypes.HANDLE).value
    handle = create(
        str(path), _GENERIC_READ, 0, None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None
    )
    if handle == invalid:
        return busy_from_winerror(ctypes.get_last_error())
    kernel32.CloseHandle(handle)
    return False
