"""流程用例：Cowork 代录待录清单，三张录过的，逐张各答各的。做法与判据见 `cc_operator_entered_lib.py`。"""
from __future__ import annotations

import cc_guide_same_ticket_lib as same
import cc_operator_entered_lib as lib
import cowork_cc_guide_operator_same_ticket as base

TITLE = "Cowork 版 CC 代录待录清单里有录过的票：开始前卡先问「已入账」——三张录过的，逐张各答各的（用户 12-23 两个入口一致、合并和逐张可选）"
prepare, steps, judge, verify, cleanup = lib.flow(base, same.EACH, choose=lambda numbers: dict(zip(numbers, (same.AGAIN, same.SKIP, same.AGAIN))))
