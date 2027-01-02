"""流程用例：ERP 版 CC「物料」引导（直写，评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 3 期；`products.cc_guide` + `products.guide`）。

真页面、全靠点（不调引导接口、不经模型）；新开户那套数据。电脑与手机宽度各跑一遍。直写对话建在这家公司本月；造数先在物料页同一个
`create_product` 建一件要停用的物料（本次标记）。点业务菜单「物料」（手机收进「更多」的先开「更多」）三次：
1. 新建分类：名称填本次标记 → 复核 → 确定；
2. 新建物料：各格（子题）填名称、条码、单位、售价 → 分类在搜索框搜刚建的分类、按码点 → 复核 → 确定；
3. 编辑物料：搜造数那一件、按码点 → 改哪几格跳过、分类跳过 → 状态点「已停用」→ 允许卡 → 允许。
闭环（同网页办完一样、能接着走后续动作）：分类在物料页分类选择框里（启用的）能选到；新物料在物料页列表（默认只看启用的）里、
名称 / 条码 / 单位 / 售价 / 分类与卡上答的一样、来由「手建」，在入库单物料选择框（`search_link`，`is_active=1`）里选得到；停用的那件
物料页默认列表里没有、勾上已停用才有，入库单物料选择框里选不到。cleanup 删这两件物料、这个分类、对话。
"""
from __future__ import annotations

import json

import cowork_cc_guide_form_lib as form
import erp_cc_guide_form_lib as lib
from erp_cc_guide_stock_entries import PHOTOS
from cc_lib import JS

TITLE = "ERP 版 CC 物料引导（真页面点）：新建分类 → 新建物料（带分类）→ 停用一件；物料页列表与入库单选择框读回一致"
USER = lib.USER

# 一页一题点到卡离开问题页：单选按码点（给 {find, code} 的先在搜索框搜）；子题组按子题 key 填值 / 点单选；文字填值；
# 没给的：可跳过的跳过，单选照推荐或第一项
PAGES = form.HELP + PHOTOS + (
    "const pickIn=async(qn,w)=>{const code=typeof w==='object'?w.code:w; const box=qn.querySelector('[data-slot=\"cc-guide-search\"]');"
    " if(box&&typeof w==='object'&&w.find){ setVal(box,w.find); await sleep(1200); }"
    " const os=()=>[...qn.querySelectorAll('[data-slot=\"cc-guide-option\"]')]; const match=o=>code==='@first'||o.dataset.code===code; let hit=os().find(match);"
    " for(let m=0;!hit&&m<5;m++){ const more=qn.querySelector('[data-slot=\"cc-guide-more\"]'); if(!more) break; more.click(); await sleep(500); hit=os().find(match);}"
    " hit?.click(); return 'pick:'+(hit?.dataset.code||'');};"
    "const fillSubs=async(qn,subs)=>{const did=[]; for(const [k,v] of Object.entries(subs)){"
    " const sub=qn.querySelector('[data-slot=\"cc-guide-subquestion\"][data-key=\"'+k+'\"]'); if(!sub){ did.push('missing:'+k); continue; }"
    " const inp=sub.querySelector('[data-slot=\"cc-guide-value\"]'); if(inp){ setVal(inp,String(v)); did.push(k); await sleep(120); continue; }"
    " const radio=sub.querySelector('button[role=\"radio\"][value=\"'+v+'\"]'); if(radio){ radio.click(); did.push(k); await sleep(120); continue; }"
    " did.push('missing:'+k);} return did;};"
    "const pages=async(WANT)=>{const out=[]; for(let k=0;k<10;k++){ const c=card(); const qn=c?.querySelector('[data-slot=\"cc-guide-question\"]');"
    " if(!qn) break; const key=qn.dataset.key, input=qn.dataset.input; let did='';"
    " const opts=()=>[...qn.querySelectorAll('[data-slot=\"cc-guide-option\"]')];"
    " if(key in WANT){ const w=WANT[key];"
    "  if(input==='questions'){ const {photos,...subs}=w; did=(await fillSubs(qn,subs)).join(','); if(photos) did+=','+await addPhotos(qn,photos); }"
    "  else if(input==='file'){ await until(()=>opts().length,40); for(const n of [].concat(w)){ const o=opts().find(x=>x.dataset.fileName===n); if(o&&!o.hasAttribute('data-checked')) o.click(); await sleep(200);} did='file:'+opts().filter(o=>o.hasAttribute('data-checked')).map(o=>o.dataset.fileName).join(','); }"
    "  else if(input==='choice') did=await pickIn(qn,w);"
    "  else { const inp=qn.querySelector('[data-slot=\"cc-guide-value\"]')||qn.querySelector('textarea,input'); if(inp) setVal(inp,String(w)); did='value'; } }"
    " else { const skip=c.querySelector('[data-slot=\"cc-askq-skip\"]');"
    "  if(skip&&!skip.disabled&&!opts().some(o=>o.hasAttribute('data-checked'))){ const before=c.innerText; skip.click(); out.push({key,input,did:'skip'});"
    "   await turned(card,before); await sleep(500); continue; }"
    "  if(opts().length&&!opts().some(o=>o.hasAttribute('data-checked'))){ const hit=opts().find(o=>o.querySelector('[data-slot=\"badge\"]'))||opts()[0]; hit.click(); did='first:'+(hit.dataset.code||''); } }"
    " await sleep(300); const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); out.push({key,input,did,enabled:!!next&&!next.disabled});"
    " if(!next||next.disabled) break; const before=c.innerText; next.click(); await turned(card,before); await sleep(700);}"
    " return out;};"
)


