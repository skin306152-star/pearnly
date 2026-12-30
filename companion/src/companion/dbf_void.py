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
from typing import Any, Callable, Dict, List, Optional, Tuple

import dbf

from . import account_rules
from . import cdx_lookup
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


COUNT_POSOPR = (S.STCRD_POSOPR_COUNT, S.STCRD_POSOPR_COUNT_LOSS)


def _place_of(item: dict, main: str) -> Tuple[str, str]:
    return str(item.get("code") or "").strip(), str(item.get("loccod") or "").strip() or main


def _superseded(account_dir: Path, docnum: str, docdat, lines: List[dict], items: List[dict]) -> List[dict]:
    """盘点单：行已经不在、但同一天同一仓另有一行盘点（后一张，或本单后一行）的，是被它取代的（Express 只留后一张的行，``stock_whole``），
    不算被人删掉 → 还在的行对应的那几条载荷。"""
    left = {row["SEQNUM"] for row in lines}
    missing = [str(seq) for seq in range(1, len(items) + 1) if str(seq) not in left]
    if not missing or docdat is None:
        return items
    main, places = account_rules.main_location(account_dir), set()
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        for row in stock_location.rows_where(account_dir, table, "STCRD", "STKCOD", {str(items[int(seq) - 1].get("code") or "").strip() for seq in missing}):
            if row["DOCDAT"] == docdat and _text(row, "POSOPR") in COUNT_POSOPR:
                places.add((_text(row, "STKCOD"), _text(row, "LOCCOD") or main))
    finally:
        table.close()
    if not all(_place_of(items[int(seq) - 1], main) in places for seq in missing):
        # 取代它的那一行可能已经跟着作废、删掉了，打了删除标记的索引里没有。那天真有过别的盘点单（单头表很小，连删掉的一起看）才把库存卡整张翻一遍找它的行
        heads = _open(account_dir, "STTRN", dbf.READ_ONLY)
        try:
            others = {_text(row, "DOCNUM") for row in S.all_rows(heads) if row["DOCDAT"] == docdat and _text(row, "POSOPR") == S.STCRD_POSOPR_COUNT} - {docnum}
        finally:
            heads.close()
        table = _open(account_dir, "STCRD", dbf.READ_ONLY) if others else None
        try:
            for row in S.all_rows(table) if others else ():
                if row["DOCDAT"] == docdat and _text(row, "POSOPR") in COUNT_POSOPR and _text(row, "DOCNUM") in others:
                    places.add((_text(row, "STKCOD"), _text(row, "LOCCOD") or main))
        finally:
            if table is not None:
                table.close()
    gone = {seq for seq in missing if _place_of(items[int(seq) - 1], main) in places}
    return [item for seq, item in enumerate(items, start=1) if str(seq) not in gone]


def _differences(lines: List[dict], items: List[dict], still_counted: Callable[[dict], bool]) -> List[str]:
    """原单明细与 ERP 写入时的逐行对不对得上：存货码 / 仓库码载荷里有才核，数量一定核（OU 正数、JU / TK 带正负号）。

    盘点的差数会跟着前面插进来、作废的单变（Express 重算也变），数量不同时看 ``still_counted``：与实盘数还对得上就不算被人改过。"""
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
        if row["TRNQTY"] not in (qty, qty * factor) and not (row["POSOPR"] in COUNT_POSOPR and still_counted(row)):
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
    from . import stock_recost

    differ = _transfer_differences(lines, payload["items"]) if transfer else _differences(
        lines, _superseded(account_dir, docnum, head["DOCDAT"], lines, payload["items"]) if doctype == COUNT else payload["items"], lambda row: stock_recost.count_adds_up(account_dir, docnum, row["STKCOD"], row["LOCCOD"], row["SEQNUM"]))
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
            if transfer and chain_rows and not stock_chain.applies(account_dir):
                from . import stock_recost
                main, moved = account_rules.main_location(account_dir), {}
                for row in chain_rows:
                    moved.setdefault(row["STKCOD"], []).append((stock_chain.lot_id(row["DOCDAT"], row["POSOPR"], docnum, row["SEQNUM"]),
                                                               row["LOCCOD"] or main, -row["qty"], Decimal(0)))
                counted, entries = stock_recost.recount_after_transfer(account_dir, chain_rows[0]["DOCDAT"], moved, rec=recorder)
                recosted = [*recosted, *entries]
                if counted:
                    more, _notes = stock_location.apply(account_dir, counted, rec=recorder)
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


NEVER = stock_chain.unmark("-")[0]   # 先进先出、从没有过批就出超：批号只有一个「-」


def _own_lot(head: str, docnum: str) -> bool:
    """批号（日期 8 + 动作 1 + 单号 12 + 行号 3，``stock_costing.lot_number``）是不是这张单的批。"""
    raw, _marked = stock_chain.unmark(head)
    return len(raw) >= 21 and raw[9:21].strip() == docnum


def _links_purchase(head: str, rdocnum: str) -> bool:
    """行上批号是不是 RDOCNUM 挂的那一批（日期 8 + 动作 1 + 单号行号；11-28 前的 CC 盘盈行这样记）。"""
    return bool(rdocnum) and head[9:].replace(" ", "") == rdocnum.replace(" ", "")


