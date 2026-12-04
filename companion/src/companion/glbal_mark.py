# -*- coding: utf-8 -*-
"""写完分录后把科目余额表 GLBAL 的对应格标成「待重算」（照 Express 原生；所有会写分录的直写共用这一步）。

Express 原生保存一张单（11-12 正版 Express，Process Monitor 抓取 + 前后文件比对，共享笔记「共享写入实验-11-12/GLBAL核实/」与 P0）：
不累加 GLBAL 的金额，而是对每行分录对应的 GLBAL 行（键 = 科目 ACCNUM + 部门 DEPCOD）把计算状态栏 ``CALSTA`` 里「该期间那一位」置成
``'0'``（待重算）；金额栏、期初栏、LY / NY 栏不动，与借贷方向无关。之后 Express 重算时只重算标了 0 的格，从 GLJNLIT 重新求和。

我们的直写以前写了 GLJNL / GLJNLIT 却不标 CALSTA：那些格仍是 ``'1'``（已算好），写的金额进不了科目余额与试算表，直到有人跑整本重算
（69EXP\\TEST 里我们写的 RE0000006 三个科目 11 月不在 GLBAL 里、CALSTA 全 1；Express 自己录的 RR0000094 四行被标了 0）。

做法：本年度（ISPRD 的 CY 段）第 k 期 → ``CALSTA`` 第 k 位（实证：11 月单、1 月起账的账套标第 11 位）；下一年度（NY 段）第 k 期 →
第 12 + k 位（11-12 只读统计 S 盘副本 1033 套：第 13–24 位出现 0 的 2388 格里 2386 格正是 NY 那一期有分录的位置）。只把 ``'1'`` 改成 ``'0'``，
别的字节一个不动、不追加行、不动索引键（GLBAL 不重建索引）；``'0'`` 已是待重算，不用改。

照原生的另外两种情形（11-12 测试机2 正版 Express、`70EXP\\test` 原生录 RR0000025 / RR0000026，录前录后比 GLBAL 原始字节）：
- 那一位是空格（这一期还没算过，重算时整期照算）：Express 不碰 → 我们也不写、不报；
- 对应的「科目 + 部门」行不存在：Express **追加一行**——科目码、部门照填，项目、计算状态全空格，金额栏全 0，表头只改行数 →
  我们照样追加（记成一条追加，索引随 runner ``APPLY`` 增量维护）。常见情形只改一个字符。

还没证据、**不猜**的情形（主会话 11-12）：这几格不写，记进回执 ``meta.glbal_unmarked``（「科目|部门|期: 原因」），由人跑一次重算：
- 单据日期不在 ISPRD 的本年度与下一年度里（判不出期间）；
- 那一位不是 ``'1'``、``'0'`` 也不是空格；
- 账套没有 GLBAL 表。

算成操作清单（:func:`ops`：比对后改 ``CALSTA`` + 缺行照原生追加），由各写路并进同一个记录器、同一次 ``APPLY``；写后读回与撤回
由 ``shared_write.commit`` 统一做。12-04 照写起不再有直接写盘的 ``mark``（机器闸零容忍）。

调用方式（各写路记完 GLJNLIT 之后，一个记录器里多段分录汇总后只调一次）::

    rec.extend(glbal_mark.ops(account_dir, written))   # written：本单全部 GLJNLIT 行（dict，至少有 ACCNUM、DEPCOD、VOUDAT）

没标上的格由 :func:`collecting` 收集（``worker._handle_dbf_task`` 包住一次写入），随回执 ``meta.glbal_unmarked`` 回云端。
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Tuple

import dbf

from . import dbf_schema as S
from . import fiscal_period
from .logger import get_logger

log = get_logger(__name__)

TABLE = "GLBAL"
FIELD = "CALSTA"
PENDING, DONE, NEVER = "0", "1", " "  # 待重算 / 已算好 / 这一期还没算过

REASON_NO_TABLE = "no GLBAL"
REASON_PERIOD = "period not in this or next fiscal year"
REASON_STATE = "calculation state not set"

_unmarked: contextvars.ContextVar[Optional[List[str]]] = contextvars.ContextVar("glbal_unmarked", default=None)


@contextlib.contextmanager
def collecting() -> Iterator[List[str]]:
    """收集这一次写入里没标上的格（「科目|部门|期: 原因」）。"""
    bucket: List[str] = []
    token = _unmarked.set(bucket)
    try:
        yield bucket
    finally:
        _unmarked.reset(token)


def _note(text: str) -> None:
    bucket = _unmarked.get()
    if bucket is not None and text not in bucket:
        bucket.append(text)
    log.warning("科目余额没标待重算：%s", text)


def position(period) -> int:
    """这一期在 ``CALSTA`` 里是第几位：本年度第 k 期 → 第 k 位，下一年度第 k 期 → 第 12 + k 位。"""
    return period.index + (fiscal_period.PERIODS_PER_SLOT if period.slot == fiscal_period.SLOT_NY else 0)


def _day(value) -> Optional[dt.date]:
    if isinstance(value, dt.datetime):
        return value.date()
    return value if isinstance(value, dt.date) else None


def _text(value) -> str:
    return str(value or "").strip()


def _cells(account_dir, entries: Iterable) -> List[Tuple[str, str, Optional[dt.date]]]:
    seen, out = set(), []
    for row in entries or ():
        get = row.get if isinstance(row, dict) else (lambda key, _r=row: getattr(_r, key, None))
        key = (_text(get("ACCNUM")), _text(get("DEPCOD")), _day(get("VOUDAT")))
        if key[0] and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _wanted(account_dir, cells) -> Tuple[dict, List[str]]:
    """要标的格 → ``({(科目, 部门): {位}}, 判不出期间的格)``。"""
    calendar = fiscal_period.load(account_dir)
    wanted: dict = {}
    skipped: List[str] = []
    for acc, dep, day in cells:
        period = calendar.locate(day) if (calendar is not None and day is not None) else None
        if period is None:
            skipped.append(f"{acc}|{dep}|{day}: {REASON_PERIOD}")
            continue
        wanted.setdefault((acc, dep), set()).add(position(period))
    return wanted, skipped


def _marked(state: str, spots, key) -> Tuple[str, List[int], List[str]]:
    """一行的计算状态 → (标完的状态, 真改了的位, 状态不明没标的格)：只把 ``'1'`` 改成 ``'0'``。"""
    text = list(state.ljust(max(len(state), max(spots))))
    touched, odd = [], []
    for index in sorted(spots):
        if text[index - 1] == DONE:
            text[index - 1] = PENDING
            touched.append(index)
        elif text[index - 1] not in (PENDING, NEVER):
            odd.append(f"{key[0]}|{key[1]}|{index}: {REASON_STATE}")
    return "".join(text), touched, odd


def _rows(account_dir, table, accounts) -> list:
    """GLBAL 里这几个科目的未删行（行号升序）：按 Express 以 ACCNUM 开头的标签只读这几行（``cdx_lookup``，12-04 第二轮读表提速：
    以前每笔整表读一遍，NLT 约 5 MB）；用不了索引（合成表、没有 runner、没有合适标签）照旧整表读——两种读法结果相同，回归里拿整表读当标准答案。"""
    from . import cdx_lookup

    if not accounts:
        return []
    hits = cdx_lookup.find_many(account_dir, TABLE, "ACCNUM", sorted(accounts))
    if hits is None:
        return list(S.live_rows(table))
    return cdx_lookup.records(table, (number for numbers in hits.values() for number in numbers))


def ops(account_dir, entries: Iterable) -> list:
    """共享增量写（``shared_write``）用：按上面的规则算成操作清单而不写盘——要改的行比对后把 ``CALSTA`` 换成标好的值，
    没有的「科目 + 部门」行照原生追加（索引由 runner 增量维护，不再重建）。没标上的格照旧记进 :func:`collecting`。"""
    from . import shared_write as W

    cells = _cells(account_dir, entries)
    if not cells:
        return []
    path = Path(account_dir) / f"{TABLE}.DBF"
    if not path.is_file():
        for acc, dep, _day_ in cells:
            _note(f"{acc}|{dep}|: {REASON_NO_TABLE}")
        return []
    wanted, skipped = _wanted(account_dir, cells)
    out: list = []
    table = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        if FIELD not in {name.upper() for name in table.field_names}:
            skipped += [f"{acc}|{dep}|{index}: {REASON_NO_TABLE}" for (acc, dep), spots in wanted.items() for index in spots]
            wanted = {}
        found = set()
        for rec in _rows(account_dir, table, {acc for acc, _dep in wanted}):
            key = (_text(rec["ACCNUM"]), _text(rec["DEPCOD"]))
            spots = wanted.get(key)
            if not spots:
                continue
            found.add(key)
            state = str(rec[FIELD] or "")
            text, touched, odd = _marked(state, spots, key)
            skipped += odd
            if touched:
                out.append(W.Swap(TABLE, W.recno(rec), {FIELD: (state, text)}))
        rows = len(table)
        for acc, dep in wanted:
            if (acc, dep) in found:
                continue
            out.append(W.Append(TABLE, {"ACCNUM": acc, "DEPCOD": dep}))
            # 科目×部门唯一：读表之后 Express 也首次往这个组合过账、先追加了这一行就撞上，撤回后重写时读到对方那一行
            # （code review 1204 第 7 条：以前没有读回核，两行会一直留着，余额被拆成两半）
            out.append(W.Unique(TABLE, "ACCNUM", acc, rows, (("DEPCOD", dep),)))
    finally:
        table.close()
    for text in skipped:
        _note(text)
    return out


__all__ = ["TABLE", "collecting", "ops"]
