"""CC 桌面版共用机器通道：按需请求（多产品共用，ADR-025）。产品请电脑读一样东西交回来（目前是 ``express_masters``：一本账套的
整套主档、各仓结存与准备载荷要用的账套资料）。

线上形状与 Cowork 的按需请求完全相同（共用的 `wire.request_contracts`）：电脑领一件（带一次性 handle）、分块交回、最后一块带
大小与 sha256；结果存站点私有目录（`store`），产品取走即删。读账套的请求带账套键：共享种类（账套的公共资料）够得到它的电脑
谁先来谁读；其余只由发起人登录过 CC 的、够得到它的电脑读。产品的固定顺序：:func:`find` 同一请求号还没了结的那件 → 没有就
:func:`waiting` 看有没有电脑能做 → :func:`create`；之后 :func:`status` / :func:`result` / :func:`drop`，或排他取走 :func:`take`。
"""
import json
import secrets
from datetime import timedelta

import frappe
from frappe import _

from pearnly_core.cc_desktop import books, devices, documents, products, request_wake, store
from pearnly_core.cc_desktop.wire import request_contracts as contracts
from pearnly_core.cc_desktop.wire import route_contracts
from pearnly_core.transaction import keyed

REQUEST = documents.REQUEST
LEASE_SCAN = 50
FIELDS = ("name", "request_key", "kind", "actor", "book_key", "target_device", "params", "status", "code", "requested_at",
          "lease_handle", "lease_device", "lease_expires_at", "received_bytes", "result_bytes", "result_sha256",
          "meta_json", "completed_at", "tried_devices")


def _now():
    return devices.now()


def _row(name):
    rows = frappe.get_all(REQUEST, filters={"name": name}, fields=list(FIELDS), limit=1)
    return rows[0] if rows else None


def _view(row):
    status, code = contracts.effective(row.status, row.code, row.requested_at, row.lease_expires_at, _now())
    return {"request": row.name, "kind": row.kind, "status": status, "code": code, "book_key": row.book_key,
            "requested_at": row.requested_at, "completed_at": row.completed_at, "device": row.lease_device or "",
            "waited": bool(row.actor), "tried": sorted(route_contracts.tried_of(row.tried_devices))}


def find(kind, request_key):
    """同一请求号还没了结（排队 / 在读 / 读好了没取走）的那件；没有回 None。"""
    rows = frappe.get_all(REQUEST, filters={"request_key": request_key, "kind": kind}, fields=list(FIELDS), limit=1)
    if not rows:
        return None
    view = _view(rows[0])
    return view if view["status"] in ("requested", "leased", "done") else None


def latest(kind, request_key):
    """同一请求号最近的那件，任何状态（含电脑读失败 ``failed`` / 没人领 ``expired``）；没有回 None。产品据此分清「还没发」和
    「发了、电脑读失败」，失败的不再每次重发。"""
    rows = frappe.get_all(REQUEST, filters={"request_key": request_key, "kind": kind}, fields=list(FIELDS),
                          order_by="requested_at desc", limit=1)
    return _view(rows[0]) if rows else None


def waiting(kind, book_key, actor=None, params=None):
    """此刻没有电脑能做这件就说为什么（不建请求）：``missing``（发起人一台登录过 CC 的电脑都没有，非共享种类）、
    ``unreachable``（没有一台够得到这份账套）、``offline``（够得到的都关着，或在线的都太旧而有版本够的那台关着）、``update_needed``（够得到的全都太旧）。能做回 None。"""
    peers = devices.peers()
    reach = (books.reachers([book_key], writable_only=False) or {}).get(book_key) or []
    if not contracts.shared(kind):
        mine = [name for name, peer in peers.items() if route_contracts.serves(peer.users, actor)]
        if not mine:
            return {"reason": "missing"}
        reach = [name for name in reach if name in mine]
    if not reach:
        return {"reason": "unreachable"}
    online = [name for name in reach if (peers.get(name) or route_contracts.Peer()).online]
    if not online:
        return {"reason": "offline"}
    need = contracts.minimum(kind, params)
    versions = devices.versions_of(reach)
    if any(contracts.supports(versions.get(name, ""), need) for name in online):
        return None
    # 在线的都太旧，但够得到它的电脑里有版本够的、只是此刻离线（心跳超时、关机）：是「电脑未连接」，不是「要更新」
    # （11-30 train-1130 副本：1.12.26 那台一时没心跳、另一台够得到同一账套键的旧电脑在线，引导卡头误报「需更新」）
    if any(contracts.supports(versions.get(name, ""), need) for name in reach if name not in online):
        return {"reason": "offline"}
    return {"reason": "update_needed"}


