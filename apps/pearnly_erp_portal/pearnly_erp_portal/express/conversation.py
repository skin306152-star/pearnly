"""CC 对话 / 代录任务里 ERP 的单写进哪本：本对话账套（A 线 11-12，D2：ERP 的 CC 与 Cowork 同口径）。

用户已给定的上下文是权威输入：对话的「本对话账套」（共用层 `pearnly_core.assistant.ledger`，ERP 的编号 = 账套键，provider 见
`masters.cc_projects.ledgers`）就是写入目标，不按票据日期另判、不问。写账准备（`prepare` / `stock_entry` / `pos_day`）、写账前置判定
（`precheck`）在 CC 对话里或代录任务里执行时经 :func:`wanted` 拿到这一本，交给 `target.pick(..., wanted)`。

- 不在 CC 对话里、也不在代录任务里执行（网页、LINE、每分钟重试、定时）：:func:`wanted` 回 None，照旧按票据日期选（ERP 网页 / LINE 现状）。
- 对话挂的不是这家公司、这家不用本对话账套（不接 Express）：None，照旧。
- 本对话账套未定（有可选的、没定）：回空串，`target.pick` 停在 ``ledger_needed``（写入闸先拦，问一次、用 ``pearnly_conversation_ledger`` 设）。
- 这家这个月一本可选的都没有（共用层 ``ledger.NONE``，12-05）：回 :data:`NO_LEDGER`，`target.pick` 停在「没有账套」
  （``express.account_set_missing``），判定、待处理、推送工具都如实报没有账套，不报「未选账套」（问也没得选）。
- 代录：交单时 `push.send(operator=批次)` 用 :func:`for_task` 把任务号带进来（批次信息的 ``task``，共用层 `express_operator.api.start` /
  `tasks._resubmit`），按任务会话的账套写；代录对话里的判定照对话本身的。
"""
import contextlib
import contextvars

import frappe

from pearnly_core.express_rules.push import reuse

SESSION = "Pearnly Assistant Session"
LEDGER_NEEDED = "ledger_needed"  # 同 Cowork `write_scope.LEDGER_NEEDED`
NONE = "none"  # :func:`pinned` 的 status：这家这个月一本可选的都没有（共用层 `ledger.NONE`）
# :func:`wanted` 交给 `target.pick` 的记号：本对话账套「没有」（不是账套键：键是 Express 的路径，不会是这个写法）
NO_LEDGER = "\x00no-ledger"

_TASK = contextvars.ContextVar("erp_conversation_task", default="")
# CC 引导「确定」时提交的单：提交即排直写（`push.queue`），后台那件按这段对话写（本对话账套、写入计划），不按日期另判
_SESSION = contextvars.ContextVar("erp_conversation_session", default="")
# 代录交单时把收单记录提交成单（`operator._submit_intake`）：同一请求里紧接着就按任务交代录（`push.send(operator=…)`，按任务会话的
# 本对话账套准备），提交时不再排那件提交后的后台直写准备（11-30 真机：后台那件对话外按日期选账套、抢在代录之前停在「选账套」，
# 同期只有一本时还会排出直写写账件、把代录挤成 already_queued）
_HANDING_IN = contextvars.ContextVar("erp_operator_handing_in", default=False)


@contextlib.contextmanager
def for_task(task):
    """这个范围里按代录任务 ``task`` 的会话取本对话账套（任务号空时不变）。"""
    token = _TASK.set(str(task or "") or _TASK.get())
    try:
        yield
    finally:
        _TASK.reset(token)


@contextlib.contextmanager
def for_session(session_id):
    """这个范围里提交的单排直写时带上这段对话（`push.queue` 交给后台的 `push.send`）；空不变。"""
    token = _SESSION.set(str(session_id or "") or _SESSION.get())
    try:
        yield
    finally:
        _SESSION.reset(token)


@contextlib.contextmanager
def operator_handing_in():
    """这个范围里提交的单由代录随后交单（`push.queue` 只标「排队中」、不排提交后的后台直写准备）。"""
    token = _HANDING_IN.set(True)
    try:
        yield
    finally:
        _HANDING_IN.reset(token)


def task() -> str:
    """:func:`for_task` 带着的代录任务号（不在代录交单里回空串）。"""
    return _TASK.get()


def operating() -> bool:
    """此刻是代录：代录交单带着任务号，或在代录任务的对话里判定。"""
    sid = "" if _TASK.get() else session()
    return bool(_TASK.get() or (sid and frappe.db.get_value(SESSION, {"session_id": sid}, "operator_task")))


