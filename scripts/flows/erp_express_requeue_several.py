"""流程用例：ERP 上线迁移撤回的同税号多档采购单，在网页单据上重选（12-14 用户「新的一定要压住旧的」；12-15 交接欠的「迁移撤回后的
重推只调了入口背后的函数，没在网页上真点」——Cowork 那边是 `cowork.intake.submit-withdrawn-party`，这是 ERP 这边）。

造数据（只用 new 数据集，公司接了 Express）：这家公司今天那份账套的资料里，同一供应商税号有两个档（S-TW1 总店、S-TW2 分店，编造），
网页供应商档两条对应；照旧规则开一张采购单挂 S-TW1、排进写账队列（旧单：去掉网页表单记下的这张单的答案，同上线前的样子）。
然后按上线迁移同一函数撤回（`express.push.requeue_several`，`patches/v1_37` 调的那个）：旧任务撤掉、单回「排队中」；再准备一次
（`push.send`，同后台一分钟一次的 `poll`）→ 停在「要人选对方」。
1. 打开这张采购单，点「Express」：弹窗里有供应商那一题，两个档都在、没有预选；选 S-TW2、点「保存」。
verify：旧任务是撤掉的；这张单记下的答案在这张单自己的键上（``purchase|税号|doc:单号|名称``）、值 S-TW2，没有进公司通用记忆；
单子重新排进写账队列，新任务载荷里的供应商码是 S-TW2。实验栈没有真电脑来领。cleanup 还原账套资料、作废单、停用两条档、删答案。
"""
from __future__ import annotations

import json
import uuid

from desk_list import ACTION, IDLE
from erp_lib import void_documents

TITLE = "ERP 迁移撤回的多档采购单：单据「Express」弹窗出供应商题、两个档不预选，选第二个保存后重排、新任务带人选的码"
USER = "purchase@erp.regression"
TAX = "0105561000063"  # 编造
TWINS = [("S-TW1", "Flow requeue HQ", "head_office", None), ("S-TW2", "Flow requeue BR", "branch", "00002")]


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company, warehouse = manifest["company"], manifest["warehouses"][0]["name"]
    product = manifest["products"]["by_code"]["product"]
    return lab.python(manifest["site"], f"""
import os, time
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import book_match, choices, facts, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry
frappe.set_user({USER!r})
companies.set_active_company({company!r})
key = target.pick(push._company({company!r}), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
ACCOUNTS = {{"facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                "51-03-00-00", "21-01-01-00", "11-06-01-00")],
              "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                          "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
              "catalog": {{"isacc_candidates": [{{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                          "fingerprint": {{"stock_master_count": 0}}}}}}}}
def masters(rows):
    facts.save(key, {{"version": 2, "customers": [], "departments": [], "products": [],
                     "suppliers": [{{"code": code, "name": name, "tax_id": {TAX!r}, "branch": branch or "00000"}}
                                   for code, name, _t, branch in rows], **ACCOUNTS}})
def supplier(row):
    code, name, branch_type, branch = row
    return frappe.get_doc({{"doctype": "ERP Supplier", "supplier_name": name + " {tag}", "tax_id": {TAX!r},
        "branch_type": branch_type, "branch_no": branch, "is_active": 1, "express_company": {company!r},
        "express_code": code}}).insert(ignore_permissions=True).name
# 上线前：这个税号只有一个档，开单照旧挂上 S-TW1、排进写账队列
masters({TWINS!r}[:1])
made = [supplier({TWINS!r}[0])]
frappe.db.commit()
doc = entry.post({{"company": {company!r}, "supplier": made[0], "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1,
                  "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1,
                  "doc_no": "FLOW-RQ-{tag}", "warehouse": {warehouse!r},
                  "lines": [{{"product": {product!r}, "item_type": "goods", "description": "flow", "qty": 1, "unit": "ชิ้น",
                             "unit_price": 100, "vat_rate": 7, "warehouse": {warehouse!r}, "location": ""}}]}},
                 request_id="flow-requeue-{tag}")
name = doc["name"]
frappe.db.commit()
for _ in range(40):
    frappe.db.rollback()
    if frappe.db.get_value("Purchase Document", name, "ledger_job"):
        break
    push.send("Purchase Document", name)
    frappe.db.commit()
    time.sleep(0.5)
before = frappe.db.get_value("Purchase Document", name, ["ledger_state", "ledger_job", "ledger_reason"], as_dict=True)
old_job = before.ledger_job
# 上线后：主档读回同税号第二个档（分店），网页供应商档也有了第二条；按上线迁移同一函数撤回
masters({TWINS!r})
made.append(supplier({TWINS!r}[1]))
frappe.db.commit()
requeued = push.requeue_several("Purchase Document", name)
frappe.db.commit()
push.send("Purchase Document", name)
frappe.db.commit()
held = frappe.db.get_value("Purchase Document", name, ["ledger_state", "ledger_job", "ledger_reason"], as_dict=True)
print(json.dumps({{"doc": name, "suppliers": made, "company": {company!r}, "path": path, "backup": backup, "old_job": old_job,
                  "before": before, "requeued": requeued, "held": held,
                  "old_job_status": frappe.db.get_value(jobs.JOB, old_job, "status") if old_job else None}}, default=str))
""")


