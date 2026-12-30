"""网页识别来的票的付款一栏（用户 12-23「网页空着选了才能提交」）：票面写明、这家记过、销售收据按现销的照它带出；都没有的空着，选了才能提交，
选的按对方记住。判法与 CC / 代录同一处（`express.operator.settled_payment`），网页采购、销售两张表单与从待提交记录打开的编辑页共用。手工新建的单不经这里，
照旧默认「已付、现金」。"""
import frappe
from frappe import _

ASK = "payment_ask"  # 还要人选付款的标记，值是这个对方的归类键（选了按它记住）
FROM_FILE = ("ocr", "line", "cc")  # 单据来源：由文件识别出来的


def web_fields(company, direction, result) -> dict:
    """识别结果 → 表单的付款字段；没有依据的回 ``{payment_ask}``。"""
    from pearnly_erp_portal.express import operator

    value = operator.settled_payment(company, direction, result)
    return operator.payment_values(direction, value) if value else {ASK: operator.payment_subject(direction, result)}


def require(payload) -> None:
    """服务端拦：由文件识别来的、或还带着「要选」标记的，付款状态没选不收；标着「要选」的选了已付还要有付款方式（不再替人补「现金」）。"""
    from pearnly_erp_portal.express import operator

    unchosen = payload.get("is_paid") in (None, "")
    asked = bool(payload.get(ASK))
    paid = not unchosen and str(payload["is_paid"]).lower() not in ("0", "false")
    if unchosen and (asked or payload.get("source") in FROM_FILE) or asked and paid and not payload.get("payment_method"):
        frappe.throw(_(operator.NO_PAYMENT_TEXT))


def remember(company, direction, payload, label="", day=None) -> None:
    """人在「要选」的那一栏选了的按对方记在这张单（``day`` 单据日期）要写的那本账套名下，下一张不再问（同 CC 卡上答的）；没读到客户的税票只管这一张。"""
    from pearnly_erp_portal.express import book_match, choices, operator

    subject = str(payload.get(ASK) or "")
    if not subject.startswith(f"{operator.INTAKE_PAY}{direction}|") or len(subject) > 140 or operator.UNREAD_CUSTOMER in subject:
        return
    paid = str(payload.get("is_paid")).lower() not in ("0", "false")
    choices.remember(company, operator.PAYMENT_KIND, subject, str(payload.get("payment_method") or "") if paid else operator.UNPAID, label,
                     book=book_match.answer_key(company, day))
