"""流程用例：共用列表（`pearnly_core/public/desk/list.js` + `table-columns.js` + `product.css`）的冻结列横滑后盖得住、不叠字
（12-01 用户真机：iPhone / 三星横滑后，后面列的泰文从冻结的第一列上下漏出来；悬停行里冻结格只盖一块白；首页扣费的日期压到第二列）。

各页的包装模块给出页面与数据（`erp_list_frozen_inventory.py` 等）；同一套检查：
- 数据要有三种行（手机宽度）：第一列一行 / 别的列更高、第一列更高、全一行——没有就不算测到（判「数据有……」那条不过）。
  固定数据集里没有长值的页（Cowork 团队、DMS 名册），包装模块让这一步把一行里非冻结格的字换成长泰文、另一行冻结格换成长泰文，
  验的是共用样式在高矮不一的行里的表现，不改库。
- 每一步对每一行的每个冻结格（含表头）：格高 = 行高；冻结格那一竖条（行顶到行底、格左到格右）里任一点 `elementFromPoint` 命中的是
  这一格自己（或它里面的东西）；计算出的底色不透明；格里的字不出格（字的包围盒右缘 ≤ 格右缘）；冻结列头底边不低于第一行顶边。
- 手机上整页列表的结果区不自带纵向滚动（12-01 用户截图里表头压第一行、右边竖灰条的来由）。
- 冻结表头（勾上）：列表区成为唯一的滚动区、表头原生钉顶（12-01 改为原生 sticky，脚本跟着滚动挪表头在真机快甩时跟不上）。
- 横滑到最左 / 中间 / 最右各查一遍；鼠标停在一行上：那行冻结格的底色 = 整行的底色（原生悬停灰）。
- 改冻结列（页面菜单「选择列」）：手机上名称不冻时后面的列勾不上（冻结只能从第一列起连着）、电脑上冻结名称 + 第二列（多列），滑到最右再查；
- 滑开以后每个冻结格都停在它的贴边位置（只冻后面一列时 sticky 停不到左边缘，12-01 真机）；
  手机再换两档宽度（375 iPhone、412 三星）各查一遍。
收尾删掉本格记下的选列设置（下一格从默认开始）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import IDLE  # noqa: E402
from desk_list_scroll import cleanup as reset_columns  # noqa: E402

TITLE = "共用列表冻结列：高矮不一的行横滑后冻结格盖满整行、底色随行、字不出格、列头不压第一行"

LONG = "คลังสำนักงานใหญ่ สาขาลาดพร้าว ชั้นสองฝั่งตะวันออก"
# 必然折行的长列头（泰文、没有空格可断：手机上文本列最宽约 7.5 个字，这串至少折三行）
LONG_HEAD = "เลขประจำตัวผู้เสียภาษีอากรของผู้ประกอบการจดทะเบียน"

# 页面上的读法。root：列表所在的范围（整页列表是当前页面；弹窗里的列表是那个弹窗）
LIB = IDLE + r"""
const root=()=>window.__frozen_root?document.querySelector(window.__frozen_root):(frappe.container?.page||document);
const box=()=>root()?.querySelector('.frappe-list .result-container');
const head=()=>root()?.querySelector('.frappe-list .result .list-row-head');
const rows=()=>[...(root()?.querySelectorAll('.frappe-list .result .list-row-container')||[])].filter(e=>!e.querySelector('.list-row-head')).map(e=>e.querySelector('.list-row')).filter(Boolean);
const alpha=c=>{const m=String(c).match(/rgba?\(([^)]+)\)/); if(!m) return c==='transparent'?0:1; const v=m[1].split(',').map(Number); return v.length>3?v[3]:1;};
const pause=ms=>new Promise(r=>setTimeout(r,ms));
const wait_rows=async()=>{for(let k=0;k<120&&!rows().length;k++) await pause(250); await idle(); await pause(800);};
// 格里的字（只量文字，不量勾选框）的包围盒
const text_box=el=>{const w=document.createTreeWalker(el,NodeFilter.SHOW_TEXT); let box=null; for(let n=w.nextNode();n;n=w.nextNode()){if(!n.textContent.trim()) continue;
  const r=document.createRange(); r.selectNodeContents(n); for(const b of r.getClientRects()){if(!b.width) continue; box=box?{left:Math.min(box.left,b.left),top:Math.min(box.top,b.top),right:Math.max(box.right,b.right),bottom:Math.max(box.bottom,b.bottom)}:{left:b.left,top:b.top,right:b.right,bottom:b.bottom};}}
  return box&&{...box,height:box.bottom-box.top};};
// 看得见的底色：透明就往上找（同 `table-columns.js` background）
const shown_bg=el=>{for(let n=el;n&&n!==document.documentElement;n=n.parentElement){const c=getComputedStyle(n).backgroundColor; if(alpha(c)>0) return c;} return getComputedStyle(document.body).backgroundColor;};
// 一行里各格的字高（只看格里的字，不看格被拉到多高）：冻结格比别的格矮 / 高 / 一样
const kind=row=>{const cells=[...row.querySelectorAll('.level-left > .list-row-col[data-fieldname]')]; const fz=cells.filter(c=>c.classList.contains('pearnly-frozen'));
  if(!fz.length) return null; const h=el=>Math.round(text_box(el)?.height||0); const a=Math.max(...fz.map(h)), b=Math.max(0,...cells.filter(c=>!fz.includes(c)).map(h));
  return a+4<b?'frozen_short':a>b+4?'frozen_tall':'even';};
