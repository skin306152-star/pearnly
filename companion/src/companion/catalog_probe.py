# -*- coding: utf-8 -*-
"""商品/客户目录 + 记账指纹上报(只读 · best-effort · 喂云端 catalog_resolver / posting_profile)。

- 商品(STMAS):{code=STKCOD, name=STKDES, kind}·kind = stock(STKTYP=0)| non_stock(其它)。
- 客户(ARMAS):{code=CUSCOD, name=CUSNAM, tax_id=TAXID}。
- 记账指纹:{stock_master_count, stcrd_lines, stcrd_lines_moving_stock}·供云端推断这家永续/非库存
  (动库存行占比高 = 永续)。moving = not stcrd_no_stock_impact(见 dbf_schema · MREMBAL/LOTBAL 等非零)。
- 存货科目组候选(ISACC):账套没配存货科目组是「选库存」唯一还会 escalate 的口子,云端要能就地
  渲染下拉让会计选一个,本机就得先把候选连同科目名/在用品数报上去,否则那个 escalate 是死胡同。
- 仓库(1.12.18 起,评估 docs/work/2026-11-07-cowork-express-warehouse-评估.md):代码表 ISTAB(TABTYP=21)的全部仓 + 主仓
  ISINFO.MAINLOC,{code,name,main,used}。used = 这套账 STCRD 里动库存的进货 / 销货行(POSOPR 0 / 9,Cowork 推的就是这两种)
  出现过的仓(与记账指纹同一遍扫,不多读一次)或主仓;只做调拨、领用、调整用到的仓不算(11-08 测试机 615 本副本:按全部动库存行
  算 275 本两个以上,只按进货 / 销货算 175 本)。云端只在「在用的仓」有两个以上时才让人选仓(Express 模板自带 01、02,按代码表判
  等于每家都问)。main / used 是 "1",否则不带。

全程只读。商品 / 客户 / 供应商不限行数,每次上报都带 ``truncated``(没报全的那几张的名字,报全了是空列表;服务端按它认,见服务端
`report_rules.catalog_incomplete`,只有大到 :data:`CATALOG_MAX_BYTES` 才会没报全,12-22 M1:原来读到 2 万行就停、不说,后面的被当成账套里没有,建议新建)。读坏的分两种(12-14 K):
- 主档三张(STMAS 商品 / ARMAS 客户 / APMAS 供应商)读不到 —— 表不在、账套目录够不着、被 Express 锁着 / 独占打开、读到一半出错 ——
  抛 :class:`MasterReadFailed`(带原因码),绝不当成「读出来是空的」交上去:12-14 线上一台电脑在 Express 占着账套时读,三张全吞成
  0 条、回报成功,服务端拿空表盖掉了好的资料,引导卡把 25 张票卡在「读不到科目表」。表在、打得开、确实 0 行的照实报空。
- 其余几块(部门、仓库、单位表、记账指纹、存货科目组)照旧逐块隔离:读坏了不带 / 给空,不挡主档。
读不到时调用方不交这一份:按需重读回失败与原因码,平时的心跳不带目录(服务端留着上一份)。
"""

from __future__ import annotations

import datetime as _dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import dbf

from . import dbf_schema as S
from . import account_rules, payment_methods, stock_lookup, stock_template
from .logger import get_logger

log = get_logger(__name__)

# 商品、客户、供应商三张合计上报这么大为止(UTF-8 的 JSON 字节)。理由:服务端一份账套的主档最多存 32MB、站点 nginx 一次请求最多 41MB,
# 超过会整个心跳都报不上去(电脑显示离线)。约合三张各 3.7 万行;语料里最大的一本 3MB。真超过时从最大的那张尾部减,名字写进 ``truncated``
CATALOG_MAX_BYTES = 24 * 1024 * 1024

# 库存卡只扫最近这么多行(表尾):判「哪些仓在用」「这家动不动库存」看近期就够,整表扫(百万行)会拖住每 30 分钟一次的目录上报。
# 12-22 M3 前扫的是开头(最老)的 10 万行,后来启用的仓判成不在用、不问就写主仓
_MAX_STCRD_SCAN = 100000
_MAX_ISACC_CANDIDATES = 20  # 候选是给会计点的下拉,不是把整张 ISACC 搬上云
_FIXED_ASSET_ACCTYP = "F"  # ISACC.ACCTYP:S=商品/服务科目组 · F=固定资产模块自己的组


