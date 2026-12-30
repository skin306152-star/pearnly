"""Bounded transaction lookups; selecting a master does not grant its management page."""
import frappe
from frappe import _

from pearnly_core.desk import equal_rows, text_search
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_erp_portal.access import guard, rules
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.masters import access as master_access

KINDS = {
    # 物料打字找、按码找的字段不在这里写：打字同全部物料搜索框（`masters.search_rules`），按码同扫码认物料（`products.codes`）
    "product": ("ERP Product", "product_name", ()),
    "supplier": ("ERP Supplier", "supplier_name", ("express_code", "tax_id", "name")),
    "customer": ("ERP Customer", "customer_name", ("express_code", "tax_id", "name")),
}
FIELDS = {
    "product": ("name", "product_name", "code", "internal_code", "express_code", "barcode", "qr_payload", "base_unit", "unit",
                "unit_price", "price_set", "default_cost", "vat_applicable", "category", "attribute",
                "express_stock"),
    "supplier": ("name", "supplier_name", "express_code", "tax_id", "branch_type", "branch_no", "branch_name", "address"),
    "customer": ("name", "customer_name", "express_code", "tax_id", "branch_type", "branch_no", "party_type", "address"),
}


def for_company(rows, company):
    """同名 / 同税号的几条档里这家公司该用的：本公司从 Express 同步来的优先，其次没挂 Express 的；别家公司从 Express
    同步来的不认（那是别家账套的编码，写进本公司账套认不出）。``company`` 没给就不分。"""
    if not company:
        return list(rows)
    own = [row for row in rows if row.get(master_access.OWNER) == company]
    return own or [row for row in rows if not row.get(master_access.OWNER)]


def match_party(kind, name, *, tax_id=None, branch_type=None, branch_no=None, company=None, ambiguous="throw", not_tax=None, day=None):
    """Resolve only an unambiguous active master; a tax identity outranks spelling.

    按税号认出几条（连锁按送货分店在 Express 建了几个档，同税号、分店号常都空）时不挑「名称相同 / 最近用过」的那条（12-14：
    那是猜，生产把一个分店的档套到了别的分店）：照 ``ambiguous`` 报错或回 None，挂哪个 Express 档在写账时按票面记号问、记住。

    ``company``：按 :func:`for_company` 只在这家公司该用的档里认。``ambiguous="none"``：认出几条时不报错、回 None
    （识别后预选用，交给人选）。``not_tax``：按名称认时票面上读到的税号，登记着另一个 13 位税号的档不认。

    按名称认出几条、这一家以前在这张单（``day`` 单据日期）要写的那本账套里答过用哪个的（:func:`_answered`）：照答的，不挑最近用过的（12-27 D-140）。"""
    doctype, title, _codes = KINDS[kind]
    filters = {"is_active": 1}
    if tax_id:
        filters["tax_id"] = str(tax_id).strip()
        if branch_type == "branch":
            filters.update(branch_type="branch", branch_no=str(branch_no or "").strip())
        elif branch_type in ("head", "head_office", "hq"):
            filters["branch_type"] = ["in", ["head", "head_office", "hq"]]  # 客户的总店记作 hq，供应商记作 head_office
    elif name:
        filters[title] = name
    else:
        return None
    rows = frappe.get_all(doctype, filters=filters, fields=["name", master_access.OWNER, title, "tax_id", "express_code"], limit_page_length=50)
    if not tax_id:
        rows = [row for row in rows if text_search.same(row.get(title), name)]  # 库里「等于」不论泰文声调（D-118）
        rows = [row for row in rows if not choice_rules.other_tax(row.get("tax_id"), not_tax)]
    rows = for_company(rows, company)
    if len(rows) > 1 and not tax_id:
        rows = _answered(kind, rows, name, company, day)
        rows = _in_use(kind, rows, name, title, company) if len(rows) > 1 else rows
    if len(rows) > 1:
        if ambiguous == "none":
            return None
        frappe.throw(_("Several matches found for {0}. Please select a record.").format(name or tax_id))
    return rows[0]["name"] if rows else None


