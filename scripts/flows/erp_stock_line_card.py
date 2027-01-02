"""流程用例：ERP 库存单明细行的「库存卡」（岳父、用户 2027-01-01）：四种单据逐行附图，提交后更新那一行物料的库存卡。

页面（库存岗位，真后台任务）：
- 入库弹窗两行，只给第一行附（页面上选一张 1600×1200 的图，传上去缩到长边 1024，清掉再传一张）→ 提交：第一件更新，第二件不动；
- 出库弹窗附图后点「全屏编辑」搬到整页再提交（图跟着走）；调拨一行带图；物料调整增加、减少两行各带一张，各归各位；
- 已提交的单点开看得到这一行的图；库存页网格右格是它、只能看、点开看大图；「…」里的「选择列」两种视图都能用、记得住。
库里与服务端：同一物料两行带图取最后一行；重跑、旧任务晚到不改；每件只留最近 3 张、更早的单写「已清理」、存放处连不上时登记还在、每天那趟接着清；物料图片只留当前加旧 1 张；作废不退回；更新失败单据照常、
再跑就更新；草稿不更新、换掉的草稿图删除；别人的、重复的、不是图片的挂不上；行图不占附件名额；整单附件、物料接口都改不了库存卡，物料图片
不跟着变；没有商品资料权限的人只更新得了这一格；改动记录写明是谁、哪张单；只有收银权限的人打得开库存卡、打不开单据的图；按台管理的物料跳过。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, LINES, codes, js_value, warehouses  # noqa: E402

TITLE = "ERP 库存单逐行附库存卡：四种单据提交后各归各位、库存页网格与选择列、只留最近 3 张、权限与失败"
USER = "stock@erp.regression"

# 选图：画一张有本次颜色的 PNG（1600×1200），放进官方上传框的文件格，点它的主按钮；等这一行出缩略图
PHOTO = LINES + """
const paint=(color,mark)=>new Promise(done=>{const c=document.createElement('canvas');c.width=1600;c.height=1200;const x=c.getContext('2d');
  x.fillStyle=color;x.fillRect(0,0,1600,1200);x.fillStyle='#fff';x.font='bold 180px sans-serif';x.fillText(mark,120,640);c.toBlob(done,'image/png');});
const thumb=l=>l.fields_dict.photo_view.$wrapper.find('.attached-file-link img');
const attach=async(l,color,mark)=>{const b=l.fields_dict.photo_view.$wrapper.find('.btn-attach');if(!vis(b[0]))return 'no attach button';b.click();
  const up=await until(()=>all('.modal.show').find(m=>m.querySelector('input[type=file]')&&m.querySelector('.file-uploader')),15000);if(!up)return 'no uploader';
  const box=up.querySelector('input[type=file]');const dt=new DataTransfer();dt.items.add(new File([await paint(color,mark)],mark+'.png',{type:'image/png'}));
  box.files=dt.files;box.dispatchEvent(new Event('change',{bubbles:true}));await sleep(600);
  const go=await until(()=>[...up.querySelectorAll('.modal-footer .btn-primary, .btn-modal-primary')].find(x=>vis(x)&&!x.disabled),10000);if(!go)return 'no upload button';go.click();
  const img=await until(()=>thumb(l)[0]&&thumb(l)[0].naturalWidth&&thumb(l)[0],25000);await sleep(500);
  return img?`${img.naturalWidth}x${img.naturalHeight}`:'no thumbnail';};
const fill=async(l,scan,name,qty,wh)=>{const i=l.fields_dict.product.$input[0];i.focus();i.value=scan;i.dispatchEvent(new Event('input',{bubbles:true}));
  i.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));await until(()=>l.get_value('product')===name,15000);await idle();
  if(wh&&!l.fields_dict.warehouse.df.hidden)await l.set_value('warehouse',wh);await l.set_value('qty',qty);await idle();return l.get_value('product')===name;};
const open=async route=>{if(frappe.get_route()[0]!==route){frappe.set_route(route);}
  await until(()=>pageOf(route)&&all('.page-head .primary-action, .page-head .btn-primary',pageOf(route)).length,25000);await idle();await sleep(400);
  const b=all('.page-head .primary-action, .page-head .btn-primary',pageOf(route))[0];b.click();
  const d=await until(()=>window.cur_dialog&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.add_line&&cur_dialog,15000);await idle();
  await until(()=>entryLines(d).length,10000);await idle();return d;};
const submit=async d=>{d.get_primary_btn().click();const ok=await until(()=>!d.$wrapper.is(':visible'),30000);await idle();return !!ok;};
"""


# 从页头「…」菜单点「选择列」（人看得见才点得到），勾完保存
PICK = """
const mine=b=>['image_url','stock_card'].includes(b.dataset.unit);
const choose=async act=>{const group=all('.page-head .menu-btn-group')[0]; if(!group) return 'no menu'; group.querySelector('button').click(); await sleep(400);
  const item=[...group.querySelectorAll('.dropdown-item')].find(e=>vis(e)&&e.textContent.includes(__('Select Columns'))); if(!item) return 'no item'; item.click();
  const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.shown&&cur_dialog,8000); if(!d) return 'no dialog'; await sleep(400);
  act([...d.fields_dict.shown.$wrapper.find(':checkbox')]); await sleep(300); d.get_primary_btn().click(); await until(()=>!vis(d.$wrapper[0]),8000); await idle(); await sleep(500); return 'ok';};
