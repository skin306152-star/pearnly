# -*- coding: utf-8 -*-
"""写入时按这套账自己的数据定的值（只读账套，不写）：主仓、单据簿、对方档的科目与付款期、最常用的类型码、单位码。

为什么（2026-10-08 用测试机 62 套真实账套核对）：以前这些都写死或用账套默认值，换一家公司就会写出账套里
不存在的码（仓库 01、类型 00、单位 ชิ），或与 Express 自己的记法不一致（应收 / 应付不用对方档上的科目，
控制科目与明细账对不上；到期日恒等于单据日期）。规则：能从这套账自己的设置读到的就照它写，读不到才用调用方给的值。

读档失败一律回调用方给的值（写入照常，不比以前差）；不猜、不造码。
"""
from __future__ import annotations

import datetime as _dt
from collections import Counter
from pathlib import Path
from typing import Dict, Optional, Tuple

import dbf

from . import dbf_schema as S
from . import unit_code


def _open(account_dir, name: str):
    for cand in (f"{name}.DBF", f"{name.lower()}.dbf"):
        path = Path(account_dir) / cand
        if path.is_file():
            t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
            t.open(dbf.READ_ONLY)
            return t
    return None


def _gv(rec, field: str, default=""):
    try:
        value = getattr(rec, field)
    except Exception:  # noqa: BLE001 — 字段不存在 / 坏值：按没有
        return default
    if isinstance(value, str):
        return value.strip()
    return default if value is None else value


def has_field(table, field: str) -> bool:
    """这张（打开着的）表有没有这一栏；老账套缺的栏写的时候丢掉，读回也就不核。"""
    return field.upper() in {name.upper() for name in table.field_names}


def _first(account_dir, name: str):
    """配置表的第一行；写单入口一次调用内只读一次（逐行写的单每行都来问主仓）。"""
    found = S.reuse_file_value(Path(account_dir) / f"{name}.DBF", "first row", lambda: _read_first(account_dir, name))
    return None if found is None else dict(found)


def _read_first(account_dir, name: str):
    t = _open(account_dir, name)
    if t is None:
        return None
    try:
        for r in S.live_rows(t):
            return {f: _gv(r, f) for f in t.field_names}
    finally:
        t.close()
    return None


# ── 账套设置 ────────────────────────────────────────────────────────────────


def main_location(account_dir, fallback: str = S.STCRD_DEFAULT_LOCCOD) -> str:
    """主仓 ISINFO.MAINLOC（62 套全有；有一套是 1001，没有 01 仓）。"""
    return detail_settings(account_dir, fallback)[0]


def per_item_vat(account_dir) -> bool:
    """这本账套开没开「按商品记增值税」（ISINFO.VAT_INITEM = Y，Express 一般设置第 8 项）：开了的账套，单据行的税码由商品主档带出。
    读不出当没开。"""
    return detail_settings(account_dir)[1]


def detail_settings(account_dir, fallback: str = S.STCRD_DEFAULT_LOCCOD):
    """写明细要的两项账套设置，读一次 ISINFO：``(主仓, 开没开按商品记增值税)``（见 :func:`main_location`、:func:`per_item_vat`）。"""
    try:
        info = _first(account_dir, "ISINFO") or {}
    except Exception:  # noqa: BLE001 — 读不出：主仓用兜底、当没开
        return fallback, False
    return (str(info.get("MAINLOC") or "").strip() or fallback,
            str(info.get("VAT_INITEM") or "").strip().upper() == "Y")


def default_account(account_dir, slot: str) -> str:
    """账套默认科目（ISINFO.ACCNUMxx，Express 自动过账用的那排：00 现金、02 应收、07 应付、18 购货…）。"""
    try:
        info = _first(account_dir, "ISINFO") or {}
    except Exception:  # noqa: BLE001
        return ""
    return str(info.get(slot) or "").strip()


def periodic_inventory(account_dir) -> bool:
    """期末盘存制(ISINFO.ISPERPETUA = 'N';62 套里 7 套):采购记「购货」科目,存货等期末盘点再调。"""
    try:
        info = _first(account_dir, "ISINFO") or {}
    except Exception:  # noqa: BLE001
        return False
    return str(info.get("ISPERPETUA") or "").strip().upper() == "N"


# 载荷带 ``depcod_none``（服务端：这一批选了「不记部门」，Cowork 12-15、载荷 24）时 worker 交给写入的部门码：明确不记，
# 不取单据簿默认、不取本机配置默认（:func:`department`）。只在 worker 与这里之间传，不会写进账套
NO_DEPARTMENT = "__none__"


