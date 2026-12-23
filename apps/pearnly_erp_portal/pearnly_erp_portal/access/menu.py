"""ERP menu permissions, backed by native roles. No framework/IO in this catalog."""
# key: feature, legacy role, business capabilities, writable/readable doctypes.
# 按台记录（车辆按台）：开单选台、看台的菜单都读得到，写只走 `inventory.serials` 的过账
SERIALS = ("ERP Serial No", "ERP Serial Movement")
CATALOG = {
    "home": (None, "ERP Admin", (), (), ()),
    # 物料分类（11-01）：物料岗位与盘点岗位可在原生 Link 下拉里新建（`products.categories` 与控制器再按能力判：盘点岗只能建、
    # 不能改名 / 停用 / 删），其余业务岗位只读（见 setup.sync_roles 的 dependencies）
    "products": ("products", "ERP Products", ("products.view", "products.manage", "products.create"),
                 ("ERP Product", "ERP Product Category"), SERIALS),
    "inventory": ("warehouses", "ERP Stock", ("inventory.read",), (), ("ERP Stock Balance", *SERIALS)),
    "stock-in": ("warehouses", "ERP Stock", ("stock.in",), ("ERP Stock Entry",), SERIALS),
    "stock-out": ("warehouses", "ERP Stock", ("stock.out",), ("ERP Stock Entry",), SERIALS),
    # 调拨（多仓闭环 P2）：单独一项，团队管理里可单独勾；只勾出库的人不能调拨
    "stock-transfer": ("warehouses", "ERP Stock", ("stock.transfer",), ("ERP Stock Entry",), SERIALS),
    # 物料调整（岳父 11-06，号 IA）：正负混录；历史盘点生成的 AD 单也在这一页
    "stock-adjust": ("warehouses", "ERP Stock", ("stock.adjust",), ("ERP Stock Entry",), SERIALS),
    "stock-card": ("stockcard", "ERP Stock", ("report.read", "report.write"), ("ERP Stock Opening",), ("ERP Stock Movement", *SERIALS)),
    "stock-count": ("stocktake", "ERP Stock", ("count.read", "count.write"),
                    ("ERP Stock Count", "ERP Stock Count Item", "ERP Stock Count Entry", "ERP Product Category"),
                    # 出入库单只读：盘点生成的调整单盘点员也能打开、提交（主会话 11-06 审定 #2；写只走服务层）；看得到哪几张由
                    # `inventory.access` 按单的种类过滤，别的出入库单看不到（D-77）
                    ("ERP Stock Entry", *SERIALS)),
    "purchase": ("purchase", "ERP Purchase", ("purchase.read", "purchase.write", "suppliers.create", "products.create",
                                                "tax.lookup"),
                 ("Purchase Document", "ERP Purchase Attachment", "ERP Purchase Payment", "ERP LINE Intake"),
                 ("ERP Supplier", "ERP Purchase Settings", "ERP Purchase Category", *SERIALS)),
    "suppliers": ("purchase", "ERP Purchase", ("suppliers.read", "suppliers.write", "suppliers.create", "tax.lookup"),
                  ("ERP Supplier",), ()),
    # 「收款」页只看「收款」这一个权限（用户 11-14：只有销售岗位的看不到）；看谁的同采购 / 销售（用户 12-23，`rules.PERSONAL`）
    "sales": ("sales", "ERP Sales", ("sales.read", "sales.write", "customers.create", "products.create", "tax.lookup"),
              ("ERP Sales Document", "ERP Sales Attachment", "ERP LINE Intake"), ("ERP Customer", *SERIALS)),
    "cashier": ("cashier", "ERP Cashier", ("cashier.read", "cashier.write", "customers.read"), ("ERP Sale", "ERP Shift"),
                ("ERP Customer", *SERIALS)),
    "pos-receipts": ("cashier", "ERP Cashier", ("receipts.read", "receipts.write"), ("ERP Sale",), ("ERP Customer", "ERP Shift", *SERIALS)),
    "pos-shifts": ("cashier", "ERP Cashier", ("shifts.read",), (), ("ERP Shift", "ERP Sale")),
    "clients": ("clients", "ERP Sales", ("customers.read", "customers.manage", "customers.create", "tax.lookup"),
                ("ERP Customer",), ()),
    "profile": (None, "ERP Admin", (), (), ()),
    "team": (None, "ERP Admin", ("team.manage",), (), ()),
    "company": (None, "ERP Admin", ("company.read", "company.manage"), ("ERP Company", "ERP POS Terminal"), ()),
    "warehouses": ("warehouses", "ERP Stock", ("warehouses.read", "warehouses.manage"), ("ERP Warehouse",), ()),
    # 部门（12-22）：公司下面的主档，管理员与勾了「部门」的人维护（能力单列，不借 company.manage：勾部门不等于能改公司资料）
    "departments": (None, "ERP Admin", ("departments.manage",), ("ERP Department",), ()),
    # 任务管理只读得到看板这几张表（且按看板过滤），写一律走 `work` 的专用接口；不带商品、库存等业务权限。
    "tasks": ("tasks", "ERP Tasks", ("tasks.use",), (),
              ("ERP Work Board", "ERP Work Card", "ERP Work Label", "ERP Work Activity", "ERP Work Notification",
               "ERP Work Column", "ERP Work Field", "ERP Work Mirror", "ERP Work Rule")),
}

# 只能建、不能改的表（原生 DocPerm 只给 create 不给 write；12-10 走查 O2）：在采购 / 销售单里就地新建供应商 / 客户 / 物料。
# 原生 `frappe.model.can_create` 据此出「新建」，保存仍走主档服务、按 `*.create` 能力判（`access.rules`）。
CREATE_ONLY = {
    "purchase": ("ERP Supplier", "ERP Product"),
    "sales": ("ERP Customer", "ERP Product"),
}

# 不是业务单据岗位的菜单：只勾这些的人不因此看得到商品、库存。
NON_BUSINESS = ("home", "profile", "team", "tasks", "departments")


# 产品管理员（同 `rules.ADMIN_ROLE`）：拥有本租户已开通的全部功能（`rules.admin_held`，用户 11-15），
# 所以每个功能页都为它放行；没开通的功能页侧栏按功能码不出（`pearnly_core.desk.navigation`），接口也拒绝（`guard.has`）。
ADMIN = "ERP Admin"


def role(key):
    return "ERP Menu " + key


def page_roles(key):
    """这一页在侧栏 / 路由上放行的角色：本菜单岗位、旧功能角色；功能页再加 ERP 管理员。
    hooks 的 `pearnly_navigation` permissions 用它，与接口判据（`guard.has`）同一口径。"""
    roles = [role(key), CATALOG[key][1]]
    if CATALOG[key][0] and ADMIN not in roles:
        roles.append(ADMIN)
    return roles


def roles():
    return tuple(role(key) for key in CATALOG)


def capabilities(held):
    selected = [key for key in CATALOG if role(key) in held]
    result = {cap for key in selected for cap in CATALOG[key][2]}
    if selected:
        result.add("company.read")
    if any(key not in NON_BUSINESS for key in selected):
        result.update(("products.view", "stock.read"))
    if any(key in selected for key in ("stock-in", "stock-out", "stock-transfer", "stock-adjust")):
        result.add("stock.write")
    return result


def route(key):
    return "user" if key == "profile" else "pearnly-" + key