"""


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})
    lab.keep_fields(manifest["site"], "ERP Company", company, ["company_type"])
    found = codes(manifest)
    a, b = found["by_code"], found["by_barcode"]
    places = [row["name"] for row in warehouses(manifest)]
    tag = "flow-card-" + uuid.uuid4().hex[:8]
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.access import menu
from pearnly_erp_portal.inventory import warehouses
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
for name in ("stock-transfer", "stock-adjust"):  # 老数据建库时还没有这两个菜单
    if menu.role(name) not in frappe.get_roles({USER!r}):
        frappe.set_user("Administrator")
        frappe.get_doc("User", {USER!r}).add_roles(menu.role(name))
frappe.set_user("admin@erp.regression")
places = {places!r}
if len(places) < 2:
    places.append(warehouses.create_warehouse(warehouse_name={tag!r}, company={company!r})["name"])
names = {{item: frappe.db.get_value("ERP Product", item, "product_name") for item in ({a['product']!r}, {b['product']!r})}}
# 这两件从没有库存卡开始（上一遍留下的一起清掉，只删这两件名下的库存卡）
for item in names:
    frappe.db.set_value("ERP Product", item, "stock_card", None, update_modified=False)
    for file in frappe.get_all("File", filters={{"attached_to_doctype": "ERP Product", "attached_to_name": item, "attached_to_field": "stock_card"}}, pluck="name"):
        frappe.delete_doc("File", file, ignore_permissions=True, force=True)
frappe.db.commit()
print(json.dumps({{"places": places[:2], "names": names}}))
""")
    return {"company": company, "a": a, "b": b, "wh": out["places"][0], "to": out["places"][1], "names": out["names"], "tag": tag, "cases": []}


def _step(name, route, body):
    return {"name": name, "shot": True, "js": JS + PHOTO + f"const d=await open('{route}'); if(!d) return {{error:'no dialog'}}; const out={{}};" + body}


