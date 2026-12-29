# -*- coding: utf-8 -*-
"""出站拉取运行时:轮询循环骨架 + 单票 DBF 直写 + 周期心跳。

托盘 `PollWorker` 与 CLI `step_poll_loop` 共用 `run_poll_loop` 这层壳(消两份轮询骨架);
差异(状态信号 vs 日志)由回调注入,核心循环只一份。每张票写盘后即重建索引(per-write
reindex)→ Express 立即可查,无需任何额外整理步骤。
"""

from __future__ import annotations

import ntpath
import sys
import time
from dataclasses import replace
from typing import Callable, Optional

from .config import CompanionConfig
from .logger import activity, get_logger
from . import account_rules, away, cdx_reindex, device_link, glbal_mark, new_masters, projection_refresh, ref_numbers, shared_write, task_journal, writer_id
from .write_retry import held_tables, held_text, quick_retry as _quick_retry
from .queue_client import QueueClient, QueueClientConfig

log = get_logger(__name__)


def _norm_path(value: object) -> str:
    path = str(value or "").strip().replace("/", "\\").rstrip("\\")
    return ntpath.normcase(ntpath.normpath(path)) if path else ""


ERR_ACCOUNT_UNREACHABLE = "ACCOUNT_SET_UNREACHABLE"
# 写前核文件号（多台电脑，ADR-021，1.7.0 起）：服务端随任务下发登记里这份账套的文件号 ``account_uid``；这台电脑上找不到
# 这份账套、或找到的目录文件号不同（换了一份、备份副本）→ 不写，按「等账套」回报这个码（与服务端
# queue_contracts.ERR_ACCOUNT_UID_MISMATCH 同名）：服务端把这台对这份账套的可达标 stale、要整份重报，单子交给别的电脑。
ERR_ACCOUNT_UID_MISMATCH = "ERR_ACCOUNT_UID_MISMATCH"
# 账套暂时读不到时就地再探的等待（秒）：网络共享抖一下多半几秒内恢复；一直读不到时每轮约 15 秒回报一次，
# 不对服务端空转（「等账套」不烧重试次数，下一轮马上又会领到这张）。
UNREACHABLE_RECHECK_SECONDS = (5.0, 5.0, 5.0)
# 文件号对不上回到排队后本机的冷却：同一张单短时间内又派回这台（服务端还没把这台对这份账套标 stale）时，回报后先歇一会儿
# 再领，不原地空转、不每轮都整套重扫。第一次对不上不等（尽快交给别的电脑）。
UID_MISMATCH_COOLDOWN_SECONDS = 20.0
UID_MISMATCH_REPEAT_WINDOW = 120.0
_uid_mismatch_seen: dict = {}   # 任务号 → 上次在这台对不上的时刻（monotonic）
# 「等账套」（``ACCOUNT_BUSY_LOCKED``）分两种（12-24）：
# - 这张单要用的表被独占着（Express 重算 / 期末 / 重建索引）：一直等，放开就写。月底重算大账套要几十分钟，原来约 10 分钟就整批转人工。
#   网页一直显示在等 Express，要放弃在那里撤回；
# - 表没被独占，只是撞上了别人（一行被人开着不放、比对后改一再对不上）：同一张单连续 :data:`BUSY_MAX_WAITS` 次转人工、带原因
#   （12-03 NLT 分支一，12-04 并入照写）。服务端总是先派这本账套最早的一张，不设上限的话一位客户的档案开着没关，后面别家的单全被挡住。
# 服务端每次歇 30 秒再派（ack_rules.EXPRESS_OPEN_REST_SECONDS），20 次约 10 多分钟。只记在本机内存：CC 重启从头数。
ERR_BUSY_TOO_LONG = "ACCOUNT_BUSY_TOO_LONG"
BUSY_MAX_WAITS = 20
# 没写成但不改判「等账套」的：撤销没撤干净的要人核对，账套放开了也不能当没写过再写
HELD_KEEPS = ("WRITE_UNDO_INCOMPLETE",)
BUSY_FORGET_SECONDS = 1800.0   # 这么久没再因占用回报这张单，计数作废（中间写成或转了别的结果）
_busy_waits: dict = {}   # 任务号 → (连续撞上的次数, 上次回报时刻 monotonic)
_held_waits: dict = {}   # 任务号 → (表被独占等了几次, 上次回报时刻 monotonic)
_held_tables: dict = {}   # 任务号 → 挡住它的表：再派来先只探这几张，还占着就接着等，不整张重新计划
# 各种单读写到的表：没写成时只看这几张有没有被独占，用不到的表被占着与它无关
_LEDGER_TABLES = ("ISINFO", "ISRUN", "ISPRD", "ISTAB", "GLACC", "GLJNL", "GLJNLIT", "GLBAL")
_STOCK_TABLES = ("STMAS", "STCRD", "STLOC", "ISACC")
DOC_TABLES = {"purchase": (*_LEDGER_TABLES, "APTRN", "APMAS", "APBAL", "ISVAT", "ARTRNRM", *_STOCK_TABLES),
              "sales": (*_LEDGER_TABLES, "ARTRN", "ARMAS", "ARBAL", "ISVAT", "ARTRNRM", "OESLM", *_STOCK_TABLES),
              "stock": (*_LEDGER_TABLES, "STTRN", "ARTRNRM", *_STOCK_TABLES),
              "receipt": (*_LEDGER_TABLES, "ARTRN", "ARMAS", "ARBAL", "ARRCPIT", "ARRCPCQ", "BKMAS", "BKTRN", "OESLM")}

# 不是付现金的现购 / 现销（载荷 30）另要写的：没带付款方式的单与它们无关
_PAY_METHOD_TABLES = {"purchase": ("APRCPCQ", "BKMAS", "BKTRN"), "sales": ("ARRCPCQ", "BKMAS", "BKTRN")}


def _tables_of(payload: dict, direction: str) -> tuple:
    """这张单读写到的表。"""
    from .guided_keys import pays_by_method

    base = DOC_TABLES.get(direction, DOC_TABLES["purchase"])
    return (*base, *_PAY_METHOD_TABLES.get(direction, ())) if pays_by_method(payload) else base


class AccountUnreachable(Exception):
    """账套登记了、也授权了，只是这会儿读不到（登记表打不开 / 账套文件夹连不上）：稍后自动重试，不算失败。

    2026-09-28 录制实测：上一张刚写完、网络共享卡了约 80 秒，下一张被判「账套不可用」直接失败，
    服务端连着重试 3 次也在这几秒里用完，转了人工。"""


def _probe_task_account(root: str, requested_set: str):
    """在授权根目录里找这份账套：找到且可写 → 账套；没登记 / 文件夹在但不可写 → None（要人处理）；
    读不到 → AccountUnreachable。"""
    import os

    from .account_probe import probe_account_sets

    try:
        accounts = probe_account_sets(root)
    except Exception as exc:
        raise AccountUnreachable(f"account registry unreadable: {exc}") from exc
    selected = next(
        (
            account
            for account in accounts
            if _norm_path(account.path) == _norm_path(requested_set)
        ),
        None,
    )
    if selected is None or selected.writable:
        return selected
    if not os.path.isdir(str(selected.path or "")):
        raise AccountUnreachable(f"account folder unreachable: {selected.path}")
    return None


def _task_settings(cfg: CompanionConfig, payload: dict):
    """Resolve a task-bound account only from roots and SCCOMP rows visible on this PC.

    None = 任务没带账套、或这台电脑上没有这份账套 / 没有写入权限（要人处理）；AccountUnreachable = 暂时读不到（稍后重试）。
    没带账套的写账任务一律不写（用户 12-01：「不带账套的写账任务，一律拒绝」），不落到成员默认账套，本地、云端成员一样；
    只带文件号不带账套的也不写（文件号只证明是登记过的那本，不证明是人选的那本）。服务端每条派发路径都带账套
    （docs/work/2026-12-02-write-needs-ledger-评估.md），同只读任务 ``express_read.resolve``。"""
    from .secret_store import load_express_settings

    requested_set = str((payload or {}).get("account_set") or "").strip()
    requested_root = str((payload or {}).get("account_root") or "").strip()
    if not requested_set:
        return None
    current = load_express_settings(cfg)
    if not requested_root:
        return (
            current
            if _norm_path(requested_set) == _norm_path(current.account_set)
            else None
        )
    roots = [
        current.express_root,
        *(getattr(cfg, "authorized_roots", None) or ()),
    ]
    allowed_root = next(
        (root for root in roots if _norm_path(root) == _norm_path(requested_root)), None
    )
    if not allowed_root:
        return None
    for wait in (*UNREACHABLE_RECHECK_SECONDS, None):
        try:
            selected = _probe_task_account(allowed_root, requested_set)
            break
        except AccountUnreachable:
            if wait is None:
                raise
            time.sleep(wait)
    if selected is None:
        return None
    return replace(
        current,
        express_root=str(allowed_root),
        account_dir=str(selected.path),
        account_company=str(selected.company),
        account_set=str(selected.path),
        account_set_row=int(selected.row),
    )


def task_account_dir(cfg: CompanionConfig, payload: dict) -> str:
    """这张单要写的账套目录（有人值守时先探它有没有被 Express 占用，gui_tray_workers）。

    任务带了账套：只在它的数据根是这台电脑授权过的根目录时才认（与 ``_task_settings`` 同一条规则，不探服务端给的任意路径），
    就是那份账套的目录；没带账套的不写（同 ``_task_settings``），也不探成员默认账套。认不出回空串（不探，交给写入时如实回报）。"""
    from .secret_store import load_express_settings

    requested_set = str((payload or {}).get("account_set") or "").strip()
    requested_root = str((payload or {}).get("account_root") or "").strip()
    if not requested_set:
        return ""
    current = load_express_settings(cfg)
    if not requested_root:
        return requested_set if _norm_path(requested_set) == _norm_path(current.account_set) else ""
    roots = [current.express_root, *(getattr(cfg, "authorized_roots", None) or ())]
    if not any(_norm_path(root) == _norm_path(requested_root) for root in roots if root):
        return ""
    return requested_set


def uid_mismatch(expected: object, account_dir: str, uid_of=None) -> bool:
    """服务端下发的文件号与本机这份账套目录的文件号确实不同。本机读不出文件号（不是 Windows、文件系统不给）不算不同：
    核不了就照旧按路径写（同旧版）。"""
    want = str(expected or "").strip().lower()
    if not want or not account_dir:
        return False
    if uid_of is None:
        from .device_facts import file_uid as uid_of
    actual = str(uid_of(account_dir) or "").strip().lower()
    return bool(actual) and actual != want


def _note_uid_mismatch(task_id: str, now: Optional[float] = None) -> bool:
    """记下这张单在这台对不上文件号；短时间内第二次起回 True（要本机冷却）。"""
    moment = time.monotonic() if now is None else now
    for key, seen in list(_uid_mismatch_seen.items()):
        if moment - seen > UID_MISMATCH_REPEAT_WINDOW:
            _uid_mismatch_seen.pop(key, None)
    repeat = task_id in _uid_mismatch_seen
    _uid_mismatch_seen[task_id] = moment
    return repeat


def _note_busy(task_id: str, now: Optional[float] = None) -> int:
    """记下这张单又撞上别人没写成，回连续第几次（过期的计数先清掉）。"""
    return _note(_busy_waits, task_id, now)


def _note(waits: dict, task_id: str, now: Optional[float] = None) -> int:
    moment = time.monotonic() if now is None else now
    for key, (_count, seen) in list(waits.items()):
        if moment - seen > BUSY_FORGET_SECONDS:
            waits.pop(key, None)
    count = waits.get(task_id, (0, moment))[0] + 1
    waits[task_id] = (count, moment)
    return count


def _exclusively_held(account_dir: str, tables) -> list:
    """``tables`` 里现在被别处独占的。"""
    from . import account_lock

    return account_lock.exclusive_tables(account_dir, tables)


def _yield_to_recalc(cfg, qc, task, payload: dict) -> Optional[str]:
    """动账套之前先看本机 Express 是不是停在「重算结存」画面（D-145，``express_busy``）：是就一张表都不开（连找账套的登记表也
    不读），按「等账套」回报，画面关了自动再写。直写、代录到 Express 都走这里。回 None = 可以接着做。

    顺带两件事：这条线程上一件事里被拦过的不算在这一件头上；启动时因为重算画面推后的遗留撤回，这里补做，没撤完不写新单。"""
    from . import express_busy

    express_busy.forgive()
    waiting = express_busy.showing()
    if not waiting and shared_write.recover_deferred():
        shared_write.recover_leftovers(min_age=0.0)
        waiting = shared_write.recover_deferred()
    if not waiting:
        return None
    direction = str(payload.get("direction") or "purchase").strip().lower()
    log.info(f"… dbf task {task.id} Express is on its recalculation screen on this computer, nothing opened")
    return _ack_book_held(qc, task, _tables_of(payload, direction), payload, cfg.ui_lang)


def _forget_waits(task_id: str) -> None:
    for waits in (_busy_waits, _held_waits, _held_tables):
        waits.pop(task_id, None)


