"""盘点（Stock Count）：一份冻结的账面快照 + 追加式盘点记录 + 差异过账。

口径照旧项目 Cowork/LINE 那套盘点的形状搬过来（`services/stocktake/*`）：

- **快照冻结**：开一个盘点任务时把当时的账面数量抄进快照行（`ERP Stock Count Item`），
  之后书面怎么变都不改它 —— 否则"差异"就没有基准。旧那边只能靠上传 Excel，因为账不在
  它手里；在 ERP 里直接从结存生成，同一件事。
- **记录是追加式的**（`ERP Stock Count Entry`）：扫一次、填一个数量就是一条记录，
  同一商品可以好几条；**实盘合计 = 未撤销记录之和**。记录可改可撤销，撤销不进合计。
  每条带 `request_id`（幂等：同一发重试不会记两笔）与 `version`（并发编辑当场拦）。
- **未盘点 ≠ 0**：没数过的行实盘留空，过账时也不动它（旧线上"未盘点项仍保留为空"）。
- **过账**把差异落成 `count` 流水、结存收敛到实盘（旧那边没有这一步，因为账在 ERP）。

照片是原生附件（挂在记录上，最多 5 张），不另存 base64。
"""

from decimal import Decimal
import hashlib
import json

import frappe
from frappe import _
from frappe.utils import flt, now

from pearnly_core.account import names as person_names
from pearnly_core.desk import list_filters, scan_codes, text_search
from pearnly_core.originals import attached
from pearnly_erp_portal.access import guard, listing, rules
from pearnly_erp_portal.masters import access as company_access
from pearnly_erp_portal.masters import document_search, link_search, search_rules
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.inventory import stock as stock_service
from pearnly_erp_portal.express import bulk
from pearnly_erp_portal.inventory import count_import, count_live, count_state, documents as stock_documents, positions, warehouses
# 商品域只管纯规则的 contracts（不依赖框架、IO 或上层流程）：盘点要照它的口径
# 决定"表上那一列显示条码还是二维码内容"。这是单向依赖，products 不认识 inventory。
from pearnly_erp_portal.products import categories as product_categories
from pearnly_erp_portal.products import photos as product_photos
from pearnly_erp_portal.products import stock_card as product_cards
from pearnly_erp_portal.products import contracts as product_contracts

COUNT = "ERP Stock Count"
ITEM = "ERP Stock Count Item"
ENTRY = "ERP Stock Count Entry"
PRODUCT = "ERP Product"
BALANCE = "ERP Stock Balance"

PHOTO_LIMIT = 5

NOT_FOUND = "Stock count not found"
TITLE_REQUIRED = "A stock count needs a name"
CLOSED = "This stock count is closed"
POSTED = "This stock count is already posted"
ITEM_NOT_FOUND = "That row is not part of this stock count"
# 这句英文与术语表里同义的 `No product matches that code`（`stock.count.problemCode`）有意错开：同一句英文挂在几条译文不一致的
# 词条上时，生成脚本不补"英文原文"那一行，服务端这句就会直出英文。译文照盘点那一条给。
CODE_NOT_FOUND = "No product matches this code"
QUANTITY_REQUIRED = "Enter a quantity"
VERSION_STALE = "This entry changed underneath you; reload and try again"
REQUEST_CONFLICT = "That submission was already used for a different entry"
PHOTO_LIMIT_ERROR = "At most {0} photos per entry"
CODE_REQUIRED = "Scan or enter a code"
NAME_REQUIRED = "A product needs a name"
# 盘点行的来源（`row_origin`，空 = 账上快照）：盘点时补的已有商品 / 当场新建的 / 停用后又盘到的（过账时自动启用）
ADDED, NEW, REACTIVATED = "added", "new", "reactivated"


# ── 取数 ────────────────────────────────────────────────────────────────────


def _get(name) -> "frappe.Document":
    if not name or not frappe.db.exists(COUNT, name):
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    doc = frappe.get_doc(COUNT, name)
    company_access.require_warehouse(doc.warehouse)
    return doc


def _item(name: str) -> dict:
    row = frappe.db.get_value(ITEM, name, "*", as_dict=True)
    if not row:
        frappe.throw(_(ITEM_NOT_FOUND), frappe.DoesNotExistError)
    _get(row["count"])
    company_access.require_warehouse(row["warehouse"])
    return row


def _qty(value, *, field="Quantity") -> Decimal:
    try:
        number = Decimal(str(value).strip())
        if not number.is_finite():
            raise ValueError("non-finite quantity")
        return number
    except Exception:
        frappe.throw(_("Invalid value: {0}").format(field))


def products_of_code(code: str, company: str | None = None) -> list:
    """扫到的码 → 命中的商品（码的命名空间，`products.codes`）：系统编码 / 内部编码 / Express 编码 / 条码 / 二维码内容 /
    售卖单位条码都认。给了 ``company``（这份盘点仓库所属的公司）就只认这家公司 Express 的档和本地档。"""
    from pearnly_erp_portal.products import codes

    if scan_codes.web_address(code):
        return []  # 网址不是商品码：查码的入口自己先说「这不是商品条码」（`lookup_count`、LINE 页、导入）
    found = codes.candidates(code, company)
    if found:
        return found
    # 停用商品的码（多仓评估问 8）：照样认出这件商品记数，过账时自动重新启用；不新建重复码
    return codes.candidates(code, company, active_only=False)


def product_of_code(code: str, company: str | None = None) -> dict | None:
    """扫到的码 → 那一件商品；认不到回 None；命中几件（存量里撞了的码）报错让人挑，不默认挑一个（主会话 10-26）。"""
    found = products_of_code(code, company)
    if len(found) > 1:
        frappe.throw(_("Several matches found for {0}. Please select a record.").format(str(code).strip()))
    return frappe.db.get_value(PRODUCT, found[0]["name"], "*", as_dict=True) if found else None


UNIT_BY_UNIT = "Count products tracked by unit one unit at a time"
UNIT_COUNTED = "This unit has been counted"


def per_unit(product, company) -> bool:
    """这件商品在这家公司按台盘：商品开了按台、公司是按台的类型（普通公司一律按数量盘，用户 10-29）。"""
    return bool(product and product.get("track_serial")) and companies.unit_tracking(company)


def _listed_statuses(serials) -> list:
    """上传的表里写到的台认哪几种状态：在库、已售、已出库；作废的不认（同 `serials.lookup` 不给状态时）。"""
    return [serials.IN_STOCK, serials.SOLD, serials.ISSUED]


def unit_of_code(code, company, listed=()):
    """盘点扫到的号是不是一台在库的车（按台管理，`inventory.serials.lookup`）：认到唯一一台回它，认不到回 None，认出几台报错让人挑。
    普通公司不按号认台。"""
    from pearnly_erp_portal.inventory import serials

    if not companies.unit_tracking(company):
        return None
    # 上传的表里写到的台（``listed``）：表是账本，盘的过程中卖掉、出库了也照样认；末 8 位和表外在库的撞了照旧让人挑
    mine = [unit for unit in serials.lookup(code, company) if unit.name in listed] if listed else []
    from pearnly_erp_portal.products import gs1

    scanned = gs1.lookup(code)["serial"] or code  # 扫的是 GS1 码：按里面的序列号比
    whole = [unit for unit in mine if any(text_search.same(number, scanned) for number in (unit.serial_no, unit.secondary_no) if number)]
    # 号码完全对上表里那台的就是它，不和只对上末 8 位的一起算撞号
    units = whole or list({unit.name: unit for unit in [*mine, *serials.lookup(code, company, statuses=(serials.IN_STOCK,))]}.values())
    if len(units) > 1:
        frappe.throw(_("Several matches found for {0}. Please select a record.").format(code))
    return units[0] if units else None


def _unit_product(unit, listed) -> dict:
    """这一台算哪件物料：上传的表里写到的，以它所在那一行为准（作废后换了物料重登也还是那一行的）；其余按台自己的。"""
    row = listed.get(unit.name) if listed else None
    if row:
        return frappe.db.get_value(PRODUCT, frappe.db.get_value(ITEM, row, "product"), "*", as_dict=True)
    return frappe.db.get_value(PRODUCT, {"name": unit.product, "is_active": 1}, "*", as_dict=True)


def _scanned(code, product, serial, company, listed=()):
    """录一条盘点之前认出 (商品, 台)：编码 / 条码认商品；认不到再按号认台。按台管理的商品必须认到台。"""
    from pearnly_erp_portal.inventory import serials

    unit = None
    if serial and companies.unit_tracking(company):
        unit = frappe.db.get_value(serials.DOCTYPE, {"name": serial, "company": company, "status": ["in", _listed_statuses(serials) if serial in listed else [serials.IN_STOCK]]},
                                   ["name", "product", "serial_no", "secondary_no", "color", "warehouse"], as_dict=True)
        if not unit:
            frappe.throw(_(CODE_NOT_FOUND))
    found = None
    if not unit and code:
        found = product_of_code(code, company)
        if not found:
            unit = unit_of_code(code, company, listed)
    if unit:
        found = _unit_product(unit, listed)
    elif not found and product:
        found = frappe.db.get_value(PRODUCT, {"name": product}, "*", as_dict=True)
    if not found:
        frappe.throw(_(CODE_NOT_FOUND))
    if per_unit(found, company) and not unit:
        frappe.throw(_(UNIT_BY_UNIT))
    return found, unit


def count_company(count) -> str | None:
    """这份盘点的仓库所属的公司（认商品按它分）。"""
    warehouse = frappe.db.get_value(COUNT, count, "warehouse") if count else None
    return frappe.db.get_value("ERP Warehouse", warehouse, "company") if warehouse else None


# ── 任务 ────────────────────────────────────────────────────────────────────


def create_count(*, title, warehouse=None, notes=None, snapshot=True) -> dict:
    """开一份盘点。

    `snapshot=True`（盘点在库）把当前结存抄成快照行；`snapshot=False`（上传导入）
    只建一张空任务，行由上传的表带进来（`apply_import`）。
    """
    guard.require("count.write")
    name = (title or "").strip()
    if not name:
        frappe.throw(_(TITLE_REQUIRED))
    warehouse = warehouses.required(warehouse) if snapshot or warehouse else _sheet_home()
    snap, names = [], []
    doc = frappe.get_doc({"doctype": COUNT, "title": name, "warehouse": warehouse,
                          "notes": notes, "status": "Active", "from_sheet": 0 if snapshot else 1})
    if snapshot:
        rows = frappe.get_all(BALANCE, filters={"warehouse": warehouse},
                               fields=["product", "qty_on_hand"], limit_page_length=0)
        products = {p["name"]: p for p in frappe.get_list(
            PRODUCT, filters={"is_active": 1, "name": ["in", [r["product"] for r in rows] or [""]]},
            # 要带二维码内容：只有二维码的商品，盘点表「条码 / 二维码」那一格才不空（录制问题 #23）。
            fields=["name", "product_name", "code", "internal_code", "express_code", "barcode", "qr_payload", "unit", "base_unit"],
            limit_page_length=0)}
        snap = [(products[row["product"]], warehouse, flt(row["qty_on_hand"], 3))
                for row in rows if products.get(row["product"])]  # 账上快照
        # 单头与快照行的编号先一次预留（`express.bulk.reserve`：锁全站共用的计数器、加完立刻提交放锁），之后的写入不占着计数器——
        # 逐条发号会把计数器锁到这次请求提交，几千行的盘点期间同站点别人新建任何单据都要等（拼车窗口 11-14 提醒）。
        # 在任何写入之前做：预留会先提交，这时这次请求还什么都没写。中途失败只留下用不上的空号（同主档同步）。
        doc.name = bulk.reserve(COUNT, 1)[0]
        doc.flags.name_set = True
        names = bulk.reserve(ITEM, len(snap)) if snap else []
    count_state.write_document(doc, "insert")
    if not snapshot:
            return {"name": doc.name, "rows": 0}
    created = _insert_snapshot(doc.name, snap, names)
    _refresh_totals(doc.name)
    return {"name": doc.name, "rows": created}


def _sheet_home() -> str:
    """上传来的盘点不选仓（用户 12-31），但单上仍挂一个：这家公司最早建的仓，只用来判归哪家公司、谁看得到，哪里都不显示。
    公司一个仓都没有的，照建公司时那条路补上第一个仓（`warehouses.ensure_for_company`），不拦上传。"""
    company = companies.active_company()
    return warehouses.main_warehouse(company, include_inactive=True) or warehouses.ensure_for_company(company)


