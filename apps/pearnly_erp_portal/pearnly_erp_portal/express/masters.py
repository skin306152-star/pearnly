"""Express 主档与库存回读进 ERP（ERP 当前台、Express 当账本，2026-10-22；10-23 起 CC 桌面版直连 ERP，ADR-025）。

经共用机器通道请办公室电脑读这家公司现用账套的整套主档与各仓结存（按需请求 ``express_masters``，账套的公共资料：够得到它的
电脑谁先来谁读），读好后在 ERP 里自动建档 / 更新：客户、供应商、商品（库存单位、售卖 / 进货单位、售价）、仓库（挂在这家公司下）；
整份另存一份（`facts`）给准备写账载荷用。主档以 Express 为准：

- 按「这家公司 + Express 编码」认档（``express_company`` + ``express_code``）：换了年度账套编码不变，不会重建一份；
  一个 ERP 租户挂几家公司，各自的档互不相认。档上的 ``express_book`` 只在新建时记一次来自哪份账套，**不参与比对、之后不改**
  （11-13 生产 testerp CO-00146：现用账套从「T.8 …」换成「9.…」，一万多条客户全部按「有变化」逐条重写、各多一条修改记录；
  公司上的 ``express_book`` 照旧记现用账套）。
- 新建的行批量写（`bulk`：预留编号段 + 多行 INSERT，字段与逐条保存一样），改动的行逐条保存。
- ERP 里没编码的同编码 / 同税号加分店 / 同名的档，第一次同步时认领过来，不另建一份。
- Express 里没有了的档（这家公司的）在 ERP 里停用；又出现了就启用。
- Express 里有的字段完全照 Express 写（空也写），在 ERP 里不能改（`locks`）；ERP 自有字段（图片、分类等）不动。
库存对齐成「Express 结存 + 接上之后开始、还没写进 Express 的 ERP 单的变动」（:func:`_pending`），差额记一笔调整流水（来源 ``express_sync``）。

自动同步（下面除手动以外的触发）只把公司记成「排队中」（:func:`queue`），每分钟 :func:`advance` 按顺序发起读取（同时最多
:data:`OPEN_READS` 家）、读好了才排后台任务落库，后台进程不空等电脑（生产 ERP 只有一个后台进程，写单任务也在里面）。
触发：Express 主档有改动（:func:`check_marks` 每 10 分钟请电脑看一眼现用账套主档几张表的大小与修改时间，标记和上次落库时
不同、或现用账套换了（新年度）才排整套同步）、每小时兜底一次（:func:`sync_all`：没有标记的旧版 CC 桌面版、一天没同步过的）、
ERP 单写进 Express 后一次（`push.job_changed`）、管理员在公司页手动一次（`api` →
:func:`start`）、准备写账时这份账套还没读过一次（:func:`ensure`）。**落库一律在后台任务里做**（10-23 生产：手动同步在网页请求
里落一份约 1 MB 的账套超过 120 秒被杀、整笔回滚）：电脑读一本账套一般十几秒，任务里等它读完（:data:`JOB_WAIT`），再落库
（上限 :data:`LAND_LIMIT`）。落库先一次取出现有档的比对字段，只对有变化的行读出保存，每 :data:`COMMIT_EVERY` 条提交一次。
每次同步的结果记在公司上（``express_sync_state`` / ``express_sync_note``，公司页显示），失败另记 Error Log；手动发起的做完
推给发起人（:data:`EVENT`）。电脑离线 / 还没读完：这次什么都不改，下次再来。
"""
import contextlib
from datetime import timedelta
from decimal import Decimal
import gzip
import json
import time

import frappe
from frappe import _
from frappe.utils import now_datetime, nowdate

from pearnly_core.cc_desktop import jobs, requests
from pearnly_core.desk import equal_rows
from pearnly_core.express_rules.push import choices as choice_rules
from pearnly_core.ledger_sync import emptied_masters

from pearnly_erp_portal.express import book_codes, book_records, book_switch, bulk, contracts, facts, own_book, push, target
from pearnly_erp_portal.inventory import contracts as stock_contracts
from pearnly_erp_portal.inventory import stock
from pearnly_erp_portal.products import ticket_units

COMPANY = "ERP Company"
CUSTOMER = "ERP Customer"
SUPPLIER = "ERP Supplier"
PRODUCT = "ERP Product"
WAREHOUSE = "ERP Warehouse"
SYNC_REASON = "express_sync"
KIND = contracts.MASTERS_KIND
MARK_KIND = "express_marks"  # CC 桌面版 1.12.0 起：只看主档几张表的文件属性，回变化标记
STALE_AFTER = 24 * 3600      # 每小时兜底：超过这么久没同步的照样整套读一次
TOL = Decimal("0.000001")
JOB_WAIT = 180      # 后台同步等电脑读完的上限（秒）
LAND_LIMIT = 3600   # 落库的上限（秒）：大账套首次落库的实测见 docs/work/2026-10-23-erp-express-sync-background.md
# 档上的只读来源 ``ledger``（公司接入第 3 批）：主档来自哪种账本，存小写码，与单据上的 ``ledger_target`` 同一套值
# （`contracts.LEDGER_EXPRESS` / `mrerp.contracts.LEDGER_MRERP`，主会话 11-14 定），界面显示走翻译；商品的来由 ``origin`` 跟着它
EXPRESS, MRERP = contracts.LEDGER_EXPRESS, "mrerp"
LEDGERS = (EXPRESS, MRERP)
ORIGINS = {EXPRESS: "express", MRERP: "mrerp"}
ROW_POINT = "erp_masters_row"  # 每条记录一个回滚点（:func:`_whole`）
COMMIT_EVERY = 500  # 落库每改这么多条提交一次（任务中途出错，已落的不丢；再同步一次幂等补齐）
# 新建仓、库存对齐流水都要从全站共用的编号计数器取号（`format:XXX-{#####}` 共用 `tabSeries` 里 '' 那一行，`bulk.SERIES_KEY`），
# 这一行的锁到提交才放。以前一路到 `apply()` 末尾才提交，大账套首次同步时全站建单等满 50 秒报 1205（12-02 生产 CO-198854 引导调拨；
# 评估 docs/work/2026-12-02-series-lock-评估.md）。现在按段提交（`pearnly_core.transaction.segments`：满条数或拿锁满 0.5 秒先到为准）
STOCK_ROUNDS = 3  # 一笔调整撞上别处同时改这件货，最多记几次
STOCK_COMMIT_EVERY = 200  # 库存对齐一段最多这么多笔（同评估第 16.2 节）
POLL_EVERY = 8
EVENT = "pearnly_erp_express_sync"  # 手动同步做完推给发起人：{company, state, note}
NOTIFY_KEY = "erp-express-sync-notify:"  # 缓存：哪几个人在等这家公司的同步结果
# 人点「同步 Express」请的那一次读回来时照落空表（平时「有 → 空」说不准的先沿用上次，:func:`_hold_emptied`）：按账套记到读回为止，
# 最长这么久（同 Cowork `connections.account_masters` 的「重新读取」，用户 12-22「都按建议」）
MANUAL_KEY, MANUAL_TTL = "erp-express-manual-read:", 1800
OFFLINE_CHECK_KEY = "erp-express-offline-check"
CHECKING_KEY = "erp-express-checking"  # 用时再核发出去、等每分钟 :func:`advance` 比的公司（:func:`check_soon`）
DIRTY_KEY = "erp-express-dirty:"       # 在读 / 在落库时又报变了：落完再排一轮（:func:`kick`）
REFRESH_DIRTY_KEY = "erp-express-refresh-dirty:"  # 非现用账套在读时又报变了：存完再读一轮（:func:`refresh`，按账套键）
OFFLINE_CHECK_EVERY = 240  # 秒
# 记在公司上的同步状态（公司页显示）
QUEUED, READING, SYNCING, READY, FAILED = "queued", "reading", "syncing", "ready", "failed"
OFFLINE, OUTDATED = "offline", "outdated"
# 主档同步、落库、按账套建公司走自己的队列（公司接入重做第 1 批，11-14）：生产 `erp-masters-worker` 只听它，大账套落库不再
# 和写账、LINE 回复挤在 `erp-worker` 一个进程里（11-13 testerp：CO-00146 落库期间 default 队列 66 个任务在等）。队列由
# `scripts/production/configure-erp-runtime.py` 登记（Frappe 只认登记过的队列）；没登记的 bench（旧测试栈）退回 long
QUEUE = "erp_masters"


def lane() -> str:
    return QUEUE if QUEUE in ((getattr(frappe, "conf", None) or {}).get("workers") or {}) else "long"


# 自动同步同时在读的公司最多这么多：电脑一本一本读（大账套约 50 秒），6 本约 5 分钟，在 10 分钟领取时限内；3 家时电脑常空等
# （10-24 实验栈 41 家重同步 60 分钟）
OPEN_READS = 6


def linked_companies():
    """接了 Express 的公司：启用、CC 桌面版报过它的账套。"""
    rows = frappe.get_all(COMPANY, filters={"is_active": 1}, fields=["name", "tax_id", "branch"])
    return [row for row in rows if contracts.tax13(row.tax_id) and push.linked(row.name)]


def queue(company):
    """自动同步排上号（新建的公司、主档有改动、写单后、每小时兜底）：只记「排队中」，由每分钟的 :func:`advance` 按顺序发起读取、
    读好了排后台任务落库；不占着后台进程等电脑。已经排着 / 在读 / 在落库的不动（落库被部署、重启打断的由 :func:`advance` 收回）。"""
    state = frappe.db.get_value(COMPANY, company, "express_sync_state")
    if state not in (QUEUED, READING, SYNCING):
        _record(company, {"state": QUEUED})


def _reachable(row) -> bool:
    """这家公司现用的账套此刻有能读的电脑（在线、版本够）。"""
    if target.masters_choice(row, nowdate()):
        return False
    book = target.current(row, nowdate())
    return book is not None and requests.waiting(KIND, book["key"]) is None


def _job_id(name, company):
    return f"erp-express-{name}:{frappe.local.site}:{company}"


def _landing(company) -> bool:
    """这家公司的同步 / 落库任务还排着或在跑。"""
    from frappe.utils.background_jobs import is_job_enqueued

    return any(is_job_enqueued(_job_id(name, company)) for name in ("sync", "land"))


def advance():
    """（每分钟）推进自动同步：在读的读好了就排后台任务落库（请求过期了重发，电脑读失败就记失败与原因）；在读的不满
    :data:`OPEN_READS` 家就让排队最久的几家发起读取（没同步过的先来）；停在「同步中」、后台却已没有它的任务的（落库被部署、
    重启打断）排回队里。没有要推进的就一条查询。"""
    rows = frappe.get_all(COMPANY, filters={"express_sync_state": ["in", [QUEUED, READING, SYNCING, OFFLINE, OUTDATED]],
                                            "is_active": 1},
                          fields=["name", "tax_id", "branch", "express_sync_state", "mrerp_enabled"],
                          order_by="express_synced_at asc, name asc", limit_page_length=0)
    # 只推进接 Express 的：接 MR.ERP 的公司同用这组状态字段，由 `mrerp.masters` 自己排读（服务端登录，不经电脑）
    rows = [row for row in rows if not row.get("mrerp_enabled")]
    _checked()
    # 「未连接 / 要更新」的隔几分钟看一次电脑回来没有（整夜关机时几十家）。按上次看的时间算：定时任务在后台进程忙时会推迟，
    # 按「分钟数是 5 的倍数」常常错过（10-24 验收：电脑回来 9 分钟还显示未连接）
    recheck = not frappe.cache.get_value(OFFLINE_CHECK_KEY)
    if recheck:
        frappe.cache.set_value(OFFLINE_CHECK_KEY, 1, expires_in_sec=OFFLINE_CHECK_EVERY)
    for row in rows:
        if row.express_sync_state == SYNCING and not _landing(row.name):
            _record(row.name, {"state": QUEUED})
            row.express_sync_state = QUEUED
        elif row.express_sync_state in (OFFLINE, OUTDATED) and recheck and _reachable(row):
            # 电脑回来了（或升级了）：排回队里，不等标记变化 / 一天兜底（10-24 验收：上线后还一直显示「未连接」）
            _record(row.name, {"state": QUEUED})
            row.express_sync_state = QUEUED
    reading = 0
    for row in rows:
        if row.express_sync_state != READING:
            continue
        found = _request(row.name)
        if found["state"] != READING:
            _record(row.name, found)
            _requeue_if_dirty(row.name, found)  # 读失败收尾时，读的期间又报了变化（重连后的「全部」）：再排一次（12-17 D6）
        elif found["made"]["status"] == "done":
            enqueue(row.name, wait=0)
        elif found["made"]["status"] == "requested" and (gone := requests.waiting(KIND, found["book"]["key"])):
            # 发出去后够得到的电脑都下线了：说原因，不干等到领取时限（10 分钟）；电脑回来时上面那段会排回队里
            _record(row.name, {"state": "outdated" if gone.get("reason") == "update_needed" else OFFLINE})
        else:
            reading += 1
    for row in rows:
        if row.express_sync_state != QUEUED or reading >= OPEN_READS:
            continue
        found = _request(row.name, fresh=True)
        _record(row.name, found)
        reading += found["state"] == READING


def enqueue(company, notify=None, wait=JOB_WAIT):
    """排一次后台同步（同一家公司排着的只留一件）。``notify``：做完推给这个用户（手动发起的）；``wait``：等电脑读完的上限
    （:func:`advance` 排的是已经读好的，不等）。"""
    if notify:
        # 记下要通知谁：自动同步那件已经排着时这件会按任务号去重掉，做完由那件一并推（10-24 审查）
        frappe.cache.hset(NOTIFY_KEY + company, notify, 1)
    frappe.enqueue("pearnly_erp_portal.express.masters.sync", queue=lane(), timeout=JOB_WAIT + LAND_LIMIT,
                   enqueue_after_commit=True, job_id=_job_id("sync", company), deduplicate=True, company=company,
                   wait=wait)


