# -*- coding: utf-8 -*-
"""作废 ERP 写进 Express 的库存单（领用 OU / 调整 JU / 盘点 TK；载荷 8，出入库第一期 B 段 ①，10-25；仓间调拨 RL，多仓闭环 P2）。

照 Express 原生作废的写法（服务器测试账套 ``70EXP\\test`` 实录 OU0000001，开发窗口逐字段比对副本 2b-iv → 2b-after）：在原单上作废，
不写冲销单——

- STTRN 单头留着：``DOCSTAT`` N → C、``TRNVAL`` → 0、``NXTSEQ`` → 空；
- STCRD 明细行打删除标记，``NETVAL`` 改成这一行的货值（Express 作废领用单时如此，SEQNUM 不变）；
- GLJNL 凭证头 ``DOCSTAT`` → C；GLJNLIT 各行 ``AMOUNT`` 改成空（null，不是 0）；
- STLOC 各仓结存、期桶按原单反向回滚（不动日期栏）；STMAS 总结存 ``TOTBAL / TOTVAL`` 加回、``UNITPR`` 随之重算；
- 批次链回到写前（11-24 原生作废实录，70EXP\\test 平均成本 + 69EXP\\NLTTEST 先进先出分仓计价，:func:`_rechain`）：每条被这张单动过的链
  （分仓计价、链记在仓上的是 (存货, 仓) 的 STLOC 链，其余是主档链），这张单是链上最后动过的、且按明细记的写前链推到本单写后与现在的链对得上时，
  链（结存、货值、批号）原样回到本单第一行记的写前值；分仓计价的 LOCVAL 按原单货值反向，主档重抄这个仓的链。不是链尾或对不上（老版本 CC 记的是写后值、
  增加行写前为负记了 0）时，链按差额回、批号若指着本单的批就回写前批号——其余单的明细不动（作废非链尾的单原生怎么重排没有实录）；
- ISRUN 计数器不回退（作废号不复用）；不要原因、不要密码。

调拨 RL 照原生作废（实录 RL0000003，副本 s12-rl3 → s12-rl3v）：单头 DOCSTAT C、NXTSEQ 空；那一对明细只打删除标记（字段不改）；
两仓 STLOC 按原单回滚（不动日期、金额栏）；STMAS 不动、没有凭证；ISRUN 不回退。

只作废 ERP 自己写进去、Express 里没被改过的单：写前按载荷带来的逐行（行号、存货码、仓库码、数量）核原单，对不上回
:data:`ERR_CHANGED` 转人工；原单已作废（DOCSTAT C）当作已完成；原单所在会计期间已关账回 ``PERIOD_LOCKED``。

照写（12-03）：改字段、打删除标记、结存回滚全部记进记录器（``shared_write.Recorder``），一次交 runner 共享写（``dbf_stock.commit``）；
写完读回，不符按撤销日志撤回（撤销 = 写回旧值、取消删除标记）。
"""

from __future__ import annotations

import datetime as _dt
import functools
import re
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import dbf

from . import account_rules
from . import dbf_remarks
from . import dbf_schema as S
from . import fiscal_period
from . import glbal_mark
from . import price_digits
from . import shared_write as W
from . import stock_chain
from . import stock_guard
from . import stock_location
from . import stock_sale
from .consistency import account_company_matches
from .dbf_stock import COUNT, ISSUE, KINDS, _dec, commit
from .dbf_transfer import TRANSFER
from .dbf_writer import (
    ERR_LOCATION,
    DbfWriteResult,
    StepClock,
    _WriteError,
    _error_code,
    _open,
)
from .logger import get_logger

log = get_logger(__name__)

DIRECTION = "stock_void"
ACTION = "void"
ERR_VALIDATION = "PAYLOAD_INVALID"
ERR_ACCOUNT_DIR = "ACCOUNT_DIR_NOT_ALLOWED"
ERR_COMPANY = "ACCOUNT_COMPANY_MISMATCH"
ERR_NOT_FOUND = "VOID_DOCUMENT_NOT_FOUND"
ERR_CHANGED = "VOID_DOCUMENT_CHANGED"
ERR_VERIFY = "READBACK_VERIFY_FAILED"
VOIDED = "C"
TABLES = ("STTRN", "STCRD", "STMAS", "GLJNL", "GLJNLIT")


def _text(rec, name: str) -> str:
    try:
        return str(rec[name] or "").strip()
    except (KeyError, dbf.FieldMissingError):
        return ""


def _validate(payload: Dict[str, Any]) -> Optional[str]:
    if str(payload.get("action") or "") != ACTION:
        return "action is not void"
    if str(payload.get("doctype") or "").strip().upper() not in (*KINDS, TRANSFER):
        return "doctype is not OU / JU / TK / RL"
    if not str(payload.get("docnum") or "").strip():
        return "docnum missing"
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return "items missing"
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict) or _dec(item.get("qty")) == 0:
            return f"line {index} is not valid"
    return None


def _head(account_dir: Path, docnum: str):
    table = _open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        rows = [{"DOCSTAT": _text(r, "DOCSTAT"), "DOCDAT": r["DOCDAT"], "POSOPR": _text(r, "POSOPR")}
                for r in stock_location.rows_where(account_dir, table, "STTRN", "DOCNUM", {docnum}) if _text(r, "DOCNUM") == docnum]
    finally:
        table.close()
    return rows


def _lines(account_dir: Path, docnum: str) -> List[dict]:
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        rows = [{"SEQNUM": _text(r, "SEQNUM"), "STKCOD": _text(r, "STKCOD"), "LOCCOD": _text(r, "LOCCOD"),
                 "POSOPR": _text(r, "POSOPR"), "TRNQTY": _dec(r["TRNQTY"]), "XTRNQTY": _dec(r["XTRNQTY"])}
                for r in stock_location.rows_where(account_dir, table, "STCRD", "DOCNUM", {docnum}) if _text(r, "DOCNUM") == docnum]
    finally:
        table.close()
    return sorted(rows, key=lambda row: int(row["SEQNUM"]) if row["SEQNUM"].isdigit() else 0)


def _differences(lines: List[dict], items: List[dict]) -> List[str]:
    """原单明细与 ERP 写入时的逐行对不对得上：存货码 / 仓库码载荷里有才核，数量一定核（OU 正数、JU / TK 带正负号）。"""
    if len(lines) != len(items):
        return [f"STCRD {len(lines)} rows, expected {len(items)}"]
    out = []
    for seq, (row, item) in enumerate(zip(lines, items), start=1):
        code = str(item.get("code") or "").strip()
        loccod = str(item.get("loccod") or "").strip()
        if code and row["STKCOD"] != code:
            out.append(f"line {seq} STKCOD {row['STKCOD']!r} != {code!r}")
        if loccod and row["LOCCOD"] != loccod:
            out.append(f"line {seq} LOCCOD {row['LOCCOD']!r} != {loccod!r}")
        qty, factor = _dec(item.get("qty")), _dec(item.get("factor")) or Decimal(1)
        # 写入时认不出 Express 包装单位、按 ERP 换算率换成库存单位写的行，TRNQTY 是「数量 × 换算率」（stock_units）
        if row["TRNQTY"] not in (qty, qty * factor):
            out.append(f"line {seq} TRNQTY {row['TRNQTY']} != {item.get('qty')}")
    return out


