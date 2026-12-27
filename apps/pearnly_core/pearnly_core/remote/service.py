"""远程控制的服务（ADR-030）：添加电脑、列出我的设备、发起与结束一次连接、解绑、停用。

谁能做什么一律在这里核，不靠页面隐藏：

- 电脑这一边（CC 桌面版里的页面）：带本机设备密钥证明自己在这台电脑上，能发绑定票、看谁绑了这台、解绑、停用；
- 控制端这一边：看得到、连得上本人账号添加过的电脑，在哪台设备上登录都一样（用户 12-27 定）。添加只有一种：扫电脑上的二维码；
- 连接信息由电脑用手机这一次的公钥加密，取一次即删；服务端不存密码。
"""
from datetime import timedelta

import frappe
from frappe import _

from pearnly_core.cc_desktop import devices as clock
from pearnly_core.remote import access, computers as remote_computers, documents, route, rules, tickets

LINK, SESSION = documents.LINK, documents.SESSION
EVENT = "pearnly_remote"
_SESSION_FIELDS = ["name", "binding", "user", "device", "phone_label", "controller", "status", "request", "requested_at", "connected_at", "alive_at",
                   "end_reason"]


def _refuse():
    frappe.throw(_("Not Permitted"), frappe.PermissionError)


def _user() -> str:
    user = frappe.session.user
    if not access.enabled(user):
        _refuse()
    return user


def _here(device_key) -> str:
    """电脑这一边：本机设备密钥 → 这台电脑。"""
    _user()
    device = route.device_of(device_key)
    if not device:
        frappe.throw(_("remote.not_connected"))
    return device


def _live(filters) -> list:
    now = clock.now()
    rows = frappe.get_all(SESSION, filters={**filters, "status": ["in", list(rules.LIVE)]}, fields=_SESSION_FIELDS,
                          limit_page_length=200)
    return [row for row in rows if rules.live(row.status, row.requested_at, row.alive_at, now)]


def _tell(device, user):
    """告诉这个人开着的页面：这台电脑的绑定或连接变了（页面自己再取一次）。"""
    frappe.publish_realtime(EVENT, {"device": device}, user=user, after_commit=True)


def _close(row, reason, *, tell_computer=True):
    doc = frappe.get_doc(SESSION, row.name, for_update=True)
    if doc.status not in rules.LIVE:
        return
    request = doc.request
    doc.update({"status": "ended", "ended_at": clock.now(), "end_reason": reason, "request": None})
    documents.persist(doc)
    if request:
        route.drop(doc.device, request)
    if tell_computer:
        route.send(doc.device, "remote-close:" + doc.name, {"action": rules.CLOSE, "session": doc.name}, doc.user)
    _tell(doc.device, doc.user)


# ── 电脑这一边 ────────────────────────────────────────────────────────────────


def register(device_key, name) -> dict:
    """这台电脑还没有别的登记可用：登记成只能远程控制（`remote.computers`）。``created`` 时带密钥，只给这一次。"""
    _user()
    return route.register(device_key, name, clock.now())


def ticket(device_key) -> dict:
    device = _here(device_key)
    value = tickets.issue(site=frappe.local.site, device=device, user=frappe.session.user)
    return {"ticket": value, "expires_in": tickets.TTL_SECONDS}


def computer(device_key) -> dict:
    """这台电脑被谁绑了、此刻有没有人在控制。``own``：登记成只能远程控制的，本机得有自己的密钥；没有就重新登记。"""
    device = _here(device_key)
    rows = frappe.get_all(LINK, filters={"device": device}, fields=["name", "user", "added_by", "bound_at"],
                          order_by="bound_at desc", limit_page_length=200)
    active = next((row for row in _live({"device": device}) if row.status == "connected"), None)
    people = _people([row.user for row in rows] + ([active.user] if active else []))
    return {"device": device, "own": remote_computers.ours(device),
            "accounts": [{"id": row.name, "person": people.get(row.user) or row.user, "added_by": row.added_by or "", "bound_at": _iso(row.bound_at)}
                         for row in rows],
            "active": {"session": active.name, "label": active.phone_label or "", "person": people.get(active.user) or active.user,
                       "since": _iso(active.connected_at)} if active else None}


