"""流程用例：散客票被电脑以「记哪个客户定不了」停下（``WALK_IN_CUSTOMER_UNCLEAR``），弹窗直接出选客户那一题（D-253）。

以前弹窗先只有「重试」，点了才出题，与停下的话「请选择客户后重新提交」反着。造数据照 `erp_new_item_unit_stopped`（临时账套资料 + 真提交 +
写账件转人工带原因码）：
- 客户表还没重读回来：没有题可出，照旧只能「重试」；
- 读回来有两个现金客户：单据页【Express】弹窗当场问，两个都在选项里；选一个 → 旧件换掉、重新排一件，载荷带选的客户码，不再问。
用完还原账套资料、作废单、删答案。只用 new 数据集（接了 Express）。
"""
from __future__ import annotations

import uuid

from erp_document_express import ACTION, IDLE
from erp_lib import void_documents

TITLE = "ERP：散客票停在「记哪个客户定不了」，弹窗直接选客户，不用先点重试（D-253）"
USER = "admin@erp.regression"
REASON = "[WALK_IN_CUSTOMER_UNCLEAR] more than one cash customer"
CASH = ("CASH-1", "CASH-2")


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company, warehouse = manifest["company"], manifest["warehouses"][0]["name"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import os
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import api, book_match, choices, facts, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.sales import entry as sales_entry
frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
def read(**more):
    facts.save(key, {{"version": 2, "suppliers": [], "departments": [], "products": [],
        "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                      "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                      "51-03-00-00", "21-01-01-00", "11-06-01-00")],
                  "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                              "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                  "catalog": {{"fingerprint": {{"stock_master_count": 0}}}}}}, **more}})
# 第一次：客户不多（超过 20 个会先问）、一个现金客户都没有 → 自动定「เงินสด」交给电脑（D-248），电脑写前发现账套里有两个、停下
plain = [{{"code": f"C{{n:03d}}", "name": f"บริษัท ทดสอบ {{n}} จำกัด", "tax_id": "", "branch": "00000", "cash": 0}} for n in range(10)]
read(customers=plain)
out = {{"company": company, "path": path, "backup": backup}}
name = sales_entry.post({{"company": company, "doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "doc_kind": "receipt",
    "buyer_name": "-", "party_type": "anonymous", "warehouse": {warehouse!r}, "is_paid": 1, "paid_amount": 107, "payment_method": "cash",
    "payment_date": frappe.utils.nowdate(), "lines": [{{"item_type": "service", "description": "ค่าบริการ {tag}", "qty": 1, "unit": "ครั้ง",
    "unit_price": 100, "vat_applicable": 1}}]}}, request_id="flow-walkin-stop-{tag}", allow_duplicate=True)["name"]
frappe.db.commit()
push.send(push.SALES, name); frappe.db.commit()
row = frappe.db.get_value(push.SALES, name, ["ledger_job", "ledger_state", "ledger_reason"], as_dict=True)
out.update(doc=name, job=row.ledger_job, sent=[row.ledger_state, row.ledger_reason])
if row.ledger_job:
    frappe.db.set_value(jobs.JOB, row.ledger_job, {{"status": "manual", "reason": {REASON!r}}})
    push.job_changed({{"source_doctype": push.SALES, "source_name": name, "status": "manual", "job": row.ledger_job, "reason": {REASON!r}}})
    frappe.db.commit(); frappe.db.rollback()
    asked = lambda: [[q["kind"], q["subject"], [o["code"] for o in q["options"]]] for q in api._view(push.SALES, api._document(push.SALES, name))["needed"]]
    out["unread"] = asked()
    read(customers=plain + [{{"code": code, "name": "ลูกค้าเงินสด", "tax_id": "", "branch": "00000", "cash": 0}} for code in {list(CASH)!r}])
    out["read"] = asked()
print(json.dumps(out, default=str))
""")


def steps(params, camera_code=None):
    return [{"name": "Express 弹窗", "js": IDLE + ACTION + "await idle();"
             "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "const via=await action('Express'); if(!via) return {button:false};"
             "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await new Promise(r=>setTimeout(r,250)); await idle();"
             "const d=window.cur_dialog; if(!d) return {button:true};"
             "return {button:true, dialog:(d.$body.text()||'').replace(/\\s+/g,' ').trim().slice(0,600),"
             " inputs:d.$body.find('input:visible,select:visible').length, buttons:d.$wrapper.find('button:visible').map((i,e)=>$(e).text().trim()).get()};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "Express 弹窗"), None) or {}
    return [{"case": "弹窗当场有选客户的那一格，不是只有重试", "seen": seen, "ok": bool(seen.get("dialog")) and bool(seen.get("inputs"))}]


def verify(lab, manifest, params, camera_code=None):
    after = lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import api, push
frappe.set_user({USER!r})
name = {params.get("doc")!r}
view = api._view(push.SALES, api._document(push.SALES, name))
api.answer(push.SALES, name, json.dumps([{{"kind": q["kind"], "subject": q["subject"], "value": {CASH[1]!r}}} for q in view["needed"]]))
frappe.db.commit()
row = frappe.db.get_value(push.SALES, name, ["ledger_job", "ledger_state", "ledger_reason"], as_dict=True)
payload = json.loads(frappe.db.get_value(jobs.JOB, row.ledger_job, "payload") or "{{}}") if row.ledger_job else {{}}
print(json.dumps({{"job": row.ledger_job, "state": row.ledger_state, "reason": row.ledger_reason, "code": (payload.get("customer") or {{}}).get("code"),
                  "left": [q["kind"] for q in api._view(push.SALES, api._document(push.SALES, name))["needed"]]}}, default=str))
""")
    read = params.get("read") or []
    return [
        {"case": "先照旧排出写账件", "seen": params.get("sent"), "ok": bool(params.get("job"))},
        {"case": "客户表还没读回来：没有题，照旧只能重试", "seen": params.get("unread"), "ok": params.get("unread") == []},
        {"case": "读回来以后当场问记哪个客户，两个现金客户都能选", "seen": read,
         "ok": len(read) == 1 and read[0][0] == "party" and read[0][1].startswith("sales|walkin|") and set(CASH) <= set(read[0][2])},
        {"case": "选了以后换一件重新写，带选的客户码，不再问", "seen": after,
         "ok": bool(after.get("job")) and after["job"] != params.get("job") and after.get("code") == CASH[1] and after.get("left") == []},
    ]


def cleanup(lab, manifest, params):
    void_documents(lab, manifest["site"], [params["doc"]] if params.get("doc") else [], doctype="ERP Sales Document")
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import choices
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
for name in frappe.get_all(choices.CHOICE, filters={{"company": {params.get("company")!r}, "kind": "party", "subject": ["like", "sales|walkin|%"], "value": ["in", {list(CASH)!r}]}}, pluck="name"):
    frappe.delete_doc(choices.CHOICE, name, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
