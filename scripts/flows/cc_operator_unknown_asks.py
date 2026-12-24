"""流程用例：ERP 代录结果不明、原来那台电脑核不了 → 对话里的卡与代录开始前的卡都问「没有入账 / 已入账」，同 Cowork（用户 12-24）。

造数与清理借 ``cc_operator_stop_lost``（电脑领走后没回执的那一张）；那台电脑移除掉。页面：卡上一题两个选项，没有【重试】；选「没有入账」
提交 → 换成能【重试】的卡。站点级：开始前那张卡对这种单出同一题（原来不提它是结果不明）；那台电脑能核时不问、照常交，还是那一件。
"""
from __future__ import annotations

import json

import cc_operator_stop_lost as base
from cc_lib import JS

TITLE = "ERP 代录结果不明、原来那台电脑移除了：对话卡与开始前卡都问没有入账 / 已入账；能核时照常交原来那一件（12-24）"
USER = base.USER
cleanup = base.cleanup


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    return {**params, **lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_core.cc_desktop import books, devices, documents, jobs
from pearnly_core.express_operator import api, guide_start, tasks
from pearnly_erp_portal.express import operator, push
frappe.set_user({USER!r})
name, device, company = {params["lost_doc"]!r}, {params["lost_device"]!r}, {params["company"]!r}
doc = "P:" + name
frappe.db.set_value(jobs.JOB, {params["lost_job"]!r}, {{"status": "manual", "attempt": 3}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name({params["lost_job"]!r}))
period = frappe.utils.nowdate()[:7]
def asked():
    frappe.db.commit()
    made = sessions.create(project=company, period=period, mode="operator")
    frappe.db.commit()
    rows, _groups, skipped = api.waiting(company, period, [], task=made["task"])
    kinds = [q["kind"] for q in guide_start.questions({{"company": company, "session": made["id"], "mode": "operator"}}, [doc], {{"task": made["task"], "period": period}}, [])]
    sessions.delete(made["id"])
    frappe.db.commit()
    return {{"kinds": kinds, "handed": doc in rows, "skipped": [s["reason"] for s in skipped if s["doc_id"] == doc], "status": operator.status(company, [doc])[0]["reason"]}}
book = frappe.get_all("Pearnly CC Book", filters={{"book_key": {params["book"]!r}}}, limit_page_length=1,
                      fields=["path", "company", "tax_id", "branch", "period_start", "period_end", "uid"])[0]
books.replace(device, [{{**book, "writable": True, "period_start": str(book.period_start), "period_end": str(book.period_end)}}], devices.now())
frappe.db.set_value(documents.DEVICE, device, {{"last_seen_at": devices.now(), "max_payload_version": 99}}, update_modified=False)
frappe.db.set_value(jobs.JOB, {params["lost_job"]!r}, "cancel_requested", "x", update_modified=False)
able = asked()
frappe.db.set_value(documents.DEVICE, device, {{"retired_at": frappe.utils.now_datetime(), "token_digest": None}}, update_modified=False)
asks = asked()
tasks.settle({params["task"]!r})
frappe.db.commit()
print(json.dumps({{"able": able, "asks": asks}}))
""")}


LOOK = ("const look=()=>{const c=qa('div[data-slot=\"cc-askq\"]').find(seen); return {asks: qa('div[data-slot=\"cc-askq\"]').filter(seen).length, "
        "question: c?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', "
        "options: [...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])].map(o=>o.innerText.replace(/\\s+/g,' ').trim()), "
        "retry: qa('button[data-slot=\"cc-op-retry\"]').filter(seen).length};}; ")


def steps(params, camera_code=None):
    return [
        {"name": "问人", "shot": True, "file": "1-ask", "js": JS + LOOK + "await until(()=>q('[data-slot=\"cc-askq-option\"]'),200); await sleep(1500); return look();"},
        {"name": "没有入账", "shot": True, "file": "2-answered", "js": JS + LOOK +
         "const c=qa('div[data-slot=\"cc-askq\"]').find(seen); const o=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])].find(e=>e.innerText.includes('没有入账')); "
         "if(!o) return {error:'no option'}; o.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); o.click(); await sleep(600); "
         "const n=c.querySelector('[data-slot=\"cc-askq-next\"]'); if(n&&!n.disabled&&c.isConnected) n.click(); "
         "const done=await until(()=>look().retry===1&&!look().asks,200); await sleep(1000); return {done, ...look()};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    ask, after = by.get("问人") or {}, by.get("没有入账") or {}
    options = " | ".join(ask.get("options") or [])
    return [
        {"case": "对话卡：一题，没有入账 / 已入账两个选项，没有【重试】", "seen": ask,
         "ok": ask.get("asks") == 1 and "没有入账" in options and "已入账" in options and not ask.get("retry") and params["lost_doc"] in ask.get("question", "")
         and "结果未确认" in ask.get("question", "")},
        {"case": "答没有入账后换成能重试的卡，不再问", "seen": after, "ok": after.get("done") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push
name = {params["lost_doc"]!r}
print(json.dumps({{"jobs": [[r.status, r.reason] for r in frappe.get_all("Pearnly CC Job", filters={{"source_name": name}}, fields=["status", "reason"], order_by="creation asc")],
                  "doc": frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_job"]),
                  "row": [[r.state, r.reason] for r in frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}).documents if r.doc_id == "P:" + name]}}))
""")
    no = "express.confirmed_not_entered"
    return [
        {"case": "原来那台能核：开始前不问，照常在交的单里", "saved": params["able"],
         "ok": params["able"] == {"kinds": [], "handed": True, "skipped": [], "status": "cc_desktop.result_unknown"}},
        {"case": "核不了：开始前那张卡问入没入账，没答之前不交", "saved": params["asks"],
         "ok": params["asks"] == {"kinds": ["operator_resolve"], "handed": False, "skipped": ["last_write_result_unknown"], "status": "push.result_unknown"}},
        {"case": "答了没有入账：原来那件了结，单据停下，任务里是没录成、能再交", "saved": seen,
         "ok": seen["jobs"][-1] == ["cancelled", no] and seen["doc"] == ["held", no, None] and seen["row"] == [["not_done", no]]},
    ]
