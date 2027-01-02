"""ERP 库存四单的引导式（CC 对话里点「更多 → 出库 / 调拨 / 物料调整 / 入库」）：声明 `inventory.cc_stock_guides.GUIDES`
点名的产品函数都在这里，四份声明共用（方向按 ``ctx["business"]`` 定）。评估：``docs/work/2026-11-19-cc-guided-stock-entries-评估.md``。

只转调网页库存单同一组服务，不另写业务规则：

- 都在本对话公司下执行（`masters.company.acting`，同盘点引导）：仓、物料、按台的台都只列这家公司的；
- 日期：对话月份里的今天，否则那个月的月末（进「已定」，可改；改的日期要在对话月份里）；
- 仓库（默认仓）：这家公司启用的仓；只有一个就直接用（进「已定」），多仓不推荐、不预选（`preselect.card_location`）；
- 物料按行选仓：选项的码是 ``<s|n>:<仓>|<物料>``（``s`` = 按台管理，`serials.tracked`），显示「物料 · 仓库」；四种都同网页出入库页的
  物料下拉：这家公司在架的物料 × 启用的仓（调拨只列调出仓的，服务端单头一出一进），结存 0 也能出（服务端允许负库存）、不显示结存；
- 单价（入库、调整增加）：这个仓现在的均价 / 物料参考成本（`documents.default_unit_cost`，同网页带出）自动定、进「已定」可改，只给看得到成本的人（看不到的照旧要答）；
- 按台管理（11-19 主会话定进第一版）：出库、调拨、调整减少逐行选在库的台；入库「退库」收回已售 / 已出库的台；其余入库、调整增加
  逐台登记主号、副号、颜色（同网页按台登记弹窗 `serials.js`，主号必填）（子题，`questions`）；台数要等于数量，过账时 `serials.apply` 再全核一遍；
- 写账前置判定（网页提交前同一个 `express.api.preflight`）：这家公司账套里缺这种单要的簿 / 科目时问一次、按公司记住；不缺就进「已定」；
- 附件：对话里交的文件（只认本人本对话的，`assistant.files`）在确定时存成本人私有的登记 File，随建单一起挂上（`api_create_stock_entry`
  的 ``attachments``，同网页「新建时先选附件」）；
- 库存卡（同网页明细行那一格）：不按台管理的各行一题一张图，可不答；确定时缩到长边 1024、存成行图，提交后更新那件物料的库存卡；
- 草稿只是字符串（「方向@答案摘要」）：确定之前不建 ``ERP Stock Entry``，改答案、取消、失效都不留东西；
- 确定 = `inventory.api.api_create_stock_entry(..., submit=1)`（与网页提交同一次调用：权限、附件先核后挂、建单并过账、排队写 Express）；
  幂等按「运行 + 版本」的 ``dedupe_key``：同一键已建过就回那一张；服务拒了退回对应那一步、整笔回滚；
- 结果：ERP 单号 + Express 写入状态与单号（同网页列表 ``ledger_state / ledger_docnum``）。

选项函数签名同引擎（`pearnly_core.assistant.guide.run`）：``options(ctx, txt, start, page_length, codes)``。
"""
from __future__ import annotations

import calendar
import contextlib
import datetime
import hashlib
import json

import frappe
from frappe import _
from pearnly_core.assistant.guide import reasons, steps, writes

DOCTYPE = "ERP Stock Entry"
PRODUCT = "ERP Product"
WAREHOUSE = "ERP Warehouse"
DIRECTIONS = {"stock_out": "out", "stock_transfer": "transfer", "stock_adjust": "adjust", "stock_in": "in"}
TRACKED, PLAIN = "s", "n"          # 选项码前缀：按台管理 / 不按台（声明里「按台那一题」按 ``s:`` 判出不出）
SEP = "|"
DRAFT_SEP = "@"
PAGE_MAX = 50
MATCH_MAX = 500                    # 搜索时先认出的物料最多几件（再按页切；一家公司在架的物料按这个封顶）
UNIT_PAGES = 40                    # 选台最多翻几页（每页 50，`serials.search_units` 的上限）：一个仓里同一件最多列 2000 台
UNITS_MAX = steps.ROWS_MAX         # 按台的货：登记新台一张单最多几台、选台一行最多几台（引擎一题收这么多），超过在填数量时说
READY = {"ready": "1"}             # 写账前置判定没有要问的：这一步的值（进「已定」）

# 拒收 / 退回的码（术语表 ``guide.refused.<码>``，四语）
DAY_OUTSIDE = "stock_day_period"
UNITS_MISMATCH = "stock_units_mismatch"
UNITS_LIMIT = "stock_units_limit"
FILES_LIMIT = "stock_files_limit"
PHOTO_TYPE = "stock_photo_type"
NO_LINES = "stock_no_lines"
REFUSED = "stock_refused"

# 服务拒绝的原因（英文原句，`frappe.throw(_(…))`）→ 退回哪一步；没列的退回物料那一步
_STEP_OF_ERROR = (
    ("The destination warehouse must differ from the source warehouse", "to_warehouse"),
    ("Pick a destination warehouse", "to_warehouse"),
    ("The number of units does not match the quantity", "units"),
    ("Quantities of products tracked by unit must be whole numbers in the base unit", "units"),
    ("This unit number is already registered", "units"),
    ("This unit is not in stock in this warehouse", "units"),
    ("Unit not found", "units"),
    ("Pick a warehouse", "warehouse"),
    ("Warehouse not found", "warehouse"),
    ("File not found", "file"),
    ("Invalid file", "file"),
    ("This photo could not be read. Save it as JPEG and upload it again.", "photos"),
)


# ── 上下文 ───────────────────────────────────────────────────────────────────


ENTRIES = "stock_entries"   # 对已有单操作的那张卡（`inventory.cc_guide_entries`）：哪种单由「哪种单」那一题定


def _direction(ctx) -> str:
    business = str(ctx.get("business") or "")
    if business == ENTRIES:
        return str((ctx.get("answers") or {}).get("direction") or "")
    return DIRECTIONS[business]


@contextlib.contextmanager
def _acting(ctx):
    """在本对话公司下执行（不在本人可用公司里的由 `acting` 拒）；对话没挂公司 = 本人当前公司。"""
    from pearnly_erp_portal.masters import company as companies

    with companies.acting(str(ctx.get("company") or "")):
        yield


@contextlib.contextmanager
def _conversation(ctx):
    """带上这段对话（读对话里的文件：`assistant.files` 按它认本人本对话的文件；建单提交：`express.push.queue` 按它记本对话账套），出来还原。"""
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(ctx.get("session") or "")}
    try:
        yield
    finally:
        frappe.local.pearnly_assistant = before


def _answers(ctx) -> dict:
    return ctx.get("answers") or {}


def _company(ctx) -> str:
    from pearnly_erp_portal.masters import company as companies

    with _acting(ctx):
        return companies.active_company()


def _page(rows, txt="", start=0, page_length=20):
    from pearnly_core.desk import text_search

    rows = text_search.pick(rows, txt, lambda row: (f"{row['name']} {row.get('note') or ''}",))
    start, size = max(0, int(start or 0)), max(1, min(int(page_length or 20), PAGE_MAX))
    return {"options": rows[start:start + size], "more": len(rows) > start + size}


def _only(rows, codes):
    wanted = {str(code) for code in codes}
    return {"options": [row for row in rows if row["code"] in wanted], "more": False}


def code_of(flag, warehouse, product) -> str:
    return f"{flag}:{warehouse}{SEP}{product}"


