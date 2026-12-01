"""流程用例：ERP 盘点单详情的明细表在手机上看全（11-30 用户：「这张表手机上肯定显示不全」；共用 `p.table` 的 `pick` + `table-columns.js`）。

准备同 erp.stocktake.report：库存岗开一份盘点、两件新物料各记一笔（3 与 0）；`ended` 这一格再结束盘点。页面（手机宽度）打开这份盘点：
- 明细表列与电脑同名同数（不再只留四列）；表格自己能左右滑、页面不横滑；
- 默认冻结物料名称：表格滑到最右，物料名称那一格仍贴着表格左边；
- 页面菜单「选择列」：取消一列显示、勾一列冻结（第一个还能勾的）→ 表格即时少那列、那列冻结；换页再回来还记得；最后恢复默认。
收尾删掉本格的选列设置。
"""
from __future__ import annotations

import json
import uuid

from desk_list import IDLE

TITLE = "ERP 盘点明细表手机上看全：全部列、左右滑动、选择列（显示 / 冻结）并记住"

LIB = IDLE + r"""
const host=()=>document.querySelector('.layout-main .dt-scrollable')?.closest('.datatable');
const heads=()=>[...(host()?.querySelectorAll('.dt-row-header .dt-cell--header')||[])].filter(c=>c.querySelector('.dt-cell__content'));
const labels=()=>heads().map(c=>(c.innerText||'').trim()).filter(Boolean);
const body=()=>host()?.querySelector('.dt-scrollable');
const first_cell=()=>host()?.querySelector('.dt-scrollable .dt-row .dt-cell--col-0, .dt-scrollable .dt-row .dt-cell');
const wait_table=async()=>{for(let k=0;k<120&&!heads().length;k++) await new Promise(r=>setTimeout(r,250)); await idle(); await new Promise(r=>setTimeout(r,600));};
const state=()=>{const b=body(); const bl=b?b.getBoundingClientRect().left:0; const sticky=heads().filter(c=>c.classList.contains('dt-cell--sticky')).map(c=>(c.innerText||'').trim());
  const name_cell=host()?.querySelector('.dt-scrollable .dt-row .dt-cell--sticky');
  return {labels: labels(), sticky, scroll: b?{width:b.scrollWidth, client:b.clientWidth, left:Math.round(b.scrollLeft)}:null,
    name_offset: name_cell?Math.round(name_cell.getBoundingClientRect().left-bl):null,
    // 11-30 主会话看截图：冻结列合计（手机不超过表格 40%）、表格底边（横向滚动条）贴着最后一行、冻结的列头不伸出表头
    frozen_width: heads().filter(c=>c.classList.contains('dt-cell--sticky')).reduce((n,c)=>n+c.getBoundingClientRect().width,0),
    bar_gap: (()=>{const rs=[...(b?.querySelectorAll('.dt-row')||[])]; const last=rs.sort((x,y)=>x.getBoundingClientRect().bottom-y.getBoundingClientRect().bottom).at(-1);
      return last?Math.round(b.getBoundingClientRect().bottom-Math.min(last.getBoundingClientRect().bottom, b.getBoundingClientRect().bottom)):null;})(),
    head_bottoms: [...new Set(heads().map(c=>Math.round(c.getBoundingClientRect().bottom)))],
    // 11-30 用户：手机上长文字折行、行跟着变高（逐行高度）：行与行不重叠、不留缝，格子里的字不被截（内容高 ≤ 行高）
    row_gaps: (()=>{const rs=[...(b?.querySelectorAll('.dt-row')||[])].map(r=>({top:parseFloat(r.style.top)||0, h:r.getBoundingClientRect().height,
      clipped:[...r.querySelectorAll('.dt-cell__content')].some(c=>c.scrollHeight>c.clientHeight+1)})).sort((x,y)=>x.top-y.top);
      return {bad: rs.slice(1).filter((r,i)=>Math.abs(rs[i].top+rs[i].h-r.top)>2).length, clipped: rs.filter(r=>r.clipped).length, rows: rs.length};})(),
    page_overflow: document.scrollingElement.scrollWidth-window.innerWidth,
    // 12-01 真机（共用列表横滑后冻结列漏字）：冻结格盖满整行、点得到自己、底色不透明（同 `desk_list_frozen.py` 的读法，这里是 DataTable 的 sticky 格）
    cover: (()=>{if(!b) return null; const br=b.getBoundingClientRect(); const bad=[]; let n=0;
      const alpha=c=>{const m=String(c).match(/rgba?\(([^)]+)\)/); if(!m) return c==='transparent'?0:1; const v=m[1].split(',').map(Number); return v.length>3?v[3]:1;};
      for(const row of b.querySelectorAll('.dt-row')){const rr=row.getBoundingClientRect(); if(rr.bottom<br.top||rr.top>br.top+b.clientHeight) continue;
        for(const c of row.querySelectorAll('.dt-cell--sticky')){n++; const r=c.getBoundingClientRect();
          if(r.height<rr.height-1.5) bad.push(['height',Math.round(r.height),Math.round(rr.height)]);
          if(alpha(getComputedStyle(c).backgroundColor)<1) bad.push(['transparent',getComputedStyle(c).backgroundColor]);
          for(const y of [rr.top+1,rr.top+rr.height/2,rr.bottom-2]){if(y<br.top+1||y>br.top+b.clientHeight-6) continue;
            for(const x of [r.left+2,r.right-2]){const el=document.elementFromPoint(x,y); if(el&&!(el===c||c.contains(el))) bad.push(['covered_by',Math.round(x),Math.round(y),String(el.className).slice(0,30)]);}}}}
      return {cells:n, bad:bad.slice(0,8)};})()};};
const to_end=async()=>{const b=body(); if(b){b.scrollLeft=b.scrollWidth; b.dispatchEvent(new Event('scroll'));} await new Promise(r=>setTimeout(r,500));};
const to_start=async()=>{const b=body(); if(b){b.scrollLeft=0; b.dispatchEvent(new Event('scroll'));} await new Promise(r=>setTimeout(r,300));};
const menu_item=()=>{const here=frappe.container?.page; return [...(here?.querySelectorAll('.page-head .dropdown-menu .dropdown-item, .page-head .menu-item')||[])].find(e=>(e.textContent||'').trim()==='选择列');};
const open_dialog=async()=>{const m=menu_item(); if(!m) return null; m.click();
  for(let k=0;k<40&&!document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await new Promise(r=>setTimeout(r,250));
  await new Promise(r=>setTimeout(r,500)); return document.querySelector('.modal.show');};
const check=(d,group,name)=>d.querySelector(`[data-fieldname="${group}"] input[type=checkbox][data-unit="${name}"]`);
const tick=(d,group,name,on)=>{const el=check(d,group,name); if(el&&!el.disabled&&el.checked!==on){el.checked=on; $(el).trigger('change');} return !!el;};
const units=(d,group)=>[...d.querySelectorAll(`[data-fieldname="${group}"] input[type=checkbox]`)].map(e=>e.dataset.unit);
const save=async(d)=>{d.querySelector('.modal-footer .btn-primary').click(); for(let k=0;k<40&&document.querySelector('.modal.show');k++) await new Promise(r=>setTimeout(r,250));
  await new Promise(r=>setTimeout(r,1000)); await idle(); await wait_table();};
"""


