"""客户 / 供应商 / 物料选择框的搜索：原生 Link 的 ``get_query`` 服务端查询（公司接入重做第 2 批，2026-11-14）。

11-14 生产只读：testerp CO-00146（同步了 1,079 个启用物料）在物料调整的物料框里不打字只看到手工建的几条——原生链接搜索按
最近修改排、只回一页，本公司账本里的档挤不进去，账本编码又不在搜索字段里。这里照原生查询函数的签名（`frappe.desk.search`
调 ``get_query`` 的 ``query``）按类给三种主档：

- 范围同权限口径（`masters.access.scope_sql`）：本公司的账本档 + 本地档；公司取选择框给的（单据的公司），本人用不了那家时退回当前公司；
- 顺序：本公司的档在前（其中有账本编码的先列），其次本地档，各自按名称；
- 打字按 `search_rules` 那一份字段（各 DocType 的 ``search_fields`` + 记录号，物料另加分类名、单位条码）模糊找，电话不论带不带横线都认，账本编码与条码完全相同的排最前；
- 服务端分页（``start`` / ``page_len``），每页最多 :data:`PAGE_MAX`。

前端在共用的 Link 控件里按类挂上（`public/desk/company-connect.js` 里的 ``p.link_query_wrap``），各页原来给的条件（``is_active`` 等）照带。
"""
import frappe
from frappe import _

from pearnly_erp_portal.masters import access, company as companies, document_search, search_rules

PAGE_MAX = 50
TITLES = search_rules.TITLES
EXACT = ("express_code", "code", "internal_code", "barcode", "qr_payload")  # 打的字与这些码完全相同的排最前（扫码、按编码打；同 `codes.FIELDS`）
FILTERABLE = {"is_active", "party_type", "track_serial", "express_stock", "category"}


def _company(wanted) -> str:
    allowed = companies.allowed_companies(frappe.session.user)
    return wanted if wanted in allowed else companies.active_company()


def text_condition(doctype, text, values, *, prefix="") -> str:
    """打的字 → SQL 条件片段（全部搜索框认的字段同一份，`search_rules`）；没打字回空串。``values`` 里补上 ``like`` / ``text``
    （/ ``phone``）参数；``prefix`` 给列加表名（如 ``"`tabERP Product`."``，多表查询用）。

    物料另认分类名（分类主档名称模糊）与售卖单位上的条码（完全相同），按子查询并进同一个「或」里，范围条件仍由调用方的 where 管。"""
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    meta = frappe.get_meta(doctype)
    values["text"] = text
    ordered = _word_condition(doctype, meta, text, search_rules.pattern(text), "", values, prefix)
    if doctype == search_rules.PRODUCT:
        unit, barcode = search_rules.PRODUCT_UNIT_BARCODE
        ordered.append(f"{prefix}`name` in (select `parent` from `tab{unit}` where `parenttype` = '{doctype}' and `{barcode}` = %(text)s)")
    found = search_rules.words(text)
    loose = [" or ".join(_word_condition(doctype, meta, word, f"%{search_rules.literal(word)}%", f"_{at}", values, prefix))
             for at, word in enumerate(found)] if len(found) > 1 else []
    return "(" + " or ".join([*ordered, *(["(" + " and ".join(f"({part})" for part in loose) + ")"] if loose else [])]) + ")"


def _word_condition(doctype, meta, text, like, suffix, values, prefix) -> list:
    """这一串字出现在哪几列（含电话去掉横线、物料的分类名）的条件；参数名带 ``suffix`` 写进 ``values``。"""
    values["like" + suffix] = like
    parts = [f"{prefix}`{column}` like %(like{suffix})s" for column in search_rules.fields(doctype)
             if column == "name" or meta.has_field(column)]
    phones = [column for column in search_rules.PHONES.get(doctype, ()) if meta.has_field(column)]
    digits = search_rules.phone_digits(text) if phones else ""
    if digits:
        values["phone" + suffix] = f"%{digits}%"
        parts += [f"{search_rules.phone_column(column)} like %(phone{suffix})s" for column in phones]
    if doctype == search_rules.PRODUCT:
        category, title = search_rules.PRODUCT_CATEGORY
        parts.append(f"{prefix}`category` in (select `name` from `tab{category}` where `{title}` like %(like{suffix})s)")
    return parts


