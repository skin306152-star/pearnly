"""商品主数据的服务端实现。

取数一律走 `frappe.get_list`（跟随角色权限），成本按岗位遮蔽后再返回；停用是软删除。
"""

import frappe
from frappe import _

from pearnly_core import browser_text
from pearnly_core.desk import equal_rows, list_filters
from pearnly_core.transaction import keyed
from pearnly_erp_portal.access import guard, listing, rules
from pearnly_erp_portal.products import categories, codes, contracts, photos, workbook
from pearnly_erp_portal.products import stock_card as cards

DOCTYPE = "ERP Product"
UNIT_DOCTYPE = "ERP Product Unit"

NAME_REQUIRED = "A product needs a name"
# 导入的错误提示（用户可见，走语言包）。
IMPORT_NO_FILE = "Choose a file to import"
IMPORT_BAD_FILE = "That file could not be read; please use the template"
IMPORT_NOT_NUMBER = "The value is not a number"
IMPORT_NEGATIVE = "The value must be zero or more"
IMPORT_ERRORS = {
    "empty_file": "That file has no rows",
    "not_a_workbook": "That file is not an Excel workbook",
    "missing_name_column": "The sheet needs a product name column",
}
IMPORT_INLINE_ROWS = 200  # 不超过这么多行当场进（一段成批写），更多的排后台；只决定在哪儿进，不限制能传多少行
# 模板文件名用户会看到（下载存盘时）。
TEMPLATE_FILE = "products-import-template.xlsx"
# 逐行校验的 token → 用户看得懂的提示（解析层是纯规则层，不翻文案，只报 token）。
ROW_ERRORS = {
    "not_a_number": IMPORT_NOT_NUMBER,
    "negative_or_invalid": IMPORT_NEGATIVE,
    "name_required": NAME_REQUIRED,
}
CODE_EXISTS = "This product code already exists"
BARCODE_EXISTS = "This barcode already exists"
INTERNAL_CODE_EXISTS = "This internal code already exists"
CODE_LOCKED = "The product code cannot be changed"
NOT_FOUND = "Product not found"
INVALID_VALUE = "Invalid value"

# 列表与详情一起用的字段：与旧线上 `services/sales/products.py::_COLS` 同一份，
# 一个不多一个不少。我们的 `price_set` / `cost_set` 是"设过没有"的标记 ——
# Frappe 的 Currency 列存不下 NULL，旧线上靠可空列区分的"没设价 / 真的 ฿0"，
# 在这里只能靠标记还原。
LIST_FIELDS = (
    "name", "product_name", "code", "barcode", "qr_payload",
    "unit", "base_unit", "category", "attribute", "unit_price", "price_set", "cost_set",
    "vat_applicable", "is_active", "min_stock", "default_cost", "image_url", "stock_card",
    "express_code", "internal_code", "track_serial", "serial_kind", "origin", "origin_name",
)

# 扫码当场查重查的是这几列（扫码枪扫出来的就是条码/编码/二维码内容）。
LOOKUP_FIELDS = contracts.LOOKUP_FIELDS
# 打字搜物料认的字段只在 `masters.search_rules` 定义一次（名称、全部码、特性、记录号、分类名、单位条码），这里不另写


def _mask(rows):
    visible = guard.cost_visible()
    records = [rows] if isinstance(rows, dict) else rows
    names = [row.get("name") for row in records if row.get("name")]
    # Only supplement records already admitted by the product lookup above.
    costs = {row.name: row for row in frappe.get_all(DOCTYPE,
        filters={"name": ["in", names]}, fields=["name", "default_cost", "cost_set"])} if visible and names else {}
    def masked(row):
        # Native field permissions omit restricted fields; keep the product API's null contract.
        data = {field: None for field in contracts.COST_FIELDS}
        data.update(row)
        data.update(costs.get(row.get("name")) or {})
        return contracts.mask_costs(data, visible)
    if isinstance(rows, dict):
        return masked(rows)
    return [masked(row) for row in rows]


def _labelled(rows):
    """分类存的是分类单号：带上名称（``category_name``）给页面显示、给打印与导出用。"""
    records = [rows] if isinstance(rows, dict) else rows
    labels = categories.names(row.get("category") for row in records)
    for row in records:
        row["category_name"] = labels.get(row.get("category")) or ""
    return rows


def _optional(value):
    try:
        return contracts.decimal_or_none(value)
    except ValueError:
        frappe.throw(_(INVALID_VALUE))


def _cost_fields(value) -> dict:
    """参考成本与"是否设过"一起写。与 `_price_fields` 同一个理由：
    Currency 列存不下 NULL，0 既是"真的免费"也是"没设过"，收银/毛利那边要能分辨。"""
    cost = _optional(value)
    return {"default_cost": cost or 0, "cost_set": 1 if cost is not None else 0}