def unbind_here(device_key, binding) -> dict:
    device = _here(device_key)
    _unbind(frappe.db.get_value(LINK, {"name": rules.name(binding), "device": device}, ["name", "user", "device"], as_dict=True),
            "unbound_on_computer")
    return {"ok": True}


def disconnect_here(device_key) -> dict:
    device = _here(device_key)
    for row in _live({"device": device}):
        _close(row, "ended_on_computer")  # loop-query: 一台电脑同时在进行的连接，通常一件
    return {"ok": True}


def disable_here(device_key) -> dict:
    """停用这台电脑的远程控制：断开正在进行的，删掉全部绑定。"""
    device = _here(device_key)
    for row in frappe.get_all(LINK, filters={"device": device}, fields=["name", "user", "device"], limit_page_length=0):  # bounded: 要删全部，都是扫码加出来的，通常几行
        _unbind(row, "disabled_on_computer")  # loop-query: 添加过这一台的账号，通常一两个
    return {"ok": True}


def _unbind(row, reason):
    if not row:
        return  # 已经解绑过：当成做完了
    for session in _live({"binding": row.name}):
        _close(session, reason)  # loop-query: 一个账号在一台电脑上同时进行的，至多一件
    documents.remove(LINK, row.name)
    _tell(row.device, row.user)


# ── 控制端这一边 ────────────────────────────────────────────────────────────────


def redeem(ticket_value) -> str:
    """扫到的票换成哪台电脑；票只能用一次，所以不放进会重来的那一段。"""
    return tickets.redeem(ticket_value, site=frappe.local.site, user=_user())


def bind(device, phone, agent) -> dict:
    """扫了电脑上的码：登录的是同一个账号才加得上，加上以后这个账号的各台设备都看得到。``phone`` 是这台控制端的 Cookie 值（调用方备好）。"""
    user = _user()
    shown = route.info([device]) if device else {}
    if device not in shown:
        raise rules.RemoteError("remote.ticket_invalid")
    name = rules.link_name(frappe.local.site, user, device)
    if not frappe.db.exists(LINK, name):
        documents.new(LINK, name, {"user": user, "device": device, "added_by": rules.phone_label(agent),
                                   "added_digest": rules.phone_digest(frappe.local.site, phone), "bound_at": clock.now()})
    _tell(device, user)
    return {"computer": name, "name": shown[device]["label"]}


def devices(phone, device_key=None) -> dict:
    """我的设备：电脑（在线的在前）与控制过它们的手机、平板。``device_key``：在 CC 桌面版里看时带上，标出本机那台。"""
    user, here = _user(), route.device_of(device_key) if device_key else ""
    rows = frappe.get_all(LINK, filters={"user": user}, fields=["name", "device", "bound_at", "alias", "added_by", "added_digest"],
                          order_by="bound_at", limit_page_length=200)
    shown = route.info([row.device for row in rows])
    found = [{"id": row.name, "name": row.alias or shown[row.device]["label"], "computer": shown[row.device]["label"],
              "version": shown[row.device].get("version") or "", "bound_at": _iso(row.bound_at), "online": bool(shown[row.device]["online"]),
              "last_seen": _iso(shown[row.device]["last_seen"]), "here": row.device == here} for row in rows if row.device in shown]
    return {"computers": sorted(found, key=lambda row: (not row["here"], not row["online"], row["name"].casefold())),
            "phones": _phones(user, rows, rules.phone_digest(frappe.local.site, phone))}


def _phones(user, links, mine) -> list:
    """这个账号用过的手机、平板：扫过码的、近 KEEP_DAYS 天控制过的。只列出来看，不能被控制。"""
    used = {row.added_digest: {"name": row.added_by, "last_used": row.bound_at} for row in links if row.added_digest and rules.handheld(row.added_by)}
    for row in frappe.get_all(SESSION, filters={"user": user, "controller": ["is", "set"]}, fields=["controller", "phone_label", "requested_at"],
                              order_by="requested_at", limit_page_length=5000):
        if rules.handheld(row.phone_label):
            used[row.controller] = {"name": row.phone_label, "last_used": row.requested_at}
    return [{"name": found["name"], "last_used": _iso(found["last_used"]), "here": digest == mine}
            for digest, found in sorted(used.items(), key=lambda item: (item[0] != mine, item[1]["name"].casefold()))]


def _mine(binding):
    row = frappe.db.get_value(LINK, {"name": rules.name(binding), "user": _user()}, ["name", "user", "device"], as_dict=True)
    if not row:
        _refuse()
    return row


