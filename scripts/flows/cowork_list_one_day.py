"""流程用例：Cowork 录入列表「筛选」里单据日期选「等于」某一天，只列那一天的（D-60；共用模块 `desk_list_one_day.py`）。"""
from __future__ import annotations

import uuid

import desk_list_one_day as base

TITLE = "Cowork 录入列表：日期「等于」某一天只列那一天"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    return lab.python(manifest["site"], f"""
frappe.set_user("admin@cowork.regression")
made = []
for index, day in enumerate(({base.DAY!r}, {base.DAY!r}, {base.NEXT!r})):
    doc = frappe.get_doc({{"doctype": "Cowork OCR History", "workspace": {manifest["workspace"]!r}, "source": "manual", "pages": "[]", "invoice_date": day,
                          "invoice_no": "DAY-%s-%d" % ({tag!r}, index)}})
    doc.name = "flow-day-%s-%d" % ({tag!r}, index)
    doc.db_insert()
    made.append(doc.name)
frappe.db.commit()
print(json.dumps({{"pages": [{{"route": "pearnly-intake", "doctype": "Cowork OCR History", "field": "invoice_date", "day": made[:2], "after": made[2]}}]}}))
""")


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
