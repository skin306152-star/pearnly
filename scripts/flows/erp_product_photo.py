"""流程用例：ERP 物料图片走原件层（2027-01-02）：弹窗新建、弹窗换图、整页表格三处都能传，存成长边 1024 的 JPEG，挂在物料名下；
换两次后只留当前加旧 1 张；收银台商品卡用这张图、滚到才取。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, js_value  # noqa: E402

TITLE = "ERP 物料图片：弹窗与整页都走原件层、只留当前加旧 1 张、收银台显示"

HELP = JS + """
window.__all=window.__all||[];if(!frappe.ui.FieldGroup.prototype.__ph){const f=frappe.ui.FieldGroup.prototype.make;
  frappe.ui.FieldGroup.prototype.make=function(){window.__all.push(this);return f.apply(this,arguments)};frappe.ui.FieldGroup.prototype.__ph=1;}
const paint=(color)=>new Promise(done=>{const c=document.createElement('canvas');c.width=1600;c.height=1200;const x=c.getContext('2d');x.fillStyle=color;x.fillRect(0,0,1600,1200);c.toBlob(done,'image/png');});
// 点开上传框、放一张图、上传
const upload=async(button,color)=>{button.click();const up=await until(()=>all('.modal.show').find(m=>m.querySelector('.file-uploader')),15000);if(!up)return {error:'no uploader'};
  await sleep(300);const box=up.querySelector('input[type=file]');const dt=new DataTransfer();
  dt.items.add(new File([await paint(color)],'photo.png',{type:'image/png'}));box.files=dt.files;box.dispatchEvent(new Event('change',{bubbles:true}));await sleep(600);
  const go=await until(()=>[...up.querySelectorAll('.modal-footer .btn-primary, .btn-modal-primary')].find(x=>vis(x)&&!x.disabled),10000);if(!go)return {error:'no upload button'};go.click();
  const shut=await until(()=>!vis(up),25000);await sleep(400);return {shut:!!shut,error:shut?undefined:up.innerText.slice(0,200)};};
const button=f=>f.$wrapper.find('.btn-attach')[0];
const shown=async f=>{const i=await until(()=>{const i=f.$wrapper.find('.attached-file-link img')[0];return i&&i.naturalWidth&&i;},20000);return i?i.naturalWidth:0;};
const clear=async f=>{const before=cur_dialog;f.$wrapper.find('[data-action="clear_attachment"]')[0].click();const ask=await until(()=>window.cur_dialog&&cur_dialog!==before&&vis(cur_dialog.$wrapper[0])&&cur_dialog,8000);
  await sleep(500);ask.get_primary_btn().click();await until(()=>!vis(ask.$wrapper[0]),8000);await sleep(400);};
"""


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    lab.set_fields(manifest["site"], "ERP Company", company, {"company_type": "general", "pos_enabled": 1})
    tag = "flow photo " + uuid.uuid4().hex[:6]
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
from pearnly_erp_portal.cashier import shifts
if not frappe.db.exists("ERP Shift", {{"status": "open", "cashier": "admin@erp.regression"}}):
    shifts.open_shift(opening_float=0)
frappe.db.commit()
print(json.dumps({{}}))
""")
    return {"company": company, "tag": tag, "cases": []}


def steps(params, camera_code=None):
    one, two = js_value(params["tag"] + " one"), js_value(params["tag"] + " two")
    change = """
await until(()=>pageOf('pearnly-products'),25000); await idle(); cur_page.page.page.fields_dict?.search?.set_value(%s); await sleep(900); await idle();
const row=await until(()=>all('.list-row-container .list-row').find(r=>r.textContent.includes(%s)),15000); if(!row) return {error:'not listed'};
(row.querySelector('[data-product-row]')||row).click(); const d=await until(()=>window.cur_dialog&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.image_url&&cur_dialog,15000); if(!d) return {error:'no dialog'}; await idle();
const f=d.fields_dict.image_url; const out={before:await shown(f)}; await clear(f); Object.assign(out,await upload(button(f),'%s')); out.after=await shown(f); d.get_primary_btn().click(); out.saved=!!await until(()=>!vis(d.$wrapper[0]),20000); await idle(); return out;"""
    return [
        {"name": "弹窗新建", "shot": True, "js": HELP + f"""
await until(()=>pageOf('pearnly-products')&&all('.page-head .primary-action, .page-head .btn-primary').length,25000); await idle(); all('.page-head .primary-action, .page-head .btn-primary')[0].click();
const d=await until(()=>window.cur_dialog&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.image_url&&cur_dialog,15000); if(!d) return {{error:'no dialog'}}; await idle();
await d.set_value('product_name',{one}); await d.set_value('unit','ชิ้น'); const f=d.fields_dict.image_url; const out=await upload(button(f),'#c0392b'); out.width=await shown(f);
out.text=f.$wrapper.find('.attached-file-link').text().trim(); d.get_primary_btn().click(); out.saved=!!await until(()=>!vis(d.$wrapper[0]),20000); await idle(); return out;"""},
        {"name": "换第一次", "js": HELP + change % (one, one, "#2980b9")},
        {"name": "换第二次", "shot": True, "js": HELP + change % (one, one, "#27ae60")},
        {"name": "整页表格", "shot": True, "js": HELP + f"""
frappe.set_route('pearnly-products','new'); const fg=await until(()=>window.__all.find(f=>f.fields_dict&&f.fields_dict.products&&$(f.wrapper).is(':visible')),25000); if(!fg) return {{error:'no full page'}}; await idle();
const grid=fg.fields_dict.products.grid; if(!grid.df.data.length) grid.add_new_row(); await sleep(400); Object.assign(grid.df.data[0],{{product_name:{two},unit:'ชิ้น'}}); grid.refresh(); await sleep(400);
const row=grid.grid_rows[0]; row.toggle_view(true); const f=await until(()=>row.grid_form&&row.grid_form.fields_dict.image_url,10000)||row.on_grid_fields_dict.image_url; if(!f) return {{error:'no image cell'}}; await sleep(400);
const out=await upload(button(f),'#8e44ad'); out.value=!!grid.df.data[0].image_url; row.toggle_view(false); await sleep(300);
const go=all('.page-head .primary-action, .page-head .btn-primary',pageOf('pearnly-products'))[0]; go.click(); out.saved=!!await until(()=>frappe.get_route().join('/')!=='pearnly-products/new',25000); await idle(); return out;"""},
        {"name": "收银台", "shot": True, "js": HELP + f"""
frappe.set_route('pearnly-cashier'); const box=await until(()=>all('.items-selector .search-field input')[0],30000); if(!box) return {{error:'no search box'}}; await idle(); await sleep(1000);
box.value={js_value(params['tag'])}; box.dispatchEvent(new Event('input',{{bubbles:true}})); await sleep(1500); await idle();
const img=await until(()=>{{const i=all('.item-wrapper img.item-img')[0];return i&&i.naturalWidth&&i;}},20000); const width=img&&img.naturalWidth, small=!!img&&/\\/t\\//.test(img.getAttribute('src')); let full=null;
// 小图地址过期：浏览器报取不到，应换成大图再取（接了原件存放处的站点才有小图）
if(small) {{ img.dispatchEvent(new Event('error')); full=!!await until(()=>img.isConnected&&img.getAttribute('src').startsWith('/private/files/')&&img.naturalWidth===1024,20000); }}
return {{width,small,full,lazy:img&&img.loading,cards:all('.item-wrapper').length}};"""},
    ]


