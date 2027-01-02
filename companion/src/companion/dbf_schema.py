"""Express 账套 DBF 表结构 + 进项(RR/HP)写入字段映射。

字段/类型对真 DATAT(`\\accserver\\ACCOUNT\\70EXP\\test`)逆向得来(见 08 施工单 + 标准答案
RR580101-001/PTT)。这里只声明**写入器要碰的列**(非全表 58 列):合成测试据此建 VFP 表,
真机写直接用同名列追加到真表。

要点:
- 金额列是 VFP `B`(8 字节 double);唯 `GLJNLIT.AMOUNT` 是 `N(13,2)`。
- 日期列存**公历** date;佛历只出现在 DOCNUM 字符串(YYMMDD)。
- codepage cp874(泰文);建表须 dbf_type='vfp'(否则不认 B 类型)。
"""

from __future__ import annotations

import datetime as _dt
import os
from typing import Optional
from pathlib import Path

import dbf

from . import request_progress
from .table_specs import TABLE_SPECS as _TABLE_SPECS

CODEPAGE = "cp874"
# 打开账套表一律按「遇到解不出的字节就替换」读:真实账套里有个别行带 cp874 解不出的字节(测试机 62 套里 3 套,
# 0x90 / 0x99),严格模式下读到那一行就抛错,整张单回滚(2026-10-08 回归测出)。只影响读出来的文本,文件里原有的
# 字节不动(改一行时只写被改的字段);坏行的码对不上任何东西,等于跳过。
UNICODE_ERRORS = "replace"
DBF_TYPE = "vfp"


# ── 读取层与底层计量（12-10，用户「一个问题就不能覆盖所有吗」）─────────────────────────────────────────────────────
# companion 里读 Express 表**只有**这两个入口：``Table(...)``（代替 ``dbf.Table``）与 ``open_raw(...)``（按字节读表头 / 整文件 /
# 复制快照）。两者都把文件句柄换成计量句柄：每次 ``read`` 按「表、打开它的模块、读的用途」记一次（= 网络往返）和字节——不管调用方
# 怎么迭代、走不走下面那些快读函数，只要从文件读了就记上（以前的计数挂在 live_rows / field_rows 上，绕过去的 docno.collect、核单、
# 退货播种就计不到，一处处补不完）。系统临时目录里的副本（复制到本机再读）不计。静态关卡（tests/test_read_layer.py）禁止读取层
# 以外出现 ``dbf.Table(`` 与按字节打开文件读。回归与极端测试每张单看 :func:`over_budget`：大表（> ``SMALL_TABLE_BYTES``）在一张单里
# 读了 > ``READ_BUDGET_CALLS`` 次或 > ``READ_BUDGET_BYTES`` 字节判失败；登记的用途（``EXPECTED_PURPOSES``）单独报数、不算超标。
import contextvars as _cvars
import sys as _sys
import tempfile as _tempfile
import threading as _threading
from collections import deque as _deque
from itertools import count as _count

READ_BUDGET_CALLS = 200
READ_BUDGET_BYTES = 16 * 1024 * 1024
# 本来就要整读的用途：docno（发号播种 / 重播，每本账套每类一次，按栏块读）、repair（补齐查漏，只在有嫌疑且索引用不了时）、
# new-code（新建主档发新码要看全部已用的码，按栏块读）、snapshot（按需请求先把表复制到本机再读，不在写单路上）
# report：主档上报的库存指纹；history：按需主档请求里的历史口径；
# early-date：退货判重遇到早于水位起点的日期（大账套补录很早的退货，水位按数量丢掉了那段）整表读
EXPECTED_PURPOSES = ("docno", "repair", "new-code", "snapshot", "report", "history", "early-date")
# 只许一遍的用途：整件重算（``stock_settle``）要把这张单动到的货今年的每一行都读到，热门货的行散在整张库存卡里（12-31：34 万行的账套，一件货
# 要读 34 MB）。次数照预算管；字节不设上限，但同一段不许从文件读第二遍（2027-01-02；原来只管总字节不超过整张表，读两遍小半张表看不出来）：记下每次
# 读的是哪一段，重复的超过 ``REPEAT_BYTES``、又超过读到的一成（几件货的行挨着，分段预取会带上一点）就判超。只留最近 ``SPANS_KEPT`` 段，长开着也不越积越多；
# 一张单读的段数比它还多时，退回按整张表的大小管。写入撞上别人刚改的格要整张重新计划、再读此刻的文件，那不算重复：只在同一次计划里判（:func:`another_plan`）
ONE_PASS_PURPOSES = ("whole-item",)
REPEAT_BYTES = 1024 * 1024
SPANS_KEPT = 4096
_SPANS: dict = {}   # (表, 模块, 用途) → [一共记过几段, 最近的几段 (哪一次计划, 从, 到)]
_plan: "_cvars.ContextVar[int]" = _cvars.ContextVar("pearnly_read_plan", default=0)
_PLANS = _count(1)


def another_plan() -> None:
    """重新算一张单的写入清单（``shared_write.recording`` 每进一次）：之后的读与前面的不算同一遍。"""
    _plan.set(next(_PLANS))


METER: dict = {}   # (表, 打开它的模块, 用途) → [读次数, 字节, 文件大小]
_METER_LOCK = _threading.Lock()
_purpose: "_cvars.ContextVar[str]" = _cvars.ContextVar("pearnly_read_purpose", default="")
# 打开表的通用小帮手（各模块的 ``_open`` 等）：归属记到调用它的那个模块
_OPEN_HELPERS = frozenset(("_open", "_table", "_readonly", "_open_table", "_lookup", "_file", "_widths", "__enter__",
                           "open_raw", "Table"))
# 临时目录的原样与解析符号链接后的两种写法都认（macOS 的 /var → /private/var）；判断只比路径字符串，不碰文件（网络盘上不多一次往返）
_TEMP_ROOTS = tuple({os.path.normcase(os.path.abspath(_tempfile.gettempdir())),
                     os.path.normcase(os.path.realpath(_tempfile.gettempdir()))})
# 按模块默认的用途（打开表的就是这个模块时）：补齐查漏整个模块都是有嫌疑才读
_MODULE_PURPOSE = {"express_repair": "repair"}


class purpose:
    """``with S.purpose("docno"):`` 期间的读记到这个用途下（也可当装饰器用）。"""

    def __init__(self, name: str):
        self.name = name

    def __enter__(self):
        self._token = _purpose.set(self.name)
        return self

    def __exit__(self, *exc):
        _purpose.reset(self._token)
        return False

    def __call__(self, func):
        import functools

        @functools.wraps(func)
        def run(*args, **kwargs):
            with purpose(self.name):
                return func(*args, **kwargs)
        return run


def _opener() -> str:
    frame = _sys._getframe(2)
    while frame is not None:
        name = frame.f_globals.get("__name__", "")
        if not name.endswith("dbf_schema") and frame.f_code.co_name not in _OPEN_HELPERS:
            return name.rsplit(".", 1)[-1]
        frame = frame.f_back
    return "?"


def _local_copy(filename) -> bool:
    try:
        return os.path.normcase(os.path.abspath(str(filename))).startswith(_TEMP_ROOTS)
    except Exception:  # noqa: BLE001
        return False


def _note_read(table: str, module: str, nbytes: int, size: int, calls: int = 1, at: int = None) -> None:
    key = (table, module, _purpose.get() or _MODULE_PURPOSE.get(module, ""))
    with _METER_LOCK:
        cell = METER.get(key)
        if cell is None:
            cell = METER[key] = [0, 0, size]
        cell[0] += calls
        cell[1] += nbytes
        if size > cell[2]:
            cell[2] = size
        if at is not None and nbytes:
            spans = _SPANS.setdefault(key, [0, _deque(maxlen=SPANS_KEPT)])
            spans[0] += 1
            spans[1].append((_plan.get(), at, at + nbytes))


def _repeated(key: tuple, since: int) -> Optional[int]:
    """第 ``since`` 段以后读的里头，有多少字节前面已经读过；段数多得记不下回 None。"""
    with _METER_LOCK:
        count, spans = _SPANS.get(key, (0, ()))
        fresh = list(spans)[len(spans) - (count - since):] if count - since <= len(spans) else None
    if fresh is None:
        return None
    once, plan, end = 0, None, 0
    for which, start, stop in sorted(fresh):
        plan, end = which, end if which == plan else 0
        once, end = once + max(0, stop - max(start, end)), max(end, stop)
    return sum(stop - start for _which, start, stop in fresh) - once