def _kinds():
    """本站点的电脑能做的种类：产品声明的，加上共用层自己的（取日志 NLT #9、远程控制 ADR-030，不随产品）。"""
    return [*products.kinds(), *contracts.OWN_RULE_KINDS]


def _candidates(kind, book_key, actor, peers=None):
    """能做这件读账套请求的电脑：够得到这份账套的；不是共享种类时只算发起人登录过 CC 的（同 :func:`lease_next`）。"""
    peers = devices.peers() if peers is None else peers
    reach = (books.reachers([book_key], writable_only=False) or {}).get(book_key) or []
    if contracts.shared(kind):
        return [name for name in reach if name in peers]
    return [name for name in reach if route_contracts.serves((peers.get(name) or route_contracts.Peer()).users, actor)]


def untried(kind, book_key, actor, tried, peers=None) -> bool:
    """这件读账套请求还有没有没试过、此刻在线的电脑能做（产品判出某台交回的结果不能用、要换一台再读时先问，用户 12-14）。"""
    peers = devices.peers() if peers is None else peers
    return route_contracts.next_try(_candidates(kind, book_key, actor, peers), tried, peers)


def create(kind, request_key, params, *, book_key="", actor, target_device="", tried=()):
    """建一件（同一请求号已经有了结的旧行就换掉）。回 ``{request, status}``。调用方先 :func:`find`、:func:`waiting`。
    定向给一台电脑的种类（``DEVICE_KINDS``，取日志）带 ``target_device``、不带账套键，只派给那台。``tried``：这几台交回的结果
    不能用（产品判，如科目表读回空），这一件不再给它们（用户 12-14）。``actor`` 给空 = 系统自动排的、没有人在等：排在有人等的后面
    （`request_contracts.LEASE_ORDER`）；之后有人要用同一件就 :func:`wanted`。别处同一刻先建成了同一件：回那一件，不报错（:func:`_add`）。"""
    kind = contracts.kind(kind)
    if kind not in _kinds():
        frappe.throw(_("cc_desktop.request_invalid"))
    from pearnly_core.write_precheck import peek

    if peek.active():
        # CC 引导卡「只看」那一次（`write_precheck.peek`）：不建请求、不叫醒电脑（调用方照「在读」判，正式出卡那次照旧会请）
        return {"request": "", "status": "requested"}
    if kind in contracts.OWN_RULE_KINDS:
        target_device, book_key = contracts.target(kind, target_device, "")
        if not target_device:
            frappe.throw(_("cc_desktop.request_invalid"))
    else:
        target_device = ""  # 别的种类照旧按账套键分派（这条通道上没有定向的读文件夹）
    request_key = contracts.request_key(request_key)
    params = contracts.params(params)
    old = frappe.get_all(REQUEST, filters={"request_key": request_key}, pluck="name")
    for name in old:
        store.drop(name)
        documents.remove(REQUEST, name)
    _clean()
    name = secrets.token_hex(16)
    tried = sorted({item for item in tried or () if isinstance(item, str) and item}) if not target_device else []
    values = {"request_key": request_key, "kind": kind, "actor": actor, "book_key": book_key,
              "target_device": target_device, "tried_devices": json.dumps(tried) if tried else "",
              "params": json.dumps(params, ensure_ascii=False, sort_keys=True), "status": "requested",
              "requested_at": _now(), "received_bytes": 0}
    first = keyed.write(lambda taken: _add(name, values, taken))
    if first is not None:
        return first  # 先建成的是系统自动排的也不在这里 :func:`wanted`：那是排他锁，几处同时撞上会互锁；下一次 :func:`find` 到它时再提到前面
    if target_device:
        request_wake.ring([target_device])
    else:
        request_wake.ring((books.reachers([book_key], writable_only=False) or {}).get(book_key) or ())
    return {"request": name, "status": "requested"}