def _waiting_user(company) -> str:
    """点了「同步 Express」、还在等这家公司结果的人（:data:`NOTIFY_KEY`）；自动同步没有人在等，回空串（排在有人等的后面，D-190）。"""
    users = sorted(user.decode() if isinstance(user, bytes) else user for user in frappe.cache.hkeys(NOTIFY_KEY + company) or [])
    return users[0] if users else ""


def _notify(company, result, extra=None):
    """手动发起过同步的人：推这次的结果（`company.js` 收到就提示并重画）。"""
    users = set(frappe.cache.hkeys(NOTIFY_KEY + company) or []) | ({extra} if extra else set())
    frappe.cache.delete_value(NOTIFY_KEY + company)
    for user in users:
        user = user.decode() if isinstance(user, bytes) else user
        frappe.publish_realtime(EVENT, {"company": company, "state": result.get("state"), "note": result.get("note") or ""},
                                user=user, after_commit=False)


def sync_all():
    """（每小时）兜底：没有变化标记的（电脑上是旧版 CC 桌面版，或还没同步过）、一天没同步过的，排整套同步；其余靠
    :func:`check_marks` 发现改动。"""
    names = [row.name for row in linked_companies()]
    if not names:
        return
    edge = now_datetime() - timedelta(seconds=STALE_AFTER)
    for row in frappe.get_all(COMPANY, filters={"name": ["in", names]},
                              fields=["name", "express_mark", "express_synced_at"]):
        if not row.express_mark or not row.express_synced_at or row.express_synced_at < edge:
            queue(row.name)


def check_marks():
    """（每 10 分钟）每家接了 Express 的公司：取上一次请电脑看的标记，和上次落库时的不同（主档改了）、或现用账套换了
    （新年度账套报上来了）就排整套同步；再发下一次看标记的请求。电脑不在线 / 旧版 CC 桌面版不认：不建，靠每小时兜底。
    CC 桌面版盯着账套时（文件变更通知，`live`）改动当场就排上了，这里是兜底。"""
    for row in linked_companies():
        _check_one(row)


def _check_one(row, ask=True) -> bool:
    """一家公司：上一次看标记的结果读好了就比（变了排同步）；``ask`` 再发下一次。回「上一次的还在排 / 在读」。"""
    book = None if target.masters_choice(row, nowdate()) else target.current(row, nowdate())  # loop-query: 每家公司一次（10 分钟一轮），同 current 读同一份账套名单
    if book is None:
        return False
    if ask and frappe.db.get_value(COMPANY, row.name, "express_sync_state") != FAILED and own_book.outdated(row.name, book, written_documents(row.name)):  # loop-query: 每家公司一次（10 分钟一轮）
        queue(row.name)   # 账套名单变了，主档没变也要重新对齐结存（D-277）；正在读、在落库的不排，下一轮再看；失败了的照旧等兜底那次，不每轮重读
    key = "erp_marks:" + book["key"]
    made = requests.find(MARK_KIND, key)
    if made is not None and made["status"] != "done":
        return True  # 上一次的还在排 / 在读
    if made is not None:
        seen, data = _mark(made)
        _ar_changed(row.name, book, data)
        last = frappe.db.get_value(COMPANY, row.name, ["express_mark", "express_book"], as_dict=True) or {}
        if seen and (seen != last.get("express_mark") or (last.get("express_book") or "") != book["label"][:140]):
            queue(row.name)
    if ask and requests.waiting(MARK_KIND, book["key"]) is None:
        requests.create(MARK_KIND, key, _params(book), book_key=book["key"], actor="")  # 没有人在等
        return True
    return False


def check_soon(company) -> None:
    """用时再核一次（`live.check`，选主档 / 列表打开时，后台任务）：现在就请电脑看一眼标记，结果由每分钟的 :func:`advance`
    比（不等 10 分钟那轮）。上一次的结果已经读好就当场比。"""
    row = frappe.db.get_value(COMPANY, company, ["name", "tax_id", "branch", "is_active", "mrerp_enabled"], as_dict=True)
    if not row or not row.is_active or row.mrerp_enabled or not contracts.tax13(row.tax_id) or not push.linked(company):
        return
    if _check_one(row):
        frappe.cache.hset(CHECKING_KEY, company, 1)


def _checked():
    """（:func:`advance` 里）用时再核发出去的看标记读好了的：当场比，不等 10 分钟那轮。"""
    for company in list(frappe.cache.hkeys(CHECKING_KEY) or []):
        company = company.decode() if isinstance(company, bytes) else company
        row = frappe.db.get_value(COMPANY, company, ["name", "tax_id", "branch"], as_dict=True)  # loop-query: 只有用时再核过的几家
        if not row or not _check_one(row, ask=False):
            frappe.cache.hdel(CHECKING_KEY, company)


def kick(company) -> str:
    """CC 桌面版报这家公司现用账套的主档 / 结存变了（文件变更通知，`live.ledger_changed`）：不等标记检查，现在就发起读取
    （同手动同步，只是不推给谁）。已经在读 / 在落库的记一笔「读完再来一轮」（:data:`DIRTY_KEY`），读好落完后再排一次；在读的
    已满 :data:`OPEN_READS` 家就排队等 :func:`advance`。回这次记成的状态。"""
    state = frappe.db.get_value(COMPANY, company, "express_sync_state")
    if state in (READING, SYNCING):
        frappe.cache.set_value(DIRTY_KEY + company, 1, expires_in_sec=JOB_WAIT + LAND_LIMIT)
        return state
    reading = frappe.get_all(COMPANY, filters={"express_sync_state": READING, "is_active": 1}, pluck="name",
                             limit=OPEN_READS)
    if len(reading) >= OPEN_READS:
        queue(company)
        return QUEUED
    found = _request(company, fresh=True)
    _record(company, found)
    return found.get("state") or FAILED


def _requeue_if_dirty(company, result, after_failure=True) -> None:
    """读的这一份之后账套又变了（:func:`kick` 记的）：落完再排一轮。

    读失败收尾时同样再排一次（12-17 D6，`docs/work/2026-12-17-ledger-watch-d6.md`）：账套服务器断开那一刻 CC 报的「全部」排的那次读
    必失败（服务器不在），重连后的「全部」赶上它还在读，只记下了这一笔；以前只有读好才消费，重连后的补读要等 10 分钟看标记 /
    每小时整读。只补一次：记号随这次消费掉，再排的那次也失败就停在失败，不空转（服务器还不在时，下一次重连 CC 会再报「全部」）。
    够得到的电脑都不在线 / 太旧（offline / outdated）不排、记号留着：排了也发不出去，电脑回来时 :func:`advance` 自己排回队里。
    ``after_failure=False``：只在读好落完后再排（落库本身出错不是读失败，再读一遍大账套多半同样出错，:func:`land` 用）。"""
    state = result.get("state")
    if state in (QUEUED, READING, SYNCING, OFFLINE, OUTDATED) or (state != READY and not after_failure):
        return
    if not frappe.cache.get_value(DIRTY_KEY + company):
        return
    frappe.cache.delete_value(DIRTY_KEY + company)
    queue(company)


def _mark(made):
    """看标记那一件的结果：``(主档标记, 整份结果)``；读不出回 ``("", {})``。"""
    content, _meta = requests.result(made["request"])
    requests.drop(made["request"])
    try:
        data = json.loads(gzip.decompress(content or b""))
        return str(data.get("mark") or ""), data
    except (OSError, ValueError, AttributeError):
        return "", {}


def _ar_changed(company, book, data):
    """同一份结果里的应收标记（``ar_mark``，收款）：变了就请电脑整本读一次未收清发票（`collection.snapshot`）。出错不影响主档；
    旧版 CC 桌面版不报这一项，什么都不做。"""
    if not isinstance(data, dict) or not data.get("ar_mark"):
        return
    try:
        from pearnly_erp_portal.collection import snapshot

        snapshot.marks_seen(company, book, data)
    except Exception:  # noqa: BLE001  收款快照只是顺手，出错只记日志
        frappe.log_error(title="ERP receivable mark check failed")


def start(company):
    """管理员在公司页点「同步 Express」：请求里只看能不能读、发起读取，不等电脑、不落库；读好、落库交后台任务（做完推给
    本人）。读回来读到什么落什么：账套里真把某类主档删光了也认（:data:`MANUAL_KEY`）。
    回 ``{"state": reading | offline | outdated | <原因码>}``。"""
    result = _request(company, fresh=True, actor=frappe.session.user)
    if result.get("state") in (READING, OFFLINE) and result.get("book"):
        made = result.get("made") or {}
        # 点之前就被电脑领走 / 读好的那件不是这次请的：它照自动读的落（不占用这一次），落完再读一轮，那一轮才算数
        earlier = made["request"] if made.get("status") in ("leased", "done") else ""
        frappe.cache.set_value(MANUAL_KEY + result["book"]["key"], earlier or "next", expires_in_sec=MANUAL_TTL)
        if earlier:
            frappe.cache.set_value(DIRTY_KEY + company, 1, expires_in_sec=JOB_WAIT + LAND_LIMIT)
    if result.get("state") == READING:
        _record(company, {"state": READING})
        enqueue(company, notify=frappe.session.user)
    else:
        _record(company, result)
    return result


def sync(company, wait=0, notify=None):
    """（后台任务）同步一家公司：电脑还在读时每隔几秒再问，最多等 ``wait`` 秒；读好了落库。结果记在公司上，出错记 Error Log，
    ``notify`` 给了就推给这个用户。回 ``{"state": ready | reading | offline | outdated | failed | <原因码>, ...}``。"""
    deadline = time.monotonic() + max(0, int(wait or 0))
    try:
        while True:
            result = _sync_once(company)
            if result.get("state") != READING or time.monotonic() + POLL_EVERY > deadline:
                break
            frappe.db.commit()  # 不带着事务等
            time.sleep(POLL_EVERY)
    except Exception as error:  # noqa: BLE001  任何失败都要留下看得见的原因，不静默
        frappe.db.rollback()
        frappe.log_error(title="ERP Express master sync failed", message=frappe.get_traceback()[-3000:])
        result = {"state": FAILED, "note": f"{type(error).__name__}: {error}"[:500]}
    _record(company, result)
    _requeue_if_stale(company, result)
    _requeue_if_dirty(company, result)
    frappe.db.commit()
    if result.get("state") != READING:
        _notify(company, result, notify)
        _next()
    return result


def _next():
    """落完一家就接着推进（读好的排落库、空出的名额发起下一家），不等下一分钟的 :func:`advance`。"""
    try:
        advance()
        frappe.db.commit()
    except Exception:  # noqa: BLE001  推进出错不影响这一家的结果，下一分钟的定时任务照常再来
        frappe.db.rollback()
        frappe.log_error(title="ERP Express master sync advance failed", message=frappe.get_traceback()[-3000:])


def _record(company, result):
    """这次同步的结果记在公司上（公司页显示）：读取中 / 落库中 / 已同步 / 电脑离线 / CC 桌面版要更新；其余是失败，原因码或
    出错信息记在说明里。"""
    state = result.get("state") or FAILED
    if state not in (QUEUED, READING, SYNCING, READY, "offline", "outdated"):
        note, state = result.get("note") or state, FAILED
    else:
        note = ""
    # 读不到时是哪几台电脑读的（用户 12-14：公司页「同步失败」后面带上试过的电脑名）
    computers = ", ".join(result.get("computers") or ()) if state == FAILED else ""
    frappe.db.set_value(COMPANY, company, {"express_sync_state": state, "express_sync_note": note[:500] or None,
                                           "express_sync_computers": computers[:500] or None},
                        update_modified=False)


def _computers(made) -> list:
    """读过这件整读的电脑（试过的 + 最后领它的那台）的电脑名。"""
    from pearnly_core.cc_desktop import devices

    names = {item for item in (*((made or {}).get("tried") or ()), (made or {}).get("device") or "") if item}
    return sorted({devices.label(name) for name in names})


def choose_book(company, key) -> dict:
    """公司页：同期几份账套里选主档同步读哪一份（与写单同一份记忆，按公司 × 会计年度），选完排一次同步。"""
    from pearnly_erp_portal.express import choices

    row = frappe.db.get_value(COMPANY, company, ["name", "tax_id", "branch"], as_dict=True)
    asked = target.masters_choice(row, nowdate()) if row else None
    found = next((item for item in (asked or {}).get("options") or () if item["code"] == key), None)
    if found is None:
        frappe.throw(_("Invalid value"))
    choices.remember(company, choices.ACCOUNT_SET, asked["subject"], key, found["name"])
    push.link_now(company)
    queue(company)
    return {"state": QUEUED}


def _request_key(book):
    return contracts.MASTERS_REQUEST + book["key"]


def forget(book_key):
    """这份账套刚写进一张单：读好了还没落库（或正在读）的整套主档是写单前的，作废，下次同步重新读（10-24 验收：写单后马上
    点「同步 Express」用了旧读取，把刚挂上码的客户停用了）。"""
    made = requests.find(KIND, "erp_masters:" + str(book_key or "")) if book_key else None
    if made is not None:
        requests.drop(made["request"])


def _params(book):
    # 位置领单时换成领取那台电脑的写法（`request_contracts.localize`）
    return {"account_set": book["path"], "account_root": book.get("root") or ""}


def ensure(company, book):
    """准备写账时这份账套还没读过主档：请电脑读一次（已经在读、没有电脑能读都不建）；读好了就在这里存成账套资料（准备
    这一次就接着用），是这家公司现用的那份再排后台任务落进 ERP 主档（准备可能在网页请求里，不在这里落库）。同期几份账套时
    人选的那份不一定是主档同步读的那份（`target.current`），只靠同步落地会一直停在「正在读取」（10-23 验收第 3 轮）。"""
    from pearnly_core.write_precheck import peek

    if peek.active():
        return  # CC 引导卡「只看」那一次（`write_precheck.peek`）：不落资料、不请电脑读，照此刻的资料判
    made = requests.find(KIND, _request_key(book))
    if made is not None and made["status"] == "done":
        _land(company, book, made, inline=False)
    elif made is not None:
        requests.wanted(made)  # 自动同步排着的那件：有人等着写账了，提到前面
    elif requests.waiting(KIND, book["key"]) is None:
        requests.create(KIND, _request_key(book), _params(book), book_key=book["key"], actor=frappe.session.user)