def in_order(doctype, text, *, prefix="") -> str:
    """排序片段：几个词按先后出现在同一列的在前（``%(like)s`` 由 :func:`text_condition` 写好）；不到两个词没有，回空串。"""
    if len(search_rules.words(text)) < 2:
        return ""
    meta = frappe.get_meta(doctype)
    return "(" + " or ".join(f"ifnull({prefix}`{column}`, '') like %(like)s" for column in search_rules.fields(doctype)
                             if column == "name" or meta.has_field(column)) + ") desc"


def masters(doctype, filters, text, *, read=None) -> tuple:
    """主档列表按打的字找：默认按本人权限看有没有（列表页）；用 ``get_all`` 取数的入口把它传进来。字段同 :func:`or_filters`，先后规则见 `document_search.searched`。"""
    return document_search.searched(doctype, filters, or_filters(doctype, text), loose_filters(doctype, text), read=read or frappe.get_list)


def loose_filters(doctype, text):
    if len(search_rules.words(text)) < 2:
        return None
    meta = frappe.get_meta(doctype)

    def extra(word):
        digits = search_rules.phone_digits(word) if doctype in search_rules.PHONES else ""
        phoned = _phone_names(doctype, digits) if digits else []
        named = _category_names(search_rules.pattern(word)) if doctype == search_rules.PRODUCT else []
        return [*([["name", "in", phoned]] if phoned else []), *([["category", "in", named]] if named else [])]
    return search_rules.loose_filters([column for column in search_rules.fields(doctype) if column == "name" or meta.has_field(column)],
                                      text, extra)


def _category_names(like) -> list:
    category, title = search_rules.PRODUCT_CATEGORY
    return frappe.get_all(category, filters={title: ["like", like]}, pluck="name", limit_page_length=CATEGORY_MAX)


# ``or_filters`` 路径先查出的分类 / 单位条码 / 电话名单的上限（只用来缩小，不放宽范围）
CATEGORY_MAX = 50
UNIT_MAX = 20
PHONE_MAX = 50


def _phone_names(doctype, digits) -> list:
    """电话去掉横线、空格等后含这串数字的档（客户 / 供应商列表页这类 ``get_list`` 入口用；同 :func:`text_condition` 的电话口径）。
    范围同列表的权限钩子（`access.master_query`：本人当前公司 + 本地档，管理员不限），最多 :data:`PHONE_MAX` 条（短数字命中多时
    名单外的只按原样格式命中）；列表本身仍按本人权限再过一遍。"""
    columns = [column for column in search_rules.PHONES.get(doctype, ()) if frappe.get_meta(doctype).has_field(column)]
    if not columns:
        return []
    scope = access.master_query(doctype) or "1=1"
    matched = " or ".join(f"{search_rules.phone_column(column)} like %(phone)s" for column in columns)
    return frappe.db.sql(f"select `name` from `tab{doctype}` where ({scope}) and ({matched}) order by `name` limit %(limit)s",
                         {"phone": f"%{digits}%", "limit": PHONE_MAX}, pluck=True)


def or_filters(doctype, text):
    """打的字 → ``frappe.get_list`` 的 ``or_filters``（同 :func:`text_condition` 的字段与口径，给按本人权限列的入口用）；
    没打字回 None。物料的分类名、单位条码，客户 / 供应商的电话（不论横线）先各查一次有上限的名单再作 ``in``。"""
    text = " ".join(str(text or "").split())
    if not text:
        return None
    like = search_rules.pattern(text)
    meta = frappe.get_meta(doctype)
    found = [[column, "like", like] for column in search_rules.fields(doctype) if column == "name" or meta.has_field(column)]
    if doctype == search_rules.PRODUCT:
        unit, barcode = search_rules.PRODUCT_UNIT_BARCODE
        named = _category_names(like)
        if named:
            found.append(["category", "in", named])
        parents = frappe.get_all(unit, filters={barcode: text, "parenttype": doctype}, pluck="parent", limit_page_length=UNIT_MAX)
        if parents:
            found.append(["name", "in", sorted(set(parents))])
    digits = search_rules.phone_digits(text) if doctype in search_rules.PHONES else ""
    if digits:
        phoned = _phone_names(doctype, digits)
        if phoned:
            found.append(["name", "in", phoned])
    return found