def _ack_book_held(qc, task, tables, payload: dict, lang: str, meta=None) -> str:
    """要用的表被独占着：按「等账套」回报，不计次数、不转人工。每半分钟左右再派一次，活动日志只记第一次，运行日志隔 20 次记一次。"""
    from .dbf_writer import ERR_WAITING_LOCK

    detail = held_text(tables)
    count = _note(_held_waits, str(task.id))
    for key in [key for key in _held_tables if key not in _held_waits]:   # 久没再派来的（撤回了、别的电脑写了）
        _held_tables.pop(key)
    _held_tables[str(task.id)] = tuple(tables)
    if count % 20 == 1:
        log.warning(f"… dbf task {task.id} waiting_lock ({count}): {detail}")
    if count == 1:
        _note_failed(payload, ERR_WAITING_LOCK, lang)
    qc.ack_failure(task.id, detail, error_code=ERR_WAITING_LOCK, outcome="waiting_lock", **({"meta": meta} if meta else {}))
    return "waiting_lock"


def _ack_express_busy(qc, task, detail: str, meta=None) -> str:
    """撞上别人没写成：没到上限按「等账套」回报（不烧重试次数，服务端歇一会儿再派）；到了上限转人工、带原因。"""
    from .dbf_writer import ERR_WAITING_LOCK

    count = _note_busy(str(task.id))
    if count < BUSY_MAX_WAITS:
        qc.ack_failure(task.id, detail, error_code=ERR_WAITING_LOCK, outcome="waiting_lock",
                       **({"meta": meta} if meta else {}))
        return "waiting_lock"
    _busy_waits.pop(str(task.id), None)
    log.warning(f"✗ dbf task {task.id} the account set kept changing for {count} tries, needs a person")
    qc.ack_failure(task.id, f"the account set kept changing for {count} tries: {detail}",
                   error_code=ERR_BUSY_TOO_LONG, outcome="needs_review", **({"meta": meta} if meta else {}))
    return "needs_review"


# 直写的「结果不明」回执（A14，12-27）：``meta.maybe_written = {"docnum": 上次留的单号, "why": shared_write.UNSETTLED_WHYS 之一}``。
# 服务端（``common.direct_maybe_written``）按结果不明收：钉回这台、不放开给别的电脑、计一次，满上限转人工问人。
# 与代录的 ``meta.operator.maybe_written``（真布尔）是两个键；直写回执两个都带（见下）。结论与错误码用已有的「没撤干净、转人工」那一种：
# 不认这个键的旧服务端照它转人工，不会放回排队交给别的电脑再写
MAYBE_WRITTEN = "maybe_written"


def _maybe_written_meta(docnum: str, why: str, meta: Optional[dict] = None) -> dict:
    """直写的「可能已写」那一栏，加在 ``meta`` 上。同时带上代录那种标记：1.12.78 之前的服务端（先发了 CC、或服务端退回旧版时）只认它，
    不带就当普通等账套放给别的电脑，写出第二张。新服务端两种都认、走同一条路。"""
    meta = dict(meta or {})
    return {**meta, MAYBE_WRITTEN: {"docnum": docnum, "why": why},
            "operator": {**(meta.get("operator") or {}), MAYBE_WRITTEN: True}}


def _ack_maybe_written(qc, task, left, payload: dict, lang: str) -> str:
    """这件上一次留下的写入认不清、撤不掉（``shared_write.settle_task``）：这一次一个字节没写，按「结果不明」交回、带留下的单号。

    上次的写入程序还在跑是账套正忙，不是要人看的事（主会话 12-27：系统先自己等）：同撞上别人没写成那样按「等账套」回
    （:func:`_ack_express_busy` 的同一个计数、同一个上限 :data:`BUSY_MAX_WAITS`，服务端每次歇半分钟再派、不计次），仍带着结果不明
    那一栏——服务端据此只派回这台，不放开给别的电脑。它结束了这件就照常处理；连着等满上限还在跑才转人工。"""
    from .dbf_writer import ERR_UNDO_INCOMPLETE, ERR_WAITING_LOCK

    if left.why == shared_write.WHY_RUNNING:
        count = _note_busy(str(task.id))
        if count < BUSY_MAX_WAITS:
            if count == 1:
                log.warning(f"… dbf task {task.id} an earlier write of it is still running (document {left.docnum or '?'}), waiting")
                _note_failed(payload, ERR_WAITING_LOCK, lang)
            qc.ack_failure(task.id, "an earlier write of this task is still running, nothing written", error_code=ERR_WAITING_LOCK,
                           outcome="waiting_lock", meta=_maybe_written_meta(left.docnum, left.why))
            return "waiting_lock"
    _forget_waits(str(task.id))
    log.warning(f"✗ dbf task {task.id} an earlier write of it is not settled ({left.why}, document {left.docnum or '?'}), not written again")
    qc.ack_failure(
        task.id,
        f"an earlier write of this task is not settled ({left.why}); document {left.docnum or '?'} may be in the account set, not written again",
        error_code=ERR_UNDO_INCOMPLETE,
        outcome="needs_review",
        meta=_maybe_written_meta(left.docnum, left.why),
    )
    _note_failed(payload, ERR_UNDO_INCOMPLETE, lang)
    return "needs_review"


# 写进去了、但 Express 一直占着没读回成的单（D-193，12-28）。本机登记里带 :data:`UNREAD`，核对本身只在内存里（CC 重启就没了）
UNREAD, UNREAD_HELD, UNREAD_FAILED = shared_write.UNREAD, "held", "failed"
UNREAD_KEEP = 50
UNREAD_MISSES = 3   # 核出不对满这么多次就转人工了（服务端 ``ack_rules.MAX_ATTEMPTS`` 同数）
_unread_checks: dict = {}
_unread_misses: dict = {}


def _keep_unread(key: str, checks: list, done: dict) -> None:
    """``done``：核对了要照它回的回执（同登记里那份）。"""
    _unread_checks[key] = (checks, {**done, UNREAD: True})
    while len(_unread_checks) > UNREAD_KEEP:   # 挤掉的按核不了交人
        oldest = next(iter(_unread_checks))
        _unread_checks.pop(oldest), _unread_misses.pop(oldest, None)


def _written_or_unread(key: str, done: Optional[dict]) -> Optional[dict]:
    """登记里没有（没存上、作废的不登记），内存里却还留着这件的核对：写进去了、还没读回成。"""
    kept = _unread_checks.get(key)
    return kept[1] if kept and (done is None or done.get(UNREAD)) else done


def _is_unread(key: str, done: dict) -> bool:
    """这张写进去了、还没读回成：登记里标着，或（登记没存上）内存里还留着它的核对。"""
    return bool(done.get(UNREAD)) or key in _unread_checks


def _read_unread(key: str, done: dict, account_dir) -> Optional[str]:
    """账套锁已在手：上次没核成的这张现在补核。核对了记成普通的「写过了」、回 None；Express 还占着回 :data:`UNREAD_HELD`（不数
    次数）；没人占着却一直打不开的，数满 :data:`BUSY_MAX_WAITS` 次、不对、或核对已经不在（CC 重启过）回 :data:`UNREAD_FAILED`。"""
    if key not in _unread_checks:
        return UNREAD_FAILED
    try:
        read = shared_write.read_unread(account_dir, _unread_checks[key][0])
    except Exception:  # noqa: BLE001
        log.exception(f"✗ {done.get('docnum')} read back after Express let go does not match")
        # 服务端先钉回这台重派，满次数才问人：这期间核对留着、每次都再核；丢早了，不进登记的作废重派时只看单头已作废就会报成功
        _unread_misses[key] = _unread_misses.get(key, 0) + 1
        if _unread_misses[key] >= UNREAD_MISSES:
            _unread_misses.pop(key), _unread_checks.pop(key, None)
        return UNREAD_FAILED
    if read is None:
        return UNREAD_HELD if _note_busy(key) < BUSY_MAX_WAITS else UNREAD_FAILED
    if not read:
        return UNREAD_HELD
    _unread_checks.pop(key, None), _unread_misses.pop(key, None)
    task_journal.remember(key, {name: value for name, value in done.items() if name not in (UNREAD, "at")})
    return None


class _UnreadAcks:
    """单已写进去、还没核成的这一件，补核之前就要回的（账套暂时找不到、文件号对不上、账套被占、别人正在写……）：一律带上「可能已写」，
    服务端只派回这台，不放开给别的电脑再写一张。"""

    def __init__(self, qc, docnum: str):
        self._qc, self._docnum = qc, docnum

    def __getattr__(self, name):
        return getattr(self._qc, name)

    def ack_failure(self, task_id, error, **options):
        options["meta"] = _maybe_written_meta(self._docnum, shared_write.WHY_UNREAD, options.get("meta"))
        return self._qc.ack_failure(task_id, error, **options)


def _ack_unread(qc, task, docnum: str, state: str) -> str:
    """单已写进账套、没法证实写对了没有：按「结果不明」交回、带单号，服务端只派回这台。Express 还占着是账套正忙：按「等账套」回，
    服务端歇半分钟再派、不计次，放开就补核（同表被独占的单：一直等，不数次数）；补核不对、核不了的要人看。"""
    from .dbf_writer import ERR_UNDO_INCOMPLETE, ERR_WAITING_LOCK

    waiting = state == UNREAD_HELD
    log.warning(f"… dbf task {task.id} document {docnum or '?'} is written but not read back yet ({state})")
    qc.ack_failure(task.id, f"document {docnum or '?'} is in the account set but could not be read back ({state}), not written again",
                   error_code=ERR_WAITING_LOCK if waiting else ERR_UNDO_INCOMPLETE,
                   outcome="waiting_lock" if waiting else "needs_review",
                   meta=_maybe_written_meta(docnum, shared_write.WHY_UNREAD))
    return "waiting_lock" if waiting else "needs_review"


def _written_elsewhere(done: dict, payload: dict) -> str:
    """这一件上次写进的明明是另一本账套（同一件改了账套再派来，D-252）：回那本的路径；同一本、或认不准的回空（照旧按写过回）。"""
    from .express_operator.session import another_book

    meta = done.get("meta") if isinstance(done.get("meta"), dict) else {}
    was = str(meta.get("account_dir") or (meta.get("operator") or {}).get("account_dir") or "").strip()
    wanted = str((payload or {}).get("account_set") or "").strip()
    if not ntpath.isabs(was) or not ntpath.isabs(wanted):   # 载荷里是账套目录的完整路径；只有个名字的比不了
        return ""
    return was if another_book(was, wanted) else ""


def _ack_already_written(qc: QueueClient, task, done: dict) -> Optional[str]:
    """这一件写过了：照上次的回执回报，不写第二张。写进的是另一本账套的不报成功，按结果不明交人（不写第二张）。"""
    was = _written_elsewhere(done, task.payload or {})
    if was:
        from .dbf_writer import ERR_ACCOUNT_DIR

        docnum = str(done.get("docnum") or "")
        log.error(f"✗ dbf task {task.id} was already written as {docnum} in another account set {was}, not reported as written")
        operator = str((task.payload or {}).get("entry_mode") or "").strip() == "operator"
        qc.ack_failure(task.id, f"already written as {docnum} in another account set: {was}"[:OPERATOR_DETAIL_MAX],
                       error_code="OPERATOR_COMPANY_MISMATCH" if operator else ERR_ACCOUNT_DIR, outcome="needs_review",
                       meta={"operator": {"reason": "company_mismatch", "written_in": {"account_dir": was, "docnum": docnum}}} if operator and docnum
                       else {"operator": {"reason": "company_mismatch", "maybe_written": True}} if operator
                       else {"maybe_written": {"docnum": docnum, "why": "not_read_back"}})
        return "needs_review"
    log.info(f"✓ dbf task {task.id} already written → {done.get('docnum')}")
    qc.ack_success(
        task.id,
        extracted_invoice_no=done.get("docnum"),
        line_modes=done.get("line_modes"),
        meta={**(done.get("meta") or {}), "written": False, "duplicate_skipped": True},
    )
    return None


