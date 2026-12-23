"""流程用例：ERP 版 CC 代录对话交票，录过的有三张，总题选「全部不入账」。备数同 `erp_cc_guide_operator_same_ticket.py`，
做法与判据见 `cc_guide_same_ticket_lib.py`。"""
from __future__ import annotations

import cc_guide_same_ticket_lib as same
import erp_cc_guide_operator_same_ticket as base

TITLE = "ERP 版 CC 代录对话交三张录过的票：先出一道总题，选全部不入账（用户 12-23 合并和逐张做成可选）"
prepare, steps, judge, verify, cleanup = same.several(base, same.ALL_SKIP)