def empty_chart(data) -> bool:
    """整读结果里带了科目表（CC 桌面版 1.11.0 起的 ``facts.accounts``）却一条都没有。旧版不带科目表的不算。"""
    found = data.get("facts") if isinstance(data, dict) and isinstance(data.get("facts"), dict) else {}
    return isinstance(found.get("accounts"), list) and not found["accounts"]


# 读取那一刻表文件不在（Express 整理账套时换文件；``companion.express_read`` 复制时当缺表）CC 桌面版给 []：这几张原来那份资料里不空、
# 这次是空的，先沿用上次，不按「Express 里没有了」把同步来的档停用；连续读空满一天才认作真清空（判据在共用层 `emptied_masters`，
# Cowork 同一份，12-20）。各仓结存不在其列：全部卖完是正常的空，表没读到时与物料总结存对不上、本来就不动 ERP 的数（`stock_differences`）
CODE_TABLE = ("units", "warehouses", "departments")   # 同出代码表 ISTAB 一次读：有一类不空 = 这张表读到了，另外两类的空是真空
HELD_LISTS = ("customers", "suppliers", "products", *CODE_TABLE, "salesmen", "receipt_types", "payment_types")
STOCK_GROUPS = "isacc_candidates"   # 存货科目组在 ``facts.catalog`` 里
HELD = "empty_since"   # 资料的读回附带信息（`facts.READ_META`）里记沿用了哪几张、各自第一次读到空的时刻


def _groups_home(data) -> dict:
    """存货科目组所在的那一层（``facts.catalog``）；没有回空。"""
    found = data.get("facts") if isinstance(data.get("facts"), dict) else {}
    return found["catalog"] if isinstance(found.get("catalog"), dict) else {}


def _hold_emptied(book_key, data, now) -> dict:
    """这次读回为空、原来那份资料里不空、还说不准是不是真清空的那几张换回原来那份；回 ``{键: 第一次读到空的时刻}``。"""
    found = {key: data[key] for key in HELD_LISTS if key in data}
    if STOCK_GROUPS in _groups_home(data):
        found[STOCK_GROUPS] = _groups_home(data)[STOCK_GROUPS]
    if all(found.values()):
        return {}
    kept = facts.load(book_key) or {}
    before = {**{key: kept.get(key) for key in HELD_LISTS}, STOCK_GROUPS: _groups_home(kept).get(STOCK_GROUPS)}
    since = (kept.get(facts.READ_META) or {}).get(HELD) or {}
    held, marks = emptied_masters.review(found, before, since, now,
                                         trusted=CODE_TABLE if any(data.get(key) for key in CODE_TABLE) else ())
    written = kept.get(facts.WRITTEN) or {}
    for key in held:
        (_groups_home(data) if key == STOCK_GROUPS else data)[key] = before[key]
        if written.get(key):
            # 那份之后写成回执带回的新建行也跟着留下（只随读回的那张换掉）
            data[facts.WRITTEN] = {**(data.get(facts.WRITTEN) or {}), key: written[key]}
    if held:
        frappe.logger("pearnly_erp_portal").warning("ERP Express masters held: book=%s empty=%s", book_key, ",".join(held))
    return marks


def _take_manual(book_key, request) -> bool:
    """读回的这件（``request``）是不是人点「同步 Express」请的：是就取走（只认读回的这一次；读不出、换台再读的留给真读回的那次）。
    点的时候已经在读的那件不是（:func:`start`），记号留给它后面那一轮。"""
    key = MANUAL_KEY + book_key
    marked = frappe.cache.get_value(key)
    marked = marked.decode() if isinstance(marked, bytes) else marked
    if not marked or marked == request:
        return False
    frappe.cache.delete_value(key)
    return True


def _store(book, made):
    """电脑读好的整套主档存成这份账套的资料（`facts`）：回存下的那份，读不出 / 读回空科目表回 None（原来那份资料照旧用）。

    排他取件（`requests.take`，加锁）：写账准备（:func:`ensure` → :func:`_land`）与非现用账套的后台存资料（:func:`store`，
    `live.request_done` 排的）可能同时取同一件读好的结果（集成 12-19 审查）；后到的那路等前一路提交后取不到，改用前一路刚存下的
    那份资料（前一路读不出时就是原来那份），不当成读失败。"""
    taken = requests.take(made["request"])
    if taken is None:
        return facts.load(book["key"])
    content, meta = taken
    try:
        data = json.loads(gzip.decompress(content or b""))
    except (OSError, ValueError):
        return None
    if empty_chart(data):
        # Express 账套总有科目表：读回空科目表 = 这次没读出来（同 Cowork `connections.collector`，12-14 erpcowork 一次空读把好资料
        # 盖掉）。不存、不落进 ERP 主档——落了会把同步来的客户、供应商、物料都当成 Express 里没有了而停用；原来那份资料照旧用
        return None
    from pearnly_core.cc_desktop import devices

    now = devices.now()
    held = _hold_emptied(book["key"], data, now) if isinstance(data, dict) and not _take_manual(book["key"], made["request"]) else {}
    if isinstance(data, dict) and (meta or held):
        # 读的是哪一本、各表读了几行（CC 桌面版 meta 的 ``folder`` / ``rows`` / ``counts``）：随资料存下，查「读回 0 条」用
        data[facts.READ_META] = {**{key: meta[key] for key in facts.META_KEYS if key in (meta or {})},
                                 **({HELD: held} if held else {})}
    if isinstance(data, dict):
        data[facts.READ_AT] = now.isoformat()
        book_switch.note_renames(facts.load(book["key"]), data)
    facts.save(book["key"], data)
    return data


def refresh(book_key) -> str:
    """读过、但不是哪家公司现用的账套（ERP 存着它的账套资料：写账时选过的另一本、往年账套）报主档变了（`live.ledger_changed`）：
    请电脑重读一次，读回只存成账套资料（:func:`store`），不落进 ERP 主档——落主档只给现用的那份。已经在读的记一笔、存完再读一轮
    （在读的那件可能是变动之前开始的）；读好了还没取的是变动之前的，作废重读；够得到的电脑都不在线不建（写账准备用到时照旧补读）。
    回这次的状态。"""
    from pearnly_core.cc_desktop import books

    book = books.find(book_key)
    if book is None:
        return "account_set_missing"
    made = requests.find(KIND, _request_key(book))
    if made is not None and made["status"] != "done":
        frappe.cache.set_value(REFRESH_DIRTY_KEY + book_key, 1, expires_in_sec=JOB_WAIT + LAND_LIMIT)
        return READING
    if made is not None:
        requests.drop(made["request"])
    if requests.waiting(KIND, book_key):
        return OFFLINE
    requests.create(KIND, _request_key(book), _params(book), book_key=book_key, actor="")  # 自动重读，没有人在等
    return READING


def store(book_key):
    """（后台任务）非现用账套读好了（`live.request_done`）：存成账套资料，不落 ERP 主档；读的时候又报变了就再读一轮。"""
    from pearnly_core.cc_desktop import books

    book = books.find(book_key)
    made = requests.find(KIND, _request_key(book)) if book else None
    if made is None or made["status"] != "done":
        return  # 写账准备先一步取走存下了（`ensure`），或已作废
    _store(book, made)
    if frappe.cache.get_value(REFRESH_DIRTY_KEY + book_key):
        frappe.cache.delete_value(REFRESH_DIRTY_KEY + book_key)
        refresh(book_key)
    frappe.db.commit()


def _land(company, book, made, inline=True):
    """电脑读好的整套主档：存成这份账套的资料（`facts`），是这家公司现用的那份就落进 ERP 主档 —— ``inline`` 在这里落（已经
    在后台任务里），否则排后台任务 :func:`land` 落。回落了几条，或原因码。"""
    data = _store(book, made)
    if data is None:
        return {"state": "masters_invalid"}
    # 读到的对方档里同税号几个档的：这家公司记过的旧对方档记忆删掉（12-14，判定本来就不用它们）
    from pearnly_erp_portal.express import choices

    try:
        choices.forget_several(company, facts.reported(data), book["key"])
    except Exception:  # noqa: BLE001 — 失败不挡主档落地（判定本来就不用它们，写账准备、迁移补丁还会删）
        frappe.log_error(title="ERP several parties cleanup failed", message=frappe.get_traceback()[-1500:])
        frappe.clear_messages()
    row = frappe.db.get_value(COMPANY, company, ["name", "tax_id", "branch"], as_dict=True)
    current = target.current(row, nowdate()) if row else None
    if not current or current["key"] != book["key"]:
        return {"state": READY, "account_set": book["key"], "label": book["label"]}
    since = str(made.get("requested_at") or "")
    if not inline:
        frappe.enqueue("pearnly_erp_portal.express.masters.land", queue=lane(), timeout=LAND_LIMIT,
                       enqueue_after_commit=True, job_id=_job_id("land", company),
                       deduplicate=True, company=company, book_key=book["key"], label=book["label"], since=since,
                       company_name=book.get("company") or "")
        return {"state": SYNCING, "account_set": book["key"], "label": book["label"]}
    _record(company, {"state": SYNCING})
    frappe.db.commit()  # 公司页看得到「落库中」
    counts = apply(company, book["label"], data, stale=_stock_stale(book["key"], since), company_name=book.get("company") or "",
                   book_key=book["key"])
    return {"state": READY, "account_set": book["key"], "label": book["label"], **counts}


def _stock_stale(book_key, since) -> bool:
    """发起读主档之后，这份账套又有写账回执（写入或作废）：电脑读到的 Express 结存可能在那张单写进去之前，ERP 此刻已经按回执
    算它「已进 Express」，两头不在同一时刻，套用会差那张单的数量、下一轮才纠正（验收 10-26：作废后自动同步把 8 扣成 7）。"""
    if not book_key or not since:
        return False
    return bool(frappe.get_all(jobs.JOB, filters={"book_key": book_key, "status": "success",  # bounded: 有没有一件
                                                  "written_at": [">=", since]}, limit=1))


def land(company, book_key, label, since="", company_name=""):
    """（后台任务）把已存的账套资料落进 ERP 主档（:func:`ensure` 读好后排的）。结果记在公司上，出错记 Error Log。"""
    try:
        data = facts.load(book_key)
        if data is None:
            return {"state": "masters_invalid"}
        _record(company, {"state": SYNCING})
        frappe.db.commit()
        result = {"state": READY, **apply(company, label, data, stale=_stock_stale(book_key, since), company_name=company_name,
                                          book_key=book_key)}
    except Exception as error:  # noqa: BLE001
        frappe.db.rollback()
        frappe.log_error(title="ERP Express master sync failed", message=frappe.get_traceback()[-3000:])
        result = {"state": FAILED, "note": f"{type(error).__name__}: {error}"[:500]}
    _record(company, result)
    _requeue_if_stale(company, result)
    _requeue_if_dirty(company, result, after_failure=False)
    frappe.db.commit()
    _notify(company, result)
    _next()
    return result


def _requeue_if_stale(company, result) -> None:
    """这一轮库存没套用（读完之后又有单写进去）：再排一轮，读一份写完之后的。"""
    if result.get("stock") == STALE:
        queue(company)


def _request(company, fresh=False, actor=""):
    """这家公司现用的那份账套读到哪一步了：没有请求就发起（够得到的电脑都不在线 / 太旧则不建）。上一件电脑读失败了：``fresh``
    （新一轮同步）就重发（``actor``：点了同步、在等的人），否则回失败原因码（不每分钟重发、不占着在读的名额）。回
    ``{"state": reading | done | offline | outdated | <原因码>, "book", "made"}``。"""
    row = frappe.db.get_value(COMPANY, company, ["name", "tax_id", "branch"], as_dict=True)
    if not row or not contracts.tax13(row.tax_id):
        return {"state": "company_tax_missing"}
    if target.masters_choice(row, nowdate()):
        return {"state": contracts.SEVERAL_BOOKS}  # 同期几份没选过：停下等人在公司页选一次（不默认读第一份）
    book = target.current(row, nowdate())
    if book is None:
        return {"state": "account_set_missing"}
    made = requests.find(KIND, _request_key(book))
    actor = actor or _waiting_user(company)
    if made is not None and actor:
        requests.wanted(made, actor)
    if made is None and not fresh:
        last = requests.latest(KIND, _request_key(book))
        if last is not None and last["status"] == "failed":
            return {"state": last.get("code") or "masters_failed", "computers": _computers(last)}
    if made is None:
        waiting = requests.waiting(KIND, book["key"])
        if waiting:  # 够得到这份账套的电脑都不在线，或 CC 桌面版太旧不认这种请求：不建，过一会儿再来
            return {"state": "outdated" if waiting.get("reason") == "update_needed" else "offline", "book": book}
        made = requests.create(KIND, _request_key(book), _params(book), book_key=book["key"], actor=actor)
    return {"state": READING, "book": book, "made": made}


def _sync_once(company):
    found = _request(company)
    if found["state"] != READING:
        return found
    if found["made"]["status"] != "done":
        return {"state": READING}
    result = _land(company, found["book"], found["made"])
    if result.get("state") == "masters_invalid":
        if _read_again(company, found["book"], found["made"]):
            return {"state": READING}
        return {**result, "computers": _computers(found["made"])}
    return result


def _read_again(company, book, made) -> bool:
    """这台交回的整读不能用（读不出、科目表是空的）：还有没试过、在线、够得到的电脑就换一台再读（用户 12-14：一台读坏了不让整家
    公司停在失败上），回 True；都试过了回 False（照旧记失败原因）。"""
    tried = {item for item in (*(made.get("tried") or ()), made.get("device") or "") if item}
    if not made.get("device") or not requests.untried(KIND, book["key"], frappe.session.user, tried):
        return False
    requests.create(KIND, _request_key(book), _params(book), book_key=book["key"], actor=_waiting_user(company),
                    tried=sorted(tried))
    return True


