"""集成域接口层。业务与权限在 services，这里只做参数解析。"""

import frappe

from pearnly_erp_portal.integrations import binding, intake


@frappe.whitelist()
def api_line_binding(**kwargs):
    return binding.status()


@frappe.whitelist(methods=["POST"])
def api_line_binding_code(**kwargs):
    """发一个新的绑定码（旧的未用码同时作废）。"""
    return binding.start()


@frappe.whitelist(methods=["POST"])
def api_line_unbind(**kwargs):
    return binding.unbind()


# ── LINE 收单：卡片「编辑」打开网页端原生页 → 提交入账 ─────────────────────────


@frappe.whitelist(methods=["POST"])
def api_open_line_intake(name):
    """POST：打开时可能要把当前公司切到这张单在 LINE 里选的那家（写用户默认值）。"""
    return intake.open_for_edit(name)


@frappe.whitelist(methods=["POST"])
def api_submit_line_intake(name, payload):
    from pearnly_core.transaction import conflicts

    # 网页从卡片打开后提交（11-28 B ②）：先结束请求开头的读视图，`_owned(lock=True)` 先锁卡片再读；撞冲突整笔重来
    frappe.db.commit()
    # 网页编辑页：同税号几个对方档时客户 / 供应商栏必须选一个（卡片「保存」不走这个入口）
    return conflicts.attempt(intake.submit, name, frappe.parse_json(payload) if isinstance(payload, str) else payload,
                             pick_party=True)
