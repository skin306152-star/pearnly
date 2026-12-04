"""流程用例：同 `erp_cc_operator_intake`（采购票），作答后、开始前先让 CC 跳过这张：不再「请求无效」，写入计划不含它（原因
left_out），再让 CC 拿回，之后照常建计划、开始、提交成 ERP 单并交进写账（12-03 拼车 O2）。"""
from __future__ import annotations

import erp_cc_operator_intake as purchase
from erp_cc_operator_intake import cleanup, judge, steps, verify  # noqa: F401  同一套步骤与断言（多三步、三条断言）

TITLE = "ERP CC 代录开始前跳过一张：不报请求无效、写入计划不含它（left_out）、拿回后照常写入（12-03 拼车 O2）"


def prepare(lab, manifest):
    return purchase.prepare(lab, manifest, leave_out=True)
