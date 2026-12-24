"""流程用例：ERP 采购答「记入费用」后写 MR.ERP，识别补的「不可抵扣的增值税」那一行挂通用费用物料，不当新物料问单位、不在 MR.ERP 建档（12-25 D-114）。

真机现场（第二批 97648d00f，ERP CC 引导采购，MR.ERP 测试账套，BE-6912-81）：票面买方是别家公司，151 + 税 10.57，答「记入费用」后多出一题
「无法确定这件新物料的单位」（物料是 ภาษีซื้อที่ขอคืนไม่ได้），写成 PG691225-843529 两行，MR.ERP 物料档里多一件。主会话 12-25 定 B：同类只一套
记法——写 Express 这一行是非库存行，Cowork 记费用写 MR.ERP 用通用费用物料 EXPENSE；这里同用那一件，货品行照常（成本不含税）。

造数据：`erp_cc_guide_mrerp_lib` 的公司与编造连接（不带凭据）+ `mrerp_new_unit_lib`（合成主档：单位表 ชิ้น、กล่อง）；一张采购单两行：
新物料 2 กล่อง 共 151（单位表里有，本来就不问），识别补的「不可抵扣的增值税」服务行 10.57；单据不带 VAT（记入费用），合计 161.57。
备数时照后台任务准备一次（`mrerp.push.run`，不连网）。
1. 单据页点「MR.ERP」：没有要选的单位（原来那一行要选单位）；
verify：准备不停在要人选；导入载荷两行：货品 151、税那一行标成记费用物料；导入表货品行同额同码、税那一行是通用费用物料的码 10.57，
税率「นอกระบบ」（不进进项税报告）；随单新建的只有那件货。没有凭据，导入停在没有登录，流程不核真导入（不建 EXPENSE，那一步要连 MR.ERP）。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp_cc_guide_mrerp_lib as base  # noqa: E402
import mrerp_new_unit_lib as units  # noqa: E402
from desk_list import ACTION, IDLE  # noqa: E402
from erp_lib import void_documents  # noqa: E402

TITLE = "ERP 采购答「记入费用」写 MR.ERP：不可抵扣的增值税那一行挂通用费用物料，不问单位、不建别的物料，货品行 151 照常、税率 นอกระบบ（12-25 D-114）"
USER = base.USER


def prepare(lab, manifest):
    tag = "vex" + uuid.uuid4().hex[:6]
    site = manifest["site"]
    made = lab.python(site, f"TAG, DIRECTION = {tag!r}, 'purchase'\n" + base.SEED)
    params = {"tag": tag, "company": made["company"], "business": "purchase", "cases": []}
    try:
        lab.set_fields(site, "ERP Company", made["company"], {
            "mrerp_enabled": 1, "express_enabled": 0, "mrerp_connection": made["connection"], "mrerp_account_set": base.SET,
            "mrerp_company": "tax:" + base.BOOK_TAX, "mrerp_linked_at": base._five_minutes_ago(lab, site),
            "mrerp_defaults": json.dumps({base.SET: units.CHOSEN})})
        out = lab.python(site, units.MASTERS + f"""
from pearnly_erp_portal.express import push
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.mrerp import choices as mr_choices, push as mr_push
from pearnly_erp_portal.products import service as products
from pearnly_erp_portal.purchasing import entry, recognition, suppliers
co, tag = {made['company']!r}, {tag!r}
mr_choices.observe({made['connection']!r}, {base.SET!r}, MR_PAGES, MR_FIELDS)
frappe.set_user({USER!r})
companies.set_active_company(co)
warehouse = frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, pluck="name", limit_page_length=1)[0]
queue, push.queue = push.queue, lambda doctype, name: None  # 备数入账不排写账（只在这个进程里）
try:
    supplier = suppliers.create_supplier(supplier_name="ผู้ขาย " + tag)["name"]
    item = products.create_product(product_name="MR goods " + tag, unit="กล่อง", unit_price=75.5, default_cost=75.5)["name"]
    vat_name = recognition._vat_line_name()  # 识别补这一行用的站点用词（同 `_non_claimable_vat`）
    lines = [{{"product": item, "item_type": "goods", "description": "MR goods " + tag, "qty": 2, "unit": "กล่อง", "unit_price": 75.5,
              "vat_rate": 0, "warehouse": warehouse, "location": ""}},
             {{"item_type": "service", "description": vat_name, "qty": 1, "unit_price": 10.57, "vat_rate": 0}}]
    name = entry.post({{"company": co, "supplier": supplier, "doc_date": frappe.utils.today(), "currency": "THB", "fx_rate": 1, "has_vat": 0,
        "doc_kind": "purchase_invoice", "update_stock": 1, "is_paid": 0, "doc_no": tag.upper() + "-1",
        "warehouse": warehouse, "lines": lines}}, request_id="flow-vex-" + tag)["name"]
finally:
    push.queue = queue
frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": "", "ledger_target": "mrerp"}}, update_modified=False)
frappe.db.commit()
mr_push.run(push.PURCHASE, name, push.document)
held = frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_needed", "grand_total"], as_dict=True)
print(json.dumps({{"doc": name, "held": held, "vat_name": vat_name}}, default=str))
""")
    except Exception:
        cleanup(lab, manifest, params)
        raise
    return {**params, **out}


def steps(params, camera_code=None):
    return [{"name": "点 MR.ERP 看要不要选单位", "shot": True, "file": "1-mrerp", "js": (
        IDLE + ACTION + "await idle();"
        f"frappe.set_route('pearnly-purchase', {params['doc']!r}); await idle();"
        "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250));"
        "await new Promise(r=>setTimeout(r,1200)); await idle();"
        "const via=await action('MR.ERP'); if(!via) return {button:false};"
        "for(let k=0;k<20&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await new Promise(r=>setTimeout(r,250)); await idle();"
        "const d=window.cur_dialog&&cur_dialog.$wrapper.is(':visible')?cur_dialog:null;"
        "const picks=d?Object.values(d.fields_dict).filter(f=>/^pick_/.test(f.df.fieldname||'')).map(f=>({name:f.df.fieldname, label:f.df.label})):[];"
        "const text=d?d.$wrapper.text():''; if(d) d.hide(); await idle(); return {button:true, dialog:!!d, picks, text:text.slice(0,400)};")}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "点 MR.ERP 看要不要选单位"), {})
    picks = seen.get("picks") or []
    return [
        {"case": "单据页「MR.ERP」没有为不可抵扣的增值税那一行出单位题", "seen": seen,
         "ok": bool(seen.get("button")) and not any(params.get("vat_name", "") in (pick.get("label") or "") for pick in picks)
         and not picks},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.mrerp import new_units
from pearnly_core.mrerp.push.xlsx import fmt, purchase as xlsx_purchase
from pearnly_erp_portal.express import push
from pearnly_erp_portal.mrerp import push as mr_push
frappe.set_user({USER!r})
name, tag = {params['doc']!r}, {params['tag']!r}
ready = mr_push.prepare(push.PURCHASE, name, push.document)
payload = ready.get("payload") or {{}}
flat = (payload.get("histories") or [{{}}])[0]
maps = payload.get("mappings") or {{}}
items = (flat.get("fields") or {{}}).get("items") or []
rows = xlsx_purchase._detail_rows(flat, maps) if flat else []
print(json.dumps({{"hold": ready.get("hold"), "needed": ready.get("needed"), "items": items, "rows": rows,
    "kind": fmt.mrerp_tax_kind(flat, purchase=True) if flat else "", "label": fmt.vat_label(fmt.mrerp_tax_kind(flat, purchase=True), maps) if flat else "",
    "new": sorted(new_units.line_name(item) for item in new_units.goods_items_of(flat)) if flat else [],
    "expense_code": xlsx_purchase._expense_item_code(maps),
    "units": maps.get(new_units.MAPPING), "total": (flat.get("fields") or {{}}).get("total_amount"),
    "now": frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason"], as_dict=True)}}, default=str))
""")
    held = params.get("held") or {}
    vat_name = params.get("vat_name") or ""
    items, rows = got.get("items") or [], got.get("rows") or []
    return [
        {"case": "后台准备没有停在要人选单位（原来为税那一行停在 choice_needed:mrerp）", "seen": held,
         "ok": held.get("ledger_reason") != "choice_needed:mrerp" and vat_name not in str(held.get("ledger_needed") or "")},
        {"case": "再准备一次也不要人选；载荷两行：货品 151 照常，税那一行 10.57 标成记通用费用物料，合计 161.57", "saved": got,
         "ok": not got.get("hold") and [(item.get("name"), item.get("amount"), bool(item.get("expense_line"))) for item in items]
         == [("MR goods " + params["tag"], "151.00", False), (vat_name, "10.57", True)] and got.get("total") == "161.57"},
        {"case": "随单新建的只有那件货，没有「不可抵扣的增值税」这件物料，也不为它记单位", "saved": got.get("new"),
         "ok": got.get("new") == ["MR goods " + params["tag"]] and all(vat_name not in str(key) for key in (got.get("units") or {}))},
        {"case": "导入表：货品行 151，税那一行是通用费用物料的码、10.57；税率 นอกระบบ（不进进项税报告）",
         "saved": {"rows": rows, "kind": got.get("kind"), "label": got.get("label"), "expense_code": got.get("expense_code")},
         "ok": len(rows) == 2 and abs(float(rows[0]["amount"]) - 151) < 0.005 and rows[0]["code"] != got.get("expense_code")
         and rows[1]["code"] == got.get("expense_code") and abs(float(rows[1]["amount"]) - 10.57) < 0.005
         and got.get("kind") == "outside" and got.get("label") == "นอกระบบ"},
    ]


def cleanup(lab, manifest, params):
    if params.get("doc"):
        void_documents(lab, manifest["site"], [params["doc"]])
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import choices
frappe.db.delete(choices.CHOICE, {{"company": {params['company']!r}}})
frappe.db.commit()
print("{{}}")
""")
    base.cleanup(lab, manifest, params)