def steps(params, camera_code=None):
    a, b = params["a"], params["b"]
    ja, sa, jb, sb = js_value(a["product"]), js_value(a["scan"]), js_value(b["product"]), js_value(b["scan"])
    wh, to, tag = js_value(params["wh"]), js_value(params["to"]), params["tag"]
    second = f"d.fields_dict.add_line.$input.trigger('click'); await until(()=>entryLines(d).length===2,8000); await idle(); const m=entryLines(d)[1];"
    return [
        _step("入库", "pearnly-stock-in", f"""
await d.set_value('reason', '{tag} in'); const l=entryLines(d)[0]; out.a=await fill(l,{sa},{ja},20,{wh}); await l.set_value('unit_cost',10);
out.order=[...d.$wrapper[0].querySelectorAll('.pearnly-line-editor .frappe-control[data-fieldname]')].filter(vis).map(e=>e.dataset.fieldname); out.label=l.fields_dict.photo_view.$wrapper.find('.control-label').text().trim();
const at=n=>Math.round(l.fields_dict[n].$wrapper[0].getBoundingClientRect().top); out.tops=['product','internal_code','description','qty','unit'].map(at); out.wide=innerWidth>=768;
out.lined=$(l.wrapper).find('.form-section').toArray().filter(e=>parseFloat(getComputedStyle(e).borderTopWidth)>0).length; out.first=await attach(l,'#111111','{tag}-OLD');
l.fields_dict.photo_view.$wrapper.find('[data-action="clear_attachment"]')[0].click(); await until(()=>window.cur_dialog&&cur_dialog!==d&&vis(cur_dialog.$wrapper[0]),8000); await sleep(500); const ask=cur_dialog; ask.get_primary_btn().click(); await until(()=>!vis(ask.$wrapper[0]),8000);
out.cleared=!!await until(()=>!l.get_value('photo_view')&&vis(l.fields_dict.photo_view.$wrapper.find('.btn-attach')[0]),10000); await sleep(600); await idle();
out.photo=await attach(l,'#c0392b','IN'); out.path=l.fields_dict.photo_view.$wrapper.find('.attached-file-link').text().trim();
{second} out.b=await fill(m,{sb},{jb},20,{wh}); await m.set_value('unit_cost',10); out.listed=Object.keys(d.fields_dict).includes('attachment_list')&&d.fields_dict.attachment_list.$wrapper.text().trim(); d.$wrapper.find('.pearnly-line-editor .section-head').first().trigger('click'); await sleep(500);
l.fields_dict.photo_view.$wrapper[0].scrollIntoView({{block:'center'}}); await sleep(300); return out;"""),
        {"name": "提交入库", "js": JS + PHOTO + "const d=cur_dialog; return {submitted: await submit(d), msg: msg()};"},
        _step("出库整页", "pearnly-stock-out", f"""
await d.set_value('reason', '{tag} out'); const l=entryLines(d)[0]; out.a=await fill(l,{sa},{ja},1,{wh}); out.photo=await attach(l,'#2980b9','OUT');
const full=all('.modal.show .custom-actions button, .modal.show .modal-footer button').find(x=>!x.classList.contains('btn-primary')&&!x.classList.contains('btn-modal-close')); if(!full) return {{...out,error:'no full page button'}}; full.click();
await until(()=>frappe.get_route()[1]==='new'&&!d.$wrapper.is(':visible'),15000); await idle();
const page=pageOf('pearnly-stock-out'); const n=await until(()=>window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.photo_view&&f.fields_dict.product&&$(f.wrapper).is(':visible')&&f.get_value('product')).pop(),15000);
out.carried=!!(n&&await until(()=>thumb(n)[0]&&thumb(n)[0].naturalWidth,15000)); const go=all('.page-head .primary-action, .page-head .btn-primary',page)[0]; go.click();
out.submitted=!!await until(()=>frappe.get_route().length===1,30000); await idle(); out.msg=msg(); return out;"""),
        _step("调拨", "pearnly-stock-transfer", f"""
await d.set_value('warehouse',{wh}); await d.set_value('to_warehouse',{to}); await d.set_value('reason','{tag} transfer'); await idle();
const l=entryLines(d)[0]; out.a=await fill(l,{sa},{ja},2,''); out.photo=await attach(l,'#27ae60','TF'); out.submitted=await submit(d); out.msg=msg(); return out;"""),
        _step("物料调整", "pearnly-stock-adjust", f"""
await d.set_value('reason','{tag} adjust'); const l=entryLines(d)[0]; out.a=await fill(l,{sa},{ja},3,{wh}); out.photo=await attach(l,'#8e44ad','ADJ-A');
{second} out.b=await fill(m,{sb},{jb},-1,{wh}); out.photo_b=await attach(m,'#f39c12','ADJ-B'); out.submitted=await submit(d); out.msg=msg(); return out;"""),
        {"name": "点开已提交的单", "shot": True, "js": JS + f"""
const rows=(await call('pearnly_erp_portal.inventory.api.api_list_stock_entries',{{direction:'adjust',limit:20}},'GET')).filter(r=>r.reason==='{tag} adjust');
if(!rows.length) return {{error:'entry not listed'}}; await frappe.pearnly.stock_entry_view(rows[0].name);
const d=await until(()=>window.cur_dialog&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.line_photos&&cur_dialog,15000); if(!d) return {{error:'no photos'}};
const shown=()=>d.fields_dict.line_photos.$wrapper.find('img').toArray(); await until(()=>shown().length===2&&shown().every(i=>i.naturalWidth),20000);
const sizes=shown().map(i=>i.naturalWidth), here=location.href, opened=[], real=window.open; window.open=(...a)=>{{opened.push(a[0]);return null;}};
d.fields_dict.line_photos.$wrapper.find('img')[0].click(); const big=!!await until(()=>{{const i=document.querySelector('.pswp--open .pswp__img');return i&&i.naturalWidth===1024;}},15000); await sleep(600);
window.dispatchEvent(new KeyboardEvent('keydown',{{key:'Escape',bubbles:true}})); const shut=!!await until(()=>!document.querySelector('.pswp--open'),5000); window.open=real;
return {{big, shut, stays: vis(d.$wrapper[0])&&location.href===here&&!opened.length, blank:d.fields_dict.line_photos.$wrapper.find('a[target]').length, photos: sizes, names: d.fields_dict.line_photos.$wrapper.find('span').toArray().map(e=>e.textContent)}};"""},
        {"name": "点开清掉图的单", "shot": True, "js": JS + f"""
const rows=(await call('pearnly_erp_portal.inventory.api.api_list_stock_entries',{{direction:'in',limit:20}},'GET')).filter(r=>r.reason==='{tag} in');
if(!rows.length) return {{error:'entry not listed'}}; const cleared=async()=>(await call('pearnly_erp_portal.inventory.api.api_get_stock_entry',{{name:rows[0].name}},'GET')).lines[0].photo_cleared;
for(let i=0;i<40&&!await cleared();i++) await sleep(500);
const old=cur_dialog; if(old&&vis(old.$wrapper[0])) {{old.hide(); await until(()=>!vis(old.$wrapper[0]),8000); await sleep(400);}} await frappe.pearnly.stock_entry_view(rows[0].name);
const d=await until(()=>window.cur_dialog&&cur_dialog!==old&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.line_photos&&cur_dialog,15000); if(!d) return {{error:'no photos'}};
const host=d.fields_dict.line_photos.$wrapper; const out={{says:host.find('.pearnly-photo-file').text(),want:__('stock.card.cleared'),images:host.find('img').length,cells:host.find('.pearnly-count-photo').length}};
d.hide(); await until(()=>!vis(d.$wrapper[0]),8000); return out;"""},
        {"name": "库存页网格", "shot": True, "js": JS + f"""
frappe.set_route('pearnly-inventory'); const view=()=>all('.pearnly-view-switch [data-view=grid]')[0]; await until(()=>pageOf('pearnly-inventory')&&view(),25000); await idle(); await sleep(3000);
await cur_page.page.page.fields_dict.search.set_value({js_value(params['names'][a['product']])}); await sleep(900); await idle(); if(!view().classList.contains('active')) view().click(); await idle();
const cards=all('.pearnly-card'); const c=cards[0]; if(!c) return {{error:'no card'}}; const slots=[...c.querySelector('.pearnly-card-photos').children]; const img=await until(()=>{{const i=slots[1].querySelector('img');return i&&i.naturalWidth&&i;}},15000);
const out={{slots:slots.length,width:img&&img.naturalWidth,src:img&&img.getAttribute('src'),buttons:c.querySelectorAll('.btn, .btn-attach').length}}; slots[1].click(); out.big=!!await until(()=>document.querySelector('.pswp--open .pswp__img'),15000);
window.dispatchEvent(new KeyboardEvent('keydown',{{key:'Escape',bubbles:true}})); out.shut=!!await until(()=>!document.querySelector('.pswp--open'),5000); all('.pearnly-view-switch [data-view=list]')[0].click(); await idle(); out.thumbs=all('.pearnly-thumb').length; return out;"""},
        {"name": "选择列", "shot": True, "js": JS + PICK + """
const out={}, view=async v=>{all('.pearnly-view-switch [data-view='+v+']')[0].click(); await idle(); await sleep(400);}, text=()=>all('.pearnly-card')[0].innerText, bar=__('stock.col.warehouse');
await view('grid'); out.at_first=text().includes(bar); out.grid_menu=await choose(boxes=>{out.grid_has=boxes.map(b=>b.dataset.unit); boxes.find(b=>b.dataset.unit==='warehouse_name').click();}); out.hidden=!text().includes(bar);
await choose(boxes=>boxes.find(b=>b.dataset.unit==='warehouse_name').click()); out.back=text().includes(bar);
await view('list'); out.before=all('.pearnly-thumb').length; out.list_menu=await choose(boxes=>{out.was=boxes.filter(b=>mine(b)).map(b=>b.checked); for(const b of boxes) if(mine(b)&&!b.checked) b.click();});
const rows=all('.list-row-container'), at=r=>[...r.querySelectorAll('[data-fieldname]')].filter(vis).map(e=>Math.round(e.getBoundingClientRect().left));
out.head=[...rows[0].querySelectorAll('[data-fieldname]')].map(e=>e.dataset.fieldname); out.aligned=JSON.stringify(at(rows[0]))===JSON.stringify(at(rows[1])); out.thumbs=all('.pearnly-thumb').length; return out;"""},
        {"name": "重新打开", "wait_ms": 6000, "js": "await new Promise(r=>setTimeout(r,2500)); setTimeout(()=>location.reload(),0); return true;"},
        {"name": "还记得", "js": JS + PICK + """
await until(()=>pageOf('pearnly-inventory')&&all('.list-row-container').length>1,25000); await idle(); const out={head:[...all('.list-row-container')[0].querySelectorAll('[data-fieldname]')].map(e=>e.dataset.fieldname)};
await choose(boxes=>{out.checked=boxes.filter(mine).map(b=>b.checked); for(const b of boxes) if(mine(b)) b.click();}); out.off=all('.pearnly-thumb').length; return out;"""},
    ]


