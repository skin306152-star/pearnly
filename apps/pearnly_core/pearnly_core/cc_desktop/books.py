"""CC 桌面版共用机器通道：每台电脑够得到哪些 Express 账套（多产品共用，ADR-025）。

心跳报整份账套名单时（与 Cowork 同一份上报，经共用的 `wire.report_rules` 净化）替换这台电脑的那几行：新的建、变了的改、
没再报的删；报「没变」就不动。行上记这台电脑本机的写法（路径、Express 根目录、登记行号、文件号）与账套资料（公司、税号、
分店、会计期间、能不能写、6 个默认科目）。产品按税号 + 分店 + 日期挑账套（`for_company`），领单时位置换成领取那台电脑的写法。
"""
import json
from datetime import datetime, timedelta

import frappe

from pearnly_core.cc_desktop import contracts, documents
from pearnly_core.cc_desktop.wire import link_contracts
from pearnly_core.express_rules.targets import account_match
from pearnly_core.express_rules.targets.identity import normalize_express_account_key

BOOK = documents.BOOK
# 列给产品挑的名单里藏起「作废的旧本」（12-18，:func:`_superseded`）：报它的电脑全都这么久没心跳。与 Cowork 池目录同一个 7 天
# （`pearnly_cowork.connections.pool.SUPERSEDED_AFTER` = 待认定退出）——一周没开过的电脑写不了单，它那本只会和在线那本并排、被误选；
# 电脑一回来（心跳刷新）那本照旧列出。``last_seen_at`` 报离线（正常关机）就清空，判不了多久没来，所以按电脑行每次心跳都存一次的
# ``modified`` 认（`devices.record_report`）
SUPERSEDED_AFTER = timedelta(days=7)
FIELDS = ("name", "device", "book_key", "identity", "path", "root", "row", "uid", "label", "company", "tax_id", "branch",
          "period_start", "period_end", "next_end", "writable", "mapping")


def replace(device, raw, moment):
    """这台电脑整份上报的账套名单 → 它的账套行（只动它自己的）。有变化（新建 / 改 / 删）时告诉产品（`products.books_changed`）。"""
    fresh = {row["book_key"]: row for row in contracts.books(raw)}
    stored = {row.book_key: row for row in frappe.get_all(BOOK, filters={"device": device}, fields=list(FIELDS))}
    changed = False
    for key, row in stored.items():
        if key not in fresh:
            documents.remove(BOOK, row.name)
            changed = True
    for key, row in fresh.items():
        current = stored.get(key)
        if current is not None and contracts.same_book(current, row):
            continue
        changed = True
        values = {**row, "writable": 1 if row["writable"] else 0, "seen_at": moment}
        if current is None:
            documents.new(BOOK, frappe.generate_hash(length=20), {"device": device, **values})
        else:
            doc = frappe.get_doc(BOOK, current.name)
            doc.update(values)
            documents.persist(doc)
    if changed:
        from pearnly_core.cc_desktop import products

        products.books_changed(device)


def drop_device(device):
    for name in frappe.get_all(BOOK, filters={"device": device}, pluck="name"):
        documents.remove(BOOK, name)


def writable(device) -> dict:
    """``{book_key: 行}``：这台电脑够得到、能写的账套。"""
    rows = frappe.get_all(BOOK, filters={"device": device, "writable": 1}, fields=list(FIELDS))
    return {row.book_key: row for row in rows}


def readable(device) -> dict:
    rows = frappe.get_all(BOOK, filters={"device": device}, fields=list(FIELDS))
    return {row.book_key: row for row in rows}


def reachers(keys, *, writable_only=True) -> dict:
    """``{book_key: [电脑]}``：够得到这几份账套（能写）的电脑。"""
    keys = sorted({key for key in keys if key})
    if not keys:
        return {}
    filters = {"book_key": ["in", keys]}
    if writable_only:
        filters["writable"] = 1
    found = {}
    for row in frappe.get_all(BOOK, filters=filters, fields=["book_key", "device"]):
        found.setdefault(row.book_key, []).append(row.device)
    return {key: sorted(set(devices)) for key, devices in found.items()}


