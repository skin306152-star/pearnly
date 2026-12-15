"""MR.ERP 导入菜单与主档的服务端读取：登录、进选定的账套、打开三个导入页存下菜单选项，再读主档的可用值。

为什么要读（2026-09-28，MR.ERP 推送假成功）：导入菜单号是各公司自己的，哪几个在当前年度关联了日记账
只在导入页上看得到（规则见 `pearnly_core.mrerp.menus`）。录入提交前某类单据有多个已关联菜单、又没选过时，
要把选项给人选一次；推送时每次也会读导入页核对，读到的同样存回来（`push/mrerp/runner.py`）。
主档（部门 / 员工 / 科目等默认值，规则见 `pearnly_core.mrerp.masters`）同一次登录里读，给同一个选择弹窗用。

只读：不上传、不导入，MR.ERP 里什么都不改。与推送、目录采集共用同一把账号锁（老 PHP 单账号单会话，
并发登录会互踢）；对外请求期间不持任何行锁（读凭据一笔提交、存结果一笔提交）。
"""
from __future__ import annotations

import logging

import frappe
from frappe.utils.password import get_decrypted_password
from . import access, model, service, state
# 读取本身（纯网络）在共用层（2026-11-03 搬去，ERP 接 MR.ERP 同用一份）；本模块对外名 `read` 照旧。
from pearnly_core.mrerp.menu_read import read  # noqa: F401

logger = logging.getLogger(__name__)

JOB_TIMEOUT_SECONDS = 240
_DEFAULT_URL = "https://www.mrerp4sme.com"


def dispatch(request, *, manual):
    """`service.request_mrerp_menu` 的申请落定后排一个读取任务；同一连接同一账套只排一个，提交后可见。

    ``manual``：人点的（网页 / CC 的申请接口 `api.request_mrerp_menu`，11-11）—— 读取时先清被踢标记、这次照常登录；由调用入口显式给。"""
    from pearnly_core.transaction import queue

    # 去重撞上刚过期的旧任务补排（12-03 #9）
    queue.enqueue_once("pearnly_cowork.connections.mrerp_menu_reader.run", queue="short",
                       job_id=f"cowork-mrerp-menus::{request['connection']}::{request['account_set_key']}",
                       enqueue_after_commit=True, timeout=JOB_TIMEOUT_SECONDS,
                   connection=request["connection"], account_set_key=request["account_set_key"],
                   actor=request["actor"], manual=bool(manual))


WARM_GAP = 120  # 秒：同一条连接同一份账套用时再核的最小间隔（同 ERP `express.live.TOUCH_GAP`）
WARM_KEY = "cowork-mrerp-warm:"


def warm_soon(connection, account_set_key, actor):
    """用时再核（12-15 账套盯守，同 ERP `mrerp.masters.probe_soon` 的口径）：有人打开这份账套的 MR.ERP 选项时，会话还热就在后台
    重读一次菜单与主档默认值，读回的下次打开就是新的；没有热会话什么都不做（**不登录**，不踢会计）。:data:`WARM_GAP` 秒内只排一次。
    在 GET 请求里调（不提交），所以直接入队、不挂在提交之后。出错不影响调用方。"""
    try:
        key = f"{WARM_KEY}{connection}:{account_set_key}"
        if frappe.cache.get_value(key):
            return
        frappe.cache.set_value(key, 1, expires_in_sec=WARM_GAP)
        from pearnly_core.transaction import queue

        queue.enqueue_once("pearnly_cowork.connections.mrerp_menu_reader.run", queue="short",
                           job_id=f"cowork-mrerp-warm::{connection}::{account_set_key}", timeout=JOB_TIMEOUT_SECONDS,
                           connection=connection, account_set_key=account_set_key, actor=actor, manual=False, warm=True)
    except Exception:  # noqa: BLE001 — 只是顺手核一次
        frappe.log_error(title="Cowork MR.ERP check-at-use not queued")


def run(connection, account_set_key, actor, manual=False, warm=False):
    """后台任务入口：按申请人当前的授权读凭据 → 不持锁读 MR.ERP → 存结果。永不抛到队列。"""
    frappe.set_user(actor)
    try:
        doc = state.read(state.CONNECTION, connection)
        access.require_connection(doc, actor=actor)
        if doc.adapter != "mrerp" or not doc.enabled:
            frappe.db.rollback()
            return
        config = model.parse(doc.config_json, {})
        lease = {"system_url": str(config.get("system_url") or _DEFAULT_URL).strip(),
                 **{key: get_decrypted_password(state.CONNECTION, doc.name, "credential_" + key,
                                                raise_exception=False) or "" for key in ("username", "password")}}
    except frappe.PermissionError:
        frappe.db.rollback()
        return
    frappe.db.commit()
    # 后台任务自己不算人点的：只有排任务的入口说了是（``manual``）才算；旧任务没带这个参数照不算
    pages, fields, error, master_error = read(lease, account_set_key, manual=bool(manual), login=not warm)
    if warm and error:
        return  # 用时再核没有热会话（或这次没读成）：什么都不写，不把好的选项盖成错误
    service.observe_mrerp_menus(connection, account_set_key, pages, error=error)
    service.observe_mrerp_masters(connection, account_set_key, fields, error=error or master_error)
    frappe.db.commit()
