"""网页选择弹窗长选项的页面脚本（ERP Express 弹窗与 Cowork 提交弹窗两条流程共用）：真的往输入框打字、读下拉里画出来的各行、点一行选上。

``field()`` 由各流程给（弹窗里那一题的控件）。``expire()``：下一次向服务端取选项时回「过期」一次（弹窗开着放久了、缓存被清的样子），
之后照常；``pages`` 记着取选项的次数。
"""
import json

PAGES = "pearnly_core.write_precheck.choice_pages.options"

JS = """
const pause=ms=>new Promise(r=>setTimeout(r,ms));
if(!window.__pages){ window.__pages={asked:[], expire:0, calls:[]}; const real=frappe.call;
  frappe.call=function(o,...rest){ const method=String((o&&o.method)||o||''); window.__pages.calls.push(method);
    if(method===""" + json.dumps(PAGES) + """){ window.__pages.asked.push((o.args||{}).txt||'');
      if(window.__pages.expire>0){ window.__pages.expire--; return Promise.resolve({message:{expired:true}}); } }
    return real.call(this,o,...rest); }; }
const shown=()=>[...(field()?.$wrapper[0].querySelectorAll('.awesomplete ul li')||[])].filter(li=>li.getClientRects().length).map(li=>(li.innerText||'').trim());
const typeIn=async t=>{ const f=field(); const before=window.__pages.asked.length; f.$input.trigger('blur'); f.$input[0].blur(); await pause(100);
  f.$input[0].focus(); f.$input.val(t); f.$input[0].dispatchEvent(new Event('input',{bubbles:true}));
  for(let k=0;k<60;k++){ await pause(200); if(window.__pages.asked.length>before&&!$.active&&shown().length) break; } await pause(400); return shown(); };
// 打完字、服务端那一页还没回来就看下拉：只该是和所打的字对得上的（这时回车会选中第一项）
const tooSoon=async t=>{ const f=field(); f.$input[0].blur(); await pause(100); f.$input[0].focus(); f.$input.val(''); f.$input[0].dispatchEvent(new Event('input',{bubbles:true}));
  for(let k=0;k<60&&shown().length<10;k++) await pause(200); f.$input.val(t); f.$input[0].dispatchEvent(new Event('input',{bubbles:true}));
  return {rows:shown(), pending:$.active}; };
const pick=async text=>{ const f=field(); const at=shown().findIndex(row=>row.includes(text)); if(at<0) return {picked:false};
  f.awesomplete.goto(at); f.awesomplete.select(); await pause(300); f.$input[0].blur(); await pause(400);
  return {picked:true, value:f.get_value(), text:f.$input.val()}; };
"""
