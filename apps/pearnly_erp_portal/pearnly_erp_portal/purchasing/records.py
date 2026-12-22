"""One permission-aware query for purchase lists, totals and exports."""
from decimal import Decimal

import frappe
from frappe import _

from pearnly_core.desk import list_filters
from pearnly_erp_portal.access import guard, listing
from pearnly_erp_portal.express import contracts as express_contracts
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.masters import document_department
from pearnly_erp_portal.purchasing import access, amounts

FIELDS = ("name", "system_no", "doc_no", "doc_date", "creation", "supplier", "supplier_name",
          "summary", "doc_kind", "department", "source", "status", "payment_status", "currency",
          "fx_rate", "grand_total", "vat_amount", "wht_amount", "net_payable", "paid_amount", "stock_posted_at",
          "ledger_state", "ledger_docnum", "ledger_reason")


def query(params=None):
    params = params or {}
    filters = [[key, "=", value] for key, value in guard.scope_filters("Purchase Document").items()]
    # 一租户多公司：导出与列表都只看当前公司（切换公司改的是用户默认值里的 company）。
    filters.append(["company", "=", companies.active_company()])
    for key in ("status", "supplier", "payment_status", "doc_kind", "department"):
        value = params.get(key)
        if value:
            filters.append([key, "in" if isinstance(value, list) else "=", value])
    if params.get("group") == "expense":
        filters.append(["doc_kind", "=", "expense"])
    elif params.get("group") == "purchase":
        filters.append(["doc_kind", "!=", "expense"])
    elif params.get("group") == "unpaid":
        filters.extend([["payment_status", "!=", "paid"], ["status", "!=", "void"]])
    datefield = "creation" if params.get("date_basis") == "upload" else "doc_date"
    if params.get("month"):
        month_start = frappe.utils.getdate(str(params["month"]) + "-01")
        filters.extend([[datefield, ">=", str(month_start)],
                        [datefield, "<", str(frappe.utils.add_months(month_start, 1))]])
    if params.get("date_from"):
        filters.append([datefield, ">=", str(frappe.utils.getdate(params["date_from"]))])
    if params.get("date_to"):
        end = str(frappe.utils.getdate(params["date_to"])) + (" 23:59:59.999999" if datefield == "creation" else "")
        filters.append([datefield, "<=", end])
    if params.get("category"):
        filters.append(["Purchase Line", "category", "in", params["category"]])
    # 原生筛选里「等于 / 介于」以外的条件（页面 purchase.js 的 filter_fields）
    filters.extend(list_filters.conditions(params.get("conditions"), {
        "doc_kind": "doc_kind", "payment_status": "payment_status", "status": "status",
        "supplier": {"column": "supplier", "link": ("ERP Supplier", "supplier_name")},
        "department": document_department.FILTER,
        "doc_date": datefield}))
    text = str(params.get("q") or "").strip()
    # 「Express 状态」按状态词筛（结果不明单列一档；同格子的 `express.contracts.ledger_word`，服务端换成原生嵌套条件）
    filters = express_contracts.with_ledger_words(filters, express_contracts.ledger_word_filter(
        params.get(express_contracts.LEDGER_WORD_FIELD), params.get("conditions"))[0])
    or_filters = [[field, "like", "%" + text + "%"] for field in
                  ("supplier_name", "doc_no", "system_no", "summary")] if text else None
    return filters, or_filters, datefield


# 列头排序白名单（列表那一层的列名 → 能排的库字段）。日期那一列点的是 `doc_date`，
# 但"按上传时间"那档的默认顺序用的是 `creation`，所以默认顺序由 `query()` 给的 datefield 决定。
SORT_FIELDS = {
    "system_no": "system_no", "doc_no": "doc_no", "doc_date": "doc_date",
    "supplier_name": "supplier_name", "grand_total": "grand_total",
    "doc_kind": "doc_kind", "payment_status": "payment_status", "status": "status",
    "creation": "creation",
}