STALE = "stale"  # 这一轮库存没套用：读完之后又有单写进去（`_stock_stale`）


def apply(company, book, data, stale=False, company_name="", ledger=EXPRESS, book_key=""):
    """把读好的整套主档落进 ERP（幂等：再落一次不改任何东西）。回各类新建 / 更新 / 停用的条数。``stale``：读完之后这份账套又有写账
    回执，库存这一轮不套用（回 ``stock: stale``，调用方再排一轮），主档、仓库照落。``ledger``：主档来自哪种账本（:data:`LEDGERS`，
    MR.ERP 由 `mrerp.masters` 整读后交进来，同一个落库），记在每条档的只读 ``ledger`` 上。``book_key``：哪一本；MR.ERP 的只用来分结存（`own_book`），
    认档照旧只按编码。"""
    stock_book, book_key = book_key, book_key if ledger == EXPRESS else ""
    frappe.flags.express_sync_written = 0
    frappe.flags.express_sync_segments = None
    counts = {}
    before = frappe.db.get_value(COMPANY, company, ["tax_id", "branch", "express_book", "express_synced_at"], as_dict=True) if ledger == EXPRESS else None
    last_key = book_switch.last_landed(company)
    landing = book_switch.Landing(before, book, book_key, data, last_key if before and book_key else "", company)   # 现用账套换了以后，同一个编码可以是另一件（D-260）
    if landing.changed or ledger != EXPRESS:
        book_records.before_leaving(company, last_key)
    counts["customers"] = _parties(CUSTOMER, company, book, data.get("customers"), _customer_fields, ledger, book_key, landing)
    counts["suppliers"] = _parties(SUPPLIER, company, book, data.get("suppliers"), _supplier_fields, ledger, book_key, landing)
    counts["products"] = _products(company, book, data, ledger, book_key, landing)
    if landing.renamed_from:   # 同一本改了账套名：停用着的仓库、部门跟着改，不当成别的那本留下的（`book_switch.Landing.left_behind`）
        for doctype in (WAREHOUSE, DEPARTMENT):
            frappe.db.set_value(doctype, {"company": company, "express_book": landing.renamed_from}, "express_book", landing.label, update_modified=False)
    warehouses, counts["warehouses"] = _warehouses(company, book, data, ledger, landing)
    counts["departments"] = _departments(company, book, data, ledger, landing)
    # 同步建了 / 停了仓之后：没挂仓或挂着停用仓的收银台改挂主仓（10-30，接 Express 的公司第一次收银就报没有仓）
    from pearnly_erp_portal.cashier import terminals

    counts["terminals"] = len(terminals.attach_main(company))
    # 仓库码可能刚补上（Express 建了同名仓、这次认领）：停在「仓库在 Express 里没有对应的仓库」的单重新排队
    counts["requeued"] = push.requeue_unmapped(company)
    differences = stock_differences(data.get("products"), data.get("stock"))
    left = ()
    if not stale:
        frappe.db.commit()
        frappe.db.get_value(COMPANY, company, "name", for_update=True)   # 同一家两路同时落库（自动的、人点的）：排着来，后到的读到前一路记下的
        landing.own, left = own_book.aligning(company, stock_book, ledger == EXPRESS, written_documents(company)), _left_places(company, warehouses, landing)
        own_book.note(company, landing.own, now_datetime(), differences, left)
        frappe.db.commit()   # 先让别处看到「从这一刻起算」，再开新的读视图算差：前面可能已过了几秒，这中间提交、作废的单都要看得到
    elif not own_book.noted(company) and not (before or {}).get("express_synced_at"):
        own_book.note(company, own_book.OwnBook(""), own_book.NEVER)   # 第一次就没套用库存：从没对齐过
    counts["stock"] = STALE if stale else _stock(company, warehouses, data.get("stock"), differences, left, landing)
    values = {"express_book": book[:140], "express_synced_at": now_datetime(),
              "express_stock_diffs": _differences_json(data.get("products"), differences)}
    if data.get("mark"):  # 旧版 CC 桌面版读的没有标记：不清掉原来的（清掉了下一轮看标记必不同，又整套读一遍）
        values["express_mark"] = data["mark"]
    values.update(_profile(company, data.get("settings") or {}, company_name))
    linked = frappe.db.get_value(COMPANY, company, ["express_enabled", "express_linked_at"], as_dict=True) or {}
    if linked.get("express_enabled") and not linked.get("express_linked_at"):
        # 接上那一刻（第一次、或断开后重新接上的第一次落库；主会话 11-01）：之后开始的单才写进 Express，之前的不补写
        # （会计可能已手录过、期间可能已关账；验收 10-25）。收银日汇总只收这一刻之后卖的小票，起始日随它
        # overwrite-ok: 只在还没有时写，落库期间人刚选定账套记下的（`push.link_now`）不盖
        frappe.db.set_value(COMPANY, {"name": company, "express_linked_at": ["is", "not set"]},
                            {"express_linked_at": now_datetime(), "express_pos_from": nowdate()}, update_modified=False)
    frappe.db.set_value(COMPANY, company, values, update_modified=False)
    if before and book_key:
        book_switch.note_landed(company, landing, stale)
    elif ledger != EXPRESS:
        book_switch.note_other_ledger(company)
        book_records.other_ledger_landed(company)
    frappe.db.commit()
    if before and (landing.active or book_records.exists(company, book_key)):   # 提交以后再存：没落成的不记
        book_records.note(company, book_key)
    return counts


def _differences_json(products, differences):
    """公司页 Express 区的差异清单（只列不拦）：``[{code, name, locations, balance}]``，没有差异是空。"""
    if not differences:
        return None
    names = {str(row.get("code") or "").strip(): str(row.get("name") or "") for row in products or [] if isinstance(row, dict)}
    return json.dumps([{"code": code, "name": names.get(code, ""), "locations": str(total), "balance": str(balance)}
                       for code, (total, balance) in sorted(differences.items())][:500], ensure_ascii=False)


def _profile(company, settings, company_name=""):
    """公司的名称、地址、电话以 Express 为准（主会话 10-26：映射回来的字段 ERP 一律只读，打印抬头取自这里；`locks.COMPANY_LOCKED`）：
    账套里有的就覆盖（名称取电脑报的账套公司名，地址、电话取账套设置 ISINFO）；账套里是空的不动 ERP 现有的。"""
    have = frappe.db.get_value(COMPANY, company, ["company_name", "address", "phone"], as_dict=True) or {}
    found = {"company_name": str(company_name or "").strip()[:200], "address": str(settings.get("address") or "").strip(),
             "phone": str(settings.get("phone") or "").strip()[:50]}
    return {field: value for field, value in found.items() if value and value != (have.get(field) or "").strip()}


# ── 写入 ─────────────────────────────────────────────────────────────────────


def _same(value):
    """比对用：空值一律当空串，数字按数值。"""
    if value in (None, "") or value is False:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return str(value)


def _unit_rows(doc):
    return [_unit_row(row) for row in doc.get("units") or []]


def _unit_row(row):
    own = row.get(ticket_units.SOURCE)
    return {"unit_name": row.unit_name, "factor": str(contracts.d(row.factor_to_base).normalize()),
            **({ticket_units.SOURCE: own} if own else {})}


def _unit_table(doc, units) -> list:
    """单位表照 ``units`` 重写成的行；ERP 里定的那几行（`ticket_units.OWN`）连同条码、售价原样留着。"""
    before = {row.unit_name: row for row in doc.get("units") or []}
    kept = ("barcode", "price", "is_default_sell")
    return [{"unit_name": row["unit_name"], "factor_to_base": float(row["factor"]),
             **({ticket_units.SOURCE: row[ticket_units.SOURCE], **{key: (before.get(row["unit_name"]) or {}).get(key) for key in kept}}
                if row.get(ticket_units.SOURCE) else {})} for row in units]


def _differs(current, values):
    """预先取出的现有值（``current``，含商品的 ``units``）与要写的值有没有不同：没有就不用读出、保存这一行。"""
    for key, value in values.items():
        if key == "units":
            if current.get("units") != value:
                return True
        elif _same(current.get(key)) != _same(value):
            return True
    return False


def _written():
    """落库改了 / 建了一条：攒满 :data:`COMMIT_EVERY` 条、或这一段拿锁满 0.5 秒就提交（大账套首次落库几千条，不攒成一个大事务，
    也不长时间拿着全站共用的编号计数器）。可重入：主档按编码认领，中途失败下一次同步只补剩下的。"""
    from pearnly_core.transaction.segments import Segments

    frappe.flags.express_sync_written = (frappe.flags.express_sync_written or 0) + 1
    if frappe.flags.express_sync_segments is None:
        frappe.flags.express_sync_segments = Segments(rows=COMMIT_EVERY)
    frappe.flags.express_sync_segments.advance()
    return 1


@contextlib.contextmanager
def _whole(title, failed=None):
    """一条记录要么整条落下、要么一点不留：框架先写主表再写子表、后续动作，库存先写流水再写结存，中途报错只吞掉的话写了一半的照样提交（D-275）。
    错误记日志、退到这一条之前，不挡后面的；``failed(error)`` 给调用方记账。死锁、等锁超时不是 ValidationError，照旧抛出：死锁时库已回滚整笔，
    回滚点也没了，不能当成只退了这一条。分段提交（`Segments`）会清掉回滚点，要放在这一段之后。"""
    frappe.db.savepoint(ROW_POINT)
    try:
        yield
    except frappe.ValidationError as error:
        trace = frappe.get_traceback()[-1500:]
        frappe.db.rollback(save_point=ROW_POINT)
        frappe.clear_messages()
        frappe.log_error(title=title, message=trace)
        if failed is not None:
            failed(error)


def _upsert(doctype, name, values, current=None):
    """有就只改不一样的字段，没有就建。回 1 表示改了 / 建了。单行出错只记日志，不挡整次同步。
    ``current``：预先一次取出的这一行现有值（:func:`_mine`），一样就直接跳过，不读出整份文档。"""
    if name and current is not None and not _differs(current, values):
        return 0
    saved = False
    with _whole("ERP Express master sync row failed"):
        if name:
            doc = frappe.get_doc(doctype, name)
            diff = {key: value for key, value in values.items() if key != "units" and _same(doc.get(key)) != _same(value)}
            units = values.get("units")
            if units is not None and _unit_rows(doc) != units:
                doc.set("units", _unit_table(doc, units))
                diff["units"] = True
            if not diff:
                return 0
            doc.update({key: value for key, value in diff.items() if key != "units"})
            doc.flags.express_sync = True
            doc.save(ignore_permissions=True)
        else:
            record = {key: value for key, value in values.items() if key != "units"}
            if doctype == PRODUCT:
                record["origin"] = ORIGINS.get(record.get("ledger"), "express")  # 商品来由（用户 10-26 / 10-29）：账本主档同步建的
            doc = frappe.get_doc({"doctype": doctype, **record})
            for row in values.get("units") or []:
                doc.append("units", {"unit_name": row["unit_name"], "factor_to_base": float(row["factor"])})
            doc.flags.express_sync = True
            doc.insert(ignore_permissions=True)
        saved = True
    return _written() if saved else 0


def _insert_new(doctype, records):
    """这一轮要新建的行批量写（`bulk.insert_new`）；一批撞了唯一索引就逐条（:func:`_upsert`，出错行只记日志）。"""
    if not records:
        return 0
    return bulk.insert_new(doctype, records, lambda values: _upsert(doctype, None, values))


def _claim(claimed, *finders):
    """这一行 Express 档落到 ERP 哪一条：按编码、税号 + 分店、名称依次认（认到了就不再往下找）；一条 ERP 档一次同步只给
    一行 Express 档，已被前面的行认走的跳过（否则两行认到同一条，后一行把前一行的编码改掉，前一行就丢了）。"""
    for find in finders:
        name = find()
        if name and name not in claimed:
            claimed.add(name)
            return name
    return None


def _retirable(row, book_key) -> bool:
    """这一条在这次落库里没认到、要按「Express 里没有了」停用吗：写入前认领自别的账套的（:data:`CLAIMED_FROM` 有值、不是这次落库的
    那本）不停用——它来自对话选中的那本，不归现用账套管；同步来的（含换本时停用、记着原来那本的，D-260）、认领自这本的照旧停用
    （跨年度停用口径不变）。"""
    claimed_from = str((row or {}).get(CLAIMED_FROM) or "")
    return not claimed_from or claimed_from == str(book_key or "") or claimed_from.startswith(book_switch.AWAY)


def _retire(doctype, names, current=None, mark=None):
    """这家公司在 Express 里已经没有了的档：停用（同步自己写，不受锁）。``mark``：换过现用账套时另记的那几栏（`book_switch.Landing.mark`）。"""
    changed = 0
    for name in names:
        row = (current or {}).get(name)
        changed += _upsert(doctype, name, {"is_active": 0, **(mark(row) if mark and row else {})}, row)
    return changed


def _mine(doctype, company, fields):
    """ERP 现有的档：这家公司同步来的按编码认；没归属却带编码的（旧数据）按编码也认；其余是可认领的。``fields`` 是要比对的
    字段，一次取出（:func:`_upsert` 据此跳过没变的行）。回 (按编码认, 这家公司的全部档名（同编码多条的都在，没认领到的停用）,
    可认领的, ``{档名: 现有值}``)。"""
    rows = _scoped(doctype, company, list(dict.fromkeys(["name", "creation", "express_code", "express_company", *fields])))
    current = {row.name: row for row in rows}
    by_code = {}
    for row in sorted(rows, key=lambda item: item.express_company != company):  # 同编码几条时认最早的那条
        if row.express_code and row.express_company in (company, None, ""):
            by_code.setdefault(row.express_code, row.name)
    mine = [row for row in rows if row.express_code and row.express_company == company]
    for row in mine:  # 1.11.0 之前的 CC 把编码里的不换行空格读成了普通空格：照普通空格也认回原来那条
        by_code.setdefault(_loose(row.express_code), row.name)
    # 没挂 Express 的本地档：只在租户只有一家公司时认领。几家公司时本地档各家共用，认领进一家就从别家的列表、选择里消失了
    # （主档按公司隔离，10-24 审查），这时 Express 的档另建一条
    single = len(frappe.get_all(COMPANY, filters={"is_active": 1}, limit_page_length=2)) <= 1
    free = [row for row in rows if not row.express_code] if single else []
    return by_code, [row.name for row in mine], free, current


