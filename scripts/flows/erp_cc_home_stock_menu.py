"""流程用例：ERP 版 CC 新建页（还没发第一句）首页选了公司，输入框上方的业务菜单（含「更多 / …」里的）就按这家公司的账本出
（12-02 真机：手机首页选了接 Express 的公司，「…」里仍没有入库 / 出库 / 调拨 / 物料调整——菜单只在对话建好后才按公司取）。

真页面、全靠点；新开户那套数据（公司按正式方式接上 Express）。不发消息、不建对话、不调模型。电脑与手机宽度各一遍：
- 没选公司：菜单没有库存四项与库存单（只出不挑账本的业务，11-19 口径）；
- 下巴选这家接 Express 的公司（直写）：菜单（含「更多」）里有出库 / 调拨 / 物料调整 / 入库与库存单，不用发第一句；
- 换到代录：菜单里没有库存四项（代录只做采购 / 销售）；
- 下巴按钮显示公司名（不是只写「公司」）。
MR.ERP 公司、没接账本的公司不出四项由单测守（`test_cc_guide_registry`、`express/test_guide_ledger`）。
"""
from __future__ import annotations

import json

from cc_lib import JS
from erp_lib import company

TITLE = "ERP 版 CC 新建页首页选公司后业务菜单即按公司出：选 Express 公司（直写）有库存四项与库存单；没选公司、代录没有（电脑 / 手机）"
READY = "document.readyState === 'complete' && !!document.querySelector('[data-slot=\"cc-chin-company\"]')"
STOCK = ["stock_in", "stock_out", "stock_transfer", "stock_adjust", "stock_entries"]

# 菜单此刻的全部业务键：一排直接摆出的 + 「更多」下拉里的（Radix 下拉按下就开，读完按 Escape 收起）
KEYS = ("const keysNow=async()=>{const row=menuRow(); if(!row) return []; "
        "const out=[...row.querySelectorAll(':scope > button[data-business]')].map(b=>b.dataset.business); "
        "const more=row.querySelector(':scope > button[data-slot=\"cc-business-more\"]'); "
        "if(more){more.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerType:'mouse'})); "
        "const menu=()=>q('[data-slot=\"cc-business-more-menu\"]'); await until(menu,40); "
        "out.push(...[...(menu()?.querySelectorAll('[data-business]')||[])].map(b=>b.dataset.business)); "
        "document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); await until(()=>!menu(),20);} "
        "return out;};")


def prepare(lab, manifest):
    co = company(manifest)
    out = lab.python(manifest["site"], f"""
frappe.db.set_value("User", "admin@erp.regression", "language", "zh")
row = frappe.db.get_value("ERP Company", {co!r}, ["company_name", "express_enabled", "mrerp_enabled"], as_dict=True)
frappe.db.commit()
print(json.dumps({{"title": row.company_name, "express": bool(row.express_enabled), "mrerp": bool(row.mrerp_enabled)}}))
""")
    return {**out, "company": co, "cases": []}


def steps(params, camera_code=None):
    return [
        {"name": "新建页菜单", "js": JS + KEYS + f"const TITLE={json.dumps(params['title'])}; const STOCK={json.dumps(STOCK)}; "
         "await toMode('chat'); await until(menuRow,80); await sleep(500); const before=await keysNow(); "
         "const picked=await pickCompany(TITLE); "
         # 选好公司后菜单按这家公司重取：等到库存项出现（最多 20 秒），再读一遍
         "let after=[]; for(let k=0;k<40;k++){after=await keysNow(); if(STOCK.every(s=>after.includes(s))) break; await sleep(500);} "
         "const chin=(q('[data-slot=\"cc-chin-company\"]')?.innerText||'').trim(); "
         "await toMode('operator'); await sleep(1500); const operator=await keysNow(); await toMode('chat'); "
         "return {before, picked, after, chin, operator};"},
    ]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "新建页菜单"), {})
    before, after, operator = (seen.get(k) or [] for k in ("before", "after", "operator"))
    return [
        {"case": "the dataset company is on Express (not MR.ERP)", "seen": params,
         "ok": bool(params.get("express")) and not params.get("mrerp")},
        {"case": "no company chosen: the menu has none of the four stock items or stock entries", "seen": before,
         "ok": bool(before) and not any(key in before for key in STOCK)},
        {"case": "an Express company chosen on the home page (direct write, nothing sent yet): the menu (with More) has "
                 "stock in / out / transfer / adjust and stock entries", "seen": seen,
         "ok": bool(seen.get("picked")) and all(key in after for key in STOCK)},
        {"case": "the company button shows the company name", "seen": seen.get("chin"),
         "ok": params["title"] in (seen.get("chin") or "")},
        {"case": "hands-on entry: the menu has none of the four stock items", "seen": operator,
         "ok": not any(key in operator for key in STOCK)},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []  # 不建对话、不落库：只看页面
