"""「单据」引导按对话选择器的月份列单（D-96，12-24）：两个产品同一套走法，`erp_cc_guide_no_month.py`、`cowork_cc_guide_no_month.py` 各调一次。

备数用各自那份「单据」流程的（一张本月的单、一段挂好公司的直写对话），再把对话的月份清成「不指定」。页面上全靠点：
点菜单「单据」→ 删除 →（ERP 再选方向）→ 卡上问月份，填本月 → 选择器跟着写本月、清单里有这张单、打字搜得到 → 选它到复核；
这时在选择器上改成上个月 → 卡回到选单、按旧月份选的不留、清单与搜索都没有这张单；改回本月 → 又有了；改成不指定 → 又问月份。
"""
from __future__ import annotations

import json

import cowork_cc_guide_form_lib as form
from cc_lib import JS
from cc_operator_month import MONTH as CHIP

READ = """
const page=()=>card()?.querySelector('[data-slot="cc-guide-question"]');
const codes=()=>[...(page()?.querySelectorAll('[data-slot="cc-guide-option"]')||[])].map(o=>o.dataset.code);
const find=async(txt)=>{ const box=page()?.querySelector('[data-slot="cc-guide-search"] input, input[data-slot="cc-guide-search"], input[type="search"]');
  if(!box) return null; setVal(box,txt); await sleep(3500); const out=codes(); setVal(box,''); await sleep(800); return out; };
const state=async()=>({status: card()?.dataset.status||'', key: page()?.dataset.key||'', codes: codes(), found: page()?.dataset.key==='items'?await find(NUMBER):null});
const day=(back)=>{ const now=new Date(); const d=new Date(now.getFullYear(), now.getMonth()-back, 1); return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0'); };
const chip=async()=>mobile()?(await listed('chat')).find(s=>s.id===SESSION)?.period||'':(await look()).text;
// 手机：对话里还没有消息时没有「…」菜单、改不了月份（原来就这样），用页面改月份的同一个接口，等于在另一台设备上改
const move=async(nth)=>{
  if(mobile()){ const row=(await listed('chat')).find(s=>s.id===SESSION); const r=await fetch('/api/method/pearnly_core.assistant.api.move',{method:'POST',
    headers:{'Content-Type':'application/json','X-Frappe-CSRF-Token':window.csrf_token||window.frappe?.csrf_token||''},
    body:JSON.stringify({session_id:SESSION, project:row?.project||'', period:nth<0?'':day(nth), scope:row?.scope||''})}); return r.ok; }
  await look(); press(q('[data-slot="cc-period-chip"]'));
  const months=()=>qa('[role="menuitem"]').filter(e=>seen(e)&&/20\\d\\d|25\\d\\d/.test(e.innerText)&&!e.querySelector('.lucide-calendar'));
  if(!await until(()=>months().length>5,40)) return false;
  const rows=months(); (nth<0?rows[rows.length-1].parentElement.lastElementChild:rows[nth]).click(); await sleep(400); return true; };
"""


def blank(lab, manifest, session):
    lab.python(manifest["site"], f"""
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": {session!r}}}, "period", "", update_modified=False)
frappe.db.commit()
print("{{}}")
""")


def steps(params, search, extra=None):
    js = JS + form.HELP + CHIP + f"const NUMBER={json.dumps(search)}, SESSION={json.dumps(params['session'])}, DOC={json.dumps(params['doc'])}; " + READ
    until = "await until(()=>%s,80); await sleep(700); "
    return [
        form.open_conversation(params), form.open_business("documents"),
        form.answer({"action": "delete", **(extra or {}), "period": params["month"]}, name="答到选单", stop="items"),
        {"name": "选单", "shot": True, "file": "1-items", "js": js + until % "codes().includes(DOC)" +
         "return {...await state(), chip: await chip()};"},
        {"name": "到复核", "js": js + "page()?.querySelector('[data-slot=\"cc-guide-option\"][data-code=\"'+DOC+'\"]')?.click(); await sleep(300); "
         "card()?.querySelector('[data-slot=\"cc-askq-next\"]')?.click(); " + until % "card()?.dataset.status==='reviewing'" + "return {status: card()?.dataset.status||''};"},
        {"name": "改成上个月", "shot": True, "file": "2-other-month", "js": js + "const moved=await move(1); " + until % "page()?.dataset.key==='items'" + "return {moved, ...await state()};"},
        {"name": "改回本月", "js": js + "const moved=await move(0); " + until % "codes().includes(DOC)" + "return {moved, ...await state()};"},
        {"name": "改成不指定", "shot": True, "file": "3-asks-again", "js": js + "const moved=await move(-1); " + until % "page()?.dataset.key==='period'" + "return {moved, ...await state()};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    doc, year = params["doc"], params["month"][:4]
    asked = {page.get("key"): page.get("title") for page in (by.get("答到选单") or {}).get("pages") or ()}
    first, review, other, again, none = (by.get(k) or {} for k in ("选单", "到复核", "改成上个月", "改回本月", "改成不指定"))
    return [
        {"case": "没定月份：卡上先问月份，不给空清单", "seen": asked, "ok": asked.get("period") == "月份" and "items" not in asked},
        {"case": "答了月份：选择器跟着写本月，清单里有这张单，打字搜得到", "seen": first,
         "ok": first.get("key") == "items" and doc in (first.get("codes") or []) and doc in (first.get("found") or []) and year in (first.get("chip") or "")},
        {"case": "选了到复核", "seen": review, "ok": review.get("status") == "reviewing"},
        {"case": "复核时改成上个月：回到选单，清单与搜索都按上个月", "seen": other,
         "ok": bool(other.get("moved")) and other.get("status") == "asking" and other.get("key") == "items"
         and doc not in (other.get("codes") or []) and doc not in (other.get("found") or [])},
        {"case": "改回本月：清单与搜索又有这张单", "seen": again, "ok": bool(again.get("moved")) and doc in (again.get("codes") or []) and doc in (again.get("found") or [])},
        {"case": "改成不指定：又问月份", "seen": none, "ok": bool(none.get("moved")) and none.get("key") == "period"},
    ]


def verify(lab, manifest, session):
    seen = lab.python(manifest["site"], f"""
runs = frappe.get_all("Pearnly Assistant Guide Run", filters={{"session_id": {session!r}, "business": "documents"}}, fields=["status", "period", "answers"])
print(json.dumps({{"runs": runs, "period": frappe.db.get_value("Pearnly Assistant Session", {{"session_id": {session!r}}}, "period")}}, default=str))
""")
    runs = seen.get("runs") or []
    return [{"case": "库里：还是同一次引导，月份跟着选择器清掉，按旧月份选的单不留", "seen": seen,
             "ok": len(runs) == 1 and runs[0]["status"] == "asking" and not runs[0]["period"] and not seen["period"]
             and "items" not in json.loads(runs[0]["answers"] or "{}")}]
