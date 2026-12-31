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


def keys(connection, adapter, rows, registered=()) -> dict:
    """目录里「剩下的那本」：``{账套键（目录里的写法）: 用的那本的规范键}``。``rows``：这条连接的整份目录（带会计期间、税号、分店）；
    ``registered``：登记过的账套，连同不在目录里的（`connections.pool.registered_books`）。只读。"""
    connection, adapter = str(connection or ""), str(adapter or "").strip().lower()
    home = frappe.db.get_value("Cowork ERP Connection", connection, "workspace")
    companies = frappe.get_all(COMPANY, filters={"adapter": adapter}, fields=_COMPANY_FIELDS, limit_page_length=0)  # bounded: 本租户的公司主档，几十到几百家
    policies = {workspace: current_book.policy(workspace)  # loop-query: 一个租户通常只有一个工作空间
                for workspace in {home, *(row.workspace for row in companies)} if workspace}
    years = [(name.split("|")[1], value.partition("|")[2]) for stored in policies.values() for name, value in stored.items()
             if name.startswith(_YEAR)]
    here = {_key(row.get("source_id")) for row in rows or () if isinstance(row, dict) and identity.usable(adapter, row)
            and all((row.get("attributes") or {}).get(name) for name in ("period_start", "period_end"))}
    if all(key in here for _company, key in years) and all(row["key"] in here for row in registered or () if row.get("at")):
        return {}  # 选过的、写过的都还在：不逐家算
    chosen = {company for company, _book in years}
    owners = _Owners(connection, adapter, companies)
    groups = {}
    for row in rows or ():
        subject = owners.of(row) if isinstance(row, dict) and row.get("active", True) is not False else None
        if subject:
            groups.setdefault(subject, []).append((row, identity.book(adapter, connection, row)))
    used = _Used(owners, registered, [book for group in groups.values() for _row, book in group])
    found = {}
    for subject, group in groups.items():
        company = owners.companies.get(subject)
        workspace = company.workspace if company else home
        books = [book for _row, book in group]
        for row, book in group:
            if not identity.usable(adapter, row):
                continue
            other, mine = _chosen(workspace, subject, book, books) if subject in chosen else ("", False)  # loop-query: 只有选过账套的那几家
            if other and used.moved(other):   # 选的那本换了写法、还在目录里：就是这本，或另一本还在
                other, mine = "", True
            other = other or ("" if mine else used.missing(subject, book))
            if other:
                found[str(row["source_id"])] = other
    return found


def settled(company, period, mode="") -> tuple | None:
    """这家这个月用的那本 ``(连接, 账套键)``：选过的，没选过的看最近写的；它此刻不在、只剩别的时仍回它（票停在它名下、它回来了照写，不改记
    剩下的）。说不出回 None，调用方照旧。``mode="operator"``：代录写不了的（云端 Express）按不在算。只读。"""
    from pearnly_cowork.companies import service
    from pearnly_cowork.connections import service as connections

    row = service.get(company)
    workspace = frappe.db.get_value(COMPANY, company, "workspace")
    every = service.listed_books(row, None, each_place=True)
    if mode == "operator":
        every = service.operable_sets(every)
    stored = current_book.policy(workspace)
    express = row.get("adapter") == "express"
    for connection in dict.fromkeys(item["connection"] for item in identity.covering(every, period)):
        books = [item for item in every if item["connection"] == connection]
        found = identity.covering(books, period)
        registered = connections.registered_books(connection) if express else []  # loop-query: 这家的几条连接
        used = _Used(_Owners(connection, row.get("adapter"), [row]), registered, every)
        picked = current_book.pick(workspace, row.get("identity"), f"{period}-01", found, current_book.listed_of(books))  # loop-query: 同上
        if picked and picked[0].get("away"):
            away = picked[0]["away"]
            # 选的那本换了写法、或在当初选它的那条连接上还在：就是那一处。别的连接上只是路径相同的不算（另一台电脑的 C 盘）；都不在才算不见了
            chose = {name.split("|")[3] for name, value in stored.items() if name.startswith(f"{_YEAR}{row.get('identity')}|") and value.partition("|")[2] == away}
            there = next(((item["connection"], item["key"]) for item in every if item["key"] == away and item["connection"] in chose
                          and item["connection"] != connection and item.get("writable") is not False), None)
            return used.moved(away) or there or (connection, away)
        if len(picked) == 1 and picked[0].get("recalled"):
            return connection, picked[0]["key"]
        others = {used.missing(row.get("identity"), item, period) for item in found if item.get("writable") is not False}
        if len(others) == 1 and "" not in others:
            return connection, others.pop()
    return None


