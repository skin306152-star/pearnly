"""「剩下的那本」：这家公司用的是另一本、那本此刻用不了（位置去掉了、电脑没报上来、写不进），目录里只剩这一本（D-222，12-31 真机：
LINE 打税号只对上剩下的那本就直接选上，单写进了另一本）。

选账套的地方凡是「只有一本就直接选上」「预选上次的」，都先看这里：是剩下的那本就列出来带上位置、请人点，不替人选。人自己点了照用。
只用于「要不要替人选」，不拦人选、不改记住的选择。两样依据：

- 公司选过哪本（`current_book.pick`，与定时任务、自动推同一判断）；
- 没选过的，看这家这一期最近一次写成的是哪本（账套登记上的 ``last_written_at``，登记在账套从目录消失后仍留着）：LINE 里点选的账套不记成
  公司的选择，只看上一条认不出。写过剩下的这本以后就不再问。只有 Express 有登记，MR.ERP 只看上一条。
"""
from __future__ import annotations

from datetime import date, timedelta

import frappe

from pearnly_core.express_rules.targets import account_match
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_cowork.companies import current_book, identity
from pearnly_cowork.companies.access import COMPANY
from pearnly_cowork.contracts import document_policy as policy_rules

_YEAR = policy_rules.CURRENT_BOOK_YEAR + "|"
_COMPANY_FIELDS = ["name", "identity", "workspace", "adapter", "seed_connection", "name_key"]


def keys(connection, adapter, rows, written=()) -> dict:
    """目录里「剩下的那本」：``{账套键（目录里的写法）: 用的那本的规范键}``。``rows``：这条连接的整份目录（带会计期间、税号、分店）；
    ``written``：登记上写成过的账套（`connections.pool.written_books`）。只读。"""
    connection, adapter = str(connection or ""), str(adapter or "").strip().lower()
    home = frappe.db.get_value("Cowork ERP Connection", connection, "workspace")
    companies = frappe.get_all(COMPANY, filters={"adapter": adapter}, fields=_COMPANY_FIELDS, limit_page_length=0)  # bounded: 本租户的公司主档，几十到几百家
    policies = {workspace: current_book.policy(workspace)  # loop-query: 一个租户通常只有一个工作空间
                for workspace in {home, *(row.workspace for row in companies)} if workspace}
    years = [(name.split("|")[1], value.partition("|")[2]) for stored in policies.values() for name, value in stored.items()
             if name.startswith(_YEAR)]
    here = {_key(row.get("source_id")) for row in rows or () if isinstance(row, dict) and identity.usable(adapter, row)
            and all((row.get("attributes") or {}).get(name) for name in ("period_start", "period_end"))}
    if all(key in here for _company, key in years) and all(row["key"] in here for row in written or ()):
        return {}  # 选过的、写过的都还在：不逐家算
    chosen = {company for company, _book in years}
    owners = _Owners(connection, adapter, companies)
    groups = {}
    for row in rows or ():
        subject = owners.of(row) if isinstance(row, dict) and row.get("active", True) is not False else None
        if subject:
            groups.setdefault(subject, []).append((row, identity.book(adapter, connection, row)))
    latest = _Latest(owners, written, [book for group in groups.values() for _row, book in group])
    found = {}
    for subject, group in groups.items():
        company = owners.companies.get(subject)
        workspace = company.workspace if company else home
        books = [book for _row, book in group]
        for row, book in group:
            if not identity.usable(adapter, row):
                continue
            other, mine = _chosen(workspace, subject, book, books) if subject in chosen else ("", False)  # loop-query: 只有选过账套的那几家
            other = other or ("" if mine else latest.missing(subject, book))
            if other:
                found[str(row["source_id"])] = other
    return found


def settled(company, period) -> tuple:
    """不在对话里交的票该记哪本 ``(连接, 账套键)``：这家选过的那本；只剩另一本时是那本不在的（票停在它名下、它回来了照写，不改记剩下的）。
    说不出回 None，调用方照旧。只读。"""
    from pearnly_cowork.companies import service
    from pearnly_cowork.connections import service as connections

    row = service.get(company)
    workspace = frappe.db.get_value(COMPANY, company, "workspace")
    every = service.listed_books(row, None, each_place=True)
    for connection in dict.fromkeys(item["connection"] for item in identity.covering(every, period)):
        books = [item for item in every if item["connection"] == connection]
        found = identity.covering(books, period)
        picked = current_book.pick(workspace, row.get("identity"), f"{period}-01", found, current_book.listed_of(books))  # loop-query: 这家的几条连接
        if picked and picked[0].get("away"):
            return connection, picked[0]["away"]
        if len(picked) == 1 and picked[0].get("recalled"):
            return connection, picked[0]["key"]
        mine = [item for item in found if item.get("writable") is not False]
        if len(mine) == 1 and row.get("adapter") == "express":
            latest = _Latest(_Owners(connection, "express", [row]), connections.written_books(connection), every)  # loop-query: 同上
            other = latest.missing(row.get("identity"), mine[0])
            if other:
                return connection, other
    return None


