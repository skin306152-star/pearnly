"""Anthropic 用量按月汇总（2026-12-27）：`Pearnly AI Usage` 的明细满 13 个月后并成这里的行、明细删掉。

只由 `pearnly_core.ai_usage.retention` 写，口径见那里；`ai_usage.report.monthly` 连同还在的明细一起汇总。没有菜单和页面，只给
System Manager 读。
"""
import frappe
from frappe.model.document import Document


class PearnlyAIUsageMonth(Document):
    pass


# 随 migrate 由 Frappe 原生的 on_doctype_update 建（已有同名索引就跳过）。
def on_doctype_update():
    frappe.db.add_index("Pearnly AI Usage Month", ["month", "purpose"], "ai_usage_month_purpose")
