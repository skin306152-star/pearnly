"""流程用例：ERP 版 CC 直写采购进本地 Express，写账准备时才停在要人选 → 同一张卡回来出题，答完接着写（D-70 同类）。做法见 `erp_cc_guide_stopped_lib`。"""
from __future__ import annotations

import erp_cc_guide_direct_lib as base
import erp_cc_guide_stopped_lib as lib

TITLE = "ERP 版 CC 直写采购（本地 Express）：写账准备时才停在要人选 → 同一张卡回来出题 → 答完再写，不多出一张单（12-24 D-70 同类）"
DOCTYPE = base.DOCTYPES["purchase"]


def prepare(lab, manifest):
    params = base.prepare(lab, manifest, "purchase", new_item=True)
    try:
        out = lab.python(manifest["site"], lib.DRIVE + f"""
frappe.set_user({base.USER!r})
began = str(frappe.utils.now())
queue, push.queue = push.queue, lambda doctype, name: None   # 后台准备在下面照做，不另起（只在这个进程里）
before = {{row.name for row in frappe.get_all(choices.CHOICE, filters={{"company": {params['company']!r}}}, fields=["name"], limit_page_length=0)}}
shown = drive({params['run']!r})
frappe.db.commit()
""" + lib.made(params, DOCTYPE) + f"""
if name:
    for row in frappe.get_all(choices.CHOICE, filters={{"company": {params['company']!r}}}, pluck="name", limit_page_length=0):
        if row not in before:
            frappe.delete_doc(choices.CHOICE, row, ignore_permissions=True, force=True)
    frappe.db.set_value({DOCTYPE!r}, name, {{"ledger_state": "queued", "ledger_reason": "", "ledger_target": "express"}}, update_modified=False)
    frappe.db.commit()
    push.send({DOCTYPE!r}, name, session={params['session']!r})   # 后台准备带着这段对话（同 `push.queue`）
frappe.db.commit()
print(json.dumps({{"document": name, "began": began, "shown": {{"status": shown.get("status"), "outcome": shown.get("outcome")}},
                  "stopped": frappe.db.get_value({DOCTYPE!r}, name, ["ledger_state", "ledger_reason", "ledger_needed"], as_dict=True) if name else None}},
                 default=str))
""")
    except Exception:
        base.cleanup(lab, manifest, params)
        raise
    return {**params, **out}


steps, cleanup = base.steps, base.cleanup


def judge(params, results, camera_code=None):
    return lib.judge(params, results)


def verify(lab, manifest, params, camera_code=None):
    return lib.verify(lab, manifest, params, DOCTYPE)
