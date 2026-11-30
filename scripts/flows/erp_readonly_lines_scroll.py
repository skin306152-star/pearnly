"""流程用例：单据只读明细（已提交的入库单查看、收银小票查看）在手机与电脑上都看全（11-30 手机表格第二步 C，`p.trade.show_lines` → 共用 `p.table`）。

准备：两件长名称物料，按正式入库建一张 3 行的入库单并提交（同一仓）。
- 入库页点开这张单：明细是只读表（不再是原生 Grid，没有添加行 / 删除 / 编辑格），列 = 物料、仓库、数量、单位、成本；
  手机上表格自己横滑、页面不横滑、长物料名折行不截；排序照旧；弹窗表不冻结、不挂选列。
- 收银：开班、卖两件（两行）→ 小票查看器：明细只读表（物料、仓库、数量、单位、单价、折扣、税率），同上判据。
"""
from __future__ import annotations

import json
import uuid

from desk_table_scroll import checks, lib
from erp_lib import company

TITLE = "单据只读明细（入库单查看、收银小票）手机上看全：同列同序、表格横滑、长名折行、不是可编辑表"
DIALOG = "document.querySelector('.modal.show [data-fieldname=\"lines\"] .datatable')"


def prepare(lab, manifest):
    co = company(manifest)
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import documents
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
tag = {uuid.uuid4().hex[:6]!r}
frappe.set_user("admin@erp.regression")
companies.set_active_company({co!r})
warehouse = frappe.get_all("ERP Warehouse", filters={{"company": {co!r}, "is_active": 1}}, pluck="name", order_by="creation asc", limit=1)[0]
long = "ผ้าใบกันน้ำเคลือบซิลิโคนสองด้านสีน้ำเงินเข้มขนาดสามคูณสี่เมตร"
picks = [service.create_product(product_name=f"{{long}} {{tag}} {{n}}", code=f"RO-{{tag}}-{{n}}", unit_price=150)["name"] for n in (1, 2)]
picks.append(service.create_product(product_name=f"ชิ้น {{tag}}", code=f"RO-{{tag}}-3", unit_price=20)["name"])
doc = documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), reason="flow readonly lines", submit=True,
                             lines=[{{"product": p, "qty": 5 + i, "unit_cost": 12.5 * (i + 1), "warehouse": warehouse}} for i, p in enumerate(picks)])
frappe.db.commit()
print(json.dumps({{"entry": doc["name"], "doc_no": frappe.db.get_value("ERP Stock Entry", doc["name"], "doc_no"), "products": picks}}))
""")
    lab.set_fields(manifest["site"], "ERP Company", co, {"pos_enabled": 1})
    return {**out, "uuid": uuid.uuid4().hex, "cases": []}


def steps(params, camera_code=None):
    D = lib(DIALOG)
    doc_no, uid = json.dumps(params["doc_no"]), json.dumps(params["uuid"])
    first, second = (json.dumps(p) for p in params["products"][:2])
    api = "'pearnly_erp_portal.cashier.api."
    probe = "await wait_table(); const s=state(); await to_end(); const e=state(); await to_start(); await sort(0); const o=state(); await unsort(0);"
    grid = "const grid=Boolean(document.querySelector('.modal.show [data-fieldname=\"lines\"] .form-grid'));"
    close = "document.querySelector('.modal.show .btn-modal-close, .modal.show [data-dismiss=modal]')?.click(); await sleep(500);"
    return [
        {"name": "入库单查看", "shot": True, "file": "1-stock-in", "js": D +
         "frappe.set_route('pearnly-stock-in'); for(let k=0;k<80&&frappe.get_route()[0]!=='pearnly-stock-in';k++) await sleep(250);"
         f"let row=null; for(let k=0;k<80&&!row;k++){{ row=[...(frappe.container?.page?.querySelectorAll('.list-row-container')||[])].find(r=>(r.innerText||'').includes({doc_no})); if(!row) await sleep(250); }}"
         "row?.querySelector('.list-row')?.click(); await sleep(800);" + probe + grid + "return {opened:s, scrolled:e, ordered:o, grid};"},
        {"name": "收银小票", "shot": True, "file": "2-receipt", "js": D + close +
         f"await frappe.call({{method:{api}api_open_shift', args:{{opening_float:0}}, type:'POST'}}).catch(()=>null);"
         f"const r=await frappe.call({{method:{api}api_create_sale', type:'POST', args:{{lines:[{{product:{first}, qty:2, unit_price:150}}, {{product:{second}, qty:1, unit_price:150}}],"
         f" payments:[{{method:'cash', amount:450}}], client_uuid:{uid}}}}});"
         "const sale=(r.message||{}).name; if(!sale) return {error:'no sale'}; const t=await frappe.pearnly.trade.texts(); void frappe.pearnly.trade.receipt_view(sale, t);"
         + probe + grid + "return {opened:s, scrolled:e, ordered:o, grid, sale};"},
        {"name": "关闭", "js": D + close + "return {};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for step, label, columns in (("入库单查看", "入库单只读明细", 5), ("收银小票", "收银小票只读明细", 7)):
        seen = by.get(step) or {}
        opened, scrolled, ordered = (seen.get(k) or {} for k in ("opened", "scrolled", "ordered"))
        out += checks(label, opened, scrolled, ordered, columns=columns)
        out.append({"case": f"{label}：只读表（不是可编辑的原生 Grid）、不冻结、不挂选列", "seen": {"grid": seen.get("grid"), "sticky": scrolled.get("sticky")},
                    "ok": bool(opened.get("labels")) and seen.get("grid") is False and (scrolled.get("sticky") or []) == []})
    return out


def verify(lab, manifest, params, camera_code=None):
    return []
