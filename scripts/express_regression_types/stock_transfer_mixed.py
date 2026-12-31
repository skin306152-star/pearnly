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
    ready = {item["code"]: item for item in _V.costed(acct, 100000, only={code for code, rows in held.items() if len({kept for _loc, _qty, kept, _value in rows}) > 1})}
    counted, later = set(), set()   # 排在这张调拨后面的行。有盘点的不挑：盘完是实盘那么多，差数把前面插进来的变动吸收掉，两个仓就不是一减一加；
    for r in c.rows(acct, "STCRD"):   # 没有别的进出的先挑，逐仓核的数最干净
        if r.get("DOCDAT") and r["DOCDAT"] >= when[0]:
            later.add(c.text(r["STKCOD"]))
            if c.text(r.get("POSOPR")) in (":", ";"):
                counted.add(c.text(r["STKCOD"]))
    # 没记链的那个仓调出优先：D-262 就是这一种；没有才挑记链的调出、没记链的调入
    first_out = {code for code, method in stock_chain.methods(acct, set(held)).items() if method == stock_chain.FIFO}   # 平均成本的先挑：没批号的仓有单价可核
    for giving in (False, True):
        for code, rows in sorted(held.items(), key=lambda pair: (pair[0] in later, pair[0] in first_out, pair[0])):
            source = next((loc for loc, qty, kept, value in sorted(rows) if kept is giving and qty >= 1 and value > 0), "")
            target = next((loc for loc, qty, kept, _value in sorted(rows) if kept is not giving and qty > 0), "")   # 调入仓为负会另记差额，那是 refill 的事
            if code in ready and code not in counted and source and target:
                return {"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": when[1], "ref_no": "REG-RL-MIXED", "remark": "",
                        "loccod": source, "to_loccod": target, "items": [c.line(ready[code], "1", loccod=source)]}, None
    return None, "no stock item with a cost that keeps its lots in one location and not in another"


def nothing_to_take(book: Path, code: str, place: str, day) -> bool:
    """先进先出、这个仓的库存卡上一批有剩的进货都没有（年初带过来的结存没留下是哪一批）：没有批可取，按标准成本出，没设就是 0，仓里的货值不跟着数量走。
    12-31 云端让 Express 自己重算过 156 条，都是这样。"""
    from companion import stock_chain

    c = _V.load("_stock_common")
    return stock_chain.methods(book, {code})[code] == stock_chain.FIFO and not any(
        c.text(r["STKCOD"]) == code and c.text(r["LOCCOD"]) == place and c.dec(r["LOTBAL"]) > 0 and r.get("DOCDAT") and r["DOCDAT"] <= day for r in c.rows(book, "STCRD"))


def places(book: Path, code: str) -> dict:
    c = _V.load("_stock_common")
    return {c.text(r["LOCCOD"]): (c.dec(r["LOCBAL"]), c.dec(r["LOCVAL"])) for r in c.rows(book, "STLOC") if c.text(r["STKCOD"]) == code}


def gaps(book: Path, code: str) -> dict:
    """每个仓的货值，与「年初货值加当年各行货值」差多少。写单或作废以后要是 0，或者和之前差得一样多（账里原来就对不上的）：后面的行跟着重算，这个差也不变。"""
    from companion import fiscal_period

    c = _V.load("_stock_common")
    since = fiscal_period.load(book).periods[0].beg
    out = {c.text(r["LOCCOD"]): c.dec(r["LOCVAL"]) - c.dec(r["BEGVAL"]) for r in c.rows(book, "STLOC") if c.text(r["STKCOD"]) == code}
    for r in c.rows(book, "STCRD"):
        if c.text(r["STKCOD"]) == code and r.get("DOCDAT") and r["DOCDAT"] >= since:
            kind, place = c.text(r["POSOPR"]), c.text(r["LOCCOD"])
            less = c.dec(r["XTRNQTY"]) < 0 if kind in ("1", "8", ":", ";") else kind not in ("0", "2", "3")   # 调增、调减、盘点的数量自带正负
            out[place] = out.get(place, Decimal(0)) - abs(c.dec(r["XTRNVAL"])) * (-1 if less else 1) - c.dec(r.get("VALCHG"))   # VALCHG：卖超以后补回来时改掉的货值
    return out


