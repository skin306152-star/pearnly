"""按公司取数的导出：把发起时的公司写进后台任务。后台没有对话、也没有页面，不写就按发起人那一刻的当前公司取数——点完导出马上切到
另一家，做出来的是另一家的（D-67，12-23）。数行、出文件、取文件前的权限检查都在这家公司下跑，本人没有这家权限的照旧拒。

网页导出（:func:`web`）写的是点导出时的当前公司；CC 引导卡（:func:`deliver`）写的是本对话的公司。
"""
import frappe

from pearnly_core.assistant.guide import export_files

from pearnly_erp_portal.masters import company as companies

HERE = "pearnly_erp_portal.masters.company_export."


def count(company, count, build, args, limit=None) -> int:
    with companies.acting(company):
        return int(frappe.get_attr(count)(**args) or 0)


def build(company, count, build, args):
    with companies.acting(company):
        return frappe.get_attr(build)(**args)


def _args(company, count, build, args) -> dict:
    return {"company": str(company or ""), "count": count, "build": build, "args": dict(args or {})}


def web(*, count, build, args=None, filename, content_type=None, refuse_empty=False):
    """网页导出接口：同 `exports.service.deliver`（小的当场回文件，大的排后台），公司定在点导出那一刻。"""
    from pearnly_core.exports import service as exports

    return exports.deliver(count=HERE + "count", build=HERE + "build", filename=filename, content_type=content_type,
                           refuse_empty=refuse_empty, args=_args(companies.active_company(), count, build, args))


def web_stepped(*, count, step, args=None, filename, content_type):
    """网页导出接口里要取很多文件的（带图的）：一律在后台分段做（`exports.stepped`），一条都没有不出空文件。"""
    from pearnly_core.exports import service as exports, stepped

    args = _args(companies.active_company(), count, step, args)
    if not frappe.get_attr(HERE + "count")(**args):  # 没权限在这里就拒
        return exports.EMPTY
    return {"export_job": stepped.enqueue(count=HERE + "count", step=step, args=args, filename=filename, content_type=content_type)}


def deliver_stepped(company, *, count, step, args, filename, content_type) -> dict:
    """CC 引导卡里同上的那种：卡上等着，做好了放进对话；放不进对话的大小在做的时候就停（``limit``）。"""
    from pearnly_core.assistant import contracts

    with companies.acting(company):
        return export_files.deliver_stepped(count=HERE + "count", step=step, filename=filename, content_type=content_type,
                                            args={**_args(company, count, step, args), "limit": contracts.UPLOAD_MAX_BYTES})


def deliver(company, *, count, build, args, filename, content_type) -> dict:
    """``count`` / ``build`` = 网页导出接口点名的那两个函数。"""
    with companies.acting(company):  # 导出记录上的公司（:func:`current`）也是对话的那家
        return export_files.deliver(count=HERE + "count", build=HERE + "build", filename=filename, content_type=content_type,
                                    args=_args(company, count, build, args))


def current(page=True) -> str:
    """（hooks ``pearnly_export_company``）本人此刻在哪家公司，一家都没有回空串。``page=False`` 只认本人选着的那家，不认请求头。"""
    if not companies.allowed_companies():
        return ""
    return companies.active_company() if page else companies.selected_company()


__all__ = ["build", "count", "current", "deliver", "deliver_stepped", "web", "web_stepped"]
