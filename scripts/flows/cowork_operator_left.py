"""流程用例：Cowork 代录同一任务里先点停止、手上那张后停在待处理（12-23 真机那次的次序），点【继续】录成后，没录成的那张留着【重试】、不再说在录。做法见 `cc_operator_left_lib.py`。"""
from __future__ import annotations

import cc_operator_left_lib as lib

TITLE = "Cowork 代录先点停止、手上那张后停在待处理（12-23 真机那次的次序）：点继续录成后不刷新，上方不再说在录、待处理那张留着重试"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK, stopped_first=True)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