def rows(params=None, *, start=0, limit=20, sort_by=None, sort_order=None):
    guard.require("purchase.read")
    filters, or_filters, datefield = query(params)
    result = frappe.get_list("Purchase Document", filters=filters, or_filters=or_filters,
        fields=list(FIELDS), distinct=True,
        order_by=listing.order_by(sort_by, sort_order, SORT_FIELDS, f"{datefield} desc, creation desc"),
        limit_start=max(0, int(start)), limit_page_length=max(0, int(limit)))
    # 这一页的附件数、分类名一次查回（原来每行 3 次查询，2026-10-25 排查）
    names = [row.name for row in result]
    attachments, categories = {}, {}
    if names:
        for item in frappe.get_all("ERP Purchase Attachment", filters={"parent": ["in", names]},  # bounded: 这一页的单据
                                   fields=["parent", {"COUNT": "name", "as": "n"}], group_by="parent", order_by=""):
            attachments[item.parent] = item.n
        for line in frappe.get_all("Purchase Line", filters={"parent": ["in", names]},  # bounded: 这一页的单据
                                   fields=["parent", "category"], order_by="idx asc"):
            if line.category:
                categories.setdefault(line.parent, {})[line.category] = None
    labels = dict(frappe.get_all("ERP Purchase Category",  # bounded: 这一页用到的分类
        filters={"name": ["in", sorted({key for keys in categories.values() for key in keys}) or [""]]},
        fields=["name", "category_name"], as_list=True))
    for row in result:
        row["attachment_count"] = int(attachments.get(row.name) or 0)
        row["categories"] = ", ".join(filter(None, [labels.get(key) for key in categories.get(row.name, {})]))
    return document_department.attach_names(result)


# 合计只用这几列。原来借 `rows(limit=0)` 取全部行，每行还另查附件数和分类（3 次查询 × 全部单据），每翻一页都跑一遍
# （2026-10-25 排查）；合计按行舍入再累加，口径不能换成数据库求和，所以仍逐行算，但只取这几列、不做逐行附加查询。
SUMMARY_FIELDS = ("name", "creation", "doc_date", "status", "fx_rate", "doc_kind", "grand_total", "vat_amount",
                  "net_payable", "paid_amount", "supplier", "supplier_name")


def overview(params=None):
    guard.require("purchase.read")
    filters, or_filters, _datefield = query(params)
    data = frappe.get_list("Purchase Document", filters=filters, or_filters=or_filters, fields=list(SUMMARY_FIELDS),
                           distinct=True, limit_page_length=0)
    total = {key: Decimal(0) for key in ("purchase_total", "expense_total", "vat_creditable", "unpaid_total")}
    counts = {"purchase_count": 0, "expense_count": 0}
    suppliers = set()
    months = {}
    for row in data:
        basis = row.creation if (params or {}).get("date_basis") == "upload" else row.doc_date
        month = str(basis)[:7]
        months.setdefault(month, {"month": month, "count": 0, "draft_count": 0, "amount": Decimal(0)})
        months[month]["count"] += 1
        months[month]["draft_count"] += int(row.status == "draft")
        if row.status != "submitted":
            continue
        rate = amounts.decimal(row.fx_rate or 1)
        kind = "expense" if row.doc_kind == "expense" else "purchase"
        total[kind + "_total"] += amounts.money(amounts.decimal(row.grand_total) * rate)
        counts[kind + "_count"] += 1
        total["vat_creditable"] += amounts.money(amounts.decimal(row.vat_amount) * rate)
        outstanding = amounts.money((amounts.decimal(row.net_payable) - amounts.decimal(row.paid_amount)) * rate)
        total["unpaid_total"] += outstanding
        if outstanding > 0:
            suppliers.add(row.supplier or row.supplier_name)
        months[month]["amount"] += amounts.money(amounts.decimal(row.grand_total) * rate)
    return {"total": len(data), **{k: str(v) for k, v in total.items()}, **counts,
            "unpaid_suppliers": len(suppliers), "months": [dict(v, amount=str(v["amount"])) for v in months.values()]}


def get(name):
    doc = access.get_document(name)
    data = doc.as_dict()
    # These three controls did not exist on version-one records. Derive historical
    # facts instead of displaying the new-document defaults added by the schema.
    if doc.calculation_version == 1:
        data.update(is_paid=int(doc.payment_status == "paid"),
                    update_stock=int(bool(doc.stock_posted_at)), auto_create_product=0)
    return data


def categories():
    guard.require("purchase.read")
    return frappe.get_list("ERP Purchase Category", fields=["name", "category_name", "parent_category", "is_active"],
                           order_by="sort_order, category_name", limit_page_length=0)


def category(name, parent_category=None):
    guard.require("purchase.write")
    if parent_category:
        parent = frappe.get_doc("ERP Purchase Category", parent_category)
        parent.check_permission("read")
        if parent.parent_category:
            frappe.throw(_("Invalid value"))
    doc = frappe.get_doc({"doctype": "ERP Purchase Category", "category_name": name,
                          "parent_category": parent_category, "is_active": 1}).insert()
    return {"name": doc.name}