def department(depcod: str, book_depcod: str) -> str:
    """这张单的部门：载荷 / 本机配置给的 > 单据簿默认（ISRUN.DEPCOD）；:data:`NO_DEPARTMENT` = 明确不记（空）。"""
    if depcod == NO_DEPARTMENT:
        return ""
    return depcod or book_depcod or ""


def book(account_dir, prefix: str) -> Dict[str, str]:
    """单据簿（ISRUN 里 PREFIX = 单别的那一行）：{JNLTYP, DEPCOD}；找不到是空字典。
    6 套的现购簿挂在 01 号日记账（不是 04），部分簿自带默认部门。"""
    try:
        t = _open(account_dir, "ISRUN")
    except Exception:  # noqa: BLE001
        return {}
    if t is None:
        return {}
    try:
        for r in S.live_rows(t):
            if str(_gv(r, "PREFIX")) == prefix:
                return {"JNLTYP": str(_gv(r, "JNLTYP")), "DEPCOD": str(_gv(r, "DEPCOD"))}
    finally:
        t.close()
    return {}


def chart_account(account_dir, acc: str) -> Optional[bool]:
    """科目在不在这套账的科目表里（不论能不能记账）：在 True、不在 False、读不到科目表或科目表是空的 None（调用方照旧，不拿它拦单）。"""
    acc = str(acc or "").strip()
    if not acc:
        return False
    try:
        t = _open(account_dir, "GLACC")
    except Exception:  # noqa: BLE001
        return None
    if t is None:
        return None
    try:
        codes = {str(_gv(r, "ACCNUM")) for r in S.live_rows(t)}
    finally:
        t.close()
    return (acc in codes) if codes else None


def groups_using(account_dir, slot: str, acc: str) -> list:
    """科目组表（ISACC）里 ``slot`` 栏记着 ``acc`` 的科目组码（报错时写明是哪个组用）；读不到回空。"""
    try:
        t = _open(account_dir, "ISACC")
    except Exception:  # noqa: BLE001
        return []
    if t is None:
        return []
    try:
        return sorted({str(_gv(r, "ACCCOD")) for r in S.live_rows(t) if str(_gv(r, slot)) == str(acc or "").strip()})
    finally:
        t.close()


def unreadable(account_dir, *names: str) -> str:
    """这几张表里第一张在、却打不开的（Express 独占着、网络断了）；都打得开或不在回空串。拿「不能记账」拦单之前先问它：读不出不等于不能记账。"""
    for name in names:
        try:
            table = _open(account_dir, name)
        except Exception:  # noqa: BLE001
            return name
        if table is not None:
            table.close()
    return ""


def postable_account(account_dir, acc: str) -> bool:
    """科目在这套账的科目表里、可记账（ACCTYP='0'）。"""
    acc = str(acc or "").strip()
    if not acc:
        return False
    try:
        t = _open(account_dir, "GLACC")
    except Exception:  # noqa: BLE001
        return False
    if t is None:
        return False
    try:
        for r in S.live_rows(t):
            if str(_gv(r, "ACCNUM")) == acc:
                return str(_gv(r, "ACCTYP")) == "0"
    finally:
        t.close()
    return False


def account_group(account_dir, acc: str) -> str:
    """科目在科目表里的类别 GLACC.GROUP(1 资产、2 负债、3 权益、4 收入、5 费用);不在表里 / 读不到回空。"""
    acc = str(acc or "").strip()
    if not acc:
        return ""
    try:
        t = _open(account_dir, "GLACC")
    except Exception:  # noqa: BLE001
        return ""
    if t is None:
        return ""
    try:
        for r in S.live_rows(t):
            if str(_gv(r, "ACCNUM")) == acc:
                return str(_gv(r, "GROUP"))
    finally:
        t.close()
    return ""


