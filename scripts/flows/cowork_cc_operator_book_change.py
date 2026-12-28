"""流程用例：代录的单还没交完，对话的账套换了（12-28 D-211，用户定「换了就停下问一次，答了再继续」）。

造数据同 `cc_operator_conversation_ledger.py`（Cowork，同一税号两本同期账套 T.8、T.9）。代录任务开始时写进 T.8：一张已入账，一张停在等电脑；
这时右栏换成 T.9，后台收尾那一轮照真路径跑一遍（`tasks.settle`）。

1. 页面出「需要处理」卡，一题「账套」：写着 T.8 已入账几张、还有几张，选项只有 T.8 与 T.9，不预选；
2. 选 T.8 → 对话的账套换回 T.8，这题收掉；
3. verify：没有一件推往 T.9；这张的行记着 T.8、不再停在这题上；会话的账套是 T.8。
实验栈的电脑是编的，交出去以后停在哪不在这条里看。不连 Express、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cc_conversation_ledger import EXTRA_CLEANUP, LEDGER_IDS, T8, T9, USER, _mine, cleanup as _cleanup  # noqa: E402
from cc_lib import JS  # noqa: E402
from cc_operator_conversation_ledger import CHAT_MONTH, OCTOBER_SEED  # noqa: E402
from cowork_operator_lib import CLEANUP  # noqa: E402

TITLE = "CC 代录没交完时换了账套（Cowork）：停下问一次写进哪本，答原来那本 → 对话换回去，没有一件写向另一本"
OPTIONS = "[data-slot=\"cc-askq-option\"]"


def prepare(lab, manifest):
    site = manifest["site"]
    lab.python(site, f'frappe.db.set_value("User", {USER!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    ref = "FLOW-BC-" + uuid.uuid4().hex[:6].upper()
    return lab.python(site, _mine(CLEANUP) + EXTRA_CLEANUP + OCTOBER_SEED + LEDGER_IDS + f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
done, waits = recognized({ref!r} + "-1"), recognized({ref!r} + "-2")
frappe.db.set_value("Cowork OCR History", done, {{"last_push_status": "success"}})
made = sessions.create(project=company["id"], period={CHAT_MONTH!r}, mode="operator", ledger=ids[{T8!r}])
now = frappe.utils.now_datetime().replace(microsecond=0)
task = frappe.get_doc(tasks.DOCTYPE, made["task"], for_update=True)
task.title, task.started_at, task.message_at = {ref!r}, now, now
for number, (name, state, reason) in enumerate(((done, "saved", ""), (waits, "queued", tasks.WAITING_FOR_CC)), start=1):
    task.append("documents", {{"doc_id": name, "ref": {ref!r} + "-" + str(number), "party": "Flow seller", "doc_group": "purchase", "state": state,
                               "reason": reason, "queued_at": now, "done_at": now if state == "saved" else None, "handed_ledger": ids[{T8!r}]}})
task.flags.ignore_permissions, task.status = True, "running"
task.save()
frappe.db.commit()
# 右栏换成 T.9（同一个接口），随后每分钟那一轮的收尾
from pearnly_core.assistant import ledger
ledger.choose(made["id"], ids[{T9!r}], by=ledger.PICKER)
frappe.db.commit()
tasks.settle(made["task"])
frappe.db.commit()
row = [r for r in frappe.get_doc(tasks.DOCTYPE, made["task"]).documents if r.doc_id == waits][0]
print(json.dumps({{"company": company["id"], "title": company["title"], "session": made["id"], "task": made["task"], "waits": waits, "ref": {ref!r},
                  "t8": ids[{T8!r}], "t9": ids[{T9!r}], "stopped": [row.state, row.reason]}}))
""")


