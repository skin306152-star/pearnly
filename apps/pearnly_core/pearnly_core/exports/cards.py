"""工作看板表格「导出」弹窗里的几格（ERP、Cowork 两份看板同一套）：成员、标签、到期，取值同页头的筛选。纯判断。"""
from __future__ import annotations

ME, NOBODY = "__me", "__none"
OVERDUE, SOON, NO_DATE = "overdue", "soon", "none"
CHOICES = {"member": "text", "label": "text", "due": (OVERDUE, SOON, NO_DATE)}


def matches(card, *, me, today, member=None, label=None, due=None) -> bool:
    """这张卡在不在选的范围里；做完的卡不算到期（同页面 `matches`）。"""
    if member == NOBODY:
        if card["assignees"]:
            return False
    elif member and (me if member == ME else member) not in card["assignees"]:
        return False
    if label and label not in card["labels"]:
        return False
    if not due:
        return True
    if due == NO_DATE:
        return not card["due_date"]
    if not card["due_date"] or card["completed"]:
        return False
    days = (card["due_date"] - today).days
    return days < 0 if due == OVERDUE else 0 <= days <= 1


__all__ = ["CHOICES", "matches"]