def _conditions(doctype, company, text, filters=None, *, ledger_only=False):
    """搜索条件（选择框、LINE 选客户 / 供应商、收款选客户同一份）：``(where 片段列表, 参数, 排序片段列表, 名称列, 展示列)``。
    范围同权限口径；``ledger_only`` 只要这家的账本档（带账本编码，收款只能挂账本里有的客户）；打字按 :func:`text_condition`
    （名称、编码、账本编码、条码、税号等，物料另加分类名与单位条码；几个词都要有，顺序对的排在前面），账本编码 / 条码完全相同的排最前。"""
    title = TITLES[doctype]
    meta = frappe.get_meta(doctype)
    searched = [column for column in search_rules.columns(doctype) if meta.has_field(column)]
    if ledger_only:
        where, values = [f"`{access.OWNER}` = %(own)s", "ifnull(`express_code`, '') != ''"], {}
    else:
        scope, values = access.scope_sql(company)
        where = [scope]
    for key, value in (filters or {}).items():
        # 只收「某列 = 某值」（前端 `p.link_query_wrap` 同一份名单）：认不得的条件不丢掉（丢了会放宽范围），直接拒
        if key not in FILTERABLE or not meta.has_field(key) or isinstance(value, (list, dict)):
            frappe.throw(_("Invalid request"))
        where.append(f"`{key}` = %(f_{key})s")
        values[f"f_{key}"] = value
    exact = ""
    matched = text_condition(doctype, text, values)
    if matched:
        where.append(matched)
        exact = " or ".join(f"`{column}` = %(text)s" for column in EXACT if meta.has_field(column))
    values["own"] = company
    # 本公司之后先列有账本编码的（11-15 实验栈复现：本公司随单 / 盘点新建、还没写进账本的物料按名称排在前，第一页 10 条占 9 条，
    # 上千条账本物料挤不进第一页）
    coded = "(ifnull(`express_code`, '') != '') desc" if meta.has_field("express_code") else ""
    order = [f"({exact}) desc" if exact else "", in_order(doctype, text) if matched else "", f"(`{access.OWNER}` = %(own)s) desc", coded, f"`{title}` asc", "`name` asc"]
    return where, values, [part for part in order if part], title, [column for column in searched if column != title][:3]


def rows(doctype, company, text, *, start=0, limit=20, filters=None, ledger_only=False):
    """按 :func:`_conditions` 找一页：``[{name, title, express_code, tax_id, branch_type, branch_no, …}]``（调用方自己判权限；
    分店两列给 LINE 列表区分同名的几条，`integrations.line_flow.party_labels`）。另带全部可搜的列（`search_rules.columns`），
    LINE 按这些列给找出来的几条排序、认整串编号（`integrations.line_flow.match`）。"""
    where, values, order, title, _described = _conditions(doctype, company, text, filters, ledger_only=ledger_only)
    values.update(start=max(0, int(start or 0)), page_len=max(1, int(limit or 20)))
    meta = frappe.get_meta(doctype)
    wanted = dict.fromkeys(("express_code", "tax_id", "branch_type", "branch_no", *search_rules.columns(doctype)))
    extra = ", ".join(f"`{column}`" if meta.has_field(column) else f"'' as `{column}`" for column in wanted)
    return frappe.db.sql(
        f"""select `name`, `{title}` as title, {extra} from `tab{doctype}` where {" and ".join(where)}
            order by {", ".join(order)} limit %(start)s, %(page_len)s""", values, as_dict=True)


def count(doctype, company, text, *, filters=None, ledger_only=False) -> int:
    where, values, _order, _title, _described = _conditions(doctype, company, text, filters, ledger_only=ledger_only)
    return int(frappe.db.sql(f"select count(*) from `tab{doctype}` where {' and '.join(where)}", values)[0][0])


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search(doctype, txt, searchfield, start, page_len, filters):
    if doctype not in TITLES:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if not frappe.has_permission(doctype, "select") and not frappe.has_permission(doctype, "read"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    filters = dict(filters or {})
    company = _company(filters.pop("company", None))
    where, values, order, title, described = _conditions(doctype, company, txt, filters)
    values["start"] = max(0, int(start or 0))
    values["page_len"] = max(1, min(int(page_len or 20), PAGE_MAX))
    return frappe.db.sql(
        f"""select `name`, `{title}`, {", ".join(f"`{column}`" for column in described) or "''"}
            from `tab{doctype}` where {" and ".join(where)}
            order by {", ".join(part for part in order if part)} limit %(start)s, %(page_len)s""",
        values)
