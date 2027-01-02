"""流程用例：代录在 Express 里留了一张未存完的单 → 卡片与收尾那句都写明是哪张，原因跟对话页面的语言（12-23 真机 D-19：卡上只有
「有一张未存完的单」和【重试】，不说是哪张，人不知道去处理哪一张；重试一次后那句变成账号语言）。

电脑的回执照 CC 桌面版 ``[OPERATOR_PARTIAL_SAVED] <单号>`` 与 ``meta.operator.partial`` 的样子写进写账件，经单据的回写与任务收尾到对话。
对话页面记成中文，账号临时改成泰文。准备与清理借 ``cc_operator_stop_lost``。只用 new 数据集。
"""
from __future__ import annotations

import cc_operator_stop_lost as base
from cc_lib import JS

TITLE = "代录在 Express 留了一张未存完的单：卡片与收尾那句写明单号，原因跟对话页面的语言"
USER = base.USER
NUMBER = "RR-FLOW-LEFT"
cleanup = base.cleanup
REASON = "[OPERATOR_PARTIAL_SAVED] " + NUMBER
OPERATOR = {"reason": "partial_saved", "partial": {"docnum": NUMBER, "missing": ["total", "lines"]}}


def prepare(lab, manifest, reason=REASON, operator=OPERATOR):
    params = base.prepare(lab, manifest)
    lab.keep_fields(manifest["site"], "User", USER, ["language"])
    return {**params, **lab.python(manifest["site"], f"""
from pearnly_core.assistant import toolrun
from pearnly_core.cc_desktop import jobs
from pearnly_core.execution import language
from pearnly_core.express_operator import products, tasks
frappe.db.set_value("User", {USER!r}, "language", "th", update_modified=False)
frappe.clear_cache(user={USER!r})
frappe.set_user({USER!r})
task = {params["task"]!r}
session = frappe.db.get_value(tasks.DOCTYPE, task, "session_id")
frappe.local.lang = "zh"
toolrun.remember_lang(session)
reason = {reason!r}
frappe.db.set_value("Pearnly CC Job", {params["lost_job"]!r}, {{"status": "manual", "reason": reason, "meta_json": json.dumps(
    {{"operator": {operator!r}}})}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name({params["lost_job"]!r}))
frappe.db.commit()
frappe.local.lang = "th"
tasks.settle(task)
frappe.db.commit()
with language.use("zh"):
    said = products.reason_text(reason)
with language.use("th"):
    other = products.reason_text(reason)
print(json.dumps({{"said": said, "other": other, "row": [[r.state, r.docnum] for r in frappe.get_doc(tasks.DOCTYPE, task).documents if r.state != "skipped"]}}))
""")}


def steps(params, camera_code=None):
    return [{"name": "打开对话", "shot": True, "file": "1-left-number",
             "js": JS + "await until(()=>qa('[data-slot=\"cc-op-reason\"]').some(seen),160); await sleep(800); "
             "return {reasons: qa('[data-slot=\"cc-op-reason\"]').filter(seen).map(e=>e.innerText.trim()), "
             "retry: qa('[data-slot=\"cc-op-retry\"]').filter(seen).length, text: document.body.innerText};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "打开对话"), {})
    ends = [line for line in str(seen.get("text") or "").splitlines() if NUMBER in line]
    return [
        {"case": "卡上那张单的原因后面写明留下的单号，原因是对话页面的语言（不是账号的），单号只写一次",
         "seen": {"reasons": seen.get("reasons"), "said": params["said"], "account": params["other"]},
         "ok": params["said"] != params["other"] and seen.get("reasons") == [f"{params['said']} · {NUMBER}"] and seen.get("retry") == 1},
        {"case": "收尾那句也带这个单号", "seen": ends, "ok": len(ends) >= 2},
    ]


def verify(lab, manifest, params, camera_code=None):
    return [{"case": "任务里这张单记着留下的单号", "seen": params["row"], "ok": params["row"] == [["not_done", NUMBER]]}]
