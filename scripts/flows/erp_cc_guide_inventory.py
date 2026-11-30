"""流程用例：ERP 版 CC「库存」引导（直写，评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 1 期）真页面：点业务菜单「库存」→
显示方式照「已定」（按仓库）、仓库选这家公司的第一个仓、物料跳过 → 确定 → 结果卡「成功」带一份 stock.csv；
这份文件真放进了这段对话，行数与库存页同一筛选（`stock.stock_count`，本对话公司、这个仓）一致。只读：不写账本、不动库存。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib

TITLE = "ERP 版 CC 库存引导（直写）：选一个仓 → 确定 → 结果卡成功带 stock.csv；对话里真有这份文件，行数同库存页"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, tag_prefix="ein", extra="""
from pearnly_erp_portal.inventory import stock, warehouses
from pearnly_erp_portal.masters import company as companies
with companies.acting(company):
    wh = warehouses.names_of()[0]
    expected = stock.stock_count(warehouse=wh)
extra = {"warehouse": wh, "expected": expected}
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
        {"case": "确定 → 结果卡「成功」、一份 stock.csv", "seen": done,
         "ok": done.get("status") == "done" and done.get("result") == "entered" and "成功" in (done.get("text") or "")
         and done.get("files") == ["stock.csv"]},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "inventory")
    found = lab.python(manifest["site"], f"""
from pearnly_core.assistant import files
frappe.set_user({lib.USER!r})
frappe.local.pearnly_assistant = {{"session_id": {params['session']!r}}}
rows = None
for entry, read, origin in files._kept():
    if entry.endswith("--stock.csv"):
        rows = len([line for line in read().decode("utf-8-sig").splitlines() if line.strip()]) - 1
print(json.dumps({{"rows": rows}}))
""")
    return [lib.done_case(runs),
            {"case": "对话里服务端真放了 stock.csv，数据行数同库存页这个仓的命中数", "seen": {**found, "expected": params["expected"]},
             "ok": found.get("rows") is not None and found["rows"] == params["expected"]}]


cleanup = lib.cleanup