# 实验室默认存本机，画的是大图（长边 1024）；接了原件存放处的站点画小图（长边 480）
def judge(params, results, camera_code=None):
    by = {row.get("step"): row.get("value") or {} for row in results}
    into, out, move, adjust, seen, gone, grid, cols, kept = (by.get(name) or {} for name in ("入库", "出库整页", "调拨", "物料调整", "点开已提交的单", "点开清掉图的单", "库存页网格", "选择列", "还记得"))
    return [
        {"case": "入库：第一行附图（缩到长边 1024、显示缩略图不显示地址）、第二行不附，提交成功；行图不进附件列表", "seen": into,
         "ok": into.get("photo") == "1024x768" and into.get("first") == "1024x768" and into.get("cleared") is True and into.get("path") == "" and bool(into.get("label")) and "." not in into["label"] and (by.get("提交入库") or {}).get("submitted") is True
         and into.get("a") is True and into.get("b") is True and into.get("listed") == ""},
        {"case": "一行物料排满、是一整块：物料 | 内部编码 | 说明同一排，数量 | 单位同一排（手机叠成一列），块里不画线（用户 01-02）",
         "seen": {"tops": into.get("tops"), "lined": into.get("lined")},
         "ok": len(into.get("tops") or []) == 5 and into.get("lined") == 0
         and (len(set(into["tops"][:3])) == 1 and into["tops"][3] == into["tops"][4] > into["tops"][0] if into.get("wide")
              else into["tops"] == sorted(set(into["tops"])))},
        {"case": "库存卡排在这一行所有要填的格子之后、「删除」之前（用户 01-01）", "seen": into.get("order"), "ok": (into.get("order") or [])[-3:] == ["unit_cost", "photo_view", "remove"]},
        {"case": "出库：弹窗里附的图跟着搬到整页，提交成功", "seen": out,
         "ok": out.get("photo") == "1024x768" and out.get("carried") is True and out.get("submitted") is True},
        {"case": "调拨：一行带图提交成功", "seen": move, "ok": move.get("photo") == "1024x768" and move.get("submitted") is True},
        {"case": "物料调整：增加、减少两行各带一张，提交成功", "seen": adjust,
         "ok": (adjust.get("photo"), adjust.get("photo_b")) == ("1024x768", "1024x768") and adjust.get("submitted") is True},
        {"case": "已提交的单点开看得到各行的图和是哪件；点图在本页看大图，不另开页面，关掉后单据还开着（D-303）", "seen": seen,
         "ok": seen.get("big") and seen.get("shut") and seen.get("stays") and seen.get("blank") == 0 and seen.get("photos") in ([1024, 1024], [480, 480]) and seen.get("names") == [params["names"][params["a"]["product"]], params["names"][params["b"]["product"]]]},
        {"case": "同一件第四张提交后，第一张单的那一格写「已清理」，没有破图；没附图的那行不出格", "seen": gone,
         "ok": bool(gone.get("says")) and gone.get("says") == gone.get("want") and gone.get("images") == 0 and gone.get("cells") == 1},
        {"case": "库存页网格右格是库存卡，点开看大图，格上没有按钮；回列表默认没有图片列", "seen": grid,
         "ok": grid.get("slots") == 2 and grid.get("width") in (1024, 480) and grid.get("buttons") == 0 and grid.get("big") and grid.get("shut") and grid.get("thumbs") == 0},
        {"case": "「…」里两种视图都有「选择列」；网格里勾掉仓库卡片就不出、勾回来又有；列表里物料图片、库存卡默认不勾，勾上后出小图、列对齐", "seen": cols,
         "ok": (cols.get("grid_menu"), cols.get("list_menu")) == ("ok", "ok") and cols.get("at_first") and cols.get("hidden") and cols.get("back") and not {"image_url", "stock_card"} & set(cols.get("grid_has") or ["image_url"])
         and cols.get("was") == [False, False] and cols.get("before") == 0 and (cols.get("head") or [])[1:3] == ["image_url", "stock_card"] and cols.get("aligned") and cols.get("thumbs", 0) >= 1},
        {"case": "重新打开还记得勾上的两列；取消后不再出", "seen": kept,
         "ok": (kept.get("head") or [])[1:3] == ["image_url", "stock_card"] and kept.get("checked") == [True, True] and kept.get("off") == 0},
    ]


