# -*- coding: utf-8 -*-
"""共享增量写（照 Express 原生的写法，12-03 NLT #1 / #4；评估 ``docs/work/2026-12-03-nlt-shared-write.md``）。

写路先把一张单要动的行算成一份**操作清单**，再交给随包的 Harbour 程序（``cdx_reindex_runner.exe APPLY``）一次执行：
共享打开表与结构化 CDX、按 FoxPro / VFP 的锁规则加锁（与 Express 同位，11-12 实验 P0 / a0）、索引由 DBFCDX 增量维护。
不整表备份、不整表重建、不整份覆盖回滚。

三种操作：

- :class:`Append` 追加一行（值已算好，行号类字段照原生右对齐）；
- :class:`Swap` 比对后改：锁行 → 锁内重读 → 每个字段的当前值都等于 ``old`` 才写 ``new``，有一个不等整批停下（别人刚改过，
  例：Express 刚取过号、刚收过这张发票）；
- :class:`Add` 按增量加：锁行 → 锁内重读 → 加上去（客户余额、月桶、各仓 / 主档结存；别人同时加的照样算进去）。带 ``expect``
  （读到的旧值 → 算好的新值）时锁内当前值仍是旧值就照原样写那个新值（与比对后改逐字节相同），不是才按增量加；
- :class:`Latest` 取较晚：锁行 → 锁内重读 → 当前日期为空或早于给定的才写（最后进货 / 销货 / 变动日）。

增量与取较晚的栏，runner 回报锁内写下的值（``set=``），读回按它核（:func:`reported`）。

执行时每一步先记撤销信息再动手；任一步失败立即停、按倒序撤销：追加的行把值写回（被打断的空白行也补上，使它进索引）再打删除
标记，比对后改的写回旧值，按增量加的减回。撤销后留下带删除标记的行和用掉的单号（Express 自己作废单据也留痕）。

开发 / 测试（合成表没有 Express 结构化 CDX，``cdx_reindex.dbf_fallback_allowed``）用 :func:`apply_with_dbf`：同一套语义、Python
``dbf`` 库执行、不碰索引。正式包缺 runner 时整单拒写（``REINDEX_UNAVAILABLE``）。
"""
from __future__ import annotations

import contextlib
import copy
import contextvars
import datetime as _dt
import json
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import dbf

from . import cdx_reindex
from . import watchdog
from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

# 探占用到写完的上限（秒）：低于 Express 开窗口到第一次加锁最快的约 6 秒（11-12 实验 e1），超过记告警（主会话 12-03）
SLOW_SECONDS = 5.0
# runner 一次 APPLY 的时限：跨网络实测一张单 2–7 秒（12-04 办公时段最慢一笔约 6 秒）；网络盘断开时单个动作最长约 18–19 秒才报错
# （11-12 d2）。到时限**不结束 runner**（结束可能落在写页面的半中间，留半页索引），只记「结果待定」，等它自己结束后照常按输出与读回
# 定结果（12-04 主会话）。runner 保证自己会结束：拿表头 / 索引锁前先探、不进 Harbour 的无限等待，一次 APPLY 累计等锁最多 30 秒
# （额度用完回「撞上」撤回），撤回另有 30 秒
APPLY_TIMEOUT_SECONDS = 60
# 过了时限以后一直等到它结束（D-281）：热门物料一张单要连带改几千上万处，网络盘上每处约 32 毫秒，写几分钟是正常的；以前到 150 秒就不等，
# 它随后自己写完，单先出现、CC 下次启动又按「没读回核对过」撤掉。只有连着这么久一点进展都没有（:func:`_runner_progress`）才当它真卡住：
# 等锁一份额度 30 秒 + 断网时单个动作约 19 秒 + 余量。这时仍不结束 runner（同上），只是 CC 不再等：按「结果待定、没撤干净」报（不重试、
# 转人工），临时目录与撤销日志留着，等它自己结束了再按它留下的输出或撤销日志收尾
RUNNER_STALL_SECONDS = 90
RUNNER_SCREEN_SECONDS = 150   # 在托盘界面线程里等的（:func:`before_update`）最多这么久：再等界面就一直没反应；没完的下次再看
RUNNER_LOOK_SECONDS = 5    # 过了时限后隔多久看一次有没有进展
WRITER_AFTER_SECONDS = 300  # 写久了的那张写完之后，读回与收尾最多再给看门狗留这么久
RUNNER_SAY_SECONDS = 60    # 隔多久往日志写一句还在写
# runner 等一行的锁最多多久（秒）：Express 录单时会锁住对方主档那一行到保存（11-12 P0），探过占用后正常拿得到
ROW_LOCK_SECONDS = 10

Value = Union[str, int, float, Decimal, _dt.date, bool, None]


@dataclass(frozen=True)
class Append:
    table: str
    values: Dict[str, Value]
    native: bool = True      # 行号类字段照原生右对齐（``dbf_schema.append_native``）；False = 同 ``table.append`` 原样写
    verbatim: Tuple[str, ...] = ()   # 这几栏按原样字节写（不去两头空白、不右对齐；例：ARTRNRM.SEQNUM 原生「  1     」）


@dataclass(frozen=True)
class Swap:
    table: str
    recno: int                                   # 1 起（同 Express / Harbour）
    changes: Dict[str, Tuple[Value, Value]]       # 字段 → (旧值, 新值)


@dataclass(frozen=True)
class Add:
    table: str
    recno: int
    deltas: Dict[str, Decimal]
    # 栏 → (读到的旧值, 算好的新值)：锁内当前值仍等于旧值时照写这个新值（无并发时与比对后改逐字节相同，含 B 栏双精度的最后一位与
    # N 栏小数位）；不等（别人刚加过）才按增量加。没给的栏只按增量加
    expect: Dict[str, Tuple[Value, Value]] = field(default_factory=dict)


@dataclass(frozen=True)
class Latest:
    """取较晚（日期栏，例 STLOC.LPURDAT / LSELDAT / LMOVDAT）：锁内当前值为空或早于给定日期才写；撤回时当前值仍是我们写的才写回
    写前值，被人又改过就留对方的值（12-04 照写：纯「取较晚」的栏不该因 Express 同时存同一件品而整单撤回）。"""
    table: str
    recno: int
    dates: Dict[str, _dt.date]


@dataclass(frozen=True)
class Delete:
    """打删除标记（同 Express 作废留痕）：锁行 → 删 → 解锁；撤销 = 取消删除标记。"""
    table: str
    recno: int


@dataclass(frozen=True)
class Unique:
    """本单号唯一（12-04 撞号）：``table`` 的 ``field`` 栏取号时表里有 ``since`` 行；之后别人新追加的行（不是本批追加的）里出现
    同一个号（含软删行），或这一栏还是空白（别人正在存单：Express 先追加空白行、再取号填号），就是撞上——整批撤回、稍后重写，
    重写时重新取号。runner 在⓪预检和②最终持锁段（计数器那一行已锁住）各核一次；写完读回再核一次（:func:`check_unique`）。
    不写任何东西。

    ``more``：多栏键的其余几栏（code review 1204 第 7 条：首建 STLOC 品×仓、GLBAL 科目×部门时 Express 同时首建同键会留两行）——
    之后别人新追加的未删行里**每一栏**都等于本单的值才算撞上（软删行不算；「空白 = 别人正在存」只对单栏单号）。

    ``after=False``：只在落盘的持锁段核，写完不再核——核的不是「不许再有」，是「算的时候没看到」（同一件货别人只追加了库存卡、结存还没改，
    ``stock_settle``，D-278）。我们写完以后别人再存这件货是正常的，不能因此撤掉写好的单。"""
    table: str
    field: str
    value: str
    since: int
    more: Tuple[Tuple[str, str], ...] = ()
    after: bool = True

    def pairs(self) -> Tuple[Tuple[str, str], ...]:
        return ((self.field, self.value),) + tuple(self.more)

    def label(self) -> str:
        """撞上时报的栏名：单栏 ``DOCNUM``，多栏 ``STKCOD+LOCCOD``（runner 输出同样写法，快速重试按它认）。"""
        return "+".join(name.upper() for name, _value in self.pairs())

    def hit(self, row) -> Optional[str]:
        """新追加的一行（不是本批的）撞上没有：``taken`` / ``pending``（单栏空白，别人正在存）/ None。"""
        if not self.more:
            have = str(row[self.field] or "").strip()
            return "pending" if not have else "taken" if have == str(self.value).strip() else None
        if dbf.is_deleted(row):
            return None
        same = all(str(row[name] or "").strip() == str(value or "").strip() for name, value in self.pairs())
        return "taken" if same else None


Op = Union[Append, Swap, Add, Latest, Delete, Unique]


class Conflict(Exception):
    """比对后改时当前值不是预期的旧值（别人刚改过）：已撤销，什么都没留下。调用方按「等账套」稍后再试。"""


class NumberTaken(Conflict):
    """写完读回时发现本单号在我们取号之后被别人也用了（Express 在我们写的同时存了同号的单）：已撤回，稍后重写时重新取号。"""


class ApplyError(Exception):
    """执行失败（打不开表、锁等不到、写不进去、runner 不在）。``undone`` = 已按撤销日志撤干净；``timeout`` = runner 超过时限
    才自己结束（没被结束，结果按它的输出定）。"""

    def __init__(self, message: str, *, undone: bool, timeout: bool = False):
        super().__init__(message)
        self.undone = undone
        self.timeout = timeout
        self.folder: Optional[Path] = None   # 没撤干净的写入目录：表放开后接着撤（:func:`finish_undo`）


@dataclass
class Applied:
    """执行结果：每个追加操作落在第几行（与清单里的 :class:`Append` 一一对应）、用时。写完还要读回：读回不符时调用方
    :meth:`rollback`（按撤销日志撤回），确认无误后 :meth:`close`（丢掉撤销日志）。"""

    appended: List[Tuple[str, int]] = field(default_factory=list)
    seconds: float = 0.0
    _undo: Optional[object] = None
    _cleanup: Optional[object] = None
    folder: Optional[Path] = None   # 这次的写入目录（runner）；开发回落没有
    notes: Dict[str, List[str]] = field(default_factory=dict)   # :func:`commit` 写后核对的结果（例：``express_unbalanced``）
    swapped: Dict[Tuple[str, int], Dict[str, Value]] = field(default_factory=dict)   # 本批写过的 (表, 行号) → {栏: 写入的值}（比对后改 + 追加 + 回报）
    # runner 回报的锁内结果：按增量加 / 取较晚的栏实际写下（或留下）的值，(表, 行号) → {栏: 值}；读回的期望值取这个（:func:`reported`）
    reported: Dict[Tuple[str, int], Dict[str, Value]] = field(default_factory=dict)
    since: Dict[str, int] = field(default_factory=dict)   # commit 动手前各追加表的行数：之后的新行里不是我们的 = 别人这段时间写的
    # 提交前整件重算（``stock_settle``）改过的格 (表, 行号, 栏)，与成本因此变了的本单单号：读回照最后写下的值核，不照各写路先前算的
    settled: set = field(default_factory=set)
    recosted: set = field(default_factory=set)
    late: bool = False   # runner 超过时限才自己结束（记过「结果待定」）；结果仍按输出与读回定

    def rollback(self) -> bool:
        """按撤销日志撤回这次写的全部内容；撤干净回 True。撤回本身出错（runner 起不来、输出读不到……）回 False：没撤干净，
        调用方按 ``ERR_UNDO_INCOMPLETE`` 转人工，不能当撤干净了稍后重写（code review 1204 第 2 条）。"""
        undo, self._undo = self._undo, None
        if undo is None:
            return True
        try:
            return bool(undo())
        except Exception:
            log.exception("[shared-write] the undo itself failed; treated as not undone")
            return False

    def close(self) -> None:
        """读回无误：丢掉撤销日志（runner 的临时目录一并删掉，否则下次启动会被当成没做完的写入撤回）。"""
        self._undo = None
        cleanup, self._cleanup = self._cleanup, None
        if cleanup is not None:
            cleanup()


def recno(record) -> Optional[int]:
    """``dbf`` 记录 → 1 起的行号；本单待追加行（:class:`PendingRow`，还没有行号）回 None——要改它用 ``rec.update(row.handle, …)``。"""
    if isinstance(record, PendingRow):
        return None
    return dbf.recno(record) + 1


def tables(ops: Iterable[Op]) -> Tuple[str, ...]:
    seen: List[str] = []
    for op in ops:
        if op.table.upper() not in seen:
            seen.append(op.table.upper())
    return tuple(seen)


# ── 值的编码（交给 runner 的清单文件，每个值都是十六进制，免得分隔符与泰文编码出错） ───────────────────────


@dataclass(frozen=True)
class _Field:
    kind: str
    length: int
    decimals: int


def _structure(account_dir: Path, table: str) -> Dict[str, _Field]:
    t = S.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        out = {}
        for name in t.field_names:
            info = t.field_info(name)
            out[name.upper()] = _Field(chr(info[0]), int(info[1]), int(info[2]))
        return out
    finally:
        t.close()


def _text(name: str, kind: _Field, value: Value, right: bool = True, written: bool = True) -> str:
    """一个字段值 → runner 认的文字（之后再转十六进制）。"""
    if kind.kind == "C":
        # 同 ``dbf`` 库写字符栏：两头空白（含不换行空格 \xa0）先去掉（``dbf.tables.update_character``），写出的字节与以前的直写一致
        text = "" if value is None else (str(value).strip() if written else str(value))
        if written and name in S.LEADING_BLANK_FIELDS and text:   # 没有日期的批号以空格打头：去掉就不是那一批了，读回对不上整单撤回（12-31）
            text = str(value).rstrip()
        if right and name in S.RIGHT_ALIGNED_FIELDS and text:
            text = text.rjust(kind.length)
        return text
    if kind.kind in "NF":
        if value is None and written:
            return ""   # 同 dbf 库：None 写成全空白（W4：作废把 GLJNLIT.AMOUNT 写成 None）
        number = Decimal(str(value or 0))
        return f"{number:.{kind.decimals}f}"
    if kind.kind in "BYI":
        number = Decimal(str(value or 0))
        return format(number, "f")
    if kind.kind == "D":
        if value is None:
            # 比对用的旧值（written=False）：空日期照 runner ``DToS`` 的样子写 8 个空格，否则空日期栏（STMAS.LASUPD、STLOC.TAKDAT）
            # 一比就「被人改过」整单撤回（12-04 测试机2 真 runner）；要写的新值空串 = 空日期
            return "" if written else " " * kind.length
        return value.strftime("%Y%m%d")
    if kind.kind == "L":
        return "T" if value else "F"
    raise ValueError(f"field {name} type {kind.kind} is not written by shared write")


def _hex(name: str, kind: _Field, value: Value, right: bool = True, written: bool = True) -> str:
    raw = _text(name, kind, value, right, written).encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)
    if kind.kind == "C":
        raw = raw[:kind.length]
    return raw.hex().upper()


def _raw_hex(kind: _Field, value: Value) -> str:
    """按原样字节（``Append.verbatim``）：不去空白、不右对齐，只截到栏宽。"""
    return ("" if value is None else str(value)).encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)[:kind.length].hex().upper()


def _pairs(account_dir: Path, structures: Dict[str, Dict[str, _Field]], table: str, values: Dict[str, Value]):
    fields = structures.get(table)
    if fields is None:   # 不用 setdefault：它的第二个参数每次都先算，一张单改几千处就把表开关几千次（12-31 网络盘）
        fields = structures[table] = _structure(account_dir, table)
    out = []
    for name, value in values.items():
        key = name.upper()
        if key not in fields:
            continue   # 老账套没有这一栏：照旧不写
        out.append((key, fields[key], value))
    return out


# 派生栏：由同一行别的栏算出来的数（STMAS.UNITPR = TOTVAL / TOTBAL；STCRD.LUNITPR 同理）。撤回时这一栏在我们写完后又被别人改过，
# 不能像数量、金额、余额那样「减回差额」——留对方写的值（对方是按含我们在内的合计算的，撤回后合计已准，平均单价由 Express 下一笔
# 或重算再算；runner 里照 Express 的舍入重算容易算错），并记进 notes（``undo_kept``）。清单里栏名后加 ``~`` 标出（runner 认）。
# 商品最近进价 / 售价与它们的单位倍数同样不能减差额（减出来是一个谁都没录过的价）：留对方刚录的（12-23，``last_price``）。
DERIVED_FIELDS = frozenset({"UNITPR", "LUNITPR", "LPURPR", "LPURFAC", "LSELLPR", "LSELLFAC"})


