"""先选公司（用户 12-02 / 12-22 定）的页面脚本与判据，ERP（`cc_company_first`）与 Cowork（`cowork_cc_company_first`）同一份。

两家公司的账号（多家不预选）：
1. 新对话没选公司：没有业务菜单，只有「公司」；
2. 直接加一张票：先弹「选择公司」，票还没传（没有建对话）；选好公司票接着传、不用重选，业务菜单出来；
3. 发出：开采购引导卡并交进识别（公司已定，不是「未选公司」）；
4. 早先没挂公司的老对话：没有业务菜单；ERP 打字说收款、Cowork 点「公司」→ 弹「选择公司」→ 选好这段对话就挂上，业务菜单出来（不用重开）。
"""
from __future__ import annotations

import json

from cc_guide_composer_lib import CARD, PIXEL
from cc_lib import JS

HELP = (
    f"const card=()=>{CARD}; const box=()=>q('[data-slot=\"cc-company-picker\"]'); "
    # 这段对话此刻写着哪家公司：电脑看输入框下巴，手机看问候下面那一行 / 顶栏第二行
    "const company=()=>((qa('[data-slot=\"cc-chin-company\"]').find(seen)||q('.cc-mtitle-sub'))?.innerText||'').trim(); "
    "const choose=async title=>{const row=()=>[...box().querySelectorAll('[data-slot=\"cc-candidates\"] .cc-list-row')].find(e=>e.innerText.split('\\n')[0].includes(title)); "
    "await until(()=>box().querySelector('.cc-list-row'),60); const input=box().querySelector('input'); "
    "Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,title); input.dispatchEvent(new Event('input',{bubbles:true})); "
    "if(!await until(row,40)){for(const tab of [...box().querySelectorAll('[role=\"tab\"]')]){tab.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,button:0})); if(await until(row,20)) break;}} "
    "if(!row()) return false; row().click(); return await until(()=>!box()&&company().includes(title),80);}; "
)


