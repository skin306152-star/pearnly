"""物料图片：换图、旧图留几张、随库存单据更新（岳父 12-27，评估 ``docs/work/2026-12-27-item-photo-评估.md``）。

- 商品只有一张当前图（``ERP Product.image_url``）。换下来的图仍挂在商品名下，最近 :data:`KEEP` 张留着，更早的在这次换图时顺手删掉；
  商品页手工换图与单据换图走同一个 :func:`attach`。只清这里标过的（``attached_to_field = image_url``），以前没标的不动。
- 单据与商品共用同一份原件（登记文件的「复制登记」），各有各的 File：看商品图的人不用有库存单权限，单据的图也不会被挪走。
- 随单据更新（:func:`update_from_entry`）在单据提交成功后由后台任务做：只改图片这一格（提交单据的人不用有商品资料权限），
  改动记录里写明是谁、哪张单。更新失败不影响单据，框架自动重试；重跑、旧任务晚到都不会盖掉更新的图。
"""
import frappe

DOCTYPE = "ERP Product"
FIELD = "image_url"
KEEP = 5
ENTRY = "ERP Stock Entry"
LINE = "ERP Stock Entry Line"
LINE_FIELD = "photo"


def attach(product, url, previous=None, source=None):
    """``url`` 成为这件商品的当前图：挂到商品名下（读权限因此跟着商品走，不挂的话只有上传者本人看得到），清掉更早的旧图。

    ``previous``：换之前的地址；没换图（页面保存时原样带回来）就只补挂、不算一次换图。``source``：单据那一行的 File，商品另复制一条登记。
    同一地址可能有好几条 File（单据的、别件商品的）：只认本商品的或没挂过的，别处的不挪走，看得到的人才复制一条。外链不碰。"""
    url, previous = str(url or ""), str(previous or "")
    if url.startswith("/"):
        rows = frappe.get_all("File", filters={"file_url": url},  # bounded: 同一份图的几条登记
                              fields=["name", "attached_to_doctype", "attached_to_name"], order_by="creation desc",
                              limit_page_length=0)
        own = next((row.name for row in rows if (row.attached_to_doctype, row.attached_to_name) == (DOCTYPE, product)), None)
        if own and url == previous:
            return
        if rows and url != previous:
            asked = url
            url, rows = _shown(product, url, rows)
            own = own if url == asked else None
        name = own or next((row.name for row in rows if not row.attached_to_name and row.name != source), None)
        if name and not own and frappe.db.get_value("File", name, "attached_to_name", for_update=True):
            name = None  # 刚被别件商品认领走了：同别处的，复制一条
        if not name and rows:
            name = _copy(source or _readable(url), product)
        if name:
            # 不经 `file.save()`：它会走一遍文件命名，可能把盘上的文件改名、落库的地址对不上。``modified`` = 成为当前图的时刻，旧图按它排
            # overwrite-ok: 商品行在同一事务里已锁（保存 / `_update` 加锁读），没挂过的那条上面加锁复核过
            frappe.db.set_value("File", name, {"attached_to_doctype": DOCTYPE, "attached_to_name": product,
                                               "attached_to_field": FIELD})
    if url != previous:
        _retire(product, url, previous)


def _shown(product, url, rows):
    """新换上的图要显示得出来：浏览器显示不了的（TIFF）换成转好的那条、商品上的地址跟着改；真读不出的当场退回，不留一张破图。"""
    from pearnly_core.desk import heic

    if heic.viewable_file(rows[0].name):
        return url, rows
    readable = _readable(url)  # 转出来的是一份新的：本人看不到的不转（下面照旧挂不上）
    if not readable:
        return url, rows
    name = heic.as_photo(readable)
    if not name:
        heic.unreadable()
    file = frappe.db.get_value("File", name, ["name", "file_url", "attached_to_doctype", "attached_to_name"], as_dict=True)
    # overwrite-ok: 商品行在同一事务里刚存过（新建）或已锁（修改）
    frappe.db.set_value(DOCTYPE, product, FIELD, file.file_url, update_modified=False)
    return file.file_url, [file]


def _readable(url):
    from frappe.core.doctype.file.utils import find_file_by_url

    file = find_file_by_url(url)
    return file.name if file else None


def _copy(source, product):
    if not source:
        return None
    from pearnly_core.originals import registered

    return registered.copy(source, attached_to_doctype=DOCTYPE, attached_to_name=product, attached_to_field=FIELD).name