def parse(code) -> tuple:
    """选项码 → ``(按台标记, 仓, 物料)``；不是这种写法回 ``("", "", "")``。"""
    flag, _colon, rest = str(code or "").partition(":")
    warehouse, _sep, product = rest.partition(SEP)
    return (flag, warehouse, product) if flag in (TRACKED, PLAIN) and warehouse and product else ("", "", "")


# ── 日期（对话月份里的今天，否则月末；改的日期要在对话月份里）──────────────────────────────


def _month(ctx):
    period = str(ctx.get("period") or "")
    try:
        year, month = (int(part) for part in period.split("-")[:2])
        return year, month
    except ValueError:
        return None


def day_default(ctx):
    today = datetime.date.fromisoformat(frappe.utils.nowdate())
    month = _month(ctx)
    if month and (today.year, today.month) != month:
        day = datetime.date(month[0], month[1], calendar.monthrange(*month)[1])
    else:
        day = today
    value = day.isoformat()
    return {"value": value, "value_label": value, "source": "period" if day != today else "today"}


def day_check(ctx, value) -> str:
    month = _month(ctx)
    try:
        day = datetime.date.fromisoformat(str(value))
    except ValueError:
        return DAY_OUTSIDE
    return "" if not month or (day.year, day.month) == month else DAY_OUTSIDE


# ── 用途（只出库、入库有；同网页可不选）────────────────────────────────────────────────


def purpose_options(ctx, txt="", start=0, page_length=20, codes=None):
    from pearnly_erp_portal.inventory import documents

    rows = [{"code": value, "name": _(f"stock.purpose.{value}")} for value in documents.PURPOSES.get(_direction(ctx), ())]
    return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)


# ── 仓库 ─────────────────────────────────────────────────────────────────────


def _warehouses(ctx) -> list:
    """这家公司启用的仓：``[{code, name}]``（「编号 · 名称」，同选择框的写法 `warehouses.label`）。一家公司的仓是有界小表。"""
    from pearnly_erp_portal.inventory import warehouses

    with _acting(ctx):
        names = warehouses.names_of(include_inactive=False)
        rows = frappe.get_all(WAREHOUSE, filters={"name": ["in", list(names) or [""]]},  # bounded: 一家公司的仓
                              fields=["name", "warehouse_name", "warehouse_code", "express_code"],
                              limit_page_length=len(names) or 1)
    labels = {row.get("name"): warehouses.label(row) or row.get("name") for row in rows}
    return [{"code": name, "name": labels.get(name) or name} for name in names]


def warehouse_default(ctx):
    """只有一个启用仓时直接用它；多仓不推荐、不预选（`preselect.card_location`，用户 12-04、D-85）。"""
    from pearnly_core.write_precheck import preselect

    return preselect.card_location(_warehouses(ctx))


def _warehouse_page(rows, txt, start, page_length):
    """打字同全部仓库搜索框（`warehouses.matching`：名称、编号、Express 码、记录号与显示的「编号 · 名称」）。"""
    from pearnly_erp_portal.inventory import warehouses

    kept = set(warehouses.matching([row["code"] for row in rows], txt))
    return _page([row for row in rows if row["code"] in kept], "", start, page_length)


def warehouse_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = _warehouses(ctx)
    return _only(rows, codes) if codes is not None else _warehouse_page(rows, txt, start, page_length)


def to_warehouse_options(ctx, txt="", start=0, page_length=20, codes=None):
    """调入仓：同公司启用的另一个仓（与调出仓相同的不列，服务端同样拒 ``SAME_WAREHOUSE``）。"""
    source = str(_answers(ctx).get("warehouse") or "")
    rows = [row for row in _warehouses(ctx) if row["code"] != source]
    return _only(rows, codes) if codes is not None else _warehouse_page(rows, txt, start, page_length)


# ── 部门（`masters.document_department`）──────────────────────────────────────────


NO_DEPARTMENT = "__none__"          # 选项码：不记部门（引擎里空值算没答）
NO_DEPARTMENT_LABEL = "guide.option.department.__none__"


def _departments(ctx) -> list:
    from pearnly_erp_portal.masters import document_department

    with _acting(ctx):
        rows = document_department.options(_company(ctx))
    return [{"code": NO_DEPARTMENT, "name": _(NO_DEPARTMENT_LABEL)}, *rows] if rows else []


def department_default(ctx):
    """后台先定好、进「已定」可改，不出必答题：建议值（同网页预填），没有建议就是不记。公司一个部门都没有的，这一步不出（``quiet``）。"""
    from pearnly_erp_portal.masters import document_department

    rows = _departments(ctx)
    if not rows:
        return {"value": NO_DEPARTMENT, "quiet": True}
    with _acting(ctx):
        found = document_department.offered(_company(ctx), document_department.kind_of(_direction(ctx)),
                                            _answers(ctx).get("day") or None, _default_warehouse(ctx)) or NO_DEPARTMENT
    row = next((row for row in rows if row["code"] == found), rows[0])
    return {"value": row["code"], "value_label": row["name"], "source": "ledger" if row["code"] != NO_DEPARTMENT else "default"}


def department_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = _departments(ctx)
    return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)


def _default_warehouse(ctx) -> str:
    return str(_answers(ctx).get("warehouse") or (warehouse_default(ctx) or {}).get("value") or "")


def _ordered_warehouses(ctx) -> list:
    """默认仓排第一，其余照这家公司的顺序。"""
    rows = _warehouses(ctx)
    first = _default_warehouse(ctx)
    return sorted(rows, key=lambda row: row["code"] != first)


# ── 物料（按行选仓）────────────────────────────────────────────────────────────


def _products(names=None, txt="") -> dict:
    """这家公司看得到的在架物料（原生列表权限按公司隔离，同网页明细里的物料下拉）：``{name: row}``。
    ``names`` 给了只取这几件；``txt`` 同全部物料搜索框的字段搜（`link_search.or_filters`，字段在 `masters.search_rules`）。"""
    from pearnly_erp_portal.masters import link_search

    filters = [["is_active", "=", 1]]
    if names is not None:
        wanted = sorted({str(name) for name in names if name})
        if not wanted:
            return {}
        filters.append(["name", "in", wanted])
    limit = MATCH_MAX if names is None else len(filters[-1][2])
    filters, or_filters = link_search.masters(PRODUCT, filters, txt)
    rows = frappe.get_list(PRODUCT, filters=filters, or_filters=or_filters,
                           fields=["name", "product_name", "internal_code", "base_unit", "unit"],
                           order_by="product_name asc", limit_page_length=limit)
    return {row["name"]: row for row in rows}


def _tracked(ctx, products) -> set:
    from pearnly_erp_portal.inventory import serials

    return serials.tracked(list(products), _company(ctx))


def _qty_text(qty) -> str:
    qty = frappe.utils.flt(qty)
    return str(int(qty)) if qty == int(qty) else f"{qty:g}"


def _option(flag, warehouse, product, labels) -> dict:
    """一个选项：「物料 · 仓库」。不带结存（网页出入库页的物料下拉不取结存，`stock-entry.js` → `p.trade.lines_editor`）。"""
    return {"code": code_of(flag, warehouse, product["name"]),
            "name": f"{product.get('product_name') or product['name']} · {labels.get(warehouse) or warehouse}"}


