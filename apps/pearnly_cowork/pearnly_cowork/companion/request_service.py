"""CC 桌面端按需请求的服务（口径与加一种请求的做法见 `request_contracts` 文件头）。

用户一侧（业务域以当前用户身份调用，权限在业务域核过之后这里再核一次连接使用授权）：
- ``create(kind, connection, params, request_key, *, target_device, account_key)``：建请求；同一请求号还在等、在做或
  做完没取走时原样返回（幂等），失败 / 过期的换一条新的。读文件夹带 ``target_device``（持有那个根目录的电脑），读账套带
  ``account_key``（这份账套的规范键，ADR-021 第 4 批，口径见 `request_contracts` 文件头）；
- ``find(kind, connection, request_key)``：同一请求号此刻还在等、在做或做完没取走的那一件（不建）；业务域先找它，
  找到就接着等，不再问电脑在不在（电脑正忙着读、传这一件时可能好一阵不来领）；
- ``status(name)`` / ``result(name)`` / ``drop(name)``：只给发起人；``drop`` 连行带结果字节一起删。结果属于连接与账套的
  种类（``request_contracts.SHARED_KINDS``，科目建议的历史）同一请求号谁建都是同一件，此刻能用这条连接的人都能看、取、删；
- ``presence(connection, device)``：这台电脑最近什么时候来领过、什么版本、能做哪几种，手上有没做完的租约也算在线
  （按电脑记：同一个池里好几台电脑各来各的）；``waiting(connection, kind, known_version, device=…, account_key=…,
  user=…)`` 据此回「能领」或 waiting_for_cc（离线 / 要升级 / 他的电脑都够不到），业务域建请求前先问：给了电脑只问那台，
  给了账套问够得到它的各台（给了 ``user`` 只问他自己的电脑，回读）。

机器一侧（`request_api` 在配对码身份下调用，身份核对在 `http_auth`）：
- ``lease_next(context, body)``：先把这条连接上等太久没人领、领了超时的标成过期，再按先来先做领一件：只看定向给这台
  电脑的、没定向的；读账套的只扫这台够得到的那几份（`connections.pool.readable_keys`）。谁的活谁的电脑做（ADR-021
  第 54 条，用户 10-16）：回读只由发起人自己登录过 CC 的电脑做，科目历史（``SHARED_KINDS``，账套的公共资料）够得到的
  电脑先来先做；没有档位、没有「排了多久谁都行」。交出去的参数换成它的本机写法。发起人此刻已不能用这条连接的直接判失败，不交给电脑；
- ``complete(context, body)``：交结果，一块一块按已收字节续传，最后一块核对大小与 sha256；或者交失败原因。
"""
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils import get_datetime
from pearnly_core.execution import state as pearnly_state

from pearnly_cowork.companion import credentials
from pearnly_core.cc_desktop import request_wake, writer_rule
from pearnly_core.cc_desktop.wire import request_contracts as contracts
from pearnly_cowork.companion import request_store as store
from pearnly_cowork.companion.request_access import REQUEST, read, write
from pearnly_cowork.connections import access as connection_access
from pearnly_cowork.connections import pool as account_pool
from pearnly_core.cc_desktop.wire import route_contracts
from pearnly_core.cc_desktop.wire.route_contracts import serves
from pearnly_core.express_rules.targets.identity import normalize_express_account_key

CONNECTION = "Cowork ERP Connection"
PRESENCE = "cowork:companion:requests:"
PRESENCE_TTL = 7 * 86400
_NAME = re.compile(r"^[0-9a-f]{32}$")
# 一次领取最多看这么多件排队的请求（先不加锁挑出轮到这台的，再锁那一件）
LEASE_SCAN = 50


