"""保存时记录已被别人改过：用现成的四语句子，不露框架的英文原文（三个产品的网页表单、列表、接口都走这一处，12-24）。

锁定版 Frappe 16.33.0 保存前比对修改时间（``Document.check_if_latest``），对不上就提示「Error: 单号 (类型) has been modified after you have
opened it (两个时刻). Please refresh…」。它先把单号拼进句子再去翻译，所以哪种语言都翻不到，补译文没有用。

这里在每个请求、每个后台任务开始时把这个方法包一层：照原样比对，撞上时只把那句换成 :data:`CHANGED`，异常种类、调用栈、回滚都不变——
整笔重来（`transaction.conflicts` 按调用栈认这一种）照旧。没撞上的保存一字不差；不改 Frappe 源码。
"""
import functools

import frappe
from frappe import _
from frappe.model.document import Document

CHANGED = "The record changed. Reload it before saving."


def _worded(native):
    @functools.wraps(native)
    def check(self, *args, **kwargs):
        try:
            return native(self, *args, **kwargs)
        except frappe.TimestampMismatchError as error:
            _replace(error)
            raise

    check.pearnly_worded = True
    return check


def _replace(error) -> None:
    said, words = str(error), _(CHANGED)
    log = getattr(frappe.local, "message_log", None) or []
    # 刚弹的那一条（弹的字去过标签，不与异常逐字相同；框架给两边记同一个号）
    if log and isinstance(log[-1], dict) and log[-1].get("__frappe_exc_id") and \
            log[-1]["__frappe_exc_id"] == getattr(error, "__frappe_exc_id", None):
        log[-1]["message"] = words
    if frappe.flags.get("error_message") == said:
        frappe.flags.error_message = words
    error.args = (words,)


def plain_words() -> None:
    """`before_request` / `before_job` 钩子：进程里包一次（已包过就不动）。"""
    if not getattr(Document.check_if_latest, "pearnly_worded", False):
        Document.check_if_latest = _worded(Document.check_if_latest)