def several_by_tax(kind, tax_id, *, company=None) -> bool:
    """这个税号在这家公司该用的档里有没有两条以上（不分分店）：识别后挂档分不出时，不再退回按名称认（名称常一样）。"""
    tax = str(tax_id or "").strip()
    if not tax:
        return False
    doctype, _title, _codes = KINDS[kind]
    base = {"is_active": 1, "tax_id": tax}
    if not company:
        return len(frappe.get_all(doctype, filters=base, pluck="name", limit_page_length=2)) >= 2
    # 同 :func:`for_company`：本公司同步来的有就只看它们，没有才看没挂公司的（在库里按归属分开数，不让别家的行占满上限）
    own = frappe.get_all(doctype, filters={**base, master_access.OWNER: company}, pluck="name", limit_page_length=2)
    if own:
        return len(own) >= 2
    return len(frappe.get_all(doctype, filters={**base, master_access.OWNER: ["is", "not set"]}, pluck="name",
                              limit_page_length=2)) >= 2


def require_pick(kind, tax_id, name=None, company=None) -> None:
    """网页表单提交：同税号几个档（:func:`several_by_tax`）时客户 / 供应商栏必须选一个，不按税号建 / 用不挂码的本地档
    （12-14 用户：分店是主档，每批必选、不预选）。LINE / CC 不走这里：那里按票面记号出题、答案逐张记（`express_rules.push.choices`）。"""
    if tax_id and several_by_tax(kind, tax_id, company=company):
        frappe.throw(_("Several matches found for {0}. Please select a record.").format(name or tax_id))


def unlinked_party(kind, tax_id, *, branch_type=None, branch_no=None):
    """同税号（+ 分店）在 Express 里有几条、分不出用哪条时：ERP 自己先前建过的那条（没挂 Express 编码）接着用，
    不每张单都再建一条；挂哪条 Express 档由写账时在 ERP 里选一次（记住复用）。没有回 None。"""
    doctype, _title, _codes = KINDS[kind]
    filters = {"is_active": 1, "tax_id": str(tax_id or "").strip(), "express_code": ["is", "not set"]}
    if branch_type == "branch":
        filters.update(branch_type="branch", branch_no=str(branch_no or "").strip())
    elif branch_type in ("head", "head_office", "hq"):
        filters["branch_type"] = ["in", ["head", "head_office", "hq"]]
    rows = frappe.get_all(doctype, filters=filters, pluck="name", order_by="creation asc", limit_page_length=1)
    return rows[0] if rows else None


def _answered(kind, rows, name, company, day=None):
    """同名的几条里，这家公司以前在写账时答过用哪个：答的是编码就只留那一条；答「新建」的，已在账本里的那几条就是人否掉的，只留还没挂码的
    （随单新建、还没写成的那条；没有就回空，由提交随单新建）。没答过、答的那条不在了原样交回。"""
    if not company:
        return rows
    from pearnly_erp_portal.express import book_match, choices

    direction = "sales" if kind == "customer" else "purchase"
    value = choices.chosen_many(company, "party", [choice_rules.party_subject(direction, "", "", name)],
                                book_match.answer_key(company, day))
    value = next(iter(value.values()), "")
    if value == choice_rules.NEW:
        return [row for row in rows if not row.get("express_code")]
    return [row for row in rows if value and row.get("express_code") == value] or rows


USED_BY = {"supplier": ("Purchase Document", "supplier"), "customer": ("ERP Sales Document", "customer")}


def plain(text) -> str:
    """比名称用：不分大小写、空格多少。"""
    return " ".join(str(text or "").replace("\xa0", " ").split()).casefold()


