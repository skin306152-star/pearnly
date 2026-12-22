# -*- coding: utf-8 -*-
"""已在运行时再打开一次（双击桌面 / 开始菜单的 Tomo）：通知正在跑的那个把 Tomo 窗口拿到前面，自己退出。

单实例本身仍由 single_instance.py 的命名互斥量判定；这里只是本机同一用户的一条本地管道（QLocalServer），
只收固定的一个词，不带任何数据。
"""
from __future__ import annotations

import getpass
import time
from typing import Callable, Optional

from PySide6.QtNetwork import QLocalServer, QLocalSocket

from .logger import get_logger

log = get_logger(__name__)

SHOW = b"show"
HANDOVER_MS = 20_000   # 再打开一次时最多等正在跑的那个这么久（它可能刚启动、管道还没开，或界面线程正忙）
RETRY_SECONDS = 0.25   # 连不上隔这么久再连


def _name() -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    return "PearnlyTomo-" + "".join(c for c in user if c.isalnum())[:40]


def listen(on_show) -> QLocalServer | None:
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.UserAccessOption)
    if not server.listen(_name()):
        QLocalServer.removeServer(_name())   # 上次异常退出留下的
        if not server.listen(_name()):
            log.warning("本地管道启动失败：%s", server.errorString())
            return None

    def accept() -> None:
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()

            def read(s=sock) -> None:
                if s.readAll().data().strip() == SHOW:
                    on_show()
                s.disconnectFromServer()

            sock.readyRead.connect(read)
            sock.disconnected.connect(sock.deleteLater)

    server.newConnection.connect(accept)
    return server


def _allow_any_foreground() -> None:
    """再点一次桌面图标的这个进程是前台进程：把「拿到最前面」的权利放出去，托盘再交给 CC 窗口进程（window_link）。"""
    import sys

    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY
    except Exception:
        pass


def _deliver(sock: QLocalSocket, wait_ms: int) -> bool:
    """把「显示窗口」交过去。Windows 的本地管道没有缓冲：对面读走了这边的写才算完成，所以要给够时间（托盘界面线程可能正忙）。

    对面读完就断开（:func:`listen`），这边有时先看到断开、``waitForBytesWritten`` 回 False —— 那也是交到了，不是失败。"""
    if sock.write(SHOW + b"\n") < 0:
        return False
    if sock.waitForBytesWritten(max(1, wait_ms)):
        return True
    return sock.state() == QLocalSocket.LocalSocketState.UnconnectedState


def ask_running_to_show(wait_ms: int = HANDOVER_MS, gone: Callable[[], bool] = lambda: False) -> Optional[bool]:
    """告诉正在跑的那个显示 Tomo：交到了回 True（本进程随即退出），``wait_ms`` 内一直交不过去回 False；等的时候发现那个已经退出了
    （``gone``：单实例锁拿到了）回 None，本进程照常启动。

    单实例锁在进程一启动就占、管道要等托盘建好才开，所以连不上时隔一会儿再连，不马上当失败。以前只等 1.5 秒：托盘刚起来或正忙时
    窗口照样打开，这个进程却弹「已在运行」等人点（10-23、11-11、12-11 打包冒烟「second launch did not exit」）。"""
    _allow_any_foreground()
    deadline = time.monotonic() + wait_ms / 1000
    while True:
        left = int((deadline - time.monotonic()) * 1000)
        if left <= 0:
            return False
        sock = QLocalSocket()
        sock.connectToServer(_name())
        if sock.waitForConnected(min(1500, left)):
            left = int((deadline - time.monotonic()) * 1000)
            done = _deliver(sock, left)
            sock.disconnectFromServer()
            if done:
                return True
        else:
            sock.abort()
        if gone():
            return None
        time.sleep(RETRY_SECONDS)
