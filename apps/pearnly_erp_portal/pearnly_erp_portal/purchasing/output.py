"""Permission-scoped workbooks and native Frappe PDF purchase vouchers."""
from io import BytesIO

import frappe
from frappe import _

from pearnly_erp_portal.purchasing import access, amounts, records


# Stored enum codes stay stable; workbook cells use the same official business terms as Desk.
ENUM_FIELDS = {"doc_kind", "status", "payment_status", "supplier_branch_type",
               "price_mode", "payment_method", "method", "source", "item_type", "kind", "approval_status"}
ENUM_LABELS = {
    "purchase_invoice": "Purchase Invoice", "expense": "Expense",
    "goods": "Goods", "service": "Service", "tax_invoice": "Tax Invoice",
    "simple_tax_receipt": "Abbreviated Tax Invoice", "receipt": "Receipt",
    "substitute_receipt": "Substitute Receipt", "other": "Other", "head_office": "Head Office",
    "head": "Head Office", "branch": "Branch", "none": "None", "exclusive": "Tax Exclusive",
    "inclusive": "Tax Inclusive", "cash": "Cash", "transfer": "Bank Transfer", "promptpay": "PromptPay",
    "bank": "Bank", "cheque": "Cheque", "draft": "Draft", "submitted": "Submitted", "void": "Voided",
    "unpaid": "Unpaid", "partial": "Partly Paid", "paid": "Paid", "bill": "Invoice",
    "payment_proof": "Payment Receipt", "wht_cert": "Withholding Tax Certificate",
    "web": "Manual", "manual": "Manual", "ocr": "OCR", "line": "LINE",
}


def _cell(record, key):
    value = record.get(key)
    if key in ENUM_FIELDS and value in ENUM_LABELS:
        value = _(ENUM_LABELS[value])
    elif key == "ledger_state" and value:
        # 账本状态同列表 Express 列的状态词（录入中 / 成功 / 失败 / 结果不明，`express.contracts.ledger_word`），不出原码
        from pearnly_erp_portal.express import contracts

        value = _(contracts.ledger_word(value, record.get("ledger_reason")))
    return _value(value)


def _columns(doctype):
    # 单据记的账本（`ledger_target`，评估 2026-11-02 §12 第 6 条）、等账套的记号（`ledger_awaits_set`，D-174）、排上写账的时刻（`ledger_queued_at`）是内部标记，不进导出：导出的列与改列前相同
    return [("name", "ID"), *[(field.fieldname, field.label) for field in frappe.get_meta(doctype).fields
        # 不落库的虚字段（`is_virtual`，如列表「Express 状态」筛选用的 `ledger_word`）没有存的值、表头与真实状态列重名，不进导出
        if field.fieldtype not in ("Section Break", "Column Break", "Tab Break", "HTML", "Button", "Table")
        and not field.get("is_virtual")
        and field.fieldname not in ("request_id", "request_hash", "dedupe_key", "dedupe_ref", "calculation_version",
                                    "department_cleared", "ledger_target", "ledger_awaits_set", "ledger_queued_at")]]


def _value(value):
    # Never let user supplied text become an Excel formula.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def chosen(params=None) -> dict:
    """导出弹窗里的几格（用户 12-27：范围只由弹窗定，不带列表上的搜索与筛选）；选项同列表筛选。"""
    from pearnly_core.exports import choices
    from pearnly_erp_portal.express import contracts

    return choices.chosen(params, {
        "date_from": choices.DATE, "date_to": choices.DATE, "supplier": choices.TEXT, "department": choices.TEXT,
        **{field: choices.options("Purchase Document", field) for field in ("doc_kind", "payment_status", "status")},
        contracts.LEDGER_WORD_FIELD: contracts.FILTER_WORDS})


def export_size(params=None):
    """导出要多少行（`pearnly_core.exports` 据此决定当场给还是排后台）：与导出同一份筛选、同一道权限，数到阈值 + 1 就停。"""
    from pearnly_core.exports import service as exports
    from pearnly_erp_portal.access import guard

    guard.require("purchase.read")
    filters, or_filters, _datefield = records.query(params)
    return len(frappe.get_list("Purchase Document", filters=filters, or_filters=or_filters, fields=["name"],
                               distinct=True, limit_page_length=exports.sync_rows() + 1))


