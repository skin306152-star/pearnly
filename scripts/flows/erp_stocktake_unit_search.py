"""流程用例：按台的公司，盘点录入框里打车架号的一段，不按回车下拉就列出这一台；点它就照扫到这一台记（12-31：回车认得到的下拉都要有）。

公司临时设成「汽车」类型（跑完由运行器还原），建一件按台物料、一台在库的车，开一份盘点。打车架号中间一段 → 下拉只有这一台、带物料名 →
点它：录入弹窗是这件物料、数量固定 1 → 保存；库里这份盘点记的就是这一台。
再记上同车型的另一台，CC 的盘点工具按第一台的车架号「清掉」：只作废这一台，另一台还在、这一行仍算已盘 1；再清一次清了 0 条；
按物料代码清才整件都清（D-292）。上传来的盘点里同车型两台写在两个仓名下（两行）：按车架号清不再问是哪一行，只清它那一行那一台。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, company, js_value, warehouses  # noqa: E402

TITLE = "ERP 盘点：打车架号的一段，下拉列出这一台并记上"


def prepare(lab, manifest):
    co, warehouse, tag = company(manifest), warehouses(manifest)[0]["name"], uuid.uuid4().hex[:8].upper()
    lab.set_fields(manifest["site"], "ERP Company", co, {"company_type": "vehicle"})
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import api, serials
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
frappe.set_user("admin@erp.regression")
companies.set_active_company({co!r})
product = products.create_product(product_name="รถ {tag}", unit="คัน", unit_price=500000, default_cost=400000)["name"]
serials.turn_on(product, kind="vehicle")
units = []
for vin, engine in (("VIN{tag}7K", "ENG{tag}"), ("OTHER{tag[::-1]}8L", "MOTOR{tag[::-1]}")):
    unit = frappe.get_doc({{"doctype": "ERP Serial No", "company": {co!r}, "product": product, "serial_no": vin, "secondary_no": engine,
                           "serial_key": serials.key({co!r}, vin), "serial_tail": serials.tail(vin),
                           "serial_kind": "vehicle", "status": serials.IN_STOCK, "warehouse": {warehouse!r}}})
    unit.flags.serial_service = True
    unit.insert(ignore_permissions=True)
    units.append(unit.name)
made = api.api_create_stock_count(title="flow unit {tag}", warehouse={warehouse!r})
frappe.db.commit()
print(json.dumps({{"product": product, "unit": units[0], "other": units[1], "count": made["name"],
                  "code": frappe.db.get_value("ERP Product", product, "code")}}))
""")
    return {**out, "part": tag, "company": co, "vin": f"VIN{tag}7K", "other_vin": f"OTHER{tag[::-1]}8L", "name": f"รถ {tag}", "cases": []}


def steps(params, camera_code=None):
    return [{"name": "打车架号", "js": JS + ACTION + f"""
const t=await frappe.pearnly.texts('stock.');
await until(()=>frappe.get_route()[1]==={js_value(params['count'])}&&all('.page-head button').length, 25000); await idle(); await sleep(400);
const via=await action(t('stock.count.start')); if(!via) return {{error:'no start button'}};
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.code&&cur_dialog, 15000);
if(!d) return {{error:'no entry dialog'}}; await idle(); await sleep(600);
const code=d.fields_dict.code, shown=()=>[...code.awesomplete.ul.querySelectorAll('[role=option]')].filter(e=>e.offsetParent);
code.$input.trigger('focus'); code.$input.val({js_value(params['part'])}); code.input.dispatchEvent(new Event('input',{{bubbles:true}}));
const found=await until(()=>shown().find(e=>e.innerText.includes({js_value(params['vin'])})), 8000);
const listed=shown().map(e=>e.innerText.trim()); if(!found) return {{via, listed}};
found.click(); const name=await until(()=>d.get_value('product_name'), 8000); await idle(); await sleep(400);
const qty=d.get_value('qty'), fixed=!!d.fields_dict.qty.df.read_only;
d.get_primary_btn().click(); await until(()=>!d.get_value('product_name')||d.fields_dict.scan_section.df.hidden===false||d.fields_dict.scan_section.df.hidden===0, 10000);
await idle(); await sleep(500); d.hide();
return {{via, listed, name, qty, fixed, msg:msg()}};"""}]


