"""流程用例：ERP 版 CC 待处理里停在「要人选」的收银日汇总、出入库、盘点也在对话里答（用户 12-22：待处理都在对话里答）。

原来：这三类点一行只打开浏览器里的单据页。改后同采购 / 销售：点了在这段对话开引导（``posted``，不上菜单），同一个月停下的几种单
一张卡答完，再到复核、确定、结果。

备数（这家公司、本月）：账套资料里放一份单据簿清单——没有「样品」用途那一本、盘点簿没有默认科目；公司的增值税登记状态清空。
一张样品出库单（问单据簿）、一份已过账的盘点（问科目）、一张收银日汇总（问增值税登记），都标成停下、要人选。
1. 打开本月的直写对话：末尾「需要处理」框里三张都是「开引导」的行；业务菜单里没有第二个「待处理」；
2. 点其中一行：没有打开新窗口，出来的卡三张单的题都在；逐题答完到复核，三张都列着、不能改；
3. 确定：结果卡列这三张。
verify：全程没有问过税务局（公司没记登记状态时原来当场去查，连不上就卡几十秒）；答案记在这家公司名下（单据簿、科目、登记状态）；引导运行办完、同意是页面上那一下；出库单与盘点重新排上写账，不再停在要人选。
"""
from __future__ import annotations

import json

import erp_cc_guide_operator_lib as operator_lib
import erp_cc_operator_intake as intake_flow
from cc_lib import JS
from erp_lib import codes

TITLE = "ERP 版 CC 待处理「要人选」的收银日汇总、出入库、盘点原处出题：点一行，三张的题一张卡答完 → 复核 → 确定 → 结果（12-22）"
USER = intake_flow.USER
HELP = operator_lib.HELP
ACCOUNT = "51-03-00-00"


def prepare(lab, manifest):
    params = intake_flow.prepare(lab, manifest, direction="sales", mode="chat")
    lab.set_fields(manifest["site"], "ERP Company", params["company"], {"vat_registered": ""})
    lab.python(manifest["site"], f"""
tax = frappe.db.get_value("ERP Company", {params['company']!r}, "tax_id")
frappe.db.delete("ERP Tax Lookup Cache", {{"tax_id": tax}})  # 税务局查过的结果清掉：这一遍要是问了、税务局有回应，会再留下一行（连不上的不留行，那种由单测守）
frappe.db.commit()
print("{{}}")
""")
    product = next(iter(codes(manifest).values()))["product"]
    try:
        made = lab.python(manifest["site"], f"""
import copy
from pearnly_core.assistant import sessions
from pearnly_erp_portal.express import contracts, facts, push
from pearnly_erp_portal.inventory import api, documents, warehouses
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
key, today = {params['book']!r}, frappe.utils.today()
before = facts.load(key)
data = copy.deepcopy(before)
book = data.setdefault("facts", {{}})
accounts = book.setdefault("accounts", [])
if not any(str(row.get("code")) == {ACCOUNT!r} for row in accounts):
    accounts.append({{"code": {ACCOUNT!r}, "name": {ACCOUNT!r}, "type": "5"}})
book["stock_book_list"] = [{{"prefix": "OU", "doctype": "OU", "name": "Flow OU"}}, {{"prefix": "IU", "doctype": "OU", "name": "Flow IU"}}]
book["stock_books"] = {{"OU": {ACCOUNT!r}, "IU": {ACCOUNT!r}, "TK": ""}}
facts.save(key, data)
queue, push.queue = push.queue, lambda doctype, name: None  # 备数提交不排写账（只在这个进程里）
try:
    with companies.acting({params['company']!r}):
        wh = warehouses.names_of()[0]
        line = {{"product": {product!r}, "qty": 1, "warehouse": wh}}
        out = api.api_create_stock_entry(direction="out", posting_date=today, warehouse=wh, purpose="sample",
                                         reason={params['tag'] + ' sample'!r}, submit=1, lines=[line])["name"]
        # 盘点只准盘点工作台写（`inventory.count_state`）：这里按它的开关建一份，直接标成已过账
        frappe.local.stock_count_service_write = True
        count = frappe.get_doc({{"doctype": "ERP Stock Count", "title": {params['tag'] + ' count'!r}, "status": "Active", "warehouse": wh}}
                               ).insert(ignore_permissions=True).name
        frappe.local.stock_count_service_write = False
        frappe.db.set_value("ERP Stock Count", count, {{"status": "Posted", "posted_at": frappe.utils.now(), "posted_by": frappe.session.user}})
        adjust = documents.create_entry(direction="adjust", posting_date=today, warehouse=wh, reason={params['tag'] + ' count'!r}, submit=True,
                                        ref_type="count", ref_id=count, trusted=True, lines=[{{**line, "unit_cost": "5"}}])["name"]
finally:
    push.queue = queue
day = frappe.get_doc({{"doctype": "ERP POS Day Summary", "company": {params['company']!r}, "day": today, "seq": 97, "status": "submitted",
                       "sales_count": 0, "grand_total": 0, "vat_amount": 0}}).insert(ignore_permissions=True).name
stopped = {{"ledger_state": contracts.HELD, "ledger_reason": contracts.CHOICE, "ledger_target": contracts.LEDGER_EXPRESS, "ledger_job": None}}
for doctype, name in (("ERP Stock Entry", out), ("ERP Stock Count", count), ("ERP POS Day Summary", day)):
    frappe.db.set_value(doctype, name, stopped)
clean = sessions.create(project={params['company']!r}, period=today[:7], mode="chat")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": clean["id"]}}, "title", {params['tag'] + '-posted'!r})
frappe.db.commit()
print(json.dumps({{"clean": clean["id"], "out": out, "count": count, "adjust": adjust, "product": {product!r}, "day": day, "book_before": before}}, default=str))
""")
    except Exception:
        intake_flow.cleanup(lab, manifest, params)
        raise
    return {**params, **made, "business": "posted", "docs": ["T:" + made["out"], "C:" + made["count"], "D:" + made["day"]]}


