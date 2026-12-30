"""One native Site ledger, atomic reservation, fenced attempts and durable locks.

No methods are whitelisted and no scheduler/worker consumer is registered here.
The internal Companion adapter authenticates before constructing the trusted
adapter context; this object capability is not itself machine authentication.
All helpers participate in the caller's transaction; none commits.
"""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets
from uuid import uuid4

import frappe
from frappe import _

from pearnly_cowork.access import own_company
from pearnly_cowork.access import scope
from pearnly_cowork.history import push_state
from . import completion
from pearnly_cowork.connections import service as connections
from pearnly_cowork.connections import access as connection_access
from pearnly_cowork.connections import pool as account_pool
from pearnly_cowork.connections import preparation as preparation_sources
from pearnly_core.express_rules.contracts.push import PushContractError, require_external_history
from pearnly_core.express_rules.push import book_questions, common
from pearnly_core.cc_desktop.wire import request_contracts
from pearnly_core.express_operator import written_book
from pearnly_core.express_rules.push import new_item_negallow, written_check
from pearnly_core.cc_desktop.wire.ack_rules import acknowledgement, LEASE_SECONDS, MAX_ATTEMPTS, NEEDS_PERSON_CODES, UNIT_CHOICE
from pearnly_core.cc_desktop.wire.ack_rules import error_code as _error_code
from pearnly_core.cc_desktop.wire import ack_rules, report_rules
from pearnly_core.transaction import conflicts
from pearnly_core.express_rules.push.referenced import MASTER_LISTS, unread_mismatch, used_facts
from pearnly_cowork.push.native.contracts import (
    ACTIVE_STATUSES, LOCK_SCHEME, PushLedgerError, ReservationContext, business_identity, digest, document_identity,
    duplicate_reason, encode, frozen_values, integer, request_identity, text, utc,
    writer_identities,
)
from pearnly_cowork.push.native.documents import TYPES, persist
from pearnly_cowork.push.native import documents as ledger_documents
from pearnly_cowork.targets.freeze import freeze_target
from pearnly_cowork.targets.contracts import TargetSelectionError
from pearnly_core.express_rules.targets.identity import normalize_express_account_key

RECORD, ATTEMPT, WRITER_LOCK = TYPES
_ADAPTER_CAPABILITY = object()


class DispatchRejected(frappe.ValidationError):
    """A definite frozen-history/target rejection, safe for queue isolation."""

    def __init__(self, code):
        self.code = code
        super().__init__(_(code))


class LeaseUnavailable(frappe.ValidationError):
    """The current record is no longer a claimable pending queue candidate."""

    def __init__(self):
        self.code = 'push.native_state_invalid'
        super().__init__(_(self.code))


def fail(code):
    frappe.throw(_(code))


def _dispatch_rejected(code):
    raise DispatchRejected(code)


def call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except (PushLedgerError, PushContractError) as error:
        fail(error.code)


def now_utc(value=None):
    return call(utc, value if value is not None else datetime.now(timezone.utc))


@contextmanager
def atomic():
    point = 'cowork_push_' + uuid4().hex
    frappe.db.savepoint(point)
    try:
        yield
    except frappe.QueryDeadlockError:  # conflict-ok: 保存点：死锁整笔回滚后往外抛，其余异常（含关隔离后的保存前比对）回到保存点后同样往外抛，外层 retried 接得到
        frappe.db.rollback()
        raise
    except Exception:
        frappe.db.rollback(save_point=point)
        raise


def _site():
    if frappe.conf.get('pearnly_product') != 'cowork':
        frappe.throw(_('Not Permitted'), frappe.PermissionError)


def _new(doctype, name, **values):
    return frappe.get_doc({'doctype': doctype, 'record_id': name, **values})


def _insert_unique(doc):
    point = 'cowork_push_insert_' + uuid4().hex
    frappe.db.savepoint(point)
    try:
        persist(doc)
        return True
    except frappe.DuplicateEntryError:
        frappe.db.rollback(save_point=point)
        return False


def _current(doctype, name):
    try:
        return frappe.get_doc(doctype, name, for_update=True)
    except frappe.DoesNotExistError:
        fail('push.native_record_not_found')


def _context(value, *, account=False, session=True):
    _site()
    if not isinstance(value, ReservationContext):
        fail('push.native_request_invalid')
    if session and frappe.session.user != value.actor:
        frappe.throw(_('Not Permitted'), frappe.PermissionError)
    if account:
        call(text, value.account_key, length=1024)
    return value


def _authorize(context):
    # Same lock and real explicit grants as the application entry, never a
    # caller-provided `authorized=True` boolean or Administrator bypass.
    return connections.read_for_push(context.connection, context.workspace,
        context.client, actor=context.actor, lock=True)


def _history(context, name=None):
    doc = _current('Cowork OCR History', name or context.history)
    if (doc.workspace, doc.client or '') != (context.workspace, context.client or ''):
        frappe.throw(_('Not Permitted'), frappe.PermissionError)
    if not scope.contains(doc.workspace, doc.client, user=context.actor):
        frappe.throw(_('Not Permitted'), frappe.PermissionError)
    call(require_external_history, {'source': doc.source})
    return doc


def _record(name, context):
    row = _current(RECORD, call(text, name))
    if (row.workspace, row.client or '', row.history, row.connection) != (
            context.workspace, context.client or '', context.history, context.connection):
        frappe.throw(_('Not Permitted'), frappe.PermissionError)
    if context.account_key and row.account_key != context.account:
        fail('push.native_target_mismatch')
    return row


def _save_record(row, timestamp, *, select_history=False):
    row.revision = int(row.revision or 0) + 1
    row.updated_at = timestamp
    row.active_key = row.document_key if row.status in ACTIVE_STATUSES or row.result_unknown else None
    persist(row)
    push_state.mirror(row, timestamp, select=select_history)


def project(row):
    """Internal complete projection. Product API must explicitly remove secrets."""
    result = {key: row.get(key) for key in ('name', 'status', 'revision', 'workspace', 'client',
        'actor', 'route_device', 'history', 'connection', 'account_key', 'history_version', 'connection_revision',
        'branch', 'binding_generation', 'reason', 'fence', 'failure_count', 'wire_attempt',
        'external_docnum', 'invoice_no', 'seller_name', 'blocked_by', 'created_at', 'updated_at', 'completed_at')}
    result['result_unknown'] = bool(row.result_unknown)
    result['withdrawing'] = bool(getattr(row, 'withdraw_requested', 0)) and row.status in ('pending', 'leased')
    for output, column, default in [('frozen_target','target_json',{}), ('frozen_payload','payload_json',{}),
                                    ('response_body','response_json',None), ('checks','checks_json',[])]:
        result[output] = json.loads(row.get(column)) if row.get(column) else default
    return result


def lookup_request(context, request_key):
    _context(context)
    _authorize(context)
    _history(context)
    key = call(request_identity, context, request_key)
    rows = frappe.db.sql('SELECT name FROM `tabCowork Push Record` WHERE request_digest=%s FOR UPDATE', (key,))
    if not rows:
        return None
    row = _record(rows[0][0], context)
    if row.actor != context.actor:
        fail('push.request_conflict')
    return {**project(row), 'replayed': True}


def successor_key(request_key, previous):
    """同一请求号回放出一条走不通的旧准备（:func:`retire_replayed`）后，接着用的请求号：由原请求号与那条记录名定，
    同一条只派生同一个号——连点两下第二下拿回第一下建的那条，不多建。"""
    return hashlib.sha256(json.dumps(['after', str(request_key), str(previous)]).encode()).hexdigest()


def retire_replayed(context, name):
    """同一请求号回放出来的这条（:func:`lookup_request`）还走得通吗（12-15 b）：走不通回 True，由调用方换
    :func:`successor_key` 重新准备；走得通（或已交出去）回 False，照旧回放。

    只认**从没交给任何电脑**的记录（没领过、fence 0、没有写入尝试、不是结果不明）：已撤的（确认失败后撤掉的，CC 与自动推送）
    走不通；已准备的按 :func:`_supersede_pristine` 同一套判据（确认不了：准备过了一天、目标变了、没有能写的电脑……）在锁内撤成
    「已被新准备替换」后走不通。排队中 / 已领 / 已写 / 结果不明的一律回 False——同一张同一意图绝不因替换写两次。
    以前这种记录不抄到票上，各入口的请求号不变，再点一直拿回它：网页一直「推送目标已变更」，CC / 自动推送一直「已撤」。"""
    _context(context)
    with atomic():
        loaded = _authorize(context)
        _history(context)
        row = _record(name, context)
        if row.actor != context.actor:
            fail('push.request_conflict')
        if row.status not in ('prepared', 'cancelled') or row.result_unknown or row.fence or row.active_attempt:
            return False
        if frappe.db.sql('SELECT name FROM `tabCowork Push Attempt` WHERE push_record=%s LIMIT 1', (row.name,)):
            return False
        if row.status == 'cancelled':
            return True
        scoped = ReservationContext(**{**asdict(context), 'account_key': row.account_key or ''})
        return _supersede_pristine(row, scoped, loaded)


def _locks(context, target):
    result = []
    for name, kind in call(writer_identities, context, target):
        # Account identity spans clients/connections in one company: canonical root + canonical key, never changed
        # once registered (ADR-021). The company lock (lock scheme 2) is keyed by the frozen content key only.
        values = {'lock_key': name, 'lock_kind': kind, 'workspace': context.workspace,
                  'client': context.client or '' if kind == 'endpoint' else '',
                  'connection': context.connection if kind == 'endpoint' else '',
                  'account_key': context.account if kind == 'account' else ''}
        if not frappe.db.sql('SELECT name FROM `tabCowork Push Writer Lock` WHERE name=%s FOR UPDATE', (name,)):
            _insert_unique(_new(WRITER_LOCK, name, **values))
        result.append(_current(WRITER_LOCK, name))
    return result


_OPEN_WRITE = "r.status='leased'"  # 只让着正在写的：结果不明的不挡后面的单（用户 12-26，两产品一条规则）


def _older_writer(row, target, *, lock=True):
    """锁口径 v2 的记录还要让着已经领走、正在写的别的记录（不论它按哪种口径持锁；结果不明的不算，ADR-021 12-26 修订）：

    - 同一连接、同一账套键：部署前在途的旧记录如果冻结的是空的程序目录（补丁按今天的目录登记了规范根），它持的账套锁与
      v2 记录算出的不是同一把——按账套键再核一次（ADR-021，D6）。调用方已锁连接行：同一
      连接上的记录状态变化都先锁它，这里的加锁读看到的是最新提交的。
    - 同一工作空间里登记的内容键（税号 + 分店 + 期初）与这份账套**现在**登记的相同的（第 3 批审查）：准备那会儿登记还没有
      内容键（冻结的公司锁为空）、或部署前的 v1 记录本来就没有公司锁时，公司锁挡不住同公司另一份拷贝。这些记录可能在别的
      连接上，它们的连接行不归我们锁：不加锁读（不按别的连接的加锁顺序抢行锁，也不在快照隔离下撞 1020），只是多一道挡，
      漏看一眼的由公司锁（冻结了的）兜住。

    ``lock=False``：领取前的不加锁预看（:func:`lock_busy`）。"""
    if target.get('lock_scheme') != LOCK_SCHEME:
        return False
    if frappe.db.sql(f'''SELECT r.name FROM `tabCowork Push Record` r
        WHERE r.connection=%s AND r.account_key=%s AND r.name<>%s AND {_OPEN_WRITE} LIMIT 1'''
                     + (' FOR UPDATE' if lock else ''), (row.connection, row.account_key, row.name)):
        return True
    content = str((account_pool.registration(row.connection, row.account_key) or {}).get('content_key') or '')
    if not content:
        return False
    return bool(frappe.db.sql(f'''SELECT r.name FROM `tabCowork Push Record` r
        INNER JOIN `tab{account_pool.ACCOUNT_SET}` a ON a.connection=r.connection AND a.account_key=r.account_key
        WHERE r.workspace=%s AND a.content_key=%s AND r.name<>%s AND {_OPEN_WRITE} LIMIT 1''',
        (row.workspace, content, row.name)))


