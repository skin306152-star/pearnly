"""收银台：**属于公司、卖这家公司某个仓库里的货**（官方 POS 配置也是这两样：
`company` + `warehouse`）。

所以一句话：收银台 = 某家公司的一台柜台，货从它指定的仓库出。班次、小票、库存因此都能
一路追到"哪家公司、哪个仓"。同一家公司有多台柜台时，`is_default` 记的是"先给哪一台"
（那是**默认收银台**，与"默认仓"无关 —— 后者这个概念已经删掉了）。
"""

import frappe
from frappe import _

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.inventory import warehouses
from pearnly_erp_portal.masters import company as companies

DOCTYPE = "ERP POS Terminal"
NOT_FOUND = "Terminal not found"
NAME_REQUIRED = "A terminal needs a name"
# 收银台没配卖货的仓、而这家公司又有多个仓时那句提示（没有"默认仓"可以兜）。
WAREHOUSE_REQUIRED = "This terminal has no warehouse; set one in the terminal settings"
FIELDS = ("name", "terminal_name", "company", "warehouse", "is_default", "is_active")


DEFAULT_SAVEPOINT = "erp_terminal_default"


def ensure_default(company=None, warehouse=None) -> str:
    """这家公司的**默认收银台**（没有就建一台）。

    ⚠️ 这里说的是"默认**收银台**"（同一家公司有多台柜台时先给哪一台），不是"默认仓" ——
    "默认仓"这个概念已经删掉了（用户 2026-09-24）。新建那台时把卖货的仓写成**显式的**：
    给了 `warehouse` 就用给的，没给就挂这家公司的**主仓**（最先建的那个，`warehouses.main_of`；10-30 起：
    接 Express 的公司同步出多个仓时原来留空，第一次收银就报没有仓）。一个仓都没有时才留空，卖货那条路明确报错（见 `place_of`）。
    """
    company = company or companies.active_company()
    existing = frappe.db.get_value(DOCTYPE, {"company": company, "is_default": 1}, "name")
    if existing:
        return existing
    # 先查再插（12-03 #11）：一家公司首次开班 / 卖货两个请求同时到，都看到「没有默认台」。默认台带唯一键 `default_key`（= 公司），
    # 后插的那个撞重复键 → 回到保存点，加锁读先插的那台（加锁读看得到别人刚提交的行）
    frappe.db.savepoint(DEFAULT_SAVEPOINT)
    try:
        any_terminal = frappe.db.get_value(DOCTYPE, {"company": company}, "name",
                                           order_by="creation asc")
        if any_terminal:
            frappe.db.set_value(DOCTYPE, any_terminal, {"is_default": 1, "default_key": company})  # overwrite-ok: 并发由唯一键 default_key 兜住，撞了回保存点读先到的
            return any_terminal
        # 默认收银台名按界面语言（录制问题 #5：泰语界面也叫「Counter 1」）。
        doc = frappe.get_doc({"doctype": DOCTYPE, "terminal_name": _("company.terminalDefaultName"),
                              "company": company,
                              "warehouse": warehouse or warehouses.main_of(company) or "",
                              "is_default": 1, "is_active": 1})
        doc.insert(ignore_permissions=True)
        return doc.name
    except Exception as error:
        if not companies.unique_clash(error):
            raise
        frappe.db.rollback(save_point=DEFAULT_SAVEPOINT)
        frappe.clear_messages()  # Frappe 撞唯一列时先弹过「必须唯一」
        return frappe.db.get_value(DOCTYPE, {"company": company, "is_default": 1}, "name", for_update=True)


def place_of(terminal_doc, *, company=None) -> str:
    """这台收银台**卖货的仓**：写在它自己身上的那一个。

    "自己没配就取默认仓"那条兜底已经删掉（用户 2026-09-24："不要做默认仓，依赖全部删掉"）。
    只剩一种例外：这家公司**只有一个仓** —— 那是唯一解，不算替谁拿主意。
    其余情况（没配 + 多个仓）明确报错，让用户去收银台上把仓配好。
    """
    explicit = str(terminal_doc.get("warehouse") or "").strip()
    if explicit:
        return warehouses.required(explicit, company=company or terminal_doc.get("company"))
    only = warehouses.sole(company or terminal_doc.get("company"))
    if not only:
        frappe.throw(_(WAREHOUSE_REQUIRED))
    return only


def _checked(terminal, company=None) -> str:
    row = frappe.db.get_value(DOCTYPE, terminal, ["company", "is_active"], as_dict=True)
    if not row or not row.is_active:
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    # 别家公司的收银台：不能拿来落单（货会记到别人账上）。
    if row.company != (company or companies.active_company()):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return terminal


def attach_main(company) -> list[str]:
    """这家公司没挂仓、或挂着已停用 / 不属于这家公司的仓的收银台，改挂主仓（10-30）。Express 主档同步之后调（同步会建仓、
    停用 Express 里删掉的仓），补丁里给存量补。主仓也没有时不动。回改了的收银台。
    系统路径：不按当前账号核公司（停用的公司也照补），用 `warehouses.main_warehouse`。"""
    main = warehouses.main_warehouse(company)
    if not main:
        return []
    active = set(frappe.get_all("ERP Warehouse", filters={"company": company, "is_active": 1}, pluck="name",  # bounded: 一家公司的仓
                                limit_page_length=0))
    changed = []
    for row in frappe.get_all(DOCTYPE, filters={"company": company}, fields=["name", "warehouse"],  # bounded: 一家公司的收银台
                              limit_page_length=0):
        if row.warehouse not in active:
            frappe.db.set_value(DOCTYPE, row.name, "warehouse", main)
            changed.append(row.name)
    return changed


