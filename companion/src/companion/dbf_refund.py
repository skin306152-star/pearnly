# -*- coding: utf-8 -*-
"""收银退货单 SR 写进 Express（载荷 10，销项 ``doctype = SR`` 带 ``refund`` 块；ERP B3b，由 ``dbf_sales.write_sale`` 分流过来）。

照 Express 原生「ใบลดหนี้/รับคืนสินค้า」退现金的写法（服务器测试账套实录 SR0000001：挂原单 HS0000039，退 1 个、100 含税，选「จ่ายคืนเป็นเงินสด」）：

- 单头 ARTRN：RECTYP 5、CNTYP 3（退现金）、SONUM = 原单号、FLGVAT 1、AMOUNT / AFTDISC / TOTAL / NETAMT = 含税、NETVAL = 税前、
  VATAMT、RCVAMT = 含税（退了的钱）、IVCAMT = 原单含税合计、CMPLAPP Y、DOCSTAT N、NXTSEQ = 行数；
- 明细 STCRD：POSOPR 2、FLAG 2、RETSTK Y、PEOPLE = 客户、RDOCNUM = 原单号左对齐、原单行号右对齐到第 15 位（实录「HS0000039     1」，S 盘副本「IV5801890    12」）、
  TRNQTY / UNITPR / TRNVAL 按交易单位记**含税**（同 Express 原生价含税的单，CC 写的 HS / HP 也是）、NETVAL / XSALVAL = 税前、
  XTRNQTY = 库存单位数量、XUNITPR / XTRNVAL = 原单那一行的成本（对应原生「按原批次」）、MREMBAL / MREMVAL / MLOTNUM = 写前的链与当前批的
  指针、LOTBAL / LOTVAL / LUNITPR = 退回这一批（原生同一张 SR0000001，与进货行同一套 ``stock_costing``，12-23）；
- 主档 STMAS 结存加回、各仓 STLOC 退货回仓（只记 LMOVDAT），分仓计价账套更新这个仓的批次链与 LOCVAL；
- 凭证 JNLTYP 03（单据簿 SR 那一行的，没有用 03）：借 退货科目（SEQIT 1，税前）、借 销项税（SEQIT 2）/ 贷 现金（SEQIT 3，含税，账套现金科目
  ACCNUM00），成本回冲 借 存货（SEQIT 8）/ 贷 销货成本（SEQIT 9）；摘要「ลดหนี้/รับคืน + 客户名」；
- 销项税 ISVAT：VATREC S、RECTYP 5、AMT01 / VAT01 正数、REFNUM = SR 自己的单号（混有免税商品时金额栏照载荷 ``vat_fields``，同 HS）；
- 单号是自己编的日期号，ISRUN SR 的下一个号不动（照原生，12-23 D-25）；ARBAL 的 SR 月桶加、ARMAS.BALANCE 减（实录现象：退现金也冲减客户余额，照做不修正）；
- 退款里非现金的部分：同 HS 另记普通日记账凭证，方向相反「借 现金 / 贷 收款科目」（``pos_journal`` ``reverse``）；
- 非库存行（服务、费用：``non_stock_item`` / ``direct_account``）照原生也写一行明细（12-23：SR0000006 与语料 61 行）：POSOPR 2、RDOCNUM 挂原单
  那一行、含税价与行金额、成本 0，FLAG / RETSTK 空；不动 STLOC / STMAS / 成本凭证（分录载荷已按行科目拆好）。原单里对不到的（没有明细的
  旧日汇总）照旧只记金额与总账。明细行号、NXTSEQ 数写了明细的行，按载荷顺序。

换电脑重写、回执丢失后重发、重领任务都不能写出两张：写前按这张退货汇总的唯一引用找 ARTRN 里已写的 SR（RECTYP 5、没作废、SONUM = 原单号、
YOUREF = 载荷参考号（ERP 日汇总票号区间）、DOCDAT = 本次日期、NETAMT = 本次含税合计），有就回那张的单号（``skipped``：回执
``written: false`` / ``duplicate_skipped: true``，同 ``task_journal`` 的写法），一行不写。HS 不查重（用户定），SR 有现成的判重依据。

单号：SR + 佛历年月日 + '-' + 当日序号（同 CC 写的其他单）。写前只读找原单：ARTRN 里这张现销 HS（RECTYP 1、没作废）找不到 →
``REFUND_ORIGINAL_NOT_FOUND``；含税合计与 ERP 记的对不上（在 Express 里被改过）→ ``REFUND_ORIGINAL_CHANGED``；每一行按存货码 + 仓库在
原单 STCRD 里找那一行，找不到 → ``REFUND_LINE_NOT_FOUND``；扣掉以前退货单（RDOCNUM 指向它）已退的数量后不够退 → ``REFUND_EXCEEDS_ORIGINAL``。
这些都整单拒、一行不写（转人工）。写入用记录式写入（``shared_write``，照写全路径 12-03）：整张单先记成操作清单，一次共享加锁写入、
索引随写随更（Express 开着单据窗口照写，只有被独占才等）；任何一步失败或写完读回单头、明细、凭证、销项税、各仓结存不符，按撤销日志撤回。
"""

from __future__ import annotations

import datetime as _dt
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import dbf

from . import account_rules
from . import cdx_lookup
from . import cdx_reindex
from . import dbf_detail
from . import dbf_fields
from . import dbf_remarks
from .dbf_fields import EXEMPT_VATCOD
from .consistency import account_company_matches, read_company
from . import dbf_schema as S
from . import fiscal_period
from . import glbal_mark
from . import master_create
from . import pos_journal
from . import price_digits
from . import stock_costing
from . import stock_location
from . import stock_lookup
from . import stock_sale
from . import stock_units
from . import shared_write as W
from .dbf_writer import (
    ERR_FIELD_WIDTH,
    ERR_LOCATION,
    ERR_REINDEX_UNAVAILABLE,
    ERR_UNDO_INCOMPLETE,
    ERR_VERIFY,
    ERR_WAITING_LOCK,
    ERR_WRITE,
    DbfWriteResult,
    StepClock,
    _WriteError,
    _department_accounts,
    _error_code,
    _f,
    _gl_line,
    _next_docnum,
    _open,
    _verify_index,
    amount_fields,
    check_remarks,
    audit_fields,
    record_chains,
    record_locations,
    settle_costs,
    verify_chains,
    verify_locations,
)
from .logger import get_logger

log = get_logger(__name__)

PREFIX = "SR"
RECTYP = "5"            # ARTRN / ISVAT：退货 / 减价
CNTYP_CASH = "3"        # 退现金（实录 SR0000001）
POSOPR = "2"            # STCRD：退货
FLAG = "2"   # 成本跟原销货
FLAG_AT_COST = "1"   # 成本按当时的均价：原单不在本账套的（真账副本 197 行挂 AVGPR 的全是 1；记成 2，Express 重算找不到原销货就改记 3、不再跟均价）
RETSTK = "Y"            # 货回仓
ORIGINAL_RECTYP = "1"   # 原单：现销 HS
RDOCNUM_WIDTH = 15      # RDOCNUM C(15)：原单号左对齐、原单行号右对齐到第 15 位，中间补空格（S 盘副本 1039 本实测）
SEQIT = {"refund": "1", "output_vat": "2", "cash": "3"}
SEQIT_INVENTORY, SEQIT_COGS = "8", "9"
DESCRIPTION = "ลดหนี้/รับคืน"
ERR_ORIGINAL_NOT_FOUND = "REFUND_ORIGINAL_NOT_FOUND"
ERR_ORIGINAL_CHANGED = "REFUND_ORIGINAL_CHANGED"
ERR_LINE_NOT_FOUND = "REFUND_LINE_NOT_FOUND"
ERR_EXCEEDS = "REFUND_EXCEEDS_ORIGINAL"
ERR_STOCK_ITEM = "STOCK_ITEM_NOT_FOUND"
ERR_CUSTOMER_NOT_COPIED = "REFUND_CUSTOMER_NOT_COPIED"
REFUSALS = (ERR_ORIGINAL_NOT_FOUND, ERR_ORIGINAL_CHANGED, ERR_LINE_NOT_FOUND, ERR_EXCEEDS)
STOCK_MODE = stock_sale.ITEM_MODE   # 库存行；其余（non_stock_item / direct_account）只记金额与总账
_CENT = Decimal("0.01")
_TOLERANCE = Decimal("0.01")


