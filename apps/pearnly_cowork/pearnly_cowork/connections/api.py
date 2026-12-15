"""Dedicated RPCs; there is no browser snapshot-install or credential-read API."""
import frappe
from frappe import _
from . import model, mrerp_collector, mrerp_menu_reader, service
from pearnly_core.transaction import conflicts


def _call(method, *args, **kwargs):
    # This RPC owns only its local transaction. Internal callers use service
    # directly; rolling back their larger transaction here would be incorrect.
    try:
        return conflicts.attempt(method, *args, **kwargs)  # 两种冲突都整笔重来，用尽回「请稍后重试」（B ①）
    except model.ConnectionError as error:
        frappe.throw(_(error.code))


@frappe.whitelist(methods=["POST"])
def configure(workspace=None, adapter=None, request_key=None, label=None, config=None, client=None,
              users=None, name=None, expected_revision=None, enabled=True, credentials=None, all_members=None):
    # 连接也要落到一份归属上（推送目标按它解析），但界面上不让用户选：
    # 不给就挂站点内部那一份归属（见 service.configure）。
    # 参数顺序与原来一致（有调用方按位置传），只是 workspace 变成可选。
    return _call(service.configure, workspace, adapter, request_key, label, config, client,
                 users, name, expected_revision, enabled, credentials, all_members)


@frappe.whitelist(methods=["POST"])
def set_members(name, all_members=None, users=None):
    # 设置里「电脑」的「全所可用」开关与名单（ADR-021 第 6 批）：只改这两项，不升版本（见 service.set_members）
    return _call(service.set_members, name, all_members, users)


@frappe.whitelist(methods=["GET"])
def member_choices(name):
    # 「全所可用」名单能勾的人：只给管理员（见 service.member_choices）
    return _call(service.member_choices, name)


@frappe.whitelist()
def detail(name):
    return _call(service.detail, name)


@frappe.whitelist()
def targets(name):
    return _call(service.targets, name)


@frappe.whitelist()
def records(workspace=None, client=None, start=0, limit=50):
    return _call(service.records, workspace, client, start, limit)


@frappe.whitelist(methods=["POST"])
def request_refresh(name, request_key, account_set_key=None):
    result = _call(service.request_refresh, name, request_key, account_set_key)
    # MR.ERP 没有小助手来领：申请落库后由服务端采集任务去读（提交后才入队）。人点的入口（网页刷新与 CC 工具都走这里，CC 工具
    # 只在用户这一轮执行）：读取时先清被踢标记、这次照常登录（11-11）
    mrerp_collector.dispatch(result, manual=True)
    return result


@frappe.whitelist(methods=["POST"])
def ensure_account_masters(name, account_set_key, force=None):
    """选定 Express 账套时请电脑读这份账套的主档（已经在读、刚读过就不再排；不打断正在读的）。``force``：网页「重新读取」，
    读到过的也立刻再读一次（12-15）。"""
    return _call(service.ensure_account_masters, name, account_set_key,
                 force=str(force or "").strip().lower() in ("1", "true"))


@frappe.whitelist()
def refresh_status(name, request_id):
    return _call(service.refresh_status, name, request_id)


@frappe.whitelist()
def stock_acc_group(name, account_set_key):
    return _call(service.stock_acc_group, name, account_set_key)


@frappe.whitelist()
def warehouses(name, account_set_key):
    return _call(service.warehouses, name, account_set_key)


@frappe.whitelist(methods=["POST"])
def choose_stock_acc_group(name, account_set_key, acccod):
    return _call(service.choose_stock_acc_group, name, account_set_key, acccod)


@frappe.whitelist()
def mrerp_menu(name, account_set_key):
    return _call(service.mrerp_menu, name, account_set_key)


@frappe.whitelist()
def mrerp_remembered(name, account_set_key):
    return _call(service.mrerp_remembered, name, account_set_key)


@frappe.whitelist(methods=["POST"])
def choose_mrerp_menu(name, account_set_key, doc_type, idmenu):
    return _call(service.choose_mrerp_menu, name, account_set_key, doc_type, idmenu)


@frappe.whitelist(methods=["POST"])
def choose_mrerp_default(name, account_set_key, field, code):
    return _call(service.choose_mrerp_default, name, account_set_key, field, code)


@frappe.whitelist(methods=["POST"])
def request_mrerp_menu(name, account_set_key):
    request = _call(service.request_mrerp_menu, name, account_set_key)
    # 读 MR.ERP 导入页在后台做（提交后才入队）；前端按返回的申请时刻轮询 mrerp_menu。人点的入口（网页与 CC 工具，CC 工具只在
    # 用户这一轮执行）：读取时先清被踢标记、这次照常登录（11-11）
    mrerp_menu_reader.dispatch(request, manual=True)
    return {"account_set_key": request["account_set_key"], "requested_at": request["requested_at"]}
