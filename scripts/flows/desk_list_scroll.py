"""流程用例：手机上产品列表照电脑那样显示全部列、内容区左右滑动、页面菜单「Select Columns」选列与冻结（11-30 polymer 反馈；
用户 11-30：不要长按；岳父：客户自己选显示哪些列。共用层 `pearnly_core/public/desk/list.js`）。

同一个模块给四个代表页（ERP 库存 / 物料、Cowork 录入、DMS 名册），只跑手机宽度：
- 表头每一列都显示（原生手机上给名称以外的列加 `hidden-xs`，产品列表不藏），行（有数据时）同样每格都显示；
- 结果区能横滑（内容比可见宽）、页面本身不横滑；
- 默认冻结名称列（含勾选框）：结果区滑到最右，名称那格仍贴在结果区左边；
- 页面菜单「选择列」→ 原生对话框（名称列的「显示」勾着且不可取消）：取消第 2 列显示、勾第 3 列冻结 → 保存 → 列表即时少了第 2 列、
  第 3 列冻结并在滑到最右时停在名称右边；
- 换个页面再回来：选的列与冻结还记得（「本人 × 页面 × 手机 / 电脑」存 User Settings）；
- 再开对话框全部勾回显示、只冻结名称 → 回到默认。
收尾把冻结设置删掉（下一格从默认开始）。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import IDLE  # noqa: E402

TITLE = "手机列表：显示全部列、内容区横滑、选择列（显示 / 冻结）并记住"

PAGES = {"pearnly-inventory": "ERP Product", "pearnly-products": "ERP Product"}

# 页面上的读法：表头列、结果区宽度、冻结的格子相对结果区的位置；页面菜单「选择列」的原生对话框（MultiCheck 勾选框）
LIB = IDLE + r"""
const box=()=>document.querySelector('.frappe-list .result-container');
const head=()=>document.querySelector('.frappe-list .result .list-row-head');
const cols=()=>[...(head()?.querySelectorAll('.list-row-col[data-fieldname]')||[])];
const rows=()=>[...document.querySelectorAll('.frappe-list .result .list-row-container')].filter(e=>!e.querySelector('.list-row-head'));
const wait_head=async()=>{for(let k=0;k<120&&!cols().length;k++) await new Promise(r=>setTimeout(r,250)); await idle(); await new Promise(r=>setTimeout(r,600));};
const state=()=>{const b=box(), bl=b?b.getBoundingClientRect().left:0;
  return {fields: cols().map(c=>c.dataset.fieldname), shown: cols().map(c=>!!c.offsetParent&&c.getBoundingClientRect().width>0),
    row_hidden: rows().slice(0,3).map(r=>[...r.querySelectorAll('.list-row-col[data-fieldname]')].filter(c=>!c.offsetParent).length),
    frozen: cols().filter(c=>c.classList.contains('pearnly-frozen')).map(c=>c.dataset.fieldname),
    offsets: Object.fromEntries(cols().filter(c=>c.classList.contains('pearnly-frozen')).map(c=>[c.dataset.fieldname, Math.round(c.getBoundingClientRect().left-bl)])),
    scroll: b?{width:b.scrollWidth, client:b.clientWidth, left:Math.round(b.scrollLeft)}:null,
    page_overflow: document.scrollingElement.scrollWidth-window.innerWidth,
    sort: (head()?.innerText||'').match(/[↑↓]/g)||[]};};