def apply_import(*, count, rows, progress=None) -> dict:
    """上传来的盘点：**表就是这份盘点的账本**（用户 12-31），与系统库存无关。

    每一行：按编号（找不到再按条码/二维码）认商品 → 登记一行（品名、编码、单位、仓名、账面都照表里写的，账面空着算 0）→ 填了
    实盘数的记一条 `Import` 记录。同一件货在表里写了几行：仓名不同的各是一行；仓名相同的并成一行，账面相加、实盘各记一条。

    认码整张表一次取齐，行与记录成批写（`count_import`，12-31：线上 883 行等了 68 秒）；按台的行、当场新建物料仍逐行。分段提交
    （12-02 取号等锁，`pearnly_core.transaction.segments`）：几千行一个事务会让同站点别人建单等满 50 秒。每段提交后重新锁住这份盘点。

    ``progress(做完几行)``：每过一段报一次处理到第几行（后台导入的进度）。
    """
    from pearnly_core.transaction.segments import Segments

    guard.require("count.write")
    count_state.lock_task(count)
    task = _get(count)
    if task.status != "Active":
        frappe.throw(_(CLOSED))
    applied = counted = 0
    problems = []
    company = count_company(task.name)
    tracking = companies.unit_tracking(company)
    known = count_import.Codes(rows, company)
    units = {}  # 这张表里已经登记过的台 → (盘点行, 记过实盘没有)
    batch = count_import.Batch(task)
    segment = Segments(after=lambda: count_state.lock_task(count))
    made_ahead = {}  # 这一段里成批建好的物料：第几行 → 物料（`count_import.create_ahead`）
    for number, row in enumerate(rows, start=2):
        if number > 2 and segment.advance() and progress:  # 上一行写完：到段头就提交
            progress(number - 2)
        if (number - 2) % count_import.ROWS == 0:
            made_ahead = count_import.create_ahead(task, company, known, rows[number - 2:number - 2 + count_import.ROWS], number, tracking)
        if row.get("serial_no") and tracking:
            # 按台公司一台一行（岳父 10-25）：按车架号认台；表里没有的台 = 没盘到（同手机逐台扫）
            batch.write()
            outcome = _import_unit(task, row, company, units)
            if outcome not in ("counted", "listed"):
                problems.append({"row": number, "reason": outcome})
                continue
            applied += 1
            counted += outcome == "counted"
            continue
        if any(scan_codes.web_address(row.get(key)) for key in ("barcode", "product_code", "internal_code")):
            problems.append({"row": number, "reason": "not_product_code"})  # 表里抄进来的认证码网址：不认、不建
            continue
        product = made_ahead.get(number)
        if product:
            known.created(product)  # 走到这一行才算有了：更前面的行照旧认不到它
        else:
            product = known.product(row)
        # 表里有品名、码在系统里完全没有：当场建（同 Desk / LINE 的就地新建）；没品名的照旧列进问题行
        create = not product and bool(row.get("product_name")) and known.unused(row)
        if not product and not create:
            problems.append({"row": number, "reason": "code_not_found"})
            continue
        if product and row.get("counted_qty") is not None and product.get("track_serial") and tracking:
            # 按台管理的商品（汽车 / 电器类公司）要逐台盘：这一行列进问题行，别的行照进（原来整张表报错，10-30）
            problems.append({"row": number, "reason": "unit_by_unit"})
            continue
        if create:
            made = create_product_here(count=task.name, **sheet_record(row))
            product = frappe.db.get_value(PRODUCT, made["name"], "*", as_dict=True)
            known.created(product)
        batch.add(product, row)
        applied += 1
        counted += row.get("counted_qty") is not None
        if len(batch.waiting) >= count_import.ROWS:
            batch.write()
            if progress:
                progress(number - 1)
    batch.write()
    _refresh_totals(task.name)
    if counted:
        count_live.changed(task.name)
    return {"rows": applied, "counted": counted, "problems": problems}


def sheet_key(product, row) -> tuple:
    """表里一行算哪一条盘点行：物料、仓名、单位都一样才并在一起（同一件货按箱、按瓶各写一行的，数量不能相加）。"""
    return product["name"], _sheet_text(row.get("warehouse")), _sheet_text(row.get("unit")) or product.get("base_unit") or product.get("unit") or ""


def sheet_row(task, product, row, unit="") -> str:
    """表里一行 → 盘点行：已有同一条就把账面加上去，没有就新建。``unit``：这一行写的那一台，记在行上（没盘到的说得出是哪台）。回行号。"""
    key = sheet_key(product, row)
    # 逐字比：库里「等于」不分大小写、不论泰文声调，会并到别的仓名那一行
    found = next((item.name for item in frappe.get_all(ITEM, filters={"count": task.name, "product": product["name"]},  # bounded: 一件货在这份盘点里的几行
                                                       fields=["name", "sheet_warehouse", "unit"], limit_page_length=0)
                  if (item.sheet_warehouse or "", item.unit or "") == key[1:]), None)
    if not found:
        doc = frappe.get_doc({"doctype": ITEM, **_item_values(task.name, product, task.warehouse, 0, sheet=row), "sheet_units": unit or None})
        count_state.write_document(doc, "insert")
        return doc.name
    if unit:
        frappe.db.sql("update `tabERP Stock Count Item` set sheet_units = concat_ws('\n', sheet_units, %s) where name = %s", (unit, found))
    book = flt(row.get("book_qty") or 0, 3)
    if book:
        frappe.db.sql("update `tabERP Stock Count Item` set book_qty = book_qty + %(book)s, "
                      "basis_qty = if(basis_set = 1, basis_qty + %(book)s, basis_qty) where name = %(name)s", {"book": book, "name": found})
    return found


def _sheet_text(value) -> str:
    """表里的文字照原样记，只去掉首尾空白、按列宽截住。"""
    return str(value or "").strip()[:140]


def _import_unit(task, row, company, seen) -> str:
    """表里一台车那一行：认台 → 登记账面行 → 实盘 1 记这一台、0 或空着不记。

    车架号认不到（或认出几台、或和这一行的商品对不上）只报出这一行，**不当场建台**——建台走进货 / 入库单（岳父 10-25：
    当场建会绕过进货成本）。同一台在表里写了两行只记一次。回 "counted" / "listed"（只登记了账面行）/ 问题原因。
    """
    from pearnly_erp_portal.inventory import serials

    units = serials.lookup(row["serial_no"], company, statuses=(serials.IN_STOCK,))
    if len(units) != 1:
        return "unit_not_found"
    unit = units[0]
    named = _product_of_row(row, company)
    if named and named["name"] != unit.product:
        return "unit_not_found"
    quantity = row.get("counted_qty")
    if quantity is not None and quantity not in (0, 1):
        return "counted_qty:invalid"
    if unit.name in seen:
        item, recorded = seen[unit.name]
    else:
        product = frappe.db.get_value(PRODUCT, unit.product, "*", as_dict=True)
        # 写了车架号的一行就是一台：账面空着按 1
        item, recorded = sheet_row(task, product, {**row, "book_qty": 1 if row.get("book_qty") is None else row["book_qty"]}, unit.name), False
    seen[unit.name] = (item, recorded or bool(quantity))
    if quantity is None:
        return "listed"
    if quantity and not recorded:
        add_entry(count=task.name, item=item, qty=1, serial=unit.name, location=_sheet_text(row.get("location")) or None,
                  source="Import", request_id=f"import:{task.name}:unit:{unit.name}")
    return "counted"


def _product_of_row(row, company=None) -> dict | None:
    """导入的一行认商品：编码一列认不准（撞号几件）就当认不到，交回问题清单，不默认挑一件。"""
    for code in ((row.get("internal_code") or "").strip(), (row.get("product_code") or "").strip(),
                 (row.get("barcode") or "").strip()):
        if code:
            found = products_of_code(code, company)
            if len(found) == 1:
                return frappe.db.get_value(PRODUCT, found[0]["name"], "*", as_dict=True)
    return None


def _insert_item(count: str, product: dict, warehouse: str, book_qty, origin=None) -> str:
    """一行 = **商品 × 仓库**（账面只到仓库，11-19 取消仓位）。仓位只记在盘点记录上（货在哪找到的），不分账面行。
    上传来的盘点里补进来的货：表里没有，账面就是 0。"""
    own = is_sheet(count)
    existing = frappe.get_all(ITEM, filters={"count": count, "product": product["name"], **({} if own else {"warehouse": warehouse})},
                              pluck="name", limit_page_length=2)
    if len(existing) > 1 and own:
        # 表里分几个仓名写的同一件货：没说是哪一行就不替人挑（录入弹窗里选「账面位置」）
        frappe.throw(_("Several matches found for {0}. Please select a record.").format(product.get("product_name") or product["name"]))
    if existing:
        return existing[0]
    doc = frappe.get_doc({"doctype": ITEM, **_item_values(count, product, warehouse, 0 if own else book_qty, origin)})
    count_state.write_document(doc, "insert")
    return doc.name


def sheet_units(count, product=None) -> list:
    """上传来的盘点里写到的台 → ``[{item, name, names, serial_no, secondary_no, color}]``，按表里的先后。

    一台按车架号算：上传之后进货单作废、同一个号重新登记过的，新旧两条记录是同一台（``names`` 都在，``name`` 是现在有效的那条）。"""
    from pearnly_erp_portal.inventory import serials

    rows = frappe.get_all(ITEM, filters={"count": count, "sheet_units": ["is", "set"], **({"product": product} if product else {})},  # bounded: 这一份盘点的行
                          fields=["name", "sheet_units"], order_by="name asc", limit_page_length=0)
    owner = {unit: row.name for row in rows for unit in row.sheet_units.split("\n") if unit}
    fields = ["name", "product", "company", "serial_no", "secondary_no", "color", "status"]
    info = {unit.name: unit for unit in frappe.get_all(serials.DOCTYPE, filters={"name": ["in", list(owner) or [""]]}, fields=fields,  # bounded: 表里写到的台
                                                       limit_page_length=0)}
    records = _records_of(info.values())
    out = []
    for unit, item in owner.items():
        if unit in info:
            same = records[_number(info[unit])]
            current = next((row for row in same if row.status != serials.VOID), info[unit]) if info[unit].status == serials.VOID else info[unit]
            out.append(frappe._dict(current, item=item, names=[row.name for row in same]))
    return out


def _number(unit) -> str:
    """一家公司一个号只有一条有效登记；重登时换了物料也还是这一台，所以不比物料。"""
    return text_search.spelled(unit.serial_no)


def _records_of(units) -> dict:
    """这几台各自的全部登记记录（作废的也在）：``{号: [记录]}``。一台按车架号算，不按记录号。"""
    from pearnly_erp_portal.inventory import serials

    units, out = list(units), {}
    if units:
        for row in frappe.get_all(serials.DOCTYPE, order_by="creation desc", limit_page_length=0,  # bounded: 这几个号的登记
                                  filters={"company": units[0].company, "serial_no": ["in", sorted({unit.serial_no for unit in units})]},
                                  fields=["name", "product", "company", "serial_no", "secondary_no", "color", "status"]):
            out.setdefault(_number(row), []).append(row)
    return out


def listed_units(count) -> dict:
    """上传的表里写到的台（新旧记录都算）→ 它所在的盘点行；不是上传来的、普通公司回空。"""
    if not is_sheet(count) or not companies.unit_tracking(count_company(count)):
        return {}
    return {name: unit["item"] for unit in sheet_units(count) for name in unit["names"]}


def _same_unit(count, serial, *, by_number=False) -> list:
    """这一台在这份盘点里可能记在哪几条登记上。上传来的按车架号（同一台作废重登的算同一台）；在线盘点按登记记录，过账要按它移台；
    ``by_number`` 两种都按车架号。"""
    from pearnly_erp_portal.inventory import serials

    names = [serial]
    if by_number or is_sheet(count):
        unit = frappe.db.get_value(serials.DOCTYPE, serial, ["company", "serial_no"], as_dict=True)
        names += [row.name for rows in _records_of([unit] if unit else []).values() for row in rows if _number(row) == _number(unit)]
    return names


def counted_already(count, serial, *, restoring=False) -> bool:
    """这一台在这份盘点里记过没有；恢复一条作废的记录（``restoring``）按车架号认（:func:`_same_unit`）。"""
    names = _same_unit(count, serial, by_number=restoring)
    return bool(frappe.db.exists(ENTRY, {"count": count, "serial": ["in", names], "voided": 0}))


def is_sheet(count) -> bool:
    """这份盘点是不是上传来的：表是账本，与系统库存无关（用户 12-31）。以前上传的没有这个标记，照原来的算法。"""
    return bool(frappe.db.get_value(COUNT, count, "from_sheet"))


