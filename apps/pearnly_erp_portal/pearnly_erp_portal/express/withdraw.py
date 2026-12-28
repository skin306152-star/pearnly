"""把还没写进 Express 的单撤下来（用户 12-22「都按建议」：等电脑时能不能撤回，两个产品的直写、代录一套）。

- 代录任务点「停止」（`operator.withdraw`）与直写「撤回」（单据的 Express 弹窗、CC 工具 ``erp_withdraw_push``）走同一段
  :func:`pull_back`，只差单据上记的原因：单据停在要人处理（「失败 · 已取消」），直写给【重试】，代录给「继续」。
- 撤回后不再写：排队中的写账件当场撤掉，领单只领排队中的；电脑正在写的记「要撤」，这一轮没写成就不再派，写成了照实记单号；
  电脑领走后没了回执、钉在原来那台上的（可能已写进去）不撤，代录停止转成结果不明、不再派；每分钟那一轮不接这个原因，晚到的后台准备在锁里见到也不排件（`push._send`），人点【重试】才从头准备（:func:`release`）。
- MR.ERP 的单不等电脑、Express 原生作废那一件撤了会留下 ERP 已作废而 Express 还在：都不给撤。
"""
import frappe
from frappe import _

from pearnly_core.assistant import direct_push
from pearnly_core.cc_desktop import jobs

from pearnly_erp_portal.express import contracts, push

WITHDRAWN, WRITING, SETTLED = "withdrawn", "writing", "settled"
WITHDRAW_MAX = 20  # 对话里一次几张：逐张锁写账件与单据、逐张回结果（同 Cowork `cowork_withdraw_push`）


def pull_back(doctype, name, reason, *, operator=False, task="") -> str:
    """撤这张单还没写进去的那一件（``operator``：代录交的；否则直写交的，另一边的不动）。回 ``withdrawn`` / ``writing``（电脑正在写，
    记下要撤）/ ``settled``（已写入、转人工含结果不明、停在别的原因、归另一边）。再撤一次回同一结果。

    先锁写账件、再锁单据（与领单同一个次序，两边抢同一件时后到的等先到的，再按最新状态判）；锁到单据时它刚换上另一件的，按那件再来一次。
    调用方提交。``task``（代录停止时给）：这一件是别的、此刻还在录的代录任务交的就不碰，回 ``withdrawn``——点停止的那个任务里没有东西要撤。"""
    if not operator and _hands_on(doctype, name):
        return SETTLED  # 开着的代录任务里、还没轮到交的：归代录，到那边停止；这里撤了，轮到时代录照样会录
    current = frappe.db.get_value(doctype, name, "ledger_job")
    for _attempt in range(2):
        job = frappe.db.get_value(jobs.JOB, current, ["status", "request_key", "reason"],  # loop-query: 最多两件
                                  as_dict=True, for_update=True) if current else None
        if job and job.status in jobs.OPEN:
            if str(job.request_key or "").startswith(push.OPERATOR_KEY) is not operator:
                return SETTLED
            if task and _others(job.request_key, task):  # loop-query: 最多两件
                return WITHDRAWN
            if jobs.maybe_written(job):
                if operator:
                    jobs.park_lost(current, reason)  # loop-query: 代录停止：不撤也不再录，停在结果不明，人点继续才回原电脑核
                return SETTLED  # 电脑领走后没了回执、钉回原来那台等它核：可能已写进 Express，撤了再写就是第二张（同 Cowork 结果不明不撤）
            if jobs.request_cancel(current, reason).get("status") != "cancelled":  # loop-query: 最多两件
                return WRITING
        row = frappe.db.get_value(doctype, name, ["status", "ledger_state", "ledger_job", "ledger_reason",  # loop-query: 同上
                                                  *push.TASK_FIELD.get(doctype, ())], as_dict=True, for_update=True) or {}
        if (row.get("ledger_job") or "") in ("", current or ""):
            break
        current = row.get("ledger_job")
    if (row.get("ledger_job") or "") not in ("", current or ""):
        return SETTLED  # 又换了一件：不清它的件号，请人再点一次
    cancelled = bool(job) and job.status == "queued"
    if not cancelled:
        if row.get("ledger_job") or row.get("ledger_state") not in (None, "", *contracts.OPEN_STATES):
            return WITHDRAWN if _is_withdrawn(row) and not operator else SETTLED  # 已写入、转人工（含结果不明）；写着时撤成的
        if not operator and not _is_withdrawn(row) and not _waits(doctype, row, row.get("ledger_task")):
            return SETTLED
    push._set(doctype, name, {"ledger_state": contracts.HELD, "ledger_job": None, "ledger_reason": reason, "ledger_needed": None})
    return WITHDRAWN


