"""单据状态一变，ERP 结存当场跟上，不等下一次读账本（12-30，docs/work/2026-12-30-erp-stock-after-voiding-written-tickets.md）。

对齐（`masters._stock`）让 ERP 结存 = 最近一次读到的账本 + 还没写进账本的变动（`masters._pending`）。单据作废、人标「已手工处理」、结果查明已入账时，
流水动了 M、那一份变动动了 Δ，两者不等，等式就破了，而账本没变，不会有人再排对齐。在同一个事务里补一笔 Δ − M 的同步调整，等式仍成立：不读账本、
不要电脑在线，Express 与 MR.ERP 同一处。之后照常排一次读账本，账本读回后按原来的对齐纠正。

- 不另加锁：补完「流水 − 变动」不变，落库那边算好的差照样对，谁先谁后一样；写结存的锁是 `stock.apply_movement` 里原来那把。
- 作废没做成、人点了重试：账本没变，只是冲销算不算变了，同样当场补。
- 「写成」「作废做成」不在这里：账本自己也变了、还没读回，只排一次读账本（:func:`read_again`）。
- 只补一次：数由单据改前改后的状态算出，已经改过的再来一次就是 0；幂等键见 :func:`_mark`。失败随单据一起回滚。
- 例外：让出编码、停用了的物料（换过账套，D-260）上的单，没写进账本的变动记在哪一条上要看读回的资料，只把它自己身上的补平，另一条等读账本。
- 没接账本、还没对齐过的公司，和账本不管结存的货、仓（没有编码的、不管库存的、服务、账本自己对不上的）不动。
"""
import contextlib
import hashlib
import json
from decimal import Decimal

import frappe

from pearnly_erp_portal.express import contracts

VOID, SETTLED = "void", "settled"
SALE, ENTRY, COUNT = "ERP Sale", "ERP Stock Entry", "ERP Stock Count"


def _state(doctype, name, lock=True) -> dict:
    """这张单此刻的账本栏（调用方已锁着这张单，``lock`` 只是避开事务开头的旧值）；收银小票自己没有，看它进了哪张日汇总（进了的不能作废，这里只会是没进的）。"""
    if doctype == SALE:
        return {}
    from pearnly_erp_portal.express import push

    fields = ["status", "ledger_state", "ledger_reason", "ledger_docnum", "ledger_book",
              *([push.QUEUED_AT] if doctype in push.QUEUED_DOCTYPES else []), *(["ledger_void_state"] if doctype == ENTRY else [])]
    return frappe.db.get_value(doctype, name, fields, as_dict=True, for_update=lock) or {}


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


def _counted(doctype, row, at, since, key) -> tuple:
    """（原单这一行, 它的冲销）算不算进还没写进账本的变动；同 `masters._pending`。"""
    from pearnly_erp_portal.express import masters, push

    late = frappe.utils.get_datetime(at) >= since
    if doctype in (SALE, push.POS_DAY):
        counted = late and not contracts.landed(row.get("ledger_state"), row.get("ledger_reason"), row.get("ledger_docnum"))
        return counted, counted
    queued = row.get(push.QUEUED_AT)
    counted = masters.unwritten_state(row) and bool(late or queued and frappe.utils.get_datetime(queued) >= since)
    return counted, counted or doctype == ENTRY and masters.voiding_here(row, key)


def _governed(company, rows) -> tuple:
    """账本管着结存的那几行（同 `masters._stock` 会对齐的货与仓），与 ``{货: 没写进账本的变动记在哪一条上}``：同码几条的记在用着的、先建的那条；
    让出编码的说不准（要看读回的资料还是不是它），记 ``None``。"""
    from pearnly_erp_portal.express import masters

    products, places = {row.product for row in rows}, {row.warehouse for row in rows}
    diffs = frappe.db.get_value(masters.COMPANY, company, "express_stock_diffs")
    skipped = {row.get("code") for row in json.loads(diffs or "[]")}
    named = {"name": ["in", sorted(products)]}
    kept_ones = masters._kept_products(company)
    mine = {row.name: row.express_code for row in frappe.get_all(masters.PRODUCT, filters={**kept_ones, **named}, fields=["name", "express_code"], limit_page_length=0)  # bounded: 一张单的货
            if row.express_code not in skipped}
    homes = masters._homes(frappe.get_all(masters.PRODUCT, filters={**kept_ones, "express_code": ["in", sorted(set(mine.values()))]},  # bounded: 一张单的货，同码的几条
                                          fields=["name", "express_code", "is_active"], order_by="creation asc, name asc", limit_page_length=0)) if mine else {}
    home = {name: homes.get(code) for name, code in mine.items()}
    for filters, own in ((masters._uncoded(company), True), (masters._given_way(company), False)):
        for name in frappe.get_all(masters.PRODUCT, filters={**filters, **named}, pluck="name", limit_page_length=0):  # bounded: 一张单的货 # loop-query: 固定两种
            home.setdefault(name, name if own else None)
    here = {"company": company, "is_active": 1, "express_code": ["is", "set"], "name": ["in", sorted(places)]}
    held = set(frappe.get_all(masters.WAREHOUSE, filters=here, pluck="name", limit_page_length=0))  # bounded: 一张单的仓
    return [row for row in rows if row.product in home and row.warehouse in held], home


