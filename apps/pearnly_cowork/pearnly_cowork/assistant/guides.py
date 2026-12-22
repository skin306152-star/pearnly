"""Cowork 版 CC 的引导声明（ADR-009：产品自己声明；形状见 ``pearnly_core.assistant.guide.declaration``，总设计
``docs/work/2026-11-14-cc-guided-master-design.md`` 2.2）。``GUIDES`` 是纯字面量：闸门脚本不导入本模块，直接按源码读它。

采购、销售：按单据出题（题目由写账前置判定与 Express 必填登记表算出，这里不列步骤；documents 出题源
`pearnly_core.assistant.guide.documents`，产品函数在 `assistant.guide_documents`）；直写与代录同一份。
Cowork 没有收款（只在 ERP）。
"""


def allowed(user) -> bool:
    """菜单上出不出「采购」「销售」：有录入功能的人（同录入页、LINE 录入、CC 工具，`access.scope` 的 ``intake``）。"""
    from pearnly_cowork.access import scope

    return scope.allowed("intake", user)


GUIDES = [
    {"id": "purchase", "label_key": "guide.business.purchase", "icon": "shopping-cart", "order": 20,
     "modes": ["chat", "operator"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_cowork.assistant.guides.allowed",
     "opening_key": "guide.open.purchase", "source": "documents", "writes": True,
     "steps": [{"key": "documents", "input": "file", "rule": "always"}],
     "intake": "pearnly_cowork.assistant.guide_documents.intake",
     "uploads": "pearnly_cowork.assistant.guide_documents.uploads",
     "review": "pearnly_cowork.assistant.guide_documents.review",
     "edit": "pearnly_cowork.assistant.guide_documents.edit",
     "confirm": "pearnly_cowork.assistant.guide_documents.confirm",
     "result": "pearnly_cowork.assistant.guide_documents.result",
     "reject": "pearnly_cowork.assistant.guide_documents.reject",
     "restore": "pearnly_cowork.assistant.guide_documents.restore",
     "tool": "cowork_push_documents", "expires": ["ledger", "company", "period", "master"]},
    {"id": "sales", "label_key": "guide.business.sales", "icon": "tag", "order": 30,
     "modes": ["chat", "operator"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_cowork.assistant.guides.allowed",
     "opening_key": "guide.open.sales", "source": "documents", "writes": True,
     "steps": [{"key": "documents", "input": "file", "rule": "always"}],
     "intake": "pearnly_cowork.assistant.guide_documents.intake",
     "uploads": "pearnly_cowork.assistant.guide_documents.uploads",
     "review": "pearnly_cowork.assistant.guide_documents.review",
     "edit": "pearnly_cowork.assistant.guide_documents.edit",
     "confirm": "pearnly_cowork.assistant.guide_documents.confirm",
     "result": "pearnly_cowork.assistant.guide_documents.result",
     "reject": "pearnly_cowork.assistant.guide_documents.reject",
     "restore": "pearnly_cowork.assistant.guide_documents.restore",
     "tool": "cowork_push_documents", "expires": ["ledger", "company", "period", "master"]},
]
