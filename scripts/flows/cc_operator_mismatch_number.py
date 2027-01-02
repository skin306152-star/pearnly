"""流程用例：存进 Express 的那张与草稿不符、停下等人核对 → 卡片与收尾那句都写明是哪张（01-02 真机 D-331：CC 中断后人改过票号，页面只说
「金额和税不一致」，不带单号，人不知道去核对哪一张）。

电脑的回执照 CC 桌面版 ``readback_mismatch`` 的样子：单号只在 ``meta.operator.docnum``，没有半截单。其余同 ``cc_operator_left_number``。
"""
from __future__ import annotations

import cc_operator_left_number as left

TITLE = "代录存进去的与草稿不符：卡片与收尾那句写明要核对的单号"
USER = left.USER
cleanup, steps, judge, verify = left.cleanup, left.steps, left.judge, left.verify


def prepare(lab, manifest):
    return left.prepare(lab, manifest, reason="[OPERATOR_READBACK_MISMATCH] readback_mismatch",
                        operator={"reason": "readback_mismatch", "docnum": left.NUMBER, "partial": {}})
