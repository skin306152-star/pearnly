"""流程用例：ERP 代录同一任务里一张停在待处理、之后一张已停止，点【继续】录成后，没录成的那张留着【重试】、不再说在录。做法见 `cc_operator_left_lib.py`。"""
from __future__ import annotations

import cc_operator_left_lib as lib

TITLE = "ERP 代录一张停在待处理、之后一张已停止：点继续录成后不刷新，上方不再说在录、待处理那张留着重试"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.ERP, stopped_first=False)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
