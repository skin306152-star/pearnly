"""流程用例：客户、供应商的搜索框认同一套字段（12-14 搜索框字段统一 S3；字段只在 `masters/search_rules.py` 定义一次）。

prepare 按正式函数建一位客户（简称、税号、分店号、联系人、带横线的电话、邮箱）与一家供应商（税号、分店号、带空格的电话），
再补上账本编码与供应商分店名。管理员在客户页真点搜索框，逐种搜法看列表里有没有这一位；同一页上再调三种入口的接口
（都是页面实际调的那几个）：
- 收银台客户框的同一种控件（原生 Link 指向 ERP Customer，经共用 `link_query_wrap` 走 `link_search`）真打字看下拉；
- 客户 / 供应商选择框（原生 Link 的 ``search_link`` 经 `link_search.search`，全部表单、记录页筛选、收银台客户框同一个）；
- 供应商列表页、CC「列出供应商」、供应商引导卡共用的 ``api_list_suppliers``；
- 采购 / 销售单的客户 / 供应商格（``selection.api_choices``）。
搜法：名称一段、两个词（顺着、倒着、跨两栏打，12-22）、账本编码、税号一段、电话（带不带横线）、简称、分店号、联系人、邮箱、记录号；供应商另有分店名。
反例：多打一个没有的词、别人的电话。LINE 选客户 / 供应商、收款选客户、待处理选账套对方由离线单测与 `erp.search.parties` 共用件清单覆盖。
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import IDLE  # noqa: E402

TITLE = "ERP 客户 / 供应商搜索框：列表页、选择框、单据格认同一套字段"


def _tax_id(head) -> str:
    """12 位 + 校验位（泰国税号的校验规则，`masters.tax_ids` 会核）。"""
    body = str(head)[:12].rjust(12, "0")
    total = sum(int(digit) * (13 - index) for index, digit in enumerate(body))
    return body + str((11 - total % 11) % 10)


def prepare(lab, manifest):
    seed = random.randint(10_000_000, 99_999_999)
    tag = str(seed)[-6:]
    data = {"tag": tag, "customer": f"FlowParty{tag} Rice Trading", "supplier": f"FlowVendor{tag} Steel Supply",
            "customer_tax": _tax_id(f"0105{seed}"), "supplier_tax": _tax_id(f"0994{seed}"),
            "customer_phone": f"081-{tag[:3]}-{tag[3:]}9", "supplier_phone": f"02 {tag[:3]} {tag[3:]}8"}
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import customers
from pearnly_erp_portal.purchasing import suppliers
data = {json.dumps(data)}
frappe.set_user("admin@erp.regression")
customer = customers.create_customer(customer_name=data["customer"], short_name="FPS" + data["tag"], party_type="company",
    tax_id=data["customer_tax"], branch_type="branch", branch_no="0" + data["tag"][:4], contact_person="Khun Flow" + data["tag"],
    contact_phone=data["customer_phone"], contact_email="buyer_" + data["tag"] + "@flow.example")["name"]
supplier = suppliers.create_supplier(supplier_name=data["supplier"], tax_id=data["supplier_tax"], branch_type="branch",
    branch_no="1" + data["tag"][:4], phone=data["supplier_phone"])["name"]
frappe.db.set_value("ERP Customer", customer, "express_code", "FC" + data["tag"])
frappe.db.set_value("ERP Supplier", supplier, {{"express_code": "FS" + data["tag"], "branch_name": "Bangna" + data["tag"]}})
frappe.db.commit()
print(json.dumps({{"customer_id": customer, "supplier_id": supplier}}))
""")
    return {**data, **out}


def customer_terms(params) -> dict:
    tag, phone = params["tag"], params["customer_phone"]
    return {"name_part": "rice trading", "two_words": f"flowparty{tag} trading", "reversed": f"trading flowparty{tag}", "across": f"fc{tag} rice", "ledger_code": "FC" + tag,
            "tax_part": params["customer_tax"][2:10], "phone_as_stored": phone, "phone_digits": phone.replace("-", ""),
            "short_name": "fps" + tag, "branch_no": "0" + tag[:4], "contact": "khun flow" + tag,
            "email": f"buyer_{tag}@flow", "record": params["customer_id"]}


def supplier_terms(params) -> dict:
    tag, phone = params["tag"], params["supplier_phone"]
    return {"name_part": "steel supply", "two_words": f"flowvendor{tag} supply", "reversed": f"supply flowvendor{tag}", "across": f"fs{tag} steel", "ledger_code": "FS" + tag,
            "tax_part": params["supplier_tax"][3:11], "phone_as_stored": phone, "phone_digits": phone.replace(" ", ""),
            "branch_no": "1" + tag[:4], "branch_name": "bangna" + tag, "record": params["supplier_id"]}


