"""流程用例：ERP 版 CC 对话里的库存四单引导（出库、调拨、物料调整、入库；`inventory.cc_stock_guides` + `inventory.stock_guide`）。

真页面、全靠点（不调引导接口、不经模型）；新开户那套数据（公司按正式方式接上 Express、7 个仓、几件物料）。不连 Express、不发 LINE、
不调模型。电脑与手机宽度各跑一遍（11-30 起：原来按卡接口作答，改成页面上点，总表「页面整条没验过」那一格的证据）。

直写对话建在这家公司本月（同其它 ERP 表单引导流程）；先往对话里传一张图（入库的附件题从本对话文件里勾）。四种各走一遍：
点业务菜单（手机收进「更多」的先开「更多」）→ 一页一题：仓 / 调入仓 / 用途按码点选；物料各行在搜索框搜物料名、勾上「物料 · 仓库」
那一行、填数量；备注填字；附件按文件名勾；按台、账套这类子题照推荐或第一项 → 复核 →（入库、调整）点复核里「单价」回那一步改成
计划的单价（单价同网页带出、进「已定」，这一下就是「可改」的证据）→ 确定 → 结果卡：
- 入库：仓 01 进 10 件、单价 12，用途「其他」，带附件；
- 出库：仓 01 出 1 件，用途「报损」；
- 调拨：仓 01 → 仓 02，2 件；
- 物料调整：仓 02 增加 1 件（单价 5）、仓 01 减少 1 件。
库里：四张 ERP Stock Entry 都已提交（备注带本次标记），方向、行上的仓、数量、单价、用途与卡上答的一样；同意键 ``cc:guide:<运行>:<版本>``；
入库那张挂着一个附件；入库、调整的行各选一张「库存卡」，提交后更新那件物料的库存卡。cleanup 作废这四张（冲回库存）、撤掉没写的写账任务、删对话。
"""
from __future__ import annotations

import json

import cowork_cc_guide_form_lib as form
import erp_cc_guide_form_lib as lib
from cc_lib import JS
from erp_lib import codes

TITLE = "ERP 版 CC 库存四单引导（真页面点）：菜单出库 / 调拨 / 物料调整 / 入库 → 四种各点到确定（按行选仓、单价可改、用途、附件）→ 读回库存单"
USER = lib.USER
BUSINESSES = {"stock_out": "出库", "stock_transfer": "调拨", "stock_adjust": "物料调整", "stock_in": "入库"}
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
SLIP = "slip.png"


def prepare(lab, manifest):
    product = next(iter(codes(manifest).values()))["product"]
    out = lib.prepare(lab, manifest, tag_prefix="gs", extra=f"""
from pearnly_erp_portal.inventory import warehouses
from pearnly_erp_portal.masters import company as companies
with companies.acting(company):
    stores = warehouses.names_of()[:2]
extra = {{"wh1": stores[0], "wh2": stores[1], "product": {product!r},
         "product_name": frappe.db.get_value("ERP Product", {product!r}, "product_name")}}
""")
    return {**out, "cases": []}


def _code(warehouse, product) -> str:
    return f"n:{warehouse}|{product}"


def plans(params) -> dict:
    """每种引导要答的值（键 = 题目 key；卡上此刻有哪题就答哪题）。金额多选的行带搜索字（物料名）。"""
    wh1, wh2, product, tag = params["wh1"], params["wh2"], params["product"], params["tag"]
    find = params["product_name"]
    row = lambda warehouse, amount: {"code": _code(warehouse, product), "amount": amount, "find": find}  # noqa: E731
    return {
        "stock_in": {"warehouse": wh1, "purpose": "other", "rows": [row(wh1, "10")], "prices": [row(wh1, "12")],
                     "photos": {"p1": "#c0392b"},
                     "note": f"flow {tag} in", "file": [SLIP]},
        "stock_out": {"warehouse": wh1, "purpose": "damage", "rows": [row(wh1, "1")], "note": f"flow {tag} out"},
        "stock_transfer": {"warehouse": wh1, "to_warehouse": wh2, "rows": [row(wh1, "2")], "note": f"flow {tag} transfer"},
        "stock_adjust": {"warehouse": wh2, "plus": [row(wh2, "1")], "minus": [row(wh1, "1")], "prices": [row(wh2, "5")],
                         "plus_photos": {"p1": "#2980b9"}, "minus_photos": {"p1": "#27ae60"},
                         "note": f"flow {tag} adjust"},
    }


