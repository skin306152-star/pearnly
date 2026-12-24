"""流程用例：代录电脑领走后断开、没回执（Express 里可能已录进）时点「停止」，再「继续」 → 始终只有一件写账、账套里只有一张
（12-22 第一批冻结后查出：停止会撤掉这一件，再继续就另交一件，可能录出第二张）。

- 页面：这张还在等原来那台电脑，点停止；写账件不撤、转成结果不明（人工），仍钉在原电脑，电脑来领单也领不到它。
- 站点级：点停止后「继续」，还是这一件钉回原电脑去核，不另交；再停止照样转结果不明、单张重试还是这一件；
  停止后原来那台电脑的迟到回执照收，单据照实记单号，前后只有一件写账。
- 迟到的回执落到单据后，这段代录对话里的这张也变成已录入、带单号；再点「重试」回同一个单号，不另交（12-23 真机：单据已写入、
  对话一直「失败 1 张」，会让人去 Express 再录一张）。
- 同一任务另一张也钉在那台、领走过，但电脑回的是「Express 开着、没写进去」又排着：点停止当场撤掉，不当成可能已写。

准备与清理借 ``cc_operator_round``（同一套真采购单与账套资料）。只用 new 数据集。
"""
from __future__ import annotations

import cc_operator_round as base
from cc_lib import JS

TITLE = "代录电脑领走后没回执（可能已录进）时点停止再继续：不撤、不另交，只有一张；没写进去又排着的照撤"
USER = base.USER


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    return {**params, **lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import books, devices, documents, jobs
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push
frappe.set_user({USER!r})
name = {params["docs"][0]!r}
device = devices.register(device_key="flow-stop-lost-" + frappe.generate_hash(length=32), device_name="FLOW-LOST")["device"]
# 那台在线、够得到这份账套：能自己去核，才给【重试】（用户 12-24；核不了的见 ``cc_operator_unknown_asks``）
book = frappe.get_all("Pearnly CC Book", filters={{"book_key": {params["book"]!r}}}, limit_page_length=1,
                      fields=["path", "company", "tax_id", "branch", "period_start", "period_end", "uid"])[0]
books.replace(device, [{{**book, "writable": True, "period_start": str(book.period_start), "period_end": str(book.period_end)}}], devices.now())
frappe.db.set_value(documents.DEVICE, device, {{"last_seen_at": frappe.utils.add_to_date(devices.now(), minutes=2), "max_payload_version": 99}},
                    update_modified=False)
job = frappe.db.get_value(push.PURCHASE, name, "ledger_job")
# 电脑领走后过了租约没回报、收回的样子（`cc_desktop.jobs._recover`）：排队中、原因结果不明、钉在原来那台
frappe.db.set_value("Pearnly CC Job", job, {{"status": "queued", "reason": jobs.LOST, "attempt": 1, "fence": 1, "route_device": device,
                    "meta_json": None, "lease_device": None, "lease_expires_at": None, "writing_key": None}}, update_modified=False)
frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
busy = {params["docs"][1]!r}  # 先不参加（记成已跳过），站点级那一步才排上、再停
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}, for_update=True)
task.documents = [r for r in task.documents if r.doc_id in ("P:" + name, "P:" + busy)]
for row in task.documents:
    row.update({{"state": "queued", "done_at": None, "reason": ""}} if row.doc_id == "P:" + name else {{"state": "skipped", "reason": ""}})
task.status, task.finished_at = "queued", None
task.flags.ignore_permissions = True
task.save()
frappe.db.commit()
print(json.dumps({{"lost_job": job, "lost_doc": name, "lost_device": device, "lost_reason": jobs.LOST, "busy_doc": busy}}))
""")}


def cleanup(lab, manifest, params):
    base.cleanup(lab, manifest, params)
    if params.get("lost_device"):
        lab.python(manifest["site"], f"""