def _transfer_differences(lines: List[dict], items: List[dict]) -> List[str]:
    """调拨 RL：每一行载荷对原单一对明细（调出 4 在 ``loccod``、调入 3 在另一个仓，同一件品、同数量）。"""
    if len(lines) != 2 * len(items):
        return [f"STCRD {len(lines)} rows, expected {2 * len(items)}"]
    out = []
    for seq, item in enumerate(items, start=1):
        pair = {row["POSOPR"]: row for row in lines if row["SEQNUM"] == str(seq)}
        source, target = pair.get(S.STCRD_POSOPR_TRANSFER_OUT), pair.get(S.STCRD_POSOPR_TRANSFER_IN)
        if not source or not target:
            out.append(f"line {seq} is not a transfer pair")
            continue
        code, loccod = str(item.get("code") or "").strip(), str(item.get("loccod") or "").strip()
        qty, factor = _dec(item.get("qty")), _dec(item.get("factor")) or Decimal(1)
        if code and {source["STKCOD"], target["STKCOD"]} != {code}:
            out.append(f"line {seq} STKCOD {source['STKCOD']!r} != {code!r}")
        if loccod and source["LOCCOD"] != loccod:
            out.append(f"line {seq} LOCCOD {source['LOCCOD']!r} != {loccod!r}")
        if any(row["TRNQTY"] not in (qty, qty * factor) for row in (source, target)):
            out.append(f"line {seq} TRNQTY != {item.get('qty')}")
    return out


def _shortages(account_dir: Path, lines: List[dict], kind: str) -> List[dict]:
    """作废入库 / 盘盈（JU、TK 的正数行）会把结存减回去：照写销货的负库存规则核（``stock_guard.short_of``，验收 10-25）。
    Express 原生作废 JU 时拦不拦还没实录（服务器测试账套第 8 条），先按写入同一口径拦下转人工，不写出 Express 不许的负数；领用 OU 作废是加回去，不核。"""
    if kind == ISSUE:
        return []
    need: Dict[Tuple[str, str], Decimal] = {}
    for row in lines:
        if kind == TRANSFER and row["POSOPR"] != S.STCRD_POSOPR_TRANSFER_IN:
            continue  # 作废调拨：调入仓那一行减回去要核，调出仓是加回去
        if row["XTRNQTY"] > 0:
            key = (row["STKCOD"], row["LOCCOD"] or stock_guard.ALL_LOCATIONS)
            need[key] = need.get(key, Decimal(0)) + row["XTRNQTY"]
    return stock_guard.short_of(account_dir, need, any(row["LOCCOD"] for row in lines))


@S.entry("void_stock_entry", write=True)   # 作废库存单 / 调拨单（ADR-029）
def void_stock_entry(
    payload: Dict[str, Any],
    account_dir: str | Path,
    *,
    selected_dir: str = "",
    expected_company: str = "",
    **_ignored,
) -> DbfWriteResult:
    """作废一张 ERP 写进去的库存单（同 :func:`dbf_stock.write_stock_entry` 的签名与两道账套闸）。"""
    clock = StepClock(DIRECTION)
    problem = _validate(payload)
    if problem:
        return DbfWriteResult(False, error_code=ERR_VALIDATION, error=problem)
    account_dir = Path(account_dir)
    if S.path_ambiguity(account_dir) or S.path_ambiguity(selected_dir) or not S.account_dir_allowed(account_dir, selected_dir):
        return DbfWriteResult(False, error_code=ERR_ACCOUNT_DIR,
                              error=f"write target {account_dir} != selected account dir {selected_dir!r}")
    co_ok, co_reason = account_company_matches(account_dir, expected_company)
    if not co_ok:
        return DbfWriteResult(False, error_code=ERR_COMPANY, error=co_reason)
    docnum = str(payload["docnum"]).strip()
    doctype = str(payload["doctype"]).strip().upper()
    heads = _head(account_dir, docnum)
    if len(heads) != 1:
        return DbfWriteResult(False, error_code=ERR_NOT_FOUND, error=f"{docnum}: {len(heads)} STTRN rows")
    head = heads[0]
    if head["DOCSTAT"] == VOIDED:
        return DbfWriteResult(True, docnum=docnum, notes={"already_voided": True})
    if payload.get("respect_period_lock") and head["DOCDAT"] and fiscal_period.locked(account_dir, head["DOCDAT"]):
        return DbfWriteResult(False, error_code=fiscal_period.ERR_PERIOD_LOCKED,
                              error=f"accounting period of {head['DOCDAT']} is locked in Express")
    transfer = doctype == TRANSFER
    kind = TRANSFER if transfer else KINDS[doctype]
    wanted = (S.STCRD_POSOPR_TRANSFER_OUT if transfer else S.STCRD_POSOPR_ISSUE if kind == ISSUE
              else S.STCRD_POSOPR_COUNT if doctype == COUNT else S.STCRD_POSOPR_ADJUST)
    lines = _lines(account_dir, docnum)
    differ = (_transfer_differences if transfer else _differences)(lines, payload["items"])
    if head["POSOPR"] != wanted:
        differ.insert(0, f"STTRN POSOPR {head['POSOPR']!r} != {wanted!r}")
    if differ:
        return DbfWriteResult(False, error_code=ERR_CHANGED, error=f"{docnum} changed in Express: " + "; ".join(differ[:5]))
    short = _shortages(account_dir, lines, kind)
    if short:
        return stock_guard.refusal(account_dir, short)
    has_stloc = stock_location._file(account_dir, stock_location.TABLE) is not None
    # 行附加说明（按台号码）：原生作废领用 / 调整等给行说明打删除标记，调拨 RL 保留（S 盘副本统计 157 留 : 5 删，11-02）
    remarks = () if transfer or not dbf_remarks.has_line_remarks(account_dir, docnum) else (dbf_remarks.TABLE,)
    clock.lap("checks")
    recorder = W.Recorder(account_dir)
    try:
        with W.recording(recorder):
            chains_before = _chains_now(account_dir, docnum, transfer)
            moves, chain_rows = _void_lines(account_dir, docnum, kind, recorder)
            if not transfer:  # 调拨不改全仓结存（STMAS 不动），也没有凭证；调入补回负结存记过差额的，总货值退回差额（12-27 真机 RLb r4）
                _restore_masters(account_dir, moves, recorder)
            else:
                refilled: Dict[str, Decimal] = {}
                for item in moves:
                    refilled[item.stkcod] = refilled.get(item.stkcod, Decimal(0)) + item.value
                for code, change in refilled.items():
                    if change:
                        stock_sale.move_stmas(account_dir, code, 0, -change, rec=recorder)
            _void_head(account_dir, docnum, recorder)
            if remarks:
                dbf_remarks.void(account_dir, docnum, rec=recorder)
            expected = {}
            if has_stloc and moves:
                back = [_transfer_back(item) if transfer else stock_location.revert(item) for item in moves]
                try:
                    expected, _notes = stock_location.apply(account_dir, back, rec=recorder)
                except stock_location.LocationError as exc:
                    raise _WriteError(str(exc), ERR_LOCATION) from exc
            voided = {row["RECNO"] for row in chain_rows} | _line_recnos(account_dir, docnum)
            chain_expected, recosted, more = _rechain(account_dir, docnum, transfer, chain_rows, chains_before, recorder, voided)
            expected.update(more)
            _void_journal(account_dir, docnum, recorder, recosted)   # 调拨多半没有凭证：什么都不动
            clock.lap("plan")
    except Exception as exc:  # 记录阶段失败：一个字节没写
        clock.lap("failed_step")
        clock.log(docnum, "not_written")
        log.exception("stock entry void plan failed, nothing written")
        return DbfWriteResult(False, error_code=_error_code(exc), error=str(exc),
                              evidence=exc.evidence if isinstance(exc, _WriteError) else None)

    def verify(applied) -> None:
        clock.lap("write")
        _verify(account_dir, docnum)
        if remarks and dbf_remarks.has_line_remarks(account_dir, docnum):
            raise _WriteError(f"{docnum}: line remarks still live after void", ERR_VERIFY)
        if expected:
            try:
                stock_location.verify(account_dir, expected)
            except stock_location.LocationVerifyError as exc:
                raise _WriteError(str(exc), ERR_VERIFY, exc.evidence) from exc
        problems = stock_chain.verify(account_dir, chain_expected)
        if problems:
            raise _WriteError(f"void {docnum}: " + "; ".join(problems[:3]), ERR_VERIFY,
                              {"kind": "readback_verify", "table": "STLOC", "docnum": docnum})
        clock.lap("verify")

    failed, checked = commit(recorder, verify, clock, docnum, "stock entry void")
    if failed is not None:
        return failed
    clock.log(docnum, "voided")
    return DbfWriteResult(True, docnum=docnum, notes=checked or None)