def _scope(ctx) -> list:
    """这一步能选的仓（默认仓在前）：调拨只有调出仓（服务端单头一出一进），其余是这家公司启用的仓。"""
    order = _ordered_warehouses(ctx)
    if _direction(ctx) == "transfer":
        source = _default_warehouse(ctx)
        order = [row for row in order if row["code"] == source]
    return order


def _checked_codes(ctx, codes) -> dict:
    """核答案：每个码的仓在这一步能选的仓里、物料看得到且在架、按台标记与此刻一致（结存不核：服务端允许负库存，同网页）。"""
    labels = {row["code"]: row["name"] for row in _scope(ctx)}
    wanted = [parse(code) for code in codes]
    with _acting(ctx):
        products = _products(names=[product for _flag, _wh, product in wanted])
        tracked = _tracked(ctx, products)
    rows = [_option(flag, warehouse, products[product], labels) for flag, warehouse, product in wanted
            if warehouse in labels and product in products and flag == (TRACKED if product in tracked else PLAIN)]
    return {"options": rows, "more": False}


def item_options(ctx, txt="", start=0, page_length=20, codes=None):
    """物料与数量（四种同一个，同网页出入库页的物料下拉：这家公司在架的物料，结存 0 也能出）：在架物料 × 能选的仓
    （默认仓的排前面；调拨只列调出仓的）。"""
    if codes is not None:
        return _checked_codes(ctx, codes)
    order = _scope(ctx)
    labels = {row["code"]: row["name"] for row in order}
    with _acting(ctx):
        products = _products(txt=txt)
    pairs = [(row["code"], name) for row in order for name in products]
    begin, size = max(0, int(start or 0)), max(1, min(int(page_length or 20), PAGE_MAX))
    page = pairs[begin:begin + size]
    with _acting(ctx):
        tracked = _tracked(ctx, {product for _wh, product in page})
    rows = [_option(TRACKED if product in tracked else PLAIN, warehouse, products[product], labels) for warehouse, product in page]
    return {"options": rows, "more": len(pairs) > begin + size}


# ── 单价（入库、调整增加；推荐 = 这个仓现在的均价 / 参考成本，只给看得到成本的人）──────────────────


def _priced_step(ctx) -> str:
    return "plus" if _direction(ctx) == "adjust" else "rows"


def price_options(ctx, txt="", start=0, page_length=20, codes=None):
    """要填单价的行 = 上一步选的那几行（码不变）。"""
    chosen = [str(row.get("code")) for row in _answers(ctx).get(_priced_step(ctx)) or () if isinstance(row, dict)]
    found = _checked_codes(ctx, chosen)["options"]
    return _only(found, codes) if codes is not None else _page(found, txt, start, page_length)


def _row_costs(ctx) -> dict | None:
    """上一步选的各行的带出单价 ``{码: 金额或 None}``（`documents.default_unit_cost`，同网页选物料时带出）；看不到成本的人回 None。"""
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.inventory import documents

    if not guard.cost_visible():
        return None
    out = {}
    with _acting(ctx):
        for row in _answers(ctx).get(_priced_step(ctx)) or ():
            _flag, warehouse, product = parse(row.get("code") if isinstance(row, dict) else "")
            if product:
                cost = documents.default_unit_cost(product, warehouse)  # loop-query: 上一步选的几行，每行一个均价
                out[row["code"]] = None if cost is None else str(cost)
    return out


def _default_prices(ctx) -> dict | None:
    """自动定的单价 ``{码: 金额}``：看不到成本的人回 None；有一行算不出（新物料、没进过货）也回 None——那一行没有价可带，
    整题照旧要人答，不让它悄悄空着过账。"""
    found = _row_costs(ctx)
    if not found or any(cost is None for cost in found.values()):
        return None
    return found


def price_default(ctx):
    """单价自动定（进「已定」、可改）：各行都带得出价才定；否则这一题照旧要答（见 :func:`_default_prices`）。"""
    found = _default_prices(ctx)
    return {"value": [{"code": code, "amount": amount} for code, amount in found.items()], "source": "average"} if found else None


# ── 按台管理（子题：选在库的台 / 收回已售的台 / 登记新台）───────────────────────────────────


def _units_rows(ctx, step_key) -> tuple:
    """按台那一题对应哪一步的行与做法：``(行, 做法)``；做法 pick（选在库的）/ return（收回已售、已出库的）/ register（登记新台）。"""
    direction = _direction(ctx)
    if direction == "adjust":
        source = "plus" if step_key == "plus_units" else "minus"
        mode = "register" if source == "plus" else "pick"
    else:
        source = "rows"
        mode = "pick" if direction in ("out", "transfer") else (
            "return" if _answers(ctx).get("purpose") == "return" else "register")
    rows = [row for row in _answers(ctx).get(source) or () if isinstance(row, dict) and str(row.get("code")).startswith(TRACKED + ":")]
    return rows, mode


def _whole(amount) -> int:
    qty = frappe.utils.flt(amount)
    return int(qty) if qty > 0 and qty == int(qty) else 0


def _units_of(ctx, product, warehouse, mode) -> list:
    """一行能选的台（`serials.search_units`，同网页选台下拉；最多翻 :data:`UNIT_PAGES` 页）。"""
    from pearnly_erp_portal.inventory import serials

    filters = {"product": product, **({"warehouse": warehouse} if mode == "pick" else {}),
               "status": serials.RETURNABLE if mode == "return" else serials.IN_STOCK}
    found = []
    for page in range(UNIT_PAGES):
        rows = serials.search_units(txt="", start=page * PAGE_MAX, page_len=PAGE_MAX,  # loop-query: 选台下拉按页取，取完就停，最多 40 页
                                    filters=json.dumps(filters))
        found.extend(rows)
        if len(rows) < PAGE_MAX:
            break
    return [{"code": row[0], "name": " · ".join(part for part in (row[1], row[2]) if part)} for row in found]


def _questions(ctx, step_key) -> list:
    rows, mode = _units_rows(ctx, step_key)
    labels = {row["code"]: row["name"] for row in _warehouses(ctx)}
    out = []
    with _acting(ctx):
        names = _products(names=[parse(row["code"])[2] for row in rows])
        kinds = {name: frappe.db.get_value(PRODUCT, name, "serial_kind") for name in names}  # loop-query: 这张单按台的几件物料
        for index, row in enumerate(rows, start=1):
            _flag, warehouse, product = parse(row["code"])
            item = names.get(product) or {"product_name": product}
            title = f"{item.get('product_name') or product} · {labels.get(warehouse) or warehouse} · {_qty_text(row['amount'])}"
            if mode == "register":
                device = kinds.get(product) == "device"
                labels_of = {"": _("serial.device.primary") if device else _("serial.vehicle.primary"),
                             "_secondary": _("serial.device.secondary") if device else _("serial.vehicle.secondary"),
                             "_color": _("serial.color")}
                for number in range(1, _whole(row["amount"]) + 1):
                    # 同网页按台登记弹窗（`serials.js`）：主号必填，副号、颜色可空
                    out.extend({"key": f"r{index}_{number}{suffix}", "input": "text", "title": f"{text} {number} · {title}",
                                **({"required": False} if suffix else {})} for suffix, text in labels_of.items())
                continue
            out.append({"key": f"r{index}", "input": "multi", "title": title,
                        "options": _units_of(ctx, product, warehouse, mode)})  # loop-query: 这张单按台的几行，每行一次选台
    return out


def _units_options(ctx, step_key):
    return {"questions": _questions(ctx, step_key)}