# 商品主档最近价的两组（同 ``last_price._FIELDS``）：一组是同一张单的价、单位、倍数、折扣、日期，拆开就没有意义。撤回时一组里有一栏不再是我们写的，
# 整组都留对方的，不逐栏还原（逐栏还原会拼出「对方的新价 + 更早的旧单位」，下次手工录带出来，12-24 D-89）
PRICE_TABLE = "STMAS"
PRICE_GROUPS = (("LPURPR", "LPURQU", "LPURFAC", "LPDISC", "LPURDAT"), ("LSELLPR", "LSELLQU", "LSELLFAC", "LSDISC", "LSELDAT"))


def _groups_to_keep(table: str, ours: Dict[str, bool]) -> set:
    """这一行撤回时整组不动的栏。``ours``：本次写过的栏 → 现在还是不是我们写的值。"""
    if table.upper() != PRICE_TABLE:
        return set()
    return {name for group in PRICE_GROUPS if any(ours.get(name) is False for name in group) for name in group}


def plan_text(account_dir: Path, ops: Sequence[Op]) -> str:
    """操作清单 → runner 的清单文件（一行一个操作，``|`` 分隔，值都是十六进制）：

    ``A|表|字段=值;…``、``S|表|行号|字段=旧值>新值;…``、``D|表|行号|字段=增量[@旧值>新值];…``、``M|表|行号|字段=日期;…``、
    ``U|表|取号时行数|字段=值``（本单号唯一，:class:`Unique`）。"""
    structures: Dict[str, Dict[str, _Field]] = {}
    lines = []
    for op in ops:
        if isinstance(op, Append):
            keep = {name.upper() for name in op.verbatim}
            # 数字栏值为 None 不进清单：runner 追加的新行本来就是全空白，传空串它会按 Val("") 写成 0（W3 跨年退货复制客户档 TAXRAT，12-04）
            parts = [f"{key}={_raw_hex(kind, value) if key in keep else _hex(key, kind, value, op.native)}"
                     for key, kind, value in _pairs(account_dir, structures, op.table, op.values)
                     if not (value is None and kind.kind in "NFBYI")]
            lines.append(f"A|{op.table.upper()}|{';'.join(parts)}")
        elif isinstance(op, Delete):
            lines.append(f"X|{op.table.upper()}|{op.recno}")
        elif isinstance(op, Unique):
            wanted = op.pairs()
            pairs = _pairs(account_dir, structures, op.table, dict(wanted))
            if len(pairs) != len(wanted):
                raise ValueError(f"unique check: {op.table} has no field {op.label()}")
            parts = [f"{key}={_hex(key, kind, value, right=False)}" for key, kind, value in pairs]
            lines.append(f"U|{op.table.upper()}|{int(op.since)}|{';'.join(parts)}")
        elif isinstance(op, Swap):
            pairs = _pairs(account_dir, structures, op.table, {k: v for k, v in op.changes.items()})
            # 比对用的旧值照读到的原样（开头的空格是数据，例：GLBAL 计算状态栏没算过的位）；要写的新值同 dbf 库去两头空白
            parts = [f"{key}{'~' if key in DERIVED_FIELDS else ''}={_hex(key, kind, old, written=False)}>{_hex(key, kind, new)}"
                     for key, kind, (old, new) in pairs]
            lines.append(f"S|{op.table.upper()}|{op.recno}|{';'.join(parts)}")
        elif isinstance(op, Latest):
            pairs = _pairs(account_dir, structures, op.table, dict(op.dates))
            parts = [f"{key}={_hex(key, kind, day)}" for key, kind, day in pairs if day is not None]
            lines.append(f"M|{op.table.upper()}|{op.recno}|{';'.join(parts)}")
        else:
            pairs = _pairs(account_dir, structures, op.table, dict(op.deltas))
            expect = {name.upper(): pair for name, pair in op.expect.items()}
            parts = []
            for key, kind, delta in pairs:
                part = f"{key}={format(Decimal(str(delta)), 'f').encode('ascii').hex().upper()}"
                if key in expect:   # 旧值照比对后改的比对写法、新值照它的写法（无并发时字节相同）
                    old, new = expect[key]
                    part += f"@{_hex(key, kind, old, written=False)}>{_hex(key, kind, new)}"
                parts.append(part)
            lines.append(f"D|{op.table.upper()}|{op.recno}|{';'.join(parts)}")
    return "\n".join(lines) + "\n"


# ── 执行 ────────────────────────────────────────────────────────────────────────────────────────


class RunnerMissing(ApplyError):
    """正式包缺 runner：一个字节没写，整单拒写、转人工（同 ``REINDEX_UNAVAILABLE``）。"""


def apply(account_dir, ops: Sequence[Op]) -> Applied:
    """执行一份操作清单。失败抛 :class:`Conflict` / :class:`ApplyError`（都已按撤销日志撤回，``undone`` 说明撤干净没有）。
    成功后调用方读回：不符就 ``rollback()``，无误 ``close()``。"""
    started = time.monotonic()
    if cdx_reindex.runner_available():
        result = _apply_with_runner(Path(account_dir), ops)
    elif cdx_reindex.dbf_fallback_allowed():
        result = apply_with_dbf(Path(account_dir), ops)
    else:
        raise RunnerMissing(f"cdx_reindex_runner missing: {cdx_reindex.runner_path()}", undone=True)
    result.seconds = round(time.monotonic() - started, 2)
    result.swapped = {(op.table.upper(), op.recno): {name.upper(): new for name, (_old, new) in op.changes.items()}
                      for op in ops if isinstance(op, Swap)}
    # 本批追加的行也算「我们写的」（W4 12-04：新建库位当天 Express 同时存同一件品，改的是我们刚追加的 STLOC 行）
    for op, (table, number) in zip((op for op in ops if isinstance(op, Append)), result.appended):
        result.swapped.setdefault((str(table).upper(), int(number)), {}).update(
            {name.upper(): value for name, value in op.values.items()})
    # 按增量加 / 取较晚：锁内实际写下的值（runner 回报）也算「我们写的」，读回按它核
    for key, values in result.reported.items():
        result.swapped.setdefault(key, {}).update(values)
    return result


def _apply_with_runner(account_dir: Path, ops: Sequence[Op]) -> Applied:
    folder = _new_folder()
    plan, undo, out = folder / "plan.txt", folder / "undo.txt", folder / "out.log"
    plan.write_text(plan_text(account_dir, ops), encoding="ascii")
    (folder / ACCOUNT_FILE).write_text(str(account_dir), encoding="utf-8")   # 崩溃后启动恢复（recover_leftovers）认账套
    _note_task(folder, ops)
    done = False
    try:
        try:
            late = _run_runner([str(cdx_reindex.runner_path()), "APPLY", str(account_dir), str(plan), str(undo),
                                str(ROW_LOCK_SECONDS), str(out)], "APPLY", folder)
        except RunnerAbandoned as exc:
            # 不能这时另起 UNDO（APPLY 还在跑）：按没撤干净报、目录留给下次启动（等它结束后按输出 / 撤销日志收尾）
            raise ApplyError(str(exc), undone=False, timeout=True) from None
        text = out.read_text(encoding="cp874", errors="replace") if out.exists() else ""
        try:
            result = _result(text, ops)
        except ApplyError as exc:
            exc.timeout = late
            if exc.undone or "undone=" in text:
                if not exc.undone:   # runner 自己撤了没撤干净：日志只留没撤成的步骤，目录留给下次启动重撤（第 5 条）
                    _narrow_undo_log(undo, folder, text)
                raise
            # runner 没说撤没撤（崩溃、没跑完、版本不认这个动作）：照它留下的撤销日志撤一遍；日志是空的就是什么都没写
            raise ApplyError(str(exc), undone=_undo_with_runner(account_dir, plan, undo, folder), timeout=late) from None
        result.late = late
        done = True

        def rollback() -> bool:
            undone = False
            try:
                undone = _undo_with_runner(account_dir, plan, undo, folder)
                return undone
            finally:
                if undone:
                    _mark_and_remove(folder, UNDONE_FILE)
                else:   # 没撤干净：撤销日志留着，下次启动按它重撤或转人工（code review 1204 第 5 条）
                    _keep(folder)

        result._undo = rollback
        result._cleanup = lambda: _commit_folder(folder)
        result.folder = folder
        return result
    except ApplyError as exc:
        if not exc.undone:
            exc.folder = folder
            _keep(folder)
            done = True
        raise
    finally:
        if not done:
            _remove(folder)


ACCOUNT_FILE = "account.txt"
TASK_FILE = "task.json"          # 这次写的是哪件推送任务、写成哪个单号（:func:`for_task`）：写成的那一刻就记进 task_journal
MANUAL_FILE = "manual"           # 撤回中途 runner 没说撤没撤（崩溃）：不知道哪步已撤，启动恢复不自动重撤，留给人核对
COMMITTED_FILE = "committed"     # 读回无误的提交标记：目录没删干净时，启动恢复看到它只清目录、不撤回（code review 1204 第 4 条）
UNDONE_FILE = "undone"           # 已撤干净的标记：目录没删干净时，启动恢复看到它只清目录、不再撤第二遍（按增量的步骤撤两遍会多减）
_MARKERS = (COMMITTED_FILE, UNDONE_FILE)
RUNNER_PID_FILE = "runner.pid"   # 正在跑的 runner 进程号（APPLY / UNDO 各写一次，后写的盖前的）
LEFTOVER_PREFIX = "pearnly-apply-"
# 写入目录放哪（A14，12-27）：``%APPDATA%\\Pearnly\\apply``（同 ``task_journal`` 的登记文件一处，同一个 Windows 账号的各个会话共用）。
# 以前放系统临时目录：会被系统清理，同一账号另一个会话的临时目录又不是同一个，留号读不到就认不出上一次写了什么。
# 旧版留下的还在临时目录里，找遗留时两处都看（:func:`_leftovers`）。``WRITE_ROOT`` 给测试指位置，正式不设
WRITE_DIR_NAME = "apply"
WRITE_ROOT: Optional[Path] = None
_recovered = threading.Lock()
_on_screen = threading.local()   # ``until``：这条线程是界面线程，等写入程序最多等到这一刻
_sweeping = threading.Lock()   # 启动恢复与更新前恢复不同时跑
_kept: set = set()   # 本进程里没撤干净、留给下次启动的目录：本进程内不再撤第二次


def write_root() -> Path:
    """这次写入的目录建在哪。"""
    if WRITE_ROOT is not None:
        return Path(WRITE_ROOT)
    from .config import APPDATA_DIR

    return APPDATA_DIR / WRITE_DIR_NAME


def _new_folder() -> Path:
    """建这次写入的目录；固定位置建不了（没权限、盘满）退回系统临时目录，那里的遗留照样认。"""
    root = write_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=LEFTOVER_PREFIX, dir=str(root)))
    except OSError as error:
        log.warning("[shared-write] no write folder in %s (%s); using the temp folder", root, error)
        return Path(tempfile.mkdtemp(prefix=LEFTOVER_PREFIX))


def _leftovers() -> List[Path]:
    """现有的写入目录：固定位置的在前，旧版留在系统临时目录里的在后；两处是同一个目录时只算一次。"""
    out, seen = [], set()
    for root in (write_root(), Path(tempfile.gettempdir())):
        try:
            key = os.path.normcase(str(root.resolve()))
        except OSError:
            key = os.path.normcase(str(root))
        if key in seen:
            continue
        seen.add(key)
        try:
            out.extend(sorted(root.glob(LEFTOVER_PREFIX + "*")))
        except OSError:
            log.exception("[shared-write] could not list the write folders in %s", root)
    return out


def _last_word(folder: Path, undo: Path) -> bool:
    """CC 没等到结束的 runner 留下的输出（code review 1204 第 6 条）：撤回的输出 ``undo-out.log``（正常读完就删，还在 = 那次没等到），
    否则 APPLY 的 ``out.log`` 里它自己撤回的结果。说撤干净了回 True；说没撤干净就按它报的没撤成的几步收窄撤销日志（说不清的标转人工）；
    没说（APPLY 没跑到撤回、或写完没来得及读回）回 False，照撤销日志撤。"""
    for name in ("undo-out.log", "out.log"):
        path = folder / name
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="cp874", errors="replace")
        except OSError:
            continue
        if "undone=.T." in text:
            return True
        if name == "undo-out.log" or "undone=" in text:
            _narrow_undo_log(undo, folder, text)
            try:
                path.unlink()   # 已按它收窄过：下次启动不再按它判
            except OSError:
                pass
            return False
    return False


def _keep(folder: Path) -> None:
    _kept.add(str(folder))
    log.error("[shared-write] the undo did not finish; undo log kept in %s for the next start", folder.name)


def _narrow_undo_log(undo: Path, folder: Path, text: str) -> None:
    """没撤干净之后：撤销日志只留没撤成的步骤（``undo_failed=`` 报的那几行）和写前表头（``H``），下次启动只重撤这些——已撤成的
    步骤撤第二次会出错（按增量加的栏会把之后别人加进去的数也减掉）。runner 没说哪几步没撤成（中途崩溃）：不知道哪步已撤，
    标转人工（:data:`MANUAL_FILE`），启动恢复不自动重撤。"""
    failed = {line[len("undo_failed="):].split(" ", 1)[0] for line in text.splitlines() if line.startswith("undo_failed=")}
    try:
        if "undone=.F." not in text or not failed or not undo.exists():
            (folder / MANUAL_FILE).write_bytes(b"")
            log.error("[shared-write] the undo in %s stopped without saying which steps failed; left for manual check",
                      folder.name)
            return
        lines = [line.rstrip("\r") for line in undo.read_text(encoding="ascii", errors="replace").split("\n") if line.strip()]
        keep = [line for line in lines if line.startswith("H|") or line in failed]
        undo.write_text("".join(line + "\r\n" for line in keep), encoding="ascii")
    except OSError:
        log.exception("[shared-write] could not narrow the undo log in %s", folder.name)


