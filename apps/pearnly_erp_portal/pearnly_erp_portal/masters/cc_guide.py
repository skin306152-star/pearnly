"""ERP 版 CC 的引导声明：公司资料（知识库笔记，总表 ERP-D-CO）与添加公司（从连接添加，ERP-D-ADD）。ADR-009：产品自己声明；
``GUIDES`` 是纯字面量，闸门按源码读。产品函数在 `masters.guide`，只转调公司页同一组函数（`masters.cc_service`）。

- 公司资料：业务 id `company` 与 Cowork 的公司资料同一个（菜单字、图标、步骤 key 相同）；做什么（加 / 改 / 删笔记；P4 起加改资料、
  同步 Express / MR.ERP，`masters.guide_company`）→ 笔记 → 正文 / 改资料时先选要改的几项、只问选了的。公司 = 本对话公司。删笔记画成允许卡
  （``consent`` 按「做什么」的答案区分，约定 11-16）。接了 Express 的公司可改的项里没有名称、电话、地址（同公司页只读）。
- 添加公司：连接里还没接进 ERP 的公司（多选，服务端搜索）→ 复核 → 确定（同公司页「从连接添加」）；只给能建公司的人。P4 起清单最前面
  多一项「新建公司」（不接账本，只给能管公司的人，要单独选）：选了接着问公司名称、要填的其他项（可不选）与选了的那几项 → 复核 → 确定（同公司页「新建公司」）。
"""


def allowed_notes(user) -> bool:
    """菜单上出不出「公司资料」：能写公司知识库的人（`cc_service.require_write` 同一口径）。"""
    import frappe

    from pearnly_erp_portal.masters import cc_service

    if not user or user == "Guest":
        return False
    try:
        cc_service.require_write(user)
    except frappe.PermissionError:
        frappe.clear_messages()
        return False
    return True


def allowed_company(user) -> bool:
    """菜单上出不出「公司资料」：能写公司知识库的人（笔记，原来的口径），或能管公司（改资料，公司页「保存」`company.manage`）、
    能同步 Express（公司页那颗按钮 `team.manage`）的人；同步 MR.ERP 只给管理员（含在 team.manage 里）。哪几项列出来按这家公司现算
    （`masters.guide.action_options`）。"""
    if allowed_notes(user):
        return True
    from pearnly_erp_portal.access import guard

    return bool(user) and user != "Guest" and any(guard.has(code, user) for code in ("company.manage", "team.manage"))


def allowed_add(user) -> bool:
    """菜单上出不出「添加公司」：能建公司的人（`cc_service.can_build`，同公司页「从连接添加」）。"""
    from pearnly_erp_portal.masters import cc_service

    return bool(user) and user != "Guest" and cc_service.can_build(user)