def _now():
    """库里一律存 UTC（裸时间）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _at(value):
    """库里读出的时间（可能是字符串）→ datetime；空是 None。"""
    return get_datetime(value) if value else None


def _json(value):
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _error(code):
    frappe.throw(_(code))


def _later(name):
    """提交以后再删结果字节（回滚时不丢）。"""
    frappe.db.after_commit.add(lambda: store.drop(name))


def _remove(name):
    frappe.db.delete(REQUEST, {"name": name})
    _later(name)


def view(row, now=None) -> dict:
    status, code = contracts.effective(row.status, row.error_code, _at(row.requested_at), _at(row.lease_expires_at),
                                       now or _now())
    return {"request": row.name, "kind": row.kind, "status": status, "code": code,
            "received_bytes": int(row.received_bytes or 0), "result_bytes": int(row.result_bytes or 0),
            "params": _json(row.params_json), "meta": _json(row.meta_json),
            "companion_version": row.companion_version or "",
            # 取文件超过上限：那台电脑的上限（没更新的桌面版比附件上限小），产品照实说这个数
            **({"limit_bytes": contracts.max_bytes(row.kind, row.companion_version)}
               if row.kind == "folder_fetch" and code == "too_large" else {}),
            # 账套被独占、放回排队再读的轮数（`request_contracts.busy_again`）：产品据此在「读取中」时说明是在等账套
            "busy": bool(row.get("busy_rounds"))}


# ── 用户一侧 ────────────────────────────────────────────────────────────────


def _same(row, actor, connection, kind) -> bool:
    """同一请求号的那一行是不是这个人在这条连接上的这种请求（结果属于连接的种类不论是谁建的）。"""
    return (row.connection, row.kind) == (connection, kind) and (contracts.shared(kind) or row.actor == actor)


def create(kind, connection, params, request_key, *, target_device="", account_key="", actor=None) -> dict:
    """``actor`` 只有远程控制用（由 `pearnly_core.remote` 给）；别的种类一律是当前登录的人。"""
    try:
        kind = contracts.kind(kind)
        key = contracts.request_key(request_key)
        params = contracts.params(params)
        target_device, account_key = contracts.target(kind, target_device, account_key)
    except contracts.ContractError as error:
        _error(error.code)
    account_key = normalize_express_account_key(account_key) if account_key else ""
    if not isinstance(connection, str) or not connection or len(connection) > 140:
        _error("companion.on_demand_invalid")
    doc = frappe.get_doc(CONNECTION, connection)
    if kind in contracts.REMOTE_KINDS:
        # 远程控制：绑没绑、是不是本人那部手机由 `pearnly_core.remote.service` 先核好，领取时再核一次（`_actor_ready`）
        if not actor or not target_device:
            _error("companion.on_demand_invalid")
    else:
        actor = _log_actor() if kind in contracts.LOG_KINDS else connection_access.require_connection(doc)
    if kind not in contracts.ADAPTER_KINDS.get(doc.adapter, ()):
        _error("companion.on_demand_unsupported")
    now = _now()
    existing = frappe.db.get_value(REQUEST, {"request_key": key}, "name")
    if existing:
        row = read(existing, for_update=True)
        if not _same(row, actor, connection, kind):
            frappe.throw(_("Not Permitted"), frappe.PermissionError)
        current = view(row, now)
        if current["status"] in ("requested", "leased", "done"):
            return current
        _remove(row.name)  # 失败或过期的：换一条新的
    _sweep(connection, now)
    waiting = frappe.db.sql(f"""SELECT COUNT(*) FROM `tab{REQUEST}` WHERE connection = %s AND actor = %s
        AND status IN ('requested', 'leased')""", (connection, actor))[0][0]
    if waiting >= contracts.OPEN_PER_ACTOR:
        _error("companion.on_demand_busy")
    row = frappe.new_doc(REQUEST)
    row.update({"request_id": uuid4().hex, "request_key": key, "connection": connection, "kind": kind, "actor": actor,
                "target_device": target_device, "account_key": account_key,
                "params_json": json.dumps(params, ensure_ascii=False, sort_keys=True), "status": "requested",
                "requested_at": now, "received_bytes": 0, "result_bytes": 0})
    point = "cowork_companion_request"
    frappe.db.savepoint(point)
    try:
        write(row)
    except (frappe.UniqueValidationError, frappe.DuplicateEntryError):
        # 同一请求号同时建了两次：用先建成的那一条
        frappe.db.rollback(save_point=point)
        frappe.clear_messages()
        first = _committed(key)
        if first is None:
            _error("companion.on_demand_busy")  # 先建成的那条又被删了：稍后再试
        if not _same(first, actor, connection, kind):
            frappe.throw(_("Not Permitted"), frappe.PermissionError)
        return view(first, now)
    # 领单回复带 requests_waiting，这条连接上的电脑马上来领。远程控制只叫那一台：按连接叫的标记谁先领单谁取走，
    # 同一条连接上有几台电脑时那台可能收不到，要等满一次空闲（30 秒）
    request_wake.ring([f"cw:{connection}:{target_device}" if kind in contracts.REMOTE_KINDS else "cw:" + connection])
    return view(row, now)


_VIEW_FIELDS = ("name, actor, connection, kind, status, error_code, requested_at, lease_expires_at, received_bytes, "
                "result_bytes, params_json, meta_json, companion_version")


def _committed(key):
    """撞上唯一键以后读先建成的那一行。普通读在可重复读下看的是本事务开头的快照，看不到别的事务刚提交的行；
    加锁读看最新提交的。用共享锁：同一请求号同时撞上的几个调用互不等待、不互锁。"""
    rows = frappe.db.sql(f"""SELECT {_VIEW_FIELDS} FROM `tab{REQUEST}` WHERE request_key = %s LOCK IN SHARE MODE""",
                         (key,), as_dict=True)
    return rows[0] if rows else None


def find(kind, connection, request_key):
    """这个人在这条连接上用这个请求号建的、此刻还在等、在做或做完没取走的那一件（``view``）；没有、不是本人的、
    已失败或过期的回 None。只读，不建。调用方先核过连接权限。"""
    try:
        kind = contracts.kind(kind)
        key = contracts.request_key(request_key)
    except contracts.ContractError as error:
        _error(error.code)
    name = frappe.db.get_value(REQUEST, {"request_key": key}, "name")
    if not name:
        return None
    row = read(name)
    if not _same(row, frappe.session.user, connection, kind):
        return None
    current = view(row)
    return current if current["status"] in ("requested", "leased", "done") else None


def _sweep(connection, now):
    """这条连接上很久以前的请求连同没取走的结果一起删（不另开定时任务）。"""
    cutoff = now - timedelta(seconds=contracts.KEEP_SECONDS)
    for (name,) in frappe.db.sql(f"""SELECT name FROM `tab{REQUEST}` WHERE connection = %s AND requested_at < %s
            LIMIT 200""", (connection, cutoff)):
        _remove(name)


def sweep_kind(kind) -> int:
    """（定时）这一种请求里一周前的连同没取走的结果删掉，不论连接（取电脑日志 7 天后删，NLT #9）。回删了几件。"""
    cutoff = _now() - timedelta(seconds=contracts.KEEP_SECONDS)
    names = frappe.get_all(REQUEST, filters={"kind": contracts.kind(kind), "requested_at": ["<", cutoff]}, pluck="name",
                           limit=500)
    for name in names:
        _remove(name)
    return len(names)


