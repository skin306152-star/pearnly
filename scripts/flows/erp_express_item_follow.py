"""流程用例：ERP 单据的 Express 弹窗，物料选「新建」当场补出存货科目组，同一个弹窗一起存、不再弹第二个（12-22 W8）。

原来：单据页弹窗先只问物料，存了以后再弹一个问存货科目组。改后物料一选就把暂答交服务端再收一遍（`express.api.document_express` 的
``picked``、共用排法 `choice-dialog.js` 的 ``follow``），同 Cowork 提交弹窗与 CC 引导卡。

准备：站点里给这家公司的账套临时放一份资料（同 `erp_express_walkin_choice`）：两个合格的存货科目组、认不到票上的物料；真提交一张采购单，
推送停在「物料要人选」。
1. 打开单据点「Express」：只问物料；
2. 选账套里已有的那件：不多出题；改选「新建」：同一个弹窗里多出存货科目组，两组都在；
3. 选第二组、保存：不再弹第二个要选的弹窗。
verify：两项都按公司记下，单据不再停在「要人选」。收尾还原账套资料、删记住的选择、作废单据。不连 Express、不调模型。
"""
from __future__ import annotations

import json
import uuid

from desk_list import ACTION, IDLE
from erp_lib import void_documents

TITLE = "ERP Express 弹窗：物料选「新建」，存货科目组在同一个弹窗里当场补出、一起存（12-22 W8）"
USER = "admin@erp.regression"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company, warehouse = manifest["company"], manifest["warehouses"][0]["name"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import os, time
from pearnly_erp_portal.express import choices, facts, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry, suppliers
frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [],
                 "products": [{{"code": "OTHER-{tag}", "name": "สินค้าอื่น {tag}", "kind": "stock"}}],
                 "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                               "11-01-01-00", "11-02-01-00", "11-04-01-00", "11-04-02-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                               "51-03-00-00", "21-01-01-00", "11-06-01-00")],
                           "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                                       "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                           "catalog": {{"isacc_candidates": [
                               {{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True}},
                               {{"code": "P002", "desc": "สินค้า", "inv_acc": "11-04-02-00", "fit": True}}]}}}}}})
supplier = suppliers.create_supplier(supplier_name="ผู้ขาย follow {tag}")["name"]
frappe.db.commit()
doc = entry.post({{"company": company, "supplier": supplier, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1,
                  "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1,
                  "doc_no": "FLOW-FOLLOW-{tag}", "warehouse": {warehouse!r},
                  "lines": [{{"product": None, "item_type": "goods", "description": "ของใหม่ follow {tag}", "qty": 1, "unit": "ชิ้น",
                             "unit_price": 100, "vat_rate": 7, "warehouse": {warehouse!r}, "location": ""}}]}},
                 request_id="flow-follow-{tag}")
frappe.db.commit()
for _ in range(20):
    push.send(push.PURCHASE, doc["name"])
    frappe.db.commit()
    row = frappe.db.get_value(push.PURCHASE, doc["name"], ["ledger_state", "ledger_reason", "ledger_needed"], as_dict=True)
    if row.ledger_state != "queued":
        break
    time.sleep(1)
print(json.dumps({{"company": company, "book": key, "path": path, "backup": backup, "doc": doc["name"], "supplier": supplier,
                  "held": row, "tag": {tag!r}}}, default=str))
""")


def cleanup(lab, manifest, params):
    if params.get("doc"):
        void_documents(lab, manifest["site"], [params["doc"]])
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import choices
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}}}, fields=["name", "kind", "subject"], limit_page_length=0):
    if {params.get("tag")!r} in (row.subject or "") or (row.kind == choices.STOCK_GROUP and {params.get("book")!r} in (row.subject or "")):
        frappe.delete_doc(choices.CHOICE, row.name, ignore_permissions=True, force=True)
if frappe.db.exists("ERP Supplier", {params.get("supplier")!r}):
    frappe.db.set_value("ERP Supplier", {params.get("supplier")!r}, "is_active", 0)
frappe.db.commit()
print("{{}}")
""")