GUIDES = [
    {"id": "company", "label_key": "guide.business.company", "icon": "building", "order": 80,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "needs_company": True,  # 只认本对话公司：没选公司时菜单上不出（12-19）
     "allowed": "pearnly_erp_portal.masters.cc_guide.allowed_company",
     "opening_key": "guide.open.company", "source": "form", "writes": True,
     "consent": {"key": "action", "value": "note_delete"},
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_erp_portal.masters.guide.action_options"},
         {"key": "note", "input": "choice", "rule": "always", "after": ["action"],
          "when": {"key": "action", "in": ["note_edit", "note_delete"]}, "options": "pearnly_erp_portal.masters.guide.note_options"},
         {"key": "text", "input": "text", "rule": "always", "after": ["action"],
          "when": {"key": "action", "in": ["note_add", "note_edit"]},
          "default": "pearnly_erp_portal.masters.guide.text_default", "check": "pearnly_erp_portal.masters.guide.text_check"},
         {"key": "fields", "input": "multi", "rule": "always", "after": ["action"], "when": {"key": "action", "value": "profile"},
          "options": "pearnly_erp_portal.masters.guide_company.field_options"},
         {"key": "company_name", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "company_name"},
          "default": "pearnly_erp_portal.masters.guide_company.company_name_default"},
         {"key": "short_name", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "short_name"},
          "default": "pearnly_erp_portal.masters.guide_company.short_name_default"},
         {"key": "tax_id", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "tax_id"},
          "default": "pearnly_erp_portal.masters.guide_company.tax_id_default"},
         {"key": "branch", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "branch"},
          "default": "pearnly_erp_portal.masters.guide_company.branch_default"},
         {"key": "vat_registered", "input": "choice", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "vat_registered"}, "options": "pearnly_erp_portal.masters.guide_company.vat_options",
          "default": "pearnly_erp_portal.masters.guide_company.vat_registered_default"},
         {"key": "phone", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "phone"},
          "default": "pearnly_erp_portal.masters.guide_company.phone_default"},
         {"key": "contact_person", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "contact_person"},
          "default": "pearnly_erp_portal.masters.guide_company.contact_person_default"},
         {"key": "contact_email", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "contact_email"},
          "default": "pearnly_erp_portal.masters.guide_company.contact_email_default"},
         {"key": "promptpay_id", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "promptpay_id"},
          "default": "pearnly_erp_portal.masters.guide_company.promptpay_id_default"},
         {"key": "company_type", "input": "choice", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "company_type"}, "options": "pearnly_erp_portal.masters.guide_company.type_options",
          "default": "pearnly_erp_portal.masters.guide_company.company_type_default"},
         {"key": "address", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "address"},
          "default": "pearnly_erp_portal.masters.guide_company.address_default"},
         {"key": "remark", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "remark"},
          "default": "pearnly_erp_portal.masters.guide_company.remark_default"},
         {"key": "pos_enabled", "input": "choice", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "pos_enabled"}, "options": "pearnly_erp_portal.masters.guide_company.pos_options",
          "default": "pearnly_erp_portal.masters.guide_company.pos_enabled_default"},
     ],
     "draft": "pearnly_erp_portal.masters.guide.draft", "review": "pearnly_erp_portal.masters.guide.review",
     "confirm": "pearnly_erp_portal.masters.guide.confirm", "result": "pearnly_erp_portal.masters.guide.add_result",
     "tool": "erp_company_note_save", "expires": ["company"]},
    {"id": "company_add", "label_key": "guide.business.company_add", "icon": "building-2", "order": 90,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.masters.cc_guide.allowed_add",
     "opening_key": "guide.open.company_add", "source": "form", "writes": True,
     "steps": [
         {"key": "companies", "input": "multi", "rule": "always", "search": True,
          "options": "pearnly_erp_portal.masters.guide.pending_options", "check": "pearnly_erp_portal.masters.guide_company.companies_check"},
         {"key": "company_name", "input": "text", "rule": "always", "after": ["companies"], "when": {"key": "companies", "has": "new"}},
         {"key": "fields", "input": "multi", "rule": "always", "required": False, "after": ["companies"], "when": {"key": "companies", "has": "new"},
          "options": "pearnly_erp_portal.masters.guide_company.new_field_options"},
         {"key": "short_name", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "short_name"}},
         {"key": "tax_id", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "tax_id"}},
         {"key": "branch", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "branch"}},
         {"key": "vat_registered", "input": "choice", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "vat_registered"}, "options": "pearnly_erp_portal.masters.guide_company.vat_options"},
         {"key": "phone", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "phone"}},
         {"key": "contact_person", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "contact_person"}},
         {"key": "contact_email", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "contact_email"}},
         {"key": "promptpay_id", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "promptpay_id"}},
         {"key": "company_type", "input": "choice", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "company_type"}, "options": "pearnly_erp_portal.masters.guide_company.type_options"},
         {"key": "address", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "address"}},
         {"key": "remark", "input": "text", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "remark"}},
         {"key": "pos_enabled", "input": "choice", "rule": "always", "after": ["fields"], "when": {"key": "fields", "has": "pos_enabled"}, "options": "pearnly_erp_portal.masters.guide_company.pos_options"},
     ],
     "draft": "pearnly_erp_portal.masters.guide.add_draft", "review": "pearnly_erp_portal.masters.guide.add_review",
     "confirm": "pearnly_erp_portal.masters.guide.add_confirm", "result": "pearnly_erp_portal.masters.guide.add_result",
     "tool": "erp_company_add"},
]