def _item_values(count: str, product: dict, warehouse: str, book_qty, origin=None, sheet=None) -> dict:
    """一行盘点行要写的字段（逐条新建与抄快照批量新建同一份）。``sheet``：上传的表里那一行，品名、编码、单位、仓名、账面照它写的。"""
    if origin is None and sheet is None:  # 快照之外补进来的行（`origin=False` 是账上快照）
        if product.get("origin") == "stocktake" and product.get("origin_name") == count:
            origin = NEW
        else:
            origin = REACTIVATED if not product.get("is_active", 1) else ADDED
    values = {
        "count": count, "product": product["name"],
        # 「编码」显示内部编码（主会话 10-26），没有就用系统编码
        "product_name": product.get("product_name"), "code": product_contracts.count_code(product) or None,
        # 商品那边的"码"是一格（条码与二维码合并）：只有二维码的商品，盘点表这一列
        # 也要带上它，否则盘点员拿着这张表扫不出来（匹配那侧本来就三列一起查）。
        "barcode": product_contracts.shown_code(product) or None,
        "unit": (product.get("base_unit") or product.get("unit") or "") or None,
        "warehouse": warehouse,
        "book_qty": flt(book_qty, 3), "counted": 0,
        "row_origin": origin or None,
    }
    if sheet is not None:
        written = {"product_name": sheet.get("product_name"), "code": sheet.get("internal_code") or sheet.get("product_code"),
                   "barcode": sheet.get("barcode"), "unit": sheet.get("unit")}
        values.update({key: _sheet_text(value) for key, value in written.items() if _sheet_text(value)})
        values.update(sheet_warehouse=_sheet_text(sheet.get("warehouse")) or None, book_qty=flt(sheet.get("book_qty") or 0, 3))
    return values


def _insert_snapshot(count: str, rows: list, names: list) -> int:
    """新建盘点抄快照：``rows`` 是 ``(商品, 仓, 账面数)``，``names`` 是已预留的编号。每行照原生 ``insert`` 写库前那一段走一遍
    （默认值、命名、校验与写入守卫）、一条多行 INSERT 落库（同主档同步的批量新建，`express.bulk`），与逐条 ``_insert_item``
    落库的字段逐字段相同（`scripts/perf/equal_check.py` 的 erp-count-create 组核）。盘点单在这次请求里先锁一次，逐行的写入守卫不再
    各锁一遍；整单同一个事务，成败一起（性能体检 11-14：251 行原先约 2,000 条查询，线上 7.9 秒）。"""
    if not rows:
        return 0
    count_state.lock_task(count)
    with count_state.bulk_rows(count):
        # 差异先写 0（未盘的行 `_refresh_totals` 本来就写 0），合计时不再逐行补写
        docs = [bulk.prepare(ITEM, {**_item_values(count, product, warehouse, qty, origin=False), "difference": 0},
                             name, express_sync=False)
                for (product, warehouse, qty), name in zip(rows, names)]
    bulk.write(docs)
    return len(docs)


def item_of_product(*, count: str, product: str) -> dict | None:
    """这份盘点里某个商品那一行。"""
    guard.require("count.read")
    _get(count)
    filters = {"count": count, "product": product}
    return frappe.db.get_value(ITEM, filters, "*", as_dict=True)


def _with_specs(rows, *, searchable=False):
    """盘点行补上物料主档的分类（名称）、特性/颜色和「编码一格是不是内部编码」（岳父 11-01；跟着物料走，不进盘点快照）。
    分类给名称：分类主档名称不重，名称就能当多人分区盘点的分组键；存量数字迁移成了同名分类，以前存下的分工范围照样对得上。"""
    fields = list(dict.fromkeys(["name", "category", "attribute", *search_rules.fields(PRODUCT)]))
    specs = {p.name: p for p in frappe.get_all(  # bounded: 这些行的商品
        PRODUCT, filters={"name": ["in", list({row.product for row in rows}) or [""]]},
        fields=fields, limit_page_length=0)}
    labels = product_categories.names(p.category for p in specs.values())
    units = {}
    if searchable and specs:
        unit, barcode = search_rules.PRODUCT_UNIT_BARCODE
        for found in frappe.get_all(unit, filters={"parent": ["in", list(specs)], "parenttype": PRODUCT,  # bounded: 这些行的商品的单位
                                                   barcode: ["is", "set"]}, fields=["parent", barcode], limit_page_length=0):
            units.setdefault(found.parent, []).append(found[barcode])
    for row in rows:
        spec = specs.get(row.product) or {}
        row.category = labels.get(spec.get("category")) or ""
        row.attribute = spec.get("attribute") or ""
        # 明细搜索框认的字：与录入框（`search_count_products`）、全部物料搜索框同一份（`search_rules`）——物料现在的名称、全部码、
        # 特性、记录号、分类名（模糊），售卖单位条码（完全相同）。行上存的名称 / 编码 / 条码是开盘点那一刻的，物料后来改了名、
        # 补了码也要搜得到。只给明细（`list_items`）
        if searchable:
            row.search_values = [str(spec.get(key) or "") for key in search_rules.fields(PRODUCT) if spec.get(key)]
            row.unit_barcodes = units.get(row.product) or []
        # 编码一格显示的是内部编码还是系统编码（用户 11-01）
        row.code_internal = bool(product_contracts.internal_code(spec))
    return rows



def here_record(task, company, *, code=None, product_name, internal_code=None, track_serial=None, owner=None, **standard) -> dict:
    """盘点里就地新建一件要落库的字段（系统编码还没发，码占没占由调用方查）。逐件建与盘点表成批建（`products.batch`）同用这一份。
    ``owner``：已经算过这家公司的归属就带进来（成批时不逐行查）。"""
    from pearnly_erp_portal.express import push as express_push
    from pearnly_erp_portal.products import gs1
    from pearnly_erp_portal.products import service as product_service

    try:
        name = product_contracts.require_name(product_name)
    except ValueError:
        frappe.throw(_(NAME_REQUIRED))
    # GS1 码（Data Matrix、DataBar、GS1-128）建档只记它的商品条码：GTIN 写成 13 位 EAN（首位不是 0 的写 14 位），下次扫同一件
    # 不管带不带批号、有效期、序列号都按条码认得出（`products.gs1`，10-30）
    fields = gs1.parse(code) if code else None
    if fields:
        code = fields["01"][1:] if fields["01"].startswith("0") else fields["01"]
    allowed = ("unit", "unit_price", "vat_applicable", "image_url", "min_stock", "default_cost", "base_unit", "category",
               "attribute", "serial_kind")
    if standard.get("category"):
        standard["category"] = product_categories.accept(standard["category"])
    return {
        "product_name": name, **({product_contracts.code_field(code): code} if code else {}), "internal_code": internal_code,
        **product_service.standard_fields(**{key: value for key, value in standard.items() if key in allowed}),
        "track_serial": 1 if str(track_serial or "") in ("1", "True", "true") and companies.unit_tracking(company) else 0,
        "is_active": 1,
        "express_company": express_push.owner(company, task.creation) if owner is None else owner or None,
        "origin": "stocktake", "origin_doctype": COUNT, "origin_name": task.name,
    }


def sheet_record(row) -> dict:
    """盘点表里一行没见过的物料 → `create_product_here` 的那几格。内部编码一列有值就记成这件的内部编码（岳父 10-25），条码 / 编码那格
    照旧作扫码用的码。"""
    return {"code": (row.get("barcode") or row.get("product_code") or "").strip() or None, "product_name": row["product_name"],
            "unit": row.get("unit"), "internal_code": (row.get("internal_code") or "").strip() or None,
            "attribute": row.get("attribute") or None, "category": row.get("category") or None}


def create_product_here(*, count, code, product_name, internal_code=None, track_serial=None, **standard) -> dict:
    """盘点里扫到系统没有的码：当场建商品（多仓评估 13.2-6，用户 10-29 批复）。有盘点录入权（``count.write``）就能建。
    Desk 弹的是物料页同一个新建弹窗（用户 11-01），``standard`` 收那几格（`product_service.standard_fields`，与商品页建档同一份）；
    LINE 手机页与盘点表导入只给品名 / 单位。扫到的码作条码 / 二维码内容，编码系统发；来由记「盘点新建 · 这份盘点」，
    谁 / 何时用原生建档人与时间。按台公司勾了按台就在建档时一并打开（新商品没有库存，不用按台期初登记，同 `serials.turn_on`）。

    在盘点锁里先按码再认一次：别人刚用同一个码建过（或这个码其实是停用商品）就直接回那件，不建重复码。之后照常记数（`add_entry`）。
    开盘点时已接上 Express 的公司建成这家公司自己的档（按开盘点那一刻，`push.owner`，主会话 11-01）；写盘点调整 TK 时按物料问一次
    （选现有存货或新建，多仓 P3x），写好后挂上电脑用的码（`push.link_products`）。"""
    from pearnly_erp_portal.express import push as express_push
    from pearnly_erp_portal.products import service as product_service

    guard.require("count.write")
    count_state.lock_task(count)
    task = _get(count)
    if task.status != "Active":
        frappe.throw(_(CLOSED))
    company = count_company(count)
    code = product_service._text(code, product_contracts.MAX_QR)
    # 上传的表里可以只给内部编码（岳父 10-25：模板带内部编码一列）；扫码 / 手输的两条路照旧要码
    internal = product_service._internal(internal_code) if internal_code else None
    if not code and not internal:
        frappe.throw(_(CODE_REQUIRED))
    for value in (internal, code):
        found = products_of_code(value, company) if value else []
        if len(found) > 1:
            frappe.throw(_("Several matches found for {0}. Please select a record.").format(value))
        if found:
            return {"name": found[0]["name"], "created": False}
    owner = express_push.owner(company, task.creation)
    values = here_record(task, company, code=code, internal_code=internal, product_name=product_name, track_serial=track_serial,
                         owner=owner or "", **standard)
    values["code"] = product_service._allocate_code()
    product_service._assert_unique(values["code"], None, internal=internal)
    product_service._assert_unique(None, values.get("barcode"), qr=values.get("qr_payload"), owner=owner,
                                   company=company)  # 按这份盘点的公司核，不看本人此刻切在哪家（D-299）
    doc = frappe.get_doc({"doctype": PRODUCT, **values})
    # 建档权限只放这一条路（`count.write`）；商品页的其余能力照旧要 `products.manage`
    product_service.store(doc, lambda: doc.insert(ignore_permissions=True))
    product_photos.attach(doc.name, doc.image_url)
    product_cards.start(doc.name, standard.get("stock_card"))
    return {"name": doc.name, "created": True}


def next_product_code(*, count) -> dict:
    """盘点里新建物料弹窗那一格编码的只读预览（同商品页 `next_code_preview`，不占号）；盘点录入权即可。"""
    guard.require("count.write")
    _get(count)
    from pearnly_erp_portal.products import service as product_service

    return {"code": product_service._allocate_code(take=False)}

def ensure_item(*, count, code=None, product=None) -> dict:
    """把扫到的货**登记**进这份盘点（没有就补一行，账面取当前结存）。

    与加记录分开：手机端扫一下只是"看看这是哪件、账面多少"，不该在那一下
    就写进一条实盘（写 0 会被当成"数出来是 0"，比不写更糟）。
    """
    guard.require("count.write")
    count_state.lock_task(count)
    task = _get(count)
    if task.status != "Active":
        frappe.throw(_(CLOSED))
    found = product_of_code(code, count_company(count)) if code else None
    if not found and product:
        found = frappe.db.get_value(PRODUCT, {"name": product}, "*", as_dict=True)
    if not found:
        frappe.throw(_(CODE_NOT_FOUND))
    warehouse = task.warehouse or warehouses.required(company=count_company(count))
    book_qty = stock_service.current_balance(found["name"], warehouse).qty
    name = _insert_item(task.name, found, warehouse, book_qty)
    _refresh_totals(task.name)
    return frappe.db.get_value(ITEM, name, "*", as_dict=True)


def _refresh_totals(count: str) -> None:
    """任务上的三个数（行数 / 已盘点 / 有差异）与行上的差异一起更新。"""
    # 加锁读（当前值）：两人同时录同一份盘点时，各自按别人刚提交的盘点数重算差异，不拿事务开头的旧快照覆盖
    # （MariaDB 关了快照隔离，11-23；调用方都已核过 count.write）
    rows = frappe.db.get_values(ITEM, {"count": count},  # bounded: 这一份盘点的行
                                ["name", "book_qty", "basis_qty", "basis_set", "counted", "counted_qty", "difference",
                                 "warehouse"], as_dict=True, for_update=True, order_by="creation asc")
    # 录一笔就要重算整份盘点：记录按盘点一次取、差异没变的行不写（性能体检 11-14：251 行原先每录一笔发约 1,000 条）
    for place in {row["warehouse"] for row in rows if row["counted"]}:
        company_access.require_warehouse(place)
    found = {}
    for entry in frappe.get_all(ENTRY, filters={"count": count, "voided": 0},  # bounded: 这一份盘点的记录
                                fields=["item", "warehouse"], limit_page_length=0):
        found.setdefault(entry.item, []).append(entry)
    counted = differences = 0
    for row in rows:
        difference = (flt(row["counted_qty"], 3) - flt(row["basis_qty"] if row["basis_set"] else row["book_qty"], 3)) if row["counted"] else 0
        if row["difference"] is None or flt(row["difference"], 3) != flt(difference, 3):
            frappe.db.set_value(ITEM, row["name"], "difference", difference,  # loop-query: 只写差异变了的行
                                update_modified=False)
        if row["counted"]:
            counted += 1
            moved = any(e.warehouse != row["warehouse"] for e in found.get(row["name"], []))
            if difference or moved:
                differences += 1
    frappe.db.set_value(COUNT, count, {"item_total": len(rows), "counted_total": counted,
                                       "difference_total": differences}, update_modified=False)


