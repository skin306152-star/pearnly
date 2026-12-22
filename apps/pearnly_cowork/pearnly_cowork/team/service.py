"""Cowork 用户账号与功能权限的服务端实现（照 ERP `pearnly_erp_portal.team.service`）。

所有判断在服务端：主账号（Cowork Admin）与管理员（「团队管理」``Cowork Team``，用户 12-15 三层）能管团队；只发本租户买了、
站点上真有的功能角色；管理员只能发自己有的功能和连接、只能管授权全在自己范围内的人（判据在共用层 `pearnly_core.desk.team_policy`，
Cowork 的声明在 `team.policy`）；主账号本人与平台账号不可改。账号就是框架的 `User`，权限就是 `Role`，不另存一份。

与 ERP 的差别：
- Cowork 不做公司隔离（用户 2026-09-26），新用户不分配公司，只勾功能权限与「连接」（各连接的使用名单，用户 12-15 第 4 步）。
- 勾选项是 `access.menu.CATALOG`（录入 / 三种对账 / 盘点 / 工作协调 / 个人信息 / LINE）。

写 `User` 时显式 `ignore_permissions`：核心的 User 权限钩子只让非超管访问自己那条，
判据因此放在本模块（与 ERP、开通侧 `ensure_local_user` 同一做法）。
"""

import re

import frappe
from frappe import _

from pearnly_core.account import names as person_names
from pearnly_core.account import placeholder_email
from pearnly_core.desk import grants, team_policy

from pearnly_cowork.access import menu
from pearnly_cowork.team import policy

NOT_PERMITTED = "Not permitted"
ALREADY_EXISTS = "Already exists"
ROLE_REQUIRED = "Choose at least one job role"
EMAIL_REQUIRED = "Enter a valid email"
USERNAME_REQUIRED = "Enter the user name"
USERNAME_CHARSET = "Username can only have letters and numbers"
USERNAME_TAKEN = "Username {0} already exists"
USERNAME_RE = re.compile(r"^[A-Za-z0-9]+$")
ADMIN_ROLES = (menu.ADMIN_ROLE, "System Manager")


def _scope():
    """当前操作人的范围（用户 12-15 三层，共用判据 `desk.team_policy`）：主账号能发全部；管理员只能发自己持有的功能与连接，
    发不了「团队管理」。"""
    return team_policy.scope(spec=policy.declare())


def require_manage():
    """进团队管理：主账号或管理员（「团队管理」）。回范围。"""
    if frappe.conf.get("pearnly_product") != "cowork":
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    sc = _scope()
    if not sc or not sc.manager:
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    return sc


def assignable_roles() -> tuple:
    from pearnly_core.shell import entitlements

    present = frappe.get_all("Role", filters={"name": ["in", list(menu.roles())]}, pluck="name")
    return menu.offered(entitlements(), present)


def role_catalog(sc=None) -> list:
    """勾选框：能发的角色 + 显示名 + 分组 + 当前操作人能不能发（``grantable``，对话框只画能发的）。显示名取产品导航声明里的页面名。"""
    from pearnly_core.desk.navigation import _declarations

    spec = _declarations().get("cowork") or {}
    labels = {route: label for label, route, _icon, _feature in spec.get("pages", [])}
    labels["user"] = spec.get("profile_label", "My Profile")
    groups = {route: label for label, routes in spec.get("permission_groups", []) for route in routes}
    routes = {role: route for _feature, role, route in menu.CATALOG.values()}
    mine = set(_grantable(sc))
    catalog = []
    for role in assignable_roles():
        if role == menu.LINE_ROLE:
            catalog.append({"name": role, "label": "LINE", "group": _(groups.get("user", "User Settings")),
                            "grantable": role in mine})
            continue
        if role == menu.ALL_RECORDS_ROLE:
            catalog.append({"name": role, "label": _("cowork.team.allRecords"), "group": _(groups.get("user", "User Settings")),
                            "grantable": role in mine})
            continue
        route = routes[role]
        catalog.append({"name": role, "label": _(labels.get(route) or role),
                        "group": _(groups.get(route, "General")), "grantable": role in mine})
    return catalog