def rename(binding, name) -> dict:
    """给电脑起个名字，同一账号各处一样；电脑自己的名字不动。"""
    row = _mine(binding)
    doc = frappe.get_doc(LINK, row.name, for_update=True)
    doc.alias = rules.alias(name)
    documents.persist(doc)
    _tell(row.device, row.user)
    return {"ok": True}


def remove(binding) -> dict:
    """从这个账号里移除：各台设备上都没有了，要再用得重新扫。"""
    _unbind(_mine(binding), "removed_on_phone")
    return {"ok": True}


def connect(binding, phone, agent, key, after=None) -> dict:
    """点了一台电脑。回 ``{session, relay}``，或 ``{reason}``（offline / in_use / unavailable）。

    ``after``：断线后自己接着连时带上一次的编号。电脑上的人刚点了「断开」的那一次，电脑不再接（companion remote_control/host.py）。"""
    row, key, label = _mine(binding), rules.public_key(key), rules.phone_label(agent)
    after = rules.name(after) if after else ""
    if not access.relay()["url"]:
        return {"reason": "unavailable"}
    if not (route.info([row.device]).get(row.device) or {}).get("online"):
        return {"reason": "offline"}
    if any(other.user != row.user for other in _live({"device": row.device})):
        return {"reason": "in_use"}
    # 这台电脑没结束的都结束，不只还活着的：锁屏很久的那部手机醒来会以为自己还连着，自己又抢回去。电脑收到新请求会自己换掉旧的
    for other in frappe.get_all(SESSION, filters={"device": row.device, "status": ["in", list(rules.LIVE)]}, fields=["name"],
                                limit_page_length=200):
        _close(other, "replaced", tell_computer=False)  # loop-query: 同一台电脑没结束的，通常至多一两件
    moment, name = clock.now(), rules.new_name()
    documents.new(SESSION, name, {"binding": row.name, "user": row.user, "device": row.device, "phone_label": label,
                                  "controller": rules.phone_digest(frappe.local.site, phone), "login": _login(), "status": "requested", "requested_at": moment})
    relay, open_ = access.relay_pass(name, row.user, moment), access.relay_open()
    request = route.send(row.device, "remote:" + name, {"action": rules.OPEN, "session": name, "key": key, "relay": relay,
                                                     "phone": label, "after": after}, row.user)
    if not request:
        _close(frappe._dict(name=name), "not_sent", tell_computer=False)
        return {"reason": "offline"}
    doc = frappe.get_doc(SESSION, name, for_update=True)
    doc.request = request
    documents.persist(doc)
    binding_doc = frappe.get_doc(LINK, row.name, for_update=True)
    binding_doc.last_used_at = moment
    documents.persist(binding_doc)
    return {"session": name, "relay": {**relay, "open": open_}}


def _session(session, phone, lock=False):
    """``lock``：接着要写这一行的，先锁住再读（同时来的「断开」不会被盖掉）。"""
    row = frappe.db.get_value(SESSION, rules.name(session), _SESSION_FIELDS, as_dict=True, for_update=lock)
    if not row or row.user != _user():
        _refuse()
    # 只由发起的那台接着用：同一账号的另一台知道编号也续不了、领不走连接信息
    return row, bool(row.controller and row.controller == rules.phone_digest(frappe.local.site, phone) and frappe.db.exists(LINK, row.binding))


def offer(session, phone) -> dict:
    """手机等电脑交回连接信息：``waiting`` / ``ready``（带密文，只给这一次）/ ``failed``（带原因）。"""
    row, bound = _session(session, phone)
    if not bound:
        return {"status": "failed", "reason": "removed"}
    if row.status == "connected":
        return {"status": "failed", "reason": "no_answer"}  # 已经交过一次、手机没收到（网络断在半路）：手机重新来一次
    if row.status != "requested":
        return {"status": "failed", "reason": rules.ended_reason(row.end_reason)}
    state, code = route.state(row.device, row.request)
    if state == "done":
        content = route.take(row.device, row.request)
        if content:
            doc = frappe.get_doc(SESSION, row.name, for_update=True)
            moment = clock.now()
            doc.update({"status": "connected", "request": None, "connected_at": moment, "alive_at": moment})
            documents.persist(doc)
            _tell(row.device, row.user)
            return {"status": "ready", "offer": content.decode("utf-8")}
        state = "failed"
    if state in ("requested", "leased") and rules.live(row.status, row.requested_at, None, clock.now()):
        return {"status": "waiting"}
    _close(row, code or "no_answer", tell_computer=state == "leased")
    return {"status": "failed", "reason": code or "no_answer"}


