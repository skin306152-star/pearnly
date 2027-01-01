"""流程用例：手机拍照时整页被系统回收，填着的库存单不丢（D-159，12-27 三星实测）。

页面（库存岗位，入库）：弹窗填两行、第一行附好图；给第二行点附图、上传框开着时重载整页（浏览器被回收后就是这样回来的）→
直接打开填好的整页，两行、数量、备注、已附的图都在；没提交前再重载一次仍在；提交只出一张单、浏览器里那份删掉、回列表不再填出来。
取消上传框、关掉弹窗后重载：不填。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp_stock_line_card as photo  # noqa: E402
from erp_lib import js_value  # noqa: E402

TITLE = "ERP 库存单拍照时页面被回收，重载后填回，只出一张单"
RELOAD = "setTimeout(()=>location.reload(),0); return true;"
ROUTE = "pearnly-stock-in"
KEPT = "const kept=()=>Object.keys(localStorage).filter(k=>k.startsWith('pearnly.photo-draft:'));"


def prepare(lab, manifest):
    return photo.prepare(lab, manifest)


def steps(params, camera_code=None):
    a, b = params["a"], params["b"]
    ja, sa, jb, sb, wh = js_value(a["product"]), js_value(a["scan"]), js_value(b["product"]), js_value(b["scan"]), js_value(params["wh"])
    tag = params["tag"]
    head = photo.JS + photo.PHOTO + KEPT
    look = """
const page=await until(()=>frappe.get_route()[1]==='new'&&pageOf('pearnly-stock-in'),25000); if(!page) return {error:'not on the full page',route:frappe.get_route(),kept:kept()};
await until(()=>page.querySelectorAll('.pearnly-line-editor .section-head').length===2,20000); await idle(); await sleep(800);
const texts=name=>[...page.querySelectorAll(`.pearnly-line-editor [data-fieldname="${name}"] input`)].map(i=>i.value);
const imgs=()=>[...page.querySelectorAll('.pearnly-line-editor [data-fieldname="photo_view"] img')].filter(i=>i.src);
await until(()=>imgs().length===1&&imgs()[0].naturalWidth,20000);
const out={qty:texts('qty').map(Number),products:texts('product').filter(Boolean).length,photos:imgs().map(i=>i.naturalWidth),kept:kept().length,
  reason:(page.querySelector('[data-fieldname="reason"] textarea')||{}).value};"""
    return [
        {"name": "填到一半去拍照", "shot": True, "js": head + f"""
const d=await open('{ROUTE}'); if(!d) return {{error:'no dialog'}}; const out={{}}; await d.set_value('reason','{tag} lost');
const l=entryLines(d)[0]; out.a=await fill(l,{sa},{ja},7,{wh}); await l.set_value('unit_cost',10); out.photo=await attach(l,'#16a085','KEPT'); await sleep(600); out.after_photo=kept().length;
d.fields_dict.add_line.$input.trigger('click'); await until(()=>entryLines(d).length===2,8000); await idle(); const m=entryLines(d)[1];
out.b=await fill(m,{sb},{jb},4,{wh}); await m.set_value('unit_cost',5); await m.set_value('qty',null); await idle();  // 清空的数量填回来还是空的，不变回默认的 1
m.fields_dict.photo_view.$wrapper.find('.btn-attach')[0].click(); await until(()=>all('.modal.show').find(x=>x.querySelector('.file-uploader')),15000); await sleep(300);
out.while_open=kept().length; return out;"""},
        {"name": "页面被回收", "wait_ms": 6000, "js": RELOAD},
        {"name": "填回来了", "shot": True, "js": head + look + " return out;"},
        {"name": "没提交又被回收", "wait_ms": 6000, "js": RELOAD},
        {"name": "切走就不留", "js": head + look + """
const key=kept()[0], saved=localStorage.getItem(key); frappe.set_route('pearnly-stock-out'); await until(()=>pageOf('pearnly-stock-out'),20000); await sleep(600);
const gone=kept().length; localStorage.setItem(key,saved); return {gone};"""},
        {"name": "放回那份再开", "wait_ms": 6000, "js": f"setTimeout(()=>{{location.href='/desk/{ROUTE}';}},0); return true;"},
        {"name": "还在，提交", "js": head + look + """
setInput([...page.querySelectorAll('.pearnly-line-editor [data-fieldname="qty"] input')][1],'4'); await sleep(400); await idle();
all('.page-head .primary-action, .page-head .btn-primary',page)[0].click(); out.submitted=!!await until(()=>frappe.get_route().length===1,30000); await idle(); out.msg=msg(); out.left=kept().length; return out;"""},
        {"name": "交了再开", "wait_ms": 6000, "js": RELOAD},
        {"name": "取消拍照", "js": head + f"""
