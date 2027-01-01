"""流程用例：手机上产品列表照电脑那样显示全部列、内容区左右滑动、页面菜单「Select Columns」选列与冻结（11-30 polymer 反馈；
用户 11-30：不要长按；岳父：客户自己选显示哪些列。共用层 `pearnly_core/public/desk/list.js`）。

同一个模块给四个代表页（ERP 库存 / 物料、Cowork 团队、DMS 名册），只跑手机宽度：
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
  return {mobile: !!frappe.is_mobile(), fields: cols().map(c=>c.dataset.fieldname), shown: cols().map(c=>!!c.offsetParent&&c.getBoundingClientRect().width>0),
    row_hidden: rows().slice(0,3).map(r=>[...r.querySelectorAll('.list-row-col[data-fieldname]')].filter(c=>!c.offsetParent).length),
    frozen: cols().filter(c=>c.classList.contains('pearnly-frozen')).map(c=>c.dataset.fieldname),
    widths: Object.fromEntries(cols().map(c=>[c.dataset.fieldname, Math.round(c.getBoundingClientRect().width)])),
    offsets: Object.fromEntries(cols().filter(c=>c.classList.contains('pearnly-frozen')).map(c=>[c.dataset.fieldname, Math.round(c.getBoundingClientRect().left-bl)])),
    row_offsets: (()=>{const r=rows()[0]; if(!r) return null; return Object.fromEntries([...r.querySelectorAll('.list-row-col.pearnly-frozen[data-fieldname]')].map(c=>[c.dataset.fieldname, Math.round(c.getBoundingClientRect().left-bl)]));})(),
    scroll: b?{width:b.scrollWidth, client:b.clientWidth, left:Math.round(b.scrollLeft)}:null,
    page_overflow: document.scrollingElement.scrollWidth-window.innerWidth,
    sort: (head()?.innerText||'').match(/[↑↓]/g)||[],
    // 11-30 主会话看截图的三处：冻结列合计宽（手机不超过结果区 40%）、表头计数不压列标题、表头与行同宽、结果区底边（横向滚动条）贴着最后一行
    frozen_width: cols().filter(c=>c.classList.contains('pearnly-frozen')).reduce((n,c)=>n+c.getBoundingClientRect().width,0),
    count_overlap: (()=>{const r=head()?.querySelector('.level-right')?.getBoundingClientRect(); if(!r||!r.width) return 0;
      return Math.max(0,...cols().map(c=>{const x=c.getBoundingClientRect(); return c.classList.contains('pearnly-frozen')?0:Math.min(x.right,r.right)-Math.max(x.left,r.left);}));})(),
    head_row_width: (()=>{const r=rows()[0]?.querySelector('.list-row'); return r&&head()?[Math.round(head().getBoundingClientRect().width), Math.round(r.getBoundingClientRect().width)]:null;})(),
    bar_gap: (()=>{const r=rows().at(-1); return r&&b?Math.round(b.getBoundingClientRect().bottom-r.getBoundingClientRect().bottom):null;})()};};
const menu_item=()=>{const here=frappe.container?.page; return [...(here?.querySelectorAll('.page-head .dropdown-menu .dropdown-item, .page-head .menu-item')||[])].find(e=>(e.textContent||'').trim()==='选择列');};
const open_dialog=async()=>{const m=menu_item(); if(!m) return null; m.click();
  for(let k=0;k<40&&!document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await new Promise(r=>setTimeout(r,250));
  await new Promise(r=>setTimeout(r,500)); return document.querySelector('.modal.show');};
const check=(d,group,name)=>d.querySelector(`[data-fieldname="${group}"] input[type=checkbox][data-unit="${name}"]`);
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
        {"name": "滑到最右", "shot": True, "file": "2-scrolled", "js": LIB + "await wait_head(); await to_end(); return state();"},
        # 选择列：取消第 2 列显示、勾第 3 列冻结 → 保存 → 列表即时按此画
        {"name": "选择列", "shot": True, "file": "3-chosen", "js": LIB + "await wait_head(); await to_start(); const f=cols().map(c=>c.dataset.fieldname); if(f.length<3) return {error:'too few columns', f}; window.__default_columns=f;"
         "const d=await open_dialog(); if(!d) return {error:'no menu item'};"
         "const name_locked=!!check(d,'shown',f[0])?.disabled&&!!check(d,'shown',f[0])?.checked;"
         "tick(d,'shown',f[1],false); await new Promise(r=>setTimeout(r,200));"
         # 冻结挑第一个此刻可勾、还没勾的（冻结只能从第一列起连着勾，12-01：电脑上名称没冻时就是名称、手机上是名称后的下一列；
         # 冻结合计到上限后其余置灰：手机 40%、电脑 60%）；置灰的记下来
         "const fz=f.find(n=>{const el=check(d,'frozen',n); return el&&!el.disabled&&!el.checked;});"
         "const greyed=f.slice(2).filter(n=>check(d,'frozen',n)?.disabled);"
         "if(fz) tick(d,'frozen',fz,true); await new Promise(r=>setTimeout(r,200));"
         "const after_grey=f.slice(2).filter(n=>n!==fz&&check(d,'frozen',n)?.disabled);"
         # 存后列表重建要一会儿（GitHub 上的机器比本机慢，旧表头还在时就读会读到旧列表）：等取消的那列真的不在了再读，最多约 10 秒
         "await save(d); for(let k=0;k<40&&cols().some(c=>c.dataset.fieldname===f[1]);k++) await new Promise(r=>setTimeout(r,250));"
         "await idle(); await new Promise(r=>setTimeout(r,400)); await to_end(); const s=state(); await to_start();"
         "return {...s, before:f, hidden_target:f[1], frozen_target:fz||null, greyed, after_grey, name_locked};"},
        # 换个页面再回来：选的还在
        {"name": "回来还记得", "js": LIB + "await wait_head(); const here=frappe.get_route_str();"
         "frappe.set_route('pearnly-home'); for(let k=0;k<80&&frappe.get_route()[0]!=='pearnly-home';k++) await new Promise(r=>setTimeout(r,250));"
         "await new Promise(r=>setTimeout(r,800)); frappe.set_route(here); for(let k=0;k<80&&frappe.get_route_str()!==here;k++) await new Promise(r=>setTimeout(r,250));"
         "await new Promise(r=>setTimeout(r,1200)); await wait_head(); return state();"},
        # 恢复默认：打开时显示的那几列都显示（默认不显示的列照旧不勾，01-01 库存页的两张图）、只冻结名称
        {"name": "恢复默认", "js": LIB + "await wait_head(); const d=await open_dialog(); if(!d) return {error:'no menu item'};"
         "const all=[...d.querySelectorAll('[data-fieldname=\"shown\"] input[type=checkbox]')].map(e=>e.dataset.unit);"
         "const keep=window.__default_columns||all; for(const n of all) tick(d,'shown',n,keep.includes(n)); for(const n of all.slice(1)) tick(d,'frozen',n,false); tick(d,'frozen',all[0],true);"
         "const ticked={shown:[...d.querySelectorAll('[data-fieldname=\"shown\"] input[type=checkbox]')].filter(e=>e.checked).map(e=>e.dataset.unit),"
         " frozen:[...d.querySelectorAll('[data-fieldname=\"frozen\"] input[type=checkbox]')].filter(e=>e.checked).map(e=>e.dataset.unit)};"
         "await save(d); for(let k=0;k<40&&cols().length!==keep.length;k++) await new Promise(r=>setTimeout(r,250)); await idle(); await new Promise(r=>setTimeout(r,400));"
         "return {...state(), all, keep, ticked};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, scrolled, chosen, back, reset = (by.get(k) or {} for k in ("打开", "滑到最右", "选择列", "回来还记得", "恢复默认"))
    fields = opened.get("fields") or []
    first = fields[0] if fields else None
    mobile = bool(opened.get("mobile"))
    default = [first] if mobile else []   # 没记过：手机冻结名称列，电脑不冻结
    hid, froze = chosen.get("hidden_target"), chosen.get("frozen_target")
    scroll = scrolled.get("scroll") or {}
    offsets = chosen.get("offsets") or {}
    widths = chosen.get("widths") or {}
    room = round((scroll.get("client") or 0) * (0.4 if mobile else 0.6))   # table-columns.js `room`
    expect = set(default) | ({froze} if froze else set())
    return [
        {"case": "表头每一列都显示（手机上不藏列），有数据的行每格也都显示", "seen": {k: opened.get(k) for k in ("mobile", "fields", "shown", "row_hidden")},
         "ok": len(fields) >= 2 and all(opened.get("shown") or [False]) and not any(opened.get("row_hidden") or [])},
        # 电脑宽度列放得下时不要求横滑，只要求页面本身不横滑
        {"case": "结果区能左右滑（内容比可见宽），页面本身不横滑", "seen": {"scroll": scroll, "page_overflow": scrolled.get("page_overflow")},
         "ok": (not mobile or (scroll.get("width", 0) > scroll.get("client", 0) and scroll.get("left", 0) > 0)) and (scrolled.get("page_overflow") or 0) <= 1},
        # 冻结列以行左区为界（原生行结构）：行右区按钮很宽的页（DMS 名册）滑到最右时，名称会被带出一小截（已知限制，记在任务记录）；表头与第一行都要贴住
        {"case": "手机上冻结列合计不超过结果区 40%；表头计数不压列标题（滑到最右也不压）；表头与行同宽；结果区底边（横向滚动条）贴着最后一行",
         "seen": {k: [st.get(k) for st in (opened, scrolled)] for k in ("frozen_width", "count_overlap", "head_row_width", "bar_gap")} | {"client": scroll.get("client")},
         "ok": not mobile or (all((st.get("frozen_width") or 0) <= (scroll.get("client") or 0) * 0.4 + 1 for st in (opened, scrolled))
                              and all((st.get("count_overlap") or 0) <= 0 for st in (opened, scrolled))
                              and all(not st.get("head_row_width") or abs(st["head_row_width"][0] - st["head_row_width"][1]) <= 1 for st in (opened, scrolled))
                              and all(st.get("bar_gap") is None or st.get("bar_gap") <= 24 for st in (opened, scrolled)))},
        {"case": "默认冻结：手机冻结名称列且滑到最右仍贴着结果区左边，电脑不冻结", "seen": {k: scrolled.get(k) for k in ("frozen", "offsets", "row_offsets", "widths")},
         "ok": scrolled.get("frozen") == default
         and (not mobile or all(-0.25 * ((scrolled.get("widths") or {}).get(first) or 0) - 2 <= (where or {}).get(first, 99) <= 2
                                for where in [scrolled.get("offsets")] + ([scrolled.get("row_offsets")] if scrolled.get("row_offsets") is not None else [])))},
        # 手机上名称已占三成多屏宽，再冻哪一列都超过 40% 时冻结项应全部置灰
        {"case": "页面菜单「选择列」：名称列显示固定；取消一列显示、勾一列冻结 → 列表即时少了那列、那列冻结", "seen": {**chosen, "room": room},
         "ok": bool(chosen.get("name_locked")) and bool(hid) and hid not in (chosen.get("fields") or [])
         and set(chosen.get("frozen") or []) == expect
         and (not froze or not mobile or offsets.get(froze, -1) > offsets.get(first, 0))
         and (bool(froze) or (mobile and bool(chosen.get("greyed"))
                              # 宽度是取整后的数（对话框按未取整的宽算），正好卡在上限上的那一列允许 2px 误差（GitHub 上 125 + 19 = 144 对 143.6）
                              and all(widths.get(first, 0) + widths.get(n, 0) > room - 2 for n in chosen.get("greyed") if n in widths)))},
        {"case": "换个页面再回来，选的列与冻结还记得", "seen": {"fields": back.get("fields"), "frozen": back.get("frozen")},
         "ok": bool(hid) and hid not in (back.get("fields") or []) and set(back.get("frozen") or []) == expect},
        {"case": "再开对话框恢复打开时的那几列、只冻结名称", "seen": {k: reset.get(k) for k in ("fields", "frozen", "all", "ticked", "error")},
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
