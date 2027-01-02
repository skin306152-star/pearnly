"""代录引导办完后单据的真实状态又变了，对话里每一处都要跟上：不刷新页面，录成之后没有一处还说失败（12-23 真机两条）。

- ``continue``：点停止 → 单据步骤、结果卡都是没录成；点「继续」后电脑录成了 → 步骤「已录入」，下面的结果卡也要变（原来仍是「失败」）。
- ``held``：电脑停在要人处理（D-35）→ 上面写失败，下面的结果卡原来写「单据在代录中 · 已跳过」；两处要是同一个结论、同一句原因，刷新后也一样。
- ``product``：同 ``held``，停下的原因是产品写账那一套的码（D-253）→ 步骤行、结果卡、收尾那句、报告都说具体原因，不写「需要处理」。
- ``late``：电脑领走后没了回执 → 点停止成结果不明 → 迟到的回执补上单号，没人再点什么（原来一直「失败 1 张」）。

ERP 与 Cowork 各三条（ERP 的 ``held`` 走销售）。开卡到确定照各自的 `erp_cc_guide_operator_lib` / `cowork_cc_guide_operator_lib`。电脑那一半由另一条线程代劳：
看任务里这张票走到哪，按产品自己的回执路径写成（ERP `push.job_changed`，Cowork `push.native.service` 的领单 / 过期 / 回执）；页面上的
操作（停止、继续）都是真点。Cowork 领走后过期当场就转结果不明，不用先点停止。录成之前先核页面确实说过没录成，免得录成后那一格空过。
"""
from __future__ import annotations

import json
import threading
import time

import cowork_cc_guide_operator_lib as cowork
import erp_cc_guide_operator_lib as erp
from cc_lib import JS
from cowork_cc_guide_docs_lib import HELP

CONTINUE, LATE, HELD, PRODUCT, ERP, COWORK = "continue", "late", "held", "product", "erp", "cowork"
STAYS = (HELD, PRODUCT)   # 停下就不再动的
LIBS = {ERP: erp, COWORK: cowork}
DOCNUM = "RR-CATCHUP"
LOST_TITLE = "FLOW-LOST"
LOST = "push.result_unknown"  # 任务里这一行记的结果不明：造的那台电脑核不了（够不到账套 / 已离线），两个产品都是问人（12-24）
WATCH: dict = {}
# 说这张没录成的字（步骤行、结果卡、收尾那句、待答卡都从这几个词里取，`frontend/assistant/src/i18n.ts`、`operator.end.*`）
# 「已停止」不在里面：答过的继续卡收成一行「已停止 · 继续」，说的是经过，不是此刻
BAD = ("失败", "未完成", "结果不明", "需要处理", "待处理")

TASK = """
task = frappe.get_doc("Pearnly Express Operator Task", {task!r})
row = next((r for r in task.get("documents") or [] if r.doc_id.split(":")[-1] == {doc!r}), None)
"""
ERP_LOOK = TASK + """
made = frappe.db.get_value("ERP LINE Intake", {doc!r}, ["purchase", "sales_document"], as_dict=True) or {{}}
job = frappe.db.get_value("Purchase Document" if made.purchase else "ERP Sales Document", made.purchase or made.sales_document, "ledger_job") if made else None
made = made.purchase if made else None
"""
COWORK_LOOK = TASK + """
import sys
sys.path.insert(0, "/workspace/scripts/regression")
import cowork_receipt
job = frappe.db.get_value("Cowork OCR History", {doc!r}, "last_push_record")
record = frappe.get_doc("Cowork Push Record", job) if job else None
if record and record.status not in ("pending", "leased") and not record.result_unknown:
    job = None  # 停止撤掉的那条：等继续后的新一条
"""
SEE = """
print(json.dumps({"state": row.state if row else "", "reason": (row.reason or "") if row else "", "job": job or ""}))
"""


def _erp_lose(run, seen):
    """领走后过了租约没回报、收回的样子（`cc_desktop.jobs._recover`）；任务名改了页面才去点停止。"""
    run(f"""
from pearnly_core.cc_desktop import devices, jobs
frappe.set_user({erp.USER!r})
device = devices.register(device_key="flow-catch-up-" + frappe.generate_hash(length=32), device_name="FLOW-LOST")["device"]
frappe.db.set_value("Pearnly CC Job", job, {{"status": "queued", "reason": jobs.LOST, "attempt": 1, "fence": 1, "route_device": device,
                    "meta_json": None, "lease_device": None, "lease_expires_at": None, "writing_key": None}}, update_modified=False)
frappe.db.set_value("Purchase Document", made, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
frappe.db.set_value("Pearnly Express Operator Task", task.name, "title", {LOST_TITLE!r}, update_modified=False)
frappe.db.commit()
print(json.dumps({{"device": device}}))
""")


