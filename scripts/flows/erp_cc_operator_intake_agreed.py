"""流程用例：同 `erp_cc_operator_intake`（采购票、物料行认不出），但**不点开始前卡片**，直接说写入（11-30 云端真机 DG-TEST-2106-01）。

11-30 修的循环：付款只有预选「现金」时，写入计划照共用契约把这张判可写、复述给用户，用户说「录吧」后，计划把复述过的预选当作人定的
一并交给代录（`assistant.write_plan.agreed_answers`），收单记录照它记下、提交成 ERP 采购单并交进写账。原来：开录判「部分行未选物料」
整张不交，任务转「需要处理」，再写一次被判「请求无效」，循环。预选只用这一次：付款不按这个供应商记住。

物料题口径变了（提问重做：用户 12-16「存货题不预选，必须点一次」、12-17「ERP 物料题保留历史推荐但不预选」）：物料行不再有预选，
不点卡时计划回 ``nothing_to_write · undecided_items``（测试前提随口径改，主会话 12-18 同意）。现在的走法：
1. 准备：这家供应商以前在 ERP 记过同名行（一张已提交的采购单，行物料 = 一件已有物料），卡上物料题那一项标「推荐」、不选中；
2. 不点卡片先说写入：计划不写这张，原因 ``undecided_items``；
3. 只答物料题（选「新建并入库」，同卡片 / LINE 记答案的同一个接口 `express_operator.api.remember`）：付款没答，计划仍不写
   （用户 12-23「都不预选」；原来付款预选「现金」随开始交下）；
4. 再答付款「现金」：计划写这张，提交成 ERP 采购单、交进写账，付款按这家记住。
"""
from __future__ import annotations

import json

import erp_cc_operator_intake as purchase
from erp_cc_operator_intake import CARD, USER  # noqa: F401  同一套准备与收尾
from cc_lib import JS

TITLE = "ERP CC 代录放票：物料题带历史推荐不预选、付款题不预选（用户 12-23），缺哪题都不写；两题都答了，开始交下、提交成 ERP 采购单（11-30 云端真机循环）"
HISTORY = "PUR-FLOW-AG-"  # 准备时造的那张历史采购单（编号前缀 + 标签，收尾删）


def prepare(lab, manifest):
    params = purchase.prepare(lab, manifest, new_item=True, one_group=True)
    # 这家供应商以前在 ERP 记过同名行：一张已提交的采购单，行物料是这家公司的一件已有物料（`operator._line_history` 按单头供应商名、
    # 已提交、行品名找）。直接落库，不走提交（不进写账队列）
    made = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import operator
co, tag = {params['company']!r}, {params['tag']!r}
# 同 `erp_cc_operator_intake` 认成的那件：这家公司从 Express 同步来的一件启用物料
product = frappe.db.get_value("ERP Product", {{"express_company": co, "express_code": ["is", "set"], "is_active": 1}}, "name")
name = {HISTORY!r} + tag.upper()
doc = frappe.new_doc("Purchase Document")
doc.update({{"name": name, "doc_kind": "purchase_invoice", "company": co, "supplier_name": "flow intake supplier " + tag,
            "doc_date": frappe.utils.add_days(frappe.utils.today(), -30), "status": "submitted", "currency": "THB", "fx_rate": 1}})
doc.db_insert()
line = frappe.new_doc("Purchase Line")
line.update({{"parent": name, "parenttype": "Purchase Document", "parentfield": "lines", "idx": 1, "description": "ของใหม่ " + tag,
             "item_type": "goods", "product": product, "qty": 1, "unit_price": 100}})
line.db_insert()
frappe.db.commit()
print(json.dumps({{"history": name, "hint": product, "hint_name": frappe.db.get_value("ERP Product", product, "product_name") or product,
    "pay_subject": operator.payment_subject("purchase", json.loads(frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "result") or "{{}}"))}}))
""")
    return {**params, **made}


def cleanup(lab, manifest, params):
    purchase.cleanup(lab, manifest, params)
    if params.get("history"):
        lab.python(manifest["site"], f"""
