"""MR.ERP 推送的服务端执行：确认后排一个任务，领取 → 导入 → 回执，都经原生推送账本。

来源：旧线上 ec2e5c957e6b · `services/erp/erp_push.py::push_mrerp_history`（整理票面 → 读映射 →
本方税号锚点 → 登录 → 按票分流上传 → 逐行回执）+ `services/erp/confirmed_push_reservation.py`
（确认后的结果判定：`push.lifecycle.reserved_result` 已迁同一判据）。

与旧版的差异（新平台约束）：
  · 旧版在网页请求里同步推；这里确认后排后台任务（`short` 队列，同一记录只排一次、提交后可见），
    领取 / 回执走账本的围栏与写者锁，同一连接串行；一条结束后接着排同连接下一条待发送的记录；
  · 对外请求期间不持任何行锁（领取一笔提交、回执一笔提交）；
  · 失败分得更细：导入确认（importpc）**没发出**时的任何失败都确定没写入 → 转人工并释放锁；
    **发出之后**的异常才是结果不明（放开写者锁、这一张不自动重推，后面的照常）。旧版技术类失败一律按不明处理；
  · 成功只认回读（2026-09-28 有意变化，修 MR.ERP 假成功）：导入受理后在所选菜单列表里查到才成功，回执记 MR.ERP
    实际单号；「发票号已存在」也要在所选菜单查到才算已推过；受理了却查不到 = 结果不明（放开写者锁、不自动重推，
    同导入确认发出后异常）。菜单定不下来（要人选 / 选过的失效 / 没有已关联日记账的）在导入前停下、转人工；
    这次读到的菜单选项存回连接，给选择入口用；
  · 没发出去的自动再试（12-26，有意变化：旧版一次就转人工；两产品同一条规则 `pearnly_core.mrerp.push.again`）：连不上的共试 3 次、
    隔 1 分钟与 5 分钟，同账号的锁等不到的不计次数，都退回待发送、由 :func:`tick` 到点再排。次数同 Express 记在 ``wire_attempt``。
    导入确认发出过的不在内；
  · 银行流水佐证未接（付款判定仍按人工选择 → 票面）；
  · 交给代录的记录（``entry_mode=operator``，ADR-026 第 1 条，2026-11-03）不领、不排：由选定电脑的 CC 桌面版在网页里录；
  · 同账号互斥（ADR-026 第 8 条，2026-11-02）：账号正被 CC 桌面版代录占着时不领、照旧待发送（`account_busy`），
    不算失败、不转人工；代录放开账号（或电脑不在、租约过期）后由 :func:`tick` 再排。
"""
from __future__ import annotations

import json
import logging
from datetime import timedelta

import frappe

from pearnly_core import site_time
from pearnly_core.express_operator.contracts import is_operator
from pearnly_core.mrerp.push.readback import AMOUNT_MISMATCH
from pearnly_core.mrerp.session import lock_key
from pearnly_core.session_lock import operator_holds
from pearnly_core.transaction import conflicts, queue
from pearnly_cowork.connections import service as connections
from pearnly_core.express_rules.push import common
# 一次导入的执行（纯网络）在共用层（2026-11-03 搬去，ERP 接 MR.ERP 导入直写同用一份）；本模块对外名 `execute` 照旧。
from pearnly_core.mrerp.push.execute import execute  # noqa: F401
from pearnly_core.mrerp.push import again, recheck as mrerp_recheck
from pearnly_cowork.push import recheck
from pearnly_cowork.push.native import service as ledger
from pearnly_cowork.push.native.contracts import ReservationContext

logger = logging.getLogger(__name__)

OWNER = "server:mrerp"
RECORD = "Cowork Push Record"
JOB_TIMEOUT_SECONDS = 600


def dispatch(record):
    """确认后排一个执行任务；同一记录只排一次，提交后才可见。"""
    frappe.enqueue("pearnly_cowork.push.mrerp.runner.run", queue="short",
                   job_id=f"cowork-mrerp-push::{record}", deduplicate=True,
                   enqueue_after_commit=True, timeout=JOB_TIMEOUT_SECONDS, record=record)


