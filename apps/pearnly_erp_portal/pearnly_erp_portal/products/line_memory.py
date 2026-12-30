"""采购 / 销售明细「这一行对哪件物料、动不动库存」的预选与记忆（11-06 按行选物料与库存，评估
docs/work/2026-11-06-erp-line-item-stock-choice-评估.md 4.2、15.3）。

- 键：公司 × 共用写账规则的 ``item_subject``（``方向|对方税号或名称|规范品名``，与 ERP Express Choice 的 ``item`` 同一个键，
  `pearnly_core.express_rules.push.choices.item_subject`）。同一个供应商给两家公司供货，一家管库存、一家只记账，所以带公司。
- 套用：顺序见 `line_rules.decide`。只填空着的行，不改人已经选的。记住的物料停用了、或是别家公司 Express 的档，当没记过。
- 记住的物料早被旧版改写成另一件的（`products.rewritten`，D-271）：不照它，交回去让人选。上新版以后记下的才算人答过（记忆的修改时刻），
  提交时可疑的物料没有人选过就不收（:func:`require_picked`），所以记下的都作数。
- 学习：每次提交成功（网页、LINE 卡片打开的页面、修改）按行上**最终**的值覆盖记下；作废不撤销（下次人改了就覆盖）。
- 记忆表只经这里读写（`ERP Line Item Memory`），不开列表、不给前端接口。调用方各自授权（采购 / 销售录入岗位）。
"""
import hashlib
import json

import frappe

from pearnly_core.desk import equal_rows
from pearnly_core.express_rules.push.choices import item_norm, item_subject
from pearnly_erp_portal.products import line_rules, rewritten

MEMORY = "ERP Line Item Memory"
DIRECTIONS = ("purchase", "sales")


def subject(direction, party_tax, party_name, description) -> str:
    return item_subject(direction, party_tax or "", party_name or "", description or "")[:280]


def memory_name(company, key) -> str:
    return hashlib.sha256(json.dumps([company or "", key or ""], ensure_ascii=False).encode()).hexdigest()


def _item_key(description) -> str:
    return item_norm(description)[:140]


def _product(name, company):
    """这件物料在这家公司还能用：启用着、不是别家公司 Express 的档。"""
    if not name:
        return None
    from pearnly_erp_portal.masters import access as master_access

    row = frappe.db.get_value("ERP Product", name, ["name", "is_active", master_access.OWNER, "express_code",
                                                    "express_stock"], as_dict=True)
    if not row or not row.is_active or not master_access.usable(row.get(master_access.OWNER), company):
        return None
    return row


def _successor(product, company, description, ledger) -> str | None:
    """记住的那件换现用账套时停用了（那本里没有它、或单位不同另建了一条）：名称相同的才是同一件。先看 ERP 里在用的唯一一条，没有再看这张票要写的
    那本里有没有（``ledger``，认出的在 ERP 里启用）。早被旧版改写成另一件的、几条分不清的回 None，照旧重新问。"""
    from pearnly_erp_portal.express import book_switch
    from pearnly_erp_portal.masters import access as master_access

    row = frappe.db.get_value("ERP Product", product, ["is_active", "product_name", master_access.OWNER, "express_claimed_from"], as_dict=True)
    if not row or row.is_active or row.get(master_access.OWNER) != company or not str(row.express_claimed_from or "").startswith(book_switch.AWAY) \
            or rewritten.suspects([(description, product)]):
        return None
    found = equal_rows.rows("ERP Product", "product_name", row.product_name, {"is_active": 1, master_access.OWNER: company})
    if found:
        return found[0]["name"] if len(found) == 1 else None
    return (ledger({"description": row.product_name})[0] or {}).get("product") if ledger is not None else None


def _usable(row, company, description="", ledger=None):
    if not row or row.get("item_type") not in (line_rules.GOODS, line_rules.SERVICE):
        return None
    if row.get("product") and not _product(row["product"], company):
        name = _successor(row["product"], company, description, ledger)
        return {"product": name, "item_type": row["item_type"]} if name else None
    if row["item_type"] == line_rules.GOODS and not row.get("product"):
        return None  # 记的是入库却没物料：提交后不会这样，当没记过
    return {"product": row.get("product") or None, "item_type": row["item_type"]}


