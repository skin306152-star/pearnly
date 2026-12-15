"""网页上传 / LINE 的票判类、出提议（数字会计员第 3 期第 4、5、10 条）：每 5 分钟的 cron 顺带扫一次（不新增云上常驻）。

**只判、只提议、不写账**（用户 12-15「网页和LINE永远要人点」）：不论公司档位，A / B 类冻结「待推送」提议，人在待处理 /
「本月」卡点了才写；C 类停下记要选的项。这里没有推送的路（`rules.action` 对网页上传 / LINE 也不会判出 push），领单时另有兜底
（`push.native.service._automation_stale`）。

- 只扫：选了 Express 去向、没人动过（``edit_count = 0``、没有推送状态 / 记录 / 原因）、识别完满 `SETTLE_MINUTES`（与「待处理」的
  `companies.pending.SETTLE_MINUTES` 同一口径，刚上传的还在路上）、近 `WINDOW_DAYS` 天、还没判过（``auto_checked_at`` 空）的票，
  每轮最多 `BATCH` 张。定时任务的票由定时任务自己判（钩子 ``cowork_push_task_histories``，push 不导入 folder_intake），不在这里。
- 以上传人身份判（录入权限照现有判据）。只判一次：判过就记 ``auto_checked_at``，扫描不再碰。
- LINE 的票落票时 ``source`` 也记 ``manual``（`ocr.execution.workflow`，已知问题），这里按 ``cowork_line`` 认不出，提议里的
  触发记成 upload；两者现在同样只提议，判定不受影响。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import frappe

from pearnly_cowork.access import scope
from pearnly_cowork.history import push_state
from pearnly_cowork.push.application import service as application
from pearnly_cowork.push.automation import rules

HISTORY = "Cowork OCR History"
CONNECTION = "Cowork ERP Connection"
SETTLE_MINUTES = 15
WINDOW_DAYS = 3
BATCH = 200
SCAN = 1000
TASK_HOOK = "cowork_push_task_histories"
LINE_SOURCE = "cowork_line"
FIELDS = ["name", "owner", "source", "push_connection", "push_account_set", "record_version", "posting_kind",
          "edit_count", "creation"]


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)


def candidates(now=None) -> list:
    """这一轮要判的票（见文件头），旧 → 新，最多 `BATCH` 张。``now``：站点时区的时间，测试环境手动触发用。"""
    now = frappe.utils.get_datetime(now) if now else frappe.utils.now_datetime()
    rows = frappe.get_all(HISTORY, filters={
        "intake_target": "express", "push_connection": ["is", "set"], "push_account_set": ["is", "set"],
        "last_push_status": ["is", "not set"], "last_push_record": ["is", "not set"],
        "last_push_reason": ["is", "not set"], "auto_checked_at": ["is", "not set"],
        "guide_rejected": 0,   # 引导卡上拒绝的单这次不入账，不自动推（`history.push_state.REJECTED_FIELD`）
        "creation": ["between", [now - timedelta(days=WINDOW_DAYS), now - timedelta(minutes=SETTLE_MINUTES)]]},
        fields=FIELDS, order_by="creation asc, name asc", limit_page_length=SCAN)
    rows = [row for row in rows if not int(row.edit_count or 0)]
    tasks = _task_histories([row.name for row in rows])
    return [row for row in rows if row.name not in tasks][:BATCH]


def _task_histories(names) -> set:
    found = set()
    for path in (frappe.get_hooks(TASK_HOOK) or []) if names else []:
        found |= set(frappe.get_attr(path)(names) or ())
    return found


@contextmanager
def _as(user):
    previous = frappe.session.user
    frappe.set_user(user)
    try:
        yield
    finally:
        frappe.set_user(previous)


def _mark(row, reason, *, cls="", tier="", proposal=None, at=None):
    push_state.record_assessment(row.name, cls=cls, tier=tier, reasons=reason, proposal=proposal,
                                 checked_at=at or _now())


def one(row) -> str:
    """判一张票、记下判定，回这一张的结局：propose / stop / no_permission / failed / skipped。不推。"""
    user = str(row.owner or "")
    if not user or user in ("Guest", "Administrator") or not scope.allowed("intake", user):
        _mark(row, "no_permission")
        frappe.db.commit()
        return "no_permission"
    trigger = rules.LINE if row.source == LINE_SOURCE else rules.UPLOAD
    with _as(user):
        frappe.db.commit()  # 判定只看不记，结束整笔回滚
        try:
            found = application.assess(row.name, row.push_connection, row.push_account_set, row.posting_kind or None,
                                       trigger=trigger)
        except (frappe.ValidationError, frappe.PermissionError) as error:
            frappe.db.rollback()
            frappe.clear_messages()
            outcome = "no_permission" if isinstance(error, frappe.PermissionError) else "failed"
            _mark(row, outcome)
            frappe.db.commit()
            return outcome
        if not found.get("assessed"):
            _mark(row, "not_express")
            frappe.db.commit()
            return "skipped"
        action, codes = found["action"], found["codes"]
        if action == rules.PUSH:  # 不会发生（`rules.action`）：万一判出来也只当提议，这里没有推送的路
            action = rules.PROPOSE
            codes = ",".join(code for code in (codes, rules.HUMAN_ONLY) if code)
        _mark(row, codes, cls=found["class"], tier=found["tier"], at=found["checked_at"],
              proposal=found["proposal"] if action == rules.PROPOSE else None)
        if action == rules.STOP and found.get("needed"):
            # 因为要人选的项停下（C 类）：同定时任务记下要选哪几类（只记原因，不改档位判断），待处理里当场能选、开始前确认卡片
            # 照这张单重判（评估第 4 节）
            push_state.record_failure(row.name, "choice_needed:" + ",".join(
                dict.fromkeys(str(item.get("kind") or "") for item in found["needed"] if item.get("kind"))))
        frappe.db.commit()
        return action


def _busy(error) -> bool:
    """等锁超时 1205、或换一笔新事务就可能过的冲突（12-02 取号等锁）：不算这张推失败。"""
    from pearnly_core.transaction import conflicts

    return conflicts.is_busy(error) or conflicts.is_conflict(error)


def _later(row) -> str:
    """撞上等锁 / 冲突（:func:`_busy`）：这次的判定清掉（``auto_checked_at`` 回空），不记 failed，下一轮照常再判。
    票上已有推送（人刚推了）的不清，照推送状态走。"""
    try:
        found = frappe.db.get_value(HISTORY, row.name, ["last_push_status", "last_push_record", "last_push_reason"],
                                    as_dict=True, for_update=True) or {}
        if not any(found.values()):
            push_state.record_assessment(row.name, cls="", tier="", reasons="", checked_at=None)
        frappe.db.commit()
    except Exception:  # noqa: BLE001 — 清不掉就留着判过的状态（留给人在待处理里推），不挡别的
        frappe.db.rollback()
        frappe.clear_messages()
    return "busy"


def run(now=None) -> dict:
    """每 5 分钟（hooks ``scheduler_events`` 的 ``*/5``）：判这一轮的票、记提议，回各结局的张数。一张出意外只记日志、不挡别的。"""
    if frappe.conf.get("pearnly_product") != "cowork":
        return {}
    counts = {}
    for row in candidates(now):
        try:
            outcome = one(row)
        except Exception as error:  # noqa: BLE001 — 见上
            frappe.db.rollback()
            frappe.clear_messages()
            if _busy(error):
                outcome = _later(row)  # loop-query: 只有这一轮撞上等锁的那几张才读一行（一轮最多 BATCH 张）
                counts[outcome] = counts.get(outcome, 0) + 1
                continue
            frappe.log_error(title="Cowork automatic push sweep failed", message=frappe.get_traceback()[-1500:])
            try:
                _mark(row, "failed")
                frappe.db.commit()
            except Exception:  # noqa: BLE001
                frappe.db.rollback()
            outcome = "failed"
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


__all__ = ["BATCH", "SETTLE_MINUTES", "WINDOW_DAYS", "candidates", "one", "run"]
