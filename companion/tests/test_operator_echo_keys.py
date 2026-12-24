# -*- coding: utf-8 -*-
"""D-98（12-24 真机）：代录的 Express 收到回车后（表头底部合计区，探针坐实）自己补发真键盘的 Tab，落到人正在用的窗口。只拦这一串：
真人按的键、远程软件替人按的键、人自己的 Express 补的键，一个不拦。"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from companion.express_operator.desk import CC_INPUT_MARK
from companion.express_operator.echo_keys import EAT, ECHO, ELSEWHERE, EXPRESS, LALT, LCTRL, OTHER, OURS, VK_ENTER, VK_TAB, EchoKeys

SRC = Path(__file__).resolve().parents[1] / "src" / "companion" / "express_operator"
# 12-24 测试机 2 实录（hook-1.12.64.txt）：时刻、键、按下还是松开；全是程序合成、extra=0
RECORDED = [(13.247, LALT, 0), (13.259, LCTRL, 0), (13.274, VK_TAB, 1), (13.289, VK_TAB, 0), (13.289, LCTRL, 0),
            (13.537, LALT, 0), (13.552, LCTRL, 0), (13.568, VK_TAB, 1), (13.583, VK_TAB, 0), (13.583, LCTRL, 0),
            (14.460, LALT, 0), (14.476, LCTRL, 0), (14.492, VK_TAB, 1), (14.507, VK_TAB, 0), (14.507, LCTRL, 0),
            (16.284, LCTRL, 0), (16.931, LCTRL, 0), (17.178, LCTRL, 0), (17.689, LCTRL, 0), (19.204, LCTRL, 0),
            (19.705, LCTRL, 0), (20.032, LCTRL, 0), (20.329, LCTRL, 0)]
RUN = [(0.0, LALT, 0), (0.015, LCTRL, 0), (0.03, VK_TAB, 1), (0.045, VK_TAB, 0), (0.045, LCTRL, 0)]


class Rig:
    def __init__(self, front=EXPRESS):
        self.now, self.front = 100.0, front
        self.echo = EchoKeys(clock=lambda: self.now)

    def key(self, vk, down, *, program=True, extra=0):
        return self.echo.seen(vk, bool(down), program, extra, lambda: self.front)

    def run(self, events=RUN, **how):
        start, out = self.now, []
        for at, vk, down in events:
            self.now = start + at
            out.append((vk, down, self.key(vk, down, **how)))
        return out

    def eaten(self, events=RUN, **how):
        return [(vk, down) for vk, down, verdict in self.run(events, **how) if verdict == EAT]


def test_the_recorded_leak_never_reaches_the_other_window():
    rig, out = Rig(), []
    for at, vk, down in RECORDED:
        rig.now = 100 + at
        if vk == LALT:
            rig.echo.sending()   # 每一串前面是我们投的一下回车
        out.append((vk, down, rig.key(vk, down)))
        if (vk, down) == (VK_TAB, 0):
            rig.echo.settled()
    assert [v for vk, _d, v in out if vk == VK_TAB] == [EAT] * 6 and rig.echo.eaten == 3
    assert not [v for vk, _d, v in out if vk != VK_TAB and v == EAT]


def test_what_a_person_presses_is_never_kept_back():
    """真人在这台键盘上按的：系统不标「程序合成」。同样的键、同样的次序、正好在我们投回车之后，也一个不拦。"""
    for vk_run in (RUN, [(0, VK_TAB, 1), (0.05, VK_TAB, 0)], [(0, VK_ENTER, 1), (0.05, VK_ENTER, 0)],
                   [(0, LCTRL, 1), (0.02, VK_TAB, 1), (0.04, VK_TAB, 0), (0.06, LCTRL, 0)],
                   [(0, LALT, 1), (0.02, VK_TAB, 1), (0.04, VK_TAB, 0), (0.06, LALT, 0)]):
        rig = Rig()
        rig.echo.sending()
        assert {v for *_k, v in rig.run(vk_run, program=False)} == {OTHER}
    rig = Rig()
    rig.echo.sending()
    for vk in range(1, 255):
        for down in (1, 0):
            assert rig.key(vk, down, program=False) == OTHER, vk


@pytest.mark.parametrize("events", [
    [(0, VK_TAB, 1), (0.03, VK_TAB, 0)],
    [(0, LALT, 1), (0.05, VK_TAB, 1), (0.08, VK_TAB, 0), (0.1, LALT, 0)],
    [(0, LCTRL, 1), (0.05, VK_TAB, 1), (0.08, VK_TAB, 0), (0.1, LCTRL, 0)],
    [(0, LALT, 1), (0.01, LCTRL, 1), (0.1, LALT, 0), (0.12, LCTRL, 0), (0.15, VK_TAB, 1), (0.18, VK_TAB, 0)],
    [(0, VK_ENTER, 1), (0.03, VK_ENTER, 0), (0.1, ord("A"), 1), (0.12, ord("A"), 0)],
], ids=["tab", "alt+tab", "ctrl+tab", "let go of alt and ctrl then tab", "enter and a letter"])
def test_a_person_working_through_remote_software_is_never_kept_back(events):
    """TeamViewer / AnyDesk / Deskflow 替人按的键也标着「程序合成」：不像 Express 那一串就不拦。"""
    rig = Rig()
    rig.echo.sending()
    assert rig.eaten(events) == []


def test_other_programs_keys_with_a_signature_are_let_through():
    for extra in (CC_INPUT_MARK, 7):
        rig = Rig()
        rig.echo.sending()
        assert {v for *_k, v in rig.run(extra=extra)} == {OTHER}


def test_the_persons_own_express_keeps_working():
    """人在自己的 Express 里按回车，它也补同样一串：不拦，不然他的回车就不走格了。"""
    rig = Rig()
    assert rig.eaten() == []   # 我们没投过回车
    rig.now += 5
    rig.echo.sending()
    rig.key(VK_ENTER, 1, program=False)
    rig.now += 0.1
    assert rig.eaten() == []   # 我们也刚投了一下，但人刚按了回车：先放过一串
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]   # 第二串才是我们的
    rig.echo.sending()
    rig.now += 5
    rig.echo.settled()
    rig.now += 1
    assert rig.eaten() == []   # 我们那一下早处理完了


def test_an_enter_pressed_just_before_ours_still_counts_for_the_person():
    rig = Rig()
    rig.key(VK_ENTER, 1, program=False)
    rig.now += 0.05
    rig.echo.sending()
    assert rig.eaten() == [] and rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_an_enter_in_another_program_does_not_open_the_door():
    """人在 Excel 里不停按回车：那里不会补这一串，冒出来的就是我们的。"""
    rig = Rig(ELSEWHERE)
    rig.echo.sending()
    rig.key(VK_ENTER, 1, program=False)
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


@pytest.mark.parametrize("vk, down", [(ord("A"), 1), (ord("A"), 0), (VK_TAB, 0), (VK_ENTER, 0), (LCTRL, 1), (LALT, 1)])
@pytest.mark.parametrize("after", [0, 1, 2, 3])
def test_a_real_key_in_the_middle_does_not_break_the_run(vk, down, after):
    """人一直在打字、按着 Ctrl 不放（每 33 毫秒重复一次「按下」）：他的键插在哪里都照样认得出，他的键也都放行。"""
    rig = Rig(ELSEWHERE)
    rig.echo.sending()
    out = []
    for i, (_at, key, d) in enumerate(RUN):
        out.append((key, d, rig.key(key, d)))
        if i == after:
            assert rig.key(vk, down, program=False) == OTHER
        rig.now += 0.015
    assert [v for key, _d, v in out if key == VK_TAB] == [EAT, EAT]


def test_someone_holding_ctrl_through_remote_software_keeps_it():
    rig = Rig(ELSEWHERE)
    rig.key(LCTRL, 1)
    rig.echo.sending()
    assert rig.eaten() == [(LCTRL, 0), (VK_TAB, 1), (VK_TAB, 0), (LCTRL, 0)]
    rig.now += 0.02
    assert rig.key(LCTRL, 0) == OTHER   # 他自己随后松开：只多拦一下，不把他的 Ctrl 卡住


def test_the_run_without_a_last_ctrl_does_not_swallow_the_persons_own():
    """探针实录的两串后面都没有「松 Ctrl」：远程用户稍后自己松开的要放行。"""
    rig = Rig(ELSEWHERE)
    rig.key(LCTRL, 1)
    rig.echo.sending()
    assert rig.eaten(RUN[:4]) == [(LCTRL, 0), (VK_TAB, 1), (VK_TAB, 0)]
    rig.now += 0.08
    assert rig.key(LCTRL, 0) == OTHER


def test_a_persons_slow_express_still_moves_on():
    rig = Rig()
    rig.echo.sending()
    rig.key(VK_ENTER, 1, program=False)
    rig.now += 2   # 查商品慢，两秒后才补
    assert rig.eaten() == []


def test_a_tool_that_lets_go_of_ctrl_before_typing_still_can():
    """文本扩展、条码工具先替人松开 Ctrl 再打字：单独的「松 Ctrl」不拦，不然后面的字全成了快捷键。"""
    rig = Rig(ELSEWHERE)
    rig.key(LCTRL, 1, program=False)
    rig.echo.sending()
    assert rig.key(LCTRL, 0) == OTHER


def test_an_enter_express_never_finished_does_not_stay_open_for_ever():
    rig = Rig()
    rig.echo.sending()
    rig.now += 31
    assert rig.eaten() == []


def test_a_new_hook_starts_from_nothing():
    rig = Rig()
    rig.echo.sending()
    rig.run(RUN[:3])
    rig.echo.reset()
    assert rig.key(VK_TAB, 0) == OTHER and rig.eaten() == []
    source = (SRC / "presence.py").read_text(encoding="utf-8")
    assert source.index("self.echo.reset()") < source.index('name="presence-hooks"')


def test_a_tab_the_person_presses_in_his_own_express_counts_like_an_enter():
    """他按 Tab 走格也会引出同样一串：先放过他的。串里补的那下 Tab 不能再记成他按的。"""
    for program in (False, True):   # 本机按的、远程软件替他按的
        rig = Rig()
        rig.echo.sending()
        rig.echo.sending()
        rig.key(VK_TAB, 1, program=program)
        rig.key(VK_TAB, 0, program=program)
        rig.now += 0.02
        assert rig.eaten() == []
        assert rig.eaten() == rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


@pytest.mark.parametrize("held", [LALT, LCTRL])
def test_switching_windows_with_alt_tab_is_not_an_entry(held):
    rig = Rig()
    rig.key(held, 1, program=False)
    rig.key(VK_TAB, 1, program=False)
    rig.key(held, 0, program=False)
    rig.echo.sending()
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_every_enter_the_person_pressed_quickly_is_let_through():
    rig = Rig()
    rig.echo.sending()
    for _ in range(5):
        rig.key(VK_ENTER, 1, program=False)
        rig.now += 0.05
    assert [rig.eaten() for _ in range(6)] == [[]] * 5 + [[(VK_TAB, 1), (VK_TAB, 0)]]


def test_the_persons_run_is_settled_even_when_nothing_of_ours_is_open():
    """我们没投键时到的那一串是他的：当场销账，不留到后面替我们的一串放行。"""
    rig = Rig()
    rig.key(VK_ENTER, 1, program=False)
    assert rig.eaten() == []
    rig.echo.sending()
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_an_enter_in_a_line_cell_leaves_nothing_behind():
    """明细格只冒单独一下「松左 Ctrl」，没有那一串：这一笔就销了。"""
    rig = Rig()
    rig.key(VK_ENTER, 1, program=False)
    assert rig.key(LCTRL, 0) == OTHER
    rig.echo.sending()
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_our_own_line_cells_do_not_use_up_what_the_person_pressed():
    """代录走明细时自己也冒单独一下「松左 Ctrl」：先销我们的，人刚按的那一下还在，他的一串照样放行。"""
    rig = Rig()
    rig.echo.sending()
    rig.key(VK_ENTER, 1, program=False)
    rig.key(LCTRL, 0)
    rig.echo.sending()
    assert rig.eaten() == []


def test_a_program_that_lets_go_of_ctrl_all_the_time_settles_nothing():
    """有台电脑每 0.3 秒就有程序发一下「松左 Ctrl」：我们投着键时不销我们的账，人按过一会儿才来的也不销他的。"""
    rig = Rig()
    rig.echo.sending()
    for _ in range(3):
        rig.now += 0.3
        rig.key(LCTRL, 0)
    rig.now += 0.3
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]
    rig = Rig()
    rig.key(VK_ENTER, 1, program=False)
    rig.now += 0.3
    rig.key(LCTRL, 0)
    rig.echo.sending()
    assert rig.eaten() == []   # 他那一串来得慢，照样放行


def test_an_enter_held_down_is_never_kept_back():
    """按住不放、连按太多，数不过来：他窗口里冒出来的一律放行；3 秒后恢复拦我们的。"""
    rig = Rig()
    for _ in range(12):
        rig.echo.sending()
    for _ in range(40):
        rig.key(VK_ENTER, 1, program=False)
        rig.now += 0.03
    assert [rig.eaten() for _ in range(12)] == [[]] * 12
    rig.now += 4
    rig.echo.sending()
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_line_cells_of_ours_do_not_pile_up():
    """走明细时一格一格投、每格都不补那一串：Express 处理完就不攒着，之后他自己迟来的一串不会被当成我们的。"""
    rig = Rig()
    for _ in range(10):
        rig.echo.sending()
        rig.echo.settled()
        rig.now += 0.2
    assert [bool(rig.eaten()) for _ in range(5)].count(True) <= 3


def test_a_ctrl_whose_release_was_never_seen_does_not_hide_the_persons_tabs():
    """按着 Ctrl 切到安全桌面再回来，松开那一下钩子看不到：过一会儿他按的 Tab 照样算他的。"""
    rig = Rig()
    rig.key(LCTRL, 1, program=False)
    rig.now += 11
    rig.echo.sending()
    rig.key(VK_TAB, 1, program=False)
    rig.key(VK_TAB, 0, program=False)
    rig.now += 0.02
    assert not [vk for vk, _down in rig.eaten() if vk == VK_TAB]


def test_the_ctrl_after_the_persons_run_is_not_counted_twice():
    rig = Rig()
    for _ in range(2):
        rig.key(VK_ENTER, 1, program=False)
    assert rig.eaten() == []   # 末尾那下松 Ctrl 属于这一串，不再销第二笔
    rig.echo.sending()
    assert rig.eaten() == [] and rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_no_more_are_kept_back_than_were_sent():
    rig = Rig()
    rig.echo.sending()
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]
    rig.now += 1
    assert rig.eaten() == []
    rig.echo.sending()
    rig.now += 20   # Express 卡了 20 秒才走这一格：还没处理完，照拦
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_one_that_arrives_just_after_express_settled_is_still_kept_back():
    rig = Rig()
    rig.echo.sending()
    rig.echo.settled()
    rig.now += 0.1
    assert rig.eaten() == [(VK_TAB, 1), (VK_TAB, 0)]


def test_in_front_the_operators_express_still_gets_its_own_key_and_it_is_not_a_person():
    rig = Rig(OURS)
    rig.echo.sending()
    assert [v for vk, _d, v in rig.run() if vk == VK_TAB] == [ECHO, ECHO] and rig.echo.eaten == 0


def test_a_ctrl_the_person_is_holding_is_not_let_go_for_them():
    """人正按着 Ctrl 准备复制，Express 补的「松 Ctrl」不许传过去；他自己松开照常。"""
    rig = Rig()
    rig.key(LCTRL, 1, program=False)
    rig.echo.sending()
    assert rig.eaten() == [(LCTRL, 0), (VK_TAB, 1), (VK_TAB, 0), (LCTRL, 0)]
    assert rig.key(LCTRL, 0, program=False) == OTHER


def test_the_hook_is_only_there_while_a_batch_is_entering():
    """不代录时不挂钩子、没有定时器、没有线程：钩子仍是「有人在用」那一对，开局挂、批次收尾摘。"""
    source = (SRC / "echo_keys.py").read_text(encoding="utf-8")
    assert not re.search(r"Thread|Timer|SetWindowsHook|sleep\(", source)
    hooks = [p.name for p in SRC.glob("*.py") if "SetWindowsHookExW(" in p.read_text(encoding="utf-8")]
    assert hooks == ["presence.py"]
    host = (SRC / "host.py").read_text(encoding="utf-8")
    assert 'echo=getattr(desk, "echo", None)' in host and "is_express=" in host and "presence.close()" in host


def test_the_background_desk_announces_each_enter_and_when_express_is_done(monkeypatch):
    from companion.express_operator import bg_desk

    calls = []

    class Desk(bg_desk.BackgroundDesk):
        def __init__(self):
            self.sent, self._last_focus = 0, 0
            self.echo = type("E", (), {"sending": lambda _s: calls.append("sending"), "settled": lambda _s: calls.append("settled")})()

        def _main_hwnd(self):
            return 1

        def _hung(self, _hwnd):
            return False

        def _focus(self):
            return 5

        def _post(self, _hwnd, msg, vk, _l):
            calls.append((msg, vk))

        def _answers(self, *_a):
            return True

        def _thread_info(self):
            return type("I", (), {"hwndFocus": 5, "hwndActive": 1})()

        def _tops(self):
            return [1]

    desk = Desk()
    desk._press(VK_ENTER)
    desk.settle(1000)
    assert calls == ["sending", (bg_desk.WM_KEYDOWN, VK_ENTER), (bg_desk.WM_KEYUP, VK_ENTER), "settled"]
    calls.clear()
    desk._press(VK_TAB)   # 改投 Tab 一样漏（12-24 探针）
    assert calls[0] == "sending"
    calls.clear()
    desk._press(0x2E)
    assert "sending" not in calls


def test_reading_the_state_without_waiting_does_not_keep_the_door_open(monkeypatch):
    """``wait 0`` 只读一下状态、没问过 Express 忙不忙：不能当成「没回应」又等 30 秒。"""
    from companion.express_operator import bg_desk
    desk = bg_desk.BackgroundDesk.__new__(bg_desk.BackgroundDesk)
    said = []
    desk.echo = type("E", (), {"busy": lambda self: said.append("busy"), "settled": lambda self: said.append("settled")})()
    desk._main_hwnd = lambda: 1
    desk.settle(0)
    assert said == []
