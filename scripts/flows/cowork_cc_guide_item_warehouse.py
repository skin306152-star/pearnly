"""流程用例：Cowork 版 CC 引导卡，多仓账套的库存行：点了物料，同一张卡里当场补出这一行的仓库题；改成记费用仓库题就没了；
不提交、不换卡，交了以后不再来第二轮（12-22；原来仓库题要等提交后才补出）。

造数据同 `cowork_cc_guide_docs_lib`（本对话账套 T.8），另给这份账套报两个在用的仓（01 主仓、30 分店）与一件库存品；票上一行明细，品名在
账套里没有（要选物料）。之后全在页面上点：
1. 打开对话：题卡有物料题，没有仓库题；
2. 物料点账套里那件：同一张卡多出仓库题，接在最后、停在下一道没答的题（12-24；原来插在答过的题前面、又退回答过的那题），只列 01 / 30、不预选、不推荐；这次运行的版本没变（没提交）；
3. 物料改点「记费用」：仓库题没了；
4. 改回那件，仓库选 30，其余照推荐或第一项，提交 → 直接到复核卡（没有第二轮题）。
库里：物料与仓库按这一行记住；暂答时什么都没记（第 3 步之后先看一眼）；没有推送记录。不连 Express、不调模型。
"""
from __future__ import annotations

import json
from unittest import mock

import cowork_cc_guide_docs_lib as lib
from cc_lib import JS
from cowork_cc_guide_direction_peek import HELP

TITLE = "Cowork 版 CC 引导：点了物料，同一张卡当场补出仓库题（多仓、不推荐），改记费用就收回，提交后没有第二轮（12-22）"
BUSINESS = "purchase"
ITEM = "Flow warehouse cable"

EXTRA = f"""
pool.put_facts(frappe.get_doc("Cowork ERP Connection", conn["name"]), "flowt8", {{
    "reported_warehouses": [{{"code": "01", "name": "Main", "main": "1", "used": "1"}}, {{"code": "30", "name": "Branch", "used": "1"}}],
    "reported_products": [{{"code": "CB01", "name": "Flow other cable", "kind": "stock"}}],
    "catalog_fingerprint": {{"stcrd_lines": 100, "stcrd_lines_moving_stock": 100, "stock_master_count": 1}}}},  # 永续账套：没声明的行按行问物料
    device="lab", routine=False, now=frappe.utils.now_datetime())
_plain = guided_doc
def guided_doc(business, number, **_more):
    name = _plain(business, number)
    pages = json.loads(frappe.db.get_value("Cowork OCR History", name, "pages"))
    pages[0]["fields"].update(items=[{{"name": {ITEM!r}, "qty": "1", "price": "100", "subtotal": "100"}}])
    frappe.db.set_value("Cowork OCR History", name, "pages", json.dumps(pages))
    frappe.db.commit()
    return name
"""


def prepare(lab, manifest):
    with mock.patch.object(lib, "_seed_code", lambda seed=lib._seed_code: seed() + EXTRA):  # 造单之前补这份账套的资料、换造单函数
        return lib.prepare(lab, manifest, BUSINESS)


PICK = (
    # 翻到有这个选项的那一题
    "const seek=async code=>{await home(); for(let k=0;k<12;k++){if(opt(code)) return true; if(!nextB()||nextB().disabled) return false; nextB().click(); await sleep(250);} return false;}; "
    "const settle=async()=>{await sleep(500); await until(()=>!card()?.querySelector('[data-slot=\"cc-askq-option\"] input[disabled]'),80); await sleep(400);}; "
    "const pick=async code=>{if(!await seek(code)) return false; const o=opt(code); o.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); o.click(); await settle(); return true;}; "
    "const every=async()=>{await home(); const out=[{title: title(), codes: codes()}, ...await later()]; return out;}; "
    "const warehouse=async()=>{if(!await seek('30')) return null; const o=[...card().querySelectorAll('[data-slot=\"cc-askq-option\"]')]; "
    " return {codes: codes(), badges: card().querySelectorAll('[data-slot=\"cc-askq-option\"] [data-slot=\"badge\"]').length, checked: o.filter(x=>x.hasAttribute('data-checked')).length};}; "
)


