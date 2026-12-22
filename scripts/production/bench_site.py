"""生产 / 实验栈容器里单个站点脚本的共用起步：从哪个目录起都能跑。

框架的日志目录按当前目录的 ``../logs`` 找，容器默认停在 ``frappe-bench``（不是 ``sites``），不先进 ``sites`` 就在连库时报
「没有 logs 目录」退出（2026-12-23 实验栈真跑发现，单测用替身照不到）。同目录的脚本在自己的 ``main`` 里导入，按文件路径执行即可。
"""
import os

SITES = "/home/frappe/frappe-bench/sites"


def start(site, sites_path=SITES, *, connect=True):
    """进 ``sites``、`frappe.init`、（要库的）`frappe.connect`，回 ``frappe``。收尾（提交 / 回滚 / destroy）归各脚本自己。"""
    sites_path = os.path.abspath(sites_path)
    os.chdir(sites_path)
    import frappe

    frappe.init(site=site, sites_path=sites_path)
    if connect:
        frappe.connect()
    return frappe
