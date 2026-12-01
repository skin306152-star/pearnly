"""流程用例：ERP 连续盘点点「完成」也保存当前这一条（12-01 真机：最后一件填好数量直接点「完成」就丢了）。

开始盘点 → ①什么都没扫点「完成」：直接走；②输码认出一件、数量空着点「完成」：停在弹窗、出原生提示，点右上角关闭能走、不记；
③输码认出同一件、填 3 点「完成」：存好再走。库里这份盘点只有这一条（这件、数量 3），盘点行计入已盘数量。
"""
from __future__ import annotations

import uuid

from stocktake_lib import done_judge, done_steps

TITLE = "ERP 盘点：点「完成」先保存当前这一条"


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company", company) == company)
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import count
from pearnly_erp_portal.masters import company as companies
frappe.set_user("stock@erp.regression")
companies.set_active_company({company!r})
doc = count.create_count(title="flow done " + {uuid.uuid4().hex[:6]!r}, warehouse={warehouse!r})
frappe.db.commit()
row = frappe.db.sql("select i.product, p.code from `tabERP Stock Count Item` i join `tabERP Product` p on p.name=i.product "
                    "where i.`count`=%s and ifnull(p.code,'')!='' and ifnull(p.track_serial,0)=0 order by p.code limit 1",
                    (doc["name"],), as_dict=True)
print(json.dumps({{"count": doc["name"], "product": row[0].product if row else "", "code": row[0].code if row else ""}}))
""")
    return {**out, "company": company, "warehouse": warehouse}


def steps(params, camera_code=None):
    return done_steps(params["code"])


def judge(params, results, camera_code=None):
    return done_judge(results)


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP Stock Count Entry", filters={{"count": {params['count']!r}, "voided": 0}}, fields=["product", "qty"],
                      limit_page_length=20)
counted = frappe.db.get_value("ERP Stock Count Item", {{"count": {params['count']!r}, "product": {params['product']!r}}}, "counted_qty")
print(json.dumps({{"rows": [{{"product": r.product, "qty": float(r.qty)}} for r in rows], "counted": float(counted or 0)}}))
""")
    return [{"case": "only the done-saved entry is recorded, with its quantity, and the count line includes it", "saved": got,
             "ok": got["rows"] == [{"product": params["product"], "qty": 3.0}] and got["counted"] == 3.0}]
