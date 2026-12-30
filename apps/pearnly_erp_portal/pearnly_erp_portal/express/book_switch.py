"""现用账套换了一本以后，主档落库怎么认「同一件」（12-29 D-260，D-143 第 2 步）。

主档同步按「公司 + 编码」认 ERP 的档。元旦新年度那本报上来、或同年改选另一本之后，同一个编码在新旧两本里可以是不同的东西；照编码认就把
旧物料改写成另一件：名称、单位、售价换掉，结存对齐成另一件的数量，成本也接着旧物料的均价算。判法只写在这里（:class:`Landing`），物料、对方、
仓库、部门落库时都问它：

- 这一本上次落库时这个编码用的就是这条（`book_records`）：同一件，先照它认。
- 编码相同、名称（条码）也对得上：同一件。
- 对不上，但编码就是现在落库的这本挂上去的（回执挂码、写入前认领），或这本里这个编码以前叫过 ERP 上这个名称（:data:`WAS`）：同一件，照旧更新。
  挂码那一刻 ERP 与账本的名称本来就可以不同，名称对不上本身说明不了什么。
- 对不上，而且有证据说编码是别的那本的——那本里这个编码是（或曾是）ERP 上这个名称，换本时留下了是哪本的记号（:data:`AWAY`），或现用账套
  确实换了一本（:func:`last_landed`）：不是同一件。ERP 那条不改名、不改单位，
  只让出编码；这本里的先按名称挂到 ERP 已有的，找不到才新建。

只有一本账套、现用账套也没换过的公司，以及 MR.ERP，不走这里，照旧按编码认。
"""
from __future__ import annotations

from collections import Counter

import frappe

from pearnly_core.express_rules.push import book_questions

from pearnly_erp_portal.express import book_codes, book_records, contracts, facts

WAS = "names_before"   # 存在账套资料里：``{表: {编码: [这本里以前用过的名称…]}}``，最早的一个一直留着
KEPT = 5
UNIT_WIDTH = 20        # ERP 物料的单位最多存这么多字（`contracts.product`）：不截短就永远比不上
GONE = "names_gone"    # 同一个样子：编码从这本里消失以前用的名称。之后编码给了另一件，这些名称不算「改过名」，只说明编码曾是它的
LAST = "names_last"    # 同一个样子：消失的编码最后那一件自己的几个名称（:data:`GONE` 里还有更早占过这个编码的）。它回来时只搬回自己的，更早的那件不能跟着算「改过名」
GONE_CODES = 5000      # 每张表最多记这么多个消失的编码，超出删最早的
TABLES = ("products", "customers", "suppliers", "warehouses", "departments", "stock_units")
AWAY = "away:"         # 换本时停用的（让出编码的、这本里没有的）在 ``express_claimed_from`` 上记 ``away:<原来那本的账套键>``：同写入前认领来的分得开。让出编码的
                       # 后面再带原来的编码（``|<编码>``，:func:`gave_away`）：换回去照它认回，同名的几件也分得开
UNKNOWN = "-"          # 说不清是哪本（那本已不在名单里）


def with_code(book_key, code) -> str:
    """没挂编码的物料记它在哪一本、那本里是什么编码（:func:`left_with` 读）。"""
    return f"{book_key}|{code}"[:140] if book_key and code else str(book_key or "")


def gave_away(book_key, code) -> str:
    return AWAY + with_code(book_key, code)


def left_with(claimed_from) -> tuple:
    """``express_claimed_from`` → ``(哪一本, 那本里的编码)``：换本留下的（:data:`AWAY`）与写入前认领来的都认，没记编码的第二个是空。"""
    text = str(claimed_from or "")
    book_key, _sep, code = (text[len(AWAY):] if text.startswith(AWAY) else text).partition("|")
    return book_key, code


def _names(data, table) -> dict:
    """``{编码: 名称}``；一本里两行同码的取第一行（同落库 `masters._first`）。``stock_units``：``{物料编码: 库存单位}``，与名称同一套认法。"""
    found = {}
    if table == "stock_units":
        units = contracts.unit_names(data or {})
        for row in contracts.rows((data or {}).get("products")):
            found.setdefault(str(row["code"]).strip(), (units.get(str(row.get("unit") or "").strip()) or str(row.get("unit") or "").strip())[:UNIT_WIDTH])
        return found
    for row in contracts.rows((data or {}).get(table)):
        found.setdefault(str(row["code"]).strip(), contracts.display_name(row.get("prename"), row.get("name")))
    return found