def _key(value) -> str:
    return normalize_express_account_key(value) or str(value or "")


class _Owners:
    """目录里的一行归到哪个公司身份（有主档的用主档上的，同 `identity.belongs`；没有的用这一行自己的）。"""

    def __init__(self, connection, adapter, companies):
        self.connection, self.adapter = connection, adapter
        self.companies = {row.get("identity"): row for row in companies if row.get("identity")}
        self.names = {row.get("name_key"): row.get("identity") for row in companies
                      if adapter == "express" and row.get("seed_connection") == connection and row.get("name_key") and row.get("identity")}

    def of(self, row) -> str:
        found = identity.company_identity(self.adapter, self.connection, row)
        if not found:
            return ""
        if found["key"] in self.companies or found["tax_id"]:
            return found["key"]
        return self.names.get(found["name_key"]) or found["key"]


class _Latest:
    """每家公司写成过的账套，最近的在前；``books``：此刻目录里的（`identity.book` 的样子）。换了写法、文件号还是同一本的
    （``identity`` 相同）算还在。"""

    def __init__(self, owners, written, books):
        self.usable = {book["identity"] for book in books if book.get("writable") is not False}
        self.found = {}
        for row in sorted(written or (), key=lambda item: str(item["at"]), reverse=True):
            shaped = {"source_id": row["key"], "label": row.get("label"),
                      "attributes": {**(row.get("attributes") or {}), "book_uid": row.get("uid")}}
            subject = owners.of(shaped)
            if subject:
                self.found.setdefault(subject, []).append(identity.book(owners.adapter, owners.connection, shaped))

    def missing(self, subject, book) -> str:
        """与 ``book`` 同一家、同一分店、期间有重叠的里最近写的那本用不了 → 它的键；就是 ``book``、还用得了、没写过回空串。"""
        last = next((item for item in self.found.get(subject) or () if _together(item, book)), None)
        return last["key"] if last and last["key"] != book["key"] and last["identity"] not in self.usable else ""


def _together(one, other) -> bool:
    if one.get("branch") and other.get("branch") and one["branch"] != other["branch"]:
        return False
    if not all(item.get("period_start") and item.get("period_end") for item in (one, other)):
        return True  # 有一边没读到会计期间：说不出是不是同一期，按是（多问一次，不写错）
    return other["period_start"] <= one["period_end"] and one["period_start"] <= (other.get("next_end") or other["period_end"])


def _chosen(workspace, company, book, books) -> tuple:
    """公司选过的是另一本、那本用不了 → ``(那本的键, False)``；选过的就是 ``book`` → ``("", True)``；没选过 ``("", False)``。单据日期还不知道，
    本年段、次年段各看一次，有一段是就算。"""
    listed, mine = current_book.listed_of(books), identity.for_branch(books, book.get("branch"))
    if not book.get("period_start") or not book.get("period_end"):
        # 这本没读到会计期间，按日期选不到它：这家今年选过的那本不在，就按剩下的问人
        day = str(frappe.utils.nowdate())
        years = policy_rules.current_book_years(current_book.policy(workspace), company, book.get("branch"), None, day)
        own, _before = account_match.years_around(years, day)
        return (own[1], False) if own and own[1] != book["key"] and own[1] not in listed else ("", bool(own and own[1] == book["key"]))
    days, recalled = [book["period_start"]], False
    if book.get("next_end"):
        days.append((date.fromisoformat(book["period_end"]) + timedelta(days=1)).isoformat())
    for day in days:
        found = identity.for_day(mine, day)
        if not any(item is book for item in found):
            continue
        picked = current_book.pick(workspace, company, day, found, listed)  # loop-query: 至多两段
        for item in picked:
            if item.get("away"):
                return item["away"], False
            if item.get("recalled") and item["key"] != book["key"] and item.get("writable") is False:
                return item["key"], False
            recalled = recalled or bool(item.get("recalled") and item["key"] == book["key"])
    return "", recalled


__all__ = ["keys", "settled"]