def unsettled(before: dict, after: dict) -> dict:
    cent = Decimal("0.011")
    return {place: (before.get(place), gap) for place, gap in after.items() if abs(gap) > cent and abs(gap - before.get(place, Decimal(0))) > cent}


def after_it(book: Path, code: str, docnum: str) -> bool:
    """这张调拨后面还有没有这件货的进出：有的话那些行会跟着重算，仓货值的变化就不只是这张单的两行。"""
    c = _V.load("_stock_common")
    rows = [r for r in c.rows(book, "STCRD") if c.text(r["STKCOD"]) == code and r.get("DOCDAT")]
    day = max((r["DOCDAT"] for r in rows if c.text(r["DOCNUM"]) == docnum), default=None)
    return day is not None and any(r["DOCDAT"] >= day for r in rows if c.text(r["DOCNUM"]) != docnum)


def write(payload: dict, book: Path):
    """后面还有进出的，核数量一减一加、单据两行货值相等，每个仓的货值与它的行仍对得上（只看数量，D-262 那种「货值没动」会放过去）。没有的，写完逐仓核：调出仓少的货值 = 调入仓多的 = 单价 × 数量，单价 = 调出仓写前货值 / 结存（原生在没批号的仓也这样算）。只看合计看不出来。"""
    item = payload["items"][0]
    before, gap = places(book, item["code"]), gaps(book, item["code"])
    c = _V.load("_stock_common")
    bare = nothing_to_take(book, item["code"], payload["loccod"], c.doc_date(book)[0])
    result = _BASE.write(payload, book)
    if not result.ok:
        return result
    after, qty = places(book, item["code"]), Decimal(item["qty"])
    wrong = unsettled(gap, gaps(book, item["code"]))
    if wrong:
        raise _V.Broken(f"mixed transfer {result.docnum}: value of a location differs from its rows {wrong}")
    source, target = payload["loccod"], payload["to_loccod"]
    if bare:   # 没有批可取：单据两行都是标准成本 × 数量，没设就是 0
        standard = next(c.dec(r.get("STNPR")) for r in c.rows(book, "STMAS") if c.text(r["STKCOD"]) == item["code"])
        lines = [abs(c.dec(r["XTRNVAL"])) for r in c.rows(book, "STCRD") if c.text(r["DOCNUM"]) == result.docnum and c.text(r["STKCOD"]) == item["code"]]
        moved = before[source][0] - after[source][0], after[target][0] - before[target][0]
        if moved != (qty, qty) or len(lines) != 2 or any(abs(value - standard * qty) > Decimal("0.011") for value in lines):
            raise _V.Broken(f"mixed transfer with no lot to take: lines {lines}, standard cost {standard}, moved {moved}")
        return result
    out, into = before[source][1] - after[source][1], after[target][1] - before[target][1]
    lots = {c.text(r["LOCCOD"]): c.text(r.get("MLOTNUM")) for r in c.rows(book, "STLOC") if c.text(r["STKCOD"]) == item["code"]}
    fair = before[source][1] / before[source][0] * qty
    if after_it(book, item["code"], result.docnum):
        lines = [abs(c.dec(r["XTRNVAL"])) for r in c.rows(book, "STCRD") if c.text(r["DOCNUM"]) == result.docnum and c.text(r["STKCOD"]) == item["code"]]
        moved = before[source][0] - after[source][0], after[target][0] - before[target][0]
        if moved != (qty, qty) or len(lines) != 2 or lines[0] != lines[1] or lines[0] <= 0:
            raise _V.Broken(f"mixed transfer: {source} {before[source]} -> {after[source]}, {target} {before[target]} -> {after[target]}, lines {lines}")
        return result
    plain = lots.get(source, "").startswith("B/F") or not lots.get(source)   # 调出仓没批号：整仓一个单价；有批号的可能按批取，只核两仓相等
    if out <= 0 or abs(out - into) > Decimal("0.011") or plain and abs(out - fair) > Decimal("0.011") * max(qty, 1):
        raise _V.Broken(f"mixed transfer: {source} {before[source]} -> {after[source]}, {target} {before[target]} -> {after[target]}, fair {fair:.2f}")
    return result