def _price_fields(value) -> dict:
    """价格与"是否设过价"必须一起写。

    Frappe 的 Currency 列不能存 NULL，所以"没设价"和"真的 ฿0"在库里是同一个数字。
    旧线上这点被当成事故处理过（扫码就地建品建出来的商品全部 ฿0 可售），所以这里
    用一个显式标记把两者区分开，收银台的零元闸读它而不是猜数字。
    """
    price = _optional(value)
    return {"unit_price": price or 0, "price_set": 1 if price is not None else 0}


def _text(value, limit):
    try:
        return contracts.clean_text(value, limit)
    except ValueError:
        frappe.throw(_(INVALID_VALUE))


def taken(field: str, value, *, owner: str | None = None, exclude: str | None = None) -> str | None:
    """编码 / 条码在「看得到它的那家公司」范围内被哪件商品占着（2026-10-24 起不再全租户唯一）：一个租户挂几家公司，
    各家从自己的 Express 同步商品（`express_company`），同一个国际条码在两家各有一件是常事。``owner`` 是这件商品所属的
    公司（Express 同步来的）：本公司的档 + ERP 本地档里不能重；本地档（``owner`` 空）各家公司都看得到，全租户不能重。
    按库的排序规则比（泰文声调符号、大小写、尾随空格按库认作一样）。"""
    if field not in (*contracts.UNIQUE_FIELDS, "express_code") or not value:
        return None
    sql = f"select name from `tab{DOCTYPE}` where `{field}` = %s"
    params = [value]
    if exclude:
        sql += " and name != %s"
        params.append(exclude)
    if owner:
        sql += " and ifnull(express_company, '') in ('', %s)"
        params.append(owner)
    found = frappe.db.sql(sql + " limit 1", params)
    return found[0][0] if found else None


def find(field: str, value, company: str | None = None) -> str | None:
    """按编码 / 条码认商品：只认这家公司的 Express 档与本地档（别家公司同码的不认），本公司的先。"""
    if field not in contracts.UNIQUE_FIELDS or not value:
        return None
    if not company:
        return equal_rows.first(DOCTYPE, field, value, {"express_company": ["is", "not set"]})
    found = frappe.db.sql(f"""select name from `tab{DOCTYPE}` where {equal_rows.sql(f"`{field}`")}
        and ifnull(express_company, '') in ('', %s) order by ifnull(express_company, '') = '' limit 1""", (value, value, company))
    return found[0][0] if found else None


def _assert_unique(code, barcode, *, exclude: str | None = None, owner: str | None = None, internal=None,
                   qr=None, company: str | None = None) -> None:
    """扫码认商品的码共用一个命名空间（`products.codes`，主会话 10-26）：系统编码 / 内部编码 / 条码 / 二维码内容在看得到这件
    商品的范围里，不能与别件商品的任何一种码撞（含 Express 编码、售卖单位条码）；撞了报出是哪件商品的哪种码。
    本地档的条码、二维码内容是货上印的，几家公司卖同一件货就是同一个码：别家公司从账本同步来的物料占着不算撞（D-299）。``company``：哪家公司
    在用，没给是本人的当前公司。编码、内部编码是自己编的，照旧全租户不重（内部编码在库里就是唯一的）。"""
    for value in (code, internal):
        if value:
            codes.assert_free(value, owner=owner, exclude=exclude)  # loop-query: 一件物料至多两个码
    if not owner and not company and (barcode or qr):
        company = codes.active_company()
    for value in (barcode, qr):
        if value:
            codes.assert_free(value, owner=owner, exclude=exclude, company=None if owner else company)  # loop-query: 同上


def store(doc, save, *, owner=None) -> None:
    """存这件商品；别人同一刻先用了同一个编码 / 内部编码（核的时候还没有）：照「已被占用」报，不露数据库原文。"""
    if not keyed.taken(save):
        return
    for value in (doc.code, doc.internal_code):
        if value:
            codes.assert_free(value, owner=owner, exclude=doc.name, lock=True)  # loop-query: 至多两个码，只在撞了唯一键时
    frappe.throw(_(codes.TAKEN))


def _internal(value):
    return _text(value, contracts.MAX_INTERNAL_CODE) or None


def _get(name: str):
    from pearnly_erp_portal.masters import access as master_access

    if not name or not frappe.db.exists(DOCTYPE, name):
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    return master_access.require_master(frappe.get_doc(DOCTYPE, name))


CODE_COUNTER = "pearnly-product-code"  # 物料自动编码的自用计数器（`tabSeries` 一行，12-02）


