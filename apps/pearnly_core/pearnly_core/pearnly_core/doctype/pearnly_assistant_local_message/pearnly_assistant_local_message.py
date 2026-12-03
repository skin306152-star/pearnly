"""对话里交给引导卡、没交给模型的用户消息（12-04 B2：输入框交票一旦开了引导卡，这条消息不再交给模型）：照样显示成用户气泡、
刷新后还在；下次用户发话交给模型时随系统消息带上一次（``carried``），模型的前文不缺。只插入，带过之后只改 ``carried``；
删对话时一起删。只由 `pearnly_core.assistant.local_messages` 读写。
"""
import frappe
from frappe.model.document import Document


class PearnlyAssistantLocalMessage(Document):
    pass


# 随 migrate 由 Frappe 原生的 on_doctype_update 建（已有同名索引就跳过）。
def on_doctype_update():
    frappe.db.add_index("Pearnly Assistant Local Message", ["session_id", "creation"], "local_message_session_time")
