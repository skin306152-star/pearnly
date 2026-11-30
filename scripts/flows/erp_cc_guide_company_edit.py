"""流程用例：ERP 版 CC「公司资料」引导改资料（直写）真页面：选「编辑公司资料」→ 要改的项只勾联系人 → 填新值→ 复核 → 确定 → 结果卡「成功 · 公司名」；
公司页读回（公司页同一个 `get_profile`）联系人就是这个值，其余字段没变。接了 Express 的公司可改的项里没有名称 / 电话 / 地址，
联系人两种都有。只转调公司页「保存」同一个 `update_company`。"""
from __future__ import annotations

import erp_cc_guide_form_lib as lib

TITLE = "ERP 版 CC 公司资料改资料（直写）：改联系人 → 复核 → 确定 → 结果卡成功带公司名；公司页读回同一个值"

EXTRA = """
row = frappe.db.get_value("ERP Company", company, ["short_name"], as_dict=True)
extra = {"short_name": row.short_name or ""}
"""


def prepare(lab, manifest):
    import erp_lib

    # 联系人会被 CC 改掉：先经 lab 记原值，格结束时（成功、失败、超时）run_flow 还原
    lab.keep_fields(manifest["site"], "ERP Company", erp_lib.company(manifest), ["contact_person"])
    params = lib.prepare(lab, manifest, extra=EXTRA, tag_prefix="ecd")
    return {**params, "contact": f"flow contact {params['tag']}"}


def steps(params, camera_code=None):
    return [*lib.steps_head(params, "company"), lib.answer({"action": "profile", "fields": "contact_person", "contact_person": params["contact"]}),
            lib.confirm(shot="1-result")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, done = by.get("点菜单") or {}, by.get("确定") or {}
    return [
        {"case": "业务菜单有「公司资料」，点了出引导卡、先问操作", "seen": opened,
         "ok": bool(opened.get("clicked")) and opened.get("business") == "company" and opened.get("keys") == ["action"]},
        {"case": "确定 → 结果卡「成功」", "seen": done,
         "ok": done.get("status") == "done" and done.get("result") == "entered" and "成功" in (done.get("text") or "")},
        lib.no_internal_case(done),
    ]


def verify(lab, manifest, params, camera_code=None):
    runs = lib.run_row(lab, manifest, params, "company")
    seen = lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
frappe.set_user({lib.USER!r})
data = companies.get_profile({params['company']!r})
print(json.dumps({{"contact_person": data.get("contact_person"), "short_name": data.get("short_name") or ""}}, default=str))
""")
    return [lib.done_case(runs),
            {"case": "公司页读回：联系人是 CC 里填的值，简称（没答的格）没变", "seen": seen,
             "ok": seen == {"contact_person": params["contact"], "short_name": params["short_name"]}}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)   # 联系人由 lab.keep_fields 在格结束时还原