def _line_recnos(account_dir: Path, docnum: str) -> set:
    """这张单还算数的明细行号（0 起，同 ``dbf.recno``）：作废记进记录器后盘上仍是活行，读剩余链时要当作已删。"""
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        return {dbf.recno(r) for r in stock_location.rows_where(account_dir, table, "STCRD", "DOCNUM", {docnum}) if _text(r, "DOCNUM") == docnum}
    finally:
        table.close()


def _transfer_back(item: stock_location.Move) -> stock_location.Move:
    """调拨那一行在 STLOC 上的反向（不动日期、金额栏，同原生作废 RL）。"""
    if item.kind == stock_location.KIND_TRANSFER_COSTED:
        return stock_location.Move(item.stkcod, item.loccod, -item.qty, -item.value, item.docdat, stock_location.KIND_VOID)
    return stock_location.Move(item.stkcod, item.loccod, -item.qty, Decimal(0), item.docdat, stock_location.KIND_TRANSFER)


def _void_lines(account_dir: Path, docnum: str, kind: str, recorder: W.Recorder) -> Tuple[List[stock_location.Move], List[dict]]:
    """明细行打删除标记（NETVAL 记这一行的货值；调拨只打标记、字段不改），回原单的库存变动，以及各行记的写前链（回链用）。"""
    move_kind = stock_location.KIND_ISSUE if kind == ISSUE else stock_location.KIND_ADJUST
    moves = []
    chain_rows = []
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        fields_present = {name.upper() for name in table.field_names}
        for rec in stock_location.rows_where(account_dir, table, "STCRD", "DOCNUM", {docnum}):
            if _text(rec, "DOCNUM") != docnum:
                continue
            row = {name: rec[name] for name in ("STKCOD", "LOCCOD", "XTRNQTY", "XTRNVAL", "TRNVAL", "DOCDAT")}
            if "VALCHG" in fields_present:
                # 这一行补回负结存时记过差额（12-26）：它进存货的是「货值 + 差额」，作废也退这么多（``stock_location.move`` 认这一栏）。
                # Express 自己作废这种单的样本没有，按「作废后等于写之前」做
                row["VALCHG"] = rec["VALCHG"]
            chained = {"MREMBAL", "MREMVAL", "MLOTNUM"} <= fields_present
            if chained:
                chain_rows.append({"STKCOD": _text(rec, "STKCOD"), "LOCCOD": _text(rec, "LOCCOD"), "POSOPR": _text(rec, "POSOPR"),
                                   "SEQNUM": _text(rec, "SEQNUM"), "DOCDAT": row["DOCDAT"],
                                   "MREMBAL": _dec(rec["MREMBAL"]), "MREMVAL": _dec(rec["MREMVAL"]),
                                   "MLOTNUM": str(rec["MLOTNUM"] or "").rstrip(), "RECNO": dbf.recno(rec),
                                   "RDOCNUM": _text(rec, "RDOCNUM") if "RDOCNUM" in fields_present else ""})
            if kind == TRANSFER:
                sign = -1 if _text(rec, "POSOPR") == S.STCRD_POSOPR_TRANSFER_OUT else 1
                # 分仓计价账套的调拨带金额：作废时期桶金额一并回滚（不动日期栏，同作废其他单）
                value = sign * _dec(row["XTRNVAL"]) + _dec(row.get("VALCHG"))
                moves.append(stock_location.Move(_text(rec, "STKCOD"), _text(rec, "LOCCOD"), sign * _dec(row["XTRNQTY"]),
                                                 value, row["DOCDAT"],
                                                 stock_location.KIND_TRANSFER_COSTED if _dec(row["XTRNVAL"]) or _dec(row.get("VALCHG"))
                                                 else stock_location.KIND_TRANSFER))
            else:
                moves.append(stock_location.move(row, move_kind))
                recorder.swap("STCRD", W.recno(rec), {"NETVAL": (rec["NETVAL"], float(_dec(row["TRNVAL"])))})
            if chained:
                chain_rows[-1].update({"qty": moves[-1].qty, "value": moves[-1].value})
            recorder.delete("STCRD", W.recno(rec))
    finally:
        table.close()
    return moves, chain_rows


