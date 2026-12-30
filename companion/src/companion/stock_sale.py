# -*- coding: utf-8 -*-
"""V2-b 卖库存品:真扣库存 + COGS。取价与批次栏照原生、与库存单同一套(``stock_costing``,K 系列 11-22)。

「选库存」的销售行走这里(item_mode='stock_sale'),按"账里这库存品有没有货"分支:

**① 有货(总结存为正)**:把货从客户真实库存里扣出去,照原生取价结转成本(``stock_costing``):
- 按这件存货科目组的计价方法(ISACC.METHOD):平均按整条链、先进先出从当前批起,分仓计价按这个仓的链;链上不够的部分按标准成本,没有就是 0;
- STCRD 库存出行:XUNITPR / XTRNVAL = 成本,MREMBAL / MREMVAL / MLOTNUM = 写前链与当前批的指针(11-22 实录 IV0000051);
- STMAS 扣减(:func:`move_stmas`):总结存与批次链各自 −数量 / −COGS,UNITPR 随总结存重算,LASUPD 改单据日;
- 额外分录:借 COGS 科目(ISACC.ACCNUM02)/ 贷 存货科目(ISACC.ACCNUM01)· 金额=COGS。

**② 有档没货(零/负库存)**:照卖,卖成更负 —— 负结存在真账里是常态(61EXP/61SKBAC 取证:
3930 条负结存出货行,91% 带真实成本)。成本取 STMAS.STNPR 标准成本(真账出货行 XUNITPR 恰等于
STNPR,不是移动均价);STNPR 为 0/空 = 没有成本基础 → 本行不结转 COGS,XUNITPR/XTRNVAL 写 0。

**③ 账里连档都没有**:先建 STKTYP=0 目录档(结构抄账里的库存品;一条都没有则抄服务品档 +
调用方传入的存货科目组),再同 ② 卖成负库存。全新品当次卖出没有任何成本基础(真账 994 个有
流水的库存品,没有一个是「没进过货先卖」的)→ 不结转 COGS,等进货票把成本滚进来。

三条诚实线:**绝不编成本**(没有成本基础就不结转,禁拿售价倒推)· **绝不静默**(新建档/未结转
成本逐行进 line_modes 的 created/reason,并落 warning 日志)· **可捞回**(reason 带
no_cost_basis / new_item_no_cost_basis,导出侧据此筛出当期毛利虚高的单)。

剩下的唯一 escalate 是账套没配存货科目组(stock_template.StockAccGroupRequired)。
"""

from __future__ import annotations

import os
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

import dbf

from . import account_rules
from . import dbf_fields
from . import dbf_detail
from . import dbf_schema as S
from . import price_digits
from . import product_master
from . import shared_write as W
from . import stock_location
from . import stock_lookup
from . import stock_units
from . import unit_code
from .logger import get_logger

log = get_logger(__name__)

DIAG_MATCHES_MAX = 2000  # 诊断日志一行里同名匹配最多写这么长

# COGS 分录序号(逆向 gold HS580101-001:借 COGS=8 / 贷 存货=9,接在 asset=2/rev=5/vat=6 之后)。
COGS_SEQIT_DR = "8"
COGS_SEQIT_CR = "9"

ITEM_MODE = "stock_sale"  # 本模块处理的 item_mode(逐行 line_modes 也标它)

# 逐行 reason(回执/推送日志/导出筛选的口径,变一个字都要连着改导出侧)
REASON_STANDARD_COST = "standard_cost"  # 卖成负库存,按 STMAS.STNPR 标准成本结转
REASON_NO_COST = "no_cost_basis"  # 有档但零/负库存且无标准成本 → 未结转 COGS
REASON_NEW_ITEM = "new_item_no_cost_basis"  # 本次新建档 + 无成本基础 → 未结转 COGS
# 载荷 21（引导录入）：这一行没有成本基础，人在引导卡上填了单位成本（行键 cost_choice = given、cost）→ 按它结转，写法同按标准成本结转
REASON_COST_GIVEN = "cost_given"
COST_GIVEN = "given"
NO_COST_REASONS = (REASON_NO_COST, REASON_NEW_ITEM)  # 「当期毛利虚高」的捞回口径


class StockItemNotFound(Exception):
    """库存行落不了账 → 交会计。现只剩两种:ISACC 缺存货/COGS 科目、期初数量/成本非法。

    ⚠️ 名字是历史包袱:自「卖库存不走死胡同」拍板后,库存品没档/没货都不再抛它。
    改名要连着改云端错误码 STOCK_ITEM_NOT_FOUND,另派单。
    """