# 一页一题点到卡离开问题页。单选按码点；金额多选：搜物料名 → 勾码那一行（复选框 id 以「-码」结尾）→ 填数量（不在这一页就点「显示更多」）；
# 文字填值；交文件按文件名勾；没给的：可跳过的跳过，子题 / 单选照推荐或第一项
# 库存卡那一题：逐行点「添加文件」，选一张当场画的图（1600×1200，每行一个颜色），等这一行出文件名
PHOTOS = (
    "const paint=color=>new Promise(done=>{const c=document.createElement('canvas'); c.width=1600; c.height=1200; const x=c.getContext('2d'); x.fillStyle=color; x.fillRect(0,0,1600,1200); c.toBlob(done,'image/png');});"
    "const addPhotos=async(qn,w)=>{const did=[]; for(const [key,color] of Object.entries(w)){"
    " const sub=()=>card()?.querySelector(`[data-slot=\"cc-guide-subquestion\"][data-key=\"${key}\"]`); const box=sub()?.querySelector('input[type=file]'); if(!box){ did.push('missing:'+key); continue; }"
    " const dt=new DataTransfer(); dt.items.add(new File([await paint(color)],'item.png',{type:'image/png'})); box.files=dt.files; box.dispatchEvent(new Event('change',{bubbles:true}));"
    " const ok=await until(()=>sub()?.querySelector('[data-slot=\"cc-guide-photo\"][data-file]'),120); did.push(ok?key+':'+sub().innerText.includes('item.png'):'missing:'+key); await sleep(300);} return did.join(',');};"
)
PAGES = form.HELP + PHOTOS + (
    "const fillRows=async(qn,rows)=>{const did=[]; for(const r of rows){"
    " const box=qn.querySelector('[data-slot=\"cc-guide-search\"]'); if(box&&r.find){ setVal(box,r.find); await sleep(900); }"
    " const find=()=>[...qn.querySelectorAll('[role=\"checkbox\"]')].find(b=>b.id.endsWith('-'+r.code));"
    " let hit=find(); for(let m=0;!hit&&m<6;m++){ const more=qn.querySelector('[data-slot=\"cc-guide-more\"]'); if(!more) break; more.click(); await sleep(500); hit=find(); }"
    " if(!hit){ did.push('missing:'+r.code); continue; }"
    " if(hit.getAttribute('aria-checked')!=='true'){ hit.click(); await sleep(300); }"
    " const item=hit.closest('[data-slot=\"item\"]')||hit.parentElement.parentElement; const inp=item?.querySelector('input.cc-guide-amount');"
    " if(inp){ setVal(inp,r.amount); await sleep(200); } did.push(r.code+'='+r.amount);} return did;};"
    "const pages=async(WANT)=>{const out=[]; for(let k=0;k<14;k++){ const c=card(); const qn=c?.querySelector('[data-slot=\"cc-guide-question\"]');"
    " if(!qn) break; const key=qn.dataset.key, input=qn.dataset.input; let did='';"
    " const opts=()=>[...qn.querySelectorAll('[data-slot=\"cc-guide-option\"]')];"
    " if(key in WANT){ const w=WANT[key];"
    "  if(input==='amounts') did=(await fillRows(qn,w)).join(',');"
    "  else if(/photos$/.test(key)) did=await addPhotos(qn,w);"
    "  else if(input==='file'){ await until(()=>opts().length,40); for(const n of w){ const o=opts().find(x=>x.dataset.fileName===n); if(o&&!o.hasAttribute('data-checked')) o.click(); await sleep(200);} did='file'; }"
    "  else if(input==='choice'){ let hit=opts().find(o=>o.dataset.code===w); for(let m=0;!hit&&m<5;m++){ const more=qn.querySelector('[data-slot=\"cc-guide-more\"]'); if(!more) break; more.click(); await sleep(400); hit=opts().find(o=>o.dataset.code===w);} hit?.click(); did='pick:'+(hit?.dataset.code||''); }"
    "  else { const inp=qn.querySelector('[data-slot=\"cc-guide-value\"]')||qn.querySelector('textarea,input'); if(inp) setVal(inp,String(w)); did='value'; } }"
    " else { const skip=c.querySelector('[data-slot=\"cc-askq-skip\"]');"
    "  if(skip&&!skip.disabled&&input!=='questions'&&!opts().some(o=>o.hasAttribute('data-checked'))){ const before=c.innerText; skip.click(); out.push({key,input,did:'skip'});"
    "   await turned(card,before); await sleep(500); continue; }"
    "  const groups=[...qn.querySelectorAll('[role=\"radiogroup\"],[role=\"group\"]')]; for(const g of (groups.length?groups:[qn])){"
    "   const os=[...g.querySelectorAll('[data-slot=\"cc-guide-option\"]')]; if(os.length&&!os.some(o=>o.hasAttribute('data-checked'))){"
    "    const hit=os.find(o=>o.querySelector('[data-slot=\"badge\"]'))||os[0]; hit.click(); await sleep(200); did+='first:'+(hit.dataset.code||'')+' '; } } }"
    " await sleep(300); const next=c.querySelector('[data-slot=\"cc-askq-next\"]'); out.push({key,input,did,enabled:!!next&&!next.disabled});"
    " if(!next||next.disabled) break; const before=c.innerText; next.click(); await turned(card,before); await sleep(700);}"
    " return out;};"
)