def _others(request_key, task) -> bool:
    """这一件是不是别的、此刻还在录的代录任务交的。原任务已收尾 / 失效、由 ``task`` 接手原样再排的（结果不明，`push.recheck_operator`），号里
    仍是原任务，归接手的这个。"""
    from pearnly_core.express_operator import tasks

    owner = str(request_key)[len(push.OPERATOR_KEY):].split(":", 1)[0]
    return owner != task and tasks.running(owner)


def _is_withdrawn(row) -> bool:
    return row.get("ledger_state") in (contracts.HELD, contracts.FAILED) and row.get("ledger_reason") == contracts.WITHDRAWN


def _waits(doctype, row, task=None) -> bool:
    """直写的单还没排出写账件、停在每分钟自己再试的原因上（没有能写的电脑、账套没报上来…）；归代录任务的不算。"""
    if row.get("ledger_job") or row.get("status") != push.ready(doctype) or push.task_open(task):
        return False
    return row.get("ledger_state") == contracts.QUEUED or \
        (row.get("ledger_state") == contracts.HELD and row.get("ledger_reason") in contracts.POLL_REASONS)


def _hands_on(doctype, name) -> bool:
    """这张在开着的代录任务里等着交（排着没轮到、等电脑，同 `operator.waiting_targets` 的范围；单据上的任务号要轮到时才记）。"""
    from pearnly_core.express_operator import tasks

    return tasks.awaits([*(f"{prefix}:{name}" for prefix in push.PLAN_PREFIXES.get(doctype, ())), *push.intake_ids(doctype, name)])


def shown(doctype, row, job) -> dict:
    """单据的 Express 弹窗此刻给什么：``can_withdraw``（能撤）、``withdrawing``（写着时点了撤回、还没了结）。只读；权限由调用方核。"""
    if job and job["status"] in jobs.OPEN:
        if job.get("cancel_requested"):
            return {"can_withdraw": False, "withdrawing": True}
        return {"can_withdraw": not job.get("maybe_written") and not str(job.get("request_key") or "").startswith(push.OPERATOR_KEY)
                and not _hands_on(doctype, row.name),
                "withdrawing": False}
    if job:
        return {"can_withdraw": False, "withdrawing": False}
    field = push.TASK_FIELD.get(doctype)
    task = frappe.db.get_value(doctype, row.name, field[0]) if field else None
    return {"can_withdraw": _waits(doctype, row, task) and not _hands_on(doctype, row.name), "withdrawing": False}


def _released(row) -> bool:
    """停下、那一件已经了结、点【重试】从头再写：撤回了的，和人核对过没有入账的（`push.resolve_unknown`）。"""
    return _is_withdrawn(row) or (row.get("ledger_state") == contracts.HELD and row.get("ledger_reason") == jobs.NOT_ENTERED)


def can_retry(doctype, row, job) -> bool:
    """撤回了的、核对过没有入账的单能从头再写一次；代录的那种由代录再录，不改成直写。"""
    if not _released(row) or (job and job["status"] != "cancelled"):
        return False
    if row.get("ledger_reason") != jobs.NOT_ENTERED:
        return True
    made = jobs.of_source(doctype, row.name)
    return not (made and str(made[-1].get("request_key") or "").startswith(push.OPERATOR_KEY))


def release(doctype, name) -> bool:
    """【重试】一张撤回了（或核对过没有入账）的单：锁里仍是这样的才放回排队（连点两次，第二次见已排就不动）。调用方提交后再交（`push.send`）。"""
    row = frappe.db.get_value(doctype, name, ["ledger_state", "ledger_reason"], as_dict=True, for_update=True) or {}
    if not _released(row):
        return False
    push._set(doctype, name, {"ledger_state": contracts.QUEUED, "ledger_job": None, "ledger_reason": "", "ledger_needed": None})
    return True


