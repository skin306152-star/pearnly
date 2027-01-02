"""流程用例：ERP 版 CC「库存」引导（直写，评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 1 期）真页面：点业务菜单「库存」→
先在这个仓入库一笔；显示方式照「已定」（按仓库）、仓库选这家公司的第一个仓（第一项是「全部」）、物料跳过 → 确定 → 结果卡「成功」带一份 stock.xlsx；
这份文件真放进了这段对话，行与库存页同一筛选（`stock.stock_overview`，本对话公司、这个仓）一样。卡本身只读；cleanup 作废造数那张。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib
from erp_lib import codes

TITLE = "ERP 版 CC 库存引导（直写）：选一个仓 → 确定 → 结果卡成功带 stock.xlsx；对话里真有这份文件，行数同库存页"


def prepare(lab, manifest):
    # 先在网页库存单同一个接口入库一笔（仓 01 进 3 件），这个仓一定有行；cleanup 作废它
    product = next(iter(codes(manifest).values()))["product"]
    return lib.prepare(lab, manifest, tag_prefix="ein", extra=f"""
from pearnly_erp_portal.inventory import api, stock, warehouses
from pearnly_erp_portal.masters import company as companies
with companies.acting(company):
    wh = warehouses.names_of()[0]
    made = api.api_create_stock_entry(direction="in", posting_date=frappe.utils.today(), warehouse=wh, purpose="other",
                                      reason="flow inventory seed", submit=1,
                                      lines=[{{"product": {product!r}, "qty": 3, "warehouse": wh, "unit_cost": "7"}}])
    frappe.db.commit()
    rows = stock.stock_overview(warehouse=wh, limit=0)
extra = {{"warehouse": wh, "seed": made["name"], "expected": len(rows),
         "names": sorted(str(row.get("product_name") or "") for row in rows)}}
""")


def steps(params, camera_code=None):
    return [*lib.steps_head(params, "inventory"), lib.answer({"warehouse": params["warehouse"]}), lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, answered, done = by.get("点菜单") or {}, by.get("作答") or {}, by.get("确定") or {}
    picked = [page for page in answered.get("pages") or [] if page.get("key") == "warehouse"]
    return [
        {"case": "业务菜单有「库存」，点了出引导卡、先问仓库（显示方式已定）", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "inventory" and (opened.get("keys") or [""])[0] == "warehouse"},
        {"case": "仓库按码选中这家公司的仓", "seen": picked, "ok": bool(picked) and picked[0].get("did") == "pick:" + params["warehouse"]},
        {"case": "确定 → 结果卡「成功」、一份 stock.xlsx", "seen": done,
         "ok": done.get("status") == "done" and done.get("result") == "entered" and "成功" in (done.get("text") or "")
         and done.get("files") == ["stock.xlsx"]},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "inventory")
    found = lab.python(manifest["site"], f"""
import io
from openpyxl import load_workbook
from pearnly_core.assistant import files
frappe.set_user({lib.USER!r})
frappe.local.pearnly_assistant = {{"session_id": {params['session']!r}}}
names = None
for entry, read, origin in files._kept():
    if entry.endswith("--stock.xlsx"):
        sheet = load_workbook(io.BytesIO(read())).active
        names = sorted(str(row[2] or "") for row in sheet.iter_rows(min_row=2, values_only=True))  # 前两列是物料图片、库存卡
print(json.dumps({{"names": names}}))
""")
    return [lib.done_case(runs),
            {"case": "闭环：对话里服务端真放了 stock.xlsx，行与库存页这个仓的列表一样（同一批物料、同样行数，含刚入库那一件）",
             "seen": {**found, "expected": params["names"]},
             "ok": params["expected"] > 0 and found.get("names") == params["names"]}]


def cleanup(lab, manifest, params):
    """删对话；作废造数的那张入库单（冲回库存）。"""
    lib.cleanup(lab, manifest, params, extra=f"""
from pearnly_erp_portal.inventory import documents
frappe.set_user("Administrator")
if {params.get('seed')!r} and frappe.db.get_value("ERP Stock Entry", {params.get('seed')!r}, "status") == "submitted":
    documents.void_entry({params.get('seed')!r})
frappe.set_user({lib.USER!r})   # 删对话要以对话本人身份（`sessions.owned`）
""")
