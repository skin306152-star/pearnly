# -*- coding: utf-8 -*-
"""LINE 结构化消息出口（quickReply / Flex 必须走 reply 或 push 接口）。

老产品同样有一层 `services/line_dms/_out.py`：纯文本走 `_reply`/`_push`，结构化消息
统一走 `_send` —— 它**按有没有 reply_token 自己分流**，调用方不再各写一份。

新平台少了两样东西，都是架构使然：

· **没有 channel 参数**。老产品一个库挂多个 OA，发送时要指定渠道；新平台
  **一个站点就是一家租户、一条 OA**（`pearnly_core.line` 读站点配置），不用传。
· **没有 `_thr` / `_spawn`**。那是 asyncio 的线程/后台包装；新平台是 Frappe 的同步栈，
  重活靠 `frappe.enqueue`（见 `dms_flow._enqueue`），这一层不需要。
"""

from __future__ import annotations

import hashlib
import json
import logging
import copy
import secrets
import threading
from typing import Any, Dict, Optional

from pearnly_core import line
from frappe import _

logger = logging.getLogger(__name__)


def _snapshot_notice(msg):
    """**不再往消息里拼"资料时间 / 地址资料时间"**（用户 2026-09-25 明确要求）。

    以前这里会把「ข้อมูล ณ …」「ข้อมูลที่อยู่ ณ …」补到每一条 LINE 回话后面（纯文本拼一行、
    Flex 卡在正文末尾加一小行灰字）。操作员说这行没用、还占地方，所以**消息正文不再带时间**。
    时间本身照旧记在快照元数据里（连接页、查询结果卡按需显示），只是不再注入对方的消息。

    这里保留两个 flag 的消费：一次请求里读过的快照标记仍按"本消息消费一次"处理，
    免得残留在后面某条消息上（将来若要恢复显示，直接从这里接着写即可）。
    """
    import frappe

    frappe.flags.pop("dms_snapshot_status", None)
    frappe.flags.pop("dms_snapshot_geo_status", None)
    return msg


def send(line_user_id: str, msg: Optional[Dict[str, Any]] = None, reply_token: str = "", *, allow: str = "") -> bool:
    """结构化消息出口：有 reply_token 就 reply，没有就 push。

    现在的口径是 **`reply_or_push`**（2026-09-23）：有令牌就先试**免费回覆**，被明确拒绝
    才转推播 —— 后台任务因此也能蹭免费窗口，而不是"手上没令牌就只能花钱"。见
    `pearnly_core.line.reply_or_push` 里那三条规则（尤其"超时也转推播、宁可极小概率重复"
    的取舍）。

    订车逐问既可能由 postback 应答（有令牌），也可能由后台任务发起（没有令牌）。
    `msg is None` 明确表示"这一步没有话说"，不算错，回 False 让调用方自己决定。
    """
    if msg is None:
        return False
    if allow and not reply_token:
        return line.push(line_user_id, [_snapshot_notice(msg)], allow=allow)  # 登记的推送例外（`line.PUSH_ALLOWED`，12-18）
    return line.reply_or_push(line_user_id, [_snapshot_notice(msg)], reply_token)


def push_or_reply_text(line_user_id: str, text: str, reply_token: str = "") -> bool:
    """纯文本的同一个口径：能免费回覆就免费，不行才推播。

    给"原本写死 `_push`（纯文本）"的那些地方用 —— 它们同样带着令牌，只是以前没用。
    """
    return line.reply_or_push(line_user_id, [_snapshot_notice({"type": "text", "text": text})], reply_token)


def reply_text(reply_token: str, text: str) -> bool:
    """纯文本回复（老产品 `_out._reply`）。"""
    if not reply_token:
        return False
    return line.reply(reply_token, [{"type": "text", "text": text}])


def reply(reply_token: str, msg: Dict[str, Any]) -> bool:
    """结构化消息**只走免费回覆**；没有令牌就不发（不转推播）。

    给"本来就只该在用户点按钮那一刻回一次"的消息用（例如菜单第 6 项的教程视频），
    这类消息不值得花推播额度。
    """
    if not reply_token:
        return False
    return line.reply(reply_token, [_snapshot_notice(msg)])


