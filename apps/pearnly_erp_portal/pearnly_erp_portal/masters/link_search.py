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

from pearnly_core.desk import text_search
from pearnly_erp_portal.masters import access, company as companies, search_column, search_rules

PAGE_MAX = 50
TITLES = search_rules.TITLES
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
    """主档列表按打的字找 → ``(filters, or_filters)``，字段与规则同 :func:`or_filters`。列表照人选的列排，这里只定出哪些。
    ``read``：调用方自己取数用的函数（按本人权限的 ``get_list`` 还会再过一遍权限）。"""
    # 候选里先套上调用方给的「某列 = 某值」（公司、在用…）：别家的、停用的档不占候选，也不让它们挡住容错那一步
    pairs = filters.items() if isinstance(filters, dict) else [(item[0], item[2]) for item in filters or [] if len(item) == 3 and item[1] == "="]
    within = {column: value for column, value in pairs if isinstance(value, (str, int))}
    return filters, or_filters(doctype, text, within=within, owned=read is not frappe.get_all)


def _category_names(like) -> list:
    category, title = search_rules.PRODUCT_CATEGORY
    return frappe.get_all(category, filters={title: ["like", like]}, pluck="name", limit_page_length=CATEGORY_MAX)


CATEGORY_MAX = 500
RANK_MAX = 500     # 取回来打分的候选最多这么多行；更多时（打的字太短）前面这些照样打分，其余照库里的次序跟在后面
NAMES_MAX = 5000   # 列表页按档名过滤，最多带这么多个


def _hay(doctype) -> str:
    """一行里可搜的几栏统一写法后接成的一串：存好的那一列（`search_column`）；这个站点还没加上时现算。"""
    return f"`{search_column.COLUMN}`" if search_column.ready(doctype) else search_column.expression(doctype)


def _candidates(doctype, where, values, text, order, columns, *, limit=RANK_MAX, typos=False) -> list:
    """库里取候选：每个词（``typos`` 时任一切片）出现在这一行的某一栏，物料另认分类名与售卖单位条码；连着的、开头的先取。
    只会多取不会漏，对不对、谁在前由 `text_search` 定。"""
    query = text_search.Query(text)
    stems = [text_search.squeeze(piece) for piece in query.pieces] if typos else [*query.stems]
    if not stems:
        return []
    values = {**values, **{f"s_{at}": f"%{stem}%" for at, stem in enumerate(stems)}, "whole": f"%{text_search.squeeze(query.joined)}%",
              "code": f"%{query.code}%", "typed": query.text, "take": limit}
    parts = []
    if doctype == search_rules.PRODUCT:  # 分类名：分类主档一家几十个，取回来比
        category, title = search_rules.PRODUCT_CATEGORY
        kinds = frappe.get_all(category, fields=["name", title], limit_page_length=CATEGORY_MAX)
    for at in range(len(stems)):
        part = f"hay like %(s_{at})s"
        if doctype == search_rules.PRODUCT:
            part += f" or `category` in %(cat_{at})s"
            named = [row.name for row in kinds if stems[at] in text_search.squeeze(row[title])]
            values[f"cat_{at}"] = tuple(named) or ("",)
        parts.append(f"({part})")
    matched = f"({(' or ' if typos else ' and ').join(parts)}) or hay like %(code)s"
    if doctype == search_rules.PRODUCT:
        unit, barcode = search_rules.PRODUCT_UNIT_BARCODE
        matched += f" or `name` in (select `parent` from `tab{unit}` where `parenttype` = '{doctype}' and `{barcode}` = %(typed)s)"
    near = " + ".join(f"(hay like %(s_{at})s)" for at in range(len(stems))) if typos else "(hay like %(whole)s)"
    listed = ", ".join(f"`{column}`" for column in dict.fromkeys(("name", *columns)))
    return frappe.db.sql(f"""select {listed} from (select *, {_hay(doctype)} as hay from `tab{doctype}` where {" and ".join(where)}) found
        where {matched} order by {near} desc, (hay like %(code)s) desc, {", ".join(order)} limit %(take)s""", values, as_dict=True)


def _searched_columns(doctype) -> list:
    meta = frappe.get_meta(doctype)
    return [column for column in search_rules.ranked(doctype) if column == "name" or meta.has_field(column)]