def dispatch_next(connection):
    """同一连接串行：一条结束后接着排最早一条待发送的 MR.ERP 记录。"""
    # 代录记录（`entry_mode=operator`，ADR-026）由选定电脑的 CC 桌面版领，不在这里排；它们都带 ``route_device``，直写的 MR.ERP
    # 记录没有（`assistant.tools._submit_one` 只给 Express 与 MR.ERP 代录传），先在查询里排掉，再逐条按载荷核一次
    # 没到再试时候的跳过（``wire_attempt`` = 下一次是第几次，上一次的结束时刻在那次尝试上），后面到点的照排
    now = ledger.now_utc()
    rows = frappe.db.sql("""SELECT r.name, r.target_json, r.payload_json FROM `tabCowork Push Record` r
        LEFT JOIN `tabCowork Push Attempt` a ON a.name=r.active_attempt
        WHERE r.connection=%s AND r.status='pending' AND COALESCE(r.result_unknown,0)=0 AND COALESCE(r.route_device,'')=''
            AND (COALESCE(r.wire_attempt,0)<2 OR a.completed_at IS NULL OR a.completed_at<=IF(r.wire_attempt=2,%s,%s))
        ORDER BY r.created_at, r.name LIMIT 20""",
        (connection, *(now - timedelta(seconds=again.delay(attempt)) for attempt in (2, 3))), as_dict=True)
    for row in rows:
        if (json.loads(row.target_json or "{}").get("adapter")) == "mrerp" and not is_operator(row.payload_json):
            dispatch(row.name)
            return


def tick():
    """每分钟：等账号的、到点自动再试的待发送记录重新排上（同 ERP `mrerp.push.poll`）。只排队，不判过期——那是 :func:`sweep` 的事。"""
    for connection in frappe.db.sql_list("""SELECT DISTINCT r.connection FROM `tabCowork Push Record` r
            JOIN `tabCowork ERP Connection` c ON c.name=r.connection
            WHERE r.status='pending' AND COALESCE(r.result_unknown,0)=0 AND c.adapter='mrerp'"""):
        dispatch_next(connection)  # loop-query: 有待发送 MR.ERP 记录的连接，一个租户几条
    _look_again_later()


def sweep():
    """定时巡检（每 5 分钟）：队列丢了任务（worker / Redis 重启）时把待发送的重新排上；执行中途进程死掉、
    租约已过期的，按账本规则转人工 + 结果不明（`recover_expired`，放开写者锁、不自动重推）。"""
    expired = frappe.db.sql("""SELECT name FROM `tabCowork Push Record`
        WHERE status='leased' AND lease_owner=%s AND lease_expires_at<=%s""", (OWNER, ledger.now_utc()), as_dict=True)
    for item in expired:
        row = frappe.get_doc(RECORD, item.name)
        ledger.recover_expired(row.name, context=_context(row),
                               adapter=ledger.trusted_adapter_context(row.connection, OWNER, 0))
        frappe.db.commit()
        mrerp_recheck.restart(_mark(row.name))
    recheck.sweep()  # 电脑领走后没了回执、又没有别的电脑来领单的 Express 票（12-24）
    for connection in frappe.db.sql_list("""SELECT DISTINCT connection FROM `tabCowork Push Record`
            WHERE status='pending' AND COALESCE(result_unknown,0)=0"""):
        dispatch_next(connection)


def _context(row):
    return ReservationContext(row.actor, row.workspace, row.client or "", row.history,
        int(row.history_version), row.connection, row.account_key, branch=row.branch,
        binding_generation=int(row.binding_generation or 0), connection_revision=int(row.connection_revision))


