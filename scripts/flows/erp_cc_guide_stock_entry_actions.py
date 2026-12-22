"""流程用例：ERP 版 CC「库存单」引导（对已有库存单的操作，评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 2 期）真页面。

造数（网页库存单页同一组服务函数，本对话公司）：一张已提交的出库单（仓 01 出 1 件）、两张物料调整草稿（同「按盘点结果调整物料」生成的那种）。
页面上全靠点（业务菜单「库存单」→ 一页一题 → 复核 → 确定 / 允许 → 结果卡），依次：
1. 打印 → 出库 → 那张出库单：结果卡带一份 PDF，版面是发起人的界面语言（中文，站点默认是泰文，12-22）；
2. 添加附件 → 物料调整 → 草稿 1 → 勾对话里传的图：结果成功；
3. 移除附件 → 物料调整 → 草稿 1 → 勾那份附件 → 允许：结果成功（同网页：移除附件只有草稿）；
4. 提交草稿 → 物料调整 → 草稿 1：结果成功；
5. 删草稿 → 物料调整 → 草稿 2 → 允许：结果成功；
6. 作废 → 出库 → 那张出库单 → 允许：结果「已作废」。
闭环（网页上看到的与在网页办的一样、能接着走）：用网页库存单页同一个列表 / 附件接口读回——出库单已作废、库存冲回、草稿 1 附件加过又移除为 0、
草稿 1 已提交（能在网页接着作废：本流程对它走一次网页作废成功）、草稿 2 不在了；对话里真有那份 PDF。cleanup 作废留下的、删对话。
"""
from __future__ import annotations

import json

import cowork_cc_guide_form_lib as form
import erp_cc_guide_form_lib as lib
from cc_lib import JS
from erp_lib import codes

TITLE = "ERP 版 CC 库存单引导（真页面点）：打印 / 加附件 / 移除附件 / 提交草稿 / 删草稿 / 作废 → 网页库存单页读回一致（闭环）"
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
SLIP = "slip.png"


def prepare(lab, manifest):
    product = next(iter(codes(manifest).values()))["product"]
    return lib.prepare(lab, manifest, tag_prefix="gsa", extra=f"""
from pearnly_erp_portal.inventory import api, documents, stock, warehouses
from pearnly_erp_portal.masters import company as companies
with companies.acting(company):
    wh = warehouses.names_of()[0]
    out = api.api_create_stock_entry(direction="out", posting_date=frappe.utils.today(), warehouse=wh, purpose="other",
                                     reason="flow actions out", submit=1, lines=[{{"product": {product!r}, "qty": 1, "warehouse": wh}}])
    drafts = [documents.create_entry(direction="adjust", posting_date=frappe.utils.today(), warehouse=wh, reason=f"flow actions draft {{n}}",
                                     submit=False, lines=[{{"product": {product!r}, "qty": 1, "warehouse": wh, "unit_cost": "5"}}])["name"]
              for n in (1, 2)]
    frappe.db.commit()
    qty = float(stock.current_balance({product!r}, wh).qty)
extra = {{"wh": wh, "product": {product!r}, "out": out["name"], "out_no": out.get("doc_no") or out["name"], "draft1": drafts[0],
         "draft2": drafts[1], "qty_after_out": qty}}
""")


def _upload(params):
    return {"name": "传附件", "js": JS +
            "const bytes=Uint8Array.from(atob(" + json.dumps(PIXEL) + "),c=>c.charCodeAt(0)); const fd=new FormData(); "
            f"fd.append('session_id',{json.dumps(params['session'])}); fd.append('file',new File([bytes],{json.dumps(SLIP)},{{type:'image/png'}})); "
            "const up=await fetch('/api/method/pearnly_core.assistant.api.upload',{method:'POST',"
            "headers:{'X-Frappe-CSRF-Token':window.csrf_token||''},body:fd}).then(r=>r.json()).catch(()=>({})); "
            "return {file: ((up||{}).message||{}).fileId||''};"}


def _one(label, want, shot):
    """点菜单「库存单」→ 照 want 一页一题答 → 确定 / 允许 → 结果卡；每步的名字带上这一项的标签。"""
    return [{**form.open_business("stock_entries"), "name": f"点菜单 {label}"}, {**form.answer(want), "name": f"作答 {label}"},
            {**form.confirm(shot=shot), "name": f"确定 {label}"}]


