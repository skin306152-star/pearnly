"""流程用例：ERP 版 CC 收款引导卡带减项单（erp.cc.guide.collection 的一格变体，11-30 用户「肯定要显示啊」）。

同 erp.cc.guide.collection，客户另有一张减项单（RECTYP 5，未收 300）：发票那题勾第一张收 600 + 减项单，减项单那一行的金额框显示
-300.00（同确认卡）、合计 300.00 → 现金 300 → 复核卡减项单一行带负号 →「写入」→ 库里一笔现金 300。
"""
from __future__ import annotations

import erp_cc_guide_collection as base

TITLE = "ERP 版 CC 收款引导卡带减项单：减项单金额显示负数（-300.00）、合计 = 发票 − 减项、复核带负号、写入现金 300"


def prepare(lab, manifest):
    return base.prepare(lab, manifest, offset=True)


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
