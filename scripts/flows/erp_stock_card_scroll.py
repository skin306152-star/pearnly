"""流程用例：收发存二级明细页（自写的两层表头表）在手机上看全（11-30 手机表格第二步 B）。

准备同 erp.stock-card（这件这个仓没有结存先入库 5 件）。打开 `pearnly-stock-card/<物料>/<仓>`：表格外有原生横滑容器
（`.table-responsive`），手机上 11 列放不下时容器自己左右滑、页面不横滑，表头两行与合计行都在；电脑宽度表格照旧铺满、不出横滑。
"""
from __future__ import annotations

import json

import erp_stock_card as card
from erp_lib import JS

TITLE = "收发存二级明细手机上看全：表格外层原生横滑、页面不横滑"


def prepare(lab, manifest):
    return card.prepare(lab, manifest)


def steps(params, camera_code=None):
    product, warehouse = json.dumps(params["product"]), json.dumps(params["warehouse"])
    return [{"name": "收发存明细", "shot": True, "file": "1-open", "js": JS + f"""
frappe.set_route('pearnly-stock-card', {product}, {warehouse});
const page=await until(()=>pageOf('pearnly-stock-card')&&pageOf('pearnly-stock-card').querySelector('[data-fieldname="movements"] table')&&pageOf('pearnly-stock-card'),20000);
if(!page) return {{error:'page did not open'}};
await sleep(800); await idle();
const box=page.querySelector('[data-fieldname="movements"] .table-responsive'); const table=box&&box.querySelector('table');
const before={{width: box?box.scrollWidth:0, client: box?box.clientWidth:0}};
if(box){{ box.scrollLeft=box.scrollWidth; box.dispatchEvent(new Event('scroll')); }} await sleep(300);
return {{mobile: Boolean(frappe.is_mobile?.()), wrapped: Boolean(table), scroll: {{...before, left: box?Math.round(box.scrollLeft):0}},
         heads: table?table.querySelectorAll('thead tr').length:0, cols: table?table.querySelectorAll('thead tr:last-child th').length:0,
         foot: table?table.querySelectorAll('tfoot tr').length:0, page_overflow: document.scrollingElement.scrollWidth-window.innerWidth}};
"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "收发存明细"), {})
    scroll = seen.get("scroll") or {}
    phone = bool(seen.get("mobile"))
    return [
        {"case": "收发存明细表包在原生横滑容器里、两行表头 11 列与合计行都在", "seen": seen,
         "ok": bool(seen.get("wrapped")) and seen.get("heads") == 2 and seen.get("cols") == 11 and seen.get("foot") == 1},
        {"case": "页面本身不横滑", "seen": seen.get("page_overflow"), "ok": (seen.get("page_overflow") or 0) <= 1},
        {"case": "手机上放不下时表格自己左右滑；电脑上铺满不出横滑" if phone else "电脑上表格铺满、不出横滑", "seen": scroll,
         "ok": (scroll.get("width", 0) <= scroll.get("client", 0) + 1 or scroll.get("left", 0) > 0) if phone
         else scroll.get("width", 0) <= scroll.get("client", 0) + 1},
    ]


def verify(lab, manifest, params, camera_code=None):
    return []