const menu_item=()=>[...document.querySelectorAll('.page-head .dropdown-menu .dropdown-item, .page-head .menu-item')].find(e=>(e.innerText||'').trim()==='选择列');
const open_dialog=async()=>{const m=menu_item(); if(!m) return null; m.click();
  for(let k=0;k<40&&!document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await new Promise(r=>setTimeout(r,250));
  await new Promise(r=>setTimeout(r,500)); return document.querySelector('.modal.show');};
const check=(d,group,name)=>d.querySelector(`[data-fieldname="${group}"] :checkbox[data-unit="${name}"]`);
const tick=(d,group,name,on)=>{const el=check(d,group,name); if(el&&!el.disabled&&el.checked!==on){el.checked=on; $(el).trigger('change');} return !!el;};
const save=async(d)=>{d.querySelector('.modal-footer .btn-primary').click(); for(let k=0;k<40&&document.querySelector('.modal.show');k++) await new Promise(r=>setTimeout(r,250));
  await new Promise(r=>setTimeout(r,800)); await idle(); await wait_head();};
const to_end=async()=>{const b=box(); if(b){b.scrollLeft=b.scrollWidth; b.dispatchEvent(new Event('scroll'));} await new Promise(r=>setTimeout(r,400));};
const to_start=async()=>{const b=box(); if(b){b.scrollLeft=0;} await new Promise(r=>setTimeout(r,300));};
"""


def prepare(lab, manifest, route):
    """各页的包装模块（`erp_list_scroll_inventory.py` 等）给出页面路由。库存 / 物料页：备一件物料入两个仓，结果里一定有行
    （判行里每格也显示）；别的页有没有行都只按表头判。"""
    params = {"route": route, "tag": "ls" + uuid.uuid4().hex[:6]}
    if route in PAGES:
        import erp_inventory_by_product as seed

        params.update(seed.prepare(lab, manifest))
    return params


def steps(params, camera_code=None):
    return [
        {"name": "打开", "shot": True, "file": "1-open", "js": LIB + "await wait_head(); return state();"},
        {"name": "滑到最右", "shot": True, "file": "2-scrolled", "js": LIB + "await wait_head(); await to_end(); const s=state(); await to_start(); return s;"},
        # 选择列：取消第 2 列显示、勾第 3 列冻结 → 保存 → 列表即时按此画
        {"name": "选择列", "shot": True, "file": "3-chosen", "js": LIB + "await wait_head(); const f=cols().map(c=>c.dataset.fieldname); if(f.length<3) return {error:'too few columns', f};"
         "const d=await open_dialog(); if(!d) return {error:'no menu item'};"
         "const name_locked=!!check(d,'shown',f[0])?.disabled&&!!check(d,'shown',f[0])?.checked;"
         "tick(d,'shown',f[1],false); tick(d,'frozen',f[2],true); await save(d); await to_end(); const s=state(); await to_start();"
         "return {...s, before:f, hidden_target:f[1], frozen_target:f[2], name_locked};"},
        # 换个页面再回来：选的还在
        {"name": "回来还记得", "js": LIB + "await wait_head(); const here=frappe.get_route_str();"
         "frappe.set_route('pearnly-home'); for(let k=0;k<80&&frappe.get_route()[0]!=='pearnly-home';k++) await new Promise(r=>setTimeout(r,250));"
         "await new Promise(r=>setTimeout(r,800)); frappe.set_route(here); for(let k=0;k<80&&frappe.get_route_str()!==here;k++) await new Promise(r=>setTimeout(r,250));"
         "await new Promise(r=>setTimeout(r,1200)); await wait_head(); return state();"},
        # 恢复默认：全部显示、只冻结名称
        {"name": "恢复默认", "js": LIB + "await wait_head(); const d=await open_dialog(); if(!d) return {error:'no menu item'};"
         "const all=[...d.querySelectorAll('[data-fieldname=\"shown\"] :checkbox')].map(e=>e.dataset.unit);"
         "for(const n of all) tick(d,'shown',n,true); for(const n of all.slice(1)) tick(d,'frozen',n,false); tick(d,'frozen',all[0],true);"
         "await save(d); return {...state(), all};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, scrolled, chosen, back, reset = (by.get(k) or {} for k in ("打开", "滑到最右", "选择列", "回来还记得", "恢复默认"))
    fields = opened.get("fields") or []
    first = fields[0] if fields else None
    hid, froze = chosen.get("hidden_target"), chosen.get("frozen_target")
    scroll = scrolled.get("scroll") or {}
    offsets = chosen.get("offsets") or {}
    return [
        {"case": "表头每一列都显示（手机上不藏列），有数据的行每格也都显示", "seen": {k: opened.get(k) for k in ("fields", "shown", "row_hidden")},
         "ok": len(fields) >= 2 and all(opened.get("shown") or [False]) and not any(opened.get("row_hidden") or [])},
        {"case": "结果区能左右滑（内容比可见宽），页面本身不横滑", "seen": {"scroll": scroll, "page_overflow": scrolled.get("page_overflow")},
         "ok": scroll.get("width", 0) > scroll.get("client", 0) and scroll.get("left", 0) > 0 and (scrolled.get("page_overflow") or 0) <= 1},
        {"case": "默认冻结名称列：滑到最右，名称那格仍贴着结果区左边", "seen": {"frozen": scrolled.get("frozen"), "offsets": scrolled.get("offsets")},
         "ok": scrolled.get("frozen") == [first] and abs((scrolled.get("offsets") or {}).get(first, 99)) <= 2},
        {"case": "页面菜单「选择列」：名称列显示固定；取消一列显示、勾一列冻结 → 列表即时少了那列、那列冻结并停在名称右边", "seen": chosen,
         "ok": bool(chosen.get("name_locked")) and bool(hid) and hid not in (chosen.get("fields") or [])
         and set(chosen.get("frozen") or []) == {first, froze} and offsets.get(froze, -1) > offsets.get(first, 0)},
        {"case": "换个页面再回来，选的列与冻结还记得", "seen": {"fields": back.get("fields"), "frozen": back.get("frozen")},
         "ok": bool(hid) and hid not in (back.get("fields") or []) and set(back.get("frozen") or []) == {first, froze}},
        {"case": "再开对话框全部显示、只冻结名称：回到默认", "seen": {"fields": reset.get("fields"), "frozen": reset.get("frozen")},
         "ok": reset.get("fields") == fields and reset.get("frozen") == [first]},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []


def cleanup(lab, manifest, params):
    # 删掉本格记下的冻结设置（所有用户这一页的手机份），下一格从默认开始
    route = params.get("route") or ""
    if route:
        lab.python(manifest["site"], f"""
for row in frappe.db.sql("select user, doctype, data from __UserSettings where data like %s", ({'%pearnly-columns:' + route + ':%'!r},), as_dict=True):
    data = json.loads(row.data or "{{}}")
    for key in [k for k in data if k.startswith({('pearnly-columns:' + route + ':')!r})]:
        data.pop(key)
    frappe.db.sql("update __UserSettings set data=%s where user=%s and doctype=%s", (json.dumps(data), row.user, row.doctype))
frappe.db.commit()
frappe.cache.delete_value("_user_settings")
print(json.dumps({{"ok": True}}))
""")
