"""盘点页的接口（Cowork）：**与 ERP 盘点页同名、同形**，让页面照搬 ERP 的前端文件。

用户 2026-09-26：“只去掉盘点在库就好了，其它照搬，不要自己画。” 所以页面文件
（`public/desk/stocktake.js`、`stocktake-entry.js`）是 ERP 那两份的原样副本，只改接口前缀与词条前缀；
这里把 ERP 页面要的接口名与返回形状，接到 Cowork 自己的盘点服务上（`service`、`upload`、`counting`）。

对应关系（ERP 的“商品”在 Cowork 就是任务里的那一行，一个商品只有一行）：
  任务 name = 任务 id；状态 active → "Active"、closed → "Closed"；
  行 name = product = 行 id；仓库没有主档，warehouse_name 就是填写的仓库名；
  没有成本 → can_view_costs = False；没有库存账 → 不会有“库存已变动”的冲突。
  时间：Cowork 库里的 *_at 是 UTC（`service.now`），ERP 页面按站点时区的裸时间直接显示
  （`p.datetime_text` 不换算）→ 这里给页面的每个时间都经 `service.site_time` 换成站点时区。
"""
import hashlib
import json
from decimal import Decimal
from uuid import uuid4

import frappe
from frappe.core.doctype.access_log.access_log import make_access_log

from pearnly_core.desk import sheet_import
from pearnly_core.transaction import conflicts
from pearnly_cowork.access import scope
from pearnly_cowork.stocktake import access, counting, service, upload

TASK, ITEM, ENTRY, OPERATION = access.TYPES
SORTS = {"title": "title", "status": "status", "item_total": "total", "counted_total": "counted",
         "difference_total": "differences", "creation": "created_at"}


def _float(value):
    return None if value in (None, "") else float(Decimal(str(value)))


def _status(value):
    return "Active" if value == "active" else "Closed"


def _transaction(function, *args, **kwargs):
    return conflicts.attempt(function, *args, **kwargs)  # 两种冲突都整笔重来，用尽回「请稍后重试」（B ①）


# ── 列表 / 新建 / 删除 ────────────────────────────────────────────────────────


@frappe.whitelist()
def api_list_stock_counts(start=0, limit=20, sort_by=None, sort_order=None, status=None):
    result = upload.records(start, limit, SORTS.get(sort_by or "", "created_at"), sort_order or "desc")
    return [{"name": row["id"], "title": row["name"], "status": _status(row["status"]),
             "item_total": row["total"], "counted_total": row["counted"],
             "difference_total": row["differences"], "creation": service.site_time(row["created_at"])}
            for row in result["tasks"]]


@frappe.whitelist()
def api_stock_count_total(status=None):
    workspace = scope.existing_workspace()  # 读接口不建归属（GET 不提交）
    access.require(workspace or None)
    if not workspace:
        return 0
    return frappe.db.count(TASK, {"workspace": workspace})


@frappe.whitelist(methods=["POST"])
def api_stock_count_delete(name):
    return _transaction(upload.delete, [name])


def _uploaded(file_url):
    """新建弹窗用官方上传器传的表：只认本人刚传的私有文件。读完即删（表的内容已进任务）。"""
    row = frappe.db.get_value("File", {"file_url": file_url, "owner": frappe.session.user, "is_private": 1,
                                       "attached_to_doctype": ("is", "not set")}, "name", order_by="creation desc")
    if not row:
        service.fail("stocktake.file_invalid")
    doc = frappe.get_doc("File", row)
    return doc, doc.get_content(encodings=())


@frappe.whitelist(methods=["POST"])
def api_create_stock_count(title, file_url=None, notes=None, warehouse=None):
    # 只有“上传导入”一种（Cowork 没有库存系统，去掉了“盘点在库”）。
    if not file_url:
        service.fail("stocktake.file_invalid")
    total = upload.lines(_uploaded(file_url)[1])
    if total > upload.INLINE_ROWS:
        # 大表后台进、页面显示真实进度（01-02）：上限一万行，线上一个网页请求里可能进不完
        return sheet_import.start("pearnly_cowork.stocktake.desk_api.run_create_stock_count", total=total, title=title, file_url=file_url,
                                  notes=notes)
    return _create(title, file_url, notes)


