"""流程用例：单据与按台记录的搜索框认同一套字段（12-22 搜索框字段统一 S4；字段只在 `masters/search_rules.DOCUMENTS` 定义一次）。

prepare 直接落库造一套能搜的单据（只供搜索，不过账、不写 Express）：一位客户、采购单（写账没成，待处理里也有）、销售单、收银小票、
收款、盘点单、按台记录各一；老数据另在另一家公司放一张同税号的采购单（反例：搜得到就是串公司）。
页面上真打字：采购记录、销售记录两页的搜索框按每个字段逐个搜；收银小票、收款、按台记录、手机采购页、待处理按页面实际调的接口搜；
盘点引导选盘点单、CC「列出单据」在服务端调产品函数。搜法：系统单号、票号、Express 单号、对方名称两个词、对方税号（带不带横线）、
摘要、记录号、末 8 位等。反例：词序倒过来、``%`` 当普通字。开着的页面与接口都只读。
"""
from __future__ import annotations

import json
import random

from erp_lib import JS

TITLE = "ERP 单据搜索框：采购、销售、小票、收款、待处理、盘点单、序列号按单号 / 对方 / 税号 / 摘要都搜得到"


def prepare(lab, manifest):
    seed = str(random.randint(10_000_000, 99_999_999))
    companies = manifest.get("companies") or [manifest["company"]]
    company = companies[0]
    data = {"tag": seed, "company": company, "tax": "0105" + seed + "1", "other": companies[1] if len(companies) > 1 else ""}
    lab.set_fields(manifest["site"], "ERP Company", company, {"pos_enabled": 1})  # 小票页按开了收银的公司列；格结束时还原
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.inventory import guide, warehouses
from pearnly_erp_portal.express import cc_tools
data = {json.dumps(data)}
tag, company = data["tag"], data["company"]
frappe.set_user("admin@erp.regression")
place = next(iter(frappe.get_all("ERP Warehouse", filters={{"company": company, "is_active": 1}}, pluck="name", limit=1)))
product = next(iter(frappe.get_all("ERP Product", filters={{"is_active": 1}}, pluck="name", limit=1)))
def put(doctype, **values):
    doc = frappe.get_doc({{"doctype": doctype, **values}})
    if doctype == "ERP Collection":
        doc.name = "COL-" + tag
    doc.set_new_name() if not doc.name else None
    doc.db_insert()
    return doc.name
customer = put("ERP Customer", customer_name="FlowDoc" + tag + " Rice Buyer", express_code="FD" + tag, tax_id=data["tax"],
               contact_phone="081-" + tag[:3] + "-" + tag[3:7], express_company=company, is_active=1)
# 另外 60 家同一段税号的客户（编码排在前面）：收款按税号的一段搜，命中再多家也不许漏掉这一家
for n in range(60):
    put("ERP Customer", customer_name="Crowd " + str(n) + " " + tag, express_code="CR" + tag[:4] + str(n).zfill(2), tax_id=data["tax"][:10] + str(100 + n),
        express_company=company, is_active=1)
ids = {{"customer": customer}}
def purchase(owner, **more):
    return put("Purchase Document", company=owner, doc_kind="goods", supplier_name="FlowDoc" + tag + " Steel Supply", supplier_tax_id=data["tax"],
               doc_date="2026-10-02", currency="THB", fx_rate=1, grand_total=107, payment_status="unpaid", status="submitted", **more)
ids["purchase"] = purchase(company, system_no="PSYS" + tag, doc_no="PNO" + tag, ledger_docnum="PRR" + tag, summary="100% pipe " + tag,
                           ledger_state="failed", ledger_reason="express.period_locked")
ids["foreign"] = purchase(data["other"], system_no="XSYS" + tag) if data["other"] else ""
ids["sales"] = put("ERP Sales Document", company=company, status="submitted", doc_kind="tax_invoice", source="manual", doc_date="2026-10-02",
                   buyer_name="FlowDoc" + tag + " Rice Buyer", customer=customer, system_no="SSYS" + tag, ledger_docnum="SIV" + tag,
                   summary="sold pipe " + tag, note="gate " + tag, grand_total=107, payment_status="unpaid", ledger_state="written")
till_of = put("ERP POS Terminal", terminal_name="Till " + tag, company=company, is_active=1)
ids["receipt"] = put("ERP Sale", receipt_no="RCP" + tag, sold_at="2026-10-02 10:00:00", sale_type="sale", status="completed", warehouse=place, terminal=till_of,
                     customer=customer, note="till " + tag, grand_total=107)
ids["collection"] = put("ERP Collection", company=company, doc_date="2026-10-02", customer="FD" + tag, status="written",
                        customer_name="FlowDoc" + tag + " Rice Buyer", invoice_summary="CIV" + tag, docnum="CRE" + tag, total=107)