def prepare(lab, manifest):
    out = lib.prepare(lab, manifest, tag_prefix="epd", extra="""
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
with companies.acting(company):
    made = service.create_product(product_name="flow off " + frappe.generate_hash(length=6), unit="pc")
extra = {"off": made["name"], "off_name": frappe.db.get_value("ERP Product", made["name"], "product_name")}
""")
    tag = out["tag"]
    return {**out, "category": f"flow cat {tag}", "name": f"flow product {tag}", "barcode": "88" + str(int(tag[-6:], 16))[:10],
            "unit": "box", "price": "45.5"}


def _walk(name, want, shot):
    return {"name": name, "shot": True, "file": shot, "js": JS + PAGES +
            f"const WANT={json.dumps(want, ensure_ascii=False)}; "
            "const pages_=await pages(WANT); await until(()=>card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'),160);"
            "const review=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); const reviewed=review&&!review.hidden?review.innerText:'';"
            "const btn=card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'); const label=btn?btn.innerText.trim():''; const enabled=!!btn&&!btn.disabled;"
            "const run=card()?.dataset.run||''; btn?.click();"
            "await until(()=>{const r=result(); return r&&r.dataset.result;},240); await sleep(1200);"
            "return {pages: pages_, reviewed, label, enabled, run, ...readResult()};"}


def steps(params, camera_code=None):
    category_code = "@first"   # 分类单号在确定后才有：按名称（本次标记，唯一）搜、点搜到的那一项（单号由 verify 读回比对）
    return [
        form.open_conversation(params),
        {**form.open_business("products"), "name": "点菜单 分类"},
        _walk("新建分类", {"action": "category_new", "group_name": params["category"]}, "1-category"),
        {**form.open_business("products"), "name": "点菜单 新建"},
        _walk("新建物料", {"action": "new", "fields": {"product_name": params["name"], "code_value": params["barcode"],
                                                     "unit": params["unit"], "unit_price": params["price"],
                                                     "photos": {"image_url": "#806020", "stock_card": "#2040c0"}},
                         "category": {"find": params["category"], "code": category_code}}, "2-new"),
        {**form.open_business("products"), "name": "点菜单 停用"},
        _walk("停用物料", {"action": "edit", "product": {"find": params["off_name"], "code": params["off"]}, "status": "inactive"},
              "3-disable"),
    ]


