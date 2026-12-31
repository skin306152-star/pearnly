"""库存流水与结存：本域的核心写入路径。

两条不变量：
1. **流水不可变** —— 只追加，不修改、不删除；冲销靠反向流水。
2. **结存由流水推出** —— `ERP Stock Balance` 是物化结果，任何时刻都能从流水重建。

数量以基准单位存（`qty_base` 带符号），入库为正、出库为负；成本未确立时金额与单价
留空而不是写 0。
"""

import frappe
from frappe import _
from frappe.utils import now, nowdate

from pearnly_core.desk import list_filters
from pearnly_erp_portal.access import guard, listing
from pearnly_erp_portal.inventory import contracts, positions, warehouses
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import contracts as product_contracts

MOVEMENT = "ERP Stock Movement"
BALANCE = "ERP Stock Balance"
PRODUCT = "ERP Product"

PRODUCT_NOT_FOUND = "Product not found"
INVALID = "Invalid value"
DUPLICATES = "This request was already recorded"


def _require(role_capability: str = "stock.write") -> None:
    guard.require(role_capability)


def _product(product: str, *, allow_inactive=False):
    if not product or not frappe.db.exists(PRODUCT, product):
        frappe.throw(_(PRODUCT_NOT_FOUND), frappe.DoesNotExistError)
    doc = frappe.get_doc(PRODUCT, product)
    if not doc.is_active and not allow_inactive:
        frappe.throw(_(PRODUCT_NOT_FOUND))
    return doc


def resolve_factor(product_doc, unit_name=None, company=None, source=None, day=None) -> tuple[str, object]:
    """返回 (基准单位, 系数)。没给单位或就是基准单位 → 1；给了别的单位必须在该商品
    的单位表里，或这家公司的人给这件商品填过换算（`products.ticket_units`），否则报错（旧线上同样口径，避免随手写个单位就把数量算错）。

    基准单位是商品的**库存单位**（`base_unit`）—— 旧线上 `services/inventory/ledger.py`
    折算成 `base_unit` 落账，`unit` 只是默认售卖单位。库存单位没填才退回售卖单位，
    免得同一批数量被解释成另一个单位。

    ``source``：这张单冲的原单（收银退货的原小票）。原单上的单位照原单过账那次的换算——人后来给物料选了单位、改了换算，退回来的仍是当时
    那么多。别的单（含采购「修改」）写着没定义过的单位照旧报错，由人改单位，不按以前的单猜（12-24）。
    """
    base = (product_doc.base_unit or product_doc.unit or "").strip()
    if not unit_name or unit_name == base:
        return base, contracts.factor(1)
    for row in product_doc.get("units") or []:
        if row.unit_name == unit_name:
            return base, contracts.factor(row.factor_to_base)
    from pearnly_erp_portal.products import ticket_units

    told = ticket_units.posted_factor(source, product_doc.name, unit_name) or \
        ticket_units.factor_of(company, product_doc.name, unit_name, base, day)
    if told:
        return base, contracts.factor(told)
    frappe.throw(_("Unit {0} is not defined on {1}").format(unit_name, product_doc.product_name or product_doc.name))


def _balance_doc(product: str, warehouse: str):
    name = contracts.position_name("BAL", product, warehouse)
    if frappe.db.exists(BALANCE, name):
        return frappe.get_doc(BALANCE, name)
    return frappe.get_doc({"doctype": BALANCE, "product": product, "warehouse": warehouse,
                           "qty_on_hand": 0, "value": 0, "unit_cost": 0, "cost_known": 0})


def current_balance(product: str, warehouse: str) -> contracts.Balance:
    name = contracts.position_name("BAL", product, warehouse)
    if not frappe.db.exists(BALANCE, name):
        return contracts.ZERO_BALANCE
    return _balance_of(frappe.db.get_value(BALANCE, name, ["qty_on_hand", "value", "unit_cost", "cost_known"], as_dict=True))


def current_balances(places) -> dict:
    """一批 ``(物料, 仓)`` 的 :func:`current_balance`（盘点表导入，一段几百行）：加锁读，拿到的是当前值。没有结存的不在里面。"""
    named = {contracts.position_name("BAL", *place): place for place in places}
    if not named:
        return {}
    return {named[row.name]: _balance_of(row) for row in frappe.db.sql(
        "select name, qty_on_hand, value, unit_cost, cost_known from `tabERP Stock Balance` where name in %s for update",
        (tuple(sorted(named)),), as_dict=True) if row.name in named}


