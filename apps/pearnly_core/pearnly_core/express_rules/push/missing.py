"""写不了的票缺的是哪几项（用户 12-26：原来只写「部分字段无法确认」，看不出要补什么）。

原因码 ``low_confidence:<项>,<项>``：:func:`reason` 拼、:func:`items` 拆；:func:`words` 按本轮语言给项名（「供应商、单号」），
外面那句（ERP「缺少{0}」、Cowork「缺少{0}，请补充后重新提交」）由各产品自己的词条出。只管报哪几项，不管哪些票会停。
Cowork 网页 ``public/desk/intake-upload.js`` 的 ``MISSING`` 是同一张表（`tests/test_missing_fields.py` 比对）。纯函数。"""
from __future__ import annotations

from typing import Any, Callable, Iterable, List

CODE = "low_confidence"
SUPPLIER, CUSTOMER, NUMBER, DATE = "supplier_missing", "customer_missing", "invoice_no_missing", "date_missing"
TOTAL, SUBTOTAL, VAT, LINES = "total_missing", "subtotal_missing", "vat_missing", "lines_missing"
# 项 → 名称词条；次序就是说出来的次序
WORDS = {SUPPLIER: "guide_missing_supplier", CUSTOMER: "guide_missing_customer", NUMBER: "guide_missing_number",
         DATE: "guide_missing_date", TOTAL: "guide_missing_total", SUBTOTAL: "guide_missing_subtotal",
         VAT: "guide_missing_vat", LINES: "guide_missing_lines"}


def reason(found: Iterable[str]) -> str:
    """缺的项（认不得的照留在后面）→ 原因码。"""
    found = list(dict.fromkeys(found))
    return CODE + ":" + ",".join([*(item for item in WORDS if item in found), *(item for item in found if item not in WORDS)])


def items(text: Any) -> List[str]:
    """原因码 → 缺的项；不是这个码、或有认不得的项（存量旧码 ``vendor_missing`` 分不出采购 / 销售）回 []，照旧说原来那句。"""
    code, _sep, rest = str(text or "").strip().partition(":")
    found = rest.split(",") if code == CODE and rest else []
    return found if all(item in WORDS for item in found) else []


def words(found: Iterable[str], translate: Callable[[str], str], lang: Any) -> str:
    joiner = "、" if str(lang or "")[:2] in ("zh", "ja") else ", "
    return joiner.join(str(translate(WORDS[item])) for item in found)


__all__ = ["CODE", "CUSTOMER", "DATE", "LINES", "NUMBER", "SUBTOTAL", "SUPPLIER", "TOTAL", "VAT", "WORDS", "items", "reason", "words"]