def item_group_accounts(account_dir, codes, slot: str) -> Dict[str, str]:
    """物料码 → 它科目组（``STMAS.ACCCOD → ISACC``）的 ``slot`` 科目（ACCNUM01 存货 / 02 购货·成本 / 03 收入）。
    没有这件物料、科目组没配这一栏的码不在结果里；读档失败回空字典（调用方照载荷）。"""
    from . import shared_write as W

    wanted = {str(code or "").strip() for code in codes} - {""}
    if not wanted:
        return {}
    try:
        items = _open(account_dir, "STMAS")
        if items is None:
            return {}
        try:
            groups = {str(_gv(r, "STKCOD")): str(_gv(r, "ACCCOD")) for r in S.live_rows(items) if str(_gv(r, "STKCOD")) in wanted}
            # 记录式写入期间本单随单新建的物料还在记录器里（旧写法已落盘读得到）：一并看，否则新品的收入不按科目组改记
            #（A层接手7 b62 回归：sales_new 新品 ST01 组 4100-02 记成了载荷的 4100-01）
            for r in W.pending("STMAS", items):
                code = str(_gv(r, "STKCOD"))
                if code in wanted:
                    groups.setdefault(code, str(_gv(r, "ACCCOD")))
        finally:
            items.close()
        table = _open(account_dir, "ISACC")
        if table is None:
            return {}
        try:
            accounts = {str(_gv(r, "ACCCOD")): str(_gv(r, slot)) for r in S.live_rows(table)}
            for r in W.pending("ISACC", table):
                accounts.setdefault(str(_gv(r, "ACCCOD")), str(_gv(r, slot)))
        finally:
            table.close()
    except Exception:  # noqa: BLE001 — 读不到：照载荷
        return {}
    return {code: accounts[group] for code, group in groups.items() if accounts.get(group)}


# ── 对方档 ──────────────────────────────────────────────────────────────────

_PARTY = {"APMAS": "SUPCOD", "ARMAS": "CUSCOD"}


def _party_rows(account_dir, t, table: str, code: str):
    """对方档里这个码的未删行（行号升序）：按 Express 的 SUPCOD / CUSCOD 索引只读这几行（``cdx_lookup``，12-04 第二轮读表提速）；
    用不了索引照旧整表读。调用方照旧按码比对取第一行，两种读法结果相同。"""
    from . import cdx_lookup

    hits = cdx_lookup.find(account_dir, table, _PARTY[table], code)
    return S.live_rows(t) if hits is None else cdx_lookup.records(t, hits)


def _pending_party(opened, table: str, code: str):
    """记录式写入期间（``shared_write.recording``）本单随单新建、还在待追加的对方档行（只读，按属性读，同盘上的行）；没有回 None。
    旧写法新档已落盘、下面这几个读法读得到它，记录式写入要从记录器里看。``opened``：已打开的这张表（核对同一账套、补栏型默认值）。"""
    from . import shared_write as W

    return next((row for row in W.pending(table, opened) if str(row[_PARTY[table]] or "").strip() == code), None)


def _terms_of(r) -> Tuple[str, int]:
    try:
        days = int(float(_gv(r, "PAYTRM", 0) or 0))
    except (TypeError, ValueError):
        days = 0
    return str(_gv(r, "ACCNUM")), max(days, 0)


def party_terms(account_dir, table: str, code: str) -> Tuple[str, int]:
    """对方档（APMAS / ARMAS）上的 (科目 ACCNUM, 付款期天数 PAYTRM)；查不到是 ('', 0)。记录期间也看本单待追加的新档。"""
    code = str(code or "").strip()
    if not code:
        return "", 0
    try:
        t = _open(account_dir, table)
    except Exception:  # noqa: BLE001
        return "", 0
    if t is None:
        return "", 0
    try:
        for r in _party_rows(account_dir, t, table, code):
            if str(_gv(r, _PARTY[table])) == code:
                return _terms_of(r)
        pending = _pending_party(t, table, code)
        return _terms_of(pending) if pending is not None else ("", 0)
    finally:
        t.close()


def control_account(account_dir, table: str, code: str, fallback: str) -> str:
    """应收 / 应付行记哪个科目：对方档上挂的（Express 自己过账也用它），不在科目表里或没挂才用调用方给的。
    62 套里 44% 的客户、16% 的供应商挂的不是账套默认的应收 / 应付科目。记录期间也看本单待追加的新档。"""
    acc, _days = party_terms(account_dir, table, code)
    return acc if acc and acc != fallback and postable_account(account_dir, acc) else fallback


def party_salesman(account_dir, code: str) -> str:
    """客户档上的销售员（``ARMAS.SLMCOD``）；没有这一栏、没填、查不到客户都是空。

    销售单的销售员照 Express 自己的做法取客户档上的（覆盖表 G-A15，11-12：原生赊销单 90%、现销单 93.5% 带销售员、客户档 59% 带，
    S 盘副本 1033 套只读统计；以前直写完全不写）。不问、不显示、不加载荷键。"""
    return _customer_value(account_dir, code, "SLMCOD")


