# -*- coding: utf-8 -*-
"""开录前一次查完要人决定的事（评估 §10 准备第 4 步「预检」的电脑这一侧；识别存疑、记账口径在服务端准备时已列出）。

读这本账套（只读）查：
- 单种有没有配方（unsupported）；
- 对方码在不在主档（party_missing：第 3 期前预检里让人选「直写建档 / 选已有 / 跳过」，默认直写建档）；
- 每行品码在不在商品主档（item_missing）；
- 主档税务设置与票面不符（tax_setting_mismatch）：票面有税、对方主档税率是 0；
- 单据日期在不在账套期间里、那一期关账没有（period_outside / period_locked）；
- 疑似重复（duplicate_ref，只提示不拦：推送不查重不拦）：同对方、同对方单号的单已在账套里，或同一批里出现两次。
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Callable, Dict, Iterable, List, Optional

from ..logger import get_logger
from .book import Book
from .draft import DOC_TYPES, Draft, fit_lines
from .recipe import Recipe

log = get_logger(__name__)

MASTERS = {"purchase": ("APMAS", "SUPCOD"), "sales": ("ARMAS", "CUSCOD")}


def _rate(value) -> Optional[Decimal]:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None


def _rows_with(book: Book, table: str, column: str, values) -> List[Dict]:
    """主档里这几个码的行：账套书本（``DbfBook``）按索引只读命中行（12-10，以前整表复制再全读）；别的实现照旧从全部行里挑。"""
    values = {str(v or "").strip() for v in values if str(v or "").strip()}
    if hasattr(book, "rows_with"):
        return book.rows_with(table, column, values)
    return [r for r in book.rows_since({}, [table]).get(table, []) if str(r.get(column) or "").strip() in values]


def _ref_keys(book: Book, table: str, party: str, ref: str) -> set:
    if hasattr(book, "ref_keys"):
        return book.ref_keys(table, party, ref)
    return {(str(r.get(party) or "").strip(), str(r.get(ref) or "").strip())
            for r in book.rows_since({}, [table]).get(table, []) if not r.get("_del") and str(r.get(ref) or "").strip()}


def check(drafts: Iterable[Draft], book: Book, recipe: Recipe, *,
          period: Callable[[object], Optional[str]] = lambda _day: None) -> Dict[str, List[Dict]]:
    """回 ``{doc_id: [{"reason", ...}]}``（只列有问题的单）。``period(day)`` 回 None / period_outside / period_locked。"""
    drafts = list(drafts)
    wanted = {DOC_TYPES[d.doc_type]["side"] for d in drafts if d.doc_type in DOC_TYPES}
    masters: Dict[str, Dict[str, Dict]] = {}
    for side in wanted:
        table, column = MASTERS[side]
        codes = {d.party_code for d in drafts if d.doc_type in DOC_TYPES and DOC_TYPES[d.doc_type]["side"] == side}
        rows = _rows_with(book, table, column, codes)
        masters[side] = {str(r.get(column) or "").strip(): r for r in rows if not r.get("_del")}
    item_codes = {line.item_code for d in drafts for line in d.lines if line.item_code}
    items = {str(r.get("STKCOD") or "").strip() for r in _rows_with(book, "STMAS", "STKCOD", item_codes)} if drafts else set()
    existing = set()
    for name in ("APTRN", "ARTRN") if drafts else ():
        party, ref = ("SUPCOD", "REFNUM") if name == "APTRN" else ("CUSCOD", "YOUREF")
        existing |= {(name, p, r) for p, r in _ref_keys(book, name, party, ref)}
    seen_in_batch = set()
    out: Dict[str, List[Dict]] = {}
    for d in drafts:
        issues: List[Dict] = []
        if not recipe.supported(d.doc_type):
            issues.append({"reason": "unsupported", "doc_type": d.doc_type, "phase": recipe.phase(d.doc_type)})
            out[d.doc_id] = issues
            continue
        spec = DOC_TYPES[d.doc_type]
        master = masters.get(spec["side"], {}).get(d.party_code)
        if not d.party_code or master is None:
            issues.append({"reason": "party_missing", "code": d.party_code})
        elif d.totals()["vat"] != 0 and "VATRAT" in master and _rate(master.get("VATRAT")) == 0:
            issues.append({"reason": "tax_setting_mismatch", "code": d.party_code})
        for index, line in enumerate(d.lines, start=1):
            if not line.item_code or line.item_code not in items:
                issues.append({"reason": "item_missing", "line": index, "code": line.item_code})
        problem = period(d.day)
        if problem:
            issues.append({"reason": problem, "date": d.date})
        if d.ref_no:
            key = (spec["head"], d.party_code, d.ref_no)
            if key in existing or key in seen_in_batch:
                issues.append({"reason": "duplicate_ref", "ref": d.ref_no})
            seen_in_batch.add(key)
        if issues:
            out[d.doc_id] = issues
    return out


def places(account_dir) -> tuple:
    """这本账套单价、数量各留几位小数（ISINFO 的 DSIMLPRI / DSIMLQTY）；读不到回 None（不换、不判）。"""
    from .. import account_rules

    info = account_rules._first(account_dir, "ISINFO") or {}
    found = [str(info.get(key) or "").strip() for key in ("DSIMLPRI", "DSIMLQTY")]
    return tuple(int(value) for value in found) if all(value.isdigit() for value in found) else None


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

    def per_item_vat() -> bool:
        from .. import account_rules

        return account_rules.per_item_vat(account_dir)

    for reason, look in (("party_missing", party), ("item_missing", item), ("warehouse_missing", warehouse),
                         ("unit_missing", unit), ("item_tax_mismatch", tax)):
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


def account_period(account_dir) -> Callable[[object], Optional[str]]:
    """真账套的期间判断（``fiscal_period``，与直写同一份 ISPRD 读法）。"""
    from .. import fiscal_period

    calendar = fiscal_period.load(account_dir)

    def judge(day) -> Optional[str]:
        if calendar is None:
            return None  # 读不到期间表：判不出，不拦（录的时候 Express 自己会弹 70）
        if calendar.locate(day) is None:
            return "period_outside"
        return "period_locked" if fiscal_period.locked(account_dir, day) else None

    return judge