def _chain_keys(account_dir: Path, docnum: str, transfer: bool, rows: List[dict]):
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
    # 按仓写过的，写后这个仓一定有批号；没有批号 = 写的时候没走仓链（没有批号、刚好被这张单领空的老存货也是）
    chained = {key: bool(kept[key].head) and not kept[key].derived for key in places}
    if transfer:
        # 1.12.49 从没有过这件货的仓调出时，调出仓写后不留批号，调入仓的链却已经是这张单那一批：按仓写的，两边都退
        ours = {key[0] for key in places if _own_lot(kept[key].head, docnum)}
        methods = stock_chain.methods(account_dir, {code for code, _loc in places})
        story = _Story(account_dir)
        out = []
        for key in places:
            here = [row for row in rows if (row["STKCOD"], row["LOCCOD"] or main) == key]
            both = all(ok for other, ok in chained.items() if other[0] == key[0])
            # 调入行记的是写前的链（不是本单自己这一批）：12-23 起按仓写的，两边都动过
            sure = both and any(row["STKCOD"] == key[0] and row["POSOPR"] == S.STCRD_POSOPR_TRANSFER_IN and not _own_lot(row["MLOTNUM"], docnum)
                                for row in rows)
            told = story.counted(key, here, docnum, methods[key[0]])   # 没留批号的那个仓，看货值当初记进 LOCVAL 没有
            if sure or key[0] in ours and (told or _own_lot(kept[key].head, docnum)) or (
                    story.on_chain(key, kept[key], here, docnum, methods[key[0]], unknown=both) if chained[key]
                    else told and sum((row["value"] for row in here), Decimal(0))):
                out.append(key)
        return out
    return list(dict.fromkeys(key if chained[key] else (key[0], None) for key in places))


