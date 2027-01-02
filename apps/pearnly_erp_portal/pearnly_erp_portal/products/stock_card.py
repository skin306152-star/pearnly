"""物料的「库存卡」：货架上那张库存卡的照片。来源有五个（用户 2027-01-02）：四种库存单明细行上附的，和物料页上直接传的；最新的一张是当前。

- 每件物料一张（``ERP Product.stock_card``），物料弹窗能换、库存页只展示；与物料图片（``image_url``，`products.photos`）互不读写。
- 物料页传的那张留一条来源登记（:data:`DIRECT`，``modified`` = 成为当前的时刻），与单据行上的那张同一个地位：先后、留几张都合在一起算。
- 单据提交成功后由后台任务逐行更新（:func:`update_from_entry`）：哪一行附了就换哪一行的物料，没附的行不动。提交单据的人不用有商品资料权限，
  改动记录里写明是谁、哪张单。更新失败不影响单据，框架自动重试。
- 先后按单据**提交**时间：更晚提交的单给这件附过的不盖（作废的也算，作废不退回），所以重跑、旧任务晚到都不乱。
- 单据与物料共用同一份原件（登记文件的「复制登记」），各有各的 File：看物料的人不用有库存单权限。留几张、更早的何时真删见 `photo_retention`：
  每件更新完当场清一次，没有要更新的（重试、旧任务晚到）也清，否则上次没清成的永远清不到。
"""
import frappe

DOCTYPE = "ERP Product"
FIELD = "stock_card"
ENTRY = "ERP Stock Entry"
LINE = "ERP Stock Entry Line"
LINE_FIELD = "stock_card"
DIRECT = "stock_card_item"  # 物料页直接传的那张（来源登记）；``stock_card`` 那条是给物料当前用的复制登记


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
    from pearnly_erp_portal.products import photo_retention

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
            _update(product, chosen[product], entry)  # loop-query: 一张单附了库存卡的几件物料，每件两个事务
            frappe.db.commit()
            photo_retention.trim(product)  # loop-query: 同上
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
    url = _current(product, doc.stock_card, source)
    if not url:
        return
    doc.stock_card = url
    # 只改这一格：别的栏位的旧毛病（失效的链接、后来才必填的格）不该挡住
    doc.flags.ignore_links = doc.flags.ignore_mandatory = True
    doc.flags.updater_reference = {"doctype": ENTRY, "docname": entry.name, "label": entry.doc_no or entry.name}
    doc.save(ignore_permissions=True)


def _current(product, url, source):
    """``source`` 复制一条给物料当前用，回地址；与现在那张内容一样就不换，回 ``None``。"""
    mine = {"attached_to_doctype": DOCTYPE, "attached_to_name": product, "attached_to_field": FIELD}
    if url and frappe.db.get_value("File", {**mine, "file_url": url}, "content_hash") == source.content_hash:
        return None
    from pearnly_core.originals import registered

    return registered.copy(source.name, **mine).file_url


def replace(product, url, current=None):
    """物料页上传的一张成为当前库存卡，回新地址；不用换时回 ``None``。调用方已核过能改物料，并锁着这件物料。

    只收本人刚上传、还没挂到别处的图片。别的地址一律不算换：打开弹窗以后别人换过、页面把旧的那张原样带回来（拍照时页面被回收、
    填回草稿也会），不能因此存不了别的栏位；别人的文件也就拿不进来。"""
    url = str(url or "").strip()
    if not url or url == current:
        return None
    rows = frappe.get_all("File", filters={"file_url": url},  # bounded: 同一份图的几条登记
                          fields=["name", "owner", "is_private", "attached_to_name"], order_by="creation desc", limit_page_length=0)
    name = next((row.name for row in rows if row.is_private and not row.attached_to_name and row.owner == frappe.session.user), None)
    if not name:
        return None
    from pearnly_core.desk import heic

    shown = heic.as_photo(name)
    if not shown:
        heic.unreadable()
    # overwrite-ok: 本人刚传、没挂过的那条；物料行已锁
    frappe.db.set_value("File", shown, {"attached_to_doctype": DOCTYPE, "attached_to_name": product, "attached_to_field": DIRECT})
    from pearnly_erp_portal.products import photo_retention

    photo_retention.queue(product)
    return _current(product, current, frappe.db.get_value("File", shown, ["name", "content_hash"], as_dict=True))


def start(product, url) -> None:
    """新建物料时一起传的库存卡（同一个事务里刚建好的物料）。"""
    card = replace(product, url)
    if card:
        frappe.db.set_value(DOCTYPE, product, FIELD, card, update_modified=False)


def _newer_entry(product, entry) -> bool:
    """这件物料有更晚的库存卡：在更晚提交的库存单上附过（作废的也算：作废不退回），或那之后在物料页换过。"""
    if frappe.db.exists("File", {"attached_to_doctype": DOCTYPE, "attached_to_name": product, "attached_to_field": DIRECT,
                                 "modified": [">", entry.submitted_at]}):
        return True
    return bool(frappe.db.sql(
        f"""select 1 from `tab{ENTRY}` e join `tab{LINE}` l on l.parent = e.name and l.parenttype = %s
        where e.submitted_at > %s and l.product = %s and ifnull(l.{LINE_FIELD}, '') != '' limit 1""",
        (ENTRY, entry.submitted_at, product)))


def on_rows(rows) -> list:
    """库存页一页的行带上物料图片与库存卡（连小图地址），一次查全；行是已按权限取到的那一页。"""
    names = list({row["product"] for row in rows}) or [""]
    found = {row.name: row for row in frappe.get_all(DOCTYPE, filters={"name": ["in", names]},  # bounded: 一页的物料
                                                     fields=["name", "image_url", FIELD], limit_page_length=0)}
    for row in rows:
        product = found.get(row["product"]) or {}
        row["image_url"] = product.get("image_url") or ""
        row[FIELD] = product.get(FIELD) or ""
    from pearnly_erp_portal.products import photos

    return photos.with_thumbs(rows, key="product")


__all__ = ["DIRECT", "FIELD", "on_rows", "queue_entry", "replace", "start", "update_from_entry"]
