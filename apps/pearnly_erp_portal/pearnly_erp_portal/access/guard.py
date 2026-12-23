"""服务端权限判据。

业务校验与权限一律在服务端完成：菜单显隐、前端禁用态只是减负，不是授权。
"""

import frappe
from frappe import _

from pearnly_erp_portal.access import rules


def _is_superuser(user=None) -> bool:
    """框架超级用户。开通、迁移与测试都走它，但产品界面不会发给客户。"""
    return (user or frappe.session.user) == "Administrator"


def current_roles(user=None) -> set:
    if _is_superuser(user):
        return {rules.SYSTEM_ADMIN_ROLE, rules.ADMIN_ROLE}
    return set(frappe.get_roles(user or frappe.session.user))


def has(capability: str, user=None) -> bool:
    if _is_superuser(user):
        return True
    from pearnly_core.shell import entitlements
    from pearnly_erp_portal.access import menu

    features = set(entitlements())
    # The old Stock role spans several separately purchased inventory features.
    # Preserve that role's compatibility without letting one active feature open another.
    stock_feature = next((spec[0] for spec in menu.CATALOG.values()
                          if spec[1] == "ERP Stock" and capability in spec[2]), None)
    if stock_feature and stock_feature not in features:
        return False
    held = rules.admin_held(current_roles(user), features)
    disabled = {menu.role(key) for key, spec in menu.CATALOG.items() if spec[0] and spec[0] not in features}
    disabled.update(role for role in set(rules.FEATURE_ROLES.values())
                    if not any(code in features for code, legacy in rules.FEATURE_ROLES.items() if legacy == role))
    return rules.can(held - disabled, capability)


def cost_visible(user=None) -> bool:
    """Inactive inventory grants cannot reveal costs through another active feature."""
    from pearnly_core.shell import entitlements
    from pearnly_erp_portal.access import menu

    held = current_roles(user)
    features = set(entitlements())
    for key, spec in menu.CATALOG.items():
        if spec[0] and spec[0] not in features:
            held.discard(menu.role(key))
    if not features.intersection(("warehouses", "stockcard", "stocktake")):
        held.discard(rules.FEATURE_ROLES["warehouses"])
    return rules.cost_visible(held)


def require(capability: str, user=None) -> None:
    """没有能力就拒绝；未登录与无权限分别报错，便于前端区分。"""
    session_user = frappe.session.user
    if not session_user or session_user == "Guest":
        frappe.throw(_("Not signed in"), frappe.AuthenticationError)
    if not has(capability, user):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    _require_pos_for_cashier(capability, user)


def _require_pos_for_cashier(capability: str, user=None) -> None:
    """收银台是**公司级**开关（用户 2026-09-24："不勾选就不显示 pos、记录、交接班"）。

    关掉之后，这家公司的收银**业务**一律不放行 —— 判据在 `masters.company.require_pos`，
    这里挑的是"每一个收银入口都会经过的那一道"（收银域的服务端入口都先 `guard.require("cashier.*")`），
    所以不用挨个接口去加。惰性 import：`masters.company` 反过来依赖本模块。
    """
    if not str(capability or "").startswith(("cashier.", "receipts.", "shifts.")):
        return
    from pearnly_erp_portal.masters import company as companies

    companies.require_pos(user=user)


def own_only(doctype, user=None) -> bool:
    """「只看自己的」：本人角色在这张表上的读权限（Frappe 原生 DocPerm / Custom DocPerm，层级 0）**全部**勾了 If Owner 才是。

    采购、销售、收款、收银小票与班次（`rules.PERSONAL`）每个岗位都勾着（用户 12-15，收款 12-23，`access.setup.own_rows`）；团队管理里勾了
    「看全部记录」的人多一行不带的，就看授权公司（`masters.company.allowed_companies`，原生 User Permission）的全部。
    收银日汇总跟着小票走（:data:`WHOLE_OF`）。其余表不勾，不分谁录的。管理员永远看全部。"""
    from pearnly_core.desk import own_records

    doctype = WHOLE_OF.get(doctype, doctype)

    if not doctype or _is_superuser(user):
        return False
    return own_records.own_only(doctype, user, admin_roles=rules.ADMIN_ROLES)


# 由别人的单一起合成、没有归属人的单：只看自己小票的人看不到全天合计（里面有别的收银员收的款）。按小票那张表判，一张都不算「自己的」；
# 待处理、CC 列表与取单、答题核对、单据页弹窗都从 :func:`scope_filters` 拿同一个结果
WHOLE_OF = {"ERP POS Day Summary": "ERP Sale"}
# 「自己的」按哪一列认：收银小票与班次按收银员，收款按收款员，其余按录入人（网页、收银台、LINE、原生钩子、CC 同一份）。
SCOPE_FIELDS = {"ERP Sale": "cashier", "ERP Shift": "cashier", "ERP Collection": "collector"}


def scope_filters(doctype, user=None, field=None) -> dict:
    """列表、汇总、单张的「看谁的」条件：看全部的 ``{}``；这张表对本人只看自己的（:func:`own_only`）时 ``{列: 本人}``，
    列按 :data:`SCOPE_FIELDS`（收银两表是收银员，收款是收款员，其余是录入人）；没有归属人的合成单（:data:`WHOLE_OF`）一张都没有。"""
    if not own_only(doctype, user):
        return {}
    if doctype in WHOLE_OF:
        return {"name": ""}  # 单号不会是空的：列表查不到、单张对不上
    return {field or SCOPE_FIELDS.get(doctype, "owner"): user or frappe.session.user}


def in_scope(doctype, row, user=None) -> bool:
    """单张的「看谁的」：``row`` 在 :func:`scope_filters` 的范围里（列表与单张同一份条件）。"""
    return all(row.get(field) == value for field, value in scope_filters(doctype, user).items())
