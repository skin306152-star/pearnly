"""流程用例：库存导出的 Excel 里点一张图 → 打开「库存」页、原生看大图（用户 2027-01-02）。网址里的参数用过就拿掉、不成为列表筛选；关掉后
列表照常。造数与清理同 `erp_stock_export_pictures`。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp_stock_export_pictures as pictures  # noqa: E402
from erp_lib import JS  # noqa: E402

TITLE = "从 Excel 点图 → 库存页看大图"
prepare, cleanup = pictures.prepare, pictures.cleanup


def steps(params, camera_code=None):
    return [{"name": "点图", "shot": True, "js": JS + """
const big=await until(()=>{const i=document.querySelector('.pswp--open .pswp__img');return i&&i.naturalWidth&&i;},30000); const width=big&&big.naturalWidth; await sleep(600);
const query=location.search, left=!!frappe.route_options?.photo; window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
const shut=!!await until(()=>!document.querySelector('.pswp--open'),5000); await idle();
return {width,query,left,shut,route:frappe.get_route_str(),rows:all('.list-row-container .list-row, .dt-row').length,filters:all('.filter-selector .filter-button').map(e=>e.textContent.trim())};"""}]


def judge(params, results, camera_code=None):
    seen = next((row.get("value") or {} for row in results if row.get("step") == "点图"), {})
    return [{"case": "出的是大图；网址参数拿掉、没变成筛选；关掉后库存列表照常", "seen": seen,
             "ok": seen.get("width") == 1024 and seen.get("query") == "" and seen.get("left") is False and seen.get("shut") is True
             and seen.get("route") == "pearnly-inventory" and (seen.get("rows") or 0) > 0}]


def verify(lab, manifest, params, camera_code=None):
    return []
