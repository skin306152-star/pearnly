"""流程用例：ERP 版 CC **直写**采购引导，票上没读到供应商、单号也空着时，在复核卡上直接补（A10，12-28；真机 12-27 KX-6912-01：卡上只有
一行「缺少供应商 1」、没处补，只能拒绝）。应有状态：复核卡列着这张票、写着缺什么、不能写入；补一格还缺另一格时仍不能写；补齐后同一张卡接着问
该问的题，答完写入，ERP 单的供应商、单号是补的那个。做法与限制见 `erp_cc_guide_direct_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_direct_lib as lib
from cc_guide_review_lines_lib import answer_questions, edit_review, read_review

TITLE = "ERP 版 CC 直写采购引导：缺供应商、单号的票在复核卡上补齐 → 接着出题 → 写入（A10）"
BUSINESS = "purchase"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, BUSINESS)
    lab.python(manifest["site"], f"""
doc = frappe.get_doc("ERP LINE Intake", {params['intake']!r})
result = json.loads(doc.result)
result.update(supplier_name="", supplier_tax_id="", supplier_branch_no="", doc_no="")
frappe.db.set_value("ERP LINE Intake", doc.name, "result", json.dumps(result, ensure_ascii=False), update_modified=False)
frappe.db.commit()
print("{{}}")
""")
    tail = params["intake"][-6:]
    return {**params, "party": "Flow filled " + tail, "number": "FILL-" + tail}


def steps(params, camera_code=None):
    found = lib.steps(params, camera_code)
    at = next(index for index, step in enumerate(found) if step["name"] == "题卡")
    return [*found[:at], answer_questions("补之前的题"), read_review("补之前"),
            edit_review("补供应商", [["fill", "party_name", params["party"]]], shot="1a-party"),
            {**edit_review("补单号", [["fill", "doc_no", params["number"]]], shot="1b-number")},
            answer_questions("题卡"), *found[at + 1:]]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    before, party, asked, review, done = (by.get(k) or {} for k in ("补之前", "补供应商", "题卡", "复核", "确定"))
    blocked = [{"doc": params["doc_id"], "blocking": True}]
    return [
        {"case": "复核卡列着这张票、写着缺供应商与单号，不能写入", "seen": before,
         "ok": before.get("docs") == blocked and before.get("enabled") is False},
        {"case": "只补了供应商：还缺单号，仍不能写入", "seen": party,
         "ok": party.get("ok") is True and party.get("docs") == blocked and party.get("enabled") is False},
        {"case": "补齐以后该问的题逐题点完没有卡住", "seen": asked, "ok": not asked.get("stuck") and bool(asked.get("review"))},
        {"case": "复核卡不再挡写入", "seen": review,
         "ok": [d.get("blocking") for d in review.get("docs") or []] == [False] and bool(review.get("enabled"))},
        {"case": "点写入：结果卡这一张已提交并排上写账", "seen": done,
         "ok": done.get("status") == "done" and [r.get("doc") for r in done.get("rows") or []] == [params["doc_id"]]
         and all(r.get("status") not in ("failed", "withdrawn", "held", "") for r in done.get("rows") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "purchase")
doc = frappe.db.get_value("Purchase Document", made, ["supplier", "supplier_name", "doc_no", "ledger_reason"], as_dict=True) if made else {{}}
print(json.dumps(doc or {{}}, default=str))
""")
    return [*lib.verify(lab, manifest, params, camera_code),
            {"case": "ERP 单的供应商、单号是卡上补的", "seen": got,
             "ok": bool(got.get("supplier")) and got.get("supplier_name") == params["party"] and got.get("doc_no") == params["number"]}]


cleanup = lib.cleanup
