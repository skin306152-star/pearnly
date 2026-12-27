"""Complete per-reader snapshots, atomically replaced only after successful reads.

No function in this module logs into DMS. A missing/incomplete snapshot is not an
empty customer list. Native DocType storage survives Redis eviction/restarts;
generic customer CRUD and sharing are not granted. All timestamps are UTC epoch.
"""
import copy
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import time
import uuid
import zlib

import frappe

from pearnly_core.endpoints import read_password
from pearnly_core.session_lock import dms_login_key
from pearnly_dms.contracts.client_base import DmsClientError
from pearnly_dms.contracts.endpoint import endpoint_name

DT = "DMS Read Snapshot"
INTERVAL = 300
# 一格快照（payload / staging / overlays）存进库里的上限，按**压缩后**实际落库的字节算（12-22；原来按压缩前 24MB 算，最大的
# 租户 1.5 万客户已用到 92%，再多一两千位夜里就读不进、白天的新客户也写不进）。理由是 MariaDB 的 `max_allowed_packet`
# （生产 compose 的 mariadb 与备份客户端都是 64M）：一行的三格一起备份、一起更新，3 × 20MB 仍在一个包里。
# 压缩后约为原来的几分之一，20MB 放得下的客户数远超读取端的防呆阀 `snapshot_reader.SnapshotLimits.max_customers`。
MAX_STORED_BYTES = 20 * 1024 * 1024
# 小字段（读取申请，``_dump``）不压缩，正常几百字节；到这么大就是写错了
MAX_BYTES = 1024 * 1024
# 数据量超过上限（同 `client.snapshot_reader.TOO_LARGE`）：页面文案是「数据量超过读取上限，请联系管理员」，不与「读得不完整」混
TOO_LARGE = "ERR_DMS_SNAPSHOT_TOO_LARGE"
# 每个操作员最多留多少组菜单 5 查询的结果。必要理由：一组是这次条件下的整份销售列表（可到几千行），条件由操作员随便打、
# 组数没有自然上界，不收就一直占着快照表和每天的备份。结果只供翻页（`sales_readback` 新鲜度口径），留最近 32 组绰绰有余。
# 超出不拒绝查询：淘汰最久没查的那几组，再查时照常现读（12-22 前是第 33 种报「已登记的查询条件过多」）。
MAX_REQUESTS = 32
REQUEST_TTL = 7 * 86400
#: 变更流水的水位（模块事件总数 + 已处理的流水号）。不是快照，只走内部读写。
CHANGE_DATASET = "changes"
AUTH_ERRORS = {"ERR_DMS_AUTH", "ERR_DMS_ADMIN_AUTH", "ERR_DMS_NO_ADMIN_CREDS",
               "ERR_DMS_QUERY_FORBIDDEN", "ERR_DMS_QUERY_SCOPE", "ERR_NO_CREDS"}


class SnapshotUnavailable(DmsClientError):
    def __init__(self, code="ERR_DMS_SNAPSHOT_PENDING"):
        super().__init__("A complete DMS snapshot is not available", code)


def _current_password(name, field, database):
    """Current locking Auth read on the independent cache connection."""
    from frappe.utils.password import decrypt
    from pearnly_core.endpoints import _quiet_decrypt
    rows = database.sql("SELECT password FROM __Auth WHERE doctype=%s AND name=%s "
        "AND fieldname=%s AND encrypted=1 LOCK IN SHARE MODE",
        ("Pearnly ERP Endpoint", name, field))
    if not rows or not rows[0][0]:
        return ""
    try:
        with _quiet_decrypt():
            return decrypt(rows[0][0])
    except frappe.ValidationError:
        return ""


