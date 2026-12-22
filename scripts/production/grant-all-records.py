"""给一个站点的全部在用成员勾上「看全部记录」，退回「大家都看得到全部」的旧效果（权限第 5–7 步的退路，2026-12-23）。

**真执行（--execute）会改客户的账号权限：必须先把演练名单给用户看、用户点头才能跑。默认只演练，不写库。**

背景：第 5–7 步上线后员工与管理员默认只看自己的，升级不替任何人勾「看全部记录」。某个租户上线后乱了，就用它把这一项给大家补上。
代码要退回时也先跑它再退：迁移勾上的 If Owner 留在库里，旧代码照样认，只有先勾了这一项的人才看得到全部。

在该产品的 web 容器里对单个站点跑（只进 web 容器，不进数据库容器）：

    env/bin/python /opt/pearnly/deploy-src/scripts/production/grant-all-records.py --site <站点>
        → 演练（默认）：列出每个人现在有没有、会不会给他勾，打印这份名单的指纹 plan；不写库
    ... --site <站点> --execute --plan <演练打印的指纹>
        → 真写：重新算一遍，指纹与用户看过的那份一致才写（其间有人改过团队就拒绝）；写之前、之后各出一份名单

- 只给在用的成员加「看全部记录」这一个角色，别的角色、公司、连接都不动；写完逐人核对，别的有变化就整批撤回。
- 不碰：主账号（本来就看全部）、已停用的账号（只报人数）、没有本产品岗位的账号。
- 幂等：勾过的不再动，再跑一遍就是 0 人。要收回，由主账号在团队管理里取消勾选；这次给谁勾的见名单里的 grant。
- 名单里有真实账号：输出只留在运维机上，不进仓库、不贴到公开处。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

PRODUCTS = ("cowork", "erp")


def decide(accounts, members, admins, target) -> dict:
    """纯函数。``accounts`` = [{user, enabled, roles}]；``members`` 本产品的岗位角色；``admins`` 看全部的主账号角色；``target``
    「看全部记录」。回 {grant: 要勾的, held: 已有的, admins: 主账号, disabled: 停用的（没有这一项的）}，各按账号排序。"""
    out = {"grant": [], "held": [], "admins": [], "disabled": []}
    jobs, admins = set(members) - {target, *admins}, set(admins)
    for row in sorted(accounts, key=lambda item: item["user"]):
        roles = set(row["roles"])
        if row["user"] in ("Administrator", "Guest"):
            continue
        if roles & admins:
            out["admins"].append(row["user"])
        elif target in roles:
            out["held"].append(row["user"])
        elif roles & jobs:
            out["grant" if row["enabled"] else "disabled"].append(row["user"])
    return out


def fingerprint(site, target, found) -> str:
    """演练名单的指纹：站点、角色、要勾的人。真写时必须相同。"""
    return hashlib.sha256(json.dumps([site, target, found["grant"]]).encode()).hexdigest()[:16]


def only_added(before, after, target) -> bool:
    """这个人的角色除了多出「看全部记录」之外没有任何变化。"""
    return set(after) == set(before) | {target}


def _product(frappe):
    """(岗位角色, 主账号角色, 「看全部记录」, 这个人还是不是只看自己的)；别的产品没有这一项，拒绝。"""
    product = frappe.conf.get("pearnly_product")
    if product == "cowork":
        from pearnly_cowork.access import menu, scope
        from pearnly_cowork.team import service

        return menu.roles(), service.ADMIN_ROLES, menu.ALL_RECORDS_ROLE, scope.own_only
    if product == "erp":
        from pearnly_erp_portal.access import guard, rules
        from pearnly_erp_portal.team import service

        return (service.member_roles(), rules.ADMIN_ROLES, rules.ALL_RECORDS_ROLE,
                lambda user: any(guard.own_only(doctype, user) for doctype in rules.PERSONAL))
    raise SystemExit(f"这个站点的产品是 {product or '（没写）'}，只有 {' / '.join(PRODUCTS)} 有「看全部记录」")


def accounts(frappe, roles) -> list:
    """有本产品岗位的账号：在不在用、全部角色。"""
    names = sorted(set(frappe.get_all("Has Role", filters={"role": ["in", sorted(roles)], "parenttype": "User"},
                                      pluck="parent", limit_page_length=0)))
    users = frappe.get_all("User", filters={"name": ["in", names or [""]]}, fields=["name", "enabled"], limit_page_length=0)
    held = {}
    for row in frappe.get_all("Has Role", filters={"parent": ["in", names or [""]], "parenttype": "User"},
                              fields=["parent", "role"], limit_page_length=0):
        held.setdefault(row.parent, set()).add(row.role)
    return [{"user": row.name, "enabled": bool(row.enabled), "roles": sorted(held.get(row.name, ()))} for row in users]


def grant(frappe, users, target, before) -> None:
    """逐人加这一个角色（走原生保存，留修改记录）；别的角色变了就抛错，由调用方整批撤回。"""
    for name in users:
        doc = frappe.get_doc("User", name)
        doc.append("roles", {"role": target})
        doc.save(ignore_permissions=True)
        after = frappe.get_all("Has Role", filters={"parent": name, "parenttype": "User"}, pluck="role", limit_page_length=0)
        if not only_added(before[name], after, target):
            raise RuntimeError(f"{name} 的其它角色跟着变了，整批撤回")


def show(title, payload) -> None:
    print(json.dumps({"list": title, **payload}, ensure_ascii=False), flush=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True)
    parser.add_argument("--sites-path", default="/home/frappe/frappe-bench/sites")
    parser.add_argument("--execute", action="store_true", help="真写；必须先得到用户同意")
    parser.add_argument("--plan", default="", help="用户看过的那份演练名单的指纹")
    args = parser.parse_args(argv)
    import frappe

    os.chdir(args.sites_path)  # 框架的日志目录按当前目录的 ../logs 找：不在 sites 里跑，一连库就报错
    frappe.init(site=args.site, sites_path=args.sites_path)
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        jobs, admins, target, own_only = _product(frappe)
        if not frappe.db.exists("Role", target):
            print(f"站点上还没有角色「{target}」（没升级到第 5–7 步），没有可做的")
            return 3
        everyone = {*jobs, *admins, target}
        rows = accounts(frappe, everyone)
        found = decide(rows, jobs, admins, target)
        plan = fingerprint(args.site, target, found)
        head = {"site": args.site, "role": target, "plan": plan}
        show("before", {**head, **found})
        if not args.execute:
            frappe.db.rollback()
            print(f"演练：会给 {len(found['grant'])} 人勾上，没有写库")
            return 0
        if args.plan != plan:
            print("名单与 --plan 对不上（没给，或其间有人改过团队）：没有写库，重新演练并给用户看过再来")
            return 2
        try:
            grant(frappe, found["grant"], target, {row["user"]: row["roles"] for row in rows})
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            raise
        frappe.clear_cache()
        after = decide(accounts(frappe, everyone), jobs, admins, target)
        still = [name for name in found["grant"] if name not in after["held"] or own_only(name)]
        show("after", {**head, **after, "granted": found["grant"], "still_own_only": still})
        print(f"已给 {len(found['grant'])} 人勾上" + (f"，其中 {len(still)} 人仍只看自己的，要查" if still else ""))
        return 1 if still else 0
    finally:
        frappe.destroy()


if __name__ == "__main__":
    sys.exit(main())