def _add(names, name) -> None:
    if name and name not in names:
        names.append(name)
        del names[1:max(1, len(names) - KEPT + 1)]   # 满了删中间的


def note_renames(old, new) -> None:
    """这本账套重读回来（改 ``new``）：换了名称的编码记下原来的名称（:data:`WAS`）；没有了的，连同以前的名称挪到 :data:`GONE`，回来时还是
    原来的名称才挪回去——给了另一件的不算改名。"""
    copy = lambda key: {table: {code: list(names) for code, names in found.items()} for table, found in ((old or {}).get(key) or {}).items()}  # noqa: E731
    was, gone, last, returned = copy(WAS), copy(GONE), copy(LAST), set()
    for table in TABLES:
        now, before = _names(new, table), _names(old, table)
        renamed, left, own = was.setdefault(table, {}), gone.setdefault(table, {}), last.setdefault(table, {})
        for code, name in before.items():
            if not now.get(code):
                names = left.pop(code, [])   # 重新放到最后：超出上限时先删最早消失的
                own[code] = [*renamed.pop(code, ()), name]
                for one in own[code]:
                    _add(names, one)
                left[code] = names
            elif now[code] != name:
                _add(renamed.setdefault(code, []), name)
        for code in [code for code in own if now.get(code) and code not in before]:
            names = own.pop(code)
            if now[code] != names[-1] or table == "stock_units" and code not in returned:   # 给了另一件；单位碰巧一样的另一件也不算回来
                continue
            if table == "products":
                returned.add(code)
            if names[:-1]:
                renamed[code] = names[:-1]
            left[code] = [name for name in left.get(code) or () if name not in names]
            if not left[code]:
                del left[code]
        for code in list(left)[:max(0, len(left) - GONE_CODES)]:
            del left[code]
            own.pop(code, None)
    for key, found in ((WAS, was), (GONE, gone), (LAST, last)):
        found = {table: codes for table, codes in found.items() if codes}
        if found:
            new[key] = found
        else:
            new.pop(key, None)


def _landed_row(company, ledger="express") -> dict:
    return {"parent": "__global", "defkey": f"erp_{ledger}_landed:{company}"}


def last_landed(company) -> str:
    """这家公司的主档上次落的是哪一本（账套键）。12-29 以前没记，回空：照旧比账套名。直接读库：框架的站点级键值带缓存，提交前就清，
    别的进程可能把旧值又读进缓存，那样会一直当成刚换过本。"""
    return str(frappe.db.get_value("DefaultValue", _landed_row(company), "defvalue") or "")


def mrerp_landed(company) -> str:
    """接 MR.ERP 的公司上次对齐结存的是哪一个年度账套（`own_book`）；没记过回空。"""
    return str(frappe.db.get_value("DefaultValue", _landed_row(company, "mrerp"), "defvalue") or "")


def stock_landed_at(company) -> str:
    """上次真的对齐结存是什么时候（开始算差的那一刻）；没记过回空。公司上的 ``express_synced_at`` 在库存没套用的那一轮（``stale``）也会记。"""
    return str(frappe.db.get_value("DefaultValue", _landed_row(company, "stock"), "defvalue") or "")


def note_stock_landed(company, at) -> None:
    _note(company, str(at), "stock")


def _note(company, key, ledger="express") -> None:
    """和公司那几栏同一次提交。不走 ``set_global``：它每次清掉整个站点的缓存。"""
    row = _landed_row(company, ledger)
    if frappe.db.get_value("DefaultValue", row, "name"):
        frappe.db.set_value("DefaultValue", row, "defvalue", key, update_modified=False)
    else:
        frappe.get_doc({"doctype": "DefaultValue", "parenttype": "__global", "parentfield": "system_defaults", **row, "defvalue": key}).insert(ignore_permissions=True)