class _Metered:
    """文件句柄的计量包装：``read`` / ``readinto`` 记一次往返与字节，其余原样转给原句柄。"""

    def __init__(self, raw, table: str, module: str, size: int):
        self._raw, self._table, self._module, self._size = raw, table, module, size

    def _at(self) -> Optional[int]:
        return self._raw.tell() if _purpose.get() in ONE_PASS_PURPOSES else None   # 只问句柄，不去文件

    def read(self, *args):
        at = self._at()
        data = self._raw.read(*args)
        _note_read(self._table, self._module, len(data), self._size, at=at)
        return data

    def readinto(self, buffer):
        at = self._at()
        count = self._raw.readinto(buffer)
        _note_read(self._table, self._module, count or 0, self._size, at=at)
        return count

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._raw.close()
        return False

    def __iter__(self):
        return iter(self._raw)

    def __getattr__(self, name):
        return getattr(self._raw, name)


def _size(filename) -> int:
    try:
        return os.path.getsize(filename)
    except OSError:
        return 0


def _yield_to_recalc(filename) -> None:
    """本机有 Express 停在「重算结存」画面时不开账套文件（D-145，见 ``express_busy``）：抛 Express 真独占着表时的同一种错。
    本机临时目录里的副本（按需快照）不是账套文件，照开。"""
    if _local_copy(filename):
        return
    from . import express_busy

    express_busy.refuse(filename)


def open_raw(path, mode: str = "rb", buffering: int = -1):
    """按字节打开 Express 表文件（读表头、整文件、复制快照）：读取层唯一的按字节入口，读的每一次都计量（见上）。"""
    _yield_to_recalc(path)
    handle = open(path, mode, buffering)
    if _local_copy(path):
        return handle
    return _Metered(handle, Path(str(path)).stem.upper(), _opener(), _size(path))


# ── 直接逐行迭代的运行时判定（12-11：静态闸门按写法认，``for r in (A if x else t)`` 漏过，small 回归 TEST70 读 STMAS 578 次）──────
# 读取层打开的表换成带守卫的子类：``for r in t``、``iter(t)``、``list(t)``、推导式、``t[a:b]`` 切片，不管表对象怎么传、怎么包，
# 只要 companion 产品模块（读取层与 ``DIRECT_ITERATION_MODULES`` 以外）直接逐行迭代它，就按「表、模块」记一笔用途
# ``DIRECT_ITERATION`` 的计量，:func:`over_budget` 一律判失败（不看次数）；单测 conftest 每个用例结束断言没有新增。
# 白名单与静态闸门（tests/test_no_direct_table_scan.py）是同一份：补齐查漏只在有嫌疑时读；SCCOMP 公司登记表几行。
DIRECT_ITERATION = "direct-iteration"
DIRECT_ITERATION_MODULES = frozenset(("dbf_schema", "express_repair", "express_locate"))
_GUARDED: dict = {}


def _note_direct_iteration(table) -> None:
    frame = _sys._getframe(2)
    while frame is not None:
        name = frame.f_globals.get("__name__", "")
        if name.split(".", 1)[0] != "dbf":
            break
        frame = frame.f_back
    if frame is None or not name.startswith("companion.") or name.rsplit(".", 1)[-1] in DIRECT_ITERATION_MODULES:
        return
    meta = getattr(table, "_meta", None)
    stem = Path(str(getattr(meta, "filename", "") or "?")).stem.upper()
    key = (stem, name.rsplit(".", 1)[-1], DIRECT_ITERATION)
    with _METER_LOCK:
        cell = METER.get(key)
        if cell is None:
            cell = METER[key] = [0, 0, 0]
        cell[0] += 1


def _guarded(base):
    cls = _GUARDED.get(base)
    if cls is None:
        def __iter__(self):
            _note_direct_iteration(self)
            return base.__iter__(self)

        def __getitem__(self, value):
            if isinstance(value, slice):
                _note_direct_iteration(self)
            return base.__getitem__(self, value)

        cls = _GUARDED[base] = type(base.__name__, (base,), {"__iter__": __iter__, "__getitem__": __getitem__,
                                                            "__module__": base.__module__})
    return cls


def direct_iterations(before: dict = None) -> dict:
    """``before``（:func:`meter_snapshot`）之后新增的直接逐行迭代：「表@模块」→ 次数。"""
    before = before or {}
    return {f"{table}@{module}": cell[0] - before.get((table, module, use), [0])[0]
            for (table, module, use), cell in meter_snapshot().items()
            if use == DIRECT_ITERATION and cell[0] - before.get((table, module, use), [0])[0]}


def range_rows(table, start: int = 0, stop: int = None, *, live_only: bool = False, ahead: int = None):
    """行号区间 ``[start, stop)`` 的记录（``stop`` 缺省 = 行数）：先把开头 ``ahead`` 行（缺省整段）一次顺序读进内存
    （:func:`prefetch`），再逐条解析；``ahead`` 之后的行调用方真读到才逐条读（调用方多半读够就停）。``live_only`` 跳过软删行。
    产品模块按区间读表走这里，不自己 ``for i in range(len(t))``。"""
    stop = len(table) if stop is None else min(stop, len(table))
    prefetch(table, start, stop if ahead is None else min(stop, start + ahead))
    for index in range(max(0, start), stop):
        record = table[index]
        if not (live_only and dbf.is_deleted(record)):
            yield record


def Table(*args, **kwargs):
    """``dbf.Table`` 的读取层版本（参数原样）：打开后文件句柄换成计量句柄，表对象换成带直接迭代守卫的子类（见上）。
    companion 里打开 Express 表只许经过它。"""
    if args or "filename" in kwargs:
        _yield_to_recalc(args[0] if args else kwargs["filename"])   # 建表对象就要读表头：这一步之前先看
    table = dbf.Table(*args, **kwargs)
    if getattr(table, "_pearnly_module", None) is not None:
        return table
    table._pearnly_module = _opener()
    table.__class__ = _guarded(type(table))
    plain_open = table.open

    def metered_open(mode=dbf.READ_ONLY):
        _yield_to_recalc(table._meta.filename)
        if mode is not dbf.READ_ONLY:   # 要直接改表（开发回落）：这张单缓存的大表作废
            reuse_clear()
        result = plain_open(mode)
        meta = table._meta
        dfd = getattr(meta, "dfd", None)
        if dfd is not None and not isinstance(dfd, _Metered) and not _local_copy(meta.filename):
            meta.dfd = _Metered(dfd, Path(meta.filename).stem.upper(), table._pearnly_module, _size(meta.filename))
        return result

    table.open = metered_open
    return table


def meter_snapshot() -> dict:
    with _METER_LOCK:
        return {key: [*cell, _SPANS[key][0]] if key in _SPANS else list(cell) for key, cell in METER.items()}


def meter_since(before: dict = None) -> dict:
    """``before``（:func:`meter_snapshot`）之后新增的读：「表@模块[#用途]」→ {reads, bytes, size}，只列有读的；只许一遍的用途另带 ``repeated``
    （重复读了几字节，记不下的是 None）。"""
    before = before or {}
    out = {}
    for key, (calls, nbytes, size, *spans) in meter_snapshot().items():
        old = before.get(key, [0, 0, 0])
        if calls - old[0] or nbytes - old[1]:
            table, module, use = key
            out[f"{table}@{module}" + (f"#{use}" if use else "")] = {"reads": calls - old[0], "bytes": nbytes - old[1],
                                                                       "size": size,
                                                                       **({"repeated": _repeated(key, old[3] if len(old) > 3 else 0)} if spans else {})}
    return out


def over_budget(before: dict = None) -> dict:
    """``before`` 之后超预算的读（回归 / 极端测试按单判失败用）：不在登记用途里、一张表读次数（= 网络往返）或字节超了；
    产品模块直接逐行迭代表（``#direct-iteration``）不看次数一律算。
    往返次数不分大小表（12-10：几百 KB 的配置表逐行读也是几千次往返，ISTAB / 单位表就这样被小表豁免漏掉）。"""
    return {key: cell for key, cell in meter_since(before).items()
            if key.endswith("#" + DIRECT_ITERATION)
            or (key.rsplit("#", 1)[-1] not in EXPECTED_PURPOSES
                and (cell["reads"] > READ_BUDGET_CALLS
                     or (_read_again(cell) if key.rsplit("#", 1)[-1] in ONE_PASS_PURPOSES else cell["bytes"] > READ_BUDGET_BYTES)))}