def steps(params, camera_code=None):
    out, d1, d2 = params["out"], params["draft1"], params["draft2"]
    return [form.open_conversation(params), _upload(params),
            *_one("打印", {"action": "print", "direction": "out", "item": out}, "1-print"),
            *_one("加附件", {"action": "attach", "direction": "adjust", "item": d1, "file": SLIP}, "2-attach"),
            *_one("移除附件", {"action": "detach", "direction": "adjust", "item": d1}, "3-detach"),
            *_one("提交草稿", {"action": "submit_draft", "direction": "adjust", "item": d1}, "4-submit"),
            *_one("删草稿", {"action": "delete_draft", "direction": "adjust", "item": d2}, "5-delete"),
            *_one("作废", {"action": "void", "direction": "out", "item": out}, "6-void")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = [{"case": "对话里传上一张图（加附件从本对话文件里勾）", "seen": by.get("传附件"), "ok": bool((by.get("传附件") or {}).get("file"))}]
    allow = {"移除附件", "删草稿", "作废"}
    for label in ("打印", "加附件", "移除附件", "提交草稿", "删草稿", "作废"):
        opened, done = by.get(f"点菜单 {label}") or {}, by.get(f"确定 {label}") or {}
        out.append({"case": f"{label}：菜单「库存单」出卡、先问做什么；{'允许卡' if label in allow else '确定'}点下去结果卡办成（成功或录入中）、不出内部编号",
                    "seen": {"opened": opened, "done": done},
                    "ok": opened.get("business") == "stock_entries" and (opened.get("keys") or [""])[0] == "action"
                    # 提交草稿 / 作废会排写 Express：实验栈没接电脑时停在「录入中」（同网页列表），也算办成；不能是失败
                    and done.get("result") in ("entered", "ready", "queued") and "失败" not in (done.get("text") or "")
                    and lib.no_internal_case(done)["ok"]})
    printed = by.get("确定 打印") or {}
    out.append({"case": "打印：结果卡带一份 PDF（单号命名）", "seen": printed,
                "ok": len(printed.get("files") or []) == 1 and str((printed.get("files") or [""])[0]).endswith(".pdf")})
    voided = by.get("确定 作废") or {}
    out.append({"case": "作废：结果卡写「已作废」", "seen": voided, "ok": "已作废" in (voided.get("text") or "")})
    return out


def verify(lab, manifest, params, camera_code=None):
    found = lab.python(manifest["site"], f"""
from pearnly_core.assistant import files
from pearnly_erp_portal.inventory import api, stock
from pearnly_erp_portal.masters import company as companies
frappe.set_user({lib.USER!r})
frappe.local.pearnly_assistant = {{"session_id": {params['session']!r}}}
import io
from pypdf import PdfReader
kept = [read() for entry, read, origin in files._kept() if entry.endswith(".pdf")]
pdfs = [raw for raw in kept if raw[:4] == b"%PDF"]
words = "".join("".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(raw)).pages) for raw in pdfs)
with companies.acting({params['company']!r}):
    outs = {{row["name"]: row["status"] for row in api.api_list_stock_entries(direction="out", limit=50)}}
    adjs = {{row["name"]: row["status"] for row in api.api_list_stock_entries(direction="adjust", limit=50)}}
    attached = len(api.api_stock_entry_files({params['draft1']!r}))
    qty = float(stock.current_balance({params['product']!r}, {params['wh']!r}).qty)
    next_step = None
    if adjs.get({params['draft1']!r}) == "submitted":
        api.api_void_stock_entry(name={params['draft1']!r})
        frappe.db.commit()
        next_step = frappe.db.get_value("ERP Stock Entry", {params['draft1']!r}, "status")
print(json.dumps({{"pdfs": len(pdfs), "zh": "出库单" in words, "en": "GOODS ISSUE" in words, "th": "ใบเบิก" in words,
                  "langs": [frappe.db.get_value("User", {lib.USER!r}, "language"), frappe.db.get_single_value("System Settings", "language")], "out": outs.get({params['out']!r}), "draft1": adjs.get({params['draft1']!r}),
                  "draft2_gone": not frappe.db.exists("ERP Stock Entry", {params['draft2']!r}), "attached": attached,
                  "qty": qty, "draft1_after_web_void": next_step}}))
""")
    return [
        lib.done_case([row for row in lib.run_row(lab, manifest, params, "stock_entries") if row.get("status") == "done"][:1]),
        {"case": "闭环：对话里真有那份打印 PDF", "seen": found, "ok": found.get("pdfs") == 1},
        {"case": "打印的版面跟发起人的界面语言：中文主文字、英文小字、没有泰文（12-22）", "seen": found,
         "ok": found.get("zh") is True and found.get("en") is True and found.get("th") is False},
        {"case": "闭环：网页库存单页列表里出库单已作废、库存冲回 1 件（加上草稿 1 提交的增加 1 件，共 +2）；草稿 1 附件加过又移除后为 0", "seen": found,
         "ok": found.get("out") == "void" and found.get("qty") == params["qty_after_out"] + 2 and found.get("attached") == 0},
        {"case": "闭环：草稿 1 在网页列表里已提交、能在网页接着作废；草稿 2 已删", "seen": found,
         "ok": found.get("draft1") == "submitted" and found.get("draft1_after_web_void") == "void" and found.get("draft2_gone") is True},
    ]


def cleanup(lab, manifest, params):
    """作废留下的已提交单（冲回库存）、删剩下的草稿、删对话。"""
    lib.cleanup(lab, manifest, params, extra=f"""
from pearnly_erp_portal.inventory import documents
frappe.set_user("Administrator")
for name in ({params.get('out')!r}, {params.get('draft1')!r}, {params.get('draft2')!r}):
    status = frappe.db.get_value("ERP Stock Entry", name, "status") if name else None
    try:
        if status == "submitted":
            documents.void_entry(name)
        elif status == "draft":
            documents.delete_draft(name)
    except Exception:
        frappe.db.rollback()
frappe.set_user({lib.USER!r})
""")
