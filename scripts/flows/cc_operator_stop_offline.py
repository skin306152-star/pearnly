"""流程用例：代录在等电脑时点「停止」当场生效（12-22 testerp 真机：等待电脑时点了两次停止没反应，电脑一上线就录进了账套）。

同一个代录任务里两张真采购单：一张的写账件排在队列里、没有电脑领走，一张还没推出去（没有能写的电脑）。页面点停止：

- 停止键收掉，两张都是「已停止」，给「继续」；
- 排着的写账件撤掉：之后那台电脑上线领单，领不到这一件；
- 每分钟那一轮、任务收尾都不再把这两张交出去（代录、直写都不交）。

准备与清理借 ``cc_operator_round``（同一套真采购单与账套资料）。只用 new 数据集。
"""
from __future__ import annotations

import cc_operator_round as base
from cc_lib import JS

TITLE = "代录等电脑时点停止：当场停下、排着的写账件撤掉，电脑上线后领不到"
USER = base.USER


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    return {**params, **lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import contracts, push
frappe.set_user({USER!r})
queued, waiting = {params["docs"][0]!r}, {params["docs"][2]!r}
job = frappe.db.get_value(push.PURCHASE, queued, "ledger_job")
# 这张从没推出去过：它是在对话外提交的，后台稍后会按直写排一件——等那件排出来再撤（撤早了它随后才出来，任务再交时会接回它），
# 再照真实代录交单记上任务号（之后直写的巡检不接）
import time
for _ in range(30):
    if frappe.db.count("Pearnly CC Job", {{"source_name": waiting}}) or \
            frappe.db.get_value(push.PURCHASE, waiting, "ledger_state") not in (None, "", contracts.QUEUED):
        break
    time.sleep(1)
    frappe.db.rollback()
push.claim_task(push.PURCHASE, waiting, {params["task"]!r})
for old in frappe.get_all("Pearnly CC Job", filters={{"source_name": waiting, "status": ["in", ["queued", "manual"]]}}, pluck="name"):
    frappe.db.set_value("Pearnly CC Job", old, "status", "cancelled", update_modified=False)
frappe.db.set_value("Pearnly CC Job", job, {{"status": "queued", "reason": "", "meta_json": None, "last_device": None}}, update_modified=False)
frappe.db.set_value(push.PURCHASE, queued, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
frappe.db.set_value(push.PURCHASE, waiting, {{"ledger_state": "held", "ledger_job": None, "ledger_reason": contracts.NO_WRITER}}, update_modified=False)
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}, for_update=True)
task.documents = [r for r in task.documents if r.doc_id in ("P:" + queued, "P:" + waiting)]
for row in task.documents:
    row.update({{"state": "queued", "done_at": None, "reason": tasks.WAITING_FOR_CC if row.doc_id == "P:" + waiting else ""}})
task.status, task.finished_at = "queued", None
task.flags.ignore_permissions = True
task.save()
frappe.db.commit()
print(json.dumps({{"stop_job": job, "stop_docs": [queued, waiting]}}))
""")}


cleanup = base.cleanup


def steps(params, camera_code=None):
    return [
        {"name": "等电脑", "js": JS + "const stop=await until(()=>q('[data-stop]'),160); return {stop: !!stop};"},
        {"name": "点停止", "js": JS + "q('[data-stop]')?.click(); const gone=await until(()=>!q('[data-stop]'),60); "
         "const card=await until(()=>qa('[data-slot=\"cc-op-resume\"]').filter(seen).length,60); return {gone: !!gone, resume: !!card};"},
    ]


def judge(params, results, camera_code=None):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    return [
        {"case": "等电脑时有停止键", "seen": seen.get("等电脑"), "ok": bool((seen.get("等电脑") or {}).get("stop"))},
        {"case": "点一次停止：停止键收掉、出「继续」", "seen": seen.get("点停止"),
         "ok": bool((seen.get("点停止") or {}).get("gone")) and bool((seen.get("点停止") or {}).get("resume"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push
frappe.set_user({USER!r})
docs = {params["stop_docs"]!r}
def look():
    return {{"job": frappe.db.get_value("Pearnly CC Job", {params["stop_job"]!r}, "status"),
             "docs": [frappe.db.get_value(push.PURCHASE, d, ["ledger_state", "ledger_job", "ledger_reason"]) for d in docs],
             "rows": [(r.state, r.reason) for r in frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}).documents],
             "open": frappe.db.count("Pearnly CC Job", {{"source_name": ["in", docs], "status": ["in", ["queued", "leased"]]}})}}
stopped = look()
# 之后电脑上线：任务收尾、每分钟那一轮都走一遍，仍没有可领的件
tasks.settle({params["task"]!r})
frappe.set_user("Administrator")
push.poll()
frappe.db.commit()
print(json.dumps({{"stopped": stopped, "later": look()}}, default=str))
""")
    stopped, later = seen.get("stopped") or {}, seen.get("later") or {}
    return [
        {"case": "排着的写账件撤掉", "seen": stopped.get("job"), "ok": stopped.get("job") == "cancelled"},
        {"case": "两张都记成已停止", "seen": stopped.get("rows"),
         "ok": [tuple(r) for r in stopped.get("rows") or []] == [("not_done", "[OPERATOR_STOPPED]")] * 2},
        {"case": "电脑上线后没有可领的件（收尾、每分钟那一轮都不再交）", "seen": later,
         "ok": later.get("open") == 0 and later.get("docs") == stopped.get("docs")},
    ]
