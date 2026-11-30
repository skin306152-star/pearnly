"""手机表格第二步（11-30 用户：ERP / Cowork / DMS 所有表格式界面共用一套）：共用 `p.table` 的表在手机与电脑上怎么判。

`lib(host)` 给步骤用的浏览器端函数，`host` 是一段 JS 表达式、求值为要看的那张表（`.datatable`）：
- `state()`：列头、是否手机、表格滚动区宽度 / 可见宽 / 滚到哪、页面是否横滑、冻结的列头、冻结合计宽、逐行高度是否对齐与不截字；
- `to_end()` / `to_start()`：表格滑到最右 / 最左；`sort(i)`：点第 i 个列头排序；
- 页面菜单「选择列」：`menu_item()` / `open_dialog()` / `tick()` / `save()`（同 `erp_stocktake_detail_scroll.py`）。

`checks(...)` 出共同的判据（手机：列与电脑同数同序、表格横滑而页面不横滑、文本列折行不截字、排序后也一样；电脑：列齐、表格不比可见宽多出一截以外的变化）；
页面里的表（`pick=True`）再判默认冻结第一列、选列即时生效、回来还记得、恢复默认；弹窗里的表判没有「选择列」。
"""
from __future__ import annotations

from desk_list import IDLE


def lib(host: str) -> str:
    return IDLE + r"""
const host=()=>{try{return (""" + host + r""")||null;}catch(e){return null;}};
const heads=()=>[...(host()?.querySelectorAll('.dt-row-header .dt-cell--header')||[])].filter(c=>c.querySelector('.dt-cell__content'));
const labels=()=>heads().map(c=>(c.innerText||'').trim()).filter(Boolean);
const body=()=>host()?.querySelector('.dt-scrollable');
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const wait_table=async()=>{for(let k=0;k<120&&!heads().length;k++) await sleep(250); await idle(); await sleep(600);};
const state=()=>{const b=body(); const bl=b?b.getBoundingClientRect().left:0;
  const sticky=heads().filter(c=>c.classList.contains('dt-cell--sticky')).map(c=>(c.innerText||'').trim());
  const first=host()?.querySelector('.dt-scrollable .dt-row .dt-cell--sticky');
  const rows=[...(b?.querySelectorAll('.dt-row')||[])];
  return {mobile: Boolean(frappe.is_mobile?.()), labels: labels(), sticky,
    scroll: b?{width:b.scrollWidth, client:b.clientWidth, left:Math.round(b.scrollLeft)}:null,
    name_offset: first?Math.round(first.getBoundingClientRect().left-bl):null,
    frozen_width: heads().filter(c=>c.classList.contains('dt-cell--sticky')).reduce((n,c)=>n+c.getBoundingClientRect().width,0),
    head_bottoms: [...new Set(heads().map(c=>Math.round(c.getBoundingClientRect().bottom)))],
    // 逐行高度：行与行不重叠不留缝、格子里的字不被截（内容高 ≤ 行高；手机上文本列折行）
    row_gaps: (()=>{const rs=rows.map(r=>({top:parseFloat(r.style.top)||0, h:r.getBoundingClientRect().height,
      clipped:[...r.querySelectorAll('.dt-cell__content')].some(c=>c.scrollHeight>c.clientHeight+1)})).sort((x,y)=>x.top-y.top);
      return {bad: rs.slice(1).filter((r,i)=>Math.abs(rs[i].top+rs[i].h-r.top)>2).length, clipped: rs.filter(r=>r.clipped).length, rows: rs.length};})(),
    // 手机上折行的格子（文本列）与不折行的格子（数字 / 日期）：看各格的 white-space
    wrapping: [...(b?.querySelectorAll('.dt-row .dt-cell__content')||[])].filter(c=>getComputedStyle(c).whiteSpace!=='nowrap').length,
    // 表格底边（横向滚动条）贴着最后一行：行少时表格随行收短（`p.table` fit_height）
    bar_gap: (()=>{const last=rows.slice().sort((x,y)=>x.getBoundingClientRect().bottom-y.getBoundingClientRect().bottom).at(-1);
      return last&&b?Math.round(b.getBoundingClientRect().bottom-Math.min(last.getBoundingClientRect().bottom, b.getBoundingClientRect().bottom)):null;})(),
    scroll_css: b?b.style.cssText:null,
    page_overflow: document.scrollingElement.scrollWidth-window.innerWidth,
    has_menu: Boolean(menu_item()&&!menu_item().closest('li.hide, .hide'))};};
const to_end=async()=>{const b=body(); if(b){b.scrollLeft=b.scrollWidth; b.dispatchEvent(new Event('scroll'));} await sleep(500);};
const to_start=async()=>{const b=body(); if(b){b.scrollLeft=0; b.dispatchEvent(new Event('scroll'));} await sleep(300);};
const sort=async(i)=>{heads()[i]?.click(); await sleep(800); await idle();};
const unsort=async(i)=>{heads()[i]?.click(); await sleep(300); heads()[i]?.click(); await sleep(500);};
const menu_item=()=>{const here=frappe.container?.page; return [...(here?.querySelectorAll('.page-head .dropdown-menu .dropdown-item, .page-head .menu-item')||[])].find(e=>(e.textContent||'').trim()==='选择列');};
const open_dialog=async()=>{const m=menu_item(); if(!m) return null; m.click();
  for(let k=0;k<40&&!document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await sleep(250);
  await sleep(500); return document.querySelector('.modal.show');};
const check=(d,group,name)=>d.querySelector(`[data-fieldname="${group}"] input[type=checkbox][data-unit="${name}"]`);
const tick=(d,group,name,on)=>{const el=check(d,group,name); if(el&&!el.disabled&&el.checked!==on){el.checked=on; $(el).trigger('change');} return !!el;};
const units=(d,group)=>[...d.querySelectorAll(`[data-fieldname="${group}"] input[type=checkbox]`)].map(e=>e.dataset.unit);
const save=async(d)=>{d.querySelector('.modal-footer .btn-primary').click(); for(let k=0;k<40&&document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await sleep(250);
  await sleep(1000); await idle(); await wait_table();};
// 选列：取消第二列显示、勾第一个还能勾的冻结；返回存前对话框里的列名
const choose=async()=>{const d=await open_dialog(); if(!d) return {error:'no menu item'};
  const all=units(d,'shown'); const name_locked=!!check(d,'shown',all[0])?.disabled;
  tick(d,'shown',all[1],false); await sleep(200);
  const fz=all.slice(2).find(n=>{const el=check(d,'frozen',n); return el&&!el.disabled;}); if(fz) tick(d,'frozen',fz,true);
  const names=[...d.querySelectorAll('[data-fieldname="shown"] .label-area')].map(e=>e.innerText.trim());
  // 存后表格重画要一会儿（慢机器上旧表还在时就读会读到旧列）：等取消的那列真的不在了再读，最多约 10 秒
  await save(d); for(let k=0;k<40&&labels().includes(names[1]);k++) await sleep(250); await sleep(300);
  await to_end(); const s=state(); await to_start();
  return {...s, all, hid:all[1], fz:fz||null, hid_label:names[1], fz_label:fz?names[all.indexOf(fz)]:null, name_locked};};
const reset=async()=>{const d=await open_dialog(); if(!d) return {error:'no menu item'}; const all=units(d,'shown');
  for(const n of all) tick(d,'shown',n,true); for(const n of all.slice(1)) tick(d,'frozen',n,false);
  if(frappe.is_mobile?.()) tick(d,'frozen',all[0],true); else tick(d,'frozen',all[0],false);
  await save(d); return state();};
"""


