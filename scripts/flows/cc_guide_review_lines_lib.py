"""CC 引导复核卡（documents 源，共用 `frontend/assistant/src/components/tool-uis/guide-review.tsx`）上就地填格、加一行、删一行的
页面片段（P3 手工新建 / 修改 / Cowork 改识别结果，评估 2026-11-30-cc-erp-parity-docs）。只认页面上的 data-slot，与产品无关：

- 格：``[data-slot="cc-guide-cell"][data-field="<格>"]``（明细格 ``lines.<行>.<列>``），填值后回车交（同人手：失焦 / 回车提交）；
- 加一行：``cc-guide-line-add``；删一行：那一行（``[data-line="<行>"]``）里的 ``cc-guide-line-remove``。

每一下等服务端回来（格不再 disabled、行数变了）再做下一下。
"""
from __future__ import annotations

import json

from cc_lib import JS

CARD = "qa('[data-slot=\"cc-guide-run\"]').pop()"
HELP = (
    "const card=()=>" + CARD + "; "
    "const setVal=(el,v)=>{const d=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value'); d.set.call(el,v); "
    "el.dispatchEvent(new Event('input',{bubbles:true}));}; "
    "const cell=f=>card()?.querySelector('[data-slot=\"cc-guide-cell\"][data-field=\"'+f+'\"]'); "
    "const lines=()=>card()?.querySelectorAll('[data-slot=\"cc-guide-doc\"] [data-line]').length||0; "
    "const idle=()=>{const c=card(); return c&&![...c.querySelectorAll('[data-slot=\"cc-guide-cell\"]')].some(x=>x.disabled);}; "
    "const fill=async(f,v)=>{await until(()=>cell(f)&&idle(),120); const e=cell(f); if(!e||e.tagName!=='INPUT') return {f, ok:false, why:'no input'}; "
    " if(e.value===v) return {f, ok:true, same:true}; e.focus(); setVal(e,v); await sleep(150); "
    " e.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true})); await sleep(400); "
    " await until(()=>idle()&&cell(f)?.value===v,120); return {f, ok: cell(f)?.value===v};}; "
    "const addLine=async()=>{await until(()=>idle(),120); const n=lines(); const b=card()?.querySelector('[data-slot=\"cc-guide-line-add\"]'); "
    " if(!b) return {added:false, why:'no button'}; b.click(); await until(()=>lines()===n+1&&idle(),120); await sleep(300); return {added: lines()===n+1, lines: lines()};}; "
    "const removeLine=async(i)=>{await until(()=>idle(),120); const n=lines(); "
    " const b=card()?.querySelector('[data-slot=\"cc-guide-doc\"] [data-line=\"'+i+'\"] [data-slot=\"cc-guide-line-remove\"]'); "
    " if(!b) return {removed:false, why:'no button'}; b.click(); await until(()=>lines()===n-1&&idle(),120); await sleep(300); return {removed: lines()===n-1, lines: lines()};}; "
    "const readReview=()=>{const r=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); const b=card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'); "
    " return {review: !!r, source: r?.dataset.source||'', docs: [...(r?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>({doc: d.dataset.doc, blocking: !!d.dataset.blocking})), "
    " lines: lines(), units: [...(r?.querySelectorAll('[data-slot=\"cc-guide-cell\"][data-field$=\".unit\"]')||[])].map(x=>({text: x.value??x.innerText.trim(), editable: x.tagName==='INPUT'})), canAdd: !!card()?.querySelector('[data-slot=\"cc-guide-line-add\"]'), "
    " canRemove: !!card()?.querySelector('[data-slot=\"cc-guide-line-remove\"]'), text: r?.innerText||'', confirm: b?b.innerText.trim():'', enabled: !!b&&!b.disabled};}; "
)


