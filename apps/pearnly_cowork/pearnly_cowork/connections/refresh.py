"""Local Express refresh leases; a wire request ID is a single-lease handle.

No external call, commit, retry or reverse dependency on Companion. The caller
holds Connection then its authenticated Credential throughout this transaction.

Several computers share an Express connection (ADR-021, plan 2.7). A computer is an
opaque device string handed in by Companion (`member.Member`):

- an account-set read is leased to the first computer that reaches that account
  set and comes to lease (the masters of an account set are shared facts of the
  connection, not the requester's own work: ADR-021 decision 54, user 10-16);
- a whole-directory read (``@endpoint``) gives each computer that reports within
  :data:`JOIN_SECONDS` its own child lease (``parent_request``); every child that
  comes back refreshes that computer's reach and republishes the union directory.
  The request completes when every computer of the pool has come back, or the join
  window is over and every child that joined is done; an expired child is not a
  failure (that computer keeps its previous reach);
- a lease belongs to its computer (``lease_device``): another computer's report
  never fails it, only the same computer reporting with another key does.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import frappe
from frappe import _
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_core.cc_desktop.wire import route_contracts
from pearnly_core.cc_desktop.wire.request_contracts import full_catalog
from . import access, model, pool, state

LEASE_SECONDS = 900
# 整目录读：请求后（第一台电脑领到起）这么久内来报到的电脑各领一份子租约
JOIN_SECONDS = 120
# 读这台电脑上任一份账套（不只是它当前选的那份）的完整主档：科目表、商品、客户、供应商、部门、存货科目组。
# 按单个账套读（`projection_refresh.collect_account`）从 1.2.3 起读完整目录，供应商与部门从 1.3.0 起才报；
# 更早的 CC 桌面端只把它选的那份交给它读，其他账套的请求留着、照实告诉用户要升级（`account_masters`）。
ANY_ACCOUNT_SET_MIN_VERSION = "1.3.0"


def version_tuple(value):
    try:
        return tuple(int(part) for part in str(value or "").strip().split("."))
    except ValueError:
        return (0,)


def reads_any_account_set(version):
    """这个版本的 CC 桌面端能读它当前选的账套以外的账套。"""
    return bool(str(version or "").strip()) and version_tuple(version) >= version_tuple(ANY_ACCOUNT_SET_MIN_VERSION)


def newer_readers(found, presence, names) -> list:
    """这份账套的目录（``found``：`pool.facts`）是旧版 CC 报的、而 ``names`` 里已经有新版的电脑：那几台（该由它们重读）；不用重读回空表。"""
    if not found or full_catalog(found.get("_catalog_version")):
        return []
    return [name for name in names if full_catalog((presence.get(name) or {}).get("version"))]


# 结束满这么久的请求每天删（:func:`prune`）；每个范围最近的一次（连接的范围指针指着的）永远留
KEEP_FINISHED = timedelta(days=30)
PRUNE_BATCH = 500
PRUNE_LIMIT = 10000


def prune(now=None):
    """（每天）结束满 :data:`KEEP_FINISHED` 的读取请求删掉，一次最多 :data:`PRUNE_LIMIT` 条，删不完明天接着删。

    指针只会指向新建的请求，此刻没被指着的以后也不会再被指着，所以不用锁连接（不挡电脑心跳）。指针读不懂的连接一条不删。
    时刻是 UTC：没记完成时刻的老记录按最后改动时间算，差几小时不影响。"""
    cutoff = (now or datetime.now(timezone.utc).replace(tzinfo=None)) - KEEP_FINISHED
    done = 0
    for connection, heads in frappe.db.sql("SELECT name, projection_heads FROM `tabCowork ERP Connection` ORDER BY name"):
        heads = model.parse(heads or None, {})
        if not isinstance(heads, dict) or not all(isinstance(head, dict) for head in heads.values()):
            continue
        pointed = tuple(sorted({head["request_id"] for head in heads.values() if head.get("request_id")})) or ("",)
        while done < PRUNE_LIMIT:
            names = [row[0] for row in frappe.db.sql(  # loop-query: 分批，总数到 PRUNE_LIMIT 为止
                f"""SELECT name FROM `tabCowork ERP Refresh` WHERE connection=%s AND status IN ('succeeded', 'failed', 'superseded')
                AND COALESCE(completed_at, modified) < %s AND name NOT IN %s LIMIT {PRUNE_BATCH}""", (connection, cutoff, pointed))]
            if names:
                frappe.db.delete(state.REFRESH, {"name": ("in", names)})  # loop-query: 同上
                frappe.db.commit()
                done += len(names)
            if len(names) < PRUNE_BATCH:
                break


def _rows(doc, statuses=("requested", "leased")):
    placeholders = ','.join(['%s'] * len(statuses))
    names = frappe.db.sql(f'''SELECT name FROM `tabCowork ERP Refresh`
        WHERE connection=%s AND status IN ({placeholders}) ORDER BY requested_at,name FOR UPDATE''',
        (doc.name, *statuses))
    return [state.read(state.REFRESH, row[0]) for row in names]


def _children(parent):
    """这一轮（父请求开始之后）的子租约。"""
    names = frappe.db.sql('''SELECT name FROM `tabCowork ERP Refresh`
        WHERE parent_request=%s ORDER BY requested_at,name FOR UPDATE''', (parent.name,))
    rows = [state.read(state.REFRESH, row[0]) for row in names]
    return [row for row in rows if parent.started_at and row.started_at and row.started_at >= parent.started_at]


def _is_parent(row):
    """整目录读的父请求：从不自己出租约，由各台电脑的子租约完成。"""
    return (row.scope_kind == 'endpoint' and not row.get('parent_request') and not row.get('lease_handle'))


def _clear_lease(row):
    row.lease_handle = None
    row.lease_owner = None
    row.lease_generation = None
    row.lease_expires_at = None


def _head_status(doc, row, status, error=None):
    heads = state.heads(doc)
    _, _, key = state.scope(None if row.scope_kind == 'endpoint' else row.scope_key, doc.adapter)
    if heads.get(key, {}).get('request_id') == row.name:
        heads[key] = {**heads[key], 'status': status, 'error_code': error}
        doc.projection_heads = model.dumps(heads)
        access.write(doc)


def fail(doc, row, code, now):
    row.status, row.error_code, row.completed_at = 'failed', code[:200], now
    row.result_revision = None
    _clear_lease(row)
    access.write(row)
    _head_status(doc, row, 'error', code)
    if row.get('parent_request'):
        settle(doc, row.parent_request, now)


def _requeue(doc, row):
    row.status, row.started_at, row.completed_at, row.error_code = 'requested', None, None, None
    row.result_revision = None
    _clear_lease(row)
    access.write(row)
    _head_status(doc, row, 'pending')


def settle(doc, parent, now):
    """整目录读：子租约都交回（或到期）后，看这一轮能不能结束（见模块说明）。总是重读父请求：同一事务里它可能
    刚被另一份子租约的结束改过，不拿旧的那份去写。"""
    parent = state.read(state.REFRESH, parent if isinstance(parent, str) else parent.name)
    if parent.status != 'leased' or not _is_parent(parent):
        return
    children = _children(parent)
    if not children or any(row.status == 'leased' for row in children):
        return
    joined = {row.lease_device for row in children}
    if not (pool.devices(doc.name) <= joined or now >= parent.started_at + timedelta(seconds=JOIN_SECONDS)):
        return
    if parent.requested_at > parent.started_at:
        _requeue(doc, parent)
        return
    done = [row for row in children if row.status == 'succeeded']
    if not done:
        # 电脑报上来的原因优先于「租约到期」（到期只说明那台没交回）
        errors = sorted({row.error_code for row in children if row.error_code},
                        key=lambda code: (code == 'ERR_REFRESH_LEASE_EXPIRED', code))
        fail(doc, parent, errors[0] if errors else 'ERR_REFRESH_LEASE_EXPIRED', now)
        return
    _, _, key = state.scope(None)
    parent.status, parent.completed_at, parent.error_code = 'succeeded', now, None
    parent.result_revision = (state.heads(doc).get(key) or {}).get('revision') or max(
        int(row.result_revision or 0) for row in done)
    access.write(parent)
    _head_status(doc, parent, 'fresh')


def expire(doc, now, *, credential_id=None, token_generation=None, device=None):
    for listed in _rows(doc):
        # 一份子租约结束会顺带结束它的父请求（`settle`）：逐行重读，不拿循环开始时的旧值去写
        row = state.read(state.REFRESH, listed.name)
        if row.status not in ('requested', 'leased'):
            continue
        if (row.connection_revision != doc.record_revision or row.binding_generation != doc.binding_generation):
            fail(doc, row, 'ERR_CONNECTION_CHANGED', now)
        elif row.status == 'leased' and _is_parent(row):
            settle(doc, row, now)
        elif row.status == 'leased':
            owner = row.get('lease_device')
            if (credential_id is not None and ((owner and owner == device) or not owner)
                    and (row.lease_owner != credential_id or row.lease_generation != token_generation)):
                # Rotation must not let a newly issued key finish an old lease. A lease held by another computer
                # of the pool is not this report's business (ADR-021).
                fail(doc, row, 'ERR_AGENT_CREDENTIAL_CHANGED', now)
            elif not row.lease_expires_at or row.lease_expires_at <= now:
                if row.get('parent_request'):
                    fail(doc, row, 'ERR_REFRESH_LEASE_EXPIRED', now)  # that computer keeps its previous reach
                elif row.started_at and row.requested_at > row.started_at:
                    _requeue(doc, row)
                elif not _retry_elsewhere(doc, row):  # 领了超时：先换一台没试过的接着读（用户 12-14）
                    fail(doc, row, 'ERR_REFRESH_LEASE_EXPIRED', now)


def _peers(doc):
    """池里各台电脑此刻（`pool.presence`）→ ``{设备: route_contracts.Peer}``（只取分先后要用的几项）。"""
    return {name: route_contracts.Peer(users=frozenset((peer or {}).get('users') or ()),
                                       online=bool((peer or {}).get('online')), page=(peer or {}).get('page') or '')
            for name, peer in (pool.presence(doc.name) or {}).items()}


def _able(doc, row, presence):
    """能读这份账套的电脑：够得到它、CC 桌面版读得了任一份账套（`reads_any_account_set`）。"""
    names = [name for name in pool.reachers(doc.name, row.account_set_key)
             if name in presence and reads_any_account_set((presence.get(name) or {}).get('version'))]
    # 目录是旧版报的、有新版在线够得到：只由新版读，旧版读回来还是缺（D-235）；新版关着的照旧谁来谁读
    online = [name for name in names if (presence.get(name) or {}).get('online')]
    return newer_readers(pool.facts(doc.name, row.account_set_key), presence, online) or names


def _left_to_newer(doc, row, member) -> bool:
    """来领的是旧版，而这份目录有在线的新版来读（:func:`_able`）。"""
    if full_catalog(member.version):
        return False
    presence = pool.presence(doc.name) or {}
    return bool(newer_readers(pool.facts(doc.name, row.account_set_key), presence,
                              [name for name in pool.reachers(doc.name, row.account_set_key)
                               if (presence.get(name) or {}).get('online')]))


def _retry_elsewhere(doc, row):
    """按账套读的这一件：领走它的电脑读失败 / 读回空科目表 / 领了超时，还有没试过、在线、能读的电脑就记下这台、回到排队给别的
    电脑（回 True）；都试过了回 False（照旧按失败收尾，主档状态照「读不到」说）。整目录读（各台各读一份）不走这里。"""
    if row.scope_kind != 'account_set' or row.get('parent_request') or not row.get('lease_device'):
        return False
    tried = route_contracts.tried_of(row.get('tried_devices')) | {row.lease_device}
    presence = pool.presence(doc.name) or {}
    able = _able(doc, row, presence)
    online = {name: route_contracts.Peer(online=bool((presence.get(name) or {}).get('online'))) for name in able}
    if not route_contracts.next_try(able, tried, online):
        return False
    row.tried_devices = route_contracts.with_tried(row.get('tried_devices'), row.lease_device)
    _requeue(doc, row)
    return True


def _skip(doc, row, member, now, peers):
    """这台此刻先不领这份（用户 12-14）：它读过这份、失败或读回空，而还有没试过、在线、能读的电脑（没有了它再来，不让这份一直挂着）；
    或者发起的这台在线、也能读，先让给它（最多 15 秒）。"""
    presence = pool.presence(doc.name) or {}
    tried = route_contracts.tried_of(row.get('tried_devices'))
    if member.device in tried:
        able = _able(doc, row, presence)
        online = {name: route_contracts.Peer(online=bool((presence.get(name) or {}).get('online'))) for name in able}
        if route_contracts.next_try(able, tried, online):
            return True
    return _yields(doc, row, member, now, peers, presence)


def _yields(doc, row, member, now, peers, presence=None):
    """来领的这台先让一让（用户 12-14，共用 `route_contracts.yields`）：要这份账套资料的人此刻在用的那台 CC 在线、也能读，先给它；
    这件排了 15 秒还没人领就谁来谁读。"""
    presence = (pool.presence(doc.name) or {}) if presence is None else presence
    better = [name for name in _able(doc, row, presence)
              if name != member.device and (presence.get(name) or {}).get('online')]
    try:
        from pearnly_core.assistant import attention

        page = attention.last_device(row.actor) if row.actor else ''
    except Exception:  # noqa: BLE001 — 缓存读不出只是这次不分先后
        page = ''
    waited = (now - row.requested_at).total_seconds() if row.requested_at else float(route_contracts.PREFER_SECONDS)
    return bool(route_contracts.yields(member.device, origin=route_contracts.origin(row.actor, page, peers),
                                       tried=route_contracts.tried_of(row.get('tried_devices')), better=better,
                                       waited=waited))


def supersede(doc, row, now):
    """A new request replaces this one. Children of a whole-directory read keep their leases and may still report;
    each of them only refreshes its own computer's reach."""
    if row.status == 'leased':
        fail(doc, row, 'ERR_REFRESH_SUPERSEDED', now)


