"""现用账套换了一本以后，主档落库怎么认「同一件」（12-29 D-260，D-143 第 2 步）。

主档同步按「公司 + 编码」认 ERP 的档。元旦新年度那本报上来、或同年改选另一本之后，同一个编码在新旧两本里可以是不同的东西；照编码认就把
旧物料改写成另一件：名称、单位、售价换掉，结存对齐成另一件的数量，成本也接着旧物料的均价算。判法只写在这里（:class:`Landing`），物料、对方、
仓库、部门落库时都问它：

- 编码相同、名称（条码）也对得上：同一件。
- 对不上，但编码就是现在落库的这本挂上去的（回执挂码、写入前认领），或这本里这个编码以前叫过 ERP 上这个名称（:data:`WAS`）：同一件，照旧更新。
  挂码那一刻 ERP 与账本的名称本来就可以不同，名称对不上本身说明不了什么。
- 对不上，而且有证据说编码是别的那本的——那本里这个编码正是 ERP 上这个名称，或现用账套确实换了一本：不是同一件。ERP 那条不改名、不改单位，
  只让出编码；这本里的先按名称挂到 ERP 已有的，找不到才新建。

只有一本账套、现用账套也没换过的公司，以及 MR.ERP，不走这里，照旧按编码认。
"""
from __future__ import annotations

from collections import Counter

from pearnly_core.express_rules.push import book_questions

from pearnly_erp_portal.express import book_codes, contracts, facts

WAS = "names_before"   # 存在账套资料里：``{表: {编码: [这本里以前用过的名称…]}}``，最早的一个一直留着
KEPT = 5
TABLES = ("products", "customers", "suppliers", "warehouses", "departments", "stock_units")
AWAY = "away:"         # 让出编码的物料在 ``express_claimed_from`` 上记 ``away:<原来那本的账套键>``：同写入前认领来的分得开
UNKNOWN = "-"          # 说不清是哪本（那本已不在名单里）


def _names(data, table) -> dict:
    """``{编码: 名称}``；一本里两行同码的取第一行（同落库 `masters._first`）。``stock_units``：``{物料编码: 库存单位}``，与名称同一套认法。"""
    found = {}
    if table == "stock_units":
        units = contracts.unit_names(data or {})
        for row in contracts.rows((data or {}).get("products")):
            found.setdefault(str(row["code"]).strip(), units.get(str(row.get("unit") or "").strip()) or str(row.get("unit") or "").strip())
        return found
    for row in contracts.rows((data or {}).get(table)):
        found.setdefault(str(row["code"]).strip(), contracts.display_name(row.get("prename"), row.get("name")))
    return found


def note_renames(old, new) -> None:
    """这本账套重读回来，换了名称、或没有了的编码记下原来的名称（改 ``new``），以前记下的接着留。"""
    kept = {table: {code: list(names) for code, names in found.items()} for table, found in ((old or {}).get(WAS) or {}).items()}
    for table in TABLES:
        now = _names(new, table)
        for code, name in _names(old, table).items():
            if name and now.get(code) != name:
                names = kept.setdefault(table, {}).setdefault(code, [])
                if name not in names:
                    names.append(name)
                    del names[1:max(1, len(names) - KEPT + 1)]   # 满了删中间的
    if kept:
        new[WAS] = kept
    else:
        new.pop(WAS, None)