def _amount_check(ctx, step_key) -> str:
    """按台管理的行一次收不下这么多台：填数量时就说，不等到逐台那一题才缺题。"""
    rows, mode = _units_rows(ctx, step_key)
    counts = [_whole(row.get("amount")) for row in rows]
    most = sum(counts) if mode == "register" else max(counts, default=0)
    return UNITS_LIMIT if most > UNITS_MAX else ""


def rows_check(ctx, value) -> str:
    return _amount_check(ctx, "units")


def purpose_check(ctx, value) -> str:
    """入库改用途：收回按行算、登记新台按整张单算，已填的数量要重新看一次。"""
    return _amount_check(ctx, "units")


def plus_check(ctx, value) -> str:
    return _amount_check(ctx, "plus_units")


def minus_check(ctx, value) -> str:
    return _amount_check(ctx, "minus_units")


def _units_check(ctx, step_key, value) -> str:
    """台数要等于这一行的数量（整数）、同一台不能出现两次；登记的号不能重复。服务端过账时 `serials.apply` 再核一遍。"""
    rows, mode = _units_rows(ctx, step_key)
    seen = []
    for index, row in enumerate(rows, start=1):
        wanted = _whole(row["amount"])
        if not wanted:
            return UNITS_MISMATCH
        if mode == "register":
            numbers = [str((value or {}).get(f"r{index}_{n}") or "").strip().upper() for n in range(1, wanted + 1)]
            if not all(numbers):
                return UNITS_MISMATCH
            seen.extend(numbers)
            continue
        chosen = list((value or {}).get(f"r{index}") or ())
        if len(chosen) != wanted:
            return UNITS_MISMATCH
        seen.extend(chosen)
    return "" if len(seen) == len(set(seen)) else UNITS_MISMATCH


def units_options(ctx, txt="", start=0, page_length=20, codes=None):
    """出库、调拨、入库的按台那一题（对应「物料」那一步里按台管理的行）。"""
    return _units_options(ctx, "units")


def units_check(ctx, value) -> str:
    return _units_check(ctx, "units", value)


def plus_units_options(ctx, txt="", start=0, page_length=20, codes=None):
    """物料调整「增加」里按台管理的行：逐台登记。"""
    return _units_options(ctx, "plus_units")


def plus_units_check(ctx, value) -> str:
    return _units_check(ctx, "plus_units", value)


def minus_units_options(ctx, txt="", start=0, page_length=20, codes=None):
    """物料调整「减少」里按台管理的行：选在库的台。"""
    return _units_options(ctx, "minus_units")


def minus_units_check(ctx, value) -> str:
    return _units_check(ctx, "minus_units", value)


def _serials(values, step_key, rows, mode) -> list:
    answer = values.get(step_key) or {}
    out = []
    for index, row in enumerate(rows, start=1):
        if mode == "register":
            out.append([{"serial_no": str(answer.get(f"r{index}_{n}") or "").strip(),
                         "secondary_no": str(answer.get(f"r{index}_{n}_secondary") or "").strip(),
                         "color": str(answer.get(f"r{index}_{n}_color") or "").strip()}
                        for n in range(1, _whole(row["amount"]) + 1)])
        else:
            out.append([{"serial": name} for name in answer.get(f"r{index}") or ()])
    return out


# ── 库存卡（子题：不按台管理的各行一张，可不答；按台的商品是车型、机型，不出，同网页）──────────────────────


# 哪一步的行 → 哪一步的图（调整分增加 / 减少两步）
PHOTO_STEPS = {"rows": "photos", "plus": "plus_photos", "minus": "minus_photos"}


def _photo_rows(rows) -> list:
    """能附图的行 ``[(子题 key, 行)]``。"""
    plain = [row for row in rows or () if isinstance(row, dict) and str(row.get("code")).startswith(PLAIN + ":")]
    return [(f"p{index}", row) for index, row in enumerate(plain, start=1)]


def _photo_options(ctx, source):
    rows = _photo_rows(_answers(ctx).get(source))
    names = {row["code"]: row["name"] for row in _checked_codes(ctx, [row["code"] for _key, row in rows])["options"]}
    return {"questions": [{"key": key, "input": "photo", "required": False,
                           "title": f"{names.get(row['code']) or row['code']} · {_qty_text(row['amount'])}"} for key, row in rows]}


def photos_options(ctx, txt="", start=0, page_length=20, codes=None):
    """出库、调拨、入库各行的库存卡。"""
    return _photo_options(ctx, "rows")


def plus_photos_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _photo_options(ctx, "plus")


def minus_photos_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _photo_options(ctx, "minus")


def photos_check(ctx, value) -> str:
    """只收图片（页面的选择框可以改成选别的文件）。不是本对话的文件由引擎登记时拒。"""
    from pearnly_core.desk import heic
    from pearnly_core.originals.rules import file_extension

    names = photo_names(ctx)
    return PHOTO_TYPE if any(file_id in names and file_extension(names[file_id]) not in heic.VIEWABLE_EXTENSIONS
                             for file_id in (value or {}).values()) else ""


# ── 明细（交服务的形状：行上带仓，同 ERP 界面窗口按行选仓之后的载荷）─────────────────────────────


def _same_amount(left, right) -> bool:
    from decimal import Decimal, InvalidOperation

    try:
        return right is not None and Decimal(str(left)) == Decimal(str(right))
    except (InvalidOperation, ValueError):
        return False


def _lines(ctx, values) -> list:
    """答案 → `create_entry` 的 ``lines``：``{product, qty, warehouse, unit_cost?, serials?}``（调整的减少行数量为负）。"""
    direction = _direction(ctx)
    # 数量交数字（同网页提交的 JSON）：交文字时单据校验 `line.qty <= 0` 撞 TypeError（train-1124 流程实测）；
    # 单价是金额，照卡上答的原文交，由服务端 `contracts.d` 精确换成 Decimal（不经 float）
    prices = {str(row["code"]): str(row["amount"]) for row in values.get("prices") or ()}
    # 人亲手填 / 改过的单价才记 `unit_cost_manual`（同网页：带出的默认价没改过时为假，写 Express TK 只带人改过的，主会话 11-06 #5）：
    # 单价自动定、人没动那一题（答案里没有 prices）都不算；人答了的，与带出价相同的那几行也不算
    answered = {str(row.get("code")): str(row.get("amount")) for row in (ctx.get("answers") or {}).get("prices") or ()
                if isinstance(row, dict)}
    defaults = (_row_costs(ctx) or {}) if answered else {}   # 逐行比：别的行算不出价不影响这一行算不算人改过
    groups = [("plus", 1, "plus_units"), ("minus", -1, "minus_units")] if direction == "adjust" else [("rows", 1, "units")]
    lines = []
    for source, sign, units_key in groups:
        rows = list(values.get(source) or ())
        tracked = [row for row in rows if str(row["code"]).startswith(TRACKED + ":")]
        mode = "register" if (direction == "adjust" and sign > 0) else "pick" if direction in ("out", "transfer", "adjust") else (
            "return" if values.get("purpose") == "return" else "register")
        picked = dict(zip((row["code"] for row in tracked), _serials(values, units_key, tracked, mode)))
        given = values.get(PHOTO_STEPS[source]) or {}
        photos = {row["code"]: given[key] for key, row in _photo_rows(rows) if given.get(key)}
        for row in rows:
            _flag, warehouse, product = parse(row["code"])
            qty = frappe.utils.flt(row["amount"]) * sign
            line = {"product": product, "qty": qty, "warehouse": warehouse}
            if row["code"] in prices and (direction == "in" or sign > 0):
                line.update(unit_cost=prices[row["code"]],
                            unit_cost_manual=int(row["code"] in answered and not _same_amount(answered[row["code"]], defaults.get(row["code"]))))
            if row["code"] in picked:
                line["serials"] = picked[row["code"]]
            if row["code"] in photos:
                line["photo"] = photos[row["code"]]   # 对话文件编号，确定时换成登记 File（:func:`_with_photos`）
            lines.append(line)
    return lines


