"""本地短事务撞上数据库冲突时整笔重来（Cowork 各域共用，不依赖任何业务域；10-20 从 `push.application.conflicts` 搬来）。

站点库 MariaDB 11.8 开着快照隔离：一笔事务先做过一致性读（建立读视图），之后加锁读 / 改的行在这之后被别的事务改过并提交，
就报 1020（``ER_CHECKREAD``）；互相等锁报 1213（``ER_LOCK_DEADLOCK``）。Frappe 把这两个码都抛成 ``frappe.QueryDeadlockError``
（`frappe.database.mariadb.database.is_deadlocked`，线上镜像核过）。

为什么整笔回滚而不是回到保存点：1213 时 InnoDB 已经回滚了整笔事务；1020 要的是新的读视图，回到保存点仍在原来那笔事务、读视图
不变，同一个加锁读会再撞一次。所以只在调用方自己的事务边界上用（白名单入口、机器方法、或每一步自己提交的编排），重来之前那一段
要么已提交、要么只是读；内部组合调用（定时任务、扫描在更大的事务里调用 service）不得经这里，免得把别人的改动一起回滚
（架构「RPC 只在无外部 IO 的本地事务发生数据库冲突时有界重试」）。被回滚的那次什么都没留下：整笔回滚也清掉了它排在提交后的
回调与入队（Frappe ``db.rollback`` 重置 ``after_commit``）。

次数与退避：一共 :data:`ATTEMPTS` 次，第 n 次重来前等 :data:`BACKOFF` [n-1] 秒、乘 0.5–1.5 的随机系数（两边同时撞不再同时重来）。
依据：3 租户 × 10 台压测（多电脑记录第 7 批后续 D9）领单服务端 p50 约 100 ms、p95 约 200 ms，写者锁行在一次领单 / 回执里只改一次；
先等 0.1–0.4 秒让对面那笔提交、错开同一台电脑「回执 → 紧接着领下一张」的连续两次改动，合计最多约 1 秒，短于 CC 桌面版 3 秒一次
的取单间隔。原先 3 次、不等，压测里 register 有过三连撞。用尽抛 :class:`Exhausted`，不带数据库原文，各入口按自己原有的失败形状接住。
等锁超时（1205，``QueryTimeoutError``）默认不在这里重来：已经等了整个锁等待时间。

建单入口另有 ``busy=True``（12-02 取号等锁，`docs/work/2026-12-02-series-lock-评估.md` 第 15 节，用户认可三层处理）：本次调用这条业务连接的
锁等待先缩到 :data:`BUSY_WAIT` 秒，撞上 1205 就整笔回滚、退避后重来，最多 :data:`BUSY_TRIES` 次（含退避合计约 25 秒），界面就是原生的
保存中；仍不行才用尽（入口回「请稍后重试」，用原按钮再交）。锁等待在 ``finally`` 里复原成调用前的值（连接是复用的）。只给有请求号 / 幂等键的
建单入口用（整笔重来前提是再交只出一张）；后台任务不用——它们靠分段提交，自己不会长时间拿锁。

关掉快照隔离之后（11-23，``--innodb-snapshot-isolation=OFF``，`docs/work/2026-11-23-snapshot-isolation-off.md`）：同一种冲突不再报 1020，
而是先普通读过（建立读视图）、再加锁、再 ``frappe.get_doc`` 普通读出旧副本，``doc.save()`` 时 Frappe 的 ``check_if_latest`` 加锁读到最新的
修改时间对不上，报 ``frappe.TimestampMismatchError``（11-26 回归实验室：并发出采购凭证 18 个请求里有一个 417）。开着隔离时这一处是前面那次
加锁读报 1020、在这里重来；所以这一种也同样整笔回滚重来（:func:`_stale_save`）。只认 Frappe 保存前比对抛的那一种：业务自己用
``TimestampMismatchError`` 表示「记录变了、请刷新」（Cowork 推送的版本号核对等）照原样抛出，不重来。
约定：被包的函数按名字自己读单据（参数是名字、版本号、请求体），不收外面已经读好的 ``Document`` 去 ``save``——那样的旧副本重来几次
都一样旧（11-26 核过现有调用方都按名字读）。
"""
import random
import time

import frappe