def _scoped(doctype, company, fields):
    """这家公司同步来的档 + 本地档（别家公司的对认档没用；上百家公司时不把全租户的档都读进来）。按建档先后。"""
    rows = frappe.get_all(doctype, filters={"express_company": company}, fields=fields, order_by="creation asc",
                          limit_page_length=0)
    return rows + frappe.get_all(doctype, filters={"express_company": ["is", "not set"]}, fields=fields,
                                 order_by="creation asc", limit_page_length=0)


def _first(seen, code):
    """同一本账套里同一个编码只认第一行（Express 的表不管编码重不重；10-24 测试机：重的那行每次同步都多建一条档）。按原样比：
    只差不换行空格 / 普通空格的是 Express 里两件不同的档（写单按原样认编码），不能并成一件。"""
    if code in seen:
        return False
    seen.add(code)
    return True


def _loose(code):
    return str(code or "").replace("\xa0", " ")


# ── 客户 / 供应商 ─────────────────────────────────────────────────────────────


def _customer_fields(item):
    # 与 ERP 客户保存时的归一同一口径（个人不存税号与分店，总店不存分店号），免得每次同步都当成有改动
    company = bool(item["tax_id"])
    return {"customer_name": item["name"], "tax_id": item["tax_id"] if company else None,
            "branch_no": item["branch"] if company and not item["head"] else None,
            "branch_type": ("hq" if item["head"] else "branch") if company else None,
            "party_type": "company" if company else "person",
            "address": item["address"] or None, "contact_phone": item["phone"] or None}


def _supplier_fields(item):
    return {"supplier_name": item["name"], "tax_id": item["tax_id"] or None,
            "branch_no": None if item["head"] else item["branch"],
            "branch_type": "head_office" if item["head"] else "branch",
            "address": item["address"] or None, "phone": item["phone"] or None}


PARTY_FIELDS = {CUSTOMER: ("customer_name", "tax_id", "branch_no", "branch_type", "party_type", "address", "contact_phone"),
                SUPPLIER: ("supplier_name", "tax_id", "branch_no", "branch_type", "address", "phone")}
# 档上的 express_book 不比对（见文件头）。``express_claimed_from``：写入前按对话账套认领的档记的那本账套键（:func:`claim`）；落库按码
# 认到它就清空（从此与同步来的档一样），停用时跳过认领自别的账套的档（:func:`_retirable`，11-30 主会话定 A）
CLAIMED_FROM = "express_claimed_from"
SYNC_FIELDS = ("is_active", "ledger", CLAIMED_FROM)
# 账本里空着时，ERP 里建的档留着人填的（:func:`_typed_here`）
TYPED = {CUSTOMER: ("address", "contact_phone"), SUPPLIER: ("address", "phone")}


def _typed_here(row) -> bool:
    """这条是在 ERP 里建的（人填的、或随单新建），后来才认到账本的一行：``express_book`` 只在从账本新建时记，它没有。这种档账本里空着的电话、
    地址、条码不拿去盖人填的（D-189：随单新建不把电话交给 Express，同步回来就把 ERP 的盖空了）。从账本同步来的档照旧完全照账本，账本清空了
    这里也清空（10-22）。"""
    return not (row or {}).get("express_book")


def _parties(doctype, company, book, rows, fields_of, ledger=None, book_key="", landing=None):
    name_field = "customer_name" if doctype == CUSTOMER else "supplier_name"
    _by_code, ours, free, current = _mine(doctype, company, [*PARTY_FIELDS[doctype], *SYNC_FIELDS, "express_book"])
    coded = _coded(ours, current)
    landing, table = landing or book_switch.Landing(), "customers" if doctype == CUSTOMER else "suppliers"
    # 编码不能当凭据的那几条：从别的那本认领来的（D-257）；换过现用账套，名称又不是这本自己改的（D-260）
    raws = {}
    for raw in contracts.rows(rows):
        raws.setdefault(str(raw["code"]).strip(), raw)
    kept = landing.recorded(table, {name: current[name] for name in ours})
    foreign = {name for name in ours if not _retirable(current.get(name), book_key) or landing.foreign(
        table, str(current[name].express_code), current[name].get(name_field), raws.get(str(current[name].express_code)), current[name].get(CLAIMED_FROM))}
    pool_tax, pool_name = _party_pool(landing, ours, current, coded, rows, fields_of, name_field, foreign, ledger or EXPRESS, kept)
    free_tax, free_name = {}, {}
    for row in free:
        if contracts.tax13(row.tax_id):
            free_tax.setdefault((row.tax_id, contracts.branch5(row.branch_no)), row.name)
        free_name.setdefault(str(row.get(name_field) or "").strip().casefold(), row.name)
    changed, claimed, seen, fresh, renames = 0, set(kept.values()), set(), [], {}
    for raw in contracts.rows(rows):
        item = contracts.party(raw)
        if not _first(seen, item["code"]):
            continue
        values = {**fields_of(item), "express_code": item["code"], "express_company": company, "is_active": 1,
                  "ledger": ledger or EXPRESS, CLAIMED_FROM: None}  # 同 :func:`party_values`
        name = kept.get(item["code"]) or _claim(claimed, lambda: _party_of_code(coded, current, item["code"], values, name_field, claimed, foreign),
                      lambda: _party_of_code(coded, current, _loose(item["code"]), values, name_field, claimed, foreign),
                      lambda: pool_tax.get((item["tax_id"], item["branch"])) if item["tax_id"] else pool_name.get(book_codes.party_key(item["name"])),
                      lambda: free_tax.pop((item["tax_id"], item["branch"]), None) if item["tax_id"] else None,
                      lambda: free_name.pop(item["name"].casefold(), None),
                      lambda: free_name.pop(item["core"].casefold(), None))
        if name:
            row = current.get(name)
            if row is not None and same_name(row.get(name_field), values[name_field]):
                values[name_field] = row.get(name_field)  # 只差空格：留着原来的写法（人打的、或上一版拼的），不改名
            if row is not None and _typed_here(row):
                values.update({key: row.get(key) for key in TYPED[doctype] if not values[key] and row.get(key)})
            if row is not None and _only_renamed(row, values, name_field):
                renames[name] = values[name_field]
            else:
                changed += _upsert(doctype, name, values, row)
        else:
            fresh.append({**values, "express_book": book[:140]})
    changed += _rename(doctype, name_field, renames)
    changed += _insert_new(doctype, fresh)
    return changed + _retire(doctype, [name for name in ours if name not in claimed and _retirable(current.get(name), book_key)],
                             current, lambda row: landing.mark(table, row, row.get(name_field)))


def _party_pool(landing, ours, current, coded, rows, fields_of, name_field, foreign, ledger, recorded) -> tuple:
    """换过现用账套：这本里没认到的 ERP 对方档里，税号 + 分店、或（都没税号的）名称唯一的 ``({(税号, 分店): 档名}, {名称: 档名})``——
    同一家换了编码接着用原来那条，不另建（D-260）。"""
    if not landing.active:
        return {}, {}
    kept, listed = set(recorded.values()), []
    for raw in contracts.rows(rows):
        item = contracts.party(raw)
        listed.append(book_codes.party_key(item["name"]) if not item["tax_id"] else (item["tax_id"], item["branch"]))
        kept.add(_party_of_code(coded, current, item["code"], {**fields_of(item), "ledger": ledger}, name_field, (), foreign))
    found = {}
    for name in ours:
        row = current[name]
        if name not in kept:
            tax = contracts.tax13(row.tax_id)
            found.setdefault((tax, contracts.branch5(row.branch_no)) if tax else book_codes.party_key(row.get(name_field)), []).append(name)
    single = {key: names[0] for key, names in found.items() if key and len(names) == 1 and listed.count(key) == 1}
    return {key: name for key, name in single.items() if isinstance(key, tuple)}, {key: name for key, name in single.items() if isinstance(key, str)}


def _same_party(row, values, name_field, ledger, apart=False) -> bool:
    """编码相同的这一条 ERP 档，和账本里现在这一行是不是同一家（`choices.same_coded_party`，12-27 D-139）：不是就不拿它改写——旧单还挂着
    它，改写了旧单的对方就成了另一家。"""
    face = lambda found: {"name": found.get(name_field), "tax_id": found.get("tax_id")}  # noqa: E731
    return choice_rules.same_coded_party(face(row), face(values), same_book=not apart and (not row.get("ledger") or row.get("ledger") == ledger))


def _coded(ours, current) -> dict:
    """``{编码: [档名]}``：这家公司挂着这个编码的全部档（换过账本、编码换过主人的不止一条），这家的（``ours``）在前、在用的在前，其余早建的
    在前。编码按原样；没有原样相同的才照普通空格认（同 :func:`_mine`）。"""
    found, loose, ours = {}, {}, set(ours)
    for row in sorted(current.values(), key=lambda item: (item.name not in ours, not item.is_active)):
        if row.express_code:
            found.setdefault(row.express_code, []).append(row.name)
            if row.name in ours:
                loose.setdefault(_loose(row.express_code), []).append(row.name)
    return {**loose, **found}


def _party_of_code(coded, current, code, values, name_field, claimed, foreign=()):
    """账本里这一行落到这家公司挂着同一个编码的哪一条：是同一家（:func:`_same_party`）、还没被前面的行认走的第一条。"""
    return next((name for name in coded.get(code) or () if name not in claimed
                 and _same_party(current[name], values, name_field, values["ledger"], name in foreign)), None)


def same_name(current, wanted) -> bool:
    """两个名称只差空白（前缀后有没有空格、多个空格）就算同一个名称。"""
    return "".join(str(current or "").split()).casefold() == "".join(str(wanted or "").split()).casefold()


def _only_renamed(current, values, name_field) -> bool:
    """这一行只有名称变了（1.12.22 起 CC 桌面版报 PRENAM，已同步的档第一次从核心名改成全名，一本账套成千条）。"""
    return _same(current.get(name_field)) != _same(values[name_field]) and \
        not _differs(current, {key: value for key, value in values.items() if key != name_field})


def _rename(doctype, name_field, renames) -> int:
    """只改名称的行直接改这一列（``frappe.db.set_value``，``modified`` 不动），不读出整份、不 ``save``、不逐条留修改记录：
    显示名从 Express 读来、Express 为准；档上没有别的字段跟着名称算（客户 / 供应商的 ``validate`` 只管类型与分店）。
    每 :data:`COMMIT_EVERY` 条提交一次（同 :func:`_written`）。"""
    for name, value in sorted(renames.items()):
        frappe.db.set_value(doctype, name, name_field, value, update_modified=False)
        _written()
    return len(renames)


# ── 商品 ─────────────────────────────────────────────────────────────────────

PRODUCT_FIELDS = ("code", "barcode", "product_name", "base_unit", "unit", "express_stock", "unit_price", "price_set",
                  *SYNC_FIELDS)