def _create(title, file_url, notes, progress=None):
    doc, content = _uploaded(file_url)
    created = _transaction(upload.create, title, str(uuid4()), content, progress)
    if notes:
        frappe.db.set_value(TASK, created["id"], "notes", str(notes)[:2000], update_modified=False)
    frappe.delete_doc("File", doc.name, ignore_permissions=True, force=True)
    return {"name": created["id"], "rows": created["imported"], "counted": created["counted"],
            "problems": created["problems"]}


def run_create_stock_count(job, title, file_url, notes=None, lang=None):
    """后台任务：上传盘点（进度与结果由 `pearnly_core.desk.sheet_import` 给页面）。"""
    sheet_import.work(job, lang, lambda progress: _create(title, file_url, notes, progress), title="Stock count import failed")


# ── 工作台：复核快照 ─────────────────────────────────────────────────────────


def _review(name):
    task = service._task(name)
    snapshot = service.report(name)
    live = {}
    for entry in snapshot["entries"]:
        if not entry["voided"]:
            live.setdefault(entry["item_id"], []).append(entry)
    items = []
    for row in snapshot["items"]:
        entries = live.get(row["id"], [])
        counted = row["actual_qty"] is not None
        items.append({
            "name": row["id"], "product": row["id"], "product_name": row["product_name"],
            "code": row["product_code"], "barcode": row["barcode"], "unit": row["unit"],
            "warehouse": row["warehouse"], "warehouse_name": row["warehouse"] or "", "location": row["location"],
            "category": row.get("category") or "",
            "book_qty": _float(row["book_qty"]), "counted": int(counted),
            "counted_qty": _float(row["actual_qty"]) if counted else None,
            "difference": _float(row["difference"]) if counted else None, "difference_value": None,
            "actual_positions": " / ".join(f"{e['warehouse']} · {e['location'] or '—'} ({_float(e['quantity']):g})"
                                           for e in entries),
            "location_difference": any((e["warehouse"], e["location"] or "") != (row["warehouse"] or "-", row["location"] or "")
                                       and (row["warehouse"] or row["location"]) for e in entries),
            "stock_changed": False,
        })
    items.sort(key=lambda r: (r["product_name"] or "", r["name"]))
    notes = frappe.db.get_value(TASK, task.name, "notes")
    head = {"name": task.name, "title": task.title, "status": _status(task.status), "warehouse": "",
            "warehouse_name": "", "notes": notes, "item_total": snapshot["total"],
            "counted_total": snapshot["counted"], "difference_total": snapshot["differences"],
            "closed_at": service.site_time(task.closed_at), "closed_by": task.closed_by}
    entries = [_entry(e) for e in snapshot["entries"]]
    token = hashlib.sha256(json.dumps([head, items, entries], sort_keys=True, default=str).encode()).hexdigest()
    return {"task": head, "items": items, "entries": entries, "review_token": token,
            "can_write": task.status == "active" and access.allowed(),
            "can_view_costs": False, "conflicts": [],
            "location_total": sum(bool(r["location_difference"]) for r in items)}


def _entry(entry):
    note = frappe.db.get_value(ENTRY, entry["id"], "note")
    return {"name": entry["id"], "item": entry["item_id"], "product": entry["item_id"],
            "warehouse": entry["warehouse"], "warehouse_name": entry["warehouse"], "location": entry["location"],
            "qty": _float(entry["quantity"]), "voided": int(bool(entry["voided"])), "version": entry["version"],
            "note": note or "", "counted_by": entry.get("counted_by_name") or entry.get("counted_by"),
            "counted_at": service.site_time(entry["counted_at"]),
            "photo_total": frappe.db.count("File", {"attached_to_doctype": ENTRY, "attached_to_name": entry["id"]})}


@frappe.whitelist()
def api_stock_count_review(name):
    return _transaction(_review, name)


@frappe.whitelist(methods=["POST"])
def api_stock_count_close(name, review_token=None):
    return _transaction(service.close, name)