class Refused(Exception):
    """写前核原单不过：整单不写，``code`` 是 :data:`REFUSALS` 之一（或存货认不出）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class _Origin:
    seq: str
    stkcod: str
    loccod: str
    qty: Decimal     # 原单这一行的库存单位数量（XTRNQTY）
    value: Decimal   # 原单这一行的成本（XTRNVAL）
    unit_cost: Decimal
    name: str = ""    # 原单这一行的品名、单位码（服务行认行、照抄单位用）
    unit: str = ""


@dataclass(frozen=True)
class _Line:
    seq: int             # STCRD 行号（只数要写明细的行，按载荷顺序）
    item: Dict[str, Any]
    stkcod: str
    loccod: str
    units: stock_units.Units
    unit_cost: Decimal   # 每个库存单位的成本（原单那一行）
    cost: Decimal        # 本行回冲的成本
    gross: Decimal       # 本行含税额
    net: Decimal         # 本行税前额
    rdocnum: str
    accounts: Tuple[str, str]  # (存货科目, 销货成本科目)；成本为 0 时空
    number: int = 0      # 载荷里第几行（逐行回执按它排）
    service: bool = False  # 不动库存的行（服务、费用）：只挂原单那一行、记金额


def _q2(value) -> Decimal:
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _dec(value) -> Decimal:
    try:
        number = Decimal(str(value if value not in (None, "") else 0))
    except Exception:  # noqa: BLE001
        return Decimal(0)
    return number if number.is_finite() else Decimal(0)


def _text(rec, name: str) -> str:
    try:
        return str(rec[name] or "").strip()
    except (KeyError, dbf.FieldMissingError):
        return ""


def _fields(table) -> set:
    return {name.upper() for name in table.field_names}


@contextmanager
def _lookup(account_dir, name: str, tries=(), *, live: bool = True):
    """只读这张表要的行：``tries`` 是 ``[(字段, 值们), …]``，依次试 Express 的 CDX 索引（``cdx_lookup``，runner ``ROWS``），第一个能用的
    就只按行号读它找到的那几行（升序，同整表读的顺序）；都用不了（没有合适标签 / 没有 runner / 合成表）照旧整表读——整表读是标准答案，
    调用方的过滤条件一字不改，所以两种读法结论相同（照写第二轮读表提速，12-04）。``live``：跳过软删行。产出 ``(行, 表)``。"""
    table = _open(Path(account_dir), name, dbf.READ_ONLY)
    try:
        for field, values in tries:
            values = [str(v) for v in values if str(v or "").strip()]
            if not values or field.upper() not in _fields(table):
                continue
            found = cdx_lookup.find_many(account_dir, name, field, values, deleted=not live)
            if found is not None:
                yield cdx_lookup.records(table, sorted({n for numbers in found.values() for n in numbers}), live=live), table
                return
        yield (S.live_rows(table) if live else S.all_rows(table)), table
    finally:
        table.close()


def _filtered(table, row: Dict[str, Any]) -> Dict[str, Any]:
    """只写这张表有的列（老账套没有 CNTYP / SONUM / RDOCNUM / RETSTK / FLAG / BALANCE 时照旧写其余的）。"""
    fields = _fields(table)
    return {key: value for key, value in row.items() if key.upper() in fields}


def _fit(text: str, width: int) -> str:
    return pos_journal.fit(text, width).strip()


def rdocnum(against: str, seq) -> str:
    """原单号左对齐、原单行号右对齐到第 15 位，中间补空格：「HS0000039     1」「IV5801890    12」「RR2016055   100」。
    10-26 在测试机 S 盘副本（1039 本账套、STCRD 约 300 万行退货 / 引用行）读到的原生写法，各种单号长度、1–3 位行号都是这一个规律
    （单号 14 位时行号紧贴在后面）。实录 SR0000001 的「HS0000039     1」同一写法。"""
    seq = str(seq).strip()
    return f"{against}{seq.rjust(RDOCNUM_WIDTH - len(against))}"


# ── 写前只读：原单 ─────────────────────────────────────────────────────────────────────────────────────


def original(account_dir, against: str, against_total: Decimal, held: Optional[Dict[str, str]] = None) -> str:
    """ARTRN 里这张原单（现销 HS、没作废）→ 它的客户码；找不到 / 含税合计对不上抛 :class:`Refused`。给了 ``held`` 就把退货单头要照带的
    地区、销售员放进去（同一次读，不另读一遍）。"""
    with _lookup(account_dir, "ARTRN", [("DOCNUM", [against])]) as (found, table):
        names = _fields(table)
        rows = [r for r in found if _text(r, "DOCNUM") == against and _text(r, "RECTYP") == ORIGINAL_RECTYP
                and _text(r, "DOCSTAT") != "C"]
    if not rows:
        raise Refused(ERR_ORIGINAL_NOT_FOUND, f"cash sale {against} is not in Express (or it was cancelled)")
    found = _dec(rows[0]["NETAMT"])
    if abs(found - against_total) > _TOLERANCE:
        raise Refused(ERR_ORIGINAL_CHANGED, f"cash sale {against} totals {found} in Express, ERP has {against_total}")
    if held is not None:
        held.update({name: _text(rows[0], name) for name in ("AREACOD", "SLMCOD") if name in names})
    return _text(rows[0], "CUSCOD")


def carried(account_dir, held: Dict[str, str], cuscod: str) -> Dict[str, str]:
    """退货单头照原单带的地区与销售员（界面录的退货单 98% 与原单相同，12-23）。``held``：核原单时顺带读到的（:func:`original` 的 ``held``）；
    原单不在这本账套（跨年）或那两栏空着的照客户档。"""
    return {"AREACOD": held.get("AREACOD") or account_rules.party_area(account_dir, cuscod),
            "SLMCOD": held.get("SLMCOD") or account_rules.party_salesman(account_dir, cuscod)}


def existing(account_dir, entry, docdat) -> Optional[Tuple[str, str]]:
    """这张退货汇总以前写过的 SR → (单号, 客户码)；没写过 None（只读）。

    唯一引用：RECTYP 5、没作废、SONUM = 原单号、YOUREF = 载荷参考号（ERP 日汇总票号区间）、DOCDAT = 本次日期、NETAMT = 本次含税合计。
    换电脑重写（另一台的 ``task_journal`` 没记过）、回执丢失后 ERP 重发、重领任务都靠它不写第二张。表没有 SONUM 一栏（老账套，写 SR 时
    也写不进原单号）时认不出，照常写。

    不整表读（照写第二轮提速，12-04；Express 的 ARTRN 没有 SONUM 标签）：发号水位文件（``docno.collect_since``，``PEARNLY.DOCNO``）记着
    退货单（RECTYP 5）的「原单号 → 行号」与「参考号 YOUREF → 行号」，只记日期 ≥ ``since`` 的（从最早的一张记起，超过 2000 个从最早的日期
    整天丢、``since`` 后移，12-11：以前不分日期全记，大账套超上限从不写回，每张退货都整读 ARTRN），之后只读水位之后新增的行（第一次 /
    PACK 后按栏块读整表播种一次）；判重时按行号只读「原单号是这张」或「参考号是这次」的那几行，再用上面的条件逐项比——读的是行的现值，
    所以 Express 里改过单号、日期、金额照样按现值判；老行被改了原单号也认得（参考号那一路找得到；同一张日汇总按原单分张时几张 SR 参考号
    相同）。本次日期早于 ``since``：整表读（:func:`_existing_scan`，标准答案；超过 64 MB 的按块读）。只有手工改库式的改法会漏（见
    ``docno`` 文件头）。结论与整表读一致。"""
    from . import docno

    table = _open(Path(account_dir), "ARTRN", dbf.READ_ONLY)
    try:
        if "SONUM" not in _fields(table):
            return None
        keys, since = docno.collect_since(account_dir, "ARTRN", _SR_PART, _sr_rows, field="DOCNUM", opened=table)
        if not isinstance(docdat, _dt.date) or _ymd(docdat) < since:   # 文件不管这么早的日期：整表读（标准答案）
            log.info("退货判重：单据日期 %s 早于水位起点 %s，整表读 ARTRN", docdat, since)
            with S.purpose("early-date"):   # 登记用途：只在大账套补录被水位丢掉那段日期的退货时走到（ADR-029）
                return _first_written(S.live_rows(table), entry, docdat)
        wanted = {f"S{_SEP}{str(entry.refund_against or '').strip()}", f"Y{_SEP}{str(entry.ref_no or '').strip()}"}
        numbers = sorted({int(key.rsplit(_SEP, 1)[1]) for key in keys if key.rsplit(_SEP, 1)[0] in wanted})
        return _first_written(cdx_lookup.records(table, numbers, live=True), entry, docdat)
    finally:
        table.close()


_SR_PART = "refund-sr"   # 发号水位文件里这一项的用途名
_SEP = "\t"
_SR_FIELDS = ["RECTYP", "SONUM", "YOUREF", "DOCDAT"]


def _ymd(day) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def _day_number(value) -> int:
    """DOCDAT → 公历 ``YYYYMMDD`` 整数：按栏快读给的是原样 8 位文本，逐行读给的是 date；空 / 认不出记 0。"""
    if isinstance(value, _dt.date):
        return _ymd(value)
    text = str(value or "").strip()
    return int(text) if len(text) == 8 and text.isdigit() else 0


def _sr_keys(record):
    """逐行认值（与 :func:`_sr_rows` 逐字相同，单测比对用）：退货单（RECTYP 5）的行 → 「S\t原单号\t行号」「Y\t参考号\t行号」
    （行号 1 起；空的不记）；连软删行一起记，读的时候按未删行与现值过滤。"""
    return _sr_values(record, dbf.recno(record) + 1)


def _sr_values(record, number: int):
    if str(record["RECTYP"] or "").strip() != RECTYP:
        return ()
    out = []
    for tag, field in (("S", "SONUM"), ("Y", "YOUREF")):
        value = str(record[field] or "").strip()
        if value:
            out.append(f"{tag}{_SEP}{value}{_SEP}{number}")
    return tuple(out)


def _sr_rows(table, start: int):
    """``docno.collect_since`` 的读法：从第 ``start`` 行（0 起）读到表尾，按栏快读四栏（``S.field_rows``，4 MB 一块，连软删行，顺序与
    行号同整表逐行读）→ ``(键, 日期)``，键与 :func:`_sr_keys` 逐字相同。12-10 极端测试：逐行读大账套 ARTRN（27 万行、90 MB）隔网每行
    一次往返，第一张退货 4–6 分钟。"""
    for index, row in enumerate(S.field_rows(table, _SR_FIELDS, start=start), start):
        day = _day_number(row["DOCDAT"])
        for key in _sr_values(row, index + 1):
            yield key, day


def _sr_seed(table):
    """整表播种的键（连软删行）：同 :func:`_sr_rows` 从 0 起，只要键。"""
    for key, _day in _sr_rows(table, 0):
        yield key


def _first_written(rows, entry, docdat) -> Optional[Tuple[str, str]]:
    total, ref = Decimal(entry.total_amount), str(entry.ref_no or "").strip()
    for r in rows:
        if (_text(r, "RECTYP") == RECTYP and _text(r, "DOCSTAT") != "C" and _text(r, "SONUM") == entry.refund_against
                and _text(r, "YOUREF") == ref and r["DOCDAT"] == docdat
                and abs(_dec(r["NETAMT"]) - total) <= _TOLERANCE):
            return _text(r, "DOCNUM"), _text(r, "CUSCOD")
    return None


def _existing_scan(account_dir, entry, docdat) -> Optional[Tuple[str, str]]:
    """:func:`existing` 的整表读（标准答案，回归与单测里比对用）。"""
    table = _open(Path(account_dir), "ARTRN", dbf.READ_ONLY)
    try:
        if "SONUM" not in _fields(table):
            return None
        return _first_written(S.live_rows(table), entry, docdat)
    finally:
        table.close()


def _origins(account_dir, against: str) -> List[_Origin]:
    out = []
    with _lookup(account_dir, "STCRD", [("DOCNUM", [against])]) as (rows, _table):
        for r in rows:
            if _text(r, "DOCNUM") != against:
                continue
            qty, value = _dec(r["XTRNQTY"]), _dec(r["XTRNVAL"])
            out.append(_Origin(_text(r, "SEQNUM"), _text(r, "STKCOD"), _text(r, "LOCCOD"), qty, value,
                               value / qty if qty else _dec(r["XUNITPR"]), _text(r, "STKDES"), _text(r, "TQUCOD")))
    return sorted(out, key=lambda row: (int(row.seq) if row.seq.isdigit() else 0, row.seq))


def _returned(account_dir, against: str, origins: List[_Origin]) -> Dict[str, Decimal]:
    """以前的退货单已经退了原单各行多少（库存单位）。按原单真有的每一行拼出原生 RDOCNUM（:func:`rdocnum`）全等比较、物料码也要一样，
    不按单号前缀认：单号长短不一时前缀会把别的单的行认成这张的（13 位单号第 51 行与 14 位单号第 1 行拼出来一样，验收 10-26）。
    表没有 RDOCNUM 一栏时当没退过。"""
    # Express 拼 RDOCNUM 是「原单号 C(12) + 原单 SEQNUM 原样」：原生 / 新写的明细行号右对齐，存量 CC 单是左对齐，两种都认
    # （验收 10-26：Express 里对着 CC 日汇总手工录的退货是「HS690705-0011␣␣」）
    wanted = {rdocnum(against, row.seq): row for row in origins if row.seq}
    wanted.update({f"{against:<12}{row.seq:<3}".rstrip(): row for row in origins if row.seq})
    # 按索引只读可能挂这张原单的行：RDOCNUM 有标签按它，否则按原单各行的存货码（过滤条件要求存货码相同，结论不变），都没有整表读
    tries = [("RDOCNUM", list(wanted)), ("STKCOD", sorted({row.stkcod for row in origins if row.stkcod}))]
    with _lookup(account_dir, "STCRD", tries) as (rows, table):
        if "RDOCNUM" not in _fields(table):
            return {}
        out: Dict[str, Decimal] = {}
        for r in rows:
            if _text(r, "POSOPR") != POSOPR:
                continue
            row = wanted.get(str(r["RDOCNUM"] or "").rstrip())
            if row is not None and _text(r, "STKCOD") == row.stkcod:
                out[row.seq] = out.get(row.seq, Decimal(0)) + _dec(r["XTRNQTY"])
        return out


_gross = dbf_fields.line_grosses  # 各行含税额（同 HS / HP 的价含税明细，见 dbf_fields）


def _digits(account_dir) -> int:
    """单价留几位小数；读不到就不写这张（一个字节没动）。"""
    try:
        return price_digits.places(account_dir)
    except price_digits.Unknown as exc:
        raise Refused(ERR_WRITE, str(exc)) from exc


def _service_rows(account_dir, origins: List[_Origin]) -> List[_Origin]:
    """原单里不动库存的行（主档不是库存品，或没有这个码的直接科目行）。一张退货只算一次，几百行的日汇总按商品码去重、一次读齐。"""
    stock = set()
    table = _open(Path(account_dir), "STMAS", dbf.READ_ONLY)
    try:
        for r in stock_location.rows_where(account_dir, table, "STMAS", "STKCOD", {row.stkcod for row in origins}):
            if _text(r, "STKTYP") == "0":
                stock.add(_text(r, "STKCOD"))
    finally:
        table.close()
    return [row for row in origins if row.stkcod not in stock]


def _service_origin(account_dir, item, services: List[_Origin], used: Dict[str, Decimal]) -> Optional[_Origin]:
    """服务行对到原单的哪一行：在原单不动库存的行（:func:`_service_rows`）里依次按商品码、品名、科目码（直接记科目的行商品码就是科目码），先挑还够退的。
    对不上回 None：这一行照旧只记金额与总账（原单是没有明细的旧日汇总时就是这样），不拦退货。"""
    name = stock_lookup.match_key(account_dir, str(item.get("name") or ""))
    keys = ((lambda row: row.stkcod, str(item.get("code") or "").strip()),
            (lambda row: stock_lookup.match_key(account_dir, row.name), name),
            (lambda row: row.stkcod, str(item.get("account") or "").strip()))
    qty = _dec(item.get("qty")) or Decimal(1)
    for read, wanted in keys:
        found = [row for row in services if wanted and read(row) == wanted]
        if found:
            return next((row for row in found if row.qty - used.get(row.seq, Decimal(0)) >= qty), found[0])
    return None


def plan(account_dir, entry, items: List[Dict[str, Any]], locations) -> List[_Line]:
    """每一行退货挂原单哪一行、成本多少（只读）。库存行认不出 / 不够退抛 :class:`Refused`。"""
    against = entry.refund_against
    origins = _origins(account_dir, against)
    used = _returned(account_dir, against, origins)
    main = account_rules.main_location(account_dir)
    digits = _digits(account_dir)
    grosses = _gross(items, Decimal(entry.total_amount))
    lines: List[_Line] = []
    services: Optional[List[_Origin]] = None  # 有服务行才去读
    for index, item in enumerate(items):
        if str(item.get("item_mode") or "") != STOCK_MODE:
            # 不动库存的行：照原生也写一行明细、挂原单那一行（SR0000006 与语料 61 行）；分录在载荷里，不回仓、没有成本
            services = _service_rows(account_dir, origins) if services is None else services
            pick = _service_origin(account_dir, item, services, used)
            if pick is None:
                log.info("refund of %s: line %d is not on the original, only its amount is recorded", against, index + 1)
                continue
            qty = _dec(item.get("qty")) or Decimal(1)
            used[pick.seq] = used.get(pick.seq, Decimal(0)) + qty
            lines.append(_Line(len(lines) + 1, item, pick.stkcod, pick.loccod, stock_units.Units(pick.unit, Decimal(1), qty, qty),
                               Decimal(0), Decimal(0), grosses[index], _dec(item.get("amount")), rdocnum(against, pick.seq), ("", ""),
                               index + 1, service=True))
            continue
        code = str(item.get("code") or "").strip()
        loccod = stock_location.location_at(locations, index) or str(item.get("loccod") or "").strip() or main
        try:
            master = stock_sale.find_stock_item(account_dir, str(item.get("name") or ""), code)
        except stock_sale.StockItemNotFound as exc:
            raise Refused(ERR_STOCK_ITEM, f"line {index + 1}: {exc}") from exc
        if not master:
            raise Refused(ERR_STOCK_ITEM, f"line {index + 1}: {code!r} is not a stock item in Express")
        candidates = [row for row in origins if row.stkcod == code and row.loccod == loccod]
        if not candidates:
            raise Refused(ERR_LINE_NOT_FOUND, f"line {index + 1}: {code} at {loccod} is not on cash sale {against}")
        units = stock_units.resolve(account_dir, code, str(item.get("unit") or ""), _dec(item.get("qty")),
                                    item.get("factor"), printed=True)
        pick = next((row for row in candidates if row.qty - used.get(row.seq, Decimal(0)) >= units.base_qty), None)
        if pick is None:
            left = sum((row.qty - used.get(row.seq, Decimal(0)) for row in candidates), Decimal(0))
            raise Refused(ERR_EXCEEDS, f"line {index + 1}: returning {units.base_qty} of {code} but only {left} "
                                       f"left to return on cash sale {against}")
        used[pick.seq] = used.get(pick.seq, Decimal(0)) + units.base_qty
        unit_cost = price_digits.rounded(pick.unit_cost, digits)  # 先舍再乘（原生退货行的货值都是成本价 × 数量）
        cost = _q2(units.base_qty * unit_cost)
        # 成本是 0 的行也先取科目：退回来把负结存补上时差额可以不是 0（``_write_all``），那两行分录要有科目可记（12-27 审查：
        # 以前成本 0 就不取，差额记到了空科目号上）。成本 0 而科目组没配科目的照旧放行——真有差额时在记分录那一步拦
        accounts = ("", "")
        try:
            accounts = stock_sale.stock_accounts(account_dir, master.get("acccod") or "")
        except stock_sale.StockItemNotFound as exc:
            if cost:
                raise Refused(ERR_STOCK_ITEM, f"line {index + 1}: {exc}") from exc
        lines.append(_Line(len(lines) + 1, item, code, loccod, units, unit_cost, cost, grosses[index],
                           _dec(item.get("amount")), rdocnum(against, pick.seq), accounts, index + 1))
    return lines


# 复制客户档时照新建客户档的规则重设（`master_create.ensure_customer`），不沿用原年度的旧值：余额从 0 起，建档 / 修改日记这一天、其余
# 日期类字段一律空着，操作员记 CC 桌面版，状态 A
_COPY_ZERO = ("BALANCE",)
_COPY_TODAY = ("CREDAT", "CHGDAT")
_COPY_USER = ("USERID", "CREBY")


def customer_from(book, cuscod: str, account_dir=None, *, today=None, userid: str = S.PEARNLY_USERID) -> Dict[str, Any]:
    """跨年退货：从原年度账套（``book``，ERP 给的原 HS 所在位置）只读取出这个客户档。原年度账套必须是同一家公司（ISINFO 公司名同
    ``account_dir`` 的，复核 10-26：不信任载荷给的位置）；余额清零、日期与操作员照新写的规矩填。取不到抛 :class:`Refused`
    （``REFUND_CUSTOMER_NOT_COPIED``，转人工）。"""
    path = Path(str(book or ""))
    if not str(book or "").strip() or not (path / "ARMAS.DBF").is_file():
        raise Refused(ERR_CUSTOMER_NOT_COPIED, f"customer {cuscod!r} is not in this account set and the original year {book!r} cannot be read")
    if account_dir is not None:
        try:
            company = read_company(account_dir)
        except Exception:  # noqa: BLE001 - 读不到当前账套的公司名：不复制
            company = ""
        same, why = account_company_matches(path, company) if company else (False, "no company name in this account set")
        if not same:
            raise Refused(ERR_CUSTOMER_NOT_COPIED, f"the original year {book!r} is not the same company: {why}")
        # 还得是更早的年度：那本账套的会计期间起始早于这本（复核 10-26）
        before, this = fiscal_period.load(path), fiscal_period.load(account_dir)
        if not before or not this or not before.periods[0].beg < this.periods[0].beg:
            raise Refused(ERR_CUSTOMER_NOT_COPIED, f"the original year {book!r} is not an earlier year of this account set")
    with _lookup(path, "ARMAS", [("CUSCOD", [cuscod])]) as (rows, table):
        for rec in rows:
            if str(rec["CUSCOD"] or "").strip() == cuscod:
                row = {name: rec[name] for name in table.field_names}
                for name, value in list(row.items()):
                    upper = name.upper()
                    if upper in _COPY_ZERO:
                        row[name] = 0.0
                    elif upper in _COPY_TODAY:
                        row[name] = today
                    elif upper in _COPY_USER:
                        row[name] = userid
                    elif upper == "STATUS":
                        row[name] = "A"
                    elif isinstance(value, (_dt.date, _dt.datetime)):
                        row[name] = None   # 最近开票 / 收款等日期：新建档时空着
                return row
    raise Refused(ERR_CUSTOMER_NOT_COPIED, f"customer {cuscod!r} is in neither this account set nor the original year {book!r}")


AVERAGE_LINK = "AVGPR"  # 原单不在本账套（跨年）时明细的 RDOCNUM：Express 原生按平均成本回冲（S 盘 1,019 行，全部回仓、全部有成本）


def plan_cross_year(account_dir, entry, items: List[Dict[str, Any]], locations) -> List[_Line]:
    """原单在上一年度的账套（这本里没有）：照 Express 原生（B3b 实录点 ②）每行挂「AVGPR」、货回仓、按这件品此刻的平均成本回冲
    （没货按标准成本，再没有记 0），MLOTNUM 挂本账套现有的最新一批（STMAS.MLOTNUM）；不核原单、不核已退数量。"""
    main = account_rules.main_location(account_dir)
    digits = _digits(account_dir)
    grosses = _gross(items, Decimal(entry.total_amount))
    lines: List[_Line] = []
    for index, item in enumerate(items):
        if str(item.get("item_mode") or "") != STOCK_MODE:
            continue
        code = str(item.get("code") or "").strip()
        loccod = stock_location.location_at(locations, index) or str(item.get("loccod") or "").strip() or main
        try:
            master = stock_sale.find_stock_item(account_dir, str(item.get("name") or ""), code)
        except stock_sale.StockItemNotFound as exc:
            raise Refused(ERR_STOCK_ITEM, f"line {index + 1}: {exc}") from exc
        if not master:
            raise Refused(ERR_STOCK_ITEM, f"line {index + 1}: {code!r} is not a stock item in Express")
        units = stock_units.resolve(account_dir, code, str(item.get("unit") or ""), _dec(item.get("qty")),
                                    item.get("factor"), printed=True)
        bal, val = _dec(master["totbal"]), _dec(master["totval"])  # 总结存的均价（= Express 的 UNITPR）
        unit_cost = price_digits.rounded(val / bal if bal > 0 else _dec(stock_sale.standard_cost(account_dir, code)), digits)
        cost = _q2(units.base_qty * unit_cost)
        # 成本是 0 的行也先取科目：退回来把负结存补上时差额可以不是 0（``_write_all``），那两行分录要有科目可记（12-27 审查：
        # 以前成本 0 就不取，差额记到了空科目号上）。成本 0 而科目组没配科目的照旧放行——真有差额时在记分录那一步拦
        accounts = ("", "")
        try:
            accounts = stock_sale.stock_accounts(account_dir, master.get("acccod") or "")
        except stock_sale.StockItemNotFound as exc:
            if cost:
                raise Refused(ERR_STOCK_ITEM, f"line {index + 1}: {exc}") from exc
        lines.append(_Line(len(lines) + 1, item, code, loccod, units, unit_cost, cost, grosses[index],
                           _dec(item.get("amount")), AVERAGE_LINK, accounts, index + 1))
    return lines


# ── 写 ──────────────────────────────────────────────────────────────────────────────────────────────


@S.entry("write_refund", write=True)   # 写单入口（ADR-029）：整张单同一份大表只读一次，写盘时清空
def write_refund(payload: Dict[str, Any], account_dir, entry, *, userid: str = S.PEARNLY_USERID, depcod: str = "",
                 make_backup: bool = True, index_batch=None) -> DbfWriteResult:
    """把一张收银退货单直写进账套 DBF（``write_sale`` 已核过载荷、写盘目录、账套名与公司）。

    记录式写入（``shared_write``，照写全路径 12-03）：这张单要动的行先记进一个记录器（不落盘），检查之后一次交 runner ``APPLY``——
    探占用只拦独占（Express 开着单据窗口照写）、共享加锁追加 / 改行、索引随写随更；读回不符按撤销日志撤回，绝不留半张。
    ``make_backup`` / ``index_batch`` 不再用（不整表备份、不重建索引），留着与 ``write_sale`` 同一个调用口。"""
    from .dbf_sales import _field_overflow, arbal_ops  # 同销项共用（避免循环导入）

    clock = StepClock("refund")
    account_dir = Path(account_dir)
    docdate_be = str(payload["docdate_be"])
    docdat = S.be_yymmdd_to_greg(docdate_be)
    # 写过了（换电脑 / 回执丢失后重发 / 重领任务）：回那张的单号，一行不写。放在核原单之前：已写的那张已经算进「已退数量」，
    # 再核一遍会误报退超
    done = existing(account_dir, entry, docdat)
    if done is not None:
        log.info("refund %s already written as %s, not written again", entry.ref_no, done[0])
        return DbfWriteResult(True, docnum=done[0], skipped=True, party_code=done[1])
    overflow = _field_overflow(entry)
    if overflow:
        return DbfWriteResult(False, error_code=ERR_FIELD_WIDTH, error=overflow)
    remarks_error = dbf_remarks.problem(entry.items)
    if remarks_error:
        return DbfWriteResult(False, error_code=remarks_error[0], error=remarks_error[1])
    journal, journal_error, journal_reason = pos_journal.check(account_dir, entry.pos_transfers)
    if journal_error:
        return DbfWriteResult(False, error_code=journal_error, error=journal_reason)
    try:
        locations = stock_location.plan(account_dir, payload)
    except stock_location.LocationError as exc:
        return DbfWriteResult(False, error_code=ERR_LOCATION, error=str(exc))
    if payload.get("respect_period_lock") and fiscal_period.locked(account_dir, docdat):
        return DbfWriteResult(False, error_code=fiscal_period.ERR_PERIOD_LOCKED,
                              error=f"accounting period of {docdat} is locked in Express")
    try:
        copied = None
        held: Dict[str, str] = {}
        if entry.refund_cross_year:
            # 原单在上一年度的账套：照原生挂原单号与原单合计（ERP 记的），对方用载荷给的（现金客户），明细挂「AVGPR」
            cuscod = entry.customer_code
            if not master_create._code_exists(account_dir, "ARMAS", "CUSCOD", cuscod):
                copied = customer_from(entry.refund_against_book, cuscod, account_dir, today=docdat, userid=userid)
            lines = plan_cross_year(account_dir, entry, list(entry.items), locations)
        else:
            cuscod = original(account_dir, entry.refund_against, Decimal(entry.refund_against_total), held)
            lines = plan(account_dir, entry, list(entry.items), locations)
    except Refused as exc:
        return DbfWriteResult(False, error_code=exc.code, error=str(exc))
    clock.lap("checks")
    docnum = ""
    rec = W.Recorder(account_dir)
    try:
        # 记录中（``W.recording``）：读对方档 / 主档的函数（例：``party_orgnum`` 取分店号）连本单待追加的行一起认——跨年复制过来的
        # 客户档还没落盘，旧写法是先写进去再读
        with W.recording(rec):
            journal_since = pos_journal.sizes(account_dir) if journal else {}
            moves = [] if locations is not None else None
            costing: Dict[str, Any] = {}
            created = copied is not None
            if created:
                # 新年度账套还没有这个客户档：照 Express 年度结转，从原年度账套复制过来再写（主会话 10-26；余额从 0 起，退货单再冲减——
                # ``move_party_balance`` 带 rec 时并进这条待追加的行）
                rec.append("ARMAS", _encodable(account_dir, "ARMAS", copied), native=False)
            vatprd = S.be_yymmdd_to_greg(payload.get("vat_period_be") or docdate_be)
            docnum, gl_rows, cash_acc, line_modes, posted = _write_all(rec, account_dir, entry, cuscod, lines, docdate_be, docdat,
                                                               vatprd, userid=userid, depcod=depcod, moves=moves, costing=costing, held=held)
            arbal, notes = arbal_ops(account_dir, cuscod, docdat, PREFIX, Decimal(entry.total_amount))
            rec.extend(arbal)
            master_create.move_party_balance(account_dir, "ARMAS", cuscod, -Decimal(entry.total_amount),
                                             rec=rec)  # 退现金也减客户余额（实录 SR0000001）
            posted.extend(settle_costs(costing, moves))  # 这件存货后面已有的旧出库跟着重算（补录以前日期）
            stloc_expected, notes = record_locations(account_dir, moves, notes, rec=rec)
            chain_expected = record_chains(account_dir, costing, rec=rec)
            remarks = dbf_remarks.write(account_dir, docnum, ((line.seq, line.item) for line in lines),
                                        rec=rec)  # 退货单的行号只数写了明细的行
            vouchers = []
            if journal:
                voucher_dep = account_rules.department(depcod, account_rules.book(account_dir, journal).get("DEPCOD", ""))
                vouchers = pos_journal.write(
                    account_dir, journal, docnum=docnum, docdat=docdat, docdate_be=docdate_be, cash_acc=cash_acc,
                    transfers=entry.pos_transfers, userid=userid, depcod=voucher_dep,
                    departmental=_department_accounts(account_dir) if voucher_dep else frozenset(), reverse=True, rec=rec,
                    lines_out=posted)
                notes = {**(notes or {}), "pos_vouchers": [item["voucher"] for item in vouchers]}
            # 科目余额对应格标待重算（照 Express 原生，11-12）：退货凭证与退款转账凭证的分录一次交给 glbal_mark（同一记录器里分两次标
            # 会互相看不见，W2 12-04）
            rec.extend(glbal_mark.ops(account_dir, posted))
            price_digits.check_quantities(account_dir, rec)
    except Exception as exc:  # 记的时候出错（还没交 runner）：一个字节没写
        clock.log(docnum, "not_written")
        log.exception("refund plan failed, nothing written")
        return DbfWriteResult(False, error_code=_error_code(exc), error=str(exc),
                              evidence=exc.evidence if isinstance(exc, _WriteError) else None)
    clock.lap("plan")
    parties = master_create.created_parties(rec) if created else []

    def readback(applied) -> None:
        clock.lap("write")
        if parties:  # 复制过来的客户档：码在、税号对得上、码索引里恰好一条（同一刻 Express 也建了这个码 → 撤回、稍后再写）
            problem = master_create.verify_created(account_dir, parties)
            if problem:
                raise _WriteError(f"refund {docnum}: {problem}", ERR_VERIFY)
        _verify(account_dir, docnum, entry, len(lines), gl_rows, _appended(applied))
        verify_locations(account_dir, stloc_expected)
        verify_chains(account_dir, chain_expected)
        check_remarks(account_dir, docnum, remarks)
        if vouchers:
            pos_journal.verify(account_dir, vouchers, cash_acc, journal_since, reverse=True)
        clock.lap("verify")
        _verify_index(account_dir, cdx_reindex.TAG_AR_DOCNUM, docnum, shared=True)
        clock.lap("index_check")

    try:
        applied = W.commit(rec, verify=readback)
    except (W.Busy, W.Conflict, master_create.CodeTakenMeanwhile) as exc:
        # 被独占 / 写的同时别人刚改了号、结存、余额 / 同一刻建了同码客户：已撤回（或一字节没动），稍后再写；同码是在读回里发现的，
        # 撤销日志没撤干净时不能当「等账套」重试（重试会把半张认成已写），转人工
        if not getattr(exc, "undone", True):
            clock.log(docnum, "undo_incomplete")
            log.error("refund readback found %s and the undo did not finish", exc)
            return DbfWriteResult(False, error_code=ERR_UNDO_INCOMPLETE, error=str(exc))
        clock.log(docnum, "waiting_lock")
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK, error=f"refund {docnum}: {exc}, nothing kept")
    except W.RunnerMissing as exc:
        return DbfWriteResult(False, error_code=ERR_REINDEX_UNAVAILABLE, error=str(exc))
    except W.ApplyError as exc:
        clock.log(docnum, "rolled_back" if exc.undone else "undo_incomplete")
        log.error("refund write failed (%s): %s", "undone" if exc.undone else "UNDO INCOMPLETE", exc)
        return DbfWriteResult(False, error_code=ERR_WRITE if exc.undone else ERR_UNDO_INCOMPLETE, error=str(exc))
    except Exception as exc:  # 读回不符 / 索引查不到：commit 已按撤销日志撤回（``exc.undone`` 说明撤干净没有）
        undone = getattr(exc, "undone", True)
        clock.lap("failed_step")
        clock.log(docnum, "rolled_back" if undone else "undo_incomplete")
        log.exception("refund readback failed, %s", "undone" if undone else "UNDO INCOMPLETE")
        return DbfWriteResult(False, error_code=_error_code(exc) if undone else ERR_UNDO_INCOMPLETE, error=str(exc),
                              evidence=exc.evidence if isinstance(exc, _WriteError) else None)
    # 写入时段内 Express 同时新存的凭证借贷不平（``express_unbalanced``）：commit 写后核对的结果，随回执带回
    notes = {**(notes or {}), **applied.notes} if applied.notes else notes
    clock.log(docnum, "ok")
    return DbfWriteResult(True, docnum=docnum, party_code=cuscod, line_modes=line_modes, notes=notes, created_party=created)


_ENCODABLE = set("CNFBYIDL")  # runner 清单能写的栏位类型（``shared_write.plan_text``）


def _encodable(account_dir, name: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """整行复制（跨年客户档）只留这本账套这张表有、runner 能写的栏：备注 / 通用类栏（M / G / P）跳过并记日志，不让整单写不进去。
    值为空（``None``，原档那一栏是全空白）的栏也不传：追加的新行本来就是全空白，旧写法（dbf 库写 None）同样留空白；传给 runner 的
    空数字栏会被写成 0（测试机2 真 runner 回归 12-04：ARMAS.TAXRAT 原档空白、新写法写成「0.00」）。"""
    table = _readonly(account_dir, name)
    try:
        kinds = {field.upper(): chr(table.field_info(field)[0]) for field in table.field_names}
    finally:
        table.close()
    dropped = [key for key in row if key.upper() in kinds and kinds[key.upper()] not in _ENCODABLE]
    if dropped:
        log.warning("copying %s row: fields %s are not copied (memo / general)", name, dropped)
    return {key: value for key, value in row.items() if kinds.get(key.upper()) in _ENCODABLE and value is not None}


def _appended(applied) -> Dict[str, List[int]]:
    """``APPLY`` 回报的追加行号按表分组（1 起）：读回只读这几行。"""
    out: Dict[str, List[int]] = {}
    for table, number in applied.appended:
        out.setdefault(table.upper(), []).append(number)
    return out


def _readonly(account_dir, name: str):
    return _open(Path(account_dir), name, dbf.READ_ONLY)


def _write_all(rec, account_dir, entry, cuscod: str, lines: List[_Line], docdate_be: str, docdat, vatprd, *, userid: str,
               depcod: str, moves, costing=None, held=None) -> Tuple[str, List[Tuple[str, str, str, Decimal]], str, List[Dict], List[Dict]]:
    """单头、明细、主档结存、销项税、凭证、计数器记进 ``rec``（不落盘）→ (单号, 写下的分录 [(SEQIT, 科目, 借贷, 金额)], 现金科目,
    逐行回执, GLJNLIT 分录行（调用方连同退款转账凭证的一起交 ``glbal_mark.ops``）)。各表的追加顺序、值与以前直写的一样（新旧逐字节可比）。"""
    base, vat, total = Decimal(entry.base_amount), Decimal(entry.vat_amount), Decimal(entry.total_amount)
    has_vat = vat > 0 or bool(entry.vat_fields)  # 整张免税的退货单也写销项税记录（AMT01 0、AMTRAT0 全额，同原生 SR002100392）
    book = account_rules.book(account_dir, PREFIX)
    jnltyp = book.get("JNLTYP") or S.JNLTYP_SALES
    depcod = account_rules.department(depcod, book.get("DEPCOD", ""))
    name = entry.customer_name or cuscod
    orgnum = master_create.party_orgnum(account_dir, "ARMAS", "CUSCOD", cuscod)
    # 税表的称谓 / 名称 / 税号、凭证摘要里的客户名：取这一档主档当下的值（12-15 用户定，``master_create.party_face``，同销项）
    face = master_create.party_face(account_dir, "ARMAS", "CUSCOD", cuscod, printed_tax=entry.customer_tax_id, rec=rec)
    if face is not None:
        name = face.display()
    vat_prename, vat_name, vat_tax = ((face.prename, face.name, face.tax_id) if face is not None
                                      else (entry.customer_prename, name, entry.customer_tax_id))
    flgvat, amount, aftdisc, total_, netval, netamt = amount_fields(True, has_vat, base, vat, total)
    held = carried(account_dir, held or {}, cuscod)

    head = _readonly(account_dir, "ARTRN")
    try:
        # 发号水位（``PEARNLY.DOCNO``，方案 F）：只读上次取号之后新增的行，连软删行；同号读回再核（:func:`_verify`）
        docnum = _next_docnum(head, PREFIX, docdate_be, account_dir=account_dir, name="ARTRN")
        fields = _fields(head)
    finally:
        head.close()
    rec.append("ARTRN", {key: value for key, value in {
        "RECTYP": RECTYP, "DOCNUM": docnum, "DOCDAT": docdat, "YOUREF": entry.ref_no, "FLGVAT": flgvat,
        "CUSCOD": cuscod, "VATRAT": float(entry.vat_rate), "AMOUNT": amount, "AFTDISC": aftdisc, "TOTAL": total_,
        "NETVAL": netval, "VATAMT": _f(vat), "NETAMT": netamt, "RCVAMT": netamt, "REMAMT": 0.0, "CSHRCV": 0.0,
        "IVCAMT": _f(entry.refund_against_total), "DOCSTAT": "N", "USERID": userid,
        "CNTYP": CNTYP_CASH, "SONUM": entry.refund_against, "CHGDAT": _dt.date.today(),
        **{name: value for name, value in held.items() if value},
        # 免税部分（载荷 `vat_fields` 的 AMTRAT0）：单头同销项税记录也记一份（Express 原生，实录第 10 条）
        **({"AMTRAT0": _f(Decimal(entry.vat_fields["AMTRAT0"]))} if "AMTRAT0" in entry.vat_fields else {}),
        **audit_fields(docdat, depcod, has_vat, orgnum, settled=True), **({"NXTSEQ": str(len(lines))} if lines else {}),  # 一行明细都没有：同 HS 表头模式
    }.items() if key.upper() in fields})

    line_modes: List[Dict] = []
    cogs: Dict[Tuple[str, str], Decimal] = {}
    # 退回的货照原生成为新的一批：明细记写前链与当前批的指针，与进货、调增同一套（``stock_costing``；原生 SR0000001 / SR002400076）
    stock = stock_costing.Book(account_dir, docnum, docdat, master_fields={"LASUPD": docdat}, rec=rec)  # 主档最后变动日推到退货日（原生 SR0000006）
    if costing is not None:
        costing["book"] = stock
    main = account_rules.main_location(account_dir)
    detail = _readonly(account_dir, "STCRD")
    try:
        detail_fields = _fields(detail)
    finally:
        detail.close()
    for line in lines:
        item, units = line.item, line.units
        if line.service:
            row = account_rules.localize_stcrd(account_dir, {
                "STKCOD": line.stkcod, "DOCNUM": docnum, "SEQNUM": S.seqnum_text(line.seq), "DOCDAT": docdat, "REFNUM": "",
                "DEPCOD": depcod, "POSOPR": POSOPR, "PEOPLE": cuscod, "TRNQTY": float(units.qty),
                "UNITPR": float(price_digits.per_unit(line.gross, units.qty, stock.digits)), "DISCAMT": 0.0,
                "TRNVAL": float(line.gross), "NETVAL": float(line.net), "XUNITPR": 0.0, "XTRNVAL": 0.0, "XSALVAL": float(line.net),
                "STKDES": str(item.get("name") or "")[:50], "RDOCNUM": line.rdocnum, "RETSTK": "", "FLAG": "",  # 不回仓：两个标记原生都空
                **({"SLMCOD": held["SLMCOD"]} if held["SLMCOD"] else {}),
                **({"VATCOD": EXEMPT_VATCOD} if item.get("vat_exempt") else {}),
            }, units.unit, line.loccod or main)
            stock_units.stamp(row, units)
            rec.append("STCRD", {key: value for key, value in row.items() if key.upper() in detail_fields})
            continue
        place = (line.stkcod, line.loccod or main)
        stock.extend([place])
        out = stock.add(line.stkcod, place, units.base_qty, line.cost, posopr=POSOPR, seq=line.seq, unit_cost=line.unit_cost)
        unitpr = price_digits.per_unit(line.gross, units.qty, stock.digits)
        row = account_rules.localize_stcrd(account_dir, {
            "STKCOD": line.stkcod, "DOCNUM": docnum, "SEQNUM": S.seqnum_text(line.seq), "DOCDAT": docdat, "REFNUM": "",
            "DEPCOD": depcod, "POSOPR": POSOPR, "PEOPLE": cuscod, "TRNQTY": float(units.qty),
            "UNITPR": float(unitpr), "DISCAMT": 0.0, "TRNVAL": float(line.gross), "NETVAL": float(line.net),
            "XUNITPR": float(price_digits.rounded(line.unit_cost, stock.digits)), "XTRNVAL": float(line.cost), "XSALVAL": float(line.net),
            "STKDES": str(item.get("name") or "")[:50],
            **{name: value for name, value in out.fields.items() if name != "XUNITPR"},
            "RDOCNUM": line.rdocnum, "RETSTK": RETSTK, "FLAG": FLAG_AT_COST if line.rdocnum == AVERAGE_LINK else FLAG,
            **({"SLMCOD": held["SLMCOD"]} if held["SLMCOD"] else {}),  # 明细行的销售员同单头（原生 1,897 张全是）
            **({"VATCOD": EXEMPT_VATCOD} if item.get("vat_exempt") else {}),  # 免税行（含税额就是税前额，`_gross`）
        }, units.unit, line.loccod)
        stock_units.stamp(row, units)
        rec.append("STCRD", {key: value for key, value in row.items() if key.upper() in detail_fields})
        if moves is not None:
            moves.append(stock_location.move(row, stock_location.KIND_RETURN))
        # 平均成本、这张退货把负结存补回来：差额（``out.change``，带符号）并进成本两行，不另加行（12-26 真机 B48 的 SR0000001：
        # 退回 500、VALCHG -187.50，借存货 312.50 / 贷销货成本 312.50）
        if line.cost + out.change:
            if not all(line.accounts):   # 有成本或差额要记、这件货的科目组却没配存货 / 销货成本科目：不写（一个字节没动）
                raise _WriteError(f"line {line.number}: {line.stkcod} has a cost of {line.cost + out.change} to post but its "
                                  f"stock group has no stock and cost accounts", ERR_STOCK_ITEM)
            cogs[line.accounts] = cogs.get(line.accounts, Decimal(0)) + line.cost + out.change
        line_modes.append(dbf_detail.line_mode(line.number, str(item.get("name") or ""), line.stkcod,
                                               mode=stock_sale.ITEM_MODE))
    for index, item in enumerate(entry.items):
        mode = str(item.get("item_mode") or "")
        if mode != STOCK_MODE:
            line_modes.append(dbf_detail.line_mode(index + 1, str(item.get("name") or ""),
                                                   str(item.get("account") or item.get("code") or ""), mode=mode))
    line_modes.sort(key=lambda row: row["seq"])

    if has_vat:
        tax = _readonly(account_dir, "ISVAT")
        try:
            columns = _fields(tax)
        finally:
            tax.close()
        given = {key: _f(value) for key, value in entry.vat_fields.items() if key in columns}
        rec.append("ISVAT", {key: value for key, value in {
            "VATREC": S.ISVAT_VATREC_OUTPUT, "RECTYP": RECTYP, "VATPRD": vatprd, "VATDAT": docdat, "DOCDAT": docdat, "DOCNUM": docnum,
            "REFNUM": docnum, "DESCRP": _fit(vat_name, 60), "AMT01": _f(base), "VAT01": _f(vat), "DOCSTAT": "N",
            "TAXID": vat_tax, "PRENAM": vat_prename[:15], "ORGNUM": int(orgnum or 0), "SELF_ADDED": "N", "HAD_MODIFY": "N",
            "DEPCOD": depcod,  # 部门同单头（12-15 补进货、销货时漏了退货）
            **given}.items() if key.upper() in columns}, native=False)

    cash_acc = _cash_account(account_dir, entry)
    gl_rows: List[Tuple[str, str, str, Decimal]] = []
    for ln in entry.lines:
        role = str(ln.get("role") or "")
        acc = cash_acc if role == "cash" else str(ln["acc"]).strip()
        side = S.TRNTYP_CREDIT if role == "cash" else S.TRNTYP_DEBIT
        gl_rows.append((SEQIT[role], acc, side, _q2(ln["amount"])))
    for (inventory_acc, cogs_acc), value in cogs.items():
        if not _q2(value):
            continue
        back = value < 0   # 差额比退回的成本还大（12-27 真机 B48b 的 SR0000001：退回 125、差额 -187.50）：两行换边，金额记正数
        gl_rows.append((SEQIT_INVENTORY, inventory_acc, S.TRNTYP_CREDIT if back else S.TRNTYP_DEBIT, _q2(abs(value))))
        gl_rows.append((SEQIT_COGS, cogs_acc, S.TRNTYP_DEBIT if back else S.TRNTYP_CREDIT, _q2(abs(value))))
    descrp = _fit(f"{DESCRIPTION} {name}", 50)
    journal = _readonly(account_dir, "GLJNL")
    try:
        rec.append("GLJNL", S.journal_stamp(journal, _filtered(journal, {
            "JNLTYP": jnltyp, "VOUDAT": docdat, "VOUCHER": docnum, "DESCRP": descrp, "TRNSTAT": "P", "DOCSTAT": "N",
            "CREBY": S.PEARNLY_USERID}), userid=userid), native=False)  # 稽核栏照原生（``dbf_schema.journal_stamp``）
    finally:
        journal.close()
    departmental = _department_accounts(account_dir) if depcod else frozenset()
    written = [_gl_line(docnum, seqit, docdat, acc, descrp, side, value, depcod, departmental) for seqit, acc, side, value in gl_rows]
    entries = _readonly(account_dir, "GLJNLIT")
    try:
        for line in written:
            rec.append("GLJNLIT", S.journal_stamp(entries, _filtered(entries, line)))
    finally:
        entries.close()
    return docnum, gl_rows, cash_acc, line_modes, written


def _cash_account(account_dir, entry) -> str:
    """贷方现金科目：Express 原生记账套现金科目（ISINFO.ACCNUM00，可记账时）；否则用载荷给的（同 HS）。"""
    given = next((str(ln.get("acc") or "").strip() for ln in entry.lines if ln.get("role") == "cash"), "")
    cash = account_rules.default_account(account_dir, "ACCNUM00")
    return cash if cash and account_rules.postable_account(account_dir, cash) else given


def _verify(account_dir, docnum: str, entry, line_count: int, gl_rows, appended: Dict[str, List[int]]) -> None:
    """读回：单头一行（RECTYP 5、含税合计、明细行数；一行明细都没有时同 HS 表头模式记 1）、明细行数（POSOPR 2）、凭证与要写的一致且借贷平衡、有税时销项税在。
    不符抛写盘错误（撤回）。只读这次追加的那几行（``APPLY`` 回报的行号），不扫整表；单号另按 Express 的 DOCNUM 索引查一次，同号不止
    这一张（别人同时用了这个号）也撤回。"""
    total = Decimal(entry.total_amount)

    def fail(what, table):
        raise _WriteError(f"refund {docnum}: {what}", ERR_VERIFY,
                          {"kind": "readback_verify", "table": table, "docnum": docnum})

    def rows(name):
        numbers = appended.get(name, [])
        if not numbers:
            return []
        table = _open(Path(account_dir), name, dbf.READ_ONLY)
        try:
            return [{key: r[key] for key in table.field_names} for r in cdx_lookup.records(table, numbers)]
        finally:
            table.close()

    heads = [r for r in rows("ARTRN") if str(r["DOCNUM"] or "").strip() == docnum]
    if (len(heads) != 1 or str(heads[0]["RECTYP"]).strip() != RECTYP or abs(_dec(heads[0]["NETAMT"]) - total) > _TOLERANCE
            or str(heads[0]["NXTSEQ"] or "").strip() != str(line_count or 1)):
        fail(f"header rows {heads!r}", "ARTRN")
    same = cdx_lookup.find(account_dir, "ARTRN", "DOCNUM", docnum)
    if same is not None and len(same) != 1:
        fail(f"{len(same)} documents numbered {docnum}", "ARTRN")
    details = [r for r in rows("STCRD") if str(r["DOCNUM"] or "").strip() == docnum]
    if len(details) != line_count or any(str(r["POSOPR"]).strip() != POSOPR for r in details):
        fail(f"{len(details)} detail rows, expected {line_count}", "STCRD")
    got = sorted((str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), _q2(r["AMOUNT"]))
                 for r in rows("GLJNLIT") if str(r["VOUCHER"] or "").strip() == docnum)
    if W.recosted(docnum):   # 提交前整件重算改过这张退货的成本：成本那一对可能补出来、拿掉，不核；别的照核
        def fixed(rows):
            return sorted(row for row in rows if row[0] not in (SEQIT_INVENTORY, SEQIT_COGS))
    elif W.express_took_over():   # 写完后被 Express 重算过的：成本那一对由它重新算，不核金额；别的照核
        def fixed(rows):
            return sorted((seq, acc, side, None if seq in (SEQIT_INVENTORY, SEQIT_COGS) else amount) for seq, acc, side, amount in rows)
    else:
        fixed = sorted
    if fixed(got) != fixed(gl_rows):
        fail(f"journal lines {got} differ from {sorted(gl_rows)}", "GLJNLIT")
    debit = sum((amount for _seq, _acc, side, amount in got if side == S.TRNTYP_DEBIT), Decimal(0))
    credit = sum((amount for _seq, _acc, side, amount in got if side != S.TRNTYP_DEBIT), Decimal(0))
    if debit != credit:
        fail(f"journal not balanced {debit} / {credit}", "GLJNLIT")
    if (Decimal(entry.vat_amount) > 0 or entry.vat_fields) and not any(
            str(r["DOCNUM"] or "").strip() == docnum and str(r["VATREC"]).strip() == S.ISVAT_VATREC_OUTPUT
            for r in rows("ISVAT")):
        fail("output VAT row missing", "ISVAT")


__all__ = ["ERR_EXCEEDS", "ERR_LINE_NOT_FOUND", "ERR_ORIGINAL_CHANGED", "ERR_ORIGINAL_NOT_FOUND", "PREFIX", "REFUSALS",
           "Refused", "STOCK_MODE", "existing", "original", "plan", "rdocnum", "write_refund"]