frappe.db.delete("Purchase Line", {{"parent": {params['history']!r}, "parenttype": "Purchase Document"}})
frappe.db.delete("Purchase Document", {{"name": {params['history']!r}}})
frappe.db.commit()
print("{{}}")
""")


def _plan(tag):
    plan_line = tag + " 写入 [lab-tool]" + json.dumps({"name": "pearnly_write_plan", "input": {}}) + "[/lab-tool]"
    # 按条数等新的一条（同一段对话里会建两次计划，不读到上一次的）
    return (JS + "const plans=()=>qa('[data-role=\"assistant\"]').filter(e=>e.innerText.includes('pearnly_write_plan {')).length; "
            f"const before=plans(); const sent=await say({json.dumps(plan_line)}); "
            "await until(()=>plans()>before&&!!toolResult('pearnly_write_plan'),240); const r=toolResult('pearnly_write_plan')||{}; "
            "await until(()=>!!q('button.aui-composer-send'),80); "
            "return {sent, status: r.status||'', plan: r.plan||'', documents: r.documents||[], skipped: r.skipped||[]};")


def steps(params, camera_code=None):
    tag = params["tag"]
    full = purchase.steps(params, camera_code)
    by = {step["name"]: step for step in full}
    pay = {"kind": "payment", "subject": params["pay_subject"], "value": "cash", "label": "flow"}
    item = {"kind": "item", "subject": f"erp-intake:{params['intake']}:0", "value": "__new__", "label": "ของใหม่ " + tag}
    return [
        # 同真机：先说一句要录，开始前卡片出来（不点它）
        by["开始前卡片"],
        # 翻一遍卡上的题（只看、不点）：物料题那一页各选项的勾选与「推荐」标
        {"name": "看物料题", "shot": True, "file": "1-item", "js": JS +
         f"const c=()=>{CARD}; const pages=[]; for(let k=0;k<8;k++){{ const d=c(); if(!d) break; "
         " const qn=d.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||''; "
         " pages.push({q: qn, options: [...d.querySelectorAll('[data-slot=\"cc-askq-option\"]')].map(o=>({text: o.innerText.trim(), "
         "  checked: o.getAttribute('aria-checked')==='true'||o.hasAttribute('data-checked'), badge: !!o.querySelector('[data-slot=\"badge\"]')}))}); "
         " const next=[...d.querySelectorAll('[data-slot=\"cc-askq-pager\"] button')].pop(); if(!next||next.disabled||next.dataset.slot==='cc-askq-original') break; "
         " next.click(); await until(()=>(c()?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'')!==qn,40); await sleep(300); } "
         "return {pages};"},
        {"name": "不点卡片先写入", "js": _plan(tag)},
        # 只答物料题（卡片 / LINE 记答案的同一个接口），付款不点
        {"name": "只答物料题", "js": JS +
         f"const r=await call('pearnly_core.express_operator.api.remember', {{company: {json.dumps(params['company'])}, "
         f"answers: JSON.stringify({{{json.dumps(params['doc_id'])}: [{json.dumps(item)}]}}), task: {json.dumps(params.get('task') or '')}}}, true); "
         "return {saved: r===undefined?null:r};"},
        {"name": "付款没答先写入", "js": _plan(tag)},
        {"name": "答付款", "js": JS +
         f"const r=await call('pearnly_core.express_operator.api.remember', {{company: {json.dumps(params['company'])}, "
         f"answers: JSON.stringify({{{json.dumps(params['doc_id'])}: [{json.dumps(pay)}]}}), task: {json.dumps(params.get('task') or '')}}}, true); "
         "return {saved: r===undefined?null:r};"},
        {"name": "建写入计划", "js": _plan(tag)},
        by["开始"],
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    card, seen, before, planned, started = (by.get(k) or {} for k in ("开始前卡片", "看物料题", "不点卡片先写入", "建写入计划", "开始"))
    doc_id = params["doc_id"]
    handed = {row.get("doc_id"): row for row in started.get("handed") or []}
    items = [page for page in seen.get("pages") or [] if any("新建" in (o.get("text") or "") for o in page.get("options") or [])]
    hinted = [o for page in items for o in page.get("options") or [] if params.get("hint_name") and params["hint_name"] in (o.get("text") or "")]
    return [
        {"case": "the start card shows the unanswered questions", "seen": {k: card.get(k) for k in ("got", "question")},
         "ok": card.get("got") is True},
        # 用户 12-17「ERP 物料题保留历史推荐但不预选」：这家以前记成的那件标「推荐」，物料题一项都没勾
        {"case": "the item question marks the supplier's earlier item as recommended without selecting anything", "seen": seen,
         "ok": len(items) == 1 and len(hinted) == 1 and hinted[0].get("badge") is True
         and not any(o.get("checked") for o in items[0].get("options") or [])},
        # 用户 12-16「存货题不预选，必须点一次」：不点卡，这张不写，原因「待选择」
        {"case": "without answering the item question the plan does not write the ticket (undecided items)", "seen": before,
         "ok": before.get("status") == "nothing_to_write" and doc_id not in (before.get("documents") or [])
         and any(row.get("doc_id") == doc_id and row.get("reason") == "undecided_items" for row in before.get("skipped") or [])},
        # 记答接口只收 POST、回 {saved: n}（n 是 Express 那边记了几项，记录自己的物料行不计）：回了对象就是收下了
        {"case": "answering only the item question is saved", "seen": by.get("只答物料题"),
         "ok": isinstance((by.get("只答物料题") or {}).get("saved"), dict)},
        {"case": "with the item answered and the payment not answered the plan does not write the ticket (no payment is proposed)",
         "seen": by.get("付款没答先写入") or {},
         "ok": doc_id not in ((by.get("付款没答先写入") or {}).get("documents") or [])
         and any(row.get("doc_id") == doc_id and row.get("reason") == "undecided_items" for row in (by.get("付款没答先写入") or {}).get("skipped") or [])},
        {"case": "with the item and the payment answered the plan writes the ticket", "seen": planned,
         "ok": planned.get("status") == "ready" and doc_id in (planned.get("documents") or [])},
        {"case": "starting hands the ticket in (not held as Some lines have no product yet)", "seen": started,
         "ok": started.get("status") == "started" and handed.get(doc_id, {}).get("status") in ("sent", "queued")},
    ]


def verify(lab, manifest, params, camera_code=None):
    checks = purchase.verify(lab, manifest, params, camera_code)
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import book_match, choices, operator
row = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, ["result", "direction", "company", "is_paid", "payment_method"], as_dict=True)
subject = operator.payment_subject(row.direction, json.loads(row.result or "{{}}"))
print(json.dumps({{"remembered": choices.chosen(row.company, operator.PAYMENT_KIND, subject, book_match.answer_key(row.company)) or "",
                  "is_paid": row.is_paid, "payment_method": row.payment_method or ""}}))
""")
    return checks + [
        {"case": "the payment answered (cash) went in with the start", "saved": got,
         "ok": got.get("is_paid") == 1 and got.get("payment_method") == "cash"},
        {"case": "the payment answered is remembered for the supplier", "saved": got,
         "ok": got.get("remembered") == "cash"},
    ]
