"""流程用例：明细「单位」格只能选本物料自己的单位（12-22；原来随手打，打了没定义的单位要到提交才被拒）。

prepare 建一件带箱（12 个）的物料。入库页新建一张：选物料后「单位」下拉只有「pc / box」，打没有的单位离开就清掉，选 box、数量 2、提交，
库里加 24。采购、销售新单（同一格）：没选物料的行照旧手打；选了物料只列它的单位；去掉「入库 / 出库」勾选（只记账）的行不限。
已存草稿上的单位物料里没有：打开照样显示原来的字，不悄悄换成基本单位。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import JS

TITLE = "ERP 明细单位格：选了物料只能选它自己的单位（入库、采购、销售），没选物料与只记账的行照旧手打"
CAPTURE = ("window.__fgs=window.__fgs||[];if(!frappe.ui.FieldGroup.prototype.__cap){const f=frappe.ui.FieldGroup.prototype.make;"
           "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return f.apply(this,arguments)};frappe.ui.FieldGroup.prototype.__cap=1;}")


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
from pearnly_erp_portal.inventory import documents
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
place = frappe.get_all("ERP Warehouse", filters={{"company": {company!r}, "is_active": 1}}, pluck="name", order_by="creation asc")[0]
made = products.create_product(product_name="Flow unit {tag}", unit="pc", base_unit="pc", unit_price=10, default_cost=4)["name"]
products.add_unit(made, unit_name="box", factor_to_base=12)
draft = documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), submit=False,
                               lines=[{{"product": made, "qty": 1, "unit": "pc", "unit_cost": 4, "warehouse": place}}])["name"]
frappe.db.set_value("ERP Stock Entry Line", {{"parent": draft}}, "unit", "sack")   # 旧草稿上的单位物料里没有
frappe.db.commit()
print(json.dumps({{"product": made, "code": frappe.db.get_value("ERP Product", made, "code"), "warehouse": place, "draft": draft}}))
""")
    return {**out, "name": f"Flow unit {tag}", "company": company, "cases": []}


UNIT = """
const units=async(form)=>{const c=form.fields_dict.unit; await until(()=>c.get_data&&c.get_data().length,8000); return c.get_data().map(r=>r.value);};
const type=async(form,text)=>{const i=form.fields_dict.unit.$input[0]; i.focus(); i.value=text; i.dispatchEvent(new Event('input',{bubbles:true}));
  await sleep(300); i.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); $(i).trigger('change'); i.blur(); await sleep(500); await idle();
  return form.get_value('unit')||'';};
const last=(...keys)=>(window.__fgs||[]).filter(f=>f.fields_dict&&keys.every(k=>f.fields_dict[k])&&$(f.wrapper).is(':visible')).pop();
"""


def _trade(route, flag, code):
    return JS + CAPTURE + UNIT + f"""
window.__fgs=[];  // 上一页的表单还没藏起来：只认这一页新建的
frappe.set_route('{route}','new');
const entry=await until(()=>last('entry_manual'),20000); if(entry){{await entry.set_value('entry_manual',1); await idle();}}  // 默认「上传识别」
const line=await until(()=>last('entry_choice','qty','{flag}'),25000);
if(!line) return {{error:'no line', route: frappe.get_route().join('/'), entry: !!entry, dialog: window.cur_dialog?.$wrapper?.text().trim().slice(0,200)||'',
  groups: (window.__fgs||[]).slice(-6).map(f=>[Object.keys(f.fields_dict||{{}}).slice(0,40).join(','), $(f.wrapper).is(':visible')]), body: document.body.innerText.slice(0,500)}};
await idle(); await sleep(800);
const free=await type(line,'crate');
const i=line.fields_dict.entry_choice.input; i.focus(); i.value={code}; i.dispatchEvent(new Event('input',{{bubbles:true}}));
i.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true}}));
await until(()=>line.get_value('product'),15000); await idle(); await sleep(800);
const picked=line.get_value('unit'), listed=await units(line), wrong=await type(line,'crate'), right=await type(line,'box');
await line.set_value('{flag}',0); await idle(); await sleep(500);
const service=await type(line,'trip'), service_reqd=Number(line.fields_dict.unit.df.reqd||0);
return {{service_reqd, free, product: line.get_value('product'), picked, listed, wrong, right, service}};"""


