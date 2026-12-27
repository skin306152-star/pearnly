"""流程用例：手机拍照时整页被系统回收，填着的采购单、销售单不丢（D-159 按类补齐，12-28；库存单见 `erp_stock_photo_draft`）。

采购、销售各走一遍，都是「手动录入」：填两行只记账的明细、未付，附好一张图；再打开上传框、开着时重载整页（浏览器被回收后就是这样回来的）→
两行、数量、单价、发票号、未付、已附的图都在；删掉那张附件后再重载一次 → 单还在、删掉的图没有带回；提交只出一张单，浏览器里那份删掉；
再开新建页是空的。打开上传框又取消、重载：不填。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, company as dataset_company, js_value, void_documents  # noqa: E402
from erp_purchase_create import CAPTURE  # noqa: E402

TITLE = "ERP 采购、销售录入时拍照页面被回收：重载后填回，删掉的图不带回，只出一张单"
PAGES = {"purchase": ("pearnly-purchase", "Purchase Document", "Purchase Line", "stock_in"),
         "sales": ("pearnly-sales", "ERP Sales Document", "ERP Sales Document Line", "stock_out")}
RELOAD = "setTimeout(()=>location.reload(),0); return true;"


def prepare(lab, manifest):
    company, tag = dataset_company(manifest), uuid.uuid4().hex[:8]
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})
    return {**lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies, customers
from pearnly_erp_portal.purchasing import suppliers
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
made = suppliers.create_supplier(supplier_name="flow draft {tag}")["name"]
buyer = customers.create_customer(customer_name="flow draft {tag}")["name"]
frappe.db.commit()
print(json.dumps({{"supplier": made, "customer": buyer}}))
"""), "tag": tag, "company": company, "cases": []}


HEAD = JS + CAPTURE + """
const kept=()=>Object.keys(localStorage).filter(k=>k.startsWith('pearnly.photo-draft:')).length;
const button=(page,name)=>page.querySelector(`[data-fieldname="${name}"] button, button[data-fieldname="${name}"]`);
const box=()=>until(()=>all('.modal.show').find(m=>m.querySelector('.file-uploader input[type=file]')),15000);
const files=page=>[...page.querySelectorAll('[data-fieldname="attachment_list"] .list-row-container')].filter(r=>!r.querySelector('.list-row-head')).length;
const rows=page=>{const lines=page.querySelector('[data-fieldname="lines"]'); const of=n=>[...lines.querySelectorAll(`[data-fieldname="${n}"] input`)].map(i=>i.value);
  return {names:of('entry_choice'),qty:of('qty').map(Number),price:of('unit_price').map(v=>Number(String(v).replace(/,/g,''))),vat:of('vat_rate')};};
const by_hand=async()=>{const way=await until(()=>window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.entry_manual).pop(),20000); await way.set_value('entry_manual',1); await idle();};
const seen=page=>({...rows(page),paid:page.querySelector('[data-fieldname="is_paid"] input').checked,no:page.querySelector('[data-fieldname="doc_no"] input, [data-fieldname="doc_no"] textarea')?.value,files:files(page),kept:kept(),route:frappe.get_route().join('/')});
"""