def lock_busy(name, *, context):
    """领取前不加锁地先看一眼（第 3 批审查：连接行锁着时少做注定等锁的整份重核与加锁读）：这张单要的写者锁有没有被占、
    （锁口径 v2）有没有该让着的别的记录（:func:`_older_writer`）。看错了无妨：看着空的照常走 :func:`lease` 的加锁核对，
    看着占着的下一次轮询再看。只读、不加锁，不改任何东西。"""
    found = frappe.db.get_value(RECORD, name, ['target_json', 'connection', 'account_key', 'workspace'], as_dict=True)
    if not found or not found.target_json:
        return False
    target = json.loads(found.target_json)
    names = tuple(sorted(lock for lock, _kind in call(writer_identities, context, target)))
    if names and frappe.db.sql(f"SELECT name FROM `tab{WRITER_LOCK}` WHERE name IN %s AND COALESCE(holder,'')<>'' LIMIT 1",
                               (names,)):
        return True
    return _older_writer(frappe._dict(name=name, connection=found.connection, account_key=found.account_key,
                                      workspace=found.workspace), target, lock=False)


def _validate_target(context, loaded, frozen, *, reject=fail):
    if (context.connection_revision != loaded.revision
            or context.binding_generation != int(loaded.endpoint.get('binding_generation') or 0)):
        reject('push.native_target_changed')
    target = freeze_target(loaded.endpoint, access=loaded.access, evidence=loaded.evidence,
        account_set_key=context.account_key, request_id=frozen.get('catalog_refresh_request_id'),
        revision=frozen.get('catalog_projection_revision'))
    # Additional application fields (intent, prior provenance, preparation date)
    # remain frozen, while every actual target field must match server evidence.
    if any(frozen.get(key) != value for key, value in asdict(target).items()):
        reject('push.native_target_mismatch')
    return target


def reserve(*, context, request_key, frozen_target, frozen_payload,
            disposition='prepared', reason='', checks=None, route_device=''):
    """``route_device``：定时任务读文件夹的那台电脑（ADR-021 第 51 条，只有它写这张单）；空 = 录入人自己的电脑写。
    不进请求指纹：同一请求号重放回原来那条。"""
    _context(context, account=True)
    route_device = call(text, route_device or '', length=140, optional=True) or ''
    values = call(frozen_values, context, frozen_target, frozen_payload, disposition, reason, checks or [])
    target = json.loads(values['target_json'])
    request_key = call(request_identity, context, request_key)
    document_key = call(document_identity, context)
    with atomic():
        loaded = _authorize(context)  # connection -> history -> sorted writer locks -> record
        history = _history(context)
        locks = _locks(context, target)
        existing = frappe.db.sql('SELECT name FROM `tabCowork Push Record` WHERE request_digest=%s FOR UPDATE', (request_key,))
        if existing:
            row = _record(existing[0][0], context)
            if row.request_fingerprint != values['request_fingerprint']:
                fail('push.request_conflict')
            return {**project(row), 'replayed': True}
        if int(history.record_version) != context.history_version:
            fail('push.native_history_changed')
        _validate_target(context, loaded, target)
        business_key = call(business_identity, context, history.invoice_no, history.seller_name)
        rows = frappe.db.sql('''SELECT name,status,result_unknown FROM `tabCowork Push Record`
            WHERE document_key=%s ORDER BY creation DESC,name DESC FOR UPDATE''', (document_key,), as_dict=True)
        # 只按这张票自己（document_key）挡重复准备；同号票（另一次上传、同发票号同卖方）照常推，不查重
        # （用户 2026-09-30 / 10-08：Express 手录不拦重复，我们也不拦；10-09 定时任务实测同号票因此卡在「推送中」）。
        for priority in ('already_success', 'active', 'unknown'):
            for candidate in rows:
                if duplicate_reason(candidate) == priority:
                    previous = _current(RECORD, candidate.name)
                    if priority == 'active' and _supersede_pristine(previous, context, loaded):
                        continue
                    return {**project(previous), 'replayed': False,
                            'blocked_by': candidate.name, 'blocked_reason': priority}
        timestamp = now_utc()
        row = _new(RECORD, 'CWP-' + request_key[:48], request_digest=request_key,
            document_key=document_key, business_key=business_key,
            invoice_no=history.invoice_no or '', seller_name=history.seller_name or '',
            active_key=document_key if disposition == 'prepared' else None,
            workspace=context.workspace, client=context.client or '', actor=context.actor,
            history=context.history, history_version=context.history_version,
            connection=context.connection, connection_revision=context.connection_revision,
            account_key=context.account, branch=context.branch, binding_generation=context.binding_generation,
            status=disposition, revision=1, fence=0, wire_attempt=1, failure_count=0,
            created_at=timestamp, updated_at=timestamp,
            # 录入人（这张单归他登录过 CC 的电脑写，第 50 条）、定时任务读文件夹的那台（只有它写，第 51 条）与这张单要的
            # 载荷版本（领取时按领取的电脑判，方案 2.5）
            entered_by=context.actor, route_device=route_device or None,
            payload_version=_payload_version(frozen_payload), **values)
        if not _insert_unique(row):
            # A DB unique constraint is the final guard, even if a future caller
            # accidentally omits the ordered admission lock.
            fail('push.native_reservation_conflict')
        if disposition == 'manual':
            # 准备阶段就被拦下：历史列表上要看到「待人工核对 + 原因」（用户 2026-09-26）。
            push_state.mirror(row, timestamp, select=True)
        return {**project(row), 'replayed': False}


def _payload_version(payload):
    try:
        return max(1, int((payload or {}).get('payload_version') or 1))
    except (TypeError, ValueError, AttributeError):
        return 1


def _evidence_version(target):
    try:
        return int((target.get('preparation_evidence') or {}).get('version') or 1)
    except (TypeError, ValueError):
        return 1


def writer_scope(connection, account_key):
    """Express 冻结目标里的写者锁口径 v2（ADR-021 D6）：不锁整条连接；账套锁按规范根 + 规范键（冻结目标里本就有），
    登记有内容键（税号 + 分店 + 期初）的再加一把公司锁（``company_key``）。只读。"""
    found = account_pool.registration(connection, account_key) or {}
    return {'lock_scheme': LOCK_SCHEME, 'company_key': str(found.get('content_key') or '')}


def basis_hash(facts, payload, *, masters_unread=()):
    """准备证据 v2 里电脑来领时要核的那一份（D5）：这份载荷实际用到的映射、画像与主档行。准备时与领取时同一个函数。
    ``masters_unread``：准备时还没读到的主档表（冻结目标 :data:`MASTERS_UNREAD`），这几类不进指纹（`used_facts`）。"""
    return preparation_sources.basis(used_facts(payload, facts, masters_unread=masters_unread))


def route_device(connection, account_key, reader):
    """定时任务的票写进这份账套时钉哪台电脑（``route_device``）：照旧是读文件夹的那台 ``reader``；它够不到、而云端 Express 的
    电脑够得到这份账套时不钉（回空串），写账件按目标账套走正常派单（负责人的单，云端那台来领，12-22）——读仍由办公室那台做，与 MR.ERP 任务「读文件夹的电脑和推送目标分开」（2026-10-09）同一做法。只读。"""
    reader = str(reader or '')
    if not reader:
        return ''
    names = account_pool.reachers(connection, account_key)
    if reader in names:
        return reader
    peers = account_pool.presence(connection) if names else {}
    return '' if any((peers.get(name) or {}).get('cloud') for name in names) else reader


def has_writer(connection, account_key, *, actor, route_device=''):
    """有没有一台电脑会写这张单（不要求在线，D4，排队等开机）：确认与「这份准备还能不能确认」的判据。给了 ``route_device``
    （定时任务读文件夹的那台）只看它；否则是 ``actor`` 自己登录过 CC 的电脑（`connections.pool.owned`），或公司里别人的电脑——
    够得到这份账套、上面有此刻仍能用这条连接的登录人（`connections.pool.stand_ins`，用户 11-17 定稿：任何成员提交的单，公司里
    有这样一台就能写；谁先上线谁写，在领的那一刻判）。与池的状态（`companion.pool.state`）同一个判据 `connections.pool.writers`：
    登记着、可达可写、密钥没吊销、签发人此刻仍能用这条连接。只读。"""
    if not connection or not account_key:
        return False
    doc = frappe.get_doc('Cowork ERP Connection', connection)
    peers = account_pool.presence(doc.name)
    mine = account_pool.owned(peers, actor, device=route_device or '')
    if mine and account_pool.writers(doc, account_key, peers=mine):
        return True
    return not route_device and bool(account_pool.stand_ins(doc, account_key, actor, peers=peers))


def _still_confirmable(row, context, loaded):
    """这份没发出过的准备现在还能不能确认发送（与 `confirm` 同一套核对）。

    池里没有一台电脑够得到这份账套、准备过了一天、账套资料变了，确认一律被拒；这时再点推送若还返回这份旧准备，
    就永远卡在「推送目标已变更」（2026-09-28 录制）。确认不了的就当过期，由新的准备替换——它没领过、没写过，不碰写者锁。
    证据 v1（绑定准备那会儿上报的那把密钥，ADR-021 之前准备的）一律确认不了。"""
    target = json.loads(row.target_json or '{}')
    if target.get('adapter') == 'express' and (_evidence_version(target) < 2 or not has_writer(
            context.connection, context.account, actor=row.entered_by or row.actor or context.actor,
            route_device=row.route_device or '')):
        return False
    messages = len(frappe.local.message_log or [])
    try:
        _dispatch_target(context, loaded, target, mode='confirm')
    except DispatchRejected:
        # 只是核对：拒绝的提示不带给这次推送的页面。
        del frappe.local.message_log[messages:]
        return False
    return True


def _supersede_pristine(row, context, loaded):
    # Current target authorization has already passed under the connection lock.
    # A changed allow-list increments connection revision; this lets its newly
    # authorized owner replace a revoked actor's never-dispatched preparation.
    if row.status != 'prepared' or row.result_unknown or row.fence or row.active_attempt:
        return False
    attempts = frappe.db.sql('SELECT name FROM `tabCowork Push Attempt` WHERE push_record=%s LIMIT 1 FOR UPDATE',
                             (row.name,))
    if attempts:
        return False
    stale = (int(row.history_version) != context.history_version
             or int(row.connection_revision) != context.connection_revision)
    if not stale:
        try:
            connection_access.require_connection(loaded.doc, actor=row.actor)
        except frappe.PermissionError:
            stale = True  # Only a definite current revocation, never a DB failure.
    if not stale:
        stale = not _still_confirmable(row, context, loaded)
    if not stale:
        return False
    row.status, row.reason = 'cancelled', 'push.preparation_superseded'
    row.completed_at = now_utc()
    _save_record(row, row.completed_at)  # modified_by records the current actor.
    return True


def read_success(*, context, history=None):
    _context(context, account=True)
    _authorize(context)
    target_history = history or context.history
    _history(context, target_history)
    candidate = ReservationContext(**{**asdict(context), 'history': target_history})
    rows = frappe.db.sql('''SELECT name FROM `tabCowork Push Record`
        WHERE document_key=%s AND status='success' ORDER BY creation DESC,name DESC LIMIT 1 FOR UPDATE''',
        (call(document_identity, candidate),))
    return project(_current(RECORD, rows[0][0])) if rows else None


@dataclass(frozen=True)
class AdapterContext:
    connection: str
    owner: str
    binding_generation: int
    _capability: object = field(default=None, repr=False, compare=False)
    # 问责（ADR-021）：哪台电脑来领的、它的登记人、按什么分派（own / reader / sticky，第 51 条）。服务端直连的
    # MR.ERP 执行器不填。它们只记进写入尝试与推送记录，不授予任何权限。
    device: str = ''
    device_owner: str = ''
    route: str = ''
    # 来领的这台报的 CC 桌面版版本（自动推只交给能回写入核对的，第 3 期第 5 条）。不授予任何权限
    version: str = ''


def trusted_adapter_context(connection, owner, binding_generation=0, *, device='', device_owner='', route='',
                            version=''):
    """Internal injection seam, not identity verification or a public credential API.

    The internal Companion transport must authenticate its credential before
    calling; native tests can inject a synthetic adapter through the same seam.
    """
    return AdapterContext(call(text, connection), call(text, owner),
                          call(integer, binding_generation), _ADAPTER_CAPABILITY,
                          call(text, device, optional=True), call(text, device_owner, optional=True),
                          call(text, route, length=20, optional=True), call(text, version, length=40, optional=True))


def _adapter(context, adapter):
    _context(context, account=True, session=False)
    if (not isinstance(adapter, AdapterContext) or adapter._capability is not _ADAPTER_CAPABILITY
            or adapter.connection != context.connection
            or adapter.binding_generation != context.binding_generation):
        frappe.throw(_('Not Permitted'), frappe.PermissionError)