def steps(params, camera_code=None):
    code, draft = json.dumps(params["code"]), json.dumps(params["draft"])
    return [
        {"name": "入库", "shot": True, "file": "1-stock-in", "js": JS + CAPTURE + UNIT + f"""
const btn=await until(()=>all('.page-head .primary-action, .page-head .btn-primary')[0],20000); if(!btn) return {{error:'no new button'}}; btn.click();
const line=await until(()=>last('product','qty','unit_cost'),20000); if(!line) return {{error:'no line'}}; await idle();
const i=line.fields_dict.product.$input[0]; i.focus(); i.value={code}; i.dispatchEvent(new Event('input',{{bubbles:true}}));
i.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true}}));
await until(()=>line.get_value('product'),15000); await idle(); await sleep(800);
const picked=line.get_value('unit'), listed=await units(line), wrong=await type(line,'crate'), reqd=Number(line.fields_dict.unit.df.reqd||0);
const early=cur_dialog; early.get_primary_btn().trigger('click'); await sleep(1500); await idle();
const held=early.$wrapper.is(':visible'); all('.msgprint-dialog .btn-modal-close, .msgprint-dialog .modal-header .btn').forEach(b=>b.click()); await sleep(600);
const right=await type(line,'box');
await line.set_value('qty',2); await line.set_value('warehouse',{json.dumps(params['warehouse'])}); await idle();
const form=last('add_line'); const d=cur_dialog; if(!d) return {{error:'no dialog'}};
d.get_primary_btn().trigger('click'); await until(()=>!d.$wrapper.is(':visible'),25000); await idle();
return {{product: line.get_value('product'), picked, listed, wrong, reqd, held, right, submitted: !d.$wrapper.is(':visible'), msg: alerts()}};"""},
        {"name": "旧草稿", "js": JS + CAPTURE + UNIT + f"""
frappe.set_route('pearnly-stock-in',{draft});
const line=await until(()=>last('product','qty','unit_cost'),25000); if(!line) return {{error:'no line'}}; await idle(); await sleep(1200);
const out={{unit: line.get_value('unit'), listed: await units(line)}};
if(cur_dialog) cur_dialog.hide(); await sleep(500); return out;"""},
        {"name": "采购", "shot": True, "file": "2-purchase", "js": _trade("pearnly-purchase", "stock_in", code)},
        {"name": "销售", "shot": True, "file": "3-sales", "js": _trade("pearnly-sales", "stock_out", code)},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    stock, draft = by.get("入库") or {}, by.get("旧草稿") or {}
    checks = [
        {"case": "入库：选了物料带出基本单位，下拉只有它的单位", "seen": stock,
         "ok": stock.get("product") == params["product"] and stock.get("picked") == "pc" and stock.get("listed") == ["pc", "box"]},
        {"case": "入库：打没有的单位留不住，选 box 可以", "seen": stock, "ok": stock.get("wrong") == "" and stock.get("right") == "box"},
        {"case": "入库：单位空着提交不了（不悄悄按基本单位入库）", "seen": stock, "ok": stock.get("reqd") == 1 and stock.get("held") is True},
        {"case": "入库：提交成功", "seen": stock, "ok": stock.get("submitted") is True},
        {"case": "旧草稿：原来的单位照样显示", "seen": draft, "ok": draft.get("unit") == "sack" and draft.get("listed") == ["pc", "box", "sack"]},
    ]
    for name in ("采购", "销售"):
        got = by.get(name) or {}
        checks += [
            {"case": f"{name}：没选物料的行照旧手打", "seen": got, "ok": got.get("free") == "crate"},
            {"case": f"{name}：选了物料只列它的单位", "seen": got, "ok": got.get("product") == params["product"] and got.get("picked") == "pc"
             and got.get("listed") == ["pc", "box"] and got.get("wrong") == "" and got.get("right") == "box"},
            {"case": f"{name}：只记账的行不限", "seen": got, "ok": got.get("service") == "trip" and got.get("service_reqd") == 0},
        ]
    return checks


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
print(json.dumps({{"qty": float(frappe.db.get_value("ERP Stock Balance", {{"product": {params['product']!r}, "warehouse": {params['warehouse']!r}}}, "qty_on_hand") or 0)}}))
""")
    return [{"case": "两箱入库 = 24 个", "saved": got, "ok": got.get("qty") == 24.0}]
