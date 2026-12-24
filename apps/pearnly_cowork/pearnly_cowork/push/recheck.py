"""推送结果不明的票此刻怎么办，与 ERP 同一份判据（共用 `cc_desktop.wire.unknown_rules`，用户 12-24）：原来那台电脑能核的由它自己核，
核不了的才在复核页、CC 卡上问人「没有入账 / 已入账」（`push.application.service.resolve_unknown`）。

原来那台来领单时本来就会把丢在它手里的那件重发给它（`companion.transport._redeliver`）；这里只判断它此刻能不能来领、把人点过撤回的
重新放开、在没有别的电脑来领单时把过期的收回（:func:`sweep`）。
"""
import frappe

from pearnly_core.cc_desktop.wire import queue_contracts, request_contracts, unknown_rules
from pearnly_core.cc_desktop.wire.ack_rules import MAX_ATTEMPTS
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_core.transaction import conflicts
from pearnly_cowork.connections import pool as account_pool
from pearnly_cowork.push.native import service as ledger
from pearnly_cowork.push.native.contracts import ReservationContext

HISTORY = "Cowork OCR History"
FIELDS = ["name", "connection", "account_key", "status", "result_unknown", "reason", "written_by_device", "withdraw_requested",
          "history", "document_key"]


def _able(row) -> bool:
    """原来领它的那台此刻在线、认得出重发的同一件、够得到这份账套。MR.ERP 由服务端写、没有电脑，一律核不了。"""
    device = row.written_by_device or ""
    peer = (account_pool.presence(row.connection) or {}).get(device) if device else None
    if not peer or not peer.get("online"):
        return False
    return request_contracts.supports(peer.get("version") or "", queue_contracts.TASK_KEY_MIN_COMPANION) \
        and normalize_express_account_key(row.account_key) in account_pool.writable_reach(row.connection, device)


def outlet(record) -> str:
    """这条推送记录（名字）结果不明时怎么办；不是结果不明的回空串。只读。"""
    row = frappe.db.get_value(ledger.RECORD, record, FIELDS, as_dict=True) if record else None
    if not row or row.status != "manual" or not row.result_unknown:
        return ""
    # 前一次其实写成了的（人说没有入账、后来才报）：再交给电脑会写第二张，只问人
    lost, able = ledger.lost_attempts(row), row.reason == ledger.UNKNOWN_REASON and _able(row) and not ledger.written_earlier(row)
    stopped = bool(row.withdraw_requested) and lost < MAX_ATTEMPTS
    return unknown_rules.outlet(able=able, lost=lost, stopped=stopped, returned=not row.withdraw_requested and lost < MAX_ATTEMPTS)


def of_document(history) -> str:
    """这张票最近一次推送（同 :func:`outlet`）。"""
    return outlet(frappe.db.get_value(HISTORY, history, "last_push_record"))


def mark(rows) -> None:
    """录入列表的一页、详情的一张（`history.push_state.marked` 的钩子，排在 `push.unknown.mark` 后面）：结果不明的多带只读的 ``push_outlet``。"""
    for row in rows or ():
        if row.get("push_unknown"):
            row["push_outlet"] = outlet(row.get("last_push_record")) or unknown_rules.ASK  # loop-query: 停在结果不明的票，实际是个位数


def elsewhere(record, connection, account_set) -> bool:
    """这次要推往的去向与结果不明的那一条不是同一份账套（没另说账套的只比连接）。"""
    row = frappe.db.get_value(ledger.RECORD, record, ["connection", "account_key"], as_dict=True)
    return row.connection != connection or bool(
        account_set and normalize_express_account_key(account_set) != normalize_express_account_key(row.account_key))


def ask_person(record) -> None:
    """结果不明的这条不再交给原来那台核，改问人（`push.native.service.refuse_redelivery`）。调用方提交。"""
    ledger.refuse_redelivery(record)


def book(record) -> str:
    """这条推送写的是哪份账套。"""
    return frappe.db.get_value(ledger.RECORD, record, "account_key") or ""


