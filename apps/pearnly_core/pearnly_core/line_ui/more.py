"""LINE 一次回复放不下时翻页：「还有 N 张」+ 快捷回复【继续】（多产品共用：ERP、Cowork 识别后出卡都按这一条做）。纯函数，不碰站点与网络。

LINE 一次回复最多 5 个消息对象（:data:`LIMIT`）。一次要出的卡多于一次回复放得下时，原来第 6 条起走计费推送；现在排着的卡放到这一页
放不下就停，最后一条是「还有 N 张」+【继续】，用户点了用那次点击的回复令牌放下一页（主会话 12-03 定、ERP 先做；12-18 用户「按不产生
额度做，尽量做成触发式」，Cowork 接同一份）。

- 起下一张前问 :func:`full`：这一页已有的条数，加上下一张最多会出的条数（``unit``），再给【继续】留一条，超过 :data:`LIMIT` 就停；
- 停了而且还有排着的，末尾接 :func:`message`（它就是这一页最后一条，按钮挂在它上面）；
- 有题在等答时不翻页：产品停在题上，题是最后一条（快捷回复只挂最后一条），排着的等答完再出——所以【继续】与题的按钮不会同时出现。
- 【继续】的数据由产品给（它自己的 postback 动作，带剩余张数 ``n``：每页的数据不同，共用层「3 秒内同一数据不回」的连点判定不会把
  下一页当成重复点击，`line_lane` 连点一节）；点回来怎么接、排队存在哪，各产品自己的会话管。
"""
from frappe import _

LIMIT = 5  # LINE 一次回复最多 5 个消息对象（= `pearnly_core.line` 的 `_BATCH_LIMIT`）
LABEL_MAX = 20  # LINE 快捷回复标签最多 20 字


def full(messages, unit=1) -> bool:
    """这一页已有 ``messages``，再起一张（最多出 ``unit`` 条）后还要给【继续】留一条：放不下回 True。"""
    return len(messages or ()) + max(1, int(unit)) + 1 > LIMIT


def message(count, data) -> dict:
    """「还有 N 张」+ 快捷回复【继续】（``data``：产品自己的 postback 数据，带剩余张数）。"""
    label = _("Continue")[:LABEL_MAX]
    return {"type": "text", "text": _("{0} more documents").format(count),
            "quickReply": {"items": [{"type": "action", "action": {
                "type": "postback", "label": label, "displayText": label, "data": data}}]}}


__all__ = ["LIMIT", "full", "message"]
