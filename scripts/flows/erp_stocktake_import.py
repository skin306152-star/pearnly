"""流程用例：ERP 盘点「上传导入」与录入框打字找物料（12-31 线上：883 行等了 68 秒；打字下拉空、回车却认到）。

库管新建盘点、选「上传导入」（不出选仓）、上传一张 130 行的表（超过当场进的行数，走后台；仓库一栏写的是系统里没有的叫法）：页面有原生进度条，做完打开这份盘点，行数与库里一致；
上传的表就是账本（用户 12-31）：仓名、账面照表里写的，差异 = 实盘 − 表里的账面，不生成调整单。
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
frappe.get_doc({{"doctype": "ERP Product", "product_name": "TWICE {tag}", "code": "P2-{tag}", "internal_code": "TW-{tag}",
                "unit": "BOX", "base_unit": "BOX", "is_active": 1, "express_company": {company(manifest)!r}}}).insert(ignore_permissions=True)
frappe.set_user({USER!r})
rows = [{{"barcode": f"IMP{tag}{{i:04d}}", "product_name": f"import {tag} {{i}}", "unit": "PCS", "book_qty": 23,
         "counted_qty": 3 if i % 2 else None, "warehouse": "WH-{tag}"}} for i in range({ROWS})]
rows += [{{"internal_code": "TW-{tag}", "product_name": "Theirs {tag}", "unit": "PCS", "book_qty": 10, "warehouse": place}} for place in ("Shed A", "Shed B")]
content = workbook.build_bytes([field for field, _key in workbook.FIELD_LABELS], rows)
kept = frappe.get_doc({{"doctype": "File", "file_name": "count-{tag}.xlsx", "is_private": 1, "content": content}}).insert(ignore_permissions=True)
frappe.db.commit()
print(json.dumps({{"file_url": kept.file_url, "outside": outside.name, "outside_code": outside.internal_code}}))
""")
    return {**out, "twice": f"TW-{tag}", "warehouse": wh["name"], "place": f"WH-{tag}", "title": f"flow import {tag}", "cases": []}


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
await d.set_value('title', {js_value(params['title'])}); await d.set_value('mode', t('stock.count.modeImport')); await sleep(400);
const asks=!!d.fields_dict.warehouse.$wrapper[0].offsetParent; d.fields_dict.pick.$input.click(); await until(()=>d.get_value('file_name'), 5000); frappe.ui.FileUploader=Native;
d.get_primary_btn().click();
const opened=await until(()=>frappe.get_route()[1], 60000); await idle(); await sleep(500);
frappe.show_progress=native;
const cells=()=>all('.dt-row .dt-cell__content').map(e=>e.innerText.trim());
const named=await until(()=>cells().includes({js_value(params['place'])}), 15000), booked=cells().includes('23'), short=cells().includes('-20');
return {{via, asks, opened:!!opened, named:!!named, booked, short, count:frappe.get_route()[1], bars, left:!!document.querySelector('.modal.show .progress-bar'), msg:msg()}};"""},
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
        {"name": "一件货两个仓名", "js": JS + ACTION + f"""
