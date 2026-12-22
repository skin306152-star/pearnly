"""ERP 版 CC 的引导声明：库存（网页「库存」页，评估 ``docs/work/2026-11-30-cc-erp-parity-stock.md`` 第 1 期；ADR-009：产品自己声明）。
``GUIDES`` 是纯字面量，闸门按源码读。

同库存页的筛选与「导出」：仓库（第一项「全部」= 本公司全部仓；必答，卡不会一开就跳到确定）→ 物料（可空 = 全部；只在按仓库看时问）→ 显示方式（按仓库 / 按物料，默认按仓库、
进「已定」可改）→ 确定 → 在库一览放进对话。产品函数在 `inventory.guide_inventory`，只调库存页导出同一个 `api.stock_export_file`
（权限、本公司的仓、成本可见都由它核）。只读：不写账本、不动库存。
"""

GUIDES = [
    {"id": "inventory", "label_key": "guide.business.inventory", "icon": "boxes", "order": 59,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.inventory.guide_inventory.allowed",
     "opening_key": "guide.open.inventory", "source": "form", "writes": False,
     "steps": [
         {"key": "view", "input": "choice", "rule": "auto", "options": "pearnly_erp_portal.inventory.guide_inventory.view_options",
          "default": "pearnly_erp_portal.inventory.guide_inventory.view_default"},
         {"key": "warehouse", "input": "choice", "rule": "always", "search": True,
          "options": "pearnly_erp_portal.inventory.guide_inventory.warehouse_options"},
         {"key": "product", "input": "choice", "rule": "always", "search": True, "required": False, "after": ["view"],
          "when": {"key": "view", "value": "position"}, "options": "pearnly_erp_portal.inventory.guide_card.product_options"},
     ],
     "draft": "pearnly_erp_portal.inventory.guide_inventory.draft", "confirm": "pearnly_erp_portal.inventory.guide_inventory.confirm",
     "result": "pearnly_core.assistant.guide.export_files.result", "tool": "erp_stock_lookup", "expires": ["company"]},
]