def _size(limit):
    """`limit=0` 是"全部"的意思（调用方就是这么用的），不能悄悄变成 50。

    `int(limit or 50)` 会让 0 走到 50：导出、合计、看板都会在 50 行处**静默截断**，
    数目大了才发现"少了一截"。分页只管第一页，这里一律按"要不截断就 None"。
    """
    if limit in (None, "", 0, "0"):
        return None
    return max(0, int(limit))


# 列头排序白名单。仓库那一列显示的是**仓库名**（由 link 名翻出来），排 link 名没意义，
# 所以它不在这里 —— 那一列头保持不可点（前端见 `sort_fields`）。
SORT_FIELDS = {
    "title": "title", "status": "status", "item_total": "item_total",
    "counted_total": "counted_total", "difference_total": "difference_total",
    "creation": "creation",
}


def _count_search(text):
    """盘点单按打的字找（引导选盘点单）：记录号、标题、Express 单号，以及仓库（字段同全部仓库搜索框 `warehouses.matching`）。"""
    found = search_rules.document_filters(COUNT, text)
    if not found:
        return None
    places = warehouses.matching(warehouses.names_of() or [], text)
    return found + ([["warehouse", "in", places]] if places else [])


def _count_filters(filters, text) -> tuple:
    return document_search.searched(COUNT, filters, _count_search(text), search_rules.loose_document_filters(COUNT, text), read=frappe.get_list)


def list_counts(*, status=None, q=None, limit=50, start=0, sort_by=None, sort_order=None, adjustable=False) -> list[dict]:
    guard.require("count.read")
    filters = dict(warehouses.scope_filter())
    if status:
        filters["status"] = status
    if adjustable:
        filters["from_sheet"] = 0  # 能按结果调整库存的：上传来的不能
    filters, or_filters = _count_filters(filters, q)
    rows = frappe.get_list(
        COUNT, filters=filters, or_filters=or_filters,
        fields=["name", "title", "status", "warehouse", "from_sheet", "item_total", "counted_total",
                "difference_total", "creation", "modified", "closed_at", "posted_at"],
        order_by=listing.order_by(sort_by, sort_order, SORT_FIELDS, "creation desc"),
        limit_start=int(start or 0), limit_page_length=_size(limit),
    )

    labels = _warehouse_labels(row.warehouse for row in rows)
    # 上传来的不挂系统的仓：不显示它归在哪个仓下
    return [dict(row, warehouse_name="" if row.from_sheet else labels.get(row.warehouse) or "") for row in rows]


def count_total(*, status=None) -> int:
    guard.require("count.read")
    filters = dict(warehouses.scope_filter())
    if status:
        filters["status"] = status
    return list_filters.count(COUNT, filters)


def get_count(name: str) -> dict:
    guard.require("count.read")
    doc = _get(name)
    return {
        "name": doc.name, "title": doc.title, "status": doc.status, "warehouse": doc.warehouse,
        "warehouse_name": "" if doc.get("from_sheet") else _warehouse_label(doc.warehouse), "from_sheet": int(doc.get("from_sheet") or 0),
        "notes": doc.notes, "item_total": doc.item_total, "counted_total": doc.counted_total,
        "difference_total": doc.difference_total, "closed_at": doc.closed_at,
        "closed_by": doc.closed_by, "posted_at": doc.posted_at, "posted_by": doc.posted_by,
        "ledger_state": doc.ledger_state, "ledger_docnum": doc.ledger_docnum,
        # 物料调整单（岳父 11-06）：结束后生成，作废 / 删掉的不算
        "adjustment": _live_adjustment(doc),
        "adjustment_no": frappe.db.get_value("ERP Stock Entry", _live_adjustment(doc), "doc_no") if _live_adjustment(doc) else None,
    }


def _template_warehouses(warehouse=None) -> list:
    """盘点表拉哪几个仓：给了仓就是它；没给就是当前公司在用的全部仓（上传盘点不选仓，12-31）。"""
    if warehouse:
        return [warehouses.resolve(warehouse, create=False) or "__missing__"]
    return warehouses.names_of(include_inactive=False)


def template_unit_kind(*, name=None, warehouse=None) -> str | None:
    """盘点表要不要号码三列：公司按台（车 / 电器）就回公司类型，普通公司回 None。"""
    place = frappe.db.get_value(COUNT, name, "warehouse") if name else warehouse and _template_warehouses(warehouse)[0]
    company = frappe.db.get_value("ERP Warehouse", place, "company") if place else companies.active_company()
    return companies.company_type(company) if companies.unit_tracking(company) else None


def _units_in(company, places, products) -> list:
    """这几个仓里这几种按台商品的在库台（盘点表一台一行用）。"""
    from pearnly_erp_portal.inventory import serials

    if not (company and places and products):
        return []
    return frappe.get_all(serials.DOCTYPE, filters={"company": company, "status": serials.IN_STOCK,  # bounded: 一份盘点 / 一个仓的按台商品在库台
                                                    "product": ["in", sorted(products)], "warehouse": ["in", sorted(places)]},
                          fields=["name", "product", "serial_no", "secondary_no", "color", "warehouse"],
                          order_by="serial_no asc", limit_page_length=0)


def _unit_row(base, unit, counted=None) -> dict:
    return {**base, "serial_no": unit.serial_no, "secondary_no": unit.secondary_no or "", "color": unit.color or "",
            "book_qty": 1, "counted_qty": counted}


def template_rows(*, name=None, warehouse=None) -> list[dict]:
    """盘点表要填的行：给一份盘点的快照，或**按当前结存现拉一份**。

    仓库列给的是**仓库名**（人认得的那串），不是内部编号；导回来时两种都认。
    """
    guard.require("count.read")
    if name:
        _get(name)
        rows = list_items(count=name, limit=0)
        # 「编码」一格是系统编码，「内部编码」单独一列（接 Express 的是 Express 编码，岳父 10-25）
        codes = {row["name"]: row for row in frappe.get_all(  # bounded: 这份盘点的商品
            PRODUCT, filters={"name": ["in", sorted({row["product"] for row in rows}) or [""]]},
            fields=["name", "code", "internal_code", "express_code"], limit_page_length=0)}
        # 分类、特性/颜色两列只给人看（导回不改商品）；`list_items` 已按商品主档带好
        # (按台公司的按台商品在 `_expand_units` 里一台一行)
        out = [{
            "product_code": (codes.get(row["product"]) or {}).get("code") or row["code"],
            "internal_code": product_contracts.internal_code(codes.get(row["product"]) or {}),
            "product_name": row["product_name"], "category": row["category"], "attribute": row["attribute"],
            "barcode": row["barcode"], "unit": row["unit"], "book_qty": row["book_qty"],
            "counted_qty": row["counted_qty"] if row["counted"] else None,
            "warehouse": row["warehouse_name"], "location": "",
        } for row in rows]
        return _expand_units(name, rows, out) if template_unit_kind(name=name) else out
    places = _template_warehouses(warehouse)
    balances = frappe.get_all(BALANCE, filters={"warehouse": ["in", places or [""]]},
                               fields=["product", "warehouse", "qty_on_hand"], limit_page_length=0)
    if len(places) > 1:
        balances = [row for row in balances if row["qty_on_hand"]]  # 几个仓一起拉：没货的仓不逐个列，那件货只留一行
    company = frappe.db.get_value("ERP Warehouse", places[0], "company") if places else companies.active_company()
    # 只列这个仓所属公司 Express 的档和本地档（几十家公司各自同步来的商品不混进来，同期初模板，10-30）
    products = {row["name"]: row for row in frappe.get_list(
        PRODUCT, filters={"is_active": 1},
        or_filters=[["express_company", "=", company or ""], ["express_company", "is", "not set"]],
        fields=["name", "product_name", "code", "internal_code", "express_code", "barcode", "qr_payload", "unit", "base_unit",
                "track_serial", "category", "attribute"],
        limit_page_length=0)}
    labels = product_categories.names(row["category"] for row in products.values())
    names = _warehouse_labels(places)
    # 按台公司：按台商品一台一行（在这些仓的在库台），没有在库台的照旧一行
    units = {}
    if companies.unit_tracking(company):
        for unit in _units_in(company, places, [key for key, row in products.items() if row.get("track_serial")]):
            units.setdefault((unit.product, unit.warehouse), []).append(unit)
    present = {row["product"] for row in balances} | {product for product, _place in units}
    kept = {(row["product"], row["warehouse"]) for row in balances}
    balances.extend({"product": product, "warehouse": place, "qty_on_hand": 0} for product, place in units if (product, place) not in kept)
    balances.extend({"product": key, "warehouse": places[0] if len(places) == 1 else None, "qty_on_hand": 0}
                    for key in products if key not in present)
    out = []
    for balance in balances:
        product = products.get(balance["product"])
        if not product:
            continue
        base = {"product_code": product["code"], "internal_code": product_contracts.internal_code(product),
                "product_name": product["product_name"], "category": labels.get(product["category"]) or "",
                "attribute": product["attribute"] or "", "barcode": product_contracts.shown_code(product),
                "unit": product["base_unit"] or product["unit"], "warehouse": names.get(balance["warehouse"]) or "", "location": ""}
        here = units.get((product["name"], balance["warehouse"]))
        if here:
            out.extend(_unit_row(base, unit) for unit in here)
            continue
        out.append({**base, "book_qty": flt(balance["qty_on_hand"], 3), "counted_qty": None})
    return out


def _expand_units(name, items, out) -> list:
    """一份盘点的表，按台商品换成一台一行：记在这一行上的台（实盘 1）+ 在这一行的仓、本次还没记过的在库台（实盘空着）。
    一台都没有的行照旧一行（填了实盘数导回会被逐行报出，要逐台盘）。"""
    from pearnly_erp_portal.inventory import serials

    own = is_sheet(name)
    tracked = {row.name for row in frappe.get_all(PRODUCT, filters={"name": ["in", sorted({r["product"] for r in items}) or [""]],  # bounded: 这份盘点的商品
                                                                  "track_serial": 1}, fields=["name"],
                                                    limit_page_length=0)}
    if not tracked:
        return out
    entries = frappe.get_all(ENTRY, filters={"count": name, "voided": 0, "serial": ["is", "set"]}, fields=["item", "serial"],  # bounded: 这份盘点逐台记的
                             limit_page_length=0)
    counted_on = {}
    for entry in entries:
        counted_on.setdefault(entry.item, []).append(entry.serial)
    counted = {entry.serial for entry in entries}
    info = {unit.name: unit for unit in frappe.get_all(  # bounded: 这份盘点逐台记的台
        serials.DOCTYPE, filters={"name": ["in", sorted(counted) or [""]]},
        fields=["name", "product", "serial_no", "secondary_no", "color", "warehouse"],
        limit_page_length=0)}
    waiting = {}
    for unit in sheet_units(name) if own else []:  # 上传来的：表里写到、还没记过的台，跟着它那一行
        if not counted.intersection(unit["names"]):
            waiting.setdefault(unit["item"], []).append(unit)
    for unit in [] if own else _units_in(count_company(name), {r["warehouse"] for r in items if r["product"] in tracked}, tracked):
        if unit.name not in counted:
            waiting.setdefault((unit.product, unit.warehouse), []).append(unit)
    result = []
    for item, row in zip(items, out):
        if item["product"] not in tracked:
            result.append(row)
            continue
        mine = [_unit_row(row, info[serial], 1) for serial in counted_on.get(item["name"], []) if serial in info]
        mine += [_unit_row(row, unit) for unit in waiting.pop(item["name"] if own else (item["product"], item["warehouse"]), [])]
        result.extend(mine or [row])
    return result


def _warehouse_label(name) -> str:
    return frappe.db.get_value("ERP Warehouse", name, "warehouse_name") or name or ""


def _warehouse_labels(names) -> dict:
    """一批仓库的显示名（同 :func:`_warehouse_label`，按名单一次取；列表、明细逐行用）。"""
    wanted = sorted({name for name in names if name})
    found = dict(frappe.get_all("ERP Warehouse", filters={"name": ["in", wanted or [""]]}, fields=["name", "warehouse_name"],
                                as_list=True, limit_page_length=len(wanted) or 1))
    return {name: found.get(name) or name for name in wanted}


