"""Install native menu roles and migrate legacy employee grants without widening them."""
import frappe

from pearnly_core.provisioning import _ensure_role, _grant
from pearnly_erp_portal.access import menu, rules


def sync_roles():
    read = {"read": 1, "select": 1}
    write = {**read, "write": 1, "create": 1, "report": 1, "export": 1}
    dependencies = ("ERP Product", "ERP Product Category", "ERP Company", "ERP Warehouse", "ERP Department", "ERP POS Terminal")
    # Costs for employees are projected by live entitlement-aware product services.
    # A static field grant would survive a feature being turned off.
    # 收回权限不看 If Owner（12-04）：岗位那行被勾成「只看自己的」也一并收回，不留下自己录的那部分
    frappe.db.delete("Custom DocPerm", {"parent": "ERP Product", "permlevel": 1,
        "role": ["in", ["ERP Stock", *menu.roles()]]})
    # Updating the catalog alone leaves old Custom DocPerm rows effective on existing Sites.
    for doctype, key in (("ERP Stock Balance", "inventory"), ("ERP Stock Movement", "stock-card")):
        stale_roles = [role for role in menu.roles() if role != menu.role(key)]
        frappe.db.delete("Custom DocPerm", {"parent": doctype, "role": ["in", stale_roles],
                                            "permlevel": 0})
    for key, (_feature, _legacy, _caps, writable, readable) in menu.CATALOG.items():
        role = menu.role(key)
        _ensure_role(role)
        lookup = ("ERP Company",) if key in menu.NON_BUSINESS else dependencies
        create_only = menu.CREATE_ONLY.get(key, ())
        for doctype in set(lookup + readable + writable + create_only):
            if frappe.db.exists("DocType", doctype):
                # 只建的表：读 + 建，不给写（单据里就地新建主档，改名 / 停用仍归主档那一页的岗位；12-10 走查 O2）
                _grant(doctype, role, write if doctype in writable else {**read, "create": 1} if doctype in create_only else read)
        if key in ("inventory", "stock-in", "stock-out", "stock-transfer", "stock-adjust", "stock-card", "stock-count", "warehouses"):
            _grant("ERP Stock Count Item", role, {"read": 1}, permlevel=1)
    # 按台记录：能读商品或库存的角色新旧两套都给读与导出（行仍按公司与仓过滤，`inventory.access.record_query`）。
    # 后加的表开户时老岗位角色与管理员拿不到，按 features.json 同一口径在这里补，已有站点迁移即生效。
    holders = {(menu.role(key), legacy) for key, (_f, legacy, _c, _w, readable) in menu.CATALOG.items()
               if set(menu.SERIALS) <= set(readable)}
    for role in sorted({name for pair in holders for name in pair} | {rules.ADMIN_ROLE}):
        _ensure_role(role)
        for doctype in menu.SERIALS:
            if frappe.db.exists("DocType", doctype):
                _grant(doctype, role, {**read, "report": 1, "export": 1})
    # 物料分类（11-01）：已有站点的管理员与老岗位角色开户时没有这张表，这里按 features.json 同一口径补（新建 / 改名的能力
    # 控制器再判：盘点岗只能建）
    if frappe.db.exists("DocType", "ERP Product Category"):
        for role, perms in ((rules.ADMIN_ROLE, write), ("ERP Products", write), ("ERP Stock", write),
                            ("ERP Purchase", read), ("ERP Sales", read), ("ERP Cashier", read)):
            if frappe.db.exists("Role", role):
                _grant("ERP Product Category", role, perms)
    # 部门主档（12-22）：不是买来的功能（菜单目录里没有功能码），`_grant_admin_opened` 不管它；管理员同公司资料一样能维护。
    # 行按公司过滤、写再按 `masters.departments.can_manage` 判（原生钩子）。勾了「部门」的菜单岗位上面的循环已发
    if frappe.db.exists("DocType", "ERP Department") and frappe.db.exists("Role", rules.ADMIN_ROLE):
        _grant("ERP Department", rules.ADMIN_ROLE, write)
    _grant_admin_opened(read, write, dependencies)
    # LINE 开关就是这个角色（团队管理逐人勾选），不带任何单据权限。
    _ensure_role(rules.LINE_ROLE)
    # 收款（11-11 / 11-14）：有「收款」权限的可读（行由 `collection.access` 按公司与看谁的过滤，用户 12-23）；写只走服务层
    _ensure_role(rules.COLLECTOR_ROLE)
    if frappe.db.exists("DocType", "ERP Collection"):
        # 用户 11-14：只有「收款」权限（收款岗位、管理员）看得到收款；11-11 发给销售岗位的读权限收回（行仍按 `collection.access` 过滤）
        frappe.db.delete("Custom DocPerm", {"parent": "ERP Collection", "role": ["in", ["ERP Sales", menu.role("sales")]],
                                            "permlevel": 0})
        for role in (rules.COLLECTOR_ROLE, rules.ADMIN_ROLE):
            if frappe.db.exists("Role", role):
                _grant("ERP Collection", role, {**read, "report": 1, "export": 1})
    own_rows()
    from pearnly_erp_portal.access.sharing import remove_legacy_shares

    remove_legacy_shares()
    frappe.clear_cache()