def _ranked(doctype, where, values, text, order, columns) -> tuple:
    """按打的字找 → ``(搜到的行（像的在前）, 候选是不是到了上限, {档名: (放宽之前的写法也对得上, 靠容错字)})``。一条都没有才容错字。"""
    searched = _searched_columns(doctype)
    wanted = [*columns, *searched, *(["category"] if doctype == search_rules.PRODUCT else [])]
    named, units = {}, set()

    def cells(row):
        return [row.get(column) for column in searched] + [named.get(row.get("category"))]

    for typos in (False, True):
        taken = _candidates(doctype, where, values, text, order, wanted, typos=typos)  # loop-query: 最多两次，没有零错字的才容错再取一次
        if doctype == search_rules.PRODUCT and taken:
            category, title = search_rules.PRODUCT_CATEGORY
            named = dict(frappe.get_all(category,  # loop-query: 同上
                                        filters={"name": ["in", list({row.category for row in taken if row.category}) or [""]]},
                                        fields=["name", title], as_list=True, limit_page_length=RANK_MAX))
            unit, barcode = search_rules.PRODUCT_UNIT_BARCODE
            units = set(frappe.get_all(unit,  # loop-query: 同上
                                       filters={barcode: " ".join(str(text).split()), "parenttype": doctype}, pluck="parent",
                                       limit_page_length=UNIT_MAX))
        hits = text_search.found(taken, text, cells, also=lambda row, word: _phone_matches(doctype, row, word), typos=typos)
        boxed = [row for row in taken if row.name in units and not any(hit.row is row for hit in hits)]
        if hits or boxed:
            return [*boxed, *(hit.row for hit in hits)], not typos and len(taken) >= RANK_MAX, {**{row.name: (True, False) for row in boxed},
                                                                                 **{hit.row.name: (hit.plain, hit.score[0] > 0) for hit in hits}}
    return [], False, {}


def certain(doctype, name, text) -> bool:
    """只搜到 ``name`` 这一个时能不能替人直接用上：不靠容错字、去声调也对得上（`text_search.only`），或打的就是它的售卖单位条码。"""
    row = frappe.db.get_value(doctype, name, ["name", *(column for column in _searched_columns(doctype) if column != "name")], as_dict=True)
    if not row:
        return False
    hits = text_search.found([row], text, lambda item: [item.get(column) for column in _searched_columns(doctype)],
                             also=lambda item, word: _phone_matches(doctype, item, word))
    if text_search.only(hits):
        return True
    unit, barcode = search_rules.PRODUCT_UNIT_BARCODE
    return doctype == search_rules.PRODUCT and bool(frappe.db.exists(unit, {barcode: " ".join(str(text or "").split()), "parent": name}))


def similar(doctype, names, text) -> bool:
    """按打的字搜出来的这几个档（``names``）是不是都靠容错字才对上：列表接口只回档、不带这一项，要写「名称相近」的地方再按同样可搜的几栏
    （含分类名、售卖单位条码、电话）核一次（12-27 D-141）。"""
    if not names or not text_search.Query(text):
        return False
    product = doctype == search_rules.PRODUCT
    columns = [column for column in _searched_columns(doctype) if column != "name"]
    rows = frappe.get_all(doctype, filters={"name": ["in", list(names)]}, fields=["name", *columns, *(["category"] if product else [])],
                          limit_page_length=len(names))
    named = {}
    if product:
        unit, barcode = search_rules.PRODUCT_UNIT_BARCODE
        if frappe.get_all(unit, filters={barcode: " ".join(str(text).split()), "parenttype": doctype, "parent": ["in", list(names)]}, limit_page_length=1):
            return False
        category, title = search_rules.PRODUCT_CATEGORY
        named = dict(frappe.get_all(category, filters={"name": ["in", list({row.category for row in rows if row.category}) or [""]]},
                                    fields=["name", title], as_list=True, limit_page_length=len(rows) or 1))
    return text_search.similar(text_search.found(rows, text, lambda row: [*(row.get(column) for column in ("name", *columns)), named.get(row.get("category"))],
                                                 also=lambda row, word: _phone_matches(doctype, row, word)))


def _phone_matches(doctype, row, word) -> bool:
    digits = search_rules.phone_digits(word)
    return bool(digits) and any(digits in search_rules.phone_digits(row.get(column)) for column in search_rules.PHONES.get(doctype, ()))


UNIT_MAX = 20


def or_filters(doctype, text, *, within=None, owned=True):
    """打的字 → 列表的 ``or_filters``：按 :data:`text_search` 的规则先在库里找出是哪几个档，再按档名过滤；没打字回 None。
    ``owned``：按公司分的三种主档，范围同列表的权限钩子（`access.master_query`），列表本身仍按本人权限再过一遍；用 ``get_all`` 取数的
    入口范围由它自己的条件定。``within``：再加的「某列 = 某值」。搜到太多（超过 :data:`RANK_MAX`）时不逐行打分，
    照候选条件列出，最多 :data:`NAMES_MAX` 个。"""
    if not text_search.Query(text):
        return None
    meta = frappe.get_meta(doctype)
    where = [f"({owned and doctype in TITLES and access.master_query(doctype) or '1=1'})"]
    values = {}
    for column, value in (within or {}).items():
        if meta.has_field(column):
            where.append(f"`{column}` = %(w_{column})s")
            values[f"w_{column}"] = value
    order = ["`name` asc"]
    rows, full, _plain = _ranked(doctype, where, values, text, order, [])
    if full:
        rows = _candidates(doctype, where, values, text, order, [], limit=NAMES_MAX)
    return [["name", "in", [row.name for row in rows] or [""]]]


