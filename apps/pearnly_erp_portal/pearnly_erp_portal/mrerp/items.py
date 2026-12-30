"""这张单里还没对到 MR.ERP 物料的行，写成哪一件（12-30 物料身份，与 Express 的 `express.item_codes` 同一个口径、同一份答案）。

- 人答过的（记在「ERP 物料 × 账套」名下；收单题答的按「对方 + 品名」记）、名称与 MR.ERP 里某一件相同的：照用，不问。
- 其余的（网页手录时没认出的叫法）停下问一次：用已有的哪一件，还是新建。原来不问、直接按票面品名在 MR.ERP 新建，同一件货两边各多一件。
- 选项是这家公司从 MR.ERP 同步来的在用物料；存在单据上的题不带选项（几千件），显示、收答案时再取（:func:`with_options`）。
"""
from __future__ import annotations

import frappe

from pearnly_core.express_rules.push import choices as choice_rules, new_item_negallow, question_context
from pearnly_core.mrerp import masters, new_units

from pearnly_erp_portal.mrerp import contracts

NEW = choice_rules.NEW


def _rows(company) -> list:
    from pearnly_erp_portal.masters import access  # 主档归属口径唯一的家

    return frappe.get_all("ERP Product", filters={**access.ledger_filters(company), "ledger": contracts.LEDGER_MRERP, "is_active": 1, "express_stock": 1,  # bounded: 一家公司的物料；只在有没认出的行时读
                                                  "express_code": ["is", "set"]}, fields=["express_code", "product_name"], order_by="product_name asc", limit_page_length=0)


def with_options(company, needed) -> list:
    """「选择物料」题补上选项：新建排第一，其余按名称。"""
    if not any(item.get("kind") == "item" for item in needed):
        return needed
    options = [{"code": NEW, "name": ""}, *({"code": row.express_code, "name": row.product_name} for row in _rows(company))]
    return [{**item, "options": options} if item.get("kind") == "item" else item for item in needed]


def settle(company, book_key, body, observed) -> tuple:
    """回 ``(单据（没编码的行带上答的那件的编码）, 要问的题)``。没读到过物料清单的不问，由导入那一步核（同 `new_units`）。"""
    from pearnly_erp_portal.express import choices, contracts as express_contracts

    product, local = express_contracts.PRODUCT_KEYS

    marks = (observed or {}).get(masters.ITEMS)
    if not isinstance(marks, str) or body.get("direction") not in ("purchase", "sales"):
        return body, []
    known, direction = new_units.known_items(marks), body["direction"]
    party = body.get("party") or {}
    open_ = [item for item in body.get("items") or () if item.get("stock") and not item.get("code") and item.get(local)
             and not item.get(new_units.EXPENSE_LINE) and not new_units.is_known(item.get("name"), known)]
    if not open_ or not _rows(company):   # 一件已有的都没有：只能新建，不拿只有一个选项的题问人
        return body, []
    keys = {id(item): (express_contracts.item_key(item[product]), choice_rules.item_subject(direction, party.get("tax_id"), party.get("name"), str(item["name"]).strip()[:50]))
            for item in open_}
    told = choices.chosen_many(company, "item", [key for pair in keys.values() for key in pair], book_key)
    codes, needed, found = {}, {}, {}
    for item in open_:
        own, face = keys[id(item)]
        value = told.get(own) or told.get(face)
        if value and value != NEW:
            codes = codes or {row.express_code: row.product_name for row in _rows(company)}  # loop-query: 第一次用到时取一次
            value = value if value in codes else ""
        if value == NEW:
            continue
        if value:
            found[id(item)] = value
        else:
            needed.setdefault(own, {"kind": "item", "subject": own, "label": str(item["name"])[:50], "current": "",
                                    new_item_negallow.QUESTION_FLAG: True})   # MR.ERP 的物料没有「允许负库存」这一项
    decided = {}   # 同一叫法的几行定成了不同的几件：导入按品名认物料，对到已有的那几行改用它在 MR.ERP 的名称，不然会并成一件
    for item in body["items"]:
        if item.get("stock"):
            decided.setdefault(choice_rules.item_norm(item.get("name")), set()).add(found.get(id(item)) or item.get("code") or NEW)
    items = [{**item, "code": found[id(item)], **({"name": codes[found[id(item)]]} if len(decided[choice_rules.item_norm(item.get("name"))]) > 1 else {})}
             if id(item) in found else item for item in body["items"]]
    fields = express_contracts.pages(body)[0]["fields"]
    asked = [{**question, "context": question_context.with_why(question["context"], "erp_item")} for question in question_context.with_context(list(needed.values()), fields, direction)]
    return ({**body, "items": items} if found else body), asked


__all__ = ["settle", "with_options"]
