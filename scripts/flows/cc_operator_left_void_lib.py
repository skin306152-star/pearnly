"""代录中途断了、在 Express 里留下一张空单头：补问卡给【作废】，点了交回留下它的那台电脑，载荷带着那个单号（D-19）。

- 电脑的回执带「空单」记号（CC 桌面版 1.12.66 起）：卡上问留下的那张，写明单号，选项【作废】【重试】，不只有一个【重试】；
- 点【作废】提交 → 停下的那件撤了、另交一件，载荷 ``operator.void_empty`` = 那个单号，钉在留下它的那台；不刷新，卡收成一行；
- 电脑领走之前又点停止、再点【继续】：另交的那件照样带着那个单号（12-25）；
- 再停一次、回执没有记号（旧版 CC 桌面版）→ 和原来一样只有【重试】；重试的载荷不带那个单号。

没有真电脑：造数据用 ``cc_operator_left_lib.seed``（两产品各自的真单据、一台登记过的电脑）。回执是 CC 桌面版的形状：ERP 原样写进写账件
（它本来就原样存），Cowork 走产品收回执的那条路（`cowork_receipt.stopped`）。
"""
from __future__ import annotations

import json

import cc_operator_left_lib as left
from cc_lib import JS

ERP, COWORK = left.ERP, left.COWORK
NUMBER = "RR-FLOW-LEFT"
WHY = "[OPERATOR_PARTIAL_SAVED] " + NUMBER

STOP = {ERP: """
from pearnly_core.cc_desktop import jobs
job = {job!r}
frappe.db.set_value("Pearnly CC Job", job, {{"status": "manual", "reason": {why!r}, "last_device": {device!r}, "route_device": None,
                    "lease_device": None, "lease_expires_at": None, "writing_key": None, "meta_json": json.dumps({meta!r})}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name(job))
""", COWORK: """
import sys
sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
cowork_receipt.stopped({job!r}, {claim!r}, {why!r}, meta={meta!r})  # 走产品收回执的正路（12-25：原来直接写库，没看出批次号被净化掉）
frappe.db.set_value("Cowork Push Record", {job!r}, "route_device", {device!r}, update_modified=False)
frappe.set_user("Administrator")
"""}
SETTLE = """
frappe.db.commit()
from pearnly_core.express_operator import tasks
doc = frappe.get_doc(tasks.DOCTYPE, {task!r}, for_update=True)  # 回执排的后台收尾同时在改这一行：先锁住
doc.documents = [row for row in doc.documents if row.doc_id == {held!r}]
for row in doc.documents:  # 还记着在录：收尾时按产品此刻的回执定
    row.update({{"state": "queued", "reason": "", "done_at": None}})
doc.status, doc.finished_at = "running", None
doc.flags.ignore_permissions = True
doc.save()
frappe.db.commit()
frappe.set_user({user!r})
from pearnly_core.transaction import conflicts
conflicts.attempt(tasks.settle, {task!r})
frappe.db.commit()
print(json.dumps({{"rows": [[r.state, r.reason, r.docnum] for r in frappe.get_doc(tasks.DOCTYPE, {task!r}).documents]}}))
"""
DEVICE = {ERP: """
print(json.dumps({"device": frappe.get_all("Pearnly CC Device", filters={"device_label": "FLOW-LEFT", "retired_at": ["is", "not set"]},
                                           pluck="name", order_by="creation desc", limit_page_length=1)[0]}))
""", COWORK: """
from pearnly_cowork.companion import credentials
from cowork_office_writer import DEVICES, LABEL
print(json.dumps({"device": frappe.get_all(DEVICES, filters={"label": LABEL}, pluck="name", order_by="creation desc", limit_page_length=1)[0]}))
"""}
JOBS = {ERP: ("Pearnly CC Job", "source_name", "payload"), COWORK: ("Cowork Push Record", "history", "payload_json")}


def _user(product):
    return left.erp.USER if product == ERP else left.COWORK_USER


def stop(lab, site, params, job, empty=True, claim=None):
    partial = {"docnum": NUMBER, "missing": ["total", "lines", "journal", "vat"], **({"empty": True} if empty else {})}
    meta = {"operator": {"batch": params["task"], "doc": params["held"], "docnum": NUMBER, "voided": [], "placeholders": [], "reports": [],
                         "seconds": 3, "reason": "partial_saved", "partial": partial}}  # 同 CC 桌面版 host._result
    return lab.python(site, STOP[params["product"]].format(job=job, claim=claim, why=WHY, device=params["device"], meta=meta)
                      + SETTLE.format(task=params["task"], held=params["held"], user=_user(params["product"])))


def jobs(lab, site, params):
    kind, field, payload = JOBS[params["product"]]
    return lab.python(site, f"""
rows = frappe.get_all({kind!r}, filters={{{field!r}: {params["plain_held"]!r}}}, fields=["name", "status", "route_device", {payload!r}],
                      order_by="creation asc", limit_page_length=20)
print(json.dumps([[r.name, r.status, r.route_device, (json.loads(r[{payload!r}] or "{{}}").get("operator") or {{}}).get("void_empty")] for r in rows]))
""")


def prepare(lab, manifest, product):
    site = manifest["site"]
    params = left.seed(lab, manifest, product, stopped_first=False)
    code = DEVICE[product]
    if product == COWORK:
        from cowork_office_writer import DEVICES, LABEL

        code = code.replace("from cowork_office_writer import DEVICES, LABEL\n", f"DEVICES, LABEL = {DEVICES!r}, {LABEL!r}\n")
    params.update(lab.python(site, code), plain_held=params["held"].split(":", 1)[-1])
    params["stopped"] = stop(lab, site, params, params["hand"], claim=params.get("claim"))
    return params