# 读不到主档时的原因码（按需重读回失败时交给服务端，原样记在那次请求上）
ERR_UNREACHABLE = "ERR_ACCOUNT_SET_UNREACHABLE"  # 账套目录够不着（网络盘没连上、盘符没映射、没权限列目录）
ERR_TABLE_MISSING = "ERR_MASTER_TABLE_MISSING"   # 目录在、这张主档表不在
ERR_TABLE_LOCKED = "ERR_MASTER_TABLE_LOCKED"     # 表被 Express 锁着 / 独占打开（共享冲突、锁冲突、拒绝访问）
ERR_READ_FAILED = "ERR_MASTER_READ_FAILED"       # 其余读坏（读到一半出错、表头坏）
REQUIRED_TABLES = ("STMAS", "ARMAS", "APMAS")    # 每本 Express 账套都有；读不到就不报这一份
# Windows 的共享冲突 / 锁冲突 / 拒绝访问（ERROR_SHARING_VIOLATION 32、ERROR_LOCK_VIOLATION 33、ERROR_ACCESS_DENIED 5）
_LOCK_WINERRORS = (5, 32, 33)


class MasterReadFailed(Exception):
    """主档读不到（不是「读出来是空的」）：``code`` 是原因码（``ERR_*``），``table`` 是哪张表。"""

    def __init__(self, code: str, table: str = "", detail: str = ""):
        super().__init__(f"{code} {table} {detail}".strip())
        self.code, self.table = code, table


def reason(error: BaseException, table: str = "") -> MasterReadFailed:
    """一次读档异常 → 带原因码的 :class:`MasterReadFailed`（已经是的原样回；顺着 ``__cause__`` 找最里面的系统错误）。"""
    if isinstance(error, MasterReadFailed):
        return error
    found: BaseException | None = error
    seen = 0
    while found is not None and seen < 5:
        if isinstance(found, OSError):
            if getattr(found, "winerror", None) in _LOCK_WINERRORS or isinstance(found, PermissionError):
                return MasterReadFailed(ERR_TABLE_LOCKED, table, str(found))
            if isinstance(found, FileNotFoundError):
                return MasterReadFailed(ERR_TABLE_MISSING, table, str(found))
            return MasterReadFailed(ERR_UNREACHABLE, table, str(found))
        found, seen = found.__cause__ or found.__context__, seen + 1
    return MasterReadFailed(ERR_READ_FAILED, table, str(error))


