"""调拨：同一件货一个仓记着批次链、另一个没记（老账套常混着，D-262 / D-263）（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_transfer")
TABLES, READBACK = _BASE.TABLES, _BASE.READBACK


def plan(acct: Path):
    from companion import dbf_transfer, stock_chain, stock_location

    c = _V.load("_stock_common")
    if not _V.perpetual(acct):
        return None, "periodic stock book"
    if not stock_chain.applies(acct):
        return None, "stock is not costed by location in this book"
    if dbf_transfer.book_row(acct) is None:
        return None, "no RL book in ISRUN"
    when, places = c.doc_date(acct), set(stock_location.warehouses(acct))
    if when is None:
        return None, "no ISPRD"
    held = {}   # 照表上的批号空不空挑（不问产品自己怎么判：D-263 修好以后，产品不再有「没记链」这种仓）；没批号的仓要有结存才算，
                # 记着 B/F 的也算没批号（原生作废后就留着它），连写第二张时还挑得到
    for r in c.rows(acct, "STLOC"):
        qty, kept = c.dec(r.get("LOCBAL")), c.text(r.get("MLOTNUM")).lstrip("-") not in ("", "/F", "B/F")
        if c.text(r["LOCCOD"]) in places and (kept or qty):
            held.setdefault(c.text(r["STKCOD"]), []).append((c.text(r["LOCCOD"]), qty, kept, c.dec(r.get("LOCVAL"))))
    ready = {item["code"]: item for item in _V.costed(acct, 100000)}
    # 没记链的那个仓调出优先：D-262 就是这一种；没有才挑记链的调出、没记链的调入
    for giving in (False, True):
        for code, rows in sorted(held.items()):
            source = next((loc for loc, qty, kept, value in sorted(rows) if kept is giving and qty >= 1 and value > 0), "")
            target = next((loc for loc, qty, kept, _value in sorted(rows) if kept is not giving and qty > 0), "")   # 调入仓为负会另记差额，那是 refill 的事
            if code in ready and source and target:
                return {"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": when[1], "ref_no": "REG-RL-MIXED", "remark": "",
                        "loccod": source, "to_loccod": target, "items": [c.line(ready[code], "1", loccod=source)]}, None
    return None, "no stock item with a cost that keeps its lots in one location and not in another"


def places(book: Path, code: str) -> dict:
    c = _V.load("_stock_common")
    return {c.text(r["LOCCOD"]): (c.dec(r["LOCBAL"]), c.dec(r["LOCVAL"])) for r in c.rows(book, "STLOC") if c.text(r["STKCOD"]) == code}


def write(payload: dict, book: Path):
    """写完逐仓核：调出仓少的货值 = 调入仓多的 = 单价 × 数量，单价 = 调出仓写前货值 / 结存（原生在没批号的仓也这样算）。只看合计看不出来。"""
    item = payload["items"][0]
    before = places(book, item["code"])
    result = _BASE.write(payload, book)
    if not result.ok:
        return result
    after, qty = places(book, item["code"]), Decimal(item["qty"])
    source, target = payload["loccod"], payload["to_loccod"]
    out, into = before[source][1] - after[source][1], after[target][1] - before[target][1]
    c = _V.load("_stock_common")
    lots = {c.text(r["LOCCOD"]): c.text(r.get("MLOTNUM")) for r in c.rows(book, "STLOC") if c.text(r["STKCOD"]) == item["code"]}
    fair = before[source][1] / before[source][0] * qty
    plain = lots.get(source, "").startswith("B/F") or not lots.get(source)   # 调出仓没批号：整仓一个单价；有批号的可能按批取，只核两仓相等
    if out <= 0 or abs(out - into) > Decimal("0.011") or plain and abs(out - fair) > Decimal("0.011") * max(qty, 1):
        raise _V.Broken(f"mixed transfer: {source} {before[source]} -> {after[source]}, {target} {before[target]} -> {after[target]}, fair {fair:.2f}")
    return result
