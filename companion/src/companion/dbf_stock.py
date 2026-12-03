# -*- coding: utf-8 -*-
"""库存单写进 Express（载荷 6，``direction = stock``；出入库第一期 B 段，10-25）：ERP 的出库单 → 领用 OU、入库单 → 调整 JU（正）、
盘点调整 → TK（JU 类，正负都有）。写法照 S 盘真账样本（方案九.6 / 九.7b，6907GIZ、68SKCHE、69SKCHE）：

- 单头 STTRN：单号、日期、POSOPR（OU 6、JU 8、TK ':'）、备注、仓、货值合计（调整带正负号）、REFNUM（ERP 单号）、行数、
  借方科目 ACCNUMDR（领用）或对方科目 ACCNUMCR（调整）、部门、DOCSTAT N；盘点调整 TK 照 Express 原生（实录第 9 条 TK0000001）：
  货值 0、没有参考号与对方科目，明细 FLAG 5、MREMBAL / MREMVAL 记写前结存、PHYBAL 记写后这个仓的结存，凭证日记账取 ISRUN 那一行、
  摘要「ตรวจนับสินค้า + 单号」；
- 明细 STCRD（``dbf_schema.stcrd_stock_entry_row``）+ 主档 STMAS 结存 + 各仓 STLOC（只记 LMOVDAT）；
- 编号：ISRUN 里 DOCTYP OU / JU、单别 = 载荷的 ``doctype`` 那一行（没有就停下，不猜）；单号同其他 CC 写的单：
  单别 + 佛历年月日 + '-' + 当日序号；科目没给就用那一行的默认科目（领用 ACCNUM01、调整 ACCNUM02），必须可记账；
- 过账：一张 JNLTYP 00 普通日记账，VOUCHER = 单号，摘要 = 备注（没写是「จ่ายสินค้าภายใน / ปรับปรุงสินค้า + 单号」），每行
  SEQIT '1'；领用借科目、贷各物料的存货科目，调整为正借存货、贷对方科目，为负反过来。**定期盘存账套（ISINFO.ISPERPETUA ≠ Y）
  与零金额的单不过账**（样本里一律如此）。
- 主档结存按增减改（``stock_sale.move_stmas``：总结存 TOTBAL / TOTVAL ± 本单、UNITPR 随之重算、批次链 MREMBAL / MREMVAL 同样增减，11-07 照原生）；
- 成本：领用与减少的调整照原生取价、明细记写前链与指针（``stock_costing``，与销货、进货同一套，K 系列 11-22）；增加的调整用载荷给的
  单位成本，没给记 0。盘点调整 TK 的盘盈不用载荷的单价（Express 原生不让填）：挂这个仓最近一次
  进货那一批（RDOCNUM；行上 MLOTNUM 照其他行记写前主档那一批，11-28 原生 TK0000002）、取那一批的成本（S 盘先进先出 2,836 行、平均成本 96 行；实录 TK0000001 在平均成本账套也是批成本）；
  挂不上批次的先进先出账套记 0（同原生），平均成本账套按商品均价（待核）。主档 LASUPD 记盘点日、盘盈那一行成最新一批（MLOTNUM），
  STLOC.TAKDAT 记盘点日。先进先出的批次（MLOTNUM / LOTBAL）不写，由 Express「计算成本」
  重排（方案九.7 第 3 条核实）。
- 新存货：行上的码 / 品名认不出 Express 的库存品就停下（``STOCK_ITEM_NOT_FOUND``）；人在 ERP 里选了新建的行（``new_ok``，载荷 15，
  多仓闭环 P3x）在写前备份里建 0 余额存货再写（``create_new_items``，与采购 / 销售同一个建档）。账套不允许负库存时减少的行先核结存
  （``stock_guard``，口径同销货）；要新建的行在减少（领用、盘亏）而账套不许负库存，建档前就停（``new_item_shortages``，主会话 11-01 定）。

照写（12-03 用户定「Express 开着窗口也照写」）：全部要动的行先记进记录器（``shared_write.Recorder``），一次交 runner 共享写（与 Express
同一套锁、索引随写随更）；写完读回单头、明细、凭证、各仓结存，不符按撤销日志撤回。不整表备份、不独占重建索引。
"""

from __future__ import annotations

import datetime as _dt
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import dbf

from . import account_rules
from . import cdx_lookup
from . import cdx_reindex
from . import dbf_detail
from . import dbf_remarks
from . import dbf_writer
from . import docno
from . import dbf_schema as S
from . import fiscal_period
from . import glbal_mark
from . import master_create
from . import product_master
from . import shared_write as W
from . import stock_chain
from . import stock_costing
from . import stock_guard
from . import stock_location
from . import stock_template
from . import stock_sale
from . import stock_units
from .consistency import account_company_matches
from .dbf_writer import (
    ERR_ACCOUNT_DIR,
    ERR_COMPANY,
    ERR_LOCATION,
    ERR_REINDEX_UNAVAILABLE,
    ERR_UNDO_INCOMPLETE,
    ERR_VALIDATION,
    ERR_VERIFY,
    ERR_WAITING_LOCK,
    ERR_WRITE,
    StepClock,
    _WriteError,
    _department_accounts,
    _error_code,
    _gl_line,
    _open,
    _verify_index,
    check_remarks,
    verify_locations,
)
from .logger import get_logger
from .write_result import DbfWriteResult

log = get_logger(__name__)

DIRECTION = "stock"
ISSUE, ADJUST, COUNT = "OU", "JU", "TK"
KINDS = {ISSUE: ISSUE, ADJUST: ADJUST, COUNT: ADJUST}  # 载荷的单别 → ISRUN.DOCTYP
GENERAL_JOURNAL = "00"
SEQIT = "1"
ERR_BOOK = "JOURNAL_BOOK_NOT_FOUND"  # 账套 ISRUN 没有这个单别（同 POS 日汇总找不到单据簿）
ERR_ACCOUNT = "ACCOUNT_NOT_POSTABLE"
ERR_STOCK_ITEM = "STOCK_ITEM_NOT_FOUND"
TABLES = ("STTRN", "STCRD", "STMAS", "GLJNL", "GLJNLIT", "ISRUN")
_DESCRIPTION = {ISSUE: "จ่ายสินค้าภายใน", ADJUST: "ปรับปรุงสินค้า", COUNT: "ตรวจนับสินค้า"}
_CENT = Decimal("0.01")


def _q2(value) -> Decimal:
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else 0))
    except Exception:  # noqa: BLE001
        return Decimal(0)


