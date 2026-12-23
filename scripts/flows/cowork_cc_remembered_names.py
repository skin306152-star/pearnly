"""流程用例：Cowork 版 CC 右侧栏「记住的选择」不出内部名（`cc_remembered_names_lib`，D-76）：服务税口径（按账套记一个）、收入科目、
新建的供应商、没记名称的费用科目各记一条，三种语言都看得懂。造数据同 Cowork 表单引导，收尾删掉。"""
from __future__ import annotations

import cc_remembered_names_lib as names
import cowork_cc_guide_form_lib as form

TITLE = "Cowork 版 CC 右侧栏「记住的选择」：标题与内容都是出题时的说法，不出内部名（中文 / 泰文 / 日文）"
USER = form.USER
TAX = "0105556076001"
ROWS = [
    ("service_vat", "sales|*|flow-book", "accrual", ""), ("account", "revenue", "41-01", ""), ("account", f"purchase|{TAX}", "53-03-02-00", ""),
    ("party", f"purchase|{TAX}|00000|flowd76", "__new__", ""), ("department", "*", "__none__", ""), ("payment", "purchase|name:flowshop", "credit", ""),
]
EXPECT = {
    "zh": ["服务品进项税", "权责发生制", "收入科目", "新建", "不记部门", "flowshop"],
    "th": ["เกณฑ์สิทธิ", "สร้างใหม่", "ไม่ระบุแผนก", "flowshop"],
    "ja": ["新規", "flowshop"],
}
steps, judge = names.steps, names.judge


def prepare(lab, manifest):
    made = form.prepare(lab, manifest, tag_prefix="rn", extra=f"""
from pearnly_cowork.companies import service
from pearnly_cowork.push import choices
book = next(item for item in service.books(service.get(company["id"]), limit=None, each_place=True) if item["adapter"] == "express")
for kind, subject, value, label in {ROWS!r}:
    choices.record(book["connection"], book["key"], kind, subject, value, label)
extra = {{"book": book["key"]}}
frappe.db.commit()
""")
    return {**made, "count": len(ROWS), "expect": EXPECT}


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
print(json.dumps(sorted([row.kind, row.subject, row.value] for row in frappe.get_all("Cowork Express Choice",
    filters={{"connection": {params['connection']!r}}}, fields=["kind", "subject", "value"], ignore_permissions=True))))
""")
    wanted = [[kind, subject, value] for kind, subject, value, _label in ROWS]
    return [{"case": "库里：记下的归类键与值没有动", "seen": out, "ok": all(row in out for row in wanted)}]


def cleanup(lab, manifest, params):
    return form.cleanup(lab, manifest, params, extra=f"""
frappe.db.delete("Cowork Express Choice", {{"connection": {params['connection']!r}}})
frappe.db.set_value("User", {USER!r}, "language", "zh")
""")