def _own(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name) or not frappe.db.exists(REQUEST, name):
        frappe.throw(_("companion.on_demand_missing"), frappe.DoesNotExistError)
    row = read(name)
    if row.actor != frappe.session.user and not (contracts.shared(row.kind) and _usable(row.connection)):
        frappe.throw(_("companion.on_demand_missing"), frappe.DoesNotExistError)
    return row


def _usable(connection) -> bool:
    """当前用户此刻能用这条连接（录入权限 + 连接使用授权，同网页）。"""
    try:
        connection_access.require_connection(frappe.get_doc(CONNECTION, connection))
        return True
    except (frappe.PermissionError, frappe.DoesNotExistError, frappe.ValidationError):
        frappe.clear_messages()
        return False


def status(name) -> dict:
    return view(_own(name))


def result(name) -> tuple:
    """做完的结果（字节, meta）；还没做完、结果字节对不上都报错。"""
    row = _own(name)
    content = store.read(row.name) if row.status == "done" else None
    if content is None or len(content) != int(row.result_bytes or 0) \
            or hashlib.sha256(content).hexdigest() != row.result_sha256:
        _error("companion.on_demand_not_ready")
    return content, _json(row.meta_json)


def result_file(name) -> tuple:
    """同 :func:`result`，但不把结果读进内存：按块核对长度与摘要后回磁盘上那份（`local_file.LocalFile`, meta）。
    结果字节要到 :func:`drop` 之后、提交时才删（`_later`），提交前照常读得到（文件夹取文件放进对话，ADR-028 第 2 步）。"""
    from pearnly_core.originals import local_file

    row = _own(name)
    size, sha256 = store.digest(row.name) if row.status == "done" else (None, None)
    if row.status != "done" or size != int(row.result_bytes or 0) or sha256 != row.result_sha256 or not store.exists(row.name):
        _error("companion.on_demand_not_ready")
    return local_file.LocalFile(store.path(row.name)), _json(row.meta_json)


def drop(name) -> None:
    _remove(_own(name).name)


def _presence_key(connection, device):
    return PRESENCE + connection + (("|" + device) if device else "")