def _fit(text: str, width: int) -> str:
    raw = str(text or "").encode("cp874", "replace")[:width]
    return raw.decode("cp874", "replace").strip()


def _validate_common(payload: Dict[str, Any]) -> Optional[str]:
    """库存单（含调拨 RL，`dbf_transfer`）共同的形状：单据日期、明细行都有码或品名、成本不为负。"""
    if not str(payload.get("docdate_be") or "").strip().isdigit():
        return "docdate_be missing"
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return "items missing"
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            return f"line {index} is not an object"
        if not (str(item.get("code") or "").strip() or str(item.get("name") or "").strip()):
            return f"line {index} has neither code nor name"
        if _dec(item.get("unit_cost")) < 0:
            return f"line {index} unit_cost is negative"
    return None


def _validate(payload: Dict[str, Any]) -> Optional[str]:
    doctype = str(payload.get("doctype") or "").strip().upper()
    if doctype not in KINDS:
        return f"doctype {doctype!r} is not OU / JU / TK"
    problem = _validate_common(payload)
    if problem:
        return problem
    for index, item in enumerate(payload["items"], start=1):
        qty = _dec(item.get("qty"))
        if qty == 0 or (doctype == ISSUE and qty < 0):
            return f"line {index} qty {item.get('qty')!r} is not valid for {doctype}"
    book = str(payload.get("book") or "").strip().upper()
    if book and (doctype == COUNT or not re.fullmatch(r"[A-Z0-9]{1,4}", book)):
        return f"book {book!r} is not valid for {doctype}"
    return None


def book_row(account_dir, doctype: str, prefix: str = "") -> Optional[Dict[str, str]]:
    """ISRUN 里这个单别那一行（DOCTYP OU / JU、PREFIX = 簿前缀，没给就是单别本身）：``{prefix, jnltyp, account}``；没有或有几行不同
    → None。出库按用途选簿（OU 自用 / ZZ 报损 / XS 样品 / PD 生产领料）、调增选 JU 或 PI，都是同一 DOCTYP 下的不同前缀（载荷 22 ``book``）。"""
    prefix = prefix or doctype
    table = account_rules._open(account_dir, "ISRUN")
    if table is None:
        return None
    try:
        rows = [r for r in S.live_rows(table)
                if account_rules._gv(r, "DOCTYP") == KINDS[doctype] and account_rules._gv(r, "PREFIX") == prefix]
        field = "ACCNUM01" if KINDS[doctype] == ISSUE else "ACCNUM02"
        found = {(account_rules._gv(r, "JNLTYP"), account_rules._gv(r, field)) for r in rows}
    finally:
        table.close()
    if len(found) != 1:
        return None
    jnltyp, account = found.pop()
    return {"prefix": prefix, "jnltyp": jnltyp or GENERAL_JOURNAL, "account": account}


def _perpetual(account_dir) -> bool:
    info = account_rules._first(account_dir, "ISINFO") or {}
    return str(info.get("ISPERPETUA") or "Y").strip().upper() != "N"


def native_docnum(account_dir, doctyp: str, prefix: str) -> Tuple[str, str]:
    """(本张单号, 写完后 ISRUN.DOCNUM 该记的下一个号)：照 Express 原生流水号（用户 11-18 定 D5）= 簿前缀 + ISRUN 这一簿的 DOCNUM
    （OU0000002；有的账套带年份段，如 2400001，照原样往后数）。账套里已有这个号（含软删行、作废单，号用过就是用过）就往后跳。
    同一任务重试不会取第二个号：worker 按任务号记了写过的回执（task_journal），写过的照上次的单号回报、不再写。"""
    table = account_rules._open(account_dir, "ISRUN")
    if table is None:
        raise _WriteError(f"no ISRUN for {prefix}", ERR_BOOK)
    try:
        current = {account_rules._gv(r, "DOCNUM") for r in S.live_rows(table)
                   if account_rules._gv(r, "DOCTYP") == doctyp and account_rules._gv(r, "PREFIX") == prefix}
    finally:
        table.close()
    current = current.pop() if len(current) == 1 else ""
    if not current.isdigit():
        raise _WriteError(f"ISRUN {doctyp}/{prefix} has no usable running number {current!r}", ERR_BOOK)
    width, number = len(current), int(current)
    used: Optional[set] = None   # 整表读的已用单号（用不了索引时才读，只读一次）
    written: Optional[set] = None   # 发号水位收集的这一簿用过的号（连软删行；用到才取，只取一次）
    for _ in range(500):   # 一批 20 个候选号，最多 10000 个（同收款）
        batch = []
        for step in range(20):
            docnum = f"{prefix}{str(number + step).zfill(width)}"
            if len(docnum) > 12:
                break
            batch.append(docnum)
        if not batch:
            break
        taken = used if used is not None else _taken(account_dir, batch, deleted=True)
        if taken is None:
            live = _taken(account_dir, batch, deleted=False)
            if live is not None:
                if written is None:
                    written = _written_numbers(account_dir, prefix)
                taken = live | (written & set(batch))
        if taken is None:
            head = _open(account_dir, "STTRN", dbf.READ_ONLY)
            try:
                used = {(r.DOCNUM or "").strip() for r in head}
            finally:
                head.close()
            taken = used
        for offset, docnum in enumerate(batch):
            if docnum not in taken:
                return docnum, str(number + offset + 1).zfill(width)
        number += len(batch)
    raise _WriteError(f"no free {prefix} number after {prefix}{current}", ERR_BOOK)


def _taken(account_dir, docnums, *, deleted: bool) -> Optional[set]:
    """这批候选号里 STTRN 已有的（``deleted``：连软删行）；用不了索引（要软删行而 Express 的标签不含软删行时也是）回 ``None``。"""
    found = cdx_lookup.find_many(account_dir, "STTRN", "DOCNUM", docnums, deleted=deleted)
    if found is None:
        return None
    head = _open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        return {(r.DOCNUM or "").strip()
                for r in cdx_lookup.records(head, [n for numbers in found.values() for n in numbers], live=not deleted)}
    finally:
        head.close()


def _written_numbers(account_dir, prefix: str) -> set:
    """STTRN 里这一簿原生格式（前缀 + 纯数字）用过的号，连软删行（号用过就是用过了）：发号水位（``docno.collect``，12-04 方案 F），
    只读上次之后新增的行。未删行另由索引兜住（Express 原地改号只发生在未删行上），两者合起来与整表读结论相同。"""
    def pick(row):
        value = (row.DOCNUM or "").strip()
        return [value] if value.startswith(prefix) and value[len(prefix):].isdigit() else []

    return docno.collect(account_dir, "STTRN", f"native:{prefix}", pick, field="DOCNUM")


