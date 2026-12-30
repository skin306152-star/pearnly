"""一张单写的是不是公司现用的这一本账套（用户 12-30：ERP 结存只反映现用账套，写进别的账套的单不算，D-277），与上次对齐结存时的几样事实。

对齐（`masters._pending`）与状态变了当场补（`stock_keep`）都问 :class:`OwnBook`。判法只看存下来的，任何时候再问都一样，不看此刻的账套名单：

- 单上记了写哪本的（``ledger_book``：对话里定的，或准备、排件时选定的）：和现用这本比账套键。账套换了电脑、编号变了的，落库时改记成新的（:func:`follow_moved`）；
- 还没记的（刚交、停在选账套以前）：日期早于现用这本的期初，就不会写进这本。晚于期末的算现用：更晚的那本一有，现用的就是它了。

当场补的要知道上次对齐是怎么算的，对齐时把那几样记下（:func:`note`）：哪种账本、哪一本、期初、从哪一刻起算的、账本自己对不上没动的编码、清成 0 的停用仓。
"""
from __future__ import annotations

import json

import frappe

SALE = "ERP Sale"
# 单据日期（写账前预检选账套也用它），另加收银小票
DATES = {"Purchase Document": "doc_date", "ERP Sales Document": "doc_date", "ERP Stock Entry": "posting_date", "ERP Stock Count": "posted_at",
         "ERP POS Day Summary": "day", SALE: "sold_at"}
EXPRESS, MRERP = "express", "mrerp"
NEVER = "2000-01-01 00:00:00"   # 从没对齐过：所有流水都还挂在结存里


class OwnBook:
    """``start``：期初（没报的空串）。"""

    def __init__(self, key, express=True, start=""):
        self.key, self.express, self.start = str(key or ""), express, str(start or "")[:10]

    def other(self, doctype, row) -> bool:
        """这张单写的是别的那本。``row``：``ledger_book`` 与单据日期（:data:`DATES`）。收银小票不写进 MR.ERP，不分哪本。"""
        if not self.key or doctype == SALE and not self.express:
            return False
        if row.get("ledger_book"):
            return row["ledger_book"] != self.key
        day = str(row.get(DATES[doctype]) or "")[:10]
        return bool(day and self.start and day < self.start)


def aligning(company, key, express) -> OwnBook:
    """落库对齐时用的：现用这本就是正在落的这本，期初现查。"""
    if not key:
        return OwnBook("", express)
    if express:
        from pearnly_core.cc_desktop import books

        book = books.find(key)
    else:
        from pearnly_erp_portal.mrerp import catalog

        book = next((item for item in catalog.books_of(company) if item["key"] == key), None)
    return OwnBook(key, express, (book or {}).get("period_start"))


def _row(company) -> dict:
    return {"parent": "__global", "defkey": f"erp_stock_aligned:{company}"}


def note(company, own, at, skipped=(), left=()) -> None:
    """记下这次对齐。不走 ``set_global``：它每次清掉整个站点的缓存。"""
    value = json.dumps({"ledger": EXPRESS if own.express else MRERP, "book": own.key, "start": own.start, "at": str(at), "skipped": sorted(skipped), "left": sorted(left)},
                       ensure_ascii=False)
    row = _row(company)
    if frappe.db.get_value("DefaultValue", row, "name"):
        frappe.db.set_value("DefaultValue", row, "defvalue", value, update_modified=False)
    else:
        frappe.get_doc({"doctype": "DefaultValue", "parenttype": "__global", "parentfield": "system_defaults", **row, "defvalue": value}).insert(ignore_permissions=True)


def noted(company) -> dict:
    """上次对齐记下的；没有回空字典。"""
    return json.loads(frappe.db.get_value("DefaultValue", _row(company), "defvalue") or "{}")


def follow_moved(company_row, key, tables) -> int:
    """账套搬到新电脑、新服务器后编号会变，旧的编号不再列出（`target.books_of`）。没写进去的单停在旧编号上，再写时会按日期重新挑：此刻挑到的就是正在落的这本
    （``key``）的，改记成它。对话里定的不会改写，已排了写账件的跟着那件，都不动。``tables``：``{单据: 这家公司怎么筛}``。回改了几张。"""
    from pearnly_erp_portal.express import contracts, target

    listed = {book["key"] for book in target.books_of(company_row)}
    changed = 0
    for doctype, where in tables.items() if key in listed else ():
        rows = frappe.get_all(doctype, filters={**where, "ledger_state": ["in", contracts.PENDING_STATES], "ledger_book": ["is", "set"]},  # bounded: 还没写成的单 # loop-query: 固定五种单
                              fields=["name", "ledger_book", "ledger_book_from", "ledger_job", DATES[doctype]], limit_page_length=0)
        for row in rows:
            if row.ledger_book in listed or row.ledger_book_from or row.ledger_job:
                continue
            picked = target.pick(company_row, str(row.get(DATES[doctype]) or "")[:10])["book"]  # loop-query: 只有停在已不列出的那本上的
            if picked and picked["key"] == key:
                # 条件写：这中间被别处改选了账套、排了写账件的不动
                frappe.db.set_value(doctype, {"name": row.name, "ledger_book": row.ledger_book, "ledger_job": ["is", "not set"]}, "ledger_book", key, update_modified=False)  # loop-query: 同上
                changed += 1
    return changed


__all__ = ["DATES", "NEVER", "OwnBook", "aligning", "follow_moved", "note", "noted"]