def highest_code() -> int:
    """已有系统编码里最大的号（全租户；没有是 0）。在库里算，不把几万个编码取回来再比（01-02：导入时每建一件取一遍，越往后越慢）。
    只数 ``P-`` 加数字的（同 `contracts.code_number`，分大小写）；超过 15 位的不是发出来的号。"""
    found = frappe.db.sql(f"""select max(cast(substring(`code`, {len(contracts.CODE_PREFIX) + 1}) as unsigned)) from `tab{DOCTYPE}`
        where `code` like %s and `code` regexp %s""", (f"{contracts.CODE_PREFIX}%", f"(?-i)^{contracts.CODE_PREFIX}[0-9]{{1,15}}$"))
    return int(found[0][0] or 0) if found else 0


def _allocate_code(take=True) -> str:
    """发下一个商品编码（旧线上 ERP 门户里编码是只读的，新平台同样不让手输）。

    发号看全租户（本地档各家公司都看得到）；建档前 `_assert_unique` 再核一次。``take``：真发号——在自用计数器上独立短连接加一并提交
    （`express.bulk.counter_aside`，第一次从已有的最大号接上），多人同时新建不会拿到同一个号（以前取最大值 +1，10 人同时新建偶尔撞
    唯一约束报错，12-02 取号压测）；新建失败只留空号。``take=False`` 只读预览，不占号。
    """
    from pearnly_erp_portal.express import bulk

    candidate = contracts.code_of(highest_code() + 1)
    if not take:
        # 预览照计数器（失败留下的空号会让计数器跑在已有最大号前面）：只读、不加锁、不占号
        row = frappe.db.sql("select `current` from `tabSeries` where `name` = %s", (CODE_COUNTER,))
        if row and int(row[0][0] or 0) >= contracts.code_number(candidate):
            candidate = contracts.code_of(int(row[0][0]) + 1)
    # 号被别件商品的其他码占着（比如有人把内部编码填成了下一个 P- 号）就往后跳，码的命名空间不撞（`products.codes`）
    for _attempt in range(100):
        if take:
            number = bulk.counter_aside(CODE_COUNTER, floor=contracts.code_number(candidate) - 1)
            if number is not None:
                candidate = contracts.code_of(number)
        # 发号多半一次就空着；被占（手工录进内部编码、旧数据）才往后试，最多 100 次
        if not codes.holders(candidate) and not frappe.db.exists(DOCTYPE, {"code": candidate}):  # loop-query: 见上
            break
        candidate = contracts.code_of(contracts.code_number(candidate) + 1)
    return candidate


def next_code_preview() -> dict:
    """下一个商品编码的**只读预览**（不占号）。

    用户 2026-09-22 口径：编码由系统发、不给手输，但填表时要看得见 —— 与入库/出库表单
    显示"当前要发的单据号"同一个道理（旧系统也是把号填进只读输入框）。真正的编码在
    入库那一刻才定，所以这里只是预览、不写任何东西。
    """
    guard.require("products.view")
    return {"code": _allocate_code(take=False)}


def standard_fields(*, unit=None, unit_price=None, vat_applicable=True, image_url=None, min_stock=None, default_cost=None,
                    base_unit=None, category=None, attribute=None, serial_kind=None) -> dict:
    """新建物料弹窗（`products.js` 的 `product_fields`）里除品名与各种码以外的那几格 → 落库的列。商品页建档与盘点里
    就地新建（盘点的 `create_product_here`）同用这一份，两边收的字段与校验一致。"""
    unit = _text(unit, contracts.MAX_UNIT)
    return {
        "unit": unit,
        **_price_fields(unit_price),
        "vat_applicable": 1 if vat_applicable in (True, 1, "1", "true") else 0,
        "image_url": _text(image_url, contracts.MAX_IMAGE_URL),
        "min_stock": _optional(min_stock),
        **_cost_fields(default_cost),
        # 库存单位留空 = 跟售卖单位一样（旧线上 ERP 建品就是这么补的）。
        "base_unit": _text(base_unit, contracts.MAX_BASE_UNIT) or unit,
        # 分类是主档（`products.categories`，岳父 11-01）：给了就要是现有分类；特性/颜色是一格自由文本
        "category": categories.require(category),
        "attribute": _text(attribute, contracts.MAX_ATTRIBUTE),
        # 按台管理的号码种类（车 / 其他）；开不开按台走 `inventory.serials.turn_on`（有库存要先按台期初登记）
        "serial_kind": serial_kind if serial_kind in ("vehicle", "device") else "vehicle",
    }


