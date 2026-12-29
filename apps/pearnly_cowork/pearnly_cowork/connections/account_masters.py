"""这台电脑上任一份 Express 账套的主档（科目表、部门、供应商 / 客户、商品、存货科目组）在不在、要不要请电脑读。

一台事务所的电脑管着很多家客户的账套，CC 桌面端平时只按期上报它当前选的那一份；别的账套的主档要按账套读一次
（`refresh.lease` 交给够得到它的一台电脑、`collector` 存进那份账套自己的账套资料 `pool.facts`、`preparation` 按账套取；
多台电脑时哪台读的都一样，同一份物理账套，ADR-021）。要人选的项、推送准备、
定时任务的默认科目要用某份账套的主档时，先经这里：有就用；没有就请电脑读（同一份账套同一时刻只排一个，不打断正在读的），
并照实回「正在读 / 电脑离线 / 要升级 / 读不到」，不把空的科目表当成「没有科目」交给人选。

只做本地读写，不提交、不发外部请求；调用方持有连接行锁（`state.read` 默认加锁）并负责提交。
"""
from datetime import datetime, timedelta, timezone
import uuid

import frappe

from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_core.cc_desktop.wire import route_contracts
from . import access, model, pool, preparation, refresh, state

READY, READING, OFFLINE, UPDATE_NEEDED, UNAVAILABLE, FAILED = (
    "ready", "reading", "offline", "update_needed", "unavailable", "failed")
# 别的账套的主档读过多久后，用到时在后台再读一次（照旧先用读过的那份）：与电脑当前选的账套同一节奏
# （CC 桌面端每 30 分钟按期上报一次所选账套的目录，`worker._CATALOG_INTERVAL_S`）。
REREAD_AFTER = timedelta(minutes=30)
# 读失败（账套打不开、文件夹连不上）后多久再请电脑读：这期间照实回「读不到」，不每次都排一个新的。
RETRY_AFTER_FAILURE = timedelta(minutes=10)


# 网页「重新读取」（:func:`ensure` 的 ``force``）请的那一次读回来时照落空表（`collector`：平时「有 → 空」的那几张表说不准时沿用上次）。
# 记在缓存里到读回为止（读失败换一台再读的，留给真读回的那次），最长这么久（电脑领读的租约 15 分钟，`refresh.LEASE_SECONDS`）
MANUAL = "cowork-manual-read:"
MANUAL_TTL = 1800


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _manual_key(connection, account) -> str:
    return f"{MANUAL}{connection}:{normalize_express_account_key(account)}"


def take_manual(connection, account) -> bool:
    """这份账套有没有人在网页上点了「重新读取」、还没读回：有就取走（只认读回的这一次）。"""
    key = _manual_key(connection, account)
    if not frappe.cache.get_value(key):
        return False
    frappe.cache.delete_value(key)
    return True


def _chart(found):
    """读到过这份账套的科目表、且不是空的（Express 账套总有科目表；空的是没读出来）。"""
    accounts = (found or {}).get("reported_accounts")
    return isinstance(accounts, list) and bool(accounts)


def _last_read(doc, key):
    """这份账套最近一次读（请求）的状态、结束时间、失败原因与读过它的电脑（试过的 + 最后领它的那台）；没请求过回 None 与空。"""
    head = state.heads(doc).get(key) or {}
    if not head.get("request_id"):
        return None, None, None, ()
    row = frappe.db.get_value(state.REFRESH, head["request_id"],
                              ["connection", "connection_revision", "status", "completed_at", "error_code",
                               "tried_devices", "lease_device"], as_dict=True)
    if not row or row.connection != doc.name or int(row.connection_revision or 0) != int(doc.record_revision or 0):
        return None, None, None, ()
    tried = route_contracts.tried_of(row.tried_devices) | ({row.lease_device} if row.lease_device else set())
    return row.status, row.completed_at, row.error_code, tuple(sorted(tried))


def _labels(peers, names):
    """几台电脑给人看的名字（电脑名，没有就用编号），排好去重。"""
    return sorted({str((peers.get(name) or {}).get("label") or name) for name in names or () if name})


