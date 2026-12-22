"""票面写的付款方式 / 账期（2026-12-22）：Claude 读出的栏 → 这张票已付（怎么付的）还是赊。Cowork 与 ERP 的 Claude 路线共用。纯函数。

读法本来就把付款信息照票面抄了下来（虚构票样 16 种写法 × 3 遍、金标 / Express 语料都核过），只是散在几栏：现金 / 转账 / 卡在
``payment_method``，到期日在 ``due_date``，「เครดิต 30 วัน」「Net 30」「Payment Terms: CASH」没有专门的栏，写在 ``payment_method`` 或
``notes``。原来 ERP 整栏丢掉、Cowork 只认几个词，老客户的现金票就按记住的赊账写了。这里不改提示词，只把抄下来的字认成结论。

付款方式栏写明「เงินสด」的是现金，备注里的账期不盖它。其余先认账期：写明账期天数（大于 0）、「เครดิต / เงินเชื่อ」→ 赊；票上同时写着
「โอนเงิน」时多半是请客户转账的账户，不是已经付了，除非印了实收金额（税票兼收据、税票与收据钉在一起）。没写、只是付款渠道说明（「ชำระผ่านธนาคาร」）、远期支票的不下结论。
只印了到期日的也不下结论：水电费、账单都印到期日，照它写会盖掉这家记住的「现金」；到期日仍只当预选依据（`write_precheck.preselect`），
有它时「转账 / 刷卡」不算已付。
"""
import re
from datetime import date, timedelta
from typing import Mapping

from pearnly_core.tax_documents import amounts, rules

CREDIT = "credit"
_DAYS = r"(?:วัน|days?\b)"
_NUMBER = r"[eE]?0*([1-9]\d{0,2})"
# 账期天数：前面要有「账期 / 付款条件」的字样，或写成 Net 30 / 30 days net；光有「30 วัน」不算（保修、送货期）。泛称「เงื่อนไข / terms」
# 后面要紧跟天数：「เงื่อนไขการคืนสินค้า ภายใน 7 วัน」（退货期）、「เงื่อนไข: รับประกัน 30 วัน」（保修）不是付款账期
_TERM_DAYS = re.compile(
    r"(?:(?:(?<!บัตร)เครดิต(?!\s*การ์ด)(?:\s*เทอม)?|เครดิท|\bcredit(?!\s*(?:card|note))(?:\s*terms?)?|\bterms?\s+of\s+payment"
    r"|\bpayment\s+(?:terms?|conditions?)|เงื่อนไข(?:การ)?ชำระ(?:เงิน)?|กำหนดชำระ(?:เงิน)?)[^\d\n;|]{0,24}?"
    r"|(?:\bterms?|เงื่อนไข)[\s:：.\-]{0,4})" + _NUMBER + r"\s*" + _DAYS
    + r"|\bnet\s*" + _NUMBER + r"\b(?!\s*[.,]\d)|\b" + _NUMBER + r"\s*days?\s+net\b", re.I)
_ON_CREDIT = re.compile(r"เงินเชื่อ|ขายเชื่อ|(?<!บัตร)เครดิต(?!\s*การ์ด)|\bon\s+credit\b|^\s*credit\s*(?:term|sale)?s?\s*$", re.I)
_LABELLED_CASH = re.compile(
    r"(?:ชำระ(?:เงิน)?(?:โดย|ด้วย)|เงื่อนไข(?:การ)?ชำระ(?:เงิน)?|terms?\s+of\s+payment|payment\s+(?:terms?|method)|paid\s+by)"
    r"\s*[:：]?\s*(?:เงินสด|cash)(?![\w/ ]*(?:/|หรือ|or\b))", re.I)
