"""流程用例：Cowork 版 CC 代录对话交票，一起交的几张里有两张相同：后一张出「重复单据」一题，选再写一次 → 两张都交，各一件写账（D-209）。
备数同 `cowork_cc_guide_operator_same_ticket.py`，做法与判据见 `cc_guide_same_ticket_lib.py`。"""
from __future__ import annotations

import cc_guide_same_ticket_lib as same
import cowork_cc_guide_operator_same_ticket as base

TITLE = "Cowork 版 CC 代录对话交票，一起交的几张里有两张相同：后一张出「重复单据」一题，选再写一次 → 两张都交，各一件写账"
PICK = same.AGAIN
cleanup = base.cleanup


def prepare(lab, manifest):
    return base.prepare(lab, manifest, state="batch")


def steps(params, camera_code=None):
    return same.steps(params, PICK)


def judge(params, results, camera_code=None):
    return same.judge(params, results, PICK, same.TWICE)


def verify(lab, manifest, params, camera_code=None):
    return base.verify(lab, manifest, params, camera_code, pick=PICK)
