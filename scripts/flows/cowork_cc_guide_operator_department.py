"""流程用例：Cowork 版 CC 代录对话里选的「不记部门」写进对话选的那一本（12-28 D-210）。做法见 `cowork_cc_department_lib.py`。"""
from __future__ import annotations

import cowork_cc_guide_operator_lib as lib
from cowork_cc_department_lib import flow

TITLE = "Cowork 版 CC 代录对话：票原来去 T.9、对话选 T.8，题卡选的「不记部门」照样写进 T.8 的写账内容"

prepare, steps, judge, verify, cleanup = flow(lib, none=True)
