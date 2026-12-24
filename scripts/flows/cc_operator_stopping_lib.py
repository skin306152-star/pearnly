"""代录手上正录着一张时点「停止」：录完手上这张才停、后面的不录（行为本来就对），点完到停下之间页面要当场看得出收到了（12-23 D-27）。

一个任务两张单：第一张电脑领走正在录，第二张还排着。页面上（不刷新、刷新后各看一次）：点停止 → 停止键不能再点、状态行写「正在停止」；
电脑那一半由另一条线程代劳，过一会儿按产品自己的回执路径把第一张写成 → 不再说「正在停止」，出【继续】；点继续后也不带着旧的那句。
ERP（`cc_operator_round` 造的真采购单）与 Cowork（`cowork_operator_lib`）各一条，页面步骤同一份。
"""
from __future__ import annotations

import json
import threading
import uuid

import cc_operator_round as erp
import cowork_operator_lib as cowork
from cc_lib import JS

ERP, COWORK = "erp", "cowork"
DOCNUM = "RR-STOPPING"
HOLD_SECONDS = 30  # 点停止后手上这张还要录这么久（够页面看一眼、刷新再看一眼）
WATCH: dict = {}

ERP_SET = """
from pearnly_core.cc_desktop import devices, jobs
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push
frappe.set_user({user!r})
device = devices.register(device_key="flow-stopping-" + frappe.generate_hash(length=32), device_name="FLOW-HAND")["device"]
hand, rest = {docs!r}
for name, values in ((hand, {{"status": "leased", "fence": 1, "attempt": 1, "lease_device": device, "route_device": device,
                              "lease_expires_at": frappe.utils.add_to_date(None, minutes=20, as_datetime=True)}}),
                     (rest, {{"status": "queued", "fence": 0, "attempt": 0, "lease_device": None, "lease_expires_at": None}})):
    frappe.db.set_value("Pearnly CC Job", frappe.db.get_value(push.PURCHASE, name, "ledger_job"),
                        {{**values, "reason": "", "meta_json": None, "writing_key": None, "cancel_requested": ""}}, update_modified=False)
    frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, {task!r}, for_update=True)
task.documents = [r for r in task.documents if r.doc_id in ("P:" + hand, "P:" + rest)]
for row in task.documents:
    row.update({{"state": "queued", "done_at": None, "reason": ""}})
task.status, task.finished_at, task.flags.ignore_permissions = "running", None, True
task.save()
frappe.db.commit()
print(json.dumps({{"hand": hand, "rest": rest, "job": frappe.db.get_value(push.PURCHASE, hand, "ledger_job")}}))
"""

COWORK_SET = """
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.db.set_value("User", "admin@cowork.regression", "language", "zh")
made = sessions.create(project=company["id"], period=period, mode="operator")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {ref!r})
hand, rest = recognized({ref!r} + "-1"), recognized({ref!r} + "-2")
records = [prepared(name, {{"id": made["task"], "index": i, "total": 2, "start_at": 0, "task": made["task"], "doc": name,
                            "company": company["id"], "target": "express"}}) for i, name in enumerate((hand, rest), start=1)]
claim = native.lease(records[0], context=context_of(records[0]), adapter=writer)
if not claim.get("leased"):
    raise RuntimeError("not leased: " + json.dumps(claim, default=str)[:300])
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, made["task"], for_update=True)
now = frappe.utils.now_datetime().replace(microsecond=0)
task.title, task.status, task.started_at = {ref!r}, "running", now
for number, name in enumerate((hand, rest), start=1):
    task.append("documents", {{"doc_id": name, "ref": {ref!r} + "-" + str(number), "party": "Flow seller", "doc_group": "purchase",
                               "state": "queued", "queued_at": now}})
task.flags.ignore_permissions = True
task.save()
frappe.db.commit()
print(json.dumps({{"session": made["id"], "task": made["task"], "hand": hand, "rest": rest, "job": records[0],
                  "fence": claim["fence"], "token": claim["attempt_token"]}}))
"""

