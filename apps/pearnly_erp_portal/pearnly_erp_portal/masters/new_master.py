"""随单新建物料 / 供应商 / 客户之前：排队，并核有没有别人刚建出同一件（12-28 D-153：采购、销售同一瞬间各交一张同一个新品名，各建了一件）。

原来只有「同是采购」「同是销售」的提交互相排队（`entry.post` 的锁），一张采购和一张销售同时交时两边都看不到对方还没提交的那件；LINE、CC 的
提交在拿锁之前就读过库（读视图早于对方提交），同是采购也看不到。新建的那一刻本来就要锁全站编号计数器到提交（`format:XXX-{#####}`，
`docs/work/2026-12-02-series-lock-评估.md`），所以把这把锁提前到「核一遍」之前拿，不多加一把锁；核用独立短连接读，看得到此刻已提交的。
"""
import frappe

FIELDS = {"ERP Product": ("product_name", "barcode"), "ERP Supplier": ("supplier_name", "tax_id"), "ERP Customer": ("customer_name", "tax_id")}


def settle(doctype, *values) -> None:
    """``values`` 照 :data:`FIELDS` 的次序（名称、条码 / 税号）。别人刚建了同名（或同码、同税号）的、而这个事务的读视图里还没有：抛数据库冲突，
    各提交入口整笔重来（`transaction.conflicts`），重来时按原有判据认到它。看得到的不管：认不认它由调用方的判据定。"""
    given = [(field, str(value or "").strip()) for field, value in zip(FIELDS[doctype], values)]
    given = [(field, value) for field, value in given if value]
    if not given:
        return
    from pearnly_erp_portal.express import bulk

    frappe.db.sql("select `current` from `tabSeries` where `name` = %s for update", (bulk.SERIES_KEY,))
    query = f"select name from `tab{doctype}` where " + " or ".join(f"`{field}` = %s" for field, _value in given)
    asked = tuple(value for _field, value in given)
    if set(bulk.committed(query, asked)) - {row[0] for row in frappe.db.sql(query, asked)}:
        raise frappe.QueryDeadlockError(f"{doctype}: another transaction has just created the same record")


__all__ = ["FIELDS", "settle"]
