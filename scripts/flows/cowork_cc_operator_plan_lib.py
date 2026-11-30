"""Cowork 代录对话里打字建写入计划、开始（11-30 云端真机循环的两格，ERP 那两格见 `erp_cc_operator_intake_agreed` / `erp_cc_operator_rehand`）：

- ``agreed``：开始前卡片不点，直接说写入——计划照写账判定算出这张、开始时把计划复述过的预选随交单一并交下（`write_plan.agreed_answers`，
  Cowork 交单本来就照预选推，这一格守着共用改动不改 Cowork 的行为），交进这个代录任务、推送进入在途；记住的选择不多不少。
- ``rehand``：准备时照正式函数把任务推到「交过一次、这张没录成」（`tasks.attach` 记下失败），同一任务里再建计划、再说录吧：这张在任务里
  重交（`express_operator.tasks.rehand`），不再「请求无效」。

造数据见 `cowork_operator_lib.py`（产品自己的函数 + 合成账套与写入端，不连 Express）：一张识别好的采购单，付款与科目已记住。
模型调用换成实验室的假智能体（原文带 ``[lab-tool]`` 照真实引擎调工具）。跑完删会话（连任务）并清掉造的数据。
"""
from __future__ import annotations

import json
import uuid

from cc_lib import JS
from cowork_operator_lib import BASE, CLEANUP, SUBJECT

USER = "admin@cowork.regression"
FIRST_REASON = "flow: not entered the first time"
# 实验栈没有能写这份合成账套的电脑：产品交单照实回「没有可写入该账套的电脑」（未完成）。这两格守的是「交到了产品、产品给了真实结论」，
# 不是推送写成（推送由 `cowork.pending.operator` 等流程守）：不再是「请求无效」、行上是产品这一次的原因


def prepare(lab, manifest, scenario):
    site = manifest["site"]
    lab.python(site, f'frappe.db.set_value("User", {USER!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    ref, tag = "FLOW-OP-" + uuid.uuid4().hex[:6].upper(), "op" + uuid.uuid4().hex[:6]
    out = lab.python(site, CLEANUP + BASE + f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
name = recognized({ref!r})
frappe.set_user({USER!r})
made = sessions.create(project=company["id"], period=period, mode="operator")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {tag!r})
if {scenario!r} == "rehand":
    # 同那晚副本：第一次交单这张没录成，任务转「需要处理」、这一行「未完成」
    tasks.attach(made["task"], [{{"doc_id": name, "status": "failed", "reason": {FIRST_REASON!r}}}], {{}}, "")
remembered = frappe.db.count("Cowork Express Choice", {{"subject": {SUBJECT!r}}})
frappe.db.commit()
print(json.dumps({{"company": company["id"], "doc": name, "session": made["id"], "task": made["task"], "remembered": remembered}}))
""")
    return {**out, "ref": ref, "tag": tag, "scenario": scenario, "cases": []}


def steps(params, camera_code=None):
    tag = params["tag"]
    plan_line = tag + " 写入 [lab-tool]" + json.dumps({"name": "pearnly_write_plan", "input": {}}) + "[/lab-tool]"
    return [
        {"name": "建写入计划", "shot": True, "file": "1-plan", "js": JS + "await until(composerReady,240); "
         f"const sent=await say({json.dumps(plan_line)}); "
         "await until(()=>!!toolResult('pearnly_write_plan'),240); const r=toolResult('pearnly_write_plan')||{}; "
         "await until(()=>!!q('button.aui-composer-send'),80); "
         "return {sent, status: r.status||'', plan: r.plan||'', documents: r.documents||[], skipped: r.skipped||[]};"},
        {"name": "开始", "shot": True, "file": "2-started", "js": JS +
         "const planId=(toolResult('pearnly_write_plan')||{}).plan||''; if(!planId) return {error:'no plan'}; "
         f"const line={json.dumps(tag + ' 录吧 [lab-tool]')}+JSON.stringify({{name:'pearnly_write_start', input:{{plan:planId}}}})+'[/lab-tool]'; "
         "const sent=await say(line); await until(()=>!!toolResult('pearnly_write_start'),240); const r=toolResult('pearnly_write_start')||{}; "
         "return {sent, status: r.status||'', documents: r.documents||[], handed_status: (r.handed||{}).status||'', "
         "handed: ((r.handed||{}).results||[]).map(x=>({doc_id:x.doc_id, status:x.status, reason:String(x.reason||'').slice(0,120)})), "
         "skipped: (r.handed||{}).skipped||[], error: String(r.error||r.message||'').slice(0,200)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    planned, started = by.get("建写入计划") or {}, by.get("开始") or {}
    doc = params["doc"]
    handed = {row.get("doc_id"): row for row in started.get("handed") or []}
    return [
        {"case": "the plan writes the recognized document", "seen": planned,
         "ok": planned.get("status") == "ready" and doc in (planned.get("documents") or [])},
        {"case": "starting hands it in to the product within the operator task (no Invalid request, a real result)",
         "seen": started,
         "ok": started.get("status") == "started" and not started.get("handed_status") and not started.get("error")
         and bool(handed.get(doc, {}).get("status")) and FIRST_REASON not in str(handed.get(doc, {}).get("reason") or "")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Pearnly Express Operator Task Document", filters={{"parent": {params['task']!r}, "doc_id": {params['doc']!r}}},
                      fields=["state", "reason"])
print(json.dumps({{"rows": [dict(r) for r in rows],
                  "status": frappe.db.get_value("Pearnly Express Operator Task", {params['task']!r}, "status"),
                  "remembered": frappe.db.count("Cowork Express Choice", {{"subject": {SUBJECT!r}}}),
                  "pushed": frappe.db.get_value("Cowork OCR History", {params['doc']!r}, "last_push_status") or ""}}, default=str))
""")
    rows = got.get("rows") or []
    return [
        {"case": "the task carries the document with the product's own result of this hand-in", "saved": got,
         "ok": len(rows) == 1 and rows[0].get("state") in ("queued", "not_done", "saved")
         and FIRST_REASON not in str(rows[0].get("reason") or "")},
        {"case": "remembered choices are unchanged (proposals used for this document only)",
         "saved": {"before": params.get("remembered"), "after": got.get("remembered")},
         "ok": got.get("remembered") == params.get("remembered")},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.set_user({USER!r})
task = {params.get('task', '')!r}
if task and frappe.db.exists(tasks.DOCTYPE, task):
    # 排着等电脑的任务不能删（`tasks.delete`）：先标停止（实验栈没有电脑来领）
    frappe.db.set_value(tasks.DOCTYPE, task, "status", "stopped", update_modified=False)
    frappe.db.commit()
if frappe.db.exists("Pearnly Assistant Session", {{"session_id": {params.get('session', '')!r}}}):
    sessions.delete({params.get('session', '')!r})
frappe.db.commit()
print(json.dumps(cleanup()))
""")