def _dispatch_context(context, adapter):
    _adapter(context, adapter)
    if frappe.conf.get('pearnly_cowork_erp_push_enabled') not in (True, 1):
        fail('ERR_EXPRESS_DISABLED')
    loaded = _authorize(context)
    history = _history(context)
    if int(history.record_version) != context.history_version:
        raise DispatchRejected('push.native_history_changed')
    if (loaded.revision != context.connection_revision
            or int(loaded.endpoint.get('binding_generation') or 0) != context.binding_generation):
        raise DispatchRejected('push.native_target_changed')
    return loaded


def _dispatch_record(row, context):
    # Current authorization cannot replace the identity/version accepted when
    # this immutable payload was prepared. Receipt ingestion deliberately does
    # not call this guard, so a valid older attempt can still report its result.
    if (row.actor, int(row.history_version), int(row.connection_revision),
            row.branch, int(row.binding_generation)) != (
            context.actor, context.history_version, context.connection_revision,
            context.branch, context.binding_generation):
        raise DispatchRejected('push.native_target_changed')


# CC 桌面版从这一版起写新建对方 / 存货前先按税号（名字）找、找到就复用（a98e7954f，12-04）：领单核「本单用到的主档」时不再盯
# 要新建的对方 / 存货（12-14 G）。更早的版本（或没报版本）来领照旧盯着，后来出现同一对方就转人工，不建重复档
REUSES_NEW_MASTERS_VERSION = "1.12.27"


def _watch_new(adapter) -> bool:
    """来领的电脑早于 :data:`REUSES_NEW_MASTERS_VERSION`（或没报版本）：领单核对照旧盯着要新建的对方 / 存货。"""
    from pearnly_cowork.push.automation import rules as automation_rules

    version = str(getattr(adapter, 'version', '') or '').strip()
    return not version or automation_rules.version_tuple(version) < automation_rules.version_tuple(REUSES_NEW_MASTERS_VERSION)


def _dispatch_target(context, loaded, target, *, mode, payload=None, adapter=None):
    """``mode``：``confirm``（人确认、激活、`_still_confirmable`：准备证据整份相等，含日期）或 ``lease``（电脑来领：
    只核这份账套的登记仍在、服务端事实与本单载荷 ``payload`` 实际用到的主档行没变，方案 2.5「准备证据 v2」，D5）。

    回准备时还没读到的主档表（冻结的 :data:`MASTERS_UNREAD`；部署前排的旧记录领单时指纹不同、而按主档全空算的与准备时相同，
    见 :func:`_legacy_unread`，算全部）：这几类没进指纹，由 :func:`masters_gate` 读回后逐类核本单用到的码。空表 = 都照旧核过。"""
    unread = _unread_of(target)
    # Snapshot refresh does not have to change the connection revision. Keep
    # the original proof identity and reject an expired/superseded proof; never
    # silently choose a new target or regenerate the frozen payload.
    try:
        current = _validate_target(context, loaded, target, reject=_dispatch_rejected)
    except TargetSelectionError:
        raise DispatchRejected('push.native_target_changed') from None
    if target.get('preparation_evidence'):
        if target.get('adapter') == 'express' and _evidence_version(target) < 2:
            # 证据 v1 绑定准备那会儿上报的那把密钥、整份重算；多台电脑后不再保留这条核对（ADR-021，方案 4.4）
            raise DispatchRejected('push.native_target_changed')
        watch = _watch_new(adapter) if mode == 'lease' else False
        # 人确认（``confirm`` 带上载荷）：整份资料变了而本单用到的没变也放行（`preparation.revalidate`）；不带载荷的（激活、
        # 「这份准备还能不能确认」）照旧整份相等
        rows = (lambda facts: used_facts(payload, facts, watch_new=watch, masters_unread=unread)) \
            if payload is not None else None
        try:
            preparation_sources.revalidate(loaded, current, target['preparation_evidence'], mode=mode, used=rows)
        except frappe.ValidationError:
            if payload is not None and _legacy_counted(loaded, current, target, payload, mode=mode, watch_new=watch, unread=unread):
                pass  # 12-23 以前准备的单：按那时的算法与准备时相同
            elif mode == 'lease' and not unread and _legacy_unread(loaded, current, target, payload):
                unread = list(MASTER_LISTS)
            else:
                raise DispatchRejected('push.native_target_changed') from None
        own_tax = frappe.db.get_value('Cowork Workspace', context.workspace, 'tax_id', for_update=True) or ''
        if target.get('own_tax_basis') == 'company' and target.get('own_company'):
            # 准备时按这份账套所属公司定的本方税号（12-14，`push.application.service._own_tax`）：按冻结的公司编号直接读主档再核
            # （不读账套目录，不受领单时的身份影响）；准备时没归到公司的（编号空）照旧按工作空间税号核
            own_tax = own_company.tax(context.workspace, company=target['own_company'])
        if target.get('own_tax_id') != own_tax:
            raise DispatchRejected('push.native_target_changed')
    snapshot = loaded.evidence.snapshot or {}
    accounts = snapshot.get('account_sets') or []
    if isinstance(accounts, str):
        accounts = json.loads(accounts)
    for account in accounts:
        if normalize_express_account_key(account.get('source_id')) != context.account:
            continue
        attributes = account.get('attributes') or {}
        if account.get('active', True) is False or attributes.get('writable', True) is False:
            raise DispatchRejected('push.native_target_changed')
    return unread


def _unread_of(target):
    """冻结目标里准备时没读到的主档表（:data:`MASTERS_UNREAD`），只认登记的表名。"""
    found = target.get(MASTERS_UNREAD) if isinstance(target, dict) else None
    return [key for key in MASTER_LISTS if key in found] if isinstance(found, list) else []


def _legacy_counted(loaded, current, target, payload, *, mode, watch_new, unread):
    """12-23 以前准备的单（部署时正排着的）：指纹里还带着主档行上由单据数出来的几栏（`referenced.COUNTED`），按那时的算法重算与准备时
    相同就是没变。这几栏真变过的旧单照那时的结果转人工，人再推即可。"""
    try:
        preparation_sources.revalidate(loaded, current, target['preparation_evidence'], mode=mode,
                                       used=lambda facts: used_facts(payload, facts, watch_new=watch_new, masters_unread=unread,
                                                                     counted=True))
    except frappe.ValidationError:
        return False
    return True


def _legacy_unread(loaded, current, target, payload):
    """部署前（12-15 a 修复前）排的、准备时科目表还没读到的单：冻结目标没有 :data:`MASTERS_UNREAD`，指纹里主档那一块是按空资料算的。
    领单时指纹对不上，而把此刻的主档当作全空重算与准备时相同 → 当作准备时没读过（主档以外的映射、画像都没变），交
    :func:`masters_gate` 逐个核。准备时读过、只是一行都没匹配上的也会这样认，同样由把关核科目码，不会放过真变了的。"""
    if payload is None:
        return False
    try:
        preparation_sources.revalidate(loaded, current, target['preparation_evidence'], mode='lease',
                                       used=lambda facts: used_facts(payload, {**facts, 'reported_config': {}}))
    except frappe.ValidationError:
        return False
    return True


def confirm(name, *, context, expected_revision, request_key):
    """Human prepared -> pending CAS with a durable confirmation receipt.

    Express no longer needs any computer's key (ADR-021): the actor's current grant, the account set's registration
    and at least one computer that reaches it (online or not, D4). MR.ERP is executed server-side as before."""
    _context(context, account=True)
    operation = call(request_identity, context, 'confirm:' + call(text, request_key, length=180))
    call(integer, expected_revision, minimum=1)
    with atomic():
        loaded = _authorize(context)
        history = _history(context)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        target = json.loads(raw)
        _locks(context, target)
        row = _record(name, context)
        if row.actor != context.actor:
            frappe.throw(_('Not Permitted'), frappe.PermissionError)
        if row.confirmation_request:
            if row.confirmation_request != operation or int(row.confirmation_revision) != expected_revision:
                fail('push.request_conflict')
            return {**project(row), 'replayed': True}
        if (row.status != 'prepared' or row.result_unknown or row.revision != expected_revision
                or int(history.record_version) != context.history_version):
            fail('push.native_state_invalid')
        if unresolved(history):
            fail(UNKNOWN_REASON)  # 准备好以后，票上那一次（另一份账套）成了结果不明：先核对。原因记成同一个码，票上照旧是结果不明
        if frappe.conf.get('pearnly_cowork_erp_push_enabled') not in (True, 1):
            fail('ERR_EXPRESS_DISABLED')
        _dispatch_record(row, context)
        if target.get('adapter') == 'express':
            if _evidence_version(target) < 2:
                # ADR-021 之前准备的（证据绑定一把密钥）：重推会换一份新的准备（`_still_confirmable`）
                fail('push.native_target_changed')
            if not has_writer(context.connection, context.account, actor=row.entered_by or row.actor,
                              route_device=row.route_device or ''):
                # 录入人的电脑（定时任务：读文件夹的那台）与公司里能替写的电脑都没有一台够得到这份账套：排上也没人写。
                # 电脑关着不算（D4，开机后写）
                fail('push.no_writer')
        _dispatch_target(context, loaded, target, mode='confirm',
                         payload=json.loads(frappe.db.get_value(RECORD, name, 'payload_json') or '{}'))
        row.confirmation_request, row.confirmation_revision = operation, expected_revision
        row.status, row.reason = 'pending', ''
        _save_record(row, now_utc(), select_history=True)
        return project(row)


def activate(name, *, context, adapter):
    """Internal prepared -> pending transition, without external dispatch."""
    with atomic():
        loaded = _dispatch_context(context, adapter)
        # Target is immutable. Read after connection/history lock before taking
        # its lock identities; final record lock is obtained after those locks.
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        target = json.loads(raw)
        _dispatch_target(context, loaded, target, mode='confirm')
        locks = _locks(context, target)
        row = _record(name, context)
        _dispatch_record(row, context)
        if row.status == 'pending':
            return {**project(row), 'replayed': True}
        if row.status != 'prepared' or row.result_unknown:
            fail('push.native_state_invalid')
        row.status, row.reason = 'pending', ''
        _save_record(row, now_utc(), select_history=True)
        return project(row)


UNKNOWN_REASON = 'ERP_CONFIRMED_PUSH_RESULT_UNKNOWN'
WROTE_ELSEWHERE = UNKNOWN_REASON + ': wrote_other_book'   # 录进了另一本（D-252）：结果不明，不再重发，直接问人
# 一张单丢在电脑手里（CC 被结束、重启、看门狗重启写账线）后重发给原电脑的次数上限：同 ERP 通道（`ack_rules.MAX_ATTEMPTS`），
# 到了就转人工 + 结果不明、不再重发（ADR-021 11-02 修订）
MAX_REDELIVERIES = MAX_ATTEMPTS


def lost_attempts(row):
    """丢在电脑手里几次；代录录到一半、这一次只是在等账套的（:func:`ack` 记了 ``outcome``）不计。"""
    return frappe.db.count(ATTEMPT, {'push_record': row.name, 'status': 'unknown', 'outcome': ['is', 'not set']})


def unresolved(history):
    """这张票（加锁读出的）最近一次推送结果不明、还没核对：回那一条（形状同 :func:`reserve` 按同一份账套挡下的）；不是的回 None。
    :func:`reserve` 的防重键带着连接与账套，换一份账套就认不出来，所以推送入口先按票看一次。只看票上现在指着的那一条：人只能在票上
    核对它。调用方已锁连接与票（账本的写都先锁票，这里再锁记录不会互等）。"""
    name = getattr(history, 'last_push_record', None)
    if not name or getattr(history, 'last_push_status', None) != 'manual':
        return None
    found = frappe.db.get_value(RECORD, name, ['status', 'result_unknown'], as_dict=True, for_update=True)
    if not found or found.status != 'manual' or not found.result_unknown:
        return None
    row = _current(RECORD, name)
    return {**project(row), 'replayed': False, 'blocked_by': row.name, 'blocked_reason': 'unknown'}


def allow_redelivery(name):
    """人点了【重试】（`push.recheck.again`）：结果不明的这条之前要撤的作罢，原来那台来领单时照旧重发给它。别的状态不动。"""
    with atomic():
        row = _current(RECORD, name)
        if row.status == 'manual' and row.result_unknown and getattr(row, 'withdraw_requested', 0):
            row.withdraw_requested = 0
            _save_record(row, now_utc())


