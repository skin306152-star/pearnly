"""流程用例：正式税票只读到总额，ERP 写账前停下；人在单据的 Express 弹窗点「按无增值税录入」才放行（12-24 D-51）。

造数据：一份编造的读数（不调识别）照真函数整理成采购识别结果，提交成没有税额的采购单，等写账前的核对把它停下。
1. 单据页点「Express」：原因是「税务发票没有税额」，有「按无增值税录入」；点它，弹窗关上；
verify：识别标记里「只读到总额」没了，不再停在这个原因上（之后停不停看账套，与这条无关）。
"""
from __future__ import annotations

import uuid

from desk_list import ACTION, IDLE
from erp_lib import void_documents

TITLE = "ERP 正式税票只读到总额：写账前停下，人点「按无增值税录入」才放行"
HELD = "express.printed_vat_missing"
USER = "purchase@erp.regression"


def prepare(lab, manifest):
    company, tag = manifest["company"], uuid.uuid4().hex[:6]
    return lab.python(manifest["site"], f"""
import time
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry, recognition, suppliers
from pearnly_erp_portal.recognition import checks, claude
frappe.set_user({USER!r})
companies.set_active_company({company!r})
supplier = suppliers.create_supplier(supplier_name="ผู้ขาย {tag}")["name"]
own, day = "0105551234567", frappe.utils.nowdate()
doc = {{"invoice_number": "TOT-{tag}", "date": day, "seller_name": "ผู้ขาย {tag}", "seller_tax": "0105536092641", "buyer_tax": own, "buyer_name": "ผู้ซื้อ",
       "total": "107.00", "lines": [{{"description": "ค่าบริการ", "qty": "1", "unit_price": "107.00", "amount": "107.00"}}]}}
result = recognition._structured(claude.to_raw({{"doc_kind": "tax_invoice", "documents": [doc]}}, doc, "purchase", own))
name = entry.post({{"company": {company!r}, "supplier": supplier, "doc_date": day, "currency": "THB", "fx_rate": 1, "has_vat": 1 if result.get("has_vat") else 0,
    "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 0, "is_paid": 0, "doc_no": "TOT-{tag}",
    "lines": [{{"item_type": "service", "description": "ค่าบริการ", "qty": 1, "unit_price": 107, "vat_rate": 0}}], **checks.marks(result)}},
    request_id="flow-total-{tag}")["name"]
frappe.db.commit()
# 后台进程写账前核对完再记（同 `erp_document_express`）
for _ in range(60):
    frappe.db.rollback()
    row = frappe.db.get_value("Purchase Document", name, ["ledger_state", "ledger_reason", "ledger_job", "vat_amount"], as_dict=True)
    if row.ledger_state != "queued":
        break
    time.sleep(1)
print(json.dumps({{"doc": name, "held": row}}, default=str))
""")


def cleanup(lab, manifest, params):
    if params.get("doc"):
        void_documents(lab, manifest["site"], [params["doc"]])


def steps(params, camera_code=None):
    return [{"name": "按无增值税录入", "shot": True, "js": IDLE + ACTION + "await idle();"
             "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "await action('Express');"
             "const open=()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible');"
             "for(let k=0;k<80&&!open();k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "if(!open()) return {dialog:false};"
             "const reason=cur_dialog.get_value('reason'), field=cur_dialog.fields_dict.without_vat, label=field?.$input?.text().trim()||'';"
             "const want=[__('express.reason.printedVatMissing'), __('express.action.withoutVat')];"
             "field?.$input?.trigger('click');"
             "for(let k=0;k<80&&open();k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "return {dialog:true, reason, label, want, closed:!open()};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "按无增值税录入"), None) or {}
    want = seen.get("want") or [None, None]
    held = params.get("held") or {}
    return [{"case": "写账前停下，单据没有税额", "seen": held,
             "ok": (held.get("ledger_state"), held.get("ledger_reason")) == ("held", HELD) and not held.get("ledger_job") and float(held.get("vat_amount") or 0) == 0},
            {"case": "弹窗写出原因，给出「按无增值税录入」", "seen": seen,
             "ok": bool(seen.get("reason")) and seen.get("reason") == want[0] and bool(seen.get("label")) and seen.get("label") == want[1]},
            {"case": "点了以后弹窗关上", "seen": seen.get("closed"), "ok": seen.get("closed") is True}]


def verify(lab, manifest, params, camera_code=None):
    row = lab.python(manifest["site"], f"""
row = frappe.db.get_value("Purchase Document", {params['doc']!r}, ["ledger_state", "ledger_reason", "ocr_review", "printed_total"], as_dict=True)
print(json.dumps(row, default=str))
""")
    return [{"case": "人确认后标记去掉、不再停在这个原因上，票面合计不变", "saved": row,
             "ok": "vat_unread" not in (row.get("ocr_review") or "") and '"codes"' in (row.get("ocr_review") or "")
             and row.get("ledger_reason") != HELD and float(row.get("printed_total") or 0) == 107}]