def push_text(line_user_id: str, text: str, *, allow: str = "") -> bool:
    """纯文本「推送」（老产品 `_out._push`）：不在登记的例外里（``allow``，`line.PUSH_ALLOWED`）的不推，进本人的待取箱（12-18）。"""
    return line.push(line_user_id, [{"type": "text", "text": text}], allow=allow)


def start_loading(line_user_id: str, seconds: int = 30) -> bool:
    """重活开始前给对方一个"正在输入"（老产品 `_out.start_loading`）。"""
    return line.start_loading(line_user_id, seconds)


def start_loading_background(line_user_id: str, seconds: int = 30):
    """同 `start_loading`，但不等 LINE 来回；返回 `wait()`，发出回复前调用（见 `line.start_loading_background`）。"""
    return line.start_loading_background(line_user_id, seconds)


# 到 LINE 下载服务器的连接按进程复用：服务器在新加坡，去 api-data.line.me 的线路往返约 330 毫秒，
# 每次新建连接光握手就要约 1.4 秒（2026-10-03 生产实测，复用后同一请求 0.33 秒）。
# 识别线程共用一个连接池；不存 Cookie，各租户只靠每次请求带的令牌区分。
_media_lock = threading.Lock()
_media_session = None


def _line_media_session(replacing=None):
    """当前进程共用的下载会话。`replacing`：刚出过连接错误的那一个，若仍是当前的就换新的；
    旧的不主动关（别的线程可能正用它下载），没人用后随回收关闭。"""
    global _media_session
    from http.cookiejar import DefaultCookiePolicy
    import requests
    from requests.adapters import HTTPAdapter

    with _media_lock:
        if replacing is not None and _media_session is replacing:
            _media_session = None
        if _media_session is None:
            session = requests.Session()
            session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
            session.mount("https://", HTTPAdapter(pool_connections=1, pool_maxsize=8))
            _media_session = session
        return _media_session


def download_image(message_id: str, max_bytes: int) -> bytes:
    """下载用户发来的图片，复用到 LINE 下载服务器的连接。

    复用的空闲连接可能刚被 LINE 关掉：这种连接错误换新连接重下一次（只读 GET，没有副作用）；
    连不上（超时）不重下，照原样上抛。"""
    import requests

    session = _line_media_session()
    try:
        return line.download_message_content(message_id, max_bytes=max_bytes, session=session)
    except requests.ConnectTimeout:
        raise
    except requests.ConnectionError:
        logger.info("[dms out] reused LINE media connection dropped; downloading again")
        return line.download_message_content(message_id, max_bytes=max_bytes,
                                             session=_line_media_session(replacing=session))


def download_content(message_id: str) -> Optional[bytes]:
    """下载消息内容（图片/凭证）。取不到就 None —— 调用方按"附件失败"如实告知。"""
    if not message_id:
        return None
    try:
        return line.download_message_content(message_id)
    except Exception:  # noqa: BLE001
        logger.warning("[dms out] 下载消息内容失败：%s", message_id, exc_info=True)
        return None


