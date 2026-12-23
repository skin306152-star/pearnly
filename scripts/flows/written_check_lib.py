"""流程共用：画面上 / 人确认的现赊、税额、对方，与写账件里的逐项对（12-23：真页面流程原来只核「交出去了」，单据类型记反也是绿的）。"""
from __future__ import annotations

PAID = {"HP": "cash", "HS": "cash", "RR": "credit", "IV": "credit"}  # 写账件单据类型 → 现 / 赊

# 站点里跑的片段：一张 Cowork 票的写账件 → {doctype, src, base, vat, total, party, lane}；停下的回 {"stop": 原因}
COWORK_WRITTEN = r'''
def written(row):
    payload = json.loads(frappe.db.get_value("Cowork Push Record", row["name"], "payload_json") or "{}")
    if row.get("status") != "prepared":
        return {"stop": str(row.get("reason") or row.get("status"))}
    if payload.get("histories"):
        from pearnly_core.mrerp.push import routing
        from pearnly_core.mrerp.push.xlsx import lookups
        groups, held = routing.group_by_doc_type(payload["histories"], payload["mappings"], "sales_credit", today=frappe.utils.getdate())
        return {"menu": list(groups), "held": len(held), "party": lookups.resolve_customer_code(payload["histories"][0], payload["mappings"])
                if list(groups)[0].startswith("sales") else ""}
    party = payload.get("customer") or payload.get("supplier") or {}
    return {"doctype": payload.get("doctype"), "src": payload.get("doctype_src"), "base": payload.get("base_amount"),
            "vat": payload.get("vat_amount"), "total": payload.get("total_amount"), "party": party.get("code") or party.get("name"),
            "new": bool(party.get("customer_new") or party.get("supplier_new"))}
'''


def same(written: dict, *, payment=None, vat=None, party=None) -> bool:
    """写账件与画面 / 人的答案一致：现赊 = 单据类型，税额 = 税额，对方 = 对方编码。没给的不比。"""
    if not written or written.get("stop"):
        return False
    return ((payment is None or PAID.get(written.get("doctype")) == payment)
            and (vat is None or abs(float(written.get("vat") or 0) - float(vat)) < 0.005)
            and (party is None or written.get("party") == party))
