"""流程用例：ERP 版 CC「供应商」引导（直写）真页面：选「新建供应商」→ 税号不填、分支机构类型「总部」→ 名称、电话 → 复核 → 确定 →
结果卡「成功 · 名称」；供应商主档里真有这一条（名称、电话、总部一致，启用）。只转调供应商页同一个 `create_supplier`。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib

TITLE = "ERP 版 CC 供应商引导（直写）：新建 → 复核 → 确定 → 结果卡成功带名称；供应商主档里真有这一条"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, tag_prefix="esp")
    return {**params, "name": f"flow supplier {params['tag']}", "phone": "02-" + params["tag"][-4:]}


def steps(params, camera_code=None):
    return [*lib.steps_head(params, "supplier"),
            lib.answer({"action": "new", "branch_type": "head", "name": params["name"], "phone": params["phone"]}),
            lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, answered, done = by.get("点菜单") or {}, by.get("作答") or {}, by.get("确定") or {}
    keys = [page.get("key") for page in answered.get("pages") or ()]
    return [
        {"case": "业务菜单有「供应商」，点了出引导卡、先问操作", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "supplier" and opened.get("keys") == ["action"]},
        {"case": "先税号、分支机构类型，再名称与其余各格（同供应商页弹窗的字段），答完到复核卡", "seen": answered,
         "ok": keys[:3] == ["action", "tax_id", "branch_type"] and "name" in keys and answered.get("status") == "reviewing"},
        {"case": "确定 → 结果卡「成功」、名字是供应商名称", "seen": done,
         "ok": done.get("status") == "done" and done.get("result") == "entered" and "成功" in (done.get("text") or "")
         and params["name"] in (done.get("text") or "")},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "supplier")
    rows = lab.python(manifest["site"], f"""
print(json.dumps(frappe.get_all("ERP Supplier", filters={{"supplier_name": {params['name']!r}}},
                                fields=["supplier_name", "phone", "branch_type", "is_active", "tax_id"]), default=str))
""")
    row = (rows or [{}])[0]
    return [lib.done_case(runs),
            {"case": "供应商主档里真有这一条：名称、电话、总部、启用，税号空", "seen": rows,
             "ok": len(rows or ()) == 1 and row.get("phone") == params["phone"] and row.get("branch_type") == "head"
             and int(row.get("is_active") or 0) == 1 and not row.get("tax_id")}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params, extra="""
for name in frappe.get_all("ERP Supplier", filters={"supplier_name": params.get("name") or "-"}, pluck="name", limit_page_length=5):
    frappe.delete_doc("ERP Supplier", name, force=True, ignore_permissions=True)
""")
