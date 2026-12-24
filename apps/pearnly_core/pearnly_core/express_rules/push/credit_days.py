"""票面写明、说得准的账期天数（12-24）：新建的对方档带它（Express `common.with_new_party_terms`，MR.ERP `mrerp.push.autocreate`）。纯函数。

比 `tax_documents.payment_terms.days` 严：那边读错只影响一张单的到期日，这里会留在对方档上，以后每张没印到期日的都跟着错。票面没印到期日时
到期日就是用同一个天数算的，两边对得上不能证明没读错。所以拿不准一律回 0（Express 照旧记 0）：印着勾选框的只看勾上的；逾期、罚息、
「没有账期」那几句先去掉；剩下的字里只许有一个天数；备注里的「Net N」要写明 days（「Net 50 kg」是净重）。
"""
import json
import re
from typing import Any, Mapping

from pearnly_core.tax_documents import payment_terms

KEY = "printed_credit_days"  # 识别时就算好的（ERP 收单不留付款方式与备注原文，只留这个数）
_UNIT = r"(?:วัน|days?\b)"
_SEVERAL = r"(?:\d{1,3}\s*(?:[/,\-–]|หรือ|และ|or\b|and\b)\s*)*\d{1,3}"  # 「30 / 60」「30 หรือ 60」
_COUNTS = re.compile(rf"(?<!\d)({_SEVERAL})\s*{_UNIT}|\bnet\s*({_SEVERAL})(?!\d)", re.I)
_BARE_NET = re.compile(rf"\bnet\s*:?\s*\d+(?:[.,]\d+)?(?!\d)(?!\s*{_UNIT})", re.I)
# 说的不是约定账期：逾期几天、迟付几天、没有账期
_NOT_TERMS = re.compile(rf"(?:เกิน|ล่าช้า|ผิดนัด|ช้ากว่า|ไม่มี|ไม่ให้|งด|\boverdue\b|\bpast\s+due\b|\blate\b|\bafter\b|\bexceed\w*|\bno\b|\bnot\b|\bwithout\b)"
                        rf"[^\d\n]{{0,40}}{_SEVERAL}\s*{_UNIT}", re.I)


def _only(text: str) -> int:
    """这段字里唯一的那个天数，而且写明是账期；没有、不止一个回 0。"""
    text = _NOT_TERMS.sub(" ", payment_terms.ticked(text))
    found = {int(count) for match in _COUNTS.finditer(text) for count in re.findall(r"\d+", match[1] or match[2])}
    days = payment_terms.days({"notes": text})
    return days if found == {days} else 0


def printed(doc: Mapping[str, Any]) -> int:
    """从付款方式与备注原文认；说不准回 0。两处都写了又不一样的也不算。"""
    found = {_only(str(doc.get("payment_method") or "")), _only(_BARE_NET.sub(" ", str(doc.get("notes") or "")))} - {0}
    return found.pop() if len(found) == 1 else 0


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


def for_new_party(fields: Mapping[str, Any], day, due) -> int:
    """新建的对方档该带的账期天数，不该带回 0：票面写明天数，而且与这张单的到期日对得上。只印到期日、月结、人改过到期日的说不准是不是这家的
    约定，不带。``day`` / ``due``：这张赊账单的单据日与到期日（``date``），没有到期日传 ``None``。现购现销由调用方排除。"""
    days = of(fields) if day and due else 0
    return days if days and (due - day).days == days else 0
