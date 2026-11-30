"""流程用例：同 erp.stocktake.detail-scroll，盘点已结束的那一份（`erp_stocktake_detail_scroll.py`）。"""
from __future__ import annotations

import erp_stocktake_detail_scroll as base

TITLE = base.TITLE


def prepare(lab, manifest):
    return base.prepare(lab, manifest, ended=True)


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
