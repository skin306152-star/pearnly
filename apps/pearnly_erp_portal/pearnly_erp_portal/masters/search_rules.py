"""主档按打的字找的规则（纯逻辑，不依赖框架）：选择框（`link_search`）、LINE 选客户 / 供应商（`line_flow`）、收款选客户
（`collection.service.customers`）同一份（11-15 真机：各写各的，有的认税号、有的不认）。

**全部搜索框认哪些字段只在这里定义一次**（用户 12-10：「搜索框条件覆盖完整：所有产品所有功能」；12-12 S1 物料、S2 仓库，
12-14 S3 客户、供应商，12-22 S4 单据、序列号）。闸门 `scripts/check-search-fields.py` 守着：各入口自己写搜索条件就不过。
各入口不再自己写字段名，按查法取用：SQL 片段与 ``get_list`` 的 ``or_filters`` 由 `link_search.text_condition` /
`link_search.or_filters` 生成，已取回的有界小表（库存一览的结存行、一家公司的仓）用 :func:`row_matches`。

``COLUMNS`` 与各 DocType 的 ``search_fields`` 一致（名称列在前），由 `tests/test_master_search_rules.py` 对照 DocType 定义守住。
"""

from pearnly_core.desk import text_search

PRODUCT = "ERP Product"
WAREHOUSE = "ERP Warehouse"
DEPARTMENT = "ERP Department"
# 选择框（`link_search.search`）服务的主档；仓库走原生 Link（DocType ``search_fields``），不在此列
TITLES = {PRODUCT: "product_name", "ERP Customer": "customer_name", "ERP Supplier": "supplier_name"}
TITLE_OF = {**TITLES, WAREHOUSE: "warehouse_name", DEPARTMENT: "department_name"}
# 模糊（包含）认的列；另外记录号 ``name`` 也模糊认（:func:`fields`）
COLUMNS = {
    # 物料：名称、系统编码 P-…、Express 编码、内部编码、条码、二维码内容、特性
    PRODUCT: ("product_name", "code", "express_code", "internal_code", "barcode", "qr_payload", "attribute"),
    # 客户：名称、账本编码、税号、电话（另按数字认，:data:`PHONES`）、简称、分店号、联系人、邮箱（收银台客户框按邮箱找，S3）。
    # 选择框下拉的说明列取名称后的前三列（`link_search.search`），所以账本编码、税号、电话排在前
    "ERP Customer": ("customer_name", "express_code", "tax_id", "contact_phone", "short_name", "branch_no", "contact_person",
                     "contact_email"),
    # 供应商：名称、账本编码、税号、电话、分店号、分店名
    "ERP Supplier": ("supplier_name", "express_code", "tax_id", "phone", "branch_no", "branch_name"),
    # 仓库：名称、手填编号、Express 仓库码（polymer 12-10 仓库名改成「1A01-ลาดพร้าว71」式编号，按编号也要找得到）
    WAREHOUSE: ("warehouse_name", "warehouse_code", "express_code"),
    # 部门：名称、部门码、名称（英文）、简称
    DEPARTMENT: ("department_name", "department_code", "name_alt", "short_name"),
}
# 物料另外认的两样（不在物料表本身）：分类名（分类主档名称，模糊）、售卖单位上的条码（只认完全相同：箱码 / 瓶码扫进来是整串）
PRODUCT_CATEGORY = ("ERP Product Category", "category_name")
PRODUCT_UNIT_BARCODE = ("ERP Product Unit", "barcode")
# 已取回的物料行上补的分类名键（`inventory.stock` 按分类主档补到行上）
CATEGORY_NAME = "category_name"

