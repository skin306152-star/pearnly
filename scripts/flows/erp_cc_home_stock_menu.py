"""流程用例：ERP 版 CC 新建页的业务菜单按首页的公司出（12-02 真机：选了 Express 公司「…」里仍没有库存四项；同日定的一套菜单规则）。

真页面、全靠点；新开户那套数据（admin 只能用一家公司，公司按正式方式接上 Express）。不发消息、不建对话、不调模型。电脑与手机宽度各一遍：
- 只有一家公司：新建页自动选上它（下巴显示公司名），菜单（含「更多」）里就有出库 / 调拨 / 物料调整 / 入库与库存单，不用发第一句；
- 在选择公司窗口点「最近」清掉公司：业务菜单一项都不出（只留公司按钮）；
- 再选回这家：四项与库存单又出来；
- 换到代录：菜单里没有库存四项（代录只做采购 / 销售）。
MR.ERP 公司、没接账本的公司、没勾功能的账号不出四项由单测守（`test_cc_guide_registry`、`express/test_guide_ledger`）。
"""
from __future__ import annotations

import json

from cc_lib import JS
from erp_lib import company

TITLE = "ERP 版 CC 新建页业务菜单按首页的公司出：只有一家自动选上、有库存四项与库存单；点「最近」没公司无菜单；代录没有四项（电脑 / 手机）"
READY = "document.readyState === 'complete' && !!document.querySelector('[data-slot=\"cc-chin-company\"]')"
STOCK = ["stock_in", "stock_out", "stock_transfer", "stock_adjust", "stock_entries"]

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
        {"name": "新建页菜单", "js": JS + f"const TITLE={json.dumps(params['title'])}; const STOCK={json.dumps(STOCK)}; "
         "await toMode('chat'); "
         "const chinText=()=>(q('[data-slot=\"cc-chin-company\"]')?.innerText||'').trim(); "
         # 只有一家公司：自动选上（等下巴出现公司名），菜单按这家出
         "const auto=await until(()=>chinText().includes(TITLE),80); "
         "let first=[]; for(let k=0;k<40;k++){first=await menuKeys(); if(STOCK.every(s=>first.includes(s))) break; await sleep(500);} "
         "const chin=chinText(); "
         # 选择公司窗口点「最近」：没公司，业务菜单不出
         "q('[data-slot=\"cc-chin-company\"]').click(); const box=()=>q('[data-slot=\"cc-company-picker\"]'); await until(box,40); "
         "const recents=()=>q('[data-slot=\"cc-company-picker-recents\"]'); await until(()=>recents()&&!recents().disabled,40); "
         "recents().click(); await until(()=>!box(),40); await sleep(1500); "
         "const cleared={chin: chinText(), menu: !!menuRow(), keys: await menuKeys()}; "
         # 再选回这家
         "const picked=await pickCompany(TITLE); "
         "let after=[]; for(let k=0;k<40;k++){after=await menuKeys(); if(STOCK.every(s=>after.includes(s))) break; await sleep(500);} "
         "await toMode('operator'); await sleep(1500); const operator=await menuKeys(); await toMode('chat'); "
         "return {auto, chin, first, cleared, picked, after, operator};"},
    ]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "新建页菜单"), {})
    first, after, operator = (seen.get(k) or [] for k in ("first", "after", "operator"))
    cleared = seen.get("cleared") or {}
    return [
        {"case": "the dataset company is on Express (not MR.ERP)", "seen": params,
         "ok": bool(params.get("express")) and not params.get("mrerp")},
        {"case": "the only company is picked on a new chat and the button shows its name", "seen": seen.get("chin"),
         "ok": bool(seen.get("auto")) and params["title"] in (seen.get("chin") or "")},
        {"case": "with that Express company (direct write, nothing sent yet) the menu (with More) has stock in / out / "
                 "transfer / adjust and stock entries", "seen": first, "ok": all(key in first for key in STOCK)},
        {"case": "no company (Recents picked): no business menu at all", "seen": cleared,
         "ok": not cleared.get("keys") and params["title"] not in (cleared.get("chin") or "")},
        {"case": "the company picked again: the four stock items and stock entries are back", "seen": after,
         "ok": bool(seen.get("picked")) and all(key in after for key in STOCK)},
        {"case": "hands-on entry: the menu has none of the four stock items", "seen": operator,
         "ok": not any(key in operator for key in STOCK)},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []  # 不建对话、不落库：只看页面