def _read_again(cell: dict) -> bool:
    """只许一遍的用途：同一段又从文件读了一遍。"""
    repeated = cell.get("repeated")
    if repeated is None:
        return cell["bytes"] > max(READ_BUDGET_BYTES, cell["size"])
    return repeated > max(REPEAT_BYTES, (cell["bytes"] - repeated) // 10)


# ── 大表逐行扫的提速与计数（12-06 极端测试）────────────────────────────────────────────────────────────────────────────
# dbf 库读每一条记录都 seek + read 一次：账套在网络盘上时一条记录就是一次网络往返（客户机 100 Mbps 网线、测试机无线 6–8 ms），
# 主档 ARMAS 几千行扫一遍几十秒，新建对方 / 物料要扫几遍（12-06 实测第一张新客户 + 新物料销售 115 秒）。只读打开的表在扫之前
# 一次顺序读完整个文件放进内存（``preload``），之后逐条解析都在内存里，行号、字段、软删标记完全一样。
SMALL_TABLE_BYTES = 512 * 1024      # 小表（配置表 ISACC / GLACC / ISINFO / ISTAB 这类）：同样一次读进内存，只是不进大表计数（ROW_SCANS / BULK_READS）
PRELOAD_MAX_BYTES = 64 * 1024 * 1024  # 再大不往内存搬（客户机约 3.8 GB 内存）：只读打开的改按 4 MB 块顺序读（``block_rows``，12-11）
ROW_SCANS: dict = {}     # 「表@模块」→ 字节数：大表没预读、逐行扫（只剩读写打开的）
BULK_READS: dict = {}    # 「表@模块」→ 字节数：大表顺序读后扫（一次读进内存，或超过 PRELOAD_MAX_BYTES 的按块读）
# 本来就要整表扫的两类（不算违规）：发号（docno / _next_code 等要连软删行看用过的号）、补齐查漏（express_repair 只在有嫌疑时确认）
EXPECTED_SCANS = ("docno", "express_repair")


def _caller() -> str:
    import sys

    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_globals.get("__name__", "")
        if not name.endswith(("dbf_schema", "cdx_lookup")):
            return name.rsplit(".", 1)[-1]
        frame = frame.f_back
    return "?"


# 一张单「算清单」那一段（``shared_write.recording``，期间不落盘）里同一份大表只读一次：键 = 路径 + 大小 + 修改时间，出段即清，
# 总量上限 REUSE_MAX_BYTES（客户机内存小）。段外不缓存——任何写入（runner APPLY、撤回、补齐）都在段外，读不到写前旧数据。
REUSE_MAX_BYTES = 32 * 1024 * 1024
SCAN_SECONDS: dict = {}  # 「表@模块」→ [秒, 字节]：白名单里的整表扫（发号播种等）也记耗时，只记不判
import contextvars as _cv
_reuse: "_cv.ContextVar[Optional[dict]]" = _cv.ContextVar("pearnly_reuse_reads", default=None)


class reuse_reads:
    """``with S.reuse_reads():`` 期间同一份大表文件（路径 + 大小 + 修改时间都相同）只读一次。"""

    def __enter__(self):   # 嵌套（记录器里再开记录）沿用外层那份，整张单只读一次
        self._token = _reuse.set({}) if _reuse.get() is None else None
        return self

    def __exit__(self, *exc):
        if self._token is not None:
            _reuse.reset(self._token)
        return False

    def __call__(self, func):
        """当装饰器用：整个写单入口（规划 → 交 runner → 读回）同一份大表只读一次；写盘时由 :func:`reuse_clear` 清空。"""
        import functools

        @functools.wraps(func)
        def run(*args, **kwargs):
            with reuse_reads():
                return func(*args, **kwargs)
        return run


# ── 入口登记（12-10，ADR-029）──────────────────────────────────────────────────────────────────────────────
# companion 里每个读写 Express 账套的入口都挂 ``@S.entry("名字")``（写单入口 ``write=True``，同时套「整张单同一份大表只读一次」）。
# 测试（tests/test_express_matrix.py）核对：这里登记到的入口与覆盖登记表（companion/express_matrix.json）一一对应，
# 写单派发与按需请求里读账套的处理函数都必须是登记过的入口——新入口不登记进不来。
from .express_entry import ENTRIES, current_entry, entry  # noqa: E402,F401  入口登记（不依赖 dbf 的小模块，这里转出）


def reuse_value(key: tuple, compute):
    """入口一次调用内按 ``key`` 只算一次（例：凭证头里 CC 写的凭证号集合，键带文件大小与修改时间）；不在入口里照常每次算。"""
    cache = _reuse.get()
    if cache is None:
        return compute()
    key = ("value",) + tuple(key)
    if key not in cache:
        cache[key] = compute()
    return cache[key]


def reuse_file_value(path, kind: str, compute):
    """按一份表文件（路径 + 大小 + 修改时间）在入口一次调用内只算一次 ``compute()``（例：ISACC 科目组字典、GLACC 科目索引，
    12-11：catalog_report 每个科目组都重开重扫这两张表）；取不到文件信息照常算，不在入口里照常每次算。结果是共享的，调用方不改它；
    写盘时 :func:`reuse_clear` 清掉。"""
    try:
        info = os.stat(path)
    except OSError:
        return compute()
    return reuse_value((kind, os.path.normcase(os.path.abspath(str(path))), info.st_size, info.st_mtime_ns), compute)


def reuse_clear() -> None:
    """有写盘（runner APPLY / UNDO、读写方式打开表）：清掉这张单已缓存的大表，之后的读（读回）都从文件重读，看得到刚写的。"""
    cache = _reuse.get()
    if cache:
        cache.clear()


def _file_bytes(filename: str, size: int):
    """整个文件的字节 → (字节, 是不是本段缓存命中)。复用前再读一次 32 字节表头核对行数（网络盘的大小 / 修改时间可能被客户端缓存几秒，
    Express 刚追加的行要看得见）。"""
    cache = _reuse.get()
    try:
        stamp = os.stat(filename).st_mtime_ns
    except OSError:
        stamp = None
    key = (os.path.normcase(os.path.abspath(filename)), size, stamp)
    if cache is not None and key in cache:
        try:
            with open_raw(filename, "rb", 0) as f:
                fresh = f.read(8)[4:8]
        except OSError:
            fresh = None
        if fresh == cache[key][4:8]:
            return cache[key], True
    with open_raw(filename, "rb", 4 * 1024 * 1024) as f:
        data = f.read()
    if cache is not None and stamp is not None and sum(len(v) for v in cache.values() if isinstance(v, bytes)) + len(data) <= REUSE_MAX_BYTES:
        cache[key] = data
    return data, False


def preload(table) -> bool:
    """只读打开的大表：把整个文件一次顺序读进内存，之后的记录读取都在内存里（表照常可用）。已预读 / 小表 / 读写打开 / 太大 → 不动。"""
    import io

    meta = getattr(table, "_meta", None)
    if meta is None or getattr(table, "_pearnly_preloaded", False):
        return bool(getattr(table, "_pearnly_preloaded", False))
    try:
        size = os.path.getsize(meta.filename)
    except OSError:
        return False
    if size > PRELOAD_MAX_BYTES or meta.status is not dbf.READ_ONLY or meta.dfd is None:
        return False   # 小表也预读（12-10：dbf 一行一读，几百 KB 的表就是几千次网络往返）
    data, cached = _file_bytes(meta.filename, size)
    old, meta.dfd = meta.dfd, io.BytesIO(data)
    old.close()
    table._pearnly_preloaded = True
    table._pearnly_from_cache = cached
    return True


class _Window:
    """文件句柄外面套一段已读进内存的行区间：落在区间里的读从内存给，区间外照常读文件（同一次 seek / read 语义）。"""

    def __init__(self, raw, start: int, data: bytes):
        self._raw, self._start, self._data = raw, start, data
        self._pos = raw.tell()

    def seek(self, offset, whence=0):
        if whence == 0:
            self._pos = offset
        elif whence == 1:
            self._pos += offset
        else:
            self._pos = self._raw.seek(offset, whence)
        return self._pos

    def tell(self):
        return self._pos

    def read(self, size=-1):
        lo, hi = self._start, self._start + len(self._data)
        if size is not None and size >= 0 and lo <= self._pos and self._pos + size <= hi:
            out = self._data[self._pos - lo:self._pos - lo + size]
        else:
            self._raw.seek(self._pos)
            out = self._raw.read(size)
        self._pos += len(out)
        return out

    def __getattr__(self, name):
        return getattr(self._raw, name)


def prefetch(table, start: int, stop: int = None) -> bool:
    """只读打开的表：把行号区间 ``[start, stop)`` 一次顺序读进内存，之后这段的逐条读都在内存里（12-10：补齐查漏读各表尾部约 300 行，
    逐条读是 300 次网络往返 × 6 张表）。整表已预读、读写打开、区间为空 → 不动。"""
    meta = getattr(table, "_meta", None)
    if meta is None or getattr(table, "_pearnly_preloaded", False) or meta.status is not dbf.READ_ONLY or meta.dfd is None:
        return False
    stop = len(table) if stop is None else min(stop, len(table))
    start = max(0, start)
    if stop <= start:
        return False
    if preload_small(table):
        return True
    try:
        head, width = int(meta.header.start), int(meta.header.record_length)
    except Exception:  # noqa: BLE001
        return False
    raw = meta.dfd._raw if isinstance(meta.dfd, _Window) else meta.dfd
    key = _window_key(meta.filename)
    held = _held_window(key, head + start * width, head + stop * width)
    if held is not None:
        meta.dfd = _Window(raw, head + start * width, held)
        return True
    raw.seek(head + start * width)
    data = raw.read((stop - start) * width)
    _hold_window(meta.filename, key, head + start * width, data)
    meta.dfd = _Window(raw, head + start * width, data)
    return True


_windows: "_cv.ContextVar[Optional[dict]]" = _cv.ContextVar("pearnly_row_windows", default=None)
WINDOWS_MAX_BYTES = 24 * 1024 * 1024


class keep_windows:
    """``with S.keep_windows():`` 期间按行号读过的段留着，同样的行不再从文件读：同一件热门货的行，取价、回链各要一遍（12-31：一张作废把同样的 11 MB 读了
    四遍）。只套「算清单」那一段（``shared_write.recording``）；每进一次都从空的开始——提交前的整件重算（自己的一段）、写后读回、丢行补齐的几次确认
    都要看此刻的文件，不能用前面留下的。"""

    def __enter__(self):
        self._token = _windows.set({})
        return self

    def __exit__(self, *exc):
        _windows.reset(self._token)
        return False


def _window_key(filename) -> Optional[tuple]:
    if _windows.get() is None:
        return None
    try:
        info = os.stat(filename)
    except OSError:
        return None
    return os.path.normcase(os.path.abspath(str(filename))), info.st_size, info.st_mtime_ns


def _held_window(key: Optional[tuple], start: int, stop: int) -> Optional[bytes]:
    """已经读过、盖住 ``[start, stop)`` 字节的那一段；文件的大小或修改时间变了就不算。"""
    for at, data in (_windows.get() or {}).get(key, ()) if key is not None else ():
        if at <= start and stop <= at + len(data):
            return data[start - at:stop - at]
    return None


def _hold_window(filename, key: Optional[tuple], start: int, data: bytes) -> None:
    """``key`` 是读之前取的：读的当中文件变了就不留。被新的一段整个盖住的换掉。"""
    if key is None or key != _window_key(filename):
        return
    kept = _windows.get()
    mine = [(at, held) for at, held in kept.get(key, ()) if not (start <= at and at + len(held) <= start + len(data))]
    if sum(len(held) for name, pieces in kept.items() if name != key for _at, held in pieces) + sum(len(held) for _at, held in mine) + len(data) <= WINDOWS_MAX_BYTES:
        kept[key] = [*mine, (start, data)]


def preload_small(table) -> bool:
    """小表（≤ ``SMALL_TABLE_BYTES``）整张读进内存。"""
    meta = getattr(table, "_meta", None)
    try:
        if meta is None or os.path.getsize(meta.filename) > SMALL_TABLE_BYTES:
            return False
    except OSError:
        return False
    return preload(table)


def _note_scan(table) -> None:
    meta = getattr(table, "_meta", None)
    if meta is None:
        return
    try:
        size = os.path.getsize(meta.filename)
    except OSError:
        return
    if size <= SMALL_TABLE_BYTES:
        preload(table)   # 小表一次读进内存（几十 KB 一次往返），不进大表计数
        return
    key = f"{Path(meta.filename).stem.upper()}@{_caller()}"
    fresh = not getattr(table, "_pearnly_preloaded", False)
    if preload(table):
        if fresh and not getattr(table, "_pearnly_from_cache", False):   # 只记真从文件读的那次；同一张单里复用的不记
            BULK_READS[key] = BULK_READS.get(key, 0) + size
    else:
        ROW_SCANS[key] = ROW_SCANS.get(key, 0) + size


def unexpected_scans(counts=None) -> dict:
    """白名单（``EXPECTED_SCANS``）外的大表逐行扫：回归按单判失败用。"""
    counts = ROW_SCANS if counts is None else counts
    return {k: v for k, v in counts.items() if v and k.rsplit("@", 1)[-1] not in EXPECTED_SCANS}


def field_rows(table, fields, *, start: int = 0, stop=None, live_only: bool = False):
    """按栏快读：从表文件按块顺序读（4 MB 一块，不经 dbf 逐条 seek + read），逐行产出 ``{栏: 去两头空白的文本}``，行号区间
    ``[start, stop)``（``stop`` 缺省 = 打开时的行数，与 ``for r in table`` 一样多）；``live_only``：跳过软删行。取值与
    ``str(record[栏] or "").strip()`` 相同（cp874、解不出的字节替换）。认字符栏（C）与日期栏（D：原样 8 位 ``YYYYMMDD`` 文本，空日期
    是 ``""``；逐行读给的是 date，调用方自己归一）：有别的栏、或表不在文件上 → 照旧逐行（``record`` 本身也能按栏取值）。
    大表按「表@模块」记耗时（``SCAN_SECONDS``，只记不判）。12-06：发号播种逐行扫 27 万行 216 秒。"""
    import struct
    import time as _time

    names = [f.upper() for f in fields]
    meta = getattr(table, "_meta", None)
    stop = len(table) if stop is None else min(stop, len(table))
    filename = getattr(meta, "filename", None)
    try:
        info = {n: table.field_info(n) for n in names}
        plain = filename and all(str(i[0]).upper() in ("C", "67", "D", "68") or getattr(i[0], "name", "") in ("CHAR", "DATE")
                                 for i in info.values())
    except Exception:  # noqa: BLE001
        plain = False
    if plain and getattr(meta, "status", None) is not dbf.READ_ONLY:
        plain = False   # 读写打开的表可能有 dbf 还没落盘的改动：照旧逐行（写路都走 runner，发号读表是只读打开的）
    if not plain or start >= stop:
        rows = (table[i] for i in range(start, stop))
        for r in rows:
            if not (live_only and dbf.is_deleted(r)):
                yield r
        return
    t0, size = _time.time(), 0
    import contextlib
    import io

    # 这张表已经整读进内存（preload）就直接切内存，不再从网络读一遍
    source = (contextlib.nullcontext(io.BytesIO(meta.dfd.getvalue())) if getattr(table, "_pearnly_preloaded", False)
              else open_raw(filename, "rb", 0))
    with source as f:
        head = f.read(32)
        hlen, rlen = struct.unpack("<HH", head[8:12])
        raw, offs, off = f.read(max(hlen - 32, 0)), {}, 1
        for pos in range(0, len(raw), 32):
            if raw[pos] == 0x0D:
                break
            name = raw[pos:pos + 11].split(b"\0")[0].decode("ascii", "replace").upper()
            offs[name] = (off, raw[pos + 16])
            off += raw[pos + 16]
        want = [(n, offs[n][0], offs[n][1]) for n in names]
        per = max(1, (4 * 1024 * 1024) // rlen)
        f.seek(hlen + start * rlen)
        index = start
        while index < stop:
            chunk = read_full(f, min(per, stop - index) * rlen)
            if not chunk:
                break
            size += len(chunk)
            for k in range(0, len(chunk) - rlen + 1, rlen):
                rec = chunk[k:k + rlen]
                index += 1
                if live_only and rec[:1] == b"*":
                    continue
                yield {n: rec[o:o + w].decode(CODEPAGE, UNICODE_ERRORS).strip() for n, o, w in want}
    if size > SMALL_TABLE_BYTES:
        key = f"{Path(filename).stem.upper()}@{_caller()}"
        got = SCAN_SECONDS.setdefault(key, [0.0, 0])
        got[0] += _time.time() - t0
        got[1] += size


def _blocks_instead(table) -> bool:
    """``live_rows`` / ``all_rows`` 改走按块读（:func:`block_rows`）：只读打开、在文件上、超过 ``PRELOAD_MAX_BYTES``（不往内存搬）、
    没预读。12-11 BIGA：STCRD 147 MB 逐行读约 34 万次往返（读回、取证据、索引用不了的退路都会走到）。读写打开的表照旧逐行
    （可能有 dbf 还没落盘的改动）。"""
    meta = getattr(table, "_meta", None)
    if meta is None or getattr(table, "_pearnly_preloaded", False) or getattr(meta, "status", None) is not dbf.READ_ONLY:
        return False
    filename = getattr(meta, "filename", None)
    if not filename or getattr(meta, "dfd", None) is None:
        return False
    try:
        size = os.path.getsize(filename)
    except OSError:
        return False
    if size <= PRELOAD_MAX_BYTES:
        return False
    key = f"{Path(filename).stem.upper()}@{_caller()}"
    BULK_READS[key] = BULK_READS.get(key, 0) + size
    return True


def all_rows(table):
    """逐行 yield 表里全部记录（连软删行），大表先一次读进内存再扫并计数（同 ``live_rows``，12-06）；超过 ``PRELOAD_MAX_BYTES`` 的
    只读表按 4 MB 块读（:func:`block_rows`，记录取值、软删、行号与逐行读逐字相同）。"""
    if _blocks_instead(table):
        yield from block_rows(table)
        return
    _note_scan(table)
    yield from table


def read_full(f, size: int) -> bytes:
    """读满 ``size`` 字节（到文件尾为止）：不缓冲的句柄在网络盘上一次 ``read`` 可能只回一部分，块读按整行切，少一截就整段错位。"""
    parts, got = [], 0
    while got < size:
        piece = f.read(size - got)
        if not piece:
            break
        parts.append(piece)
        got += len(piece)
    return b"".join(parts)


_DBF_FIELD = None   # dbf 库的栏定义下标（END, FLAGS, NUL, NULLABLE, START, TYPE）：第一次取值时导入一次


def _dbf_field():
    global _DBF_FIELD
    if _DBF_FIELD is None:
        from dbf.constants import END, FLAGS, NUL, NULLABLE, START, TYPE
        _DBF_FIELD = (END, FLAGS, NUL, NULLABLE, START, TYPE)
    return _DBF_FIELD


class _BlockRecord:
    """块读出来的一行：取值走 dbf 库 ``Record`` 同一条路（同一份字节、同一个按栏类型的转换函数、同样的可空位判断），所以
    ``rec[栏]`` / ``rec.栏`` / ``rec[下标]`` / ``tuple(rec)`` 与逐行读的 ``Record`` 逐字相同；``dbf.is_deleted`` / ``dbf.recno`` /
    ``rec._data`` 照常可用（删除位 NUL 同 dbf 记成空格）。只读，不能改（``with rec`` / 赋值都抛错）。"""

    __slots__ = ("_data", "_meta", "_recnum")

    def __init__(self, data, meta, recnum):
        if data and data[0] == 0:   # 同 dbf ``Record``：删除位是 NUL 的当未删
            data[0] = 0x20
        self._data, self._meta, self._recnum = data, meta, recnum

    def __getattr__(self, name):
        if name[:1] == "_":   # 内部属性（``_memos`` 等）不是栏
            raise AttributeError(name)
        return self[name]

    def __iter__(self):
        return (self[field] for field in self._meta.user_fields)

    def __len__(self):
        return self._meta.user_field_count

    def __contains__(self, value):
        return any(self[field] == value for field in self._meta.user_fields)

    def __enter__(self):
        raise dbf.DbfError(f"{self._meta.filename} is read only (block read)")

    def __exit__(self, *exc):
        return False

    def __getitem__(self, name):
        if isinstance(name, int) and not isinstance(name, bool):
            fields = self._meta.user_fields
            if not -len(fields) <= name < len(fields):
                raise dbf.NotFoundError(f"Field offset {name} is not in record")
            name = fields[name]
        elif isinstance(name, slice):
            return [self[field] for field in self._meta.user_fields[name]]
        name = str(name).upper()
        if name not in self._meta.fields:
            raise dbf.FieldMissingError(name)   # 同 dbf 的 Record
        end, flags, nul, nullable, start, kind = _DBF_FIELD or _dbf_field()
        fielddef = self._meta[name]
        if fielddef[flags] & nullable and "_NULLFLAGS" in self._meta:
            byte, bit = divmod(fielddef[nul], 8)
            null_def = self._meta["_NULLFLAGS"]
            if self._data[null_def[start]:null_def[end]][byte] >> bit & 1:
                return dbf.Null
        retrieve = self._meta.fieldtypes[fielddef[kind]]["Retrieve"]
        return retrieve(self._data[fielddef[start]:fielddef[end]], fielddef, self._meta.memo, self._meta.decoder)


def block_rows(table):
    """整表内容型读取（按需请求读账本 / 科目历史 / 主档 / 全部未收清发票，登记用途 ``snapshot``）：按 4 MB 块顺序读，逐行产出
    :class:`_BlockRecord`（连软删行，调用方用 ``dbf.is_deleted`` 判），不经 dbf 库逐行 seek + read + 建记录（12-10：BIGA 读账本 413 秒
    主要耗在这里）。取值与 ``for rec in table`` 逐字相同。行数 = 打开时的行数。整表已预读就直接切内存；按「表@模块」记耗时与字节
    （``SCAN_SECONDS``）。表不在文件上（内存表）照旧逐行。"""
    import struct
    import time as _time
    from array import array

    meta = getattr(table, "_meta", None)
    filename = getattr(meta, "filename", None)
    if not filename or getattr(meta, "status", None) is not dbf.READ_ONLY:
        yield from all_rows(table)
        return
    import contextlib
    import io

    count, t0, size = len(table), _time.time(), 0
    source = (contextlib.nullcontext(io.BytesIO(meta.dfd.getvalue())) if getattr(table, "_pearnly_preloaded", False)
              else open_raw(filename, "rb", 0))
    with source as f:
        head = f.read(32)
        hlen, rlen = struct.unpack("<HH", head[8:12])
        if rlen != int(meta.header.record_length) or hlen != int(meta.header.start):
            raise dbf.DbfError(f"{filename}: header changed while reading")
        per = max(1, (4 * 1024 * 1024) // rlen)
        f.seek(hlen)
        index = 0
        while index < count:
            chunk = read_full(f, min(per, count - index) * rlen)
            if not chunk:
                break
            size += len(chunk)
            request_progress.tick()   # 按需请求读大表：有进展就续租
            for k in range(0, len(chunk) - rlen + 1, rlen):
                yield _BlockRecord(array("B", chunk[k:k + rlen]), meta, index)
                index += 1
                if index >= count:
                    break
    if index < count:
        raise dbf.DbfError(f"{filename}: {count - index} records missing at the end")
    key = f"{Path(filename).stem.upper()}@{_caller()}"
    got = SCAN_SECONDS.setdefault(key, [0.0, 0])
    got[0] += _time.time() - t0
    got[1] += size


def live_rows(table):
    """逐行 yield 表里**还算数**的记录(跳过软删行)。

    DBF 的删除是打标记不是抹数据:会计在 Express 里删掉一张单据,那几行仍躺在 .DBF 里,
    直到有人跑 PACK 才真消失。所以凡是问「这条业务记录还在不在」的查询——幂等查重、找已有
    客户/商品码复用、写后读回校验——都必须过这一层,否则会在一条 Express 里根本看不见的
    幽灵行上命中(2026-07-25 现场:客户删了 IV690531-001 再重推,幂等闸认下那条软删行,
    每次都报「已存在,跳过」,发票永远进不去)。

    反过来,「下一个可用编号是多少」必须把软删行也算上(见 _next_docnum / _next_code /
    _next_stkcod)——跳过它们就会把已删单据的号再发一次,新旧同号撞在一起。

    大表先一次读进内存再扫（``preload``），并按「表@模块」计数（12-06）；超过 ``PRELOAD_MAX_BYTES`` 的只读表按 4 MB 块读
    （:func:`block_rows`，12-11）。
    """
    if _blocks_instead(table):
        for r in block_rows(table):
            if not dbf.is_deleted(r):
                yield r
        return
    _note_scan(table)
    for r in table:
        if not dbf.is_deleted(r):
            yield r


def orgnum_to_branch5(v) -> str:
    """ARMAS/APMAS 的 ORGNUM 值 → 5 位分店号串('18'/18/'18.0'→'00018';空/非数字/越界→'00000' 总店)。

    唯一实现:匹配(master_create)与目录上报(catalog_probe)必须对同一个 ORGNUM 给出
    同一个分店号,各写一份迟早漂移。走数值转换而非剥字符:dbf 数字列可能带小数形态,
    '18.0' 剥字符会错成 '180'。
    """
    try:
        n = int(float(str(v).strip() or 0))
    except (TypeError, ValueError):
        n = 0
    if n < 0 or n > 99999:
        n = 0
    return f"{n:05d}"


# RECTYP:赊购 RR=3(未付)/ 现购 HP=1(已付)。
RECTYP = {"RR": "3", "HP": "1"}

# GLJNLIT.SEQIT 按分录角色定(标准答案全表一致:采购=0 / 进项税=3 / 应付=6)。
SEQIT = {"purchase": "0", "cost_change": "1", "input_vat": "3", "ap": "6"}

JNLTYP_PURCHASE = "04"  # 采购日记账
ISVAT_VATREC_INPUT = "P"  # 进项税(喂 ภ.พ.30)
TRNTYP_DEBIT = "0"
TRNTYP_CREDIT = "1"

# ── 销项(镜像采购·见 09/10)──────────────────────────────────
# RECTYP 按单别分:赊销 IV=3 / 现销 HS=1(镜像采购 RR=3/HP=1)。
# ⚠️ 旧版误设全表 '1'(参照的 DATAT 只有现销·零赊销)→ 报表筛 RECTYP=3 看不到赊销单。
# 逐列比对 57ASCRD 254 张真 IV 锁死:赊销=3。
SALES_RECTYP = {"IV": "3", "HS": "1"}
SALES_DOCTYPES = ("IV", "HS")  # IV=ขายเงินเชื่อ 赊销 / HS=ขายเงินสด 现销
JNLTYP_SALES = "03"  # 销售日记账
ISVAT_VATREC_OUTPUT = "S"  # 销项税(喂 ภ.พ.30 销项侧)
# 销项 GLJNLIT.SEQIT(逆向 gold HL580301-001):借方资产=2 / 贷收入=5 / 贷销项税=6。
SALES_SEQIT = {"asset": "2", "revenue": "5", "output_vat": "6"}
SALES_WRITE_TABLES = ("ISRUN", "ARTRN", "ISVAT", "GLJNL", "GLJNLIT", "ARBAL")

# 有明细行时额外要重建索引的主档(销项/采购共用):明细表 + 商品主档 + 科目映射。
# 新建对手方(ARMAS/APMAS)由写入方按方向另行追加。
MASTER_EXTRA_TABLES = ("STCRD", "STMAS", "ISACC")

# ── V1 安全明细(STCRD 单据明细行 · 直接科目行 · 不碰库存/成本)──────────────
# 逆向 gold IV0000004(Express 亲手建·服务行 42-15-00-00):明细落 STCRD,按 DOCNUM 挂单头,
# ARTRN.NXTSEQ 必须=明细行数(否则 Express 视作 0 行,清掉孤儿明细)。**无成本签名**:
# XUNITPR=0 / XTRNVAL=0 / MREM*/PHYBAL/LOT*=0 → Express 不推 COGS、不动库存余额。
# STKCOD 放收入/采购**科目码**(直接科目行,非真实存货码)→ 贷/借该科目,零库存影响。
STCRD_POSOPR = "9"  # gold 实写值(过账操作位)· 销货 IV 行
# 进货入库 / 采购明细行:Express 原生写 "0"。真账 69SINCER(2026-09-28 压测回读):RR 行 2247/2247 为 "0"、
# IV 行 2645/2645 为 "9"。此前采购也写 "9"(只照一张销货样本定的)。期初行未核实,照旧 "9"。
STCRD_POSOPR_PURCHASE = "0"
STCRD_DEFAULT_LOCCOD = "01"
# 库存单（STTRN，出入库第一期 B 段）：领用 OU 类 6、调整 JU 类 8（数量可正可负，S 盘 10-25 样本）
STCRD_POSOPR_ISSUE = "6"
STCRD_POSOPR_ADJUST = "8"
# 调整类（JU / PI）增加的那一行：Express 1.0.1.94 界面原生录入写 "1"，并成为新的一批（LOTBAL / LOTVAL / LUNITPR），减少的行仍是 "8"
# （11-18 服务器测试账套实录 JU0000001 / PI0000001，docs/work/2026-11-18-stock-express-parity.md 2.4 D3）。10-25 S 盘真账样本里也有
# 增加行写 "8" 的（来源未查清），以界面原生录入为准。
STCRD_POSOPR_RECEIVE = "1"
# 盘点调整 TK：Express 原生「ปรับปรุงยอดสินค้าตามที่ตรวจนับ」写 POSOPR ':'、FLAG 5（实录第 9 条 TK0000001）；
# 单头恒是 ':'，明细盘盈 ':'、盘亏 ';'（12-23 69EXP\\NLTTEST 原生 TK2400001；以前 CC 盘亏也写 ':'）
STCRD_POSOPR_COUNT = ":"
STCRD_POSOPR_COUNT_LOSS = ";"
STCRD_FLAG_COUNT = "5"
# 仓间调拨 RL：每件一对，调出那行 4、调入那行 3（单头 STTRN 也是 4；实录 RL0000001–0000003，4.6 / 4.6b）
STCRD_POSOPR_TRANSFER_OUT = "4"
STCRD_POSOPR_TRANSFER_IN = "3"
# 小助手写入的录入人(USERID / CREBY,C(8))。以前写 BIT9 —— 那是测试机所在事务所的真人账号,别的事务所没有这个人,
# 在本所又把推送记到一个真人名下。Express 打开账套不拿单据上的用户名去比对用户表(真实账套里大多数单据的录入人
# 都不在本机用户表,照常打开;2026-10-08 核对),所以写一个固定的、看得出是 Pearnly 写的名字。
# 11-07 起(用户「录入人应该记 exp 的账户人吧」):单头 USERID 与新建主档的建档人记这台电脑授权的 Express 账户名(``writer_id``),
# 取不到才记它;凭证头 GLJNL.CREBY 一律记它,当作「CC 写的」机器标记(认自己写的单看 ``is_pearnly`` 与 ``writer_id.cc_vouchers``)。
PEARNLY_USERID = "PEARNLY"


def is_pearnly(value) -> bool:
    """这个录入人 / 凭证建立人栏是不是 CC 的机器标记(``PEARNLY``)。"""
    return str(value or "").strip().upper() == PEARNLY_USERID

# OCR 自由文本单位 → Express 2 字符单位码(只作 unit_code.resolve 的后备,结果仍须是该账套的合法码)。
# 2026-10-08 按测试机 62 套真实账套改正:「ชิ้น」是 ชน(62/62,旧表写 ชิ 一套都没有)、「อัน」是 อน(62/62)。
_UNIT_MAP = {
    "ลิตร": "ลต",
    "ลต": "ลต",
    "l": "ลต",
    "liter": "ลต",
    "litre": "ลต",
    "ขวด": "ขด",
    "bottle": "ขด",
    "ถัง": "ถง",
    "ถง": "ถง",
    "ชิ้น": "ชน",
    "pcs": "ชน",
    "piece": "ชน",
    "pc": "ชน",
    "อัน": "อน",
    "กล่อง": "กล",
    "box": "กล",
    "แกลลอน": "กน",
    "gallon": "กน",
    "ชุด": "ชด",
    "set": "ชด",
    "กระป๋อง": "กป",
    "can": "กป",
}


def seqnum_text(seq) -> str:
    """STCRD.SEQNUM C(3)：照 Express 原生右对齐（"  1"）。Express 拼退货的 RDOCNUM 是「原单号 C(12) + 原单 SEQNUM 原样」，
    以前 CC 写左对齐（"1  "），Express 对着 CC 的单录退货时拼出来的是「HS690705-0011  」（验收 10-26 B3b 实录点 ①）。"""
    return str(seq).strip().rjust(3)


# 行号 / 序号 / 下一行号类字段：Express 原生一律按字段宽度右对齐（S 盘副本 121 本只读扫：STCRD.SEQNUM C(3)、GLJNLIT.SEQIT C(2)、
# ARTRN / APTRN / STTRN.NXTSEQ C(3) 等几乎全是右对齐，10-26）。ARTRNRM.SEQNUM C(8) 另有写法（「@1」/ 行号右对齐 3 位），写它时另定。
RIGHT_ALIGNED_FIELDS = ("SEQNUM", "SEQIT", "NXTSEQ")
# 按位置拼成的栏，打头的空格是内容，写的时候只去尾部空格（12-31 逐栏看过 108 本客户账套副本：别的字符栏打头的空格都是人录的，写新值照旧去掉）：
# - MLOTNUM：头 8 位是日期，那一批没有日期时原生就是 8 个空格；- RDOCNUM：头 12 位是单号；- CALSTA：第几位就是第几期，空格 = 这一期还没算过
LEADING_BLANK_FIELDS = ("MLOTNUM", "RDOCNUM", "CALSTA")


def append_native(table, row: dict) -> None:
    """往 Express 表追加一行，行号类字段（:data:`RIGHT_ALIGNED_FIELDS`）照原生右对齐。dbf 库写字符栏会去掉两头空格（"  1" 存成 "1  "），
    追加后按字节补写这几栏。"""
    from array import array

    from dbf.constants import LENGTH, START

    table.append(row)
    given = {key.upper(): value for key, value in row.items() if key.upper() in RIGHT_ALIGNED_FIELDS and value is not None}
    names = {field.upper(): field for field in table.field_names}
    wanted = [(names[key], str(value).strip()) for key, value in given.items() if key in names and str(value).strip()]
    if not wanted:
        return
    record = table[-1]
    for name, text in wanted:
        fielddef = record._meta[name]
        start, length = fielddef[START], fielddef[LENGTH]
        record._data[start:start + length] = array("B", text.rjust(length)[:length].encode("ascii"))
    record._update_disk()


append_stcrd = append_native  # STCRD 明细（以前的名字）


def journal_stamp(table, row: dict, *, userid=None, now=None) -> dict:
    """凭证稽核栏照原生补（11-16 原生取样：NLTTEST / 69EXP\\TEST 原生凭证每张都写「谁、哪天、几点录的」，我们写的这几栏全空）：

    - 单头 GLJNL（给了 ``userid``）：``CREDAT`` / ``CHGDAT`` = 录入当天，``USERID`` = 录入人（同单头 ARTRN / APTRN 的 USERID，
      ``writer_id`` 定的 Express 账户名，定不了记 PEARNLY）；``CREBY`` 不动——它是认 CC 写的凭证的机器标记（``writer_id.cc_vouchers``）；
    - 明细 GLJNLIT（没给 ``userid``）：``CHGDAT`` = 录入当天，``CHGTIM`` = 录入时刻 ``HHMM``（C(4)，同原生 ``1940``）。

    只补这张表有、``row`` 里没给的栏（老账套没有这一栏就不写）；回新的一份，不改传进来的。"""
    moment = now or _dt.datetime.now()
    names = {name.upper() for name in table.field_names}
    if userid is not None:
        extra = {"CREDAT": moment.date(), "CHGDAT": moment.date(), "USERID": str(userid or PEARNLY_USERID)[:8]}
    else:
        extra = {"CHGDAT": moment.date(), "CHGTIM": moment.strftime("%H%M")}
    given = {key.upper() for key in row}
    return {**row, **{key: value for key, value in extra.items() if key in names and key not in given}}


def with_salesman(row: dict, slmcod: str, fields) -> dict:
    """销货明细行带上单头的销售员（``STCRD.SLMCOD``）：S 盘副本 1033 套里单头有销售员的销货单，明细行 1024 万行与单头相同、
    约 4 千行空（11-12 只读统计）；没给销售员、账套没有这一栏都不动（同以前）。"""
    if slmcod and "SLMCOD" in fields:
        row = {**row, "SLMCOD": slmcod}
    return row


def unit_to_tqucod(unit: str) -> str:
    """OCR 单位 → Express TQUCOD(2 字符)。未识别返回 ''(留空,不乱填无效码)。"""
    return _UNIT_MAP.get((unit or "").strip().lower(), "")


def stcrd_detail_row(
    docnum: str,
    seqnum: int,
    docdat,
    account_code: str,
    party_code: str,
    name: str,
    qty: float,
    unit_price: float,
    amount: float,
    *,
    unit: str = "",
    loccod: str = STCRD_DEFAULT_LOCCOD,
    depcod: str = "",
    ref_no: str = "",
    posopr: str = STCRD_POSOPR,
) -> dict:
    """一条 STCRD 直接科目明细行(gold IV0000004 模板·无成本/无库存)。amount=行净额。

    `ref_no` = 单头 REFNUM(供应商票号)。真账镜像 17 套:采购行 RR 18168/18533、HP
    147/147 带它,销项行 IV 0/9266、HS 0/5492 一律留空 —— 所以采购侧传、销项侧不传,
    这是照抄 Express 自己的写法,不是"都填上更整齐"。Express 随程序发的库存卡报表按
    `IIF(STCRD->REFNUM # '  ', STCRD->REFNUM, STCRD->DOCNUM-'-'-STCRD->SEQNUM)` 取
    单据号列:留空 = 那一行在库存卡上只剩内部单号,对不上供应商票。
    """
    return {
        "STKCOD": account_code,
        "LOCCOD": loccod,
        "DOCNUM": docnum,
        "SEQNUM": seqnum_text(seqnum),
        "DOCDAT": docdat,
        "REFNUM": (ref_no or "")[:15],
        "DEPCOD": depcod,
        "POSOPR": posopr,
        "PEOPLE": party_code,
        "TRNQTY": float(qty),
        "TQUCOD": unit_to_tqucod(unit),
        "TFACTOR": 1.0,
        "UNITPR": float(unit_price),
        "DISCAMT": 0.0,
        "TRNVAL": float(amount),
        "NETVAL": float(amount),
        "XTRNQTY": float(qty),
        "XUNITPR": 0.0,  # 无成本 → 无 COGS
        "XTRNVAL": 0.0,
        "XSALVAL": float(amount),
        "STKDES": (name or "")[:50],
    }


def stcrd_nonstock_row(
    docnum: str,
    seqnum: int,
    docdat,
    stkcod: str,
    party_code: str,
    name: str,
    qty: float,
    unit_price: float,
    amount: float,
    *,
    unit: str = "",
    loccod: str = STCRD_DEFAULT_LOCCOD,
    depcod: str = "",
    ref_no: str = "",
    posopr: str = STCRD_POSOPR,
) -> dict:
    """一条 STCRD 非库存商品明细行(V2·STKCOD=非库存主档码·不动库存/无 COGS)。

    与直接科目行(stcrd_detail_row)区别:STKCOD 是商品主档码(非账码),且 X 字段=净额
    (XUNITPR=单价/XTRNVAL=金额·按 Express 原生**进货**非库存写法·实证 HP580101 非零;销货的非库存行原生 X=0,
    由 dbf_detail 改用 stcrd_detail_row 写)。无 COGS
    /无库存来自 STKTYP∈{3,4,5} 非库存主档 + LOT 字段全 0(本行不写 LOT*/MREM*/PHYBAL→默认 0)。
    """
    row = stcrd_detail_row(
        docnum,
        seqnum,
        docdat,
        stkcod,
        party_code,
        name,
        qty,
        unit_price,
        amount,
        unit=unit,
        loccod=loccod,
        depcod=depcod,
        ref_no=ref_no,
        posopr=posopr,
    )
    row["XUNITPR"] = float(unit_price)
    row["XTRNVAL"] = float(amount)
    return row


def stcrd_stock_out_row(
    docnum: str,
    seqnum: int,
    docdat,
    stkcod: str,
    party_code: str,
    name: str,
    qty: float,
    unit_price: float,
    amount: float,
    *,
    avg_cost: float,
    cogs: float,
    rem_bal: float,
    rem_val: float,
    unit: str = "",
    loccod: str = STCRD_DEFAULT_LOCCOD,
    depcod: str = "",
    ref_no: str = "",
) -> dict:
    """V2-b 库存出行:真扣客户库存 + 结转 COGS(移动均价·逆向 gold HS580101-001)。

    与非库存/直接科目行相反 —— 带**库存签名**:XUNITPR=均价成本、XTRNVAL=COGS、
    MREMBAL/MREMVAL=卖后结存(故 stcrd_no_stock_impact 返 False)。Express 据此扣库存、认成本。
    STKCOD=客户既有库存商品真实码(STKTYP=0),不是我们新建的码。
    """
    row = stcrd_detail_row(
        docnum,
        seqnum,
        docdat,
        stkcod,
        party_code,
        name,
        qty,
        unit_price,
        amount,
        unit=unit,
        loccod=loccod,
        depcod=depcod,
        ref_no=ref_no,
    )
    row["XUNITPR"] = float(avg_cost)  # 均价成本(≠0 → Express 结转 COGS)
    row["XTRNVAL"] = float(cogs)  # COGS = qty × 均价
    row["MREMBAL"] = float(rem_bal)  # 卖后库存结存(带库存签名 → 真动库存)
    row["MREMVAL"] = float(rem_val)
    return row


def stcrd_stock_in_row(
    docnum: str,
    seqnum: int,
    docdat,
    stkcod: str,
    party_code: str,
    name: str,
    qty: float,
    unit_cost: float,
    *,
    val: float,
    rem_bal: float,
    rem_val: float,
    unit: str = "",
    loccod: str = STCRD_DEFAULT_LOCCOD,
    depcod: str = "",
    ref_no: str = "",
    posopr: str = STCRD_POSOPR,
) -> dict:
    """一条 STCRD 入库行(库存签名·镜像 stcrd_stock_out_row 但方向为「进」)。

    把货以真实单位成本入库:TRNQTY/XTRNQTY=+数量、XUNITPR=单位成本、XTRNVAL=**本行**入库货值
    (val)、MREMBAL/MREMVAL=入库后结存(带库存签名 → Express 认作真实库存·可卖),故
    stcrd_no_stock_impact 返 False。party_code=供应商码(期初无对手方则传空)。
    val 与 rem_val 分开传:期初从 0 起算两者相等,进货入既有库存时 rem_val=旧货值+val。
    金额单一事实源:caller 已用 decimal 量化好 val/rem_val,行内直接复用(与兄弟
    stcrd_stock_out_row 同约定·不在行层重算/float 取整·守「钱用 decimal」基线)。
    """
    row = stcrd_detail_row(
        docnum,
        seqnum,
        docdat,
        stkcod,
        party_code,
        name,
        qty,
        unit_cost,
        float(val),
        unit=unit,
        loccod=loccod,
        depcod=depcod,
        ref_no=ref_no,
        posopr=posopr,
    )
    row["XUNITPR"] = float(unit_cost)  # 单位成本(≠0 → 带成本基础)
    row["XTRNVAL"] = float(val)
    row["MREMBAL"] = float(rem_bal)  # 入库后库存结存(库存签名 → 真动库存)
    row["MREMVAL"] = float(rem_val)
    return row


def stcrd_stock_entry_row(
    docnum: str,
    seqnum: int,
    docdat,
    stkcod: str,
    name: str,
    qty: float,
    unit_cost: float,
    *,
    val: float,
    rem_bal: float,
    rem_val: float,
    posopr: str,
    unit: str = "",
    loccod: str = STCRD_DEFAULT_LOCCOD,
    depcod: str = "",
    accnumdr: str = "",
    accnumcr: str = "",
) -> dict:
    """一条库存单（STTRN）的 STCRD 明细行（S 盘 10-25 样本 6907GIZ / 69SKCHE）：领用 POSOPR=6、数量为正、带 ACCNUMDR；
    调整 POSOPR=8、数量与货值带正负号、带 ACCNUMCR。UNITPR / XUNITPR = 单位成本，TRNVAL / XTRNVAL = 本行货值，
    MREMBAL / MREMVAL = 写后结存（库存签名，Express 认作真动库存）。没有对方（PEOPLE 空）、没有售价（XSALVAL 0）。"""
    return {
        "STKCOD": stkcod,
        "LOCCOD": loccod,
        "DOCNUM": docnum,
        "SEQNUM": seqnum_text(seqnum),
        "DOCDAT": docdat,
        "DEPCOD": depcod,
        "POSOPR": posopr,
        "TRNQTY": float(qty),
        "TQUCOD": unit_to_tqucod(unit),
        "TFACTOR": 1.0,
        "UNITPR": float(unit_cost),
        "TRNVAL": float(val),
        "NETVAL": float(val) if posopr == STCRD_POSOPR_ADJUST else 0.0,
        "XTRNQTY": float(qty),
        "XUNITPR": float(unit_cost),
        "XTRNVAL": float(val),
        "MREMBAL": float(rem_bal),
        "MREMVAL": float(rem_val),
        "ACCNUMDR": accnumdr,
        "ACCNUMCR": accnumcr,
        "STKDES": (name or "")[:50],
    }


_STOCK_IMPACT_FIELDS = (
    "PHYBAL",
    "MREMBAL",
    "MREMVAL",
    "LOTBAL",
    "LOTVAL",
    "LUNITPR",
    "MLOTNUM",
)


def stcrd_no_stock_impact(rec) -> bool:
    """该 STCRD 行是否零库存影响:所有 LOT/库存余额字段为 0/空(=不动库存、不产 COGS)。
    缺字段(合成表 vs 真表)宽容跳过。直接科目行与非库存行都应满足。"""
    for f in _STOCK_IMPACT_FIELDS:
        try:
            v = rec[f]
        except Exception:
            continue
        if isinstance(v, str):
            if v.strip():
                return False
        elif v and float(v) != 0:
            return False
    return True


def _norm_dir(p: str | Path) -> str:
    """目录归一(分隔符 + 尾斜杠 + 大小写):UNC 正/反斜杠差异抹平后精确比。"""
    return str(p).replace("/", "\\").rstrip("\\").lower()


def path_ambiguity(p: str | Path) -> str:
    """路径若会被系统"再解释一遍"就返回解释后的真实落点;不会则返回空串(安全)。

    Windows 致命坑:UNC 少写一个反斜杠(`\\\\srv\\share` 写成 `\\srv\\share`),系统当成
    **当前盘根目录**下的路径(`C:\\srv\\share`)。这类路径不会报错 —— 只会把记账静默写进
    本机一个假目录,程序一路报"成功",几个月后才被发现账没进 ERP。2026-07-23 真实踩过:
    机器上存在 `C:\\accserver\\ACCOUNT\\...` 这么一棵影子账套树,把排查带偏了大半天。

    判据:`abspath` 后与原值不同 = 系统重新解释过 = 危险。
    """
    s = str(p or "").strip()
    if not s:
        return ""
    resolved = os.path.abspath(s)
    return "" if _norm_dir(resolved) == _norm_dir(s) else resolved


def account_dir_allowed(account_dir: str | Path, selected_dir: str = "") -> bool:
    """写盘目标目录闸:目标须**精确** == 客户所选账套目录(配对锁定)且路径无歧义。

    `selected_dir` = config.account_dir(客户从探测列表选的那家)。这不是"批不批准",
    是"别写错地方":目标 == 所选 → 放行;不等 → 拒(防我们映射 bug 串账套)。
    缺所选(空)→ **fail-safe 拒写**(没选不能瞎写)。无 DATAT 写死、无白名单回落。
    另拒"会被系统改写的路径"(见 path_ambiguity)——否则写进本机影子目录还报成功。
    """
    s = (selected_dir or "").strip()
    if not s:
        return False
    if path_ambiguity(account_dir) or path_ambiguity(s):
        return False
    return _norm_dir(account_dir) == _norm_dir(s)


# 写入器追加/更新时要写的表(STCRD 存货卡留增量,本期非存货/费用不碰)。
WRITE_TABLES = ("ISRUN", "APTRN", "ISVAT", "GLJNL", "GLJNLIT", "APBAL")

# 载荷 4(带仓库码)的单另外要写的表:各仓结存。只在这类单上多备份、动过才多重建索引、写完读回核对
# (stock_location),没带仓库码的单不碰,与以前逐字节相同。
LOCATION_TABLES = ("STLOC",)

# 直写会动的表清单(采购 / 销项过账表 + 自建主档 + 存货 + 科目余额)。12-04 照写起不再写前整表备份(记录器按撤销日志只撤自己写的行),
# 这几份清单只留给验收与回归脚本当「允许变化的表」用。
BACKUP_TABLES = (
    "ISRUN",
    "APTRN",
    "ARTRN",
    "ISVAT",
    "GLJNL",
    "GLJNLIT",
    "APBAL",
    "ARBAL",
    "APMAS",
    "ARMAS",
    "STCRD",
    "STBAL",
    # V2:ensure_item 建非库存主档 + 科目映射,纳入回滚范围(写失败回滚要撤掉建出的主档)。
    "STMAS",
    "ISACC",
    # 科目余额表：写完分录把对应格标待重算（``glbal_mark``，改已有行的一个字符，不重建索引），回滚要还原
    "GLBAL",
)

# 按方向的清单(进项 / 销项)。
# 进项不写 ARTRN/ARBAL/ARMAS,销项不写 APTRN/APBAL/APMAS;其余(流水号/税/分录/库存/主档)两边都可能写。
PURCHASE_BACKUP_TABLES = tuple(t for t in BACKUP_TABLES if t not in ("ARTRN", "ARBAL", "ARMAS"))
SALES_BACKUP_TABLES = tuple(t for t in BACKUP_TABLES if t not in ("APTRN", "APBAL", "APMAS"))

# 合成表规格搬去 table_specs(本模块只留真机写盘要用的口径);import 路径不变。
TABLE_SPECS = _TABLE_SPECS


# 余额表月桶列名搬去 fiscal_period:桶列号是 ISPRD 财年期号(还带 CY/NY 两个年槽),
# 这里原先那两个函数从单号里取日历月、恒写 CY 组,对非 1 月起账的账套 100% 错位,对 CY
# 不等于当前公历年的账套整年错槽。


def be_yymmdd_to_greg(yymmdd: str) -> _dt.date:
    """佛历 YYMMDD(2 位年)→ 公历 date。例 '581231' → 2015-12-31。

    2 位佛历年按 25xx 解:greg = 1957 + yy(58→2015, 69→2026)。
    """
    s = str(yymmdd or "").strip()
    if not (len(s) == 6 and s.isdigit()):
        raise ValueError(f"bad BE yymmdd: {yymmdd!r}")
    yy, mm, dd = int(s[0:2]), int(s[2:4]), int(s[4:6])
    return _dt.date(1957 + yy, mm, dd)
