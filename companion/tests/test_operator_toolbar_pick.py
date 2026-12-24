# -*- coding: utf-8 -*-
"""认「带这个命令的工具栏」（12-24 真机）：Express 是 32 位，工具栏上没有的命令回 −1，64 位的 CC 读到 4294967295，不能当成有。"""
from __future__ import annotations

import pytest

from companion.express_operator import win32_desk as W
from companion.express_operator.desk import Refused

MISSING = 4294967295


class Desk(W.WindowsDesk):
    def __init__(self, bars, own):
        self.bars, self.own = bars, own   # {工具栏: {命令: 亮不亮}}

    def guard(self):
        pass

    def main_window(self):
        return {"hwnd": 1}

    def _toolbars(self):
        return list(self.bars)

    def _own(self):
        return self.own

    def _send_message(self, hwnd, msg, wparam=0, lparam=0, timeout_ms=200, track=True):
        buttons = self.bars[hwnd]
        if msg == W.TB_BUTTONCOUNT:
            return len(buttons)
        if msg == W.TB_COMMANDTOINDEX:
            return list(buttons).index(wparam) if wparam in buttons else MISSING
        return int(buttons.get(wparam, False))


@pytest.fixture
def sent(monkeypatch):
    out = []

    class User32:
        @staticmethod
        def PostMessageW(_hwnd, _msg, cmd, _lparam):
            out.append(cmd)

    monkeypatch.setattr(W, "user32", User32, raising=False)
    monkeypatch.setattr(W, "HWND", int, raising=False)
    return out


def test_a_bar_without_the_command_is_not_picked(sent):
    desk = Desk({10: {1: True, 2: True, 3: True}, 11: {53601: True}}, own={10, 11})
    assert desk._pick_bar([10, 11], {10, 11}, 53601) == 11
    desk.command(53601)
    assert sent == [53601]


def test_the_active_forms_own_bar_wins_and_its_grey_button_is_not_sent(sent):
    desk = Desk({10: {53507: True, 1: True}, 11: {53507: False}}, own={11})
    assert desk.toolbar([53507]) == {"buttons": [{"cmd": 53507, "enabled": False}]}
    with pytest.raises(Refused):
        desk.command(53507)
    assert sent == []


def test_a_command_on_no_bar_is_never_sent_blindly(sent):
    desk = Desk({10: {1: True}}, own={10})
    assert desk._pick_bar([10], {10}, 53601) is None
    with pytest.raises(Refused):
        desk.command(53601)
    assert sent == []