def _busy(connection, device, now):
    """这台电脑在这条连接上领了、租约还没到期的一件（kind, 版本）：小助手一次只做一件、做完才再来领，读得久、传得慢的
    时候好一阵不来领，但它在线。"""
    found = frappe.db.sql(f"""SELECT kind, companion_version FROM `tab{REQUEST}` WHERE connection = %s
        AND status = 'leased' AND lease_expires_at > %s AND IFNULL(lease_device, '') = %s
        ORDER BY lease_expires_at DESC LIMIT 1""", (connection, now, device or ""))
    return tuple(found[0]) if found else None


def presence(connection, device="") -> dict:
    """这台电脑（``device``，`credentials.device_id`）在这条连接上最近一次来领按需请求：{seen（SEEN_SECONDS 内来过，
    或手上有一件租约没到期的）, version, kinds, at}；从没来过（旧版 CC 桌面端不来领）是 seen 假、version 空。
    调用方先核过连接权限。"""
    now = _now()
    try:
        value = pearnly_state.store().get_value(_presence_key(connection, device), use_local_cache=False)
    except Exception:
        value = None
    try:
        at = datetime.fromisoformat(str(value["at"])) if isinstance(value, dict) and value.get("at") else None
    except ValueError:
        at = None
    if at is None:
        value = {}
    seen = contracts.seen_recently(at, now)
    busy = None if seen else _busy(connection, device, now)
    if busy and not value:
        # 记的「来过」丢了（缓存清过）：按它在做的那一件
        value = {"version": busy[1] or "", "kinds": [busy[0]]}
    return {"seen": seen or bool(busy), "version": str(value.get("version") or ""),
            "kinds": [kind for kind in value.get("kinds") or [] if kind in contracts.KINDS],
            "at": value.get("at") if at else None}


def _candidates(connection, device=None, account_key=None, user=None):
    """问谁能不能领：给了电脑就是那台（给了空串是一台都没有）；给了账套是够得到它（状态正常）的各台，给了 ``user`` 只留他自己
    登录过 CC 的（`connections.pool.owned`）；都没给是这条连接上的每台电脑。回（``{电脑: 心跳 / 电脑行报的版本}``，
    ``user`` 有没有自己的电脑）。"""
    peers = credentials.pool_peers(connection)
    owned = account_pool.owned(peers, user) if user else peers
    if device is not None:
        # 认不出电脑（空）就谁都不问：不落到部署前按连接记的在场与没记电脑的旧租约上（第 4 批审查 L2）
        names = [device] if device else []
    elif account_key:
        names = [name for name in account_pool.reachers(connection, account_key) if not user or name in owned]
        if user:
            # 公司里能替他读的别人的电脑也问（用户 11-17 定稿，`connections.pool.stand_ins`）：谁先来谁读
            helpers = account_pool.stand_ins(frappe.get_doc(CONNECTION, connection), account_key, user, peers=peers,
                                             readable=True)
            names = sorted(set(names) | set(helpers))
            owned = {**owned, **{name: peers[name] for name in helpers}}
    else:
        names = sorted(owned)
    return {name: str((peers.get(name) or {}).get("version") or "") for name in names}, bool(owned)