def edit_review(name: str, actions: list, shot: str = ""):
    """在复核卡上依次做 ``actions``：``["fill", 格, 值]``、``["add"]``、``["remove", 行]``；回每一下的结果与做完后的复核卡。"""
    step = {"name": name, "js": JS + HELP + f"const ACTS={json.dumps(actions, ensure_ascii=False)}; " +
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"][data-source=\"documents\"]'),200); await sleep(500); "
            "const did=[]; for(const a of ACTS){ if(a[0]==='fill') did.push(await fill(a[1],a[2])); "
            " else if(a[0]==='add') did.push(await addLine()); else if(a[0]==='remove') did.push(await removeLine(a[1])); } "
            "return {did, ok: did.every(x=>x.ok!==false&&x.added!==false&&x.removed!==false), ...readReview()};"}
    return {**step, "shot": True, "file": shot} if shot else step


def read_review(name: str = "复核"):
    return {"name": name, "js": JS + HELP +
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"][data-source=\"documents\"]'),200); await sleep(500); "
            "return readReview();"}


def press_confirm(name: str, wait_for: str = "card", shot: str = ""):
    """点复核卡上的主按钮。``wait_for``：``card`` 等卡离开这一页（填票面那一下确定后出判定卡或复核）；``result`` 等结果卡。"""
    until = ("await until(()=>card()?.querySelector('[data-slot=\"cc-guide-result\"]'),240); await sleep(800); "
             if wait_for == "result" else
             "await until(()=>card()&&card().innerText!==before&&idle(),200); await sleep(800); ")
    step = {"name": name, "js": JS + HELP +
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'),160); const b=card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'); "
            "const label=b?b.innerText.trim():'', enabled=!!b&&!b.disabled, before=card()?.innerText||''; b?.click(); " + until +
            "const res=card()?.querySelector('[data-slot=\"cc-guide-result\"]'); "
            "return {label, enabled, clicked: !!b, status: card()?.dataset.status||'', business: card()?.dataset.business||'', "
            "asking: !!card()?.querySelector('[data-slot=\"cc-askq-option\"]'), review: !!card()?.querySelector('[data-slot=\"cc-guide-review\"]'), "
            "fill: card()?.querySelector('[data-slot=\"cc-guide-confirm\"]')?.innerText.trim()||'', "
            "result: res?.dataset.result||'', text: res?.innerText||'', "
            "rows: [...(res?.querySelectorAll('[data-doc]')||[])].map(x=>({doc: x.dataset.doc, status: x.dataset.status||''})), place: placed(card())};"}
    return {**step, "shot": True, "file": shot} if shot else step


def try_refused(name: str, field: str, value: str):
    """在一格里填一个写不进账本的值、回车：服务端拒收，卡上说原因，格子回到原来的值（12-04 真机 E9：数量填 abc 被收下、后面全出错）。"""
    return {"name": name, "js": JS + HELP +
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"][data-source=\"documents\"]')&&idle(),200); await sleep(300); "
            f"const e=cell({json.dumps(field)}); if(!e||e.tagName!=='INPUT') return {{error:'no input'}}; const before=e.value; "
            f"e.focus(); setVal(e,{json.dumps(value)}); await sleep(150); e.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true}})); "
            "const fail=()=>card()?.querySelector('[data-slot=\"cc-ask-failure\"]')?.innerText.trim()||''; await until(fail,80); await until(()=>idle(),80); await sleep(300); const said=fail(); "
            f"return {{before, after: cell({json.dumps(field)})?.value, said: said||'', errors: (card()?.innerText||'').includes('处理出错')}};"}


