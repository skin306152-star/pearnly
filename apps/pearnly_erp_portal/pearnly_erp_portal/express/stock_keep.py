"""单据状态一变，ERP 结存当场跟上，不等下一次读账本（12-30，docs/work/2026-12-30-erp-stock-after-voiding-written-tickets.md）。

对齐（`masters._stock`）让 ERP 结存 = 最近一次读到的账本 + 还没写进账本的变动（`masters._pending`）。单据作废、人标「已手工处理」、结果查明已入账时，
流水动了 M、那一份变动动了 Δ，两者不等，等式就破了，而账本没变，不会有人再排对齐。在同一个事务里补一笔 Δ − M 的同步调整，等式仍成立：不读账本、
不要电脑在线，Express 与 MR.ERP 同一处。之后照常排一次读账本，账本读回后按原来的对齐纠正。

- 不另加锁：补完「流水 − 变动」不变，落库那边算好的差照样对，谁先谁后一样；写结存的锁是 `stock.apply_movement` 里原来那把。
- 作废没做成、人点了重试：账本没变，只是冲销算不算变了，同样当场补。
- 「写成」「作废做成」不在这里：账本自己也变了、还没读回，只排一次读账本（:func:`read_again`）。
- 只补一次：数由单据改前改后的状态算出，已经改过的再来一次就是 0；幂等键见 :func:`_mark`。失败随单据一起回滚。
- 上次对齐怎么算的（哪本、从哪一刻起、哪些货与仓没动或清成 0）看对齐时记下的（`own_book.note`），不靠此刻的名单推断。
- 单据要写进哪本在提交、准备时定下来或改掉（:func:`booked`）：写进别的那本的不算进现用账套的结存（`own_book`，D-277），同样当场补。
- 让出编码、停用了的物料（换过账套，D-260）上的单，变动记在哪一条上看存着的那份读回资料（同对齐）；资料不在的才只补它自己身上的，另一条等读账本。
- 没接账本、还没对齐过的公司，和账本不管结存的货、仓（没有编码的、不管库存的、服务、账本自己对不上的）不动。
"""
import contextlib
import hashlib
import json
from decimal import Decimal

import frappe

from pearnly_erp_portal.express import contracts, own_book

VOID, SETTLED = "void", "settled"
SALE, ENTRY, COUNT = "ERP Sale", "ERP Stock Entry", "ERP Stock Count"


def _state(doctype, name) -> dict:
    """这张单此刻的账本栏与单据日期（加锁读：避开事务开头的旧值）；收银小票自己没有账本栏，看它进了哪张日汇总（进了的不能作废，这里只会是没进的）。"""
    if doctype == SALE:
        return {"sold_at": frappe.db.get_value(SALE, name, "sold_at")}
    from pearnly_erp_portal.express import push

    fields = ["status", "ledger_state", "ledger_reason", "ledger_docnum", "ledger_book", own_book.DATES[doctype],
              *([push.QUEUED_AT] if doctype in push.QUEUED_DOCTYPES else []), *(["ledger_void_state"] if doctype == ENTRY else [])]
    return frappe.db.get_value(doctype, name, fields, as_dict=True, for_update=True) or {}


def _moves(doctype, name) -> list:
    """这张单自己的库存流水（不含冲销）。"""
    from pearnly_erp_portal.express import masters, pos_day, push

    if doctype == push.POS_DAY:
        names = frappe.get_all(SALE, filters={"express_summary": name}, fields=["name"], limit_page_length=0)  # bounded: 一天的小票
        refs, ids = masters.SALE_REFS, [row.name for row in names]
    elif doctype == COUNT:
        refs = (masters.COUNT_REF,)
        ids = frappe.get_all(ENTRY, filters={"ref_type": masters.COUNT_REF, "ref_id": name}, pluck="name", limit_page_length=0)  # bounded: 一份盘点的单
    else:
        refs, ids = {SALE: masters.SALE_REFS, ENTRY: ("stock_entry", masters.COUNT_REF), push.PURCHASE: ("purchase",),
                     push.SALES: (push.SALES,)}[doctype], [name]
    if not ids:
        return []
    return frappe.get_all(masters.stock.MOVEMENT, filters=[["ref_type", "in", refs], ["ref_id", "in", ids]],  # bounded: 一张单的流水
                          fields=["product", "warehouse", "qty_base", "creation"], limit_page_length=0)


