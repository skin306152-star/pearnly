"""ERP 声明自己的团队层级（共用层 ``pearnly_team_policy``，判据在 `pearnly_core.desk.team_policy`）。

维度两维：功能角色（``roles``）与公司（``companies``，原生 User Permission ``allow = ERP Company``，没设 = 不限）。
主账号 = 产品管理员 / 平台管理员；管理员 = 勾了「团队管理」的人，「团队管理」只有主账号能发。
"""

import frappe

from pearnly_erp_portal.access import guard, menu, rules

COMPANY = "ERP Company"


def held(user: str) -> dict:
    return {"roles": sorted(guard.current_roles(user)),
            "companies": sorted(frappe.get_all("User Permission", filters={"user": user, "allow": COMPANY},  # bounded: 一人一家公司一行
                                               pluck="for_value"))}


def declare() -> dict | None:
    if frappe.conf.get("pearnly_product") != "erp":
        return None
    from pearnly_erp_portal.team import service

    team = menu.role("team")
    return {
        "owner_roles": rules.ADMIN_ROLES,
        "manager_roles": (team,),
        "member_roles": tuple(sorted(service.member_roles())),
        "assignable": {"roles": service.assignable_roles(),
                       "companies": tuple(frappe.get_all(COMPANY, filters={"is_active": 1}, pluck="name",  # bounded: 本租户的公司
                                                         order_by="is_default desc, company_name asc"))},
        "reserved": {"roles": (team,)},
        "open_dims": ("companies",),
        "dimensions": {COMPANY: "companies"},
        "held": held,
    }
