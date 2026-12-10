"""收款含抵减回归的垫单（不是单独的回归类型）：账套里没有「同一客户既有没收清的发票、又有没抵完的减项 / 定金」（small 的 books /
books_real 多本只有发票），``receipt_offsets.plan`` 用这个类型在 pristine 副本里给有未收发票的客户先追加一张没抵完的减项（ARTRN
RECTYP 5，照那张发票的单头、金额改成本单的、REMAMT = 全额、RCVAMT 0）。经共享增量写（真 runner APPLY，索引随写随更），
新旧两份收款副本都从这份开始。"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

TABLES = ()
READBACK = ("dbf_receipt", "_verify")

# 本单金额写进这几栏；其余数值栏（税额、已收、各收款方式）清零
_AMOUNT_FIELDS = ("AMOUNT", "AFTDISC", "TOTAL", "NETAMT", "NETVAL", "REMAMT")


def plan(acct: Path):
    return None, "seed only"


def write(payload: dict, book: Path):
    import dbf
    from companion import dbf_schema as S, shared_write as W

    invoice, docnum, amount = payload["invoice"], payload["docnum"], float(Decimal(payload["amount"]))
    t = S.Table(str(Path(book) / "ARTRN.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        fields = list(t.field_names)
        head = next((r for r in S.live_rows(t) if str(r["DOCNUM"] or "").strip() == invoice
                     and str(r["RECTYP"] or "").strip() == "3"), None)
        taken = any(str(r["DOCNUM"] or "").strip() == docnum for r in S.all_rows(t))
        values = {name: head[name] for name in fields} if head is not None else {}
    finally:
        t.close()
    if head is None or taken:
        return SimpleNamespace(ok=False, docnum="", error_code="SEED", error=f"invoice {invoice} not found or {docnum} taken")
    numeric = [name for name, value in values.items() if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)]
    for name in numeric:
        if name not in ("ORGNUM", "VATRAT"):
            values[name] = 0
    values.update({name: amount for name in _AMOUNT_FIELDS if name in values})
    values.update({"DOCNUM": docnum, "RECTYP": "5", "DOCSTAT": "", "YOUREF": "REG-OFF-SEED"})
    for name, blank in (("CMPLAPP", ""), ("CMPLDAT", None), ("SONUM", ""), ("CNTYP", "")):
        if name in values:
            values[name] = blank
    applied = W.apply(book, [W.Append("ARTRN", values)])
    applied.close()
    return SimpleNamespace(ok=True, docnum=docnum, error_code="", error="")
