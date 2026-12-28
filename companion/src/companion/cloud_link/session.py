# -*- coding: utf-8 -*-
"""云端 Express 连接的状态机（纯逻辑）。时钟、「起连接」「关连接」由调用方注入；窗口（``window``）把控件事件喂进来，
并按 :meth:`CloudSession.seconds_until_retry` 定时调 :meth:`CloudSession.tick`。

规则（用户 11-16）：
- 未连接 → 正在连接（人点「连接」或到了重连时间）→ 已连接（``OnLoginComplete``；``OnConnected`` 只是网络通了）；
- 登录失败、被挤：停住、记下标记，**不自动重连**，等人再点「连接」（点了清标记）；
- 登录没成又说不清为什么（到点没结果……）：这组密码以前成功过就隔 30 分钟再试、不停住，没成功过的按登录失败停住（D-232）；
- 普通断线：退避重连 1、2、4、8 分钟，之后每 15 分钟；连上并稳定 10 分钟后才把退避清零（防止连上就掉反复每分钟重连）；
- 人关窗 / 点「断开」：断开，不重连；之后控件再报的断开事件不改结果。

只认当前这一次连接的事件：未连接 / 停住时收到的断开、登录事件一律忽略。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional

from . import reasons
from .reasons import Outcome

RETRY_DELAYS = (60, 120, 240, 480)
RETRY_MAX = 15 * 60
STABLE_SECONDS = 10 * 60
# CC 自己的 RemoteApp 会话（``CloudSession.keep``）要一直在线：头一次断了马上连，头十来分钟最多隔 1 分钟（网络刚好、主机刚起时不多等），
# 再久（主机夜里关着）隔 5 分钟看一次；连稳 2 分钟就算恢复
KEEP_DELAYS = (5, 15, 30) + (60,) * 10
KEEP_MAX = 5 * 60
KEEP_STABLE = 2 * 60
# 「正在连接」最多等多久（秒）：到点控件还没报登录完成、也没报断开 / 登录失败，就关掉这次连接。
# 12-22 真机：密码被拒时控件弹了系统要密码的框（被连接窗口挡住），不发任何事件，页面一直「正在连接」。网络不通控件自己会报
# 断开（走退避重连），到这里还没动静的说不清是主机慢还是等凭据：停住还是再试见 CloudSession._unclear（防锁号，D-232）。
CONNECT_SECONDS = 120
# 登录没成又说不清为什么（到点没有任何结果、服务器等登录超时、联系不上验证密码的域），而这组密码以前登录成功过：多半是主机慢，
# 不停住，隔这么久试一次（D-232）。隔得久是防锁号：密码若其实改了、控件又不报，每次都算错一次
UNCLEAR_SECONDS = 30 * 60


class State(str, Enum):
    IDLE = "idle"                # 未连接（没连过、人断开）
    CONNECTING = "connecting"    # 正在连接
    CONNECTED = "connected"      # 已连接（已登录）
    RETRY_WAIT = "retry_wait"    # 普通断线，等重连
    HALTED = "halted"            # 登录失败 / 被挤 / 远端断开：停住等人


def retry_delay(attempt: int, keep: bool = False) -> int:
    """第 ``attempt`` 次重连（从 0 起）前等几秒：60、120、240、480，之后 900；``keep``：5、15、30，十次 60，之后 300。"""
    delays, most = (KEEP_DELAYS, KEEP_MAX) if keep else (RETRY_DELAYS, RETRY_MAX)
    attempt = max(0, attempt)
    return delays[attempt] if attempt < len(delays) else most


@dataclass(frozen=True)
class Snapshot:
    state: State
    halt: Optional[Outcome]          # 停住的原因（LOGIN_FAILED / REPLACED / REMOTE_ENDED），其余为 None
    last_outcome: Optional[Outcome]  # 最近一次断开的结果
    last_reason: str                 # 最近一次断开的原因名（reasons.reason_name），给日志
    attempt: int                     # 已经连续重连了几次
    retry_at: Optional[float]        # 下次重连的时刻（时钟同注入的 clock）
    ended_there: bool = False        # 最近一次断开是主机那头结束的（注销、结束会话），不是线路断了
    unclear: bool = False            # 停住是因为说不清（:meth:`CloudSession._unclear`），不是主机明确拒绝


class CloudSession:
    def __init__(self, open_connection: Callable[[], None], close_connection: Callable[[], None],
                 clock: Callable[[], float]):
        self._open = open_connection
        self._close = close_connection
        self._clock = clock
        # CC 自己的 RemoteApp 会话（``own_session``）：主机注销、结束它都不是人干的，当断线照常重连，不停住等人
        self.keep = False
        # 这组密码登录成功过没有（跨 CC 重启由 ``link_store`` 记着，宿主起连接时交来）；被拒就不算了
        self.proven = False
        self._overdue = 0             # 连着几次登录没成又说不清（keep 时头一次当断线：主机正在重启、正忙）
        self._not_before: Optional[float] = None   # 说不清、隔 UNCLEAR_SECONDS 再试时：程序自己再连（:meth:`reconnect`）不早于这一刻
        self._halt_unclear = False    # 这次停住是说不清、不是明确被拒
        self._reached = False         # 这次连接里网络与协议通过（OnConnected）
        self._continuing = False      # 这次连接里主机的登录程序已接手（登录事件 -2）
        self._ended_there = False     # 最近一次断开是主机那头结束的
        self._state = State.IDLE
        self._halt: Optional[Outcome] = None
        self._last_outcome: Optional[Outcome] = None
        self._last_reason = ""
        self._attempt = 0
        self._retry_at: Optional[float] = None
        self._connected_since: Optional[float] = None
        self._login_failed = False   # 这次连接里 OnLogonError 报过登录真失败
        self._connect_started: Optional[float] = None   # 这次连接是什么时候起的（只在「正在连接」时有值）

    # ---- 读状态 ----
    @property
    def state(self) -> State:
        return self._state

    def snapshot(self) -> Snapshot:
        return Snapshot(self._state, self._halt, self._last_outcome, self._last_reason, self._attempt, self._retry_at,
                        self._ended_there, self._state is State.HALTED and self._halt_unclear)

    def seconds_until_retry(self) -> Optional[float]:
        """等重连时还差几秒（不会是负数）；不在等重连回 None。"""
        if self._state is not State.RETRY_WAIT or self._retry_at is None:
            return None
        return max(0.0, self._retry_at - self._clock())

    # ---- 人的操作 ----
    def connect(self) -> bool:
        """人点「连接」。未连接、停住、等重连时都立刻连（清停住标记、退避清零）；已在连 / 已连上不动。"""
        if self._state in (State.CONNECTING, State.CONNECTED):
            return False
        self._halt = self._not_before = None
        self._attempt = self._overdue = 0
        self._start()
        return True

    def reconnect(self) -> bool:
        """程序自己再连（安装连接前后换一次连接）：不是人点的，说不清的次数不清零；正因说不清在等的，等到原定那一刻。起了回 True。"""
        if self._state in (State.CONNECTING, State.CONNECTED):
            return False
        self._halt = None
        if self._not_before is not None and self._clock() < self._not_before:
            self._state, self._retry_at = State.RETRY_WAIT, self._not_before
            return False
        self._start()
        return True

    def user_close(self) -> None:
        """人关窗或点「断开」：断开，不重连。"""
        was_live = self._state in (State.CONNECTING, State.CONNECTED)
        self._enter_idle(Outcome.USER_CLOSED, "user_close")
        if was_live:
            self._close()

    # ---- 定时 ----
    def tick(self) -> bool:
        """到了重连时间就起连接；起了回 True。"""
        if self._state is State.RETRY_WAIT and self._retry_at is not None and self._clock() >= self._retry_at:
            self._start()
            return True
        return False

    def connect_overdue(self) -> bool:
        """「正在连接」超过 :data:`CONNECT_SECONDS` 还没结果：关掉这次连接回 True，停住还是再试见 :meth:`_unclear`。成功过的密码、
        主机的登录程序又已接手（登录事件 -2）：主机慢，照断线重试；没成功过的不看 -2（它等于密码已被接受只是推断）。别的状态、没到点不动。"""
        if self._state is not State.CONNECTING or self._connect_started is None:
            return False
        if self._clock() - self._connect_started < CONNECT_SECONDS:
            return False
        if self._continuing and self.proven:
            self._apply(Outcome.DROPPED, "connect_timeout")
        else:
            self._unclear("connect_timeout")
        self._close()
        return True

    @property
    def progress(self) -> str:
        """这次连接走到哪几步，给超时那行日志。"""
        return f"已通={self._reached} 登录程序已接手={self._continuing} 以前登录成功过={self.proven}"

    # ---- 控件事件 ----
    def on_connected(self) -> None:
        """``OnConnected``：网络与协议通了，还没登录完，状态不变。"""
        self._reached = True

    def on_login_complete(self) -> None:
        """``OnLoginComplete``：已连接。"""
        if self._state is not State.CONNECTING or self._login_failed:
            return
        self._state = State.CONNECTED
        self.proven = True
        self._overdue = 0
        self._not_before = None
        self._connected_since = self._clock()
        self._retry_at = None
        self._connect_started = None

    def on_logon_error(self, code: int) -> None:
        """``OnLogonError``：登录真失败就停住并关掉这次连接（远端可能停在登录界面）；其余只是提示，不改状态。"""
        if self._state not in (State.CONNECTING, State.CONNECTED):
            return
        if not reasons.logon_error_is_failure(code):
            self._continuing = self._continuing or reasons.signed32(code) == reasons.LOGON_CONTINUING
            return
        self._login_failed = True
        self._enter_halt(Outcome.LOGIN_FAILED, f"logon_error_{reasons.signed32(code)}")
        self._close()

    def on_disconnected(self, disc_reason: int, extended_reason: Optional[int] = None) -> Outcome:
        """``OnDisconnected``（扩展原因由窗口当场读 ``ExtendedDisconnectReason`` 交来）。回本次判定的结果。"""
        name = reasons.reason_name(disc_reason, extended_reason)
        if self._state not in (State.CONNECTING, State.CONNECTED):
            # 人已断开 / 已停住 / 本来就在等：这条是上一次连接的尾巴，不改结果
            return self._last_outcome or Outcome.USER_CLOSED
        outcome = reasons.classify_disconnect(disc_reason, extended_reason)
        self._ended_there = outcome in (Outcome.REMOTE_ENDED, Outcome.USER_CLOSED)
        if self.keep and outcome in (Outcome.REMOTE_ENDED, Outcome.USER_CLOSED):
            outcome = Outcome.DROPPED
        if self._login_failed:
            outcome = Outcome.LOGIN_FAILED
        if outcome is Outcome.DROPPED and self._state is State.CONNECTING and reasons.is_unclear(disc_reason, extended_reason):
            return self._unclear(name)
        self._apply(outcome, name)
        return outcome

    def on_fatal_error(self, code: int) -> None:
        """``OnFatalError``：控件自己出错，按普通断线退避。"""
        if self._state not in (State.CONNECTING, State.CONNECTED):
            return
        self._apply(reasons.classify_fatal(code), f"fatal_{int(code)}")
        self._close()

    # ---- 内部 ----
    def _start(self) -> None:
        self._state = State.CONNECTING
        self._retry_at = None
        self._connected_since = None
        self._login_failed = self._ended_there = self._reached = self._continuing = False
        self._connect_started = self._clock()
        try:
            self._open()
        except Exception as error:
            # 参数 / 控件设不进去：回到未连接、不排重连（重试也一样设不进去），异常交给调用方。
            # keep：多半是后台画面进程没起来、卡住了，下次另起一个，按断线重试
            name = f"open_failed_{type(error).__name__}"
            if self.keep:
                self._apply(Outcome.DROPPED, name)
            else:
                self._enter_idle(None, name)
            raise

    def _unclear(self, name: str) -> Outcome:
        """登录没成、说不清是主机慢还是密码不对。这组密码成功过：不停住，隔 :data:`UNCLEAR_SECONDS` 再试；从没成功过：keep 的再试一次
        还这样就按登录失败停住，兜底的桌面会话一次就停——不拿可能错的密码反复试（防锁号）。"""
        if self.proven:
            self._apply(Outcome.DROPPED, name, wait=UNCLEAR_SECONDS)
            self._not_before = self._retry_at
            return Outcome.DROPPED
        self._overdue += 1
        if self.keep and self._overdue < 2:
            self._apply(Outcome.DROPPED, name)
            return Outcome.DROPPED
        self._login_failed = True
        self._enter_halt(Outcome.LOGIN_FAILED, name, unclear=True)
        return Outcome.LOGIN_FAILED

    def _apply(self, outcome: Outcome, name: str, wait: Optional[float] = None) -> None:
        if outcome in (Outcome.LOGIN_FAILED, Outcome.REPLACED, Outcome.REMOTE_ENDED):
            self._enter_halt(outcome, name)
        elif outcome is Outcome.USER_CLOSED:
            self._enter_idle(outcome, name)
        else:
            now = self._clock()
            if self._connected_since is not None and now - self._connected_since >= (KEEP_STABLE if self.keep else STABLE_SECONDS):
                self._attempt = 0
            self._retry_at = now + (retry_delay(self._attempt, self.keep) if wait is None else wait)
            self._attempt += 1
            self._state = State.RETRY_WAIT
            self._connected_since = None
            self._connect_started = None
            self._last_outcome, self._last_reason = outcome, name

    def _enter_halt(self, outcome: Outcome, name: str, unclear: bool = False) -> None:
        self._halt_unclear = unclear
        self._connect_started = None
        self._state = State.HALTED
        self._halt = outcome
        if outcome is Outcome.LOGIN_FAILED:
            self.proven = False
        self._retry_at = None
        self._connected_since = None
        self._last_outcome, self._last_reason = outcome, name

    def _enter_idle(self, outcome: Optional[Outcome], name: str) -> None:
        self._connect_started = None
        self._state = State.IDLE
        self._halt = None
        self._retry_at = None
        self._connected_since = None
        self._attempt = 0
        self._last_outcome, self._last_reason = outcome, name