def new_record(*, product_name, code=None, barcode=None, qr_payload=None, internal_code=None, origin=None, **standard) -> dict:
    """新建一件要落库的字段（校验过；``code`` 空着 = 还没发号，码占没占也还没查）。逐件建与成批导入（`products.batch`）同用这一份。"""
    try:
        product_name = contracts.require_name(product_name)
    except ValueError:
        frappe.throw(_(NAME_REQUIRED))
    return {
        "product_name": product_name,
        # 编码留空就发一个（导入的表里带码时照收）—— 与旧线上 ERP 门户的 `prepare()` 同一条规则。
        "code": _text(code, contracts.MAX_CODE),
        "internal_code": _internal(internal_code),
        "barcode": _text(barcode, contracts.MAX_BARCODE),
        "qr_payload": _text(qr_payload, contracts.MAX_QR),
        **standard_fields(**standard),
        "is_active": 1,
        # 来由：手建 / 导入（盘点新建、采购 / 销售自动建、Express 同步各在自己那条路上写）
        "origin": "import" if origin == "import" else "manual",
    }


def create_product(*, product_name, code=None, barcode=None, unit=None, unit_price=None,
                   vat_applicable=True, image_url=None, min_stock=None, default_cost=None,
                   qr_payload=None, base_unit=None,
                   category=None, attribute=None,
                   internal_code=None, serial_kind=None, opening=None, origin=None, stock_card=None):
    """建一件商品。``opening``（可选，多仓闭环 P1 G1）：建好顺手放期初 ``[{warehouse, qty, unit_cost}]``，与商品
    同一个事务写（复用期初服务 `opening_batch`，同一套「每个位置只初始化一次」的规矩）；任何一行不成整件商品都不建。
    接了 Express 的公司期初读 Express，不在这里录（期初服务照样拒）。

    只有 ``products.create``（录采购 / 销售的人在单据里就地新建，12-10 走查 O2）：只建这一件，不放期初；看不到成本的不收参考成本
    （同盘点里就地建物料的口径）。"""
    if not guard.has("products.manage"):
        guard.require("products.create")
        if opening:
            frappe.throw(_("Not permitted"), frappe.PermissionError)
        if not guard.cost_visible():
            default_cost = None
    opening = _opening_rows(opening)
    values = new_record(
        product_name=product_name, code=code, barcode=barcode, unit=unit, unit_price=unit_price, vat_applicable=vat_applicable,
        image_url=image_url, min_stock=min_stock, default_cost=default_cost, qr_payload=qr_payload, base_unit=base_unit, category=category,
        attribute=attribute, internal_code=internal_code, serial_kind=serial_kind, origin=origin)
    values["code"] = values["code"] or _allocate_code()
    _assert_unique(values["code"], values["barcode"], internal=values["internal_code"], qr=values["qr_payload"])

    doc = frappe.get_doc({"doctype": DOCTYPE, **values})
    store(doc, doc.insert)
    photos.attach(doc.name, doc.image_url)
    cards.start(doc.name, stock_card)
    if opening:
        from pearnly_erp_portal.inventory import opening_batch

        opening_batch.require_batch_access()
        for warehouse, rows in opening.items():
            opening_batch.with_product(doc.name, warehouse=warehouse, rows=rows)
    frappe.db.commit()
    return {"name": doc.name}


def _opening_rows(value) -> dict:
    """建商品时的期初网格 → ``{仓: [{qty, unit_cost}]}``（空行不算；数量 / 成本的校验交给期初服务）。"""
    if isinstance(value, str):
        value = frappe.parse_json(value) if value.strip() else []
    out = {}
    for row in value or []:
        if not isinstance(row, dict) or str(row.get("qty") or "").strip() in ("", "0"):
            continue
        warehouse = _text(row.get("warehouse"), 140)
        if not warehouse:
            frappe.throw(_("Pick a warehouse"))
        out.setdefault(warehouse, []).append({"qty": row.get("qty"), "unit_cost": row.get("unit_cost")})
    return out


def _filters(search=None, include_inactive=False, is_active=None, conditions=None):
    """列表与计数共用的一份筛选，避免两处各写一遍导致"总数与实际不符"。

    名称、**物料号**、条码、二维码都要能搜到：扫码后就地找品是收银台的主路径
    （官方 POS 那一格的提示就是"按物料号，序列号，批号搜索"）。物料号是我们自动发的
    `P-#####`，很多商品根本没有条码，只按条码搜等于扫自家货架号都找不到。

    这几样必须一起进 `or_filters`：框架把 `filters` 与 `or_filters` 之间按 AND 组合，
    只把条码放进 or 会让"搜名称"变成"名称与条码同时包含"，等于搜不到 —— 实测过。
    """
    # 原生筛选里「等于」以外的条件（页面 products.js 的上架 / 停用）；给了就不再默认只看上架
    filters: list = list_filters.conditions(conditions, {"is_active": "is_active"})
    if is_active is not None and str(is_active) != "":
        # 原生筛选直接给了"上架 / 停用"这一条就照它来（用户 2026-09-23 把自研的那个
        # "显示已停用"勾选换成了官方原生筛选条件）。
        filters.append(["is_active", "=", 1 if int(is_active) else 0])
    elif not include_inactive and not filters:
        filters.append(["is_active", "=", 1])
    # 物料列表、收银台、CC「物料」、代录卡片、物料引导同一份（`link_search.masters`：字段在 `search_rules`）
    from pearnly_erp_portal.masters import link_search

    return link_search.masters(DOCTYPE, filters, search)


