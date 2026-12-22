"""ERP 版 CC 的引导声明：采购、销售（ADR-009：产品自己声明；形状见 ``pearnly_core.assistant.guide.declaration``，总设计
``docs/work/2026-11-14-cc-guided-master-design.md`` 2.2）。``GUIDES`` 是纯字面量：闸门脚本不导入本模块，直接按源码读它。

按单据出题（题目由写账前置判定与必填登记表算出，这里不列步骤；documents 出题源 `pearnly_core.assistant.guide.documents`，
交识别、识别到哪、复核、复核里改一格、直写的确定、结果是 `express.guide_documents` 的产品函数）。直写与代录同一份（主会话 11-23 放开直写，
同 Cowork）：确定之前同一条路，确定后直写提交成 ERP 单并排写账、代录交 ``hand_in``。收款的声明在 ``collection/cc_guide.py``，待处理在 ``cc_guide_pending.py``。

权限（12-22 真机：没有销售权限的人菜单上仍有「销售」，交了文件才说没有权限）：各看各的开单权，同对话收单、网页录入、LINE 菜单一个判据。
"""


def _allowed(user, direction) -> bool:
    """能不能开这类单（`integrations.intake.DIRECTION_CAPABILITY`：``purchase.write`` / ``sales.write``）。"""
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.integrations import intake as chat_intake

    return bool(user) and user != "Guest" and guard.has(chat_intake.DIRECTION_CAPABILITY[direction], user)


def allowed_purchase(user) -> bool:
    """菜单上出不出「采购」。"""
    return _allowed(user, "purchase")


def allowed_sales(user) -> bool:
    """菜单上出不出「销售」。"""
    return _allowed(user, "sales")


GUIDES = [
    {"id": "purchase", "label_key": "guide.business.purchase", "icon": "shopping-cart", "order": 20,
     "modes": ["chat", "operator"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.express.cc_guides.allowed_purchase",
     "opening_key": "guide.open.purchase", "source": "documents", "writes": True,
     "steps": [{"key": "documents", "input": "file", "rule": "always"}],
     "intake": "pearnly_erp_portal.express.guide_documents.intake",
     "uploads": "pearnly_erp_portal.express.guide_documents.uploads",
     "review": "pearnly_erp_portal.express.guide_documents.review",
     "edit": "pearnly_erp_portal.express.guide_documents.edit",
     "confirm": "pearnly_erp_portal.express.guide_documents.confirm",
     "result": "pearnly_erp_portal.express.guide_documents.result",
     "reject": "pearnly_erp_portal.express.guide_documents.reject",
     "restore": "pearnly_erp_portal.express.guide_documents.restore",
     "tool": "erp_push_documents", "expires": ["ledger", "company", "period", "master"]},
    {"id": "sales", "label_key": "guide.business.sales", "icon": "tag", "order": 30,
     "modes": ["chat", "operator"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.express.cc_guides.allowed_sales",
     "opening_key": "guide.open.sales", "source": "documents", "writes": True,
     "steps": [{"key": "documents", "input": "file", "rule": "always"}],
     "intake": "pearnly_erp_portal.express.guide_documents.intake",
     "uploads": "pearnly_erp_portal.express.guide_documents.uploads",
     "review": "pearnly_erp_portal.express.guide_documents.review",
     "edit": "pearnly_erp_portal.express.guide_documents.edit",
     "confirm": "pearnly_erp_portal.express.guide_documents.confirm",
     "result": "pearnly_erp_portal.express.guide_documents.result",
     "reject": "pearnly_erp_portal.express.guide_documents.reject",
     "restore": "pearnly_erp_portal.express.guide_documents.restore",
     "tool": "erp_push_documents", "expires": ["ledger", "company", "period", "master"]},
]
