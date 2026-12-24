"""流程用例：ERP LINE 进项收单从卡片「编辑」打开网页采购单，票面供应商税号在本公司有两个供应商档（同税号多档，12-14 每批必选、
不预选）——供应商栏留空、必填、光标在这一栏（`integrations.intake.open_for_edit` 的 ``party_several`` →
`entry-choice.js` 的 ``require``）。也给用户看「ERP 网页这一题在哪」的截图（12-14 答应的四入口位置）。

造数据：本公司两条同税号的供应商档（总店、分店 00002，编造）；一张已识别、没挂供应商的 LINE 进项收单（同
`erp_line_edit_other_company` 的造法，单头带供应商税号）。只打开、不提交。cleanup 删收单、停用两条供应商档。
"""
from __future__ import annotations

import base64
import json
import uuid

from erp_lib import JS

TITLE = "ERP LINE 进项收单「编辑」打开：供应商税号有两个档时供应商栏留空、必填、光标在这一栏"
USER = "admin@erp.regression"
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
TAX = "0105561000047"  # 编造


def prepare(lab, manifest):
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    tag = uuid.uuid4().hex[:6]
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})  # 只看页面，不排进账本；格结束还原
    return lab.python(manifest["site"], f"""
import base64, hashlib
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({company!r})
suppliers = []
for name, branch_type, branch_no in (("Flow twin HQ {tag}", "head_office", None), ("Flow twin BR {tag}", "branch", "00002")):
    suppliers.append(frappe.get_doc({{"doctype": "ERP Supplier", "supplier_name": name, "tax_id": {TAX!r}, "branch_type": branch_type,
                                     "branch_no": branch_no, "is_active": 1, "express_company": {company!r}}}).insert(ignore_permissions=True).name)
file = frappe.get_doc({{"doctype": "File", "file_name": "line-twin-{tag}.png", "is_private": 1,
                        "content": base64.b64decode({base64.b64encode(PIXEL).decode()!r})}}).insert(ignore_permissions=True)
result = {{"doc_no": "LINE-TW-{tag}", "doc_date": frappe.utils.nowdate(), "doc_kind": "purchase_invoice", "has_vat": 1,
          "supplier_name": "Flow twin", "supplier_tax_id": {TAX!r},
          "lines": [{{"item_type": "service", "description": "ค่าบริการ {tag}", "qty": 1, "unit_price": 30, "vat_rate": 7}}]}}
doc = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "sent_by": {USER!r},
                       "line_user_id": "U-flow-twin-{tag}", "language": "zh", "media_type": "image", "company": {company!r}, "party": "@doc",
                       "is_paid": 1, "payment_method": "cash", "source_file": file.file_url, "source_file_name": file.name,
                       "file_hash": hashlib.sha256(b"twin-{tag}").hexdigest(), "received_at": frappe.utils.now(),
                       "line_choices": json.dumps({{"lines": [], "warehouse": {warehouse!r}}}),
                       "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
opened = intake.open_for_edit(doc.name)
frappe.db.commit()
form = opened.get("doc") or {{}}
print(json.dumps({{"intake": doc.name, "suppliers": suppliers, "several": bool((form or {{}}).get("party_several")),
                  "company": {company!r}}}, default=str))
""")


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
if {params.get('intake')!r} and frappe.db.exists(intake.DOCTYPE, {params.get('intake')!r}):
    frappe.delete_doc(intake.DOCTYPE, {params.get('intake')!r}, ignore_permissions=True, force=True)
for name in {params.get('suppliers') or []!r}:
    if frappe.db.exists("ERP Supplier", name):
        frappe.db.set_value("ERP Supplier", name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    capture = ("window.__fgs=window.__fgs||[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
               "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};"
               "frappe.ui.FieldGroup.prototype.__cap=1;}")
    return [
        {"name": "编辑打开", "shot": True, "file": "1-supplier", "js": JS + capture + f"""
frappe.set_route('pearnly-purchase', 'line', {json.dumps(params['intake'])});
const form=await until(()=>(window.__fgs||[]).find(f=>f.fields_dict&&f.fields_dict.entry_choice&&f.wrapper
  &&(f.wrapper.jquery?f.wrapper[0]:f.wrapper).isConnected), 30000);
if(!form) return {{error: 'no form'}};
await idle(); await sleep(1500);
const field=form.fields_dict.entry_choice;
const input=field.$input&&field.$input[0];
return {{value: form.get_value('entry_choice')||'', reqd: !!field.df.reqd, label: field.df.label||'',
  focused: !!input && (document.activeElement===input || field.wrapper.contains(document.activeElement)),
  route: frappe.get_route()}};"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown = by.get("编辑打开") or {}
    return [
        {"case": "服务端判出同税号两个供应商档（party_several）", "seen": params.get("several"), "ok": params.get("several") is True},
        {"case": "供应商栏留空、必填、光标在这一栏", "seen": shown,
         "ok": shown.get("value") == "" and shown.get("reqd") is True and shown.get("focused") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []  # 只打开、不提交：库里没有要核的写入（服务端判出多档在 judge 里）
