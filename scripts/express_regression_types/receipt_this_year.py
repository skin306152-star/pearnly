"""收款：会计年度内的发票，客户余额与科目余额都要动（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("receipt")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def plan(acct: Path):
    from companion import account_rules
    from companion import dbf_receipt as R

    if R.run_row(acct) is None:
        return None, "no RE book in ISRUN"
    cash = account_rules.default_account(acct, "ACCNUM00")
    if not cash or not account_rules.postable_account(acct, cash):
        return None, "no postable cash account (ISINFO.ACCNUM00)"
    head, why = _V.invoice_or_seed(acct)
    if head is None:
        return None, why
    amount = min(Decimal(str(head["REMAMT"])) / 20, Decimal("100.00")).quantize(Decimal("0.01"))   # 大账套连写 10 张时载荷只拼一次，都收这一张
    return {"direction": "receipt", "payload_version": 20, "account_set": acct.name, "ref_no": "REG-RE-YEAR",
            "company": {"tax_id": "", "branch": ""}, "doc_date": head["DOCDAT"].isoformat(), "customer": str(head["CUSCOD"]).strip(),
            "salesman": "", "department": "", "invoices": [{"docnum": str(head["DOCNUM"]).strip(), "amount": format(amount, "f")}],
            "cash": format(amount, "f"), "methods": [], "user": "REG"}, None
