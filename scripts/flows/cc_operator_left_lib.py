"""代录同一任务里一张停在要人处理、一张因点停止没录：点【继续】、那张录成了，没录成的那张要留着【重试】、不再说在录（12-23 真机 D-36）。

原来：剩下那张卡的编号在录成后变回已收掉的那个，开着的页面当它答过——【重试】没有、状态行一直走、停止键还在，刷新才对。页面上（不刷新）：
点停止 → 一张卡两段；连点两下【继续】、同时再直接叫两次接口（换卡前那一两秒里人会再点）→ 只交一件；电脑那一半由另一条线程按产品自己的
回执路径写成 → 状态行与停止键没了、【重试】只有一个；刷新后一样。ERP（`cc_operator_round` 的真采购单，中文页面）与 Cowork
（`cowork_office_writer` 的造法，销售票、泰文页面）页面步骤同一份。两种先后：``held_first`` 待处理的在前、停止在后（ERP）；
``stopped_first`` 是 12-23 真机那次的次序——点停止时手上那张还在录（后一张当场写已停止），过一会儿它才停在要人处理（ERP、Cowork）。
"""
from __future__ import annotations

import json
import threading
import time
import uuid

import cc_operator_round as erp
import cowork_operator_lib as cowork
from cc_lib import JS
from cowork_office_writer import SEED

ERP, COWORK = "erp", "cowork"
DOCNUM = "RR-LEFT"
HUMAN = "[OPERATOR_ITEM_MISSING] ตกลง ยกเลิก เพิ่ม แก้ไข"
COWORK_USER = "admin@cowork.regression"
REVENUE = "revenue"
WATCH: dict = {}

# 停下的时刻要照真任务记（`feed.stamp` 在 ``tasks._save`` 里记，这里直接存的自己填）：没填的取任务收尾时刻，每次都变，这一条就守不住了
ROWS = """
task.flags.ignore_permissions = True
task.status, task.finished_at = "running", None
task.save()
if not {stopped_first!r}:
    row = task.documents[0]
    row.state, row.reason, row.done_at = "not_done", {why!r}, frappe.utils.now_datetime()
    task.save()
frappe.db.commit()
"""

ERP_SET = """
from pearnly_core.cc_desktop import books, devices
from pearnly_core.express_operator import tasks
from pearnly_erp_portal.express import push, target
frappe.set_user({user!r})
held, rest = {docs!r}
# 发起人自己一台写得了这份账套的电脑（代录只钉他自己的）
device = devices.register(device_key="flow-left-" + frappe.generate_hash(length=32), device_name="FLOW-LEFT")["device"]
key = target.pick(push._company({company!r}), frappe.utils.today())["book"]["key"]
book = frappe.get_all("Pearnly CC Book", filters={{"book_key": key}}, limit_page_length=1,
                      fields=["path", "company", "tax_id", "branch", "period_start", "period_end", "uid"])[0]
books.replace(device, [{{**book, "writable": True, "period_start": str(book.period_start), "period_end": str(book.period_end)}}], devices.now())
frappe.db.set_value("Pearnly CC Device", device, {{"last_seen_at": devices.now(), "max_payload_version": 99}}, update_modified=False)
stopped_first = {stopped_first!r}
# ``stopped_first``：电脑手上正录着第一张（租约在它那儿），点停止后才停在要人处理；否则一开始就停着
first = {{"status": "leased", "reason": ""}} if stopped_first else {{"status": "manual", "reason": {why!r}}}
for name, values, state in ((held, first, "queued" if stopped_first else "held"), (rest, {{"status": "queued", "reason": ""}}, "queued")):
    job = frappe.db.get_value(push.PURCHASE, name, "ledger_job")
    frappe.db.set_value("Pearnly CC Job", job, {{**values, "attempt": 0, "fence": 0, "route_device": None, "last_device": None, "meta_json": None,
                        "lease_device": None, "lease_expires_at": None, "writing_key": None, "cancel_requested": ""}}, update_modified=False)
    if values["status"] == "leased":
        frappe.db.set_value("Pearnly CC Job", job, {{"fence": 1, "attempt": 1, "lease_device": device, "route_device": device,
                            "lease_expires_at": frappe.utils.add_to_date(None, minutes=20, as_datetime=True)}}, update_modified=False)
    frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": state, "ledger_reason": values["reason"]}}, update_modified=False)
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, {task!r}, for_update=True)
task.documents = [row for row in task.documents if row.doc_id in ("P:" + held, "P:" + rest)]
for row in task.documents:
    row.update({{"state": "queued", "done_at": None, "reason": ""}})
""" + ROWS + """
print(json.dumps({{"held": "P:" + held, "rest": "P:" + rest, "plain": rest, "hand": frappe.db.get_value(push.PURCHASE, held, "ledger_job")}}))
"""

