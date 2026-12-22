"""ERP 的 Claude 识别路线（ADR-022）：本站点选了 Claude 时，采购 / 销售识别都从这里读——整份文件交共用层
``pearnly_core.claude_ocr``（Haiku→Opus），把它的标准格式转成 ERP 原来的「模型原始输出」，再照旧走各自的
``structured`` / ``review`` / ``finish``。不调谷歌（不调 Vision 取原文核对）。"""
import re

from pearnly_core.claude_ocr import client, lines as claude_lines, segments
from pearnly_core.tax_documents import claude_kinds, payment_terms, printed_parties, rules as tax_rules

from pearnly_erp_portal.recognition import dates


# 不是采购 / 销售单据的种类（ERP 提示词口径「is_document：根本不是采购 / 销售单据时为 false」）：报价单、订单、送货单仍算单据。
NOT_DOCUMENTS = {"statement", "vat_report_or_list", "other_non_invoice", "transfer_slip", "withholding_certificate"}


def _num(value):
    return None if value in (None, "") else str(value)


def _branch(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if not digits:
        return "none", None
    return ("head_office", None) if int(digits) == 0 else ("branch", digits.zfill(5))


def _lines(doc, purchase):
    out = []
    for line in doc.get("lines") or []:
        row = {"description": line.get("description"), "qty": _num(line.get("qty")), "unit": line.get("unit"),
               "unit_price": _num(line.get("unit_price")), "amount": _num(line.get("amount")),
               "discount": _num(line.get("discount")), "discount_percent": _num(line.get("discount_percent"))}
        if purchase:
            row.update(item_type=line.get("item_type"), code=line.get("code"), barcode=line.get("barcode"),
                       vat_rate=_num(line.get("vat_rate")))
        out.append({k: v for k, v in row.items() if v not in (None, "")})
    return out


def to_raw(read, doc, label, own_tax=None, own_name=None):
    """标准格式的一张单 → ERP 采购 / 销售提示词要的原始字段（字段名照各自 PROMPT）。"""
    purchase = label.startswith("purchase")
    doc = claude_kinds.with_own_buyer(doc, own_tax)  # 票上印着本公司做买方：买方就是本公司（用户 12-03）
    # 识别后规整（12-14，与 Cowork 同一份）：本方名称用公司主档名称、分店号只认数字、去掉全空明细行
    doc = printed_parties.settle(doc, own_tax, own_name)
    printed = {"subtotal": _num(doc.get("subtotal")), "discount": _num(doc.get("discount")), "vat": _num(doc.get("vat")),
               "total": _num(doc.get("total"))}
    raw = {"doc_no": doc.get("invoice_number"), "doc_date": doc.get("date"), "doc_date_raw": doc.get("date_raw"),
           "buyer_tax_id": doc.get("buyer_tax"), "buyer_name": doc.get("buyer_name"), "discount_total": _num(doc.get("discount")),
           "printed": printed, "lines": _lines(doc, purchase), "is_document": True,
           # 票种换成全平台码（与 Cowork 的 Claude 路线同一张对照）：ERP 按它定抵不抵进项
           "document_type": claude_kinds.document_type(read.get("doc_kind"), doc, own_tax)}
    if tax_rules.is_debit_note(read.get("doc_kind")):
        # 增项通知单：票种码记作税票（管进项抵扣），写账前要认得出它（采购识别拒收，`purchasing.recognition`，12-18）
        raw["debit_note"] = True
    paid = payment_terms.settled(doc, raw["document_type"])
    if paid:
        raw["printed_payment"] = paid  # 票面写明的付款方式 / 账期（12-22，与 Cowork 同一份）：在按对方记住的之前
    # 账期天数从最后定下的单据日期算起（`_structured` 按票面原文换算日期，模型给的年、日读错会改正）
    due = payment_terms.due({**doc, "date": dates.printed(doc.get("date_raw")) or doc.get("date")})
    if due:
        raw["printed_due"] = due  # 票面的到期日 / 账期：赊账写账用它，没有就沿用对方档的账期
    marks = {"customer_no": "" if purchase else doc.get("buyer_customer_no"),
             "branch_text": doc.get("seller_branch_text" if purchase else "buyer_branch_text")}
    marks = {key: str(value).strip()[:80] for key, value in marks.items() if str(value or "").strip()}
    if marks:
        # 票面对方记号（客户编号 / 分店原文，12-14）：同税号几个 Express 档时写账按它问、记（`express_rules.push.choices`）
        raw["party_marks"] = marks
    vat = printed["vat"]
    has_vat = bool(vat and vat not in ("0", "0.00")) or doc.get("price_mode") == "inclusive"
    if purchase:
        kind, number = _branch(doc.get("seller_branch"))
        raw.update(due_date=due or doc.get("due_date"), supplier_name=doc.get("seller_name"), supplier_tax_id=doc.get("seller_tax"),
                   supplier_branch_type=kind, supplier_branch_no=number, supplier_address=doc.get("seller_address"),
                   # 票面分店原文里的名称进「分支机构名称」（主会话 12-14 定，不加新格）
                   supplier_branch_name=printed_parties.branch_name(doc.get("seller_branch_text")) or None,
                   # 不带共用格式的 notes：那一栏没有约束，模型写的是自己的识别说明（英文，「Form title… not transcribed」），
                   # 带过来会显示在 LINE 卡片「备注」、进单据备注，票面没印明细时还会当成那一行的品名（10-24 验收问题 18）
                   currency=doc.get("currency"), has_vat=has_vat, price_mode=doc.get("price_mode"),
                   wht_rate=_num(doc.get("wht_rate")), wht_amount=_num(doc.get("wht_amount")),
                   doc_kind="purchase_order" if read.get("doc_kind") == "purchase_order" else "purchase_invoice")
    else:
        tax = re.sub(r"\D", "", str(doc.get("buyer_tax") or ""))
        buyer_type = "anonymous" if not doc.get("buyer_name") and not tax else (
            "company" if tax.startswith("0") else "person" if tax else "company")
        raw.update(seller_tax_id=doc.get("seller_tax"), buyer_type=buyer_type, buyer_address=doc.get("buyer_address"),
                   buyer_branch=doc.get("buyer_branch"),
                   has_vat=has_vat, vat_rate="7" if has_vat else None, price_includes_vat=doc.get("price_mode") == "inclusive")
    return {k: v for k, v in raw.items() if v is not None}


def read_all(images, *, structured, review, label, finish=None, progress=None, own_tax=None, originals=None, own_name=None):
    """与 ``policy.read_all`` 同样的返回：[(结果, 检查代码, 模型), …]，第一张在前；读不出返回 []。
    ``originals``：附件都在甲骨文（原件层，ADR-024）时只交引用，甲骨文按同样做法转正、渲染，原件不经过生产。"""
    if progress:
        progress(0, 1)
    # 长文件分段读时每段读完报一次真实页数（``claude_ocr.segments``，2026-11-06）
    outcome = (client.read_originals("voucher", originals, own_tax, on_pages=progress) if originals
               else client.read("voucher", images, own_tax, on_pages=progress))
    if progress:
        progress(1, 1)
    if outcome.get("pages_unread"):
        # 长文件按段读到上限还有页没读（``claude_ocr.segments``）：整份拒收、不扣费，不把读到的几张当成全部
        import frappe
        from frappe import _

        frappe.throw(_("This PDF has more than {0} pages").format(outcome["pages_unread"][0] - 1))
    read = outcome.get("read")
    if not read:
        return []
    # 识别用的模型（Haiku 或升级后的 Opus）；收尾的明细补读（``claude_ocr.lines``）不算
    reading = claude_lines.reading_stages(outcome.get("stages"))
    model = reading[-1]["model"] if reading else "claude"
    docs = read.get("documents") or []
    if not docs or read.get("doc_kind") in NOT_DOCUMENTS:
        return [({"not_document": True, "lines": []}, [], model)]
    found = []
    for doc in docs:
        result = structured(to_raw(read, doc, label, own_tax, own_name))
        if result:
            result.pop("additional_documents", None)
            result["claude"] = {"escalated": outcome.get("escalated"), "usd": outcome.get("usd"), "where": outcome.get("where")}
            if doc.get(segments.UNSETTLED):
                # 重读后仍定不下来的栏（{识别栏: 读出的值}）：复核卡按它标出那一格，人改过就不标（`write_precheck.review.check`）
                result[segments.UNSETTLED] = dict(doc[segments.UNSETTLED])
            if finish:
                finish(result)
            found.append((result, review(result), model))
    return found