def mapping(row) -> dict:
    try:
        value = json.loads(row.get("mapping") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _devices(rows) -> dict:
    """报这些账套行的电脑 → ``(link_kind, 最近一次心跳)``（一次查询）。"""
    names = sorted({row.device for row in rows if row.device})
    if not names:
        return {}
    found = frappe.get_all(documents.DEVICE, filters={"name": ["in", names]},  # bounded: 报这几份账套的那几台电脑
                           fields=["name", "link_kind", "modified"])
    return {row.name: (row.link_kind or "", row.modified) for row in found}


def _links(rows) -> dict:
    """报这些账套行的电脑 → 各自的 ``link_kind``。"""
    return {name: link for name, (link, _seen) in _devices(rows).items()}


def _superseded(grouped, seen, now) -> set:
    """作废的旧本（12-18，「同名两本」）：报它的电脑全部 :data:`SUPERSEDED_AFTER` 没心跳，且同税号 + 分店 + 期初另有一本有电脑
    在这期间心跳过。典型：账套拷到新电脑 / 换了文件号，旧电脑没从团队删掉。只在列给产品挑的名单里藏，账套行不删、
    :func:`find` 照样按键找得到（记住的账套、在途的单不受影响）；一家只有这一本、或没有在线的另一本都不藏。``grouped``：
    ``{book_key: [行]}``；``seen``：``{电脑: 最近心跳}``。"""
    since = now - SUPERSEDED_AFTER

    def live(rows):
        return any(isinstance(seen.get(row.device), datetime) and seen[row.device] >= since for row in rows)

    def twin(rows):
        first = rows[0]
        return (first.tax_id or "", first.branch or "", str(first.period_start or ""))

    alive = {twin(rows) for rows in grouped.values() if live(rows)}
    return {key for key, rows in grouped.items() if not live(rows) and twin(rows) in alive}


def _book(rows, links):
    """同一份账套（同一个键）几台电脑各报一行：合成一份给产品看，``devices`` 是够得到它的电脑，``writable`` 任一台能写；
    ``source`` 是本地 / 云端 Express（报它的电脑全是云端那份才是 ``cloud``，共用 ``link_contracts.source_of``，12-16）；
    ``links`` 是调用方一次取回的 ``{电脑: link_kind}``（`_links`），这里不查库。"""
    first = rows[0]
    return {"source": link_contracts.source_of([links.get(row.device, "") for row in rows]),
            "key": first.book_key, "label": first.label or first.company or first.path, "company": first.company,
            "tax_id": first.tax_id, "branch": first.branch,
            "period_start": str(first.period_start or "") or None, "period_end": str(first.period_end or "") or None,
            "next_end": str(first.next_end or "") or None,
            "writable": any(row.writable for row in rows), "devices": sorted({row.device for row in rows}),
            "writers": sorted({row.device for row in rows if row.writable}), "mapping": mapping(first),
            "path": first.path, "root": first.root}


def find(key) -> dict | None:
    """这一份账套（按键）合成给产品看的样子（同 `for_company` 的每一项）；没有电脑报过它回 None。"""
    if not key:
        return None
    rows = frappe.get_all(BOOK, filters={"book_key": str(key)}, fields=list(FIELDS),  # bounded: 一份账套只有报过它的几台电脑各一行
                          order_by="device asc")
    return _book(rows, _links(rows)) if rows else None


def for_company(tax_id, branch=None, *, devices=None, now=None) -> list:
    """这家公司（税号 + 分店）的账套，一份一项；``devices`` 给了就只看这几台电脑报的。分店：只留这个分店的，公司只报过这一个
    分店号时没报分店号的（旧年度没税号的）也算（同 Cowork `companies.identity.for_branch`）。作废的旧本（:func:`_superseded`）不列。"""
    tax = "".join(ch for ch in str(tax_id or "") if ch.isdigit())
    if len(tax) != 13:
        return []
    filters = {"tax_id": tax}
    if devices is not None:
        if not devices:
            return []
        filters["device"] = ["in", sorted(devices)]
    grouped = {}
    for row in frappe.get_all(BOOK, filters=filters, fields=list(FIELDS), order_by="book_key, device"):
        grouped.setdefault(row.book_key, []).append(row)
    found = _devices([row for rows in grouped.values() for row in rows])
    links = {name: link for name, (link, _seen) in found.items()}
    hidden = _superseded(grouped, {name: moment for name, (_link, moment) in found.items()},
                         now or frappe.utils.now_datetime())
    books = [_book(rows, links) for key, rows in grouped.items() if key not in hidden]
    number = "".join(ch for ch in str(branch or "") if ch.isdigit())
    if number:
        number = number[-5:].zfill(5)
        known = {item["branch"] for item in books if item["branch"]}
        books = [item for item in books if item["branch"] == number or (not item["branch"] and known <= {number})]
    return books


def cloud_only(pairs) -> set:
    """``pairs``（(税号, 分店)）里账套全是云端 Express 报来的那几家（每本的 ``source``，12-22 代录不含云端）；没有云端电脑时不逐家查。
    税号只按数字比（同 :func:`for_company`），回的是调用方给的写法。"""
    pairs = {(str(tax or ""), str(branch or "")) for tax, branch in pairs if tax}
    digits = {tax: "".join(ch for ch in tax if ch.isdigit()) for tax, _branch in pairs}
    names = frappe.get_all(documents.DEVICE, filters={"link_kind": link_contracts.CLOUD}, pluck="name",  # bounded: 云端电脑没几台
                           limit_page_length=0) if pairs else []
    taxes = set(frappe.get_all(BOOK,  # bounded: 只看云端那几台电脑报的、这几个税号的账套
                               filters={"device": ["in", names], "tax_id": ["in", sorted(set(digits.values()))]},
                               pluck="tax_id", limit_page_length=0)) if names else set()
    out = set()
    for tax, branch in pairs:
        if digits[tax] in taxes:
            found = for_company(tax, branch)  # loop-query: 只有云端电脑报过的那几家
            if found and all(book["source"] == link_contracts.SOURCE_CLOUD for book in found):
                out.add((tax, branch))
    return out


def for_day(books, day) -> list:
    """按单据日期挑账套（与 Cowork 推送的期间硬闸、定时任务跟随公司当年账套同一条规则 `account_match.for_day`）：本年期间
    覆盖这一天的；没有就用期间含这一天的旧账套（次年段）。两份同期都回（调用方按「问一次、记住」处理）。"""
    return account_match.for_day(list(books), str(day or "")[:10],
                                 lambda item: (item.get("period_start"), item.get("period_end"), item.get("next_end")))


def canonical(device, path) -> str:
    """这台电脑的本机写法 → 账套的规范键；它没报过这个写法的回空串（同 Cowork `connections.pool.canonical`）。"""
    wanted = normalize_express_account_key(path)
    rows = frappe.get_all(BOOK, filters={"device": device}, fields=["book_key", "path"], limit_page_length=0) if wanted else []  # bounded: 一台电脑报的账套
    return next((row.book_key for row in rows if normalize_express_account_key(row.path) == wanted), "")


def spelling(device, key):
    """这台电脑对这份账套的本机写法（领单时把载荷里的位置换成它）。"""
    rows = frappe.get_all(BOOK, filters={"device": device, "book_key": key}, fields=list(FIELDS), limit=1)
    return rows[0] if rows else None