# ── 写账前置判定（网页提交前同一个 `express.api.preflight`）─────────────────────────────────


def _payload(ctx, values=None) -> dict:
    values = values if values is not None else _answers(ctx)
    if str(values.get("action") or NEW) == SUBMIT_DRAFT and values.get("item"):
        return _entry_payload(ctx, str(values["item"]))
    lines = [{"product": parse(row.get("code"))[2]} for key in ("rows", "plus", "minus")
             for row in values.get(key) or () if isinstance(row, dict) and parse(row.get("code"))[2]]
    return {"direction": _direction(ctx), "posting_date": str(values.get("day") or frappe.utils.nowdate()),
            "company": _company(ctx), "lines": lines}


def _needed(ctx, answers=None) -> list:
    """要人定的项（``[{kind, subject, label, options, current}]``）；没接 Express / 不用人选 / 判不出都回空（照常提交，提交后自动接着走）。"""
    from pearnly_erp_portal.express import api as express_api, push

    payload = _payload(ctx)
    if not payload["lines"]:
        return []
    try:
        with _acting(ctx):
            found = express_api.preflight(push.STOCK, json.dumps(payload), answers=json.dumps(answers) if answers else None)
    except (frappe.ValidationError, frappe.PermissionError):
        if answers:
            raise
        frappe.clear_messages()
        return []  # 同网页：判定本身出错不拦提交（提交后照常准备，要选的再停在单上）
    return list((found or {}).get("needed") or ())


def book_default(ctx):
    """没有要人定的项：这一步进「已定」（值只是「已就绪」）。有要问的回 None（降成问）。"""
    return {"value": dict(READY), "value_label": "Express", "source": "ledger"} if not _needed(ctx) else None


def _option_name(item, row) -> str:
    """子题选项的名字：主档给了名称用名称；写账规则只给编码的固定选项（现购 / 赊购…）用已有词条 ``guide.option.<类>.<码>``
    （子题不带类，页面翻不了），没有词条才显示编码（12-15）。"""
    if row.get("name"):
        return str(row["name"])
    code = str(row.get("code"))
    key = f"guide.option.{item.get('kind') or ''}.{code}"
    found = frappe._(key)
    return code if found == key else str(found)


def _parent(items, item) -> int:
    """有条件的题（``when``：物料题答「新建」才问单位）依赖的是第几题（从 1 起）；没有条件回 0。"""
    when = item.get("when") or {}
    return next((index for index, other in enumerate(items, start=1)
                 if when and (other["kind"], other["subject"]) == (when.get("kind"), when.get("subject"))), 0)


def book_options(ctx, txt="", start=0, page_length=20, codes=None):
    """要人定的项，一项一个单选子题（同网页提交前弹窗的那几项；``current`` 是预选）。"""
    out = []
    items = _needed(ctx)
    for index, item in enumerate(items, start=1):
        title = str(item.get("label") or item.get("subject") or "")
        if item.get("kind") == "unit":
            title = " · ".join((str(frappe._("choice.ask.unit")), title))  # 同一件物料上面还有一道物料题：写明这道选的是单位
        sub = {"key": f"q{index}", "input": "choice", "title": title,
               "options": [{"code": str(row.get("code")), "name": _option_name(item, row)}
                           for row in item.get("options") or () if row.get("code") not in (None, "")]}
        if item.get("current"):
            sub["preselected"] = str(item["current"])
        at = _parent(items, item)
        if at:
            sub["when"] = {"key": f"q{at}", "value": item["when"]["value"]}
        out.append(sub)
    return {"questions": out}


def book_apply(ctx, value) -> None:
    """答了：照网页弹窗选的那样记在这家公司名下（`express.api.preflight` 带 ``answers``：只认这一项能选的值、记住、提交）。"""
    if value == READY:
        return
    items = _needed(ctx)
    answers = [{"kind": item["kind"], "subject": item["subject"], "value": str(value.get(f"q{index}") or "")}
               for index, item in enumerate(items, start=1) if value.get(f"q{index}")
               and (not _parent(items, item) or value.get(f"q{_parent(items, item)}") == item["when"]["value"])]
    if answers:
        _needed(ctx, answers)


# ── 附件 ─────────────────────────────────────────────────────────────────────


def file_check(ctx, value) -> str:
    from pearnly_erp_portal.inventory import attachments

    return FILES_LIMIT if len(value or ()) > attachments.LIMIT else ""


def _original_id(ctx, file_id, direction=None) -> str:
    """原件 id：网页上传同一个公开入口（`recognition.originals.original_id`：站点 + 本人 + 方向 + 幂等键，按方向要开单能力）；
    幂等键 = 这次引导 + 对话文件编号的摘要（同网页的键写法：字母数字与连字符）。"""
    from pearnly_erp_portal.recognition import originals

    key = hashlib.sha256(f"{ctx.get('run')}|{file_id}".encode()).hexdigest()[:40]
    return originals.original_id(direction or f"stock_{_direction(ctx)}", key)


def _stored_files(ctx, file_ids) -> list:
    """对话里交的附件 → 登记 File 名（:func:`_store`）。"""
    with _conversation(ctx):
        return [_store(ctx, file_id) for file_id in file_ids or ()]  # loop-query: 一张单最多 10 个附件


def _with_photos(ctx, lines) -> list:
    """各行的库存卡：对话文件编号换成登记 File 名（压成与网页同一规格，`desk.upload.item_photo`）。同一份文件给了两行就存两条，一行一条。"""
    with _conversation(ctx):
        return [{**line, "photo": _store(ctx, line["photo"], row=index)} if line.get("photo") else line  # loop-query: 一张单带图的几行
                for index, line in enumerate(lines, start=1)]


def item_photos(ctx, given) -> dict:
    """物料卡里交的图（``{格: 对话文件编号}``）→ ``{格: 地址}``：存法、规格同上，按物料页那一类上传收。同一份文件给了两格就存两条。"""
    with _conversation(ctx):
        return {field: frappe.db.get_value("File", _store(ctx, file_id, row=field, direction="product"), "file_url")  # loop-query: 两格
                for field, file_id in given.items()}


def photo_names(ctx) -> dict:
    """这段对话里的文件 ``{编号: 文件名}``。"""
    from pearnly_core.assistant import files as chat_files

    with _conversation(ctx):
        return {item["file_id"]: item["filename"] for item in chat_files.attachments()}


def _store(ctx, file_id, row=None, direction=None) -> str:
    """对话里的一份文件 → 本人私有、没挂单的登记 File（原件层配了存原件层，没配存本机，同网页经服务器上传 `originals.upload`）。
    同一次引导同一份文件（同一行）只存一次（重来认出上次那条）。"""
    from pearnly_core.assistant import files as chat_files
    from pearnly_core.originals import registered

    original_id = _original_id(ctx, file_id if row is None else f"{file_id}|photo{row}", direction)
    existing = frappe.db.get_value("File", {"file_name": original_id + ".bin", "owner": frappe.session.user}, "name")
    if existing:
        return existing
    filename, content = chat_files.attachment(file_id)
    if row is not None:
        from pearnly_core.desk import upload

        content, filename = upload.item_photo(content, filename)
    stored = registered.put(original_id, filename, content, **({"photo": True} if row is not None else {}))
    if isinstance(stored, dict):
        frappe.throw(_("Invalid file"))
    if stored is None:  # 这个站点没配原件层
        stored = frappe.get_doc({"doctype": "File", "file_name": filename, "is_private": 1,
                                 "content": content}).insert(ignore_permissions=True)
    return stored.name