def _handle_dbf_task(cfg: CompanionConfig, qc: QueueClient, task) -> None:
    """DBF 直写一张票:先验 payload_version,再按 direction 路由进项/销项,成功回 DOCNUM,
    失败如实 ack。版本不支持 → 诚实失败,绝不落 DBF 一行(见 payload_contract)。

    各写路都走共享增量写（``shared_write.commit``，12-03 照写）：Express 开着窗口也照写，不备份、不重建索引；
    只有表被独占（Express 重算 / 期末 / 重建索引）时写路自己回「等账套」（``W.Busy``）。
    """
    since = time.time()
    from .dbf_writer import write_purchase
    from .dbf_sales import write_sale
    from .purchase_adapter import allowed_account_sets
    from .payload_contract import SUPPORTED_PAYLOAD_VERSIONS, check_payload_version

    payload = task.payload or {}
    # 同一个任务上次已经写进去、只是回执没送到（断网 / 关机）：照上次的回执回报，不写第二张。
    # 只认任务号，会计再推一次是新任务、照写（不查重，见 task_journal）。放在核载荷版本（CC 降级过）、找账套之前：写过的就是写过了，
    # 这会儿账套找不到、文件号对不上都不能让它回到排队交给别的电脑再写一遍。
    try:
        done = _written_or_unread(task_journal.key_of(task), task_journal.written(task_journal.key_of(task), strict=True))
    except task_journal.Unreadable:   # 不知道写没写过：不写也不回执，理由同下面持锁后那次查
        log.warning(f"✗ dbf task {task.id} cannot tell whether it was already written, not writing and not reporting")
        return "waiting_lock"
    if done is not None and not _is_unread(task_journal.key_of(task), done):
        return _ack_already_written(qc, task, done)
    if done is not None and not isinstance(qc, _UnreadAcks):   # 写进去了、还没核成：往下补核，不写第二张
        docnum = str(done.get("docnum") or "")
        try:
            return _handle_dbf_task(cfg, _UnreadAcks(qc, docnum), task)
        except Exception:  # noqa: BLE001 — 抛出去会按普通失败回、放给别的电脑再写一张
            log.exception(f"✗ dbf task {task.id} document {docnum} could not be checked again")
            return _ack_unread(qc, task, docnum, UNREAD_FAILED)
    version_err = check_payload_version(payload)
    if version_err:
        got = payload.get("payload_version", 1)
        supported = sorted(SUPPORTED_PAYLOAD_VERSIONS)
        msg = (
            f"payload_version {got!r} is not supported by this CC Desktop version "
            f"(supports {supported}); update CC Desktop to the latest version"
        )
        log.warning(
            f"✗ dbf task {task.id} unsupported payload_version: got={got} supported={supported}"
        )
        qc.ack_failure(
            task.id,
            msg,
            error_code=version_err,
            meta={"got": got, "supported": supported},
        )
        return "failed"

    # 代录到 Express 以外的目标（载荷 18 起 operator.target，ADR-026）：不找 Express 账套，直接交给代录（按目标分路）
    from .payload_contract import ENTRY_OPERATOR

    if str(payload.get("entry_mode") or "").strip() == ENTRY_OPERATOR:
        from .express_operator.contract import TARGET_EXPRESS, target_of

        if target_of(payload) != TARGET_EXPRESS:
            return _handle_operator_task(cfg, qc, task, None, since)
        if str(payload.get("direction") or "").strip().lower() != "receipt":  # 收款单一律直写，不看代录批次
            qc = _HalfwayAcks(qc, task)  # 下面够不到账套、文件号对不上按「等账套」放回的：录到一半的不放开
    expected_uid = str(payload.get("account_uid") or "").strip()
    # 没带账套的写账任务一律不写、转人工（含只带文件号的）：放在文件号核对之前，不走「文件号不符退回队列」（退回会被反复派回空转）
    if not str(payload.get("account_set") or "").strip():
        log.warning(f"✗ dbf task {task.id} carries no account set, not written")
        qc.ack_failure(
            task.id,
            "the task does not name an account set",
            error_code="NO_ACCOUNT_SELECTION",
        )
        return "failed"
    held_back = _yield_to_recalc(cfg, qc, task, payload)
    if held_back:
        return held_back
    # 方法无关「读设置」seam:DBF 直写只需所选账套整组(不需登录密码)。
    try:
        st = _task_settings(cfg, payload)
    except AccountUnreachable as exc:
        # 暂时读不到：按「等账套」回报（不烧重试次数），连上后自动再推，不落 DBF 一行。
        log.warning(f"… dbf task {task.id} account unreachable, retry later: {exc}")
        qc.ack_failure(
            task.id,
            "the account set cannot be reached right now",
            error_code=ERR_ACCOUNT_UNREACHABLE,
            outcome="waiting_lock",
        )
        return "waiting_lock"
    # 多台电脑（1.7.0 起）：服务端是按这台电脑报过「够得到这份账套」才交过来的。这台上找不到它、或找到的是另一份
    # （文件号不同）→ 不写，回到排队交给别的电脑（不再转人工）。旧服务端不带 account_uid，照旧。
    if expected_uid and (st is None or uid_mismatch(expected_uid, st.account_dir)):
        log.warning(f"… dbf task {task.id} account uid mismatch on this PC, back to the queue")
        from . import master_refresh

        repeat = _note_uid_mismatch(str(task.id))
        if not repeat:
            master_refresh.rescan_soon()  # 服务端要这台整份重报：报上去的文件号得是现在的
        qc.ack_failure(
            task.id,
            "the account set on this computer is not the registered one",
            error_code=ERR_ACCOUNT_UID_MISMATCH,
            outcome="waiting_lock",
        )
        if repeat:
            time.sleep(UID_MISMATCH_COOLDOWN_SECONDS)   # 租约已放回：别的电脑照常能领，这台歇一会儿
        return "waiting_lock"
    # fail-safe:所选账套不齐(缺目录或账套名)→ 拒写,绝不瞎写。
    if st is None or not st.has_selection():
        log.warning(f"✗ dbf task {task.id} account not registered or not writable on this PC")
        qc.ack_failure(
            task.id,
            "task account is not registered, writable, or available on this PC",
            error_code="NO_ACCOUNT_SELECTION",
        )
        return "failed"
    # 方向第一类公民(09 铁律):标签定死表族,绝不串。
    direction = str(payload.get("direction") or "purchase").strip().lower()
    # 代录 Express（载荷 16，入口与直写分开）：同一份载荷交给代录在 Express 界面里录，不直写 DBF。收款单 RE 一律直写（载荷 20，代录不录收款）
    from .payload_contract import ENTRY_OPERATOR

    if str(payload.get("entry_mode") or "").strip() == ENTRY_OPERATOR and direction != "receipt":
        return _handle_operator_task(cfg, qc, task, st, since)
    # 三重一致性闸期望值全来自客户所选账套(配对锁定):账套名 + 目录 + 公司。
    common = dict(
        # 部门码只认载荷：选了部门写它；载荷 24 这一批选了「不记部门」（``depcod_none``，Cowork 12-15；库存单 12-22 起同样认）→ 明确不记；
        # 都没带 = 交给单据簿默认（`account_rules.department`），同代录不碰部门格。本机旧配置 ``default_depcod`` 不再读（12-18 主会话定：
        # 没有界面能设、服务端不收，留着只让「没选部门」时直写与代录不一致）
        depcod=(account_rules.NO_DEPARTMENT if payload.get("depcod_none") is True and direction in ("purchase", "sales", "stock")
                else str(payload.get("depcod") or "").strip()),
        allowed_sets=allowed_account_sets(st.account_set),
        selected_dir=st.account_dir,
        expected_company=st.account_company,
        # 录入人：这台电脑授权的 Express 账户名（取不到 / 不合格记 PEARNLY，``writer_id``）；凭证建立人仍记 PEARNLY 当机器标记
        userid=writer_id.resolve(st.account_dir),
    )
    # 同一份账套可能还有另一个站点的 CC 桌面版在写（Cowork 与 ERP 各派单，ADR-025）：写期间锁住账套目录里的锁文件，
    # 锁不到就按「等账套」回报（不算失败），过一会儿服务端再派
    from .account_write_lock import ERR_WRITER_BUSY, Busy, held

    def write_once():
        # 载荷给了对方代码：持着写者锁现查一次还在不在账套里，不在就整单不写（`party_code_check`，12-16）
        from .party_code_check import gone

        refused = gone(payload, st.account_dir, direction)
        if refused is not None:
            return refused
        if direction == "sales":
            res = write_sale(payload, st.account_dir, **common)
        elif direction == "stock" and payload.get("action") == "void":
            # 作废 ERP 写进去的库存单(载荷 8,出入库第一期 B 段 ①):照 Express 原生作废原单
            from .dbf_void import void_stock_entry

            res = void_stock_entry(payload, st.account_dir, **common)
        elif direction == "stock" and str(payload.get("doctype") or "").strip().upper() == "RL":
            # 仓间调拨(多仓闭环 P2):照 Express 原生 RL 写
            from .dbf_transfer import write_transfer

            res = write_transfer(payload, st.account_dir, **common)
        elif direction == "stock":
            # 库存单(载荷 6,出入库第一期 B 段):领用 OU / 调整 JU / 盘点 TK
            from .dbf_stock import write_stock_entry

            res = write_stock_entry(payload, st.account_dir, **common)
        elif direction == "receipt":
            # 收款单 RE(载荷 20):收款员录的收款,持锁后逐张重读发票余额,不够整单不写(dbf_receipt)
            from .dbf_receipt import write_receipt

            res = write_receipt(payload, st.account_dir, **common)
        else:
            res = write_purchase(payload, st.account_dir, **common)
        return res

    lang = cfg.ui_lang
    known = _held_tables.get(str(task.id))
    held_now = _exclusively_held(st.account_dir, known) if known else []
    if held_now:   # 上次挡住它的表现在还占着：接着等，不整张重新计划（老办公机上每半分钟白算一遍）
        return _ack_book_held(qc, task, held_now, payload, lang)
    try:
        # 科目余额没标上的格（glbal_mark：行不存在、下一年度等没有证据的情形），写成后随回执 meta.glbal_unmarked 回云端；
        # 撞在单号计数器 / 单号被占 / 任一栏比对后改上（撞上时一个字节没留）：持着本机写者锁立即重新计划重试（:func:`_quick_retry`），每次各自收集
        # 这一件新建的主档行（``new_masters``，交成之后才记：撞上重试的前几轮没交成、一行不记）：写成后随回执 meta.new_masters 回云端，
        # 服务端不等定时读回就并进目录（12-05）
        with held(st.account_dir), new_masters.recording() as created_masters, \
                shared_write.for_task(task_journal.key_of(task)):
            # 持着账套锁再查一次：同一个 Windows 账号的两个会话各跑一份 CC（云端主机每次登录都会起一份，单实例锁只管本会话）会领到
            # 同一件，后拿到锁的那份要看得到前一份刚写的，否则写第二张（12-22）。写成的那一刻由 ``shared_write.for_task`` 记下；
            # 它不记的（作废：没有新单头）在放锁前补一条。完整回执放锁后再换上
            done = _written_or_unread(task_journal.key_of(task), task_journal.written(task_journal.key_of(task), strict=True))
            left = unread = None
            # 作废没核成的只留在内存里、不记「写过了」：CC 重启过再来时它自己重读原单，已作废就算完成（``dbf_void``），没作废成就再作废
            voids = direction == "stock" and payload.get("action") == "void"
            if done is None:
                # 登记里没有，再看这件上一次留下的写入目录（A14）：写成了只是没记上的补记、照它回；写到一半的就地撤掉再写；
                # 认不清、撤不掉的这一次不写，按「结果不明」交回。所有直写入口共用这一处
                done, left = shared_write.settle_task(task_journal.key_of(task), st.account_dir)
            if done is not None and _is_unread(task_journal.key_of(task), done):   # 写进去了，上次没核成：现在补核，不写第二张（上面从写入目录补记回来的也算）
                unread = _read_unread(task_journal.key_of(task), done, st.account_dir)
            if done is None and left is None:
                shared_write.take_unread()
                res, glbal_unmarked = _quick_retry(write_once, task.id)
                checks = shared_write.take_unread()
                if checks and res.ok:   # 写进去了，但 Express 一直占着、没核成：先不报成功
                    unread = UNREAD_HELD
                    noted = task_journal.written(task_journal.key_of(task)) or {"docnum": res.docnum, "line_modes": res.line_modes}
                    _keep_unread(task_journal.key_of(task), checks, noted)
                    if not voids:
                        task_journal.remember(task_journal.key_of(task), {**noted, UNREAD: True})
                if res.ok and not (unread and voids) and task_journal.written(task_journal.key_of(task)) is None:
                    task_journal.remember(task_journal.key_of(task), {"docnum": res.docnum, "line_modes": res.line_modes})
    except task_journal.Unreadable:
        # 登记一直读不出 = 不知道写没写过：不写，也不回执。回「等账套」会解开「只归这台」，别的电脑没有登记、会再写一张；不回执时服务端
        # 当这件丢在这台手里，只重发给这台（那时多半读得出了），3 次还不行就转人工、结果不明
        # 有意偏保守：一直读不出时 3 次重发可能十几秒就用完，没写过的单也会停在结果不明等人核对，好过写两张
        log.warning(f"✗ dbf task {task.id} cannot tell whether it was already written, not writing and not reporting")
        return "waiting_lock"
    except Busy:
        log.info(f"… dbf task {task.id} another computer is writing this account set, retry later")
        qc.ack_failure(
            task.id,
            "another computer is writing this account set",
            error_code=ERR_WRITER_BUSY,
            outcome="waiting_lock",
        )
        return "waiting_lock"
    except Exception as exc:
        held_now = _exclusively_held(st.account_dir, _tables_of(payload, direction))
        if not held_now:
            raise
        # 重算、重建索引独占着表时连读都读不了，还没动笔就出错：是账套被占着，不是这张单有问题
        log.info(f"… dbf task {task.id} could not read the account set while it is held: {type(exc).__name__}: {exc}")
        return _ack_book_held(qc, task, held_now, payload, lang)
    if left is not None:
        return _ack_maybe_written(qc, task, left, payload, lang)
    if done is not None and unread:
        return _ack_unread(qc, task, str(done.get("docnum") or ""), unread)
    if done is not None:
        return _ack_already_written(qc, task, done)
    if not res.ok and res.error_code not in HELD_KEEPS:
        # 没写成时先看它要用的表是不是正被独占：读不了表得出的「没写成」「科目不能记账」都不算数，等放开再写。写成的单不多探一次
        held_now = held_tables(res.error) or _exclusively_held(st.account_dir, _tables_of(payload, direction))
        if held_now:
            log.info(f"… dbf task {task.id} held: {res.error_code} · {res.error}")
            return _ack_book_held(qc, task, held_now, payload, lang,
                                  _push_meta(res, direction, st.account_dir, writer=common["userid"]))
    meta = _push_meta(res, direction, st.account_dir, writer=common["userid"])
    if res.ok and glbal_unmarked:
        meta["glbal_unmarked"] = list(glbal_unmarked)[:40]  # 这张单有几格科目余额没标待重算：要人在 Express 里跑一次重算
    if res.ok and created_masters.payload():
        # 只在写成时报：没写成整单回滚，建的档也一起撤了（同一任务重发走上面 task_journal，照上次的回执原样带回）
        meta[new_masters.META_KEY] = created_masters.payload()
    if res.ok:
        _forget_waits(str(task.id))
        _note_ref(payload, meta, cfg.ui_lang)
        log.info(f"✓ dbf task {task.id} → {res.docnum}")
        if unread and task_journal.key_of(task) in _unread_checks:
            _keep_unread(task_journal.key_of(task), checks, {"docnum": res.docnum, "line_modes": res.line_modes, "meta": meta})
        if unread and voids:
            return _ack_unread(qc, task, str(res.docnum or ""), unread)
        task_journal.remember(
            task_journal.key_of(task), {"docnum": res.docnum, "line_modes": res.line_modes, "meta": meta,
                                        **({UNREAD: True} if unread else {})}
        )
        if unread:   # 补核对了再报成功：那时照这里记下的回执回
            return _ack_unread(qc, task, str(res.docnum or ""), unread)
        qc.ack_success(
            task.id,
            extracted_invoice_no=res.docnum,
            line_modes=res.line_modes,
            meta=meta,
        )
        activity(
            "log_recorded",
            lang=cfg.ui_lang,
            inv=res.docnum or str(task.invoice_no or "?"),
        )
        _tell_address_cut(meta, cfg.ui_lang)
        return None
    outcome = _outcome_for(res.error_code)
    from .dbf_writer import ERR_WAITING_LOCK

    if res.error_code == ERR_WAITING_LOCK:   # 比对后改撞上别人（W.Conflict，表没被独占）：等账套，连续到上限转人工
        log.warning(f"… dbf task {task.id} waiting_lock: {res.error_code} · {res.error}")
        outcome = _ack_express_busy(qc, task, res.error, meta)
        _note_failed(payload, res.error_code, cfg.ui_lang)
        return outcome
    _forget_waits(str(task.id))
    log.warning(f"✗ dbf task {task.id} {outcome}: {res.error_code} · {res.error}")
    qc.ack_failure(
        task.id, res.error, error_code=res.error_code, outcome=outcome, meta=meta
    )
    _note_failed(payload, res.error_code, cfg.ui_lang, res.error)
    return outcome  # waiting_lock 等 → 调用方据此设托盘状态(占用≠失败)