// 没有高矮不一的行时（固定数据里没有长值的页）：一行非冻结格、另一行冻结格的字换成长泰文
const make_mixed=async()=>{const rs=rows(); const have=new Set(rs.map(kind)); if(rs.length<2) return [...have];
  const leaf=c=>{let e=c; while(e.children.length===1&&!e.querySelector('input')) e=e.children[0]; return [...e.querySelectorAll('*')].filter(x=>!x.children.length&&x.tagName!=='INPUT').pop()||e;};
  if(!have.has('frozen_short')){const c=[...rs[0].querySelectorAll('.level-left > .list-row-col.pearnly-wrap-col:not(.pearnly-frozen)')][0]; if(c) leaf(c).textContent=__LONG__;}
  if(!have.has('frozen_tall')){const c=rs[1].querySelector('.level-left > .list-row-col.pearnly-frozen .level-item:not(.select-like)')||rs[1].querySelector('.level-left > .list-row-col.pearnly-frozen'); if(c) leaf(c).textContent=__LONG__;}
  await pause(300); return [...new Set(rows().map(kind))];};
const check=(hover)=>{const b=box(); if(!b) return {error:'no list'}; const br=b.getBoundingClientRect(); const top=br.top+b.clientTop, bottom=top+b.clientHeight;
  const problems=[]; const say=(what,row,extra)=>problems.length<12&&problems.push({what,row,...extra});
  const all=[head(),...rows()].filter(Boolean); let cells=0;
  for(const [i,row] of all.entries()){const rr=row.getBoundingClientRect(); if(rr.bottom<top||rr.top>bottom) continue;
    const name=(row.querySelector('.list-row-col[data-fieldname]')?.innerText||'').replace(/\s+/g,' ').slice(0,20);
    for(const c of row.querySelectorAll('.list-row-col.pearnly-frozen')){cells++; const r=c.getBoundingClientRect(); const s=getComputedStyle(c);
      // 格高 = 行高（行自己的底线 1px 不算）
      if(r.height<rr.height-1.5) say('height',name,{cell:Math.round(r.height),row:Math.round(rr.height)});
      if(alpha(s.backgroundColor)<1) say('transparent',name,{bg:s.backgroundColor});
      const t=text_box(c); if(t&&t.right>r.right+1) say('overflow',name,{text:Math.round(t.right),cell:Math.round(r.right)});
      // 冻结格那一竖条：行顶到行底（只看结果区里看得见的部分，底下横向滚动条那一条不算）
      for(const y of [rr.top+1,rr.top+rr.height*0.25,rr.top+rr.height/2,rr.bottom-rr.height*0.25,rr.bottom-2]){
        if(y<top+1||y>bottom-6) continue;
        for(const x of [r.left+2,r.left+r.width/2,r.right-2]){const el=document.elementFromPoint(x,y); if(!el||el.closest('.tooltip')) continue;  // 原生 title 提示框浮在最上层，不算
          if(!(el===c||c.contains(el))) {say('covered_by',name,{x:Math.round(x),y:Math.round(y),hit:(el.className||el.tagName).toString().slice(0,40),text:(el.innerText||'').trim().slice(0,12)}); break;}}}
      if(hover&&row===hover.row&&s.backgroundColor!==hover.bg) say('hover_bg',name,{cell:s.backgroundColor,row:hover.bg});
      // 滑开以后冻结格真的停在它的贴边位置（12-01 真机：只冻后面一列时 sticky 停不到左边缘，整表一起滑，别的检查都看不出来）
      if(b.scrollLeft>=20&&Math.abs((r.left-br.left-b.clientLeft)-(parseFloat(c.style.left)||0))>2) say('not_stuck',name,{left:Math.round(r.left-br.left),want:c.style.left});}}
  const hf=head()?.querySelector('.pearnly-frozen'), r0=rows()[0];
  const head_gap=hf&&r0?Math.round((r0.getBoundingClientRect().top-hf.getBoundingClientRect().bottom)*10)/10:null;
  if(head_gap!==null&&head_gap<-0.5) say('header_over_first_row',null,{gap:head_gap});
  return {problems, cells, kinds:rows().map(kind), frozen:[...(head()?.querySelectorAll('.pearnly-frozen')||[])].map(c=>c.dataset.fieldname),
    scroll:[Math.round(b.scrollLeft),b.scrollWidth,b.clientWidth], width:innerWidth, mobile:!!frappe.is_mobile(), head_gap,
    // 结果区自己能上下滚多少（手机上整页列表应为 0：随内容长、跟页面一起滚，12-01）
    inner_scroll:Math.max(0,b.scrollHeight-b.clientHeight)};};