def set_running(account_dir, doctyp: str, prefix: str, following: str, rec: W.Recorder) -> None:
    """ISRUN 这一簿的 DOCNUM 记成下一个号（原生存单后就是这样）：比对后改（旧值 = 取号时读到的号），Express 同时取了号即
    整单撤回、等账套稍后再写，不会撞号（照收款）。"""
    table = _open(account_dir, "ISRUN", dbf.READ_ONLY)
    try:
        for row in S.live_rows(table):
            if account_rules._gv(row, "DOCTYP") == doctyp and account_rules._gv(row, "PREFIX") == prefix:
                rec.swap("ISRUN", W.recno(row), {"DOCNUM": (row["DOCNUM"], following)})
    finally:
        table.close()


def _next_docnum(table, prefix: str, docdate_be: str, *, account_dir=None) -> str:
    """单别 + 佛历年月日 + '-' + 当日序号（3 位）；连软删行一起数（删掉的号在会计手上仍是用过的号）。给了 ``account_dir`` 走
    ``dbf_writer`` 的发号水位（12-04 方案 F：只读上次之后新增的 STTRN 行 + 索引里未删行的最大号），没给照旧整表扫（标准答案）。"""
    return dbf_writer._next_docnum(table, prefix, docdate_be, account_dir=account_dir, name="STTRN")


# 取价与批次栏共用 ``stock_costing``（库存单、调拨、销货、进货一套，K 系列 11-22）；这几个旧名留给本模块与调拨内部用
_fifo = stock_costing.is_fifo
_fifo_cost = stock_costing.fifo_cost
_fifo_take = stock_costing.fifo_take
_lot_heads = stock_costing.lot_heads


def _stored_heads(account_dir, codes, rec: Optional[W.Recorder] = None) -> Dict[str, str]:
    """各存货主档上此刻存的批号原样（STMAS.MLOTNUM，带「负」标记的照带）；主档没有批号栏时回空表（行上照旧记挂靠的批）。
    本单新建、还在记录器里待追加的存货同样算（新档没有批号）。"""
    out: Dict[str, str] = {}
    table = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        if "MLOTNUM" not in {name.upper() for name in table.field_names}:
            return out
        for row in stock_location.rows_where(account_dir, table, "STMAS", "STKCOD", codes):
            code = (row.STKCOD or "").strip()
            if code in codes:
                out[code] = str(row.MLOTNUM or "").rstrip()
    finally:
        table.close()
    for values in (rec.pending("STMAS") if rec is not None else ()):
        code = str(values.get("STKCOD") or "").strip()
        if code in codes:
            out[code] = str(values.get("MLOTNUM") or "").rstrip()
    return out


def _lots(account_dir, keys, docdat=None) -> Dict[Tuple[str, str], Tuple[Decimal, str, str, Any]]:
    """盘盈挂的那一批（实录第 9 条）：各 (商品, 仓) 最近一次进货的那一行（STCRD POSOPR 0、数量为正，按日期取最后的）
    → (每个库存单位的成本, 原单号, 原单行号（存的原样 3 位）, 日期)。仓库码空的旧行算主仓。``docdat`` 给了只认不晚于盘点那天的进货
    （复核 10-26：任务积压后再写，不挂到盘点之后才进的那一批）。"""
    out: Dict[Tuple[str, str], Tuple[Decimal, str, str, Any]] = {}
    if not keys:
        return out
    main = account_rules.main_location(account_dir)
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        for rec in stock_location.rows_where(account_dir, table, "STCRD", "STKCOD", {key[0] for key in keys}):
            if (rec.POSOPR or "").strip() != S.STCRD_POSOPR_PURCHASE:
                continue
            key = ((rec.STKCOD or "").strip(), (rec.LOCCOD or "").strip() or main)
            qty = _dec(rec.XTRNQTY)
            if key not in keys or qty <= 0 or not rec.DOCDAT or (docdat is not None and rec.DOCDAT > docdat):
                continue
            if key not in out or rec.DOCDAT >= out[key][3]:
                # 行号照存的原样（Express 拼 RDOCNUM 是「单号 C(12) + SEQNUM 原样 C(3)」，存量 CC 单是左对齐）
                out[key] = (_dec(rec.XTRNVAL) / qty, (rec.DOCNUM or "").strip(), str(rec.SEQNUM or "").ljust(3)[:3], rec.DOCDAT)
    finally:
        table.close()
    return out


def _location_states(account_dir, keys) -> Dict[Tuple[str, str], Tuple[Decimal, Decimal]]:
    """各 (商品, 仓) 写前的结存与货值：STLOC 的 LOCBAL 与 BEGVAL + 各期 VAL（同 ``stock_location`` 的口径）。没有这张表 / 这一行的不给。"""
    out: Dict[Tuple[str, str], Tuple[Decimal, Decimal]] = {}
    if not keys or stock_location._file(account_dir, stock_location.TABLE) is None:
        return out
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    try:
        values = [name for name in (field.upper() for field in table.field_names)
                  if name == "BEGVAL" or re.fullmatch(r"VAL\d+(NY)?", name)]
        for rec in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {key[0] for key in keys}):
            key = ((rec.STKCOD or "").strip(), (rec.LOCCOD or "").strip())
            if key in keys:
                out[key] = (_dec(rec.LOCBAL), sum((_dec(rec[name]) for name in values), Decimal(0)))
    finally:
        table.close()
    return out


def _stamp_take_dates(account_dir, places, docdat, rec: W.Recorder) -> None:
    """原生盘点：各 (商品, 仓) 的 STLOC.TAKDAT 记盘点那天（实录第 9 条）。老账套没有这一栏不写。本单新建、还待追加的 STLOC 行
    改那条追加的值（旧写法是追加后再改，结果同）。"""
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    try:
        if "TAKDAT" not in {name.upper() for name in table.field_names}:
            return
        seen = set()
        for row in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {key[0] for key in places}):
            key = ((row.STKCOD or "").strip(), (row.LOCCOD or "").strip())
            if key in places:
                seen.add(key)
                stock_location.set_fields(rec, row, {"TAKDAT": docdat})
        for _key, handle in stock_location.pending_rows(rec, set(places) - seen).items():
            rec.update(handle, {"TAKDAT": docdat})
    finally:
        table.close()