def _voided_since(name, since) -> bool:
    """它的冲销是接上之后记的（更早的不算进变动，同 `masters._pending`）。"""
    from pearnly_erp_portal.express import masters

    at = frappe.db.get_value(masters.stock.MOVEMENT, {"ref_type": masters.VOID_REF, "ref_id": name}, "creation")
    return bool(at) and frappe.utils.get_datetime(at) >= since


def _company(doctype, name):
    """这张单的公司；没对齐过账本的公司回 ``None``（什么都不补）。采购 / 销售 / 日汇总记在单上，其余按单头仓库。"""
    if doctype in (ENTRY, COUNT, SALE):
        warehouse = frappe.db.get_value(doctype, name, "warehouse")
        company = frappe.db.get_value("ERP Warehouse", warehouse, "company") if warehouse else None
    else:
        company = frappe.db.get_value(doctype, name, "company")
    return company if company and frappe.db.get_value("ERP Company", company, "express_synced_at") else None


def _counted(doctype, row, at, since, key, own) -> tuple:
    """（原单这一行, 它的冲销）算不算进还没写进账本的变动；同 `masters._pending`。"""
    from pearnly_erp_portal.express import masters, push

    late = frappe.utils.get_datetime(at) >= since
    if doctype in (SALE, push.POS_DAY):
        if doctype == SALE:   # 补记的旧小票：卖出的时刻早于接上的不算
            late = late and bool(row.get("sold_at")) and frappe.utils.get_datetime(row["sold_at"]) >= since
        counted = late and not contracts.landed(row.get("ledger_state"), row.get("ledger_reason"), row.get("ledger_docnum")) and not own.other(doctype, row)
        return counted, counted
    queued = row.get(push.QUEUED_AT)
    counted = masters.unwritten_state(row) and bool(late or queued and frappe.utils.get_datetime(queued) >= since) and not own.other(doctype, row)
    return counted, counted or doctype == ENTRY and masters.voiding_here(row, key)


def _hanging(doctype, row, own) -> bool:
    """作废前不算没写进账本的单，流水又是上次对齐之后才记的：它是不是一直挂在 ERP 结存里、没有人清过。没排过写账的、接上以前的是；写成过的（账本里有）、
    要写进别的那本的（排上时已经去掉，:func:`booked`）不是。"""
    if not row.get("ledger_state"):   # 收银小票自己没有这一栏
        return True
    return not contracts.landed(row.get("ledger_state"), row.get("ledger_reason"), row.get("ledger_docnum")) and not own.other(doctype, row)


class _Aligned:
    """上次对齐结存时的样子（`own_book.note`）：现用哪本、从哪一刻起算、账本自己对不上没动的编码、清成 0 的停用仓。旧版对齐的没记，看公司上记的。"""

    def __init__(self, company):
        from pearnly_erp_portal.express import masters, push

        found, express = own_book.noted(company), push.linked_at(company) is not None
        row = frappe.db.get_value(masters.COMPANY, company, ["express_synced_at", "express_stock_diffs"], as_dict=True) or {}
        same = found.get("ledger") == (own_book.EXPRESS if express else own_book.MRERP)   # 换了一种账本、还没落过：分不出哪本
        self.own = own_book.OwnBook(found.get("book") if same else "", express, found.get("start") if same else "", moved=found.get("moved"))
        self.at = frappe.utils.get_datetime(found.get("at") or row.get("express_synced_at"))
        if found and found.get("skipped") is None:   # 太多，没逐个记（`own_book.MANY`）
            from pearnly_erp_portal.express import facts

            data = facts.load(self.own.key) if self.own.key and express else None
            self.skipped = set(masters.stock_differences((data or {}).get("products"), (data or {}).get("stock")))
        else:
            self.skipped = set(found["skipped"]) if found else {item.get("code") for item in json.loads(row.get("express_stock_diffs") or "[]")}
        self.left = set(found.get("left") or ())