ERP_ASKED = 'print(json.dumps({{"asked": bool(frappe.db.get_value("Pearnly CC Job", {job!r}, "cancel_requested"))}}))'
COWORK_ASKED = 'print(json.dumps({{"asked": bool(frappe.db.get_value("Cowork Push Record", {job!r}, "withdraw_requested"))}}))'

ERP_ENTER = """
from pearnly_core.cc_desktop import jobs
frappe.db.set_value("Pearnly CC Job", {job!r}, {{"status": "success", "reason": "", "docnum": {docnum!r}, "lease_device": None,
                    "lease_expires_at": None, "writing_key": None}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name({job!r}))
frappe.db.commit()
print(json.dumps({{"docnum": frappe.db.get_value("Purchase Document", {hand!r}, "ledger_docnum")}}))
"""
COWORK_ENTER = """
import sys
sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
print(json.dumps(cowork_receipt.written({job!r}, {{"fence": {fence!r}, "attempt_token": {token!r}}}, {docnum!r})))
"""
ASKED, ENTER = {ERP: ERP_ASKED, COWORK: COWORK_ASKED}, {ERP: ERP_ENTER, COWORK: COWORK_ENTER}


def prepare(lab, manifest, product):
    site = manifest["site"]
    if product == ERP:
        params = erp.prepare(lab, manifest)
        params = {**params, **lab.python(site, ERP_SET.format(user=erp.USER, docs=params["docs"][:2], task=params["task"]))}
    else:
        ref = "FLOW-STOP-" + uuid.uuid4().hex[:6].upper()
        params = {"ref": ref, **lab.python(site, cowork.CLEANUP + cowork.BASE + COWORK_SET.format(ref=ref))}
    params = {**params, "product": product}
    seen = {"stop": threading.Event()}
    WATCH[params["task"]] = seen
    fill = {"job": params["job"], "hand": params["hand"], "docnum": DOCNUM, "fence": params.get("fence"), "token": params.get("token")}

    def run():
        try:
            while not seen["stop"].wait(2):
                if lab.python(site, ASKED[product].format(**fill))["asked"]:
                    seen["asked"] = True
                    if not seen["stop"].wait(HOLD_SECONDS):
                        seen["after"] = lab.python(site, ENTER[product].format(**fill))
                    return
        except Exception as error:  # noqa: BLE001 —— 另一条线程里的错记下来，由 verify 报
            seen["error"] = repr(error)[:400]

    seen["thread"] = threading.Thread(target=run, daemon=True)
    seen["thread"].start()
    return params


LOOK = ("const now=()=>{const b=q('[data-stop]'); const line=q('[data-slot=\"cc-run-indicator\"]'); "
        "return {button: !!b, disabled: !!b&&b.disabled, label: b?.getAttribute('aria-label')||'', line: line?.innerText.trim()||'', "
        "resume: !!q('button[data-slot=\"cc-op-resume\"]')};}; const told=()=>now().disabled&&now().line.includes('正在停止'); ")


