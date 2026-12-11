# -*- coding: utf-8 -*-
"""发号水位（12-04 主会话方案 F）：账套目录里的 ``PEARNLY.DOCNO`` 记着每张表读到第几行（水位），之后只读水位之后新增的行。

真账套的 DOCNUM / VOUCHER 标签全带 ``FOR .NOT.DELETED()``，按索引拿不到软删行；而发号必须连软删行算（删掉的号在会计手上、打印件上
仍是用过的号）。以前每张单整表扫一遍（大账套进货一笔读几百 MB），现在：

- :func:`next_number` —— 「前缀+佛历日期-序号」取下一个号（ARTRN / APTRN / STTRN 的 DOCNUM、GLJNL 的 VOUCHER）：水位之前的最大号
  从文件取，水位之后的新增行（连软删行）现读并进去，再与索引里未删行的最大号（``cdx_lookup.find_prefix``）取大 +1。
- :func:`counter_number` —— Express 计数器出号（ISRUN 的下一个号，收款 RE、库存单 / 调拨原生流水号 OU0000002 这类）判占用：候选号只会
  ≥ 当前计数器，文件只记「编号 ≥ 记录时计数器」的号（连软删行，通常很少）；占用 = 文件里的 ∪ 水位后新增段 ∪ 索引里未删行命中。
  计数器比上次记录时小（有人手工调回）→ 不信文件、整表重播。
- :func:`collect` —— 通用的「从水位之后的新增段收集」：调用方给一个从行里认值的函数（例：``dbf_refund`` 认退货单的原单号），
  文件里存认出的值集合，之后只读新增段。集合要整份读写，只给认出的值很少的用途（会随写单一直涨的，例「CC 写过的全部凭证」，改按需查）。
- :func:`collect_since` —— 带日期的新增段收集（12-11，退货判重 ``dbf_refund.existing``）：同取号段的有界做法，只记日期 ≥ ``since`` 的值，
  超过 MAX_ITEMS 从最早的日期整天丢、``since`` 后移；早于 ``since`` 的日期由调用方整表读（标准答案）。

文件里只有盘上已有行的事实，不含这次要发的号，所以一张单写成、撤回、失败都不用回头改它。每个用途各自一个水位（同一张表的
取号与收集各记各的，互不拖累）。水位不可信 → 整表重播一次：文件没有 / 坏 / 版本不符 / 行数比水位少 / 水位那一行的值换了（PACK、ZAP）。

写回用临时文件 + 替换，在 PEARNLY.LCK 第 2 个字节的字节锁里（与账套写者锁的第 1 个字节互不相挡，读路径锁外也能写）锁内重读、只换自己
用途的段，两台 CC 同时写不互相盖掉；锁不到只是这次不写（下次多读几行），不会发重号。文件大小与历史长度无关：取号段只管近两年的日期、
最多 MAX_HEADS 个，集合段超过 MAX_ITEMS 不记；旧版 / 超量的段读到即裁（:func:`_migrate`）。
写不了（只读共享等）只记日志、照常出结果。

已知极端（记在任务记录与已知问题）：Express 把水位之前的某一行**原地**改成我方格式的号、再把它删掉 —— 这个号不在文件里、也不在
未删行索引里，会再发一次。Express 原生不会改单号再删（改号只发生在未删行上，未删行由索引兜住），只有手工改库才会出现。

带日期的收集（:func:`collect_since`，退货判重）的既有边界：值按行号记、判的时候按行号读现值，所以水位之前的行在 Express 里被改了单号、
金额、日期、被软删都按现值判（与整表读一致）；认不出的只有两种手工改库式的改法——(1) 原单号与参考号**两个**都被原地改成这次的值
（等于手工造一张我方单，退货判重自 12-04 起的边界）；(2) 水位之前、当时日期早于 ``since``（没记进文件）的老退货单被原地改成
``since`` 之后的日期且原单号或参考号正是这次的。Express 原生改单不改这两个号到别的单上，正常录入不会出现。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
import threading
import time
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

# 文件大小与历史长度无关（12-04 提速验收）：
# - 取号（max:*）只记日期在「今天往前 WINDOW_DAYS 天」之后的「前缀+日期-」（``since`` 记从哪天起是全的），最多 MAX_HEADS 个（超了从
#   最早的日期整天整天地丢，``since`` 跟着往后挪）；更早日期的号被请求时整表扫（标准答案），不写回。
# - 计数器出号（run:*）只记 ≥ 计数器的号，超过 MAX_ITEMS 个不记（下次整表重播）；新增段收集（set:*）同上。
WINDOW_DAYS = 740
MAX_HEADS = 4000
MAX_ITEMS = 2000
LOCK_SECONDS = 3.0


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


@S.purpose("docno")
def max_used(account_dir, table: str, head: str, *, field: str = "DOCNUM", opened=None,
             pending: Iterable[str] = ()) -> int:
    """``head``（「前缀+佛历日期-」）用过的最大序号，连软删行；``pending``：本单记在记录器里、还没落盘的号。结论与整表扫一致。"""
    with _table(account_dir, table, opened) as t:
        if not _HEAD.match(head):   # 不是「…6 位日期-」的号文件里不记：整表扫（标准答案）
            seq = scan_max(S.field_rows(t, [field]), head, field)
            return max([seq, *(_pending_seq(v, head) for v in pending)])
        rows = len(t)
        part = f"max:{field.upper()}"
        data = _load(account_dir)
        entry = _trusted(data, table, part, t, rows, field, "max")
        since = max(_window(), entry[2] if entry is not None else 0)
        if _day(head) < since:   # 文件不管这么早的日期：整表扫（标准答案），不写回
            return max([scan_max(S.field_rows(t, [field]), head, field), *(_pending_seq(v, head) for v in pending)])
        if entry is None:
            maxes = _fold({}, S.field_rows(t, [field]), field, since)   # 播种：整表（连软删行），按栏快读
        else:
            mark, maxes, _since = entry
            maxes = _fold(maxes, S.field_rows(t, [field], start=mark, stop=rows), field, since)   # 只读水位之后新增的行
        seq = max(0, maxes.get(head, 0))
        maxes, since = _trim(maxes, since)
        live = cdx_lookup.find_prefix(account_dir, table, field, head, deleted=False)
        # 水位之前被原地改成这个号的未删行：按索引找；用不了索引（没有 runner / 缺标签）整表未删行兜底
        seq = max(seq, scan_max(S.field_rows(t, [field], live_only=True) if live is None
                                else cdx_lookup.records(t, live, live=True), head, field))
        _save(account_dir, data, table, part, {"rows": rows, "tail": _tail(t, rows, field), "since": since, "max": maxes})
    return max([seq, *(_pending_seq(v, head) for v in pending)])


def _pending_seq(value, head: str) -> int:
    value = str(value or "").strip()
    if not value.startswith(head):
        return 0
    try:
        return int(value[len(head):])
    except ValueError:
        return 0


def next_number(account_dir, table: str, head: str, *, field: str = "DOCNUM", opened=None,
                pending: Iterable[str] = (), width: int = 3) -> str:
    """下一个号 = ``head`` + (:func:`max_used` + 1，补零到 ``width`` 位)。``opened``：调用方已打开的这张表（只读即可），没给自己开。
    正在记录（``shared_write.recording``）时把这个号记成「本单号唯一」（:func:`_claim`）。"""
    since = _since(account_dir, table, opened)
    number = f"{head}{max_used(account_dir, table, head, field=field, opened=opened, pending=pending) + 1:0{width}d}"
    _claim(account_dir, table, field, number, since)
    return number


def _since(account_dir, table: str, opened) -> Optional[int]:
    """取号前这张表的行数（只读表头；调用方给的已打开表按它看到的行数，取较小的）：之后新追加的行由「本单号唯一」核。"""
    from . import shared_write

    counts = [n for n in (shared_write.row_count(account_dir, table), len(opened) if opened is not None else None)
              if n is not None]
    return min(counts) if counts else None


def _claim(account_dir, table: str, field: str, number: str, since: Optional[int]) -> None:
    """取到的号记进正在记录的写入（``shared_write.Unique``，12-04 撞号）：runner 在最终持锁段、写完读回各核一次取号之后别人新追加的
    行里没有同号，有就撤回、稍后重写时重新取号——取到的号只是这一次尝试的提示，不跨尝试沿用。不在记录期间（收款自己拼清单）
    由调用方自己加。"""
    from . import shared_write

    rec = shared_write.current()
    if rec is None or since is None or not shared_write._same_dir(rec.account_dir, account_dir):
        return
    rec.unique(table, field, number, since)


# ── 计数器出号判占用 ─────────────────────────────────────────────────────────────────────────────────


def _run_number(value: str, prefix: str) -> Optional[int]:
    """``prefix`` + 一段数字 → 那段数字的值；不是这种号回 ``None``。"""
    if not value.startswith(prefix):
        return None
    rest = value[len(prefix):]
    return int(rest) if rest.isascii() and rest.isdigit() else None


def counter_number(account_dir, table: str, prefix: str, current: str, *, field: str = "DOCNUM", opened=None,
                   fits: Callable[[str], bool] = lambda _number: True, batch: int = 20, limit: int = 10000):
    """计数器出号：从 ``prefix + current`` 起往后找第一个账套里没用过的号（连软删行，号用过就是用过了）→ (本张单号, 写完后计数器该记的
    下一个号)；``limit`` 个都用过了或号放不下（``fits`` 不认）回 ``None``（调用方按自己的错误码拒写）。结论与整表读一致。

    ``current``：计数器（ISRUN.DOCNUM）现值，全是数字，宽度照它补零。占用 = 文件里记的「编号 ≥ 记录时计数器」的号 ∪ 水位之后新增行里
    这个前缀的号（连软删行）∪ 索引里未删行命中（``cdx_lookup.find_many``，兜住 Express 原地改号）。我们撤回留下的删除行在新增段里；
    Express 作废的低号永远低于计数器，不影响候选号。"""
    found = _counter_number(account_dir, table, prefix, current, field=field, opened=opened, fits=fits, batch=batch,
                            limit=limit, since=_since(account_dir, table, opened))
    return found


@S.purpose("docno")
def _counter_number(account_dir, table: str, prefix: str, current: str, *, field: str, opened, fits, batch: int,
                    limit: int, since: Optional[int]):
    width, number = len(current), int(current)
    key = f"run:{field.upper()}:{prefix}"
    with _table(account_dir, table, opened) as t:
        rows = len(t)
        data = _load(account_dir)
        entry = _trusted(data, table, key, t, rows, field, "run")
        if entry is None or entry[2] > number:   # 没有 / 坏 / PACK / 计数器被调回：整表重播
            source = S.field_rows(t, [field])   # 整表重播（连软删行），按栏快读
            used: Set[str] = set()
        else:
            mark, items, _floor = entry
            source = S.field_rows(t, [field], start=mark, stop=rows)
            used = set(items)
        for r in source:
            value = _value(r, field)
            if _run_number(value, prefix) is not None:
                used.add(value)
        used = {v for v in used if _run_number(v, prefix) is not None and _run_number(v, prefix) >= number}   # 低于计数器的号不会再是候选
        if len(used) <= MAX_ITEMS:
            _save(account_dir, data, table, key, {"rows": rows, "tail": _tail(t, rows, field), "floor": number, "items": sorted(used)})
        live_all: Optional[Set[str]] = None
        for _ in range(max(1, limit // batch)):
            candidates = []
            for step in range(batch):
                docnum = f"{prefix}{str(number + step).zfill(width)}"
                if not fits(docnum):
                    break
                candidates.append(docnum)
            if not candidates:
                return None
            taken = used & set(candidates)
            live = cdx_lookup.find_many(account_dir, table, field, candidates, deleted=False, whole_on_miss=False)
            if live is None:   # 用不了索引（没有 runner / 缺标签）：整表未删行兜底（只读一次）
                if live_all is None:
                    live_all = {_value(r, field) for r in S.field_rows(t, [field], live_only=True)}
                taken |= live_all & set(candidates)
            else:
                taken |= {_value(r, field) for r in cdx_lookup.records(t, [n for hits in live.values() for n in hits])}
            for offset, docnum in enumerate(candidates):
                if docnum not in taken:
                    _claim(account_dir, table, field, docnum, since)
                    return docnum, str(number + offset + 1).zfill(width)
            number += len(candidates)
    return None


# ── 新增段收集 ──────────────────────────────────────────────────────────────────────────────────────


@S.purpose("docno")
def collect(account_dir, table: str, part: str, pick: Callable[[object], Iterable[str]], *, field: str,
            opened=None, seed: Optional[Callable[[], Iterable[str]]] = None) -> Set[str]:
    """``pick(行)`` 认出的值的集合（行连软删行一起交给 ``pick``，要不要软删行由它定）。文件里存这个集合，之后只读水位之后的新增行。

    ``part``：用途名（例 ``"refund-sr"``）；``field``：水位那一行拿来认 PACK 的栏（例 ``"VOUCHER"``）。``seed``：整表重播时用调用方自己的
    整表读法（例：按字节快读），没给用 ``pick`` 逐行读。注意集合只增不减：水位之前的行后来被删 / 改，集合里仍留着当时认出的值。"""
    with _table(account_dir, table, opened) as t:
        rows = len(t)
        key = f"set:{part}"
        data = _load(account_dir)
        entry = _trusted(data, table, key, t, rows, field, "items")
        if entry is None:
            items = set(seed()) if seed is not None else {v for r in S.all_rows(t) for v in pick(r)}   # 没给快读法：大表照样计数（12-10）
        else:
            mark, items = entry
            items = set(items)
            for i in range(mark, rows):
                items.update(pick(t[i]))
        items = {str(v) for v in items}
        if len(items) <= MAX_ITEMS:   # 超了不记（下次整表重播），文件不随它涨
            _save(account_dir, data, table, key, {"rows": rows, "tail": _tail(t, rows, field), "items": sorted(items)})
    return items


@S.purpose("docno")
def collect_since(account_dir, table: str, part: str, rows_from: Callable[[object, int], Iterable], *, field: str,
                  opened=None):
    """带日期的新增段收集 → (认出的值集合, ``since``)：集合里只有日期 ≥ ``since`` 的值（公历 ``YYYYMMDD`` 整数），比 ``since`` 早的日期
    文件不管，调用方遇到就整表读（标准答案）。

    ``rows_from(表, 起始行)``：从这一行读到表尾，产出 ``(值, 日期)``（日期空记 0，连软删行，由它定要不要），第一次 / PACK 后从 0 起
    （整表播种，调用方用按栏块读），之后从水位起只读新增行。``since`` 初始 = 今天往前 :data:`WINDOW_DAYS` 天；值超过 :data:`MAX_ITEMS`
    个时从最早的日期整天丢、``since`` 后移（同取号段 :func:`_trim`），文件大小与历史长度无关。集合只增不减（水位之前的行后来被删 / 改，
    集合里仍留着当时认出的值，调用方按行号读现值再判）。"""
    with _table(account_dir, table, opened) as t:
        rows = len(t)
        key = f"dated:{part}"
        data = _load(account_dir)
        entry = _trusted(data, table, key, t, rows, field, "dated")
        since = _window_ad()
        if entry is None:
            items: Dict[str, int] = {}
            start = 0                       # 播种：整表（连软删行）
        else:
            start, items, old_since = entry
            since = max(since, old_since)   # 只读水位之后新增的行
        for value, day in rows_from(t, start):
            value = str(value)
            if day >= since and day >= items.get(value, 0):
                items[value] = day
        items, since = _trim_days(items, since)
        _save(account_dir, data, table, key, {"rows": rows, "tail": _tail(t, rows, field), "since": since, "items": items})
    return set(items), since


def _window_ad() -> int:
    """带日期的收集管的最早日期（公历 ``YYYYMMDD``）：今天往前 :data:`WINDOW_DAYS` 天。"""
    day = _today() - dt.timedelta(days=WINDOW_DAYS)
    return day.year * 10000 + day.month * 100 + day.day


def _trim_days(items: Dict[str, int], since: int):
    """丢掉日期早于 ``since`` 的值；超过 :data:`MAX_ITEMS` 个时从最早的日期整天丢、``since`` 挪到留下的最早一天 → (items, since)。"""
    items = {value: day for value, day in items.items() if day >= since}
    if len(items) > MAX_ITEMS:
        per_day: Dict[int, int] = {}
        for day in items.values():
            per_day[day] = per_day.get(day, 0) + 1
        days = sorted(per_day, reverse=True)
        kept, count = days[0], 0   # 最近一天总留着（一天就超上限时宁可超一点，也不让 since 越过今天、之后每次都整表读）
        for day in days:
            if count + per_day[day] > MAX_ITEMS:
                break
            count, kept = count + per_day[day], day
        since = kept
        items = {value: day for value, day in items.items() if day >= since}
    return items, since


# ── 通用水位（别的用途按行数续读，例：写后核对 Express 同时存的凭证） ───────────────────────────────────────────


def mark(account_dir, table: str, part: str, opened, field: str) -> Optional[dict]:
    """``part`` 这个用途上次记下的内容（含 ``rows`` 水位）；文件没有 / 坏 / 行数比水位少 / 水位那一行换了（PACK）回 None。"""
    data = _load(account_dir)
    entry = (data["tables"].get(table) or {}).get(f"use:{part}") if data else None
    if not isinstance(entry, dict):
        return None
    rows, tail = entry.get("rows"), entry.get("tail")
    if not isinstance(rows, int) or isinstance(rows, bool) or not isinstance(tail, str) or not 0 <= rows <= len(opened):
        return None
    return entry if _tail(opened, rows, field) == tail else None


def keep(account_dir, table: str, part: str, opened, field: str, rows: int, **content) -> None:
    """记下 ``part`` 这个用途读到第 ``rows`` 行（连同 ``content``）；写不了只记日志。"""
    _save(account_dir, _load(account_dir), table, f"use:{part}", {"rows": rows, "tail": _tail(opened, rows, field), **content})


# ── 文件 ─────────────────────────────────────────────────────────────────────────────────────────


def _value(record, field: str) -> str:
    return str(record[field] or "").strip()


def _tail(table, rows: int, field: str) -> str:
    return _value(table[rows - 1], field) if rows else ""


def _fold(maxes: Dict[str, int], rows, field: str, since: int = 0) -> Dict[str, int]:
    """把这些行（连软删行）里我方格式的号并进 ``{「前缀+日期-」: 最大序号}``；拆法与 :func:`scan_max` 的前缀判断逐字一致。
    日期早于 ``since``（:func:`_day`）的不记。"""
    for r in rows:
        value = _value(r, field)
        for i, ch in enumerate(value):
            if ch != "-" or not _HEAD.match(value[: i + 1]) or _day(value[: i + 1]) < since:
                continue
            try:
                seq = int(value[i + 1:])
            except ValueError:
                continue
            if seq > maxes.get(value[: i + 1], 0):
                maxes[value[: i + 1]] = seq
    return maxes


# 不再存的用途（12-04 提速验收：``GLJNL`` 的 ``set:cc`` 是「CC 写过的全部凭证号」，随 CC 写的凭证一直涨，BIGB 上 12.5 MB 每次整份
# 读写；改由 ``writer_id.cc_written`` 按需查凭证头）
_RETIRED = (("GLJNL", "set:cc"),
            # 12-11：退货判重改按日期有界（``dated:refund-sr``）；旧的 ``set:refund-sr`` 大账套超上限从不写回，存量的读到即删
            ("ARTRN", "set:refund-sr"))
_DROPPED = "_dropped"   # 只在内存里：这次读到的文件带着已不用的段，写回时即使本用途没变也要写


def _day(head: str) -> int:
    """「…YYMMDD-」→ 可比大小的日期（佛历年；两位年 50–99 记 25xx、00–49 记 26xx）。只当排序 / 窗口用，判据不靠它。"""
    digits = head[-7:-1]
    yy, mm, dd = int(digits[:2]), int(digits[2:4]), int(digits[4:6])
    return ((2500 if yy >= 50 else 2600) + yy) * 10000 + mm * 100 + dd


def _today() -> dt.date:
    return dt.date.today()


def _window() -> int:
    """取号文件管的最早日期：今天往前 :data:`WINDOW_DAYS` 天（约两个会计年度）。"""
    day = _today() - dt.timedelta(days=WINDOW_DAYS)
    return (day.year + 543) * 10000 + day.month * 100 + day.day


def _trim(maxes: Dict[str, int], since: int):
    """丢掉早于 ``since`` 的「前缀+日期-」；超过 :data:`MAX_HEADS` 个时从最早的日期整天丢、``since`` 跟着挪 → (maxes, since)。"""
    maxes = {head: seq for head, seq in maxes.items() if _day(head) >= since}
    if len(maxes) > MAX_HEADS:
        days = sorted({_day(head) for head in maxes}, reverse=True)
        kept, count = days[0], 0
        per_day: Dict[int, int] = {}
        for head in maxes:
            per_day[_day(head)] = per_day.get(_day(head), 0) + 1
        for day in days:
            if count + per_day[day] > MAX_HEADS:
                break
            count, kept = count + per_day[day], day
        since = days[0] + 1 if count == 0 else kept
        maxes = {head: seq for head, seq in maxes.items() if _day(head) >= since}
    return maxes, since


def _migrate(data: dict) -> bool:
    """旧版 / 超量的段读到时就地裁剪（不报错）：去掉不再存的用途，取号段按窗口与上限裁，超量的集合段丢掉（下次整表重播）。
    改了回 True（写回时整份重写一次）。"""
    changed = False
    for table, key in _RETIRED:
        if (data["tables"].get(table) or {}).pop(key, None) is not None:
            changed = True
    window = _window()
    for parts in data["tables"].values():
        for key in list(parts):
            entry = parts[key]
            if not isinstance(entry, dict):
                continue
            if key.startswith("max:") and isinstance(entry.get("max"), dict):
                old_since = entry.get("since", 0)
                if not isinstance(old_since, int) or isinstance(old_since, bool):
                    parts.pop(key)
                    changed = True
                    continue
                try:
                    maxes, since = _trim(entry["max"], max(window, old_since))
                except (TypeError, ValueError):
                    parts.pop(key)
                    changed = True
                    continue
                if maxes != entry["max"] or since != old_since:
                    entry["max"], entry["since"] = maxes, since
                    changed = True
            elif key.startswith("dated:") and isinstance(entry.get("items"), dict):
                old_since = entry.get("since", 0)
                try:
                    items, since = _trim_days(entry["items"], max(_window_ad(), old_since))
                except (TypeError, ValueError):
                    parts.pop(key)
                    changed = True
                    continue
                if items != entry["items"] or since != old_since:
                    entry["items"], entry["since"] = items, since
                    changed = True
            elif (key.startswith("run:") or key.startswith("set:")) and isinstance(entry.get("items"), list) \
                    and len(entry["items"]) > MAX_ITEMS:
                parts.pop(key)
                changed = True
    return changed


def _load(account_dir) -> Optional[dict]:
    try:
        data = json.loads((Path(account_dir) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("v") != VERSION or not isinstance(data.get("tables"), dict):
        return None
    if not all(isinstance(v, dict) for v in data["tables"].values()):
        return None
    if _migrate(data):   # 旧版 / 超量的段：读到即裁，下一次写回时整份重写
        data[_DROPPED] = True
    return data


def _trusted(data: Optional[dict], table: str, key: str, opened, rows: int, field: str, kind: str):
    """水位还可信 → (水位, 内容)；不可信 → ``None``（整表重播）。``data``：:func:`_load` 读到的整份文件（每次调用只读一次）。"""
    entry = (data["tables"].get(table) or {}).get(key) if data else None
    if not isinstance(entry, dict):
        return None
    mark, tail, body = entry.get("rows"), entry.get("tail"), entry.get("items" if kind in ("run", "dated") else kind)
    if not isinstance(mark, int) or isinstance(mark, bool) or not isinstance(tail, str) or not 0 <= mark <= rows:
        return None
    if kind == "dated":
        since = entry.get("since")
        if not isinstance(since, int) or isinstance(since, bool) or not isinstance(body, dict) \
                or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in body.items()):
            return None
        if _tail(opened, mark, field) != tail:
            return None
        return (mark, dict(body), since)
    if kind == "max":
        if not isinstance(body, dict) or not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
                                                 for k, v in body.items()):
            return None
        body = dict(body)
    elif not isinstance(body, list) or not all(isinstance(v, str) for v in body):
        return None
    if kind == "run":
        floor = entry.get("floor")
        if not isinstance(floor, int) or isinstance(floor, bool):
            return None
    if _tail(opened, mark, field) != tail:   # PACK 后又追加：行数没少，但水位那一行换了
        return None
    if kind == "max":
        since = entry.get("since", 0)
        return (mark, body, since if isinstance(since, int) and not isinstance(since, bool) else 0)
    return (mark, body, entry["floor"]) if kind == "run" else (mark, body)


def _save(account_dir, data: Optional[dict], table: str, key: str, entry: dict) -> None:
    """把这个用途的新水位写回（``data``：这次调用开头读到的整份文件）；和文件里已有的一样就不写（读路径不白写账套目录）。

    靠什么锁：写回在 :func:`_locked` 里——账套目录 ``PEARNLY.LCK`` 的第 2 个字节（字节锁，经 SMB 对别的电脑同样有效；第 1 个字节是
    账套写者锁 ``account_write_lock.held``，互不相挡，所以持不持写者锁都能写）+ 本进程内的线程锁。锁内重读一次文件、只换这个用途的段
    再写回，别的用途刚写的段不会被盖掉。锁不到（3 秒）就不写，只记日志（下次多读几行，不会发重号）。"""
    folder = Path(account_dir)
    dropped = bool(data.pop(_DROPPED, False)) if data is not None else False
    if data is not None and not dropped and (data["tables"].get(table) or {}).get(key) == entry:
        return
    try:
        with _locked(folder):
            fresh = _load(folder)
            if fresh is not None and not fresh.pop(_DROPPED, False) and (fresh["tables"].get(table) or {}).get(key) == entry:
                return
            fresh = fresh if fresh is not None else {"v": VERSION, "tables": {}}
            fresh.pop(_DROPPED, None)
            fresh["tables"].setdefault(table, {})[key] = entry
            fd, tmp = tempfile.mkstemp(prefix=".docno-", dir=str(folder))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(fresh, f, ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp, folder / FILE)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
    except (OSError, TimeoutError) as e:
        log.warning("[docno] %s %s watermark not saved (the next call reads more rows): %s", table, key, e)


_THREADS = threading.Lock()
_LOCK_FILE = "PEARNLY.LCK"   # 同 ``account_write_lock.LOCK_NAME``；那边锁第 1 个字节，这里锁第 2 个


class _locked:
    """独占 ``PEARNLY.DOCNO`` 的读改写：本进程的线程锁 + ``PEARNLY.LCK`` 第 2 个字节的字节锁（Windows，别的电脑、别的进程；开发机锁目录）。"""

    def __init__(self, folder: Path):
        self._folder, self._fd = folder, None

    def __enter__(self):
        deadline = time.monotonic() + LOCK_SECONDS
        if not _THREADS.acquire(timeout=LOCK_SECONDS):
            raise TimeoutError("docno lock (thread)")
        try:
            # Windows：PEARNLY.LCK 第 2 个字节；其它系统（开发 / 测试）flock 与写者锁的 flock 会互相挡，改锁账套目录本身
            self._fd = (os.open(str(self._folder / _LOCK_FILE), os.O_RDWR | os.O_CREAT, 0o666) if os.name == "nt"
                        else os.open(str(self._folder), os.O_RDONLY))
            while True:
                try:
                    _byte_lock(self._fd, True)
                    return self
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("docno lock (file)") from None
                    time.sleep(0.02)
        except BaseException:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            _THREADS.release()
            raise

    def __exit__(self, *exc):
        try:
            _byte_lock(self._fd, False)
        except OSError:
            pass
        finally:
            os.close(self._fd)
            self._fd = None
            _THREADS.release()
        return False


def _byte_lock(fd: int, take: bool) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, 1, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK if take else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, (fcntl.LOCK_EX | fcntl.LOCK_NB) if take else fcntl.LOCK_UN)


class _table:
    """调用方给了打开的表就用它（不关）；没给按只读打开、用完关。"""

    def __init__(self, account_dir, name: str, opened):
        self._opened, self._own = opened, None
        self._path = Path(account_dir) / f"{name}.DBF"

    def __enter__(self):
        if self._opened is not None:
            return self._opened
        self._own = S.Table(str(self._path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        self._own.open(dbf.READ_ONLY)
        return self._own

    def __exit__(self, *exc):
        if self._own is not None:
            self._own.close()
        return False


__all__ = ["FILE", "collect", "collect_since", "counter_number", "keep", "mark", "max_used", "next_number", "scan_max"]
