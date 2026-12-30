"""流程用例：公司由 Express 改接 MR.ERP，两边都有供应商编码 S001、却是税号不同的两家（D-139，12-27）；以及系统自动挂上的对方档不盖掉这一家
以前答过的「新建」（D-140）。

造数据：`erp_cc_guide_mrerp_lib` 的公司与编造连接（不带凭据）+ `mrerp_new_unit_lib`（合成主档）；一个从 Express 同步来的供应商档 S001 和一张它的
采购单；改接 MR.ERP 后落一次 MR.ERP 主档（真的落库函数）：S001 是同名、税号不同的另一家，另有两个同名、没有税号的档。备数时照后台任务准备
一次（`mrerp.push.run`，准备就停下，不连网）。
1. 单据页点「MR.ERP」：一道对方档题（MR.ERP 里的 S001 或新建），选「新建」；保存；
verify：同步没有把旧档改写成另一家；单停下是要人选，不是直接挂 S001；答「新建」后不带编码、不再问；没有税号的那一家答过「新建」，后来没选供应商
的单不挂到最近用过的同名档，人在栏里选了的照人选的。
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

TITLE = "ERP 公司由 Express 改接 MR.ERP：两边编码相同、却是税号不同的两家，采购单不挂过去、弹窗问；系统自动挂的档不盖掉答过的「新建」（D-139 / D-140）"
USER = base.USER
OURS, THEIRS = "0105561000054", "0105561116001"  # 编造（过校验位）
NEW = "__new__"


def prepare(lab, manifest):
    tag = "msc" + uuid.uuid4().hex[:6]
    site = manifest["site"]
    made = lab.python(site, f"TAG, DIRECTION = {tag!r}, 'purchase'\n" + base.SEED)
    params = {"tag": tag, "company": made["company"], "business": "purchase", "cases": []}
    try:
        lab.set_fields(site, "ERP Company", made["company"], {
            "mrerp_enabled": 1, "express_enabled": 0, "mrerp_connection": made["connection"], "mrerp_account_set": base.SET,
            "mrerp_company": "tax:" + base.BOOK_TAX, "mrerp_linked_at": base._five_minutes_ago(lab, site),
            "mrerp_defaults": json.dumps({base.SET: units.CHOSEN})})
        out = lab.python(site, units.MASTERS + f"""
from pearnly_core.express_rules.push import choices as rules
from pearnly_erp_portal.express import book_match, choices, masters, push
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.mrerp import choices as mr_choices, push as mr_push
from pearnly_erp_portal.purchasing import entry
co, tag, ours, theirs = {made['company']!r}, {tag!r}, {OURS!r}, {THEIRS!r}
mr_choices.observe({made['connection']!r}, {base.SET!r}, MR_PAGES, MR_FIELDS)
frappe.set_user({USER!r})
companies.set_active_company(co)
warehouse = frappe.get_all("ERP Warehouse", filters={{"company": co, "is_active": 1}}, pluck="name", limit_page_length=1)[0]
def post(number, picked=False, **party):
    return entry.post({{"company": co, "doc_date": frappe.utils.today(), "currency": "THB", "fx_rate": 1, "has_vat": 1, "price_mode": "exclusive",
        "doc_kind": "purchase_invoice", "update_stock": 0, "is_paid": 0, "doc_no": tag.upper() + "-" + str(number), "warehouse": warehouse,
        "lines": [{{"item_type": "goods", "description": "ของ " + tag, "qty": 1, "unit": "ชิ้น", "unit_price": 100, "vat_rate": 7, "warehouse": warehouse}}],
        **party}}, request_id="flow-msc-" + tag + str(number), pick_party=picked)["name"]
queue, push.queue = push.queue, lambda doctype, name: None  # 备数入账不排写账（只在这个进程里）
try:
    masters._parties(masters.SUPPLIER, co, "EXPRESS", [{{"code": "S001", "name": "ผู้ขาย " + tag, "tax_id": ours, "branch": "00000"}}],
                     masters._supplier_fields)
    old = frappe.db.get_value("ERP Supplier", {{"express_company": co, "express_code": "S001"}}, "name")
    first = post(1, supplier=old, supplier_name="ผู้ขาย " + tag, supplier_tax_id=ours)
    facts = [{{"code": "S001", "name": "ผู้ขาย " + tag, "tax_id": theirs, "branch": "00000"}},
             {{"code": "V001", "name": "ร้าน " + tag, "tax_id": "", "branch": "00000"}}, {{"code": "V002", "name": "ร้าน " + tag, "tax_id": "", "branch": "00000"}}]
    for _again in (1, 2):  # 再落一次不多建
        masters._parties(masters.SUPPLIER, co, "FLOWBOOK", facts, masters._supplier_fields, masters.MRERP)
    frappe.db.commit()
    record = {{code: frappe.db.get_value("ERP Supplier", {{"express_company": co, "express_code": code, "ledger": "mrerp"}}, "name") for code in ("V001", "V002")}}
    used = post(2, supplier=record["V001"])  # 最近在单据上用过的是 V001
    choices.remember(co, "party", rules.party_subject("purchase", "", "", "ร้าน " + tag), rules.NEW, book=book_match.answer_key(co))  # 这一家以前答过「新建」
    frappe.db.commit()
    unpicked = post(3, supplier_name="ร้าน " + tag)
    chosen = post(4, picked=True, supplier=record["V002"], supplier_name="ร้าน " + tag)