def _balance_of(row) -> contracts.Balance:
    if not row["cost_known"]:
        return contracts.Balance(qty=contracts.d(row["qty_on_hand"]), value=None, unit=None)
    return contracts.Balance(qty=contracts.d(row["qty_on_hand"]), value=contracts.q2(row["value"]),
                             unit=contracts.q2(row["unit_cost"]))


def _save_balance(product: str, warehouse: str, balance: contracts.Balance) -> None:
    doc = _balance_doc(product, warehouse)
    doc.qty_on_hand = balance.qty
    doc.value = balance.value if balance.value is not None else 0
    doc.unit_cost = balance.unit if balance.unit is not None else 0
    doc.cost_known = 1 if balance.unit is not None else 0
    doc.last_movement_at = now()
    if doc.is_new():
        doc.insert(ignore_permissions=True)
    else:
        doc.save(ignore_permissions=True)


def apply_movement(*, product: str, warehouse: str, movement_type: str, qty, unit=None,
                   unit_cost=None, posting_date=None, posting_time=None, ref_type=None,
                   ref_id=None, doc_no=None, reason=None, client_uuid=None,
                   allow_negative=True, internal=False, allow_inactive=False,
                   company=None, system=False, base_unit_cost=None, source=None) -> dict:
    """写一笔流水并推进结存。`client_uuid` 是整请求的幂等锚：命中即原样返回，不重复记账。

    `allow_negative` 默认与旧线上一致（允许超卖，告警在上层）；要拦负库存时显式传 False。

    `base_unit_cost`：每个**基本单位**的入库成本（调拨调入用调出那一笔的单价，不再按行上单位换算）；给了就不看 `unit_cost`。

    `internal=True` 表示这是**另一个域**授权后触发的库存动作（目前是销售与退货）：
    收银员卖货要出货，但那不是在"管理库存"，所以不该要求库存岗位。调用方必须自己已经
    做过权限判断，这里不再重复要 `stock.write` —— 一个用户动作只过一道闸。

    `system=True`：没有用户动作的系统路径（Express 主档同步对齐库存）。公司必须给，按数据核（仓库属于这家公司），
    不按当前账号的可用范围核——同步以 Administrator 或排任务的人跑，停用的公司不在他们的可用范围里（10-30 事故）。

    库存只到「物料 × 仓库」（11-19 取消仓位；仓位只在盘点里记货在哪找到）。
    """
    if system and not (internal and company):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if not internal:
        _require()
    product_doc = _product(product, allow_inactive=internal and allow_inactive)
    company = company if system else _movement_company(warehouse, company, internal)
    if system or (internal and allow_inactive):
        if (warehouses.owner_of(warehouse) if system else warehouses.company_of(warehouse)) != company:
            frappe.throw(_("Warehouse not found"))
    else:
        warehouse = warehouses.required(warehouse, company=company)
    lock_products([product])

    if client_uuid:
        existing = frappe.db.get_value(MOVEMENT, {"client_uuid": client_uuid}, "name")
        if existing:
            row = frappe.db.get_value(MOVEMENT, existing, ["product", "warehouse", "qty_base"], as_dict=True)
            return {"movement": existing, "deduped": True,
                    "qty_on_hand": float(current_balance(row["product"], row["warehouse"]).qty)}

    base_unit, factor = resolve_factor(product_doc, unit, company, source, posting_date)
    try:
        base_qty = contracts.signed_base(movement_type, qty, factor)
        if base_unit_cost not in (None, ""):
            cost = contracts.d(base_unit_cost)
        else:
            cost = None if unit_cost in (None, "") else contracts.d(unit_cost) / factor
    except ValueError as exc:
        frappe.throw(_(INVALID))  # 细节是内部英文句子，不拼给用户（2026-10-09）

    warehouse_doc = frappe.db.exists("ERP Warehouse", warehouse)
    if not warehouse_doc:
        frappe.throw(_("Warehouse not found"), frappe.DoesNotExistError)

    balance = current_balance(product, warehouse)
    if not allow_negative and balance.qty + base_qty < 0:
        frappe.throw(_("Not enough stock on hand"))

    # 成本只在"入方向"参与计价；出库按当前结存单价，给了成本也不用。
    new_balance, detail = contracts.apply_move(
        balance, base_qty, unit_cost=cost if base_qty > 0 else None)

    doc = frappe.get_doc({
        "doctype": MOVEMENT,
        "posting_date": posting_date or nowdate(),
        "posting_time": posting_time,
        "movement_type": movement_type,
        "product": product,
        "warehouse": warehouse,
        "qty": qty,
        "unit": unit or base_unit,
        "factor": factor,
        "qty_base": base_qty,
        "cost_known": 1 if detail["unit_price"] is not None else 0,
        "unit_cost": detail["unit_price"] if detail["unit_price"] is not None else 0,
        "value_delta": detail["amount"] if detail["amount"] is not None else 0,
        "ref_type": ref_type,
        "ref_id": ref_id,
        "doc_no": doc_no,
        "reason": reason,
        "client_uuid": client_uuid,
        "created_by": frappe.session.user,
    })
    from pearnly_erp_portal.express import bulk

    reserved = bulk.take(MOVEMENT)  # 大单开始前预留的流水号（`documents._reserve`，12-02 取号等锁）：有就用，不再碰共用计数器
    if reserved:
        doc.name, doc.flags.name_set = reserved, True
    doc.insert(ignore_permissions=True)
    _save_balance(product, warehouse, new_balance)
    return {"movement": doc.name, "deduped": False, "qty_on_hand": float(new_balance.qty),
            "unit_cost": None if new_balance.unit is None else float(new_balance.unit),
            # 这一笔每个基本单位的计价（成本未确立为 None）：调拨调入照它入（`apply_transfer`）
            "moved_unit_cost": detail["unit_price"]}


