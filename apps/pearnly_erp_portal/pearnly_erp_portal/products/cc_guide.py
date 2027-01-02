"""ERP 版 CC 的引导声明：物料（网页「物料」页，评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 3 期；ADR-009：产品自己声明）。
``GUIDES`` 是纯字面量，闸门按源码读。产品函数在 `products.guide`，只转调物料页同一组网页函数。

做什么（新建物料 / 编辑物料 / 新建分类 / 编辑分类 / Excel 导入 / 按台期初登记）→ 编辑时选那一件 / 那个分类（服务端搜索）→ 各格（一组子题：新建必答、名称必填；
编辑可不答、Express 同步来的只读格不出）、分类 → 状态（编辑时必答、推荐现在的；改成停用画成允许卡）→ 复核 → 确定。
导入：交对话里的一份 Excel → 复核（文件名、行数）→ 确定 = 物料页同一个 `import_products`；按台期初登记（只在按台管理的公司）：选物料、
号码种类、交一份 Excel → 复核（台数）→ 确定 = 网页同一个 `serials.parse_workbook` + `turn_on`。
物料不随账本变（主档不写账本），三种账本的公司都给；只直写（代录不做主档，11-14）。
"""

GUIDES = [
    {"id": "products", "label_key": "guide.business.products", "icon": "package", "order": 58,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.products.guide.allowed",
     "opening_key": "guide.open.products", "source": "form", "writes": True,
     "consent": {"key": "status", "value": "inactive"},
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_erp_portal.products.guide.action_options"},
         {"key": "product", "input": "choice", "rule": "always", "search": True, "when": {"key": "action", "in": ["edit", "serial_import"]},
          "options": "pearnly_erp_portal.products.guide.product_options"},
         {"key": "group", "input": "choice", "rule": "always", "search": True, "when": {"key": "action", "value": "category_edit"},
          "options": "pearnly_erp_portal.products.guide.group_options"},
         {"key": "fields", "input": "questions", "rule": "always", "when": {"key": "action", "value": "new"},
          "options": "pearnly_erp_portal.products.guide.fields_options",
          "check": "pearnly_erp_portal.products.guide.photos_check"},
         {"key": "changes", "input": "questions", "rule": "always", "required": False, "after": ["product"],
          "when": {"key": "action", "value": "edit"}, "options": "pearnly_erp_portal.products.guide.fields_options",
          "check": "pearnly_erp_portal.products.guide.photos_check"},
         {"key": "category", "input": "choice", "rule": "always", "search": True, "required": False, "after": ["product"],
          "when": {"key": "action", "in": ["new", "edit"]}, "options": "pearnly_erp_portal.products.guide.category_options",
          "default": "pearnly_erp_portal.products.guide.category_default"},
         {"key": "group_name", "input": "text", "rule": "always", "after": ["group"],
          "when": {"key": "action", "in": ["category_new", "category_edit"]},
          "default": "pearnly_erp_portal.products.guide.group_name_default"},
         {"key": "kind", "input": "choice", "rule": "always", "after": ["product"], "when": {"key": "action", "value": "serial_import"},
          "options": "pearnly_erp_portal.products.guide.kind_options", "default": "pearnly_erp_portal.products.guide.kind_default"},
         {"key": "file", "input": "file", "rule": "always", "after": ["product"], "when": {"key": "action", "in": ["import", "serial_import"]},
          "check": "pearnly_erp_portal.products.guide.file_check"},
         {"key": "status", "input": "choice", "rule": "always", "after": ["product", "group"],
          "when": {"key": "action", "in": ["edit", "category_edit"]}, "options": "pearnly_erp_portal.products.guide.status_options",
          "default": "pearnly_erp_portal.products.guide.status_default"},
     ],
     "draft": "pearnly_erp_portal.products.guide.draft", "review": "pearnly_erp_portal.products.guide.review",
     "confirm": "pearnly_erp_portal.products.guide.confirm", "result": "pearnly_core.assistant.guide.form_result.result",
     "tool": "erp_products", "expires": ["company"]},
]
