"""Submit a purchase, settlement and stock receipt in one transaction."""
import hashlib
import json

import frappe
from frappe import _
from frappe.utils import getdate, now, nowdate
from pearnly_core.execution import state as pearnly_state

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.express import push as express_push, written
from pearnly_erp_portal.inventory import positions, serials, stock, warehouses
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.masters import document_department, new_master
from pearnly_erp_portal.numbering import service as numbering
from pearnly_erp_portal.products import line_memory, ticket_units
from pearnly_erp_portal.products import purchase as purchase_items
from pearnly_erp_portal.purchasing import access, amounts, category_memory, contracts, files, settings
from pearnly_erp_portal.masters import access as master_access

KINDS = {"purchase_invoice", "expense", "goods", "service"}
METHODS = {"cash", "transfer", "promptpay", "bank", "cheque", "other"}
HEAD_FIELDS = ("doc_no", "due_date", "currency", "fx_rate", "supplier_tax_id", "supplier_branch_type",
               "supplier_branch_no", "supplier_branch_name", "supplier_address", "requester",
               "requester_user", "notes", "source", "external_ref", "image_sha256", "printed_total", "ocr_review")
LINE_FIELDS = ("item_type", "product", "product_ref", "description", "code", "barcode", "qty", "unit",
               "unit_price", "discount", "vat_rate", "wht_rate", "category", "subcategory",
               "warehouse", "new_item", "unit_read", line_memory.CHOSEN)


def flag(value, default=False):
    return default if value is None else value in (True, 1, "1", "true", "True")


def _ledger(company, day):
    """ERP 认不出的行再按这张单写进的那本账套认（`express.book_match.matcher`）；不接 Express 回 None。"""
    from pearnly_erp_portal.express import book_match

    return book_match.matcher(company, book_match.book_for(company, day))


def _book_party(company, tax, options, day):
    """ERP 里没有这个供应商：按这张单写进的那本账套已读回的供应商表认（同税号 + 分店唯一），认出就认领或补建带 Express 码的档
    （`express.book_match.party`，11-30），不再按票面另建一条、写进去后才挂码。"""
    from pearnly_erp_portal.express import book_match

    branch = options.get("branch_no") if options.get("branch_type") == "branch" else "00000"
    return book_match.party("supplier", company, tax, branch, day)


SUPPLIER_PARTY_FIELDS = ("express_code", "ledger", "supplier_name", "tax_id", "branch_no")


def _supplier_key(payload, company=None, *, claim=True, pick=False):
    """这张单提交时挂哪份供应商档 → ``(档名, 账套那条的字段)``：表单选的 > 按税号（或没税号时按名称）认 > ERP 先前建过没挂码的 >
    本单账套里同税号唯一的那条。``claim=False`` 只查（提交前的写账判定，:func:`submitted_supplier`）：账套那条不认领、回它的字段；
    名称认出几条不报错、回空（提交时照样报）。"""
    from pearnly_erp_portal.express import book_match
    from pearnly_erp_portal.masters.selection import match_party, require_pick, several_by_tax, unlinked_party

    key = payload.get("supplier")
    if key:
        return key, None
    name = str(payload.get("supplier_name") or "").strip()
    tax = payload.get("supplier_tax_id")
    options = {"branch_type": payload.get("supplier_branch_type"), "branch_no": payload.get("supplier_branch_no")}
    if pick:
        require_pick("supplier", tax, name, company)  # 网页表单：同税号几个档必须在供应商栏选一个（同销售）
    if tax and several_by_tax("supplier", tax, company=company):
        # 同税号几个档（12-14 用户：每批必选、不预选）：分店号恰好对上一条也不挂它；用不挂码的本地档（没有就随单新建），写账时按记号问
        return unlinked_party("supplier", tax, **options), None
    # 同税号几条分不出：先用 ERP 自己先前建过的那条，没有再按名称 / 新建；挂哪条 Express 档写账时在 ERP 里选一次
    key = match_party("supplier", name, tax_id=tax, company=company, day=payload.get("doc_date"),
                      ambiguous="none" if tax or not claim else "throw", **options) \
        or (unlinked_party("supplier", tax, **options) if tax else None)
    if key or not tax:
        return key, None
    if claim:
        return _book_party(company, tax, options, payload.get("doc_date")), None
    branch = options.get("branch_no") if options.get("branch_type") == "branch" else "00000"
    found = book_match.party_values("supplier", company, tax, branch, payload.get("doc_date"))
    return None, found[1] if found else None