def _own_lot(head: str, docnum: str) -> bool:
    """批号（日期 8 + 动作 1 + 单号 12 + 行号 3，``stock_costing.lot_number``）是不是这张单的批。"""
    raw, _marked = stock_chain.unmark(head)
    return len(raw) >= 21 and raw[9:21].strip() == docnum


def _links_purchase(head: str, rdocnum: str) -> bool:
    """行上批号是不是 RDOCNUM 挂的那一批（日期 8 + 动作 1 + 单号行号；11-28 前的 CC 盘盈行这样记）。"""
    return bool(rdocnum) and head[9:].replace(" ", "") == rdocnum.replace(" ", "")


def _chain_keys(account_dir: Path, transfer: bool, rows: List[dict]):
    """这张单动过的链：分仓计价、这个仓记着链的是 (存货, 仓)，其余（不分仓计价）是主档链 (存货, None)；不分仓计价的调拨不动链。"""
    main = account_rules.main_location(account_dir)
    by_place = stock_chain.applies(account_dir)
    if transfer and not by_place:
        return []
    places = []
    for row in rows:
        key = (row["STKCOD"], row["LOCCOD"] or main)
        if key not in places:
            places.append(key)
    if not by_place:
        return list(dict.fromkeys((code, None) for code, _loc in places))
    kept = stock_chain.read(account_dir, places)
    # 这个仓没记着链的（老账套部分存货，链在主档上，``stock_chain.Chain.kept``）照写入时一样走主档链
    return list(dict.fromkeys(key if kept[key].kept else (key[0], None) for key in places))


def _chains_now(account_dir: Path, docnum: str, transfer: bool) -> Dict:
    """作废前各条链此刻的值（STLOC 的仓链 / 主档链）。"""
    rows = []
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        rows = [{"STKCOD": _text(r, "STKCOD"), "LOCCOD": _text(r, "LOCCOD")} for r in stock_location.rows_where(account_dir, table, "STCRD", "DOCNUM", {docnum}) if _text(r, "DOCNUM") == docnum]
    finally:
        table.close()
    keys = _chain_keys(account_dir, transfer, rows)
    place = stock_chain.read(account_dir, [key for key in keys if key[1] is not None])
    out = {key: place[key] for key in keys if key[1] is not None}
    codes = {key[0] for key in keys if key[1] is None}
    if codes:
        master = _open(account_dir, "STMAS", dbf.READ_ONLY)
        try:
            if not {"MLOTNUM", "MREMBAL", "MREMVAL"} <= {name.upper() for name in master.field_names}:
                codes = set()  # 老表没有批次栏：不回链（照旧只回结存）
            for rec in stock_location.rows_where(account_dir, master, "STMAS", "STKCOD", codes):
                code = _text(rec, "STKCOD")
                if code in codes and (code, None) not in out:
                    head, marked = stock_chain.unmark(str(rec["MLOTNUM"] or ""))
                    out[(code, None)] = stock_chain.Chain(head, _dec(rec["MREMBAL"]), _dec(rec["MREMVAL"]), marked)
        finally:
            master.close()
    return out


def _chain_rows(account_dir: Path, keys, voided=frozenset()) -> Dict:
    """作废后这几条链上剩下的明细（本单的行此时已打删除标记），一次扫描：各链 → [(排序键, 动作, 单号, 行号, 日期, 库存数量)]。
    排序照原生当天重算（日期 → ``stock_chain.order_of``）。``voided``：本单要打删除标记的行号（0 起；记录器里还没落盘，当作已删）。"""
    main = account_rules.main_location(account_dir)
    codes = {key[0] for key in keys}
    out: Dict = {key: [] for key in keys}
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        fields_present = {name.upper() for name in table.field_names}
        for rec in stock_location.rows_where(account_dir, table, "STCRD", "STKCOD", codes):
            code = _text(rec, "STKCOD")
            if code not in codes or not rec["DOCDAT"] or dbf.recno(rec) in voided:
                continue
            loc = _text(rec, "LOCCOD") or main
            entry = ((rec["DOCDAT"], stock_chain.order_of(rec["POSOPR"], rec["DOCNUM"], rec["SEQNUM"])), _text(rec, "POSOPR"),
                     _text(rec, "DOCNUM"), str(rec["SEQNUM"] or "").strip(), rec["DOCDAT"], _dec(rec["XTRNQTY"]),
                     dbf.recno(rec), str(rec["MLOTNUM"] or "").strip() if "MLOTNUM" in fields_present else "")
            for key in ((code, loc), (code, None)):
                if key in out:
                    out[key].append(entry)
    finally:
        table.close()
    return out


def _later_rows(remaining: list, first: dict, docnum: str) -> bool:
    """这条链上还有没有排在本单第一行之后的明细（别的单）。"""
    mine = (first["DOCDAT"], stock_chain.order_of(first["POSOPR"], docnum, first["SEQNUM"]))
    return any(entry[0] > mine for entry in remaining)


def _written_late(remaining: list, rows: List[dict], docnum: str) -> bool:
    """写这张单时，账上已经有排在它后面的明细（记录号比它小、次序比它晚）。"""
    mine = max((row["DOCDAT"], stock_chain.order_of(row["POSOPR"], docnum, row["SEQNUM"])) for row in rows if row["DOCDAT"]) \
        if any(row["DOCDAT"] for row in rows) else None
    written = min(row["RECNO"] for row in rows)
    return mine is not None and any(entry[0] > mine and entry[6] < written for entry in remaining)


def _previous_lot(remaining: list, before_recno: int) -> str:
    """写这张单之前这条链的链头：库存卡上排在本单第一行之前（按写入顺序，记录号）最后一条说得清链头的行——进货类的正数行就是它
    自己的新批（批号 = 日期 + 动作 + 单号 + 行号，``stock_costing.lot_number``；CC 与原生写入时新批都成为链头，不论单据日），
    其余记了批号的行记的是它写前的链头（减少不换链头），没记批号的行（盘点的减少行、老版本 CC 的行）跳过。都没有回空。
    用于行上记的批号不是写前指针的作废（调入行记自己的新批，原生 RL2300610；盘盈行记挂靠的进货批）。
    仓链也认盘盈行：原生与 12-23 起的 CC 盘盈都成为仓链新的一批（更早的 CC 没动仓链，正式站点没有这种单）。"""
    for entry in sorted((e for e in remaining if e[6] < before_recno), key=lambda e: e[6], reverse=True):
        _order, posopr, docnum, seq, day, qty, _recno, recorded = entry
        if posopr in stock_chain.RECEIPT_POSOPR and qty > 0 and day:
            try:
                seq_text = S.seqnum_text(int(seq))
            except ValueError:
                seq_text = f"{seq:>3}"
            return f"{day:%Y%m%d}{posopr}{docnum:<12}{seq_text}"
        if recorded and recorded != stock_chain.EMPTY_HEAD:
            return stock_chain.unmark(recorded)[0]
        if recorded == stock_chain.EMPTY_HEAD:
            return stock_chain.EMPTY_HEAD
    return ""