def handing_in() -> bool:
    """:func:`operator_handing_in` 范围里（代录交单正在提交收单记录）。"""
    return _HANDING_IN.get()


def carried() -> str:
    """:func:`for_session` 带着的对话（没有回空串）：只有它会被交给后台的写账任务。"""
    return _SESSION.get()


def session() -> str:
    """CC 此刻执行工具的那段对话（不在对话里回空串）；后台写账任务里是提交时带过来的那段（:func:`for_session`）。"""
    return str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or "") or _SESSION.get()


def _conversation_of(task):
    """:func:`_read_conversation`；一批单一起判定时只取一次（只读）。"""
    return reuse.once(("erp_conversation", task, session()), lambda: _read_conversation(task))


def _read_conversation(task):
    """(对话挂的公司, 本对话账套 `ledger.current` 的样子或 None)：代录任务按任务的会话，否则按此刻的对话；都不在回 ("", None)。"""
    from pearnly_core.assistant import ledger, projects

    if task:
        project = frappe.db.get_value(SESSION, {"operator_task": task}, "project") or ""
        return project, ledger.of_task(task) if project else None
    sid = session()
    if not sid:
        return "", None
    project = projects.of_session(sid)[0]
    return project, ledger.of_session(sid) if project else None


def pinned(company_row, task=None) -> dict | None:
    """这家公司此刻的本对话账套：``{"status": "set" | "needed" | "none", "key", "label", "options"}``；不在对话 / 代录里、对话挂的
    不是这家、这家不用本对话账套回 None（照旧按日期）。``none``：一本可选的都没有（``key`` 空，调用方先认它，再按 ``key`` 空当未定）。"""
    row = company_row or {}
    company = str((row.get("name") if hasattr(row, "get") else getattr(row, "name", "")) or "")
    if not company:
        return None
    project, found = _conversation_of(str(task or _TASK.get() or ""))
    if project != company:
        return None
    if not found:
        # 对话 / 代录任务挂的就是这家，却解析不出本对话账套（读出错、账套名单一时读不到）：这家接 Express 就当「未定」停下
        # （`target.pick` → ``ledger_needed``），不退回按单据日期另选、另问账套（11-30 云端真机：开始卡问账套、推荐了现用的空模板）。
        # 不接 Express 的公司（MR.ERP、纯 ERP）本来就不用本对话账套，照旧
        if frappe.db.get_value("ERP Company", company, "express_enabled"):
            return {"status": "needed", "key": "", "label": "", "options": []}
        return None
    if found.get("missing"):
        # 对话选定的那本此刻没连上（共用层 `ledger.resolved` 的 ``missing``，位置去掉、电脑不再报）：仍按它交给 `target.pick`，
        # 不在名单里 → 停在「没有账套」、单上记这一本（`push.queue`），待处理照「对话中选定的账套未连接」说；之后对话外的重试、
        # 名单变化重判也只认它，回来了就写进它——不换成剩下的那本（12-04 拼车 O2：写进了 B）
        return {"status": "set", "key": str(found["missing"]), "label": "", "options": list(found.get("options") or ()),
                "missing": True}
    if found.get("status") == NONE:
        return {"status": NONE, "key": "", "label": "", "options": []}
    key = str(found.get("id") or "") if found.get("status") == "set" else ""
    return {"status": "set" if key else "needed", "key": key, "id": key, "label": str(found.get("label") or ""),
            "options": list(found.get("options") or ()), **({"placed": found["placed"]} if found.get("placed") else {})}


class Placed(str):
    """:func:`wanted` 回的账套键，是系统按对话月份自动摆上的、没人选过（D-315）：`target.pick` 写之前按单据日期再核一次（:meth:`fits`）。
    它会随单据内容带着走（`contracts.CONVERSATION_BOOK`），表单判定要整份复制，复制出来的仍是它。"""

    def __new__(cls, key, pin=None):
        made = super().__new__(cls, key)
        made.pin = pin
        return made

    def fits(self, day) -> bool:
        from pearnly_core.assistant import ledger

        return ledger.fits(self.pin, day)


def key_of(pin) -> str:
    """:func:`pinned` 的账套键；系统自动摆上的包成 :class:`Placed`。"""
    return Placed(pin["key"], pin) if pin.get("key") and pin.get("placed") else pin["key"]


def none(pin) -> bool:
    """:func:`pinned` 的结果是不是「没有账套」（一本可选的都没有）。"""
    return bool(pin) and pin.get("status") == NONE


