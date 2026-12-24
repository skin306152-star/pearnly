# -*- coding: utf-8 -*-
"""按需请求里的两种文件夹请求（服务端 ``folder_intake/fetch.py`` 发起，CC 对话里用）：列已授权根目录里的文件
（``folder_list``）、交回其中一份（``folder_fetch``）。只读：不改、不删、不登记，与文件夹自动录入的台账无关。

- 只认本机在 CC 桌面端里加过的根目录（``folder_store.roots(connection_key(cfg))``，与文件夹自动录入同一份，按编号找），
  云端给的编号不在这里就不做（root_missing）；
- 路径拆段，拒绝空路径、``.``、``..``、盘符、以分隔符开头的绝对 / UNC 路径与 Windows 不认的字符；最终路径（解开符号链接与
  联接点之后）必须仍在根目录里面（outside_root）；
- 只认 ``FETCH_EXTENSIONS``（与云端 ``folder_intake.contracts.FETCH_EXTENSIONS``、对话附件同一份），一份最多 44 MB（同对话附件上限）；
- 列文件跳过隐藏、临时与 Office 锁文件，限时限深（看不完、有更深的文件夹没进去都标 ``truncated``），新的在前：先看最近改过的文件夹
  （放进、删掉文件会改文件夹的修改时间）、同时一层层往下看，大共享目录看不完时交回的也是最近的那些（12-24，原来按名字的顺序看、只在看到的那部分里排）；
  不进符号链接 / 联接点：经它们到的文件要么在根目录外（取不了，outside_root），要么在根目录里、按真实路径已经列出，
  所以不算没列完。
"""

from __future__ import annotations

import gzip
import heapq
import itertools
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Callable

from .folder_plan import _skipped_name, is_result_folder
from .folder_store import connection_key, roots
from .request_contract import MAX_BYTES, RequestFailed, Result

FETCH_EXTENSIONS = (".bmp", ".csv", ".docx", ".gif", ".heic", ".heif", ".jpeg", ".jpg", ".json", ".md", ".pdf", ".png",
                    ".tif", ".tiff", ".tsv", ".txt", ".webp", ".xls", ".xlsx")
FILE_MAX_BYTES = MAX_BYTES["folder_fetch"]
LIST_MAX = 5000
# 最多看这么久：对话里有人在等这份清单（服务端 ``tools.FOLDER_LIST_WAIT_SECONDS`` 45 秒），看不完就先交最近改过的。不另限看几项：
# 只留最新的 ``limit`` 份，看得再多也不多占内存（12-24，原来看满 5 万项就停）
SCAN_SECONDS = 10.0
DEPTH = 12
_BAD = re.compile(r'[<>:"|?*\x00-\x1f]')
# Windows 的重解析点：联接点（mount point）与符号链接
_REPARSE_TAGS = (0xA0000003, 0xA000000C)


def _root(cfg, root_id) -> Path:
    if isinstance(root_id, str) and root_id:
        for row in roots(connection_key(cfg)):
            if row.get("id") == root_id:
                path = Path(row["path"])
                if path.is_dir():
                    return path
                break
    raise RequestFailed("root_missing")


def _parts(value, *, allow_empty: bool) -> list:
    """整条路径去掉首尾空白、按分隔符拆段，每段原样保留（与服务端 ``folder_intake.contracts._browse_parts`` 同一规则）。"""
    if not isinstance(value, str) or len(value) > 1000:
        raise RequestFailed("path_invalid")
    text = value.strip()
    if text.startswith(("\\", "/")) or re.match(r"^[A-Za-z]:", text):
        raise RequestFailed("path_invalid")  # 绝对路径、UNC、盘符
    parts = [part for part in re.split(r"[\\/]+", text) if part]
    if not parts and not allow_empty:
        raise RequestFailed("path_invalid")
    if any(part in (".", "..") or not part.strip() or _BAD.search(part) for part in parts):
        raise RequestFailed("path_invalid")
    return parts


def _inside(root: Path, target) -> bool:
    """解开符号链接与联接点后，``target`` 仍在根目录里面（或就是根目录）。"""
    return _within(os.path.normcase(os.path.realpath(str(root))), target)


def _within(base: str, target) -> bool:
    real = os.path.normcase(os.path.realpath(str(target)))
    return real == base or real.startswith(base.rstrip("\\/") + os.sep)


def _entries(folder: str):
    """一个文件夹里的各项；打不开的（没有权限、列的时候没了）当空的跳过。Windows 上大小、修改时间随目录项一起回来，不逐份再问一次。"""
    try:
        with os.scandir(folder) as found:
            yield from found
    except OSError:
        return


def _extensions(value) -> tuple:
    wanted = tuple(item for item in (value if isinstance(value, list) else []) if item in FETCH_EXTENSIONS)
    return wanted or FETCH_EXTENSIONS