def checked(picked, company, day, every) -> list:
    """没人在场时（定时任务、自动推）按单据日期选出的（`current_book.pick` 的结果）再核一次：只剩一本、公司没选过哪本，而这家这一天一直写的是
    另一本、那本不见了 → 带上 ``away``（那本的键）与 ``by_use``，调用方照「选过的那本不见了」停下，不写剩下的；就是一直写的那本带 ``last_written``。
    ``company``：公司身份；``every``：这家在这条连接上的全部账套。只有 Express 有写入登记。只读。"""
    from pearnly_cowork.connections import service as connections

    book = picked[0] if len(picked) == 1 else {}
    if not book or book.get("away") or book.get("recalled") or book.get("adapter") != "express" or not company:
        return picked
    row = frappe.db.get_value(COMPANY, {"identity": company}, _COMPANY_FIELDS, as_dict=True)
    used = _Used(_Owners(book["connection"], "express", [row] if row else []), connections.registered_books(book["connection"]), every)
    other = used.missing(company, book, day=day)
    if other:
        return [{**book, "away": other, "by_use": True}]
    return [{**book, "last_written": True}] if used.last(company, book, day=day) == book["key"] else picked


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


class _Used:
    """登记过的账套里各家最近写成的在前，对照此刻目录里的 ``books``（`identity.book` 的样子）。换了写法、文件号还是同一本的
    （``identity`` 相同）算还在；写不进的、会计期间没读到的（说不出管不管这一期，同 `account_match.listed_keys`）不算。"""

    def __init__(self, owners, registered, books):
        self.places = {book["identity"]: (book["connection"], book["key"]) for book in reversed(books)
                       if book.get("writable") is not False and book.get("period_start") and book.get("period_end")}
        self.known, self.written = {}, {}
        for row in sorted(registered or (), key=lambda item: str(item.get("at") or ""), reverse=True):
            shaped = {"source_id": row["key"], "label": row.get("label"),
                      "attributes": {**(row.get("attributes") or {}), "book_uid": row.get("uid")}}
            book = identity.book(owners.adapter, owners.connection, shaped)
            self.known[book["key"]] = book["identity"]
            subject = owners.of(shaped) if row.get("at") else ""
            if subject:
                self.written.setdefault(subject, []).append(book)

    def moved(self, key):
        """这个键登记的那本（文件号同一本）此刻在目录里换成的写法 ``(连接, 账套键)``；没换、不在回 None。"""
        place = self.places.get(self.known.get(key))
        return place if place and place[1] != key else None

    def _last(self, subject, book, period, day) -> dict:
        def covers(item):
            if not item.get("period_start") or not item.get("period_end"):
                return True
            return bool(identity.for_day([item], day) if day else identity.covering([item], period) if period else True)

        return next((item for item in self.written.get(subject) or () if _together(item, book) and covers(item)), {})

    def last(self, subject, book, period="", day="") -> str:
        """与 ``book`` 同一家、同一分店、期间有重叠的（给了 ``period`` / ``day`` 的，管得到这个月 / 这一天的）里最近写的那本的键；没写过回空串。"""
        return self._last(subject, book, period, day).get("key") or ""

    def missing(self, subject, book, period="", day="") -> str:
        """:func:`last` 那本此刻用不了 → 它的键；就是 ``book``、还用得了、没写过回空串。"""
        last = self._last(subject, book, period, day)
        return last["key"] if last and last["key"] != book["key"] and last["identity"] not in self.places else ""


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


__all__ = ["checked", "keys", "settled"]
