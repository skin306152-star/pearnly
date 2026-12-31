"""流程用例：按台的公司，盘点录入框里打车架号的一段，不按回车下拉就列出这一台；点它就照扫到这一台记（12-31：回车认得到的下拉都要有）。

公司临时设成「汽车」类型（跑完由运行器还原），建一件按台物料、一台在库的车，开一份盘点。打车架号中间一段 → 下拉只有这一台、带物料名 →
点它：录入弹窗是这件物料、数量固定 1 → 保存；库里这份盘点记的就是这一台。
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
unit = frappe.get_doc({{"doctype": "ERP Serial No", "company": {co!r}, "product": product, "serial_no": "VIN{tag}7K", "secondary_no": "ENG{tag}",
                       "serial_kind": "vehicle", "status": serials.IN_STOCK, "warehouse": {warehouse!r}}})
unit.flags.serial_service = True
unit.insert(ignore_permissions=True)
made = api.api_create_stock_count(title="flow unit {tag}", warehouse={warehouse!r})
frappe.db.commit()
print(json.dumps({{"product": product, "unit": unit.name, "count": made["name"]}}))
""")
    return {**out, "part": tag, "vin": f"VIN{tag}7K", "name": f"รถ {tag}", "cases": []}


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
             "ok": got == [{"serial": params["unit"], "product": params["product"], "qty": 1.0}]}]
