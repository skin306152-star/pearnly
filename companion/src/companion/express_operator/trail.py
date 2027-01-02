# -*- coding: utf-8 -*-
"""逐步留证（只给实测用，12-22 主会话定）：代录每走一步记一条、存一张 Express 窗口截图。

开关是本机一个空文件 ``%APPDATA%\\Pearnly\\operator\\trail.on``（:func:`enabled`，每批开始时看一次）；没有它就不装这一层、不导入，正式
使用零开销。装法：把引擎与开公司那几步共用的 desk 套一层 :class:`TrailDesk`，引擎的走法一行不改（截图要花时间，开着时录得慢一些）。

落在这一批的截图目录（``evidence``，只在本机、不上传），登记进同一份清单，随存档截图到期一起删：

- ``trail.jsonl``：一行一条，当场落盘（崩了也留得住最后几步）。``kind``：``next`` 动手之前（打算做什么）· ``done`` 做完之后（窗口、焦点格、
  读到的、截图）· ``read`` 只读的一步 · ``event`` 引擎自己记的事（认出品名格、关了哪个框、停在哪……）。共同的键：``n`` 序号、``t`` 秒、``doc``
  单据、``at`` 引擎认为自己在哪一格——写法同逐格记录（``line1.qty``、``header.วันที่``）；
- ``trail-00012.png``：第 12 步做完的样子。一批最多留最近 :data:`SHOTS_MAX` 张。

登录那一步的账号密码不记。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Dict, List

SWITCH = "trail.on"
SHOTS_MAX = 1500
SHOT_SIZE = [1280, 720]
# 只读的动作：不截图，只记读到的
READS = frozenset({"state", "fields", "toolbar", "windows", "wait", "responsive", "screenshot", "zoom", "cursor", "menu_tree", "fit", "front_form", "ours"})
_SECRET = frozenset({"user", "password"})


def enabled(root: Path) -> bool:
    return (Path(root) / SWITCH).is_file()


def _brief(action: Dict) -> Dict:
    return {k: ("***" if k in _SECRET else v if isinstance(v, (int, float, bool)) or v is None else str(v)[:120])
            for k, v in action.items()}


class Trail:
    def __init__(self, evidence, clock=time.monotonic):
        self.evidence, self.clock = evidence, clock
        self.engine = None  # 装配完接上：记它认为自己在哪
        self.n, self.began, self.shots = 0, clock(), []

    def write(self, kind: str, **data) -> None:
        engine = self.engine
        line = {"n": self.n, "t": round(self.clock() - self.began, 2), "kind": kind,
                "doc": (getattr(engine, "rec", None) or {}).get("doc_id") or "", "at": engine.where() if engine else "open", **data}
        self.evidence.append("trail", "trail.jsonl", json.dumps(line, ensure_ascii=False, default=str) + "\n")

    def shot(self, desk) -> str:
        """这一步做完的样子；Express 无响应、截不到就空着，不影响录单。"""
        try:
            png = desk.screenshot(SHOT_SIZE)["png"]
        except Exception:  # noqa: BLE001
            return ""
        name = f"trail-{self.n:05d}"
        self.evidence.save(name, png)
        self.shots.append(name)
        while len(self.shots) > SHOTS_MAX:
            self.evidence.forget(self.shots.pop(0))
        return f"{name}.png"


class TrailDesk:
    """desk 外面套的一层：只多记、不改动作与结果；其余属性原样转给里面的 desk。"""

    def __init__(self, desk, trail: Trail):
        object.__setattr__(self, "_desk", desk)
        object.__setattr__(self, "_trail", trail)

    def __getattr__(self, name):
        return getattr(self._desk, name)

    def __setattr__(self, name, value):
        setattr(self._desk, name, value)

    def act(self, actions: List[Dict], windows: bool = True) -> Dict:
        trail, hands = self._trail, [a for a in actions if a.get("do") not in READS]
        if hands:
            trail.n += 1
            _quiet(trail.write, "next", plan=[_brief(a) for a in actions])
        reply = self._desk.act(actions, windows)
        _quiet(self._after, hands, actions, reply)
        return reply

    def _after(self, hands, actions, reply) -> None:
        seen: Dict = {}
        for action, result in zip(actions, reply.get("results") or []):
            if not result.get("ok"):
                seen["refused"] = str(result.get("error") or "skipped")[:200]
                break
            if action.get("do") == "state":
                focus = result.get("focus") or {}
                rect = focus.get("rect") or [0, 0, 0, 0]
                seen["focus"] = {"cls": focus.get("cls", ""), "seen": str(focus.get("text") or "")[:120], "x": [rect[0], rect[2]]}
            elif action.get("do") == "fields":
                seen["fields"] = {f["label"]: str(f.get("text") or "")[:60] for f in result.get("fields") or [] if f.get("label")}
        if reply.get("fg"):
            seen["window"] = str((reply.get("fg") or {}).get("title") or "")[:120]
        boxes = [" ".join(w.get("texts") or [])[:160] for w in reply.get("windows") or [] if w.get("owned")]
        if boxes:
            seen["boxes"] = boxes
        if hands:
            self._trail.write("done", **seen, shot=self._trail.shot(self._desk))
        elif seen:
            self._trail.write("read", **seen)


def _quiet(call, *args, **kwargs) -> None:
    """留证出错不许影响录单。"""
    try:
        call(*args, **kwargs)
    except Exception:  # noqa: BLE001
        pass
