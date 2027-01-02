"""流程用例：ERP 物料页直接添加 / 更换库存卡（用户 2027-01-02）：与四种库存单明细行上附的合成五个来源，最新的一张是当前，物料弹窗与库存页一起变。

页面（管理员，真后台任务）：新建弹窗带一张建物料 → 库存入 1 件 → 物料弹窗换成第二张 → 库存页网格右格是它 → 入库单这一行附第三张、提交 →
物料弹窗与库存页都变成第三张；整页一次建多件的表格也能传；另一件加上物料图片，再把图片与库存卡都清除、保存，重新打开两格都空。
库里与服务端：两种来源合着数只留最近 3 张、物料名下当前只有一条；晚到的旧单不盖后来在物料页换的；打开弹窗以后别人换过，把旧地址带回来不算换；
别人的文件、单据上的文件不算换；清掉的真删、旧单据重跑不带回来、单据自己那一行的还在，再加一张又是当前；两件并成一件：库存卡取两件里最新的，物料图片留下的那件
没有才用另一件的，重跑不变，后来清掉的不带回来；按台管理的物料跳过；只有收银等没有物料权限的人改不了；物料图片不跟着变；每天那趟没有要清的。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp_product_photo as photo  # noqa: E402
import erp_stock_line_card as line  # noqa: E402
from erp_lib import js_value, warehouses  # noqa: E402

TITLE = "ERP 物料页添加 / 更换库存卡：五个来源最新的一张是当前，物料弹窗与库存页一起变，只留最近 3 张"
LINE = line.PHOTO.replace("const paint=", "const paintLine=").replace("await paint(color,mark)", "await paintLine(color,mark)")


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    lab.set_fields(manifest["site"], "ERP Company", company, {"company_type": "general", "express_enabled": 0})
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression"); companies.set_active_company({company!r}); frappe.db.commit()
print("{{}}")
""")
    return {"company": company, "tag": "flow item card " + uuid.uuid4().hex[:6], "wh": warehouses(manifest)[0]["name"], "cases": []}


def _help(name):
    return photo.HELP + f"""
const openItem=async()=>{{frappe.set_route('pearnly-products');await until(()=>frappe.get_route().join('/')==='pearnly-products'&&pageOf('pearnly-products')&&cur_page?.page?.page?.fields_dict?.search,25000);await idle();await sleep(600);
  cur_page.page.page.fields_dict.search.set_value({js_value(name)});await sleep(900);await idle();
  const row=await until(()=>all('.list-row-container .list-row').find(r=>r.textContent.includes({js_value(name)})),15000);if(!row)return null;(row.querySelector('[data-product-row]')||row).click();
  const d=await until(()=>window.cur_dialog&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.stock_card&&cur_dialog,15000);await idle();return d;}};
const save=async d=>{{d.get_primary_btn().click();const ok=await until(()=>!vis(d.$wrapper[0]),20000);await idle();return !!ok;}};
const color=i=>{{const c=document.createElement('canvas');c.width=c.height=1;const x=c.getContext('2d');x.drawImage(i,2,2,1,1,0,0,1,1);const [r,g,b]=x.getImageData(0,0,1,1).data;return r>g&&r>b?'red':g>b?'green':'blue';}};
const inGrid=async()=>{{frappe.set_route('pearnly-inventory');const view=()=>all('.pearnly-view-switch [data-view=grid]')[0];await until(()=>frappe.get_route()[0]==='pearnly-inventory'&&pageOf('pearnly-inventory')&&view(),25000);await idle();await sleep(1200);
  if(!view().classList.contains('active'))view().click();await idle();const s=cur_page.page.page.fields_dict.search;await s.set_value('');await sleep(300);await s.set_value({js_value(name)});await sleep(900);await idle();
  const img=await until(()=>{{const i=all('img',pageOf('pearnly-inventory')).filter(i=>i.naturalWidth>100);return i.length&&i;}},15000);return (img||[]).map(color);}};
"""