def refuse_redelivery(name):
    """结果不明的这条不再交给原来那台核，改问人（``push.recheck.outlet`` 回问人）：重发被拒了（失权、目标变了、锁对不上），或人这次要写的
    是另一本账套（交回去会照原来那本写）。原因带上细节，仍认作结果不明。别的状态不动。"""
    with atomic():
        row = _current(RECORD, name)
        if row.status == 'manual' and row.result_unknown and row.reason == UNKNOWN_REASON:
            row.reason, row.withdraw_requested = UNKNOWN_REASON + ': redeliver_refused', 1  # 它迟到的回执说没写进去就撤掉，不排回去
            _save_record(row, now_utc())


def _resting(row):
    """代录录到一半的上一次在等账套（Express 开着 / 别的电脑在写 / 够不到）、还没歇够：同别的等账套，歇一会儿再重发。"""
    last = frappe.db.get_value(ATTEMPT, row.active_attempt, ['status', 'outcome', 'completed_at'], as_dict=True)
    return bool(last and last.status == 'unknown' and last.outcome == common.STAGE_WAITING_LOCK
                and ack_rules.resting(ack_rules.EXPRESS_OPEN, last.completed_at, now_utc()))


def redeliverable(row, device):
    """这条记录能不能重发给 ``device``（ADR-021 11-02 修订）：原来领它的就是这台电脑（CC 桌面版的投递；服务端 MR.ERP 执行器
    没有电脑，不重发），而且它丢在电脑手里——还在「领取中」（这台又来领单，说明手上这件已经丢了），或者过期后转成了结果不明、
    人还没核对；丢过的次数没到上限。电脑本机记着写没写过（推送记录号，`task_journal`；代录按批次文件读账套），重发不会写第二张。"""
    if not device or (row.written_by_device or '') != device or lost_attempts(row) >= MAX_REDELIVERIES:
        return False
    if getattr(row, 'withdraw_requested', 0):
        return False  # 写着时要撤（:func:`withdraw_pending`）：不重发，按丢了转人工、结果不明（可能已写进去）
    if row.status == 'leased':
        return True
    return row.status == 'manual' and bool(row.result_unknown) and row.reason == UNKNOWN_REASON and not _resting(row)


def lease(name, *, context, adapter, now=None, redeliver=False, writer=''):
    """Claim one known pending record. Never scans or executes an ERP queue.

    ``redeliver``：把丢在原电脑手里的这条重发给它（:func:`redeliverable`）。还「领取中」的写者锁仍在它名下；已转结果不明的锁放开了
    （:func:`_keep_unknown`），重新取，别的单正写着就等它写完（回 ``waiting_lock``，仍是结果不明、下一轮再发）。上一次领单作废（记结果
    不明）、换新 fence；已经交出去的判定（自动推的版本核对）不再重核。"""
    with atomic():
        loaded = _dispatch_context(context, adapter)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        target = json.loads(raw)
        payload = json.loads(frappe.db.get_value(RECORD, name, 'payload_json') or '{}')
        unread = _dispatch_target(context, loaded, target, mode='lease', payload=payload, adapter=adapter)
        locks = _locks(context, target)
        row = _record(name, context)
        _dispatch_record(row, context)
        if redeliver:
            if not redeliverable(row, adapter.device or '') or not row.active_attempt:
                raise LeaseUnavailable()
            if row.status == 'leased':
                if any(lock.holder != row.name or int(lock.holder_fence or 0) != int(row.fence) for lock in locks):
                    raise LeaseUnavailable()
            elif any(lock.holder and lock.holder != row.name for lock in locks) or _older_writer(row, target):
                return {'leased': False, 'reason': 'waiting_lock', 'record': project(row)}
            held = _catalog_gate(row, target, context, payload, getattr(adapter, 'version', ''))
            previous = _current(ATTEMPT, row.active_attempt)
            if held == CATALOG_WAIT or held == CATALOG_FAILED and now_utc(now) - previous.started_at < CATALOG_RETRY:
                # 一时读不到的过一阵再读，读到了照常重发。等着时不占写者锁，后面的单照常写（用户 12-26）
                if row.status == 'leased':
                    _keep_unknown(row, previous, locks)
                    _save_record(row, now_utc(now))
                return {'leased': False, 'reason': CATALOG_WAIT, 'record': project(row)}
            if held:  # 上一次可能已写进去，不能改成要人选单位再推一次：不重发，改问人写没写进去（D-228、D-235）
                raise DispatchRejected('push.native_target_changed')
            if previous.status == 'leased':
                previous.status = 'unknown'
                persist(previous)
        else:
            if row.status != 'pending' or row.result_unknown:
                raise LeaseUnavailable()
            if _automation_human_only(target):
                return _withdraw_automation(row, target, payload, now, why='human_only')
            if _automation_stale(target, context, loaded):
                return _withdraw_automation(row, target, payload, now)
            if _automation_old_writer(target, adapter):
                return _withdraw_automation(row, target, payload, now, why='verify_version')
            gated = masters_gate(row, target, context, now, unread=unread, payload=payload, watch_new=_watch_new(adapter),
                                 version=getattr(adapter, 'version', ''))
            if gated is not None:
                return gated
            if any(lock.holder for lock in locks) or _older_writer(row, target):
                return {'leased': False, 'reason': 'waiting_lock', 'record': project(row)}
        timestamp = now_utc(now)
        token = secrets.token_urlsafe(32)
        fence = int(row.fence or 0) + 1
        attempt_name = _attempt_name(row.name, fence)
        attempt = _new(ATTEMPT, attempt_name, push_record=row.name, workspace=row.workspace,
            client=row.client or '', connection=row.connection, fence=fence, owner_id=adapter.owner,
            token_digest=hashlib.sha256(token.encode()).hexdigest(), binding_generation=row.binding_generation,
            started_at=timestamp, lease_expires_at=timestamp + timedelta(seconds=LEASE_SECONDS), status='leased',
            device=adapter.device or None, device_owner=adapter.device_owner or None, route=adapter.route or None)
        persist(attempt)
        for lock in locks:
            lock.holder, lock.holder_fence, lock.lease_expires_at = row.name, fence, attempt.lease_expires_at
            persist(lock)
        row.status, row.fence, row.active_attempt = 'leased', fence, attempt_name
        row.result_unknown, row.reason = 0, row.reason if not redeliver else ''
        row.lease_owner, row.lease_expires_at = adapter.owner, attempt.lease_expires_at
        # 由哪台电脑写、按哪一档分派（问责；推送记录的 actor 仍是录入人）。每台同时只领一件按它判（`companion.transport`）
        row.written_by_device, row.write_route = adapter.device or None, adapter.route or None
        # 替写（route stand_in，用户 11-17）时这台上替提交人写的人；本人的电脑写为空。只作记录与排查，不对用户显示
        row.writer = writer or (row.writer if redeliver else None) or None  # 重发给原电脑：照旧
        _save_record(row, timestamp)
        return {'leased': True, 'record': project(row), 'fence': fence, 'attempt_token': token,
                'payload': deepcopy(json.loads(row.payload_json)), 'target': deepcopy(json.loads(row.target_json))}


AUTOMATION_CHANGED = 'push.automation_changed'
PARTY_UNREAD = 'party_unread'   # 同 `push.application.service.PARTY_UNREAD`（冻结目标里的键）
CHOICE_PARTY = 'choice_needed:party'   # 同推送准备要人选对方时记的原因（网页 / LINE 显示「请先为此发票选择账套中的对应项」）
MASTERS_WAITING = ('reading', 'offline')
# 冻结目标里：准备时这份账套的科目表从没读到过（12-15 a，`push.application.service.prepare` 记）
MASTERS_UNREAD = 'masters_unread'


CATALOG_JUDGED = 'catalog_judged'   # 冻结目标里：准备时物料目录是带全的那几版 CC 报的，单位题判过了（12-29 D-235）
CHOICE_UNIT = 'choice_needed:unit'
CATALOG_WAIT = 'waiting_masters'
CATALOG_FAILED = 'cowork.masters.failed'
CATALOG_RETRY = timedelta(minutes=30)   # 结果不明的重发时目录读不到，从上次领单起最多等这么久，再改问人


def _catalog_gate(row, target, context, payload, version) -> str:
    """准备时物料目录还是旧版 CC 报的（没有物料单位，单位题没法判）或从没读到，现在是更新过的电脑来领：先请它把目录读回来，再核票面单位
    （12-29 D-235：不然 24 个照写成 24 箱）。回空串 = 照常交；:data:`CATALOG_WAIT` = 先不交，等读回；别的 = 不能交的原因（认不出是哪个
    单位的 :data:`CHOICE_UNIT`，人再推时出题）。旧版电脑来领的照旧交，不拦。没人在场的自动推一律核（用户 12-30；之前排的不管判没判过都带着「判过了」）。"""
    if (target.get('adapter') != 'express' or (target.get(CATALOG_JUDGED) and not isinstance(target.get('automation'), dict))
            or not request_contracts.full_catalog(version)):
        return ''
    payload = payload if isinstance(payload, dict) else {}
    lines = [line for line in payload.get('items') or () if isinstance(line, dict) and line.get('item_mode') in common.STOCK_ITEM_MODES
             and str(line.get('unit') or '').strip() and not line.get('unit_code') and not line.get('factor')]
    if not lines:
        return ''
    found = account_pool.facts(row.connection, context.account) or {}
    if not request_contracts.full_catalog(found.get('_catalog_version')):
        masters = _read_masters(row, context)
        state = masters.get('catalog_state') or (masters.get('state') if masters.get('present') is False else '')
        return CATALOG_WAIT if state in MASTERS_WAITING else CATALOG_FAILED if state == 'failed' else ''
    facts = book_questions.facts_of_catalog(account_pool.masters(found))
    asked = book_questions.unit_questions(facts, lines, payload.get('direction')) if facts else ()
    return CHOICE_UNIT if any(not question['new'] for question in asked) else ''


def _read_masters(row, context):
    """这份账套主档此刻的状况，该读的请电脑读（`connections.ensure_account_masters`）。"""
    try:
        return connections.ensure_account_masters(row.connection, context.account, actor=row.actor)
    except frappe.PermissionError:
        raise
    except frappe.ValidationError:
        # 这份账套在连接上已不成立（键不合法、连接类型变了）：同领单核对目标不成立，交给领单方隔离这一条（`transport` 认这个错）
        raise DispatchRejected('push.native_target_changed') from None


def masters_gate(row, target, context, now=None, *, unread=(), payload=None, watch_new=False, version=''):
    """排队时主档还没读到的单，电脑来领时先按这份账套此刻的主档核一次（一处判定，直写、代录、LINE 保存、定时任务、自动推送的
    Express 推送都在 :func:`lease` 经这里）。两种（可同时有）：

    - 对方资料没读到（冻结目标 ``party_unread``，`push.application.service.defer_unread`，12-15 主会话定 A）：客户 / 供应商读回了，
      都只有一个档（或没有）→ 照常交（载荷没挂对方码，写入端按税号找）；有一个是同税号几个档，或散客在账套里没有唯一的散客档（12-23）→ 转人工，原因同准备时要人选对方
      （``choice_needed:party``），人再推时出「客户编号 / 供应商编号」题。
    - 准备时有主档表没读到（``unread``：冻结目标 :data:`MASTERS_UNREAD` 或部署前的旧记录，:func:`_dispatch_target` 判，12-15 a）：
      此刻读到了的每一类，本单点名用的码（科目、对方、存货、部门、仓、存货科目组）都在 → 照常交（读回是
      系统自己造成的变化，不算目标已变）；有不在的、或旧版电脑（``watch_new``）来领而要新建的对方 / 存货已有同税号 / 同名档 → 目标真变了，
      同领单核对不过（抛 :class:`DispatchRejected`，领单方转人工「推送目标已变更」，人再推按读回的主档重新准备、要选时出题；
      `referenced.unread_mismatch`）。此刻仍没读到的那一类（科目表在内）不等、不核、不转人工，照常交——同 main 原行为（12-16 主会话定：
      只因主档没读到不改已有行为，Express 不拦我们不拦）。

    对方资料还没读回：请电脑读（同一份账套同一时刻只排一个，反复来领不重复排），在读 / 离线先不交、记录照旧排队（回
    ``waiting_masters``）；读不到 / 要更新 / 账套不在电脑上 → 转人工，原因是那一句主档状态（读请求领了不交回，租约到期后换台或
    记失败，不会一直在读）。不是这种单回 None。``version``：来领的 CC 桌面版版本（:func:`_catalog_gate`）。"""
    held = _catalog_gate(row, target, context, payload, version) if isinstance(target, dict) else ''
    if held:
        return {'leased': False, 'reason': held, 'record': project(row)} if held == CATALOG_WAIT else _party_manual(row, held, now)
    pending = target.get(PARTY_UNREAD) if isinstance(target, dict) else None
    unread = list(unread or ())
    if not pending and not unread:
        return None
    from pearnly_core.express_rules.push import choices as choice_rules

    config = account_pool.masters(account_pool.facts(row.connection, context.account) or {})
    parties_read = all(isinstance(config.get(key), list) for key in ('reported_customers', 'reported_suppliers'))
    if parties_read or not pending:
        several = any(len(choice_rules.several_party_rows(config, item.get('direction'), item.get('tax'))) >= 2
                      for item in pending or () if isinstance(item, dict))
        # 散客：账套里的散客档就是「เงินสด」、或一个都没有（照标准新建，用户 12-28）就照写；有几个、编码不同、客户表没报全的转人工选一次
        walk_in = [item for item in pending or () if isinstance(item, dict) and item.get('tax') == choice_rules.WALK_IN]
        if several or any(not choice_rules.walk_in_settled(config, day=bool(item.get('day'))) for item in walk_in):
            return _party_manual(row, CHOICE_PARTY, now)
        # 空科目表同「没读到」（Express 账套总有科目；原 ``chart_read`` 同一口径）：不核科目，其余读到的类别照核
        checked = config if config.get('reported_accounts') else {k: v for k, v in config.items() if k != 'reported_accounts'}
        if unread and unread_mismatch(payload or {}, checked, unread, watch_new=watch_new):
            raise DispatchRejected('push.native_target_changed')
        return None
    masters = _read_masters(row, context)
    # 只差对方资料：看对方资料那一块的状态（`account_masters.view`）
    found = (masters.get('party_state') or masters.get('state')) or ''
    if found in MASTERS_WAITING:
        return {'leased': False, 'reason': 'waiting_masters', 'record': project(row)}
    return _party_manual(row, 'cowork.masters.' + (found if found in ('failed', 'update_needed', 'unavailable') else 'failed'),
                         now)