def _add(name, values, taken) -> dict | None:
    """插入这一件，回 None。``taken``：别处同一刻先建成了同一个请求号（写账准备、主档同步、每分钟的检查都会请电脑读同一本，12-31 真机：
    整批写入失败、卡片露出数据库原文）——它还没了结就用它（回 :func:`_view`），已了结的换掉。加锁读：普通读还看不到它；
    用共享锁：撞键后各自已持共享锁，再抢排他锁会互锁（真库 8 条连接实测）。"""
    if taken:
        rows = frappe.db.sql(f"""SELECT {', '.join(FIELDS)} FROM `tab{REQUEST}`
            WHERE request_key = %s LOCK IN SHARE MODE""", (values["request_key"],), as_dict=True)
        if rows:
            row = rows[0]
            if row.kind != values["kind"] or values["target_device"] and (row.actor, row.target_device) != (values["actor"], values["target_device"]):
                frappe.throw(_("cc_desktop.request_invalid"))  # 定向的（日志、远程）只认本人对这台电脑的那件
            made = _view(row)
            if made["status"] in ("requested", "leased", "done"):
                return made
            store.drop(row.name)
            documents.remove(REQUEST, row.name)
    documents.new(REQUEST, name, values)
    return None


def wanted(made, actor=None) -> None:
    """有人要用这件（:func:`find` 回的）、它却是系统自动排的、还没有电脑领：记上他（``actor``，默认当前用户），
    提到前面读（D-190）。"""
    from pearnly_core.write_precheck import peek

    if made["status"] != "requested" or made["waited"] or peek.active():
        return
    frappe.db.sql(f"""UPDATE `tab{REQUEST}` SET actor = %s WHERE name = %s AND status = 'requested'
        AND IFNULL(actor, '') = ''""", (actor or frappe.session.user, made["request"]))


def _clean():
    """一周前的旧请求（含没取走的结果）顺手删掉，不另开定时任务。"""
    edge = _now() - timedelta(seconds=contracts.KEEP_SECONDS)
    for name in frappe.get_all(REQUEST, filters={"requested_at": ["<", edge]}, pluck="name", limit=200):
        store.drop(name)
        documents.remove(REQUEST, name)


def record(name):
    """一件请求的整行（发起人、种类、定向电脑……）；没有回 None。调用方自己核权限。"""
    return _row(name)


def status(name):
    row = _row(name)
    return _view(row) if row else None


def result(name):
    """读好的结果 ``(字节, meta)``；没读好回 (None, {})。"""
    row = _row(name)
    if not row or row.status != "done":
        return None, {}
    try:
        meta = json.loads(row.meta_json or "{}")
    except ValueError:
        meta = {}
    return store.read(name), meta


def drop(name):
    store.drop(name)
    documents.remove(REQUEST, name)


def take(name):
    """产品取走读好的一件（排他，11-28 并发冲突 ④）：加锁读这一行，仍是读好了才归本路，回 ``(字节, meta)``；行在本事务里删，
    结果文件等提交之后再删。没读好、或别的一路刚取走（行已删）回 None。

    为什么不用 :func:`result` + :func:`drop`：两路（网页 / LINE / CC 当场落库与每分钟的定时落库）同时取同一件时都读到「读好了」、
    各落一遍；``drop`` 当场删文件，取走的那笔事务之后被回滚时行回来了、文件已没有，下一轮读到空内容。这里后到的那路在这一行的锁上
    等前一路提交、再读到行已删；回滚时行和文件都还在，下一轮照样能取。"""
    row = frappe.db.get_value(REQUEST, name, ["name", "status", "meta_json"], as_dict=True, for_update=True)
    if not row or row.status != "done":
        return None
    try:
        meta = json.loads(row.meta_json or "{}")
    except ValueError:
        meta = {}
    content = store.read(name)
    documents.remove(REQUEST, name)
    frappe.db.after_commit.add(lambda: store.drop(name))
    return content, meta


# ── 电脑领请求、交结果 ─────────────────────────────────────────────────────────


def _close(doc, state, code, moment):
    doc.update({"status": state, "code": code, "completed_at": moment, "lease_handle": None})
    documents.persist(doc)
    if state != "done":
        store.drop(doc.name)


