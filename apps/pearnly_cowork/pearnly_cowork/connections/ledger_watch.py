"""Cowork 接上 CC 桌面版的账套盯守（评估 docs/work/2026-12-15-cc-live-watch-评估.md，主会话 12-15 审定；ERP 那一侧是
`pearnly_erp_portal.express.live`，CC 桌面版是 `companion.ledger_watch`）。

- **要电脑盯哪几本** → :func:`watch_books`：这条连接在用的账套——有账套资料（`pool.facts`，有人用到过才读）、最近
  :data:`IN_USE` 内读过的——里这台电脑够得到的（本机路径与数据根，`pool.readable_reach`）。最近读过的排前面（1.12.27 及以前的
  CC 桌面版只盯前 50 本，截掉的是最久没用的）。按电脑缓存 :data:`WATCH_TTL` 秒。
- **电脑报某几本变了** → :func:`receive`：只看 Cowork 用得上的类（:data:`KINDS`：客户、供应商、商品、仓库与设置——部门、科目、
  存货科目组都在「设置」里）；库存流水、应收不看（每开一张单都变，当场整读代价大）。其中有 Cowork 用到的三项——供应商的服务品
  进项税口径 ``srv`` / 小票抵扣口径 ``ivt``（来自进货单表）、部门用量、仓的「用过」——不随这里更新，靠下面的兜底：用到时读过
  30 分钟就补读，补读前那一次照旧用旧值（12-18 勘察，主会话定不另加读）。记下「这本账套这一刻变了」（:func:`mark`，缓存，
  不重写账套资料那一大行），在用的当场请电脑按账套读一次（`account_masters.ensure`，判定在 `account_masters.wants_read`）；
  在读时又变了的，下一拍（:func:`settle`）读完再读一次。读回的主档在心跳里当场落进账套资料（`collector.ingest`）。
- 旧机制保留兜底：所选账套 30 分钟例行上报、别的账套用到时读过 30 分钟就补读（`account_masters.REREAD_AFTER`）、网页「重新读取」。

只在已加锁的连接行上做本地读写（心跳 `companion.heartbeat._receive` 里调），不提交、不发外部请求。
"""
from datetime import datetime, timedelta

import frappe

from pearnly_core.express_rules.targets.identity import normalize_express_account_key as identity
from pearnly_core.ledger_sync import contracts as ledger
from . import pool, state

# Cowork 用得上的类：对方档、商品、仓库、设置（ISTAB 部门 / 仓库、GLACC 科目、ISACC 存货科目组、ISINFO 公司资料）
KINDS = frozenset((ledger.CUSTOMER, ledger.SUPPLIER, ledger.PRODUCT, ledger.WAREHOUSE, ledger.SETTINGS))
# 「在用」：这么久内读过（有人用到、或电脑按期上报所选账套）的账套资料才盯；没人用的账套变了不读，用到时 `wants_read` 照样认这次变化
IN_USE = timedelta(days=30)
WATCH_CACHE = "cowork-watch-books:"
WATCH_TTL = 300     # 秒：要盯哪几本按电脑缓存这么久（每分钟一拍心跳不每次查）
MARK = "cowork-ledger-changed:"
MARK_TTL = 7 * 24 * 3600   # 秒：「变了」记这么久；一周没人用的账套，下次用到时照 30 分钟补读的老规矩读


def _now():
    from . import account_masters

    return account_masters._now()


def _mark_key(connection, account) -> str:
    return f"{MARK}{connection}:{identity(account)}"


def mark(connection, account, now=None) -> None:
    """记下这本账套这一刻变了（电脑报的），只往后挪不往前挪。"""
    now = now or _now()
    last = changed_at(connection, account)
    if last is None or now > last:
        frappe.cache.set_value(_mark_key(connection, account), now.isoformat(), expires_in_sec=MARK_TTL)


def changed_at(connection, account):
    """这本账套最近一次报来变化的时刻（没有回 None）。"""
    raw = frappe.cache.get_value(_mark_key(connection, account))
    try:
        return datetime.fromisoformat(raw.decode() if isinstance(raw, bytes) else str(raw)) if raw else None
    except ValueError:
        return None


def clear(connection, account) -> None:
    frappe.cache.delete_value(_mark_key(connection, account))


def watch_books(doc, device, now=None) -> list:
    """这台电脑要盯的账套：``[{key, path, root}]``（本机写法；``key`` 是 Cowork 的规范账套键，CC 桌面版原样带回）。"""
    if doc.adapter != "express" or not device:
        return []
    cache_key = f"{WATCH_CACHE}{doc.name}:{device}"
    cached = frappe.cache.get_value(cache_key)
    if cached is not None:
        return cached
    edge = (now or _now()) - IN_USE
    rows = frappe.db.sql(pool.Q_FACTS, (doc.name,), as_dict=True)  # 有界：每条连接留的账套资料（不按份数；`pool.FACTS_IDLE` 没读过的清、合计不超 `pool.FACTS_BYTES_PER_CONNECTION`）
    keys = [row.account_key for row in rows if row.account_key and row.seen_at and row.seen_at >= edge]
    reach = pool.readable_reach(doc.name, device, keys)
    found = [{"key": key, "path": reach[key].path, "root": reach[key].root or ""} for key in keys if key in reach]
    frappe.cache.set_value(cache_key, found, expires_in_sec=WATCH_TTL)
    return found