def _open_ro(account_dir, name: str, required: bool = False):
    """只读打开账套下的 <name>.DBF(大小写兼容);不存在返 None。``required``(主档三张):不存在时抛 :class:`MasterReadFailed`
    (目录够不着 / 表不在分开说),打开出错照原因抛,不当成没有这张表。"""
    base = Path(account_dir)
    for cand in (f"{name}.DBF", f"{name.lower()}.dbf"):
        p = base / cand
        if p.exists():
            t = S.Table(str(p), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
            try:
                t.open(dbf.READ_ONLY)
            except Exception as error:
                if required:
                    raise reason(error, name) from error
                raise
            return t
    if required:
        try:
            listed = base.is_dir()
        except OSError:
            listed = False
        raise MasterReadFailed(ERR_TABLE_MISSING if listed else ERR_UNREACHABLE, name, str(base))
    return None


def _gv(rec, field: str) -> str:
    try:
        v = rec[field]
    except Exception:
        return ""
    if isinstance(v, str):
        return v.strip()
    return "" if v is None else str(v)


def _iter_records(account_dir, name: str):
    """只读逐行 yield 非删除记录(统一 open / close / finally · 三个 probe 共用)。主档三张(:data:`REQUIRED_TABLES`)读不到、
    读到一半出错抛 :class:`MasterReadFailed`;别的表不在照旧跳过。"""
    required = name in REQUIRED_TABLES
    t = _open_ro(account_dir, name, required=required)
    if t is None:
        return
    try:
        for r in S.all_rows(t):
            if not dbf.is_deleted(r):
                yield r
    except Exception as error:
        if required:
            raise reason(error, name) from error
        raise
    finally:
        t.close()


def item_accounts(rows) -> Dict[str, Tuple[str, str]]:
    """ISACC 行 → ``{科目组: (成本 / 费用科目 ACCNUM01, 收入科目 ACCNUM03)}``（非库存品挂的科目，同 ``product_master._ensure_acccod``
    的建法）。``rows`` 是 ``(ACCCOD, ACCNUM01, ACCNUM03)``。同组多行取第一行（物理行序）。"""
    out: Dict[str, Tuple[str, str]] = {}
    for group, cost, income in rows:
        group = str(group or "").strip()
        if group and group not in out:
            out[group] = (str(cost or "").strip(), str(income or "").strip())
    return out


def with_accounts(row: Dict[str, str], group: str, accounts: Dict[str, Tuple[str, str]]) -> Dict[str, str]:
    """非库存品一行带上它挂的科目（``account`` 成本 / 费用、``income`` 收入，1.12.28 起报）：服务端没定科目的行按同名物料的科目记
    （`express_rules.push.choices.catalog_line_accounts`，12-10 用户定）。库存品、联不上科目组的不带。"""
    if row.get("kind") == "stock":
        return row
    cost, income = accounts.get(str(group or "").strip(), ("", ""))
    return {**row, **({"account": cost} if cost else {}), **({"income": income} if income else {})}


# 库存品的包装单位（STMAS）→ 上报的键：与 ERP 整读（`express_masters._product`）同名同写法
_PACK_FIELDS = (("sale_unit", "SQUCOD", "sale_factor", "SFACTOR"), ("purchase_unit", "PQUCOD", "purchase_factor", "PFACTOR"),
                ("count_unit", "CQUCOD", "count_factor", "CFACTOR"))


def item_units(value) -> Dict[str, str]:
    """一件库存品的单位：库存单位 ``unit`` 与三个包装单位、换算（12-23，票面单位对不上时服务端据此出题）。``value(栏)`` 取这一行的值。
    省体积：包装单位与库存单位同码、换算也是 1（或没填）的整对不带，换算是 0 或 1 的不带。没有这一栏的老表读出来是空，不带键。"""
    from .express_masters import number

    base = value("QUCOD")
    out = {"unit": base} if base else {}
    for unit_key, unit_field, factor_key, factor_field in _PACK_FIELDS:
        code = value(unit_field)
        try:
            factor = number(value(factor_field))
        except (ValueError, ArithmeticError):  # 一格坏数不挡整份目录
            factor = "0"
        if not code or (code == base and factor in ("0", "1")):
            continue
        out[unit_key] = code
        if factor not in ("0", "1"):
            out[factor_key] = factor
    return out


def probe_products(account_dir) -> Tuple[List[Dict[str, str]], int]:
    """STMAS → ([{code,name,kind,account?,income?,unit?…}], stock_master_count)。kind 按 STKTYP 是否 "0"；非库存品带挂的科目
    （:func:`with_accounts`），库存品带单位（:func:`item_units`）。"""
    out: List[Dict[str, str]] = []
    stock_n = 0
    try:
        accounts = item_accounts((_gv(r, "ACCCOD"), _gv(r, "ACCNUM01"), _gv(r, "ACCNUM03"))
                                 for r in _iter_records(account_dir, "ISACC"))
    except Exception:  # noqa: BLE001 — 存货科目组不是主档：读坏了这次非库存品不带科目，不挡商品主档（同模块说明）
        log.warning("[catalog] ISACC 读不到，非库存品这次不带科目: %s", account_dir)
        accounts = {}
    for r in _iter_records(account_dir, "STMAS"):
        code = _gv(r, "STKCOD")
        name = _gv(r, "STKDES")
        if not code and not name:
            continue
        is_stock = str(_gv(r, "STKTYP")) == "0"
        if is_stock:
            stock_n += 1
        out.append(with_accounts(
            {
                "code": code,
                "name": name,
                "kind": "stock" if is_stock else "non_stock",
                **(item_units(lambda field, r=r: _gv(r, field)) if is_stock else {}),
            }, _gv(r, "ACCCOD"), accounts)
        )
    return out, stock_n


def probe_customers(account_dir) -> List[Dict[str, str]]:
    """ARMAS → [{code,name,tax_id,branch}]。branch=ORGNUM 归一 5 位(0/空=总店 00000)。
    每家另带 ``srv``:这家在本账套赊销单上的服务品销项税口径串(同 probe_suppliers,11-12 晚);ARTRN 读不了就不带；
    ``cash``:这家在本账套的现销单张数(12-28 D-199,`service_vat.cash_column`,同一趟读),没读全就不带。"""
    from . import service_vat

    known, read = service_vat.customer_report(account_dir)
    out: List[Dict[str, str]] = []
    for r in _iter_records(account_dir, "ARMAS"):
        code = _gv(r, "CUSCOD")
        name = _gv(r, "CUSNAM")
        if not code and not name:
            continue
        out.append(
            {
                "code": code,
                "name": name,
                "tax_id": _gv(r, "TAXID"),
                "branch": S.orgnum_to_branch5(_gv(r, "ORGNUM")),
                **({"srv": known.get(code) or service_vat.NO_HISTORY} if read else {}),
            }
        )
    cash = service_vat.cash_column(account_dir, [row["code"] for row in out])
    return [{**row, service_vat.CASH_KEY: cash[row["code"]]} for row in out] if cash else out


def probe_suppliers(account_dir) -> List[Dict[str, str]]:
    """APMAS → [{code,name,tax_id,branch}](同 probe_customers 口径)。

    云端复核时让会计从这里选供应商档(同税号多分店 / 名称对不上时),选一次记住;不报就只能靠小助手按名猜。
    每家另带 ``srv``:这家在本账套赊购单上的服务品进项税口径串(``service_vat``,10-29;"0" = 没有历史),服务端据此判
    写之前要不要问人;APTRN 读不了就不带(服务端当旧版,不问)。
    另带 ``ivt``:这家小票税额抵不抵进项的历史口径串(``input_vat``,12-03;"0" = 没有历史),服务端据此推荐;读不了就不带。
    """
    from . import input_vat, service_vat

    known, read = service_vat.supplier_report(account_dir)
    claims, claims_read = input_vat.supplier_report(account_dir)
    out: List[Dict[str, str]] = []
    for r in _iter_records(account_dir, "APMAS"):
        code = _gv(r, "SUPCOD")
        name = _gv(r, "SUPNAM")
        if not code and not name:
            continue
        out.append(
            {
                "code": code,
                "name": name,
                "tax_id": _gv(r, "TAXID"),
                "branch": S.orgnum_to_branch5(_gv(r, "ORGNUM")),
                **({"srv": known.get(code) or service_vat.NO_HISTORY} if read else {}),
                **({input_vat.KEY: claims.get(code) or input_vat.NO_HISTORY} if claims_read else {}),
            }
        )
    return out


# Express 部门表:ISTAB 里 TABTYP='50' 的行(真账 69SINCER:原账部门码 SUTI 在这里,单头 DEPCOD 4 位)。
_DEPARTMENT_TABTYP = "50"


def probe_departments(account_dir) -> List[Dict[str, str]]:
    """ISTAB(TABTYP=50)→ [{code,name}]:账套设置里选一次部门,随载荷下发(`depcod`)。"""
    out: List[Dict[str, str]] = []
    for r in _iter_records(account_dir, "ISTAB"):
        if _gv(r, "TABTYP") != _DEPARTMENT_TABTYP:
            continue
        code = _gv(r, "TYPCOD")
        if not code:
            continue
        out.append({"code": code, "name": _gv(r, "TYPDES") or _gv(r, "SHORTNAM")})
    return out


# 部门用法（1.12.28，Cowork 12-15 按批预选部门的预填依据）：销货 / 进货单头表里近 12 个月有效单（含 PEARNLY 写的、不含作废）
# 按单种数各部门码几张，``""`` = 没填。只读表尾这么多行（一次预取，同 `_scan_stcrd` 不逐行隔网读）
_MAX_USAGE_SCAN = 30000
_USAGE_DAYS = 365
_USAGE_TABLES = (("ARTRN", {code: kind for kind, code in S.SALES_RECTYP.items()}),
                 ("APTRN", {code: kind for kind, code in S.RECTYP.items()}))


# 部门用法按表的（大小, 修改时间）与日期记在本进程：表没变（没录新单、没改单）就不重扫（例行上报每 30 分钟一次，老办公机要轻）
_USAGE_CACHE: Dict[str, tuple] = {}
_STCRD_CACHE: Dict[str, tuple] = {}  # 库存卡那一遍（`_scan_stcrd`）同样：路径 → (（路径, 大小, 修改时间）, 结果)


def _stamp(account_dir, name: str):
    for cand in (f"{name}.DBF", f"{name.lower()}.dbf"):
        p = Path(account_dir) / cand
        try:
            st = p.stat()
        except OSError:
            continue
        return str(p), st.st_size, st.st_mtime_ns
    return None


def probe_department_usage(account_dir, today: Optional[_dt.date] = None) -> Dict[str, Dict[str, int]]:
    """``{"IV": {部门码: 张数}, "HS": …, "RR": …, "HP": …}``（读到的单种都有一键，空的也有）。
    表不在就没有那两键；读坏了抛（调用方不报这一块，服务端当没读到、不预填）。表没变、同一天的照用上次数的。"""
    today = today or _dt.date.today()
    since = today - _dt.timedelta(days=_USAGE_DAYS)
    out: Dict[str, Dict[str, int]] = {}
    for name, kinds in _USAGE_TABLES:
        stamp = _stamp(account_dir, name)
        cached = _USAGE_CACHE.get(stamp[0]) if stamp else None
        if cached and cached[0] == (stamp, today):
            out.update({kind: dict(counts) for kind, counts in cached[1].items()})
            continue
        t = _open_ro(account_dir, name)
        if t is None:
            continue
        try:
            counts = {kind: {} for kind in kinds.values()}
            with S.purpose("report"):
                for r in S.range_rows(t, max(0, len(t) - _MAX_USAGE_SCAN), live_only=True):
                    kind = kinds.get(_gv(r, "RECTYP"))
                    if not kind or _gv(r, "DOCSTAT").upper() == "C":
                        continue
                    try:
                        day = r["DOCDAT"]
                    except Exception:  # noqa: BLE001 — 没有日期栏的表照样数
                        day = None
                    if isinstance(day, _dt.date) and day < since:
                        continue
                    code = _gv(r, "DEPCOD")
                    bucket = counts[kind]
                    bucket[code] = bucket.get(code, 0) + 1
            out.update(counts)
            if stamp:
                _USAGE_CACHE[stamp[0]] = ((stamp, today), {kind: dict(found) for kind, found in counts.items()})
        finally:
            t.close()
    return out


def has_department(account_dir, code: str):
    """部门码在不在这份账套的部门表（ISTAB TABTYP=50）里 → True / False；读不了表回 None（判不了，调用方照旧）。
    本机配置的默认部门写前用它核（11-22：记住的选择在用时按当前判据复核，不在就当没设）。"""
    want = str(code or "").strip()
    try:
        table = _open_ro(account_dir, "ISTAB")
        if table is None:
            return None
        try:
            return any(not dbf.is_deleted(r) and _gv(r, "TABTYP") == _DEPARTMENT_TABTYP and _gv(r, "TYPCOD") == want
                       for r in S.all_rows(table))
        finally:
            table.close()
    except Exception:  # noqa: BLE001 - 读不了部门表不拦写账，照旧用本机配置
        return None


def probe_stcrd_fingerprint(account_dir) -> Tuple[int, int]:
    """STCRD → (stcrd_lines, stcrd_lines_moving_stock)。moving = 有真实库存影响的明细行。"""
    lines, moving, _locations = _scan_stcrd(account_dir)
    return lines, moving


# 算「在用的仓」只看这两种行:进货(0)、销货(9),同 dbf_schema 写这两种单时的 POSOPR
_TRADE_POSOPR = (S.STCRD_POSOPR_PURCHASE, S.STCRD_POSOPR)


def _scan_stcrd(account_dir) -> Tuple[int, int, set]:
    """STCRD 表尾 `_MAX_STCRD_SCAN` 行（最近的）→ (没删的行数, 动库存的行数, 动库存的进货 / 销货行用过的仓码)。服务端只用前两个数的比例
    （`posting_profile._moving_ratio`）。这一段一次预取进内存（登记用途 ``report``），不逐行隔网读（12-10：BIGA 逐行读 10 万次往返
    111 秒）；表没变（大小、修改时间）就用上次数的，不重扫。"""
    stamp = _stamp(account_dir, "STCRD")
    cached = _STCRD_CACHE.get(stamp[0]) if stamp else None
    if cached and cached[0] == stamp:
        lines, moving, locations = cached[1]
        return lines, moving, set(locations)
    t = _open_ro(account_dir, "STCRD")
    if t is None:
        return 0, 0, set()
    lines = moving = 0
    locations: set = set()
    try:
        with S.purpose("report"):
            for r in S.range_rows(t, max(0, len(t) - _MAX_STCRD_SCAN), live_only=True):
                lines += 1
                if not S.stcrd_no_stock_impact(r):
                    moving += 1
                    code = _gv(r, "LOCCOD")
                    if code and _gv(r, "POSOPR") in _TRADE_POSOPR:
                        locations.add(code)
    finally:
        t.close()
    if stamp:
        _STCRD_CACHE[stamp[0]] = (stamp, (lines, moving, frozenset(locations)))
    return lines, moving, locations


# Express 仓库代码表:ISTAB 里 TABTYP='21' 的行(写入时校验仓库码、ERP 按需读主档用的也是这一段)。
_WAREHOUSE_TABTYP = "21"


def probe_warehouses(account_dir, used=()) -> List[Dict[str, str]]:
    """ISTAB(TABTYP=21)+ 主仓 → [{code,name,main?,used?}]。``used``:STCRD 动库存的进货 / 销货行出现过的仓码(`_scan_stcrd`)。
    代码表里的全列(12-22:原来列到 200 个就停,真实账套里有 278 个的,近半年在用的 44、45、46 仓排在后面、选不到也不问)。
    主仓不在代码表里(少见)也列上、标 main / used:写入时不带仓码就是写它。"""
    main = _main_location(account_dir)
    used = set(used or ()) | ({main} if main else set())
    out: List[Dict[str, str]] = []
    seen = set()
    for r in _iter_records(account_dir, "ISTAB"):
        if _gv(r, "TABTYP") != _WAREHOUSE_TABTYP:
            continue
        code = _gv(r, "TYPCOD")
        if not code or code in seen:
            continue
        seen.add(code)
        out.append(_warehouse(code, _plain(_gv(r, "TYPDES") or _gv(r, "SHORTNAM")), main, used))
    if main and main not in seen:
        out.insert(0, _warehouse(main, "", main, used))
    return out


# Express 单位表:ISTAB 里 TABTYP='20' 的行(写账认单位用的也是这一段,`unit_code`)。
_UNIT_TABTYP = "20"


def probe_units(account_dir) -> List[Dict[str, str]]:
    """ISTAB(TABTYP=20)→ [{code,name,short}]:随单新建的库存物料定不出单位时让人选(12-22),与 ERP 整读(`express_masters`)同形状。"""
    out: Dict[str, Dict[str, str]] = {}
    for r in _iter_records(account_dir, "ISTAB"):
        code = _gv(r, "TYPCOD")
        if _gv(r, "TABTYP") != _UNIT_TABTYP or not code or code in out:
            continue
        short = _gv(r, "SHORTNAM")
        out[code] = {"code": code, "name": _gv(r, "TYPDES") or short, "short": short}
    return list(out.values())


def _main_location(account_dir) -> str:
    """主仓 ISINFO.MAINLOC(写入时没带仓库码就写它;只读、读不到回空)。"""
    for r in _iter_records(account_dir, "ISINFO"):
        return _gv(r, "MAINLOC")
    return ""


def _warehouse(code: str, name: str, main: str, used: set) -> Dict[str, str]:
    row = {"code": code, "name": name}
    if code == main:
        row["main"] = "1"
    if code in used:
        row["used"] = "1"
    return row


def probe_isacc_candidates(account_dir) -> List[Dict[str, Any]]:
    """ISACC → 存货科目组候选(全量 · 带 fit 判据)。排序:fit 优先 · used_by 降序。

    fit 直接问 stock_template.assert_usable_group(存货科目 + 销货成本科目)—— 判据只留一份:下拉里能选中、
    自动建档却过不了的组,等于让会计白选一次再撞同一堵墙。
    ACCTYP='F' 是固定资产模块自己的组(FA01..FA13),70EXP 全 162 条 STKTYP=0 无一挂在其下,
    放进存货下拉只会诱人选错,故不列。

    逐条复判会重扫 ISACC/GLACC(ISACC 是配置表 · 百来行,70EXP 实测 90 条 1.3 秒),
    挂在 30 分钟节流的心跳上值这个代价 —— 省这几秒不值得让判据分叉成两份。
    """
    groups = _isacc_groups(account_dir)
    if not groups:
        return []
    names = _glacc_names(account_dir)
    used = _stock_acccod_usage(account_dir)
    out = [
        {
            "code": code,
            "desc": desc,
            "inv_acc": inv,
            "inv_acc_name": names.get(inv, ""),
            "cogs_acc": cogs,
            "cogs_acc_name": names.get(cogs, ""),
            "used_by": used.get(code, 0),
            "fit": _fits_inventory(account_dir, code),
        }
        for code, desc, inv, cogs in groups
    ]
    # 稳定排序:并列时保持 ISACC 物理行序 → 同一账套每次上报的顺序一致
    out.sort(key=lambda c: (not c["fit"], -c["used_by"]))
    return out


def _isacc_groups(account_dir) -> List[Tuple[str, str, str, str]]:
    """ISACC → [(ACCCOD, 描述, 存货科目 ACCNUM01, 成本科目 ACCNUM02)],去重保持物理行序。"""
    out: List[Tuple[str, str, str, str]] = []
    seen = set()
    for r in _iter_records(account_dir, "ISACC"):
        code = _gv(r, "ACCCOD")
        if not code or code in seen or _gv(r, "ACCTYP") == _FIXED_ASSET_ACCTYP:
            continue
        seen.add(code)
        desc = _plain(_gv(r, "ACCDES") or _gv(r, "ACCDES2"))
        out.append((code, desc, _gv(r, "ACCNUM01"), _gv(r, "ACCNUM02")))
    return out


def _glacc_names(account_dir) -> Dict[str, str]:
    """科目码 → 显示名:泰文 ACCNAM 优先,空则退英文 ACCNAM2。"""
    out: Dict[str, str] = {}
    for r in _iter_records(account_dir, "GLACC"):
        num = _gv(r, "ACCNUM")
        if num:
            out[num] = _plain(_gv(r, "ACCNAM") or _gv(r, "ACCNAM2"))
    return out


def _stock_acccod_usage(account_dir) -> Dict[str, int]:
    """各 ACCCOD 下挂着多少 STKTYP=0 库存品 —— 会计据此认哪个组是这套账真在用的。"""
    out: Dict[str, int] = {}
    for r in _iter_records(account_dir, "STMAS"):
        if str(_gv(r, "STKTYP")) != stock_lookup.STOCK_TYPE:
            continue
        code = _gv(r, "ACCCOD")
        if code:
            out[code] = out.get(code, 0) + 1
    return out


def _fits_inventory(account_dir, acccod: str) -> bool:
    """这个组能不能用:存货科目过自动建档那关(GLACC 资产类 + 存货类名),且存货、销货成本两个科目都配了
    (写账那关 ``stock_sale.stock_accounts``:缺一个就停在 STOCK_IN_FAILED。11-20 69EXP TEST 有组只配了存货科目,
    选了它写账才失败)。判据与写账、建档同一份(`stock_template.assert_usable_group`),不另写一套。"""
    try:
        stock_template.assert_usable_group(account_dir, acccod)
        return True
    except stock_template.InventoryAccountUnfit:
        return False


def _plain(text: str) -> str:
    """名称里混着 NBSP(Express 录入残留)→ 归一成普通空格,免得云端按空格切词搜不着。"""
    return (text or "").replace("\xa0", " ").strip()


def _catalog_masters(
    account_dir,
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], int]:
    """商品与客户(主档):读不到抛 :class:`MasterReadFailed`,不吞成空表(12-14 K)。"""
    try:
        products, stock_n = probe_products(account_dir)
        customers = probe_customers(account_dir)
    except Exception as error:
        failed = reason(error)
        log.warning("[catalog] 主档读不到 %s %s: %s", failed.code, failed.table, account_dir)
        raise failed from error
    return products, customers, stock_n