def _grantable(sc=None, dim="roles") -> tuple:
    return tuple((sc or _scope()).allowed.get(dim) or ())


def connection_catalog(sc=None) -> list:
    """「连接」勾选（用户 12-15 第 4 步）：按名单用的连接 + 当前操作人能不能发（管理员只看得到自己在名单上的）。"""
    from pearnly_cowork.connections import service as connections

    mine = set(_grantable(sc, "connections"))
    return [{"value": row["name"], "label": row["label"], "grantable": row["name"] in mine}
            for row in connections.team_rows()]


def _clean_username(username, *, exclude=None) -> str:
    value = str(username or "").strip()
    if not value:
        frappe.throw(_(USERNAME_REQUIRED))
    if not USERNAME_RE.fullmatch(value):
        frappe.throw(_(USERNAME_CHARSET))
    taken = frappe.db.sql(
        "select name from `tabUser` where lower(username) = lower(%s) and name != %s limit 1",
        (value, exclude or ""), pluck=True)
    if taken:
        frappe.throw(_(USERNAME_TAKEN).format(value))
    return value


def _clean_password(password) -> str:
    # 密码不设规则（与 ERP 同一口径）；只挡空值——空密码的账号谁都进不去。
    value = str(password or "")
    if not value:
        frappe.throw(_("Invalid value"))
    return value


def _identity_configured() -> bool:
    return bool(frappe.conf.get("pearnly_oidc_issuer"))


def _local_password_allowed() -> bool:
    # 接了统一身份的站点不写本地密码（本地密码等于旁路）。
    return not _identity_configured() and not frappe.conf.get("pearnly_native_account")


def _issuer() -> str:
    return str(frappe.conf.get("pearnly_oidc_issuer") or "").rstrip("/")


def _bound_subject(user: str) -> str:
    return frappe.db.get_value("Pearnly Identity", {"user": user, "issuer": _issuer(), "status": "active"},
                               "subject")


def _bind_member(user: str, subject: str):
    # 只在 team.manage 通过、且私有建号接口返回之后到这里；不接管已有身份。
    if frappe.db.exists("Pearnly Identity", {"issuer": _issuer(), "subject": subject}):
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    frappe.get_doc({"doctype": "Pearnly Identity", "issuer": _issuer(), "subject": subject,
                    "user": user, "status": "active", "invited_by": frappe.session.user}).insert(
        ignore_permissions=True)


def _clean(dim, values, *, existing=(), sc=None) -> list:
    """一次保存后对方这一维应有的值（共用判据 `grants.merge`）：功能被关掉 / 授予者范围外的存量原样留着、只拦新增；新增越权整次拒绝。"""
    if isinstance(values, str):
        values = frappe.parse_json(values)
    if not isinstance(values, (list, tuple)):
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    merged, refused = grants.merge({dim: [str(value).strip() for value in values]}, {dim: existing},
                                   {dim: _grantable(sc, dim)})
    if refused[dim]:
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    return merged[dim]


def _clean_roles(roles, *, existing=(), sc=None) -> list:
    cleaned = _clean("roles", roles, existing=existing, sc=sc)
    if not cleaned:
        frappe.throw(_(ROLE_REQUIRED))
    return cleaned


def _manageable_by(name, held, connections, sc=None) -> bool:
    """能不能管这个人（共用判据 `desk.team_policy.manages`）：只管本产品的员工；主账号谁都管不了；管理员只能管功能与连接全在
    自己范围内、又不是别的管理员的人。"""
    if not set(held) & set(menu.roles()):
        return False
    return team_policy.manages(sc or _scope(), name, {"roles": sorted(held), "connections": list(connections)})


def _member(email: str, sc=None):
    if not email or not frappe.db.exists("User", email):
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    user = frappe.get_doc("User", email)
    if not _manageable_by(user.name, {row.role for row in user.roles}, policy.held(user.name)["connections"], sc):
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    return user


def _line_bindings(emails) -> dict:
    rows = frappe.get_all("Pearnly LINE Binding", filters={"user": ["in", list(emails) or [""]],
                          "status": "active"}, fields=["user", "display_name", "bound_at"])
    return {row.user: row for row in rows}


