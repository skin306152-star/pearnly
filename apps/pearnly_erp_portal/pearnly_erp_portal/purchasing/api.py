"""采购域接口层。业务与权限在 services，这里只做参数解析。"""

import frappe

from pearnly_erp_portal.purchasing import service, settings, suppliers


def _payload(value):
    return frappe.parse_json(value) if isinstance(value, str) else (value or {})


def _fresh(function, *args, **kwargs):
    """同一张单的写入口（11-28 B ②，同作废入口）：先结束请求开头建的读视图（到这里还没写过），再整笔重来地调 ``function``——
    被调的函数第一句就锁单据、之后才读（`access.get_document(lock=True)`），读到的是别人刚提交的最新值；撞上死锁或保存前比对
    整笔回滚重来，用尽回「请稍后重试」。"""
    from pearnly_core.transaction import conflicts

    frappe.db.commit()
    # busy：取号等锁 1205 也整笔重来（锁等待缩到 8 秒、最多 3 次，12-02）；被调的函数只在最后提交一次、出错整笔回滚，请求号防重
    return conflicts.attempt(function, *args, busy=True, **kwargs)


@frappe.whitelist(methods=["POST"])
def api_post_purchase(payload, request_id, name=None, amended_from=None, ledger_voided=None):
    from pearnly_erp_portal.purchasing import entry

    return _fresh(entry.post, _payload(payload), request_id=request_id, name=name, amended_from=amended_from, fresh=True,
                  pick_party=True, ledger_voided=ledger_voided)


@frappe.whitelist()
def api_purchase_records(params=None, start=0, limit=20, sort_by=None, sort_order=None):
    from pearnly_erp_portal.express import waiting
    from pearnly_erp_portal.purchasing import records

    # 这一页里排队中、此刻在等 Express 关闭的单多带只读的 ``ledger_waiting``（一次查完；导出不走这里）
    return {"items": waiting.mark("Purchase Document", records.rows(_payload(params), start=start, limit=limit,
                                                                    sort_by=sort_by, sort_order=sort_order)),
            **records.overview(_payload(params))}


@frappe.whitelist()
def api_purchase_document(name):
    from pearnly_erp_portal.purchasing import records

    return _to_change(records.get(name))


def _to_change(data):
    """还能接着改的（草稿、「修改」的原单）：物料早被改写成另一件的行，表单上空着重新选（D-271）。"""
    from pearnly_erp_portal.products import line_memory

    if data.get("status") in ("draft", "submitted"):
        line_memory.mark_doubtful(data)
    return data


@frappe.whitelist()
def api_purchase_defaults(doc_date=None):
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.numbering import service as numbering
    from pearnly_erp_portal.purchasing import records
    from pearnly_core import ocr

    guard.require("purchase.read")
    return {"system_no": numbering.preview(direction="purchase", on=doc_date),
            "is_paid": 1, "update_stock": 1, "auto_create_product": 1,
            "categories": records.categories(), "settings": settings.read_settings(),
            "capabilities": {"ocr": bool(ocr.is_configured() and guard.has("purchase.write"))}}


@frappe.whitelist(methods=["POST"])
def api_purchase_amounts(payload):
    from pearnly_erp_portal.purchasing import entry

    return entry.preview(_payload(payload))


@frappe.whitelist(methods=["POST"])
def api_cancel_purchase(name, reason=None, ledger_voided=None):
    from pearnly_erp_portal.purchasing import entry
    from pearnly_core.transaction import conflicts

    frappe.db.commit()  # 结束请求开头建的读视图（到这里还没写过）：作废在新事务里先锁单据再读
    return conflicts.attempt(entry.cancel, name, reason, ledger_voided)


@frappe.whitelist(methods=["POST"])
def api_purchase_payment(name, payload):
    from pearnly_erp_portal.purchasing import entry

    return _fresh(entry.payment, name, **_payload(payload))


@frappe.whitelist(methods=["POST"])
def api_delete_purchase_drafts(names):
    from pearnly_erp_portal.purchasing import entry

    return _fresh(entry.delete_drafts, frappe.parse_json(names))


@frappe.whitelist(methods=["POST"])
def api_purchase_attachments(name, attachments):
    from pearnly_erp_portal.purchasing import files

    return _fresh(files.add, name, frappe.parse_json(attachments))


@frappe.whitelist(methods=["POST"])
def api_purchase_upload_begin(filename, byte_size, request_key):
    """附件原件直传第一步（统一原件层，``recognition.originals``）。"""
    from pearnly_erp_portal.recognition import originals

    return originals.begin("purchase", filename, byte_size, request_key)


@frappe.whitelist(methods=["POST"])
def api_purchase_upload_finish(filename, byte_size, request_key):
    from pearnly_erp_portal.recognition import originals

    return originals.finish("purchase", filename, byte_size, request_key)


@frappe.whitelist(methods=["POST"])
def api_purchase_upload(request_key):
    """经服务器上传一份附件原件（iPhone 照片、站点没配原件层）。"""
    from pearnly_erp_portal.recognition import originals

    return originals.upload("purchase", request_key)


