"""叫人的统一判据：人此刻是不是正看着某段对话（多产品共用；总设计第 15.2 节，用户 11-14 口径记忆 `cc-popups-into-conversation`）。

规矩：CC 发起的事，内容都在触发它的那段对话里；**人正看着那段对话就不响、不通知**，不在才叫（提示音 + 通知，通知只说
「那段对话有东西等你」）。以前没有人知道用户在看哪段：推送每条必弹、回复完成只看整窗焦点。

- 页面在三种时刻报一次 :func:`seen`：切对话、显示 / 隐藏、可见期间每 30 秒续一次；隐藏时报一次「不在」就停（空闲不产生请求）。
- 服务端只记在缓存里（不落库）：每个人一份 ``{设备: {对话, 时刻}}``，:data:`FRESH_SECONDS` 没续就算不在。
- :func:`watching`：这个人任一设备此刻正看着这段对话（人已经看到了，所有设备都不叫）。
- :func:`call`：叫人的唯一入口。正看着 → 什么都不发；不在 → 记一条挂在这段对话上的提醒（`notices.post`，提交后推送）。
- 推送发出前再判一次（`push.send_notice`）：提醒记下到推送发出之间人回到了那段对话，就不推（iPhone 的后台脚本收到就必须弹，
  不能收到后再判）。
- 回复完成（:func:`reply_done`，12-04 E12 真机：切走 / 最小化后回复完成不弹）：转发线程在一轮结束时调；没人看着这段才叫——
  实时推一条 :data:`REPLY_DONE` 事件给开着的页面（页面按它弹，不再自己只盯当前对话），并记在缓存里供 CC 桌面版心跳取
  （:func:`away_since`；页面被桌面版暂停时由托盘弹）。不记提醒表：不进对话卡片、不推手机（主会话 12-04 定）。
- 正在用的那台（:func:`last_device`）：页面每次报「看得见」都记下这台设备，留 :data:`AWAY_KEEP` 秒；多台电脑登录同一用户时，
  桌面版心跳只给最后在用的那台带回复完成，别的电脑不弹。
"""
from __future__ import annotations

import re
import time

import frappe

FRESH_SECONDS = 75          # 页面可见期间每 30 秒续一次；两次没续上就算不在
KEY = "pearnly_assistant:attention:"
LAST = "pearnly_assistant:attention_last:"   # 这个人最后在用的设备（页面最后一次报「看得见」的那台）
AWAY = "pearnly_assistant:away:"             # 没人看着时完成的回复，供桌面版心跳取
AWAY_KEEP = 12 * 3600       # 回复完成留多久（同对话提醒带给桌面版的 12 小时）
AWAY_MAX = 20               # 一个人最多留几条（同对话提醒一次最多带 20 条）
REPLY_DONE = "pearnly.reply_done"
START_GRACE = 120           # 桌面版刚启动（还没收过）往前取多久：启动前刚完成、还没弹过的也弹，再早的不补
HELD = "pearnly_assistant:attention_held:"   # 回完时有人看着、挂几秒看那台是不是随即切走（_hold / _late）
LATE_GRACE = 3.0            # 回完后几秒内那台报「看不见了」算没看到（发完马上最小化）；再晚算看过了
AWAY_OVERLAP = 5            # 下次从「此刻减几秒」取：同一秒正在写的那条不漏
DEVICES_MAX = 20            # 一个人同时记几台设备（多了丢最旧的）
_DEVICE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _key(user: str) -> str:
    return KEY + str(user or "")


def _devices(user: str) -> dict:
    try:
        found = frappe.cache.get_value(_key(user))
    except Exception:  # noqa: BLE001 — 缓存读不出：当不在（照旧叫人，宁可多叫一次也不漏）
        return {}
    return dict(found) if isinstance(found, dict) else {}