def list_members(sc=None) -> list:
    """团队名单。账号与角色按名单一次取（性能体检 11-14：原先每人一次 get_doc，人越多越慢），口径与逐个取相同。
    范围外的人不显示（用户 12-15）：主账号看得到全部（主账号那行锁定）；管理员只看得到能管的人和自己（锁定，按真实授权显示）。"""
    from pearnly_cowork.connections import service as connections

    sc = sc or require_manage()
    rows = connections.team_rows()
    known = set(menu.roles())
    emails = sorted(set(frappe.get_all("Has Role", filters={
        "role": ["in", [*known, menu.ADMIN_ROLE]], "parenttype": "User"}, pluck="parent")))
    bindings = _line_bindings(emails)
    people = [email for email in emails if email != "Administrator"]
    users = {row.name: row for row in frappe.get_all(  # bounded: 有本产品角色的账号
        "User", filters={"name": ["in", people or [""]]},
        fields=["name", "username", "first_name", "last_name", "enabled", "last_login"], limit_page_length=0)}
    roles = {}
    for row in frappe.get_all("Has Role", filters={"parent": ["in", people or [""]], "parenttype": "User",  # bounded: 同上
                                                  "parentfield": "roles"}, fields=["parent", "role"], limit_page_length=0):
        roles.setdefault(row.parent, set()).add(row.role)
    names = person_names.display_names(people)
    members = []
    for email in people:
        if email not in users:
            frappe.get_doc("User", email)  # 原先逐个 get_doc：账号不存在照旧报同样的错
        user = users[email]
        held = roles.get(email, set())
        admin = bool(held & set(ADMIN_ROLES))
        linked = policy._connections(email, rows)  # loop-query: 传入循环外一次取好的 rows，不查库
        within = _manageable_by(email, held, linked, sc)  # loop-query: 传入循环外算好的范围 sc，不查库
        if not within and not ((admin and sc.owner) or email == frappe.session.user):
            continue
        members.append({
            # `name` 是列表框架的行标识（`uniqBy(d => d.name)`），缺了整页会并成一行。
            "name": email,
            "email": email,
            "username": user.username or "",
            # 姓名（用户 10-30：分清是哪个人；没填过的老账号就是用户名）
            "first_name": user.first_name or "", "last_name": user.last_name or "",
            "display": names.get(email) or "",
            "enabled": bool(user.enabled),
            "roles": sorted(held & known),
            "connections": linked,
            "last_login": user.last_login,
            "is_admin": admin,
            # 管理员本人：全部功能都有，这里只看不改（页面画成全勾、灰色）；管理员看自己那行也只看不改（按真实授权显示）。
            "locked": not within,
            "line": admin or menu.LINE_ROLE in held,
            "line_name": (bindings.get(email) or {}).get("display_name") or "",
            "line_bound_at": (bindings.get(email) or {}).get("bound_at"),
        })
    return members