const out={{route:frappe.get_route().length}}; const d=await open('{ROUTE}'); if(!d) return {{...out,error:'no dialog'}}; const l=entryLines(d)[0]; await fill(l,{sa},{ja},1,{wh});
l.fields_dict.photo_view.$wrapper.find('.btn-attach')[0].click(); const up=await until(()=>all('.modal.show').find(x=>x.querySelector('.file-uploader')),15000); await sleep(400); out.open=kept().length;
$(up).modal('hide'); await sleep(900); out.closed=kept().length; return out;"""},
        {"name": "取消后重载", "wait_ms": 6000, "js": RELOAD},
        {"name": "不填", "js": head + "await idle(); await sleep(1500); return {route:frappe.get_route(),kept:kept().length};"},
    ]


def judge(params, results, camera_code=None):
    by = {row.get("step"): row.get("value") or {} for row in results}
    first, back, left, again, cancel, none = (by.get(name) or {} for name in ("填到一半去拍照", "填回来了", "切走就不留", "还在，提交", "取消拍照", "不填"))

    def whole(seen):
        return seen.get("qty") == [7, 0] and seen.get("products") == 2 and seen.get("photos") == [1024] and seen.get("reason") == params["tag"] + " lost"

    return [
        {"case": "附好一张图后浏览器里不留；上传框开着时存着一份", "seen": first,
         "ok": first.get("a") is True and first.get("b") is True and first.get("photo") == "1024x768" and first.get("after_photo") == 0 and first.get("while_open") == 1},
        {"case": "重载后直接打开填好的整页：两行、数量、备注、已附的图都在", "seen": back, "ok": whole(back) and back.get("kept") == 1},
        {"case": "填回来后切到别的页面：浏览器里那份当场删掉", "seen": left, "ok": left.get("gone") == 0},
        {"case": "没提交又重载一次仍在；提交成功后删掉", "seen": again, "ok": whole(again) and again.get("submitted") is True and again.get("left") == 0},
        {"case": "交了再开停在列表；取消上传框就删", "seen": cancel,
         "ok": cancel.get("route") == 1 and cancel.get("open") == 1 and cancel.get("closed") == 0},
        {"case": "取消后重载不填", "seen": none, "ok": none.get("route") == [ROUTE] and none.get("kept") == 0},
    ]


def verify(lab, manifest, params, camera_code=None):
    found = lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP Stock Entry", filters={{"reason": {params['tag'] + ' lost'!r}}}, fields=["name", "status"])
print(json.dumps({{"rows": [[r.status, [[l.product, l.qty, bool(l.stock_card)] for l in frappe.get_all("ERP Stock Entry Line", filters={{"parent": r.name}}, fields=["product", "qty", "stock_card"], order_by="idx asc")]] for r in rows]}}))
""")
    # 同一次提交再来一遍、还带着已经挂上的附件（回应丢了，重载后再交）：认出是那一张，不说没有权限（12-28）
    again = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import api
frappe.set_user("stock@erp.regression")
file = frappe.get_doc({{"doctype": "File", "file_name": "{params['tag']}-again.txt", "is_private": 1, "content": b"again {params['tag']}"}}).insert(ignore_permissions=True)
frappe.db.commit()
args = dict(direction="in", posting_date=frappe.utils.nowdate(), submit=1, reason="{params['tag']} again", dedupe_key="web:{params['tag']}", attachments=json.dumps([file.name]),
            lines=json.dumps([{{"product": {params['a']['product']!r}, "qty": 1, "unit_cost": 1, "warehouse": {params['wh']!r}}}]))
made = [api.api_create_stock_entry(**args)["name"] for _ in range(2)]
print(json.dumps({{"made": made, "files": frappe.db.count("File", {{"attached_to_doctype": "ERP Stock Entry", "attached_to_name": made[0]}})}}))
""")
    want = [["submitted", [[params["a"]["product"], 7, True], [params["b"]["product"], 4, False]]]]
    return [{"case": "库里只有一张单，两行、数量、图对得上", "seen": json.dumps(found, ensure_ascii=False), "ok": found["rows"] == want},
            {"case": "带附件的同一次提交再来一遍：回已建的那张", "seen": again, "ok": again["made"][0] == again["made"][1] and again["files"] == 1}]
