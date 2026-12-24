"""流程用例：Cowork 代录中途电脑锁屏、有人在用时自动暂停，回来接着录，状态行每次都跟着换。做法见 `cc_operator_pause_lib.py`。"""
from __future__ import annotations

import cc_operator_pause_lib as lib

TITLE = "Cowork 代录中途自动暂停再继续：状态行写明原因，回来后去掉；同一个原因再来一次也写"
PRELOAD = lib.PRELOAD


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
