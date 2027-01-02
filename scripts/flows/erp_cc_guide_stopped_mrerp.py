"""流程用例：ERP 版 CC 直写采购进 MR.ERP，写入那一刻才发现缺导入菜单与默认值 → 同一张卡回来出题，答完接着写（D-70）。做法见 `erp_cc_guide_stopped_lib`。"""
from __future__ import annotations

import erp_cc_guide_mrerp_lib as base
import erp_cc_guide_stopped_lib as lib

TITLE = "ERP 版 CC 直写采购（MR.ERP）：写入时才停在要选导入菜单 / 默认值 → 同一张卡回来出题 → 答完再写，不多出一张单（12-24 D-70）"
DOCTYPE = base.DOCTYPES["purchase"]


def prepare(lab, manifest):
    params = base.prepare(lab, manifest, "purchase")
    try:
        out = lab.python(manifest["site"], lib.DRIVE + f"""
frappe.db.set_value("ERP MRERP Connection", {params['connection']!r}, {{"menu_options": None, "master_options": None}}, update_modified=False)
mr_choices.observe({params['connection']!r}, {base.SET!r}, None, None, error="ERR_LOGIN")   # 刚读失败：不等读取、照样放行，写入时才停（D-301 起没读到过的先读再问）
frappe.db.commit()
frappe.set_user({base.USER!r})
began = str(frappe.utils.now())
mr_push.dispatch = lambda doctype, name: None   # 后台导入在下面照做，不另起（只在这个进程里）
shown = drive({params['run']!r})
frappe.db.commit()
""" + lib.made(params, DOCTYPE) + f"""
if name:
    company = {params['company']!r}
    mr_choices.observe({params['connection']!r}, {base.SET!r}, {{
        "impaptran": [{{"idmenu": "68", "label": "ซื้อ", "linked": True}}, {{"idmenu": "454", "label": "ซื้อ-ค่าใช้จ่าย", "linked": True}}]}},
        {{"ap_account": [{{"code": "2101-01", "name": "เจ้าหนี้การค้า"}}, {{"code": "2101-02", "name": "เจ้าหนี้อื่น"}}]}})
    prepared = mr_push.prepare({DOCTYPE!r}, name, push.document)
    frappe.db.set_value({DOCTYPE!r}, name, {{"ledger_state": "queued", "ledger_reason": mr_contracts.IMPORTING}}, update_modified=False)
    frappe.db.commit()
    mr_push._conclude({DOCTYPE!r}, name, mr_contracts.settle({{"status": "failed", "reason": "ERR_MRERP_MENU_CHOICE_REQUIRED"}}),
                      {{"direction": "purchase", "body": push.document({DOCTYPE!r}, name), "doc_kind": "purchase_invoice", **prepared}},
                      prepared["book"], company)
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