CARD = ("const card=()=>qa('[data-slot=\"cc-askq\"]').find(c=>seen(c)&&c.innerText.includes(" + json.dumps(NUMBER) + ")); "
        "const now=()=>({question: card()?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'', "
        "options: [...(card()?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])].map(o=>o.innerText.trim()), "
        "other: (card()?.innerText||'').split('\\n').some(l=>['其他','อื่น ๆ','อื่นๆ','Other','その他'].includes(l.trim())), retry: qa('button[data-slot=\"cc-op-retry\"]').filter(seen).length, text: (q('[data-slot=\"aui_thread-viewport\"]')?.innerText||'').slice(-700)}); ")


def steps(params, camera_code=None):
    return [
        {"name": "打开对话", "shot": True, "file": "1-asked", "js": JS + CARD + "await until(()=>card(),160); await sleep(1200); return now();"},
        {"name": "点作废", "shot": True, "file": "2-void", "js": JS + CARD +
         "const o=card()?.querySelector('[data-slot=\"cc-askq-option\"]'); if(!o) return {error:'no option'}; "
         "o.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); o.click(); await sleep(500); "
         "const n=card()?.querySelector('[data-slot=\"cc-askq-next\"]'); if(n&&!n.disabled) n.click(); "
         "const gone=await until(()=>!qa('[data-slot=\"cc-askq-option\"]').some(seen),160); await sleep(2000); return {gone, ...now()};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    asked, done = by.get("打开对话") or {}, by.get("点作废") or {}
    options = asked.get("options") or []
    words = [option.split("\n")[0].strip() for option in options]  # 第二行是快捷键的数字
    return [
        {"case": "问的是留下的那张空单，写明单号，只有【作废】【重试】两项（不露内部代码、没有「其他」），没有另外一个【重试】键", "seen": asked,
         "ok": NUMBER in asked.get("question", "") and not asked.get("retry") and not asked.get("other")
         and words in (["作废", "重试"], ["ยกเลิก", "ลองใหม่"])},
        {"case": "点了作废：卡收起，不刷新", "seen": done, "ok": bool(done.get("gone")) and not done.get("retry")},
    ]


def verify(lab, manifest, params, camera_code=None):
    site = manifest["site"]
    sent = jobs(lab, site, params)
    ask = f"""
from pearnly_core.express_operator import api, tasks
frappe.set_user({_user(params["product"])!r})
found = api.precheck(frappe.db.get_value(tasks.DOCTYPE, {params["task"]!r}, "company"), json.dumps([{params["held"]!r}]), stopped={params["task"]!r})["documents"][0]
"""
    halted = lab.python(site, f"""
from pearnly_core.express_operator import tasks
from pearnly_core.transaction import conflicts
frappe.set_user({_user(params["product"])!r})
conflicts.attempt(tasks.push_control, {params["task"]!r}, "stop", [])  # 同页面接口：撞上后台收尾整笔重来
frappe.db.commit()
rows = [[r.state, r.reason] for r in frappe.get_doc(tasks.DOCTYPE, {params["task"]!r}).documents]
conflicts.attempt(tasks.resume, {params["task"]!r})
frappe.db.commit()
print(json.dumps({{"stopped": rows}}))
""")
    first, sent_first = [row for row in sent if row[1] not in ("cancelled", "manual")], sent
    sent = jobs(lab, site, params)
    live = [row for row in sent if row[1] not in ("cancelled", "manual")]
    again = {}
    if len(live) == 1:
        claim = None
        if params["product"] == COWORK:
            claim = lab.python(site, "import sys\nsys.path.insert(0, '/workspace/scripts/regression')\nimport cowork_receipt\n"
                                     f"got = cowork_receipt.lease({live[0][0]!r})\n"
                                     "print(json.dumps({'fence': got['fence'], 'attempt_token': got['attempt_token']}))")
        again["row"] = stop(lab, site, params, live[0][0], empty=False, claim=claim)
        again.update(lab.python(site, ask + f"""
view = api.task_answer({params["task"]!r}, {params["held"]!r}, [])
frappe.db.commit()
print(json.dumps({{"needed": [n["kind"] for n in found.get("needed") or []], "state": view["documents"][0]["state"]}}, default=str))
"""))
        again["jobs"] = jobs(lab, site, params)
    return [
        {"case": "停下时任务里记着留下的单号", "seen": params["stopped"], "ok": params["stopped"]["rows"] == [["not_done", WHY, NUMBER]]},
        {"case": "交回的只有一件：载荷带着要作废的单号，钉在留下它的那台电脑", "seen": sent_first,
         "ok": len(first) == 1 and first[0][2:] == [params["device"], NUMBER]},
        {"case": "电脑领走之前点停止、再继续：前一件撤了，另交的那件照样带着单号、钉在同一台", "seen": {**halted, "jobs": sent},
         "ok": halted["stopped"] == [["not_done", "[OPERATOR_STOPPED]"]] and len(live) == 1 and live[0][0] != first[0][0]
         and live[0][2:] == [params["device"], NUMBER]},
        {"case": "回执没有「空单」记号（旧版 CC 桌面版）：不问作废，重试的载荷不带单号", "seen": again,
         "ok": "operator_void" not in again.get("needed", ["operator_void"]) and again.get("state") == "queued"
         and [row[3] for row in again["jobs"] if row[1] not in ("cancelled", "manual")] == [None]},
    ]


cleanup = left.cleanup