ids["count"] = put("ERP Stock Count", title="Shelf " + tag, status="Active", warehouse=place, ledger_docnum="CNT" + tag)
ids["serial"] = put("ERP Serial No", product=product, company=company, serial_no="CHASSIS" + tag, serial_key="CHASSIS" + tag,
                    secondary_no="ENGINE" + tag, serial_tail="TL" + tag[:6], color="FlowBlue" + tag, status="in_stock", warehouse=place)
frappe.db.commit()
def counted(text):
    with companies.acting(company):
        found = guide.count_options({{"company": company, "answers": {{"action": "count"}}}}, txt=text)
    return [row["code"] for row in found["options"]] == [ids["count"]]
def told(kind, text):
    with companies.acting(company):
        found = json.loads(cc_tools.list_documents({{"kind": kind, "search": text}}))
    return any(str(row.get("name") or "").endswith(":" + ids[kind])
               for row in found.get("documents") or [])
label = warehouses.label(frappe.get_doc("ERP Warehouse", place))
server = {{"count_title": counted("shelf " + tag), "count_name": counted(ids["count"]), "count_ledger": counted("cnt" + tag),
          "cc_purchase_tax": told("purchase", data["tax"]), "cc_sales_tax": told("sales", data["tax"]), "cc_sales_summary": told("sales", "sold pipe " + tag)}}
with companies.acting(company):
    server["count_warehouse"] = ids["count"] in [row["code"] for row in guide.count_options(
        {{"company": company, "answers": {{"action": "count"}}}}, txt=label, page_length=50)["options"]]
# 员工岗位（销售、收银：看得了自己那几页、管不了客户主档）按客户税号搜，同一份条件不因为连到客户表被拒
from pearnly_erp_portal.sales import records
from pearnly_erp_portal.cashier import sales as till
for job, ask in (("sales", lambda: [row["name"] for row in records.rows({{"q": data["tax"]}}, limit=20)]),
                 ("cashier", lambda: [row["name"] for row in till.list_sales(q=data["tax"], limit=20)])):
    frappe.set_user(job + "@erp.regression")
    try:
        with companies.acting(company):
            found = ask()
        server["staff_" + job] = isinstance(found, list)
    except Exception as error:
        server["staff_" + job] = type(error).__name__ + ": " + str(error)[:120]
frappe.set_user("admin@erp.regression")
print(json.dumps({{"ids": ids, "server": server}}, default=str))
""")
    return {**data, **out}


def _terms(params) -> dict:
    tag, tax, ids = params["tag"], params["tax"], params["ids"]
    dashed = "-".join((tax[0], tax[1:5], tax[5:10], tax[10:12], tax[12:]))
    party = {"tax": tax, "tax_part": tax[2:10], "tax_dashed": dashed}
    return {
        "purchase": {"system": "psys" + tag, "number": "PNO" + tag, "ledger": "PRR" + tag, "party": f"flowdoc{tag} supply", "reversed": f"supply flowdoc{tag}", "across": f"PNO{tag} supply", **party,
                     "summary": "pipe " + tag, "percent": "100% pipe", "record": ids["purchase"]},
        "sales": {"system": "ssys" + tag, "ledger": "SIV" + tag, "party": f"flowdoc{tag} buyer", "reversed": f"buyer flowdoc{tag}", **party, "summary": "sold pipe " + tag,
                  "note": "gate " + tag, "record": ids["sales"]},
        "receipt": {"number": "RCP" + tag, "party": f"flowdoc{tag} buyer", "reversed": f"buyer flowdoc{tag}", "code": "FD" + tag, **party, "phone": f"081-{tag[:3]}",
                    "note": "till " + tag, "record": ids["receipt"]},
        "collection": {"record": ids["collection"], "ledger": "CRE" + tag, "code": "FD" + tag, "party": f"flowdoc{tag} buyer", "reversed": f"buyer flowdoc{tag}",
                       "invoice": "CIV" + tag, **party},
        "serial": {"main": "chassis" + tag, "second": "ENGINE" + tag, "tail": "TL" + tag[:6], "color": "flowblue" + tag, "record": ids["serial"]},
        "mobile": {"system": "PSYS" + tag, "number": "PNO" + tag, "party": f"flowdoc{tag} supply", "reversed": f"supply flowdoc{tag}", **party, "ledger": "PRR" + tag},
        "pending": {"system": "PSYS" + tag, "party": f"flowdoc{tag} steel", "reversed": f"steel flowdoc{tag}", **party, "record": ids["purchase"]},
    }


def _misses(params) -> dict:
    tag = params["tag"]
    return {"purchase": {"missing": f"supply nowhere{tag}", "wildcard": f"psys%{tag[3:]}"},
            "sales": {"missing": f"buyer nowhere{tag}", "wildcard": f"ssys_{tag[1:]}"}, "receipt": {"other": "RCP0" + tag},
            "collection": {"other": "9" + params["tax"][1:]}, "serial": {"other": "TX" + tag}, "mobile": {"missing": f"supply nowhere{tag}"},
            "pending": {"other": "9" + params["tax"][1:]}}


def steps(params, camera_code=None):
    cases = {kind: {**terms, **_misses(params)[kind]} for kind, terms in _terms(params).items()}
    head = JS + f"\nconst cases={json.dumps(cases)}, ids={json.dumps(params['ids'])}, company={json.dumps(params['company'])};" + """