def valuation(product_id: str, key: tuple):
    """这一笔差异按什么单价落账。

    先看**这个仓现在的成本**；仓是空的 / 新仓（没成本基准）就退回**商品参考成本**
    （`ERP Product.default_cost`，且是"设过的"才算）—— 官方 `Stock Reconciliation` 就是
    "数量差要带一个估值率"，不然数出来的货会记成 0 成本（用户 2026-09-23 在实验室实测到：
    盘点调增 80 瓶，成本 0）。两处都没有才留空，那种情况在体检里会被列成"有货但成本未知"。
    """
    unit = stock_service.current_balance(*key).unit
    if unit is not None:
        return unit
    row = frappe.db.get_value(PRODUCT, product_id, ["default_cost", "cost_set"], as_dict=True) or {}
    if row.get("cost_set") and row.get("default_cost") is not None:
        return Decimal(str(row["default_cost"]))
    return None


def _row_found(row, wanted) -> bool:
    """明细一行是否命中打的字（同网页明细搜索框 `stocktake.js`）：行上显示的几格、实际仓位与物料现在的可搜字段连成一串，
    含全部词（规则同全部搜索框，`text_search`）；或打的字就是售卖单位条码（完全相同）。"""
    values = [row.get(key) for key in ("product_name", "code", "barcode", "category", "attribute", "actual_positions")]
    # 同一个值只接一次（行上的品名 / 码与物料现在的常是同一个，重复了会让倒过来的词序也碰上）
    joined = " ".join(dict.fromkeys(str(value) for value in [*values, *(row.get("search_values") or [])] if value))
    typed = " ".join(wanted).casefold()
    return search_rules.found_in([joined], wanted) or any(typed == str(code).casefold() for code in row.get("unit_barcodes") or ())


def list_items(*, count: str, q=None, filter="all", limit=50, start=0, _locked=False, product=None) -> list[dict]:
    """快照行。`filter`: all / uncounted / counted / differences（旧线上那三个筛选项）；`product` 只要这一件物料的行
    （录入时扫到一件货，不必把整份盘点算一遍）。逐行要用的仓库名、库存令牌、记录都按名单一次取（性能体检 11-14）。"""
    guard.require("count.read")
    task = _get(count)
    filters = {"count": count, **({"product": product} if product else {})}
    rows = frappe.get_list(
        ITEM, filters=filters,
        fields=["name", "product", "product_name", "code", "barcode", "unit", "warehouse",
                "row_origin", "book_qty", "sheet_warehouse", "counted", "counted_qty", "difference",
                "last_counted_at", "last_counted_by", "basis_qty", "basis_set", "stock_token"],
        order_by="product_name asc, name asc", limit_page_length=0,
    )
    all_entries = list_entries(count=count, limit=0, items=[row.name for row in rows] if product else None)
    by_item = {}
    for entry in all_entries:
        if not entry["voided"]:
            by_item.setdefault(entry["item"], []).append(entry)
    # 以前建的盘点，只有二维码的商品那一格存成了空：显示时从商品上补（录制问题 #23）。
    missing = {row.product for row in rows if not row.barcode}
    shown = {p["name"]: product_contracts.shown_code(p) for p in frappe.get_all(
        PRODUCT, filters={"name": ["in", list(missing) or [""]]}, fields=["name", "barcode", "qr_payload"])}
    # 分类（多人分区盘点按「仓库 / 分类」分工）与特性/颜色：跟着商品主档走，没设就是空
    _with_specs(rows, searchable=True)
    for row in rows:
        row.barcode = row.barcode or shown.get(row.product) or None
    wanted = search_rules.words(" ".join(str(q or "").split()))
    out = []
    can_view_costs = guard.cost_visible()
    costs = {r.name: r for r in frappe.get_all(ITEM, filters=filters,
             fields=["name", "basis_unit_cost", "basis_cost_known"])} if can_view_costs else {}
    own = bool(task.get("from_sheet"))  # 上传来的：不看系统库存，仓名照表里写的
    tokens = {} if own else count_state.stock_tokens({row.product for row in rows}, for_update=_locked)
    labels = _warehouse_labels(row.warehouse for row in rows)
    for row in rows:
        row.book_qty = row.basis_qty if row.basis_set else row.book_qty
        entries = by_item.get(row.name, [])
        row.actual_positions = " / ".join(
            f"{' · '.join(part for part in (e['warehouse_name'], e.get('location') or '—') if part)} ({e['qty']:g})"
            for e in entries)
        # 盘到别的仓（账面只到仓库，仓位只是记录、不比）
        row.location_difference = any(e['warehouse'] != row.warehouse for e in entries)
        # 实际仓位：这一行各条记录记的货在哪找到的（去重、按记的先后），打印与差异表的「仓位」一栏
        row.actual_locations = " / ".join(dict.fromkeys(e['location'] for e in reversed(entries) if e.get('location')))
        row.stock_changed = bool(not own and task.status == "Active" and row.counted and (not row.stock_token or row.stock_token != tokens[row.product]))
        if wanted and not _row_found(row, wanted):
            continue
        counted = bool(row["counted"])
        if not counted:
            row.counted_qty = row.difference = None
        if can_view_costs:
            cost = costs.get(row.name)
            row.difference_value = (flt(_qty(row.difference) * _qty(cost.basis_unit_cost), 2)
                                    if counted and cost and cost.basis_cost_known else None)
        if filter == "uncounted" and counted:
            continue
        if filter == "counted" and not counted:
            continue
        if filter == "differences" and (not counted or not (row["difference"] or row.location_difference)):
            continue
        out.append(dict(row, warehouse_name=(row.sheet_warehouse or "") if own else labels.get(row.warehouse) or ""))
    start = int(start or 0)
    size = _size(limit)
    return out[start:] if size is None else out[start:start + size]


def close_count(name: str, review_token=None) -> dict:
    """结束盘点（岳父 11-06）：只锁定结果、算差异，**不动库存、不开单、不写 Express**；差异由「按盘点结果调整物料」生成一张
    物料调整单草稿（`adjustment_draft`），人改完提交才入账（`documents._post` → :func:`adjustment_posted`）。

    结束前照旧核：审阅令牌没变、盘点期间库存没变（变了要重盘）、至少盘了一项。一项差异都没有（也没有台要换位）的直接过账——
    没有要入账的数，盘到的停用物料当场重新启用。"""
    guard.require("count.write")
    count_state.lock_task(name, active=False)
    doc = _get(name)
    if doc.status in ("Closed", "Posted"):
        return {"name": name, "status": doc.status, "deduped": True}
    if doc.status != "Active":
        frappe.throw(_(CLOSED))
    count_import.refuse_while_importing(name)
    rows = list_items(count=name, limit=0)
    stock_service.lock_products([r["product"] for r in rows])
    review = review_count(name, _locked=True)
    if review_token and review_token != review["review_token"]:
        frappe.throw(_("The stock count changed. Review the differences again."))
    if review["conflicts"]:
        frappe.throw(_("Stock changed during counting. Recount the affected products."))
    if not [r for r in review["items"] if r["counted"]]:
        frappe.throw(_("Count at least one item before finishing"))
    operations = _operations(review)
    closing = {"closed_at": now(), "closed_by": frappe.session.user}
    if operations or doc.get("from_sheet"):  # 上传来的只锁定结果：不启用物料、不搬车辆所在的仓
        frappe.db.set_value(COUNT, name, {"status": "Closed", **closing}, update_modified=False)
        status = "Closed"
    else:
        _reactivate(name)
        _move_counted_units(name, review["entries"])
        frappe.db.set_value(COUNT, name, {"status": "Posted", **closing, "posted_at": now(),
                                          "posted_by": frappe.session.user}, update_modified=False)
        status = "Posted"
    count_live.changed(name)
    return {"name": name, "status": status, "differences": int(doc.difference_total or 0) if doc.get("from_sheet") else len(operations),
            "deduped": False}


def review_count(name, *, _locked=False):
    guard.require("count.read")
    task = get_count(name)
    items = list_items(count=name, limit=0, _locked=_locked)
    entries = list_entries(count=name, limit=0)
    state = [task, items, entries]
    token = hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()
    return {"task": task, "items": items, "entries": entries, "review_token": token,
            # 进行中能不能打核对表（账面 / 实点 / 差异）：有库存管理权（用户 10-29 批复 #1）
            "can_check": guard.has("stock.manage"),
            "can_write": guard.has("count.write"),
            "can_view_costs": guard.cost_visible(),
            "conflicts": [r["name"] for r in items if r["stock_changed"]]}


def _operations(review) -> list:
    """差异 → ``[((物料, 仓), 带符号数量, 单价或 None)]``，按快照算（同以前过账的口径）：没挪仓的按「物料 × 仓」轧差；
    盘到别的仓的物料「先减后加」——原仓减掉快照账面、实际盘到的仓逐条加回，各带原仓的估值（等量互换也不丢成本）；
    按台：盘到的台原来在别处（别的仓，或这个仓里没盘的那一行）时原处减 1。数量是库存单位。仓位只是盘点记录，不拆行（11-19）。"""
    rows = [r for r in review["items"] if r["counted"]]
    changes, incoming, costs = {}, {}, {}
    by_name = {r["name"]: r for r in rows}
    moved_products = {r["product"] for r in rows if r["location_difference"]}
    operations = []
    for row in rows:
        key = (row["product"], row["warehouse"])
        # 估值：仓现有成本 → 物料参考成本（见 `valuation`）。
        cost = valuation(row["product"], key)
        costs[row["name"]] = cost
        if row["product"] in moved_products:
            operations.append((key, -_qty(row["book_qty"]), cost))
        else:
            changes[key] = changes.get(key, Decimal(0)) - _qty(row["book_qty"])
    for entry in review["entries"]:
        if entry["voided"] or entry["item"] not in by_name:
            continue
        key = (entry["product"], entry["warehouse"])
        amount, cost = _qty(entry["qty"]), costs[entry["item"]]
        if entry["product"] in moved_products:
            incoming.setdefault(key, []).append((amount, cost))
        else:
            changes[key] = changes.get(key, Decimal(0)) + amount
    for key in sorted(incoming):
        for quantity, cost in incoming[key]:
            operations.append((key, quantity, cost))
    for key, delta in sorted(changes.items()):
        operations.append((key, delta, valuation(key[0], key)))
    for key in _unit_sources(review["entries"], {(r["product"], r["warehouse"]) for r in rows}):
        operations.append((key, Decimal(-1), valuation(key[0], key)))
    return [operation for operation in operations if operation[1]]


def post_count(name: str, review_token=None) -> dict:
    """结束 + 生成调整单 + 提交，一步到底（以前「结束盘点」的效果；只给脚本与测试用，界面上是三步）。"""
    closed = close_count(name, review_token=review_token)
    if closed["status"] != "Closed":
        return {**closed, "adjustment": None}
    draft = adjustment_draft(name)
    stock_documents.submit_entry(draft["name"])
    return {"name": name, "status": "Posted", "adjustment": draft["name"], "deduped": False}


# 上传来的盘点以上传的表为账本：今晚这一版只出结果（用户 12-31）。盘完由人选公司 / 账套 / 仓同步出去是后半段，上线后做（D-280）
SHEET_ONLY = "This stock count was made from an uploaded sheet"
ADJUSTMENT_EXISTS = "This stock count already has an adjustment"


def _live_adjustment(doc):
    """这份盘点现在有效的调整单（草稿或已提交）；作废了 / 删掉了的不算。"""
    name = doc.get("adjustment")
    if name and frappe.db.get_value("ERP Stock Entry", name, "status") in ("draft", "submitted"):
        return name
    return None


def adjustment_draft(name: str) -> dict:
    """「按盘点结果调整物料」：把已结束盘点的差异生成一张物料调整单**草稿**（单头 = 盘点仓、备注「盘点：盘点名称」、
    每个差异一行，数量带正负，增加的行带盘点估值、不算人填的价）。一份盘点同时只有一张有效的调整单：已有就回那一张。"""
    guard.require("count.write")
    count_state.lock_task(name, active=False)
    doc = _get(name)
    if doc.get("from_sheet"):
        frappe.throw(_(SHEET_ONLY))
    if doc.status != "Closed":
        frappe.throw(_(CLOSED if doc.status == "Active" else POSTED))
    existing = _live_adjustment(doc)
    if existing:
        return {"name": existing, "created": False}
    review = review_count(name, _locked=True)
    operations = _operations(review)
    if not operations:
        frappe.throw(_("Count at least one item before finishing"))
    lines = [{"product": key[0], "warehouse": key[1], "qty": float(delta),
              **({"unit_cost": float(cost)} if delta > 0 and cost is not None else {})}
             for key, delta, cost in operations]
    created = stock_documents.create_entry(
        direction=stock_documents.ADJUST, posting_date=frappe.utils.nowdate(), warehouse=doc.warehouse, lines=lines,
        reason=stock_documents.adjustment_note(doc.title or name), stock_count=name, trusted=True, commit=False)
    frappe.db.set_value(COUNT, name, "adjustment", created["name"], update_modified=False)
    count_live.changed(name)
    frappe.db.commit()
    return {"name": created["name"], "doc_no": created["doc_no"], "created": True}