# 单据（S4 12-22）：每类单据的搜索框认的列，另加记录号 ``name``。记录页、导出、CC 找单据、引导选单据都用 :func:`document_filters`。
# 带点的是客户主档上的列（框架原生的 Link 点号条件）：销售单、收银小票自己没存对方税号 / 编码 / 电话
DOCUMENTS = {
    # 系统单号、票号、Express 单号、供应商名称、税号、摘要
    "Purchase Document": ("system_no", "doc_no", "ledger_docnum", "supplier_name", "supplier_tax_id", "summary"),
    "ERP Sales Document": ("system_no", "ledger_docnum", "buyer_name", "customer.tax_id", "summary", "note"),
    "ERP Sale": ("receipt_no", "customer.customer_name", "customer.express_code", "customer.tax_id", "customer.contact_phone",
                 "note"),
    # 收款记的是账本客户编码，客户税号由 `collection.records` 先按主档查出有收款的客户编码
    "ERP Collection": ("docnum", "customer", "customer_name", "invoice_summary"),
    "ERP Stock Entry": ("doc_no", "ledger_docnum"),
    "ERP Stock Count": ("title", "ledger_docnum"),
    "ERP POS Day Summary": ("ledger_docnum",),
    # 按台记录：主号、副号、末 8 位、颜色（= DocType ``search_fields``）
    "ERP Serial No": ("serial_no", "secondary_no", "serial_tail", "color"),
}
TEXT_MAX = 140


def document_filters(doctype, text):
    """打的字 → 单据列表的 ``or_filters``（``get_list`` / ``get_all``）；没打字回 None。几个词按顺序都要有、``%`` ``_`` 按字面，
    同主档（:func:`pattern`）；税号打了横线、空格也按数字比。几列必须一起进 ``or_filters``（与 ``filters`` 之间是「且」）。"""
    text = " ".join(str(text or "").split())[:TEXT_MAX]
    if not text:
        return None
    like = pattern(text)
    found = [[column, "like", like] for column in ("name", *DOCUMENTS[doctype])]
    digits = tax_digits(text)
    if digits and digits != text:
        found += [[column, "like", f"%{digits}%"] for column in DOCUMENTS[doctype] if column.endswith("tax_id")]
    return found


def every(conditions, word="and") -> list:
    """几个条件 → 一组原生嵌套条件（``[甲, "and", 乙]``）；只有一个就是它自己。"""
    out = []
    for index, item in enumerate(conditions):
        out += [word, item] if index else [item]
    return out[0] if len(out) == 1 else out


def loose_filters(columns, text, extra=None):
    """不论先后那一步的条件：每个词都要出现在任一列。不到两个词没有这一步，回 None。``extra(词)`` 给这个词另外的条件。"""
    found = words(" ".join(str(text or "").split())[:TEXT_MAX])
    if len(found) < 2:
        return None
    return every([every([*([column, "like", f"%{literal(word)}%"] for column in columns), *(extra(word) if extra else ())], "or")
                  for word in found])


def loose_document_filters(doctype, text):
    return loose_filters(("name", *DOCUMENTS[doctype]), text)


def tax_digits(text) -> str:
    """打的字像税号的一段（去掉横线、空格后全是数字，至少 5 位）时回数字串，否则空串。"""
    digits = phone_digits(text)
    return digits if len(digits) >= 5 else ""


def tax_matches(value, text) -> bool:
    """已取回的一个税号是否含打的那一段：两边都只比数字（票面税号本身可能带横线、空格）。打的字不像税号回否。"""
    digits = tax_digits(text)
    return bool(digits) and digits in "".join(ch for ch in str(value or "") if ch.isdigit())


def columns(doctype) -> tuple:
    return COLUMNS[doctype]


def fields(doctype) -> tuple:
    """模糊认的全部列：记录号 + :data:`COLUMNS`。"""
    return ("name", *COLUMNS[doctype])


def ranked(doctype) -> tuple:
    """打分时各栏的先后（`text_search.score` 的第几栏）：编码类在前，其次名称，再是其余；税号、电话、记录号在后。"""
    title, listed = TITLE_OF[doctype], COLUMNS[doctype]
    codes = [column for column in listed if column in CODE_COLUMNS]
    last = [column for column in listed if column in ("tax_id", "phone", "contact_phone")]
    return (*codes, title, *(column for column in listed if column not in (*codes, title, *last)), *last, "name")