_cost = stock_costing.average_cost  # 移动均价（总结存为正时）→ 标准成本 → 0


def _guard_items(doctype: str, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """减少库存的行交给 ``stock_guard``（它只核 ``item_mode = stock_sale`` 的行）；增加的行不核。"""
    out = []
    for item in items:
        qty = _dec(item.get("qty"))
        decrease = doctype == ISSUE or qty < 0
        out.append({**item, "qty": str(abs(qty)), "item_mode": "stock_sale" if decrease else "stock_item"})
    return out


def _filtered(table, row: Dict[str, Any]) -> Dict[str, Any]:
    fields = {name.upper() for name in table.field_names}
    return {key: value for key, value in row.items() if key.upper() in fields}


def write_stock_entry(
    payload: Dict[str, Any],
    account_dir: str | Path,
    *,
    userid: str = S.PEARNLY_USERID,
    depcod: str = "",
    allowed_sets: tuple = (),
    selected_dir: str = "",
    expected_company: str = "",
    today: Optional[_dt.date] = None,
    **_ignored,
) -> DbfWriteResult:
    """把一张库存单写进账套 DBF（照写：记录器一次共享写）。失败按撤销日志撤回，绝不留半截单。``allowed_sets`` 与进项、销项同签名
    （库存单不按账套名白名单核：单据里没有账套名，账套由 ``selected_dir`` 与 ``expected_company`` 两道闸锁定）。"""
    clock = StepClock(DIRECTION)
    problem = _validate(payload)
    if problem:
        return DbfWriteResult(False, error_code=ERR_VALIDATION, error=problem)
    remarks_error = dbf_remarks.problem(payload["items"])
    if remarks_error:
        return DbfWriteResult(False, error_code=remarks_error[0], error=remarks_error[1])
    doctype = str(payload["doctype"]).strip().upper()
    kind = KINDS[doctype]
    account_dir = Path(account_dir)
    if S.path_ambiguity(account_dir) or S.path_ambiguity(selected_dir) or not S.account_dir_allowed(account_dir, selected_dir):
        return DbfWriteResult(False, error_code=ERR_ACCOUNT_DIR,
                              error=f"write target {account_dir} != selected account dir {selected_dir!r}")
    co_ok, co_reason = account_company_matches(account_dir, expected_company)
    if not co_ok:
        return DbfWriteResult(False, error_code=ERR_COMPANY, error=co_reason)
    docdate_be = str(payload["docdate_be"]).strip()
    docdat = S.be_yymmdd_to_greg(docdate_be)
    if payload.get("respect_period_lock") and fiscal_period.locked(account_dir, docdat):
        return DbfWriteResult(False, error_code=fiscal_period.ERR_PERIOD_LOCKED,
                              error=f"accounting period of {docdat} is locked in Express")
    book = book_row(account_dir, doctype, str(payload.get("book") or "").strip().upper())
    if book is None:
        return DbfWriteResult(False, error_code=ERR_BOOK,
                              error=f"no single {payload.get('book') or doctype} book (DOCTYP {kind}) in ISRUN")
    account = str(payload.get("account") or "").strip() or book["account"]
    if not account_rules.postable_account(account_dir, account):
        return DbfWriteResult(False, error_code=ERR_ACCOUNT,
                              error=f"{doctype} account {account!r} is not a postable account")
    items = payload["items"]
    found: List[Dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        try:
            match = stock_sale.find_stock_item(account_dir, str(item.get("name") or ""), str(item.get("code") or ""))
        except stock_sale.StockItemNotFound as exc:
            return DbfWriteResult(False, error_code=ERR_STOCK_ITEM, error=f"line {index}: {exc}")
        if not match and _creatable(item):
            found.append(None)  # 人在 ERP 里选了新建：写前备份里再建（`create_new_items`）
            continue
        if not match:
            return DbfWriteResult(False, error_code=ERR_STOCK_ITEM,
                                  error=f"line {index}: {item.get('name') or item.get('code')!r} is not a stock item in Express")
        found.append(match)
    try:
        locations = stock_location.plan(account_dir, payload)
    except stock_location.LocationError as exc:
        return DbfWriteResult(False, error_code=ERR_LOCATION, error=str(exc))
    short = stock_guard.shortages(account_dir, _guard_items(doctype, items), locations, new_rows=False) or new_item_shortages(
        account_dir, items, found, lambda item: kind == ISSUE or _dec(item.get("qty")) < 0, str(payload.get("loccod") or ""))
    if short:
        return stock_guard.refusal(account_dir, short)
    remark = _fit(payload.get("remark") or "", 50)
    clock.lap("checks")
    docnum = ""
    moves = [] if locations is not None else None
    chain_out: Dict[str, Any] = {}
    # 照写（12-03 用户定「Express 开着窗口也照写」）：这张单要动的行全部记进记录器（不落盘），算好后一次交 runner 共享写
    # （``shared_write.commit``：探独占 → APPLY → 读回，读回不符按撤销日志撤回）。不再整表备份、独占重建索引、整份拷回
    rec = W.Recorder(account_dir)
    try:
        with W.recording(rec):  # 只包「算清单」：本单新建的存货 / 科目品经 W.pending 读得到
            today = today or _dt.date.today()
            docnum, following = native_docnum(account_dir, kind, book["prefix"])
            create_new_items(account_dir, items, found, userid=userid, acccod=str(payload.get("stock_acccod") or "").strip(),
                             rec=rec)
            docnum, lines, total, inventory = _write(account_dir, doctype, kind, docdate_be, docdat, account, remark,
                                                     items, found, locations, moves, depcod=depcod, userid=userid,
                                                     ref_no=str(payload.get("ref_no") or ""), today=today,
                                                     header_loc=str(payload.get("loccod") or "").strip(), prefix=book["prefix"],
                                                     docnum=docnum, chain_out=chain_out, rec=rec)
            posted = _post(account_dir, kind, docnum, docdat, account, remark, total, inventory, depcod=depcod,
                           userid=userid, today=today, doctype=doctype,
                           jnltyp=book["jnltyp"] if doctype == COUNT else "", rec=rec)  # 领用 / 调整照旧 00（已验收），盘点照原生取 ISRUN 的
            set_running(account_dir, kind, book["prefix"], following, rec)
            stloc_expected, notes = record_locations(account_dir, moves, None, rec)
            chain_expected = stock_chain.write(account_dir, chain_out.get("after", {}), chain_out.get("values", {}), rec=rec)
            remarks = dbf_remarks.write(account_dir, docnum, enumerate(items, start=1), rec=rec)  # 按台号码：明细行号 = 载荷顺序
            if doctype == COUNT and moves is not None:
                main = account_rules.main_location(account_dir)
                _stamp_take_dates(account_dir, {(match["stkcod"], stock_location.location_at(locations, index) or main)
                                                for index, match in enumerate(found)}, docdat, rec)
            created = _created(rec)
            clock.lap("plan")
    except Exception as exc:  # 记录阶段失败：一个字节没写
        clock.lap("failed_step")
        clock.log(docnum, "not_written")
        log.exception("stock entry plan failed, nothing written")
        return DbfWriteResult(False, error_code=_error_code(exc), error=str(exc),
                              evidence=exc.evidence if isinstance(exc, _WriteError) else None)

    def verify(applied) -> None:
        clock.lap("write")
        _verify_created(account_dir, created)
        _verify(account_dir, docnum, len(lines), total, posted)
        verify_locations(account_dir, stloc_expected)
        chain_problems = stock_chain.verify(account_dir, chain_expected)
        if chain_problems:
            raise _WriteError("; ".join(chain_problems[:5]), ERR_VERIFY)
        check_remarks(account_dir, docnum, remarks)
        clock.lap("verify")
        # 同进货 / 销货：按 Express 自己的明细索引（DOCNUM+SEQNUM）回查到这张单，Express 才看得到
        _verify_index(account_dir, cdx_reindex.TAG_STCRD_DOC, docnum, shared=True)
        clock.lap("index_check")

    failed, checked = commit(rec, verify, clock, docnum, "stock entry")
    if failed is not None:
        return failed
    clock.log(docnum, "ok")
    return DbfWriteResult(True, docnum=docnum, line_modes=lines, notes={**(notes or {}), **checked} or None)


def _created(rec: W.Recorder):
    """本单随单新建的存货、科目服务品（``product_master`` 记在记录器里的）：写后按码读回、同码只能一条。"""
    nonstock, stock = product_master.created_codes(rec)
    return nonstock, stock, product_master.created_accounts(rec)


def _verify_created(account_dir, created) -> None:
    nonstock, stock, accounts = created
    if not (nonstock or stock or accounts):
        return
    problem = product_master.verify_created(account_dir, nonstock, stock, accounts)
    if problem is not None:
        raise _WriteError(problem, ERR_VERIFY, {"kind": "readback_verify", "table": "STMAS"})


def record_locations(account_dir, moves, notes, rec: W.Recorder):
    """这张单的库存变动记进各仓结存 STLOC（记录器）→ (读回要核的终值, 合并后的 notes)；同 ``dbf_writer.record_locations``。"""
    if moves is None:
        return {}, notes
    try:
        expected, extra = stock_location.apply(account_dir, moves, rec=rec)
    except stock_location.LocationError as exc:
        raise _WriteError(str(exc), ERR_LOCATION) from exc
    return expected, ({**(notes or {}), **extra} if extra else notes)


def commit(rec: W.Recorder, verify, clock: StepClock, docnum: str, what: str) -> Tuple[Optional[DbfWriteResult], dict]:
    """库存单 / 调拨 / 作废共用：交记录器（``shared_write.commit``）→ (失败回执或 None, 写后核对的 notes)。错误码同收款：
    独占打开（Express 重算、期末、重建索引）、写的同时别人改了取号 / 结存、随单新建的码同时被 Express 用了 → 等账套（一个字节没留）；
    缺 runner → 不可写；写失败已撤干净 → 可重试，没撤干净 → 要人看；读回不符 → 已撤回、照原错误码。"""
    try:
        applied = W.commit(rec, verify=verify)
    except master_create.CodeTakenMeanwhile as exc:
        undone = getattr(exc, "undone", True)
        clock.log(docnum, "code_taken_meanwhile" if undone else "undo_incomplete")
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK if undone else ERR_UNDO_INCOMPLETE,
                              error=f"a new code was taken in Express meanwhile ({exc}), nothing kept"), {}
    except W.Busy as exc:
        clock.log(docnum, "exclusive_open")
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK,
                              error=f"the account set is held exclusively in Express ({exc}), nothing touched"), {}
    except W.Conflict as exc:
        clock.log(docnum, "changed_meanwhile")
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK,
                              error=f"the account set changed while writing ({exc}), nothing kept"), {}
    except W.RunnerMissing as exc:
        return DbfWriteResult(False, error_code=ERR_REINDEX_UNAVAILABLE, error=str(exc)), {}
    except W.ApplyError as exc:
        clock.log(docnum, "rolled_back" if exc.undone else "undo_incomplete")
        log.error("%s write failed (%s): %s", what, "undone" if exc.undone else "UNDO INCOMPLETE", exc)
        return DbfWriteResult(False, error_code=ERR_WRITE if exc.undone else ERR_UNDO_INCOMPLETE, error=str(exc)), {}
    except Exception as exc:  # 读回不符：commit 已按撤销日志撤回（``exc.undone`` = 撤干净没有）
        undone = getattr(exc, "undone", True)
        clock.lap("failed_step")
        clock.log(docnum, "rolled_back" if undone else "undo_incomplete")
        log.exception("%s readback failed, %s", what, "undone" if undone else "UNDO INCOMPLETE")
        return DbfWriteResult(False, error_code=_error_code(exc) if undone else ERR_UNDO_INCOMPLETE, error=str(exc),
                              evidence=exc.evidence if isinstance(exc, _WriteError) else None), {}
    return None, dict(applied.notes or {})