def remembered(company, direction, party_tax, party_name, description, ledger=None):
    row = frappe.db.get_value(MEMORY, memory_name(company, subject(direction, party_tax, party_name, description)),
                              ["product", "item_type"], as_dict=True)
    return _usable(row, company, description, ledger)


def remembered_warehouse(company, direction, party_tax, party_name, description):
    """这一行记过的仓（同一对方同一品名上次入库 / 出库的仓，评估 12-10 第 15 节）：仓还启用着、是这家公司的才用；没记过回 None。"""
    place = frappe.db.get_value(MEMORY, memory_name(company, subject(direction, party_tax, party_name, description)),
                                "warehouse")
    if not place:
        return None
    row = frappe.db.get_value("ERP Warehouse", place, ["company", "is_active"], as_dict=True)
    return place if row and row.company == company and row.is_active else None


def agreed(company, direction, description, ledger=None):
    """这家公司这个方向下，这个品名在各家对方那里记的结论全都一样才用（一般供应商 / 散客、没记过这家对方时）。"""
    key = _item_key(description)
    if not key:
        return None
    rows = equal_rows.rows(MEMORY, "item_key", key, {"company": company, "direction": direction}, ["product", "item_type"], limit=20)
    found = {(row.product or "", row.item_type or "") for row in rows}
    if len(found) != 1:
        return None
    return _usable(rows[0], company, description, ledger)


def matched(line, company, direction, ledger=None):
    """按条码 / 编码（采购）、品名认出的已有物料 ``({product, express_non_stock} 或 None, 认出几条)``：同提交时的认法。
    ``ledger``：ERP 里认不出时再按本单账套认的回调（`express.book_match.matcher`，认出的在 ERP 认领或补建；同一形状的结果），
    物料层不依赖账本层；没给照旧只认 ERP。"""
    from pearnly_erp_portal.masters.selection import match_product
    from pearnly_erp_portal.products import service

    name = None
    if direction == "purchase":
        for field in ("barcode", "code"):
            if line.get(field):
                name = service.find(field, line[field], company)
                if name:
                    break
    count = 1 if name else 0
    if not name:
        name, count = match_product(str(line.get("description") or "").strip(), company)
    row = _product(name, company)
    if not row:
        if ledger is not None and count <= 1:
            return ledger(line)  # ERP 里几条都像的不再往账套找：照现有选项交人选
        return None, count
    return {"product": row.name, "express_non_stock": bool(row.express_code) and not row.express_stock}, 1


def _kept(line, *, company, direction, party_tax, party_name, ledger=None) -> tuple:
    """这一行记住的 → ``(这家对方的, 各家一致的)``，最多一个有值。"""
    description = str(line.get("description") or "").strip()
    memory = remembered(company, direction, party_tax, party_name, description, ledger) if description else None
    return memory, None if memory else agreed(company, direction, description, ledger)


def _answers(company, direction, doubt, since) -> list:
    """上新版以后记过的（人答过的）里提到 ``doubt`` 那几件的：``[{name, item_key, product}]``。库里比较不论
    泰文声调、也不管品名与物料怎么配对，调用方按原字逐对核。"""
    if not doubt:
        return []
    wanted = {(_item_key(description), product) for description, product in doubt}
    return frappe.get_all(MEMORY, filters={"company": company, "direction": direction, "item_key": ["in", sorted({key for key, _product in wanted})],  # bounded: 一张单上可疑的那几行，各家对方的记忆
                                           "product": ["in", sorted({product for _key, product in wanted})], "modified": [">=", since]},
                          fields=["name", "item_key", "product"], limit_page_length=0)


def namesake(description, company) -> str:
    """ERP 里叫这个名称的那一件（唯一才算），没有回空。只按名称：票面编码可能正好指着被改写的那件。"""
    from pearnly_erp_portal.masters.selection import match_product

    row = _product(match_product(description, company)[0], company)
    return row.name if row else ""


def suggest(line, **how) -> dict:
    """一行的预选，参数见 :func:`suggest_all`。"""
    return suggest_all([line], **how)[0]