def note_landed(company, landing, stale=False) -> None:
    """落完记下这一本。换本这一轮库存没套用的（``stale``）还记原来那本：下一轮照样当换本处理，把旧仓的结存清掉。"""
    key = (landing.last_key or UNKNOWN) if stale and landing.changed else landing.book_key
    if key and key != landing.last_key:
        _note(company, key)


def note_other_ledger(company, book_key="") -> None:
    """落了别种账本（MR.ERP）的主档：之后换回 Express，哪怕还是原来那本，也当换过。没记过的不用记，比账套名就认得出。``book_key``：落的是哪一个年度账套。"""
    if book_key and mrerp_landed(company) != book_key:
        _note(company, book_key, "mrerp")
    if last_landed(company) not in ("", UNKNOWN):
        _note(company, UNKNOWN)


class Landing:
    """这一次落库。``company_row``：税号、分店与上次落的账套名（``express_book``）；``last_key``：上次落的那本的键（:func:`last_landed`）。"""

    def __init__(self, company_row=None, label="", book_key="", data=None, last_key="", company=""):
        last = str((company_row or {}).get("express_book") or "")
        self.data, self.book_key, self.company_row = data or {}, book_key, company_row
        self.label, self.last_key = str(label or "")[:140], last_key
        # 上次落的是另一本：有键比键（两本可以同名、一本也可以改名），没记过键的比账套名
        self.changed = bool(company_row) and (last_key != book_key if last_key and book_key else bool(last) and last != self.label)
        self.active = self.changed or bool(company_row) and book_codes.several(company_row)
        self.renamed_from = last if last_key and last_key == book_key and last != self.label else ""   # 同一本改了账套名
        self.stock_book = book_key   # 结存按哪一本算（`own_book`）；MR.ERP 的认档不分本，只有这个
        self.company, self._others, self._maps, self._records = company, None, {}, None

    def another(self, table, code, name, raw, barcode="", claimed_from="", unit="") -> bool:
        """ERP 挂着 ``code`` 的这条（``name``、``barcode``、库存单位 ``unit``，编码是 ``claimed_from`` 那本挂的）和这本里这一行 ``raw`` 不是同一件。
        名称算同一件、库存单位来自别的那本的也不是：结存、均价的单位都变了，接着用数就错。"""
        if not self.active and not self._away(claimed_from):
            return False
        if not book_codes.same_item(name, barcode, raw) and self.foreign(table, code, name, raw, claimed_from):
            return True
        here = self._map(self.data, "stock_units").get(code) if unit else ""
        return bool(here) and not book_questions.same_unit(unit, here) and self.foreign("stock_units", code, unit, {"code": code, "name": here}, claimed_from)

    def foreign(self, table, code, name, raw, claimed_from="") -> bool:
        """名称对不上时：编码是别的那本的，不能当凭据。"""
        away = self._away(claimed_from)
        if not self.active and not away or self._called(self.data, table, code, name):
            return False
        if self.book_key and self.book_key in (claimed_from, left_with(claimed_from)[0]):
            return self._called(self.data, table, code, name, GONE)   # 正是这本挂的，除非这本把编码删了、又给了另一件
        here = contracts.display_name((raw or {}).get("prename"), (raw or {}).get("name"))
        source = next((found for _key, found in self.others() if self._explains(found, table, code, name)), None)
        if source is not None:
            # 那本里也叫过现在这个名称：两本里是同一件，各自改的名。ERP 上这个名称只是那本以前删掉的另一件的，不算
            return not (self._now_or_before(source, table, code, name) and self._called(source, table, code, here))
        return self.changed or away or self._called(self.data, table, code, name, GONE)   # 没换过本、没有记号的：这本把编码删了、又给了另一件

    @staticmethod
    def _away(claimed_from) -> bool:
        """换本时停用、记着是哪本的（那本后来从名单撤掉也认得）。"""
        return str(claimed_from or "").startswith(AWAY)

    def left_behind(self, row) -> str:
        """仓库、部门没有 ``express_claimed_from``：停用着、账套名还是另一本的，就是换本时停用的。回同样的记号。"""
        other = str(row.get("express_book") or "")
        return AWAY + UNKNOWN if self.company_row and not row.get("is_active") and other and other != self.label else ""

    def _explains(self, data, table, code, name) -> bool:
        """这本里这个编码叫（或以前叫过）这个名称，包括已经删掉的那几件。"""
        return self._now_or_before(data, table, code, name) or self._called(data, table, code, name, GONE)

    def _now_or_before(self, data, table, code, name) -> bool:
        """这本里这个编码此刻那一件叫（或以前叫过）这个名称。"""
        return self._same(table, self._map(data, table).get(code), name) or self._called(data, table, code, name)

    def still(self, code, name, barcode="", unit="") -> bool:
        """这本里这个编码此刻还是这件物料（名称、条码或这本自己以前的叫法对得上，库存单位一样）。"""
        here = self._map(self.data, "products").get(code)
        if not here:
            return False
        raw = next(row for row in contracts.rows(self.data.get("products")) if str(row["code"]).strip() == code)
        return (book_codes.same_item(name, barcode, raw) or self._called(self.data, "products", code, name)) and \
            Pool._same_unit(unit, self._map(self.data, "stock_units").get(code))

    @staticmethod
    def _same(table, one, other) -> bool:
        if table == "stock_units":
            return bool(one) and book_questions.same_unit(one, other)
        return (book_codes.same_party_name if table in ("customers", "suppliers") else book_codes.same_name)(one, other)

    def _called(self, data, table, code, name, key=WAS) -> bool:
        return any(self._same(table, name, old) for old in ((data.get(key) or {}).get(table) or {}).get(code) or ())

    def _map(self, data, table) -> dict:
        key = (id(data), table)
        if key not in self._maps:
            self._maps[key] = _names(data, table)
        return self._maps[key]

    def others(self) -> list:
        """``[(账套键, 资料)]``：这家公司别的几本读回过的；上次落的那本从名单撤掉了也算。"""
        if self._others is None:
            keys = dict.fromkeys([self.last_key, *(book["key"] for book in book_codes.books_of(self.company_row))]) if self.active else ()
            self._others = [(key, found) for key in keys if key not in ("", UNKNOWN, self.book_key) and (found := facts.load(key))]
        return self._others

    def source(self, table, code, name) -> str:
        """让出编码的那条是哪一本的（那本里这个编码正是它）。"""
        return next((key for key, found in self.others() if self._explains(found, table, code, name)), self.last_key if self.changed and self.last_key else UNKNOWN)

    def recorded(self, table, rows) -> dict:
        """``{编码: 档名}``：这一本上次落库时用的那几条（`book_records`）。``rows``：``{档名: ERP 那一行}``。编码在这本里已经给了另一件的
        （对方：税号换了的）、档不在了的、库存单位已经不同的不算；ERP 那条现在叫什么不看——别的那本可能给它改过名。这份对照存下以后换成过 MR.ERP 的要看：那边是
        按编码认的，可能已经把它写成另一件，不改回来（同没有对照时）。"""
        if not self.company_row or not self.company:   # 只剩一本了也照对照认：换到一半断了、名单又回到原来那本
            return {}
        if self._records is None:
            self._records = book_records.load(self.company, self.book_key)
            self._doubted = self.last_key == UNKNOWN or book_records.doubted(self.company, self.book_key)
        found, taken, taxes = {}, set(), self._taxes(table)
        for code, (name, made, title, unit, tax) in (self._records.get(table) or {}).items():
            here, row = self._map(self.data, table).get(code), rows.get(name)
            if not here or name in taken or not row or str(row.get("creation")) != made or not self._still(table, code, title, here):
                continue
            if tax and taxes.get(code) and tax != taxes[code] or self._doubted and not self._still(table, code, row.get(book_records.TABLES[table][1]), here):
                continue
            if table == "products" and not (Pool._same_unit(row.get("base_unit"), unit) and (not unit or self._still("stock_units", code, unit, self._map(self.data, "stock_units").get(code)))):
                continue
            found[code] = name
            taken.add(name)
        return found

    def _taxes(self, table) -> dict:
        """对方：``{编码: 13 位税号}``。同一个编码换了税号，名称怎么变都由 `masters._same_party` 判，不照对照。"""
        found = {}
        for raw in contracts.rows(self.data.get(table)) if table in ("customers", "suppliers") else ():
            found.setdefault(str(raw["code"]).strip(), contracts.party(raw)["tax_id"])
        return found

    def _still(self, table, code, before, here) -> bool:
        """这本里这个编码原来叫 ``before``、现在叫 ``here``：没变，或是这本自己改的名。"""
        return not here or self._same(table, here, before) or self._called(self.data, table, code, before)

    def mark(self, table, row, name) -> dict:
        """这本里没有、要停用的那条：换本这一次记下它是哪一本的（编码留着，换回去照旧认）。已有记号、认领来的不动。"""
        if not self.changed or row.get("express_claimed_from"):
            return {}
        code, unit = str(row.get("express_code") or ""), row.get("base_unit") if table == "products" else ""
        # 先看是不是正在落的这本自己的：换到一半断了又换回去时，这本的新档停用着、没有记号，之后这本把编码删了
        mine = self.book_key and self._explains(self.data, table, code, name) and (not unit or self._explains(self.data, "stock_units", code, unit))
        return {"express_claimed_from": AWAY + (self.book_key if mine else self.source(table, code, name))}

    def returning(self, rows, code, name, barcode="", unit="") -> str | None:
        """这本里的这一行，是不是记着在这本里就是这个编码的那件（以前从这本让出编码的、写进这本时认领的；``rows``：``{(原编码): [(档名, 名称, 条码, 库存单位)]}``，旧的在前）：编码、名称（或这本以前叫过的
        名称）、库存单位都对得上才是。"""
        raw = {"name": name, "barcode": barcode}
        return next((key for key, title, scanned, base in rows.get(code) or ()
                     if (book_codes.same_item(title, scanned, raw) or self._called(self.data, "products", code, title)) and Pool._same_unit(base, unit)), None)

    def left_here(self, claimed_from) -> str:
        """没挂编码的这条记着在这本里（或说不清是哪本）的编码；没有回空。"""
        book_key, code = left_with(claimed_from)
        return code if book_key in (self.book_key, UNKNOWN) else ""

    def both_main(self, code, name) -> bool:
        return book_codes.both_main([found for _key, found in self.others()], self.data, code, name)