@contextlib.contextmanager
def kept(doctype, name, voided=False):
    """包着「单据状态变了」那一段：里面出错什么都不补。``voided``：这一段连同它前后的冲销是一次 ERP 作废（冲销的数就是原单取反，不管流水先记还是后记）。"""
    company = _company(doctype, name)
    if not company:
        yield
        return
    from pearnly_erp_portal.express import book_switch, masters

    since, before = masters.since_of(company), _state(doctype, name, lock=voided)   # 结果查明的先锁写账件、再锁单据，这里不能抢先锁单据
    yield
    if not since:
        return
    after, key = _state(doctype, name), masters.voiding_book(company, book_switch.last_landed(company))
    was_void = before.get("status") == "void" and not voided and _voided_since(name, since)
    synced = frappe.utils.get_datetime(frappe.db.get_value(masters.COMPANY, company, "express_synced_at"))
    rows, home = _governed(company, _moves(doctype, name))
    changes, elsewhere = {}, False

    def change(product, place, times, qty):
        if times:
            changes[product, place] = changes.get((product, place), Decimal(0)) + times * contracts.d(qty)

    for row in rows:
        (had, had_void), (has, has_void) = (_counted(doctype, state, row.creation, since, key) for state in (before, after))
        owed = has - had + (-has_void if voided else had_void - has_void if was_void else 0)   # 没写进账本的变动 Δ
        moved, place = -1 if voided else 0, home[row.product]                                  # 流水动的 M
        if place == row.product or frappe.utils.get_datetime(row.creation) > synced:   # 还没对齐过的，变动与流水都还在它自己身上
            change(row.product, row.warehouse, owed - moved, row.qty_base)
        else:   # 上次对齐已把它清成 0、变动记在同码的那一条上
            change(row.product, row.warehouse, -moved, row.qty_base)
            if place:
                change(place, row.warehouse, owed, row.qty_base)
        elsewhere = elsewhere or place != row.product
    for (product, warehouse), qty in sorted(changes.items()):   # 货按同一个次序上锁（同 `stock.lock_products`）
        if qty:
            masters.adjust(company, product, warehouse, qty, _mark(doctype, name, product, warehouse, voided))  # loop-query: 一张单的货 × 仓，同逐行冲销
    turned = voided or any(before.get(field) != after.get(field) for field in ("ledger_state", "ledger_reason", "ledger_void_state"))
    if changes or elsewhere or turned and contracts.landed(after.get("ledger_state"), after.get("ledger_reason"), after.get("ledger_docnum")):
        read_again(company)


def _mark(doctype, name, product, warehouse, voided) -> str:
    """幂等键。一张单只作废一次；别的变化可以再来（答没有入账 → 重推又不明 → 答已入账），带上这是第几次。同一次整笔重来，前面那次已回滚，数出来还是它。"""
    from pearnly_erp_portal.express import masters

    digest = hashlib.sha1("|".join((doctype, name, product, warehouse)).encode()).hexdigest()
    mark = f"{masters.SYNC_REASON}:{VOID if voided else SETTLED}:{digest}"
    if voided:
        return mark
    return f"{mark}:{len(frappe.get_all(masters.stock.MOVEMENT, filters={'client_uuid': ['like', mark + ':%']}, pluck='name', limit_page_length=0)) + 1}"  # bounded: 这张单这件货补过几次


def read_again(company) -> None:
    """排一次读账本（和调用方同一次提交）：Express 每分钟那一轮发起；MR.ERP 只用热着的会话，同写单后那次。"""
    from pearnly_erp_portal.express import masters, push

    if push.linked_at(company):
        masters.queue(company)
    elif company:
        from pearnly_erp_portal.mrerp import masters as mrerp_masters

        mrerp_masters.after_write(company)


__all__ = ["kept", "read_again"]
