"""流程用例：ERP 版 CC「收发存报表」引导，行数多的同网页转后台（用户 12-22「都按建议」）。

把「当场出」的上限临时配成 0（同网页同一项站点配置 ``pearnly_export_sync_rows``），点法、判定都照 ``erp_cc_guide_stock_card``：
确定后先是排队中，后台做完卡片自己换成「成功」带一份文件；刷新页面再看还是那一份，对话里没有多放。站点里确有一条排过后台的导出。
"""
from __future__ import annotations

import cowork_cc_guide_form_lib as form
import erp_cc_guide_stock_card as base
from erp_lib import company

TITLE = "ERP 版 CC 收发存报表引导（行数多转后台）：确定 → 后台做完 → 结果卡成功带一份文件；刷新后不重放"
KEY = "pearnly_export_sync_rows"


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    # 报表得有行才超得过上限 0：本月入一件货（新实验站点里可能一笔流水都没有）
    params.update(lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import documents as stock_docs
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service as products
frappe.set_user("admin@erp.regression")
companies.set_active_company({company(manifest)!r})
house = frappe.get_all("ERP Warehouse", filters={{"company": {company(manifest)!r}, "is_active": 1}}, pluck="name", limit_page_length=1)[0]
item = products.create_product(product_name="flow card background {params['tag']}", unit="ชิ้น")["name"]
entry = stock_docs.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=house, reason="flow", submit=True,
                                lines=[{{"product": item, "qty": 1, "unit_cost": 10, "warehouse": house}}])["name"]
frappe.db.commit()
print(json.dumps({{"entry": entry}}))
"""))
    since = lab.python(manifest["site"], "print(json.dumps({'now': str(frappe.utils.now_datetime())}))")["now"]
    return {**params, "since": since, "before": lab.site_config(manifest["site"], {KEY: 0}).get(KEY)}


def steps(params, camera_code=None):
    return [*base.steps(params, camera_code), form.reread(), form.read_result()]


def judge(params, results, camera_code=None):
    done = next((r.get("value") or {} for r in results if r.get("step") == "确定"), {})
    again = next((r.get("value") or {} for r in results if r.get("step") == "读结果"), {})
    return [*base.judge(params, results, camera_code),
            {"case": "刷新后还是那一份文件", "seen": again,
             "ok": again.get("result") == "entered" and len(again.get("files") or []) == 1 and again.get("files") == done.get("files")}]


def verify(lab, manifest, params, camera_code=None):
    jobs = lab.python(manifest["site"], f"""
print(json.dumps({{"jobs": frappe.get_all("Pearnly Export", filters={{"user": "admin@erp.regression", "creation": [">=", {params["since"]!r}],
    "build_method": "pearnly_erp_portal.masters.company_export.build"}}, fields=["status", "arguments"], limit_page_length=5)}}))
""")["jobs"]
    return [*base.verify(lab, manifest, params, camera_code),
            {"case": "排过一条后台导出、已做完、带着这家公司", "seen": jobs,
             "ok": len(jobs) == 1 and jobs[0]["status"] == "done" and '"company": ""' not in jobs[0]["arguments"]}]


def cleanup(lab, manifest, params):
    lab.site_config(manifest["site"], {KEY: params.get("before")})
    base.cleanup(lab, manifest, params)
    if params.get("entry"):
        lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import api as stock_api
frappe.set_user("admin@erp.regression")
stock_api.api_void_stock_entry(name={params["entry"]!r}, reason="flow cleanup")
frappe.db.commit()
print("{{}}")
""")
