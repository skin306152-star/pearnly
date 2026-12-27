# -*- coding: utf-8 -*-
"""本机记下「哪个推送任务已经写进账套」，同一个任务被服务器重发时不再写第二张。

只认推送任务号（服务器给的稳定键，见 :func:`key_of`），不看发票号、金额或账套里有没有同号的单：会计再推一次是新任务，
照写（用户 2026-09-30、2026-10-08：不查重、不拦）。这里只防一种情况 —— 写完了但回执没送到服务器
（断网、关机、CC 被结束），服务器把同一个任务再发下来。

写成的那一刻（撤销日志作废时）先由 ``shared_write.for_task`` 记下任务与单号，写后核对做完再由写账线换成完整回执：中间被杀 / 断电，
重派时照单号回报、不写第二张。

同一个 Windows 账号的两个会话各跑一份 CC 时共用这一份文件：读它、改它都先锁住旁边的 ``.lock``（:func:`_alone`），
否则两份各写各的账套时会互相盖掉对方刚记的一条；读的那份会撞上另一份正在覆盖文件，读不出被当成「没写过」（12-22）。

文件在 ``%APPDATA%\\Pearnly\\written_tasks.json``，只留最近 ``KEEP`` 个任务。没有这个文件 = 没记过（照常写）；文件在、此刻
读不出（:class:`Unreadable`）时，持着账套锁的那次查不当成没写过（``strict``），这件不写也不回执，由服务端再发给这台。

内容坏了（断电留下的空文件、写了一半）不当成空的（A14，12-27）：坏的那份改名留着（:data:`DAMAGED_NAME`，只留最近一份），再从还在的、
带提交标记的写入目录补回能补的（``shared_write.committed_notes``：写成了、登记没记上的那几件正是最可能被重发的）；补不回的照实是没有记录。
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from .config import APPDATA_DIR
from .logger import get_logger

log = get_logger(__name__)

FILE = APPDATA_DIR / "written_tasks.json"
KEEP = 1000
_LOCK = threading.Lock()


LOCK_SECONDS = 5.0   # 另一份 CC 正在改这个文件时最多等这么久；等不到照读照改（记不全好过不记）


@contextmanager
def _alone(path: Path):
    """读、改登记文件期间不让别的进程改（锁不到、建不了锁文件都不挡）。"""
    from .account_write_lock import _lock, _unlock

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = open(path.with_suffix(".lock"), "a", encoding="ascii")   # 空文件，只拿来锁
    except OSError:
        yield
        return
    with lock:
        fd, locked, deadline = lock.fileno(), False, time.monotonic() + LOCK_SECONDS
        while not locked:
            try:
                _lock(fd)
                locked = True
            except OSError:
                if time.monotonic() >= deadline:
                    log.warning("written task journal is busy in another CC, going on anyway")
                    break
                time.sleep(random.uniform(0.02, 0.1))
        try:
            yield
        finally:
            if locked:
                _unlock(fd)


class Unreadable(Exception):
    """登记文件在，这会儿读不出（被别的程序占着、没权限）：不知道写没写过。"""


TRIES = 20            # 文件此刻被占着时隔 TRY_SECONDS 再试一次，最多这么多次（约 1 秒）
TRY_SECONDS = 0.05


def _patiently(action):
    """文件此刻被别的程序占着（Windows 上另一份 CC 正在覆盖、杀毒软件在扫）：隔一会儿再试，都不行抛最后一次的错。"""
    for left in range(TRIES - 1, -1, -1):
        try:
            return action()
        except FileNotFoundError:
            raise
        except OSError:
            if not left:
                raise
            time.sleep(TRY_SECONDS)


DAMAGED_NAME = "written_tasks.damaged.json"   # 坏了的登记文件改成这个名字留着（同目录，后一次盖前一次）


def _load(path: Path) -> dict:
    """登记的内容；没有文件回空，文件在却读不出抛 :class:`Unreadable`，内容坏了改名留着、回补得回的（:func:`_salvage`）。"""
    try:
        value = json.loads(_patiently(lambda: path.read_bytes()))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise Unreadable(str(exc)) from exc
    except ValueError:
        return _salvage(path)
    return value if isinstance(value, dict) else _salvage(path)


def _salvage(path: Path) -> dict:
    """登记文件内容坏了：改名留着、记日志，从带提交标记的写入目录补回并存成新的一份。调用方持着 :func:`_alone`。"""
    aside = path.with_name(DAMAGED_NAME)
    try:
        _patiently(lambda: os.replace(path, aside))
        log.error("written task journal is damaged; kept as %s and started again", aside.name)
    except OSError as exc:
        log.error("written task journal is damaged and could not be set aside (%s); started again", exc)
    data: dict = {}
    try:
        from . import shared_write

        for note in shared_write.committed_notes():
            data.setdefault(str(note["key"]), {**note["receipt"], "at": time.time()})
    except Exception:   # noqa: BLE001 — 补不回不挡这一次的读写
        log.exception("written task journal could not be refilled from the committed write folders")
    if data:
        log.warning("written task journal refilled with %d task(s) from committed write folders", len(data))
        _save(path, data)
    return data


def _save(path: Path, data: dict) -> bool:
    """整份存下（先写临时文件、刷盘、再换上）；存不下只记日志、回 False。"""
    temporary = path.with_suffix(f".{os.getpid()}.part")   # 带进程号：锁不到照改时两份 CC 也不写同一个临时文件
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())   # 断电后留下的是空文件就等于全忘了
        _patiently(lambda: os.replace(temporary, path))
        return True
    except OSError as exc:
        log.warning("written task journal not saved: %s", exc)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:   # 临时文件还被占着（杀毒软件）：留着，不让它把「写成了」的回执挡在这里（12-27 审查）
            pass
        return False


def key_of(task) -> str:
    """按哪个键记这个任务：服务端给了稳定键（``task.key``，同一条推送记录每次领都一样，ADR-021 11-02 修订）就用它——丢在这台
    电脑手里的单重发时投递号换新；旧服务端不给就用投递号（``task.id``，同以前）。"""
    return str(getattr(task, "key", None) or task.id)


def written(task_id: str, path: Optional[Path] = None, *, strict: bool = False) -> Optional[dict]:
    """这个任务上次写成功时的回执（docnum / line_modes / meta）；没写过返回 None。登记此刻读不出：``strict``（持着账套锁、马上要写的
    那次查）抛 :class:`Unreadable`，否则返回 None（后面持锁时还会再查）。"""
    if not task_id:
        return None
    path = path or FILE
    with _LOCK, _alone(path):
        try:
            found = _load(path).get(str(task_id))
        except Unreadable as exc:
            log.warning("written task journal cannot be read right now: %s", exc)
            if strict:
                raise
            return None
    return found if isinstance(found, dict) else None


def remember(task_id: str, receipt: dict, path: Optional[Path] = None) -> bool:
    """写成功、回执发出前记下。回记上了没有（存不下回 False：写入层据此留着带提交标记的目录，之后补记）。"""
    if not task_id:
        return True
    path = path or FILE
    with _LOCK, _alone(path):
        try:
            data = _load(path)
        except Unreadable as exc:
            # 有意的取舍：刚写成的这一条最可能被重发，读不出旧的也照记；代价是旧的登记被盖掉，那些件若再被重发会重写一张
            log.warning("written task journal cannot be read, keeping only the new entry: %s", exc)
            data = {}
        data[str(task_id)] = {**receipt, "at": time.time()}
        if len(data) > KEEP:
            newest = sorted(data.items(), key=lambda item: float((item[1] or {}).get("at") or 0))[-KEEP:]
            data = dict(newest)
        return _save(path, data)