def lock_products(products):
    # Stable lock order also protects first-ever stock in a new position.
    for product in sorted(set(products)):
        frappe.db.sql("select name from `tabERP Product` where name=%s for update", (product,))


def _movement_company(warehouse, company, internal):
    # Authorized document actions carry a saved warehouse; switching the header's
    # active company must not redirect or prevent posting/reversing that document.
    if company is None and internal and warehouse:
        return warehouses.company_of(warehouse)
    return companies.document_company(company)


def apply_lines(*, warehouse: str, movement_type: str, lines, posting_date=None,
                ref_type=None, ref_id=None, doc_no=None, reason=None, client_uuid=None,
                allow_negative=True, internal=False, company=None, units=True, source=None) -> dict:
    """整单动库存：逐行换算并落流水；首行带幂等锚，重复整单提交直接跳过。行上的仓为准，没写的用 ``warehouse``。

    `units=False`：不经按台登记 / 出台（盘点生成的物料调整单照盘点口径，盘到别处的台由盘点自己换位）。
    `source`：冲的原单（:func:`resolve_factor`）。"""
    if not isinstance(lines, list) or not lines:
        frappe.throw(_("Provide at least one line item"))

    if not internal:
        _require()
    company = _movement_company(warehouse, company, internal)
    lines = [positions.prepare(line, warehouse, company=company) for line in lines]
    lock_products([line["product"] for line in lines])
    if client_uuid and frappe.db.exists(MOVEMENT, {"client_uuid": client_uuid}):
        return {"movements": [], "updated": [], "deduped": True}
    # 按台管理的商品：台数核对、登记 / 收回 / 出台（行上的 `serials`；不开按台的商品不经这里）
    from pearnly_erp_portal.inventory import serials

    if units:
        serials.apply(lines=lines, movement_type=movement_type, ref_type=ref_type, ref_id=ref_id, company=company,
                      posting_date=posting_date, source=source)

    movements, updated = [], []
    for index, line in enumerate(lines):  # series-ok: 一张单的明细，一张单一个事务（取号等锁评估 15.1 不拆）
        result = apply_movement(
            product=line["product"], warehouse=line["warehouse"],
            movement_type=movement_type,
            qty=line["qty"], unit=line.get("unit"), unit_cost=line.get("unit_cost"),
            posting_date=posting_date, ref_type=ref_type, ref_id=ref_id, doc_no=doc_no,
            reason=reason, client_uuid=client_uuid if index == 0 else None,
            allow_negative=allow_negative, internal=True, company=company, source=source,
        )
        movements.append(result["movement"])
        updated.append({"product": line["product"], "warehouse": line["warehouse"],
                        "qty_on_hand": result["qty_on_hand"]})
    return {"movements": movements, "updated": updated, "deduped": False}


