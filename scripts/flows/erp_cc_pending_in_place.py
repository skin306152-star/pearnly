"""流程用例：ERP 版 CC 待处理里「要人选」的单在对话里原处出题（12-22）。

原来：对话末尾「需要处理」框、右侧栏「其余月份」里点一行只打开浏览器里的单据页。改后本人有开单权的采购 / 销售单（服务端
`express.pending` 给 ``guide``）点了就在这家公司这个月的对话开单据引导；从别的月份的对话点，先进那个月的对话再开。

备数同 `erp_cc_guide_pending`：一张停下、要人选的销售单（本月），一段这家公司本月的直写对话；另开一段上个月的直写对话。
1. 打开上个月的对话：对话末尾没有框（那张单是本月的）；右侧栏「待处理」列着这张，是「开引导」的那种行；
2. 点它：页面进到本月那段对话，出来的是销售引导卡，没有打开新窗口。
verify：销售引导运行开在本月那段对话里、交进来的单里有这一张；上个月的对话没有开引导。
"""
from __future__ import annotations

import json

import erp_cc_guide_pending as pending_flow
from cc_conversation_ledger import OPEN_PANEL
from cc_lib import JS

TITLE = "ERP 版 CC 待处理「要人选」的销售单原处出题：在上个月的对话里点右侧栏那一行，进本月的对话并开出销售引导卡（12-22）"
USER = pending_flow.USER
HELP = pending_flow.HELP


def prepare(lab, manifest):
    params = pending_flow.prepare(lab, manifest)
    try:
        made = lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
frappe.set_user({USER!r})
before = frappe.utils.add_months(frappe.utils.get_first_day(frappe.utils.today()), -1).strftime("%Y-%m")
other = sessions.create(project={params['company']!r}, period=before, mode="chat")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": other["id"]}}, "title", {params['tag'] + '-before'!r})
frappe.db.commit()
from pearnly_erp_portal.express import pending
counts = pending.pending_counts()
month = frappe.utils.today()[:7]
row = next((r for r in counts["months"] if r["company"] == {params['company']!r} and r["month"] == month), {{}})
print(json.dumps({{"other": other["id"], "spot": row.get("conversation") or ""}}))
""")
    except Exception:
        pending_flow.cleanup(lab, manifest, params)
        raise
    return {**params, **made}


def steps(params, camera_code=None):
    return [
        {"name": "打开上个月的对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['other'])})),0); return true;"},
        {"name": "侧栏那一行", "shot": True, "file": "1-panel", "js": JS + HELP +
         "await until(()=>composerReady(),160); window.__opened=[]; window.open=(url)=>{window.__opened.push(String(url)); return null;}; "
         + OPEN_PANEL +
         "const box=()=>q('[data-slot=\"cc-company-pending\"]'); await until(()=>box(),120); "
         "if(box()&&!box().querySelector('[data-slot=\"cc-pending-row\"]')) box().querySelector('.cc-panel-card-toggle[aria-expanded=\"false\"]')?.click(); "
         "const lines=()=>[...(box()?.querySelectorAll('[data-slot=\"cc-pending-row\"]')||[])]; await until(()=>lines().length,80); await sleep(500); "
         "return {inChat: !!q('[data-slot=\"cc-pending-in-chat\"]'), rows: lines().map(r=>({act: r.dataset.act||'', text: r.innerText.slice(0,120)}))};"},
        {"name": "点那一行", "shot": True, "file": "2-card", "js": JS + HELP +
         "const row=qa('[data-slot=\"cc-company-pending\"] [data-slot=\"cc-pending-row\"][data-act=\"guide\"]')[0]; row?.click(); "
         "await until(()=>card()?.dataset.business==='sales',240); await sleep(1500); "
         "return {clicked: !!row, url: location.href, business: card()?.dataset.business||'', stage: card()?.dataset.stage||'', "
         "opened: window.__opened||[], box: !!q('[data-slot=\"cc-pending-in-chat\"]')};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    panel, card = by.get("侧栏那一行") or {}, by.get("点那一行") or {}
    return [
        {"case": "上个月的对话：末尾没有「需要处理」框，右侧栏「待处理」列着本月那张、点了是开引导", "seen": panel,
         "ok": not panel.get("inChat") and any(row.get("act") == "guide" for row in panel.get("rows") or [])},
        {"case": "点它：进到本月那段对话，出来销售引导卡；没有打开单据页，框让位给卡", "seen": {"spot": params.get("spot"), **card},
         "ok": bool(card.get("clicked")) and card.get("business") == "sales" and bool(params.get("spot"))
         and params["spot"] in card.get("url", "") and not card.get("opened") and not card.get("box")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": ["in", [{params['spot']!r}, {params['other']!r}]]}},
                      fields=["session_id", "business", "status", "documents"], limit_page_length=20)
print(json.dumps({{"runs": [{{**row, "documents": json.loads(row.documents or "{{}}").get("doc_ids") or []}} for row in rows]}}, default=str))
""")
    runs = got.get("runs") or []
    mine = [run for run in runs if run["session_id"] == params["spot"] and run["business"] == "sales"]
    return [{"case": "销售引导开在本月那段对话、带着这张单；上个月的对话没有开引导", "seen": runs,
             "ok": len(mine) == 1 and params["pending_doc"] in mine[0]["documents"]
             and not any(run["session_id"] == params["other"] for run in runs)}]


def cleanup(lab, manifest, params):
    if params.get("other"):
        lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
frappe.set_user({USER!r})
if frappe.db.exists("Pearnly Assistant Session", {{"session_id": {params['other']!r}}}):
    sessions.delete({params['other']!r})
frappe.db.commit()
print("{{}}")
""")
    pending_flow.cleanup(lab, manifest, params)
