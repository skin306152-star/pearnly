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


def many(doctype, field, values, filters=None, fields=("name",), *, limit=LIMIT) -> dict:
    """``{值: 与它同一个字的行}``：一张单几百行一次取回，每个值的结果同 :func:`rows`（最近改过的在前、至多 ``limit`` 行）。
    先后在这里排，不交给库：带上「按修改时间取前几条」，库会顺着全站的修改时间找，别的公司的数据越多越慢（12-31 实测）。"""
    texts = list(dict.fromkeys(str(value) for value in values if str(value or "").strip()))
    if not texts:
        return {}
    alike = {}
    found = frappe.get_all(doctype, filters={**(filters or {}), field: ["in", texts]},  # bounded: 只有与这张单上的名称相同的那几行；库里先截断会漏掉最近改的
                           fields=list(dict.fromkeys([*fields, field, "modified"])), order_by=None, limit_page_length=0)
    for row in sorted(found, key=lambda one: str(one.get("modified") or ""), reverse=True):
        alike.setdefault(_face(row.get(field)), []).append(row)
    return {text: alike.get(_face(text), [])[:limit] for text in texts}


def _face(value) -> tuple:
    """按这个分到各个值名下。空格个数不同的，库里不算「等于」：一起取回来也不能因为同一张单上有另一种写法就算上。"""
    text = str(value or "").rstrip()
    return text_search.spelled(text), sum(one.isspace() and bool(text_search.spelled(f"a{one}b") != "ab") for one in text)   # 读码器的分隔符不算空格


def first(doctype, field, value, filters=None, *, order_by=None):
    """第一行的档名；没有回 None。"""
    found = rows(doctype, field, value, filters, order_by=order_by)
    return found[0]["name"] if found else None


def sql(column) -> str:
    """SQL 条件：``column`` 与参数同一个字（占两个 ``%s``，给同一个值）。"""
    return f"({column} = %s AND {column} COLLATE {STRICT} = %s)"


__all__ = ["LIMIT", "STRICT", "first", "many", "rows", "sql"]