def _creatable(item) -> bool:
    return item.get("new_ok") is True and not str(item.get("code") or "").strip()


def new_item_shortages(account_dir, items, found, reduces, header_loc="") -> List[Dict[str, Any]]:
    """要新建的行（``found`` 里留空）里减少库存的（``reduces(item)``）：账套不许负库存时，新建的存货结存是 0，写下去必成负数，建档前
    就停，原因同结存核对（``stock_guard.message``）；允许负库存的账套照建照写（主会话 11-01：账套设了不许负库存，就不能替它写成负数）。
    （建档本身照采购 / 销售「允许负库存」留空 = 跟账套，11-12；这里按账套的设置判。）"""
    pending = [item for item, match in zip(items, found) if match is None and reduces(item)]
    if not pending or stock_guard.negative_allowed(account_dir):
        return []
    return [{"stkcod": str(item.get("name") or "").strip(), "loccod": str(item.get("loccod") or header_loc or "").strip(),
             "need": abs(_dec(item.get("qty"))), "have": Decimal(0)} for item in pending]


def create_new_items(account_dir, items, found, *, userid, acccod="", rec: W.Recorder) -> None:
    """``found`` 里留空（``None``）的行 = Express 里没有、人选了新建的商品：建 0 余额库存品（`product_master.ensure_stock_item`：
    克隆账套结构、单位取票面或账套众数、记真实建档日，同采购 / 销售），按建出的码认回来填进 ``found``。同一张单同名的两行只建一次
    （建档先按品名找）。``acccod``：人在 ERP 里为这份账套选的存货科目组（载荷 ``stock_acccod``）；没选、账套里用得最多的那组又判不出
    是存货科目时报 ``STOCK_ACC_GROUP_UNFIT``，同采购，ERP 让人选一次。``rec``（照写）：建档记进记录器、不落盘，认回时也看记录器里
    本单待追加的新品（同一张单同名两行只建一次）。"""
    for index, item in enumerate(items):
        if found[index] is None:
            try:
                made = product_master.ensure_stock_item(account_dir, str(item.get("name") or ""), userid=userid,
                                                        unit=str(item.get("unit") or ""), acccod=acccod, rec=rec)
            except stock_template.InventoryAccountUnfit as exc:
                raise _WriteError(str(exc), stock_template.ERR_STOCK_GROUP) from exc
            found[index] = stock_sale.find_stock_item(account_dir, "", made.stkcod)


