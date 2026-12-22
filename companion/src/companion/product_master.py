# -*- coding: utf-8 -*-
r"""V2 非库存商品主档 find-or-create(STCRD 明细行引用主档前置)。

V1 把明细当"直接科目行"(STKCOD=账码)写。V2 默认走 Express 原生的非库存商品主档:
匹配同名非库存主档(有就复用),没有则**从同账套真实非库存主档克隆结构**新建,
拿到 STKCOD 再写 STCRD。账务正确性不依赖主档(GL 由 companion 显式写 GLJNLIT),
主档只为"商品明细可见 + 复用匹配 + Express 报表归类",故建档失败可回落 direct_account。

逆向真账(\\accserver\ACCOUNT\70EXP\test · doc31):
- 非库存主档 STKTYP∈{3,4,5}(0=真库存·禁默认建)· `ACCCOD→ISACC.ACCNUM01` 联动科目 ·
  ISSAL/ISPUR 是空字符(非准入开关,不按方向筛模板)。
- 字段禁硬编码:STKTYP/STKGRP/QUCOD/VATCOD/STKLEV/NEGALLOW… 全从同账套模板克隆,
  仅覆写品名/编码/ACCCOD/审计。列宽同理从表头现取(dbf_meta),不写死数字。

幂等:按归一品名精确匹配,命中即复用,绝不重复建。建档在 writer 备份-回滚事务内调用
(失败抛错整体还原)。品名口径在 stock_lookup、单位码在 unit_code、库存模板与存货科目
守门在 stock_template —— 本模块只管"建档"这件事本身。
"""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

import dbf

from . import dbf_meta
from . import dbf_schema as S
from . import stock_defaults
from . import stock_lookup
from . import stock_template
from . import unit_code
from . import writer_id
from .logger import get_logger

log = get_logger(__name__)

_NONSTOCK_TYPES = stock_lookup.NONSTOCK_TYPES  # 匹配既存主档时认这几种非库存型
# 新建商品一律用 3(=สินค้าบริการ 服务型)。Express 三个商品主档列表屏里,只有 3 型会显示在
# [4.สินค้า→รายละเอียดสินค้าบริการ];4/5 型(账套里的费用项/特殊型)虽落进 STMAS、单据也能引用,
# 但在任何商品列表屏都隐身——克隆模板恰好撞上 5 型费用项时,商品就"在库却查不到"。故 STKTYP 不
# 跟模板,强制 3,确保 Owner 能在商品列表看到/管理自动建的商品。
_VISIBLE_NONSTOCK_TYPE = "3"

# 克隆要照搬的结构字段(禁硬编码·全取自模板)。STKTYP 不在内(强制 _VISIBLE_NONSTOCK_TYPE),
# 品名/编码/ACCCOD/审计另行覆写。
_CLONE_FIELDS = (
    "STKGRP",
    "QUCOD",
    "CQUCOD",
    "CFACTOR",
    "PQUCOD",
    "PFACTOR",
    "SQUCOD",
    "SFACTOR",
    "VATCOD",
    "STKLEV",
    "STKCLASS",
    "NEGALLOW",
    "ISINV",
    "ISSAL",
    "ISPUR",
)

_STKCOD_PREFIX = "PN"  # Pearnly 非库存自动建档码前缀(与账码样式/泰文名码不撞)




def _active(rec):
    """照写的记录器：调用方给了就用它，没给就取这次写入正在记录的（``with shared_write.recording(rec):``，``W.current()``）；都没有回 None（写函数的外壳 ``records`` 再自己开一个）。"""
    if rec is not None:
        return rec
    from . import shared_write as W

    return W.current()