def _scope(doctype, company, filters=None, *, ledger_only=False) -> tuple:
    """选择框、LINE 选客户 / 供应商、收款选客户的范围与同分时的次序：``(where 片段, 参数, 排序片段)``。
    范围同权限口径；``ledger_only`` 只要这家的账本档（带账本编码，收款只能挂账本里有的客户）。"""
    title = TITLES[doctype]
    meta = frappe.get_meta(doctype)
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
    values["own"] = company
    # 本公司之后先列有账本编码的（11-15 实验栈复现：本公司随单 / 盘点新建、还没写进账本的物料按名称排在前，第一页 10 条占 9 条，
    # 上千条账本物料挤不进第一页）
    coded = ["(ifnull(`express_code`, '') != '') desc"] if meta.has_field("express_code") else []
    return where, values, [f"(`{access.OWNER}` = %(own)s) desc", *coded, f"`{title}` asc", "`name` asc"]


def _page(doctype, company, text, columns, *, start=0, limit=20, filters=None, ledger_only=False) -> tuple:
    """``(这一页的行, 总数, {档名: (放宽之前的写法也对得上, 靠容错字)})``。没打字照次序列；打了字按像不像排（`text_search`）。"""
    where, values, order = _scope(doctype, company, filters, ledger_only=ledger_only)
    start, limit = max(0, int(start or 0)), max(1, int(limit or 20))
    listed = ", ".join(f"`{column}`" for column in dict.fromkeys(("name", *columns)))
    if not text_search.Query(text):
        rows = frappe.db.sql(f"""select {listed} from `tab{doctype}` where {" and ".join(where)}
            order by {", ".join(order)} limit %(start)s, %(page_len)s""", {**values, "start": start, "page_len": limit}, as_dict=True)
        return rows, None, {}
    hits, full, plain = _ranked(doctype, where, values, text, order, columns)
    if not full:
        return hits[start:start + limit], len(hits), plain
    # 候选到了上限：打过分的在前，其余照库里的次序跟在后面（候选条件只会多取，字太短时才走到这里）
    every = _candidates(doctype, where, values, text, order, columns, limit=NAMES_MAX)
    first = {row.name for row in hits}
    rows = [*hits, *(row for row in every[RANK_MAX:] if row.name not in first)]
    return rows[start:start + limit], len(rows), plain


def rows(doctype, company, text, *, start=0, limit=20, filters=None, ledger_only=False):
    """找一页：``[{name, title, express_code, tax_id, branch_type, branch_no, …, plain}]``（调用方自己判权限；分店两列给 LINE 列表区分
    同名的几条，`integrations.line_flow.party_labels`）。另带全部可搜的列（`search_rules.columns`）；``plain``：不靠容错、去声调也对得上
    （只对上一项能不能直接选上看它，`text_search.only`）。"""
    return _shaped(doctype, *_page(doctype, company, text, _wanted(doctype), start=start, limit=limit, filters=filters,
                                   ledger_only=ledger_only)[::2])


def _wanted(doctype) -> list:
    meta = frappe.get_meta(doctype)
    return [column for column in dict.fromkeys((TITLES[doctype], "express_code", "tax_id", "branch_type", "branch_no",
                                                *search_rules.columns(doctype))) if meta.has_field(column)]


def _shaped(doctype, found, plain) -> list:
    blank = dict.fromkeys(("express_code", "tax_id", "branch_type", "branch_no", *search_rules.columns(doctype)), "")
    return [frappe._dict({**blank, **row, "title": row.get(TITLES[doctype]), "plain": plain.get(row.name, (False,))[0],
                         "similar": plain.get(row.name, (False, False))[1]}) for row in found]


def page(doctype, company, text, *, start=0, limit=20, filters=None, ledger_only=False) -> tuple:
    """同 :func:`rows`，另带总数：``(行, 总数)``。"""
    found, total, plain = _page(doctype, company, text, _wanted(doctype), start=start, limit=limit, filters=filters, ledger_only=ledger_only)
    if total is None:
        where, values, _order = _scope(doctype, company, filters, ledger_only=ledger_only)
        total = int(frappe.db.sql(f"select count(*) from `tab{doctype}` where {' and '.join(where)}", values)[0][0])
    return _shaped(doctype, found, plain), total


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def search(doctype, txt, searchfield, start, page_len, filters):
    if doctype not in TITLES:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if not frappe.has_permission(doctype, "select") and not frappe.has_permission(doctype, "read"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    filters = dict(filters or {})
    company = _company(filters.pop("company", None))
    title, meta = TITLES[doctype], frappe.get_meta(doctype)
    described = [column for column in search_rules.columns(doctype) if column != title and meta.has_field(column)][:3]
    found = _page(doctype, company, txt, [title, *described], start=start, limit=min(int(page_len or 20), PAGE_MAX), filters=filters)[0]
    return [tuple(row.get(column) for column in ("name", title, *(described or [""]))) for row in found]
