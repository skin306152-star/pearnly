"""ERP 门户的岗位与能力规则（纯逻辑，不依赖框架、IO 或上层流程）。

角色名与平台开通约定保持一致：`apps/pearnly_control/pearnly_control/features.py`
的 `PRODUCT_ADMIN_ROLE` 与 `ENFORCEMENT`。功能角色只在功能开通时才发给账号，
所以这里的映射同时就是「这个租户买了什么」的边界 —— 没开通就没有角色，
没有角色就既看不到入口，也取不到数据。
"""

# 产品管理员：能管本产品的员工账号，但**不含功能权限**（与开通侧一致）。
ADMIN_ROLE = "ERP Admin"
# 平台管理员：框架自有角色，用于开通、运维与测试。
SYSTEM_ADMIN_ROLE = "System Manager"
# 租户管理员进 Desk 的基础角色。
BASE_ROLE = "Desk User"

# 功能码 → 岗位角色。键是**控制面目录里的功能码**（`pearnly_control/features.py`
# 的 CATALOG["erp"]），名字必须与开通侧 ENFORCEMENT 完全一致，否则开通发了角色、
# 这里认不出来，等于静默失效。
#
# 多个功能码可以共用一个岗位（库存与收发存报表同属库存岗位），这里同时就是
# 新平台的**岗位目录**：员工能拿到的就是这些功能角色。
# 平台角色（System Manager）与产品管理员角色（ERP Admin）永不外发，见 assignable_roles。
FEATURE_ROLES = {
    "products": "ERP Products",
    "warehouses": "ERP Stock",
    "stockcard": "ERP Stock",
    "stocktake": "ERP Stock",
    "purchase": "ERP Purchase",
    "sales": "ERP Sales",
    "clients": "ERP Sales",
    "cashier": "ERP Cashier",
    # 任务管理（看板，2026-10-23 从 Cowork 复制）：开通时发给租户管理员；员工在团队管理里逐人勾「任务管理」菜单。
    "tasks": "ERP Tasks",
    # 收款岗位（2026-11-11，收款写进 Express RE）：团队管理里逐人勾；管理员随功能开通就有（admin_held）。
    # 用户 11-14：只有一个「收款」权限——勾了的人在 LINE / CC / 网页「销售 → 收款」录、看、改 / 撤回还没写进 Express 的；`collection.view`
    # 与 `collection.write` 同一判据（保留两个码只为调用处读得清楚）。看谁的（用户 12-23 改定）：收款员只看、只动自己录的，见 PERSONAL。
    "collection": "ERP Collector",
}
COLLECTOR_ROLE = FEATURE_ROLES["collection"]
# 看全部记录（用户 12-15，两产品同一口径）：员工与管理员（「团队管理」）默认只看自己录的采购、销售、收款与自己收的小票、班次；团队管理里
# 逐人勾这一项才看全部，主账号看全部。开关是那几张表权限行上的原生 If Owner（`access.setup.own_rows`、`guard.own_only`），这个角色
# 只在那几张表上给一行不带 If Owner 的读写（:data:`SERVICE_WRITTEN` 只给读）。收款 12-23 用户改定同此（11-14「看本公司全部」作废）。
# 不分人的：库存与盘点（用户 12-15）、主档
ALL_RECORDS_ROLE = "ERP All Records"
PERSONAL = ("Purchase Document", "ERP Sales Document", "ERP Sale", "ERP Shift", "ERP Collection")
# 上面几张里原生入口只读的：写一律只走服务层，哪个岗位都没有原生写权限，「看全部记录」也不给
SERVICE_WRITTEN = ("ERP Collection",)

# 能力 → 允许的功能码（可多个）。能力码属于 ERP 自己，不复用旧平台的
# pos.* / accounting.* / workorder.* 码（`product_manifest.py` 的 must_not 仍禁止那些）。
#
# 为什么是"多个功能码"：库存岗位做入库/出库必须先看得到商品，所以 `products.view`
# 同时认商品岗位与库存岗位；但**管**商品主数据仍只给商品岗位（库存岗位只读）。
CAPABILITY_FEATURES = {
    "purchase.read": ("purchase",),
    "purchase.write": ("purchase",),
    "products.view": ("products", "warehouses", "purchase", "sales", "cashier"),
    "products.manage": ("products",),
    "stock.read": ("warehouses", "stockcard", "stocktake"),
    "stock.write": ("warehouses", "stocktake"),
    "stock.manage": ("warehouses", "stocktake"),
    "cashier.read": ("cashier",),
    "cashier.write": ("cashier",),
    "cashier.manage": ("cashier",),
    "sales.read": ("sales",),
    "sales.write": ("sales",),
    # 公司资料（抬头、税号、开票前缀）是所有业务都要读的东西，所以认所有业务岗位；
    # 改它只给管理员与公司岗位。它不是买来的功能，是本租户自己的主体资料。
    "company.read": ("products", "warehouses", "stockcard", "purchase", "sales", "clients",
                     "cashier"),
    "customers.read": ("sales", "cashier"),
    "customers.manage": ("clients", "sales"),
    # 在单据表单里**就地新建**主档（只建，不改、不停用；12-10 走查 O2，用户「勾了功能就能用」）：录采购的能建供应商，
    # 录销售的能建客户，录采购 / 销售的能建物料（同保存单据时「采购 / 销售自动建」物料，`products.purchase` / `products.sales`）。
    # 改名、停用仍只认 suppliers.write / customers.manage / products.manage。仓库不在这里：归「仓库」功能（主会话 12-12 定）。
    "suppliers.create": ("purchase",),
    "customers.create": ("clients", "sales"),
    "products.create": ("products", "purchase", "sales"),
    # 按税号查泰国税务局的官方登记信息（建供应商/客户时带出抬头与地址）。
    # 采购与销售两侧都要用，所以两个岗位都给；收银不开票、不需要。
    "tax.lookup": ("purchase", "clients", "sales"),
    # 用任务管理（进页面、调看板接口）。能看 / 改哪块看板再按看板成员与可见范围判（`work.access`）。
    "tasks.use": ("tasks",),
    # 收款：录、看、改、撤回同一个权限——收款岗位与管理员（见 required_roles；用户 11-14）；看谁的另按 PERSONAL（用户 12-23）
    "collection.write": ("collection",),
    "collection.view": ("collection",),
}

