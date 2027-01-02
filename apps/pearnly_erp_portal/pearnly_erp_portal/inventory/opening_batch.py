"""Review and atomically initialize existing products' stock (product × warehouse) once."""
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import re

import frappe
from frappe import _
from frappe.utils import nowdate

from pearnly_core import browser_text
from pearnly_erp_portal.access import guard
from pearnly_erp_portal.inventory import access, contracts, opening_workbook, serials, stock, warehouses
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.masters import access as master_access

INVALID_ROW = "Check the opening stock row"
NUMBER_REQUIRED = "Opening quantity and unit cost are required and must be non-negative"
PRECISION_INVALID = "Opening quantity supports six decimal places and unit cost supports two"
ALREADY_INITIALIZED = "This product is already initialized in this warehouse; use a stock adjustment"
HAS_HISTORY = "This product already has stock movements in this warehouse; use a stock adjustment"
STALE_REVIEW = "Opening stock changed. Preview the rows again before submitting."
TRACKED = "Products tracked by unit change stock only through documents with units"
PRODUCT_FIELDS = "name, product_name, code, internal_code, express_code, barcode, base_unit, unit, is_active, express_company, track_serial"
FILE_ERRORS = {
    "file_too_large": "The opening stock file is too large",
    "file_invalid": "That file could not be read; please use the template",
    "headers_invalid": "Use unique opening stock columns, including a product identifier, quantity and unit cost",
    "sheet_invalid": "Use one worksheet for opening stock",
    "too_many_rows": "That file has too many rows",
    "formula_invalid": "Opening stock files cannot contain formulas or error cells",
    "identifier_text_required": "Keep product IDs, codes and barcodes as text in the opening stock file",
    "empty": "That file has no rows",
}


def require_batch_access():
    guard.require("inventory.read")
    guard.require("stock.in")


def _text(value):
    return "" if value is None else str(value).strip()


def _number(value, places):
    if value is None or isinstance(value, bool) or not str(value).strip():
        raise ValueError(NUMBER_REQUIRED)
    try:
        number = Decimal(str(value).strip())
        if not number.is_finite() or number < 0 or number >= Decimal("1000000000000"):
            raise ValueError(NUMBER_REQUIRED)
        if number != number.quantize(Decimal(1).scaleb(-places)):
            raise ValueError(PRECISION_INVALID)
        if Decimal(str(float(number))) != number:
            raise ValueError("The opening stock value is too large to preserve its decimal precision")
        return number.quantize(Decimal(1).scaleb(-places))
    except InvalidOperation:
        raise ValueError(NUMBER_REQUIRED) from None


def _context(warehouse, as_of_date, *, current=False):
    value = str(as_of_date or "")
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) or date.fromisoformat(value) > date.fromisoformat(nowdate()):
            raise ValueError
    except ValueError:
        frappe.throw(_("Use a valid opening date that is not in the future"))
    company = companies.active_company()
    # 接了 Express 的公司：期初就是 Express 的（同步按 Express 的各仓结存对齐），不在 ERP 录（出入库第一期，10-25）
    from pearnly_erp_portal.express import push as express_push

    if express_push.linked(company):
        frappe.throw(_("Opening stock is read from Express"), frappe.PermissionError)
    if not _text(warehouse):
        frappe.throw(_("Pick a warehouse"))
    if current:
        rows = frappe.db.sql(
            "select name, company, is_active from `tabERP Warehouse` where name=%s for update",
            (warehouse,), as_dict=True)
        if not rows or rows[0].company != company or not rows[0].is_active:
            frappe.throw(_("Warehouse not found"))
    else:
        warehouse = warehouses.required(warehouse, company=company)
    return {"company": company, "warehouse": warehouse, "as_of_date": value}


def _rows(value):
    if isinstance(value, str):
        value = frappe.parse_json(value)
    if not isinstance(value, list) or not value or len(value) > opening_workbook.MAX_ROWS:
        frappe.throw(_("Provide between 1 and 5000 opening stock rows"))
    return value