def _q2(x) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def _gv(rec, field: str, default=""):
    try:
        v = rec[field]
    except Exception:
        return default
    return v.strip() if isinstance(v, str) else v


def find_stock_item(account_dir: Path, name: str, code: str = "") -> Optional[Dict]:
    """按品名匹配客户既有库存商品(STKTYP=0)。返回 ``stock_lookup.balances`` 的结存(totbal / totval 总结存、mrembal / mremval 批次链)+ stkcod、acccod,或 None。

    **单次读取、返回真实结存**(不在此按 bal 过滤 —— 那会与建档侧的 find_stock_item_code 形成
    两次读取分歧:某刻结存瞬时读成 0 就把"复用"误判成"新建"、对真库存品建出重复档)。
    调用方(write_stock_lines)据结存三分支:bal>0 扣库存+均价 COGS / bal≤0 卖成更负 / None 才新建。
    优先返有正库存的行(可卖);同名多行仅存零/负库存时返首行(在它上面继续卖成负)。

    扫描与比对键都走 stock_lookup:与建档侧共用一份口径,长名不会一边截一边不截。

    记录式写入期间(``shared_write.recording``):结存叠加本单前面几行已记的增减,本单随单新建、还在待追加的库存品也算
    (同旧写法:前面的行已落盘,这里读到的就是写过之后的样子)。
    """
    rec = W.current()
    if (code or "").strip():
        # 复核时选定了 Express 存货:只认这个码,码不在(被删 / 改成非库存)就停下交人重选,
        # 不回头按品名找、更不新建(2026-09-28 压测:按名找不到就建了重复存货)。
        rows = (stock_lookup.find_rows_by_code(account_dir, code, (stock_lookup.STOCK_TYPE,)) if rec is None
                else _recorded_rows(account_dir, rec, code=code))
        if not rows:
            raise StockItemNotFound(f"所选存货 {code} 在 Express 里已不存在或不是库存品,请重新选择")
        return rows[0]
    rows = (stock_lookup.find_rows(account_dir, name, (stock_lookup.STOCK_TYPE,)) if rec is None
            else _recorded_rows(account_dir, rec, name=name))
    for info in rows:
        if info["totbal"] > 0:
            return info  # 可卖(总结存为正) → 立即用
    # 没找到有正库存的同名品 → 诊断落盘(排查"读到 0/漏读"用:文件 stat + 所有匹配行 + PID)
    _diag_no_positive(
        name,
        Path(account_dir) / "STMAS.DBF",
        [(r["stkcod"], r["totbal"]) for r in rows],
    )
    return rows[0] if rows else None


def _diag_no_positive(name: str, stmas: Path, matches: list) -> None:
    """卖库存品「无正库存匹配」诊断,记进 companion.log(随它轮转;12-24 前单独写 stock_diag.log,从不轮转)。
    记 STMAS 文件路径/大小/mtime + 所有同名匹配行的结存。网络账套上如出现「真库存品被
    读成 0/漏读」(SMB 客户端缓存陈旧视图),此处能一眼看出小助手读到的是哪个版本的文件。

    改判负库存放行后这条线索更重要:陈旧视图不再表现为「卡住不推」,而是「把有货的品卖成负」。"""
    try:
        stt = os.stat(stmas)
        meta = f"size={stt.st_size} mtime={stt.st_mtime:.0f}"
    except OSError as e:
        meta = f"stat_err={e}"
    log.warning("没有正库存 name=%r file=%s %s matches=%s", name, stmas, meta, str(matches)[:DIAG_MATCHES_MAX])


def _recorder(rec):
    """写函数用的记录器:显式给的,没给取记录期间的当前记录器(``shared_write.recording``);都没有是调用方的错(旧的直写已删)。"""
    rec = rec if rec is not None else W.current()
    if rec is None:
        raise RuntimeError("stock writes are recorded (shared_write.Recorder): no recorder given and none is recording")
    return rec


# ── 记录式写入（照写全路径，12-04）：本单记进 ``rec`` 的主档改动与待追加行，读的时候要看得到 ──────────────────

_BALANCE_FIELDS = ("TOTBAL", "TOTVAL", "MREMBAL", "MREMVAL")


def _pending_rows(rec, table: str) -> List[Tuple[int, Dict]]:
    """本单待追加到 ``table`` 的行 → [(句柄, 值)]（键大写）；``rec`` 没给取记录期间的当前记录器，都没有回空。"""
    rec = rec if rec is not None else W.current()
    if rec is None:
        return []
    return [(handle, {str(k).upper(): v for k, v in values.items()}) for handle, values in rec.pending_items(table)]