COWORK_SET = """
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.set_user({user!r})
frappe.db.set_value("User", {user!r}, "language", "th")
tokens = {{}}
computer([{user!r}])
made = sessions.create(project=company["id"], period=period, mode="operator")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {ref!r})
names = [recognized({ref!r} + "-1"), recognized({ref!r} + "-2")]
records = [prepared(name, {{"id": made["task"], "index": i, "total": 2, "start_at": 0, "task": made["task"], "doc": name,
                            "company": company["id"], "target": "express"}}) for i, name in enumerate(names, start=1)]
claim = native.lease(records[0], context=context_of(records[0]), adapter=writer)  # 电脑手上正录着这张，点停止后才停在要人处理
if not claim.get("leased"):
    raise RuntimeError("not leased: " + json.dumps(claim, default=str)[:300])
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, made["task"], for_update=True)
now = frappe.utils.now_datetime().replace(microsecond=0)
task.title, task.started_at = {ref!r}, now
for number, name in enumerate(names, start=1):
    task.append("documents", {{"doc_id": name, "ref": {ref!r} + "-" + str(number), "party": "Flow buyer", "doc_group": "sales",
                               "state": "queued", "queued_at": now}})
task.flags.ignore_permissions, task.status = True, "running"
task.save()
frappe.db.commit()
print(json.dumps({{"session": made["id"], "task": made["task"], "held": names[0], "rest": names[1], "plain": names[1],
                  "hand": records[0], "claim": {{"fence": claim["fence"], "attempt_token": claim["attempt_token"]}}}}))
"""

LOOK = """
from pearnly_core.express_operator import tasks
row = next(r for r in frappe.get_doc(tasks.DOCTYPE, {task!r}).documents if r.doc_id == {rest!r})
jobs = [[r.name, r.status] for r in frappe.get_all({job_type!r}, filters={{{field!r}: {plain!r}}}, fields=["name", "status"],
                                                 order_by="creation asc", limit_page_length=20)]
live = [name for name, status in jobs if status != "cancelled"]
held = next(r for r in frappe.get_doc(tasks.DOCTYPE, {task!r}).documents if r.doc_id == {held!r})
print(json.dumps({{"state": row.state, "reason": row.reason, "docnum": row.docnum, "jobs": jobs, "live": live,
                  "held": [held.state, held.reason, str(held.done_at or "")], "stopped_at": str(row.done_at or "")}}))
"""
JOBS = {ERP: ("Pearnly CC Job", "source_name"), COWORK: ("Cowork Push Record", "history")}
ENTER = {ERP: """
from pearnly_core.cc_desktop import jobs
frappe.db.set_value("Pearnly CC Job", {job!r}, {{"status": "success", "reason": "", "docnum": {docnum!r}, "writing_key": None}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name({job!r}))
frappe.db.commit()
print("{{}}")
""", COWORK: """
import sys
sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
print(json.dumps(cowork_receipt.written({job!r}, cowork_receipt.lease({job!r}), {docnum!r})))
"""}


HOLD = {ERP: """
from pearnly_core.cc_desktop import jobs
frappe.db.set_value("Pearnly CC Job", {job!r}, {{"status": "manual", "reason": {why!r}, "lease_device": None, "lease_expires_at": None,
                    "writing_key": None}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name({job!r}))
frappe.db.commit()
print("{{}}")
""", COWORK: """
import sys
sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
cowork_receipt.stopped({job!r}, {claim!r}, {why!r})
print("{{}}")
"""}


