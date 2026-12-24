"""流程用例：账本是 MR.ERP 的公司，采购单的供应商在 MR.ERP 里同税号有两个档 → 单据「MR.ERP」弹窗问这张单挂哪个档（同 Express 那一题，
不预选），选一次再交；挂上已有的档、不新建（D-104，12-25）。

造数据：`erp_cc_guide_mrerp_lib` 的公司与编造连接（不带凭据）+ `mrerp_new_unit_lib`（合成主档）；一个本地供应商（没有 MR.ERP 码）和两个
从 MR.ERP 同步来的同税号供应商档（``ledger = mrerp``，码都不是税号）；一张这家供应商的采购单。备数时照后台任务准备一次（`mrerp.push.run`，
准备就停下，不连网）。
1. 单据页点「MR.ERP」：一道对方档题，列两个档、不预选；选第二个；保存；
verify：停下时原因是要人选；选的记在这张单自己的键上（不按这一家记）；再准备时载荷里带上这个答案、不再要人选；同税号的下一张单照样问。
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

TITLE = "ERP 采购单推 MR.ERP：供应商在 MR.ERP 里同税号有两个档，单据弹窗选一次挂哪个档，再交时带上、不新建（D-104）"
USER = base.USER
SELLER_TAX = "0105561000054"  # 编造（过校验位）


def prepare(lab, manifest):
    tag = "mpt" + uuid.uuid4().hex[:6]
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
from pearnly_erp_portal.purchasing import entry, suppliers
co, tag, tax = {made['company']!r}, {tag!r}, {SELLER_TAX!r}
mr_choices.observe({made['connection']!r}, {base.SET!r}, MR_PAGES, MR_FIELDS)
frappe.set_user({USER!r})
companies.set_active_company(co)
warehouse = frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, pluck="name", limit_page_length=1)[0]
queue, push.queue = push.queue, lambda doctype, name: None  # 备数入账不排写账（只在这个进程里）
try:
    supplier = suppliers.create_supplier(supplier_name="ผู้ขาย " + tag, tax_id=tax)["name"]
    synced = []
    for code in ("MP1" + tag[-4:].upper(), "MP2" + tag[-4:].upper()):
        row = frappe.get_doc({{"doctype": "ERP Supplier", "supplier_name": "ผู้ขาย " + tag, "tax_id": tax, "branch_no": "00000", "is_active": 1,
                              "express_company": co, "express_code": code, "origin": "mrerp", "ledger": "mrerp"}})
        row.flags.express_sync = True
        row.insert(ignore_permissions=True)
        synced.append(code)
    names = []
    for number in (1, 2):
        names.append(entry.post({{"company": co, "supplier": supplier, "doc_date": frappe.utils.today(), "currency": "THB", "fx_rate": 1, "has_vat": 1,
            "price_mode": "exclusive", "doc_kind": "purchase_invoice", "update_stock": 0, "is_paid": 0, "doc_no": tag.upper() + "-" + str(number),
            "warehouse": warehouse, "lines": [{{"item_type": "goods", "description": "ของ " + tag, "qty": 1, "unit": "ชิ้น", "unit_price": 100, "vat_rate": 7,
                                                "warehouse": warehouse}}]}}, request_id="flow-mpt-" + tag + str(number))["name"])
finally:
    push.queue = queue
held = []
for name in names:
    frappe.db.set_value(push.PURCHASE, name, {{"ledger_state": "queued", "ledger_reason": "", "ledger_target": "mrerp"}}, update_modified=False)
    frappe.db.commit()
    mr_push.run(push.PURCHASE, name, push.document)
    held.append(frappe.db.get_value(push.PURCHASE, name, ["ledger_state", "ledger_reason", "ledger_needed"], as_dict=True))
print(json.dumps({{"doc": names[0], "second": names[1], "held": held, "synced": synced, "supplier": supplier}}, default=str))
""")
    except Exception:
        cleanup(lab, manifest, params)
        raise
    return {**params, **out}