def _erp_enter(run, seen):
    return run(f"""
from pearnly_core.cc_desktop import jobs
frappe.db.set_value("Pearnly CC Job", job, {{"status": "success", "reason": "", "docnum": {DOCNUM!r}, "writing_key": None}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name(job))
frappe.db.commit()
print(json.dumps({{"state": frappe.db.get_value("Purchase Document", made, "ledger_state"),
                  "docnum": frappe.db.get_value("Purchase Document", made, "ledger_docnum")}}))
""")


def _cowork_lose(run, seen):
    """电脑领走一小时没回报：过期转结果不明，锁留着；领单时的凭据记下，迟到的回执还用它。"""
    seen["claim"] = run("""
claim = cowork_receipt.lease(job, hours_ago=1)
cowork_receipt.lost(job)
print(json.dumps(claim))
""")


def _cowork_enter(run, seen):
    claim = repr(seen["claim"]) if seen.get("claim") else "cowork_receipt.lease(job)"
    return run(f"""
print(json.dumps(cowork_receipt.written(job, {claim}, {DOCNUM!r})))
""")


HUMAN = {HELD: "[OPERATOR_ITEM_MISSING] ตกลง ยกเลิก เพิ่ม แก้ไข", PRODUCT: "[PERIOD_LOCKED] the period is closed"}


def _erp_hold(run, seen):
    run(f"""
from pearnly_core.cc_desktop import jobs
frappe.db.set_value("Pearnly CC Job", job, {{"status": "manual", "reason": {HUMAN[seen["scene"]]!r}, "writing_key": None}}, update_modified=False)
jobs.products.job_changed(jobs.find_by_name(job))
frappe.db.commit()
print("{{}}")
""")


def _cowork_hold(run, seen):
    run(f"""
cowork_receipt.stopped(job, cowork_receipt.lease(job), {HUMAN[seen["scene"]]!r})
print("{{}}")
""")


HOLD = {ERP: _erp_hold, COWORK: _cowork_hold}
HALF = {ERP: (ERP_LOOK, _erp_lose, _erp_enter), COWORK: (COWORK_LOOK, _cowork_lose, _cowork_enter)}


def _watch(lab, site, params, seen):
    """电脑那一半：每两秒看一次，走到该它动的时候动一次。"""
    look, lose, enter = HALF[params["product"]]
    look, late = look.format(task=params["task"], doc=params["doc"]), params["scene"] == LATE

    def run(body):
        return lab.python(site, look + body)

    stop, stage, held_at, first = seen["stop"], "handed", 0.0, ""
    while not stop.wait(2):
        got = run(SEE)
        if stage == "handed" and got["state"] == "queued" and got["job"]:
            if late or params["scene"] in STAYS:
                time.sleep(6)  # 等页面先画出交出去的那一版
                (lose if late else HOLD[params["product"]])(run, seen)
            if params["scene"] in STAYS:
                return
            stage, first = "waiting", got["job"]
        elif stage == "waiting" and got["state"] == "not_done":
            seen["stopped"], stage, held_at = got, "stopped", time.monotonic()
        elif stage == "waiting" and not late and got["state"] == "queued" and got["job"] not in ("", first):
            stage = "stopped"  # 停下与点继续挨得近，两次看之间已换成新的一件
        if stage == "stopped" and got["job"] and (time.monotonic() - held_at > 25 if late else got["state"] == "queued"):
            time.sleep(3 if late else 15)  # 继续后先让它录一会儿：看重录期间页面怎么说
            seen["after"] = enter(run, seen)
            return


def prepare(lab, manifest, product, scene, business="purchase"):
    params = LIBS[product].prepare(lab, manifest, business)
    params = {**params, "product": product, "scene": scene, "doc": params.get("doc") or params["intake"]}
    seen = {"stop": threading.Event(), "scene": scene}
    WATCH[params["session"]] = seen

    def run():
        try:
            _watch(lab, manifest["site"], params, seen)
        except Exception as error:  # noqa: BLE001 —— 另一条线程里的错记下来，由 verify 报
            seen["error"] = repr(error)[:400]

    seen["thread"] = threading.Thread(target=run, daemon=True)
    seen["thread"].start()
    return params


