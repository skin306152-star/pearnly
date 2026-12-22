"""CC 引导卡里的导出：把本对话的公司带进后台任务（页面导出按发起人的当前公司；对话的公司可能是另一家，后台没有对话、也没有页面，
得写进任务参数）。数行、出文件、取文件前的权限检查都在这家公司下跑，本人没有这家权限的照旧拒。"""
import frappe

from pearnly_core.assistant.guide import export_files

from pearnly_erp_portal.masters import company as companies

HERE = "pearnly_erp_portal.masters.company_export."


def count(company, count, build, args) -> int:
    with companies.acting(company):
        return int(frappe.get_attr(count)(**args) or 0)


def build(company, count, build, args):
    with companies.acting(company):
        return frappe.get_attr(build)(**args)


def deliver(company, *, count, build, args, filename, content_type) -> dict:
    """``count`` / ``build`` = 网页导出接口点名的那两个函数。"""
    return export_files.deliver(count=HERE + "count", build=HERE + "build", filename=filename, content_type=content_type,
                                args={"company": str(company or ""), "count": count, "build": build, "args": dict(args)})


__all__ = ["build", "count", "deliver"]