def sales(code: str) -> str:
    """`cowork_operator_lib` 造的是采购票；同一张票对调买卖双方就是销售，记住的付款与科目也按销售记。"""
    pairs = (('"direction": "purchase", "seller_name": "Flow seller"', '"direction": "sales", "buyer_name": "Flow buyer"'),
             (f'"seller_tax": {cowork.SELLER_TAX!r}, "buyer_tax": {cowork.TAX!r}', f'"buyer_tax": {cowork.SELLER_TAX!r}, "seller_tax": {cowork.TAX!r}'),
             ('"buyer_name": "Flow Operator Co"', '"seller_name": "Flow Operator Co"'),
             (f'{{"kind": "payment", "subject": {cowork.SUBJECT!r}', f'{{"kind": "payment", "subject": {"sales|" + cowork.SELLER_TAX!r}'),
             # 销售问的是收入科目，按账套记一个（`push.choices.REVENUE_SUBJECT`）
             (f'{{"kind": "account", "subject": {cowork.SUBJECT!r}, "value": "5300"', f'{{"kind": "account", "subject": {REVENUE!r}, "value": "S"'))
    for old, new in pairs:
        if old not in code:
            raise RuntimeError("the shared Cowork seed changed: " + old)
        code = code.replace(old, new)
    return code


def look(lab, site, params) -> dict:
    job_type, field = JOBS[params["product"]]
    return lab.python(site, LOOK.format(task=params["task"], rest=params["rest"], held=params["held"], plain=params["plain"], job_type=job_type, field=field))


def seed(lab, manifest, product, stopped_first):
    """造一个代录任务，两张单。回流程参数：``held`` / ``rest`` 是两张的 doc_id，``hand`` 是第一张的写账件。Cowork 的第一张总在电脑手上
    （``claim``），用 ``HOLD`` 停下；ERP 只有 ``stopped_first`` 时才是，否则一开始就停在要人处理。"""
    site = manifest["site"]
    if product == ERP:
        params = erp.prepare(lab, manifest)
        params.update(lab.python(site, ERP_SET.format(user=erp.USER, docs=params["docs"][:2], company=params["company"], task=params["task"], why=HUMAN,
                                                       stopped_first=stopped_first)))
    else:
        ref = "FLOW-LEFT-" + uuid.uuid4().hex[:6].upper()
        params = {"ref": ref, **lab.python(site, cowork.CLEANUP + sales(SEED) + COWORK_SET.format(user=COWORK_USER, ref=ref, why=HUMAN))}
    params.update(product=product, stopped_first=stopped_first)
    return params


def prepare(lab, manifest, product, stopped_first):
    site = manifest["site"]
    params = seed(lab, manifest, product, stopped_first)
    seen = {"stop": threading.Event()}
    WATCH[params["task"]] = seen

    def run():
        try:
            halted = False
            while not seen["stop"].wait(2):
                got = look(lab, site, params)
                # 看原来那件撤了没有，不看单据行此刻的状态：停下与点继续挨得近，两次看之间行已从没录成又变回排队，会一直等不到
                if not halted and any(status == "cancelled" for _name, status in got["jobs"]):
                    halted = True
                    if stopped_first:
                        time.sleep(8)  # 真机那次隔了二十多秒：先写已停止，手上这张后停下
                        lab.python(site, HOLD[product].format(job=params["hand"], claim=params.get("claim"), why=HUMAN))
                if halted and got["state"] == "queued" and got["live"]:
                    seen["stopped_first"] = got["stopped_at"] < got["held"][2]  # 又排上时行上还留着上一轮停下的时刻
                    time.sleep(10)  # 先录一会儿：看录的时候页面怎么说
                    lab.python(site, ENTER[product].format(job=got["live"][-1], docnum=DOCNUM))
                    return
        except Exception as error:  # noqa: BLE001 —— 另一条线程里的错记下来，由 verify 报
            seen["error"] = repr(error)[:400]

    seen["thread"] = threading.Thread(target=run, daemon=True)
    seen["thread"].start()
    return params


VIEW = ("const text=()=>q('[data-slot=\"aui_thread-viewport\"]')?.innerText||''; "
        "const count=(slot)=>qa(`button[data-slot=\"${slot}\"]`).filter(seen).length; "
        "const now=()=>({retry: count('cc-op-retry'), resume: count('cc-op-resume'), stop: !!q('[data-stop]'), "
        "line: q('[data-slot=\"cc-run-indicator\"]')?.innerText.trim()||'', text: text().slice(-900)}); ")


