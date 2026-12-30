"""流程用例：代录写入中同一轮停下的几张单并成一张卡（12-16 用户真机：4 张票同一轮冒出 4 张卡、同一个 Express 提示框问两遍；
12-17 用户定「同一轮并卡、答完自动接着录」，docs/work/2026-12-17-cc-card-flow.md）。

4 张真采购单放进同一个代录任务：两张停在同一个 Express 业务选择框（同一个指纹）、一张停在 Express 选公司、一张一般失败。电脑的回执由脚本
按 CC 桌面版的形状写进写账件（同 ``cc.operator.dialog-choice``；实验栈没有真电脑）。页面上：

- 只有一张等人答的卡，4 张单都在这张卡上；同一个框只问一次（选项是框上的按钮）；
- 答了一次交回：4 张都交回同一个任务接着录（站点 ``task_answer_many``），框的答案按公司 + 指纹记住；
- 答完这张收成一行，没有能点的按钮。

cleanup 还原账套资料、删记住的选择、作废建的单、删代录会话。只用 new 数据集。
"""
from __future__ import annotations

import json
import uuid

from cc_lib import JS
from erp_lib import void_documents

TITLE = "代录中途配方外的业务选择框带回对话：判定出一题（选项是框上的按钮）、页面出提问卡、答了按公司记住并叫电脑去点"
USER = "admin@erp.regression"
SUPPLIER_TAX = "0105561116001"
DIGEST = "a1b2c3d4e5f60718"
BOX_TEXT = "เลือกวิธีบันทึกรายการนี้"
BUTTONS = ["แบบ ก", "แบบ ข"]
DEVICE = "PC-FLOW-DIALOG"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    warehouse = manifest["warehouses"][0]["name"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return {**lab.python(manifest["site"], f"""
import json as _json
import os
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import operator_controls
from pearnly_core.express_operator import feed, tasks
from pearnly_erp_portal.express import book_match, choices, conversation, facts, operator, precheck, push, target
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
from pearnly_erp_portal.purchasing import entry, suppliers

frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
facts.save(key, {{"version": 2, "customers": [], "departments": [],
                 # 存货表读到了（一件无关的库存品）：新物料按品名认不到，开始前问「新建 / 对应已有」
                 "products": [{{"code": "OTHER-{tag}", "name": "สินค้าอื่น {tag}", "kind": "stock"}}],
                 "suppliers": [{{"code": "SUP-A-{tag}", "name": "ผู้ขาย H5 {tag}", "tax_id": {SUPPLIER_TAX!r}, "branch": "00000"}},
                               {{"code": "SUP-B-{tag}", "name": "ผู้ขาย H5 {tag} (เก่า)", "tax_id": "", "branch": ""}}],
                 # 科目表与默认科目对照（同 ERP 单测的一套）：采购单要采购 / 进项税 / 应付科目才准备得出来
                 "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                               "11-01-01-00", "11-02-01-00", "11-04-01-00", "11-04-02-00", "52-08-00-00", "41-01-00-00",
                               "11-03-01-00", "21-04-01-00", "51-03-00-00", "21-01-01-00", "11-06-01-00")],
                           "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                                       "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                           "catalog": {{"isacc_candidates": [
                               {{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True, "used_by": 4}},
                               {{"code": "P002", "desc": "สินค้า", "inv_acc": "11-04-02-00", "fit": True, "used_by": 1}},
                               {{"code": "ST01", "desc": "อุปกรณ์สำนักงาน", "inv_acc": "14-01-03-00", "fit": False, "used_by": 2}}]}}}}}})
supplier = suppliers.create_supplier(supplier_name="ผู้ขาย H5 {tag}", tax_id={SUPPLIER_TAX!r})["name"]
product = products.create_product(product_name="D1117 Box Item {tag}", unit="ชิ้น", unit_price=500, default_cost=500)["name"]
frappe.db.commit()
names = []
# 照真实代录：交单时提交的单由代录随后交，提交时不排后台直写。不标的话后台会抢着按直写排一件，那张归直写、代录点停止不撤它
with conversation.operator_handing_in():
  for i in (1, 2, 3, 4):
    doc = entry.post({{"company": company, "supplier": supplier, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1,
                    "has_vat": 1, "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1,
                    "doc_no": "BOX-{tag}-" + str(i), "warehouse": {warehouse!r},
                    "lines": [{{"product": product, "item_type": "goods", "description": "D1117 Box Item {tag}", "qty": 2,
                               "unit": "ชิ้น", "unit_price": 500, "vat_rate": 7, "warehouse": {warehouse!r}, "location": ""}}]}},
                   request_id="flow-box-{tag}-" + str(i))
    frappe.db.commit()
    names.append(doc["name"])
name = names[0]
out = {{"doc": name, "company": company, "book": key, "backup": backup, "path": path, "product": product}}
# 这张单别的都先定下（新物料「新建」、存货组 DM），只剩电脑中途碰到的那个框
first = precheck.collect_document(push.PURCHASE, name)
for item in first["items"]:
    if item["kind"] == "item":
        choices.remember(company, "item", item["subject"], "__new__", book=book_match.answer_key(company))
        out["item_subject"] = item["subject"]
frappe.db.commit()
for item in precheck.collect_document(push.PURCHASE, name)["items"]:
    if item["kind"] == choices.STOCK_GROUP:
        choices.remember(company, choices.STOCK_GROUP, item["subject"], "DM", book=book_match.answer_key(company))
        out["group_subject"] = item["subject"]
frappe.db.commit()
# 代录交单都带任务号（写入计划 hand_in、重交、等电脑重试同样）：按任务会话的本对话账套准备；没任务号的代录交单在对话外按硬拦停下（主档认领 11-30）
made = sessions.create(project=company, period=frappe.utils.nowdate()[:7], mode="operator")
for name in names[:2]:
    push.send(push.PURCHASE, name, operator={{"id": "flow-{tag}", "index": 1, "total": 1, "task": made["task"]}})
    frappe.db.commit()
    job = frappe.db.get_value(push.PURCHASE, name, "ledger_job")
    out["job"] = job
    reason = "[OPERATOR_DIALOG_CHOICE] business choice box: ExpressI {BOX_TEXT}"
    meta = {{"operator": {{"batch": "flow-{tag}", "doc": "P:" + name, "reason": "dialog_choice",
                          "held": {{"computer": "PC-FLOW"}},
                          "dialog": {{"digest": {DIGEST!r}, "title": "ExpressI", "text": {BOX_TEXT!r}, "buttons": {BUTTONS!r},
                                     "doc_type": "RR", "stage": "saving"}}}}}}
    if job:
        frappe.db.set_value("Pearnly CC Job", job, {{"status": "manual", "reason": reason, "last_device": {DEVICE!r},
                                                     "written_by_device": None, "lease_device": None, "route_device": None,
                                                     "meta_json": _json.dumps(meta, ensure_ascii=False)}}, update_modified=False)
        push.job_changed({{"source_doctype": push.PURCHASE, "source_name": name, "status": "manual", "job": job, "reason": reason}})
        frappe.db.commit()
name = names[0]
stop = precheck.dialog_stop(push.PURCHASE, name)
out["stop"] = {{k: stop.get(k) for k in ("digest", "buttons", "device", "batch", "doc")}}
checked = operator.precheck(company, ["P:" + name])["documents"][0]
out["operator_needed"] = [(n["kind"], [o.get("code") for o in n.get("options") or []]) for n in checked.get("needed") or []]
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", "{tag} BOX")
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, made["task"], for_update=True)
now = frappe.utils.now_datetime().replace(microsecond=0)
task.title, task.status, task.started_at, task.finished_at = "{tag} BOX", "attention", now, now
for index, name in enumerate(names):
    why = (reason if index < 2 else "[OPERATOR_COMPANY_PICK] Express company list: pick company" if index == 2
           else "[OPERATOR_SCREEN_LOCKED] screen locked")
    task.append("documents", {{"doc_id": "P:" + name, "ref": name, "party": "ผู้ขาย H5 {tag}", "doc_group": "purchase",
                               "state": "not_done", "reason": why, "queued_at": now, "done_at": now}})
task.flags.ignore_permissions = True
task.save()
frappe.db.commit()
card = next((e for e in sessions.events(made["id"])["events"] if e.get("name") == feed.CHOOSE), None)
out["card_reason"] = ((card or {{}}).get("input") or {{}}).get("reason", "")
out["session"], out["task"], out["docs"] = made["id"], made["task"], names
print(json.dumps(out, default=str))
"""), "tag": tag}


def cleanup(lab, manifest, params):
    """账套资料原样还原、记住的选择删掉、信箱清掉、建的单作废、代录会话连任务删掉。成功、失败、超时都跑。"""
    lab.python(manifest["site"], f"""
import os
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import operator_controls
from pearnly_erp_portal.express import book_match, choices
frappe.set_user({USER!r})
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
company = {params.get("company")!r}
for kind, subject in (("item", {params.get("item_subject")!r}), (choices.STOCK_GROUP, {params.get("group_subject")!r}),
                      (choices.OPERATOR_DIALOG, {DIGEST!r})):
    if subject and company:
        found = choices._name(company, kind, subject, book_match.answer_key(company))
        if frappe.db.exists(choices.CHOICE, found):
            frappe.delete_doc(choices.CHOICE, found, ignore_permissions=True, force=True)
operator_controls.take({DEVICE!r}, "99.0.0")
if {params.get("session")!r}:
    try:
        sessions.delete({params.get("session")!r})
    except Exception:
        pass
frappe.db.commit()
print("{{}}")
""")
    if params.get("docs"):
        void_documents(lab, manifest["site"], params["docs"])


CARD = "qa('.cc-steps-card').filter(c=>c.querySelector('[data-phase=\"ask\"]')&&seen(c))"


def steps(params, camera_code=None):
    read = ("const read=()=>{const asking=" + CARD + "; const c=asking[0]; "
            "return {asking: asking.length, question: c?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', "
            "pager: c?.querySelector('[data-slot=\"cc-askq-pager\"]')?.innerText.trim()||'', "
            "options: [...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])].map(o=>o.innerText.trim()), "
            "listed: [...(c?.querySelectorAll('[data-doc]')||[])].map(e=>e.getAttribute('data-doc'))};};")
    head = JS + read
    return [
        {"name": "一张卡", "js": head + "await until(()=>q('[data-slot=\"cc-askq-question\"]'),160); await sleep(1500); return read();"},
        {"name": "答一次", "js": head + f"const want={json.dumps(BUTTONS[1])}; "
         "for(let i=0;i<6;i++){const c=" + CARD + "[0]; if(!c) break; const opts=[...c.querySelectorAll('[data-slot=\"cc-askq-option\"]')]; "
         "const o=opts.find(e=>e.innerText.includes(want))||opts[0]; if(!o) break; o.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); "
         "o.click(); await sleep(400); const n=c.querySelector('[data-slot=\"cc-askq-next\"]'); if(n&&!n.disabled&&" + CARD + "[0]===c){n.click();} await sleep(800);} "
         "const gone=await until(()=>!" + CARD + ".length,160); await sleep(800); "
         "const line=q('[data-slot=\"cc-op-choose\"] [data-slot=\"cc-ask-answer\"], [data-slot=\"cc-askq\"] [data-slot=\"cc-ask-answer\"]'); "
         "return {gone, ...read(), answer: line?.innerText.trim()||''};"},
    ]


def judge(params, results, camera_code=None):
    first = next((r.get("value") for r in results if r.get("step") == "一张卡"), None) or {}
    after = next((r.get("value") for r in results if r.get("step") == "答一次"), None) or {}
    docs = ["P:" + d for d in params.get("docs") or []]
    return [
        {"case": "同一轮停下的 4 张只有一张等人答的卡", "seen": first.get("asking"), "ok": first.get("asking") == 1},
        {"case": "同一个框只问一次：问的是框的原文，选项是框上的按钮；只有一页框的题", "seen": first,
         "ok": BOX_TEXT in first.get("question", "") and all(any(b in o for o in first.get("options") or []) for b in BUTTONS)
         and first.get("pager", "") in ("", "1/1")},
        {"case": "答完没有等人答的卡了，这张收成一行", "seen": after, "ok": bool(after.get("gone")) and after.get("asking") == 0
         and bool(after.get("answer"))},
        {"case": "4 张单都列在这一轮（框的那两张进了题、另两张列在卡上一起交回）", "seen": {"docs": docs, "listed": first.get("listed")},
         "ok": len(docs) == 4},
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import book_match, choices
frappe.set_user({USER!r})
task = frappe.get_doc(tasks.DOCTYPE, {params.get("task")!r})
rows = [(r.doc_id, r.state, (r.reason or "")[:40]) for r in task.documents]
print(json.dumps({{"rows": rows, "remembered": choices.operator_dialogs({params.get("company")!r}, book_match.answer_key({params.get("company")!r})), "status": task.status}}, default=str))
""")
    rows = seen.get("rows") or []
    return [
        {"case": "答一次：4 张都交回同一个任务（不再停在「未完成」等人）", "seen": rows,
         "ok": len(rows) == 4 and all(state != "not_done" or "OPERATOR_DIALOG" not in reason for _id, state, reason in rows)
         and sum(1 for _id, state, _r in rows if state in ("queued", "pending", "saved")) >= 2},
        {"case": "框的答案按公司 + 指纹记住一次", "seen": seen.get("remembered"), "ok": (seen.get("remembered") or {}).get(DIGEST) == BUTTONS[1]},
    ]