def run(record):
    """后台任务入口。只处理 MR.ERP 的待发送记录；其它状态直接返回（重复排队无副作用）。"""
    row = frappe.db.get_value(RECORD, record, ["name", "status", "result_unknown", "target_json", "actor",
        "workspace", "client", "history", "history_version", "connection", "account_key", "branch",
        "binding_generation", "connection_revision"], as_dict=True)
    if not row or row.status != "pending" or row.result_unknown:
        return
    target = json.loads(row.target_json or "{}")
    if target.get("adapter") != "mrerp":
        return
    if is_operator(frappe.db.get_value(RECORD, record, "payload_json")):
        return  # 交给代录的单（ADR-026 第 1 条）：由选定电脑的 CC 桌面版在 MR.ERP 网页里录，直写一律不接
    # 以准备这张票的人执行：读凭据、核权限都按他当前的授权（撤了权就领不到）。
    frappe.set_user(row.actor)
    context, adapter = _context(row), ledger.trusted_adapter_context(row.connection, OWNER, 0)
    try:
        claim = ledger.lease(record, context=context, adapter=adapter)
        if not claim["leased"]:
            frappe.db.commit()  # 已推过被转人工，或等写者锁（持锁那条结束后会接着排）
            return
        loaded = connections.read_for_push(row.connection, row.workspace, row.client, actor=row.actor)
        secrets = connections.credentials_for_use(loaded)
        system_url = (loaded.endpoint.get("config") or {}).get("system_url") or ""
        if account_busy(system_url, secrets.get("username") or ""):
            # 同账号互斥（ADR-026 第 8 条）：这个 MR.ERP 账号正被代录批次占着 → 不领，记录照旧待发送（同写者锁「等锁」），
            # 定时巡检 / 代录放开账号后再排；这一次领取整笔撤回
            frappe.db.rollback()
            return
        if mrerp_recheck.held(lock_key(system_url, secrets.get("username") or "")):
            frappe.db.rollback()  # 前面有一条结果不明、MR.ERP 连列表都读不了：不领，照旧待发送，由 :func:`tick` 每分钟再排（同 ERP）
            return
    except ledger.LeaseUnavailable:
        frappe.db.rollback()
        return
    except (ledger.DispatchRejected, frappe.PermissionError) as error:
        frappe.db.rollback()
        reason = error.code if isinstance(error, ledger.DispatchRejected) else "companion.queue_access_revoked"
        ledger.quarantine_pending(record, context=context, adapter=adapter, reason=reason)
        frappe.db.commit()
        dispatch_next(row.connection)
        return
    frappe.db.commit()  # 领取落定、行锁释放，之后才对外请求

    today = site_time.today()
    # 要记回这一次尝试，领取时的两样一起存；发出之前就存，进程被杀、由巡检转成不明的也找得到
    kept = {"fence": claim["fence"], "token": claim["attempt_token"]}
    outcome = execute(claim["payload"], target, secrets, system_url, today, on_sent=lambda sent: mrerp_recheck.remember(_mark(record), sent, **kept))
    _remember_menus(row.connection, target.get("account_set"), outcome.get("menus"), outcome.get("masters"))
    # 记结论（④ B6，11-28）：导入已经发出、结果在 ``outcome`` 里，这一段撞冲突（1213 / 保存前比对）只整笔重来这一段，不再导入。
    # 原来不在 `retried` 里：撞一次任务就抛出，记录停在「已领」，写者锁等租约过期才放、过期后按结果不明转人工，已写进 MR.ERP 的
    # 也要人工核，同连接后面的单一直排着。被回滚的那次什么都没落（回执在保存点里，撞 1213 整笔回滚），重来是第一次回执；
    # 回执本身按 attempt_token / fence 幂等（同一次尝试再收同样的回执回原记录，`ledger.ack` / `mark_unknown` 的 replayed）。
    try:
        conflicts.retried(_conclude, record, context, adapter, claim["fence"], claim["attempt_token"], outcome)
    except (conflicts.Exhausted, conflicts.RollbackFailed):
        # 用尽：记录仍「已领」、写者锁留着（同修前），租约过期后由巡检 `sweep` 转结果不明；单号记进日志，人工核时对得上
        logger.error("[mrerp-push] outcome of %s not recorded after retries: status=%s docnum=%s", record,
                     outcome.get("status"), outcome.get("docnum") or "")
        return
    if mrerp_recheck.note(_mark(record), outcome, **kept):
        mrerp_recheck.doubt(lock_key(system_url, secrets.get("username") or ""))
    # 结果不明的系统自己先去找几次（:func:`look_again`），找不到才等人
    if outcome.get("again"):
        return  # 连不上 / 账号正忙：同连接的下一条这会儿也一样，不接着试，由 :func:`tick` 每分钟排
    dispatch_next(row.connection)


def _mark(record):
    return mrerp_recheck.key(getattr(frappe.local, "site", ""), RECORD, record)