def _write(account_dir, doctype, kind, docdate_be, docdat, account, remark, items, found, locations, moves, *,
           depcod, userid, ref_no, today, header_loc, prefix="", docnum="",
           chain_out: Optional[Dict] = None, rec: W.Recorder) -> Tuple[str, List[Dict], Decimal, Dict[str, Decimal]]:
    """单头 + 明细 + 主档结存 → (单号, 逐行结果, 货值合计（调整带正负号）, 各存货科目的货值（调整带正负号）)。
    ``chain_out``：分仓计价账套写后各 (存货, 仓) 的批次链与本单货值（``stock_chain``），由调用方在 STLOC 结存记好后写进去。"""
    count = doctype == COUNT
    posopr = S.STCRD_POSOPR_ISSUE if kind == ISSUE else S.STCRD_POSOPR_COUNT if count else S.STCRD_POSOPR_ADJUST
    # 调整 JU 同样把仓库结存的最后变动日 LMOVDAT 推到单据日（单据日更晚时；11-24 两本账套原生 JU 实录。11-18 记的「原生不改」是同日录单
    # 看不出来）。生产完工收货 PI 还没有这样的实录，照旧不改（待补）
    move_kind = stock_location.KIND_ISSUE if kind == ISSUE else stock_location.KIND_ADJUST
    if kind != ISSUE and doctype != COUNT and str(prefix or "").strip().upper() == "PI":
        move_kind = stock_location.KIND_ADJUST_NATIVE
    if not docnum:
        head = _open(account_dir, "STTRN", dbf.READ_ONLY)
        try:
            docnum = _next_docnum(head, prefix or doctype, docdate_be, account_dir=account_dir)
        finally:
            head.close()
    total = Decimal(0)
    inventory: Dict[str, Decimal] = {}
    lines: List[Dict] = []
    perpetual = _perpetual(account_dir)  # 定期盘存账套不过账，也就不查存货科目组（验收 10-25：缺组时原来报笼统的写盘失败）
    main = account_rules.main_location(account_dir)
    places = [(match["stkcod"], stock_location.location_at(locations, index) or main) for index, match in enumerate(found)]
    # 领用 / 调整（不含盘点 TK）照原生：取价、批次栏、分仓链都走 ``stock_costing``（与调拨、销货、进货同一套，K 系列 11-22）
    native = not count
    book = stock_costing.Book(account_dir, docnum, docdat, places, {match["stkcod"]: match for match in found},
                              master_fields={"LASUPD": docdat}, rec=rec) if native else None
    # 盘点调整 TK 照 Express 原生（实录第 9 条 TK0000001）：盘盈挂这个仓最近一次进货的那一批、取那一批的成本
    # （S 盘先进先出 2,836 行、平均成本 96 行如此；实录 TK0000001 在平均成本账套也是批成本 45，不是这个仓的均价 50）；挂不上批次的
    # 先进先出账套记 0（同原生），平均成本账套按商品均价（待核）。载荷带了单价就用它：ERP 只在人亲手填 / 改过单价时才带
    # （`stock_entry._net`，11-06 审定 #5；盘点直写不带价），以人改过的价为准（主会话 11-10 定第 5 点）。明细带 PHYBAL（写后这个仓的结存）
    gains = {place for place, item in zip(places, items) if _dec(item.get("qty")) > 0}
    lots = _lots(account_dir, gains, docdat) if count else {}
    # 盘盈行的 MLOTNUM 记写前主档那一批的原样批号（带「负」标记照带），挂靠的进货批只记 RDOCNUM（11-28 70EXP\\test 原生
    # TK0000002：501780 写前 20261026:TK0000001 → 行记它、RDOCNUM RR0000014，原生作废主档按行原样回写）；同一件存货一张单里第二行盘盈
    # 的写前批是前一行盘盈的新批
    heads = _stored_heads(account_dir, {match["stkcod"] for match in found}, rec) if count and gains else {}
    has_stloc = stock_location._file(account_dir, stock_location.TABLE) is not None
    located = _location_states(account_dir, set(places)) if count else {}
    fifo = _fifo(account_dir)
    balances: Dict[str, Tuple[Decimal, Decimal]] = {}  # 盘点：批次链结存（STCRD 行上的结存栏，既有写法）
    totals: Dict[str, Tuple[Decimal, Decimal]] = {}  # 盘点：总结存（判成本、PHYBAL）
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)  # 只取栏目（老账套缺的栏不写）；行记进记录器
    try:
        for seq, (item, match) in enumerate(zip(items, found), start=1):
            stkcod = match["stkcod"]
            # 包装单位按 Express 主档系数换成库存单位动结存（stock_units；验收 10-25 实测「1 กล่อง = 25 เส้น」按 1 写）
            units = stock_units.resolve(account_dir, stkcod, str(item.get("unit") or ""), _dec(item.get("qty")),
                                        item.get("factor"))
            qty = units.base_qty
            signed = -qty if kind == ISSUE else qty
            place = places[seq - 1]
            given = _dec(item.get("unit_cost")) / (units.base_qty / units.qty if units.qty else 1)  # 每包成本 → 每个库存单位
            unit = units.unit
            trn = units.qty if kind == ISSUE else (units.qty if signed >= 0 else -abs(units.qty))
            if native:
                line_posopr = S.STCRD_POSOPR_RECEIVE if signed > 0 and kind != ISSUE else posopr
                if signed < 0:
                    out = book.take(stkcod, place, abs(qty), posopr=line_posopr, seq=seq)
                else:  # 增加用给的单价，没给是 0（原生单价格默认 0）
                    cost = max(given, Decimal(0))
                    out = book.add(stkcod, place, abs(qty), _q2(abs(qty) * cost), posopr=line_posopr, seq=seq, unit_cost=cost)
                unit_cost, value = out.unit_cost, out.value
                signed_value = -value if signed < 0 else value
                row = account_rules.localize_stcrd(account_dir, S.stcrd_stock_entry_row(
                    docnum, seq, docdat, stkcod, str(item.get("name") or ""), float(trn),
                    float(_q2(unit_cost) if unit_cost else 0), val=float(value if kind == ISSUE else signed_value),
                    rem_bal=out.fields["MREMBAL"], rem_val=out.fields["MREMVAL"], posopr=line_posopr,
                    unit=unit, depcod=depcod, accnumdr=account if kind == ISSUE else "", accnumcr=account if kind != ISSUE else ""),
                    unit, stock_location.location_at(locations, seq - 1))
                # 原生：明细的品名栏是单头备注（没写备注时原生写什么待实录，先照旧写品名），批次链指当前那一批、结存记写前；
                # 增加的行成为新的一批（LOT*），NETVAL = 货值；减少的行 NETVAL 0；单价 0 的行 UNITPR / XUNITPR 空
                row.update({"STKDES": remark or row["STKDES"], "NETVAL": float(value) if signed > 0 else 0.0, **out.fields})
                stock_units.stamp(row, units if kind != ISSUE else stock_units.Units(units.unit, units.factor, units.qty,
                                                                                      abs(units.base_qty)))
                if units.factor != 1:
                    row["UNITPR"] = float(_q2(unit_cost * units.factor))  # 交易单位（每包）的单价，同 Express 原生
                row["XUNITPR"] = float(unit_cost.quantize(Decimal("0.0001"), ROUND_HALF_UP))  # 原生库存单位单价 4 位小数
                rec.append("STCRD", _filtered(table, row))
                if moves is not None:
                    moves.append(stock_location.move(row, move_kind))
            else:
                bal, val = balances.get(stkcod, (_dec(match["mrembal"]), _dec(match["mremval"])))
                tot_bal, tot_val = totals.get(stkcod, (_dec(match["totbal"]), _dec(match["totval"])))
                now = {**match, "totbal": tot_bal, "totval": tot_val}
                unit_cost = given if (signed > 0 and given > 0) else _cost(account_dir, now)
                lot = lots.get(place) if signed > 0 else None
                if signed > 0 and given <= 0:
                    unit_cost = lot[0] if lot else Decimal(0) if fifo else _cost(account_dir, now)
                value = _q2(abs(qty) * unit_cost)
                signed_value = -value if signed < 0 else value
                new_bal, new_val = bal + signed, _q2(val + signed_value)
                balances[stkcod] = (new_bal, new_val)
                totals[stkcod] = (tot_bal + signed, _q2(tot_val + signed_value))
                row = account_rules.localize_stcrd(account_dir, S.stcrd_stock_entry_row(
                    docnum, seq, docdat, stkcod, str(item.get("name") or ""), float(trn),
                    float(_q2(unit_cost) if unit_cost else 0), val=float(signed_value),
                    rem_bal=float(new_bal), rem_val=float(new_val), posopr=posopr,
                    unit=unit, depcod=depcod, accnumdr="", accnumcr=account),
                    unit, stock_location.location_at(locations, seq - 1))
                stock_units.stamp(row, units)
                if units.factor != 1:
                    row["UNITPR"] = float(_q2(unit_cost * units.factor))  # 交易单位（每包）的单价，同 Express 原生
                place_qty, place_val = located.get(place, (Decimal(0), Decimal(0)))
                located[place] = (place_qty + signed, place_val + signed_value)
                # 原生：MREMBAL / MREMVAL 是写前结存，FLAG 5，PHYBAL 写后这个仓的结存，没有对方科目与品名
                # PHYBAL：这个仓写后的结存；账套没有 STLOC（不分仓）时就是商品主档写后的结存（复核 10-26）
                row.update({"FLAG": S.STCRD_FLAG_COUNT, "PHYBAL": float(place_qty + signed if has_stloc else tot_bal + signed),
                            "MREMBAL": float(bal),
                            "MREMVAL": float(val), "ACCNUMCR": "", "STKDES": "", "NETVAL": float(signed_value)})
                if lot:
                    link = f"{lot[1]:<12}{lot[2]}"
                    row.update({"RDOCNUM": link, "MLOTNUM": f"{lot[3]:%Y%m%d}{S.STCRD_POSOPR_PURCHASE}{link}",
                                "LOTBAL": float(qty), "LOTVAL": float(value), "LUNITPR": float(_q2(unit_cost))})
                if signed > 0 and stkcod in heads:
                    row["MLOTNUM"] = heads[stkcod] or stock_chain.row_head("", bal)
                rec.append("STCRD", _filtered(table, row))
                if moves is not None:
                    moves.append(stock_location.move(row, move_kind))
                # 原生盘点：主档的最后变动日记这一天，盘盈那一行成了这件品最新的一批（MLOTNUM = 日期 + ':' + 单号行号）
                master = {"LASUPD": docdat}
                if signed > 0:
                    master["MLOTNUM"] = stock_costing.lot_number(docdat, S.STCRD_POSOPR_COUNT, docnum, seq)
                    if stkcod in heads:
                        heads[stkcod] = master["MLOTNUM"]
                stock_sale.move_stmas(account_dir, stkcod, signed, signed_value, fields=master, rec=rec)
            total += signed_value
            if value and perpetual:
                inventory_account = stock_sale.stock_accounts(account_dir, match.get("acccod") or "")[0]
                inventory[inventory_account] = inventory.get(inventory_account, Decimal(0)) + signed_value
            lines.append(dbf_detail.line_mode(seq, str(item.get("name") or ""), stkcod, mode=stock_sale.ITEM_MODE))
    finally:
        table.close()
    if book is not None and book.by_place and chain_out is not None:
        after, values = book.chain_writes()
        chain_out.update({"after": after, "values": values})
    head = _open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        header_value = -total if kind == ISSUE else total
        rec.append("STTRN", _filtered(head, {
            "DOCNUM": docnum, "DOCDAT": docdat, "POSOPR": posopr, "REMARK": remark,
            # 盘点调整 TK 原生单头：货值 0、没有参考号与对方科目（实录第 9 条 TK0000001）
            "LOCCOD": header_loc or main, "TRNVAL": 0.0 if count else float(header_value),
            # REFNUM：原生这几张单界面上没有参考号栏、留空；我们写 ERP 单号，是与原生唯一有意保留的不同（主会话 11-18 认可）
            "REFNUM": "" if count else _fit(ref_no, 15), "NXTSEQ": str(len(items)), "ACCNUMDR": account if kind == ISSUE else "",
            "ACCNUMCR": account if kind != ISSUE and not count else "", "DEPCOD": depcod, "POSTGL": "", "DOCSTAT": "N",
            "USERID": userid, "CHGDAT": today}))
    finally:
        head.close()
    return docnum, lines, total, inventory


