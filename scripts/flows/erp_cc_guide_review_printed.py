"""流程用例：ERP 版 CC **直写**采购引导，识别读到的票面合计与明细对不上（读错 / 缺页）时，复核卡写入前就标出「票面合计」、给一格改（D-23：
原来卡上看不出来，点写入后才停在「合计与票面合计不一致」，只有重试）。票面读成 321.00，明细算出 214.00。应有状态：先不能写入；
把票面合计改成 214 后能写入，ERP 单不停在票面合计上。做法与限制见 `erp_cc_guide_direct_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_direct_lib as lib
from cc_guide_review_lines_lib import edit_review

TITLE = "ERP 版 CC 直写采购引导：票面合计读错 → 复核卡标出、先不能写入 → 改对票面合计 → 写入，不停在票面合计上"
BUSINESS = "purchase"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, BUSINESS)
    lab.python(manifest["site"], f"""
doc = frappe.get_doc("ERP LINE Intake", {params['intake']!r})
result = json.loads(doc.result)
result["printed"] = {{"total": "321.00"}}
frappe.db.set_value("ERP LINE Intake", doc.name, "result", json.dumps(result, ensure_ascii=False), update_modified=False)
frappe.db.commit()
print("{{}}")
""")
    return params


def steps(params, camera_code=None):
    found = lib.steps(params, camera_code)
    at = next(index for index, step in enumerate(found) if step["name"] == "确定")
    return [*found[:at], edit_review("改票面合计", [["fill", "printed_total", "214"]], shot="1b-printed"), *found[at:]]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    asked, review, changed, done = (by.get(k) or {} for k in ("题卡", "复核", "改票面合计", "确定"))
    return [
        {"case": "题卡逐题点完没有卡住", "seen": asked, "ok": bool(asked.get("asked")) and not asked.get("stuck")},
        {"case": "复核卡标出票面合计 321，写入点不了", "seen": review,
         "ok": "票面合计" in (review.get("text") or "") and [d.get("blocking") for d in review.get("docs") or []] == [True]
         and review.get("enabled") is False},
        {"case": "票面合计改成 214：不再挡写入", "seen": changed,
         "ok": bool(changed.get("did")) and not any(d.get("blocking") for d in changed.get("docs") or []) and bool(changed.get("enabled"))},
        {"case": "点写入：结果卡这一张已提交并排上写账", "seen": done,
         "ok": done.get("status") == "done" and [r.get("doc") for r in done.get("rows") or []] == [params["doc_id"]]
         and all(r.get("status") not in ("failed", "withdrawn", "held", "") for r in done.get("rows") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "purchase")
doc = frappe.db.get_value("Purchase Document", made, ["grand_total", "printed_total", "ledger_state", "ledger_reason", "ocr_review"],
                          as_dict=True) if made else {{}}
print(json.dumps(doc or {{}}, default=str))
""")
    return [*lib.verify(lab, manifest, params, camera_code),
            {"case": "ERP 单合计 214、票面合计是人改的 214、识别读到的 321 留在标记里，没停在票面合计上", "seen": got,
             "ok": float(got.get("grand_total") or 0) == 214 and float(got.get("printed_total") or 0) == 214
             and '"total":321.0' in str(got.get("ocr_review") or "") and "printed_total" not in str(got.get("ledger_reason") or "")}]


cleanup = lib.cleanup