# 站点里跑的共用片段：造图、按库存岗位建单、等后台任务换好图
SERVER = """
import io, time
from PIL import Image
from frappe.core.doctype.file.utils import find_file_by_url
from pearnly_core.originals import registered
from pearnly_erp_portal.inventory import api, attachments, documents, serials
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import photo_retention as retention, service as products, stock_card as cards
STOCK, ADMIN = "stock@erp.regression", "admin@erp.regression"
A, B, WH, TAG = {a!r}, {b!r}, {wh!r}, {tag!r}
def photo(user=STOCK, name="p.png", content=None):
    frappe.set_user(user)
    if content is None:
        out = io.BytesIO(); Image.frombytes("RGB", (64, 64), frappe.safe_encode(frappe.generate_hash(length=64)) * 192).save(out, "PNG"); content = out.getvalue()
    return frappe.get_doc({{"doctype": "File", "file_name": frappe.generate_hash(length=8) + name, "is_private": 1, "content": content}}).insert(ignore_permissions=True)
def entry(lines, user=STOCK, submit=1, direction="in", **more):
    frappe.set_user(user)
    rows = [{{"product": p, "qty": q, "warehouse": WH, "unit_cost": 10, **({{"photo": f}} if f else {{}})}} for p, q, f in lines]
    return api.api_create_stock_entry(direction=direction, posting_date=frappe.utils.nowdate(), reason=TAG + " server", lines=json.dumps(rows), submit=submit, **more)["name"]
def image(product):
    frappe.db.commit()
    return frappe.db.get_value("ERP Product", product, "stock_card") or ""
def settled(product, url, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if image(product) == url: return True
        time.sleep(0.3)
    return False
def quiet(product=None, seconds=20):
    # 换上新的之后另起一个事务清旧的：等清完再数
    end = time.time() + seconds
    while time.time() < end:
        frappe.db.commit()
        if (product or A) not in retention.over_limit(): return True
        time.sleep(0.3)
    return False
def refused(call):
    try:
        call()
    except Exception as error:
        frappe.db.rollback(); frappe.clear_messages()
        return type(error).__name__ + ": " + str(error)[:120]
    return ""
def mine(product):
    return frappe.get_all("File", filters={{"attached_to_doctype": "ERP Product", "attached_to_name": product, "attached_to_field": "stock_card"}}, fields=["name", "file_url", "content_hash"], order_by="creation desc")
def picture():
    return [frappe.db.get_value("ERP Product", p, "image_url") for p in (A, B)]
"""


def _server(params):
    return SERVER.format(a=params["a"]["product"], b=params["b"]["product"], wh=params["wh"], tag=params["tag"])


