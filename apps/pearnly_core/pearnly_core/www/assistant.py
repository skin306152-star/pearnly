"""智能体对话页 `/assistant`（ADR-019）：三个产品的租户站点共用。

访客由 `login_redirect` 送去 CC 入口（登录后经本站统一登录口回到本页）；这里的跳转只是兜底，规则同一处。
站点只属于一个产品：开户给的是哪个产品，登录后就只看到这个产品的形象与工具。本机管理后台没有产品，不提供此页。
界面语言按这台设备记住的走，没有才用账号语言、系统语言（`pearnly_core.account.ui_language`）。
"""
import frappe

from pearnly_core import login_redirect
from pearnly_core.account import preferences
from pearnly_core.assistant import contracts
from pearnly_core.express_operator import contracts as operator_contracts
from pearnly_core.identity import assistant_entry_url
from pearnly_core.originals.rules import UPLOAD_MAX_BYTES

no_cache = 1


def get_context(context):
    """Frappe 渲染网页出错时直接出错误页、哪里都不记（12-28：偶发一次 500，事后查不到原因，D-238）：这里先记下再照原样抛。"""
    try:
        _fill(context)
    except (frappe.Redirect, frappe.PermissionError):
        raise
    except Exception:
        frappe.log_error(title="Assistant page failed to open")
        raise


def _fill(context):
    if frappe.session.user == "Guest":
        location, mark = login_redirect.assistant_gate(frappe.request.cookies, assistant_entry_url(), frappe.local.site)
        # 迁移后重建网页搜索索引时，Frappe 在后台以访客身份渲染本页：请求是造的，没有 `cookie_manager`，也没有浏览器收记号
        cookies = getattr(frappe.local, "cookie_manager", None)
        if mark and cookies:
            login_redirect.set_entry_mark(cookies.set_cookie)
        frappe.local.flags.redirect_location = location
        raise frappe.Redirect
    if not str(frappe.conf.get("pearnly_product") or "").strip():
        raise frappe.PermissionError
    context.no_cache = 1
    context.csrf_token = frappe.sessions.get_csrf_token()
    context.entry_url = assistant_entry_url()  # 用户菜单「切换账号」
    # 一份附件最多多大：页面先比、超了当场说（与 Frappe 请求体上限同一个数，`originals.upload_limits`）
    context.upload_max_bytes = UPLOAD_MAX_BYTES
    # 收哪些类型：页面选中文件时先比，不收的当场拒收、不留失败卡（同服务端校验一个来源，`contracts.upload_name`）
    context.upload_extensions = sorted(contracts.UPLOAD_EXTENSIONS)
    # 代录做不做云端 Express（全平台一处定）：不做就不在「云端 Express」连接弹窗里收代录用的 Express 登录
    context.cloud_operator = operator_contracts.operable(operator_contracts.LEDGER_CLOUD)
    context.lang = frappe.local.lang = preferences.interface_language()