def prepare(lab, manifest, ended=False):
    company = manifest.get("company") or manifest["companies"][0]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company", company) == company)
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import count
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
tag = {uuid.uuid4().hex[:6]!r}
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
picks = [service.create_product(product_name=f"สินค้าเลื่อนตาราง {{tag}} {{n}}", code=f"SCR-{{tag}}-{{n}}")["name"] for n in range(1, 25)]
frappe.db.commit()
frappe.set_user("stock@erp.regression")
companies.set_active_company({company!r})
doc = count.create_count(title="scroll " + tag, warehouse={warehouse!r})
frappe.db.commit()
for product, qty in zip(picks, [3, 0] + [1] * 22):  # 24 行：页面滚得动，冻结表头才验得了（12-01）
    item = count.ensure_item(count=doc["name"], product=product)
    count.add_entry(count=doc["name"], item=item["name"], qty=qty, request_id="scroll-" + item["name"])
    frappe.db.commit()
if {bool(ended)!r}:
    count.close_count(doc["name"])
    frappe.db.commit()
print(json.dumps({{"count": doc["name"], "status": frappe.db.get_value("ERP Stock Count", doc["name"], "status")}}))
""")
    return {"count": out["count"], "status": out["status"], "ended": ended, "cases": []}


def steps(params, camera_code=None):
    count = json.dumps(params["count"])
    go = (f"frappe.set_route('pearnly-stock-count', {count}); for(let k=0;k<80&&frappe.get_route()[1]!=={count};k++) await new Promise(r=>setTimeout(r,250));"
          "await wait_table();")
    return [
        {"name": "打开", "shot": True, "file": "1-open", "js": LIB + go + "return state();"},
        {"name": "滑到最右", "shot": True, "file": "2-scrolled", "js": LIB + "await wait_table(); await to_end(); return state();"},
        # 点列头排序（第二列）：逐行高度跟着行走
        {"name": "排序", "js": LIB + "await wait_table(); await to_start(); heads()[1]?.click(); await new Promise(r=>setTimeout(r,800)); await idle(); const s=state();"
         "heads()[1]?.click(); await new Promise(r=>setTimeout(r,300)); heads()[1]?.click(); await new Promise(r=>setTimeout(r,500)); return s;"},
        {"name": "选择列", "shot": True, "file": "3-chosen", "js": LIB + "await wait_table(); await to_start(); const d=await open_dialog(); if(!d) return {error:'no menu item'};"
         "const all=units(d,'shown'); const name_locked=!!check(d,'shown',all[0])?.disabled;"
         "tick(d,'shown',all[1],false); await new Promise(r=>setTimeout(r,200));"
         "const fz=all.slice(2).find(n=>{const el=check(d,'frozen',n); return el&&!el.disabled;}); if(fz) tick(d,'frozen',fz,true);"
         "const labels_before=[...d.querySelectorAll('[data-fieldname=\"shown\"] .label-area')].map(e=>e.innerText.trim());"
         "await save(d); await to_end(); const s=state(); await to_start();"
         "return {...s, all, hid:all[1], fz:fz||null, hid_label:labels_before[1], fz_label:fz?labels_before[all.indexOf(fz)]:null, name_locked};"},
        {"name": "回来还记得", "js": LIB + "await wait_table(); frappe.set_route('pearnly-home'); for(let k=0;k<80&&frappe.get_route()[0]!=='pearnly-home';k++) await new Promise(r=>setTimeout(r,250));"
         "await new Promise(r=>setTimeout(r,800));" + go + "return state();"},
        {"name": "恢复默认", "js": LIB + "await wait_table(); const d=await open_dialog(); if(!d) return {error:'no menu item'}; const all=units(d,'shown');"
         "for(const n of all) tick(d,'shown',n,true); for(const n of all.slice(1)) tick(d,'frozen',n,false); tick(d,'frozen',all[0],true);"
         "await save(d); return state();"},
        # 冻结表头（12-01 用户：全局覆盖，所有表格）：「冻结表头与列」组第一项「表头」→ 页面下滚 DataTable 表头停在页头下沿、
        # 表头区域里取不到下方行的字；再取消，表头随页面滚走
        {"name": "冻结表头", "shot": True, "file": "4-header", "js": LIB + "await wait_table(); await to_start(); const d=await open_dialog(); if(!d) return {error:'no menu item'};"
         "const title=(d.querySelector('[data-fieldname=\"frozen\"] .control-label, [data-fieldname=\"frozen\"] label')?.innerText||'').trim();"
         "const has=!!check(d,'frozen','__pearnly_header__'); tick(d,'frozen','__pearnly_header__',true); await save(d);"
         # 手机上表格封顶高度时页面滚不动、表格自己滚（表头本来就在表格顶上）：页面滚得动验页面滚，滚不动验表格自己滚
         "const se=document.querySelector('.main-section'); se.scrollTop=500; await new Promise(r=>setTimeout(r,500)); const page_scrolls=se.scrollTop>0;"
         "const h0=Math.round(host().querySelector('.dt-header').getBoundingClientRect().top);"
         "if(!page_scrolls){const b=body(); b.scrollTop=300; await new Promise(r=>setTimeout(r,500));}"
         "const bar=page_scrolls?Math.round((frappe.container?.page?.querySelector('.page-head')||document.querySelector('.page-head')).getBoundingClientRect().bottom):h0;"
         "const h=host().querySelector('.dt-header'); const r=h.getBoundingClientRect(); const leaks=[];"
         "for(let y=r.top+2;y<r.bottom-1;y+=6) for(let x=r.left+4;x<r.right-4;x+=24){const el=document.elementFromPoint(x,y); if(el&&!el.closest('.tooltip')&&!h.contains(el)&&el.closest('.datatable')) leaks.push([Math.round(x),Math.round(y)]);}"
         "const out={title, has, page_scrolls, scroll:Math.round(page_scrolls?se.scrollTop:body().scrollTop), top:Math.round(r.top), bar, leaks:leaks.slice(0,5)};"
         "body().scrollTop=0;"
         "se.scrollTop=0; await new Promise(r=>setTimeout(r,300)); const d2=await open_dialog(); tick(d2,'frozen','__pearnly_header__',false); await save(d2);"
         "se.scrollTop=500; await new Promise(r=>setTimeout(r,500)); out.off_top=Math.round(host().querySelector('.dt-header').getBoundingClientRect().top); se.scrollTop=0; return out;"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, scrolled, chosen, back, reset = (by.get(k) or {} for k in ("打开", "滑到最右", "选择列", "回来还记得", "恢复默认"))
    ordered = by.get("排序") or {}
    labels = opened.get("labels") or []
    scroll = scrolled.get("scroll") or {}
    name = labels[0] if labels else None
    return [
        {"case": f"{'已结束' if params.get('ended') else '盘点中'}的盘点：明细表手机上给全部列（不再只留四列）", "seen": {"labels": labels, "status": params.get("status")},
         "ok": len(labels) >= 10},
        {"case": "表格自己左右滑，页面不横滑", "seen": {"scroll": scroll, "page_overflow": scrolled.get("page_overflow")},
         "ok": scroll.get("width", 0) > scroll.get("client", 0) and scroll.get("left", 0) > 0 and (scrolled.get("page_overflow") or 0) <= 1},
        {"case": "手机上冻结列合计不超过表格 40%；表格底边（横向滚动条）贴着最后一行；冻结的列头与其它列头一样高",
         "seen": {k: [st.get(k) for st in (opened, scrolled)] for k in ("frozen_width", "bar_gap", "head_bottoms")} | {"client": scroll.get("client")},
         "ok": all((st.get("frozen_width") or 0) <= (scroll.get("client") or 0) * 0.4 + 1 and (st.get("bar_gap") or 0) <= 24
                   and len(st.get("head_bottoms") or []) == 1 for st in (opened, scrolled))},
        {"case": "长文字折行、行跟着变高：行与行不重叠不留缝、格子里的字不被截，点列头排序后也一样",
         "seen": {"opened": opened.get("row_gaps"), "sorted": ordered.get("row_gaps")},
         "ok": all((st.get("row_gaps") or {}).get("rows") and not st["row_gaps"]["bad"] and not st["row_gaps"]["clipped"] for st in (opened, ordered))},
        {"case": "冻结格盖满整行、点得到自己、底色不透明（打开时与滑到最右）", "seen": {"opened": opened.get("cover"), "scrolled": scrolled.get("cover")},
         "ok": all((st.get("cover") or {}).get("cells") and not st["cover"]["bad"] for st in (opened, scrolled))},
        {"case": "默认冻结物料名称：滑到最右仍贴着表格左边", "seen": {"sticky": scrolled.get("sticky"), "name_offset": scrolled.get("name_offset")},
         "ok": scrolled.get("sticky") == [name] and scrolled.get("name_offset") is not None and abs(scrolled.get("name_offset")) <= 2},
        {"case": "选择列：名称固定显示；取消一列、冻一列 → 表格即时少那列、那列冻结", "seen": chosen,
         "ok": bool(chosen.get("name_locked")) and chosen.get("hid_label") not in (chosen.get("labels") or [])
         and (not chosen.get("fz") or chosen.get("fz_label") in (chosen.get("sticky") or []))},
        {"case": "换页再回来还记得", "seen": {"labels": back.get("labels"), "sticky": back.get("sticky")},
         "ok": chosen.get("hid_label") not in (back.get("labels") or []) and (back.get("sticky") or []) == (chosen.get("sticky") or [])},
        {"case": "冻结表头：「冻结表头与列」组第一项「表头」，勾上后下滚表头停在顶上（页面滚得动时停在页头下沿、取消后随页面滚走；表格自己滚时停在表格顶上）、表头区域里取不到下方行的字",
         "seen": by.get("冻结表头"),
         "ok": (lambda v: v.get("has") and v.get("title") == "冻结表头与列" and v.get("scroll", 0) > 0 and abs(v.get("top", 0) - v.get("bar", 0)) <= 1
                and not v.get("leaks") and (not v.get("page_scrolls") or v.get("off_top", 0) < v.get("bar", 0) - 5))(by.get("冻结表头") or {})},
        {"case": "恢复默认：全部列、只冻结名称", "seen": {"labels": reset.get("labels"), "sticky": reset.get("sticky")},
         "ok": reset.get("labels") == labels and reset.get("sticky") == [name]},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], """
for row in frappe.db.sql("select user, doctype, data from __UserSettings where data like %s", ("%pearnly-columns:pearnly-stock-count:detail%",), as_dict=True):
    data = json.loads(row.data or "{}")
    for key in [k for k in data if k.startswith("pearnly-columns:pearnly-stock-count:detail")]:
        data.pop(key)
    frappe.db.sql("update __UserSettings set data=%s where user=%s and doctype=%s", (json.dumps(data), row.user, row.doctype))
frappe.db.commit()
frappe.cache.delete_value("_user_settings")
print(json.dumps({"ok": True}))
""")