class _Story:
    """一个仓的链是怎么走来的：年初结存与今年的明细（含要作废的），一件存货只读一次。用来判一张单当初动没动这个仓的链。

    没动过的有两种：1.12.79 及以前的 CC 往没批号的仓写的单（那时当成链在主档上；调拨有一个仓没批号时两边都没动），12-23 以前的 CC 写的盘点。
    链后来照年初结存起（``stock_chain.read``），不算它们，作废它们也就不动链。"""

    def __init__(self, account_dir: Path):
        self.account_dir, self._cards, self._opening = account_dir, {}, {}

    def cards(self, key) -> List[dict]:
        """这个仓的明细，按写入先后。"""
        if key[0] not in self._cards:
            main, found = account_rules.main_location(self.account_dir), {}
            table = _open(self.account_dir, "STCRD", dbf.READ_ONLY)
            try:
                chained = {"MREMBAL", "MREMVAL", "MLOTNUM"} <= {name.upper() for name in table.field_names}
                for rec in stock_location.rows_where(self.account_dir, table, "STCRD", "STKCOD", {key[0]}):
                    posopr = _text(rec, "POSOPR")
                    if _text(rec, "STKCOD") != key[0] or not rec["DOCDAT"] or not posopr:
                        continue
                    qty = _dec(rec["XTRNQTY"])
                    if posopr not in stock_location.SIGNED_POSOPR:
                        qty = qty if posopr in stock_chain.RECEIPT_POSOPR else -qty
                    found.setdefault((key[0], _text(rec, "LOCCOD") or main), []).append({
                        "recno": dbf.recno(rec), "at": (rec["DOCDAT"], stock_chain.order_of(posopr, rec["DOCNUM"], rec["SEQNUM"])),
                        "docnum": _text(rec, "DOCNUM"), "posopr": posopr, "qty": qty, "value": abs(_dec(rec["XTRNVAL"])) * (1 if qty > 0 else -1),
                        "lot": stock_chain.lot_id(rec["DOCDAT"], posopr, rec["DOCNUM"], rec["SEQNUM"]),
                        "head": str(rec["MLOTNUM"] or "").rstrip() if chained else "", "bal": _dec(rec["MREMBAL"]) if chained else Decimal(0),
                        "val": _dec(rec["MREMVAL"]) if chained else Decimal(0)})
            finally:
                table.close()
            for rows in found.values():
                rows.sort(key=lambda row: row["recno"])
            self._cards[key[0]] = found
        return self._cards[key[0]].get(key, [])

    def opening(self, key) -> Tuple[Decimal, Decimal, Decimal]:
        """(年初结存, 年初货值, LOCVAL 减去「期初 + 各期货值」)；原生按仓写的，后一个是 0。没有这一行都是 0。"""
        if key not in self._opening:
            self._opening[key] = _place_opening(self.account_dir, key)
        return self._opening[key]

    def _first(self, key, method: str) -> Tuple[str, Decimal, Decimal]:
        """链刚起时的样子：年初结存那条 ``B/F``；先进先出、年初没有结存的是今年最早那一批（``stock_chain.fifo_cards``）。"""
        bal, val, _gap = self.opening(key)
        if method == stock_chain.FIFO and not bal:
            lots = [row for row in self.cards(key) if row["posopr"] in stock_chain.RECEIPT_POSOPR and row["qty"] > 0]
            if lots:
                first = min(lots, key=lambda row: row["lot"])
                return first["lot"], first["qty"], first["value"]
        return stock_chain.EMPTY_HEAD, bal, val

    def _starts(self, key, method: str) -> List[dict]:
        """记着「链刚起」的行（增加行不算：先进先出的第一批记的就是它自己）。"""
        head, bal, val = self._first(key, method)
        return [row for row in self.cards(key) if row["head"] == head and _near(row["bal"], bal) and abs(row["val"] - val) <= _CENT
                and (row["qty"] < 0 or head == stock_chain.EMPTY_HEAD)]

    def off_chain(self, key, method: str) -> Decimal:
        """这个仓里没算进链的那些行一共多少个（先进先出只算减少的）：排在它后面、又写在它后面的行，看见的链还是刚起的样子。"""
        starts = self._starts(key, method)
        return sum((row["qty"] for row in self.cards(key) if self._unseen(row, starts) and (method == stock_chain.AVERAGE or row["qty"] < 0)), Decimal(0))

    def issued_since(self, key, method: str, own: int) -> Decimal:
        """链起了以后，别的单从这个仓出掉多少（负数）。``own``：正在作废的这张第一行的记录号，它的行不算。"""
        mine = {row["docnum"] for row in self.cards(key) if row["recno"] == own}
        begun = min((row["recno"] for row in self._starts(key, method)), default=None)
        return sum((row["qty"] for row in self.cards(key) if begun is not None and row["recno"] >= begun and row["qty"] < 0 and row["docnum"] not in mine), Decimal(0))

    @staticmethod
    def _unseen(row: dict, starts: List[dict]) -> bool:
        return any(start["recno"] > row["recno"] and start["at"] > row["at"] and start["docnum"] != row["docnum"] for start in starts)

    def on_chain(self, key, now: stock_chain.Chain, rows: List[dict], docnum: str, method: str, *, unknown: bool) -> bool:
        """这张单（``rows``：它在这个仓的几行）当初动没动这个仓的链。看不出来的照 ``unknown``。"""
        mine = [row for row in self.cards(key) if row["docnum"] == docnum]
        head, bal, val = self._first(key, method)
        fresh = [row for row in self._starts(key, method) if row["docnum"] != docnum]
        if method == stock_chain.FIFO and any(row["qty"] > 0 for row in rows):
            # 先进先出的增加行自己就是库存卡上的一批：排在当前批后面时本来就不动链，正在出的就是它时要退掉。当初没动链的只差在 LOCVAL 上（:meth:`counted`）；
            # 有增有减的，看减少的那几行
            rows, mine = [row for row in rows if row["qty"] < 0], [row for row in mine if row["qty"] < 0]
            if not rows or _own_lot(now.head, docnum):
                return True
        if sum((row["qty"] for row in rows), Decimal(0)) and mine:
            if now.head == head and not now.marked and _near(now.bal, bal) and abs(now.val - val) <= _CENT:
                return False   # 链此刻就是刚起的样子：没有单在上面
            if any(self._unseen(row, fresh) for row in mine):
                return False
        if self._whole(key, now, method):
            return True
        for start in fresh if mine else ():
            if start["recno"] > mine[-1]["recno"]:   # 补录在它前面的单先起的链：从那张起动的加起来就是链此刻的，没有这张的份
                since = [row for row in self.cards(key) if row["recno"] >= start["recno"]]
                if method == stock_chain.AVERAGE and _near(now.bal, bal + sum((row["qty"] for row in since), Decimal(0))) \
                        or method == stock_chain.FIFO and now.head == head and not now.marked and _near(now.bal, bal + sum((row["qty"] for row in since if row["qty"] < 0), Decimal(0))):
                    return False
        if not sum((row["value"] for row in rows), Decimal(0)):
            return unknown
        return self.counted(key, rows, docnum, method)

    def counted(self, key, rows: List[dict], docnum: str, method: str) -> bool:
        """这张单的货值当初有没有记进这个仓的 LOCVAL。旧版没动仓链时 LOCVAL 也没动，只记了各期：LOCVAL 比「期初 + 各期」差的正好是它，或是这个仓几张旧盘点
        合起来，或是链起来以前写的那些行合起来（连着作废好几张时，头一张看到的是合计）。"""
        value, gap = sum((row["value"] for row in rows), Decimal(0)), self.opening(key)[2]
        if not value or not gap:
            return True
        cards, starts = self.cards(key), self._starts(key, method)
        mine = [row["recno"] for row in cards if row["docnum"] == docnum]
        always = all(row["POSOPR"] in (S.STCRD_POSOPR_ISSUE, S.STCRD_POSOPR_ADJUST, S.STCRD_POSOPR_RECEIVE, S.STCRD_POSOPR_COUNT_LOSS) for row in rows)
        # 起链的就是它自己这一行：可能本来就是它起的，也可能是旧版的行、被后来的新单带着重算以后才变成这样（12-30 审查）。写在它前面的旧单
        # 合起来正好是差的那个数，差的就不是它；不是，再往下看差的是不是它
        begun = any(row["recno"] == mine[0] for row in starts) if mine else False
        told = begun and abs(gap + sum((row["value"] for row in cards if row["recno"] < mine[0]), Decimal(0))) <= _CENT
        if always and mine and (told or any(row["recno"] < mine[0] for row in starts)):
            return True   # 链已经起了以后写的领用、调整都动链（旧版的调拨、盘点不一定）：货值碰巧与旧单相同时不要认错
        counts = sum((row["value"] for row in cards if row["posopr"] == S.STCRD_POSOPR_COUNT), Decimal(0))
        own = Decimal(0) if any(row["POSOPR"] == S.STCRD_POSOPR_COUNT for row in rows) else value
        ends = [row["recno"] for row in starts if mine and row["recno"] > mine[-1]] + [None]   # None：起链的那张已经作废了
        before = [sum((row["value"] for row in cards if end is None or row["recno"] < end), Decimal(0)) for end in ends]
        return all(abs(gap + left) > _CENT for left in (value, counts + own, *before))

    def _whole(self, key, now: stock_chain.Chain, method: str) -> bool:
        """这条链能出的就是这个仓的全部结存：每一行都在链上。先进先出出超以后停在 0，对得上也说明不了什么。"""
        if now.held is None or method == stock_chain.FIFO and now.bal <= 0 and now.held <= 0:
            return False
        if method == stock_chain.AVERAGE:
            return _near(now.bal, now.held)
        lots = [row for row in self.cards(key) if row["posopr"] in stock_chain.RECEIPT_POSOPR and row["qty"] > 0]
        at = max((lot["recno"] for lot in lots if lot["lot"] == now.head), default=None)
        every = now.head in ("", stock_chain.EMPTY_HEAD, NEVER)
        # 当前批后面的各批，加上当前批定下之后才补录的早日期那几批（同 ``stock_chain.fifo_cards``）
        behind = sum((lot["qty"] for lot in lots if lot["lot"] != now.head
                      and (every or lot["lot"] > now.head or at is not None and lot["recno"] > at)), Decimal(0))
        return _near(max(now.bal, Decimal(0)) + behind, max(now.held, Decimal(0)))


