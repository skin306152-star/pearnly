"""流程用例：ERP 网页建单，多仓公司的仓库栏一律空着、不替人选（用户 12-04、12-24 定 A，D-85）。

两套数据的公司都有几个仓。先给管理员留下以前版本记过的「上次用的仓」（每种单都记着同一个仓），公司的收银台也挂着仓——以前的版本
按这两样预填，所以改回去这条就红。然后逐个打开：采购、销售、入库、出库、物料调整、调拨、新建盘点，没接账本的公司另加录入期初、
新建物料里的期初：仓库栏都空着；采购、入库加第二行跟第一行选的仓；多仓不选仓，入库交不上去。
单仓公司照旧直接用那一个仓、不出仓库栏：同一个接口按公司问一次（停用到只剩一个仓的公司另建一家来问）。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, LINES, codes, company, js_value, warehouses  # noqa: E402

TITLE = "ERP 网页建单：多仓公司仓库栏空着，单仓直接用"
USER = "admin@erp.regression"
KINDS = ("purchase", "sales", "stock_in", "stock_out", "stock_adjust", "transfer", "count", "opening")


def prepare(lab, manifest):
    co, stores = company(manifest), [row["name"] for row in warehouses(manifest)]
    tag = uuid.uuid4().hex[:6]
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.cashier import terminals
from pearnly_erp_portal.inventory import warehouses
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({co!r})
frappe.defaults.set_user_default("pearnly_last_warehouse", json.dumps({{kind + ":" + {co!r}: {stores[0]!r} for kind in {KINDS!r}}}))
till = terminals.ensure_default({co!r}, warehouse={stores[0]!r})
active = frappe.get_all("ERP Warehouse", filters={{"company": {co!r}, "is_active": 1}}, pluck="name")
single = companies.create_company(company_name="flow one store {tag}", warehouse_name="only")
frappe.db.commit()
print(json.dumps({{"active": len(active), "till": frappe.db.get_value("ERP POS Terminal", till, "warehouse") or "",
                  "single": single["name"], "single_store": single["warehouse"],
                  "entries": frappe.db.count("ERP Stock Entry", {{"owner": {USER!r}}})}}))
""")
    return {**out, "company": co, "store": stores[1], "linked": bool(manifest.get("express_linked")),
            "product": codes(manifest)["by_code"]["product"], "cases": []}


FORM = """
const form_of=async(route)=>{const from=window.__fgs.length; frappe.set_route(route,'new');
  const line=await until(()=>window.__fgs.slice(from).filter(f=>f.fields_dict&&f.fields_dict.unit_price&&f.fields_dict.warehouse).pop(),25000);
  await idle(); return line;};
const wh=f=>f&&f.fields_dict&&f.fields_dict.warehouse?(f.get_value('warehouse')||''):'(none)';
const shown=f=>!!(f&&f.fields_dict.warehouse&&!f.fields_dict.warehouse.df.hidden);
"""


