"""流程用例：ERP 弹窗里的表在手机与电脑上都看全（11-30 手机表格第二步，共用 `p.table`）：
- 库存「查看」收发存弹窗（`p.stockLedger`，6 列）：准备同 erp.stock-card（这件这个仓没有结存先入库 5 件）；
- 盘点单详情点物料名弹出的「单品记录」（7 列）：准备同 erp.stocktake.detail-scroll（开一份盘点、两件新物料各记一笔）。
判据：列与电脑同名同序、表格自己横滑而页面不横滑、行不重叠不截字、点列头排序后也一样；弹窗表不冻结、不挂选列。
"""
from __future__ import annotations

import json

import erp_stock_card as card
import erp_stocktake_detail_scroll as count
from desk_table_scroll import checks, lib

TITLE = "ERP 弹窗里的表（收发存、盘点单品记录）手机上看全：同列同序、表格横滑、不截字"
DIALOG = "document.querySelector('.modal.show .datatable')"


def prepare(lab, manifest):
    stock = card.prepare(lab, manifest)
    # 收发存多几行（看得出横滑与行高）：这件这个仓再入库 4 笔
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import documents
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression")
companies.set_active_company({card.company(manifest)!r})
for n in range(4):
    documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), reason="flow table scroll", submit=True,
                           lines=[{{"product": {stock["product"]!r}, "qty": 2 + n, "unit_cost": 12.5, "warehouse": {stock["warehouse"]!r}}}])
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
    return {"card": stock, "count": count.prepare(lab, manifest), "cases": []}


def _close():
    return "document.querySelector('.modal.show .btn-modal-close, .modal.show [data-dismiss=modal]')?.click(); await sleep(500);"


def steps(params, camera_code=None):
    D = lib(DIALOG)
    product, warehouse = json.dumps(params["card"]["product"]), json.dumps(params["card"]["warehouse"])
    number = json.dumps(params["count"]["count"])
    probe = "await wait_table(); const s=state(); await to_end(); const e=state(); await to_start(); await sort(0); const o=state(); await unsort(0);"
    return [
        {"name": "收发存弹窗", "shot": True, "file": "1-ledger", "js": D +
         "frappe.set_route('pearnly-inventory'); for(let k=0;k<80&&frappe.get_route()[0]!=='pearnly-inventory';k++) await sleep(250); await sleep(800);"
         f"void frappe.pearnly.stockLedger({{product: {product}, warehouse: {warehouse}}});" + probe + "return {opened:s, scrolled:e, ordered:o};"},
        {"name": "单品记录弹窗", "shot": True, "file": "2-entries", "js": D + _close() +
         f"frappe.set_route('pearnly-stock-count', {number}); for(let k=0;k<80&&frappe.get_route()[1]!=={number};k++) await sleep(250);"
         "for(let k=0;k<80&&!frappe.container?.page?.querySelector('[data-count-row]');k++) await sleep(250); await sleep(600);"
         "[...(frappe.container?.page?.querySelectorAll('[data-count-row]')||[])].find(a=>(a.textContent||'').includes('เลื่อนตาราง'))?.click();" + probe + "return {opened:s, scrolled:e, ordered:o};"},
        {"name": "关闭", "js": D + _close() + "return {};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for step, label, columns in (("收发存弹窗", "收发存弹窗", 6), ("单品记录弹窗", "盘点单品记录弹窗", 7)):
        seen = by.get(step) or {}
        opened, scrolled, ordered = (seen.get(k) or {} for k in ("opened", "scrolled", "ordered"))
        out += checks(label, opened, scrolled, ordered, columns=columns)
        out.append({"case": f"{label}：弹窗表不冻结、不挂选列", "seen": scrolled.get("sticky"),
                    "ok": bool(opened.get("labels")) and (scrolled.get("sticky") or []) == []})
    return out


def verify(lab, manifest, params, camera_code=None):
    return []