def cleanup(lab, manifest, params):
    void_documents(lab, manifest["site"], [params.get("doc")])
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import book_match, choices
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if backup and os.path.exists(backup):
    os.replace(backup, path)
for row in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}, "kind": "party"}}, fields=["name", "subject"]):
    if {TAX!r} in (row.subject or ""):
        frappe.delete_doc(choices.CHOICE, row.name, ignore_permissions=True, force=True)
for name in {params.get("suppliers") or []!r}:
    if frappe.db.exists("ERP Supplier", name):
        frappe.db.set_value("ERP Supplier", name, "is_active", 0, update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    open_dialog = (IDLE + ACTION + "await idle();"
                   "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
                   "const via=await action('Express'); if(!via) return {button:false};"
                   "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await new Promise(r=>setTimeout(r,250));"
                   "await idle(); await new Promise(r=>setTimeout(r,800));"
                   "const d=cur_dialog; const fields=Object.values(d.fields_dict||{}).map(f=>({name:f.df.fieldname, label:f.df.label||'',"
                   " type:f.df.fieldtype, value:(f.get_value&&f.get_value())||'', options:(Array.isArray(f.df.options)?f.df.options:"
                   "String(f.df.options||'').split('\\n')).map(o=>typeof o==='string'?o:(o.value||''))}));"
                   "return {button:true, via, title:d.title||'', fields};")
    pick = ("const d=cur_dialog; if(!d||!d.$wrapper.is(':visible')) return {error:'no dialog'};"
            "const f=Object.values(d.fields_dict||{}).find(x=>(Array.isArray(x.df.options)?x.df.options:String(x.df.options||'').split('\\n'))"
            ".some(o=>(typeof o==='string'?o:o.value)==='S-TW2'));"
            "if(!f) return {error:'no supplier question'}; await d.set_value(f.df.fieldname,'S-TW2'); await new Promise(r=>setTimeout(r,300));"
            "d.get_primary_btn().click(); for(let k=0;k<80&&d.$wrapper.is(':visible');k++) await new Promise(r=>setTimeout(r,250));"
            "await idle(); return {saved:!d.$wrapper.is(':visible')};")
    return [{"name": "Express 弹窗", "shot": True, "file": "1-question", "js": open_dialog},
            {"name": "选第二个档保存", "js": IDLE + pick}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    shown, saved = by.get("Express 弹窗") or {}, by.get("选第二个档保存") or {}
    party = next((f for f in shown.get("fields") or [] if {"S-TW1", "S-TW2"} <= set(f.get("options") or [])), {})
    held = params.get("held") or {}
    return [
        {"case": "迁移撤回：旧任务撤掉、单回排队；再准备停在「要人选对方」",
         "seen": {k: params.get(k) for k in ("before", "requeued", "old_job_status", "held")},
         "ok": params.get("requeued") is True and params.get("old_job_status") == "cancelled"
         and str(held.get("ledger_reason") or "").startswith("choice_needed")},
        {"case": "单据「Express」弹窗：供应商那一题两个档都在、没有预选", "seen": shown,
         "ok": bool(shown.get("button")) and bool(party) and not party.get("value")},
        {"case": "选 S-TW2、保存：弹窗关掉", "seen": saved, "ok": saved.get("saved") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import time
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import book_match, choices, push
for _ in range(40):
    frappe.db.rollback()
    if frappe.db.get_value("Purchase Document", {params['doc']!r}, "ledger_job"):
        break
    time.sleep(0.5)
row = frappe.db.get_value("Purchase Document", {params['doc']!r}, ["ledger_state", "ledger_job", "ledger_reason"], as_dict=True)
payload = {{}}
if row.ledger_job:
    payload = json.loads(frappe.db.get_value(jobs.JOB, row.ledger_job, "payload") or "{{}}")
supplier = (payload.get("supplier") or payload.get("party") or {{}})
memory = {{k: v for k, v in (choices.remembered({params['company']!r}, book_match.answer_key({params['company']!r})).get("party") or {{}}).items() if {TAX!r} in k}}
print(json.dumps({{"row": row, "code": supplier.get("code") if isinstance(supplier, dict) else None, "memory": memory}}, default=str))
""")
    row, memory = got.get("row") or {}, got.get("memory") or {}
    return [
        {"case": "答案记在这张单自己的键上、值 S-TW2，没有进公司通用记忆", "saved": memory,
         "ok": bool(memory) and all("|doc:" in k and v == "S-TW2" for k, v in memory.items())},
        {"case": "单子重新排进写账队列，新任务不是旧的那件，载荷里的供应商码是 S-TW2", "saved": got,
         "ok": bool(row.get("ledger_job")) and row.get("ledger_job") != params.get("old_job") and got.get("code") == "S-TW2"},
    ]