def current_completion(doc, completion, credential_id, token_generation, now, *, device=None,
                       canonical=normalize_express_account_key):
    """电脑交回的这份刷新回执还算不算数：回 ``(那条刷新, 过期没有)``。没交回执是 ``(None, False)``；交了但对不上一条正租着、
    租给这把密钥、这台电脑、没到期的刷新（租约到期、被顶掉、连接改过、密钥换过）是 ``(None, True)``。
    ``canonical`` turns the computer's own spelling of the account set back into the canonical key."""
    if completion is None:
        return None, False
    handle = completion.get('request_id')
    if not isinstance(handle, str) or not handle or len(handle) > 140:
        return None, True
    rows = frappe.db.sql('''SELECT name FROM `tabCowork ERP Refresh`
        WHERE connection=%s AND lease_handle=%s FOR UPDATE''', (doc.name, handle))
    if len(rows) != 1:
        return None, True
    row = state.read(state.REFRESH, rows[0][0])
    key = '@endpoint' if completion.get('scope') == 'endpoint' else canonical(completion.get('account_set'))
    if (row.status != 'leased' or row.adapter != 'express' or row.account_set_key != key
            or row.scope_kind != completion.get('scope')
            or row.connection_revision != doc.record_revision or row.binding_generation != doc.binding_generation
            or row.lease_owner != credential_id or row.lease_generation != token_generation
            or (row.get('lease_device') and row.lease_device != device)
            or not row.lease_expires_at or row.lease_expires_at <= now):
        return None, True
    return row, False