def scope(endpoint, *, reader="authority", current=False, _database=None):
    """Resolve current credentials, never accept a caller-provided scope hash."""
    if reader not in ("authority", "sales"):
        raise ValueError("Unknown DMS snapshot reader")
    if current and _database is None:
        raise ValueError("Current scope locks require an independent cache connection")
    database = _database or frappe.db
    name = endpoint_name(endpoint)
    if current:
        rows = database.sql("SELECT enabled, adapter, system_url, username, admin_username, owner_user "
            "FROM `tabPearnly ERP Endpoint` WHERE name=%s", name, as_dict=True)
        row = rows[0] if rows else None
    else:
        row = database.get_value("Pearnly ERP Endpoint", name,
            ["enabled", "adapter", "system_url", "username", "admin_username", "owner_user"], as_dict=True)
    if current and row:
        # Lock the operator before its owned Endpoint, following sync_operator's
        # update order. Hold only during the short local publish, never during IO.
        if row.owner_user:
            database.sql("SELECT name FROM `tabDMS Operator` WHERE user=%s LOCK IN SHARE MODE", row.owner_user)
        rows = database.sql("SELECT enabled, adapter, system_url, username, admin_username, owner_user "
            "FROM `tabPearnly ERP Endpoint` WHERE name=%s LOCK IN SHARE MODE", name, as_dict=True)
        row = rows[0] if rows else None
    if not row or not row.enabled or row.adapter != "mrerp_dms":
        raise SnapshotUnavailable("ERR_NO_CREDS")
    owner = str(row.owner_user or "")
    operator = None
    if owner:
        if current:
            rows = database.sql("SELECT status, can_query_dms, modified FROM `tabDMS Operator` "
                "WHERE user=%s LOCK IN SHARE MODE", owner, as_dict=True)
            operator = rows[0] if len(rows) == 1 else None
            users = database.sql("SELECT enabled FROM `tabUser` WHERE name=%s LOCK IN SHARE MODE", owner)
            enabled = bool(users and users[0][0])
        else:
            operator = frappe.db.get_value("DMS Operator", {"user": owner},
                ["status", "can_query_dms", "modified"], as_dict=True)
            enabled = frappe.db.get_value("User", owner, "enabled")
        if (not enabled or not operator
                or operator.status != "active"):
            raise SnapshotUnavailable("ERR_NO_CREDS")
    def password_value(field):
        return _current_password(name, field, database) if current else read_password("Pearnly ERP Endpoint", name, field)
    admin_pw = password_value("admin_password") if reader == "authority" else ""
    use_admin = bool(row.admin_username and admin_pw)
    username = row.admin_username if use_admin else row.username
    password = admin_pw if use_admin else password_value("password")
    if not username or not password:
        raise SnapshotUnavailable("ERR_NO_CREDS")
    if reader == "sales" and (not owner or not operator.can_query_dms):
        raise SnapshotUnavailable("ERR_DMS_QUERY_FORBIDDEN")
    return _scope_hash(scope_identity(row.system_url, username, reader,
                                      sales=(name, owner, str(operator.modified)) if reader == "sales" else None))


def scope_identity(system_url, username, reader, *, sales=None, password=None):
    """缓存按"哪个站点 · 哪种读者 · 哪个 DMS 账号"区分，**不含密码**（用户 2026-09-27）：
    同一账号只改了密码，看到的资料不变，不该把全档重读一遍（ris 一次一个多小时）。
    `password` 只给一次性迁移算旧键用（`snapshots/scope_rekey`）。"""
    identity = [frappe.local.site, reader, dms_login_key(system_url, username)]
    if password is not None:
        identity.append(password)
    if sales:
        identity += list(sales)
    return identity


def _scope_hash(identity):
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def clear_authorization(endpoint, *, reader="authority"):
    """凭据刚换过（连接向导先真登通过才存）：清掉旧的"认证被拒"记号，不等下一次整组读完。
    缓存键不含密码之后，密码改对了也还是同一个键，旧记号会一直挡住读取。"""
    key = scope(endpoint, reader=reader)
    # 独立的短连接、当场提交：留在调用方事务里的行锁（含删掉的行上的间隙锁）会挡住
    # 紧接着在另一条连接上登记读取的 `manual.request`，直到锁等待超时（测试机实测）。
    with _cache_connection() as database:
        for dataset in ("authorization", "vehicles", "company", "customers", "geo", "customer_index"):
            database.sql(f"UPDATE `tab{DT}` SET last_error='' WHERE name=%s AND last_error IN %s",
                         (_name(key, dataset), tuple(AUTH_ERRORS)))


def _name(scope_key, dataset):
    if not re.fullmatch(r"[a-z][a-z0-9_.:-]{0,95}", str(dataset)):
        raise ValueError("Invalid snapshot dataset")
    return "DMSR-" + hashlib.sha256((scope_key + "\0" + dataset).encode()).hexdigest()[:40]


