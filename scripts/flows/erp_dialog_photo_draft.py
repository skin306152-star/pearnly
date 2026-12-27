"""流程用例：手机拍照时整页被系统回收，弹窗里填着的不丢（D-159 按类补齐，12-28）：物料新建、改物料、整页新建。

每一处都是：填好 → 打开上传框 → 开着时重载整页（浏览器被回收后就是这样回来的）→ 自己打开原来那个弹窗 / 整页，填的都在 → 提交，库里只有一份、
数对；没开上传框就重载的不填。物料用管理员，收款用收款员；收款在 `erp_web_collection` 里走。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, js_value  # noqa: E402
from erp_purchase_create import CAPTURE  # noqa: E402

TITLE = "ERP 物料新建、改物料、整页新建：拍物料图时页面被回收，重载后弹窗自己打开、填的都在"
RELOAD = "setTimeout(()=>location.reload(),0); return true;"
HEAD = JS + CAPTURE + """
const kept=()=>Object.keys(localStorage).filter(k=>k.startsWith('pearnly.photo-draft:')).length;
const box=()=>until(()=>all('.modal.show').find(m=>m.querySelector('.file-uploader input[type=file]')),15000);
const dlg=f=>until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict[f]&&cur_dialog,25000);
const pressNew=async route=>{if(frappe.get_route().join('/')!==route){frappe.set_route(route);} await until(()=>pageOf(route)&&all('.page-head .primary-action, .page-head .btn-primary',pageOf(route)).length,25000);
  await idle(); await sleep(500); all('.page-head .primary-action, .page-head .btn-primary',pageOf(route))[0].click();};
"""
ROOT = "pearnly-products"


def prepare(lab, manifest):
    from erp_lib import company as dataset_company

    company, tag = dataset_company(manifest), uuid.uuid4().hex[:6]
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})
    return {**lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import categories, service
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
kinds = [categories.create(f"draft {{side}} {tag}")["name"] for side in ("old", "new")]
made = service.create_product(product_name="draft edit {tag}", unit="ชิ้น", unit_price=10, category=kinds[0])["name"]
frappe.db.commit()
print(json.dumps({{"edit": made, "kinds": kinds}}))
"""), "tag": tag, "cases": []}


SEEN = "({category:d.get_value('category')||'',name:d.get_value('product_name'),attribute:d.get_value('attribute'),price:Number(d.get_value('unit_price')||0),cost:d.get_value('default_cost')||0,min:Number(d.get_value('min_stock')||0),vat:d.get_value('vat_applicable')?1:0,kept:kept()})"

# 点文件框那一下就已经存下，不等切走：整个浏览器被杀时，切走那一刻写的来不及落盘（D-183，重载替不出来，单独看这一下）
TAP = "const file=[...document.querySelectorAll('.modal.show .file-uploader input[type=file]')].pop(), was=kept(); file.addEventListener('click',e=>e.preventDefault(),{once:true}); file.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true})); const tapped=[was,kept()];"


def steps(params, camera_code=None):
    tag = params["tag"]
    shoot = "d.fields_dict.image_url.$wrapper.find('.btn-attach')[0].click(); await box(); await sleep(500);"
    find = f"""
frappe.set_route('{ROOT}'); await until(()=>pageOf('{ROOT}')&&cur_page.page.page.fields_dict.search,25000); await idle();
const s=cur_page.page.page.fields_dict.search; await s.set_value({js_value('draft edit ' + tag)}); await sleep(900); await idle();
const row=await until(()=>all('.result .list-row-container').find(r=>r.innerText.includes({js_value('draft edit ' + tag)})),15000); if(!row) return {{error:'product not listed'}};
(row.querySelector('.list-subject a, .list-row-col a, .list-row')||row).click(); const d=await dlg('product_name'); if(!d) return {{error:'no detail dialog'}}; await idle(); await sleep(500);"""
    return [
        {"name": "没开上传框", "js": HEAD + f"await pressNew('{ROOT}'); const d=await dlg('product_name'); if(!d) return {{error:'no dialog'}}; await d.set_value('product_name','draft none {tag}'); await sleep(300); return {{kept:kept()}};"},
        {"name": "重载一", "wait_ms": 6000, "js": RELOAD},
        {"name": "新建填好去拍照", "js": HEAD + f"""await until(()=>pageOf('{ROOT}'),25000); await idle(); await sleep(1500); const before={{open:!!(window.cur_dialog&&cur_dialog.display),kept:kept()}};
await pressNew('{ROOT}'); const d=await dlg('product_name'); if(!d) return {{error:'no dialog'}}; await d.set_values({{product_name:'draft new {tag}',attribute:'red',unit:'ชิ้น',unit_price:12.5,min_stock:3,vat_applicable:0}}); await idle(); {shoot} {TAP} return {{before, tapped}};"""},
        {"name": "重载二", "wait_ms": 6000, "js": RELOAD},
        {"name": "新建填回", "shot": True, "js": HEAD + f"const d=await dlg('product_name'); if(!d) return {{error:'not reopened',kept:kept()}}; await idle(); await sleep(900); const out={{back:{SEEN}}}; d.get_primary_btn().click(); out.closed=!!await until(()=>!d.display,20000); await idle(); out.left=kept(); out.msg=msg(); return out;"},
        {"name": "改物料去拍照", "js": HEAD + find + f" await d.set_values({{attribute:'blue',unit_price:99,category:{js_value(params['kinds'][1])}}}); await idle(); {shoot} {TAP} return {{ok:1, tapped}};"},
        {"name": "重载三", "wait_ms": 6000, "js": RELOAD},
        {"name": "改物料填回", "shot": True, "js": HEAD + f"const d=await dlg('product_name'); if(!d) return {{error:'not reopened',kept:kept()}}; await idle(); await sleep(900); const out={{back:{SEEN}}}; d.get_primary_btn().click(); out.closed=!!await until(()=>!d.display,20000); await idle(); out.left=kept(); out.msg=msg(); return out;"},
        {"name": "整页填好去拍照", "js": HEAD + f"""window.__fgs.length=0; frappe.set_route('{ROOT}','new'); const f=await until(()=>window.__fgs.filter(x=>x.fields_dict&&x.fields_dict.products&&x.fields_dict.products.grid).pop(),25000); if(!f) return {{error:'no full page'}}; await idle(); await sleep(600);
const g=f.fields_dict.products.grid; g.add_new_row(); Object.assign(g.df.data[0],{{product_name:'draft p1 {tag}',unit_price:5}}); Object.assign(g.df.data[1],{{product_name:'draft p2 {tag}',unit_price:6}}); g.refresh(); await sleep(400);
new frappe.ui.FileUploader({{allow_multiple:false}}); await box(); await sleep(400); return {{rows:g.df.data.length}};"""},
        {"name": "重载四", "wait_ms": 6000, "js": RELOAD},
        {"name": "整页填回", "shot": True, "js": HEAD + f"""const page=await until(()=>frappe.get_route()[1]==='new'&&pageOf('{ROOT}')&&pageOf('{ROOT}').querySelector('.grid-body .grid-row')&&pageOf('{ROOT}'),25000); if(!page) return {{error:'no full page'}}; await idle(); await sleep(1200);
const text=page.querySelector('[data-fieldname="products"]').innerText+[...page.querySelectorAll('[data-fieldname="products"] input')].map(i=>i.value).join(' '); const out={{one:text.includes('draft p1 {tag}'),two:text.includes('draft p2 {tag}'),kept:kept()}};
all('.page-head .primary-action, .page-head .btn-primary',page)[0].click(); out.submitted=!!await until(()=>frappe.get_route().length===1,30000); await idle(); await sleep(500); out.left=kept(); out.msg=msg(); return out;"""},
    ]