def steps(params, camera_code=None):
    # 整段对话的可见文字：步骤组展开、结果卡、收尾那句、待答卡都在里面；答过的卡收成一行
    read = ("const thread=()=>{const menu=q('[data-slot=\"cc-business-menu\"]')?.innerText||''; "  # 业务菜单上有个「待处理」按钮，不算
            "const all=q('[data-slot=\"aui_thread-viewport\"]')?.innerText||''; return menu?all.split(menu).join(''):all;}; "
            "const row=()=>card()?.querySelector('[data-doc]'); const step=()=>q('[data-slot=\"cc-op-row\"]'); "
            f"const bad=()=>{json.dumps(list(BAD), ensure_ascii=False)}.filter(w=>thread().includes(w)); "
            "const now=()=>({row: row()?.dataset.status||'', rowText: row()?.innerText.trim()||'', step: step()?.dataset.tone||'', "
            "title: thread().split('\\n').filter(l=>l.includes('填写了单据')).join(' / '), rowWhy: row()?.querySelector('span span')?.innerText.trim()||'', "
            "bad: bad(), asking: qa('button[data-slot=\"cc-op-retry\"],[data-slot=\"cc-askq-option\"],button[data-slot=\"cc-op-resume\"]').length, reloaded: !window.__catchUp}); ")
    base, late = LIBS[params["product"]], params["scene"] == LATE
    erp_late = late and params["product"] == ERP
    # `until` 不等 async 函数：自己一圈圈问，等到电脑那一半把写账件弄成「领走后没了回执」
    wait_lost = (f"for(let k=0;k<60;k++){{const t=await call('pearnly_core.express_operator.api.task_get',{{name:{json.dumps(params['task'])}}}); "
                 f"if((t||{{}}).title==={json.dumps(LOST_TITLE)}) break; await sleep(1000);}} ") if erp_late else ""
    if params["scene"] in STAYS:
        settled = ("await until(()=>/失败 \\d+ 张/.test(thread()),240); await until(()=>row()&&row().dataset.status!=='queued',160); await sleep(1500); "
                   "const seen_={...now()}; await openSteps('cc-op-row'); await sleep(400); return {...seen_, step: step()?.dataset.tone||'', stepText: step()?.innerText||'', "
                   "ends: thread().split('\\n').filter(l=>l.includes('未完成 1 张')), reloaded: !window.__catchUp};")
        return [*base.steps(params, camera_code),
                {"name": "停下", "shot": True, "file": "3-held", "js": JS + HELP + read + "window.__catchUp=true; " + settled},
                {"name": "刷新", "wait_ms": 6000, "js": "setTimeout(()=>location.reload(),0); return true;"},
                {"name": "刷新后", "shot": True, "file": "4-reloaded", "js": JS + HELP + read + settled}]
    out = [*base.steps(params, camera_code),
           {"name": "点停止", "shot": True, "file": "3-stopped", "js": JS + HELP + read + "window.__catchUp=true; " + wait_lost +
            ("" if late and not erp_late else "await until(()=>q('[data-stop]'),160); ") + "const stop=q('[data-stop]'); "
            + ("" if late and not erp_late else "stop?.click(); ") +
            "await openSteps('cc-op-row'); await until(()=>['failed','unknown'].includes(step()?.dataset.tone),160); "
            # 等电脑时结果卡每 30 秒自己取一次：等它也定成没录成、不再自己取了才往下走（真机上人点得慢，就是这一步之后卡不再变）
            "await until(()=>row()&&!['queued','entered'].includes(row().dataset.status),200); await sleep(1500); "
            "return {stop: !!stop, ...now()};"}]
    if not late:
        out.append({"name": "点继续", "js": JS + HELP + read +
                    "const b=await until(()=>q('[data-slot=\"cc-op-resume\"]:is(button),button[data-slot=\"cc-op-resume\"]'),120); "
                    "q('button[data-slot=\"cc-op-resume\"]')?.click(); const quiet=await until(()=>!bad().length,40); return {clicked: !!b, quiet, ...now()};"})
    out.append({"name": "录成后", "shot": True, "file": "4-entered", "js": JS + HELP + read +
                "await until(()=>step()?.dataset.tone==='done',480); await until(()=>row()?.dataset.status==='entered'&&!bad().length&&!now().asking,120); "
                f"return {{...now(), numbers: thread().split({json.dumps(DOCNUM)}).length-1}};"})
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    stopped, done = by.get("点停止") or {}, by.get("录成后") or {}
    cases = LIBS[params["product"]].judge(params, results, camera_code)
    if params["scene"] in STAYS:
        for name in ("停下", "刷新后"):
            seen = by.get(name) or {}
            why = str(seen.get("rowWhy") or "")
            cases.append({"case": f"{name}：下面的结果卡与上面的步骤行是同一个结论、同一句原因，不写「已跳过」", "seen": seen,
                          "ok": seen.get("step") == "failed" and seen.get("row") == "failed" and bool(why) and why in str(seen.get("stepText") or "")
                          and "已跳过" not in str(seen.get("rowText") or "") and seen.get("reloaded") is (name == "刷新后")})
            if params["scene"] == PRODUCT:
                cases.append({"case": f"{name}：收尾那句也说这个具体原因，整段对话没有「需要处理」", "seen": seen,
                              "ok": bool(seen.get("ends")) and all(why in line for line in seen["ends"]) and "需要处理" not in (seen.get("bad") or [])})
        return cases
    if params["scene"] == LATE:
        cases.append({"case": "结果不明期间：步骤标题不说失败，下面的结果卡也是结果不明（D-34、D-35）", "seen": stopped,
                      "ok": bool(stopped.get("title")) and "失败" not in stopped["title"] and stopped.get("row") == "unconfirmed"})
    cases.append({"case": "停止后这张先说没录成（录成后那一格才不是空过）", "seen": stopped,
                  "ok": (bool(stopped.get("stop")) or params["product"] == COWORK) and stopped.get("step") in ("failed", "unknown") and bool(stopped.get("bad"))
                  and stopped.get("row") not in ("", "queued", "entered")})
    if params["scene"] == CONTINUE:
        cases.append({"case": "有「继续」，点得到", "seen": by.get("点继续"), "ok": bool((by.get("点继续") or {}).get("clicked"))})
        cases.append({"case": "点继续后正在重录：步骤标题、收尾那句、结果卡都不再说上一轮的失败", "seen": by.get("点继续"),
                      "ok": bool((by.get("点继续") or {}).get("quiet"))})
    cases.append({"case": "录成后不刷新页面：单据步骤、结果卡都是已录入带单号，整段对话没有一处还说没录成", "seen": done,
                  "ok": done.get("step") == "done" and done.get("row") == "entered" and DOCNUM in (done.get("rowText") or "")
                  and done.get("bad") == [] and done.get("asking") == 0 and not done.get("reloaded") and (done.get("numbers") or 0) >= 2})
    return cases


