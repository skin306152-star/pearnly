"""ERP 发给 LINE 用户的统一出口（reply / reply_or_push / push，转交 `pearnly_core.line`）。

这个 LINE 用户有题在等答（识别后出卡前的物料 / 仓库题、写账前置判定题，`line_questions`）时，ERP 发给他的任何一次消息末尾都重带
那道题：LINE 只在最后一条消息上挂快捷回复，回了别的（另一张卡的「已过账」「已取消」、没提交的原因、排队……）那道题的按钮就看不见了
（11-19 真机）。这次消息末尾本身已是一道带按钮的题（就是这道题，或别的流程正在问的一步）不重带，免得挡住它的按钮。

webhook 里的回复（:func:`reply` 只有回复令牌）按这次事件的 LINE 用户（`handlers.handle` 设的 :func:`receiving`）认人；
识别任务、收款结果等按收件人认。ERP 的 LINE 代码一律经这里发，不直接调 `pearnly_core.line` 的发送函数。
"""
from contextlib import contextmanager

import frappe

from pearnly_core import line, line_session

USER = "pearnly_erp_line_user"  # frappe.local 上这次 webhook 事件的 LINE 用户
# 先只看会话有没有题在等答，有才导入出题那一套（收款等别的流程发消息时不牵连它们）：
# = `line_flow.STATE`、`line_items.ASKING`、`pearnly_core.write_precheck.line_ask.KEY`（test_line_intake 核对）
STATE, ITEMS, PRECHECK = "erp_intake", "items", "precheck_ask"


@contextmanager
def receiving(line_user_id):
    previous = getattr(frappe.local, USER, None)
    setattr(frappe.local, USER, line_user_id)
    try:
        yield
    finally:
        setattr(frappe.local, USER, previous)


def _asks(message) -> bool:
    items = ((message if isinstance(message, dict) else {}).get("quickReply") or {}).get("items") or ()
    return any((item.get("action") or {}).get("type") == "postback" for item in items if isinstance(item, dict))


def _waiting(line_user_id) -> bool:
    session = line_session.get_session(line_user_id) or {}
    payload = session.get("payload") or {} if session.get("state") == STATE else {}
    return bool((payload.get(ITEMS) or {}).get("intake") or (payload.get(PRECHECK) or {}).get("current"))


def _with_question(line_user_id, messages) -> list:
    messages = list(messages or ())
    if not line_user_id or not messages or _asks(messages[-1]):
        return messages
    if not _waiting(line_user_id):
        return _with_reminder(line_user_id, messages)
    from pearnly_erp_portal.integrations import line_questions

    try:
        question = line_questions.open_question(line_user_id)
    except Exception:
        frappe.log_error(title="ERP LINE open question failed", message=frappe.get_traceback()[-1500:])
        question = None  # 重带不出来不挡这次消息
    if not question:
        return _with_reminder(line_user_id, messages)  # 在问的那张已取消 / 已在网页处理（`line_questions._session`）：有排着的带【继续】
    pending = line._collects(to=line_user_id)
    if pending is not None and question in pending["messages"]:
        # 同一次事件里前面的回复已带过这道题（webhook 整段在 `line.batch` 里，几次回复合成一次发）：拿掉前面那份，只留最后一条
        pending["messages"][:] = [message for message in pending["messages"] if message != question]
    return messages + [question]


def with_question(line_user_id, messages) -> list:
    """（hooks ``pearnly_line_open_question``，`pearnly_core.line_ui.question`）不经本模块发出的后台结果（保存后的写账结论等，
    `line_ui.receipt` 直接回）末尾同样重带。"""
    return _with_question(line_user_id, messages)


def _with_reminder(line_user_id, messages) -> list:
    """没有题在等答，但还有识别完没出卡的票（上一次会话过期、或中途换成收款时留下的，12-22）：末尾带「还有 N 张」+【继续】。"""
    from pearnly_core.line_ui import waiting

    if len(messages) >= REPLY_MAX or not waiting.listed(STATE, line_user_id):
        return messages
    from pearnly_erp_portal.integrations import line_questions

    try:
        left = line_questions.reminder(line_user_id)
    except Exception:
        frappe.log_error(title="ERP LINE waiting documents failed", message=frappe.get_traceback()[-1500:])
        return messages
    if not left:
        return messages
    pending = line._collects(to=line_user_id)
    if pending is not None and left in pending["messages"]:
        pending["messages"][:] = [message for message in pending["messages"] if message != left]
    return messages + [left]


REPLY_MAX = 5  # LINE 一次最多 5 条
COLLECTING = "pearnly_erp_line_collecting"  # frappe.local 上：:func:`collecting` 期间 reply 只攒不发


@contextmanager
def collecting():
    """这段里 :func:`reply` 不发送，把消息攒进给出的列表（拼进同一次回复，如菜单卡后重问上传前那一步，`line_flow.ask_again`）。"""
    previous, messages = getattr(frappe.local, COLLECTING, None), []
    setattr(frappe.local, COLLECTING, messages)
    try:
        yield messages
    finally:
        setattr(frappe.local, COLLECTING, previous)


def reply(reply_token, messages, question=True) -> bool:
    """回复令牌只能用一次、最多 5 条：已满 5 条就不重带。``question=False``：不在末尾重带等答的题——使用手册两步的快捷按钮
    （选功能、打开 YouTube）要留在最后一条，重带会把它盖掉（12-03）；题照旧在等答，下一次回复照常重带。"""
    collected = getattr(frappe.local, COLLECTING, None)
    if collected is not None:
        collected.extend(messages or ())
        return True
    messages = list(messages or ())
    if question and len(messages) < REPLY_MAX:
        messages = _with_question(getattr(frappe.local, USER, None), messages)
    return line.reply(reply_token, messages)


def reply_or_push(to, messages, reply_token="", **kwargs) -> bool:
    """先回复后推送；重带那道题后超过 5 条的，共用层每 5 条一次请求（`pearnly_core.line`，令牌给第一次）。"""
    return line.reply_or_push(to, _with_question(to, messages), reply_token, **kwargs)


def push(to, messages, **kwargs) -> bool:
    """没有回复令牌时的发送：不在 `pearnly_core.line.PUSH_ALLOWED` 里的不推，进本人的待取箱（12-18）。"""
    return line.push(to, _with_question(to, messages), **kwargs)


def deliver(key, to, messages, reply_token="") -> bool:
    """慢动作的结果（`line_ui.receipt.deliver`）：还在等就用那次的令牌回，兜底回过进本人的待取箱；末尾照样重带在问的题。
    ``reply_token``：没开始等的旧任务带来的令牌（有 ``key`` 时不用）。"""
    from pearnly_core.line_ui import receipt as line_receipt

    if not messages:
        return line_receipt.claim(key, to) is not None
    return line_receipt.deliver(key, to, _with_question(to, messages), reply_token)


__all__ = ["ITEMS", "PRECHECK", "REPLY_MAX", "STATE", "USER", "deliver", "push", "receiving", "reply", "reply_or_push", "with_question"]