def steps(params, camera_code=None):
    asked, review, done = operator_lib.steps({**params, "doc_id": ""}, camera_code)[1:4]
    return [
        {"name": "打开直写对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['clean'])})),0); return true;"},
        {"name": "需要处理框", "shot": True, "file": "0-box", "js": JS + HELP +
         "await until(()=>composerReady(),160); window.__opened=[]; window.open=(url)=>{window.__opened.push(String(url)); return null;}; "
         "const box=()=>q('[data-slot=\"cc-pending-in-chat\"]'); await until(()=>box(),160); await sleep(500); "
         "if(box()&&!box().querySelector('[data-slot=\"cc-pending-row\"]')) box().querySelector('button[aria-expanded=\"false\"]')?.click(); await sleep(500); "
         "return {menu: menuLabels(), rows: [...(box()?.querySelectorAll('[data-slot=\"cc-pending-row\"]')||[])].map(r=>({act: r.dataset.act||'', text: r.innerText.slice(0,160)}))};"},
        {"name": "点盘点那一行", "js": JS + HELP +
         f"const row=qa('[data-slot=\"cc-pending-in-chat\"] [data-slot=\"cc-pending-row\"]').find(r=>r.innerText.includes({json.dumps(params['tag'] + ' count')})); row?.click(); "
         "await until(()=>card()?.dataset.business==='posted',240); await sleep(800); "
         "return {clicked: !!row, business: card()?.dataset.business||'', title: card()?.innerText.slice(0,200)||'', opened: window.__opened||[]};"},
        {**asked, "shot": True, "file": "1-asked"}, review, done,
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    box, opened, asked, review, done = (by.get(k) or {} for k in ("需要处理框", "点盘点那一行", "题卡", "复核", "确定"))
    docs, rows = set(params["docs"]), done.get("rows") or []
    return [
        {"case": "「需要处理」框里三张都是开引导的行；菜单上「待处理」只有一个", "seen": box,
         "ok": sum(row.get("act") == "guide" for row in box.get("rows") or []) >= 3 and (box.get("menu") or []).count("待处理") <= 1},
        {"case": "点一行：出来待处理的单那张引导卡，没有打开单据页", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "posted" and not opened.get("opened")},
        {"case": "三张单的题一张卡答完（单据簿、科目、增值税登记），没有卡住", "seen": asked,
         "ok": not asked.get("stuck") and 3 <= len(asked.get("asked") or []) <= 5
         and not {"yes", "no"} & {row.get("picked") for row in asked.get("asked") or []}},   # 选项写人话，不露编码
        {"case": "复核列着这三张、不挡写入", "seen": review,
         "ok": docs == {d.get("doc") for d in review.get("docs") or []} and not any(d.get("blocking") for d in review.get("docs") or [])
         and bool(review.get("enabled"))},
        {"case": "确定：结果卡列这三张，出库单与盘点没有失败、没有再停下", "seen": done,
         "ok": bool(done.get("clicked")) and docs == {row.get("doc") for row in rows}
         and all(row.get("status") not in ("failed", "withdrawn", "held", "") for row in rows if not row["doc"].startswith("D:"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
runs = frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": {params['clean']!r}}},
                      fields=["name", "business", "status", "consent"], limit_page_length=10)
state = {{name: frappe.db.get_value(doctype, name, ["ledger_state", "ledger_reason"], as_dict=True) for doctype, name in (
    ("ERP Stock Entry", {params['out']!r}), ("ERP Stock Count", {params['count']!r}), ("ERP POS Day Summary", {params['day']!r}))}}
kept = frappe.get_all("ERP Express Choice", filters={{"company": {params['company']!r}, "kind": ["in", ["stock_book", "account"]]}},
                      fields=["kind", "subject", "value"], limit_page_length=50)
print(json.dumps({{"runs": runs, "state": state, "kept": kept,
                   "vat": frappe.db.get_value("ERP Company", {params['company']!r}, "vat_registered"),
                   "asked_tax_office": frappe.db.count("ERP Tax Lookup Cache", {{"tax_id": frappe.db.get_value("ERP Company", {params['company']!r}, "tax_id")}})}}, default=str))
""")
    runs, kept = got.get("runs") or [], {(row["kind"], row["subject"]): row["value"] for row in got.get("kept") or []}
    waiting = [name for name in (params["out"], params["count"])
               if (got["state"][name] or {}).get("ledger_state") == "held" and str((got["state"][name] or {}).get("ledger_reason") or "").startswith("choice_needed")]
    return [
        {"case": "引导运行办完，同意是页面上那一下", "seen": runs,
         "ok": len(runs) == 1 and runs[0]["business"] == "posted" and runs[0]["status"] == "done"
         and str(runs[0]["consent"] or "").startswith(f"guide:{runs[0]['name']}:")},
        {"case": "答案记在这家公司名下：样品用途的单据簿、盘点科目、增值税登记状态", "seen": got,
         "ok": bool(kept.get(("stock_book", "stock_book:sample"))) and any(kind == "account" and "TK" in subject for kind, subject in kept)
         and got.get("vat") in ("yes", "no")},
        {"case": "从开卡到提交没有问过税务局（连不上时会卡几十秒，12-23）", "seen": got["asked_tax_office"], "ok": got["asked_tax_office"] == 0},
        {"case": "出库单、盘点不再停在要人选", "seen": got["state"], "ok": not waiting},
    ]


def cleanup(lab, manifest, params):
    if params.get("clean"):
        lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.express import facts
from pearnly_erp_portal.inventory import api
facts.save({params['book']!r}, json.loads({json.dumps(params['book_before'], ensure_ascii=False)!r}))
frappe.set_user({USER!r})
if frappe.db.exists("Pearnly Assistant Session", {{"session_id": {params['clean']!r}}}):
    sessions.delete({params['clean']!r})
frappe.set_user("Administrator")
for doctype, name in (("ERP Stock Entry", {params['out']!r}), ("ERP Stock Count", {params['count']!r}), ("ERP POS Day Summary", {params['day']!r})):
    job = frappe.db.get_value(doctype, name, "ledger_job")
    if job and frappe.db.exists(jobs.JOB, job):
        jobs.cancel(job, "voided")
    frappe.db.set_value(doctype, name, {{"ledger_state": "", "ledger_reason": "", "ledger_needed": None, "ledger_job": None}})
frappe.db.commit()
for name in ({params['out']!r}, {params['adjust']!r}):
    if frappe.db.get_value("ERP Stock Entry", name, "status") == "submitted":
        api.api_void_stock_entry(name=name)
frappe.db.delete("ERP POS Day Summary", {{"name": {params['day']!r}}})
frappe.db.delete("ERP Stock Count", {{"name": {params['count']!r}}})
frappe.db.delete("ERP Express Choice", {{"company": {params['company']!r}, "kind": "stock_book", "subject": "stock_book:sample"}})
frappe.db.delete("ERP Express Choice", {{"company": {params['company']!r}, "kind": "account", "subject": ["like", "stock:TK%"]}})
frappe.db.delete("ERP Express Choice", {{"company": {params['company']!r}, "kind": ["in", ["item", "negallow"]], "subject": "stock|" + {params['product']!r}}})
frappe.db.commit()
print("{{}}")
""")
    intake_flow.cleanup(lab, manifest, params)
