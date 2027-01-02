"""导出弹窗流程共用的页面片段（不是流程，不登记）：打开弹窗、读每一格、改条件、要文件（当场给的与后台做的都拿到内容）。

弹窗是共用外壳 `pearnly_core/public/desk/export-dialog.js`。接 `erp_lib.JS` 之后用。
"""
from __future__ import annotations

from desk_list import ACTION, CAPTURE_EXPORTS

DIALOG = ACTION + CAPTURE_EXPORTS + r"""
const shown_dialog=()=>until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog,10000);
const values=d=>Object.fromEntries(Object.values(d.fields_dict).filter(f=>f.df.fieldname&&f.get_value&&!/Break|HTML/.test(f.df.fieldtype)).map(f=>[f.df.fieldname,f.get_value()??'']));
// 标签、选项里露出词条键名（没进翻译表）就报错
const labels=d=>{const out=d.fields.filter(f=>f.label).map(f=>f.label);
  const said=[...out,...d.fields.flatMap(f=>(Array.isArray(f.options)?f.options:[]).map(o=>String(o.label??o)))];
  const raw=said.filter(s=>/^[a-z_]+(\.[A-Za-z_]+)+$/.test(s)); if(raw.length) throw new Error('raw text keys: '+raw.join(', ')); return out;};
const words=(d,f)=>(d.fields_dict[f]?.df.options||[]).map(o=>o.label??o);
const change=async(d,wanted)=>{for(const [f,v] of Object.entries(wanted)){await d.set_value(f,v);} await sleep(500); await idle();};
// 点「导出」：当场给的从响应里拿（`__exports`），后台做的接住页面自动点的下载地址再取回来；一条都没有时回弹窗里那句
const file=async(d,wait=90000)=>{const real=HTMLAnchorElement.prototype.click; let href=''; const before=window.__exports.length;
  HTMLAnchorElement.prototype.click=function(){if(/exports\.api\.download/.test(this.href)){href=this.href;return;}return real.apply(this,arguments);};
  const reply=()=>window.__exports[before], made=()=>reply()&&!/json/.test(reply().type);
  try{d.get_primary_btn().click(); await until(()=>reply(),20000); if(!reply()) return {open:d.display,error:'nothing was sent'};
    await until(()=>made()||href||(reply()&&(reply().status!==200||atob(reply().b64).includes('export_empty'))),wait); await sleep(500);}
  finally{HTMLAnchorElement.prototype.click=real;}
  const out={status:reply()?.status,method:reply()?.method,url:reply()?.url,open:d.display};
  if(made()) return {...out,b64:reply().b64};
  if(!href) return {...out,said:all('.modal.show .alert').map(e=>e.textContent.trim()).join(' ')};
  const r=await fetch(href,{credentials:'same-origin'}),b=new Uint8Array(await r.arrayBuffer()); let s='';
  for(let i=0;i<b.length;i+=8192)s+=String.fromCharCode.apply(null,b.subarray(i,i+8192));
  return {...out,background:true,status:r.status,b64:btoa(s)};};
const go=async(route,...rest)=>{if(window.cur_dialog?.display) cur_dialog.hide(); frappe.set_route(route,...rest);
  await until(()=>frappe.get_route()[0]===route&&pageOf(route)&&all('.page-head .page-title')[0],25000); await sleep(800); await idle();};
const open=async label=>{const via=await action(label); const d=via&&await shown_dialog(); await sleep(700); return d;};
const wide=()=>document.documentElement.scrollWidth<=window.innerWidth+1;
"""


def stock_lines(seen) -> list:
    """库存导出的各行（不含表头），列同 `inventory.api.EXPORT_COLUMNS`：带图的前两列（物料图片、库存卡）拿掉，行尾的空格子补齐。"""
    import base64

    from erp_collection_slips import _grid

    if not seen.get("b64"):
        return []
    (rows,) = _grid(base64.b64decode(seen["b64"])).values()
    first = 2 if rows[0][:2] == ["物料图片", "库存卡"] else 0
    return [(row[first:] + [""] * 11)[:11] for row in rows[1:]]