def steps(params, camera_code=None):
    return [{"name": "弹窗选对方档", "shot": True, "file": "1-party", "js": (
        IDLE + ACTION + "await idle();"
        f"frappe.set_route('pearnly-purchase', {params['doc']!r}); await idle();"
        "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250));"
        "await new Promise(r=>setTimeout(r,1200)); await idle();"
        "const via=await action('MR.ERP'); if(!via) return {button:false};"
        "for(let k=0;k<80&&!(window.cur_dialog&&cur_dialog.$wrapper.is(':visible'));k++) await new Promise(r=>setTimeout(r,250)); await idle();"
        "const d=cur_dialog; const picks=Object.values(d.fields_dict).filter(f=>/^pick_/.test(f.df.fieldname||'')).map(f=>({name:f.df.fieldname,"
        "label:f.df.label, value:f.get_value()||'', shown:f.$wrapper.is(':visible'), options:(f.df.options||[]).map(o=>typeof o==='string'?o:o.value)}));"
        "if(picks.length!==1) return {button:true, title:d.title, picks};"
        f"await d.set_value(picks[0].name, {params['synced'][1]!r}); await new Promise(r=>setTimeout(r,500));"
        "d.$wrapper.find('.btn-primary:visible').first().click(); await idle(); await new Promise(r=>setTimeout(r,2500));"
        "const again=window.cur_dialog&&cur_dialog.$wrapper.is(':visible')?Object.keys(cur_dialog.fields_dict).filter(n=>/^pick_/.test(n)):[];"
        "if(window.cur_dialog) cur_dialog.hide(); await idle(); return {button:true, title:d.title, picks, again};")}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "弹窗选对方档"), {})
    picks = [f for f in seen.get("picks") or [] if f.get("options")]
    return [
        {"case": "弹窗里一道对方档题：列 MR.ERP 里同税号的两个档、不预选", "seen": seen,
         "ok": len(picks) == 1 and bool(picks[0].get("shown")) and not picks[0].get("value")
         and [code for code in picks[0]["options"] if code] == params["synced"]},
        {"case": "保存后不再问第二次", "seen": seen, "ok": seen.get("again") == []},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.express_rules.push import choices as rules
from pearnly_core.mrerp.push import known_parties
from pearnly_erp_portal.express import choices, push
from pearnly_erp_portal.mrerp import push as mr_push
frappe.set_user({USER!r})
rows = frappe.get_all(choices.CHOICE, filters={{"company": {params['company']!r}, "kind": "party"}}, fields=["subject", "value"], limit_page_length=20)
ready = mr_push.prepare(push.PURCHASE, {params['doc']!r}, push.document)
again = mr_push.prepare(push.PURCHASE, {params['second']!r}, push.document)
told = ((ready.get("payload") or {{}}).get("mappings") or {{}}).get(known_parties.MAPPING) or {{}}
print(json.dumps({{"choices": [[r.subject, r.value] for r in rows], "hold": ready.get("hold"), "told": told,
    "second": [item.get("kind") for item in again.get("needed") or []], "synced": frappe.db.count("ERP Supplier", {{"tax_id": {SELLER_TAX!r}, "ledger": "mrerp"}}),
    "now": frappe.db.get_value(push.PURCHASE, {params['doc']!r}, ["ledger_state", "ledger_reason"], as_dict=True)}}, default=str))
""")
    held = [item or {} for item in params.get("held") or []]
    picked = params["synced"][1]
    return [
        {"case": "准备时两张都停在要人选，题是对方档（没有连网）", "seen": held,
         "ok": len(held) == 2 and all((item.get("ledger_state"), item.get("ledger_reason")) == ("held", "choice_needed:mrerp")
                                      and [q.get("kind") for q in json.loads(item.get("ledger_needed") or "[]")] == ["party"] for item in held)},
        {"case": "选的档只记在这张单自己的键上（不按这一家记）", "saved": got["choices"],
         "ok": len(got["choices"]) == 1 and got["choices"][0][1] == picked and "|doc:" in got["choices"][0][0]},
        {"case": "再准备时不再停、载荷里带上这个答案（交导入那一步照现读的再判），没有替它挂同步来的码", "saved": got,
         "ok": not got.get("hold") and picked in (got["told"].get("answers") or {}).values() and not got["told"].get("code")},
        {"case": "同税号的下一张单照样问；MR.ERP 档没有多出来", "saved": got,
         "ok": got["second"] == ["party"] and got["synced"] == 2},
        {"case": "再交之后不再停在要人选", "saved": got["now"], "ok": (got.get("now") or {}).get("ledger_reason") != "choice_needed:mrerp"},
    ]


def cleanup(lab, manifest, params):
    docs = [name for name in (params.get("doc"), params.get("second")) if name]
    if docs:
        void_documents(lab, manifest["site"], docs)
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import choices
frappe.db.delete(choices.CHOICE, {{"company": {params['company']!r}}})
frappe.db.delete("ERP Supplier", {{"express_company": {params['company']!r}, "ledger": "mrerp", "tax_id": {SELLER_TAX!r}}})
frappe.db.commit()
print("{{}}")
""")
    base.cleanup(lab, manifest, params)
