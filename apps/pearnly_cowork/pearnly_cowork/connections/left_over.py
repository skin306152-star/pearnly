"""目录里哪几本是「剩下的那本」：公司用的是另一本、那本此刻用不了（判断在 `companies.left_over`，经钩子 ``cowork_left_over_books``）。

LINE 选账套、网页「新建录入」与录入规则、CC 网页的定时任务表单都从 `service.targets` 读到同一个标记（行与两级选项上的 ``left_over``）：
有标记的不自动选上、不预选，名字带位置；人自己点了照用。
"""
import frappe

from pearnly_core.express_rules.targets.identity import normalize_express_account_key

from . import pool

HOOK = "cowork_left_over_books"


def keys(connection, adapter, rows) -> set:
    """``rows``：整份目录（带会计期间、税号、分店）→ 账套键（目录里的写法）。判断出错时全部算上：多点一次，不替人选错。"""
    rows = [row for row in rows or () if isinstance(row, dict) and row.get("source_id")]
    if not rows:
        return set()
    try:
        registered = pool.registered_books(connection, [row["source_id"] for row in rows]) if adapter == "express" else []
        return {key for path in frappe.get_hooks(HOOK) or () for key in frappe.get_attr(path)(connection, adapter, rows, registered)}
    except Exception:  # noqa: BLE001 — 选账套照常能用
        frappe.log_error(title="Cowork left-over account sets failed", message=frappe.get_traceback()[-1500:])
        return {str(row["source_id"]) for row in rows}


def place(adapter, key) -> str:
    """名字后面带的位置（只有 Express 的账套键是位置）。"""
    return (normalize_express_account_key(key) or str(key or "")) if adapter == "express" else ""


__all__ = ["keys", "place"]