def apply_transfer(*, warehouse: str, to_warehouse: str, lines, posting_date=None, ref_type=None, ref_id=None,
                   doc_no=None, reason=None, client_uuid=None, company=None) -> dict:
    """调拨（多仓闭环 P2）：整单一个事务，每行先从调出仓出（``transfer_out``，按那个仓当前均价），再进调入仓
    （``transfer_in``，单价 = 调出那一笔的单价，成本随货走；调出那边成本未确立时不带价，按调入仓现有均价入，再没有就同样未确立，
    同退货入库口径）。按台管理的商品选中的台随行换仓。调用方（出入库单据服务）已经做过权限判断。"""
    if not isinstance(lines, list) or not lines:
        frappe.throw(_("Provide at least one line item"))
    company = _movement_company(warehouse, company, True)
    lock_products([line["product"] for line in lines])
    if client_uuid and frappe.db.exists(MOVEMENT, {"client_uuid": client_uuid}):
        return {"movements": [], "updated": [], "deduped": True}
    from pearnly_erp_portal.inventory import serials

    serials.transfer(lines=lines, warehouse=warehouse, to_warehouse=to_warehouse, ref_type=ref_type, ref_id=ref_id,
                     company=company, posting_date=posting_date)
    movements, updated = [], []
    common = {"posting_date": posting_date, "ref_type": ref_type, "ref_id": ref_id, "doc_no": doc_no, "reason": reason,
              "internal": True, "company": company}
    for index, line in enumerate(lines):  # series-ok: 一张单的明细，一张单一个事务（取号等锁评估 15.1 不拆）
        out = apply_movement(product=line["product"], warehouse=warehouse,
                             movement_type=contracts.TRANSFER_OUT, qty=line["qty"], unit=line.get("unit"),
                             client_uuid=client_uuid if index == 0 else None, **common)
        into = apply_movement(product=line["product"], warehouse=to_warehouse,
                              movement_type=contracts.TRANSFER_IN, qty=line["qty"], unit=line.get("unit"),
                              base_unit_cost=out.get("moved_unit_cost"), **common)
        movements += [out["movement"], into["movement"]]
        updated += [{"product": line["product"], "warehouse": warehouse, "qty_on_hand": out["qty_on_hand"]},
                    {"product": line["product"], "warehouse": to_warehouse, "qty_on_hand": into["qty_on_hand"]}]
    return {"movements": movements, "updated": updated, "deduped": False}


def reverse_movements(*, ref_type, ref_id, client_uuid, reason=None, company=None):
    """Internal only: caller authorizes reversal; original ledger fixes the warehouse.

    反向流水**带上原单的单据号**：收发存与库存明细的"关联单据"列显示的是 `doc_no`
    （入库 IR / 出库 IS / 采购 PE / 销售 SI 那种系统号），没有号才退回显示内部单据名。
    原先这里不传 `doc_no`，于是作废产生的那一行显示成 `SD-00286` 这种内部名 ——
    用户 2026-09-23 报"单号在收发存显示得不对"就是这一处：**同一个单据的冲销行，
    号要和原单一样**，否则报表上那笔冲销认不出是谁。
    """
    from pearnly_erp_portal.inventory import serials

    serials.reverse(ref_type, ref_id)  # 这张单动过的台先回退（卖出的台拦住进货作废）
    rows = frappe.get_all(MOVEMENT, filters={"ref_type": ref_type, "ref_id": ref_id},
                          fields=["name", "product", "warehouse", "qty_base", "doc_no"],
                          order_by="creation asc", limit_page_length=0)
    resolved_companies = {row.warehouse: warehouses.company_of(row.warehouse) for row in rows}
    if company is not None:
        company = companies.document_company(company)
        if any(owner != company for owner in resolved_companies.values()):
            frappe.throw(_("Warehouse not found"))
    lock_products([row.product for row in rows])
    for row in rows:  # series-ok: 一张单的明细，一张单一个事务（取号等锁评估 15.1 不拆）
        apply_movement(product=row.product, warehouse=row.warehouse,
                       movement_type=contracts.ADJUST, qty=-contracts.d(row.qty_base),
                       ref_type="void", ref_id=ref_id, doc_no=row.doc_no, reason=reason,
                       client_uuid=f"{client_uuid}:{row.name}", internal=True, allow_inactive=True,
                       company=resolved_companies[row.warehouse])


