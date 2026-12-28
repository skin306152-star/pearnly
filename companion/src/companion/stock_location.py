# -*- coding: utf-8 -*-
"""按载荷写指定仓库（载荷 4，2026-10 ERP 前台）：明细行 / 表头带 Express 仓库码 ``loccod`` 的单，库存行写进那个仓，并照
Express 自己的记法维护各仓结存 STLOC。

**契约**：载荷 ``items[]`` 每行可带 ``loccod``（≤4 字的 Express 仓库码），表头 ``loccod`` 是行的默认；服务端给带了任意
``loccod`` 的载荷盖 ``payload_version = 4``。仓库码必须在代码表 ISTAB（TABTYP = 21）里，否则整单不写、回 ``ERR_LOCATION``，
不回落主仓。行与表头都没带的行照旧写主仓 ISINFO.MAINLOC。

**不论带没带仓库码，账套有 STLOC 就按实际写入的仓维护**（出入库第一期，10-25）：原来一个 ``loccod`` 都没带的载荷（Cowork
的推送全是）不碰 STLOC，于是 Express 的各仓结存与 STCRD 对不上（Express 自己录单时两边一起记）。现在照 Express 的记法记进
主仓那一行，随单新建的物料补 STLOC 行。账套没有 STLOC 表（很老的账套）时没带仓库码的单照旧不碰；带了仓库码的照旧整单拒写。

**STLOC 怎么记**（2026-10-22 用事务所 5 套真账只读核对：6902ASC、69SPP206（02 / 30 两仓都在动）、68BRTKCC、69ASIM、
69MANAC7；不带符号未知的单别时 LOCBAL、QTY{期}、VAL{期} 三项与 STCRD 逐仓累计一致率 99.9%～100%，差的几行是人工改过的）：

- 一行 = 一件库存品 × 一个仓（只有 STKTYP = 0 的品有行）；
- ``LOCBAL = BEGBAL + Σ QTY{期}``（5 套 100%），``QTY{期}`` / ``VAL{期}`` = 该期该仓 STCRD 的带符号 XTRNQTY / XTRNVAL
  （进为正、出为负），期号是 ISPRD 的财年期号与 CY / NY 年槽（同余额表月桶，``fiscal_period``）；
- ``LPURDAT`` / ``LSELDAT`` / ``LMOVDAT`` = 该仓最后一次进货 / 销货 / 任何变动的单据日期（取较晚的那个）；
- ``LOCVAL``、``MLOTNUM``、``MREMBAL`` / ``MREMVAL``：不分仓计价的账套 Express 不维护（几乎恒 0），这里也不碰；分仓计价的账套
  （ISINFO.LOC_COST = Y）这几栏是这个仓的批次链与货值，库存单 / 调拨由 ``stock_chain`` 维护（11-19 实录）；
- 新行照真表的样子：品码、仓码、STKCLASS 抄商品主档、STATUS = 'A'，其余从 0 / 空起。

单据日期不在 ISPRD 两个年槽里：LOCBAL 与日期照记，期桶不写，原因随回执 ``notes.stloc_bucket_not_written`` 上报（同
APBAL / ARBAL 月桶的做法）。STCRD 行上的结存列（MREMBAL 等）与成本口径保持原样（全仓），本模块只管各仓结存。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import dbf

from . import account_rules
from . import cdx_lookup
from . import dbf_schema as S
from . import fiscal_period
from .logger import get_logger

log = get_logger(__name__)

ERR_LOCATION = "ERR_LOCATION"
TABLE = "STLOC"
WAREHOUSE_TABTYP = "21"
LOCCOD_MAX = 4
KIND_PURCHASE = "purchase"
KIND_SALE = "sale"
KIND_ISSUE = "issue"    # 库存单领用（OU 类）：减，只记 LMOVDAT
KIND_ADJUST = "adjust"  # 库存单调整（JU 类）：行上数量自带正负，只记 LMOVDAT
# 不记日期栏的调整：生产完工收货 PI（11-18 以为 JU / PI 原生都不改 LMOVDAT；11-24 JU 实录推翻、JU 改用 KIND_ADJUST，PI 待实录）
KIND_ADJUST_NATIVE = "adjust_native"
KIND_VOID = "void"      # 作废原单（dbf_void）：反向回滚，不动日期栏
KIND_TRANSFER = "transfer"  # 仓间调拨 RL（dbf_transfer）：数量自带正负，原生不动日期栏、不动金额栏，新建的行不带分类（实录 RL0000002）
KIND_TRANSFER_COSTED = "transfer_costed"  # 分仓计价账套的调拨（ISINFO.LOC_COST = Y）：期桶金额随货值增减，两个仓都记 LMOVDAT（12-24 实录 RL2300611）
KIND_HEAL = "heal"  # STLOC 缺行的存货补主仓那一行（``_heal``）：只补结存，不进期桶、不动日期栏
KIND_RETURN = "return"  # 收银退货单 SR 货回仓（dbf_refund）：增，只记 LMOVDAT（实录 SR0000001 与原单同一天，LSELDAT 动没动看不出，不碰）
_DATE_FIELD = {KIND_PURCHASE: "LPURDAT", KIND_SALE: "LSELDAT"}
_TOLERANCE = Decimal("0.000001")
SIGNED_POSOPR = (":", ";", "8")   # 盘点 TK（盘盈 : / 盘亏 ;）、不走原生簿的调整 JU：明细数量 XTRNQTY 自带正负（盘亏 / 减少为负）


class LocationError(Exception):
    """仓库码不合格 / 不在这套账的仓库代码表里 / 账套没有 STLOC：整单不写，回 ``ERR_LOCATION``。"""

    code = ERR_LOCATION


class LocationVerifyError(Exception):
    """写完读回 STLOC 与要写的不符：整单回滚（写路按读回失败回报）。"""

    def __init__(self, message: str, evidence: Optional[dict] = None) -> None:
        super().__init__(message)
        self.evidence = evidence


@dataclass(frozen=True)
class Move:
    """一行库存变动：哪件品、哪个仓、带符号的数量与货值（进为正）、单据日期、进货 / 销货。"""

    stkcod: str
    loccod: str
    qty: Decimal
    value: Decimal
    docdat: object
    kind: str


# ── 载荷 ────────────────────────────────────────────────────────────────────


def _given(value) -> bool:
    return value is not None and value != ""


def requested(payload: dict) -> bool:
    """载荷带没带仓库码（表头或任何一行）。没带的载荷整条写路与以前逐字节相同。"""
    payload = payload or {}
    if _given(payload.get("loccod")):
        return True
    return any(isinstance(item, dict) and _given(item.get("loccod")) for item in payload.get("items") or [])


def _code(value) -> Optional[str]:
    if not _given(value):
        return None
    if not isinstance(value, str):
        raise LocationError(f"loccod must be text: {value!r}")
    code = value.strip()
    if not code or len(code.encode(S.CODEPAGE, "replace")) > LOCCOD_MAX:
        raise LocationError(f"loccod {value!r} is not an Express location code")
    return code


def warehouses(account_dir) -> Dict[str, str]:
    """这套账的仓库代码表（ISTAB TABTYP = 21，不算软删的行）：{仓库码: 名称}。表缺是空字典。"""
    table = _open(account_dir, "ISTAB", dbf.READ_ONLY)
    if table is None:
        return {}
    try:
        out = {}
        for rec in S.live_rows(table):
            if _text(rec, "TABTYP") == WAREHOUSE_TABTYP and _text(rec, "TYPCOD"):
                out[_text(rec, "TYPCOD")] = _text(rec, "TYPDES") or _text(rec, "SHORTNAM")
        return out
    finally:
        table.close()


def plan(account_dir, payload: dict) -> Optional[List[Optional[str]]]:
    """每一行明细写进哪个仓（行的 ``loccod``，没有用表头的；都没有是 None = 主仓，同以前）。载荷一个仓库码都没带时，账套有
    STLOC 就每行都是 None（写主仓、照样维护 STLOC），没有 STLOC 回 None（这一套账不维护各仓结存）。仓库码不合格或不在这套账的
    仓库代码表里抛 :class:`LocationError`（写前、动账套之前）。"""
    if not requested(payload):
        if not _file(account_dir, TABLE):
            return None
        return [None for _item in (payload or {}).get("items") or []]
    header = _code(payload.get("loccod"))
    items = [item if isinstance(item, dict) else {} for item in payload.get("items") or []]
    locations = [_code(item.get("loccod")) or header for item in items]
    wanted = {code for code in locations if code} | ({header} if header else set())
    known = warehouses(account_dir)
    missing = sorted(code for code in wanted if code not in known)
    if missing:
        raise LocationError(f"location {', '.join(missing)} is not in this account set's location table (ISTAB 21)")
    if not _file(account_dir, TABLE):
        raise LocationError("this account set has no STLOC table")
    return locations


def location_at(locations: Optional[List[Optional[str]]], index: int) -> Optional[str]:
    """第 ``index`` 行（从 0 起）的仓库码；没有计划或这一行没带是 None（写主仓）。"""
    if not locations or index >= len(locations):
        return None
    return locations[index]


def revert(item: Move) -> Move:
    """作废原单（``dbf_void``）：同一品、同一仓、同一期桶的反向变动；Express 作废时不动日期栏（LMOVDAT 等）。"""
    return Move(item.stkcod, item.loccod, -item.qty, -item.value, item.docdat, KIND_VOID)


def move(row: dict, kind: str) -> Move:
    """刚写的一条 STCRD 库存行 → 它在 STLOC 上的变动（进货为正、销货为负，数量 XTRNQTY、货值 XTRNVAL；进货行带着成本差额
    VALCHG 的一并算进货值，12-26 真机）。"""
    sign = Decimal(-1) if kind in (KIND_SALE, KIND_ISSUE) else Decimal(1)
    return Move(str(row["STKCOD"]).strip(), str(row["LOCCOD"]).strip(), sign * _dec(row.get("XTRNQTY")),
                sign * (_dec(row.get("XTRNVAL")) + _dec(row.get("VALCHG"))), row.get("DOCDAT"), kind)


# ── 写 ──────────────────────────────────────────────────────────────────────


def apply(account_dir, moves: Iterable[Move], *, rec) -> Tuple[Dict[tuple, dict], dict]:
    """把这张单的库存变动记进 STLOC → (读回要核的各行终值, 回执 notes)。

    记进记录器 ``rec``（``shared_write.Recorder``，照写全路径，12-04）、不落盘：已有的行结存 LOCBAL 与期桶记成按增量加、日期栏记成
    取较晚（:func:`record_moves`；Express 同时存同一件品时两边的数都算进去，不再整单撤回重写——12-04 真机 13 次撞在 LOCBAL），
    新行记成追加。无并发时与以前的直写逐字节相同（增量带读到的旧值与算好的新值，runner 锁内仍是旧值就照写新值）。
    回的终值是按读到的值算的；读回时增量 / 取较晚的栏以 runner 回报的锁内结果为准（``shared_write.reported``）。"""
    moves = list(moves)
    if not moves:
        return {}, {}
    calendar = fiscal_period.load(account_dir)
    totals: Dict[tuple, dict] = {}
    skipped = []
    for item in moves:
        slot = totals.setdefault((item.stkcod, item.loccod), {"qty": Decimal(0), "buckets": {}, "dates": {}, "kinds": set()})
        slot["qty"] += item.qty
        slot["kinds"].add(item.kind)
        period = calendar.locate(item.docdat) if (calendar and item.docdat) else None
        if period is None:
            skipped.append(str(item.docdat))
        else:
            qty_field, val_field = f"QTY{period.suffix}", f"VAL{period.suffix}"
            buckets = slot["buckets"]
            buckets[qty_field] = buckets.get(qty_field, Decimal(0)) + item.qty
            if item.kind != KIND_TRANSFER:
                buckets[val_field] = buckets.get(val_field, Decimal(0)) + item.value
        if item.kind == KIND_TRANSFER_COSTED:
            stamped = ("LMOVDAT",)
        elif item.kind in (KIND_VOID, KIND_TRANSFER, KIND_ADJUST_NATIVE):
            stamped = ()
        else:
            stamped = ("LMOVDAT", _DATE_FIELD.get(item.kind))
        for field in stamped:
            if field and item.docdat and (slot["dates"].get(field) is None or item.docdat > slot["dates"][field]):
                slot["dates"][field] = item.docdat
    classes = _stock_classes(account_dir, {key[0] for key in totals}, rec)
    expected: Dict[tuple, dict] = {}
    table = _open(account_dir, TABLE, dbf.READ_ONLY)
    if table is None:
        raise LocationError("this account set has no STLOC table")
    try:
        fields = {name.upper() for name in table.field_names}
        seen = set()
        rows = list(rows_where(account_dir, table, TABLE, "STKCOD", {key[0] for key in totals}))
        # 本单前面已经记下要新建的行（同一个记录器里第二次调到这里：作废先退各仓结存、后面旧行重算再记一次货值）也算有行：
        # 不再补一遍主档结存、不为同一品 × 仓再新建一行（12-27 审查：以前只看盘上的行，会补出两条主仓行、结存翻倍）
        waiting = {(str(values.get("STKCOD") or "").strip(), str(values.get("LOCCOD") or "").strip()): (handle, values)
                   for handle, values in (rec.pending_items(TABLE) if hasattr(rec, "pending_items") else ())}
        stocked = {_text(row, "STKCOD") for row in rows} | {key[0] for key in waiting}  # STLOC 有行（任何仓）的存货（只看本单的品）
        _heal(account_dir, totals, stocked, rec)
        for row in rows:
            key = (_text(row, "STKCOD"), _text(row, "LOCCOD"))
            if key not in totals or key in seen:
                continue
            seen.add(key)
            values = _updated(_Current(row, rec), totals[key], fields)
            record_moves(rec, row, values, totals[key])
            expected[key] = values
        for key in [key for key in totals if key not in seen]:
            if key in waiting:   # 并进本单已经记下要新建的那一行
                handle, held = waiting[key]
                values = _updated(held, totals[key], fields)
                rec.update(handle, values)
                expected[key] = values
                continue
            values = _updated(None, totals[key], fields)
            transfer_only = totals[key]["kinds"] <= {KIND_TRANSFER, KIND_TRANSFER_COSTED}
            new_row = {"STKCOD": key[0], "LOCCOD": key[1], "STATUS": "A",
                       **({} if transfer_only else {"STKCLASS": classes.get(key[0], "")}), **values}
            rec.append(TABLE, {name: value for name, value in new_row.items() if name.upper() in fields}, native=False)
            # 品×仓唯一：读表之后 Express 也首建了同一品×仓（同一件品第一次进同一个仓、两边同时存单）就撞上，撤回后重写时读到对方
            # 那一行改走按增量加（code review 1204 第 7 条）
            rec.unique(TABLE, "STKCOD", key[0], len(table), more=(("LOCCOD", key[1]),))
            expected[key] = values
    finally:
        table.close()
    notes = {}
    if skipped:
        why = f"document date {', '.join(sorted(set(skipped)))} is outside the fiscal calendar (ISPRD)"
        log.warning("STLOC 期桶未写（会计需人工补记）：%s", why)
        notes["stloc_bucket_not_written"] = why
    return expected, notes


def _heal(account_dir, totals: Dict[tuple, dict], stocked: set, rec) -> None:
    """存货在 STLOC 一行都没有、主档却有结存（10-22 前的 CC 写库存不维护 STLOC 留下的，11-20 实录 70EXP 测试账套 PN00063：
    原生录单时选不到它）：把本单之前的主档结存记进主仓那一行（随本单新建），之后原生就选得到、各仓结存也加得上主档。
    各写路都是先改主档、再记 STLOC，所以本单之前的结存 = 主档现结存 − 本单的变动。"""
    missing = {key[0] for key in totals} - stocked
    if not missing:
        return
    main = account_rules.main_location(account_dir)
    if not main:
        return
    table = _open(account_dir, "STMAS", dbf.READ_ONLY)
    if table is None:
        return
    try:
        balances = {}
        for row in rows_where(account_dir, table, "STMAS", "STKCOD", missing):
            code = _text(row, "STKCOD")
            if code in missing and code not in balances and _text(row, "STKTYP") in ("", "0"):
                # 带记录器时本单对主档的改动还没落盘：取记录之后的值（同「先改主档、再记 STLOC」）
                balances[code] = _dec(_value(_Current(row, rec, "STMAS"), "TOTBAL"))
    finally:
        table.close()
    for code, now in balances.items():
        moved = sum((total["qty"] for key, total in totals.items() if key[0] == code), Decimal(0))
        before = now - moved
        if before == 0:
            continue
        slot = totals.setdefault((code, main), {"qty": Decimal(0), "buckets": {}, "dates": {}, "kinds": set()})
        slot["qty"] += before
        slot["kinds"].add(KIND_HEAL)
        log.info("STLOC 补行：%s 主仓 %s 补本单之前的主档结存 %s", code, main, before)


def _updated(rec, total: dict, fields: set) -> dict:
    """这一行要写的新值：LOCBAL 与期桶加上本单的变动，日期取较晚的。"""
    values = {"LOCBAL": float(_dec(_value(rec, "LOCBAL")) + total["qty"])}
    for name, delta in total["buckets"].items():
        if name in fields:
            values[name] = float(_dec(_value(rec, name)) + delta)
    for name, day in total["dates"].items():
        old = _value(rec, name)
        if name in fields:
            values[name] = day if old is None or day > old else old
    return values


class _Current:
    """一行真表记录在本次记录器里的最新值（``rec.current``：本单已记的比对后改 / 增量）。只给 ``_value`` 读用。"""

    def __init__(self, row, rec, table: str = TABLE):
        self.row, self.rec, self.table = row, rec, table

    def __getitem__(self, name):
        from . import shared_write as W
        return self.rec.current(self.table, W.recno(self.row), name, self.row[name])


def record_moves(rec, row, values: dict, total: dict) -> None:
    """已有的 STLOC 行记本单的变动：LOCBAL 与期桶（纯累加栏）按增量加，带读到的旧值与 :func:`_updated` 算好的新值（无并发时 runner
    照写这个新值，字节同以前的比对后改）；LPURDAT / LSELDAT / LMOVDAT 取较晚。别的栏不经这里。"""
    from . import shared_write as W

    number = W.recno(row)
    deltas, expect, dates = {}, {}, {}
    for name, value in values.items():
        if name in total["dates"]:
            dates[name] = total["dates"][name]
            continue
        deltas[name] = total["qty"] if name == "LOCBAL" else total["buckets"][name]
        expect[name] = (_value(row, name), value)
    if deltas:
        rec.add(TABLE, number, deltas, expect)
    if dates:
        rec.latest(TABLE, number, dates)


def set_fields(rec, row, values: dict, table: str = TABLE) -> None:
    """改一行真表记录的几栏：记一条比对后改（旧值 = 读到的值；同一行同一单里改几次由记录器合并）。"""
    if not values:
        return
    from . import shared_write as W
    rec.swap(table, W.recno(row), {name: (_value(row, name), value) for name, value in values.items()})


def pending_rows(rec, keys) -> Dict[tuple, int]:
    """记录器里本单待追加的 STLOC 行：(品码, 仓码) → 句柄（``stock_location.apply`` 新建的行，之后链栏 / 盘点日接着改它）。"""
    out = {}
    for handle, values in rec.pending_items(TABLE):
        key = (str(values.get("STKCOD") or "").strip(), str(values.get("LOCCOD") or "").strip())
        if key in keys and key not in out:
            out[key] = handle
    return out


def verify(account_dir, expected: Dict[tuple, dict]) -> None:
    """写完读回：每个动过的品 × 仓都在，LOCBAL、期桶、日期与要写的一致；不符抛 :class:`LocationVerifyError`。"""
    if not expected:
        return
    table = _open(account_dir, TABLE, dbf.READ_ONLY)
    if table is None:
        raise LocationVerifyError("STLOC missing after write", {"kind": "readback_verify", "table": TABLE})
    try:
        found, rows = {}, {}
        for rec in rows_where(account_dir, table, TABLE, "STKCOD", {key[0] for key in expected}):
            key = (_text(rec, "STKCOD"), _text(rec, "LOCCOD"))
            if key in expected and key not in found:
                found[key] = {name: _value(rec, name) for name in expected[key]}
                rows[key] = dbf.recno(rec) + 1
    finally:
        table.close()
    from . import shared_write as W

    for key, values in expected.items():
        got = found.get(key)
        for name, want in values.items():
            # 按增量加 / 取较晚的栏：期望值取 runner 锁内写下的值（含 Express 在我们读之后、加锁之前同时存进去的那一份）
            want = W.reported(TABLE, rows.get(key), name, want)
            have = None if got is None else got.get(name)
            same = have == want if not isinstance(want, float) else (
                have is not None and abs(_dec(have) - _dec(want)) <= _TOLERANCE)
            # 照写：这一栏是本单写进去的、之后又变了——只有能用「别人在本单写入之后新存的库存明细」解释时才放过（Express 放锁后
            # 又存了同一件品）：LOCBAL 现值 = 本单写的值 + 别人新明细的带符号数量；其它栏要有别人的新明细为证。解释不了照样判失败。
            if not same and got is not None and W.moved_after_us(TABLE, rows.get(key), name, want) \
                    and explained_by_others(account_dir, key, name, want, have):
                continue
            if not same and got is not None and W.express_took_over():   # 我们写完后 Express 重算过：以它算的为准
                log.warning("STLOC %s@%s %s is %r after Express took over, written %r", key[0], key[1], name, have, want)
                continue
            if not same:
                raise LocationVerifyError(
                    f"STLOC {key[0]}@{key[1]} {name} {have!r} != {want!r}",
                    {"kind": "readback_verify", "table": TABLE, "stkcod": key[0], "loccod": key[1], "field": name})


# ── 读表小工具 ──────────────────────────────────────────────────────────────


def others_after_us(account_dir, key: tuple) -> Optional[Tuple[int, Decimal]]:
    """读回期间：本次 commit 动手之后、别人（不是本批追加的）新存的这一品 × 仓的未删 STCRD 行 → (行数, 带符号数量合计：入库类
    POSOPR 为正、其余为负，同 ``stock_chain.RECEIPT_POSOPR``；盘点 / 调整行 XTRNQTY 自带正负)。不在读回期间 / 没记下写前行数回 None。
    只按行号读动手之后追加的尾部（不经 STKCOD 索引：Express 抢 STCRD 索引锁只试一次、撞上报 -120，12-04 两台实测）。"""
    from . import shared_write as W
    from . import stock_chain

    applied = W.verifying()
    if applied is None or "STCRD" not in applied.since:
        return None
    start = applied.since["STCRD"]
    ours = {number for table, number in applied.appended if str(table).upper() == "STCRD"}
    table = _open(account_dir, "STCRD", dbf.READ_ONLY)
    if table is None:
        return None
    count, qty = 0, Decimal(0)
    try:
        for index in range(min(start, len(table)), len(table)):
            rec = table[index]
            if dbf.is_deleted(rec) or index + 1 in ours or _text(rec, "STKCOD") != key[0] or _text(rec, "LOCCOD") != key[1]:
                continue
            count += 1
            raw, posopr = _dec(_value(rec, "XTRNQTY")), _text(rec, "POSOPR")
            if posopr in SIGNED_POSOPR:   # 盘点 TK（:）、调整 JU（8）：XTRNQTY 本身带正负（W4 12-04，同 dbf_stock 写法）
                qty += raw
            else:
                qty += abs(raw) if posopr in stock_chain.RECEIPT_POSOPR else -abs(raw)
    finally:
        table.close()
    return count, qty


def explained_by_others(account_dir, key: tuple, name: str, want, have, *, wait: float = 2.0, sleep=None) -> bool:
    """本单写的 ``want`` 之后变成 ``have``，能不能用别人新存的库存明细解释（:func:`others_after_us`）。LOCBAL 要逐数对上
    （``have = want + 别人带符号数量``）；其它栏（期桶、日期、链栏）要有别人的新明细为证。Express 存单时结存与明细不是同一刻落盘，
    第一次对不上等 ``wait`` 秒再读一次。"""
    import time

    for attempt in range(2):
        found = others_after_us(account_dir, key)
        if found is None:
            return False
        count, qty = found
        if count and (name != "LOCBAL" or (have is not None and abs(_dec(have) - (_dec(want) + qty)) <= _TOLERANCE)):
            log.info("STLOC %s@%s %s：本单写 %r，现为 %r，别人之后新存 %d 行明细（%s）", key[0], key[1], name, want, have, count, qty)
            return True
        if attempt == 0 and wait:
            (sleep or time.sleep)(wait)
            if name == "LOCBAL":
                have = _reread(account_dir, key, name)
    log.warning("STLOC %s@%s %s %r 与本单写的 %r 不同，且不能由别人新存的库存明细解释", key[0], key[1], name, have, want)
    return False


def _reread(account_dir, key: tuple, name: str):
    table = _open(account_dir, TABLE, dbf.READ_ONLY)
    if table is None:
        return None
    try:
        for rec in rows_where(account_dir, table, TABLE, "STKCOD", {key[0]}):
            if _text(rec, "STKCOD") == key[0] and _text(rec, "LOCCOD") == key[1]:
                return _value(rec, name)
    finally:
        table.close()
    return None


def _file(account_dir, name: str) -> Optional[Path]:
    base = Path(account_dir)
    for cand in (f"{name}.DBF", f"{name.lower()}.dbf", f"{name.lower()}.DBF"):
        path = base / cand
        if path.is_file():
            return path
    return None


def _open(account_dir, name: str, mode):
    path = _file(account_dir, name)
    if path is None:
        return None
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(mode)
    return table


def rows_where(account_dir, table, name: str, field: str, values, *, live: bool = True):
    """已打开的 ``table``（账套表 ``name``）里 ``field`` 等于这些值之一的行，按行号升序（同整表读的次序）。

    走 Express 自己的 CDX 索引只读这几行（``cdx_lookup``，收款 12-03 的做法：runner ``ROWS`` 回行号，``dbf`` 库按行号取那一行）；
    用不了索引（没有 runner、开发 / 测试的合成表没有 CDX、没有合适的标签、runner 出错）照旧整表读。调用方自己的过滤条件一字不改，
    所以两种读法结论相同（整表读留作标准答案，回归逐项比）。``live=False`` 连软删行一起看：Express 的标签不含软删行，这时整表读。
    没有要找的值 → 空（调用方本来也只要这些值的行）。"""
    values = {str(value) for value in values if str(value or "").strip()}
    if not values:
        return iter(())
    found = cdx_lookup.find_many(account_dir, name, field, values, deleted=not live)
    if found is None:
        return S.live_rows(table) if live else S.all_rows(table)
    return iter(cdx_lookup.records(table, [n for numbers in found.values() for n in numbers], live=live))


def _stock_classes(account_dir, codes: set, rec) -> Dict[str, str]:
    """新建 STLOC 行要抄的商品主档 STKCLASS（真账 STLOC.STKCLASS 与主档 100% 一致）；本单新建、还在记录器里待追加的存货同样抄。"""
    table = _open(account_dir, "STMAS", dbf.READ_ONLY)
    if table is None:
        return {}
    try:
        out = {}
        for row in rows_where(account_dir, table, "STMAS", "STKCOD", codes):
            code = _text(row, "STKCOD")
            if code in codes and code not in out:
                out[code] = _text(row, "STKCLASS")
    finally:
        table.close()
    for values in rec.pending("STMAS"):
        code = str(values.get("STKCOD") or "").strip()
        if code in codes and code not in out:
            out[code] = str(values.get("STKCLASS") or "").strip()
    return out


def _value(rec, name: str):
    if rec is None:
        return None
    try:
        return rec[name]
    except Exception:  # noqa: BLE001 — 老表没有这一列
        return None


def _text(rec, name: str) -> str:
    value = _value(rec, name)
    return "" if value is None else str(value).strip()


def _dec(value) -> Decimal:
    if value in (None, ""):
        return Decimal(0)
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(str(value))