def checks(label: str, opened: dict, scrolled: dict, ordered: dict, expect: list[str] | None = None,
           columns: int | None = None) -> list[dict]:
    """手机 / 电脑共同的判据。expect：电脑上应有的列名（照顺序）；没有就只按列数 columns 判。"""
    labels = opened.get("labels") or []
    scroll = scrolled.get("scroll") or {}
    phone = bool(opened.get("mobile"))
    same = labels == expect if expect is not None else (len(labels) == columns if columns is not None else bool(labels))
    out = [{"case": f"{label}：{'手机' if phone else '电脑'}上列与电脑同名同序", "seen": {"labels": labels, "expect": expect or columns},
            "ok": bool(labels) and same},
           {"case": f"{label}：页面本身不横滑", "seen": {"page_overflow": [opened.get("page_overflow"), scrolled.get("page_overflow")]},
            "ok": all((st.get("page_overflow") or 0) <= 1 for st in (opened, scrolled))},
           # 电脑宽度不变（单行、放不下省略号，框架行高 35 / 格高 40 的老样子），只看有行
           {"case": f"{label}：{'行与行不重叠不留缝、格子里的字不被截（文本列折行），点列头排序后也一样' if phone else '有行，排序后也有'}",
            "seen": {"opened": opened.get("row_gaps"), "sorted": ordered.get("row_gaps")},
            "ok": all((st.get("row_gaps") or {}).get("rows") and (not phone or (not st["row_gaps"]["bad"] and not st["row_gaps"]["clipped"]))
                      for st in (opened, ordered))}]
    if phone:
        out.append({"case": f"{label}：手机上内容放不下时表格自己左右滑（连表头），文本列折行",
                    "seen": {"scroll": scroll, "wrapping": opened.get("wrapping")},
                    "ok": scroll.get("width", 0) <= scroll.get("client", 0) + 1 or scroll.get("left", 0) > 0})
        out.append({"case": f"{label}：手机上表格随行收短，横向滚动条贴着最后一行", "seen": {k: [st.get(k) for st in (opened, ordered)] for k in ("bar_gap", "scroll_css")},
                    "ok": all(st.get("bar_gap") is not None and st["bar_gap"] <= 24 for st in (opened, ordered))})
    return out


