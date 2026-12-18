"""流程用例：ERP 版 CC 直写采购确定之后，后台写入那一刻停在要人选——同一张引导卡原地转回出题（车 2，12-18）。

原来：ERP 后台准备停在要选只发网页弹窗事件，对话里没有卡（盘点 B3）。现在结果行标「要选」，页面随即请服务端把这张卡转回出题、只问停下的
这几张（`guide.run.reask`），不另开卡。

造法：数据与开卡同 `erp_cc_guide_direct_lib`（一张对话收单记录，直写对话，`run.start(doc_ids)`）；题卡按推荐 / 第一项作答、确定，都在
prepare 里用引擎同一组函数做（同代录回执由脚本写入的做法）；确定后把提交出的采购单记成「写账停在要人选」（``ledger_state=held``、
``ledger_reason=choice_needed:…``、``ledger_needed``，同 `express.push` 停下时写的那几栏）。实验栈没有电脑，后台准备的那一下由脚本代替。

页面：打开这段对话 → 那张引导卡不再是结果卡，原地转回（同一个运行、版本前进），只剩这一张；对话里没有第二张引导卡。
题目本身此刻判不判得出（与推送停下的同一判据）由单测守（`test_cc_guide_documents`、`test_erp_guide_documents`）。
"""
from __future__ import annotations

import json

import erp_cc_guide_direct_lib as direct
import erp_cc_operator_intake as intake_flow
from cc_lib import JS

TITLE = "ERP 版 CC 直写采购确定后写入停在要人选：同一张引导卡原地转回出题、只剩这一张，不另开卡（车 2）"
BUSINESS = "purchase"
USER = intake_flow.USER


def prepare(lab, manifest):
    params = direct.prepare(lab, manifest, BUSINESS)
    try:
        done = lab.python(manifest["site"], f"""
import json as _json
from pearnly_core.assistant.guide import run
frappe.set_user({USER!r})
name = {params['run']!r}
out = {{}}
try:
    for _round in range(4):
        view = run.view_of(name)
        if view.get("stage") != "asking" or not (view.get("card") or {{}}).get("questions"):
            break
        answers = []
        for q in view["card"]["questions"]:
            options = q.get("options") or []
            hit = next((o for o in options if o.get("recommended")), options[0] if options else None)
            if hit:
                answers.append({{"key": q["key"], "value": hit["code"]}})
        run.answer(name, {{"answers": answers}}, view["version"])
        frappe.db.commit()
    view = run.view_of(name)
    out["before"] = {{"stage": view.get("stage"), "status": view.get("status")}}
    found = run.confirm(name, view["version"], (view.get("review") or {{}}).get("seen"))
    frappe.db.commit()
    record = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, ["status", "purchase"], as_dict=True) or {{}}
    if record.get("purchase"):
        # 先等确定排的后台准备落定（单子排上写账件），否则它晚一步跑会把下面记的「停在要选」盖回排队
        import time as _time
        for _wait in range(90):
            frappe.db.commit()
            now = frappe.db.get_value("Purchase Document", record["purchase"], ["ledger_state", "ledger_job"], as_dict=True) or {{}}
            if now.get("ledger_job") or now.get("ledger_state") not in (None, "", "queued"):
                break
            _time.sleep(1)
        out["settled"] = now
        needed = [{{"kind": "account", "subject": "purchase|lab-after-push", "label": "Lab", "options": []}}]
        frappe.db.set_value("Purchase Document", record["purchase"], {{
            "ledger_state": "held", "ledger_reason": "choice_needed:account", "ledger_job": None,
            "ledger_needed": _json.dumps(needed)}}, update_modified=False)
        frappe.db.commit()
    out.update(status=found.get("status"), version=found.get("version"), purchase=record.get("purchase") or "")
except Exception as error:
    frappe.db.rollback()
    out["error"] = repr(error)[:300]
print(_json.dumps(out, default=str))
""")
    except Exception:
        direct.cleanup(lab, manifest, params)
        raise
    return {**params, "confirmed": done}


def steps(params, camera_code=None):
    return [
        {"name": "打开直写对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "转回", "shot": True, "file": "1-back", "js": JS +
         f"const RUN={json.dumps(params['run'])}; const card=()=>[...document.querySelectorAll('[data-run=\"'+RUN+'\"]')].pop(); "
         "await until(()=>card()&&card().dataset.status&&card().dataset.status!=='done',240); "
         "await until(()=>card()&&(card().querySelector('[data-slot=\"cc-askq-option\"]')||card().querySelector('[data-slot=\"cc-guide-confirm\"]')),160); "
         "await sleep(1200); "
         "const c=card(); const runs=[...document.querySelectorAll('[data-run]')].map(x=>x.dataset.run); "
         "return {found: !!c, status: c?.dataset.status||'', stage: c?.dataset.stage||'', "
         "result: !!c?.querySelector('[data-slot=\"cc-guide-result\"]'), "
         "docs: [...(c?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc), "
         "ask: !!c?.querySelector('[data-slot=\"cc-askq-option\"]'), text: (c?.innerText||'').slice(0,400), confirm: !!c?.querySelector('[data-slot=\"cc-guide-confirm\"]'), runs: [...new Set(runs)]};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    back = by.get("转回") or {}
    confirmed = params.get("confirmed") or {}
    return [
        {"case": "准备：题卡答完、确定办完，提交出了采购单并记成写入停在要人选", "seen": confirmed,
         "ok": confirmed.get("status") == "done" and bool(confirmed.get("purchase")) and not confirmed.get("error")},
        {"case": "打开对话：同一张引导卡原地转回（不再是结果卡），对话里只有这一张引导卡", "seen": back,
         "ok": back.get("found") is True and back.get("status") in ("asking", "reviewing") and not back.get("result")
         and back.get("runs") == [params["run"]]},
        {"case": "转回后能接着办：出题（判定此刻判得出停下的那一题时），或复核卡带「写入」（判不出时；实验栈里停下那一题是脚本记的，"
                 "判定不出，落在这里）", "seen": back,
         "ok": back.get("ask") is True or back.get("confirm") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
guide = frappe.db.get_value("Pearnly Assistant Guide Run", {params['run']!r}, ["status", "documents", "version"], as_dict=True) or {{}}
runs = frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": {params['session']!r}}}, pluck="name")
state = json.loads(guide.get("documents") or "{{}}")
print(json.dumps({{"status": guide.get("status"), "only": state.get("only"), "reasked": state.get("reasked"), "runs": runs}}, default=str))
""")
    return [
        {"case": "库里：这次引导回到出题（asking），只剩停下的那一张、记了已转回一次；这段对话只有这一次引导", "seen": got,
         "ok": got.get("status") == "asking" and got.get("only") == [params["doc_id"]]
         and got.get("reasked") == [params["doc_id"]] and got.get("runs") == [params["run"]]},
    ]


def cleanup(lab, manifest, params):
    return direct.cleanup(lab, manifest, params)