def _governed(company, rows, aligned) -> tuple:
    """账本管着结存的那几行（同 `masters._stock` 会对齐的货与仓），与 ``{货: 没写进账本的变动记在哪一条上}``：同码几条的记在用着的、先建的那条；
    让出编码的看存着的读回资料还是不是它（同 `masters._stock`），不是的记空串（哪一条都不算），资料不在记 ``None``。"""
    from pearnly_erp_portal.express import masters

    products, places = {row.product for row in rows}, {row.warehouse for row in rows}
    named = {"name": ["in", sorted(products)]}
    kept_ones = masters._kept_products(company)
    mine = {row.name: row.express_code for row in frappe.get_all(masters.PRODUCT, filters={**kept_ones, **named}, fields=["name", "express_code"], limit_page_length=0)  # bounded: 一张单的货
            if row.express_code not in aligned.skipped}
    homes = masters._homes(frappe.get_all(masters.PRODUCT, filters={**kept_ones, "express_code": ["in", sorted(set(mine.values()))]},  # bounded: 一张单的货，同码的几条
                                          fields=["name", "express_code", "is_active"], order_by="creation asc, name asc", limit_page_length=0)) if mine else {}
    home = {name: homes.get(code) for name, code in mine.items()}
    for name in frappe.get_all(masters.PRODUCT, filters={**masters._uncoded(company), **named}, pluck="name", limit_page_length=0):  # bounded: 一张单的货
        home.setdefault(name, name)
    for row in frappe.get_all(masters.PRODUCT, filters={**masters._given_way(company), **named}, fields=list(masters.GIVEN_WAY_FIELDS), limit_page_length=0):  # bounded: 一张单的货
        home.setdefault(row.name, _given_way_home(row, aligned, kept_ones))  # loop-query: 只有让出编码的那几件，一张单上一般没有
    here = {"company": company, "is_active": 1, "express_code": ["is", "set"], "name": ["in", sorted(places)]}
    held = set(frappe.get_all(masters.WAREHOUSE, filters=here, pluck="name", limit_page_length=0)) | aligned.left  # bounded: 一张单的仓
    return [row for row in rows if row.product in home and row.warehouse in held], home


def _given_way_home(row, aligned, kept_ones):
    """让出编码而停用的这件（``row``）身上、要写进现用这本的单记在哪一条上：它以前在这本里的编码此刻还是它的，记在用着这个编码的那条；不是的哪一条都不算（空串）。
    看的是存着的那份读回资料，不等电脑再读；没有这份资料回 ``None``。"""
    from pearnly_erp_portal.express import book_switch, facts, masters

    key, (there, code) = aligned.own.key, book_switch.left_with(row.get(masters.CLAIMED_FROM))
    if not key or there != key or not code or code in aligned.skipped:   # 账本自己对不上的，对齐也不动它
        return ""
    data = facts.load(key)
    if data is None:
        return None
    if not book_switch.Landing(book_key=key, data=data).still(code, row.get("product_name"), row.get("barcode"), row.get("base_unit")):
        return ""
    found = {**kept_ones, "express_code": code}
    rows = frappe.get_all(masters.PRODUCT, filters=found, fields=["name", "express_code", "is_active"], order_by="creation asc, name asc", limit_page_length=0)  # bounded: 同一个编码的几条 # loop-query: 同上
    return masters._homes(rows).get(code) or ""


def booked(doctype, name, values, new=False):
    """包着「记下这张单写进哪本」的那一段（``values``：正要写上去的账本栏）：算不算现用账套的变了，结存当场跟着变；没变的什么都不做。
    ``new``：这张单这一刻才排上写账。刚提交的，流水还没对齐过，要写进别的那本就当场去掉；早就过账、对齐时已清掉的（建单时没排上、代录后来才排），
    要写进现用这本就当场加回来。"""
    company = _company(doctype, name)
    if not company:
        return contextlib.nullcontext()
    aligned = _Aligned(company)
    row = frappe.db.get_value(doctype, name, ["creation", "ledger_book", own_book.DATES[doctype]], as_dict=True, for_update=True) or {}   # 调用方已锁着这张单；只是避开事务开头的旧值
    now = aligned.own.other(doctype, {**row, **values})
    changed = now or frappe.utils.get_datetime(row.get("creation")) <= aligned.at if new else now != aligned.own.other(doctype, row)
    return kept(doctype, name, booking=True, new=new) if changed else contextlib.nullcontext()


