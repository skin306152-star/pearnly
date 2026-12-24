"""流程用例：公司有几个启用的仓时，ERP 版 CC 五张卡（入库、出库、调拨、物料调整、新建盘点）的仓库题不标「推荐」、不预选（用户 12-04
「都不推荐默认仓」、D-85）。真页面、全靠点；开卡前先给本人记上「上次选的仓」（五种单据都记第二个仓）——以前就是它被标成推荐并选中。

每种各开一段对话：点业务菜单 → 走到仓库题 → 读这一题：没有徽章、没有选中的、「下一步」按不动；点第二个仓后「下一步」才能按。
不点到确定，不建单。cleanup 删对话、还原本人原来记的仓。
"""
from __future__ import annotations

import json

import cowork_cc_guide_form_lib as form
import erp_cc_guide_form_lib as lib
from cc_lib import JS

TITLE = "ERP 版 CC 仓库题多仓不推荐、不预选：入库 / 出库 / 调拨 / 物料调整 / 新建盘点五张卡，记过上次的仓也一样（12-04、D-85）"
BUSINESSES = {"stock_in": "入库", "stock_out": "出库", "stock_transfer": "调拨", "stock_adjust": "物料调整", "stocktake": "新建盘点"}
KINDS = ("stock_in", "stock_out", "transfer", "stock_adjust", "count")


def prepare(lab, manifest):
    out = lib.prepare(lab, manifest, tag_prefix="gw", extra=f"""
from pearnly_erp_portal.inventory import warehouses
from pearnly_erp_portal.masters import company as companies
# 以前版本记在本人默认值里的「上次用的仓」（网页那半 12-24 起不再记、不再用）：照旧留一份，卡片不许认它
LAST_KEY = "pearnly_last_warehouse"
before = frappe.defaults.get_user_default(LAST_KEY)
with companies.acting(company):
    stores = warehouses.names_of(include_inactive=False)
    frappe.defaults.set_user_default(LAST_KEY, json.dumps({{kind + ":" + company: stores[1] for kind in {KINDS!r}}}))
sids = [sid]
for _index in range({len(BUSINESSES) - 1}):
    more = sessions.create(project=company, period=frappe.utils.today()[:7], mode="chat")["id"]
    sids.append(more)
extra = {{"stores": stores, "before": before, "sids": sids}}
""")
    return {**out, "cases": []}


# 走到仓库题：盘点先答「新建」，前面可不答的跳过；走不到就停（judge 判不过）
WALK = (
    "const at=()=>card()?.querySelector('[data-slot=\"cc-guide-question\"]'); const passed=[];"
    "for(let k=0;k<6&&at()&&at().dataset.key!=='warehouse';k++){ const c=card(), qn=at(); passed.push(qn.dataset.key);"
    " if(qn.dataset.key==='action'){ qn.querySelector('[data-slot=\"cc-guide-option\"][data-code=\"new\"]')?.click(); await sleep(250);"
    "  const before=c.innerText; c.querySelector('[data-slot=\"cc-askq-next\"]')?.click(); await turned(card,before); }"
    " else { const skip=c.querySelector('[data-slot=\"cc-askq-skip\"]'); if(!skip||skip.disabled) break; const before=c.innerText; skip.click(); await turned(card,before); }"
    " await sleep(700); }"
)
READ = (
    "const read=()=>{ const qn=at(), os=[...(qn?.querySelectorAll('[data-slot=\"cc-guide-option\"]')||[])], next=card()?.querySelector('[data-slot=\"cc-askq-next\"]');"
    " return {key: qn?.dataset.key||'', codes: os.map(o=>o.dataset.code), badges: qn?.querySelectorAll('[data-slot=\"badge\"]').length||0,"
    "  checked: os.filter(o=>o.hasAttribute('data-checked')).map(o=>o.dataset.code), next: !!next&&!next.disabled};};"
)


def steps(params, camera_code=None):
    out = []
    for (business, label), sid in zip(BUSINESSES.items(), params["sids"]):
        out += [{**form.open_conversation({"session": sid}), "name": "打开对话 " + label},
                {**form.open_business(business), "name": "点菜单 " + label},
                {"name": label, "shot": True, "file": f"1-{business}", "js": JS + form.HELP + WALK + READ + "return {passed, ...read()};"},
                {"name": label + " 点第二个仓", "js": JS + form.HELP + WALK + READ +
                 f"at()?.querySelector('[data-slot=\"cc-guide-option\"][data-code='+JSON.stringify({json.dumps(params['stores'][1])})+']')?.click();"
                 "await sleep(400); return read();"}]
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    stores, out = params["stores"], []
    for business, label in BUSINESSES.items():
        opened, seen, picked = by.get("点菜单 " + label) or {}, by.get(label) or {}, by.get(label + " 点第二个仓") or {}
        out += [
            {"case": f"{label}：出仓库题，几个仓照公司的顺序列，没有「推荐」、没有选中的、「下一步」按不动", "seen": {"opened": opened, **seen},
             "ok": opened.get("business") == business and seen.get("key") == "warehouse" and len(stores) > 1
             and seen.get("codes") == stores[:len(seen.get("codes") or [])] and len(seen.get("codes") or []) > 1
             and seen.get("badges") == 0 and seen.get("checked") == [] and seen.get("next") is False},
            {"case": f"{label}：点了第二个仓才选中它、「下一步」可按", "seen": picked,
             "ok": picked.get("checked") == [stores[1]] and picked.get("next") is True},
        ]
    return out


def verify(lab, manifest, params, camera_code=None):
    return []  # 不点到确定、不落库：只看页面


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params, extra="""
if params.get("before"):
    frappe.defaults.set_user_default("pearnly_last_warehouse", params["before"])
else:
    frappe.defaults.clear_user_default("pearnly_last_warehouse")
for sid in (params.get("sids") or [])[1:]:
    if frappe.db.exists("Pearnly Assistant Session", {"session_id": sid}):
        sessions.delete(sid)
""")