def _lot_size(remaining: list, head: str) -> Decimal:
    """库存卡上 ``head`` 这一批进来时的数量；找不到（上一年度的批）当成不限。"""
    for _order, posopr, docnum, seq, day, qty, _recno, _recorded in remaining:
        if posopr in stock_chain.RECEIPT_POSOPR and stock_chain.lot_id(day, posopr, docnum, seq) == head:
            return qty
    return Decimal("Infinity")


def _count_moved_place(account_dir: Path, key, now: stock_chain.Chain, chain_rows: List[dict], remaining: list, docnum: str,
                       method: str) -> bool:
    """盘点写入时动没动这个仓的链。12-23 起照原生动（``dbf_stock`` 走 ``stock_costing``）；以前的 CC 只动仓结存、期货值与主档，
    仓链三栏和 LOCVAL 都没动，作废也就不回它们。

    盘亏行一看便知：新写法照原生记 ``;``，旧写法记 ``:``。只有盘盈的单：平均成本的新写法把链头换成本单的批，之后的行又会记下它；
    先进先出的当前批两种写法都不动，看 LOCVAL——旧写法没加，正好比这个仓的期初加各期货值少本单这一笔。"""
    counts = [row for row in chain_rows if row["POSOPR"] in (S.STCRD_POSOPR_COUNT, S.STCRD_POSOPR_COUNT_LOSS)]
    if any(row["POSOPR"] == S.STCRD_POSOPR_COUNT_LOSS for row in counts):
        return True
    if any(row["qty"] < 0 for row in counts):
        return False
    if _own_lot(now.head, docnum) or any(_own_lot(entry[7], docnum) for entry in remaining if entry[7]):
        return True
    if method != stock_chain.FIFO:
        return False
    main = account_rules.main_location(account_dir)
    value = sum((row["value"] for row in counts if (row["STKCOD"], row["LOCCOD"] or main) == key), Decimal(0))
    return not value or abs(_place_value_gap(account_dir, key) + value) > Decimal("0.01")


def _place_value_gap(account_dir: Path, key) -> Decimal:
    """这个仓的 LOCVAL 减去「期初 + 各期货值」（原生两边相等）。没有这一行回 0。"""
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    if table is None:
        return Decimal(0)
    try:
        names = [name for name in (field.upper() for field in table.field_names) if name == "BEGVAL" or re.fullmatch(r"VAL\d+(NY)?", name)]
        for rec in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {key[0]}):
            if (_text(rec, "STKCOD"), _text(rec, "LOCCOD")) == key:
                return _dec(rec["LOCVAL"]) - sum((_dec(rec[name]) for name in names), Decimal(0))
    finally:
        table.close()
    return Decimal(0)


def _value_back(account_dir: Path, key, now: stock_chain.Chain, first: dict, qty: Decimal, value: Decimal, average: bool, told: bool,
                back: str, cards: stock_chain.Cards, late: bool = False) -> Decimal:
    """按差额回写时链上的货值。多数是减去本单的货值，两种不是（12-24）：

    - 平均成本，这张进货把负结存补了回来：写入时按它的单价重定过货值（``stock_chain.put``），相减得不回去；行上记着写前的货值。
    - 先进先出的减少行，写它时账上已有排在它后面的行（``late``：补录以前日期、插在当天中间）：此刻的链是按当前批自己的单价扣的，行上记的是
      它排到那天的成本，两者不是一个数。按写入先后正常录的，行上记的就是扣掉的。"""
    if average:
        return first["MREMVAL"] if qty > 0 and told and now.bal >= 0 > now.bal - qty else now.val - value
    taken = _taken_from(account_dir, key, now, -qty, cards) if late and qty < 0 and back == now.head and now.head else None
    return now.val - value if taken is None else now.val + taken


def _taken_from(account_dir: Path, key, now: stock_chain.Chain, qty: Decimal, cards: stock_chain.Cards) -> Optional[Decimal]:
    """先进先出：从此刻的当前批往回数 ``qty`` 个，写入时各批按自己的单价一共扣了多少：先是当前批已出掉的，再是它前面的各批。说不出来回 None。"""
    main = account_rules.main_location(account_dir)
    lots = sorted((row for row in cards.receipts({key[0]})[key[0]] if stock_chain._here(row, key[1], main) and row.head <= now.head),
                  key=lambda row: row.head, reverse=True)
    if not lots or lots[0].head != now.head:
        return None
    lots = [lot for lot in lots if lot.number <= lots[0].number]  # 当前批定下之后才补录的、日期更早的进货：先进先出不回头出它（同 ``fifo_cards``）
    total, need = Decimal(0), qty
    for at, lot in enumerate(lots):
        part = min(need, max(lot.qty - (now.bal if at == 0 else 0), Decimal(0)))
        total, need = total + (part * lot.price).quantize(Decimal("0.01"), ROUND_HALF_UP), need - part
        if need <= 0:
            return total
    return None


def _same_chain(one: stock_chain.Chain, other: stock_chain.Chain) -> bool:
    return abs(one.bal - other.bal) <= Decimal("0.0001") and abs(one.val - other.val) <= Decimal("0.01")


def _replay(account_dir: Path, key, start: stock_chain.Chain, rows: List[dict], docnum: str, method: str,
            cards: stock_chain.Cards) -> stock_chain.Chain:
    """从本单第一行记的写前链起，照现行写法（``stock_chain.take`` / ``put``）把本单各行再走一遍。减少行的货值用行上记的。"""
    chain, lots = stock_chain.fifo_cards(account_dir, {key: start}, cards=cards)[key] if method == stock_chain.FIFO else (start, [])
    lots = [lot for lot in lots if not _own_lot(lot.head, docnum)]
    for row in rows:
        if row["qty"] > 0:
            head = stock_chain.lot_id(row["DOCDAT"], row["POSOPR"], docnum, row["SEQNUM"]) if row["DOCDAT"] else ""
            chain, lots = stock_chain.put(chain, row["qty"], row["value"], head, method=method, digits=cards.digits, lots=lots)
        else:
            before = chain
            _value, chain, lots = stock_chain.take(chain, -row["qty"], method=method, digits=cards.digits, lots=lots)
            if method == stock_chain.AVERAGE:
                chain = replace(chain, val=before.val + row["value"])
    return chain