def _by_code(account_dir, table, stkcod: str):
    """已打开的 STMAS 里这个码的盘上未删行（升序，同整表读的次序）：按 Express 的 STKCOD 索引只读这几行
    （``stock_location.rows_where``，收款 12-03 的做法），用不了索引照旧整表读（标准答案）。"""
    return stock_location.rows_where(account_dir, table, "STMAS", "STKCOD", [str(stkcod or "").strip()])


def _recorded_rows(account_dir: Path, rec, *, code: str = "", name: str = "") -> List[Dict]:
    """同 ``stock_lookup.find_rows_by_code``（给 ``code``）/ ``find_rows``（给 ``name``）的结果，但结存叠加本单已记的增减（``rec.current``），
    并接上本单待追加的同码 / 同名库存品（物理行序在盘上的行之后，同旧写法新行追加在表尾）。"""
    by_code = bool(code)
    wanted = code.strip() if by_code else stock_lookup.match_key(account_dir, name)
    if not wanted:
        return []

    def hit(stkcod, stkdes) -> bool:
        return str(stkcod or "").strip() == wanted if by_code else stock_lookup.norm(str(stkdes or "")) == wanted

    def info(stkcod, view, acccod, vatcod) -> Dict:
        out = {"stkcod": stkcod, **stock_lookup.balances(view), "acccod": acccod}
        if not by_code:
            out["vatcod"] = vatcod
        return out

    out: List[Dict] = []
    t = S.Table(str(Path(account_dir) / "STMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        names = {f.upper() for f in t.field_names}
        # 按码：Express 的 STKCOD 索引只读这几行（用不了索引照旧整表读）；按名：比的是规范化后的名，索引用不上，经读取层整表读
        # （一次读进内存再逐行比；12-11 small 回归 TEST70：新物料按名找，直接逐行迭代表读了 STMAS 578 次往返）
        for r in (_by_code(account_dir, t, wanted) if by_code else S.live_rows(t)):
            if dbf.is_deleted(r) or str(_gv(r, "STKTYP")) != stock_lookup.STOCK_TYPE or not hit(_gv(r, "STKCOD"), _gv(r, "STKDES")):
                continue
            number = dbf.recno(r) + 1
            view = {f: rec.current("STMAS", number, f, r[f]) for f in _BALANCE_FIELDS if f in names}
            out.append(info(_gv(r, "STKCOD"), view, _gv(r, "ACCCOD"), str(_gv(r, "VATCOD") or "").strip()))
    finally:
        t.close()
    for _handle, row in _pending_rows(rec, "STMAS"):
        if str(row.get("STKTYP")) != stock_lookup.STOCK_TYPE or not hit(row.get("STKCOD"), row.get("STKDES")):
            continue
        view = {f: row.get(f) for f in _BALANCE_FIELDS}
        out.append(info(str(row.get("STKCOD") or "").strip(), view, str(row.get("ACCCOD") or "").strip(),
                        str(row.get("VATCOD") or "").strip()))
    return out


def stock_accounts(account_dir: Path, acccod: str) -> Tuple[str, str]:
    """ISACC[acccod] → (存货科目 ACCNUM01, COGS 科目 ACCNUM02)。缺一即抛(账套没配好)。

    采购入库侧(stock_purchase)只用得到存货科目,但同样要求 COGS 科目在位:少了它这批货
    日后卖出时结转不了成本,与其入库后才卡住,不如入库前就交会计把账套配全。
    """
    for inv, cogs in isacc_accounts(account_dir).get(acccod, ()):
        if inv and cogs:
            return inv, cogs
    for _handle, row in _pending_rows(None, "ISACC"):  # 本单随单新建的科目组（同旧写法：新行已落盘）
        if str(row.get("ACCCOD") or "").strip() == acccod:
            inv, cogs = str(row.get("ACCNUM01") or "").strip(), str(row.get("ACCNUM02") or "").strip()
            if inv and cogs:
                return inv, cogs
    raise StockItemNotFound(f"ISACC[{acccod}] 缺存货/COGS 科目(账套未配库存核算)")


def isacc_accounts(account_dir) -> Dict[str, List[Tuple[str, str]]]:
    """ISACC 未删行：科目组 ACCCOD → [(存货科目 ACCNUM01, 成本科目 ACCNUM02), …]（物理行序）。入口一次调用内只读一次
    （``S.reuse_file_value``，12-11：catalog_report 每个科目组都问一遍 ``stock_accounts`` / ``stock_template.assert_group_exists``，
    每次重开重扫 ISACC）。结果共享，不改它。"""
    path = Path(account_dir) / "ISACC.DBF"

    def build() -> Dict[str, List[Tuple[str, str]]]:
        t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            out: Dict[str, List[Tuple[str, str]]] = {}
            for r in S.live_rows(t):
                out.setdefault(_gv(r, "ACCCOD"), []).append((_gv(r, "ACCNUM01"), _gv(r, "ACCNUM02")))
            return out
        finally:
            t.close()

    return S.reuse_file_value(path, "isacc-accounts", build)


def standard_cost(account_dir: Path, stkcod: str) -> float:
    """STMAS.STNPR = 该品的标准成本。负库存出货就按它结转(真账 61EXP/61SKBAC 的负结存出货行
    XUNITPR 恰等于 STNPR,不是移动均价)。没配/为 0 → 返 0 = 没有成本基础,本行不结转。"""
    t = S.Table(str(Path(account_dir) / "STMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        for r in _by_code(account_dir, t, stkcod):
            if not dbf.is_deleted(r) and _gv(r, "STKCOD") == stkcod:
                return float(_gv(r, "STNPR") or 0)
        for _handle, row in _pending_rows(None, "STMAS"):  # 本单随单新建的品（记录期间）
            if str(row.get("STKCOD") or "").strip() == stkcod:
                return float(row.get("STNPR") or 0)
        return 0.0
    finally:
        t.close()


def has_stock_lines(line_modes: List[Dict]) -> bool:
    """本单写过库存出行?读回校验要据此放行库存影响行。

    判据不能再用「有没有 COGS 分录」:无成本基础的行照样动库存,却一分成本都不结转。
    """
    return any(m.get("mode") == ITEM_MODE for m in line_modes)


class _SaleBasis(NamedTuple):
    """②③ 这一行的落账基础:卖哪条档、起点结存/货值、单位成本,外加给回执的诚实标记。"""

    stkcod: str
    bal: float
    val: float
    acccod: str
    unit_cost: float
    created: bool
    reason: str


def _sale_basis(
    account_dir: Path,
    item: Optional[Dict],
    name: str,
    *,
    unit: str,
    userid: str,
    acccod: str,
    line: Optional[Dict] = None,
    rec=None,
) -> _SaleBasis:
    """② 有档没货 → 读标准成本;③ 账里没这品 → 建档,全新品没有任何成本基础一律 0。

    成本只认账里已经有的事实:绝不拿售价倒推、绝不套默认成本 —— 宁可当期不结转,也不编。
    ``line``:这一行(载荷 21 的行键 acccod / stkgrp / negallow 只在新建档时用;版本 ≤ 20 的行上没有)。
    """
    line = line or {}
    if item:
        cost = standard_cost(account_dir, item["stkcod"])
        return _SaleBasis(
            stkcod=item["stkcod"],
            bal=item["mrembal"],
            val=item["mremval"],
            acccod=item["acccod"],
            unit_cost=cost,
            created=False,
            reason=REASON_STANDARD_COST if cost > 0 else REASON_NO_COST,
        )
    made = product_master.ensure_stock_item(
        account_dir, name, userid=userid, unit=unit, acccod=str(line.get("acccod") or acccod),
        stkgrp=str(line.get("stkgrp") or ""), negallow=str(line.get("negallow") or ""),
        unit_new=bool(line.get(unit_code.NEW)), rec=rec,
    )
    return _SaleBasis(
        made.stkcod,
        0.0,
        0.0,
        "",
        0.0,
        made.created,
        REASON_NEW_ITEM,
    )


def _acccod_of(account_dir: Path, stkcod: str) -> str:
    """这件库存品档上挂的科目组(刚随单新建的品:起点结存里没有它,按人填的成本结转时到档上取)。"""
    rec = W.current()
    rows = (stock_lookup.find_rows_by_code(account_dir, stkcod, (stock_lookup.STOCK_TYPE,)) if rec is None
            else _recorded_rows(account_dir, rec, code=stkcod))
    return str(rows[0]["acccod"]) if rows else ""


def write_stock_lines(
    account_dir: Path,
    docnum: str,
    docdat,
    items: List[Dict],
    party_code: str,
    *,
    depcod: str = "",
    userid: str = S.PEARNLY_USERID,
    acccod: str = "",
    locations: Optional[List[Optional[str]]] = None,
    moves: Optional[list] = None,
    seqs: Optional[List[int]] = None,
    slmcod: str = "",
    costing: Optional[Dict] = None,
    rec=None,
) -> Tuple[List[Dict], List[Tuple[str, str, str, Decimal]]]:
    """写库存明细行 + 扣 STMAS,返回 (逐行 mode 结果, COGS 分录行)。
    ``seqs``:这几行在整张单里的行号(混行单分段写,`dbf_detail.runs`;``locations`` 照整张单的下标取);不给 = 从 1 起。

    items = item_mode=='stock_sale' 的行(已在备份-回滚事务内)。逐行三分支(据单次读取的结存):
    - 有正库存(总结存>0,或这一行走的批次链上还有结存)→ 库存出行 + 扣 STMAS + COGS 分录(照原生取价,``stock_costing``);
    - 有档没货(bal≤0)→ 卖成更负;STNPR>0 按标准成本结转,否则不结转(reason=no_cost_basis);
    - 账里没这品(None)→ 建 STKTYP=0 档再卖成负,无成本基础(reason=new_item_no_cost_basis)。
    COGS 分录按 (COGS科目, 存货科目) 聚合:借 COGS 总额 / 贷 存货 总额(有成本的行才产生)。
    `acccod`=账套配置的存货科目组,只在账里一条库存品都没有、要建首个库存档时用得上。
    ``slmcod``:单头的销售员,每行照原生也带。
    载荷 4(``stock_location``):``locations`` 逐行仓库码(None = 主仓),``moves`` 收集 STLOC 变动;都是 None 时同以前。
    ``costing``:同一张单几段共用的取价状态(``{"book": stock_costing.Book}``,混行单分段写时接着用);调用方在 STLOC 结存记好后
    把 ``book.chain_writes()`` 交 ``stock_chain.write``(分仓计价账套)。

    取价与批次栏照库存单同一套(``stock_costing``,K 系列 11-22):按这件存货科目组的计价方法走链(平均按整条链、先进先出从当前批起)、
    分仓计价按这个仓的链;链上不够的部分按标准成本,没有就是 0(原生,12-23)。

    ``rec``(记录式写入,``shared_write.Recorder``;没给取记录期间的当前记录器):明细行、主档增减、随单新建的存货都记进它,不落盘。
    """
    from . import stock_costing

    rec = _recorder(rec)
    costing = costing if costing is not None else {}
    book = costing.get("book")
    if book is None:
        book = costing["book"] = stock_costing.Book(account_dir, docnum, docdat, master_fields={"LASUPD": docdat},  # 原生改主档最后变动日（11-22 实录）
                                                    rec=rec)
    main = account_rules.main_location(account_dir)
    numbers = list(dbf_detail.line_numbers(items, seqs))
    book.foresee((str(it.get("code") or "").strip(), stock_location.location_at(locations, seq - 1) or main) for seq, it in zip(numbers, items))
    line_modes: List[Dict] = []
    cogs_by_pair: Dict[Tuple[str, str], Decimal] = {}
    st = S.Table(str(Path(account_dir) / "STCRD.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    st.open(dbf.READ_ONLY)  # 只取栏位;明细行记进 ``rec``
    st_fields = {field.upper() for field in st.field_names}

    def append_line(row: Dict) -> None:
        rec.append("STCRD", row, native=True)  # 行号类栏照原生右对齐(同以前的 ``append_stcrd``)

    try:
        for seq, it in zip(numbers, items):
            name = str(it.get("name") or "")
            qty = float(Decimal(str(it.get("qty") or "1")))
            unit_price = float(price_digits.item_price(it, book.digits))
            amount = float(Decimal(str(it.get("amount") or "0")))
            unit = str(it.get("unit") or "")
            item = find_stock_item(account_dir, name, str(it.get("code") or ""))
            loc = stock_location.location_at(locations, seq - 1)
            if item:
                book.extend([(item["stkcod"], loc or main)])
            if item and book.covered(item["stkcod"], (item["stkcod"], loc or main), posopr=S.STCRD_POSOPR, seq=seq):
                # ① 复用(有正库存):真扣库存 + 照原生取价结转 COGS(``stock_costing``)
                # 包装单位按 Express 主档系数换成库存单位动结存、算成本(stock_units;验收 10-25)
                units = stock_units.resolve(account_dir, item["stkcod"], unit, qty, it.get("factor"), printed=True)
                base = float(units.base_qty)
                out = book.take(item["stkcod"], (item["stkcod"], loc or main), units.base_qty, posopr=S.STCRD_POSOPR, seq=seq)
                cogs = float(out.value)
                inv_acc, cogs_acc = stock_accounts(account_dir, item["acccod"])
                row = account_rules.localize_stcrd(account_dir, S.stcrd_stock_out_row(
                        docnum,
                        seq,
                        docdat,
                        item["stkcod"],
                        party_code,
                        name,
                        float(units.qty),
                        stock_units.sale_price(units, qty, unit_price, amount, book.digits),
                        amount,
                        avg_cost=_q2(out.unit_cost),
                        cogs=cogs,
                        rem_bal=out.fields["MREMBAL"],
                        rem_val=out.fields["MREMVAL"],
                        unit=units.unit,
                        depcod=depcod,
                    ), units.unit, loc)
                row.update(_chain_fields(out, st_fields))
                append_line(S.with_salesman(stock_units.stamp(dbf_fields.priced_line(row, it, st_fields, book.digits), units), slmcod,
                                                   st_fields))  # 明细行带单头销售员（照原生，11-12）
                if moves is not None:
                    moves.append(stock_location.move(row, stock_location.KIND_SALE))
                key = (cogs_acc, inv_acc)
                if cogs:
                    cogs_by_pair[key] = cogs_by_pair.get(key, Decimal("0")) + Decimal(str(cogs))
                line_modes.append(
                    # 有正结存:照原生取价结转,人填的单位成本不用(回执标 cost_ignored)
                    dbf_detail.line_mode(seq, name, item["stkcod"], mode=ITEM_MODE,
                                         cost_ignored=it.get("cost_choice") == COST_GIVEN)
                )
            else:
                # ②③ 没货可扣:照卖,卖成更负(负结存在真账里是常态)。成本只按账里已有的
                # 事实结转,没有就不结转 —— 编一个成本出来,毛利就是假的。
                basis = _sale_basis(
                    account_dir, item, name, unit=unit, userid=userid, acccod=acccod, line=it, rec=rec
                )
                cost, reason, cost_ignored = basis.unit_cost, basis.reason, False
                if it.get("cost_choice") == COST_GIVEN:
                    # 载荷 21:没有成本基础(新建的物料;结存 ≤ 0 且没有标准成本)的行按人填的每库存单位成本结转,写法同标准成本那一支;
                    # 账里有标准成本的照标准成本,人填的不用
                    if cost > 0:
                        cost_ignored = True
                    else:
                        cost = float(Decimal(str(it.get("cost") or "0")))
                        reason = REASON_COST_GIVEN if cost > 0 else reason
                        if cost > 0 and rec is not None:
                            rec.given_costs[docnum, str(seq)] = Decimal(str(cost))
                units = stock_units.resolve(account_dir, basis.stkcod, unit, qty, it.get("factor"), printed=True)
                base = float(units.base_qty)
                book.extend([(basis.stkcod, loc or main)])
                out = book.take(basis.stkcod, (basis.stkcod, loc or main), units.base_qty, posopr=S.STCRD_POSOPR, seq=seq,
                                cost=Decimal(str(cost)))
                cogs = float(out.value)
                new_bal = out.fields["MREMBAL"]
                row = account_rules.localize_stcrd(account_dir, S.stcrd_stock_out_row(
                        docnum,
                        seq,
                        docdat,
                        basis.stkcod,
                        party_code,
                        name,
                        float(units.qty),
                        stock_units.sale_price(units, qty, unit_price, amount, book.digits),
                        amount,
                        avg_cost=cost,
                        cogs=cogs,
                        rem_bal=out.fields["MREMBAL"],
                        rem_val=out.fields["MREMVAL"],
                        unit=units.unit,
                        depcod=depcod,
                    ), units.unit, loc)
                row.update({name_: value for name_, value in _chain_fields(out, st_fields).items() if name_ != "XUNITPR"})
                append_line(S.with_salesman(stock_units.stamp(dbf_fields.priced_line(row, it, st_fields, book.digits), units), slmcod,
                                                   st_fields))  # 明细行带单头销售员（照原生，11-12）
                if moves is not None:
                    moves.append(stock_location.move(row, stock_location.KIND_SALE))
                if cogs:
                    inv_acc, cogs_acc = stock_accounts(account_dir, basis.acccod or _acccod_of(account_dir, basis.stkcod))
                    key = (cogs_acc, inv_acc)
                    cogs_by_pair[key] = cogs_by_pair.get(key, Decimal("0")) + Decimal(
                        str(cogs)
                    )
                # 诚实线:绝不静默 —— 未结转成本的行进 warning(会计要能在推送日志里一眼捞出
                # 当期毛利虚高的单),带标准成本的负库存出货是常态,记 info 即可。
                write_log = log.warning if reason in NO_COST_REASONS else log.info
                write_log(
                    "负库存出货 %s 行%d「%s」:结存 %s→%s · 单位成本 %s · %s",
                    docnum,
                    seq,
                    name,
                    basis.bal,
                    new_bal,
                    cost,
                    reason,
                )
                line_modes.append(
                    dbf_detail.line_mode(
                        seq,
                        name,
                        basis.stkcod,
                        mode=ITEM_MODE,
                        reason=reason,
                        created=basis.created,
                        cost_ignored=cost_ignored,
                    )
                )
    finally:
        st.close()

    cogs_rows: List[Tuple[str, str, str, Decimal]] = []
    for (cogs_acc, inv_acc), amt in cogs_by_pair.items():
        cogs_rows.append((COGS_SEQIT_DR, cogs_acc, S.TRNTYP_DEBIT, amt))
        cogs_rows.append((COGS_SEQIT_CR, inv_acc, S.TRNTYP_CREDIT, amt))
    return line_modes, cogs_rows


def _chain_fields(out, st_fields) -> Dict:
    """``stock_costing`` 回的批次栏（MREMBAL / MREMVAL / MLOTNUM / XUNITPR），老表没有的栏不写。"""
    return {name: value for name, value in out.fields.items() if name in st_fields}


def move_stmas(account_dir: Path, stkcod: str, qty, value, *, fields: Optional[Dict] = None,
               lots: Optional[Tuple[float, float]] = None, rec=None) -> bool:
    """按本单的增减改库存主档结存（照 Express 原生，11-07 取证）。所有动库存的写法共用这一处。

    - ``TOTBAL / TOTVAL`` 是总结存：在**这一行现有值**上加 ``qty / value``（入为正、出为负）。以前写成「MREMBAL ± 本单」，
      两者不等的品（S 盘 95 本 18%）一写就把总结存改错（TEST 500603：45 → 4）。
    - ``UNITPR``：总结存为正时 = TOTVAL / TOTBAL（小数位照账套设置，``price_digits``；Express 维护的移动均价，S 盘 94% 的有货品如此）；不为正时不动（同原生）。
    - ``MREMBAL / MREMVAL``（先进先出批次链）维持既有做法：同样增减；``lots`` 给了就直接设成这两个值（分仓计价抄仓链）。批次链与成本方案另定。
    - ``fields``：同时要写的其他栏（盘点的 LASUPD / MLOTNUM）。最后变动日 ``LASUPD`` 只往后推（:func:`_mark_moved`）。
    只改还算数的行（软删的同码旧档不碰）；老表没有的栏不写。找不到这件品返回 False。

    ``rec``（记录式写入，``shared_write.Recorder``；没给取记录期间的当前记录器）：不落盘。盘上的行：总结存 ``TOTBAL / TOTVAL`` 记成按增量加
    （12-04 照写），批次链、单价与 ``fields`` 记成一条比对后改（旧值 = 读到的值；单价是派生值、批次链与次序有关，不能用按增量加——Express
    同时改了这件品就冲突、整单撤回稍后重写）；同一张单同一件品多次改由记录器合并，每次在本单已记的新值上算（同旧写法每次重读刚写过的行）。
    本单随单新建、还在待追加的品，改那条待追加行的值。
    """
    qty, value = Decimal(str(qty)), Decimal(str(value))
    return _record_stmas(account_dir, stkcod, qty, value, fields, lots, _recorder(rec))


def _stmas_moved(read, qty: Decimal, value: Decimal, fields: Optional[Dict], lots, digits: int) -> Dict:
    """一件品增减之后主档要写的栏（新旧两条写法共用这一段）。``read(栏)`` = 这一栏的当前值。"""
    def num(field):
        return Decimal(str(read(field) or 0))
    total, worth = num("TOTBAL") + qty, num("TOTVAL") + value
    out = {"TOTBAL": float(total), "TOTVAL": float(worth)}
    if lots is None:
        out.update({"MREMBAL": float(num("MREMBAL") + qty), "MREMVAL": float(num("MREMVAL") + value)})
    else:
        out.update({"MREMBAL": float(lots[0]), "MREMVAL": float(lots[1])})
    if total > 0:
        out["UNITPR"] = float(price_digits.rounded(worth.quantize(Decimal("0.01"), ROUND_HALF_UP) / total, digits))   # 货值栏是浮点，先取到分
    out.update(fields or {})
    return out


def _as_stored(info, value):
    """数字栏按这一栏的小数位存（同 ``dbf`` 库写数字栏：``%.*f``），之后再读到的就是这个值——同一件品同单再改时与旧写法重读刚写过的行一致。"""
    kind = chr(info[0]) if isinstance(info[0], int) else str(info[0])
    if kind in ("N", "F") and value is not None:
        return float("%.*f" % (info[2], float(value)))
    return value


MOVED = "LASUPD"  # 商品主档的最后变动日


def _mark_moved(rec, number: int, row, day) -> None:
    """主档最后变动日推到 ``day``，已经更晚的不动：原生补录较早日期的单不往回拨（12-23：手工录的 RR2400228、HP0000333 前后快照，语料里
    销货、领用、进货另 4 件；以前直写一律写单据日，会拨回）。记成取较晚，Express 同时录了更晚的单就留它的，不整单撤回（同对方最近日期）。"""
    if day and (row[MOVED] is None or row[MOVED] < day):
        rec.latest("STMAS", number, {MOVED: day})


def mark_moved(account_dir: Path, stkcod: str, day, *, rec=None) -> None:
    """只推最后变动日、结存不变的单用（分仓计价的调拨）。老表没有这一栏、找不到这件品都不写；随单新建的品改那条待追加行。"""
    rec = _recorder(rec)
    t = S.Table(str(Path(account_dir) / "STMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        if MOVED not in {name.upper() for name in t.field_names}:
            return
        for r in _by_code(account_dir, t, stkcod):
            if not dbf.is_deleted(r) and _gv(r, "STKCOD") == stkcod:
                return _mark_moved(rec, dbf.recno(r) + 1, r, day)
    finally:
        t.close()
    for handle, row in _pending_rows(rec, "STMAS"):
        if str(row.get("STKCOD") or "").strip() == stkcod and (not row.get(MOVED) or row[MOVED] < day):
            return rec.update(handle, {MOVED: day})


def _record_stmas(account_dir: Path, stkcod: str, qty: Decimal, value: Decimal, fields, lots, rec) -> bool:
    digits = price_digits.places(account_dir)
    t = S.Table(str(Path(account_dir) / "STMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        info = {name.upper(): t.field_info(name) for name in t.field_names}
        # 只看盘上的活行（待追加的新品没有行号，下面单独按句柄改）；按 STKCOD 索引只读这几行，用不了索引照旧整表读
        for r in _by_code(account_dir, t, stkcod):
            if dbf.is_deleted(r) or _gv(r, "STKCOD") != stkcod:
                continue
            number = dbf.recno(r) + 1

            def read(field):
                if field not in info:
                    return ""
                current = rec.current("STMAS", number, field, r[field])
                return current.strip() if isinstance(current, str) else current

            out = {key: _as_stored(info[key], val) for key, val in _stmas_moved(read, qty, value, fields, lots, digits).items()
                   if key in info}
            _mark_moved(rec, number, r, out.pop(MOVED, None))
            # 总结存 TOTBAL / TOTVAL 是纯累加栏：按增量加（带读到的旧值与算好的新值，无并发时 runner 照写新值、字节同以前；Express 同时
            # 存同一件品时两边都算进去，12-04 真机撞过 2 次）。增量为 0 的照样记（runner 照旧把算好的值写一遍，字节同以前）。
            # 单价（派生）与批次链（次序相关）照旧比对后改
            moved = {"TOTBAL": qty, "TOTVAL": value}
            deltas = {key: delta for key, delta in moved.items() if key in out}
            if deltas:
                rec.add("STMAS", number, deltas, {key: (rec.current("STMAS", number, key, r[key]), out[key]) for key in deltas})
            swaps = {key: (rec.current("STMAS", number, key, r[key]), val) for key, val in out.items() if key not in moved}
            if swaps:
                rec.swap("STMAS", number, swaps)
            return True
    finally:
        t.close()
    for handle, row in _pending_rows(rec, "STMAS"):
        if str(row.get("STKCOD") or "").strip() != stkcod:
            continue
        out = _stmas_moved(lambda field: row.get(field), qty, value, fields, lots, digits)
        if row.get(MOVED) and out.get(MOVED) and row[MOVED] > out[MOVED]:
            out.pop(MOVED)
        rec.update(handle, {key: _as_stored(info[key], val) for key, val in out.items() if key in info})
        return True
    return False
