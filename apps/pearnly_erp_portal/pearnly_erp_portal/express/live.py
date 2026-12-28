"""账本变化即时同步：ERP 一侧（评估与主会话审定 docs/work/2026-11-22-ledger-instant-sync.md）。

- **CC 桌面版报变化**（共用通道心跳的 ``ledger_changes``，`pearnly_core.cc_desktop.machine`）→ :func:`ledger_changed`：按账套找
  现用它的公司，主档 / 结存类变了就当场发起读取（`masters.kick`，不等 10 分钟看标记那轮），应收变了且这本账套在用收款就整本
  刷新未收清发票（`collection.snapshot.request`）。只排读取，不在心跳里读、不等电脑。
- **要电脑盯哪几本** → :func:`watch_books`：已接 Express 的公司（启用）的现用账套，加上读过的（存着账套资料）；只回这台电脑
  够得到的，心跳回复带给它。读过、非现用的那几本变了只重读存资料（`masters.refresh` / `masters.store`），不落 ERP 主档。
- **用时再核一次**（不阻塞）→ :func:`touch`：选择框搜主档、打开主档列表时（主档的权限查询 `masters.access.master_query`，按当前
  公司），同一家公司 :data:`TOUCH_GAP` 秒内只一次，排后台任务 :func:`check`：Express 公司请电脑看一眼标记（`masters.check_soon`），
  MR.ERP 公司在会话还热时探测一次列表（`mrerp.masters.probe_soon`）；变了就排读，读完落库后原生 ``list_update`` 让打开的列表刷新。
  写单前的核对仍按现有写前检查（不在这里放宽）。

10 分钟看标记、每小时整读照旧兜底（旧版 CC 桌面版、监视失效、文件开着原地改要等 Express 关表）。
"""
import frappe

from pearnly_core.ledger_sync import contracts as ledger

# 同步与账套挑选只在用到时载入：:func:`touch` 挂在主档的权限查询上（每次列表 / 选择框都调），只读一次缓存
COMPANY = "ERP Company"
TOUCH_KEY = "erp-ledger-touch:"
TOUCH_GAP = 120  # 秒：同一家公司用时再核的最小间隔


def _linked_rows():
    """接了 Express、启用的公司（不含接 MR.ERP 的）。"""
    from pearnly_erp_portal.express import masters

    return [row for row in masters.linked_companies() if not frappe.db.get_value(COMPANY, row.name, "mrerp_enabled")]  # loop-query: 每家公司一个值（只在算要盯的账套、5 分钟缓存一次）


def _current(row):
    from frappe.utils import nowdate

    from pearnly_erp_portal.express import target

    if target.masters_choice(row, nowdate()):
        return None  # 同期几份没选过：主档同步停着等人选，不盯
    return target.current(row, nowdate())


def watch_books(device) -> list:
    """这台电脑要盯着的账套键：已接公司的现用账套（同期几份没选过的不盯），加上「读过、且仍有电脑报着」的账套。

    后一类的范围（12-18 主会话审定，不设时限）：ERP 存着它的账套资料（`facts`，写账时选过的另一本、往年账套）—— 写账准备直接拿这份
    资料定对方档、存货、6 个默认科目，资料旧了会照旧值写；只是不落 ERP 主档，没有别的路刷新它（非现用账套没有自动同步）。
    「仍有电脑报着」= 这台电脑这次上报的名单里有它（:func:`books.readable`，共用层再按同一份名单过滤）：没有电脑报着的盯不了、也写不了。
    不按多久没用设上限：账套资料本来就按读过的账套一份，盯它的代价只是 CC 桌面版多挂一个目录句柄（每个数据根一个，不按本数）、
    变了时多读一次那本的主档。"""
    from pearnly_core.cc_desktop import books

    from pearnly_erp_portal.express import facts

    keys = set()
    for row in _linked_rows():
        book = _current(row)  # loop-query: 每家公司一次（5 分钟缓存一次）
        if book:
            keys.add(book["key"])
    keys.update(key for key in books.readable(device) if facts.exists(key))
    return sorted(keys)


def _companies_of(book_key) -> list:
    """现用这本账套的公司：按账套上的税号 + 分店先缩到几家，再核现用的是不是这本。"""
    from pearnly_erp_portal.express import contracts

    row = frappe.db.get_value("Pearnly CC Book", {"book_key": book_key}, ["tax_id", "branch"], as_dict=True)
    if not row or not contracts.tax13(row.tax_id):
        return []
    found = []
    for company in frappe.get_all(COMPANY, filters={"tax_id": row.tax_id, "is_active": 1},  # bounded: 同一税号的几家（分店）
                                  fields=["name", "tax_id", "branch", "mrerp_enabled"]):
        if company.mrerp_enabled:
            continue
        book = _current(company)  # loop-query: 同一税号的几家
        if book and book["key"] == book_key:
            found.append((company, book))
    return found


