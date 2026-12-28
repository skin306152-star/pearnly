# -*- coding: utf-8 -*-
"""Single-writer runtime for multiple Companion profiles.

Each profile owns its HTTP client, heartbeat cadence and failure state.  A round
offers every active profile exactly one lease opportunity in stable order.  The
leased task is handled immediately with the same client that leased it, so an
ACK can never cross profile credentials.  All handlers run on this scheduler's
single thread; DBF writes therefore remain strictly serial.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

from . import projection_refresh, request_wake, write_presence
from .config import CompanionConfig, member_active
from .logger import get_logger
from .queue_client import QueueClient, QueueClientConfig
from .worker import OFFLINE_AFTER_FAILS, _run_periodic, route_task

log = get_logger(__name__)

# 取任务被服务端拒绝（401：这把密钥服务端不认）时按连续次数退避：poll_interval（3 秒）起每次翻倍，最多 10 分钟一次；
# 成功一次就回到正常节奏。原来 401 也每 3 秒领一次（11-08 erpcowork 日志：一台电脑 3 分半里 401 约 70 次）。
# 退避期间这个成员整轮跳过（心跳、认电脑也不发）；重新连接 / 配对会重起取任务线程，新密钥马上照正常节奏。
AUTH_BACKOFF_MAX_S = 600.0
# 连不上服务器 / 服务端 5xx（断网、上游挡住、部署重启）时同样从 3 秒起翻倍，最多 30 秒一次，每次上下浮动两成（1.12.25）。
# 原来照样每 3 秒新建一次连接：一个办公室几台电脑断网期间一直在发新连接，恢复那一刻也同时涌上来；成功一次就回到正常节奏。
NET_BACKOFF_MAX_S = 30.0
NET_BACKOFF_JITTER = 0.2

QueueFactory = Callable[[QueueClientConfig], QueueClient]
PeriodicRunner = Callable[
    [CompanionConfig, QueueClient, dict, Optional[Callable]], None
]
TaskHandler = Callable[[CompanionConfig, QueueClient, object], object]
StatusCallback = Callable[[str, str, str], None]
BatchCallback = Callable[[str], None]
UpdateCallback = Callable[[str, dict], None]


def _network_error(exc: Exception, code) -> bool:
    """连不上（httpx 传输层错误：建连 / 读写超时、连接被断）或服务端 5xx。"""
    import httpx

    return isinstance(exc, httpx.TransportError) or (isinstance(code, int) and code >= 500)


def _profile_id(cfg: CompanionConfig, position: int) -> str:
    value = str(getattr(cfg, "profile_id", "") or "").strip()
    return value or f"legacy-{position + 1}"


def _default_handle(cfg: CompanionConfig, qc: QueueClient, task: object) -> object:
    return route_task(cfg, qc, task)


@dataclass
class ProfileRuntimeState:
    profile_id: str
    cfg: CompanionConfig
    client: Optional[QueueClient] = None
    periodic: Dict[str, float] = field(
        default_factory=lambda: {"last_heartbeat": 0.0}
    )
    fail_streak: int = 0
    status: str = "starting"
    last_error: str = ""
    last_exception: Optional[Exception] = None
    processed_in_batch: int = 0
    auth_streak: int = 0          # 连续几次取任务回 401
    net_streak: int = 0           # 连续几次连不上 / 5xx
    retry_at: float = 0.0         # 退避到这个时刻（clock）之前不再领

    @property
    def paused(self) -> bool:
        """暂停了，或这把密钥服务端说不能再用（device_state，等对话页重新登记）：这一轮跳过。"""
        return not member_active(self.cfg)


@dataclass(frozen=True)
class RoundResult:
    polled_profiles: int = 0
    handled_tasks: int = 0
    failed_profiles: int = 0


class MultiProfileWorker:
    """Fair, injectable multi-profile scheduler with a single write lane."""

    def __init__(
        self,
        configs: Iterable[CompanionConfig],
        *,
        queue_factory: QueueFactory = QueueClient,
        periodic_runner: PeriodicRunner = _run_periodic,
        task_handler: TaskHandler = _default_handle,
        on_status: Optional[StatusCallback] = None,
        on_batch_done: Optional[BatchCallback] = None,
        on_update_available: Optional[UpdateCallback] = None,
        sleeper: Callable[[float], None] = time.sleep,
        announce: Optional[Callable[[CompanionConfig], object]] = None,
        clock: Callable[[], float] = time.monotonic,
        rejections=None,
        jitter: Callable[[], float] = random.random,
        operator_beat: Callable[[Callable[[], object]], object] = lambda run: run(),
    ) -> None:
        # operator_beat(run)：代录在这条线程上做的事（对话里的答框、空闲时「留着等人」检查与收尾）包一层，期间按代录进展
        # 替取任务循环报活（同录单时的 ``PollWorker._beating``；12-05 真机：空闲检查里的收尾等锁两分多钟，看门狗判卡死重启）
        self._operator_beat = operator_beat
        # announce(cfg)：每轮先给这个成员认一次电脑（device_link.Announcer，到时候才真发）
        self._announce = announce
        self._clock = clock
        # 连续 401 记到 device_link.REJECTIONS（够条件就把这把密钥标成不能再用，等对话页重新登记）；测试换成假的
        self._rejections = rejections
        self._jitter = jitter   # 0–1 的随机数（退避浮动用）；测试换成固定值
        self._queue_factory = queue_factory
        self._periodic_runner = periodic_runner
        self._task_handler = task_handler
        self._on_status = on_status
        self._on_batch_done = on_batch_done
        self._on_update_available = on_update_available
        self._sleep = sleeper
        self._closed = False

        states: List[ProfileRuntimeState] = []
        seen: set[str] = set()
        for position, cfg in enumerate(configs):
            pid = _profile_id(cfg, position)
            if pid in seen:
                raise ValueError(f"duplicate Companion profile_id: {pid}")
            seen.add(pid)
            states.append(
                ProfileRuntimeState(
                    profile_id=pid,
                    cfg=cfg,
                    status=("starting" if member_active(cfg) else "paused"),
                )
            )
        self._states = states

    @property
    def states(self) -> tuple[ProfileRuntimeState, ...]:
        return tuple(self._states)

    def state(self, profile_id: str) -> ProfileRuntimeState:
        for state in self._states:
            if state.profile_id == profile_id:
                return state
        raise KeyError(profile_id)

    def _emit_status(
        self, state: ProfileRuntimeState, status: str, detail: str = ""
    ) -> None:
        state.status = status
        if self._on_status is None:
            return
        try:
            self._on_status(state.profile_id, status, detail)
        except Exception:
            log.exception(
                "profile status callback failed · profile=%s", state.profile_id
            )

    def _client(self, state: ProfileRuntimeState) -> QueueClient:
        if state.client is None:
            state.client = self._queue_factory(
                QueueClientConfig(
                    backend_url=state.cfg.backend_url,
                    bearer_token=state.cfg.bearer_token,
                    companion_id=state.cfg.companion_id,
                )
            )
        return state.client

    def _periodic_update(self, state: ProfileRuntimeState, update: dict) -> None:
        if self._on_update_available is None:
            return
        try:
            self._on_update_available(state.profile_id, update)
        except Exception:
            log.exception(
                "profile update callback failed · profile=%s", state.profile_id
            )

    def _mark_failure(self, state: ProfileRuntimeState, exc: Exception) -> None:
        state.fail_streak += 1
        state.last_error = str(exc)
        state.last_exception = exc
        if state.fail_streak >= OFFLINE_AFTER_FAILS:
            self._emit_status(state, "offline", state.last_error)

    def _rejections_book(self):
        if self._rejections is None:
            from . import device_link

            return device_link.REJECTIONS
        return self._rejections

    def _backing_off(self, state: ProfileRuntimeState) -> bool:
        return bool(state.retry_at) and self._clock() < state.retry_at

    def _note_poll_error(self, state: ProfileRuntimeState, exc: Exception) -> None:
        """取任务失败：401 按连续次数退避并记到 REJECTIONS；连不上 / 5xx 按 :data:`NET_BACKOFF_MAX_S` 退避；别的错误照正常节奏。"""
        code = getattr(getattr(exc, "response", None), "status_code", None)
        interval = max(1, int(getattr(state.cfg, "poll_interval_ms", 3000) or 3000)) / 1000.0
        if code != 401:
            state.auth_streak = 0
            state.retry_at = 0.0
            if _network_error(exc, code):
                state.net_streak += 1
                spread = 1.0 + NET_BACKOFF_JITTER * (2.0 * self._jitter() - 1.0)
                delay = min(interval * (2 ** (state.net_streak - 1)), NET_BACKOFF_MAX_S) * spread
                state.retry_at = self._clock() + delay
                log.info("取任务连不上服务器（第 %d 次），%.0f 秒后再试 · profile=%s", state.net_streak, delay, state.profile_id)
            else:
                state.net_streak = 0
            return
        state.net_streak = 0
        state.auth_streak += 1
        delay = min(interval * (2 ** (state.auth_streak - 1)), AUTH_BACKOFF_MAX_S)
        state.retry_at = self._clock() + delay
        log.warning("取任务被服务端拒绝（401，第 %d 次），%.0f 秒后再试 · profile=%s",
                    state.auth_streak, delay, state.profile_id)
        try:
            self._rejections_book().rejected(state.cfg)
        except Exception:
            log.exception("记录 401 失败 · profile=%s", state.profile_id)

    def _mark_poll_ok(self, state: ProfileRuntimeState) -> None:
        if state.net_streak:
            state.net_streak = 0
            state.retry_at = 0.0
        if state.auth_streak:
            state.auth_streak = 0
            state.retry_at = 0.0
            try:
                self._rejections_book().ok(state.cfg)
            except Exception:
                log.exception("记录 401 恢复失败 · profile=%s", state.profile_id)
        recovered = state.fail_streak > 0
        state.fail_streak = 0
        state.last_error = ""
        state.last_exception = None
        if recovered:
            self._emit_status(state, "idle")

    def _finish_batch(self, state: ProfileRuntimeState) -> None:
        if not state.processed_in_batch:
            return
        state.processed_in_batch = 0
        if self._on_batch_done is not None:
            try:
                self._on_batch_done(state.profile_id)
            except Exception:
                log.exception(
                    "profile batch callback failed · profile=%s", state.profile_id
                )

    def _skip(self, state: ProfileRuntimeState) -> bool:
        if not state.paused:
            return False
        # 暂停是 paused；密钥被服务端说不能再用的（device_state）没有在干活，按离线显示
        key = "paused" if getattr(state.cfg, "paused", False) else "offline"
        if state.status != key:
            self._emit_status(state, key)
        return True

    def _probe(self, state: ProfileRuntimeState) -> None:
        """标着 ``rejected`` 的成员到点再探一次（device_link.Rejections.probe_due：5 分钟起翻倍、最多 60 分钟）：
        只跑这个成员平时的心跳（同一函数、同一报文），不领单、不认电脑。心跳成功时 ``REJECTIONS.ok`` 清标记、回调恢复，
        下一轮照常领单；仍是 401 照旧停着（已标过的不再计数）。"""
        book = self._rejections_book()
        due = getattr(book, "probe_due", None)
        try:
            if due is None or not due(state.cfg):
                return
        except Exception:
            log.exception("再探排期失败 · profile=%s", state.profile_id)
            return
        state.periodic["last_heartbeat"] = 0.0   # 到点就报，不等心跳间隔
        try:
            self._periodic_runner(state.cfg, self._client(state), state.periodic, None)
        except Exception:
            log.exception("再探失败（忽略）· profile=%s", state.profile_id)
        if member_active(state.cfg):
            # 恢复了：停用前留下的取任务 401 退避不再压着（无界面 / 云端不重启线程，下一轮就领单）
            state.auth_streak = 0
            state.retry_at = 0.0

    def run_round(self) -> RoundResult:
        """Offer each active profile one poll; handle leased tasks serially."""
        if self._closed:
            raise RuntimeError("MultiProfileWorker is closed")

        polled = handled = failed = 0
        update_owner = next((s.profile_id for s in self._states if not s.paused), None)
        for state in self._states:
            if self._skip(state):
                self._probe(state)
                continue
            if self._backing_off(state):
                continue
            if self._announce is not None:
                try:
                    self._announce(state.cfg)
                except Exception:
                    log.exception("认电脑失败（忽略）· profile=%s", state.profile_id)
                if self._skip(state):
                    continue

            qc = self._client(state)
            try:
                update_callback = None
                if (
                    self._on_update_available is not None
                    and state.profile_id == update_owner
                ):

                    def update_callback(update, current=state):
                        self._periodic_update(current, update)

                self._periodic_runner(
                    state.cfg,
                    qc,
                    state.periodic,
                    update_callback,
                )
                task = qc.poll()
                from .worker import operator_controls

                # 对话里对留着等人的代录单做的选择：在这条线程里点（与录单不并发）
                self._operator_beat(lambda: operator_controls(qc))
                take_refresh = getattr(qc, "take_master_refresh", None)
                refresh_command = take_refresh() if callable(take_refresh) else None
                if projection_refresh.remember(state.periodic, refresh_command):
                    state.periodic["last_heartbeat"] = 0.0
                polled += 1
            except Exception as exc:
                failed += 1
                self._note_poll_error(state, exc)
                self._mark_failure(state, exc)
                continue

            self._mark_poll_ok(state)
            if task is None:
                self._finish_batch(state)
                self._emit_status(state, "idle")
                from .worker import operator_idle

                # 代录过的话：剩下的单迟迟不来就退出 Express；留着等人的单存完了补报
                self._operator_beat(lambda: operator_idle(state.cfg, qc))
                continue

            self._emit_status(
                state, "working", str(getattr(task, "invoice_no", "") or "")
            )
            try:
                # 做单期间领单停着、叫醒到不了：按需请求线程回到 15 秒一问；心跳由旁路线程照常报在线（write_presence）
                with request_wake.writing(), write_presence.keep_present(
                        [(s.cfg, s.periodic) for s in self._states if not s.paused]):
                    outcome = self._task_handler(state.cfg, qc, task)
            except Exception as exc:
                failed += 1
                state.last_error = str(exc)
                self._emit_status(state, "error", state.last_error)
            else:
                self._emit_status(
                    state,
                    "idle" if not outcome else str(outcome),
                    str(getattr(task, "invoice_no", "") or ""),
                )
            state.processed_in_batch += 1
            handled += 1

        return RoundResult(polled, handled, failed)

    def run_forever(
        self,
        should_stop: Callable[[], bool],
        *,
        on_tick: Optional[Callable[[], None]] = None,
    ) -> None:
        """Drain busy rounds immediately; sleep once after a fully idle round."""
        # 开始领单前一次：上次没走完的直写按撤销日志撤回、排着的 Express 丢行补齐续排（code review 1204 第 1 条）
        from .worker import startup_recovery

        startup_recovery()
        while not should_stop():
            if on_tick is not None:
                on_tick()
            result = self.run_round()
            if result.handled_tasks:
                continue
            intervals = [
                max(1, int(getattr(s.cfg, "poll_interval_ms", 3000) or 3000))
                for s in self._states
                if not s.paused
            ]
            self._sleep((min(intervals) if intervals else 3000) / 1000.0)

    def close(self, *, signal_offline: bool = False, staying: Iterable[str] = ()) -> None:
        """Flush batches and close every client; one failure never hides the rest.

        ``staying``: profiles that start again at once; they are not reported offline."""
        if self._closed:
            return
        for state in self._states:
            self._finish_batch(state)
            client = state.client
            if client is None:
                continue
            if signal_offline and state.profile_id not in staying:
                try:
                    client.health(offline=True)
                except Exception:
                    log.debug(
                        "profile offline signal failed · profile=%s",
                        state.profile_id,
                        exc_info=True,
                    )
            try:
                client.close()
            except Exception:
                log.debug(
                    "profile client close failed · profile=%s",
                    state.profile_id,
                    exc_info=True,
                )
        self._closed = True


__all__ = ["MultiProfileWorker", "ProfileRuntimeState", "RoundResult"]