def _post(account_dir, kind, docnum, docdat, account, remark, total, inventory, *, depcod, userid, today, doctype="",
          jnltyp="", rec: W.Recorder) -> List[Tuple]:
    """凭证（日记账取 ISRUN 那一行的，没有是 00）。定期盘存账套、零金额不过账 → []；否则回写下的分录 ``[(借贷, 科目, 金额)]``。
    盘点调整 TK 的摘要照原生「ตรวจนับสินค้า + 单号」（实录第 9 条），不用备注。"""
    if not _perpetual(account_dir) or not any(inventory.values()):
        return []
    descrp = _fit(f"{_DESCRIPTION[COUNT]} {docnum}" if doctype == COUNT else remark or f"{_DESCRIPTION[kind]} {docnum}", 50)
    rows: List[Tuple[str, str, Decimal]] = []
    if kind == ISSUE:
        rows.append((S.TRNTYP_DEBIT, account, -total))
        rows += [(S.TRNTYP_CREDIT, acc, -amount) for acc, amount in inventory.items() if amount]
    else:
        rows += [(S.TRNTYP_DEBIT if amount > 0 else S.TRNTYP_CREDIT, acc, abs(amount))
                 for acc, amount in inventory.items() if amount]
        if total:
            rows.append((S.TRNTYP_CREDIT if total > 0 else S.TRNTYP_DEBIT, account, abs(total)))
    departmental = _department_accounts(account_dir)
    journal = _open(account_dir, "GLJNL", dbf.READ_ONLY)
    try:
        # 领用 / 调整的分录照原生带修改日期与时分（11-18 实录 D10）；盘点 TK 照旧。凭证头建档人仍是 PEARNLY：它是「CC 写的单」的
        # 机器标记（writer_id.cc_vouchers 据此不把 CC 的单当成人的历史），原生是录单的 Express 用户——有意保留的不同
        native = doctype != COUNT
        rec.append("GLJNL", _filtered(journal, {"JNLTYP": jnltyp or GENERAL_JOURNAL, "VOUDAT": docdat, "VOUCHER": docnum,
                                                "DESCRP": descrp, "TRNSTAT": "P", "DOCSTAT": "N", "CREBY": S.PEARNLY_USERID,
                                                "CREDAT": today, "USERID": userid, "CHGDAT": today}), native=False)
    finally:
        journal.close()
    entries = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
    stamp = {"CHGDAT": today, "CHGTIM": _dt.datetime.now().strftime("%H%M")} if native else {}
    written = [{**_gl_line(docnum, SEQIT, docdat, acc, descrp, side, _q2(amount), depcod, departmental), **stamp}
               for side, acc, amount in rows]
    try:
        for line in written:
            rec.append("GLJNLIT", S.journal_stamp(entries, _filtered(entries, line)))
    finally:
        entries.close()
    rec.extend(glbal_mark.ops(account_dir, written))  # 科目余额对应格标待重算（照 Express 原生，11-12；同收款）
    return [(side, acc, _q2(amount)) for side, acc, amount in rows]


