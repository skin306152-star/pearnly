"""流程用例：账本是 MR.ERP 的公司，采购单里新物料的单位 MR.ERP 单位表里没有 → 单据「MR.ERP」弹窗选一次单位，再交时带上（用户 12-22；12-23）。

造数据：`erp_cc_guide_mrerp_lib` 的公司与编造连接（不带凭据）+ `mrerp_new_unit_lib`（合成主档）；一张采购单三行新物料：单位「แพ็คพิเศษ」
（单位表里没有）、单位「กล่อง」（有）、第三行没选物料也没写单位（随单新建：不许拿系统默认的 ชิ้น 当票面写的，D-40）；
第四行 24 ชิ้น，MR.ERP 已有这件、按「กล่อง」买卖，ERP 也没定过换算（D-80）。备数时照后台任务准备一次（`mrerp.push.run`，准备就停下，不连网）。
1. 单据页点「MR.ERP」：三道单位题，不预选；第一、三行列整张单位表，选「กล่อง」；第四行列它的单位与两个方向的换算，填「1 กล่อง = 12 ชิ้น」；保存；接着弹第一行的换算，填 2；
verify：停下时原因是要人选；选过的记在公司的选择里；再准备时载荷里三件各带各的单位（第三件是人选的，不是默认的 PCS）、不再要人选。没有凭据，导入停在没有登录。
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

TITLE = "ERP 采购单推 MR.ERP：单位表里没有票面单位的新物料选一次单位，MR.ERP 已有而单位换不过去的填一次换算，再交时带上（12-24）"
USER = base.USER


def prepare(lab, manifest):
    tag = "mnu" + uuid.uuid4().hex[:6]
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
from pearnly_erp_portal.purchasing import entry, suppliers
co, tag = {made['company']!r}, {tag!r}
mr_boxed("MR boxed D " + tag)
mr_choices.observe({made['connection']!r}, {base.SET!r}, MR_PAGES, MR_FIELDS)
frappe.set_user({USER!r})
companies.set_active_company(co)
warehouse = frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, pluck="name", limit_page_length=1)[0]
queue, push.queue = push.queue, lambda doctype, name: None  # 备数入账不排写账（只在这个进程里）
try:
    supplier = suppliers.create_supplier(supplier_name="ผู้ขาย " + tag)["name"]
    lines = []
    for label, unit in (("new A", "แพ็คพิเศษ"), ("new B", "กล่อง"), ("boxed D", "ชิ้น")):
        item = products.create_product(product_name="MR " + label + " " + tag, unit=unit, unit_price=100, default_cost=100)["name"]
        lines.append({{"product": item, "item_type": "goods", "description": "MR " + label + " " + tag, "qty": 24 if unit == "ชิ้น" else 1, "unit": unit,
                      "unit_price": 100, "vat_rate": 7, "warehouse": warehouse, "location": ""}})
    lines.append({{"item_type": "goods", "description": "MR new C " + tag, "qty": 1, "unit_price": 100, "vat_rate": 7, "warehouse": warehouse}})
    name = entry.post({{"company": co, "supplier": supplier, "doc_date": frappe.utils.today(), "currency": "THB", "fx_rate": 1, "has_vat": 1,
        "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 1, "is_paid": 0, "doc_no": tag.upper() + "-1",
        "warehouse": warehouse, "lines": lines}}, request_id="flow-mnu-" + tag)["name"]
finally:
    push.queue = queue
frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": "", "ledger_target": "mrerp"}}, update_modified=False)
frappe.db.commit()
mr_push.run(push.PURCHASE, name, push.document)
held = frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_needed"], as_dict=True)
print(json.dumps({{"doc": name, "held": held}}, default=str))
""")
    except Exception:
        cleanup(lab, manifest, params)
        raise
    return {**params, **out}