def _dump(data):
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(raw.encode()) > MAX_BYTES:
        raise DmsClientError("DMS snapshot exceeds storage budget", "ERR_DMS_SNAPSHOT_INCOMPLETE")
    return raw


#: 压缩后的字段带这个前缀。读的时候看到它就解压，看不到就当普通 JSON ——
#: 所以本改动对已经在库里的旧行**向后兼容**，不需要一次性迁移。
_GZ = "pearnly-gz:"


def _dump_big(data):
    """体积可能上到几十 MB 的字段（payload / staging / overlays）走这一条。

    为什么必须压缩：rayong 租户 15,135 个客户的快照有 22MB，塞在一行里会让
    `mariadb-dump` 在备份时断开（2026-09-25 实际卡住两次发布），也让读取时要
    800MB 以上的内存。压缩后通常只剩几分之一，备份和落库都轻松。
    `MAX_STORED_BYTES` 卡的是压缩后实际落库的字节数；超过报 `TOO_LARGE`，调用方不许吞掉（`report_too_large`）。
    """
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    stored = _GZ + base64.b64encode(zlib.compress(raw, 6)).decode("ascii")
    if len(stored) > MAX_STORED_BYTES:
        raise DmsClientError(f"DMS snapshot exceeds storage budget: {len(stored)} of {MAX_STORED_BYTES} bytes", TOO_LARGE)
    return stored


def report_too_large(error, endpoint) -> bool:
    """白天逐条写回时放不下：这几处写回失败不影响业务、原来只留一行日志，新客户从此进不了本地却没人知道。写进站点错误记录
    （每个连接一天一条；走延迟写入，不受调用方回滚影响）。回是不是这一种失败。"""
    if getattr(error, "error_code", "") != TOO_LARGE:
        return False
    try:
        key = f"dms_snapshot_too_large:{endpoint_name(endpoint)}"
        if not frappe.cache.get_value(key):
            frappe.cache.set_value(key, 1, expires_in_sec=86400)
            frappe.log_error(title="DMS customer snapshot is full", defer_insert=True,
                             message=f"endpoint={endpoint_name(endpoint)} {str(error)[:200]}")
    except Exception:
        pass  # 记不进去不影响业务写回
    return True


def _load_big(raw):
    if not raw:
        return None
    if isinstance(raw, str) and raw.startswith(_GZ):
        return json.loads(zlib.decompress(base64.b64decode(raw[len(_GZ):])).decode("utf-8"))
    return json.loads(raw)


def _ensure(name, scope_key, dataset, *, _database=None, exclusive=False):
    # SQL writes are private service operations. User-facing Document mutations
    # are denied by the controller, including import/rename/share bypasses.
    database = _database or frappe.db
    insert = "INSERT" if exclusive else "INSERT IGNORE"
    suffix = " ON DUPLICATE KEY UPDATE name=VALUES(name)" if exclusive else ""
    database.sql(f"""{insert} INTO `tab{DT}`
        (name, creation, modified, owner, modified_by, docstatus, scope_key, dataset,
         source_started_at, completed_at, requested_at)
        VALUES (%s, UTC_TIMESTAMP(6), UTC_TIMESTAMP(6), 'Administrator', 'Administrator',
                0, %s, %s, 0, 0, 0){suffix}""", (name, scope_key, dataset))


def read(endpoint, dataset="directory", *, reader="authority", max_age=None, refresh_interval=INTERVAL):
    key = scope(endpoint, reader=reader)
    rejection = frappe.db.get_value(DT, _name(key, "authorization"), "last_error")
    if rejection in AUTH_ERRORS:
        raise SnapshotUnavailable(rejection)
    row = frappe.db.get_value(DT, _name(key, dataset),
        ["payload", "source_started_at", "completed_at", "generation", "last_error"], as_dict=True)
    if not row or not row.generation or not row.payload:
        raise SnapshotUnavailable()
    if row.last_error in AUTH_ERRORS:
        # A known authorization rejection cannot use the transient stale fallback.
        raise SnapshotUnavailable(row.last_error)
    # Manual refresh: data age is a visible warning, not an implicit login or a
    # global 30-minute outage. Callers can still require a bounded-age result.
    maximum = int(max_age) if max_age is not None else None
    age = max(0, time.time() - float(row.source_started_at or 0))
    if maximum is not None and age > max(INTERVAL, maximum):
        raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_STALE")
    result = {"data": _load_big(row.payload), "as_of": float(row.source_started_at),
              "completed_at": float(row.completed_at), "generation": row.generation,
              "stale": age > refresh_interval or bool(row.last_error)}
    status_key = "dms_snapshot_geo_status" if dataset == "geo" else "dms_snapshot_status"
    previous = frappe.flags.get(status_key)
    status = {k: result[k] for k in ("as_of", "completed_at", "generation", "stale")}
    if not previous or status["as_of"] < previous["as_of"]:
        frappe.flags[status_key] = status
    return result


