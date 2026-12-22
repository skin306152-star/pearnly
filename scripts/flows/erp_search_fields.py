"""流程用例：物料搜索框认同一套字段（12-12 搜索框字段统一 S1；字段只在 `masters/search_rules.py` 定义一次）。

盘点页上真点两处搜索框，同一件物料按每种字段都要搜到：
- 明细搜索框（浏览器在已载入的行上比，`stocktake.js` 的 `detail_found`）；
- 录入框的选择框查询（原生 Link 的 `get_query`：`api_stock_count_product_search` → `count.count_products`，在页面里经
  `frappe.desk.search.search_link` 调，同录入框打字）。
搜法：系统编码 P-…、内部编码、条码、二维码内容、名称、名称的一段、两个词（顺着、倒着、跨两栏打，12-22）、分类名、特性、记录号、售卖单位条码；
反例：单位条码只打一半、多打一个没有的词。其余入口（物料列表、Link 框、引导卡、LINE）的同一套字段由离线单测与 `erp.search.fields`
共用件清单覆盖。
"""
from __future__ import annotations

import json
import uuid

TITLE = "ERP 物料搜索框：盘点明细与录入框认同一套字段"
IDLE = ("const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};"
        "const wait=async ok=>{for(let k=0;k<80&&!ok();k++) await new Promise(r=>setTimeout(r,250));};")


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company", company) == company)
    tag = uuid.uuid4().hex[:6].upper()
    return {**lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import count
from pearnly_erp_portal.masters import company as companies
tag = {tag!r}
category = frappe.get_doc({{"doctype": "ERP Product Category", "category_name": "FlowFloor" + tag}}).insert(ignore_permissions=True).name
product = frappe.get_doc({{"doctype": "ERP Product", "product_name": "FLOW" + tag + " Natural Oak 2.8m", "code": "P-F" + tag,
    "internal_code": "TC-F" + tag, "barcode": "BCF" + tag, "qr_payload": "QRF" + tag, "attribute": "LightBrown" + tag,
    "category": category, "unit": "pcs", "base_unit": "pcs", "is_active": 1,
    "units": [{{"unit_name": "box12", "factor_to_base": 12, "barcode": "BOXF" + tag + "12"}}]}}).insert(ignore_permissions=True)
frappe.set_user("stock@erp.regression")
companies.set_active_company({company!r})
doc = count.create_count(title="flow search " + tag, warehouse={warehouse!r})
count.ensure_item(count=doc["name"], product=product.name)
frappe.db.commit()
print(json.dumps({{"count": doc["name"], "product": product.name, "name": product.product_name, "tag": tag}}))
"""), "company": company}


def _terms(params) -> dict:
    tag = params["tag"]
    return {"code": "P-F" + tag, "internal": "TC-F" + tag, "barcode": "BCF" + tag, "qr": "QRF" + tag,
            "name": "FLOW" + tag + " Natural", "name_part": "natural oak", "two_words": "FLOW" + tag + " oak", "reversed": "oak FLOW" + tag, "across": "BCF" + tag + " natural",
            "category": "FlowFloor" + tag, "attribute": "lightbrown" + tag, "record": params["product"],
            "unit_barcode": "BOXF" + tag + "12"}


def _misses(params) -> dict:
    tag = params["tag"]
    return {"unit_barcode_half": "BOXF" + tag, "missing_word": "oak FLOW" + tag + " nowhere"}


def steps(params, camera_code=None):
    terms = {**_terms(params), **_misses(params)}
    product = json.dumps(params["product"])
    name = json.dumps(params["name"])
    count = json.dumps(params["count"])
    return [
        {"name": "逐个搜", "js": IDLE +
         "await wait(()=>document.querySelector('[data-fieldname=\"search\"] input')); await idle();"
         "const input=document.querySelector('[data-fieldname=\"search\"] input'); if(!input) return {error:'no search box'};"
         f"const terms={json.dumps(terms, ensure_ascii=False)}; const out={{}};"
         "for(const [key,term] of Object.entries(terms)){"
         " input.value=term; input.dispatchEvent(new Event('input',{bubbles:true})); $(input).trigger('change');"
         " await new Promise(r=>setTimeout(r,600)); await idle();"
         f" const detail=(document.querySelector('.layout-main-section')?.innerText||'').includes({name});"
         " const r=await frappe.call({method:'frappe.desk.search.search_link',args:{doctype:'ERP Product',txt:term,"
         f"  query:'pearnly_erp_portal.inventory.api.api_stock_count_product_search',filters:{{count:{count}}},page_length:20}}}});"
         f" const entry=(r.message||[]).some(x=>x.value==={product});"
         " out[key]={detail,entry};}"
         "input.value=''; $(input).trigger('change'); return out;"},
    ]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "逐个搜"), None) or {}
    checks = [{"case": f"found by {key}", "seen": seen.get(key), "ok": seen.get(key) == {"detail": True, "entry": True}}
              for key in _terms(params)]
    checks += [{"case": f"not found by {key}", "seen": seen.get(key), "ok": seen.get(key) == {"detail": False, "entry": False}}
               for key in _misses(params)]
    return checks


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
print(json.dumps({{"entries": frappe.db.count("ERP Stock Count Entry", {{"count": {params['count']!r}}})}}))
""")
    return [{"case": "searching records nothing", "saved": got, "ok": got["entries"] == 0}]
