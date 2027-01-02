"""流程用例：Cowork 版 CC 代录停下的原因是写账那一套的码（关账期间）时，步骤行、结果卡、收尾那句、报告都说具体原因，不写「需要处理」（D-253）。
做法见 `cc_guide_operator_catch_up_lib.py`。"""
from __future__ import annotations

import cc_guide_operator_catch_up_lib as lib

TITLE = "Cowork 版 CC 代录停下的原因是写账那一套的码时，步骤行、结果卡、收尾那句、报告都说具体原因"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK, lib.PRODUCT)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
