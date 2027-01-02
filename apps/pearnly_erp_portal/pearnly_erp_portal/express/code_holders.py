"""写成的回执带回编码：单上这件 ERP 物料、编码、已经挂着这个编码的那条，谁留谁让（12-30 D-274）。`push.link_products` 逐行问这里。

回执说的是「写进的那本账套里，这个编码就是这一行的东西」。同一件货在 ERP 里只留一条在用的，编码与结存都在它身上：

- ERP 里已经有代表它的那条（:meth:`Receipt.standing`），单上这件是随单新建的本地档：并过去（:data:`MERGE`）——这一行改指它，这张单记的库存流水搬过去，
  品名记忆跟着改，没有别的单再用的本地档停用。名称不同也并：人答的、或写账照名认的就是它。
- 电脑刚照单上这件新建的（``created``）：编码给它（:data:`LINK`）。挂着这个编码的让出来并停用、记下是哪一本的（同主档落库 `masters._products`）。
  同步比回执先到、照新编码另建了一条的，那条同样让；只有它已被别的单用上、单上这件只有这张单用时，反过来并进它。
- 同一张单前面一行刚挂上的编码不抢：两行在账本里是同一件，后一行并进前一行那条。
- 编码是别的那本的、那条还在用：它留着。单上这件不挂编码，只记着它在写进的那本里的编码（:data:`APART`，同 `masters.claim`），换过去认得它。
- 单上这件身上已有换本留下的记号（`book_switch.AWAY`）的，记号不动：结存靠它清。
- 按台登记的、收银卖过的（:func:`fixed`）认死了这一条，不并走、不停用。

加锁按档名排序，两张回执同时到不会互等。
"""
import functools
import hashlib
from decimal import Decimal

import frappe

from pearnly_core.desk import equal_rows, text_search

from pearnly_erp_portal.express import book_codes, book_switch, choices, contracts, facts, item_codes
from pearnly_erp_portal.masters import access as master_access
from pearnly_erp_portal.products import rewritten

PRODUCT, CLAIMED_FROM = "ERP Product", "express_claimed_from"
LINK, MERGE, APART, LEAVE = "link", "merge", "apart", "leave"
FACE = ["name", "product_name", "barcode", "base_unit", "unit", "code", "express_code", master_access.OWNER, "is_active", "ledger", "creation", CLAIMED_FROM]
# 引用物料的单据明细（库存流水不看：主档同步对齐结存也记流水）→ 哪一列说明「是这张单的」
DOCUMENTS = {"Purchase Line": "parent", "ERP Sales Document Line": "parent", "ERP Sale Line": "parent", "ERP Stock Entry Line": "parent",
             "ERP Stock Count Entry": None, "ERP Stock Count Item": None, "ERP Stock Opening": None}


def left_elsewhere(row, book) -> bool:
    """没挂编码、记着是别的那本的。"""
    there = book_switch.left_with(row[CLAIMED_FROM])[0]
    return not row["express_code"] and bool(there) and there != book


def awaited(company, product) -> bool:
    """有没有收进来、还没提交的票已经认到它（同一批里别的票刚建出的那件，`line_items.settle_new`）：停用了那张票就交不上。"""
    return bool(frappe.get_all("ERP LINE Intake", filters={"company": company, "status": ["in", ["queued", "ready"]], "line_choices": ["like", f'%"{product}"%']}, limit=1))


PARENTS = {"Purchase Line": "Purchase Document", "ERP Sales Document Line": "ERP Sales Document", "ERP Sale Line": "ERP Sale", "ERP Stock Entry Line": "ERP Stock Entry"}
MANY = 200   # 引用它的单多到这个数就不逐张看了，算在用


def used(product, but="") -> bool:
    """有没有单据用着它（``but``：这张单不算）。已作废的不算：它们的流水已经冲平，不再写账，留着它只会让后面同名的票一直记在它身上（12-31）。"""
    for table, column in DOCUMENTS.items():
        rows = frappe.get_all(table, filters={"product": product, **({column: ["!=", but]} if column and but else {})}, fields=["name", *([column] if column else [])], limit=MANY)  # loop-query: 固定的几张表
        parents = {row[column] for row in rows} if column else set()
        if rows and (not column or len(rows) == MANY or frappe.get_all(PARENTS[table], filters={"name": ["in", sorted(parents)], "status": ["!=", "void"]}, limit=1)):  # loop-query: 同上
            return True
    return False