def suggest_all(lines, *, company, direction, party_tax="", party_name="", expense=False, typed=False, ledger=None) -> list:
    """整张单逐行预选（`line_rules.decide`），与 ``lines`` 同序；不是行的回 ``None``。``typed``：行上的 ``item_type`` 是人定的（网页提交）；
    否则是识别给的。``ledger``：见 :func:`matched`。记住的物料不作数的行回「没定」，带 ``namesake``：ERP 里叫这个名称的那件（没有是空），问的时候
    推荐它；``was``：记住的那件，照样可以选。"""
    asked = [index for index, line in enumerate(lines) if isinstance(line, dict) and not line.get("product")
             and not (typed and line.get("item_type")) and not line.get(line_rules.NON_CLAIMABLE_VAT)]
    kept = {index: _kept(lines[index], company=company, direction=direction, party_tax=party_tax, party_name=party_name, ledger=ledger) for index in asked}  # loop-query: 按键取，一张单的几行
    name_of = lambda index: str(lines[index].get("description") or "").strip()  # noqa: E731
    pairs = {index: (name_of(index), (memory or consensus)["product"]) for index, (memory, consensus) in kept.items() if memory or consensus}
    doubt, since = rewritten.find(pairs.values())
    answers = _answers(company, direction, doubt, since)
    told, anyone = {(row["name"], row["product"]) for row in answers}, {(row["item_key"], row["product"]) for row in answers}

    def answered(index) -> bool:
        """这家对方自己记的只看这一条；各家一致的，有一家答过就作数。"""
        description, product = pairs[index]
        if kept[index][0]:
            return (memory_name(company, subject(direction, party_tax, party_name, description)), product) in told
        return (_item_key(description), product) in anyone

    results = []
    for index, line in enumerate(lines):
        if not isinstance(line, dict):
            results.append(None)
            continue
        recognised = line.get("item_type") if direction == "purchase" else None
        if index not in kept:
            chosen = {"product": line.get("product"), "item_type": line.get("item_type") if typed else None}
            results.append(line_rules.decide(chosen=chosen, non_claimable=bool(line.get(line_rules.NON_CLAIMABLE_VAT))))
            continue
        memory, consensus = kept[index]
        if pairs.get(index) in doubt and not answered(index):
            results.append({**line_rules.decide(recognised=recognised, expense=expense), "namesake": namesake(name_of(index), company),  # loop-query: 只有可疑的那几行
                            "was": pairs[index][1]})
            continue
        found = None if memory or consensus else matched(line, company, direction, ledger)[0]
        results.append(line_rules.decide(remembered=memory, agreed=consensus, matched=found, recognised=recognised, expense=expense))
    return results


def apply(line, result):
    """把预选写到这一行（只填空着的）：类型、物料（单位换成物料的，同按名认的口径）。"""
    line["item_type"] = result["item_type"]
    if result.get("product") and not line.get("product"):
        from pearnly_erp_portal.masters.selection import own_unit
        from pearnly_erp_portal.products import ticket_units

        line["product"] = result["product"]
        item = frappe.get_doc("ERP Product", result["product"])
        # 行上没写单位、物料的单位也没人写过：留空，不把系统默认的单位抄上来（12-23 D-38）
        blank = not line.get("unit") and ticket_units.unstated(
            {"express_code": item.get("express_code"), "unit": item.unit, "base_unit": item.base_unit})
        line["unit"] = "" if blank else own_unit(item, line.get("unit"))
    return line


def fill(lines, *, company, direction, party_tax="", party_name="", expense=False, typed=False, ledger=None):
    """整张单的行逐行预选并写上；返回每行的预选结果（与 ``lines`` 同序）。``ledger``：见 :func:`matched`。"""
    lines = lines or []
    named = [isinstance(line, dict) and bool(str(line.get("description") or "").strip()) for line in lines]
    found = iter(suggest_all([line for line, ok in zip(lines, named) if ok], company=company, direction=direction, party_tax=party_tax,
                             party_name=party_name, expense=expense, typed=typed, ledger=ledger))
    results = [next(found) if ok else None for ok in named]
    for line, result in zip(lines, results):
        if result:
            apply(line, result)
            if "namesake" in result and result["item_type"] == line_rules.GOODS:   # 只记账的行不带物料也能交
                line[PICK] = 1
    return results


CHOSEN = "item_chosen"   # 提交的行上的记号：物料没定的那一行，人这次在题上、栏里选的就是这件（:func:`require_picked` 用完即去）
PICK = "pick_item"       # 交给网页表单的行上的记号：物料没定，物料栏空着、必须选（不落库）


