"""ERP 版 CC 的引导声明：收银查询（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）。ADR-009：产品自己声明；``GUIDES`` 是纯字面量，
闸门按源码读。产品函数在 `cashier.guide`，只转调收银台、交班记录、收银记录三页同一组服务函数；只读（退款、作废、开关班、柜台收款不进 CC，
主会话 11-30 ②）。不写账本，三种账本的公司都给；只直写（代录不做收银）。
"""

GUIDES = [
    {"id": "cashier", "label_key": "guide.business.cashier", "icon": "store", "order": 72,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.cashier.guide.allowed",
     "opening_key": "guide.open.cashier", "source": "form", "writes": False,
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_erp_portal.cashier.guide.action_options"},
         {"key": "shift", "input": "choice", "rule": "always", "after": ["action"], "when": {"key": "action", "value": "summary"},
          "options": "pearnly_erp_portal.cashier.guide.shift_options"},
         {"key": "date_from", "input": "date", "rule": "always", "required": False, "after": ["action"],
          "when": {"key": "action", "in": ["shifts", "receipts"]}, "default": "pearnly_erp_portal.cashier.guide.date_from_default"},
         {"key": "date_to", "input": "date", "rule": "always", "required": False, "after": ["action"],
          "when": {"key": "action", "in": ["shifts", "receipts"]}, "default": "pearnly_erp_portal.cashier.guide.date_to_default",
          "check": "pearnly_erp_portal.cashier.guide.to_check"},
         {"key": "sale_type", "input": "choice", "rule": "always", "required": False, "after": ["action"],
          "when": {"key": "action", "value": "receipts"}, "options": "pearnly_erp_portal.cashier.guide.sale_type_options"},
         {"key": "status", "input": "choice", "rule": "always", "required": False, "after": ["action"],
          "when": {"key": "action", "value": "receipts"}, "options": "pearnly_erp_portal.cashier.guide.status_options"},
         {"key": "search", "input": "text", "rule": "always", "required": False, "after": ["action"],
          "when": {"key": "action", "value": "receipts"}},
     ],
     "draft": "pearnly_erp_portal.cashier.guide.draft", "confirm": "pearnly_erp_portal.cashier.guide.confirm",
     "result": "pearnly_core.assistant.guide.form_result.result", "tool": "erp_cashier", "expires": ["company"]},
]