_CENT = Decimal("0.01")


def _near(one: Decimal, other: Decimal) -> bool:
    return abs(one - other) <= Decimal("0.0001")


def _place_opening(account_dir: Path, key) -> Tuple[Decimal, Decimal, Decimal]:
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    if table is None:
        return (Decimal(0),) * 3
    try:
        names = {field.upper() for field in table.field_names}
        parts = [name for name in names if name == "BEGVAL" or re.fullmatch(r"VAL\d+(NY)?", name)]
        for rec in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {key[0]}):
            if (_text(rec, "STKCOD"), _text(rec, "LOCCOD")) == key:
                worth = sum((_dec(rec[name]) for name in parts), Decimal(0))
                return (_dec(rec["BEGBAL"]) if "BEGBAL" in names else Decimal(0), _dec(rec["BEGVAL"]) if "BEGVAL" in names else Decimal(0),
                        (_dec(rec["LOCVAL"]) - worth).quantize(_CENT))
    finally:
        table.close()
    return (Decimal(0),) * 3


def _chains_now(account_dir: Path, docnum: str, transfer: bool) -> Dict:
    """作废前各条链此刻的值（STLOC 的仓链 / 主档链）。"""
    rows = []
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        lots = "MLOTNUM" in {name.upper() for name in table.field_names}
        for r in stock_location.rows_where(account_dir, table, "STCRD", "DOCNUM", {docnum}):
            if _text(r, "DOCNUM") == docnum:
                sign = -1 if _text(r, "POSOPR") == S.STCRD_POSOPR_TRANSFER_OUT else 1   # 只有调拨看这两栏
                rows.append({"STKCOD": _text(r, "STKCOD"), "LOCCOD": _text(r, "LOCCOD"), "POSOPR": _text(r, "POSOPR"),
                             "MLOTNUM": str(r["MLOTNUM"] or "").rstrip() if lots else "", "qty": sign * _dec(r["XTRNQTY"]), "value": sign * _dec(r["XTRNVAL"])})
    finally:
        table.close()
    keys = _chain_keys(account_dir, docnum, transfer, rows)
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


def _balance(account_dir: Path, key) -> Tuple[Decimal, Decimal]:
    """作废前这个仓的结存与货值（主档链：主档的总结存、总货值）。"""
    name, bal, val = ("STMAS", "TOTBAL", "TOTVAL") if key[1] is None else (stock_location.TABLE, "LOCBAL", "LOCVAL")
    table = _open(account_dir, name, dbf.READ_ONLY)
    try:
        return next(((_dec(rec[bal]), _dec(rec[val])) for rec in stock_location.rows_where(account_dir, table, name, "STKCOD", {key[0]})
                     if _text(rec, "STKCOD") == key[0] and (key[1] is None or _text(rec, "LOCCOD") == key[1])), (Decimal(0), Decimal(0)))
    finally:
        table.close()


def _chain_rows(account_dir: Path, keys, voided=frozenset()) -> Dict:
    """作废后这几条链上剩下的明细（本单的行此时已打删除标记），一次扫描：各链 → [(排序键, 动作, 单号, 行号, 日期, 库存数量)]。
    排序照原生当天重算（日期 → ``stock_chain.order_of``）。``voided``：本单要打删除标记的行号（0 起；记录器里还没落盘，当作已删）。"""
    main = account_rules.main_location(account_dir)
    codes = {key[0] for key in keys}
    out: Dict = {key: [] for key in keys}
    skipped = () if stock_chain.applies(account_dir) else stock_chain.TRANSFER_POSOPR   # 不分仓计价：调拨不走主档链，不算「后面还有行」
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        fields_present = {name.upper() for name in table.field_names}
        for rec in stock_location.rows_where(account_dir, table, "STCRD", "STKCOD", codes):
            code = _text(rec, "STKCOD")
            if code not in codes or not rec["DOCDAT"] or dbf.recno(rec) in voided or _text(rec, "POSOPR") in skipped:
                continue
            loc = _text(rec, "LOCCOD") or main
            entry = ((rec["DOCDAT"], stock_chain.order_of(rec["POSOPR"], rec["DOCNUM"], rec["SEQNUM"])), _text(rec, "POSOPR"),
                     _text(rec, "DOCNUM"), str(rec["SEQNUM"] or ""), rec["DOCDAT"], _dec(rec["XTRNQTY"]),
                     dbf.recno(rec), str(rec["MLOTNUM"] or "").rstrip() if "MLOTNUM" in fields_present else "")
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


def _copied_mark(account_dir: Path, code: str, head: str) -> bool:
    """分仓计价、链在主档上的老存货：主档写前抄着的可能是另一个仓的链（批号同一个），「负」标记照那个仓此刻的。"""
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    if table is None or not head:
        return False
    try:
        return any(stock_chain.unmark(str(stock_location._value(rec, "MLOTNUM") or "")) == (head, True)
                   for rec in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {code}) if _text(rec, "STKCOD") == code)
    finally:
        table.close()