# 只有管理员能用的能力（不经功能角色发放）。
ADMIN_CAPABILITIES = ("team.manage", "departments.manage")


# LINE（本租户官方号）：团队管理里**逐人勾选**才开通（用户 2026-09-25），不再随业务岗位自动给；
# 租户管理员本人默认可用。绑定仍是**自己绑自己**（码只发给当前登录账号，见 integrations/binding.py），
# 绑上之后能往账上发什么单据，另按采购 / 销售岗位判（`intake.DIRECTION_CAPABILITY`）。
LINE_ROLE = "ERP LINE"
LINE_CAPABILITIES = ("integration.read", "integration.manage")

# 成本可见的岗位。
#
# 旧线上成本是单独一个字段级权限（`field.cost.view`），不在默认角色里 —— 员工
# 看不到进货价。新平台沿用同一口径：默认只有老板（管理员）与库存岗位能看到
# 参考成本/均价，其余岗位取到的成本字段一律为空，不靠前端隐藏。
COST_ROLES = (ADMIN_ROLE, FEATURE_ROLES["warehouses"])

# 管理员（产品管理员与平台管理员）：只用来判「是不是管理员」（团队管理、角色迁移），不管能看谁的记录。
# 看谁的记录见 `guard.own_only` 与上面的 :data:`ALL_RECORDS_ROLE`。
ADMIN_ROLES = (ADMIN_ROLE, SYSTEM_ADMIN_ROLE)

# 公司资料的写入方：产品管理员。这不是"功能角色"，所以不放进 FEATURE_ROLES。
COMPANY_MANAGE_ROLES = (ADMIN_ROLE,)

def required_roles(capability: str) -> tuple[str, ...]:
    """某能力需要的角色。未知能力返回空元组，调用方据此一律拒绝（fail-closed）。"""
    if capability in ADMIN_CAPABILITIES:
        return (ADMIN_ROLE,)
    if capability in LINE_CAPABILITIES:
        return (LINE_ROLE, ADMIN_ROLE)
    if capability == "company.manage":
        return COMPANY_MANAGE_ROLES
    aliases = {"suppliers.read": "purchase.read", "suppliers.write": "purchase.write",
               "inventory.read": "stock.read", "stock.in": "stock.write", "stock.out": "stock.write",
               "stock.transfer": "stock.write", "stock.adjust": "stock.write",
               "count.read": "stock.read", "count.write": "stock.write", "report.read": "stock.read",
               "report.write": "stock.write", "warehouses.read": "stock.read", "warehouses.manage": "stock.manage",
               "receipts.read": "cashier.read", "receipts.write": "cashier.write", "shifts.read": "cashier.read"}
    capability = aliases.get(capability, capability)
    roles = [FEATURE_ROLES.get(code) for code in CAPABILITY_FEATURES.get(capability, ())]
    if capability == "company.read":
        # 能改公司资料的人当然读得到（主会话 11-09：只拿 ERP Admin 的账号能改公司、却打不开公司页）
        roles += list(COMPANY_MANAGE_ROLES)
    return tuple(role for role in roles if role)


def admin_held(roles, features) -> set:
    """管理员拥有本租户已开通的全部功能（用户 11-15）：持有产品管理员角色，就视为持有每个已开通功能的功能角色。

    团队管理把管理员画成全勾、不可改；开户时发齐当时已有的功能角色，之后新增的功能（如 11-11 收款）只补了功能码、
    没给管理员补角色，于是「画着勾却没有」。判据在这里一处补齐，以后新增功能对管理员自动生效；未开通的功能照旧没有。"""
    held = set(roles)
    if ADMIN_ROLE in held:
        held.update(role for code, role in FEATURE_ROLES.items() if code in set(features))
    return held


def can(roles, capability: str) -> bool:
    from pearnly_erp_portal.access import menu

    return capability in menu.capabilities(roles) or bool(set(required_roles(capability)) & set(roles))


def cost_visible(roles) -> bool:
    from pearnly_erp_portal.access import menu

    return bool((set(COST_ROLES) | {menu.role(key) for key, spec in menu.CATALOG.items()
                                   if spec[1] == "ERP Stock"}) & set(roles))


def assignable_roles(available) -> tuple[str, ...]:
    """可以发给员工的岗位角色 = 本站点上真实存在的那些功能角色。

    没开通的功能不会在站点上建角色，因此这里天然只列出"买了的岗位"；
    反过来，不能把站点上不存在的角色发给员工（那等于发了一把空钥匙）。
    """
    present = set(available)
    # 去重但保持目录顺序：库存与收发存报表是同一个岗位，只该出现一次。
    ordered = dict.fromkeys(FEATURE_ROLES.values())
    return tuple(role for role in ordered if role in present)


def is_assignable(role: str, available) -> bool:
    return role in set(assignable_roles(available))