@frappe.whitelist(methods=["POST"])
def api_remove_purchase_attachment(name, file):
    from pearnly_erp_portal.purchasing import files

    return _fresh(files.remove, name, file)


@frappe.whitelist(methods=["POST"])
def api_purchase_export(params=None):
    """范围只由导出弹窗里的几格定（`output.chosen`）；小的当场回文件，大的排后台、做完推送下载（`pearnly_core.exports`）。"""
    from pearnly_erp_portal.masters import company_export
    from pearnly_erp_portal.purchasing import output

    return company_export.web(count="pearnly_erp_portal.purchasing.output.export_size",
                              build="pearnly_erp_portal.purchasing.output.workbook", args={"params": output.chosen(_payload(params))},
                              refuse_empty=True, filename="purchase.xlsx", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@frappe.whitelist(methods=["POST"])
def api_purchase_voucher(name, kind):
    from pearnly_erp_portal.purchasing import output

    return output.voucher(name, kind)


@frappe.whitelist(methods=["POST"])
def api_recognise_purchase(attachments=None, document_name=None, progress_key=None):
    """排到后台读（`recognition.background`），页面按 ``progress_key`` 问 `api_recognise_progress` 拿进度与结果。"""
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.masters import company
    from pearnly_erp_portal.recognition import background

    guard.require("purchase.write")
    return background.start("purchase", progress_key, attachments=frappe.parse_json(attachments),
                            document_name=document_name, company=company.active_company())


@frappe.whitelist()
def api_recognise_progress(progress_key=None):
    """本人发起的那次识别：``{state, done, total, result | message}``（`recognition.progress.read`），还没发起是空。"""
    from pearnly_erp_portal.recognition import progress

    return progress.read(progress_key)


@frappe.whitelist()
def api_purchase_file_page(file, page=1):
    from pearnly_erp_portal.purchasing import preview

    return preview.page_image(file, page)


def _clean(kwargs):
    kwargs.pop("cmd", None)
    return kwargs


def _json_args(kwargs, *names):
    for name in names:
        if isinstance(kwargs.get(name), str):
            kwargs[name] = frappe.parse_json(kwargs[name])
    return kwargs


# ── 采购记录 ────────────────────────────────────────────────────────────────


@frappe.whitelist(methods=["POST"])
def api_create_purchase(**kwargs):
    _json_args(kwargs, "lines")
    return service.create_purchase(**_clean(kwargs))


@frappe.whitelist()
def api_list_purchases(**kwargs):
    return service.list_purchases(**_clean(kwargs))


@frappe.whitelist()
def api_purchase_total(**kwargs):
    return service.purchase_total(**_clean(kwargs))


@frappe.whitelist()
def api_get_purchase(**kwargs):
    kwargs = _clean(kwargs)
    return service.get_purchase(kwargs.get("name"))


@frappe.whitelist(methods=["POST"])
def api_update_purchase(**kwargs):
    _json_args(kwargs, "lines")
    kwargs = _clean(kwargs)
    name = kwargs.pop("name", None)
    return service.update_purchase(name, **kwargs)


@frappe.whitelist(methods=["POST"])
def api_submit_purchase(**kwargs):
    kwargs = _clean(kwargs)
    return service.set_status(kwargs.pop("name", None), "submitted",
                              receive_stock=kwargs.get("receive_stock"))


@frappe.whitelist(methods=["POST"])
def api_void_purchase(**kwargs):
    from pearnly_core.transaction import conflicts

    kwargs = _clean(kwargs)
    frappe.db.commit()  # 同 :func:`api_cancel_purchase`（11-28 B ③）
    return conflicts.attempt(service.set_status, kwargs.pop("name", None), "void", reason=kwargs.get("reason"),
                             ledger_voided=kwargs.get("ledger_voided"))


@frappe.whitelist(methods=["POST"])
def api_pay_purchase(**kwargs):
    kwargs = _clean(kwargs)
    return _fresh(service.pay, kwargs.pop("name", None), **kwargs)


@frappe.whitelist(methods=["POST"])
def api_set_payment_status(**kwargs):
    kwargs = _clean(kwargs)
    return _fresh(service.set_payment_status, kwargs.pop("name", None), kwargs.get("status"))


@frappe.whitelist()
def api_summary(**kwargs):
    return service.summary(**_clean(kwargs))


# ── 供应商 ──────────────────────────────────────────────────────────────────


@frappe.whitelist()
def api_list_suppliers(**kwargs):
    return suppliers.list_suppliers(**_clean(kwargs))


@frappe.whitelist()
def api_count_suppliers(**kwargs):
    return suppliers.count_suppliers(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_create_supplier(**kwargs):
    return suppliers.create_supplier(**_clean(kwargs))


@frappe.whitelist(methods=["POST"])
def api_update_supplier(**kwargs):
    kwargs = _clean(kwargs)
    return suppliers.update_supplier(kwargs.pop("name", None), **kwargs)
