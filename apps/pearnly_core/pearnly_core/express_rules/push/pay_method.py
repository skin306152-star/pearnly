# -*- coding: utf-8 -*-
"""不是付现金的现购、现销：写进 Express 时用账套里的哪一种付款方式（12-24 D-56）。纯函数：不依赖 Frappe、不读库、不做 IO。

Express 自己录这种单：单头记「其他方式」而不是现金，付款方式表记一行（方式 + 单号、金额），凭证贷 / 借这种方式的科目。以前直写一律记成付现金、
贷账套的现金科目，哪怕票面写明转账。

- 什么时候问：这张单已付、票面（ERP 是单据）写明是转账 / PromptPay / 支票 / 刷卡，账套又报了自己的付款方式。没写怎么付的、写明现金的、人在这张票上
  选了「现金」的照旧记现金；电脑还没报付款方式的（旧版 CC 桌面版）照旧。
- 选项是账套自己的付款方式（Express ISRUN 的 ZP 付款 / ZR 收款行），不写死、不按科目猜（同一个银行科目挂着几种方式的很多）。
  只列进出银行的（:func:`options`），只剩一种就用它，不问；一种都没有照旧记现金。
- 记到哪：这本账套 × 采购 / 销售 × 怎么付的，选一次记住。选过的那种在账套里没有了就重新问。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

from pearnly_core.express_rules.contracts import money_methods
from pearnly_core.tax_documents import payment_terms

KIND = "pay_method"
PAYLOAD_KEY = "pay_method"  # 载荷表头 ``{"prefix": 付款方式前缀}``，只给现购 HP / 现销 HS
CASH_DOCTYPES = ("HP", "HS")
METHODS = ("transfer", "promptpay", "cheque", "card")
CONFIG_KEY = "reported_pay_methods"  # 账套上报的 ``{purchase: [ZP 行], sales: [ZR 行], cash_account}``（`report_rules.sanitize_pay_methods`）


def paid_by(fields: Mapping[str, Any]) -> str:
    """这张单写明是怎么付的（:data:`METHODS`）；现金、没写、写了认不出、没付的回空。``paid_by``：产品自己的单据给的（ERP 单头的付款方式），优先。"""
    fields = fields or {}
    if "paid_by" in fields:
        value = str(fields.get("paid_by") or "").strip()
        return value if value in METHODS else ""
    if str(fields.get("posting_payment_manual") or "").strip():
        return ""  # 人在这张票上选了现金或赊账
    code = payment_terms.settled(fields, fields.get("document_type"))
    if code == "other":
        return "card" if payment_terms.is_card(fields.get("payment_method")) else ""
    return code if code in METHODS else ""


def options(types: Iterable[Mapping[str, Any]], cash_account: str = "") -> List[Dict[str, str]]:
    """账套的付款方式 → 选项 ``[{code: 前缀, name, account}]``：只列科目是银行存款的，判法同收款（`contracts.money_methods`）；支票、折扣、
    预扣税、费用、借款这些不列。支票在 Express 里要另填支票号、付款户头与日期，票面上多半没有，和收款一样不直写成支票。"""
    found = money_methods.listed(money_methods.catalog(list(types or ()), cash_account)["transfers"])
    return [{"code": row["prefix"], "name": row["label"], "account": row["account"]} for row in found]


def subject(direction: str, method: str, book: str = "") -> str:
    """归类键。``book``：按公司记的产品（ERP）给账套键，账套记忆本来就按账套分的（Cowork）不给（同服务品口径）。"""
    side = "sales" if direction == "sales" else "purchase"
    return "|".join(part for part in (book, side, "paid", method) if part)


def decide(fields: Mapping[str, Any], direction: str, config: Mapping[str, Any], remembered: Mapping[str, Mapping[str, str]],
           book: str = "") -> Dict[str, Any]:
    """``{}`` = 不涉及；``{"value", "subject"}`` = 定下的付款方式前缀；``{"question"}`` = 要人选一次。调用方已核过这张单是现购 / 现销。"""
    method = paid_by(fields)
    side = "sales" if direction == "sales" else "purchase"
    reported = config.get(CONFIG_KEY)
    if not method or not isinstance(reported, Mapping):
        return {}
    rows = options(reported.get(side) or (), reported.get("cash_account") or "")
    if not rows:
        return {}
    key = subject(side, method, book)
    value = str((remembered.get(KIND) or {}).get(key) or "").strip()
    if value in {row["code"] for row in rows}:
        return {"value": value, "subject": key}
    if len(rows) == 1:
        return {"value": rows[0]["code"], "subject": ""}
    return {"question": {"kind": KIND, "subject": key, "label": "", "method": method, "current": "", "options": rows}}


def apply(payload: Dict[str, Any], prefix: Optional[str]) -> bool:
    """选定的付款方式写进载荷表头；赊购赊销、收银、退货不写。回写了没有。"""
    if not prefix or str(payload.get("doctype") or "").upper() not in CASH_DOCTYPES or "pos" in payload or "refund" in payload:
        return False
    payload[PAYLOAD_KEY] = {"prefix": str(prefix).strip()}
    return True


__all__ = ["CASH_DOCTYPES", "CONFIG_KEY", "KIND", "METHODS", "PAYLOAD_KEY", "apply", "decide", "options", "paid_by", "subject"]