# 列头排序白名单（前端列名 → 真正能排的库字段）。`order_by` 是拼进 SQL 的，
# 只认这几项；别的字段回落到默认顺序（见 `listing.order_by`）。
SORT_FIELDS = {
    "product_name": "product_name",
    "code": "code",
    "internal_code": "internal_code",
    "barcode": "barcode",
    "attribute": "attribute",
    "unit": "unit",
    "unit_price": "unit_price",
    "default_cost": "default_cost",
    "is_active": "is_active",
}


def list_products(*, search=None, include_inactive=False, is_active=None, limit=50, start=0,
                  sort_by=None, sort_order=None, conditions=None):
    guard.require("products.view")
    filters, or_filters = _filters(search, include_inactive, is_active, conditions)
    rows = _mask(frappe.get_list(
        DOCTYPE, filters=filters, or_filters=or_filters, fields=list(LIST_FIELDS),
        order_by=listing.order_by(sort_by, sort_order, SORT_FIELDS, "modified desc"),
        limit_start=int(start), limit_page_length=int(limit),
    ))
    return _labelled(rows)


def find_product(value, exclude=None):
    """扫到一个码，先看它已经属于谁 —— 撞码**当场**说，别等填完表保存才报错。

    查系统编码、内部编码、Express 编码、条码、二维码内容和售卖单位上的条码（`products.codes`，跟着权限与当前公司）；
    只认在架商品（停用品的码可以用）。命中一件回它（带 ``matched_by``）；命中几件（存量里撞了的码）回
    ``{"ambiguous": 1, "candidates": [...]}`` 交给人选，不默认挑一个；查不到回空字典。
    """
    guard.require("products.view")
    wanted = str(value or "").strip()
    if not wanted:
        return {}
    found = codes.candidates(wanted, exclude=exclude or None,
                             rows_of=lambda filters, fields: frappe.get_list(DOCTYPE, filters=filters, fields=fields,
                                                                            limit_page_length=20))
    keep = ("name", "product_name", "attribute", "code", "internal_code", "express_code", "barcode", "matched_by")
    rows = [{key: row.get(key) for key in keep} for row in found]
    if len(rows) > 1:
        return {"ambiguous": 1, "candidates": rows}
    return rows[0] if rows else {}


def count_products(*, search=None, include_inactive=False, is_active=None, conditions=None) -> int:
    """列表总数（页脚"第 N 项/共 M 项"与"加载更多"用）。

    为什么不用 `frappe.db.count`：那条路**绕过 DocType 权限**，而本站点商品表是按岗位授权的；
    `frappe.get_list` 跟着权限走。商品是主数据、量级不大，用列表长度换权限正确性。
    """
    guard.require("products.view")
    filters, or_filters = _filters(search, include_inactive, is_active, conditions)
    return list_filters.count(DOCTYPE, filters, or_filters)


def get_product(name: str):
    guard.require("products.view")
    doc = _get(name)
    data = {field: doc.get(field) for field in LIST_FIELDS}
    data["units"] = [
        {"unit_name": row.unit_name, "factor_to_base": row.factor_to_base,
         "barcode": row.barcode, "price": row.price, "is_default_sell": bool(row.is_default_sell)}
        for row in doc.get("units") or []
    ]
    # 来由能点开那张单（采购 / 销售自动建、盘点新建；读不到的不给，12-12）
    from pearnly_erp_portal.inventory import sources

    data["origin_open"] = sources.origin_target(doc.get("origin"), doc.get("origin_name"))
    from pearnly_erp_portal.products import photos

    photos.with_thumbs([data])
    return _labelled(_mask(data))


