# -*- coding: utf-8 -*-
"""共享增量写（照 Express 原生的写法，12-03 NLT #1 / #4；评估 ``docs/work/2026-12-03-nlt-shared-write.md``）。

写路先把一张单要动的行算成一份**操作清单**，再交给随包的 Harbour 程序（``cdx_reindex_runner.exe APPLY``）一次执行：
共享打开表与结构化 CDX、按 FoxPro / VFP 的锁规则加锁（与 Express 同位，11-12 实验 P0 / a0）、索引由 DBFCDX 增量维护。
不整表备份、不整表重建、不整份覆盖回滚。

三种操作：

- :class:`Append` 追加一行（值已算好，行号类字段照原生右对齐）；
- :class:`Swap` 比对后改：锁行 → 锁内重读 → 每个字段的当前值都等于 ``old`` 才写 ``new``，有一个不等整批停下（别人刚改过，
  例：Express 刚取过号、刚收过这张发票）；
- :class:`Add` 按增量加：锁行 → 锁内重读 → 加上去（客户余额、月桶；别人同时加的照样算进去）。

执行时每一步先记撤销信息再动手；任一步失败立即停、按倒序撤销：追加的行把值写回（被打断的空白行也补上，使它进索引）再打删除
标记，比对后改的写回旧值，按增量加的减回。撤销后留下带删除标记的行和用掉的单号（Express 自己作废单据也留痕）。

开发 / 测试（合成表没有 Express 结构化 CDX，``cdx_reindex.dbf_fallback_allowed``）用 :func:`apply_with_dbf`：同一套语义、Python
``dbf`` 库执行、不碰索引。正式包缺 runner 时整单拒写（``REINDEX_UNAVAILABLE``）。
"""
from __future__ import annotations

import datetime as _dt
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

import dbf

from . import cdx_reindex
from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

# 探占用到写完的上限（秒）：低于 Express 开窗口到第一次加锁最快的约 6 秒（11-12 实验 e1），超过记告警（主会话 12-03）
SLOW_SECONDS = 5.0
# runner 一次 APPLY 的总时限：正常几秒；网络盘断开时单个动作最长约 18–19 秒才报错（11-12 d2），留够余量
APPLY_TIMEOUT_SECONDS = 180
# runner 等一行的锁最多多久（秒）：Express 录单时会锁住对方主档那一行到保存（11-12 P0），探过占用后正常拿得到
ROW_LOCK_SECONDS = 10

Value = Union[str, int, float, Decimal, _dt.date, bool, None]


@dataclass(frozen=True)
class Append:
    table: str
    values: Dict[str, Value]
    native: bool = True      # 行号类字段照原生右对齐（``dbf_schema.append_native``）；False = 同 ``table.append`` 原样写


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


Op = Union[Append, Swap, Add]


class Conflict(Exception):
    """比对后改时当前值不是预期的旧值（别人刚改过）：已撤销，什么都没留下。调用方按「等账套」稍后再试。"""


class ApplyError(Exception):
    """执行失败（打不开表、锁等不到、写不进去、runner 超时 / 不在）。``undone`` = 已按撤销日志撤干净。"""

    def __init__(self, message: str, *, undone: bool, timeout: bool = False):
        super().__init__(message)
        self.undone = undone
        self.timeout = timeout


@dataclass
class Applied:
    """执行结果：每个追加操作落在第几行（与清单里的 :class:`Append` 一一对应）、用时。写完还要读回：读回不符时调用方
    :meth:`rollback`（按撤销日志撤回），确认无误后 :meth:`close`（丢掉撤销日志）。"""

    appended: List[Tuple[str, int]] = field(default_factory=list)
    seconds: float = 0.0
    _undo: Optional[object] = None

    def rollback(self) -> bool:
        """按撤销日志撤回这次写的全部内容；撤干净回 True。"""
        undo, self._undo = self._undo, None
        return undo() if undo is not None else True

    def close(self) -> None:
        self._undo = None