def _rechain(account_dir: Path, docnum: str, transfer: bool, chain_rows: List[dict], before: Dict, recorder: W.Recorder,
             voided=frozenset()) -> Dict:
    """批次链回写前（见模块说明）→ (仓链读回要核的值, 后面旧单退回成本时改到的分录行, 各仓结存读回要核的值里跟着变的)。

    这条链上本单后面还有别的行时，那些旧行的成本与凭证跟着退回（``stock_recost.replay_without``，12-26：Express 作废补录的单就是这样），
    链停在重走完的样子；走不出来的链照旧按差额回、回执记一条。"""
    if not before:
        return {}, [], {}
    from . import stock_costing, stock_recost
    recost: Dict = {}       # 链 → 重走的结果
    plain: Dict = {}        # 链 → 不重走时照旧算出来的链（旧凭证改不了时退回它）
    solvers: Dict = {}      # 链 → 带着别的仓连带来的调入行新货值再走一遍
    digits = price_digits.places(account_dir)
    main = account_rules.main_location(account_dir)
    by_place = stock_chain.applies(account_dir)
    after: Dict = {}
    values: Dict = {}
    master_from: Dict[str, Any] = {}
    remaining = _chain_rows(account_dir, list(before), voided)
    methods = stock_chain.methods(account_dir, {key[0] for key in before})
    cards = stock_chain.Cards(account_dir)  # 重放各条链共用的库存卡：同一件存货只读一次
    # 主档链只回没记着仓链的那些行（记着仓链的行写入时是把主档设成仓链、不按差额动主档）；先回主档、再让仓链抄主档，
    # 同一件存货既有记链的仓又有没记链的仓（老账套部分存货）时，主档最后跟仓链走，与写入时一致
    for key, now in sorted(before.items(), key=lambda item: item[0][1] is not None):
        # 旧写法的盘点写入时不动仓链（只动仓结存与主档），作废也不回仓链，主档由 _restore_masters 按差额回；新写法同其他单（12-23）
        counted = key[1] is not None and _count_moved_place(account_dir, key, now, chain_rows, remaining[key], docnum, methods[key[0]])
        rows = [row for row in chain_rows if row["STKCOD"] == key[0]
                and ((row["STKCOD"], row["LOCCOD"] or main) not in before if key[1] is None
                     else (row["LOCCOD"] or main) == key[1] and (counted or row["POSOPR"] != S.STCRD_POSOPR_COUNT))]
        if not rows:
            if key[1] is not None and any(row["STKCOD"] == key[0] and (row["LOCCOD"] or main) == key[1] for row in chain_rows):
                master_from[key[0]] = now  # 只有盘点行：仓链没动，主档重抄它（盘盈写入时把主档批号换成了本单的批）
            continue
        rows.sort(key=lambda row: (row["DOCDAT"] or _dt.date.min, stock_chain.order_of(row["POSOPR"], docnum, row["SEQNUM"])))
        first = rows[0]
        head, marked = stock_chain.unmark(first["MLOTNUM"])
        start = stock_chain.Chain("" if head == stock_chain.EMPTY_HEAD else head, first["MREMBAL"], first["MREMVAL"], marked)
        qty = sum((row["qty"] for row in rows), Decimal(0))
        value = sum((row["value"] for row in rows), Decimal(0))
        replay = start
        for row in rows:
            if key[1] is not None:
                replay = stock_chain.moved(replay, row["qty"], row["value"], "x" if row["qty"] > 0 else "")
            else:
                replay = replace(replay, bal=replay.bal + row["qty"], val=replay.val + row["value"])
        fits = _same_chain(replay, now)
        if not fits and not _own_lot(head, docnum):  # 行上记的是本单自己的批时（空仓调入的第一批）说不出写前的链，走下面按差额回
            fits = _same_chain(_replay(account_dir, key, start, rows, docnum, methods[key[0]], cards), now)
        # 行上记的批号不是写前指针的两种：调入行记的是本单自己的新批；11-28 前的 CC 盘盈行记的是挂靠的进货批（= RDOCNUM）。写入时链头
        # 没换成本单的批就不动；换了就按库存卡写入顺序找本单之前的链头（_previous_lot）。原生盘盈行记的是写前指针、挂靠批只在 RDOCNUM
        # （11-28 70EXP\\test 原生 TK0000002 与其作废：主档回到行上记的批号），与其他行一样原样回写
        # 旧版 CC 盘盈行挂不上进货批时批号是空的，同样不是写前指针（写入时主档已换成本单的批），也走找回（11-28 101 本回放 T7HENG15）
        # 行上的批号带「负」标记的就是写前指针（卖超后盘盈：写前链头是「-」+ 最近进货那一批，去掉标记恰好等于挂靠批），不算旧版行
        legacy_gain = first["POSOPR"] == S.STCRD_POSOPR_COUNT and first["qty"] > 0 and not marked \
            and (not head or _links_purchase(head, first["RDOCNUM"]))
        linked = legacy_gain or _own_lot(head, docnum)
        if fits and first["DOCDAT"] and not _later_rows(remaining[key], first, docnum):
            new = replace(start, head=head)  # 原样回到写前：空链时原生记 B/F（11-24 NLTTEST 实录），照行上记的写回
            if linked:  # 写入时链头没换成本单的批（先进先出账套指着仍有剩余的最早一批）就不动；换了才回之前那一批
                # 库存卡上往前找不到（清过卡的账套）时，退回盘盈行挂靠的那一批（多是写前的链头），再没有才 B/F
                new = replace(new, head=now.head, marked=now.marked) if not _own_lot(now.head, docnum) else \
                    replace(new, head=_previous_lot(remaining[key], min(row["RECNO"] for row in rows))
                            or (head if head and not _own_lot(head, docnum) else stock_chain.EMPTY_HEAD), marked=False)
            elif not head:  # 行上没记批号（盘点的减少行、老版本 CC 的行）：写入时没动批号，作废也不动，留着现在的
                new = replace(new, head=now.head, marked=now.marked)
        else:
            back = now.head
            if _own_lot(now.head, docnum):  # 批号指着本单的批：回行上记的写前批号；行上记的不是写前指针就找之前最近的一批
                back = head if head and not linked else \
                    (_previous_lot(remaining[key], min(row["RECNO"] for row in rows)) or stock_chain.EMPTY_HEAD)
            # 回到行上记的写前批号时，「负」标记也照行上的回（链仍不为正时）
            average, left = methods[key[0]] == stock_chain.AVERAGE, now.bal - qty
            # 补录以前日期的单，行上记的是那天的链，不是写前的：标记只能按结存推
            told = abs(max(first["MREMBAL"], Decimal(0)) - max(left, Decimal(0))) <= Decimal("0.0001")
            new = replace(now, bal=left, val=_value_back(account_dir, key, now, first, qty, value, average, told, back, cards, _written_late(remaining[key], rows, docnum)),
                          head=back,
                          marked=now.marked if back == now.head else marked and back == head and left <= 0 or average and not told and left < 0)
            if methods[key[0]] == stock_chain.FIFO and new.bal != now.bal:
                if qty > 0 and back == now.head and now.bal <= _lot_size(remaining[key], now.head):
                    new = now  # 先进先出：增加的行没动当前批，作废也不动（结存比这一批还大 = 12-23 前的 CC 把别的批并了进来，照旧减）
                elif new.bal <= 0:
                    new = replace(new, bal=Decimal(0), val=Decimal(0))  # 当前批就是本单这一批：回到之前那一批出完的样子
        # 先进先出：这一批进来时补过前面卖超的出库，后面没有别的行也要重走，把那几张退回去。没补过的两种不用：前面还有批在用（写前有
        # 结存），或它就是第一批、整批都在（行上记自己这一批的整批，或手工存的 B/F、0）
        covered = methods[key[0]] == stock_chain.FIFO and any(
            row["qty"] > 0 and row["MREMBAL"] <= 0 and stock_chain.unmark(row["MLOTNUM"])[0] not in ("", stock_chain.EMPTY_HEAD)
            or row["qty"] > row["MREMBAL"] > 0 and _own_lot(row["MLOTNUM"], docnum) for row in rows)
        if first["DOCDAT"] and (covered or _later_rows(remaining[key], first, docnum)):
            solve = functools.partial(stock_recost.replay_without, account_dir, cards, key, {row["RECNO"] + 1 for row in rows}, first["DOCDAT"],
                                      method=methods[key[0]], digits=digits, standard=stock_costing.standard_cost(account_dir, key[0]),
                                      now=now, cascade=True)
            try:
                result = solve()
            except stock_recost.Left as left:
                log.warning("void %s: cost chain of %s not replayed from %s: %s", docnum, key[0], first["DOCDAT"], left)
                stock_recost.note_left(recorder, key[0], first["DOCDAT"], left.why)
                result = None
            if result is not None and any(value for _day, _loc, value in result.worth) \
                    and stock_location._file(account_dir, stock_location.TABLE) is not None:
                # 旧行的货值变动要记进它自己那一期的各仓货值，记不了（日期不在会计日历里）就不重算
                calendar = fiscal_period.load(account_dir)
                if calendar is None or any(value and calendar.locate(day) is None for day, _loc, value in result.worth):
                    stock_recost.note_left(recorder, key[0], first["DOCDAT"], stock_recost.WHY_PERIOD)
                    result = None
            if result is not None:
                recost[key], plain[key], solvers[key] = result, new, lambda values, _since, solve=solve: solve(values=values)
                new = replace(new, head=result.end.head, bal=result.end.bal, val=result.end.val, marked=result.end.marked)
        if legacy_gain:  # 已知限制（11-28）：旧版行没记写前指针，主档批号按库存卡写入顺序推（清过卡回 B/F），结存货值不受影响
            log.info("旧版盘盈行 · 作废 %s · 存货 %s · 仓 %s · 行上批号 %r · 主档批号按写入顺序回到 %r",
                     docnum, key[0], key[1] or "-", first["MLOTNUM"], stock_chain.stored_head(new))
        if key[1] is not None:
            after[key] = new
            values[key] = -value
            master_from[key[0]] = new  # 主档抄这个仓的链（写入时同样抄最后写的那个仓）
        else:
            master_from[key[0]] = new
    if transfer:  # 调拨动两个仓的链，主档抄哪个仓与写入时同一条规则（原生作废 RL2300611：主档回到调出仓的链）；
        # 只在它是这件存货最后写的单时这样，之后还有别的单的没有原生样本，照旧
        for row in chain_rows:
            into = (row["STKCOD"], row["LOCCOD"] or main)
            if row["POSOPR"] != S.STCRD_POSOPR_TRANSFER_IN or into not in after:
                continue
            for other in chain_rows:
                out = (other["STKCOD"], other["LOCCOD"] or main)
                if other["POSOPR"] == S.STCRD_POSOPR_TRANSFER_OUT and other["SEQNUM"] == row["SEQNUM"] and out in after \
                        and not any(entry[6] > row["RECNO"] for key in (out, into) for entry in remaining[key]):
                    master_from[row["STKCOD"]] = stock_chain.master_place(after[out], after[into])
    entries: List[dict] = []
    worth: Dict[str, Decimal] = {}
    more: Dict = {}
    planned = None
    tied: set = set()         # 有跨仓连带的存货：它的几条链要么都退回、要么都不动
    told_codes: set = set()
    carried: set = set()      # 连带进来的调入仓的链（本单没动过它）

    def give_up(key, why, said=False) -> None:
        """这条链不重走：照旧按差额回（连带进来的调入仓的链就不动），回执记一条。"""
        if not said:
            stock_recost.note_left(recorder, key[0], chain_rows[0]["DOCDAT"], why)
        if key in carried:
            after.pop(key, None)
        elif key in after:
            after[key] = plain[key]
        if key not in carried and master_from.get(key[0]) is not None and _same_chain(
                master_from[key[0]], replace(plain[key], head=recost[key].end.head, bal=recost[key].end.bal, val=recost[key].end.val,
                                             marked=recost[key].end.marked)):
            master_from[key[0]] = plain[key]
        del recost[key]

    # 跨仓连带（12-26 真机 6c、12-27 真机 W3 的反向）：退回成本时窗口里调拨的调出行变了，同一张单的调入行跟着改，调入仓那条链接着重走，
    # 再调出去的继续往下带。有一处接不上：这件货带着调拨的链都照旧按差额回
    def onward(target):
        chain = stock_chain.read(account_dir, {target}).get(target) if target[1] else None
        if chain is None or not chain.kept or target in before:
            raise stock_recost.Left(stock_recost.WHY_KIND, "transfer into a warehouse that cannot be replayed")
        plain[target] = chain
        return lambda values, since: stock_recost.replay_changed(
            account_dir, cards, target, values, since, method=methods[target[0]], digits=digits,
            standard=stock_costing.standard_cost(account_dir, target[0]), now=chain)

    for code in dict.fromkeys(key[0] for key, result in recost.items() if result.transfers):
        first = {key: result for key, result in recost.items() if key[0] == code}
        try:
            found = stock_recost.carry(first, {key: solvers[key] for key in first}, onward)
            if stock_location._file(account_dir, stock_location.TABLE) is not None:
                calendar = fiscal_period.load(account_dir)
                if any(value and (calendar is None or calendar.locate(day) is None) for result in found.values() for day, _loc, value in result.worth):
                    raise stock_recost.Left(stock_recost.WHY_PERIOD, code)
        except stock_recost.Left as left:
            log.warning("void %s: cost chain of %s not replayed: %s", docnum, code, left)
            for at, key in enumerate([key for key, result in first.items() if result.transfers]):
                give_up(key, left.why, said=at > 0)
            continue
        tied.add(code)
        for key, result in found.items():
            if key in first and result is not first[key] and _same_chain(master_from[code], after[key]):   # 主档抄的就是这条链
                master_from[code] = replace(after[key], head=result.end.head, bal=result.end.bal, val=result.end.val, marked=result.end.marked)
            after[key] = replace(plain[key], head=result.end.head, bal=result.end.bal, val=result.end.val, marked=result.end.marked)
            recost[key] = result
            if key not in first:
                carried.add(key)
    while recost:   # 旧凭证找不到该改的行：用到那张凭证的链照旧按差额回，其余照算
        try:
            groups = stock_recost.groups(account_dir, {key[0] for key in recost})
            accounts = {key[0]: stock_sale.stock_accounts(account_dir, groups.get(key[0], "")) for key in recost}
            planned = stock_recost.journal_plan(account_dir, recost, accounts, account_rules.default_account(account_dir, "ACCNUM04"))
            break
        except (stock_recost.Left, stock_sale.StockItemNotFound) as left:
            voucher = getattr(left, "voucher", "")
            dropped = [key for key, result in recost.items() if not voucher or voucher in stock_recost.vouchers_of(result)]
            dropped += [key for key in recost if key not in dropped and key[0] in tied and key[0] in {gone[0] for gone in dropped}]
            for key in dropped:
                log.warning("void %s: cost chain of %s not replayed: %s", docnum, key[0], left)
                give_up(key, getattr(left, "why", stock_recost.WHY_VOUCHER), said=key[0] in tied and key[0] in told_codes)
                told_codes.add(key[0])
    if recost:
        entries = stock_recost.journal_record(account_dir, planned, rec=recorder)
        stock_recost.record_cards(recost, rec=recorder)
        moves = []
        for key, result in recost.items():
            moved = sum((value for _day, _loc, value in result.worth), Decimal(0))
            worth[key[0]] = worth.get(key[0], Decimal(0)) + moved
            if key[1] is not None:
                values[key] = values.get(key, Decimal(0)) + moved
            moves += [stock_location.Move(key[0], loc or main, Decimal(0), value, day, stock_location.KIND_VOID)
                      for day, loc, value in result.worth if value]
        if moves and stock_location._file(account_dir, stock_location.TABLE) is not None:
            more, _notes = stock_location.apply(account_dir, moves, rec=recorder)
        stock_recost.note_done(recorder, recost)
    expected = stock_chain.write(account_dir, after, values, rec=recorder) if after else {}
    for code, chain in master_from.items():
        stock_sale.move_stmas(account_dir, code, 0, worth.get(code, Decimal(0)), fields={"MLOTNUM": stock_chain.stored_head(chain)},
                              lots=(chain.bal, chain.val), rec=recorder)
    return expected, entries, more