def enqueue(job: str, fn, *args, waiting_text=None) -> None:
    """识别/写入进后台；纯快照查重保留身份守卫并直接完成。

    webhook 必须立刻返回，否则 LINE 会超时重发 —— 而重发会让同一个按钮被点两次。

    ⚠️ **参数按形参名传**：后台 worker 是 `method(**kwargs)`（frappe 的
    `background_jobs.execute_job`），写成 `arg0/arg1/...` 会在 worker 里 `TypeError`，
    而 webhook 这边只看到"已入队"（用户表现为一直没有回卡）。点号路径取自函数自身，
    不写死模块名。
    """
    import inspect

    import frappe

    names = [name for name in inspect.signature(fn).parameters if name != "self"]
    if len(names) != len(args):
        # 参数对不上是**写代码时**的错：当场炸，别留成 worker 里的静默失败
        raise TypeError(
            _("{0} takes {1} arguments, but {2} were passed to the queue").format(
                fn.__name__, len(names), len(args)
            )
        )
    from pearnly_dms.line.identity import current

    arguments = dict(zip(names, args))
    identity = current(arguments.get("line_user_id"))
    if not identity or identity["user"] != (arguments.get("binding") or {}).get("user_id"):
        frappe.throw("dms_booking.not_bound", frappe.PermissionError)
    arguments["binding"] = {**arguments["binding"], "binding_revision": identity["binding_revision"]}
    if job == "dedup":
        # Cache-only read: never wait behind OCR, writes or background imports.
        if fn.__module__ != "pearnly_dms.intake.flow" or fn.__name__ != "run_dedup":
            raise ValueError("Invalid cache-only dedup target")
        begin(arguments["line_user_id"], arguments.get("reply_token") or "")  # 查重也先给三个点（11-23 补）
        return run_guarded(f"{fn.__module__}.{fn.__name__}", arguments)
    # LINE 自带的三个点开满、记下在等；worker 开跑时续上（`run_guarded`），结果用这次的令牌回。
    # ``waiting_text``：第 55 秒还没结果时那句兜底（缺省「录入中」；读取类如库存停放报表用查询那句「正在读取」）。
    key = (begin(arguments["line_user_id"], arguments.get("reply_token") or "") if waiting_text is None
           else begin(arguments["line_user_id"], arguments.get("reply_token") or "", text=waiting_text))
    if job == "image":
        from pearnly_core.execution.work import submit
        from pearnly_core.execution.errors import QueueFull, Deferred
        try:
            return submit("dms.id_card", str(arguments["message_id"]), arguments, identity["user"])
        except (QueueFull, Deferred):
            busy = {"type": "text", "text": _("The recognition queue is busy. Please send the image again shortly.")}
            if not _receipt().settle(key, [busy]):
                push_text(arguments["line_user_id"], busy["text"])
            if key:
                _drop(key)
            raise
    frappe.enqueue(
        "pearnly_dms.line.out.run_guarded",
        queue="long",
        timeout=600,
        job_id=f"dms-{job}-{secrets.token_hex(4)}",
        target=f"{fn.__module__}.{fn.__name__}", arguments=arguments,
    )


# ── 等结果：LINE 原生 loading 优先，我们的话只做兜底（共用件 `pearnly_core.line_ui.receipt`）──────────────
# 用户 11-22：「line这边全部会触发执行状态的指令都要优先用line原生的状态，我们的文案才是兜底」；11-23：到原生动画到头还没结果
# 才兜底。webhook 交出后台任务时开满 60 秒 loading、记下在等；任务做完用同一张回复令牌回结果；第 55 秒还没结果，计时线程回
# 兜底 +【查看结果】，结果存起来，他点按钮（新的一次消息、新令牌）再回。只回复、不推送；身份证识别慢时同 ERP / Cowork 识别把结果
# 推到聊天（主会话 11-23）。一个动作一个键（按这次的回复令牌），同一个人前后两件不互相盖。
_RESULTS = "pearnly:dms:held-results:"
_RESULT_SECONDS = 24 * 3600
_IMAGE_TARGET = "pearnly_dms.intake.flow.process_image"


def _state():
    from pearnly_core.execution import state

    return state.store()


def _receipt():
    from pearnly_core.line_ui import receipt

    return receipt


def action_key(reply_token: str) -> str:
    """这次动作的键（按 webhook 收到的回复令牌，任务、重试、「查看结果」都认它）；没有令牌回空。"""
    return "dms:" + hashlib.sha256(reply_token.encode()).hexdigest()[:32] if reply_token else ""


def _hold(key: str, value) -> None:
    client = _state()
    client.set(client.make_key(_RESULTS + key), json.dumps(value), ex=_RESULT_SECONDS)


def _held(key: str):
    client = _state()
    raw = client.get(client.make_key(_RESULTS + key))
    return json.loads(raw) if raw else None