def publish(endpoint, dataset, data, source_started_at, *, reader="authority", expected_scope=None):
    """The caller must finish and validate every page before publishing.

    A credential change in flight discards the old result. A late older collector
    cannot replace newer data. Customer write-through overlays win over scans
    started before the verified write. No global timestamp is advanced by edits.
    """
    stamp = float(source_started_at)
    if not math.isfinite(stamp) or stamp <= 0 or stamp > time.time() + 1:
        raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
    key = scope(endpoint, reader=reader)
    if expected_scope is not None and key != expected_scope:
        raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
    name = _name(key, dataset)
    _ensure(name, key, dataset)
    rows = frappe.db.sql(f"SELECT source_started_at, overlays FROM `tab{DT}` WHERE name=%s FOR UPDATE",
                         name, as_dict=True)
    if float(rows[0].source_started_at or 0) > float(source_started_at):
        return False
    data = copy.deepcopy(data)
    overlays = _load_big(rows[0].overlays) or {}
    if dataset in ("directory", "customers"):
        required = ("masters", "paints", "customers") if dataset == "directory" else ("customers",)
        if not all(isinstance(data.get(k), dict) for k in required):
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
        for cid, item in overlays.items():
            if float(item["at"]) >= float(source_started_at):
                data["customers"][cid] = item["fields"]
            elif cid not in data["customers"]:
                raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
        # A missing ID can be a newly-created customer still hidden by DMS search.
        # The collector directly rereads known IDs; until then retain its verified
        # overlay rather than erasing a successful write from the local directory.
        overlays = {cid: {**item, "fields": data["customers"][cid]} for cid, item in overlays.items()}
    elif dataset in ("vehicles", "company"):
        required = ("masters", "catalogues", "paints") if dataset == "vehicles" else ("masters", "catalogues")
        if not all(isinstance(data.get(k), dict) for k in required) or not data["catalogues"]:
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
    elif dataset == "customer_index":
        # 客户索引只是比对用的轻量视图（编号 → 客户码/姓名/证号 + 称谓），不是完整资料；
        # 完整的 `customers` 发布后，读取方优先用完整的那份。
        index, prefixes = data.get("index"), data.get("prefixes")
        if (not isinstance(index, dict) or not isinstance(prefixes, list) or not prefixes
                or any(not isinstance(row, dict) or set(row) != {"cuscode", "name", "people_id"}
                       for row in index.values())):
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
    elif dataset == "masters":
        if not all(isinstance(data.get(k), dict) for k in ("masters", "paints")):
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
    elif dataset == "geo":
        from pearnly_dms.contracts.geo_matching import complete_tree
        tree = {key: data.get(key) for key in ("provinces", "districts", "subdistricts", "zipcodes")}
        if not complete_tree(tree) or ("catalogues" in data and not isinstance(data["catalogues"], dict)):
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
    frappe.db.set_value(DT, name, {"payload": _dump_big(data), "overlays": _dump_big(overlays),
        "source_started_at": float(source_started_at), "completed_at": time.time(),
        "generation": uuid.uuid4().hex, "last_error": ""})
    # A verified complete collection proves this reader can authenticate again.
    # A transient failure never clears a known denial from another dataset.
    frappe.db.set_value(DT, _name(key, "authorization"), "last_error", "")
    return True


def stage(endpoint, dataset="geo"):
    """Private resumable work, never visible through read() without a generation."""
    key = scope(endpoint)
    raw = frappe.db.get_value(DT, _name(key, dataset), "staging")
    return _load_big(raw)


