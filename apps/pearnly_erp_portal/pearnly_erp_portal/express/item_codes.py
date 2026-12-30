"""单行上还没有编码的物料，写成这本账套里的哪一件（12-30 物料身份）。

答案跟着那一行的 ERP 物料走，不跟品名走：同一个叫法的两行可以是两件东西，这张票改选成另一件，也不该改掉上一张还没写的单。

- 每条答案记在「ERP 物料 × 账套」名下（:func:`subject`，与出入库单的「选择物料」同一个键）。人答的（题上带 :data:`ALSO`）与写成后电脑回的编码
  （`push.link_products`）都记在这里；编码后来给了别的货的不算（:func:`_still`）。
- 以前只按「对方 + 品名」记的（`choices.item_subject`）照旧认，下面两种不认、重新问：那个编码已记在另一件 ERP 物料名下；答的是「新建」，而这一件在别的
  账套里已经有编码（它不是随单新建的）。
- 同一张单上同一叫法的几行指着不同的 ERP 物料：各定各的，定不了的各出一题，键是物料。
- 定下的那一件库存单位与 ERP 这件不同：ERP 的换算不能用，退回票面的数量、单位（`book_codes.as_printed`），对不上就由写账规则出单位题。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

import frappe

from pearnly_core.desk import equal_rows
from pearnly_core.express_rules.push import book_questions, choices as choice_rules, line_basis, new_item_negallow, pack_lines

from pearnly_erp_portal.express import book_codes, choices, contracts

KEYS = PRODUCT, LOCAL = contracts.PRODUCT_KEYS   # 只在服务端用，准备完即去（:func:`strip`）
ALSO = "also"              # 题上带的键：答案同时记在它们名下（收答案的两处：`api._record`、`precheck.save`）
NEW = choice_rules.NEW

subject = contracts.item_key


def own(name, product) -> dict:
    """跟着行一起交给写账准备的。"""
    product = product or {}
    return {PRODUCT: str(name), **({} if product.get("express_code") or product.get("express_claimed_from") else {LOCAL: 1})} if name else {}


def strip(items) -> None:
    for item in items:
        for key in (*book_codes.KEYS, book_codes.FACTOR, *KEYS):
            item.pop(key, None)


def _still(company, book_key, key, code, item, row, data) -> bool:
    """记下的编码现在还是那一件：这本里没有「删掉这个编码、又给了另一件」的记录（`book_switch.GONE`，那时叫的正是这个名称）。"""
    if book_codes.same_item(item.get(book_codes.NAME), item.get(book_codes.BARCODE), row):
        return True
    from pearnly_erp_portal.express import book_switch

    gone = (((data or {}).get(book_switch.GONE) or {}).get("products") or {}).get(code) or ()
    label = choices.labels_of(company, "item", [key], book_key).get(("item", key)) if gone else ""
    return not any(book_codes.same_name(name, one) for name in gone for one in (label, item.get(book_codes.NAME)))


def settle(company, book_key, data, fields, remembered) -> tuple:
    """回 ``(记住的答案（换成这张单各行自己的）, 要先问的题, {品名键: 物料键})``。改 ``fields["items"]``：分开定的几行直接带上编码。"""
    rows, direction = book_codes.stock_rows(data), fields["direction"]
    party, tax, _branch = choice_rules._party(fields, direction)
    told = dict(remembered.get("item") or {})
    groups = {}
    for item in fields["items"]:
        if item["posting_kind"] != "stock":
            continue
        if item.get("code"):
            _base(item, rows.get(item["code"]), data, company, book_key)  # loop-query: 只有单位对不上的那几行才查
        elif item.get(PRODUCT):
            face = choice_rules.item_subject(direction, tax, party, str(item.get("name") or "").strip()[:50])
            groups.setdefault(face, []).append(item)
    if not groups:
        return remembered, [], {}
    owners = {}   # 编码 → 记在哪几件 ERP 物料名下
    for key, value in told.items():
        if key.startswith("stock|"):
            owners.setdefault(value, set()).add(key)

    def answer(item, face) -> str:
        key = subject(item[PRODUCT])
        value = str(told.get(key) or "").strip()
        if value == NEW or value in rows and _still(company, book_key, key, value, item, rows[value], data):
            return value
        value = str(told.get(face) or "").strip()
        if value and choices.assumed(company, "item", face) == value:   # 这张卡上刚答的
            return value
        if value == NEW:
            return NEW if item.get(LOCAL) else ""
        return value if value in rows and not owners.get(value, set()) - {key} else ""

    needed, keys, ticks = [], {}, dict(remembered.get(new_item_negallow.KIND) or {})
    for face, items in groups.items():
        found = {item[PRODUCT]: answer(item, face) for item in items}
        for item in items:
            row = rows.get(found[item[PRODUCT]]) or book_codes.only_named(data, item.get("name"))
            _base(item, row, data, company, book_key)  # loop-query: 只有单位对不上的那几行才查
            factor = item.get("factor") or item.get(book_codes.FACTOR)
            if not row and factor and not pack_lines.of(item):   # 在这本里新建：按 ERP 的基本单位交（12-23 D-61）
                item.update({**pack_lines.pack(item.get(book_codes.BASE), factor), "factor": factor})
        if len(found) == 1:
            value = next(iter(found.values()))
            told.pop(face, None)
            if value:
                told[face] = value
            keys[face] = subject(items[0][PRODUCT])
            continue
        fresh = False
        for item in items:
            value = found[item[PRODUCT]]
            if value and value != NEW:
                item["code"] = value
            elif not value:
                label = str(item.get("name") or "").strip()[:50]
                needed.append({"kind": "item", "subject": subject(item[PRODUCT]), "label": label, "current": "", "non_stock": False, "expense": False})
            elif item.get(LOCAL) or not item.get(book_codes.NAME):
                fresh = True
                ticks[face] = ticks.get(subject(item[PRODUCT])) or ticks.get(face) or ""   # 「允许负库存」随这一题答的，记在物料名下
            else:   # ERP 里早有的另一件：按它自己的名称建，不和同叫法的那一行并成一件
                item["name"] = item[book_codes.NAME]
                own = choice_rules.item_subject(direction, tax, party, str(item["name"]).strip()[:50])
                told[own], ticks[own] = NEW, ticks.get(subject(item[PRODUCT])) or ""
        told.pop(face, None)
        if fresh:
            told[face] = NEW
    return {**remembered, "item": told, new_item_negallow.KIND: {key: value for key, value in ticks.items() if value}}, list({one["subject"]: one for one in needed}.values()), keys


def _base(item, row, data, company, book_key) -> None:
    if not row:
        return
    if item.get(book_codes.BASE) and not book_codes.same_base(item[book_codes.BASE], row, data):
        book_codes.as_printed(item)
    if item.get("unit") and not item.get("factor") and not book_codes.unit_known({**item, "code": row["code"], line_basis.ASK: 1}, data):
        factor = _known(company, book_key, str(row["code"]).strip(), item, row, data)
        qty = book_questions.times(item.get("qty"), factor) if factor else 0
        if factor and book_questions.storable(contracts.d(factor)):
            item["factor"] = format(contracts.d(factor), "f")
        elif qty and book_questions.storable(qty):   # 换算率 4 位小数放不下（1 个 = 1/24 箱）：换成库存单位的数量交（同 `push._lines`）
            names = contracts.unit_names(data)
            item.update(qty=format(qty, "f"), unit=names.get(str(row.get("unit") or "").strip()) or str(row.get("unit") or ""), converted=True,
                        price=format((contracts.d(item["subtotal"]) / qty).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), "f"))


def _known(company, book_key, code, item, row, data):
    """账本里这件不认票面单位，而 ERP 里代表它的那条（同一个库存单位）认得、或人答过换算：照用，不再问。"""
    from pearnly_erp_portal.masters import access as master_access
    from pearnly_erp_portal.products import ticket_units

    # 换本时停用的也看：在这一本里收过的票答的换算记在它名下
    face, mine = ["name", "product_name", "barcode", "base_unit"], {master_access.OWNER: company}
    own = {"name": ["in", [item[PRODUCT]]]} if item.get(PRODUCT) else None   # 行上挂的那件：按它自己的名称建进账本的，名称可以不同
    rows = [*(frappe.get_all("ERP Product", filters=own, fields=face, limit_page_length=1) if own else ()), *equal_rows.rows("ERP Product", "express_code", code, mine, face), *equal_rows.rows("ERP Product", "product_name", row.get("name"), mine, face)]
    for found in {one["name"]: one for one in rows}.values():  # loop-query: 同一件的一两条
        if found["name"] != item.get(PRODUCT) and not book_codes.same_item(found["product_name"], found["barcode"], row) or not book_codes.same_base(found["base_unit"], row, data):
            continue
        packs = frappe.get_all("ERP Product Unit", filters={"parenttype": "ERP Product", "parent": found["name"]}, fields=["unit_name", "factor_to_base"], limit_page_length=0)  # bounded: 一件物料的包装  # loop-query: 同上
        factor = next((contracts.d(pack.factor_to_base) for pack in packs if book_questions.same_unit(pack.unit_name, item["unit"])), None) \
            or ticket_units.factor_in(company, found["name"], item["unit"], found["base_unit"], book_key)  # loop-query: 同上
        if factor and factor != 1:
            return factor
    return None


def mark(needed, keys) -> list:
    """「选择物料」题带上物料自己的键：答案也记在它名下。"""
    return [{**item, ALSO: [keys[item["subject"]]]} if item["kind"] == "item" and item["subject"] in keys else item for item in needed]


def keep(company, item, value, label, book_key) -> None:
    """答完一题，同时记在 :data:`ALSO` 的键上。"""
    for key in item.get(ALSO) or ():
        choices.remember(company, item["kind"], key, value, label, book=book_key)  # loop-query: 一题最多一个  # overwrite-ok: 人刚答的


def written(company, product, code, label, book_key) -> None:
    """写成了：这件 ERP 物料在这一本里就是这个编码。"""
    if book_key and choices.chosen(company, "item", subject(product), book_key) != code:
        choices.remember(company, "item", subject(product), code, label, book=book_key)  # overwrite-ok: 以电脑真写进去的为准


__all__ = ["ALSO", "KEYS", "LOCAL", "PRODUCT", "keep", "mark", "own", "settle", "strip", "subject", "written"]