def _party_manual(row, reason, now, *, select=False):
    """排队中的这条转人工（同 :func:`quarantine_pending`，排队中不持写者锁）：票上显示原因，人处理后再推。``select``：票上还指着
    更早的记录时也换成这一条（已准备没确认的那种原来不抄到票上，`withdraw_several`）。"""
    row.status, row.reason = 'manual', reason
    _save_record(row, now_utc(now), select_history=select)
    return {'leased': False, 'reason': reason, 'record': project(row)}


def _automation_human_only(target):
    """网页上传 / LINE 触发的自动推（冻结的 ``automation.trigger`` 是 upload / line）一律不写、撤成提议：这两处永远要人点
    （用户 12-15）。扫描已不会再建这种记录，这里接住部署前在途的、别的环境残留的。人发起的单没有 ``automation``，不核。"""
    automation = target.get('automation')
    if not isinstance(automation, dict):
        return False
    from pearnly_cowork.push.automation import rules as automation_rules  # 只有自动推的单才用得着

    return automation.get('trigger') in (automation_rules.UPLOAD, automation_rules.LINE)


def _automation_stale(target, context, loaded):
    """自动推的单（冻结了 ``automation``）领单时再核一次（数字会计员第 3 期第 5 条）：票的版本（`_dispatch_context` 已核）、
    这家当前档位、这张单用得着的账套记忆与公司规则、账套记忆定的科目 / 现 / 赊有没有被同账套的人刚改掉同一个值（R1，
    ``overrule``），任一变了就不写旧判定。人发起的单没有这一项，不核。"""
    automation = target.get('automation')
    if not isinstance(automation, dict):
        return False
    from pearnly_cowork.push.automation import service as automation_service  # 只有自动推的单才用得着

    rows = (loaded.evidence.snapshot or {}).get('account_sets') or []
    if isinstance(rows, str):
        rows = json.loads(rows)
    account = next((row for row in rows if isinstance(row, dict)
                    and normalize_express_account_key(row.get('source_id')) == context.account), None)
    current = automation_service.current_hash(context.history_version, context.connection, context.account, account,
                                              automation.get('scope'), automation.get('overrule'))
    return current != automation.get('hash')


def _automation_old_writer(target, adapter):
    """自动推的单来领的电脑回不了写入核对（CC 桌面版低于 ``VERIFY_MIN_VERSION``，或没报版本）：判定时写的电脑都够新，之后
    上线 / 配对的旧版电脑也可能领到（审查处理 10-16）。人发起的单不核。"""
    if not isinstance(target.get('automation'), dict):
        return False
    from pearnly_cowork.push.automation import rules as automation_rules

    return not automation_rules.verify_capable([adapter.version])


def _withdraw_automation(row, target, payload, now, why='automation_changed'):
    """领单时判定已过时、或来领的电脑太旧：这条作废（``cancelled``，不写），票改记成提议（冻结这份载荷的做法），人在待处理里推。"""
    from pearnly_cowork.push.automation import rules as automation_rules

    automation = target.get('automation') or {}
    timestamp = now_utc(now)
    row.status, row.reason, row.completed_at = 'cancelled', AUTOMATION_CHANGED, timestamp
    _save_record(row, timestamp)
    proposal = automation_rules.proposal(automation.get('class'), automation.get('tier'), automation.get('trigger'),
                                         payload, {}, at=timestamp.replace(tzinfo=None).isoformat())
    push_state.withdraw_automation(row, why, proposal=proposal)
    return {'leased': False, 'reason': 'automation_changed', 'record': project(row)}


def _receipt_scope(context, adapter):
    _adapter(context, adapter)
    # Receiving an already-authorized attempt's result must remain possible
    # after its human actor loses access. It grants no new write or dispatch.
    connection = _current('Cowork ERP Connection', context.connection)
    if (connection.workspace, connection.client or '') != (context.workspace, context.client or ''):
        frappe.throw(_('Not Permitted'), frappe.PermissionError)
    history = _current('Cowork OCR History', context.history)
    if (history.workspace, history.client or '') != (context.workspace, context.client or ''):
        frappe.throw(_('Not Permitted'), frappe.PermissionError)


def quarantine_pending(name, *, context, adapter, reason):
    """Isolate a definitely rejected queue head without releasing writer locks.

    The internal adapter must first establish a definite authorization or frozen
    target rejection. This path grants no dispatch authority and preserves every
    previous attempt and receipt, including a finished failed attempt's fence.
    """
    # payload_version_outdated：池里够得到这份账套的电脑没有一台支持这张单的载荷版本（只能等人更新 CC 桌面版），与以前
    # 准备时就拦下同一个原因码与词条；隔离后同一账套后面的单照常写（第 3 批审查）
    reasons = {'push.native_history_changed', 'push.native_target_changed',
               'push.native_target_mismatch', 'companion.queue_access_revoked', 'payload_version_outdated'}
    if not isinstance(reason, str) or reason not in reasons:
        fail('push.native_request_invalid')
    with atomic():
        _receipt_scope(context, adapter)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        locks = _locks(context, json.loads(raw))
        row = _record(name, context)
        if row.status != 'pending' or row.result_unknown:
            fail('push.native_state_invalid')
        # Another record may own a shared endpoint/account writer. Its lock is
        # irrelevant to this non-dispatching transition and must remain intact.
        if any(lock.holder == row.name for lock in locks):
            fail('push.native_lock_conflict')
        if row.active_attempt:
            attempt = _current(ATTEMPT, row.active_attempt)
            if (attempt.push_record != row.name or int(attempt.fence) != int(row.fence)
                    or attempt.status != 'finished'):
                fail('push.native_stale_attempt')
        elif row.fence or frappe.db.sql(
                'SELECT name FROM `tabCowork Push Attempt` WHERE push_record=%s LIMIT 1 FOR UPDATE',
                (row.name,)):
            # A missing pointer must not erase evidence that dispatch occurred.
            fail('push.native_stale_attempt')
        row.status, row.reason = 'manual', reason
        _save_record(row, now_utc())
        return project(row)


# 冻结给某台电脑、还没写完的定时任务单（`reroute` 跟着改挂；`release_route` 那台退役时转人工）
_ROUTED_OPEN = ('prepared', 'pending', 'leased')


def _routed(device, statuses, *, connection=''):
    """冻结给 ``device`` 的这几种状态的记录名：先不加锁挑（``route_device`` 没有索引，加锁读会锁住扫过的每一行），调用方再按
    主键逐张锁住复核。平时没有这种记录。"""
    query = 'SELECT name FROM `tabCowork Push Record` WHERE route_device=%s AND status IN %s'
    values = [device, tuple(statuses)]
    if connection:
        query += ' AND connection=%s'
        values.append(connection)
    return [row[0] for row in frappe.db.sql(query + ' ORDER BY name', tuple(values))]


def reroute(connection, old, new):
    """同一台电脑的旧记录 ``old`` 在这条连接上改挂到 ``new``（`companion.devices._move`：1.6 升 1.7.0 时补丁建的旧电脑被
    新登记的记录接手等）：这条连接上冻结给 ``old``、还没写完的定时任务单（已准备 / 排队 / 正在写）改由 ``new`` 写
    （ADR-021 第 51 条，10-16 审查）。不然 ``new`` 来领时按 ``route_device`` 筛不到它们，``old`` 又已退役，单子永远排着。
    正在写的那件照常由原来的尝试回执（回执不看 ``route_device``），只是租约过期回收后由 ``new`` 接着领。

    调用方已锁这条连接与密钥行（加锁顺序 Connection → Credential → 推送记录 → Device）；不改状态、不碰写者锁，只换这一列
    （升一次版本）。回改了几张。"""
    if not connection or not old or not new or old == new:
        return 0
    moved = 0
    for name in _routed(old, _ROUTED_OPEN, connection=connection):
        row = _current(RECORD, name)
        if row.connection != connection or row.route_device != old or row.status not in _ROUTED_OPEN:
            continue
        row.revision = int(row.revision or 0) + 1
        row.updated_at = now_utc()
        ledger_documents.reroute(row, new)
        moved += 1
    return moved


def release_route(device, *, reason='push.no_writer', connection='', operator_only=False):
    """电脑 ``device`` 退役（「电脑」列表移除、没人认领的旧电脑一把密钥都不剩，且没有同一台的新记录接手）：冻结给它、还在排队的
    定时任务单再也没人写，转人工，原因用现有的 ``push.no_writer``（「没有可写入该账套的电脑」，待处理页显示、能重推），
    不让它永远停在「推送中」（ADR-021 第 51、53 条，10-16 审查）。已准备的确认时自会按同一原因被拒；正在写的照常等回执或
    租约过期转「结果不明」。排队的单不持写者锁（领取时才取），这里不碰锁。

    ``connection``：只管这条连接上的；``operator_only``：只管代录的（:func:`release_operators`）。

    调用方在锁电脑行之前调用（加锁顺序：推送记录在电脑行之前）。回转了几张。"""
    from pearnly_core.express_operator import contracts as operator_contracts

    if not device:
        return 0
    moved = 0
    for name in _routed(device, ('pending',), connection=connection):
        row = _current(RECORD, name)
        if row.status != 'pending' or row.result_unknown or row.route_device != device:
            continue
        if operator_only and not operator_contracts.is_operator(row.payload_json):
            continue
        row.status, row.reason = 'manual', reason
        _save_record(row, now_utc())
        moved += 1
    return moved


def release_operators(connection, device):
    """电脑 ``device`` 在 ``connection`` 上断开了（CC 桌面版「断开连接」，一把有效密钥都不剩；`companion.devices.after_revoke`）：
    钉给它、还在排队的代录单转人工（同 ERP `cc_desktop.jobs.release_pins`），重来时钉发起人自己的另一台。定时任务的单不动：
    读文件夹的那台没退役，重新连上照旧由它写。结果不明的不动。调用方同 :func:`release_route`。"""
    return release_route(device, connection=connection, operator_only=True) if connection else 0


def _attempt(row, adapter, token, fence):
    call(integer, fence, minimum=1)
    call(text, token, length=256)
    if int(row.fence or 0) != fence or row.lease_owner != adapter.owner or not row.active_attempt:
        fail('push.native_stale_attempt')
    attempt = _current(ATTEMPT, row.active_attempt)
    if (attempt.push_record != row.name or int(attempt.fence) != fence or attempt.owner_id != adapter.owner
            or attempt.binding_generation != adapter.binding_generation
            or not hmac.compare_digest(attempt.token_digest, hashlib.sha256(token.encode()).hexdigest())):
        fail('push.native_stale_attempt')
    return attempt


