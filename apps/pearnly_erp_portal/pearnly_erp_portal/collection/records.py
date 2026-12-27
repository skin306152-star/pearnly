"""网页「销售 → 收款」的取数：列表、合计、下载收款凭证共用一份条件（只读；新建 / 修改 / 删除不在网页上）。

能看收款（``collection.view``）的人看**当前公司**的收款（切换公司同销售记录）：收款员只有自己的，主账号与勾了「看全部记录」的是全部
（`guard.scope_filters`，用户 12-23）；服务端分页（``limit_start`` /
``limit_page_length``）、白名单排序（`access.listing.order_by`）、原生筛选条件（`pearnly_core.desk.list_filters`）。
"""
import frappe
from frappe import _

from pearnly_core.account.names import display_name
from pearnly_core.cc_desktop import jobs
from pearnly_core.desk import list_filters

from pearnly_erp_portal.access import guard, listing
from pearnly_erp_portal.collection import contracts
from pearnly_erp_portal.masters import access, company as companies, document_search, search_rules

DOCTYPE = "ERP Collection"
VIEW = "collection.view"
FIELDS = ("name", "doc_date", "creation", "collector", "source", "customer", "customer_name", "invoice_summary",
          "method_summary", "cash", "transfer", "discount", "total", "voucher_count", "status", "docnum", "reason",
          "confirmed_at", "written_at", "book_label", "job", "withdraw_requested")
# 原生筛选里「等于 / 介于」以外的条件可用的字段（页面 collections.js 的 filter_fields）
CONDITION_FIELDS = ("status", "source", "collector")
CUSTOMER = "ERP Customer"
SORT_FIELDS = {"doc_date": "doc_date", "collector": "collector", "customer_name": "customer_name", "cash": "cash",
               "transfer": "transfer", "discount": "discount", "total": "total", "status": "status",
               "docnum": "docnum", "creation": "creation"}
DEFAULT_ORDER = "doc_date desc, creation desc"


def _by_customer_tax(company, digits) -> list:
    """客户税号含这串数字的收款：收款单只记账本客户编码，先在库里查出这家公司有收款、税号对得上的客户编码（去重、不截断），再作 ``in``。
    不把子查询直接交给 ``get_list``：框架会对它无限取值，把进程的内存吃光（12-22 实验栈）。"""
    collection, customer = frappe.qb.DocType(DOCTYPE), frappe.qb.DocType(CUSTOMER)
    codes = (frappe.qb.from_(collection).inner_join(customer)
             .on((customer.express_code == collection.customer) & (customer[access.OWNER] == collection.company))
             .select(collection.customer).distinct()
             .where((collection.company == company) & (collection.customer != "") & customer.tax_id.like(f"%{digits}%"))).run(pluck=True)
    return [["customer", "in", list(codes)]] if codes else []


def query(params=None):
    guard.require(VIEW)
    params = params or {}
    filters = [["company", "=", companies.active_company()],
               *([field, "=", value] for field, value in guard.scope_filters(DOCTYPE).items())]
    for key in ("status", "source", "collector"):
        value = params.get(key)
        if value:
            filters.append([key, "in" if isinstance(value, list) else "=", value])
    if params.get("date_from"):
        filters.append(["doc_date", ">=", str(frappe.utils.getdate(params["date_from"]))])
    if params.get("date_to"):
        filters.append(["doc_date", "<=", str(frappe.utils.getdate(params["date_to"]))])
    # 录入日期 = 这笔在本系统建的那天（同采购 / 销售 ``date_basis=upload``）；止日算到当天最后一刻
    if params.get("entry_from"):
        filters.append(["creation", ">=", str(frappe.utils.getdate(params["entry_from"]))])
    if params.get("entry_to"):
        filters.append(["creation", "<=", str(frappe.utils.getdate(params["entry_to"])) + " 23:59:59.999999"])
    filters.extend(list_filters.conditions(params.get("conditions"), {
        **{field: field for field in CONDITION_FIELDS}, "doc_date": "doc_date"}))
    or_filters = search_rules.document_filters(DOCTYPE, params.get("q"))
    if search_rules.tax_digits(params.get("q")):
        or_filters += _by_customer_tax(companies.active_company(), search_rules.tax_digits(params.get("q")))
    # 「状态」里结果不明单列一档、失败不含它（`contracts.status_filters`，同状态词的判据）；先换成库里的条件，再看按先后搜不搜得到
    return document_search.searched(DOCTYPE, contracts.status_filters(filters), or_filters,
                                    search_rules.loose_document_filters(DOCTYPE, params.get("q")))


