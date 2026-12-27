# -*- coding: utf-8 -*-
"""云端连接的后台画面进程（用户 12-26：连接在后台跑，不挤会计、不被挤，也不弹任何窗口）。

CC 自己的云端会话是 RemoteApp 类型（``own_session``：主机把它和会计的桌面登录分开算，互不接管）。服务商在每个会话里自动开 Express，
RemoteApp 会把那个窗口原样画到本机桌面上，所以这条连接放在一个独立的、看不见的 Windows 桌面上：

- 托盘进程这边是 :class:`ScreenHost`，接口同 ``ax_host.AxHost``（``window.CloudWindow`` 的 ``host_factory``）；:class:`RemoteControl` 接口同
  ``ax_host.Control``，每个动作是一次来回。子进程死了当作断线，下一次用到控件时重新拉起，由 ``session`` 照常重连。
- 子进程 ``companion.exe --cloud-screen``（:func:`child_main`）启动时就在隐藏桌面上（``CreateProcess`` 的 ``lpDesktop``；控件自己另开的线程
  也落在同一个桌面），只有一个原生窗口和远程桌面控件，不加载 Qt 与网页内核。管道断了（托盘退出）就断开并退出。
- 两边走一条本用户的命名管道（``multiprocessing.connection``），地址与口令经子进程环境变量交。密码只在这条管道和控件的
  ``ClearTextPassword`` 里，不进日志、不落盘。

模块顶层不导入 comtypes / PySide6；Windows 专属调用都可注入，Mac 上离线测。
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Any, Callable, Optional

from ..logger import get_logger

log = get_logger(__name__)

FLAG = "--cloud-screen"
ENV_PIPE, ENV_KEY, ENV_SIZE = "PEARNLY_CC_SCREEN_PIPE", "PEARNLY_CC_SCREEN_KEY", "PEARNLY_CC_SCREEN_SIZE"
DESKTOP = "PearnlyCloud"
START_SECONDS = 30.0
CALL_SECONDS = 20.0
ACCEPT_POLL = 0.2     # 等子进程连上来时，隔这么久看一眼它退了没有
LOST = 2308   # 子进程没了：按控件报「连接断了」（disconnectReasonSocketClosed）的同一个码走，照常重连


_CHILDREN: dict = {}   # 本进程起的、还没退干净的后台画面子进程：进程号 → 进程
_CHILDREN_LOCK = threading.Lock()


def note_child(child: Any) -> None:
    pid = getattr(child, "pid", None)
    if isinstance(pid, int):
        with _CHILDREN_LOCK:
            _CHILDREN[pid] = child


def own_pids() -> set:
    """还活着的后台画面子进程的进程号（``local_use``：它们连着云端主机的那条不是「别的程序」）。退了的当场忘掉。"""
    with _CHILDREN_LOCK:
        for pid, child in list(_CHILDREN.items()):
            if _ended(child):
                del _CHILDREN[pid]
        return set(_CHILDREN)


class ScreenError(RuntimeError):
    """后台画面进程起不来，或一次来回没有结果。文本只带步骤名。"""


class RemoteControl:
    """子进程里那个控件（或它的子对象）；``path`` 是从控件往下的子对象名。"""

    def __init__(self, ask: Callable[..., Any], path: tuple = ()) -> None:
        self._ask, self._path = ask, path

    def setProperty(self, name: str, value: Any) -> bool:  # noqa: N802 - 同 ax_host.Control
        return bool(self._ask("put", self._path, name, value))

    def querySubObject(self, name: str) -> Optional["RemoteControl"]:  # noqa: N802
        return RemoteControl(self._ask, self._path + (name,)) if self._ask("has", self._path, name) else None

    def property(self, name: str) -> Any:
        return self._ask("get", self._path, name)

    def call(self, name: str, *args: Any) -> Any:
        return self._ask("call", self._path, name, *args)

    def nonscriptable(self, settings: Any) -> None:
        """只映射隧道盘、开 CredSSP（``nonscriptable.apply``）：要控件的裸指针，在子进程里做；没做成抛错，上层就不连。"""
        if self._ask("nonscriptable", (), settings.drive, bool(settings.enable_credssp)) is not True:
            raise ScreenError("nonscriptable")


def nonscriptable(control: Any, settings: Any) -> None:
    """给 ``window.CloudWindow(nonscriptable=…)``：控件在子进程里时用。"""
    control.nonscriptable(settings)


class ScreenHost:
    """拉起子进程、转控件动作、把控件事件交回 ``router``（``post`` 把一件事排到界面线程）。"""

    def __init__(self, _parent: int, width: int, height: int, *, router: Any, post: Callable[[Callable[[], None]], None],
                 spawn: Optional[Callable[[dict], Any]] = None, listen: Optional[Callable[[bytes], Any]] = None) -> None:
        self._size, self._router, self._post = (int(width), int(height)), router, post
        self._spawn, self._listen = spawn or spawn_child, listen or _listen
        self._lock = threading.Lock()
        self._conn: Any = None
        self._child: Any = None
        self._replies: "queue.Queue" = queue.Queue()
        self._number = 0
        self._closed = False
        self._live = False            # 起过连接、还没报断开：子进程这时没了要补一次「断开」
        self.last = (0, "")           # 最近一次断开的扩展原因与说明（子进程随事件一起交来）

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def control(self) -> Optional[RemoteControl]:
        return None if self._closed else RemoteControl(self._ask)

    def resize(self, _width: int, _height: int) -> None:
        return None

    def close(self) -> None:
        self._closed, self._live = True, False
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.send(json.dumps({"id": 0, "op": "quit", "path": [], "args": []}))
            except (OSError, ValueError):
                pass
            _quiet(conn.close)
        child, self._child = self._child, None
        if child is not None:
            threading.Thread(target=lambda: _end(child), name="cloud-screen-end", daemon=True).start()

    # ---- 内部 ----
    def _start(self) -> None:
        key = secrets.token_hex(16)
        listener = self._listen(key.encode("ascii"))
        try:
            env = {**os.environ, ENV_PIPE: str(listener.address), ENV_KEY: key, ENV_SIZE: "%dx%d" % self._size}
            self._child = self._spawn(env)
            note_child(self._child)
            self._conn = _accept(listener, START_SECONDS, self._child)
        finally:
            _quiet(listener.close)
        if self._conn is None:
            child, self._child = self._child, None
            if child is not None:
                _end(child)
            raise ScreenError("start")
        self._replies = queue.Queue()
        threading.Thread(target=self._read, args=(self._conn, self._replies), name="cloud-screen", daemon=True).start()
        log.info("云端后台画面已起 · pid=%s", getattr(self._child, "pid", "-"))

    def _ask(self, op: str, path: tuple, *args: Any) -> Any:
        if self._closed:
            raise ScreenError("closed")
        with self._lock:
            if self._conn is None:
                self._start()
            self._number += 1
            number, replies = self._number, self._replies
            if op == "call" and args[:1] == ("Connect",):
                self._live = True
            try:
                self._conn.send(json.dumps({"id": number, "op": op, "path": list(path), "args": list(args)}))
            except (OSError, ValueError):
                raise ScreenError("send") from None
            while True:
                try:
                    reply = replies.get(timeout=CALL_SECONDS)
                except queue.Empty:
                    child = self._child
                    if child is not None:
                        _quiet(child.kill)   # 卡住了：结束它，读管道的线程随之报断开，重连时另起一个
                    raise ScreenError("timeout") from None
                if reply is None:
                    raise ScreenError("gone")
                if reply.get("id") == number:
                    break
        if reply.get("error"):
            raise ScreenError(str(reply["error"]))
        return reply.get("value")

    def _read(self, conn: Any, replies: "queue.Queue") -> None:
        while True:
            try:
                message = json.loads(conn.recv())
            except (EOFError, OSError, ValueError, TypeError):   # TypeError：另一条线程刚把它关了
                break
            if "event" in message:
                self._post(lambda message=message: self._event(message))
            else:
                replies.put(message)
        replies.put(None)
        if self._conn is conn:
            self._conn = None
            log.info("云端后台画面进程没了")
            self._post(self._gone)

    def _event(self, message: dict) -> None:
        if self._closed:
            return
        name, args = str(message["event"]), message.get("args") or []
        if name == "OnDisconnected":
            self._live, self.last = False, (int(message.get("extended") or 0), str(message.get("description") or ""))
        from .ax_host import EventForwarder

        EventForwarder(self._router).fire(name, *args)

    def _gone(self) -> None:
        if self._live and not self._closed:
            self._event({"event": "OnDisconnected", "args": [LOST]})


def _quiet(action: Callable[[], Any]) -> None:
    try:
        action()
    except Exception:  # noqa: BLE001
        pass


def _end(child: Any) -> None:
    """子进程收到 quit 自己退；几秒不退就结束它（它只有一条远程桌面连接，没有要存的东西）。"""
    try:
        child.wait(timeout=5)
    except Exception:  # noqa: BLE001
        _quiet(child.kill)
    with _CHILDREN_LOCK:   # 退了（或已结束它）：当场忘掉，不握着它的进程句柄与桌面句柄等下一次连接
        if _CHILDREN.get(getattr(child, "pid", None)) is child:
            del _CHILDREN[child.pid]


def _listen(key: bytes) -> Any:
    from multiprocessing.connection import Listener

    return Listener(None, "AF_PIPE" if sys.platform == "win32" else "AF_UNIX", authkey=key)


def _accept(listener: Any, seconds: float, child: Any = None) -> Any:
    """最多等 ``seconds`` 秒子进程连上来；没来回 None。``child`` 先退了（被拦、启动即崩）就不再等：这里等在界面线程上。"""
    got: "queue.Queue" = queue.Queue()

    def wait() -> None:
        try:
            got.put(listener.accept())
        except Exception:  # noqa: BLE001 - 关掉了、口令不对
            got.put(None)

    threading.Thread(target=wait, name="cloud-screen-accept", daemon=True).start()
    end = time.monotonic() + seconds
    while True:
        ended = _ended(child)   # 先看退没退、再取：连上之后才退的，连接已经在队里
        try:
            return got.get(timeout=max(0.0, min(ACCEPT_POLL, end - time.monotonic())))
        except queue.Empty:
            if ended or time.monotonic() >= end:
                return None


def _ended(child: Any) -> bool:
    """子进程确实退了；还在、问不了都回 False。"""
    if child is None:
        return False
    try:
        child.wait(timeout=0)
    except Exception:  # noqa: BLE001 - 还没退（到点）；问不了的也当还在
        return False
    return True


# ── 在隐藏桌面上起子进程（Windows）───────────────────────────────────────────

def child_command() -> list:
    if getattr(sys, "frozen", False):
        return [sys.executable, FLAG]
    return [sys.executable, "-m", (__package__ or "companion.cloud_link").rpartition(".")[0] + ".main", FLAG]


class _Process:
    """``CreateProcessW`` 起的进程：只要 ``pid`` / ``wait`` / ``kill``。"""

    def __init__(self, kernel32: Any, handle: int, pid: int, desktop: Any, close_desktop: Callable[[Any], Any]) -> None:
        self._kernel32, self._handle, self.pid, self._desktop, self._close_desktop = kernel32, handle, pid, desktop, close_desktop

    def wait(self, timeout: float) -> None:
        if self._kernel32.WaitForSingleObject(self._handle, int(timeout * 1000)) != 0:
            raise TimeoutError

    def kill(self) -> None:
        self._kernel32.TerminateProcess(self._handle, 1)

    def __del__(self) -> None:
        self._kernel32.CloseHandle(self._handle)
        self._close_desktop(self._desktop)


def spawn_child(env: dict) -> Any:
    """建（或打开）隐藏桌面，在上面起 :func:`child_command`。桌面句柄随子进程一起放掉：桌面随最后一个用它的进程一起没。"""
    if sys.platform != "win32":
        raise ScreenError("not windows")
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    user32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    desktop = user32.CreateDesktopW(DESKTOP, None, None, 0, 0x10000000, None)   # GENERIC_ALL；已有同名的就打开它
    if not desktop:
        raise ScreenError("CreateDesktop %d" % ctypes.get_last_error())

    class StartupInfo(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR), ("title", wintypes.LPWSTR),
                    *((name, wintypes.DWORD) for name in ("x", "y", "xs", "ys", "xc", "yc", "fill", "flags")),
                    ("show", wintypes.WORD), ("cb2", wintypes.WORD), ("reserved2", wintypes.LPVOID),
                    ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE)]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]

    kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID, wintypes.LPVOID, wintypes.BOOL, wintypes.DWORD,
                                        wintypes.LPVOID, wintypes.LPCWSTR, ctypes.POINTER(StartupInfo), ctypes.POINTER(ProcessInfo)]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    info, made = StartupInfo(cb=ctypes.sizeof(StartupInfo), desktop="WinSta0\\" + DESKTOP), ProcessInfo()
    block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0")
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(child_command()))
    # CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
    if not kernel32.CreateProcessW(None, line, None, None, False, 0x00000400 | 0x08000000, block, None, ctypes.byref(info), ctypes.byref(made)):
        raise ScreenError("CreateProcess %d" % ctypes.get_last_error())
    kernel32.CloseHandle(made.thread)
    return _Process(kernel32, made.process, made.pid, desktop, user32.CloseDesktop)


# ── 子进程 ────────────────────────────────────────────────────────────────────

class Child:
    """管道来的动作在界面线程逐件做（:meth:`turn`），控件事件原路发回去。"""

    def __init__(self, conn: Any, host: Any, apply: Callable[..., None]) -> None:
        self._conn, self.host, self._apply = conn, host, apply
        self.work: deque = deque()
        self.done = False

    def send(self, message: dict) -> None:
        try:
            self._conn.send(json.dumps(message))
        except (OSError, ValueError):
            self.done = True

    def read(self, wake: Callable[[], None]) -> None:
        while True:
            try:
                self.work.append(json.loads(self._conn.recv()))
            except (EOFError, OSError, ValueError, TypeError):
                self.work.append({"id": 0, "op": "quit", "path": [], "args": []})   # 托盘没了
                wake()
                return
            wake()

    def turn(self) -> None:
        while self.work and not self.done:
            item = self.work.popleft()
            if item["op"] == "quit":
                self.done = True
                return
            reply: dict = {"id": item["id"]}
            try:
                reply["value"] = self._do(item["op"], item["path"], item["args"])
            except Exception as error:  # noqa: BLE001 - 交回托盘那边决定（值里可能有密码，只报类型）
                reply["error"] = type(error).__name__
            self.send(reply)

    def _do(self, op: str, path: list, args: list) -> Any:
        control = self.host.control
        for name in path:
            control = control.querySubObject(name)
        if op == "put":
            return control.setProperty(args[0], args[1])
        if op == "has":
            return control.querySubObject(args[0]) is not None
        if op == "get":
            return _plain(control.property(args[0]))
        if op == "call":
            return _plain(control.call(args[0], *args[1:]))
        if op == "nonscriptable":
            self._apply(control, args[0], args[1])
            return True
        raise ValueError(op)

    # ``ax_host.EventForwarder`` 按 EventRouter 的方法名调过来
    def on_connecting(self) -> None:
        self.send({"event": "OnConnecting"})

    def on_connected(self) -> None:
        self.send({"event": "OnConnected"})

    def on_login_complete(self) -> None:
        self.send({"event": "OnLoginComplete"})

    def on_logon_error(self, code: int) -> None:
        self.send({"event": "OnLogonError", "args": [code]})

    def on_fatal_error(self, code: int) -> None:
        self.send({"event": "OnFatalError", "args": [code]})

    def on_disconnected(self, reason: int) -> None:
        extended, text = 0, ""
        try:
            extended = int(self.host.control.property("ExtendedDisconnectReason") or 0)
            text = str(self.host.control.call("GetErrorDescription", reason, extended) or "")
        except Exception:  # noqa: BLE001 - 读不到就按 0
            pass
        self.send({"event": "OnDisconnected", "args": [reason], "extended": extended, "description": text})


def _plain(value: Any) -> Any:
    return value if value is None or isinstance(value, (bool, int, float, str)) else str(value)


def child_main(env: Optional[dict] = None) -> int:
    """``companion.exe --cloud-screen``：隐藏桌面上的那个进程。"""
    env = dict(os.environ) if env is None else env
    address, key = env.get(ENV_PIPE), env.get(ENV_KEY)
    if sys.platform != "win32" or not address or not key:
        return 2
    os.environ.pop(ENV_KEY, None)
    import ctypes
    from ctypes import wintypes
    from multiprocessing.connection import Client

    from . import ax_host
    from . import nonscriptable as ns

    width, _, height = str(env.get(ENV_SIZE) or "1280x800").partition("x")
    conn = Client(address, "AF_PIPE", authkey=key.encode("ascii"))
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *([ctypes.c_int] * 4),
                                       wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    parent = user32.CreateWindowExW(0, "STATIC", "CC", 0x90000000, 0, 0, int(width), int(height), None, None, None, None)   # WS_POPUP | WS_VISIBLE
    if not parent:
        return 3

    def apply(control: Any, drive: str, credssp: bool) -> None:
        ns.apply(ns.control_unknown(control), drive=drive, enable_credssp=credssp, calls=ns.ComCalls())

    child = Child(conn, None, apply)
    child.host = ax_host.AxHost(int(parent), int(width), int(height), router=child)
    thread = kernel32.GetCurrentThreadId()
    message = wintypes.MSG()
    user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)   # 先有消息队列，再让读管道的线程来叫醒
    user32.SetTimer(parent, 1, 2000, None)   # 控件自己转消息时会吞掉线程消息：隔两秒也看一眼有没有要做的
    threading.Thread(target=child.read, args=(lambda: user32.PostThreadMessageW(thread, 0x0400, 0, 0),), daemon=True).start()
    while not child.done and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(message))
        user32.DispatchMessageW(ctypes.byref(message))
        child.turn()
    try:
        if int(child.host.control.property("Connected") or 0):
            child.host.control.call("Disconnect")
    except Exception:  # noqa: BLE001
        pass
    child.host.close()
    return 0


__all__ = ["FLAG", "RemoteControl", "ScreenError", "ScreenHost", "child_main", "nonscriptable", "spawn_child"]
