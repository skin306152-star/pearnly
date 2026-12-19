"""流程用例：判不出方向的票，CC 引导卡先问方向（源题）；点了方向，同一张卡里当场补出按这个方向才判得出的题，改选方向依赖题重算；
都不提交、不换卡（车 2「开始前一次判全」，12-18）。

造数据同 `cowork_cc_guide_docs_lib`，只是这张票票上没写方向、两边都没有税号（`tools.judged_direction` 判不出）：题卡第一题是方向，
服务端标了源题（``drives``）。之后全在页面上点：
1. 打开对话：题卡只有方向这一题（第 1 项共 1 项），记下这次运行此刻的版本；
2. 点「采购」：卡上按暂答只读重判（``guide_peek``），方向后面多出依赖题（付款方式等），还是这张卡、运行的版本没变（没提交）；
3. 翻回方向改选「销售」：依赖题按销售重算（题目跟着变），版本照旧没变；
4. 再改回「采购」，逐题点推荐 / 第一项、提交 → 复核卡里是这张票（交上去的答按新补出的题收下）。
"""
from __future__ import annotations

import json

import cowork_cc_guide_docs_lib as lib
from cc_lib import JS

TITLE = "Cowork 版 CC 引导：判不出方向的票先问方向，点了方向同一张卡当场补出依赖题、改选重算，不提交不换卡；作答后到复核（车 2）"
BUSINESS = "purchase"
API = "pearnly_core.assistant.api."
HELP = lib.HELP + (
    # 此刻卡上的样子：题数（翻页器「n / m」的 m，没有翻页器就是 1）、此刻这页的题、各选项的编码、运行的版本（服务端，不改东西）
    "const pages=()=>{const t=card()?.querySelector('[data-slot=\"cc-askq-nth-short\"]')?.innerText||''; const m=t.split('/')[1]; return m?Number(m.trim()):1;}; "
    "const title=()=>card()?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText.trim()||''; "
    "const codes=()=>[...(card()?.querySelectorAll('[data-slot=\"cc-askq-option\"] input')||[])].map(i=>i.value); "
    "const opt=code=>[...(card()?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])].find(o=>o.querySelector('input')?.value===code); "
    f"const version=async()=>((await call('{API}guide_view',{{run_name:RUN}}))||{{}}).version; "
    # 翻页器：页码两边的箭头（原件按钮也在翻页器里，按页码定位，不按位置）
    "const nth=()=>card()?.querySelector('.cc-askq-nth'); const prevB=()=>nth()?.previousElementSibling; const nextB=()=>nth()?.nextElementSibling; "
    "const home=async()=>{for(let k=0;k<12&&prevB()&&!prevB().disabled;k++){prevB().click(); await sleep(200);}}; "
    # 依赖题此刻的题目（翻到第 2 页往后读，再翻回第 1 页）
    "const later=async()=>{const out=[]; for(let k=1;k<pages();k++){nextB()?.click(); await sleep(250); out.push({title: title(), codes: codes()});} await home(); return out;}; "
)


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, BUSINESS, undeclared=True)


def steps(params, camera_code=None):
    run = json.dumps(params.get("run") or "")
    head = JS + f"const RUN={run}; " + HELP
    pick = ("const pick=async code=>{await home(); const o=opt(code); if(!o) return false; const before=JSON.stringify([pages(), codes()]); "
            " o.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); o.click(); "
            " await until(()=>JSON.stringify([pages(), codes()])!==before,80); await sleep(300); "
            # 重判在途时卡上的选项是禁用的（不让交）：等它回来
            " await until(()=>!card()?.querySelector('[data-slot=\"cc-askq-option\"] input[disabled]'),80); await sleep(300); await home(); return true;}; ")
    return [
        {"name": "打开对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "方向题", "shot": True, "file": "1-direction", "js": head +
         "await until(()=>card()&&card().querySelector('[data-slot=\"cc-askq-option\"]'),160); await sleep(800); "
         "return {pages: pages(), title: title(), codes: codes(), version: await version()};"},
        {"name": "点采购", "shot": True, "file": "2-purchase", "js": head + pick +
         "const clicked=await pick('purchase'); "
         "return {clicked, pages: pages(), later: await later(), version: await version(), "
         "stage: card()?.dataset.stage||'', review: !!card()?.querySelector('[data-slot=\"cc-guide-review\"]')};"},
        {"name": "改选销售", "shot": True, "file": "3-sales", "js": head + pick +
         "const clicked=await pick('sales'); "
         "return {clicked, pages: pages(), later: await later(), version: await version(), "
         "review: !!card()?.querySelector('[data-slot=\"cc-guide-review\"]')};"},
        {"name": "改回采购并作答", "shot": True, "file": "4-review", "js": head + pick +
         f"const PREFER={json.dumps(lib.PREFER[BUSINESS])}; const back=await pick('purchase'); const asked=[]; "
         "for(let k=0;k<12;k++){const c=card(); const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; if(!opts.length) break; "
         " const hit=(k===0?opt('purchase'):null)||opts.find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts.find(o=>PREFER.includes(o.innerText.trim().split('\\n')[0]))||opts[0]; "
         " asked.push(title()); if(!hit.hasAttribute('data-checked')) hit.click(); await sleep(400); "
         " await until(()=>!c.querySelector('[data-slot=\"cc-askq-option\"] input[disabled]'),80); if(title()!==asked[asked.length-1]) continue; "
            " const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); if(!next||next.disabled) return {back, asked, stuck: title()}; "
         " const before=c.innerText; next.click(); await until(()=>!card()||card().innerText!==before,80); await sleep(500);} "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
         "const r=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); "
         "return {back, asked, review: !!r, docs: [...(r?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, buy, sell, done = (by.get(k) or {} for k in ("方向题", "点采购", "改选销售", "改回采购并作答"))
    buy_titles = [x.get("title") for x in buy.get("later") or []]
    sell_titles = [x.get("title") for x in sell.get("later") or []]
    return [
        {"case": "判不出方向的票：题卡只有方向这一题（采购 / 记费用 / 销售）", "seen": {"started": params.get("started"), **first},
         "ok": first.get("pages") == 1 and sorted(first.get("codes") or []) == ["expense", "purchase", "sales"]},
        {"case": "点「采购」：同一张卡里方向后面当场补出依赖题，没提交（运行版本没变）、没换成复核", "seen": buy,
         "ok": bool(buy.get("clicked")) and (buy.get("pages") or 0) > 1 and buy.get("version") == first.get("version")
         and not buy.get("review")},
        {"case": "改选「销售」：依赖题按销售重算（和采购时不一样），仍没提交", "seen": {"purchase": buy_titles, "sales": sell},
         "ok": bool(sell.get("clicked")) and (sell.get("pages") or 0) > 1 and sell_titles != buy_titles
         and sell.get("version") == first.get("version") and not sell.get("review")},
        {"case": "改回「采购」逐题作答、提交：复核卡里是这张票", "seen": done,
         "ok": bool(done.get("back")) and not done.get("stuck") and bool(done.get("review")) and done.get("docs") == [params["doc"]]},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
records = frappe.db.count("Cowork Push Record", {{"history": {params['doc']!r}}})
print(json.dumps({{"records": records}}, default=str))
""")
    return [{"case": "只看重判与作答都没往账本写（没有推送记录）", "seen": out, "ok": out.get("records") == 0}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
