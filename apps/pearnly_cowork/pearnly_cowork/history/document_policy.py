"""这个租户对转账凭条 / 预扣税凭证选的「录入 / 不录入」（规则见 `contracts/document_policy.py`）。

Cowork 一个租户一个工作空间、不按公司隔离（用户 2026-09-26），所以记在工作空间上，整个租户一条，复核页选一次。
同一个字段另记按公司选一次的商品单入账方式（键 ``goods_posting|<公司身份>``，`contracts.document_policy`）：公司身份要按推往的
账套目录现算，由推送域（`push.application.goods_posting.choose`）核过权限后经 :func:`record` 写；两份同期账套时这家公司现用的那份
（键 ``current_book|…``）由 `assistant.pending_api`（`choose_account_set` 推成了才记、`rechoose_current_book` 改记）按
companies 现算的候选核过后经 :func:`record` 写。主档页「记住的选择」改、删这两类按公司记的项经推送域
（`push.application.goods_posting.set_company` / `forget_company`）调 :func:`record` / :func:`forget`。
只经这里写：调用方要有录入权限、能读这张票；读出的值不认得的一律当作没选过。每次写、删记一行日志（谁、哪个工作空间、
哪个键、旧值 → 新值）：口径本身不存谁 / 何时，出了问题按日志查。
记现用账套时同一次写下这一组候选当时的最新录入（``current_book_seen|…``，用户 2026-10-18 加重问）：给了就存、没给就删掉旧的
（旧标记属于上一次回答）；删现用账套时一起删。这一年选的是哪份（``current_book_year|…``，12-29 D-222）同样一起记、一起删。
"""
import json

import frappe
from frappe import _

from pearnly_cowork.access import scope
from pearnly_cowork.contracts import document_policy as rules
from pearnly_core.express_rules.contracts.history import primary_page_fields
from pearnly_cowork.history import storage

DOCTYPE = "Cowork Workspace"
FIELD = "document_policy"


def _parse(raw):
    try:
        return rules.normalize(json.loads(raw or "{}"))
    except (TypeError, ValueError):
        return {}


def read(workspace) -> dict:
    return _parse(frappe.db.get_value(DOCTYPE, workspace, FIELD)) if workspace else {}


def choose(history, value):
    """复核页点「录入 / 不录入」（CC 的 `cowork_choose_document_policy` 同一处）：按这张票的类别记下，这个租户同类以后都这样
    处理；正在等这个选择的单（推送停在 ``document_policy_needed_<类别>``）一并了结，见 :func:`_settle_waiting`。"""
    scope.require("intake")
    doc = storage.read(history)
    kind = rules.document_class(primary_page_fields(json.loads(doc.pages or "[]")))
    if not kind or value not in rules.VALUES:
        frappe.throw(_("cowork.policy.invalid"))
    record(doc.workspace, kind, value)
    return {"document_class": kind, "value": value, "settled": _settle_waiting(doc.workspace, kind, value)}


def _settle_waiting(workspace, kind, value) -> int:
    """这个租户里停在「这类单据录不录」、还没推出去的单，按刚选的了结（第 7 批 B7，2026-10-18 lab：选了不录入，凭条还挂在
    待处理里问同一句，要靠 CC 记得再推一次才离开）。不录入 → 原因记成 ``document_policy_skip_<类别>``，不推、不再列为待处理；
    录入 → 原因清掉，按没推的单等人推（复核页、CC 选完都会接着推这一张；别的那几张不替人推，推送照旧由人发起）。回了结的张数。"""
    from pearnly_cowork.history import push_state

    waiting = frappe.get_all("Cowork OCR History", filters={
        "workspace": workspace, "last_push_reason": rules.NEEDED_PREFIX + kind,
        "last_push_status": ["not in", ["pending", "success"]]}, pluck="name", limit_page_length=0)
    reason = rules.SKIPPED_PREFIX + kind if value == rules.SKIP else ""
    for name in waiting:
        push_state.record_failure(name, reason)
    return len(waiting)


def _audit(workspace, key, old, new):
    frappe.logger("pearnly.cowork.document_policy").info(
        "document_policy %s %s: %s -> %s by %s", workspace, key, old, new, frappe.session.user)


def record(workspace, key, value, *, seen="", years=(), drop=()):
    """记一项（同键覆盖）；认不出的键与值不记（`rules.normalize`）。现用账套（``current_book|…``）另按 ``seen``（这一组候选当时的
    最新录入，`companies.current_book.seen_of`）写同一组的 ``current_book_seen|…``：给了且认得就存，否则删掉旧的；``years``（`contracts.document_policy.current_book_year_key`，每条连接
    一个）同时记这一年选的是它，``drop`` 是被这次回答取代的年度键。
    调用方已核过权限。"""
    policy = _parse(frappe.db.get_value(DOCTYPE, workspace, FIELD, for_update=True))
    if rules.normalize({key: value}) != {key: value}:
        frappe.throw(_("cowork.policy.invalid"))
    _audit(workspace, key, policy.get(key), value)
    policy[key] = value
    sibling = rules.current_book_seen_key(key)
    if sibling and seen and rules.normalize({sibling: seen}) == {sibling: seen}:
        policy[sibling] = seen
    elif sibling:
        policy.pop(sibling, None)
    for replaced in drop:
        if replaced != key and replaced.startswith(rules.CURRENT_BOOK_YEAR + "|"):
            policy.pop(replaced, None)
    policy.update(rules.normalize({year: rules.current_book_year_value(key, value) for year in years if sibling}))
    frappe.db.set_value(DOCTYPE, workspace, FIELD, json.dumps(policy, sort_keys=True), update_modified=False)


def forget(workspace, key) -> int:
    """删一项（真删，下一次同样情形照旧问人；现用账套连同回答时记的最新录入一起删）；没有这一项回 0。调用方已核过权限与归属。"""
    policy = _parse(frappe.db.get_value(DOCTYPE, workspace, FIELD, for_update=True))
    if key not in policy:
        return 0
    for year in rules.current_book_year_keys(policy, key):
        policy.pop(year)
    _audit(workspace, key, policy.pop(key), None)
    policy.pop(rules.current_book_seen_key(key) or "", None)
    frappe.db.set_value(DOCTYPE, workspace, FIELD, json.dumps(policy, sort_keys=True), update_modified=False)
    return 1


def company_renamed(workspace, old, new, branch="") -> None:
    """公司身份换了（钩子 ``cowork_company_renamed``，`companies.service` 补上税号时叫）：选过的现用账套跟着换，不然查不到、写进另一本。"""
    policy = _parse(frappe.db.get_value(DOCTYPE, workspace, FIELD, for_update=True))
    moved = rules.normalize(rules.renamed(policy, old, new, branch))
    if moved != policy:
        frappe.db.set_value(DOCTYPE, workspace, FIELD, json.dumps(moved, sort_keys=True), update_modified=False)
