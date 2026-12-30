"""流程用例：ERP 版 CC 直写销售引导，已有物料的单位在 ERP 与账套里一样（กล่อง），票面写的是别的单位（โหล）：真页面题卡问单位、填换算，
载荷按填的换算写（12-23 D-39 真机：卡上没问，2 打写成 2 个）。

做法同 `erp_cc_guide_sales_line_basis`；那条的物料 ERP 单位与账套不同，所以没测出收单拼单据时把票面单位换掉。"""
from __future__ import annotations

import json

import erp_cc_guide_sales_line_basis as base

lib = base.lib
TITLE = "ERP 版 CC 直写销售引导：已有物料、票面是别的单位，题卡问单位填换算，写账件是换算后的数量与单价（12-23 D-39）"
TICKET = "โหล"


def prepare(lab, manifest):
    params = base.prepare(lab, manifest)
    try:
        more = lab.python(manifest["site"], f"""
import copy
from pearnly_erp_portal.express import facts
row = frappe.get_doc("ERP LINE Intake", {params['intake']!r})
result, picked = json.loads(row.result), json.loads(row.line_choices)
product = picked["lines"][0]["product"]
before = frappe.db.get_value("ERP Product", product, ["unit", "base_unit"])
frappe.db.set_value("ERP Product", product, {{"unit": "กล่อง", "base_unit": "กล่อง"}}, update_modified=False)
for line in [*result["lines"], *picked["lines"]]:
    line["unit"] = {TICKET!r}
frappe.db.set_value("ERP LINE Intake", row.name, {{"result": json.dumps(result, ensure_ascii=False),
                                                 "line_choices": json.dumps(picked, ensure_ascii=False)}})
frappe.db.commit()
data = copy.deepcopy(facts.load({params['book']!r}))
data["units"] = [*data["units"], {{"code": "หล", "name": {TICKET!r}}}]
facts.save({params['book']!r}, data)
print(json.dumps({{"product": product, "units_before": before}}, ensure_ascii=False))
""")
    except Exception:
        base.cleanup(lab, manifest, params)
        raise
    return {**params, **more}


steps, judge = base.steps, base.judge


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import time
from pearnly_erp_portal.express import book_match, choices
from pearnly_erp_portal.products import ticket_units
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "sales_document")
job = None
for _ in range(45 if made else 0):   # 写账件由后台任务排上：等它
    job = frappe.db.get_value("ERP Sales Document", made, "ledger_job")
    if job:
        break
    frappe.db.rollback()
    time.sleep(1)
payload = json.loads(frappe.db.get_value("Pearnly CC Job", job, "payload") or "{{}}") if job else {{}}
from pearnly_core.express_rules.push import desktop_units, pack_lines
handed = [desktop_units.for_desktop(payload, version).get("items") for version in (26, 31)]   # 旧电脑领到换好的个数，新电脑领到票面单位带换算率
payload["items"] = [pack_lines.in_base(row, "กล่อง", row["factor"]) if "base_unit" in row else row for row in payload.get("items") or []]
moved = frappe.get_all("ERP Stock Movement", filters={{"ref_id": made, "product": {params['product']!r}}}, fields=["qty_base"], limit_page_length=5) if made else []
line = frappe.get_all("ERP Sales Document Line", filters={{"parent": made}}, fields=["unit", "qty"], limit_page_length=1) if made else []
print(json.dumps({{"made": made, "items": payload.get("items"), "handed": handed, "moved": [float(m.qty_base) for m in moved], "line": line,
                  "saved": choices.chosen({params['company']!r}, "unit", ticket_units.subject({params['product']!r}, {TICKET!r}, "กล่อง"), book_match.answer_key({params['company']!r}))}}, default=str))
""")
    item, line = (got.get("items") or [{}])[0], (got.get("line") or [{}])[0]
    qty, factor = float(line.get("qty") or 0), float(base.FILL["factor"])
    return [*lib.verify(lab, manifest, params, camera_code),
            {"case": "写账件那一行：换成账套单位的数量，不带换算率，金额 = 数量 × 单价", "seen": got,
             "ok": (item.get("unit"), item.get("factor"), float(item.get("qty") or 0)) == ("กล่อง", None, qty * factor) and qty > 0
             and abs(float(item["qty"]) * float(item["unit_price"]) - float(item["amount"])) < 0.01},
            {"case": "旧电脑领到换好的个数、新电脑领到票面单位带换算率，都不带记号", "seen": got.get("handed"),
             "ok": [[(row.get("unit"), float(row.get("factor") or 0), float(row.get("qty") or 0), "base_unit" in row) for row in rows or []][:1]
                    for rows in got.get("handed") or []] == [[("กล", 0.0, qty * factor, False)], [(TICKET, factor, qty, False)]]},
            {"case": "单据行仍是票面单位，ERP 库存按换算动", "seen": got,
             "ok": line.get("unit") == TICKET and got.get("moved") == [-qty * factor]},
            {"case": "按物料与票面单位记住", "seen": got.get("saved"), "ok": got.get("saved") == "factor:" + base.FILL["factor"]}]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import book_match, choices
product, before = {params.get('product')!r}, {params.get('units_before')!r}
if product:
    frappe.db.delete(choices.CHOICE, {{"company": {params['company']!r}, "kind": "unit", "subject": ["like", "own|unit|" + product + "|%"]}})
    if before:
        frappe.db.set_value("ERP Product", product, {{"unit": before[0], "base_unit": before[1]}}, update_modified=False)
    frappe.db.commit()
print("{{}}")
""")
    base.cleanup(lab, manifest, params)