class Landing:
    """这一次落库。``company_row``：税号、分店与上次落的是哪本（``express_book``，账套名）。"""

    def __init__(self, company_row=None, label="", book_key="", data=None):
        last = str((company_row or {}).get("express_book") or "")
        self.data, self.book_key, self.company_row = data or {}, book_key, company_row
        self.changed = bool(company_row) and bool(last) and last != str(label or "")[:140]   # 上次落的是另一本
        self.active = self.changed or bool(company_row) and book_codes.several(company_row)
        self._others, self._maps = None, {}

    def another(self, table, code, name, raw, barcode="", claimed_from="", unit="") -> bool:
        """ERP 挂着 ``code`` 的这条（``name``、``barcode``、库存单位 ``unit``，编码是 ``claimed_from`` 那本挂的）和这本里这一行 ``raw`` 不是同一件。
        名称一样、库存单位来自别的那本的也不是：结存、均价的单位都变了，接着用数就错。"""
        if not self.active:
            return False
        if not book_codes.same_item(name, barcode, raw):
            return self.foreign(table, code, name, raw, claimed_from)
        here = self._map(self.data, "stock_units").get(code) if unit else ""
        return bool(here) and not book_questions.same_unit(unit, here) and self.foreign("stock_units", code, unit, {"code": code, "name": here}, claimed_from)

    def foreign(self, table, code, name, raw, claimed_from="") -> bool:
        """名称对不上时：编码是别的那本的，不能当凭据。"""
        if not self.active or claimed_from and claimed_from == self.book_key or self._called(self.data, table, code, name):
            return False
        here = contracts.display_name((raw or {}).get("prename"), (raw or {}).get("name"))
        source = next((found for _key, found in self.others() if self._explains(found, table, code, name)), None)
        if source is not None:
            return not self._called(source, table, code, here)   # 那本里也叫过现在这个名称：两本里是同一件，各自改的名
        return self.changed

    def _explains(self, data, table, code, name) -> bool:
        """这本里这个编码叫（或以前叫过）这个名称。"""
        return self._same(table, self._map(data, table).get(code), name) or self._called(data, table, code, name)

    @staticmethod
    def _same(table, one, other) -> bool:
        if table == "stock_units":
            return bool(one) and book_questions.same_unit(one, other)
        return (book_codes.same_party_name if table in ("customers", "suppliers") else book_codes.same_name)(one, other)

    def _called(self, data, table, code, name) -> bool:
        return any(self._same(table, name, old) for old in ((data.get(WAS) or {}).get(table) or {}).get(code) or ())

    def _map(self, data, table) -> dict:
        key = (id(data), table)
        if key not in self._maps:
            self._maps[key] = _names(data, table)
        return self._maps[key]

    def others(self) -> list:
        """``[(账套键, 资料)]``：这家公司别的几本读回过的。"""
        if self._others is None:
            self._others = [(book["key"], found) for book in book_codes.books_of(self.company_row)
                            if book["key"] != self.book_key and (found := facts.load(book["key"]))] if self.active else []
        return self._others

    def source(self, table, code, name) -> str:
        """让出编码的那条是哪一本的（那本里这个编码正是它）。"""
        return next((key for key, found in self.others() if self._explains(found, table, code, name)), UNKNOWN)

    def both_main(self, code, name) -> bool:
        return book_codes.both_main([found for _key, found in self.others()], self.data, code, name)


class Pool:
    """ERP 里可以接上这本里某一行的档：这家公司没挂编码的、编码在这本里没有的、刚让出编码的。条码或名称唯一对得上才接（库存单位也要一样）。"""

    def __init__(self, rows, listed, norm):
        """``rows``：``{档名: (名称, 条码, 库存单位)}``；``listed``：这本里的 ``[(名称, 条码)]``（两件同名的不按名称接，两件同条码的不按条码接）。"""
        self.norm, self.rows = norm, rows
        self.listed = Counter(norm(name) for name, _barcode in listed)
        self.scanned = Counter(str(barcode) for _name, barcode in listed if barcode)
        self.names, self.barcodes = {}, {}
        for key, (name, barcode, _unit) in rows.items():
            self.names.setdefault(norm(name), []).append(key)
            if barcode:
                self.barcodes.setdefault(str(barcode), []).append(key)

    def find(self, name, barcode="", unit=""):
        norm = self.norm(name)
        found = (self.barcodes.get(str(barcode)) if barcode and self.scanned[str(barcode)] == 1 else None) or (self.names.get(norm) if norm and self.listed[norm] == 1 else None) or []
        found = [key for key in found if self._same_unit(self.rows[key][2], unit)]
        return found[0] if len(found) == 1 else None

    @staticmethod
    def _same_unit(one, other) -> bool:
        return not one or not other or book_questions.same_unit(one, other)


__all__ = ["AWAY", "KEPT", "Landing", "Pool", "UNKNOWN", "WAS", "note_renames"]