def _note_ref(payload: dict, meta: dict, lang: str, *, operator: bool = False) -> None:
    """票号超出 Express 参考号栏、缩过才写进去的（``ref_numbers.fit_ref_no``）：回执 ``meta.notes`` 带上写成了什么，活动日志也说一句。"""
    cut = ref_numbers.written_note(payload or {}, operator=operator)
    if not cut:
        return
    meta["notes"] = {**(meta.get("notes") or {}), ref_numbers.NOTE_REF_WRITTEN: cut}
    for printed, written in cut.items():
        activity("log_ref_written", lang=lang, printed=printed, written=written)


def _tell_address_cut(meta: dict, lang: str) -> None:
    """新建的对方档地址放不下（Express 三栏合计供应商 120、客户 130 字）：活动日志说明没写进去的是哪一截，会计好去主档里补。"""
    from .master_create import NOTE_ADDRESS_CUT

    for code, rest in ((meta.get("notes") or {}).get(NOTE_ADDRESS_CUT) or {}).items():
        activity("log_address_cut", lang=lang, code=code, rest=rest)


def _note_failed(payload: dict, code: Optional[str], lang: str, error: object = "") -> None:
    """给人看的活动日志记一行：哪种单没写进去、为什么（与网页、LINE 同一句）。英文原文与码只在 companion.log。"""
    from . import account_refusal
    from .i18n import default_lang, normalize, t
    from .write_reasons import REASONS

    lang = normalize(lang or default_lang())
    direction = str(payload.get("direction") or "purchase").strip().lower()
    kind = "pos" if payload.get("pos") else direction if direction in ("sales", "stock", "receipt") else "purchase"
    reason = REASONS.get(str(code or ""))
    doc = t(f"doc_{kind}", lang)
    said = account_refusal.sentence(error, lang) if code == account_refusal.CODE else ""   # 说清是哪个科目，同网页那句
    if said or reason:
        activity("log_doc_failed", lang=lang, doc=doc, reason=said or dict(zip(("zh", "th", "en", "ja"), reason))[lang])
    else:
        activity("log_doc_failed_plain", lang=lang, doc=doc)


ERR_OPERATOR_UNAVAILABLE = "OPERATOR_UNAVAILABLE"
# 代录回执说明发往站点最多多少字（同 express_operator.contract.DETAIL_MAX：AI 结论原文整段带上；日志仍只记前 200 字）
OPERATOR_DETAIL_MAX = 2000


class _HalfwayAcks:
    """代录 Express 的单还没交给宿主（没读到账套里有没有它）就要按「等账套」放回时：这张在这台电脑上录到一半的，说明
    ``meta.operator.maybe_written``（12-22），站点不放开给别的电脑从头录。没录过的、要人处理的（要人看到原因、答题）原样回。"""

    def __init__(self, qc, task):
        self._qc, self._task = qc, task

    def __getattr__(self, name):
        return getattr(self._qc, name)

    def ack_failure(self, task_id, error, **options):
        if options.get("outcome") != "waiting_lock":
            return self._qc.ack_failure(task_id, error, **options)
        from .express_operator import host as operator_host
        from .express_operator.contract import MAYBE_WRITTEN

        try:
            half = operator_host.host().maybe_written(self._task.payload or {}, task_journal.key_of(self._task))
        except Exception as exc:  # noqa: BLE001 — 批次文件读不了：照原样回
            log.warning(f"operator batch unread before ack · task={task_id} · {type(exc).__name__}")
            half = False
        if half:
            meta = dict(options.get("meta") or {})
            options["meta"] = {**meta, "operator": {**(meta.get("operator") or {}), MAYBE_WRITTEN: True}}
        return self._qc.ack_failure(task_id, error, **options)


def _operator_can_pay(payload: dict) -> bool:
    """代录能不能给这张单选付款方式：只有 Express、配方里真机走通的单种。"""
    from .express_operator import payment
    from .express_operator.contract import TARGET_EXPRESS, target_of

    return target_of(payload) == TARGET_EXPRESS and payment.allowed(payload.get("doctype"))


def _handle_operator_task(cfg, qc, task, st, since=None):
    """代录一张（写账线里，与直写同一把账套锁 PEARNLY.LCK、同一条单线程）。代录包只在这里按需导入：不代录时零占用。

    按执行目标分路（载荷 ``operator.target``，ADR-026）：Express 走下面这条（与以前一行不差）；别的目标交 :func:`_handle_operator_target`。
    这台不能代录（不是 Windows、没设服务器版 Express 程序）→ 转人工、写明原因（按「等账套」放回的话同一台会反复领到它）。
    回执：存上 → 成功（Express 单号）；要人 / 停止 / 跳过 → needs_review（原因代码 ``OPERATOR_<原因>``）；服务器连不上 → 等账套。
    ``meta.operator`` 带批次号、作废单号、空单头、自动处理的事、用时。"""
    from .account_write_lock import ERR_WRITER_BUSY, Busy, held
    from .express_operator.contract import TARGET_EXPRESS, target_of

    since = time.time() if since is None else since   # 从领到这一件起，人点的停止都算冲着它来的（找账套、等锁、换账套、建主档要一会儿）

    from . import guided

    if guided.pays_by_method(task.payload or {}) and not _operator_can_pay(task.payload) or guided.uses(task.payload or {}) and not guided.operator_allowed(task.payload or {}):
        # 付款方式（载荷 30）：真机还没走通的单种不录（录了会停在付现金）。载荷 21（引导录入）的新键：代录只收建新物料用的四个行键（单位码、科目组、分类、允许负库存，11-12 晚）、到期日（12-22）与新对方的账期天数（12-24），
        # 带了别的新键不录（服务端本来不派，这里兜底），转人工
        qc.ack_failure(task.id, "guided entry keys are not supported for operator entry", error_code="PAYLOAD_INVALID",
                       outcome="needs_review")
        return "needs_review"
    due = guided.operator_due_problem(task.payload)
    if due:  # 到期日、账期天数不合格（早于单据日等）：同直写，不开 Express
        qc.ack_failure(task.id, due[1], error_code=due[0], outcome="needs_review")
        return "needs_review"
    if target_of(task.payload or {}) != TARGET_EXPRESS:
        return _handle_operator_target(cfg, qc, task)
    plain = qc._qc if isinstance(qc, _HalfwayAcks) else qc
    qc = _HalfwayAcks(plain, task)
    if sys.platform != "win32" or not str(getattr(st, "express_exe", "") or "").strip():
        qc.ack_failure(task.id, "this computer cannot operate Express", error_code=ERR_OPERATOR_UNAVAILABLE,
                       outcome="needs_review")
        return "needs_review"
    from .express_operator import host as operator_host
    from .express_operator import masters as operator_masters

    payload = task.payload or {}
    try:
        # 开工前建的主档单独提交、不随单回滚（录没录成都留在账套里）：建了就随回执 meta.new_masters 带回，成败都报（12-05）
        with held(st.account_dir), new_masters.recording() as created_masters:
            # 这一批以前录进别的账套：先换到这张单要写的这本，换不了、或这张在那本里写过的，连主档都不建（D-252）
            stopped = operator_host.host().settle_book(task_journal.key_of(task), payload, st, since)
            if stopped is not None:
                return _ack_operator(cfg, plain, task, stopped, {"operator": dict(stopped.get("meta") or {})})
            # 开工前建主档（直写建档原样复用，共享增量写：Express 开着也照建，不再先退出）；撞上（比对后改 / 取号）同直写本机立即重新计划
            ready, _unmarked = _quick_retry(lambda: operator_masters.prepare(payload, st), task.id)
            if not ready.ok:
                log.warning(f"✗ operator task {task.id} masters: {ready.error_code} · {ready.error}")
                qc.ack_failure(task.id, ready.error, error_code=ready.error_code, outcome=ready.outcome,
                               **({"meta": {"choice": ready.choice}} if ready.choice else {}))
                return ready.outcome
            # 写账件号用同一件每次派都一样的键（投递号重派时换新）：宿主据此分辨「同一件再派来」与站点交来的新指令
            # st 是这张单的 Express 设置（程序、账套）；成员配置 cfg 带站点与令牌，AI 接手走它的通道
            result = operator_host.host().handle(task_journal.key_of(task), ready.payload, st, member=cfg)
            qc = plain  # 宿主自己说明录没录到一半
    except Busy as busy:
        if getattr(busy, "express_open", False):  # 这本账套的 Express 正留着等人答框（代录 held）：同「Express 开着」等
            qc.ack_failure(task.id, "Express has this account set open", error_code="ACCOUNT_BUSY_LOCKED",
                           outcome="waiting_lock")
            return "waiting_lock"
        qc.ack_failure(task.id, "another computer is writing this account set", error_code=ERR_WRITER_BUSY,
                       outcome="waiting_lock")
        return "waiting_lock"
    except Exception as exc:  # noqa: BLE001 — 代录出了意外：交人，不重试（重试可能重录）
        log.warning(f"✗ operator task {task.id}: {type(exc).__name__}: {exc}")
        qc.ack_failure(task.id, f"{type(exc).__name__}: {exc}"[:OPERATOR_DETAIL_MAX], error_code="OPERATOR_ERROR",
                       outcome="needs_review")
        return "needs_review"
    meta = {"operator": {**(result.get("meta") or {}), **({"masters": ready.created} if ready.created else {})},
            **operator_masters.written_codes(ready.payload)}  # 顶层同直写：实际用的对方码与逐行存货码（1.12.23）
    if created_masters.payload():
        meta[new_masters.META_KEY] = created_masters.payload()
    if ready.notes:
        meta["notes"] = dict(ready.notes)
        _tell_address_cut(meta, cfg.ui_lang)
    if result.get("status") == "saved":
        _note_ref(payload, meta, cfg.ui_lang, operator=True)
    return _ack_operator(cfg, qc, task, result, meta)


def _handle_operator_target(cfg, qc, task):
    """代录到 Express 以外的目标（ADR-026，第一个是 MR.ERP 网页）：网页账本是多用户服务器程序，同一账套几个人同时录本来就正常，
    所以不拿账套写者锁 PEARNLY.LCK、不进 Express 建主档、不要求本机有 Express；整张交给宿主按目标装配。这一版还不会录的目标由
    宿主按「不支持」回执（转人工，不碰任何账本）。回执口径与 Express 代录相同。"""
    from .express_operator import host as operator_host

    try:
        result = operator_host.host().handle(task_journal.key_of(task), task.payload or {}, None, member=cfg)
    except Exception as exc:  # noqa: BLE001 — 同 Express：出了意外交人，不重试（重试可能重录）
        log.warning(f"✗ operator task {task.id}: {type(exc).__name__}: {exc}")
        qc.ack_failure(task.id, f"{type(exc).__name__}: {exc}"[:OPERATOR_DETAIL_MAX], error_code="OPERATOR_ERROR",
                       outcome="needs_review")
        return "needs_review"
    return _ack_operator(cfg, qc, task, result, {"operator": dict(result.get("meta") or {})})