ATTEMPTS = 4
BACKOFF = (0.1, 0.2, 0.4)
JITTER = (0.5, 1.5)
BUSY_WAIT = 8  # 秒：建单入口本次调用的锁等待（站点默认 50）
BUSY_TRIES = 3  # 等锁超时最多试几次：3 × 8 秒 + 退避，封顶约 25 秒
BUSY_BACKOFF = (0.3, 0.6)


class Exhausted(Exception):
    """重来 :data:`ATTEMPTS` 次仍冲突。不带数据库原文、不挂原异常；各入口照自己原有的失败形状接住。"""


class RollbackFailed(Exception):
    """撞上冲突后整笔回滚本身失败：这笔事务是什么状态说不清，停下、不再重来。不挂原异常（机器方法的原异常帧里可能有
    回执密钥），各入口照自己原有的失败形状接住。"""


def retried(function, *args, busy=False, **kwargs):
    """调 ``function``；撞上 1020 / 1213（或关隔离后 Frappe 保存前比对的那一种 ``TimestampMismatchError``）时整笔回滚、退避后重来，最多 :data:`ATTEMPTS` 次，用尽抛 :class:`Exhausted`；
    回滚本身失败抛 :class:`RollbackFailed`、不再重来。别的错误原样抛出、不重来。

    ``busy``：建单入口（见模块说明）。另认等锁超时 1205（``QueryTimeoutError``）：锁等待缩到 :data:`BUSY_WAIT` 秒，超时整笔回滚重来，
    最多 :data:`BUSY_TRIES` 次，用尽同样抛 :class:`Exhausted`；结束时锁等待复原。"""
    if not busy:
        return _retried(function, args, kwargs, False)
    with _LockWait(BUSY_WAIT):
        return _retried(function, args, kwargs, True)


def _retried(function, args, kwargs, busy):
    messages = len(getattr(frappe.local, "message_log", None) or [])
    flagged = _error_message()
    conflicts = timeouts = 0
    while True:
        try:
            try:
                return function(*args, **kwargs)
            except frappe.QueryDeadlockError:
                raise
            except Exception as error:
                if busy and _timed_out(error):
                    raise _Busy() from None
                if not _stale_save(error):
                    raise
                raise _Conflict() from None  # 不把 Frappe 的提示原文挂在异常链上
        except (frappe.QueryDeadlockError, _Conflict, _Busy) as caught:
            waited = isinstance(caught, _Busy)
            try:
                frappe.db.rollback()
                rolled_back = True
            except Exception:
                rolled_back = False
            _drop_messages(messages, flagged)  # 被回滚的那次弹过的话不带给重来的那次
        if not rolled_back:
            raise RollbackFailed()  # 在 except 外抛：不挂原异常
        if waited:
            timeouts += 1
            if timeouts >= BUSY_TRIES:
                break
            time.sleep(BUSY_BACKOFF[min(timeouts, len(BUSY_BACKOFF)) - 1] * random.uniform(*JITTER))
        else:
            conflicts += 1
            if conflicts >= ATTEMPTS:
                break
            time.sleep(BACKOFF[conflicts - 1] * random.uniform(*JITTER))
    # 在 except 外抛：不把数据库原文挂在异常链上
    raise Exhausted()


def _timed_out(error) -> bool:
    """等锁超时 1205（Frappe 抛 ``QueryTimeoutError``）。"""
    timeout = getattr(frappe, "QueryTimeoutError", None)
    return isinstance(timeout, type) and isinstance(error, timeout)


class _LockWait:
    """本次调用这条连接的锁等待缩到 ``seconds``，结束复原成进来时的值（连接是复用的）。只在 ``busy`` 入口进出各一次。"""

    def __init__(self, seconds):
        self.seconds, self.previous = seconds, None

    def __enter__(self):
        try:
            self.previous = int(frappe.db.sql("select @@session.innodb_lock_wait_timeout")[0][0])
        except Exception:  # noqa: BLE001 — 读不到就不改，照站点默认
            return self
        self._set(self.seconds)
        return self

    def __exit__(self, *exc):
        if self.previous is not None:
            self._set(self.previous)
        return False

    @staticmethod
    def _set(seconds):
        try:
            frappe.db.sql(f"set session innodb_lock_wait_timeout = {int(seconds)}")
        except Exception:  # noqa: BLE001 — 设不上就照站点默认等（只是等得久），不挡建单
            pass


