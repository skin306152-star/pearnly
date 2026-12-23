"""流程用例：Cowork 版 CC 代录采购引导，电脑停在要人处理——上面的步骤行与下面的结果卡是同一个结论、同一句原因，刷新后也一样。
做法见 `cc_guide_operator_catch_up_lib.py`。"""
from __future__ import annotations

import cc_guide_operator_catch_up_lib as lib

TITLE = "Cowork 版 CC 代录采购引导：停在要人处理时，下面的结果卡不写已跳过，和上面说的一样"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK, lib.HELD, "purchase")


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