# ---------------- CC 工具（同 Cowork `cowork_withdraw_push`：先出允许卡，逐张撤、逐张回结果） ----------------


def _given(tool_input) -> list:
    return list(dict.fromkeys(str(item) for item in tool_input.get("documents") or [] if item))


def _asked(tool_input) -> list:
    return _given(tool_input)[:WITHDRAW_MAX]


def _found(document, tool_input) -> tuple:
    """对话里说的这张：``(种类, 名, 行, 不能撤的结论)``；只认写权限内、对话选中公司的单（同推送 `cc_tools._push_one`）。"""
    from pearnly_erp_portal.express import cc_tools

    kind, name = cc_tools._parse(document)
    row = cc_tools._row(kind, name, write=True) if kind else None
    if row is None or row == cc_tools.POS_OFF:
        return kind, name, None, direct_push.not_found(document)
    if row == cc_tools.NOT_PERMITTED:
        return kind, name, None, {"document": document, "status": "not_withdrawn", "reason": cc_tools.NOT_PERMITTED}
    refused = cc_tools._other_company(row, tool_input)
    if refused:
        return kind, name, None, cc_tools._refused(document, row, refused)
    return kind, name, row, None


def withdraw_push(tool_input) -> str:
    """撤回还在等电脑写进 Express 的单（同单据 Express 弹窗的「撤回」，`api.withdraw`）。超过一次上限的逐张回「没做」（同 Cowork）。"""
    from pearnly_erp_portal.express import api

    documents = _asked(tool_input)
    if not documents:
        frappe.throw(_("Invalid request"))
    results = []
    for document in documents:
        kind, name, row, refused = _found(document, tool_input)  # loop-query: 一次最多 WITHDRAW_MAX 张
        if refused:
            results.append(refused)
            continue
        number = _number(kind, name)  # loop-query: 同上
        try:
            view = api.withdraw(kind.doctype, name)  # loop-query: 一次最多 WITHDRAW_MAX 张，逐张锁
        except (frappe.ValidationError, frappe.PermissionError) as error:
            frappe.db.rollback()
            frappe.clear_messages()
            results.append({"document": document, "number": number, "status": "not_withdrawn", "reason": str(error)[:300]})
            continue
        if view.get("late"):  # 已不能撤（正在写、写成了、别人先动过）：说它此刻的状态
            results.append({"document": document, "number": number, "status": "not_withdrawn", "reason": _(contracts.ledger_word(view["state"], view["reason"]))})
            continue
        results.append({"document": document, "number": number, "status": "withdrawing" if view.get("withdrawing") else "withdrawn"})
    return direct_push.dumps({"results": results + direct_push.beyond(_given(tool_input), WITHDRAW_MAX, "not_withdrawn")})


def _number(kind, name) -> str:
    return str((frappe.db.get_value(kind.doctype, name, kind.number) if kind.number else "") or name)


def preview(tool_input) -> list:
    """允许卡上列的（只读）：哪几张，单号 · 对方。"""
    out = []
    for document in _asked(tool_input):
        kind, name, _row, refused = _found(document, tool_input)  # loop-query: 一次最多 WITHDRAW_MAX 张
        if refused:
            continue
        party = frappe.db.get_value(kind.doctype, name, kind.party) if kind.party else ""  # loop-query: 一次最多 WITHDRAW_MAX 张
        number = _number(kind, name)  # loop-query: 同上
        out.append({"field": _("Withdraw"), "before": "", "after": " · ".join(p for p in (number, party) if p)})
    return out


def note(tool_input) -> str:
    """卡片问句下面那一行事实：哪家公司的单。"""
    for document in _asked(tool_input):
        _kind, _name, row, refused = _found(document, tool_input)  # loop-query: 一次最多 WITHDRAW_MAX 张
        if not refused:
            return str(frappe.db.get_value("ERP Company", row.company, "company_name") or "")  # loop-query: 找到第一张就回
    return ""


__all__ = ["SETTLED", "WITHDRAWN", "WRITING", "can_retry", "note", "preview", "pull_back", "release", "shown", "withdraw_push"]
