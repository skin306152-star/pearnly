"""流程用例：ERP 版 CC 采购引导复核卡上点「拒绝」= 这张收单记录这次不入账（状态 rejected、源文件留着），结束的卡上撤回回到
待录（ready，识别结果原样、不重识别）。12-03 主会话口径。

数据与开卡同 `erp_cc_guide_documents_edit`（本人从代录对话放进来、识别完成的采购收单记录 ``I:<记录>``，用 documents 源的
公开入口 ``run.start(doc_ids=…)`` 开引导）；之后每一步都用页面同一组接口：

1. 题卡逐题作答到复核；
2. ``guide_cancel`` 带 ``reject``（复核卡「拒绝」）：卡结束（cancelled）、``rejected`` 是这张；
3. ``guide_restore``（结束的卡上「撤回」）：``rejected`` 没有了，卡重新打开回到复核（再取一次照旧）。
读回（实验栈库里）：拒绝后记录是 rejected、代录待录清单（`operator._intake_rows`）不列；撤回后 ready、又列出，识别结果没变。
"""
from __future__ import annotations

import json

import erp_cc_guide_documents_edit as edit_flow

TITLE = "ERP 版 CC 采购引导：复核卡点「拒绝」→ 收单记录 rejected、代录待录不列 → 结束的卡上「撤回」→ 回到 ready、卡回到复核、又列出"
API = edit_flow.API


def prepare(lab, manifest):
    params = edit_flow.prepare(lab, manifest)
    snap = lab.python(manifest["site"], f"""
print(json.dumps({{"result": frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "result") or ""}}))
""")
    return {**params, "result_before": snap.get("result") or ""}


def steps(params, camera_code=None):
    head = edit_flow._head(params)
    reach = edit_flow.steps(params)[0]
    return [
        reach,
        {"name": "拒绝", "js": head +
         f"const r=await call('{API}guide_cancel',{{run_name:RUN, reject:1}},true)||{{}}; "
         "window.__flowRejectVersion=r.version||0; "
         "return {status:r.status||'', rejected:r.rejected||[], version:r.version||0};"},
        {"name": "撤回", "js": head +
         f"const r=await call('{API}guide_restore',{{run_name:RUN, version:window.__flowRejectVersion||0}},true)||{{}}; "
         f"const again=await call('{API}guide_restore',{{run_name:RUN, version:r.version||0}},true)||{{}}; "
         "const later=await view(); "
         "return {status:r.status||'', stage:r.stage||'', rejected:r.rejected||[], outcome:r.outcome||'', version:r.version||0, "
         "again:again.outcome||'', later_status:(later||{}).status||'', later_stage:(later||{}).stage||'', "
         "rows:((r.review||{}).rows||[]).map(x=>x.doc_id)};"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    review, rejected, back = (by.get(k) or {} for k in ("作答到复核", "拒绝", "撤回"))
    doc_id = params["doc_id"]
    return [
        {"case": "这张收单记录走到复核卡", "seen": review,
         "ok": review.get("stage") == "review" and doc_id in (review.get("rows") or [])},
        {"case": "复核卡点「拒绝」：卡结束（cancelled），卡上记着这张已拒绝", "seen": rejected,
         "ok": rejected.get("status") == "cancelled" and rejected.get("rejected") == [doc_id]},
        {"case": "结束的卡上「撤回」：卡重新打开回到复核、这张在行里，再取一次照旧（刷新保持）；再撤回一次回 refused", "seen": back,
         "ok": back.get("status") == "asking" and back.get("stage") == "review" and doc_id in (back.get("rows") or [])
         and not back.get("rejected") and not back.get("outcome") and back.get("again") == "refused"
         and back.get("later_status") == "asking" and back.get("later_stage") == "review"},
    ]


def verify(lab, manifest, params, camera_code=None):
    # 代录待录真查一遍库：rejected 时不列、ready 时列出；撤回后识别结果原样（没重识别）
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import operator
frappe.set_user({edit_flow.USER!r})
name = {params['intake']!r}
status = frappe.db.get_value("ERP LINE Intake", name, "status")
result = frappe.db.get_value("ERP LINE Intake", name, "result") or ""
def listed():
    return [row["doc_id"] for row in operator._intake_rows({params['company']!r}, "1900-01-01", "2999-12-31")]
frappe.db.set_value("ERP LINE Intake", name, "status", "rejected")
while_rejected = listed()
frappe.db.set_value("ERP LINE Intake", name, "status", status)
after = listed()
frappe.db.commit()
print(json.dumps({{"status": status, "same_result": result == {params['result_before']!r}, "while_rejected": while_rejected,
                  "after": after}}, default=str))
""")
    doc_id = params["doc_id"]
    return [
        {"case": "撤回后收单记录回到 ready，识别结果原样", "seen": out,
         "ok": out.get("status") == "ready" and out.get("same_result") is True},
        {"case": "代录待录：rejected 时不列这张，ready 时列出", "seen": out,
         "ok": doc_id not in (out.get("while_rejected") or []) and doc_id in (out.get("after") or [])},
    ]


cleanup = edit_flow.cleanup
