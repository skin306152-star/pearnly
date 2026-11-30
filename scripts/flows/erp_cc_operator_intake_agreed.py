"""流程用例：同 `erp_cc_operator_intake`（采购票、物料行认不出），但**不点开始前卡片**，直接说写入（11-30 云端真机 DG-TEST-2106-01）。

票上的行物料只有预选「新建并入库」、付款只有预选「现金」：写入计划照共用契约把这张判可写、复述给用户，用户说「录吧」后，计划把复述过的
预选当作人定的一并交给代录（`assistant.write_plan.agreed_answers`），收单记录照它记下、提交成 ERP 采购单并交进写账。原来：开录判
「部分行未选物料」整张不交，任务转「需要处理」，再写一次被判「请求无效」，循环。预选只用这一次：付款不按这个供应商记住。
"""
from __future__ import annotations

import json

import erp_cc_operator_intake as purchase
from erp_cc_operator_intake import CARD, USER, cleanup  # noqa: F401  同一套准备与收尾
from cc_lib import JS

TITLE = "ERP CC 代录放票、不点开始前卡片直接写入：计划复述过的预选（新建物料、现金）随开始交下，提交成 ERP 采购单（11-30 云端真机循环）"


def prepare(lab, manifest):
    return purchase.prepare(lab, manifest, new_item=True, one_group=True)


def steps(params, camera_code=None):
    tag = params["tag"]
    plan_line = tag + " 写入 [lab-tool]" + json.dumps({"name": "pearnly_write_plan", "input": {}}) + "[/lab-tool]"
    full = purchase.steps(params, camera_code)
    by = {step["name"]: step for step in full}
    return [
        # 同真机：先说一句要录，开始前卡片出来（不点它）
        by["开始前卡片"],
        {"name": "建写入计划", "js": JS + f"const sent=await say({json.dumps(plan_line)}); "
         "await until(()=>!!toolResult('pearnly_write_plan'),240); const r=toolResult('pearnly_write_plan')||{}; "
         "await until(()=>!!q('button.aui-composer-send'),80); "
         "return {sent, status: r.status||'', plan: r.plan||'', documents: r.documents||[], skipped: r.skipped||[]};"},
        by["开始"],
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    card, planned, started = (by.get(k) or {} for k in ("开始前卡片", "建写入计划", "开始"))
    doc_id = params["doc_id"]
    handed = {row.get("doc_id"): row for row in started.get("handed") or []}
    return [
        {"case": "the start card shows the unanswered questions", "seen": {k: card.get(k) for k in ("got", "question")},
         "ok": card.get("got") is True},
        {"case": "without clicking the card the plan still writes the ticket with its proposals", "seen": planned,
         "ok": planned.get("status") == "ready" and doc_id in (planned.get("documents") or [])},
        {"case": "starting hands the ticket in (not held as Some lines have no product yet)", "seen": started,
         "ok": started.get("status") == "started" and handed.get(doc_id, {}).get("status") in ("sent", "queued")},
    ]


def verify(lab, manifest, params, camera_code=None):
    checks = purchase.verify(lab, manifest, params, camera_code)
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import choices, operator
row = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, ["result", "direction", "company"], as_dict=True)
subject = operator.payment_subject(row.direction, json.loads(row.result or "{{}}"))
print(json.dumps({{"remembered": choices.chosen(row.company, operator.PAYMENT_KIND, subject) or ""}}))
""")
    return checks + [
        {"case": "the proposed payment is used for this ticket only, not remembered for the supplier", "saved": got,
         "ok": got.get("remembered") == ""},
    ]