def _adjusting(count, entry):
    """调整单入账 / 作废时回到它的盘点：锁住盘点，核这张单就是盘点记着的那一张。"""
    count_state.lock_task(count, active=False)
    doc = frappe.get_doc(COUNT, count)
    if doc.get("adjustment") != entry:
        frappe.throw(_(ADJUSTMENT_EXISTS))
    return doc


def before_adjustment_posted(count, entry) -> None:
    """盘点生成的调整单过账之前（`documents._post`）：盘到的停用物料重新启用（过账要认得出它）。"""
    doc = _adjusting(count, entry)
    if doc.status != "Closed":
        frappe.throw(_(POSTED))
    _reactivate(count)


def adjustment_posted(count, entry) -> None:
    """盘点生成的调整单落完流水：盘到别处的台换到实际盘到的仓，盘点置「已过账」。"""
    _adjusting(count, entry)
    # 只要带台的记录（服务端内部取，不经页面的读权限：提交调整单的可能是只有物料调整菜单的人）
    units = frappe.get_all(ENTRY, filters={"count": count, "serial": ["is", "set"]},  # bounded: 一份盘点按台记的
                           fields=["serial", "warehouse", "voided"], limit_page_length=0)
    _move_counted_units(count, units)
    frappe.db.set_value(COUNT, count, {"status": "Posted", "posted_at": now(), "posted_by": frappe.session.user},
                        update_modified=False)
    count_live.changed(count)


def adjustment_released(count, entry) -> None:
    """调整单作废 / 草稿删掉：盘点回到「已结束」，可以再生成（一份盘点同时只有一张有效的调整单）。"""
    count_state.lock_task(count, active=False)
    if frappe.db.get_value(COUNT, count, "adjustment") != entry:
        return
    frappe.db.set_value(COUNT, count, {"status": "Closed", "adjustment": None, "posted_at": None, "posted_by": None},
                        update_modified=False)
    count_live.changed(count)


REACTIVATED_NOTE = "Reactivated by stock count {0}"


def _reactivate(count) -> list:
    """停用商品在这份盘点里盘到了（实盘 > 0）：过账时自动重新启用，商品时间线记一条「盘点启用 · 盘点单号」（多仓评估问 8）。"""
    rows = frappe.get_all(ITEM, filters={"count": count, "row_origin": REACTIVATED, "counted": 1,  # bounded: 一份盘点的行
                                         "counted_qty": [">", 0]}, pluck="product", limit_page_length=0)
    done = []
    for product in sorted(set(rows)):
        if frappe.db.get_value(PRODUCT, product, "is_active"):
            continue
        frappe.db.set_value(PRODUCT, product, "is_active", 1)
        frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": PRODUCT,
                        "reference_name": product, "content": _(REACTIVATED_NOTE).format(count)}).insert(ignore_permissions=True)
        done.append(product)
    return done


def _unit_sources(entries, counted_rows) -> list:
    """盘到的车原来所在的 (商品, 仓)：车不在它被记下的仓、原处又不在这份盘点已盘的行里（那一行自己的差异会算）
    → 要在原处减 1，数量与台数两边才对得上。一台一个。"""
    from pearnly_erp_portal.inventory import serials

    out = []
    for entry in entries:
        if entry.get("voided") or not entry.get("serial"):
            continue
        unit = frappe.db.get_value(serials.DOCTYPE, entry["serial"], ["product", "warehouse", "status"], as_dict=True)
        if not unit or unit.status != serials.IN_STOCK:
            continue
        source = (unit.product, unit.warehouse)
        if unit.warehouse != entry["warehouse"] and source not in counted_rows:
            out.append(source)
    return out


def _move_counted_units(count, entries):
    """按台：盘到的台记在实际盘到的仓（与数量的调整同一次过账）；没盘到的台不动（主会话 10-26）。"""
    from pearnly_erp_portal.inventory import serials

    for entry in entries:
        if entry.get("voided") or not entry.get("serial"):
            continue
        unit = frappe.get_doc(serials.DOCTYPE, entry["serial"], for_update=True)
        if unit.status != serials.IN_STOCK or unit.warehouse == entry["warehouse"]:
            continue
        unit.update({"warehouse": entry["warehouse"]})
        unit.save(ignore_permissions=True)
        serials._event(unit, "count", serials.COUNT_REF, count, frappe.utils.nowdate())


def delete_count(name: str) -> dict:
    guard.require("count.write")
    frappe.db.sql("select name from `tabERP Stock Count` where name=%s for update", (name,))
    doc = _get(name)
    if doc.status != "Active":
        frappe.throw(_(CLOSED))
    count_import.refuse_while_importing(name, deleting=True)
    photos = attached.of(ENTRY, "count", doc.name)
    frappe.db.delete(ENTRY, {"count": doc.name})
    frappe.db.delete(ITEM, {"count": doc.name})
    # 这份盘点里当场建的物料留着（来由仍记「盘点新建」），只解开指着这份单的那一格：不然有新建物料的盘点一律删不掉
    frappe.db.set_value(PRODUCT, {"origin_doctype": COUNT, "origin_name": doc.name}, {"origin_doctype": None, "origin_name": None},
                        update_modified=False)
    count_state.write_document(doc, "delete")
    attached.hand_over(photos, COUNT, doc.name)
    return {"ok": True}


def clear_deleted_photos() -> None:
    """每天：任务已删、照片还没删成的接着删（`originals.attached`）。"""
    attached.sweep(COUNT)


# ── 盘点记录（追加式） ──────────────────────────────────────────────────────


def _recount_item(item_name: str, count_name: str) -> None:
    """把这一行的实盘合计与任务上的三个数一起算准。

    实盘合计 = **未撤销**记录之和；一条记录都没有时留空（未盘点 ≠ 0）。差异用完整文档
    保存（`db.set_value` 会把 None 当"不改"，清空就清不掉）。
    """
    rows = frappe.get_list(ENTRY, filters={"item": item_name, "voided": 0},
                           fields=["qty", "counted_by", "counted_at"], order_by="counted_at desc",
                           limit_page_length=0)
    doc = frappe.get_doc(ITEM, item_name)
    # Frappe 的 Float 列存不下 NULL（默认 0），所以"数过没有"另用一个标记记 ——
    # 否则"没数过"和"数出来是 0"在库里是同一个数字。
    doc.counted = 1 if rows else 0
    if rows:
        doc.counted_qty = flt(sum(flt(row["qty"], 3) for row in rows), 3)
        doc.last_counted_at = rows[0]["counted_at"]
        doc.last_counted_by = rows[0]["counted_by"]
    else:
        doc.counted_qty = 0
        doc.last_counted_at = None
        doc.last_counted_by = None
    doc.difference = (flt(doc.counted_qty, 3) - flt(doc.basis_qty if doc.basis_set else doc.book_qty, 3)) if doc.counted else 0
    if not rows:
        doc.basis_set = 0
        doc.stock_token = ""
    count_state.write_document(doc, "save")

    _refresh_totals(count_name)
    count_live.changed(count_name)


PHOTO_BYTES = 4 * 1024 * 1024  # 手机盘点页先在浏览器里压缩（长边 2400、JPEG 0.92，同采购上传），压完的一张远小于它


FILE_URL = r"/(private/)?files/\S+"  # 本站文件地址；其余按照片数据（base64，可带 data: 头）认


def _store_photos(values) -> list:
    """盘点照片先存好、回登记 File 名（还没挂到记录上）。在拿盘点锁**之前**调：交原件层是网络上传，不能压在数据库锁里（验收 10-26）。

    - 桌面端给已上传的地址（上传框按原件层存，`recognition.originals` 方向 ``stock_count``）：只认本人刚上传、私有、没挂过别处的 File；
    - 手机盘点页给照片数据（页面已压缩成 JPEG）：交原件层存，站点没配原件层照旧存本机私有文件。
    地址只认本站文件地址的样子：JPEG 的 base64 固定以「/9j/」开头，按首字符「/」猜会把照片当成地址（验收 10-26 实测一律存不上）。"""
    import base64
    import binascii
    import hashlib
    import re

    from pearnly_core.desk import heic
    from pearnly_core.execution.errors import Deferred
    from pearnly_core.originals import registered

    values = [str(value).strip() for value in (values or []) if str(value or "").strip()]
    if len(values) > PHOTO_LIMIT:
        frappe.throw(_(PHOTO_LIMIT_ERROR).format(PHOTO_LIMIT))
    names = []
    for text in values:
        try:
            if re.fullmatch(FILE_URL, text):
                name = frappe.db.get_value("File", {"file_url": text, "owner": frappe.session.user, "is_private": 1,
                                                   "attached_to_name": ["is", "not set"]}, "name", order_by="creation desc")
                name = heic.as_photo(name) if name else None  # loop-query: 一条记录最多 PHOTO_LIMIT 张
                if not name:
                    frappe.throw(_("That photo could not be read"))
                names.append(name)
                continue
            if text.startswith("data:"):
                text = text.split(",", 1)[1] if "," in text else ""
            raw = base64.b64decode(text, validate=True)
            if not raw or len(raw) > PHOTO_BYTES:
                raise ValueError("photo too large")
            raw = heic.photo_bytes(raw)
            if not raw:
                raise ValueError("photo unreadable")
            digest = hashlib.sha256(raw).hexdigest()
            filename = f"stocktake-{digest[:12]}.jpg"
            seed = f"{frappe.local.site}|{frappe.session.user}|stock_count|{digest}"
            try:
                stored = registered.put("ERO-" + hashlib.sha256(seed.encode()).hexdigest()[:48], filename, raw)
            except Deferred:
                frappe.throw(_("The file could not be saved. Please try again shortly."))
            if isinstance(stored, dict):
                raise ValueError("photo rejected")
            if stored is None:  # 这个站点没配原件层：带字节建私有 File（旧的 `file_manager.save_file` 在 Frappe 16
                # 会把写好的图片按文本读回去再去 EXIF，图片一律报错存不上；同 `recognition.originals.upload` 的兜底）
                stored = frappe.get_doc({"doctype": "File", "file_name": filename, "content": raw,
                                         "is_private": 1}).insert(ignore_permissions=True)
            names.append(stored.name)
        except (ValueError, binascii.Error):
            frappe.throw(_("That photo could not be read"))
    return names


def _save_photos(entry: str, names) -> int:
    """把 :func:`_store_photos` 存好的照片挂到这条记录上（最多 5 张，与库存单附件同一套，主会话 10-26）。在盘点锁里调。"""
    names = [name for name in dict.fromkeys(names or []) if name]
    if not names:
        return 0
    existing = frappe.db.count("File", {"attached_to_doctype": ENTRY, "attached_to_name": entry})
    if existing + len(names) > PHOTO_LIMIT:
        frappe.throw(_(PHOTO_LIMIT_ERROR).format(PHOTO_LIMIT))
    for name in names:
        frappe.db.set_value("File", name, {"attached_to_doctype": ENTRY, "attached_to_name": entry})
    frappe.db.set_value(ENTRY, entry, "photo_total",
                        frappe.db.count("File", {"attached_to_doctype": ENTRY,
                                                 "attached_to_name": entry}),
                        update_modified=False)
    return len(names)


def _record_revision(task, product, token=None):
    if is_sheet(task):
        return ""  # 上传来的不看系统库存：盘的过程中库存变了也不用重盘
    stock_service.lock_products([product])
    current = count_state.stock_token(product, for_update=True)
    if token and token != current:
        frappe.throw(_("Stock changed during counting. Recount the affected products."))
    previous = frappe.get_all(ITEM, filters={"count": task, "product": product, "counted": 1},
                              fields=["stock_token"])
    if any(row.stock_token and row.stock_token != current for row in previous):
        frappe.throw(_("Stock changed during counting. Recount the affected products."))
    return current


def search_count_products(*, count, txt="", start=0, page_len=20) -> list:
    """盘点录入框里打字找物料（原生选择框的服务端查询，按页取；用户 11-02）。回 `[编号, 名称, 编码 · 条码]`。"""
    return [[row.name, row.product_name, " · ".join(filter(None, (row.internal_code or row.express_code or row.code, row.barcode)))]
            for row in count_products(count=count, txt=txt, start=start, page_len=page_len)]


def _sheet_products(count, typed) -> list:
    """上传来的盘点：表里的物料，按表里写的品名、编码、条码、仓名和物料现在的可搜字段找（比法同全部搜索框）。同一件只出一次。"""
    rows = frappe.get_all(ITEM, filters={"count": count}, order_by="product_name asc, name asc", limit_page_length=0,  # bounded: 这一份盘点的行
                          fields=["product", "product_name", "code", "barcode", "sheet_warehouse"])
    if typed:
        _with_specs(rows, searchable=True)
        exact = [row for row in rows if typed in row.unit_barcodes]
        rows = exact or [hit.row for hit in text_search.found(rows, typed, lambda row: [
            row.code, row.barcode, row.product_name, *row.search_values, row.category, row.sheet_warehouse])]
    first = {}
    for row in rows:
        first.setdefault(row.product, row)
    return [frappe._dict(name=row.product, product_name=row.product_name, code=row.code, internal_code=None, express_code=None,
                         barcode=row.barcode, attribute=row.get("attribute")) for row in first.values()]


