"""流程用例：Cowork 代录销售、泰文页面 中途断了、在 Express 里留下一张空单头 → 补问卡给【作废】，点了带着单号交回原来那台电脑（D-19）。做法见 `cc_operator_left_void_lib.py`。"""
from __future__ import annotations

import cc_operator_left_void_lib as lib

TITLE = "Cowork 代录销售、泰文页面 在 Express 里留下空单头：卡上给【作废】，点了带着单号交回原来那台电脑；旧版 CC 桌面版的回执照旧只有【重试】"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
