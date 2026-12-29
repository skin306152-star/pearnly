"""选过现用账套的公司，补上「这个年度选的是哪份」（12-29 D-222，`companies.current_book.years_of`）：以后选过的那份不见了、只剩另一份时
认得出来，不拿剩下的顶替。

只补两份此刻都还在的；选过的那份已经不见了的补不出年度，照旧（到人再选一次为止）。账套目录按人能用的连接读，逐个录入用户看（最多二十个），各条连接都补。
只加不改、已经有的不动，可重跑。"""
import json

import frappe

from pearnly_cowork.companies import current_book, identity, pending, service

USERS = 20
SAVEPOINT = "current_book_years"


def execute():
    waiting = {row.name for row in frappe.get_all(current_book.WORKSPACE, filters={current_book.FIELD: ["like", "%current_book|%"]},
                                                  fields=["name"], limit_page_length=0)}
    if not waiting:
        return
    _follow_identities()
    for user in service.recipients()[:USERS]:
        try:
            with pending._as(user):
                service.forget_cache()
                found = _books()
        except Exception:
            frappe.clear_messages()
            frappe.log_error(title="Current account set years: directory unreadable", message=frappe.get_traceback()[-1500:])
            continue
        for workspace in waiting:
            _fill(workspace, found)
    service.forget_cache()


def _follow_identities() -> None:
    """按名称建、后来补过税号的公司：升级前没跟着换的选择，搬到现在的身份名下。原来的名称身份仍是某家在用的、或几家都对得上的说不准是谁选的，
    不搬；有一家出错记日志、接着下一家，不挡升级。"""
    from pearnly_cowork.history import document_policy

    rows, claims = [], {}
    for name in frappe.get_all(service.COMPANY, pluck="name", limit_page_length=0):
        row = service.get(name)  # loop-query: 升级时跑一次，公司几家到几十家
        rows.append((name, row))
        for known in identity.identities(row):
            claims.setdefault(known, []).append(name)
    for name, row in rows:
        workspace = frappe.db.get_value(service.COMPANY, name, "workspace")  # loop-query: 同上
        for old in identity.identities(row):
            if not workspace or not row.get("identity") or old == row["identity"] or claims[old] != [name]:
                continue
            frappe.db.savepoint(SAVEPOINT)  # loop-query: 同上
            try:
                document_policy.company_renamed(workspace, old, row["identity"], row.get("branch") or "")  # loop-query: 同上
            except Exception:
                frappe.db.rollback(save_point=SAVEPOINT)
                frappe.clear_messages()
                frappe.log_error(title="Current account set years: company not moved", message=frappe.get_traceback()[-1500:])


def _books() -> dict:
    """``{公司身份: [账套, ...]}``：目录里认得出公司的各行；建了主档的另按主档上的身份归一份（按名称建的主档，身份与目录现算的不同）。"""
    out = {}
    for connection, adapter, row in service._rows():
        mine = identity.company_identity(adapter, connection, row)
        if mine:
            out.setdefault(mine["key"], []).append(identity.book(adapter, connection, row))
    for company in frappe.get_all(service.COMPANY, pluck="name", limit_page_length=0):
        row = service.get(company)  # loop-query: 升级时跑一次，公司几家到几十家
        out[row.get("identity")] = service.listed_books(row, None, each_place=True)
    return out


def _fill(workspace, found) -> None:
    raw = frappe.db.get_value(current_book.WORKSPACE, workspace, current_book.FIELD, for_update=True)
    stored, added = current_book.policy(workspace), {}
    for key, books in found.items():
        added.update(current_book.years_of(key, books, stored))
    if added:
        frappe.db.set_value(current_book.WORKSPACE, workspace, current_book.FIELD,
                            json.dumps({**json.loads(raw or "{}"), **added}, sort_keys=True), update_modified=False)