def checkpoint(endpoint, data, *, dataset="geo", expected_scope):
    key = scope(endpoint)
    if key != expected_scope:
        raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
    name = _name(key, dataset)
    _ensure(name, key, dataset)
    frappe.db.set_value(DT, name, "staging", _dump_big(data) if data is not None else "")


def failed(endpoint, dataset, code, *, reader="authority", expected_scope=None):
    key = scope(endpoint, reader=reader)
    if expected_scope is not None and key != expected_scope:
        return
    name = _name(key, dataset)
    _ensure(name, key, dataset)
    # Never record upstream HTML, credentials, customer data or exception repr.
    safe = str(code) if re.fullmatch(r"[A-Z_0-9]{1,100}", str(code)) else "ERR_DMS_SNAPSHOT_INCOMPLETE"
    frappe.db.set_value(DT, name, "last_error", safe)
    if safe in AUTH_ERRORS:
        guard = _name(key, "authorization")
        _ensure(guard, key, "authorization")
        frappe.db.set_value(DT, guard, "last_error", safe)


def customer_overlays(endpoint):
    """已核实写回的客户（编号 → 完整字段），完整客户组还没发布时也在（`verified_customer`）。

    用独立短连接读已提交的最新值：补读（`snapshot_writeback.fill_customer`）刚在另一条连接上
    写回的那一条，调用方事务里旧的一致性视图看不见（测试机实测：补读成功后仍报"资料读取中"）。"""
    key = scope(endpoint)
    with _cache_connection() as database:
        rows = database.sql(f"SELECT overlays FROM `tab{DT}` WHERE name=%s", _name(key, "customers"), as_dict=True)
    raw = rows[0].overlays if rows else None
    return {cid: item["fields"] for cid, item in (_load_big(raw) or {}).items()}


def overlay_customer_ids(endpoint):
    key = scope(endpoint)
    raw = frappe.db.get_value(DT, _name(key, "customers"), "overlays")
    return tuple(_load_big(raw) or {})


def change_state(endpoint):
    """变更流水的水位；没有就返回 None（＝还没建过基线，不能做增量判断）。

    只读本地元数据，不登录第三方。存的是 `staging` 列 —— 那一列本来就是
    "按数据集的私有中间状态"，而 `changes` 这个数据集没有采集器，不会互相覆盖。
    """
    key = scope(endpoint)
    raw = frappe.db.get_value(DT, _name(key, CHANGE_DATASET), "staging")
    return _load_big(raw)


def _furthest(stored, incoming):
    """两个水位取更靠前的那个（并发时另一个进程可能已经推进过）。"""
    merged = dict(incoming)
    for field in ("actor", "seeded_at"):
        if not merged.get(field) and stored.get(field):
            merged[field] = stored[field]
    stored_modules = stored.get("modules") or {}
    incoming_modules = incoming.get("modules") or {}
    modules = {}
    for module in set(stored_modules) | set(incoming_modules):
        old, new = stored_modules.get(module) or {}, incoming_modules.get(module) or {}
        modules[module] = new if int(new.get("seq") or 0) >= int(old.get("seq") or 0) else old
    merged["modules"] = modules
    # 客户编号探读的位置（`change_sync._probe_new_customers`）：只往前走，取更靠后的那个。
    probes = [p for p in (stored.get("customer_probe"), incoming.get("customer_probe")) if p]
    if probes:
        merged["customer_probe"] = max(probes, key=lambda p: int(p.get("next") or 0))
    stored_pending = stored.get("pending") or {}
    incoming_pending = incoming.get("pending") or {}
    merged["pending"] = {
        dataset: max(stored_pending.get(dataset, 0), incoming_pending.get(dataset, 0))
        for dataset in set(stored_pending) | set(incoming_pending)}
    return merged