def verify(lab, manifest, params, camera_code=None):
    site, setup = manifest["site"], _server(params)
    page = lab.python(site, setup + """
rows = frappe.get_all("ERP Stock Entry", filters={"reason": ["like", TAG + " %"]}, fields=["name", "direction", "reason", "status", "doc_no"], order_by="creation asc")
found = {}
for row in rows:
    lines = frappe.get_all("ERP Stock Entry Line", filters={"parent": row.name}, fields=["product", "stock_card"], order_by="idx asc")
    found[row.direction] = {"status": row.status, "doc_no": row.doc_no, "name": row.name, "photos": [(l.product, frappe.db.get_value("File", l.stock_card, "content_hash") if l.stock_card else None) for l in lines]}
last_a, last_b = found["adjust"]["photos"][0][1], found["adjust"]["photos"][1][1]
def current(product):
    return frappe.db.get_value("File", {"attached_to_doctype": "ERP Product", "attached_to_name": product, "file_url": image(product)}, "content_hash")
end = time.time() + 25
while time.time() < end and (current(A), current(B)) != (last_a, last_b):
    time.sleep(0.5)
history = frappe.get_all("Version", filters={"ref_doctype": "ERP Product", "docname": A}, fields=["owner", "data"], order_by="creation desc", limit=4)
told = [{"owner": v.owner, "changed": [c[0] for c in json.loads(v.data).get("changed", [])], "by": (json.loads(v.data).get("updater_reference") or {}).get("docname")} for v in history]
print(json.dumps({"found": found, "a": current(A), "b": current(B), "old": [f.content_hash for f in mine(A)], "old_b": len(mine(B)), "told": told,
                  "left": frappe.db.count("File", {"file_name": ["like", "%" + TAG + "-OLD%"]})}))
""")
    found = page["found"]
    hashes = [found[key]["photos"][0][1] for key in ("in", "out", "transfer", "adjust")]
    names = [found[key]["name"] for key in ("adjust", "transfer", "out", "in")]
    first = lab.python(site, setup + """
out, pictures = {}, picture()
p1, p2 = photo(), photo()
same = entry([(A, 1, p1.name), (B, 1, None), (A, 1, p2.name)])
before_b = image(B)
out["last_row_wins"] = settled(A, p2.file_url) and image(B) == before_b
old = entry([(A, 1, None)])
time.sleep(1.5)
out["no_photo_no_change"] = image(A) == p2.file_url
p3 = photo(); newer = entry([(A, 1, p3.name)])
out["newer"] = settled(A, p3.file_url) and quiet()
files = len(mine(A)); versions = frappe.db.count("Version", {"ref_doctype": "ERP Product", "docname": A})
cards.update_from_entry(newer); cards.update_from_entry(same); cards.update_from_entry(old)
out["again_or_late_changes_nothing"] = image(A) == p3.file_url and len(mine(A)) == files and frappe.db.count("Version", {"ref_doctype": "ERP Product", "docname": A}) == versions
# 作废不退回；作废之后旧单的任务晚到也不改
frappe.set_user(STOCK); documents.void_entry(newer); cards.update_from_entry(same)
out["void_keeps"] = image(A) == p3.file_url
# 更新失败：单据照常提交，重试时换上
def refuse(*args, **kwargs): raise RuntimeError("no space")
real, copying = registered.copy, frappe.enqueue
queued = []
frappe.enqueue = lambda method, **kw: queued.append((method, kw)) if "stock_card" in str(method) else copying(method, **kw)
p4 = photo(); failed = entry([(A, 1, p4.name)])
frappe.enqueue = copying
registered.copy = refuse
out["failure"] = refused(lambda: cards.update_from_entry(failed, by=STOCK))[:40]
registered.copy = real
out["failure_keeps_entry"] = frappe.db.get_value("ERP Stock Entry", failed, "status") == "submitted" and image(A) == p3.file_url
out["queued_with_user"] = [(m, kw.get("name") == failed, kw.get("by"), kw.get("enqueue_after_commit")) for m, kw in queued]
frappe.set_user("Administrator"); cards.update_from_entry(failed, by=STOCK)
v = frappe.get_all("Version", filters={"ref_doctype": "ERP Product", "docname": A}, fields=["owner", "data"], order_by="creation desc", limit=1)[0]
out["retry"] = [image(A) == p4.file_url, v.owner, json.loads(v.data)["updater_reference"]["docname"] == failed]
# 再来两张，凑出要清的旧图；整单附件、物料接口都改不了它，物料图片不跟着变
p5, p6 = photo(), photo()
for p in (p5, p6):
    entry([(A, 1, p.name)]); settled(A, p.file_url)
paper = photo(); entry([(A, 1, None)], attachments=json.dumps([paper.name])); time.sleep(1.5)
frappe.set_user(ADMIN); products.update_product(A, stock_card=paper.file_url); products.update_product(A, stock_card="")
out["only_from_lines"] = image(A) == p6.file_url and picture() == pictures
row = frappe.db.get_value("File", p6.name, ["attached_to_doctype", "attached_to_field"])
out["entry_keeps_its_file"] = list(row) == ["ERP Stock Entry", "stock_card"] and len([f for f in mine(A) if f.file_url == p6.file_url]) == 1
def there(p):
    return bool(frappe.db.exists("File", p.name)) and bool(registered.content(p.name))
def line(name, index=0):
    row = api.api_get_stock_entry(name=name)["lines"][index]
    return [bool(row["photo"]), bool(row["photo_url"]), row["photo_cleared"]]
frappe.set_user(STOCK)
out["settled"] = quiet()
out["newest_three"] = [there(p) for p in (p1, p2, p3, p4, p5, p6)]
out["one_on_item"] = [f.file_url for f in mine(A)] == [p6.file_url]
out["old_entry"] = [line(same), line(same, 1), line(newer), line(failed)]
# 存放处连不上：换上新的、单据照常，旧的登记还在；恢复后每天那趟接着清，再跑一遍没有要清的
from pearnly_core.execution.errors import Deferred
def down(*args, **kwargs): raise Deferred("oracle_unreachable", 10)
real_discard, copying = registered.discard, frappe.enqueue
frappe.enqueue = lambda method, **kw: None if "stock_card" in str(method) else copying(method, **kw)
p7 = photo(); late = entry([(A, 1, p7.name)])
frappe.enqueue = copying
registered.discard = down
out["down"] = refused(lambda: cards.update_from_entry(late, by=STOCK))[:24]
out["down_keeps"] = [image(A) == p7.file_url, there(p4), retention.over_limit().get(A)]
registered.discard = real_discard
frappe.set_user("Administrator")
out["swept"] = [retention.sweep() >= 1, there(p4), there(p5), A in retention.over_limit(), retention.trim(A)]
frappe.db.commit()
# 两件共用一份原件：清掉其中一条登记，另一条照样打得开
twin = registered.copy(p5.name)
registered.discard(p5.name, flags={retention.RETIRED: True}); frappe.db.commit()
out["shared"] = [there(p5), there(twin)]
frappe.delete_doc("File", twin.name, ignore_permissions=True, delete_permanently=True)
# 物料图片：连换四张，只剩当前加旧 1 张
frappe.set_user(ADMIN)
before, shots = frappe.db.get_value("ERP Product", A, "image_url") or "", [photo(ADMIN) for _ in range(4)]
for p in shots:
    products.update_product(A, image_url=p.file_url); frappe.db.commit()
out["item_images_settled"] = quiet()
out["item_images"] = [there(p) for p in shots] + [frappe.db.get_value("ERP Product", A, "image_url") == shots[3].file_url]
frappe.db.set_value("ERP Product", A, "image_url", before or None, update_modified=False)
frappe.db.commit()
print(json.dumps(out))
""")
    second = lab.python(site, setup + """
out = {}
# 草稿：不更新；换掉的图删除；删草稿图一起删
start = image(B)
d1, d2 = photo(), photo()
draft = entry([(B, 1, d1.name)], submit=0)
time.sleep(1)
out["draft_changes_nothing"] = image(B) == start
frappe.set_user(STOCK)
api.api_update_stock_entry(name=draft, lines=json.dumps([{"product": B, "qty": 1, "warehouse": WH, "unit_cost": 10, "photo": d2.name}]))
out["draft_replaced"] = [bool(frappe.db.exists("File", d1.name)), bool(frappe.db.exists("File", d2.name))]
shown = api.api_get_stock_entry(name=draft)["lines"][0]
out["draft_shows"] = [shown["photo"] == d2.name, shown["photo_url"] == d2.file_url]
documents.delete_draft(draft)
out["draft_deleted"] = bool(frappe.db.exists("File", d2.name))
# 挂不上的；失败的单不留、商品不动
theirs, text, twice = photo(ADMIN), photo(name="p.txt", content=b"not an image"), photo()
count = frappe.db.count("ERP Stock Entry")
out["refused"] = [refused(lambda: entry([(B, 1, theirs.name)])), refused(lambda: entry([(B, 1, text.name)])), refused(lambda: entry([(B, 1, twice.name), (A, 1, twice.name)])),
                  refused(lambda: entry([(B, 1, twice.name), (A, 0, None)], direction="adjust"))]
out["nothing_left"] = frappe.db.count("ERP Stock Entry") == count and image(B) == start and not frappe.db.get_value("File", twice.name, "attached_to_name")
# 行图另算：不在附件列表、不占名额；已提交的删不掉
line, paper = photo(), photo()
done = entry([(B, 1, line.name)], attachments=json.dumps([paper.name]))
frappe.set_user(STOCK)
out["attachments"] = [row["name"] for row in attachments.files(done)] == [paper.name]
out["submitted_kept"] = [refused(lambda: attachments.remove(done, line.name)), refused(lambda: frappe.delete_doc("File", line.name, ignore_permissions=True))]
out["updated"] = settled(B, line.file_url)
# 权限：库存岗位改不了商品别的栏位；收银岗位打得开库存卡、打不开单据那条
frappe.set_user(STOCK)
out["stock_cannot_edit"] = refused(lambda: products.update_product(B, product_name="x", image_url=""))
frappe.set_user("cashier@erp.regression")
readable = find_file_by_url(line.file_url)
out["cashier"] = [bool(readable) and readable.attached_to_doctype, frappe.get_doc("File", line.name).is_downloadable()]
# 按台管理的商品：图留在单上，不当商品的图
frappe.set_user(ADMIN)
frappe.db.set_value("ERP Company", COMPANY, "company_type", "vehicle", update_modified=False); frappe.db.commit()
code = "FLOW-CARD-CAR"
car = frappe.db.get_value("ERP Product", {"code": code}) or products.create_product(product_name="flow card car", code=code, unit="คัน", default_cost=400000)["name"]
if not frappe.db.get_value("ERP Product", car, "track_serial"): serials.turn_on(car, kind="vehicle")
shot = photo(ADMIN)
frappe.set_user(ADMIN)
made = api.api_create_stock_entry(direction="in", posting_date=frappe.utils.nowdate(), reason=TAG + " server", submit=1, purpose="other",
    lines=json.dumps([{"product": car, "qty": 1, "warehouse": WH, "unit_cost": 400000, "photo": shot.name, "serials": [{"serial_no": "MR0PH" + frappe.generate_hash(length=12).upper()}]}]))["name"]
cards.update_from_entry(made, by=ADMIN)
out["by_unit"] = [image(car), frappe.db.get_value("File", shot.name, "attached_to_name") == made]
print(json.dumps(out))
""".replace("COMPANY", repr(params["company"])))
    ok = first.get
    return [
        {"case": "四张单都已提交，最近三张的图留在单上，第一张的已清掉；没附图的那一行没有图", "seen": found,
         "ok": sorted(found) == ["adjust", "in", "out", "transfer"] and all(row["status"] == "submitted" for row in found.values())
         and hashes[0] is None and all(hashes[1:]) and len(set(hashes[1:])) == 3 and found["in"]["photos"][1][1] is None},
        {"case": "第一件的图依次换成四张单的，现在是物料调整那张；第二件只换过调整那一张", "seen": page,
         "ok": page["a"] == hashes[3] and page["old"] == hashes[3:] and page["b"] == found["adjust"]["photos"][1][1] and page["old_b"] == 1},
        {"case": "页面上清掉重选的那张新传的图当场删了，没有留下", "seen": page["left"], "ok": page["left"] == 0},
        {"case": "改动记录：库存岗位改的、只动库存卡这一格、写明是哪张单", "seen": page["told"],
         "ok": [row["by"] for row in page["told"]] == names and all(row["owner"] == USER and row["changed"] == ["stock_card"] for row in page["told"])},
        {"case": "同一商品两行带图取最后一行；没附图的商品、没附图的单都不动", "seen": first,
         "ok": ok("last_row_wins") and ok("no_photo_no_change") and ok("newer")},
        {"case": "重跑、旧任务晚到不改；作废不退回", "seen": first, "ok": ok("again_or_late_changes_nothing") and ok("void_keeps")},
        {"case": "更新失败单据照常提交、要求重试，再跑换上，记的还是提交单据的人", "seen": first,
         "ok": str(ok("failure")).startswith("RetryBackgroundJobError") and ok("failure_keeps_entry") and ok("retry") == [True, USER, True]
         and ok("queued_with_user") == [["pearnly_erp_portal.products.stock_card.update_from_entry", True, USER, True]]},
        {"case": "整单附件不更新库存卡，拿它的地址到物料接口也不算换，物料图片不跟着变；单据的图不挪走", "seen": first, "ok": ok("only_from_lines") and ok("entry_keeps_its_file")},
        {"case": "每件只留最近 3 张，物料名下只有当前一条；更早的单写已清理，留着的照常能看", "seen": first,
         "ok": ok("settled") and ok("newest_three") == [False, False, False, True, True, True] and ok("one_on_item")
         and ok("old_entry") == [[True, False, True], [False, False, False], [True, False, True], [True, True, False]]},
        {"case": "存放处连不上：库存卡照常换上、旧图登记还在；每天那趟接着清，再跑没有要清的", "seen": first,
         "ok": str(ok("down")).startswith("RetryBackgroundJobError") and ok("down_keeps") == [True, True, {"cards": 2, "images": 0}]
         and ok("swept") == [True, False, True, False, False]},
        {"case": "两条登记共用一份：清掉一条，另一条照样打得开", "seen": first, "ok": ok("shared") == [False, True]},
        {"case": "物料图片连换四张，只剩当前加旧 1 张", "seen": first,
         "ok": ok("item_images_settled") and ok("item_images") == [False, False, True, True, True]},
        {"case": "草稿不更新商品；草稿里换掉的图、删草稿的图都删除；草稿打开带着图", "seen": second,
         "ok": second["draft_changes_nothing"] and second["draft_replaced"] == [False, True] and second["draft_shows"] == [True, True]
         and second["draft_deleted"] is False},
        {"case": "别人的图、不是图片、一张图两行、单据本身不成立：都拒，单据不留、商品不动", "seen": second,
         "ok": all(second["refused"]) and second["nothing_left"]},
        {"case": "行图不在附件列表里；已提交的删不掉", "seen": second,
         "ok": second["attachments"] and all(second["submitted_kept"]) and second["updated"]},
        {"case": "库存岗位改不了商品资料；收银岗位打得开库存卡、打不开单据的图", "seen": second,
         "ok": bool(second["stock_cannot_edit"]) and second["cashier"] == ["ERP Product", False]},
        {"case": "按台管理的物料不更新，图留在单上", "seen": second, "ok": second["by_unit"] == ["", True]},
    ]


def cleanup(lab, manifest, params):
    """作废本次的单（冲回库存），两件物料恢复成没有库存卡。"""
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import documents
frappe.set_user("Administrator")
names = frappe.get_all("ERP Stock Entry", filters={{"reason": ["like", {params['tag']!r} + " %"], "status": "submitted"}}, pluck="name", order_by="creation desc")
for name in names:
    try:
        documents.void_entry(name)
    except Exception:
        frappe.db.rollback()
for item in ({params['a']['product']!r}, {params['b']['product']!r}):
    frappe.db.set_value("ERP Product", item, "stock_card", None, update_modified=False)
frappe.db.commit()
print(json.dumps({{"voided": len(names)}}))
""")
