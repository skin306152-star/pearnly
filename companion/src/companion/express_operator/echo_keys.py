# -*- coding: utf-8 -*-
"""代录的 Express 自己补发的真键盘键，不让它落到人正在用的窗口（D-98，12-24 真机：3 次代录 3 次都漏）。

Express 收到我们投给它的回车（投 Tab 也一样）后，有些格它自己往系统里发一串真键盘键走格：松左 Alt、松左 Ctrl、按 Tab、松 Tab，
有时再松一下左 Ctrl（``dwExtraInfo`` 是 0）。12-24 真机探针只在表头底部合计区碰到，明细各格只有单独一下「松左 Ctrl」；这里不按格认。
它不在最前面时，这一下 Tab 就落到最前面的窗口，把人正在录的单往前推一格。

只拦认得准的那一串，四条都要满足：
- 程序合成的（系统在事件上标着），而且不带任何签名——真人在这台键盘上按的键一个不拦；
- Tab 紧跟在「松 Alt、松 Ctrl」后面，而 Alt 当时并不是哪个程序按着的——远程软件替人按的 Tab、Alt+Tab、Ctrl+Tab 都不长这样；
- 在我们刚投了走格的键、那个 Express 还没处理完的这一小段里，投几下最多拦几下；
- 最前面的不是代录用的 Express（几批同时录时，哪一批的都算）。
人在自己的 Express 里按回车，它也会补同样一串：两串一模一样，按个数算——人刚按过几下，就先放过几串。
人真打的键随时会插在这一串中间，所以只有程序合成的键才推进或打断它。

钩子还是「有人在用」那一对（``presence.HardwareInput``）：批次在录才挂、录完就摘，这里不另挂、没有定时器。"""
from __future__ import annotations

import time
from typing import Callable, Dict, List

VK_TAB, VK_ENTER, LCTRL, LALT = 0x09, 0x0D, 0xA2, 0xA4
RUN_S = 0.25  # 一串里相邻两下最多隔这么久（真机约 15 毫秒）
TAIL_S = 0.05  # 松 Tab 后面有时跟着的那一下松 Ctrl（真机同一毫秒；不是每次都有，等久了会误拦人自己松开的）
PERSON_S = 3.0  # 人在自己的 Express 里按了回车：这么久以内冒出来的一串先算他的（查商品慢时要一两秒），最多记最近 2 下
GRACE_S = 0.3  # Express 处理完之后再等这么久，排着的那几下可能刚到钩子
OPEN_S = 30.0  # 投一下最多管这么久（没等到「处理完」也收口，之后宁可漏、不可误拦人的）
EAT, ECHO, OTHER = "eat", "echo", ""
OURS, EXPRESS, ELSEWHERE = "ours", "express", ""  # 最前面的是：代录用的 Express、人自己的 Express、别的程序


class EchoKeys:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.eaten = 0  # 拦下几下 Tab（批次收尾写一行日志）
        self.reset()

    def reset(self) -> None:
        """每次挂钩子前：没看着的那段时间里按了什么不知道，从头认。"""
        self._due, self._until = 0, 0.0  # 还可能冒出几串；到什么时候为止
        self._person: List[float] = []  # 人在自己的 Express 里按回车的时刻（还没等到那一串的）
        self._down: Dict[int, str] = {}  # 左 Ctrl / 左 Alt 现在是谁按着的：hand / program
        self._step, self._at = 0, 0.0  # 认到这一串的第几下
        self._tail = float("-inf")  # 刚拦下一串：后面还跟着一下松 Ctrl
        self._tab_up, self._tab_at = "", 0.0  # 按下那一下怎么处理的，松开照样

    # ── 录单线程 ────────────────────────────────────────────────────────
    def sending(self) -> None:
        """要给 Express 投一下走格的键（回车、Tab）。"""
        self._due, self._until = (self._due if self._open() else 0) + 1, self.clock() + OPEN_S

    def settled(self) -> None:
        """Express 把投给它的都处理完了：之后冒出来的与我们无关。"""
        self._until = min(self._until, self.clock() + GRACE_S)

    def _open(self) -> bool:
        return self._due > 0 and self.clock() <= self._until

    # ── 钩子线程（要快：只比几个数，按下回车和认出一串时才看一眼最前面是谁）──────────
    def seen(self, vk: int, down: bool, by_program: bool, extra: int, front: Callable[[], str]) -> str:
        """一下键盘事件。回 ``EAT`` = 拦下；``ECHO`` = 放行，但不是人按的；``OTHER`` = 与这里无关，照原样。"""
        bare = by_program and not extra
        if vk in (LCTRL, LALT):
            return self._modifier(vk, down, bare)
        now = self.clock()
        if vk == VK_ENTER and down and front() == EXPRESS:
            self._person = [at for at in self._person if now - at <= PERSON_S][-1:] + [now]
        if not bare:
            return OTHER
        if vk == VK_TAB and not down and self._tab_up:
            verdict, self._tab_up = self._tab_up, ""
            if now - self._tab_at <= RUN_S:
                self._tail = now if verdict == EAT else self._tail
                return verdict
        run, self._step = self._step == 2 and now - self._at <= RUN_S, 0
        if not (run and vk == VK_TAB and down and self._open()):
            return OTHER
        where = front()
        if where == EXPRESS:
            self._person = [at for at in self._person if now - at <= PERSON_S]
            if self._person:
                self._person.pop(0)
                return OTHER
        self._due -= 1
        self._tab_up, self._tab_at = (ECHO if where == OURS else EAT), now
        if self._tab_up == EAT:
            self.eaten += 1
        return self._tab_up

    def _modifier(self, vk: int, down: bool, bare: bool) -> str:
        now, holder = self.clock(), self._down.get(vk, "")
        if not bare:  # 真人按下（含按住不放的自动重复）、松开：只记着，不打断那一串
            if down:
                self._down[vk] = "hand"
            else:
                self._down.pop(vk, None)
            return OTHER
        if down:
            self._down[vk], self._step = holder or "program", 0
            return OTHER
        if vk == LALT:
            self._step, self._at = (0 if holder == "program" else 1), now
        else:
            ours = (self._step == 1 and now - self._at <= RUN_S and self._open()) or now - self._tail <= TAIL_S
            self._step, self._at = (2 if self._step == 1 and now - self._at <= RUN_S else 0), now
            if ours:
                self._tail = float("-inf")  # 一串后面只跟一下：他自己随后松开的不拦
                # 人（或替他按键的远程软件）正按着 Ctrl：不替他松开，不然他的 Ctrl+C 变成打一个 c
                return EAT if holder else ECHO
        if holder == "program":
            self._down.pop(vk, None)
        return OTHER
