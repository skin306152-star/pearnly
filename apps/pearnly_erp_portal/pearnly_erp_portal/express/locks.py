"""由 Express 同步来的主档在 ERP 里不能改（ERP 当前台、Express 当账本，2026-10-22）。

用户 10-22：「只要是映射回来的都不应该可以改写主档信息，避免改后和 Express 那边不同步」。带 Express 编码的客户、供应商、商品、
仓库，凡是 Express 里有的字段（名称、税号、分店、地址、电话、编码、单位与换算、售价、条码、启用状态、归属）一律只认 Express：
要改在 Express 里改，下次同步带过来。Express 里没有的 ERP 自有字段（商品图片、分类、最低库存、备注之类）照常可改，不存在
两边不一致。主档同步自己写入时带 ``flags.express_sync`` 放行。各主档控制器在 ``validate`` 里调 :func:`guard`；
页面把同一批栏位设成只读（`public/desk` 四个主档页）。
"""
import frappe
from frappe import _

LOCKED = {
    "ERP Customer": ("customer_name", "party_type", "tax_id", "branch_type", "branch_no", "address", "contact_phone",
                     "is_active", "express_code", "express_company", "express_book", "express_claimed_from"),
    "ERP Supplier": ("supplier_name", "tax_id", "branch_type", "branch_no", "address", "phone", "is_active",
                     "express_code", "express_company", "express_book", "express_claimed_from"),
    "ERP Product": ("product_name", "code", "internal_code", "barcode", "base_unit", "unit", "unit_price", "price_set", "is_active",
                    "express_code", "express_stock", "express_company", "express_book", "express_claimed_from"),
    "ERP Warehouse": ("warehouse_name", "company", "is_active", "express_code", "express_book"),
    "ERP Department": ("department_code", "department_name", "name_alt", "short_name", "company", "is_active",
                       "express_code", "express_book", "ledger"),
}
# 接了 Express 的公司（有 express_book）：抬头的名称、地址、电话以 Express 账套为准，同步时覆盖（主会话 10-26，打印抬头取自这里）
COMPANY_LOCKED = ("company_name", "address", "phone")
# 账套按公司的税号 + 分店认（`express.target.books_of`）：从 Express 同步过主档的公司改这两格就认到另一家的账套，主档按编码被改写成
# 另一件、还没写的单写进别家的账（12-28 D-IDNO，同 D-143「接过的公司只能用它自己的账套」）
IDENTITY = ("tax_id", "branch")
MESSAGE, MRERP_MESSAGE = "Maintained in Express", "Maintained in MR.ERP"


def message(row) -> str:
    """这一行由哪个账本维护（档上的 ``ledger``）：从 MR.ERP 读回的说 MR.ERP（12-24 D-81）。"""
    return _(MRERP_MESSAGE if row.get("ledger") == "mrerp" else MESSAGE)


def ledger_of(company, doctype) -> str:
    """这家公司的部门 / 仓库（``doctype``）归哪种账本管：``"mrerp"`` / ``"express"``，都没接回空串（自己建）。
    MR.ERP 按公司上的开关判（第一次读回之前就算，不让人先建出账本里没有的档）；Express 此刻接着就算，电脑暂时离线、
    但公司仍勾着 Express 且已有读回的档也算。两种都关掉了的公司回到自己建。"""
    from pearnly_erp_portal.express import push as express_push

    row = frappe.db.get_value("ERP Company", company, ["express_enabled", "mrerp_enabled"], as_dict=True) if company else None
    if not row:
        return ""
    if row.mrerp_enabled:
        return "mrerp"
    if row.express_enabled and (express_push.linked(company)
                                or frappe.db.exists(doctype, {"company": company, "ledger": "express"})):
        return "express"
    return ""


def _identity(row) -> tuple:
    """公司认账套用的税号与分店（写法不同、指同一家的算一样；分店没填的认这个税号的全部账套，单算一种）。"""
    from pearnly_erp_portal.express import contracts

    return contracts.tax13(row.get("tax_id")), contracts.branch5(row.get("branch")) if str(row.get("branch") or "").strip() else ""


def _synced_books(row, every) -> set:
    """``every`` 里这家公司最近一次同步主档读的那本（公司上只记着账套名，另核账套里的公司名：公司名称以账套为准，`masters._profile`）。"""
    return {book["key"] for book in every if (book.get("label") or "")[:140] == row.get("express_book")
            and (not book.get("company") or str(book["company"]).strip()[:200] == str(row.get("company_name") or "").strip())}


def identity_locked(row) -> bool:
    """这家公司的税号、分店此刻不能改：从 Express 同步过主档（断开的也算，同名称、地址、电话），同步用的那本仍登记在这个税号与分店下。
    账本是 MR.ERP 的不看：它按公司标识认账套，不按这两格（`mrerp.catalog.identity`）。"""
    from pearnly_erp_portal.express import target

    return bool(_from_express(row)) and bool(_synced_books(row, target.books_of(row)))


def _from_express(row) -> bool:
    return bool(row.get("express_book") and (row.get("express_enabled") or not row.get("mrerp_connection")))


def _guard_identity(before, doc):
    """改税号 / 分店：改了以后认到的仍包含同步用的那本才放行（分店补上、Express 里更正了税号跟着改），其余拒绝——另一家从连接添加。
    分店清空也拒绝：清空后认到这个税号的全部分店，按日期选会落到别的分店。已断开 Express、那本也不再登记着的（电脑移走了）不拦。"""
    from pearnly_erp_portal.express import target

    if not _from_express(before) or _identity(before) == _identity(doc):
        return
    if not before.get("express_enabled") and not _synced_books(before, target.books_of(before)):
        return
    if not _synced_books(before, target.books_of(doc)) or (_identity(before)[1] and not _identity(doc)[1]):
        frappe.throw(_(MESSAGE))


def _same(left, right) -> bool:
    return (left or "") == (right or "") or (str(left or "") == str(right or ""))


def _units(doc):
    return [(row.unit_name, float(row.factor_to_base or 0)) for row in doc.get("units") or []]


def guard(doc):
    if doc.is_new() or doc.flags.express_sync:
        return
    before = doc.get_doc_before_save()
    if before is not None and doc.doctype == "ERP Company":
        if before.get("express_book") and any(not _same(before.get(f), doc.get(f)) for f in COMPANY_LOCKED):
            frappe.throw(_(MESSAGE))
        _guard_identity(before, doc)
        return
    if before is None or not before.get("express_code"):
        return
    changed = [field for field in LOCKED.get(doc.doctype, ()) if not _same(before.get(field), doc.get(field))]
    if doc.doctype == "ERP Product" and _units(before) != _units(doc):
        changed.append("units")
    if changed:
        frappe.throw(message(before))