def _steps(kind, params):
    route, _doctype, _line, stock = PAGES[kind]
    tag = params["tag"]
    head = {"is_paid": 0, "doc_kind": "receipt" if kind == "sales" else "purchase_invoice",
            **({"supplier": params["supplier"], "supplier_name": f"flow draft {tag}", "doc_no": f"DR-{tag}"} if kind == "purchase" else {"customer": params["customer"], "buyer_name": f"flow draft {tag}", "party_type": "company"})}
    ready = f"const page=await until(()=>frappe.get_route()[1]==='new'&&pageOf('{route}')&&pageOf('{route}').querySelector('[data-fieldname=\"lines\"]')&&pageOf('{route}'),25000); if(!page) return {{error:'no form',route:frappe.get_route()}}; await idle(); await sleep(1200); await idle();"
    return [
        {"name": f"{kind} 填好附图再拍", "shot": True, "js": HEAD + f"""
window.__fgs.length=0; frappe.set_route('{route}','new'); {ready}
await by_hand();
const form=window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.add_line).pop(); await form.set_values({js_value(head)}); await idle();
const lines=()=>window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.{stock}&&f.fields_dict.qty&&document.contains(f.wrapper[0]||f.wrapper));
await lines()[0].set_values({{description:'line A {tag}',qty:3,unit_price:100,{stock}:0}}); form.fields_dict.add_line.$input.trigger('click'); await until(()=>lines().length===2,8000); await idle();
await lines()[1].set_values({{description:'line B {tag}',qty:2,unit_price:50.5,{stock}:0}}); await idle(); if(lines()[1].fields_dict.vat_rate) await lines()[1].set_value('vat_rate',null); await idle(); await sleep(800);
const out={{blank:kept(),vat:rows(page).vat}}; button(page,'upload').click(); let up=await box(); if(!up) return {{...out,error:'no uploader'}}; await sleep(400); out.open=kept();
const bad=new DataTransfer(); bad.items.add(new File([new Uint8Array(300).fill(7)],'broken.jpg',{{type:'image/jpeg'}})); const take=up.querySelector('input[type=file]'); take.files=bad.files; take.dispatchEvent(new Event('change',{{bubbles:true}})); await sleep(600);
(await until(()=>[...up.querySelectorAll('.btn-primary')].find(b=>vis(b)&&!b.disabled),10000)).click(); await until(()=>/JPEG|重新发送/.test(up.innerText),20000); out.broken=up.innerText.replace(/\\s+/g,' ').trim(); $(up).modal('hide'); await sleep(900); out.cancelled=[files(page),kept()];
button(page,'upload').click(); up=await box(); await sleep(400);
const c=document.createElement('canvas'); c.width=c.height=64; const blob=await new Promise(done=>c.toBlob(done,'image/png')); const dt=new DataTransfer(); dt.items.add(new File([blob],'draft.png',{{type:'image/png'}}));
const input=up.querySelector('input[type=file]'); input.files=dt.files; input.dispatchEvent(new Event('change',{{bubbles:true}})); await sleep(600);
(await until(()=>[...up.querySelectorAll('.btn-primary')].find(b=>vis(b)&&!b.disabled),10000)).click(); await until(()=>files(page)===1,25000); await sleep(900); out.sent=[files(page),kept()];
button(page,'upload').click(); up=await box(); await sleep(400); out.again=kept(); return out;"""},
        {"name": f"{kind} 页面被回收", "wait_ms": 6000, "js": RELOAD},
        {"name": f"{kind} 填回来，删掉附件", "shot": True, "js": HEAD + ready + f"""
const out={{back:seen(page)}}; const row=[...page.querySelectorAll('[data-fieldname="attachment_list"] .list-row-container')].find(r=>!r.querySelector('.list-row-head'));
const drop=row&&[...row.querySelectorAll('button, a, .btn')].find(b=>/删除|delete/i.test((b.title||'')+(b.getAttribute('aria-label')||'')+b.innerText+(b.dataset.action||''))); if(!drop) return {{...out,error:'no delete on the attachment',html:row&&row.outerHTML.slice(0,900)}};
drop.click(); const ask=await until(()=>all('.modal.show .btn-primary')[0],8000); await sleep(400); ask.click(); await until(()=>files(page)===0,15000); await idle(); await sleep(600); out.dropped=files(page); return out;"""},
        {"name": f"{kind} 又被回收", "wait_ms": 6000, "js": RELOAD},
        {"name": f"{kind} 还在，提交", "shot": True, "js": HEAD + ready + f"""
const out={{back:seen(page)}}; all('.page-head .primary-action, .page-head .btn-primary',page)[0].click();
out.submitted=!!await until(()=>frappe.get_route()[1]&&frappe.get_route()[1]!=='new',40000); await idle(); out.msg=msg(); out.left=kept(); out.doc=frappe.get_route()[1]; return out;"""},
        {"name": f"{kind} 再开新建，取消拍照", "js": HEAD + f"""
frappe.set_route('{route}'); await until(()=>frappe.get_route().length===1,15000); await idle(); window.__fgs.length=0; frappe.set_route('{route}','new'); {ready} const out={{fresh:seen(page)}}; await by_hand();
button(page,'upload').click(); const up=await box(); await sleep(400); out.open=kept(); $(up).modal('hide'); await sleep(900); out.closed=kept(); return out;"""},
        {"name": f"{kind} 取消后重载", "wait_ms": 6000, "js": RELOAD},
        {"name": f"{kind} 不填", "js": HEAD + ready + "return seen(page);"},
    ]