def _restore_masters(account_dir: Path, moves: List[stock_location.Move], recorder: W.Recorder) -> None:
    """商品主档结存加回原单的变动（Express 作废时动 TOTBAL / TOTVAL，UNITPR 随之重算；批次链 MREMBAL / MREMVAL 同样加回，既有写法）。"""
    back: Dict[str, Tuple[Decimal, Decimal]] = {}
    for item in moves:
        qty, value = back.get(item.stkcod, (Decimal(0), Decimal(0)))
        back[item.stkcod] = (qty - item.qty, value - item.value)
    missing = sorted(code for code, (qty, value) in back.items() if not stock_sale.move_stmas(account_dir, code, qty, value, rec=recorder))
    if missing:
        raise _WriteError(f"STMAS missing {missing}", ERR_CHANGED)


def _void_head(account_dir: Path, docnum: str, recorder: W.Recorder) -> None:
    table = _open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        for rec in stock_location.rows_where(account_dir, table, "STTRN", "DOCNUM", {docnum}):
            if _text(rec, "DOCNUM") == docnum:
                recorder.swap("STTRN", W.recno(rec), {"DOCSTAT": (rec["DOCSTAT"], VOIDED), "TRNVAL": (rec["TRNVAL"], 0.0),
                                                      "NXTSEQ": (rec["NXTSEQ"], "")})
    finally:
        table.close()


