"""流程用例：ERP 版 CC「收银」引导（直写、只读）真页面：选「班次记录」→ 日期（今天到今天）→ 确定 → 结果卡「成功」带交班记录工作簿；
对话里真有这份文件，里面的班次编号与交班记录页同一个查询（`shifts.list_shifts`，同日期）一致。备数：`erp_lib.ensure_documents`
（这家公司至少一个已交班的班次，按正式函数建）。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib
import erp_lib

TITLE = "ERP 版 CC 收银引导（只读）：班次记录 → 确定 → 结果卡带工作簿；文件里的班次与交班记录页同日期的查询一致"


def prepare(lab, manifest):
    erp_lib.ensure_documents(lab, manifest)
    params = lib.prepare(lab, manifest, extra="extra = {'today': frappe.utils.today()}\n", tag_prefix="ecs")
    return params


def steps(params, camera_code=None):
    return [*lib.steps_head(params, "cashier"),
            lib.answer({"action": "shifts", "date_from": params["today"], "date_to": params["today"]}),
            lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, done = by.get("点菜单") or {}, by.get("确定") or {}
    return [
        {"case": "业务菜单有「收银」，点了出引导卡、先问看什么", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "cashier" and opened.get("keys") == ["action"]},
        {"case": "确定 → 结果卡「成功」、带工作簿", "seen": done,
         "ok": done.get("status") == "done" and done.get("result") == "entered" and "成功" in (done.get("text") or "")
         and any(str(name).endswith(".xlsx") for name in done.get("files") or ())},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "cashier")
    seen = lab.python(manifest["site"], f"""
import io
from openpyxl import load_workbook
from pearnly_core.assistant import files
from pearnly_erp_portal.cashier import shifts
from pearnly_erp_portal.masters import company as companies
frappe.set_user({lib.USER!r})
frappe.local.pearnly_assistant = {{"session_id": {params['session']!r}}}
kept = [row for row in files.attachments() if str(row.get("filename") or "").endswith(".xlsx")]
names = []
if kept:
    _name, content = files.attachment(kept[-1]["file_id"])
    sheet = load_workbook(io.BytesIO(content)).active
    names = [row[0] for row in sheet.iter_rows(min_row=2, values_only=True) if row and row[0]]
with companies.acting({params['company']!r}):
    page = [row["name"] for row in shifts.list_shifts(date_from={params['today']!r}, date_to={params['today']!r}, limit=0)]
print(json.dumps({{"files": len(kept), "file": names, "page": page}}, default=str))
""")
    return [lib.done_case(runs),
            {"case": "对话里有这份工作簿，班次编号与交班记录页同日期的查询一致（不空）", "seen": seen,
             "ok": seen.get("files") == 1 and bool(seen.get("page")) and seen.get("file") == seen.get("page")}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
