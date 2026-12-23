# -*- coding: utf-8 -*-
"""商品主档的最近进价 / 最近售价：一张进货、销货写完明细后，照 Express 原生把价、单位、倍数、折扣、日期记进 STMAS（12-23）。

会计在 Express 里手工录下一张时，单价格自动带出的就是这几栏；以前直写从不记，带出来的是旧价或空着。原生写法（剔除外部导入的单，
界面录的进货 218 件、销货 51 件逐栏核过，``docs/work/2026-12-23-cc-direct-master-last.md``）：

- 只记库存品（STKTYP 0），单价 0 的行（赠品）不算；
- 价 = 明细那一行的 UNITPR（票面单位的价，现购现销含税），单位、倍数、折扣同那一行——折扣空着就清空，否则下次手工录会带出上一张的折扣；
- 主档上的日期比单据日晚（倒填的单）时，价和日期都不动；同一天的后录盖先录；
- 退货、库存单、调拨不动；作废不回退；
- **有意不同**（:data:`FOREIGN_UNITS`，用户 12-23 定「可以，不更新」）：按主档没有的单位记的行（2 打 × 120）不更新。原生会按打记，但下次手工
  开新行时单位格是「个」、单价却带出每打的 120，采购那边不提示，没留意就存，进价高 12 倍。
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

import dbf

from . import dbf_schema as S
from . import shared_write as W
from . import stock_units
from .logger import get_logger

log = get_logger(__name__)
FOREIGN_UNITS = False  # 主档没有的单位要不要也记进最近价：False 不记；改成 True 就和原生一样
STKTYP_STOCK = "0"  # 库存品；服务品（1–5 型）原生不记最近价

PRICE, UNIT, FACTOR, DISCOUNT, DAY = range(5)
# 明细动作 → 主档栏 → 记这一行的哪一样
_FIELDS = {
    S.STCRD_POSOPR_PURCHASE: {"LPURPR": PRICE, "LPURQU": UNIT, "LPURFAC": FACTOR, "LPDISC": DISCOUNT, "LPURDAT": DAY},
    S.STCRD_POSOPR: {"LSELLPR": PRICE, "LSELLQU": UNIT, "LSELLFAC": FACTOR, "LSDISC": DISCOUNT, "LSELDAT": DAY},
}


def _priced(rec: W.Recorder) -> Dict[Tuple[str, str], List[Tuple[float, str, float, str]]]:
    """本单待追加的明细里有价的行：(存货, 动作) → [(价, 单位, 倍数, 折扣)]（行序）。"""
    out: Dict[Tuple[str, str], List[Tuple[float, str, float, str]]] = {}
    for row in rec.pending("STCRD"):
        action = str(row.get("POSOPR") or "").strip()
        price = float(row.get("UNITPR") or 0)
        if action not in _FIELDS or not price:
            continue
        # 倍数照明细那一行抄：进销货写行时一定记了（``stock_units.stamp``），没有就记 0，不编成 1
        value = (price, str(row.get("TQUCOD") or ""), float(row.get("TFACTOR") or 0), str(row.get("DISC") or ""))
        out.setdefault((str(row.get("STKCOD") or "").strip(), action), []).append(value)
    return out


def _changes(read, names, day, value) -> Dict[str, object]:
    """这件品的主档要改成什么；``read(栏)`` 是当前值。倒填的单（主档日期更晚）回空。"""
    held = read(next(name for name, part in names.items() if part == DAY))
    if held and held > day:
        return {}
    return {name: (*value, day)[part] for name, part in names.items()}


def _kept(account_dir, code: str, value) -> bool:
    """这一行的价记不记：主档没有的单位（倍数不是 1）看 :data:`FOREIGN_UNITS`。"""
    if FOREIGN_UNITS or value[FACTOR] in (0, 1):
        return True
    return stock_units.is_own(stock_units._master(account_dir, code), str(value[UNIT]).strip())


def record(account_dir, day, rec: W.Recorder) -> None:
    """``rec`` 里本单的明细都记好以后调用一次。老账套没有这几栏、服务品、直接记科目的行都不写。

    和这件品的单价、批次栏记在同一条比对后改里：别人同时改了这件品本来就整单撤回稍后重写，不多出新的冲突。"""
    from . import stock_sale

    wanted: Dict[Tuple[str, str], Tuple[float, str, float, str]] = {}
    for key, rows in _priced(rec).items():
        rows = [value for value in rows if _kept(account_dir, key[0], value)]
        if not rows:
            continue
        if len(set(rows)) > 1:
            # 同一张单里同一件品几行价不同：原生记哪一行，手头的样本互相矛盾，等 12-24 真机实录；定下来之前不动主档
            log.info("最近价：%s 在本单有 %d 种价，不记", key[0], len(set(rows)))
            continue
        wanted[key] = rows[0]
    if not wanted:
        return
    table = S.Table(str(Path(account_dir) / "STMAS.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        present = {name.upper() for name in table.field_names}
        for (code, action), value in wanted.items():
            names = _FIELDS[action]
            if not present.issuperset(names):
                continue
            _record_one(account_dir, table, code, names, day, value, rec, stock_sale)
    finally:
        table.close()


def _record_one(account_dir, table, code: str, names, day, value, rec: W.Recorder, stock_sale) -> None:
    for row in stock_sale._by_code(account_dir, table, code):
        if dbf.is_deleted(row) or str(row["STKCOD"] or "").strip() != code:
            continue
        if str(row["STKTYP"] or "").strip() != STKTYP_STOCK:
            return
        number = dbf.recno(row) + 1
        changes = _changes(lambda name: rec.current("STMAS", number, name, row[name]), names, day, value)
        if changes:
            rec.swap("STMAS", number, {name: (row[name], new) for name, new in changes.items()})
        return
    for handle, pending in stock_sale._pending_rows(rec, "STMAS"):  # 随单新建的品：并进那条待追加的行
        if str(pending.get("STKCOD") or "").strip() == code:
            if str(pending.get("STKTYP") or "").strip() == STKTYP_STOCK:
                rec.update(handle, _changes(pending.get, names, day, value))
            return


__all__ = ["record"]
