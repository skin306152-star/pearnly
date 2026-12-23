"""流程用例：Cowork 版 CC 代录引导，电脑失联成结果不明后，迟到的回执补上了单号——单据步骤、结果卡、收尾那句都跟着变，对话里没有一处还说失败。
做法见 `cc_guide_operator_catch_up_lib.py`。"""
from __future__ import annotations

import cc_guide_operator_catch_up_lib as lib

TITLE = "Cowork 版 CC 代录引导：电脑失联成结果不明后，迟到的回执补上了单号，不刷新页面，对话里没有一处还说失败"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK, lib.LATE)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