def validate_completion(doc, completion, credential_id, token_generation, now, *, device=None,
                        canonical=normalize_express_account_key):
    """同 :func:`current_completion`，过期的回 ``connection.refresh_stale``（给不能丢掉回执、只能整份拒收的调用方）。"""
    row, stale = current_completion(doc, completion, credential_id, token_generation, now, device=device,
                                    canonical=canonical)
    if stale:
        frappe.throw(_('connection.refresh_stale'))
    return row


def _wake(doc):
    """LINE 上有人在等这条连接读好（账套目录、某份账套的科目表，用户 11-22，`pearnly_core.line_ui.receipt`）：叫醒，提交后接着回。"""
    from pearnly_core.line_ui import receipt as line_receipt

    line_receipt.wake_topic(f"cowork:refresh:{doc.name}")


def finish(doc, row, *, revision=None, error=None, now):
    if row is None:
        return
    _wake(doc)
    if row.get('parent_request'):
        if error:
            fail(doc, row, str(error), now)
        elif revision is not None:
            row.status, row.completed_at, row.error_code = 'succeeded', now, None
            row.result_revision = revision
            _clear_lease(row)
            access.write(row)
            settle(doc, row.parent_request, now)
        return
    if row.requested_at > row.started_at:
        _requeue(doc, row)
    elif error and _retry_elsewhere(doc, row):
        pass  # 这台读失败 / 读回空科目表：换一台没试过、在线、够得到的电脑接着读（用户 12-14），不把整本账套判成读不到
    elif error:
        fail(doc, row, str(error), now)
    elif revision is not None:
        row.status, row.completed_at, row.error_code = 'succeeded', now, None
        row.result_revision = revision
        _clear_lease(row)
        access.write(row)
        _head_status(doc, row, 'fresh')
    # A valid heartbeat that omits the requested component is not completion.


