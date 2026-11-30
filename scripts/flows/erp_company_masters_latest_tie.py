"""流程用例：没有账套覆盖今天、期间最晚的两份并列（11-30 云端真机：空模板 DAT 与 TEST 同为 2021，现用账套静默取了 DAT，自动同步读了空模板）
——同「同期两份」那条规矩：主档同步停下、不发读取请求、不落库；公司页选一次、按公司 × 会计年度记住；之后主档同步读的、按日期写单用的
都是所选那份。步骤、断言同 `erp_company_masters_same_period`（两份的会计期间换成往年），另核主档同步此后发起的读取就是所选那份。
"""
from __future__ import annotations

import erp_company_masters_same_period as same
from erp_company_masters_same_period import cleanup, judge, steps  # noqa: F401  同一套步骤与断言

TITLE = "ERP 公司资料：没有账套覆盖今天、最晚期间两份并列时主档同步停下、公司页选一次，之后读与写都落在所选那份（11-30 云端真机）"


def prepare(lab, manifest):
    return same.prepare(lab, manifest, period=("2021-01-01", "2021-12-31"))


def verify(lab, manifest, params, camera_code=None):
    checks = same.verify(lab, manifest, params, camera_code)
    got = lab.python(manifest["site"], f"""
from frappe.utils import nowdate
from pearnly_erp_portal.express import masters, target
row = frappe.db.get_value("ERP Company", {params['company']!r}, ["name", "tax_id", "branch"], as_dict=True)
current = (target.current(row, nowdate()) or {{}}).get("key")
picked = (target.pick(row, "2021-06-15")["book"] or {{}}).get("key")
found = masters._request(row.name, fresh=True)
frappe.db.commit()
book = (found.get("book") or {{}}).get("key")
print(json.dumps({{"current": current, "picked": picked, "state": found.get("state"), "read": book}}, default=str))
""")
    year = f"same-{params['tag']}-year"
    # 按日期写单那一条在 `same.verify` 里按今天判（今天不在往年期间里，没有账套）：这一格改按期间内的日子判
    checks = [check for check in checks if check["case"] != "写单按日期选账套直接用这份、不再问"]
    return checks + [
        {"case": "主档同步此后读的、按期间内日期写单用的都是所选那份", "saved": got,
         "ok": got["current"] == year and got["picked"] == year
         and (got["state"] != "reading" or got["read"] == year)},
    ]
