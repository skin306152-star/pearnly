"""物料的「库存卡」：货架上那张库存卡的照片，由库存单明细行上附的那一张同步来（岳父、用户 2027-01-01）。

- 每件物料一张（``ERP Product.stock_card``），物料弹窗与库存页只展示、不能在那里改；与物料图片（``image_url``，`products.photos`）互不读写。
- 单据提交成功后由后台任务逐行更新（:func:`update_from_entry`）：哪一行附了就换哪一行的物料，没附的行不动。提交单据的人不用有商品资料权限，
  改动记录里写明是谁、哪张单。更新失败不影响单据，框架自动重试。
- 先后按单据**提交**时间：更晚提交的单给这件附过的不盖（作废的也算，作废不退回），所以重跑、旧任务晚到都不乱。
- 单据与物料共用同一份原件（登记文件的「复制登记」），各有各的 File：看物料的人不用有库存单权限。换下来的留最近 :data:`KEEP` 张。
"""
import frappe

DOCTYPE = "ERP Product"
FIELD = "stock_card"
KEEP = 5
ENTRY = "ERP Stock Entry"
LINE = "ERP Stock Entry Line"
LINE_FIELD = "stock_card"


def queue_entry(doc) -> None:
    """库存单过账时调：有行附了库存卡才排，事务提交成功后才真排上（单据没提交成功就没有这个任务）。"""
    if any(row.get(LINE_FIELD) for row in doc.lines):
        frappe.enqueue("pearnly_erp_portal.products.stock_card.update_from_entry", queue="short", enqueue_after_commit=True,
                       name=doc.name, by=frappe.session.user)


def update_from_entry(name, by=None) -> None:
    """同一件物料有几行附了，取最后一行。一件失败不挡别的，最后整个任务重试（框架自带，最多 5 次；重试时框架不带原来的用户，
    所以自己带 ``by``，改动记录才写对是谁）。"""
    if by and by != frappe.session.user:
        frappe.set_user(by)
    from pearnly_erp_portal.inventory import serials, warehouses

    entry = frappe.db.get_value(ENTRY, name, ["name", "doc_no", "warehouse", "submitted_at"], as_dict=True)
    if not entry or not entry.submitted_at:
        return
    rows = frappe.get_all(LINE, filters={"parent": name, "parenttype": ENTRY, LINE_FIELD: ["is", "set"]},  # bounded: 一张单的行
                          fields=["product", LINE_FIELD], order_by="idx asc", limit_page_length=0)
    chosen = {row.product: row[LINE_FIELD] for row in rows}
    # 公司按仓库的归属取，不按当前账号核：回执里也会排到这里。按台管理的物料逐台登记，行上没有这一格；网页之外交来的也跳过
    for product in serials.tracked(chosen, warehouses.owner_of(entry.warehouse)):
        chosen.pop(product)
    failed = []
    for product in sorted(chosen):
        try:
            _update(product, chosen[product], entry)  # loop-query: 一张单附了库存卡的几件物料，每件一个事务
            frappe.db.commit()
        except Exception:  # noqa: BLE001 — 记下，别的物料照常；最后整个任务重试
            frappe.db.rollback()
            failed.append(f"{product}\n{frappe.get_traceback()}")
    if failed:
        raise frappe.RetryBackgroundJobError("\n".join(failed))


def _update(product, photo, entry):
    # 同一件物料的几个任务排队做：后面的判断都以锁住之后读到的为准
    if not frappe.db.get_value(DOCTYPE, product, "name", for_update=True):
        return
    source = frappe.db.get_value("File", photo, ["name", "content_hash"], as_dict=True)
    if not source or _newer_entry(product, entry):
        return
    doc = frappe.get_doc(DOCTYPE, product)
    mine = {"attached_to_doctype": DOCTYPE, "attached_to_name": product, "attached_to_field": FIELD}
    if doc.stock_card and frappe.db.get_value("File", {**mine, "file_url": doc.stock_card}, "content_hash") == source.content_hash:
        return
    from pearnly_core.originals import registered

    doc.stock_card = registered.copy(source.name, **mine).file_url
    # 只改这一格：别的栏位的旧毛病（失效的链接、后来才必填的格）不该挡住
    doc.flags.ignore_links = doc.flags.ignore_mandatory = True
    doc.flags.updater_reference = {"doctype": ENTRY, "docname": entry.name, "label": entry.doc_no or entry.name}
    doc.save(ignore_permissions=True)
    older = frappe.get_all("File", filters={**mine, "file_url": ["!=", doc.stock_card]}, pluck="name", order_by="creation desc",
                           limit_start=KEEP, limit_page_length=1000)
    for name in older:
        # overwrite-ok: 这件物料自己名下的旧库存卡，物料行在同一事务里已锁
        frappe.delete_doc("File", name, ignore_permissions=True, delete_permanently=True)  # loop-query: 超出上限的旧图，平时一张


def _newer_entry(product, entry) -> bool:
    """这件物料在更晚提交的库存单上又附过库存卡（作废的也算：作废不退回）。"""
    return bool(frappe.db.sql(
        f"""select 1 from `tab{ENTRY}` e join `tab{LINE}` l on l.parent = e.name and l.parenttype = %s
        where e.submitted_at > %s and l.product = %s and ifnull(l.{LINE_FIELD}, '') != '' limit 1""",
        (ENTRY, entry.submitted_at, product)))


def on_rows(rows) -> list:
    """库存页一页的行带上物料图片与库存卡，一次查全；行是已按权限取到的那一页。"""
    names = list({row["product"] for row in rows}) or [""]
    found = {row.name: row for row in frappe.get_all(DOCTYPE, filters={"name": ["in", names]},  # bounded: 一页的物料
                                                     fields=["name", "image_url", FIELD], limit_page_length=0)}
    for row in rows:
        product = found.get(row["product"]) or {}
        row["image_url"] = product.get("image_url") or ""
        row[FIELD] = product.get(FIELD) or ""
    return rows


__all__ = ["FIELD", "KEEP", "on_rows", "queue_entry", "update_from_entry"]
