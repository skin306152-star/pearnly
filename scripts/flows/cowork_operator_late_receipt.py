"""流程用例：Cowork 代录里等人处理的那张，不因别的单迟到的回执入账就从开着的页面上消失。做法见 `cc_operator_late_receipt_lib.py`。"""
from __future__ import annotations

import cc_operator_late_receipt_lib as lib

TITLE = "Cowork 代录一张待处理、另一张结果不明后迟到的回执补成已入账：不刷新，待处理那张的卡还在"


def prepare(lab, manifest):
    return lib.prepare(lab, manifest, lib.COWORK)


steps, judge, verify, cleanup = lib.steps, lib.judge, lib.verify, lib.cleanup
