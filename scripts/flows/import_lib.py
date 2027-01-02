"""大表后台导入的流程共用：把文件放进原生上传框、记下原生进度条报过的数（01-02，`pearnly_core.desk.sheet_import` + `p.import_progress`）。"""
from __future__ import annotations

from erp_lib import js_value

# 记进度条：每次 [做到, 总数]；等它真的报过数、再等它收起
BARS = """
const bars=[]; if(!window.__native_progress) window.__native_progress=frappe.show_progress;
frappe.show_progress=function(title,count,total){bars.push([count,total]); return window.__native_progress.apply(this,arguments);};
"""


def put_file(content: str, name: str) -> str:
    """点开原生上传框之后：放进这份文件（base64）并点它的上传。要先 ``const up=…`` 之前没有同名变量。"""
    return f"""
const up=await until(()=>[...document.querySelectorAll('.modal.show')].find(m=>m.querySelector('input[type=file]')), 15000);
if(!up) return {{error:'no uploader'}};
const raw=atob({js_value(content)}), bytes=new Uint8Array(raw.length); for(let i=0;i<raw.length;i++) bytes[i]=raw.charCodeAt(i);
const box=up.querySelector('input[type=file]'), dt=new DataTransfer();
dt.items.add(new File([bytes],{js_value(name)},{{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}}));
box.files=dt.files; box.dispatchEvent(new Event('change',{{bubbles:true}})); await sleep(600);
const send=await until(()=>[...up.querySelectorAll('.modal-footer .btn-primary')].find(b=>b.offsetParent&&!b.disabled), 10000);
if(!send) return {{error:'no upload button'}}; send.click();
"""


def real(bars, total) -> bool:
    """进度条出来过，总数是表里的行数，做到的数只增不减、不超过总数。"""
    counts = [done for done, _total in bars or []]
    return bool(counts) and all(seen == total for _done, seen in bars) and counts == sorted(counts) and 0 <= counts[0] and counts[-1] <= total