def submitted_supplier(payload, company=None):
    """提交时这张单会挂上的供应商档（:data:`SUPPLIER_PARTY_FIELDS` 那几栏），提交前的写账判定用（`express.push.form_document`）：
    与提交（:func:`_supplier`）同一个认法、只查不建；随单将认领的账套那条按它的字段；将新建的回 None（新档的税号、分店就是
    表单上的，推送时单上的那几栏为准）。判定与推送因此按同一个对方记、找「要人选一次」的答案（12-02）。"""
    key, booked = _supplier_key(payload, company, claim=False)
    if key:
        return frappe.db.get_value("ERP Supplier", key, SUPPLIER_PARTY_FIELDS, as_dict=True)
    return frappe._dict({field: booked.get(field) for field in SUPPLIER_PARTY_FIELDS}) if booked else None


def _supplier(payload, company=None, started=None, pick=False):
    name = str(payload.get("supplier_name") or "").strip()
    key = _supplier_key(payload, company, pick=pick)[0]
    if key:
        if not frappe.db.exists("ERP Supplier", key):
            frappe.throw(_("Supplier not found. Please select the supplier again."))
        doc = frappe.get_doc("ERP Supplier", key)
        if not master_access.usable(getattr(doc, master_access.OWNER, None), company):
            # 别家公司 Express 同步来的档不能挂在这家的单上（主档按公司隔离，服务端也拒；10-24 验收）
            frappe.throw(_("Supplier not found. Please select the supplier again."))
        if not doc.is_active:
            frappe.throw(_("Supplier is disabled"))
        name = name or doc.supplier_name
        for target, field in (("supplier_tax_id", "tax_id"), ("supplier_branch_type", "branch_type"),
                              ("supplier_branch_no", "branch_no"), ("supplier_branch_name", "branch_name"),
                              ("supplier_address", "address")):
            if target not in payload:
                payload[target] = doc.get(field)
    if not name:
        frappe.throw(_("Supplier is required"))
    branch = payload.get("supplier_branch_type") or "none"
    if branch == "head":
        branch = "head_office"
    if branch not in ("head_office", "branch", "none"):
        frappe.throw(_("Invalid value"))
    if branch == "branch" and not str(payload.get("supplier_branch_no") or "").strip():
        frappe.throw(_("Branch No is required"))
    payload["supplier_branch_type"] = branch
    if not key:
        new_master.settle("ERP Supplier", name, payload.get("supplier_tax_id"))
        doc = frappe.get_doc({"doctype": "ERP Supplier", "supplier_name": name,
            "tax_id": payload.get("supplier_tax_id"), "branch_type": branch,
            "branch_no": payload.get("supplier_branch_no"), "branch_name": payload.get("supplier_branch_name"),
            "address": payload.get("supplier_address"), "is_active": 1,
            # 单据开始时已接上 Express 的公司：随单建的档先归这家公司（不对全租户各家都可见），写进去后挂上 Express 码（`push.link_party`）
            "express_company": express_push.owner(company, started)}).insert(ignore_permissions=True)
        key = doc.name
    return key, name