def _open(account_dir: Path, name: str, mode):
    t = S.Table(str(account_dir / f"{name}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(mode)
    return t


# ─── 记录式写入（照写，12-03）：带 ``rec``（A 层记录器，一张单一个）时不落盘，追加记进 ``rec``，一次交 runner APPLY ───────────
# 查重、发新码同时看盘上的行与 ``rec`` 里本单待追加的行（同一张单两行同名品只建一次、PN / P 码不重发）；读回由调用方在 APPLY 后
# 调 :func:`verify_created`。不给、也不在记录中：写函数的外壳（:func:`records`）自己开一个记录器，返回前提交、读回。


def _pending(rec, table: str) -> List[Dict]:
    """本单待追加到 ``table`` 的行（键大写）；没有记录器回空。"""
    if rec is None:
        return []
    return [{str(k).upper(): v for k, v in row.items()} for row in rec.pending(table)]


def _pending_code(rec, name: str, types, exempt: Optional[bool] = None, account_dir: Optional[Path] = None) -> Optional[str]:
    """本单待追加的 STMAS 里同名（比对键同 ``stock_lookup``）、类型命中的品码。"""
    target = stock_lookup.match_key(account_dir, name) if account_dir is not None else stock_lookup.norm(name)
    for row in _pending(rec, "STMAS"):
        if str(row.get("STKTYP")) not in tuple(str(t) for t in types):
            continue
        if stock_lookup.norm(str(row.get("STKDES") or "")) != target:
            continue
        if exempt is not None and (str(row.get("VATCOD") or "").strip() == EXEMPT_VATCOD) != exempt:
            continue
        return str(row.get("STKCOD") or "").strip() or None
    return None


def _append(account_dir: Path, table: str, row: Dict, rec) -> None:
    """一行追加记进记录器(同 dbf 库原样写,``native=False``)。"""
    rec.append(table, row, native=False)


def recorder_for(account_dir, rec=None):
    """这次建档用哪个记录器:给了 / 正在记录(``W.current()``)就用它(由那次写入统一提交、读回);都没有就自己开一个,做完一次提交,
    读回本次新建的对方档、商品、科目映射(同以前建完即读回),不符按撤销日志撤回后抛错。"""
    return _Own(account_dir, _active(rec))


class _Own:
    def __init__(self, account_dir, rec):
        self.account_dir, self.rec, self.mine = Path(account_dir), rec, None

    def __enter__(self):
        if self.rec is not None:
            return self.rec
        from . import shared_write as W

        self.mine = W.Recorder(self.account_dir)
        self._ctx = W.recording(self.mine)
        self._ctx.__enter__()
        return self.mine

    def __exit__(self, kind, exc, tb):
        if self.mine is None:
            return False
        self._ctx.__exit__(kind, exc, tb)
        if kind is not None:
            return False   # 算清单时出错:什么都没写
        from . import master_create
        from . import shared_write as W

        account_dir, mine = self.account_dir, self.mine
        parties = master_create.created_parties(mine)
        nonstock, stock = created_codes(mine)
        accounts = created_accounts(mine)

        def verify(_applied) -> None:
            err = master_create.verify_created(account_dir, parties) or verify_created(account_dir, nonstock, stock, accounts)
            if err:
                raise ValueError(err)

        W.commit(mine, verify=verify)
        return False


def records(func):
    """写函数的外壳:``rec`` 没给、也不在记录中时自己开记录器并在返回前提交(见 :func:`recorder_for`)。"""
    import functools

    @functools.wraps(func)
    def run(account_dir, *args, rec=None, **kwargs):
        with recorder_for(account_dir, rec) as active:
            return func(account_dir, *args, rec=active, **kwargs)

    return run


def _gv(rec, field, default=""):
    try:
        v = rec[field]
    except Exception:
        return default
    return v.strip() if isinstance(v, str) else v


def find_item_code(account_dir: Path, name: str, *, exempt: Optional[bool] = None, rec=None) -> Optional[str]:
    """只读:同名非库存主档(STKTYP∈3/4/5)的 STKCOD,归一精确匹配。命中返其码。

    落档形与比对键都走 stock_lookup(列宽从表头现取),与库存侧共用同一口径 —— 建档侧和
    卖货侧曾各截各的,长名于是永远比不中,重复建档 + 销售死锁。
    ``exempt``:``True`` 只认免税的(VATCOD '0')、``False`` 只认不是免税的——开了「按商品记增值税」的账套,Express 的单据行
    按商品主档的税码记免税,免税行不能落到同名的应税品上,应税行也不能落到同名的免税品上(10-29 真实语料与 TEST2 实测
    RR0000088)。不给(``None``)时照旧,不看税码。``rec``:同时认本单待追加的(盘上的优先,同建档前的物理行序)。
    """
    rec = _active(rec)
    if exempt is None:
        found = stock_lookup.first_code(account_dir, name, _NONSTOCK_TYPES)
    else:
        found = _first_by_vatcod(stock_lookup.find_rows(account_dir, name, _NONSTOCK_TYPES), exempt)
    return found or (_pending_code(rec, name, _NONSTOCK_TYPES, exempt, account_dir) if rec is not None else None)


def _first_by_vatcod(rows, exempt: bool) -> Optional[str]:
    return next((row["stkcod"] for row in rows if row["stkcod"] and (row.get("vatcod") == EXEMPT_VATCOD) == exempt), None)


_NATIVE_ACCOUNT_ITEM_TYPES = ("4", "5")  # 会计自己建的科目码品（CC 建的一律 3 型）


def _pick_account_template(account_dir: Path, account: str = "", rec=None) -> Optional[Dict]:
    """同账套里会计原生建的「编码 = 科目码」品（4 / 5 型、编码在科目表里）的形状字段（只读）；没有（或读不了）回 None。"""
    try:
        return _first_account_template(account_dir, account, rec)
    except Exception:  # noqa: BLE001 — 读不了科目表 / 主档：照旧用随便一件非库存品
        return None


def _first_account_template(account_dir: Path, account: str = "", rec=None) -> Optional[Dict]:
    accounts = set()
    g = _open(account_dir, "GLACC", dbf.READ_ONLY)
    try:
        for r in S.live_rows(g):
            accounts.add(_gv(r, "ACCNUM") or "")
    finally:
        g.close()
    found = []
    t = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        for r in S.live_rows(t):
            code = _gv(r, "STKCOD") or ""
            if str(_gv(r, "STKTYP")) in _NATIVE_ACCOUNT_ITEM_TYPES and code in accounts:
                found.append((code, {f: _gv(r, f) for f in _CLONE_FIELDS}))
    finally:
        t.close()
    # 本单待追加的（排在盘上的行之后，同旧写法建完即落盘的物理行序）；CC 建的一律 3 型，正常不会命中，照同一判据
    for row in _pending(rec, "STMAS"):
        code = str(row.get("STKCOD") or "").strip()
        if str(row.get("STKTYP")) in _NATIVE_ACCOUNT_ITEM_TYPES and code in accounts:
            found.append((code, {f: _pending_value(row, f) for f in _CLONE_FIELDS}))
    # 同一类科目（首位相同：5 费用、4 收入、1 资产…）的样本优先，费用品不照抄资产科目品的科目组
    same = [tpl for code, tpl in found if code[:1] == (account or "")[:1]]
    return (same or [tpl for _code, tpl in found] or [None])[0]


def _pick_template(account_dir: Path, rec=None) -> Optional[Dict]:
    """取同账套一条真实非库存主档作克隆模板(只读)。无则 None(调用方兜底)。``rec``:盘上没有再取本单待追加的第一件
    (旧写法建完即落盘,同一张单后建的品会抄先建的那件)。"""
    t = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        for r in S.all_rows(t):
            if dbf.is_deleted(r) or str(_gv(r, "STKTYP")) not in _NONSTOCK_TYPES:
                continue
            return {f: _gv(r, f) for f in _CLONE_FIELDS}
    finally:
        t.close()
    for row in _pending(rec, "STMAS"):
        if str(row.get("STKTYP")) in _NONSTOCK_TYPES:
            return {f: _pending_value(row, f) for f in _CLONE_FIELDS}
    return None


def _pending_value(row: Dict, field: str):
    """待追加行的一栏照「写进去再读出来」的样子给(同 ``_gv``:字符去两头空白;没给的栏按空)。"""
    value = row.get(field)
    if value is None:
        return ""
    return value.strip() if isinstance(value, str) else value


@S.purpose("new-code")
def _all_values(account_dir: Path, table: str, field: str, rec=None) -> List[str]:
    """某列已用过的全部值(**含软删行**)—— 只给 _next_stkcod / _next_acccod 发新码用。

    删掉的商品 PN00007 在旧库存卡、旧单据明细上仍是这个码;跳过软删行发号就是把它再发一次。
    查商品/科目"还在不在"另有 find_item_code / _find_acccod(都过 dbf.is_deleted)。
    """
    t = _open(account_dir, table, dbf.READ_ONLY)
    try:
        found = [v for v in (str(r[field] or "").strip() for r in S.field_rows(t, [field])) if v]   # 连软删行，按栏快读（同 master_create._all_codes，12-10）
    finally:
        t.close()
    return found + [str(row.get(field) or "").strip() for row in _pending(rec, table) if str(row.get(field) or "").strip()]


def _next_stkcod(account_dir: Path, rec=None) -> str:
    """生成不与现有 STKCOD(含本单待追加的)冲突的自动建档码(PN+5位序号·C(20) 容得下)。"""
    seen = set(_all_values(account_dir, "STMAS", "STKCOD", rec))
    n = 1
    while f"{_STKCOD_PREFIX}{n:05d}" in seen:
        n += 1
    return f"{_STKCOD_PREFIX}{n:05d}"


def _find_acccod(account_dir: Path, target_account: str, rec=None) -> Optional[str]:
    """ISACC 里 ACCNUM01==目标点号账码 的 ACCCOD(主档科目联动键);``rec``:盘上没有再认本单待追加的。"""
    tgt = (target_account or "").strip()
    if not tgt:
        return None
    found = _find_acccod_on_disk(account_dir, tgt)
    if found or rec is None:
        return found
    return next((str(row.get("ACCCOD") or "").strip() for row in _pending(rec, "ISACC")
                 if str(row.get("ACCNUM01") or "").strip() == tgt and str(row.get("ACCCOD") or "").strip()), None)


def _find_acccod_on_disk(account_dir: Path, tgt: str) -> Optional[str]:
    t = _open(account_dir, "ISACC", dbf.READ_ONLY)
    try:
        for r in S.all_rows(t):
            if dbf.is_deleted(r):
                continue
            if _gv(r, "ACCNUM01") == tgt:
                code = _gv(r, "ACCCOD")
                if code:
                    return code
        return None
    finally:
        t.close()


def _fit_isacc(account_dir: Path, field: str, desc: str) -> str:
    """科目说明按 ISACC 该列的真实宽度裁(真表 C(50)·合成表曾是 C(40),写死必有一头对不上)。"""
    return dbf_meta.fit(desc, dbf_meta.field_width(account_dir, "ISACC", field))


def _next_acccod(account_dir: Path, rec=None) -> str:
    """生成不冲突的 ACCCOD(C(4))。Pxx 段·与现有 00NN/003X/STxx(及本单待追加的)不撞。"""
    seen = set(_all_values(account_dir, "ISACC", "ACCCOD", rec))
    n = 1
    while f"P{n:03d}" in seen:
        n += 1
    return f"P{n:03d}"


def _ensure_acccod(
    account_dir: Path, target_account: str, desc: str, created: _dt.date, userid: str, rec=None
) -> str:
    """find-or-create 目标科目的 ACCCOD。无则建 ISACC 映射(METHOD='-' 简单型)。
    ACCNUM01=成本科目(บัญชีต้นทุน)、ACCNUM03=收入科目(บัญชีรายได้),均=目标账码——照搬
    账套原生服务项的写法(两者同账码),否则商品主档"收入科目"列空白。只记进记录器,读回在提交后(:func:`verify_created`)。"""
    found = _find_acccod(account_dir, target_account, rec)
    if found:
        return found
    code = _next_acccod(account_dir, rec)
    _append(account_dir, "ISACC", _isacc_row(account_dir, code, target_account.strip(), desc, created, userid), rec)
    return code   # 读回在提交后(verify_created)


def _isacc_row(account_dir: Path, code: str, acc: str, desc: str, created: _dt.date, userid: str) -> Dict:
    return {
        "ACCTYP": "S",
        "ACCCOD": code,
        "ACCDES": _fit_isacc(account_dir, "ACCDES", desc),
        "ACCDES2": _fit_isacc(account_dir, "ACCDES2", desc),
        "METHOD": "-",
        "ACCNUM01": acc,  # 成本科目
        "ACCNUM03": acc,  # 收入科目(บัญชีรายได้)·缺它则主档收入科目列空
        "USERID": userid,
        "CHGDAT": created,
    }


# 服务品的形状(Express 原生服务品逐字段核对,10-28):商品组有值、三种单位一致、进货 / 销货换算系数 1
EXEMPT_VATCOD = "0"  # STMAS / STCRD 的免税税码
NORMAL_VATCOD = "1"  # 正常税率（Express 商品「ประเภท VAT」：ได้รับยกเว้นVAT = '0'，อัตราปกติ = '1'，ไม่ระบุ = 空）
_SHAPE_UNITS = ("QUCOD", "CQUCOD", "PQUCOD", "SQUCOD")
_SHAPE_FACTORS = ("PFACTOR", "SFACTOR")


def _shape_defaults(account_dir: Path, unit: str = "", rec=None) -> Dict:
    """没有非库存品可抄时的结构字段:单位按票面(解析成本账套合法码),没有就取本账库存品的众数;商品组取本账库存品的
    众数(同库存品建档 `stock_defaults`);进货 / 销货换算系数 1。取不到的单位、商品组留空,不编。"""
    defaults = stock_defaults.read(account_dir, _pending(rec, "STMAS"))  # live_rows 读:记录期间已含本单待追加的
    row: Dict = {f: 1.0 for f in _SHAPE_FACTORS}
    qucod = unit_code.resolve(account_dir, unit) or defaults.qucod
    if qucod:
        row.update({f: qucod for f in _SHAPE_UNITS})
    if defaults.stkgrp:
        row["STKGRP"] = defaults.stkgrp
    return row


def shape_gaps(account_dir: Path, stkcod: str) -> Dict:
    """我们建的(CREBY = PEARNLY)非库存品缺的形状字段 → 该补成什么;不是我们建的、不缺的回空(不动人家的主档)。只读。"""
    t = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        row = next((r for r in S.live_rows(t) if (_gv(r, "STKCOD") or "").strip() == stkcod), None)
        if row is None or str(_gv(row, "STKTYP")) not in _NONSTOCK_TYPES \
                or (_gv(row, "CREBY") or "").strip().upper() != S.PEARNLY_USERID.upper():
            return {}
        have = {f: _gv(row, f) for f in ("STKGRP",) + _SHAPE_UNITS + _SHAPE_FACTORS}
    finally:
        t.close()
    return _fill_shape(account_dir, have)


def _fill_shape(account_dir: Path, row: Dict, unit: str = "", rec=None) -> Dict:
    """``row`` 缺的形状字段(空 / 系数 0)→ 该补成什么。已有基本单位时其余单位列跟它走,不混进本账众数单位。"""
    wanted = _shape_defaults(account_dir, unit, rec)
    if row.get("QUCOD"):
        wanted.update({f: row["QUCOD"] for f in _SHAPE_UNITS})
    return {f: v for f, v in wanted.items() if not row.get(f)}


@records
def repair_shape(account_dir: Path, stkcod: str, gaps: Dict, rec=None) -> None:
    """只把 ``gaps``(`shape_gaps` 的结果)写进这一条主档(照写,:func:`recorder_for`);
    带 ``rec``:记成「比对后改」(旧值 = 现在读到的空 / 0,别人刚补过就整单停下)。"""
    rec = _active(rec)
    if not gaps:
        return
    t = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        for r in S.live_rows(t):
            if (_gv(r, "STKCOD") or "").strip() == stkcod:
                rec.swap("STMAS", dbf.recno(r) + 1, {field: (r[field], value) for field, value in gaps.items()})
                return
    finally:
        t.close()


def _apply_unit(account_dir: Path, row: Dict, unit: str) -> None:
    """按账套 ISTAB 把来件单位解析成合法 QUCOD 再覆写;解析不出就保留模板克隆来的单位。

    此前直接写 `unit[:2]`,把 `ถัง` 写成 `ถั` —— 该账套 39 个合法单位码里没有这个,主档单位
    对 Express 就是个无效值,而同商品 STCRD.TQUCOD 走映射写的是 `ถง`,主档与卡片自相矛盾。
    """
    code = unit_code.resolve(account_dir, unit)
    if code:
        # 四列一起写（同库存品建档、同 Express 原生服务品）：只改 QUCOD 时进货 / 销货单位还是模板那一行的，主档自相矛盾
        row.update({f: code for f in _SHAPE_UNITS})


def verify_item_row(account_dir: Path, stkcod: str) -> Optional[str]:
    """读回新建主档:码在 + STKTYP 是非库存。ok 返 None;否则返错误描述。

    只看活行 —— 同码的软删旧档会让校验读到旧的 STKTYP,把新建的档判错(或放过错的)。
    """
    t = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        for r in S.live_rows(t):
            if _gv(r, "STKCOD") == stkcod:
                typ = str(_gv(r, "STKTYP"))
                if typ not in _NONSTOCK_TYPES:
                    return f"STMAS {stkcod} STKTYP={typ!r} 非非库存(禁默认建库存)"
                return None
        return f"STMAS row {stkcod} not found after create"
    finally:
        t.close()


@records
def ensure_item(
    account_dir: Path,
    name: str,
    target_account: str,
    *,
    created_date: _dt.date,
    userid: str = S.PEARNLY_USERID,
    unit: str = "",
    vatcod: str = "",
    exempt: Optional[bool] = None,
    rec=None,
) -> str:
    """find-or-create 非库存商品主档,返回 STKCOD。照写:只记进记录器(:func:`recorder_for`),读回见 :func:`verify_created`。

    禁硬编码:STKTYP/STKGRP/QUCOD/VATCOD… 从同账套模板克隆;仅覆写品名/编码/ACCCOD/审计。
    target_account=点号账码(销项→收入 / 采购→采购或费用·调用方按方向给)。
    """
    rec = _active(rec)
    nm = (name or "").strip()
    if not nm:
        raise ValueError("ensure_item: 空品名")

    found = find_item_code(account_dir, nm, exempt=exempt, rec=rec)
    if found:
        return found
    if exempt:
        vatcod = EXEMPT_VATCOD  # 免税行要的服务品：建成免税的

    tpl = _pick_template(account_dir, rec)
    acccod = _ensure_acccod(account_dir, target_account, nm, created_date, userid, rec)
    stkcod = _next_stkcod(account_dir, rec)

    # 克隆结构(禁硬编码)。只取非空值,空字段交 dbf 用列默认(避免把 "" 塞进数值列)。
    # 账里一个非库存品都没有可抄时补齐 Express 原生服务品必有的形状(_shape_defaults):10-27 实机试点账套
    # 只有库存品,建出的服务品单位空、换算系数 0,Express 进货单按码查不到它。
    # 抄来的模板自己也常缺商品组、换算系数为 0(10-28 百本回归):同样按原生形状只补空的,建出来就完整。
    row = {f: tpl[f] for f in _CLONE_FIELDS if tpl.get(f) not in ("", None)} if tpl else {}
    row.update(_fill_shape(account_dir, row, unit, rec))
    row.update(
        {
            "STKCOD": stkcod,
            "STKDES": stock_lookup.storage_des(account_dir, nm),
            "STKDES2": stock_lookup.storage_des(account_dir, nm),
            "ACCCOD": acccod,
            "USERID": userid,
            "CREBY": userid,
            "CREDAT": created_date,
            "CHGDAT": created_date,
            # 商品可见性与客户/供应商相反:真账套商品 STATUS 一律空白,写 'A' 反被
            # Express 商品库列表过滤掉(只在单据按编号引用得到)。客户/供应商才用 'A'。
            "STATUS": "",
        }
    )
    _apply_unit(account_dir, row, unit)
    if vatcod:
        row["VATCOD"] = vatcod[:1]
    elif exempt is False and row.get("VATCOD") == EXEMPT_VATCOD:
        row["VATCOD"] = NORMAL_VATCOD  # 应税行要的商品，抄来的模板却是免税的：按正常税率建
    # STKTYP 强制可见服务型 3(不跟模板):见 _VISIBLE_NONSTOCK_TYPE 注释——只有 3 型在商品列表
    # 屏显示,4/5 型会"在库却隐身",0 型则是库存货品(会误启库存核算)。绝不默认建库存。
    row["STKTYP"] = _VISIBLE_NONSTOCK_TYPE

    _append(account_dir, "STMAS", row, rec)
    return stkcod   # 读回在提交后(verify_created)


# ─── 直接记科目的明细行要的主档商品(编码 = 科目码) ────────────────────────────
# Express 原生「直接记科目」:会计先建一件编码就是科目码的非库存商品(ACCCOD 经 ISACC 联到这个科目),单据行引用它。
# S 盘副本 1037 本只读扫(11-02):2,597 万行原生明细除 1,174 行外商品码都在 STMAS;编码 = 科目码的商品 20,318 件
# (STKTYP 3 有 10,809、5 有 9,158、0 有 322、4 有 29)。只写科目码、主档里没有这件商品的行,Express 原生作废按码查商品
# 报 Message#. 2101「找不到商品编码」,单子停在 E(作废不完整,11-02 69EXP\TEST 车架号窗口实录)。
ERR_ACCOUNT_ITEM_STOCK = "ACCOUNT_CODE_IS_STOCK_ITEM"


class AccountItemIsStock(ValueError):
    """编码 = 这个科目码的已是一件库存品:不能拿它记科目(会动库存),也不能再建同码的服务品。交人处理(整单回滚)。"""

    code = ERR_ACCOUNT_ITEM_STOCK

    def __init__(self, account: str):
        super().__init__(f"the item with code {account} is a stock item, it cannot carry a direct account line")


def _account_name(account_dir: Path, account: str) -> str:
    """科目码 → 科目名(泰文 ACCNAM 优先,空则英文 ACCNAM2);读不到回空。"""
    t = _open(account_dir, "GLACC", dbf.READ_ONLY)
    try:
        for r in S.live_rows(t):
            if (_gv(r, "ACCNUM") or "") == account:
                return _gv(r, "ACCNAM") or _gv(r, "ACCNAM2") or ""
        return ""
    finally:
        t.close()


def account_item_type(account_dir: Path, account: str, rec=None) -> Optional[str]:
    """编码 = ``account`` 的活商品的 STKTYP(``rec``:盘上没有再认本单待追加的);没有回 None。只读。"""
    found = _account_item_row(account_dir, account, rec)
    return found[0] if found else None


def _account_item_row(account_dir: Path, account: str, rec=None) -> Optional[Tuple[str, str]]:
    """编码 = ``account`` 的活商品 ``(STKTYP, VATCOD)``(盘上的优先,再认本单待追加的);没有回 None。只读。"""
    rec = _active(rec)
    t = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        for r in S.live_rows(t):
            if (_gv(r, "STKCOD") or "") == account:
                return str(_gv(r, "STKTYP")), str(_gv(r, "VATCOD") or "").strip()
    finally:
        t.close()
    return next(((str(row.get("STKTYP")), str(row.get("VATCOD") or "").strip()) for row in _pending(rec, "STMAS")
                 if str(row.get("STKCOD") or "").strip() == account), None)


DIRECT_ACCOUNT_MODE = "direct_account"


def line_exempt(item, per_item_vat: bool) -> Optional[bool]:
    """这一行找 / 建物料时要不要看税码（直写、代录同一个取法）：开了「按商品记增值税」的账套（Express 照物料主档的税码记这一行的税），
    免税行 ``True``、应税行 ``False``；没开的账套物料税码不起作用，回 ``None``（不看税码，不为它多建一份物料）。"""
    if not per_item_vat:
        return None
    return bool(isinstance(item, dict) and item.get("vat_exempt") is True)


def same_name_by_vat(account_dir: Path, payload: Dict) -> Dict:
    """库存行没选定编码、账套里同名库存品免税与应税各有的：定成税种对得上的那件（填 ``code``），其余原样回（主会话 12-22 定）。

    原来取找到的第一件，免税的货可能记在应税那件的库存上。只管开了「按商品记增值税」的账套（别的账套物料税码不起作用）、票上有税或标了
    免税的单；同名的税种都一样、或没有对得上的，照旧按品名找。代录开工前本来就看税种（``express_operator.masters``）。"""
    items = [it for it in payload.get("items") or [] if isinstance(it, dict)]
    rows = [it for it in items if str(it.get("item_mode") or "").strip() in ("stock_item", "stock_sale") and not str(it.get("code") or "").strip()]
    if not rows or not (payload.get("vat_fields") or float(payload.get("vat_amount") or 0)):
        return payload
    from . import account_rules

    if not account_rules.per_item_vat(account_dir):
        return payload
    chosen = {}
    for it in rows:
        found = stock_lookup.find_rows(account_dir, str(it.get("name") or ""), (_STOCK_TYPE,))
        fits = [row for row in found if (row["vatcod"] == EXEMPT_VATCOD) == bool(line_exempt(it, True))]
        selling = str(it.get("item_mode") or "").strip() == "stock_sale"  # 卖的有存货的优先（``stock_sale.find_stock_item``），进的取第一件

        def pick(rows):
            return next((row for row in rows if selling and row["totbal"] > 0), rows[0])

        if fits and pick(found) not in fits:  # 本来就取到税种对得上的那件：不动
            chosen[id(it)] = pick(fits)["stkcod"]
    if not chosen:
        return payload
    return {**payload, "items": [{**it, "code": chosen[id(it)]} if id(it) in chosen else it for it in payload.get("items") or []]}


def uses_account_item(account_dir: Path, mode: str, account: str, *, exempt: Optional[bool] = None, rec=None) -> bool:
    """这一行落到「编码 = 科目码」的物料上吗——直写(`dbf_detail.resolve_line`)与代录开工前建档(`express_operator.masters`)
    同一个判定(12-10 用户定「已定科目为准」,评估 ~/pearnly-devtools/评估-直写代录同行判定共用-1210.md):行上已经定了科目
    (``direct_account`` 带科目码)就用编码 = 这个科目码的物料,不再按品名另找同名服务品(以前代录按品名找到 PN00030、
    直写用 51-03-01-00,同一行两种结果,12-05 拼车第 9 任)。没定科目(``non_stock_item``)照旧按品名找 / 建。

    ``exempt``(:func:`line_exempt`,直写、代录同一个取法):开了「按商品记增值税」的账套里 Express 按物料主档的税码记这一行的税,物料税码要对得上:
    ``True``(免税行)只在编码 = 科目码的物料已在、且是免税的时才用它;``False``(应税行)在它不存在(随后按应税建)
    或不是免税的时用它。对不上回 False,照旧按品名找 / 建对应税码的服务品(科目仍是这一行的科目)。没开的账套(``None``):
    只看有没有定科目。同码是库存品回 True,由建档那一步抛 :class:`AccountItemIsStock` 交人(两边同一口径)。"""
    code = (account or "").strip()
    if mode != DIRECT_ACCOUNT_MODE or not code:
        return False
    if exempt is None:
        return True
    found = _account_item_row(account_dir, code, rec)
    if found is None:
        return exempt is False
    kind, vatcod = found
    if kind not in _NONSTOCK_TYPES:
        return True
    return (vatcod == EXEMPT_VATCOD) == exempt


@records
def ensure_account_item(
    account_dir: Path,
    account: str,
    *,
    created_date: _dt.date,
    userid: str = S.PEARNLY_USERID,
    unit: str = "",
    name: str = "",
    exempt: Optional[bool] = None,
    rec=None,
) -> Tuple[str, bool]:
    """直接记科目的明细行前,保证主档里有编码 = ``account`` 的非库存商品(照 Express 原生)。回 ``(编码, 是否本次新建)``。

    已有就复用(3 / 4 / 5 型都算,人家建的不动);同码的是库存品抛 :class:`AccountItemIsStock`;没有就照 :func:`ensure_item`
    的建法建:结构从同账套非库存品克隆、缺的按原生服务品形状补,STKTYP 3(商品列表看得见),品名取科目名(取不到用行上的品名),
    ACCCOD 经 ISACC 联到同一科目。已在写前备份-回滚事务内调用;建完重建 STMAS 索引并读回。"""
    rec = _active(rec)
    code = (account or "").strip()
    if not code:
        raise ValueError("ensure_account_item: 空科目码")
    kind = account_item_type(account_dir, code, rec)
    if kind is not None:
        if kind not in _NONSTOCK_TYPES:
            raise AccountItemIsStock(code)
        return code, False
    desc = _account_name(account_dir, code) or (name or "").strip() or code
    # 科目组、单位优先照抄这本账套原生的「编码 = 科目码」品（会计自己建的是 4 / 5 型、费用科目组，11-24 korn / 57ASCRD：
    # 类型 5、组 คช、单位 คง 或空）；没有这种样本才照抄随便一件非库存品（以前的做法，待评估）。类型仍按下面固定 3 型
    tpl = _pick_account_template(account_dir, code, rec) or _pick_template(account_dir, rec)
    acccod = _ensure_acccod(account_dir, code, desc, created_date, userid, rec)
    row = {f: tpl[f] for f in _CLONE_FIELDS if tpl.get(f) not in ("", None)} if tpl else {}
    row.update(_fill_shape(account_dir, row, unit, rec))
    row.update({
        "STKCOD": code,
        "STKDES": stock_lookup.storage_des(account_dir, desc),
        "STKDES2": stock_lookup.storage_des(account_dir, desc),
        "ACCCOD": acccod,
        "USERID": userid,
        "CREBY": userid,
        "CREDAT": created_date,
        "CHGDAT": created_date,
        "STATUS": "",  # 同 ensure_item:商品 STATUS 写 'A' 会被 Express 商品列表滤掉
    })
    _apply_unit(account_dir, row, unit)
    if exempt is False and row.get("VATCOD") == EXEMPT_VATCOD:
        # 开了「按商品记增值税」的账套里应税行要的科目码品(`uses_account_item`),抄来的模板却是免税的:按正常税率建(同 ensure_item)
        row["VATCOD"] = NORMAL_VATCOD
    row["STKTYP"] = _VISIBLE_NONSTOCK_TYPE
    _append(account_dir, "STMAS", row, rec)
    return code, True   # 读回在提交后(verify_created)


# 存量补建:1.12.11 以前 CC 写的直接科目行只写了科目码。每本账套第一次写带明细的单时,在同一张单的写前备份里把 CC 写过
# (单头 USERID = PEARNLY)的这种行要的商品补建上(Express 作废时现查主档,补上后旧单就能原生作废);这张单提交成功才记
# 「这本账套补过了」,回滚了下次再补。只看 CC 写的单,会计自己录的、商品后来被删了的旧单不碰。
BACKFILL_FILE: Optional[Path] = None  # 本机记哪些账套补过(测试改到临时目录);None = %APPDATA%\Pearnly\account_items.json
_BACKFILL_VERSION = 1
_backfill_pending: set = set()


def _backfill_file() -> Path:
    if BACKFILL_FILE is not None:
        return BACKFILL_FILE
    from .config import APPDATA_DIR

    return APPDATA_DIR / "account_items.json"


def _backfill_key(account_dir) -> str:
    return str(Path(account_dir)).rstrip("\\/").lower()


def _backfill_done() -> Dict:
    import json

    try:
        found = json.loads(_backfill_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def backfill_due(account_dir) -> bool:
    return int(_backfill_done().get(_backfill_key(account_dir)) or 0) < _BACKFILL_VERSION


@records
def backfill_account_items(account_dir: Path, *, created_date: _dt.date, userid: str = S.PEARNLY_USERID,
                           rec=None) -> List[str]:
    """把 CC 写过的直接科目行(STKCOD 是科目表里的科目码、主档里没有这件商品)要的商品补建上,回补建的编码。
    同码已是库存品的跳过(不动人家的库存品,那几张旧单要人处理)。已在写前备份-回滚事务内调用;只读扫单头与明细。"""
    rec = _active(rec)
    account_dir = Path(account_dir)
    _backfill_pending.add(_backfill_key(account_dir))

    def live(name, *fields):
        if not (account_dir / f"{name}.DBF").exists():
            return []
        t = _open(account_dir, name, dbf.READ_ONLY)
        try:
            return [{f: (_gv(r, f) or "") for f in fields} for r in S.live_rows(t)]
        finally:
            t.close()

    wanted = _backfill_wanted_indexed(account_dir, live)
    if wanted is None:   # 用不了索引：整表读（也是比对的标准答案）
        wanted = _backfill_wanted_whole(account_dir, live)
    made = []
    for code, r in sorted(wanted.items()):
        try:
            _code, created = ensure_account_item(account_dir, code, created_date=created_date, userid=userid,
                                                 name=r["STKDES"], rec=rec)
        except AccountItemIsStock:
            log.warning("存量补建跳过 %s:同码已是库存品", code)
            continue
        if created:
            made.append(code)
    return made


def _backfill_wanted_whole(account_dir: Path, live) -> Dict[str, Dict]:
    """要补建的 {科目码: 第一条用它的 CC 明细行}：整表读单头、凭证标记、科目表、主档、明细（用不了索引时，也是比对的标准答案）。"""
    # CC 写的单：旧版单头录入人记 PEARNLY；11-07 起单头记 Express 账户名，看凭证头的机器标记（``writer_id.cc_vouchers``）
    marked = writer_id.cc_vouchers(account_dir)
    ours = {r["DOCNUM"] for name in ("APTRN", "ARTRN") for r in live(name, "DOCNUM", "USERID")
            if S.is_pearnly(r["USERID"]) or r["DOCNUM"] in marked}
    if not ours:
        return {}
    accounts = {r["ACCNUM"] for r in live("GLACC", "ACCNUM") if r["ACCNUM"]}
    items = {r["STKCOD"] for r in live("STMAS", "STKCOD")}
    wanted: Dict[str, Dict] = {}
    for r in live("STCRD", "DOCNUM", "STKCOD", "STKDES", "TQUCOD"):
        code = r["STKCOD"]
        if r["DOCNUM"] in ours and code in accounts and code not in items and code not in wanted:
            wanted[code] = r
    return wanted


def _backfill_wanted_indexed(account_dir: Path, live) -> Optional[Dict[str, Dict]]:
    """同 :func:`_backfill_wanted_whole`，按索引只读要的行（第二轮读表提速）：科目表、主档整读（小表）→ 「是科目码、主档里没有」的码按
    STCRD.STKCOD 索引找明细行 → 只对这些行的单号按 APTRN / ARTRN.DOCNUM 索引看单头是不是 CC 写的，单头录入人不是 PEARNLY 时才读凭证
    标记。绝大多数账套第一步就没有候选行，单头、凭证、明细都不整表读。哪一步用不了索引回 ``None``（调用方整表读）。"""
    from . import cdx_lookup

    accounts = {r["ACCNUM"] for r in live("GLACC", "ACCNUM") if r["ACCNUM"]}
    items = {r["STKCOD"] for r in live("STMAS", "STKCOD")}
    candidates = sorted(accounts - items)
    if not candidates or not (account_dir / "STCRD.DBF").exists():
        return {}
    found = cdx_lookup.find_many(account_dir, "STCRD", "STKCOD", candidates, whole_on_miss=False)   # 科目码在明细里查不到是常态
    if found is None:
        return None
    lines = _rows_at(account_dir, "STCRD", [n for numbers in found.values() for n in numbers],
                     ("DOCNUM", "STKCOD", "STKDES", "TQUCOD"))
    lines = [r for r in lines if r["STKCOD"] in accounts and r["STKCOD"] not in items]
    docnums = sorted({r["DOCNUM"] for r in lines})
    if not docnums:
        return {}
    heads = []
    for name in ("APTRN", "ARTRN"):
        if not (account_dir / f"{name}.DBF").exists():
            continue
        hits = cdx_lookup.find_many(account_dir, name, "DOCNUM", docnums)
        if hits is None:
            return None
        heads += [r for r in _rows_at(account_dir, name, [n for numbers in hits.values() for n in numbers], ("DOCNUM", "USERID"))
                  if r["DOCNUM"] in docnums]
    ours = {r["DOCNUM"] for r in heads if S.is_pearnly(r["USERID"])}
    rest = {r["DOCNUM"] for r in heads} - ours
    if rest:
        ours |= writer_id.cc_written(account_dir, rest)
    wanted: Dict[str, Dict] = {}
    for r in lines:
        code = r["STKCOD"]
        if r["DOCNUM"] in ours and code not in wanted:
            wanted[code] = r
    return wanted


def _rows_at(account_dir: Path, name: str, recnos, fields) -> List[Dict]:
    """按行号（1 起）只读这几行未删的，升序，取这几栏（值同整表读的 ``live``）。"""
    from . import cdx_lookup

    t = _open(account_dir, name, dbf.READ_ONLY)
    try:
        return [{f: (_gv(r, f) or "") for f in fields} for r in cdx_lookup.records(t, recnos)]
    finally:
        t.close()


def backfill_committed(account_dir) -> None:
    """这张单提交成功(写前备份已丢弃):这本账套补过了,记下;没在这张单里补过的什么都不做。读写失败只记日志。"""
    import json

    key = _backfill_key(account_dir)
    if key not in _backfill_pending:
        return
    _backfill_pending.discard(key)
    done = _backfill_done()
    done[key] = _BACKFILL_VERSION
    path = _backfill_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        log.warning("记不下账套补建标记 %s: %s", key, e)


# ─── 真库存商品建档(STKTYP=0)· 「选库存」但账里无此品时用 ────────────────────
_STOCK_TYPE = stock_lookup.STOCK_TYPE
# 建全新库存目录档要照搬的结构字段(禁硬编码·全取自同账套真库存品模板)。含 ACCCOD——库存/
# COGS/收入科目联动键(与非库存不同:非库存自建 ISACC 简单映射,库存直接复用真库存品的 ST 段
# 映射,拿到正确的存货/成本科目)。品名/编码/余额(全 0)/审计另行覆写。
# 单位/类别列 **不在**克隆之列:模板只是「挂众数存货科目的那一行」,它的单位/类别是那一行商品
# 的属性,不是这套账的默认 —— 改从账套众数取(见 stock_defaults)。
# 换算系数(CFACTOR / PFACTOR / SFACTOR)也不克隆:新建的档四个单位列是同一个码,系数只能是 1;照抄模板那一行会抄来它的包装系数
# (例:模板计数单位「箱 = 20」→ 新品四个单位都是「袋」、计数系数却是 20;覆盖表 G-B1,11-12)。见 _NEW_ITEM_FACTORS。
# NEGALLOW 不在克隆之列 —— 它不是「结构」而是「这个品准不准卖成负」的策略,见下。
_STOCK_CLONE_FIELDS = (
    "VATCOD",
    "STKLEV",
    "STKCLASS",
    "ISINV",
    "ISSAL",
    "ISPUR",
    "ACCCOD",
)

# 新建库存品的「允许负库存」(Express 字段 ส/ค ติดลบได้? ∈ {Y,N,A},STMAS.NEGALLOW)留空 = 跟账套设置(ISINFO.NEGALLOW),
# 同 Express 自己新建物料的样子(本机 SINCTEST:库存品 41 件里 34 件是空、7 件 Y、没有 N)。
# 以前一律写 Y(理由是「新品当次就要卖成负」),等于替账套改了规矩:账套不许负库存时这件新品照样能卖成负——Express 自己不让写的
# 负数(覆盖表 G-B6,主会话 11-12 定稿:对所有入口生效;销货随单新建的行由 ``stock_guard`` 按结存 0 一起核)。
# 载荷 21 的行可以带 ``negallow``(空 / Y / N)指定;已建成 Y 的档不回改,客户既有物料的选项一律不碰。
_NEG_ALLOW_FOLLOW_BOOK = ""
# 新建库存品四个单位列同码,三个换算系数写 1(本机 SINCTEST:四个单位同码的 29 件库存品里 28 件三个系数都是 1)
_NEW_ITEM_FACTORS = {"CFACTOR": 1.0, "PFACTOR": 1.0, "SFACTOR": 1.0}


def find_stock_item_code(account_dir: Path, name: str, *, exempt: Optional[bool] = None, rec=None) -> Optional[str]:
    """只读:同名真库存主档(STKTYP=0·含 0 余额)的 STKCOD·归一精确。给新建前幂等查重。

    与 stock_sale.find_stock_item 的区别只在返回什么:那个还要结存和科目联动键来结转 COGS。
    **比对口径同一份**(stock_lookup),两边不许各截各的 —— 那正是长名重复建档的根。
    ``exempt``:只认免税的(VATCOD '0'),同 :func:`find_item_code`(免税的库存品,如生鲜农产品)。
    """
    rec = _active(rec)
    if exempt is None:
        found = stock_lookup.first_code(account_dir, name, (_STOCK_TYPE,))
    else:
        found = _first_by_vatcod(stock_lookup.find_rows(account_dir, name, (_STOCK_TYPE,)), exempt)
    return found or (_pending_code(rec, name, (_STOCK_TYPE,), exempt, account_dir) if rec is not None else None)


def _verify_stock_item_row(account_dir: Path, stkcod: str, zero_balance: bool = True) -> Optional[str]:
    """读回新建库存主档:码在 + STKTYP==0 + 余额为 0(新品)。ok 返 None;否则返错误。``zero_balance=False``:不看余额(照写时 APPLY 后
    才读回,同一张单的入库 / 出库已把结存记在这条新档上,余额由结存那一路的读回核)。"""
    t = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        for r in S.live_rows(t):  # 同 verify_item_row:软删旧档不算数
            if _gv(r, "STKCOD") == stkcod:
                typ = str(_gv(r, "STKTYP"))
                if typ != _STOCK_TYPE:
                    return f"STMAS {stkcod} STKTYP={typ!r} 非库存型(建库存档应为 0)"
                if zero_balance and float(_gv(r, "MREMBAL") or 0) != 0:
                    return f"STMAS {stkcod} 新库存品 MREMBAL≠0"
                return None
        return f"STMAS row {stkcod} not found after create"
    finally:
        t.close()


ERR_SERVICE_ITEM_NOT_FOUND = "SERVICE_ITEM_NOT_FOUND"


class ServiceItemMissing(ValueError):
    """销售的服务行：人选的物料（码，或「按名就是这件」）在账套里已找不到（被删 / 改成库存品）· 停下交人重选，不按名新建（12-18 用户定
    「非库存行对不上改出题」，人没选新建就不凭空建）。"""

    code = ERR_SERVICE_ITEM_NOT_FOUND


def nonstock_code(account_dir: Path, code: str, rec=None) -> bool:
    """``code`` 在账套里是一件非库存物料（STKTYP 3 / 4 / 5，软删不算；记录期间本单待追加的也算）。"""
    return nonstock_vatcod(account_dir, code, rec) is not None


def nonstock_vatcod(account_dir: Path, code: str, rec=None) -> Optional[str]:
    """``code`` 是一件非库存物料时回它的税码（``VATCOD``，可能是空串）；不是（不在、软删、是库存品）回 None。盘上的优先，再看本单待追加的。"""
    code = (code or "").strip()
    if not code:
        return None
    rows = stock_lookup.find_rows_by_code(account_dir, code, _NONSTOCK_TYPES)
    if rows:
        return str(rows[0].get("vatcod") or "")
    rec = _active(rec)
    for row in _pending(rec, "STMAS"):
        if str(row.get("STKCOD") or "").strip() == code and str(row.get("STKTYP")) in tuple(str(t) for t in _NONSTOCK_TYPES):
            return str(row.get("VATCOD") or "").strip()
    return None


class StockCodeMissing(ValueError):
    """云端下发的存货编码在账套里找不到(或不是库存品)· 交人重选,不回落按名找 / 新建。"""


class StockItem(NamedTuple):
    """find-or-create 库存主档的结果：码、是不是这次新建的。"""

    stkcod: str
    created: bool = False


class StockUnitMissing(ValueError):
    """要新建的库存品定不出单位（票面没写，或这本账的单位表里没有）。12-22 用户定「让人选一次」：不猜、不留空，整张不写，等人选了再写。
    写前核（:func:`guided.choices_needed`、代录 ``masters``）已经带着候选停下；这里兜底。"""

    code = "UNIT_CHOICE"  # 同 ``guided_keys.ERR_UNIT_CHOICE``


def _stock_unit(account_dir: Path, name: str, unit: str) -> str:
    """新建库存档的 QUCOD：票面（或人选的）单位解析成这套账认的合法码；解析不出抛 :class:`StockUnitMissing`。"""
    code = unit_code.resolve(account_dir, unit)
    if not code:
        raise StockUnitMissing(f"new stock item {name!r} has no unit this account set knows ({unit!r})")
    return code


@records
def ensure_stock_item(
    account_dir: Path,
    name: str,
    *,
    userid: str = S.PEARNLY_USERID,
    unit: str = "",
    acccod: str = "",
    code: str = "",
    exempt: Optional[bool] = None,
    stkgrp: str = "",
    negallow: str = _NEG_ALLOW_FOLLOW_BOOK,
    rec=None,
) -> StockItem:
    """find-or-create 真库存商品主档(STKTYP=0),返回 StockItem。照写:只记进记录器(:func:`recorder_for`),读回见 :func:`verify_created`。

    ``stkgrp`` / ``negallow``(载荷 21 的行键):新建时写这个分类 / 「允许负库存」(空 = 跟账套);不给 = 分类取账套众数、允许负库存留空。

    「选库存」但客户账里没这品时用:建一条 **0 余额** 的真库存目录档(克隆同账套真库存品的结构
    + 库存/成本科目联动),让商品出现在 Express 库存目录、且日后进货可复用/走 V2-b。全新品当次
    销售没有任何成本基础 → 调用方按无成本卖(不结转 COGS·卖成负库存),日后进货再滚出真成本。
    `acccod`=账套配置的存货科目组,只在账里一条库存品都没有、要抄服务品档时用得上。
    禁硬编码:结构字段全从模板克隆,单位/类别取账套众数,仅覆写品名/编码/余额/审计。
    """
    rec = _active(rec)
    if (code or "").strip():
        # 复核时选定了 Express 存货:只认这个码,不在就报错交人重选(不按名找、不新建)。
        if stock_lookup.find_rows_by_code(account_dir, code, (stock_lookup.STOCK_TYPE,)) or any(
                str(row.get("STKCOD") or "").strip() == code.strip() and str(row.get("STKTYP")) == _STOCK_TYPE
                for row in _pending(rec, "STMAS")):
            return StockItem(code.strip())
        raise StockCodeMissing(f"所选存货 {code} 在 Express 里已不存在或不是库存品,请重新选择")
    nm = (name or "").strip()
    if not nm:
        raise ValueError("ensure_stock_item: 空品名")

    found = find_stock_item_code(account_dir, nm, exempt=exempt, rec=rec)
    if found:
        return StockItem(found)

    # 模板取「账套里用得最多的存货科目」那一类,且该科目须经 GLACC 判定确是存货科目;
    # 账里没库存品则抄服务品档 + 传入的存货科目组。判不出存货科目就抛,交会计 —— 见 stock_template。
    tpl = stock_template.pick(account_dir, _STOCK_CLONE_FIELDS, acccod=acccod, pending=_pending(rec, "STMAS"))
    defaults = stock_defaults.read(account_dir, _pending(rec, "STMAS"))  # live_rows 读:记录期间已含本单待追加的
    qucod = _stock_unit(account_dir, nm, unit)
    stkcod = _next_stkcod(account_dir, rec)
    # 主档审计列记**真实建档日**,不是发票日:这条档就是今天在这台机器上建出来的,写成发票日
    # (真机实测写成 2026-05-31,而档是 07-25 建的)等于伪造建档时间,查「谁什么时候建的」全乱。
    today = _dt.date.today()

    row = {f: tpl[f] for f in _STOCK_CLONE_FIELDS if tpl.get(f) not in ("", None)}
    row.update(
        {
            "STKCOD": stkcod,
            "STKDES": stock_lookup.storage_des(account_dir, nm),
            "STKDES2": stock_lookup.storage_des(account_dir, nm),
            "STKTYP": _STOCK_TYPE,
            # 全新品:结存/货值全 0,日后进货再滚(移动均价)。
            "TOTBAL": 0.0,
            "TOTVAL": 0.0,
            "MREMBAL": 0.0,
            "MREMVAL": 0.0,
            "USERID": userid,
            "CREBY": userid,
            "CREDAT": today,
            "CHGDAT": today,
            "STATUS": "",  # 商品 STATUS 一律空白(写 'A' 反被 Express 商品列表过滤掉)
            "NEGALLOW": (negallow or _NEG_ALLOW_FOLLOW_BOOK).strip().upper(),  # 空 = 跟账套 · 见常量处
        }
    )
    # 单位在真账套里是四列联动的:70EXP 162 个库存品 QUCOD==CQUCOD==PQUCOD==SQUCOD 无一例外。
    # 只改 QUCOD 会造出真账里不存在的形状(主档单位 พค、采购/销售单位却是模板那行的 กง),
    # 正是 unit_code 那条"主档与卡片自相矛盾"的旧伤。四列同码,换算系数一律 1(不抄模板的,见 _NEW_ITEM_FACTORS)。
    row.update({f: qucod for f in ("QUCOD", "CQUCOD", "PQUCOD", "SQUCOD")})
    row.update(_NEW_ITEM_FACTORS)
    group = (stkgrp or "").strip() or defaults.stkgrp
    if group:  # 取不到就不写,交 DBF 用列默认(别把 '' 塞进去当"填过了")
        row["STKGRP"] = group
    if exempt:  # 免税行要的库存品(10-29 真实语料:生鲜等免税行的库存品主档 VATCOD '0'):建成免税的
        row["VATCOD"] = EXEMPT_VATCOD
    elif exempt is False and row.get("VATCOD") == EXEMPT_VATCOD:
        row["VATCOD"] = NORMAL_VATCOD  # 应税行要的库存品，抄来的模板却是免税的：按正常税率建

    _append(account_dir, "STMAS", row, rec)
    return StockItem(stkcod, True)   # 读回在提交后(verify_created)


# ─── 带记录器建的主档:APPLY 之后一次读回 ────────────────────────────────────────


def created_codes(rec) -> Tuple[List[str], List[str]]:
    """本单记录器里待追加 / 已追加的新主档:(非库存品码, 库存品码)。给 APPLY 后的 :func:`verify_created`。"""
    nonstock, stock = [], []
    for row in _pending(rec, "STMAS"):
        code = str(row.get("STKCOD") or "").strip()
        (stock if str(row.get("STKTYP")) == _STOCK_TYPE else nonstock).append(code)
    return nonstock, stock


def verify_created(account_dir: Path, nonstock: List[str] = (), stock: List[str] = (),
                   accounts: Dict[str, str] = None) -> Optional[str]:
    """APPLY 之后读回本单新建的主档(同不带记录器时每建一件就读回的那几道:码在、类型对、新库存品余额 0、ISACC 映射在),再按码索引
    查一次(:func:`master_create.indexed_once`)。``accounts`` = {ACCCOD: 科目码}。全对回 None,否则回第一条错误;同码被别人同时建了
    抛 ``master_create.CodeTakenMeanwhile``(调用方撤回整单,按「等账套」稍后重写)。"""
    for code in nonstock:
        err = verify_item_row(account_dir, code)
        if err:
            return err
    for code in stock:
        err = _verify_stock_item_row(account_dir, code, zero_balance=False)  # 同单入库 / 出库已动结存,余额由结存读回核
        if err:
            return err
    for acccod, account in (accounts or {}).items():
        if _find_acccod(account_dir, account) != acccod:
            return f"ISACC {acccod}→{account} readback failed"
    # 再按 Express 的码索引查一次:查不到 = 索引没跟上;同码不止一条 = Express 同一刻也建了这个码(抛 master_create.CodeTakenMeanwhile)
    from . import master_create

    return (master_create.indexed_once(account_dir, "STMAS", "STKCOD", list(nonstock) + list(stock))
            or master_create.indexed_once(account_dir, "ISACC", "ACCCOD", list(accounts or {})))


def created_accounts(rec) -> Dict[str, str]:
    """本单记录器里新建的 ISACC 映射:{ACCCOD: 科目码}。"""
    return {str(row.get("ACCCOD") or "").strip(): str(row.get("ACCNUM01") or "").strip() for row in _pending(rec, "ISACC")}