BUSY = "Please try again later"


def attempt(function, *args, busy=False, **kwargs):
    """白名单入口用的 :func:`retried`：用尽、回滚失败时整笔回滚，回一句已上线的「请稍后重试」（`frappe.throw`），不再是 500 + 数据库原文。
    11-26（B ①）起替换各入口自写的「只接 ``QueryDeadlockError`` 的三次循环」：关隔离后同一种冲突改报保存前比对，那些循环接不住。
    被包的函数自己另抛的业务错误原样抛出，各入口照旧接。等锁超时（``QueryTimeoutError``）同 :func:`retried`：不带 ``busy`` 不重来、原样抛出；
    带 ``busy`` 重来用尽也回这一句。"""
    try:
        return retried(function, *args, busy=busy, **kwargs)
    except (Exhausted, RollbackFailed):
        try:
            frappe.db.rollback()
        except Exception:  # noqa: BLE001 — 回滚失败也只给用户同一句话，不带数据库原文
            pass
        frappe.throw(frappe._(BUSY))


def is_busy(error) -> bool:
    """是不是「等锁超时」这一种：1205（``QueryTimeoutError``），或 ``busy`` 重来用尽后 :func:`attempt` 回的「请稍后重试」。给停在原处、
    用原按钮再交的入口认（CC 引导卡不记失败，12-02 取号等锁）。"""
    if _timed_out(error):
        return True
    validation = getattr(frappe, "ValidationError", None)
    return (isinstance(validation, type) and isinstance(error, validation)
            and str(error).strip() in {BUSY, frappe._(BUSY)})


def is_conflict(error) -> bool:
    """这个异常是不是「换一笔新事务重来就可能过」的数据库冲突：1020 / 1213（``QueryDeadlockError``），或关隔离后 Frappe 保存前比对的
    ``TimestampMismatchError``（:func:`_stale_save`，不含业务自己抛的「请刷新」）。给保存点里接异常、后台「这次不记、下一轮再来」的地方
    判断用：是冲突就交给外层整笔重来或下一轮，不当成普通错误吞掉（11-26 B ①，检查 ``scripts/check-conflict-catch.py``）。"""
    deadlock = getattr(frappe, "QueryDeadlockError", None)
    if isinstance(deadlock, type) and isinstance(error, deadlock):
        return True
    return _stale_save(error)


class _Conflict(Exception):
    """内部：保存前比对撞上并发修改（见模块说明），与 1020 / 1213 同样处理。"""


class _Busy(Exception):
    """内部：``busy`` 时等锁超时 1205（见模块说明），整笔回滚后重来。"""


# Frappe 保存前比对的位置（锁定版本 `frappe/model/document.py` 的 ``Document.check_if_latest``，回归实验室镜像核过）
_CHECK_FILE = ("frappe", "model", "document.py")
_CHECK_FUNCTION = "check_if_latest"


def _stale_save(error) -> bool:
    """是不是 Frappe 保存前比对修改时间抛的 ``TimestampMismatchError``（不是业务自己抛的「请刷新」）。"""
    mismatch = getattr(frappe, "TimestampMismatchError", None)
    if not (isinstance(mismatch, type) and isinstance(error, mismatch)):
        return False
    frame = error.__traceback__
    while frame is not None:
        code = frame.tb_frame.f_code
        if code.co_name == _CHECK_FUNCTION and tuple(code.co_filename.replace("\\", "/").split("/")[-3:]) == _CHECK_FILE:
            return True
        frame = frame.tb_next
    return False


_UNSET = object()


def _error_message():
    flags = getattr(frappe, "flags", None)
    return flags.get("error_message", _UNSET) if flags is not None else _UNSET


def _drop_messages(keep, flagged):
    """去掉被回滚那次留下的两路原生提示：``message_log`` 里它追加的几条，与 ``frappe.flags.error_message``（回复里的
    ``_error_message``）还原成调用之前的样子（机器方法的那一次里可能带着回执密钥，10-20 lab `queue-http` 夹具核过）。"""
    log = getattr(frappe.local, "message_log", None)
    if log is not None and len(log) > keep:
        del log[keep:]
    flags = getattr(frappe, "flags", None)
    if flags is None:
        return
    if flagged is _UNSET:
        flags.pop("error_message", None)
    else:
        flags["error_message"] = flagged