def _lines(payload):
    rows = payload.get("lines")
    if not isinstance(rows, list) or not rows:
        frappe.throw(_("Items are required"))
    result = []
    for raw in rows:
        row = {key: raw[key] for key in LINE_FIELDS if key in raw}
        row["description"] = str(row.get("description") or "").strip()
        # 没给类型的行（LINE 以外的旧调用方、接口）提交时按预选补（`line_memory.fill`），给了的照人定的
        row["item_type"] = row.get("item_type") or None
        if not row["description"] or row["item_type"] not in ("goods", "service", None):
            frappe.throw(_("Item Name is required"))
        for key in ("category", "subcategory"):
            if row.get(key):
                category = frappe.get_doc("ERP Purchase Category", row[key])
                category.check_permission("read")
                if key == "subcategory" and category.parent_category != row.get("category"):
                    frappe.throw(_("Invalid value"))
                if key == "category" and category.parent_category:
                    frappe.throw(_("Invalid value"))
        result.append(row)
    return result


def preview(payload):
    guard.require("purchase.read")
    return _calculate(payload)


def _calculate(payload):
    override = None
    if flag(payload.get("amount_override")):
        override = {field: payload.get("override_" + key) for field, key in
                    (("subtotal", "subtotal"), ("discount_total", "discount"),
                     ("vat_amount", "vat"), ("grand_total", "grand"))}
    try:
        return amounts.calculate(payload.get("lines"), has_vat=flag(payload.get("has_vat"), True),
            price_mode=payload.get("price_mode") or "exclusive", discount_total=payload.get("discount_total", 0),
            rounding=payload.get("rounding", 0), amount_override=override, discount_before_vat=True,
            vat_from_total=True)
    except (ValueError, KeyError, ArithmeticError) as exc:
        frappe.throw(_(str(exc)))


def post(payload, *, request_id, name=None, amended_from=None, finalize=None, allow_duplicate=False, fresh=False,
         pick_party=False, ledger_voided=None):
    """`allow_duplicate` is server-only (LINE intake, user 2026-09-25: duplicates are
    recorded, not blocked); the web API cannot pass it. ``pick_party``：网页表单提交，同税号几个供应商档时必须在供应商栏选一个
    （`masters.selection.require_pick`）。``ledger_voided``：「修改」已写进账本的原单时的确认码（`express.written`）。"""
    guard.require("purchase.write")
    if not isinstance(payload, dict) or not request_id or len(str(request_id)) > 140:
        frappe.throw(_("Invalid value"))
    payload = dict(payload)
    fingerprint = hashlib.sha256(json.dumps([payload, name, amended_from], sort_keys=True,
                                           ensure_ascii=False, default=str).encode()).hexdigest()
    # Serialize auto-item matching until commit. Unique request_id remains the durable replay guard.
    with pearnly_state.store().lock(pearnly_state.store().make_key("erp-purchase-post"), timeout=120, blocking_timeout=20):
        if fresh:
            # 网页入口（11-28 B ②）：拿到锁后结束读视图（到这里还没写过），之后读到的草稿、原单、付款都是别人刚提交的值——
            # 「修改」作废原单时按最新的付款冲回。LINE / CC 在锁卡片之后调这里，不能提交（会放掉卡片锁），不传 fresh
            frappe.db.commit()
        try:
            # 加锁读查重：读视图早于拿锁，普通读看不到另一路刚提交的同号单（11-28 B ③）；锁住这一行到本事务结束
            existing = frappe.db.get_value("Purchase Document", {"request_id": request_id},
                                           ["name", "status", "request_hash", "company", "owner"], as_dict=True,
                                           for_update=True)
            if existing:
                # 权限同 `access.get_document`（公司、只看自己的），按加锁读到的这几列判：这张可能是读视图之后才建的，
                # 普通 get_doc 读不到它
                if access.document_permission(existing, "read", frappe.session.user) is False:
                    frappe.throw(_("Not permitted"), frappe.PermissionError)
                frappe.has_permission("Purchase Document", "read", throw=True)  # 角色那一层（原来 doc.check_permission）
                if existing.request_hash != fingerprint:
                    frappe.throw(_("Request ID already exists"))
                return {"name": existing.name, "status": existing.status, "duplicate": True}
            picked = bool(payload.get("supplier")) and not payload.get(express_push.MATCHED)
            result = _post(payload, request_id, fingerprint, name, amended_from, allow_duplicate, pick_party, ledger_voided)
            if picked and not pick_party:
                express_push.remember_picked_party("Purchase Document", result["name"])  # LINE / CC 里人选的对方；下面转记的逐张答案更近，以它为准
            if finalize:
                finalize(result)
            if pick_party and picked:
                # 人在栏里选的档：存下的单分不出是人选的还是系统挂的，要分得出时记成这张票的答案（12-14、12-27 D-139 / D-140）
                express_push.remember_picked_party("Purchase Document", result["name"])
            express_push.queue("Purchase Document", result["name"])  # 接了 Express 的站点：提交后交给事务所的账本
            frappe.db.commit()
            return result
        except Exception:
            frappe.db.rollback()
            raise



