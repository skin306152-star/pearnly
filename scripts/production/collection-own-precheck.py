"""「收款员只看自己的收款」上线前只读数一遍（用户 12-23）：谁会从看全部变成只看自己的，历史收款有没有归属对不上的。

在 ERP 的 web 容器里对单个站点跑（只进 web 容器，不进数据库容器），新旧版本的代码上都能跑：

    env/bin/python /opt/pearnly/deploy-src/scripts/production/collection-own-precheck.py --site <站点>           → 只有数
    ... --site <站点> --names                                                                                   → 连同账号，给用户圈谁要勾

- ``collectors``：在用、有收款岗位、不是主账号的人数；``already_all``：其中已勾「看全部记录」的；``will_narrow``：上线后只看自己的。
- ``differ``：收款员与录入人不是同一个人（或没有收款员）的收款数，应当是 0。不是 0 先报主会话：这样的一笔列表里只有主账号与勾了
  「看全部记录」的看得到（不会漏给别人），部署前先弄清是怎么来的。
- 全程只读，结束时回滚；``--names`` 的输出有真实账号，只留在运维机上，不进仓库、不贴到公开处。
"""
from __future__ import annotations

import argparse
import json
import sys

COLLECTION, COLLECTOR, ALL_RECORDS = "ERP Collection", "ERP Collector", "ERP All Records"
OWNERS = {"ERP Admin", "System Manager"}  # 主账号 / 平台账号：一直看全部（`access.rules.ADMIN_ROLES`）


def summary(people) -> dict:
    """纯函数。``people`` = ``{在用账号: 角色集合}`` → 数与名单。"""
    collectors = sorted(user for user, roles in people.items() if COLLECTOR in roles and not OWNERS & set(roles) and user not in ("Administrator", "Guest"))
    held = [user for user in collectors if ALL_RECORDS in people[user]]
    narrow = [user for user in collectors if user not in held]
    return {"collectors": len(collectors), "already_all": len(held), "will_narrow": len(narrow),
            "names": {"already_all": held, "will_narrow": narrow}}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--site", required=True)
    parser.add_argument("--sites-path", default="/home/frappe/frappe-bench/sites")
    parser.add_argument("--names", action="store_true", help="连同账号一起列（给用户圈谁要看全部）")
    args = parser.parse_args(argv)
    import bench_site

    frappe = bench_site.start(args.site, args.sites_path)
    try:
        frappe.set_user("Administrator")
        if not frappe.db.exists("DocType", COLLECTION):
            print(json.dumps({"site": args.site, "collection": False}))
            return 0
        users = set(frappe.get_all("User", filters={"enabled": 1}, pluck="name", limit_page_length=0))
        people = {}
        for row in frappe.get_all("Has Role", filters={"parenttype": "User"}, fields=["parent", "role"], limit_page_length=0):
            if row.parent in users:
                people.setdefault(row.parent, set()).add(row.role)
        found = summary(people)
        if not args.names:
            found.pop("names")
        total, differ = frappe.db.sql(f"select count(*), coalesce(sum(owner <> coalesce(collector, '')), 0) from `tab{COLLECTION}`")[0]
        print(json.dumps({"site": args.site, **found, "collections": int(total), "differ": int(differ)}, ensure_ascii=False))
        return 1 if differ else 0
    finally:
        frappe.db.rollback()
        frappe.destroy()


if __name__ == "__main__":
    sys.exit(main())
