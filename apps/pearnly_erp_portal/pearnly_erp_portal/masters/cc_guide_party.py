"""ERP 版 CC 的引导声明：供应商、客户（往来对象，评估 docs/work/2026-11-30-cc-erp-parity-docs.md P1）。ADR-009：产品自己声明；
``GUIDES`` 是纯字面量，闸门按源码读。产品函数在 `masters.guide_party`，两份声明同一组函数（按业务 id 分），只转调供应商页、客户页同一组网页函数。

做什么（新建 / 编辑）→ 编辑时选那一条（服务端搜索）→ 各格（照网页弹窗的字段，都可不答；编辑推荐现值、点了才算）→ 复核 → 确定。
第二张卡问税号与分支机构类型（客户：类型），第三张卡问名称（必答）与其余各格；新建填了税号的，名称、地址推荐税务局登记
（网页「查询」同一个），地址没答也按登记带出（同网页查询填进表单）。编辑里的「状态」改成停用画成允许卡。
不随账本变（主档不写账本），三种账本的公司都给；只直写（代录不做主档，11-14）。
"""


def _can(capability, user) -> bool:
    from pearnly_erp_portal.access import guard

    return bool(user) and user != "Guest" and guard.has(capability, user)


def allowed_supplier(user) -> bool:
    """菜单上出不出「供应商」：能写供应商的人（网页 `create_supplier` / `update_supplier` 同一个能力码）。"""
    return _can("suppliers.write", user)


def allowed_customer(user) -> bool:
    """菜单上出不出「客户」：能管客户的人（网页 `create_customer` / `update_customer` 同一个能力码）。"""
    return _can("customers.manage", user)


GUIDES = [
    {"id": "supplier", "label_key": "guide.business.supplier", "icon": "truck", "order": 82,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.masters.cc_guide_party.allowed_supplier",
     "opening_key": "guide.open.supplier", "source": "form", "writes": True,
     "consent": {"key": "status", "value": "inactive"},
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_erp_portal.masters.guide_party.action_options"},
         {"key": "party", "input": "choice", "rule": "always", "search": True, "when": {"key": "action", "value": "edit"}, "options": "pearnly_erp_portal.masters.guide_party.party_options"},
         {"key": "tax_id", "input": "text", "rule": "always", "required": False, "after": ["action", "party"], "default": "pearnly_erp_portal.masters.guide_party.tax_id_default"},
         {"key": "branch_type", "input": "choice", "rule": "always", "after": ["action", "party"], "options": "pearnly_erp_portal.masters.guide_party.branch_type_options", "default": "pearnly_erp_portal.masters.guide_party.branch_type_default"},
         {"key": "name", "input": "text", "rule": "always", "after": ["branch_type"], "default": "pearnly_erp_portal.masters.guide_party.name_default"},
         {"key": "branch_no", "input": "text", "rule": "always", "required": False, "when": {"key": "branch_type", "value": "branch"}, "default": "pearnly_erp_portal.masters.guide_party.branch_no_default"},
         {"key": "phone", "input": "text", "rule": "always", "required": False, "after": ["branch_type"], "default": "pearnly_erp_portal.masters.guide_party.phone_default"},
         {"key": "address", "input": "text", "rule": "always", "required": False, "after": ["branch_type"], "default": "pearnly_erp_portal.masters.guide_party.address_default"},
         {"key": "note", "input": "text", "rule": "always", "required": False, "after": ["branch_type"], "default": "pearnly_erp_portal.masters.guide_party.note_default"},
         {"key": "status", "input": "choice", "rule": "always", "required": False, "after": ["branch_type"], "when": {"key": "action", "value": "edit"}, "options": "pearnly_erp_portal.masters.guide_party.status_options", "default": "pearnly_erp_portal.masters.guide_party.status_default"},
     ],
     "draft": "pearnly_erp_portal.masters.guide_party.draft", "review": "pearnly_erp_portal.masters.guide_party.review",
     "confirm": "pearnly_erp_portal.masters.guide_party.confirm", "result": "pearnly_core.assistant.guide.form_result.result",
     "tool": "erp_parties", "expires": ["company"]},
    {"id": "customer", "label_key": "guide.business.customer", "icon": "users", "order": 83,
     "modes": ["chat"], "ledgers": ["express_local", "express_cloud", "mrerp"],
     "allowed": "pearnly_erp_portal.masters.cc_guide_party.allowed_customer",
     "opening_key": "guide.open.customer", "source": "form", "writes": True,
     "consent": {"key": "status", "value": "inactive"},
     "steps": [
         {"key": "action", "input": "choice", "rule": "always", "options": "pearnly_erp_portal.masters.guide_party.action_options"},
         {"key": "party", "input": "choice", "rule": "always", "search": True, "when": {"key": "action", "value": "edit"}, "options": "pearnly_erp_portal.masters.guide_party.party_options"},
         {"key": "party_type", "input": "choice", "rule": "always", "after": ["action", "party"], "options": "pearnly_erp_portal.masters.guide_party.party_type_options", "default": "pearnly_erp_portal.masters.guide_party.party_type_default"},
         {"key": "tax_id", "input": "text", "rule": "always", "required": False, "after": ["action", "party"], "default": "pearnly_erp_portal.masters.guide_party.tax_id_default"},
         {"key": "name", "input": "text", "rule": "always", "after": ["party_type"], "default": "pearnly_erp_portal.masters.guide_party.name_default"},
         {"key": "phone", "input": "text", "rule": "always", "required": False, "after": ["party_type"], "default": "pearnly_erp_portal.masters.guide_party.phone_default"},
         {"key": "address", "input": "text", "rule": "always", "required": False, "after": ["party_type"], "default": "pearnly_erp_portal.masters.guide_party.address_default"},
         {"key": "note", "input": "text", "rule": "always", "required": False, "after": ["party_type"], "default": "pearnly_erp_portal.masters.guide_party.note_default"},
         {"key": "status", "input": "choice", "rule": "always", "required": False, "after": ["party_type"], "when": {"key": "action", "value": "edit"}, "options": "pearnly_erp_portal.masters.guide_party.status_options", "default": "pearnly_erp_portal.masters.guide_party.status_default"},
     ],
     "draft": "pearnly_erp_portal.masters.guide_party.draft", "review": "pearnly_erp_portal.masters.guide_party.review",
     "confirm": "pearnly_erp_portal.masters.guide_party.confirm", "result": "pearnly_core.assistant.guide.form_result.result",
     "tool": "erp_parties", "expires": ["company"]},
]