def workbook(params=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from pearnly_erp_portal.masters import document_department, document_export

    selected = records.rows(params, limit=0)
    book = Workbook()
    book.remove(book.active)
    specs = [("Purchase Document", _("Purchase Invoice"), None),
             ("Purchase Line", _("Items"), "lines"),
             ("ERP Purchase Payment", _("Payments"), "payments"),
             ("ERP Purchase Attachment", _("Attachments"), "attachments")]
    sheets = []
    for doctype, title, child in specs:
        sheet = book.create_sheet(title[:31])
        columns = _columns(doctype)
        sheet.append(([_("Purchase Invoice")] if child else []) + [_(label) for key, label in columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "B2" if child else "A2"
        sheets.append((sheet, columns, child))
    departments = document_department.labels(row.get("department") for row in selected)  # 部门一列印「编号 · 名称」，不出档名
    children = {child: doctype for doctype, _title, child in specs if child}
    for doc in document_export.documents("Purchase Document", [row.name for row in selected], children):
        records.derive(doc)
        doc.department = departments.get(doc.get("department")) or ""
        for sheet, columns, child in sheets:
            for record in doc.get(child, []) if child else [doc]:
                sheet.append(([doc.name] if child else []) + [_cell(record, key) for key, label in columns])
    for sheet, columns, child in sheets:
        sheet.auto_filter.ref = sheet.dimensions
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = min(50, max(14,
                max(len(str(cell.value or "")) for cell in column) + 2))
    from pearnly_core.exports import print_setup

    print_setup.fit(book)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def voucher(name, kind):
    """补开收据 / 预扣税凭证：先出 PDF（不写库、不占锁），再在短事务里锁单、挂上。

    挂附件那一步，两张单同时挂会死锁（框架保存子表先按 parent 删旧行，两笔事务各持 `tabERP Purchase Attachment` 的 parent 索引末尾的
    间隙锁、再等对方的插入意向锁，11-08 实验栈实测），所以经共用层 `transaction.conflicts.retried` 撞上 1213 / 1020 整笔回滚、退避重来。
    重来是幂等的：每次重新锁单、重新核状态、先看这份凭证是不是已经挂上（同一份被同时点了两次时，后到的直接拿先挂上的那份）；
    被回滚那次新写到磁盘的文件由框架 File 的回滚回调删掉（`File.on_rollback`），单据号不动。"""
    from pearnly_core.transaction import conflicts

    doc = access.get_document(name, write=True)
    _voucher_allowed(doc, kind)
    existing = _generated(doc, kind)
    if existing:
        return existing
    content = _voucher_pdf(doc, kind)
    frappe.db.commit()  # 到这里只读过：结束读快照，挂附件那笔事务从新快照开始（同 assistant.sessions._fresh_retried）
    return conflicts.retried(_attach_voucher, name, kind, content)


def _voucher_allowed(doc, kind):
    if kind not in ("substitute_receipt", "wht_cert"):
        frappe.throw(_("Invalid value"))
    if doc.status != "submitted":
        frappe.throw(_("Document must be submitted"))
    if kind == "wht_cert" and amounts.money(doc.wht_amount) <= 0:
        frappe.throw(_("Withholding Tax must be greater than zero"))


def _generated(doc, kind):
    row = next((row for row in doc.attachments if row.kind == kind and row.generated), None)
    return {"file": row.file, "file_url": row.file_url} if row else None


def _voucher_pdf(doc, kind):
    from frappe.utils.pdf import get_pdf
    from frappe.www.printview import get_print_style

    # 抬头取**这张单所属的公司**（一租户多公司：单据挂公司，凭证跟着单据走）。
    from pearnly_erp_portal.masters import company as companies
    company = companies.for_document(doc.get("company"))
    body = frappe.render_template("pearnly_erp_portal/purchasing/voucher.html", {
        "doc": doc, "company": company, "kind": kind,
        "print_style": get_print_style(),
    })
    return get_pdf(body)


def _attach_voucher(name, kind, content):
    doc = access.get_document(name, write=True, lock=True)
    _voucher_allowed(doc, kind)  # 出 PDF 的这一两秒里单可能被作废了
    existing = _generated(doc, kind)
    if existing:
        return existing
    file = frappe.get_doc({"doctype": "File", "file_name": f"{doc.name}-{kind}.pdf",
        "is_private": 1, "content": content, "attached_to_doctype": doc.doctype,
        "attached_to_name": doc.name}).insert(ignore_permissions=True)
    doc.append("attachments", {"file": file.name, "file_url": file.file_url, "file_name": file.file_name,
               "kind": kind, "generated": 1})
    doc.flags.purchase_action = True
    doc.save()
    return {"file": file.name, "file_url": file.file_url}
