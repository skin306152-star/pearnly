"""按名称 / 编码「完全相同」在库里取行，再按原字核一遍（`text_search.same`）。

库的排序规则（``utf8mb4_unicode_ci``）在「等于」时不论泰文声调：「ปูนตราเสือ」（虎）会取到「ปูนตราเสื้อ」（衣服），「包含」却论。
取到就自动用上的（认物料、客户、供应商、仓、记住的选择）都走这里，不直接 ``get_value``（12-26 D-118）。给人挑的搜索、
防撞名撞码的检查不用。
"""
import frappe

from pearnly_core.desk import text_search

# 直接写的 SQL 里同一个判法：先照原来的「等于」（走索引），再按这个排序规则核（论声调、不分大小写）
STRICT = "utf8mb4_uca1400_as_ci"
LIMIT = 50


def rows(doctype, field, value, filters=None, fields=("name",), *, order_by=None, limit=LIMIT) -> list:
    """``field`` 与 ``value`` 同一个字的行（带 ``field`` 本身）；空值回空表。``filters`` 是调用方原有的范围，``order_by`` 不给照框架默认。"""
    if not str(value or "").strip():
        return []
    found = frappe.get_all(doctype, filters={**(filters or {}), field: value}, fields=list(dict.fromkeys([*fields, field])),
                           limit_page_length=limit, **({"order_by": order_by} if order_by else {}))
    return [row for row in found if text_search.same(row.get(field), value)]


def first(doctype, field, value, filters=None, *, order_by=None):
    """第一行的档名；没有回 None。"""
    found = rows(doctype, field, value, filters, order_by=order_by)
    return found[0]["name"] if found else None


def sql(column) -> str:
    """SQL 条件：``column`` 与参数同一个字（占两个 ``%s``，给同一个值）。"""
    return f"({column} = %s AND {column} COLLATE {STRICT} = %s)"


__all__ = ["LIMIT", "STRICT", "first", "rows", "sql"]