const t=await frappe.pearnly.texts('stock.'); await sleep(600);
const via=await action(t('stock.count.start')); if(!via) return {{error:'no start button'}};
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.code&&cur_dialog, 15000);
if(!d) return {{error:'no entry dialog'}}; await idle(); await sleep(600);
const code=d.fields_dict.code; code.$input.trigger('focus'); code.$input.val({js_value(params['twice'])});
code.input.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true,cancelable:true}}));
await until(()=>d.get_value('product_name'), 8000); await idle(); await sleep(300);
const picked=d.get_value('source_row')||'', warehouse=!!d.fields_dict.warehouse.$wrapper[0].offsetParent;
const rows=d.fields_dict.source_row.df.options.filter(o=>o.value), options=rows.map(o=>o.label), second=rows.find(o=>o.label.startsWith('Shed B')).value;
await d.set_value('source_row', second); await idle(); await sleep(300);
const name=d.get_value('product_name'), unit=d.get_value('unit'); d.fields_dict.qty.$input.val('4').trigger('change'); await sleep(200);
d.get_primary_btn().click(); await until(()=>d.fields_dict.entry_section.df.hidden, 10000); await idle(); d.hide();
return {{via, picked, warehouse, options, name, unit, msg:msg()}};"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    made, typed, twice = by.get("上传导入", {}), by.get("打字找物料", {}), by.get("一件货两个仓名", {})
    bars = made.get("bars") or []
    return [
        {"case": "no warehouse is asked for; the uploaded sheet goes in behind a progress bar with real numbers, then the count opens", "seen": made,
         "ok": made.get("asks") is False and made.get("opened") is True and bool(bars) and all(total == ROWS + 2 and 0 <= done <= ROWS + 2 for done, total in bars)
         and made.get("left") is False and not made.get("msg")},
        {"case": "the count shows the sheet's own warehouse name and book, and the difference is against that book", "seen": made,
         "ok": made.get("named") is True and made.get("booked") is True and made.get("short") is True},
        {"case": "typing alone lists an item that is not in this count nor in stock here, and tapping it opens the entry", "seen": typed,
         "ok": len(typed.get("listed") or []) == 1 and typed.get("inside") is True
         and str(typed.get("name") or "").startswith("OUTSIDE SEAL") and not typed.get("msg")},
        {"case": "an item the sheet lists in two places waits for the person to say which, and shows the sheet's own name and unit", "seen": twice,
         "ok": twice.get("picked") == "" and twice.get("warehouse") is False and [o.split(" · ")[0] for o in twice.get("options") or []] == ["Shed A", "Shed B"]
         and str(twice.get("name") or "").startswith("Theirs") and twice.get("unit") == "PCS" and not twice.get("msg")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
row = frappe.db.get_value("ERP Stock Count", {{"title": {params['title']!r}}}, ["name", "item_total", "counted_total", "difference_total"], as_dict=True)
places = frappe.get_all("ERP Stock Count Item", filters={{"count": row.name}}, fields=["sheet_warehouse", "book_qty", "counted", "difference"], limit_page_length=0)
entries = frappe.get_all("ERP Stock Count Entry", filters={{"count": row.name}}, fields=["qty", "source", "counted_by"], limit_page_length=0)
from pearnly_erp_portal.inventory import count as counts
frappe.set_user({USER!r})
counts.close_count(row.name)
try:
    counts.adjustment_draft(row.name); refused = False
except frappe.ValidationError:
    refused = True
frappe.db.rollback()
twice = frappe.get_all("ERP Stock Count Item", filters={{"count": row.name, "sheet_warehouse": ["like", "Shed%"]}}, fields=["sheet_warehouse", "book_qty", "counted", "counted_qty", "difference"], order_by="sheet_warehouse asc", limit_page_length=0)
print(json.dumps({{**row, "twice": [[i.sheet_warehouse, i.book_qty, i.counted, i.counted_qty, i.difference] for i in twice], "entries": len(entries), "places": sorted({{(i.sheet_warehouse, i.book_qty, i.counted, i.difference) for i in places if not i.sheet_warehouse.startswith("Shed")}}), "refused": refused, "kinds": sorted({{(e.qty, e.source, e.counted_by) for e in entries}})}}, default=str))
""")
    half = ROWS // 2
    return [{"case": "every row and every counted number of the sheet is saved once, and looking an item up saves nothing", "saved": got,
             "ok": [got["item_total"], got["counted_total"], got["difference_total"], got["entries"]] == [ROWS + 2, half + 1, half + 1, half + 1]
             and got["kinds"] == [[3.0, "Import", USER], [4.0, "Desk", USER]]},
            {"case": "the count of an item in two places went to the place that was picked", "saved": got["twice"],
             "ok": got["twice"] == [["Shed A", 10.0, 0, 0.0, 0.0], ["Shed B", 10.0, 1, 4.0, -6.0]]},
            {"case": "warehouse name and book are the sheet's, the difference is against it, and no stock adjustment can be made from it",
             "saved": got["places"], "ok": got["places"] == [[params["place"], 23.0, 0, 0.0], [params["place"], 23.0, 1, -20.0]]
             and got["refused"] is True}]
