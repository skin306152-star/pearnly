"""LINE 后台结果末尾重带等答的题（多产品共用）。

LINE 的快捷回复只挂在最后一条消息上：有题在等答时，后台来的结果（保存结论、识别结果）成了最后一条，题的按钮就看不见了
（12-22 三星真机：点另一张卡的「保存」，结果回来后要随便打一句字题才重新出）。webhook 里的回复由各产品自己的出口重带；
不经 webhook 的一律由 `line_ui.receipt` 在发出前调 :func:`attach`。题怎么重出由产品声明（hooks ``pearnly_line_open_question``：
``fn(line_user_id, messages) -> messages``），没声明的产品不变。

正在答一张票的题时又识别好了别的票：:func:`queued`（ERP 12-03 定的做法，12-24 起 ERP、Cowork 同一份，D-74）。
"""
import logging

import frappe
from frappe import _

logger = logging.getLogger(__name__)

HOOK = "pearnly_line_open_question"
ROOM = 5  # LINE 一次最多 5 条：满了就不重带


def asks(message) -> bool:
    """这条消息本身就在等人点（带 postback 快捷按钮：题、【继续】、【查看结果】）。只有打开网页的按钮（【编辑】）不算。"""
    items = ((message if isinstance(message, dict) else {}).get("quickReply") or {}).get("items") or ()
    return any((item.get("action") or {}).get("type") == "postback" for item in items if isinstance(item, dict))


def attach(line_user_id, messages) -> list:
    """要发给这个人的消息末尾接上他在等答的题；没有题、放不下、末尾本身在等人点的原样回。重带不出来不挡这次消息。"""
    messages = list(messages or ())
    if not line_user_id or not messages or len(messages) >= ROOM or asks(messages[-1]):
        return messages
    try:
        for path in frappe.get_hooks(HOOK) or ():
            messages = list(frappe.get_attr(path)(line_user_id, messages))
    except Exception:  # noqa: BLE001
        logger.warning("[line question] could not attach the open question", exc_info=True)
    return messages


def queued_text() -> str:
    """「排队中」：多产品的 LINE 用同一条词。按键取——各产品自己的「Queued」是网页上别处的说法（Cowork 对账写「排队等待」），按英文取会随站点变。"""
    return _("line.queue.waiting")


def queued(line_user_id, question) -> list:
    """正在问 ``question`` 时又好了一张、排在后面：只回一句「排队中」，这道题的按钮挂在这句上——整道题每张都再发一遍的话，
    一次发几张票同一道题就连出几遍。这道题还在待取箱里（上一张识别太久、兜底已回过）本人没看见的，这次出整道题。"""
    from pearnly_core.line_ui import outbox

    return outbox.withdraw(line_user_id, question) or [
        {"type": "text", "text": queued_text(), "quickReply": question["quickReply"]}]


__all__ = ["HOOK", "ROOM", "asks", "attach", "queued", "queued_text"]
