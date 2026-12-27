# -*- coding: utf-8 -*-
"""Express 自己存单时被别人占锁而静默丢掉的派生行，CC 自动补齐（12-04，评估 docs/work/2026-12-04-express-autorepair-评估.md）。

两台实测（共享笔记「照写-两台实测结论-1204.md」）：Express 存单时抢 GLJNLIT / GLJNL / ISVAT 的索引或表头锁「只试一次」，抢不到就
静默丢掉整张单的分录（有头无分录）、凭证头（有分录无头）或税行，单据本表不丢。CC 照写时也会撞上（与多一个同事同一量级）。
用户口径：不提醒人，从根上补齐，零误修；补不了的只记内部日志，不给用户任何提示（主会话 12-04 审定）。

只补三类、判据都是「4 本真账套 0 例自然出现」的确定缺失（books_real 只读核：凭证 882 张、税行判据前提 813 张）：

- **head**：分录在、凭证头没有，且有同号的 ARTRN / APTRN 单据。头的每一栏都由单据、分录、ISRUN / ISINFO 定（882 张留一法 20 栏全对；
  打印次数 PRNCNT 各版本 Express 写法不同（空 / 0），照同前缀上一张 Express 凭证的样子写；单据没有修改日期时修改人留空）。
- **vat**：单据未作废、不是「服务税未到期」（``SRV_VATTYP='2'``），分录里有一行记在当期税科目（ISINFO ACCNUM06 / 09 / 10，不是
  未到期科目 27 / 28），却没有 ISVAT 行（也没有被删掉的 ISVAT 行）。24 栏由单据与往来户主档定（779 行逐栏全对）。
- **lines**：有头、分录一行都没有。科目按**本账套自己的历史**学：同前缀、同对方、同物料最近两张 Express 凭证科目一致才套用，金额按
  单据合计分到各角色（SEQIT）；每本账套每个前缀先回放该前缀最近的 Express 凭证，至少 :data:`CERTIFY` 张作答全部逐栏一致、且回放段内
  一张不错，才放开这个前缀（books_real 回放 506 张作答 0 错）。没放开就只记日志。

不补：Express 半张单（-120 / -930 只剩单头，明细已丢，Express 当场报错）、「业务单无凭证」（Express 允许不过账，判不准）。

时机（D-145，12-27 改）：不再卡在照写之后半分钟——那正是人写完单去按「重算结存」的时候，扫描撞上 Express 独占文件的头一秒，
Express 会崩（见 ``express_busy``）。照写 ``commit`` 之后只把起点记进落盘清单（:func:`schedule`），真正去看有三个时候：

- **下一次写同一本账时**：顺带看「至少 :data:`SETTLE_SECONDS` 之前那次照写的起点」以前的那一段（``until``）。Express 手上那张早已存完
  （Procmon ec2 / ec3：单头先写、分录与凭证头随后、税行最后，前后可隔十几秒）；这次照写前后才存的单留给下一轮。
- **CC 启动时**（:func:`resume`）。
- **这本账静了 :data:`QUIET_SECONDS` 之后**（没有新的照写）。

同一本账同一时刻只有一轮（:data:`_running`），排着的定时器只有一个（:data:`_timers`）。被独占、本机有 Express 在重算画面：这一轮
立刻结束、不再排定时，条目留在清单里等上面三个时候；断网、别的电脑正写、单被人开着改：隔 :data:`QUIET_SECONDS` 再看，共
:data:`RETRIES` 次，仍是那一个定时器。

一轮里：锁外扫两遍（隔 :data:`STABLE_SECONDS`）都缺、且相关行没变，锁外算好要补的行；只在补写那一段持本机账套写者锁，
锁内再读一遍尾部仍一样、单据与凭证头行此刻没被人锁着（Express 正打开在改）才写，锁着的下一轮再看（主会话 12-04）。
只读水位附近的尾部（按行号，不经索引、不加任何锁），**一张一张开**：开一张、把尾部读进内存、马上关，再开下一张——手上同时
开着的账套文件不超过一张，任何一张打不开手上已经什么都没有。补写走 ``shared_write.commit``（探锁、短锁、读回、撤回）。
同一张只补一次（``PEARNLY.DOCNO`` 用途 ``repaired``）。补写本身在下一次核对里是「我们的行」，不会被当别人的单。
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import dbf

from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

SETTLE_SECONDS = 30.0   # 一次照写过了这么久，它之前存的单才去看：Express 手上那张存完（实测一张从单头到最后一笔 12–15 秒，含 Procmon）
STABLE_SECONDS = 10.0   # 两遍之间隔这么久：两遍都缺、相关行没变才补
QUIET_SECONDS = 600.0   # 这本账没有新的照写满这么久，单独补一轮（当天最后一张也补得上）；够不着 / 被人占着时也隔这么久再看
MARKS = 16              # 每本账记这么多次最近照写的起点（挑「够久以前」那一次当这一轮的上限）
BACK = 300              # 水位前回看这么多行（Express 先写单头、隔几秒才写分录 / 税行，单头可能在水位之前）
HISTORY_DOCS = 5000     # 学科目时往回看这么多张单
HISTORY_ROWS = 60000    # 学科目时凭证头 / 库存卡往回看这么多行（按行号，不经索引）
HISTORY_LINE_ROWS = HISTORY_ROWS * 6   # 分录往回看的行数：一张凭证约 5 行，按比例放大，免得凭证头在范围内、分录只读到一半
CERTIFY = 20            # 放开一个前缀至少要回放对这么多张
REMEMBER = 400          # 已补过的记这么多个
RETRIES = 3             # 够不着 / 别的电脑正写 / 单被人开着时隔一阵再试几次（被独占不试：留给下次照写 / 启动 / 静下来）
DOC_TABLES = ("ARTRN", "APTRN")
VAT_ROLE_ACCOUNTS = ("ACCNUM06", "ACCNUM09", "ACCNUM10")   # ISINFO 的当期进项 / 销项税科目
# 单据（表、RECTYP）→ ISINFO 里的日记账栏（ISRUN 这一本没写 JNLTYP 时用）
JOURNAL_FIELD = {
    ("ARTRN", "1"): "CSHSALJNL", ("ARTRN", "3"): "CRESALJNL", ("ARTRN", "5"): "SALRETJNL", ("ARTRN", "9"): "ARRCPJNL",
    ("APTRN", "1"): "CSHPURJNL", ("APTRN", "3"): "CREPURJNL", ("APTRN", "5"): "PURRETJNL", ("APTRN", "9"): "APRCPJNL",
}
# 分录角色（SEQIT, 借贷）→ 金额取单据哪一项；只做现销 / 赊销（RECTYP 1 / 3）
SALES_ROLES = {("2", "0"): "NETAMT", ("5", "1"): "NETVAL", ("6", "1"): "VATAMT", ("8", "0"): "COST", ("9", "1"): "COST"}
PURCHASE_ROLES = {("0", "0"): "NETVAL", ("3", "0"): "VATAMT", ("6", "1"): "NETAMT"}
CARD_FIELDS = ("DOCNUM", "STKCOD", "XTRNVAL")
LINE_FIELDS = ("SEQIT", "ACCNUM", "DEPCOD", "JOBCOD", "PHASE", "COSCOD", "DESCRP", "TRNTYP", "AMOUNT", "VOUDAT")

_timers: Dict[str, threading.Timer] = {}   # 账套 → 排着的那一个定时器（静下来 / 启动 / 稍后再看），同一本账只有一个
_timers_lock = threading.Lock()
_running: set = set()                      # 正在跑一轮的账套：同一本账同一时刻只有一轮
_marks: Dict[str, list] = {}               # 账套 → [(时刻, 那次照写的起点)]，最近 MARKS 次
_last_round: Dict[str, float] = {}         # 账套 → 上一轮「下次照写顺带看」开始的时刻（两轮之间至少隔 SETTLE_SECONDS）


# ── 读 ───────────────────────────────────────────────────────────────────────────────────────


def _open(account_dir, table: str):
    path = Path(account_dir) / f"{table}.DBF"
    if not path.is_file():
        return None
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    return t


def _s(row, name: str) -> str:
    try:
        return str(row[name] or "").strip()
    except Exception:
        return ""


def _n(row, name: str) -> Decimal:
    try:
        value = row[name]
    except Exception:
        return Decimal(0)
    return Decimal(str(round(float(value or 0), 2)))


def _prefix(number: str) -> str:
    return re.match(r"[^\d]*", number).group(0)


@dataclass
class _Row:
    recno: int        # 1 起
    deleted: bool
    values: dict


def _rows(t, start: int, *, fields: Optional[Sequence[str]] = None) -> List[_Row]:
    names = [n.upper() for n in (fields or t.field_names) if n.upper() in {f.upper() for f in t.field_names}]
    out = []
    S.prefetch(t, start)   # 尾部这一段一次读进内存（逐条读隔网一条一次往返，12-10）
    for i in range(max(0, start), len(t)):
        r = t[i]
        out.append(_Row(i + 1, dbf.is_deleted(r), {n: r[n] for n in names}))
    return out


@dataclass
class _Book:
    """一次扫描读到的尾部（只读、按行号）。"""
    heads: List[_Row] = field(default_factory=list)
    lines: List[_Row] = field(default_factory=list)
    vats: List[_Row] = field(default_factory=list)
    docs: Dict[str, Tuple[str, _Row]] = field(default_factory=dict)      # 单号 → (表, 行)
    cards: List[_Row] = field(default_factory=list)                      # 库存卡尾部（只读 CARD_FIELDS）
    twins: set = field(default_factory=set)                              # 回看段里有两张未删单据的单号（撞号）：不判不补
    head_start: int = 0
    line_start: int = 0


def _read(account_dir, table: str, take):
    """开一张、``take(表)`` 把要的读进内存、马上关（D-145：手上同时开着的账套文件不超过一张）。表不在回 None。"""
    t = _open(account_dir, table)
    if t is None:
        return None
    try:
        return take(t)
    finally:
        t.close()


def _tail(account_dir, since: Dict[str, int], back: Optional[int] = None) -> Optional[_Book]:
    back = BACK if back is None else back
    book = _Book()

    def from_mark(name):
        def take(t):
            start = max(0, min(since.get(name, len(t)), len(t)) - back)
            return start, _rows(t, start)
        return take

    heads = _read(account_dir, "GLJNL", from_mark("GLJNL"))
    if heads is None:
        return None
    lines = _read(account_dir, "GLJNLIT", from_mark("GLJNLIT"))
    if lines is None:
        return None
    book.head_start, book.heads = heads
    book.line_start, book.lines = lines
    book.vats = _read(account_dir, "ISVAT", lambda t: _rows(t, len(t) - back - _grown(t, since, "ISVAT"))) or []
    book.cards = _read(account_dir, "STCRD", lambda t: _rows(t, len(t) - back * 4, fields=CARD_FIELDS)) or []
    for name in DOC_TABLES:
        for row in _read(account_dir, name, lambda t, name=name: _rows(t, len(t) - back - _grown(t, since, name))) or []:
            if not row.deleted:
                number = _s(row.values, "DOCNUM")
                if number in book.docs:
                    book.twins.add(number)
                book.docs[number] = (name, row)
    return book


def _grown(t, since: Dict[str, int], name: str) -> int:
    start = since.get(name)
    return max(0, len(t) - start) if isinstance(start, int) else 0


# ── 判 ───────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Missing:
    kind: str          # head / vat / lines / line（部分丢行）/ voucher（整张凭证被回滚）
    number: str        # 凭证号 = 单号
    table: str         # ARTRN / APTRN
    fingerprint: tuple # 相关行（行号、删除标记）：两遍一致才算稳定


def find(account_dir, since: Dict[str, int], mine: Dict[str, set], *, book: Optional[_Book] = None,
         info: Optional[dict] = None, far: bool = True, until: Optional[Dict[str, int]] = None) -> List[Missing]:
    """水位附近别人新存的单里，确定是 Express 丢了的（判据见模块说明）。我们本批追加的行（``mine``：表 → 行号）不看。
    ``far=False``：不做整表查找（锁内复核用：锁外两遍已查过，之后再出现的只会在尾部），持锁时间只花在读尾部。
    ``until``（表 → 行号）：只看在 ``since`` 之后、``until`` 及之前有动静的单——之后才存的留给下一轮（可能还没存完）。
    「缺不缺」照旧看读到的全部尾部：单头在 ``until`` 之前、分录落在之后的不算缺。"""
    book = book if book is not None else _tail(account_dir, since)
    if book is None:
        return []
    info = info if info is not None else _info(account_dir)
    mine_lines = mine.get("GLJNLIT") or set()
    mine_heads = mine.get("GLJNL") or set()
    heads, dead_heads = defaultdict(list), set()
    for r in book.heads:
        v = _s(r.values, "VOUCHER")
        (dead_heads.add(v) if r.deleted else heads[v].append(r))
    lines, dead_lines = defaultdict(list), set()
    for r in book.lines:
        v = _s(r.values, "VOUCHER")
        (dead_lines.add(v) if r.deleted else lines[v].append(r))
    vats, dead_vats = defaultdict(list), set()
    for r in book.vats:
        d = _s(r.values, "DOCNUM")
        (dead_vats.add(d) if r.deleted else vats[d].append(r))
    found: List[Missing] = []

    def doc_of(number):
        """单号对应的单据；同号有两张（撞号，12-04 碰撞统计 IV0000133 / 141）时两张的凭证会混在一起，不判。"""
        return None if number in book.twins else book.docs.get(number)

    def recent(doc, *groups) -> bool:
        """这张单在写入时段内有动静（单据、凭证头或分录有一行在水位之后）：只看这些，水位前回看段只用来取全。"""
        table, row = doc
        if within(table, row.recno):
            return True
        for name, rows in groups:
            if any(within(name, r.recno) for r in rows):
                return True
        return False

    def within(name, recno) -> bool:
        return recno > since.get(name, recno) and (until is None or recno <= until.get(name, recno))

    # 有分录无头：写入时段内有动静的单，分录在（别人的）、整张表里没有头
    for v, rows in lines.items():
        if not v or all(r.recno in mine_lines for r in rows):
            continue
        doc = doc_of(v)
        if doc is None or heads.get(v) or S.is_pearnly(doc[1].values.get("USERID")) or not recent(doc, ("GLJNLIT", rows)):
            continue
        if not (not far or _head_far_back(account_dir, v, book.head_start)):
            continue
        found.append(Missing("head", v, doc[0], tuple((r.recno, False) for r in rows)))
    # 有头无分录：写入时段内有动静的单，头在、整张表里没有分录（回看段里也没有被删的分录：有删的多半是正在改单）
    for v, rows in heads.items():
        if not v or all(r.recno in mine_heads for r in rows):
            continue
        doc = doc_of(v)
        if doc is None or lines.get(v) or v in dead_lines or S.is_pearnly(doc[1].values.get("USERID")) \
                or not recent(doc, ("GLJNL", rows)):
            continue
        if any(S.is_pearnly(r.values.get("CREBY")) for r in rows) or not (not far or _lines_far_back(account_dir, v, book.line_start)):
            continue
        found.append(Missing("lines", v, doc[0], tuple((r.recno, r.deleted) for r in rows)))
    # 整张凭证被回滚（12-04 晚真机 RR0000529：锁 GLJNLIT 索引时 Express 写了凭证头、分录写不进去又把头删了，单据、库存卡、税行都在）：
    # 写入时段内出现过同号凭证头又被删、现在既没有头也没有分录，单据未作废且库存卡还在（库存卡也删了的是 -120 半张单，明细已丢，不补）
    dead_head_rows = defaultdict(list)
    for r in book.heads:
        if r.deleted:
            dead_head_rows[_s(r.values, "VOUCHER")].append(r)
    live_cards = {_s(r.values, "DOCNUM") for r in book.cards if not r.deleted}
    for v, rows in dead_head_rows.items():
        doc = doc_of(v)
        if doc is None or heads.get(v) or lines.get(v) or v in dead_lines or v not in live_cards:
            continue
        if _s(doc[1].values, "DOCSTAT") != "N" or S.is_pearnly(doc[1].values.get("USERID")) \
                or any(S.is_pearnly(r.values.get("CREBY")) for r in rows) or not recent(doc, ("GLJNL", rows)):
            continue
        if not (not far or _head_far_back(account_dir, v, book.head_start)) or not (not far or _lines_far_back(account_dir, v, book.line_start)):
            continue
        found.append(Missing("voucher", v, doc[0], tuple((r.recno, True) for r in rows)))
    # 部分丢行（碰撞统计 12-04 IV0000108：Express 逐行抢 GLJNLIT 索引锁，丢了其中一行，凭证不平）：头在、分录有但借贷不平
    for v, rows in lines.items():
        doc = doc_of(v)
        if doc is None or not heads.get(v) or all(r.recno in mine_lines for r in rows) or v in dead_lines:
            continue
        if S.is_pearnly(doc[1].values.get("USERID")) or any(S.is_pearnly(r.values.get("CREBY")) for r in heads[v]):
            continue
        if not recent(doc, ("GLJNLIT", rows), ("GLJNL", heads[v])):
            continue
        debit = sum((_n(r.values, "AMOUNT") for r in rows if _s(r.values, "TRNTYP") == "0"), Decimal(0))
        credit = sum((_n(r.values, "AMOUNT") for r in rows if _s(r.values, "TRNTYP") == "1"), Decimal(0))
        if debit != credit:
            found.append(Missing("line", v, doc[0], tuple((r.recno, str(_n(r.values, "AMOUNT"))) for r in rows)))
    # 缺税行：分录有当期税科目，单据未作废、不是服务税未到期，没有（也没删过）ISVAT 行
    vat_accounts = {str(info.get(n) or "").strip() for n in VAT_ROLE_ACCOUNTS} - {""}
    for v, rows in lines.items():
        doc = doc_of(v)
        if doc is None or not vat_accounts or vats.get(v) or v in dead_vats:
            continue
        table, row = doc
        values = row.values
        if _s(values, "DOCSTAT") != "N" or _s(values, "SRV_VATTYP") == "2" or S.is_pearnly(values.get("USERID")):
            continue
        if _n(values, "VATAMT") <= 0:
            continue
        if not any(_s(r.values, "ACCNUM") in vat_accounts and _n(r.values, "AMOUNT") > 0 for r in rows):
            continue
        if all(r.recno in mine_lines for r in rows) or not recent(doc, ("GLJNLIT", rows)):
            continue
        if far and not _vat_far_back(account_dir, v):
            continue
        found.append(Missing("vat", v, table, (row.recno,) + tuple(r.recno for r in rows)))
    return found


def _head_far_back(account_dir, voucher: str, start: int) -> bool:
    """回看段之前也没有这张凭证的头：按 GLJNL 的 VOUCHER 索引裁定（只在有嫌疑时）；用不了索引整表按行读，表不在 = 不补。"""
    return _absent(account_dir, "GLJNL", "VOUCHER", voucher)


def _lines_far_back(account_dir, voucher: str, start: int) -> bool:
    return _absent(account_dir, "GLJNLIT", "VOUCHER", voucher)


def _vat_far_back(account_dir, docnum: str) -> bool:
    """整张表没有这张单的未删税行（按索引；Express 的标签只含未删行）。删掉的税行在回看段里查（这张单在写入时段内有动静，
    人删它的税行也只会在尾部），不为它整表读 ISVAT（大账套几十 MB）。"""
    # 真账套 ISVAT 只有 VATREC+DOCNUM 标签（12-06 极端测试）：进项 P、销项 S 各按组合键查一次，两边都没有才算没有。
    # Express 的 VATREC 只有这两种（ภ.พ.30 进项 / 销项，dbf_schema），写路也只写这两种
    return all(_absent(account_dir, "ISVAT", "DOCNUM", docnum, prefix=("VATREC", vatrec))
               for vatrec in (S.ISVAT_VATREC_INPUT, S.ISVAT_VATREC_OUTPUT))


def _absent(account_dir, table: str, name: str, value: str, *, deleted: bool = False, prefix=None) -> bool:
    """整张表里确实没有 ``name = value`` 的行（``deleted``：连删掉的也没有；``prefix``：只看「前缀栏 = 值」的行）。
    用不了索引就整表按行读（只在有嫌疑时）。"""
    from . import cdx_lookup

    found = cdx_lookup.find_many(account_dir, table, name, [value], deleted=deleted, whole_on_miss=False, prefix=prefix)
    if found is not None:
        return not found.get(value)
    t = _open(account_dir, table)
    if t is None:
        return False
    try:
        for r in t:
            if (deleted or not dbf.is_deleted(r)) and _s(r, name) == value and (not prefix or _s(r, prefix[0]) == prefix[1]):
                return False
        return True
    finally:
        t.close()


# ── 补：凭证头 ───────────────────────────────────────────────────────────────────────────────


def _info(account_dir) -> dict:
    t = _open(account_dir, "ISINFO")
    if t is None or not len(t):
        if t is not None:
            t.close()
        return {}
    try:
        row = t[0]   # 只取一次：每次 t[0] 都从盘上重读这一行（ISINFO 约 500 栏，逐栏取 = 500 次往返，12-11 BIGA 计量）
        return {n.upper(): row[n] for n in t.field_names}
    finally:
        t.close()


def _journal_type(account_dir, table: str, doc: dict, number: str, info: dict) -> Optional[str]:
    """这张单的日记账：ISRUN 里前缀最长匹配的那几本写的 JNLTYP（唯一才用）；都没写照 ISINFO 按单据类型。定不了回 None。"""
    t = _open(account_dir, "ISRUN")
    books = []
    if t is not None:
        try:
            books = [(_s(r, "PREFIX"), _s(r, "JNLTYP")) for r in t if not dbf.is_deleted(r) and _s(r, "PREFIX")]
        finally:
            t.close()
    matched = [(p, j) for p, j in books if number.startswith(p)]
    if matched:
        longest = max(len(p) for p, _j in matched)
        kinds = {j for p, j in matched if len(p) == longest} - {""}
        if len(kinds) == 1:
            return kinds.pop()
        if len(kinds) > 1:
            return None
    name = JOURNAL_FIELD.get((table, _s(doc, "RECTYP")))
    value = str(info.get(name) or "").strip() if name else ""
    return value or None


def head_values(account_dir, missing: Missing, book: _Book, info: dict) -> Optional[dict]:
    table, row = book.docs[missing.number]
    doc = row.values
    lines = sorted((r for r in book.lines if not r.deleted and _s(r.values, "VOUCHER") == missing.number), key=lambda r: r.recno)
    if not lines:
        return None
    jnltyp = _journal_type(account_dir, table, doc, missing.number, info)
    if jnltyp is None:
        log.info("[express-repair] %s: journal type not settled, head not written", missing.number)
        return None
    prefix = _prefix(missing.number)
    sibling = next((r.values for r in reversed(book.heads)
                    if not r.deleted and _prefix(_s(r.values, "VOUCHER")) == prefix and not S.is_pearnly(r.values.get("CREBY"))),
                   None)
    status = _s(doc, "DOCSTAT")
    userid = _s(doc, "USERID")
    days = [r.values.get("CHGDAT") for r in lines if r.values.get("CHGDAT")]
    values = {
        "JNLTYP": jnltyp, "VOUDAT": doc.get("DOCDAT"), "VOUCHER": missing.number, "DESCRP": lines[0].values.get("DESCRP"),
        "TRNSTAT": "P", "DOCSTAT": "N" if status == "M" else status,
        "CREBY": userid, "CREDAT": min(days) if days else doc.get("CHGDAT"),
        # 单据没有修改日期（老版本 / 导入的单）时 Express 的凭证头修改人也空（TEST70 54 张）
        "USERID": userid if doc.get("CHGDAT") else "", "CHGDAT": doc.get("CHGDAT"),
    }
    if sibling is not None and "PRNCNT" in sibling:
        values["PRNCNT"] = sibling.get("PRNCNT")
    return values


# ── 补：税行 ─────────────────────────────────────────────────────────────────────────────────


def _party(account_dir, table: str, code: str) -> Optional[dict]:
    master, key = ("ARMAS", "CUSCOD") if table == "ARTRN" else ("APMAS", "SUPCOD")
    t = _open(account_dir, master)
    if t is None:
        return None
    try:
        names = [n.upper() for n in t.field_names]
        for r in t:
            if not dbf.is_deleted(r) and _s(r, key) == code:
                return {n: r[n] for n in names}
        return None
    finally:
        t.close()


def vat_values(account_dir, missing: Missing, book: _Book) -> Optional[dict]:
    table, row = book.docs[missing.number]
    doc = row.values
    sales = table == "ARTRN"
    party = _party(account_dir, table, _s(doc, "CUSCOD" if sales else "SUPCOD"))
    vatdat = doc.get("VATDAT")
    if party is None or not vatdat:
        log.info("[express-repair] %s: party or VAT date missing, VAT row not written", missing.number)
        return None
    vatprd = vatdat.replace(day=1) if sales else doc.get("VATPRD")
    if not vatprd:
        return None
    base = _n(doc, "NETAMT") - _n(doc, "VATAMT") - _n(doc, "AMTRAT0")
    orgnum = doc.get("ORGNUM") or party.get("ORGNUM") or 0
    return {
        "VATREC": S.ISVAT_VATREC_OUTPUT if sales else S.ISVAT_VATREC_INPUT, "RECTYP": _s(doc, "RECTYP"),
        "VATPRD": vatprd, "VATDAT": vatdat, "DOCDAT": doc.get("DOCDAT"), "DOCNUM": missing.number,
        "REFNUM": missing.number if sales else doc.get("REFNUM"), "DEPCOD": doc.get("DEPCOD"),
        "DESCRP": party.get("CUSNAM" if sales else "SUPNAM"),
        "AMT01": base, "VAT01": _n(doc, "VATAMT"), "AMT02": Decimal(0), "VAT02": Decimal(0), "AMTRAT0": _n(doc, "AMTRAT0"),
        "SELF_ADDED": "N", "HAD_MODIFY": "N", "DOCSTAT": _s(doc, "DOCSTAT"),
        "TAXID": party.get("TAXID"), "ORGNUM": orgnum, "PRENAM": party.get("PRENAM"),
    }


# ── 补：分录（按本账套历史学科目，前缀自证后才放开） ─────────────────────────────────────────


@dataclass
class _History:
    """往回看的单据与它们的凭证、库存卡（按行号读尾部）。"""
    docs: List[Tuple[str, dict]]                    # (表, 单据) 按凭证头行号升序
    heads: Dict[str, dict]
    lines: Dict[str, List[dict]]
    cards: Dict[str, List[dict]]


def _history(account_dir, table: str, prefix: str) -> Optional[_History]:
    """一张一张开（同 :func:`_tail`）：凭证头 → 分录 → 库存卡 → 单据，各读进内存就关。"""
    head_rows = _read(account_dir, "GLJNL", lambda t: _rows(t, len(t) - HISTORY_ROWS, fields=("VOUCHER", "CREBY", "DESCRP")))
    if head_rows is None:
        return None
    heads = {}
    for r in head_rows:
        v = _s(r.values, "VOUCHER")
        if not r.deleted and _prefix(v) == prefix:
            heads[v] = {**r.values, "_recno": r.recno}
    line_rows = _read(account_dir, "GLJNLIT",
                      lambda t: _rows(t, len(t) - HISTORY_LINE_ROWS, fields=("VOUCHER",) + LINE_FIELDS))
    if line_rows is None:
        return None
    lines = defaultdict(list)
    for r in line_rows:
        v = _s(r.values, "VOUCHER")
        if not r.deleted and v in heads:
            lines[v].append({**r.values, "_recno": r.recno})
    cards = defaultdict(list)
    for r in _read(account_dir, "STCRD", lambda t: _rows(t, len(t) - HISTORY_ROWS, fields=CARD_FIELDS)) or []:
        d = _s(r.values, "DOCNUM")
        if not r.deleted and _prefix(d) == prefix:
            cards[d].append(r.values)
    doc_rows = _read(account_dir, table, lambda t: _rows(t, len(t) - HISTORY_DOCS))
    if doc_rows is None:
        return None
    docs = []
    for r in doc_rows:
        d = _s(r.values, "DOCNUM")
        if not r.deleted and d in heads:
            docs.append((table, r.values))
    docs.sort(key=lambda x: heads[_s(x[1], "DOCNUM")]["_recno"])
    return _History(docs, heads, dict(lines), dict(cards))


def _roles(table: str, doc: dict, cards: List[dict]) -> Optional[Dict[Tuple[str, str], Decimal]]:
    if _s(doc, "RECTYP") not in ("1", "3"):
        return None
    spec = SALES_ROLES if table == "ARTRN" else PURCHASE_ROLES
    cost = sum((abs(_n(c, "XTRNVAL")) for c in cards), Decimal(0))
    return {role: (cost if name == "COST" else _n(doc, name)) for role, name in spec.items()}


def _who(table: str, doc: dict) -> str:
    return _s(doc, "CUSCOD" if table == "ARTRN" else "SUPCOD")


def _items(cards: List[dict]) -> tuple:
    return tuple(sorted({_s(c, "STKCOD") for c in cards}))


def _signature(lines: List[dict]) -> list:
    """科目设定（不看行序：补回的行排在最后，与 Express 原样一张的科目一样）。"""
    return sorted((_s(l, "SEQIT"), _s(l, "TRNTYP"), _s(l, "ACCNUM"), _s(l, "DEPCOD"), _s(l, "JOBCOD"), _s(l, "PHASE"), _s(l, "COSCOD"))
                  for l in lines)


def _build_lines(table: str, doc: dict, head: dict, cards: List[dict], learned: Dict[tuple, list]) -> Tuple[Optional[list], str]:
    """按学到的科目与单据金额算出这张凭证的分录（不含时间栏）；定不了回 (None, 原因)。"""
    roles = _roles(table, doc, cards)
    if roles is None:
        return None, "type"
    seen = learned.get((_who(table, doc), _items(cards))) or []
    if len(seen) < 2:
        return None, "no-history"
    if _signature(seen[-1]) != _signature(seen[-2]):
        return None, "history-varies"
    out, used = [], set()
    for line in sorted(seen[-1], key=lambda l: l["_recno"]):
        role = (_s(line, "SEQIT"), _s(line, "TRNTYP"))
        if role in used or role not in roles:
            return None, "role"
        used.add(role)
        if roles[role] == 0:
            continue   # Express 不写金额 0 的行（TEST70 HS0000042 成本 0 没有 8 / 9 两行）
        out.append({"SEQIT": line.get("SEQIT"), "ACCNUM": line.get("ACCNUM"), "DEPCOD": line.get("DEPCOD"),
                    "JOBCOD": line.get("JOBCOD"), "PHASE": line.get("PHASE"), "COSCOD": line.get("COSCOD"),
                    "DESCRP": head.get("DESCRP"), "TRNTYP": line.get("TRNTYP"), "AMOUNT": roles[role],
                    "VOUDAT": doc.get("DOCDAT")})
    if any(amount != 0 and role not in used for role, amount in roles.items()):
        return None, "role-missing"
    return out, "ok"


def _balanced(lines: List[dict]) -> bool:
    debit = sum((_n(l, "AMOUNT") for l in lines if _s(l, "TRNTYP") == "0"), Decimal(0))
    credit = sum((_n(l, "AMOUNT") for l in lines if _s(l, "TRNTYP") == "1"), Decimal(0))
    return bool(lines) and debit == credit


def _same_lines(built: list, actual: List[dict]) -> bool:
    def key(line):
        return tuple(_n(line, "AMOUNT") if f == "AMOUNT" else (line.get(f) if f == "VOUDAT" else _s(line, f)) for f in LINE_FIELDS)
    return sorted(map(key, built), key=str) == sorted(map(key, actual), key=str)


def certify_and_build(table: str, prefix: str, history: _History, target: Optional[Tuple[dict, dict, List[dict]]] = None):
    """回放 ``history`` 里这个前缀的 Express 凭证（每张只用它之前的历史作答）：作答至少 :data:`CERTIFY` 张、全部逐栏一致才放开，
    放开后给 ``target``（单据, 凭证头, 库存卡）算分录。回 (放开否, 分录或 None, 计数)。"""
    learned: Dict[tuple, list] = defaultdict(list)
    tally = Counter()
    answered_ok = 0
    for t, doc in history.docs:
        number = _s(doc, "DOCNUM")
        head = history.heads[number]
        express = not S.is_pearnly(head.get("CREBY")) and not S.is_pearnly(doc.get("USERID")) and _s(doc, "DOCSTAT") == "N"
        if not express:
            continue
        cards = history.cards.get(number, [])
        actual = history.lines.get(number, [])
        if not _balanced(actual):
            tally["unbalanced"] += 1   # 被 Express 弄残的凭证（如碰撞统计 IV0000108 丢一行）：不当答案、不学（正常凭证 4 本 1067 张 0 张不平）
            continue
        built, why = _build_lines(t, doc, head, cards, learned)
        if built is not None:
            if _same_lines(built, actual):
                tally["match"] += 1
                answered_ok += 1
            else:
                tally["mismatch"] += 1
        else:
            tally[why] += 1
        if actual:
            learned[(_who(t, doc), _items(cards))].append(actual)
    certified = tally["mismatch"] == 0 and answered_ok >= CERTIFY
    if not certified or target is None:
        return certified, None, tally
    doc, head, cards = target
    built, why = _build_lines(table, doc, head, cards, learned)
    if built is None:
        tally["target:" + why] += 1
    return certified, built, tally


def _target_cards(account_dir, number: str) -> List[dict]:
    t = _open(account_dir, "STCRD")
    if t is None:
        return []
    try:
        return [r.values for r in _rows(t, len(t) - HISTORY_ROWS, fields=CARD_FIELDS)
                if not r.deleted and _s(r.values, "DOCNUM") == number]
    finally:
        t.close()


def line_values(account_dir, missing: Missing, book: _Book) -> Optional[list]:
    table, row = book.docs[missing.number]
    head = next((r.values for r in book.heads if not r.deleted and _s(r.values, "VOUCHER") == missing.number), None)
    if head is None:
        return None
    prefix = _prefix(missing.number)
    history = _history(account_dir, table, prefix)
    if history is None:
        return None
    history.docs = [(t, d) for t, d in history.docs if _s(d, "DOCNUM") != missing.number]
    certified, built, tally = certify_and_build(table, prefix, history,
                                                (row.values, head, _target_cards(account_dir, missing.number)))
    if not certified or built is None:
        log.info("[express-repair] %s: lines not written (prefix %s certified=%s, %s)", missing.number, prefix, certified, dict(tally))
        return None
    return built


# ── 写 ───────────────────────────────────────────────────────────────────────────────────────


@dataclass
class _Plan:
    """一张要补的：在锁外算好的追加行（锁内只复核、探行锁、写）。"""
    item: Missing
    table: str                     # GLJNL / ISVAT / GLJNLIT / VOUCHER（头 + 分录）
    rows: List[dict]
    native: bool
    lock_rows: Tuple[Tuple[str, int], ...]   # 补之前要确认没被人锁着的行（单据、凭证头）


def plan(account_dir, item: Missing, book: _Book, info: dict) -> Optional[_Plan]:
    """在锁外把这张要补的行算好（读主档、学历史都在这里）；定不了回 None（只记日志）。"""
    doc_table, doc_row = book.docs[item.number]
    lock_rows = [(doc_table, doc_row.recno)]
    lock_rows += [("GLJNL", r.recno) for r in book.heads if not r.deleted and _s(r.values, "VOUCHER") == item.number]
    if item.kind == "head":
        values = head_values(account_dir, item, book, info)
        return None if values is None else _Plan(item, "GLJNL", [values], False, tuple(lock_rows))
    if item.kind == "vat":
        values = vat_values(account_dir, item, book)
        return None if values is None else _Plan(item, "ISVAT", [values], False, tuple(lock_rows))
    if item.kind == "voucher":
        return _plan_voucher(account_dir, item, book, tuple(lock_rows))
    built = line_values(account_dir, item, book)
    if not built:
        return None
    if item.kind == "line":
        built = _the_lost_line(account_dir, item, built, book)
        if built is None:
            return None
    return _Plan(item, "GLJNLIT", [{"VOUCHER": item.number, **line} for line in built], True, tuple(lock_rows))


def _plan_voucher(account_dir, item: Missing, book: _Book, lock_rows) -> Optional[_Plan]:
    """整张凭证被回滚：凭证头照抄被删的那一行（就是 Express 当时写的），分录按已自证前缀的规则重建；分录定不了就整张都不补。"""
    dead = [r for r in book.heads if r.deleted and _s(r.values, "VOUCHER") == item.number]
    head = dict(max(dead, key=lambda r: r.recno).values)
    shadow = _Book(heads=book.heads + [_Row(0, False, head)], lines=book.lines, vats=book.vats, docs=book.docs,
                   cards=book.cards, head_start=book.head_start, line_start=book.line_start)
    built = line_values(account_dir, Missing("lines", item.number, item.table, ()), shadow)
    if not built:
        return None
    return _Plan(item, "VOUCHER", [head] + [{"VOUCHER": item.number, **line} for line in built], True, lock_rows)


def _line_key(line) -> tuple:
    return (_s(line, "SEQIT"), _s(line, "TRNTYP"), _s(line, "ACCNUM"), _s(line, "DEPCOD"), _n(line, "AMOUNT"))


def _live_count(account_dir, table: str, name: str, value: str) -> Optional[int]:
    """整张表里 ``name = value`` 的未删行数（按索引；用不了整表按行数）。表不在回 None。"""
    from . import cdx_lookup

    found = cdx_lookup.find_many(account_dir, table, name, [value], whole_on_miss=False)
    if found is not None:
        return len(found.get(value) or [])
    t = _open(account_dir, table)
    if t is None:
        return None
    try:
        return sum(1 for r in t if not dbf.is_deleted(r) and _s(r, name) == value)
    finally:
        t.close()


def _the_lost_line(account_dir, item: Missing, built: list, book: _Book) -> Optional[list]:
    """部分丢行：按单据与本账套历史算出的整张分录，减去现有的行正好剩一行、现有的行全在里面、补上这一行借贷正好平，才回这一行。"""
    present = [r.values for r in book.lines if not r.deleted and _s(r.values, "VOUCHER") == item.number]
    if _live_count(account_dir, "GLJNLIT", "VOUCHER", item.number) != len(present):
        log.info("[express-repair] %s: some lines lie before the window read, nothing written", item.number)
        return None
    left = list(built)
    for line in present:
        match = next((b for b in left if _line_key(b) == _line_key(line)), None)
        if match is None:
            log.info("[express-repair] %s: a line in the book is not in the rebuilt voucher, nothing written", item.number)
            return None
        left.remove(match)
    if len(left) != 1:
        log.info("[express-repair] %s: %d lines short, not exactly one; nothing written", item.number, len(left))
        return None
    whole = present + left
    debit = sum((_n(l, "AMOUNT") for l in whole if _s(l, "TRNTYP") == "0"), Decimal(0))
    credit = sum((_n(l, "AMOUNT") for l in whole if _s(l, "TRNTYP") == "1"), Decimal(0))
    return left if debit == credit else None


def row_locked(account_dir, table: str, recno: int) -> bool:
    """这一行此刻是不是被别人（Express 正打开这张单在改）锁着：照 VFP 行锁位置（文件偏移 0x7FFFFFFE − 行号，1 字节）立即失败地
    试一下，拿到就马上放开。只在 Windows 上有意义；别的系统、打不开文件都当作没锁（之后照常走 shared_write 的探锁与比对）。"""
    import os

    if os.name != "nt":
        return False
    import msvcrt

    from . import express_busy

    if express_busy.showing():   # 本机 Express 在重算画面：不去开文件探（D-145），当作被人占着、下一轮再看
        return True

    try:
        fd = os.open(str(Path(account_dir) / f"{table}.DBF"), os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        os.lseek(fd, 0x7FFFFFFE - int(recno), os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return True
        os.lseek(fd, 0x7FFFFFFE - int(recno), os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return False
    finally:
        os.close(fd)


def write(account_dir, plans: List[_Plan]) -> List[str]:
    """把算好的补上（每张一次 ``shared_write.commit``，读回不符即撤回）；回 ["单号: head|vat|lines", …]。调用方持账套写者锁。"""
    from . import glbal_mark, shared_write as W

    done = []
    for p in plans:
        item = p.item
        try:
            rec = W.Recorder(account_dir)
            expect = []
            head_rows, line_rows = (p.rows[:1], p.rows[1:]) if p.table == "VOUCHER" else ([], p.rows)
            for row in head_rows:
                rec.append("GLJNL", row, native=False)
                expect.append(("GLJNL", "VOUCHER", item.number))
            if p.table in ("GLJNLIT", "VOUCHER"):
                gi = _open(account_dir, "GLJNLIT")
                try:
                    rows = [S.journal_stamp(gi, row) for row in line_rows]   # 时间栏 = 补写那一刻（主会话 12-04 同意）
                finally:
                    gi.close()
                rec.extend(glbal_mark.ops(account_dir, rows))   # 科目余额对应格标待重算（照 Express 原生，幂等）
                table = "GLJNLIT"
            else:
                rows, table = p.rows, p.table
            for row in rows:
                rec.append(table, row, native=p.native)
            key = "DOCNUM" if table == "ISVAT" else "VOUCHER"
            expect += [(table, key, item.number)] * len(rows)
            W.commit(rec, verify=lambda applied, expect=expect: _verify(account_dir, applied, expect))
            done.append(f"{item.number}: {item.kind}")
            log.warning("[express-repair] repaired %s of %s (%s)", item.kind, item.number, item.table)
        except (W.Busy, OSError):
            raise   # 账套被独占（重算 / 期末 / 重建索引）、本机 Express 在重算画面、够不着：整轮结束，清单里的条目留着下次再补
        except Exception:
            log.exception("[express-repair] could not repair %s of %s; left as it is", item.kind, item.number)
    return done


def _verify(account_dir, applied, expect: List[Tuple[str, str, str]]) -> None:
    by_table = defaultdict(list)
    for table, number in applied.appended:
        by_table[table.upper()].append(number)
    for table in {t for t, _f, _v in expect}:
        wanted = [(f, v) for t, f, v in expect if t == table]
        rows = by_table.get(table, [])
        if len(rows) != len(wanted):
            raise RuntimeError(f"{table}: {len(rows)} rows appended, expected {len(wanted)}")
        t = _open(account_dir, table)
        try:
            for recno, (name, value) in zip(rows, wanted):
                if _s(t[recno - 1], name) != value:
                    raise RuntimeError(f"{table} row {recno}: {name} is not {value}")
        finally:
            t.close()


# ── 时机 ─────────────────────────────────────────────────────────────────────────────────────


def window(account_dir) -> Dict[str, int]:
    """照写动手前各表的行数（只读表头 8 字节）：之后从这里往回看 :data:`BACK` 行。"""
    from . import shared_write as W

    out = {}
    for table in ("GLJNL", "GLJNLIT", "ISVAT") + DOC_TABLES:
        number = W.row_count(account_dir, table)
        if number is not None:
            out[table] = number
    return out


class Later(Exception):
    """有要补的单此刻被人锁着（Express 正打开在改）：别的照补，这几张下一轮再看。"""


@S.entry("repair_check")   # 后台补齐查漏（ADR-029）：写单后核尾部、确定丢了才补（补写走 shared_write.commit）
def run(account_dir, since: Dict[str, int], mine: Dict[str, set], *, sleep: Callable[[float], None] = time.sleep,
        stable: float = STABLE_SECONDS, lock: Optional[Callable] = None,
        until: Optional[Dict[str, int]] = None) -> List[str]:
    """扫两遍（隔 ``stable`` 秒，锁外、只读）都缺、相关行没变的，锁外算好要补的行；然后只在补写这一段持账套写者锁
    （``lock``，缺省 ``account_write_lock.held``）：锁内再读一遍尾部仍一样、单据与凭证头行没被人锁着才写。已补过的不再补。
    回补了的 ["单号: 类别", …]；有被人锁着而留到下一轮的，写完别的后抛 :class:`Later`。``until``：只看到这个起点为止（见 :func:`find`）。"""
    from . import docno
    from .account_write_lock import held

    info = _info(account_dir)
    first = {(m.kind, m.number): m for m in find(account_dir, since, mine, info=info, until=until)}
    if not first:
        return []
    sleep(stable)
    book = _tail(account_dir, since)
    if book is None:
        return []
    second = [m for m in find(account_dir, since, mine, book=book, info=info, until=until)
              if first.get((m.kind, m.number)) == m]
    if not second:
        return []
    heads = _open(account_dir, "GLJNL")
    try:
        state = docno.mark(account_dir, "GLJNL", "repaired", heads, "VOUCHER") or {}
    finally:
        heads.close()
    done_before = set(state.get("done") or [])
    todo = [m for m in second if f"{m.number}: {m.kind}" not in done_before]
    skipped = [m for m in second if f"{m.number}: {m.kind}" in done_before]
    if skipped:
        log.info("[express-repair] already repaired once, not again: %s", [f"{m.number}: {m.kind}" for m in skipped])
    # 先补头和分录、再补税行（税行判据看分录）；每张各自一次写
    todo.sort(key=lambda m: {"head": 0, "voucher": 0, "lines": 1, "line": 1, "vat": 2}[m.kind])
    plans = [p for p in (plan(account_dir, m, book, info) for m in todo) if p is not None]
    left = [f"{m.number}: {m.kind}" for m in todo if all(p.item != m for p in plans)]
    if left:
        log.warning("[express-repair] found but not repaired (internal only): %s", left)
    if not plans:
        return []
    later = []
    with (lock or held)(account_dir):
        third = _tail(account_dir, since)
        now = {(m.kind, m.number): m
               for m in find(account_dir, since, mine, book=third, info=info, far=False, until=until)} if third else {}
        ready = []
        for p in plans:
            if now.get((p.item.kind, p.item.number)) != p.item:
                continue   # 锁外算好之后又变了（Express 刚补上 / 人在改）：不补
            if any(row_locked(account_dir, t, n) for t, n in p.lock_rows):
                later.append(f"{p.item.number}: {p.item.kind}")
                continue
            ready.append(p)
        done = write(account_dir, ready)
        if done:
            # 水位记 0：已补清单不随 PACK / 删行失效（失效会把人后来删掉的再补回去）；写回前重读一次并入别处刚记的（W1 12-04）
            heads = _open(account_dir, "GLJNL")
            try:
                latest = (docno.mark(account_dir, "GLJNL", "repaired", heads, "VOUCHER") or {}).get("done") or []
                merged = list(dict.fromkeys([*latest, *sorted(done_before), *done]))[-REMEMBER:]
                docno.keep(account_dir, "GLJNL", "repaired", heads, "VOUCHER", 0, done=merged)
            finally:
                heads.close()
    if later:
        log.info("[express-repair] held by someone right now, next round: %s", later)
        raise Later(later)
    return done


def schedule(account_dir, since: Dict[str, int], mine: Dict[str, set]) -> None:
    """照写之后：起点记进本机落盘清单（:data:`PENDING_FILE`，并入同一本账已有的），**不在这时去看账套**（D-145）。
    顺带做两件事：这本账有「至少 :data:`SETTLE_SECONDS` 之前」的照写，就起一轮只看到那次起点为止的（同一本账已有一轮在跑、
    或上一轮开始还不到 :data:`SETTLE_SECONDS` 就不起）；把「静下来再补」的那一个定时器重新排到 :data:`QUIET_SECONDS` 之后。
    CC 中途退出，清单还在：下次启动（:func:`resume`）或下一次照写接着补，不漏。"""
    if not since:
        return
    key = str(Path(account_dir))
    now = time.monotonic()
    until = None
    with _timers_lock:
        _remember(key, since, mine)
        marks = _marks.setdefault(key, [])
        chosen = None
        for at, mark in marks:   # 最晚的那一次「够久以前」的照写：它之前存的单，Express 早存完了
            if now - at >= SETTLE_SECONDS:
                chosen = (at, mark)
        if chosen is not None and key not in _running and now - _last_round.get(key, float("-inf")) >= SETTLE_SECONDS:
            until = chosen[1]
            _last_round[key] = now
            marks[:] = [m for m in marks if m[0] > chosen[0]]   # 用过的起点不再用（不为同一段再开一次表）
        # 连着写得很密（持续碰撞时每 1–3 秒重排一次）时不是每次都记：相邻两个起点至少隔这么久，留着的 MARKS 个起点就总能
        # 跨过 SETTLE_SECONDS——不然只剩最近十几秒的，永远挑不出「够久以前」的那一次，碰撞不停补齐就一直不跑（code review 1205 同一情形）
        if not marks or now - marks[-1][0] >= SETTLE_SECONDS / (MARKS - 2):
            marks.append((now, dict(since)))
        del marks[:-MARKS]
        _arm(key, QUIET_SECONDS, 0)
    if until is not None:
        runner = threading.Timer(0.0, _round, args=(key, until))   # 另起线程：这里还持着本机写者锁，补写那一段要等它放开
        runner.daemon = True
        runner.start()


def _arm(key: str, delay: float, attempt: int) -> None:
    """排（或重排）这本账唯一的那个定时器。调用方持 ``_timers_lock``。"""
    pending = _timers.get(key)
    if pending is not None:
        pending.cancel()
    token = object()
    timer = threading.Timer(delay, _fire, args=(key, attempt, token))
    timer.daemon = True
    timer.token = token
    _timers[key] = timer
    timer.start()


# ── 排着的补齐落盘（主会话 12-04：CC 退出不能永久漏补） ───────────────────────────────────────────────

PENDING_FILE = None       # 测试可换；None = %APPDATA%\Pearnly\express_repair_pending.json
PENDING_DAYS = 30         # 落盘条目放这么久还补不成（账套一直打不开）就丢掉并记日志
_pending_lock = threading.Lock()


def _pending_path() -> Path:
    if PENDING_FILE is not None:
        return Path(PENDING_FILE)
    from .config import APPDATA_DIR

    return Path(APPDATA_DIR) / "express_repair_pending.json"


def _pending_load() -> dict:
    try:
        with open(_pending_path(), encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _pending_save(data: dict) -> None:
    path = _pending_path()
    temporary = path.with_suffix(".part")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.replace(temporary, path)
    except OSError as exc:
        log.warning("[express-repair] could not record pending repairs: %s", exc)


def _remember(key: str, since: Dict[str, int], mine: Dict[str, set]) -> int:
    """记下（并入文件里同一账套已有的：起点取早的、本批行号取并集），回这条的序号（:func:`_forget` 只删同一序号的）。"""
    with _pending_lock:
        data = _pending_load()
        old = data.get(key) or {}
        merged_since = {t: min(int(n), int((old.get("since") or {}).get(t, n))) for t, n in since.items()}
        for t, n in (old.get("since") or {}).items():
            merged_since.setdefault(t, int(n))
        merged_mine = {t: sorted({int(x) for x in set(n) | set((old.get("mine") or {}).get(t, []))}) for t, n in mine.items()}
        for t, n in (old.get("mine") or {}).items():
            merged_mine.setdefault(t, sorted(int(x) for x in n))
        seq = int(old.get("seq") or 0) + 1
        data[key] = {"since": merged_since, "mine": merged_mine, "seq": seq, "at": old.get("at") or time.time()}
        _pending_save(data)
        return seq


def _advance(key: str, until: Dict[str, int]) -> None:
    """「看到 ``until`` 为止」的一轮做完：清单里这本账的起点推到 ``until``（之后的还没看，条目留着）；``until`` 之前回看段
    以外的本批行号用不上了，丢掉（清单不随写单次数一直变长）。"""
    with _pending_lock:
        data = _pending_load()
        entry = data.get(key)
        if entry is None:
            return
        since = {t: int(n) for t, n in (entry.get("since") or {}).items()}
        for t, n in until.items():
            if t in since:
                since[t] = max(since[t], int(n))
        entry["since"] = since
        entry["mine"] = {t: [int(x) for x in rows if int(x) > since.get(t, 0) - BACK]
                         for t, rows in (entry.get("mine") or {}).items()}
        _pending_save(data)


def _forget(key: str, seq: Optional[int]) -> None:
    """这一轮扫完（补了或判定不补）：删掉文件里这条——之后又有照写并进来（序号变了）就留着给那一轮。"""
    with _pending_lock:
        data = _pending_load()
        entry = data.get(key)
        if entry is None or (seq is not None and int(entry.get("seq") or 0) != seq):
            return
        data.pop(key, None)
        _pending_save(data)


def resume(*, delay: float = SETTLE_SECONDS) -> List[str]:
    """CC 启动时：上次退出前清单里还没补完的账套，各排一轮（``delay`` 秒后，仍是每本账那一个定时器）。回排上的账套。"""
    out = []
    for key, entry in list(_pending_load().items()):
        if time.time() - float(entry.get("at") or 0) > PENDING_DAYS * 86400:
            log.warning("[express-repair] %s: pending for over %d days, dropped", key, PENDING_DAYS)
            _forget(key, None)
            continue
        if not entry.get("since"):
            _forget(key, None)
            continue
        with _timers_lock:
            _arm(key, delay, 0)
        out.append(key)
    if out:
        log.info("[express-repair] resumed pending repairs: %s", out)
    return out


def _fire(key: str, attempt: int, token: object) -> None:
    """定时器到点。只有还登记着的那一个算数：被新的照写换掉、来不及取消的旧定时器什么都不做。"""
    with _timers_lock:
        current = _timers.get(key)
        if current is None or getattr(current, "token", None) is not token:
            return
        _timers.pop(key, None)
    _round(key, None, attempt)


def _round(key: str, until: Optional[Dict[str, int]], attempt: int = 0) -> None:
    """跑一轮（起点与本批行号取清单里此刻的）。``until`` = 下次照写顺带看的那一种；None = 定时器到点（静下来 / 启动 / 稍后再看）。
    同一本账已有一轮在跑就不跑。"""
    from . import shared_write as W
    from .account_write_lock import Busy as WriterBusy

    from . import express_busy

    with _timers_lock:
        if key in _running:
            return
        _running.add(key)
    try:
        express_busy.forgive()
        entry = _pending_load().get(key) or {}
        since = {t: int(n) for t, n in (entry.get("since") or {}).items()}
        if not since:
            return
        mine = {t: {int(x) for x in n} for t, n in (entry.get("mine") or {}).items()}
        seq = int(entry.get("seq") or 0)
        if until is not None and not any(n > since.get(t, n) for t, n in until.items()):
            return   # 那次起点之前的都看过了
        done = run(key, since, mine, **({"until": until} if until is not None else {}))   # 扫描在锁外，只在补写那一段持账套写者锁
        if done:
            log.warning("[express-repair] %s: %s", key, done)
        if until is None:
            _forget(key, seq)   # 补了或判定不补：这一轮做完（期间又有照写并进来、序号变了的留着）
        else:
            _advance(key, until)
    except (W.Busy, PermissionError) as exc:
        # Express 独占着（重算 / 期末 / 重建索引），或本机有 Express 停在重算画面：马上让开，不排定时（D-145）。
        # 条目还在清单里：下次照写 / CC 启动 / 这本账静下来时再补
        log.info("[express-repair] %s: held exclusively in Express (%s), left for the next write or start", key, exc)
    except (WriterBusy, Later, OSError) as exc:
        if isinstance(exc, OSError):   # 账套这会儿够不着（断网、服务器关机、换了网络）：落盘条目留着，不是没接住的异常
            log.warning("[express-repair] %s: out of reach (%s), repaired next time", key, exc)
        if until is not None:
            return   # 顺带看的那一种不另排：静下来的定时器本来就排着
        if attempt + 1 < RETRIES:
            with _timers_lock:
                if key not in _timers:   # 期间有新的照写已经排了它自己的：不叠
                    _arm(key, QUIET_SECONDS, attempt + 1)
        else:   # 落盘条目留着：下次照写 / CC 启动再补
            log.warning("[express-repair] %s: account busy or out of reach %d times, left for the next round", key, RETRIES)
    except Exception:
        log.exception("[express-repair] %s: the round failed; left in the pending list", key)
    finally:
        with _timers_lock:
            _running.discard(key)
