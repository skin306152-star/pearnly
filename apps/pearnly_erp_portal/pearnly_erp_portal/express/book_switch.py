"""现用账套换了一本以后，主档落库怎么认「同一件」（12-29 D-260，D-143 第 2 步）。

主档同步按「公司 + 编码」认 ERP 的档。元旦新年度那本报上来、或同年改选另一本之后，同一个编码在新旧两本里可以是不同的东西；照编码认就把
旧物料改写成另一件：名称、单位、售价换掉，结存对齐成另一件的数量，成本也接着旧物料的均价算。判法只写在这里（:class:`Landing`），物料、对方、
仓库、部门落库时都问它：

- 编码相同、名称（条码）也对得上：同一件。
- 对不上，而且是这本账套自己改的名（:data:`WAS` 记着上次落库以后这个编码在这本里叫过什么）：同一件，照旧更新。
- 对不上，也不是这本改的：编码是别的那本的 → 不是同一件。ERP 那条不改名、不改单位，只让出编码；这本里的先按名称挂到 ERP 已有的，找不到才新建。

只有一本账套、现用账套也没换过的公司，以及 MR.ERP，不走这里，照旧按编码认。
"""
from __future__ import annotations

from collections import Counter

from pearnly_core.express_rules.push import book_questions

from pearnly_erp_portal.express import book_codes, contracts, facts

WAS = "names_before"   # 存在账套资料里：``{表: {编码: [上次落库以后用过的旧名称…]}}``，落进 ERP 以后清掉（:func:`facts.landed`）
KEPT = 5
TABLES = ("products", "customers", "suppliers", "warehouses", "departments")
UNKNOWN = "-"          # 让出编码的那条是从哪本来的说不清（那本已不在名单里）


def _names(data, table) -> dict:
    return {str(row["code"]).strip(): contracts.display_name(row.get("prename"), row.get("name")) for row in contracts.rows((data or {}).get(table))}


def note_renames(old, new) -> None:
    """这本账套重读回来，同一个编码换了名称的记下旧名称（改 ``new``）；上次还没落库的接着留。"""
    kept = {table: {code: list(names) for code, names in found.items()} for table, found in ((old or {}).get(WAS) or {}).items()}
    for table in TABLES:
        before = _names(old, table)
        for code, name in _names(new, table).items():
            if before.get(code) and before[code] != name:
                names = kept.setdefault(table, {}).setdefault(code, [])
                if before[code] not in names:
                    names.append(before[code])
                    del names[:-KEPT]
    if kept:
        new[WAS] = kept
    else:
        new.pop(WAS, None)


class Landing:
    """这一次落库。``company_row``：税号、分店与上次落的是哪本（``express_book``，账套名）。"""

    def __init__(self, company_row=None, label="", book_key="", data=None):
        last = str((company_row or {}).get("express_book") or "")
        self.data, self.book_key, self.company_row = data or {}, book_key, company_row
        self.active = bool(company_row) and (book_codes.several(company_row) or bool(last) and last != str(label or "")[:140])
        self._others = None

    def renamed(self, table, code, name) -> bool:
        """ERP 上的名称 ``name`` 是这本账套这个编码上次落库以后用过的。"""
        party = table in ("customers", "suppliers")
        same = book_codes.same_party_name if party else book_codes.same_name
        return any(same(name, old) for old in ((self.data.get(WAS) or {}).get(table) or {}).get(code) or ())

    def another(self, table, code, name, raw, barcode="") -> bool:
        """ERP 挂着 ``code`` 的这条（``name``、``barcode``）和这本里这一行 ``raw`` 不是同一件。"""
        return self.active and not book_codes.same_item(name, barcode, raw) and not self.renamed(table, code, name)

    def others(self) -> list:
        """``[(账套键, 资料)]``：这家公司别的几本读回过的。"""
        if self._others is None:
            self._others = [(book["key"], found) for book in book_codes.books_of(self.company_row)
                            if book["key"] != self.book_key and (found := facts.load(book["key"]))] if self.active else []
        return self._others

    def source(self, table, code, name) -> str:
        """让出编码的那条是哪一本的（那本里这个编码正是它）。"""
        return next((key for key, found in self.others() if book_codes.same_name(_names(found, table).get(code), name)), UNKNOWN)

    def both_main(self, code, name) -> bool:
        return book_codes.both_main([found for _key, found in self.others()], self.data, code, name)


class Pool:
    """ERP 里可以接上这本里某一行的档：这家公司没挂编码的、编码在这本里没有的、刚让出编码的。条码或名称唯一对得上才接（库存单位也要一样）。"""

    def __init__(self, rows, listed, norm):
        """``rows``：``{档名: (名称, 条码, 库存单位)}``；``listed``：这本里的 ``[(名称, 条码)]``（两件同名的不按名称接）。"""
        self.norm, self.rows = norm, rows
        self.listed = Counter(norm(name) for name, _barcode in listed)
        self.names, self.barcodes = {}, {}
        for key, (name, barcode, _unit) in rows.items():
            self.names.setdefault(norm(name), []).append(key)
            if barcode:
                self.barcodes.setdefault(str(barcode), []).append(key)

    def find(self, name, barcode="", unit=""):
        norm = self.norm(name)
        found = self.barcodes.get(str(barcode or "")) or (self.names.get(norm) if norm and self.listed[norm] == 1 else None) or []
        return found[0] if len(found) == 1 and self._same_unit(self.rows[found[0]][2], unit) else None

    @staticmethod
    def _same_unit(one, other) -> bool:
        return not one or not other or book_questions.same_unit(one, other)


__all__ = ["KEPT", "Landing", "Pool", "UNKNOWN", "WAS", "note_renames"]