def pick_checks(label: str, opened: dict, scrolled: dict, chosen: dict, back: dict, reset: dict) -> list[dict]:
    """页面里带「选择列」的表：默认冻结（手机第一列、电脑不冻结）、选列即时生效、回来还记得、恢复默认。"""
    labels = opened.get("labels") or []
    name = labels[0] if labels else None
    phone = bool(opened.get("mobile"))
    scroll = scrolled.get("scroll") or {}
    default = [name] if phone else []
    out = [{"case": f"{label}：页面菜单有「选择列」", "seen": opened.get("has_menu"), "ok": bool(opened.get("has_menu"))},
           {"case": f"{label}：默认{'冻结第一列，滑到最右仍贴着表格左边' if phone else '不冻结'}",
            "seen": {"sticky": scrolled.get("sticky"), "name_offset": scrolled.get("name_offset")},
            "ok": scrolled.get("sticky") == default and (not phone or (scrolled.get("name_offset") is not None and abs(scrolled["name_offset"]) <= 2))},
           {"case": f"{label}：选择列——第一列固定显示；取消一列、冻一列 → 表格即时少那列、那列冻结", "seen": chosen,
            "ok": bool(chosen.get("name_locked")) and chosen.get("hid_label") not in (chosen.get("labels") or [])
            and (not chosen.get("fz") or chosen.get("fz_label") in (chosen.get("sticky") or []))},
           {"case": f"{label}：换页再回来还记得", "seen": {"labels": back.get("labels"), "sticky": back.get("sticky")},
            "ok": chosen.get("hid_label") not in (back.get("labels") or []) and (back.get("sticky") or []) == (chosen.get("sticky") or [])},
           {"case": f"{label}：恢复默认", "seen": {"labels": reset.get("labels"), "sticky": reset.get("sticky")},
            "ok": reset.get("labels") == labels and (reset.get("sticky") or []) == default}]
    if phone:
        out.append({"case": f"{label}：手机上冻结列合计不超过表格 40%", "seen": {"frozen": scrolled.get("frozen_width"), "client": scroll.get("client")},
                    "ok": (scrolled.get("frozen_width") or 0) <= (scroll.get("client") or 0) * 0.4 + 1})
    return out


def forget(lab, manifest, scope: str) -> None:
    """收尾：删掉本格存下的选列设置（键 `pearnly-columns:<scope>:…`）。"""
    lab.python(manifest["site"], f"""
for row in frappe.db.sql("select user, doctype, data from __UserSettings where data like %s", ("%pearnly-columns:{scope}:%",), as_dict=True):
    data = json.loads(row.data or "{{}}")
    for key in [k for k in data if k.startswith("pearnly-columns:{scope}:")]:
        data.pop(key)
    frappe.db.sql("update __UserSettings set data=%s where user=%s and doctype=%s", (json.dumps(data), row.user, row.doctype))
frappe.db.commit()
frappe.cache.delete_value("_user_settings")
print(json.dumps({{"ok": True}}))
""")
