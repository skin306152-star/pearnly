"""库存单明细行的「库存卡」（岳父 12-27 提，01-01 定去向）：每行最多一张图，可不填；提交后更新这一行物料的库存卡（`products.stock_card`）。

行上只记 File 名（``ERP Stock Entry Line.stock_card``）；接口收发的键仍是 ``photo``（页面、CC 两边）。同表的 ``photo`` 列是 12-27 的物料图片，
已停用、留着不读写：旧版代码提交单据时拿它换物料图片，库存卡放进去的话，退回旧版会盖掉物料图片（01-01 实测）。文件挂在单据名下，
``attached_to_field`` 标成行图，与整单附件分开：不占附件的名额、
不进附件列表。看的权限、「已提交的删不掉」都跟着单据（`attachments.guard_file`）。
"""
import frappe
from frappe import _

DOCTYPE = "ERP Stock Entry"
FIELD = "stock_card"
KEY = "photo"


def name_of(line) -> str:
    """接口交来的一行上的图。"""
    return str(line.get(KEY) or "").strip()


def saved(row) -> str:
    """单据里存着的一行上的图。"""
    return str(row.get(FIELD) or "").strip()


def check(lines, entry=None) -> None:
    """建单、改草稿之前先核：本人刚上传、私有、没挂过别处的图片，或已经是这张单的行图；一张图只能在一行上。浏览器显示不了的
    （TIFF）换成转好的那条，行上跟着改。"""
    names = [name_of(line) for line in lines if name_of(line)]
    if not names:
        return
    from pearnly_core.desk import heic

    if len(set(names)) != len(names):
        frappe.throw(_("Invalid value"))
    for name in names:
        file = frappe.db.get_value("File", name, ["name", "owner", "is_private", "attached_to_doctype", "attached_to_name",  # loop-query: 一张单带图的几行
                                                  "attached_to_field"], as_dict=True)
        if not file:
            frappe.throw(_("File not found"))
        same = bool(entry) and (file.attached_to_doctype, file.attached_to_name, file.attached_to_field) == (DOCTYPE, entry, FIELD)
        if not file.is_private or not (same or (file.owner == frappe.session.user and not file.attached_to_name)):
            frappe.throw(_("Not permitted"), frappe.PermissionError)
        shown = heic.as_photo(name)  # loop-query: 同上
        if not shown:
            heic.unreadable()
        if shown != name:
            next(line for line in lines if name_of(line) == name)[KEY] = shown


def bind(doc) -> None:
    """单据存好、过账之前：行上的图挂到单据名下；草稿里换掉、删掉的行图删除。"""
    names = {saved(row) for row in doc.lines if saved(row)}
    have = set(frappe.get_all("File", filters={"attached_to_doctype": DOCTYPE, "attached_to_name": doc.name,  # bounded: 一张单的行图
                                               "attached_to_field": FIELD}, pluck="name", limit_page_length=0))
    for name in names - have:
        frappe.db.set_value("File", name, {"attached_to_doctype": DOCTYPE, "attached_to_name": doc.name, "attached_to_field": FIELD},  # loop-query: 一张单带图的几行
                            update_modified=False)
    for name in have - names:
        frappe.delete_doc("File", name, ignore_permissions=True)  # loop-query: 草稿里换掉的几张


def urls(lines) -> dict:
    """行图的打开地址 ``{File 名: 地址}``。"""
    names = [saved(line) for line in lines if saved(line)]
    if not names:
        return {}
    return dict(frappe.get_all("File", filters={"name": ["in", names]}, fields=["name", "file_url"], as_list=True,  # bounded: 一张单的行图
                               limit_page_length=0))


def thumbs(names) -> dict:
    """行图的小图地址 ``{File 名: 地址}``（没有小图的不在里面）；调用方已按单据判过权限。"""
    from pearnly_core.originals import registered

    return registered.thumbs(frappe.get_all("File", filters={"name": ["in", list(names)]}, fields=["name", "file_name", "file_url"],  # bounded: 一张单的行图
                                            limit_page_length=0)) if names else {}


__all__ = ["DOCTYPE", "FIELD", "KEY", "bind", "check", "name_of", "saved", "thumbs", "urls"]