def _walk(params, business):
    plan = plans(params)[business]
    want = json.dumps(plan, ensure_ascii=False)
    later = json.dumps({key: plan[key] for key in plan if key == "prices" or key.endswith("photos")}, ensure_ascii=False)
    return {"name": BUSINESSES[business], "shot": True, "file": f"1-{business}", "js": JS + PAGES +
            f"const WANT={want}; const LATER={later}; "
            "const first=await pages(WANT); const stage1=card()?.dataset.stage||''; let back=null, again=[];"
            # 单价同网页带出、进「已定」；库存卡可不答，物料答完直接进复核、列着空的一行：都在复核里点那一行回去答
            # （单价改成计划的价，这一下就是「可改」的证据）。回去那张卡上连着出的一起答，答过的不再点
            "for(const key of Object.keys(LATER)){ if([...first,...again].some(p=>p.key===key)) continue;"
            " const b=card()?.querySelector(`[data-slot=\"cc-guide-back\"][data-step=\"${key}\"]`); if(key==='prices') back=!!b;"
            " if(b){ const before=card().innerText; b.click(); await until(()=>card()?.querySelector('[data-slot=\"cc-guide-question\"]')||card().innerText!==before,80); await sleep(700);"
            "  again=[...again,...await pages(LATER)]; } }"
            "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'),160);"
            "const review=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); const reviewed=review?review.innerText:'';"
            "const btn=card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'); const run=card()?.dataset.run||''; const enabled=!!btn&&!btn.disabled; btn?.click();"
            "await until(()=>{const r=result(); return r&&r.dataset.result;},240); await sleep(1500);"
            "return {first, stage1, back, again, reviewed, enabled, run, ...readResult()};"}


def steps(params, camera_code=None):
    upload = ("const bytes=Uint8Array.from(atob(" + json.dumps(PIXEL) + "),c=>c.charCodeAt(0)); const fd=new FormData(); "
              f"fd.append('session_id',{json.dumps(params['session'])}); fd.append('file',new File([bytes],{json.dumps(SLIP)},{{type:'image/png'}})); "
              "const up=await fetch('/api/method/pearnly_core.assistant.api.upload',{method:'POST',"
              "headers:{'X-Frappe-CSRF-Token':window.csrf_token||''},body:fd}).then(r=>r.json()).catch(()=>({})); "
              "return {file: ((up||{}).message||{}).fileId||''};")
    out = [form.open_conversation(params), {"name": "传附件", "js": JS + upload}]
    for business in ("stock_in", "stock_out", "stock_transfer", "stock_adjust"):
        out += [{**form.open_business(business), "name": "点菜单 " + BUSINESSES[business]}, _walk(params, business)]
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = [{"case": "对话里传上一张图（入库附件从本对话文件里勾）", "seen": by.get("传附件"), "ok": bool((by.get("传附件") or {}).get("file"))}]
    for business, label in BUSINESSES.items():
        opened, found = by.get("点菜单 " + label) or {}, by.get(label) or {}
        out.append({"case": f"业务菜单有「{label}」，点了出这张卡", "seen": opened,
                    "ok": bool(opened.get("clicked")) and opened.get("business") == business})
        missing = [page for page in (found.get("first") or []) + (found.get("again") or []) if "missing:" in str(page.get("did"))]
        out.append({"case": f"{label}：页面上一页一题点完进复核（物料行都找到）、确定可点，结果卡出来不是失败、不出内部编号", "seen": found,
                    "ok": not missing and found.get("enabled") and found.get("result") in ("entered", "queued")
                    and lib.no_internal_case(found)["ok"]})
        if business in ("stock_in", "stock_adjust"):
            out.append({"case": f"{label}：复核里点「单价」回那一步改价（单价可改）", "seen": {"back": found.get("back"), "again": found.get("again")},
                        "ok": found.get("back") is True and any(page.get("key") == "prices" for page in found.get("again") or [])})
    return out