def _show_result_button(text: str, key: str = "", left: int = 0) -> Dict[str, Any]:
    """``left``：翻页时还剩几条，每页按钮的数据不同——同一份数据 3 秒内再点会被共用层当成连点（`line_lane` 连点一节）。"""
    from pearnly_dms.line import cards

    label = str(cards.BTN_SHOW_RESULT)[:20]
    data = "action=" + cards.ACT_SHOW_RESULT + ("&k=" + key if key else "") + ("&n=%d" % left if left else "")
    return {"type": "text", "text": str(text), "quickReply": {"items": [{"type": "action", "action": {
        "type": "postback", "label": label, "data": data, "displayText": label}}]}}


def begin(line_user_id: str, reply_token: str, key: str = "", text=None) -> str:
    """交出要等结果的事时：开 loading、在等（``receipt.start``），给【查看结果】记「在等」。回这次动作的键。
    ``key`` / ``text``：不按令牌分的动作（查询读取一人一件）与它自己的兜底那句（缺省「还在处理」）。"""
    from pearnly_dms.line import cards

    key = (key or action_key(reply_token)) if reply_token else ""
    if not key or not line_user_id:
        start_loading(line_user_id, 60)
        return ""
    try:
        _hold(key, {"pending": True})
    except Exception:
        logger.warning("[dms out] could not note the wait", exc_info=True)
    _receipt().start(key, line_user_id, reply_token,
                     [_show_result_button(cards.TXT_STILL_WORKING if text is None else text, key)])
    return key


def query_key(line_user_id: str) -> str:
    """查询读取的键：一个人同时只有一份在读（新的一次登记替换旧的，`snapshot_sync._push_result`）。"""
    return "dms:query:" + hashlib.sha256(line_user_id.encode()).hexdigest()[:32] if line_user_id else ""


def deliver(key: str, line_user_id: str) -> None:
    """（`line.batch` 块里、发出之前）别的路径做完时同 :func:`run_guarded`：在等就用那次的令牌回，兜底回过就存着等【查看结果】。"""
    _deliver(key, line_user_id, "")


def _deliver(key: str, line_user_id: str, target: str) -> None:
    """任务做完（含出错）、``line.batch`` 发出之前：这一批发给本人的话用这次的令牌回（在等时）；兜底已回过就存起来等他点
    【查看结果】，不推送；身份证识别照旧推到聊天。这次没开始等（没有令牌、旧任务）就照原来一批发出。"""
    import frappe

    current = getattr(frappe.local, "pearnly_line_batch", None)
    if not key or not current or current.get("to") != line_user_id:
        return
    try:
        held = _held(key)
    except Exception:
        return
    if held is None:
        return  # 这次没开始等：照原来发
    receipt = _receipt()
    messages = list(current["messages"])
    if not messages:
        receipt.forget(key)
        if held.get("pending"):
            _hold(key, {"messages": []})
        return
    first, rest = messages, []
    if len(messages) > 5:
        from pearnly_dms.line import cards

        first, rest = messages[:4] + [_show_result_button(cards.TXT_MORE_RESULTS, key, len(messages) - 4)], messages[4:]
    frappe.local.pearnly_line_batch = None  # 回复本身不能再被这一批收回去（同一张令牌）
    try:
        replied = receipt.settle(key, first)
    finally:
        frappe.local.pearnly_line_batch = current
    if replied:
        current["messages"], current["used"] = [], True
        _hold(key, {"messages": rest}) if rest else _drop(key)
        return
    current["used"] = True  # 令牌用过了（回过兜底，或这次被拒）：同 ERP / Cowork 全程不推送，结果存着等【查看结果】
    # 身份证识别慢也一样存着等【查看结果】（12-18 用户「按不产生额度做」：原来推到聊天，主会话 11-23）
    current["messages"] = []
    _hold(key, {"messages": messages})


def _drop(key: str) -> None:
    client = _state()
    client.delete(client.make_key(_RESULTS + key))