# 付款方式的字 → 平台的付款方式码（次序即先后；同时写了几种的按第一种）
_METHODS = (("cheque", re.compile(r"เช็ค|เช็ก|\bche(?:que|ck)\b", re.I)),
            ("promptpay", re.compile(r"พร้อมเพย์|prompt\s*_?pay|\bqr\b|คิวอาร์", re.I)),
            ("other", re.compile(r"บัตร(?:เครดิต|เดบิต)|(?:credit|debit)\s*cards?|\bcards?\b|\bvisa\b|master\s*card|\bjcb\b", re.I)),
            ("cash", re.compile(r"เงินสด|^\s*สด\s*$|\bcash\b", re.I)),
            ("transfer", re.compile(r"โอน|\btransfer(?:red)?\b", re.I)))
_NOT_YET = re.compile(r"\bpdc\b|post[- ]?dated|ล่วงหน้า", re.I)  # 远期支票、预付条件：不下结论


def _text(value) -> str:
    return " ".join(str(value or "").split())


def printed(doc: Mapping) -> str:
    """``cash`` / ``transfer`` / ``promptpay`` / ``cheque`` / ``other``（卡）= 票面写明已付；``credit`` = 票面写明赊；没写明回空。
    ``doc`` 是识别标准格式的一张票（``claude_ocr.spec.DOC_FIELDS``）。"""
    method, notes = _text(doc.get("payment_method")), _text(doc.get("notes"))
    code = "" if _NOT_YET.search(method) else next((code for code, words in _METHODS if words.search(method)), "")
    if _TERM_DAYS.search(method) or _ON_CREDIT.search(method):
        return CREDIT
    if code and code != "cash" and any((amounts.money(doc.get(field)) or 0) > 0 for field in ("payment_received", "cash_amount")):
        return code
    if code != "cash" and _TERM_DAYS.search(notes):
        return CREDIT
    if code == "cash" or (not method and _LABELLED_CASH.search(notes)):
        return "cash"
    due, day = _text(doc.get("due_date")), _text(doc.get("date"))
    return "" if due and day and due > day else code


def settled(doc: Mapping, document_type) -> str:
    """:func:`printed`，但收据 / 简易税票上印的账期不算赊：收据在场就是已收，照原来按票种判（`rules.paid_hint`）。"""
    code = printed(doc)
    return "" if code == CREDIT and rules.paid_hint(document_type) is True else code


DUE_MAX_DAYS = 366  # 到期日最远一年：再远多半是年份读错（佛历 / 公历），不下发、照旧用对方档的账期


def days(doc: Mapping) -> int:
    """票面写明的账期天数（「เครดิต 30 วัน」→ 30）；没写回 0。退货期、保修期、送货期不算（同 :func:`printed` 的认法）。"""
    for field in ("payment_method", "notes"):
        found = _TERM_DAYS.search(_text(doc.get(field)))
        if found:
            return int(next(group for group in found.groups() if group))
    return 0


def _date(value):
    try:
        return date.fromisoformat(_text(value)[:10])
    except ValueError:
        return None


def due(doc: Mapping) -> str:
    """票面的到期日（``YYYY-MM-DD``）：印了到期日就是它，只印账期天数的按单据日期加上；都没印、早于单据日期、远过一年回空
    （写账沿用对方档的账期）。"""
    day, printed_due = _date(doc.get("date")), _date(doc.get("due_date"))
    if day is None:
        return ""
    if printed_due is None or not 0 <= (printed_due - day).days <= DUE_MAX_DAYS:
        term = days(doc)
        printed_due = day + timedelta(days=term) if 0 < term <= DUE_MAX_DAYS else None
    return printed_due.isoformat() if printed_due else ""


def is_cash(text) -> bool:
    """付款方式那几个字写的是现金（「สด」「ชำระโดยเงินสด」都算；同时写了支票、转账等先按 :data:`_METHODS` 的次序）。"""
    return next((code for code, words in _METHODS if words.search(_text(text))), "") == "cash"


def method(code, allowed) -> str:
    """付款方式码换成这个入口可选的那几个；没有的（销售没有支票）记「其他」。"""
    return code if code in allowed else "other"
