"""Immutable native directory publication with no implied preparation authority."""
from datetime import datetime, timedelta, timezone
import uuid
import frappe
from frappe import _
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from . import access, model, state

# 被新的一份顶下去满这么久的目录就删（12-24：内容一变整份新存一行、旧的从不删，一个站攒到 517 MB）。代码只读指针指着的那份，
# 旧的只为查问题留一阵。
KEEP_REPLACED = timedelta(days=7)
# 一次最多删几份（一份几百 KB）：发布在电脑心跳的事务里做，存量由补丁 `v0_0_35_old_directory_snapshots` 分批收。
TRIM_BATCH = 50
Q_HISTORY = """SELECT name, scope_kind, scope_key, installed_at FROM `tabCowork ERP Snapshot`
    WHERE connection=%s ORDER BY installed_at, projection_revision, name"""


def trim(doc, *, now=None):
    """删这条连接上被顶下去满 :data:`KEEP_REPLACED` 的旧目录，回删了几份。指针指着的、同一范围里最新的一份永远留。
    调用方锁着连接并负责提交。按名字删、不带 LIMIT：数据库改动记录只记这条语句，不把删掉的整份内容再抄一遍。"""
    cutoff = (now or datetime.now(timezone.utc).replace(tzinfo=None)) - KEEP_REPLACED
    heads = state.heads(doc).values()
    if not all(isinstance(head, dict) for head in heads):
        return 0  # 指针读不懂就说不清哪份在用：一份不删
    pointed = {head.get("snapshot_id") for head in heads}
    scopes = {}
    for row in frappe.db.sql(Q_HISTORY, (doc.name,), as_dict=True):
        scopes.setdefault((row.scope_kind, row.scope_key), []).append(row)
    gone = [old.name for rows in scopes.values() for old, newer in zip(rows, rows[1:])
            if old.name not in pointed and newer.installed_at and newer.installed_at < cutoff][:TRIM_BATCH]
    if gone:
        frappe.db.delete(state.SNAPSHOT, {"name": ("in", gone)})
    return len(gone)


def body_for(value):
    return {"adapter": value.adapter, "scope_kind": value.scope_kind, "scope_key": value.scope_key,
        "account_sets": value.account_sets, "masters": value.masters, "form_schema": value.form_schema,
        "capabilities": value.capabilities, "entity_counts": value.entity_counts,
        "component_hashes": value.component_hashes, "collector": value.collector,
        "observed_at": value.observed_at.isoformat()}


def publish(doc, normalized, *, preparation=None, request_id=None, preserve_pending=False, reported=None, note=None):
    """Caller owns Connection lock, current authority and transaction completion.

    ``reported``：按单个账套读回来、属于这份账套的原始主档（`collector`，带读它的凭据与代次），与这份账套的目录快照
    存在一起；推送准备、要人选的项、存货科目组按账套从这里取（`preparation._account_cache`）。只用于账套范围。
    ``note``：随这一版记在范围指针上的状态（池目录截掉了几份：``{"account_sets_dropped": n}``），不进快照内容。
    """
    if normalized.adapter != doc.adapter:
        frappe.throw(_("connection.snapshot_invalid"))
    kind, key, head_key = state.scope(None if normalized.scope_kind == "endpoint" else normalized.scope_key, doc.adapter)
    prepared = model.preparation(preparation)
    body = {**body_for(normalized), "scope_kind": kind, "scope_key": key}
    if reported is not None:
        if kind != "account_set" or not isinstance(reported, dict):
            frappe.throw(_("connection.snapshot_invalid"))
        body["reported"] = reported
    if len(model.dumps(body).encode()) > model.FACTS_MAX_BYTES:
        frappe.throw(_("connection.snapshot_too_large"))
    if prepared is not None and kind == "account_set":
        identity = normalize_express_account_key if doc.adapter == "express" else lambda value: str(value or "").strip()
        if identity(prepared["account_set"]) != identity(key):
            frappe.throw(_("connection.preparation_invalid"))
    heads = state.heads(doc)
    head = heads.get(head_key, {})
    content_hash = model.fingerprint([normalized.source_hash, prepared] + ([reported] if reported is not None else []))
    current = state.read(state.SNAPSHOT, head["snapshot_id"]) if head.get("snapshot_id") else None
    if current and (current.connection != doc.name or current.connection_revision != doc.record_revision):
        frappe.throw(_("connection.snapshot_invalid"))
    same = bool(current and current.content_hash == content_hash)
    if same:
        snapshot = current
    else:
        snapshot = frappe.get_doc({"doctype": state.SNAPSHOT, "record_key": "CWES-" + uuid.uuid4().hex,
            "connection": doc.name, "workspace": doc.workspace, "client": doc.client or "",
            "connection_revision": doc.record_revision, "binding_generation": doc.binding_generation,
            "scope_kind": kind, "scope_key": key, "projection_revision": int(head.get("revision") or 0) + 1,
            "adapter": doc.adapter, "source_hash": normalized.source_hash, "content_hash": content_hash,
            "body": model.dumps(body), "preparation": model.dumps(prepared),
            "observed_at": normalized.observed_at.replace(tzinfo=None),
            "installed_at": datetime.now(timezone.utc).replace(tzinfo=None)})
        access.write(snapshot)
    pending = False
    if preserve_pending and head.get("request_id"):
        request = state.read(state.REFRESH, head["request_id"])
        pending = request.status in {"requested", "leased"}
    heads[head_key] = {"snapshot_id": snapshot.name, "revision": snapshot.projection_revision,
        "request_id": request_id if request_id is not None else head.get("request_id"),
        "status": "pending" if pending else "fresh", **(note or {})}
    encoded = model.dumps(heads)
    if encoded != (doc.projection_heads or ""):
        # 心跳每分钟都会带同一份目录来：指针没变就不重写连接这一行（整行含上报记录，会全量进数据库日志）。
        doc.projection_heads = encoded
        access.write(doc)
    if not same:
        trim(doc)
    return {"snapshot_id": snapshot.name, "revision": snapshot.projection_revision, "published": not same}
