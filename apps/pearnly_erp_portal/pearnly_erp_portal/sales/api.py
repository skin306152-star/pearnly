"""销售域接口层。业务与权限在服务层，这里只做参数解析。

**只有记录，没有开票**：本仓不做税务发票（用户 2026-09-23），所以没有票面/打印、
没有红冲补开、没有报价转开票。提交（post）一次落定一张销售单并过账出库。
"""

import frappe

from pearnly_erp_portal.sales import entry, records


def _payload(value):
    return frappe.parse_json(value) if isinstance(value, str) else (value or {})


# ── 销售记录 ────────────────────────────────────────────────────────────────


def _fresh(function, *args, **kwargs):
    """同一张单的写入口（11-28 B ②，同作废入口）：先结束请求开头建的读视图（到这里还没写过），再整笔重来地调 ``function``——
    被调的函数第一句就锁单据、之后才读（`access.get_document(lock=True)`），读到的是别人刚提交的最新值；撞上死锁或保存前比对
    整笔回滚重来，用尽回「请稍后重试」。"""
    from pearnly_core.transaction import conflicts

    frappe.db.commit()
    # busy：取号等锁 1205 也整笔重来（锁等待缩到 8 秒、最多 3 次，12-02）；被调的函数只在最后提交一次、出错整笔回滚，请求号防重
    return conflicts.attempt(function, *args, busy=True, **kwargs)


@frappe.whitelist(methods=["POST"])
def api_post_sale(payload, request_id, name=None):
    return _fresh(entry.post, _payload(payload), request_id=request_id, name=name, fresh=True, pick_party=True)


@frappe.whitelist()
def api_sales_records(params=None, start=0, limit=20, sort_by=None, sort_order=None):
    from pearnly_erp_portal.express import waiting

    page = records.page(_payload(params), start=start, limit=limit, sort_by=sort_by, sort_order=sort_order)
    # 这一页里排队中、此刻在等 Express 关闭的销售单多带只读的 ``ledger_waiting``（一次查完；收银行没有账本状态，不问）
    waiting.mark("ERP Sales Document", page["items"])
    return page


@frappe.whitelist()
def api_sales_document(name):
    from pearnly_erp_portal.products import line_memory

    data = records.get(name)
    if data.get("status") == "draft":
        line_memory.mark_doubtful(data)   # 物料早被改写成另一件的行，接着填时空着重新选（D-271）
    return data


@frappe.whitelist()
def api_sales_defaults(doc_date=None):
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.numbering import service as numbering
    from pearnly_core import ocr

    guard.require("sales.read")
    return {"system_no": numbering.preview(direction="sales", on=doc_date),
            "is_paid": 1, "default_vat_rate": 7,  # CC 手工新建销售同一默认（`integrations.intake.SALES_DEFAULT_VAT_RATE`）
            "capabilities": {"ocr": bool(ocr.is_configured() and guard.has("sales.write"))}}


@frappe.whitelist(methods=["POST"])
def api_sales_amounts(payload):
    return entry.preview(_payload(payload))


@frappe.whitelist(methods=["POST"])
def api_cancel_sale(name, reason=None, ledger_voided=None):
    from pearnly_core.transaction import conflicts

    frappe.db.commit()  # 结束请求开头建的读视图（到这里还没写过）：作废在新事务里先锁单据再读（11-28 B ③）
    return conflicts.attempt(entry.cancel, name, reason, ledger_voided)


@frappe.whitelist(methods=["POST"])
def api_sale_payment(name, payload):
    return _fresh(entry.payment, name, **_payload(payload))


@frappe.whitelist(methods=["POST"])
def api_delete_sale_drafts(names):
    return _fresh(entry.delete_drafts, frappe.parse_json(names))


@frappe.whitelist(methods=["POST"])
def api_sale_attachments(name, attachments):
    from pearnly_erp_portal.sales import files

    return _fresh(files.add, name, frappe.parse_json(attachments))


@frappe.whitelist(methods=["POST"])
def api_sale_upload_begin(filename, byte_size, request_key):
    """附件原件直传第一步（统一原件层，``recognition.originals``）。"""
    from pearnly_erp_portal.recognition import originals

    return originals.begin("sales", filename, byte_size, request_key)


@frappe.whitelist(methods=["POST"])
def api_sale_upload_finish(filename, byte_size, request_key):
    from pearnly_erp_portal.recognition import originals

    return originals.finish("sales", filename, byte_size, request_key)


@frappe.whitelist(methods=["POST"])
def api_sale_upload(request_key):
    """经服务器上传一份附件原件（iPhone 照片、站点没配原件层）。"""
    from pearnly_erp_portal.recognition import originals

    return originals.upload("sales", request_key)


@frappe.whitelist(methods=["POST"])
def api_remove_sale_attachment(name, file):
    from pearnly_erp_portal.sales import files

    return _fresh(files.remove, name, file)


@frappe.whitelist(methods=["POST"])
def api_sales_export(params=None):
    """范围只由导出弹窗里的几格定（`output.chosen`）；小的当场回文件，大的排后台、做完推送下载（`pearnly_core.exports`）。"""
    from pearnly_erp_portal.masters import company_export
    from pearnly_erp_portal.sales import output

    return company_export.web(count="pearnly_erp_portal.sales.output.export_size",
                              build="pearnly_erp_portal.sales.output.workbook", args={"params": output.chosen(_payload(params))},
                              refuse_empty=True, filename="sales.xlsx", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@frappe.whitelist(methods=["POST"])
def api_recognise_sales(attachments=None, document_name=None, progress_key=None):
    """排到后台读（`recognition.background`），页面按 ``progress_key`` 问 `api_recognise_progress` 拿进度与结果。"""
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.masters import company
    from pearnly_erp_portal.recognition import background

    guard.require("sales.write")
    return background.start("sales", progress_key, attachments=frappe.parse_json(attachments), document_name=document_name,
                            company=company.active_company())


@frappe.whitelist()
def api_recognise_progress(progress_key=None):
    """本人发起的那次识别：``{state, done, total, result | message}``（`recognition.progress.read`），还没发起是空。"""
    from pearnly_erp_portal.recognition import progress

    return progress.read(progress_key)


@frappe.whitelist()
def api_sale_file_page(file, page=1):
    from pearnly_erp_portal.sales import preview

    return preview.page_image(file, page)