def _qty_matches(qty, op, value) -> bool:
    """按**原生筛选给的那个比较符**比数量（`在库数量 <= 0` = 缺货、`!= 0` = 不显示零库存）。

    比较符是白名单：认不出来的一律当"没这个条件"（宁可多给一行，也不要静默把列表清空）。
    """
    if not op or value in (None, ""):
        return True
    try:
        want = float(value)
        have = float(qty)
    except (TypeError, ValueError):
        return True
    return {
        "<": have < want, "<=": have <= want, ">": have > want, ">=": have >= want,
        "=": have == want, "==": have == want, "!=": have != want,
    }.get(str(op).strip(), True)


def _company_totals(products) -> dict:
    """这几件商品在当前公司所有仓里的合计在库（低库存按合计比，多仓闭环 P4；不跟页面的仓库筛选）。"""
    from frappe.query_builder.functions import Sum

    names = warehouses.names_of()
    if not products or not names:
        return {}
    table = frappe.qb.DocType(BALANCE)
    # bounded: 一件商品一行，商品就是列表里已经取到的那些
    rows = (frappe.qb.from_(table).select(table.product, Sum(table.qty_on_hand).as_("qty"))
            .where(table.warehouse.isin(names)).where(table.product.isin(list(products)))
            .groupby(table.product).run(as_dict=True))
    return {row["product"]: contracts.d(row["qty"] or 0) for row in rows}


