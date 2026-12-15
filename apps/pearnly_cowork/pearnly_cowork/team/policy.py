"""Cowork 声明自己的团队层级（共用层 ``pearnly_team_policy``，判据在 `pearnly_core.desk.team_policy`）。

三层（用户 12-15，评估第 4 节、第 14 节第 4 步）：主账号（Cowork 管理员 / 平台管理员）→ 管理员（「团队管理」``Cowork Team``，只有
主账号能发 / 摘）→ 员工。两维：功能角色（``roles``）与连接（``connections``，各连接的使用名单 ``allowed_users``；开了「全所可用」
的连接谁都能用，不算在这一维里，见 `connections.service.team_rows`）。连接一维不是「为空即不限」：没在任何名单上就是一条都不能用。
Cowork 不做公司隔离，没有 User Permission 维度。
"""

import frappe

from pearnly_cowork.access import menu


def _connections(user: str, rows=None) -> list:
    from pearnly_cowork.connections import service as connections

    return [row["name"] for row in (connections.team_rows() if rows is None else rows) if user in row["users"]]


def held(user: str) -> dict:
    return {"roles": sorted(frappe.get_roles(user)), "connections": _connections(user)}


def declare() -> dict | None:
    if frappe.conf.get("pearnly_product") != "cowork":
        return None
    from pearnly_cowork.connections import service as connections
    from pearnly_cowork.team import service

    return {
        "owner_roles": service.ADMIN_ROLES,
        "manager_roles": (menu.TEAM_ROLE,),
        "member_roles": tuple(menu.roles()),
        "assignable": {"roles": service.assignable_roles(),
                       "connections": tuple(row["name"] for row in connections.team_rows())},
        "reserved": {"roles": (menu.TEAM_ROLE,)},
        "open_dims": (),
        "dimensions": {},
        "held": held,
    }