def add_member(username: str = "", email: str = "", roles=None, password=None, first_name: str = "",
               last_name: str = "", connections=None) -> dict:
    """添加用户：用户名（英文数字，可登录）+ 姓名（名必填、姓可空，用户 10-30）+ 邮箱 + 初始密码 + 勾选的功能权限与连接。"""
    sc = require_manage()
    email = (email or "").strip().lower()
    # 邮箱可以不填（用户 2026-10-27）：留空补成 `<登录名>.<本站前缀>@pearnly.com`；填了就必须是合法邮箱
    if email and not placeholder_email.valid(email):
        frappe.throw(_(EMAIL_REQUIRED))
    username = _clean_username(username)
    names = person_names.clean(first_name, last_name)
    if not email:
        email = placeholder_email.for_user(username)
        # 生成的地址已被别的账号占了：照旧拒绝、不合并，让管理员换个登录名
        if frappe.db.exists("User", email):
            frappe.throw(_(USERNAME_TAKEN).format(username))
    if frappe.db.exists("User", email):
        frappe.throw(_(ALREADY_EXISTS))
    wanted = _clean_roles(roles, sc=sc)
    wanted_connections = _clean("connections", connections or [], sc=sc)
    if wanted_connections:
        from pearnly_cowork.connections import service as connection_service

        if not connection_service.can_be_assigned(wanted):
            # 与写名单时同一条规则，提前到统一身份建号之前：拒了不留一个登录系统里有、本站没有的号
            frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    secret = _clean_password(password)
    if frappe.conf.get("pearnly_native_account") and not _identity_configured():
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    subject = None
    if _identity_configured():
        # 统一身份里的号先建：建不出来就整件事失败，不留"本地有号、人却登不上"的坑。
        from pearnly_core.account import member_client

        subject = member_client.create(email, username, secret, **names)
    user = frappe.get_doc({
        "doctype": "User", "email": email, "username": username, **names,
        "send_welcome_email": 0, "user_type": "System User",
        "roles": [{"role": menu.BASE_ROLE}, *({"role": role} for role in wanted)],
    })
    if _local_password_allowed():
        user.new_password = secret
    user.insert(ignore_permissions=True)
    if subject:
        _bind_member(user.name, subject)
    _write_connections(user.name, wanted_connections, sc)
    frappe.db.commit()
    return {"email": user.name, "username": user.username, "roles": sorted(wanted)}


def _write_connections(user, wanted, sc) -> None:
    from pearnly_cowork.connections import service as connections

    connections.set_user_connections(user, wanted, _grantable(sc, "connections"))


def set_member_roles(email: str, roles=None, first_name=None, last_name=None, connections=None) -> dict:
    """改功能权限、连接与姓名（给了 `first_name` 才改，用户 10-30；给了 `connections` 才改连接）：只动目录里的角色，
    其它角色（如 Desk User）不动。"""
    sc = require_manage()
    user = _member(email, sc)
    held_before = {row.role for row in user.roles}
    known = set(menu.roles())
    wanted = _clean_roles(roles, existing=held_before & known, sc=sc)
    wanted_connections = None if connections is None else _clean(
        "connections", connections, existing=policy.held(user.name)["connections"], sc=sc)
    for row in list(user.roles):
        if row.role in known:
            user.roles.remove(row)
    held = {row.role for row in user.roles}
    for role in wanted:
        if role not in held:
            user.append("roles", {"role": role})
    if first_name is not None:
        user.update(person_names.clean(first_name, last_name))
    user.save(ignore_permissions=True)
    # 连接在角色存好之后写（新加进名单的人按刚存的角色核），并且在 LINE 解绑之前：解绑会提交，连接写入被拒时要整次回滚
    if wanted_connections is not None:
        _write_connections(user.name, wanted_connections, sc)
    if menu.LINE_ROLE in held_before and menu.LINE_ROLE not in wanted:
        # 取消 LINE = 立即解绑，这个 LINE 再发消息按未绑定处理。
        from pearnly_core import line_binding

        for line_user_id in frappe.get_all("Pearnly LINE Binding", filters={"user": user.name, "status": "active"},
                                           pluck="line_user_id"):
            line_binding.unbind(line_user_id)
    frappe.db.commit()
    frappe.clear_cache(user=user.name)
    return {"email": user.name, "roles": sorted(wanted)}


def set_member_password(email: str, password=None) -> dict:
    user = _member(email, require_manage())
    secret = _clean_password(password)
    if _identity_configured():
        from pearnly_core.account import member_client

        if not _bound_subject(user.name):
            frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
        member_client.reset_password(user.name, secret)
    elif not _local_password_allowed():
        frappe.throw(_(NOT_PERMITTED), frappe.PermissionError)
    if _local_password_allowed():
        user.new_password = secret
        user.save(ignore_permissions=True)
    frappe.db.commit()
    return {"email": user.name}


def set_member_active(email: str, enabled) -> dict:
    user = _member(email, require_manage())
    user.enabled = 1 if enabled in (True, 1, "1", "true", "True") else 0
    user.save(ignore_permissions=True)
    frappe.db.commit()
    frappe.clear_cache(user=user.name)
    return {"email": user.name, "enabled": bool(user.enabled)}