def waiting(connection, kind, known_version="", *, device=None, account_key=None, user=None) -> dict:
    """此刻有没有电脑能领这种请求：能就回 ``{}``；不能回 ``{"status": "waiting_for_cc", "reason": "offline" |
    "update_needed" | "unreachable" | "missing", ...}``（业务域据此不建请求、照实告诉用户）。``device``：定向的那台（读文件夹）；
    ``account_key``：够得到这份账套的各台里有一台能领就行（读账套，ADR-021 第 4 批）；``user``：问替他做的电脑——他自己的，
    加上公司里能替他读的别人的（用户 11-17 定稿，`connections.pool.stand_ins`）；这些电脑都够不到这份账套回 ``unreachable``，
    一台都没有回 ``missing``（「未连接电脑」）。
    ``known_version`` 是别处报过的 CC 桌面端版本（文件夹同步），电脑从没来领过按需请求时与电脑行上的版本一起分辨「离线」与
    「要升级」。调用方先核过连接权限。"""
    candidates, has_own = _candidates(connection, device, account_key, user)
    if user and device is None and not has_own:
        # 他一台登录过 CC 的电脑都没有（同事的电脑都有登录记录）：是「未连接电脑」，不是哪台电脑离线（规则 4，10-16 审查）
        return {"status": "waiting_for_cc", "reason": "missing"}
    if user and account_key and device is None and not candidates:
        return {"status": "waiting_for_cc", "reason": "unreachable"}
    seen_any, versions, capable_away = False, [], False
    for name, reported in candidates.items():
        seen = presence(connection, name)
        if seen["seen"] and kind in seen["kinds"]:
            return {}
        seen_any = seen_any or seen["seen"]
        versions.append(seen["version"] or reported)
        # 这台此刻没来领、但上次来时认这种请求（或报的版本够）：它一时离线，不是要更新
        capable_away = capable_away or (not seen["seen"] and (kind in seen["kinds"] or contracts.supports(
            seen["version"] or reported or "0", contracts.minimum(kind))))
    if capable_away:
        # 来领的电脑都不认这种请求，但够得到的电脑里有认它的、只是此刻没来（11-30：同 `cc_desktop.requests.waiting`，
        # 一新一旧两台够得到同一份账套、新的那台一时没心跳时误报「要更新」）：是「离线」
        return {"status": "waiting_for_cc", "reason": "offline"}
    versions = [value for value in versions if value]
    version = max(versions, key=contracts.version_tuple) if versions else str(known_version or "")
    if seen_any or (version and not contracts.supports(version)):
        return {"status": "waiting_for_cc", "reason": "update_needed", "version": version,
                "minimum": contracts.MIN_COMPANION}
    return {"status": "waiting_for_cc", "reason": "offline"}


# ── 机器一侧 ────────────────────────────────────────────────────────────────


def _remember(connection, device, version, kinds, now):
    try:
        pearnly_state.store().set_value(_presence_key(connection, device),
                                        {"version": version, "kinds": kinds, "at": now.isoformat()},
                                        expires_in_sec=PRESENCE_TTL)
    except Exception:
        # 记不下「来过」不挡领取（只影响工具判断电脑在不在）
        frappe.log_error(title="Cowork companion request presence failed", message=frappe.get_traceback()[-1500:])


def _close(row, status, code, now):
    row.update({"status": status, "error_code": code, "completed_at": now, "lease_handle": None})
    write(row)
    _later(row.name)


def _expire(connection, now):
    """这条连接上等太久没人领、领了超时的标成过期。先不加锁挑出到期的，再逐件锁住复核：每台电脑每 15 秒来领一次，
    不为它锁住整条连接上所有在途的请求（ADR-021 第 4 批，方案 2.7）。"""
    for (name,) in frappe.db.sql(f"""SELECT name FROM `tab{REQUEST}` WHERE connection = %s
            AND ((status = 'requested' AND requested_at < %s)
                 OR (status = 'leased' AND (lease_expires_at IS NULL OR lease_expires_at <= %s)))
            ORDER BY requested_at, name""", (connection, now - timedelta(seconds=contracts.CLAIM_SECONDS), now)):
        if not frappe.db.sql(f"""SELECT name FROM `tab{REQUEST}` WHERE name = %s
                AND status IN ('requested', 'leased') FOR UPDATE""", (name,)):
            continue
        row = read(name)
        status, code = contracts.effective(row.status, row.error_code, _at(row.requested_at), _at(row.lease_expires_at),
                                           now)
        if status == "expired":
            if row.status == "leased" and _retry_elsewhere(row, now):  # loop-query: 只对领了超时的那几件（通常没有）
                continue  # 领了超时：换一台没试过、在线的电脑接着读（用户 12-14）
            _close(row, "expired", code, now)


def _able(connection, kind, actor, account_key, peers, tried=()):
    """能做这件读账套请求的电脑：够得到它的；回读这类属于发起人的先算他登录过 CC 的，他的一台都不在线时再算公司里能替他读的
    （11-17，同 :func:`_turns` 的替读，`connections.pool.stand_ins`）；``tried``（试过的）不算「在线的他自己的」。"""
    found = account_pool.reachers(connection, account_key)
    if contracts.shared(kind):
        return [name for name in found if name in peers]
    own = [name for name in found if serves((peers.get(name) or {}).get("users"), actor)]
    if any((peers.get(name) or {}).get("online") and name not in tried for name in own):
        return own
    doc = frappe.get_doc(CONNECTION, connection)
    return own + sorted(account_pool.stand_ins(doc, account_key, actor, peers=peers, readable=True))


