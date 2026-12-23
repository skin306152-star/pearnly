#!/usr/bin/env python3
"""只读：各站点有几件「可能已写进账套、原因却被旧代码清掉」的写账件（12-24）。只报告，不拦部署。

这几件随部署由 `pearnly_core.patches.v0_0_13_lost_jobs_keep_reason` 补成结果不明，条件与它相同：钉着电脑、领走过，排队中原因空着的
（人点了重试），或转人工、原因是领单时派不出去的。上线前的数 = 迁移会补几件；上线后应全是 0。

生产机上跑（deploy.sh 部署前那一次 SSH 里带上）：python3 count-lost-retries.py
每行 `__LOST <站点> <重试过的> <派不出去的>`；读不成的站点 `__LOST <站点> 出错 <类型>`。只进各产品 web 容器，会话只读。
"""
import subprocess
import sys

WEB = "pearnly-production-{}-web-1"
PRODUCTS = ("erp", "cowork", "dms")
SQL = """SELECT COALESCE(SUM(status = 'queued' AND IFNULL(reason, '') = ''), 0),
 COALESCE(SUM(status = 'manual' AND reason IN ('payload_version_outdated', 'cc_desktop.actor_not_allowed')), 0)
 FROM `tabPearnly CC Job` WHERE IFNULL(route_device, '') <> '' AND fence > 0 AND status IN ('queued', 'manual')"""
READER = r'''
import os, sys
os.chdir("/home/frappe/frappe-bench/sites")
import frappe
for site in sorted(os.listdir(".")):
    if not os.path.isfile(os.path.join(site, "site_config.json")):
        continue
    try:
        frappe.init(site=site, sites_path=".")
        frappe.connect()
        frappe.db.sql("SET SESSION TRANSACTION READ ONLY")
        frappe.db.rollback()
        if frappe.db.sql("SHOW TABLES LIKE 'tabPearnly CC Job'"):
            print("__LOST", site, *(int(n) for n in frappe.db.sql(sys.argv[1])[0]))
    except Exception as error:
        print("__LOST", site, "出错", type(error).__name__)
    finally:
        frappe.destroy()
'''


def main(containers) -> int:
    for name in containers:
        done = subprocess.run(["docker", "exec", "-w", "/home/frappe/frappe-bench", name, "env/bin/python", "-c", READER, SQL],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300)
        lines = [line for line in done.stdout.splitlines() if line.startswith("__LOST ")]
        print("\n".join(lines) if lines and not done.returncode else f"__LOST {name} 出错 没读到")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or [WEB.format(product) for product in PRODUCTS]))