def judge(params, results, camera_code=None):
    seen = (results[0].get("value") or {}) if results else {}
    first = (seen.get("listed") or [""])[0]
    return [{"case": "typing part of the chassis number lists the vehicle first, and tapping it opens that vehicle with quantity 1", "seen": seen,
             "ok": params["vin"] in first and params["name"] in first and seen.get("name") == params["name"] and seen.get("qty") == 1
             and seen.get("fixed") is True and not seen.get("msg")}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
print(json.dumps(frappe.get_all("ERP Stock Count Entry", filters={{"count": {params['count']!r}, "voided": 0}}, fields=["serial", "product", "qty"], limit_page_length=5)))
""")
    return [{"case": "the count holds one record, for exactly this vehicle", "saved": got,
             "ok": got == [{"serial": params["unit"], "product": params["product"], "qty": 1.0}]}, *clear_one(lab, manifest, params)]


def clear_one(lab, manifest, params):
    """CC 里说清掉一台车：同车型已盘的另一台不动（D-292）。"""
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import cc_tools, count
frappe.set_user("admin@erp.regression")
live = lambda: [sorted(frappe.get_all("ERP Stock Count Entry", filters={{"count": {params['count']!r}, "voided": 0}}, pluck="serial", limit_page_length=5)),
                [[int(r.counted), float(r.counted_qty)] for r in frappe.get_all("ERP Stock Count Item", filters={{"count": {params['count']!r}, "product": {params['product']!r}}}, fields=["counted", "counted_qty"], limit_page_length=5)]]
clear = lambda code: json.loads(cc_tools.stocktake_count({{"count": {params['count']!r}, "code": code, "recount": True}}))
count.add_entry(count={params['count']!r}, qty=1, serial={params['other']!r}, request_id="d292-" + frappe.generate_hash(length=8))
out = {{"both": live()}}
out["one"], out["after_one"] = clear({params['vin']!r}), live()
out["again"], out["after_again"] = clear({params['vin']!r}), live()
out["all"], out["after_all"] = clear({params['code']!r}), live()
from pearnly_erp_portal.masters import company as companies
companies.set_active_company({params['company']!r})
sheet = count.create_count(title="flow sheet {params['part']}", snapshot=False)["name"]
row = lambda vin, place: {{"serial_no": vin, "warehouse": place, "book_qty": 1, "counted_qty": 1}}
out["imported"] = count.apply_import(count=sheet, rows=[row({params['vin']!r}, "Lot A"), row({params['other_vin']!r}, "Lot B")])
rows = lambda: sorted([r.sheet_warehouse, int(r.counted)] for r in frappe.get_all("ERP Stock Count Item", filters={{"count": sheet}}, fields=["sheet_warehouse", "counted"], limit_page_length=5))
out["sheet_before"] = rows()
out["sheet"] = json.loads(cc_tools.stocktake_count({{"count": sheet, "code": {params['vin']!r}, "recount": True}}))
out["sheet_after"] = rows()
out["by_code"] = json.loads(cc_tools.stocktake_count({{"count": sheet, "code": {params['code']!r}, "recount": True}}))
count.delete_count(sheet)
frappe.db.commit()
print(json.dumps(out))
""")
    left = [[params["other"]], [[1, 1.0]]]
    return [{"case": "clearing one vehicle's count through CC leaves the other vehicle of the same model counted", "saved": got,
             "ok": got["both"] == [sorted([params["unit"], params["other"]]), [[1, 2.0]]] and got["after_one"] == left and got["one"].get("voided") == 1},
            {"case": "clearing the same vehicle again clears nothing", "saved": got["again"],
             "ok": got["after_again"] == left and got["again"].get("voided") == 0},
            {"case": "clearing by the product code clears every vehicle of the model", "saved": got["all"],
             "ok": got["after_all"] == [[], [[0, 0.0]]] and got["all"].get("voided") == 1},
            {"case": "an uploaded count with the model on two lines: a chassis number clears its own line without asking which one", "saved": [got["sheet_before"], got["sheet"], got["sheet_after"]],
             "ok": got["sheet_before"] == [["Lot A", 1], ["Lot B", 1]] and got["sheet"].get("voided") == 1 and got["sheet_after"] == [["Lot A", 0], ["Lot B", 1]]},
            {"case": "the product code still asks which line of the uploaded count", "saved": got["by_code"], "ok": len(got["by_code"].get("places") or []) == 2}]