def _held(row, member, credential_id):
    return row.status == 'leased' and (row.get('lease_device') == member.device
                                       or (not row.get('lease_device') and row.lease_owner == credential_id))


def _take(row, member, credential_id, token_generation, now):
    row.status, row.started_at = 'leased', now
    row.lease_handle = str(uuid4())
    row.lease_owner, row.lease_generation = credential_id, token_generation
    row.lease_device = member.device
    row.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
    row.completed_at, row.error_code, row.result_revision = None, None, None
    access.write(row)
    return row


def _child(doc, parent, member, credential_id, token_generation, now):
    if parent.status == 'requested':
        parent.status, parent.started_at = 'leased', now
        parent.completed_at, parent.error_code, parent.result_revision = None, None, None
        access.write(parent)
    row = frappe.get_doc({"doctype": state.REFRESH, "record_key": str(uuid4()), "connection": doc.name,
        "workspace": doc.workspace, "client": doc.client or "", "actor": parent.actor,
        "connection_revision": parent.connection_revision, "binding_generation": parent.binding_generation,
        "adapter": parent.adapter, "scope_kind": "endpoint", "scope_key": parent.scope_key,
        "account_set_key": "@endpoint", "request_hash": parent.request_hash, "status": "requested",
        "requested_at": parent.requested_at, "result_revision": 0, "parent_request": parent.name})
    return _take(row, member, credential_id, token_generation, now)