def rows(params=None, *, start=0, limit=20, sort_by=None, sort_order=None):
    filters, or_filters = query(params)
    found = frappe.get_list(DOCTYPE, filters=filters, or_filters=or_filters, fields=list(FIELDS),
                            order_by=listing.order_by(sort_by, sort_order, SORT_FIELDS, DEFAULT_ORDER),
                            limit_start=max(0, int(start or 0)), limit_page_length=max(0, int(limit or 0)))
    names = {}
    for row in found:
        if row.collector not in names:
            names[row.collector] = display_name(row.collector) if row.collector else ""
        row["collector_name"] = names[row.collector]
    # 待写入、此刻在等 Express 关闭（读的时候算，一页一次查完；11-12 约定）：列表悬浮与点开都说现成那句
    queued = [row.job for row in found if row.status == "queued" and row.job]
    waiting = set(jobs.express_wait_many(queued)) if queued else set()
    for row in found:
        row["express_wait"] = bool(row.job and row.job in waiting)
        row.pop("job", None)
        # 正在写时点了撤回、还没了结：状态词「撤回中」（`contracts.status_word`，12-03 NLT #8）
        row["withdrawing"] = bool(row.pop("withdraw_requested", 0)) and row.status in (contracts.QUEUED, contracts.WRITING)
    return found


def total(params=None) -> int:
    filters, or_filters = query(params)
    return list_filters.count(DOCTYPE, filters, or_filters)


def page(params=None, *, start=0, limit=20, sort_by=None, sort_order=None) -> dict:
    return {"items": rows(params, start=start, limit=limit, sort_by=sort_by, sort_order=sort_order),
            "total": total(params),
            # 页头「新建」只给能录收款的人（收款岗位、管理员；服务端 `service.submit_web` 同样判）
            "can_create": guard.has("collection.write"),
            # 当前公司账本是 MR.ERP：「写入结果」那一列的列头说 MR.ERP（页面 collections.js）
            **({"ledger": "mrerp"} if mrerp_books() else {})}


def mrerp_books() -> bool:
    from pearnly_erp_portal.collection import mrerp as ledger

    return bool(ledger.handles(companies.active_company()))


def detail(name) -> dict:
    """点开一笔：抬头、各张发票、各方式与凭证（凭证文件的地址给原件查看器）。"""
    guard.require(VIEW)
    from pearnly_erp_portal.collection import service

    # 不存在的、别家公司的一样按原生「找不到」（11-15 线上：不存在的报「没有权限」；别家的也说找不到，不透露这个编号在不在）
    company = frappe.db.get_value(DOCTYPE, name, "company") if name else None
    if not company or company not in companies.allowed_companies():
        frappe.throw(_("{0} {1} not found").format(_("Collection"), name), frappe.DoesNotExistError)
    view = service.status(name)
    doc = frappe.get_doc(DOCTYPE, name)
    files = {row.voucher for row in doc.payments if row.voucher}
    found = {row.name: row for row in frappe.get_all("File", filters={"name": ["in", list(files) or [""]]},
                                                       fields=["name", "file_name", "file_url"],
                                                       limit_page_length=len(files) or 1)}
    from pearnly_core.originals import registered

    for method in view["methods"]:
        file = found.get(method["voucher"])
        if file is not None and registered.NAME.fullmatch(file.file_name or ""):
            file.file_name = registered.filename(file.name)  # 原件在原件层：给页面原文件名（看器按扩展名分图片 / PDF）
        method["file"] = {"file": file.name, "file_name": file.file_name, "file_url": file.file_url} if file else None
    view["collector_name"] = display_name(doc.collector) if doc.collector else ""
    view["express_wait"] = service.express_waiting(name)
    return view