def _catalog(rows, *, names=None):
    if names is not None:
        if not names:
            return []
        # Stable product locks were acquired first. This is a current read, not
        # the repeatable-read snapshot established by initial validation.
        return frappe.db.sql("select " + PRODUCT_FIELDS + " from `tabERP Product` where name in %(names)s order by name for update",
                             {"names": tuple(sorted(names))}, as_dict=True)
    keys = {field: tuple(sorted({_text(row.get(field)) for row in rows if isinstance(row, dict) and _text(row.get(field))}))
            for field in ("product", "product_code", "internal_code", "barcode")}
    # 编码一列认系统编码，也认内部编码（主会话 10-26；Express 商品的内部编码就是 Express 编码）
    clauses = [column + " in %(" + field + ")s" for field, column in
               (("product", "name"), ("product_code", "code"), ("product_code", "internal_code"),
                ("product_code", "express_code"), ("internal_code", "internal_code"), ("internal_code", "express_code"),
                ("barcode", "barcode")) if keys[field]]
    if not clauses:
        return []
    return frappe.db.sql("select " + PRODUCT_FIELDS + " from `tabERP Product` where " + " or ".join(clauses),
                         keys, as_dict=True)


def _product(row, catalog, company=None):
    """只认这家公司 Express 的档和本地档（编码、条码不再全租户唯一，别家公司的同码商品不算歧义，10-24 集成核对）。"""
    matched = []
    for field, columns in (("product", ("name",)), ("internal_code", ("internal_code", "express_code")),
                           ("product_code", ("code", "internal_code", "express_code")), ("barcode", ("barcode",))):
        value = _text(row.get(field))
        if value:
            # 编码一列：系统编码对上的先认，对不上再认内部编码（同一件商品两样都对上不算歧义）
            candidates = []
            for column in columns:
                candidates = list({product.name: product for product in catalog if product.get(column) == value
                                   and master_access.usable(product.get(master_access.OWNER), company)}.values())
                if candidates:
                    break
            if len(candidates) != 1:
                raise ValueError("Product not found or its identifiers are ambiguous")
            matched.append(candidates[0])
    if not matched:
        raise ValueError("Choose an existing product for opening stock")
    if len({product.name for product in matched}) != 1:
        raise ValueError("The product identifiers refer to different products")
    product = matched[0]
    if not product.is_active:
        raise ValueError("Product is disabled")
    return product


HISTORY_CHUNK = 500


def _history(places, *, current) -> dict:
    """这些位置（物料 × 仓）放过的期初、有没有流水、结存，一次取齐：``{(物料, 仓): {openings, moved, balances}}``。``current``：提交时
    读此刻的（物料已锁住，别人动不了）。"""
    places = sorted(set(places))
    out = {place: {"openings": [], "moved": False, "balances": []} for place in places}
    suffix = " for update" if current else ""
    for start in range(0, len(places), HISTORY_CHUNK):
        part = places[start:start + HISTORY_CHUNK]
        wanted = {"products": tuple({product for product, _warehouse in part}), "warehouses": tuple({warehouse for _product, warehouse in part})}
        where = " where product in %(products)s and warehouse in %(warehouses)s"
        for field, query in (
                ("openings", "select product, warehouse, name, as_of_date, qty, unit_cost, posted_qty from `tabERP Stock Opening`"),
                ("balances", "select product, warehouse, qty_on_hand, value, cost_known from `tabERP Stock Balance`")):
            for row in frappe.db.sql(query + where + suffix, wanted, as_dict=True):  # loop-query: 每 HISTORY_CHUNK 个位置一次
                if (row.product, row.warehouse) in out:
                    out[row.product, row.warehouse][field].append(row)
        for place in frappe.db.sql("select distinct product, warehouse from `tabERP Stock Movement`" + where + suffix, wanted):  # loop-query: 同上
            if tuple(place) in out:
                out[tuple(place)]["moved"] = True
    return out


def _position(row, context, history):
    found = history[row["product"], row["warehouse"]]
    if found["openings"]:
        previous = found["openings"][0]
        if (len(found["openings"]) != 1 or str(previous.as_of_date) != context["as_of_date"]
                or contracts.d(previous.qty) != row["qty"] or contracts.d(previous.unit_cost) != row["unit_cost"]
                or contracts.d(previous.posted_qty) != row["qty"]):
            raise ValueError(ALREADY_INITIALIZED)
        return "skipped"
    if found["moved"] or any(contracts.d(one.qty_on_hand) or contracts.d(one.value) or one.cost_known for one in found["balances"]):
        raise ValueError(HAS_HISTORY)
    return "ready"