def steps(params, camera_code=None):
    return [
        {"name": "出题", "shot": True, "file": "1-question", "js": JS +
         f"await until(()=>q('{OPTIONS}'),240); await sleep(1000); "
         "return {question: q('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', "
         f"options: qa('{OPTIONS}').map(o=>o.querySelector('.cc-askq-label')?.innerText.trim()||''), "
         f"preset: qa('{OPTIONS}').some(o=>o.hasAttribute('data-checked'))}};"},
        {"name": "选原来那本", "shot": True, "file": "2-answered", "js": JS +
         f"const hit=qa('{OPTIONS}').find(o=>/T\\.8/.test(o.innerText)); if(!hit) return {{error:'no option'}}; hit.click(); await sleep(600); "
         "const next=q('[data-slot=\"cc-askq-next\"]'); if(next&&!next.disabled) next.click(); "
         f"let now=''; for(let k=0;k<80;k++){{ now=((await call('pearnly_core.assistant.api.ledgers',{{session_id:{json.dumps(params['session'])}}}))||{{}}).current||''; "
         f"if(now==={json.dumps(params['t8'])}) break; await sleep(500); }} await sleep(2000); "
         "return {current: now, question: q('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||''};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    asked, done = by.get("出题") or {}, by.get("选原来那本") or {}
    text = asked.get("question") or ""
    return [
        {"case": "收尾那一轮没有交，停下等人答", "seen": params.get("stopped"),
         "ok": (params.get("stopped") or [""])[0] == "not_done" and str((params.get("stopped") or ["", ""])[1]).startswith("choice_needed:operator_ledger")},
        {"case": "一题「账套」：写着原来那本已入账 1、还有 1 张；选项只有两本，不预选", "seen": asked,
         "ok": text.startswith("账套") and "T.8" in text and "已入账 1" in text and "还有 1 张" in text
         and len(asked.get("options") or []) == 2 and {"T.8", "T.9"} == {o[-3:] if o[-3:] in ("T.8", "T.9") else next((t for t in ("T.8", "T.9") if t in o), "") for o in asked["options"]}
         and not asked.get("preset")},
        {"case": "选原来那本：对话的账套换回去，这题收掉", "seen": done,
         "ok": done.get("current") == params["t8"] and "还有 1 张" not in (done.get("question") or "")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
row = [r for r in frappe.get_doc(tasks.DOCTYPE, {params['task']!r}).documents if r.doc_id == {params['waits']!r}][0]
print(json.dumps({{"row": [row.state, row.reason, row.handed_ledger],
                  "ledger": frappe.db.get_value("Pearnly Assistant Session", {{"session_id": {params['session']!r}}}, "project_ledger"),
                  "pushed": frappe.get_all("Cowork Push Record", filters={{"history": {params['waits']!r}}}, fields=["account_key", "status"]),
                  "ticket": frappe.db.get_value("Cowork OCR History", {params['waits']!r}, "push_account_set")}}, default=str))
""")
    return [
        {"case": "库里：会话的账套是 T.8，这张的行记着 T.8、不再停在这题上", "saved": got,
         "ok": got["ledger"] == params["t8"] and got["row"][2] == params["t8"] and not str(got["row"][1]).startswith("choice_needed:operator_ledger")},
        {"case": "没有一件推往 T.9", "saved": got["pushed"],
         "ok": all((item["account_key"] or "").upper() != "FLOWT9" for item in got["pushed"]) and (got["ticket"] or "").upper() != "FLOWT9"},
    ]


def cleanup(lab, manifest, params):
    """排着等电脑的代录任务不能删（`tasks.delete`）：先标停止，再删会话与数据（同 `cowork_cc_guide_operator_lib.cleanup`）。"""
    if params.get("task"):
        lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
if frappe.db.exists(tasks.DOCTYPE, {params['task']!r}):
    frappe.db.set_value(tasks.DOCTYPE, {params['task']!r}, "status", "stopped", update_modified=False)
    frappe.db.commit()
print("{{}}")
""")
    _cleanup(lab, manifest, params)
