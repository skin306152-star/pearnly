# -*- coding: utf-8 -*-
"""仓间调拨写进 Express：原生 RL「โอนย้ายระหว่างคลัง」（``direction = stock``、``doctype = RL``；ERP 多仓闭环 P2，10-30）。

写法照服务器测试账套 ``70EXP\\test`` 原生录的 RL0000001–0000003（副本 ``_srvtest_record\\s12-before → s12-rl2 → s12-rl3``，
`docs/work/2026-10-25-express-native-rules.md` 4.6 / 4.6b，10-30 拷回本机逐栏核过）：

- 单头 STTRN 一行：POSOPR 4、LOCCOD 调出仓、PEOPLE 调入仓、REMARK 单头说明、NXTSEQ 行数（右对齐 3 位）、DOCSTAT N、
  没有金额（TRNVAL 0）、没有参考号与科目；
- 明细 STCRD 每件一对，同单号、同行号：调出那行 POSOPR 4、LOCCOD 调出仓、PEOPLE 调入仓；调入那行 POSOPR 3、LOCCOD 调入仓、
  PEOPLE 调出仓；数量 TRNQTY / XTRNQTY、单位 TQUCOD / TFACTOR，**单价金额全空**；STKDES 是单头说明（没写说明时是品名）；
  REIMBURSE ``\\x00``；MREMBAL / MREMVAL 记这件品的主档结存（调拨不改全仓结存）；
- 各仓结存 STLOC：调出仓 LOCBAL 与当期数量减、调入仓加；调入仓没有这件品的行就新建（只有品码、仓、数量、STATUS A）；
  **不动日期栏、不动金额栏**（原生如此）；
- 商品主档 STMAS 不动（分仓计价的账套推最后变动日 LASUPD）；不写凭证；ISRUN 的 RL 号 +1（单据簿 DOCTYP / PREFIX 都是 RL，没有科目、日记账空）。
- 单号同 CC 写的其他库存单：``RL`` + 佛历年月日 + ``-`` + 当日序号。
- 批次链（MLOTNUM）不写：原生 RL 的 MLOTNUM 指 Express 自己的先进先出批次，录别的单时 Express 还会重排旧行（4.6b），
  同 CC 写的其他库存单交给 Express「计算成本」排。

认不出的行整单停 ``STOCK_ITEM_NOT_FOUND``，人在 ERP 里选了新建的行（``new_ok``，载荷 15）在写前备份里建 0 余额存货再调（同出入库单）；两个仓都必须在这套账的仓库代码表里、且不是同一个仓；账套不许负库存时按
调出仓结存核（``stock_guard``）。照写（12-03）：要动的行全部记进记录器、一次交 runner 共享写（``dbf_stock.commit``）；写完读回单头、
成对明细、各仓结存、确认没有凭证，不符按撤销日志撤回。
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

import dbf

from . import account_rules
from . import cdx_reindex
from . import dbf_detail
from . import dbf_remarks
from . import dbf_schema as S
from . import price_digits
from . import fiscal_period
from . import guided
from . import shared_write as W
from . import stock_chain
from . import stock_guard
from . import stock_location
from . import stock_sale
from . import stock_units
from .consistency import account_company_matches
from .dbf_stock import (ERR_BOOK, ERR_STOCK_ITEM, _creatable, _dec, _filtered, _fit, _next_docnum, _validate_common,
                        native_docnum, set_running,
                        _created, _verify_created, commit, create_new_items, new_item_shortages)
from .dbf_writer import (
    ERR_ACCOUNT_DIR,
    ERR_COMPANY,
    ERR_LOCATION,
    ERR_VALIDATION,
    ERR_VERIFY,
    StepClock,
    _WriteError,
    _error_code,
    _open,
    _verify_index,
    check_remarks,
)
from .logger import get_logger
from .write_result import DbfWriteResult

log = get_logger(__name__)

DIRECTION = "stock_transfer"
TRANSFER = "RL"
TABLES = ("STTRN", "STCRD", "ISRUN") + S.LOCATION_TABLES


def validate(payload: Dict[str, Any]) -> Optional[str]:
    """载荷形状：调出 / 调入仓码都要有、不同；每行数量为正。"""
    problem = _validate_common(payload)
    if problem:
        return problem
    source = str(payload.get("loccod") or "").strip()
    target = str(payload.get("to_loccod") or "").strip()
    if not source or not target:
        return "RL needs both loccod and to_loccod"
    if source == target:
        return "RL loccod and to_loccod are the same location"
    for index, item in enumerate(payload["items"], start=1):
        if _dec(item.get("qty")) <= 0:
            return f"line {index} qty {item.get('qty')!r} is not valid for RL"
        if str(item.get("loccod") or source).strip() != source:
            return f"line {index} loccod differs from the header source location"
    return None


def book_row(account_dir) -> Optional[Dict[str, str]]:
    """ISRUN 里 RL 那一行（DOCTYP RL、PREFIX RL）：``{prefix, jnltyp, depcod}``；没有或有几行不同 → None。"""
    table = account_rules._open(account_dir, "ISRUN")
    if table is None:
        return None
    try:
        rows = [r for r in S.live_rows(table)
                if account_rules._gv(r, "DOCTYP") == TRANSFER and account_rules._gv(r, "PREFIX") == TRANSFER]
        found = {account_rules._gv(r, "JNLTYP") for r in rows}
        depcod = account_rules._gv(rows[0], "DEPCOD") if rows else ""
    finally:
        table.close()
    if len(found) != 1:
        return None
    return {"prefix": TRANSFER, "jnltyp": found.pop() or "", "depcod": depcod}


@S.entry("write_transfer", write=True)   # 写单入口（ADR-029）：整张单同一份大表只读一次，写盘时清空
def write_transfer(
    payload: Dict[str, Any],
    account_dir: str | Path,
    *,
    userid: str = S.PEARNLY_USERID,
    depcod: str = "",
    selected_dir: str = "",
    expected_company: str = "",
    today: Optional[_dt.date] = None,
    **_ignored,
) -> DbfWriteResult:
    """把一张调拨直写进账套 DBF（同 :func:`dbf_stock.write_stock_entry` 的签名与两道账套闸）。失败整体回滚，绝不留半截单。"""
    clock = StepClock(DIRECTION)
    problem = validate(payload)
    if problem:
        return DbfWriteResult(False, error_code=ERR_VALIDATION, error=problem)
    remarks_error = dbf_remarks.problem(payload["items"])
    if remarks_error:
        return DbfWriteResult(False, error_code=remarks_error[0], error=remarks_error[1])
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
    book = book_row(account_dir)
    if book is None:
        return DbfWriteResult(False, error_code=ERR_BOOK, error="no single RL book (DOCTYP RL) in ISRUN")
    depcod = account_rules.department(depcod, book["depcod"])  # 单头与两行明细同一个部门，没给的照单据簿默认（12-22，原来整个丢掉）
    source, target = str(payload["loccod"]).strip(), str(payload["to_loccod"]).strip()
    known = stock_location.warehouses(account_dir)
    missing = sorted(code for code in (source, target) if code not in known)
    if missing:
        return DbfWriteResult(False, error_code=ERR_LOCATION,
                              error=f"location {', '.join(missing)} is not in this account set's location table (ISTAB 21)")
    if stock_location._file(account_dir, stock_location.TABLE) is None:
        return DbfWriteResult(False, error_code=ERR_LOCATION, error="this account set has no STLOC table")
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
    # 不许负库存的账套：调出仓按销货同一个规则核（调入那边是加，不核）
    short = stock_guard.shortages(account_dir, [{**item, "item_mode": "stock_sale"} for item in items], [source] * len(items),
                                  new_rows=False) \
        or new_item_shortages(account_dir, items, found, lambda item: True, source)  # 要新建的存货调出仓结存是 0
    if short:
        return stock_guard.refusal(account_dir, short)
    refusal = guided.new_item_units(account_dir, [(index, item) for index, item in enumerate(items, start=1)
                                                  if found[index - 1] is None])
    if refusal:
        return DbfWriteResult(False, error_code=refusal.code, error=refusal.detail, choice=refusal.choice)
    remark = _fit(payload.get("remark") or "", 50)
    clock.lap("checks")
    docnum = ""
    rec = W.Recorder(account_dir)  # 照写（12-03）：记进记录器，一次交 runner 共享写
    try:
        with W.recording(rec):  # 只包「算清单」：本单新建的存货经 W.pending 读得到
            today = today or _dt.date.today()
            create_new_items(account_dir, items, found, userid=userid, acccod=str(payload.get("stock_acccod") or "").strip(),
                             rec=rec)
            docnum, following = native_docnum(account_dir, TRANSFER, TRANSFER)  # 原生流水号（用户 11-18 定 D5）
            chain_out: dict = {}
            docnum, lines, moves = _write(account_dir, docdate_be, docdat, remark, items, found, source, target,
                                          userid=userid, depcod=depcod, today=today, docnum=docnum, chain_out=chain_out, rec=rec)
            set_running(account_dir, TRANSFER, TRANSFER, following, rec)
            try:
                expected, notes = stock_location.apply(account_dir, moves, rec=rec)
            except stock_location.LocationError as exc:
                raise _WriteError(str(exc), ERR_LOCATION) from exc
            chain_expected = stock_chain.write(account_dir, chain_out.get("after", {}), chain_out.get("values", {}), rec=rec)
            # 按台号码：一对明细同一个行号，说明挂一次
            remarks = dbf_remarks.write(account_dir, docnum, enumerate(items, start=1), rec=rec)
            price_digits.check_quantities(account_dir, rec)
            created = _created(rec)
            clock.lap("plan")
    except Exception as exc:  # 记录阶段失败：一个字节没写
        clock.lap("failed_step")
        clock.log(docnum, "not_written")
        log.exception("stock transfer plan failed, nothing written")
        return DbfWriteResult(False, error_code=_error_code(exc), error=str(exc),
                              evidence=exc.evidence if isinstance(exc, _WriteError) else None)

    def verify(applied) -> None:
        clock.lap("write")
        _verify_created(account_dir, created)
        _verify(account_dir, docnum, found, source, target, depcod)
        check_remarks(account_dir, docnum, remarks)
        try:
            stock_location.verify(account_dir, expected)
        except stock_location.LocationVerifyError as exc:
            raise _WriteError(str(exc), ERR_VERIFY, exc.evidence) from exc
        chain_problems = stock_chain.verify(account_dir, chain_expected)
        if chain_problems:
            raise _WriteError("; ".join(chain_problems[:5]), ERR_VERIFY)
        clock.lap("verify")
        _verify_index(account_dir, cdx_reindex.TAG_STCRD_DOC, docnum, shared=True)
        clock.lap("index_check")

    failed, checked = commit(rec, verify, clock, docnum, "stock transfer")
    if failed is not None:
        return failed
    clock.log(docnum, "ok")
    return DbfWriteResult(True, docnum=docnum, line_modes=lines, notes={**(notes or {}), **checked} or None)


def _write(account_dir, docdate_be, docdat, remark, items, found, source, target, *, userid, today, depcod="", docnum="", chain_out=None,
           rec: W.Recorder):
    """单头 + 成对明细 → (单号, 逐行结果, 各仓结存变动)。``chain_out``：分仓计价账套写后两个仓的批次链（``stock_chain``）。"""
    if not docnum:
        head = _open(account_dir, "STTRN", dbf.READ_ONLY)
        try:
            docnum = _next_docnum(head, TRANSFER, docdate_be, account_dir=account_dir)
        finally:
            head.close()
    lines: List[Dict] = []
    moves: List[stock_location.Move] = []
    # 原生调拨两行都带批次指针（主档当前那一批，11-18 实录 RL0000004）；Express 之后重算批次链时把调拨算进链里
    from .stock_costing import average_cost as _cost, lot_heads as _lot_heads, standard_cost  # 与库存单、销货、进货共用一套取价
    heads = _lot_heads(account_dir, {match["stkcod"] for match in found if match})
    # 分仓计价的账套（ISINFO.LOC_COST = Y）原生调拨带金额：两行按出库成本计价，调入那一行成为调入仓的新一批（11-18 先进先出、分仓计价测试账套
    # 实录 RL2300610；不分仓计价的 70EXP 实录 RL0000004 两行都不带金额）
    loc_cost = str((account_rules._first(account_dir, "ISINFO") or {}).get("LOC_COST") or "").strip().upper() == "Y"
    # 分仓计价且有 STLOC：两个仓各自的批次链（11-19 实录）——调出行记调出仓的链写前结存与指针、按调出仓的批取价（先进先出），
    # 调入那一批成为调入仓链上最新的一批；写后两个仓的链记进 STLOC，主档抄哪个仓见 ``stock_chain.master_place``
    by_place = loc_cost and stock_chain.applies(account_dir)
    codes = {match["stkcod"] for match in found if match}
    chains = stock_chain.read(account_dir, {(code, loc) for code in codes for loc in (source, target)}) if by_place else {}
    # 每件存货按自己的计价方法（存货科目组 ISACC.METHOD）走链，与出库同一套（``stock_chain.take`` / ``put``，12-23）
    methods = stock_chain.methods(account_dir, codes, rec.pending("STMAS")) if by_place else {}
    place_lots: dict = {}
    digits = price_digits.places(account_dir)
    cards = stock_chain.Cards(account_dir)  # 这张单共用的库存卡：同一件存货只读一次
    standards = {code: standard_cost(account_dir, code) for code in codes} if by_place else {}
    # 原生存单即重算当天（``stock_chain`` 11-20 实录）：调出行（4）排到调出仓当天已有某一行之前时记排到那里时的状态、按那时的批取价
    # 单据日之后已有明细的（补录以前日期，12-24 D-102）同样记那天的状态；调入行只管这一种
    sources = {(code, source) for code in codes if chains.get((code, source)) and chains[code, source].kept} if by_place else set()
    targets = {(code, target) for code in codes if chains.get((code, target)) and chains[code, target].kept} if by_place else set()
    day = stock_chain.day_rows(account_dir, sources | targets, docdat, cards=cards) if by_place else {}
    for key in day:   # 没批号的仓、当天已有它自己的行：接着当天的走，不从年初起（同 ``stock_costing.Book``）
        chains[key] = stock_chain.joined(account_dir, key, chains[key], day[key], docdat, method=methods[key[0]], digits=digits,
                                         standard=standards[key[0]], cards=cards)
    fifo = {key: chain for key, chain in chains.items() if chain.kept and chain.head and methods[key[0]] == stock_chain.FIFO}
    for key, (chain, lots) in stock_chain.fifo_cards(account_dir, fifo, cards=cards).items():
        chains[key], place_lots[key] = chain, lots
    late = stock_chain.back_rows(account_dir, sources | targets, docdat, day, cards=cards) if by_place else {}
    early_state: dict = {}
    in_state: dict = {}
    behind: set = set()   # 后面已有明细的存货：旧行要跟着重算
    own: list = []        # 本单按仓走的各行：(链, 行型, 行号, 带符号数量, 货值, 这一批的单价, 写前的链)
    shown_at: dict = {}   # 主档的批次栏抄的是哪个仓的链
    place_values: dict = {}
    changes: dict = {}    # 调入补回负结存的差额：存货 → VALCHG
    refill_accounts: dict = {}   # 存货 → (存货科目, 成本科目)；没配 = None；定期盘存 = ()
    total = Decimal(0)
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)  # 只取栏目；行记进记录器
    try:
        for seq, (item, match) in enumerate(zip(items, found), start=1):
            stkcod = match["stkcod"]
            units = stock_units.resolve(account_dir, stkcod, str(item.get("unit") or ""), _dec(item.get("qty")),
                                        item.get("factor"), printed=True)  # 主档没有的单位照票面记（12-24 真机 RL0000004）
            unit_cost = price_digits.rounded(_cost(account_dir, match), digits) if loc_cost else Decimal(0)
            value = (abs(units.base_qty) * unit_cost).quantize(Decimal("0.01"), ROUND_HALF_UP) if loc_cost else Decimal(0)
            out_key, in_key = (stkcod, source), (stkcod, target)
            # 两个仓都记着链才按仓走（老账套有的存货链在主档上，``stock_chain.Chain.kept``）
            by_wh = by_place and chains[out_key].kept and chains[in_key].kept
            method = methods.get(stkcod, "")
            lot = stock_chain.lot_id(docdat, S.STCRD_POSOPR_TRANSFER_IN, docnum, seq)
            out_before, out_after, out_lots = None, None, []
            if by_wh:
                order = stock_chain.order_of(S.STCRD_POSOPR_TRANSFER_OUT, docnum, seq)
                if out_key not in early_state:
                    then = stock_chain.place_of(account_dir, out_key, chains[out_key], day.get(out_key), order, docdat, late.get(out_key),
                                                method=method, digits=digits, standard=standards[stkcod], cards=cards)
                    if then:
                        early_state[out_key] = then
                qty_out = abs(units.base_qty)
                now, now_lots = chains[out_key], place_lots.get(out_key, [])
                out_before, before_lots = early_state.get(out_key, (now, now_lots))
                value, out_after, out_lots = stock_chain.take(out_before, qty_out, method=method, digits=digits, lots=before_lots,
                                                              standard=standards[stkcod])
                unit_cost = value / qty_out if qty_out else Decimal(0)
                if out_key in early_state:
                    early_state[out_key] = (out_after, out_lots)
                    _own, out_after, out_lots = stock_chain.take(now, qty_out, method=method, digits=digits, lots=now_lots, standard=standards[stkcod])
                    out_after = stock_chain.taken_there(now, out_after, value, method=method)
                if in_key not in in_state:
                    then = stock_chain.place_of(account_dir, in_key, chains[in_key], day.get(in_key),
                                                stock_chain.order_of(S.STCRD_POSOPR_TRANSFER_IN, docnum, seq), docdat, late.get(in_key),
                                                method=method, digits=digits, standard=standards[stkcod], adding=True, cards=cards)
                    if then:
                        in_state[in_key] = then
            total += value * 2 if loc_cost else value  # 原生单头货值 = 两行（调出 + 调入）之和（11-20 实录 RL2300610：2 × 712.8 = 1,425.6）
            for posopr, here, other, sign in ((S.STCRD_POSOPR_TRANSFER_OUT, source, target, -1),
                                              (S.STCRD_POSOPR_TRANSFER_IN, target, source, 1)):
                row = account_rules.localize_stcrd(account_dir, {
                    "STKCOD": stkcod, "DOCNUM": docnum, "SEQNUM": S.seqnum_text(seq), "DOCDAT": docdat,
                    "POSOPR": posopr, "PEOPLE": other, "DEPCOD": depcod, "TRNQTY": float(units.qty), "TFACTOR": 1.0,
                    "UNITPR": 0.0, "TRNVAL": 0.0, "XTRNQTY": float(units.base_qty),
                    "MREMBAL": float(_dec(match["mrembal"])), "MREMVAL": float(_dec(match["mremval"])),
                    "STKDES": remark or _fit(str(item.get("name") or ""), 50), "REIMBURSE": "\x00",
                    "MLOTNUM": stock_chain.row_head(heads.get(stkcod, ""), match["mrembal"]),
                }, units.unit, here, keep_text=bool(remark))  # 有说明写说明（原生），没有才照主档品名
                if by_wh and sign < 0:  # 调出行：调出仓的链写前结存与指针（排到当天已有行之前的记排到那里时的状态）
                    row.update({"MREMBAL": float(out_before.bal), "MREMVAL": float(out_before.val),
                                "MLOTNUM": stock_chain.row_head(stock_chain.stored_head(out_before), out_before.bal)})
                stock_units.stamp(row, units)
                if loc_cost:
                    # 单价是明细那个单位的（每打），每个的在 XUNITPR（12-24 真机 RL2300611：每箱 1,200、每个 300）
                    priced = {"UNITPR": float(price_digits.rounded(unit_cost * units.factor, digits)), "TRNVAL": float(value),
                              "XUNITPR": float(price_digits.rounded(unit_cost, digits)), "XTRNVAL": float(value),
                              "NETVAL": float(value) if sign > 0 else 0.0}
                    if sign > 0:  # 调入那一行成为新的一批（批号：日期 + 3 + 单号行号）
                        priced.update({"MLOTNUM": lot,
                                       "MREMBAL": float(units.base_qty), "MREMVAL": float(value),
                                       "LOTBAL": float(units.base_qty), "LOTVAL": float(value),
                                       "LUNITPR": float(stock_chain.lot_price(value, abs(units.base_qty), digits))})
                    in_before = in_state[in_key][0] if in_key in in_state else chains[in_key]
                    if by_wh and sign > 0 and (in_before.head or method == stock_chain.AVERAGE):
                        # 调入仓已经有链：照原生记它写前的链与指针；先进先出的空链记本单这一批自己（原生 RL2300610），平均的空链记 B/F
                        # （12-23 客户账套副本 6 千多行调入明细）
                        priced.update({"MREMBAL": float(in_before.bal), "MREMVAL": float(in_before.val),
                                       "MLOTNUM": stock_chain.row_head(stock_chain.stored_head(in_before), in_before.bal)})
                    row.update(priced)
                change = Decimal(0)
                if by_wh and sign > 0 and method == stock_chain.AVERAGE and in_before.bal < 0:
                    # 平均成本、调入把这个仓的负结存补回来：剩下的按这批单价重定，差额记在调入行（12-26 真机 B5、12-27 真机 RLb：卖超 3、
                    # 调入 10 × 200，VALCHG -600，总货值与这个仓的货值同减），并长出一张只有两行的凭证（``stock_recost.refill_voucher``）
                    placed, _ = stock_chain.put(in_before, abs(units.base_qty), value, lot, method=method, digits=digits)
                    change = (placed.val - in_before.val - value).quantize(Decimal("0.01"), ROUND_HALF_UP)
                    if change and _refill_accounts(account_dir, stkcod, refill_accounts, rec=rec) is None:
                        from . import stock_recost
                        # 科目组没配存货 / 成本科目：差额没有凭证可记，照以前的写法不记，单子照写、提示
                        stock_recost.note_left(rec, stkcod, docdat, stock_recost.WHY_VOUCHER)
                        change = Decimal(0)
                    if change:
                        changes[stkcod] = changes.get(stkcod, Decimal(0)) + change
                        row["VALCHG"] = float(change)
                if by_wh:
                    key = out_key if sign < 0 else in_key
                    own.append((key, posopr, seq, sign * abs(units.base_qty), value,
                                stock_chain.lot_price(value, abs(units.base_qty), digits) if sign > 0 else Decimal(0),
                                out_before if sign < 0 else in_before, change))
                    if sign < 0:
                        chains[key], place_lots[key] = out_after, out_lots
                    else:
                        moved_in = {"method": method, "digits": digits}
                        was = chains[key]
                        if method == stock_chain.FIFO and was.marked:
                            behind.add(stkcod)   # 先进先出、调入仓卖超过：回头补足那几张（同进货，``stock_costing.Book.finish``）
                        if key in in_state:
                            in_state[key] = stock_chain.put(in_state[key][0], abs(units.base_qty), value, lot, lots=in_state[key][1], **moved_in)
                        chains[key], place_lots[key] = stock_chain.put_behind(
                            chains[key], abs(units.base_qty), value, lot, lots=place_lots.get(key, []), late=key in in_state, **moved_in)
                        owed = -(was.held if was.held is not None else Decimal(0))
                        if method == stock_chain.FIFO and owed > 0 and key not in in_state and chains[key].head == lot:
                            chains[key] = replace(chains[key], bal=max(chains[key].bal - owed, Decimal(0)))   # 旧单补不成时的保底，同 ``Book.add``
                        elif method == stock_chain.AVERAGE and key in in_state:
                            chains[key] = replace(chains[key], val=was.val + value + change)   # 差额按它那天算，同 ``Book.add``
                    place_values[key] = place_values.get(key, Decimal(0)) + sign * value + change
                rec.append("STCRD", _filtered(table, row))
                # 分仓计价：两个仓的期桶金额随货值增减、都记最后变动日（12-24 实录 RL2300611）；不分仓计价照旧不动金额、日期栏
                moves.append(stock_location.Move(stkcod, here, sign * units.base_qty, sign * value + change if loc_cost else Decimal(0),
                                                 docdat, stock_location.KIND_TRANSFER_COSTED if loc_cost
                                                 else stock_location.KIND_TRANSFER))
            if by_wh and stkcod not in behind:
                # 这张调拨后面两个仓里已有这件货的明细（补录以前日期，或排到当天已有行之前）：行都记完之后旧行跟着重算（``_recost``）
                orders = {out_key: stock_chain.order_of(S.STCRD_POSOPR_TRANSFER_OUT, docnum, seq),
                          in_key: stock_chain.order_of(S.STCRD_POSOPR_TRANSFER_IN, docnum, seq)}
                if any(late.get(key) or any(row.order > order for row in day.get(key, ())) for key, order in orders.items()):
                    behind.add(stkcod)
            if by_wh:
                shown = stock_chain.master_place(chains[out_key], chains[in_key])
                shown_at[stkcod] = out_key if shown is chains[out_key] else in_key
                stock_sale.move_stmas(account_dir, stkcod, 0, change, fields={"MLOTNUM": stock_chain.stored_head(shown)},
                                      lots=(shown.bal, shown.val), rec=rec)
            if loc_cost:  # 分仓计价的原生调拨把主档最后变动日推到单据日（12-23，语料界面录 6 件全是）；不分仓计价的主档一栏不动（10-26 实录）
                stock_sale.mark_moved(account_dir, stkcod, docdat, rec=rec)
            lines.append(dbf_detail.line_mode(seq, str(item.get("name") or ""), stkcod, mode=stock_sale.ITEM_MODE))
    finally:
        table.close()
    if behind:
        moves += _recost(account_dir, docnum, docdat, [row for row in own if row[0][0] in behind], chains, place_lots, place_values,
                         shown_at, rec=rec)
    if not by_place:
        from . import glbal_mark, stock_recost
        moved: dict = {}
        for seq, match in enumerate(found, start=1):
            qty = next(abs(move.qty) for move in moves[2 * (seq - 1):2 * seq])
            moved.setdefault(match["stkcod"], []).extend(
                (stock_chain.lot_id(docdat, posopr, docnum, seq), place, sign * qty, Decimal(0))
                for posopr, place, sign in ((S.STCRD_POSOPR_TRANSFER_OUT, source, -1), (S.STCRD_POSOPR_TRANSFER_IN, target, 1)))
        more, entries = stock_recost.recount_after_transfer(account_dir, docdat, moved, rec=rec)
        moves += more
        if entries:
            rec.extend(glbal_mark.ops(account_dir, entries))
    if by_place and chain_out is not None:
        chain_out.update({"after": {key: chains[key] for key in place_values}, "values": place_values})
    if changes:
        _refill_journal(account_dir, docnum, docdat, changes, refill_accounts, depcod, rec=rec)
    head = _open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        rec.append("STTRN", _filtered(head, {
            "DOCNUM": docnum, "DOCDAT": docdat, "POSOPR": S.STCRD_POSOPR_TRANSFER_OUT, "PEOPLE": target, "DEPCOD": depcod, "REMARK": remark,
            "LOCCOD": source, "TRNVAL": float(total), "NXTSEQ": str(len(items)), "DOCSTAT": "N", "USERID": userid, "CHGDAT": today}))
    finally:
        head.close()
    return docnum, lines, moves


def _recost(account_dir, docnum, docdat, own, chains, place_lots, place_values, shown_at, *, rec) -> list:
    """补录的调拨（后面两个仓里已有这件货的明细）：旧行跟着重算，同进货、销货、库存单（``stock_costing.Book.finish`` /
    ``stock_recost``；12-26 真机第 6 组 w2：补录 12-04 调拨 01 → 02 后，01 仓 12-06 的出库 598.80 → 1,798.80，02 仓的旧单不变）。

    调拨自己的两行照上面算好的不动：这里只把它们（各自写前的链、写后的链）交给 ``Book``，由它重走后面的旧行、改旧库存卡与旧凭证、
    把走完的链与货值变动并回来。重算不了的链照旧（回执记一条），不拦单。→ 各仓当期货值的增减。"""
    from . import glbal_mark, stock_costing
    if not own:
        return []
    book = stock_costing.Book(account_dir, docnum, docdat, {row[0] for row in own}, rec=rec)
    for key, posopr, seq, signed, value, price, before, change in own:
        if not book.kept(key):
            return []
        head = stock_costing.lot_number(docdat, posopr, docnum, seq)
        book.mine.setdefault(key, []).append(stock_chain.DayRow(key[0], key[1], stock_chain.order_of(posopr, docnum, seq), "", Decimal(0),
                                                               Decimal(0), signed, value, price))
        book.befores.setdefault(key, {})[head] = before
        book.line_changes[head] = change
    for key in book.mine:
        book.chains[key], book.lots[key] = chains[key], list(place_lots.get(key, []))
        book.unread.pop(key, None)
        book.place_values[key] = place_values.get(key, Decimal(0))
        book.master_slot[key[0]] = shown_at.get(key[0], key)
    settled = book.finish()
    for key in book.place_values:   # 本单两个仓，加上旧调拨接着带到的别的仓
        chains[key], place_lots[key], place_values[key] = book.chains[key], book.lots.get(key, []), book.place_values[key]
    if settled.entries:
        rec.extend(glbal_mark.ops(account_dir, settled.entries))   # 改到的旧凭证：科目余额对应格标待重算（调拨自己不过账）
    return settled.moves


def _refill_accounts(account_dir, stkcod: str, known: dict, *, rec):
    """差额记到哪两个科目：(存货, 成本)；科目组没配齐回 None；定期盘存的账套不记存货、没有凭证，回空。"""
    from . import stock_recost
    from .dbf_stock import _perpetual

    if stkcod not in known:
        try:
            known[stkcod] = stock_sale.stock_accounts(account_dir, stock_recost.groups(account_dir, {stkcod}).get(stkcod, "")) \
                if _perpetual(account_dir) else ()
        except stock_sale.StockItemNotFound:
            known[stkcod] = None
    return known[stkcod]


def _refill_journal(account_dir, docnum, docdat, changes: Dict[str, Decimal], accounts: dict, depcod: str, *, rec) -> None:
    """调入补回负结存的差额记进凭证（``stock_recost.refill_voucher``）。"""
    from . import glbal_mark, stock_recost

    moved: Dict[str, Decimal] = {}
    for code, change in changes.items():
        if not accounts[code]:   # 定期盘存
            continue
        inventory, cost = accounts[code]
        moved[inventory] = moved.get(inventory, Decimal(0)) + change
        moved[cost] = moved.get(cost, Decimal(0)) - change
    written = []
    for table, row in stock_recost.refill_voucher(account_dir, docnum, docdat, moved, depcod):
        opened = _open(account_dir, table, dbf.READ_ONLY)
        try:
            stamp = S.journal_stamp(opened, {}) if table == "GLJNLIT" else {}
            rec.append(table, {**_filtered(opened, row), **stamp}, native=table == "GLJNLIT")
        finally:
            opened.close()
        if table == "GLJNLIT":
            written.append({"ACCNUM": row["ACCNUM"], "DEPCOD": row.get("DEPCOD") or "", "VOUDAT": docdat})
    rec.extend(glbal_mark.ops(account_dir, written))


def _verify(account_dir, docnum: str, found, source: str, target: str, depcod: str = "") -> None:
    """读回：单头一行（调出 / 调入仓、部门对）；每行明细的部门同单头；每个行号恰好一对（调出 4 在调出仓、调入 3 在调入仓、同一件品、同数量）；
    没有凭证——调入补回负结存记了差额的例外（永续盘存）：正好一张，借贷平、记的不少于差额。"""
    from .dbf_stock import _perpetual

    def fail(what, table):
        raise _WriteError(f"stock transfer {docnum}: {what}", ERR_VERIFY,
                          {"kind": "readback_verify", "table": table, "docnum": docnum})

    head = _open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        heads = [r for r in stock_location.rows_where(account_dir, head, "STTRN", "DOCNUM", {docnum}) if (r.DOCNUM or "").strip() == docnum]
        if len(heads) != 1 or (heads[0].LOCCOD or "").strip() != source or (heads[0].PEOPLE or "").strip() != target:
            fail(f"{len(heads)} header rows or wrong locations", "STTRN")
        if account_rules.has_field(head, "DEPCOD") and account_rules._gv(heads[0], "DEPCOD") != depcod:  # 老账套没有这一栏就没写
            fail(f"department {account_rules._gv(heads[0], 'DEPCOD')!r}, expected {depcod!r}", "STTRN")
    finally:
        head.close()
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    try:
        pairs: Dict[str, list] = {}
        kept = account_rules.has_field(table, "DEPCOD")
        changed = account_rules.has_field(table, "VALCHG")
        refilled, several = Decimal(0), 0
        for r in stock_location.rows_where(account_dir, table, "STCRD", "DOCNUM", {docnum}):
            if (r.DOCNUM or "").strip() == docnum:
                if kept and account_rules._gv(r, "DEPCOD") != depcod:
                    fail(f"detail department {account_rules._gv(r, 'DEPCOD')!r}, expected {depcod!r}", "STCRD")
                refilled += _dec(r.VALCHG) if changed else Decimal(0)
                several += bool(changed and _dec(r.VALCHG))
                pairs.setdefault(str(r.SEQNUM or "").strip(), []).append(
                    ((r.POSOPR or "").strip(), (r.LOCCOD or "").strip(), (r.STKCOD or "").strip(), _dec(r.XTRNQTY)))
    finally:
        table.close()
    if len(pairs) != len(found):
        fail(f"{len(pairs)} line pairs, expected {len(found)}", "STCRD")
    for seq, match in enumerate(found, start=1):
        rows = sorted(pairs.get(str(seq), []))
        code = str(match["stkcod"]).strip()
        if len(rows) != 2 or [(row[0], row[1], row[2]) for row in rows] != [
                (S.STCRD_POSOPR_TRANSFER_IN, target, code), (S.STCRD_POSOPR_TRANSFER_OUT, source, code)] \
                or rows[0][3] != rows[1][3]:
            fail(f"line {seq} is not a matching transfer pair: {rows}", "STCRD")
    journal = _open(account_dir, "GLJNL", dbf.READ_ONLY)
    try:
        heads = sum((r.VOUCHER or "").strip() == docnum for r in stock_location.rows_where(account_dir, journal, "GLJNL", "VOUCHER", {docnum}))
        # 有差额就该正好一张；几件货的差额刚好对消时可以没有；没有差额、定期盘存的账套没有
        due = {0} if not several or not _perpetual(account_dir) else {1} if refilled else {0, 1}
        if heads not in due:
            fail(f"{heads} journal vouchers for a cost change of {refilled}", "GLJNL")
    finally:
        journal.close()
    if heads:
        entries = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
        try:
            lines = [_dec(r.AMOUNT) * (1 if str(r.TRNTYP or "").strip() == S.TRNTYP_DEBIT else -1)
                     for r in stock_location.rows_where(account_dir, entries, "GLJNLIT", "VOUCHER", {docnum}) if (r.VOUCHER or "").strip() == docnum]
        finally:
            entries.close()
        less = sum((amount for amount in lines if amount < 0), Decimal(0))
        if abs(sum(lines, Decimal(0))) > Decimal("0.005") or less > -abs(refilled) + Decimal("0.005"):
            fail(f"voucher lines {lines} do not carry a cost change of {refilled}", "GLJNLIT")


__all__ = ["DIRECTION", "TRANSFER", "book_row", "validate", "write_transfer"]