def _ack_operator(cfg, qc, task, result, meta):
    """代录一张的结论按写账回执报回（各目标同一口径）。"""
    status = result.get("status")
    if status == "saved":
        task_journal.remember(task_journal.key_of(task), {"docnum": result.get("docnum"), "meta": meta})
        qc.ack_success(task.id, extracted_invoice_no=result.get("docnum"), meta=meta)
        activity("log_recorded", lang=cfg.ui_lang, inv=result.get("docnum") or str(task.invoice_no or "?"))
        return None
    reason = str(result.get("reason") or "unknown_screen")
    outcome = "waiting_lock" if status == "waiting" else "needs_review"
    if status == "waiting" and result.get("express_open"):
        # 这本账套的 Express 正留着等人答框（代录 held）：按现成的「Express 正在使用此账套」等（服务端这本账套歇一会儿再派，
        # 别的账套照常领；ack_rules.EXPRESS_OPEN），不另起状态、不加文案
        qc.ack_failure(task.id, "Express has this account set open", error_code="ACCOUNT_BUSY_LOCKED",
                       outcome=outcome, meta=meta)
        return outcome
    if status == "waiting" and result.get("unreachable"):   # 开录前够不到这本账套（D-265）：同直写够不到时的等法
        qc.ack_failure(task.id, "the account set cannot be reached", error_code=ERR_ACCOUNT_UNREACHABLE, outcome=outcome, meta=meta)
        return outcome
    # 没存上的单记一行（托盘只记「任务状态异常」时，看日志就知道是哪张、为什么）；说明只取前 1000 字（云端真机只能靠这一行定因，12-22）
    info = result.get("meta") or {}
    options = info.get("menu_options") if reason == "menu_choice" else None
    batch = ((task.payload or {}).get("operator") or {}).get("batch") or {} if isinstance(task.payload, dict) else {}
    doc = batch.get("doc") or task.invoice_no or "-"
    (log.info if status in ("waiting", "stopped", "skipped") else log.warning)(
        f"operator result · task={task.id} · doc={doc} · batch={info.get('batch') or '-'} · status={status} · "
        f"reason={reason} · detail={str(result.get('detail') or '')[:1000]!r}"
        + (f" · menu_options={len(options or [])}" if reason == "menu_choice" else ""))
    qc.ack_failure(task.id, str(result.get("detail") or reason)[:OPERATOR_DETAIL_MAX], error_code=f"OPERATOR_{reason.upper()}", outcome=outcome,
                   meta=meta)
    if status == "human" and info.get("held") and info.get("doc"):
        # Express 留着等人答框：记下这个回执号，人答完、单存完后用它补报「已写入 + 原单号」（operator_idle）
        from .express_operator import host as operator_host

        operator_host.host().note_late(str(info.get("batch") or ""), str(info["doc"]), task.id,
                                       str(getattr(cfg, "profile_id", "") or ""))
    return outcome


def operator_idle(cfg=None, qc=None) -> None:
    """写账线队列空时：代录宿主已经在用（导入过）才叫它看看要不要退出 Express；没代录过什么都不做、不导入。
    ``cfg`` / ``qc``（这个成员）：留着等人答框的单，人答完、单在账套里存完后用原回执号补报「已写入 + 原单号」（代录 held，
    11-14；服务端只收这一种迟到终态）。补报被拒（4xx）不再试，网络错下次空闲再试。"""
    module = sys.modules.get(__name__.rsplit(".", 1)[0] + ".express_operator.host")
    if module is None or getattr(module, "_HOST", None) is None:
        return
    try:
        module._HOST.idle()
    except Exception:  # noqa: BLE001
        pass
    if cfg is None or qc is None:
        return
    try:
        late = module._HOST.late_results(str(getattr(cfg, "profile_id", "") or ""))
    except Exception:  # noqa: BLE001
        return
    for item in late:
        try:
            qc.ack_success(item["ack"], extracted_invoice_no=item["docnum"],
                           meta={"operator": {"batch": item["batch"], "doc": item["doc"], "docnum": item["docnum"],
                                              "account_dir": item["account_dir"]}})
            log.info(f"operator late result · ack={item['ack']} · doc={item['doc']} · docnum={item['docnum']}")
            module._HOST.late_done(item["batch"], item["doc"])
        except Exception as exc:  # noqa: BLE001
            code = getattr(getattr(exc, "response", None), "status_code", 0) or 0
            log.warning(f"operator late result refused · ack={item['ack']} · {type(exc).__name__} {code}")
            if 400 <= int(code) < 500:
                module._HOST.late_done(item["batch"], item["doc"])  # 服务端不收（已再派 / 单号对不上）：不再试


OPERATOR_CONTROL_ACTIONS = ("answer",)


def operator_controls(qc) -> list:
    """领单回复带来的代录指令（``operator_controls``，1.12.23 ④）在取任务线程里执行、与录单不并发：现在只有 ``answer``
    （对话里人选了留着的业务选择框的某个钮 → 核框没变、按钮还在才点）。代录宿主没起过（这台没留着等人的单）就什么都不做、不导入。
    回每条的结果（只记日志）。"""
    take = getattr(qc, "take_operator_controls", None)
    controls = take() if callable(take) else []
    if not controls:
        return []
    module = sys.modules.get(__name__.rsplit(".", 1)[0] + ".express_operator.host")
    host = getattr(module, "_HOST", None) if module is not None else None
    out = []
    for item in controls:
        action = str(item.get("action") or "")
        if action not in OPERATOR_CONTROL_ACTIONS or host is None:
            out.append({"action": action, "state": "not_held"})
            continue
        try:
            result = host.answer_dialog(str(item.get("batch") or ""), str(item.get("doc") or ""),
                                        str(item.get("digest") or ""), str(item.get("button") or ""))
        except Exception as exc:  # noqa: BLE001 — 点不了照实记，不影响领单
            result = {"state": "error", "error": type(exc).__name__}
        log.info(f"operator control · {action} · batch={item.get('batch')} · doc={item.get('doc')} · {result.get('state')}")
        out.append({"action": action, **result})
    return out


def places_of(cfg) -> tuple:
    """这台电脑的「Express 位置」（全局设置，express_places，用户 10-24）。"""
    return tuple(place for place in (getattr(cfg, "express_places", None) or ()) if str(place or "").strip())


def member_places(cfg) -> Optional[list]:
    """给这个成员读的位置（11-07 共用电脑隔离：每个位置记给哪几种成员，express_places.places_for）。还没有位置清单（旧文件，
    profile_store 读的时候会换算出来）回 None = 不按位置筛；有清单但一个都不给这个成员回 []（什么都不扫、不报）。"""
    from .express_places import places_for

    places = places_of(cfg)
    if not places:
        return None
    kind = str(getattr(cfg, "channel", "") or "cowork")
    return places_for(places, getattr(cfg, "place_channels", None) or (), kind)


def _member_or_all_places(cfg) -> list:
    """找新年度用的位置：给这个成员的；还没有位置清单时是空（不找，同以前 places_of 为空）。"""
    places = member_places(cfg)
    return list(places_of(cfg)) if places is None else places


def _in_member_places(cfg, path: str) -> bool:
    """``path`` 在给这个成员的位置下面（还没有位置清单时都算在）。"""
    from .express_places import within

    places = member_places(cfg)
    return places is None or (bool(str(path or "").strip()) and within(path, places))


def scan_roots(cfg, authorized: list) -> list:
    """心跳要扫的数据根：只扫给这个成员的位置下面的（用户 10-24「我选择了c盘，就只扫描c盘的exp，别搞出s盘」；11-07 起
    同一台电脑上 Cowork 与 ERP 成员各读勾给自己的位置）。还没有位置清单时照旧扫全部授权的。"""
    from .express_places import reaches

    places = member_places(cfg)
    return [root for root in authorized if reaches(root, places)] if places is not None else authorized


def places_scope(cfg, rows: list) -> list:
    """只报给这个成员的位置下面的账套：成员记录里万一还留着位置外的数据根、本机清单里还有上次报的，也不报出去；位置选的是
    某几本账套（11-14）就只报这几本（``express_places.row_in``，同一个年度里别的账套不报）。"""
    from .express_places import row_in

    places = member_places(cfg)
    return [row for row in rows if row_in(row, places)] if places is not None else rows


def _outcome_for(error_code: Optional[str]) -> Optional[str]:
    """DBF 写错误码 → 云端 V3 outcome(细粒度状态)。未映射 → None(走默认 failed)。"""
    from . import product_master, stock_template
    from .dbf_writer import ERR_INDEX, ERR_WAITING_LOCK
    from .dbf_sales import ERR_CUSTOMER_AMBIGUOUS, ERR_CUSTOMER_DUP
    from .dbf_writer import (
        ERR_FIELD_WIDTH,
        ERR_LOCATION,
        ERR_SUPPLIER_AMBIGUOUS,
        ERR_SUPPLIER_DUP,
    )

    return {
        ERR_WAITING_LOCK: "waiting_lock",  # Express 占用 → 重试不烧次数
        ERR_INDEX: "rolled_back",  # 写了一半已恢复备份
        # 共享增量写失败后撤销日志没撤干净（shared_write）：再写可能重复，转人工核对这张单
        "WRITE_UNDO_INCOMPLETE": "needs_review",
        ERR_SUPPLIER_DUP: "needs_review",  # 疑似重复供应商 → 人工确认
        ERR_CUSTOMER_DUP: "needs_review",
        # 同税号多档定不出 / 字段超宽:重试结论也一样,要人选档或改票(2026-09-28 压测:先按普通失败重试 3 次)。
        ERR_CUSTOMER_AMBIGUOUS: "needs_review",
        ERR_SUPPLIER_AMBIGUOUS: "needs_review",
        ERR_FIELD_WIDTH: "needs_review",
        # 仓库码不在这套账的仓库代码表里:重试结论一样,要人改单或在 Express 建仓
        ERR_LOCATION: "needs_review",
        # 新建库存品的存货科目组不合格 / 没配:要人选一次组(1.11.0)
        stock_template.ERR_STOCK_GROUP: "needs_review",
        # 物料科目组的存货 / 购货科目不在科目表(原生 1155 整张拒存):要人在 Express 改科目组(1.12.18)
        "ITEM_GROUP_ACCOUNT_MISSING": "needs_review",
        # 直接记科目的行要的「编码 = 科目码」的商品已是一件库存品:重试结论一样,要人处理(1.12.11)
        product_master.ERR_ACCOUNT_ITEM_STOCK: "needs_review",
        # ERP 的单写进已关账的会计期:重试结论一样(1.12.0)
        "PERIOD_LOCKED": "needs_review",
        # 账套不允许负库存、库存不够(出入库第一期,stock_guard):重试结论一样,要人补货或改单
        "STOCK_INSUFFICIENT": "needs_review",
        # 明细数量的小数位多于账套设置(price_digits):重试结论一样,要人改数量
        "QTY_DECIMALS": "needs_review",
        # 正式包缺 Express 索引重建程序(10-25):重试结论一样,要重装 CC 桌面版
        "REINDEX_UNAVAILABLE": "needs_review",
        # 库存单(载荷 6):账套没有这个单别的单据簿 / 科目不能记账 / 存货认不出,重试结论一样(验收 10-25)
        "JOURNAL_BOOK_NOT_FOUND": "needs_review",
        "ACCOUNT_NOT_POSTABLE": "needs_review",
        "STOCK_ITEM_NOT_FOUND": "needs_review",
        # 作废:原单在 Express 里被改过 / 找不到(载荷 8,dbf_void),重试结论一样,要人核对
        "VOID_DOCUMENT_CHANGED": "needs_review",
        "VOID_DOCUMENT_NOT_FOUND": "needs_review",
        # 收银退货单 SR(载荷 10,dbf_refund):原单找不到 / 金额在 Express 里被改过 / 原单没有这一行 / 退得比原单多,重试结论一样
        "REFUND_ORIGINAL_NOT_FOUND": "needs_review",
        "REFUND_CUSTOMER_NOT_COPIED": "needs_review",
        "REFUND_ORIGINAL_CHANGED": "needs_review",
        "REFUND_LINE_NOT_FOUND": "needs_review",
        "REFUND_EXCEEDS_ORIGINAL": "needs_review",
        # 赊购单服务品进项税口径账套历史定不了、载荷没给(10-29):重试结论一样,要人选一次
        "SERVICE_VAT_BASIS_CHOICE": "needs_review",
        # 收款单 RE(载荷 20,dbf_receipt):发票已被收 / 找不到、收款方式不能用、没设现金科目,重试结论一样,要人处理(整单没写)
        "already_collected": "needs_review",
        "invoice_not_found": "needs_review",
        "receipt_type_invalid": "needs_review",
        "cash_account_missing": "needs_review",
        "deposit_account_missing": "needs_review",   # 载荷 23：抵了定金但账套没设定金科目
        # 载荷 21（引导录入，guided）：要人在引导卡上定一题（单位 / 出库成本 / 现金科目，回执 meta.choice 带候选），
        # 或新键的值不在这本账套里（单位码、分类、对方类型），重试结论一样（整单没写）
        "UNIT_CHOICE": "needs_review",
        "COST_BASIS_CHOICE": "needs_review",
        "CASH_ACCOUNT_CHOICE": "needs_review",
        "UNIT_CODE_NOT_FOUND": "needs_review",
        "ITEM_GROUP_NOT_FOUND": "needs_review",
        "PARTY_TYPE_NOT_FOUND": "needs_review",
    }.get(error_code or "")