def _read(lab, manifest, params) -> dict:
    return lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP Stock Entry", filters={{"reason": ["like", "flow {params['tag']} %"]}},
                      fields=["name", "direction", "status", "warehouse", "to_warehouse", "purpose", "reason", "dedupe_key"],
                      order_by="creation asc", limit_page_length=10)
for row in rows:
    row["lines"] = frappe.get_all("ERP Stock Entry Line", filters={{"parent": row["name"]}}, fields=["product", "qty", "warehouse", "unit_cost", "stock_card as photo"],
                                  order_by="idx asc", limit_page_length=20)
    row["files"] = len(frappe.get_all("File", filters={{"attached_to_doctype": "ERP Stock Entry", "attached_to_name": row["name"],
                                      "attached_to_field": ["is", "not set"]}}, pluck="name", limit_page_length=20))
import io, time
from PIL import Image
from pearnly_core.originals import registered
for row in rows:
    for line in row["lines"]:
        if line["photo"]:
            image = Image.open(io.BytesIO(registered.content(line["photo"])))
            line["shown"] = [list(image.size), [round(c / 8) for c in image.convert("RGB").getpixel((5, 5))]]
            line["hash"] = frappe.db.get_value("File", line["photo"], "content_hash")
# 最后提交、带图的那张（物料调整）里同一件物料取最后一行：等后台任务换好
want = next((line["hash"] for row in rows[::-1] if row["direction"] == "adjust" for line in row["lines"][::-1] if line["photo"]), None)
end, now = time.time() + 20, None
while time.time() < end and (now is None or now != want):
    frappe.db.commit()
    url = frappe.db.get_value("ERP Product", {params['product']!r}, "stock_card")
    now = frappe.db.get_value("File", {{"attached_to_doctype": "ERP Product", "attached_to_name": {params['product']!r}, "file_url": url or "-"}}, "content_hash")
    time.sleep(0.5)