def steps(params, camera_code=None):
    one, two = params["tag"] + " one", params["tag"] + " two"
    H = _help(one)
    return [
        {"name": "新建带一张", "js": H + f"""
await until(()=>pageOf('pearnly-products')&&all('.page-head .primary-action, .page-head .btn-primary').length,25000); await idle(); all('.page-head .primary-action, .page-head .btn-primary')[0].click();
const d=await until(()=>window.cur_dialog&&vis(cur_dialog.$wrapper[0])&&cur_dialog.fields_dict.stock_card&&cur_dialog,15000); if(!d) return {{error:'no dialog'}}; await idle();
await d.set_value('product_name',{js_value(one)}); await d.set_value('unit','ชิ้น'); const f=d.fields_dict.stock_card; const out=await upload(button(f),'#2040c0'); out.width=await shown(f); out.saved=await save(d); return out;"""},
        {"name": "入一件", "js": line.JS + LINE + f"""
const d=await open('pearnly-stock-in'); if(!d) return {{error:'no dialog'}}; await d.set_value('reason',{js_value(params['tag'])}); const l=entryLines(d)[0]; const found=await frappe.db.get_value('ERP Product',{{product_name:{js_value(one)}}},['name','code']);
const out={{filled:await fill(l,found.message.code,found.message.name,1,{js_value(params['wh'])})}}; await l.set_value('unit_cost',10); out.ok=await submit(d); out.msg=msg(); return out;"""},
        {"name": "弹窗更换", "shot": True, "js": H + "const d=await openItem(); if(!d) return {error:'no dialog'}; const f=d.fields_dict.stock_card; const out={before:await shown(f)}; out.was=color(f.$wrapper.find('.attached-file-link img')[0]); await clear(f); Object.assign(out,await upload(button(f),'#20a040')); out.after=await shown(f); out.saved=await save(d); return out;"},
        {"name": "库存页一", "shot": True, "js": H + "return {cards: await inGrid()};"},
        {"name": "入库单附第三张", "js": line.JS + LINE + f"""
const d=await open('pearnly-stock-in'); await d.set_value('reason',{js_value(params['tag'])}); const l=entryLines(d)[0]; const found=await frappe.db.get_value('ERP Product',{{product_name:{js_value(one)}}},['name','code']);
const out={{filled:await fill(l,found.message.code,found.message.name,1,{js_value(params['wh'])})}}; await l.set_value('unit_cost',10); out.photo=await attach(l,'#c02020','THREE'); out.ok=await submit(d); out.msg=msg();
const at=Date.now(); const old=(await call('pearnly_erp_portal.products.service.api_get_product',{{name:found.message.name}},'GET')).stock_card; out.moved=!!await until(async()=>(await call('pearnly_erp_portal.products.service.api_get_product',{{name:found.message.name}},'GET')).stock_card!==old||Date.now()-at>6000,8000); return out;"""},
        {"name": "弹窗跟着变", "shot": True, "js": H + "const d=await openItem(); const f=d.fields_dict.stock_card; const out={width:await shown(f)}; out.now=color(f.$wrapper.find('.attached-file-link img')[0]); const opened=[], real=window.open; window.open=(...a)=>{opened.push(a[0]);return null;}; f.$wrapper.find('.attached-file-link img')[0].click(); out.big=!!await until(()=>document.querySelector('.pswp--open .pswp__img')?.naturalWidth===1024,15000); await sleep(600); window.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); out.shut=!!await until(()=>!document.querySelector('.pswp--open'),5000); window.open=real; out.stays=!opened.length&&vis(d.$wrapper[0]); out.saved=await save(d); return out;"},
        {"name": "库存页二", "shot": True, "js": H + "return {cards: await inGrid()};"},
        {"name": "整页表格", "js": H + f"""
frappe.set_route('pearnly-products','new'); const fg=await until(()=>window.__all.find(f=>f.fields_dict&&f.fields_dict.products&&$(f.wrapper).is(':visible')),25000); if(!fg) return {{error:'no full page'}}; await idle();
const grid=fg.fields_dict.products.grid; if(!grid.df.data.length) grid.add_new_row(); await sleep(400); Object.assign(grid.df.data[0],{{product_name:{js_value(two)},unit:'ชิ้น'}}); grid.refresh(); await sleep(400);
const row=grid.grid_rows[0]; row.toggle_view(true); const f=await until(()=>row.grid_form&&row.grid_form.fields_dict.stock_card,10000); if(!f) return {{error:'no card cell'}}; await sleep(400);
const out=await upload(button(f),'#8e44ad'); out.value=!!grid.df.data[0].stock_card; row.toggle_view(false); await sleep(300);
all('.page-head .primary-action, .page-head .btn-primary',pageOf('pearnly-products'))[0].click(); out.saved=!!await until(()=>frappe.get_route().join('/')!=='pearnly-products/new',25000); await idle(); return out;"""},
        {"name": "加图片", "js": _help(two) + "const d=await openItem(); if(!d) return {error:'no dialog'}; const f=d.fields_dict.image_url; const out=await upload(button(f),'#806020'); out.width=await shown(f); out.reload=vis(f.$wrapper.find('[data-action=\"reload_attachment\"]')[0]); out.saved=await save(d); return out;"},
        {"name": "两格清除", "js": _help(two) + "const d=await openItem(); const out={}; for(const k of ['image_url','stock_card']){const f=d.fields_dict[k]; out[k]=await shown(f); await clear(f);} out.saved=await save(d); return out;"},
        {"name": "清除后打开", "shot": True, "js": _help(two) + "const d=await openItem(); const out={}; for(const k of ['image_url','stock_card']){const f=d.fields_dict[k]; out[k]=[f.get_value()||'',vis(button(f))];} d.hide(); return out;"},
    ]


