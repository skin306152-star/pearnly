"""传到引擎文件库的一份附件（D-130，2026-12-27）：上传时记一行（记录名就是引擎的文件编号），删对话后由后台从引擎那边删掉、
这一行随之删。只由 `pearnly_core.assistant.engine_files` 读写。
"""
from frappe.model.document import Document


class PearnlyAssistantEngineFile(Document):
    pass
