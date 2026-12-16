# -*- coding: utf-8 -*-
"""写账线层的用例：载荷给的对方代码在合成账套里补一行（12-16 起写账线写前现查对方代码还在不在，`companion.party_code_check`）。"""

from __future__ import annotations

from pathlib import Path

from account_rules_fixture import seed
from companion import master_create, party_code_check


def ensure(acct, payload, direction="purchase") -> None:
    """``payload`` 给了对方代码、合成账套里没有 → 补一行最小的对方档（码 + 名），让写账线照旧交给（被换掉的）写路。"""
    acct = Path(acct)
    if direction == "sales":
        from companion.sales_adapter import build_sales_entry

        code, table, field, name = build_sales_entry(payload).customer_code, "ARMAS", "CUSCOD", "CUSNAM"
    elif direction in ("stock", "receipt"):
        return
    else:
        from companion.purchase_adapter import build_purchase_entry

        code, table, field, name = build_purchase_entry(payload).supplier_code, "APMAS", "SUPCOD", "SUPNAM"
    code = str(code or "").strip()
    if not code or code == master_create.CASH_CUSTOMER or master_create._code_exists(acct, table, field, code):
        return
    seed(acct, table, [{field: code, name: "TEST"}])
    assert party_code_check.gone(payload, acct, direction) is None