def lease(doc, member, selected, credential_id, token_generation, now):
    """Hand at most one requested read to this computer (one lease per computer at a time).

    ``member`` is this computer (`member.Member`); ``selected`` is the account set this heartbeat (or, for the
    poll lease, the computer's last report) has selected, as the computer spells it. The selected account set and
    the endpoint directory are read by every CC Desktop; any other account set by the first computer that reads any
    account set (`reads_any_account_set`) and reaches it. A request for an account set no computer of the pool
    reaches fails instead of waiting forever.
    """
    expire(doc, now, credential_id=credential_id, token_generation=token_generation, device=member.device)
    rows = _rows(doc)
    if not rows or any(_held(row, member, credential_id) for row in rows):
        return None  # 平时没有读的请求：不再查池（每台电脑每 3 秒领一次任务）
    mine = pool.local_paths(doc.name, member.device)
    selected = pool.canonical(doc.name, member.device, selected) if selected else ""
    capable = reads_any_account_set(member.version)
    found, peers = [], None
    for row in rows:
        if row.adapter != 'express' or row.get('parent_request'):
            continue
        if row.scope_kind == 'endpoint':
            if row.status == 'requested' or (row.status == 'leased' and _is_parent(row)):
                if row.status == 'leased' and (
                        now >= row.started_at + timedelta(seconds=JOIN_SECONDS)
                        or any(child.lease_device == member.device for child in _children(row))):
                    continue
                found.append((0, row))
            continue
        if row.status != 'requested' or _left_to_newer(doc, row, member):
            continue
        if row.account_set_key == selected:
            peers = _peers(doc) if peers is None else peers
            if not _skip(doc, row, member, now, peers):
                found.append((1, row))
            continue
        if not capable:
            continue
        reachers = pool.reachers(doc.name, row.account_set_key)
        if not reachers:
            if pool.any_reach(doc.name):
                fail(doc, row, 'ERR_ACCOUNT_SET_UNAVAILABLE', now)
            continue  # no directory yet: the endpoint read comes first, then this one
        if member.device not in reachers:
            continue
        peers = _peers(doc) if peers is None else peers
        if _skip(doc, row, member, now, peers):
            continue
        found.append((2, row))
    if not found:
        return None
    # 账套名单最先；再是有人等着的（记了发起人），系统自动排的（账套盯守，发起人为空）在后（D-190，同 `request_contracts.LEASE_ORDER`）
    found.sort(key=lambda item: (item[0] != 0, not item[1].actor, item[0], item[1].requested_at, item[1].name))
    rank, row = found[0]
    if row.scope_kind == 'endpoint':
        child = _child(doc, row, member, credential_id, token_generation, now)
        return {'request_id': child.lease_handle, 'account_set_key': child.account_set_key, 'scope_kind': 'endpoint'}
    row = _take(row, member, credential_id, token_generation, now)
    # 交给电脑的是它自己的写法（同一份账套在各台电脑上的路径可能不同）；旧版的规范键就是它的路径
    wire_key = normalize_express_account_key(mine.get(row.account_set_key)) or row.account_set_key
    return {'request_id': row.lease_handle, 'account_set_key': wire_key, 'scope_kind': row.scope_kind}


