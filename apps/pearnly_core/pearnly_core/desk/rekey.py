"""记住的答案换键（主键是「公司 / 账套 × 归类键」的哈希，归类键的算法变了要跟着换）：两产品的升级补丁共用。

``plan(row)`` 回 ``None``（不动）、:data:`DROP`（看不出原来是哪一个，删掉重问）或新值 ``{"name": 新主键, …}``。先按主键翻完整张表再动手；
新主键上已经有答案的（重跑时、新代码已经记过），留 ``newer`` 列晚的那条。改名直接改主键：这几张表没有别的单据引用、没有子表。
可以重跑：换过的 ``plan`` 回 ``None``。不提交，交给迁移的事务。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

import frappe

DROP = "drop"
PAGE = 1000


def _planned(doctype: str, fields: List[str], plan: Callable) -> tuple:
    found, total, last = [], 0, ""
    while True:
        rows = frappe.get_all(doctype, filters={"name": [">", last]},  # loop-query: 按主键分页走完，每次 PAGE 行
                              fields=["name", *fields], order_by="name asc", limit_page_length=PAGE)
        total += len(rows)
        found += [(row, to) for row in rows for to in (plan(row),) if to is not None]
        if len(rows) < PAGE:
            return found, total
        last = rows[-1].name


def run(doctype: str, fields: List[str], plan: Callable, newer: str) -> Dict[str, Any]:
    """回 ``{before, moved, merged, dropped, after, left}``；``left`` 是换完再数一遍还要换的，应是 0。"""
    if not frappe.db.table_exists(doctype):
        return {}
    planned, before = _planned(doctype, [*fields, newer], plan)
    counts = {"before": before, "moved": 0, "merged": 0, "dropped": 0}
    for row, to in planned:
        if to == DROP:
            frappe.db.delete(doctype, {"name": row.name})  # loop-query: 只在迁移跑一次，换键的没几条（下同）  # overwrite-ok: 迁移时停着站，没有别的写者
            counts["dropped"] += 1
            continue
        there = frappe.db.get_value(doctype, to["name"], ["name", newer], as_dict=True, for_update=True)  # loop-query: 同上
        if there:
            counts["merged"] += 1
            older = row.name if str(there[newer] or "") >= str(row[newer] or "") else to["name"]
            frappe.db.delete(doctype, {"name": older})  # loop-query: 同上  # overwrite-ok: 同上
            if older == row.name:
                continue
        table = frappe.qb.DocType(doctype)
        query = frappe.qb.update(table).where(table.name == row.name)
        for field, value in to.items():
            query = query.set(table[field], value)
        query.run()  # loop-query: 同上
        counts["moved"] += 1
    left, counts["after"] = _planned(doctype, [*fields, newer], plan)
    counts["left"] = len(left)
    print(f"  {doctype}: {counts}")
    return counts


def first_run(patch: str) -> bool:
    """这个补丁在本站还没记过跑完（失败跳过的不算，Frappe 会重跑）：看不出原来是哪一个的，只在第一次删（那之后新记的都是新键，重跑不能再删）。"""
    return not frappe.db.exists("Patch Log", {"patch": patch, "skipped": 0})


__all__ = ["DROP", "first_run", "run"]
