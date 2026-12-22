# -*- coding: utf-8 -*-
"""LINE 里打开的页面（扫身份证、编辑客户档 / 订车单）做完事后，怎么把结果送回聊天而不占推送额度。

LINE 的免费回覆只能回给"刚发来消息的人"、收到后 1 分钟内用一次；页面直接调本站点接口时聊天里没有消息，
结果只能推播（占每月额度）。所以页面做完后替业务员在聊天里发一句纯文字（`marker`，带 6 位短码；
需要 LIFF 的 `chat_message.write`），webhook 收到这句话就有了回覆令牌，再把结果回给他。

页面发不了消息时（没开权限、不在 LINE 里）走 :func:`fallback`。手机不推送（12-18）：打开官方号聊天、把这句话预填进
输入框，业务员点发送，照样有回覆令牌；编辑后的新卡同时先进本人的待取箱，没点发送也不会丢，下次有动作时补上。电脑版 LINE
不支持预填：编辑后的新卡、改单结果、扫身份证的结果都推送一次（登记的例外 ``dms-page-done``，用户 12-22 定三种都推、每次 1 条
额度），推不出去进待取箱。推送只从 :func:`_push_once` 这一处出去；改单与扫描由后台任务做，开始前登记（:func:`start_on_desktop`），
任务做完时把这次要回的话推出去（:func:`push_collected`，`line.out.run_guarded` 调）。

这句话只有文字和短码，不加图标（用户 2026-10-05）。认它时按四种语言的原文比对，
不靠符号：业务员手机是什么语言，页面就发什么语言。
"""

from __future__ import annotations

import logging
import re
import secrets
import uuid
from typing import Any, Callable, Optional, Tuple
from urllib.parse import quote

from pearnly_dms.line import cards

logger = logging.getLogger(__name__)

CODE_LENGTH = 6
# 页面类型 → 那句话的文案键（`dms.card.<键>`）。
KINDS = {"scan": "TXT_SCAN_SENT", "edit": "TXT_EDIT_SENT"}
_HELD = "pearnly:dms:page-reply:"
_HELD_SECONDS = 15 * 60
_PUSH = "pearnly:dms:page-push:"
_PUSH_SECONDS = 24 * 3600  # 后台任务排队、等 DMS 账号都在这之内；过了照旧进待取箱
_CLAIM_SECONDS = 60  # 正在送的占用：送成就删掉暂存，送不成放开；进程没了到点自己放开，页面能再试
_SHAPE = re.compile(r"^(.+?)\s+#([0-9a-f]{%d})$" % CODE_LENGTH, re.S)


def _state():
    from pearnly_core.execution import state

    return state.store()


def marker(kind: str, code: str) -> str:
    """页面替业务员发回聊天的那句话（按当前收件人语言）。"""
    return f"{getattr(cards, KINDS[kind])} #{code}"


def parse(text: str) -> Optional[Tuple[str, str]]:
    """聊天里收到的文字是不是某个页面发的那句话 → `(类型, 短码)`；不是返回 None。"""
    from pearnly_dms import i18n

    match = _SHAPE.match(str(text or "").strip())
    if not match:
        return None
    label = match.group(1).strip()
    for kind, key in KINDS.items():
        if label in set(i18n.all_languages(f"dms.card.{key}").values()):
            return kind, match.group(2)
    return None


def chat_link() -> str:
    """打开本站点官方号聊天并预填一句话的链接（`https://line.me/R/oaMessage/{Basic ID}/?` + 百分号编码后的文字，由页面拼上）。

    LINE 只填进输入框、由用户点发送；只有手机版 LINE 支持。没配渠道、问不到 LINE 时回空串，照没有链接处理。"""
    import frappe
    from pearnly_core import line

    if line.mirroring() or not line.is_configured():
        return ""
    try:
        basic_id = str(line.public_account()["basic_id"])
    except Exception:  # noqa: BLE001
        frappe.clear_last_message()  # `public_account` 用 frappe.throw 报错：这里不算这次请求的错
        logger.warning("[dms page] chat link unavailable", exc_info=True)
        return ""
    return "https://line.me/R/oaMessage/" + quote(basic_id, safe="") + "/?"


def _reply_outbox(line_user_id: str, reply_token: str) -> bool:
    """本人待取箱里有东西就用这次的令牌按先后回（同【查看结果】）；箱子空回 False。"""
    import frappe
    from pearnly_core import line
    from pearnly_core.line_ui import outbox

    if not outbox.count(line_user_id):
        return False
    current = getattr(frappe.local, "pearnly_line_batch", None)
    if current and current.get("to") == line_user_id:
        current["outbox_shown"] = True  # 这一页就是箱子里按先后放出的：不再往前补（顺序不乱）
    line.reply(reply_token, outbox.view(line_user_id))
    return True