@contextlib.contextmanager
def kept(doctype, name, voided=False, booking=False, new=False):
    """包着「单据状态变了」那一段：里面出错什么都不补。``voided``：这一段连同它前后的冲销是一次 ERP 作废（冲销的数就是原单取反，不管流水先记还是后记）。
    ``booking`` / ``new``：见 :func:`booked`。改前的状态加锁读：两路先后改同一张单，后到的要看到前一路改完的样子，不然补两次。
    所以要先锁写账件再锁单据的（`push.resolve_unknown`），进来之前先把那件锁上。"""
    company = _company(doctype, name)
    if not company:
        yield
        return
    from pearnly_erp_portal.express import book_switch, masters

    since, before = masters.since_of(company), _state(doctype, name)
    yield
    if not since:
        return
    after, key = _state(doctype, name), masters.voiding_book(company, book_switch.last_landed(company))
    was_void = before.get("status") == "void" and not voided and _voided_since(name, since)
    aligned = _Aligned(company)
    own = aligned.own
    rows, home = _governed(company, _moves(doctype, name), aligned)
    changes, elsewhere = {}, False

    def change(product, place, times, qty):
        if times:
            changes[product, place] = changes.get((product, place), Decimal(0)) + times * contracts.d(qty)

    for row in rows:
        at = frappe.utils.get_datetime(row.creation)
        fresh = at > aligned.at   # 上次对齐之后才记的流水
        # 刚从别种账本换回 Express、还没落过：接上以后写成的就在要落的那本里，更早的不在现在的结存里
        here = "" if key == book_switch.UNKNOWN and at >= since else key
        (had, had_void), (has, has_void) = (_counted(doctype, state, at, since, here, own) if row.warehouse not in aligned.left else (False, False) for state in (before, after))
        owed = has - had + (-has_void if voided else had_void - has_void if was_void else 0)   # 没写进账本的变动 Δ
        if voided:   # 流水动的 M：一直挂着没人清过的，冲销正好把它去掉，不用补
            moved = 0 if fresh and not had and _hanging(doctype, before, own) else -1
        else:
            moved = int(new and fresh)
        place = home[row.product]
        if place == row.product or fresh:   # 还没对齐过的，变动与流水都还在它自己身上
            change(row.product, row.warehouse, owed - moved, row.qty_base)
        else:   # 上次对齐已把它清成 0、变动记在同码的那一条上
            change(row.product, row.warehouse, -moved, row.qty_base)
            if place:
                change(place, row.warehouse, owed, row.qty_base)
        elsewhere = elsewhere or place is None
    for (product, warehouse), qty in sorted(changes.items()):   # 货按同一个次序上锁（同 `stock.lock_products`）
        if qty:
            masters.adjust(company, product, warehouse, qty, _mark(doctype, name, product, warehouse, voided))  # loop-query: 一张单的货 × 仓，同逐行冲销
    if booking:   # 只是换了写进哪本，账本没变，也没有别的要纠正
        if elsewhere:
            read_again(company)
        return
    turned = voided or any(before.get(field) != after.get(field) for field in ("ledger_state", "ledger_reason", "ledger_void_state"))
    if changes or elsewhere or turned and contracts.landed(after.get("ledger_state"), after.get("ledger_reason"), after.get("ledger_docnum")):
        read_again(company)


def _mark(doctype, name, product, warehouse, voided) -> str:
    """幂等键。一张单只作废一次；别的变化可以再来（答没有入账 → 重推又不明 → 答已入账），各记各的：补多少由锁着单据读到的改前改后算出，
    同一次整笔重来时前面那次已回滚，没变的再来一次就是 0。"""
    from pearnly_erp_portal.express import masters

    digest = hashlib.sha1("|".join((doctype, name, product, warehouse)).encode()).hexdigest()
    return f"{masters.SYNC_REASON}:{VOID}:{digest}" if voided else f"{masters.SYNC_REASON}:{SETTLED}:{digest}:{frappe.generate_hash(length=10)}"


def read_again(company) -> None:
    """排一次读账本（和调用方同一次提交）：Express 每分钟那一轮发起；MR.ERP 只用热着的会话，同写单后那次。"""
    from pearnly_erp_portal.express import masters, push

    if push.linked_at(company):
        masters.queue(company)
    elif company:
        from pearnly_erp_portal.mrerp import masters as mrerp_masters

        mrerp_masters.after_write(company, inside=True)


__all__ = ["booked", "kept", "read_again"]