def update_product(name: str, **changes):
    guard.require("products.manage")
    if "stock_card" in changes:  # 与库存单那边的后台更新排队：先锁住再读
        frappe.db.get_value(DOCTYPE, str(name), "name", for_update=True)
    doc = _get(name)
    # 编码是系统发的，改它等于让历史单据行换了货（旧线上 ERP 门户也把它按原值写回）。
    if "code" in changes and (_text(changes["code"], contracts.MAX_CODE) or "") != (doc.code or ""):
        frappe.throw(_(CODE_LOCKED))
    barcode = (_text(changes.get("barcode"), contracts.MAX_BARCODE)
               if "barcode" in changes else doc.barcode)
    # 内部编码：从 Express 来的商品就是 Express 编码，改不了（`express.locks` 拦）；页面原样带回来的不算改。本地商品可改
    if "internal_code" in changes and doc.express_code and _internal(changes["internal_code"]) in (
            doc.internal_code, doc.express_code):
        changes.pop("internal_code")
    internal = _internal(changes["internal_code"]) if "internal_code" in changes else doc.internal_code
    qr = _text(changes.get("qr_payload"), contracts.MAX_QR) if "qr_payload" in changes else None
    owner = doc.get("express_company")
    _assert_unique(None, barcode if barcode != doc.barcode else None, exclude=doc.name, owner=owner,
                   internal=internal if internal != doc.internal_code else None, qr=qr if qr != doc.qr_payload else None)
    if "internal_code" in changes:
        doc.internal_code = internal

    old_unit, old_base = doc.unit or "", doc.base_unit or ""
    previous_image = doc.image_url
    for field in ("barcode", "qr_payload", "unit", "image_url",
                  "base_unit"):
        if field in changes:
            doc.set(field, _text(changes[field], {
                "barcode": contracts.MAX_BARCODE, "qr_payload": contracts.MAX_QR,
                "unit": contracts.MAX_UNIT,
                "image_url": contracts.MAX_IMAGE_URL,
                "base_unit": contracts.MAX_BASE_UNIT,
            }[field]))
    # 两者原本一致时，改售卖单位就把库存单位一起带走（别让它悄悄变成"另一个单位"）；
    # 明确分过家的（库存单位与单位不同）不动 —— 那是商户自己的口径。
    if "unit" in changes and "base_unit" not in changes and old_base == old_unit:
        doc.base_unit = doc.unit
    if "category" in changes:
        doc.category = categories.require(changes["category"])
    if "attribute" in changes:
        doc.attribute = _text(changes["attribute"], contracts.MAX_ATTRIBUTE)
    if changes.get("serial_kind") in ("vehicle", "device"):
        doc.serial_kind = changes["serial_kind"]
    if "product_name" in changes:
        try:
            doc.product_name = contracts.require_name(changes["product_name"])
        except ValueError:
            frappe.throw(_(NAME_REQUIRED))
    if "unit_price" in changes:
        for field, value in _price_fields(changes["unit_price"]).items():
            doc.set(field, value)
    if "default_cost" in changes:
        for field, value in _cost_fields(changes["default_cost"]).items():
            doc.set(field, value)
    for field in ("min_stock",):
        if field in changes:
            doc.set(field, _optional(changes[field]))
    if "vat_applicable" in changes:
        doc.vat_applicable = 1 if changes["vat_applicable"] in (True, 1, "1", "true") else 0
    if "is_active" in changes:
        doc.is_active = 1 if changes["is_active"] in (True, 1, "1", "true") else 0
    card = _stock_card(doc, changes["stock_card"]) if "stock_card" in changes else {}
    if cards.FIELD in card:
        doc.stock_card = card[cards.FIELD]
    store(doc, doc.save, owner=owner)
    if card:
        # overwrite-ok: 交来库存卡时开头就锁了这件物料，读写都在锁里
        frappe.db.set_value(DOCTYPE, doc.name, cards.AT, card[cards.AT], update_modified=False)  # 不经 `doc.save()`：它不进改动记录
    if "image_url" in changes:
        # overwrite-ok: 物料行刚保存过、还锁着；没挂过的那张图在 `attach` 里加锁复核过
        photos.attach(doc.name, doc.image_url, previous_image)
    frappe.db.commit()
    return {"name": doc.name}


def _stock_card(doc, url) -> dict:
    """物料页换的、清的库存卡 → 要改的列。按台管理的物料没有这一格（同库存单明细行），交来也跳过。"""
    from pearnly_erp_portal.inventory import serials
    from pearnly_erp_portal.masters import company as companies

    if serials.tracked([doc.name], companies.active_company()):
        return {}
    return cards.change(doc.name, url, doc.stock_card)


def set_active(name: str, active):
    """停用/重新上架。旧线上商品是软删除，历史单据继续指向它。"""
    guard.require("products.manage")
    doc = _get(name)
    doc.is_active = 1 if active in (True, 1, "1", "true") else 0
    doc.save()
    frappe.db.commit()
    return {"name": doc.name, "is_active": bool(doc.is_active)}