def _verify(account_dir, docnum: str, line_count: int, total: Decimal, posted: List[Tuple]) -> None:
    """读回：单头恰好一行、明细行数与货值合计、凭证分录与要写的一致且借贷平衡。不符抛写盘错误（回滚）。"""
    def fail(what, table):
        raise _WriteError(f"stock entry {docnum}: {what}", ERR_VERIFY,
                          {"kind": "readback_verify", "table": table, "docnum": docnum})

    head = _open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        heads = [r for r in stock_location.rows_where(account_dir, head, "STTRN", "DOCNUM", {docnum})
                 if (r.DOCNUM or "").strip() == docnum]
    finally:
        head.close()
    if len(heads) != 1:
        fail(f"{len(heads)} header rows", "STTRN")
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        rows = [r for r in stock_location.rows_where(account_dir, table, "STCRD", "DOCNUM", {docnum})
                if (r.DOCNUM or "").strip() == docnum]
        signed = sum((_dec(r.XTRNVAL) * (-1 if (r.POSOPR or "").strip() == S.STCRD_POSOPR_ISSUE else 1) for r in rows),
                     Decimal(0))
    finally:
        table.close()
    if len(rows) != line_count or _q2(signed) != _q2(total):
        fail(f"{len(rows)} detail rows worth {signed}, expected {line_count} worth {total}", "STCRD")
    entries = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
    try:
        got = sorted(((r.TRNTYP or "").strip(), (r.ACCNUM or "").strip(), _q2(r.AMOUNT))
                     for r in stock_location.rows_where(account_dir, entries, "GLJNLIT", "VOUCHER", {docnum})
                     if (r.VOUCHER or "").strip() == docnum)
    finally:
        entries.close()
    if got != sorted(posted):
        fail(f"journal lines {got} differ from {sorted(posted)}", "GLJNLIT")
    debit = sum((amount for side, _acc, amount in got if side == S.TRNTYP_DEBIT), Decimal(0))
    credit = sum((amount for side, _acc, amount in got if side != S.TRNTYP_DEBIT), Decimal(0))
    if debit != credit:
        fail(f"journal not balanced {debit} / {credit}", "GLJNLIT")


__all__ = ["DIRECTION", "ERR_ACCOUNT", "ERR_BOOK", "ERR_STOCK_ITEM", "KINDS", "book_row", "create_new_items",
           "new_item_shortages", "write_stock_entry"]
