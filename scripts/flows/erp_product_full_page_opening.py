"""流程用例：ERP 新建物料整页的「期初库存」表（D-69：弹窗里填了几个仓，转整页曾经只剩第一个，其余不提示就没了）。

老数据（本地公司），管理员：
1. 弹窗填两个仓的期初 → 转整页，两行都在、都指着那件物料 → 提交，两个仓的账面都对；
2. 整页直接建两件、各两个仓；中途用原生「删除」去掉一件，它的期初行留着、「物料」变空，直接提交会停下来问，删掉那行再提交；
3. 单仓老用法：添加明细、点数量、点成本，三下（以前要点开行、数量、成本、收起，四下）。
新开户（接了 Express）：弹窗和整页都没有期初表。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, js_value, stock_of, warehouses  # noqa: E402

TITLE = "ERP 物料整页的期初库存：几个仓都带到、都入账"
PAGE = JS + """
const table=async()=>{const fg=await until(()=>(window.__fgs||[]).filter(f=>f.fields_dict&&f.fields_dict.products&&document.contains(f.fields_dict.products.$wrapper[0])).pop(),20000);await idle();return fg;};
const submit=()=>{const page=pageOf('pearnly-products');const btn=all('.page-actions .primary-action, .page-actions .btn-primary',page.closest('.page-container')||document)[0];btn.click();};
const saved=async()=>{const left=await until(()=>frappe.get_route().join('/')!=='pearnly-products/new',25000);await idle();return {left:!!left,msg:msg(),alerts:alerts()};};
"""
CAPTURE = ("window.__fgs=window.__fgs||[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
           "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};frappe.ui.FieldGroup.prototype.__cap=1;}")


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    rows = [row["name"] for row in warehouses(manifest)][:2]
    return {"linked": bool(manifest.get("express_linked")), "warehouses": rows,
            "names": {key: f"ยอดยกมา {key} {tag}" for key in ("dialog", "a", "b", "gone", "one")}}


def steps(params, camera_code=None):
    names, places = params["names"], js_value(params["warehouses"])
    opened = {"name": "弹窗", "shot": True, "file": "1-dialog", "js": PAGE + CAPTURE + f"""
const page=await until(()=>pageOf('pearnly-products'), 20000);
const btn=await until(()=>all('.page-head .primary-action', page)[0], 15000); if(!btn) return {{error:'no new button'}}; btn.click();
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.internal_code&&cur_dialog, 15000); if(!d) return {{error:'no dialog'}};
await d.set_values({{product_name:{js_value(names['dialog'])}, unit:'ชิ้น'}});
const opening=d.fields_dict.opening; if(!opening) return {{opening:false}};
for(const warehouse of {places}) await frappe.utils.fetch_link_title('ERP Warehouse', warehouse);  // 人在选择框里选过的仓都有名称
opening.df.data={places}.map((warehouse,i)=>({{idx:i+1,name:'row'+i,warehouse,qty:[5,3][i],unit_cost:20}})); opening.grid.refresh();
opening.section?.collapse(false); await idle(); await sleep(400); opening.$wrapper[0].scrollIntoView({{block:'center'}}); await sleep(500);
return {{opening:true, rows:opening.grid.get_data().length}};"""}
    to_page = {"name": "转整页", "shot": True, "file": "2-full-page", "js": PAGE + """
const d=cur_dialog;const full=all('.modal-footer button, .modal-footer a', d.$wrapper[0]).find(b=>b.textContent.trim()===__('product.action.fullPage'));
if(!full) return {error:'no full page button'}; full.click();
const fg=await table(); if(!fg) return {error:'no table'}; const opening=fg.fields_dict.opening; if(!opening) return {opening:false};
opening.$wrapper[0].scrollIntoView({block:'center'}); await sleep(600);
const cell=name=>[...opening.$wrapper[0].querySelectorAll('.grid-body .rows .grid-row')].map(r=>(r.querySelector(`[data-fieldname=${name}] .static-area`)||{}).textContent?.trim());
return {opening:true, items:cell('item'), qty:opening.grid.get_data().map(r=>r.qty), in_rows:fg.fields_dict.products.grid.docfields.map(f=>f.fieldname).filter(f=>f.startsWith('opening'))};"""}
    if params["linked"]:
        return [opened, to_page]
    save = {"js": PAGE + "submit(); return saved();"}
    fresh = "frappe.set_route('pearnly-products','new'); await sleep(800); const fg=await table(); if(!fg) return {error:'no table'}; const items=fg.fields_dict.products.grid, opening=fg.fields_dict.opening.grid;"
    return [
        opened, to_page, {"name": "提交", **save},
        {"name": "看库存", "shot": True, "file": "4-stock", "js": PAGE + f"""