def _own(row, locks):
    """还在这条记录名下的写者锁：结果不明的已经放开（:func:`_keep_unknown`），这会儿可能是别的单在写，不能动。"""
    return [lock for lock in locks if lock.holder == row.name]


def _release(row, locks):
    for lock in locks:
        if lock.holder != row.name or int(lock.holder_fence or 0) != int(row.fence):
            fail('push.native_lock_conflict')
        lock.holder, lock.holder_fence, lock.lease_expires_at = None, 0, None
        persist(lock)


def _response(branch, stage, docnum, line_modes, meta, adapter='express'):
    if adapter == 'mrerp':
        return {'ok': stage == common.STAGE_SUCCESS,
                'mrerp_bill_no': docnum if stage == common.STAGE_SUCCESS else None,
                'meta': {**common.sanitize_push_meta(meta), 'stage': stage}}
    body = {'ok': stage == common.STAGE_SUCCESS, 'express_docnum': docnum if stage == common.STAGE_SUCCESS else None}
    # Both source ACK callers only pass line modes on success; the response
    # builder's ability to accept them on other stages was not a live contract.
    modes = deepcopy(line_modes) if stage == common.STAGE_SUCCESS else None
    if modes:
        body['line_modes'] = modes
        fallback = [m for m in modes if m.get('mode') == common.ITEM_MODE_DIRECT and m.get('reason')]
        if branch == 'legacy' and fallback:
            body['fallback_count'] = len(fallback)
    clean = common.sanitize_push_meta(meta)
    # The stage in the trusted ACK is authoritative, not a stale metadata field.
    clean['stage'] = stage
    # 只列这次真新建的存货（行上 created 为真）；以前把所有行的存货码都列进来，11-19 被误读成「CC 新建了存货」
    created = [m['stkcod'] for m in modes or () if m.get('stkcod') and m.get('created') is True]
    if branch == 'legacy' and created and 'created_masters' not in clean:
        clean['created_masters'] = created
    # 这一件新建的主档行（CC 桌面版 meta.new_masters，12-05）：留下净化后的那份，收回执时并进账套资料（:func:`ack`）
    masters = report_rules.sanitize_new_masters((meta or {}).get(report_rules.NEW_MASTERS_META)
                                                if isinstance(meta, dict) else None)
    if masters:
        clean[report_rules.NEW_MASTERS_META] = masters
    body['meta'] = clean
    if masters:
        try:
            encode(body)
        except PushLedgerError:
            # 加上新建主档行整份回执超过存储上限（`contracts.encode` 会拒收整份回执）：先去掉它再存，其余 meta 不丢；
            # 目录等下一次定时读回（12-05）
            clean.pop(report_rules.NEW_MASTERS_META)
    return body


def _merge_new_masters(row, target, masters):
    """回执里新建的主档行并进账套资料（`completion.new_masters`）：只是让判定早一点看见刚建的档，下一次定时读回本来就会带上，出错
    不挡这件回执本身——回到保存点、记日志，回执照常收。数据库冲突照常往外交给整笔重来（`conflicts.is_conflict`）。"""
    point = 'cowork_new_masters_' + uuid4().hex
    frappe.db.savepoint(point)
    try:
        completion.new_masters(row, target, masters)
    except Exception as error:
        if conflicts.is_conflict(error):
            raise
        frappe.db.rollback(save_point=point)
        frappe.log_error(title='Cowork CC receipt new masters merge failed', message=frappe.get_traceback()[-3000:])


def ack(name, *, context, adapter, fence, attempt_token, success, outcome=None,
        express_docnum=None, error=None, line_modes=None, meta=None, now=None, version=''):
    """``version``：回这份回执的 CC 桌面版版本（判代录的等待核没核过，`ack_rules.unchecked`）。"""
    if type(success) is not bool or (line_modes is not None and (
            not isinstance(line_modes, list) or any(not isinstance(x, dict) for x in line_modes))):
        fail('push.native_request_invalid')
    with atomic():
        _receipt_scope(context, adapter)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        target = json.loads(raw)
        locks = _locks(context, target)
        row = _record(name, context)
        attempt = _attempt(row, adapter, attempt_token, fence)
        checked_by_person = success and _checked_by_person(row, attempt)
        if row.status == 'success' and not checked_by_person:
            return {**project(row), 'replayed': True}  # never replace a success receipt
        transition = acknowledgement(branch=row.branch, attempt=int(row.wire_attempt),
            success=success, outcome=outcome, error=error)
        docnum = call(text, express_docnum, length=140, optional=True) or None
        response = _response(row.branch, transition.stage, docnum, line_modes, meta, target.get('adapter') or 'express')
        response_json = call(encode, response)
        ack_digest = call(digest, [transition.stage, success, docnum, error, line_modes, meta])
        if written_book.misplaced(response.get('meta'), row.payload_json, row.written_by_device or '', row.account_key,
                                  lambda path: account_pool.canonical(row.connection, row.written_by_device or '', path),
                                  first_book(row.connection, row.written_by_device or '')) if success else written_book.kept_out(response.get('meta'), row.payload_json):
            return _misplaced(row, attempt, target, locks, response, docnum, transition, checked_by_person, now)
        if checked_by_person:
            attempt.ack_digest = ack_digest  # 同一份回执再来认得出（下面各路都保存这次尝试）
            if row.status == 'success':
                # 人核对后记了已入账：电脑后来报上的才是真单号与真结果，人填的（可能填错、没填）让给它
                return _late_success(row, attempt, target, response, response_json, docnum or row.external_docnum, now)
            return _late_after_check(row, attempt, target, response, response_json, docnum, now)
        if attempt.status == 'finished':
            if attempt.ack_digest != ack_digest and _late_partial(row, attempt, success, docnum):
                return _late_success(row, attempt, target, response, response_json, docnum, now)
            if attempt.ack_digest != ack_digest:
                fail('push.native_ack_conflict')
            return {**_wire(row), 'replayed': True}
        if row.status not in {'leased', 'manual'} or (row.status == 'manual' and not row.result_unknown):
            fail('push.native_stale_attempt')
        timestamp = now_utc(now)
        # 直写说「账套里可能已经有这张」（A14，12-27，``meta.maybe_written``）：同代录那种收法——电脑按「等账套」回的（上次的写入程序
        # 还在跑）歇着不计次，回要人处理的（撤不了、认不清）每次计一次；都只回原电脑
        direct = common.direct_maybe_written(success, meta)
        if direct or common.operator_maybe_written(success, meta) or (
                _sent_back(row, attempt) and ack_rules.unchecked(
                    success, transition.stage, error, version=version,
                    operator=_operated(row))):
            # 代录录到一半断了（12-22）：同租约过期（:func:`recover_expired`）——结果不明，只重发给原电脑
            if attempt.status == 'leased':
                # 直写：留下上次的单号与原因（净化后的回执不带这一栏），人核对时查得到
                noted = {common.DIRECT_MAYBE_WRITTEN: common.clean_direct_maybe_written(meta)} if direct else {}
                if ack_rules.rests(transition.reason):  # 只是在等账套：不计次数、歇够了再重发（:func:`_resting`）
                    attempt.outcome, attempt.completed_at = transition.stage, timestamp
                    # 在等什么、等哪张：同一本后面排着的据此说明（`express_wait.held_by`）；这条记录自己仍按结果不明显示
                    attempt.response_json = call(encode, {**response, 'meta': {
                        **(response.get('meta') or {}), **noted, ack_rules.WAITING_FOR: transition.reason}})
                elif noted:
                    attempt.response_json = call(encode, {**response, 'meta': {**(response.get('meta') or {}), **noted}})
                _keep_unknown(row, attempt, locks)
                masters = (response.get('meta') or {}).get(report_rules.NEW_MASTERS_META)
                if masters:
                    _merge_new_masters(row, target, masters)
                _save_record(row, timestamp)
            # 回给电脑的照这一轮本来的结论（回执协议里没有结果不明这一种，同 :func:`_wire`）
            return {**project(row), 'status': transition.status, 'result_unknown': False, 'response_body': response,
                    'kept_unknown': True, 'replayed': False}
        _release(row, locks if row.status == 'leased' else _own(row, locks))
        attempt.status, attempt.ack_digest = 'finished', ack_digest
        attempt.outcome, attempt.response_json, attempt.completed_at = transition.stage, response_json, timestamp
        persist(attempt)
        row.status, row.reason, row.response_json = transition.status, transition.reason, response_json
        row.wire_attempt = transition.attempt
        row.failure_count = int(row.failure_count or 0) + int(transition.stage in {common.STAGE_FAILED, common.STAGE_ROLLED_BACK})
        row.result_unknown, row.lease_expires_at = 0, None
        row.external_docnum = docnum if transition.status == 'success' else None
        row.completed_at = timestamp if transition.status in {'success', 'manual'} else None
        checked = None
        # 电脑这一件新建的主档行先并进这份账套资料的目录（同名 / 相似判定不等定时读回，12-05）。直写只在写成时报；代录开工前建的档
        # 录没录成都留在账套里，转人工的回执也带
        masters = (response.get('meta') or {}).get(report_rules.NEW_MASTERS_META)
        if masters:
            _merge_new_masters(row, target, masters)
        asked = (response.get('meta') or {}).get(common.CHOICE_META) or {}
        if asked.get('code') == UNIT_CHOICE:
            account_pool.add_units(row.connection, row.account_key, asked.get('unit_table'))  # 单位题的选项：这份账套没读过单位表时记下（12-22）
        if transition.status == 'success':
            completion.success(row, timestamp)
            checked = _written_check(row, target, response)
        withdrawn = bool(getattr(row, 'withdraw_requested', 0)) and (transition.status == 'pending' or (
            transition.status == 'manual' and _error_code(error) in NEEDS_PERSON_CODES))
        if withdrawn:
            # 写着时要撤（:func:`withdraw_pending`，12-03 NLT #8）、这一轮没写进去（要再排，或写前就拒、整单没写）：撤掉，不再派；
            # 别的转人工（可能已写进去）照记转人工
            row.status, row.reason, row.completed_at = 'cancelled', WITHDRAWN, timestamp
        # Preserve owner/active_attempt for exact duplicate ACK verification;
        # they no longer confer a lease and the next claim has a higher fence.
        _save_record(row, timestamp)
        if withdrawn:
            push_state.withdrawn(row)
        if row.status in ('cancelled', 'manual'):
            _written_earlier(row, now)
        if checked == written_check.MISMATCH and isinstance(target.get('automation'), dict):
            _automation_mismatch(row, target)
        return {**_wire(row), 'replayed': False}


def first_book(connection, device):
    """``任务号 → 这台电脑领过的、这个代录任务最早那条推送是哪本账套``（`express_operator.written_book`，D-252；同 ERP `cc_desktop.jobs`）。"""
    def earliest(task):
        rows = frappe.get_all(RECORD, filters={'connection': connection, 'written_by_device': device, 'payload_json': ['like', f'%"{task}"%'],
                                               'created_at': ['>', now_utc() - timedelta(seconds=written_book.KEEP_SECONDS)]},
                              fields=['payload_json as payload', 'account_key as book'], order_by='created_at asc', limit_page_length=written_book.EARLIER_MAX)
        return written_book.earliest_of(rows, task)
    return earliest


def _misplaced(row, attempt, target, locks, response, docnum, transition, checked, now) -> dict:
    """代录报写成了、录进的却是另一本（`express_operator.written_book`，D-252；同 ERP `cc_desktop.jobs._misplaced`）：不记成功，结果不明、直接问人，
    不再交给电脑。人已经核对过的、这次已有结论的不动。实际录进哪本与单号留在这次尝试的回执里，另记一条错误日志，那张要人去作废。"""
    where = written_book.noted(response.get('meta'), docnum, row.account_key, lambda path: account_pool.canonical(row.connection, row.written_by_device or '', path),
                               lambda: row.account_key in account_pool.writable_reach(row.connection, row.written_by_device or ''))
    frappe.log_error(title='Express operator document written into another account set',
                     message=f"{row.name} {row.history} wanted {row.account_key} wrote {where['book'] or '?'} docnum {docnum or '-'}")
    if checked or attempt.status == 'finished':
        return {**_wire(row), 'replayed': True}
    if row.status not in {'leased', 'manual'} or (row.status == 'manual' and not row.result_unknown):
        fail('push.native_stale_attempt')
    kept = {'status': transition.status, 'result_unknown': False, 'response_body': response, 'kept_unknown': True, 'replayed': False}
    if row.reason == WROTE_ELSEWHERE:
        return {**project(row), **kept}   # 同一份回执再来：记过了
    timestamp = now_utc(now)
    attempt.response_json = call(encode, {**response, 'meta': {**(response.get('meta') or {}), written_book.ELSEWHERE: where}})
    _keep_unknown(row, attempt, locks if row.status == 'leased' else _own(row, locks), WROTE_ELSEWHERE)
    row.response_json = attempt.response_json   # 票上问人时说清录进了哪本、几号
    masters = (response.get('meta') or {}).get(report_rules.NEW_MASTERS_META)
    if masters:
        _merge_new_masters(row, target, masters)   # 主档是建在要写的那本里的
    _save_record(row, timestamp)
    return {**project(row), **kept}


