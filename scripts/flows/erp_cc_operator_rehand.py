"""流程用例：代录任务交过一次、有一张没录成，同一个任务里再建写入计划、再写入（11-30 云端真机 DG-TEST-2106-01 的循环）。

准备时照正式函数把任务推到「第一次交单这张没录成」的样子（`tasks.attach` 记下产品回的「部分行未选物料」：任务转「需要处理」、这一行
「未完成」，收单记录还没提交、行物料仍是预选「新建」），与那晚副本上的状态一致。页面上：说一句建计划、再说一句录吧——这张在同一个任务里
带着计划复述过的预选重交（`express_operator.tasks.rehand`），提交成 ERP 采购单、交进写账，电脑回执后任务这一行「已入账」。
原来：`api.start` 见任务不在准备中一律「请求无效」，写账件建不出来，CC 又问同一题。

物料题口径变了（提问重做：用户 12-16「存货题不预选，必须点一次」、12-17「ERP 物料题保留历史推荐但不预选」）：行物料不再有预选「新建」，
不答就一直「待选择」（同 `erp_cc_operator_intake_agreed` 12-18 的改法）。所以重交前先答物料题（选「新建并入库」，卡片 / LINE 记答案的
同一个接口 `express_operator.api.remember`），再说一句建计划、录吧——测的仍是「同一个任务里重交、不再请求无效」（集成 12-19）。
付款题 12-23 起也不预选（用户「都不预选」），同 `erp_cc_operator_intake_agreed`：和物料题一起答（12-26）。
"""
from __future__ import annotations

import json

import erp_cc_operator_intake as purchase
from erp_cc_operator_intake import USER, cleanup  # noqa: F401  同一套收尾
from cc_lib import JS

TITLE = "ERP CC 代录交过一次有一张没录成：同一任务里再建计划、再写入，这张带着答案重交、提交成 ERP 采购单（不再「请求无效」）"


def prepare(lab, manifest):
    out = purchase.prepare(lab, manifest, new_item=True, one_group=True)
    made = lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import operator
frappe.set_user({USER!r})
tasks.attach({out['task']!r}, [{{"doc_id": {out['doc_id']!r}, "status": "failed", "reason": operator.UNDECIDED_LINES_TEXT}}], {{}}, "")
frappe.db.commit()
print(json.dumps({{"pay_subject": operator.payment_subject("purchase", json.loads(frappe.db.get_value("ERP LINE Intake", {out['intake']!r}, "result") or "{{}}"))}}))
""")
    return {**out, **made}


def steps(params, camera_code=None):
    tag = params["tag"]
    plan_line = tag + " 再写一次 [lab-tool]" + json.dumps({"name": "pearnly_write_plan", "input": {}}) + "[/lab-tool]"
    started = next(step for step in purchase.steps(params, camera_code) if step["name"] == "开始")
    item = {"kind": "item", "subject": f"erp-intake:{params['intake']}:0", "value": "__new__", "label": "ของใหม่ " + tag}
    pay = {"kind": "payment", "subject": params["pay_subject"], "value": "cash", "label": "flow"}
    return [
        # 物料题（12-16 / 12-17）、付款题（12-23）都不预选：先答这两题，同卡片 / LINE 记答案的接口
        {"name": "答物料与付款题", "js": JS +
         f"await until(composerReady,240); const r=await call('pearnly_core.express_operator.api.remember', {{company: {json.dumps(params['company'])}, "
         f"answers: JSON.stringify({{{json.dumps(params['doc_id'])}: [{json.dumps(item)}, {json.dumps(pay)}]}}), task: {json.dumps(params.get('task') or '')}}}, true); "
         "return {saved: r===undefined?null:r};"},
        {"name": "建写入计划", "shot": True, "file": "1-plan", "js": JS + "await until(composerReady,240); "
         f"const sent=await say({json.dumps(plan_line)}); "
         "await until(()=>!!toolResult('pearnly_write_plan'),240); const r=toolResult('pearnly_write_plan')||{}; "
         "await until(()=>!!q('button.aui-composer-send'),80); "
         "return {sent, status: r.status||'', plan: r.plan||'', documents: r.documents||[], skipped: r.skipped||[]};"},
        {**started, "file": "2-started"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    planned, started = by.get("建写入计划") or {}, by.get("开始") or {}
    doc_id = params["doc_id"]
    handed = {row.get("doc_id"): row for row in started.get("handed") or []}
    return [
        {"case": "answering the item and payment questions is saved", "seen": by.get("答物料与付款题"),
         "ok": isinstance((by.get("答物料与付款题") or {}).get("saved"), dict)},
        {"case": "the ticket not entered the first time is in the new plan", "seen": planned,
         "ok": planned.get("status") == "ready" and doc_id in (planned.get("documents") or [])},
        {"case": "starting again hands it in within the same task instead of Invalid request", "seen": started,
         "ok": started.get("status") == "started" and handed.get(doc_id, {}).get("status") == "queued"},
    ]


def verify(lab, manifest, params, camera_code=None):
    checks = purchase.verify(lab, manifest, params, camera_code)
    got = lab.python(manifest["site"], f"""
print(json.dumps({{"jobs": frappe.db.count("Pearnly CC Job", {{"source_name": frappe.db.get_value("ERP LINE Intake", {params['intake']!r},
                                                                                                    "purchase") or "-"}})}}))
""")
    return checks + [
        {"case": "a write job was created for the document handed in again", "saved": got, "ok": (got.get("jobs") or 0) >= 1},
    ]