def _previous_lot(remaining: list, before_recno: int) -> str:
    """写这张单之前这条链的链头：库存卡上排在本单第一行之前（按写入顺序，记录号）最后一条说得清链头的行——进货类的正数行就是它
    自己的新批（批号 = 日期 + 动作 + 单号 + 行号，``stock_costing.lot_number``；CC 与原生写入时新批都成为链头，不论单据日），
    其余记了批号的行记的是它写前的链头（减少不换链头），没记批号的行（盘点的减少行、老版本 CC 的行）跳过。都没有回空。
    用于行上记的批号不是写前指针的作废（调入行记自己的新批，原生 RL2300610；盘盈行记挂靠的进货批）。
    仓链也认盘盈行：原生与 12-23 起的 CC 盘盈都成为仓链新的一批（更早的 CC 没动仓链，正式站点没有这种单）。"""
    for entry in sorted((e for e in remaining if e[6] < before_recno), key=lambda e: e[6], reverse=True):
        _order, posopr, docnum, seq, day, qty, _recno, recorded = entry
        if posopr in stock_chain.RECEIPT_POSOPR and qty > 0 and day:
            return stock_chain.lot_id(day, posopr, docnum, seq)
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


def _moved_place(key, now: stock_chain.Chain, chain_rows: List[dict], remaining: list, docnum: str, method: str, main: str, story: _Story) -> bool:
    """这张单（调拨以外）写入时动没动这个仓的链（见 :class:`_Story`）；没动过的，作废也不动它。

    盘点的盘亏，12-23 起照原生记 ``;``、有批号的仓都动链，以前记 ``:``、不动；盘盈新写法（平均成本）把链头换成本单的批，之后的行又会记下它。"""
    here = [row for row in chain_rows if (row["STKCOD"], row["LOCCOD"] or main) == key]
    count = any(row["POSOPR"] == S.STCRD_POSOPR_COUNT for row in here) and all(row["POSOPR"] != S.STCRD_POSOPR_COUNT_LOSS for row in chain_rows)
    loses = any(row["qty"] < 0 for row in here)
    if count and not loses and (_own_lot(now.head, docnum) or any(_own_lot(entry[7], docnum) for entry in remaining if entry[7])):
        return True
    return story.on_chain(key, now, here, docnum, method, unknown=not count or method == stock_chain.FIFO and not loses)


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
    lots = sorted((row for row in cards.receipts({key[0]})[key[0]] if stock_chain.lot_here(row, key[1], main, stock_chain.applies(account_dir), now.head) and row.head <= now.head),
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


def _within_what_is_left(account_dir: Path, key, new: stock_chain.Chain, qty: Decimal, value: Decimal, method: str, remaining: list,
                         before_recno: int, story: _Story) -> stock_chain.Chain:
    """作废以后链上记的不会比实有的多（12-23 以前的 CC 出超时把平均成本的链也停在 0、不记负数，之后再进再退就多出来），当前批也不会是一张已经
    作废的单的批（作废那张时后面的行走不出来、没跟着改，行上还记着它）。"""
    dead = method == stock_chain.FIFO and new.head[:1].isdigit() and _voided_lot(account_dir, new.head)
    if not dead and new.bal <= 0:
        return new
    held, worth = _balance(account_dir, key)
    held, worth = held - qty, worth - value
    if key[1] is not None:
        held -= story.off_chain(key, method)   # 仓里另有没算进链的旧单：链上本来就可以比结存多
        first, most, _val = story._first(key, method)
        if new.head == first:   # 还在链刚起的那一批上：最多回到它刚起的样子，减掉链起了以后别的单出掉的
            held = max(held, most + story.issued_since(key, method, before_recno))
    if dead:
        new = replace(new, head=_previous_lot(remaining, before_recno) or stock_chain.EMPTY_HEAD)
    if new.bal <= max(held, Decimal(0)):
        return new
    if held <= 0:
        return replace(new, bal=held, val=worth, marked=held < 0) if method == stock_chain.AVERAGE \
            else replace(new, bal=Decimal(0), val=min(new.val, max(worth, Decimal(0))))
    if key[1] is not None and method == stock_chain.AVERAGE and worth <= 0 < new.val:
        # 后来才勾分仓计价的账套，各仓的货值（LOCVAL）是 0：不能拿它当链上的货值，按链上的均价留（12-30 审查）
        return replace(new, bal=held, val=(new.val * held / new.bal).quantize(_CENT, ROUND_HALF_UP))
    return replace(new, bal=held, val=worth if method == stock_chain.AVERAGE else min(new.val, max(worth, Decimal(0))))


def _voided_lot(account_dir: Path, head: str) -> bool:
    """这一批是不是一张已经作废的单带进来的。"""
    docnum = head[9:21].strip()
    return bool(docnum) and any(row["DOCSTAT"] == VOIDED for row in _head(account_dir, docnum))


def _rechain(account_dir: Path, docnum: str, transfer: bool, chain_rows: List[dict], before: Dict, recorder: W.Recorder,
             voided=frozenset()) -> Dict:
    """批次链回写前（见模块说明）→ (仓链读回要核的值, 后面旧单退回成本时改到的分录行, 各仓结存读回要核的值里跟着变的)。

    这条链上本单后面还有别的行时，那些旧行的成本与凭证跟着退回（``stock_recost.replay_without``，12-26：Express 作废补录的单就是这样），
    链停在重走完的样子；走不出来的链照旧按差额回、回执记一条。"""
    if not before:   # 两个仓都没动过链的调拨也看：后面盘点的差数可能要跟着变
        if chain_rows and stock_chain.applies(account_dir):
            _walked_again(account_dir, docnum, chain_rows, before, {}, {}, {}, {}, stock_chain.Cards(account_dir), _Story(account_dir), {},
                          price_digits.places(account_dir), recorder)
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
    heads = [stock_chain.unmark(row["MLOTNUM"])[0] for row in chain_rows]
    cdx_lookup.expect("DOCNUM", {head[9:21].strip() for head in heads})   # 逐条链要看它那一批的单作废了没有：一次问齐
    story = _Story(account_dir)
    cards = stock_chain.Cards(account_dir)  # 重放各条链共用的库存卡：同一件存货只读一次
    # 主档链只回没记着仓链的那些行（记着仓链的行写入时是把主档设成仓链、不按差额动主档）；先回主档、再让仓链抄主档，
    # 同一件存货既有记链的仓又有没记链的仓（老账套部分存货）时，主档最后跟仓链走，与写入时一致
    for key, now in sorted(before.items(), key=lambda item: item[0][1] is not None):
        # 写入时没动仓链的（只动了仓结存与主档），作废也不回仓链，主档由 _restore_masters 按差额回
        moved_here = key[1] is not None and (transfer or _moved_place(key, now, chain_rows, remaining[key], docnum, methods[key[0]], main, story))
        rows = [row for row in chain_rows if row["STKCOD"] == key[0]
                and ((row["STKCOD"], row["LOCCOD"] or main) not in before if key[1] is None
                     else (row["LOCCOD"] or main) == key[1] and moved_here)]
        if not rows:
            if key[1] is not None and any(row["STKCOD"] == key[0] and (row["LOCCOD"] or main) == key[1] for row in chain_rows):
                master_from[key[0]] = now  # 仓链没动，主档重抄它（写入时把主档那条链动了，盘盈还把批号换成了本单的批）
            continue
        rows.sort(key=lambda row: (row["DOCDAT"] or _dt.date.min, stock_chain.order_of(row["POSOPR"], docnum, row["SEQNUM"])))
        first = rows[0]
        head, marked = stock_chain.unmark(first["MLOTNUM"])
        start = stock_chain.Chain("" if head == stock_chain.EMPTY_HEAD else head, first["MREMBAL"], first["MREMVAL"], marked)
        if _own_lot(head, docnum) and first["qty"] > 0 and _near(first["MREMBAL"], first["qty"]):   # 空仓的第一批记的是它自己：写前是空的
            start = replace(start, bal=Decimal(0), val=Decimal(0))
        qty = sum((row["qty"] for row in rows), Decimal(0))
        value = sum((row["value"] for row in rows), Decimal(0))
        # 当初没记进 LOCVAL 的，作废也不从它里面退
        told_value = value if key[1] is None or story.counted(key, rows, docnum, methods[key[0]]) else Decimal(0)
        replay = start
        for row in rows:
            if key[1] is not None:
                replay = stock_chain.moved(replay, row["qty"], row["value"], "x" if row["qty"] > 0 else "")
            else:
                replay = replace(replay, bal=replay.bal + row["qty"], val=replay.val + row["value"])
        fits = _same_chain(replay, now)
        if not fits and not _own_lot(head, docnum):  # 行上记的是本单自己的批时（空仓调入的第一批）说不出写前的链，走下面按差额回
            fits = _same_chain(_replay(account_dir, key, start, rows, docnum, methods[key[0]], cards), now)
        written = sorted(rows, key=lambda row: row["RECNO"])
        if not fits and written[0] is not first:   # 同一件货先减后增：行是照写的先后记的，写前的样子在先写的那一行上
            head2, marked2 = stock_chain.unmark(written[0]["MLOTNUM"])
            start2 = stock_chain.Chain("" if head2 == stock_chain.EMPTY_HEAD else head2, written[0]["MREMBAL"], written[0]["MREMVAL"], marked2)
            if not _own_lot(head2, docnum) and _same_chain(_replay(account_dir, key, start2, written, docnum, methods[key[0]], cards), now) \
                    and not _later_rows(remaining[key], first, docnum):
                fits, first, head, marked, start = True, written[0], head2, marked2, start2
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
                            or (head if head and not _own_lot(head, docnum) else "" if first["POSOPR"] == S.STCRD_POSOPR_TRANSFER_IN
                                and not story.opening(key)[0] else stock_chain.EMPTY_HEAD), marked=False)
                # 调进空仓的第一批（先进先出）作废后批号空着（12-29 真机 S5）；年初有货、出完了的仓不能空着，不然下一张又从年初起链（12-30 审查）
            elif key[1] is not None and now.head == stock_chain.EMPTY_HEAD and head[:1].isdigit() \
                    and all(row["lot"] != head for row in story.cards(key)):
                # 现在是 B/F，行上记的又不是这个仓的批：它是旧版写完这张单以后才照年初起的，行上那一批是主档那条链的
                new = replace(new, head=now.head, marked=now.marked and start.bal <= 0)
            elif not head and now.head == NEVER and not start.bal and _balance(account_dir, key)[0] - qty >= 0:
                # 先进先出、从没有过批就出了：欠货的记号是这张单带来的，退回空链。别的单还欠着的照旧留着
                new = replace(new, head=stock_chain.EMPTY_HEAD, marked=False)
            elif not head:  # 行上没记批号（盘点的减少行、老版本 CC 的行）：写入时没动批号，作废也不动，留着现在的
                new = replace(new, head=now.head, marked=now.marked)
        else:
            back = now.head
            if _own_lot(now.head, docnum):  # 批号指着本单的批：回行上记的写前批号；行上记的不是写前指针就找之前最近的一批
                back = head if head and not linked else \
                    (_previous_lot(remaining[key], min(row["RECNO"] for row in rows)) or stock_chain.EMPTY_HEAD)
            # 回到行上记的写前批号时，「负」标记也照行上的回（链仍不为正时）
            average, left = methods[key[0]] == stock_chain.AVERAGE, now.bal - qty
            # 补录以前日期、排在当天别的行前面的单，行上记的是它那里的链，不是写前的：平均成本的标记按结存推（为负就带）
            told = abs(max(first["MREMBAL"], Decimal(0)) - max(left, Decimal(0))) <= Decimal("0.0001")
            new = replace(now, bal=left, val=_value_back(account_dir, key, now, first, qty, value, average, told, back, cards, _written_late(remaining[key], rows, docnum)),
                          head=back,
                          marked=left < 0 if average else now.marked if back == now.head else marked and back == head and left <= 0
                          or back == NEVER)
            if by_place and key[1] is None and back != now.head and not new.marked and not new.bal > 0:
                new = replace(new, marked=_copied_mark(account_dir, key[0], new.head))
            if methods[key[0]] == stock_chain.FIFO and new.bal != now.bal:
                if qty > 0 and back == now.head and now.bal <= _lot_size(remaining[key], now.head):
                    new = now  # 先进先出：增加的行没动当前批，作废也不动（结存比这一批还大 = 12-23 前的 CC 把别的批并了进来，照旧减）
                elif new.bal <= 0:
                    new = replace(new, bal=Decimal(0), val=Decimal(0))  # 当前批就是本单这一批：回到之前那一批出完的样子
                elif qty < 0:   # 出超的那部分没从批里出，不加回来：数量由 :func:`_within_what_is_left` 封顶，货值不超过实有的
                    _held, worth = _balance(account_dir, key)
                    new = replace(new, val=min(new.val, max(worth - told_value, Decimal(0))))
        new = _within_what_is_left(account_dir, key, new, qty, told_value, methods[key[0]], remaining[key], min(row["RECNO"] for row in rows), story)
        if methods[key[0]] == stock_chain.FIFO and new.bal > 0:
            new = replace(new, marked=False)   # 当前批还有剩就不欠货
        if methods[key[0]] == stock_chain.FIFO and new.marked and new.bal <= 0 and new.head != NEVER and \
                _balance(account_dir, key)[0] - qty - (story.off_chain(key, methods[key[0]]) if key[1] is not None else 0) == 0:
            new = replace(new, marked=False)   # 正好出完，不欠货了
        if methods[key[0]] == stock_chain.FIFO and new.head and not new.marked and new.bal <= 0 and _balance(account_dir, key)[0] - qty < 0:
            new = replace(new, marked=True)   # 退回以后仍欠着（以前的 CC 写的行没记欠货的记号）：带「-」，下次进货才补得到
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
            if result is not None and any(value for _day, _loc, value in [*result.worth, *result.shifts]) \
                    and stock_location._file(account_dir, stock_location.TABLE) is not None:
                # 旧行的货值变动要记进它自己那一期的各仓货值，记不了（日期不在会计日历里）就不重算
                calendar = fiscal_period.load(account_dir)
                if calendar is None or any(value and calendar.locate(day) is None for day, _loc, value in [*result.worth, *result.shifts]):
                    stock_recost.note_left(recorder, key[0], first["DOCDAT"], stock_recost.WHY_PERIOD)
                    result = None
            if result is not None:
                recost[key], plain[key], solvers[key] = result, new, lambda values, _since, solve=solve: solve(values=values)
                new = replace(new, head=result.end.head or (stock_chain.EMPTY_HEAD if key[1] is not None else ""), bal=result.end.bal, val=result.end.val, marked=result.end.marked)
        if legacy_gain:  # 已知限制（11-28）：旧版行没记写前指针，主档批号按库存卡写入顺序推（清过卡回 B/F），结存货值不受影响
            log.info("旧版盘盈行 · 作废 %s · 存货 %s · 仓 %s · 行上批号 %r · 主档批号按写入顺序回到 %r",
                     docnum, key[0], key[1] or "-", first["MLOTNUM"], stock_chain.stored_head(new))
        if key[1] is not None:
            after[key] = new
            values[key] = -told_value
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
                    # 调入仓退回空的（写之前没有批）：主档写之前抄的不会是它，留调出仓
                    empty = after[into].bal == 0 and after[into].head in ("", stock_chain.EMPTY_HEAD)
                    master_from[row["STKCOD"]] = after[out] if empty else stock_chain.master_place(after[out], after[into])
    entries: List[dict] = []
    worth: Dict[str, Decimal] = {}
    shifted: Dict[str, Decimal] = {}   # 盘点差数跟着变带来的数量增减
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
                master_from[code] = replace(after[key], head=result.end.head or (stock_chain.EMPTY_HEAD if key[1] is not None else ""), bal=result.end.bal, val=result.end.val, marked=result.end.marked)
            after[key] = replace(plain[key], head=result.end.head or (stock_chain.EMPTY_HEAD if key[1] is not None else ""), bal=result.end.bal, val=result.end.val, marked=result.end.marked)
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
            shifted[key[0]] = shifted.get(key[0], Decimal(0)) + sum((qty for _day, _loc, qty in result.shifts), Decimal(0))
            moves += [stock_location.Move(key[0], loc or main, qty, Decimal(0), day, stock_location.KIND_VOID) for day, loc, qty in result.shifts if qty]
            if key[1] is not None:
                values[key] = values.get(key, Decimal(0)) + moved
            moves += [stock_location.Move(key[0], loc or main, Decimal(0), value, day, stock_location.KIND_VOID)
                      for day, loc, value in result.worth if value]
        if moves and stock_location._file(account_dir, stock_location.TABLE) is not None:
            more, _notes = stock_location.apply(account_dir, moves, rec=recorder)
        stock_recost.note_done(recorder, recost)
    if by_place:
        _walked_again(account_dir, docnum, chain_rows, before, after, values, master_from, recost, cards, story, methods, digits, recorder)
    expected = stock_chain.write(account_dir, after, values, rec=recorder) if after else {}
    for code, chain in master_from.items():
        stock_sale.move_stmas(account_dir, code, shifted.get(code, 0), worth.get(code, Decimal(0)), fields={"MLOTNUM": stock_chain.stored_head(chain)},
                              lots=(chain.bal, chain.val), rec=recorder)
    return expected, entries, more