def alive(session, phone, **usage) -> dict:
    """连着的时候手机定时报一次；回 ``ok: false`` 就是已经不许连了（带原因），手机自己退出（电脑那边另收到关闭）。"""
    row, bound = _session(session, phone, lock=True)
    if not bound or row.status != "connected":
        return {"ok": False, "reason": rules.ended_reason(row.end_reason) if bound else "removed"}
    frappe.db.set_value(SESSION, row.name, {"alive_at": clock.now(), **rules.usage(**usage)}, update_modified=False)
    return {"ok": True, "relay": access.relay_open()}


def end(session, phone, **usage) -> dict:
    row, _bound = _session(session, phone, lock=True)
    used = rules.usage(**usage)
    if used and row.status == "connected":
        frappe.db.set_value(SESSION, row.name, used, update_modified=False)
    _close(row, "ended_on_phone")
    return {"ok": True}


def note(session, phone, action, path) -> dict:
    """删除、覆盖文件与电源操作记进这次连接的记录（只记动作与对象）。"""
    row, bound = _session(session, phone)
    if not bound or row.status != "connected":
        _refuse()
    doc = frappe.get_doc(SESSION, row.name, for_update=True)
    doc.actions = rules.add_action(doc.actions, action, path, clock.now())
    documents.persist(doc)
    return {"ok": True}


# ── 站点里别处的变化 ──────────────────────────────────────────────────────────


def user_changed(doc, method=None):
    """账号停用：断开他正在进行的连接，删掉他的全部绑定（``User.on_update``）。"""
    if doc.enabled:
        return
    for row in frappe.get_all(LINK, filters={"user": doc.name}, fields=["name", "user", "device"], limit_page_length=0):  # bounded: 要删全部，都是扫码加出来的，通常几行
        _unbind(row, "user_disabled")  # loop-query: 一个人绑的电脑，逐台扫码绑的，通常几台


def _login() -> str:
    """这一次登录，只存摘要：退出登录时认得出哪些连接是它开的。"""
    return rules.login_digest(frappe.session.sid)


def signed_out(login_manager=None) -> None:
    """退出登录（``on_logout``，框架删会话之前调）：这次登录开着的远程控制当场断开。替别人登出（停用、删除账号）时断开那个人全部的。
    断不掉只记日志，不挡退出。"""
    from pearnly_core.assistant import push

    user, target = frappe.session.user, push.signed_out_user()
    filters = {"user": target} if target and target != user else {"user": user, "login": _login()}
    if not filters["user"] or filters["user"] == "Guest" or not all(filters.values()):
        return
    try:
        for row in frappe.get_all(SESSION, filters={**filters, "status": ["in", list(rules.LIVE)]}, fields=["name"], limit_page_length=200):
            _close(row, "signed_out")  # loop-query: 一次登录同时在进行的，至多一两件
        frappe.db.commit()
    except Exception:
        frappe.db.rollback()
        frappe.log_error(title="Remote control was not ended at sign-out")


def sweep():
    """（每天）连接记录留 KEEP_DAYS 天。"""
    edge = clock.now() - timedelta(days=rules.KEEP_DAYS)
    for name in frappe.get_all(SESSION, filters={"requested_at": ["<", edge]}, pluck="name", limit=5000):
        documents.remove(SESSION, name)
    # 只能远程控制的电脑：这么久没来问过、也没有账号添加着的，不留
    for row in frappe.get_all(remote_computers.DOCTYPE, fields=["name", "last_seen_at", "registered_at"], limit_page_length=5000):
        if (row.last_seen_at or row.registered_at or edge) < edge and not frappe.db.get_value(LINK, {"device": row.name}, "name"):  # loop-query: 每天一次，只查过期的
            documents.remove(remote_computers.DOCTYPE, row.name)
    frappe.db.commit()


def _people(users) -> dict:
    from pearnly_core.account import names

    return names.display_names(users)


def _iso(value):
    return value.isoformat(timespec="seconds") + "Z" if value else ""
