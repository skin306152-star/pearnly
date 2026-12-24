# -*- coding: utf-8 -*-
"""现购 HP / 现销 HS 不是付现金的：用账套里的一种付款 / 收款方式记（载荷 30，``pay_method``；12-24 D-56）。

载荷表头 ``pay_method = {"prefix": 方式前缀, "account": 它的科目, "otherwise": 不带它时的版本}``：服务端按这本账套报上来的方式让人选过一次。
这里按前缀在账套里重新取科目，和载荷的不同（账套里改过）、取不到、不能记账的整单不写，不猜。

照 Express 原生记（12-24 手工录 HP0000093 转账、HS0000015 转账，``docs/work/2026-12-24-pay-method-desktop.md``）：

| | 现购 HP | 现销 HS |
|---|---|---|
| 单头 | CSHPAY 0，CHQPAY = CHQPAS = 净额 | CSHRCV 0，CHQRCV = CHQPAS = 净额 |
| 方式行 | APRCPCQ（PAYAMT） | ARRCPCQ（RCVAMT） |
| 凭证 | 贷方式的科目，SEQIT 5（付现金是 6） | 借方式的科目，SEQIT 2（同收现金） |
| 银行流水 BKTRN | bP、JNLTRNTYP 1 | bR、JNLTRNTYP 0 |

BKTRN 只在方式经 ``SHORTNAM`` 指到户头时写（同收款单，``dbf_receipt``）。现销挂了户头的没有原生样本，照收款单那一行写。
支票不在内：Express 要另填支票号、付款户头与日期，服务端不下发。
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import account_rules, payment_methods
from . import dbf_schema as S
from .guided import ERR_ACCOUNT_BUSY
from .guided_keys import ERR_ACCOUNT_NOT_POSTABLE, PAY_METHOD_KEY as KEY, pays_by_method

ERR_BOOK = "JOURNAL_BOOK_NOT_FOUND"  # 账套没有要写的那张表（同收款单的码）
BANK_TABLE = "BKTRN"
SEQIT_PAID = "5"  # 现购贷银行 / 其他方式（贷现金是 6）
PURCHASE = "HP"


@dataclass(frozen=True)
class Plan:
    """定下的方式：前缀、科目、进出的户头（BKMAS.BNKACC，没挂户头为空）。"""

    doctype: str
    prefix: str
    account: str
    bank: str

    @property
    def table(self) -> str:
        return "APRCPCQ" if self.doctype == PURCHASE else "ARRCPCQ"


def line_number(prefix: str, docnum: str) -> str:
    """方式行与银行流水的编号 = 前缀 + 单号；放不下 12 字的取单号末 10 字。原生是从左截（语料 571 行长单号都是），但直写的现购单号有 12 位
    （``HP691224-001``），从左截同一天的几张编号全一样。Express 按存下来的编号从方式行找银行流水（支票号是人填的，算不出来），重复了会找到别张的。"""
    room = payment_methods.LINE_NUMBER_WIDTH - len(prefix)
    return f"{prefix}{docnum[-room:]}"


def _table_exists(account_dir, name: str) -> bool:
    return any(path.stem.upper() == name and path.suffix.upper() == ".DBF" for path in Path(account_dir).iterdir())


def plan(account_dir, payload: Dict[str, Any]) -> Tuple[Optional[Plan], Optional[Tuple[str, str]]]:
    """→ (定下的方式, 拒写的 ``(错误码, 原文)``)；没带这个键两个都是 ``None``。写前调，不动账套。"""
    if not pays_by_method(payload):
        return None, None
    doctype = str(payload.get("doctype") or "").strip().upper()
    prefix, wanted = (str(payload[KEY][key]).strip() for key in ("prefix", "account"))
    busy = account_rules.unreadable(account_dir, "ISRUN", "BKMAS", "GLACC")
    if busy:
        return None, (ERR_ACCOUNT_BUSY, f"{busy} cannot be read now, nothing touched")
    rows = payment_methods.types(account_dir, payment_methods.PAYMENT_TYPES if doctype == PURCHASE else payment_methods.RECEIPT_TYPES)
    account, issue = payment_methods.account_of(rows, prefix)
    if not issue and account != wanted:
        issue = f"its account is now {account!r}, not {wanted!r}"
    if not issue and not account_rules.postable_account(account_dir, account):
        issue = f"account {account!r} is not postable"
    if issue:
        return None, (ERR_ACCOUNT_NOT_POSTABLE, f"payment method {prefix!r}: {issue}")
    known = payment_methods.banks(account_dir)
    found = Plan(doctype, prefix, account, next((row["bank"] for row in rows if row["prefix"] == prefix and row["bank"] in known), ""))
    missing = [name for name in (found.table, *([BANK_TABLE] if found.bank else [])) if not _table_exists(account_dir, name)]
    if missing:
        return None, (ERR_BOOK, f"payment method {prefix!r} needs {', '.join(missing)}, which this account set does not have")
    return found, None


def head_fields(found: Optional[Plan], amount: float, columns) -> Dict[str, float]:
    """单头：现金那一栏归 0，记到其他方式两栏；老账套没有的栏不写。没有方式回空（照旧记现金）。"""
    if found is None:
        return {}
    names = ("CSHPAY", "CHQPAY", "CHQPAS") if found.doctype == PURCHASE else ("CSHRCV", "CHQRCV", "CHQPAS")
    return {name: value for name, value in zip(names, (0.0, amount, amount)) if name in {str(column).upper() for column in columns}}


def journal(found: Optional[Plan], rows: List[tuple]) -> List[tuple]:
    """现购付款那一行贷方的 SEQIT 6 → 5；现销与付现金的原样。"""
    if found is None or found.doctype != PURCHASE:
        return rows
    return [(SEQIT_PAID, *row[1:]) if row[0] == S.SEQIT["ap"] and row[2] == S.TRNTYP_CREDIT else row for row in rows]


def record(account_dir, found: Optional[Plan], rec, *, docnum: str, docdat, amount: Decimal, party: str, name: str, depcod: str, userid: str) -> None:
    """方式行与银行流水记进 ``rec``。``name``：对方档的称谓 + 名称（``master_create.PartyFace.display``）。"""
    if found is None:
        return
    from . import dbf_receipt
    from .pos_journal import fit

    number = line_number(found.prefix, docnum)
    rec.append(found.table, {"RCPNUM": docnum, "CHQNUM": number, "PAYAMT" if found.doctype == PURCHASE else "RCVAMT": float(amount)}, native=False)
    if not found.bank:
        return
    row = dbf_receipt.bank_row(docnum=docnum, docdat=docdat, prefix=found.prefix, bank=found.bank, amount=amount, customer=party,
                               name=fit(name, dbf_receipt.BANK_NAME_WIDTH).rstrip(" "), department=depcod, userid=userid, chgdat=_dt.date.today())
    row["CHQNUM"] = number
    if found.doctype == PURCHASE:
        row.update(BKTRNTYP="bP", JNLTRNTYP="1")
    rec.append(BANK_TABLE, row, native=False)


def problem(account_dir, found: Optional[Plan], docnum: str, amount: Decimal, written: Optional[Dict[str, list]]) -> str:
    """读回：方式行、银行流水各恰好一行，编号、金额、户头对。没有方式不查；合格回空串。"""
    if found is None:
        return ""
    from .dbf_writer import _readback_rows

    number, column = line_number(found.prefix, docnum), "PAYAMT" if found.doctype == PURCHASE else "RCVAMT"
    checks = [(found.table, "RCPNUM", (number, amount), lambda row: (str(row["CHQNUM"]).strip(), _money(row[column])))]
    if found.bank:
        checks.append((BANK_TABLE, "VOUCHER", (number, amount, found.bank),
                       lambda row: (str(row["CHQNUM"]).strip(), _money(row["AMOUNT"]), str(row["BNKACC"]).strip())))
    for name, field, want, read in checks:
        table = payment_methods._open(account_dir, name)
        table_rows = []
        try:
            table_rows = [read(row) for row in _readback_rows(table, name, written) if str(row[field] or "").strip() == docnum]
        finally:
            table.close()
        if table_rows != [want]:
            return f"{name} of {docnum}: {table_rows} instead of {want}"
    return ""


def _money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(Decimal("0.01"))


__all__ = ["Plan", "head_fields", "journal", "line_number", "plan", "problem", "record"]
