"""LINE 一次回复放不下时翻页：「还有 N 张」+ 快捷回复【继续】（多产品共用：ERP、Cowork 识别后出卡都按这一份装页）。不碰站点与网络。

为什么要翻页：LINE 一次回复最多 5 个消息对象（:data:`LIMIT`，官方 Messaging API 的上限），回复令牌只能用一次。一次要出的卡多于
5 条时，原来第 6 条起走计费推送；现在排着的卡装到这一页放不下就停，最后一条是「还有 N 张」+【继续】，用户点了用那次点击的回复令牌
放下一页（主会话 12-03 定、ERP 先做；12-18 用户「按不产生额度做，尽量做成触发式」，Cowork 接同一份）。

怎么装（:func:`fill`）：每张按它这次真实出的条数累计（一张卡 1 条；先一句原因再卡 2 条），给「还有 N 张」留一条，装到放不下为止——
都只有 1 条的票一页出 4 张。装不下的那一张已经算好的消息原样留到下一页最前面（``carry``，产品存在自己的会话里），不重算、不丢。
有题在等答时不翻页：停在题上，题是最后一条（快捷回复只挂最后一条），排着的等答完再出——【继续】与题的按钮不会同时出现。
某一张自己以按钮收尾（等读取那句带的【继续】）同样停在它上面：点了它接着出排着的。

【继续】的数据由产品给（它自己的 postback 动作，带剩余张数 ``n``：每页的数据不同，共用层「3 秒内同一数据不回」的连点判定不会把下一页
当成重复点击，`line_lane` 连点一节）；点回来怎么接、排队存在哪，各产品自己的会话管。
"""
from frappe import _

LIMIT = 5  # LINE 一次回复最多 5 个消息对象（Messaging API 上限；= `pearnly_core.line` 的 `_BATCH_LIMIT`）
LABEL_MAX = 20  # LINE 快捷回复标签最多 20 字


def quick_reply(data) -> dict:
    """快捷回复【继续】（``data``：产品自己的 postback 数据）。等读取那句也挂它（12-18：读完不推，点了接着问）。"""
    label = _("Continue")[:LABEL_MAX]
    return {"items": [{"type": "action", "action": {"type": "postback", "label": label, "displayText": label, "data": data}}]}


def text(count) -> str:
    """「还有 N 张」：排着、随后接着办的单据张数。LINE 翻页与 CC 引导卡（一张卡办不下、办完接着开的）都用这一句；
    列不下、不再接着出的是另一句「另有 N 项」（:func:`pearnly_core.line_ui.labels.more`）。"""
    return _("{0} more documents").format(count)


def message(count, data) -> dict:
    """「还有 N 张」+ 快捷回复【继续】（``data``：产品自己的 postback 数据，带剩余张数）。"""
    return {"type": "text", "text": text(count), "quickReply": quick_reply(data)}


def fill(messages, start_next, asking, left, more_data, carry=None):
    """装一页：回 ``(这一页的消息, 留到下一页的 carry)``。

    - ``messages``：这一页前面已有的（答题的回话、上一张的卡……）；
    - ``start_next()``：开始排着的下一张、回它这次要出的消息（开始即出队；跳过的回空列表）；
    - ``asking()``：此刻有没有题在等答（开始的这一张出了题）；
    - ``left()``：还排着几张（不含 ``carry``）；
    - ``more_data(count)``：【继续】的 postback 数据；
    - ``carry``：上一页装不下、留着的那一张的消息（先放）。
    """
    messages = list(messages or ())
    if messages and isinstance(messages[-1], dict) and messages[-1].get("quickReply"):
        # 这一页已经以带按钮的一条收尾（上一轮装完的【继续】，或一道题）：不再往后装，免得一页两条「还有 N 张」、超出 5 条、按钮被顶掉
        return messages, carry
    while not asking() and (carry is not None or left()):
        if len(messages) >= LIMIT - 1:  # 只剩给「还有 N 张」的那一条
            count = left() + (carry is not None)
            return messages + [message(count, more_data(count))], carry
        out, carry = (carry if carry is not None else list(start_next() or ())), None
        if asking() or (out and isinstance(out[-1], dict) and out[-1].get("quickReply")):
            # 停在题上，或这一张自己以按钮收尾（等读取那句的【继续】）：它是最后一条，不出「还有 N 张」；上面已保证至少空着两条
            return messages + out, None
        if len(messages) + len(out) + (1 if left() else 0) > LIMIT:
            count = left() + 1
            return messages + [message(count, more_data(count))], out
        messages += out
    return messages, carry


__all__ = ["LIMIT", "fill", "message", "quick_reply", "text"]