def _suppliers(account_dir) -> List[Dict[str, str]]:
    """供应商(主档):同 :func:`_catalog_masters`,读不到抛,不吞成空表。"""
    try:
        return probe_suppliers(account_dir)
    except Exception as error:
        failed = reason(error, "APMAS")
        log.warning("[catalog] 主档读不到 %s %s: %s", failed.code, failed.table, account_dir)
        raise failed from error


def _optional(probe, account_dir) -> List[Dict[str, str]]:
    try:
        return probe(account_dir)
    except Exception:
        log.exception("%s failed: %s", probe.__name__, account_dir)
        return []


def _pay_methods(account_dir) -> Dict[str, Any]:
    """账套自己的付款 / 收款方式与现金科目（12-24 D-56，同 ERP 主档读回那三栏）：现购 / 现销写明转账付的，服务端按它出题。
    读不出哪一栏就不带哪一栏（服务端留着上一份）。"""
    found: Dict[str, Any] = {}
    for key, read in (("payment_types", lambda: payment_methods.reported(account_dir, payment_methods.PAYMENT_TYPES)),
                      ("receipt_types", lambda: payment_methods.reported(account_dir, payment_methods.RECEIPT_TYPES)),
                      ("cash_account", lambda: str(account_rules._first(account_dir, "ISINFO")["ACCNUM00"]).strip())):
        try:
            found[key] = read()
        except Exception as error:  # noqa: BLE001 — 表不在、打不开、没有这一栏
            log.warning("[catalog] %s 读不出，这份不带: %r", key, error)
    return found


