"""一张单写的是不是公司现用的这一本账套（用户 12-30：ERP 结存只反映现用账套，写进别的账套的单不算，D-277），与上次对齐结存时的几样事实。

对齐（`masters._pending`）与状态变了当场补（`stock_keep`）都问 :class:`OwnBook`。判法只看存下来的，两边同一个数，不各自看此刻的账套名单：

- 单上记了写哪本的（``ledger_book``：对话里定的，或准备、排件时选定的）：和现用这本比账套键。那本已不在名单里（换了电脑、服务器，键变了；撤掉了）的，
  写不进那本了，当成还没记，看日期。哪些键不在名单里，对齐时查一次记下（``gone``），不猜哪个键是哪个键搬过来的；
- 还没记的（刚交、停在选账套以前）：日期早于现用这本的期初，就不会写进这本。晚于期末的算现用：更晚的那本一有，现用的就是它了。

当场补的要知道上次对齐是怎么算的，对齐时把那几样记下（:func:`note`）：哪种账本、哪一本、期初、``gone``、从哪一刻起算的、账本自己对不上没动的编码、清成 0 的停用仓。
"""
from __future__ import annotations

import json

import frappe

SALE = "ERP Sale"
# 单据日期（同 `precheck.DATES`），另加收银小票
DATES = {"Purchase Document": "doc_date", "ERP Sales Document": "doc_date", "ERP Stock Entry": "posting_date", "ERP Stock Count": "posted_at",
         "ERP POS Day Summary": "day", SALE: "sold_at"}
EXPRESS, MRERP = "express", "mrerp"
NEVER = "2000-01-01 00:00:00"   # 从没对齐过：所有流水都还挂在结存里
PIECE = 20000                   # 一行最多存这么多字（这一栏 64 KB，一个字最多 3 字节）；放不下的接着存下一行


class OwnBook:
    """``start``：期初（没报的空串）；``gone``：没写进去的单上记着、名单里已经没有的键。"""

    def __init__(self, key, express=True, start="", gone=()):
        self.key, self.express, self.start, self.gone = str(key or ""), express, str(start or "")[:10], set(gone or ())

    def other(self, doctype, row) -> bool:
        """这张单写的是别的那本。``row``：``ledger_book`` 与单据日期（:data:`DATES`）。收银小票不写进 MR.ERP，不分哪本。"""
        if not self.key or doctype == SALE and not self.express:
            return False
        noted = row.get("ledger_book")
        if noted and noted not in self.gone:
            return noted != self.key
        day = str(row.get(DATES[doctype]) or "")[:10]
        return bool(day and self.start and day < self.start)


def aligning(company, key, express, tables) -> OwnBook:
    """落库对齐时用的：现用这本就是正在落的这本，期初现查；一时查不到的沿用上次记下的，不当成没报期间。``tables``：``{单据: 这家公司怎么筛}``。"""
    if not key:
        return OwnBook("", express)
    listed, last = _listed(company, express), noted(company)
    start = (listed.get(key) or {}).get("period_start") or (last.get("start") if last.get("book") == key else "")
    return OwnBook(key, express, start, _gone(listed, key, tables) if listed else last.get("gone"))   # 名单整个是空的（电脑还没报上来）：分不出，沿用上次的


def _listed(company, express) -> dict:
    if express:
        from pearnly_erp_portal.express import target

        books = target.books_of(frappe.db.get_value("ERP Company", company, ["tax_id", "branch"], as_dict=True))
    else:
        from pearnly_erp_portal.mrerp import catalog

        books = catalog.books_of(company)
    return {book["key"]: book for book in books}


def _gone(listed, key, tables) -> set:
    from pearnly_erp_portal.express import contracts

    used = set()
    for doctype, where in tables.items():
        used.update(frappe.get_all(doctype, filters={**where, "ledger_state": ["in", contracts.PENDING_STATES], "ledger_book": ["is", "set"]}, pluck="ledger_book",  # bounded: 还没写成的单 # loop-query: 固定五种单
                                   limit_page_length=0))
    return used - set(listed) - {key}


def outdated(company, book, tables) -> bool:
    """上次对齐以后，现用的换了一本（含换了电脑、键变了）、期初变了，或没写进去的单上记着的键在不在名单里不同了：算不算进现用账套的结存跟着变，要重新对齐。
    ``book``：此刻现用的那本。没有记录的（旧版对齐的、从没对齐过的）不算，等平常那几种触发。"""
    last = noted(company)
    if last.get("ledger") != EXPRESS or not last.get("book"):
        return False
    if last["book"] != book["key"] or book.get("period_start") and str(book["period_start"])[:10] != last.get("start"):
        return True
    return _gone(_listed(company, True), book["key"], tables) != set(last.get("gone") or ())


def _row(company) -> dict:
    return {"parent": "__erp_stock", "defkey": f"erp_stock_aligned:{company}"}   # 不放 ``__global``：那下面的会随每个用户的页面下发


def note(company, own, at, skipped=(), left=()) -> None:
    """记下这次对齐（调用方已锁着公司行：同一家两路同时落库，一路一路来）。"""
    value = json.dumps({"ledger": EXPRESS if own.express else MRERP, "book": own.key, "start": own.start, "gone": sorted(own.gone), "at": str(at), "skipped": sorted(skipped), "left": sorted(left)},
                       ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")   # 框架存文字时会清洗像标签的，分行存的半截会被改坏
    pieces = [value[at:at + PIECE] for at in range(0, len(value), PIECE)]   # 一般就一行
    rows = _rows(company)
    for idx, piece in enumerate(pieces):  # series-ok: 这张表的名字是随机的，不取号
        if idx < len(rows):   # 原地改，不删了重插：几家公司同时对齐时，删和插会互相锁住相邻的行
            frappe.db.set_value("DefaultValue", rows[idx].name, "defvalue", piece, update_modified=False)  # loop-query: 一般就一行
        else:
            frappe.get_doc({"doctype": "DefaultValue", "parenttype": "__default", "parentfield": "system_defaults", **_row(company), "idx": idx, "defvalue": piece}).insert(ignore_permissions=True)  # loop-query: 同上
    if rows[len(pieces):]:
        frappe.db.delete("DefaultValue", {"name": ["in", [row.name for row in rows[len(pieces):]]]})


def _rows(company) -> list:
    rows = frappe.get_all("DefaultValue", filters=_row(company), fields=["name", "idx", "defvalue"], limit_page_length=0)  # bounded: 一家公司的一份，一般一行
    return sorted(rows, key=lambda row: row.idx or 0)


def noted(company) -> dict:
    """上次对齐记下的；没有回空字典。"""
    try:
        return json.loads("".join(row.defvalue for row in _rows(company)) or "{}")
    except ValueError:   # 读坏了当没有：照公司上记的，下次对齐整份重写；不能让这家公司的单都提交不了
        return {}


__all__ = ["DATES", "NEVER", "OwnBook", "aligning", "note", "noted", "outdated"]