const slide=async(where)=>{const b=box(); if(b){b.scrollLeft=where==='end'?b.scrollWidth:where==='mid'?(b.scrollWidth-b.clientWidth)/2:0;} await pause(400);};
const hover_row=()=>{const r=rows()[1]||rows()[0]; return r?{row:r, bg:shown_bg(r.closest('.list-row-container'))}:null;};
const menu_item=()=>{const here=frappe.container?.page; return [...(here?.querySelectorAll('.page-head .dropdown-menu .dropdown-item, .page-head .menu-item')||[])].find(e=>(e.textContent||'').trim()==='选择列');};
const HEADER='__pearnly_header__';
const pick=async(freeze,most=9,header=false)=>{const m=menu_item(); if(!m) return {error:'no menu item'}; m.click();
  for(let k=0;k<40&&!document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await pause(250); await pause(500);
  const d=document.querySelector('.modal.show'); const boxes=g=>[...d.querySelectorAll(`[data-fieldname="${g}"] input[type=checkbox]`)];
  // 只在此刻显示的列里挑：默认不显示的列（库存页的两张图，01-01）没勾显示，冻结项本来就勾不上
  const on_show=new Set(boxes('shown').filter(e=>e.checked).map(e=>e.dataset.unit));
  const names=boxes('frozen').map(e=>e.dataset.unit).filter(n=>n!==HEADER&&on_show.has(n)); const has_header=boxes('frozen').some(e=>e.dataset.unit===HEADER);
  const set=(el,on)=>{if(el&&el.checked!==on){el.checked=on; $(el).trigger('change');}};
  for(const el of boxes('frozen')) set(el,false); await pause(200);
  const want=freeze(names); const got=[];
  for(const n of want){if(got.length>=most) break; const el=boxes('frozen').find(e=>e.dataset.unit===n); if(el&&!el.disabled){set(el,true); got.push(n);} await pause(150);}
  if(header) set(boxes('frozen').find(e=>e.dataset.unit===HEADER),true);
  const title=(d.querySelector('[data-fieldname="frozen"] .control-label, [data-fieldname="frozen"] label')?.innerText||'').trim();
  d.querySelector('.modal-footer .btn-primary').click(); for(let k=0;k<40&&document.querySelector('.modal.show');k++) await pause(250);
  for(let k=0;k<40&&JSON.stringify([...(head()?.querySelectorAll('.pearnly-frozen')||[])].map(c=>c.dataset.fieldname))!==JSON.stringify(got);k++) await pause(250);
  await idle(); await wait_rows(); return {names, got, has_header, title};};
// 冻结表头（12-01）：页面上下滚的那个元素、停的那条线（页头下沿）、表头容器
const page_scroller=()=>document.querySelector('.main-section');
const bar_bottom=()=>(frappe.container?.page?.querySelector('.page-head')||document.querySelector('.page-head'))?.getBoundingClientRect().bottom||0;
const head_box=()=>root()?.querySelector('.frappe-list .result .list-row-container:first-child');
const head_state=()=>{const h=head_box(); if(!h) return null; const r=h.getBoundingClientRect(); const bx=box(); const bar=Math.round(bx.getBoundingClientRect().top+bx.clientTop); const leaks=[];
  // 表头区域里取不到下方行的字（上午的漏字不能在纵向重演）
  for(let y=r.top+2;y<r.bottom-1;y+=6) for(let x=r.left+4;x<r.right-4;x+=24){const el=document.elementFromPoint(x,y); if(el&&!el.closest('.tooltip')&&!h.contains(el)&&el.closest('.frappe-list .result')) {leaks.push([Math.round(x),Math.round(y),(el.className||el.tagName).toString().slice(0,30)]); if(leaks.length>5) break;}}
  const fz=h.querySelector('.pearnly-frozen'), b=box();
  const pg=root()?.querySelector('.frappe-list .list-paging-area'); const ms=page_scroller();
  return {top:Math.round(r.top), bar:Math.round(bar), scroll:Math.round(bx.scrollTop), own:Math.max(0,bx.scrollHeight-bx.clientHeight),
    page_room:ms?Math.max(0,ms.scrollHeight-ms.clientHeight):0, paging_bottom:pg&&pg.offsetParent?Math.round(pg.getBoundingClientRect().bottom):null, inner:innerHeight, leaks,
    frozen_left: fz&&b?Math.round(fz.getBoundingClientRect().left-b.getBoundingClientRect().left-b.clientLeft):null,
    // 看不到列表区自己的滚动条（上午用户嫌的竖灰条）：不占宽、样式隐藏
    bar_hidden: bx.offsetWidth-bx.clientWidth-bx.clientLeft*2<=0 && getComputedStyle(bx).scrollbarWidth==='none',
    // 第一行在表头下面完整露出（滚动为 0 时量才有意义；上午用户报的「表头压住第一行」）
    first_gap: (()=>{const r1=rows()[0]; return r1?Math.round((r1.getBoundingClientRect().top-r.bottom)*10)/10:null;})()};};
const page_down=async(px)=>{const s=page_scroller(); if(s){s.scrollTop=px;} await pause(500);};
// 折行的长列头（12-01 iPhone 泰文「เลขประจำตัวผู้เสียภาษี」折成两三行、从冻结列头格上下漏出来）：第二个起的一列文本列的列头换成长泰文
// （没有文本列就让第一个非冻结列按文本列折行），按列宽必然折成多行，不靠字体宽度
const long_head=async()=>{const h=head(); if(!h) return null; const cols=[...h.querySelectorAll('.level-left > .list-row-col[data-fieldname]:not(.pearnly-frozen)')];
  const c=cols.find(e=>e.classList.contains('pearnly-wrap-col'))||cols[0]; if(!c) return null; c.classList.add('pearnly-wrap-col');
  let e=c; while(e.children.length===1) e=e.children[0]; const leaf=[...e.querySelectorAll('*')].filter(x=>!x.children.length&&!x.matches('input')).pop()||e;
  leaf.textContent=__LONG_HEAD__; await pause(300); return c.dataset.fieldname;};
// 表头：各列头的字都在表头那行里（不上下伸出）；冻结列头格从字的最上沿到最下沿那一竖条里取不到别的列头
const head_leak=()=>{const h=head(); if(!h) return {error:'no header'}; const hr=h.getBoundingClientRect(); const cells=[...h.querySelectorAll('.list-row-col[data-fieldname]')];
  const boxes=cells.map(c=>({c,t:text_box(c)})).filter(x=>x.t); const top=Math.min(hr.top,...boxes.map(x=>x.t.top)), bottom=Math.max(hr.bottom,...boxes.map(x=>x.t.bottom));
  const lines=Math.max(0,...boxes.map(x=>Math.round(x.t.height/(parseFloat(getComputedStyle(x.c).lineHeight)||20))));
  const out=boxes.filter(x=>x.t.top<hr.top-0.5||x.t.bottom>hr.bottom+0.5).map(x=>({col:x.c.dataset.fieldname,text:[Math.round(x.t.top),Math.round(x.t.bottom)]}));
  const leaks=[]; const fz=h.querySelector('.list-row-col.pearnly-frozen');
  if(fz){const r=fz.getBoundingClientRect(); for(let y=top+1;y<bottom;y+=3) for(const x of [r.left+3,r.left+r.width/2,r.right-3]){const el=document.elementFromPoint(x,y);
    const other=el&&el.closest('.list-row-head .list-row-col[data-fieldname]'); if(other&&other!==fz&&leaks.length<6) leaks.push({x:Math.round(x),y:Math.round(y),col:other.dataset.fieldname});}}
  return {head:[Math.round(hr.top),Math.round(hr.bottom)], frozen_head:fz?Math.round(fz.getBoundingClientRect().height):null, lines, out, leaks};};
// 选择列对话框：读勾着的，原样点「保存」（不改任何一项）
const pick_same=async()=>{const m=menu_item(); if(!m) return {error:'no menu item'}; m.click();
  for(let k=0;k<40&&!document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await pause(250); await pause(500);
  const d=document.querySelector('.modal.show'); const on=g=>[...d.querySelectorAll(`[data-fieldname="${g}"] input[type=checkbox]`)].filter(e=>e.checked).map(e=>e.dataset.unit);
  const seen={frozen:on('frozen'), shown:on('shown')}; d.querySelector('.modal-footer .btn-primary').click();
  for(let k=0;k<40&&document.querySelector('.modal.show');k++) await pause(250); await idle(); await wait_rows(); return seen;};
// 打开选择列、把「表头」改成 on，不保存（对话框留着，下一步换了宽度再点保存）
const pick_open=async(on)=>{const m=menu_item(); if(!m) return {error:'no menu item'}; m.click();
  for(let k=0;k<40&&!document.querySelector('.modal.show [data-fieldname="frozen"]');k++) await pause(250); await pause(500);
  const el=document.querySelector(`.modal.show [data-fieldname="frozen"] input[data-unit="${HEADER}"]`); if(!el) return {error:'no header item'};
  if(el.checked!==on){el.checked=on; $(el).trigger('change');} return {header:el.checked};};
const save_open=async()=>{const d=document.querySelector('.modal.show'); if(!d) return {error:'no dialog'}; d.querySelector('.modal-footer .btn-primary').click();
  for(let k=0;k<40&&document.querySelector('.modal.show');k++) await pause(250); await idle(); await pause(800); return {saved:true};};
const settle=async()=>{await pause(1500); await idle(); await wait_rows();};
// 此刻按哪份设置画的：冻结的列头、列表区是否自滚（冻结表头）、显示的列
const column_state=()=>({mobile:!!frappe.is_mobile(), frozen:[...(head()?.querySelectorAll('.pearnly-frozen')||[])].map(c=>c.dataset.fieldname),
  own:!!box()?.classList.contains('pearnly-own-scroll'), width:innerWidth});

""".replace("__LONG__", json.dumps(LONG)).replace("__LONG_HEAD__", json.dumps(LONG_HEAD))


def steps(params, camera_code=None):
    """params：`before`（可选，进页面后先跑的一段 js：搜本格的数据）、`open`（可选，点开弹窗、设 `window.__frozen_root`；弹窗里的
    列表没有「选择列」）、`inject`（没有高矮不一的行时换长字）。"""
    first = LIB + "await idle();" + params.get("before", "") + params.get("open", "") + "await wait_rows();"
    mixed = "const kinds=await make_mixed();" if params.get("inject") else "const kinds=rows().map(kind);"
    page = not params.get("open")  # 弹窗里的列表没有「选择列」
    again = "await make_mixed();" if params.get("inject") else ""  # 列表重画 / 换宽后换上去的长字没了，再换一次
    out = [
        {"name": "最左", "shot": True, "file": "1-start", "js": first + mixed + "await slide('start'); return {...check(), seeded:kinds};"},
        {"name": "中间", "shot": True, "file": "2-mid", "js": LIB + "await slide('mid'); return check();"},
        {"name": "最右", "shot": True, "file": "3-end", "js": LIB + "await slide('end'); return check();"},
        # 折行的长列头：滑到中间（后面的列头滑到冻结列头底下），表头随字长高、冻结列头格盖满、字不从表头上下伸出
        {"name": "长表头", "shot": True, "file": "3b-long-head", "js": LIB + "const col=await long_head(); await slide('mid');"
         "return {...check(), long_head:col, leak:head_leak()};"},
        # 鼠标停在第二行上（行中间）：原生给整行换悬停灰，冻结格同色
        {"name": "悬停", "shot": True, "file": "4-hover",
         "pointer": "(()=>{" + LIB + "const r=hover_row()?.row; if(!r) return null; const x=r.getBoundingClientRect();"
                    " return [Math.min(innerWidth-30,x.left+x.width/2), x.top+x.height/2];})()",
         "js": LIB + "const h=hover_row(); return {...check(h), hover_bg:h?.bg};"},
    ]
    if page:
        # 手机：名称不冻、改冻另一列（长按改冻结列的同一结果）；电脑：名称 + 第二列一起冻（多列）
        out.append({"name": "改冻结列", "shot": True, "file": "5-refrozen", "js": LIB + "await slide('start');"
                    # 手机：名称不冻、只冻后面的列——冻结只能从第一列起连着勾，后面的应勾不上（12-01 真机：只冻「仓库」时整表一起滑）；
                    # 电脑：名称 + 第二列一起冻（多列）
                    "const picked=await pick(names=>frappe.is_mobile()?names.slice(1):names.slice(0,2), frappe.is_mobile()?1:2);"
                    + again + "await slide('end'); return {...check(), picked};"})
        out.append({"name": "复原冻结", "js": LIB + "const picked=await pick(names=>names.slice(0,1));" + again
                    + "await slide('end'); return {...check(), picked};"})
    if not page:
        # 弹窗里的列表（12-01 主会话定）：手机上默认冻结表头，不出选项。列表区下滚表头原生停在列表区顶上、表头区域里取不到下方行的字、
        # 中段横滑冻结列头仍在左边缘
        out.append({"name": "弹窗表头", "shot": True, "file": "8-dialog-header", "js": LIB +
                    # 弹窗里的列表结果区限高、自己上下滚：表头停在结果区顶上
                    "const m=document.querySelector('[data-frozen-root]'); const b=box(); const top=()=>Math.round(b.getBoundingClientRect().top+b.clientTop);"
                    "await slide('start'); b.scrollTop=300; await pause(500); const h=head_box();"
                    "const st=head_state(); const down={...st, bar:top(), scroll:Math.round(b.scrollTop)}; await slide('mid'); const mid={...head_state(), bar:top()};"
                    # 列表区能上下滚的距离 = 内容（表头 + 各行）比列表区高出的那一截，不多出一截莫名的可滚距离（12-01 真机：16px）
                    "const res=b.querySelector('.result'); const content=[...res.children].reduce((n,c)=>n+c.getBoundingClientRect().height,0);"
                    "const room={own:b.scrollHeight-b.clientHeight, content:Math.round(content), client:b.clientHeight, result:Math.round(res.getBoundingClientRect().height),"
                    " pad:getComputedStyle(b).paddingTop+'/'+getComputedStyle(b).paddingBottom+'/'+getComputedStyle(res).paddingBottom+'/'+getComputedStyle(res).marginBottom};"
                    # 滚回顶上再交给后面几步（后面按「列表区没往下滚」量列头压不压第一行；长表头把表头撑高后，滚到底的那一截换宽后还留着）
                    "const bar_hidden=getComputedStyle(b).scrollbarWidth==='none'; b.scrollTop=0; await pause(300); return {down, mid, room, bar_hidden};"})
    if page and params.get("header"):
        # 冻结表头（只在手机布局出这一项）：勾上 → 页面下滚表头停在页头下沿、表头区域里取不到下方行的字、中段横滑冻结列头仍在左边缘；
        # 再取消 → 表头随页面滚走
        out += [
            # 勾上：列表区成为唯一的滚动区（页面不滚），表头原生钉在列表区顶上；滚到底分页栏仍在屏内
            {"name": "冻结表头", "shot": True, "file": "8-header", "js": LIB + "await slide('start'); await page_down(0);"
             "const picked=await pick(names=>names.slice(0,1),1,true); const b=box(); b.scrollTop=0; await pause(300); const rest=head_state();"
             "await long_head(); await slide('mid'); const leak=head_leak(); await slide('start');"
             "b.scrollTop=600; await pause(500); const down=head_state(); await slide('mid');"
             "const mid=head_state(); b.scrollTop=b.scrollHeight; await pause(400); const bottom=head_state(); b.scrollTop=0; await slide('start');"
             "return {...check(), picked, rest, down, mid, bottom, leak};"},
            {"name": "取消冻结表头", "js": LIB + "await page_down(0); const picked=await pick(names=>names.slice(0,1),1,false);"
             "await page_down(600); const h=head_box().getBoundingClientRect(); const down={top:Math.round(h.top), bar:Math.round(bar_bottom()), own:Math.max(0,box().scrollHeight-box().clientHeight)};"
             "await page_down(0); return {picked, down};"},
        ]
    out += [
        {"name": "375 宽", "width": 375, "shot": True, "file": "6-375", "js": LIB + "await pause(1200); await idle();" + again + "await slide('end'); return check();"},
        {"name": "412 宽", "width": 412, "shot": True, "file": "7-412", "js": LIB + "await pause(1200); await idle();" + again + "await slide('end'); return check();"},
    ]
    if page:
        # 横屏（电脑宽度）进列表再转回竖屏（12-02 三星：手机的冻结列与冻结表头都不生效、「选择列」全不勾，点「保存」把手机那份存成全不勾）。
        # 先在手机宽度存一份（冻结第一列 + 表头），再按电脑宽度重新进页面、转回手机宽度：应换回手机那份；原样保存后、再进一次都还在。
        # 只在手机格（带触屏模拟）里做，电脑格这几步直接返回
        out += [
            {"name": "转屏前手机设置", "js": LIB + "if(!frappe.is_mobile()) return {skipped:'desktop'}; await slide('start'); const picked=await pick(names=>names.slice(0,1),1,true); return {picked, ...column_state()};"},
            {"name": "横屏进列表", "width": 900, "wait_ms": 1500, "js": "if(!navigator.maxTouchPoints) return 0; setTimeout(()=>location.reload(),100); return 1;"},
            {"name": "横屏", "js": LIB + "await wait_rows(); return column_state();"},
            {"name": "转回竖屏", "width": 412, "shot": True, "file": "9-rotated", "js": LIB + "if(!navigator.maxTouchPoints) return {skipped:'desktop'}; await pause(1500); await idle(); await wait_rows();"
             "const turned=column_state(); const dialog=await pick_same(); return {turned, dialog, saved:column_state()};"},
            {"name": "竖屏再进", "wait_ms": 1500, "js": "if(!navigator.maxTouchPoints) return 0; setTimeout(()=>location.reload(),100); return 1;"},
            {"name": "竖屏再进后", "js": LIB + "await wait_rows(); return column_state();"},
            # 不重进页面、只改窗口宽度（电脑窗口拖窄拖宽、分屏）两个方向：电脑宽度冻两列存下 → 拖窄回手机那份、原样保存 → 再拖宽回电脑那份
            {"name": "拖宽", "width": 900, "js": LIB + "if(!navigator.maxTouchPoints) return {skipped:'desktop'}; await settle();"
             "const wide=column_state(); const picked=await pick(names=>names.slice(0,2),2); return {wide, picked, saved:column_state()};"},
            {"name": "拖窄", "width": 412, "js": LIB + "if(!navigator.maxTouchPoints) return {skipped:'desktop'}; await settle();"
             "const narrow=column_state(); const dialog=await pick_same(); return {narrow, dialog, saved:column_state()};"},
            {"name": "再拖宽", "width": 900, "js": LIB + "if(!navigator.maxTouchPoints) return {skipped:'desktop'}; await settle(); return column_state();"},
            # 选列对话框开着时换宽度：手机宽度打开、取消「表头」，拖宽后点保存 → 存进手机那份，电脑那份与此刻的表不动
            {"name": "弹窗开着-打开", "width": 412, "js": LIB + "if(!navigator.maxTouchPoints) return {skipped:'desktop'}; await settle(); return await pick_open(false);"},
            {"name": "弹窗开着-拖宽保存", "width": 900, "js": LIB + "if(!navigator.maxTouchPoints) return {skipped:'desktop'}; await pause(1500); await save_open(); await settle(); return column_state();"},
            {"name": "弹窗开着-拖窄", "width": 412, "js": LIB + "if(!navigator.maxTouchPoints) return {skipped:'desktop'}; await settle(); return column_state();"},
        ]
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    start = by.get("最左") or {}
    mobile = bool(start.get("mobile"))
    looked = [name for name in ("最左", "中间", "最右", "悬停", "改冻结列", "复原冻结", "375 宽", "412 宽") if name in by]
    if not mobile:
        looked = [name for name in looked if name not in ("375 宽", "412 宽")]  # 电脑宽度不换宽
    kinds = set(start.get("seeded") or start.get("kinds") or [])
    # 漏字的两种行（冻结列比别的列矮 / 高）一定要有；造了数据的页三种都要有（换长字的页不一定有一样高的行）
    need = {"frozen_short", "frozen_tall"} | (set() if params.get("inject") or params.get("no_even") else {"even"})
    refrozen = by.get("改冻结列") or {}
    cases = [
        {"case": "数据有高矮不一的行：冻结列比别的列矮、比别的列高（造了数据的页另有一样高的行；手机宽度）", "seen": sorted(k for k in kinds if k),
         "ok": not mobile or need <= kinds},
        {"case": "表头与各行都有冻结格", "seen": {"cells": start.get("cells"), "frozen": start.get("frozen")},
         "ok": bool(start.get("frozen")) and (start.get("cells") or 0) >= 2 if mobile else True},
    ]
    for name in looked:
        value = by.get(name) or {}
        cases.append({"case": f"{name}：冻结格盖满整行、点得到自己、底色不透明、字不出格、滑开后停在贴边位置、列头不压第一行"
                      + ("、悬停行冻结格同整行底色" if name == "悬停" else ""),
                      "seen": {k: value.get(k) for k in ("problems", "scroll", "width", "frozen", "head_gap", "error", "picked")},
                      "ok": not value.get("error") and not value.get("problems") and ((value.get("cells") or 0) > 0 or (mobile and name == "改冻结列"))
                      if (mobile or name in ("改冻结列", "复原冻结") or value.get("frozen")) else not value.get("error")})
    if mobile and not params.get("open"):
        cases.append({"case": "手机上整页列表的结果区不自带纵向滚动（随内容长、跟页面一起滚；表头不压第一行、没有内层滚动条）",
                      "seen": {name: (by.get(name) or {}).get("inner_scroll") for name in looked},
                      "ok": all((by.get(name) or {}).get("inner_scroll") is not None and by[name]["inner_scroll"] <= 1 for name in looked)})
    if "弹窗表头" in by:
        v = by.get("弹窗表头") or {}
        down, mid = v.get("down") or {}, v.get("mid") or {}
        cases.append({"case": "弹窗里的列表手机上默认冻结表头：列表区下滚表头原生停在列表区顶上、表头区域里取不到下方行的字、中段横滑冻结列头仍在左边缘",
                      "seen": v,
                      "ok": down.get("scroll", 0) > 0 and all(abs((st.get("top") or 0) - (st.get("bar") or 0)) <= 1 and not st.get("leaks") for st in (down, mid))
                      and mid.get("frozen_left") is not None and abs(mid["frozen_left"]) <= 2})
        room = v.get("room") or {}
        cases.append({"case": "弹窗里的列表：看不到列表区自己的滚动条；能上下滚的距离正好是内容比列表区高出的那一截（不多出一截）",
                      "seen": {"room": room, "bar_hidden": v.get("bar_hidden")},
                      "ok": bool(v.get("bar_hidden")) and abs((room.get("own") or 0) - max(0, (room.get("content") or 0) - (room.get("client") or 0))) <= 2})
    if "冻结表头" in by and not mobile:
        cases.append({"case": "电脑宽度：选择列里不出「表头」这一项、组标题照旧「冻结」", "seen": (by.get("冻结表头") or {}).get("picked"),
                      "ok": not ((by.get("冻结表头") or {}).get("picked") or {}).get("has_header")
                      and ((by.get("冻结表头") or {}).get("picked") or {}).get("title") == "冻结"})
    if "冻结表头" in by and mobile:
        on, off = by.get("冻结表头") or {}, by.get("取消冻结表头") or {}
        down, mid = on.get("down") or {}, on.get("mid") or {}
        bottom, rest = on.get("bottom") or {}, on.get("rest") or {}
        cases.append({"case": "冻结表头勾上后上午两处不回来：列表区滚动为 0 时第一行完整露在表头下面（不被压），看不到列表区自己的滚动条",
                      "seen": {"rest": rest, "down": down},
                      "ok": rest.get("first_gap") is not None and rest["first_gap"] >= -0.5 and all(st.get("bar_hidden") for st in (rest, down))})
        cases.append({"case": "冻结表头：选择列「冻结表头与列」组第一项「表头」；勾上后列表区是唯一的滚动区（页面不滚），列表区里下滚表头原生停在顶上、"
                              "表头区域里取不到下方行的字、中段横滑冻结列头仍在左边缘、滚到底分页栏仍在屏内",
                      "seen": {"picked": on.get("picked"), "down": down, "mid": mid, "bottom": bottom},
                      "ok": bool((on.get("picked") or {}).get("has_header")) and (on.get("picked") or {}).get("title") == "冻结表头与列"
                      and down.get("scroll", 0) > 0 and (down.get("page_room") or 0) <= 1
                      and all(abs((st.get("top") or 0) - (st.get("bar") or 0)) <= 1 and not st.get("leaks") for st in (down, mid))
                      and mid.get("frozen_left") is not None and abs(mid["frozen_left"]) <= 2
                      and bottom.get("paging_bottom") is not None and bottom["paging_bottom"] <= bottom.get("inner", 0)})
        cases.append({"case": "取消冻结表头：回到随页面滚（结果区不自带纵向滚动、表头随页面滚走）", "seen": off.get("down"),
                      "ok": (off.get("down") or {}).get("own", 99) <= 1 and (off.get("down") or {}).get("top", 0) < (off.get("down") or {}).get("bar", 0) - 5})
    if mobile and "长表头" in by:
        v = by.get("长表头") or {}
        leak = v.get("leak") or {}
        cases.append({"case": "折行的长列头（泰文，勾冻结表头前）：列头折成多行、表头那行随字长高，各列头的字不从表头上下伸出，冻结列头格那一竖条里取不到别的列头",
                      "seen": {"col": v.get("long_head"), "leak": leak, "problems": v.get("problems")},
                      "ok": bool(v.get("long_head")) and (leak.get("lines") or 0) >= 2 and not leak.get("out") and not leak.get("leaks")
                      and not leak.get("error") and not v.get("problems")})
    if mobile and "冻结表头" in by:
        leak = (by.get("冻结表头") or {}).get("leak") or {}
        cases.append({"case": "折行的长列头（勾了冻结表头、列表区自滚）：同上，字不出表头、冻结列头格那一竖条里取不到别的列头",
                      "seen": leak, "ok": (leak.get("lines") or 0) >= 2 and not leak.get("out") and not leak.get("leaks") and not leak.get("error")})
    if mobile and "转回竖屏" in by:
        before, wide = by.get("转屏前手机设置") or {}, by.get("横屏") or {}
        turned = (by.get("转回竖屏") or {}).get("turned") or {}
        dialog = (by.get("转回竖屏") or {}).get("dialog") or {}
        saved = (by.get("转回竖屏") or {}).get("saved") or {}
        again = by.get("竖屏再进后") or {}
        want = (before.get("frozen") or [])[:1]
        header = bool((before.get("picked") or {}).get("has_header"))
        cases.append({"case": "横屏（电脑宽度）进列表再转回竖屏：换回手机那份设置（冻结第一列、冻结表头），「选择列」照样勾着，原样保存后、再进一次都还在",
                      "seen": {"before": before, "wide": wide, "turned": turned, "dialog": dialog, "saved": saved, "again": again},
                      "ok": bool(want) and before.get("own") == header and wide.get("mobile") is False
                      and all(st.get("mobile") and st.get("frozen") == want and st.get("own") == header for st in (turned, saved, again))
                      and want[0] in (dialog.get("frozen") or []) and (("__pearnly_header__" in (dialog.get("frozen") or [])) == header)})
    if mobile and "拖宽" in by:
        wide, narrow, wide2 = by.get("拖宽") or {}, by.get("拖窄") or {}, by.get("再拖宽") or {}
        two = ((wide.get("picked") or {}).get("got") or [])
        want = ((by.get("竖屏再进后") or {}).get("frozen") or [])[:1]
        header = bool(((by.get("转屏前手机设置") or {}).get("picked") or {}).get("has_header"))
        n0, n1 = narrow.get("narrow") or {}, narrow.get("saved") or {}
        cases.append({"case": "不重进页面改窗口宽度：电脑宽度冻两列存下 → 拖窄换回手机那份（冻结第一列、冻结表头）、原样保存不丢 → 再拖宽回到电脑那份（两列、不自滚）",
                      "seen": {"wide": wide, "narrow": narrow, "wide2": wide2},
                      "ok": len(two) == 2 and (wide.get("wide") or {}).get("mobile") is False and (wide.get("saved") or {}).get("frozen") == two
                      and all(st.get("mobile") and st.get("frozen") == want and st.get("own") == header for st in (n0, n1))
                      and wide2.get("mobile") is False and wide2.get("frozen") == two and wide2.get("own") is False})
        opened, after, back = by.get("弹窗开着-打开") or {}, by.get("弹窗开着-拖宽保存") or {}, by.get("弹窗开着-拖窄") or {}
        cases.append({"case": "选列对话框开着时换宽度：手机宽度打开、取消表头，拖宽后保存 → 电脑那份不变（两列、不自滚），拖窄回手机那份：冻结第一列、表头已取消",
                      "seen": {"opened": opened, "after": after, "back": back},
                      "ok": opened.get("header") is False and not opened.get("error") and after.get("mobile") is False and after.get("frozen") == two
                      and after.get("own") is False and back.get("mobile") is True and back.get("frozen") == want and back.get("own") is False})
    if "改冻结列" in by:
        picked = refrozen.get("picked") or {}
        cases.append({"case": "选择列改冻结：手机上名称不冻时后面的列勾不上（冻结只能从第一列起连着）、电脑名称加第二列一起冻",
                      "seen": {"picked": picked, "frozen": refrozen.get("frozen")},
                      "ok": (picked.get("got") == [] and refrozen.get("frozen") == []) if mobile
                      else (len(picked.get("got") or []) == 2 and refrozen.get("frozen") == picked.get("got"))})
    return cases


def verify(lab, manifest, params, camera_code=None):
    return []


def cleanup(lab, manifest, params):
    reset_columns(lab, manifest, params)