def count_products(*, count, txt="", start=0, page_len=20) -> list:
    """:func:`search_count_products` 的行（``name, product_name, code, internal_code, express_code, barcode, attribute``）。

    - 没打字：本次盘点的物料 + 本盘点仓在库的物料（没指定仓时为本人能看的仓），按名称；
    - 打了字：**回车按码认得到的，下拉里也要有**——这家公司看得到的全部物料（在用的，加上本次盘点里停用的），像的在前，同样像的
      本次盘点的、本盘点仓在库的先列（12-31：表没导进去，下拉一条不出、回车却认到，手机上的人以为没有这件）。字段、写法、容错与全部
      物料搜索框同一份（`link_search.listed`）；一条原字对得上的都没有时，再按回车那条路认一次码（停用的、GTIN 的别种写法）。"""
    guard.require("count.read")
    task = _get(count)
    company = count_company(count)
    params = {"count": task.name}
    start, page_len = max(0, int(start or 0)), min(max(1, int(page_len or 20)), 50)
    if task.warehouse:
        params["warehouse"] = task.warehouse
        in_stock = "`tabERP Stock Balance`.warehouse = %(warehouse)s"
    else:
        in_stock = company_access.warehouse_query("ERP Stock Balance")
    if company:
        params["company"] = company
        owned = "(ifnull(express_company, '') = '' or express_company = %(company)s)"
    else:
        owned = company_access.product_query() or "1=1"
    listed = "`name` in (select product from `tabERP Stock Count Item` where `count` = %(count)s)"
    stocked = f"`name` in (select product from `tabERP Stock Balance` where qty_on_hand > 0 and {in_stock})"
    typed = " ".join(str(txt or "").split())
    if task.get("from_sheet"):
        # 上传来的：在这份表里找，后面接上表外编码完全相同的那件（同回车：认得到就能加一行，账面 0）；都没有才往下按全公司找
        found = _sheet_products(task.name, typed)
        here = {row.name for row in found}
        coded = [row for row in products_of_code(typed, company) if row["name"] not in here] if typed else []
        if found or coded or not typed:
            return [*found, *(frappe._dict(row) for row in coded)][start:start + page_len]
    where = [owned, f"({listed} or is_active = 1)" if typed else f"({listed} or (is_active = 1 and {stocked}))"]
    order = [*([f"({listed}) desc", f"({stocked}) desc"] if typed else []), "`product_name` asc", "`name` asc"]
    columns = ["product_name", "code", "internal_code", "express_code", "barcode", "attribute"]
    by_code = (lambda: [row["name"] for row in products_of_code(typed, company)]) if typed else None
    return link_search.listed(PRODUCT, where, params, typed, order, columns, start=start, limit=page_len, otherwise=by_code)


def by_place(count, options) -> list:
    """给不带「账面位置」一格的入口（CC 引导）：上传的表里分几个仓名写的同一件货，一行一个选项，值是盘点行号、说明带仓名。"""
    rows = {}
    if options and is_sheet(count):
        for row in frappe.get_all(ITEM, filters={"count": count, "product": ["in", [option[0] for option in options]]},  # bounded: 这一页选项的行
                                  fields=["name", "product", "sheet_warehouse", "unit"], order_by="sheet_warehouse asc, name asc", limit_page_length=0):
            rows.setdefault(row.product, []).append(row)
    out = []
    for option in options:
        here = rows.get(option[0]) or []
        out += [[row.name, option[1], " · ".join(filter(None, (row.sheet_warehouse, row.unit, option[2])))] for row in here] if len(here) > 1 else [option]
    return out


def picked(count, code) -> tuple:
    """:func:`by_place` 的一个值 → ``(物料, 盘点行或 None, 仓名 · 单位)``。"""
    row = frappe.db.get_value(ITEM, {"name": code, "count": count}, ["product", "name", "sheet_warehouse", "unit"], as_dict=True)
    return (row.product, row.name, " · ".join(filter(None, (row.sheet_warehouse, row.unit)))) if row else (code, None, "")


UNIT_OPTIONS = 10


def search_count_units(*, count, txt="") -> list:
    """按台的公司，录入框里打车架号 / 第二个号（一段也行）：列本公司在库的台，排在物料前面。回车按号认得到的这里都有
    （:func:`unit_of_code` 同一范围）；选中交回台的记录号，`lookup_count` 照扫到这一台处理。普通公司没有。"""
    from pearnly_erp_portal.inventory import serials

    guard.require("count.read")
    _get(count)
    company, typed = count_company(count), " ".join(str(txt or "").split())
    if not typed or not companies.unit_tracking(company):
        return []
    rows, listed = [], list(listed_units(count))
    for within in ([{"name": ["in", listed], "status": ["in", _listed_statuses(serials)]}] if listed else []) + [{"status": serials.IN_STOCK}]:  # 表里写到的台在前，不论现在还在不在库
        filters, or_filters = document_search.documents(serials.DOCTYPE, {"company": company, **within}, typed[:serials.MAX_NO])
        rows += [row for row in frappe.get_all(serials.DOCTYPE, filters=filters, or_filters=or_filters, order_by="serial_no asc",  # loop-query: 最多两次
                                               fields=["name", "product", "serial_no", "secondary_no", "color"], limit_page_length=UNIT_OPTIONS)
                 if row.name not in {kept.name for kept in rows}]
    rows = rows[:UNIT_OPTIONS]
    rows = rows or serials.lookup(typed, company, statuses=(serials.IN_STOCK,))[:UNIT_OPTIONS]  # GS1 码里的序列号
    names = dict(frappe.get_all(PRODUCT, filters={"name": ["in", [row.product for row in rows] or [""]]},
                                fields=["name", "product_name"], as_list=True, limit_page_length=UNIT_OPTIONS))
    return [[row.name, row.serial_no, " · ".join(filter(None, (names.get(row.product), row.secondary_no, row.color)))] for row in rows]


def _picked_unit(name, company, listed=()):
    """下拉里选中的那一台（:func:`search_count_units` 给的记录号）；不是台、不在库、不是这家的回 None。"""
    from pearnly_erp_portal.inventory import serials

    if not name or not companies.unit_tracking(company):
        return None
    return frappe.db.get_value(serials.DOCTYPE, {"name": name, "company": company, "status": ["in", _listed_statuses(serials) if name in listed else [serials.IN_STOCK]]},
                               ["name", "product", "serial_no", "secondary_no", "color", "warehouse"], as_dict=True)


def lookup_count(*, count, code=None, product=None):
    """查一个码/一个商品，准备录这一条：书上的行 + **别处还有多少**。

    `elsewhere` 是给录入弹窗用的（用户 2026-09-23："盘点时不提示'这件货的账在别处'——
    它默默记进盘点单的仓库"）：这件货在别的仓/仓位还有结存时，界面上要摆出来，让人自己决定
    是继续（确实是新仓）还是改盘点仓库。不算"错"，但不说清楚就会看着像"库存凭空多一条"。
    """
    guard.require("count.read")
    task = _get(count)
    own = bool(task.get("from_sheet"))
    company = count_company(count)
    listed = listed_units(count)
    unit = None
    if product and not code:
        unit = _picked_unit(product, company, listed)
        product = (_unit_product(unit, listed) or {"name": unit.product})["name"] if unit else product
    if code and not product and scan_codes.web_address(code):
        # 扫到的是网址（TIS 认证码等）：不查、不出「新建物料」，录入弹窗提示一句、相机接着扫（不弹提示框，同查不到；Cowork 同形状）
        return {"not_product_code": _(scan_codes.NOT_PRODUCT_CODE)}
    if own and code and not product:
        # 先认表里写的编码、条码：系统里那件可能没存这个码
        written = {row.product for row in frappe.get_all(ITEM, filters={"count": count}, or_filters={"code": code, "barcode": code},
                                                         fields=["product", "code", "barcode"], limit_page_length=20)
                   if text_search.same(row.code, code) or text_search.same(row.barcode, code)}
        if len(written) == 1:
            product, code = written.pop(), None
    if code and not product:
        matches = products_of_code(code, company)
        if len(matches) > 1:
            # 存量里撞了的码：几件都列出来让人选（再带 product 查一次），不默认挑一个
            return {"candidates": [{key: row.get(key) for key in ("name", "product_name", "attribute", "code", "internal_code",
                                                                  "barcode", "matched_by")} for row in matches]}
    found = product_of_code(code, company) if code and not product else frappe.db.get_value(
        PRODUCT, {"name": product}, "*", as_dict=True)
    if not found and code:
        unit = unit_of_code(code, company, listed)  # 按台管理：扫到的是车架号
        found = _unit_product(unit, listed) if unit else None
    if not found and code and not product:
        # 扫到系统没有的码是盘点里的正常一步（下一步当场新建物料），照官方 POS 扫不到码的做法不弹提示框：
        # 回一个结果，录入弹窗停相机、把「新建物料」摆在眼前（岳父 11-01 手机上被提示框挡住、按钮在画面下面）
        return {"not_found": True}
    if not found:
        frappe.throw(_(CODE_NOT_FOUND))
    rows = list_items(count=count, limit=0, product=found['name'])
    return {"product": {**{key: found.get(key) for key in ("name", "product_name", "barcode", "base_unit", "unit", "serial_kind",
                                                           "is_active", "attribute")},
                        "code": product_contracts.count_code(found),
                        # 录入屏「条码」一格：物料存的条码 / 二维码；没存时显示这次扫到的码（比如扫的是箱码），扫的就是编码则不出
                        "barcode_shown": product_contracts.shown_code(found) or (
                            str(code or "").strip() if code and str(code).strip() not in (
                                found.get("code"), found.get("internal_code"), found.get("express_code")) else ""),
                        # 那一格显示的是内部编码还是系统编码：录入屏按它换标签（用户 11-01 批准改文案）
                        "code_internal": bool(product_contracts.internal_code(found)),
                        "category_name": product_categories.names([found.get("category")]).get(found.get("category")) or "",
                        # 有物料修改权的人在录入屏多一个「编辑」，开物料页的编辑弹窗（主会话 11-01 批复 ④）
                        "can_edit": guard.has("products.manage")},
            "rows": rows,
            "from_sheet": own, "unit_row": listed.get(unit.name) if unit else None,  # 表里写到的这一台在哪一行
            "elsewhere": [] if own else elsewhere_positions(found["name"], {r["warehouse"] for r in rows}),
            "recorded": recorded_entries(count, [r["name"] for r in rows]),
            "stock_token": "" if own else count_state.stock_token(found['name']),
            "warehouse": task.warehouse, "warehouse_name": _warehouse_label(task.warehouse),
            "track_serial": bool(unit) or per_unit(found, company), "unit": dict(unit) if unit else None,
            "units": units_here(count, found["name"]) if unit or per_unit(found, company) else []}


def units_here(count, product) -> list:
    """按台管理的商品：这份盘点的仓里在库的台，标出这份盘点里盘到了没有（录入弹窗的车辆清单）。"""
    from pearnly_erp_portal.inventory import serials

    warehouse = frappe.db.get_value(COUNT, count, "warehouse")
    counted = set(frappe.get_all(ENTRY, filters={"count": count, "product": product, "voided": 0,  # bounded: 一份盘点一个车型
                                                 "serial": ["is", "set"]}, pluck="serial", limit_page_length=0))
    if is_sheet(count):  # 上传来的：表里写到的那几台
        return [{"name": unit.name, "serial_no": unit.serial_no, "secondary_no": unit.secondary_no, "color": unit.color,
                 "counted": bool(counted.intersection(unit["names"]))} for unit in sheet_units(count, product)]
    rows = frappe.get_all(serials.DOCTYPE, filters={"product": product, "warehouse": warehouse, "status": serials.IN_STOCK},
                          fields=["name", "serial_no", "secondary_no", "color"],  # bounded: 一个仓一个车型的在库台
                          order_by="serial_no asc", limit_page_length=500)
    return [{**row, "counted": row.name in counted} for row in rows]


def recorded_entries(count: str, items: list) -> list:
    """这件货在本次盘点里**已经记过**的（谁、在哪、多少）：多人分区盘点时扫到别人盘过的货，
    当场看得见，免得同一架货被两个人各数一遍（用户 2026-10-15 多人协作口径）。"""
    out = []
    for entry in list_entries(count=count, limit=0, items=items):
        if entry["item"] in items and not entry["voided"]:
            out.append({"counted_by": entry["counted_by_name"],
                        "warehouse_name": entry["warehouse_name"], "location": entry.get("location") or "",
                        "qty": entry["qty"]})
    return out