def fixed(product) -> bool:
    return any(frappe.get_all(table, filters={"product": product}, limit=1) for table in ("ERP Serial No", "ERP Sale Line"))  # loop-query: 两张表各取一行


class Receipt:
    """一张单写成的回执里的一行。``product``：单上那件的档名；``name``：账本里那件的名称；``taken``：这张单前面几行刚挂上的 ``{编码: 档名}``。"""

    def __init__(self, company, company_row, book, ledger, code, name, product, *, created, several, document, taken=None):
        self.company, self.company_row, self.book, self.ledger, self.code = company, company_row, book, ledger, code
        self.created, self.several, self.document, self.taken = created, several, document, taken or {}
        self.name = name
        found = {row["name"] for row in equal_rows.rows(PRODUCT, "express_code", code, {master_access.OWNER: company})}
        ids = sorted({product, *found, *self._others(product)} - {None, ""})
        rows = {one: frappe.db.get_value(PRODUCT, one, FACE, as_dict=True, for_update=True) for one in ids}  # loop-query: 同一件的一两条，按档名先后加锁
        self.rows = {key: dict(row) for key, row in rows.items() if row}
        self.product = self.rows.get(product) or {}
        self.holders = sorted((row for key, row in self.rows.items() if key != product and row[master_access.OWNER] == company
                               and text_search.same(row["express_code"], code)), key=lambda row: not row["is_active"])   # 等锁时已让出来的不算
        for row in self.holders:
            row["book"] = self._book_of(row)

    @functools.cached_property
    def data(self) -> dict:
        """写进的那本读回的资料；只有几本账套的才用得上（同一请求里只读一次）。"""
        from pearnly_erp_portal.express import book_match

        return book_match.data_of({"key": self.book}) or {} if self.book and self.several else {}

    @functools.cached_property
    def row(self) -> dict:
        """账本里这个编码那一行；电脑刚建、还没重读回来的，用回执上的名称。"""
        found = {} if self.created else dict(book_codes.stock_rows(self.data).get(self.code) or {})
        return found or {"code": self.code, "name": self.name}

    def _others(self, product) -> list:
        """ERP 里别的可能就是它的那几条：同单前面一行刚定下的、记着在这一本里就是这个编码的、名称相同的。只有一本账套的，编码挂在谁身上就是谁，不用找。"""
        found = [self.taken.get(self.code)]
        if self.book and self.several:
            if not self.created:
                prefix = item_codes.subject("")
                self.told = {key[len(prefix):] for key in choices.locked_values(self.company, "item", self.code, self.book) if key.startswith(prefix)}
            found += [*self.told, *(row["name"] for row in equal_rows.rows(PRODUCT, "product_name", self.row.get("name"), {master_access.OWNER: self.company, "is_active": 1}))]
        return [one for one in found if one and one != product]

    told = frozenset()

    def _it(self, row) -> bool:
        """``row`` 就是账本里那一件：名称（条码）对得上；挂着这一本编码的，库存单位也要一样（同一本里同名、单位不同的是两件）。"""
        if not book_codes.same_item(row["product_name"], row["barcode"], self.row):
            return False
        if row["express_code"] and self._book_of(row) != self.book or left_elsewhere(row, self.book):
            return True
        units = contracts.unit_names(self.data)
        here = str(self.row.get("unit") or "").strip()
        return book_switch.Pool._same_unit(row["base_unit"], units.get(here) or here)

    def local(self) -> bool:
        """单上这件是随单新建、ERP 自己建的，从没当过哪本账里的哪一件；或上一张单已认定它就是这一件、因为别的单还用着没停用（:meth:`apart`）。"""
        return not self.product.get("express_code") and str(self.product.get(CLAIMED_FROM) or "") in ("", book_switch.with_code(self.book, self.code))

    def standing(self) -> dict | None:
        """ERP 里已经代表这一件的那条。"""
        mine = self.taken.get(self.code)
        if mine and mine != self.product["name"]:
            return self.rows.get(mine)
        here = [row for row in self.holders if self.book and row["book"] == self.book]
        if self.created:
            named = [row for row in self.rows.values() if row["name"] != self.product["name"] and row["is_active"] and row[master_access.OWNER] == self.company
                     and row["express_code"] and self._book_of(row) != self.book and self._same(row)]
            return next((row for row in here if self._copy(row)), None) or (named[0] if len(named) == 1 and self.several else None)
        others = [row for row in self.rows.values() if row["name"] != self.product["name"] and row[master_access.OWNER] == self.company and (row["express_code"] or row[CLAIMED_FROM])]
        told = [row for row in others if row["name"] in self.told and not rewritten.suspects([(self.row.get("name"), row["name"])])]   # 早被旧版改写成另一件的不算  # loop-query: 同一件的一两条
        marked = [row for row in others if row["is_active"] and row[CLAIMED_FROM] == book_switch.with_code(self.book, self.code)]
        named = [row for row in others if row["is_active"] and self._it(row)]
        found = [*here, *told, *marked, *(named if len(named) == 1 else ())]
        return next(iter(sorted(found, key=lambda row: not row["is_active"])), None) if self.book else None

    def _copy(self, row) -> bool:
        """同步照电脑刚建的编码另建的那条：在用、同一件，比单上这件后建。"""
        return bool(self.created and row["is_active"] and row["book"] == self.book and self._same(row) and str(row["creation"] or "") > str(self.product["creation"] or ""))

    def _same(self, row) -> bool:
        return book_codes.same_item(row["product_name"], row["barcode"], {"name": self.product["product_name"], "barcode": self.product["barcode"]}) and \
            book_switch.Pool._same_unit(row["base_unit"], self.product["base_unit"])

    def decide(self) -> tuple:
        """``(怎么办, 并进哪一条)``。"""
        mine = next((row for row in self.holders if not self.book and (row["ledger"] or self.ledger) == self.ledger), None)
        if mine:   # MR.ERP 一家公司只有一套：编码挂在谁身上就是谁；写进的是已有的那件，随单新建的本地档并过去
            return (MERGE, mine) if self.local() and not fixed(self.product["name"]) and (not self.created or mine["name"] == self.taken.get(self.code)) else (LEAVE, None)
        keeper = self.standing()
        if keeper and self.taken.get(self.code) == keeper["name"]:
            return (MERGE, keeper) if self.local() and not fixed(self.product["name"]) else (APART, None)
        if self.created:
            if keeper and (keeper.get("book") != self.book or fixed(keeper["name"]) or used(keeper["name"]) and not used(self.product["name"], self.document)) and self.local() and not fixed(self.product["name"]):
                return MERGE, keeper
            if any(row["is_active"] and row["book"] != self.book or fixed(row["name"]) for row in self.holders):  # loop-query: 挂着同一个编码的一两条
                return (APART if self.book else LEAVE), None
            return LINK, None
        if keeper:
            return (MERGE, keeper) if self.local() and not fixed(self.product["name"]) else (APART, None)
        if any(row["is_active"] for row in self.holders):
            return (APART if self.book else LEAVE), None
        return LINK, None

    def _apart(self) -> bool:
        """同一个编码可以是不同的东西：名下不止一本、换过本留下了记号，或占着的是换账本以前那种账本的。"""
        return self.several or any(str(row[CLAIMED_FROM] or "").startswith(book_switch.AWAY) or (row["ledger"] or self.ledger) != self.ledger
                                   for row in self.rows.values())

    def _book_of(self, row) -> str:
        """这个编码是哪一本的：档上记着的；没记的，在用的是现在落着的那本，停用的看哪本里它叫过这个名称（同 `Landing.mark`，先看写进的这本）。"""
        if not self._apart():
            return self.book
        marked = book_switch.left_with(row[CLAIMED_FROM])[0]
        if marked or (row["ledger"] or self.ledger) != self.ledger:
            return marked or book_switch.UNKNOWN
        last = book_switch.last_landed(self.company) or book_switch.UNKNOWN
        if row["is_active"] or not self.book:
            return last
        data = self.data or facts.load(self.book)
        landing = book_switch.Landing(self.company_row, "", self.book, data, last, self.company)
        return self.book if data and landing._explains(data, "products", self.code, row["product_name"]) else next(
            (key for key, found in landing.others() if landing._explains(found, "products", self.code, row["product_name"])), last)

    # ── 照做 ──
    def give_way(self) -> None:
        """挂着这个编码的都让出来、停用，记下是哪一本的。``code_key`` 是「公司 + 编码」的唯一键，跟着清。同步另建的那条的结存当场清掉。"""
        copy = next((row for row in self.holders if self._copy(row)), None)
        for row in self.holders:
            frappe.db.set_value(PRODUCT, row["name"], {"express_code": None, "is_active": 0, CLAIMED_FROM: book_switch.gave_away(row["book"], self.code),  # loop-query: 同一个编码的一两条
                                                       **({"code": None, "code_key": None} if row["code"] == self.code else {})}, update_modified=False)
        if copy:
            from pearnly_erp_portal.products import stock_card

            stock_card.queue_merged(copy["name"], self.product["name"])
            self._settle(copy["name"], self.product["name"])

    def apart(self) -> None:
        """单上这件不挂编码，记着它在写进的那本里的编码：同步时结存只算它没写进账本的单（`masters._uncoded`）。已有记号的不动。"""
        if self.book and not self.product.get(CLAIMED_FROM):
            frappe.db.set_value(PRODUCT, self.product["name"], {master_access.OWNER: self.company, "express_stock": 1,
                                                                CLAIMED_FROM: book_switch.with_code(self.book, self.code)}, update_modified=False)

    def merge(self, keeper, repoint, moves) -> None:
        """单上这件并进 ``keeper``。``repoint(档名)``：把这一行改指过去；``moves``：这张单在单上这件身上记的流水的来源（`ref_type`），没有的不搬。"""
        from pearnly_erp_portal.products import line_memory, stock_card

        own, new = self.product["name"], keeper["name"]
        if not keeper["is_active"]:   # 停用着的又用上了：换本时停用的改记成写进的这本认领的，下一次同步不再停用（同 `masters.claim`）
            mark = str(keeper[CLAIMED_FROM] or "")
            left = mark.startswith(book_switch.AWAY) or not mark and self.several and self.book != book_switch.last_landed(self.company)   # 旧版停用的没有记号
            frappe.db.set_value(PRODUCT, new, {"is_active": 1, **({CLAIMED_FROM: self.book} if left and keeper["express_code"] else {})}, update_modified=False)
        copy = self._copy(keeper) if keeper in self.holders else False
        repoint(new)
        if self.several and keeper["express_code"] != self.code:
            item_codes.written(self.company, new, self.code, self.row.get("name"), self.book)
        waited = used(own, self.document) or awaited(self.company, own)
        if moves:   # 这张单的流水先搬走，本地档留不留都一样：MR.ERP 的本地档没有编码、也没有哪一本的记号，对齐管不到它（12-31）
            self._carry(own, new, moves, landed=copy and waited)
        if waited:   # 别的单还用着：先留着，只算那几张单；它们写成时各自并过来
            self.apart()
            return
        line_memory.moved(self.company, own, new)
        stock_card.queue_merged(own, new)
        frappe.db.set_value(PRODUCT, own, {master_access.OWNER: self.company, "express_stock": 1, "is_active": 0,
                                           CLAIMED_FROM: book_switch.gave_away(self.book, self.code)}, update_modified=False)
        if copy:
            self._settle(own, new)

    def _carry(self, own, new, ref_type, landed=False) -> None:
        """这张单的流水从 ``own`` 搬到 ``new``：各记一笔，来源还是这张单，作废时一起冲回。单位在 ``new`` 上换不出来的不搬，等同步对齐。
        ``landed``：``new`` 是同步照账本建的，结存已含这张单、后面又不当场记平：``new`` 那边同时补一笔同步调整抵掉。"""
        rows = frappe.get_all("ERP Stock Movement", filters={"ref_type": ref_type, "ref_id": self.document, "product": own},  # bounded: 一张单上这一件的几笔
                              fields=["name", "warehouse", "qty", "unit", "qty_base", "unit_cost", "cost_known", "posting_date", "doc_no"], order_by="creation asc", limit_page_length=0)
        if not rows:
            return
        from pearnly_erp_portal.express import masters

        stock, stock_contracts, item = masters.stock, masters.stock_contracts, frappe.get_doc(PRODUCT, new)
        for row in rows:  # series-ok: 一张单上这一件的几笔流水，回执那一个事务
            try:
                _base, factor = stock.resolve_factor(item, row.unit, self.company, day=row.posting_date)
            except frappe.ValidationError:
                frappe.clear_messages()
                continue
            qty = contracts.d(row.qty) * contracts.d(factor)
            moved = abs(qty) if contracts.d(row.qty_base) > 0 else -abs(qty)
            cost = contracts.d(row.unit_cost) * contracts.d(row.qty_base) / moved if row.cost_known and moved > 0 else None
            for product, value, price in (  # series-ok: 同上，搬出、搬入各一笔
                    (own, -contracts.d(row.qty_base), None), (new, moved, cost)):
                key = hashlib.sha1("|".join((row.name, product)).encode()).hexdigest()
                stock.apply_movement(product=product, warehouse=row.warehouse, movement_type=stock_contracts.ADJUST, qty=float(value),  # loop-query: 同上
                                     base_unit_cost=price, posting_date=row.posting_date, ref_type=ref_type, ref_id=self.document, doc_no=row.doc_no,
                                     client_uuid=f"item-merge:{key}", internal=True, allow_inactive=True, company=self.company, system=True)
            if landed:
                masters.adjust(self.company, new, row.warehouse, -moved, f"{masters.SYNC_REASON}:landed:{hashlib.sha1(row.name.encode()).hexdigest()}")  # loop-query: 同上

    def _settle(self, gone, stays) -> None:
        """两条是同一批货：账本里这件是新的，数量就是 ERP 单据记的那些。``stays`` 当场记成这个数，``gone`` 清成 0，不等下一次同步。"""
        from pearnly_erp_portal.express import masters

        held, wanted = {}, {}
        for item in (gone, stays):
            for name in frappe.get_all(masters.stock.BALANCE, filters={"product": item}, pluck="name", limit_page_length=0):  # bounded: 一件物料的几个仓；loop-query: 两件各一次
                row = frappe.db.get_value(masters.stock.BALANCE, name, ["warehouse", "qty_on_hand"], as_dict=True, for_update=True)  # loop-query: 同上
                held[item, row.warehouse] = contracts.d(row.qty_on_hand)
            for row in frappe.get_all(masters.stock.MOVEMENT, filters={"product": item}, fields=["warehouse", "qty_base", "ref_type"], limit_page_length=0):  # bounded: 刚建的那条身上的几笔；loop-query: 同上
                if row.ref_type != masters.SYNC_REASON:
                    wanted[row.warehouse] = wanted.get(row.warehouse, Decimal(0)) + contracts.d(row.qty_base)
        for item, place in sorted({*held, *((stays, place) for place in wanted)}):  # series-ok: 两件物料的几个仓，回执那一个事务
            qty = (wanted.get(place, Decimal(0)) if item == stays else Decimal(0)) - held.get((item, place), Decimal(0))
            if abs(qty) > masters.TOL:
                key = hashlib.sha1("|".join((self.document, item, place)).encode()).hexdigest()
                with masters._whole("ERP Express stock sync failed"):   # 记不上不挡回执，留给下一次同步；流水与结存一起退（D-275）
                    masters.adjust(self.company, item, place, qty, f"{masters.SYNC_REASON}:link:{key}")  # loop-query: 同上


__all__ = ["APART", "LEAVE", "LINK", "MERGE", "Receipt", "fixed", "used"]