def _in_use(kind, rows, name, title, company):
    """同税号同分店有几条档（Express 里常见：旧档改名「ไม่ใช้」留着不删）时取哪条：名称完全相同的；否则这家公司
    最近在单据上用过的那条（在用的）；都分不出就原样交回（交人选）。"""
    same = [row for row in rows if name and plain(row.get(title)) == plain(name)]
    if len(same) == 1:
        return same
    doctype, field = USED_BY[kind]
    filters = {field: ["in", [row["name"] for row in rows]], "status": ["!=", "void"]}
    if company:
        filters["company"] = company
    used = frappe.get_all(doctype, filters=filters, pluck=field, order_by="creation desc", limit_page_length=1)
    return [row for row in rows if row["name"] == used[0]] if used else rows


def units_of(product_doc) -> list:
    """这件商品能用的单位：基本单位、售卖单位、单位表里的（同 `inventory.stock.resolve_factor` 认的），不重复，基本单位在前。"""
    names = (product_doc.base_unit, product_doc.unit, *(row.unit_name for row in getattr(product_doc, "units", None) or []))
    return list(dict.fromkeys(name for name in names if name))


def own_unit(product_doc, unit):
    """按品名自动认出的商品，明细没写单位的用商品的基本单位；同一个单位的另一种写法换成商品的写法。票面写了别的单位的照票面留着，
    由 `inventory.stock.resolve_factor` 按商品单位表核：不换成商品的单位（12-23 D-39：2 打曾被写成 2 个）。"""
    from pearnly_erp_portal.products import ticket_units

    units = units_of(product_doc)
    if unit and unit not in units:
        return ticket_units.spelled(units, unit) or unit
    return unit or product_doc.base_unit or product_doc.unit or unit


def match_product(description, company=None):
    """明细行按品名认商品（没选商品时）：``(商品, 认出几条)``。按 :func:`for_company` 只在这家公司该用的商品里认；
    认出不止一条时商品给 None，调用方按各自口径处理（要人选）。只差泰文声调的是另一件（`equal_rows`），不认。"""
    rows = equal_rows.rows("ERP Product", "product_name", description, {"is_active": 1},
                           ["name", master_access.OWNER, "express_code", "code", "express_stock"])
    rows = for_company(rows, company)
    for prefer in (lambda row: description in (row.get("express_code"), row.get("code")),  # 编码就是品名的那条
                   lambda row: bool(row.get("express_stock"))):                          # 库存品
        if company and len(rows) > 1 and len([row for row in rows if prefer(row)]) == 1:  # 只在这家公司该用的档里挑
            rows = [row for row in rows if prefer(row)]
    return (rows[0]["name"] if len(rows) == 1 else None), len(rows)


MADE_WITH = {"purchase": "Purchase Document", "sales": "ERP Sales Document"}  # 物料来由「随单新建」→ 哪种单


def made_since(company, since="", mine=()) -> list:
    """「新建」要先看的那几件（D-106，12-25：同一批两张票同一个新品名，各建了一件）：``mine`` 是这张单前面几行刚建的；其余是 ``since``（这张票
    收进来的时刻）之后、本公司别的采购 / 销售单随单建的，早的在前。收票以前就有的同名件不在里面：照人选的另建。
    还没挂码的本地件各家公司都看得到，只认本公司的单建的：别家的单建的接着用就成了几家共用，挂不上码，同步又会多一件（D-71）。"""
    fields = ["name", "product_name", "barcode", "unit", "base_unit", master_access.OWNER, "origin", "origin_doctype", "origin_name"]
    rows = frappe.get_all("ERP Product", filters={"name": ["in", list(mine)], "is_active": 1}, fields=fields,
                          order_by="creation asc", limit_page_length=len(mine)) if mine else []
    out = [{**row, "mine": True} for row in rows]
    if not since:
        return out
    found = frappe.get_all("ERP Product", filters={"creation": [">=", since], "origin": ["in", list(MADE_WITH)], "is_active": 1},  # bounded: 收票到提交之间随单新建的
                           fields=fields, order_by="creation asc", limit_page_length=0)
    ours = {}
    for origin, doctype in MADE_WITH.items():
        names = list({row["origin_name"] for row in found if row.get("origin") == origin and row.get("origin_doctype") == doctype and row.get("origin_name")})
        ours[doctype] = set(frappe.get_all(doctype, filters={"name": ["in", names], "company": company or ["is", "not set"]},  # loop-query: 采购、销售各一次
                                           pluck="name", limit_page_length=len(names))) if names else set()
    for row in found:
        owner = row.get(master_access.OWNER)
        if row["name"] not in mine and (owner == company if owner else row.get("origin_name") in ours.get(row.get("origin_doctype"), ())):
            out.append(row)
    return out