def _not_split(names):
    """同一原件的单里去掉网页一个文件拆出来的另几张（`integrations.intake.split_documents`）：它们不算重复。"""
    from pearnly_erp_portal.integrations import intake

    split = intake.split_documents("purchase", names)
    return [name for name in names if name not in split]

def _post(payload, request_id, fingerprint, name, amended_from, allow_duplicate=False, pick_party=False,
          ledger_voided=None):
    kind = contracts.landing_kind(payload.get("doc_kind")) or "purchase_invoice"
    if kind not in KINDS:
        frappe.throw(_("Invalid value"))
    doc = access.get_document(name, write=True, lock=True) if name else frappe.new_doc("Purchase Document")
    if name and doc.status != "draft":
        frappe.throw(_("Document has already been submitted"))
    original = access.get_document(amended_from, write=True, lock=True) if amended_from else None
    if original and original.status != "submitted":
        frappe.throw(_("Document has already been cancelled"))
    if original:
        written.require(original, ledger_voided)  # 账本里那张还在（或可能在）就先不改，免得两张都在（D-86）
    # Resolve once before any row uses a warehouse. Existing records and their
    # corrections retain their company even when the user's active company changed.
    company = companies.document_company(doc.get("company") if name else
                original.get("company") if original else payload.get("company"))
    if original and original.get("company") and original.company != company:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    day = str(getdate(payload.get("doc_date") or nowdate()))
    from pearnly_erp_portal.purchasing import amendment, recognition
    from pearnly_erp_portal.recognition import payment as printed_payment

    printed_payment.require(payload)  # 识别来的票没选付款的不收（用户 12-23）
    # 小票 / 简易税票抵不抵（用户 12-03 提交前定）：按 Tax Invoice 勾选重排「不可抵扣的增值税」行，网页的勾选按供应商记住
    payload = recognition.fit_slip(payload, company)
    payload = amendment.with_due_mark(payload)  # 到期日是票面写的 / 人填的才记标记
    raw_lines = list(payload.get("lines") or []) if isinstance(payload.get("lines"), list) else []
    payload["lines"] = _lines(payload)
    totals = _calculate(payload)
    if payload.get("currency", "THB") not in ("THB", "USD", "EUR", "CNY", "JPY", "SGD"):
        frappe.throw(_("Invalid Currency"))
    if payload.get("currency", "THB") != settings.read_settings()["base_currency"] and not payload.get("fx_rate"):
        frappe.throw(_("Exchange Rate is required"))
    rate = amounts.decimal(payload.get("fx_rate", 1))
    if rate <= 0:
        frappe.throw(_("Exchange Rate must be greater than zero"))
    has_vat = flag(payload.get("has_vat"), True)
    if has_vat and not str(payload.get("doc_no") or "").strip():
        frappe.throw(_("Supplier Invoice No is required"))
    if payload.get("image_sha256") and not allow_duplicate:
        duplicates = _not_split(frappe.get_all("Purchase Document", filters={"image_sha256": payload["image_sha256"],
            "status": ["!=", "void"]}, pluck="name"))
        if any(key not in (name, amended_from) for key in duplicates):
            frappe.throw(_("Document already exists"))
    # 单据开始时刻（草稿按建草稿、「修改」按原单，`push.started`）：随单建的供应商归不归这家公司按它
    started = express_push.started("Purchase Document", amended_from or name) if (amended_from or name) else None
    supplier, supplier_name = _supplier(payload, company, started, pick_party)
    if payload.get("source") in ("line", "cc"):
        # LINE 录单、CC 对话收单没有选分类的地方：按这个供应商记住的分类补上空着的行（网页在识别时已预填，人可以改）。
        category_memory.fill(supplier, totals["lines"])
    reference = contracts.duplicate_key(supplier, payload.get("doc_no"))
    if reference and settings.read_settings()["dedupe_block"] and not allow_duplicate:
        duplicates = frappe.get_all("Purchase Document", filters={"dedupe_ref": reference,
                    "status": ["!=", "void"]}, pluck="name")
        if any(key not in (name, amended_from) for key in duplicates):
            frappe.throw(_("Supplier Invoice No already exists"))
    # 仓库按行（11-19，同 Express 原生 RR / HP 明细行选仓）：行上的仓为准；单头给的仓只作没写仓那几行的默认（CC / 接口照旧可传）
    place = positions.header(payload.get("warehouse"), company=company)
    # 每一行对哪件物料、入不入库（11-06 按行选物料与库存）：没定类型的行按记忆 / 认出的物料预选补上，定了的不动
    open_rows = [row for row in totals["lines"] if not row.get("item_type")]
    ticket_units.mark_written(open_rows)
    line_memory.fill(open_rows, company=company, direction="purchase",
                     party_tax=payload.get("supplier_tax_id"), party_name=supplier_name, expense=kind in ("expense", "service"),
                     ledger=_ledger(company, day) if open_rows else None)
    line_memory.require_picked(totals["lines"], original, doc if name else None, company=company, direction="purchase")
    rows, created = [], []
    for row in totals["lines"]:
        row = purchase_items.resolve(dict(row), create=flag(payload.get("auto_create_product"), True),  # overwrite-ok: 物料的单位在 `line_unit` 里锁住重读才写
                                     currency_rate=rate, company=company, created=created)
        if flag(payload.get("update_stock"), True) and row["item_type"] == "goods" and not row.get("product"):
            frappe.throw(_("Please select an Item"))
        rows.append(positions.prepare(row, place["warehouse"], company=company))
    # 单头存默认仓：没给就是第一条入库行的仓（列表、Express 兜底用它）
    place["warehouse"] = place["warehouse"] or next((row["warehouse"] for row in rows if row.get("warehouse")), None)
    # 部门（12-22）：单头一个、可以留空；载荷没给这一栏的入口取建议值，「修改」没给的照原单（原单空着就空着）
    department = document_department.settle(
        company, document_department.PURCHASE,
        payload.get("department", (original.get("department") or "") if original else document_department.NOT_GIVEN),
        keep=(original or doc).get("department"), day=day, warehouse=place["warehouse"],
        was_cleared=None if (original or doc).is_new() else (original or doc).get("department_cleared"))
    if original:
        _cancel(original, _("Amended"))
    doc.update({key: payload.get(key) for key in HEAD_FIELDS})
    doc.company = company
    doc.update(place)
    doc.update(department)
    doc.update({"doc_kind": kind, "doc_date": day, "supplier": supplier, "supplier_name": supplier_name,
        "currency": payload.get("currency") or "THB", "fx_rate": rate,
        "system_no": doc.get("system_no") or numbering.allocate(direction="purchase", on=day,
              exists=lambda value: bool(frappe.db.exists("Purchase Document", {"system_no": value}))),
        "calculation_version": amounts.CURRENT_VERSION, "status": "submitted", "has_vat": int(has_vat),
        "request_id": request_id, "request_hash": fingerprint, "dedupe_ref": reference,
        "corrected_from": amended_from, "price_mode": payload.get("price_mode") or "exclusive",
        # 入不入库按行定：有一行入库就是 1（旧接口明确传 0 的整张不入库，照旧）
        "update_stock": int(flag(payload.get("update_stock"), True) and any(row["item_type"] == "goods" for row in rows)),
        "auto_create_product": int(flag(payload.get("auto_create_product"), True)),
        "is_paid": int(flag(payload.get("is_paid"), True)),
        "payment_method": payload.get("payment_method") or "cash",
        "amount_override": int(flag(payload.get("amount_override"))),
        "discount_total": totals["discount_total"], "rounding": totals["rounding"],
        "summary": ", ".join(row["description"] for row in rows), "lines": rows})
    # 按台管理的商品：这一行登记的台（页面随行交来，`inventory.serials`）；商品按认出 / 新建后的那件记
    serials.set_doc_serials(doc, [{**row, "serials": (raw.get("serials") if isinstance(raw, dict) else None)}
                                  for row, raw in zip(rows, raw_lines)])
    for key in ("subtotal", "discount", "vat", "grand"):
        doc.set("override_" + key, payload.get("override_" + key, 0))
    if doc.payment_method not in METHODS:
        frappe.throw(_("Invalid value"))
    doc.paid_amount = totals["net_payable"] if doc.is_paid else 0
    doc.payments = []
    if doc.is_paid and doc.paid_amount:
        doc.append("payments", {"payment_date": day, "amount": doc.paid_amount, "method": doc.payment_method})
    doc.flags.purchase_action = True
    doc.save()
    printed_payment.remember(company, "purchase", payload, supplier_name, day)
    category_memory.learn(supplier, doc.lines)
    line_memory.learn(company, "purchase", doc.supplier_tax_id, supplier_name, doc.lines, doc.name)
    for product in created:  # 随单新建的物料记下是哪张单建的（物料页「来由」）
        frappe.db.set_value("ERP Product", product, {"origin_doctype": "Purchase Document", "origin_name": doc.name},
                            update_modified=False)
    if doc.update_stock:
        units = serials.line_serials(doc)
        goods = [{"product": row.product, "qty": row.qty, "unit": row.unit, "serials": units.get(row.idx, []),
                  "unit_cost": amounts.decimal(row.line_total) / amounts.decimal(row.qty) * rate,
                  **positions.saved(row, company=company)} for row in doc.lines if row.item_type == "goods" and row.product]
        if goods:
            # 入库到**这张采购单上明确的仓**（多仓公司人自己选）；行上没写时只认
            # 「这家公司只有一个仓」，多个仓报错让人选——服务端不再落卖货仓（多仓闭环 P1，问 1）。
            place = warehouses.receiving(goods[0].get("warehouse"), company=company)
            stock.apply_lines(warehouse=place,
                              movement_type="purchase_in", lines=goods,
                posting_date=day, ref_type="purchase", ref_id=doc.name, doc_no=doc.system_no,
                client_uuid="purchase-in:" + doc.name, internal=True, company=company)
            doc.stock_posted_at = now()
    files.bind(doc, payload.get("attachments"))
    if original:
        files.copy_evidence(original, doc)
    digest = files.evidence_hash(doc)
    if digest:
        duplicates = _not_split(frappe.get_all("Purchase Document", filters={"image_sha256": digest,
            "status": ["!=", "void"]}, pluck="name"))
        if not allow_duplicate and any(key not in (doc.name, amended_from) for key in duplicates):
            frappe.throw(_("Document already exists"))
        doc.image_sha256 = digest
    doc.flags.purchase_action = True
    doc.save()
    return {"name": doc.name, "status": doc.status, "system_no": doc.system_no}