def _within_size(lists: Dict[str, List[Dict[str, str]]]) -> Tuple[Dict[str, List[Dict[str, str]]], List[str]]:
    """三张主档合计不超过 :data:`CATALOG_MAX_BYTES` → (要报的, 没报全的那几张)。"""
    sizes = {name: [len(json.dumps(row, ensure_ascii=False).encode("utf-8", "replace")) + 2 for row in rows]
             for name, rows in lists.items()}
    totals = {name: sum(each) for name, each in sizes.items()}
    kept, cut = {name: len(rows) for name, rows in lists.items()}, []
    while sum(totals.values()) > CATALOG_MAX_BYTES:
        name = max(totals, key=totals.get)
        kept[name] -= 1
        totals[name] -= sizes[name][kept[name]]
        if name not in cut:
            cut.append(name)
    if cut:
        log.warning("[catalog] 主档太大,这次没报全: %s", {name: f"{kept[name]}/{len(lists[name])}" for name in cut})
    return {name: rows[:kept[name]] for name, rows in lists.items()}, [name for name in lists if name in cut]


def master_catalog_payload(account_dir) -> Dict[str, Any]:
    """Read only fields that can change a new-document master selection."""
    products, customers, _ = _catalog_masters(account_dir)
    lists, truncated = _within_size({"products": products, "customers": customers, "suppliers": _suppliers(account_dir)})
    return {**lists, "departments": _optional(probe_departments, account_dir), "truncated": truncated}