def again(history) -> str:
    """让原来那台去核（【重试】、代录再交、对话里再推）：能核的放开、回推送记录名，那台下一次来领单就拿到同一件，不另推一次；不是结果
    不明、或它核不了的回空串。权限由调用方核；调用方提交。"""
    record = frappe.db.get_value(HISTORY, history, "last_push_record", for_update=True)
    found = outlet(record)
    if found == unknown_rules.RECHECK:
        ledger.allow_redelivery(record)
    return record if found in (unknown_rules.RECHECK, unknown_rules.CHECKING) else ""


@frappe.whitelist(methods=["POST"])
def retry(history):
    """复核页【重试】：结果不明、原来那台电脑能核的交回它去核。回这张票此刻的 ``{outlet}``；核不了了的（关了、移除了）页面照它改成问人。"""
    from pearnly_cowork.access import scope
    from pearnly_cowork.history import storage

    def change():
        doc = storage.read(history)  # 看得到才动得了（同「核对」）
        again(doc.name)
        frappe.db.commit()
        return {"outlet": of_document(doc.name)}

    scope.require("intake")
    return conflicts.attempt(change, busy=True)


def _tell_operator() -> None:
    """代录任务里还当「在录」的、其实结果不明又没有电脑能核的几张：排一次任务刷新（刷新后不再是在录，下一轮不再选中）。"""
    from pearnly_core.express_operator import feed, tasks

    rows = frappe.db.sql(f"""SELECT r.name, r.history FROM `tabCowork Push Record` r INNER JOIN `tab{tasks.DOCUMENT}` d ON d.doc_id=r.history
        WHERE r.status='manual' AND r.result_unknown=1 AND r.withdraw_requested=0 AND d.state IN %s""", (tasks.OPEN_STATES,),
        as_dict=True)  # bounded: 代录在录、停在结果不明的几张
    asks = [row.history for row in rows if outlet(row.name) == unknown_rules.ASK]  # loop-query: 同上，个位数
    if asks:
        feed.receipt(asks)
        frappe.db.commit()


def sweep() -> int:
    """定时（挂在推送已有的那次巡检里，`push.mrerp.runner.sweep`）：电脑领走后过了租约、那台又不在场的，转结果不明。原来要等别的电脑
    来领单才收回（`companion.transport._recover`），只有一台电脑、它关着时票一直停在「录入中」。已经结果不明、等着那台去核、它却关了的，
    代录任务还写着在录：叫任务再收尾一次，改成问人。都没有时只有两条按状态索引的查询。"""
    _tell_operator()
    names = frappe.db.sql_list("""SELECT name FROM `tabCowork Push Record` WHERE status='leased' AND lease_expires_at<=%s
        AND COALESCE(written_by_device,'')<>''""", (ledger.now_utc(),))  # bounded: 正领着、过了租约的
    count = 0
    for name in names:
        row = frappe.get_doc(ledger.RECORD, name)  # loop-query: 同上，逐条加锁收
        if ((account_pool.presence(row.connection) or {}).get(row.written_by_device) or {}).get("online"):  # loop-query: 同上
            continue  # 还在场：由领单那条路续租约（代录一张单可以录很久）
        context = ReservationContext(row.actor, row.workspace, row.client or "", row.history, int(row.history_version), row.connection,
                                     row.account_key, branch=row.branch, binding_generation=int(row.binding_generation or 0),
                                     connection_revision=int(row.connection_revision))
        try:
            ledger.recover_expired(name, context=context, adapter=ledger.trusted_adapter_context(row.connection, row.lease_owner, 0))  # loop-query: 同上
            frappe.db.commit()
            count += 1
        except Exception as error:  # noqa: BLE001 —— 一条坏的不拖停后面几条与这一轮别的事
            frappe.db.rollback()
            frappe.clear_messages()
            if not (conflicts.is_busy(error) or conflicts.is_conflict(error)):
                frappe.log_error(title="Lost Cowork push could not be taken back", message=f"{name}\n{frappe.get_traceback()[-1500:]}")
                frappe.db.commit()
    return count
