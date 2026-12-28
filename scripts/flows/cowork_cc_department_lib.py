"""Cowork 版 CC：对话选的账套不是票原来的去向时，卡上选的部门写进对话那一本（12-28 D-210）。代录、直写两条流程共用。

票的去向是 T.9，对话选的是 T.8；部门主档只有 T.8 有，用法在变（必须选）。真页面点卡：题卡选部门（直写选 FD1、代录选「不记部门」）→ 复核 → 确定 → 结果卡；
再从推送记录读回：账套是 T.8、写账内容里是选的那个。造数据与点卡同 `cowork_cc_guide_docs_lib.py` / `cowork_cc_guide_operator_lib.py`。
实验栈没有 Express，写进账本后读回部门由真机核。
"""
from __future__ import annotations

import cc_conversation_ledger as ledger

DEPARTMENT, NONE = "FD1", "不记部门"
FACTS = {"reported_departments": [{"code": DEPARTMENT, "name": "Flow dept 1"}, {"code": "FD2", "name": "Flow dept 2"}],
         "reported_department_usage": {"RR": {DEPARTMENT: 15, "FD2": 15}}}


def flow(lib, none=False):
    """``lib``：点卡的那一套（直写或代录）；``none``：选「不记部门」（line-day 12-28 真机：这一项同样没带上），否则选 FD1。回流程要的几个函数。"""
    def prepare(lab, manifest):
        return {**lib.prepare(lab, manifest, "purchase", facts=FACTS, elsewhere=True), "prefer": [NONE] if none else [DEPARTMENT, DEPARTMENT + " · Flow dept 1", "Flow dept 1"]}

    def judge(params, results, camera_code=None):
        asked = next((r.get("value") or {} for r in results if r.get("step") == "题卡"), {})
        picked = [item for item in asked.get("asked") or [] if "部门" in (item.get("title") or "")]
        return [*lib.judge(params, results, camera_code),
                {"case": "题卡问了一次部门，选" + (NONE if none else " FD1"), "seen": asked.get("asked"),
                 "ok": len(picked) == 1 and (picked[0]["picked"] == NONE if none else DEPARTMENT in picked[0]["picked"] or "Flow dept 1" in picked[0]["picked"])}]

    def verify(lab, manifest, params, camera_code=None):
        found = lib.verify(lab, manifest, params, camera_code)
        got = lab.python(manifest["site"], f"""
out = []
for row in frappe.get_all("Cowork Push Record", filters={{"history": {params['doc']!r}}}, fields=["account_key", "status", "payload_json"], limit_page_length=10):
    payload = frappe.parse_json(row.payload_json or "{{}}") or {{}}
    out.append([row.account_key, row.status, payload.get("depcod"), payload.get("depcod_none")])
print(json.dumps(out, default=str))
""")
        return [*found, {"case": "推送记录：只有 T.8 一件，写账内容里" + ("记着不记部门" if none else "的部门是 FD1"), "saved": got,
                         "ok": len(got) == 1 and str(got[0][0] or "").lower() == ledger.T8 and (not got[0][2] and bool(got[0][3]) if none else got[0][2] == DEPARTMENT)}]

    return prepare, lib.steps, judge, verify, lib.cleanup