def _pages(found, key):
    return [page for page in found.get("pages") or () if page.get("key") == key]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for menu in ("点菜单 分类", "点菜单 新建", "点菜单 停用"):
        opened = by.get(menu) or {}
        out.append({"case": f"{menu}：业务菜单有「物料」，点了出卡、先问操作", "seen": opened,
                    "ok": bool(opened.get("clicked")) and opened.get("business") == "products" and opened.get("keys") == ["action"]})
    group, new, off = by.get("新建分类") or {}, by.get("新建物料") or {}, by.get("停用物料") or {}
    out += [
        {"case": "新建分类：填名称 → 复核（名称一行）→ 确定 → 结果卡成功带分类名", "seen": group,
         "ok": params["category"] in (group.get("reviewed") or "") and group.get("result") == "entered"
         and params["category"] in (group.get("text") or "")},
        {"case": "新建物料：各格是一组子题（名称、条码、单位、售价都找到并填上，物料图片、库存卡各传一张、出文件名），分类在搜索框搜到新分类 → 复核列出 → 确定成功带名称", "seen": new,
         "ok": any(page.get("input") == "questions" and "missing" not in str(page.get("did")) and page.get("did")
                   for page in _pages(new, "fields"))
         and "image_url:true" in str(_pages(new, "fields")[0].get("did")) and "stock_card:true" in str(_pages(new, "fields")[0].get("did"))
         and "item.png" in (new.get("reviewed") or "") and params["name"] in (new.get("reviewed") or "") and params["category"] in (new.get("reviewed") or "")
         and new.get("result") == "entered" and params["name"] in (new.get("text") or "")},
        {"case": "停用：搜到造数那件按码点中 → 状态停用 → 允许卡（按钮「允许」）→ 结果卡成功", "seen": off,
         "ok": (_pages(off, "product") or [{}])[0].get("did") == "pick:" + params["off"] and off.get("label") in ("允许", "Allow")
         and off.get("result") == "entered"},
        lib.no_internal_case(new),
    ]
    return out


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "products")
    seen = lab.python(manifest["site"], f"""
from frappe.desk.search import search_link
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
frappe.set_user({USER!r})
params = json.loads({json.dumps(json.dumps(params, default=str))})
def picks(text, doctype="ERP Product"):
    found = search_link(doctype, text, filters={{"is_active": 1}}, page_length=20)
    found = found if found is not None else frappe.response.get("results") or []
    return [row.get("value") if isinstance(row, dict) else row[0] for row in found]
with companies.acting(params["company"]):
    category = frappe.db.get_value("ERP Product Category", {{"category_name": params["category"]}}, ["name", "is_active"], as_dict=True) or {{}}
    listed = service.list_products(search=params["name"], limit=5)
    off_default = [row["name"] for row in service.list_products(search=params["off_name"], limit=5)]
    off_all = [row["name"] for row in service.list_products(search=params["off_name"], include_inactive=True, limit=5)]
    new_picks, off_picks = picks(params["name"]), picks(params["off_name"])
    cat_picks = picks(params["category"], "ERP Product Category")
row = listed[0] if listed else {{}}
import io
from PIL import Image
from pearnly_core.originals import registered
def picture(field):
    url = frappe.db.get_value("ERP Product", row.get("name"), field)
    name = url and frappe.db.get_value("File", {{"file_url": url, "attached_to_doctype": "ERP Product", "attached_to_name": row["name"], "attached_to_field": field}}, "name")
    if not name: return None
    with Image.open(io.BytesIO(registered.content(name))) as image: return [image.format, max(image.size), max(zip(image.convert("RGB").getpixel((5, 5)), "rgb"))[1]]
print(json.dumps({{"category": category, "listed": [{{k: r.get(k) for k in ("name", "product_name", "barcode", "unit", "unit_price",
    "price_set", "category", "origin", "is_active")}} for r in listed], "new_picks": new_picks, "off_default": off_default,
    "off_all": off_all, "off_picks": off_picks, "cat_picks": cat_picks, "pictures": [picture("image_url"), picture("stock_card")]}}, default=str))
""")
    listed = (seen.get("listed") or [{}])
    row = listed[0] if listed else {}
    category = seen.get("category") or {}
    return [{"case": "三次引导运行都办完（done），同意都是页面上那一下", "seen": runs,
             "ok": isinstance(runs, list) and len(runs) == 3 and all(r.get("status") == "done"
                                                                    and str(r.get("consent") or "").startswith("guide:") for r in runs)},
            {"case": "闭环：新分类在物料页分类选择框（启用的）里选得到", "seen": seen.get("cat_picks"),
             "ok": bool(category.get("name")) and int(category.get("is_active") or 0) == 1 and category["name"] in (seen.get("cat_picks") or [])},
            {"case": "闭环：新物料在物料页默认列表里，名称、条码、单位、售价、分类与卡上一样，来由手建、启用", "seen": listed,
             "ok": len(listed) == 1 and row.get("barcode") == params["barcode"] and row.get("unit") == params["unit"]
             and float(row.get("unit_price") or 0) == float(params["price"]) and int(row.get("price_set") or 0) == 1
             and row.get("category") == category.get("name") and row.get("origin") == "manual" and int(row.get("is_active") or 0) == 1},
            {"case": "卡上传的两张图各归各格、挂在这件物料名下，规格同网页（长边 1024 的 JPEG）", "seen": seen.get("pictures"),
             "ok": seen.get("pictures") == [["JPEG", 1024, "r"], ["JPEG", 1024, "b"]]},
            {"case": "闭环：新物料在入库单物料选择框（is_active=1）里选得到", "seen": seen.get("new_picks"),
             "ok": row.get("name") in (seen.get("new_picks") or [])},
            {"case": "闭环：停用的那件物料页默认列表没有、勾已停用才有，入库单物料选择框选不到", "seen": seen,
             "ok": params["off"] not in (seen.get("off_default") or []) and params["off"] in (seen.get("off_all") or [])
             and params["off"] not in (seen.get("off_picks") or [])}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params, extra="""
frappe.set_user("Administrator")
for name in frappe.get_all("ERP Product", filters={"product_name": ["in", [params.get("name") or "-", params.get("off_name") or "-"]]},
                           pluck="name", limit_page_length=5):
    frappe.delete_doc("ERP Product", name, force=True, ignore_permissions=True)
for name in frappe.get_all("ERP Product Category", filters={"category_name": params.get("category") or "-"}, pluck="name",
                           limit_page_length=5):
    frappe.delete_doc("ERP Product Category", name, force=True, ignore_permissions=True)
frappe.set_user(params.get("user") or "admin@erp.regression")   # 删对话要以对话本人身份（`sessions.owned`）
""")