def _retire(product, url, previous):
    mine = {"attached_to_doctype": DOCTYPE, "attached_to_name": product}
    if previous.startswith("/"):
        for name in frappe.get_all("File", filters={**mine, "file_url": previous, "attached_to_field": ["is", "not set"]},  # bounded: 换下来的那张
                                   pluck="name", limit_page_length=0):
            frappe.db.set_value("File", name, "attached_to_field", FIELD, update_modified=False)  # loop-query: 换下来的那张，通常一条
    older = frappe.get_all("File", filters={**mine, "attached_to_field": FIELD, "file_url": ["!=", url]}, fields=["name", "file_url"],
                           order_by="modified desc, creation desc", limit_start=KEEP, limit_page_length=1000)
    # 以前换图会把同一地址的 File 从一件商品挪到另一件：别件的当前图还是这个地址的不删
    used = set(frappe.get_all(DOCTYPE, filters={"image_url": ["in", [row.file_url for row in older]]}, pluck="image_url",  # bounded: 超出上限的几张
                              limit_page_length=0)) if older else set()
    for row in older:
        if row.file_url not in used:
            # overwrite-ok: 删的是这件商品自己名下的旧图，商品行在同一事务里已锁，同一件商品的换图排队做
            frappe.delete_doc("File", row.name, ignore_permissions=True, delete_permanently=True)  # loop-query: 超出上限的旧图，平时一张


def queue_entry(doc) -> None:
    """库存单过账时调：有行图才排，事务提交成功后才真排上（单据没提交成功就没有这个任务）。"""
    if any(row.get(LINE_FIELD) for row in doc.lines):
        frappe.enqueue("pearnly_erp_portal.products.photos.update_from_entry", queue="short", enqueue_after_commit=True,
                       name=doc.name, by=frappe.session.user)


def update_from_entry(name, by=None) -> None:
    """把一张已提交的库存单上各行的图换到那一行的商品上。同一件商品有几行带图，取最后一行。一件失败不挡别的，最后整个任务重试
    （框架自带，最多 5 次；重试时框架不带原来的用户，所以自己带 ``by``，改动记录才写对是谁）。"""
    if by and by != frappe.session.user:
        frappe.set_user(by)
    from pearnly_erp_portal.inventory import serials, warehouses

    entry = frappe.db.get_value(ENTRY, name, ["name", "doc_no", "warehouse", "submitted_at"], as_dict=True)
    if not entry or not entry.submitted_at:
        return
    rows = frappe.get_all(LINE, filters={"parent": name, "parenttype": ENTRY, LINE_FIELD: ["is", "set"]},  # bounded: 一张单的行
                          fields=["product", LINE_FIELD], order_by="idx asc", limit_page_length=0)
    chosen = {row.product: row[LINE_FIELD] for row in rows}
    # 按台管理的商品是车型、机型，一台一个样：单据上的照片不当它的图
    for product in serials.tracked(chosen, warehouses.company_of(entry.warehouse)):
        chosen.pop(product)
    failed = []
    for product in sorted(chosen):
        try:
            _update(product, chosen[product], entry)  # loop-query: 一张单带图的几件商品，每件一个事务
            frappe.db.commit()
        except Exception:  # noqa: BLE001 — 记下，别的商品照常；最后整个任务重试
            frappe.db.rollback()
            failed.append(f"{product}\n{frappe.get_traceback()}")
    if failed:
        raise frappe.RetryBackgroundJobError("\n".join(failed))


def _update(product, photo, entry):
    # 同一件商品的几个任务排队做：后面的判断都以锁住之后读到的为准
    if not frappe.db.get_value(DOCTYPE, product, "name", for_update=True):
        return
    file = frappe.db.get_value("File", photo, ["name", "file_url", "content_hash"], as_dict=True)
    if not file or _newer_entry(product, entry):
        return
    doc = frappe.get_doc(DOCTYPE, product)
    previous = doc.image_url or ""
    if previous == file.file_url or _changed_by_hand(product, previous, entry):
        return
    attach(product, file.file_url, previous, source=file.name)
    doc.image_url = file.file_url
    # 只改这一格：别的栏位的旧毛病（失效的链接、后来才必填的格）不该挡住换图
    doc.flags.ignore_links = doc.flags.ignore_mandatory = True
    doc.flags.updater_reference = {"doctype": ENTRY, "docname": entry.name, "label": entry.doc_no or entry.name}
    doc.save(ignore_permissions=True)


def _newer_entry(product, entry) -> bool:
    """这件商品在更晚提交的库存单上又附过图（作废的也算：作废不退回商品图）。"""
    return bool(frappe.db.sql(
        f"""select 1 from `tab{ENTRY}` e join `tab{LINE}` l on l.parent = e.name and l.parenttype = %s
        where e.submitted_at > %s and l.product = %s and ifnull(l.{LINE_FIELD}, '') != '' limit 1""",
        (ENTRY, entry.submitted_at, product)))


def _changed_by_hand(product, url, entry) -> bool:
    """单据提交之后、这个任务做之前，有人在商品页换过图：当前图比单据新，又不是从库存单来的。"""
    if not url:
        return False
    current = frappe.db.get_value("File", {"attached_to_doctype": DOCTYPE, "attached_to_name": product, "file_url": url},
                                  ["modified", "content_hash"], as_dict=True)
    return bool(current and current.modified > entry.submitted_at and not frappe.db.exists(
        "File", {"attached_to_doctype": ENTRY, "attached_to_field": LINE_FIELD, "content_hash": current.content_hash}))


__all__ = ["KEEP", "attach", "queue_entry", "update_from_entry"]