def _expire(moment):
    edge = moment - timedelta(seconds=contracts.CLAIM_SECONDS)
    for row in frappe.get_all(REQUEST, filters={"status": ["in", ["requested", "leased"]]},
                              fields=["name", "status", "requested_at", "lease_expires_at"], limit=200):
        if (row.status == "requested" and row.requested_at and row.requested_at < edge) or (
                row.status == "leased" and (not row.lease_expires_at or row.lease_expires_at <= moment)):
            doc = frappe.get_doc(REQUEST, row.name, for_update=True)
            if doc.status == "leased" and _retry_elsewhere(doc, moment):  # loop-query: 只对领了超时的那几件（每次至多 200 件，通常没有）
                continue  # 领了超时：换一台没试过、在线的电脑接着读（用户 12-14）
            if doc.status in ("requested", "leased"):
                _close(doc, "expired", "not_claimed" if doc.status == "requested" else "lease_expired", moment)


def _retry_elsewhere(doc, moment) -> bool:
    """领走这件的电脑读失败 / 领了超时：还有没试过、在线、能做的电脑就记下这台、回到排队给别的电脑（发起的这台、名下的、
    够得到的按 :func:`lease_next` 的顺序），回 True；都试过了回 False（照旧按失败收尾）。只管读账套的种类（定向的取日志、读文件夹
    只有那一台）。"""
    if doc.kind not in contracts.ACCOUNT_KINDS or not doc.book_key or not doc.lease_device:
        return False
    tried = route_contracts.tried_of(doc.tried_devices) | {doc.lease_device}
    peers = devices.peers()
    candidates = _candidates(doc.kind, doc.book_key, doc.actor, peers)
    if not route_contracts.next_try(candidates, tried, peers):
        return False
    _requeue(doc, moment, tried, [name for name in candidates if name not in tried])
    return True


def _requeue(doc, moment, tried, ring, **changes):
    """把领走的这件放回排队（换台重读、账套被独占后再读一轮）：清掉租约与交了一半的字节，叫醒 ``ring`` 这几台。"""
    store.drop(doc.name)
    doc.update({"status": "requested", "code": "", "tried_devices": json.dumps(sorted(tried)) if tried else "",
                "requested_at": moment, "lease_handle": None, "lease_device": None, "lease_expires_at": None,
                "received_bytes": 0, **changes})
    documents.persist(doc)
    request_wake.ring(ring)


def _busy_again(doc, moment) -> bool:
    """电脑报账套被独占（`request_contracts.busy_again`）：放回排队、谁来谁再读一轮（不记成这台试过），回 True；轮数用完回 False。"""
    if not doc.book_key or not contracts.busy_again(doc.kind, contracts.BUSY_CODE, doc.get("busy_rounds")):
        return False
    _requeue(doc, moment, route_contracts.tried_of(doc.tried_devices),
             _candidates(doc.kind, doc.book_key, doc.actor, devices.peers()),
             busy_rounds=int(doc.get("busy_rounds") or 0) + 1)
    return True