def add_unit(name: str, *, unit_name, factor_to_base, barcode=None, price=None,
             is_default_sell=False):
    guard.require("products.manage")
    doc = _get(name)
    try:
        factor = contracts.unit_factor(factor_to_base)
    except ValueError:
        frappe.throw(_(INVALID_VALUE))
    unit_name = _text(unit_name, contracts.MAX_UNIT)
    barcode = _text(barcode, contracts.MAX_BARCODE)
    if barcode:
        for row in doc.get("units") or []:
            if row.barcode == barcode:
                frappe.throw(_(BARCODE_EXISTS))
        codes.assert_free(barcode, owner=doc.get("express_company"), exclude=doc.name, company=codes.active_company())  # 码的命名空间（`products.codes`）
    if is_default_sell in (True, 1, "1", "true"):
        for row in doc.get("units") or []:
            row.is_default_sell = 0
    doc.append("units", {
        "unit_name": unit_name,
        "factor_to_base": factor,
        "barcode": barcode,
        "price": _optional(price),
        "is_default_sell": 1 if is_default_sell in (True, 1, "1", "true") else 0,
    })
    doc.save()
    frappe.db.commit()
    return {"name": doc.name, "units": len(doc.units)}


@frappe.whitelist()
def api_list_products(**kwargs):
    kwargs.pop("cmd", None)
    return list_products(**kwargs)


@frappe.whitelist()
def api_find_product(value=None, exclude=None, **kwargs):
    kwargs.pop("cmd", None)
    return find_product(value, exclude=exclude)


@frappe.whitelist()
def api_next_product_code(**kwargs):
    kwargs.pop("cmd", None)
    return next_code_preview()


@frappe.whitelist()
def api_count_products(**kwargs):
    kwargs.pop("cmd", None)
    return count_products(**kwargs)


@frappe.whitelist()
def api_get_product(name=None, **kwargs):
    kwargs.pop("cmd", None)
    return get_product(name)


@frappe.whitelist(methods=["POST"])
def api_product_photo_upload_begin(filename, byte_size, request_key):
    """物料图片直传第一步（`recognition.originals`，同库存单明细行的库存卡）。"""
    from pearnly_erp_portal.recognition import originals

    return originals.begin("product", filename, byte_size, request_key, photo=True)


@frappe.whitelist(methods=["POST"])
def api_product_photo_upload_finish(filename, byte_size, request_key):
    from pearnly_erp_portal.recognition import originals

    return originals.finish("product", filename, byte_size, request_key)


@frappe.whitelist(methods=["POST"])
def api_product_photo_upload(request_key):
    from pearnly_erp_portal.recognition import originals

    return originals.upload("product", request_key, photo=True)


@frappe.whitelist(methods=["POST"])
def api_create_product(**kwargs):
    kwargs.pop("cmd", None)
    kwargs.pop("origin", None)  # 来由不由页面给
    return create_product(**kwargs)


@frappe.whitelist(methods=["POST"])
def api_update_product(name=None, **kwargs):
    kwargs.pop("cmd", None)
    return update_product(name, **kwargs)


@frappe.whitelist(methods=["POST"])
def api_set_active(name=None, active=None, **kwargs):
    kwargs.pop("cmd", None)
    return set_active(name, active)


def _row_error(token) -> str:
    """逐行错误：认识的 token 翻成用户看得懂的那一句，不认识的照原样截断带上。"""
    token = str(token)
    return _(ROW_ERRORS[token]) if token in ROW_ERRORS else token[:200]


def _label_texts() -> dict:
    """界面标签 → 字段：四种语言都给（模板可能是在另一种语言的站点上下载的）。

    键名本身也收 —— 语言包缺这条时页面与模板都会露出键名，露出来也得认得。
    """
    labels: dict = {}
    for field, key in workbook.FIELD_LABELS:
        labels[key] = field
        for text in browser_text.all_languages(key).values():
            if text:
                labels[text] = field
    return labels


def _template_headers() -> list:
    """模板表头按**站点语言**给（租户是泰文就给泰文表头）。"""
    lang = (frappe.local.lang or browser_text.FALLBACK_LANG)[:2]

    def label_of(key):
        texts = browser_text.all_languages(key)
        return texts.get(lang) or texts.get("en") or key

    return workbook.template_headers(label_of)