def same_new_item(rows, description, barcode="", unit="") -> str | None:
    """:func:`made_since` 里和这一行是同一件的 → 物料名。条码相同，或名称相同（不分大小写、空格；差一个点、横线就是两件）而条码没有不同。
    几件都是时取单位说得通的那件，都说不通取最早那件：单位由调用方问；同一张单上单位不同的也只建一件，第二行问换算（用户 12-30，`ticket_units.new_subject`）。"""
    from pearnly_erp_portal.products import ticket_units

    wanted, barcode, unit = plain(description), str(barcode or "").strip(), str(unit or "").strip()
    other = None
    for row in rows:
        code = str(row.get("barcode") or "").strip()
        if not (code == barcode if code and barcode else bool(wanted) and plain(row.get("product_name")) == wanted):
            continue
        units = [str(row.get(key) or "").strip() for key in ("unit", "base_unit") if row.get(key)]
        if not unit or not units or unit in units or ticket_units.spelled(units, unit):
            return row["name"]
        other = other or row["name"]
    return other


# 明细「单位」格的选项给谁：能看这几类单据的人（同 `api_choices`：只给这一格要的，不等于能看物料管理页）
UNIT_READERS = ("purchase.read", "sales.read", "stock.read", "products.view")


@frappe.whitelist()
def api_units(product):
    """明细「单位」格的选项（12-22）：选了物料只列它自己的单位；别家公司的物料照主档范围拒。"""
    if not any(guard.has(capability) for capability in UNIT_READERS):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    found = frappe.get_all("ERP Product", filters={"name": str(product or "")}, fields=["name", master_access.OWNER], limit_page_length=1)
    if not found or not any(master_access.usable(found[0].get(master_access.OWNER), company) for company in companies.allowed_companies()):
        frappe.throw(_("Not found"), frappe.DoesNotExistError)
    return units_of(frappe.get_doc("ERP Product", found[0]["name"]))


