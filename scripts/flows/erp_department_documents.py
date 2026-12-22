"""流程用例：ERP 单据单头「部门」（2026-12-22，`masters.document_department`）。

- 新建采购单 / 销售单：表单上看得到「部门」一格，下拉只有本公司启用的部门。
- 出库：列表「新建」弹窗里选部门、提交 → 库里那张单记着它；调拨弹窗也有这一格。
- 采购列表：有「部门」一列显示名称，按部门筛只剩带它的单；没带部门的那张不在里面。
- 列表筛选里选部门：只列本公司的，「新建」与箭头开我们自己的部门弹窗，不进框架原生表单。
- 只读详情显示部门名称，不显示内部编号；出库单打印「แผนก」一格印「编号 · 名称」。
- 服务端：别家公司 / 停用的部门存不进去。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, LINES, codes, company, js_value, void_documents, warehouses  # noqa: E402
from erp_purchase_create import CAPTURE  # noqa: E402

TITLE = "ERP 单据的部门：采购 / 销售 / 出库 / 调拨单头一栏、列表列与筛选、打印"
USER = "admin@erp.regression"
FIELD = ("const field=f=>{const x=f&&f.fields_dict&&f.fields_dict.department; return !!x&&!x.df.hidden&&x.$wrapper.is(':visible');};"
         "const form=()=>{let f=null; $('.pearnly-form, .page-body .form-layout, .layout-main-section').find('[data-fieldname=\"department\"]').each((_,e)=>{if(e.offsetParent) f=e;}); return f;};")


def prepare(lab, manifest):
    co, item = company(manifest), codes(manifest)["by_code"]
    wh = warehouses(manifest)[0]["name"]
    tag = uuid.uuid4().hex[:3].upper()
    # 这一格关掉「接 Express」，单子不排进账本；格结束时还原（`Lab.set_fields`）
    lab.set_fields(manifest["site"], "ERP Company", co, {"express_enabled": 0})
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import api
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry, suppliers
frappe.set_user({USER!r})
companies.set_active_company({co!r})
def made(code, name, active=1, owner={co!r}):
    return frappe.get_doc({{"doctype": "ERP Department", "company": owner, "department_code": code, "department_name": name,
                           "is_active": active}}).insert(ignore_permissions=True).name
good, off = made("G{tag}", "แผนกขาย {tag}"), made("X{tag}", "แผนกปิด {tag}", 0)
other = next(iter(frappe.get_all("ERP Company", filters={{"name": ["!=", {co!r}]}}, pluck="name", limit_page_length=1)), None)
foreign = made("F{tag}", "แผนกอื่น {tag}", 1, other) if other else None
supplier = frappe.db.get_value("ERP Supplier", {{"supplier_name": "ผู้ขายโฟลว์แผนก"}}) or \\
    suppliers.create_supplier(supplier_name="ผู้ขายโฟลว์แผนก")["name"]
frappe.db.commit()
head = {{"company": {co!r}, "supplier": supplier, "doc_date": frappe.utils.nowdate(), "currency": "THB", "fx_rate": 1, "has_vat": 1,
        "price_mode": "exclusive", "doc_kind": "purchase_invoice", "warehouse": {wh!r}, "is_paid": 0, "update_stock": 0,
        "lines": [{{"item_type": "service", "description": "flow dept {tag}", "qty": 1, "unit": "งาน", "unit_price": 100, "vat_rate": 7}}]}}
withit = entry.post(dict(head, doc_no="DEPT-A-{tag}", department=good), request_id="flow-dept-a-{tag}")
without = entry.post(dict(head, doc_no="DEPT-B-{tag}"), request_id="flow-dept-b-{tag}")
refused = []
for bad in filter(None, (off, foreign)):
    try:
        entry.post(dict(head, doc_no="DEPT-C-{tag}", department=bad), request_id="flow-dept-c-" + bad)
    except frappe.ValidationError:
        refused.append(bad)
        frappe.clear_messages()
api.api_create_stock_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse={wh!r}, submit=1,
                           lines=json.dumps([{{"product": {item['product']!r}, "qty": 1, "unit_cost": 10, "warehouse": {wh!r}}}]))
frappe.db.commit()
nos = {{key: frappe.db.get_value("Purchase Document", row["name"], "system_no") for key, row in (("with", withit), ("without", without))}}
print(json.dumps({{"good": good, "refused": len(refused), "bad": len([b for b in (off, foreign) if b]), "supplier": supplier,
                  "withit": withit["name"], "without": without["name"], "nos": nos}}))
""")
    return {**out, "company": co, "warehouse": wh, "scan": item["scan"], "tag": tag, "label": f"แผนกขาย {tag}",
            "code": f"G{tag}", "cases": []}