def _products(company, book, data, ledger=None, book_key="", landing=None):
    from pearnly_erp_portal.masters import access as master_access
    from pearnly_erp_portal.products import service as products

    units = contracts.unit_names(data)
    by_code, ours, free, current = _mine(PRODUCT, company, [*PRODUCT_FIELDS, "express_book"])
    for row in frappe.db.sql(f"""select unit.parent, unit.unit_name, unit.factor_to_base, unit.source
            from `tabERP Product Unit` unit join `tab{PRODUCT}` product on product.name = unit.parent
            where unit.parenttype = %s and (product.express_company is null or product.express_company = ''
                or product.express_company = %s)
            order by unit.parent asc, unit.idx asc""", (PRODUCT, company), as_dict=True):
        if row.parent in current:  # 与 `_unit_rows` 同一写法，比对时与要写的单位表直接比
            current[row.parent].setdefault("units", []).append(_unit_row(row))
    for row in current.values():
        row.setdefault("units", [])
    if (ledger or EXPRESS) == EXPRESS:   # 换账套让出编码的不是本地档：只照对照、记号、唯一的名称（下面三步）接，不在这里被同名的拿走
        free = [row for row in free if not row.get(CLAIMED_FROM)]
    free_code = {row.code: row.name for row in free if row.code}
    free_name = {}
    for row in free:
        free_name.setdefault(str(row.product_name or "").strip().casefold(), row.name)
    # 条码在这家公司看得到的范围里（本公司的档 + 本地档）不能重（`products.service.taken`）；同一本账套里两件同条码的
    # （Express 允许）后一件不写条码，写过的随写随记
    taken_barcodes = {row.barcode: row.name for row in current.values() if row.barcode}
    in_book = {contracts.product(raw, units)["barcode"] for raw in contracts.rows(data.get("products"))}
    changed, claimed, seen, fresh, landing = 0, set(), set(), [], landing or book_switch.Landing()
    codes = {}
    for raw in contracts.rows(data.get("products")):
        codes.setdefault(str(raw["code"]).strip(), raw)   # 两行同码的认第一行（:func:`_first`）
    kept = landing.recorded("products", {name: row for name, row in current.items() if row.get(master_access.OWNER) == company})
    for name in ours:
        # 写入前从别的那本认领来的，这个编码在这本里是另一件（D-257）：不改写它（旧单挂着它），编码让给这本的那一件，它之后按名称写
        row = current[name]
        code = str(row.express_code)
        here, claimed_there = codes.get(code), not _retirable(row, book_key)
        if kept.get(code) == name:
            continue
        if here and (code in kept or claimed_there and not book_codes.same_item(row.get("product_name"), row.get("barcode"), here)
                     or landing.another("products", code, row.get("product_name"), here, row.get("barcode"), row.get(CLAIMED_FROM), row.get("base_unit"))):
            for one in (code, _loose(code)):
                if by_code.get(one) == name:
                    del by_code[one]
            # 换了现用账套的（D-260）：同「Express 里没有了」一样停用，记下是哪一本的，按名称接得上的下面再启用
            away = {"express_code": None, **({"code": None} if row.get("code") == code else {}),
                    **({CLAIMED_FROM: book_switch.with_code(book_switch.left_with(row.get(CLAIMED_FROM))[0], code)} if claimed_there and row.get("is_active") else {"is_active": 0, CLAIMED_FROM: book_switch.gave_away(
                        book_switch.left_with(row.get(CLAIMED_FROM))[0] or landing.source("products", code, row.get("product_name")), code)})}
            changed += _upsert(PRODUCT, name, away, row)  # loop-query: 只有两本账套撞了编码的那几件
            row.update(away)
    held = set(kept.values())
    pool = book_switch.Pool({name: (row.get("product_name"), row.get("barcode"), row.get("base_unit")) for name, row in current.items()
                             if row.get(master_access.OWNER) == company and str(row.express_code or "") not in codes} if landing.active else {},
                            [(raw.get("name"), raw.get("barcode"), contracts.product(raw, units)["base_unit"]) for raw in (codes.values() if landing.active else ())], book_codes.item_key)
    back = {}   # 以前从这本让出编码的：换回来照原来的编码认回（两件同名的也不另建）
    for name, row in current.items():
        code = landing.left_here(row.get(CLAIMED_FROM)) if row.get(master_access.OWNER) == company and not row.express_code else ""
        if code:
            back.setdefault(code, []).append((name, row.get("product_name"), row.get("barcode"), row.get("base_unit")))
    claimed.update(held)
    for code in back:   # 全部先认完再按名称接：排在前面的同名的不会先拿走
        if code in codes and code not in kept and by_code.get(code, by_code.get(_loose(code))) in (None, *claimed):
            item = contracts.product(codes[code], units)
            name = landing.returning({code: [row for row in back[code] if row[0] not in claimed]}, code, item["name"], item["barcode"], item["base_unit"])
            if name:
                kept[code] = name
                claimed.add(name)
    for code, rows in back.items():   # 写进这本时另建的那条，这本的编码已有自己的档：停用（结存清成 0），下次写进这本再用它
        for name, *_face in rows:
            if code in kept and name not in claimed and current[name].get("is_active"):
                aside = {"is_active": 0, CLAIMED_FROM: book_switch.gave_away(book_key, code)}
                changed += _upsert(PRODUCT, name, aside, current[name])  # loop-query: 只有两本账套撞了编码的那几件
                current[name].update(aside)
    for raw in contracts.rows(data.get("products")):
        item = contracts.product(raw, units)
        if not _first(seen, item["code"]):
            continue
        name = kept.get(item["code"]) or _claim(claimed, lambda: by_code.get(item["code"]), lambda: by_code.get(_loose(item["code"])),
                      lambda: pool.find(item["name"], item["barcode"], item["base_unit"]),
                      lambda: free_code.pop(item["code"], None),
                      lambda: free_name.pop(item["name"].casefold(), None))
        values = {**product_values(company, item, ledger), CLAIMED_FROM: None}
        if name and current[name]["units"]:
            values["units"] += ticket_units.kept_packs(current[name], item, raw, contracts.rows(data.get("units")))
        moved = name and (name in pool.rows or item["code"] in kept) and (current[name].get("code") or "") in ("", str(current[name].express_code or ""))   # 编码跟着账本走的那条换了编码
        if (not name or moved) and not products.taken("code", item["code"], owner=company, exclude=name):
            # 问库而不是在内存里比：按库的排序规则比（泰文声调符号等会被当成一样），内存逐字比会漏
            values["code"] = item["code"]
        if not item["barcode"]:
            # 人填的条码在账本里挂在另一件上的不留：留着就一直占着，那一件拿不到，扫出来是错的物料
            if not name or not _typed_here(current[name]) or current[name].get("barcode") in in_book:
                values["barcode"] = None
        elif taken_barcodes.get(item["barcode"], name) == name:
            values["barcode"] = item["barcode"]
            taken_barcodes[item["barcode"]] = name or ("new", item["code"])
        if name:
            changed += _upsert(PRODUCT, name, values, current.get(name))
        else:
            fresh.append({**values, "express_book": book[:140], "origin": ORIGINS[ledger or EXPRESS]})
    changed += _insert_new(PRODUCT, fresh)
    return changed + _retire(PRODUCT, [name for name in ours if name not in claimed and _retirable(current.get(name), book_key)],
                             current, lambda row: landing.mark("products", row, row.get("product_name")) if row.express_code else {})


def product_values(company, item, ledger=None) -> dict:
    """一行 Express 存货（`contracts.product` 的样子）→ ERP 商品要写的字段（编码、条码另按占用情况定）：落库与写入前认领同一份。
    售价完全照 Express（空就清空）。"""
    return {"product_name": item["name"], "base_unit": item["base_unit"], "unit": item["unit"],
            "units": [{"unit_name": row["unit_name"], "factor": str(contracts.d(row["factor"]).normalize())}
                      for row in item["units"]],
            "express_code": item["code"], "express_company": company,
            "express_stock": int(item["stock"]), "is_active": 1, "ledger": ledger or EXPRESS,
            "unit_price": float(item["price"] or 0), "price_set": 1 if item["price"] else 0}


# ── 写入前按账套认领单件（`products.book_match`）────────────────────────────────

CLAIM_LOCK = "erp-express-claim"


def claim(doctype, company, book, values) -> str | None:
    """这家公司在 ERP 里还没有、本单账套里有的一件档（商品 / 客户 / 供应商）：按「这家公司 + Express 编码」认已有的那条（停用的启用），
    没有就照落库同一套字段建一条（带归属公司与 Express 编码，之后现用账套落库按码认它，不另建）。
    同一时刻两路认同一件只建一条（按公司 + 编码加锁）。回 ERP 档名；建不了（字段校验不过）回 None。"""
    from pearnly_core.execution import state as pearnly_state

    code = str(values.get("express_code") or "")
    if doctype not in (PRODUCT, CUSTOMER, SUPPLIER) or not code or not company:
        return None
    from redis.exceptions import LockError

    store = pearnly_state.store()
    try:
        with store.lock(store.make_key(f"{CLAIM_LOCK}:{doctype}:{company}:{code}"), timeout=60, blocking_timeout=30):
            return _claim_locked(doctype, company, book, values, code)
    except LockError:
        return None  # 同一件另一路正在认领、等太久：这次当没认出，下一次判定再认（那一路建好的按码认到）


def _claim_locked(doctype, company, book, values, code):
    used = _recorded_for(doctype, company, book, values, code)
    if used:
        return used
    apart = values.get("ledger") in (None, "", EXPRESS) and book_codes.several(frappe.db.get_value(COMPANY, company, ["tax_id", "branch"], as_dict=True))
    name = _claimed(doctype, company, code, values, apart)
    mark, key = str(frappe.db.get_value(doctype, name, CLAIMED_FROM) or "") if name else "", str((book or {}).get("key") or "")[:140]
    if not apart and mark.startswith(book_switch.AWAY) and book_switch.left_with(mark)[0] != key:   # 那本从名单撤掉了、只剩一本的也分得开（D-260）
        apart = True
        if doctype != PRODUCT:
            name, mark = _claimed(doctype, company, code, values, apart), ""
    if name and apart and doctype == PRODUCT and not _same_product(name, values):
        # 这家公司的另一本里，这个编码是别的物料，或同名、库存单位不同的（D-257、D-260）：不拿那一件当它。编码留给那一件，这里建一条不带编码的，写账时按名称在这本里找
        name, mark, values = _apart_already(company, book, values), "", {field: value for field, value in values.items() if field != "express_code"}
    if not name and doctype == PRODUCT:   # 上次为这本另建、换回这本时让出编码的那条：接着用
        name = _apart_already(company, book, values)
    if name:
        active = frappe.db.get_value(doctype, name, "is_active")
        if not active:
            frappe.db.set_value(doctype, name, "is_active", 1, update_modified=False)
        # 换本时停用的又用上了：记回是这一本认领的，下一次同步不再停用。旧版停用的没有记号，写的不是现用那本的同样要记
        if key and (mark.startswith(book_switch.AWAY) or doctype == PRODUCT and apart and not active and key != book_switch.last_landed(company)
                    and not frappe.db.get_value(doctype, name, CLAIMED_FROM)):
            frappe.db.set_value(doctype, name, CLAIMED_FROM, key, update_modified=False)
        return name
    record = {key: value for key, value in values.items() if key != "units"}
    record["express_book"] = str((book or {}).get("label") or (book or {}).get("key") or "")[:140]
    record[CLAIMED_FROM] = (key if record.get("express_code") else book_switch.with_code(key, code)) or None   # 不带编码另建的那件记着它在那本里的编码
    if doctype == PRODUCT:
        record["origin"] = ORIGINS.get(record.get("ledger"), "express")
    doc = frappe.get_doc({"doctype": doctype, **record})
    for row in values.get("units") or []:
        doc.append("units", {"unit_name": row["unit_name"], "factor_to_base": float(row["factor"])})
    doc.flags.express_sync = True
    made = None
    with _whole("ERP Express master claim failed"):
        doc.insert(ignore_permissions=True)
        made = doc.name
    return made


def _recorded_for(doctype, company, book, values, code) -> str | None:
    """这一本以前当现用账套时，这个编码用的就是 ERP 这件物料（`book_records`），名称与库存单位现在也还对得上：接着用它，不另建（D-260）。"""
    from pearnly_erp_portal.masters import access as master_access

    key = str((book or {}).get("key") or "")
    if doctype != PRODUCT or values.get("ledger") not in (None, "", EXPRESS):
        return None
    name, made = ((book_records.load(company, key).get("products") or {}).get(code) or ("", ""))[:2]
    row = frappe.db.get_value(PRODUCT, name, ["creation", "express_code", "is_active", CLAIMED_FROM, master_access.OWNER], as_dict=True) if name else None
    if not row or str(row.creation) != made or row.get(master_access.OWNER) != company or not _same_product(name, values):
        return None
    if row.express_code and row.express_code != code and any(str(raw["code"]).strip() == row.express_code for raw in contracts.rows((facts.load(key) or {}).get("products"))):
        return None   # 它现在挂着现用那本的编码，写账先按编码认：那个编码在这本里另有一件，会写成那一件
    if not row.is_active:   # 换本时停用的又用上了：记回是这一本认领的，下一次同步不再停用。身上还挂着别的那本的编码的去掉，不然会当成这一本的
        same = row.express_code == code
        frappe.db.set_value(PRODUCT, name, {"is_active": 1, CLAIMED_FROM: key if same else book_switch.with_code(key, code),
                                            **({} if same else {"express_code": None})}, update_modified=False)  # overwrite-ok: 写的是这次认领的账套键与编码，不是由读出的值算的；同一编码的认领有 Redis 锁排队
    return name


def _apart_already(company, book, values) -> str | None:
    """上一次为这一本另建的那件（没有编码、记着这一本、名称相同）：接着用，不一次次再建。"""
    from pearnly_erp_portal.masters import access as master_access

    key, code = str((book or {}).get("key") or "")[:140], str(values.get("express_code") or "")
    if not key:
        return None
    mine = {master_access.OWNER: company, CLAIMED_FROM: ["like", f"%{key}%"], "express_code": ["is", "not set"]}
    rows = frappe.get_all(PRODUCT, filters=mine, fields=["name", "product_name", "base_unit", CLAIMED_FROM], order_by="creation asc", limit_page_length=0)  # bounded: 撞了编码的那几件
    # 记着原编码的，编码也要对（同名的几件分得开）；没记的只看名称
    same = [row for row in rows if book_codes.same_name(row.product_name, values.get("product_name")) and book_switch.Pool._same_unit(row.get("base_unit"), values.get("base_unit")) and book_switch.left_with(row.get(CLAIMED_FROM))[1] in ("", code)]
    name = next((row.name for row in same if book_switch.left_with(row.get(CLAIMED_FROM))[1] == code), same[0].name if same else None)
    if name:   # 换账套让出编码的那件又用上了：记回是这一本认领的，之后停用、对齐结存照认领来的算（D-260）
        frappe.db.set_value(PRODUCT, name, CLAIMED_FROM, book_switch.with_code(key, code), update_modified=False)
    return name


def _same_product(name, values) -> bool:
    """名称（条码）对得上、库存单位也一样：单位不同的接着用，落库时会把那件的单位改掉，结存、均价就都错了。"""
    row = frappe.db.get_value(PRODUCT, name, ["product_name", "barcode", "base_unit"], as_dict=True) or {}
    return book_codes.same_item(row.get("product_name"), row.get("barcode"), {"name": values.get("product_name"), "barcode": values.get("barcode")}) and \
        book_switch.Pool._same_unit(row.get("base_unit"), values.get("base_unit"))


def _claimed(doctype, company, code, values, apart=False):
    """``apart``：这家公司名下不止一本账套，同一个编码在各本里可以是不同的家（D-257）：没有税号可比的，名称对得上才算。"""
    from pearnly_erp_portal.masters import access as master_access

    title = {CUSTOMER: "customer_name", SUPPLIER: "supplier_name"}.get(doctype)
    for value in dict.fromkeys((code, _loose(code))):
        if title:  # 客户、供应商：同码的可能是换账本以前的另一家（同落库 :func:`_same_party`）
            rows = equal_rows.rows(doctype, "express_code", value, {master_access.OWNER: company},
                                   ["name", "is_active", "ledger", "tax_id", title], order_by="is_active desc, creation asc")
            name = next((row["name"] for row in rows if _same_party(row, values, title, values.get("ledger") or EXPRESS, apart)), None)
            if name:
                return name
            continue
        name = equal_rows.first(doctype, "express_code", value, {master_access.OWNER: company}, order_by="creation asc")
        if name:
            return name
    return None


