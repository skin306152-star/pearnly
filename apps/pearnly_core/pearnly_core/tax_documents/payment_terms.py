"""票面写的付款方式 / 账期（2026-12-22）：Claude 读出的栏 → 这张票已付（怎么付的）还是赊。Cowork 与 ERP 的 Claude 路线共用。纯函数。

读法本来就把付款信息照票面抄了下来（虚构票样 16 种写法 × 3 遍、金标 / Express 语料都核过），只是散在几栏：现金 / 转账 / 卡在
``payment_method``，到期日在 ``due_date``，「เครดิต 30 วัน」「Net 30」「Payment Terms: CASH」没有专门的栏，写在 ``payment_method`` 或
``notes``。原来 ERP 整栏丢掉、Cowork 只认几个词，老客户的现金票就按记住的赊账写了。这里不改提示词，只把抄下来的字认成结论。

付款方式栏写明「เงินสด」的是现金，备注里的账期不盖它。其余先认账期：写明账期天数（大于 0）、「เครดิต / เงินเชื่อ」→ 赊；票上同时写着
「โอนเงิน」时多半是请客户转账的账户，不是已经付了，除非印了实收金额（税票兼收据、税票与收据钉在一起）。没写、只是付款渠道说明（「ชำระผ่านธนาคาร」）、远期支票的不下结论。
只印了到期日的也不下结论：水电费、账单都印到期日，照它写会盖掉这家记住的「现金」；到期日仍只当预选依据（`write_precheck.preselect`），
有它时「转账 / 刷卡」不算已付。

12-23 起付款方式栏全平台只有这一份认法（`express_rules.push.payment` 也用它，原来那份只看「包含」：「unpaid」「不是现金」、没勾的框都当成已付）。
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
_CARD = re.compile(r"บัตร(?:เครดิต|เดบิต)|(?:credit|debit)\s*cards?|\bcards?\b|\bvisa\b|\bmaster(?:\s*card)?\b|\bjcb\b", re.I)
_METHODS = (("cheque", re.compile(r"เช็ค|เช็ก|\bche(?:que|ck)\b", re.I)),
            ("promptpay", re.compile(r"พร้อมเพย์|prompt\s*_?pay|\bqr\b|คิวอาร์", re.I)),
            ("other", _CARD),
            ("cash", re.compile(r"เงินสด|^\s*สด\s*$|\bcash\b", re.I)),
            ("transfer", re.compile(r"โอน|\btransfer(?:red)?\b", re.I)),
            ("other", re.compile(r"^\s*paid\b|จ่ายแล้ว|(?:ชำระ|รับ)(?:เงิน)?แล้ว", re.I)))  # 只写「已付」，没写怎么付的
_NOT_YET = re.compile(r"\bpdc\b|post[- ]?dated|ล่วงหน้า", re.I)  # 远期支票、预付条件：不下结论


# 勾选框（12-23）：票面印「☐ เงินสด ☑ โอนเงิน」时读法会把整排抄下来；只有勾上的那几个算票面写明的，一个都没勾 = 没写
_TICKED, _EMPTY = r"[☑☒✓✔■◼◉●]|[\[(]\s*[xX/✓✔√]\s*[\])]", r"[□☐◻▢❑❏○]|\[\s*\]|\(\s*\)"
_BOX = re.compile(f"(?P<on>{_TICKED})|(?P<off>{_EMPTY})")
# 写明还没付
_UNPAID = re.compile(r"\bun-?paid\b|\bnot\s+(?:yet\s+)?(?:been\s+)?paid\b|ยังไม่(?:ได้)?\s*(?:ชำระ|จ่าย|รับ(?:ชำระ)?เงิน)|ไม่ได้\s*(?:ชำระ|จ่าย)"
                     r"|ค้าง\s*(?:ชำระ|จ่าย|รับ)", re.I)
# 写明「不是现金」：只排除这一种，不推成赊
_NOT_THIS = re.compile(r"(?:ไม่ใช่|มิใช่|ไม่รับ|\bnot\b|\bnon\b-?)\s*(?:(?:by|in|a)\b|โดย|ด้วย|เป็น)?\s*"
                       r"(?:เงินสด|สด|เงินโอน|โอน(?:เงิน)?|เช็ค|เช็ก|(?:บัตร)?เครดิต|(?:cash|(?:bank\s+)?transfer|che(?:que|ck)|credit(?:\s*card)?|card)\b)", re.I)
# 请对方怎么付（「โปรดจ่ายเช็คในนามบริษัท」）、货到付款：是付款说明，不是已经付了
_ASKS = re.compile(r"(?:โปรด|กรุณา|\bplease\b)\s*(?:สั่ง)?\s*(?:จ่าย|ชำระ|โอน|(?:pay|remit|transfer|make)\b)|\bcash\s+on\s+delivery\b|\bc\.?o\.?d\b"
                   r"|เก็บเงินปลายทาง", re.I)
_CASH_DISCOUNT = re.compile(r"\bcash\s+discount\b|\bdiscount\s+(?:for\s+)?cash\b|ส่วนลด\s*เงินสด", re.I)


def _text(value) -> str:
    return " ".join(str(value or "").split())


def ticked(text) -> str:
    """去掉没勾的选项：印着勾选框的只留勾上的那几个（框在字前或字后都认）；没有勾选框的原样。一个都没勾回空。"""
    text = _text(text)
    marks = list(_BOX.finditer(text))
    if not marks:
        return text
    after = marks[0].start() > 0 and marks[-1].end() == len(text)  # 「เงินสด ☑ โอน ☐」：框在字后
    edges = [0, *(mark.end() for mark in marks)] if after else [*(mark.start() for mark in marks), len(text)]
    return " / ".join(part for mark, first, last in zip(marks, edges, edges[1:]) if mark["on"]
                      for part in [_BOX.sub("", text[first:last]).strip(" ,/;|:：")] if part)


def written(text) -> str:
    """付款方式一栏里真正写明的那部分：没勾的框、「不是现金」、现金折扣去掉。"""
    return _CASH_DISCOUNT.sub(" ", _NOT_THIS.sub(" ", ticked(text))).strip()


def _code(text) -> str:
    return next((code for code, words in _METHODS if words.search(text)), "")


def _on_credit(text) -> bool:
    return bool(_TERM_DAYS.search(text) or _ON_CREDIT.search(text))


def unclear(doc: Mapping, document_type="") -> bool:
    """付款方式栏写了字、却定不出已付还是赊（渠道说明、「不是现金」、现金与赊都写了、收据上印着账期或未付……）。没写回 False。"""
    return bool(_text(doc.get("payment_method"))) and not settled(doc, document_type)


def contradicts(doc: Mapping, document_type) -> bool:
    """收据 / 简易税票（在场就是已收）上却印着「未付」：票种那条推断也不能用。"""
    return rules.paid_hint(document_type) is True and bool(_UNPAID.search(ticked(doc.get("payment_method"))))


def printed(doc: Mapping) -> str:
    """``cash`` / ``transfer`` / ``promptpay`` / ``cheque`` / ``other``（卡）= 票面写明已付；``credit`` = 票面写明赊；没写明回空。
    ``doc`` 是识别标准格式的一张票（``claude_ocr.spec.DOC_FIELDS``）。"""
    raw, notes = ticked(doc.get("payment_method")), _text(doc.get("notes"))
    method = written(raw)
    if _UNPAID.search(raw):
        return CREDIT
    code = "" if _NOT_YET.search(method) or _ASKS.search(method) else _code(method)
    if _on_credit(method):
        return "" if code == "cash" else CREDIT  # 现金与赊都写着、又没勾选框分得出：不下结论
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
    return _code(written(text)) == "cash"


def on_credit(doc: Mapping) -> bool:
    """票面有赊账迹象：付款方式栏定出是赊、写了账期天数、到期日晚于单据日。只用来判「这是不是散客」，不定现 / 赊。"""
    due_on, day = _date(doc.get("due_date")), _date(doc.get("date"))
    return printed(doc) == CREDIT or days(doc) > 0 or bool(due_on and day and due_on > day)


def is_card(text) -> bool:
    """付款方式那几个字写的是刷卡。"""
    text = written(text)
    return _code(text) == "other" and bool(_CARD.search(text))


def paid_with(doc: Mapping) -> str:
    """已经知道付过了的票，付款方式栏写的是怎么付的：``transfer`` / ``promptpay`` / ``cheque`` / ``card`` / ``cash``；没写、写的是没付或账期、
    认不出回空。和 :func:`printed` 不同：不拿到期日反过来怀疑付没付（收据也印到期日）。"""
    raw = ticked(doc.get("payment_method"))
    text = written(raw)
    if _UNPAID.search(raw) or _NOT_YET.search(text) or _ASKS.search(text) or _on_credit(text):
        return ""
    code = _code(text)
    return ("card" if is_card(raw) else "") if code == "other" else code


def method(code, allowed) -> str:
    """付款方式码换成这个入口可选的那几个；没有的（销售没有支票）记「其他」。"""
    return code if code in allowed else "other"
