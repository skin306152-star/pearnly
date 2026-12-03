"""库存单 / 调拨 / 作废插件共用（照写全路径 W4，12-04）：在真账副本里挑存货、仓、单据簿和日期拼载荷；挑真账里现成的单作废。

只读副本（``plan`` 在主进程里跑，``sys.path`` 已有新源码）。挑不到就回 (None, 原因)，回归记 skip。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path


def rows(acct: Path, name: str):
    import dbf
    from companion import dbf_schema as S

    path = acct / f"{name}.DBF"
    if not path.is_file():
        return []
    table = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        names = list(table.field_names)
        return [{n.upper(): r[n] for n in names} for r in S.live_rows(table)]
    finally:
        table.close()


def text(value) -> str:
    return str(value or "").strip()


def dec(value) -> Decimal:
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(str(value or 0))


def doc_date(acct: Path):
    """会计期间里的一天（同收款回归：第一期开始后 14 天）→ (公历, 佛历 YYMMDD)；没有 ISPRD 回 None。"""
    from companion import fiscal_period

    calendar = fiscal_period.load(acct)
    if not calendar:
        return None
    first = calendar.periods[0]
    day = first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days - 1))
    return day, f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def stock_items(acct: Path, need: Decimal = Decimal(0), loccod: str = ""):
    """库存品（STKTYP 0）里总结存 ≥ ``need`` 的（给了仓且有 STLOC：这个仓的结存也 ≥ ``need``），按码排序。"""
    places = {}
    for r in rows(acct, "STLOC"):
        places[(text(r.get("STKCOD")), text(r.get("LOCCOD")))] = dec(r.get("LOCBAL"))
    out = []
    for r in rows(acct, "STMAS"):
        code = text(r.get("STKCOD"))
        if not code or text(r.get("STKTYP")) not in ("", "0") or dec(r.get("TOTBAL")) < need:
            continue
        if loccod and places and places.get((code, loccod), Decimal(0)) < need:
            continue
        out.append({"code": code, "name": text(r.get("STKDES")), "unit": text(r.get("QUCOD"))})
    return sorted(out, key=lambda item: item["code"])


def entry(acct: Path, doctype: str, lines):
    """库存单载荷（ERP ``express/stock_entry`` 的形状，载荷 15）。"""
    from companion import account_rules, dbf_stock

    when = doc_date(acct)
    if when is None:
        return None, "no ISPRD"
    if doctype != "TK":
        book = dbf_stock.book_row(acct, doctype)
        if book is None:
            return None, f"no single {doctype} book in ISRUN"
        if not account_rules.postable_account(acct, book["account"]):
            return None, f"{doctype} book account {book['account']!r} not postable"
    return {"payload_version": 15, "direction": "stock", "doctype": doctype, "docdate_be": when[1],
            "ref_no": f"REG-{doctype}-0001", "remark": "", "items": lines}, None


def write_entry(payload: dict, book: Path):
    from companion import dbf_stock

    return dbf_stock.write_stock_entry(payload, book, selected_dir=str(book))


# ── 作废：挑真账里现成的单 ─────────────────────────────────────────────────────────────────────


def void_plan(acct: Path, transfer: bool):
    """真账里最后一张未作废、能作废的库存单（OU / JU / TK）或调拨 RL（最新那张多半是链尾，回链走原样回写前的路）。"""
    from companion import dbf_schema as S
    from companion import dbf_void

    kinds = {S.STCRD_POSOPR_TRANSFER_OUT: "RL"} if transfer else \
        {S.STCRD_POSOPR_ISSUE: "OU", S.STCRD_POSOPR_ADJUST: "JU", S.STCRD_POSOPR_COUNT: "TK"}
    heads = [r for r in rows(acct, "STTRN") if text(r.get("POSOPR")) in kinds and text(r.get("DOCSTAT")) != dbf_void.VOIDED
             and text(r.get("DOCNUM")) and r.get("DOCDAT")]
    if not heads:
        return None, "no live stock document of that kind"
    lines = {}
    for r in rows(acct, "STCRD"):
        lines.setdefault(text(r.get("DOCNUM")), []).append(r)
    heads.sort(key=lambda r: (r["DOCDAT"], text(r.get("DOCNUM"))), reverse=True)
    for head in heads[:20]:
        docnum = text(head["DOCNUM"])
        found = sorted(lines.get(docnum, []), key=lambda r: int(text(r.get("SEQNUM")) or 0) if text(r.get("SEQNUM")).isdigit() else 0)
        if not found:
            continue
        doctype = kinds[text(head["POSOPR"])]
        if transfer:
            items = [{"code": text(r["STKCOD"]), "loccod": text(r["LOCCOD"]), "qty": format(dec(r["TRNQTY"]), "f")}
                     for r in found if text(r.get("POSOPR")) == S.STCRD_POSOPR_TRANSFER_OUT]
        else:
            items = [{"code": text(r["STKCOD"]), "loccod": text(r["LOCCOD"]), "qty": format(dec(r["TRNQTY"]), "f")} for r in found]
        payload = {"payload_version": 8, "direction": "stock", "action": "void", "doctype": doctype, "docnum": docnum,
                   "items": items}
        kind = "RL" if transfer else dbf_void.KINDS[doctype]
        if dbf_void._validate(payload) or dbf_void._shortages(acct, dbf_void._lines(acct, docnum), kind):
            continue
        return payload, None
    return None, "no voidable stock document (lines, quantities or stock rules)"


def write_void(payload: dict, book: Path):
    from companion import dbf_void

    return dbf_void.void_stock_entry(payload, book, selected_dir=str(book))
