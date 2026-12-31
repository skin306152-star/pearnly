"""定时任务跟随公司当年账套（T1，2026-10-15）：任务记下公司主档与分店，到点按单据日期取这家公司覆盖那天的账套。

folder_intake 不导入本域（companies 依赖 folder_intake，反过来会成环），经 hooks 问这里：
- `company_of`（``cowork_task_company``）：保存任务时，所选 Express / MR.ERP 账套属于唯一一家主档 → 记下主档编号与这份账套的分店；
  对不上或多于一家回 None（任务照旧用固定账套）。补丁 `v0_0_23_folder_task_company` 给旧任务回填也用它。
- `books_of`（``cowork_task_books``）：这家公司在这条连接上的账套，给了日期只留覆盖那天的、给了分店按分店筛
  （纯规则 `identity.for_day` / `identity.for_branch`）；覆盖那天的有多份同期时，这家公司对这一组选过现用的那份就只留它
  （`current_book.remembered`，用户 2026-10-17「按公司问一次」）。主档已删回 None（任务照旧用固定账套）。

都按当前用户能用的连接上的目录现算（同 `service.books`），只读；选哪份、要不要停下由调用方定。后台推进在同一个任务里
换着负责人推（`folder_intake.pump._as` 不清本域的请求内缓存），所以每次先清掉缓存，不拿上一个人能用的连接来算。
"""
from __future__ import annotations

import frappe

from pearnly_cowork.companies import current_book, identity, left_over, service
from pearnly_cowork.companies.access import COMPANY
from pearnly_core.express_rules.targets.identity import normalize_express_account_key

FIELDS = ["name", "identity", "adapter", "seed_connection", "name_key"]


ADAPTERS = ("express", "mrerp")


def _catalog_row(connection, key):
    """这条连接（本人能用的 Express / MR.ERP 连接）目录里这份账套那一行与连接的 ERP 类型；没有回 (None, "")。"""
    adapter = next((row["adapter"] for row in service.usable_connections()
                    if row["name"] == connection and row["adapter"] in ADAPTERS), "")
    if not adapter:
        return None, ""
    return next((row for row in service.facts(connection).get("account_sets") or []
                 if isinstance(row, dict) and row.get("active", True) is not False
                 and normalize_express_account_key(row.get("source_id")) == key), None), adapter


def company_of(connection, account_set_key) -> dict | None:
    """这份账套属于哪家主档：唯一一家时 ``{"company": 编号, "branch": 这份账套的分店号（没有税号是空串）}``，
    对不上或多于一家回 None。判据同 `identity.belongs`（身份相同；或没有税号、与按名称建的主档同连接同名称键）。
    MR.ERP（2026-10-19 起）按连接 + 公司代码认，一样记下，到点按单据日期换年度库（账套报了会计期间才换，`books_of`）。"""
    connection = str(connection or "").strip()
    key = normalize_express_account_key(account_set_key)
    if not connection or not key:
        return None
    service.forget_cache()
    row, adapter = _catalog_row(connection, key)
    found = identity.company_identity(adapter, connection, row) if row else None
    if not found:
        return None
    rows = frappe.get_all(COMPANY, filters={"identity": found["key"]}, fields=FIELDS, limit_page_length=0)
    if adapter == "express" and not found["tax_id"] and found["name_key"]:
        rows += frappe.get_all(COMPANY, filters={"adapter": "express", "seed_connection": connection,
                                                 "name_key": found["name_key"]}, fields=FIELDS, limit_page_length=0)
    names = {item.name for item in rows if identity.belongs(item, adapter, connection, row)}
    if len(names) != 1:
        return None
    return {"company": names.pop(), "branch": identity.book(adapter, connection, row)["branch"]}


def own_identity(*, company="", connection="", account_set="") -> tuple | None:
    """「本公司」的 ``(税号, 名称, 主档编号)``（名称取法定名称，没有用显示名）：给了公司主档用它；否则这份账套归到的唯一一家（:func:`company_of`）。
    都没有回 None（调用方兜底用工作空间）。钩子 ``cowork_own_company``（`access.own_company`，12-14）。"""
    name = company if company and service.exists(company) else ""
    if not name and connection and account_set:
        # 推送准备、CC 列表判方向逐张调用：同一请求里同一人、同一份账套只归一次（`company_of` 每次清缓存重读目录）
        cache = getattr(frappe.local, "pearnly_own_company", None)
        if cache is None:
            cache = frappe.local.pearnly_own_company = {}
        key = (frappe.session.user, str(connection), normalize_express_account_key(account_set))
        if key not in cache:
            found = company_of(connection, account_set)
            cache[key] = found["company"] if found else ""
        name = cache[key]
    if not name:
        return None
    row = service.get(name)
    return str(row.get("tax_id") or ""), str(row.get("legal_name") or row.get("title") or ""), name


def reported_tax(*, company="", connection="", account_set="") -> list:
    """账套自己上报的税号（钩子 ``cowork_reported_tax``，识别用，只读）：给了公司主档的看它的全部账套（`service.reported_taxes`），
    没有的看这一份账套那一行。"""
    if company:
        service.forget_cache()
        return service.reported_taxes(service.get(company))
    service.forget_cache()
    row, adapter = _catalog_row(str(connection or "").strip(), normalize_express_account_key(account_set))
    found = identity.company_identity(adapter, connection, row) if row else None
    return [found["tax_id"]] if found and found["tax_id"] else []


def books_of(company, connection, day=None, branch="", *, remembered=True) -> list | None:
    """这家公司在这条连接上的账套（`identity.book` 的样子，新年度在前）；``day``（`YYYY-MM-DD`）给了只留覆盖那天的，
    ``branch`` 给了按分店筛。覆盖那天的有多份同期时按这家公司选过的现用账套只留那份（``remembered``；列「可换的账套」时
    给 False，列全这一组）；没选过时写不进的不算候选；只剩一份而选过的是别的，那份带
    ``away``（`current_book.pick`，D-222），调用方不得推它。主档不在回 None。"""
    if not service.exists(company):
        return None
    service.forget_cache()
    sets = service.books(service.get(company), None, each_place=True)
    # 取账套时可能刚补上税号、换了身份：主档重取一次，按现在的身份找选过的（D-222）
    return _narrowed(company, service.get(company), sets, connection, day, branch, remembered)


def listed_books_of(company, connection, day=None, branch="", *, remembered=True) -> list | None:
    """`books_of` 的只读版（读接口用，不补存主档税号，见 `service.listed_books`）。"""
    if not service.exists(company):
        return None
    service.forget_cache()
    row = service.get(company)
    return _narrowed(company, row, service.listed_books(row, None, each_place=True), connection, day, branch, remembered)


def _narrowed(company, row, sets, connection, day, branch, remembered) -> list | None:
    sets = [item for item in sets if item["connection"] == connection]
    listed, every = current_book.listed_of(sets), sets
    sets = identity.for_branch(sets, branch)
    if day is None:
        return sets
    if row.get("adapter") == "mrerp" and not any(item.get("period_start") for item in sets):
        # MR.ERP 年度库还没读到会计期间（这条连接 2026-10-19 之后还没刷新过账套）：说不出哪份覆盖这一天，不跟随，
        # 照旧推往任务的固定账套（不因没读到期间停下）
        return None
    found = identity.for_day(sets, day)
    if not remembered or not found:
        return found
    workspace = frappe.db.get_value(COMPANY, company, "workspace")
    return left_over.checked(current_book.pick(workspace, row.get("identity"), day, found, listed), row.get("identity"), day, every)


__all__ = ["books_of", "company_of", "listed_books_of"]
