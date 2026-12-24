"""Local preparation only; no generic dispatch, ACK or worker RPC."""
import frappe

from pearnly_cowork.push.application import conflicts, service


def _local_transaction(function, *args, **kwargs):
    """Only dedicated RPCs retry whole local transactions, with no external IO.

    MariaDB can report 1020 while replacing an older RR view with a current
    permission read, or 1213 on a deadlock. Internal orchestration must call
    service directly so this retry cannot roll back unrelated work in a larger
    caller transaction. Attempts, backoff and the final reason: `conflicts`.
    """
    return conflicts.retried(function, *args, **kwargs)


@frappe.whitelist(methods=["POST"])
def prepare(history, connection, request_key, expected_history_version, expected_connection_revision,
            account_set_key=None, catalog_request_id=None, catalog_revision=None, posting_kind=None):
    return _local_transaction(service.prepare, history, connection, request_key, expected_history_version,
        expected_connection_revision, account_set_key, catalog_request_id, catalog_revision, posting_kind)


@frappe.whitelist()
def detail(name):
    return _local_transaction(service.detail, name)


@frappe.whitelist()
def records(connection, start=0, limit=50):
    return _local_transaction(service.records, connection, start, limit)


@frappe.whitelist(methods=["POST"])
def cancel_prepared(name, expected_revision):
    return _local_transaction(service.cancel_prepared, name, expected_revision)


@frappe.whitelist(methods=["POST"])
def withdraw(name):
    """撤回已放行、还在排队的推送（录入详情页「撤回」，A 线 11-15）。"""
    return _local_transaction(service.withdraw, name)


@frappe.whitelist(methods=["POST"])
def confirm(name, expected_revision, request_key):
    """MR.ERP：确认发送（服务端直连执行）。Express 的确认走 `companion.submission.confirm`。"""
    return _local_transaction(service.confirm_server, name, expected_revision, request_key)


@frappe.whitelist(methods=["POST"])
def submit(history, connection, request_key, expected_history_version, expected_connection_revision,
           account_set_key=None, catalog_request_id=None, catalog_revision=None, posting_kind=None,
           confirm_duplicate=None):
    """复核页「提交」一张票：失败不抛，原因记在票上（列表状态图标悬浮可看）。

    `confirm_duplicate`：会计在复核页点了「仍然推送」（Express 已有同号不同内容 / 上一版还在）。
    与 CC 桌面版领单写账撞上写者锁、重来用尽时同样不抛：原因记在票上（`conflicts`）。"""
    try:
        return _local_transaction(service.submit, history, connection, request_key, expected_history_version,
            expected_connection_revision, account_set_key, catalog_request_id, catalog_revision, posting_kind,
            confirm_duplicate=_flag(confirm_duplicate), manual=True)  # 人点的推送（11-09 风险 7：清被踢标记）
    except conflicts.Exhausted as error:
        return service.submission_failed(history, str(error))


def _flag(value):
    return str(value or "").strip().lower() in {"1", "true", "yes"}


def require_intake() -> None:
    """取弹窗长选项前核的权限（`write_precheck.choice_pages`）：同提交，要有录入功能。"""
    from pearnly_cowork.access import scope

    scope.require("intake")


@frappe.whitelist()
def choices(history, connection, account_set_key=None, posting_kind=None, options=None, picked=None):
    """提交前要人选一次的项（对方档 / 存货 / 费用科目 / 付款 / 抵进项 / 部门）与可选值。

    ``options``：``"page"`` = 提交弹窗，每题自己带选项，长的只带令牌、打字时按页取（`write_precheck.choice_pages`）；``"none"`` = 页面只看
    有没有要选的，不带物料表与科目表；不给照旧整张。``picked``：弹窗里已选、还没保存的物料 ``[{kind, subject, value}]``，按它再判、
    接着要问的一并回（`service.choices_picked`，不记）。"""
    if picked:
        view = _local_transaction(service.choices_picked, history, connection, account_set_key, posting_kind, picked)
    else:
        view = _local_transaction(service.choices_view, history, connection, account_set_key, posting_kind)
    if options not in ("page", "none"):
        return view
    listed = view.get("options") or {}
    view = {**view, "options": {}}
    if view.get("effect"):
        from pearnly_core.express_rules.push import effect

        found = view["effect"]
        names = [line["name"] for line in found["lines"]]
        view["effect"] = {**effect.rows(found, found["direction"], frappe._, names), "names": names}  # 复核页直接显示的几行，按本页语言
    if options == "page":
        from pearnly_core.write_precheck import choice_pages

        view["needed"] = choice_pages.paged([service.with_options(item, listed) for item in view.get("needed") or ()],
                                            f"{history}|{connection}|{account_set_key or ''}", f"{__name__}.require_intake")
    return view


@frappe.whitelist(methods=["POST"])
def choose_goods_posting(history, value, connection=None, account_set_key=None):
    """复核页对「商品单入账方式」选「走库存 / 记费用」：这家公司以后的商品单都这样（`push.application.goods_posting`）。"""
    from pearnly_cowork.push.application import goods_posting

    return _local_transaction(goods_posting.choose, history, value, connection, account_set_key)


@frappe.whitelist(methods=["POST"])
def save_choices(history, connection, account_set_key, items):
    """记下会计选的，这份账套里同类以后自动套用。"""
    return _local_transaction(service.save_choices, history, connection, account_set_key, items)


@frappe.whitelist(methods=["POST"])
def apply_party(histories, connection, account_set_key, subject, value):
    """复核表单选了「客户编号 / 供应商编号」：这一批同一题的票都记上（各记在自己票上，不进账套记忆，12-14）。"""
    return _local_transaction(service.apply_party, histories, connection, account_set_key, subject, value)


@frappe.whitelist(methods=["POST"])
def resolve_unknown(name, entered, docnum=None):
    """结果不明的推送：会计在 ERP 里核对后标「已入账」（可填 ERP 单号）或「未入账」（之后可重推）。"""
    return _local_transaction(service.resolve_unknown, name, _flag(entered), docnum or None)


@frappe.whitelist()
def batch_department(connection, account_set_key, direction):
    """新建录入对话框「部门」这一格（12-15 按批预选，唯一声明 `connections.batch_fields`）：只读。"""
    from pearnly_cowork.push.application import batch_department

    return _local_transaction(batch_department.intake_view, connection, account_set_key, direction)


@frappe.whitelist(methods=["POST"])
def choose_batch_department(histories, connection, account_set_key, direction, department):
    """提交没记账套的票时弹窗里选的部门（12-15）记到这几张票上（`batch_department.choose_for`）。"""
    from pearnly_cowork.push.application import batch_department

    if isinstance(histories, str):
        histories = frappe.parse_json(histories)
    return _local_transaction(batch_department.choose_for, histories, connection, account_set_key, direction, department)