def party_area(account_dir, code: str) -> str:
    """客户档上的地区（``ARMAS.AREACOD``）；没有这一栏、没填、查不到客户都是空。界面录的现销、赊销、退货单头都带地区，客户档上有的
    几乎没有空着的（约 2.2 万张里 5 张，12-23）；现金客户也一样。"""
    return _customer_value(account_dir, code, "AREACOD")


def _customer_value(account_dir, code: str, field: str) -> str:
    code = str(code or "").strip()
    if not code:
        return ""
    try:
        t = _open(account_dir, "ARMAS")
    except Exception:  # noqa: BLE001
        return ""
    if t is None:
        return ""
    try:
        if field not in {name.upper() for name in t.field_names}:
            return ""
        for r in _party_rows(account_dir, t, "ARMAS", code):
            if str(_gv(r, _PARTY["ARMAS"])) == code:
                return str(_gv(r, field))
        pending = _pending_party(t, "ARMAS", code)  # 本单随单新建的客户（记录期间）
        return str(_gv(pending, field)) if pending is not None else ""
    finally:
        t.close()


def due_date(docdat: _dt.date, days: int) -> _dt.date:
    return docdat + _dt.timedelta(days=int(days or 0)) if docdat else docdat


def common_type(account_dir, table: str, field: str, fallback: str = "00") -> str:
    """新建对方档的类型码：这套账现有档里最常用的那个（62 套里「00」有 2 套没有、4 套是别的意思）。"""
    try:
        t = _open(account_dir, table)
    except Exception:  # noqa: BLE001
        return fallback
    if t is None:
        return fallback
    try:
        counts = Counter(str(_gv(r, field)) for r in S.live_rows(t) if str(_gv(r, field)))
    finally:
        t.close()
    return counts.most_common(1)[0][0] if counts else fallback


# ── 明细行 ──────────────────────────────────────────────────────────────────


def localize_stcrd(account_dir, row: dict, unit: str, location: Optional[str] = None, *, keep_text: bool = False) -> dict:
    """存货卡片行：单位码查这套账自己的单位表（解析不出留空），仓库用主仓。记录期间主档读得到本单待追加的新品（``stock_units._master``）。

    物料码定下之后，行上的品名与单位以主档为准（用户 12-18「是票面文字就照主档改」，评估 docs/work/2026-12-18-item-master-text-评估.md）：
    品名 ``STKDES`` 只对库存品（STKTYP 0）取这件物料主档当下的品名（本单刚建、还没落盘的取新建时那份）——158 本会计答案原表里库存品
    行 97.7%–97.8% 是主档名（不同的多是主档后来改了名、标了「ไม่ใช้」）；非库存品照旧写票面：会计把一件通用物料当科目篮子用时每行写的是
    具体东西（采购 3 型只有 54.5%、销售 4 型 51.7% 是主档名，12-19 甲骨文回放 ``~/pearnly-devtools/1219/gaps711-统计与回放-1219.md``）。单位不跟着改：库存行已按主档换算（``stock_units.resolve``）；非库存行原生可以用
    主档以外的单位（69SINCER 会计录的采购服务行 45% 是这样），照旧按行上单位查单位表，行上没单位才补主档库存单位。主档里没有这个码
    （只写科目码的直接科目行）照旧写票面。``keep_text``：这一行的品名栏写的是单头说明（调拨 RL 有说明时，原生如此），不换。"""
    from . import stock_units

    row["TQUCOD"] = unit_code.resolve(account_dir, unit) if unit else ""
    code = str(row.get("STKCOD") or "").strip()
    master = stock_units._master(account_dir, code) if code else None
    if master is not None:
        stock_unit = str(master.get("QUCOD") or "").strip()
        if stock_unit and not row["TQUCOD"]:
            # 行上没单位（ERP 收银小票、非库存的服务）：用这件品主档的库存单位、倍数 1。单位空着 Express 录退货时要人手补选、
            # 倍数默认 0，不改成 1 就报 13（验收 10-26 B3b 实录点 ①）
            row["TQUCOD"] = stock_unit
            if not row.get("TFACTOR"):
                row["TFACTOR"] = 1.0
        name = str(master.get("STKDES") or "").strip()
        if name and not keep_text and "STKDES" in row and str(master.get("STKTYP") or "").strip() == "0":
            row["STKDES"] = name
    row["LOCCOD"] = location if location is not None else main_location(account_dir)
    return row
