"""流程用例：Cowork 代录对话不点开始前卡片、直接说写入（11-30 云端真机循环 ① 的 Cowork 一格，说明见 `cowork_cc_operator_plan_lib`）。"""
from __future__ import annotations

import cowork_cc_operator_plan_lib as lib
from cowork_cc_operator_plan_lib import cleanup, judge, steps, verify  # noqa: F401

TITLE = "Cowork CC 代录不点开始前卡片直接写入：计划列入、开始交进代录任务、推送在途，记住的选择不变（11-30 云端真机循环 ①）"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, "agreed")
