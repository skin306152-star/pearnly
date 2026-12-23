"""从 LINE 跳到手机浏览器后的那一页：只有一个「下载」按钮（`pearnly_core.exports.link`）。页面本身不带任何数据，谁打开都一样。"""
import frappe

no_cache = 1


def get_context(context):
    from pearnly_core.exports import link

    frappe.local.no_cache = 1
    context.cookie, context.life, context.lang = link.COOKIE, link.LIFE, frappe.local.lang
    return context