class Pool:
    """ERP 里可以接上这本里某一行的档：这家公司没挂编码的、编码在这本里没有的、刚让出编码的。条码或名称唯一对得上才接（库存单位也要一样）。"""

    def __init__(self, rows, listed, norm):
        """``rows``：``{档名: (名称, 条码, 库存单位)}``；``listed``：这本里的 ``[(名称, 条码, 库存单位)]``（库存单位也一样的两件同名的不按名称接，两件同条码的不按条码接）。"""
        self.norm, self.rows = norm, rows
        self.listed = {}
        for name, _barcode, unit in listed:
            self.listed.setdefault(norm(name), []).append(unit)
        self.scanned = Counter(str(barcode) for _name, barcode, _unit in listed if barcode)
        self.names, self.barcodes = {}, {}
        for key, (name, barcode, _unit) in rows.items():
            self.names.setdefault(norm(name), []).append(key)
            if barcode:
                self.barcodes.setdefault(str(barcode), []).append(key)

    def find(self, name, barcode="", unit=""):
        norm = self.norm(name)
        found = (self.barcodes.get(str(barcode)) if barcode and self.scanned[str(barcode)] == 1 else None) or (self.names.get(norm) if norm and sum(self._same_unit(one, unit) for one in self.listed.get(norm) or ()) == 1 else None) or []
        found = [key for key in found if self._same_unit(self.rows[key][2], unit)]
        return found[0] if len(found) == 1 else None

    @staticmethod
    def _same_unit(one, other) -> bool:
        return not one or not other or book_questions.same_unit(one, other)


__all__ = ["AWAY", "GONE", "GONE_CODES", "KEPT", "LAST", "Landing", "Pool", "UNKNOWN", "WAS", "gave_away", "last_landed", "left_with", "mrerp_landed", "note_stock_landed", "stock_landed_at", "note_landed", "note_other_ledger", "note_renames", "with_code"]
