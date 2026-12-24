"""流程用例：代录点「停止」后，一张结果不明、一张已停止 → 只有一张待答卡（主会话 12-23；用户 12-17「同一时刻最多一张待答卡」）。

原来两类各出一张（【重试】/ 核对一张、【继续】一张）。页面上：

- 点「停止」：同一张卡先列要处理的（结果不明那张），后一段列已停止的，次按钮【继续】；
- 点【继续】：只交回已停止的那张；卡留着，只剩结果不明那张，它没有被带走、写账件也没动。

准备与清理借 ``cc_operator_stop_lost``（电脑领走后没回执的那一件）。只用 new 数据集。
"""
from __future__ import annotations

import json

import cc_operator_stop_lost as base
from cc_lib import JS

TITLE = "代录点停止后一张结果不明、一张已停止：并成一张待答卡，点【继续】只交已停止的那张、卡留着"
USER = base.USER
cleanup = base.cleanup


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    halted = next(name for name in params["docs"][:2] if name != params["lost_doc"])
    return {**params, "halted": halted, **lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push
frappe.set_user({USER!r})
halted = {halted!r}
# 另一张：排在写账队列里、没有电脑领走过
job = frappe.db.get_value(push.PURCHASE, halted, "ledger_job")
frappe.db.set_value("Pearnly CC Job", job, {{"status": "queued", "reason": "", "attempt": 0, "fence": 0, "route_device": None, "last_device": None,
                    "meta_json": None, "lease_device": None, "lease_expires_at": None, "writing_key": None}}, update_modified=False)
frappe.db.set_value(push.PURCHASE, halted, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}, for_update=True)
task.documents = [row for row in task.documents if row.doc_id != "P:" + halted]
task.append("documents", {{"doc_id": "P:" + halted, "ref": halted, "party": "HALTED", "doc_group": "purchase", "state": "queued",
                           "queued_at": frappe.utils.now_datetime()}})
task.status, task.finished_at = "queued", None
task.flags.ignore_permissions = True
task.save()
frappe.db.commit()
print(json.dumps({{"halted_job": job}}))
""")}


LOOK = ("const look=()=>({cards: qa('[data-slot=\"cc-askq\"],[data-slot=\"cc-op-choose\"],[data-slot=\"cc-op-resume\"]')"
        ".filter(e=>e.matches('div')&&seen(e)&&[...e.querySelectorAll('button')].some(b=>!b.disabled&&b.dataset.slot!=='cc-card-detail-toggle')&&!e.parentElement.closest('[data-slot=\"cc-askq\"]')).length, "
        "stopped: qa('[data-slot=\"cc-op-stopped\"]').filter(seen).map(e=>e.innerText.trim()), "
        "resume: qa('button[data-slot=\"cc-op-resume\"]').filter(seen).map(e=>e.innerText.trim()), text: q('.aui-thread-root')?.innerText.slice(-1500)||document.body.innerText.slice(-1500)}); ")


def steps(params, camera_code=None):
    return [
        {"name": "点停止", "shot": True, "file": "1-one-card",
         "js": JS + LOOK + "await until(()=>q('[data-stop]'),160); q('[data-stop]')?.click(); "
         "const both=await until(()=>q('[data-slot=\"cc-op-stopped\"]'),120); await sleep(800); return {both, ...look()};"},
        {"name": "点继续", "shot": True, "file": "2-left",
         "js": JS + LOOK + "const b=qa('button[data-slot=\"cc-op-resume\"]').find(seen); if(!b) return {error:'no continue'}; b.click(); "
         "const gone=await until(()=>!q('[data-slot=\"cc-op-stopped\"]'),160); await sleep(1500); return {gone, ...look()};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    both, left = by.get("点停止") or {}, by.get("点继续") or {}
    return [
        {"case": "只有一张等人的卡：前面是结果不明那张，后一段是已停止的那张，带【继续】", "seen": both,
         "ok": bool(both.get("both")) and both.get("cards") == 1 and len(both.get("resume") or []) == 1
         and len(both.get("stopped") or []) == 1 and params["halted"] in both["stopped"][0] and params["lost_doc"] not in both["stopped"][0]},
        {"case": "点【继续】后卡留着、只剩结果不明那张，没有【继续】了", "seen": left,
         "ok": bool(left.get("gone")) and left.get("cards") == 1 and not left.get("resume") and params["lost_doc"] in json.dumps(left.get("text"), ensure_ascii=False)},
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push
rows = {{r.doc_id: [r.state, r.reason] for r in frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}).documents}}
jobs = lambda name: [[r.name, r.status] for r in frappe.get_all("Pearnly CC Job", filters={{"source_name": name}}, order_by="creation asc", fields=["name", "status"])]
print(json.dumps({{"rows": rows, "lost": jobs({params["lost_doc"]!r}), "halted": jobs({params["halted"]!r})}}, default=str))
""")
    lost, halted = seen["rows"]["P:" + params["lost_doc"]], seen["rows"]["P:" + params["halted"]]
    live = [row for row in seen["halted"] if row[1] != "cancelled"]
    return [
        {"case": "结果不明那张没有被【继续】带走：还是结果不明，只有原来那一件、没有再派", "seen": [lost, seen["lost"]],
         "ok": lost[0] == "not_done" and lost[1].endswith("result_unknown") and seen["lost"] == [[params["lost_job"], "manual"]]},
        # 代录只钉发起人自己的电脑（12-22）：实验栈没有他能写的电脑时先等电脑、不排件；有就只排一件
        {"case": "已停止那张交回去了：排着一件，或在等他的电脑；没有多出一件", "seen": [halted, seen["halted"]],
         "ok": halted[0] == "queued" and ([row[1] for row in live] == ["queued"] or (not live and halted[1] == "waiting_for_cc"))},
    ]