def view(doc, account, now=None):
    """这份账套主档此刻的状况（只读）：``{"state", "account_set", "selected", "present", "request", "error_code"?, "computers"?}``
    （``computers``：读不到时是读过它的那几台、要升级时是够得到它的那几台的电脑名，用户 12-14 文案带上电脑名）。

    ``present``：读到过这份账套的科目表（账套资料）。有科目表、没读到客户 / 供应商时另带 ``party_state``（`_party_state`）。``state``：有且电脑在线是 ``ready``；电脑报过离线是
    ``offline``；没有时按情况是 ``reading``（在读或该读）/ ``failed``（刚读过还是没有）/ ``unavailable``（池里没有电脑
    够得到它、能写）/ ``update_needed``（电脑上的 CC 桌面端只读得了它当前选的那份）。
    目录是旧版 CC 报的、而够得到它的电脑已是新版时带 ``catalog_state``（:func:`_catalog_state`，D-235）。
    ``selected``：这份资料是某台电脑按期上报它当前选的账套时带来的、还新（那台会自己接着报，不另排）。
    ``request`` 为 ``"new"`` 表示该请电脑读（没有，或别的账套读过很久了），否则 ``None``。
    在线与版本看池里够得到这份账套的电脑（`member.presence`，由 Companion 经钩子提供）：任一台在线就算在线，任一台的
    CC 桌面端读得了别的账套就不算要升级；池里还没有电脑报过账套名单时看池里任一台。"""
    now = now or _now()
    account = normalize_express_account_key(account)
    result = {"state": READY, "account_set": account, "selected": False, "present": True, "request": None}
    if doc.adapter != "express" or not account:
        return result
    peers = pool.presence(doc.name)
    reachers = [device for device in pool.reachers(doc.name, account, writable=True) if device in peers]
    pool_reported = pool.any_reach(doc.name)
    relevant = reachers if pool_reported else list(peers)
    online = any(peers[device].get("online") for device in relevant)
    facts = pool.facts(doc.name, account) or {}
    seen = facts.get("_seen_at")
    selected = bool(facts.get("_routine") and seen and now - seen < 2 * REREAD_AFTER)
    found = preparation.reported_masters(doc, account) or {}
    present = _chart(found)
    _, _, key = state.scope(account, doc.adapter)
    status, completed_at, error_code, readers = _last_read(doc, key)
    pending = status in ("requested", "leased")
    result.update(selected=selected, present=present)
    if present:
        # 别的账套：读过很久了就在后台再读一次（照旧先用这份）；电脑当前选的那份由它按期上报。
        if not selected and not pending and (completed_at is None or now - completed_at >= REREAD_AFTER):
            result["request"] = "new"
        result["state"] = READY if online else OFFLINE
        _catalog_state(result, facts, peers, relevant, pending, status, completed_at, error_code, readers, now)
        if not _parties(facts):
            _party_state(result, peers, relevant, online, selected, pending, status, completed_at, error_code, readers, now)
        return result
    if (relevant and not selected
            and not any(refresh.reads_any_account_set(peers[device].get("version")) for device in relevant)):
        result.update(state=UPDATE_NEEDED, computers=_labels(peers, relevant))  # 旧版只读它当前选的那份：别的账套的请求不会交给它
        return result
    if pending:
        result["state"] = READING if online else OFFLINE
        return result
    read_empty = isinstance(found.get("reported_accounts"), list)  # 读到了、科目表是空的（出自当前凭据）
    if (completed_at is not None and now - completed_at < RETRY_AFTER_FAILURE
            and (status == "failed" or (status == "succeeded" and read_empty))):
        # 刚读过还是没有科目表（读失败，或那份账套读不出科目）：照实说，过一阵再请电脑读
        result.update(state=FAILED, error_code=error_code or "ERR_CHART_EMPTY", computers=_labels(peers, readers))
        return result
    if peers and pool_reported and not reachers:
        result["state"] = UNAVAILABLE  # 池里没有电脑够得到它、能写：读不到，也推不了
        return result
    result.update(state=READING if online else OFFLINE, request="new")
    return result


def _catalog_state(result, facts, peers, relevant, pending, status, completed_at, error_code, readers, now):
    """目录是旧版 CC 报的（没有物料单位等，`refresh.full_catalog`），而够得到它、能写的电脑里已经有新版：请新版重读一次，读回前这一块的
    状况放 ``result["catalog_state"]``（在读 / 离线 / 读不到），判题与写账先等它（12-29 D-235：升级后第一张票照旧目录判，24 个写成 24 箱）。
    只有旧版电脑的不带（照旧，不拦）。"""
    newer = refresh.newer_readers(facts, peers, relevant)
    if not newer:
        return
    if not any(peers[device].get("online") for device in newer):
        result["catalog_state"] = OFFLINE  # 不为它另排读取：旧版读回来还是缺，它上线、用到时再请
    elif pending:
        result["catalog_state"] = READING
    elif completed_at is not None and now - completed_at < RETRY_AFTER_FAILURE and (
            status == "failed" or str(facts.get("_catalog_version") or "").startswith(pool.CATALOG_PARTIAL)):
        result.update(catalog_state=FAILED, error_code=error_code or "ERR_MASTER_READ", computers=_labels(peers, readers))
    else:
        result.update(catalog_state=READING, request="new")


