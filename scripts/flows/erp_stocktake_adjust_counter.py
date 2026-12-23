"""流程用例：只勾「盘点」的员工自己走完 结束盘点 → 生成调整单 → 打开 → 提交入账（D-77：以前草稿建好了，打开和提交都报没有权限）。

页面步骤与落库核对同 `erp_stocktake_adjust.py`；那条的账号同时勾了「物料调整」，这一缺口被盖住了。另核：别的入库单他打不开、列表里也没有。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import erp_stocktake_adjust as base  # noqa: E402

TITLE = "ERP 盘点 → 物料调整：只勾盘点的员工自己提交"
USER = "counter@erp.regression"
steps, judge = base.steps, base.judge


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.access import menu
from pearnly_erp_portal.masters import company as companies
if not frappe.db.exists("User", {USER!r}):
    frappe.set_user("Administrator")
    frappe.local.conf.throttle_user_limit = 5000  # 框架一小时只准建 60 个用户，全套连着跑时别撞上（只在这段脚本里放宽）
    frappe.get_doc({{"doctype": "User", "email": {USER!r}, "first_name": "counter", "send_welcome_email": 0, "language": "zh",
                    "time_zone": "Asia/Bangkok", "roles": [{{"role": "Desk User"}}, {{"role": menu.role("stock-count")}}]}}).insert(ignore_permissions=True)
frappe.set_user({USER!r})
companies.set_active_company({company!r})
frappe.db.commit()
print("{{}}")
""")
    return base.prepare(lab, manifest, user=USER, keys=("stock-count",))


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_erp_portal.access import menu
from pearnly_erp_portal.inventory import documents
receipt = frappe.get_all("ERP Stock Entry", filters={{"direction": "in", "warehouse": {params['a']!r}}}, pluck="name")[0]
frappe.set_user({USER!r})
held = sorted(set(frappe.get_roles()) & set(menu.roles()))
listed = {{(row.direction, bool(row.stock_count)) for row in frappe.get_list("ERP Stock Entry", fields=["direction", "stock_count"], limit_page_length=0)}}
try:
    documents.get_entry(receipt); opened = True
except frappe.PermissionError:
    opened = False
print(json.dumps({{"held": held, "count_role": menu.role("stock-count"), "listed": sorted(listed), "opened": opened}}))
""")
    return [{"case": "only the stock count permission is held", "seen": seen["held"], "ok": seen["held"] == [seen["count_role"]]},
            {"case": "only adjustments made from stock counts are listed; a receipt cannot be opened", "seen": seen,
             "ok": seen["listed"] == [["adjust", True]] and seen["opened"] is False},
            *base.verify(lab, manifest, params, camera_code)]
