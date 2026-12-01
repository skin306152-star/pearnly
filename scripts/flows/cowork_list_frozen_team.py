"""流程用例：Cowork 团队列表冻结列横滑后盖满整行、不漏字（共用模块 `desk_list_frozen.py`）。固定数据集里这一页没有长值：
这一步把一行非冻结格、另一行冻结格的字换成长泰文（只改页面上的字，不改库），造出高矮不一的行。"""
from __future__ import annotations

import desk_list_frozen as base

TITLE = "Cowork 团队：" + base.TITLE


def prepare(lab, manifest):
    return {"route": "pearnly-team", "inject": True}


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