def misses(params, kind) -> dict:
    tag = params["tag"]
    name = f"flowparty{tag}" if kind == "customer" else f"flowvendor{tag}"
    return {"missing_word": f"{name} nowhere", "other_phone": "0899999999" + tag[:1]}


def steps(params, camera_code=None):
    cases = {"customer": {**customer_terms(params), **misses(params, "customer")},
             "supplier": {**supplier_terms(params), **misses(params, "supplier")}}
    return [{"name": "逐个搜", "js": IDLE + f"""
const cases={json.dumps(cases, ensure_ascii=False)};
const ids={{customer:{json.dumps(params['customer_id'])}, supplier:{json.dumps(params['supplier_id'])}}};
const name={json.dumps(params['customer'])};
for(let k=0;k<80&&!document.querySelector('[data-fieldname="q"] input');k++) await new Promise(r=>setTimeout(r,250));
await idle();
const input=document.querySelector('[data-fieldname="q"] input'); if(!input) return {{error:'no search box'}};
const call=async(method,args)=>(await frappe.call({{method,args}})).message;
// 收银台客户框的同一种控件（`pearnly-pos-adapter.js` 的 make_customer_selector：原生 Link 指向 ERP Customer，不自带 query）
const holder=document.createElement('div'); (document.querySelector('.layout-main-section')||document.body).appendChild(holder);
const box=frappe.ui.form.make_control({{df:{{fieldtype:'Link',options:'ERP Customer',fieldname:'flow_pos_customer'}},parent:holder,render_input:true}});
const box_input=box.$input[0];
const box_has=async term=>{{box_input.focus(); box_input.value=term; box_input.dispatchEvent(new Event('input',{{bubbles:true}}));
  await new Promise(r=>setTimeout(r,1200)); await idle(); await new Promise(r=>setTimeout(r,300));
  const shown=[...holder.querySelectorAll('ul [role="option"] p[title]')].map(e=>e.getAttribute('title'));
  box_input.value=''; box_input.blur(); return shown.includes(name);}};
const out={{customer:{{}}, supplier:{{}}}};
for(const [key,term] of Object.entries(cases.customer)){{
  input.value=term; input.dispatchEvent(new Event('input',{{bubbles:true}})); $(input).trigger('change');
  await new Promise(r=>setTimeout(r,700)); await idle();
  const page=[...document.querySelectorAll('.result .list-row-container')].some(e=>e.offsetParent&&(e.innerText||'').includes(name));
  const link=(await call('frappe.desk.search.search_link',{{doctype:'ERP Customer',txt:term,page_length:20,
    query:'pearnly_erp_portal.masters.link_search.search',filters:{{is_active:1,company:frappe.boot.pearnly_company||''}}}})||[]).some(x=>x.value===ids.customer);
  const cell=(await call('pearnly_erp_portal.masters.selection.api_choices',{{kind:'customer',context:'sales',txt:term}})||[]).some(x=>x.name===ids.customer);
  const pos=await box_has(term);
  out.customer[key]={{page,link,cell,pos}};
}}
holder.remove();
input.value=''; $(input).trigger('change'); await idle();
for(const [key,term] of Object.entries(cases.supplier)){{
  const list=(await call('pearnly_erp_portal.purchase.api_list_suppliers',{{q:term,include_inactive:1,limit:20}})||[]).some(x=>x.name===ids.supplier);
  const link=(await call('frappe.desk.search.search_link',{{doctype:'ERP Supplier',txt:term,page_length:20,
    query:'pearnly_erp_portal.masters.link_search.search',filters:{{is_active:1,company:frappe.boot.pearnly_company||''}}}})||[]).some(x=>x.value===ids.supplier);
  const cell=(await call('pearnly_erp_portal.masters.selection.api_choices',{{kind:'supplier',context:'purchase',txt:term}})||[]).some(x=>x.name===ids.supplier);
  out.supplier[key]={{list,link,cell}};
}}
return out;"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "逐个搜"), None) or {}
    checks = []
    for kind, terms in (("customer", customer_terms(params)), ("supplier", supplier_terms(params))):
        got = seen.get(kind) or {}
        for key in terms:
            checks.append({"case": f"{kind} found by {key}", "seen": got.get(key),
                           "ok": bool(got.get(key)) and all(got[key].values())})
        for key in misses(params, kind):
            checks.append({"case": f"{kind} not found by {key}", "seen": got.get(key),
                           "ok": bool(got.get(key)) and not any(got[key].values())})
    return checks


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
print(json.dumps({{"customer": frappe.db.get_value("ERP Customer", {params['customer_id']!r}, "customer_name"),
                  "supplier": frappe.db.get_value("ERP Supplier", {params['supplier_id']!r}, "supplier_name")}}))
""")
    return [{"case": "searching changes nothing", "saved": got,
             "ok": got == {"customer": params["customer"], "supplier": params["supplier"]}}]