def _row_warehouse(value, context, *, current):
    """这一行的仓（按行选仓，11-19）：空着用表头的仓；写了就要是这家公司启用的仓，认不到记成这一行的错（预览照常出，整批不因它
    失败）。``current``：提交时照样核。"""
    if not _text(value) or _text(value) == context["warehouse"]:
        return context["warehouse"]
    try:
        return warehouses.required(_text(value), company=context["company"])
    except Exception:  # noqa: BLE001 - 认不到的仓记成这一行的错，整批预览照常出
        frappe.clear_messages()
        raise ValueError("Warehouse not found") from None


def _unit(row, product, context, numbers):
    """按台的公司里按台管理的商品：这一行是一台（主号必填、数量 1、号码不重、没登记过）。别的商品号码三格不看。
    回 True 表示这一行是一台（岳父 10-25：期初表并入按台，不必另走「按台期初登记」）。"""
    if not (product.get("track_serial") and companies.unit_tracking(context["company"])):
        row.update(serial_no="", secondary_no="", color="")
        return False
    number = serials.clean(row.get("serial_no"), serials.MAX_NO).upper()
    row.update(serial_no=number, secondary_no=serials.clean(row.get("secondary_no"), serials.MAX_NO),
               color=serials.clean(row.get("color"), serials.MAX_COLOR))
    if not number:
        raise ValueError(TRACKED)  # 按台管理的商品没写号：要一台一行（或走「按台期初登记」）
    if number in numbers:
        numbers[number].update(status="error", error=_(serials.DUPLICATE))
        raise ValueError(serials.DUPLICATE)
    numbers[number] = row
    if frappe.db.exists(serials.DOCTYPE, {"serial_key": serials.key(context["company"], number)}):
        raise ValueError(serials.DUPLICATE)
    # 车架号、发动机号与商品的码同一个命名空间（主会话 10-26）：预览就核，别等提交时整批失败
    from pearnly_erp_portal.products import codes

    for value in (number, row["secondary_no"]):
        if value:
            try:
                codes.assert_free(value, owner=context["company"])
            except Exception as error:  # noqa: BLE001 - frappe.throw 的校验错：整批预览照常出，错误落在这一行
                frappe.clear_messages()
                raise ValueError(str(error)) from None
    return True


def _unit_positions(groups, context, history):
    """一个位置（商品 × 仓）上的几台合成一笔期初：台数就是期初数量，单位成本要一样；位置能不能开账同普通行。"""
    for (product, warehouse), group in groups.items():
        live = [row for row in group if not row["error"]]
        if not live:
            continue
        costs = {row["unit_cost"] for row in live}
        try:
            if len(costs) != 1:
                raise ValueError(INVALID_ROW)
            status = _position({"product": product, "warehouse": warehouse,
                                "qty": Decimal(len(live)), "unit_cost": costs.pop()}, context, history)
        except ValueError as error:
            for row in live:
                row.update(status="error", error=_(str(error)))
            continue
        for row in live:
            row["status"] = status


BEAT_ROWS = 100