def _push_meta(res, direction: str, account_dir: str, *, writer: str = "") -> dict:
    """构造回传云端的富元数据(诚实展示·见 doc32 §6)。"""
    from .version import VERSION

    from . import dbf_schema as S

    m = {
        "companion_version": VERSION,
        "doc_type": direction if direction in ("sales", "stock", "receipt") else "purchase",
        "account_dir": str(account_dir or ""),
    }
    # 配置里的路径若会被系统改写落点(UNC 少反斜杠→写进本机 C: 影子目录),上报真实落点。
    # 一致时不报,保持 meta 精简;写入闸已先行拒绝这种路径,这里只为留痕可诊断。
    resolved = S.path_ambiguity(account_dir)
    if resolved:
        m["account_dir_resolved"] = resolved
    if res.docnum:
        m["docnum"] = res.docnum
    # ERP 里实际用的客户/供应商码。导出复核表要靠它:会计清理误建的档、或核对配对
    # 对不对,光有"新建/复用"没有码没法动手。
    party = str(getattr(res, "party_code", "") or "").strip()
    if party:
        m["party_code"] = party
    # 「写成功但有一部分没写」必须自己说出来:会计期间判不出时应收/应付月桶不写,对账单会少
    # 一笔而试算表照样平 —— 不报就是静默漏账,几个月后才由会计对账发现。
    notes = getattr(res, "notes", None)
    if notes:
        m["notes"] = dict(notes)
    # 「到底进没进去」的唯一判据(同一任务重发、上次已写过时为 False,见 task_journal)。
    m["written"] = bool(res.written)
    # 失败时的结构化现场证据(读回校验/明细不符)→ 云端据此定位卡在哪个表哪一行,不用
    # 再让会计把红字一个字一个字抄回来。成功路径恒无(见 DbfWriteResult.evidence)。
    if getattr(res, "evidence", None):
        m["evidence"] = res.evidence
    # 载荷 21（引导录入）：要人定一题时的候选 {code, line, name, stkcod, units, unit_table, balance, cash_account, lines}，
    # 服务端据此在引导卡上出题。别的失败与成功路径恒无。
    if getattr(res, "choice", None):
        m["choice"] = dict(res.choice)
    # 库存不足的结构化明细 [{stkcod, loccod, need, have, name?, new?}]：随单新建的物料没有物料码，两产品按 name / new 显示
    # 「{品名}：新物料，没有库存」；原文格式不变（旧解析照用）。
    if getattr(res, "shortages", None):
        m["shortages"] = list(res.shortages)
    # 库存不足是因为账套「扣成负库存要批准」（ISINFO.NEGAUTH）：两产品换成「需要批准」那一句。只在是这个原因时带
    if getattr(res, "approval", False):
        m["approval"] = True
    if res.ok:
        m["index_requery"] = True  # write_* 仅在 _verify_index 回查命中后才 ok
        key = "created_customer" if direction == "sales" else "created_supplier"
        m[key] = bool(getattr(res, "created_party", False))
        # True = 同一任务重发、上次已写过,本次未重写(docnum 是上次写的那张)。
        m["duplicate_skipped"] = bool(getattr(res, "skipped", False))
        # 写完顺手核对(数字会计员第 3 期第 6 条):{state, fields, party}。随 meta 进 task_journal,重发时照样带回。
        if getattr(res, "verify", None):
            m["verify"] = dict(res.verify)
        # 销货单实际记的收入（收入照物料科目组记，可能与载荷科目不同，1.12.18）：服务端读回比分录按它
        if getattr(res, "revenue", None):
            m["revenue"] = list(res.revenue)
        # 收款单 RE（载荷 20）：单号与每张发票收后的余额 {docnum, invoices: [{docnum, remaining_after}]}
        if getattr(res, "receipt", None):
            m["receipt"] = dict(res.receipt)
        # 这张单实际记的录入人（授权的 Express 账户名或 PEARNLY）：服务端存进推送记录 / 写账件，查得到是谁的名义写的
        if writer:
            m["writer"] = writer
    if (getattr(res, "error_code", "") or "") in (
        "CDX_REINDEX_FAILED",
        "ACCOUNT_BUSY_LOCKED",
    ):
        m["rolled_back"] = bool(getattr(res, "backup_dir", None))
    return m


def route_task(cfg: CompanionConfig, qc: QueueClient, task):
    """单票路由:全部走 DBF 直写(采购/销项按 direction 标签在 _handle_dbf_task 内分表)。
    返回 _handle_dbf_task 的 outcome(None=写成功 · 非空=失败/等待)。"""
    return _handle_dbf_task(cfg, qc, task)


def _sync_account_set(cfg: CompanionConfig, hb: dict) -> None:
    """以云端为准同步账套名(C3 期望值·与 payload.account_set 同源);云端没回则不动本地所选。"""
    if not isinstance(hb, dict) or not (cfg.account_dir or "").strip():
        return  # 还没有默认账套的成员（pairing.pair_waiting）等本机读到了自己定，不拿服务端记着的旧名字凑半个
    new_set = str(hb.get("account_set") or "").strip()
    if new_set and new_set != (cfg.account_set or ""):
        cfg.update(account_set=new_set).save()
        log.info("[heartbeat] 账套名同步自云端 · account_set=%s", new_set)


def _settle_account(cfg: CompanionConfig, rows: list) -> None:
    """连上时账套读不到的成员（pairing.pair_waiting，D-107）：读到账套后定下内部默认账套，同配对时的取法（名单里第一个够得到的，
    科目取它的默认值）。已有默认账套的不动；写账一律按任务带的账套，不落这一个。"""
    if (cfg.account_dir or "").strip():
        return
    row = next((item for item in rows if item.get("writable") and str(item.get("path") or "").strip()), None)
    if row is None:
        return
    from .pairing import ACCOUNT_MAP_KEYS

    path, root = str(row["path"]), str(row.get("root") or "")
    mapping = row.get("mapping") if isinstance(row.get("mapping"), dict) else {}
    cfg.update(account_dir=path, account_set=path, account_company=str(row.get("company") or ""),
               account_set_row=int(row.get("row") or 0), express_root=root, waiting_account=False,
               express_exe=root and ntpath.join(root, "ExpressI.exe"),
               **{key: str(mapping.get(key) or "") for key in ACCOUNT_MAP_KEYS}).save()
    log.info("[heartbeat] 账套读到了，定下默认账套 · profile=%s", getattr(cfg, "profile_id", ""))


def _sync_connection_identity(cfg: CompanionConfig, hb: dict) -> None:
    connection = hb.get("connection") if isinstance(hb, dict) else None
    if not isinstance(connection, dict):
        return
    changes = {
        "endpoint_id": str(connection.get("endpoint_id") or "").strip(),
        "endpoint_name": str(connection.get("endpoint_name") or "").strip(),
        "pearnly_account": str(connection.get("pearnly_account") or "").strip(),
    }
    if any(getattr(cfg, key, "") != value for key, value in changes.items()):
        cfg.update(**changes).save()


def _remember_roots(cfg: CompanionConfig, authorized: list, found) -> None:
    """「重新读取」或每天自动查找找到的新年度文件夹记进授权名单:以后照常扫描,推送时也认。

    数据根是整台电脑的（express_machine）：找到的写进这台电脑的全部 Express 成员，不只是这次扫描的那个成员。
    原来只记进扫到它的成员，同一台电脑上勾了上一级位置的 ERP 成员就一直看不到新年度（10-24 验收问题 16：
    Cowork 成员「重新读取」找到 71EXP，ERP 成员仍只有 70EXP；找新年度的 24 小时计时是整台电脑一份，每天自动查找也一样）。"""
    if not isinstance(found, list):
        return
    from .express_places import reaches

    known = {_norm_path(root) for root in authorized}
    places = places_of(cfg)
    added = [str(root) for root in found if str(root or "").strip() and _norm_path(root) not in known
             and (not places or reaches(root, places))]
    if not added:
        return
    cfg.update(authorized_roots=[*authorized, *added]).save()
    log.info("[heartbeat] 新授权年度文件夹 %d 个", len(added))
    _share_roots(cfg, added)


def _store_of(cfg: CompanionConfig):
    """这份配置读自的成员记录（ProfileStore 读出 / 存盘时挂上的 `_profile_store`；托盘线程复制配置、把存盘换成带「暂停」的包装后
    也还在）。原来从 `_profile_save.__self__` 取，托盘包装成 lambda 后取不到，补数据根悄悄不做（10-24 验收：45395252 包 71EXP 补不进）。"""
    store = getattr(cfg, "_profile_store", None)
    if store is None or not hasattr(store, "profiles"):
        log.warning("[heartbeat] 这个成员的配置不是从本机成员记录读出的，跳过数据根同步 · profile=%s",
                    getattr(cfg, "profile_id", ""))
        return None
    return store


def _share_roots(cfg: CompanionConfig, added: list) -> None:
    """把新年度文件夹写进同一台电脑上其余 Express 成员的记录（暂停的也写；只读文件夹的成员没有 Express 数据根，不写）。
    用这份配置读自的那份成员记录（取任务线程的各成员共用一份），不另读文件。"""
    store = _store_of(cfg)
    if store is None:
        return
    try:
        from .express_machine import express_members

        own = str(getattr(cfg, "profile_id", "") or "")
        for record in express_members(store):
            if record.profile_id == own:
                continue
            roots = list(record.authorized_roots or ())
            missing = [root for root in added if not any(_norm_path(root) == _norm_path(item) for item in roots)]
            if missing:
                store.save_profile(store.runtime_config(record.profile_id).update(
                    authorized_roots=[*roots, *missing]), paused=record.paused)
    except Exception:
        log.exception("[heartbeat] 新年度文件夹写进其余成员失败（各成员下一拍心跳前照样补，_adopt_machine_roots）")


def _adopt_machine_roots(cfg: CompanionConfig) -> None:
    """每拍心跳前：这台电脑别的成员有、这个成员没有的数据根补进来并存盘（数据根是整台电脑的，express_machine.machine_roots）。

    补的是已经分开的情况：1.12.0 以前找到的新年度只记进扫到它的成员（10-24 验收：71EXP 只在 Cowork 成员里，ERP 成员一直没有）；
    也补同一进程里各成员的配置副本——别的成员写进记录的，这份副本看不到，不补的话它下次存盘会把记录里的新年度盖掉。
    只加不减：去掉数据根走设置里的「重新查找」（express_machine.apply_roots，整台电脑一起换，并重启取任务线程）。"""
    if getattr(cfg, "kind", "express") == "folder":
        return  # 只读文件夹成员没有 Express 数据根
    authorized = list(getattr(cfg, "authorized_roots", None) or ())
    if not authorized:
        return  # 还没配对（没有授权名单）不加
    store = _store_of(cfg)
    if store is None:
        return
    try:
        from .express_machine import machine_roots

        _follow_places(cfg, store)
        roots = machine_roots(store)
    except Exception:
        log.exception("[heartbeat] 读这台电脑的数据根失败（忽略）")
        return
    from .express_places import reaches

    own = [getattr(cfg, "express_root", "") or "", *authorized]
    places = places_of(cfg)
    missing = [root for root in roots if not any(_norm_path(root) == _norm_path(item) for item in own if item)
               and (not places or reaches(root, places))]
    if missing:
        # 别的成员手里的旧副本可能还带着已经没了的数据根（它自己下一次完整扫描时才去掉，_drop_gone_roots）：不补进来
        from .express_machine import gone_test

        gone = gone_test(wait=False)
        missing = [root for root in missing if not gone(root)]
    if missing:
        cfg.update(authorized_roots=[*authorized, *missing]).save()
        log.info("[heartbeat] 补上这台电脑其余成员的数据根 %d 个", len(missing))


def _follow_places(cfg: CompanionConfig, store) -> None:
    """这一拍用文件里此刻的「Express 位置」：取任务线程的成员记录与配置副本是启动时读的，设置里刚移除了位置、线程还没换
    （协作式重启要等这一拍做完）时，不再扫、不再报、不再补已移除位置下的年度（12-15 测试机 2）。读不到就照手里的。"""
    from .profile_store import PLACE_FIELDS

    refresh = getattr(store, "refresh", None)
    if refresh is None:
        return
    try:
        refresh()
        for name in PLACE_FIELDS:   # 存盘时这几项本来就取文件里的（profile_store.PLACE_FIELDS），这里只让扫描跟上
            setattr(cfg, name, getattr(store.global_settings, name))
    except Exception:
        log.warning("[heartbeat] 重读 Express 位置失败（照手里的）", exc_info=True)


def _drop_gone_roots(cfg: CompanionConfig) -> None:
    """账套清单整套扫完（完整快照）之后：成员记录里确实没了的数据根去掉并存盘（express_machine.prune_member：所在盘 / 共享
    访问得到、文件夹却不在才算没了；服务器关着、网络盘没连上的照旧保留；主根没了换成剩下的第一个，一个都不剩不改）。

    这个成员改自己的副本再存（同 _remember_roots）；同一台电脑其余 Express 成员的记录一并改（同 _share_roots，用取任务线程
    共用的那份成员记录，不另读文件），它们手里的旧副本在各自下一次完整扫描时自己去掉，_adopt_machine_roots 也不再把没了的补回来。
    只在完整快照之后做（启动后第一遍、登记表变了、每天兜底、网页「重新读取」），不每拍心跳去问；所在服务器在退避期内的不等。
    测试机 10-25：71EXP、72EXP 早删了，原来只有手动「重新查找」才去掉，平时一直留在授权名单里。"""
    if getattr(cfg, "kind", "express") == "folder" or not list(getattr(cfg, "authorized_roots", None) or ()):
        return
    try:
        from .express_machine import express_members, prune_member

        asked: dict = {}
        updates = prune_member(cfg, asked, wait=False)
        if updates:
            cfg.update(**updates).save()
            log.info("[heartbeat] 去掉已经不在的数据根，现在授权 %d 个", len(updates["authorized_roots"]))
        store = getattr(cfg, "_profile_store", None)   # 不是从本机成员记录读出的配置（测试替身）只改自己
        if store is None or not hasattr(store, "profiles"):
            return
        own = str(getattr(cfg, "profile_id", "") or "")
        for record in express_members(store):
            if record.profile_id == own:
                continue
            changes = prune_member(record, asked, wait=False)
            if changes:
                store.save_profile(store.runtime_config(record.profile_id).update(**changes), paused=record.paused)
    except Exception:
        log.exception("[heartbeat] 去掉已经不在的数据根失败（忽略，下一次完整扫描再试）")


