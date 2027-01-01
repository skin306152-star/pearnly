"""物料图片：商品页（新建、编辑、导入、盘点里就地新建）手工换图，旧图留几张。

- 商品只有一张当前图（``ERP Product.image_url``）。换下来的图仍挂在商品名下，最近 :data:`KEEP` 张留着，更早的在这次换图时顺手删掉。
  只清这里标过的（``attached_to_field = image_url``），以前没标的不动。
- 库存单明细行上附的是库存卡，不再换商品图（用户 2027-01-01 改），见 `stock_card`。
"""
import frappe

DOCTYPE = "ERP Product"
FIELD = "image_url"
KEEP = 5


def attach(product, url, previous=None):
    """``url`` 成为这件商品的当前图：挂到商品名下（读权限因此跟着商品走，不挂的话只有上传者本人看得到），清掉更早的旧图。

    ``previous``：换之前的地址；没换图（页面保存时原样带回来）就只补挂、不算一次换图。
    同一地址可能有好几条 File（单据的、别件商品的）：只认本商品的或没挂过的，别处的不挪走，看得到的人才复制一条。外链不碰。"""
    url, previous = str(url or ""), str(previous or "")
    if url.startswith("/"):
        rows = frappe.get_all("File", filters={"file_url": url},  # bounded: 同一份图的几条登记
                              fields=["name", "attached_to_doctype", "attached_to_name", "attached_to_field"], order_by="creation desc",
                              limit_page_length=0)
        own = next((row.name for row in rows if (row.attached_to_doctype, row.attached_to_name) == (DOCTYPE, product)
                    and row.attached_to_field in (None, "", FIELD)), None)  # 库存卡那条登记不算（`stock_card`）
        if own and url == previous:
            return
        if rows and url != previous:
            asked = url
            url, rows = _shown(product, url, rows)
            own = own if url == asked else None
        name = own or next((row.name for row in rows if not row.attached_to_name), None)
        if name and not own and frappe.db.get_value("File", name, "attached_to_name", for_update=True):
            name = None  # 刚被别件商品认领走了：同别处的，复制一条
        if not name and rows:
            name = _copy(_readable(url), product)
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


def update_from_entry(name, by=None) -> None:
    """换版那一刻还排着的旧任务名：照现在的去向做（更新库存卡）。没有别的调用方。"""
    from pearnly_erp_portal.products import stock_card

    stock_card.update_from_entry(name, by)


__all__ = ["KEEP", "attach", "update_from_entry"]
