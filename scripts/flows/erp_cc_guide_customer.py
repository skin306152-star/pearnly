"""流程用例：ERP 版 CC「客户」引导（直写）真页面：选「编辑」→ 选这位客户 → 类型「公司」→ 名称照现值、电话改新的、状态「已停用」→
复核 → 允许卡「允许」→ 结果卡「成功 · 名称」；客户主档里这一条电话改了、已停用。只转调客户页同一个 `update_customer`。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib

TITLE = "ERP 版 CC 客户引导（直写）：编辑 → 改电话并停用 → 允许 → 结果卡成功带名称；客户主档里电话改了、已停用"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, tag_prefix="ecu", extra="""
title = "flow customer " + frappe.generate_hash(length=6)
doc = frappe.get_doc({"doctype": "ERP Customer", "customer_name": title, "party_type": "company", "contact_phone": "081-0000",
                      "is_active": 1}).insert(ignore_permissions=True)
extra = {"customer": doc.name, "name": title}
""")
    return {**params, "phone": "089-" + params["tag"][-4:]}


def steps(params, camera_code=None):
    return [*lib.steps_head(params, "customer"),
            lib.answer({"action": "edit", "party": params["customer"], "party_type": "company", "name": params["name"],
                        "phone": params["phone"], "status": "inactive"}),
            lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, answered, done = by.get("点菜单") or {}, by.get("作答") or {}, by.get("确定") or {}
    return [
        {"case": "业务菜单有「客户」，点了出引导卡、先问操作", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "customer" and opened.get("keys") == ["action"]},
        {"case": "选「编辑」、选这位客户，各格答完到复核卡（改成停用 → 允许卡）", "seen": answered,
         "ok": answered.get("status") == "reviewing"},
        {"case": "允许卡点「允许」→ 结果卡「成功」、名字是客户名称", "seen": done,
         "ok": bool(done.get("enabled")) and done.get("status") == "done" and done.get("result") == "entered"
         and params["name"] in (done.get("text") or "")},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "customer")
    row = lab.python(manifest["site"], f"""
print(json.dumps(frappe.db.get_value("ERP Customer", {params['customer']!r}, ["customer_name", "contact_phone", "is_active"],
                                     as_dict=True), default=str))
""") or {}
    return [lib.done_case(runs),
            {"case": "客户主档里这一条电话改成新的、已停用、名称不变", "seen": row,
             "ok": row.get("contact_phone") == params["phone"] and int(row.get("is_active") or 0) == 0
             and row.get("customer_name") == params["name"]}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params, extra="""
if params.get("customer") and frappe.db.exists("ERP Customer", params["customer"]):
    frappe.delete_doc("ERP Customer", params["customer"], force=True, ignore_permissions=True)
""")
