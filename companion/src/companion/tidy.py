# -*- coding: utf-8 -*-
r"""启动后清一次自己留在这台电脑上的残留（12-24「只增不减」，老办公机磁盘小）。只删能重新下载、重新抄的：

- 旧安装包：以前每次更新都在临时文件夹多一份（``CC-Setup_*.exe``，改名前 ``PearnlyCompanionSetup_*.exe``，约 154 MB 一份），从不删；
  现在只放 ``config.UPDATE_DIR`` 一份待装的，装上后也由这里删（``updater.clear_installed``）；
- 读账副本：正常读完就删，断电、被强关、装更新时被关掉才会整份留下（:data:`COPIES`）。满一天的才删，不碰正在读的；
- 不再写的库存诊断文件 ``stock_diag.log``（12-24 起并进 companion.log）。

**写账的撤销日志 ``pearnly-apply-*`` 不在这里清**：恢复要用，标了转人工的要人核对，只由 ``shared_write.recover_leftovers`` 处理。
旧版留下的写账前备份（``write-backups``）也是恢复用的，不删，只记个数与大小。代录的批次文件也不清：作废过的空单号、自动处理过的事
只有本机这一份（Cowork 的回执不留），再交来时还靠它先核账套。

正在下载更新、正在代录时这一次不清，隔一会儿再来。

:func:`start` 起一条一次性的线程：等启动那阵忙完再清，刚装完时安装程序还占着自己的文件，删不掉的隔一会儿再来，最多三次，之后线程结束。
不常驻、不定时；下次启动再清一次。每次清掉了什么、还剩什么记一行日志。
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterable, Optional

from .logger import get_logger

log = get_logger(__name__)

WAITS = (60.0, 60.0, 240.0)   # 启动后先等一会儿；还有删不掉的，隔这么久再来
COPY_AGE_SECONDS = 24 * 3600
# 文件名就是我们自己 ``mkstemp`` / ``mkdtemp`` 起的（前缀 + 8 位随机字符），别的一律不认
INSTALLERS = re.compile(r"(?:CC-Setup|PearnlyCompanionSetup)_[a-z0-9_]{8}\.exe")
COPIES = re.compile(r"pearnly-(?:readback|posting|rows)-[a-z0-9_]{8}")
BACKUPS = ("write-backups", "pack_backups")

_started = False


def _entries(folder: Path) -> Iterable[os.DirEntry]:
    try:
        with os.scandir(folder) as found:
            return list(found)
    except OSError:
        return []


def _size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def _newest(path: Path) -> float:
    """目录与里面文件最近一次改动的时刻：还在抄的副本，文件时间是新的。"""
    times = [os.lstat(path).st_mtime]
    for entry in _entries(path):
        try:
            times.append(entry.stat(follow_symlinks=False).st_mtime)
        except OSError:
            pass
    return max(times)


def _plain(entry: os.DirEntry, kind) -> bool:
    """真的是这一类（不是符号链接 / 目录联接）。"""
    info = entry.stat(follow_symlinks=False)
    return kind(info.st_mode) and not getattr(info, "st_reparse_tag", 0)


def clean_temp(folder: Path, now: float) -> tuple:
    """清临时文件夹里的旧安装包与满一天的读账副本 → ``(删了几份, 释放的字节, 没删掉几份)``。"""
    removed = freed = left = 0
    for entry in _entries(folder):
        path = Path(entry.path)
        try:
            if INSTALLERS.fullmatch(entry.name) and _plain(entry, stat.S_ISREG):
                size = entry.stat(follow_symlinks=False).st_size
                path.unlink()
            elif COPIES.fullmatch(entry.name) and _plain(entry, stat.S_ISDIR):
                if now - _newest(path) < COPY_AGE_SECONDS:
                    continue
                size = _size(path)
                shutil.rmtree(path)
            else:
                continue
        except FileNotFoundError:
            continue
        except OSError as error:
            left += 1
            log.info("残留删不掉 %s：%s", entry.name, type(error).__name__)
            continue
        removed, freed = removed + 1, freed + size
    return removed, freed, left


def _note_backups(roots: Iterable[Path]) -> None:
    for root in roots:
        for name in BACKUPS:
            folder = Path(root) / name
            count = len(_entries(folder))
            if count:
                log.info("旧版写账前备份 %s：%d 份，%d MB（恢复用的，不自动删）", folder, count, _size(folder) >> 20)


def busy() -> bool:
    """正在下载更新，或代录有批次在跑（没代录过就不导入代录包）。"""
    from .updater import downloading

    host = getattr(sys.modules.get(__name__.rpartition(".")[0] + ".express_operator.host"), "_HOST", None)
    return downloading() or bool(host is not None and host.runners)


def run(now: Optional[float] = None) -> int:
    """清一遍，回还没删掉的份数（正忙、这次没清的也算一份）。各步出错只记日志。"""
    from .config import LOG_DIR
    from .updater import clear_installed

    if busy():
        return 1
    left = 0
    try:
        removed, freed, left = clean_temp(Path(tempfile.gettempdir()), time.time() if now is None else now)
        kept = clear_installed()
        left += 1 if kept is None else kept
        (LOG_DIR / "stock_diag.log").unlink(missing_ok=True)
        if removed or left:
            log.info("启动清理：删了旧安装包与读账副本 %d 份，释放 %d MB，没删掉 %d 份", removed, freed >> 20, left)
    except Exception:  # noqa: BLE001 — 清不了不影响录入
        log.exception("启动清理出错")
    return left


def _work(wait) -> None:
    from .config import APPDATA_DIR, UPDATE_DIR

    for turn, seconds in enumerate(WAITS):
        wait(seconds)
        if not turn:
            _note_backups({APPDATA_DIR, UPDATE_DIR.parent})
        if not run():
            return


def start(wait=time.sleep) -> Optional[threading.Thread]:
    """CC 启动时调一次（托盘、console、云端都走 ``main._run_dbf``）；一个进程只起一次。"""
    global _started
    if _started:
        return None
    _started = True
    thread = threading.Thread(target=_work, args=(wait,), name="cc-tidy", daemon=True)
    thread.start()
    return thread