def own_rows():
    """只看自己的（用户 12-15）：`rules.PERSONAL` 几张表上，除主账号与「看全部记录」外每个岗位的权限行都勾原生 If Owner；「看全部记录」
    一行不带、能读能改不能建（建单仍要那个功能的岗位；收款只读，写只走服务层）。`_grant` 不看也不改 If Owner，所以放在全部授权之后；每次迁移照此补齐。
    开户与后开通功能时控制面在装好之后才给旧岗位建行（`ensure_feature_roles`），所以也挂在「租户就绪」上再补一遍。
    **不给任何人勾这个角色**：由各租户的主账号 / 管理员在团队管理里自己勾。"""
    _ensure_role(rules.ALL_RECORDS_ROLE)
    keep = [*rules.ADMIN_ROLES, rules.ALL_RECORDS_ROLE]
    grant = {"read": 1, "select": 1, "write": 1, "report": 1, "export": 1}
    for doctype in rules.PERSONAL:
        if frappe.db.exists("DocType", doctype):  # loop-query: 五张表
            _grant(doctype, rules.ALL_RECORDS_ROLE,  # loop-query: 五张表
                   {key: value for key, value in grant.items() if key != "write" or doctype not in rules.SERVICE_WRITTEN})
    for name in frappe.get_all("Custom DocPerm", pluck="name", filters={  # bounded: 五张表的岗位权限行
            "parent": ["in", rules.PERSONAL], "role": ["not in", keep], "permlevel": 0, "if_owner": 0}):
        frappe.db.set_value("Custom DocPerm", name, "if_owner", 1)  # loop-query: 只补还没勾的行，补过之后没有
    frappe.clear_cache()


def _grant_admin_opened(read, write, dependencies):
    """管理员拥有本租户已开通的全部功能（`rules.admin_held`，用户 11-15）：列表取数走原生 `frappe.get_list`，
    所以原生表权限也要跟上——已开通功能的每张表，管理员没有任何权限行的补一条（同那一页菜单岗位的读 / 写）。
    只补缺的、不改已有行：开户发的管理员权限（如公司资料可写）原样保留。已有行（自定义与标准两张表）循环外一次取回。"""
    from pearnly_core.shell import entitlements

    features = set(entitlements())
    wanted = {}
    for key, (feature, _legacy, _caps, writable, readable) in menu.CATALOG.items():
        if not feature or feature not in features:
            continue
        lookup = ("ERP Company",) if key in menu.NON_BUSINESS else dependencies  # 同上面菜单岗位的口径
        for doctype in set(lookup + readable + writable):
            perms = write if doctype in writable else read
            wanted[doctype] = write if wanted.get(doctype) == write else perms
    if not wanted:
        return
    names = sorted(wanted)
    present = set(frappe.get_all("DocType", filters={"name": ["in", names]}, pluck="name"))  # bounded: 菜单目录里的几张表
    held = {(row.parent, row.permlevel) for table in ("Custom DocPerm", "DocPerm")
            for row in frappe.get_all(table, filters={"parent": ["in", names], "role": rules.ADMIN_ROLE, "if_owner": 0},  # loop-query: 两张权限表各一次
                                      fields=["parent", "permlevel"], limit_page_length=len(names) * 4)}
    for doctype in names:
        if doctype in present and (doctype, 0) not in held:
            _grant(doctype, rules.ADMIN_ROLE, wanted[doctype])  # loop-query: 只补缺的表（菜单目录里那几张），补过之后迁移不再写
    # 盘点明细的账面数是 permlevel 1（同上面库存各页的菜单岗位）
    if "ERP Stock Count Item" in present and ("ERP Stock Count Item", 1) not in held:
        _grant("ERP Stock Count Item", rules.ADMIN_ROLE, {"read": 1}, permlevel=1)


def migrate_members():
    sync_roles()
    from pearnly_core.shell import entitlements

    features = set(entitlements())
    # 收款员不是旧的粗岗位（没有对应的菜单角色），迁移不摘它
    legacy = set(rules.FEATURE_ROLES.values()) - {rules.COLLECTOR_ROLE}
    users = set(frappe.get_all("Has Role", filters={"role": ["in", list(legacy)], "parenttype": "User"}, pluck="parent"))
    for name in users:
        user = frappe.get_doc("User", name)
        held = {row.role for row in user.roles}
        if name == "Administrator" or held.intersection(rules.ADMIN_ROLES):
            continue
        wanted = {menu.role(key) for key, spec in menu.CATALOG.items() if spec[1] in held and (not spec[0] or spec[0] in features)}
        wanted.update((menu.role("home"), menu.role("profile")))
        for row in list(user.roles):
            if row.role in legacy:
                user.roles.remove(row)
        for role in wanted - held:
            user.append("roles", {"role": role})
        user.save(ignore_permissions=True)
        frappe.clear_cache(user=name)