def steps(params, camera_code=None):
    store = js_value(params["store"])
    out = []
    for route in ("purchase", "sales"):
        out.append({"name": route, "js": JS + LINES + FORM + f"""
frappe.set_route('pearnly-{route}'); await idle(); await sleep(600);
const line=await form_of('pearnly-{route}'); if(!line) return {{error:'no line form'}};
const entry=window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.entry_manual).pop(); if(entry){{await entry.set_value('entry_manual',1); await idle();}}
const first=wh(line), visible=shown(line);
await line.set_value('warehouse', {store}); await idle();
const head=window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.add_line).pop(); const from=window.__fgs.length;
if(head) head.fields_dict.add_line.$input.trigger('click');
const second=await until(()=>window.__fgs.slice(from).filter(f=>f.fields_dict&&f.fields_dict.unit_price&&f.fields_dict.warehouse&&wh(f)).pop(),8000);
return {{first, visible, second: second?wh(second):null}};"""})
    for route, name in (("in", "stock_in"), ("out", "stock_out"), ("adjust", "stock_adjust"), ("transfer", "transfer")):
        transfer = name == "transfer"
        out.append({"name": name, "js": JS + LINES + FORM + f"""
frappe.set_route('pearnly-stock-{route}'); await until(()=>pageOf('pearnly-stock-{route}')&&document.querySelector('.result, .no-result'), 25000); await idle();
const b=all('.page-head .primary-action, .page-head .btn-primary').find(e=>e.offsetParent); if(!b) return {{error:'no new button'}}; b.click();
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.add_line&&cur_dialog, 15000); if(!d) return {{error:'no dialog'}}; await idle();
{'''const first=wh(d); await sleep(600); d.hide(); await sleep(400); return {first, visible: shown(d)};''' if transfer else f'''
const l=await until(()=>entryLines(d).pop(), 10000); if(!l) return {{error:'no line'}}; await idle();
const first=wh(l), visible=shown(l);
let refused=null;
if({js_value(name == "stock_in")}){{ await l.set_value('product', {js_value(params['product'])}); await idle(); d.get_primary_btn().trigger('click'); await sleep(1200); await idle();
  refused=d.display; all('.modal.show .btn-modal-close').filter(x=>!d.$wrapper[0].contains(x)).forEach(x=>x.click()); await sleep(500); }}
await l.set_value('warehouse', {store}); await idle();
d.fields_dict.add_line.$input.trigger('click'); await sleep(600); await idle();
const second=wh(entryLines(d).pop()); d.hide(); await sleep(400);
return {{first, visible, second, refused}};'''}"""})
    out.append({"name": "count", "js": JS + LINES + FORM + """
frappe.set_route('pearnly-stock-count'); await until(()=>pageOf('pearnly-stock-count')&&document.querySelector('.result, .no-result'), 25000); await idle();
const b=all('.page-head .primary-action, .page-head .btn-primary').find(e=>e.offsetParent); if(!b) return {error:'no new button'}; b.click();
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.warehouse&&cur_dialog, 15000); if(!d) return {error:'no dialog'};
await sleep(1500); await idle(); const first=wh(d); d.hide(); await sleep(400); return {first, visible: shown(d)};"""})
    if not params["linked"]:
        out.append({"name": "opening", "js": JS + LINES + FORM + """
frappe.set_route('pearnly-inventory'); await idle(); await sleep(600); const from=window.__fgs.length; frappe.set_route('pearnly-inventory','opening');
const f=await until(()=>window.__fgs.slice(from).filter(x=>x.fields_dict&&x.fields_dict.add_line&&x.fields_dict.warehouse).pop(),20000);
if(!f) return {error:'no opening form'}; await sleep(1500); await idle(); return {first: wh(f), visible: shown(f)};"""})
        out.append({"name": "product", "js": JS + LINES + FORM + """
frappe.set_route('pearnly-products'); const page=await until(()=>pageOf('pearnly-products'), 20000); await idle();
const b=await until(()=>all('.page-head .primary-action', page)[0], 15000); if(!b) return {error:'no new button'}; b.click();
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.opening&&cur_dialog, 15000); if(!d) return {error:'no dialog'};
const grid=d.fields_dict.opening.grid; grid.add_new_row(); await sleep(500);
const row=(grid.df.data||[]).slice(-1)[0]||{}; d.hide(); await sleep(400); return {first: row.warehouse||'', visible: true};"""})
    out.append({"name": "one store", "js": JS + f"""
const ask=c=>call('pearnly_erp_portal.inventory.warehouses.api_prefill',{{kind:'purchase',company:c}},'GET');
return {{one: await ask({js_value(params['single'])}), several: await ask({js_value(params['company'])})}};"""})
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    names = ["purchase", "sales", "stock_in", "stock_out", "stock_adjust", "transfer", "count"] + ([] if params["linked"] else ["opening", "product"])
    out = [{"case": "the company has several warehouses and its till is tied to one", "seen": [params["active"], params["till"]],
            "ok": params["active"] > 1 and bool(params["till"])}]
    out += [{"case": f"{name}: the warehouse starts blank", "seen": by.get(name),
             "ok": by.get(name, {}).get("first") == "" and by.get(name, {}).get("visible") is True} for name in names]
    out += [{"case": f"{name}: the next line follows the one chosen", "seen": by.get(name), "ok": by.get(name, {}).get("second") == params["store"]}
            for name in ("purchase", "sales", "stock_in", "stock_out", "stock_adjust")]
    out.append({"case": "a receipt without a warehouse does not go in", "seen": by.get("stock_in"), "ok": by.get("stock_in", {}).get("refused") is True})
    asked = by.get("one store", {})
    out.append({"case": "a company with one warehouse uses it", "seen": asked,
                "ok": (asked.get("one") or {}).get("warehouse") == params["single_store"] and (asked.get("one") or {}).get("single") is True
                and (asked.get("several") or {}).get("warehouse") == "" and (asked.get("several") or {}).get("single") is False})
    return out


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
print(json.dumps({{"entries": frappe.db.count("ERP Stock Entry", {{"owner": {USER!r}}})}}))
""")
    return [{"case": "nothing was posted without a warehouse chosen", "saved": [params["entries"], got["entries"]],
             "ok": got["entries"] == params["entries"]}]


def cleanup(lab, manifest, params):
    """这一遍留给管理员的旧记忆、建的单仓公司（停用）收掉，不影响别的流程（成功、失败、超时都跑）。"""
    lab.python(manifest["site"], f"""
frappe.defaults.clear_user_default("pearnly_last_warehouse", {USER!r})
frappe.db.set_value("ERP Company", {params['single']!r}, "is_active", 0)
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