# ── 草稿、复核、确定、结果 ─────────────────────────────────────────────────────


# ── 库存单卡（第 2 期：评估 docs/work/2026-11-30-cc-erp-parity-stock.md；同网页库存单页对已有单的几个按钮）──────────────
# 声明 `inventory.cc_guide_entries`（同单据卡的做法：做什么 → 哪种单 → 哪一张；新建仍在四张单各自的卡上，这里 NEW 只是四张新建卡的口径）。
# 作废（已提交的，网页同一个 `api_void_stock_entry`：追加反向流水、已写进 Express 的照
# Express 原生作废原单——网页本来就能作废已写账的库存单，CC 同样限制、不多拦，主会话 11-30 ②）；提交草稿 / 删草稿（草稿只来自
# 「按盘点结果调整物料」，网页同一个 `api_submit_stock_entry` / `api_delete_stock_entry_draft`；改明细仍在网页单据页）；
# 添加附件 / 移除附件（网页同一个 `api_add_stock_entry_files` / `api_remove_stock_entry_file`；移除只有草稿，同网页）；打印（四种单，
# 网页同一个打印格式，`printing.pdf.format_pdf` 出 PDF 放进对话）。
# 作废、删草稿、移除附件走允许卡（声明 ``consent``）。

NEW, VOID, SUBMIT_DRAFT, DELETE_DRAFT, ATTACH, DETACH, PRINT = "new", "void", "submit_draft", "delete_draft", "attach", "detach", "print"
ACTION_WORDS = {NEW: "New", VOID: "trade.void", SUBMIT_DRAFT: "trade.action.submit", DELETE_DRAFT: "Delete", ATTACH: "Attach",
                DETACH: "trade.remove", PRINT: "Print"}
# 这一操作能选哪种状态的单（同网页：作废 = 已提交；草稿两项 = 草稿；加附件 = 草稿或已提交；移除附件只有草稿（`attachments.remove`：
# 已提交 / 作废的只能加不能删，主会话 10-26）；打印 = 已提交或已作废）
ACTION_STATUSES = {VOID: ("submitted",), SUBMIT_DRAFT: ("draft",), DELETE_DRAFT: ("draft",), ATTACH: ("draft", "submitted"),
                   DETACH: ("draft",), PRINT: ("submitted", "void")}
# 同 `stock-entry.js` 的打印，按单上的方向（物料调整里的历史盘点 AD 单方向是 in / out，照旧印收货单 / 领料单）
PRINT_FORMATS = {"in": "Pearnly Goods Receipt Note", "out": "Pearnly Goods Issue Slip",
                 "transfer": "Pearnly Stock Transfer", "adjust": "Pearnly Stock Adjustment"}
ENTRY_PAGE = 20


def _action(ctx) -> str:
    return str(_answers(ctx).get("action") or NEW)


def action_options(ctx, txt="", start=0, page_length=20, codes=None):
    """「库存单」卡能做的：作废、提交草稿、删草稿、添加 / 移除附件、打印。"""
    rows = [{"code": kind, "name": _(ACTION_WORDS[kind])} for kind in (VOID, SUBMIT_DRAFT, DELETE_DRAFT, ATTACH, DETACH, PRINT)]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def direction_options(ctx, txt="", start=0, page_length=20, codes=None):
    """哪种单：这个人勾了功能的那几种（同网页四个库存单页的权限）。"""
    from pearnly_erp_portal.access import guard

    rows = [{"code": key, "name": _(f"guide.business.{business}")} for business, key in DIRECTIONS.items()
            if guard.has("stock." + key)]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def _entry_row(row) -> dict:
    name = row.get("doc_no") or row["name"]
    place = " → ".join(part for part in (row.get("warehouse_name"), row.get("to_warehouse_name")) if part)
    return {"code": row["name"], "name": str(name),
            "note": " · ".join(str(part) for part in (row.get("posting_date"), place, _(f"trade.state.{row.get('status')}")
                                                      if row.get("status") in ("void",) else "", row.get("reason")) if part)}


def entry_options(ctx, txt="", start=0, page_length=20, codes=None):
    """选哪一张：网页库存单页同一个列表条件（`documents._entry_filters`：这种单——物料调整含历史盘点 AD 单、本对话公司的仓、
    按页面权限）加上这一操作办得了的状态，一次查询、新的在前、服务端分页。``codes`` 给了按同样的口径逐张核：种类（`entry_kind`）、
    状态、仓所属公司是本对话公司（不认别家公司的单号）。"""
    from pearnly_erp_portal.inventory import documents, warehouses

    statuses = list(ACTION_STATUSES.get(_action(ctx), ()))
    direction = _direction(ctx)
    company = _company(ctx)
    with _acting(ctx):
        if codes is not None:
            found = []
            for name in [str(code) for code in codes][:ENTRY_PAGE]:
                if not frappe.db.exists(DOCTYPE, name):  # loop-query: 交上来的那一张（作答时一张）
                    continue
                entry = documents.get_entry(name)  # loop-query: 核的是交上来的那一张（作答时一张）
                if entry.get("kind") == direction and entry.get("status") in statuses \
                        and warehouses.company_of(entry.get("warehouse")) == company:  # loop-query: 同上，这一张的仓属哪家
                    found.append(_entry_row(entry))
            return {"options": found, "more": False}
        begin, size = max(0, int(start or 0)), max(1, min(int(page_length or ENTRY_PAGE), ENTRY_PAGE))
        filters, or_filters = documents._entry_filters(direction=direction)
        rows = frappe.get_list(DOCTYPE, filters=[*filters, ["status", "in", statuses]], or_filters=or_filters,
                               fields=list(documents.LIST_FIELDS), order_by="posting_date desc, creation desc",
                               limit_start=begin, limit_page_length=size + 1)
        places = {row.get("warehouse") for row in rows} | {row.get("to_warehouse") for row in rows if row.get("to_warehouse")}
        names = dict(frappe.get_all("ERP Warehouse", filters={"name": ["in", list(places) or [""]]},  # bounded: 这一页单据上的仓
                                    fields=["name", "warehouse_name"], as_list=True))
    for row in rows:
        row["warehouse_name"] = names.get(row.get("warehouse")) or row.get("warehouse")
        row["to_warehouse_name"] = names.get(row.get("to_warehouse")) or row.get("to_warehouse") or ""
    return {"options": [_entry_row(row) for row in rows[:size]], "more": len(rows) > size}


def entry_file_options(ctx, txt="", start=0, page_length=20, codes=None):
    """要移除的附件：这张单现有的附件（网页同一个 `attachments.files`）。"""
    from pearnly_erp_portal.inventory import attachments

    entry = str(_answers(ctx).get("item") or "")
    if not entry:
        return {"options": [], "more": False}
    with _acting(ctx):
        rows = [{"code": str(row.get("name")), "name": str(row.get("file_name") or row.get("name"))} for row in attachments.files(entry)]
    return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)