@S.entry("catalog_report")   # 只读入口（ADR-029）
def catalog_payload(account_dir) -> Dict[str, Any]:
    """{products, customers, suppliers, departments, warehouses, units, fingerprint, isacc_candidates, truncated}。商品 / 客户 / 供应商读不到抛
    :class:`MasterReadFailed`(不交这一份);其余逐块隔离,仓库、单位表读坏了不带这个键(云端当旧版:仓照写主仓,单位留着上一份),不报空表冒充「没有仓 / 没有单位」。"""
    products, customers, stock_n = _catalog_masters(account_dir)
    lines = moving = 0
    locations: set = set()
    stcrd_read = False
    try:
        lines, moving, locations = _scan_stcrd(account_dir)
        stcrd_read = True
    except Exception:
        log.exception("probe_stcrd_fingerprint failed: %s", account_dir)
    warehouses = None
    if stcrd_read:
        try:
            warehouses = probe_warehouses(account_dir, locations)
        except Exception:
            log.exception("probe_warehouses failed: %s", account_dir)
    units: List[Dict[str, str]] = []
    try:
        units = probe_units(account_dir)
    except Exception:
        log.exception("probe_units failed: %s", account_dir)
    usage = None
    try:
        usage = probe_department_usage(account_dir)
    except Exception:
        log.exception("probe_department_usage failed: %s", account_dir)
    candidates: List[Dict[str, Any]] = []
    try:
        ranked = probe_isacc_candidates(account_dir)
        # 合格的在前、不合格的也报（带 fit 标记，1.12.23）：服务端出卡、记住、自动定组只认合格的；写账建档用同一份判据
        # （`stock_template.assert_usable_group`，主会话 11-23）。以前只报合格的
        candidates = ranked[:_MAX_ISACC_CANDIDATES]
        # 两个数都记:可选 0 个时,日志要能分清「没配存货科目组」和「这块压根没跑」
        log.info(
            "[catalog] 存货科目组 %d 个 · 可选 %d 个", len(ranked), len(candidates)
        )
    except Exception:
        log.exception("probe_isacc_candidates failed: %s", account_dir)
    lists, truncated = _within_size({"products": products, "customers": customers, "suppliers": _suppliers(account_dir)})
    return {
        **lists,
        "departments": _optional(probe_departments, account_dir),
        **_pay_methods(account_dir),
        **({"warehouses": warehouses} if warehouses is not None else {}),
        # 单位表是空的 = 没读到（每本 Express 账都有单位）：不带这个键，云端留着上一份
        **({"units": units} if units else {}),
        # 读坏了不带这个键（云端当没读到、不预填），不报空的冒充「这份账套从不填部门」
        **({"department_usage": usage} if usage is not None else {}),
        "fingerprint": {
            "stock_master_count": stock_n,
            "stcrd_lines": lines,
            "stcrd_lines_moving_stock": moving,
        },
        "isacc_candidates": candidates,
        "truncated": truncated,
    }
