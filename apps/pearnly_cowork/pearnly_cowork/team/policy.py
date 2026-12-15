"""Cowork 声明自己的团队层级（共用层 ``pearnly_team_policy``，判据在 `pearnly_core.desk.team_policy`）。

现在只有主账号（Cowork 管理员 / 平台管理员）能管团队，没有非主账号的管理员（评估第 14 节第 4 步再加「团队管理」角色），
所以别人的账号只有主账号能改，绕开团队页直接保存也一样。Cowork 不做公司隔离，只有功能角色一维。
"""

import frappe

from pearnly_cowork.access import menu


def held(user: str) -> dict:
    return {"roles": sorted(frappe.get_roles(user))}


def declare() -> dict | None:
    if frappe.conf.get("pearnly_product") != "cowork":
        return None
    from pearnly_cowork.team import service

    return {
        "owner_roles": service.ADMIN_ROLES,
        "manager_roles": (),
        "member_roles": tuple(menu.roles()),
        "assignable": {"roles": service.assignable_roles()},
        "reserved": {},
        "open_dims": (),
        "dimensions": {},
        "held": held,
    }