frappe.db.set_value("Pearnly CC Device", {params["lost_device"]!r}, {{"retired_at": frappe.utils.now_datetime(), "token_digest": None}},
                    update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    return [{"name": "点停止", "shot": True, "file": "1-stopped",
             "js": JS + "const stop=await until(()=>q('[data-stop]'),160); q('[data-stop]')?.click(); await sleep(4000); return {stop: !!stop};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "点停止"), {})
    return [{"case": "等原来那台电脑时有停止键，点得到", "seen": seen, "ok": bool(seen.get("stop"))}]


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import jobs
from pearnly_core.express_operator import api, tasks
from pearnly_core.transaction import conflicts
from pearnly_erp_portal.express import push
frappe.set_user({USER!r})
name, task = {params["lost_doc"]!r}, {params["task"]!r}
def look():
    frappe.db.commit()
    return {{"jobs": [dict(r) for r in frappe.get_all("Pearnly CC Job", filters={{"source_name": name}}, order_by="creation asc",
                                                    fields=["name", "status", "reason", "route_device"])],
             "doc": dict(frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_job", "ledger_docnum"], as_dict=True)),
             "row": [(r.state, r.reason) for r in frappe.get_doc(tasks.DOCTYPE, task).documents if r.doc_id == "P:" + name]}}
stopped = look()
# 同页面接口一条路：撞上后台收尾整笔重来（`conflicts.attempt`；12-23 复现，直接调时偶发「记录已被改过」）。重来时第一遍已排上的，
# 服务端如实回 already_queued，不算没交
def hand_again():
    return tasks.rehand(frappe.get_doc(tasks.DOCTYPE, task, for_update=True), ["P:" + name])
handed, skipped = conflicts.attempt(hand_again)
again = {{"handed": [r["status"] for r in handed] or ["queued" for r in skipped if r["reason"] == "already_queued"], "skipped": skipped, **look()}}
# 继续后又点停止：那台还没核过，照样不撤、不再派
conflicts.attempt(tasks.push_control, task, tasks.STOP, [])
stopped_again = look()
api.task_answer(task, "P:" + name, [])
retried = look()
conflicts.attempt(tasks.push_control, task, tasks.STOP, [])
# 停着的时候，原来那台电脑的迟到回执到了：已录进，回单号
frappe.db.set_value("Pearnly CC Job", {params["lost_job"]!r}, {{"status": "success", "reason": "", "docnum": "RR-FLOW-1"}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name({params["lost_job"]!r}))
frappe.db.commit()
import time
from pearnly_core.express_operator import feed
def row_now():
    frappe.db.commit()
    return next([r.state, r.reason, r.docnum] for r in frappe.get_doc(tasks.DOCTYPE, task).documents if r.doc_id == "P:" + name)
for _ in range(40):  # 回执排的后台刷新自己做，这里只等
    if row_now()[0] == "saved":
        break
    time.sleep(1)
late = {{"row": row_now()}}
if late["row"][0] != "saved":
    late["retry"] = None
else:
    again_view = api.task_answer(task, "P:" + name, [])
    late["retry"] = next([d["state"], d["docnum"]] for d in again_view["documents"] if d["doc_id"] == "P:" + name)
late["said"] = [e["content"][0]["text"] for e in feed.project(frappe.get_doc(tasks.DOCTYPE, task)) if e["type"] == "agent.message"]
frappe.db.commit()
# 另一张：钉在同一台、领走过，电脑回「账套在 Express 里开着」后排着歇一会儿（`acknowledge` 的样子；代录归发起人那台时仍钉着）
busy = {params["busy_doc"]!r}
busy_job = frappe.db.get_value(push.PURCHASE, busy, "ledger_job")
frappe.db.set_value("Pearnly CC Job", busy_job, {{"status": "queued", "reason": "ACCOUNT_BUSY_LOCKED", "attempt": 0, "fence": 1,
                    "route_device": {params["lost_device"]!r}, "last_device": {params["lost_device"]!r}, "meta_json": None, "lease_device": None,
                    "writing_key": None, "cancel_requested": "", "lease_expires_at": frappe.utils.add_to_date(None, minutes=30, as_datetime=True)}},
                    update_modified=False)
frappe.db.set_value(push.PURCHASE, busy, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
frappe.db.commit()
doc = frappe.get_doc(tasks.DOCTYPE, task, for_update=True)
next(r for r in doc.documents if r.doc_id == "P:" + busy).update({{"state": "queued", "done_at": None, "reason": ""}})
doc.status, doc.finished_at, doc.flags.ignore_permissions = "queued", None, True
doc.save()
frappe.db.commit()
conflicts.attempt(tasks.push_control, task, tasks.STOP, [])
frappe.db.commit()
busy = {{"job": frappe.db.get_value("Pearnly CC Job", busy_job, "status"),
         "doc": frappe.db.get_value(push.PURCHASE, busy, ["ledger_state", "ledger_job", "ledger_reason"]),
         "row": [(r.state, r.reason) for r in frappe.get_doc(tasks.DOCTYPE, task).documents if r.doc_id == "P:" + busy]}}
frappe.set_user("Administrator")
push.poll()
print(json.dumps({{"late": late, "stopped": stopped, "busy": busy, "again": again, "retried": retried, "stopped_again": stopped_again, "done": look()}}, default=str))
""")
    job = params["lost_job"]
    before = {r["name"] for r in (seen["stopped"]["jobs"])}

    def same(part, status):
        live = [r for r in part["jobs"] if r["status"] != "cancelled"]
        return {r["name"] for r in part["jobs"]} == before and [(r["name"], r["status"]) for r in live] == [(job, status)]

    lost = next((r for r in seen["stopped"]["jobs"] if r["name"] == job), {})
    return [
        {"case": "停止后这一件不撤、也不再派：结果不明，仍钉在原来那台", "seen": seen["stopped"],
         "ok": same(seen["stopped"], "manual") and lost.get("reason") == params["lost_reason"] and lost.get("route_device") == params["lost_device"] and seen["stopped"]["doc"]["ledger_job"] == job},
        {"case": "钉着、领走过、因 Express 开着退回排队的那张：停止撤得掉", "seen": seen["busy"],
         "ok": seen["busy"] == {"job": "cancelled", "doc": ["held", None, "[OPERATOR_STOPPED]"], "row": [["not_done", "[OPERATOR_STOPPED]"]]}},
        {"case": "继续：还是这一件，钉回原电脑，不另交", "seen": seen["again"],
         "ok": same(seen["again"], "queued") and seen["again"]["handed"] == ["queued"]},
        {"case": "单张重试：还是这一件，钉回原电脑", "seen": seen["retried"],
         "ok": same(seen["retried"], "queued") and seen["retried"]["row"][0][0] == "queued"},
        {"case": "继续后再点停止：还是不撤、不再派", "seen": seen["stopped_again"], "ok": same(seen["stopped_again"], "manual")},
        {"case": "迟到的回执到了：对话里这张也是已录入、带单号；再点重试还是这个单号", "seen": seen["late"],
         "ok": seen["late"]["row"][0] == "saved" and seen["late"]["row"][2] == "RR-FLOW-1" and seen["late"]["retry"] == ["saved", "RR-FLOW-1"]
         and any("RR-FLOW-1" in text for text in seen["late"]["said"])},
        {"case": "停着时迟到的回执照收：照实记单号，前后只有一件", "seen": seen["done"],
         "ok": same(seen["done"], "success") and seen["done"]["doc"]["ledger_docnum"] == "RR-FLOW-1"},
    ]
