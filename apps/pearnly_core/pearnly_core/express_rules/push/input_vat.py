"""小票 / 简易税票的税额抵不抵进项：这家供应商在 Express 里的历史口径串（12-03，评估
`docs/work/2026-12-03-precheck-vat-history-评估.md` 4.3）。纯函数，不连库。

CC 桌面版按这本账套 APTRN 里人录的、有税额的进货单数（`companion/input_vat.py`，常量是这里的副本，`tests/test_companion_contract.py`
比对），随供应商主档上报键 :data:`KEY`：``"Y"`` 一贯抵、``"N"`` 一贯不抵、``"NY"`` 两种都有、``"0"`` 没有历史；没有这个键 = 旧版没读。
写账前置卡片据此推荐（`write_precheck.preselect.vat_from_history`）：一贯一种就照它（依据「按 Express 历史」），否则记费用（按规则）。
"""
from __future__ import annotations

from typing import List

CLAIMED = "Y"
EXPENSED = "N"
NO_HISTORY = "0"
KEY = "ivt"


def values(history) -> List[str]:
    """口径串 → 出现过的选项值（`choices.VAT_VALUES` 里的 ``claim`` / ``expense``）；没有历史、认不出的回 []。"""
    from pearnly_core.express_rules.push.choices import VAT_VALUES

    claim, expense = VAT_VALUES
    text = str(history or "")
    return [value for flag, value in ((CLAIMED, claim), (EXPENSED, expense)) if flag in text]
