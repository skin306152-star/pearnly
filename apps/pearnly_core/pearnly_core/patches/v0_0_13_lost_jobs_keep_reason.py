"""结果不明的写账件补回原因（12-24）。旧代码里人点了【重试】，件回到排队、原因清空，只剩「钉在原来那台」；之后领单时派不出去的
（提交人失权、没有够新的电脑），原因又换成别的。新代码只按原因认「可能已写进账套」（`cc_desktop.jobs.unknown`），不补的话这几件能被撤回
重交，在账套里写出第二张。

旧代码只有结果不明的件会钉着电脑（`jobs._recover` / `_redeliver` / `retry`；回执、撤回都清掉），交进来时不钉，所以钉着 + 领走过就是它们。
正在写的不动：再没回执时新代码自己会记。跑过新代码、代录件一交就钉的站点（测试环境）会多认几件：分不清的算结果不明，由原来那台电脑核。

幂等，0 件时什么也不做。要排在各产品撤件的补丁之前（ERP `v1_38_no_cloud_operator`）：本应用先装、先跑。"""
import frappe

from pearnly_core.cc_desktop import jobs, products

REFUSED = (jobs.OUTDATED, "cc_desktop.actor_not_allowed")  # 领单时派不出去、转人工的两个原因


def left_behind() -> list:
    """钉着电脑、领走过、原因不是结果不明的：排队中原因空着的，和转人工原因是 ``REFUSED`` 的。"""
    rows = frappe.get_all(jobs.JOB, filters={"status": ["in", ["queued", "manual"]], "route_device": ["is", "set"], "fence": [">", 0]},
                          fields=["name", "status", "reason"], limit_page_length=0)  # bounded: 只在迁移跑一次，钉着电脑的没几件
    return [row for row in rows if (not row.reason if row.status == "queued" else row.reason in REFUSED)]


def execute():
    if not frappe.db.table_exists(jobs.JOB):
        return
    for row in left_behind():
        frappe.db.set_value(jobs.JOB, row.name, "reason", jobs.LOST, update_modified=False)  # loop-query: 同上，正常 0 件
        if row.status == "manual":  # 单据上写的还是旧原因，跟着改；排队中的单据上本来就没有原因
            products.job_changed(jobs.find_by_name(row.name))  # loop-query: 同上