PICKS = """
const pause=ms=>new Promise(r=>setTimeout(r,ms));
const picks=d=>Object.values(d.fields_dict).filter(f=>/^pick_\\d+$/.test(f.df.fieldname||'')).map(f=>({name:f.df.fieldname, label:f.df.label,
  value:f.get_value?.()||'', shown:!!(f.$wrapper&&f.$wrapper.is(':visible')), reqd:!!f.df.reqd,
  options:(f.df.options||[]).map(o=>typeof o==='string'?o:o.value).filter(Boolean)}));
const seen=d=>({title:d.title||'', open:!!d.display, picks:picks(d)});
const item=d=>picks(d).find(f=>f.options.includes('__new__')); const group=d=>picks(d).find(f=>f.options.includes('P002'));
"""
LIB = IDLE + PICKS


def steps(params, camera_code=None):
    choose = lambda value: LIB + (f"const d=window.__follow; await d.set_value(item(d).name, {json.dumps(value)}); await pause(800); await idle(); "
                                  "await pause(800); return seen(d);")
    return [
        {"name": "打开弹窗", "shot": True, "file": "1-item", "js": LIB + "await idle();"
         f"frappe.set_route('pearnly-purchase', {json.dumps(params['doc'])}); "
         "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await pause(250); await idle();" + ACTION +
         "const via=await action('Express'); if(!via) return {button:false};"
         "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await pause(250); await idle(); await pause(500);"
         "window.__follow=cur_dialog; return seen(cur_dialog);"},
        {"name": "选已有物料", "js": choose(f"OTHER-{params['tag']}")},
        {"name": "改选新建", "shot": True, "file": "2-group", "js": choose("__new__")},
        {"name": "选组保存", "shot": True, "file": "3-saved", "js": LIB +
         "const d=window.__follow; await d.set_value(group(d).name,'P002'); await pause(300); d.get_primary_btn().click();"
         "for(let k=0;k<60&&d.display;k++) await pause(250); await pause(2500); await idle();"
         "const next=cur_dialog&&cur_dialog!==d&&cur_dialog.display&&cur_dialog.fields_dict?picks(cur_dialog):[]; const open=!!d.display;"
         "if(cur_dialog&&cur_dialog.display) cur_dialog.hide(); return {open, next};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, known, new, saved = (by.get(k) or {} for k in ("打开弹窗", "选已有物料", "改选新建", "选组保存"))
    shown = lambda step: [row for row in step.get("picks") or [] if row.get("shown")]
    return [
        {"case": "单据停在「物料要人选」，弹窗只问物料", "seen": {"held": params.get("held"), "dialog": first},
         "ok": len(shown(first)) == 1 and "__new__" in shown(first)[0]["options"]},
        {"case": "选账套里已有的那件：不多出题", "seen": known, "ok": len(shown(known)) == 1},
        {"case": "改选「新建」：同一个弹窗里多出存货科目组、必填，两组都在", "seen": new,
         "ok": len(shown(new)) == 2 and {"DM", "P002"} <= set(shown(new)[1]["options"]) and shown(new)[1]["reqd"]
         and shown(new)[0]["value"] == "__new__"},
        {"case": "选组保存：弹窗收起，不再弹第二个要选的弹窗", "seen": saved, "ok": saved.get("open") is False and saved.get("next") == []},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import choices, push
rows = [row for row in frappe.get_all(choices.CHOICE, filters={{"company": {params['company']!r}, "kind": ["in", ["item", choices.STOCK_GROUP]]}},
        fields=["kind", "subject", "value"], limit_page_length=0) if {params['tag']!r} in (row.subject or "") or {params['book']!r} in (row.subject or "")]
state = frappe.db.get_value(push.PURCHASE, {params['doc']!r}, ["ledger_state", "ledger_reason"], as_dict=True)
print(json.dumps({{"rows": rows, "state": state}}, default=str))
""")
    values = {row["kind"]: row["value"] for row in got.get("rows") or []}
    return [{"case": "物料、存货科目组一起按公司记下，单据不再停在「要人选」", "saved": got,
             "ok": values == {"item": "__new__", "stock_group": "P002"}
             and not str((got.get("state") or {}).get("ledger_reason") or "").startswith("choice_needed")}]