def require_picked(lines, *documents, company=None, direction="") -> None:
    """提交这一刻的关：物料早被改写成另一件的行，没有 :data:`CHOSEN` 记号就不收，请人选好再交。新版里提交的单因此一定由人选过，写账时不用再核
    （`rewritten.in_old`）。``documents``（「修改」的原单、草稿）是新版里建的，它原来挂着的就是人选过的，照收。"""
    lines = [row for row in lines if isinstance(row, dict)]
    pairs = {(str(row.get("description") or ""), row.get("product")) for row in lines if not row.pop(CHOSEN, None) and row.get("product")}
    doubt, since = rewritten.find(pairs)
    for doc in documents if doubt else ():
        if doc and str(doc.get("creation") or "") >= str(since):
            doubt = doubt - {(str(row.get("description") or ""), row.get("product")) for row in doc.get("lines") or ()}
    if doubt and company:   # 上新版以后这家公司有人就这个叫法选过它（:func:`suggest_all` 据此已不再问）：照收
        told = {(row["item_key"], row["product"]) for row in _answers(company, direction, doubt, since)}
        doubt = {pair for pair in doubt if (_item_key(pair[0]), pair[1]) not in told}
    if doubt or any(row.get(PICK) for row in lines):   # 后一种：没给类型的调用方，行是这里现配的，没有地方问
        frappe.throw(frappe._("Please select an Item"))


def mark_doubtful(doc) -> None:
    """打开来接着改的单（「修改」的原单、草稿）是换上新版以前建的：可疑的行要重新选，网页物料栏空着（:data:`PICK`）。行上的编码、条码也是那
    一件的，一起去掉：留着的话，打字提交又按它认回去。改 ``doc["lines"]``。"""
    doubt = rewritten.in_old(doc)
    for row in doc.get("lines") or ():
        if (str(row.get("description") or ""), row.get("product")) in doubt:
            row.update({PICK: 1, **{key: None for key in ("code", "barcode") if key in row}})


def moved(company, old, new) -> None:
    """``old`` 并进了 ``new``（写成的回执说它们是同一件，`express.code_holders`）：记着它的改指过去。"""
    # overwrite-ok: 写的是并进的那条，不是由读到的值算的
    frappe.db.set_value(MEMORY, {"company": company, "product": old}, "product", new, update_modified=False)


LEARN_SAVEPOINT = "line_memory_learn"


def learn(company, direction, party_tax, party_name, lines, document=None):
    """提交成功后记下每一行最终的选择（同一张单同一品名以最后一行为准）。"""
    if direction not in DIRECTIONS or not company:
        return
    latest = {}
    for row in lines or []:
        description = str(row.get("description") or "").strip()
        item_type = row.get("item_type") or line_rules.GOODS
        if not _item_key(description) or (item_type == line_rules.GOODS and not row.get("product")):
            continue
        latest[subject(direction, party_tax, party_name, description)] = {
            "item_name": description[:140], "item_key": _item_key(description), "product": row.get("product") or None,
            "item_type": item_type, "last_document": document,
            # 这一行进 / 出的仓（入库 / 出库行才有，评估 12-10 第 15 节：同一对方同一品名下回照它预填，纯服务行不记）
            "warehouse": (row.get("warehouse") or None) if item_type == line_rules.GOODS else None}
    for key, values in latest.items():
        name = memory_name(company, key)
        if frappe.db.exists(MEMORY, name):
            frappe.db.set_value(MEMORY, name, values, update_modified=True)
            continue
        # 同一对方同一品名的几张单同时提交（LINE 同一瞬间保存 30 张，11-23 实验栈）：都看到「还没有」、都去插同一个名字，
        # 后到的撞主键。先插；撞上就回到插之前、改成更新（插入等前一个提交后才报重复，此时那一行已在，更新的是它）。
        frappe.db.savepoint(LEARN_SAVEPOINT)
        try:
            frappe.get_doc({"doctype": MEMORY, "company": company, "direction": direction, "subject": key,
                            **values}).insert(ignore_permissions=True)
        except frappe.DuplicateEntryError:
            frappe.db.rollback(save_point=LEARN_SAVEPOINT)
            frappe.db.set_value(MEMORY, name, values, update_modified=True)


__all__ = ["CHOSEN", "PICK", "agreed", "apply", "fill", "learn", "mark_doubtful", "matched", "memory_name", "moved", "namesake", "remembered",
           "remembered_warehouse", "require_picked", "subject", "suggest", "suggest_all"]