const api=(method,args)=>frappe.call({method:'pearnly_erp_portal.'+method,args,type:'GET'}).then(r=>r.message);
const names=found=>JSON.stringify(found||[]);
"""
    typed = """
const search=async(kind,mark)=>{const out={};
  const input=await until(()=>all('[data-fieldname="q"] input')[0],20000); if(!input) return {error:'no search box'};
  await idle();
  for(const [key,term] of Object.entries(cases[kind])){ setInput(input,term); $(input).trigger('change'); await sleep(700); await idle();
    const rows=all('.result .list-row-container').map(e=>e.innerText||'');
    out[key]=rows.some(t=>t.includes(mark)); out[key+'_other']=rows.some(t=>t.includes('XSYS'+TAG)); }
  setInput(input,''); $(input).trigger('change'); await idle(); return out;};
""".replace("TAG", json.dumps(params["tag"]))
    tag = params["tag"]
    return [
        {"name": "采购记录", "shot": True, "file": "1-purchase", "js": head + typed + f"return await search('purchase','PSYS{tag}');"},
        {"name": "销售记录", "shot": True, "file": "2-sales", "js": head + typed + f"""
frappe.set_route('pearnly-sales'); await until(()=>frappe.get_route()[0]==='pearnly-sales'&&all('[data-fieldname="q"] input').length===1,20000); await idle();
return await search('sales','SSYS{tag}');"""},
        {"name": "其余接口", "js": head + """
const out={};
const run=async(kind,ask)=>{out[kind]={}; for(const [key,term] of Object.entries(cases[kind])) out[kind][key]=names(await ask(term)).includes(ids[kind==='mobile'||kind==='pending'?'purchase':kind]);};
await run('receipt',q=>api('cashier.api.api_list_sales',{q,limit:20}));
await run('collection',q=>api('collection.api.api_collections',{params:JSON.stringify({q}),start:0,limit:20}));
await run('serial',q=>api('inventory.serials.api_list_units',{q,limit:20,company}));
out.unit={}; for(const [key,term] of Object.entries(cases.serial)) out.unit[key]=names((await frappe.call({method:'frappe.desk.search.search_link',
  args:{doctype:'ERP Serial No',txt:term,page_length:20,query:'pearnly_erp_portal.inventory.serials.search_units',filters:{company}}})).message).includes(ids.serial);
await run('mobile',q=>api('purchase.api_list_purchases',{q,limit:20}));
await run('pending',search=>api('masters.cc_companies.pending',{company,search,limit:20}));
out.foreign=ids.foreign?names(await api('purchase.api_list_purchases',{q:cases.mobile.tax,limit:20})).includes(ids.foreign):false;
return out;"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    seen = {**(by.get("其余接口") or {}), "purchase": by.get("采购记录") or {}, "sales": by.get("销售记录") or {}}
    seen["unit"] = seen.get("unit") or {}
    checks = [{"case": f"服务端：{key}", "seen": value, "ok": value is True} for key, value in params["server"].items()]
    terms, misses = _terms(params), _misses(params)
    for kind in (*terms, "unit"):
        source = "serial" if kind == "unit" else kind
        got = seen.get(kind) or {}
        checks.append({"case": f"{kind}：每个字段都搜得到", "seen": {key: got.get(key) for key in terms[source] if got.get(key) is not True} or got.get("error"),
                       "ok": all(got.get(key) is True for key in terms[source])})
        checks.append({"case": f"{kind}：不该搜到的搜不到", "seen": {key: got.get(key) for key in misses[source]},
                       "ok": all(got.get(key) is False for key in misses[source])})
    others = [key for kind in ("purchase", "sales") for key, value in seen[kind].items() if key.endswith("_other") and value]
    checks.append({"case": "别家公司的单搜不到", "seen": [others, seen.get("foreign")], "ok": not others and seen.get("foreign") is False})
    return checks


def verify(lab, manifest, params, camera_code=None):
    return []