def _retry_elsewhere(row, now) -> bool:
    """领走这件的电脑读失败 / 领了超时：还有没试过、在线、能做的电脑就记下这台、回到排队给别的电脑，回 True；都试过了回 False
    （照旧按失败收尾）。只管读账套的种类（定向的读文件夹、取日志只有那一台）。用户 12-14：一台读坏了不让整件停在失败上。"""
    if row.kind not in contracts.ACCOUNT_KINDS or not row.account_key or not row.lease_device:
        return False
    tried = route_contracts.tried_of(row.get("tried_devices")) | {row.lease_device}
    peers = credentials.pool_peers(row.connection)
    able = _able(row.connection, row.kind, row.actor, row.account_key, peers, tried)
    online = {name: route_contracts.Peer(online=bool((peers.get(name) or {}).get("online"))) for name in able}
    if not route_contracts.next_try(able, tried, online):
        return False
    _requeue(row, now, tried, [name for name in able if name not in tried])
    return True


def _requeue(row, now, tried, ring, **changes):
    """把领走的这件放回排队（换台重读、账套被独占后再读一轮）：清掉租约与交了一半的字节，叫醒 ``ring`` 这几台。"""
    _later(row.name)  # 这台交了一半的字节：提交以后再删
    row.update({"status": "requested", "error_code": "", "tried_devices": json.dumps(sorted(tried)) if tried else "",
                "requested_at": now, "lease_handle": None, "lease_credential": None, "lease_device": None,
                "leased_at": None, "lease_expires_at": None, "received_bytes": 0, "reader": "", **changes})
    write(row)
    request_wake.ring(ring)


def _busy_again(row, now) -> bool:
    """电脑报账套被独占（`request_contracts.busy_again`）：放回排队、谁来谁再读一轮（不记成这台试过），回 True；轮数用完回 False。"""
    if not row.account_key or not contracts.busy_again(row.kind, contracts.BUSY_CODE, row.get("busy_rounds")):
        return False
    peers = credentials.pool_peers(row.connection)
    tried = route_contracts.tried_of(row.get("tried_devices"))
    _requeue(row, now, tried, _able(row.connection, row.kind, row.actor, row.account_key, peers),
             busy_rounds=int(row.get("busy_rounds") or 0) + 1)
    return True


def _untried(connection, row, tried, peers) -> bool:
    """这件还有没有没试过、此刻在线、能做的电脑。"""
    able = _able(connection, row.kind, row.actor, row.account_key, peers, tried)  # loop-query: 一次领取至多 LEASE_SCAN 件，试过的通常一两件
    online = {name: route_contracts.Peer(online=bool((peers.get(name) or {}).get("online"))) for name in able}
    return route_contracts.next_try(able, tried, online)


def _yields(connection, device, row, peers, now) -> bool:
    """来领的这台先让一让（用户 12-14，共用 `route_contracts.yields`）：发起人此刻在用的那台 CC 在线、也能读这件，先给它；
    这件可以领了 15 秒还没人领就谁来谁读。"""
    better = [name for name in _able(connection, row.kind, row.actor, row.account_key, peers,  # loop-query: 一次领取至多 LEASE_SCAN 件
                                     route_contracts.tried_of(row.get("tried_devices")))
              if name != device and (peers.get(name) or {}).get("online")
              and contracts.supports((peers.get(name) or {}).get("version") or "",
                                     contracts.minimum(row.kind, _json(row.get("params_json"))))]  # 太旧领不了的不让
    at = _at(row.requested_at)
    waited = (now - at).total_seconds() if at else float(route_contracts.PREFER_SECONDS)
    shaped = {name: route_contracts.Peer(users=frozenset((peer or {}).get("users") or ()), online=bool((peer or {}).get("online")),
                                         page=(peer or {}).get("page") or "") for name, peer in peers.items()}
    try:
        from pearnly_core.assistant import attention

        page = attention.last_device(row.actor) if row.actor else ""
    except Exception:  # noqa: BLE001 — 缓存读不出只是这次不分先后
        page = ""
    return bool(route_contracts.yields(device, origin=route_contracts.origin(row.actor, page, shaped),
                                       tried=route_contracts.tried_of(row.get("tried_devices")), better=better,
                                       waited=waited))


def _log_actor() -> str:
    """取电脑日志（NLT #9）不看连接使用授权、只给管理员（`pearnly_core.cc_desktop.logs.require_admin`）。"""
    from pearnly_core.cc_desktop import log_access

    return log_access.require_admin()


