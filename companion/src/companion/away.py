"""回复完成（12-04 E12 真机：CC 窗口最小化 / 看不见时页面被暂停，回复完成弹不出）。

服务端在一轮结束、没人看着那段对话时记下一条（`pearnly_core.assistant.attention.reply_done`），心跳回复里带回
（``away``，只给这个用户最后在用的那台电脑：心跳带上本机 CC 页面的设备编号 ``attention_device``）；再带账户静音
（``mute_sounds``）。这里只管心跳要带的两项、收回来的条目交给托盘（``connect`` 的回调，托盘在界面线程里弹、按编号去重、
正看着那段不弹）。旧服务端不回这两项：什么都不弹，照旧。线程安全：工作线程写、桥（页面报设备）写、托盘读。"""
from __future__ import annotations

import threading
from typing import Callable, Optional

# 刚启动、还没收过：带这个负数，服务端按它自己的时钟取最近 120 秒（不比本机与服务端两边的时钟，review）
FIRST = -1.0

_lock = threading.Lock()
_device = ""
_after: dict = {}
_sink: Optional[Callable[[str, list, bool], None]] = None


def set_device(device: str) -> None:
    """页面经桥报来的本机 CC 页面设备编号（同页面报给服务端的那个）。"""
    global _device
    with _lock:
        _device = str(device or "")[:64]


def connect(sink: Optional[Callable[[str, list, bool], None]]) -> None:
    """托盘登记收条目的回调 ``sink(站点, 条目, 静音)``（在工作线程里调，回调自己排回界面线程）。"""
    global _sink
    with _lock:
        _sink = sink


def fields(member: str) -> dict:
    """这次心跳要带的两项：从哪一刻往后取（服务端上次回的 ``away_now``；第一次 :data:`FIRST`）、本机页面设备编号。"""
    with _lock:
        after = _after.get(str(member or ""), FIRST)
        return {"away_after": after, "attention_device": _device}


def receive(member: str, site: str, reply) -> None:
    """心跳回复里的 ``away`` / ``mute_sounds``：记下收到哪一刻为止，交给托盘。回复不带（旧服务端）就什么都不做。绝不抛。"""
    if not isinstance(reply, dict) or "away" not in reply:
        return
    items = [item for item in reply.get("away") or () if isinstance(item, dict) and item.get("id") and item.get("session")]
    with _lock:
        key = str(member or "")
        marks = [reply.get("away_now")] + [item.get("at") for item in items]
        for mark in marks:
            try:
                _after[key] = max(_after.get(key, FIRST), float(mark))
            except (TypeError, ValueError):
                continue
        sink = _sink
    if items and sink is not None:
        try:
            sink(str(site or ""), items, reply.get("mute_sounds") is True)
        except Exception:  # noqa: BLE001 — 弹不出不拖垮心跳
            return
