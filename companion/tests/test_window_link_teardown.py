# -*- coding: utf-8 -*-
"""窗口与托盘之间那条本地管道在 Qt 收尾时断开（12-27 整批审查后清「已知限制」：桌面整套末尾那段报错的定因）。

Qt 退出时先删掉了管道的套接字与听断开的那一头，「断开了」的通知才到：再去调它们，PySide 抛 ``RuntimeError``（Signal source has
been deleted / Internal C++ object already deleted）。这时没有什么可收的，不该留一段没人接的报错在日志里；别的错照旧记。"""
from __future__ import annotations

import logging

from companion import window_link


class _Deleted:
    def deleteLater(self):
        raise RuntimeError("libshiboken: Internal C++ object (PySide6.QtNetwork.QLocalSocket) already deleted.")


def _channel(on_gone, socket):
    channel = window_link._Channel.__new__(window_link._Channel)   # 不起真的套接字：只看断开这一步
    channel.alive, channel._waiting, channel._on_gone, channel._socket = True, {}, on_gone, socket
    return channel


def test_a_pipe_that_goes_after_qt_deleted_its_ends_leaves_no_error(caplog):
    def source_deleted():
        raise RuntimeError("Signal source has been deleted")

    caplog.set_level(logging.DEBUG)
    channel = _channel(source_deleted, _Deleted())
    window_link._Channel._gone(channel)                    # 不抛
    assert channel.alive is False
    assert [record for record in caplog.records if record.levelno >= logging.ERROR] == []
    window_link._Channel._gone(channel)                    # 第二次通知：已经收过，不再做


def test_any_other_failure_while_the_pipe_goes_is_still_recorded(caplog):
    def broken():
        raise ValueError("boom")

    released = []
    channel = _channel(broken, type("S", (), {"deleteLater": lambda self: released.append(1)})())
    window_link._Channel._gone(channel)
    assert released == [1]                                 # 出了别的错，套接字照样放掉
    assert any("本地管道断开处理失败" in record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR)


def test_another_runtime_error_while_the_pipe_goes_is_still_recorded(caplog):
    """只放过「对象已被 Qt 删掉」那一种；断开处理里别的原因抛的 RuntimeError 照旧留完整的报错（12-28 独立审查）。"""
    def broken():
        raise RuntimeError("the tray lost track of its window")

    released = []
    channel = _channel(broken, type("S", (), {"deleteLater": lambda self: released.append(1)})())
    window_link._Channel._gone(channel)
    assert released == [1]
    assert any("本地管道断开处理失败" in record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR)