finally:
    push.queue = queue
frappe.db.set_value(push.PURCHASE, first, {{"ledger_state": "queued", "ledger_reason": "", "ledger_target": "mrerp"}}, update_modified=False)
frappe.db.commit()
mr_push.run(push.PURCHASE, first, push.document)
held = frappe.db.get_value(push.PURCHASE, first, ["ledger_state", "ledger_reason", "ledger_needed"], as_dict=True)
rows = frappe.get_all("ERP Supplier", filters={{"express_company": co, "express_code": "S001"}}, fields=["name", "tax_id", "ledger", "is_active"], limit_page_length=10)
print(json.dumps({{"doc": first, "docs": [first, used, unpicked, chosen], "old": old, "record": record, "held": held, "rows": rows,
    "unpicked": frappe.db.get_value(push.PURCHASE, unpicked, "supplier")}}, default=str))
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
        f"await d.set_value(picks[0].name, {NEW!r}); await new Promise(r=>setTimeout(r,500));"
        "d.$wrapper.find('.btn-primary:visible').first().click(); await idle(); await new Promise(r=>setTimeout(r,2500));"
        "const again=window.cur_dialog&&cur_dialog.$wrapper.is(':visible')?Object.keys(cur_dialog.fields_dict).filter(n=>/^pick_/.test(n)):[];"
        "if(window.cur_dialog) cur_dialog.hide(); await idle(); return {button:true, title:d.title, picks, again};")}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "弹窗选对方档"), {})
    picks = [f for f in seen.get("picks") or [] if f.get("options")]
    return [
        {"case": "弹窗里一道对方档题：MR.ERP 里的 S001 或新建，不预选", "seen": seen,
         "ok": len(picks) == 1 and bool(picks[0].get("shown")) and not picks[0].get("value")
         and sorted(code for code in picks[0]["options"] if code) == sorted(["S001", NEW])},
        {"case": "保存后不再问第二次", "seen": seen, "ok": seen.get("again") == []},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.mrerp.push import known_parties
from pearnly_erp_portal.express import push
from pearnly_erp_portal.mrerp import push as mr_push
frappe.set_user({USER!r})
told = {{}}
for name in {params['docs']!r}:
    ready = mr_push.prepare(push.PURCHASE, name, push.document)
    told[name] = {{"hold": ready.get("hold"), "party": ((ready.get("payload") or {{}}).get("mappings") or {{}}).get(known_parties.MAPPING) or {{}}}}
print(json.dumps(told, default=str))
""")
    first, _used, unpicked, chosen = (got[name] for name in params["docs"])
    rows, held = {row["name"]: row for row in params["rows"]}, params["held"]
    code = lambda item: (item["party"].get("fields") or {}).get("party_code")  # noqa: E731
    return [
        {"case": "落 MR.ERP 主档不把 Express 的旧档改写成另一家：旧档原样停用，另建一条；再落一次不多建", "seen": params["rows"],
         "ok": len(rows) == 2 and (rows[params["old"]]["tax_id"], rows[params["old"]]["is_active"]) == (OURS, 0)
         and [(row["tax_id"], row["ledger"], row["is_active"]) for name, row in rows.items() if name != params["old"]] == [(THEIRS, "mrerp", 1)]},
        {"case": "推送停在要人选对方档，没有直接挂 S001", "seen": held,
         "ok": (held["ledger_state"], held["ledger_reason"]) == ("held", "choice_needed:mrerp")
         and [item.get("kind") for item in json.loads(held.get("ledger_needed") or "[]")] == ["party"]},
        {"case": "答「新建」后再准备：不停、不带编码，答案随单带过去", "saved": first,
         "ok": not first["hold"] and not first["party"].get("code") and not code(first) and NEW in (first["party"].get("answers") or {}).values()},
        {"case": "这一家答过「新建」：没选供应商的单不挂最近用过的同名档", "saved": [params["unpicked"], unpicked],
         "ok": params["unpicked"] not in params["record"].values() and not unpicked["hold"] and not unpicked["party"].get("code") and not code(unpicked)},
        {"case": "人在供应商栏选了的照人选的", "saved": chosen,
         "ok": not chosen["hold"] and code(chosen) == "V002" and "V002" in (chosen["party"].get("answers") or {}).values()},
    ]


def cleanup(lab, manifest, params):
    docs = [name for name in params.get("docs") or () if name]
    if docs:
        void_documents(lab, manifest["site"], docs)
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import book_match, choices
frappe.db.delete(choices.CHOICE, {{"company": {params['company']!r}}})
frappe.db.delete("ERP Supplier", {{"express_company": {params['company']!r}}})
frappe.db.commit()
print("{{}}")
""")
    base.cleanup(lab, manifest, params)