def party_values(doctype, company, item, ledger=None) -> dict:
    """一行 Express 客户 / 供应商（`contracts.party` 的样子）→ ERP 档要写的字段（同落库）。"""
    from pearnly_erp_portal.masters import access as master_access

    fields_of = _customer_fields if doctype == CUSTOMER else _supplier_fields
    return {**fields_of(item), "express_code": item["code"], master_access.OWNER: company, "is_active": 1,
            "ledger": ledger or EXPRESS}


# ── 仓库与库存 ───────────────────────────────────────────────────────────────


def _warehouses(company, book, data, ledger=None, landing=None):
    """这家公司的仓库按 Express 仓库码建 / 认领 / 改名 / 停用：回 (``{仓库码: ERP 仓库}``, 改动条数)。
    第一次同步时，这家公司唯一一个没编码的仓库认作 Express 的主仓（ERP 开户自带一个仓库）。"""
    existing = frappe.get_all(WAREHOUSE, filters={"company": company},
                              fields=["name", "warehouse_name", "express_code", "express_book", "is_active", "creation"],
                              order_by="creation asc, name asc", limit_page_length=0)   # 同名的几条按先后接，先建的在前
    by_code = {row.express_code: row.name for row in reversed(existing) if row.express_code}   # 同码几条的认先建的那条
    free = [row for row in existing if not row.express_code]
    free_name = {}
    for row in free:
        free_name.setdefault(str(row.warehouse_name or "").strip().casefold(), []).append(row.name)
    main = str((data.get("settings") or {}).get("mainloc") or "").strip()
    recorded = landing.recorded("warehouses", {row.name: row for row in existing}) if landing else {}
    found, changed = {}, _give_way(WAREHOUSE, "warehouse_name", "warehouses", existing, by_code, free_name, data, landing, recorded)
    for raw in contracts.rows(data.get("warehouses")):
        # Express 仓库码（LOCCOD）最多 4 位；MR.ERP 仓库码照原样
        code = str(raw["code"]).strip()[:4 if (ledger or EXPRESS) == EXPRESS else 20]
        if code in found:
            continue  # 两行同码的认第一行，同物料、部门（:func:`_first`）
        label = str(raw.get("name") or raw["code"]).strip()[:140]
        name = recorded.get(code) or by_code.get(code) or _next_named(free_name, label)
        if not name and code == main and len(free) == 1 and any(free[0].name in names for names in free_name.values()):
            name = free[0].name
            free_name = {key: [one for one in names if one != name] for key, names in free_name.items()}
        changed += _upsert(WAREHOUSE, name, {"warehouse_name": label, "express_code": code, "express_book": book[:140],
                                             "company": company, "is_active": 1, "ledger": ledger or EXPRESS})
        found[code] = name or frappe.db.get_value(WAREHOUSE, {"company": company, "express_code": code}, "name")
    kept = set(found.values())   # 换了编码按名称接上的那几个，原来的编码这本里没有，不停用
    changed += _retire(WAREHOUSE, [name for code, name in by_code.items() if code not in found and name not in kept])
    return {code: name for code, name in found.items() if name}, changed


def _add_named(by_name, label, name) -> None:
    names = by_name.setdefault(str(label or "").strip().casefold(), [])
    if name not in names:
        names.append(name)


def _next_named(by_name, label) -> str | None:
    """叫这个名称、还没被接走的第一条（同名的几条一条接一条，不另建）。"""
    names = by_name.get(str(label).strip().casefold())
    return names.pop(0) if names else None


def _give_way(doctype, title, table, existing, by_code, by_name, data, landing, recorded=None) -> int:
    """仓库、部门：换过现用账套，编码在这本里是另一个的（D-260）：ERP 那条不改名，让出编码、停用；编码在这本里没有的与让出来的都可以按名称接上
    （改 ``by_code``、``by_name``）。两边都是主仓的算同一个。回改了几条。"""
    left, recorded = {row.name: landing.left_behind(row) for row in existing} if landing else {}, recorded or {}
    if landing is None or not landing.active and not any(left.values()) and not recorded:
        return 0
    rows, changed = {}, 0
    for raw in contracts.rows(data.get(table)):
        rows.setdefault(str(raw["code"]).strip(), raw)
    for row in existing:
        code = str(row.express_code or "")
        if not landing.active and not left[row.name] and recorded.get(code, row.name) == row.name:
            continue
        if not code:   # 以前让出编码的，换回来按名称接上，不越建越多
            _add_named(by_name, row.get(title), row.name)
        if not code or by_code.get(code) != row.name:
            continue
        here = rows.get(code)
        if here and recorded.get(code, row.name) == row.name and (code in recorded or not landing.another(table, code, row.get(title), here, claimed_from=left[row.name]) or doctype == WAREHOUSE and landing.both_main(code, row.get(title))):
            continue
        _add_named(by_name, row.get(title), row.name)
        if here:
            del by_code[code]
            away = {"express_code": None, "is_active": 0}
            if doctype == DEPARTMENT:  # 部门代码在一家公司里不能重：让出来的换一个
                used = {str(one.get("department_code") or "") for one in existing} | set(rows)
                away["department_code"] = next(f"{code}-{n}" for n in range(1, len(used) + 2) if f"{code}-{n}" not in used)
            changed += _upsert(doctype, row.name, away)  # loop-query: 只有两本账套撞了编码的那几个
            row.update(away)
    held = set(recorded.values())   # 对照里的那几条只给自己的编码：不让别的编码、同名的接走
    for code in [code for code, name in by_code.items() if name in held and recorded.get(code) != name]:
        del by_code[code]
    for label, names in by_name.items():
        by_name[label] = [name for name in names if name not in held]
    return changed


DEPARTMENT = "ERP Department"


def _departments(company, book, data, ledger=None, landing=None):
    """这家公司的部门按账本的部门码建 / 认领 / 改名 / 停用（同 :func:`_warehouses`）：回改动条数。
    读回的结果里没有 ``departments`` 这一键（旧版 CC 桌面版、MR.ERP 整读还没带）→ 一条不动，更不按「账本里没有了」停用。
    认领：没接账本时自己建的部门，代码与账本的一样就认作同一个（接上账本后不出现两条同码）。"""
    if not isinstance(data.get("departments"), list):
        return 0
    limit = 4 if (ledger or EXPRESS) == EXPRESS else 20  # Express 部门码（ISTAB.TYPCOD）最多 4 位；MR.ERP 照原样
    fields = ["name", "department_code", "department_name", "name_alt", "short_name", "is_active", "ledger",
              "express_code", "express_book", "company", "creation"]
    existing = frappe.get_all(DEPARTMENT, filters={"company": company},  # bounded: 一家公司的部门，后台落库要整份比对
                              fields=fields, order_by="creation asc, name asc", limit_page_length=0)
    current = {row.name: row for row in existing}
    by_code = {row.express_code: row.name for row in reversed(existing) if row.express_code}   # 同码几条的认先建的那条
    local = {row.department_code: row.name for row in existing if not row.express_code}
    named = {}
    kept = set()
    recorded = landing.recorded("departments", current) if landing else {}
    found, changed = set(), _give_way(DEPARTMENT, "department_name", "departments", existing, by_code, named, data, landing, recorded)
    for raw in contracts.rows(data.get("departments")):
        code = str(raw["code"]).strip()[:limit]
        if not code or code in found:
            continue
        found.add(code)
        name = recorded.get(code) or by_code.get(code) or _next_named(named, raw.get("name") or code) or local.pop(code, None)
        kept.add(name)
        values = {"department_code": code, "department_name": str(raw.get("name") or code).strip()[:140],
                  "express_code": code, "express_book": book[:140], "company": company, "is_active": 1,
                  "ledger": ledger or EXPRESS}
        # 第二名称、简称：读回的结果带了才写（旧版只报代码与名称，不拿空值盖掉已有的）
        for key, source, length in (("name_alt", "name2", 140), ("short_name", "short", 30)):
            if raw.get(source) is not None:
                values[key] = str(raw.get(source) or "").strip()[:length]
        changed += _upsert(DEPARTMENT, name, values, current.get(name) if name else None)
    changed += _retire(DEPARTMENT, [name for code, name in by_code.items() if code not in found and name not in kept], current)
    return changed


# 库存对齐只叠加「接上之后开始、还没写成」的单（主会话 11-01）：各类写进 Express 的单按来源类型找回单据
WRITTEN_SOURCES = {"ERP Sales Document": "ERP Sales Document", "purchase": "Purchase Document", "stock_entry": "ERP Stock Entry"}
STOCK_COUNT = "ERP Stock Count"
STOCK_ENTRY = "ERP Stock Entry"
COUNT_REF, VOID_REF, SALE_REFS = "count", "void", ("sale", "refund")
WRITTEN_STATES = ("written", "mismatch", "handled")  # 含人标记「已在 Express 手工处理」的收银日汇总 / 退货单
# 不算 ERP 自己的变动：同步调整本身、期初（Express 有自己的期初，接了 Express 的公司不在 ERP 录期初）
NOT_ERP_MOVES = (SYNC_REASON, "opening")
KNOWN_REFS = (*NOT_ERP_MOVES, *WRITTEN_SOURCES, COUNT_REF, VOID_REF, *SALE_REFS)


def since_of(company):
    """这家公司的「接上时刻」：Express 或 MR.ERP；没接上回 None。"""
    return push.linked_at(company) or _mrerp_linked_at(company)


def unwritten_state(row) -> bool:
    """单据停在还没写进账本的状态，单上也没有写成过的记录。"""
    return row.get("ledger_state") in contracts.PENDING_STATES and not contracts.landed(row.get("ledger_state"), row.get("ledger_reason"), row.get("ledger_docnum"))


def voiding_book(company, book_key):
    """系统作废只有 Express 有：公司现在接的是 Express 才回现用那本的键（空 = 没记过），改接了 MR.ERP 的回 ``None``。"""
    return book_key if push.linked_at(company) else None


def voiding_here(row, book_key) -> bool:
    """系统正在现用这一本里排队作废的出入库单。``book_key``：:func:`voiding_book`（空 = 没记过，当成就是这本；``None`` = 现在不接 Express）；
    写在另一本、或公司改接 MR.ERP 以前写进 Express 的，作废不动现用的账本。"""
    if book_key is None:
        return False
    return row.get("ledger_void_state") == contracts.QUEUED and contracts.landed(row.get("ledger_state"), row.get("ledger_reason"), row.get("ledger_docnum")) \
        and (not book_key or (row.get("ledger_book") or book_key) == book_key)


def _documents(company) -> dict:
    """写账本的几种单，这家公司的怎么筛：采购、销售单上记着公司，出入库单、盘点按公司的全部仓。"""
    here = {"warehouse": ["in", frappe.get_all(WAREHOUSE, filters={"company": company}, pluck="name", limit_page_length=0) or [""]]}  # bounded: 一家公司的仓
    return {"Purchase Document": {"company": company}, "ERP Sales Document": {"company": company}, STOCK_ENTRY: here, STOCK_COUNT: here}


def written_documents(company) -> dict:
    """同上，加收银日汇总。"""
    return {**_documents(company), "ERP POS Day Summary": {"company": company}}