def wanted(doc, head_key, actor) -> bool:
    """有人（``actor``）要用这一份、排着的那件却是系统自动排的、还没有电脑领：记上他，提到前面读（D-190）。调用方持有连接锁。
    回记了没有。"""
    head = state.heads(doc).get(head_key) or {}
    if not actor or not head.get('request_id'):
        return False
    found = frappe.db.get_value(state.REFRESH, head['request_id'], ['connection', 'status', 'actor'], as_dict=True)
    if not found or found.connection != doc.name or found.status != 'requested' or found.actor:
        return False
    row = state.read(state.REFRESH, head['request_id'])
    row.actor = actor
    access.write(row)
    return True


def create(doc, kind, key, head_key, *, actor, identity, signature, now):
    """Record one requested read and point its scope head at it (caller holds the Connection lock)."""
    heads = state.heads(doc)
    previous = heads.get(head_key, {})
    row = frappe.get_doc({"doctype": state.REFRESH, "record_key": identity, "connection": doc.name,
        "workspace": doc.workspace, "client": doc.client or "", "actor": actor,
        "connection_revision": doc.record_revision, "binding_generation": doc.binding_generation,
        "adapter": doc.adapter, "scope_kind": kind, "scope_key": key,
        "account_set_key": "@endpoint" if kind == "endpoint" else key,
        "request_hash": signature, "status": "requested", "requested_at": now, "result_revision": 0})
    access.write(row)
    heads[head_key] = {**previous, "request_id": identity, "status": "pending", "error_code": None}
    doc.projection_heads = model.dumps(heads)
    return row