def _member_key(cfg: CompanionConfig) -> str:
    """回复完成按成员记收到哪一刻（`away`）：成员编号，没有用站点地址。"""
    return str(getattr(cfg, "profile_id", "") or "") or str(getattr(cfg, "backend_url", "") or "")


def _offer_update(hb, on_update_available) -> None:
    """服务端随心跳回复带来我们最新发布的版本（`companion_latest`）：比本机新就交给托盘提示并更新。

    不另外定时去查（用户 2026-10-09：不要定时任务做更新检查，发布后客户端能收到就行）；心跳本来就每分钟一次。"""
    if on_update_available is None or not isinstance(hb, dict):
        return
    latest = hb.get("companion_latest")
    if not isinstance(latest, dict):
        return
    from .version import VERSION, version_tuple

    version = str(latest.get("version") or "").strip()
    url = str(latest.get("url") or "").strip()
    if version and url and version_tuple(version) > version_tuple(VERSION):
        on_update_available({"version": version, "url": url})


_CATALOG_INTERVAL_S = 1800  # 目录+指纹上报节流(慢于心跳 · 上万条不必每拍重扫重传)
_SHORT_WAIT_S = 240  # 名单缺着没读成的、又没有整份打底时，最多等多久再报（自己再读的间隔见 master_refresh._UNREAD_RETRY_S）
# 快照带着这些 = 名单不全：扫到一半、数据根或账套没读成、税号等几样没读成（服务端按税号认是哪家的）、位置所在的服务器不在
_SHORT_MARKS = ("partial", "unread_roots", "unread_paths", "refill_paths", "away")
_FULL_REPORT_S = 1800  # 账套名单没变时也至少每 30 分钟整份上传一次（服务端万一丢了也能补上）


