"""流程用例：ERP 采购、销售列表「筛选」里日期选「等于」某一天，只列那一天的（D-60；共用模块 `desk_list_one_day.py`）。"""
from __future__ import annotations

import uuid

import desk_list_one_day as base
from erp_lib import company

TITLE = "ERP 采购 / 销售列表：日期「等于」某一天只列那一天"


def prepare(lab, manifest):
    tag, co = uuid.uuid4().hex[:6], company(manifest)
    return lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
user = "admin@erp.regression"
frappe.set_user(user)
companies.set_active_company({co!r})
pages = []
for route, doctype, extra in (("pearnly-purchase", "Purchase Document", {{"doc_kind": "purchase_invoice", "supplier_name": "flow day {tag}", "currency": "THB", "fx_rate": 1}}),
                              ("pearnly-sales", "ERP Sales Document", {{"doc_kind": "receipt", "source": "web", "buyer_name": "flow day {tag}"}})):
    made = []
    for index, day in enumerate(({base.DAY!r}, {base.DAY!r}, {base.NEXT!r})):
        doc = frappe.get_doc({{"doctype": doctype, "company": {co!r}, "status": "draft", "doc_date": day, **extra}})
        doc.name = "DAY-%s-%s-%d" % (route[8:].upper(), {tag!r}, index)
        doc.db_insert()
        made.append(doc.name)
    pages.append({{"route": route, "doctype": doctype, "field": "doc_date", "day": made[:2], "after": made[2]}})
frappe.db.commit()
print(json.dumps({{"pages": pages}}))
""")


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