def _keep(line_user_id: str, held: dict) -> dict:
    code = secrets.token_hex(CODE_LENGTH // 2)
    _state().set_value(_HELD + code, {"line_user_id": line_user_id, **held}, expires_in_sec=_HELD_SECONDS)
    return {"code": code, "marker": marker("edit", code)}


def hold(line_user_id: str, messages: list) -> dict:
    """编辑页保存后的新卡先存着（15 分钟），等那句话来了用免费回覆送出。返回页面要发的那句话与短码。"""
    return _keep(line_user_id, {"messages": list(messages), "push_key": str(uuid.uuid4())})


def hold_review(line_user_id: str, draft: str, choices: dict) -> dict:
    """开单差异卡的修改页保存：选定的值先存着，那句话来了再用它的令牌排队改单（结果才回得到聊天）。"""
    return _keep(line_user_id, {"review": {"draft": draft, "choices": choices}})


def _held(line_user_id: str, code: str) -> Optional[dict]:
    """存着的那份；不是这个人的、过期的、已送过的返回 None。"""
    held = _state().get_value(_HELD + str(code or ""), use_local_cache=False)  # 抢到占用后要再读一次真值
    return held if isinstance(held, dict) and held.get("line_user_id") == line_user_id else None


def _send(line_user_id: str, held: dict, reply_token: str) -> Optional[bool]:
    if held.get("review"):
        from pearnly_dms.booking.conversation import review_fix

        try:
            review_fix.page_save(line_user_id, held["review"]["draft"], held["review"]["choices"], reply_token)
        except PermissionError:
            return None
        return True
    from pearnly_core import line

    return bool(line.reply_or_push(line_user_id, list(held.get("messages") or []), reply_token))


def _push_once(line_user_id: str, messages: list, key: str) -> bool:
    """电脑版 LINE 上做完的结果推给本人（1 条额度；最多 5 条消息一次请求）。三种页共用这一个推送点。

    ``key`` 随这次操作定下：送成后没来得及销掉登记、又来一次，LINE 按同一个键只收一次，不再算一条。"""
    from pearnly_core import line

    return bool(line.push(line_user_id, messages, retry_key=key, allow="dms-page-done"))


def _push(line_user_id: str, held: dict) -> Any:
    """编辑页保存后的新卡：推成返回 ``"pushed"``；推不出去进待取箱，返回 ``"held"``；都不成返回 False。"""
    if _push_once(line_user_id, list(held.get("messages") or []), held.get("push_key") or str(uuid.uuid4())):
        return "pushed"
    return "held" if _send(line_user_id, held, "") else False


def task_of(arguments: dict) -> str:
    """后台任务的参数 → 它在 :func:`start_on_desktop` 登记的名字；不是页面开始的那两种任务回空。"""
    if arguments.get("record") and arguments.get("nonce"):
        return f"review:{arguments['record']}.{arguments['nonce']}"
    message_id = str(arguments.get("message_id") or "")
    return message_id if message_id.startswith("scan:") else ""


def start_on_desktop(line_user_id: str, task: str, begin: Callable[[], Any]) -> Any:
    """电脑版 LINE 的页面开始一件后台的事（改单、识别身份证）：先登记「做完推给他」再 ``begin``。
    没开始成时当场要说的话（排队满、系统错误）也从同一处推出去。"""
    from pearnly_core import line

    _state().set_value(_PUSH + task, {"line_user_id": line_user_id, "push_key": str(uuid.uuid4())},
                       expires_in_sec=_PUSH_SECONDS)
    with line.batch(line_user_id):
        try:
            return begin()
        finally:
            push_collected(line_user_id, task)


def push_result(line_user_id: str, task: str, messages: list) -> bool:
    """这件事是电脑版页面开始的：把结果推给他，推成销掉登记。没登记、推不出去返回 False，调用方照旧送（进待取箱）。"""
    try:
        noted = _state().get_value(_PUSH + task, use_local_cache=False) if task and messages else None
        if not isinstance(noted, dict) or noted.get("line_user_id") != line_user_id:
            return False
        if not _push_once(line_user_id, messages, noted["push_key"]):
            return False
    except Exception:  # noqa: BLE001 —— 推不了就照旧进待取箱
        logger.warning("[dms page] could not push the result", exc_info=True)
        return False
    try:
        _state().delete_value(_PUSH + task)
    except Exception:  # noqa: BLE001 —— 销不掉：再来一次也是同一个去重键
        logger.warning("[dms page] could not clear the push note", exc_info=True)
    return True


def push_collected(line_user_id: str, task: str) -> None:
    """（`line.batch` 块里、发出之前）这一批要回给他的话推出去；推不出去的、超过 5 条的余下部分留在这一批，照旧进待取箱。"""
    import frappe

    current = getattr(frappe.local, "pearnly_line_batch", None)
    if not task or not current or current.get("to") != line_user_id or current.get("token"):
        return  # 有回复令牌（手机上那句话到了）：免费回，不推
    messages = list(current["messages"])
    frappe.local.pearnly_line_batch = None  # 推送本身不能再被这一批收回去
    try:
        pushed = push_result(line_user_id, task, messages[:5])
    finally:
        frappe.local.pearnly_line_batch = current
    if pushed:
        current["messages"] = messages[5:]


def deliver(line_user_id: str, code: str, reply_token: str = "") -> Optional[bool]:
    """把存着的送回聊天：有令牌就免费回覆，没有（页面回落）就进本人的待取箱。
    不在了（过期、已送过、不是这个人的）返回 None；没送成返回 False，暂存的还在、可以再试。"""
    return _once(line_user_id, code, lambda held: _send(line_user_id, held, reply_token))


def _once(line_user_id: str, code: str, send: Callable[[dict], Any]) -> Any:
    """占住这一份再 ``send``，送成才删。不在了 / 别人正在送返回 None；``send`` 回 False 放开占用。"""
    held = _held(line_user_id, code)
    if held is None:
        return None
    client = _state()
    claim = client.make_key(_HELD + code + ":taken")
    # 那句话与页面的回落调用可能都会到：只有先抢到的那一个送。
    if not client.set(claim, "1", ex=_CLAIM_SECONDS, nx=True):
        return None
    if _held(line_user_id, code) is None:
        return None  # 抢到之前，上一个刚送完
    sent = False
    try:
        sent = send(held)
    finally:
        # 送成了才删：先删再送的话，送不成时新卡没了、旧卡也已作废，两头落空。
        try:
            if sent is False:
                client.delete(claim)
            else:
                client.delete_value(_HELD + code)
        except Exception:  # noqa: BLE001 —— 存储这时出错：占用到点自己放开，已送的最多重复一次
            logger.warning("[dms page] could not settle the held result", exc_info=True)
    return sent


def fallback(line_user_id: str, code: str, phone: bool) -> Optional[dict]:
    """页面发不了消息时。手机：回 ``chat_url``，页面打开聊天预填那句话；新卡同时进待取箱。改单要等那句话的令牌，
    打得开聊天就先不动。电脑：没有 ``chat_url``，新卡推送一次（``pushed``，没推成进待取箱）；改单直接处理，做完推送结果。
    手机问不到官方号：同电脑，但不推送。不在了返回 None。"""
    held = _held(line_user_id, code)
    if held is None:
        return None
    chat_url = chat_link() if phone else ""
    if chat_url and held.get("review"):
        return {"delivered": False, "chat_url": chat_url, "pushed": False}
    if phone:
        sent, pushed = deliver(line_user_id, code), False
    elif held.get("review"):
        sent = pushed = _once(line_user_id, code, lambda saved: start_on_desktop(
            line_user_id, "review:" + saved["review"]["draft"], lambda: _send(line_user_id, saved, "")))
    else:
        sent = _once(line_user_id, code, lambda saved: _push(line_user_id, saved))
        pushed = sent == "pushed"
    return None if sent is None else {"delivered": bool(sent), "chat_url": chat_url, "pushed": bool(pushed)}


def route(line_user_id: str, reply_token: str, text: str) -> bool:
    """文本路由最先问这里：是页面发的那句话就处理掉（返回 True），否则返回 False 交给后面。"""
    found = parse(text)
    if not found:
        return False
    kind, code = found
    if kind == "scan":
        from pearnly_dms.intake import scan

        return scan.handle_code(line_user_id, reply_token, code)
    if deliver(line_user_id, code, reply_token) is None:
        if _reply_outbox(line_user_id, reply_token):
            return True  # 回落时先进了待取箱：这句话就是来取它的
        from pearnly_core import line

        line.reply(reply_token, [{"type": "text", "text": str(cards.TXT_EXPIRED)}])
    return True


__all__ = ["KINDS", "chat_link", "deliver", "fallback", "hold", "hold_review", "marker", "parse", "push_collected",
           "push_result", "route", "start_on_desktop", "task_of"]