def _pending(company, products, warehouses, others=None, book_key="", own=None):
    """还没进 Express 的 ERP 库存变动：``{(存货码, 仓库码): 带符号基本单位数量}``（出入库第一期 10-25；口径主会话 11-01 统一）。

    只叠加开始时刻不早于这家公司「接上时刻」（`push.linked_at`）、还没写成的单；更早开始的一律不叠加，接上后 ERP 结存以 Express
    为准（接上前在 ERP 做的出入库 / 盘点 / 收银 / 采购 / 销售不补进 Express）：
    - 采购单、销售记录、出入库单、盘点调整：排队中 / 停下 / 失败的（只有接上之后开始的单才会排上，`push.started_linked`）；停下、但单上有写成过的
      记录的不算（`contracts.landed`）；
    - 收银小票：接上之后卖的、还没进写成的日汇总 / 退货单；
    - 作废冲销：原单叠加了的照算（正好抵消），没叠加的不算。单上有写成过的记录的，原单和冲销都不算：接上后结存以账本为准，账本里还有它就
      跟着有（主会话 12-30，D-270 / D-272 / D-273）。唯一例外是系统正在现用这本里排队作废的出入库单（:func:`voiding_here`），冲销照算；作废没做成的
      （MR.ERP 没有自动作废，都停在这里）跟着账本，等人在账本里作废；
    - 写进别的那本账套的单（``own`` 是现用这本，`own_book.OwnBook`；没给的不分）不管写没写成都不叠加，连同它的冲销：结存只反映现用账套（用户 12-30，D-277）；
    - 其余来源（手工调整等，从不写进 Express）：接上之后的照算；同步调整本身、期初不算。
    没接上（没有接上时刻）的公司不叠加。原来出入库 / 盘点 / 小票接上前的单也永久叠加、采购 / 销售 / 期初却被覆盖，口径不一。"""
    since = since_of(company)
    own = own or own_book.OwnBook("")
    book_key = voiding_book(company, book_key)
    code_of = {**(others or {}), **{name: code for code, name in products.items()}}   # ``others``：同码的另外几条 ``{档名: 编码}``，它们身上没写的单也算在这个编码上
    loc_of = {name: code for code, name in warehouses.items()}
    if not code_of or not loc_of or not since:
        return {}
    pending = {}

    def add(rows, sign=1):
        for row in rows:
            key = (code_of.get(row.product), loc_of.get(row.warehouse))
            if key[0] and key[1]:
                pending[key] = pending.get(key, Decimal(0)) + sign * contracts.d(row.qty)

    scope = [["warehouse", "in", list(loc_of)], ["product", "in", list(code_of)], ["creation", ">=", since]]

    def moved(ref_type, names, ever=False):
        """``ever``：不看流水的时刻，只给接上之后排的单——接上时刻可能就是它提交时记的、流水早一刹那（`push.link_now`，12-30）。"""
        if not names:
            return []
        return frappe.get_all(stock.MOVEMENT,  # bounded: 按品 × 仓分组求和
                              filters=(scope[:2] if ever else scope) + [["ref_type", "in" if isinstance(ref_type, tuple) else "=", ref_type],
                                               ["ref_id", "in", names]],
                              fields=["ref_id", "product", "warehouse", {"SUM": "qty_base", "as": "qty"}],
                              group_by="ref_id, product, warehouse", order_by="", limit_page_length=0)

    # 出入库单 / 盘点按这家公司的全部仓找：单头的仓没有编码、行上的仓有编码的也要算（流水再按有编码的仓取）
    mine = _documents(company)
    counted = set()   # 原单已叠加的：它们的冲销才跟着算

    def overlay(ref_type, names, ever):
        rows = moved(ref_type, names, ever)
        # 流水早于接上时刻的没叠加，之后才作废的冲销也不能算
        counted.update(row.ref_id for row in rows)
        add(rows)

    def unwritten(doctype):
        """还没写成的单 → （接上之后排的, 其余）：其余的（断开前写失败的）按流水的时刻，早于接上时刻的不叠加（12-30）。"""
        rows = frappe.get_all(doctype, filters={**mine[doctype], "ledger_state": ["in", contracts.PENDING_STATES]},
                              fields=["name", push.QUEUED_AT, "ledger_state", "ledger_reason", "ledger_docnum", "ledger_book", own_book.DATES[doctype]], limit_page_length=0)  # bounded: 还没写成的单
        rows = [row for row in rows if unwritten_state(row) and not own.other(doctype, row)]
        late = [row.name for row in rows if row.get(push.QUEUED_AT) and frappe.utils.get_datetime(row[push.QUEUED_AT]) >= since]
        return late, [row.name for row in rows if row.name not in set(late)]

    for ref_type, doctype in WRITTEN_SOURCES.items():
        for names, ever in zip(unwritten(doctype), (True, False)):
            overlay(ref_type, names, ever)
    # 盘点生成的出入库单不逐张写，整份盘点轧差写一张 TK：盘点还没写成，它生成的单就都算（验收 10-25）
    for counts, ever in zip(unwritten(STOCK_COUNT), (True, False)):
        entries = frappe.get_all(STOCK_ENTRY, filters={"ref_type": COUNT_REF, "ref_id": ["in", counts]},  # bounded: 这些盘点的单
                                 pluck="name", limit_page_length=0) if counts else []
        overlay(COUNT_REF, entries, ever)
    # 收银小票（B3a / B3b）：接上之后卖的、不在写成的日汇总 / 退货单里的
    receipts = frappe.db.sql(f"""SELECT m.ref_id, m.product, m.warehouse, SUM(m.qty_base) AS qty, MAX(s.sold_at) AS sold_at, MAX(d.day) AS day, MAX(d.ledger_book) AS ledger_book FROM `tab{stock.MOVEMENT}` m
            JOIN `tabERP Sale` s ON s.name = m.ref_id LEFT JOIN `tabERP POS Day Summary` d ON d.name = s.express_summary
            WHERE m.ref_type IN %(sales)s AND s.sold_at >= %(since)s AND m.creation >= %(since)s
            AND COALESCE(d.ledger_state, '') NOT IN %(written)s
            AND NOT (COALESCE(d.ledger_state, '') = %(held)s AND COALESCE(d.ledger_reason, '') IN %(landed)s)
            AND m.warehouse IN %(warehouses)s AND m.product IN %(products)s GROUP BY m.ref_id, m.product, m.warehouse""",
                             {"sales": SALE_REFS, "since": since, "written": WRITTEN_STATES, "held": contracts.HELD, "landed": contracts.LANDED_REASONS,
                              "warehouses": tuple(loc_of),
                              "products": tuple(code_of)}, as_dict=True)
    receipts = [row for row in receipts if not own.key or not own.other(push.POS_DAY if row.get("day") else own_book.SALE, row)]
    counted.update(row.ref_id for row in receipts)
    add(receipts)
    # 作废冲销：原单叠加了的才算，另加系统正在这本里排队作废的出入库单（见上面的说明）
    voids = frappe.get_all(stock.MOVEMENT, filters=scope + [["ref_type", "=", VOID_REF]],  # bounded: 接上之后的冲销按原单分组
                           fields=["ref_id", "product", "warehouse", {"SUM": "qty_base", "as": "qty"}],
                           group_by="ref_id, product, warehouse", order_by="", limit_page_length=0)
    rest = sorted({row.ref_id for row in voids if row.ref_id and row.ref_id not in counted})
    if rest:
        counted.update(row.name for row in frappe.get_all(STOCK_ENTRY, filters={"name": ["in", rest], "ledger_void_state": contracts.QUEUED},  # bounded: 这些原单
                                                          fields=["name", "ledger_state", "ledger_reason", "ledger_docnum", "ledger_book", "ledger_void_state"],
                                                          limit_page_length=0) if voiding_here(row, book_key))
    add([row for row in voids if row.ref_id in counted])
    # 从不写进 Express 的其余来源（手工调整、没有来源的）：接上之后的照算
    for row in frappe.get_all(stock.MOVEMENT, filters=scope,  # bounded: 按品 × 仓 × 来源类型分组求和
                              fields=["product", "warehouse", "ref_type", {"SUM": "qty_base", "as": "qty"}],
                              group_by="product, warehouse, ref_type", order_by="", limit_page_length=0):
        if (row.ref_type or "") not in KNOWN_REFS:
            add([row])
    return pending


def _mrerp_linked_at(company):
    """接 MR.ERP 的公司的「接上时刻」（选账套时记，`mrerp.catalog.choose`）：之后开始、还没写成的单同样叠加。"""
    row = frappe.db.get_value(COMPANY, company, ["mrerp_enabled", "mrerp_linked_at"], as_dict=True) if company else None
    return frappe.utils.get_datetime(row.mrerp_linked_at) if row and row.mrerp_enabled and row.mrerp_linked_at else None


def stock_differences(products, stock_rows) -> dict:
    """Express 自己对不上的存货：全仓结存 STMAS.MREMBAL ≠ 各仓 STLOC 合计 → ``{存货码: (各仓合计, 全仓结存)}``。
    这种存货 ERP 不按 Express 抹（抹到哪个仓都不对），进公司页的差异清单（只列不拦）。旧版 CC 桌面版不交 ``balance``，不核。"""
    per_location = {}
    for row in stock_rows or []:
        if isinstance(row, dict) and str(row.get("code") or "").strip():
            code = str(row["code"]).strip()
            per_location[code] = per_location.get(code, Decimal(0)) + contracts.d(row.get("qty"))
    out = {}
    for row in products or []:
        if not isinstance(row, dict) or row.get("kind") != "stock" or row.get("balance") in (None, ""):
            continue
        code = str(row.get("code") or "").strip()
        total, balance = per_location.get(code, Decimal(0)), contracts.d(row["balance"])
        if code and abs(total - balance) > TOL:
            out[code] = (total, balance)
    return out


def _kept_products(company) -> dict:
    """这家公司从账本同步来、账本管着结存的库存品（编码在公司内唯一）。"""
    return {"express_company": company, "express_code": ["is", "set"], "express_stock": 1}


def _homes(rows) -> dict:
    """``{编码: 结存记在哪一条上}``：同码几条的（退过旧版留下的，D-260）记在用着的、先建的那条，同落库认档（:func:`_mine`）；其余的清成 0。
    ``rows`` 按先建的在前。"""
    homes = {}
    for row in sorted(rows, key=lambda item: not item.is_active):
        homes.setdefault(row.express_code, row.name)
    return homes


def _given_way(company) -> dict:
    """换了现用账套、编码让给别的物料而停用的那几件（:func:`_products`，D-260）。"""
    from pearnly_erp_portal.masters import access as master_access

    return {master_access.OWNER: company, "express_code": ["is", "not set"], CLAIMED_FROM: ["like", book_switch.AWAY + "%"], "is_active": 0}


GIVEN_WAY_FIELDS = ("name", "product_name", "barcode", "base_unit", CLAIMED_FROM)


def _uncoded(company) -> dict:
    """写进别的那本时用着的那几件库存品：编码让给了别的物料，只记着它在哪一本（:func:`_claim_locked`、:func:`_recorded_for`）。"""
    from pearnly_erp_portal.masters import access as master_access

    return {master_access.OWNER: company, "express_code": ["is", "not set"], CLAIMED_FROM: ["is", "set"], "is_active": 1, "express_stock": 1}


def _left_places(company, warehouses, landing) -> list:
    """换过现用账套：这本里没有、已停用的那几个账本仓库。里面从账本同步来的结存是上一本的，不清掉会和这本的重复计（D-260）。"""
    rows = frappe.get_all(WAREHOUSE, filters={"company": company, "is_active": 0, "express_book": ["is", "set"]}, fields=["name", "is_active", "express_book"], limit_page_length=0)  # bounded: 一家公司的仓
    # 没算作换本的，也看停用着的仓是不是另一本留下的：换到一半（库存已记、还没记完）断了，名单又回到原来只有的那本
    return [row.name for row in rows if row.name not in set(warehouses.values()) and (landing.active or landing.left_behind(row))]


def adjust(company, product, warehouse, qty, mark) -> None:
    """一笔同步调整流水（对齐与 `stock_keep` 同一种）；``mark`` 是幂等键，同一个再来不重复记。"""
    stock.apply_movement(product=product, warehouse=warehouse, movement_type=stock_contracts.ADJUST, qty=float(qty), posting_date=nowdate(),
                         ref_type=SYNC_REASON, reason=SYNC_REASON, client_uuid=mark[:140], internal=True, allow_inactive=True, company=company, system=True)


def _stock(company, warehouses, stock_rows, differences=None, left=(), landing=None):
    """ERP 结存对齐 Express：每个（Express 存货 × Express 仓库）差多少记一笔调整流水（库存只到仓库，11-19）。回调整的笔数。
    只认这家公司同步来的库存品（编码在公司内唯一）。``differences``（:func:`stock_differences`）里的存货 Express 自己对不上，
    不动 ERP 的数。"""
    if not warehouses:
        return 0
    rows = frappe.get_all(PRODUCT, filters=_kept_products(company),
                          fields=["name", "express_code", "is_active"], order_by="creation asc, name asc", limit_page_length=0)
    products = _homes(rows)
    # 往另一本写票用到、在这本里没有编码的：这本里没有它，结存只剩没写进账本的单（各给一个只在这里用的编码），写进去就清成 0
    uncoded = {row.name for row in frappe.get_all(PRODUCT, filters=_uncoded(company), fields=["name"], limit_page_length=0)} - {row.name for row in rows}  # bounded: 撞了编码、又往另一本写过票的那几件
    products.update({"\0" + name: name for name in uncoded})
    skipped = {row.name for row in rows if row.express_code in (differences or {})}
    given_way = frappe.get_all(PRODUCT, filters=_given_way(company), fields=list(GIVEN_WAY_FIELDS), limit_page_length=0)  # bounded: 换账套让出编码的那几件
    others = {row.name: row.express_code for row in rows}
    for row in given_way:   # 写进这本时另建、现在停用的那件，记着它在这本里的编码：编码此刻还是它的，它身上没写进账本的单也算在这个编码上
        there, code = book_switch.left_with(row.get(CLAIMED_FROM))
        if landing and landing.book_key and there == landing.book_key and code in products and \
                landing.still(code, row.get("product_name"), row.get("barcode"), row.get("base_unit")):  # loop-query: 不查库，看的是已读回的资料
            others[row.name] = code
    targets = contracts.stock_targets(stock_rows, _pending(company, products, warehouses, others, landing.book_key if landing else "", landing.own if landing else None))
    current = {}
    for row in frappe.get_all(stock.BALANCE, filters={"warehouse": ["in", [*warehouses.values(), *left]]},
                              fields=["product", "warehouse", "qty_on_hand"], limit_page_length=0):
        key = (row.product, row.warehouse)
        current[key] = current.get(key, Decimal(0)) + contracts.d(row.qty_on_hand)
    wanted = {}
    for (code, loccod), qty in targets.items():
        if code in products and loccod in warehouses:
            wanted[(products[code], warehouses[loccod])] = qty
    linked = {row.name for row in rows} | {row.name for row in given_way} | uncoded
    for key in current:
        if key[0] in linked and key not in wanted:
            wanted[key] = Decimal(0)  # Express 里这个仓已经没有了
    wanted = {key: qty for key, qty in wanted.items() if key[0] not in skipped}
    from pearnly_core.transaction import conflicts
    from pearnly_core.transaction.segments import Segments

    stamp = now_datetime().strftime("%Y%m%d%H%M%S%f")   # 到微秒：同一秒里落两次，后一次不会被当成同一笔
    moved = 0
    # 一笔流水一个号 + 一行结存锁：分段提交（满 STOCK_COMMIT_EVERY 笔或拿锁满 0.5 秒）。可重入：按「目标 − 当前结存」算差，中途失败
    # 已对齐的段留着，下一次同步只补剩下的（`client_uuid` 带本次时刻，不靠它防重）
    segment = Segments(rows=STOCK_COMMIT_EVERY)

    wanted = {key: qty - current.get(key, Decimal(0)) for key, qty in wanted.items()}
    wanted = {key: delta for key, delta in wanted.items() if abs(delta) > TOL}
    for _round in range(STOCK_ROUNDS):   # 撞上别处刚改过这件货结存的那几笔（整条退回了），提交后再记一次：要补的差不随别处的改动变
        again, broken = {}, []
        for (product, warehouse), delta in wanted.items():
            broken.clear()
            with _whole("ERP Express stock sync failed", broken.append):
                adjust(company, product, warehouse, delta, f"{SYNC_REASON}:{stamp}:{product}:{warehouse}")
            if not broken:
                moved += 1
                segment.advance()   # 提交放在回滚点之外
            elif conflicts.is_conflict(broken[0]):
                again[product, warehouse] = delta
        if not again:
            break
        wanted = again
        frappe.db.commit()
    else:   # 一直抢不到：落完再读一轮（Express；MR.ERP 等每小时那次）
        frappe.cache.set_value(DIRTY_KEY + company, 1, expires_in_sec=JOB_WAIT + LAND_LIMIT)
    return moved