def _reverse_payments(doc):
    amount = amounts.money(doc.paid_amount)
    if amount <= 0:
        return
    posted = sum((amounts.money(row.amount) for row in doc.payments), amounts.money(0))
    if posted != amount:
        doc.append("payments", {"payment_date": str(doc.doc_date), "amount": amount - posted,
                   "method": doc.payment_method or "other", "reference": _("Opening Balance")})
    doc.append("payments", {"payment_date": nowdate(), "amount": -amount,
               "method": doc.payment_method or "other", "is_reversal": 1,
               "reference": doc.system_no or doc.name})
    doc.paid_amount = 0
    doc.is_paid = 0


def _cancel(doc, reason=None):
    if doc.status == "void":
        return
    _reverse_payments(doc)
    if doc.stock_posted_at:
        stock.reverse_movements(ref_type="purchase", ref_id=doc.name,
                                client_uuid="purchase-void:" + doc.name, reason=reason,
                                company=doc.get("company"))
    doc.status, doc.void_reason, doc.voided_at = "void", reason, now()
    doc.flags.purchase_action = True
    doc.save()
    # 放行排队还没写进 Express 的写账件一并撤掉（「修改」作废原单也走这里，免得原单和新单两张都写进去，11-13）
    express_push.void("Purchase Document", doc.name)


