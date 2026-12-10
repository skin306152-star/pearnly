"""收款含抵减（ADR-029 覆盖矩阵）：同一客户一张没收清的赊销发票 + 一张没抵完的减项（RECTYP 5）或定金（RECTYP 0），
收款时先抵掉一部分、其余现金收。共用收款回归的逐行读与 CALSTA 读回；写入函数同收款（``dbf_receipt.write_receipt``）。"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import importlib.util as _util

_spec = _util.spec_from_file_location("regtype_receipt_for_offsets", Path(__file__).resolve().parent / "receipt.py")
_receipt = _util.module_from_spec(_spec)
_spec.loader.exec_module(_receipt)
TABLES, READBACK, _receipt_regression = _receipt.TABLES, _receipt.READBACK, _receipt._receipt_regression   # 同收款

_CENT = Decimal("0.01")


def plan(acct: Path):
    from companion import account_rules
    from companion import dbf_receipt as R

    reg = _receipt_regression()
    if R.run_row(acct) is None:
        return None, "no RE book in ISRUN"
    cash = account_rules.default_account(acct, "ACCNUM00")
    if not cash or not account_rules.postable_account(acct, cash):
        return None, "no postable cash account (ISINFO.ACCNUM00)"
    customers = {reg.text(r["CUSCOD"]) for r in reg.rows(acct, "ARMAS")}
    invoices, offsets = {}, {}
    for r in reg.rows(acct, "ARTRN"):
        rectyp, cuscod = reg.text(r["RECTYP"]), reg.text(r["CUSCOD"])
        if cuscod not in customers or reg.text(r.get("DOCSTAT")) == R.CANCELLED or not r["DOCDAT"] \
                or reg.text(r.get("SRV_VATTYP")) == R.CASH_BASIS_VAT:
            continue
        left = Decimal(repr(float(r["REMAMT"] or 0))).quantize(_CENT)
        if left <= 0:
            continue
        if rectyp == R.INVOICE_RECTYP:
            invoices.setdefault(cuscod, (r, left))
        elif rectyp in R.OFFSET_RECTYPS:
            offsets.setdefault(cuscod, (r, left))
    for cuscod, (inv, inv_left) in invoices.items():
        if cuscod not in offsets:
            continue
        off, off_left = offsets[cuscod]
        amount = min(inv_left, Decimal("1000.00"))
        take = min(off_left, (amount / 2).quantize(_CENT))
        if take <= 0 or amount - take <= 0:
            continue
        return {"direction": "receipt", "payload_version": 20, "account_set": acct.name, "ref_no": "REG-RE-OFF1",
                "company": {"tax_id": "", "branch": ""}, "doc_date": inv["DOCDAT"].isoformat(), "customer": cuscod,
                "salesman": "", "department": "",
                "invoices": [{"docnum": reg.text(inv["DOCNUM"]), "amount": format(amount, "f")}],
                "offsets": [{"docnum": reg.text(off["DOCNUM"]), "rectyp": reg.text(off["RECTYP"]), "amount": format(take, "f")}],
                "cash": format(amount - take, "f"), "methods": [], "user": "REG"}, None
    return None, f"no customer with both an open invoice and an open credit or deposit ({len(invoices)} with invoices, {len(offsets)} with offsets)"


def write(payload: dict, book: Path):
    from companion import dbf_receipt as R

    return R.write_receipt(payload, book, allowed_sets=(book.name,), selected_dir=str(book))