@frappe.whitelist()
def api_choices(kind, context, txt="", scan=False, company=None):
    if context not in ("purchase", "sales") or kind not in KINDS:
        frappe.throw(_("Invalid value"))
    if (kind == "supplier" and context != "purchase") or (kind == "customer" and context != "sales"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    guard.require(context + ".read")
    doctype, title, codes = KINDS[kind]
    text = str(txt or "").strip()[:500]
    exact = scan in (True, 1, "1", "true")
    if exact and not text:
        return []
    if exact and kind == "product":
        from pearnly_erp_portal.products import codes as product_codes

        product_codes.refuse_web_address(text)  # 扫到网址（TIS 认证码等）：提示「这不是商品条码」，不当商品码查
    fields = list(FIELDS[kind])
    if kind == "product" and not guard.cost_visible():
        fields.remove("default_cost")
    filters = {"is_active": 1}
    if kind == "product":
        matches = None  # 打字见下面 `link_search`；按码见 `codes.candidates`
    else:
        # 回车 / 扫码按名称与编码完全相同；打字见下面（全部客户 / 供应商搜索框同一份字段，`link_search`）
        matches = [[field, "=", text] for field in (title, *codes)] if exact and text else None
    # This endpoint intentionally grants only a bounded selection projection, under
    # transaction capability. Generic master CRUD still requires its own module role.
    if not company or company not in companies.allowed_companies():
        # 页面没带或带来的不是本人能用的：按本人当前公司分（主档按公司隔离，服务端判，`masters.access.master_query`）
        try:
            company = companies.active_company()
        except frappe.PermissionError:
            company = None
    if company:
        # 这张单的公司：别家公司从 Express 同步来的档不列（`for_company`），本公司同步来的排前
        fields.append(master_access.OWNER)
        filters[master_access.OWNER] = ["in", [company, ""]]
    from pearnly_erp_portal.masters import link_search

    if company and not exact:
        # 打字找：与选择框、LINE、收款同一份查询（`link_search`：名称、编码、税号、电话不论横线，本公司账本档在前；11-15 真机
        # 采购单供应商框按电话搜不到——这里原来另有一份只认名称 / 编码 / 税号的匹配）
        listed = link_search.rows(doctype, company, text, limit=20, filters={"is_active": 1})
        names, plain = [row.name for row in listed], {row.name for row in listed if row.plain}
        loose = {row.name for row in listed if row.similar}
        found = {row.name: row for row in frappe.get_all(doctype, filters={"name": ["in", names or [""]]}, fields=fields,
                                                         limit_page_length=len(names) or 1)}
        # ``certain``：只有这一项时网页可以替人填上（回车）；靠容错字、去声调才对上的只列出来点。``similar``：靠容错字才对上的
        # （LINE 写「名称相近」，D-141）
        rows = [frappe._dict(found[name], certain=int(name in plain), similar=int(name in loose)) for name in names if name in found]
    elif exact and kind == "product":
        # 回车 / 扫码：同扫码认物料（`codes.candidates`：全部码、售卖单位条码、GTIN 各种写法，完全相同），再加品名完全相同
        from pearnly_erp_portal.products import codes as product_codes

        # 没公司时不按公司分（同以前：全部启用的档），有公司时只认这家 Express 的档和本地档
        rows_of = None if company else (lambda found, columns: frappe.get_all(doctype, filters=found, fields=columns,
                                                                              limit_page_length=20))
        names = [row["name"] for row in product_codes.candidates(text, company, rows_of=rows_of)]
        rows = frappe.get_all(doctype, filters=filters, or_filters=[["name", "in", names or [""]], [title, "=", text]],
                              fields=fields, order_by=f"{title} asc, name asc", limit_page_length=20)
        rows = [row for row in rows if row.name in names or text_search.same(row.get(title), text)]  # 只有一件会直接填上（D-118）
    else:
        if not exact:
            # 没公司时打字找：同全部物料 / 客户 / 供应商搜索框的字段（`link_search.or_filters`，S3 12-14：客户、供应商原来另有一份
            # 只认名称、编码、税号的）
            filters, matches = link_search.masters(doctype, filters, text, read=frappe.get_all)  # 同下面的取数：有录单权限、没有主档权限的人也能选
        rows = frappe.get_all(doctype, filters=filters, or_filters=matches, fields=fields,
                              order_by=f"{title} asc, name asc", limit_page_length=20)
        if not exact and text and len(rows) == 1:
            rows[0]["certain"] = int(link_search.certain(doctype, rows[0]["name"], text))
        if exact:
            rows = [row for row in rows if any(text_search.same(row.get(field), text) for field in (title, *codes))]
    if company:
        rows.sort(key=lambda row: row.get(master_access.OWNER) != company)
    if kind == "product":
        # 「分类 · 特性/颜色」接在品名后面给下拉认货（同名不同色 / 不同尺寸，岳父 11-01）；不进明细的品名快照
        from pearnly_erp_portal.products import categories

        labels = categories.names(row.get("category") for row in rows)
        for row in rows:
            row["spec"] = categories.spec(labels.get(row.get("category")), row.get("attribute"))
    return rows
