"""Express 连接这个「池」里的账套登记、可达与账套资料（ADR-021，方案 2.2–2.4）。

- 登记 `Cowork Express Account Set`：一份物理账套一行，按（连接，规范键）唯一。**规范键与规范根登记后永不改**
  （账套锁按它们算，`push.native.contracts`）；只有文件号、网络路径、显示用的属性跟着最新上报变。
- 可达 `Cowork Express Reach`：哪台电脑（不透明的设备编号）够得到哪份登记、用它本机的哪种写法、能不能写，
  状态 ``ok`` / ``pending_identity``（待认定，指向它在等的那份，不派写入）/ ``stale``（写前文件号对不上，第 3 批）。
- 账套资料 `Cowork Express Account Facts`：按（连接，规范键）存的主档（科目、商品、客户、供应商、部门、存货科目组、
  目录指纹），不含版本号；不按份数淘汰，:data:`FACTS_IDLE` 没读过的才清，被未了结推送记录引用的不清。

认定规则是纯函数 `targets.identity.resolve`；这里只读写本域这三张表。调用方已锁连接行，负责提交；加锁顺序
Connection → Credential → 本模块各行（及目录快照、刷新行）→ Device。没有 RPC、没有外部 IO。

整份上报（:func:`apply_report`）与重核（:func:`reconsider`）的登记 / 可达开头加锁读一次、认定用一份索引、写入攒到最后
批量写（:class:`_Writes`），持连接行锁的时间不随份数成倍涨；零散的单行写（标 ``stale``、记最近写入、改挂电脑、补登记、
账套资料）仍走文档写入。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import frappe
from frappe import _

from pearnly_core.express_rules.push import reuse
from pearnly_core.express_rules.targets import identity as rules
from pearnly_core.express_rules.targets.identity import normalize_express_account_key as identity
from pearnly_core.cc_desktop.wire import report_rules, route_contracts
from pearnly_core.cc_desktop.wire.route_contracts import serves
from pearnly_cowork.targets.projection import MAX_ACCOUNT_SETS
from . import access, model, state
from .member import Member

ACCOUNT_SET, REACH, FACTS = access.POOL_TYPES
OK, PENDING_IDENTITY, STALE = "ok", "pending_identity", "stale"
# 账套资料按「多久没读」清理，不按份数淘汰（12-15 主会话；用户 12-14「不无故设限制」）。原先每条连接只留 20 份、满了淘汰最久没读的
# （10-15 多电脑第 2 批随表定的，没有体积依据）：事务所一条连接一个月用到二三十本账很常见，被淘汰的还在用的账套会退回「从没读过主档」。
# 清掉的代价只是再用到时请电脑重读一次（电脑离线时照常排队，领单时先读回再逐类核，`push.native.service.masters_gate`）；保留的代价只是
# 存储——单份有上报侧的上限（科目 ≤3000、商品 / 客户 / 供应商各 ≤20000，`report_rules`；一份 ≤16MB，:func:`put_facts`），按主键读写，
# 份数多少不影响单次推送。180 天：盖住半年后回头补录上一年度账；更久没读的多半是不再用的旧年度或已删的账套。
FACTS_IDLE = timedelta(days=180)
# 每条连接账套资料合计的体积上限（12-15 主会话定，保护生产数据库与每日异地备份）：2 GB。算式：一本常见中小账（科目 400、客户 1000、供应商 500、
# 商品 1000）存下来约 0.5 MB，500 本约 0.26 GB——上限是它的约 8 倍；一本大账（3000 / 5000 / 3000 / 10000）约 3.7 MB，全是大账也装得下约 540 本
# （估算见 docs/work/2026-12-15-push-dead-ends-评估.md）。超出时按最久没读清理（被未了结推送记录引用的、刚写的不清），每次清理记一条日志；
# 清掉的账套再用到时按「没读过」请电脑读，电脑离线时照常排队。
FACTS_BYTES_PER_CONNECTION = 2 * 1024 ** 3
# 待认定的退出条件（方案 2.4 第 5 条）：够得到那份旧登记的电脑都 7 天没报到（或被移除）就不再等
PENDING_EXIT = timedelta(days=7)
# 池目录里藏起「作废的旧登记」（12-18，:func:`_superseded`）用同一个 7 天：报它的电脑都这么久没报到，旧登记就不再算有人够得到——
# 与待认定退出同一判据，新电脑那份正是在这时另登记出来，两本同名并列就从这一刻起；旧电脑一回来（报到时间刷新）那本照旧列出
SUPERSEDED_AFTER = PENDING_EXIT
# 名单没变的心跳只报「没变」：可达行的报到时间隔一天才补记一次，不为它每分钟写库
TOUCH_EVERY = timedelta(days=1)
# 账套资料里存的键：上报的主档，不含两个版本号（版本属于电脑，不属于账套）
FACT_KEYS = model.REPORTED_KEYS - {"max_payload_version", "companion_version"}
# 资料内容没变时，隔这么久才补记一次读到的时间（主档按期上报，`account_masters` 据此判断要不要再读）
FACTS_TOUCH_EVERY = timedelta(minutes=10)
# 属于某台电脑的写法，不进登记上全池共用的显示属性
_PER_COMPUTER = frozenset(("path", "root", "uid", "share", "writable"))
# 存在登记上、但不进池目录（不发布进目录快照）的属性：CC 桌面版 1.9.1 起每行报的录入标记（GLJNL.DBF 表头的日期 / 记录数，
# 第 3 期 E3），每天随整套重扫变，进目录会让目录天天出新版本；只给两份同期时的重问读（:func:`entered_of`）
ENTRY_KEY = "entry_mark"
_NOT_IN_CATALOG = frozenset((ENTRY_KEY,))
# 登记的文件号（账套的物理身份，哪台电脑报都一样，不是某台的写法）在目录里的键：两台电脑各配一条连接时，公司主档按它把
# 同一本认成一本（`companies.identity.book_id`，A 线 11-12）；没认出文件号的登记没有这一项
BOOK_UID = "book_uid"
_REACH_FIELDS = ("path", "root", "registry_row", "writable", "state", "uid", "share", "content_key", "details_json")

Q_REGISTRATIONS = (f"SELECT name, account_key, root_key, path, root, label, attributes_json, uid, location, content_key, "
                   f"scope_device FROM `tab{ACCOUNT_SET}` WHERE connection=%s ORDER BY creation, name")
Q_REACH = (f"SELECT name, device, account_key, path, root, registry_row, writable, state, uid, share, content_key, "
           f"details_json, seen_at FROM `tab{REACH}` WHERE connection=%s ORDER BY creation, name")
Q_MINE = (f"SELECT account_key, path, state FROM `tab{REACH}` WHERE connection=%s AND device=%s "
          f"AND state<>'pending_identity'")
Q_REACHERS = f"SELECT device, writable FROM `tab{REACH}` WHERE connection=%s AND account_key=%s AND state='ok'"
Q_REACHERS_OF = (f"SELECT account_key, device, writable FROM `tab{REACH}` WHERE connection=%s AND account_key IN %s "
                 f"AND state='ok'")
Q_REGISTRATIONS_OF = (f"SELECT account_key, uid, content_key, last_writer_device, last_written_at FROM `tab{ACCOUNT_SET}` "
                      f"WHERE name IN %s")
Q_REGISTERED = (f"SELECT account_key, label, uid, content_key, attributes_json, last_written_at FROM `tab{ACCOUNT_SET}` "
                f"WHERE connection=%s")
Q_ENTERED_OF = f"SELECT account_key, attributes_json FROM `tab{ACCOUNT_SET}` WHERE name IN %s"
Q_WRITABLE = (f"SELECT account_key, path, root, registry_row FROM `tab{REACH}` WHERE connection=%s AND device=%s "
              f"AND state='ok' AND writable=1")
Q_READABLE = (f"SELECT account_key, path, root, registry_row FROM `tab{REACH}` WHERE connection=%s AND device=%s "
              f"AND state='ok' AND account_key IN %s")
Q_READABLE_KEYS = f"SELECT DISTINCT account_key FROM `tab{REACH}` WHERE connection=%s AND device=%s AND state='ok'"
Q_WRITERS = f"SELECT DISTINCT device FROM `tab{REACH}` WHERE connection=%s AND state='ok' AND writable=1"
Q_ANY_REACH = f"SELECT name FROM `tab{REACH}` WHERE connection=%s LIMIT 1"
Q_DEVICES = f"SELECT DISTINCT device FROM `tab{REACH}` WHERE connection=%s"
Q_PENDING = f"SELECT name FROM `tab{REACH}` WHERE connection=%s AND device=%s AND state='pending_identity' LIMIT 1"
Q_TOUCH = f"UPDATE `tab{REACH}` SET seen_at=%s WHERE connection=%s AND device=%s AND (seen_at IS NULL OR seen_at<%s)"
Q_FACTS = f"SELECT name, account_key, seen_at, body_bytes FROM `tab{FACTS}` WHERE connection=%s ORDER BY seen_at DESC, name"


def _key(prefix, *parts):
    return prefix + model.fingerprint(list(parts))[:40]


def registration_name(connection, account_key):
    return _key("CWAS-", connection, account_key)


def reach_name(connection, device, account_key):
    return _key("CWAR-", connection, device, account_key)


def facts_name(connection, account_key):
    return _key("CWAF-", connection, account_key)


def _rows(query, values, lock=False):
    return frappe.db.sql(query + (" FOR UPDATE" if lock else ""), values, as_dict=True)


def _details(row):
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    return {key: value for key, value in attributes.items() if key not in _PER_COMPUTER}


def _writable(row):
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    return 1 if attributes.get("writable", True) is not False else 0


# ── 读 ─────────────────────────────────────────────────────────────────────────────


def registration(connection, account_key):
    """这份账套的登记（只读）；没登记回 None。"""
    key = identity(account_key)
    if not connection or not key:
        return None
    return frappe.db.get_value(ACCOUNT_SET, registration_name(connection, key),
                               ["account_key", "root_key", "path", "root", "label", "uid", "location", "content_key",
                                "scope_device", "last_writer_device", "last_written_at"], as_dict=True)


def reaches(connection, device, account_key, root=None):
    """这台电脑够得到这份账套、状态正常、能写；给了 ``root`` 还要它与登记的规范根相同（都非空时才比）。"""
    key = identity(account_key)
    if not connection or not device or not key:
        return False
    row = frappe.db.get_value(REACH, reach_name(connection, device, key), ["state", "writable"], as_dict=True)
    if not row or row.state != OK or not row.writable:
        return False
    if root is None:
        return True
    found = registration(connection, key)
    wanted = identity(root)
    return bool(found) and not (found.root_key and wanted and found.root_key != wanted)


def presence(connection):
    """池里各台电脑此刻的情况：``{设备: {"users", "online", "version", "payload_version", "index_pending", "issuers"}}``
    （`companion.credentials.pool_peers`）。电脑与密钥归 Companion，连接域不依赖它：经 ``cowork_pool_presence`` 钩子取，
    没有钩子回空。只读。"""
    for path in frappe.get_hooks("cowork_pool_presence") or []:
        return frappe.get_attr(path)(connection) or {}
    return {}


def owned(peers, actor, *, device=""):
    """池里替这件活干的电脑（ADR-021 第 50–53 条，用户 10-16「谁的活谁的电脑做」）：给了 ``device``（定时任务读文件夹的那台）
    就只有它；否则是 ``actor`` 自己登录过 CC 的电脑（`route_contracts.serves`，没有登录记录的电脑过渡期照旧算）。同事的电脑不算。
    ``peers`` 是 :func:`presence` 的结果，回它的子集。纯函数。"""
    peers = peers or {}
    if device:
        return {device: peers[device]} if device in peers else {}
    return {name: peer for name, peer in peers.items() if serves((peer or {}).get("users"), actor)}


def writable_reach(connection, device):
    """这台电脑够得到、状态正常、能写的账套：``{规范键: 可达行（本机写法 path / root / registry_row）}``。"""
    return {row.account_key: row for row in _rows(Q_WRITABLE, (connection, device))}


def readable_reach(connection, device, account_keys):
    """这台电脑够得到（状态正常，不论能不能写）的这几份账套：``{规范键: 可达行（本机写法 path / root）}``。按需读账套
    （回读、科目历史）领取时据此判断能不能领、交给它哪种写法（ADR-021 第 4 批）。只读。"""
    keys = sorted({identity(key) for key in account_keys or () if identity(key)})
    if not connection or not device or not keys:
        return {}
    return {row.account_key: row for row in _rows(Q_READABLE, (connection, device, tuple(keys)))}


def readable_keys(connection, device):
    """这台电脑够得到（状态正常，不论能不能写）的全部账套的规范键。领取按需请求时据此只扫它读得了的读账套请求，
    别的电脑才够得到的一批不占它的扫描名额（第 4 批审查 L1）。只读。"""
    if not connection or not device:
        return set()
    return {row.account_key for row in _rows(Q_READABLE_KEYS, (connection, device)) if row.account_key}


def writer_devices(connection):
    """够得到池里任一份账套、状态正常、能写的电脑。"""
    return {row.device for row in _rows(Q_WRITERS, (connection,))}


def mark_stale(connection, device, account_key):
    """写前核文件号对不上（1.7.0 回 ``ERR_ACCOUNT_UID_MISMATCH``）：这台电脑对这份账套的可达行标 ``stale``，不再派写入，
    直到它下一次整份上报（调用方同时要它整份重报）。回有没有改。调用方已锁连接行。"""
    key = identity(account_key)
    name = reach_name(connection, device, key) if connection and device and key else ""
    if not name or not frappe.db.get_value(REACH, name, "name", for_update=True):
        return False
    record = frappe.get_doc(REACH, name, for_update=True)
    if record.state != OK:
        return False
    record.state = STALE
    access.write(record)
    return True


def note_written(connection, account_key, device, at):
    """这台电脑刚写成这份账套（回执成功）：记在登记上。旧版 CC 桌面版不报主档索引还没重建的账套，按「最近写过」近似黏住
    （`companion.route_contracts.sticky_holder`）。没登记不编。调用方已锁连接行。"""
    key = identity(account_key)
    name = registration_name(connection, key) if connection and key else ""
    if not name or not device or not frappe.db.get_value(ACCOUNT_SET, name, "name", for_update=True):
        return False
    record = frappe.get_doc(ACCOUNT_SET, name, for_update=True)
    record.update({"last_writer_device": str(device)[:140], "last_written_at": at})
    access.write(record)
    return True


def reachers(connection, account_key, *, writable=False):
    """够得到这份账套（状态正常）的电脑。"""
    rows = _rows(Q_REACHERS, (connection, identity(account_key)))
    return sorted({row.device for row in rows if row.writable or not writable})


def reachers_of(connection, account_keys, *, writable=False):
    """:func:`reachers` 一次取多份：``{规范键: [设备…]}``（每份账套都有键，没人够得到是空表）。写账分派每次领取要看
    好几份账套的排头，一条查询取回，不在锁着连接行时逐份查（第 3 批审查）。"""
    keys = sorted({identity(key) for key in account_keys or () if identity(key)})
    result = {key: set() for key in keys}
    if connection and keys:
        for row in _rows(Q_REACHERS_OF, (connection, tuple(keys))):
            if row.writable or not writable:
                result.setdefault(row.account_key, set()).add(row.device)
    return {key: sorted(devices) for key, devices in result.items()}


def registrations_of(connection, account_keys):
    """:func:`registration` 一次取多份（分派要的几列：文件号、内容键、最近写它的电脑与时刻）：``{规范键: 行}``，没登记的
    不在里面。只读。"""
    keys = sorted({identity(key) for key in account_keys or () if identity(key)})
    if not connection or not keys:
        return {}
    names = tuple(registration_name(connection, key) for key in keys)
    return {row.account_key: row for row in _rows(Q_REGISTRATIONS_OF, (names,))}


def registered_books(connection, listed) -> list:
    """这条连接登记过的账套，连同此刻不在目录里的：``[{key, label, uid, attributes, at}]``（``at``：最近写成的时刻，:func:`note_written`，没写过是
    空）。``listed``：目录里的键。作废的旧登记（:func:`_superseded`，同一本换了新登记）的 ``at`` 不算。只读，给「剩下的那本」判断用
    （`left_over`）。"""
    rows, listed = _rows(Q_REGISTERED, (connection,)) if connection else [], {identity(key) for key in listed or ()}
    hidden = set()
    if any(row.last_written_at and row.account_key not in listed for row in rows):
        hidden = _hidden(rows, _rows(Q_REACH, (connection,)), _utc_now())
    return [{"key": row.account_key, "label": row.label, "uid": row.uid, "attributes": model.parse(row.attributes_json, {}) or {},
             "at": None if row.account_key in hidden else row.last_written_at} for row in rows]


def _utc_now():
    from pearnly_core.cc_desktop.contracts import utc_naive

    return utc_naive(datetime.now(timezone.utc))


def _hidden(rows, reach, now) -> set:
    """:func:`_superseded`，报到时间从可达行里取（同 :func:`listing`）。"""
    seen, live_ok = {}, {}
    for row in reach:
        for found in ((seen,) if row.state == STALE else (seen, live_ok) if row.state == OK else ()):
            if row.seen_at and (row.account_key not in found or row.seen_at > found[row.account_key]):
                found[row.account_key] = row.seen_at
    reached = {row.account_key for row in reach if row.state in (OK, STALE)}
    return _superseded([row for row in rows if row.account_key in reached], seen, live_ok, now)


def entered_of(connection, account_keys):
    """这几份账套登记上最近一次报来的录入标记（CC 桌面版 1.9.1 起账套目录每行的 ``entry_mark``，原样的字符串，调用方自己
    认形状）：``{规范键: 标记}``，没登记、没报过的不在里面。一次主键查询，只读。"""
    keys = sorted({identity(key) for key in account_keys or () if identity(key)})
    if not connection or not keys:
        return {}
    names = tuple(registration_name(connection, key) for key in keys)
    found = {}
    for row in _rows(Q_ENTERED_OF, (names,)):
        value = (model.parse(row.attributes_json, {}) or {}).get(ENTRY_KEY)
        if isinstance(value, str) and value.strip():
            found[row.account_key] = value.strip()[:40]
    return found


def writers(doc, account_key=None, *, peers=None):
    """池里能写（这份 / 任一份）账套的电脑：可达行状态正常、可写（给了账套还要它登记着），这台在 ``peers`` 里（默认
    :func:`presence`：有一把没吊销的密钥、没退役；调用方按人或按电脑先筛过时只在那几台里找，:func:`owned`），
    而且至少一把密钥的签发人此刻仍能用这条连接（:func:`access.usable_by`）。不要求在线（D4）。

    「能不能确认 / 能不能选 Express」（`push.native.service.has_writer`）与池的状态（`companion.pool.state`）都按它，
    不再各算各的（第 3 批审查：签发人被移出使用名单后，一边说没有能写的电脑、另一边照样确认，单子排着没人写）。只读。"""
    key = identity(account_key) if account_key else ""
    if key and not registration(doc.name, key):
        return []
    devices = reachers(doc.name, key, writable=True) if key else writer_devices(doc.name)
    peers = presence(doc.name) if peers is None else peers
    checked = {}

    def valid(issuer):
        if issuer not in checked:
            checked[issuer] = bool(issuer) and access.usable_by(doc, issuer)
        return checked[issuer]

    return [device for device in sorted(devices)
            if device in peers and any(valid(issuer) for issuer in sorted(peers[device].get("issuers") or ()))]


def stand_in_user(doc, users, actor):
    """这台电脑（登录过 CC 的人 ``users``）替 ``actor`` 写时记谁（用户 11-17 定稿，`route_contracts.pick_user`）：不是 ``actor``、
    此刻仍能用这条连接（:func:`access.usable_by`）；没有回空串（这台不替别人写）。"""
    return route_contracts.pick_user(users, lambda user: user != actor and access.usable_by(doc, user))


def stand_ins(doc, account_key, actor, *, peers=None, readable=False):
    """池里能替 ``actor`` 做这件活的别人的电脑：``{设备: 替写的人}``——不是他自己的电脑（:func:`owned`）、够得到这份账套（写账要能写
    :func:`writers`；``readable`` 为真时只要够得到，回读这类只读的）、上面有能替写的登录人（:func:`stand_in_user`）。在不在线都算
    （排队等，谁先上线谁做；他自己的电脑在线时由他自己的做，在领的那一刻判，`route_contracts.decide`）。只读。"""
    peers = presence(doc.name) if peers is None else peers
    key = identity(account_key) if account_key else ""
    mine = owned(peers, actor)
    devices = [device for device in reachers(doc.name, key) if device in peers] if readable and key \
        else writers(doc, key or None, peers=peers)
    found = {}
    for device in devices:
        if device not in mine:
            user = stand_in_user(doc, (peers[device] or {}).get("users"), actor)
            if user:
                found[device] = user
    return found


def _peers(connection) -> dict:
    """:func:`presence` → ``{设备: route_contracts.Peer}``（定钉哪台要用的几项）。"""
    return {name: route_contracts.Peer(users=frozenset((peer or {}).get("users") or ()), online=bool((peer or {}).get("online")),
                                       payload_version=(peer or {}).get("payload_version"), page=(peer or {}).get("page") or "",
                                       cloud=bool((peer or {}).get("cloud")))
            for name, peer in presence(connection).items()}


def _last_used(actor, own) -> str:
    """``own`` 几台里上次给 ``actor`` 写单的那台；没有回空串。"""
    found = frappe.get_all("Cowork Push Record", filters={"written_by_device": ["in", own], "entered_by": actor},
                           pluck="written_by_device", order_by="updated_at desc", limit_page_length=1) if len(own) > 1 else []
    return str((found or [""])[0] or "")


def _origin(actor, peers) -> str:
    from pearnly_core.assistant import attention

    return route_contracts.origin(actor, attention.last_device(actor), peers)


def _operating(writers, peers) -> list:
    """能写的电脑里代录用得上的：代录不做云端 Express 时去掉云端那几台（12-22）。"""
    from pearnly_core.express_operator import contracts as operator_contracts

    if operator_contracts.operable(operator_contracts.LEDGER_CLOUD):
        return list(writers)
    return [name for name in writers if name in peers and not peers[name].cloud]


def _registered_elsewhere(doc, actor) -> bool:
    """``actor`` 在这个工作空间别的连接上登记着电脑（每台电脑各配一条连接时，他的电脑不在这条连接的池里）。"""
    names = frappe.get_all("Cowork ERP Connection", filters={"workspace": doc.workspace, "name": ["!=", doc.name]}, pluck="name",
                           limit_page_length=200)
    return any(route_contracts.registered(actor, _peers(name)) for name in names)


def pin(doc, account_key, actor, *, chosen="", version=1):
    """代录这张单钉哪台电脑（共用 ``route_contracts.pin``，ERP `cc_desktop.jobs.pin` 同一份判定）：``actor`` 自己的电脑（发起的那台 →
    在线的 → 都关着等他上次录单的那台），要能写这份账套（:func:`writers`）；他登记过电脑（不论在哪条连接上）却没有一台能写回 ``None``；
    一台都没登记过回空串（照直写在领单时判）。``chosen``：这个任务已经钉过的。只读。"""
    peers = _peers(doc.name)
    own = route_contracts.registered(actor, peers)
    if not own and _registered_elsewhere(doc, actor):
        return None
    return route_contracts.pin(actor, _operating(writers(doc, account_key), peers), peers, chosen=chosen, version=version,
                               last=_last_used(actor, own), origin=_origin(actor, peers))


def operating_place(places, actor, *, chosen="", version=1):
    """同一本账套有几处（几台电脑各配一条连接）时代录写进哪一处：把几处的电脑合起来按 :func:`pin` 同一份判定定下那台，回它所在的
    （连接, 账套键）；他自己没有电脑能写回 ``None``（调用方照旧挑）。只读。"""
    peers, reach = {}, {}
    for connection, key in places:
        here = _peers(connection)  # loop-query: 同一本账套的几处
        for name in _operating(writers(frappe.get_doc("Cowork ERP Connection", connection), key), here):  # loop-query: 同上
            if name in here and (name not in reach or here[name].online and not peers[name].online):
                reach[name] = (connection, key)
        for name, peer in here.items():
            if name not in peers or peer.online:
                peers[name] = peer
    own = route_contracts.registered(actor, peers)
    if not own:
        return None
    device = route_contracts.pin(actor, reach, peers, chosen=chosen, version=version, last=_last_used(actor, own),
                                 origin=_origin(actor, peers))
    return reach.get(device) if device else None


def any_reach(connection):
    """池里有没有任何一台电脑报过账套名单（没有时还谈不上「目录里没有这份」）。"""
    return bool(_rows(Q_ANY_REACH, (connection,)))


def devices(connection):
    """池里报过账套名单的电脑。"""
    return {row.device for row in _rows(Q_DEVICES, (connection,))}


def local_keys(connection, device):
    """这台电脑的 ``{本机写法（规整）: 规范键}``（状态正常或文件号对不上的；待认定的不算它够得到）。"""
    return {identity(row.path): row.account_key for row in _rows(Q_MINE, (connection, device)) if identity(row.path)}


def local_paths(connection, device):
    """这台电脑的 ``{规范键: 本机写法（原样）}``。"""
    return {row.account_key: row.path for row in _rows(Q_MINE, (connection, device)) if row.path}


def canonical(connection, device, local):
    """电脑报来的本机写法 → 规范键：这台电脑状态正常的可达行里用这个写法的那份；没有就回空串（待认定的、文件号对不上的、
    名单里没有的都不算：不把它读到的主档记到别的账套名下，也不按「它选的」把那份账套的读请求交给它）。
    旧版电脑照常有可达行（规范键就是它的路径），不受影响。"""
    key = identity(local)
    if not key:
        return ""
    for row in _rows(Q_MINE, (connection, device)):
        if row.state == OK and identity(row.path) == key:
            return row.account_key
    return ""


def catalog(connection, *, lock=False, now=None):
    """池目录 = 各台电脑可达行的并集（方案 2.3 第 3 条）：每份登记一行，属性取登记里的规范写法，
    ``writable`` 取任一台够得到它、状态正常且可写。待认定的可达行不进目录，作废的旧登记（:func:`_superseded`）也不进。
    最多 ``MAX_ACCOUNT_SETS`` 行（:func:`listing`）。"""
    return listing(connection, lock=lock, now=now)[0]


def _superseded(rows, seen, live_ok, now):
    """作废的旧登记（12-18，「同名两本」）：报它的电脑全部 :data:`SUPERSEDED_AFTER` 没报到，且同一连接里另有一份内容键相同、
    有 7 天内报到、状态正常的电脑够得到的登记。典型：1.7 前的旧版 CC 登记的（没有文件号），新电脑报的同一份等满 7 天另登记一本，
    旧电脑没从团队删掉。只藏不删，认定规则不动；没有内容键的、或一家只有这一本的都不藏。``seen`` / ``live_ok``：``{规范键: 最近报到}``。"""
    since = now - SUPERSEDED_AFTER
    alive = {row.content_key for row in rows
             if row.content_key and live_ok.get(row.account_key) and live_ok[row.account_key] >= since}
    hidden = set()
    for row in rows:
        last = seen.get(row.account_key)
        if row.content_key in alive and not (last and last >= since) \
                and any(other.account_key != row.account_key and other.content_key == row.content_key
                        and live_ok.get(other.account_key) and live_ok[other.account_key] >= since for other in rows):
            hidden.add(row.account_key)
    return hidden


def listing(connection, *, lock=False, now=None):
    """:func:`catalog` 与截掉了几份：各台电脑的名单各自不超过上限，并集可能超过；超过时按确定的顺序（可写的、有网络路径的
    在前，再按规范键）留前 ``MAX_ACCOUNT_SETS`` 份，不让目录发布失败（那会让整个心跳回滚，这台电脑一直显示离线）。
    ``now``：判「作废的旧登记」用的时刻（UTC，不带时区；默认此刻）。"""
    from pearnly_core.cc_desktop.contracts import utc_naive

    now = utc_naive(now) or utc_naive(datetime.now(timezone.utc))  # 同一处归一（UTC、不带时区，同库里的报到时间）
    reach = _rows(Q_REACH, (connection,), lock)
    listed, writable, seen, live_ok = set(), {}, {}, {}
    for row in reach:
        if row.state in (OK, STALE):
            listed.add(row.account_key)
            writable[row.account_key] = writable.get(row.account_key) or bool(row.state == OK and row.writable)
            if row.seen_at and (row.account_key not in seen or row.seen_at > seen[row.account_key]):
                seen[row.account_key] = row.seen_at
            if row.state == OK and row.seen_at and (row.account_key not in live_ok
                                                    or row.seen_at > live_ok[row.account_key]):
                live_ok[row.account_key] = row.seen_at
    rows = [row for row in _rows(Q_REGISTRATIONS, (connection,), lock) if row.account_key in listed]
    hidden = _superseded(rows, seen, live_ok, now)
    rows = [row for row in rows if row.account_key not in hidden]
    if len(rows) > MAX_ACCOUNT_SETS:
        rows.sort(key=lambda row: (not writable[row.account_key], not row.location, row.account_key))
    result = []
    for row in rows[:MAX_ACCOUNT_SETS]:
        attributes = {**(model.parse(row.attributes_json, {}) or {}), "path": row.path or row.account_key,
                      "root": row.root or row.root_key, "writable": bool(writable[row.account_key]),
                      BOOK_UID: row.uid}
        result.append({"source_id": row.account_key, "label": row.label or row.account_key,
                       "attributes": {key: value for key, value in attributes.items()
                                      if value not in (None, "") and key not in _NOT_IN_CATALOG}})
    return result, max(0, len(rows) - MAX_ACCOUNT_SETS)


def union_observation(connection, observed_at, *, lock=True):
    """并集目录作为端点观测发布（`snapshots.publish`）；采集者不带版本号，各台电脑轮流上报时内容相同就不出新版本。
    回 ``(观测, 截掉了几份)``。"""
    rows, dropped = listing(connection, lock=lock, now=observed_at)
    return ({"adapter": "express", "observed_at": observed_at, "collector": {"kind": "companion"},
             "account_sets": rows, "masters": {}, "form_schema": {"fields": []}, "capabilities": {"actions": []}},
            dropped)


# ── 认定与可达 ───────────────────────────────────────────────────────────────────────

# 一轮整份上报 / 重核攒下的写入（:class:`_Writes`），一条语句最多带这么多行
_CHUNK = 200
# 新行的标准列（与 Frappe 文档插入相同：名称、建 / 改的人与时刻、docstatus、idx）
_STANDARD = ("name", "owner", "modified_by", "creation", "modified", "docstatus", "idx")


class _Writes:
    """一轮整份上报（:func:`apply_report`）或重核（:func:`reconsider`）要落库的登记与可达行，攒到最后一次写：新行批量插入，
    改了的行只写变了的列、同一组列一条语句，删掉的一条语句。

    原来逐行走 Frappe 文档 ``insert`` / ``get_doc`` + ``save``：679 份首次整份上报约 1400 次文档写入，每次还清一次文档缓存，
    连同逐份扫的认定，10-20 测试机整份约 2 秒、生产 9–10 秒，全程持着连接行锁，同一连接上别的电脑的领取一起被挡住
    （CC 教程问题第 10 条，计时见 ``docs/work/2026-10-20-account-set-report-batch.md``）。

    这两张表只经本模块写（`access.write` 的守卫是挡别的入口的）；文档控制器在写入时做的事这里照样做：名称取 ``record_key``、
    唯一列空值存 NULL、文字超长报错不截断、规范键与规范根的不变量（:func:`_refresh_registration` 只从空补根，同
    ``CoworkExpressAccountSet.validate``）。插入的行一行一个创建时刻（相差 1 微秒），``ORDER BY creation, name`` 仍是上报
    顺序，与逐行插入一样。仍在调用方（已锁连接行）的事务里，由调用方提交。"""

    def __init__(self, existing_reach=()):
        self._existing = set(existing_reach)
        self._inserts = {ACCOUNT_SET: {}, REACH: {}}
        self._updates = {ACCOUNT_SET: {}, REACH: {}}
        self._deleted = set()

    def insert(self, doctype, values):
        self._inserts[doctype][values["record_key"]] = dict(values)

    def update(self, doctype, name, values):
        if not values:
            return
        if name in self._inserts[doctype]:
            self._inserts[doctype][name].update(values)
        else:
            self._updates[doctype].setdefault(name, {}).update(values)

    def delete_reach(self, name):
        self._inserts[REACH].pop(name, None)
        self._updates[REACH].pop(name, None)
        if name in self._existing:
            self._deleted.add(name)

    def flush(self):
        """删 → 登记（改、插）→ 可达（改、插）。删在前：重核时同一个名字可能先删掉等着的那行、再插认定后的那行。"""
        from frappe.utils import now_datetime

        names = sorted(self._deleted)
        for start in range(0, len(names), _CHUNK):
            frappe.db.delete(REACH, {"name": ("in", names[start:start + _CHUNK])})
        stamp, user = now_datetime(), frappe.session.user
        for doctype in (ACCOUNT_SET, REACH):
            _update_rows(doctype, self._updates[doctype], stamp, user)
            _insert_rows(doctype, list(self._inserts[doctype].values()), stamp, user)
        self.__init__()


def _valid(meta, values):
    """与 Frappe 文档写入同一口径（16.33 ``BaseDocument.get_valid_dict`` / ``_validate_length``）：唯一列的空值存 NULL
    （这两张表只有 ``record_key`` 唯一，从不为空），整数列空值存 0，文字超长报错（不悄悄截断）。"""
    found = {}
    for field, value in values.items():
        df = meta.get_field(field)
        if df is None:
            frappe.throw(_("connection.snapshot_too_large"))  # 只写表上有的列：列名只来自本模块，不来自上报
        if df.unique and (value is None or str(value).strip() == ""):
            value = None
        elif df.fieldtype in ("Int", "Check") and value is None:
            value = 0
        elif df.fieldtype == "Data" and isinstance(value, str) and len(value) > (int(df.length or 0) or 140):
            frappe.throw(_("connection.snapshot_too_large"))
        found[field] = value
    return found


def _insert_rows(doctype, rows, stamp, user):
    """多行 ``INSERT … VALUES (…), (…)``（参数化）。不用 ``frappe.db.bulk_insert``：它逐值拼查询构造器，1358 行在测试机
    要约 0.35 秒纯 Python，比写库本身还慢。"""
    if not rows:
        return
    meta = frappe.get_meta(doctype)
    rows = [_valid(meta, row) for row in rows]
    fields = sorted({field for row in rows for field in row})
    columns = ", ".join(f"`{column}`" for column in (*_STANDARD, *fields))
    holder = "(" + ", ".join(["%s"] * (len(_STANDARD) + len(fields))) + ")"
    for start in range(0, len(rows), _CHUNK):
        chunk, params = rows[start:start + _CHUNK], []
        for offset, row in enumerate(chunk, start):
            at = stamp + timedelta(microseconds=offset)
            params += [row["record_key"], user, user, at, at, 0, 0, *(row.get(field) for field in fields)]
        frappe.db.sql(f"INSERT INTO `tab{doctype}` ({columns}) VALUES " + ", ".join([holder] * len(chunk)), params)


def _update_rows(doctype, updates, stamp, user):
    """按列分组：同一组列的行一条 ``UPDATE … SET 列 = CASE name WHEN … END … WHERE name IN …``（参数化）。"""
    if not updates:
        return
    meta = frappe.get_meta(doctype)
    groups = {}
    for name, values in updates.items():
        values = _valid(meta, values)
        groups.setdefault(tuple(sorted(values)), []).append((name, values))
    for columns, rows in groups.items():
        for start in range(0, len(rows), _CHUNK):
            chunk = rows[start:start + _CHUNK]
            cases = ", ".join(f"`{column}`=CASE name" + " WHEN %s THEN %s" * len(chunk) + " END" for column in columns)
            params = [part for column in columns for name, values in chunk for part in (name, values[column])]
            frappe.db.sql(f"UPDATE `tab{doctype}` SET {cases}, `modified`=%s, `modified_by`=%s WHERE name IN %s",
                          (*params, stamp, user, tuple(name for name, _values in chunk)))


def _registered_one(row, reach_rows, device, now):
    """一份登记（登记行）在电脑 ``device`` 眼里的样子（`targets.identity.Registered`）；``reach_rows``：这份登记的可达行。"""
    holders, others, live, uids = set(), False, False, set()
    for item in reach_rows:
        if item.state == PENDING_IDENTITY:
            continue
        holders.add(item.device)
        if item.device == device:
            continue
        others = True
        if item.seen_at and item.seen_at >= now - PENDING_EXIT:
            live = True
            if item.uid:
                uids.add(item.uid)
    return rules.Registered(row.account_key, row.root_key or "", row.uid or "", row.location or "",
                            row.content_key or "", others, live, row.scope_device or "",
                            bool(row.scope_device and row.scope_device != device and row.scope_device in holders),
                            frozenset(uids))


def _grouped(reach):
    found = {}
    for row in reach:
        found.setdefault(row.account_key, []).append(row)
    return found


def _registry(registrations, grouped, device, now, aliases, normalized=None):
    """电脑 ``device`` 认定用的登记索引（`targets.identity.Registry`，按登记顺序），整份名单的各行共用。"""
    return rules.Registry((_registered_one(row, grouped.get(row.account_key, ()), device, now) for row in registrations),
                          aliases=aliases, normalized=normalized)


def _own(reach, device):
    return {identity(row.path): row.account_key for row in reach
            if row.device == device and row.state != PENDING_IDENTITY and row.path}


def _root_for(row, member):
    """登记缺规范根时（补丁按推送记录 / 定时任务补的、没有可达行的键）由第一台够得到它的电脑补上；有了就永不改。"""
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    root = attributes.get("root")
    if member.legacy:
        return identity(root)
    location = rules.normalize_location(attributes.get("share"), aliases=member.aliases, own_host=member.host)
    if location:
        return rules.network_root(attributes.get("path") or row.get("source_id"), location, root, member.host,
                                  member.aliases)
    return rules.host_qualified(root, member.host)


def _register(doc, decision, row, member, now, writes):
    """新登记一份（攒进 ``writes``）；回登记行（`Q_REGISTRATIONS` 那几列），本轮后面的行接着用。"""
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    legacy_spelling = decision.rule == 4
    values = {
        "record_key": registration_name(doc.name, decision.account_key),
        "workspace": doc.workspace, "connection": doc.name, "account_key": decision.account_key,
        "root_key": decision.root_key,
        # 显示用的写法：旧版报的路径原样（今天的目录就是这样），新登记的用规范键本身
        "path": str(attributes.get("path") or decision.account_key)[:500] if legacy_spelling else decision.account_key,
        "root": str(attributes.get("root") or "")[:500] if legacy_spelling else decision.root_key,
        "label": str(row.get("label") or "")[:500], "attributes_json": model.dumps(_details(row)),
        "uid": decision.uid, "location": decision.location, "content_key": decision.content_key,
        "scope_device": member.device if decision.local else "", "registered_at": now}
    writes.insert(ACCOUNT_SET, values)
    return frappe._dict(values, name=values["record_key"])


def _refresh_registration(current, decision, row, member, writes, protected=None):
    """认上了：只更新文件号、内容键与显示属性；网络路径只在原来为空时补（同一处换种共享写法不来回改）；规范键永不改，
    规范根只在原来为空、且没有未了结的推送记录引用这份账套时补（``protected()``：那些推送冻结的是空根，账套锁按它算，
    补上了新单就换了一把锁）。只属于一台已经够不到它的电脑（被移除、换了配对码）的本机登记，归这台。

    ``current`` 是本轮开头加锁读到的登记行（或本轮刚登记的），只写变了的列（攒进 ``writes``），并就地改它。"""
    values = {"label": str(row.get("label") or current.label or "")[:500],
              "attributes_json": model.dumps({**(model.parse(current.attributes_json, {}) or {}), **_details(row)}),
              "content_key": decision.content_key or current.content_key}
    if decision.uid:
        values["uid"] = decision.uid
    if decision.location and not current.location:
        values["location"] = decision.location
    if current.scope_device and current.scope_device != member.device and not decision.location:
        values["scope_device"] = member.device  # resolve 不会把仍属于另一台的本机登记认给它（``foreign``）
    if not current.root_key and identity(current.account_key) not in _held(protected):
        root = _root_for(row, member)
        if root:
            values["root_key"] = root
            values["root"] = str((row.get("attributes") or {}).get("root") or root)[:500] if member.legacy else root
    changed = {key: value for key, value in values.items() if (current.get(key) or "") != (value or "")}
    if changed:
        if changed.get("root_key") is not None and current.root_key:
            access.deny()  # 规范根登记后永不改（同 ``CoworkExpressAccountSet.validate``）
        writes.update(ACCOUNT_SET, current.name, changed)
        current.update(changed)
    return bool({"uid", "location", "root_key"} & set(changed))


def _held(protected):
    return {identity(value) for value in (protected() if callable(protected) else protected or ())}


def _reach_values(decision, row):
    attributes = row.get("attributes") if isinstance(row.get("attributes"), dict) else {}
    try:
        registry_row = max(0, int(attributes.get("row") or 0))
    except (TypeError, ValueError):
        registry_row = 0
    pending = decision.kind == rules.PENDING
    return {"path": str(attributes.get("path") or row.get("source_id") or "")[:500],
            "root": str(attributes.get("root") or "")[:500], "registry_row": registry_row,
            "writable": _writable(row), "state": PENDING_IDENTITY if pending else OK,
            "uid": rules.clean_uid(attributes.get("uid")), "share": str(attributes.get("share") or "")[:500],
            "content_key": decision.content_key,
            # 待认定的行留着当初报的显示属性：认定后（可能是新登记）不用等下一次整份上报
            "details_json": model.dumps({"label": row.get("label") or "", "attributes": _details(row)})
            if pending else ""}


def _same(record, values):
    return all((record.get(key) if record.get(key) is not None else "") == (value if value is not None else "")
               for key, value in values.items())


def _save_reach(doc, device, key, values, current, now, writes):
    """写一行可达（攒进 ``writes``）；内容没变只在报到时间旧了一天以上时补记。回（目录要不要重发，这行此刻的样子）。"""
    if current is None:
        row = {"record_key": reach_name(doc.name, device, key), "workspace": doc.workspace, "connection": doc.name,
               "device": device, "account_key": key, "seen_at": now, **values}
        writes.insert(REACH, row)
        return True, frappe._dict(row, name=row["record_key"])
    if _same(current, values) and current.seen_at and current.seen_at >= now - TOUCH_EVERY:
        return False, current
    changed = not _same(current, values)
    update = {**{field: value for field, value in values.items() if not _same(current, {field: value})},
              "seen_at": now}
    writes.update(REACH, current.name, update)
    current.update(update)
    return changed, current


def apply_report(doc, member, rows, now, *, protected=None):
    """这台电脑整份上报的账套名单（投影行）：逐行认定（`targets.identity.resolve`），新登记、补文件号 / 网络路径，
    再整份替换这台电脑的可达行（名单里没有的删掉；报了空名单只清它自己的，不动别的电脑）。

    登记与可达开头加锁读一次，认定用一份索引（`targets.identity.Registry`，各行共用），写入攒到最后一次写
    （:class:`_Writes`）：内容没变的行一条都不写。持连接行锁的时间不再随份数成倍涨（CC 教程问题第 10 条）。

    回 ``(目录要不要重发, 有没有登记补上了身份)``；后者为真时别的电脑待认定的行要重核（:func:`reconsider`）。
    ``protected()``：被未了结推送记录引用的账套键（它们的空规范根不补）。"""
    registrations = _rows(Q_REGISTRATIONS, (doc.name,), True)
    reach = _rows(Q_REACH, (doc.name,), True)
    writes = _Writes(row.name for row in reach)
    current = {row.account_key: row for row in registrations}
    mine = {row.account_key: row for row in reach if row.device == member.device}
    own = _own(reach, member.device)
    registry = _registry(registrations, _grouped(reach), member.device, now, member.aliases)
    taken, changed, identified = {}, False, False
    for row in rows or []:
        decision = rules.resolve(row, registered=registry, own_reach=own, legacy=member.legacy, host=member.host,
                                 aliases=member.aliases)
        if decision.account_key in taken:
            continue  # 同一份账套在名单里出现两次（两种写法）：只记第一行
        if decision.kind == rules.NEW:
            current[decision.account_key] = _register(doc, decision, row, member, now, writes)
            registry.put(rules.Registered(decision.account_key, decision.root_key, decision.uid, decision.location,
                                          decision.content_key, scope_device=member.device if decision.local else ""))
            changed = identified = True
        elif decision.kind == rules.MATCH:
            if _refresh_registration(current[decision.account_key], decision, row, member, writes, protected):
                identified = True
                item = registry.get(decision.account_key)
                registry.put(item._replace(uid=decision.uid or item.uid, location=item.location or decision.location))
        taken[decision.account_key] = (decision, row)
    for key, (decision, row) in taken.items():
        changed = _save_reach(doc, member.device, key, _reach_values(decision, row), mine.pop(key, None), now,
                              writes)[0] or changed
    for row in mine.values():
        writes.delete_reach(row.name)
        changed = True
    writes.flush()
    return changed, identified


def _pending_row(row):
    """把一行待认定的可达行还原成当初上报的投影行（位置、文件号、网络路径在可达行上，显示属性在 ``details_json``）。"""
    details = model.parse(row.details_json, {}) or {}
    attributes = {**(details.get("attributes") or {}), "path": row.path, "root": row.root, "uid": row.uid,
                  "share": row.share, "row": row.registry_row, "writable": bool(row.writable)}
    return {"source_id": identity(row.path), "label": details.get("label") or "", "attributes": attributes}


def has_pending(connection, device):
    return bool(_rows(Q_PENDING, (connection, device)))


def reconsider(doc, member, now, *, others=False, protected=None):
    """重核待认定的可达行：这台电脑自己的（每次心跳，含 7 天退出条件）整条规则重跑；``others`` 时也看别的电脑的，
    但只认文件号 / 网络路径认上的（第 1、2 条），其余留给它们自己下次报到时重核（新登记要用它们的主机名）。
    回目录要不要重发。

    登记与可达开头加锁读一次，之后在内存里跟着改（不再每认上一行就整表重读）；每台电脑的认定索引建一次，认上一行只换
    那一份登记；写入攒到最后一次写（:class:`_Writes`）。"""
    registrations = _rows(Q_REGISTRATIONS, (doc.name,), True)
    reach = _rows(Q_REACH, (doc.name,), True)
    waiting = [row for row in reach if row.state == PENDING_IDENTITY and (row.device == member.device or others)]
    if not waiting:
        return False
    writes = _Writes(row.name for row in reach)
    current = {row.account_key: row for row in registrations}
    # 可达行在内存里跟着改：``by_name`` 保持 ``ORDER BY creation, name`` 的顺序（新行排在最后，同重读）
    grouped, by_name = _grouped(reach), {row.name: row for row in reach}
    normalized, registries, owns = {}, {}, {}
    changed = False
    for row in waiting:
        if row.state != PENDING_IDENTITY or row.name not in by_name:
            continue  # 本轮前面已把它认上（同一台电脑同一份账套那一行）
        device = row.device
        mine = device == member.device
        if device not in registries:
            registries[device] = _registry(registrations, grouped, device, now, member.aliases, normalized)
        if device not in owns:
            owns[device] = _own(by_name.values(), device)
        projected = _pending_row(row)
        decision = rules.resolve(projected, registered=registries[device], own_reach=owns[device],
                                 legacy=mine and member.legacy, host=member.host if mine else "",
                                 aliases=member.aliases)
        if decision.kind == rules.PENDING or (not mine and decision.rule not in (1, 2)):
            continue
        key = decision.account_key
        if decision.kind == rules.NEW:
            current[key] = _register(doc, decision, projected, member, now, writes)
            registrations.append(current[key])
        else:
            _refresh_registration(current[key], decision, projected, member, writes, protected)
        writes.delete_reach(row.name)
        by_name.pop(row.name)
        grouped[row.account_key].remove(row)
        existing = by_name.get(reach_name(doc.name, device, key))
        before = (existing.path, existing.state) if existing is not None else None
        _, saved = _save_reach(doc, device, key, _reach_values(decision, projected), existing, now, writes)
        if existing is None:
            by_name[saved.name] = saved
            grouped.setdefault(key, []).append(saved)
        changed = True
        # 变的只有这一份登记与这台电脑的这一行：各台电脑的认定索引只换这一份；这台电脑的本机写法表，新行排在最后
        # （同整表重算时后面的覆盖前面的）直接补上，改了原有一行的写法或状态才整表重算
        for other, registry in registries.items():
            registry.put(_registered_one(current[key], grouped.get(key, ()), other, now))
        if before is None and device in owns and saved.path:
            owns[device][identity(saved.path)] = key
        elif before is not None and before != (saved.path, saved.state):
            owns.pop(device, None)
    writes.flush()
    return changed


def touch(connection, device, now):
    """名单没变的心跳：可达行的报到时间隔一天补记一次（待认定的退出条件按它算）。不改内容，目录不重发。"""
    frappe.db.sql(Q_TOUCH, (now, connection, device, now - TOUCH_EVERY))


def device_connections(device):
    """这台电脑在哪几条连接上有可达行（不加锁）：移除电脑前按它们逐条锁连接行（`companion.credentials.remove_device`）。"""
    if not device:
        return []
    return sorted({row[0] for row in frappe.db.sql(f"SELECT DISTINCT connection FROM `tab{REACH}` WHERE device=%s",
                                                   (device,)) if row[0]})


# 账本来源（云端 Express 第二阶段 4.8）：报这条连接各账套的电脑是不是云端那份（电脑行的 link_kind）
DEVICE_TABLE = "Cowork CC Desktop Device"
Q_REACH_KINDS = (f"SELECT r.account_key, COALESCE(d.link_kind, '') FROM `tab{REACH}` r "
                 f"LEFT JOIN `tab{DEVICE_TABLE}` d ON d.name = r.device WHERE r.connection=%s AND r.state='ok'")


def sources(connection):
    """这条连接上每份账套的来源 ``{账套键: "cloud" | "local"}``（``link_contracts.source_of``：报它的电脑全是云端那份才算云端）。
    只读、不加锁；一条连接一次查询。"""
    from pearnly_core.cc_desktop.wire import link_contracts

    kinds = {}
    for key, kind in frappe.db.sql(Q_REACH_KINDS, (connection,)) if connection else ():
        kinds.setdefault(identity(key) or key, []).append(kind)
    return {key: link_contracts.source_of(found) for key, found in kinds.items()}


def reporting(devices):
    """其中在池里有可达行（报过账本）的电脑（不加锁、只读）：「电脑」列表判死记录用。"""
    names = tuple(name for name in dict.fromkeys(devices or ()) if name)
    if not names:
        return set()
    return {row[0] for row in frappe.db.sql(f"SELECT DISTINCT device FROM `tab{REACH}` WHERE device IN %s", (names,))}


def forget_device(device, *, connection=None):
    """电脑被移除 / 退役（``connection`` 给了：它在这条连接上一把有效密钥都不剩）：删它的可达行（登记留着，别的电脑或
    历史还在用），读请求的分派、待认定的等待与下次发布的目录都不再算它够得到。"""
    if device:
        frappe.db.delete(REACH, {"device": device, **({"connection": connection} if connection else {})})


def move_device(connection, old, new):
    """一把迁移来的旧槽位密钥改挂到另一台电脑（`companion.devices.hello`：同一台电脑的另一个成员先认领过）：旧电脑在
    这条连接上的可达行、只属于它的本机登记，转给那台，再由调用方让旧电脑退役。否则那台第一次整份上报时没有可达行可认
    （第 3 条），旧电脑的行又已删掉（第 5 条不等），同一份账套会被登记出第二个规范键。调用方已锁连接与密钥，电脑行
    还没锁（加锁顺序）。回转了几行可达。"""
    if not connection or not old or not new or old == new:
        return 0
    reach = _rows(Q_REACH, (connection,), True)
    theirs = {row.account_key: row for row in reach if row.device == new}
    moved = 0
    for row in reach:
        if row.device != old:
            continue
        record = frappe.get_doc(REACH, row.name, for_update=True)
        values = {field: record.get(field) for field in _REACH_FIELDS}
        frappe.db.delete(REACH, {"name": ("in", [row.name])})
        current = theirs.get(row.account_key)
        if current is not None and current.state == PENDING_IDENTITY and row.state != PENDING_IDENTITY:
            frappe.db.delete(REACH, {"name": ("in", [current.name])})  # 那台在等的正是旧电脑这份：就是它
            current = None
        if current is None:  # 那台自己也够到这份（状态正常）：留那台自己的写法
            access.write(frappe.get_doc({"doctype": REACH, "record_key": reach_name(connection, new, row.account_key),
                                         "workspace": record.workspace, "connection": connection, "device": new,
                                         "account_key": row.account_key, "seen_at": record.seen_at, **values}))
        moved += 1
    for row in _rows(Q_REGISTRATIONS, (connection,), True):
        if row.scope_device == old:
            record = frappe.get_doc(ACCOUNT_SET, row.name, for_update=True)
            record.scope_device = new
            access.write(record)
    return moved


# ── 账套资料 ─────────────────────────────────────────────────────────────────────────


def facts(connection, account_key):
    """这份账套最近一次读到的主档（`FACT_KEYS` 里有的），附 ``_routine`` / ``_seen_at`` / ``_device``；没读过回 None。"""
    key = identity(account_key)
    if not connection or not key:
        return None
    # 一批单一起判定时（`express_rules.push.reuse`）同一份账套只读、只解析一次，各张共用、只读不改
    return reuse.once(("facts", connection, key), lambda: _facts(connection, key))


def _facts(connection, key):
    row = frappe.db.get_value(FACTS, facts_name(connection, key), ["body", "routine", "seen_at", "source_device"],
                              as_dict=True)
    if not row:
        return None
    body = model.parse(row.body, {}) or {}
    return {**{k: v for k, v in body.items() if k in FACT_KEYS}, "_routine": bool(row.routine),
            "_catalog_version": str((body.get(NOTES) or {}).get(CATALOG_VERSION) or ""),
            "_seen_at": row.seen_at, "_device": row.source_device or ""}


def masters(found):
    """:func:`facts` 去掉附注，只剩主档。"""
    return {key: value for key, value in (found or {}).items() if key in FACT_KEYS}


def put_facts(doc, account_key, values, *, device, routine, now, protected=None):
    """记下这份账套刚读到的主档（与已存的合并：这次没带的键保留上次的）。内容没变只隔一阵补记读到的时间。
    新建一份时顺带清掉这条连接上 :data:`FACTS_IDLE` 没读过的（:func:`retain`），被未了结推送记录引用的（``protected()``）不清。"""
    key = identity(account_key)
    values = {k: v for k, v in (values or {}).items() if k in FACT_KEYS}
    if not key or not values:
        return False
    name = facts_name(doc.name, key)
    if frappe.db.get_value(FACTS, name, "name", for_update=True):
        record = frappe.get_doc(FACTS, name, for_update=True)
        body = {**(model.parse(record.body, {}) or {}), **values}
        encoded = model.dumps(body)
        if (encoded == record.body and bool(record.routine) == bool(routine) and record.seen_at
                and record.seen_at >= now - FACTS_TOUCH_EVERY):
            return False
        grown = len(encoded.encode()) > len((record.body or "").encode())
        record.update({"body": encoded, "body_bytes": len(encoded.encode()), "routine": 1 if routine else 0,
                       "source_device": device, "seen_at": now})
        access.write(record)
        if grown:
            retain(doc.name, protected=protected, keep=key, now=now)   # 这一份变大了：合计可能过了体积上限
        return True
    body = model.dumps(values)
    if len(body.encode()) > model.FACTS_MAX_BYTES:
        frappe.throw(_("connection.snapshot_too_large"))
    access.write(frappe.get_doc({"doctype": FACTS, "record_key": name, "workspace": doc.workspace,
                                 "connection": doc.name, "account_key": key, "body": body, "body_bytes": len(body.encode()),
                                 "routine": 1 if routine else 0, "source_device": device, "seen_at": now}))
    retain(doc.name, protected=protected, keep=key, now=now)
    # 多了一份在用的账套（也可能淘汰了一份）：电脑要盯的名单下一拍就重算（12-15 账套盯守，`ledger_watch`）
    from . import ledger_watch

    ledger_watch.forget(doc.name)
    return True


# 账套资料上的附注（不是上报的主档、不进 `facts` 的结果）：LINE 跳过部门步的基准指纹（12-15，`connections.batch_fields`）
NOTES = "_notes"
CATALOG_VERSION = "catalog_version"   # 附注：物料目录是哪一版 CC 桌面版报的（12-29 D-235，`refresh.full_catalog`）；没记的是更早报的
CATALOG_PARTIAL = "partial:"          # 上面那一条的值以它开头：新版读过、但物料或单位表没读到，判不了单位


def fact_note(connection, account_key, key):
    """这份账套资料上记的一条附注（没有资料或没记过回空串）。只读。"""
    return str(fact_notes(connection, account_key).get(key) or "")


def fact_notes(connection, account_key) -> dict:
    """这份账套资料上记的全部附注（没有回空）。只读。"""
    row = frappe.db.get_value(FACTS, facts_name(connection, identity(account_key)), "body")
    return dict(((model.parse(row, {}) if row else {}) or {}).get(NOTES) or {})


def set_fact_note(connection, account_key, key, value) -> bool:
    """在这份账套资料上记一条附注（:func:`set_fact_notes`）。"""
    return set_fact_notes(connection, account_key, {key: value})


def set_fact_notes(connection, account_key, values) -> bool:
    """在这份账套资料上记几条附注（资料淘汰时随之没了；空值 = 去掉这条）；没有资料不记。上报合并照旧保留它们（`put_facts` 与已存的
    合并）。"""
    name = facts_name(connection, identity(account_key))
    if not frappe.db.get_value(FACTS, name, "name", for_update=True):
        return False
    record = frappe.get_doc(FACTS, name, for_update=True)
    body = model.parse(record.body, {}) or {}
    notes = dict(body.get(NOTES) or {})
    wanted = {**notes, **{key: str(value or "")[:100] for key, value in values.items()}}
    wanted = {key: value for key, value in wanted.items() if value}
    if wanted == notes:
        return False
    record.body = model.dumps({**body, NOTES: wanted})
    access.write(record)
    return True


def retain(connection, *, protected=None, keep=None, now=None):
    """清这条连接的账套资料（不按份数）：:data:`FACTS_IDLE` 没读过的清掉；合计仍超过 :data:`FACTS_BYTES_PER_CONNECTION` 时再按最久没读清，
    直到不超，并记一条日志（连接、清掉几本、合计多少）。被未了结推送记录引用的、刚写的（``keep``）都不清。清掉的账套再用到时按「没读过」
    请电脑读（`account_masters.view`）。在新建一份、或一份变大时调（不另起定时任务）。回清掉的资料名。"""
    rows = _rows(Q_FACTS, (connection,), True)
    cutoff = (now or frappe.utils.now_datetime()) - FACTS_IDLE
    total = sum(int(row.body_bytes or 0) for row in rows)
    idle = [row for row in rows if row.seen_at and row.seen_at < cutoff and row.account_key != keep]
    if not idle and total <= FACTS_BYTES_PER_CONNECTION:
        return []
    held = {identity(value) for value in (protected() if callable(protected) else protected or ())} | {keep}
    gone = [row for row in idle if row.account_key not in held]
    total -= sum(int(row.body_bytes or 0) for row in gone)
    cleared = {row.name for row in gone}
    trimmed = []
    if total > FACTS_BYTES_PER_CONNECTION:
        for row in reversed(rows):   # 最久没读的在后
            if total <= FACTS_BYTES_PER_CONNECTION:
                break
            if row.account_key in held or row.name in cleared:
                continue
            trimmed.append(row)
            total -= int(row.body_bytes or 0)
        frappe.log_error(title="Cowork account-set facts over the size limit", message=(
            f"connection={connection} cleared={len(trimmed)} cleared_bytes={sum(int(r.body_bytes or 0) for r in trimmed)} "
            f"remaining_bytes={total} limit={FACTS_BYTES_PER_CONNECTION}"))
    names = [row.name for row in gone + trimmed]
    if names:
        frappe.db.delete(FACTS, {"name": ("in", names)})
        # 淘汰了在用的账套：电脑要盯的名单下一拍重算（12-15 账套盯守；「一份变大」这条路也经这里，拼车 car1 补）
        from . import ledger_watch

        ledger_watch.forget(connection)
    return names


def add_stock_masters(connection, account_key, count, root=None):
    """推送回执说新建了几个存货主档：累加到这份账套资料的目录指纹上（新一次读取仍是权威）。
    登记的规范根与推送时冻结的不同、没有资料或没有指纹时如实回状态，不编。"""
    key = identity(account_key)
    found = registration(connection, key)
    wanted = identity(root)
    if found is None or (found.root_key and wanted and found.root_key != wanted):
        return {"count": count, "state": "target_changed"}
    name = facts_name(connection, key)
    if not frappe.db.get_value(FACTS, name, "name", for_update=True):
        return {"count": count, "state": "unavailable"}
    record = frappe.get_doc(FACTS, name, for_update=True)
    body = model.parse(record.body, {}) or {}
    fingerprint = body.get("catalog_fingerprint")
    before = fingerprint.get("stock_master_count", 0) if isinstance(fingerprint, dict) else None
    if type(before) is not int or before < 0:
        return {"count": count, "state": "unavailable"}
    body["catalog_fingerprint"] = {**fingerprint, "stock_master_count": before + count}
    record.body = model.dumps(body)
    record.body_bytes = len(record.body.encode())
    # 推导出来的资料更新，不是一次新的读取：不改读到的时间与来源
    access.write(record)
    return {"count": count, "state": "applied", "before": before, "after": before + count}


def add_new_masters(connection, account_key, new, root=None):
    """写成回执带回的新建主档行（CC 桌面版 ``meta.new_masters``，12-05，共用层净化）并进这份账套资料的对方档 / 物料目录：同名 / 相似
    判定（`express_rules.push.choices`）不等下一次定时读回就看得到刚建的档。按编码，已有的码不动（读回为准）、只追加没有的，同一份
    回执再来幂等；那张目录没读过（旧版没报供应商、这份账套没有资料）不加，只有几条的目录会被当成整份。下一次读回整张换掉，不重复。
    推导出来的资料更新，不是一次新的读取：不改读到的时间与来源。登记的规范根与推送时冻结的不同如实回状态，不编。"""
    rows = report_rules.sanitize_new_masters(new)
    if not rows:
        return {"state": "not_applicable"}
    key = identity(account_key)
    found = registration(connection, key)
    wanted = identity(root)
    if found is None or (found.root_key and wanted and found.root_key != wanted):
        return {"state": "target_changed"}
    name = facts_name(connection, key)
    if not frappe.db.get_value(FACTS, name, "name", for_update=True):
        return {"state": "unavailable"}
    record = frappe.get_doc(FACTS, name, for_update=True)
    body = model.parse(record.body, {}) or {}
    added = {}
    for side, _keys in report_rules.NEW_MASTER_LISTS:
        merged = report_rules.merge_new_rows(body.get("reported_" + side), rows.get(side) or [])
        if merged:
            added[side] = len(merged) - len(body["reported_" + side])
            body["reported_" + side] = merged
    if not added:
        return {"state": "unchanged"}
    created = body["reported_products"][-added["products"]:] if added.get("products") else ()
    if any(row.get("kind") == "stock" and not row.get("unit") for row in created):
        # 旧版的回执不带新物料的单位：这份目录又判不了单位了，用到时请新版重读（12-29 D-235）
        body[NOTES] = {key: value for key, value in (body.get(NOTES) or {}).items() if key != CATALOG_VERSION}
    record.body = model.dumps(body)
    record.body_bytes = len(record.body.encode())
    access.write(record)
    return {"state": "applied", "added": added}


def add_units(connection, account_key, codes) -> bool:
    """CC 桌面版写单时停在「单位要人选」（``UNIT_CHOICE``，12-22），回执带了这份账套的单位码 ``codes``：这份账套资料还没有单位表
    （旧版心跳目录不报）就记下，人再点推送时单位题才有选项。读回过单位表的不动（读回为准，还带名称）；没有资料、没有码不记。"""
    rows = [{"code": code} for code in dict.fromkeys(str(code or "").strip() for code in codes or ()) if code]
    name = facts_name(connection, identity(account_key))
    if not rows or not frappe.db.get_value(FACTS, name, "name", for_update=True):
        return False
    record = frappe.get_doc(FACTS, name, for_update=True)
    body = model.parse(record.body, {}) or {}
    if body.get("reported_units"):
        return False
    record.body = model.dumps({**body, "reported_units": rows})
    record.body_bytes = len(record.body.encode())
    access.write(record)
    return True


# ── 老客户迁移（补丁 `v0_0_20_express_account_sets`，方案 4.1 第 2–3 步）─────────────────────────


def _legacy_rows(doc, report, config):
    """今天的目录：当前端点快照的账套行，加上报记录里的原始名单、连接配置里的默认账套（快照里没有的才补）。"""
    from .reports import _account_sets

    rows, seen = [], set()

    def add(row):
        key = identity((row.get("attributes") or {}).get("path") or row.get("source_id"))
        if key and key not in seen:
            seen.add(key)
            rows.append(row)

    _, _, head_key = state.scope(None)
    head = state.heads(doc).get(head_key) or {}
    if head.get("snapshot_id"):
        snapshot = frappe.db.get_value(state.SNAPSHOT, head["snapshot_id"], ["connection", "connection_revision", "body"],
                                       as_dict=True)
        if snapshot and snapshot.connection == doc.name and int(snapshot.connection_revision or 0) == int(
                doc.record_revision or 0):
            for row in (model.parse(snapshot.body, {}) or {}).get("account_sets") or []:
                if isinstance(row, dict):
                    add(row)
    for row in _account_sets(report.get("reported_account_sets")):
        add(row)
    selected = str(config.get("account_set") or config.get("account_dir") or "").strip()
    if selected:
        add({"source_id": identity(selected), "label": str(config.get("account_company") or selected)[:500],
             "attributes": {"path": str(config.get("account_dir") or selected), "root": config.get("express_root") or "",
                            "writable": True}})
    return rows


def _legacy_facts(doc, report):
    """今天散在各处的主档 → ``{规范键: (主档, 是不是按期上报的所选账套, 读到的时间)}``：上报记录里记在默认账套名下的
    那份、旧的 ``_account_caches``、各账套目录快照里按账套读回的那份（`collector` 2026-10-13 起存在那里）。"""
    found = {}
    binding = report.get("_preparation_binding") or {}
    expected = {key: value for key, value in binding.items() if key != "online"}
    origins = report.get("_preparation_origins") or {}
    default = identity(binding.get("account_set"))
    if default and binding.get("credential_id") == doc.report_credential:
        values = {key: report[key] for key in FACT_KEYS if key in report and origins.get(key) == expected}
        if values:
            found[default] = (values, True, None)
    for account, cache in (report.get("_account_caches") or {}).items():
        values = {key: cache[key] for key in FACT_KEYS if isinstance(cache, dict) and key in cache}
        if identity(account) and values:
            found.setdefault(identity(account), (values, False, None))
    for head in state.heads(doc).values():
        if not isinstance(head, dict) or not head.get("snapshot_id"):
            continue
        snapshot = frappe.db.get_value(state.SNAPSHOT, head["snapshot_id"],
                                       ["connection", "connection_revision", "scope_kind", "scope_key", "body",
                                        "observed_at"], as_dict=True)
        if (not snapshot or snapshot.connection != doc.name or snapshot.scope_kind != "account_set"
                or int(snapshot.connection_revision or 0) != int(doc.record_revision or 0)):
            continue
        cache = (model.parse(snapshot.body, {}) or {}).get("reported")
        values = {key: cache[key] for key in FACT_KEYS if isinstance(cache, dict) and key in cache}
        if values and identity(snapshot.scope_key):
            found.setdefault(identity(snapshot.scope_key), (values, False, snapshot.observed_at))
    return found


def ensure_registered(doc, account_key, *, root="", now):
    """补一份没有可达行的登记（推送记录、定时任务还引用、目录里已经没有的键）：规范键 = 那个键，规范根 = 推送时冻结的
    根（不知道就留空，由第一台够得到它的电脑补上）。已登记的不动。"""
    key = identity(account_key)
    if not key or frappe.db.get_value(ACCOUNT_SET, registration_name(doc.name, key), "name"):
        return False
    access.write(frappe.get_doc({"doctype": ACCOUNT_SET, "record_key": registration_name(doc.name, key),
                                 "workspace": doc.workspace, "connection": doc.name, "account_key": key,
                                 "root_key": identity(root), "path": key, "root": identity(root), "label": "",
                                 "attributes_json": "{}", "uid": "", "location": "", "content_key": "",
                                 "scope_device": "", "registered_at": now}))
    return True


def seed_legacy(connection, *, device, referenced=None, now, protected=None):
    """一条 Express 连接的老数据进池：登记（规范键 = 今天的 ``source_id``，规范根 = 今天的根）、旧电脑的可达行、
    推送记录 / 定时任务还引用的键、账套资料。幂等：已登记的、已有资料的不动；旧电脑在这条连接上已有可达行（新版心跳
    报过）就不再按旧目录播种它。不碰连接配置、版本号、目录快照与推送记录。回各建了几行。"""
    doc = state.read(state.CONNECTION, connection)
    if doc.adapter != "express" or int(doc.binding_generation or 0) != 0:
        return {}
    report = model.parse(doc.get("report_json"), {}) or {}
    config = model.parse(doc.config_json, {}) or {}
    rows = _legacy_rows(doc, report, config)
    before = len(_rows(Q_REGISTRATIONS, (doc.name,), True))
    if device and device not in devices(doc.name):
        apply_report(doc, Member(device=device, legacy=True), rows, now, protected=protected)
    else:
        for row in rows:
            attributes = row.get("attributes") or {}
            ensure_registered(doc, attributes.get("path") or row.get("source_id"), root=attributes.get("root"),
                              now=now)
    for key, root in (referenced or {}).items():
        ensure_registered(doc, key, root=root, now=now)
    seeded = 0
    for key, (values, routine, seen) in _legacy_facts(doc, report).items():
        if frappe.db.get_value(FACTS, facts_name(doc.name, key), "name"):
            continue
        access.write(frappe.get_doc({"doctype": FACTS, "record_key": facts_name(doc.name, key),
                                     "workspace": doc.workspace, "connection": doc.name, "account_key": key,
                                     "body": model.dumps(values), "body_bytes": len(model.dumps(values).encode()),
                                     "routine": 1 if routine else 0,
                                     "source_device": device or "", "seen_at": seen or now}))
        seeded += 1
    retain(doc.name, protected=protected, now=now)
    return {"registrations": len(_rows(Q_REGISTRATIONS, (doc.name,), True)) - before, "facts": seeded}


__all__ = ["ACCOUNT_SET", "FACTS", "FACTS_BYTES_PER_CONNECTION", "FACTS_IDLE", "FACT_KEYS", "NOTES", "OK", "fact_note", "fact_notes", "set_fact_note", "set_fact_notes", "PENDING_IDENTITY", "REACH", "STALE",
           "add_new_masters", "add_stock_masters", "add_units", "any_reach", "apply_report", "ensure_registered", "seed_legacy", "canonical", "catalog", "devices", "facts",
           "facts_name", "forget_device", "has_pending", "listing", "local_keys", "local_paths", "mark_stale", "masters",
           "move_device", "note_written", "operating_place", "owned", "pin", "presence", "put_facts", "readable_reach", "writable_reach", "writer_devices",
           "reach_name", "reachers", "reachers_of", "reaches", "reconsider", "registration", "registration_name",
           "registrations_of", "retain", "stand_in_user", "stand_ins", "touch", "union_observation", "writers"]
