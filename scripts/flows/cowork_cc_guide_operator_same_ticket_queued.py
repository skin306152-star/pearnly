"""流程用例：Cowork 版 CC 代录对话交票，同一张票的另一张还在排队：出「重复单据」一题，选不入账 → 只留下那张，不写出第二张（D-209）。
备数同 `cowork_cc_guide_operator_same_ticket.py`，做法与判据见 `cc_guide_same_ticket_lib.py`。"""
from __future__ import annotations

import cc_guide_same_ticket_lib as same
import cowork_cc_guide_operator_same_ticket as base

TITLE = "Cowork 版 CC 代录对话交票，同一张票的另一张还在排队：出「重复单据」一题，选不入账 → 只留下那张，不写出第二张"
PICK = same.SKIP
cleanup = base.cleanup


def prepare(lab, manifest):
    return base.prepare(lab, manifest, state="pending")


def steps(params, camera_code=None):
    return same.steps(params, PICK)


def judge(params, results, camera_code=None):
    return same.judge(params, results, PICK, same.QUEUED)


def verify(lab, manifest, params, camera_code=None):
    return base.verify(lab, manifest, params, camera_code, pick=PICK)