def _void_journal(account_dir: Path, docnum: str, recorder: W.Recorder, recosted=()) -> None:
    """凭证头标 C、分录金额改成空（零金额 / 定期盘存账套没有凭证，什么都不动）。``recosted``：后面旧单跟着退回成本时改到的分录行
    （``_rechain``），与本单的一起标待重算。"""
    journal = _open(account_dir, "GLJNL", dbf.READ_ONLY)
    try:
        for rec in stock_location.rows_where(account_dir, journal, "GLJNL", "VOUCHER", {docnum}):
            if _text(rec, "VOUCHER") == docnum:
                recorder.swap("GLJNL", W.recno(rec), {"DOCSTAT": (rec["DOCSTAT"], VOIDED)})
    finally:
        journal.close()
    entries = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
    written = []  # 作废改的是原单的分录行（金额清空）：这几行的科目余额同样要重算
    try:
        for rec in stock_location.rows_where(account_dir, entries, "GLJNLIT", "VOUCHER", {docnum}):
            if _text(rec, "VOUCHER") == docnum:
                written.append({"ACCNUM": _text(rec, "ACCNUM"), "DEPCOD": _text(rec, "DEPCOD"), "VOUDAT": rec["VOUDAT"]})
                recorder.swap("GLJNLIT", W.recno(rec), {"AMOUNT": (rec["AMOUNT"], None)})  # 空值（不是 0），同原生
    finally:
        entries.close()
    recorder.extend(glbal_mark.ops(account_dir, written + list(recosted)))  # 科目余额对应格标待重算（照 Express 原生，11-12；同收款）


def _verify(account_dir: Path, docnum: str) -> None:
    def fail(what, table):
        raise _WriteError(f"void {docnum}: {what}", ERR_VERIFY, {"kind": "readback_verify", "table": table, "docnum": docnum})

    heads = _head(account_dir, docnum)
    if len(heads) != 1 or heads[0]["DOCSTAT"] != VOIDED:
        fail("header not voided", "STTRN")
    if _lines(account_dir, docnum):
        fail("detail rows still live", "STCRD")
    journal = _open(account_dir, "GLJNL", dbf.READ_ONLY)
    try:
        if any(_text(r, "DOCSTAT") != VOIDED for r in stock_location.rows_where(account_dir, journal, "GLJNL", "VOUCHER", {docnum}) if _text(r, "VOUCHER") == docnum):
            fail("journal not voided", "GLJNL")
    finally:
        journal.close()
    entries = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
    try:
        if any(r["AMOUNT"] not in (None, 0) for r in stock_location.rows_where(account_dir, entries, "GLJNLIT", "VOUCHER", {docnum}) if _text(r, "VOUCHER") == docnum):
            fail("journal amounts left", "GLJNLIT")
    finally:
        entries.close()


__all__ = ["ACTION", "ERR_CHANGED", "ERR_NOT_FOUND", "void_stock_entry"]
