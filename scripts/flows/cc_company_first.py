"""流程用例：ERP 版 CC 先选公司（`cc_company_first_lib`，用户 12-02 / 12-22 定）：没选公司没有菜单；加票先弹选择公司、选好接着开卡；
老对话打字说收款，弹选择公司、选好收款卡接着问客户。假智能体（`[lab-tool]` 发一次 ``erp_collection_guide``），不调模型、没有真识别。"""
from __future__ import annotations

import json
import uuid

import cc_company_first_lib as first
import cc_guide_composer_lib as composer

TITLE = "ERP 版 CC 先选公司：没选没有菜单；加票先弹选择公司、票不用重传；老对话说收款选好公司卡接着走（电脑 / 手机）"
USER = "admin@erp.regression"
steps, judge, verify = first.steps, first.judge, lambda lab, manifest, params, camera_code=None: first.rows(lab, manifest, params)


def prepare(lab, manifest):
    tag = "cf" + uuid.uuid4().hex[:6]
    company = (manifest.get("companies") or [manifest.get("company")])[0]
    out = lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_erp_portal.masters import cc_service
frappe.db.set_value("User", {USER!r}, "language", "zh")
extra = ""
if len(cc_service.visible({USER!r})) < 2:   # 只有一家的数据集：另造一家（多家不预选才看得到弹窗），收尾删掉
    extra = frappe.get_doc({{"doctype": "ERP Company", "company_name": "Flow second " + {tag!r}, "tax_id": "0994000777052", "branch": "00000",
                            "is_active": 1}}).insert(ignore_permissions=True).name
frappe.db.commit()
frappe.set_user({USER!r})
old = sessions.create()
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": old["id"]}}, "title", {tag!r})
frappe.db.commit()
print(json.dumps({{"old": old["id"], "extra": extra, "visible": cc_service.visible({USER!r}), "title": frappe.db.get_value("ERP Company", {company!r}, "company_name")}}))
""")
    params = {**out, "tag": tag, "company": company, "user": USER, "file": f"{tag}.png", "cases": [],
              "typed": tag + " 收款 [lab-tool]" + json.dumps({"name": "erp_collection_guide", "input": {}}) + "[/lab-tool]"}
    try:
        return {**params, **composer.configure(lab, manifest)}
    except Exception:
        cleanup(lab, manifest, params)
        raise


def cleanup(lab, manifest, params):
    composer.cleanup(lab, manifest, params)
    lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
start = {params.get('start') or '2099-01-01'!r}
frappe.set_user({USER!r})
mine = frappe.get_all("Pearnly Assistant Session", filters={{"user": {USER!r}, "creation": [">=", start]}}, pluck="session_id", limit_page_length=20)
names = frappe.get_all("ERP LINE Intake", filters={{"session_id": ["in", mine or [""]]}}, pluck="name", limit_page_length=20)
for sid in dict.fromkeys([*mine, {params.get('old') or ''!r}]):
    if sid and frappe.db.exists("Pearnly Assistant Session", {{"session_id": sid}}):
        sessions.delete(sid)
frappe.set_user("Administrator")
for name in names:
    frappe.delete_doc("ERP LINE Intake", name, ignore_permissions=True, force=True)
if {params.get('extra') or ''!r}:
    for doctype in ("ERP Warehouse", "ERP POS Terminal"):
        frappe.db.delete(doctype, {{"company": {params.get('extra') or ''!r}}})
    frappe.db.delete("ERP Company", {{"name": {params.get('extra') or ''!r}}})
frappe.db.commit()
print("{{}}")
""")