def recno(record) -> int:
    """``dbf`` 记录 → 1 起的行号。"""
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
    t = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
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
        if right and name in S.RIGHT_ALIGNED_FIELDS and text:
            text = text.rjust(kind.length)
        return text
    if kind.kind in "NF":
        number = Decimal(str(value or 0))
        return f"{number:.{kind.decimals}f}"
    if kind.kind in "BYI":
        number = Decimal(str(value or 0))
        return format(number, "f")
    if kind.kind == "D":
        return "" if value is None else value.strftime("%Y%m%d")
    if kind.kind == "L":
        return "T" if value else "F"
    raise ValueError(f"field {name} type {kind.kind} is not written by shared write")


def _hex(name: str, kind: _Field, value: Value, right: bool = True, written: bool = True) -> str:
    raw = _text(name, kind, value, right, written).encode(S.CODEPAGE, errors=S.UNICODE_ERRORS)
    if kind.kind == "C":
        raw = raw[:kind.length]
    return raw.hex().upper()


def _pairs(account_dir: Path, structures: Dict[str, Dict[str, _Field]], table: str, values: Dict[str, Value]):
    fields = structures.setdefault(table, _structure(account_dir, table))
    out = []
    for name, value in values.items():
        key = name.upper()
        if key not in fields:
            continue   # 老账套没有这一栏：照旧不写
        out.append((key, fields[key], value))
    return out


def plan_text(account_dir: Path, ops: Sequence[Op]) -> str:
    """操作清单 → runner 的清单文件（一行一个操作，``|`` 分隔，值都是十六进制）：

    ``A|表|字段=值;…``、``S|表|行号|字段=旧值>新值;…``、``D|表|行号|字段=增量;…``。"""
    structures: Dict[str, Dict[str, _Field]] = {}
    lines = []
    for op in ops:
        if isinstance(op, Append):
            parts = [f"{key}={_hex(key, kind, value, op.native)}"
                     for key, kind, value in _pairs(account_dir, structures, op.table, op.values)]
            lines.append(f"A|{op.table.upper()}|{';'.join(parts)}")
        elif isinstance(op, Swap):
            pairs = _pairs(account_dir, structures, op.table, {k: v for k, v in op.changes.items()})
            # 比对用的旧值照读到的原样（开头的空格是数据，例：GLBAL 计算状态栏没算过的位）；要写的新值同 dbf 库去两头空白
            parts = [f"{key}={_hex(key, kind, old, written=False)}>{_hex(key, kind, new)}" for key, kind, (old, new) in pairs]
            lines.append(f"S|{op.table.upper()}|{op.recno}|{';'.join(parts)}")
        else:
            pairs = _pairs(account_dir, structures, op.table, dict(op.deltas))
            parts = [f"{key}={format(Decimal(str(delta)), 'f').encode('ascii').hex().upper()}" for key, _kind, delta in pairs]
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
    return result


def _apply_with_runner(account_dir: Path, ops: Sequence[Op]) -> Applied:
    folder = Path(tempfile.mkdtemp(prefix="pearnly-apply-"))
    plan, undo, out = folder / "plan.txt", folder / "undo.txt", folder / "out.log"
    plan.write_text(plan_text(account_dir, ops), encoding="ascii")
    done = False
    try:
        try:
            subprocess.run([str(cdx_reindex.runner_path()), "APPLY", str(account_dir), str(plan), str(undo),
                            str(ROW_LOCK_SECONDS), str(out)],
                           timeout=APPLY_TIMEOUT_SECONDS, capture_output=True, creationflags=cdx_reindex._NO_WINDOW)
        except subprocess.TimeoutExpired:
            # runner 被杀在半中间：按它留下的撤销日志再撤一遍（UNDO 只认日志里记过的步骤）
            undone = _undo_with_runner(account_dir, plan, undo, folder)
            raise ApplyError(f"APPLY timed out after {APPLY_TIMEOUT_SECONDS}s", undone=undone, timeout=True) from None
        text = out.read_text(encoding="cp874", errors="replace") if out.exists() else ""
        try:
            result = _result(text, ops)
        except ApplyError as exc:
            if exc.undone or "undone=" in text:
                raise
            # runner 没说撤没撤（崩溃、没跑完、版本不认这个动作）：照它留下的撤销日志撤一遍；日志是空的就是什么都没写
            raise ApplyError(str(exc), undone=_undo_with_runner(account_dir, plan, undo, folder)) from None
        done = True

        def rollback() -> bool:
            try:
                return _undo_with_runner(account_dir, plan, undo, folder)
            finally:
                _remove(folder)

        result._undo = rollback
        return result
    finally:
        if not done:
            _remove(folder)


