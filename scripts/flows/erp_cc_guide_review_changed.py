"""流程用例：ERP 版 CC **直写**采购引导，复核卡上改数量与单价后写入（D-23，12-23 真机：改成 2 × 95 点写入被拦「合计与票面合计不一致」）。
票面 2 × 100 + 7% = 214.00，识别对得上；卡上改成 3 × 95 → 304.95。应有状态：点「写入」交出去、不停在票面合计上；ERP 单与排进写账队列的
那件载荷里，数量、单价、税前、税额、合计都是改后的数。做法与限制见 `erp_cc_guide_direct_lib.py`。"""
from __future__ import annotations

import erp_cc_guide_direct_lib as lib
from cc_guide_review_lines_lib import edit_review

TITLE = "ERP 版 CC 直写采购引导：复核卡改数量与单价 → 写入；ERP 单与写账件载荷都是改后的数，不停在票面合计上"
BUSINESS = "purchase"
EXPECTED = {"subtotal": "285.00", "vat": "19.95", "total": "304.95"}


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, BUSINESS)


def steps(params, camera_code=None):
    found = lib.steps(params, camera_code)
    at = next(index for index, step in enumerate(found) if step["name"] == "确定")
    return [*found[:at], edit_review("改数", [["fill", "lines.0.qty", "3"], ["fill", "lines.0.unit_price", "95"]], shot="1b-changed"), *found[at:]]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    changed = by.get("改数") or {}
    return [*lib.judge(params, results, camera_code),
            {"case": "复核卡改成 3 × 95：合计跟着变 304.95，不标票面合计、不挡写入", "seen": changed,
             "ok": bool(changed.get("ok")) and EXPECTED["total"] in (changed.get("text") or "").replace(",", "")
             and "票面合计" not in (changed.get("text") or "") and bool(changed.get("enabled"))
             and not any(doc.get("blocking") for doc in changed.get("docs") or [])}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "purchase")
sent = {{}}
if made and not frappe.db.get_value("Purchase Document", made, "ledger_job"):
    # 提交后的准备在后台进程里跑，实验栈不一定跑到：这里调同一个函数准备、排写账件
    from pearnly_erp_portal.express import push
    frappe.set_user({lib.USER!r})
    sent = push.send("Purchase Document", made)
    frappe.db.commit()
doc = frappe.get_doc("Purchase Document", made) if made else frappe._dict()
jobs = frappe.get_all("Pearnly CC Job", filters={{"source_name": made or "-"}}, fields=["payload", "status"], limit_page_length=5)
print(json.dumps({{"state": doc.get("ledger_state"), "reason": doc.get("ledger_reason"), "subtotal": f"{{doc.get('subtotal') or 0:.2f}}",
                  "vat": f"{{doc.get('vat_amount') or 0:.2f}}", "total": f"{{doc.get('grand_total') or 0:.2f}}",
                  "lines": [[line.qty, line.unit_price] for line in doc.get("lines") or []],
                  "sent": sent, "jobs": [json.loads(job.payload) for job in jobs]}}, default=str))
""")
    jobs = got.get("jobs") or []
    return [*lib.verify(lab, manifest, params, camera_code),
            {"case": "ERP 单是改后的数，没停在票面合计上", "seen": {key: value for key, value in got.items() if key != "jobs"},
             "ok": {key: got.get(key) for key in EXPECTED} == EXPECTED and got.get("lines") == [[3.0, 95.0]]
             and "printed_total" not in str(got.get("reason") or "")},
            {"case": "写账件载荷是改后的数", "seen": jobs, "ok": len(jobs) == 1 and _amounts_ok(jobs[0])}]


def _amounts_ok(payload) -> bool:
    """写账件载荷（`express_rules.push.mapper`）：税前、税额、合计与明细数量、金额。"""
    items = payload.get("items") or []
    return (str(payload.get("base_amount")), str(payload.get("vat_amount")), str(payload.get("total_amount"))) == tuple(EXPECTED.values()) \
        and [(float(item.get("qty") or 0), float(item.get("amount") or 0)) for item in items] == [(3.0, 285.0)]


cleanup = lib.cleanup