def _sent_back(row, attempt) -> bool:
    """这一次是结果不明重发给原电脑的（上一次领单至今没有结论）：它没核就回的（`ack_rules.unchecked`）不当没写进去（D-228）。"""
    fence = int(attempt.fence or 0)
    return fence > 1 and frappe.db.get_value(ATTEMPT, _attempt_name(row.name, fence - 1), 'status') == 'unknown'


def _operated(row) -> bool:
    from pearnly_core.express_operator import contracts as operator_contracts

    return operator_contracts.is_operator(getattr(row, 'payload_json', None))


def _attempt_name(record, fence) -> str:
    return 'CWPA-' + digest([record, fence])[:48]


def _wire(row):
    """回执的投影：写着时被撤掉的（:func:`withdraw_pending`）这边记撤掉，回给电脑的照这一轮本来的结论（等账套 / 失败退回排队，
    写前拒转人工）——回执协议（`queue_contracts.ack_response`）里没有撤掉这一种；电脑不会再领到它。"""
    out = project(row)
    if row.status == 'cancelled' and row.reason == WITHDRAWN and getattr(row, 'withdraw_requested', 0):
        stage = ((out.get('response_body') or {}).get('meta') or {}).get('stage')
        out['status'] = 'manual' if stage in (common.STAGE_NEEDS_MAPPING, common.STAGE_NEEDS_REVIEW) else 'pending'
    if row.status == 'manual' and row.reason == CONFIRMED_NOT_ENTERED and row.external_docnum:
        out['status'] = 'success'  # 人说没有入账、后来报写成了的（:func:`_late_after_check`）：回执收下了，不用再报
    return out


def _late_partial(row, attempt, success, docnum):
    """代录 held（11-14）：这条记录这一次尝试按「未完成 + 半截单号」收过回执、之后没有再派过（还是这一次尝试），人在 Express 里
    答完框、单存完后同一次投递补报「已写入 + 那个单号」：只收这一种（``common.late_partial_success``）。"""
    stored = json.loads(row.response_json or '{}') if row.response_json else {}
    return (row.active_attempt == attempt.name and isinstance(stored, dict)
            and common.late_partial_success(success, row.status, stored.get('meta'), docnum))


CONFIRMED_NOT_ENTERED = 'confirmed_not_entered'


def _checked_by_person(row, attempt):
    """这次写入的结论是人核对后记下的（:func:`resolve_unknown`），电脑还没回过这一次。"""
    return row.active_attempt == attempt.name and attempt.status == 'finished' and not attempt.ack_digest


def _late_after_check(row, attempt, target, response, response_json, docnum, now):
    """人核对说没有入账，原来那台电脑后来才报写成了：不能丢——账套里确实有这张。照实记成功与单号；人已经又推了一次（同一张票同一去向
    只许一条活动记录，``active_key``）、这会儿没有电脑在写的那次撤掉（退回来重排的也撤），不写第二张。

    那次正被电脑写着、或也结果不明的：要它撤（没写进去就撤掉、不再重发），这一条先留在原来的结论上、记下单号；那次没写进去时由
    :func:`_written_earlier` 转成功。那次已经写成的，账套里就是两张：票上显示后一次的结果。这两种都记一条错误日志带两边的单号。"""
    timestamp = now_utc(now)
    found = frappe.db.get_value(RECORD, {'active_key': row.document_key, 'name': ['!=', row.name]}, 'name', for_update=True)
    newer = _current(RECORD, found) if found else None
    if newer is not None and newer.status in ('prepared', 'pending'):
        newer.status, newer.reason, newer.completed_at = 'cancelled', WITHDRAWN, timestamp
        _save_record(newer, timestamp)
        push_state.withdrawn(newer)
    elif newer is not None:
        frappe.log_error(title='Cowork Express write landed after a person said it was not entered',
                         message=f'{row.history}: {row.name} wrote {docnum or "-"}; now {newer.name} {newer.status} {newer.external_docnum or "-"}')
        if newer.status != 'success' and not getattr(newer, 'withdraw_requested', 0):
            newer.withdraw_requested = 1
            _save_record(newer, timestamp)
        attempt.response_json = response_json
        persist(attempt)
        row.external_docnum, row.response_json = docnum, response_json
        _save_record(row, timestamp)
        return {**_wire(row), 'replayed': False}
    return _late_success(row, attempt, target, response, response_json, docnum, now, select=_no_live_push(row))


def _no_live_push(row) -> bool:
    """票上现在指着的那次推送没有在路上、没写成（没有、就是它、撤掉了、转人工了）：迟到的写成要写回票上，不然票上一直是没入账。"""
    current = frappe.db.get_value('Cowork OCR History', row.history, 'last_push_record', for_update=True)
    if not current or current == row.name:
        return True
    found = frappe.db.get_value(RECORD, current, ['status', 'result_unknown'], as_dict=True)
    return not found or (found.status not in ACTIVE_STATUSES and not found.result_unknown)


def _earlier_written(row):
    """同一张票同一去向，人说过没有入账、电脑后来报写成了的那一条（:func:`_late_after_check` 记了单号、还没转成功的）；没有回 None。"""
    return frappe.db.get_value(RECORD, {'history': row.history, 'document_key': row.document_key, 'name': ['!=', row.name], 'status': 'manual',
                                        'reason': CONFIRMED_NOT_ENTERED, 'result_unknown': 0, 'external_docnum': ['is', 'set']}, 'name')


def written_earlier(row) -> bool:
    """这条结果不明的，同一张票前一次其实已经写成（:func:`_earlier_written`）：不能再让电脑写，问人。"""
    return bool(_earlier_written(row))


def _written_earlier(row, now) -> None:
    """后一次推送没写进去、有了结论：前一次其实写成了的转成功，写回票上，不再叫人重推。"""
    found = _earlier_written(row)
    if not found:
        return
    earlier = _current(RECORD, found)
    attempt = _current(ATTEMPT, earlier.active_attempt)
    _late_success(earlier, attempt, json.loads(earlier.target_json), json.loads(earlier.response_json), earlier.response_json,
                  earlier.external_docnum, now, select=_no_live_push(earlier))


def _late_success(row, attempt, target, response, response_json, docnum, now, *, select=False):
    """把收过「未完成」的这一条改成已写入（不再动写者锁：收未完成时已放）。"""
    timestamp = now_utc(now)
    attempt.outcome, attempt.response_json, attempt.completed_at = common.STAGE_SUCCESS, response_json, timestamp
    persist(attempt)
    row.status, row.reason, row.response_json = 'success', '', response_json
    row.result_unknown, row.lease_expires_at, row.external_docnum, row.completed_at = 0, None, docnum, timestamp
    completion.success(row, timestamp)
    masters = (response.get('meta') or {}).get(report_rules.NEW_MASTERS_META)
    if masters:
        _merge_new_masters(row, target, masters)  # 同 :func:`ack`：不等定时读回
    checked = _written_check(row, target, response)
    _save_record(row, timestamp, select_history=select)
    if checked == written_check.MISMATCH and isinstance(target.get('automation'), dict):
        _automation_mismatch(row, target)
    return {**project(row), 'replayed': False}


def _written_check(row, target, response):
    """推后核对（数字会计员第 3 期第 6 条，`push.express.written_check`）：CC 桌面版回的 ``verify`` 照收，另拿准备时冻结的
    票面对方税号 / 分店比实际挂到的对方档；写进推送记录 ``verify_state`` / ``verify_json``。只记不拦：不回滚、不重推。
    旧版 CC 桌面版不带 → ``unverified``。MR.ERP 由服务端导入后读回列表核含税合计（共用层 MR.ERP 导入的读回核对，
    11-14 起），同一个 ``meta.verify``、同一套显示。"""
    if (target.get('adapter') or 'express') not in ('express', 'mrerp'):
        return None
    meta = (response or {}).get('meta') if isinstance(response, dict) else None
    verify = (meta or {}).get('verify')
    if isinstance(meta, dict) and meta.get(report_rules.NEW_MASTERS_META):
        # 新建物料的「允许负库存」写对没有（回执新建的物料行比载荷，12-17）：不符同样记成 mismatch，只记不拦
        try:
            payload = json.loads(row.payload_json or '{}')
        except (TypeError, ValueError):
            payload = {}
        verify = new_item_negallow.mark_verify(verify, payload, report_rules.sanitize_new_masters(
            meta.get(report_rules.NEW_MASTERS_META)))
    found = written_check.outcome(verify, target.get('party_face'))
    row.verify_state = found['state']
    row.verify_json = call(encode, found)
    return found['state']


def _automation_mismatch(row, target):
    """自动推的单写入核不上：这家立刻降到 L0（经钩子 ``cowork_push_verify_mismatch``，出错只记日志、不挡回执）。"""
    from pearnly_cowork.push.automation import service as automation_service  # 只有自动推的单才用得着

    automation = target.get('automation') or {}
    account_row = automation.get('account_row') if isinstance(automation.get('account_row'), dict) else None
    automation_service.mismatch(row.connection, row.account_key, account_row)


def extend(name, *, context, adapter, now=None):
    """领它的电脑还在（CC 桌面版的按需请求线程刚来过，`companion.transport._recover`）：租约到期也不判结果不明，续一个租约。
    代录一张单可以合法地超过租约（人用 Express 时暂停、开表单 / 保存等得久），写账线这期间不来报到（ADR-021 11-02 修订）。
    这条记录和它持有的写者锁一起续；写入尝试记的是领单当时给的租约（身份字段，`documents._IDENTITY`），不改。别的状态不动。"""
    with atomic():
        _receipt_scope(context, adapter)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        locks = _locks(context, json.loads(raw))
        row = _record(name, context)
        if row.status != 'leased' or not row.active_attempt:
            return {**project(row), 'replayed': True}
        attempt = _current(ATTEMPT, row.active_attempt)
        if attempt.status != 'leased' or any(
                lock.holder != row.name or int(lock.holder_fence or 0) != int(row.fence) for lock in locks):
            fail('push.native_lock_conflict')
        timestamp = now_utc(now)
        expires = timestamp + timedelta(seconds=LEASE_SECONDS)
        for lock in locks:
            lock.lease_expires_at = expires
            persist(lock)
        row.lease_expires_at = expires
        _save_record(row, timestamp)
        return {**project(row), 'replayed': False}


def _keep_unknown(row, attempt, locks, reason=UNKNOWN_REASON):
    """领走的这件不知道写没写进去：转人工、结果不明，放开写者锁，同账套后面的单照常写（用户 12-26，同 ERP `cc_desktop.jobs._pin_lost`）。
    它自己仍不许重推（``active_key`` 留着）、不交给别的电脑：只重发给原来那台，或等人核对。"""
    if int(attempt.fence) != int(row.fence):
        fail('push.native_lock_conflict')
    _release(row, locks)
    attempt.status = 'unknown'
    persist(attempt)
    row.status, row.result_unknown, row.reason = 'manual', 1, reason


def recover_expired(name, *, context, adapter, now=None, lost=False):
    """Expired leased work is unknown/manual; its writer locks are released, never retry.

    ``lost``：领它的电脑自己又来领单（手上这件已经丢了）、重发次数却已满（:data:`MAX_REDELIVERIES`）：不等租约到期，同样转人工
    + 结果不明。"""
    with atomic():
        _receipt_scope(context, adapter)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        locks = _locks(context, json.loads(raw))
        row = _record(name, context)
        timestamp = now_utc(now)
        if row.status != 'leased' or (not lost and (not row.lease_expires_at or row.lease_expires_at > timestamp)):
            return {**project(row), 'replayed': True}
        attempt = _current(ATTEMPT, row.active_attempt)
        _keep_unknown(row, attempt, locks)
        _save_record(row, timestamp)
        return {**project(row), 'replayed': False}