def _actor_ready(row) -> bool:
    """发起人此刻仍能用这条连接（录入权限 + 连接使用授权，与网页同一判据）；取日志的发起人此刻仍是管理员。"""
    if row.kind in contracts.LOG_KINDS:
        from pearnly_core.cc_desktop import log_access

        return log_access.is_admin(row.actor)
    if row.kind in contracts.REMOTE_KINDS:
        from pearnly_core.remote import access as remote_access

        return remote_access.ready(row.actor, row.target_device, _json(row.params_json), _now())
    try:
        connection_access.require_connection(frappe.get_doc(CONNECTION, row.connection), actor=row.actor)
        return True
    except (frappe.PermissionError, frappe.DoesNotExistError, frappe.ValidationError):
        frappe.clear_messages()
        return False


def _turns(connection, device, rows):
    """这几件读账套的请求里归这台电脑做的：``{请求名: (这台电脑那份账套的可达行, 替发起人读的人)}``（ADR-021 第 54 条；
    用户 11-17 定稿）。这台够得到那份账套（状态正常，读不要求能写），而且：回读（属于发起人）由发起人自己登录过 CC 的电脑做
    （`route_contracts.serves`，没有登录记录的电脑过渡期照旧算），发起人自己没有另一台在线、够得到这本的电脑时，公司里别人的电脑
    也替他读（上面有此刻仍能用这条连接的登录人，`connections.pool.stand_in_user`，替读的人记在请求上）；科目历史
    （``SHARED_KINDS``，账套的公共资料）够得到的电脑先来先做。没有档位、不看载荷版本、不黏住（只读）。"""
    keys = {row.account_key for row in rows if row.account_key}
    mine = account_pool.readable_reach(connection, device, keys)
    if not mine:
        return {}
    peers = credentials.pool_peers(connection)
    users = (peers.get(device) or {}).get("users") or ()
    doc = frappe.get_doc(CONNECTION, connection)
    found = {}
    now = _now()
    for row in rows:
        if row.account_key not in mine:
            continue
        tried = route_contracts.tried_of(row.get("tried_devices"))
        if device in tried and _untried(connection, row, tried, peers):  # loop-query: 只对这台试过的那几件（通常一两件）
            continue  # 这台读过这件、失败了，还有没试过的在线电脑：给它们（用户 12-14）；没有了这台再来
        if _yields(connection, device, row, peers, now):  # loop-query: 一次领取至多 LEASE_SCAN 件，排队的读账套请求通常一两件
            continue  # 发起的这台在线、也能读：先给它（最多让 15 秒）
        if contracts.shared(row.kind) or serves(users, row.actor):
            found[row.name] = (mine[row.account_key], "")
            continue
        if not route_contracts.stand_in_open(row.requested_at, writer_rule.current()):
            continue  # 旧件闸（主会话 11-17）：切换时刻之前建的请求不替读
        helper = account_pool.stand_in_user(doc, users, row.actor)  # loop-query: 一次扫描最多 LEASE_SCAN 件
        others = [name for name in account_pool.reachers(connection, row.account_key)  # loop-query: 同上
                  if name != device and name not in tried and serves((peers.get(name) or {}).get("users"), row.actor)
                  and (peers.get(name) or {}).get("online")]  # 他自己试过、读失败的那台不算（用户 12-14：换下一台）
        if helper and not others:
            found[row.name] = (mine[row.account_key], helper)
    return found