def forget(connection) -> None:
    """要盯的账套变了（账套资料新增 / 淘汰）：这条连接的每台电脑下一拍重新算。"""
    frappe.cache.delete_keys(f"{WATCH_CACHE}{connection}:")


def receive(doc, device, raw, now=None) -> list:
    """心跳带来的 ``ledger_changes``：只认这台电脑够得到的账套、Cowork 用得上的类；记变化，在用的当场请电脑读。
    回这一拍请了读的账套键。"""
    now = now or _now()
    if doc.adapter != "express" or not raw:
        return []
    changes = ledger.express_changes(raw, pool.readable_keys(doc.name, device))
    asked = []
    for account, kinds in changes.items():  # 有界：只有这台电脑够得到、这拍报了变化的几本
        if not kinds & KINDS:
            continue
        mark(doc.name, account, now)
        if pool.facts(doc.name, account) and _read(doc, account, now):  # loop-query: 每本一次，只限这拍报了变化的几本
            asked.append(account)
    return asked


def settle(doc, device, now=None) -> list:
    """（每拍心跳）这台电脑盯着的账套里，变了、上一次请读又是在变化之前（读的时候又变了、或上次没请成）：再请读一次。
    只看缓存里有变化记号的几本；读完之后才变的才会再读，不会每拍都读。回请了读的账套键。"""
    now = now or _now()
    asked = []
    for item in watch_books(doc, device, now):
        account = item["key"]
        if changed_at(doc.name, account) is None:  # 缓存读：盯着的几本各一次
            continue
        if _read(doc, account, now):  # loop-query: 只有带变化记号、还没读的几本
            asked.append(account)
    return asked


def _read(doc, account, now) -> bool:
    """请电脑按账套读一次（判定在 `account_masters.wants_read`：变化晚于上一次请读、且没有在读的才请）。请求不绑人
    （谁够得到谁读，`refresh._yields`）。"""
    from . import account_masters

    result = account_masters.ensure(doc, account, "", now)
    return bool(result.get("requested"))


def heartbeat_step(doc, device, body, offline, now=None):
    """心跳里的这一步（`companion.heartbeat._receive`）：收变化、补读、算要盯的名单。出错不挡心跳（30 分钟例行上报与用时补读
    照样兜底），只有 1020 / 1213 这类冲突照旧整笔重来。收变化出错时名单照给（不让电脑这拍把盯守全关掉、下拍再开）。
    回要盯的名单；离线那拍、名单也算不出时回 None（回复不带这一项）。"""
    if offline:
        return None
    now = now or _now()
    _guarded("cowork_ledger_watch", lambda: (receive(doc, device, (body or {}).get("ledger_changes"), now),
                                             settle(doc, device, now)))
    return _guarded("cowork_watch_books", lambda: watch_books(doc, device, now))


def _guarded(point, work):
    from pearnly_core.transaction import conflicts

    frappe.db.savepoint(point)
    try:
        return work()
    except Exception as error:  # noqa: BLE001
        if conflicts.is_conflict(error):
            raise
        frappe.db.rollback(save_point=point)
        frappe.log_error(title="Cowork ledger watch failed", message=frappe.get_traceback()[-3000:])
        frappe.clear_messages()
        return None


def changed_since_read(doc, account) -> bool:
    """这本账套报来的变化晚于最近一次请电脑读它（`account_masters.wants_read` 用）。最近一次请读已经晚于变化的，记号清掉。"""
    changed = changed_at(doc.name, account)
    if changed is None:
        return False
    _, _, key = state.scope(identity(account), doc.adapter)
    head = state.heads(doc).get(key) or {}
    requested = None
    if head.get("request_id"):
        row = frappe.db.get_value(state.REFRESH, head["request_id"],
                                  ["connection", "connection_revision", "requested_at"], as_dict=True)
        if row and row.connection == doc.name and int(row.connection_revision or 0) == int(doc.record_revision or 0):
            requested = row.requested_at   # 别的绑定代次的旧请求不算（同 `account_masters._last_read`）
    if requested is not None and requested >= changed:
        clear(doc.name, account)
        return False
    return True


__all__ = ["IN_USE", "KINDS", "changed_at", "changed_since_read", "clear", "forget", "heartbeat_step", "mark", "receive",
           "settle", "watch_books"]
