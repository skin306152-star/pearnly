"""流程用例：盘点记录里的照片点开在本页看大图（D-303，2027-01-02）。ERP、Cowork 两个产品同一条。

原来另开页面打开原件地址，存放处对原件回的是下载，LINE 内置浏览器开出来是空白页。这里核：点照片出大图、没有另开页面、地址没变、
关掉后记录弹窗还开着。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, js_value  # noqa: E402

TITLE = "盘点记录的照片在本页看大图"

PICTURE = """
import io
from PIL import Image
def picture():
    out = io.BytesIO(); Image.new("RGB", (900, 600), (200, 60, 40)).save(out, "JPEG")
    return frappe.get_doc({"doctype": "File", "file_name": frappe.generate_hash(length=8) + ".jpg", "is_private": 1, "content": out.getvalue()}).insert(ignore_permissions=True).file_url
"""
ERP = """
from pearnly_erp_portal.inventory import count, warehouses
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
frappe.set_user("admin@erp.regression"); companies.set_active_company(COMPANY)
product = service.create_product(product_name="photo view " + TAG)["name"]
frappe.db.commit()
frappe.set_user("stock@erp.regression"); companies.set_active_company(COMPANY)
doc = count.create_count(title="photo view " + TAG, warehouse=warehouses.main_of(COMPANY))
item = count.ensure_item(count=doc["name"], product=product)["name"]
count.add_entry(count=doc["name"], item=item, qty=1, request_id="photo-" + TAG, photos=[picture()])
frappe.db.commit(); print(json.dumps({"count": doc["name"], "item": item}))
"""
COWORK = """
import uuid
from openpyxl import load_workbook
from pearnly_cowork.stocktake import desk_api, upload
frappe.set_user("admin@cowork.regression")
book = load_workbook(io.BytesIO(upload.template())); book.active.append(["PV" + TAG, "photo view " + TAG, "", "pcs", 5, "", "Main", "A-1", ""])
data = io.BytesIO(); book.save(data)
task = upload.create("photo view " + TAG, str(uuid.uuid4()), data.getvalue())["id"]
item = frappe.get_all("Cowork Stocktake Item", filters={"task": task}, pluck="name")[0]
desk_api.api_stock_count_add_entry(count=task, item=item, qty=1, warehouse="Main", location="A-1", request_id=str(uuid.uuid4()), photos=json.dumps([picture()]))
frappe.db.commit(); print(json.dumps({"count": task, "item": item}))
"""


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    cowork = manifest["site"].startswith("cowork")
    company = None if cowork else manifest.get("company") or manifest["companies"][0]
    out = lab.python(manifest["site"], f"TAG, COMPANY = {tag!r}, {company!r}\n" + PICTURE + (COWORK if cowork else ERP))
    return {**out, "route": "pearnly-stocktake" if cowork else "pearnly-stock-count", "cases": []}


def steps(params, camera_code=None):
    return [{"name": "点照片", "shot": True, "js": JS + f"""
frappe.set_route({js_value(params['route'])},{js_value(params['count'])}); const cell=await until(()=>document.querySelector('[data-count-row={js_value(params['item'])}]'),30000); if(!cell) return {{error:'no row'}}; await idle();
cell.closest('.dt-row').click(); const d=await until(()=>window.cur_dialog&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.photos&&cur_dialog,15000); if(!d) return {{error:'no dialog'}};
const host=d.fields_dict.photos.$wrapper; const img=await until(()=>{{const i=host.find('.pearnly-count-photo img')[0];return i&&i.naturalWidth&&i;}},20000); if(!img) return {{error:'no photo'}};
const here=location.href, opened=[], real=window.open; window.open=(...a)=>{{opened.push(a[0]);return null;}}; img.click();
const big=!!await until(()=>{{const i=document.querySelector('.pswp--open .pswp__img');return i&&i.naturalWidth===900;}},15000); await sleep(600);
const front=!!document.elementFromPoint(innerWidth/2,innerHeight/2)?.closest('.pswp'); window.dispatchEvent(new KeyboardEvent('keydown',{{key:'Escape',bubbles:true}}));
const shut=!!await until(()=>!document.querySelector('.pswp--open'),5000); window.open=real;
return {{big,front,shut,stays:vis(d.$wrapper[0])&&location.href===here&&!opened.length,blank:host.find('a[target]').length}};"""}]


def judge(params, results, camera_code=None):
    seen = next((row.get("value") or {} for row in results if row.get("step") == "点照片"), {})
    return [{"case": "点照片在本页出大图、盖在弹窗上面；没有另开页面；关掉后记录弹窗还开着", "seen": seen,
             "ok": all(seen.get(key) is True for key in ("big", "front", "shut", "stays")) and seen.get("blank") == 0}]


def verify(lab, manifest, params, camera_code=None):
    return []
