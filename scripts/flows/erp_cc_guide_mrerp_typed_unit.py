"""流程用例：ERP 版 CC 直写采购引导，接 MR.ERP 的公司、物料按 กล่อง 记、票面写 24 ชิ้น（D-97 真机票 TU-6912-31、-32，12-24）。

收单自己有一道单位题，写 MR.ERP 前还有一道。真机上两道一起出在同一张卡上，都答「1 กล่อง = 12 ชิ้น」，提交回「请求无效」：先记下收单那道，
MR.ERP 那道就不用问了，它的答案却被当成无效、整批拒掉。这里账套的单位表读过（两道才都出得来），逐位打 12，只该问一次、提交成功。
做法同 `erp_cc_guide_mrerp_lib`（编造的 MR.ERP 连接，不带凭据），打字同 `erp_cc_guide_sales_typed_unit`。"""
from __future__ import annotations

import erp_cc_guide_mrerp_lib as lib
import erp_cc_guide_sales_typed_unit as typed

TITLE = "ERP 版 CC 直写采购引导（MR.ERP）：物料按箱记、票面 24 个，单位题只出一道，答完提交成功，库存与交给 MR.ERP 的同是 2 箱（12-24 D-97）"
TOLD = "1 กล่อง = ? ชิ้น"


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, "purchase")
    try:
        lab.python(manifest["site"], f"""
from pearnly_core.mrerp import masters
conn = {params['connection']!r}
frappe.db.set_value("ERP MRERP Connection", conn, "master_options", json.dumps(masters.observe(None, {lib.SET!r},
    {{"unit": [{{"code": "BX", "name": "กล่อง"}}, {{"code": "PC", "name": "ชิ้น"}}]}}, at=frappe.utils.now_datetime().isoformat()), ensure_ascii=False))
frappe.db.set_value("ERP Product", {params['product']!r}, {{"unit": "กล่อง", "base_unit": "กล่อง", "express_stock": 1}})
row = frappe.get_doc("ERP LINE Intake", {params['intake']!r})
result, picked = json.loads(row.result), json.loads(row.line_choices)
for line in [*result["lines"], *picked["lines"]]:
    line.update(qty=24, unit="ชิ้น", unit_price=10)
result["printed"] = {{"total": "256.80"}}
frappe.db.set_value("ERP LINE Intake", row.name, {{"result": json.dumps(result, ensure_ascii=False), "line_choices": json.dumps(picked, ensure_ascii=False)}})
frappe.db.commit()
print("{{}}")
""")
    except Exception:
        lib.cleanup(lab, manifest, params)
        raise
    return params


def steps(params, camera_code=None):
    return typed.steps(params, camera_code, told=TOLD)


def judge(params, results, camera_code=None):
    return [*lib.judge(params, results, camera_code), *typed.once(results, TOLD)]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.mrerp import item_units
from pearnly_erp_portal.express import precheck, push
from pearnly_erp_portal.mrerp import contracts
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "purchase")
out = {{"made": made}}
if made:
    line = frappe.get_all(push.LINES[push.PURCHASE], filters={{"parent": made}}, fields=["unit", "qty"], limit_page_length=1)[0]
    moved = frappe.get_all("ERP Stock Movement", filters={{"ref_id": made}}, fields=["qty_base"], limit_page_length=5)
    sent = []
    for stock in (0, 1):   # 0：在 MR.ERP 不计库存的物料，数量同样要换
        frappe.db.set_value("ERP Product", {params['product']!r}, "express_stock", stock)
        item = contracts.history(push.document(push.PURCHASE, made), company_name="")["fields"]["items"][0]
        stop = item_units.fit(item, item_units.uniform("BX", "กล่อง"), "purchase", amount=item.get("amount") or item.get("subtotal"))
        sent.append([stop, str(item.get("qty")), float(item.get("unit_price") or 0)])
    needed = precheck.mrerp_needed({params['company']!r}, push.PURCHASE, precheck.mrerp_picked(push.PURCHASE, made), *precheck.mrerp_body(push.PURCHASE, made))
    out.update(line=[line.unit, float(line.qty)], moved=[float(row.qty_base) for row in moved], sent=sent,
               asked=[row["kind"] for row in needed or [] if row["kind"] == "unit"])
print(json.dumps(out, default=str))
""")
    return [*lib.verify(lab, manifest, params, camera_code),
            {"case": "单据行 24 ชิ้น，ERP 库存加 2 กล่อง，交给 MR.ERP 的是 2 กล่อง @120，单位不再问", "seen": got,
             "ok": got.get("line") == ["ชิ้น", 24.0] and got.get("moved") == [2.0] and got.get("sent") == [["", "2", 120.0]] * 2 and got.get("asked") == []}]


cleanup = lib.cleanup
