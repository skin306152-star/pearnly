"""流程用例：Cowork 版 CC 采购引导卡，物料题答「记费用」才出费用科目题（12-22）。

原来：品名在账套里没有的一行，引导卡同时出「选物料」和「这一行费用还没有对应的科目」，都必答；物料选「新建」（成了库存品）科目题还在。
造数据同 `cowork_cc_guide_docs_lib`，账套报的记账指纹是永续库存（按行问物料）、一件库存品名字对不上；票上一行、数量写 3.00、付款写明。
1. 打开对话：题卡只有物料这一题（科目题没轮到），题下数量写「3 ×」；
2. 点「记费用」：后面多出科目题；改点「新建」：科目题又没了；运行的版本都没变（没提交）；
3. 点「记费用」、选科目、提交 → 复核卡里是这张票。
verify：这一行的物料记成「记费用」、科目记成选的那个；没有推送记录。
"""
from __future__ import annotations

import json

import cowork_cc_guide_direction_peek as peek_flow
import cowork_cc_guide_docs_lib as lib
from cc_lib import JS

TITLE = "Cowork 版 CC 采购引导卡：物料题答「记费用」才出费用科目题，选「新建」不出；数量写 3 不写 3.00；作答后到复核（12-22）"
BUSINESS = "purchase"
ITEMS = [{"name": "Flow unmatched goods", "qty": "3.00", "price": "33.33", "subtotal": "100"}]
FACTS = {"reported_accounts": [{"code": code, "name": code} for code in ("A", "V", "P", "S", "O", "R", "5300")],
         "reported_customers": [], "reported_suppliers": [], "reported_products": [{"code": "STK01", "name": "Flow stock item", "kind": "stock"}],
         "catalog_fingerprint": {"stock_master_count": 200, "stcrd_lines": 1000, "stcrd_lines_moving_stock": 900}}
HELP = peek_flow.HELP + (
    "const click=async code=>{await home(); const o=opt(code); if(!o) return false; o.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true})); "
    " o.click(); await sleep(700); await home(); return true;}; "
    "const now=async()=>({pages: pages(), title: title(), codes: codes(), later: await later(), version: await version()}); "
)


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, BUSINESS, items=ITEMS, facts=FACTS)


def steps(params, camera_code=None):
    head = JS + f"const RUN={json.dumps(params.get('run') or '')}; " + HELP
    return [
        {"name": "打开对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "只有物料题", "shot": True, "file": "1-item", "js": head +
         "await until(()=>card()&&card().querySelector('[data-slot=\"cc-askq-option\"]'),160); await sleep(800); "
         "return {...(await now()), text: card()?.innerText||''};"},
        {"name": "点记费用", "shot": True, "file": "2-expense", "js": head + "const clicked=await click('__expense__'); return {clicked, ...(await now())};"},
        {"name": "改点新建", "shot": True, "file": "3-new", "js": head + "const clicked=await click('__new__'); return {clicked, ...(await now())};"},
        {"name": "作答提交", "shot": True, "file": "4-review", "js": head +
         "const back=await click('__expense__'); const next=()=>card()?.querySelector('[data-slot=\"cc-askq-next\"]'); "
         "nextB()?.click(); await sleep(400); const account=title(); "
         "const five=opt('5300')||opt('S'); five?.click(); await sleep(500); const ready=!!next()&&!next().disabled; next()?.click(); "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
         "const r=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); "
         "return {back, account, picked: five?.querySelector('input')?.value||'', ready, review: !!r, "
         "docs: [...(r?.querySelectorAll('[data-slot=\"cc-guide-doc\"]')||[])].map(d=>d.dataset.doc)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, expense, new, done = (by.get(k) or {} for k in ("只有物料题", "点记费用", "改点新建", "作答提交"))
    return [
        {"case": "题卡只有物料这一题，选项里有「新建」「记费用」；题下数量写 3 ×，不写 3.00", "seen": {"started": params.get("started"), **first},
         "ok": first.get("pages") == 1 and {"__new__", "__expense__"} <= set(first.get("codes") or []) and "3 ×" in first.get("text", "")
         and "3.00 ×" not in first.get("text", "")},
        {"case": "点「记费用」：后面多出一题（费用科目），没提交", "seen": expense,
         "ok": bool(expense.get("clicked")) and expense.get("pages") == 2 and "科目" in ((expense.get("later") or [{}])[0].get("title") or "")
         and expense.get("version") == first.get("version")},
        {"case": "改点「新建」：科目题没了，没提交", "seen": new,
         "ok": bool(new.get("clicked")) and new.get("pages") == 1 and new.get("version") == first.get("version")},
        {"case": "再点「记费用」、选科目、提交：复核卡里是这张票", "seen": done,
         "ok": bool(done.get("back")) and bool(done.get("picked")) and bool(done.get("ready")) and bool(done.get("review"))
         and done.get("docs") == [params["doc"]]},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Express Choice", filters={{"connection": {params['connection']!r}, "kind": ["in", ["item", "account"]]}},
                      fields=["kind", "subject", "value"], limit_page_length=20)
print(json.dumps({{"rows": rows, "records": frappe.db.count("Cowork Push Record", {{"history": {params['doc']!r}}})}}, default=str))
""")
    kinds = {row["kind"]: row["value"] for row in got.get("rows") or []}
    return [{"case": "这一行记成「记费用」、科目也记下了；没有推送记录", "seen": got,
             "ok": kinds.get("item") == "__expense__" and bool(kinds.get("account")) and got.get("records") == 0}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
