# -*- coding: utf-8 -*-
"""发号水位（12-04 主会话方案 F）：账套目录里的 ``PEARNLY.DOCNO`` 记着每张表读到第几行（水位），之后只读水位之后新增的行。

真账套的 DOCNUM / VOUCHER 标签全带 ``FOR .NOT.DELETED()``，按索引拿不到软删行；而发号必须连软删行算（删掉的号在会计手上、打印件上
仍是用过的号）。以前每张单整表扫一遍（大账套进货一笔读几百 MB），现在：

- :func:`next_number` —— 「前缀+佛历日期-序号」取下一个号（ARTRN / APTRN / STTRN 的 DOCNUM、GLJNL 的 VOUCHER）：水位之前的最大号
  从文件取，水位之后的新增行（连软删行）现读并进去，再与索引里未删行的最大号（``cdx_lookup.find_prefix``）取大 +1。
- :func:`collect` —— 通用的「从水位之后的新增段收集」：调用方给一个从行里认值的函数（例：``writer_id.cc_vouchers`` 认 CREBY 是机器
  标记的凭证号），文件里存认出的值集合，之后只读新增段。

文件里只有盘上已有行的事实，不含这次要发的号，所以一张单写成、撤回、失败都不用回头改它。每个用途各自一个水位（同一张表的
取号与收集各记各的，互不拖累）。水位不可信 → 整表重播一次：文件没有 / 坏 / 版本不符 / 行数比水位少 / 水位那一行的值换了（PACK、ZAP）。

写回用临时文件 + 替换；调用方持账套写者锁 PEARNLY.LCK 时在锁内读改写。没持锁时同时写也只是丢一次水位（下次多读几行），不会发重号。
写不了（只读共享等）只记日志、照常出结果。

已知极端（记在任务记录与已知问题）：Express 把水位之前的某一行**原地**改成我方格式的号、再把它删掉 —— 这个号不在文件里、也不在
未删行索引里，会再发一次。Express 原生不会改单号再删（改号只发生在未删行上，未删行由索引兜住），只有手工改库才会出现。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Callable, Dict, Iterable, Optional, Set

import dbf

from . import cdx_lookup
from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

FILE = "PEARNLY.DOCNO"   # 与 PEARNLY.LCK 同在账套目录
VERSION = 1
_HEAD = re.compile(r".*\d{6}-\Z", re.S)   # 我方号的「前缀+佛历日期-」


# ── 取号 ─────────────────────────────────────────────────────────────────────────────────────────


def scan_max(rows, head: str, field: str = "DOCNUM") -> int:
    """整表扫的判据（标准答案）：这些行里以 ``head`` 开头、后面整段是整数的最大序号；没有回 0。"""
    seq = 0
    for r in rows:
        value = _value(r, field)
        if value.startswith(head):
            try:
                seq = max(seq, int(value[len(head):]))
            except ValueError:
                continue
    return seq


def max_used(account_dir, table: str, head: str, *, field: str = "DOCNUM", opened=None,
             pending: Iterable[str] = ()) -> int:
    """``head``（「前缀+佛历日期-」）用过的最大序号，连软删行；``pending``：本单记在记录器里、还没落盘的号。结论与整表扫一致。"""
    with _table(account_dir, table, opened) as t:
        rows = len(t)
        part = f"max:{field.upper()}"
        entry = _trusted(account_dir, table, part, t, rows, field, "max")
        if entry is None:
            maxes = _fold({}, t, field)   # 播种：整表（连软删行）
        else:
            mark, maxes = entry
            maxes = _fold(maxes, (t[i] for i in range(mark, rows)), field)   # 只读水位之后新增的行
        seq = max(0, maxes.get(head, 0))
        live = cdx_lookup.find_prefix(account_dir, table, field, head, deleted=False)
        if live:
            seq = max(seq, scan_max(cdx_lookup.records(t, live, live=True), head, field))
        _save(account_dir, table, part, {"rows": rows, "tail": _tail(t, rows, field), "max": maxes})
    for value in pending:
        value = str(value or "").strip()
        if value.startswith(head):
            try:
                seq = max(seq, int(value[len(head):]))
            except ValueError:
                continue
    return seq


def next_number(account_dir, table: str, head: str, *, field: str = "DOCNUM", opened=None,
                pending: Iterable[str] = (), width: int = 3) -> str:
    """下一个号 = ``head`` + (:func:`max_used` + 1，补零到 ``width`` 位)。``opened``：调用方已打开的这张表（只读即可），没给自己开。"""
    return f"{head}{max_used(account_dir, table, head, field=field, opened=opened, pending=pending) + 1:0{width}d}"


# ── 新增段收集 ──────────────────────────────────────────────────────────────────────────────────────


def collect(account_dir, table: str, part: str, pick: Callable[[object], Iterable[str]], *, field: str,
            opened=None, seed: Optional[Callable[[], Iterable[str]]] = None) -> Set[str]:
    """``pick(行)`` 认出的值的集合（行连软删行一起交给 ``pick``，要不要软删行由它定）。文件里存这个集合，之后只读水位之后的新增行。

    ``part``：用途名（例 ``"cc"``）；``field``：水位那一行拿来认 PACK 的栏（例 ``"VOUCHER"``）。``seed``：整表重播时用调用方自己的
    整表读法（例：按字节快读），没给用 ``pick`` 逐行读。注意集合只增不减：水位之前的行后来被删 / 改，集合里仍留着当时认出的值。"""
    with _table(account_dir, table, opened) as t:
        rows = len(t)
        key = f"set:{part}"
        entry = _trusted(account_dir, table, key, t, rows, field, "items")
        if entry is None:
            items = set(seed()) if seed is not None else {v for r in t for v in pick(r)}
        else:
            mark, items = entry
            items = set(items)
            for i in range(mark, rows):
                items.update(pick(t[i]))
        items = {str(v) for v in items}
        _save(account_dir, table, key, {"rows": rows, "tail": _tail(t, rows, field), "items": sorted(items)})
    return items


# ── 文件 ─────────────────────────────────────────────────────────────────────────────────────────


def _value(record, field: str) -> str:
    return str(record[field] or "").strip()


def _tail(table, rows: int, field: str) -> str:
    return _value(table[rows - 1], field) if rows else ""


def _fold(maxes: Dict[str, int], rows, field: str) -> Dict[str, int]:
    """把这些行（连软删行）里我方格式的号并进 ``{「前缀+日期-」: 最大序号}``；拆法与 :func:`scan_max` 的前缀判断逐字一致。"""
    for r in rows:
        value = _value(r, field)
        for i, ch in enumerate(value):
            if ch != "-" or not _HEAD.match(value[: i + 1]):
                continue
            try:
                seq = int(value[i + 1:])
            except ValueError:
                continue
            if seq > maxes.get(value[: i + 1], 0):
                maxes[value[: i + 1]] = seq
    return maxes


def _load(account_dir) -> Optional[dict]:
    try:
        data = json.loads((Path(account_dir) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("v") != VERSION or not isinstance(data.get("tables"), dict):
        return None
    if not all(isinstance(v, dict) for v in data["tables"].values()):
        return None
    return data


def _trusted(account_dir, table: str, key: str, opened, rows: int, field: str, kind: str):
    """水位还可信 → (水位, 内容)；不可信 → ``None``（整表重播）。"""
    data = _load(account_dir)
    entry = (data["tables"].get(table) or {}).get(key) if data else None
    if not isinstance(entry, dict):
        return None
    mark, tail, body = entry.get("rows"), entry.get("tail"), entry.get(kind)
    if not isinstance(mark, int) or isinstance(mark, bool) or not isinstance(tail, str) or not 0 <= mark <= rows:
        return None
    if kind == "max":
        if not isinstance(body, dict) or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
                                                 for k, v in body.items()):
            return None
        body = dict(body)
    elif not isinstance(body, list) or not all(isinstance(v, str) for v in body):
        return None
    if _tail(opened, mark, field) != tail:   # PACK 后又追加：行数没少，但水位那一行换了
        return None
    return mark, body


def _save(account_dir, table: str, key: str, entry: dict) -> None:
    folder = Path(account_dir)
    data = _load(folder) or {"v": VERSION, "tables": {}}
    data["tables"].setdefault(table, {})[key] = entry
    try:
        fd, tmp = tempfile.mkstemp(prefix=".docno-", dir=str(folder))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, folder / FILE)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        log.warning("[docno] %s %s watermark not saved (the next call reads more rows): %s", table, key, e)


class _table:
    """调用方给了打开的表就用它（不关）；没给按只读打开、用完关。"""

    def __init__(self, account_dir, name: str, opened):
        self._opened, self._own = opened, None
        self._path = Path(account_dir) / f"{name}.DBF"

    def __enter__(self):
        if self._opened is not None:
            return self._opened
        self._own = dbf.Table(str(self._path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        self._own.open(dbf.READ_ONLY)
        return self._own

    def __exit__(self, *exc):
        if self._own is not None:
            self._own.close()
        return False


__all__ = ["FILE", "collect", "max_used", "next_number", "scan_max"]