def lease_next(context, body):
    wanted = contracts.next_request(body)
    context = devices.revalidate(context)
    moment = _now()
    devices.touch(context)
    kinds = [kind for kind in wanted["kinds"] if kind in _kinds()]
    _expire(moment)
    if not kinds:
        return {"request": None}
    aimed = _lease_aimed(context, wanted, [kind for kind in kinds if kind in contracts.OWN_RULE_KINDS], moment)
    if aimed:
        return aimed
    kinds = [kind for kind in kinds if kind not in contracts.OWN_RULE_KINDS]
    if not kinds:
        return {"request": None}
    reach = books.readable(context.device)
    if not reach:
        return {"request": None}
    users = devices.signed_in(context.device)
    marks, keys = ", ".join(["%s"] * len(kinds)), sorted(reach)
    rows = frappe.db.sql(f"""SELECT name, kind, actor, book_key, params, requested_at, tried_devices FROM `tab{REQUEST}`
        WHERE status = 'requested' AND kind IN ({marks}) AND book_key IN ({', '.join(['%s'] * len(keys))})
        ORDER BY {contracts.LEASE_ORDER} LIMIT {LEASE_SCAN}""", (*kinds, *keys), as_dict=True)
    peers = None
    for candidate in rows:
        if not contracts.shared(candidate.kind) and not route_contracts.serves(users, candidate.actor):
            continue
        tried = route_contracts.tried_of(candidate.tried_devices)
        peers = devices.peers() if peers is None else peers  # loop-query: 一次领取只取一次（首件时）
        if context.device in tried and untried(candidate.kind, candidate.book_key, candidate.actor, tried, peers):  # loop-query: 一次领取至多 LEASE_SCAN 件，试过的通常一两件
            continue  # 这台读过这件、失败了（或交回的不能用），还有没试过的在线电脑：给它们；没有了这台再来
        if _yields(context.device, candidate, tried, peers, moment):  # loop-query: 一次领取至多 LEASE_SCAN 件，排队的读账套请求通常一两件
            continue
        if not contracts.supports(wanted["version"], contracts.minimum(candidate.kind, _params_of(candidate.params))):
            continue  # 带了后加参数的请求只给认得它的版本（旧版领了只会回 params_invalid）
        doc = frappe.get_doc(REQUEST, candidate.name, for_update=True)
        if doc.status != "requested":
            continue  # 别的电脑刚领走
        handle, seconds = _lease(doc, context, wanted, moment)
        spelling = reach[doc.book_key]
        params = contracts.localize(json.loads(doc.params or "{}"), spelling.path, spelling.root)
        return {"request": {"id": doc.name, "kind": doc.kind, "params": params, "handle": handle,
                            "lease_seconds": seconds, "chunk_bytes": contracts.CHUNK_BYTES,
                            "max_bytes": contracts.max_bytes(doc.kind, wanted["version"])}}
    return {"request": None}


def _yields(device, candidate, tried, peers, moment) -> bool:
    """来领的这台先让一让（用户 12-14，共用 `route_contracts.yields`）：发起人此刻在用的那台 CC 在线、也能读这件，先给它；
    这件可以领了 15 秒还没人领就谁来谁读。"""
    peers = {**peers, device: (peers.get(device) or route_contracts.Peer())._replace(online=True)}
    better = [name for name in _candidates(candidate.kind, candidate.book_key, candidate.actor, peers)  # loop-query: 一次领取至多 LEASE_SCAN 件，通常一两件
              if name != device and (peers.get(name) or route_contracts.Peer()).online]
    need = contracts.minimum(candidate.kind, _params_of(candidate.params))
    versions = devices.versions_of(better)  # loop-query: 同上
    better = [name for name in better if contracts.supports(versions.get(name, ""), need)]  # 太旧领不了这件的不让
    at = candidate.requested_at
    waited = (moment - at).total_seconds() if at else float(route_contracts.PREFER_SECONDS)
    return bool(route_contracts.yields(device, origin=devices.origin(candidate.actor, peers), tried=tried, better=better,
                                       waited=waited))


def _lease(doc, context, wanted, moment):
    handle = secrets.token_hex(16)
    seconds = contracts.LEASE_SECONDS[doc.kind]
    doc.update({"status": "leased", "lease_handle": handle, "lease_device": context.device, "leased_at": moment,
                "lease_expires_at": moment + timedelta(seconds=seconds), "companion_version": wanted["version"],
                "received_bytes": 0})
    documents.persist(doc)
    return handle, seconds


def _admin(user) -> bool:
    from pearnly_core.cc_desktop import log_access

    return log_access.is_admin(user)


def _lease_aimed(context, wanted, kinds, moment):
    """定向给这台电脑的请求（取日志、远程控制）：不看账套、不看发起人在哪台登录过，只给 ``target_device`` 这台。"""
    if not kinds:
        return None
    from pearnly_core.remote import access as remote_access

    marks = ", ".join(["%s"] * len(kinds))
    rows = frappe.db.sql(f"""SELECT name FROM `tab{REQUEST}` WHERE status = 'requested' AND kind IN ({marks})
        AND target_device = %s ORDER BY requested_at, name LIMIT {LEASE_SCAN}""", (*kinds, context.device), as_dict=True)
    for candidate in rows:
        doc = frappe.get_doc(REQUEST, candidate.name, for_update=True)  # loop-query: 一般只有一件，最多 LEASE_SCAN
        if doc.status != "requested":
            continue
        # 建好之后发起人被取消管理员、或手机已解绑：不交（同 Cowork 那条通道）
        if not (remote_access.ready(doc.actor, doc.target_device, _params_of(doc.params), moment)  # loop-query: 同上
                if doc.kind in contracts.REMOTE_KINDS else _admin(doc.actor)):
            _close(doc, "failed", "actor_not_allowed", moment)
            continue
        handle, seconds = _lease(doc, context, wanted, moment)
        return {"request": {"id": doc.name, "kind": doc.kind, "params": json.loads(doc.params or "{}"), "handle": handle,
                            "lease_seconds": seconds, "chunk_bytes": contracts.CHUNK_BYTES,
                            "max_bytes": contracts.max_bytes(doc.kind, wanted["version"])}}
    return None


