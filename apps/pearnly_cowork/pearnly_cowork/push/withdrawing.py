"""推送记录此刻是不是「撤回中」（12-03 NLT #8）：电脑正在写时点了撤回（`push.native.service.withdraw_pending` 记
``withdraw_requested``），这一轮写完没写进去就撤掉、写成了照实记成功。录入列表 / 详情读票时补只读的 ``push_withdrawing``，
网页据此显示「撤回中」、不再给撤回；票上存的推送状态不动（读的时候算，不写票，同 `push.express_wait`）。
"""
import frappe

RECORD = "Cowork Push Record"


def many(names) -> set:
    """``names`` 里此刻撤回中的推送记录（一次查完）。"""
    names = sorted({str(name) for name in names or () if name})
    if not names:
        return set()
    return set(frappe.get_all(RECORD, filters={"name": ["in", names], "status": ["in", ["pending", "leased"]],
                                                "withdraw_requested": 1}, pluck="name", limit_page_length=len(names)))


def mark(rows):
    """票的行（带 ``last_push_status`` / ``last_push_record``）：「录入中」且推送记录撤回中的多带 ``push_withdrawing``。"""
    pending = [row for row in rows or () if row.get("last_push_status") == "pending" and row.get("last_push_record")]
    found = many([row.get("last_push_record") for row in pending]) if pending else set()
    for row in pending:
        if row.get("last_push_record") in found:
            row["push_withdrawing"] = 1
    return rows
