"""流程用例：页头右上角的「…」任何时候都在最右（用户 12-22；三个产品共用，共用层 `pearnly_core/public/desk/product.css`）。

- 逐页打开本产品菜单里的全部页面（清单取自产品 `hooks.py` 的 `pearnly_navigation`）；ERP 另开单据详情、新建单据；
  每一步之后由驱动量「…」是不是最右（`scripts/smoke/head-menu.mjs`，判据在 `run.py`，全部流程都量）。
- 几类页头（首页、列表、自定义页；原生表单；ERP 另有原生报表；DMS 首页要计费服务，实验站点没有，不在它上面摆）上用框架自己的 `frappe.ui.Page` 接口摆出各种按钮组合：没有 / 一个 / 多个按钮、
  分组按钮、主按钮、次要按钮、「操作」、图标、状态标签，以及「…」已经在了之后才出现的按钮；每种组合量一次，并点开「…」看菜单不出屏。
  电脑 1280 / 1000 / 800，手机 390 / 412 / 360。按钮只加在页面上、不点，不写数据。
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

TITLE = "页头「…」任何时候都在最右：全部页面 × 各种按钮组合 × 电脑与手机宽度"

ROOT = Path(__file__).resolve().parents[2]
APPS = {"erp": "pearnly_erp_portal", "cowork": "pearnly_cowork", "dms": "pearnly_dms"}
HEADS = {"erp": ["pearnly-home", "pearnly-inventory", "pearnly-company", "query-report/ERP Stock Count Variance", "Form/User"],
         "cowork": ["pearnly-home", "pearnly-intake", "pearnly-stocktake", "Form/User"],
         "dms": ["pearnly-roster", "pearnly-records", "pearnly-connect", "Form/User"]}
DESKTOP, MOBILE = [1280, 1000, 800], [390, 412, 360]

LIB = r"""
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await sleep(250);q=($.active===0)?q+1:0;}};
const here=()=>[...document.querySelectorAll('.page-container[data-page-route]')].find(e=>e.offsetParent);
const settle=async()=>{await sleep(400); await idle(); await sleep(400);};
// 盘点差异报表的 onload 有意把旧书签换到盘点工作台（用户到不了报表页）：这里要量的是原生报表页头，先开一次让脚本加载，摘掉跳转再开。
// 图表也关掉：本用例接着就改窗口宽度，图表库（frappe-charts）动画没放完时重画会报 removeChild，与页头无关
const go=async (route,count)=>{const [kind,name]=route.split('/');
  if(kind==='query-report'){const open=()=>frappe.set_route(kind,name,{count});
    if(!frappe.query_reports[name]){open(); await settle();} Object.assign(frappe.query_reports[name],{onload:()=>{},get_chart_data:()=>null}); open();}
  else frappe.set_route(route==='Form/User'?`Form/User/${frappe.session.user}`:route);
  await settle();};
const menu=()=>here()?.querySelector('.page-head .standard-actions > .menu-btn-group');
"""

# 各种组合都带一项菜单（「…」一定在）；`late` = 「…」画好之后才出现的按钮
STATES = r"""
// 个人信息（原生表单）平时不显示「…」（product.css `pearnly-account-profile`）：量表单页头时先把这个类摘下
$('.pearnly-account-profile').removeClass('pearnly-account-profile');
const P=here().page||frappe.container.page.page, noop=()=>{}, name='pmr';
const STATES={
  none:()=>{},
  one:()=>P.add_inner_button(name+' 1',noop),
  several:()=>{for(const n of [1,2,3]) P.add_inner_button(name+' '+n,noop);},
  group:()=>{for(const n of [1,2]) P.add_inner_button(name+' '+n,noop,name+' group');},
  primary:()=>P.set_primary_action(name+' save',noop),
  secondary:()=>P.set_secondary_action(name+' edit',noop),
  actions:()=>{P.add_actions_menu_item(name+' act',noop); P.show_actions_menu();},
  status:()=>P.set_indicator(name+' status','orange'),
  all:()=>{for(const n of ['icon','several','group','secondary','actions','primary','status']) STATES[n]();},
  icon:()=>P.add_action_icon('bell',noop,'',name),
};
const clear=()=>{P.clear_inner_toolbar();P.clear_primary_action();P.clear_secondary_action();P.clear_actions_menu();P.hide_actions_menu();P.clear_icons();
  P.clear_indicator();P.clear_menu();};