def steps(params, camera_code=None):
    entered = f"text().includes({json.dumps(DOCNUM)})"
    twice = f"call('pearnly_core.express_operator.api.task_resume',{{name:{json.dumps(params['task'])}}},true).then(()=>'taken',()=>'refused')"
    return [
        {"name": "点停止", "shot": True, "file": "1-stopped", "js": JS + VIEW +
         "await until(()=>q('[data-stop]'),160); q('[data-stop]')?.click(); await until(()=>count('cc-op-resume')&&count('cc-op-retry'),160); await sleep(1500); return now();"},
        {"name": "点继续", "shot": True, "file": "2-continue", "js": JS + VIEW +
         "const b=qa('button[data-slot=\"cc-op-resume\"]').find(seen); if(!b) return {error:'no continue'}; b.click(); b.click(); "
         f"await Promise.all([{twice},{twice}]); await until(()=>!count('cc-op-resume')&&q('[data-stop]'),80); await sleep(1500); return now();"},
        {"name": "录成后", "shot": True, "file": "3-entered", "js": JS + VIEW +
         f"window.__left=true; const hit=await until(()=>{entered},240); await until(()=>!now().line&&!now().stop&&now().retry,60); await sleep(1500); return {{hit, ...now()}};"},
        {"name": "刷新", "wait_ms": 6000, "js": "setTimeout(()=>location.reload(),0); return true;"},
        {"name": "刷新后", "shot": True, "file": "4-reloaded", "js": JS + VIEW +
         f"await until(()=>{entered}&&count('cc-op-retry'),160); await sleep(1500); return {{fresh: !window.__left, ...now()}};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    stopped, going, done, again = (by.get(k) or {} for k in ("点停止", "点继续", "录成后", "刷新后"))
    settled = lambda s: s.get("retry") == 1 and not s.get("resume") and not s.get("stop") and not s.get("line")  # noqa: E731
    cases = [
        {"case": "停下后：一张【重试】、一张【继续】都能点", "seen": stopped, "ok": stopped.get("retry") == 1 and stopped.get("resume") == 1},
        {"case": "点继续后正在录：没录成的那张还能【重试】，状态行在走", "seen": going,
         "ok": going.get("retry") == 1 and not going.get("resume") and bool(going.get("stop"))},
        {"case": "录成后不刷新：不再说在录、停止键没了，没录成的那张留着一个【重试】", "seen": done, "ok": bool(done.get("hit")) and settled(done)},
        {"case": "刷新后一样", "seen": again, "ok": bool(again.get("fresh")) and settled(again)},
    ]
    if params["product"] == COWORK:
        told = "".join(ch for ch in str(done.get("text") or "") if "一" <= ch <= "鿿")
        cases.append({"case": "泰文页面：这段对话里没有中文", "seen": told, "ok": bool(done.get("text")) and not told})
    return cases


def verify(lab, manifest, params, camera_code=None):
    seen = WATCH[params["task"]]
    seen["thread"].join(60)
    seen["stop"].set()
    got = look(lab, manifest["site"], params)
    return [{"case": "【继续】连点两下、又直接叫了两次接口：停下的那件撤了，之后只交一件、只写成一张", "seen": {**got, "error": seen.get("error")},
             "ok": not seen.get("error") and got["state"] == "saved" and got["docnum"] == DOCNUM
             and [status for _name, status in got["jobs"]] == ["cancelled", "success"]},
            {"case": "停下的先后造得对：" + ("先停止、后待处理" if params["stopped_first"] else "待处理在前"), "seen": seen.get("stopped_first"),
             "ok": seen.get("stopped_first") is params["stopped_first"]}]


def cleanup(lab, manifest, params):
    seen = WATCH.pop(params.get("task"), None)
    if seen:
        seen["stop"].set()
        seen["thread"].join(60)
    if params["product"] == ERP:
        erp.cleanup(lab, manifest, params)
        lab.python(manifest["site"], """
from pearnly_core.cc_desktop import books
for name in frappe.get_all("Pearnly CC Device", filters={"device_label": "FLOW-LEFT", "retired_at": ["is", "not set"]}, pluck="name"):
    books.replace(name, [], frappe.utils.now_datetime())
    frappe.db.set_value("Pearnly CC Device", name, {"retired_at": frappe.utils.now_datetime(), "token_digest": None}, update_modified=False)
frappe.db.commit()
print("{}")
""")
        return
    lab.python(manifest["site"], cowork.CLEANUP + f"""
from pearnly_core.assistant import sessions
frappe.set_user({COWORK_USER!r})
frappe.db.set_value("User", {COWORK_USER!r}, "language", "zh")
if frappe.db.exists("Pearnly Express Operator Task", {params["task"]!r}):
    frappe.db.set_value("Pearnly Express Operator Task", {params["task"]!r}, "status", "stopped", update_modified=False)
sessions.delete({params["session"]!r})
cleanup()
print("{{}}")
""")
