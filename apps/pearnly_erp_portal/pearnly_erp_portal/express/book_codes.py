"""ERP 档上的 Express 编码，在要写的这本账套里指的还是不是同一样东西（12-29 D-257）。

ERP 的物料、客户、供应商、仓库各只记一个 Express 编码，按公司存、不分账套。同一家公司连着两本账套（两个年度、分店、同年几本）时，同一个编码在
两本里可以是不同的东西：真机把「ตะไบ TK01」（甲本的 PN00090）录进乙本，成了乙本的 PN00090「ประแจ LV27A」，还显示成功。记住的答案不在这里核：
每条都属于某一本账套，只在那一本里用（`choices`，12-29）。

判法只在这里写一次，写账准备的两条路（采购 / 销售 / 收银日汇总 `prepare`、出入库 / 盘点 / 调拨 `stock_entry`）都在读到账套资料之后先过一遍，
直写与代录同一份：

- 公司名下只有一本账套：什么都不比，照旧。
- 编码在这本里的名称（或条码）对得上 ERP 档的：照用。
- 对不上：旧编码不带；按 ERP 档的名称在这本里找，唯一一个就用它的编码，找不到或有几个就出现成的题让人选（物料、仓库、部门）。
- 对方两边税号都有 13 位的不看名称：相同就是同一家，不同的由写账规则挡（`choices._another_party`，D-139）。

Cowork 的答案按「连接 + 账套」记，票上没有别处带来的编码，不走这里。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

import frappe

from pearnly_core.cc_desktop import books
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_core.express_rules.push import book_questions, common, line_basis, pack_lines, question_context, reuse

from pearnly_erp_portal.express import choices, contracts, facts
from pearnly_erp_portal.masters import access as master_access

# 行、对方上跟着编码一起交来的，只在这里比，不进载荷：ERP 档自己的名称、条码、基本单位，与行上换算之前的数量、单位
NAME, BARCODE, BASE, QTY, UNIT = KEYS = ("code_name", "code_barcode", "code_base", "code_qty", "code_unit")
DOUBT = "code_doubt"   # 这一行挂的 ERP 物料早被旧版改写成另一件，要人定（`prepare.settle_doubts` 用完即去，D-271）
FACE = "code_face"   # 票面原来的品名：这一行的品名已换成 ERP 物料的（:func:`settle_items`），出题时照它找这本里同名的那件（D-290）
FACTOR = "code_factor"   # 作废掉的换算率（按 ERP 那件的库存单位）
WIDTH = 50   # Express 的品名栏只放得下这么多字：只比前面这一段
_MASTERS = {"item": ("ERP Product", "product_name"), "customer": ("ERP Customer", "customer_name"),
            "supplier": ("ERP Supplier", "supplier_name"), "warehouse": ("ERP Warehouse", "warehouse_name"),
            "department": ("ERP Department", "department_name")}


def own(product, qty="", unit="") -> dict:
    """跟着编码一起交给写账准备的（:data:`KEYS`）。``qty``、``unit``：行上原来的（按 ERP 这件物料换算之前）。"""
    product = product or {}
    return {NAME: str(product.get("product_name") or ""), BARCODE: str(product.get("barcode") or ""),
            BASE: str(product.get("base_unit") or product.get("unit") or ""), QTY: str(qty or ""), UNIT: str(unit or "")}


def unread(data, kinds) -> bool:
    """读回的资料里缺其中一张表（旧版 CC 桌面版不读）：核不了编码，不能照旧带着写。读到了、一行都没有的不算。"""
    return any(not isinstance((data or {}).get(kind), list) for kind in kinds)



def books_of(company_row) -> list:
    tax = contracts.tax13((company_row or {}).get("tax_id"))
    return reuse.once(("erp_books", tax, company_row.get("branch")), lambda: books.for_company(tax, company_row.get("branch"))) if tax else []


def several(company_row) -> bool:
    """这家公司名下（税号 + 分店）报来的账套不止一本。"""
    return len({book["key"] for book in books_of(company_row)}) > 1


def item_key(value) -> str:
    return choice_rules.item_norm(common.thai_dbf_safe(str(value or "").strip()[:WIDTH]))   # 账本写不下的字（2×4 的 ×）写进去就没了


def party_key(value) -> str:
    return choice_rules.norm_name(common.thai_dbf_safe(str(value or "")))


def _faces(row, party=False) -> set:
    """这本里这一行的名称（对方的带前缀、不带前缀两种写法都算），归一后的。"""
    if not party:
        return {item_key(row.get("name"))} - {""}
    return {party_key(row.get("name")), party_key(contracts.display_name(row.get("prename"), row.get("name")))} - {""}


def _rows(data, kind) -> dict:
    """``{编码: 那一行}``：读回的整行（带前缀、条码），加上刚写成、还没重读回来的新建档。"""
    def build():
        found = {}
        for row in [*contracts.rows((data or {}).get(kind)), *contracts.rows(facts.reported(data).get("reported_" + kind))]:
            found.setdefault(str(row["code"]).strip(), row)
        return found
    return reuse.derived(data, "book_codes:" + kind, build)


def _named(rows, norm, party=False) -> str:
    """名称对得上的唯一一行的编码；没有、有几行回空串。"""
    found = [code for code, row in rows.items() if norm and norm in _faces(row, party)]
    return found[0] if len(found) == 1 else ""


def same_name(one, other) -> bool:
    return bool(item_key(one)) and item_key(one) == item_key(other)


def same_party_name(one, other) -> bool:
    return bool(party_key(one)) and party_key(one) == party_key(other)


def same_item(name, barcode, row) -> bool:
    """这本里这一行与 ERP 物料（名称、条码）是不是同一件。哪边没有名称就比不出来，算同一件（照旧）。"""
    barcode, here = str(barcode or "").strip(), str(row.get("barcode") or "").strip()
    if barcode and barcode == here:
        return True
    faces = _faces(row)
    return not faces or not item_key(name) or item_key(name) in faces


def same_party(name, tax, row) -> bool:
    """这本里这一行与 ERP 对方档是不是同一家。两边都有 13 位税号的只看税号。"""
    one, two = contracts.tax13(tax), contracts.tax13(row.get("tax_id"))
    if one and two and one.strip("0") and two.strip("0"):
        return one == two
    faces = _faces(row, party=True)
    return not faces or not party_key(name) or party_key(name) in faces


def settle(company_row, book, data, pages, doc) -> tuple:
    """发票类单据（采购 / 销售 / 收银日汇总）的票面：编码换成这本里的（改 ``pages`` 与 ``doc`` 上的部门），:data:`KEYS` 留给 `item_codes.settle`，由它的 ``strip`` 去掉。
    回 ``(停下的原因, 要人选的题)``：缺主档时停下；仓库、部门在这本里没有对应的出题；都好了回 ``("", [])``。"""
    fields, stop, needed = pages[0]["fields"], "", []
    items = fields["items"]
    if several(company_row):
        party = ("suppliers" if fields["direction"] == "purchase" else "customers",) if fields.get("party_code") else ()
        if unread(data, [*(("products",) if any(item.get(NAME) for item in items) else ()), *party,
                         *(("warehouses",) if any(item.get("loccod") for item in items) else ())]):
            stop = contracts.MASTERS_UPDATE
        else:
            printed = [item.get("name") for item in items]
            for item in settle_items(items, data):
                as_printed(item)
            for item, name in zip(items, printed):
                if item.get("name") != name:
                    item[FACE] = name
            settle_party(fields, "seller" if fields["direction"] == "purchase" else "buyer", data)
            moved, needed = settle_warehouses(company_row, book, data, [item.get("loccod") for item in items])
            for item in items:
                item["loccod"] = moved.get(item.get("loccod"), item.get("loccod"))
            asked = settle_department(company_row, book, data, doc)
            needed = [*needed, *asked]
    fields.pop("party_" + NAME, None)
    return stop, needed


def as_printed(item) -> None:
    """换算是按 ERP 那件物料（来自别的一本）做的，这本里单位不同：退回行上原来的数量、单位，由写账规则按这本的单位核。
    单位认不出的哪个入口都要问（`line_basis.ASK`，12-30 D-276）；行上没有单位的不问。"""
    item[line_basis.ASK] = 1
    was = contracts.d(item.get("factor")) or (contracts.d(item.get("qty")) / contracts.d(item[QTY]) if item.get("converted") and contracts.d(item.get(QTY)) else 0)
    if was:
        item[FACTOR] = format(was, "f")   # 在这一本里新建时还用得上（`item_codes.settle`）
    for key in ("factor", "converted", pack_lines.KEY):
        item.pop(key, None)
    qty = contracts.d(item.get(QTY))
    if qty > 0 and item.get(UNIT):
        item.update(qty=format(qty.normalize(), "f"), unit=item[UNIT],
                    price=format((contracts.d(item["subtotal"]) / qty).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), "f"))


def settle_items(lines, data) -> list:
    """明细行上的物料编码换成这本里的（改 ``lines``）。回库存单位与 ERP 那件不同的那几行（换算不能照 ERP 的）。

    - 编码在这本里就是 ERP 那件，或正是单行上写的那件（ERP 档可能已经跟着现用那本改了名）：照用。
    - 否则按 ERP 物料的名称在这本里找，唯一一件就用它。单行上的品名不拿来换成别的编码：人选的是 ERP 那件，票面写法碰巧与另一件同名不算。
    - 找不到或有几件：不带编码，写账规则出「选择物料」题。票面品名正好与这本里另一件同名时，那边会照名认成那一件，所以把品名换成 ERP 物料的；
      别的照票面的，记过的答案还对得上。ERP 里本来就没挂编码的那件同样按它自己的名称核。"""
    rows, units, off = _rows(data, "products"), contracts.unit_names(data), []
    named = reuse.derived(rows, "book_names", lambda: {True: _names(rows, True), False: _names(rows, False)})
    for line in lines:
        given, name = str(line.get("code") or "").strip(), line.get(NAME)
        if not name or not given and not _stock(line):   # 只记账的行不带编码，照票面写
            continue
        code, here = given, rows.get(given) if given else None
        if here is None or not (same_item(name, line.get(BARCODE), here) or item_key(line.get("name")) in _faces(here)):
            found = named[_stock(line)].get(item_key(name)) or []
            line["code"] = code = found[0] if len(found) == 1 else ""
            if not code and item_key(line.get("name")) in named[_stock(line)]:
                line["name"] = name
        # ERP 里本来就没挂编码、这本里也没有的是随单新建：换算是这件物料自己的，照用（12-23 D-61）
        if line.get(BASE) and (given and not code or code and not _same_base(line[BASE], rows[code], units)):
            off.append(line)
    return off


def code_here(company_row, line, data) -> str:
    """单行上挂的那件 ERP 物料在这本里的编码（不改 ``line``）；没有对应的回空串。只有一本的照 ERP 档上的。"""
    line = dict(line)
    if several(company_row) and not unread(data, ("products",)):
        settle_items([line], data)
    return str(line.get("code") or "")


def has(data, code, stock) -> bool:
    """这本里有没有这个编码的库存品（``stock``）/ 非库存品。"""
    row = _rows(data, "products").get(code)
    return row is not None and (str(row.get("kind") or "stock") == "stock") == stock


def stock_rows(data) -> dict:
    """``{编码: 那一行}``，只要库存品。"""
    rows = _rows(data, "products")
    return reuse.derived(rows, "book_stock", lambda: {code: row for code, row in rows.items() if str(row.get("kind") or "stock") == "stock"})


def only_named(data, name) -> dict | None:
    """这本里叫这个名称的唯一一件库存品（写账规则照名认的就是它）。"""
    return stock_rows(data).get(code_named(data, name, True))


def same_base(base, row, data) -> bool:
    return _same_base(base, row, contracts.unit_names(data))


def code_named(data, name, stock) -> str:
    """这本里叫这个名称的唯一一件的编码；没有、有几件回空串。"""
    found = _names(_rows(data, "products"), stock).get(item_key(name)) or []
    return found[0] if len(found) == 1 else ""


def same_as_printed(items, data) -> dict:
    """``{行上此刻的品名（前 50 字，即题上的 label）: 编码}``：品名已换成 ERP 物料的那几行，这本里与票面同名的唯一一件。人在 ERP 里定的是
    另一件，所以不替人认，只在「选择物料」题上排第一、标推荐（D-290，同 `prepare.settle_doubts`）。"""
    found = {str(item.get("name") or "").strip()[:WIDTH]: code_named(data, item[FACE], _stock(item)) for item in items if item.get(FACE)}
    return {label: code for label, code in found.items() if code}


def code_in(company, day, product) -> str:
    """ERP 物料 ``product``（一行：编码、名称、条码、库存单位）在这张单要写的那本账套里的编码；没有对应的回空串。只有一本、还没定写哪本、
    主档没读回的照 ERP 档上的（写账准备会再核）。"""
    from pearnly_erp_portal.express import book_match

    code = str(product.get("express_code") or "").strip()
    row = frappe.db.get_value("ERP Company", company, ["tax_id", "branch"], as_dict=True) if code else None
    book = book_match.book_for(company, day) if row and several(row) else None
    data = book_match.data_of(book) if book else None
    if not data or unread(data, ("products",)):
        return code
    line = {"code": code, "posting_kind": "stock" if product.get("express_stock") else "service", **own(product)}
    settle_items([line], data)
    return line["code"]


def _several_express(company) -> dict | None:
    row = frappe.db.get_value("ERP Company", company, ["tax_id", "branch", "express_enabled", "mrerp_enabled"], as_dict=True) if company else None
    return row if row and row.get("express_enabled") and not row.get("mrerp_enabled") and several(row) else None


def unit_in(company, day, name, session_id="") -> str | None:
    """ERP 物料 ``name`` 在这张单要写的那本 Express 账套里按什么单位记（12-29 D-267）。没有这一件、有几件分不清的回空串：说不准，不能当成和 ERP 一样。
    不用分的回 ``None``：没接 Express、名下只有一本、还没定写哪本、那本没读回过。"""
    from pearnly_erp_portal.express import book_match

    if _several_express(company) is None:
        return None
    book = book_match.book_for(company, day, session_id)
    data = book_match.data_of(book) if book else None
    if not data or unread(data, ("products",)):
        return None
    product = frappe.db.get_value("ERP Product", name, ["product_name", "barcode", "base_unit", "unit", "express_code", "express_stock"], as_dict=True) or {}
    line = {"code": str(product.get("express_code") or "").strip(), "posting_kind": "stock" if product.get("express_stock") else "service", **own(product)}
    settle_items([line], data)
    unit = str((_rows(data, "products").get(line["code"]) or {}).get("unit") or "").strip()
    return contracts.unit_names(data).get(unit) or unit


def _names(rows, stock) -> dict:
    """``{归一后的名称: [编码…]}``，库存品与非库存品分开。"""
    found = {}
    for code, row in rows.items():
        if (str(row.get("kind") or "stock") == "stock") == stock:
            for face in _faces(row):
                found.setdefault(face, []).append(code)
    return found


def _same_base(base, row, units) -> bool:
    here = str(row.get("unit") or "").strip()
    return not base or not here or book_questions.same_unit(base, units.get(here) or here) or book_questions.same_unit(base, here)


def unit_known(line, data) -> bool:
    """行上的单位是这本里这件物料自己的单位（库存单位或包装）。电脑写库存单时认不出单位会按库存单位照数写，所以先在这里核。
    去掉过 ERP 换算的行（`line_basis.ASK`）从严：包装没填倍数、同名几件里有一件对不上的，都不算。"""
    if line.get(line_basis.ASK):
        return _unit_sure(line, data)
    row, units = _rows(data, "products").get(str(line.get("code") or "").strip()) or {}, contracts.unit_names(data)
    unit = str(line.get("unit") or "").strip()
    mine = {str(row.get(key) or "").strip() for key in ("unit", "sale_unit", "purchase_unit")} - {""}
    return not unit or not mine or any(book_questions.same_unit(unit, name) for code in mine for name in (code, units.get(code) or code))


def _unit_sure(line, data) -> bool:
    rows, units, unit = _rows(data, "products"), contracts.unit_names(data), str(line.get("unit") or "").strip()
    code, name = str(line.get("code") or "").strip(), book_questions.norm(common.thai_dbf_safe(str(line.get("name") or "")))
    if line.get("new_ok") and not code:   # 答了「新建」：电脑照名先找，已有同名的就写进那一件；没有才新建，按行上的单位建
        found = [row for row in rows.values() if str(row.get("kind") or "stock") == "stock" and book_questions.norm(row.get("name")) == name]
    else:
        found = [rows.get(one) or {} for one in ([code] if code else _names(rows, True).get(item_key(line.get("name"))) or [""])]
    # 两个单位码可以同名，电脑取单位表里的第一个：包装按那个码比，不按名称比。单位表没报上来的照旧按名称
    resolved = book_questions.resolve_unit({"units": contracts.rows((data or {}).get("units"))}, unit)

    def own(row) -> bool:
        stock = str(row.get("unit") or "").strip()
        packs = {str(row.get(role + "_unit") or "").strip() for role in ("sale", "purchase", "count") if contracts.d(row.get(role + "_factor")) not in (0, 1)}
        return any(book_questions.same_unit(unit, one) for one in (stock, units.get(stock) or stock)) or (
            bool(resolved) and resolved in {stock, *packs} if units else any(book_questions.same_unit(unit, one) for one in packs - {""}))

    # 主档没报这件按什么单位记的（老资料）照旧放行
    return not unit or all(row and (not row.get("unit") or own(row)) for row in found)


def _stock(line) -> bool:
    return line.get("posting_kind", "stock") == "stock"


def settle_party(fields, side, data) -> None:
    """单上挂的对方档的编码换成这本里的（改 ``fields``）；认不出的清空，照票面的税号、名称认。"""
    code, name = str(fields.get("party_code") or "").strip(), fields.pop("party_" + NAME, "")
    rows = _rows(data, "customers" if side == "buyer" else "suppliers")
    if not code or not name or not rows:
        return
    tax, here = fields.get("party_code_tax"), rows.get(code)
    if here is not None and (same_party(name, tax, here) or choice_rules.other_tax(tax, here.get("tax_id"))):
        return   # 税号不同的留给写账规则：说不准的它会出题（D-139）
    found = _named(rows, party_key(name), party=True)
    fields["party_code"] = found if found and not choice_rules.other_tax(tax, rows[found].get("tax_id")) else ""


def settle_warehouses(company_row, book, data, codes) -> tuple:
    """``({ERP 仓库的仓码: 这本里的仓码}, 要人选的题)``。两边都是主仓的算同一个（主仓在各本里叫法常不同）；按名称也找不到的出题，按这本账套记住。"""
    rows, wanted = _rows(data, "warehouses"), sorted({str(code).strip() for code in codes if str(code or "").strip()})
    names = _master_names(company_row["name"], "warehouse", wanted) if wanted else {}
    others = [found for other in books_of(company_row) if other["key"] != book["key"] and (found := facts.load(other["key"]))] if _main(data) in wanted else []

    def same(code, name) -> bool:
        return same_item(name, "", rows[code]) or both_main(others, data, code, name)
    return _settle_codes(company_row, book, rows, names, wanted, choice_rules.LOCATION, same)


def settle_department(company_row, book, data, doc) -> list:
    """单头选的部门换成这本里的（改 ``doc``）；同名的也没有时出题。这本没有部门资料的照旧（写账规则按没选）。"""
    code, rows = str(doc.get("department") or "").strip(), _rows(data, "departments")
    if not code or code == choice_rules.DEPARTMENT_NONE or not rows:
        return []
    moved, needed = _settle_codes(company_row, book, rows, _master_names(company_row["name"], "department", [code]), [code], "department",
                                  lambda one, name: same_item(name, "", rows[one]))
    doc["department"] = moved.get(code, code)
    return needed


def _settle_codes(company_row, book, rows, names, codes, kind, same) -> tuple:
    subjects = {code: f"{book['key']}|{kind}|{code}" for code in codes}
    moved, needed = {}, []
    for code in codes:
        name = names.get(code)
        if not name or code in rows and same(code, name):
            continue
        found = _named(rows, item_key(name)) or choices.chosen(company_row["name"], kind, subjects[code], book["key"])  # loop-query: 一张单上对不上的一两个仓、部门
        moved[code] = found if found in rows else ""
        if not moved[code]:
            needed.append(_question(kind, subjects[code], name, rows))
    return moved, needed


def _question(kind, subject, label, rows) -> dict:
    return {"kind": kind, "subject": subject, "label": label, "current": "", "match": True,
            "context": {"ask": kind, "scope": question_context.BOOK, "why": question_context.MATCH_WHY[kind]},
            "options": [{"code": one, "name": str(row.get("name") or "")} for one, row in rows.items()]}


def ask_warehouse(company_row, book, data, code, taken) -> dict:
    """ERP 仓库 ``code`` 在这本里是哪一个（``taken`` 除外）：答案盖过记住的。"""
    rows = {one: row for one, row in _rows(data, "warehouses").items() if one != taken}
    return _question(choice_rules.LOCATION, f"{book['key']}|{choice_rules.LOCATION}|{code}", _master_names(company_row["name"], "warehouse", [code]).get(code) or code, rows)


def _main(data) -> str:
    return str(((data or {}).get("settings") or {}).get("mainloc") or "").strip()


def both_main(others, data, code, name) -> bool:
    """这个仓码在这本里是主仓，在它原来那本（仓名对得上的别的一本）里也是主仓；别的几本都没读回、核不了时，主仓对主仓照用。"""
    return _main(data) == code and (not others or any(
        _main(found) == code and same_item(name, "", _rows(found, "warehouses").get(code) or {}) for found in others))


def _master_names(company, kind, codes) -> dict:
    """ERP 里这家公司挂着这几个编码的档叫什么 ``{编码: 名称}``。"""
    doctype, title = _MASTERS[kind]
    owner = "company" if kind in ("warehouse", "department") else master_access.OWNER
    wanted = sorted(codes)
    rows = frappe.get_all(doctype, filters={owner: company, "express_code": ["in", wanted]}, fields=["express_code", title],  # bounded: 一张单上的、或记住的几个编码
                          order_by="creation asc", limit_page_length=0) if wanted else []
    found = {}
    for row in rows:
        found.setdefault(str(row.express_code), str(row.get(title) or ""))
    return found


__all__ = ["ask_warehouse", "books_of", "both_main", "item_key", "party_key", "KEYS", "NAME", "WIDTH", "DOUBT", "as_printed", "only_named", "same_as_printed", "same_base", "stock_rows", "code_here", "code_in", "code_named", "has", "unit_known", "unit_in", "unread", "own", "settle", "settle_department", "same_item", "same_name", "same_party_name", "same_party", "settle_items", "settle_party", "settle_warehouses", "several"]