PARTY_LISTS = ("reported_customers", "reported_suppliers")


def _parties(facts) -> bool:
    """读到过这份账套的客户与供应商（两张都是表，空表也算读到）。"""
    return all(isinstance((facts or {}).get(key), list) for key in PARTY_LISTS)


def _party_state(result, peers, relevant, online, selected, pending, status, completed_at, error_code, readers, now):
    """科目表有、客户 / 供应商没读到时，对方资料这一块的状况 ``result["party_state"]``（同税号几个档要靠它判，12-14；
    科目表照用 ``result["state"]``）。CC 桌面端按期上报所选账套时，科目表每拍都带、客户 / 供应商目录 30 分钟才带一次：刚配对、
    刚换所选账套，或目录读失败（读不到就整份不交），这份账套就是这样。不等那一次：当场请电脑按账套读一次（按账套读的那次科目表
    与目录一起交回，`worker` 的 ``collect_account``），读回后照常续上；读过还是没有，照实回「读不到」，过一阵再读。"""
    if (relevant and not any(refresh.reads_any_account_set(peers[device].get("version")) for device in relevant)):
        # 旧版只读它当前选的那份：是它所选的，等它按期上报的目录；不是就只能升级
        if selected:
            result["party_state"] = READING if online else OFFLINE
        else:
            result.update(party_state=UPDATE_NEEDED, computers=_labels(peers, relevant))
        return
    if pending:
        result["party_state"] = READING if online else OFFLINE
        return
    if completed_at is not None and now - completed_at < RETRY_AFTER_FAILURE and status in ("failed", "succeeded"):
        result.update(party_state=FAILED, error_code=error_code or "ERR_PARTIES_MISSING", computers=_labels(peers, readers))
        return
    result.update(party_state=READING if online else OFFLINE, request="new")


def wants_read(doc, account, result, *, force=False) -> bool:
    """该不该请电脑读这份账套的主档（判定的唯一入口）：:func:`view` 判为该读（缺的、读过很久的），或调用方要求立刻重读
    （``force``：网页「重新读取」，Cowork 12-15 按批预选部门要马上看到 Express 里刚加的部门），或 CC 桌面版报来这本账套变了、
    最近一次请读还在变化之前（12-15 账套盯守，`ledger_watch.changed_since_read`）。已经在读的不再排、不打断。"""
    if result.get("request") == "new":
        return True
    if doc.adapter != "express" or result.get("state") not in (READY, OFFLINE):
        return False
    if not force:
        from . import ledger_watch

        if not ledger_watch.changed_since_read(doc, result["account_set"]):
            return False
    _, _, key = state.scope(result["account_set"], doc.adapter)
    status = _last_read(doc, key)[0]
    return status not in ("requested", "leased")


def ensure(doc, account, actor, now=None, *, force=False):
    """要用这份账套的主档：缺的、读过很久的请电脑读一次（已经在读就不再排，也不打断它）；回 :func:`view`。

    ``doc`` 是已加锁的连接行；建了请求（或把自动排的那件提到前面，`refresh.wanted`）时 ``result["requested"]`` 为真（调用方据此提交）。``force``：读到过的也立刻再读一次
    （:func:`wants_read`）。"""
    now = now or _now()
    result = view(doc, account, now)
    from pearnly_core.write_precheck import peek

    if force and not peek.active() and (result.get("request") == "new" or result.get("state") in (READY, OFFLINE)):
        # 这次会读（或正在读）：读回来照落，空表也认（`collector`）
        frappe.cache.set_value(_manual_key(doc.name, result["account_set"]), 1, expires_in_sec=MANUAL_TTL)
    if peek.active() or not wants_read(doc, account, result, force=force):
        # CC 引导卡「只看」那一次（`write_precheck.peek`）不请电脑读：照此刻的状况判，正式出卡那次照旧会请
        if (doc.adapter == "express" and not peek.active()
                and refresh.wanted(doc, state.scope(result["account_set"], doc.adapter)[2], actor)):
            result["requested"] = True
        result.pop("request", None)
        return result
    result.pop("request", None)
    kind, key, head_key = state.scope(result["account_set"], doc.adapter)
    identity = model.request_identity(frappe.local.site, actor, "refresh:" + doc.name, "auto:" + uuid.uuid4().hex)
    signature = model.fingerprint([doc.name, int(doc.record_revision), kind, key])
    refresh.create(doc, kind, key, head_key, actor=actor, identity=identity, signature=signature, now=now)
    access.write(doc)
    result["requested"] = True
    return result


__all__ = ["FAILED", "OFFLINE", "READING", "READY", "UNAVAILABLE", "UPDATE_NEEDED", "ensure", "take_manual", "view", "wants_read"]