def _entry_payload(ctx, name) -> dict:
    """提交草稿时的写账前置判定：照草稿上的明细（同网页对草稿点提交前的判定）。"""
    from pearnly_erp_portal.inventory import documents

    with _acting(ctx):
        entry = documents.get_entry(name)
    return {"direction": _direction(ctx), "posting_date": str(entry.get("posting_date") or frappe.utils.nowdate()),
            "company": _company(ctx), "lines": [{"product": line.get("product")} for line in entry.get("lines") or () if line.get("product")]}


def draft(ctx, values) -> dict:
    """答完了：不建任何东西，只记下「方向@答案摘要」给复核与确定用（上一次的草稿号在 ``ctx["draft"]``，也只是字符串，不用作废）。
    调整一行都没有时退回「增加」那一步。"""
    action = str(values.get("action") or NEW)
    if action != NEW:
        digest = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]
        return {"draft": f"{action}{DRAFT_SEP}{digest}"}
    if _direction(ctx) == "adjust" and not (values.get("plus") or values.get("minus")):
        return {"returned": {"plus": {"reason": NO_LINES, "text": _("Provide at least one line item")}}}
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"draft": f"{_direction(ctx)}{DRAFT_SEP}{digest}"}


def _line(ctx, key, value, step=None):
    return {"key": key, "label_key": f"guide.step.{ctx.get('business')}.{key}", "value": value, **({"step": step} if step else {})}


def _table(ctx, key, rows, labels):
    found = {row["code"]: row for row in _checked_codes(ctx, [row["code"] for row in rows])["options"]}
    return {"key": key, "label_key": f"guide.step.{ctx.get('business')}.{key}", "step": key,
            "rows": [{"code": row["code"], "name": (found.get(row["code"]) or {}).get("name") or row["code"],
                      "amount": str(row["amount"]), **({"note": labels[row["code"]]} if labels.get(row["code"]) else {})}
                     for row in rows]}


def _review_action(ctx, draft, action) -> dict:
    """对已有单的操作的复核：做什么、哪一张（单号 · 日期 · 仓）、要加的附件份数 / 要移除的附件。"""
    answers = _answers(ctx)
    out = {"version": draft, "ready": True, "problem": "", "problem_text": "", "lines": [], "tables": [], "total": ""}
    out["lines"].append(_line(ctx, "action", _(ACTION_WORDS[action]), "action"))
    business = next((key for key, value in DIRECTIONS.items() if value == _direction(ctx)), "")
    out["lines"].append(_line(ctx, "direction", _(f"guide.business.{business}") if business else "", "direction"))
    shown = next(iter(entry_options(ctx, codes=[answers.get("item")])["options"]), None) if answers.get("item") else None
    if not shown:
        out.update(ready=False, problem="not offered")
    out["lines"].append(_line(ctx, "item", " · ".join(part for part in ((shown or {}).get("name"), (shown or {}).get("note")) if part)
                              or str(answers.get("item") or ""), "item"))
    if action == ATTACH and answers.get("file"):
        out["lines"].append(_line(ctx, "file", str(len(answers["file"])), "file"))
    if action == DETACH and answers.get("files"):
        names = {row["code"]: row["name"] for row in entry_file_options(ctx, codes=answers["files"])["options"]}
        out["lines"].append(_line(ctx, "files", ", ".join(names.get(code, code) for code in answers["files"]), "files"))
    return out


def review(ctx, draft) -> dict:
    """复核卡：日期、仓、调入仓、用途、备注、附件份数；物料各行（物料 · 仓库、数量，按台的列出台），单价各行。每行指回那一步。"""
    if _action(ctx) != NEW:
        return _review_action(ctx, draft, _action(ctx))
    answers = _answers(ctx)
    direction = _direction(ctx)
    warehouses = {row["code"]: row["name"] for row in _warehouses(ctx)}
    out = {"version": draft, "ready": True, "problem": "", "problem_text": "", "lines": [], "tables": [], "total": ""}
    out["lines"].append(_line(ctx, "day", answers.get("day") or (day_default(ctx) or {}).get("value") or "", "day"))
    warehouse = _default_warehouse(ctx)
    out["lines"].append(_line(ctx, "warehouse", warehouses.get(warehouse) or warehouse, "warehouse"))
    if direction == "transfer":
        target = str(answers.get("to_warehouse") or "")
        out["lines"].append(_line(ctx, "to_warehouse", warehouses.get(target) or target, "to_warehouse"))
    departments = {row["code"]: row["name"] for row in _departments(ctx)}
    if departments:
        chosen = str(answers.get("department") or (department_default(ctx) or {}).get("value") or NO_DEPARTMENT)
        out["lines"].append(_line(ctx, "department", departments.get(chosen) or chosen, "department"))
    if answers.get("purpose"):
        out["lines"].append(_line(ctx, "purpose", _(f"stock.purpose.{answers['purpose']}"), "purpose"))
    if answers.get("note"):
        out["lines"].append(_line(ctx, "note", answers["note"], "note"))
    for key in PHOTO_STEPS.values():
        if answers.get(key):
            out["lines"].append(_line(ctx, key, str(len(answers[key])), key))
    if answers.get("file"):
        out["lines"].append(_line(ctx, "file", str(len(answers["file"])), "file"))
    serial_notes = {}
    for line, row in zip(_lines(ctx, answers), [row for key in ("rows", "plus", "minus") for row in answers.get(key) or ()]):
        units = [unit.get("serial_no") or unit.get("serial") for unit in line.get("serials") or ()]
        if units:
            serial_notes[row["code"]] = ", ".join(str(unit) for unit in units if unit)
    # 单价自动定、人没动时答案里没有它：照引擎交给确定的值（`steps.final_values`：答的优先、否则已定的）列出来，点那张表回那一步可改
    priced = answers.get("prices") or ((price_default(ctx) or {}).get("value") if _direction(ctx) in ("in", "adjust") else None)
    with _acting(ctx):
        for key, rows in (("rows", answers.get("rows")), ("plus", answers.get("plus")), ("minus", answers.get("minus")),
                          ("prices", priced)):
            if rows:
                notes = serial_notes if key != "prices" else {}
                out["tables"].append(_table(ctx, key, rows, notes))  # loop-query: 最多四张表（物料 / 增加 / 减少 / 单价），每张按码核一次
    return out


def note(ctx, draft) -> str:
    """确定卡问句下面那行事实：会动到哪家公司（单据写进这家公司的仓，过账后排队写 Express）。"""
    company = _company(ctx)
    return str(frappe.db.get_value("ERP Company", company, "company_name") or company) if company else ""


def _dedupe_key(consent) -> str:
    """幂等键：「运行 + 版本」（同意凭证 ``guide:<运行>:<版本>``，页面上点的这一下）。"""
    return "cc:" + str(consent or "")


def _step_of(ctx, error) -> str:
    text = str(error or "")
    step = next((step for message, step in _STEP_OF_ERROR if text.startswith((message, _(message)))), "")
    if step == "units":
        return _units_step_for_error(ctx)
    if step == "photos" and _direction(ctx) == "adjust":
        step = "plus_photos" if _answers(ctx).get("plus_photos") else "minus_photos"
    if step == "to_warehouse" and _direction(ctx) != "transfer":
        step = "warehouse"
    return step or ("plus" if _direction(ctx) == "adjust" else "rows")


def _units_step_for_error(ctx) -> str:
    """按台的错退回哪一道：调整里有减少的台先退减少（出台核仓最常拒），否则增加。"""
    if _direction(ctx) != "adjust":
        return "units"
    return "minus_units" if _answers(ctx).get("minus_units") else "plus_units"


