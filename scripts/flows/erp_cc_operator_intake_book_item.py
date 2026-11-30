"""流程用例：同 `erp_cc_operator_intake`（采购票），票上的物料 ERP 里没有、本单账套已读回的存货表里有（11-30 云端真机：Express 里本来就有
05-ACER-52X，CC 却提「新建商品并入库」）：开始前判定按本单账套现算认出（`express.book_match`），卡片不出物料题、行上是按 Express 编码
认领进 ERP 的那件；之后照常写入计划、开录、交进写账。"""
from __future__ import annotations

import erp_cc_operator_intake as purchase
from erp_cc_operator_intake import cleanup, judge, steps, verify  # noqa: F401  同一套步骤与断言（多两条断言）

TITLE = "ERP CC 代录放票、物料 ERP 没有但账套里有：开始前现算按账套认出，不提新建（11-30 云端真机）"


def prepare(lab, manifest):
    return purchase.prepare(lab, manifest, book_item=True)
