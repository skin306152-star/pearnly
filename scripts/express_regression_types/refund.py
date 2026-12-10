"""收银退货日汇总 SR（照写全路径通用回归插件，W3）：在副本里挑一张现成的现销 HS（RECTYP 1、没作废），挂它的一行库存明细退 1 个库存单位。

挑法：原单客户在 ARMAS；那一行是库存品（STMAS STKTYP 0）、有税前额与数量（成本为 0 也行）、扣掉以前退货单（RDOCNUM 指向它）已退的还剩 ≥ 1；
有现金（ISINFO.ACCNUM00）与一个可记账的 4 字头科目（记退货）；原单含销项税时还要有名称带 ภาษีขาย 的可记账科目。
退款金额 = 这一行每个库存单位的税前额（NETVAL / XTRNQTY），税按原单税率算（这一行免税时不算税）。写在原单同一天（同一会计期）。
没有现销单的账套（NLTTEST / BIGA 全是赊销 IV）先用新源码 + 真 runner 垫一张 HS（卖 2 个）再退；垫不了跳过并记原因。新旧两写都从同一份副本开始，结果逐字节比（见 ``express-shared-write-regression.py``）。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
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
        seeded, why = _seed_sale(acct, cash, refund_acc, vat_acc, customers, stock)
        if not seeded:
            return None, f"no cash sale (ARTRN RECTYP 1) with a customer in ARMAS; {why}"
        return plan(acct)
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


def _argv(name: str) -> str:
    """回归主进程的命令行参数（``--new`` 新源码、``--runner``）：垫单要用同一份新源码与 runner。"""
    args = sys.argv
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else ""


def _seed_sale(acct: Path, cash: str, revenue: str, vat_acc: str, customers, stock):
    """账套里没有现销日汇总 HS（NLTTEST / BIGA 全是赊销 IV）：用新源码 + 真 runner 在这份副本里先写一张 HS（卖 2 个），回 (单号, "")；
    垫不了回 ("", 原因)。只在回归主进程给了 ``--runner`` 时垫（开发回落写的不更新 CDX，会让「索引 = 重建」那条误报）。"""
    from companion import account_rules, fiscal_period

    runner = os.environ.get("PEARNLY_REGRESSION_RUNNER") or _argv("--runner")
    companion = _argv("--new")
    if not runner or not companion:
        return "", "no runner to write a cash sale first"
    calendar = fiscal_period.load(acct)
    customer = next((code for code in sorted(customers) if code), "")
    if not calendar or not customer:
        return "", "no ISPRD or no customer to sell to"
    main = account_rules.main_location(acct)
    balances = {_text(r["STKCOD"]): _dec(r["MREMBAL"]) for r in _rows(acct, "STMAS", ("STKCOD", "MREMBAL"))}
    located = {}
    if (Path(acct) / "STLOC.DBF").is_file():
        for r in _rows(acct, "STLOC", ("STKCOD", "LOCCOD", "LOCBAL")):
            if _text(r["LOCCOD"]) == main:
                located[_text(r["STKCOD"])] = _dec(r["LOCBAL"])
    code = next((c for c in sorted(stock) if balances.get(c, 0) >= 2 and (not located or located.get(c, 0) >= 2)), "")
    if not code:
        return "", "no stock item with 2 on hand to sell"
    first = calendar.periods[0]
    day = first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days - 1))
    rate = Decimal(7) if vat_acc else Decimal(0)
    base = Decimal("200.00")
    vat = (base * rate / 100).quantize(_CENT, ROUND_HALF_UP)
    total = base + vat
    be, ref = _be(day), "REG-SI-SEED01"
    lines = [{"acc": cash, "side": "D", "amount": format(total, "f"), "desc": customer},
             {"acc": revenue, "side": "C", "amount": format(base, "f"), "desc": "รายได้จากการขาย"}]
    if vat:
        lines.append({"acc": vat_acc, "side": "C", "amount": format(vat, "f"), "desc": "ภาษีขาย"})
    payload = {"payload_version": 4, "direction": "sales", "doctype": "HS", "account_set": Path(acct).name, "docdate_be": be,
               "vat_period_be": be[:4] + "01", "ref_no": ref,
               "customer": {"code": customer, "name": customer, "tax_id": "", "prename": "", "customer_new": False},
               "vat_rate": float(rate), "base_amount": format(base, "f"), "vat_amount": format(vat, "f"),
               "total_amount": format(total, "f"), "lines": lines,
               "items": [{"name": _text(stock[code]["STKDES"]) or code, "code": code, "unit": _unit_name(acct, code), "qty": "2",
                          "unit_price": "100.00", "amount": format(base, "f"), "item_mode": "stock_sale", "loccod": main}],
               "items_status": "ok", "items_account": revenue,
               "pos": {"first": ref, "last": ref, "count": 1, "docnum": "auto", "cash": format(total, "f"), "transfers": []}}
    payload_file = Path(acct).parent / f"{Path(acct).name}__seed.json"
    payload_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    harness = Path(__file__).resolve().parent.parent / "express-shared-write-regression.py"
    done = subprocess.run([sys.executable, "-I", str(harness), "--one", "--type", "refund_seed_hs", "--companion", companion,
                           "--book", str(acct), "--payload", str(payload_file), "--runner", runner],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    last = (done.stdout.strip().splitlines() or ["{}"])[-1]
    try:
        got = json.loads(last)
    except ValueError:
        got = {}
    if not got.get("ok"):
        return "", f"writing a cash sale first failed: {got or (done.stderr or done.stdout)[-300:]}"
    return got["docnum"], ""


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
    from types import SimpleNamespace

    from companion import dbf_refund as R
    from companion import dbf_sales as WS

    res = WS.write_sale(payload, book, allowed_sets=(book.name,), selected_dir=str(book), make_backup=False)
    if res.ok and hasattr(R, "_existing_scan"):
        # 判重的两种读法在这本真账套上比一次（照写第二轮提速）：按发号水位只读挂原单的那几行 vs 整表读（标准答案），都要认出刚写的这张
        from companion import dbf_schema as S
        from companion.sales_adapter import build_sales_entry

        entry, day = build_sales_entry(payload), S.be_yymmdd_to_greg(str(payload["docdate_be"]))
        fast = R.existing(book, entry, day)
        # 标准答案是整表逐行读（测试自己的比对，不是产品读法）：记在登记用途下，免得读取层计量把它算成这张单超预算
        # （12-10 BIGA 全条件：跨年退货被记了 ARTRN 22 万次往返，探针查出来自这里）
        with S.purpose("snapshot"):
            full = R._existing_scan(book, entry, day)
        if fast != full or not fast or fast[0] != res.docnum:
            return SimpleNamespace(ok=False, docnum=res.docnum, error_code="DEDUPE_READ_MISMATCH",
                                   error=f"duplicate check by mark {fast} vs whole table {full}, written {res.docnum}")
    return res