"""


def product_of(manifest) -> str:
    return manifest.get("product") or "erp"


def pages(product) -> list[str]:
    source = (ROOT / f"apps/{APPS[product]}/{APPS[product]}/hooks.py").read_text(encoding="utf-8")
    assigned = next(node for node in ast.parse(source).body if isinstance(node, ast.Assign)
                    and any(getattr(target, "id", "") == "pearnly_navigation" for target in node.targets))
    entry = ast.literal_eval(assigned.value)[0]
    return [page[1] for page in entry["pages"] if page[1] in entry["available"]]


def prepare(lab, manifest):
    product = product_of(manifest)
    routes, count = pages(product), ""
    if product == "erp":
        import erp_lib

        erp_lib.ensure_documents(lab, manifest)
        found = lab.python(manifest["site"], """
out = []
for root, doctype in (("pearnly-purchase", "Purchase Document"), ("pearnly-sales", "ERP Sales Document"), ("pearnly-stock-count", "ERP Stock Count")):
    out += [f"{root}/{name}" for name in frappe.get_all(doctype, pluck="name", order_by="creation desc", limit_page_length=1)]
print(json.dumps(out))
""")
        count = next(name.split("/", 1)[1] for name in found if name.startswith("pearnly-stock-count/"))
        routes += [*found, "pearnly-purchase/new", "pearnly-sales/new"]
    return {"product": product, "routes": routes, "count": count, "cases": []}


def steps(params, camera_code=None):
    count = json.dumps(params["count"])
    out = [{"name": f"页面 {route}", "shot": True, "file": "page-" + route.replace("/", "_").replace(" ", "_"),
            "js": LIB + f"await go({json.dumps(route)}, {count}); return {{open:Boolean(here())&&!here().querySelector('.message-page-image, .message-page-icon'), menu:Boolean(menu()?.offsetWidth), route:frappe.get_route()}};"}
           for route in params["routes"]]
    for route in HEADS[params["product"]]:
        for desktop, mobile in zip(DESKTOP, MOBILE):
            tag = route.replace("/", "_").replace(" ", "_")
            out.append({"name": f"组合 {route} {desktop}/{mobile}", "desktop_width": desktop, "width": mobile, "shot": True,
                        "file": f"mix-{tag}-{desktop}-{mobile}", "js": LIB + f"await go({json.dumps(route)}, {count});" + STATES + r"""
const owned=P.pearnly_owned; P.pearnly_owned=true; const seen={};
for(const state of Object.keys(STATES)) for(const late of [false,true]){
  clear(); const add=()=>P.add_menu_item(name+' menu',noop);
  if(late) add(); STATES[state](); if(!late) add();
  await sleep(60);
  const button=menu().querySelector('button'); button.click(); await sleep(60);
  const list=menu().querySelector('.dropdown-menu').getBoundingClientRect(); button.click();
  seen[state+(late?' late':'')]={menu:menu().offsetWidth>0, wrong:window.__headMenu(),
    list_inside:list.width>0&&list.left>=-1&&list.right<=document.documentElement.clientWidth+1};
}
clear(); P.add_menu_item(name+' menu',noop); STATES.all();
P.pearnly_owned=owned; return {width:innerWidth, route:frappe.get_route().join('/'), seen};"""})
    return out


def judge(params, results, camera_code=None):
    out = []
    for row in results:
        value = row.get("value") or {}
        if str(row.get("step", "")).startswith("页面 "):
            out.append({"case": row["step"], "seen": value, "ok": bool(value.get("open")) and "/".join(value.get("route") or []) == row["step"].split(" ", 1)[1]})
        elif str(row.get("step", "")).startswith("组合 "):
            seen = value.get("seen") or {}
            bad = {k: v for k, v in seen.items() if not v["menu"] or v["wrong"] or not v["list_inside"]}
            there = str(value.get("route") or "").startswith(row["step"].split(" ", 1)[1].rsplit(" ", 1)[0])
            out.append({"case": row["step"], "seen": {"width": value.get("width"), "route": value.get("route"), "states": len(seen), "bad": bad},
                        "ok": there and len(seen) == 20 and not bad})
    want = len(params["routes"]) + len(HEADS[params["product"]]) * len(DESKTOP)
    out.append({"case": "every page and head state was measured", "seen": len(out), "ok": len(out) == want})
    return out


def verify(lab, manifest, params, camera_code=None):
    return []