def _report_digest(account_sets, accounts) -> str:
    """账套名单 + 科目表的指纹：和上次整份上传的一样，这一拍就只报在线。"""
    import hashlib
    import json

    raw = json.dumps([account_sets or [], accounts], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _mrerp_logins(cfg: CompanionConfig) -> Optional[list]:
    """这台电脑上授权过的、属于这个成员站点的 MR.ERP 连接号（凭据管理器里只读目标名，不读内容）；读不到回 None（不报）。"""
    try:
        from urllib.parse import urlsplit

        from .express_operator import credentials

        site = (urlsplit(str(cfg.backend_url or "")).hostname or "").lower()
        return credentials.mrerp_connections(site) if site else None
    except Exception:
        log.warning("读本机 MR.ERP 登录清单失败（这次心跳不报）", exc_info=True)
        return None


def _mrerp_users(cfg: CompanionConfig) -> Optional[dict]:
    """这台电脑上为这个成员站点授权的「MR.ERP 连接号 → 用户名」（凭据枚举里的用户名，不读密码；ADR-026 第 8 条，站点给代录
    批次租账号用）；读不到回 None（不报）。"""
    try:
        from urllib.parse import urlsplit

        from .express_operator import credentials

        site = (urlsplit(str(cfg.backend_url or "")).hostname or "").lower()
        return credentials.mrerp_users(site) if site else None
    except Exception:
        log.warning("读本机 MR.ERP 用户名失败（这次心跳不报）", exc_info=True)
        return None


def _operator_heartbeat(cfg: CompanionConfig, qc, state: dict, on_update_available=None) -> None:
    """MR.ERP 连接的成员（只读文件夹成员里会代录 MR.ERP 的，`config.polls_queue`）到点报到：只报这台电脑的版本、能代录的目标、
    本机授权的 MR.ERP 连接与用户名（服务端 `heartbeat._receive_operator` 只收这几项）；不扫 Express、不报账套与科目。绝不抛。"""
    now = time.time()
    if now - state.get("last_heartbeat", 0.0) < max(10, cfg.heartbeat_interval_s):
        return
    state["last_heartbeat"] = now
    try:
        from .payload_contract import SUPPORTED_PAYLOAD_VERSIONS, operator_targets
        from .version import VERSION

        hb = qc.health(
            companion_version=VERSION,
            max_payload_version=max(SUPPORTED_PAYLOAD_VERSIONS),
            operator_targets=list(operator_targets()),
            mrerp_logins=_mrerp_logins(cfg),
            mrerp_users=_mrerp_users(cfg),
            **away.fields(_member_key(cfg)),
        )
        _offer_update(hb, on_update_available)
        away.receive(_member_key(cfg), str(cfg.backend_url or ""), hb)
        log.info("[heartbeat] MR.ERP 成员报到")
        device_link.REJECTIONS.ok(cfg)
    except Exception as e:
        log.warning("[heartbeat] 上报失败(忽略): %s", e)
        if getattr(getattr(e, "response", None), "status_code", None) == 401:
            device_link.REJECTIONS.rejected(cfg)


# 账套清单扫完了一份新的完整快照（加 / 删 Express 位置、「重新查找」之后）：最少隔这么久就报，不等下一拍（每分钟一拍）
_SNAPSHOT_HEARTBEAT_MIN_S = 5


def _snapshot_waiting(cfg: CompanionConfig, state: dict, now: float) -> bool:
    """这个成员有一份比上次报过的更新、已经扫完的完整账套快照，且离上一拍至少 :data:`_SNAPSHOT_HEARTBEAT_MIN_S` 秒。"""
    if now - state.get("last_heartbeat", 0.0) < _SNAPSHOT_HEARTBEAT_MIN_S:
        return False
    try:
        from . import master_refresh

        authorized = list(getattr(cfg, "authorized_roots", None) or ())
        return master_refresh.complete_after(cfg.resolved_express_root() or "", cfg.account_dir or "",
                                             float(state.get("last_master", 0.0) or 0.0), scan_roots(cfg, authorized))
    except Exception:  # noqa: BLE001 — 判断不了就照常按每分钟一拍
        return False


def _ledger_watcher(cfg: CompanionConfig):
    """这个成员的盯账套（`ledger_watch`，11-22 即时同步）：名单随心跳回复的 ``watch_books``。"""
    from . import ledger_watch

    return ledger_watch.for_member(str(getattr(cfg, "profile_id", "") or "") or str(getattr(cfg, "backend_url", "")))


# 盯着的账套 ISINFO 变了（公司资料 / 6 个默认科目）→ 整套重扫一遍账套名单，下一拍把新科目随账套行报上去（12-18：原来要等每天一次的
# 重扫，改了默认科目两产品最长 24 小时仍按旧科目写）。最多这么久触发一次：大数据根整扫要几分钟，扫的途中再触发会把这一遍作废重来
# （`master_refresh.rescan_soon`），连着改几次设置会让名单一直扫不完；这期间漏掉的改动由每天一次的重扫兜底
_ISINFO_RESCAN_S = 900


def _rescan_on_settings(changes, state: dict, now: float) -> bool:
    """这一拍报的变化里有某本账套的 ISINFO（只认明确的表名；「说不清变了什么」的 ``*`` 是重挂句柄时报的，不算）：请下一拍整套重扫。"""
    if not any("ISINFO" in (item.get("tables") or ()) for item in changes or () if isinstance(item, dict)):
        return False
    if now - float(state.get("isinfo_rescan_at", 0.0) or 0.0) < _ISINFO_RESCAN_S:
        return False
    from . import master_refresh

    master_refresh.rescan_soon()
    state["isinfo_rescan_at"] = now
    return True


def _ledger_waiting(cfg: CompanionConfig, state: dict, now: float) -> bool:
    """盯着的账套有静下来的变化，且离上一拍至少 :data:`_SNAPSHOT_HEARTBEAT_MIN_S` 秒：提前报，不等每分钟那拍。"""
    if now - state.get("last_heartbeat", 0.0) < _SNAPSHOT_HEARTBEAT_MIN_S:
        return False
    try:
        return _ledger_watcher(cfg).ready()
    except Exception:  # noqa: BLE001 — 判断不了就照常按每分钟一拍
        return False


def _run_periodic(
    cfg: CompanionConfig, qc, state: dict, on_update_available=None
) -> None:
    """循环每拍调:到点则上报账套心跳(回复里带着最新发布版本,见 _offer_update)。绝不抛(隔离·不拖垮直写)。"""
    if getattr(cfg, "kind", "express") == "folder":
        return _operator_heartbeat(cfg, qc, state, on_update_available)
    now = time.time()
    refresh_request_id, refresh_scope, refresh_account_set = projection_refresh.command(
        state
    )
    if refresh_request_id or now - state.get("last_heartbeat", 0.0) >= max(
        10, cfg.heartbeat_interval_s
    ) or _snapshot_waiting(cfg, state, now) or _ledger_waiting(cfg, state, now):
        state["last_heartbeat"] = now
        watcher = None
        try:
            from . import update_block
            from .payload_contract import SUPPORTED_PAYLOAD_VERSIONS, operator_targets
            from .version import VERSION

            _adopt_machine_roots(cfg)
            root = cfg.resolved_express_root()
            authorized = list(getattr(cfg, "authorized_roots", None) or ())
            profile_id = str(getattr(cfg, "profile_id", "") or "")
            projection_refresh.load_account_sets(state, profile_id, cfg.account_dir or "")
            master, master_version, refresh_error = projection_refresh.collect_endpoint(
                state,
                root or "",
                cfg.account_dir or "",
                now,
                bool(refresh_request_id and refresh_scope == "endpoint"),
                scan_roots(cfg, authorized),
                # 新建的年度文件夹照样找进来，只在给这个成员的「Express 位置」下面找（用户 10-24：不再整台电脑、局域网去搜）
                discover=tuple(_member_or_all_places(cfg)),
            )
            # 扫得慢时先交「进行中」快照（读完的数据根换成新的、其余沿用上次报的，master_refresh / with_unread）：
            # 照常上报，但不算网页「重新读取」已完成、不存本机清单、不记新年度文件夹，等完整快照。
            complete = master is not None and not master.get("partial")
            if master is not None:
                if complete:
                    _remember_roots(cfg, authorized, master.get("roots"))
                    _drop_gone_roots(cfg)
                    root = cfg.resolved_express_root()
                    authorized = list(getattr(cfg, "authorized_roots", None) or ())
                    state["sets_scanned"] = True
                    state["sets_seen"] = projection_refresh.seen_keys(master, state.get("sets_settled") or [])
                # 没读成的有没有上次的名单打底：没有就补不出来，这份就是缺的（``sets_short``）。逐个数据根看：整台没有名单的（D-205），
                # 和早有名单、新加的位置还没读成的（D-233）都算。打底的在等的时候不换：缺着的这份不能当底
                before = places_scope(cfg, state.get("reported_account_sets") or [])
                state["sets_half"] = not complete
                if not before:
                    state.pop("sets_short_at", None)   # 头一次、或换了位置：重新等
                    state["sets_base"] = []
                base = state.setdefault("sets_base", before)
                # 位置只选了某几本的，同一数据根里别的账套每遍都读到、从不上报：不算新来的
                given = {**master, "account_sets": places_scope(cfg, master.get("account_sets") or [])}
                state["sets_short"] = bool(any(master.get(key) for key in _SHORT_MARKS) and (
                    not base or projection_refresh.gaps(given, base, state.get("sets_settled") or [])))
                projection_refresh.apply_endpoint_snapshot(
                    state, master, master_version
                )
                if complete:
                    state["sets_known"] = not any(master.get(key) for key in ("unread_roots", "unread_paths", "away"))
                    _settle_account(cfg, places_scope(cfg, state.get("reported_account_sets") or []))
                    root = cfg.resolved_express_root()
            # 这次启动还没扫完（大数据根要几分钟）：账套先用本机存的上次清单、科目先用本机索引里上次的科目表
            # （load_account_sets）；本机没有科目表时不报（报「0 个」服务端会盖掉上一份，这期间要人选的科目没有选项，
            # 2026-09-28 真机复测）。头一次启动、本机也没有清单时账套只报「没变」（下面 ``held``）。
            known_sets = places_scope(cfg, state.get("reported_account_sets") or [])
            known_accts = reported_accts = state.get("reported_accounts")
            # 缺着的名单先不报（D-200、D-205）：服务端按整份收，同期两本只剩先读到的那本，等着账套的单会不问人就写进它。扫到一半的等扫完；
            # 扫完了还有没读成的，等它自己再读。早就关掉的旧服务器也可能在授权里，等满 _SHORT_WAIT_S、或有人点了「重新读取」并读完，
            # 就照报读到的，从此拿它打底
            if known_sets and complete and state.get("sets_short"):
                state.setdefault("sets_short_at", now)
            # 等满那一刻正在重读、手上是读到一半的：等这一遍扫完再放
            if "sets_short_at" in state and (now - state["sets_short_at"] >= _SHORT_WAIT_S and not state.get("sets_half")
                                             or complete and refresh_scope == "endpoint"):
                state["sets_short"] = False
            if not state.get("sets_short"):
                if complete or state.pop("sets_short_at", None):
                    projection_refresh.save_account_sets(state, profile_id)   # 缺着的不存：重启后会被当成整份的底稿
                    projection_refresh.settle(state, profile_id)
                state.pop("sets_short_at", None)
                state.pop("sets_base", None)
            # 等着的时候来的读取请求也先不读、不答（目录会被记到所选账套名下），留到报名单那一拍；整份重读出错或超时的当拍答失败，不让网页
            # 一直等，名单仍只说「没变」（D-214）。扫到一半、还一本都没读到的也是等
            early = bool(state.get("sets_short")) if known_sets else not state.get("sets_scanned") or bool(state.get("sets_half"))
            # 名单不能当整份报：还在等，或名单是空的、又说不准是不是真的一份都没有（有数据根 / 位置所在的服务器不在）。空名单报上去，
            # 服务端会把这台电脑原来的账套全删掉（D-107）；有人点了「重新读取」也一样，那时答失败、不带名单（D-214）
            held = early or not known_sets and not state.get("sets_known")
            if refresh_scope == "account_set" and refresh_request_id and not early:
                projection_refresh.release_account(state, now)
            if early and not (refresh_scope == "endpoint" and refresh_error) and (
                refresh_scope != "account_set" or projection_refresh.held_account(state, now, _SHORT_WAIT_S)
            ):
                refresh_request_id = refresh_scope = refresh_account_set = refresh_error = ""
            sets = known_sets or []
            accts = known_accts or []
            # 随心跳上报客户所选账套整组(顶层 4 键·对齐云端契约)。account_set 唯一键 = 账套 PATH。
            # 所选账套不在给这个成员的位置里（同一台电脑上 ERP 成员没勾那个位置，11-07）：不报它的名字与目录
            own_selected = _in_member_places(cfg, cfg.account_dir or "")
            selected = {
                "account_set": cfg.account_set or "",
                "account_dir": cfg.account_dir or "",
                "account_company": cfg.account_company or "",
                "account_set_row": int(cfg.account_set_row or 0),
                "express_root": root or "",
            } if own_selected else {"account_set": "", "account_dir": "", "account_company": "", "account_set_row": 0,
                                    "express_root": ""}
            mapping = {
                k: (getattr(cfg, k, "") or "")
                for k in (
                    "revenue_acc",
                    "ar_acc",
                    "vat_output_acc",
                    "fallback_acc",
                    "ap_acc",
                    "vat_input_acc",
                )
            }
            catalog = None
            catalog_version = 0.0
            routine_catalog = False
            refreshed_accounts = None
            refresh_ready = False
            if refresh_request_id and refresh_scope == "account_set":
                # 云端请读的那份账套（可以不是本机所选的，1.5.1 起云端会按需请读）：只读、不改所选账套；
                # 读回的目录与科目表这一拍随 master_refresh_account_set 上报，云端存到那份账套名下。
                (
                    catalog,
                    refreshed_accounts,
                    catalog_version,
                    refresh_error,
                    refresh_ready,
                ) = projection_refresh.collect_account(
                    state, sets, refresh_account_set, now, roots=[root or "", *authorized]
                )
            elif (
                cfg.account_dir
                and own_selected
                and now - state.get("last_catalog", 0.0) >= _CATALOG_INTERVAL_S
            ):
                from .catalog_refresh import request_catalog

                catalog, catalog_version = request_catalog(
                    cfg.account_dir,
                    newer_than=float(state.get("last_catalog", 0.0) or 0.0),
                )
                routine_catalog = True
                if held:
                    # 服务端还没有这台的名单，单独报去的目录它认不出是哪本、会丢掉，这边却记成已报、30 分钟内不再带（D-200）：
                    # 后台照读，读好的等名单报的那一拍再带
                    catalog, catalog_version = None, 0.0
            if refreshed_accounts is not None:
                accts = known_accts = refreshed_accounts
            if held and refresh_request_id and not refresh_error and (complete if refresh_scope == "endpoint" else refresh_ready):
                # 读完了却一本都没读到（服务器不在）：答失败。名单「没变」时服务端不给单本读成的收尾，也按失败答、不带目录
                refresh_error, refresh_ready, catalog, accts, known_accts = "ERR_ACCOUNT_SET_EMPTY", False, None, reported_accts or [], reported_accts
            refresh_fields, acknowledged_refresh = projection_refresh.heartbeat_ack(
                refresh_request_id,
                refresh_scope,
                refresh_account_set,
                endpoint_ready=complete,
                account_ready=refresh_ready,
                error=refresh_error,
            )
            # 心跳瘦身（2026-10-08）：账套名单与科目表和上次整份上传的一样、服务端也认「没变」时，只报在线；
            # 下面几种照旧整份上传：网页要求重新读取、这次带目录、距上次整份已满 30 分钟、刚启动或换了配对码（state 重置）。
            digest = _report_digest(known_sets, known_accts)
            slim = bool(
                state.get("unchanged_ok")
                and not refresh_request_id
                and catalog is None
                and digest == state.get("sent_digest")
                and now - float(state.get("sent_full_at", 0.0) or 0.0) < _FULL_REPORT_S
            )
            # 盯着的账套变了哪几张表（ledger_watch）：随这一拍报，报成功才清掉，失败下一拍再带
            watcher = _ledger_watcher(cfg)
            changes = watcher.take()
            hb = qc.health(
                account_sets=None if slim or held else known_sets,
                accounts=None if slim else known_accts,
                account_sets_unchanged=slim or held,
                method=cfg.method,
                selected=selected,
                mapping=mapping,
                catalog=catalog,
                companion_version=VERSION,
                max_payload_version=max(SUPPORTED_PAYLOAD_VERSIONS),
                # 能代录到哪些目标（ADR-026）：服务端只把 Express 以外目标的代录单派给报了它的电脑
                operator_targets=list(operator_targets()),
                # 这台电脑上已授权了这个站点哪些 MR.ERP 连接（ADR-026 第 7 条，只有连接号）
                mrerp_logins=_mrerp_logins(cfg),
                # 同一批连接的用户名（站点按「网址 + 用户名」给代录批次租账号，ADR-026 第 8 条；不报密码）
                mrerp_users=_mrerp_users(cfg),
                # Express 索引重建程序在不在、能不能跑(10-25;缺了写单会拒写转人工,服务端电脑记录里看得到)
                reindex_runner=cdx_reindex.runner_status(),
                # 自动更新被 Windows 拦下（版本 + 时刻）；没被拦报 None，云端据此清掉旧值（update_block.py）
                update_blocked=update_block.reported(),
                # 新版下好了、在等遗留的写入撤销日志处理完才装：版本与原因码，没在等是空串（update_block.held）
                update_hold=update_block.held(),
                ledger_changes=changes or None,
                **away.fields(_member_key(cfg)),   # 回复完成（12-04 E12）：页面被暂停时由托盘弹
                **refresh_fields,
            )
            watcher.done(True)
            _rescan_on_settings(changes, state, now)
            # 要盯哪几本（服务端按已接公司的现用账套给，本机路径）；没带 = 一本都不盯（旧服务端、没接公司）
            watcher.sync(hb.get("watch_books") if isinstance(hb, dict) else None)
            if not slim and not held:
                state["sent_digest"] = digest
                state["sent_full_at"] = now
            state["unchanged_ok"] = bool(isinstance(hb, dict) and hb.get("account_sets_unchanged_ok"))
            if catalog_version and routine_catalog:
                # 只记所选账套的例行上报：按账套读别的账套不推迟所选账套每 30 分钟那一次
                state["last_catalog"] = catalog_version
            _sync_account_set(cfg, hb)
            _sync_connection_identity(cfg, hb)
            _offer_update(hb, on_update_available)
            away.receive(_member_key(cfg), str(cfg.backend_url or ""), hb)
            next_refresh = hb.get("master_refresh") if isinstance(hb, dict) else None
            command_kept = projection_refresh.remember(state, next_refresh)
            if not command_kept and acknowledged_refresh:
                projection_refresh.clear(state)
            log.info(
                "[heartbeat] 上报账套 %d 个 · 可写 %d · 科目 %d",
                len(sets),
                sum(1 for s in sets if s.get("writable")),
                len(accts),
            )
            device_link.REJECTIONS.ok(cfg)
        except Exception as e:
            if watcher is not None:
                watcher.done(False)
            log.warning("[heartbeat] 上报失败(忽略): %s", e)
            # 服务端一直不认这把密钥（连续 401）：标出来，对话页打开时自动重新登记换新（device_link.Rejections）
            if getattr(getattr(e, "response", None), "status_code", None) == 401:
                device_link.REJECTIONS.rejected(cfg)


# 连续 N 次心跳/拉取失败才判离线 —— 容忍部署重启(~20s)/ 瞬时网络闪断,
# 避免一拍打空就误报「连不上」。单拍 ~poll_interval,3 次≈1 分多钟。
OFFLINE_AFTER_FAILS = 3


_startup_done = False


def startup_recovery() -> None:
    """CC 启动、开始领单之前做一次（托盘与 --headless 走 ``MultiProfileWorker.run_forever``，测试 / 旧入口走 :func:`run_poll_loop`，
    两处开头都调；一个进程只做第一次）：

    - 上次没走完的直写（断电 / 被杀在 runner 两段之间）按撤销日志撤回（``shared_write.recover_leftovers``，照写 12-04）；
    - 上次退出前还排着的 Express 丢行补齐（落盘清单）照记下的起点重新排一轮（``express_repair.resume``）。

    两步各自出错只记日志、不影响启动；runner 不在（开发机 / 缺包）两步都跳过（code review 1204 第 1 条：以前只写在
    ``run_poll_loop`` 里，正式入口从不调用）。"""
    global _startup_done
    if _startup_done:
        return
    _startup_done = True
    try:
        if not cdx_reindex.runner_available():
            return
    except Exception:
        log.exception("startup recovery: runner check failed")
        return
    try:
        shared_write.recover_leftovers()
    except Exception:
        log.exception("leftover write recovery failed")
    try:
        from . import express_repair

        express_repair.resume()
    except Exception:
        log.exception("pending express repair resume failed")


def run_poll_loop(
    cfg: CompanionConfig,
    *,
    handle_task: Callable[[QueueClient, object], object],
    should_stop: Callable[[], bool],
    on_connect: Optional[Callable[[QueueClient], None]] = None,
    on_poll_error: Optional[Callable[[Exception], None]] = None,
    on_poll_ok: Optional[Callable[[], None]] = None,
    on_batch_done: Optional[Callable[[], None]] = None,
    on_update_available: Optional[Callable[[dict], None]] = None,
    on_tick: Optional[Callable[[], None]] = None,
) -> None:
    """出站拉取循环壳:周期心跳/自动更新检查 → poll → 交 handle_task。GUI/CLI 共用。

    handle_task(qc, task):单票处理(直写 · 含自身 ack 与状态 · 返回值不被本循环消费,成败计数
    由 GUI 在回调内自行结算)。should_stop():True 即退。on_connect(qc):连接就绪(启动一次)。
    on_poll_error(exc):连续失败达 OFFLINE_AFTER_FAILS 次才回调(判离线)。on_poll_ok():
    失败后首个成功拍回调(断线恢复 → 托盘回绿,不必重配对)。on_batch_done():队列转空且本批
    【处理过至少一张(无论成败)】时回调 → 由回调按成功/失败张数弹诚实三态通知。
    on_update_available({version,url}):发现新版回调(托盘据此提示更新)。
    on_tick():每拍开头调一次(哪怕这拍 poll/写盘随后卡住,已盖过时标)—— 供看门狗判存活。
    """
    state = {"last_heartbeat": 0.0}
    qc_cfg = QueueClientConfig(
        backend_url=cfg.backend_url,
        bearer_token=cfg.bearer_token,
        companion_id=cfg.companion_id,
    )
    fail_streak = 0
    processed = (
        0  # 本批已处理票数(成功或失败均计;队列转空即结算批次通知,由回调按成败分态)
    )
    with QueueClient(qc_cfg) as qc:
        if on_connect:
            on_connect(qc)
        startup_recovery()
        while not should_stop():
            if on_tick:
                on_tick()  # 盖存活时标(在本拍任何阻塞调用之前)→ 看门狗据此判卡死
            try:
                _run_periodic(cfg, qc, state, on_update_available)
                task = qc.poll()
                operator_controls(qc)
                take_refresh = getattr(qc, "take_master_refresh", None)
                refresh_command = take_refresh() if callable(take_refresh) else None
                if projection_refresh.remember(state, refresh_command):
                    state["last_heartbeat"] = 0.0
            except Exception as e:
                fail_streak += 1
                if fail_streak >= OFFLINE_AFTER_FAILS and on_poll_error:
                    on_poll_error(e)
                time.sleep(cfg.poll_interval_ms / 1000)
                continue
            # 这一拍成功:若之前在失败中(含已判离线)→ 通知恢复,托盘自动回在线。
            if fail_streak:
                fail_streak = 0
                if on_poll_ok:
                    on_poll_ok()
            if task is None:
                if processed and on_batch_done:
                    try:
                        on_batch_done()
                    except Exception:
                        log.exception("[after-batch] 完成通知崩溃(隔离 · 不影响直写)")
                processed = 0
                time.sleep(cfg.poll_interval_ms / 1000)
                continue
            from . import write_presence

            with write_presence.keep_present([(cfg, state)]):   # 写单期间旁路线程照常报在线（大账套一张单可超过 3 分钟）
                handle_task(qc, task)
            processed += 1
    # 这个成员停了（退出 / 换配对）：关掉它盯账套的线程，下次连上按心跳回复重开
    try:
        _ledger_watcher(cfg).close()
    except Exception:  # noqa: BLE001
        log.exception("[ledger-watch] 关闭失败(忽略)")