def _confirm_action(ctx, values, action) -> dict:
    """对已有单：确定前按同一判据再核一次这张单（状态变了退回选单那一步），再调网页同一个接口；服务拒了整笔回滚、原因照服务原话。"""
    from pearnly_core.assistant import files as chat_files
    from pearnly_erp_portal.express import conversation
    from pearnly_erp_portal.inventory import api
    from pearnly_erp_portal.printing import pdf

    name = str(values.get("item") or "")
    with _acting(ctx), _conversation(ctx), conversation.for_session(str(ctx.get("session") or "")):
        shown = next(iter(entry_options(ctx, codes=[name])["options"]), None)
        if not shown:
            return {"returned": {"item": {"reason": "not offered"}}}
        try:
            if action == VOID:
                api.api_void_stock_entry(name=name)
                return {"status": "entered", "name": name, "label": shown["name"], "voided": 1}
            if action == SUBMIT_DRAFT:
                writes.write(api.api_submit_stock_entry, name=name)
                return {"status": "entered", "name": name}
            if action == DELETE_DRAFT:
                writes.write(api.api_delete_stock_entry_draft, name)
                return {"status": "entered", "deleted": 1, "label": shown["name"]}
            if action == ATTACH:
                writes.write(api.api_add_stock_entry_files, name, json.dumps(_stored_files(ctx, values.get("file") or ())))
                return {"status": "entered", "label": shown["name"]}
            if action == DETACH:
                for file in values.get("files") or ():
                    writes.write(api.api_remove_stock_entry_file, name, str(file))  # loop-query: 选了的那几份附件，每份同网页一次
                return {"status": "entered", "deleted": len(values.get("files") or ()), "label": shown["name"]}
            if action == PRINT:
                filename = f"{str(shown['name']).replace('/', '-')}.pdf"
                print_format = PRINT_FORMATS[frappe.db.get_value(DOCTYPE, name, "direction")]
                path = chat_files.add_to_conversation(filename, pdf.format_pdf(DOCTYPE, name, print_format), pdf.PDF)
                return {"status": "entered", "label": shown["name"],
                        "files": [{"file": chat_files.resolve(path), "name": str(path).rsplit("/", 1)[-1] or filename}]}
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            writes.busy(error)
            frappe.db.rollback()
            frappe.clear_messages()
            return {"returned": {"item": {"reason": REFUSED, "text": reasons.said(error)}}}
    return {"returned": {"action": {"reason": "not offered"}}}


def confirm(ctx, values, draft, consent) -> dict:
    """点了「确定」：同一键（运行 + 版本）已建过就回那一张；否则存附件、`api_create_stock_entry(submit=1)`（同网页提交）。
    服务拒了（仓、数量、按台、附件）整笔回滚、退回对应那一步，原因照服务原话。

    建单、提交时带着这段对话（同采购 / 销售引导 `express.guide_documents`）：提交即排直写（`express.push.queue`）时按本对话账套
    记在单上，后台写账也按这段对话准备；不带的话单上不记、后台按单据日期另挑一本（12-03 拼车真机：对话选 TEST2，入库单写进了 TEST）。"""
    from pearnly_erp_portal.express import conversation
    from pearnly_erp_portal.inventory import api

    if str(values.get("action") or NEW) != NEW:
        return _confirm_action(ctx, values, str(values.get("action")))

    direction = _direction(ctx)
    key = _dedupe_key(consent)
    with _acting(ctx), _conversation(ctx), conversation.for_session(str(ctx.get("session") or "")):
        existing = frappe.db.get_value(DOCTYPE, {"dedupe_key": key}, ["name", "doc_no", "status"], as_dict=True)
        if existing:
            return {"status": "entered", "name": existing["name"], "docnum": existing["doc_no"] or existing["name"]}
        try:
            files = _stored_files(ctx, values.get("file") or ())
            made = api.api_create_stock_entry(
                direction=direction, posting_date=values["day"], warehouse=_default_warehouse(ctx),
                **({"to_warehouse": values.get("to_warehouse")} if direction == "transfer" else {}),
                **({"purpose": values["purpose"]} if values.get("purpose") else {}),
                **({"department": "" if values["department"] == NO_DEPARTMENT else values["department"]}
                   if values.get("department") else {}),
                reason=values.get("note") or None, lines=_with_photos(ctx, _lines(ctx, values)), submit=1, dedupe_key=key, attachments=files)
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            from pearnly_core.transaction import conflicts

            if conflicts.is_busy(error):
                raise  # 等锁超时不是哪一步填错：交回引导停在确认步、用原按钮再交（`guide.run._busy_back`，12-02）
            frappe.db.rollback()
            frappe.clear_messages()
            return {"returned": {_step_of(ctx, error): {"reason": REFUSED, "text": reasons.said(error)}}}
    return {"status": "entered", "name": made["name"], "docnum": made.get("doc_no") or made["name"]}


# Express 写入状态 → 结果卡的状态（同收款引导：已写 / 排队；停下要人选、失败、对不上的给原因）；没接写账的单（空）照已提交
RESULT = {"written": "entered", "detached": "entered", "": "entered", "queued": "queued"}


def result(ctx, draft) -> dict | None:
    """结果卡一行：ERP 单号 + Express 写入状态与单号（同网页列表 ``ledger_state / ledger_docnum``）；排队中页面过一会儿再取。"""
    done = ctx.get("done") or {}
    if isinstance(done, dict) and _action(ctx) not in (NEW, SUBMIT_DRAFT, VOID):
        # 删草稿、附件、打印：照确定那一下的回包画（共用 form_result：名字是单号、删了几份、带文件）
        from pearnly_core.assistant.guide import form_result

        return form_result.result(ctx, draft)
    name = done.get("name") if isinstance(done, dict) else None
    if not name:
        return None
    row = frappe.db.get_value(DOCTYPE, name, ["doc_no", "status", "ledger_state", "ledger_docnum", "ledger_reason"], as_dict=True)
    if not row:
        return None
    from pearnly_erp_portal.express import contracts as ledger, pending

    state = row.get("ledger_state") or ""
    status = RESULT.get(state, "failed")
    if status == "failed" and ledger.ledger_word(state, row.get("ledger_reason")) == ledger.ENTERING:
        # 停下但每分钟会自己再试的（主档在读、没有可写的电脑…）：同网页列表的状态词「录入中」，不是失败
        status = "queued"
    out = {"status": status, "name": name, "docnum": " · ".join(part for part in (row.get("doc_no") or name, row.get("ledger_docnum"))
                                                                 if part),
           "doc_no": row.get("doc_no") or name, "ledger_state": state, "ledger_docnum": row.get("ledger_docnum") or ""}
    if done.get("voided"):
        # 作废：结果卡说「已作废」（同单据卡作废）；已写进 Express 的作废原单在 Express 原生作废那条队列上，不在这里等
        return {**out, "status": "entered", "reason_text": _("trade.state.void")}
    if status == "queued" and state == "queued":
        # 真在排队写（电脑会来领）才转圈等；停下自己再试的（主档在读、没有可写的电脑）可能等很久，只写「录入中」与原因、不转圈
        out["wait"] = True
    if row.get("ledger_reason") and status in ("failed", "queued") and state:
        # 原因码 → 网页单据页同一张词条表（`express.pending.reason_label`），不直接出码
        out["reason_text"] = pending.reason_label(state, row["ledger_reason"])
    return out
