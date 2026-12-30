"""一张单写的是不是公司现用的这一本账套（用户 12-30：ERP 结存只反映现用账套，写进别的账套的单不算，D-277），与上次对齐结存时的几样事实。

对齐（`masters._pending`）与状态变了当场补（`stock_keep`）都问 :class:`OwnBook`。判法只看存下来的，两边同一个数，不各自看此刻的账套名单：

- 单上记了写哪本的（``ledger_book``：对话里定的，或准备、排件时选定的）：只和现用这本比账套键，不猜两个键是不是同一本。账套换了电脑、键变了的，停在旧键上没写的单
  再写一次就记成新键、当场算回来；
- 还没记的（刚交、停在选账套以前）：日期早于现用这本的期初，就不会写进这本。晚于期末的算现用：更晚的那本一有，现用的就是它了。

当场补的要知道上次对齐是怎么算的，对齐时把那几样记下（:func:`note`）：哪种账本、哪一本、期初、从哪一刻起算的、账本自己对不上没动的编码、清成 0 的停用仓。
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
    """落库对齐时用的：现用这本就是正在落的这本，期初现查；一时查不到的沿用上次记下的，不当成没报期间。"""
    if not key:
        return OwnBook("", express)
    if express:
        from pearnly_core.cc_desktop import books

        book = books.find(key)
    else:
        from pearnly_erp_portal.mrerp import catalog

        book = next((item for item in catalog.books_of(company) if item["key"] == key), None)
    last = noted(company)
    return OwnBook(key, express, (book or {}).get("period_start") or (last.get("start") if last.get("book") == key else ""))


def _row(company) -> dict:
    return {"parent": "__erp_stock", "defkey": f"erp_stock_aligned:{company}"}   # 不放 ``__global``：那下面的会随每个用户的页面下发


def note(company, own, at, skipped=(), left=()) -> None:
    """记下这次对齐。"""
    value = json.dumps({"ledger": EXPRESS if own.express else MRERP, "book": own.key, "start": own.start, "at": str(at), "skipped": sorted(skipped), "left": sorted(left)},
                       ensure_ascii=False)
    frappe.db.delete("DefaultValue", _row(company))
    for idx in range(0, len(value), PIECE):   # 一般就一行 # series-ok: 这张表的名字是随机的，不取号
        frappe.get_doc({
            "doctype": "DefaultValue", "parenttype": "__default", "parentfield": "system_defaults", **_row(company), "idx": idx // PIECE,
            "defvalue": value[idx:idx + PIECE]}).insert(ignore_permissions=True)  # loop-query: 同上


def noted(company) -> dict:
    """上次对齐记下的；没有回空字典。"""
    rows = frappe.get_all("DefaultValue", filters=_row(company), fields=["idx", "defvalue"], limit_page_length=0)  # bounded: 一家公司的一份，一般一行
    return json.loads("".join(row.defvalue for row in sorted(rows, key=lambda row: row.idx or 0)) or "{}")


__all__ = ["DATES", "NEVER", "OwnBook", "aligning", "note", "noted"]
