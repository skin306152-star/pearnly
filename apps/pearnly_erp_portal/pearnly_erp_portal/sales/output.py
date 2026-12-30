"""Permission-scoped workbook for sales records."""
from io import BytesIO

import frappe
from frappe import _

from pearnly_erp_portal.sales import records

DOCTYPE = "ERP Sales Document"

# Stored enum codes stay stable; workbook cells use the same official business terms as Desk.
ENUM_FIELDS = {"doc_kind", "status", "payment_status", "payment_method", "source", "kind",
               "party_type"}
ENUM_LABELS = {
    "receipt": "Receipt", "quotation": "Quotation", "draft": "Draft", "submitted": "Submitted",
    "void": "Voided", "unpaid": "Unpaid", "partial": "Partly Paid", "paid": "Paid",
    "cash": "Cash", "transfer": "Bank Transfer", "promptpay": "PromptPay", "other": "Other",
    "bill": "Document", "payment_proof": "Payment Receipt", "web": "Manual", "manual": "Manual",
    "ocr": "OCR", "line": "LINE", "company": "Company", "person": "Person",
    "foreign": "Foreigner", "anonymous": "Anonymous",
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
        and field.fieldname not in ("request_id", "request_hash", "department_cleared", "ledger_target", "ledger_awaits_set", "ledger_queued_at")]]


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
        "date_from": choices.DATE, "date_to": choices.DATE, "department": choices.TEXT,
        **{field: choices.options("ERP Sales Document", field) for field in ("doc_kind", "payment_status", "source")},
        contracts.LEDGER_WORD_FIELD: contracts.FILTER_WORDS})


def export_size(params=None):
    """导出要多少行（`pearnly_core.exports` 据此决定当场给还是排后台）：与导出同一份取数、同一道权限，数到阈值 + 1 就停。"""
    from pearnly_core.exports import service as exports

    return len(records.rows(params, start=0, limit=exports.sync_rows() + 1))


def workbook(params=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from pearnly_erp_portal.masters import document_department, document_export

    selected = records.rows(params, limit=0)
    # 收银小票（来源=POS）不在 `ERP Sales Document` 里，不能按它的内部名去重读 —— 分开取数，
    # 两张单都落到同一张「销售记录」表里（用户 2026-09-23：POS 记录也是销售记录的一种来源）。
    from pearnly_erp_portal.cashier import sales as cashier_sales

    pos_rows = [row for row in selected if row.get("source") == records.SOURCE_POS]
    book = Workbook()
    book.remove(book.active)
    specs = [("ERP Sales Document", _("Sales Records"), None),
             ("ERP Sales Document Line", _("Items"), "lines"),
             ("ERP Sales Attachment", _("Attachments"), "attachments")]
    sheets = []
    for doctype, title, child in specs:
        sheet = book.create_sheet(title[:31])
        columns = _columns(doctype)
        sheet.append(([_("Sales Records")] if child else []) + [_(label) for key, label in columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "B2" if child else "A2"
        sheets.append((sheet, columns, child))
    departments = document_department.labels(row.get("department") for row in selected)  # 部门一列印「编号 · 名称」，不出档名
    children = {child: doctype for doctype, _title, child in specs if child}
    stored = document_export.documents(DOCTYPE, [row.name for row in selected if row.get("source") != records.SOURCE_POS], children)
    waiting = next(stored, None)  # 收银小票穿插在销售记录中间：两边都照列表的次序走
    for row in selected:
        if row.get("source") == records.SOURCE_POS:
            doc = frappe._dict(row)
        elif waiting is not None and waiting.name == row.name:
            doc, waiting = waiting, next(stored, None)
        else:
            continue  # 取的途中没了
        doc.department = departments.get(doc.get("department")) or ""
        for sheet, columns, child in sheets:
            if child and row.get("source") == records.SOURCE_POS:
                # 收银明细在 `ERP Sale Line` 上，字段名与销售明细基本同名，直接映射。
                continue
            for record in doc.get(child, []) if child else [doc]:
                sheet.append(([doc.name] if child else []) + [_cell(record, key) for key, label in columns])
    if pos_rows:
        # 收银小票的明细单独补进「Items」表（它挂在 `ERP Sale` 上，不在销售明细表里）。
        items_sheet, items_columns, _child = sheets[1]
        for record in cashier_sales.pos_export_lines([row["pos_name"] for row in pos_rows]):
            items_sheet.append([record.get("parent")] + [_cell(record, key) for key, _label in items_columns])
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