def judge(params, results, camera_code=None):
    by = {row.get("step"): row.get("value") or {} for row in results}
    new, stock, change, one, entry, dialog, two, page = (by.get(name) or {} for name in ("新建带一张", "入一件", "弹窗更换", "库存页一", "入库单附第三张", "弹窗跟着变", "库存页二", "整页表格"))
    image, clear, gone = (by.get(name) or {} for name in ("加图片", "两格清除", "清除后打开"))
    return [
        {"case": "新建弹窗能带一张库存卡，出缩略图、保存", "seen": new, "ok": new.get("width") == 1024 and new.get("saved") is True},
        {"case": "物料弹窗打开是那一张，清除后换成第二张、保存", "seen": [stock, change],
         "ok": stock.get("ok") is True and change.get("was") == "blue" and change.get("after") == 1024 and change.get("saved") is True},
        {"case": "库存页右格是第二张", "seen": one, "ok": one.get("cards") == ["green"]},
        {"case": "入库单这一行附第三张、提交后，物料弹窗变成它；点图在本页看大图；没换就保存不动它", "seen": [entry, dialog],
         "ok": entry.get("ok") is True and dialog.get("now") == "red" and all(dialog.get(key) is True for key in ("big", "shut", "stays", "saved"))},
        {"case": "库存页也变成第三张", "seen": two, "ok": two.get("cards") == ["red"]},
        {"case": "整页一次建多件的表格也能传", "seen": page, "ok": page.get("value") is True and page.get("saved") is True},
        {"case": "物料图片与库存卡都清除、保存，重新打开两格都空、都能再添加（用户 01-02：删就真删）；图片格没有点了没反应的按钮", "seen": [image, clear, gone],
         "ok": image.get("saved") is True and image.get("reload") is False and clear.get("image_url") and clear.get("stock_card") and clear.get("saved") is True
         and gone.get("image_url") == gone.get("stock_card") == ["", True]},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import io, time, uuid
from PIL import Image
from pearnly_erp_portal.inventory import api
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import photo_retention as retention, service, stock_card as cards
ADMIN, CO, TAG, WH = "admin@erp.regression", {params['company']!r}, {params['tag']!r}, {params['wh']!r}
ONE, TWO = (frappe.db.get_value("ERP Product", {{"product_name": TAG + end}}, "name") for end in (" one", " two"))
def photo(user=ADMIN):
    who = frappe.session.user; frappe.set_user(user)
    box = io.BytesIO(); Image.effect_noise((320, 240), 90).convert("RGB").save(box, "JPEG")
    doc = frappe.get_doc({{"doctype": "File", "file_name": uuid.uuid4().hex + ".jpg", "is_private": 1, "content": box.getvalue()}}).insert(ignore_permissions=True)
    frappe.db.commit(); frappe.set_user(who); return doc
def now(): return frappe.db.get_value("ERP Product", ONE, ["stock_card", "image_url"])
def hash_now(): return frappe.db.get_value("File", {{"attached_to_name": ONE, "attached_to_field": "stock_card", "file_url": now()[0]}}, "content_hash")
def files(field): return frappe.db.count("File", {{"attached_to_doctype": "ERP Product", "attached_to_name": ONE, "attached_to_field": field}})
def quiet(end=None):
    end = time.time() + 20
    while time.time() < end:
        frappe.db.commit()
        if ONE not in retention.over_limit(): return True
        time.sleep(0.3)
    return False
def refused(**changes):
    try: service.update_product(ONE, **changes); return ""
    except frappe.PermissionError: frappe.db.rollback(); return "refused"
frappe.set_user(ADMIN); companies.set_active_company(CO); frappe.db.commit()
out = {{"sources": [files("stock_card_item"), files("stock_card")], "two": [frappe.db.get_value("ERP Product", TWO, ["stock_card", "image_url"]) == (None, None), 0], "picture": now()[1] or ""}}
entry = api.api_create_stock_entry(direction="in", posting_date=frappe.utils.today(), submit=1, lines=json.dumps([{{"product": ONE, "qty": 1, "unit_cost": 1, "warehouse": WH, "photo": photo().name}}]))["name"]
time.sleep(2); frappe.db.commit()
stale = now()[0]
p4 = photo(); service.update_product(ONE, stock_card=p4.file_url); out["direct"] = hash_now() == p4.content_hash
cards.update_from_entry(entry); frappe.db.commit(); out["late_entry_keeps"] = hash_now() == p4.content_hash
service.update_product(ONE, stock_card=stale, attribute="x"); out["stale_ignored"] = hash_now() == p4.content_hash
p5 = photo(); service.update_product(ONE, stock_card=p5.file_url)
out["settled"] = quiet()
out["sources_after"] = len(retention._cards(ONE)); out["current_copies"] = files("stock_card"); out["newest"] = hash_now() == p5.content_hash
out["first_gone"] = not frappe.db.exists("File", frappe.db.get_value("ERP Stock Entry Line", {{"parent": ["in", frappe.get_all("ERP Stock Entry", filters={{"reason": TAG}}, pluck="name")], "stock_card": ["is", "set"]}}, "stock_card"))
theirs = photo("stock@erp.regression"); out["others_file"] = [refused(stock_card=theirs.file_url), hash_now() == p5.content_hash, frappe.db.get_value("File", theirs.name, "attached_to_name")]
on_entry = frappe.db.get_value("File", frappe.db.get_value("ERP Stock Entry Line", {{"parent": entry}}, "stock_card"), "file_url")
out["entry_file"] = [refused(stock_card=on_entry), hash_now() == p5.content_hash, None]
frappe.set_user("cashier@erp.regression"); mine = photo("cashier@erp.regression"); out["no_right"] = refused(stock_card=mine.file_url)
frappe.set_user(ADMIN)
frappe.db.set_value("ERP Company", CO, "company_type", "vehicle", update_modified=False); frappe.db.set_value("ERP Product", ONE, "track_serial", 1, update_modified=False); frappe.clear_cache(); frappe.db.commit()
p6 = photo(); service.update_product(ONE, stock_card=p6.file_url); out["tracked_skipped"] = hash_now() == p5.content_hash
frappe.db.set_value("ERP Company", CO, "company_type", "general", update_modified=False); frappe.db.set_value("ERP Product", ONE, "track_serial", 0, update_modified=False); frappe.clear_cache(); frappe.db.commit()
out["picture_same"] = (now()[1] or "") == out["picture"]
def files_of(product): return frappe.db.count("File", {{"attached_to_doctype": "ERP Product", "attached_to_name": product}})
def wait(check):
    end = time.time() + 20
    while time.time() < end:
        frappe.db.commit()
        if check(): return True
        time.sleep(0.3)
    return False
def card_of(product): return frappe.db.get_value("File", {{"attached_to_name": product, "attached_to_field": "stock_card", "file_url": frappe.db.get_value("ERP Product", product, "stock_card") or "-"}}, "content_hash")
wait(lambda: files_of(TWO) == 0); out["two"][1] = files_of(TWO)
# 清掉：物料名下真删，单据行上的还在，旧单据重跑不带回来；再加一张又是当前
line_file = frappe.db.get_value("ERP Stock Entry Line", {{"parent": entry}}, "stock_card")
service.update_product(ONE, stock_card=""); out["cleared"] = [now()[0] or "", wait(lambda: files_of(ONE) == 0), bool(frappe.db.exists("File", line_file))]
cards.update_from_entry(entry); frappe.db.commit(); out["old_entry_after_clear"] = now()[0] or ""
p7 = photo(); service.update_product(ONE, stock_card=p7.file_url); out["again"] = hash_now() == p7.content_hash
# 两件并成一件
def item(end): return service.create_product(product_name=TAG + end, unit="ชิ้น")["name"]
G, S, C = item(" gone"), item(" stays"), item(" cleared")
s1 = photo(); service.update_product(S, stock_card=s1.file_url); g1, pic = photo(), photo(); service.update_product(G, stock_card=g1.file_url, image_url=pic.file_url)
c1 = photo(); service.update_product(C, stock_card=c1.file_url); service.update_product(C, stock_card="")
cards.merged(G, S); cards.merged(G, S); frappe.db.commit()
out["merged"] = [card_of(S) == g1.content_hash, bool(frappe.db.get_value("ERP Product", S, "image_url")), len(retention._cards(S)), files_of(S)]
# 存放处连不上：图照样带过去、要求重试，恢复后再跑清掉多的
from pearnly_core.execution.errors import Deferred
from pearnly_core.originals import registered
D, E = item(" gone two"), item(" stays two")
for _round in range(3): d = photo(); service.update_product(D, stock_card=d.file_url)
# E 换图时排的那趟后台清理不排：它晚跑，会赶在下面「断开」之前把多的清掉，那一趟就没有东西要重试（01-02 全套里碰上一次）
queue, retention.queue = retention.queue, lambda product: None
e1 = photo(); service.update_product(E, stock_card=e1.file_url); retention.queue = queue; d = photo(); service.update_product(D, stock_card=d.file_url); wait(lambda: D not in retention.over_limit())
def down(*args, **kwargs): raise Deferred("oracle_unreachable", 10)
real, registered.discard = registered.discard, down
try: cards.merged(D, E); told = ""
except frappe.RetryBackgroundJobError: told = "retry"
registered.discard = real
out["store_down"] = [told, card_of(E) == d.content_hash]
cards.merged(D, E); out["store_back"] = [card_of(E) == d.content_hash, len(retention._cards(E)), files_of(E)]
s2, own = photo(), photo(); service.update_product(S, stock_card=s2.file_url, image_url=own.file_url); kept = frappe.db.get_value("ERP Product", S, "image_url")
cards.merged(G, S); frappe.db.commit(); out["newer_stays"] = [card_of(S) == s2.content_hash, frappe.db.get_value("ERP Product", S, "image_url") == kept]
cards.merged(G, C); frappe.db.commit(); out["cleared_later_stays"] = frappe.db.get_value("ERP Product", C, "stock_card") or ""
out["over"] = [name for name in (ONE, TWO, G, S, C) if not wait(lambda: name not in retention.over_limit())]
for file in (theirs, mine, p6): frappe.delete_doc("File", file.name, ignore_permissions=True, force=True)
frappe.db.commit()
print(json.dumps(out))
""")
    ok = got.get
    return [
        {"case": "页面上三张：两张从物料页、一张从单据，物料名下当前只有一条；清除了的那件两格都空、文件真删", "seen": got, "ok": ok("sources") == [2, 1] and ok("two") == [True, 0]},
        {"case": "清掉：物料名下真删、单据行上的还在、旧单据重跑不带回来；再加一张又是当前", "seen": got,
         "ok": ok("cleared") == ["", True, True] and ok("old_entry_after_clear") == "" and ok("again")},
        {"case": "并成一件时存放处连不上：图照样带过去、要求重试；恢复后只剩最近 3 张", "seen": got,
         "ok": ok("store_down") == ["retry", True] and ok("store_back") == [True, 3, 4]},
        {"case": "并成一件：取两件里最新的库存卡、没有图片才用另一件的，重跑不变；更新的、后来清掉的不被盖；没有多留的", "seen": got,
         "ok": ok("merged") == [True, True, 2, 4] and ok("newer_stays") == [True, True] and ok("cleared_later_stays") == "" and ok("over") == []},
        {"case": "物料页换的是当前；晚到的旧单、带回来的旧地址都不盖它", "seen": got, "ok": ok("direct") and ok("late_entry_keeps") and ok("stale_ignored")},
        {"case": "两种来源合着只留最近 3 张，更早的真删，当前是最后那张", "seen": got,
         "ok": ok("settled") and ok("sources_after") == 3 and ok("current_copies") == 1 and ok("newest") and ok("first_gone")},
        {"case": "别人的文件、单据上的文件不算换，也不挪走；没有物料权限的人被拒", "seen": got,
         "ok": ok("others_file") == ok("entry_file") == ["", True, None] and ok("no_right") == "refused"},
        {"case": "按台管理的物料跳过；物料图片没跟着变", "seen": got, "ok": ok("tracked_skipped") and ok("picture_same")},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
frappe.db.set_value("ERP Product", {{"product_name": ["like", {params['tag'] + '%'!r}]}}, {{"is_active": 0}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
