"""流程用例：ERP 版 CC「添加公司」引导新建（不接账本，直写）真页面：清单最前面那项「新建公司」→ 公司名称（其余不答）→ 复核 → 确定 →
结果卡「成功 · 名称」；公司列表（公司页 / 左上角切换同一个 `company_options`）里有这一家，带一个仓、一台收银台（新建表单的默认）。
只转调公司页「新建公司」同一个 `create_company`。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib

TITLE = "ERP 版 CC 添加公司 · 新建公司（不接账本）：新建 → 复核 → 确定 → 结果卡成功带名称；公司列表里有这一家"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, tag_prefix="ecn")
    return {**params, "name": f"Flow Co {params['tag']}"}


def steps(params, camera_code=None):
    return [*lib.steps_head(params, "company_add"), lib.answer({"companies": "new", "company_name": params["name"]}),
            lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, done = by.get("点菜单") or {}, by.get("确定") or {}
    return [
        {"case": "业务菜单有「添加公司」，点了出引导卡、先问公司（第一项是新建公司）", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "company_add" and opened.get("keys") == ["companies"]},
        {"case": "确定 → 结果卡「成功」、名字是新公司名称", "seen": done,
         "ok": done.get("status") == "done" and done.get("result") == "entered" and "成功" in (done.get("text") or "")
         and params["name"] in (done.get("text") or "")},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "company_add")
    seen = lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
frappe.set_user({lib.USER!r})
listed = [row for row in companies.company_options() if (row.get("company_name") or row.get("label") or "") == {params['name']!r}]
name = frappe.db.get_value("ERP Company", {{"company_name": {params['name']!r}}}, "name")
print(json.dumps({{"listed": len(listed), "warehouses": frappe.db.count("ERP Warehouse", {{"company": name}}) if name else 0,
                   "terminals": frappe.db.count("ERP POS Terminal", {{"company": name}}) if name else 0,
                   "express": frappe.db.get_value("ERP Company", name, "express_enabled") if name else None}}, default=str))
""")
    return [lib.done_case(runs),
            {"case": "公司列表里有这一家（只一家），一个仓、一台收银台，不接账本", "seen": seen,
             "ok": seen.get("listed") == 1 and seen.get("warehouses") == 1 and seen.get("terminals") == 1 and not seen.get("express")}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params, extra=f"""
for name in frappe.get_all("ERP Company", filters={{"company_name": {params.get('name') or '-'!r}}}, pluck="name", limit_page_length=5):
    for doctype in ("ERP POS Terminal", "ERP Warehouse"):
        for row in frappe.get_all(doctype, filters={{"company": name}}, pluck="name", limit_page_length=20):
            frappe.delete_doc(doctype, row, force=True, ignore_permissions=True)
    frappe.delete_doc("ERP Company", name, force=True, ignore_permissions=True)
""")