def _walked_again(account_dir: Path, docnum: str, chain_rows: List[dict], before: Dict, after: Dict, values: Dict, master_from: Dict, recost: Dict,
                  cards: stock_chain.Cards, story: _Story, methods: Dict[str, str], digits: int, recorder: W.Recorder) -> None:
    """分仓计价：这张单碰过的每个仓，剩下的行从年初起再走一遍（``stock_void_check``）。都走得出来的，链与货值停在走完的地方；走不出来、链又是
    今年从年初结存起的，回执提示（账上现有的数走不出来就不重算、要说一声，12-26）。链是从往年的批接着来的不看。"""
    from . import stock_costing, stock_recost, stock_void_check

    calendar = fiscal_period.load(account_dir)
    if calendar is None:
        return
    since, main = calendar.window[0], account_rules.main_location(account_dir)
    told = {one["code"] for one in recorder.notes.get(stock_recost.NOTE_LEFT, [])}
    gone = {row["RECNO"] + 1 for row in chain_rows}
    for key in dict.fromkeys((row["STKCOD"], row["LOCCOD"] or main) for row in chain_rows):
        now = before.get(key) or stock_chain.read(account_dir, [key])[key]
        if key[0] in told or not now.kept:
            continue
        method = methods.get(key[0]) or stock_chain.methods(account_dir, {key[0]})[key[0]]
        result = recost.get(key)
        mine = [row for row in chain_rows if (row["STKCOD"], row["LOCCOD"] or main) == key]
        bal, val, _gap = story.opening(key)
        held = _balance(account_dir, key)[0] - sum((row["qty"] for row in mine), Decimal(0))
        if result is not None:   # 盘点的差数跟着变了
            held += sum((qty for _day, _loc, qty in result.shifts), Decimal(0))
        try:
            rows = stock_void_check.rows_left(account_dir, cards, key, since, gone, dict(result.swaps) if result else {}, method=method, digits=digits)
            head = stock_void_check.first_head(cards, key, rows, (bal, val))
            found = stock_void_check.walk(rows, (bal, val), held, method=method, digits=digits, standard=stock_costing.standard_cost(account_dir, key[0]), head=head)
        except stock_recost.Left:
            continue
        if found.end is None:
            # 今年从年初结存起的链。链还没起过、只有旧版行的仓：没有排在它后面、也没有写在它后面的行时，拿掉这张不影响谁，不用说
            follows = not now.derived or any(card.number > mine[0]["RECNO"] + 1 or card.move.head > stock_chain.lot_id(
                mine[0]["DOCDAT"], mine[0]["POSOPR"], docnum, mine[0]["SEQNUM"]) for card in rows)
            # 从往年的批接着来的（真账里先进先出的仓多半这样），从年初走本来就走不出来，不说
            carried = any(one[:1].isdigit() and one[:8] < f"{since:%Y%m%d}" for one in (now.head, *(
                stock_chain.unmark(str(card.raw.get("MLOTNUM") or ""))[0] for card in rows)))
            if found.wrong is not None and follows and (head or not carried):
                stock_recost.note_left(recorder, key[0], found.wrong, stock_recost.WHY_UNEXPLAINED)
                told.add(key[0])
            continue
        if now.derived or key not in before:
            continue
        new = after.get(key, now)
        if not rows and now.head not in ("", stock_chain.EMPTY_HEAD) and not _own_lot(now.head, docnum):
            if method == stock_chain.FIFO:   # 从往年的批接着来的：当前批只是其中一部分，推不出剩多少
                continue
            found = replace(found, end=replace(found.end, head=new.head))
        start = story._first(key, method)
        if start[0] != stock_chain.EMPTY_HEAD and new.head == start[0] and _near(new.bal, start[1]):
            continue   # 先进先出、年初没有结存，链退回到今年最早那一批整批：原生作废就停在这里（12-29 真机 S8 ④），不管它早已出完
        end = replace(found.end, head=found.end.head or stock_chain.EMPTY_HEAD)
        if not _same_chain(end, new):
            log.info("void %s: chain of %s at %s set to where its rows end", docnum, key[0], key[1])
            if master_from.get(key[0]) is not None and _same_chain(master_from[key[0]], new):
                master_from[key[0]] = end
            after[key] = end
        moved = found.worth - _balance(account_dir, key)[1]
        if abs(moved - values.get(key, Decimal(0))) > _CENT:
            values[key], after[key] = moved, after.get(key, end)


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