def wanted(company_row, task=None):
    """交给 `target.pick` 的 ``wanted``：None 照日期选；账套键；空串 = 本对话账套未定；:data:`NO_LEDGER` = 没有账套。"""
    pin = pinned(company_row, task)
    if pin is None:
        return None
    return NO_LEDGER if none(pin) else key_of(pin)


def began(company_row, task=None):
    """本对话账套已定了这家公司的一本时，这段对话（代录：任务那段）开始的时刻；没定、不在对话里回 None。"""
    pin = pinned(company_row, task)
    if not pin or pin["status"] != "set" or not pin["key"]:
        return None
    where = {"operator_task": str(task or _TASK.get())} if task or _TASK.get() else {"session_id": session()}
    return frappe.db.get_value(SESSION, where, "creation")


# 单据 ``ledger_book_from``：``ledger_book`` 是建单那一刻的本对话账套（只由 `push.queue` 写，12-02 单上记账套兜底）；空 = 没有来由
# （准备停下 / 排件时按日期写上的，重试时不算数）
FROM_CONVERSATION = "conversation"


def recorded(row) -> str:
    """单上记的本对话账套键：``ledger_book_from`` 是对话定的才回 ``ledger_book``，按日期写上的、没记的回空串。"""
    if not row:
        return ""
    field = row.get if hasattr(row, "get") else lambda key: getattr(row, key, None)
    return str(field("ledger_book") or "") if field("ledger_book_from") == FROM_CONVERSATION else ""


def recorded_for(row, company_row) -> str:
    """单上记的本对话账套（:func:`recorded`）；没记、但这张单归一个代录任务（``ledger_task``，代录交单时记下）时，用那个任务那段对话的
    账套（:func:`pinned`，按任务找会话）。代录交单不经 `push.queue`，单上不记 ``ledger_book``：原来在没有对话上下文的地方（出卡片、
    后台）准备这张单就按日期另挑、出「这家这一年用哪套」的题，答题时又按对话判、不再问，整批回「没记下」（12-16 云端真机）。"""
    key = recorded(row)
    if key or not row or not company_row:
        return key
    field = row.get if hasattr(row, "get") else lambda name: getattr(row, name, None)
    task = str(field("ledger_task") or "")
    if not task:
        return ""
    pin = pinned(company_row, task)
    return key_of(pin) if pin and pin.get("status") == "set" and pin.get("key") else ""


def wanted_for(company_row, recorded_key="", task=None):
    """准备一张单时交给 `target.pick` 的 ``wanted``，所有写账准备同一顺序：此刻在 CC 对话 / 代录任务里 → 本对话账套（:func:`wanted`）；
    否则单上记的本对话账套（:func:`recorded`，对话外的每分钟重试、「再写一次」、答题后重准备都写对话那本，不按日期另挑）；
    都没有 → None（按单据日期，网页 / LINE 建的单与旧单照旧）。"""
    found = wanted(company_row, task)
    if found is not None:
        return found
    return recorded_key or None   # 原样给：代录任务那段对话里系统摆上的那本仍是 :class:`Placed`，写之前还要按单据日期核


__all__ = ["Placed", "began", "key_of", "FROM_CONVERSATION", "LEDGER_NEEDED", "NONE", "NO_LEDGER", "carried", "for_session", "for_task", "handing_in", "none",
           "operator_handing_in", "pinned", "recorded", "recorded_for", "session", "task", "wanted", "wanted_for"]


def guide_ledger(session_id, project=None):
    """引导菜单按账本过滤（共用 `assistant.guide.registry.ledger_of` 调，hooks ``pearnly_guide_ledger``）：这段对话挂的公司账本是
    哪一种——MR.ERP（`mrerp.push.handles`）、Express（公司开了 Express）、都没接回 ``"none"``；还没挂公司回 ``"no_company"``
    （只出不挑账本的业务）。
    本地 / 云端 Express 现在分不出（云端还没接），一律按本地；声明里两种都写的业务不受影响。
    ``project``：还没有对话的新建页首页选的公司（共用层已核过本人能用）；有对话号时按对话挂的公司。"""
    from pearnly_core.assistant import projects
    from pearnly_erp_portal.mrerp import push as mrerp_push

    company = projects.of_session(session_id)[0] if session_id else str(project or "")
    if not company:
        return "no_company"
    if mrerp_push.handles(company):
        return "mrerp"
    if frappe.db.get_value("ERP Company", company, "express_enabled"):
        return "express_local"
    return "none"