def steps(params, camera_code=None):
    return [
        {"name": "点停止", "shot": True, "file": "1-stopping", "js": JS + LOOK +
         "await until(()=>q('[data-stop]')&&!q('[data-stop]').disabled&&q('[data-slot=\"cc-run-indicator\"]'),160); const before=now(); "
         "const at=Date.now(); q('[data-stop]')?.click(); const hit=await until(told,20); return {before, seen: hit, ms: Date.now()-at, ...now()};"},
        {"name": "刷新", "wait_ms": 6000, "js": "setTimeout(()=>location.reload(),0); return true;"},
        {"name": "刷新后", "shot": True, "file": "2-reloaded", "js": JS + LOOK + "const hit=await until(told,60); return {seen: hit, ...now()};"},
        {"name": "录完手上这张", "shot": True, "file": "3-stopped", "js": JS + LOOK +
         "const hit=await until(()=>now().resume,320); await sleep(1000); "
         "return {seen: hit, ...now(), text: (q('[data-slot=\"aui_thread-viewport\"]')?.innerText||'').slice(-1200)};"},
        {"name": "点继续", "js": JS + LOOK + "q('button[data-slot=\"cc-op-resume\"]')?.click(); const gone=await until(()=>!now().resume,120); "
         "await sleep(1500); return {gone, ...now(), text: (q('[data-slot=\"aui_thread-viewport\"]')?.innerText||'').slice(-600)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    stop, again, done, on = (by.get(k) or {} for k in ("点停止", "刷新后", "录完手上这张", "点继续"))
    before = stop.get("before") or {}
    return [
        {"case": "在录时停止键能点，状态行没说正在停止", "seen": before,
         "ok": bool(before.get("button")) and not before.get("disabled") and "正在停止" not in before.get("line", "")},
        {"case": "点完当场（5 秒内）停止键不能再点、名字与状态行都是「正在停止」", "seen": stop,
         "ok": bool(stop.get("seen")) and stop.get("ms", 9e9) < 5000 and stop.get("label") == "正在停止"},
        {"case": "刷新后写的是正在录的第 1 张（撤回的第 2 张不算录过）", "seen": again.get("line"), "ok": "第 1/2 张" in again.get("line", "")},
        {"case": "刷新后还是「正在停止」（别的设备上打开也一样）", "seen": again, "ok": bool(again.get("seen"))},
        {"case": "手上这张录完：不再说正在停止，单号在、出【继续】", "seen": done,
         "ok": bool(done.get("seen")) and not done.get("button") and "正在停止" not in (done.get("text", "") + done.get("line", ""))
         and DOCNUM in done.get("text", "")},
        {"case": "点继续后不带着旧的「正在停止」", "seen": on,
         "ok": bool(on.get("gone")) and "正在停止" not in (on.get("text", "") + on.get("line", "")) and not on.get("disabled")},
    ]


def verify(lab, manifest, params, camera_code=None):
    seen = WATCH[params["task"]]
    seen["thread"].join(60)
    seen["stop"].set()
    got = {k: seen.get(k) for k in ("asked", "after", "error")}
    return [{"case": "停止交到了：手上这张录完写成一次，电脑那一半没出错", "seen": got,
             "ok": bool(got["asked"]) and not got["error"] and (got["after"] or {}).get("docnum") == DOCNUM}]


def cleanup(lab, manifest, params):
    seen = WATCH.pop(params.get("task"), None)
    if seen:
        seen["stop"].set()
        seen["thread"].join(60)
    if params["product"] == ERP:
        # 任务先停下：进行中的删不掉，会留在站点上；还在电脑手上的先收回：正在写的单不许作废（12-24），暂停那条走完时第一张就是这样，停止那条中途失败也是
        lab.python(manifest["site"], f"""
if frappe.db.exists("Pearnly Express Operator Task", {params["task"]!r}):
    frappe.db.set_value("Pearnly Express Operator Task", {params["task"]!r}, "status", "stopped", update_modified=False)
if frappe.db.get_value("Pearnly CC Job", {params["job"]!r}, "status") == "leased":
    frappe.db.set_value("Pearnly CC Job", {params["job"]!r}, {{"status": "cancelled", "lease_device": None, "lease_expires_at": None}}, update_modified=False)
    frappe.db.set_value("Purchase Document", {params["hand"]!r}, {{"ledger_state": None, "ledger_reason": "", "ledger_job": None}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
        erp.cleanup(lab, manifest, params)
        lab.python(manifest["site"], """
for name in frappe.get_all("Pearnly CC Device", filters={"device_label": "FLOW-HAND", "retired_at": ["is", "not set"]}, pluck="name"):
    frappe.db.set_value("Pearnly CC Device", name, {"retired_at": frappe.utils.now_datetime(), "token_digest": None}, update_modified=False)
frappe.db.commit()
print("{}")
""")
        return
    lab.python(manifest["site"], cowork.CLEANUP + f"""
from pearnly_core.assistant import sessions
frappe.set_user("admin@cowork.regression")
if frappe.db.exists("Pearnly Express Operator Task", {params["task"]!r}):
    frappe.db.set_value("Pearnly Express Operator Task", {params["task"]!r}, "status", "stopped", update_modified=False)
sessions.delete({params["session"]!r})
cleanup()
print("{{}}")
""")
