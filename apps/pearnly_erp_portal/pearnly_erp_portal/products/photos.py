"""物料图片：商品页（新建、编辑、导入、盘点里就地新建）手工换图，旧图留几张。

- 商品只有一张当前图（``ERP Product.image_url``）。换下来的图仍挂在商品名下，留几张、何时真删见 `photo_retention`；
  只清这里标过的（``attached_to_field = image_url``），以前没标的不动。
- 库存单明细行上附的是库存卡，不再换商品图（用户 2027-01-01 改），见 `stock_card`。
"""
import frappe

DOCTYPE = "ERP Product"
FIELD = "image_url"


def attach(product, url, previous=None):
    """``url`` 成为这件商品的当前图：挂到商品名下（读权限因此跟着商品走，不挂的话只有上传者本人看得到），更早的旧图排后台清。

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
        _retire(product, previous)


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


THUMBS = {"image_url": "image_thumb", "stock_card": "stock_card_thumb"}


def with_thumbs(rows, key="name"):
    """一页物料的行带上小图地址（``image_thumb``、``stock_card_thumb``；没有小图的不带，页面用大图）。行是已按权限取到的，``key`` 是物料号
    那一格。只认挂在**这件物料名下**的文件：那一格里可以填任何地址，填了别处的文件地址也拿不到它的小图。"""
    from pearnly_core.originals import registered

    wanted = {(row[key], row[field]) for row in rows for field in THUMBS if str(row.get(field) or "").startswith("/private/files/")}
    if not wanted:
        return rows
    products = list({product for product, _url in wanted})
    rows_of = frappe.get_all("File", filters={"attached_to_doctype": DOCTYPE, "attached_to_name": ["in", products]},  # bounded: 一页物料，每件几条
                             fields=["name", "file_name", "file_url", "attached_to_name"], limit_page_length=0)
    files = {(file.attached_to_name, file.file_url): file for file in rows_of}
    found = registered.thumbs([files[one] for one in wanted if one in files])
    for row in rows:
        for field, thumb in THUMBS.items():
            file = files.get((row[key], row.get(field)))
            if file and file.name in found:
                row[thumb] = found[file.name]
    return rows


def _retire(product, previous):
    if not previous.startswith("/"):
        return
    for name in frappe.get_all("File", filters={"attached_to_doctype": DOCTYPE, "attached_to_name": product, "file_url": previous,  # bounded: 换下来的那张
                                                "attached_to_field": ["is", "not set"]}, pluck="name", limit_page_length=0):
        frappe.db.set_value("File", name, "attached_to_field", FIELD, update_modified=False)  # loop-query: 换下来的那张，通常一条
    from pearnly_erp_portal.products import photo_retention

    photo_retention.queue(product)


def update_from_entry(name, by=None) -> None:
    """换版那一刻还排着的旧任务名：照现在的去向做（更新库存卡）。没有别的调用方。"""
    from pearnly_erp_portal.products import stock_card

    stock_card.update_from_entry(name, by)


__all__ = ["attach", "update_from_entry", "with_thumbs"]
