"""「只看自己的记录」的开关（多产品共用）：读 Frappe 原生角色权限（DocPerm / Custom DocPerm，层级 0），不另存一份。

本人各角色里给了这张表 ``ptype`` 权限的那几行**全部**勾了 If Owner，才是只看（改、删）自己的；有一行不带 If Owner（「看全部记录」、
产品管理员）就看全部。与 `frappe.permissions.get_role_permissions` 的口径相同。走原生 ``get_list`` / ``check_permission`` 的读法不用调它
（原生自己收窄）；给不经原生链路的查询、服务与产品自己的权限钩子用（评估 `docs/work/2026-12-15-cowork-own-records-评估.md` 第 3 节）。
"""

import frappe


def own_only(doctype, user=None, ptype="read", *, admin_roles=()) -> bool:
    """``user`` 对这张表是不是只看自己的。平台管理员与 ``admin_roles``（产品管理员）永远看全部；一行权限都没有的回 False（能不能进由
    功能权限判，不归这里）。"""
    user = user or frappe.session.user
    if not doctype or user == "Administrator":
        return False
    roles = set(frappe.get_roles(user))
    if {"System Manager", *admin_roles} & roles:
        return False
    rows = [perm for perm in frappe.get_meta(doctype).permissions
            if perm.role in roles and not int(perm.permlevel or 0) and getattr(perm, ptype, 0)]
    return bool(rows) and all(int(perm.if_owner or 0) for perm in rows)