def steps(params, camera_code=None):
    return [{"name": "弹窗选单位", "shot": True, "file": "1-unit", "js": (
        IDLE + ACTION + "await idle();"
        f"frappe.set_route('pearnly-purchase', {params['doc']!r}); await idle();"
        "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250));"
        "await new Promise(r=>setTimeout(r,1200)); await idle();"
        "const via=await action('MR.ERP'); if(!via) return {button:false};"
        "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await new Promise(r=>setTimeout(r,250)); await idle();"
        "const d=cur_dialog; const picks=Object.values(d.fields_dict).filter(f=>/^pick_/.test(f.df.fieldname||'')).map(f=>({name:f.df.fieldname,"
        "label:f.df.label, value:f.get_value()||'', shown:f.$wrapper.is(':visible'), options:(f.df.options||[]).map(o=>typeof o==='string'?o:o.value)}));"
        "if(picks.length!==4) return {button:true, title:d.title, picks};"
        "for(const pick of picks.filter(x=>x.options.length)) await d.set_value(pick.name, pick.options.includes('per')?'per':'BOX');"
        "await new Promise(r=>setTimeout(r,500)); const number=picks.find(x=>/_number$/.test(x.name));"
        "const asked=number&&d.fields_dict[number.name].$wrapper.is(':visible'); if(number) await d.set_value(number.name,12); await new Promise(r=>setTimeout(r,300));"
        "d.$wrapper.find('.btn-primary:visible').first().click(); await idle(); await new Promise(r=>setTimeout(r,2500));"
        "const again=window.cur_dialog&&cur_dialog.$wrapper.is(':visible')?Object.keys(cur_dialog.fields_dict).filter(n=>/^pick_/.test(n)):[];"
        "const more=window.cur_dialog&&cur_dialog.$wrapper.is(':visible')?cur_dialog:null; let second=null, third=[];"
        "if(more){second=Object.values(more.fields_dict).filter(f=>/^pick_/.test(f.df.fieldname||'')&&f.df.options?.length).map(f=>({label:f.df.label,"
        "options:(f.df.options||[]).map(o=>typeof o==='string'?o:o.value)}));"
        "await more.set_value('pick_0','factor'); await new Promise(r=>setTimeout(r,500)); await more.set_value('pick_0_number',2); await new Promise(r=>setTimeout(r,300));"
        "more.$wrapper.find('.btn-primary:visible').first().click(); await idle(); await new Promise(r=>setTimeout(r,2500));"
        "third=window.cur_dialog&&cur_dialog.$wrapper.is(':visible')?Object.keys(cur_dialog.fields_dict).filter(n=>/^pick_/.test(n)):[];}"
        "if(window.cur_dialog) cur_dialog.hide(); await idle(); return {button:true, title:d.title, picks, asked, again, second, third};")}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "弹窗选单位"), {})
    fields = seen.get("picks") or []
    picks, number = [f for f in fields if f.get("options")], [f for f in fields if (f.get("name") or "").endswith("_number")]
    return [
        {"case": "弹窗里新物料两道单位题，写明是哪件物料、不预选、列整张单位表", "seen": seen,
         "ok": len(picks) == 3 and all(label in (pick.get("label") or "") and pick.get("shown") and not pick.get("value")
                                       and [code for code in pick["options"] if code] == ["PCS", "BOX"]
                                       for label, pick in zip(("MR new A", "MR new C"), picks))},
        {"case": "MR.ERP 已有、单位换不过去的那件：列它的单位与两个方向的换算，选了换算才出一格数字", "seen": seen,
         "ok": len(picks) == 3 and "MR boxed D" in (picks[2].get("label") or "") and [c for c in picks[2]["options"] if c] == ["BOX", "per", "factor"]
         and len(number) == 1 and not number[0].get("shown") and bool(seen.get("asked"))},
        {"case": "保存后同一次接着弹一题：票面写แพ็คพิเศษ、记成 กล่อง 的那件问换算（用户 12-30，不照票面数写）；填 2 保存后不再问", "seen": seen,
         "ok": len(seen.get("second") or []) == 1 and "MR new A" in seen["second"][0]["label"]
         and [code for code in seen["second"][0]["options"] if code] == ["BOX", "per", "factor"] and seen.get("third") == []},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.mrerp import item_units, new_units
from pearnly_erp_portal.express import choices, push
from pearnly_erp_portal.mrerp import push as mr_push
frappe.set_user({USER!r})
name, tag = {params['doc']!r}, {params['tag']!r}
rows = frappe.get_all(choices.CHOICE, filters={{"company": {params['company']!r}, "kind": "unit"}}, fields=["value", "label"], limit_page_length=20)
ready = mr_push.prepare(push.PURCHASE, name, push.document)
print(json.dumps({{"units": sorted(r.value for r in rows), "labels": [r.label for r in rows],
    "answers": list((((ready.get("payload") or {{}}).get("mappings") or {{}}).get(item_units.ANSWERS) or {{}}).values()), "now": frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason"], as_dict=True),
    "hold": ready.get("hold"), "sent": ((ready.get("payload") or {{}}).get("mappings") or {{}}).get(new_units.MAPPING),
    "want": {{new_units.product_code("MR new A " + tag): "BOX", new_units.product_code("MR new B " + tag): "BOX",
             new_units.product_code("MR new C " + tag): "BOX"}}}}, default=str))
""")
    # 写成那一刻（不连网：导入换成「成功」，代码按共用层同一个函数取）→ 挂码、写回单位 → 主档同步落一次：不许多出同名的（12-24 D-71）
    linked = lab.python(manifest["site"], f"""
import sys, types
from pearnly_core.mrerp import new_units
from pearnly_core.mrerp.push import used_codes
from pearnly_erp_portal.express import masters, push
from pearnly_erp_portal.mrerp import connection as connections, contracts as mr_contracts, masters as mr_masters, push as mr_push
frappe.set_user({USER!r})
name, tag, co = {params['doc']!r}, {params['tag']!r}, {params['company']!r}

def imported(payload, target, secrets, url, today, on_sent=None):
    flat, maps = payload["histories"][0], json.loads(json.dumps(payload["mappings"]))
    maps["products"] = [{{"item_name": item["name"], "erp_code": new_units.product_code(item["name"])}} for item in flat["fields"]["items"]]
    return {{"status": "success", "docnum": "PN-FLOW", "reason": "", "meta": {{"codes": used_codes.of(flat, maps)}}, "menus": None, "masters": None}}

fake = types.ModuleType("pearnly_core.mrerp.push.execute")
fake.execute = imported
sys.modules["pearnly_core.mrerp.push.execute"] = fake
connections.lease = lambda connection: {{"username": "u", "password": "p", "system_url": "https://flow.invalid"}}
mr_masters.after_write = lambda company: None
frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": ""}}, update_modified=False)
frappe.db.commit()
push.mrerp_run(push.PURCHASE, name)
labels = ["MR new " + part + " " + tag for part in "ABC"]
masters._retire = lambda *args, **kwargs: 0
data = {{"units": [{{"code": "BOX", "name": "กล่อง"}}, {{"code": "PCS", "name": "ชิ้น"}}],
        "products": [{{"code": new_units.product_code(label), "name": label, "kind": "stock", "unit": "BOX"}} for label in labels]}}
masters._products(co, "Flow", data, "mrerp")
frappe.db.commit()
rows = frappe.get_all("ERP Product", filters={{"product_name": ["in", labels]}}, fields=["name", "product_name", "base_unit", "express_code", "express_company"], limit_page_length=20)
lines = frappe.get_all(push.LINES[push.PURCHASE], filters={{"parent": name}}, fields=["product", "unit"], order_by="idx asc", limit_page_length=5)
print(json.dumps({{"companies": frappe.db.count("ERP Company", {{"is_active": 1}}), "doc": frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_docnum", "supplier"], as_dict=True),
    "rows": rows, "lines": lines, "supplier": frappe.db.get_value("ERP Supplier", frappe.db.get_value(push.PURCHASE, name, "supplier"), "express_code")}}, default=str))
""")
    held = params.get("held") or {}
    return [
        {"case": "写进 MR.ERP 后代码挂回原来那三件，同步不多出同名的；没写过单位的那件，物料与单据行都是人选的单位", "saved": linked,
         "ok": linked["companies"] >= 2 and (linked["doc"] or {}).get("ledger_state") == "written" and len(linked["rows"]) == 3
         and all(row["express_code"] and row["express_company"] == params["company"] and row["base_unit"] == "กล่อง" for row in linked["rows"])
         # 单上还有一行是 MR.ERP 另有单位的那件（9b3eb2992 加的），这里只核 A、B、C；没写过单位的 C 是最后一行
         and {row["name"] for row in linked["rows"]} <= {line["product"] for line in linked["lines"]}
         and {line["product"]: line["unit"] for line in linked["lines"]}.get(
             next((row["name"] for row in linked["rows"] if " C " in row["product_name"]), None)) == "กล่อง"},
        {"case": "供应商也挂上 MR.ERP 里用的代码", "saved": linked.get("supplier"), "ok": bool(linked.get("supplier"))},
        {"case": "准备时停在要人选（没有连网）", "seen": held,
         "ok": (held.get("ledger_state"), held.get("ledger_reason")) == ("held", "choice_needed:mrerp")},
        {"case": "选过的单位记在公司的选择里；再准备时三件各带各的单位（没写单位的那件是人选的，不是默认的）、不再要人选", "saved": got,
         "ok": got["units"] == ["BOX", "BOX", "factor:2", "per:12"] and "1 กล่อง = 12 ชิ้น" in got["labels"] and sorted(got["answers"]) == ["factor:2", "per:12"] and not got.get("hold") and got["sent"] == got["want"]},
        {"case": "再交之后不再停在要人选", "saved": got["now"], "ok": (got.get("now") or {}).get("ledger_reason") != "choice_needed:mrerp"},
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
