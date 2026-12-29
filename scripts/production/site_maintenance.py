"""逐站开关维护并回读（部署激活与退版共用的唯一一份，D-251）。

``bench --site all set-maintenance-mode`` 只作用于按名字排第一的站点（Frappe 取 ``context.sites[0]``），所以逐站写。
在产品容器里跑，自己先进 ``sites``（框架按当前目录找 ``../logs``；同 bench_site.py，这份走标准输入，导入不了它），内容从宿主机经标准输入送进去：关站那一刻跑着的是旧镜像、退版时起的也是旧镜像，镜像里都没有这个文件。

    … exec -T <产品>-web /home/frappe/frappe-bench/env/bin/python - on|off [站点 …] < site_maintenance.py

关站（on）给了站点名单就先核目录里正好是这些站，多一个少一个都不动手、退出 2（读清单之后有人开户或删站）。开站（off）只动名单里的站：
多出来的说一声、不碰，少了的算没开成——不能为了一个变了的站让别的站一直停着。一站写不成不影响别的站，全部写完再从文件逐站回读：``site <名字> on|off``，末行 ``ok <数>`` 或 ``wrong <名字 …>``（退出 1）。
"""
import json
import os
import sys

SITES = "/home/frappe/frappe-bench/sites"


def enter(folder):
    os.chdir(folder)


def found(folder="."):
    return sorted(d for d in os.listdir(folder) if os.path.isfile(os.path.join(folder, d, "site_config.json")))


def state(site):
    with open(os.path.join(site, "site_config.json"), encoding="utf-8") as handle:
        return int(json.load(handle).get("maintenance_mode") or 0)


def write(site, want):
    import frappe
    from frappe.installer import update_site_config

    frappe.init(site=site, sites_path=".")
    try:
        update_site_config("maintenance_mode", want)
    finally:
        frappe.destroy()


def main(argv, write=write, folder=SITES):
    if not argv or argv[0] not in ("on", "off"):
        print("usage: site_maintenance.py on|off [site ...]", file=sys.stderr)
        return 2
    try:
        enter(folder)
    except OSError as error:
        print(f"cannot enter {folder} ({type(error).__name__}) | nothing was changed", file=sys.stderr)
        return 2
    want, here = int(argv[0] == "on"), found()
    sites = sorted(set(argv[1:])) or here
    if not here or sites != here:
        keep_going = here and not want
        print("sites differ from the list: only here", " ".join(sorted(set(here) - set(sites))) or "-",
              "| only in the list", " ".join(sorted(set(sites) - set(here))) or "-",
              "| only the listed ones are changed" if keep_going else "| nothing was changed", file=sys.stderr)
        if not keep_going:
            return 2
    for site in sites:
        if site not in here:
            continue
        try:
            write(site, want)
        except Exception as error:  # noqa: BLE001  一站不成照样做完别的，下面回读会报出来
            print(f"{site}: {type(error).__name__}", file=sys.stderr)
    wrong = []
    for site in sites:
        try:
            now = state(site)
        except (OSError, ValueError):
            now = None
        print("site", site, {1: "on", 0: "off"}.get(now, "unreadable"))
        if now != want:
            wrong.append(site)
    print(*(["wrong", *wrong] if wrong else ["ok", len(sites)]))
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