frappe.set_route('pearnly-inventory'); const page=await until(()=>pageOf('pearnly-inventory'), 20000); await idle();
const box=all('.page-form .frappe-control[data-fieldname=search] input, .page-form input[data-fieldname=search]', page).pop(); if(!box) return {{error:'no search box'}};
setInput(box, {js_value(names['dialog'])}); await sleep(800); await idle(); await sleep(400);
page.querySelectorAll('*').forEach(el=>{{if(el.scrollWidth>el.clientWidth+20&&getComputedStyle(el).overflowX==='auto') el.scrollLeft=9999;}}); await sleep(300);  // 手机上数量在右边
return {{text: all('.list-row, .result', page).map(e=>e.textContent.replace(/\\s+/g,' ').trim()).join(' | ').slice(0,400)}};"""},
        {"name": "整页直接填", "shot": True, "file": "3-two-items", "js": PAGE + f"""
{fresh}
items.add_new_row(); items.add_new_row(); await sleep(300);
{js_value([names['a'], names['gone'], names['b']])}.forEach((product_name,i)=>Object.assign(items.df.data[i],{{product_name,unit:'ชิ้น'}})); items.refresh(); await sleep(300);
for(const [i,warehouse,qty] of [[0,0,4],[0,1,6],[1,0,9],[2,0,1],[2,1,2]]){{opening.add_new_row(); Object.assign(opening.df.data[opening.df.data.length-1],{{item:items.df.data[i].__item,warehouse:{places}[warehouse],qty,unit_cost:10}});}}
opening.refresh(); await sleep(400);
items.grid_rows[1].remove(); await sleep(500);
const left=opening.df.data.map(r=>!!r.item); fg.fields_dict.opening.$wrapper[0].scrollIntoView({{block:'center'}}); await sleep(300);
submit(); await sleep(1200); const asked=msg(); const stayed=frappe.get_route().join('/')==='pearnly-products/new';
all('.modal.show .btn-modal-close, .modal.show .modal-header .close')[0]?.click(); await sleep(500);
opening.grid_rows[left.indexOf(false)].remove(); await sleep(400);
return {{left, asked, stayed, wanted:__('Please select an Item'), rows:opening.df.data.length}};"""},
        {"name": "提交两件", **save},
        {"name": "单仓老用法", "js": PAGE + f"""
{fresh}
const typeName=async(row,value)=>{{const cell=fg.fields_dict.products.$wrapper[0].querySelectorAll('.grid-body .rows .grid-row')[row].querySelector('[data-fieldname=product_name]');
  cell.click(); await sleep(400); setInput(cell.querySelector('input'), value); await sleep(500);}};
await typeName(0,{js_value(names['one'])});
const box=fg.fields_dict.opening.$wrapper[0]; let clicks=0; const click=el=>{{clicks++; el.click();}};
click(all('.grid-add-row', box)[0]); await sleep(600);
const type=async(name,value)=>{{const cell=box.querySelector(`.grid-body .rows .grid-row [data-fieldname=${{name}}]`); click(cell); await sleep(400);
  const input=cell.querySelector('input'); if(!input) throw new Error('no input '+name); setInput(input,value); await sleep(300);}};
await type('qty','7'); await type('unit_cost','15');
const row={{...opening.df.data[0]}}, label=()=>(box.querySelector('.grid-body .rows .grid-row [data-fieldname=item] .static-area')||{{}}).textContent.trim();
// 格子里真打字改名：「物料」列跟着变；上面插一件、拖到第一行：期初仍指着原来那件，行号更新（拖动走原生 Sortable 的收尾）
await typeName(0,{js_value(names['one'] + 'x')}); const renamed=label();
await typeName(0,{js_value(names['one'])}); items.add_new_row(); await sleep(400);
const rows=items.wrapper[0].querySelectorAll('.grid-body .rows .grid-row'); rows[0].parentNode.insertBefore(rows[1], rows[0]);
items.grid_sortable.options.onUpdate({{item: rows[1]}}); await sleep(500); const moved=label();
return {{clicks, row, renamed, moved, order:items.df.data.map(r=>r.product_name||'')}};"""},
        {"name": "提交单仓", **save},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    page = by.get("转整页", {})
    if params["linked"]:
        return [{"case": "接了 Express：弹窗和整页都没有期初表", "seen": [by.get("弹窗"), page],
                 "ok": by.get("弹窗", {}).get("opening") is False and page.get("opening") is False}]
    direct, one = by.get("整页直接填", {}), by.get("单仓老用法", {})
    return [{"case": "弹窗两个仓都带到整页，都指着第 1 行物料；行展开里不再另有期初三格", "seen": page,
             "ok": page.get("qty") == [5, 3] and page.get("items") == [f"1 · {params['names']['dialog']}"] * 2 and page.get("in_rows") == []},
            {"case": "删掉一件：它的期初行留着、物料变空，提交停下来问", "seen": direct,
             "ok": direct.get("left") == [True, True, False, True, True] and direct.get("stayed") and direct.get("wanted", "-") in direct.get("asked", "")},
            {"case": "单仓三下填完，仓是建议仓", "seen": one, "ok": one.get("clicks") == 3 and bool((one.get("row") or {}).get("warehouse"))},
            {"case": "改名、拖动后期初仍指着原来那件，显示的名称和行号跟着变", "seen": {key: one.get(key) for key in ("renamed", "moved", "order")},
             "ok": one.get("renamed") == f"1 · {params['names']['one']}x" and one.get("moved") == f"2 · {params['names']['one']}" and one.get("order") == ["", params["names"]["one"]]},
            *({"case": f"{name}后回到列表", "seen": by.get(name), "ok": bool(by.get(name, {}).get("left"))} for name in ("提交", "提交两件", "提交单仓"))]


def verify(lab, manifest, params, camera_code=None):
    site, names, places = manifest["site"], params["names"], params["warehouses"]

    def books(name):
        product = lab.python(site, f"print(json.dumps({{'name': frappe.db.get_value('ERP Product', {{'product_name': {name!r}}}, 'name')}}))")["name"]
        return [stock_of(lab, site, product, place) for place in places] if product else None
    if params["linked"]:
        return []
    got = {key: books(name) for key, name in names.items()}
    one = got.pop("one")
    return [{"case": "各仓账面就是填的数；删掉的那件没建", "seen": got, "ok": got == {"dialog": [5, 3], "a": [4, 6], "b": [1, 2], "gone": None}},
            {"case": "单仓那件入账", "seen": one, "ok": bool(one) and sum(one) == 7}]