def judge(params, results, camera_code=None):
    by, tag = {row.get("step"): row.get("value") or {} for row in results}, params["tag"]
    edit = by.get("改物料去拍照") or {}
    none, new, new_back, edit_back, page = (by.get(name) or {} for name in ("没开上传框", "新建填好去拍照", "新建填回", "改物料填回", "整页填回"))
    back, edited = new_back.get("back") or {}, edit_back.get("back") or {}
    return [
        {"case": "没开上传框就重载：不存、不填", "seen": [none, new], "ok": none.get("kept") == 0 and new.get("before") == {"open": False, "kept": 0}},
        {"case": "点「选文件 / 摄像头」那一下就已经存下", "seen": [new.get("tapped"), edit.get("tapped")], "ok": new.get("tapped") == edit.get("tapped") == [0, 1]},
        {"case": "新建物料：弹窗自己打开，填的都在", "seen": back,
         "ok": back == {"category": "", "name": f"draft new {tag}", "attribute": "red", "price": 12.5, "cost": 0, "min": 3, "vat": 0, "kept": 1}},
        {"case": "新建物料：提交成功后浏览器里不留", "seen": new_back, "ok": new_back.get("closed") is True and new_back.get("left") == 0},
        {"case": "改物料：打开的是原来那件，改的都在", "seen": edited, "ok": edited.get("name") == f"draft edit {tag}" and edited.get("attribute") == "blue" and edited.get("price") == 99 and edited.get("kept") == 1
         and edited.get("category") == params["kinds"][1]},  # 换过的分类不变回原来的
        {"case": "改物料：提交成功后浏览器里不留", "seen": edit_back, "ok": edit_back.get("closed") is True and edit_back.get("left") == 0},
        {"case": "整页新建：两行都在，提交后浏览器里不留", "seen": page,
         "ok": page.get("one") is True and page.get("two") is True and page.get("kept") == 1 and page.get("submitted") is True and page.get("left") == 0},
    ]


def verify(lab, manifest, params, camera_code=None):
    rows = lab.python(manifest["site"], f"""
print(json.dumps([[r.product_name, r.attribute or "", float(r.unit_price or 0), int(r.price_set or 0), int(r.cost_set or 0), int(r.vat_applicable or 0), r.category or ""] for r in frappe.get_all("ERP Product",
    filters={{"product_name": ["like", "draft %{params['tag']}"]}}, fields=["product_name", "attribute", "unit_price", "price_set", "cost_set", "vat_applicable", "category"], order_by="product_name asc")]))
""")
    tag = params["tag"]
    return [{"case": "库里各一份，数对；没填的成本仍是「没设过」", "saved": rows,
             "ok": [row[:5] for row in rows] == [[f"draft edit {tag}", "blue", 99.0, 1, 0], [f"draft new {tag}", "red", 12.5, 1, 0],
                                                 [f"draft p1 {tag}", "", 5.0, 1, 0], [f"draft p2 {tag}", "", 6.0, 1, 0]] and rows[1][5] == 0 and rows[0][6] == params["kinds"][1]}]
