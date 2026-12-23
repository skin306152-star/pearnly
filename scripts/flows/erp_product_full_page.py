"""流程用例：ERP 新建物料弹窗填好后点「在完整页面编辑」→ 已填的字段都带到整页、提交后都落库（D-68：内部编码曾经丢失、不提示）。

公司设成汽车（按台管理）：弹窗里还有「按台管理 / 类型」，同样要带过去、提交后按台真的打开。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp_lib  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "ERP 新建物料：弹窗转整页，已填的字段一格不丢"


def prepare(lab, manifest):
    lab.set_fields(manifest["site"], "ERP Company", erp_lib.company(manifest), {"company_type": "vehicle"})
    tag = uuid.uuid4().hex[:8]
    return {"values": {"product_name": "flow full page " + tag, "internal_code": "FP-" + tag, "code_value": "FPC" + tag, "attribute": "แดง " + tag,
                       "unit": "คัน", "base_unit": "คัน", "unit_price": 12.5, "default_cost": 7.25, "min_stock": 3, "vat_applicable": 0,
                       "track_serial": 1, "serial_kind": "vehicle"}}


def steps(params, camera_code=None):
    return [
        {"name": "弹窗转整页", "js": JS + f"""
const page=await until(()=>pageOf('pearnly-products'), 20000);
const btn=await until(()=>all('.page-head .primary-action', page)[0], 15000); if(!btn) return {{error:'no new button'}};
// 启动数据按人缓存，库里刚改的公司类型不一定带出来：在这一页上标成汽车公司，不清缓存、不留给后面的流程
(frappe.boot.pearnly_companies||[]).find(row=>row.is_current).company_type='vehicle';
window.__fgs=[];const make=frappe.ui.FieldGroup.prototype.make;
frappe.ui.FieldGroup.prototype.make=function(){{window.__fgs.push(this);return make.apply(this,arguments)}};
btn.click();
const d=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.internal_code&&cur_dialog, 15000); if(!d) return {{error:'no dialog'}};
await d.set_values({js_value(params['values'])}); await idle();
const full=all('.modal-footer button, .modal-footer a', d.$wrapper[0]).find(b=>b.textContent.trim()===__('product.action.fullPage'));
if(!full) return {{error:'no full page button'}}; full.click();
const fg=await until(()=>window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.products).pop(), 20000); if(!fg) return {{error:'no table'}};
await idle();
const grid=fg.fields_dict.products.grid;
return {{fields: grid.docfields.map(f=>f.fieldname), row: Object.fromEntries({js_value(list(params['values']))}.map(k=>[k, grid.df.data[0][k]]))}};"""},
        {"name": "提交", "js": JS + """
const page=pageOf('pearnly-products'); if(!page) return {error:'page lost'};
const btn=all('.page-actions .primary-action, .page-actions .btn-primary', page.closest('.page-container')||document)[0];
if(!btn) return {error:'no save button'}; btn.click();
const left=await until(()=>frappe.get_route().join('/')!=='pearnly-products/new', 25000); await idle();
return {left: !!left, msg: msg(), alerts: alerts()};"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    opened, saved = by.get("弹窗转整页", {}), by.get("提交", {})
    missing = sorted(set(params["values"]) - set(opened.get("fields") or []))
    return [{"case": "弹窗里填的每一格，整页的行里都有", "seen": {"missing": missing, **opened}, "ok": bool(opened.get("fields")) and not missing},
            {"case": "提交后回到列表", "seen": saved, "ok": bool(saved.get("left"))}]


def verify(lab, manifest, params, camera_code=None):
    want = {**params["values"], "barcode": params["values"]["code_value"]}
    want.pop("code_value")
    got = lab.python(manifest["site"], f"""
row = frappe.db.get_value("ERP Product", {{"product_name": {want['product_name']!r}}}, {list(want)!r}, as_dict=True) or {{}}
print(json.dumps(row, default=float))
""")
    wrong = {key: {"want": value, "got": got.get(key)} for key, value in want.items() if got.get(key) != value}
    return [{"case": "填的每一格都落了库", "seen": wrong or got, "ok": bool(got) and not wrong}]
