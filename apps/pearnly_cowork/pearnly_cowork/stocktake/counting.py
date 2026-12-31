"""在线盘点：查商品、逐笔记录的照片、重盘（照 ERP `inventory/count.py` 的同名做法）。

用户 2026-09-26：Cowork 保留「开始盘点 / 逐笔记录 / 重盘 / 照片」，只去掉「盘点在库」
（Cowork 没有库存系统，任务只能从上传的表建）。逐笔记录本身仍走 `service.write`
（任务行锁、版本号、操作回执与重放），这里只补它周围的几件事。

照片：桌面端用官方上传器存成**私有** File，提交记录时把 file_url 挂到这条记录上
（一条最多 5 张）。只收本人刚上传、还没挂到任何单据上的文件——别人的文件、已挂在别处的文件
一律不收，防止借记录读走不属于自己的附件。
"""
from uuid import NAMESPACE_URL, uuid5

import frappe
from frappe import _

from pearnly_core.desk import scan_codes, text_search
from pearnly_cowork.access import search_rules
from pearnly_cowork.stocktake import access, service

TASK, ITEM, ENTRY, OPERATION = access.TYPES
PHOTO_LIMIT = 5


# 盘点录入框（打字找）与盘点明细搜索框（`public/desk/stocktake.js`）认的字段只在 `access.search_rules` 定义一次（12-12 搜索框字段统一 S1，
# Cowork 盘点行自己的字段：名称、编码、条码、分类、仓库、仓位；Cowork 没有内部编码、特性）。几个词都要有、顺序对的在前，% _ 当字面量。
SEARCH_FIELDS = search_rules.STOCKTAKE_ITEM


def search(task_id, txt="", start=0, page_len=20):
    """录入框里打字找物料（原生选择框的服务端查询，按页取；用户 11-02）：只列本任务上传的行（Cowork 没有库存），
    按 :data:`SEARCH_FIELDS` 模糊查。只读、不锁任务。回 `[行号, 名称, 编码 · 条码]`。"""
    access.require()
    task = frappe.db.get_value(TASK, service.contract(service.identifier, task_id), ["name", "workspace"], as_dict=True)
    if not task:
        service.fail("stocktake.not_found")
    access.require(task.workspace)
    start, page_len = max(0, int(start or 0)), min(max(1, int(page_len or 20)), 50)
    ordered, loose, values = search_rules.sql_conditions(SEARCH_FIELDS, txt)
    rows = frappe.db.sql(f"""select name, product_name, product_code, barcode from `tabCowork Stocktake Item`
        where task = %(task)s and workspace = %(workspace)s and ({ordered}{loose})
        order by ({ordered}) desc, product_name, name limit %(start)s, %(page_len)s""",
        {"task": task.name, "workspace": task.workspace, **values,
         "start": start, "page_len": page_len}, as_dict=True)
    if not rows and not start and str(txt or "").strip():
        # 照字面一条都没有：在这份任务的行里按全部搜索框同一套比法再找（标点、全半角、声调、错一两个字）
        rows = text_search.pick(frappe.get_all(ITEM, filters={"task": task.name, "workspace": task.workspace},  # bounded: 一份上传的行
                                               fields=["name", *SEARCH_FIELDS], order_by="product_name asc, name asc", limit_page_length=0),
                                txt, lambda row: [row.get(field) for field in SEARCH_FIELDS])[:page_len]
    return [[row.name, row.product_name, " · ".join(filter(None, (row.product_code, row.barcode)))] for row in rows]


def lookup(task_id, code=None, item_id=None):
    """编码或条码（精确）→ 本任务里的那一行；打开已有行时直接给 item_id。
    扫到 / 输入的是网址（TIS 认证码等）：不查，回 ``{"not_product_code": 译文}``，录入弹窗提示一句、扫码器接着开（同 ERP，判断在共用层）。"""
    task = service._task(task_id)
    code = str(code or "").strip()
    if code and not item_id and scan_codes.web_address(code):
        return {"not_product_code": _(scan_codes.NOT_PRODUCT_CODE)}
    if item_id:
        row = service._linked(ITEM, service.contract(service.identifier, item_id), task)
    elif code:
        names = frappe.db.sql("SELECT name FROM `tabCowork Stocktake Item` WHERE task=%s AND workspace=%s "
                              "AND (product_code=%s OR (barcode<>'' AND barcode=%s)) LIMIT 2",
                              (task.name, task.workspace, code, code), pluck=True)
        if len(names) != 1:
            service.fail("stocktake.not_found")
        row = frappe.get_doc(ITEM, names[0])
    else:
        service.fail("stocktake.request_invalid")
    return {"item": service._item_data(row), "active": task.status == "active"}