def lease_next(context, body) -> dict:
    wanted = contracts.next_request(body)
    now = _now()
    device = credentials.device_id(context.credential_id)
    adapter = frappe.db.get_value(CONNECTION, context.connection, "adapter") or ""
    kinds = contracts.allowed_kinds(adapter, wanted["kinds"])
    if set(kinds) != set(contracts.REMOTE_KINDS):
        # CC 读大账套时另有一条线程只来领远程控制：记了它，这台「会做的种类」就只剩这一种，读账套会被判成 CC 太旧
        _remember(context.connection, device, wanted["version"], kinds, now)
    _expire(context.connection, now)
    if not kinds:
        return {"request": None}
    marks = ", ".join(["%s"] * len(kinds))
    # 只看这台能领的：定向给它的、没定向的；读账套的只看它够得到的那几份（不然别的电脑才够得到的一批会占满扫描名额，
    # 后面定向给它的取文件要等那批过期，第 4 批审查 L1），归不归它再按 `_turns` 看。先不加锁挑，再锁挑中的那一件
    reach = sorted(account_pool.readable_keys(context.connection, device))
    books = f"OR account_key IN ({', '.join(['%s'] * len(reach))})" if reach else ""
    rows = frappe.db.sql(f"""SELECT name, kind, actor, account_key, requested_at, tried_devices, params_json FROM `tab{REQUEST}`
        WHERE connection = %s AND status = 'requested' AND kind IN ({marks}) AND IFNULL(target_device, '') IN (%s, '')
        AND (IFNULL(account_key, '') = '' {books})
        ORDER BY {contracts.LEASE_ORDER} LIMIT {LEASE_SCAN}""", (context.connection, *kinds, device, *reach), as_dict=True)
    accounts = [row for row in rows if row.account_key]
    turns = _turns(context.connection, device, accounts) if accounts else {}
    for candidate in rows:
        if candidate.account_key and candidate.name not in turns:
            continue
        if not frappe.db.sql(f"""SELECT name FROM `tab{REQUEST}` WHERE name = %s AND status = 'requested'
                FOR UPDATE""", (candidate.name,)):
            continue  # 别的电脑刚领走
        row = read(candidate.name)
        if not _actor_ready(row):
            _close(row, "failed", "actor_not_allowed", now)
            continue
        handle = secrets.token_hex(16)
        seconds = contracts.LEASE_SECONDS[row.kind]
        reach, reader = turns.get(row.name) or (None, "")
        row.update({"status": "leased", "lease_handle": handle, "lease_credential": context.credential_id,
                    "lease_device": device, "leased_at": now, "lease_expires_at": now + timedelta(seconds=seconds),
                    "companion_version": wanted["version"], "received_bytes": 0, "reader": reader})
        write(row)
        params = _json(row.params_json)
        if reach is not None:
            params = contracts.localize(params, reach.path, reach.root)
        return {"request": {"id": row.name, "kind": row.kind, "params": params, "handle": handle,
                            "lease_seconds": seconds, "chunk_bytes": contracts.CHUNK_BYTES,
                            "max_bytes": contracts.max_bytes(row.kind, wanted["version"])}}
    return {"request": None}


def complete(context, body) -> dict:
    data = contracts.complete_request(body)
    now = _now()
    found = frappe.db.sql(f"SELECT name FROM `tab{REQUEST}` WHERE name = %s FOR UPDATE", (data["request"],))
    row = read(found[0][0]) if found else None
    if (row is None or row.connection != context.connection or row.status != "leased"
            or row.lease_handle != data["handle"] or row.lease_credential != context.credential_id
            or not row.lease_expires_at or _at(row.lease_expires_at) <= now):
        # 不是这台电脑领的、已经交过、超时被收回：这件不用再交了
        raise contracts.ContractError("companion.on_demand_stale")
    if not data["ok"]:
        if data["code"] == contracts.BUSY_CODE and _busy_again(row, now):
            return {"status": "failed"}  # 账套被独占：这件放回排队再读一轮（用户 12-16），这台照常收尾
        if data["code"] in contracts.SAME_EVERYWHERE or not _retry_elsewhere(row, now):  # 这台读失败：换一台没试过的电脑接着读（用户 12-14），都试过才按失败收尾
            _close(row, "failed", data["code"], now)
        return {"status": "failed"}
    received = int(row.received_bytes or 0)
    if data["offset"] != received:
        return {"ok": False, "code": "companion.on_demand_offset", "received": received}
    total = received + len(data["content"])
    if total > contracts.MAX_BYTES[row.kind]:
        _close(row, "failed", "too_large", now)
        return {"ok": False, "code": "companion.on_demand_too_large"}
    try:
        store.write(row.name, received, data["content"])
    except ValueError:
        _close(row, "failed", "stored_part_missing", now)
        return {"ok": False, "code": "companion.on_demand_stale"}
    row.received_bytes = total
    row.lease_expires_at = max(_at(row.lease_expires_at), now + timedelta(seconds=contracts.LEASE_SECONDS[row.kind]))
    if data["final"]:
        size, digest = store.digest(row.name)
        if data["size"] != total or size != total or digest != data["sha256"]:
            _close(row, "failed", "content_mismatch", now)
            return {"ok": False, "code": "companion.on_demand_mismatch"}
        row.update({"status": "done", "result_bytes": total, "result_sha256": digest, "completed_at": now,
                    "meta_json": json.dumps(data["meta"], ensure_ascii=False, sort_keys=True), "lease_handle": None})
    write(row)
    return {"status": row.status, "received": total}
