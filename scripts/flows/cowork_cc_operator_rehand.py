"""流程用例：Cowork 代录任务交过一次、这张没录成，同一任务里再建计划、再写入（11-30 云端真机循环 ② 的 Cowork 一格，说明见
`cowork_cc_operator_plan_lib`）。原来：`api.start` 见任务不在准备中一律「请求无效」。"""
from __future__ import annotations

import cowork_cc_operator_plan_lib as lib
from cowork_cc_operator_plan_lib import cleanup, judge, steps, verify  # noqa: F401

TITLE = "Cowork CC 代录交过一次有一张没录成：同一任务里再建计划、再写入，这张在任务里重交、推送在途（不再「请求无效」，11-30 云端真机循环 ②）"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, "rehand")
