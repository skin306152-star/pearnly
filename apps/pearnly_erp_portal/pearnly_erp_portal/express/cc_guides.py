"""ERP 版 CC 的引导声明：采购、销售（ADR-009：产品自己声明；形状见 ``pearnly_core.assistant.guide.declaration``，总设计
``docs/work/2026-11-14-cc-guided-master-design.md`` 2.2）。``GUIDES`` 是纯字面量：闸门脚本不导入本模块，直接按源码读它。

按单据出题（题目由写账前置判定与必填登记表算出，这里不列步骤；documents 出题源 `pearnly_core.assistant.guide.documents`，
交识别、识别到哪、复核、复核里改一格、直写的确定、结果是 `express.guide_documents` 的产品函数）。直写与代录同一份（主会话 11-23 放开直写，
同 Cowork）：确定之前同一条路，确定后直写提交成 ERP 单并排写账、代录交 ``hand_in``。收款的声明在 ``collection/cc_guide.py``，待处理在 ``cc_guide_pending.py``。

``posted``（12-22 用户定：待处理都在对话里答）：已提交、停在要人选的收银日汇总、出入库、盘点，由待处理交来（``handed``：不上菜单、不能空手
开、没有交文件与改票面），同一套判定卡 → 复核 → 确定 → 结果。代录只录采购 / 销售，所以只在直写对话。产品函数在 `express.guide_posted`。
"""


def posted_allowed(user) -> bool:
    """能办 ``posted`` 的人：收银日汇总、出入库、盘点里有任一种开单权（逐张另按这类单据核，`express.precheck.resolve_target`）。"""
    from pearnly_erp_portal.express import pending

    return bool(user) and user != "Guest" and any(pending.GUIDED[doctype][0] == pending.POSTED for doctype in pending.writable(user))


GUIDES = [
    {"id": "purchase", "label_key": "guide.business.purchase", "icon": "shopping-cart", "order": 20,
     "modes": ["chat", "operator"], "ledgers": ["express_local", "express_cloud", "mrerp"],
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
    {"id": "posted", "label_key": "guide.business.pending", "icon": "list-checks", "order": 102, "handed": True,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.express.cc_guides.posted_allowed",
     "opening_key": "guide.open.pending", "source": "documents", "writes": True, "steps": [],
     "review": "pearnly_erp_portal.express.guide_posted.review",
     "confirm": "pearnly_erp_portal.express.guide_posted.confirm",
     "result": "pearnly_erp_portal.express.guide_posted.result",
     "tool": "erp_push_documents", "expires": ["ledger", "company", "period", "master"]},
]