def resolve(terminal=None, company=None) -> str:
    """写路径（开班、卖货）用：没给收银台就取默认那台，一台都没有就建一台（`ensure_default`）。"""
    if terminal:
        return _checked(terminal, company)
    return ensure_default(company)


def ensure_for_shift() -> str:
    """开班框打开时这家公司一台收银台都没有：按开班同一条规则（`resolve` → `ensure_default`）当场建出默认那台再列出来
    （11-17：开户自动建的默认公司、接 Express 的公司都没建收银台，开班框必填的「收银台」下拉没有选项，点不了开班）。
    写路径，只给 POST；判据同开班（``cashier.write``）。"""
    guard.require("cashier.write")
    name = resolve()
    frappe.db.commit()
    return name


def default_of(company=None) -> str | None:
    """这家公司的默认收银台，**只读**：标了默认的那台，没有就最早建的那台；一台都没有回 None。不建、不改标记。"""
    company = company or companies.active_company()
    return (frappe.db.get_value(DOCTYPE, {"company": company, "is_default": 1}, "name")
            or frappe.db.get_value(DOCTYPE, {"company": company}, "name", order_by="creation asc"))


def resolve_read(terminal=None, company=None) -> str | None:
    """读接口用的 `resolve`：给了收银台照样校验；没给只找现有的（`default_of`），**不建**。

    读接口多是 GET，Frappe 不提交 GET 请求：在这里建的收银台会被回滚，新开户第一次打开收银台时每次都白建一台
    （10-29 实测；`scripts/check-get-writes.py` 拦再犯）。建收银台只在开班、卖货这些写路径上（`resolve`）。
    """
    if terminal:
        return _checked(terminal, company)
    return default_of(company)


def list_terminals(*, include_inactive=False, limit=50, company=None) -> list[dict]:
    capability = next((cap for cap in ("cashier.read", "receipts.read", "shifts.read") if guard.has(cap)), "cashier.read")
    guard.require(capability)
    filters = {"company": companies.document_company(company)}
    if not include_inactive:
        filters["is_active"] = 1
    rows = frappe.get_list(DOCTYPE, filters=filters, fields=list(FIELDS),
                           order_by="is_default desc, terminal_name asc",
                           limit_page_length=int(limit))
    # 「这台收银台实际从哪个仓卖货」：自己配了就用它；没配、而这家公司只有一个仓时，
    # 那个唯一仓就是答案（唯一解，不是"默认仓"）—— 与卖货那条路（`place_of`）同一口径。
    # 列表接口只**读**、不写、不建。
    for row in rows:
        row["effective_warehouse"] = (row.get("warehouse")
                                      or warehouses.sole(row.get("company")) or "")
        row["effective_warehouse_name"] = frappe.db.get_value(
            "ERP Warehouse", row["effective_warehouse"], "warehouse_name") if row["effective_warehouse"] else ""
        # 开班/交班弹窗要显示「这家公司叫什么」给收银员看，编号（`CO-00552`）没人认。
        row["company_name"] = frappe.db.get_value(
            "ERP Company", row.get("company"), "company_name") or row.get("company") or ""
        # 「这家公司收哪几种钱」：收银台的付款方式面板、开班/交班那张对账表都照它给
        # （建公司时勾的那几种，见 `masters/company.payment_methods_of`）。
        row["payment_methods"] = companies.payment_methods_of(row.get("company"))
    return rows


def create_terminal(*, terminal_name, warehouse=None, is_default=False, company=None,
                    internal=False) -> dict:
    # `internal=True`：公司页那条路（判据是 `company.manage`，`masters/company` 建公司 / 存公司资料时带收银台）
    # —— 建公司时就要把收银台配好，那会儿不一定有人已经拿到收银岗位。
    if not internal:
        guard.require("cashier.manage")
    name = (terminal_name or "").strip()
    if not name:
        frappe.throw(_(NAME_REQUIRED))
    # 建公司时一次配齐要用它建属于**那家新公司**的收银台，所以公司要能显式给。
    company = companies.document_company(company)
    doc = frappe.get_doc({"doctype": DOCTYPE, "terminal_name": name,
                          "company": company,
                          "warehouse": warehouses.required(warehouse, company=company),
                          "is_default": 1 if is_default else 0, "is_active": 1})
    doc.insert()
    if doc.is_default:
        for other in frappe.get_all(DOCTYPE, filters={"company": company, "is_default": 1,
                                                      "name": ["!=", doc.name]}, pluck="name"):
            frappe.db.set_value(DOCTYPE, other, {"is_default": 0, "default_key": None})
    frappe.db.commit()
    return {"name": doc.name}


def names_in_company(company=None) -> list:
    """某家公司的收银台。班次表上没有公司/仓库列，所以班次的作用域靠这一份名单来收
    （`terminal in (...)`）。"""
    return frappe.get_all(DOCTYPE, {"company": companies.document_company(company)},
                          pluck="name", order_by="creation asc")


def scope_filter(company=None) -> dict:
    """列表用的"这家公司的收银台"过滤；一个都没有时给一个匹配不到任何行的哨兵。"""
    names = names_in_company(company)
    return {"terminal": ["in", names]} if names else {"terminal": "__missing__"}


def update_terminal(name, internal=False, **changes) -> dict:
    if not internal:
        guard.require("cashier.manage")
    if not name or not frappe.db.exists(DOCTYPE, name):
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    doc = frappe.get_doc(DOCTYPE, name)
    companies.document_company(doc.company)
    for field in ("terminal_name", "warehouse"):
        if field in changes:
            doc.set(field, changes[field])
    for field in ("is_default", "is_active"):
        if field in changes:
            doc.set(field, 1 if changes[field] in (True, 1, "1", "true") else 0)
    doc.save()
    frappe.db.commit()
    return {"name": doc.name}
