"""写账判定的「只看」开关（多产品共用）：CC 引导卡上点了一道会带出后面题的题（源题），页面要此刻的卡（`assistant.guide.documents.peek`），
按卡上还没交的暂答判一次。这一次严格只读：

- 不落任何记录：判完整笔回滚（:func:`only_look` 结束时）；
- 不请电脑读：判定途中本来会请 CC 桌面版读账套主档 / 历史的地方（`cc_desktop.requests.create`、产品自己的读主档请求）看 :func:`active`，
  只看的这一次不建请求、不叫醒电脑——资料没读到就按「在等」判，正式出卡那次（不是只看）照旧会请；
- 权限与正式判定同一套（产品 ``check`` 照旧逐张核）。

产品判定里会提交的地方（建了读请求当场提交、资料落库）都跟着「建了请求」才提交：只看时不建，也就不提交。"""
from __future__ import annotations

import contextlib
import sys

KEY = "pearnly_precheck_peek"


def active() -> bool:
    """此刻是不是只看那一次。用时才取 frappe（判定的各处都会问一句；没装框架的纯函数测试里当「不是」）。"""
    frappe = sys.modules.get("frappe")
    return bool(getattr(getattr(frappe, "local", None), KEY, False))


@contextlib.contextmanager
def only_look():
    """这一段只看：开关打开；结束时（不论成败）整笔回滚、关上开关。"""
    import frappe

    previous = active()
    setattr(frappe.local, KEY, True)
    try:
        yield
    finally:
        frappe.db.rollback()
        setattr(frappe.local, KEY, previous)
