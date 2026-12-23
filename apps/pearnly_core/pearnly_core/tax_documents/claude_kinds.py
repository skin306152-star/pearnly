"""Claude 识别（ADR-022）给的单据种类（``doc_kind``）→ 全平台票种码（`codes`）。Cowork 与 ERP 的 Claude 路线共用。

由 Cowork 的 Claude 路线（`pearnly_cowork.ocr.execution.claude`）原样搬来（2026-10-23）：ERP 原先把 ``doc_kind`` 直接当票种，
收据兼税票、水电费、账单等认不出成了「其他」，于是不抵进项（10-23 验收：泰国税票识别后增值税为 0）。纯函数，不依赖 Frappe。

本公司税号判买方（用户 12-03：「点采购后，那买方肯定是当前账套」）：完整 / 简易税票由产品规则判，不只靠模型给各块分角色。
本公司税号出现在这张票卖方以外的任何位置（买方栏、备注、名称地址……，模型写出的所有文字）、而卖方不是本公司 → 这张票印了买方，
买方税号就是本公司的（:func:`with_own_buyer`）。销售票卖方就是本公司，不会被当成印了买方；印着另一家买方税号的不改。
评估 `docs/work/2026-12-03-precheck-vat-history-评估.md` 4.1。
"""
import re
from typing import Mapping

from pearnly_core.tax_documents import amounts, codes as tax_codes, payment_terms, rules

# 不在表里的按「其他」。
TYPES = {"tax_invoice": tax_codes.TAX_INVOICE, "receipt_tax_invoice": tax_codes.TAX_INVOICE, "debit_note": tax_codes.TAX_INVOICE,
         "customs_import": tax_codes.TAX_INVOICE, "utility": tax_codes.TAX_INVOICE, "bill_invoice": tax_codes.TAX_INVOICE,
         "receipt": tax_codes.RECEIPT, "credit_note": tax_codes.CREDIT_NOTE, "transfer_slip": tax_codes.PAYMENT_EVIDENCE,
         "ecommerce_order": tax_codes.ORDER_EVIDENCE}


_JOINED = re.compile(r"(?<=\d)[\s-](?=\d)")  # 税号中间的空格、横线
_NUMBER = re.compile(r"(?<!\d)\d{13}(?!\d)")
_TYPO_DIGITS = rules.OWN_TAX_TYPO_DIGITS  # 买方栏税号读错几位以内仍认作本公司（同 `claude_ocr.rules.fix_own_tax`；本公司税号自己校验位不对时一位都不让）


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _numbers(value):
    """一个字段里（含嵌套）写出的所有 13 位数字。"""
    if isinstance(value, Mapping):
        for item in value.values():
            yield from _numbers(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _numbers(item)
    elif isinstance(value, str):
        yield from _NUMBER.findall(_JOINED.sub("", value))


def _own(own_tax) -> str:
    own = _digits(own_tax)
    return own if len(own) == 13 and own != "0" * 13 else ""


def own_buyer(doc, own_tax) -> str:
    """这张票印着本公司做买方 → 本公司税号；否则空串（没有本公司税号、卖方是本公司、印着另一家买方、哪里都没出现）。"""
    own = _own(own_tax)
    if not own or not isinstance(doc, Mapping) or _digits(doc.get("seller_tax")) == own:
        return ""
    buyer = _digits(doc.get("buyer_tax"))
    if len(buyer) == 13:
        allowed = _TYPO_DIGITS if amounts.valid_tax_id(own) else 0
        return own if sum(a != b for a, b in zip(buyer, own)) <= allowed else ""
    found = any(own in _numbers(value) for key, value in doc.items() if key != "seller_tax")
    return own if found else ""


def with_own_buyer(doc, own_tax):
    """本公司印在票上做买方时，回一份买方税号补成本公司税号的副本；否则原样回。"""
    own = own_buyer(doc, own_tax)
    if not own or _digits(doc.get("buyer_tax")) == own:
        return doc
    return {**doc, "buyer_tax": own}


def document_type(kind, doc, own_tax=None):
    """一张单的票种：``kind`` 是整份的 ``doc_kind``，``doc`` 是 ``documents`` 里的这一张，``own_tax`` 是本公司税号（有就按
    :func:`with_own_buyer` 认买方）。"""
    doc = with_own_buyer(doc, own_tax)
    if kind == "fuel_receipt":
        return tax_codes.TAX_INVOICE if doc.get("seller_tax") and doc.get("buyer_tax") else tax_codes.SIMPLIFIED_TAX_INVOICE
    if kind in ("tax_invoice", "receipt_tax_invoice", "bill_invoice", "utility") and not doc.get("seller_tax"):
        return tax_codes.RECEIPT
    if kind == "receipt_tax_invoice" and not doc.get("buyer_tax"):
        # 收据兼税票没印买方：票上哪里都没有本公司税号（也没有别家买方）就是简易税票（用户 12-03「没出现才按简易税票」；12-03 评测：ABB
        # 被归成收据兼税票、没给含税标记，按完整税票记了）。公司主档没填税号的同样处理（主会话 12-23；原来不含税价的当完整税票）。
        # 例外：不是本公司买进的、票面又有赊账迹象——门店散客没有欠款，多半是漏读了客户，留作完整税票，写账前选客户
        own = _own(own_tax)
        if (not own or _digits(doc.get("seller_tax")) == own) and payment_terms.on_credit(doc):
            return tax_codes.TAX_INVOICE
        return tax_codes.SIMPLIFIED_TAX_INVOICE
    return TYPES.get(kind, tax_codes.OTHER)