def seen(session_id: str, visible: bool, device: str, user: str | None = None, now: float | None = None) -> dict:
    """页面报一次：这台设备此刻开着 ``session_id`` 这段对话、页面可见（``visible``）；隐藏报 ``visible=False``。
    ``visible`` 只说页面看不看得见：看得见就记这台为最后在用（没开对话、``session_id`` 为空也记，12-14 F）；开着对话且看得见才算在看那段。"""
    user = user or frappe.session.user
    device = str(device or "")
    if not user or user == "Guest" or not _DEVICE.match(device):
        frappe.throw(frappe._("Invalid request"))
    now = time.time() if now is None else now
    devices = {name: item for name, item in _devices(user).items()
               if isinstance(item, dict) and now - float(item.get("at") or 0) <= FRESH_SECONDS}
    was = str((devices.get(device) or {}).get("session") or "")
    looking = bool(visible and session_id)
    if visible:
        # 看得见就是最后在用的这台，没开对话（新对话还没有编号）也算（12-14 F / O7：之前只在开着对话时记，新页面停在新对话、
        # 提问后马上切走，记的还是先前看过旧对话的那页，回复完成按它过滤，这页与桌面版都不弹）
        _remember_device(user, device)
    if looking:
        devices[device] = {"session": str(session_id), "at": now}
    else:
        devices.pop(device, None)
    if len(devices) > DEVICES_MAX:
        devices = dict(sorted(devices.items(), key=lambda pair: pair[1]["at"])[-DEVICES_MAX:])
    frappe.cache.set_value(_key(user), devices, expires_in_sec=FRESH_SECONDS)
    if was and not looking:
        try:
            _late(user, was, now)
        except Exception:  # noqa: BLE001 — 补叫是附带的：不影响报「在看」
            pass
    return {"watching": [item["session"] for item in devices.values()]}


def watching(user: str, session_id: str, now: float | None = None) -> bool:
    """这个人此刻有没有哪台设备正看着这段对话（没续上的设备不算）。"""
    if not user or not session_id:
        return False
    now = time.time() if now is None else now
    return any(isinstance(item, dict) and item.get("session") == str(session_id)
               and now - float(item.get("at") or 0) <= FRESH_SECONDS for item in _devices(user).values())


def call(user: str, session_id: str, kind: str, text: str, dedup_key: str, title: str = "") -> dict:
    """叫人：这段对话有东西等这个人（出卡等人答、结果晚到、出错结束）。正看着就不叫；不在就记一条挂在这段对话上的提醒
    （`notices.post`，去重键相同只记一次；推送在提交后发）。``text`` 只说状态（沿用现有的状态词），内容留在对话里。"""
    if watching(user, session_id):
        return {"called": False, "reason": "watching"}
    from pearnly_core.assistant import notices

    posted = notices.post(user, kind, text, dedup_key, title=title, conversation=session_id)
    return {"called": bool(posted.get("created")), "notice": posted.get("name") or ""}


def _remember_device(user: str, device: str) -> None:
    try:
        frappe.cache.set_value(LAST + user, device, expires_in_sec=AWAY_KEEP)
    except Exception:  # noqa: BLE001 — 记不上只是多台电脑时可能都弹，不影响报「在看」
        return


def last_device(user: str) -> str:
    """这个人最后在用的设备（页面最后报「看得见」的那台）；没记过、过期或读不出回空串。"""
    try:
        found = frappe.cache.get_value(LAST + str(user or ""))
    except Exception:  # noqa: BLE001
        return ""
    return found if isinstance(found, str) and _DEVICE.match(found) else ""


def _away(user: str) -> list:
    try:
        found = frappe.cache.get_value(AWAY + str(user or ""))
    except Exception:  # noqa: BLE001
        return []
    return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []


def reply_done(user: str, session_id: str, title: str = "", text: str = "", now: float | None = None) -> dict | None:
    """一轮回复结束（转发线程调）：这个人此刻没在看这段对话就叫——实时推 :data:`REPLY_DONE` 给开着的页面，再记下供桌面版心跳取。
    正看着回 None。``title`` 是对话标题、``text`` 是这轮回复的开头（弹窗正文，同页面原来那条）。"""
    if not user or user == "Guest" or not session_id:
        return None
    now = time.time() if now is None else now
    if watching(user, session_id, now):
        _hold(user, session_id, title, text, now)
        return None
    # 目标设备记在完成这一刻（这个人最后在用的那台）：页面和心跳都只在那台弹；之后换到别的电脑不补弹这些（review）
    item = {"id": f"reply:{session_id}:{int(now * 1000)}", "session": str(session_id), "title": str(title or "")[:140],
            "text": str(text or "")[:200], "at": now, "device": last_device(user)}
    kept = [old for old in _away(user) if now - float(old.get("at") or 0) <= AWAY_KEEP][-(AWAY_MAX - 1):]
    try:
        frappe.cache.set_value(AWAY + user, [*kept, item], expires_in_sec=AWAY_KEEP)
    except Exception:  # noqa: BLE001 — 记不上：桌面版暂停时这一条不弹，页面开着照弹
        pass
    from pearnly_core.assistant import contracts

    frappe.publish_realtime(contracts.REALTIME_EVENT, {"session_id": str(session_id), "event": {
        "type": REPLY_DONE, "id": item["id"], "title": item["title"], "text": item["text"], "device": item["device"]}},
        user=user)
    return item