def judge(params, results, camera_code=None):
    by = {row.get("step"): row.get("value") or {} for row in results}
    first, one, two, page, pos = (by.get(name) or {} for name in ("弹窗新建", "换第一次", "换第二次", "整页表格", "收银台"))
    return [
        {"case": "弹窗新建：传一张 1600×1200 的 PNG，出缩略图（长边 1024）、不显示文件地址", "seen": first,
         "ok": first.get("width") == 1024 and first.get("text") == "" and first.get("saved") is True},
        {"case": "弹窗里换两次图，打开时看得到原来那张（有小图的先出小图）", "seen": [one, two],
         "ok": all(row.get("before") in (1024, 480) and row.get("after") == 1024 and row.get("saved") is True for row in (one, two))},
        {"case": "整页表格的图片格也能传", "seen": page, "ok": page.get("value") is True and page.get("saved") is True},
        {"case": "收银台商品卡出这张图，滚到才取；小图取不到时换大图", "seen": pos, "ok": pos.get("width") == (480 if pos.get("small") else 1024) and pos.get("lazy") == "lazy" and pos.get("full") is not False},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import io, time
from PIL import Image
from pearnly_core.originals import registered, store
def look(name):
    row = frappe.db.get_value("ERP Product", {{"product_name": name}}, ["name", "image_url"], as_dict=True)
    files = frappe.get_all("File", filters={{"attached_to_doctype": "ERP Product", "attached_to_name": row.name, "attached_to_field": "image_url"}}, fields=["name", "file_url"], order_by="modified desc") if row else []
    return row, files
end = time.time() + 20
while time.time() < end:
    frappe.db.commit()
    row, files = look({params['tag'] + ' one'!r})
    if len(files) == 2: break
    time.sleep(0.5)
second, second_files = look({params['tag'] + ' two'!r})
def kind(file):
    with Image.open(io.BytesIO(registered.content(file))) as image:
        return [image.format, max(image.size), bool(registered.entry(file)) == (store.where() != store.LOCAL)]
print(json.dumps({{"files": len(files), "current": bool(row) and row.image_url in [f.file_url for f in files], "kinds": [kind(f.name) for f in files + second_files], "second": len(second_files),
                   "color": [int(v) for v in Image.open(io.BytesIO(registered.content([f.name for f in files if f.file_url == row.image_url][0]))).convert("RGB").getpixel((5, 5))]}}))
""")
    return [
        {"case": "换两次后只留当前加旧 1 张，当前是最后传的那张", "seen": got,
         "ok": got["files"] == 2 and got["current"] and got["color"][1] > 150 and got["color"][0] < 60},
        {"case": "都是长边 1024 的 JPEG，存在站点该存的地方；整页建的那件有 1 张", "seen": got,
         "ok": got["second"] == 1 and all(row == ["JPEG", 1024, True] for row in got["kinds"])},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
names = frappe.get_all("ERP Product", filters={{"product_name": ["like", {params['tag'] + '%'!r}]}}, pluck="name")
for name in names:
    frappe.delete_doc("ERP Product", name, ignore_permissions=True, force=True, delete_permanently=True)
for shift in frappe.get_all("ERP Shift", filters={{"status": "open", "cashier": "admin@erp.regression"}}, pluck="name"):
    frappe.db.set_value("ERP Shift", shift, "status", "closed", update_modified=False)
frappe.db.commit()
print(json.dumps({{"deleted": len(names)}}))
""")