def merge_change_state(endpoint, incoming, *, base, expected_scope=None):
    """把水位写回。基线变了（另一个进程先写了）就按更靠前的合并，绝不回退。

    外部 IO 已经做完才调这里；锁内只做本地读写。私有短事务、独立提交，
    不牵动调用方（操作员那一笔）的业务事务。
    """
    with _cache_connection() as database:
        key = scope(endpoint, current=True, _database=database)
        if expected_scope is not None and key != expected_scope:
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
        name = _name(key, CHANGE_DATASET)
        _ensure(name, key, CHANGE_DATASET, _database=database, exclusive=True)
        rows = database.sql(f"SELECT staging FROM `tab{DT}` WHERE name=%s FOR UPDATE",
                            name, as_dict=True)
        stored = _load_big(rows[0].staging) or {}
        merged = incoming if stored == (base or {}) else _furthest(stored, incoming)
        database.sql(f"UPDATE `tab{DT}` SET staging=%s, modified=UTC_TIMESTAMP(6) WHERE name=%s",
                     (_dump_big(merged), name))
        return merged


def customer_codes(endpoint):
    """本地缓存的 客户代码 → 客户号（唯一才算入；DMS 使用记录按客户代码点名客户）。

    代码重复的客户不进索引 —— 有歧义宁可去 DMS 反查（同 `customer_index` 的规矩）。
    """
    raw = frappe.db.get_value(DT, _name(scope(endpoint), "customers"), "payload")
    index, ambiguous = {}, set()
    for cid, item in (((_load_big(raw) or {}).get("customers")) or {}).items():
        code = str((item or {}).get("cuscode") or "").strip()
        if not code:
            continue
        if code in index:
            ambiguous.add(code)
        index[code] = cid
    for code in ambiguous:
        index.pop(code, None)
    return index


def replace_customer_aux(endpoint, catalogues, *, expected_scope=None):
    """只换掉客户组里的小表（称谓、客户分店、客户银行）与称谓下拉，其余客户资料不动（12-19 G4）。

    完整客户组（`customers`）与客户索引（`customer_index`）里都有称谓下拉，两份一起换；哪一份还没发布就跳过。
    称谓读出来是空的不换（与整组发布同一条规矩）。返回换了哪几份。"""
    prefix = catalogues.get("prefix") if isinstance(catalogues, dict) else None
    if not isinstance(prefix, dict) or not prefix:
        raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_INCOMPLETE")
    prefixes = [[cid, row["fields"]["txtprefixname"]] for cid, row in prefix.items()]
    replaced = []
    with _cache_connection() as database:
        key = scope(endpoint, current=True, _database=database)
        if expected_scope is not None and key != expected_scope:
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
        for dataset in ("customers", "customer_index"):
            name = _name(key, dataset)
            rows = database.sql(f"SELECT payload FROM `tab{DT}` WHERE name=%s FOR UPDATE", name, as_dict=True)
            if not rows or not rows[0].payload:
                continue
            data = _load_big(rows[0].payload)
            data["prefixes"] = prefixes
            if isinstance(data.get("catalogues"), dict):
                data["catalogues"].update({kind: catalogues[kind] for kind in catalogues
                                           if kind in data["catalogues"]})
            database.sql(f"UPDATE `tab{DT}` SET payload=%s, generation=%s, modified=UTC_TIMESTAMP(6) "
                         "WHERE name=%s", (_dump_big(data), uuid.uuid4().hex, name))
            replaced.append(dataset)
    return replaced


def customer_max_id(endpoint):
    """完整客户组里最大的客户内部编号，没有完整客户组为 0。

    只给客户编号探读定起点用（`change_sync._probe_new_customers`），探读位置存下来之后不再调。
    **不算补充层**：补充层里的编号（我们自己写的、使用记录点名补读的）可能比中间没读到的那几位大，
    拿它当起点会把中间那几位跳过去（12-19：16223–16227 没进来、16228 进了补充层）。"""
    raw = frappe.db.get_value(DT, _name(scope(endpoint), "customers"), "payload")
    ids = [int(cid) for cid in (((_load_big(raw) or {}).get("customers")) or {}) if str(cid).isdigit()]
    return max(ids) if ids else 0