def edit_then_press(name: str, field: str, append: str, shot: str = "", wait_for: str = "result"):
    """改一格后不失焦、不回车，当场点主按钮（同手机触屏点「写入」：点按钮不一定让输入框失焦；12-04 真机 C2「最后一改没进写入」）。
    页面应先把这一格交掉、再用改完的那一版确认；回点之前格里的值、结果卡与卡片位置。``wait_for``：``result`` 等结果卡（这一改不带新题）；
    ``asked`` 等判定卡（这一改让服务端要先问一题，例如费用行改了品名＝没记过的「对方 × 品名」按行问科目，12-14 同行判定口径），
    回判定卡上的字（``asked``，问的就是改完的那一行时说明这一格先交上了）。"""
    until = ("await until(()=>card()?.querySelector('[data-slot=\"cc-askq-option\"],[data-slot=\"cc-askq-other-option\"],[data-slot=\"cc-guide-result\"]'),240); await sleep(800); "
             if wait_for == "asked" else
             "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-result\"]'),240); await sleep(1200); ")
    step = {"name": name, "js": JS + HELP +
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"][data-source=\"documents\"]')&&idle(),200); await sleep(500); "
            f"const e=cell({json.dumps(field)}); if(!e||e.tagName!=='INPUT') return {{error:'no input'}}; "
            f"e.focus(); setVal(e, e.value+{json.dumps(append)}); const typed=e.value; "
            "const b=card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'); const label=b?b.innerText.trim():''; b?.click(); " + until +
            "const res=card()?.querySelector('[data-slot=\"cc-guide-result\"]'); const askq=card()?.querySelector('[data-slot=\"cc-askq-option\"],[data-slot=\"cc-askq-other-option\"]'); "
            "return {typed, label, clicked: !!b, status: card()?.dataset.status||'', result: res?.dataset.result||'', text: res?.innerText||'', "
            "asked: askq ? (card()?.innerText||'') : '', place: placed(card())};"}
    return {**step, "shot": True, "file": shot} if shot else step


def answer_questions(name: str = "判定卡"):
    """判定卡（第 1 期那张卡）一页一题：有推荐点推荐，没有点第一项，点「下一步 / 提交」，直到卡不再是问题卡（没有题直接回）。"""
    return {"name": name, "js": JS + HELP +
            "await sleep(600); const asked=[]; for(let k=0;k<14;k++){ "
            # 每一题先等选项从服务端取回（物料题的选项是搜索出来的），或者已经到了复核卡
            "await until(()=>card()?.querySelector('[data-slot=\"cc-askq-option\"],[data-slot=\"cc-askq-other-option\"],[data-slot=\"cc-guide-review\"]'),160); "
            "const c=card(); const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; "
            "const other=c?.querySelector('[data-slot=\"cc-askq-other-option\"]'); "
            " if(!opts.length&&!other) break; const title=c.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||''; "
            # 大列表（物料）只有「其他」搜索框：点开、输入空白出候选，点第一条（不带搜索词时第一条是「新建」，同 erp_cc_operator_intake）
            " if(!opts.length){ other.click(); await sleep(200); const box=c.querySelector('[data-slot=\"cc-askq-other\"] input'); "
            "  if(box){ box.focus(); setVal(box,' '); } await until(()=>qa('[data-slot=\"cc-askq-choice\"]').length>0,80); "
            "  const first=qa('[data-slot=\"cc-askq-choice\"]')[0]; asked.push({title, picked: first?.innerText.trim()||'', search: true}); first?.click(); await sleep(300); } "
            " else { const hit=opts.find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts[0]; asked.push({title, picked: hit.innerText.trim().split('\\n')[0]}); "
            " if(!hit.hasAttribute('data-checked')) hit.click(); await sleep(250); } "
            " await until(()=>!c.querySelector('[data-slot=\"cc-askq-option\"] input[disabled]'),80); if((c.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||'')!==(title)) continue; "
            " const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); if(!next||next.disabled) return {asked, stuck: title}; "
            " const before=c.innerText; next.click(); await turned(card,before); await sleep(500);} "
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); "
            "return {asked, review: !!card()?.querySelector('[data-slot=\"cc-guide-review\"]'), "
            "confirm: card()?.querySelector('[data-slot=\"cc-guide-confirm\"]')?.innerText.trim()||''};"}