@frappe.whitelist()
def api_import_template():
    """下载导入模板：表头就是商品页那几句界面文案，别的什么都没有。

    走 `binary` 直接回文件内容，不在租户里留 `File` 记录 —— 模板是产品自带的，
    不该在每位客户的库里各存一份。
    """
    from pearnly_core.exports import service as exports

    guard.require("products.manage")
    return exports.give(TEMPLATE_FILE, workbook.template_bytes(_template_headers()),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def read_import(data: bytes) -> tuple:
    """表 → ``(能进的行, 行级错误)``；认不出表头、空表当场说。"""
    try:
        return workbook.parse_workbook(data, workbook.header_aliases(_label_texts()))
    except ValueError as exc:
        frappe.throw(_(IMPORT_ERRORS.get(str(exc), IMPORT_BAD_FILE)))


def import_products(data: bytes, progress=None) -> dict:
    """把上传的表逐行入库。**逐行报错、不整批回滚** —— 一行错不该让 200 行白导。

    没有问题的行一段一段成批写（`products.batch`，字段校验与手工录入同一份 `new_record`）；码被占着、不合格、拿不准的行走
    `create_product`，与手工录入同一条路，由它报原来那句话。所以导入不会绕开任何规则。``progress(处理到第几行)``：每段报一次。
    """
    from pearnly_core.transaction import conflicts
    from pearnly_erp_portal.products import batch

    guard.require("products.manage")
    rows, errors = read_import(data)
    # 解析层只报 token，文案在这里翻（纯层不连 Frappe、也不该管界面话术）。
    errors = [{"row": row["row"], "error": _row_error(row["error"])} for row in errors]
    created, known, waiting = 0, {}, []

    def flush():
        nonlocal created, waiting
        chunk, waiting = waiting, []
        made = {}
        if len(chunk) > 1:
            try:  # 撞上别人的写（死锁）只重来这一段：前面的段都提交过了；几次都撞上就逐件，不让整张表停下
                made = conflicts.attempt(batch.create, [_batch_record(row, known) for _number, row in chunk], as_user=True)
            except frappe.ValidationError:
                frappe.clear_messages()
        frappe.db.commit()
        created += len(made)
        for index, (number, row) in enumerate(chunk):
            if index not in made:
                one(number, row)

    def one(number, row):
        nonlocal created
        try:
            if row.get("category"):
                row = {**row, "category": categories.ensure(row["category"])}  # 表里写的是分类名称：没有就建（有权新建时）
            create_product(**row, origin="import")
            created += 1
            return row.get("category")
        except Exception as exc:  # noqa: BLE001 - 单行失败要变成行级错误，不连累整批
            frappe.db.rollback()
            errors.append({"row": number, "error": _row_error(str(exc))})

    for done, row in enumerate(rows, start=1):
        number, text = row.pop("row"), row.get("category")
        if text and text not in known:
            known[text] = categories.find(text)  # loop-query: 一种分类只查一次
        if text and not known[text]:
            flush()  # 第一次见的分类：前面的先进，这一行逐件建时把分类一起建上，往后的行就认得了
            known[text] = one(number, row)
        else:
            waiting.append((number, row))
            if len(waiting) >= batch.CHUNK:
                flush()
        if progress and not waiting:
            progress(done)
    flush()
    errors.sort(key=lambda row: row["row"])
    return {"created": created, "failed": len(errors), "errors": errors[:100]}


def _batch_record(row, sorts) -> dict:
    """成批写要的那份字段（分类名换成 ``sorts`` 里认到的单号；逐件那条路自己按名称认）；不合格的只留码（占住先后），由逐件那条路报错。"""
    try:
        return new_record(**{**row, "category": sorts.get(row.get("category"))}, origin="import")
    except Exception:  # noqa: BLE001 - 见上
        frappe.clear_messages()
        return {field: row.get(field) for field in ("code", "internal_code", "barcode", "qr_payload")}


@frappe.whitelist(methods=["POST"])
def api_import_products(**kwargs):
    """导入：前端用原生上传组件把文件传上来，这里按 `file_url` 读回内容再解析。

    为什么不让上传直接打到这个方法：原生上传（`frappe.ui.FileUploader` 的默认通道）
    会先把文件落成 `File` 记录并做大小/类型限制，我们只要按 URL 取回字节即可 ——
    两件事分开，各自的失败也分得清（传失败 vs 解析失败）。
    """
    from pearnly_core.desk import sheet_import

    kwargs.pop("cmd", None)
    guard.require("products.manage")
    file_url = str(kwargs.get("file_url") or "").strip()
    content = _import_file(file_url)
    total = len(read_import(content)[0])
    if total > IMPORT_INLINE_ROWS:
        # 大表后台进、页面显示真实进度（01-02）：几千行在一个网页请求里会超过 120 秒被掐断，进了多少也说不清
        return sheet_import.start("pearnly_erp_portal.products.service.run_import", total=total, file_url=file_url)
    return import_products(content)


def _import_file(file_url) -> bytes:
    name = frappe.db.get_value("File", {"file_url": file_url}, "name") if file_url else None
    if not name:
        frappe.throw(_(IMPORT_NO_FILE))
    return frappe.get_doc("File", name).get_content(encodings=())


def run_import(job, file_url, lang=None) -> None:
    """后台任务：物料导入（进度与结果由 `pearnly_core.desk.sheet_import` 给页面）。"""
    from pearnly_core.desk import sheet_import

    sheet_import.work(job, lang, lambda progress: import_products(_import_file(file_url), progress), title="Product import failed")
