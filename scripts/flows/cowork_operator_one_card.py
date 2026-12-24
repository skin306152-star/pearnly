"""流程用例：Cowork 代录一张推送结果不明、一张已停止 → 只有一张待答卡（同 ``cc_operator_one_card``，主会话 12-23；卡由共用层
`pearnly_core.express_operator.feed` 出，两产品同一份）。这里走另一个方向：先核对结果不明那张。

- 打开这段代录会话：同一张卡先问结果不明那张「没有入账 / 已入账」，后一段列已停止的那张，次按钮【继续】；
- 选「已入账」提交：推送记录照「核对」落成已入账；卡换成只剩已停止那张的【继续】。

造数据见 ``cowork_operator_lib``（产品自己的函数 + 合成写入端，不连 Express）。
"""
from __future__ import annotations

import uuid

from cc_lib import JS
from cc_operator_one_card import LOOK
from cowork_operator_lib import BASE, CLEANUP

TITLE = "Cowork 代录一张推送结果不明、一张已停止：并成一张待答卡，核对完结果不明那张后【继续】留着"
USER = "admin@cowork.regression"


def prepare(lab, manifest):
    ref = "FLOW-ONE-" + uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], CLEANUP + BASE + f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.db.set_value("User", {USER!r}, "language", "zh")
name, halted = recognized({ref + "-1"!r}), recognized({ref + "-2"!r})
record = prepared(name)
native.lease(record, context=context_of(record), adapter=writer, now=datetime.now(timezone.utc) - timedelta(hours=1))
frappe.db.commit()
native.recover_expired(record, context=context_of(record), adapter=writer, now=datetime.now(timezone.utc))
frappe.db.commit()
made = sessions.create(project=company["id"], period=period, mode="operator")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {ref!r})
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, made["task"], for_update=True)
now = frappe.utils.now_datetime().replace(microsecond=0)
task.title, task.status, task.started_at, task.finished_at = {ref!r}, "attention", now, now
for doc, number, why in ((name, "-1", tasks.RESULT_UNKNOWN), (halted, "-2", tasks.STOPPED_REASON)):
    task.append("documents", {{"doc_id": doc, "ref": {ref!r} + number, "party": "Flow seller", "doc_group": "purchase", "state": "not_done",
                               "reason": why, "queued_at": now, "done_at": now}})
task.flags.ignore_permissions = True
task.save()
frappe.db.commit()
print(json.dumps({{"session": made["id"], "task": made["task"], "doc": name, "halted": halted, "record": record}}))
""")
    return {**out, "ref": ref}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + f"""
from pearnly_core.assistant import sessions
frappe.set_user({USER!r})
if {params.get("session", "")!r}:
    sessions.delete({params.get("session", "")!r})
cleanup()
print("{{}}")
""")


def steps(params, camera_code=None):
    return [
        {"name": "打开会话", "shot": True, "file": "1-one-card",
         "js": JS + LOOK + "const both=await until(()=>q('[data-slot=\"cc-op-stopped\"]'),160); await sleep(800); return {both, ...look()};"},
        {"name": "核对成已入账", "shot": True, "file": "2-left",
         "js": JS + LOOK + "const card=()=>q('[data-slot=\"cc-op-stopped\"]')?.closest('[data-slot=\"cc-askq\"]'); if(!card()) return {error:'no card'}; "
         "const pick=[...card().querySelectorAll('[role=\"radio\"],[role=\"option\"],[role=\"checkbox\"],button,label')].filter(seen).find(e=>/^已入账/.test(e.innerText.trim())||e.getAttribute('aria-label')==='已入账'); "
         "if(!pick) return {error:'no option', text: card().innerText}; pick.click(); await sleep(400); q('[data-slot=\"cc-askq-next\"]')?.click(); "
         "const gone=await until(()=>!q('[data-slot=\"cc-op-stopped\"]')&&qa('button[data-slot=\"cc-op-resume\"]').some(seen),160); await sleep(1000); return {gone, ...look()};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    both, left = by.get("打开会话") or {}, by.get("核对成已入账") or {}
    one, two = params["ref"] + "-1", params["ref"] + "-2"
    return [
        {"case": "只有一张等人的卡：问结果不明那张（写明先核对、不露原因码），后一段是已停止的那张，带【继续】", "seen": both,
         "ok": bool(both.get("both")) and both.get("cards") == 1 and both.get("resume") == ["继续"]
         and len(both.get("stopped") or []) == 1 and two in both["stopped"][0] and one not in both["stopped"][0]
         and "请先" in (both.get("text") or "") and "result_unknown" not in (both.get("text") or "")},
        {"case": "核对完结果不明那张：卡还是一张，只剩已停止那张的【继续】", "seen": left,
         "ok": bool(left.get("gone")) and left.get("cards") == 1 and left.get("resume") == ["继续"] and not left.get("stopped")},
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
print(json.dumps({{"rows": {{r.doc_id: [r.state, r.reason] for r in frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}).documents}},
                  "record": frappe.db.get_value("Cowork Push Record", {params["record"]!r}, ["status", "result_unknown"]),
                  "halted": frappe.db.count("Cowork Push Record", {{"history": {params["halted"]!r}}})}}, default=str))
""")
    return [{"case": "结果不明那张核对成已入账；已停止那张没有动、没有推", "seen": seen,
             "ok": seen["rows"][params["doc"]][0] == "saved" and seen["record"] == ["success", 0]
             and seen["rows"][params["halted"]] == ["not_done", "[OPERATOR_STOPPED]"] and seen["halted"] == 0}]
