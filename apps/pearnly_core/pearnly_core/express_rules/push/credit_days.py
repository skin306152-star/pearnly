"""票面写明、说得准的账期天数（12-24）：新建的对方档带它（`common.with_new_party_terms`）。纯函数。

比 `tax_documents.payment_terms.days` 严：那边读错只影响一张单的到期日，这里会留在对方档上。票面没印到期日时到期日就是用同一个天数
算的，两边对得上不能证明没读错。付款方式栏只看勾上的框，写了几个天数的不算；备注里要写明「วัน / days」（「Net 50 kg」是净重）。
"""
import json
import re
from typing import Any, Mapping

from pearnly_core.tax_documents import payment_terms

KEY = "printed_credit_days"  # 识别时就算好的（ERP 收单不留付款方式与备注原文，只留这个数）
_COUNT = re.compile(r"(?<!\d)0*([1-9]\d{0,2})\s*(?:วัน|days?\b)", re.I)


def printed(doc: Mapping[str, Any]) -> int:
    """从付款方式与备注原文认；说不准回 0。"""
    method = payment_terms.ticked(doc.get("payment_method"))
    days = payment_terms.days({"payment_method": method})
    if days:
        return days if len(set(_COUNT.findall(method))) <= 1 else 0
    notes = str(doc.get("notes") or "")
    days = payment_terms.days({"notes": notes})
    return days if str(days) in _COUNT.findall(notes) else 0


def number(value) -> int:
    """存下的天数（1–999 的整数）；别的回 0。"""
    return value if type(value) is int and 0 < value <= 999 else 0


def marked(review) -> int:
    """ERP 单据识别标记（``ocr_review`` 的 JSON）里存着的天数；没有、读不懂回 0。"""
    try:
        found = json.loads(review) if isinstance(review, str) and review else review
    except ValueError:
        return 0
    return number(found.get(KEY)) if isinstance(found, dict) else 0


def of(fields: Mapping[str, Any]) -> int:
    """写账用的票面字段里的天数：识别时算好的，没有就从原文认（Cowork 留着原文）。"""
    return number(fields.get(KEY)) or printed(fields)