def verify(lab, manifest, params, camera_code=None):
    seen = WATCH[params["session"]]
    seen["thread"].join(30)
    seen["stop"].set()
    got = {k: seen.get(k) for k in ("stopped", "after", "error")}
    if params["scene"] in STAYS:
        cases = [*LIBS[params["product"]].verify(lab, manifest, params, camera_code),
                 {"case": "电脑那一半照走：回执停在要人处理", "seen": got, "ok": not got["error"]}]
        if params["scene"] == PRODUCT:
            told = lab.python(manifest["site"], f"""
from pearnly_core.execution import language
from pearnly_core.express_operator import feed
with language.use("zh"):
    rows = feed.report_rows(frappe.get_doc("Pearnly Express Operator Task", {params["task"]!r}), frappe._)
print(json.dumps([row[5] for row in rows[1:]]))
""")
            cases.append({"case": "报告里这一张也说具体原因", "seen": told, "ok": bool(told) and all(told) and "需要处理" not in told})
        return cases
    return [*LIBS[params["product"]].verify(lab, manifest, params, camera_code),
            {"case": "电脑那一半照走：停下后写成一次，单据已写入带单号", "seen": got,
             "ok": not got["error"] and (params["scene"] == CONTINUE or (got["stopped"] or {}).get("reason") == LOST) and (got["after"] or {}).get("docnum") == DOCNUM}]


def cleanup(lab, manifest, params):
    seen = WATCH.pop(params.get("session"), None)
    if seen:
        seen["stop"].set()
        seen["thread"].join(60)
    LIBS[params["product"]].cleanup(lab, manifest, params)
    if params["product"] == ERP:
        lab.python(manifest["site"], """
for name in frappe.get_all("Pearnly CC Device", filters={"device_label": "FLOW-LOST", "retired_at": ["is", "not set"]}, pluck="name"):
    frappe.db.set_value("Pearnly CC Device", name, {"retired_at": frappe.utils.now_datetime(), "token_digest": None}, update_modified=False)
frappe.db.commit()
print("{}")
""")