def probed_customer(endpoint, customer_id, fields, *, expected_scope=None):
    """探读到的新客户只写进完整客户组，**不进补充层**。返回是否写了（完整客户组还没发布就不写）。

    补充层里的编号凌晨全量会逐个直读、读不到整组作废；探读到的客户若之后在 DMS 里被删、而使用记录
    没点名这次删除，凌晨就会一直读不成。只写完整客户组的话，凌晨按原生列表重读时它在就在、删了就自然没了。"""
    with _cache_connection() as database:
        key = scope(endpoint, current=True, _database=database)
        if expected_scope is not None and key != expected_scope:
            raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
        name = _name(key, "customers")
        rows = database.sql(f"SELECT payload FROM `tab{DT}` WHERE name=%s FOR UPDATE", name, as_dict=True)
        if not rows or not rows[0].payload:
            return False
        cid = str(customer_id)
        data = _load_big(rows[0].payload)
        data["customers"][cid] = {**fields, "customer_id": cid}
        database.sql(f"UPDATE `tab{DT}` SET payload=%s, generation=%s, modified=UTC_TIMESTAMP(6) "
                     "WHERE name=%s", (_dump_big(data), uuid.uuid4().hex, name))
        return True


def forget_customer(endpoint, customer_id, *, expected_scope=None):
    """把一条客户从本地缓存里去掉（**只在 DMS 侧确认删掉时**调用）。

    为什么必须做：`overlays` 里的客户会被下一次整组重读**当成必须读到的目标**，
    读不到就整代替换失败。一条指向"DMS 里已经删掉"的 overlay 会把客户缓存
    **永久毒住**——每轮重读都失败，界面上只看到一条错误码。
    """
    with _cache_connection() as database:
        return _forget_customer(database, endpoint, customer_id, expected_scope=expected_scope)


def _forget_customer(database, endpoint, customer_id, *, expected_scope):
    key = scope(endpoint, current=True, _database=database)
    if expected_scope is not None and key != expected_scope:
        raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
    name = _name(key, "customers")
    rows = database.sql(f"SELECT payload, overlays, generation FROM `tab{DT}` WHERE name=%s FOR UPDATE",
                        name, as_dict=True)
    if not rows:
        return False
    cid = str(customer_id)
    overlays = _load_big(rows[0].overlays) or {}
    dropped = overlays.pop(cid, None) is not None
    values = {"overlays": _dump_big(overlays)}
    if rows[0].payload:
        data = _load_big(rows[0].payload)
        if (data.get("customers") or {}).pop(cid, None) is not None:
            dropped = True
            values["payload"] = _dump_big(data)
            values["generation"] = uuid.uuid4().hex
    if not dropped:
        return False
    database.sql(f"UPDATE `tab{DT}` SET overlays=%s, payload=%s, generation=%s, "
        "modified=UTC_TIMESTAMP(6) WHERE name=%s",
        (values["overlays"], values.get("payload", rows[0].payload),
         values.get("generation", rows[0].generation), name))
    return True


