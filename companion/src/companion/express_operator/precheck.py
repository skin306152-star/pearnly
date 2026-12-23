# -*- coding: utf-8 -*-
"""动 Express 之前的最后一查（只读这本账套）：必然录不进去的在这里停下，不开单、不占号（:func:`before_open`）。
会计期、税口径、单位、仓这些「直写在电脑上才定」的在更前一步 ``masters.prepare`` 与直写用同一套函数定好。"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from ..logger import get_logger
from .book import Book
from .draft import DOC_TYPES, Draft, fit_lines

log = get_logger(__name__)

MASTERS = {"purchase": ("APMAS", "SUPCOD"), "sales": ("ARMAS", "CUSCOD")}


def _rows_with(book: Book, table: str, column: str, values) -> List[Dict]:
    """主档里这几个码的行：账套书本（``DbfBook``）按索引只读命中行（12-10，以前整表复制再全读）；别的实现照旧从全部行里挑。"""
    values = {str(v or "").strip() for v in values if str(v or "").strip()}
    if hasattr(book, "rows_with"):
        return book.rows_with(table, column, values)
    return [r for r in book.rows_since({}, [table]).get(table, []) if str(r.get(column) or "").strip() in values]


def places(account_dir) -> tuple:
    """这本账套单价、数量各留几位小数（ISINFO 的 DSIMLPRI / DSIMLQTY）；读不到回 None（不换、不判）。"""
    from .. import account_rules

    info = account_rules._first(account_dir, "ISINFO") or {}
    found = [str(info.get(key) or "").strip() for key in ("DSIMLPRI", "DSIMLQTY")]
    return tuple(int(value) for value in found) if all(value.isdigit() for value in found) else None


# 单号格留不住原样的票面号：离开那一格时 Express 把空位补成 0。实测只有一例：IV997 → IV0000997（12-23 真机）；「纯数字不满 7 位」这条线是照
# 账套副本推的（有流水号的销售簿都是 7 位，不是 CC 录的单里纯数字的没有更短的）。带字母、带斜杠的短号照原样打，没有真机证据，被改了会在占号前停下
_NOT_KEPT = re.compile(r".*\s.*|..[0-9]{0,6}", re.S)

PRECHECK = "precheck"  # 批次文件 ``issues`` 里这一条的种类；回执 ``meta.operator.missing`` 从它取


def before_open(draft: Draft, payload: Dict, account_dir, book=None) -> Optional[Dict]:
    """动 Express 之前的最后一查（只读这本账套，12-22）：一点进明细 Express 就占号，录到一半才发现对不上只能作废，真账套里多一张
    作废税票号。所以必然录不进去的在这里就停下，一张也不开：对方码、品码、仓码不在账套里，物料没有单位、税码与票面对不上，销售的库存不够（与直写同一个核法
    ``stock_guard``）。只查这几样；读不了的那一样不判（照录，Express 自己会拦）。

    没问题回 None；有问题回 ``{"kind", "reason", "detail", "missing": [{"kind", "code", "line"?, "name"?}]}``（只报第一类，说明只写码）。"""
    from .book import DbfBook

    book = book if book is not None else DbfBook(account_dir)
    spec = DOC_TYPES.get(draft.doc_type)
    if spec is None:
        return None
    items = [it for it in payload.get("items") or [] if isinstance(it, dict)]

    def named(index: int) -> str:
        return str(items[index - 1].get("name") or "").strip()[:140] if index <= len(items) else ""

    def there(table: str) -> bool:  # 表都不在（账套不全）就判不了，不当成码不在
        return not hasattr(book, "_path") or book._path(table) is not None

    def party() -> List[Dict]:
        table, column = MASTERS[spec["side"]]
        if not draft.party_code or not there(table):  # 没带对方码的不判：照原来录，Express 自己定
            return []
        found = _rows_with(book, table, column, [draft.party_code])
        block = payload.get("supplier" if spec["side"] == "purchase" else "customer") or {}
        return [] if found else [{"kind": "party", "code": draft.party_code, "name": str(block.get("name") or "").strip()[:140]}]

    def item() -> List[Dict]:
        if not there("STMAS"):
            return []
        codes = {line.item_code for line in draft.lines if line.item_code}
        have = {str(r.get("STKCOD") or "").strip() for r in _rows_with(book, "STMAS", "STKCOD", codes)}
        return [{"kind": "item", "code": line.item_code, "line": n, "name": named(n)}
                for n, line in enumerate(draft.lines, start=1) if line.item_code not in have]

    def warehouse() -> List[Dict]:
        have = book.warehouses() if any(line.loc for line in draft.lines) else {}
        return [{"kind": "warehouse", "code": line.loc, "line": n, "name": named(n)}
                for n, line in enumerate(draft.lines, start=1) if have and line.loc and line.loc not in have]

    def masters() -> Dict[str, Dict]:
        if not there("STMAS"):
            return {}
        codes = {line.item_code for line in draft.lines if line.item_code}
        return {str(r.get("STKCOD") or "").strip(): r for r in _rows_with(book, "STMAS", "STKCOD", codes)}

    def rows_where(bad: Callable[[Dict, object], bool]) -> List[Dict]:
        found = masters()
        return [{"kind": "item", "code": line.item_code, "line": n, "name": named(n)}
                for n, line in enumerate(draft.lines, start=1) if line.item_code in found and bad(found[line.item_code], line)]

    def unit() -> List[Dict]:
        """库存品一个单位都没有：录完数量 Express 弹单位查找框逼着选，录不下去。"""
        return rows_where(lambda row, _line: "QUCOD" in row and str(row.get("STKTYP") or "").strip() == "0" and not any(
            str(row.get(key) or "").strip() for key in ("QUCOD", "SQUCOD", "PQUCOD", "CQUCOD")))

    def tax() -> List[Dict]:
        """按商品记增值税的账套：明细的税由物料主档的税码带出（'0' 免税），与这一行对不上合计就对不上。整单不收税的不看。"""
        if draft.vat_mode == "0" or not per_item_vat():
            return []

        def wrong(row: Dict, line) -> bool:
            code = str(row.get("VATCOD") or "").strip()
            return code != "0" if line.exempt and code else code == "0" and not line.exempt  # 税码空的不判

        return rows_where(wrong)

    def party_tax() -> List[Dict]:
        """采购：供应商档上税率是 0、票面有税 → Express 按档上带 0%，税算不出来（12-22 真机 RR0000665）。进明细前把单头税率改成票面的
        （同直写照票面记 VATRAT；原生 RR0000668，供应商档不会被改）。客户档没有这一栏，不判。"""
        if spec["side"] != "purchase" or draft.totals()["vat"] == 0 or not there(MASTERS["purchase"][0]):
            return []
        rows = [r for r in _rows_with(book, *MASTERS["purchase"], [draft.party_code]) if not r.get("_del")]
        zero = [r for r in rows if str(r.get("VATRAT") if r.get("VATRAT") is not None else "").strip() and float(r["VATRAT"]) == 0]
        if zero:
            draft.tax_rate = f"{Decimal(str(draft.vat_rate)).normalize():f}"
            if Decimal(draft.tax_rate) == 0:  # 载荷没带税率：不知道该填几，开工前停
                draft.tax_rate = ""
                return [{"kind": "party_tax", "code": draft.party_code}]
        return []

    def own_number() -> str:
        """销售：票面号以这种单的单据簿前缀开头、放得进单号格 → 单号就用票面号（同直写 ``dbf_sales.printed_book``）。Express 把单号
        当票号写进销项税表（原生 20 万张单税表票号都等于单号），由它往下编的话税表上就不是票面那个号。只认前缀与单别同名的那本
        （代录开的就是它）；单号格留不住原样的（``_NOT_KEPT``：短号、带空格）、账套里已经用过的打不进去，照旧由 Express 编，票面号进参考号栏。"""
        from .. import dbf_sales

        matched = dbf_sales.printed_book(dbf_sales._sales_books(account_dir, draft.doc_type), draft.ref_no)
        if matched is None or matched["prefix"] != draft.doc_type or _NOT_KEPT.fullmatch(draft.ref_no) or not there("ARTRN"):
            return ""
        return "" if _rows_with(book, "ARTRN", "DOCNUM", [draft.ref_no]) else draft.ref_no

    def per_item_vat() -> bool:
        from .. import account_rules

        return account_rules.per_item_vat(account_dir)

    for reason, look in (("party_missing", party), ("item_missing", item), ("warehouse_missing", warehouse),
                         ("unit_missing", unit), ("item_tax_mismatch", tax), ("tax_setting_mismatch", party_tax)):
        try:
            missing = look()
        except Exception as error:  # noqa: BLE001 — 读不了不拦
            log.info("operator precheck %s unread · %s", reason, type(error).__name__)
            continue
        if missing:
            codes = dict.fromkeys(row["code"] or row.get("name") or "" for row in missing)
            return {"kind": PRECHECK, "reason": reason, "detail": ", ".join(code for code in codes if code)[:200],
                    "missing": missing[:20]}
    try:
        digits = places(account_dir)
        unfit = fit_lines(draft, *digits) if digits else []
    except Exception as error:  # noqa: BLE001
        log.info("operator precheck decimals unread · %s", type(error).__name__)
        unfit = []
    if unfit:
        rows = [draft.lines[n - 1] for n in unfit]
        return {"kind": PRECHECK, "reason": "qty_decimals", "missing": [],
                "detail": ", ".join(f"{line.item_code} · {line.qty}" for line in rows)[:200]}
    if spec["side"] == "sales":
        try:
            draft.docnum = own_number()
        except Exception as error:  # noqa: BLE001 — 读不了单据簿：照旧由 Express 编号
            log.info("operator precheck books unread · %s", type(error).__name__)
        try:
            from .. import stock_guard

            locations = [line.loc or None for line in draft.lines]
            short = stock_guard.shortages(account_dir, items, locations if any(locations) else None)
        except Exception as error:  # noqa: BLE001
            log.info("operator precheck stock unread · %s", type(error).__name__)
            short = []
        if short:
            return {"kind": PRECHECK, "reason": "negative_stock", "missing": [],
                    "detail": ", ".join(" · ".join(part for part in (
                        row.get("stkcod") or row.get("name"), "" if row["loccod"] == stock_guard.ALL_LOCATIONS else row["loccod"],
                        f"{row['need']} > {row['have']}") if part) for row in short)[:200]}
    return None