def steps(params, camera_code=None):
    head = JS + f"const RUN={json.dumps(params.get('run') or '')}; " + HELP + PICK
    return [
        {"name": "打开对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "没点物料", "shot": True, "file": "1-item", "js": head +
         "await until(()=>card()&&card().querySelector('[data-slot=\"cc-askq-option\"]'),160); await sleep(800); "
         "return {every: await every(), version: await version()};"},
        {"name": "点已有物料", "shot": True, "file": "2-warehouse", "js": head +
         "const clicked=await pick('CB01'); const here={title: title(), codes: codes(), nth: nth()?.innerText||''}; "
         "const every_=await every(); const w=await warehouse(); "
         "return {clicked, here, every: every_, warehouse: w, version: await version()};"},
        {"name": "改记费用", "js": head +
         "const clicked=await pick('__expense__'); return {clicked, every: await every(), version: await version()};"},
        {"name": "改回来并提交", "shot": True, "file": "3-review", "js": head +
         "const back=await pick('CB01'); const branch=await pick('30'); await home(); const asked=[]; "
         "for(let k=0;k<14;k++){const c=card(); const opts=[...(c?.querySelectorAll('[data-slot=\"cc-askq-option\"]')||[])]; if(!opts.length) break; "
         " const hit=opts.find(o=>o.hasAttribute('data-checked'))||opts.find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts[0]; asked.push(title()); "
         " if(!hit.hasAttribute('data-checked')) hit.click(); await settle(); if(title()!==asked[asked.length-1]) continue; "
         " const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); if(!next||next.disabled) return {back, branch, asked, stuck: title()}; "
         " const before=c.innerText; next.click(); await until(()=>!card()||card().innerText!==before,80); await sleep(600);} "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
         "const r=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); "
         "return {back, branch, asked, review: !!r, docs: [...(r?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, stock, expense, done = (by.get(k) or {} for k in ("没点物料", "点已有物料", "改记费用", "改回来并提交"))

    def shown(step, code):
        return any(code in (page.get("codes") or []) for page in step.get("every") or [])

    def titles(step):
        return [page.get("title") for page in step.get("every") or []]

    return [
        {"case": "没点物料：卡上有物料题，没有仓库题", "seen": {"started": params.get("started"), **first},
         "ok": shown(first, "CB01") and shown(first, "__expense__") and not shown(first, "30")},
        {"case": "点账套里那件：同一张卡补出仓库题，只列 01 / 30、不推荐不预选，物料题还在，没提交（版本没变）", "seen": stock,
         "ok": bool(stock.get("clicked")) and shown(stock, "CB01") and stock.get("warehouse") == {"codes": ["01", "30"], "badges": 0, "checked": 0}
         and stock.get("version") == first.get("version")},
        {"case": "补出的仓库题接在最后：原来的题不换位置，点完物料停在下一道没答的题，不退回答过的物料题（12-24）",
         "seen": {"before": titles(first), "after": titles(stock), "here": stock.get("here")},
         "ok": len(titles(first)) > 1 and titles(stock)[:len(titles(first))] == titles(first)
         and "30" in ((stock.get("every") or [{}])[-1].get("codes") or [])
         and (stock.get("here") or {}).get("title") == titles(first)[1]},
        {"case": "改点「记费用」：仓库题收回", "seen": expense,
         "ok": bool(expense.get("clicked")) and not shown(expense, "30") and expense.get("version") == first.get("version")},
        {"case": "改回那件、仓库选 30、提交：直接到复核卡，每题只问一次，没有第二轮", "seen": done,
         "ok": bool(done.get("back")) and bool(done.get("branch")) and not done.get("stuck") and bool(done.get("review"))
         and done.get("docs") == [params["doc"]] and len(done.get("asked") or []) == len(set(done.get("asked") or []))},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": ["in", ["item", "location"]]}},
                      fields=["kind", "subject", "value"], limit_page_length=20)
print(json.dumps({{"rows": rows, "records": frappe.db.count("Cowork Push Record", {{"history": {params['doc']!r}}})}}, default=str))
""")
    rows = {row["kind"]: (row["value"], row["subject"]) for row in out.get("rows") or []}
    return [{"case": "物料与仓库按同一行记住：CB01、30；改选过的「记费用」没留下；还没往账本写", "seen": out,
             "ok": len(out.get("rows") or []) == 2 and rows.get("item", ("",))[0] == "CB01" and rows.get("location", ("",))[0] == "30"
             and rows["item"][1] == rows["location"][1] and out.get("records") == 0}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