def _runner_alive(folder: Path) -> bool:
    """这个临时目录记下的 runner 进程还在跑没有（CC 被杀后 runner 子进程照样跑到结束）。进程号被别的程序复用时按名字认：
    名字不是 runner 的不算。没记、读不出、查不了都当不在。"""
    try:
        pid = int((folder / RUNNER_PID_FILE).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        if os.name != "nt":
            os.kill(pid, 0)
            return True
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:   # STILL_ACTIVE
                return False
            size = wintypes.DWORD(1024)
            name = ctypes.create_unicode_buffer(size.value)
            if not kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
                return False
            return os.path.basename(name.value).lower() == os.path.basename(str(cdx_reindex.runner_path())).lower()
        finally:
            kernel.CloseHandle(handle)
    except Exception:
        return False


def recover_leftovers(*, min_age: float = 60.0) -> List[str]:
    """CC 启动时：上次没走完的写入（runner 跑到一半机器断电 / 进程被杀 / 读回前崩溃，临时目录里还留着撤销日志）按撤销日志撤回。

    这种单没回执，服务端会再派、重写一张；不撤就会在账套里留半张或多一张（主会话 12-04 第②条）。持账套写者锁做（锁不到 = 别的
    电脑正写，留到下次启动），撤完删目录。读回无误的写入目录在 :meth:`Applied.close` 时已删，不会被误撤。回处理过的账套说明。"""
    global _deferred
    if not _recovered.acquire(blocking=False):   # 一个进程只做一次（几条拉取循环同时启动时只第一条做）
        return []
    with _sweeping:
        if _yield_to_recalc():
            # 本机 Express 停在「重算结存」画面（D-145）：撤回要开账套文件，这时去开会把它撞崩。先不撤、放开「只做一次」，
            # 画面关了、领到下一张单之前补做（``recover_deferred``）——没撤完之前不写新单，免得重派的那张叠在半张上
            _deferred = True
            _recovered.release()
            log.warning("[shared-write] leftover recovery put off: Express is on its recalculation screen")
            return []
        _deferred = False
        return _recover(min_age)


_deferred = False


def _yield_to_recalc() -> bool:
    """有要撤的遗留、而本机 Express 正停在重算画面。"""
    from . import express_busy

    return express_busy.showing() and bool(unresolved_leftovers())


def recover_deferred() -> bool:
    """启动恢复因为重算画面推后了、还没补做。写单之前问：是就先 :func:`recover_leftovers` （``min_age=0``）。"""
    return _deferred


def before_update() -> str:
    """更新器启动安装包之前（ADR-029 退回标准，12-11）：先把遗留的撤销日志处理掉，再回还没处理完的原因（空串 = 可以装）。

    为什么：安装包可能是退回包（上一版的代码），旧版不认识这些日志、不会撤，退回期间服务端重发会多写一张或回没提交的单号。
    只在取任务、文件夹、按需请求线程都停稳之后调（``auto_update`` 停手之后、启动安装包之前），这时本进程没有在写的单，所有遗留
    目录都是上次断电 / 被杀 / 撤回没完成留下的。标 ``manual`` 的（行号已移、要人核对）、旧版本留下认不出账套的不拦——退回不会让它们
    更糟；其余撤不掉的（别的电脑正写这本账套、上次的 runner 还在跑、撤回失败、runner 不在）都拦，原因写进日志，过一会儿再试。
    在托盘的更新定时器里跑：真有能撤的遗留时会等 runner 撤完（少见，断电 / 被杀之后），这几秒托盘不响应。"""
    with _sweeping:
        if cdx_reindex.runner_available() and not _yield_to_recalc():   # 没有 runner 撤不了（被杀毒隔离等）：不白试，原因里写明；重算画面开着不去开账套文件
            _on_screen.until = time.monotonic() + RUNNER_SCREEN_SECONDS
            try:
                _recover(0.0)
            finally:
                _on_screen.until = None
        return "; ".join(unresolved_leftovers())


# 遗留撤销日志没处理完的原因：码随心跳报给服务端（``update_block.hold``，不带账套路径），话只写本机日志
LEFTOVER_REASONS = {
    "runner_missing": "runner missing, cannot undo", "runner_running": "runner still running",
    "undo_failed": "undo did not finish in this run",
    "account_busy": "not undone (account set locked by another computer, or unreadable)", "unreadable": "unreadable",
}


def leftover_code(reason: str) -> str:
    """:func:`before_update` 回的话 → 原因码（几个目录原因不同取排在前面的）；认不出归 ``unreadable``。"""
    return next((code for code, text in LEFTOVER_REASONS.items() if text in reason), "unreadable")


def unresolved_leftovers() -> List[str]:
    """还要撤、没撤掉的遗留撤销日志：每个一句「目录名 账套: 原因」。判据同启动恢复：有账套记录、有撤销日志、没有提交 / 已撤 /
    转人工标记。"""
    out = []
    for folder in _leftovers():
        try:
            if not folder.is_dir() or not (folder / ACCOUNT_FILE).is_file() or not (folder / "undo.txt").exists():
                continue
            if (folder / MANUAL_FILE).exists() or any((folder / name).exists() for name in _MARKERS):
                continue
            account = (folder / ACCOUNT_FILE).read_text(encoding="utf-8").strip()
            if not cdx_reindex.runner_available():
                why = LEFTOVER_REASONS["runner_missing"]
            elif _runner_alive(folder):
                why = LEFTOVER_REASONS["runner_running"]
            elif str(folder) in _kept:
                why = LEFTOVER_REASONS["undo_failed"]
            else:
                why = LEFTOVER_REASONS["account_busy"]
            out.append(f"{folder.name} {account}: {why}")
        except Exception as error:  # noqa: BLE001 — 读不了的也算没处理完，照实报
            out.append(f"{folder.name}: {LEFTOVER_REASONS['unreadable']} ({error!r})")
    return out


def _recover(min_age: float) -> List[str]:
    from .account_write_lock import Busy, held

    out = []
    try:
        _wait_young(_leftovers(), min_age)
        for folder in _leftovers():
            try:
                # min_age=0：不看年龄（Windows 上目录修改时间可能比 time.time() 晚几毫秒，「< 0」也会把刚建的目录当太新跳过）
                if not folder.is_dir() or (min_age > 0 and time.time() - folder.stat().st_mtime < min_age):
                    continue
                plan, undo, account = folder / "plan.txt", folder / "undo.txt", folder / ACCOUNT_FILE
                if str(folder) in _kept:   # 本进程里刚没撤干净的：不再撤第二次
                    continue
                if (folder / MANUAL_FILE).exists():
                    log.error("[shared-write] leftover %s needs a manual check (an undo stopped midway), left alone", folder.name)
                    continue
                if any((folder / name).exists() for name in _MARKERS):   # 写成读回无误 / 已撤干净，只是上次删目录没删掉
                    log.info("[shared-write] leftover %s was committed or already undone; folder removed, nothing undone",
                             folder.name)
                    if (folder / COMMITTED_FILE).exists() and not _remember_task(_task_note(folder), folder.name):
                        continue   # 登记还是记不上：目录留着（带提交标记，不会被撤），下次启动或同一件再来时再补
                    _remove(folder)
                    continue
                if not account.is_file():   # 旧版本留下的，认不出账套：只记日志
                    log.warning("[shared-write] leftover %s has no account folder, left alone", folder.name)
                    continue
                if _runner_alive(folder):   # 上次的 runner 还在跑（CC 被杀、子进程接着跑）：它自己会写完或撤回，留到下次启动再看
                    log.warning("[shared-write] leftover %s: its runner is still running, left for the next start", folder.name)
                    continue
                account_dir = Path(account.read_text(encoding="utf-8").strip())
                if not undo.exists():
                    _remove(folder)
                    continue
                if _last_word(folder, undo):   # 上次的 runner（CC 没等到它结束）自己已撤干净：只清目录
                    log.warning("[shared-write] leftover %s in %s was already undone by its runner", folder.name, account_dir)
                    out.append(f"{account_dir}: undone=True")
                    _mark_and_remove(folder, UNDONE_FILE)
                    continue
                if (folder / MANUAL_FILE).exists():
                    log.error("[shared-write] leftover %s needs a manual check, left alone", folder.name)
                    continue
                try:
                    with held(str(account_dir), wait=0):   # 启动恢复：别的电脑正写就下次再撤，不等
                        reason = _rows_moved(account_dir, plan, undo)
                        if reason:   # 行号已不指向我们写的行（期间 PACK / 重建过）：按旧行号撤会改坏别人的行，整目录转人工
                            log.error("[shared-write] leftover %s in %s not undone, rows moved since: %s", folder.name,
                                      account_dir, reason)
                            (folder / MANUAL_FILE).write_text(reason, encoding="utf-8")
                            out.append(f"{account_dir}: manual")
                            continue
                        undone = _undo_with_runner(account_dir, plan, undo, folder)
                except Busy:
                    continue
                log.warning("[shared-write] leftover write in %s undone=%s (%s)", account_dir, undone, folder.name)
                out.append(f"{account_dir}: undone={undone}")
                if undone:
                    _mark_and_remove(folder, UNDONE_FILE)
            except Exception:   # 一个目录出错不影响别的、不影响启动
                log.exception("[shared-write] could not recover %s", folder)
    except Exception:
        log.exception("[shared-write] leftover recovery failed")
    return out


def _wait_young(found: List[Path], min_age: float) -> None:
    """有不满 ``min_age`` 秒的遗留目录（CC 被杀后马上重启）：等到它满了再处理，不留到下次启动——这期间服务端没收到回执会重派、
    再写一张（code review A层接手6）。最多等 ``min_age`` 秒，只在有这种目录时等。"""
    if min_age <= 0:
        return
    ages = []
    for folder in found:
        try:
            if folder.is_dir() and (folder / ACCOUNT_FILE).is_file():
                ages.append(time.time() - folder.stat().st_mtime)
        except OSError:
            continue
    young = [age for age in ages if age < min_age]
    if young:
        pause = min(min_age, min_age - min(young)) + 1
        log.warning("[shared-write] a leftover is %.0fs old; waiting %.0fs before recovering it", min(young), pause)
        time.sleep(pause)


# ── 同一件任务再来：先认清上一次留下了什么（A14，12-27） ─────────────────────────────────────────────

# 认不清、撤不掉时为什么不写（随「结果不明」回执 ``meta.maybe_written.why`` 回服务端，服务端 ``common.DIRECT_MAYBE_WRITTEN_WHYS`` 同一组）
UNSETTLED_WHYS = ("runner_running", "runner_missing", "rows_moved", "undo_failed", "not_read_back")
UNREAD = "unread"   # 本机登记与写入目录的回执里：写进去了、还没读回成
WHY_RUNNING, WHY_NO_RUNNER, WHY_MOVED, WHY_UNDO, WHY_UNREAD = UNSETTLED_WHYS
# 没记下 runner 进程号的遗留（建目录到起 runner 之间被杀，或刚起还没来得及记）不满这么久时当它还在跑：同启动恢复等的那一分钟
YOUNG_SECONDS = 60.0


@dataclass(frozen=True)
class Unsettled:
    """上一次写这件任务留下的东西认不清、撤不掉：账套里可能有 ``docnum`` 这张，这一次不写。"""
    docnum: str
    why: str


def settle_task(key: str, account_dir) -> Tuple[Optional[dict], Optional[Unsettled]]:
    """写单之前（账套写者锁已在手、本机登记里没有这件）：这件任务上一次留下的写入目录先处理掉，回（上次的回执, 认不清的原因）。

    - 有提交标记：上次写成了、只是登记没记上——补记，回留下的回执，这一次不写；
    - 没提交、能撤：就地按撤销日志撤掉（同启动恢复那一套判据），撤干净才算没写过；
    - 上次的 runner 还在跑、runner 不在、行号已移、撤回没撤干净、读不出来：回 :class:`Unsettled`，这一次不写，由写账线按
      「结果不明」交回（带留下的单号）。

    都是 (None, None) = 没有遗留或都撤干净了，照常写。启动恢复没处理掉的（锁不到、runner 不在整段跳过、还没轮到）重发就来了时，
    以前不看就写第二张。只认目录里 ``task.json`` 的任务键，不按单据内容在账套里找。"""
    key = str(key or "")
    if not key:
        return None, None
    done: Optional[dict] = None
    unsettled: Optional[Unsettled] = None
    with _sweeping:
        for folder in _leftovers():
            docnum = ""
            try:
                note = _task_note(folder) if folder.is_dir() else None
                if not isinstance(note, dict) or str(note.get("key") or "") != key:   # 读不出、不是这件的：不归这件管
                    continue
                receipt = note.get("receipt") if isinstance(note.get("receipt"), dict) else {}
                docnum = str(receipt.get("docnum") or "")
                if (folder / COMMITTED_FILE).exists():
                    log.warning("[shared-write] task %s was already written as %s (%s); noted, not written again", key, docnum,
                                folder.name)
                    if _remember_task(note, folder.name):
                        _remove(folder)
                    done = done or receipt
                    continue
                why = _settle(folder, Path(str(account_dir)))
            except Exception:   # 读不出、撤的时候出错：认不清就不写
                log.exception("[shared-write] could not settle the leftover %s of task %s", folder, key)
                why = WHY_UNDO
            if why:
                log.error("[shared-write] task %s: the earlier write %s in %s is not settled (%s); not written again", key,
                          docnum, folder.name, why)
                unsettled = unsettled or Unsettled(docnum, why)
    return (None, unsettled) if unsettled else (done, None)


def _settle(folder: Path, account_dir: Path) -> str:
    """一个没提交的遗留目录：撤干净（或本来就什么都没写）回空串并删目录；否则回原因（:data:`UNSETTLED_WHYS`），目录留着。"""
    plan, undo, account = folder / "plan.txt", folder / "undo.txt", folder / ACCOUNT_FILE
    if (folder / UNDONE_FILE).exists():   # 已撤干净，只是目录没删掉
        _remove(folder)
        return ""
    if (folder / MANUAL_FILE).exists():   # 启动恢复已转人工：行号已移的记着原因，撤回中途停下的是空文件
        return WHY_MOVED if (folder / MANUAL_FILE).stat().st_size else WHY_UNDO
    if str(folder) in _kept:              # 本进程里刚没撤干净的：不撤第二次
        return WHY_UNDO
    if _runner_alive(folder):
        return WHY_RUNNING
    if not (folder / RUNNER_PID_FILE).exists() and time.time() - folder.stat().st_mtime < YOUNG_SECONDS:
        return WHY_RUNNING                # runner 可能刚起、进程号还没记下
    if not undo.exists():                 # 一步都没开始：什么都没写
        _remove(folder)
        return ""
    if _last_word(folder, undo):          # 上次的 runner 自己已撤干净
        _mark_and_remove(folder, UNDONE_FILE)
        return ""
    if (folder / MANUAL_FILE).exists():
        return WHY_UNDO
    if not cdx_reindex.runner_available():
        return WHY_NO_RUNNER
    if not account.is_file() or not _same_dir(account.read_text(encoding="utf-8").strip(), account_dir):
        return WHY_UNDO                   # 不是手上锁着的这份账套：不在别人的锁里撤
    reason = _rows_moved(account_dir, plan, undo)
    if reason:
        log.error("[shared-write] leftover %s in %s not undone, rows moved since: %s", folder.name, account_dir, reason)
        (folder / MANUAL_FILE).write_text(reason, encoding="utf-8")
        return WHY_MOVED
    undone = _undo_with_runner(account_dir, plan, undo, folder)
    log.warning("[shared-write] leftover write in %s undone=%s before the same task is written again (%s)", account_dir, undone,
                folder.name)
    if not undone:
        return WHY_UNDO
    _mark_and_remove(folder, UNDONE_FILE)
    return ""


def committed_notes() -> List[dict]:
    """还在的、带提交标记的写入目录里记的任务（``{"key", "receipt"}``）：登记文件坏了时 ``task_journal`` 从这里补回。"""
    out = []
    for folder in _leftovers():
        try:
            if folder.is_dir() and (folder / COMMITTED_FILE).exists():
                note = _task_note(folder)
                if note and note.get("key") and isinstance(note.get("receipt"), dict):
                    out.append(note)
        except Exception:   # noqa: BLE001 — 一个目录读不了不影响别的
            log.exception("[shared-write] could not read %s", folder)
    return out


# 认追加行用的栏（按先后挑清单里有值的第一栏；都没有再取清单里第一个有值的字符栏）
_KEY_FIELDS = ("DOCNUM", "VOUCHER", "STKCOD", "CUSCOD", "SUPCOD", "ACCNUM", "LOCCOD", "DEPCOD")


def _rows_moved(account_dir: Path, plan: Path, undo: Path) -> Optional[str]:
    """崩溃恢复撤回前核行（code review 1204 第 3 条）：撤销日志按行号记，期间 Express PACK / 重建过，同一个行号就是别人的行。
    逐条核：各表现有行数不少于写前（``H`` 记的表头行数）、不少于日志里的行号；追加行（``A``）那一行是空白行（被打断的追加）、
    已删除（runner 不动它），或认行的栏等于清单里要写的值。都对得上回 None，否则回原因。"""
    ops = [line.strip() for line in plan.read_text(encoding="ascii", errors="replace").splitlines() if line.strip()]
    before: Dict[str, int] = {}
    need: Dict[str, int] = {}
    appended: Dict[str, List[Tuple[int, int]]] = {}
    for line in undo.read_text(encoding="ascii", errors="replace").splitlines():
        parts = line.strip().split("|")
        if len(parts) < 3:
            continue
        kind, table = parts[0], parts[1].upper()
        if kind == "H":
            head = bytes.fromhex(parts[2]) if parts[2] else b""
            if len(head) >= 8 and table not in before:
                before[table] = int.from_bytes(head[4:8], "little")
            continue
        number = int(parts[2])
        need[table] = max(need.get(table, 0), number)
        if kind == "A" and len(parts) >= 4:
            appended.setdefault(table, []).append((number, int(parts[3])))
    for table in sorted(set(before) | set(need)):
        t = S.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            rows = len(t)
            if rows < before.get(table, 0):
                return f"{table} has {rows} rows, {before[table]} before the write"
            if rows < need.get(table, 0):
                return f"{table} has {rows} rows, the undo log names row {need[table]}"
            for number, index in appended.get(table, ()):
                if not 1 <= index <= len(ops):
                    return f"{table}:{number} has no step {index} in the plan"
                why = _not_our_row(t[number - 1], ops[index - 1]) or (_changed_head(t[number - 1], ops[index - 1])
                                                                     if table in _HEAD_TABLES else None)
                if why:
                    return f"{table}:{number} {why}"
        finally:
            t.close()
    return None


def _not_our_row(record, op: str) -> Optional[str]:
    """追加行核对：空白 / 已删 / 认行的栏等于清单值 → None；否则回原因。"""
    if dbf.is_deleted(record):
        return None
    data = bytes(record._data)
    parts = op.split("|")
    values = {}
    for pair in (parts[2].split(";") if len(parts) > 2 and parts[2] else ()):
        name, _sep, value = pair.partition("=")
        values[name.upper()] = value
    meta = record._meta
    names = {name.upper(): name for name in meta.fields}
    from dbf.constants import LENGTH, START, TYPE

    def raw(name):
        fielddef = meta[names[name]]
        return fielddef, data[fielddef[START]:fielddef[START] + fielddef[LENGTH]]

    def is_char(name):
        kind = meta[names[name]][TYPE]
        return (chr(kind) if isinstance(kind, int) else str(kind)) == "C"

    chars = [name for name in names if is_char(name)]
    if all(not raw(name)[1].strip(b" \x00") for name in chars):
        return None   # 被打断的追加（还没填值：字符栏全空）
    keys = [name for name in _KEY_FIELDS if values.get(name) and name in names]
    keys += [name for name in values if values[name] and name in names and name not in keys and is_char(name)]
    for name in keys[:1]:
        fielddef, have = raw(name)
        want = bytes.fromhex(values[name])[:fielddef[LENGTH]].ljust(fielddef[LENGTH], b" ")
        return None if have == want else f"{name} is {have.decode(S.CODEPAGE, errors='replace').strip()!r}, not ours"
    return "has values and no field to recognise it by"


def _changed_head(record, op: str) -> Optional[str]:
    """单头还是我们写的那样没有：有人在 Express 里作废了（``DOCSTAT``）、改了金额（``NETAMT``）的，撤会把别人的改动一起撤掉。"""
    if dbf.is_deleted(record) or not str(record["DOCNUM"] or "").strip():   # 单号还没填：被打断的追加，是我们的
        return None
    wrote = dict(pair.partition("=")[::2] for pair in (op.split("|") + ["", ""])[2].split(";"))
    names = {name.upper() for name in record._meta.fields}
    have = {name: record[name] for name in ("DOCSTAT", "NETAMT") if name in names and wrote.get(name)}
    status = bytes.fromhex(wrote["DOCSTAT"]).decode("ascii", "replace").strip() if "DOCSTAT" in have else ""
    if "DOCSTAT" in have and str(have["DOCSTAT"] or "").strip() != status:
        return f"DOCSTAT is {str(have['DOCSTAT']).strip()!r}, someone changed the document"
    if "NETAMT" in have \
            and abs(Decimal(str(have["NETAMT"] or 0)) - Decimal(bytes.fromhex(wrote["NETAMT"]).decode("ascii").strip() or "0")) > Decimal("0.005"):
        return f"NETAMT is {have['NETAMT']}, someone changed the document"
    return None


_task: "contextvars.ContextVar[str]" = contextvars.ContextVar("shared_write_task", default="")
_HEAD_TABLES = ("APTRN", "ARTRN", "STTRN")   # 单据头：直写的每种单都追加恰好一张，单号在 DOCNUM


@contextlib.contextmanager
def for_task(key: str):
    """这一段里的写入是推送任务 ``key``（``task_journal.key_of``）那张单：写成的那一刻就记「这件写过了」，不等写后核对与回执。
    以前要等这些做完才记，中间几秒里断电 / 被杀，服务端重派就会写第二张（code review 1204 原有问题 A）。
    代录开工前建主档不套（主档写成不等于单写成）。"""
    token = _task.set(str(key or ""))
    try:
        yield
    finally:
        _task.reset(token)


def _note_task(folder: Path, ops: Sequence[Op]) -> None:
    """把任务键与单号放进这次写入的目录。没有任务、没追加单据头（作废：重派时单已是作废状态，本来就不会作废两次）不放。"""
    key = _task.get()
    docnum = next((str(op.values.get("DOCNUM") or "").strip() for op in ops
                   if isinstance(op, Append) and op.table.upper() in _HEAD_TABLES), "")
    if key and docnum:
        # 刷到盘上再动账套：断电后留号读不出，就认不出账套里那张是这一件的
        with open(folder / TASK_FILE, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"key": key, "receipt": _receipt_of(ops, docnum)}, default=str))
            handle.flush()
            os.fsync(handle.fileno())