def mark_unknown(name, *, context, adapter, fence, attempt_token, reason='ERP_CONFIRMED_PUSH_RESULT_UNKNOWN'):
    """The owning attempt already sent an irreversible write and then lost its result.

    Same effect as an expired lease (`recover_expired`): manual + unknown, writer locks
    released, this write itself never retried automatically. Used by the server-side MR.ERP
    executor after its import confirmation request was sent.
    """
    with atomic():
        _receipt_scope(context, adapter)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        locks = _locks(context, json.loads(raw))
        row = _record(name, context)
        attempt = _attempt(row, adapter, attempt_token, fence)
        if row.status != 'leased' or attempt.status != 'leased':
            return {**project(row), 'replayed': True}
        _keep_unknown(row, attempt, locks, reason=call(text, reason, length=500))
        _save_record(row, now_utc())
        return {**project(row), 'replayed': False}


def resolve_unknown(name, *, context, entered, docnum=None, now=None):
    """结果不明（写入已发出、没拿到结果；或修复前推进了没关联日记账的 MR.ERP 菜单）由人去 ERP 核对后解除。

    已入账 → 记成功（可填 ERP 实际单号），走与正常成功同一个收尾；未入账 → 放开，这张票可以重推。
    这条记录还占着写者锁的一并放掉。只接受「转人工 + 结果不明」的记录，别的状态一律拒绝。"""
    _context(context)
    if type(entered) is not bool:
        fail('push.native_request_invalid')
    with atomic():
        connections.read_to_settle(context.connection, context.workspace, context.client, actor=context.actor)
        _history(context)
        raw = frappe.db.get_value(RECORD, name, 'target_json')
        if not raw:
            fail('push.native_record_not_found')
        target = json.loads(raw)
        locks = _locks(context, target)
        row = _record(name, context)
        if row.status != 'manual' or not row.result_unknown:
            fail('push.native_state_invalid')
        timestamp = now_utc(now)
        _release(row, _own(row, locks))
        if row.active_attempt:
            attempt = _current(ATTEMPT, row.active_attempt)
            if attempt.status in {'leased', 'unknown'}:
                attempt.status, attempt.completed_at = 'finished', timestamp
                attempt.outcome = common.STAGE_SUCCESS if entered else CONFIRMED_NOT_ENTERED
                persist(attempt)
        docnum = call(text, docnum, length=140, optional=True) or None
        row.result_unknown, row.lease_expires_at, row.completed_at = 0, None, timestamp
        if entered:
            row.status, row.reason, row.external_docnum = 'success', '', docnum
            row.response_json = call(encode, _response(row.branch, common.STAGE_SUCCESS, docnum, None,
                {'resolution': 'checked_in_erp'}, target.get('adapter') or 'express'))
            completion.success(row, timestamp)
        else:
            row.status, row.reason = 'manual', CONFIRMED_NOT_ENTERED
        _save_record(row, timestamp)
        if not entered:
            _written_earlier(row, now)
        return project(row)


def cancel_prepared(name, *, context, expected_revision):
    """Withdraw only a never-leased preparation, preserving all frozen evidence."""
    _context(context)
    call(integer, expected_revision, minimum=1)
    with atomic():
        _authorize(context)
        _history(context)
        # The connection lock serializes all transitions for this record; no
        # writer is held by a prepared record, so cancellation cannot release one.
        row = _record(name, context)
        if row.actor != context.actor:
            frappe.throw(_('Not Permitted'), frappe.PermissionError)
        if int(row.revision) != expected_revision:
            fail('push.native_revision_conflict')
        if row.status != 'prepared' or row.result_unknown or row.fence or row.active_attempt:
            fail('push.native_state_invalid')
        row.status, row.reason = 'cancelled', 'push.preparation_cancelled'
        row.completed_at = now_utc()
        _save_record(row, row.completed_at)
        return project(row)


WITHDRAWN = 'push.withdrawn'
WITHDRAW_WRITING = 'push.withdraw_writing'
WITHDRAW_SETTLED = 'push.withdraw_settled'


def taken_back(history):
    """这张票最近一次推送是被人撤回的：回那条推送记录名；不是、没推过回空串。撤回时票上的状态与原因都清回「没推」
    （`push_state.withdrawn`），看票分不出「没推过」和「撤回了」。只读；票上有状态或原因的（又推过了）由调用方先排除。"""
    last = frappe.get_all(RECORD, filters={'history': history}, fields=['name', 'status', 'reason'],
                          order_by='created_at desc, name desc', limit_page_length=1)
    return last[0].name if last and last[0].status == 'cancelled' and last[0].reason == WITHDRAWN else ''


def last_withdrawn(history):
    """这张票最近一次**被人撤回**的那条推送记录名，没有回空串；后面又准备过、没交出去就撤掉的（确认失败……）不算，照样回更早撤回的那条。
    算请求号用（D-177）。只读。"""
    last = frappe.get_all(RECORD, filters={'history': history, 'status': 'cancelled', 'reason': WITHDRAWN}, pluck='name',
                          order_by='created_at desc, name desc', limit_page_length=1)
    return last[0] if last else ''


def withdraw_pending(name, *, context, expected_revision):
    """人撤回已放行、还在排队的推送（``pending``，还没有电脑领走；A 线 11-13 主会话定）：转 ``cancelled``（原因
    ``push.withdrawn``），票上的推送状态还指着它就清回「没推」，之后可以重推。电脑正在写的（``leased``）记「撤回中」
    （``withdraw_requested``），这一轮没写进去就撤掉、写成了照实记成功；已有结论的（成功、转人工、结果不明、已作废）回「已有结果，
    无法撤回」。

    不核是谁放行的：勾了录入功能就能处理本公司全部（用户 11-14 权限口径），录入权限与公司范围由 ``_authorize`` / ``_history``
    守。排队中不持写者锁，领单（:func:`lease`）同样先锁这条记录再判 ``pending``，两者互斥。"""
    _context(context)
    call(integer, expected_revision, minimum=1)
    with atomic():
        _authorize(context)
        _history(context)
        row = _record(name, context)
        if int(row.revision) != expected_revision:
            fail('push.native_revision_conflict')
        if row.status == 'leased':
            # 电脑正在写（12-03 NLT #8：以前回「正在写入，无法撤回」，退回排队歇一会儿又被派出去，人实际撤不回）：记「撤回中」，
            # 这一轮没写进去就撤掉（:func:`ack`），写成了照实记成功，丢在电脑手里的不重发、转人工结果不明（:func:`redeliverable`）
            if not getattr(row, 'withdraw_requested', 0):
                row.withdraw_requested = 1
                _save_record(row, now_utc())
            return project(row)
        if row.status != 'pending' or row.result_unknown:
            fail(WITHDRAW_SETTLED)
        row.status, row.reason = 'cancelled', WITHDRAWN
        row.completed_at = now_utc()
        _save_record(row, row.completed_at)
        push_state.withdrawn(row)
        return project(row)


SEVERAL_WITHDRAW_MAX = 2000


def _newest_of_history(row) -> bool:
    """票上现在指着的推送记录没有比这一条新（没有、就是它、或更早建的）。"""
    current = frappe.db.get_value('Cowork OCR History', row.history, 'last_push_record', for_update=True)
    if not current or current == row.name:
        return True
    created = frappe.db.get_value(RECORD, current, 'created_at')
    return not created or not row.created_at or created <= row.created_at


def withdraw_several(connection, account_key, config) -> int:
    """上线迁移（12-14 主会话：旧单不能按旧规则静默写）：这份账套还没写的推送记录（已准备 ``prepared`` / 排队中 ``pending`` / 电脑正在写
    ``leased``），对方在这份账套主档（``config``）里同税号有几个档的，冻结的对方是旧判定（旧记忆、旧公司规则）定的、分不出是不是人选的，
    一律撤回：已准备 / 排队中的转人工（原因 ``choice_needed:party``，同 :func:`masters_gate`），重推时按每批必选出题；
    正在写的记「撤回中」，这一轮没写进去就撤掉。结果不明的不动。回撤回了几条（含撤回中）。"""
    from pearnly_core.express_rules.push import choices as choice_rules

    several = choice_rules.several_party_taxes(config)
    if not connection or not account_key or not any(several.values()):
        return 0
    rows = frappe.db.sql(f"""SELECT name, account_key, payload_json FROM `tab{RECORD}` WHERE connection=%s
        AND status IN ('prepared', 'pending', 'leased') AND COALESCE(result_unknown, 0)=0 LIMIT {SEVERAL_WITHDRAW_MAX}""",
                         (connection,), as_dict=True)
    wanted, count = normalize_express_account_key(account_key), 0
    for found in rows:
        if normalize_express_account_key(found.account_key) != wanted:
            continue
        try:
            payload = json.loads(found.payload_json or "{}")
        except ValueError:
            continue
        direction = "sales" if payload.get("direction") == "sales" else "purchase"
        block = payload.get("customer" if direction == "sales" else "supplier")
        tax = choice_rules.digits(block.get("tax_id")) if isinstance(block, dict) else ""
        if tax not in several.get(direction, set()):
            continue
        row = _current(RECORD, found.name)  # loop-query: 只有这份账套没写完、对方是几个档税号的那几条（有界），逐条加锁改
        if row.status == 'leased':
            if not getattr(row, 'withdraw_requested', 0):
                row.withdraw_requested = 1
                _save_record(row, now_utc())  # loop-query: 同上，有界的那几条逐条存
            count += 1
        elif row.status in ('prepared', 'pending') and not row.result_unknown:
            # 转人工、原因同准备时要人选对方（12-15 主会话：撤回后不能看起来像从没推过）：票上显示「请先为此发票选择账套中的
            # 对应项，再重新提交」，人再推时出「客户编号 / 供应商编号」题（同领单时 :func:`masters_gate`）。「已准备、没确认」的也转：
            # 它不抄到票上，网页 / LINE 再提交算出同一个请求键，会把这条带旧对方的记录原样拿回来再确认（12-15 两段式演练坐实）
            # 已准备的那条原来不抄到票上：票上还指着更早的记录时也换成它（不然再提交还是同一个请求键）；票上已是更新的推送就不动
            _party_manual(row, CHOICE_PARTY, None, select=row.status == 'prepared' and _newest_of_history(row))  # loop-query: 同上
            count += 1
    return count


def withdraw_operator_target(target, places=None) -> list:
    """上线迁移（12-22 用户定不做 MR.ERP 代录）：代录到 ``target``、还没有电脑领走的推送记录一律撤回（同人撤回 :func:`withdraw_pending`：
    转 ``cancelled``、票回到「没推」，之后可以直写推送）。没有电脑会来领，留着只会一直「等待电脑」。领走了的（``leased``）与结果不明的
    不动，照旧由回执收尾。``places``：只撤写到这几处账套 ``{(连接, 规范账套键)}`` 的（云端 Express，12-22）。回撤回的那几张票。"""
    from pearnly_core.express_operator import contracts as operator_contracts

    withdrawn = []
    for found in frappe.db.sql(f"""SELECT name, payload_json, connection, account_key FROM `tab{RECORD}`
            WHERE status IN ('prepared', 'pending') AND COALESCE(result_unknown, 0)=0 AND payload_json LIKE %s""", ('%"operator"%',), as_dict=True):
        try:
            payload = json.loads(found.payload_json or "{}")
        except ValueError:
            continue
        if not operator_contracts.is_operator(payload) or operator_contracts.target_of(payload) != target:
            continue
        if places is not None and (found.connection, normalize_express_account_key(found.account_key)) not in places:
            continue
        row = _current(RECORD, found.name)  # loop-query: 只有上线时排着的那几条，逐条加锁改
        if row.status not in ('prepared', 'pending') or row.result_unknown:
            continue
        row.status, row.reason, row.completed_at = 'cancelled', WITHDRAWN, now_utc()
        _save_record(row, row.completed_at)  # loop-query: 同上
        push_state.withdrawn(row)  # loop-query: 同上
        withdrawn.append(row.history)
    return withdrawn


def open_account_keys(connection):
    """被未了结推送记录（不是成功、也不是作废）引用的账套键：连接域的账套资料不淘汰它们（ADR-021，方案 2.2）。只读。"""
    rows = frappe.db.sql("""SELECT DISTINCT account_key FROM `tabCowork Push Record`
        WHERE connection=%s AND status NOT IN ('success', 'cancelled')""", (connection,))
    return {row[0] for row in rows if row and row[0]}