def steps(params, camera_code=None):
    return [step for kind in PAGES for step in _steps(kind, params)]


def judge(params, results, camera_code=None):
    by = {row.get("step"): row.get("value") or {} for row in results}
    checks, tag = [], params["tag"]
    for kind in PAGES:
        first, back, again, fresh, none = (by.get(f"{kind} {name}") or {} for name in ("填好附图再拍", "填回来，删掉附件", "还在，提交", "再开新建，取消拍照", "不填"))

        def whole(seen, files):
            return (seen.get("names") == [f"line A {tag}", f"line B {tag}"] and seen.get("qty") == [3, 2] and seen.get("price") == [100, 50.5] and seen.get("paid") is False
                    and (kind == "sales" or seen.get("no") == f"DR-{tag}") and seen.get("files") == files and seen.get("kept") == 1
                    and seen.get("vat") == first.get("vat") and (kind == "sales" or first["vat"][1] == ""))  # 清空的税率填回来还是空的，不变成 0

        def empty(seen):
            return not any(seen.get("names") or [None]) and seen.get("files") == 0 and seen.get("kept") == 0 and seen.get("paid") is True

        checks += [
            {"case": f"{kind}: 浏览器里只在上传框开着时存一份", "seen": first,
             "ok": first.get("blank") == 0 and first.get("open") == 1 and first.get("sent") == [1, 0] and first.get("again") == 1},
            {"case": f"{kind}: 坏图说的是读不出、怎么办，不是通用那句（D-164）", "seen": first.get("broken"),
             "ok": "无法读取此照片" in (first.get("broken") or "") and "重新发送" not in first["broken"] and first.get("cancelled") == [0, 0]},
            {"case": f"{kind}: 重载后两行、数量、单价、发票号、未付、已附的图都在", "seen": back.get("back"), "ok": whole(back.get("back") or {}, 1)},
            {"case": f"{kind}: 删掉附件后再被回收，单还在、删掉的图不带回", "seen": [back.get("dropped"), again.get("back")],
             "ok": back.get("dropped") == 0 and whole(again.get("back") or {}, 0)},
            {"case": f"{kind}: 提交成功，浏览器里那份删掉", "seen": again, "ok": again.get("submitted") is True and again.get("left") == 0},
            {"case": f"{kind}: 再开新建是空的；取消上传框就删，重载不填", "seen": [fresh, none],
             "ok": empty(fresh.get("fresh") or {}) and fresh.get("open") == 1 and fresh.get("closed") == 0 and empty(none)},
        ]
    return checks


def _saved(lab, manifest, params) -> dict:
    return lab.python(manifest["site"], f"""
out = {{}}
for kind, (_route, doctype, line, _stock) in {PAGES!r}.items():
    found = sorted(set(frappe.get_all(line, filters={{"description": ["like", "%{params['tag']}"], "parenttype": doctype}}, pluck="parent", limit_page_length=0)))
    out[kind] = [[name, *frappe.db.get_value(doctype, name, ["status", "payment_status"]), [[row.description, float(row.qty), float(row.unit_price)] for row in frappe.get_all(line, filters={{"parent": name}}, fields=["description", "qty", "unit_price"], order_by="idx asc")]] for name in found]
print(json.dumps(out))
""")


def verify(lab, manifest, params, camera_code=None):
    found, tag = _saved(lab, manifest, params), params["tag"]
    return [{"case": f"{kind}: 库里只有一张，两行、未付", "saved": found[kind],
             "ok": [row[1:] for row in found[kind]] == [["submitted", "unpaid", [[f"line A {tag}", 3.0, 100.0], [f"line B {tag}", 2.0, 50.5]]]]} for kind in PAGES]


def cleanup(lab, manifest, params):
    for kind, rows in _saved(lab, manifest, params).items():
        void_documents(lab, manifest["site"], [row[0] for row in rows], PAGES[kind][1])
