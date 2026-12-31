"""流程用例：ERP 盘点「上传导入」与录入框打字找物料（12-31 线上：883 行等了 68 秒；打字下拉空、回车却认到）。

库管新建盘点、上传一张 130 行的表（超过当场进的行数，走后台；仓库一栏写的是系统里没有的叫法，用弹窗选的仓）：页面有原生进度条，做完打开这份盘点，行数与库里一致；
账面是系统库存，表里写的账面数单独一列（用户 12-31）。
再点「开始盘点」：打一件**不在这份盘点、这个仓也没有库存**的物料的编码，不按回车，下拉里就要有它；点它直接进录入。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, company, js_value, warehouses  # noqa: E402

TITLE = "ERP 盘点：上传导入（后台进度）、录入框打字就出全部物料"
USER = "stock@erp.regression"
ROWS = 130


def prepare(lab, manifest):
    wh, tag = warehouses(manifest)[0], uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import workbook
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression")
companies.set_active_company({company(manifest)!r})
outside = frappe.get_doc({{"doctype": "ERP Product", "product_name": "OUTSIDE SEAL {tag}", "code": "P-{tag}", "internal_code": "16-{tag}-04",
                          "unit": "PCS", "base_unit": "PCS", "is_active": 1, "express_company": {company(manifest)!r}}}).insert(ignore_permissions=True)
frappe.set_user({USER!r})
rows = [{{"barcode": f"IMP{tag}{{i:04d}}", "product_name": f"import {tag} {{i}}", "unit": "PCS", "book_qty": 23,
         "counted_qty": 3 if i % 2 else None, "warehouse": "WH-{tag}"}} for i in range({ROWS})]
content = workbook.build_bytes([field for field, _key in workbook.FIELD_LABELS], rows)
kept = frappe.get_doc({{"doctype": "File", "file_name": "count-{tag}.xlsx", "is_private": 1, "content": content}}).insert(ignore_permissions=True)
frappe.db.commit()
print(json.dumps({{"file_url": kept.file_url, "outside": outside.name, "outside_code": outside.internal_code}}))
""")
    return {**out, "warehouse": wh["name"], "title": f"flow import {tag}", "cases": []}


def steps(params, camera_code=None):
    return [
        {"name": "上传导入", "js": JS + ACTION + f"""
const t=await frappe.pearnly.texts('stock.');
await until(()=>pageOf('pearnly-stock-count')&&frappe.get_route().length===1&&document.querySelector('.result, .no-result'), 25000); await idle();
const bars=[]; const native=frappe.show_progress; frappe.show_progress=function(title,count,total){{bars.push([count,total]); return native.apply(this,arguments);}};
const Native=frappe.ui.FileUploader; frappe.ui.FileUploader=class{{constructor(o){{setTimeout(()=>o.on_success({{file_url:{js_value(params['file_url'])},file_name:'count.xlsx'}}),50);}}}};
const via=await action(t('stock.count.new')); if(!via) return {{error:'no new count button'}};
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.title&&cur_dialog, 15000);
if(!d) return {{error:'no new count dialog'}}; await idle(); await sleep(500);
await d.set_value('title', {js_value(params['title'])}); await d.set_value('mode', t('stock.count.modeImport')); await d.set_value('warehouse', {js_value(params['warehouse'])});
await sleep(400); d.fields_dict.pick.$input.click(); await until(()=>d.get_value('file_name'), 5000); frappe.ui.FileUploader=Native;
d.get_primary_btn().click();
const opened=await until(()=>frappe.get_route()[1], 60000); await idle(); await sleep(500);
frappe.show_progress=native;
const sheet=await until(()=>all('.dt-cell__content').find(e=>e.innerText.trim()===t('stock.count.sheetBook')), 15000);
const listed=all('.dt-row .dt-cell__content').some(e=>e.innerText.trim()==='23');
return {{via, opened:!!opened, column:!!sheet, listed, count:frappe.get_route()[1], bars, left:!!document.querySelector('.modal.show .progress-bar'), msg:msg()}};"""},
        {"name": "打字找物料", "js": JS + ACTION + f"""
const t=await frappe.pearnly.texts('stock.');
const via=await action(t('stock.count.start')); if(!via) return {{error:'no start button'}};
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.code&&cur_dialog, 15000);
if(!d) return {{error:'no entry dialog'}}; await idle(); await sleep(600);
const code=d.fields_dict.code, shown=()=>[...code.awesomplete.ul.querySelectorAll('[role=option]')].filter(e=>e.offsetParent);
code.$input.trigger('focus'); code.$input.val({js_value(params['outside_code'])}); code.input.dispatchEvent(new Event('input',{{bubbles:true}}));
const found=await until(()=>shown().find(e=>e.innerText.includes({js_value(params['outside_code'])})), 8000);
const listed=shown().map(e=>e.innerText.trim()); if(!found) return {{via, listed}};
const box=found.getBoundingClientRect(), input=code.input.getBoundingClientRect(), inside=box.width>0&&box.left>=0&&box.right<=innerWidth+1&&box.top>=input.top;
found.click(); const name=await until(()=>d.get_value('product_name'), 8000); await idle(); d.hide();
return {{via, listed, inside, name, msg:msg()}};"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    made, typed = by.get("上传导入", {}), by.get("打字找物料", {})
    bars = made.get("bars") or []
    return [
        {"case": "the uploaded sheet goes in behind a progress bar with real numbers, then the count opens", "seen": made,
         "ok": made.get("opened") is True and bool(bars) and all(total == ROWS and 0 <= done <= ROWS for done, total in bars)
         and made.get("left") is False and not made.get("msg")},
        {"case": "the count shows the sheet's own book quantity in a column of its own", "seen": made,
         "ok": made.get("column") is True and made.get("listed") is True},
        {"case": "typing alone lists an item that is not in this count nor in stock here, and tapping it opens the entry", "seen": typed,
         "ok": len(typed.get("listed") or []) == 1 and typed.get("inside") is True
         and str(typed.get("name") or "").startswith("OUTSIDE SEAL") and not typed.get("msg")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
row = frappe.db.get_value("ERP Stock Count", {{"title": {params['title']!r}}}, ["name", "item_total", "counted_total", "difference_total"], as_dict=True)
places = frappe.get_all("ERP Stock Count Item", filters={{"count": row.name}}, fields=["warehouse", "book_qty", "sheet_qty", "sheet_set"], limit_page_length=0)
entries = frappe.get_all("ERP Stock Count Entry", filters={{"count": row.name}}, fields=["qty", "source", "counted_by"], limit_page_length=0)
print(json.dumps({{**row, "entries": len(entries), "places": sorted({{(i.warehouse, i.book_qty, i.sheet_qty, i.sheet_set) for i in places}}), "kinds": sorted({{(e.qty, e.source, e.counted_by) for e in entries}})}}, default=str))
""")
    half = ROWS // 2
    return [{"case": "every row and every counted number of the sheet is saved once, and looking an item up saves nothing", "saved": got,
             "ok": [got["item_total"], got["counted_total"], got["difference_total"], got["entries"]] == [ROWS, half, half, half]
             and got["kinds"] == [[3.0, "Import", USER]]},
            {"case": "a warehouse name the system does not know means the chosen warehouse; the book is the system's, the sheet's is kept beside it",
             "saved": got["places"], "ok": got["places"] == [[params["warehouse"], 0.0, 23.0, 1]]}]
