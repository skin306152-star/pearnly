"""一张单写的是不是公司现用的这一本账套（用户 12-30：ERP 结存只反映现用账套，写进别的账套的单不算，D-277）。

对齐（`masters._pending`）与状态变了当场补（`stock_keep`）都问 :class:`OwnBook`，判法只看单上存着的，任何时候再问都一样：

- 单上记了写哪本（``ledger_book``：对话里定的，或准备、排件时选定的）：和现用这本比账套键。那本已不在名单里（换了电脑、服务器，编号变了）而又不是对话里定的，
  再写时本来就按日期重新挑，这里也看日期；对话里定的不会改写到这本，照旧算别的那本；
- 还没记的（刚交、停在选账套以前）：日期早于现用这本的会计期间，就不会写进这本。晚于的算现用：更晚的那本一有，现用的就是它了。

现用哪本：上次落主档、对齐结存的那本（`book_switch.last_landed` / `mrerp_landed`）；没记过的分不出，全算现用。
"""
from __future__ import annotations

SALE = "ERP Sale"
# 单据日期（写账前预检选账套也用它），另加收银小票
DATES = {"Purchase Document": "doc_date", "ERP Sales Document": "doc_date", "ERP Stock Entry": "posting_date", "ERP Stock Count": "posted_at",
         "ERP POS Day Summary": "day", SALE: "sold_at"}


def landed_key(company, express) -> str:
    """上次对齐结存的那本的键；没记过、或那以后换过另一种账本还没落过的回空。``express``：公司现在接的是不是 Express。"""
    from pearnly_erp_portal.express import book_switch   # 用到时再导入：`mrerp.push` 要能在只有标准库的离线检查里导入

    last = book_switch.last_landed(company)
    known = last not in ("", book_switch.UNKNOWN)
    if express:
        return last if known else ""
    return "" if known else book_switch.mrerp_landed(company)


class OwnBook:
    def __init__(self, company, key, express=True):
        self.company, self.key, self.express, self._books = company, "" if key == "-" else str(key or ""), express, {}   # 「-」：`book_switch.UNKNOWN`

    def _book(self, key) -> dict:
        """名单里的这一本；不在了回空。同一本只查一次。"""
        if key not in self._books:
            if self.express:
                from pearnly_core.cc_desktop import books

                self._books[key] = books.find(key) or {}
            else:
                from pearnly_erp_portal.mrerp import catalog

                self._books.update({item["key"]: item for item in catalog.books_of(self.company)})
                self._books.setdefault(key, {})
        return self._books[key]

    def other(self, doctype, row) -> bool:
        """这张单写的是别的那本。``row``：``ledger_book``、``ledger_book_from`` 与单据日期（:data:`DATES`）。收银小票不写进 MR.ERP，不分哪本。"""
        if not self.key or doctype == SALE and not self.express:
            return False
        noted = row.get("ledger_book")
        if noted == self.key:
            return False
        if noted and (row.get("ledger_book_from") or self._book(noted)):
            return True
        day, start = str(row.get(DATES[doctype]) or "")[:10], str(self._book(self.key).get("period_start") or "")[:10]
        return bool(day and start and day < start)


__all__ = ["DATES", "OwnBook", "landed_key"]
