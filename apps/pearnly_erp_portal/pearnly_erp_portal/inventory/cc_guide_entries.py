"""ERP 版 CC 的引导声明：库存单（对已有的入库 / 出库 / 调拨 / 物料调整单的操作，评估 ``docs/work/2026-11-30-cc-erp-parity-stock.md``
第 2 期；ADR-009：产品自己声明）。``GUIDES`` 是纯字面量，闸门按源码读。

同单据卡（`express.cc_guide_pending` 的「单据」）的做法：先选做什么（作废 / 提交草稿 / 删草稿 / 添加附件 / 移除附件 / 打印）→ 哪种单 →
哪一张（网页库存单页同一个列表，只列这一操作办得了的）→ 复核 → 作废、删草稿、移除附件走允许卡，其余「确定」。新建仍在四张单各自的卡上
（`inventory.cc_stock_guides`，不改）。产品函数在 `inventory.stock_guide`（与四张新建卡同一模块），只调网页库存单页同一组接口。
只在 ERP × 直写 × 本地 / 云端 Express 下出现（同四张新建卡）。
"""


def allowed(user) -> bool:
    """菜单上出不出「库存单」：勾了入库 / 出库 / 调拨 / 物料调整任一功能的人（`access.guard`，同网页四个库存单页）；哪种单在
    「哪种单」那一题按这个人有的功能列。"""
    from pearnly_erp_portal.access import guard

    return bool(user) and user != "Guest" and any(guard.has(cap, user) for cap in ("stock.in", "stock.out", "stock.transfer", "stock.adjust"))


GUIDES = [
    {"id": "stock_entries", "label_key": "guide.business.stock_entries", "icon": "file-spreadsheet", "order": 65,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud"],
     "allowed": "pearnly_erp_portal.inventory.cc_guide_entries.allowed",
     "opening_key": "guide.open.stock_entries", "source": "form", "writes": True,
     "consent": {"key": "action", "in": ["void", "delete_draft", "detach"]},
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_erp_portal.inventory.stock_guide.action_options"},
         {"key": "direction", "input": "choice", "rule": "always", "after": ["action"],
          "options": "pearnly_erp_portal.inventory.stock_guide.direction_options"},
         {"key": "item", "input": "choice", "rule": "always", "after": ["direction"],
          "options": "pearnly_erp_portal.inventory.stock_guide.entry_options"},
         {"key": "file", "input": "file", "rule": "always", "after": ["item"], "when": {"key": "action", "value": "attach"},
          "check": "pearnly_erp_portal.inventory.stock_guide.file_check"},
         {"key": "files", "input": "multi", "rule": "always", "after": ["item"], "when": {"key": "action", "value": "detach"},
          "options": "pearnly_erp_portal.inventory.stock_guide.entry_file_options"},
         {"key": "book", "input": "questions", "rule": "auto", "after": ["item"], "when": {"key": "action", "value": "submit_draft"},
          "options": "pearnly_erp_portal.inventory.stock_guide.book_options", "default": "pearnly_erp_portal.inventory.stock_guide.book_default",
          "apply": "pearnly_erp_portal.inventory.stock_guide.book_apply"},
     ],
     "draft": "pearnly_erp_portal.inventory.stock_guide.draft", "review": "pearnly_erp_portal.inventory.stock_guide.review",
     "confirm": "pearnly_erp_portal.inventory.stock_guide.confirm", "result": "pearnly_erp_portal.inventory.stock_guide.result",
     "note": "pearnly_erp_portal.inventory.stock_guide.note", "expires": ["company", "ledger"]},
]
