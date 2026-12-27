# -*- coding: utf-8 -*-
"""一次远程连接：开被控、换密码、把连接信息封给手机；没人连着了就停被控、作废密码。

平时被控是停着的（组件的服务在，但不连任何外面的地址）；只有服务端转来绑定过的手机的请求才开。盯着的线程也只在开着时有。
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from ..logger import get_logger
from ..request_contract import RequestFailed, Result
from . import seal, service_pipe

log = get_logger(__name__)

OPEN_SECONDS = 20.0      # 开被控到拿得出连接串最多等这么久
JOIN_SECONDS = 60.0      # 连接信息交出去以后，手机这么久还没连上就关
GONE_SECONDS = 45.0      # 连着的断了：手机切网络会自己重连，等这么久没回来才关
WATCH_SECONDS = 2.0


class Host:
    def __init__(self, *, pipe=service_pipe.call, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, on_change: Callable[[Optional[dict]], None] = lambda _active: None,
                 spawn: Optional[Callable] = None) -> None:
        self._pipe, self._clock, self._sleep = pipe, clock, sleep
        self._on_change = on_change   # 有人开始控制 / 不再控制：给托盘出、收提示条（在本模块的线程上叫）
        self._spawn = spawn or (lambda work: threading.Thread(target=work, name="pearnly-remote-watch", daemon=True).start())
        self._lock = threading.RLock()
        self._session = ""
        self._phone = ""
        self._since = 0.0   # 手机真连上的时刻（time.time）；0 = 还没连上
        self._shown: Optional[dict] = None   # 给界面看的那一份，整个换掉，不改里面
        self._refused = ""  # 电脑上的人点了「断开」的那一次：手机断线后自己接着连的不再接，本人重新点进来才接

    def on_change(self, hook: Callable[[Optional[dict]], None]) -> None:
        self._on_change = hook

    def active(self) -> Optional[dict]:
        """此刻有手机连着：``{"phone", "since"}``；没有是 None。界面线程随时来问，所以不等锁：开、关要等组件答话，最长二十秒。"""
        return self._shown

    def engaged(self) -> bool:
        """有一次连接没结束（正连着、正等着连上、断了正等他回来）。"""
        return bool(self._session)

    # ── 服务端转来的请求 ──────────────────────────────────────────────────────

    def handle(self, _cfg, params: dict) -> Result:
        """按需请求 ``remote_control`` 的处理函数（``request_worker.HANDLERS``）。"""
        session = params.get("session")
        if not isinstance(session, str) or not session.isalnum() or len(session) > 40:
            raise RequestFailed("params_invalid")
        if params.get("action") == "close":
            self.close(session)
            return Result(b"{}")
        if params.get("action") != "open":
            raise RequestFailed("params_invalid")
        return Result(self.open(session, params))

    def open(self, session: str, params: dict) -> bytes:
        relay = params.get("relay") if isinstance(params.get("relay"), dict) else {}
        url = str(relay.get("url") or "")
        if not url:
            raise RequestFailed("params_invalid")
        with self._lock:
            if self._refused and params.get("after") == self._refused:
                raise RequestFailed("ended")
            try:
                self._pipe("stop_host")   # 上一部手机还连着：本人换了手机或重连，先断开（谁能顶替由服务端判过）
                self._pipe("update_config", config={
                    "auto_start_host": False, "require_pin_always": True,
                    "wan_config": {"coord_url": "", "relay_url": url, "relay_auth_token": str(relay.get("token") or ""),
                                   "enable_public_fallback": False}})
                pin = str(self._pipe("regenerate_pin", strong=True).get("host_pin") or "")
                status = self._pipe("start_host")
                until = self._clock() + OPEN_SECONDS
                while not (status.get("is_host_running") and status.get("host_ticket")):
                    if self._clock() >= until:
                        raise service_pipe.PipeError("no ticket")
                    self._sleep(0.3)
                    status = self._pipe("get_status")
                if len(pin) < 8:
                    raise service_pipe.PipeError("weak pin")
                sealed = seal.seal({"ticket": status["host_ticket"], "pin": pin}, str(params.get("key") or ""), session)
            except service_pipe.PipeError as error:
                log.warning("开远程控制失败：%s", error)
                self._stop()
                raise RequestFailed("remote_off") from error
            except ValueError as error:
                self._stop()
                raise RequestFailed("params_invalid") from error
            self._session, self._phone, self._since = session, str(params.get("phone") or "")[:60], 0.0
            self._shown = None
        log.info("远程控制已开，等手机连上：%s", session)
        self._changed()
        self._spawn(lambda: self._watch(session))
        return sealed

    def close(self, session: str = "", *, renew: bool = True) -> bool:
        """关掉这一次（不给编号就是当前这次）；已经换成别的一次就不动。``renew=False``：只停，不换密码（见 :meth:`shutdown`）。"""
        with self._lock:
            if session and self._session and session != self._session:
                return False
            if not self._session:
                return False
            self._session, self._phone, self._since = "", "", 0.0
            self._shown = None
            self._stop(renew)
        log.info("远程控制已关")
        self._changed()
        return True

    def refuse(self) -> bool:
        """电脑上的人点了「断开」（提示条、对话页都走这里）：关掉，并且不让那部手机自己又接上。"""
        with self._lock:
            self._refused = self._session or self._refused
            return self.close()

    def shutdown(self, wait: float = 5.0) -> None:
        """CC 要退出：有人连着（或正等人连）就关掉再走，不留一个电脑上看不见、也断不开的远程控制。界面线程叫，最多等 ``wait`` 秒；
        等不到也不要紧——组件自己半分钟没人来问就停（companion/remote-host/apply.py）。

        这里不换密码：换密码会连手机点「重启」留下的接力一起作废，而 CC 这时退出多半正是因为那次重启。被控停了，旧密码没有用处，下次开会换。"""
        if not self._session:
            return
        worker = threading.Thread(target=self.close, kwargs={"renew": False}, name="pearnly-remote-shutdown", daemon=True)
        worker.start()
        worker.join(wait)

    def tidy(self) -> None:
        """CC 刚起来：上次没好好退出（崩溃、被结束、更新重启）时组件可能还开着，先停掉、换密码。没装组件就什么都不做。"""
        with self._lock:
            if self._session:
                return
            try:
                running = self._pipe("get_status").get("is_host_running")
            except service_pipe.PipeError:
                return
            if running:
                log.info("上次留下的远程控制还开着，先关掉")
                self._stop()

    def _stop(self, renew: bool = True) -> None:
        # 换掉密码，同时作废组件记住的手机、手机留下的重启接力
        for step in (("stop_host", {}), ("regenerate_pin", {"strong": True}))[:2 if renew else 1]:
            try:
                self._pipe(step[0], **step[1])
            except service_pipe.PipeError as error:
                log.warning("停远程控制时组件没有回答（%s）：%s", step[0], error)

    # ── 盯着这一次 ────────────────────────────────────────────────────────────

    def _watch(self, session: str) -> None:
        gone_at = self._clock() + JOIN_SECONDS
        misses = 0
        while True:
            self._sleep(WATCH_SECONDS)
            with self._lock:
                if self._session != session:
                    return
            try:
                status = self._pipe("get_status")
                misses = 0
            except service_pipe.PipeError:
                misses += 1
                if misses >= 5:   # 组件退了（被卸载、被结束）：这一次就算完了
                    self.close(session)
                    return
                continue
            if int(status.get("active_stream_count") or 0) > 0:
                gone_at = self._clock() + GONE_SECONDS
                with self._lock:
                    fresh = self._session == session and not self._since
                    if fresh:
                        self._since = time.time()
                        self._shown = {"phone": self._phone, "since": self._since}
                if fresh:
                    self._changed()
            elif self._clock() >= gone_at:
                self.close(session)
                return

    def _changed(self) -> None:
        try:
            self._on_change(self.active())
        except Exception:
            log.exception("远程控制状态变化的提示失败")


HOST = Host()