def _receipt_of(ops: Sequence[Op], docnum: str) -> dict:
    """从要写的行里取回执里服务端读回核对要用的几样：对方码、哪几行是库存行、销货实际记的收入（没有这些，服务端把库存单当成非库存
    单比分录，会误报「在 Express 被改过」）。其余（写后核对、收款余额）等下次读回补。"""
    rows = {}
    for op in ops:
        if isinstance(op, Append):
            rows.setdefault(op.table.upper(), []).append({str(name).upper(): value for name, value in op.values.items()})
    sale = "ARTRN" in rows
    head = (rows.get("APTRN") or rows.get("ARTRN") or rows.get("STTRN"))[0]
    meta = {"docnum": docnum}
    party = str(head.get("SUPCOD") or head.get("CUSCOD") or "").strip()
    if party:
        meta["party_code"] = party
    if sale:
        revenue = [{"acc": str(row.get("ACCNUM") or "").strip(), "amount": f"{Decimal(str(row.get('AMOUNT') or 0)):.2f}"}
                   for row in rows.get("GLJNLIT", ()) if str(row.get("SEQIT") or "").strip() == S.SALES_SEQIT["revenue"]
                   and str(row.get("TRNTYP")) == S.TRNTYP_CREDIT]
        if revenue:
            meta["revenue"] = revenue
    lines = [{"seq": int(str(row.get("SEQNUM") or 0).strip() or 0), "name": str(row.get("STKDES") or "").strip(),
              "mode": "non_stock_item" if S.stcrd_no_stock_impact(row) else "stock_sale" if sale else "stock_item",
              "stkcod": str(row.get("STKCOD") or "").strip()} for row in rows.get("STCRD", ())]
    return {"docnum": docnum, "line_modes": lines or None, "meta": meta}


def _task_note(folder: Path) -> Optional[dict]:
    try:
        return json.loads((folder / TASK_FILE).read_text(encoding="utf-8")) if (folder / TASK_FILE).exists() else None
    except (OSError, ValueError):
        log.exception("[shared-write] could not read the task of %s", folder.name)
        return None


def _remember_task(note: Optional[dict], name: str) -> bool:
    """写成的那件任务记进 ``task_journal``（已有完整回执的不盖）。出错只记日志，单已写成。回 False = 该记而没记上（调用方据此
    留着带提交标记的目录，之后凭它补记）；没有任务要记、已经记过都回 True。"""
    from . import task_journal

    try:
        if not note or task_journal.written(note["key"]) is not None:
            return True
        if task_journal.remember(note["key"], note["receipt"]):
            return True
        log.error("[shared-write] the written task of %s was not noted (journal not saved)", name)
    except Exception:
        log.exception("[shared-write] could not note the written task of %s", name)
    return False


def _commit_folder(folder: Path) -> None:
    """读回无误：先在目录里新建提交标记（新建文件不受别人正打开着撤销日志影响），再记「这件任务写过了」，再删目录。标记是写成与否的
    分界：崩在标记之前，下次启动撤回、重派重写；崩在标记之后，下次启动补记任务、不撤回。删不干净时下次启动看到标记只清目录、
    不按撤销日志把这张已写成、已回执的单撤掉（code review 1204 第 4 条）。"""
    note = _task_note(folder)
    if note and isinstance(note.get("receipt"), dict) and getattr(_unread, "checks", None):
        # 写进去了、还没读回成（:func:`read_back`）：标记之前就写明，之后哪一步断了，再来都先补核、不当成核过的报成功
        note["receipt"][UNREAD] = True
        try:
            draft = folder / (TASK_FILE + ".new")   # 先写好、刷到盘上再换名：断在一半也认得出这是哪一件
            with open(draft, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(note, default=str))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(draft, folder / TASK_FILE)
        except OSError as exc:
            log.warning("[shared-write] could not note in %s that the document is not read back: %s", folder.name, exc)
    marked = _mark(folder, COMMITTED_FILE)
    if marked:
        # 登记没记上（盘满等）就不删目录（A14 第 3 条）：带着提交标记留着，启动恢复不撤它，下次启动或同一件再来时凭它补记
        if _remember_task(note, folder.name):
            _remove(folder)
        else:
            log.error("[shared-write] %s is committed but its task is not noted; folder kept until it is", folder.name)
        return
    # 标不上（新建、改名都不行）：先丢掉撤销日志再记，免得记了「写过」、下次启动又照日志撤掉。这时登记再记不上就没有东西可凭了：
    # 把任务与单号写进日志留痕；写账线放锁前、发回执前还会各记一次
    _remove(folder)
    if not _remember_task(note, folder.name) and note:
        log.error("[shared-write] task %s (document %s) is written but neither marked nor noted on this computer",
                  note.get("key"), (note.get("receipt") or {}).get("docnum"))


def _mark(folder: Path, marker: str) -> bool:
    try:
        (folder / marker).write_bytes(b"")
        return True
    except OSError:
        pass
    if marker == COMMITTED_FILE:
        # 盘满时新建不了文件：把 runner 的输出改名成提交标记（改名不占新空间；写成之后它的内容没人再看）
        try:
            os.replace(folder / "out.log", folder / marker)
            return True
        except OSError:
            pass
    log.warning("[shared-write] could not mark %s %s", folder.name, marker)
    return False


def _mark_and_remove(folder: Path, marker: str) -> None:
    """先新建标记（:data:`UNDONE_FILE` 撤干净），再删目录；删不干净时标记留着，下次启动只清目录。"""
    _mark(folder, marker)
    _remove(folder)


def _remove(folder: Path) -> None:
    """删临时目录。标记（提交 / 撤干净）最后删、且只在别的文件都删掉之后删：撤销日志删不掉时标记留着（见 :func:`_mark_and_remove`）。"""
    left = False
    for path in folder.iterdir() if folder.exists() else ():
        if path.name in _MARKERS:
            continue
        try:
            path.unlink()
        except OSError:
            left = True
    if left:
        log.warning("[shared-write] could not remove every file in %s", folder.name)
        return
    for name in _MARKERS:
        try:
            (folder / name).unlink()
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


UNDO_PLAN_FILE = "undo-plan.txt"   # 撤回用的清单：去掉了被别人改过的最近价那几组；原清单不动，下次启动重撤时照原清单重新判


def _still_ours(record, field_name: str, wanted: str) -> bool:
    """这一栏现在是不是我们写的值；``wanted``：清单里新值的文字（:func:`_text`）。"""
    value = record[field_name]
    if value is None or isinstance(value, (_dt.date, _dt.datetime)):
        return (value.strftime("%Y%m%d") if value else "") == wanted.strip()
    if isinstance(value, str):
        return value.rstrip() == wanted.rstrip()
    return _same(value, Decimal(wanted.strip() or "0"))


