"""收银退货日汇总 SR（照写全路径通用回归插件，W3）：在副本里挑一张现成的现销 HS（RECTYP 1、没作废），挂它的一行库存明细退 1 个库存单位。

挑法：原单客户在 ARMAS；那一行是库存品（STMAS STKTYP 0）、有税前额与数量（成本为 0 也行）、扣掉以前退货单（RDOCNUM 指向它）已退的还剩 ≥ 1；
有现金（ISINFO.ACCNUM00）与一个可记账的 4 字头科目（记退货）；原单含销项税时还要有名称带 ภาษีขาย 的可记账科目。
退款金额 = 这一行每个库存单位的税前额（NETVAL / XTRNQTY），税按原单税率算（这一行免税时不算税）。写在原单同一天（同一会计期）。
没有合适原单的账套跳过并记原因。新旧两写都从同一份副本开始，结果逐字节比（见 ``express-shared-write-regression.py``）。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

TABLES = ("ISRUN", "ARTRN", "STCRD", "STMAS", "STLOC", "ISVAT", "GLJNL", "GLJNLIT", "ARBAL", "ARMAS", "GLBAL", "ARTRNRM")
READBACK = ("dbf_refund", "_verify")
_CENT = Decimal("0.01")


def _rows(acct: Path, table: str, fields):
    import dbf
    from companion import dbf_schema as S

    path = Path(acct) / f"{table}.DBF"
    if not path.is_file():
        return []
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        names = {name.upper() for name in t.field_names}
        return [{f: (r[f] if f in names else None) for f in fields} for r in S.live_rows(t)]
    finally:
        t.close()


def _text(value) -> str:
    return str(value or "").strip()


def _dec(value) -> Decimal:
    return Decimal(repr(float(value or 0)))


def _be(day) -> str:
    return f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def _accounts(acct: Path):
    from companion import account_rules

    cash = account_rules.default_account(acct, "ACCNUM00")
    chart = [r for r in _rows(acct, "GLACC", ("ACCNUM", "ACCNAM", "ACCTYP")) if _text(r["ACCTYP"]) == "0"]
    refund = next((_text(r["ACCNUM"]) for r in chart if _text(r["ACCNUM"]).startswith("4")
                   and account_rules.postable_account(acct, _text(r["ACCNUM"]))), "")
    vat = next((_text(r["ACCNUM"]) for r in chart if "ภาษีขาย" in _text(r["ACCNAM"])
                and account_rules.postable_account(acct, _text(r["ACCNUM"]))), "")
    return (cash if cash and account_rules.postable_account(acct, cash) else ""), refund, vat


def _unit_name(acct: Path, code: str) -> str:
    master = next((r for r in _rows(acct, "STMAS", ("STKCOD", "QUCOD")) if _text(r["STKCOD"]) == code), None)
    units = {_text(r["TYPCOD"]): _text(r["TYPDES"]) for r in _rows(acct, "ISTAB", ("TABTYP", "TYPCOD", "TYPDES"))
             if _text(r["TABTYP"]) == "20"}
    return units.get(_text(master["QUCOD"]), "") if master else ""


def plan(acct: Path):
    from companion import account_rules, dbf_refund as R

    for prefix in ("HS", "SR"):
        if not account_rules.book(acct, prefix):
            return None, f"no ISRUN book {prefix}"
    cash, refund_acc, vat_acc = _accounts(acct)
    if not cash or not refund_acc:
        return None, f"no postable cash ({cash or '-'}) or 4xxx account"
    customers = {_text(r["CUSCOD"]) for r in _rows(acct, "ARMAS", ("CUSCOD",))}
    stock = {_text(r["STKCOD"]): r for r in _rows(acct, "STMAS", ("STKCOD", "STKDES", "STKTYP")) if _text(r["STKTYP"]) == "0"}
    heads = [r for r in _rows(acct, "ARTRN", ("DOCNUM", "RECTYP", "DOCSTAT", "CUSCOD", "DOCDAT", "NETAMT", "VATRAT", "VATAMT", "CUSNAM"))
             if _text(r["RECTYP"]) == R.ORIGINAL_RECTYP and _text(r["DOCSTAT"]) != "C" and _text(r["CUSCOD"]) in customers
             and r["DOCDAT"] and len(_text(r["DOCNUM"])) <= 12]
    if not heads:
        return None, "no cash sale (ARTRN RECTYP 1) with a customer in ARMAS"
    detail, returned = {}, {}
    for r in _rows(acct, "STCRD", ("DOCNUM", "SEQNUM", "STKCOD", "LOCCOD", "XTRNQTY", "XTRNVAL", "NETVAL", "VATCOD", "POSOPR",
                                   "RDOCNUM")):
        detail.setdefault(_text(r["DOCNUM"]), []).append(r)
        if _text(r["POSOPR"]) == R.POSOPR and r["RDOCNUM"]:   # 以前的退货单挂的原单行（同 dbf_refund._returned 的认法）
            key = (str(r["RDOCNUM"]).rstrip(), _text(r["STKCOD"]))
            returned[key] = returned.get(key, Decimal(0)) + _dec(r["XTRNQTY"])
    seen = {"cash_sales": len(heads), "with_lines": 0, "stock_lines": 0, "qty_left": 0}
    for head in sorted(heads, key=lambda r: r["DOCDAT"], reverse=True):
        against = _text(head["DOCNUM"])
        lines = detail.get(against, [])
        if not lines:
            continue
        seen["with_lines"] += 1
        rate = Decimal(str(head["VATRAT"] or 0)) if _dec(head["VATAMT"]) > 0 else Decimal(0)
        if rate and not vat_acc:
            continue
        for row in sorted(lines, key=lambda r: int(_text(r["SEQNUM"]) or 0) if _text(r["SEQNUM"]).isdigit() else 0):
            code, seq = _text(row["STKCOD"]), _text(row["SEQNUM"])
            qty, net = _dec(row["XTRNQTY"]), _dec(row["NETVAL"])
            if code not in stock or net <= 0:
                continue
            seen["stock_lines"] += 1
            used = (returned.get((R.rdocnum(against, seq), code), Decimal(0))
                    + returned.get((f"{against:<12}{seq:<3}".rstrip(), code), Decimal(0)))
            if qty < 1 or qty - used < 1:   # 成本为 0 的行照样能退（Express 还没「计算成本」时原单成本就是 0）
                continue
            seen["qty_left"] += 1
            exempt = _text(row["VATCOD"]) == "0"
            base = (net / qty).quantize(_CENT, ROUND_HALF_UP)
            line_rate = Decimal(0) if exempt else rate
            vat = (base * line_rate / 100).quantize(_CENT, ROUND_HALF_UP)
            total = base + vat
            return _payload(acct, head, against, code, stock[code], _text(row["LOCCOD"]), base, vat, total, line_rate, exempt,
                            cash, refund_acc, vat_acc), ""
    return None, f"no cash sale with a returnable stock line ({seen})"


def _payload(acct, head, against, code, master, loccod, base, vat, total, rate, exempt, cash, refund_acc, vat_acc):
    customer = _text(head["CUSCOD"])
    day = _be(head["DOCDAT"])
    lines = [{"acc": refund_acc, "side": "D", "amount": format(base, "f"), "desc": "ลดหนี้/รับคืน", "role": "refund"}]
    if vat:
        lines.append({"acc": vat_acc, "side": "D", "amount": format(vat, "f"), "desc": "ภาษีขาย", "role": "output_vat"})
    lines.append({"acc": cash, "side": "C", "amount": format(total, "f"), "desc": customer, "role": "cash"})
    item = {"name": _text(master["STKDES"]) or code, "code": code, "unit": _unit_name(acct, code), "qty": "1",
            "unit_price": format(base, "f"), "amount": format(base, "f"), "item_mode": "stock_sale", "loccod": loccod,
            **({"vat_exempt": True} if exempt else {})}
    ref = "REG-SR-000001"
    return {"payload_version": 10, "direction": "sales", "doctype": "SR", "account_set": Path(acct).name, "docdate_be": day,
            "vat_period_be": day[:4] + "01", "ref_no": ref,
            "customer": {"code": customer, "name": _text(head["CUSNAM"]) or customer, "tax_id": "", "prename": "",
                         "customer_new": False},
            "vat_rate": float(rate), "base_amount": format(base, "f"), "vat_amount": format(vat, "f"),
            "total_amount": format(total, "f"), "lines": lines, "items": [item], "items_status": "ok",
            "items_account": refund_acc,
            "pos": {"first": ref, "last": ref, "count": 1, "docnum": "auto", "cash": format(total, "f"), "transfers": []},
            "refund": {"against": against, "against_total": format(_dec(head["NETAMT"]), "f"), "cntyp": 3, "retstk": "Y"}}


def write(payload: dict, book: Path):
    from companion import dbf_sales as WS

    return WS.write_sale(payload, book, allowed_sets=(book.name,), selected_dir=str(book), make_backup=False)