@frappe.whitelist(methods=["POST"])
def api_stock_count_export(name, only=None, warehouse=None):
    """小的当场回文件，大的排后台、做完推送下载（``pearnly_core.exports``，权限在排任务时和下载时各查一次）。"""
    from pearnly_core.exports import choices, service as exports

    frappe.local.cowork_private_response = True
    chosen = choices.chosen({"only": only, "warehouse": warehouse}, {"only": service.EXPORT_ONLY, "warehouse": choices.TEXT})
    job = exports.deliver(refuse_empty=True, count="pearnly_cowork.stocktake.service.export_size",
        build="pearnly_cowork.stocktake.service.export", args={"task_id": name, **chosen},
        filename="cowork-stocktake.xlsx", content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    make_access_log(doctype=TASK, document=name, file_type="stocktake_workbook")
    return job


# ── 逐笔记录 ─────────────────────────────────────────────────────────────────


@frappe.whitelist()
def api_stock_count_lookup(count, code=None, product=None):
    looked = _transaction(counting.lookup, count, code, product)
    if looked.get("not_product_code"):
        return looked
    found = looked["item"]
    review = _review(count)
    row = next(r for r in review["items"] if r["name"] == found["id"])
    return {"product": {"name": found["id"], "product_name": found["product_name"], "code": found["product_code"],
                        "barcode": found["barcode"], "base_unit": found["unit"], "unit": found["unit"]},
            "rows": [row], "elsewhere": [], "recorded": _recorded(review["entries"], [row["name"]]),
            "stock_token": "", "warehouse_name": found["warehouse"] or ""}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def api_stock_count_item_search(doctype, txt, searchfield, start, page_len, filters):
    """盘点录入框的选择框查询（原生 Link 的 `get_query`，框架按页传 `start` / `page_len`）：本任务上传的行。"""
    filters = frappe.parse_json(filters) if isinstance(filters, str) else (filters or {})
    return counting.search(filters.get("count"), txt, start, page_len)


def _recorded(entries, items):
    """这件货在本次盘点里**已经记过**的（谁、在哪、多少）：多人分区盘点时扫到别人盘过的货，
    当场看得见，免得同一架货被两个人各数一遍（用户 2026-10-15 多人协作口径）。"""
    return [{"counted_by": e["counted_by"], "warehouse_name": e["warehouse_name"], "location": e["location"] or "",
             "qty": e["qty"]}
            for e in entries if e["item"] in items and not e["voided"]]


def _note(entry_id, note):
    if note is not None:
        frappe.db.set_value(ENTRY, entry_id, "note", str(note)[:2000], update_modified=False)


def _add(count, qty, item, product, warehouse, location, note, request_id, photos):
    item_id = item or product
    result = service.write(count, item_id, request_id or str(uuid4()), qty, warehouse or "", location or "")
    _note(result["entry_id"], note)
    counting.attach_photos(count, result["entry_id"], photos)
    return {"entry": result["entry_id"], "item": item_id, "qty": _float(qty), "deduped": False}


@frappe.whitelist(methods=["POST"])
def api_stock_count_add_entry(count, qty, item=None, product=None, warehouse=None, location=None, note=None,
                              request_id=None, photos=None, stock_token=None, code=None):
    return _transaction(_add, count, qty, item, product, warehouse, location, note, request_id, photos)


def _edit(entry, qty, voided, version, photos, location, warehouse, note):
    doc = frappe.get_doc(ENTRY, entry)
    voided = voided in (True, 1, "1", "true")
    result = service.write(doc.task, doc.name, str(uuid4()), qty if qty is not None else doc.quantity,
                           warehouse if warehouse is not None else doc.warehouse,
                           location if location is not None else (doc.location or ""),
                           version=int(version) if version is not None else int(doc.version), voided=voided)
    _note(doc.name, note)
    if photos:
        counting.attach_photos(doc.task, doc.name, photos)
    return {"entry": doc.name, "item": doc.item, "voided": voided, "version": result["version"]}


@frappe.whitelist(methods=["POST"])
def api_stock_count_edit_entry(entry, qty=None, voided=None, version=None, photos=None, location=None,
                               warehouse=None, note=None, stock_token=None):
    return _transaction(_edit, entry, qty, voided, version, photos, location, warehouse, note)


@frappe.whitelist(methods=["POST"])
def api_stock_count_recount(count, product):
    return _transaction(counting.recount, count, product)


@frappe.whitelist()
def api_stock_count_photos(entry):
    task = frappe.db.get_value(ENTRY, entry, "task")
    return [{"file_url": row["file_url"], "file_name": row["file_name"]}
            for row in _transaction(counting.entry_photos, task, entry)]


@frappe.whitelist()
def api_stock_count_item_photos(count, item):
    data = _transaction(counting.item_entries, count, item)
    return [{"file_url": row["file_url"], "file_name": row["file_name"], "entry": row["entry_id"],
             "qty": _float(row["quantity"]), "warehouse_name": row["warehouse"], "location": row["location"],
             "voided": row["voided"], "counted_at": service.site_time(row["counted_at"])}
            for row in data["photos"]]
