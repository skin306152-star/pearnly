"""流程用例：Cowork 版 CC 代录对话交票，录过的那张选「再写一次」（D-24）。备数同 `cowork_cc_guide_operator_same_ticket.py`，
做法与判据见 `cc_guide_same_ticket_lib.py`。"""
from __future__ import annotations

import cc_guide_same_ticket_lib as same
import cowork_cc_guide_operator_same_ticket as base

TITLE = "Cowork 版 CC 代录对话交录过的票：选再写一次 → 两张都交，录过的那张只有一件写账"
PICK = same.AGAIN
prepare, cleanup = base.prepare, base.cleanup


def steps(params, camera_code=None):
    return same.steps(params, PICK)


def judge(params, results, camera_code=None):
    return same.judge(params, results, PICK)


def verify(lab, manifest, params, camera_code=None):
    return base.verify(lab, manifest, params, camera_code, pick=PICK)
