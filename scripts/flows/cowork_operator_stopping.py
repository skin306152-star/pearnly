"""流程用例：Cowork 代录手上正录着一张时点停止，页面当场显示「正在停止」、停止键不能再点，录完手上这张才停。做法见 `cc_operator_stopping_lib.py`。"""
from __future__ import annotations

import cc_operator_stopping_lib as lib

TITLE = "Cowork 代录录到一半点停止：当场显示「正在停止」、停止键不能再点，刷新还在；录完手上这张停下，出【继续】"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
