"""库存卡与物料图片只留最近几张，更早的真删（用户 2027-01-01：覆盖式，新的盖旧的）。

- 库存卡：每件物料留最近 :data:`CARDS` 张，单据行上附的（按提交时间、同一张单按行号）与物料页直接传的（按换上的时刻）合在一起从新到旧数；
  作废的单也算，草稿不算。给物料当前用的只有一条复制登记（与来源共用同一份原件），换下来的复制不另存。
- 物料图片：当前 1 张加换下来的 :data:`IMAGES` 张。
- 物料页上清掉的（那一格空着）：物料名下的一张不留，真删；单据行上的库存卡是单据自己的，照上面的张数留。
- 真删走 `registered.discard`：先删存放处的原图与小图、再删登记；别的登记还指着同一份时只删这条登记。
- 单据行上的编号留着：查不到文件就是清理过的，页面写「已清理」（`inventory.documents`）。

何时清：换上新的之后由后台任务清（`stock_card.update_from_entry`、`photos.attach`）；没清成的每天再找一遍（:func:`sweep`）。
线上点数、存量一次清完：`scripts/production/count-photo-over-limit.py`，走同一个 :func:`trim`。
"""
import frappe

from pearnly_core.transaction.queue import enqueue_latest

PRODUCT = "ERP Product"
IMAGE, CARD = "image_url", "stock_card"
DIRECT = "stock_card_item"  # 物料页直接传的库存卡（`stock_card.DIRECT`）
ENTRY, LINE = "ERP Stock Entry", "ERP Stock Entry Line"
CARDS = 3
IMAGES = 1  # 当前那张之外再留几张
RETIRED = "pearnly_photo_retired"  # 只有这里能给 File 带上：`attachments.guard_file` 凭它放行已提交单上清掉的行图


def queue(product) -> None:
    """换了物料图片之后：提交成功再清，不放在保存那个事务里。同一件连着换几次，排着的只留一趟；正在清的另排一趟，不漏刚换下来的。"""
    enqueue_latest("pearnly_erp_portal.products.photo_retention.trim", job_id=f"erp-photo-trim::{product}", queue="short",
                   enqueue_after_commit=True, product=product)


def trim(product) -> bool:
    """清一件物料超出的图，回有没有删。调用方负责提交；存放处连不上就抛出，这件整个回滚、下次再来。"""
    now = frappe.db.get_value(PRODUCT, product, ["name", IMAGE, CARD], as_dict=True, for_update=True)  # 与换图、更新库存卡同一把锁
    if not now:
        return False
    names = _own(product, CARD, now[CARD])
    names += _unused(_own(product, IMAGE, now[IMAGE])[IMAGES if now[IMAGE] else 0:])
    cleared = [] if now[CARD] else _own(product, DIRECT, "")
    names += cleared + [name for name in _cards(product) if name not in cleared][CARDS:]
    from pearnly_core.originals import registered

    for name in names:
        # overwrite-ok: 物料行在同一事务里已锁，同一件物料的清理、换图、更新库存卡排队做
        registered.discard(name, flags={RETIRED: True})  # loop-query: 超出上限的旧图，平时一两张
    return bool(names)


def _own(product, field, current) -> list:
    """物料名下这一格的登记里不是当前的，新的在前。"""
    return frappe.get_all("File", filters={"attached_to_doctype": PRODUCT, "attached_to_name": product, "attached_to_field": field,
                                           "file_url": ["!=", current or ""]},
                          pluck="name", order_by="modified desc, creation desc", limit_page_length=1000)


def _unused(names) -> list:
    """以前换图会把同一地址的 File 从一件物料挪到另一件：别件的当前图还是这个地址的不删。"""
    if not names:
        return []
    urls = dict(frappe.get_all("File", filters={"name": ["in", names]}, fields=["name", "file_url"], as_list=True,  # bounded: 换下来的几张
                               limit_page_length=0))
    used = set(frappe.get_all(PRODUCT, filters={IMAGE: ["in", list(urls.values())]}, pluck=IMAGE, limit_page_length=0))  # bounded: 同上
    return [name for name in names if urls[name] not in used]