def cleanup(lab, manifest, params):
    void_documents(lab, manifest["site"], [params["withit"], params["without"]])


def steps(params, camera_code=None):
    good, label = js_value(params["good"]), js_value(params["label"])
    # 新建单默认「上传识别」，切到「手动录入」表单才显示（同 `erp_purchase_create`）
    new_form = lambda root: JS + FIELD + CAPTURE + f"""
window.__fgs.length=0; frappe.set_route('{root}','new'); await until(()=>frappe.get_route()[1]==='new', 15000);
const entry=await until(()=>window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.entry_manual).pop(), 25000); await idle();
if(!entry) return {{error:'no entry method'}}; await entry.set_value('entry_manual', 1); await idle();
const box=await until(()=>form(), 25000); await idle(); if(!box) return {{error:'no department field'}};
const c=window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.department).pop().fields_dict.department; const input=c.$input[0];
input.focus(); setInput(input, {js_value(params['tag'])}); input.dispatchEvent(new Event('input',{{bubbles:true}}));
await until(()=>c.awesomplete&&c.awesomplete.ul&&c.awesomplete.ul.children.length, 10000); await idle();
const options=[...(c.awesomplete?.ul?.children||[])].map(e=>e.innerText.trim()); setInput(input, ''); input.blur();
return {{shown: true, options}};"""
    return [
        {"name": "采购表单", "js": new_form("pearnly-purchase")},
        {"name": "销售表单", "js": new_form("pearnly-sales")},
        {"name": "采购列表", "js": JS + f"""
frappe.set_route('pearnly-purchase'); await until(()=>frappe.get_route().length===1&&document.querySelector('.result .list-row-container'), 25000); await idle();
const area=(window.cur_list&&cur_list.filter_area)||null;
const got=await frappe.call({{method:'pearnly_erp_portal.purchasing.api.api_purchase_records', args:{{params: JSON.stringify({{department: {good}}}), start:0, limit:20}}}});
const like=await frappe.call({{method:'pearnly_erp_portal.purchasing.api.api_purchase_records', args:{{params: JSON.stringify({{conditions: JSON.stringify([['department','like','%{params['tag']}%']])}}), start:0, limit:20}}}});
const cells=[...document.querySelectorAll('.result [data-fieldname="department_name"]')].map(e=>e.innerText.trim());
return {{column: cells.length>0, shown: cells.includes({label}), filtered: got.message.items.map(r=>r.name), like: like.message.items.map(r=>r.name),
  names: got.message.items.map(r=>r.department_name)}};"""},
        # 原生筛选行里的「部门」：同一个控件类、同一份字段定义，只是没有各页给的 `only_select` / `get_query`
        {"name": "筛选里的部门", "js": JS + CAPTURE + f"""
frappe.set_route('pearnly-purchase'); await until(()=>frappe.get_route().length===1&&document.querySelector('.result .list-row-container'), 25000); await idle();
const df=frappe.meta.get_docfield('Purchase Document','department'); if(!df) return {{error:'no meta'}};
const box=$('<div>').appendTo(document.querySelector('.page-container:not([style*="none"]) .page-body')||document.body);
const c=frappe.ui.form.make_control({{df:{{...df, hidden:0, read_only:0, depends_on:''}}, parent:box, render_input:true}}); c.refresh();
const input=c.$input[0], lists=[]; input.focus();
for(const text of [{js_value(params['tag'])}, {js_value('F' + params['tag'])}]){{ setInput(input,text);
  await until(()=>c.$input.cache['ERP Department']&&c.$input.cache['ERP Department'][text], 10000); await idle(); lists.push((c.awesomplete._list||[]).map(o=>[o.value,o.label||'']));}}
const shown=n=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.department_code?cur_dialog:null;
frappe.pearnly.open_link_create('ERP Department', c.$input, c); const made=await until(shown, 15000); const creating=!!made&&!made.fields_dict.department_code.get_value();
if(made){{await sleep(600); made.hide(); await until(()=>!made.$wrapper.is(':visible'),5000); await sleep(300);}}
frappe.pearnly.open_link_record('ERP Department', {good}, c.$input, c); const opened=await until(shown, 15000);
const code=opened?opened.fields_dict.department_code.get_value():''; if(opened){{await sleep(600); opened.hide();}}
box.remove(); return {{options: lists[0], foreign: lists[1], creating, code, route: frappe.get_route()[0]}};"""},
        {"name": "采购详情", "js": JS + FIELD + f"""
frappe.set_route('pearnly-purchase', {js_value(params['withit'])}); const box=await until(()=>form(), 25000); await idle();
return {{text: box?box.innerText.replace(/\\s+/g,' ').trim():''}};"""},
        {"name": "出库", "js": JS + LINES + FIELD + f"""
frappe.set_route('pearnly-stock-out'); await until(()=>pageOf('pearnly-stock-out')&&frappe.get_route()[0]==='pearnly-stock-out'&&document.querySelector('.result, .no-result'), 25000); await idle();
const b=await until(()=>all('.page-head .primary-action, .page-head .btn-primary').find(e=>e.offsetParent), 15000); if(!b) return {{error:'no new button'}}; b.click();
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.lines&&cur_dialog.fields_dict.add_line&&cur_dialog, 15000);
if(!d) return {{error:'no stock entry dialog'}}; await idle();
const shown=field(d); if(!shown) return {{shown}}; await d.set_value('department', {good}); await idle();
const l=await until(()=>entryLines(d).pop(), 10000); if(!l) return {{error:'no line'}};
const i=d.$wrapper.find('.pearnly-line-editor [data-fieldname="product"] input')[0];
i.focus(); i.value={js_value(params['scan'])}; i.dispatchEvent(new Event('input',{{bubbles:true}}));
i.dispatchEvent(new KeyboardEvent('keydown',{{key:'Enter',bubbles:true}}));
await until(()=>d.$wrapper.find('.pearnly-line-editor [data-fieldname="description"] input, .pearnly-line-editor [data-fieldname="description"] textarea').val(), 15000); await idle();
await l.set_value('warehouse', {js_value(params['warehouse'])}); await sleep(300); await idle();
const q=d.$wrapper.find('.pearnly-line-editor [data-fieldname="qty"] input')[0]; if(q){{setInput(q,'1'); await sleep(300);}}
d.get_primary_btn().click(); const closed=await until(()=>!d.$wrapper.is(':visible'), 25000); await idle();
return {{shown, closed: !!closed, msg: msg()}};"""},
        {"name": "调拨", "js": JS + LINES + FIELD + """
frappe.set_route('pearnly-stock-transfer'); await until(()=>pageOf('pearnly-stock-transfer')&&frappe.get_route()[0]==='pearnly-stock-transfer'&&document.querySelector('.result, .no-result'), 25000); await idle();
const b=await until(()=>all('.page-head .primary-action, .page-head .btn-primary').find(e=>e.offsetParent), 15000); if(!b) return {error:'no new button'}; b.click();
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.to_warehouse&&cur_dialog, 15000);
if(!d) return {error:'no transfer dialog'}; await idle(); const has=!!d.fields_dict.department; d.hide(); return {has};"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    lists = by.get("采购列表", {})
    detail = by.get("采购详情", {}).get("text") or ""
    pick = by.get("筛选里的部门", {})
    actions = [value for value, _label in pick.get("options") or [] if str(value).endswith("__link_option") and "filter" not in value]
    form = lambda seen: seen.get("shown") is True and any(params["label"] in option for option in seen.get("options") or []) \
        and not any("ปิด " + params["tag"] in option or "อื่น " + params["tag"] in option for option in seen.get("options") or [])  # noqa: E731
    return [
        {"case": "the server refuses an inactive department and another company's", "seen": [params["refused"], params["bad"]],
         "ok": params["refused"] == params["bad"] >= 1},
        {"case": "the purchase form offers only this company's active departments", "seen": by.get("采购表单"), "ok": form(by.get("采购表单", {}))},
        {"case": "the sales form offers only this company's active departments", "seen": by.get("销售表单"), "ok": form(by.get("销售表单", {}))},
        {"case": "the purchase list shows the department and filters by it", "seen": lists,
         "ok": lists.get("column") is True and lists.get("shown") is True and lists.get("filtered") == [params["withit"]]
         and lists.get("like") == [params["withit"]] and lists.get("names") == [params["label"]]},
        {"case": "the list filter keeps to this company and opens our own department dialog, never the framework's form", "seen": pick,
         "ok": actions == ["pearnly_create__link_option"] and any(value == params["good"] for value, _label in pick["options"])
         and not any("แผนกอื่น" in label for _value, label in pick.get("foreign") or []) and pick.get("creating") is True
         and pick.get("code") == params["code"] and pick.get("route") == "pearnly-purchase"},
        {"case": "the submitted purchase shows the name, not the internal number", "seen": detail,
         "ok": params["label"] in detail and params["good"] not in detail},
        {"case": "a stock out entry takes a department in its dialog", "seen": by.get("出库"),
         "ok": by.get("出库", {}).get("shown") is True and by["出库"].get("closed") is True and not by["出库"].get("msg")},
        {"case": "a transfer has the department field", "seen": by.get("调拨"), "ok": by.get("调拨", {}).get("has") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
frappe.set_user({USER!r})
from pearnly_erp_portal.purchasing import output
from pearnly_erp_portal.printing import context
row = next(iter(frappe.get_all("ERP Stock Entry", filters={{"direction": "out", "department": {params['good']!r}}}, fields=["name", "status"])), {{}})
printed = frappe.get_print("ERP Stock Entry", row["name"], "Pearnly Goods Issue Slip") if row else ""
import io, openpyxl
book = openpyxl.load_workbook(io.BytesIO(output.workbook({{"department": {params['good']!r}}})))
cells = [str(cell.value) for line in book.worksheets[0].iter_rows() for cell in line if cell.value is not None]
print(json.dumps({{"row": row, "printed": {(params['code'] + ' · ' + params['label'])!r} in printed,
                  "exported": {(params['code'] + ' · ' + params['label'])!r} in cells,
                  "purchase": frappe.db.get_value("Purchase Document", {params['withit']!r}, "department"),
                  "blank": frappe.db.get_value("Purchase Document", {params['without']!r}, "department")}}, default=str))
""")
    return [
        {"case": "the stock out entry is submitted with the department", "saved": got["row"], "ok": (got["row"] or {}).get("status") == "submitted"},
        {"case": "the purchase keeps the department and the other stays blank", "saved": [got["purchase"], got["blank"]],
         "ok": got["purchase"] == params["good"] and not got["blank"]},
        {"case": "the goods issue slip and the purchase workbook show code and name", "saved": [got["printed"], got["exported"]],
         "ok": got["printed"] is True and got["exported"] is True},
    ]
