"""要按月份列单的引导（两个产品的「单据」）共用的「月份」那一步。

月份以对话选择器为准：选过的这一步不问（也不进「已定」，选择器上已经写着）；没定的在卡上问一次，答了写回对话，选择器跟着变
（同代录开始前那张卡的月份题，`express_operator.guide_start.apply`）。引导开着时选择器改了月份，引擎照新的走（`run._follow_month`）。
"""
from __future__ import annotations

from typing import Any, Mapping

import frappe

APPLY = "pearnly_core.assistant.guide.months.apply"
COMPANY_NEEDED = "company_needed"   # 月份挂在公司下，没选公司的对话记不下（`guide.refused.company_needed`）


def step_of(guide: Mapping[str, Any]) -> str:
    """这项业务的月份那一步的 key；没有回空串。"""
    return next((step["key"] for step in guide.get("steps") or () if step.get("apply") == APPLY), "")


def default(ctx):
    period = str(ctx.get("period") or "")
    return {"value": period, "value_label": period, "source": "conversation", "quiet": True} if period else None


def check(ctx, value) -> str:
    return "" if ctx.get("company") else COMPANY_NEEDED


def apply(ctx, value) -> None:
    from pearnly_core.assistant import sessions

    found = frappe.db.get_value(sessions.SESSION, {"session_id": ctx["session"], "user": frappe.session.user},
                                ["project", "project_scope"], as_dict=True) or {}
    sessions.move(ctx["session"], found.get("project") or "", period=str(value), scope=found.get("project_scope") or "")


__all__ = ["APPLY", "COMPANY_NEEDED", "apply", "check", "default", "step_of"]
