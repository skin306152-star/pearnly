"""流程用例共用（不是流程，不登记）：列表「筛选」里日期选「等于」某一天，只列那一天的（D-60，12-23）。

此前页面把那一天的文字当成「[从, 到]」取第 0、1 个字符，发出去成了 `2` 和 `0`，服务端回「0不是有效日期字符串」，列表变空。
各页都经共用的 `p.filter_values`（`pearnly_core/public/desk/list.js`）取筛选值；这里在真页面上点官方的筛选弹层：选日期字段 → 条件「等于」→ 填那天 →
点别处收起，核对列出来的就是那天的、没有弹任何错；再换「介于」同一天，结果一样；最后清空，三条都回来。
各产品的包装模块（`erp_list_one_day.py`、`cowork_list_one_day.py`）给出页面、DocType、日期字段，并备三条单：两条在那天、一条在后一天。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import IDLE  # noqa: E402

DAY, NEXT = "2026-03-05", "2026-03-06"  # 别的流程不用的日子

HELP = IDLE + r"""
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const until=async(fn,ms=20000)=>{for(let t=0;t<ms;t+=250){const v=fn(); if(v) return v; await sleep(250);} return null;};
const root=route=>[...document.querySelectorAll('.page-container')].find(e=>e.getAttribute('data-page-route')===route);
const button=route=>[...(root(route)?.querySelectorAll('.filter-selector .filter-button:not(.filter-toggle)')||[])].find(e=>e.offsetParent);
const names=route=>[...root(route).querySelectorAll('.result .list-row-container')].filter(e=>e.offsetParent)
  .map(e=>e.querySelector('.list-row-checkbox')?.dataset.name).filter(Boolean);
// 只看报错弹窗：右下角的提示条会碰上框架自己的「已联网」（12-23 手机那格）
const said=()=>[...document.querySelectorAll('.modal.show .modal-body')].map(e=>e.innerText.trim()).filter(Boolean).join(' | ');
const close=()=>{document.body.dispatchEvent(new MouseEvent('mousedown',{bubbles:true}));};
// 弹层里最后一行就是官方当前这个筛选器（`frappe.ui.FilterGroup`）；字段、条件、值都经它自己的控件
const pick=async(route,doctype,field,condition,value)=>{button(route).click(); await until(()=>document.querySelector('.filter-popover .filter-edit-area, .filter-popover .filter-box'));
  await sleep(300); const f=window.fltr.filters.at(-1); f.set_field(doctype,field); const area=f.filter_edit_area.find('.condition');
  const offered=[...area[0].options].filter(o=>o.style.display!=='none').map(o=>o.value);
  area.val(condition).trigger('change'); await sleep(300); await f.field.set_value(value); await sleep(300); close(); await sleep(900); await idle(); return offered;};
const clear=async route=>{const x=[...root(route).querySelectorAll('.filter-selector .filter-x-button')].find(e=>e.offsetParent); if(x) x.click(); await sleep(900); await idle();};
"""


def steps(params, camera_code=None):
    out = []
    for page in params["pages"]:
        route, doctype, field = page["route"], page["doctype"], page["field"]
        at = json.dumps(route)
        chosen = lambda condition, value: f"await pick({at},{json.dumps(doctype)},{json.dumps(field)},{json.dumps(condition)},{json.dumps(value)})"  # noqa: E731
        out.append({"name": route, "shot": True, "js": HELP + f"""
frappe.set_route({at}); await until(()=>frappe.get_route()[0]==={at}&&button({at})); await idle(); await sleep(800); await idle();
await clear({at});
const offered={chosen("=", DAY)}; const equal=names({at}), message=said();
for(const m of document.querySelectorAll('.modal.show')) $(m).modal('hide'); await sleep(400);
await clear({at}); {chosen("Between", [DAY, DAY])}; const between=names({at});
await clear({at}); {chosen("Between", [DAY, NEXT])}; const both=names({at});
await clear({at}); {chosen("=", DAY)}; return {{offered, equal, message, between, both}};"""})
        # 停在「等于」上刷新：列表记得的条件取回来仍是那一天；最后清空，不留给别的格
        out.append({"name": f"{route} 再进来", "js": HELP + f"""
frappe.set_route('pearnly-home'); await until(()=>frappe.get_route()[0]==='pearnly-home'); await sleep(600); await idle();
frappe.set_route({at}); await until(()=>frappe.get_route()[0]==={at}&&button({at})); await sleep(1200); await idle();
const kept=names({at}), message=said(); await clear({at}); return {{kept, message}};"""})
    return out


def judge(params, results, camera_code=None):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    checks = []
    for page in params["pages"]:
        got, again, day, after = seen.get(page["route"], {}), seen.get(f"{page['route']} 再进来", {}), sorted(page["day"]), page["after"]
        checks += [
            {"case": f"{page['route']}: the date equals one day lists exactly that day, nothing is refused", "seen": got,
             "ok": "=" in (got.get("offered") or []) and sorted(got.get("equal") or []) == day and got.get("message") == ""},
            {"case": f"{page['route']}: between that day and that day gives the same, a later end adds the next day", "seen": got,
             "ok": sorted(got.get("between") or []) == day and sorted(got.get("both") or []) == sorted([*day, after])},
            {"case": f"{page['route']}: coming back to the page keeps that one day", "seen": again,
             "ok": sorted(again.get("kept") or []) == day and again.get("message") == ""},
        ]
    return checks


def verify(lab, manifest, params, camera_code=None):
    return []


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
for page in {params["pages"]!r}:
    frappe.db.delete(page["doctype"], {{"name": ["in", [*page["day"], page["after"]]]}})
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
