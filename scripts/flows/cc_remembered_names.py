"""流程用例：ERP 版 CC 右侧栏「记住的选择」不出内部名（`cc_remembered_names_lib`，D-76）：收银日汇总的免税商品写法、费用科目、
新建的物料、小票税额、MR.ERP 的菜单与科目各记一条，三种语言都看得懂。只在实验室站点上改，收尾删掉。"""
from __future__ import annotations

import cc_remembered_names_lib as names

TITLE = "ERP 版 CC 右侧栏「记住的选择」：标题与内容都是出题时的说法，不出内部名（中文 / 泰文 / 日文）"
USER = "admin@erp.regression"
TAX = "0105556076001"
ROWS = [
    ("exempt_mode", "company", "split", "按商品免税拆开写（建议）"), ("account", f"purchase|{TAX}", "53-03-02-00", "ค่าซ่อมแซม"),
    ("item", f"purchase|{TAX}|กระดาษa4", "__new__", "กระดาษ A4"), ("vat", f"purchase|{TAX}", "claim", ""),
    ("refund", "pos_refund", "41-02", "รับคืน"), ("service_vat", "sales|*|flow-book", "accrual", ""),
    ("mrerp_menu", "purchase_expense", "68", "ซื้อ-ค่าใช้จ่าย"), ("mrerp_default", "ap_account", "2120-01", "เจ้าหนี้การค้า"),
]
EXPECT = {
    "zh": ["免税商品写法", "按商品免税拆开写", "销货退回科目", "服务品进项税", "新建", "应付科目", "采购（费用）", "Flow D76 Supplier"],
    "th": ["สินค้ายกเว้นภาษี", "แยกสินค้ายกเว้นภาษี", "บัญชีรับคืนสินค้า", "สร้างใหม่", "กระดาษ A4", "บัญชีเจ้าหนี้", "Flow D76 Supplier"],
    "ja": ["免税品の記帳", "免税品を分けて記帳", "売上返品勘定", "新規", "Flow D76 Supplier"],
}
steps, judge = names.steps, names.judge


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    made = lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_erp_portal.express import book_match, choices
language = frappe.db.get_value("User", {USER!r}, "language")
supplier = frappe.get_doc({{"doctype": "ERP Supplier", "supplier_name": "Flow D76 Supplier", "tax_id": {TAX!r}}}).insert(ignore_permissions=True)
before = {{row.name for row in choices.listing({company!r})}}
for kind, subject, value, label in {ROWS!r}:
    choices.remember({company!r}, kind, subject, value, label, book=book_match.answer_key({company!r}))
rows = [row.name for row in choices.listing({company!r}) if row.name not in before]
frappe.set_user({USER!r})
session = sessions.create(project={company!r})["id"]
frappe.db.commit()
print(json.dumps({{"language": language or "", "supplier": supplier.name, "rows": rows, "session": session}}))
""")
    return {**made, "company": company, "count": len(ROWS), "expect": EXPECT, "cases": []}


def verify(lab, manifest, params, camera_code=None):
    """显示换了说法，记下的归类键与值不动（写账规则照旧按它比对）。"""
    out = lab.python(manifest["site"], f"""
print(json.dumps(sorted([row.kind, row.subject, row.value] for row in frappe.get_all("ERP Express Choice",
    filters={{"name": ["in", {params['rows']!r}]}}, fields=["kind", "subject", "value"]))))
""")
    return [{"case": "库里：记下的归类键与值没有动", "seen": out, "ok": out == sorted([kind, subject, value] for kind, subject, value, _label in ROWS)}]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
for name in {params['rows']!r}:
    frappe.delete_doc("ERP Express Choice", name, ignore_permissions=True, force=True)
frappe.delete_doc("ERP Supplier", {params['supplier']!r}, ignore_permissions=True, force=True)
frappe.db.set_value("User", {USER!r}, "language", {params['language']!r})
frappe.set_user({USER!r})
sessions.delete({params['session']!r})
frappe.db.commit()
print("{{}}")
""")