def look_again(record):
    """（后台任务）结果不明的这一条到 MR.ERP 列表里按单号找一次（`pearnly_core.mrerp.push.recheck`，同 ERP `mrerp.push.look_again`）：
    找到就按这一次尝试的成功回执记（同迟到的回执）；没有、对不上、这个单号已记在别的推送上的不下结论，照旧等人核。不自动重推。"""
    entry = mrerp_recheck.due(_mark(record))
    row = frappe.db.get_value(RECORD, record, ["name", "status", "result_unknown", "target_json", "actor", "workspace", "client", "history",
        "history_version", "connection", "account_key", "branch", "binding_generation", "connection_revision", "active_attempt"], as_dict=True) if entry else None
    if not row or not row.result_unknown or row.status != "manual":
        return
    state = mrerp_recheck.UNREADABLE  # 中途出错的也算看过一次：不每分钟再来
    try:
        state = _look_once(record, row, entry)
    finally:
        mrerp_recheck.after(_mark(record), entry, state)


def _look_once(record, row, entry) -> str:
    frappe.set_user(row.actor)
    context, adapter, target = _context(row), ledger.trusted_adapter_context(row.connection, OWNER, 0), json.loads(row.target_json or "{}")
    try:
        loaded = connections.read_for_push(row.connection, row.workspace, row.client, actor=row.actor)
        secrets = connections.credentials_for_use(loaded)
    except (frappe.ValidationError, frappe.PermissionError):
        frappe.db.rollback()  # 撤了权、连接停了：不去看，照旧等人核
        frappe.clear_messages()
        return mrerp_recheck.UNREADABLE
    system_url = (loaded.endpoint.get("config") or {}).get("system_url") or ""
    frappe.db.commit()  # 放掉连接锁，之后才对外请求
    lease = {"system_url": system_url, "username": secrets.get("username") or "", "password": secrets.get("password") or ""}
    found = {"state": mrerp_recheck.BUSY} if account_busy(system_url, lease["username"]) else \
        mrerp_recheck.look(lease, target.get("account_set"), entry)
    if found["state"] == mrerp_recheck.FOUND and frappe.db.exists(RECORD, {"external_docnum": found["docnum"], "connection": row.connection,
                                                                           "account_key": row.account_key, "name": ["!=", record]}):
        found = {"state": mrerp_recheck.ABSENT}
    if found["state"] == mrerp_recheck.FOUND:
        outcome = {"status": "success", "docnum": found["docnum"], "reason": "", "meta": mrerp_recheck.meta_of(entry["sent"], found)}
        conflicts.retried(_conclude_found, record, context, adapter, entry["fence"], entry["token"], outcome)
    return found["state"]


def _conclude_found(record, context, adapter, fence, token, outcome):
    """人这会儿核过了、又推过了的以那边为准：锁内再核一次仍是结果不明才记。"""
    row = frappe.db.get_value(RECORD, record, ["status", "result_unknown"], as_dict=True, for_update=True)
    if not row or row.status != "manual" or not row.result_unknown:
        frappe.db.commit()
        return
    _conclude(record, context, adapter, fence, token, outcome)


def _look_again_later():
    """结果不明、到点该自己去找一次的排上（:func:`look_again`）；只看刚不明的那一小时。"""
    since = ledger.now_utc() - timedelta(seconds=mrerp_recheck.WINDOW + JOB_TIMEOUT_SECONDS)
    for record in frappe.db.sql_list("""SELECT r.name FROM `tabCowork Push Record` r JOIN `tabCowork ERP Connection` c ON c.name=r.connection
            WHERE r.status='manual' AND r.result_unknown=1 AND c.adapter='mrerp' AND COALESCE(r.route_device,'')='' AND r.updated_at>%s""", (since,)):
        if mrerp_recheck.due(_mark(record)):
            queue.enqueue_once("pearnly_cowork.push.mrerp.runner.look_again", queue="short", job_id=f"cowork-mrerp-look::{record}",
                               enqueue_after_commit=True, timeout=JOB_TIMEOUT_SECONDS, record=record)