def list_files(cfg, params: dict, *, clock: Callable[[], float] = time.monotonic) -> Result:
    """根目录（或其中一个文件夹，含子文件夹）里能取的文件：{files: [{path, name, size, modified, result_folder}],
    truncated, scanned}，gzip 后的 JSON；``path`` 相对根目录、``\\`` 分隔，``modified`` 是 epoch 秒。"""
    root = _root(cfg, params.get("root_id"))
    start = root.joinpath(*_parts(params.get("folder") or "", allow_empty=True))
    if not start.is_dir() or not _inside(root, start):
        raise RequestFailed("folder_missing")
    search = str(params.get("search") or "").strip().casefold()[:100]
    extensions = _extensions(params.get("extensions"))
    limit = params.get("limit")
    limit = limit if type(limit) is int and 0 < limit <= LIST_MAX else LIST_MAX
    deadline = clock() + SCAN_SECONDS
    base = os.path.normcase(os.path.realpath(str(root)))
    prefix = start.relative_to(root).parts
    newest, scanned, truncated = [], 0, False   # newest：最多留 limit 份的小根堆，最旧的先挤出去
    order = itertools.count()
    # 两种先后轮着看：最近改过的先看；浅层的先看——深处放进新文件只改最里面那层的时间，上面几层还是旧的，先把浅层打开才看得到它
    recent, shallow, waiting = [], [], {}   # waiting：还没看的 {序号: (位置, 相对根目录的各段)}

    def add(where: str, at: float, parts: tuple) -> None:
        number = next(order)
        waiting[number] = (where, parts)
        heapq.heappush(recent, (-at, number))
        heapq.heappush(shallow, (len(parts), number))

    def take() -> tuple:
        queue = recent if next(turns) % 2 else shallow
        while queue[0][-1] not in waiting:   # 另一边已经看过的
            heapq.heappop(queue)
        return waiting.pop(heapq.heappop(queue)[-1])

    turns = itertools.count(1)
    add(str(start), 0.0, prefix)
    while waiting and not (scanned and clock() > deadline):
        here, parts = take()
        deep = len(parts) - len(prefix) >= DEPTH
        for entry in _entries(here):
            scanned += 1
            if clock() > deadline:
                truncated = True
                break
            if _skipped_name(entry.name):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
                link = stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in _REPARSE_TAGS
                if stat.S_ISDIR(info.st_mode) and not link:
                    if deep:
                        truncated = True   # 更深的文件夹没进去：清单不全
                    else:
                        add(entry.path, info.st_mtime, (*parts, entry.name))
                    continue
                if not entry.name.lower().endswith(extensions):
                    continue
                if link:   # 指向根目录里面的文件照列，跳出去的不列
                    info = os.stat(entry.path)
                    if not _within(base, entry.path):
                        continue
            except OSError:
                continue
            relative = "\\".join((*parts, entry.name))
            if not stat.S_ISREG(info.st_mode) or (search and search not in relative.casefold()):
                continue
            row = {"path": relative, "name": entry.name, "size": info.st_size, "modified": info.st_mtime,
                   "result_folder": any(is_result_folder(part) for part in parts)}
            if len(newest) < limit:
                heapq.heappush(newest, (info.st_mtime, next(order), row))
            else:
                truncated = True
                heapq.heappushpop(newest, (info.st_mtime, next(order), row))
    truncated = truncated or bool(waiting)
    found = sorted((row for _at, _n, row in newest), key=lambda row: (-row["modified"], row["path"]))
    payload = {"files": found, "truncated": truncated, "scanned": scanned}
    content = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if len(content) > MAX_BYTES["folder_list"]:
        raise RequestFailed("too_large")
    return Result(content, {"format": "json.gz", "count": len(found)})


def read_file(cfg, params: dict) -> Result:
    """根目录里的一份文件原样交回；``meta`` 带文件名与修改时间。"""
    root = _root(cfg, params.get("root_id"))
    parts = _parts(params.get("path"), allow_empty=False)
    name = parts[-1]
    if not name.lower().endswith(FETCH_EXTENSIONS):
        raise RequestFailed("type_not_allowed")
    target = root.joinpath(*parts)
    if not _inside(root, target):
        raise RequestFailed("outside_root")
    try:
        info = os.stat(target)
    except FileNotFoundError:
        raise RequestFailed("not_found") from None
    except OSError:
        raise RequestFailed("unreadable") from None
    if not stat.S_ISREG(info.st_mode):
        raise RequestFailed("not_found")
    if info.st_size > FILE_MAX_BYTES:
        raise RequestFailed("too_large")
    if info.st_size == 0:
        raise RequestFailed("empty")
    try:
        with open(target, "rb") as handle:
            content = handle.read(FILE_MAX_BYTES + 1)
    except PermissionError:
        raise RequestFailed("file_busy") from None
    except OSError:
        raise RequestFailed("unreadable") from None
    if len(content) > FILE_MAX_BYTES:
        raise RequestFailed("too_large")
    if not content:
        raise RequestFailed("empty")
    return Result(content, {"name": name, "modified": info.st_mtime})