CODE_COLUMNS = ("express_code", "code", "internal_code", "barcode", "qr_payload", "warehouse_code", "department_code")


def row_fields(doctype) -> tuple:
    """已取回的行上要比的键（:func:`row_matches`）：物料再加分类名（行上要先补好 :data:`CATEGORY_NAME`）。"""
    return (*fields(doctype), CATEGORY_NAME) if doctype == PRODUCT else fields(doctype)


# 公司（S1 12-22）：记录号、名称、简称、税号、分店号；另认账套目录名、账套键、年度（`masters.company_search` 取）
COMPANY = ("name", "company_name", "short_name", "tax_id", "branch")

# 打几个词怎么算搜到：共用层一条规则（`pearnly_core.desk.text_search`，ERP 与 Cowork 同一份）
PREFIXES, words, literal, pattern, text_matches = (text_search.PREFIXES, text_search.words, text_search.literal, text_search.pattern,
                                                   text_search.text_matches)


def row_matches(row, text, doctype) -> bool:
    """已取回的一行（dict）是否命中打的字（空字恒命中），比 :func:`row_fields` 那几个值。
    售卖单位条码这类不在行上的由调用方另判。"""
    row = row or {}
    return text_search.matches([row.get(field) for field in (*ranked(doctype), *([CATEGORY_NAME] if doctype == PRODUCT else []))], text)


# Express / MR.ERP 账套读回的对方档（不是 ERP 主档：收款按读回的客户表选客户 `collection.service`、待处理 / 代录选账套里的对方
# `express.precheck.search_rows`）行上能比的键：编码、显示名、核心名、税号、分店号、电话。读回行只带这几样（CC 桌面版上报的
# ``customers`` / ``suppliers`` 是 code、name、tax_id、branch，`express.contracts.party` 另有 core、phone），没有的键不比；
# 账套里没有简称、联系人、邮箱，与 ERP 主档有意不同。
LEDGER_PARTY = ("code", "name", "core", "tax_id", "branch", "phone")


def found_in(values, wanted) -> bool:
    return text_search.rank(values, wanted) != text_search.MISS


def ledger_party_values(row) -> list:
    row = row or {}
    return [row.get(key) for key in LEDGER_PARTY]


def ledger_party_matches(row, text) -> bool:
    return text_search.matches(ledger_party_values(row), text)


def ledger_party_hits(rows, text) -> list:
    """账套读回的对方档里搜到的（`text_search.found`）：像的在前。"""
    def dialled(row, word):
        digits, phone = phone_digits(word), phone_digits((row or {}).get("phone") or "")
        return bool(digits and phone and digits in phone)
    return text_search.found(rows, text, ledger_party_values, also=dialled)


def ledger_parties(rows, text) -> list:
    """同上，只要行；没打字原样回。"""
    rows = list(rows)
    return [hit.row for hit in ledger_party_hits(rows, text)] if words(text) else rows


# 电话列：库里有的带横线 / 空格（081-234-5678），有的不带；打的字只要是电话样子，两边都去掉这些再比（11-15 真机：带横线才搜得到）
PHONES = {"ERP Customer": ("contact_phone",), "ERP Supplier": ("phone",)}
PHONE_MARKS = ("-", " ", ".", "(", ")")


def phone_digits(text) -> str:
    """打的字像电话（只有数字与 - 空格 . ( ) +，至少 3 位数字）时回去掉符号的数字串，否则空串。"""
    text = str(text or "").strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) < 3 or any(not (ch.isdigit() or ch in PHONE_MARKS or ch == "+") for ch in text):
        return ""
    return digits


def phone_column(column) -> str:
    """SQL：这一列去掉电话符号后的值（与 :func:`phone_digits` 同一组符号）。"""
    expr = f"ifnull(`{column}`, '')"
    for mark in PHONE_MARKS:
        expr = f"replace({expr}, '{mark}', '')"
    return expr