def _hold(user: str, session_id: str, title: str, text: str, now: float) -> None:
    """回完时有人看着：先挂 :data:`LATE_GRACE` 秒。那台页面随即报「看不见了」（发完马上最小化、页面 300 毫秒后才报，12-04 真机：
    很快回完的不弹）就补叫一次（:func:`_late`）。"""
    try:
        held = [item for item in _held(user) if now - float(item.get("at") or 0) <= LATE_GRACE and item.get("session") != str(session_id)]
        held.append({"session": str(session_id), "title": str(title or ""), "text": str(text or ""), "at": now})
        frappe.cache.set_value(HELD + user, held[-AWAY_MAX:], expires_in_sec=int(LATE_GRACE) + 5)
    except Exception:  # noqa: BLE001 — 挂不上只是这条快回复不补弹
        return


def _held(user: str) -> list:
    try:
        found = frappe.cache.get_value(HELD + str(user or ""))
    except Exception:  # noqa: BLE001
        return []
    return [item for item in found if isinstance(item, dict)] if isinstance(found, list) else []


def _late(user: str, session_id: str, now: float) -> None:
    """这台刚报「看不见了」：这段对话 :data:`LATE_GRACE` 秒内回完时因有人看着没叫的，此刻没人看着就补叫（只叫一次）。"""
    held = _held(user)
    due = [item for item in held if item.get("session") == session_id and now - float(item.get("at") or 0) <= LATE_GRACE]
    if not due or watching(user, session_id, now):
        return
    try:
        frappe.cache.set_value(HELD + user, [item for item in held if item.get("session") != session_id],
                               expires_in_sec=int(LATE_GRACE) + 5)
    except Exception:  # noqa: BLE001
        return
    reply_done(user, session_id, title=due[-1].get("title") or "", text=due[-1].get("text") or "", now=now)


def away_since(user: str, after: float, device: str = "", now: float | None = None) -> list:
    """桌面版心跳取：``after`` 之后没人看着时完成的回复（旧 → 新，最多 :data:`AWAY_MAX` 条）。``device`` 是这台电脑上 CC 页面的
    设备编号：只给完成那一刻这个人最后在用的是这台的（多台电脑登录同一用户只在正在用的那台弹）；完成时还没记过在用哪台就给。
    ``after`` 为负（桌面版刚启动、还没收过）按服务端时钟取最近 :data:`START_GRACE` 秒（不比两边时钟）。"""
    if not user or user == "Guest":
        return []
    now = time.time() if now is None else now
    try:
        after = float(after or 0)
    except (TypeError, ValueError):
        after = 0.0
    if after < 0:
        after = now - START_GRACE
    device = str(device or "")
    return [item for item in _away(user) if float(item.get("at") or 0) > after
            and now - float(item.get("at") or 0) <= AWAY_KEEP and item.get("device", "") in ("", device)][-AWAY_MAX:]


def heartbeat_reply(user: str, body) -> dict:
    """CC 桌面版心跳（ERP `cc_desktop.machine`、Cowork `companion.heartbeat` 同一份）带了 ``away_after`` 才回：没人看着时完成的
    回复（:func:`away_since`，只给这个人最后在用的那台电脑：``attention_device`` 是那台 CC 页面的设备编号）与账户静音
    （托盘弹窗照它不响，同页面）。旧版不带 ``away_after``，回复里不多这两项。读不出不拖垮心跳。"""
    if not isinstance(body, dict) or "away_after" not in body:
        return {}
    try:
        now = time.time()
        away = away_since(user, body.get("away_after"), str(body.get("attention_device") or ""), now)
        muted = bool(frappe.db.get_value("User", user, "mute_sounds")) if user and user != "Guest" else False
    except Exception:  # noqa: BLE001 — 心跳的本职是报到：这两项取不出就这次不带
        return {}
    # away_now：桌面版下次从这一刻往后取（服务端时钟；往前留几秒防正在写的那条漏掉，重复的托盘按编号去重）
    return {"away": away, "mute_sounds": muted, "away_now": now - AWAY_OVERLAP}


__all__ = ["AWAY_KEEP", "AWAY_MAX", "FRESH_SECONDS", "REPLY_DONE", "START_GRACE", "away_since", "call", "heartbeat_reply", "last_device", "reply_done", "seen",
           "watching"]