def show_result(line_user_id: str, reply_token: str, key: str = "") -> None:
    """【查看结果】：有结果就回给他；还在等回「还在录入」+【查看结果】；什么都没有就说过期。``key``：这次动作的键（旧按钮没有，
    按人找）。"""
    from pearnly_dms.line import cards

    client = _state()
    full = client.make_key(_RESULTS + (key or line_user_id))
    raw = client.get(full)
    held = json.loads(raw) if raw else None
    if not held:
        line.reply(reply_token, [{"type": "text", "text": str(cards.TXT_EXPIRED)}])
        return
    if held.get("pending"):
        line.reply(reply_token, [_show_result_button(cards.TXT_NOT_READY, key)])
        return
    messages = list(held.get("messages") or [])
    # 一次回覆最多 5 条：多出来的留着，最后一条换成带按钮的「还有结果」。
    if len(messages) > 5:
        client.set(full, json.dumps({"messages": messages[4:]}), ex=_RESULT_SECONDS)
        messages = messages[:4] + [_show_result_button(cards.TXT_MORE_RESULTS, key, len(messages) - 4)]
    else:
        client.delete(full)
    line.reply(reply_token, messages or [{"type": "text", "text": str(cards.TXT_EXPIRED)}])


def run_guarded(target, arguments):
    """Persisted queue entry: a rebind/revocation while waiting cancels stale work."""
    import frappe
    from pearnly_dms.line.identity import matches

    if not str(target).startswith("pearnly_dms."):
        raise ValueError("Invalid DMS job target")
    if not matches(arguments.get("binding") or {}, arguments.get("line_user_id")):
        return {"cancelled": "binding_changed"}
    # 一个后台任务 = 一次反应：发给本人的消息攒到任务结束一次发出，带着令牌就免费回覆，
    # 没令牌（或已过期）也只算一条推播。见 `pearnly_core.line.batch`。
    user = arguments.get("line_user_id") or ""
    # 排队等 DMS 账号时，每隔一会儿续一次"正在输入"（免费），别让对方以为没反应。
    frappe.local.dms_lock_wait_hook = (lambda: start_loading(user, 60)) if user else None
    from pearnly_core.execution.errors import Deferred
    from pearnly_dms import i18n

    try:
        # 后台任务同样按这个人手机上的语言说话（问过的语言有一小时缓存，不会每次都问 LINE）。
        key = action_key(arguments.get("reply_token") or "")
        with i18n.line_language(user), line.batch(user, arguments.get("reply_token") or ""):
            try:
                result = frappe.get_attr(target)(**arguments)
            except Deferred:
                # 识别延后重试（没配识别、服务暂不可用等）：还在等，什么都不发、不改存着的「在等」（11-23：原来这里把结果
                # 存成空，他点【查看结果】被回「此项已过期」）
                current = getattr(frappe.local, "pearnly_line_batch", None)
                if current and not current["messages"]:
                    current["used"] = True
                raise
            except Exception:
                _deliver(key, user, target)
                raise
            _deliver(key, user, target)
            return result
    finally:
        frappe.local.dms_lock_wait_hook = None


def run_image(binding, line_user_id, message_id, reply_token=""):
    """Registered resumable OCR entry; order writers are deliberately excluded."""
    return run_guarded("pearnly_dms.intake.flow.process_image", {
        "binding": binding, "line_user_id": line_user_id, "message_id": message_id,
        "reply_token": reply_token})


def ocr_failed(arguments, code):
    from pearnly_dms.line.identity import matches
    from pearnly_core import line_session

    user = arguments.get("line_user_id")
    payload = (line_session.get_session(user) or {}).get("payload") or {}
    if (matches(arguments.get("binding") or {}, user)
            and payload.get("pending_image") == arguments.get("message_id")):
        text = (_("The recognition result needs checking. Please do not resend this image yet.")
                if code == "provider_outcome_unknown"
                else _("Recognition could not finish. Please try again shortly."))
        # 发图那口气的令牌还在就免费回覆（识别失败往往在一分钟内就能确定）
        push_or_reply_text(user, text, arguments.get("reply_token") or "")