def _undo_plan(account_dir: Path, plan: Path, undo: Path, folder: Path) -> Path:
    """撤回前先读商品主档：最近价那一组（进货、销货各一组）有一栏不再是我们写的，就从撤回用的清单里去掉整组（:data:`PRICE_GROUPS`）。
    runner 按清单逐栏撤，不在清单里的栏不碰；操作的条数与次序不变，撤销日志照旧对得上。没有要去掉的用原清单。读和撤之间有极短的空档。"""
    lines = [line for line in plan.read_text(encoding="ascii").replace("\r", "").split("\n") if line]
    rows = {}
    for step in undo.read_text(encoding="ascii", errors="replace").splitlines():
        parts = step.strip().split("|")
        if len(parts) >= 4 and parts[0] == "S" and parts[1].upper() == PRICE_TABLE:
            rows[int(parts[3]) - 1] = int(parts[2])
    if not rows:
        return plan
    table = S.Table(str(Path(account_dir) / f"{PRICE_TABLE}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    dropped = False
    try:
        for index, number in rows.items():
            kind, name, row, pairs = lines[index].split("|", 3)
            parts = {pair.split("=", 1)[0].rstrip("~").upper(): pair for pair in pairs.split(";") if "=" in pair}
            record = table[number - 1]
            prices = {field_name for group in PRICE_GROUPS for field_name in group}
            ours = {field_name: _still_ours(record, field_name, bytes.fromhex(pair.rsplit(">", 1)[1]).decode(S.CODEPAGE, errors="replace"))
                    for field_name, pair in parts.items() if field_name in prices}
            keep = _groups_to_keep(name, ours)
            if keep & set(parts):
                dropped = True
                log.warning("[shared-write] undo leaves the last price of %s:%s, changed after us", name, row)
                lines[index] = "|".join((kind, name, row, ";".join(pair for field_name, pair in parts.items() if field_name not in keep)))
    finally:
        table.close()
    if not dropped:
        return plan
    path = folder / UNDO_PLAN_FILE
    path.write_text("\n".join(lines) + "\n", encoding="ascii")
    return path


def _undo_with_runner(account_dir: Path, plan: Path, undo: Path, folder: Path) -> bool:
    if not undo.exists():
        return True   # 一步都还没开始
    out = folder / "undo-out.log"
    try:
        used = _undo_plan(account_dir, plan, undo, folder)
    except Exception:   # noqa: BLE001 — 读不出主档不能挡住撤回：照原清单撤（最近价那几栏逐栏还原，同以前）
        log.exception("[shared-write] could not check the last prices before the undo")
        used = plan
    try:
        _run_runner([str(cdx_reindex.runner_path()), "UNDO", str(account_dir), str(used), str(undo),
                     str(ROW_LOCK_SECONDS), str(out)], "UNDO", folder)
    except RunnerAbandoned:
        return False   # 还在跑、结果待定：目录留着，下次启动按它写下的 undo-out.log 收尾（recover_leftovers）
    except Exception:
        # runner 起不来（杀毒软件隔离 / 拦了没签名的 exe、权限）：一行都没撤，按没撤干净报（code review 1204 第 2 条）；
        # 撤销日志原样留着，下次启动整份重撤
        log.exception("[shared-write] undo runner failed to run; nothing undone")
        return False
    try:
        text = out.read_text(encoding="cp874", errors="replace") if out.exists() else ""
    except OSError:
        log.exception("[shared-write] could not read the undo runner output")
        text = ""   # 跑了但不知道结果：按没撤干净、转人工（_narrow_undo_log）
    try:
        out.unlink()
    except OSError:
        pass
    later = [line for line in text.splitlines() if line.startswith(("undo_merged=", "undo_kept="))]
    if later:
        # 撤回时这几栏在我们写完后又被别人改过：数字栏减回了我们那一份，派生栏 / 文字 / 日期栏留了对方的值
        log.warning("[shared-write] undo met rows changed after us: %s", "; ".join(later)[:600])
    if "undone=.T." in text:
        return True
    _narrow_undo_log(undo, folder, text)
    return False


def _run_runner(cmd: List[str], action: str, folder: Optional[Path] = None) -> bool:
    S.reuse_clear()   # runner 要写盘：这张单缓存的大表作废，之后的读回从文件重读（12-10）
    try:
        return _run_runner_once(cmd, action, folder)
    finally:
        S.reuse_clear()


def _run_runner_once(cmd: List[str], action: str, folder: Optional[Path] = None) -> bool:
    """跑 runner 到它自己结束，回是否超过了 :data:`APPLY_TIMEOUT_SECONDS`。

    超时不结束进程：Harbour 写行 / 改索引页面时被结束会留半页（12-04 主会话）。超过时限记「结果待定」接着等，只要它还在往下写就一直等
    （D-281），结果照常按它的输出与读回定；runner 自己的等锁有累计上限，不会无限挂着。

    ``folder``：这次写入的临时目录，记下 runner 的进程号（:data:`RUNNER_PID_FILE`）——CC 被杀后 runner 子进程还会接着跑完，
    启动恢复看到它还活着就不动这个目录（code review 1204 第 1 条）。"""
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=cdx_reindex._NO_WINDOW)
    if folder is not None:
        try:
            (Path(folder) / RUNNER_PID_FILE).write_text(str(proc.pid), encoding="ascii")
        except OSError:
            log.warning("[shared-write] could not note the runner pid in %s", folder)
    try:
        proc.wait(timeout=APPLY_TIMEOUT_SECONDS)
        return False
    except subprocess.TimeoutExpired:
        log.warning("[shared-write] runner %s still running after %ss: result pending, waiting for it to finish", action,
                    APPLY_TIMEOUT_SECONDS)
    started = said = time.monotonic()
    still = 0   # 连着看了几秒都没动：按看的次数数，电脑睡了一觉醒来不算它卡住
    seen = _runner_progress(proc, folder)
    while True:
        watchdog.WRITER.mark()
        try:
            proc.wait(timeout=RUNNER_LOOK_SECONDS)
            break
        except subprocess.TimeoutExpired:
            pass
        now, look = time.monotonic(), _runner_progress(proc, folder)
        if look != seen:
            seen, still = look, 0
        else:
            still += RUNNER_LOOK_SECONDS
        if still >= RUNNER_STALL_SECONDS:
            log.error("[shared-write] runner %s made no progress for %ss: no longer waited for (not ended); its folder is kept",
                      action, RUNNER_STALL_SECONDS)
            raise RunnerAbandoned(f"runner {action} made no progress for {RUNNER_STALL_SECONDS}s, result pending") from None
        if getattr(_on_screen, "until", None) is not None and now >= _on_screen.until:
            log.warning("[shared-write] runner %s is still running; the screen does not wait any longer", action)
            raise RunnerAbandoned(f"runner {action} still running, looked at again later") from None
        if now - said >= RUNNER_SAY_SECONDS:
            said = now
            log.info("[shared-write] runner %s is still writing, %.0fs past the time limit", action, now - started)
    watchdog.WRITER.mark(hold_s=WRITER_AFTER_SECONDS)
    log.warning("[shared-write] runner %s finished %.1fs after the time limit (exit %s); result from its output and read-back",
                action, time.monotonic() - started, proc.returncode)
    return True


def _runner_progress(proc, folder: Optional[Path]) -> tuple:
    """runner 走到哪了：它读写过几次盘（Windows 记在进程上，只问系统、不碰账套文件；卡在断掉的网络盘上时不动），加上它写的撤销日志与输出
    有多长。两次一样 = 这段时间没动。"""
    sizes = []
    for name in ("undo.txt", "out.log", "undo-out.log") if folder is not None else ():
        try:
            sizes.append((Path(folder) / name).stat().st_size)
        except OSError:
            sizes.append(-1)
    return (_io_count(proc), *sizes)


def _io_count(proc) -> int:
    """这个进程读写过几次盘；问不到回 0（只看日志长短）。"""
    handle = getattr(proc, "_handle", None)
    if os.name != "nt" or not handle:
        return 0
    try:
        import ctypes

        counts = (ctypes.c_ulonglong * 6)()   # IO_COUNTERS：读、写、其他各几次，再各几个字节
        ask = ctypes.windll.kernel32.GetProcessIoCounters
        ask.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        return sum(counts[:3]) if ask(int(handle), ctypes.byref(counts)) else 0
    except Exception:  # noqa: BLE001 — 问不到只是少一个依据
        return 0


class RunnerAbandoned(Exception):
    """runner 连着 :data:`RUNNER_STALL_SECONDS` 没有进展：CC 不再等（进程没结束），结果待定。"""


def _result(text: str, ops: Sequence[Op]) -> Applied:
    """runner 输出 → :class:`Applied`；失败按输出里的 ``conflict=`` / ``error=`` 抛错。"""
    values = {}
    appended = []
    sets = []
    for line in text.splitlines():
        if line.startswith("appended="):
            table, _sep, number = line[len("appended="):].partition(":")
            appended.append((table.strip(), int(number)))
        elif line.startswith("set="):
            sets.append(line[len("set="):].strip())
        elif "=" in line:
            key, _sep, value = line.partition("=")
            values.setdefault(key.strip(), value.strip())
    undone = values.get("undone") == ".T."
    if "conflict" in values:
        raise Conflict(values["conflict"]) if undone else ApplyError(f"conflict {values['conflict']}, undo failed",
                                                                     undone=False)
    if "error" in values:
        raise ApplyError(values["error"], undone=undone)
    if values.get("applied") != ".T.":
        raise ApplyError(f"runner did not finish: {text.strip()[:200]}", undone=undone)
    if len(appended) != sum(1 for op in ops if isinstance(op, Append)):
        raise ApplyError(f"runner reported {len(appended)} appended rows", undone=False)
    applied = Applied(appended)
    applied.reported = _reported(sets, ops)
    # 整批持行锁时长（第一把锁拿到 → 最后一把放开，微秒）、试锁失败重试次数、各追加表的表头 / 索引锁占用
    # （hdr=表:行数:追加最长us:追加合计us:提交最长us:提交合计us）：两台实测对比 Express 自己存一张持锁约 5.4ms
    for key in ("held_us", "append_us", "half_us"):
        if key in values:
            applied.notes[key] = [values[key]]
    retries = [line[len("lock_retries="):] for line in text.splitlines() if line.startswith("lock_retries=")]
    if retries:   # ⓪预检与②临界区各一个
        applied.notes["lock_retries"] = retries
    headers = [line[len("hdr="):] for line in text.splitlines() if line.startswith("hdr=")]
    if headers:
        applied.notes["hdr"] = headers
    if values.get("held_us"):
        log.info("[shared-write] rows held %sus, lock retries %s, headers %s", values["held_us"], values.get("lock_retries", "?"),
                 ";".join(headers))
    return applied


def _reported(sets: Sequence[str], ops: Sequence[Op]) -> Dict[Tuple[str, int], Dict[str, Value]]:
    """runner 的 ``set=表:行号:字段:值十六进制`` → {(表, 行号): {栏: 值}}：按增量加的栏是数字、取较晚的栏是日期（空 = None）。
    清单里没有的栏不认（防旧 / 错版本的输出混进读回）。"""
    kinds: Dict[Tuple[str, int, str], str] = {}
    for op in ops:
        if isinstance(op, Add):
            kinds.update({(op.table.upper(), op.recno, name.upper()): "D" for name in op.deltas})
        elif isinstance(op, Latest):
            kinds.update({(op.table.upper(), op.recno, name.upper()): "M" for name in op.dates})
    out: Dict[Tuple[str, int], Dict[str, Value]] = {}
    for item in sets:
        parts = item.split(":")
        if len(parts) != 4:
            continue
        table, number, name, raw = parts[0].strip().upper(), parts[1].strip(), parts[2].strip().upper(), parts[3].strip()
        try:
            key = (table, int(number))
            text = bytes.fromhex(raw).decode("ascii").strip()
        except ValueError:
            log.warning("[shared-write] unreadable runner report %s", item[:120])
            continue
        kind = kinds.get((key[0], key[1], name))
        if kind == "D":
            value: Value = float(Decimal(text or "0"))
        elif kind == "M":
            value = _dt.datetime.strptime(text, "%Y%m%d").date() if text else None
        else:
            continue
        out.setdefault(key, {})[name] = value
    return out


# ── 同一套语义的 Python 执行（开发 / 测试；不碰索引） ─────────────────────────────────────────────────


def _same(current: Value, expected: Value) -> bool:
    if isinstance(current, str) or isinstance(expected, str):
        return str(current or "").rstrip() == str(expected or "").rstrip()
    if isinstance(current, (int, float, Decimal)) or isinstance(expected, (int, float, Decimal)):
        return abs(Decimal(str(current or 0)) - Decimal(str(expected or 0))) < Decimal("0.000001")
    return current == expected


def apply_with_dbf(account_dir: Path, ops: Sequence[Op]) -> Applied:
    opened: Dict[str, dbf.Table] = {}
    undo: List[tuple] = []
    appended: List[Tuple[str, int]] = []
    reported: Dict[Tuple[str, int], Dict[str, Value]] = {}

    def table(name: str):
        key = name.upper()
        if key not in opened:
            t = S.Table(str(Path(account_dir) / f"{key}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
            t.open(dbf.READ_WRITE)
            opened[key] = t
        return opened[key]

    def unique_ok() -> None:
        # 同 runner U：取号之后别人新追加的行（不是本批的）里同号（含软删）或这一栏空白（别人正在存）→ 撞上；
        # 多栏键：未删行每栏都相同才算（Unique.hit）
        ours = set(appended)
        for op in ops:
            if isinstance(op, Unique):
                t = table(op.table)
                for index in range(int(op.since), len(t)):
                    if (op.table.upper(), index + 1) in ours:
                        continue
                    hit = op.hit(t[index])
                    if hit:
                        raise Conflict(f"{op.table.upper()}:{index + 1}:{op.label()} {hit}")

    try:
        # 同 runner：先把本批所有比对后改的行逐栏比对，全对上才动手（不留撤不回的半截；12-04 两台实测）
        for op in ops:
            if isinstance(op, Swap):
                rec = table(op.table)[op.recno - 1]
                for name, (old, _new) in op.changes.items():
                    if not _same(rec[name], old):
                        raise Conflict(f"{op.table}:{op.recno}:{name}")
        unique_ok()
        for op in ops:
            if isinstance(op, Unique):
                continue
            t = table(op.table)
            if isinstance(op, Append):
                values = {k: v for k, v in op.values.items() if k.upper() in {f.upper() for f in t.field_names}}
                if op.native:
                    S.append_native(t, values)
                else:
                    t.append(values)
                if op.verbatim:
                    _write_verbatim(t[-1], op)
                number = recno(t[-1])
                undo.append(("A", op.table, number))
                appended.append((op.table.upper(), number))
            elif isinstance(op, Delete):
                rec = t[op.recno - 1]
                undo.append(("X", op.table, op.recno))
                dbf.delete(rec)
            elif isinstance(op, Swap):
                rec = t[op.recno - 1]
                for name, (old, _new) in op.changes.items():
                    if not _same(rec[name], old):
                        raise Conflict(f"{op.table}:{op.recno}:{name}")
                raw = bytes(rec._data)
                _assign(t, rec, {name: new for name, (_old, new) in op.changes.items()})
                # 撤回按原字节写回（同 runner 撤销日志）；另记写完读到的值，撤回时据此认出之后被别人动过的栏
                undo.append(("S", op.table, op.recno, raw, dict(op.changes), {name: rec[name] for name in op.changes}))
            elif isinstance(op, Latest):
                # 同 runner M：当前为空或早于给定日期才写；撤销记写前值与写下的值
                rec = t[op.recno - 1]
                later = {name: day for name, day in op.dates.items() if day is not None and (rec[name] is None or day > rec[name])}
                undo.append(("M", op.table, op.recno, {name: (rec[name], day) for name, day in later.items()}))
                if later:
                    with rec as fields:
                        for name, day in later.items():
                            fields[name] = day
                reported.setdefault((op.table.upper(), op.recno), {}).update(
                    {name.upper(): rec[name] for name in op.dates})
            else:
                # 同 runner D：带 expect 且当前仍是读到的旧值 → 照写算好的新值（字节同比对后改）；否则当前值 + 增量
                rec = t[op.recno - 1]
                expect = {name.upper(): pair for name, pair in op.expect.items()}
                raw = bytes(rec._data)
                written = {}
                with rec as fields:
                    for name, delta in op.deltas.items():
                        hint = expect.get(name.upper())
                        if hint is not None and _same(fields[name], hint[0]):
                            fields[name] = hint[1]
                        else:
                            fields[name] = float(Decimal(str(fields[name] or 0)) + Decimal(str(delta)))
                for name in op.deltas:
                    written[name] = rec[name]
                undo.append(("D", op.table, op.recno, dict(op.deltas), raw, written))
                reported.setdefault((op.table.upper(), op.recno), {}).update(
                    {name.upper(): float(Decimal(str(value or 0))) for name, value in written.items()})
        unique_ok()   # 同 runner ②：全部做完、放手之前再核一次
    except Exception as exc:
        _undo_dbf(table, undo)
        if isinstance(exc, Conflict):
            raise
        raise ApplyError(str(exc), undone=True) from exc
    finally:
        for t in opened.values():
            t.close()
        opened.clear()

    def rollback() -> bool:
        try:
            _undo_dbf(table, undo)
        finally:
            for t in opened.values():
                t.close()
            opened.clear()
        return True

    return Applied(appended, _undo=rollback, reported=reported)


def _write_verbatim(record, op: Append) -> None:
    """开发回落里按原样字节写 ``Append.verbatim`` 的栏（同 runner 一侧 :func:`_raw_hex`、同旧 ``dbf_remarks.append``）。"""
    from array import array

    from dbf.constants import LENGTH, START

    for name in op.verbatim:
        key = next((k for k in op.values if k.upper() == name.upper()), None)
        if key is None:
            continue
        fielddef = record._meta[name.upper()] if name.upper() in record._meta.fields else record._meta[name.lower()]
        start, length = fielddef[START], fielddef[LENGTH]
        raw = ("" if op.values[key] is None else str(op.values[key])).encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)
        record._data[start:start + length] = array("B", raw.ljust(length)[:length])
    record._update_disk()


def _assign(table, record, values: Dict[str, Value]) -> None:
    """开发回落里 Swap 写新值，字节同 runner 一侧（:func:`plan_text`）：字符栏按 :func:`_text` 写（去两头空白、行号类右对齐，例
    STTRN.NXTSEQ「  1」），其它栏照 dbf 库赋值。W4 报：以前字符栏经 dbf 库赋值成左对齐。撤回不经这里：按写前整行原字节写回。"""
    from array import array

    from dbf.constants import LENGTH, START

    names = {name.upper(): name for name in table.field_names}
    others = {}
    for name, value in values.items():
        actual = names.get(name.upper())
        if actual is None:
            continue
        info = table.field_info(actual)
        kind = _Field(chr(info[0]), int(info[1]), int(info[2]))
        if kind.kind != "C":
            others[actual] = value
            continue
        fielddef = record._meta[actual]
        start, length = fielddef[START], fielddef[LENGTH]
        raw = _text(name.upper(), kind, value).encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)
        record._data[start:start + length] = array("B", raw.ljust(length)[:length])
    record._update_disk()
    if others:
        with record as fields:
            for name, value in others.items():
                fields[name] = value


def _undo_dbf(table, undo: List[tuple]) -> None:
    for step in reversed(undo):
        t = table(step[1])
        rec = t[step[2] - 1]
        if step[0] == "A":
            dbf.delete(rec)
        elif step[0] == "X":
            dbf.undelete(rec)
        elif step[0] == "S":
            from array import array

            changes, written = step[4], step[5]
            later = {name: rec[name] for name in changes if not _same(rec[name], written[name])}
            if not later:
                rec._data[:] = array("B", step[3])   # 我们写完没人再动：按原字节写回
                rec._update_disk()
                continue
            # 我们写完后又被别人改过（同 runner）：没动过的栏写回旧值，动过的数字栏只减回我们那一份，其它栏留对方的新值；最近价按组（同 _undo_plan）
            keep = _groups_to_keep(step[1], {name.upper(): name not in later for name in changes})
            back = {}
            for name, (old, new) in changes.items():
                if name.upper() in keep:
                    continue
                if name not in later:
                    back[name] = old
                elif name.upper() in DERIVED_FIELDS:
                    log.warning("[shared-write] undo keeps %s.%s changed after us", step[1], name)   # 同 runner undo_kept
                elif isinstance(later[name], (int, float, Decimal)) and not isinstance(later[name], bool):
                    back[name] = float(Decimal(str(later[name])) - (Decimal(str(new or 0)) - Decimal(str(old or 0))))
            _assign(t, rec, back)
        elif step[0] == "M":
            # 当前仍是我们写的日期才写回写前值；被人又改过留对方的（同 runner）
            back = {name: before for name, (before, day) in step[3].items() if rec[name] == day}
            if back:
                with rec as fields:
                    for name, before in back.items():
                        fields[name] = before
        else:
            from array import array

            deltas, raw, written = step[3], step[4], step[5]
            if all(_same(rec[name], written[name]) for name in deltas):
                rec._data[:] = array("B", raw)   # 我们加完没人再动：按原字节写回
                rec._update_disk()
                continue
            with rec as fields:   # 之后别人又加过：只减回我们那一份
                for name, delta in deltas.items():
                    fields[name] = float(Decimal(str(fields[name] or 0)) - Decimal(str(delta)))


__all__ = ["APPLY_TIMEOUT_SECONDS", "Add", "Append", "Applied", "ApplyError", "Conflict", "Latest", "Op", "RunnerAbandoned",
           "RunnerMissing",
           "SLOW_SECONDS", "moved_after_us", "reported", "verifying", "recover_leftovers",
           "Swap", "apply", "apply_with_dbf", "plan_text", "recno", "tables"]


# ── 记录式写入（照写全路径 A 层，12-03 晚；接口页：共享笔记「A层-记录式写入-接口-1203.md」） ─────────────────────────


class Busy(Exception):
    """写前探到这些表被独占打开（Express 重算 / 期末结账 / 重建索引 / PACK）：一个字节没动，按「等账套」稍后再写。"""

    def __init__(self, tables: Sequence[str]):
        super().__init__(f"the account set is held exclusively in Express ({','.join(tables)}), nothing touched")
        self.tables = tuple(tables)


def _no_minus_zero(values: Dict[str, Value]) -> Dict[str, Value]:
    """算出来刚好是 0 的数可能带负号（-0.0）：写进双精度栏多一位符号，和 Express 写的不是同样的字节。一律写 0。"""
    return {name: value + 0 if isinstance(value, (float, Decimal)) and not value else value for name, value in values.items()}


class Recorder:
    """一次写入的「记录器」：各写路原来打开表 READ_WRITE 后的追加 / 改字段 / 按增量加 / 打删除标记，改为记到这里（不落盘），
    最后由 :func:`commit` 一次交 runner ``APPLY``。读照旧用只读打开的真表；本次待追加的行用 :meth:`pending` 看。

    - ``append`` 回一个句柄（整数），之后可 :meth:`update` 改这条待追加行的值（新建主档 / 新品同单再加余额、结存）；
    - 同一 (表, 行号) 多次 :meth:`swap` 合并成一条（旧值取第一次、新值取最后一次）；多次 :meth:`add` 合并相加（``expect`` 同 swap：
      旧值取第一次、新值取最后一次）；多次 :meth:`latest` 取较晚的；
    - :meth:`current` 读这一行这一栏在本次记录里的最新值（有 swap 用 swap 的新值，再加上 add 的增量——带 ``expect`` 的直接取它的新值；
      latest 取它与读到的值中较晚的），没记过回 ``stored``。
    同一栏只走一种写法（纯累加栏 add、取较晚的日期 latest、其余 swap）：同一栏混用时 :meth:`current` 不保证。"""

    def __init__(self, account_dir):
        self.account_dir = Path(account_dir)
        self._ops: List[Optional[Op]] = []
        self._swaps: Dict[Tuple[str, int], int] = {}
        self._adds: Dict[Tuple[str, int], int] = {}
        self._latest: Dict[Tuple[str, int], int] = {}
        self._once: Dict[tuple, object] = {}
        # 算清单时就知道的、写成后要在回执里说明的（例：新建对方的地址放不下）：:func:`commit` 写成后并进 ``Applied.notes``
        self.notes: Dict[str, object] = {}
        self.given_costs: Dict[Tuple[str, str], Decimal] = {}   # 没有成本基础、由人填了成本的行：(单号, 行号) → 每库存单位成本。提交前整件重算（``stock_settle``）只给这一行当标准成本

    def once(self, key: tuple, read: Callable[[], object]) -> object:
        """这次写入里只读一次的盘上内容（例：发新码要看的全部已用码）。本次待追加的不在内，调用方每次另加 :meth:`pending`；
        换一次尝试就是新的记录器，照样重读。"""
        if key not in self._once:
            self._once[key] = read()
        return self._once[key]

    def state(self) -> tuple:
        """此刻记了什么（:meth:`back_to` 用）：清单里的每一条都不会就地改，抄一份名单就够。"""
        return list(self._ops), dict(self._swaps), dict(self._adds), dict(self._latest), copy.deepcopy(self.notes)

    def back_to(self, state: tuple) -> None:
        """退回到 ``state`` 那时记的，之后记的都不算。"""
        ops, swaps, adds, latest, notes = state
        self._ops, self._swaps, self._adds, self._latest, self.notes = list(ops), dict(swaps), dict(adds), dict(latest), copy.deepcopy(notes)

    # 写
    def append(self, table: str, values: Dict[str, Value], native: bool = True, verbatim: Iterable[str] = ()) -> int:
        self._ops.append(Append(table.upper(), _no_minus_zero(values), native, tuple(name.upper() for name in verbatim)))
        return len(self._ops) - 1

    def update(self, handle: int, values: Dict[str, Value]) -> None:
        op = self._ops[handle]
        if not isinstance(op, Append):
            raise TypeError(f"handle {handle} is not a pending append")
        self._ops[handle] = Append(op.table, {**op.values, **_no_minus_zero(values)}, op.native, op.verbatim)

    def drop(self, handle: int) -> None:
        """不追加这一行了（``stock_settle``：同一天盘了两次，前一张的行不留）。"""
        self._ops[handle] = None

    def swap(self, table: str, recno_: int, changes: Dict[str, Tuple[Value, Value]]) -> None:
        key = (table.upper(), int(recno_))
        changes = {name: (old, _no_minus_zero({name: new})[name]) for name, (old, new) in changes.items()}
        at = self._swaps.get(key)
        if at is None:
            self._swaps[key] = len(self._ops)
            self._ops.append(Swap(key[0], key[1], dict(changes)))
            return
        old = self._ops[at]
        merged = dict(old.changes)
        for name, (before, after) in changes.items():
            merged[name] = (merged[name][0], after) if name in merged else (before, after)
        self._ops[at] = Swap(key[0], key[1], merged)

    def add(self, table: str, recno_: int, deltas: Dict[str, Decimal],
            expect: Optional[Dict[str, Tuple[Value, Value]]] = None) -> None:
        """纯累加栏按增量加（锁内重读再加，Express 同时加的照样算进去）。``expect``：栏 → (读到的旧值, 按旧写法算好的新值)，
        锁内当前值仍是旧值时 runner 照写这个新值（无并发时与以前的比对后改逐字节相同）。"""
        key = (table.upper(), int(recno_))
        deltas = {k.upper(): Decimal(str(v)) for k, v in deltas.items()}
        expect = {k.upper(): (v[0], _no_minus_zero({k: v[1]})[k]) for k, v in (expect or {}).items() if k.upper() in deltas}
        at = self._adds.get(key)
        if at is None:
            self._adds[key] = len(self._ops)
            self._ops.append(Add(key[0], key[1], deltas, expect))
            return
        old = self._ops[at]
        merged = dict(old.deltas)
        for name, delta in deltas.items():
            merged[name] = merged.get(name, Decimal(0)) + delta
        hints = dict(old.expect)
        for name in deltas:
            if name not in old.deltas:
                if name in expect:
                    hints[name] = expect[name]
            elif name in hints and name in expect:
                hints[name] = (hints[name][0], expect[name][1])   # 旧值取第一次、新值取最后一次
            else:
                hints.pop(name, None)   # 两次里有一次没带 expect：新值对不上合并后的增量，这一栏只按增量加
        self._ops[at] = Add(key[0], key[1], merged, hints)

    def latest(self, table: str, recno_: int, dates: Dict[str, _dt.date]) -> None:
        """日期栏取较晚（锁内当前值为空或早于给定日期才写）；同一行同一栏多次取最晚的。"""
        key = (table.upper(), int(recno_))
        dates = {k.upper(): v for k, v in dates.items() if v is not None}
        at = self._latest.get(key)
        if at is None:
            self._latest[key] = len(self._ops)
            self._ops.append(Latest(key[0], key[1], dates))
            return
        merged = dict(self._ops[at].dates)
        for name, day in dates.items():
            merged[name] = day if name not in merged or day > merged[name] else merged[name]
        self._ops[at] = Latest(key[0], key[1], merged)

    def unlatest(self, table: str, recno_: int, name: str) -> None:
        """这一栏不「取较晚」了，改由调用方比对后改（``stock_settle``：停得太晚的日期要往回写）；两种写法不混在同一栏上，读回也只认一个。"""
        at = self._latest.get((table.upper(), int(recno_)))
        if at is None:
            return
        dates = {key: day for key, day in self._ops[at].dates.items() if key != name.upper()}
        self._ops[at] = Latest(table.upper(), int(recno_), dates) if dates else None
        if not dates:
            del self._latest[table.upper(), int(recno_)]

    def delete(self, table: str, recno_: int) -> None:
        self._ops.append(Delete(table.upper(), int(recno_)))

    def unique(self, table: str, field: str, value: str, since: int, more: Iterable[Tuple[str, str]] = (), after: bool = True) -> None:
        """本单号唯一（:class:`Unique`）：同一 (表, 键) 只记一次，``since`` 取较早的（多核几行无妨）。``more``：多栏键的其余几栏。"""
        more = tuple((str(name).upper(), str(v).strip()) for name, v in more)
        key = (table.upper(), field.upper(), str(value).strip(), more)
        for i, op in enumerate(self._ops):
            if isinstance(op, Unique) and (op.table, op.field, op.value, op.more) == key and op.after == after:
                if since < op.since:
                    self._ops[i] = Unique(op.table, op.field, op.value, int(since), op.more, after)
                return
        self._ops.append(Unique(key[0], key[1], key[2], int(since), more, after))

    def extend(self, ops: Iterable[Op]) -> None:
        """接现成的操作清单（例：``glbal_mark.ops``）：逐条按上面的规则记（Swap / Add 照样合并）。"""
        for op in ops:
            if isinstance(op, Append):
                self.append(op.table, op.values, op.native, op.verbatim)
            elif isinstance(op, Swap):
                self.swap(op.table, op.recno, op.changes)
            elif isinstance(op, Add):
                self.add(op.table, op.recno, op.deltas, op.expect)
            elif isinstance(op, Latest):
                self.latest(op.table, op.recno, op.dates)
            elif isinstance(op, Unique):
                self.unique(op.table, op.field, op.value, op.since, op.more, op.after)
            else:
                self.delete(op.table, op.recno)

    # 读
    def pending(self, table: str) -> List[Dict[str, Value]]:
        return [values for _handle, values in self.pending_items(table)]

    def pending_items(self, table: str) -> List[Tuple[int, Dict[str, Value]]]:
        key = table.upper()
        return [(i, dict(op.values)) for i, op in enumerate(self._ops) if isinstance(op, Append) and op.table == key]

    missing = object()

    def current(self, table: str, recno_: int, name: str, stored: Value = None):
        """这一行这一栏在本次记录之后的值：``stored`` 是真表里读到的当前值。"""
        key, name = (table.upper(), int(recno_)), name.upper()
        value = stored
        at = self._swaps.get(key)
        if at is not None and name in self._ops[at].changes:
            value = self._ops[at].changes[name][1]
        at = self._adds.get(key)
        if at is not None and name in self._ops[at].deltas:
            op = self._ops[at]
            # 带 expect：与以前的比对后改一样回算好的新值（同一单再改这件品时按它再算，字节与以前相同）
            value = op.expect[name][1] if name in op.expect else Decimal(str(value or 0)) + op.deltas[name]
        at = self._latest.get(key)
        if at is not None and name in self._ops[at].dates:
            day = self._ops[at].dates[name]
            value = day if value is None or day > value else value
        return value

    @property
    def ops(self) -> List[Op]:
        return [op for op in self._ops if op is not None]

    def handles(self, applied: "Applied") -> Dict[int, int]:
        """执行后：句柄 → 实际行号（与 ``applied.appended`` 按追加顺序一一对应）。"""
        numbers = iter(number for _table, number in applied.appended)
        return {i: next(numbers) for i, op in enumerate(self._ops) if isinstance(op, Append)}


# 写入时段内别人（Express）新存的凭证借贷不平（12-03 照写）：随回执 ``notes.express_unbalanced = ["凭证号: Dr x Cr y", …]`` 回云端。
# 我们这笔照常成功（已读回核对）；不平的单要人在 Express 里看，补救：Express 跑一次重算（X0b 实验：两台 Express 同时存单偶尔少加）。
NOTE_EXPRESS_UNBALANCED = "express_unbalanced"
RECHECK_SECONDS = 5.0   # Express 存一张单分几次锁追加分录：刚好读在半中间会暂时不平，等一下再读一次
JOURNAL = "GLJNLIT"


def row_count(account_dir, table: str) -> Optional[int]:
    """表头里的行数（只读文件头 8 字节，不开表）；没有这张表回 None。"""
    path = Path(account_dir) / f"{table.upper()}.DBF"
    try:
        with S.open_raw(path) as handle:
            head = handle.read(8)
    except OSError:
        return None
    return int.from_bytes(head[4:8], "little") if len(head) == 8 else None


UNBALANCED_LOOKBACK = 2000   # 上次核对之后最多回看这么多行（隔太久没写的账套，第一次只看最近的）
UNBALANCED_REMEMBER = 500    # 已报过的凭证号记这么多个（同一张只报一次）
VOUCHER_BACK = 300           # 不平的凭证在起点前按行号回看这么多行取全（Express 一张凭证的分录连着追加，远小于此）


def express_unbalanced(account_dir, since: int, ours, *, recheck: float = RECHECK_SECONDS, sleep=None) -> List[str]:
    """写入时段内别人（Express）新存的、借（TRNTYP 0）贷（1）合计不等的凭证 → ["凭证号: Dr x Cr y", …]。

    - 看的范围：从「上次核对读到的行」（``PEARNLY.DOCNO`` 用途 unbalanced，最多回看 :data:`UNBALANCED_LOOKBACK` 行）与 ``since``
      （本次 commit 动手前的行数）较早的那个起，到现在的尾部；不是我们追加的（``ours``：行号）未删行。上次核对时 Express 还没存完、
      窗口外才落最后一行的凭证，这次照样看得到（主会话 12-04）。
    - 看起来不平的凭证先在起点前按行号回看 :data:`VOUCHER_BACK` 行重算（不经索引）；仍不平的（少见：Express 改旧单把分录追加在远处）
      再按 VOUCHER 索引取全裁定一次——这一步在写完之后、不在任何持锁窗口里，runner 对这张表只加一次读锁（毫秒级），只有嫌疑时才发生；
      第一次有不平的等 ``recheck`` 秒再看一次。
    - 同一张凭证只报一次：报过的记进 ``PEARNLY.DOCNO``，之后不再报。
    只读尾部、不扫整表、不进持锁窗口；读不了表回空（不影响这笔）。"""
    from . import cdx_lookup, docno

    path = Path(account_dir) / f"{JOURNAL}.DBF"

    def sums_of(table, rows) -> Dict[str, List[Decimal]]:
        out: Dict[str, List[Decimal]] = {}
        for row in rows:
            if dbf.is_deleted(row):
                continue
            side = str(row["TRNTYP"] or "").strip()
            amount = Decimal(str(row["AMOUNT"] or 0)).quantize(Decimal("0.01"))
            pair = out.setdefault(str(row["VOUCHER"] or "").strip(), [Decimal(0), Decimal(0)])
            pair[0 if side == "0" else 1] += amount
        return out

    def scan(table, start: int, reported: set) -> Dict[str, List[Decimal]]:
        # 挑嫌疑只看别人的行（本批追加的不算「别人新存」）；整张重算时本批的行照算——补齐（express_repair）补上的那一行就是本批追加的，
        # 不算进去会把刚补平的凭证报成不平（code review 12-04）
        window = list(range(start, len(table)))
        rows = [table[index] for index in window if index + 1 not in ours]
        bad = {v: pair for v, pair in sums_of(table, rows).items() if pair[0] != pair[1] and v not in reported}
        if bad:
            mine = [table[index] for index in window if index + 1 in ours and str(table[index]["VOUCHER"] or "").strip() in bad]
            rows = rows + mine
            bad = {v: pair for v, pair in sums_of(table, rows).items() if v in bad and pair[0] != pair[1]}
        if bad:   # 起点前回看一段（按行号直读，不经索引），把跨过起点的凭证的全部未删行算进来重算
            back = [table[index] for index in range(max(0, start - VOUCHER_BACK), start)
                    if str(table[index]["VOUCHER"] or "").strip() in bad]
            whole = sums_of(table, back + rows)
            for voucher in list(bad):
                pair = whole.get(voucher)
                if pair is None or pair[0] == pair[1]:
                    bad.pop(voucher)
                else:
                    bad[voucher] = pair
        if bad:   # 仍不平（少见）：Express 改旧单时把分录追加在远处（真账套 TEST RR0000110 隔 745 行）→ 按索引取全再裁定一次
            found = cdx_lookup.find_many(account_dir, JOURNAL, "VOUCHER", sorted(bad))
            if found is not None:
                whole = sums_of(table, list(cdx_lookup.records(table, [n for hits in found.values() for n in hits])))
                for voucher in list(bad):
                    pair = whole.get(voucher)
                    if pair is None or pair[0] == pair[1]:
                        bad.pop(voucher)
                    else:
                        bad[voucher] = pair
        return bad

    try:
        table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        table.open(dbf.READ_ONLY)
        try:
            state = docno.mark(account_dir, JOURNAL, "unbalanced", table, "VOUCHER") or {}
            reported = set(state.get("reported") or [])
            start = since
            if isinstance(state.get("rows"), int):
                start = min(since, max(state["rows"], since - UNBALANCED_LOOKBACK))
            bad = scan(table, start, reported)
        finally:
            table.close()
        if bad and recheck:
            (sleep or time.sleep)(recheck)
            table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
            table.open(dbf.READ_ONLY)
            try:
                bad = scan(table, start, reported)
            finally:
                table.close()
        table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        table.open(dbf.READ_ONLY)
        try:
            remembered = (sorted(reported) + sorted(bad))[-UNBALANCED_REMEMBER:]
            docno.keep(account_dir, JOURNAL, "unbalanced", table, "VOUCHER", len(table), reported=remembered)
        finally:
            table.close()
    except Exception:   # 核对本身出错：不影响这笔，记日志
        log.exception("[shared-write] could not check vouchers saved meanwhile")
        return []
    return [f"{voucher}: Dr {dr:.2f} Cr {cr:.2f}" for voucher, (dr, cr) in sorted(bad.items())][:40]


# 写入时段内别人（Express）新存、但分录或凭证头整张缺了的凭证（12-04 两台实测：Express 抢 GLJNLIT 索引 / 表头锁只试一次，撞上就
# 静默丢掉整张单的分录、不报错，HS0000065 / 066；抢 GLJNL 表头锁撞上丢凭证头，HS0000075）：随回执
# ``notes.express_no_lines = ["凭证号: no lines" / "凭证号: no head", …]`` 回云端，服务端与借贷不平同一句展示（窗口4 ba40eb090）。
# 只认凭证头与分录互相对不上这种确定的缺失；「业务单无凭证」「有税额无税行」靠推断（Express 允许暂不过账、收款凭证号不一定等于单号、
# POS 不一定有税行），4 本真账套上大量误报，不做（ISVAT 丢税行 HS0000073 / 076 因此不在检出范围，见结论页已知限制）。
NOTE_EXPRESS_NO_LINES = "express_no_lines"
HEAD_TABLE = "GLJNL"                         # 凭证头
HEAD_BACK = 300                              # 分录找不到头时先在凭证头尾部看这么多行
HEAD_DEEP = 20000                            # 用不了索引时往前找凭证头的上限行数（约 3.7 MB，只在有嫌疑时读）
MISSING_REMEMBER = 200                       # 已报过的凭证号记这么多个（同一张只报一次）


def heads_since(account_dir) -> Dict[str, int]:
    """commit 动手前凭证头与分录表的行数（只读表头 8 字节）：写后核「有头无分录 / 有分录无头」的起点。"""
    out = {}
    for table in (HEAD_TABLE, JOURNAL):
        number = row_count(account_dir, table)
        if number is not None:
            out[table] = number
    return out


def express_missing(account_dir, since: Dict[str, int], ours: Dict[str, set], *, recheck: float = RECHECK_SECONDS,
                    sleep=None) -> List[str]:
    """写入时段内别人新存的凭证里头与分录对不上的 → ["凭证号: no lines" / "凭证号: no head", …]（各 ≤80 字，最多 40 条）。

    - 有头无分录：``GLJNL`` 起点（``since``）之后别人新加的未删凭证头，``GLJNLIT`` 起点前回看 :data:`VOUCHER_BACK` 行到尾部没有它的未删分录。
      起点之前的凭证头不看（它的分录可能远在回看段之外，提速验收 12-04 在复制出的大账套上误报过）。
    - 有分录无头：``GLJNLIT`` 起点之后别人新加的未删分录，凭证号在 ``GLJNL`` 尾部（有嫌疑时往前最多 :data:`HEAD_DEEP` 行）找不到未删头。
    这段时间别人一行都没新加（两张表表头行数 = 起点 + 本批追加）就什么都不读，直接回空。全按 DBF 顺序读尾部、不经索引、不进持锁窗口；
    有缺的等 ``recheck`` 秒再看一次（Express 可能正存到一半）；同一张只报一次（``PEARNLY.DOCNO`` 用途 missing）。读不了表回空。"""
    from . import cdx_lookup, docno

    def opened(table: str):
        path = Path(account_dir) / f"{table}.DBF"
        if not path.is_file():
            return None
        t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        return t

    def text(row, field: str) -> str:
        return str(row[field] or "").strip()

    def fresh(t, table: str) -> list:
        mine = ours.get(table) or set()
        return [t[i] for i in range(min(since[table], len(t)), len(t)) if i + 1 not in mine and not dbf.is_deleted(t[i])]

    def scan(reported: set) -> List[str]:
        heads, lines = opened(HEAD_TABLE), opened(JOURNAL)
        if heads is None or lines is None:
            for t in (heads, lines):
                if t is not None:
                    t.close()
            return []
        try:
            new_heads = {text(r, "VOUCHER") for r in fresh(heads, HEAD_TABLE)} - {""}
            new_lines = {text(r, "VOUCHER") for r in fresh(lines, JOURNAL)} - {""}
            start = max(0, min(since[JOURNAL], len(lines)) - VOUCHER_BACK)
            have_lines = {text(lines[i], "VOUCHER") for i in range(start, len(lines)) if not dbf.is_deleted(lines[i])}
            no_lines = {v for v in new_heads - have_lines if v not in reported}
            if no_lines:   # 有嫌疑（少见）：按 GLJNLIT 的 VOUCHER 索引裁定（写完之后、只加一次读锁）
                found = cdx_lookup.find_many(account_dir, JOURNAL, "VOUCHER", sorted(no_lines))
                if found is not None:
                    live = {text(r, "VOUCHER") for r in cdx_lookup.records(lines, [n for hits in found.values() for n in hits])}
                    no_lines -= live
            orphan = {v for v in set(new_lines) - new_heads if v not in reported}
            if orphan:   # 分录的头不在新加的头里：先看尾部，再按 GLJNL 的 VOUCHER 索引裁定（GLJNL 索引被占 Express 会等，无害）
                for i in range(len(heads) - 1, max(0, len(heads) - HEAD_BACK) - 1, -1):
                    if not dbf.is_deleted(heads[i]):
                        orphan.discard(text(heads[i], "VOUCHER"))
                if orphan:
                    found = cdx_lookup.find_many(account_dir, HEAD_TABLE, "VOUCHER", sorted(orphan))
                    if found is not None:
                        orphan -= {text(r, "VOUCHER") for r in cdx_lookup.records(heads, [n for hits in found.values() for n in hits])}
                    else:
                        for i in range(len(heads) - 1, max(0, len(heads) - HEAD_DEEP) - 1, -1):
                            if not orphan:
                                break
                            if not dbf.is_deleted(heads[i]):
                                orphan.discard(text(heads[i], "VOUCHER"))
            no_head = sorted(orphan)
        finally:
            heads.close()
            lines.close()
        return [f"{v}: no lines" for v in sorted(no_lines)] + [f"{v}: no head" for v in no_head]

    def others_saved() -> bool:
        for table, start in since.items():
            now = row_count(account_dir, table)
            if now is not None and now > start + len(ours.get(table) or ()):
                return True
        return False

    try:
        if HEAD_TABLE not in since or JOURNAL not in since or not others_saved():
            return []
        heads = opened(HEAD_TABLE)
        try:
            state = docno.mark(account_dir, HEAD_TABLE, "missing", heads, "VOUCHER") or {}
        finally:
            heads.close()
        reported = set(state.get("reported") or [])
        found = scan(reported)
        if found and recheck:
            (sleep or time.sleep)(recheck)
            found = scan(reported)
        if found:
            heads = opened(HEAD_TABLE)
            try:
                remembered = (sorted(reported) + sorted(item.split(":")[0] for item in found))[-MISSING_REMEMBER:]
                docno.keep(account_dir, HEAD_TABLE, "missing", heads, "VOUCHER", len(heads), reported=remembered)
            finally:
                heads.close()
    except Exception:   # 核对本身出错：不影响这笔，记日志
        log.exception("[shared-write] could not check vouchers saved meanwhile for missing heads or lines")
        return []
    return [item[:80] for item in found][:40]


UNIQUE_RECHECKS = 3            # 读回核本单号时尾部有空白行（别人正在存单）：等一下再看，最多这么多次
UNIQUE_RECHECK_SECONDS = 1.0   # Express 追加空白行之后约 1 秒内取号填号（12-04 Procmon ec3）


def check_unique(account_dir, ops: Sequence[Op], applied: "Applied", *, sleep=None) -> None:
    """写完读回：本单号（:class:`Unique`）在取号之后别人新追加的行（不是本批的）里出现了 → :class:`NumberTaken`（调用方撤回、
    稍后重写，重写时重新取号）。补 runner 持锁段核不到的那一种：Express 取号查重在我们写之前、追加与填号在我们写之后
    （12-04 碰撞统计 IV0000133 / 141：Express 的行在前、号是它开单时定的）。软删行同样算用过。

    尾部有这一栏空白的行（别人追加了还没填号）：等 :data:`UNIQUE_RECHECK_SECONDS` 秒再看，最多 :data:`UNIQUE_RECHECKS` 次；仍空白
    照过（记日志：可能是对方存单出错留下的空行）。只按行号读尾部、不经索引、不加锁。"""
    checks = [op for op in ops if isinstance(op, Unique) and op.after]
    if not checks:
        return
    ours = {(str(table).upper(), int(number)) for table, number in applied.appended}
    blank: List[str] = []
    for attempt in range(UNIQUE_RECHECKS + 1):
        blank = []
        for op in checks:
            table = S.Table(str(Path(account_dir) / f"{op.table.upper()}.DBF"), codepage=S.CODEPAGE,
                              unicode_errors=S.UNICODE_ERRORS)
            table.open(dbf.READ_ONLY)
            try:
                for index in range(int(op.since), len(table)):
                    if (op.table.upper(), index + 1) in ours:
                        continue
                    hit = op.hit(table[index])   # 多栏键（首建 STLOC / GLBAL 行）：未删行每栏都相同才算
                    if hit == "taken":
                        value = "/".join(str(v).strip() for _name, v in op.pairs())
                        log.warning("[shared-write] %s %s %s was also used by another writer (row %s) while we wrote",
                                    op.table, op.label(), value, index + 1)
                        raise NumberTaken(f"{op.table.upper()}:{index + 1}:{op.label()} taken {value}")
                    if hit == "pending":
                        blank.append(f"{op.table.upper()}:{index + 1}")
            finally:
                table.close()
        if not blank:
            return
        if attempt < UNIQUE_RECHECKS:
            (sleep or time.sleep)(UNIQUE_RECHECK_SECONDS)
    log.info("[shared-write] rows still blank after our write (another writer's unfinished save?): %s", ",".join(blank))


def own_and_tail(table, name: str, field: str, value: str) -> Optional[list]:
    """读回期间：已打开的 ``table``（账套表 ``name``）里 commit 动手之后追加的行（本批的 + 别人同时新存的）中 ``field`` 等于
    ``value`` 的未删行，按行号升序。不经索引、只按行号读尾部（12-04 照写锁窗口：GLJNLIT / STCRD 的索引锁 Express 只试一次）；
    动手前就有的同号行由写前检查（单号判重）管。不在读回期间 / 这张表没记下写前行数回 None（调用方照旧读）。"""
    applied = _verifying.get()
    if applied is None or name.upper() not in applied.since:
        return None
    start = min(applied.since[name.upper()], len(table))
    out = []
    for index in range(start, len(table)):
        row = table[index]
        if not dbf.is_deleted(row) and str(row[field] or "").strip() == value:
            out.append(row)
    return out


HELD_SECONDS, HELD_POLL_SECONDS = 45.0, 1.0   # 刚写完就被 Express 独占时最多等这么久（写账件的租约 120 秒，写一张十几秒）
SETTLE_SECONDS = 2.0   # 读回不对、又看不出谁占着时，隔这么久再读一次才下结论
FREE_LOOKS = 2         # 连着这么多次都没被占才算放开：重算是逐张占的，两张之间有空档
_took_over: contextvars.ContextVar[bool] = contextvars.ContextVar("shared_write_express_took_over", default=False)
_unread = threading.local()


def _until_free(account_dir, names, end: float) -> bool:
    """等这几张表不再被 Express 独占、重算这类画面也关了；到 ``end``（monotonic）还没有就回 False。逐张占的（别的电脑重算）
    要等这次写的表都空出来，不只看刚才撞上的那张。"""
    from . import account_lock, express_busy

    express_busy.forgive()   # 之前被拦过的读不算数：单已经写进去，这里只看表放没放开
    clear = 0
    while time.monotonic() < end:
        time.sleep(HELD_POLL_SECONDS)
        clear = 0 if account_lock.exclusive_tables(account_dir, names) else clear + 1
        if clear >= FREE_LOOKS:
            return True
    return False


def read_back(account_dir, names, check: Callable[[], None]) -> bool:
    """单已经落盘（写入程序锁着表写完、报了成功），跑一遍读回核对 ``check``（不对就抛）。所有直写路径（:func:`commit`、收款
    ``dbf_receipt``）共用。回 True = 核过、对；抛错 = 不对，调用方撤；回 False = 一直核不了：单已写进去，但没法证实，
    这一遍核对留给写账线放开后补做（:func:`take_unread`）。

    写完的那一刻人在 Express 里按下重算结存这类，表被它独占：读不到、按索引也查不到，不是没写好；这时去撤，撤到一半也被它挡住，
    账套里就剩半张单（12-28 真机 RR691203-001）。它重算过之后再撤，按增量减回去的货值也对不上。所以：

    - 读回失败先看表是不是正被占着。没占着：隔 :data:`SETTLE_SECONDS` 再读一次（别的电脑重算是逐张占的，刚好放开那张时看不出），
      仍不对才算不对；
    - 占着：等它放开再读，几次加起来最多 :data:`HELD_SECONDS`。Express 重算过之后，结存与批次的数以它的为准，不当成我们写错
      （:func:`express_took_over`）；单本身不对、撞号的照旧抛；
    - 等满还没放开：回 False。单留着，不留撤销日志——留着的话下次启动会把人已经看到、可能已经在用的单悄悄撤掉。撞了单号、
      撞了新建主档码的不能留，照抛。"""
    from . import account_lock, express_busy, master_create

    def once() -> None:
        with express_busy.finishing():   # 已经写进去了：读回这一段不因为重算画面让开（让开 = 撤掉写好的单，D-145 审查）
            check()

    end = time.monotonic() + HELD_SECONDS
    settled = False
    token = _took_over.set(False)
    try:
        while True:
            try:
                once()
                return True
            except Exception as exc:  # noqa: BLE001
                taken = account_lock.exclusive_tables(account_dir, names)
                if not taken and not blocked(exc):
                    if not settled:
                        settled = True
                        time.sleep(SETTLE_SECONDS)
                        S.reuse_clear()   # 再读一次就是重新问、重新读：第一遍记下的（连「没查到」）都不算
                        continue
                    exc.express_took_over = _took_over.get()   # 被占过再撤的先核行（:func:`undo`）
                    raise
                log.warning("[shared-write] Express holds %s right after the write, waiting to read back: %s", ",".join(taken) or "a table", exc)
                _took_over.set(True)
                settled = False   # 放开后读回不对，照样隔一会儿再读一次才下结论
                if not _until_free(account_dir, names, end):
                    if isinstance(exc, (Conflict, master_create.CodeTakenMeanwhile)):
                        exc.express_took_over = True
                        raise
                    log.error("[shared-write] Express did not let go in time; the document stands and is read back later")
                    # 放开后补做的就是这一遍核对
                    _unread.checks = [*getattr(_unread, "checks", ()), (list(names), partial(_later, _verifying.get(), once))]
                    return False
                S.reuse_clear()
    finally:
        _took_over.reset(token)


def blocked(exc: Optional[BaseException]) -> bool:
    """这个错是不是表打不开（被独占、或停在重算画面拦下）。``dbf`` 库把系统的错包成自己的，连着起因一起看。"""
    for _step in range(8):
        if exc is None:
            return False
        if isinstance(exc, PermissionError) or isinstance(exc, dbf.DbfError) and "Errno 13]" in str(exc):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def express_took_over() -> bool:
    """读回期间：我们写完之后 Express 独占过这些表（重算结存这类）。它重算出来的结存、批次、成本以它的为准，与我们写的不同不算写错。"""
    return _took_over.get()


def _later(applied: Optional[Applied], once: Callable[[], None]) -> None:
    """过后补做一遍核对：带上那次写入、按 Express 占过算。别的上下文不带（读表缓存带着会读到旧的）。"""
    verifying, took = _verifying.set(applied), _took_over.set(True)
    try:
        once()
    finally:
        _took_over.reset(took)
        _verifying.reset(verifying)


def take_unread() -> list:
    """这条线程上没核成的写入（:func:`read_back` 回 False），取走就清掉：每笔是（要读的表, 核对）。写账线据此先不报成功，等 Express
    放开后补做（:func:`read_unread`）。"""
    checks, _unread.checks = list(getattr(_unread, "checks", ())), []
    return checks


def read_unread(account_dir, checks) -> Optional[bool]:
    """补做没核成的核对。Express 还占着回 False（一张都不读）；没人独占、表却打不开回 None（写账线数着次数）；都对回 True；不对照抛——撤销日志早已丢掉，只能交人看。"""
    from . import account_lock, express_busy

    express_busy.forgive()   # 上次被重算画面拦过的记号不算数：这里只看表此刻放没放开（12-28 真机：放开了还按占着等满两分钟）
    for names, check in checks:
        if account_lock.exclusive_tables(account_dir, names):
            return False
        for again in (True, False):
            try:
                check()
                break
            except Exception as exc:  # noqa: BLE001
                if account_lock.exclusive_tables(account_dir, names):   # 读到一半又被占上的，下次再来
                    return False
                if blocked(exc):
                    return None
                if not again:
                    raise
                time.sleep(SETTLE_SECONDS)
    return True


def finish_undo(account_dir, names, folder: Optional[Path]) -> bool:
    """没撤干净的写入（落盘或撤回途中被 Express 独占挡住）：等表放开，按收窄过的撤销日志把剩下的撤完。撤净回 True；等不到、目录不在
    （开发回落）、认不清的回 False，照旧转人工、留给下次启动。"""
    if folder is None or not _until_free(account_dir, names, time.monotonic() + HELD_SECONDS):
        return False
    _kept.discard(str(folder))
    try:
        why = _settle(Path(folder), Path(account_dir))
    except Exception:   # noqa: BLE001
        log.exception("[shared-write] could not finish the undo in %s", folder)
        why = WHY_UNDO
    if why:
        _kept.add(str(folder))
        return False
    log.warning("[shared-write] the undo was finished once Express let go (%s)", Path(folder).name)
    return True


def undo(applied: Applied, account_dir, names, exc: Optional[BaseException] = None) -> bool:
    """读回不对：撤回；撤到一半被挡住的等放开再撤完。回撤干净没有。写完后被 Express 独占过的（``exc`` 上记着）：那段时间里可能压缩过
    表、行号已是别人的，也可能有人改过、作废了这张——先按撤销日志核行（:func:`_rows_moved`），对不上一行不动、转人工。"""
    if getattr(exc, "express_took_over", False) and applied.folder is not None:
        return finish_undo(account_dir, names, applied.folder)
    return applied.rollback() or finish_undo(account_dir, names, applied.folder)


def commit(rec: Recorder, *, verify=None) -> Applied:
    """交一次记录器：探独占（:class:`Busy`）→ ``APPLY``（:class:`Conflict` / :class:`ApplyError` / :class:`RunnerMissing`，都已撤回）
    → ``verify(applied)`` 读回（抛任何异常 = 按撤销日志撤回后原样再抛）→ 成功丢掉撤销日志，回 :class:`Applied`。
    写后核 Express 同时新存的凭证借贷（``express_unbalanced``）在 A 层下一步并进来。"""
    from . import account_lock, stock_settle

    with recording(rec):
        settled = stock_settle.settle(rec)
    ops = rec.ops
    if not ops:
        return Applied([])
    started = time.monotonic()
    held = account_lock.exclusive_tables(rec.account_dir, tables(ops))
    if held:
        raise Busy(held)
    since = row_count(rec.account_dir, JOURNAL) if JOURNAL in tables(ops) else None
    missing_since = heads_since(rec.account_dir)
    repair_since = repair_window(rec.account_dir)   # Express 丢行自动补齐的起点（写后排一次，见 express_repair）
    before = {table: row_count(rec.account_dir, table) for table in {op.table.upper() for op in ops if isinstance(op, Append)}}
    try:
        applied = apply(rec.account_dir, ops)
    except (Conflict, ApplyError) as exc:
        if getattr(exc, "undone", True) is False and not exc.timeout and finish_undo(rec.account_dir, tables(ops), exc.folder):
            exc.undone = True   # 落盘途中被独占、自己又没撤干净的：表放开后撤完了，按已撤回报
        if not isinstance(exc, RunnerMissing) and getattr(exc, "undone", True):
            repair_after_undo(rec.account_dir, repair_since)
        raise
    applied.since = {table: number for table, number in before.items() if number is not None}
    if settled is not None:
        numbers = rec.handles(applied)
        applied.settled = {(table, number if number > 0 else numbers[-number - 1], name) for table, number, name in settled.cells if number > 0 or -number - 1 in numbers}
        applied.recosted = settled.own
    written = time.monotonic() - started
    if written > SLOW_SECONDS:
        log.warning("[shared-write] slow: probe-to-written %.2fs (limit %.0fs), tables %s", written, SLOW_SECONDS, ",".join(tables(ops)))
    def check():
        if verify is not None:
            verify(applied)
        check_unique(rec.account_dir, ops, applied)

    token = _verifying.set(applied)
    try:
        read_back(rec.account_dir, tables(ops), check)
    except Exception as exc:
        undone = undo(applied, rec.account_dir, tables(ops), exc)
        if not undone:
            log.error("[shared-write] readback failed and the undo did not finish")
        else:
            repair_after_undo(rec.account_dir, repair_since)
        exc.undone = undone   # 撤干净没有：调用方据此分 ERR_UNDO_INCOMPLETE（同收款）
        if isinstance(exc, Conflict) and not undone:   # 撞号撤不干净：不能按「稍后重写」报
            raise ApplyError(f"{exc}, undo failed", undone=False) from exc
        raise
    finally:
        _verifying.reset(token)
    applied.close()
    applied.notes.update(rec.notes)
    # 以下都在写成、丢掉撤销日志之后：出任何错只记日志，不能让已写成的单被报成失败、重派再写一张（code review 1204 第 9 条）
    try:
        # 这次真正追加的主档行（供应商 / 客户 / 物料）随写成回执报回服务端目录（``new_masters``，写账线套着记录时才记，12-05）
        from . import new_masters

        new_masters.note_appended((op.table, op.values) for op in ops if isinstance(op, Append))
    except Exception:
        log.exception("[shared-write] could not note the new master rows; the write itself stands")
    try:
        if since is not None:
            ours = {number for table, number in applied.appended if table.upper() == JOURNAL}
            others = express_unbalanced(rec.account_dir, since, ours)
            if others:
                log.warning("[shared-write] vouchers saved meanwhile do not balance: %s", others)
                applied.notes[NOTE_EXPRESS_UNBALANCED] = others
        mine: Dict[str, set] = {}
        for table, number in applied.appended:
            mine.setdefault(table.upper(), set()).add(number)
        missing = express_missing(rec.account_dir, missing_since, mine)
        schedule_repair(rec.account_dir, repair_since, mine)
        if missing:
            log.warning("[shared-write] documents saved meanwhile have no journal lines: %s", missing)
            applied.notes[NOTE_EXPRESS_NO_LINES] = missing
    except Exception:
        log.exception("[shared-write] after-write checks failed; the write itself stands")
    return applied


def repair_window(account_dir) -> Dict[str, int]:
    """Express 丢行补齐的起点（``express_repair.window``）；读不出回空（这次不排补齐），不挡写入。"""
    from . import express_repair

    try:
        return express_repair.window(account_dir)
    except Exception:
        log.exception("[shared-write] could not read the repair window; no repair scheduled for this write")
        return {}


def repair_after_undo(account_dir, since: Dict[str, int]) -> None:
    """写入撞上 / 读回不符、已撤干净：这次尝试照样在写入时段里（②段追加后才撞上的已追加过行、占过 Express 也要的索引锁），
    按写前起点照常排一轮补齐（A层接手6 碰撞 D5：两台的第一张都在反复撞上重写、11 分钟没写成，这段时间 Express 丢的两张没人看）。
    我们的行已撤（补齐不碰有删除行的凭证）；没撤干净不排——自己留下的半张不能当成别人丢的行去补。出错只记日志、不改变写入结果。"""
    try:
        schedule_repair(account_dir, since, {})
    except Exception:
        log.exception("[shared-write] could not schedule the repair after an undone write")


def schedule_repair(account_dir, since: Dict[str, int], mine: Dict[str, set]) -> None:
    """写成之后排 Express 丢行补齐（``express_repair.schedule``）；排不上（落盘清单坏了、起不了线程）只记日志——单已写成。"""
    from . import express_repair

    try:
        express_repair.schedule(account_dir, since, mine)
    except Exception:
        log.exception("[shared-write] could not schedule the express repair; the write itself stands")


# ── 记录期间读函数显式取本单待追加行（照写全路径，主会话 12-04 更正：不隐式改 live_rows，读函数自己合并） ───────────

_current: contextvars.ContextVar[Optional["Recorder"]] = contextvars.ContextVar("shared_write_recorder", default=None)
_verifying: contextvars.ContextVar[Optional[Applied]] = contextvars.ContextVar("shared_write_verifying", default=None)


def verifying() -> Optional[Applied]:
    """读回期间回这次 :func:`commit` 的 :class:`Applied`（读回要核「之后别人写的」时用它的 ``since`` / ``appended``），否则 None。"""
    return _verifying.get()


def reported(table: str, recno: Optional[int], name: str, default: Value) -> Value:
    """读回期间：``表`` 第 ``recno`` 行 ``name`` 栏若是本批按增量加 / 取较晚写的，回 runner 回报的锁内结果（含 Express 在我们
    读之后、加锁之前同时加进去的那一份），读回拿它当期望值；不是 / 不在读回期间回 ``default``（调用方自己算的值）。"""
    applied = _verifying.get()
    if applied is None or recno is None:
        return default
    values = applied.reported.get((table.upper(), int(recno)))
    if (not values or name.upper() not in values) and (table.upper(), int(recno), name.upper()) in applied.settled:
        return applied.swapped.get((table.upper(), int(recno)), {}).get(name.upper(), default)
    if not values or name.upper() not in values:
        return default
    value = values[name.upper()]
    if value != default and not (isinstance(value, float) and isinstance(default, (int, float, Decimal))
                                 and _same(value, default)):
        log.info("[shared-write] %s:%s %s written as %r under the lock (we computed %r): another writer added meanwhile",
                 table, recno, name, value, default)
    return value


def recosted(docnum: str) -> bool:
    """读回期间：本单自己的成本在提交前整件重算时改过（:mod:`stock_settle`），明细与分录的成本不照写路先前算的核。"""
    applied = _verifying.get()
    return applied is not None and docnum in applied.recosted


def moved_after_us(table: str, recno: Optional[int], name: str, want: Value) -> bool:
    """读回期间：``表`` 第 ``recno`` 行的 ``name`` 栏是不是本批写的（比对后改：runner 在锁内核对旧值并写入，写完才放锁；
    追加的新行：本批追加时写进去的栏）。

    是 → 读回时这一栏与要写的值不一样，只可能是对方在我们放锁之后又改了它（照写：Express 同时存同一件品，12-04 两台实测），
    不是我们没写对——读回按绝对值比这一栏会误判、把写对的单撤掉；调用方记一笔说明，不判失败。``want``：读回要的值，必须就是本批
    写进去的值（不一样 = 我们自己算的和写的对不上，照样判失败）。不在读回期间 / 不是本批写的回 False。"""
    applied = _verifying.get()
    if applied is None or recno is None:
        return False
    written = applied.swapped.get((table.upper(), int(recno)))
    if not written or name.upper() not in written or not _same(written[name.upper()], want):
        return False
    log.info("[shared-write] %s:%s %s changed after we wrote it (another writer), readback skips it", table, recno, name)
    applied.notes.setdefault("moved_after_us", []).append(f"{table.upper()}:{recno}:{name.upper()}")
    return True


@contextlib.contextmanager
def recording(rec: "Recorder"):
    """``with W.recording(rec):`` 期间 :func:`current` 回 ``rec``、:func:`pending` 回它的本单待追加行。只包「算清单」那一段；
    ``commit`` 与读回不包。读函数（按码读主档、发码、克隆模板……）自己显式合并 ``W.pending(表)``——盘上读不到时再看它，
    要连软删行一起数的（发码）把它也数进去。不在记录期间两者都是空，读函数原样。"""
    token = _current.set(rec)
    S.another_plan()   # 撞单重新计划的，整件重算再读一遍是应该的（读预算按一次计划判重复）
    try:
        with S.reuse_reads(), S.keep_windows():   # 这一段不落盘：同一份大表只读一次（12-06），出段即清
            yield rec
    finally:
        _current.reset(token)


def current() -> Optional["Recorder"]:
    """正在记录的记录器；不在记录期间回 None。"""
    return _current.get()


def pending(table: str, opened=None) -> List["PendingRow"]:
    """当前记录器里这张表的本单待追加行（按追加先后）；不在记录期间回空。``opened``：已打开的这张 dbf 表（给了就核对同一账套，
    并按它的栏型给没给值的栏补默认：字符 ""、数字 0、逻辑 False、日期 None；不给则没给值的栏回 None）。"""
    rec = _current.get()
    if rec is None:
        return []
    fields: Dict[str, tuple] = {}
    if opened is not None:
        path = Path(str(getattr(opened, "filename", "") or ""))
        if path.name and not _same_dir(path.parent, rec.account_dir):
            return []
        fields = {name.upper(): opened.field_info(name) for name in opened.field_names}
    return [PendingRow(handle, values, fields) for handle, values in rec.pending_items(table)]


def _same_dir(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


class PendingRow:
    """本单待追加行的只读视图：``r.FIELD`` / ``r["FIELD"]``（大小写都行）；表里有、本单没给的栏按空（字符）/ 0（数字）/
    None（日期）/ False（逻辑）。``handle`` 给 ``rec.update`` 用；没有行号（``W.recno`` 回 None）。"""

    def __init__(self, handle: int, values: Dict[str, Value], fields: Dict[str, tuple]):
        object.__setattr__(self, "handle", handle)
        object.__setattr__(self, "_values", {k.upper(): v for k, v in values.items()})
        object.__setattr__(self, "_fields", fields)

    def _get(self, name: str):
        key = name.upper()
        if key in self._values:
            return self._values[key]
        if key not in self._fields:
            if not self._fields:
                return None   # 没给表结构（``W.pending(表)`` 没传 ``opened``）：没给值的栏回 None
            raise AttributeError(name)
        kind = chr(self._fields[key][0])
        return "" if kind in "CM" else 0 if kind in "NFBYI" else False if kind == "L" else None

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._get(name)

    def __getitem__(self, name: str):
        try:
            return self._get(name)
        except AttributeError:
            raise KeyError(name) from None

    def __setattr__(self, name, value):
        raise TypeError("a pending row is read-only; use rec.update(row.handle, …)")