@contextmanager
def _cache_connection():
    """A short cache-only transaction, isolated from the caller's business log."""
    from frappe.database import get_db
    conf = frappe.conf
    database = get_db(socket=conf.db_socket, host=conf.db_host, port=conf.db_port,
        user=conf.db_user or conf.db_name, password=conf.db_password, cur_db_name=conf.db_name)
    try:
        # This is a private connection, never the user's business transaction.
        # Current reads after waiting on the per-scope guard must see its last
        # committer instead of a previously established RR snapshot.
        database.sql("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
        database.sql("SET SESSION innodb_lock_wait_timeout=2")
        yield database
        database.commit()
    except Exception:
        database.rollback()
        raise
    finally:
        database.close()


def verified_customer(endpoint, customer_id, fields, *, expected_scope=None):
    """Persist only an externally verified customer; never commit caller state.

    Neither native deadlocks nor stale RR views may reverse pending business
    evidence. Cache publication is immediate on a separate short connection.
    """
    with _cache_connection() as database:
        _verified_customer(database, endpoint, customer_id, fields, expected_scope=expected_scope)


def _verified_customer(database, endpoint, customer_id, fields, *, expected_scope):
    key = scope(endpoint, current=True, _database=database)
    if expected_scope is not None and key != expected_scope:
        raise SnapshotUnavailable("ERR_DMS_SNAPSHOT_SCOPE_CHANGED")
    name = _name(key, "customers")
    _ensure(name, key, "customers", _database=database, exclusive=True)
    rows = database.sql(f"SELECT payload, overlays, generation FROM `tab{DT}` WHERE name=%s FOR UPDATE", name, as_dict=True)
    cid = str(customer_id)
    fields = {**fields, "customer_id": cid}
    overlays = _load_big(rows[0].overlays) or {}
    overlays[cid] = {"at": time.time(), "fields": fields}
    values = {"overlays": _dump_big(overlays)}
    if rows[0].payload:
        data = _load_big(rows[0].payload)
        data["customers"][cid] = fields
        values["payload"] = _dump_big(data)
        values["generation"] = uuid.uuid4().hex
    database.sql(f"UPDATE `tab{DT}` SET overlays=%s, payload=%s, generation=%s, "
        "modified=UTC_TIMESTAMP(6) WHERE name=%s",
        (values["overlays"], values.get("payload", rows[0].payload),
         values.get("generation", rows[0].generation), name))


def request(endpoint, dataset, params, *, reader="sales"):
    raw = _dump(params)
    if len(raw) > 2048:
        raise ValueError("Snapshot query parameters too large")
    # Serialize registrations per employee through a native transaction lock.
    # A current (locking) read sees the previous registrant after waiting even
    # when this request already has a MariaDB REPEATABLE READ snapshot.
    with _cache_connection() as database:
        key = scope(endpoint, reader=reader, current=True, _database=database)
        name = _name(key, dataset)
        guard = _name(key, "request_guard")
        _ensure(guard, key, "request_guard", exclusive=True, _database=database)
        kept = database.sql(f"SELECT name FROM `tab{DT}` WHERE scope_key=%s AND name!=%s "
            "AND COALESCE(request_json, '')!='' ORDER BY requested_at DESC, name FOR UPDATE",
            (key, name), pluck=True)
        # 只清结果、不删行：那一行若正有读取在跑，读完照样落地、照样出结果
        if kept[MAX_REQUESTS - 1:]:
            database.sql(f"UPDATE `tab{DT}` SET payload=NULL, generation=NULL, request_json=NULL, requested_at=0, "
                "modified=UTC_TIMESTAMP(6) WHERE name IN %s", (tuple(kept[MAX_REQUESTS - 1:]),))
        _ensure(name, key, dataset, _database=database)
        database.sql(f"UPDATE `tab{DT}` SET request_json=%s, requested_at=%s, "
            "modified=UTC_TIMESTAMP(6) WHERE name=%s", (raw, time.time(), name))


PRUNE_BATCH = 50
PRUNE_ROUNDS = 20


def prune_queries(now=None) -> int:
    """（每天）菜单 5 的查询结果满 :data:`REQUEST_TTL` 没再查的整行删掉，回删了几行；一次最多 ``PRUNE_BATCH × PRUNE_ROUNDS`` 行。

    :func:`request` 只在同一个人再查时把第 32 组以后的结果清空、行留着；停用的人、换过权限的人（换了读者键）留下的从来没人收。
    结果本来一小时就不算数、再查照常现读（`query/sales_readback`），满期的删掉不影响任何人。只动 ``query.*``：客户、车型、地区那几组
    是整站共用的一份，不设期限。``modified`` 是 UTC，每次登记、读取、落结果都会改它，所以正在读的不会被删。按名字删、不带 LIMIT：
    数据库改动记录只记这条语句。"""
    cutoff = datetime.fromtimestamp((now or time.time()) - REQUEST_TTL, timezone.utc).replace(tzinfo=None)
    done = 0
    for _round in range(PRUNE_ROUNDS):
        names = frappe.db.sql(  # loop-query: 分批，最多 PRUNE_ROUNDS 批
            f"SELECT name FROM `tab{DT}` WHERE dataset LIKE 'query.%%' AND modified < %s LIMIT {PRUNE_BATCH}", (cutoff,), pluck=True)
        if names:
            frappe.db.sql(  # loop-query: 同上。删的时候再核一次时刻：刚又查过的不删
                f"DELETE FROM `tab{DT}` WHERE name IN %s AND modified < %s", (tuple(names), cutoff))
            frappe.db.commit()
            done += len(names)
        if len(names) < PRUNE_BATCH:
            break
    return done


def requested(endpoint, *, reader="sales"):
    key = scope(endpoint, reader=reader)
    rows = frappe.get_all(DT, filters={"scope_key": key, "requested_at": [">", time.time() - REQUEST_TTL]},
        fields=["dataset", "request_json"], order_by="requested_at desc", limit_page_length=MAX_REQUESTS)
    return [{"dataset": row.dataset, "params": json.loads(row.request_json)} for row in rows if row.request_json]
