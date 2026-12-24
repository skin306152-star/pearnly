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
PAYLOAD_KEY = "pay_method"  # 载荷表头 ``{"prefix": 付款方式前缀, "account": 它的科目}``，只给现购 HP / 现销 HS；电脑按前缀取科目、和这里的不同就不写
CASH_DOCTYPES = ("HP", "HS")
METHODS = ("transfer", "promptpay", "cheque", "card")
# 账套上报的付款 / 收款方式（`report_rules.pay_types`）；收款方式早就报（收款用），没报付款方式的是旧版桌面版，两边都不问
CONFIG_KEYS = {"purchase": "reported_payment_types", "sales": "reported_receipt_types"}
CASH_ACCOUNT = "reported_cash_account"


def _printed_method(fields: Mapping[str, Any]) -> str:
    """已经知道付过了的票，付款方式栏写的是怎么付的：``transfer`` / ``promptpay`` / ``cheque`` / ``card`` / ``cash``；没写、写的是没付或账期、
    认不出回空。和 ``payment_terms.printed`` 不同：不拿到期日反过来怀疑付没付（收据也印到期日）。只有写账用，识别用不到，所以放在这里。"""
    raw = payment_terms.ticked(fields.get("payment_method"))
    text = payment_terms.written(raw)
    if payment_terms._UNPAID.search(raw) or payment_terms._NOT_YET.search(text) or payment_terms._ASKS.search(text) \
            or payment_terms._on_credit(text):
        return ""
    code = payment_terms._code(text)
    return ("card" if payment_terms.is_card(raw) else "") if code == "other" else code


def paid_by(fields: Mapping[str, Any]) -> str:
    """这张单写明是怎么付的（:data:`METHODS`）；现金、没写、写了认不出、没付的回空。``paid_by``：产品自己的单据给的（ERP 单头的付款方式），优先。"""
    fields = fields or {}
    if "paid_by" in fields:
        value = str(fields.get("paid_by") or "").strip()
        return value if value in METHODS else ""
    if str(fields.get("posting_payment_manual") or "").strip():
        return ""  # 人在这张票上选了现金或赊账
    code = _printed_method(fields)
    return code if code in METHODS else ""


def _catalog(types, cash_account="") -> List[Dict[str, Any]]:
    return money_methods.catalog(list(types or ()), cash_account)["transfers"]


def options(types: Iterable[Mapping[str, Any]], cash_account: str = "") -> List[Dict[str, str]]:
    """账套的付款方式 → 选项 ``[{code: 前缀, name, account}]``：只列科目是银行存款的，判法同收款（`contracts.money_methods`）；支票、折扣、
    预扣税、费用、借款这些不列。支票在 Express 里要另填支票号、付款户头与日期，票面上多半没有，和收款一样不直写成支票。"""
    found = money_methods.listed(_catalog(types, cash_account))
    return [{"code": row["prefix"], "name": row["label"], "account": row["account"]} for row in found]


def prefixes(config: Mapping[str, Any], direction: str) -> set:
    """这本账套这一边能用的付款方式前缀（核答案、核公司规则用；含没列出来的，见 :func:`decide`）。"""
    side = "sales" if direction == "sales" else "purchase"
    return {row["prefix"] for row in _catalog(config.get(CONFIG_KEYS[side]) or (), config.get(CASH_ACCOUNT) or "")}


def subject_parts(key: Any) -> tuple:
    """归类键 → ``(purchase / sales, 怎么付的)``（「记住的选择」清单上写人看得懂的话）；认不出回两个空串。"""
    parts = str(key or "").split("|")
    return (parts[-3], parts[-1]) if len(parts) >= 3 and parts[-2] == "paid" else ("", "")


def subject(direction: str, method: str, book: str = "") -> str:
    """归类键。``book``：按公司记的产品（ERP）给账套键，账套记忆本来就按账套分的（Cowork）不给（同服务品口径）。"""
    side = "sales" if direction == "sales" else "purchase"
    return "|".join(part for part in (book, side, "paid", method) if part)


def decide(fields: Mapping[str, Any], direction: str, config: Mapping[str, Any], remembered: Mapping[str, Mapping[str, str]],
           book: str = "") -> Dict[str, Any]:
    """``{}`` = 不涉及；``{"value": {prefix, account}, "subject"}`` = 定下的付款方式；``{"question"}`` = 要人选一次。调用方已核过这张单是现购 / 现销。"""
    method = paid_by(fields)
    side = "sales" if direction == "sales" else "purchase"
    types, cash = config.get(CONFIG_KEYS[side]), config.get(CASH_ACCOUNT) or ""
    if not method or not isinstance(types, list) or not isinstance(config.get(CONFIG_KEYS["purchase"]), list):
        return {}
    usable = {row["prefix"]: {"prefix": row["prefix"], "account": row["account"]} for row in _catalog(types, cash)}
    if not usable:
        return {}
    rows = options(types, cash)
    key = subject(side, method, book)
    value = str((remembered.get(KIND) or {}).get(key) or "").strip()
    if value in usable:  # 同一个户头的几种只列一种（`money_methods.listed`），选过的那种没列也照用
        return {"value": usable[value], "subject": key}
    if len(rows) == 1:
        return {"value": usable[rows[0]["code"]], "subject": ""}
    return {"question": {"kind": KIND, "subject": key, "label": "", "method": method, "current": "", "options": rows}}


def apply(payload: Dict[str, Any], chosen: Optional[Mapping[str, str]]) -> None:
    """选定的付款方式写进载荷表头（版本由 `common.finalize_payload` 盖）；赊购赊销、收银、退货不写。"""
    if not chosen or str(payload.get("doctype") or "").upper() not in CASH_DOCTYPES or "pos" in payload or "refund" in payload:
        return
    payload[PAYLOAD_KEY] = {"prefix": chosen["prefix"], "account": chosen["account"]}


__all__ = ["CASH_ACCOUNT", "CASH_DOCTYPES", "CONFIG_KEYS", "KIND", "METHODS", "PAYLOAD_KEY", "apply", "decide", "options", "paid_by", "prefixes", "subject", "subject_parts"]