def _params_of(text):
    try:
        value = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def complete(context, body):
    data = contracts.complete_request(body)
    context = devices.revalidate(context)
    moment = _now()
    found = frappe.db.sql(f"SELECT name FROM `tab{REQUEST}` WHERE name = %s FOR UPDATE", (data["request"],))
    doc = frappe.get_doc(REQUEST, found[0][0]) if found else None
    if (doc is None or doc.status != "leased" or doc.lease_handle != data["handle"]
            or doc.lease_device != context.device or not doc.lease_expires_at or doc.lease_expires_at <= moment):
        raise contracts.ContractError("companion.on_demand_stale")
    if not data["ok"]:
        if data["code"] == contracts.BUSY_CODE and _busy_again(doc, moment):
            return {"status": "failed"}  # 账套被独占：这件放回排队再读一轮（用户 12-16），这台照常收尾
        if data["code"] not in contracts.SAME_EVERYWHERE and _retry_elsewhere(doc, moment):
            return {"status": "failed"}  # 这台读失败：换一台没试过的电脑接着读（用户 12-14），这台照常收尾
        _close(doc, "failed", data["code"], moment)
        _wake(doc)
        return {"status": "failed"}
    received = int(doc.received_bytes or 0)
    if data["offset"] != received:
        return {"ok": False, "code": "companion.on_demand_offset", "received": received}
    total = received + len(data["content"])
    if total > contracts.MAX_BYTES[doc.kind]:
        _close(doc, "failed", "too_large", moment)
        return {"ok": False, "code": "companion.on_demand_too_large"}
    try:
        store.write(doc.name, received, data["content"])
    except ValueError:
        _close(doc, "failed", "stored_part_missing", moment)
        return {"ok": False, "code": "companion.on_demand_stale"}
    doc.received_bytes = total
    doc.lease_expires_at = max(doc.lease_expires_at, moment + timedelta(seconds=contracts.LEASE_SECONDS[doc.kind]))
    if data["final"]:
        size, digest = store.digest(doc.name)
        if data["size"] != total or size != total or digest != data["sha256"]:
            _close(doc, "failed", "content_mismatch", moment)
            return {"ok": False, "code": "companion.on_demand_mismatch"}
        doc.update({"status": "done", "result_bytes": total, "result_sha256": digest, "completed_at": moment,
                    "meta_json": json.dumps(data["meta"], ensure_ascii=False, sort_keys=True), "lease_handle": None})
    documents.persist(doc)
    if doc.status == "done":
        _wake(doc)
        _done(doc)
    return {"status": doc.status, "received": total}


def _done(doc):
    """读好了：告诉产品（`products.request_done`），产品当场排后续，不等每分钟那一轮。出错只记日志——结果已存好，
    产品的每分钟推进照样会接手，不能因此让电脑的这次交结果失败。"""
    from pearnly_core.transaction import conflicts

    frappe.db.savepoint("pcc_request_done")
    try:
        products.request_done(doc.kind, doc.book_key or "")
    except Exception as error:  # noqa: BLE001
        if conflicts.is_conflict(error):
            raise
        frappe.db.rollback(save_point="pcc_request_done")
        frappe.log_error(title="CC request done hook failed", message=frappe.get_traceback()[-3000:])


def _wake(doc):
    """LINE 上有人在等这件读好（「正在读取」之后，`pearnly_core.line_ui.receipt`，用户 11-22）：按请求号叫醒，提交后由产品接着回。"""
    from pearnly_core.line_ui import receipt as line_receipt

    line_receipt.wake_topic("cc-request:" + str(doc.request_key or ""))