def _conclude(record, context, adapter, fence, token, outcome):
    """把这次导入的结果记回推送账本并提交（:func:`run` 经 `conflicts.retried` 调，重来只重来这一段）。"""
    if outcome["status"] == "unknown":
        ledger.mark_unknown(record, context=context, adapter=adapter, fence=fence, attempt_token=token,
                            reason=outcome["reason"])
    elif outcome["status"] == "success" and ((outcome.get("meta") or {}).get("verify") or {}).get("state") == "mismatch":
        # 写进去了、MR.ERP 记的金额与票面不符（共用层读回核对，`mrerp.push.readback.amount_check`）：不记「已写入」，转人工；
        # 原因与记录都带 MR.ERP 单号（单已在 MR.ERP 里，改那张，别再录一张；重推同号会被「单号已存在」认领，不会多一张）
        docnum = outcome.get("docnum") or ""
        ledger.ack(record, context=context, adapter=adapter, fence=fence, attempt_token=token, success=False,
                   outcome=common.STAGE_NEEDS_REVIEW, express_docnum=docnum,
                   error=f"{AMOUNT_MISMATCH}:{docnum}", meta=outcome.get("meta"))
        frappe.db.set_value(RECORD, record, "external_docnum", docnum[:140] or None, update_modified=False)
    else:
        success = outcome["status"] == "success"
        ledger.ack(record, context=context, adapter=adapter, fence=fence, attempt_token=token, success=success,
                   outcome=common.STAGE_SUCCESS if success else again.stage(outcome),
                   express_docnum=outcome.get("docnum"), error=None if success else outcome["reason"],
                   meta=outcome.get("meta"))
    frappe.db.commit()


def release_kick(connection, workspace, client=None):
    """人在明确的推送入口点了（网页推送 / 待处理再推 `application.api.submit`、CC 推送工具 `assistant.tools`）：清掉这个 MR.ERP
    账号的「被踢」标记（`pearnly_core.mrerp.kick_mark`，11-09 风险 7），这次照常登录。自动推送（同批后续、定时巡检、自动推档位、
    文件夹定时）都不调这里，有标记时在导入入口快速失败。不是 MR.ERP 连接、读不到连接或凭据的不动（推送本身照常报原因）。

    连接照推送的规矩加锁读（`read_for_push` 只许加锁读，不加锁直接抛「先锁连接」；11-11 真站点实测：原来传 ``lock=False``，
    每次都被这条吞成「读不到」，网页推送清不掉标记）。两个调用方都在推送准备的同一事务里，准备时已锁过这条连接。"""
    from pearnly_core.mrerp import kick_mark as account_kick

    if not connection or connections.adapter_of(connection) != "mrerp":
        return False
    try:
        loaded = connections.read_for_push(connection, workspace, client)
        secrets = connections.credentials_for_use(loaded)
    except (frappe.ValidationError, frappe.PermissionError) as error:
        # 读不到：这次推送会照常报这个原因，标记留着。记一条日志，别再像 11-11 那样把调用写错悄悄吞掉
        logger.warning("[mrerp-kick] manual push could not read connection %s, mark kept: %s: %s",
                       connection, type(error).__name__, str(error)[:200])
        frappe.clear_messages()
        return False
    username = secrets.get("username") or ""
    system_url = (loaded.endpoint.get("config") or {}).get("system_url") or ""
    return bool(username) and account_kick.clear(lock_key(system_url, username))


def settled(record):
    """人刚在 MR.ERP 里核过这一条：因它排着的不用再等（`recheck.settled`，同 ERP）。"""
    mrerp_recheck.settled(_mark(record))


def account_busy(system_url, username):
    """这个 MR.ERP 账号此刻被 CC 桌面版的代录批次占着（与直写导入的短锁同一把，`session_lock.operator_holds`）。"""
    return bool(username) and operator_holds(lock_key(system_url, username))


def _remember_menus(connection, account_set, menus, masters=None):
    """把这次读到的导入页菜单选项与主档可用值存回连接（选择入口用）；存不了不影响推送结果。"""
    if not menus and not masters:
        return
    try:
        if menus:
            connections.observe_mrerp_menus(connection, account_set, menus)
        if masters:
            connections.observe_mrerp_masters(connection, account_set, masters)
        frappe.db.commit()
    except Exception:  # noqa: BLE001 — 只是给选择入口的缓存
        frappe.db.rollback()
        logger.exception("MR.ERP menu options not stored")