def _overview_rows(*, warehouse=None, q=None, include_zero=False, only_low=False,
                   qty_op=None, qty_value=None, conditions=None, product=None) -> list[dict]:
    """在库一览的全部命中行。成本按岗位遮蔽：没有成本权限的岗位拿到空值，不是 0。

    `only_low` 只留低库存与缺货，并且**隐含带上零库存** —— 缺货就是结存 0，
    否则"只看缺货"会一条都看不到。状态：这一行没货是缺货，有货时低库存按这件商品的公司合计比（`contracts.stock_status`）。
    `product`：只看这一件（按商品合计那一行点进来看各仓）。
    """
    _require("inventory.read")

    filters: dict = {}
    if product:
        filters["product"] = str(product)
    if warehouse:
        filters["warehouse"] = warehouses.resolve(warehouse, create=False) or "__missing__"
    else:
        # 看库存就是看**当前公司**那几个仓库的结存（结存按仓库记账）。
        filters.update(warehouses.scope_filter())
    # 原生筛选里「等于」以外的条件（页面 inventory.js 的仓库；数量走 qty_op）
    filters = [[key, *value] if isinstance(value, list) else [key, "=", value] for key, value in filters.items()]
    filters += list_filters.conditions(conditions, {
        "warehouse": {"column": "warehouse", "link": ("ERP Warehouse", "warehouse_name")}})
    rows = frappe.get_list(BALANCE, filters=filters,
                           fields=["name", "product", "warehouse", "qty_on_hand", "unit_cost",
                                   "value", "cost_known"],
                           order_by="modified desc", limit_page_length=0)
    products = {p["name"]: p for p in frappe.get_list(
        PRODUCT, filters={"name": ["in", [r["product"] for r in rows]] or [""]},
        fields=["name", "product_name", "code", "internal_code", "express_code", "barcode", "qr_payload", "unit",
                "base_unit", "min_stock",
                "is_active", "category", "attribute"],
        limit_page_length=0)}
    # 分类名称、特性/颜色（岳父 11-01）：显示、搜索、导出都带
    from pearnly_erp_portal.products import categories

    labels = categories.names(product.get("category") for product in products.values())
    for product in products.values():
        product["category_name"] = labels.get(product.get("category")) or ""
    from pearnly_erp_portal.masters import search_rules

    # 打的字按全部物料搜索框同一份字段比（`search_rules.row_matches`：名称、全部码、特性、记录号、分类名；几个词按顺序都要有）；
    # 售卖单位上的条码（箱码 / 瓶码常挂在单位上）不在行上，完全相同另查（同 `search_rules.PRODUCT_UNIT_BARCODE`）。
    wanted = " ".join(str(q or "").split())
    unit_hits = set(frappe.get_all("ERP Product Unit", filters={"barcode": wanted, "parenttype": "ERP Product",
                                                                           "parent": ["in", list(products)]},
                                   pluck="parent")) if wanted and products else set()
    names = {w["name"]: w["warehouse_name"] for w in frappe.get_list(
        "ERP Warehouse", filters={"name": ["in", [r["warehouse"] for r in rows] or [""]]},
        fields=["name", "warehouse_name"], limit_page_length=0)}
    visible = guard.cost_visible()
    totals = _company_totals({row["product"] for row in rows})
    # 用户自己按原生筛选给了数量条件时，**零库存行不能再被默认藏掉** —— 否则
    # 「在库数量 = 0」永远查不出东西（默认那套是给"平时只看有货的"用的）。
    by_qty = bool(qty_op) and qty_value not in (None, "")
    out = []
    for row in rows:
        product = products.get(row["product"]) or {}
        if q and not search_rules.row_matches(product, q, search_rules.PRODUCT) and row["product"] not in unit_hits:
            continue
        # "只看低库存/缺货"时零库存行必须在（缺货就是 0），所以那个开关隐含带上零库存。
        if not include_zero and not only_low and not by_qty and not row["qty_on_hand"]:
            continue
        if not _qty_matches(row["qty_on_hand"], qty_op, qty_value):
            continue
        min_stock = contracts.d(product.get("min_stock") or 0)
        qty_on_hand = contracts.d(row["qty_on_hand"])
        company_qty = totals.get(row["product"], qty_on_hand)
        status = contracts.stock_status(qty_on_hand, company_qty, min_stock)
        if only_low and status == "ok":
            continue
        out.append({
            # 一行的身份 = 结存行的名字（商品×仓库）。列表框架按 `name` 去重与认行，
            # 同名在这里等于"只剩一行"，所以它必须唯一。
            "name": row["name"],
            "product": row["product"], "product_name": product.get("product_name"),
            # 「条码 / 二维码」一格：没有条码就显示二维码内容（同盘点表，录制问题 #23）。
            "code": product.get("code"), "barcode": product_contracts.shown_code(product) or None,
            # 库存一览的编码栏显示内部编码（岳父 11-18；没填回落 Express 编码，同物料资料列表）
            "internal_code": product.get("internal_code") or product.get("express_code") or "",
            "category_name": product.get("category_name") or "", "attribute": product.get("attribute") or "",
            "warehouse": row["warehouse"],
            "warehouse_name": names.get(row["warehouse"]),
            # 数量是基准（库存）单位，所以这里显示库存单位 —— 与落账口径同一处。
            "unit": (product.get("base_unit") or product.get("unit") or "").strip() or None,
            "qty_on_hand": float(qty_on_hand), "min_stock": float(min_stock), "status": status,
            "company_qty": float(company_qty),
            "cost_known": bool(row["cost_known"]),
            "unit_cost": float(row["unit_cost"]) if visible and row["cost_known"] else None,
            "value": float(row["value"]) if visible and row["cost_known"] else None,
        })
    return out


# 列头排序白名单：在库一览是**先在内存里算好整批、再切片分页**的（见 `_overview_rows`），
# 所以排序也在这里做，键就是行里的字段名。
SORT_FIELDS = {
    "product_name": "product_name", "code": "code", "internal_code": "internal_code", "barcode": "barcode",
    "category_name": "category_name", "attribute": "attribute",
    "warehouse_name": "warehouse_name", "unit": "unit",
    "qty_on_hand": "qty_on_hand", "unit_cost": "unit_cost", "value": "value",
}


