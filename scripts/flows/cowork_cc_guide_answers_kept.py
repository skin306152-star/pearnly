"""流程用例：Cowork CC 单据引导卡答到一半离开，回来答过的还在、停在离开时那一题；带依赖的题（点了方向才补出来的）也在（12-22）。

原来答了没提交的只在页面内存里：切到别的对话、刷新页面，整张卡从头答。现在存在本机，按这次引导的这一版接回；提交了就删。
造数据同 `cowork_cc_guide_direction_peek`（票上没写方向，点「采购」才补出后面的题）。全在页面上点，不连 Express、不调模型：
1. 点「采购」→ 补出后面的题 → 翻到第 2 题点一项、把「已定」里的付款方式改成现购，不提交；
2. 侧栏点「新建」再点回来（电脑宽度）；3. 刷新页面：两次回来都停在第 2 题、选的还在，翻回第 1 题方向仍是采购，版本没变（没提交过）；
4. 接着答完、提交 → 复核卡；本机存的那份删掉了。
"""
from __future__ import annotations

import json

import cowork_cc_guide_docs_lib as lib
import cowork_cc_guide_direction_peek as peek
from card_answers_kept_lib import AWAY, KEPT, RELOAD, came_back
from cc_lib import JS

TITLE = "Cowork CC 单据引导卡：答到一半切走对话、刷新，回来答过的还在、停在离开时那一题，补出来的题也在；提交后本机不留（电脑 / 手机）"
BUSINESS = "purchase"


def prepare(lab, manifest):
    made = lib.prepare(lab, manifest, BUSINESS, undeclared=True)
    # 这家的付款方式记过一次（赊购）：点「采购」后它进「已定」，在卡上把它改掉
    lab.python(manifest["site"], f"""
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_cowork.push import choices as choice_store
doc = frappe.get_doc("Cowork OCR History", {made['doc']!r})
choice_store.record(doc.push_connection, doc.push_account_set, "payment", choice_rules.supplier_subject("purchase", "", "Flow party " + {made['number']!r}),
                    "credit", "Flow party")
frappe.db.commit()
print("{{}}")
""")
    return made


def steps(params, camera_code=None):
    head = JS + f"const RUN={json.dumps(params.get('run') or '')}; const TAG={json.dumps(params['tag'])}; " + peek.HELP + KEPT + AWAY
    ready = "await until(()=>card()&&card().querySelector('[data-slot=\"cc-askq-option\"]'),160); await sleep(1500); "
    idle = "await until(()=>!card()?.querySelector('[data-slot=\"cc-askq-option\"] input[disabled]'),80); await sleep(300); "
    picked = "const picked=()=>[...(card()?.querySelectorAll('[data-slot=\"cc-askq-option\"] input')||[])].filter(i=>i.checked).map(i=>i.value); "
    now = ("const now=async()=>{const here={title: title(), picked: picked(), pages: pages(), nth: nth()?.innerText.trim()||'', version: await version(), kept: kept()}; "
           "await home(); const first={title: title(), picked: picked()}; nextB()?.click(); await sleep(400); return {...here, first};}; ")
    # 「已定 n 项」里第一个能改的下拉（没有就是 null）：展开看它此刻的值
    settled = ("const settled=async want=>{const t=[...(card()?.querySelectorAll('button')||[])].find(b=>/^已定 \\d+/.test(b.innerText.trim())); if(!t) return null; "
               "const sel=()=>card()?.querySelector('select'); if(!sel()){t.click(); await sleep(400);} const s=sel(); if(!s) return null; "
               "if(want){const other=[...s.options].map(o=>o.value).find(v=>v&&v!==s.value); if(!other) return null; "
               "Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(s,other); s.dispatchEvent(new Event('change',{bubbles:true})); await sleep(400);} return sel().value;}; ")
    press = "const press1=o=>{o.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); o.click();}; "
    return [
        {"name": "打开对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "答一半", "shot": True, "file": "1-half", "js": head + picked + settled + now + press + ready +
         "press1(opt('purchase')); await until(()=>pages()>1,80); " + idle + "await home(); nextB()?.click(); await sleep(500); "
         "const opts=[...card().querySelectorAll('[data-slot=\"cc-askq-option\"]')]; const hit=opts[opts.length-1]; const code=hit.querySelector('input').value; hit.click(); "
         "await sleep(600); " + idle +
         # 点一项会自动翻到下一题：翻回第 2 题，离开时就停在这题
         "await home(); nextB()?.click(); await sleep(600); const fixed=await settled(true); return {code, fixed, ...await now()};"},
        {"name": "切走再回来", "shot": True, "file": "2-back", "js": head + picked + settled + now + "const went=await away(TAG); " + ready + idle + "const fixed=await settled(); return {away: went, fixed, ...await now()};"},
        {"name": "刷新", "wait_ms": 6000, "js": RELOAD},
        {"name": "刷新后", "shot": True, "file": "3-reloaded", "js": head + picked + settled + now + ready + "await until(()=>pages()>1,80); " + idle + "const fixed=await settled(); return {fixed, ...await now()};"},
        {"name": "答完提交", "shot": True, "file": "4-review", "js": head + "const asked=[]; await home(); "
         "for(let k=0;k<12;k++){const c=card(); const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; if(!opts.length) break; "
         " asked.push(title()); if(!opts.some(o=>o.querySelector('input')?.checked)){ "
         "  const hit=opts.find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts.find(o=>" + json.dumps(lib.PREFER[BUSINESS]) + ".includes(o.innerText.trim().split('\\n')[0]))||opts[0]; hit.click(); await sleep(400);} "
         " await until(()=>!c.querySelector('[data-slot=\"cc-askq-option\"] input[disabled]'),80); if(title()!==asked[asked.length-1]) continue; "
         " const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); if(!next||next.disabled) return {asked, stuck: title()}; "
         " const before=c.innerText; next.click(); await until(()=>!card()||card().innerText!==before,80); await sleep(500);} "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
         "return {asked, review: !!card()?.querySelector('[data-slot=\"cc-guide-review\"]'), kept: kept()};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    half, back, again, done = (by.get(k) or {} for k in ("答一半", "切走再回来", "刷新后", "答完提交"))

    def same(seen):
        return (bool(half.get("code")) and seen.get("picked") == [half["code"]] and seen.get("title") == half.get("title") and seen.get("pages") == half.get("pages")
                and (seen.get("first") or {}).get("picked") == ["purchase"] and seen.get("version") == half.get("version")
                and seen.get("fixed") == half.get("fixed"))

    return [
        {"case": "点「采购」补出后面的题，第 2 题点一项、「已定」里的付款方式改成现购、不提交：本机存了一份", "seen": {"started": params.get("started"), **half},
         "ok": (half.get("pages") or 0) > 1 and half.get("fixed") == "cash" and same(half) and half.get("kept") == 1},
        {"case": "切到新对话再点回来：停在第 2 题、选的与改过的已定项还在，第 1 题仍是采购，没提交过", "seen": back, "ok": came_back(back.get("away")) and same(back)},
        {"case": "刷新页面：同样还在", "seen": again, "ok": same(again)},
        {"case": "接着答完提交：到复核卡，本机那份删掉了", "seen": done, "ok": bool(done.get("review")) and not done.get("stuck") and done.get("kept") == 0},
    ]


def verify(lab, manifest, params, camera_code=None):
    return peek.verify(lab, manifest, params, camera_code)


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
