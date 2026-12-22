"""流程用例：ERP CC 表单引导卡（收款）答到一半离开，回来填过的还在（12-22）。

原来选了客户、填了金额还没点「提交」，切到别的对话或刷新就全没了。造数据、取卡同 `erp_cc_guide_collection`（不连 Express、不调模型）：
1. 点「收款」→ 客户题搜出客户、点中，不提交 → 离开、刷新：选中的还在，显示的是客户名（不只剩编码）；
2. 提交 → 发票题：勾第一张、本次收改成 600，不提交 → 离开、刷新：还勾着、还是 600；
3. 提交 → 走到收款方式；库里没有收款单（一直没写入）。
"""
from __future__ import annotations

import json

import erp_cc_guide_collection as base
from card_answers_kept_lib import AWAY, KEPT, RELOAD, came_back
from cc_approval_lib import JS

TITLE = "ERP CC 收款引导卡：选了客户、填了本次收还没提交，切走对话、刷新，回来都还在（电脑 / 手机）"


def prepare(lab, manifest):
    return base.prepare(lab, manifest)


def steps(params, camera_code=None):
    code, first, tag = json.dumps(params["customer"]), json.dumps(params["invoices"][0]), json.dumps(params["tag"])
    lib = (base.HELP + AWAY + f"const TAG={tag}; const RUN=card()?.dataset.run||window.name; if(RUN) window.name=RUN; " + KEPT +
           "const box=k=>card()?.querySelector(`[data-slot=\"cc-guide-question\"][data-key=\"${k}\"]`); "
           "const submit=()=>[...card().querySelectorAll('button')].find(b=>b.innerText.split('\\n')[0].trim()==='提交'); "
           "const customer=()=>({picked: [...(box('customer')?.querySelectorAll('[data-slot=\"cc-guide-option\"]')||[])].filter(l=>l.querySelector('input')?.checked).map(l=>l.innerText.trim()), "
           " ready: !!submit()&&!submit().disabled, kept: kept()}); "
           f"const bill=()=>{{const row=[...(box('invoices')?.querySelectorAll('[data-slot=\"item\"]')||[])].find(r=>r.innerText.includes({first})); "
           " return {ticked: row?.querySelector('[role=\"checkbox\"]')?.getAttribute('aria-checked')||'', amount: row?.querySelector('input.cc-guide-amount')?.value||'', "
           "  ready: !!submit()&&!submit().disabled, kept: kept()};}; ")
    wait = lambda key: f"await until(()=>box('{key}'),160); await sleep(1500); "  # noqa: E731
    go = "const before=card().innerText; submit().click(); await until(()=>card()&&card().innerText!==before&&!keys().includes(WAS),80); await sleep(800); "
    raw = [step for step in base._steps(params) if step["name"] in ("选公司", "开对话", "点收款")]
    raw += [
        {"name": "选客户", "js": JS + lib + wait("customer") +
         f"setVal(box('customer').querySelector('input'), {code}); const row=()=>[...box('customer').querySelectorAll('[data-slot=\"cc-guide-option\"]')].find(l=>l.innerText.includes({code})); "
         "await until(row,60); (row()?.querySelector('input')||row())?.click(); await sleep(700); return customer();"},
        {"name": "客户·切走再回来", "shot": True, "file": "1-customer", "js": JS + lib + "const went=await away(TAG); " + wait("customer") + "return {away: went, ...customer()};"},
        {"name": "客户·刷新", "wait_ms": 6000, "js": RELOAD},
        {"name": "客户·刷新后", "js": JS + lib + wait("customer") + "return customer();"},
        {"name": "填发票", "js": JS + lib + "const WAS='customer'; " + go + wait("invoices") +
         f"const row=[...box('invoices').querySelectorAll('[data-slot=\"item\"]')].find(r=>r.innerText.includes({first})); const tick=row.querySelector('[role=\"checkbox\"]'); "
         "if(tick.getAttribute('aria-checked')!=='true') tick.click(); await sleep(300); setVal(row.querySelector('input.cc-guide-amount'),'600'); await sleep(700); return bill();"},
        {"name": "发票·切走再回来", "shot": True, "file": "2-invoice", "js": JS + lib + "const went=await away(TAG); " + wait("invoices") + "return {away: went, ...bill()};"},
        {"name": "发票·刷新", "wait_ms": 6000, "js": RELOAD},
        {"name": "发票·刷新后", "shot": True, "file": "3-invoice-reloaded", "js": JS + lib + wait("invoices") + "return bill();"},
        {"name": "提交发票", "js": JS + lib + "const WAS='invoices'; " + go + "return {keys: keys(), status: card()?.dataset.status||'', kept: kept()};"},
    ]
    raw += [step for step in base._steps(params) if step["name"] == "删除会话"]
    return [{**step, "js": JS + "{" + step["js"][len(JS):] + "}"} if step["js"].startswith(JS) else step for step in raw]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    chosen, gone, reloaded = (by.get(k) or {} for k in ("选客户", "客户·切走再回来", "客户·刷新后"))
    bill, bill_gone, bill_reloaded, sent = (by.get(k) or {} for k in ("填发票", "发票·切走再回来", "发票·刷新后", "提交发票"))
    customer = lambda seen: bool(chosen.get("picked")) and seen.get("picked") == chosen["picked"] and seen.get("ready") is True  # noqa: E731
    filled = lambda seen: seen.get("ticked") == "true" and seen.get("amount") == "600" and seen.get("ready") is True  # noqa: E731
    return [
        {"case": "搜出客户点中、不提交：显示客户名，本机存了一份", "seen": chosen,
         "ok": customer(chosen) and len(chosen["picked"]) == 1 and chosen["picked"][0] != params["customer"] and chosen.get("kept") == 1},
        {"case": "切到新对话再点回来：选中的客户还在、名字照样显示", "seen": gone, "ok": came_back(gone.get("away")) and customer(gone)},
        {"case": "刷新页面：同样还在", "seen": reloaded, "ok": customer(reloaded)},
        {"case": "发票题勾第一张、本次收 600，不提交", "seen": bill, "ok": filled(bill) and bill.get("kept") == 1},
        {"case": "切走再回来：还勾着、还是 600", "seen": bill_gone, "ok": came_back(bill_gone.get("away")) and filled(bill_gone)},
        {"case": "刷新页面：同样还在", "seen": bill_reloaded, "ok": filled(bill_reloaded)},
        {"case": "提交后到下一题，上一题的不留", "seen": sent, "ok": "methods" in (sent.get("keys") or []) and sent.get("kept") == 0},
        {"case": "删掉这段会话", "seen": by.get("删除会话"), "ok": bool((by.get("删除会话") or {}).get("ids"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
print(json.dumps({{"rows": frappe.db.count("ERP Collection", {{"customer": {params['customer']!r}, "source": "cc"}})}}))
""")
    return [{"case": "一直没点写入：库里没有收款单", "seen": out, "ok": out.get("rows") == 0}]


def cleanup(lab, manifest, params):
    base.cleanup(lab, manifest, params)