def _review(rows, context, catalog, *, current=False, beat=None):
    """``beat()``：每核 :data:`BEAT_ROWS` 行叫一次——后台提交时告诉页面还在核对，不因久没进度被当成进程没了。"""
    output, seen, numbers, groups, places = [], {}, {}, {}, []
    for number, source in enumerate(rows, 1):
        if beat and number % BEAT_ROWS == 0:
            beat()
        row = {key: source.get(key) for key in ("product", "product_code", "internal_code", "barcode", "unit", "warehouse", "qty",
                                                "unit_cost", "serial_no", "secondary_no", "color")} if isinstance(source, dict) else {}
        row.update(row_number=source.get("row_number", number) if isinstance(source, dict) else number,
                   product_name="", code="", amount=None, status="error", error="")
        try:
            if not isinstance(source, dict):
                raise ValueError(INVALID_ROW)
            product = _product(row, catalog, context.get("company"))
            unit = _text(product.base_unit or product.unit)
            if not unit or (_text(row.get("unit")) and _text(row["unit"]) != unit):
                raise ValueError("Opening stock must use the product base unit")
            # 按行选仓：空着用表头的仓
            warehouse = _row_warehouse(row.get("warehouse"), context, current=current)
            row.update(product=product.name, product_name=product.product_name, code=product.code or "",
                       unit=unit, warehouse=warehouse)
            identity = (product.name, warehouse)
            if _unit(row, product, context, numbers):
                row["qty"] = _number(row.get("qty"), 6)
                row["unit_cost"] = _number(row.get("unit_cost"), 2)
                if row["qty"] != 1:
                    raise ValueError(serials.QTY_MISMATCH)
                row["amount"] = contracts.q2(row["unit_cost"])
                row["status"] = "ready"  # 位置能不能开账在整张表读完后按台数一起核（`_unit_positions`）
                groups.setdefault(identity, []).append(row)
                output.append(row)
                continue
            if identity in seen:
                previous = seen[identity]
                previous.update(status="error", error=_("Each product and warehouse may appear only once"))
                raise ValueError("Each product and warehouse may appear only once")
            seen[identity] = row
            row["qty"] = _number(row.get("qty"), 6)
            row["unit_cost"] = _number(row.get("unit_cost"), 2)
            row["amount"] = contracts.q2(row["qty"] * row["unit_cost"])
            if row["amount"] >= Decimal("1000000000000"):
                raise ValueError("The opening stock amount is too large")
            row["status"] = "ready"  # 位置能不能开账在整张表读完后一起核
            places.append(row)
        except ValueError as error:
            row.update(status="error", error=_(str(error)))
        output.append(row)
    places = [row for row in places if row["status"] != "error"]
    history = _history([*((row["product"], row["warehouse"]) for row in places), *groups], current=current)
    for row in places:
        try:
            row["status"] = _position(row, context, history)
        except ValueError as error:
            row.update(status="error", error=_(str(error)))
    _unit_positions(groups, context, history)
    return output