def _remove(folder: Path) -> None:
    for path in folder.iterdir() if folder.exists() else ():
        try:
            path.unlink()
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def _undo_with_runner(account_dir: Path, plan: Path, undo: Path, folder: Path) -> bool:
    if not undo.exists():
        return True   # 一步都还没开始
    out = folder / "undo-out.log"
    try:
        subprocess.run([str(cdx_reindex.runner_path()), "UNDO", str(account_dir), str(plan), str(undo),
                        str(ROW_LOCK_SECONDS), str(out)],
                       timeout=APPLY_TIMEOUT_SECONDS, capture_output=True, creationflags=cdx_reindex._NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False
    text = out.read_text(encoding="cp874", errors="replace") if out.exists() else ""
    try:
        out.unlink()
    except OSError:
        pass
    return "undone=.T." in text


def _result(text: str, ops: Sequence[Op]) -> Applied:
    """runner 输出 → :class:`Applied`；失败按输出里的 ``conflict=`` / ``error=`` 抛错。"""
    values = {}
    appended = []
    for line in text.splitlines():
        if line.startswith("appended="):
            table, _sep, number = line[len("appended="):].partition(":")
            appended.append((table.strip(), int(number)))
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
    return Applied(appended)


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

    def table(name: str):
        key = name.upper()
        if key not in opened:
            t = dbf.Table(str(Path(account_dir) / f"{key}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
            t.open(dbf.READ_WRITE)
            opened[key] = t
        return opened[key]

    try:
        for op in ops:
            t = table(op.table)
            if isinstance(op, Append):
                values = {k: v for k, v in op.values.items() if k.upper() in {f.upper() for f in t.field_names}}
                if op.native:
                    S.append_native(t, values)
                else:
                    t.append(values)
                number = recno(t[-1])
                undo.append(("A", op.table, number))
                appended.append((op.table.upper(), number))
            elif isinstance(op, Swap):
                rec = t[op.recno - 1]
                for name, (old, _new) in op.changes.items():
                    if not _same(rec[name], old):
                        raise Conflict(f"{op.table}:{op.recno}:{name}")
                undo.append(("S", op.table, op.recno, {name: (new, old) for name, (old, new) in op.changes.items()}))
                with rec as fields:
                    for name, (_old, new) in op.changes.items():
                        fields[name] = new
            else:
                rec = t[op.recno - 1]
                undo.append(("D", op.table, op.recno, dict(op.deltas)))
                with rec as fields:
                    for name, delta in op.deltas.items():
                        fields[name] = float(Decimal(str(fields[name] or 0)) + Decimal(str(delta)))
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

    return Applied(appended, _undo=rollback)


def _undo_dbf(table, undo: List[tuple]) -> None:
    for step in reversed(undo):
        t = table(step[1])
        rec = t[step[2] - 1]
        if step[0] == "A":
            dbf.delete(rec)
        elif step[0] == "S":
            with rec as fields:
                for name, (_new, old) in step[3].items():
                    fields[name] = old
        else:
            with rec as fields:
                for name, delta in step[3].items():
                    fields[name] = float(Decimal(str(fields[name] or 0)) - Decimal(str(delta)))


__all__ = ["APPLY_TIMEOUT_SECONDS", "Add", "Append", "Applied", "ApplyError", "Conflict", "Op", "RunnerMissing", "SLOW_SECONDS",
           "Swap", "apply", "apply_with_dbf", "plan_text", "recno", "tables"]
