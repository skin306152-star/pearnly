"""流程用例：DMS 操作员名册列表冻结列横滑后盖满整行、不漏字（共用模块 `desk_list_frozen.py`）。

准备三个操作员（各配一个测试账号）：长泰文名 + 短顾问名（名称折行、别的列一行）、短名 + 长泰文顾问名（别的列折行、名称一行）、
短名 + 短顾问名（全一行）。新建的账号与操作员由运行器收尾删掉。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desk_list_frozen as base  # noqa: E402

TITLE = "DMS 操作员名册：" + base.TITLE


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    rows = [("สมชาย ใจดีมากมาย นามสกุลยาวเหยียด " + tag, "ก"), ("ต้น " + tag, base.LONG), ("ปู " + tag, "ก")]
    lab.python(manifest["site"], f"""
for i, (name, advisor) in enumerate({rows!r}):
    email = "frozen-{tag}-" + str(i) + "@dms.regression"
    frappe.get_doc({{"doctype": "User", "email": email, "first_name": name[:20], "send_welcome_email": 0, "user_type": "System User"}}).insert(ignore_permissions=True)
    frappe.get_doc({{"doctype": "DMS Operator", "user": email, "display_name": name, "dms_role": "sales", "status": "active",
                    "advisor_name": advisor,
                    # 名册要求填 DMS 账号与密码（只存本站点、不连 DMS）：实验室占位值
                    "dms_username": "f{tag}" + str(i), "dms_password": "lab-only-" + str(i)}}).insert(ignore_permissions=True)
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")
    return {"route": "pearnly-roster", "tag": tag}


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
