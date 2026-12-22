"""代录录不了、直写能写的单（多产品共用，12-22 代录对照直写）：开始前逐张说明原因，单子留在原处可改走直写；不从待录清单里悄悄消失，
也不照少了内容的样子录进去。

- 按台号码（ERP，载荷行 ``remarks``）：直写写进 Express 这一行的附加说明；代录的界面步骤里没有这一栏；
- 收银日汇总（Cowork，载荷 ``pos``）：直写另记各付款方式的转账凭证与票号起止；代录按普通现销录会少这两样。

产品在代录预检里回 :func:`blocked`、在写账判定里（代录对话）回同一个码、交单前再核一次回 :func:`refused`；共用层 `api.waiting` 把它们
从这次要写的单里去掉、带着原因列进跳过。拼载荷时还带着这两样的由 `contracts.for_operator` 拒（最后一道）。引擎以后会录哪一样，
就在产品那边不再报哪一样。文字在共用原因表 ``guide.reason.<码>``。
"""
from __future__ import annotations

SERIAL_UNITS = "operator_serial_units"
POS_DAY = "operator_pos_day"
CODES = (SERIAL_UNITS, POS_DAY)


def blocked(doc_id, code: str) -> dict:
    """代录开始前预检的一张（``products.precheck`` 的形状）。"""
    from pearnly_core.assistant.guide import reasons

    return {"doc_id": str(doc_id), "state": "blocked", "reason": code, "message": reasons.text(code)}


def refused(doc_id, code: str) -> dict:
    """交单结果：这张没交（单子不动），任务记成未完成、带原因。"""
    return {"doc_id": str(doc_id), "status": "failed", "reason": code}


__all__ = ["CODES", "POS_DAY", "SERIAL_UNITS", "blocked", "refused"]