def elsewhere_positions(product_id: str, here: set) -> list:
    """这件货在**别的**仓里的结存（`here` 是这次盘点已经看过的那几个仓）。"""
    # ⚠️ 结存表里**没有** `unit` 列（成本/数量才是它的字段）：单位从商品主档取
    # （库存单位优先，与 `stock.resolve_factor` 同一个口径）。
    product = frappe.db.get_value(PRODUCT, product_id, ["base_unit", "unit"], as_dict=True) or {}
    unit = product.get("base_unit") or product.get("unit") or ""
    out = []
    balances = frappe.db.get_all(BALANCE, filters={"product": product_id, **warehouses.scope_filter()},
                                 fields=["warehouse", "qty_on_hand"],
                                 order_by="qty_on_hand desc, warehouse asc")
    labels = _warehouse_labels(balance.warehouse for balance in balances)
    for balance in balances:
        if balance.warehouse in here:
            continue
        if not flt(balance.qty_on_hand, 3):
            continue
        out.append({"warehouse_name": labels.get(balance.warehouse) or "", "qty": float(balance.qty_on_hand),
                    "unit": unit})
    return out


def _found_at(task, warehouse, location) -> tuple:
    """这条记录的实际仓与仓位。上传来的盘点不挂系统的仓：照这份盘点的归属记，仓位是自由文字。"""
    if task.get("from_sheet"):
        return task.warehouse, positions.clean_location(location)
    place = warehouses.required(warehouse, company=count_company(task.name))
    return place, positions.check(place, location)


def add_entry(*, count, qty, item=None, code=None, product=None, warehouse=None, location=None,
              note=None, request_id=None, photos=None, source="Desk", stock_token=None, serial=None) -> dict:
    """A record belongs to a book row (product × warehouse); warehouse/location describe where it was found."""
    guard.require("count.write")
    if source != "Import":
        count_import.refuse_while_importing(count)  # 表里那几行还没进，这时记会另起一行
    photos = _store_photos(photos)  # 拿锁之前存好（原件层是网络上传）
    count_state.lock_task(count)
    task = _get(count)
    quantity = _qty(qty)
    if quantity < 0:
        frappe.throw(_(QUANTITY_REQUIRED))
    unit = None
    listed = {} if source == "Import" else listed_units(count)  # 导入自己给对了行与台，不逐台把整份表重读一遍
    if item:
        row = _item(item)
        if row['count'] != count:
            frappe.throw(_(ITEM_NOT_FOUND))
        product_id = row['product']
        if code or serial or per_unit(frappe.db.get_value(PRODUCT, product_id, ["track_serial"], as_dict=True),
                                      count_company(count)):
            found, unit = _scanned(code, product_id, serial, count_company(count), listed)
            if found["name"] != product_id:
                frappe.throw(_(CODE_NOT_FOUND))
            if unit and listed.get(unit.name, item) != item:
                item = listed[unit.name]  # 表里写到的台只记在它自己那一行
                row = _item(item)
        # 取仓按这份盘点的公司：手机上员工的当前公司可能不是盘点那家（10-30）
        actual_warehouse, actual_location = _found_at(task, warehouse if warehouse is not None else row['warehouse'], location)
    else:
        found, unit = _scanned(code, product, serial, count_company(count), listed)
        product_id = found['name']
        actual_warehouse, actual_location = _found_at(task, warehouse or task.warehouse, location)
        item = (listed.get(unit.name) if unit else None) or _insert_item(count, found, actual_warehouse,
                            stock_service.current_balance(product_id, actual_warehouse).qty)
        row = _item(item)
    if request_id:
        seen = frappe.db.get_value(ENTRY, {"request_id": request_id}, "*", as_dict=True)
        if seen:
            if (seen['count'], seen['item'], seen['warehouse'], seen['location'] or '',
                flt(seen['qty'], 3), seen['note'] or '') != (
                    count, item, actual_warehouse, actual_location, flt(quantity, 3), note or ''):
                frappe.throw(_(REQUEST_CONFLICT))
            return {"entry": seen['name'], "item": item, "qty": seen['qty'], "deduped": True}
    if unit:
        # 按台：一台记一条、数量就是 1；同一份盘点里同一台不重复记。别的仓的车也能记在实际盘到的地方：
        # 过账时原处减 1、实际处加 1，台跟着走（`_unit_sources`，主会话 10-26）
        quantity = Decimal(1)
        if counted_already(count, unit.name):
            frappe.throw(_(UNIT_COUNTED) + f": {unit.serial_no}")
    token = _record_revision(count, product_id, stock_token)
    if not row['counted']:
        basis = (stock_service.contracts.Balance(qty=_qty(row['book_qty']), value=None, unit=None) if task.get("from_sheet")
                 else stock_service.current_balance(product_id, row['warehouse']))
        frappe.db.set_value(ITEM, item, {"basis_qty": basis.qty, "basis_set": 1,
                                        "basis_unit_cost": basis.unit or 0,
                                        "basis_cost_known": int(basis.unit is not None),
                                        "stock_token": token}, update_modified=False)
    entry = frappe.get_doc({"doctype": ENTRY, "count": count, "item": item, "product": product_id,
        "warehouse": actual_warehouse, "location": actual_location, "qty": flt(quantity, 3),
        "request_id": request_id, "note": note, "source": source, "serial": unit.name if unit else None,
        "counted_by": frappe.session.user, "counted_at": now(), "version": 1})
    count_state.write_document(entry, "insert")
    _save_photos(entry.name, photos)
    _recount_item(item, count)
    return {"entry": entry.name, "item": item, "qty": flt(quantity, 3), "deduped": False}


def edit_entry(*, entry, qty=None, voided=None, version=None, photos=None, location=None,
               warehouse=None, note=None, stock_token=None) -> dict:
    guard.require("count.write")
    photos = _store_photos(photos)  # 拿锁之前存好（原件层是网络上传）
    parent = frappe.db.get_value(ENTRY, entry, "count")
    count_state.lock_task(parent)
    doc = frappe.get_doc(ENTRY, entry)
    if version is not None and int(version) != int(doc.version):
        frappe.throw(_(VERSION_STALE))
    if voided is None or voided not in (True, 1, "1", "true"):
        _record_revision(parent, doc.product, stock_token)
    if qty is not None:
        quantity = _qty(qty)
        if quantity < 0 or (doc.get("serial") and quantity != 1):
            frappe.throw(_(QUANTITY_REQUIRED))
        doc.qty = flt(quantity, 3)
    if voided is not None:
        restoring = doc.voided and voided not in (True, 1, "1", "true")
        if restoring and doc.get("serial") and counted_already(parent, doc.serial, restoring=True):
            frappe.throw(_(UNIT_COUNTED))  # 恢复作废的那条之前，这一台已经另记过了
        doc.voided = 1 if voided in (True, 1, "1", "true") else 0
    if is_sheet(parent):  # 上传来的不挂系统的仓，仓位是自由文字
        doc.location = doc.location if location is None else positions.clean_location(location)
        warehouse = location = None
    if location is not None:
        place = warehouses.required(warehouse, company=count_company(parent)) if warehouse is not None else doc.warehouse
        before = (doc.warehouse, doc.location or "")
        doc.location = positions.clean_location(location)
        if (place, doc.location) != before:
            positions.check(place, doc.location)  # 没改的旧仓位照留（清单之前记的）
    if warehouse is not None:
        doc.warehouse = warehouses.required(warehouse, company=count_company(parent))
    if note is not None:
        doc.note = note
    doc.version = int(doc.version) + 1
    doc.counted_by = frappe.session.user
    doc.counted_at = now()
    count_state.write_document(doc, "save")
    if photos:
        _save_photos(doc.name, photos)
    _recount_item(doc.item, parent)
    return {"entry": doc.name, "item": doc.item, "voided": bool(doc.voided),
            "qty": flt(doc.qty, 3), "version": doc.version}


def recount_product(*, count, product, item=None, serial=None):
    """Explicit recount preserves old observations as voided audit rows. 上传来的盘点给了 ``item`` 就只重盘那一行（同一件货在表里
    可以按仓名有几行）；在线盘点照旧整件一起重盘。给了 ``serial``（认到台）就只作废这一台的记录，同车型别的台不动（D-292）。"""
    guard.require("count.write")
    count_state.lock_task(count)
    stock_service.lock_products([product])
    only = {"name": item} if item and is_sheet(count) else {}
    items = frappe.get_all(ITEM, filters={"count": count, "product": product, **only}, pluck="name")
    one = {"serial": ["in", _same_unit(count, serial)]} if serial else {}
    rows = frappe.get_all(ENTRY, filters={"count": count, "product": product, "voided": 0, "item": ["in", items or [""]], **one},
                          fields=["name", "version"])
    for row in rows:
        edit_entry(entry=row.name, voided=1, version=row.version)
    for item in items:
        _recount_item(item, count)
    return {"ok": True, "voided": len(rows)}


def list_entries(*, count, item=None, limit=50, start=0, items=None) -> list[dict]:
    """`items`：只要这几行的记录（查找一件货时用），不给就是全部。"""
    guard.require("count.read")
    own = bool(_get(count).get("from_sheet"))
    filters = {"count": count}
    if item:
        filters["item"] = item
    if items is not None:
        filters["item"] = ["in", list(items) or [""]]
    result = frappe.get_list(
        ENTRY, filters=filters,
        fields=["name", "item", "product", "warehouse", "location", "qty", "voided", "version",
                "photo_total", "note", "counted_by", "counted_at", "source", "serial"],
        order_by="counted_at desc, name desc",
        limit_start=int(start or 0), limit_page_length=_size(limit),
    )
    # Export the frozen item labels, not today's possibly renamed product master.
    items = {row.name: row for row in frappe.get_list(
        ITEM, filters={"count": count}, fields=["name", "product_name", "code", "unit",
                                               "warehouse", "sheet_warehouse"], limit_page_length=0)}
    numbers = dict(frappe.get_all("ERP Serial No", filters={"name": ["in", [r.serial for r in result if r.serial] or [""]]},
                                  fields=["name", "serial_no"], as_list=True,  # bounded: 这一页记录上的台
                                  limit_page_length=len(result) or 1))
    # 盘点人显示姓名（用户 10-30 个人信息加姓名；没填过的老账号是用户名），页面、导出、分区都用这一格
    people = person_names.display_names(row.counted_by for row in result)
    labels = _warehouse_labels([row.warehouse for row in result] + [items[row.item].warehouse for row in result])
    def place(row, warehouse):
        return (items[row.item].sheet_warehouse if own else labels.get(warehouse)) or ""

    return [dict(row, warehouse_name=place(row, row.warehouse), serial_no=numbers.get(row.serial) or "",
                 counted_by_name=people.get(row.counted_by) or "",
                 product_name=items[row.item].product_name, code=items[row.item].code,
                 unit=items[row.item].unit,
                 book_warehouse_name=place(row, items[row.item].warehouse)) for row in result]


def entries_total(*, count, item=None) -> int:
    """记录的条数（列表分页要用）。"""
    guard.require("count.read")
    _get(count)
    filters = {"count": count}
    if item:
        filters["item"] = item
    return frappe.db.count(ENTRY, filters)


def photos_total(*, count) -> int:
    """这份盘点所有记录的照片张数（导出估大小用）。"""
    guard.require("count.read")
    _get(count)
    rows = frappe.get_all(ENTRY, filters={"count": count}, fields=[{"SUM": "photo_total", "as": "photos"}])
    return int((rows[0].photos if rows else 0) or 0)


def entry_photos(entry: str) -> list[dict]:
    guard.require("count.read")
    _get(frappe.db.get_value(ENTRY, entry, "count"))
    return frappe.get_list("File", filters={"attached_to_doctype": ENTRY,
                                            "attached_to_name": entry},
                           fields=["name", "file_url", "file_name"], order_by="creation asc",
                           limit_page_length=PHOTO_LIMIT)


def item_photos(*, count, item) -> list[dict]:
    """该商品在**本任务里所有记录**的照片（记录弹窗表格下面那一片，含作废记录）。
    带上记录自己的位置与时间，看图片时知道是哪一次、在哪儿拍的。"""
    guard.require("count.read")
    _get(count)
    entries = list_entries(count=count, item=item, limit=0)
    if not entries:
        return []
    by_entry = {row["name"]: row for row in entries}
    photos = frappe.get_list(
        "File", filters={"attached_to_doctype": ENTRY,
                         "attached_to_name": ("in", list(by_entry))},
        fields=["name", "file_url", "file_name", "attached_to_name"],
        order_by="creation asc", limit_page_length=0)
    return [dict(photo, entry=photo["attached_to_name"],
                 qty=by_entry[photo["attached_to_name"]].get("qty"),
                 warehouse_name=by_entry[photo["attached_to_name"]].get("warehouse_name"),
                 location=by_entry[photo["attached_to_name"]].get("location"),
                 voided=by_entry[photo["attached_to_name"]].get("voided"),
                 counted_at=by_entry[photo["attached_to_name"]].get("counted_at"))
            for photo in photos]