def _view_rows(view=None, **query) -> list[dict]:
    """按位置的命中行，或按商品合计（`view = product`；只看低库存时按商品的状态留，数量条件按合计后的数比）。"""
    if view != contracts.PRODUCT_VIEW:
        return _overview_rows(**query)
    only_low = query.pop("only_low", False)
    qty_op, qty_value = query.pop("qty_op", None), query.pop("qty_value", None)
    by_qty = bool(qty_op) and qty_value not in (None, "")
    if by_qty:
        query["include_zero"] = True  # 同 `_overview_rows` 的 by_qty：给了数量条件，零库存不能先被藏掉
    places = _overview_rows(**query)
    if by_qty:  # 别的仓有货的，它的零库存仓不参与合计：那几行成本常没确立，会把整件说成没确立
        held = {row["product"] for row in places if row["qty_on_hand"]}
        places = [row for row in places if row["qty_on_hand"] or row["product"] not in held]
    rows = [row for row in contracts.product_rows(places, cost_visible=guard.cost_visible())
            if _qty_matches(row["qty_on_hand"], qty_op, qty_value)]
    return [row for row in rows if row["status"] != "ok"] if only_low else rows


def stock_overview(*, warehouse=None, q=None, include_zero=False, only_low=False,
                   qty_op=None, qty_value=None, start=0, limit=200,
                   sort_by=None, sort_order=None, conditions=None, view=None, product=None) -> list[dict]:
    """在库一览（分页）。`limit=0` 表示不分页，整批给。`view = product` 按商品合计（多仓闭环 P4）。"""
    rows = _view_rows(view, warehouse=warehouse, q=q, include_zero=include_zero,
                      only_low=only_low, qty_op=qty_op, qty_value=qty_value, conditions=conditions, product=product)
    rows = listing.sort_rows(rows, sort_by, sort_order, SORT_FIELDS)
    start = int(start or 0)
    if not limit:
        return rows[start:]
    return rows[start:start + int(limit)]


def stock_count(*, warehouse=None, q=None, include_zero=False, only_low=False,
                qty_op=None, qty_value=None, conditions=None, view=None, product=None) -> int:
    """与列表同一套筛选的命中行数（页脚"第 N 项/共 M 项"用）。"""
    return len(_view_rows(view, warehouse=warehouse, q=q, include_zero=include_zero,
                          only_low=only_low, qty_op=qty_op, qty_value=qty_value, conditions=conditions, product=product))


def stock_totals(*, warehouse=None, q=None) -> dict:
    """在库合计：有货的 SKU 数、库存金额、低库存数、缺货数。

    与旧线上库存页那四个数同一口径：缺货/低库存要能数出 0 库存的那些行，所以这里
    **始终带零库存**统计（列表上的"显示零库存"只管列表本身）。金额按岗位遮蔽：
    没有成本权限就回 None，不回 0 —— 0 会被当成"库存一文不值"。
    """

    rows = _overview_rows(warehouse=warehouse, q=q, include_zero=True)
    visible = guard.cost_visible()
    valued = [row for row in rows if row.get("cost_known")]
    # 低库存 / 缺货按商品数（公司合计判，与「按商品」看法同一口径，多仓闭环 P4）：一件商品在两个仓都缺只算一件
    products = contracts.product_rows(rows, cost_visible=visible)
    return {
        "sku_count": len({row["product"] for row in rows if row["qty_on_hand"]}),
        "row_count": len(rows),
        "value": float(sum(row["value"] or 0 for row in valued)) if visible else None,
        "low_count": len([row for row in products if row["status"] == "low"]),
        "out_count": len([row for row in products if row["status"] == "out"]),
    }


def rebuild_balance(product: str, warehouse: str) -> dict:
    """按流水重算某一行结存。用来验"结存确实能从流水推出来"，也用于修复。"""
    _require()
    warehouse = warehouses.required(warehouse)
    lock_products([product])
    return replay_balance(product, warehouse)


def replay_balance(product: str, warehouse: str) -> dict:
    """同 :func:`rebuild_balance`，不核权限（迁移补丁等系统路径用；调用方自己锁、自己核）：这个「物料 × 仓库」的全部流水按
    日期、时间、录入先后重放成一行结存 ``BAL-物料-仓库``。"""
    movements = frappe.get_all(
        MOVEMENT, filters={"product": product, "warehouse": warehouse},
        fields=["movement_type", "qty_base", "unit_cost", "cost_known", "posting_date",
                "posting_time", "name"],
        order_by="posting_date asc, posting_time asc, creation asc", limit_page_length=0)
    balance, _rows = contracts.roll(contracts.ZERO_BALANCE, movements)
    _save_balance(product, warehouse, balance)
    return {"product": product, "warehouse": warehouse,
            "qty_on_hand": float(balance.qty),
            "unit_cost": None if balance.unit is None else float(balance.unit)}