def _cards(product) -> list:
    """这件物料的库存卡来源（已提交过的单据行上附的、物料页直接传的；还有文件的），新的在前。"""
    lines = frappe.db.sql(f"""SELECT f.name, e.submitted_at FROM `tab{LINE}` l JOIN `tab{ENTRY}` e ON e.name = l.parent
        JOIN `tabFile` f ON f.name = l.{CARD} AND f.attached_to_doctype = %s AND f.attached_to_name = e.name
        WHERE l.product = %s AND l.parenttype = %s AND e.submitted_at IS NOT NULL
        ORDER BY e.submitted_at DESC, e.creation DESC, l.idx DESC""", (ENTRY, product, ENTRY))
    direct = frappe.get_all("File", filters={"attached_to_doctype": PRODUCT, "attached_to_name": product, "attached_to_field": DIRECT},
                            fields=["name", "modified"], order_by="modified desc, creation desc", limit_page_length=1000, as_list=True)
    return [name for name, _at in sorted([*direct, *lines], key=lambda row: row[1], reverse=True)]  # 稳定排序：同一时刻照各自的先后


def over_limit() -> dict:
    """超出张数的物料 ``{物料: {"cards": 多几张, "images": 多几张}}``。从文件出发数（留下的有上限），不扫全部单据行。"""
    found = {}
    for product, count in frappe.db.sql(f"""SELECT product, COUNT(*) FROM (SELECT l.product FROM `tabFile` f
            JOIN `tab{ENTRY}` e ON e.name = f.attached_to_name AND e.submitted_at IS NOT NULL
            JOIN `tab{LINE}` l ON l.parent = e.name AND l.parenttype = %s AND l.{CARD} = f.name
            WHERE f.attached_to_doctype = %s AND f.attached_to_field = %s
            UNION ALL SELECT p.name FROM `tabFile` d JOIN `tab{PRODUCT}` p ON p.name = d.attached_to_name
            WHERE d.attached_to_doctype = %s AND d.attached_to_field = %s) cards
            GROUP BY product HAVING COUNT(*) > {CARDS}""", (ENTRY, ENTRY, CARD, PRODUCT, DIRECT)):
        found.setdefault(product, {"cards": 0, "images": 0})["cards"] = count - CARDS
    # 那一格空着（在物料页清掉了）：物料名下的一张不留，物料页传过的库存卡也是
    for field, attached, key, keep, only in ((CARD, CARD, "cards", 0, ""), (CARD, DIRECT, "cards", 0, f" AND IFNULL(p.{CARD}, '') = ''"),
                                             (IMAGE, IMAGE, "images", f"IF(IFNULL(p.{IMAGE}, '') = '', 0, {IMAGES})", "")):
        statement = f"""SELECT p.name, COUNT(*) - {keep} extra FROM `tabFile` f JOIN `tab{PRODUCT}` p ON p.name = f.attached_to_name
            WHERE f.attached_to_doctype = %s AND f.attached_to_field = %s AND f.file_url != IFNULL(p.{field}, ''){only}
            GROUP BY p.name HAVING extra > 0"""
        for product, extra in frappe.db.sql(statement, (PRODUCT, attached)):  # loop-query: 三样各一条
            found.setdefault(product, {"cards": 0, "images": 0})[key] += int(extra)
    return found


def sweep() -> int:
    """每天：后台任务没清成的接着清。"""
    from pearnly_core.originals import retention

    return retention.run(sorted(over_limit()), trim, "ERP item picture over the limit not deleted")


__all__ = ["CARDS", "IMAGES", "RETIRED", "over_limit", "queue", "sweep", "trim"]