def cancel(name, reason=None, ledger_voided=None):
    doc = access.get_document(name, write=True, lock=True)
    if doc.status != "void":
        written.require(doc, ledger_voided)
    _cancel(doc, reason)
    return {"name": doc.name, "status": doc.status}


def payment(name, *, amount=None, method="cash", date=None, note=None, paid=None, request_id=None):
    doc = access.get_document(name, write=True, lock=True)
    if doc.status != "submitted":
        frappe.throw(_("Document must be submitted"))
    fingerprint = hashlib.sha256(json.dumps([amount, method, date, note, paid], default=str).encode()).hexdigest()
    if request_id:
        previous = next((row for row in doc.payments if row.request_id == request_id), None)
        if previous:
            if previous.request_hash != fingerprint:
                frappe.throw(_("Request ID already exists"))
            return {"name": doc.name, "payment_status": doc.payment_status, "duplicate": True}
    if paid is not None and flag(paid) and amounts.money(doc.paid_amount) == amounts.money(doc.net_payable):
        return {"name": doc.name, "payment_status": doc.payment_status, "duplicate": True}
    previous_count = len(doc.payments)
    if paid is not None and not flag(paid):
        _reverse_payments(doc)
    else:
        remaining = amounts.money(doc.net_payable) - amounts.money(doc.paid_amount)
        value = remaining if paid is not None else amounts.money(amounts.decimal(amount))
        if value <= 0 or value > remaining or method not in METHODS:
            frappe.throw(_("Invalid payment amount"))
        doc.append("payments", {"payment_date": str(getdate(date or nowdate())), "amount": value,
                                "method": method, "note": note})
        doc.paid_amount = amounts.money(doc.paid_amount) + value
        doc.is_paid = int(doc.paid_amount == amounts.money(doc.net_payable))
    if request_id and len(doc.payments) > previous_count:
        doc.payments[-1].request_id, doc.payments[-1].request_hash = request_id, fingerprint
    doc.flags.purchase_action = True
    doc.save()
    express_push.payment_changed("Purchase Document", doc.name)  # 已排的写账件跟着现 / 赊走（12-23）
    return {"name": doc.name, "payment_status": doc.payment_status}


def delete_drafts(names):
    """只删草稿（没入库、没付钱）。同销售 `sales.entry.delete_drafts`：共享口径不给功能角色框架的 delete 位
    （业务单据只能作废），删自己范围里的草稿是产品自己的动作——write 岗位 + 本人范围（`access.get_document`）、
    整批行锁、全部是草稿，三道都过了才绕过框架那一位。原先没绕，采购岗点列表「删除」一律 PermissionError（11-07 流程用例发现）。"""
    docs = [access.get_document(name, write=True, lock=True) for name in sorted(set(names))]
    if any(doc.status != "draft" for doc in docs):
        frappe.throw(_("Only Draft documents can be deleted"))
    for doc in docs:
        frappe.delete_doc("Purchase Document", doc.name, ignore_permissions=True)
    return {"deleted": len(docs)}