def attach_photos(task_id, entry_id, file_urls):
    from pearnly_core.desk import heic

    file_urls = [str(url).strip() for url in (service.parse(file_urls) or []) if str(url or "").strip()]
    if not file_urls:
        return 0
    task = service._task(task_id)
    entry = service._linked(ENTRY, service.contract(service.identifier, entry_id), task)
    existing = frappe.db.count("File", {"attached_to_doctype": ENTRY, "attached_to_name": entry.name})
    fresh = []
    for url in file_urls:
        row = frappe.db.get_value("File", {"file_url": url, "owner": frappe.session.user, "is_private": 1},
                                  ["name", "attached_to_doctype", "attached_to_name"], as_dict=True,
                                  order_by="creation desc")
        if not row:
            turned = heic.turned_into(url)  # loop-query: 同上，平时没有
            if turned and frappe.db.exists("File", {"name": turned, "attached_to_doctype": ENTRY, "attached_to_name": entry.name}):  # loop-query: 同上
                continue  # 同一请求重放：那张 TIFF 上次已经转好、挂上了
            service.fail("stocktake.photo_invalid")
        if row.attached_to_doctype == ENTRY and row.attached_to_name == entry.name:
            continue  # 同一请求重放：已经挂好了
        if row.attached_to_doctype or row.attached_to_name:
            service.fail("stocktake.photo_invalid")
        shown = heic.as_photo(row.name)  # loop-query: 一条记录最多 PHOTO_LIMIT 张
        if not shown:
            heic.unreadable()
        fresh.append(shown)
    if existing + len(fresh) > PHOTO_LIMIT:
        frappe.throw(_("stocktake.photo_limit").format(PHOTO_LIMIT))
    for name in fresh:
        frappe.db.set_value("File", name, {"attached_to_doctype": ENTRY, "attached_to_name": entry.name},
                            update_modified=False)
    return len(fresh)


def _photos(task, entries):
    if not entries:
        return []
    by_entry = {row["id"]: row for row in entries}
    files = frappe.get_all("File", filters={"attached_to_doctype": ENTRY, "attached_to_name": ["in", list(by_entry)]},
                           fields=["name", "file_url", "file_name", "attached_to_name"], order_by="creation asc")
    return [{"file_url": row.file_url, "file_name": row.file_name, "entry_id": row.attached_to_name,
             **{key: by_entry[row.attached_to_name].get(key) for key in ("warehouse", "location", "quantity",
                                                                           "voided", "counted_at")}}
            for row in files]


def item_entries(task_id, item_id):
    """记录弹窗：这一行的全部逐笔记录（含作废的，审计要看）+ 照片。"""
    task = service._task(task_id)
    item = service._linked(ITEM, service.contract(service.identifier, item_id), task)
    entries = [row for row in service._entries(task) if row["item_id"] == item.name]
    return {"item": service._item_data(item), "entries": entries, "photos": _photos(task, entries),
            "active": task.status == "active"}


def entry_photos(task_id, entry_id):
    task = service._task(task_id)
    entry = service._linked(ENTRY, service.contract(service.identifier, entry_id), task)
    return _photos(task, [{"id": entry.name, **service._entry_data(entry)}])


def recount(task_id, item_id):
    """重盘：这一行的有效记录全部作废（留作审计），实盘回到“未盘”。

    每一笔作废都是一次正常的改记录（版本号 + 操作回执）；请求号由记录与版本推出，
    所以重复点只会发现已经没有可作废的记录，不会重复写。
    """
    task = service._task(task_id)
    item = service._linked(ITEM, service.contract(service.identifier, item_id), task)
    live = frappe.db.sql("SELECT name, version, warehouse, location, quantity FROM `tabCowork Stocktake Entry` "
                         "WHERE task=%s AND workspace=%s AND item=%s AND voided=0 ORDER BY counted_at, name",
                         (task.name, task.workspace, item.name), as_dict=True)
    for row in live:
        request_id = str(uuid5(NAMESPACE_URL, f"cowork-stocktake-recount:{row.name}:{row.version}"))
        service.write(task.name, row.name, request_id, row.quantity, row.warehouse, row.location or "",
                      version=row.version, voided=True)
    return {"ok": True, "voided": len(live)}