def _token(rows, context, note):
    secret = frappe.conf.get("encryption_key") or frappe.conf.get("db_password")
    if not secret:
        frappe.throw(_("Opening stock review is not configured"))
    payload = {**context, "site": frappe.local.site, "user": frappe.session.user, "note": _text(note),
               "rows": [{key: format(row[key], "f") if key in ("qty", "unit_cost") else row.get(key) or ""
                         for key in ("product", "unit", "warehouse", "qty", "unit_cost", "serial_no", "secondary_no",
                                     "color")} for row in rows]}
    return hmac.new(str(secret).encode(), json.dumps(payload, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()


def _result(rows, context, note):
    valid = all(row["status"] != "error" for row in rows)
    token = _token(rows, context, note) if valid else None
    total = sum((row["amount"] or Decimal(0) for row in rows), Decimal(0))
    result = [{key: (format(value, "f") if key in ("qty", "unit_cost") else float(value))
               if isinstance(value, Decimal) else value for key, value in row.items()} for row in rows]
    return {"rows": result, "valid": valid, "review_token": token, "total_value": float(total)}


def preview(*, warehouse, as_of_date, rows, note=None):
    require_batch_access()
    context = _context(warehouse, as_of_date)
    rows = _rows(rows)
    return _result(_review(rows, context, _catalog(rows)), context, note)


def _submit(*, warehouse, as_of_date, rows, note, review_token=None, legacy=False, segmented=False, progress=None):
    """``segmented``（网页期初批量，12-02 取号等锁）：每个位置一笔期初 + 一笔流水都从全站共用的编号计数器取号，几千行一个事务会让
    同站点别人建单等满 50 秒——分段提交（`pearnly_core.transaction.segments`），每段提交后重新锁住剩下的物料。可续：期初按「一个位置
    只放一次」、流水按固定的 ``client_uuid``；中途失败已放的留着，重新预览时它们显示为已有（跳过），再交只放剩下的（审核签名随之变，
    旧签名报「重新预览」）。建商品顺手放的期初、旧报表接口照旧一个事务，由调用方提交。"""
    context = _context(warehouse, as_of_date)
    rows = _rows(rows)
    catalog = _catalog(rows)
    beat = (lambda: progress(0)) if progress else None  # 核对阶段一行都还没放：只报活着
    preliminary = _review(rows, context, catalog, beat=beat)
    if any(row["status"] == "error" for row in preliminary):
        if legacy:
            frappe.throw(next(row["error"] for row in preliminary if row["status"] == "error"))
        frappe.throw(_("Fix all opening stock errors before submitting"))
    # Product locks serialize all stock writers, including the first movement.
    stock.lock_products([row["product"] for row in preliminary])
    context = _context(context["warehouse"], as_of_date, current=True)
    current_catalog = _catalog(rows, names={row["product"] for row in preliminary})
    reviewed = _review(rows, context, current_catalog, current=True, beat=beat)
    if any(row["status"] == "error" for row in reviewed):
        frappe.throw(_(STALE_REVIEW))
    if any(before["unit"] != after["unit"] for before, after in zip(preliminary, reviewed)):
        frappe.throw(_(STALE_REVIEW))
    if not legacy and (not isinstance(review_token, str) or not re.fullmatch(r"[0-9a-f]{64}", review_token) or not hmac.compare_digest(review_token, _token(reviewed, context, note))):
        frappe.throw(_(STALE_REVIEW))
    savepoint = "opening_batch_" + frappe.generate_hash(length=12)
    frappe.db.savepoint(savepoint)
    created, skipped, names, placed = 0, 0, [], 0
    # 一个位置一笔期初：普通商品一行就是一个位置；按台商品同一位置的几台合成一笔，数量 = 台数，随后逐台登记
    places = {}
    for row in reviewed:
        places.setdefault((row["product"], row["warehouse"]), []).append(row)
    groups = list(places.values())
    done = [0]

    def resume():
        """一段提交之后：重新锁住还没放的物料、开新的保存点（提交会放掉锁和保存点）。"""
        nonlocal savepoint
        stock.lock_products([group[0]["product"] for group in groups[done[0]:]])
        savepoint = "opening_batch_" + frappe.generate_hash(length=12)
        frappe.db.savepoint(savepoint)

    from pearnly_core.transaction.segments import Segments

    segment = Segments(after=resume) if segmented else None
    try:
        for group in groups:
            if segment is not None and done[0]:
                if segment.advance() and progress:  # 上一个位置放完：到段头就提交
                    progress(placed)
            done[0] += 1
            placed += len(group)
            row = group[0]
            qty = sum((item["qty"] for item in group), Decimal(0))
            name = contracts.position_name("OPN", row["product"], row["warehouse"])
            names.append(name)
            if row["status"] == "skipped":
                skipped += 1
                continue
            doc = frappe.get_doc({"doctype": "ERP Stock Opening", "product": row["product"],
                                  "warehouse": row["warehouse"],
                                  "as_of_date": context["as_of_date"], "qty": qty, "posted_qty": qty,
                                  "unit_cost": row["unit_cost"], "note": _text(note)})
            access.write_opening(doc, "insert")
            stock.apply_movement(product=row["product"], warehouse=row["warehouse"],
                                 movement_type=contracts.OPENING, qty=qty, unit=row["unit"], unit_cost=row["unit_cost"],
                                 posting_date=context["as_of_date"], posting_time="00:00:00", ref_type="opening", ref_id=doc.name,
                                 reason="opening stock", client_uuid="opening:" + hashlib.sha256(name.encode()).hexdigest(),
                                 internal=True, company=context["company"])
            for unit in group:
                if unit.get("serial_no"):
                    serials.register(product=row["product"], company=context["company"], warehouse=row["warehouse"],
                                     entry=unit, ref_type=serials.OPENING_REF, ref_id=doc.name,
                                     posting_date=context["as_of_date"], action="opening")
            created += 1
    except Exception as error:
        # InnoDB error 1213 already rolled back the whole transaction, including
        # this savepoint. Error 1020 keeps it alive and still needs our rollback.
        cause = error.__cause__ or error
        if cause.args and isinstance(cause.args[0], BaseException):
            cause = cause.args[0]
        transaction_aborted = isinstance(error, frappe.QueryDeadlockError) and cause.args and cause.args[0] == 1213
        if not transaction_aborted:
            frappe.db.rollback(save_point=savepoint)
        raise
    return {"created": created, "skipped": skipped, "openings": names}


def submit(*, warehouse, as_of_date, rows, review_token, note=None, progress=None):
    """``progress(放到第几行)``：每过一段报一次（后台提交的进度）。"""
    require_batch_access()
    return _submit(warehouse=warehouse, as_of_date=as_of_date, rows=rows, note=note, review_token=review_token, segmented=True,
                   progress=progress)


def upsert_one(*, product, warehouse, as_of_date, qty, unit_cost=None, note=None):
    """Old report API retains its authorization, but shares initialize-once rules."""
    guard.require("report.write")
    result = _submit(warehouse=warehouse, as_of_date=as_of_date,
                     rows=[{"product": product, "qty": qty, "unit_cost": unit_cost}],
                     note=note, legacy=True)
    return {"name": result["openings"][0], "qty": float(contracts.d(qty)), "unit_cost": float(contracts.d(unit_cost))}


def with_product(product, *, warehouse, rows, note=None):
    """建商品时顺手放的期初（多仓闭环 P1 G1，`products.service.create_product`）：今天、这个仓、这几行；不提交事务，由建商品的
    调用方与商品一起提交；任何一行不成就抛（整件商品不建）。"""
    return _submit(warehouse=warehouse, as_of_date=nowdate(),
                   rows=[{**row, "product": product} for row in rows], note=note, legacy=True)


def template(warehouse):
    require_batch_access()
    context = _context(warehouse, nowdate())
    kind = companies.company_type(context["company"]) if companies.unit_tracking(context["company"]) else None
    # 只列这家公司 Express 的档和本地档（几十家公司各自同步来的商品不混进来，合起来还会超过模板行数上限）
    rows = frappe.get_all("ERP Product", filters={"is_active": 1},
                          or_filters=master_access.scope_or_filters(context["company"]),
                          fields=["name", "product_name", "code", "internal_code", "express_code", "barcode", "base_unit", "unit",
                                  "category", "attribute"],
                          order_by="name", limit_page_length=opening_workbook.MAX_ROWS + 1)
    if len(rows) > opening_workbook.MAX_ROWS:
        frappe.throw(_("That file has too many rows"))
    from pearnly_erp_portal.products import categories as product_categories
    from pearnly_erp_portal.products import contracts as product_contracts

    labels = product_categories.names(row.category for row in rows)
    values = [{"product": row.name, "product_name": row.product_name, "product_code": row.code,
               "category": labels.get(row.category) or "", "attribute": row.attribute or "",
               "internal_code": product_contracts.internal_code(row),
               "barcode": row.barcode, "unit": row.base_unit or row.unit, "warehouse": "", "qty": None, "unit_cost": None}
              for row in rows]
    # 按台的公司多出号码三列：按台商品照旧一行，有几台就复制几行、各填一台的号、数量 1
    return opening_workbook.build_bytes([browser_text.label(key) for _, key in opening_workbook.field_labels(kind)], values, kind)


def read_file(file_url):
    require_batch_access()
    url = _text(file_url)
    if not url.startswith(("/files/", "/private/files/")) or ".." in url.split("/"):
        frappe.throw(_("Choose a local opening stock file"))
    name = frappe.db.get_value("File", {"file_url": url}, "name", order_by="creation desc")
    if not name:
        frappe.throw(_("Choose a file to import"))
    doc = frappe.get_doc("File", name)
    doc.check_permission("read")
    if not str(doc.file_name or "").lower().endswith(".xlsx"):
        frappe.throw(_("Use an XLSX opening stock file"))
    if (doc.file_size or 0) > opening_workbook.MAX_BYTES:
        frappe.throw(_(FILE_ERRORS["file_too_large"]))
    every = (*opening_workbook.FIELD_LABELS, *(pair for pairs in opening_workbook.UNIT_LABELS.values() for pair in pairs))
    labels = {text: field for field, key in every for text in browser_text.all_languages(key).values() if text}
    try:
        return {"rows": opening_workbook.parse_workbook(doc.get_content(encodings=()), opening_workbook.header_aliases(labels))}
    except ValueError as error:
        frappe.throw(_(FILE_ERRORS.get(str(error), FILE_ERRORS["file_invalid"])))
