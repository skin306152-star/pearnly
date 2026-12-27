"""删主记录时，挂在它明细行上的 File 一起删（D-130，2026-12-27）。

明细行用 ``frappe.db.delete`` 整批删（几百上千行，逐行 ``delete_doc`` 太慢），绕过了框架「删记录连附件一起删」：照片的 File 与字节
留了下来，再没有人清得到（ERP、Cowork 删盘点任务）。做法分两步：

1. 删明细**之前**取出名单（:func:`of`），删完把它们改挂到已经删掉的主记录名下（:func:`hand_over`），和删除在同一笔事务里——
   删除回滚，照片照旧挂在原来那行；
2. 提交之后由后台逐份删（:func:`clear`）。没排上、没删完的，每天按「主记录已经不在」再找一遍（:func:`sweep`）。
"""
import frappe

JOB = "pearnly_core.originals.attached.clear"
JOB_TIMEOUT = 900
CHUNK = 500
# 一趟最多删这么多份；多出来的留给每天那趟
LIMIT = 2000


def of(row_doctype: str, field: str, value: str) -> list:
    """``row_doctype`` 里 ``field`` = ``value`` 的那些行上挂着的 File 名。"""
    return frappe.db.sql(f"""SELECT f.name FROM `tab{row_doctype}` r JOIN `tabFile` f
        ON f.attached_to_doctype = %s AND f.attached_to_name = r.name WHERE r.`{field}` = %s""", (row_doctype, value), pluck=True)


def hand_over(files: list, doctype: str, name: str) -> None:
    """明细已经删了：把这些 File 改挂到主记录名下，提交之后排后台删。"""
    if not files:
        return
    for start in range(0, len(files), CHUNK):
        frappe.db.set_value("File", {"name": ["in", files[start:start + CHUNK]]},  # loop-query: 每 CHUNK 份一条
                            {"attached_to_doctype": doctype, "attached_to_name": name}, update_modified=False)
    frappe.db.after_commit.add(lambda: _queue(doctype, name))


def _queue(doctype: str, name: str) -> None:
    try:
        frappe.enqueue(JOB, queue="long", timeout=JOB_TIMEOUT, doctype=doctype, name=name)
    except Exception:  # noqa: BLE001 — 主记录已经删了；没排上的由每天那趟收
        frappe.log_error(title="Files of a deleted record not queued", message=f"{doctype} {name}", defer_insert=True)


def clear(doctype: str, name: str) -> int:
    """后台：主记录已经不在，删掉挂在它名下的 File。主记录还在就不动。"""
    if frappe.db.exists(doctype, name):
        return 0
    return _delete(frappe.get_all("File", filters={"attached_to_doctype": doctype, "attached_to_name": name}, pluck="name",
                                  limit_page_length=LIMIT))


def sweep(doctype: str) -> int:
    """每天：这一类主记录已经不在、File 还没删成的接着删。"""
    return _delete(frappe.db.sql(f"""SELECT f.name FROM `tabFile` f LEFT JOIN `tab{doctype}` d ON d.name = f.attached_to_name
        WHERE f.attached_to_doctype = %s AND COALESCE(f.attached_to_name, '') <> '' AND d.name IS NULL
        LIMIT {LIMIT}""", (doctype,), pluck=True))


def _delete(files) -> int:
    """逐份删、逐份提交；一份删不掉只记日志，接着删下一份。原件层那份由 `registered.RegisteredFile` 随后真删。"""
    done = 0
    for name in files:
        try:
            frappe.delete_doc("File", name, ignore_permissions=True, force=True, delete_permanently=True)
            frappe.db.commit()
            done += 1
        except Exception:  # noqa: BLE001
            frappe.db.rollback()
            frappe.log_error(title="File of a deleted record not deleted", message=f"{name}\n{frappe.get_traceback()[-1500:]}")
            frappe.db.commit()
    return done


__all__ = ["clear", "hand_over", "of", "sweep"]
