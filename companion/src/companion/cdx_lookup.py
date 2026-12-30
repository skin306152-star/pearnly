# -*- coding: utf-8 -*-
"""按 Express 的 CDX 索引找行号（写前检查只读要的几行，12-03 NLT；评估 ``docs/work/2026-12-03-nlt-shared-write.md``）。

以前检查、生成清单、读回都用 Python ``dbf`` 库逐行整表读：网络盘 5–8 MB/s 上一笔收款要整表读 ARTRN 6 次、GLJNLIT 1 次……
现在交给随包 runner 的 ``ROWS``（共享只读）按索引 SEEK，回行号；取值仍用 ``dbf`` 库按行号读那一行（``table[行号 - 1]``，只读那一行），
所以拿到的值与整表读完全一样，调用方原来的过滤条件一字不改。

找不到合适的标签（键表达式就是这个字段、或以「字段+」开头、没有筛选条件）、没有 runner、runner 出错 → 回 ``None``，调用方照旧整表读，
并记一行日志（整表读的实现保留：开发 / 测试的合成表没有 Express CDX，回归里也拿它当标准答案）。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import dbf

from . import cdx_reindex
from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

TIMEOUT_SECONDS = 120

# 退回整表读的次数（「表.栏@调用模块」→ 次数）：调用方拿到 None 就整表读，这里记一笔；回归与极端对比按单统计，目标每张 0 次（12-06）。
# 以前的提速验收只比新旧写出来的字节，退回整表读结果照样一样、测不出慢，这个计数就是补那个洞。
WHOLE_READS: Dict[str, int] = {}
# 本来就该整表读的两类（不算失败）：发号查重（docno：索引不含软删行，用过的号连软删行都不能再用）、补齐查漏（express_repair：
# 只在有嫌疑时确认整表确实没有，查不到是常态）。
EXPECTED_WHOLE = ("docno", "express_repair")


# 一次补查前导空格变体最多这么多个键：超了说明这批里本来就查不到的值很多（例：拿全部科目码去 STCRD 找），补查要在 CDX 读锁里 SEEK
# 几千次，Express 抢这个锁只试一次（12-04 -120 / 丢分录）；超了按一次整表读处理（计数），不在锁里扫
MAX_SPACED = 400
_WHOLE_LOCK = threading.Lock()


def _whole(table: str, field: str, account_dir=None) -> None:
    if account_dir is not None:   # 小表（配置表这类）整读只是几次往返，不算违规（同 dbf_schema.SMALL_TABLE_BYTES）
        try:
            if os.path.getsize(Path(account_dir) / f"{table}.DBF") <= S.SMALL_TABLE_BYTES:
                return
        except OSError:
            pass

    frame, caller = sys._getframe(1), "?"
    while frame is not None:
        name = frame.f_globals.get("__name__", "")
        if not name.endswith("cdx_lookup"):
            caller = name.rsplit(".", 1)[-1]
            break
        frame = frame.f_back
    key = f"{table.upper()}.{field.upper()}@{caller}"
    with _WHOLE_LOCK:
        WHOLE_READS[key] = WHOLE_READS.get(key, 0) + 1


def unexpected_whole_reads(counts: Optional[Dict[str, int]] = None) -> Dict[str, int]:
    """不在白名单（``EXPECTED_WHOLE``）里的整表读次数，连同大表逐行扫（``dbf_schema.unexpected_scans``，记成「逐行扫 表@模块」→
    字节数）：回归按单判失败用。小表（≤ ``dbf_schema.SMALL_TABLE_BYTES``）不记。"""
    counts = WHOLE_READS if counts is None else counts
    out = {k: v for k, v in counts.items() if v and k.rsplit("@", 1)[-1] not in EXPECTED_WHOLE}
    if counts is WHOLE_READS:
        out.update({f"逐行扫 {k}": v for k, v in S.unexpected_scans().items()})
    return out


def _widths(account_dir: Path, table: str) -> Dict[str, int]:
    t = S.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        return {name.upper(): int(t.field_info(name)[1]) for name in t.field_names}
    finally:
        t.close()


def _key(value: str, width: int) -> str:
    raw = str(value).encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)[:width]
    return raw.ljust(width, b" ").hex().upper()


# 一张单里逐行处理的写路，每一行都来问这几张表里「这件货在第几行」，一问就要起一次随包程序：200 行的进货单起一两千次、光算就要三分钟（12-31）。
# 写路先用 :func:`expect` 说一声整张单要哪些货，第一次问到时一并问齐，后面的从记下的里取。记下的跟着表文件的大小与修改时间走
# （``S.reuse_file_value``）：别人这中间存了单就重问，写盘即清；不在写单入口里照常每次问。
BATCHED = ("STMAS", "STLOC", "STCRD", "STTRN")


def expect(field: str, values: Iterable[str]) -> None:
    """这张单会用到的值（例：全部行的存货码）。"""
    S.reuse_value(("expected rows", field.upper()), set).update(str(value) for value in values if str(value or "").strip())


FRESH_SECONDS = 1.0   # 记下的行号隔这么久就再看一眼表头行数


def _held(account_dir, table: str, kind: str) -> dict:
    """这张表、这种问法记下的回答。跟着文件的大小与修改时间走之外，每隔 :data:`FRESH_SECONDS` 核一次表头里的行数：网络盘上文件的大小与
    修改时间可能被客户端缓存几秒，别人刚追加的行要看得见（同 ``dbf_schema._file_bytes``）。"""
    path = Path(account_dir) / f"{table}.DBF"
    kept = S.reuse_file_value(path, kind, lambda: {"rows": {}, "count": None, "seen": 0.0})
    now = time.monotonic()
    if now - kept["seen"] >= FRESH_SECONDS:
        try:
            with S.open_raw(path) as handle:
                count = handle.read(8)[4:8]
        except OSError:
            count = None
        if count is None or count != kept["count"]:
            kept["rows"] = {}
        kept.update(count=count, seen=now)
    return kept["rows"]


def not_on_disk(field: str, value: str) -> None:
    """随单新建、刚发的码：盘上还没有它的行，不用去问。"""
    S.reuse_value(("rows not on disk", field.upper()), set).add(str(value))


def find_many(account_dir, table: str, field: str, values: Iterable[str], *,
              deleted: bool = False, whole_on_miss: bool = True,
              prefix: Optional[Tuple[str, str]] = None) -> Optional[Dict[str, List[int]]]:
    """:func:`_find_many`；整张单要用的值先说过的（:func:`expect`），一次问齐记下来。"""
    values = list(dict.fromkeys(str(value) for value in values))
    ask = lambda wanted: _find_many(account_dir, table, field, wanted, deleted=deleted, whole_on_miss=whole_on_miss, prefix=prefix)  # noqa: E731
    if deleted or prefix or table.upper() not in BATCHED or not cdx_reindex.runner_available():
        return ask(values)
    fresh = S.reuse_value(("rows not on disk", field.upper()), set)
    wanted = S.reuse_value(("expected rows", field.upper()), set)
    asked = [value for value in values if value not in fresh]
    if not asked and values:
        return {value: [] for value in values}
    if not whole_on_miss or not wanted.issuperset(asked):
        found = ask(asked)
        return None if found is None else {value: found.get(value, []) for value in values}
    held = _held(account_dir, table, f"rows by {field.upper()}")
    if any(value not in held for value in asked):
        found = find_long(account_dir, table, field, sorted(wanted - fresh - set(held)))
        if found is None:
            return None
        held.update(found)
    return {value: list(held.get(value, ())) for value in values}


def find_long(account_dir, table: str, field: str, values: Iterable[str]) -> Optional[Dict[str, List[int]]]:
    """同 :func:`find_many`，值可以有几千个：先成批问原值，没命中的才小批补查前导空格的写法——每次起程序拿着索引读锁的时间都有上限，也不退回整表读。"""
    values, out = list(dict.fromkeys(str(value) for value in values)), {}
    for at in range(0, len(values), MAX_SPACED):
        found = _find_many(account_dir, table, field, values[at:at + MAX_SPACED], whole_on_miss=False)
        if found is None:
            return None
        out.update(found)
    for part in _parts(account_dir, table, field, [value for value in values if not out[value]]):
        found = _find_many(account_dir, table, field, part) if part else {}
        if found is None:
            return None
        out.update(found)
    return out


def _parts(account_dir, table: str, field: str, values: Sequence[str]) -> List[List[str]]:
    """一次问多少个：全都查不到时要补查的前导空格变体也不超过 :data:`MAX_SPACED`（超了会整表读）。"""
    try:
        width = _widths(Path(account_dir), table).get(field.upper()) or 0
    except Exception:  # noqa: BLE001 —— 交给 _find_many 按原样处理
        return [list(values)]
    out, size = [[]], 0
    for value in values:
        spaced = max(0, width - len(value.encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)))
        if out[-1] and size + spaced > MAX_SPACED:
            out.append([])
            size = 0
        out[-1].append(value)
        size += spaced
    return out


def _find_many(account_dir, table: str, field: str, values: Iterable[str], *,
               deleted: bool = False, whole_on_miss: bool = True,
               prefix: Optional[Tuple[str, str]] = None) -> Optional[Dict[str, List[int]]]:
    """``field`` 等于每个值的行 → ``{值: [行号（1 起，升序）]}``；用不了索引回 ``None``（调用方整表读）。

    ``whole_on_miss``（默认）：有值一行都没命中时，在同一个账套上再按索引补查它的「前导空格」变体（补 1…栏宽−值长 个空格，一次批量查），
    命中就算命中；变体也都没有才算真没有，不整表读。索引按键原样比，调用方整表读按去两头空白比：账套里的码 / 单号带前导空格时（Express
    允许，A层接手7 b62 回归 T8MRR 的存货码「 00139」）原值查不到、变体查得到，盘点 / 调整的结存与仓行不会记错。12-06 极端测试：以前这里
    一没命中就整表读，新物料 / 新对方 / 新单号这种本来就查不到的常态都整表扫大表（客户机隔网就回到老问题）。与整表读唯一的差别是码里
    夹制表符等非空格空白，Express 码里没见过。查不到是常态的调用方（发号查重、补齐查漏）传 ``False``：不补查，查不到即没有。

    Express 自己的标签都带 ``FOR .NOT.DELETED()``（12-03 真账套实测），不含软删行：调用方要连软删行一起看（``deleted=True``，例：判单号
    占没占过）而只有这种标签时回 ``None``，照旧整表读；只看未删行的调用方照用。

    ``prefix``：``(前缀栏, 值)``——这张表没有以 ``field`` 打头的标签、但有「前缀栏+field」的（真账套 ISVAT 只有 ``VATREC+DOCNUM``、
    ``VATREC+REFNUM``，12-06 极端测试：每张单核 ISVAT 都整表读），调用方知道前缀栏的值时按组合键查，键 = 前缀值补位 + 本值补位。"""
    values = list(dict.fromkeys(str(v) for v in values))
    if not values or not cdx_reindex.runner_available():
        return None
    account_dir = Path(account_dir)
    if not (account_dir / f"{table}.CDX").is_file():
        return None
    query, head = field.upper(), ""
    try:
        widths = _widths(account_dir, table)
        width = widths.get(field.upper())
        if width is None:
            _whole(table, field, account_dir)
            return None
        if prefix:
            front = widths.get(str(prefix[0]).upper())
            if front is None:
                _whole(table, field, account_dir)
                return None
            query, head = f"{str(prefix[0]).upper()}+{field.upper()}", _key(prefix[1], front)
        found = _run(account_dir, [(table.upper(), query, head + _key(v, width)) for v in values])
        if found is None and prefix:
            # 没有「前缀栏+本栏」的标签（老账套）：有单栏标签就照旧按单栏查，调用方本来就按前缀栏再过滤
            query, head = field.upper(), ""
            found = _run(account_dir, [(table.upper(), query, _key(v, width)) for v in values])
    except Exception as exc:  # noqa: BLE001 —— 任何问题都退回整表读，只记日志
        log.warning("[cdx-lookup] %s.%s by index failed, reading the whole table: %s", table, query, exc)
        _whole(table, field, account_dir)
        return None
    if found is None:
        log.info("[cdx-lookup] %s has no index on %s, reading the whole table", table, query)
        _whole(table, field, account_dir)
        return None
    hits, live_only = found
    if deleted and live_only:
        log.info("[cdx-lookup] %s index on %s leaves out deleted rows, reading the whole table", table, query)
        _whole(table, field, account_dir)
        return None
    missed = [i for i in range(len(values)) if not hits[i]] if whole_on_miss else []
    if missed:
        spaced = [(i, head + _key(" " * n + values[i], width)) for i in missed
                  for n in range(1, width - len(values[i].encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)) + 1)]
        if len(spaced) > MAX_SPACED:
            log.info("[cdx-lookup] %s.%s: %d leading-space keys to look up, reading the whole table", table, field, len(spaced))
            _whole(table, field, account_dir)
            return None
        if spaced:
            try:
                again = _run(account_dir, [(table.upper(), query, key) for _, key in spaced])
            except Exception as exc:  # noqa: BLE001
                log.warning("[cdx-lookup] %s.%s leading-space lookup failed, reading the whole table: %s", table, field, exc)
                _whole(table, field, account_dir)
                return None
            if again is None or (deleted and again[1]):
                _whole(table, field, account_dir)
                return None
            for (i, _), rows in zip(spaced, again[0]):
                hits[i] = sorted(set(hits[i]) | set(rows))
    return {value: hits[i] for i, value in enumerate(values)}


def find_keys(account_dir, table: str, parts: Sequence[str], values: Iterable[str], where: str) -> Optional[Dict[str, List[Tuple[int, Tuple[str, ...]]]]]:
    """:func:`_find_keys`；整张单要用的值先说过的，一次问齐记下来（同 :func:`find_many`）。"""
    values = list(dict.fromkeys(str(value) for value in values))
    fresh = S.reuse_value(("rows not on disk", parts[0].upper()), set)
    wanted = S.reuse_value(("expected rows", parts[0].upper()), set)
    asked = [value for value in values if value not in fresh]
    if not asked and values:
        return {value: [] for value in values}
    if not cdx_reindex.runner_available() or not wanted.issuperset(asked):
        found = _find_keys(account_dir, table, parts, asked, where)
        return None if found is None else {value: found.get(value, []) for value in values}
    held = _held(account_dir, table, f"keys {'+'.join(parts)} {where}")
    if any(value not in held for value in asked):
        for part in _parts(account_dir, table, parts[0], sorted(wanted - fresh - set(held))):
            found = _find_keys(account_dir, table, parts, part, where)
            if found is None:
                return None
            held.update(found)
    return {value: list(held.get(value, ())) for value in values}


def _find_keys(account_dir, table: str, parts: Sequence[str], values: Iterable[str], where: str) -> Optional[Dict[str, List[Tuple[int, Tuple[str, ...]]]]]:
    """Express 自带的那条键是 ``parts``（各栏，日期写 ``DTOS(栏)``）、筛选条件是 ``where``（去掉空格与括号）的标签里，第一栏等于每个值的行 →
    ``{值: [(行号, (各栏的值)), …]}``（行号升序，值已去两头空白）。键里就有的栏不用再读表，调用方据此只读真要用的几行（12-24 热门存货）。

    没有这条标签、随包程序不认这种查询、出错 → ``None``，调用方照旧按 :func:`find_many` 读（结论相同，只是多读）。原值没命中的照
    :func:`find_many` 补查前导空格变体。"""
    values = list(dict.fromkeys(str(v) for v in values))
    account_dir = Path(account_dir)
    if not values or not cdx_reindex.runner_available() or not (account_dir / f"{table}.CDX").is_file():
        return None
    try:
        widths = _widths(account_dir, table)
        sizes = [8 if part.startswith("DTOS(") else widths[part] for part in parts]
        expression = "+".join(parts)
        found = _run_keys(account_dir, table.upper(), expression, [_key(v, sizes[0]) for v in values], where)
        spaced = [(i, _key(" " * n + v, sizes[0])) for i, v in enumerate(values) if found is not None and not found[i]
                  for n in range(1, sizes[0] - len(v.encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)) + 1)]
        if found is None or len(spaced) > MAX_SPACED:
            return None
        if spaced:
            again = _run_keys(account_dir, table.upper(), expression, [key for _, key in spaced], where)
            if again is None:
                return None
            for (i, _), rows in zip(spaced, again):
                found[i] += rows
    except Exception as exc:  # noqa: BLE001 —— 用不了就让调用方走原来的读法
        log.warning("[cdx-lookup] %s keys by its filtered index failed: %s", table, exc)
        return None

    def split(raw: bytes) -> Tuple[str, ...]:
        out, at = [], 0
        for size in sizes:
            out.append(raw[at:at + size].decode(S.CODEPAGE, errors="replace").strip())
            at += size
        return tuple(out)

    return {value: [(number, split(raw)) for number, raw in sorted(found[i])] for i, value in enumerate(values)}


def _run_keys(account_dir: Path, table: str, expression: str, keys: Sequence[str], where: str) -> Optional[List[List[Tuple[int, bytes]]]]:
    """``ROWS`` 的 ``F`` 查询：每个键 → [(行号, 整条键)]；没有这条标签回 ``None``。末尾多问一条不可能有的筛选条件：认得 ``F`` 的程序回
    ``notag``，不认得的一声不吭地略过所有 ``F``——靠这一条分辨，不把「略过」当成「没有行」。"""
    asked = [(key, where) for key in keys] + [(keys[-1], "?")]
    text = _ask(account_dir, "".join(f"F|{i}|{table}|{expression}|{key}|{only.encode('ascii').hex().upper()}\n"
                                     for i, (key, only) in enumerate(asked)))
    if "rows_done=.T." not in text:
        raise RuntimeError(f"runner did not finish: {text.strip()[:200]}")
    lines = [line.strip().split("|") for line in text.splitlines()]
    missing = {int(line[1]) for line in lines if line[0] == "notag"}
    if len(keys) not in missing:
        raise RuntimeError("the runner does not answer filtered lookups")
    if len(missing) > 1:
        return None
    out: List[List[Tuple[int, bytes]]] = [[] for _ in keys]
    for line in lines:
        if line[0] == "hit":
            out[int(line[1])].append((int(line[2]), bytes.fromhex(line[3])))   # 没带键的旧程序在这里出错，照上面退回
    return out


def find_prefix(account_dir, table: str, field: str, prefix: str, *, deleted: bool = False) -> Optional[List[int]]:
    """``field`` 以 ``prefix`` 开头的行 → 行号（1 起，升序）；用不了索引回 ``None``（调用方整表读）。

    与 :func:`find_many` 同一个 runner 动作（``ROWS`` 按键值前缀比对），只是键不补空格到栏宽。``deleted=True``（例：按「前缀+日期」定新单号，
    用过的号连软删行都不能再用，12-04 主会话方案 D）只认**不带筛选条件**的标签；账套里只有 ``FOR .NOT.DELETED()`` 的标签时回 ``None``。"""
    prefix = str(prefix)
    if not prefix or not cdx_reindex.runner_available():
        return None
    account_dir = Path(account_dir)
    if not (account_dir / f"{table}.CDX").is_file():
        return None
    try:
        width = _widths(account_dir, table).get(field.upper())
        if width is None:
            _whole(table, field, account_dir)
            return None
        raw = prefix.encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)[:width].hex().upper()
        found = _run(account_dir, [(table.upper(), field.upper(), raw)])
    except Exception as exc:  # noqa: BLE001 —— 任何问题都退回整表读，只记日志
        log.warning("[cdx-lookup] %s.%s prefix by index failed, reading the whole table: %s", table, field, exc)
        _whole(table, field, account_dir)
        return None
    if found is None:
        log.info("[cdx-lookup] %s has no index on %s, reading the whole table", table, field)
        _whole(table, field, account_dir)
        return None
    hits, live_only = found
    if deleted and live_only:
        log.info("[cdx-lookup] %s index on %s leaves out deleted rows, reading the whole table", table, field)
        _whole(table, field, account_dir)
        return None
    return hits[0]


def find_key(account_dir, table: str, parts: Sequence[Tuple[str, str]]) -> Optional[List[int]]:
    """按组合键前缀找行号（1 起，升序，只含未删行也可——Express 的标签带 FOR .NOT.DELETED()）：``parts`` = ``[(栏, 值), …]``，
    键 = 各段按栏宽补空格后相连，日期段写 ``("DTOS(栏)", "YYYYMMDD")``（8 位）；查询式「栏1+栏2+…」，runner 挑键表达式等于它或以它
    加「+」打头的标签（例 ARTRN6 ``RECTYP+CUSCOD+DTOS(DOCDAT)+DOCNUM``），取键前缀相同的全部行。用不了索引回 ``None``（调用方自己定
    退路，不计整表读）。12-10：收款判重按客户码读这位客户的全部单据行，NLT 真账大客户 4192 行、隔网逐行读几十秒。"""
    if not parts or not cdx_reindex.runner_available():
        return None
    account_dir = Path(account_dir)
    if not (account_dir / f"{table}.CDX").is_file():
        return None
    try:
        widths = _widths(account_dir, table)
        names, key = [], ""
        for name, value in parts:
            name = str(name).upper().replace(" ", "")
            if name.startswith("DTOS(") and name.endswith(")"):
                if name[5:-1] not in widths:
                    return None
                width = 8
            else:
                width = widths.get(name)
                if width is None:
                    return None
            names.append(name)
            key += _key(value, width)
        found = _run(account_dir, [(table.upper(), "+".join(names), key)])
    except Exception as exc:  # noqa: BLE001 —— 用不了就让调用方走自己的退路
        log.warning("[cdx-lookup] %s key %s by index failed: %s", table, [p[0] for p in parts], exc)
        return None
    return None if found is None else found[0][0]


def find(account_dir, table: str, field: str, value: str, *, deleted: bool = False,
         whole_on_miss: bool = True, prefix: Optional[Tuple[str, str]] = None) -> Optional[List[int]]:
    found = find_many(account_dir, table, field, [value], deleted=deleted, whole_on_miss=whole_on_miss, prefix=prefix)
    return None if found is None else found[str(value)]


def _run(account_dir: Path, queries: Sequence[Tuple[str, str, str]]) -> Optional[Tuple[List[List[int]], bool]]:
    return parse(_ask(account_dir, "".join(f"K|{i}|{table}|{field}|{key}\n" for i, (table, field, key) in enumerate(queries))), len(queries))


def _ask(account_dir: Path, queries: str) -> str:
    """跑一次随包程序的 ``ROWS``，回它的输出。"""
    folder = Path(tempfile.mkdtemp(prefix="pearnly-rows-"))
    plan, out = folder / "rows.txt", folder / "out.log"
    try:
        plan.write_text(queries, encoding="ascii")
        subprocess.run([str(cdx_reindex.runner_path()), "ROWS", str(account_dir), str(plan), "x", "x", str(out)],
                       timeout=TIMEOUT_SECONDS, capture_output=True, creationflags=cdx_reindex._NO_WINDOW)
        return out.read_text(encoding="cp874", errors="replace") if out.exists() else ""
    finally:
        for path in (plan, out):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            folder.rmdir()
        except OSError:
            pass


def parse(text: str, count: int) -> Optional[Tuple[List[List[int]], bool]]:
    """runner 输出 → (每个查询的行号（升序）, 有没有查询用的是不含软删行的标签)；没跑完、或有一个查询没有合适标签 → ``None``。"""
    if "rows_done=.T." not in text:
        raise RuntimeError(f"runner did not finish: {text.strip()[:200]}")
    hits: List[List[int]] = [[] for _ in range(count)]
    live_only = False
    for line in text.splitlines():
        parts = line.strip().split("|")
        if parts[0] == "notag":
            return None
        if parts[0] == "live":
            live_only = True
        if parts[0] == "hit" and len(parts) >= 3:
            hits[int(parts[1])].append(int(parts[2]))
    return [sorted(set(found)) for found in hits], live_only


def records(table, recnos: Iterable[int], *, live: bool = True) -> list:
    """按行号从已打开的 ``dbf`` 表取记录（只读这几行），升序；``live``：跳过软删行（同 ``dbf_schema.live_rows``）。"""
    out = []
    numbers = [n for n in sorted(set(recnos)) if 1 <= n <= len(table)]
    held = getattr(table, "_table", None)
    if hasattr(held, "_dead_check"):
        # ``dbf`` 库取满 1,024 行以后，每取一行都把取过的全部扫一遍找没人用的（计数不归零）。这里取出来的都还拿着，扫了也清不掉：
        # 一件货 1.5 万行时光扫就 10 秒（12-31，34 万行的账套），关掉
        held._dead_check = sys.maxsize
    for cluster in _clusters(table, numbers):
        if len(cluster) > 1:
            # 命中多行时一段一次读进内存（12-10：库存链按物料读几百行，以前一行一次网络往返；小表整张一次读完）
            S.prefetch(table, cluster[0] - 1, cluster[-1])
        for number in cluster:
            record = table[number - 1]
            if not (live and dbf.is_deleted(record)):
                out.append(record)
    return out


MAX_CLUSTERS = 30
WIDE_BYTES = 2 * 1024 * 1024


def _clusters(table, numbers: List[int]) -> List[List[int]]:
    """升序行号按相邻（间隔最多 64 KB 的行）分段：一段一次预取。"""
    if len(numbers) <= 1:
        return [numbers] if numbers else []
    try:
        width = int(table._meta.header.record_length)
    except Exception:  # noqa: BLE001
        return [[n] for n in numbers]
    gap = max(1, (64 * 1024) // width)
    steps = [after - before for before, after in zip(numbers, numbers[1:])]
    if (sum(step for step in steps if step <= gap) + 1) * width > WIDE_BYTES:
        # 一件货几千行散在几十万行里、照 64 KB 并起来要读好几 MB 的：把间隔收紧到不超过 MAX_CLUSTERS 段，少读中间别的货的行（12-31）。
        # 本来就只读一点的不收紧：多分一段就多一次网络往返
        apart = sorted(steps, reverse=True)
        gap = max(1, min(gap, max((8 * 1024) // width, apart[MAX_CLUSTERS - 1] if len(apart) >= MAX_CLUSTERS else 0)))
    out = [[numbers[0]]]
    for number in numbers[1:]:
        if number - out[-1][-1] <= gap:
            out[-1].append(number)
        else:
            out.append([number])
    return out


__all__ = ["expect", "find", "find_keys", "find_long", "find_many", "find_prefix", "not_on_disk", "parse", "records"]
