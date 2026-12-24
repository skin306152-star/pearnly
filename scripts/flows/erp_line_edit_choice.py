"""流程用例：ERP LINE 进项收单从卡片「编辑」打开网页采购单，点提交时弹出和网页一样的选择框（12-24，总表 #4）。

LINE 卡片「编辑」打开的就是网页那一页（`line_cards.editor_link` → `/desk/pearnly-purchase/line/<记录>`），要人选的物料、科目等在提交前由
同一个弹窗问（`transactions.js` 的 ``express_preflight``），不另做一套题卡。

造数据：账套资料同 `erp_express_item_follow`（一件别的库存品、两个存货科目组）；一张已识别的 LINE 采购收单，一行账套里没有的商品，供应商已挂好。
页面：打开「编辑」→ 点提交 → 弹窗问物料，选「新建」同一个弹窗补出存货科目组；关掉 → 不提交。verify：收单还在、没有采购单、没记下选择。
"""
from __future__ import annotations

import base64
import json
import uuid

from erp_express_item_follow import PICKS, USER
from erp_lib import JS

TITLE = "ERP LINE 收单「编辑」打开后提交：弹出和网页一样的选择框（物料、补出存货科目组），关掉不提交"
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def prepare(lab, manifest):
    company = manifest["company"]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    tag = uuid.uuid4().hex[:6]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import base64, hashlib, os
from pearnly_erp_portal.express import facts, push, target
from pearnly_erp_portal.integrations import intake, line_cards
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import suppliers
frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
codes = ("11-01-01-00", "11-02-01-00", "11-04-01-00", "11-04-02-00", "41-01-00-00", "11-03-01-00", "21-04-01-00", "51-03-00-00",
         "21-01-01-00", "11-06-01-00")
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [],
                 "products": [{{"code": "OTHER-{tag}", "name": "สินค้าอื่น {tag}", "kind": "stock"}}],
                 "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in codes],
                           "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                                       "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                           "catalog": {{"isacc_candidates": [
                               {{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True}},
                               {{"code": "P002", "desc": "สินค้า", "inv_acc": "11-04-02-00", "fit": True}}]}}}}}})
supplier = suppliers.create_supplier(supplier_name="ผู้ขาย line {tag}")["name"]
file = frappe.get_doc({{"doctype": "File", "file_name": "line-choice-{tag}.png", "is_private": 1,
                        "content": base64.b64decode({base64.b64encode(PIXEL).decode()!r})}}).insert(ignore_permissions=True)
result = {{"doc_no": "LINE-CH-{tag}", "doc_date": frappe.utils.nowdate(), "doc_kind": "purchase_invoice", "has_vat": 1,
          "supplier_name": "ผู้ขาย line {tag}",
          "lines": [{{"item_type": "goods", "description": "ของใหม่ line {tag}", "qty": 1, "unit": "ชิ้น", "unit_price": 100, "vat_rate": 7}}]}}
doc = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "sent_by": {USER!r},
                       "line_user_id": "U-flow-choice-{tag}", "language": "zh", "media_type": "image", "company": company, "party": supplier,
                       "is_paid": 1, "payment_method": "cash", "source_file": file.file_url, "source_file_name": file.name,
                       "file_hash": hashlib.sha256(b"choice-{tag}").hexdigest(), "received_at": frappe.utils.now(),
                       "line_choices": json.dumps({{"lines": [], "warehouse": {warehouse!r}}}),
                       "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
frappe.db.commit()
print(json.dumps({{"company": company, "book": key, "path": path, "backup": backup, "intake": doc.name, "supplier": supplier, "tag": {tag!r},
                  "link": line_cards.editor_link(doc)}}, default=str))
""")


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import choices
from pearnly_erp_portal.integrations import intake
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
if {params.get("intake")!r} and frappe.db.exists(intake.DOCTYPE, {params.get("intake")!r}):
    frappe.delete_doc(intake.DOCTYPE, {params.get("intake")!r}, ignore_permissions=True, force=True)
if frappe.db.exists("ERP Supplier", {params.get("supplier")!r}):
    frappe.db.set_value("ERP Supplier", {params.get("supplier")!r}, "is_active", 0)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return [
        {"name": "从 LINE 卡片打开", "js": JS + f"""
frappe.set_route('pearnly-purchase', 'line', {json.dumps(params['intake'])});
const btn=await until(()=>all('.page-actions .primary-action, .page-actions .btn-primary')[0], 25000); await idle(); await sleep(1500);
return {{route: frappe.get_route(), button: btn?btn.textContent.trim():'', msg: msg()}};"""},
        {"name": "提交", "shot": True, "file": "1-choice", "js": JS + PICKS + """
all('.page-actions .primary-action, .page-actions .btn-primary')[0]?.click();
await until(()=>window.cur_dialog&&cur_dialog.fields_dict&&picks(cur_dialog).length, 25000); await idle(); await sleep(500);
window.__line=cur_dialog; return cur_dialog&&cur_dialog.fields_dict?seen(cur_dialog):{none: true, msg: msg()};"""},
        {"name": "选新建", "shot": True, "file": "2-group", "js": JS + PICKS +
         "const d=window.__line; await d.set_value(item(d).name,'__new__'); await sleep(800); await idle(); await sleep(800); return seen(d);"},
        {"name": "关掉", "js": JS + "window.__line.hide(); await sleep(2000); await idle(); return {route: frappe.get_route()};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, asked, new, closed = (by.get(k) or {} for k in ("从 LINE 卡片打开", "提交", "选新建", "关掉"))
    here = ["pearnly-purchase", "line", params["intake"]]
    shown = lambda step: [row for row in step.get("picks") or [] if row.get("shown")]  # noqa: E731
    return [
        {"case": "LINE 卡片「编辑」的地址就是网页这一页", "seen": {"link": params.get("link"), **opened},
         "ok": "pearnly-purchase" in str(params.get("link")) and params["intake"] in str(params.get("link")) and opened.get("route") == here},
        {"case": "点提交：弹出物料选择框，有「新建」与账套里那件", "seen": asked,
         "ok": len(shown(asked)) == 1 and {"__new__", f"OTHER-{params['tag']}"} <= set(shown(asked)[0]["options"])},
        {"case": "选「新建」：同一个弹窗里补出存货科目组", "seen": new,
         "ok": len(shown(new)) == 2 and {"DM", "P002"} <= set(shown(new)[1]["options"])},
        {"case": "关掉弹窗：还停在这一页，没提交", "seen": closed, "ok": closed.get("route") == here},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import choices
from pearnly_erp_portal.integrations import intake
row = frappe.db.get_value(intake.DOCTYPE, {params['intake']!r}, ["status", "purchase"], as_dict=True) or {{}}
kept = [r.subject for r in frappe.get_all(choices.CHOICE, filters={{"company": {params['company']!r}}}, fields=["subject"], limit_page_length=0)
        if {params['tag']!r} in (r.subject or "")]
print(json.dumps({{"status": row.get("status"), "purchase": row.get("purchase") or "", "kept": kept, "ready": intake.READY}}))
""")
    return [{"case": "收单还是待处理、没有采购单，没记下选择", "seen": out,
             "ok": out.get("status") == out.get("ready") and not out.get("purchase") and not out.get("kept")}]
