"""一张单写的是不是公司现用的这一本账套（用户 12-30：ERP 结存只反映现用账套，写进别的账套的单不算，D-277），与上次对齐结存时的几样事实。

对齐（`masters._pending`）与状态变了当场补（`stock_keep`）都问 :class:`OwnBook`。判法只看存下来的，任何时候再问都一样，不看此刻的账套名单：

- 单上记了写哪本的（``ledger_book``：对话里定的，或准备、排件时选定的）：和现用这本比账套键。现用这本换了电脑、键变了的，旧键也算它（:func:`_moved`）；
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


MANY = 1000                     # 对不上的编码多过这么多就不逐个记，用时从存着的读回资料现算（这一栏最多 64 KB）


class OwnBook:
    """``start``：期初（没报的空串）；``folder``：账套的目录名；``moved``：``{旧键: 新键}``，换过电脑的几本。"""

    def __init__(self, key, express=True, start="", folder="", moved=None):
        self.key, self.express, self.start, self.folder, self.moved = str(key or ""), express, str(start or "")[:10], folder, moved or {}

    def other(self, doctype, row) -> bool:
        """这张单写的是别的那本。``row``：``ledger_book`` 与单据日期（:data:`DATES`）。收银小票不写进 MR.ERP，不分哪本。"""
        if not self.key or doctype == SALE and not self.express:
            return False
        if row.get("ledger_book"):
            return self.moved.get(row["ledger_book"], row["ledger_book"]) != self.key
        day = str(row.get(DATES[doctype]) or "")[:10]
        return bool(day and self.start and day < self.start)


def aligning(company, key, express) -> OwnBook:
    """落库对齐时用的：现用这本就是正在落的这本，期初、目录名现查；一时查不到的沿用上次记下的，不当成没报期间。"""
    if not key:
        return OwnBook("", express)
    last = noted(company)
    last = last if last.get("book") == key else {}
    if not express:
        from pearnly_erp_portal.mrerp import catalog

        book = next((item for item in catalog.books_of(company) if item["key"] == key), None)
        return OwnBook(key, express, (book or {}).get("period_start") or last.get("start"))
    from pearnly_core.cc_desktop import books

    book = books.find(key) or {}
    folder = str(book.get("path") or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].casefold()
    own = OwnBook(key, express, book.get("period_start") or last.get("start"), folder or last.get("folder") or "")
    own.moved = _moved(company, own)
    return own


def _moved(company, own) -> dict:
    """账套搬到新电脑、新服务器后键会变，旧键不再列出。上次对齐的那本不在名单里了，而现在这本期初一样、目录名也一样：就是它搬过来的，停在旧键上没写进去的单
    仍算写进这本。目录名不同的不认（同一年的 TEST 与 TEST2 是两本，D-213）。"""
    from pearnly_erp_portal.express import target

    last = noted(company)
    moved, old = dict(last.get("moved") or {}), last.get("book")
    if last.get("ledger") != EXPRESS or not old or old == own.key or not own.start or (last.get("start"), last.get("folder")) != (own.start, own.folder):
        return moved
    row = frappe.db.get_value("ERP Company", company, ["tax_id", "branch"], as_dict=True)
    if old in {book["key"] for book in target.books_of(row)}:
        return moved
    return {**{one: own.key if now == old else now for one, now in moved.items()}, old: own.key}


def _row(company) -> dict:
    return {"parent": "__erp_stock", "defkey": f"erp_stock_aligned:{company}"}   # 不放 ``__global``：那下面的会随每个用户的页面下发


def note(company, own, at, skipped=(), left=()) -> None:
    """记下这次对齐。"""
    value = json.dumps({"ledger": EXPRESS if own.express else MRERP, "book": own.key, "start": own.start, "folder": own.folder, "moved": own.moved, "at": str(at),
                        "skipped": sorted(skipped) if len(skipped) <= MANY else None, "left": sorted(left)}, ensure_ascii=False)
    row = _row(company)
    if frappe.db.get_value("DefaultValue", row, "name"):
        frappe.db.set_value("DefaultValue", row, "defvalue", value, update_modified=False)
    else:
        frappe.get_doc({"doctype": "DefaultValue", "parenttype": "__default", "parentfield": "system_defaults", **row, "defvalue": value}).insert(ignore_permissions=True)


def noted(company) -> dict:
    """上次对齐记下的；没有回空字典。"""
    return json.loads(frappe.db.get_value("DefaultValue", _row(company), "defvalue") or "{}")


__all__ = ["DATES", "MANY", "NEVER", "OwnBook", "aligning", "note", "noted"]
