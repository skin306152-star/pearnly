"""流程用例：首页扣费记录（第一列是日期时间，12-01 用户截图：日期压到第二列）冻结列横滑后盖满整行、日期在格内折行
（共用模块 `desk_list_frozen.py`）。

准备：在实验室计费控制面给本站点的测试租户记三笔扣费（说明分别是长泰文、中等、一个字），新的排在最前：
日期一般折两行，说明三行 / 两行 / 一行，三种行都有。扣费只记在实验室控制面站点（`lab_billing.py` 建的），不碰产品站点数据。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desk_list_frozen as base  # noqa: E402

TITLE = "首页扣费记录：" + base.TITLE
CONTROL = "control.regression.localhost"  # 同 `scripts/regression/lab_init.CONTROL`


def prepare(lab, manifest):
    tenant = lab.python(manifest["site"], 'print(json.dumps({"tenant": frappe.conf.get("pearnly_tenant") or ""}))')["tenant"]
    tag = uuid.uuid4().hex[:6]
    notes = [base.LONG + " " + base.LONG, "ใบกำกับภาษีซื้อ ทดสอบ", "ok"]
    lab.python(CONTROL, f"""
from pearnly_control import billing
for i, note in enumerate({notes!r}):
    billing.charge({tenant!r}, product="erp", kind="pdf", units=1, reference="flow-frozen-{tag}-" + str(i), description=note)
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
    # 一样高的行看字体（说明与日期各折几行随字体变，GitHub 机器与本机不同）：这一页只要求两种高矮不一的行
    # 首页扣费一页 20 行，页面滚得动：冻结表头在这一页验（`header`）
    return {"route": "pearnly-home", "tag": tag, "no_even": True, "header": True}


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