print(json.dumps({{"rows": rows, "stock_card": [now, want]}}, default=str))
""")


def verify(lab, manifest, params, camera_code=None):
    found = _read(lab, manifest, params)
    rows = {row["direction"]: row for row in found.get("rows") or []}
    wh1, wh2, product = params["wh1"], params["wh2"], params["product"]

    def lines(direction):
        return [(line["product"], float(line["qty"]), line["warehouse"]) for line in (rows.get(direction) or {}).get("lines") or []]

    def cost(direction, index=0):
        items = (rows.get(direction) or {}).get("lines") or []
        return float(items[index]["unit_cost"] or 0) if len(items) > index else None

    entry_in, entry_out = rows.get("in") or {}, rows.get("out") or {}
    entry_transfer, entry_adjust = rows.get("transfer") or {}, rows.get("adjust") or {}
    return [
        {"case": "四张都已提交、同意键是页面上这一下（cc:guide:<运行>:<版本>）", "seen": found,
         "ok": len(rows) == 4 and all(row["status"] == "submitted" and str(row["dedupe_key"] or "").startswith("cc:guide:")
                                       for row in rows.values())},
        {"case": "入库：仓 01 进 10 件、单价 12、用途其他、挂一个附件", "seen": entry_in,
         "ok": lines("in") == [(product, 10.0, wh1)] and cost("in") == 12.0 and entry_in.get("purpose") == "other"
         and entry_in.get("files") == 1},
        {"case": "出库：仓 01 出 1 件、用途报损", "seen": entry_out,
         "ok": lines("out") == [(product, 1.0, wh1)] and entry_out.get("purpose") == "damage"},
        {"case": "调拨：仓 01 → 仓 02，2 件", "seen": entry_transfer,
         "ok": (entry_transfer.get("warehouse"), entry_transfer.get("to_warehouse")) == (wh1, wh2)
         and lines("transfer") == [(product, 2.0, wh1)]},
        {"case": "物料调整：按行选仓（仓 02 增加 1 件单价 5、仓 01 减少 1 件）", "seen": entry_adjust,
         "ok": lines("adjust") == [(product, 1.0, wh2), (product, -1.0, wh1)] and cost("adjust") == 5.0},
        {"case": "库存卡：入库一行、调整两行各带自己的图（缩到长边 1024），出库、调拨没答的不带；提交后更新这件物料的库存卡，取调整最后一行",
         "seen": {"rows": found.get("rows"), "stock_card": found.get("stock_card")},
         "ok": [[bool(line.get("photo")) for line in (rows.get(key) or {}).get("lines") or []] for key in ("in", "out", "transfer", "adjust")]
         == [[True], [False], [False], [True, True]]
         and all(line["shown"][0] == [1024, 768] for row in rows.values() for line in row["lines"] if line.get("photo"))
         and len({line["hash"] for row in rows.values() for line in row["lines"] if line.get("photo")}) == 3
         and bool(found["stock_card"][1]) and found["stock_card"][0] == found["stock_card"][1]},
        *_closure(lab, manifest, params, rows),
    ]


def _closure(lab, manifest, params, rows) -> list:
    web = _web_and_void(lab, manifest, params)
    listed = web.get("listed") or {}
    same = all([(item["name"], item["status"]) for item in listed.get(direction) or []]
               == [((rows.get(direction) or {}).get("name"), "submitted")] for direction in ("in", "out", "transfer", "adjust"))
    return [
        {"case": "闭环：网页库存单页同一列表接口里四张各在、已提交、单号同库里（同在网页办的）", "seen": listed, "ok": same},
        {"case": "闭环：出库那张在网页走下一步「作废」成功，库存冲回 1 件", "seen": web,
         "ok": web.get("voided") == "void" and web.get("qty_after") == web.get("qty_before") + 1},
    ]


def _web_and_void(lab, manifest, params) -> dict:
    """闭环（用户 11-30「网页上看到的结果与在网页办的一样、能继续走后续动作」）：用网页库存单页同一组接口，以本人身份、在这家公司下
    看列表里这四张（状态已提交、单号与库里一致），再对出库那张走网页的下一步「作废」，读回已作废、库存冲回。"""
    return lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import api, stock
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
out = {{"listed": {{}}}}
with companies.acting({params['company']!r}):
    for direction in ("in", "out", "transfer", "adjust"):
        rows = api.api_list_stock_entries(direction=direction, limit=50)
        mine = [row for row in rows if str(row.get("reason") or "").startswith("flow {params['tag']} ")]
        out["listed"][direction] = [{{"name": row["name"], "status": row.get("status"), "doc_no": row.get("doc_no")}} for row in mine]
    target = (out["listed"].get("out") or [{{}}])[0].get("name")
    before = stock.current_balance({params['product']!r}, {params['wh1']!r}).qty
    if target:
        api.api_void_stock_entry(name=target)
        frappe.db.commit()
    out["voided"] = frappe.db.get_value("ERP Stock Entry", target, "status") if target else None
    out["qty_before"], out["qty_after"] = float(before), float(stock.current_balance({params['product']!r}, {params['wh1']!r}).qty)
print(json.dumps(out, default=str))
""")


def cleanup(lab, manifest, params):
    """作废本次的四张（冲回库存，后建的先作废），撤掉还没写的写账任务；删对话。"""
    lib.cleanup(lab, manifest, params)
    lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import jobs
from pearnly_erp_portal.inventory import documents
frappe.set_user("Administrator")
names = frappe.get_all("ERP Stock Entry", filters={{"reason": ["like", "flow {params['tag']} %"], "status": "submitted"}},
                       pluck="name", order_by="creation desc", limit_page_length=10)
for name in names:
    for job in frappe.get_all("Pearnly CC Job", filters={{"source_doctype": "ERP Stock Entry", "source_name": name,
                              "status": ["in", ["queued", "manual"]]}}, pluck="name", limit_page_length=20):
        jobs.cancel(job, "flow cleanup")
    try:
        documents.void_entry(name)
    except Exception:
        frappe.db.rollback()
frappe.db.commit()
print(json.dumps({{"voided": names}}))
""")
