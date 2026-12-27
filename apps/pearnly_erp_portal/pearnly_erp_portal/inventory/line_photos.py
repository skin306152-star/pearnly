"""库存单明细行的「物料图片」（岳父 12-27）：每行最多一张，可不填；提交后换到这一行的商品上（`products.photos`）。

行上只记 File 名（``ERP Stock Entry Line.photo``）；文件挂在单据名下，``attached_to_field`` 标成行图，与整单附件分开：不占附件的名额、
不进附件列表。看的权限、「已提交的删不掉」都跟着单据（`attachments.guard_file`）。
"""
import frappe
from frappe import _
from pearnly_core.originals.rules import file_extension

DOCTYPE = "ERP Stock Entry"
FIELD = "photo"
# 浏览器直接显示得了的图（TIFF 显示不了）
EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"})


def name_of(line) -> str:
    return str(line.get(FIELD) or "").strip()


def check(lines, entry=None) -> None:
    """建单、改草稿之前先核：本人刚上传、私有、没挂过别处的图片，或已经是这张单的行图；一张图只能在一行上。"""
    names = [name_of(line) for line in lines if name_of(line)]
    if not names:
        return
    from pearnly_core.desk import heic
    from pearnly_core.originals import registered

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
        if file_extension(registered.filename(name)) not in EXTENSIONS or not heic.viewable_file(name):  # loop-query: 同上
            frappe.throw(_("Invalid file"))


def bind(doc) -> None:
    """单据存好、过账之前：行上的图挂到单据名下；草稿里换掉、删掉的行图删除。"""
    names = {name_of(row) for row in doc.lines if name_of(row)}
    have = set(frappe.get_all("File", filters={"attached_to_doctype": DOCTYPE, "attached_to_name": doc.name,  # bounded: 一张单的行图
                                               "attached_to_field": FIELD}, pluck="name", limit_page_length=0))
    for name in names - have:
        frappe.db.set_value("File", name, {"attached_to_doctype": DOCTYPE, "attached_to_name": doc.name, "attached_to_field": FIELD},  # loop-query: 一张单带图的几行
                            update_modified=False)
    for name in have - names:
        frappe.delete_doc("File", name, ignore_permissions=True)  # loop-query: 草稿里换掉的几张


def urls(lines) -> dict:
    """行图的打开地址 ``{File 名: 地址}``。"""
    names = [name_of(line) for line in lines if name_of(line)]
    if not names:
        return {}
    return dict(frappe.get_all("File", filters={"name": ["in", names]}, fields=["name", "file_url"], as_list=True,  # bounded: 一张单的行图
                               limit_page_length=0))


__all__ = ["DOCTYPE", "FIELD", "bind", "check", "name_of", "urls"]
