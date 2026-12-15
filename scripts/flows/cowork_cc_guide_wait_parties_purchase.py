"""流程用例：同 `cowork_cc_guide_wait_parties`（CC 引导卡：有科目表没对方资料时当场请电脑读、读回后卡片自己转出题），采购版：
进项票、对方是卖方，读回两个同税号**供应商**档，卡片先问「供应商编号」（12-15 主会话：同税号多档采购方向逐入口补用例）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_cc_guide_wait_parties as sales  # noqa: E402

TITLE = "Cowork 版 CC 采购引导：有科目表没对方资料时当场请电脑读、复核卡列等待原因；读回后卡片自己转出「供应商编号」题"
BUSINESS = "purchase"
HELP = sales.HELP
steps, judge, verify, cleanup = sales.steps, sales.judge, sales.verify, sales.cleanup


def prepare(lab, manifest):
    return sales.prepare(lab, manifest, BUSINESS)