def steps(params, camera_code=None):
    title, name = json.dumps(params["title"]), json.dumps(params["file"])
    old = json.dumps(params["old"])
    head = JS + HELP
    if params.get("typed"):
        reach = f"const sent=await say({json.dumps(params['typed'])}); const popped=await until(box,240); const opened=!!card(); "
    else:
        reach = ("const sent=null; let popped=false; const chin=qa('[data-slot=\"cc-chin-company\"]').find(seen); if(chin) chin.click(); "
                 "else{const more=qa('.cc-mpill button[aria-haspopup=\"menu\"]').find(seen); more&&press(more); "
                 "await until(()=>q('[data-slot=\"cc-menu-company\"]'),40); q('[data-slot=\"cc-menu-company\"]')?.click();} popped=await until(box,60); const opened=null; ")
    return [
        {"name": "新对话", "shot": True, "file": "1-new", "js": head +
         "await until(composerReady,200); await sleep(2500); return {company: company(), menu: !!menuRow(), session: new URL(location.href).searchParams.get('c')||''};"},
        {"name": "加票", "shot": True, "file": "2-picker", "js": head + f"""
if(!window.__fileHook){{window.__fileHook=1; const orig=HTMLInputElement.prototype.click;
  HTMLInputElement.prototype.click=function(){{ if(this.type==='file'&&window.__nextFile){{const dt=new DataTransfer(); dt.items.add(window.__nextFile);
    window.__nextFile=null; this.files=dt.files; this.dispatchEvent(new Event('change',{{bubbles:true}})); return;}} return orig.apply(this,arguments);}};}}
const bytes=Uint8Array.from(atob({json.dumps(PIXEL)}),c=>c.charCodeAt(0));
window.__nextFile=new File([bytes], {name}, {{type:'image/png'}});
qa('button.cc-attach').find(seen).click();
const popped=await until(box,60); await sleep(1200);
const recents=!!q('[data-slot="cc-company-picker-recents"]');
return {{popped, recents, uploaded: performance.getEntriesByType('resource').filter(e=>e.name.includes('assistant.api.upload')).length,
  session: new URL(location.href).searchParams.get('c')||''}};"""},
        {"name": "选公司", "shot": True, "file": "3-chosen", "js": head + f"const chosen=await choose({title}); "
         f"const kept=await until(()=>qa('[aria-label]').some(e=>(e.getAttribute('aria-label')||'').includes({name})),80); "
         "const ready=await until(()=>{const b=q('button.aui-composer-send'); return b&&!b.disabled;},160); const menu=await until(()=>menuRow(),80); "
         "return {chosen, company: company(), kept, ready, menu, keys: await menuKeys()};"},
        {"name": "发出", "js": head + "q('button.aui-composer-send').click(); const opened=await until(()=>card(),240); await sleep(8000); "
         "return {opened, session: new URL(location.href).searchParams.get('c')||''};"},
        {"name": "重新打开", "wait_ms": 6000, "js": "setTimeout(()=>location.reload(),0); return true;"},
        {"name": "引导卡", "shot": True, "file": "4-card", "js": head +
         "const stageOf=c=>c?.dataset.stage||(c?.querySelector('[data-slot=\"cc-guide-uploads\"]')?'reading':''); "
         "const moved=await until(()=>['reading','asking','review'].includes(stageOf(card())),240); "
         "return {moved, stage: stageOf(card()), company: company(), text: (card()?.innerText||'').slice(0,200), run: card()?.dataset.run||''};"},
        {"name": "打开老对话", "wait_ms": 6000, "js": f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({old})),0); return true;"},
        {"name": "老对话", "js": head + "await until(composerReady,200); await sleep(2500); return {company: company(), menu: !!menuRow()};"},
        {"name": "老对话选公司", "shot": True, "file": "5-old", "js": head + reach + f"await sleep(800); const chosen=popped&&await choose({title}); "
         "const menu=await until(()=>company()&&(menuRow()||card()),80); await sleep(1500); "
         "return {sent, popped, opened, chosen, menu, company: company(), card: card()?.dataset.status||'', keys: [...(card()?.querySelectorAll('[data-slot=\"cc-guide-question\"]')||[])].map(x=>x.dataset.key)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    new, added, chosen, sent, card, old, filed = (by.get(k) or {} for k in ("新对话", "加票", "选公司", "发出", "引导卡", "老对话", "老对话选公司"))
    title = params["title"]
    out = [
        {"case": "新对话没选公司（多家不预选）：没有业务菜单，只有「公司」", "seen": new, "ok": new.get("menu") is False and title not in str(new.get("company")) and bool(new.get("company"))},
        {"case": "直接加票：先弹「选择公司」，票还没传、对话还没建", "seen": added,
         "ok": added.get("popped") is True and added.get("recents") is True and added.get("uploaded") == 0 and not added.get("session")},
        {"case": "选好公司：票接着传好、不用重选，业务菜单出来", "seen": chosen,
         "ok": all(chosen.get(k) is True for k in ("chosen", "kept", "ready", "menu")) and "purchase" in (chosen.get("keys") or [])},
        {"case": "发出：开了引导卡，票交进去识别，挂在这家公司", "seen": {"sent": sent, "card": card},
         "ok": bool(sent.get("opened")) and card.get("moved") is True and title in str(card.get("company"))},
        {"case": "早先没挂公司的老对话：没有业务菜单", "seen": old, "ok": old.get("menu") is False and title not in str(old.get("company"))},
        {"case": "老对话里要录单：弹「选择公司」，选好就挂上、接着走，不用重开对话", "seen": filed,
         "ok": all(filed.get(k) is True for k in ("popped", "chosen", "menu")) and title in str(filed.get("company"))},
    ]
    if params.get("typed"):
        out.append({"case": "打字说收款：收款卡开着，选好公司后卡上问客户，不再问公司", "seen": filed,
                    "ok": filed.get("sent") is True and filed.get("card") == "asking" and "customer" in (filed.get("keys") or []) and "company" not in (filed.get("keys") or [])})
    return out


def rows(lab, manifest, params):
    """库里：老对话挂上了这家、带这个月；新对话的引导记在这家公司。"""
    out = lab.python(manifest["site"], f"""
old = frappe.db.get_value("Pearnly Assistant Session", {{"session_id": {params['old']!r}}}, ["project", "period"], as_dict=True)
runs = frappe.get_all("Pearnly Assistant Guide Run", filters={{"user": {params['user']!r}, "business": "purchase", "creation": [">=", {params['start']!r}]}},
                      fields=["name", "company", "session_id", "documents"], order_by="creation desc", limit_page_length=3)
print(json.dumps({{"old": old, "runs": runs, "month": frappe.utils.today()[:7]}}, default=str))
""")
    top = (out.get("runs") or [{}])[0]
    return [{"case": "库里：老对话挂上了这家公司、月份是本月", "seen": out.get("old"),
             "ok": (out.get("old") or {}).get("project") == params["company"] and (out.get("old") or {}).get("period") == out.get("month")},
            {"case": "库里：引导记在这家公司，票已交识别", "seen": top,
             "ok": top.get("company") == params["company"] and bool(json.loads(top.get("documents") or "{}").get("batches"))}]