def ledger_changed(device, changes) -> None:
    """CC 桌面版报 ``{book_key: {类别}}``：主档 / 结存类 → `masters.kick`；应收 → 在用收款的账套整本刷新。"""
    from pearnly_erp_portal.express import facts, masters, push

    # 有界：一拍心跳只含这台电脑够得到的账套（`ledger_sync.contracts.express_changes` 按已报账套过滤），每本只到同税号的几家
    for book_key, kinds in (changes or {}).items():
        using = _companies_of(book_key)  # loop-query: 每本账套一次，只限这台电脑够得到、这拍报了变化的几本
        if not using and kinds & ledger.MASTER_KINDS and facts.exists(book_key):
            masters.refresh(book_key)  # loop-query: 读过、非现用的那几本，每本一次排读（只存资料）
            continue
        for company, book in using:
            if not push.linked(company.name):  # loop-query: 同税号的几家
                continue
            if kinds & ledger.MASTER_KINDS:
                masters.kick(company.name)  # loop-query: 同税号的几家，每家一次排读
            if ledger.RECEIVABLE in kinds:
                _receivables(company.name, book)  # loop-query: 同税号的几家，在用收款的才发


def request_done(kind, book_key) -> None:
    """电脑刚交完一件按需请求（共用层 `requests.complete`，同一事务）：整套主档读好了，就给现用这本、正在读的公司当场排落库
    （`masters.enqueue`，提交后入队、按任务号去重，与每分钟 `masters.advance` 排的是同一件），不等下一分钟那一轮（12-15 账套盯守）。
    读过、不是哪家现用的那本（:func:`watch_books` 后一类，`masters.refresh` 请的）排 `masters.store` 只存成账套资料。
    别的种类不管（收款快照、看标记照旧由每分钟推进接手）。"""
    from pearnly_erp_portal.express import contracts, facts, masters

    if kind != contracts.MASTERS_KIND or not book_key:
        return
    using = _companies_of(book_key)
    for company, _book in using:  # loop-query: 同税号的几家
        if frappe.db.get_value(COMPANY, company.name, "express_sync_state") == masters.READING:  # loop-query: 同税号的几家
            masters.enqueue(company.name, wait=0)
    if not using and facts.exists(book_key):
        # 读过、非现用的那本（:func:`watch_books` 后一类）：存成账套资料，不落 ERP 主档
        from pearnly_core.transaction import queue

        queue.enqueue_latest("pearnly_erp_portal.express.masters.store", queue=masters.lane(), timeout=300,
                             enqueue_after_commit=True, job_id=masters._job_id("store", book_key), book_key=book_key)


def _receivables(company, book) -> None:
    from pearnly_erp_portal.collection import snapshot

    if snapshot.in_use(book["key"]):
        snapshot.request(company, book, waited=False)


def touch(company) -> None:
    """用时再核一次（不阻塞）：同一家公司 :data:`TOUCH_GAP` 秒内只排一次后台 :func:`check`。只读一次缓存，不写库
    （可能在 GET 请求里，GET 不提交）。出错不影响调用方的查询。"""
    if not company:
        return
    try:
        if frappe.cache.get_value(TOUCH_KEY + company):
            return
        frappe.cache.set_value(TOUCH_KEY + company, 1, expires_in_sec=TOUCH_GAP)
        from pearnly_core.transaction import queue
        from pearnly_erp_portal.express import masters

        # 去重撞上刚过期的旧任务补排（11-28 生产 Error Log，12-03 起共用 `transaction.queue`）；`check` 只是请电脑看一眼标记，重复一次无害
        queue.enqueue_once("pearnly_erp_portal.express.live.check", queue=masters.lane(), timeout=300,
                           job_id=f"erp-ledger-touch:{frappe.local.site}:{company}", company=company)
    except Exception:  # noqa: BLE001 — 只是顺手核一次
        frappe.log_error(title="ERP ledger check-at-use not queued")


def check(company) -> None:
    """（后台任务）用时再核：Express 公司请电脑看标记，MR.ERP 公司在会话还热时探测列表。"""
    if frappe.db.get_value(COMPANY, company, "mrerp_enabled"):
        from pearnly_erp_portal.mrerp import masters as mrerp_masters

        mrerp_masters.probe_soon(company)
    else:
        from pearnly_erp_portal.express import masters

        masters.check_soon(company)
    frappe.db.commit()


__all__ = ["check", "ledger_changed", "request_done", "touch", "watch_books"]
