"""前台做法打英文（win32_desk._char）：大写锁定开着时 Windows 对字母键再反一次大小写（12-03 实验机：单号 SWX1S01 录成
swx1s01、物料码查不到、引擎放弃）。照此刻的锁定状态把 Shift 反过来；数字、符号不受锁定影响照旧；带修饰键的快捷键照原样按。
假 user32，不依赖 Windows。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from companion.express_operator import win32_desk  # noqa: E402

SHIFT, CTRL = win32_desk.VK["SHIFT"], win32_desk.VK["CTRL"]
# 美式布局 VkKeyScan：字母键码 = 大写字母的码，大写要 Shift；数字照码；「!」= Shift+1；「-」= 0xBD
SCAN = {**{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
        **{c: 0x100 | ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
        **{c: ord(c) for c in "0123456789"}, "!": 0x100 | ord("1"), "-": 0xBD}


class FakeUser32:
    def __init__(self, caps: bool):
        self.caps = caps

    def VkKeyScanExW(self, ch, hkl):
        return SCAN.get(ch, -1)

    def GetKeyState(self, vk):
        assert vk == win32_desk.VK_CAPITAL
        return 1 if self.caps else 0


class Desk(win32_desk.WindowsDesk):
    def __init__(self):
        self._hkl = {win32_desk.US_LAYOUT: 1}
        self.taps = []

    def _tap(self, vk, mods=()):
        self.taps.append((vk, tuple(mods)))


def typed(monkeypatch, caps, text):
    monkeypatch.setattr(win32_desk, "user32", FakeUser32(caps), raising=False)
    desk = Desk()
    desk.type_ascii(text)
    return desk.taps


@pytest.mark.parametrize("caps", [False, True])
def test_letters_come_out_in_the_asked_case_whatever_the_caps_lock(monkeypatch, caps):
    taps = typed(monkeypatch, caps, "SWx1-!")
    # 锁定开着：大写字母不按 Shift、小写字母按 Shift（Windows 再反一次就对了）；关着照常
    upper, lower = ((), (SHIFT,)) if caps else ((SHIFT,), ())
    assert taps == [(ord("S"), upper), (ord("W"), upper), (ord("X"), lower), (ord("1"), ()), (0xBD, ()), (ord("1"), (SHIFT,))]


def test_shortcuts_with_modifiers_are_pressed_as_asked(monkeypatch):
    monkeypatch.setattr(win32_desk, "user32", FakeUser32(True), raising=False)
    desk = Desk()
    desk.key_combo("ctrl+s")
    desk.sendkeys("+a")
    assert desk.taps == [(ord("S"), (CTRL,)), (ord("A"), (SHIFT,))]
