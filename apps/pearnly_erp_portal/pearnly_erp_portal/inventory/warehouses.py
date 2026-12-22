"""仓库。**仓库属于公司**（官方也是这么分的：`Warehouse.company`），库存因此天然按公司分开 ——
`ERP Stock Balance` / `ERP Stock Movement` 都按仓库记账，不用再加一列。

**没有"默认仓"这个概念**（用户 2026-09-24："不要做默认仓，依赖的全部删掉"）：
仓库是"这家公司名下第几个仓"这样一份平铺的清单，哪张单据、哪台收银台用哪个仓，
一律**写在那个地方自己身上**（单据上的仓库字段、收银台的仓库字段）。

需要"随便给我一个仓"的地方（建单没写仓、出入库没选仓）只有一条兜底：
**这家公司只有一个启用的仓就用它；有多个就报错让你去选** —— 不替你猜一个，
那是"默认仓"换个名字。
"""

import frappe
from frappe import _

from pearnly_erp_portal.access import guard
from pearnly_erp_portal.masters import company as companies

DOCTYPE = "ERP Warehouse"
NOT_FOUND = "Warehouse not found"
NAME_REQUIRED = "A warehouse needs a name"

FIELDS = ("name", "warehouse_name", "warehouse_code", "company", "is_active", "note", "express_code")
# 没指定仓库、而这家公司又有多个仓时那句提示（不给隐式默认）。
WAREHOUSE_REQUIRED = "Pick a warehouse"
# 建仓必须挂在某家公司名下（用户 2026-09-24："没有绑定公司不可以建仓库"）。
COMPANY_REQUIRED = "A warehouse must belong to a company"
HAS_STOCK = "A warehouse with stock cannot be turned off"
# 接了 Express 的公司：仓库跟 Express 一一对应（主档同步按仓库码建 / 认领）；ERP 里新建的仓 Express 没有，单据写不进去（多仓闭环 P1，G15）
EXPRESS_FIRST = "Create the warehouse in Express, then use Sync Express on the company page"  # 同步后自动出现（主会话 10-27：写明下一步）
INACTIVE = "That warehouse is turned off"
CODE_TAKEN = "This warehouse code already exists"
CODE_LENGTH = 30


def company_of(name) -> str:
    """Authorize the company saved on a warehouse, independent of the active company.

    Historical documents and reversals use their saved warehouse, including an
    inactive one. New movements still pass through required() to check activity.
    """
    return companies.document_company(owner_of(name))


def owner_of(name) -> str:
    """仓库所属公司，不按当前账号核（系统路径用；用户路径用 `company_of`）。"""
    owner = frappe.db.get_value(DOCTYPE, name, "company") if name else None
    if not owner:
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    return owner


def resolve(value=None, *, create=False, company=None):
    """按名字取一个**已存在**的仓库（官方原生口径：仓库是主数据，不靠自由填写凭空长出来）。

    只有显式传 `create=True` 的调用方才允许按名字新建（开通/实验室造数据那些路径）。
    **留空不再等于"默认仓"**：这里只回 None，让调用方自己决定（大多数路径用 `required()`）。
    """
    company = companies.document_company(company)
    value = str(value or "").strip()
    if not value:
        return None
    if len(value) > 140:
        frappe.throw(_("Invalid value"))
    name = frappe.db.exists(DOCTYPE, value) or frappe.db.get_value(
        DOCTYPE, {"warehouse_name": value, "company": company}, "name")
    if name:
        row = frappe.db.get_value(DOCTYPE, name, ["is_active", "company"], as_dict=True)
        if not row or not row.is_active or row.company != company:
            # 别家公司的仓库、或已停用：**一律报错**。静默返回空会让单据落到"没有仓库"上，
            # 那种错很难查（货记到哪去了？）。只有"查不到这个名字"才允许当空处理。
            frappe.throw(_(NOT_FOUND))
        return name
    if not create:
        return None
    # Serialize catalog creation, then re-read after a competing transaction commits.
    frappe.db.sql("select name from `tabDocType` where name=%s for update", (DOCTYPE,))
    name = frappe.db.get_value(DOCTYPE, {"warehouse_name": value, "company": company}, "name")
    if name:
        return name
    doc = frappe.get_doc({"doctype": DOCTYPE, "warehouse_name": value, "company": company,
                          "is_active": 1})
    doc.insert(ignore_permissions=True)
    return doc.name


def sole(company=None) -> str | None:
    """这家公司**唯一**的那个启用仓；有多个或一个都没有时回 None。

    "唯一"是**事实判断**，不是标记：不存"谁是默认"这种配置位（那是"默认仓"换个名字）。
    """
    names = frappe.get_all(DOCTYPE, filters={"company": companies.document_company(company),
                                             "is_active": 1},
                           pluck="name", limit_page_length=2)
    return names[0] if len(names) == 1 else None


def main_of(company=None, *, include_inactive=False) -> str | None:
    """主仓 = 这家公司最先建的那个仓（开户自带；接了 Express 的公司第一次同步时它被认作 Express 主仓，`express.masters._warehouses`）。
    这是事实判断，不是「默认仓」配置位：默认收银台建时显式挂它（10-30：接 Express 的公司同步出 7 个仓，默认收银台留空、收银报没有仓），
    打印收货单的「คลังหลัก」也按它（含已停用的，`include_inactive`）。用户路径：公司按当前账号的可用范围核。"""
    return main_warehouse(companies.document_company(company), include_inactive=include_inactive)


def main_warehouse(company, *, include_inactive=False) -> str | None:
    """同 `main_of`，但**不按当前账号核公司**：给补丁、Express 同步这些系统路径用（10-30 事故：迁移以 Administrator 跑，
    Administrator 的可用范围只有启用的公司，testerp 有一家停用公司，补丁走到它报「Not permitted」、ERP 停服）。公司必须给。"""
    filters = {"company": company}
    if not include_inactive:
        filters["is_active"] = 1
    first = frappe.get_all(DOCTYPE, filters=filters, pluck="name", order_by="creation asc", limit_page_length=1)  # bounded: 最早一个
    return first[0] if first else None


def required(value=None, *, company=None) -> str:
    """建单/过账时取仓库：给了名字就用它（必须是这家公司启用着的仓）。

    没给就**只认"这家公司只有一个启用仓"这一种情况**，多个仓时明确报错让你去选 ——
    没有"默认仓"这种替你拿主意的东西（见本模块抬头）。
    """
    if str(value or "").strip():
        resolved = resolve(value, create=False, company=company)
        if not resolved:
            frappe.throw(_(NOT_FOUND))
        return resolved
    only = sole(company)
    if not only:
        frappe.throw(_(WAREHOUSE_REQUIRED))
    return only


def receiving(value=None, *, company=None) -> str:
    """**单据收发用哪个仓**：单据上明确的仓；没写时只认「这家公司只有一个启用仓」，多个就报错让人选（同 `required()`）。

    以前没写时落「卖货的那个仓」——那是服务端替人猜，多仓公司里货会静默落到收银台的仓（多仓闭环 G3，主会话 10-26 问 1：
    **预填**卖货仓、看得见可改，**服务端不兜底**）。卖货仓现在只作建议，由 :func:`prefill` 给界面和自动渠道
    （LINE / 识别收单）在建单时写到单上。
    """
    return required(value, company=company)


# 预填（多仓闭环 P1，G2–G4，主会话 10-26 问 1 / 问 2）：界面与自动渠道建单时建议一个仓，写在单上、看得见可改；服务端不再兜底。
PREFILL_CONTEXT, PREFILL_LAST, PREFILL_SELLING, PREFILL_SOLE = "context", "last", "selling", "sole"
INBOUND = ("purchase", "stock_in", "opening")  # 进货类：卖货仓只给它们当建议（问 1：进货就进卖货那个仓）
KINDS = INBOUND + ("sales", "stock_out", "count", "transfer", "stock_adjust")
LAST_KEY = "pearnly_last_warehouse"  # Frappe 原生 user default：{"单据类型:公司": 仓}（问 2：按人 + 单据类型 + 公司记）


def _last_choices(user=None) -> dict:
    import json

    try:
        value = json.loads(frappe.defaults.get_user_default(LAST_KEY, user=user) or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def prefill(kind, company=None, context=None) -> dict:
    """建议用哪个仓 → ``{"warehouse": 仓或空, "reason": 理由}``：来源（收银台 / 来源单据给的 ``context``）→ 本人上次在这家公司
    这种单据选的 → 卖货仓（只给进货类）→ 这家公司唯一的启用仓 → 空（必须选）。只建议启用着的本公司仓；不是公司默认仓。"""
    if kind not in KINDS:
        frappe.throw(_("Invalid value"))
    return prefill_for(kind, companies.document_company(company), context=context)


def _active_of(company) -> list:
    """给定公司的启用仓（不按当前账号取公司，同 :func:`names_of` 带公司时）。"""
    return frappe.get_all(DOCTYPE, filters={"company": company, "is_active": 1}, pluck="name",  # bounded: 一家公司的仓
                          order_by="creation asc", limit_page_length=0)


def prefill_for(kind, company, *, user=None, context=None) -> dict:
    """同 :func:`prefill`，公司已由调用方核过（网页：按本人可用范围；LINE 识别任务：收单时按发单人核过），这里不再按当前账号核。
    ``user``：按谁上次选的（默认当前账号）。``single``：这家公司只有一个启用仓（界面明细不出仓库栏，服务端自动取它，11-19）。"""
    if kind not in KINDS or not company:
        return {"warehouse": "", "reason": "", "single": False}
    active = set(_active_of(company))
    single = len(active) == 1
    if context and context in active:
        return {"warehouse": context, "reason": PREFILL_CONTEXT, "single": single}
    last = _last_choices(user).get(f"{kind}:{company}")
    if last in active:
        return {"warehouse": last, "reason": PREFILL_LAST, "single": single}
    if kind in INBOUND:
        shop = companies.terminal_warehouse(company)
        if shop in active:
            return {"warehouse": shop, "reason": PREFILL_SELLING, "single": single}
    if single:
        return {"warehouse": next(iter(active)), "reason": PREFILL_SOLE, "single": single}
    return {"warehouse": "", "reason": "", "single": single}


def remember(kind, warehouse, company=None) -> None:
    """记下本人在这家公司这种单据上选的仓（只作下次预填）。"""
    import json

    if kind not in KINDS or not warehouse:
        return
    company = companies.document_company(company)
    choices = _last_choices()
    if choices.get(f"{kind}:{company}") == warehouse:
        return
    choices[f"{kind}:{company}"] = warehouse
    frappe.defaults.set_user_default(LAST_KEY, json.dumps(choices, separators=(",", ":")))


@frappe.whitelist()
def api_prefill(kind=None, company=None, context=None):
    """界面建单时取建议仓（采购、销售、出入库、期初、盘点同一个）。"""
    if not any(guard.has(capability) for capability in ("stock.read", "purchase.read", "sales.read", "count.read")):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    from pearnly_erp_portal.masters import document_department

    company = companies.document_company(company)
    found = prefill(kind, company=company, context=context)
    # 单头「部门」同一次取回：这家公司有没有部门（没有就不出这一栏）、建议哪个（`masters.document_department`）
    return {**found, "departments": kind in document_department.PREFIXES and document_department.used(company),
            "department": document_department.offered(company, kind, warehouse=found["warehouse"]) or ""}


def code_of(row) -> str:
    """仓库编号（用户 10-29 批复 #3）：接了 Express 的仓就是 Express 仓库码；其余是手填的编号；都没有回空（页面显示系统号）。"""
    row = row or {}
    return (row.get("express_code") or row.get("warehouse_code") or "").strip()


def display_code(row) -> str:
    """仓库页「รหัสคลัง」那一栏显示的编号（`warehouses.js`）：Express 码 → 手填编号 → 系统号。
    收发存导出的仓标题、仓范围用同一个（主会话 11-09：不拿仓名顶替编号）。"""
    row = row or {}
    return code_of(row) or (row.get("name") or "").strip()


def label(row) -> str:
    """「编号 · 名称」（选择框、打印、报表同一个写法）；没编号就只写名称。"""
    row = row or {}
    return " · ".join(part for part in (code_of(row), (row.get("warehouse_name") or "").strip()) if part)


def matching(names, text) -> list:
    """这些仓里命中打的字的（保持原顺序；没打字原样）：引导卡、报表引导选仓同一份。字段同全部仓库搜索框（`search_rules`：名称、
    手填编号、Express 仓库码、记录号，几个词按顺序都要有），显示的「编号 · 名称」整串也比（以前按显示文字能搜到的照样搜到）。
    ``names`` 是调用方已按权限 / 公司取好的仓（一家公司的仓是有界小表）。"""
    from pearnly_erp_portal.masters import search_rules

    names = list(names)
    found = search_rules.words(" ".join(str(text or "").split()))
    if not found or not names:
        return names
    rows = frappe.get_all(DOCTYPE, filters={"name": ["in", names]},  # bounded: 调用方给的这几个仓
                          fields=list(search_rules.fields(search_rules.WAREHOUSE)), limit_page_length=len(names))
    hit = {row.name for row in rows
           if search_rules.row_matches(row, text, search_rules.WAREHOUSE) or search_rules.text_matches(label(row), found)}
    return [name for name in names if name in hit]


def _code(value, company, exclude=None) -> str:
    code = (value or "").strip()[:CODE_LENGTH]
    if code and frappe.db.exists(DOCTYPE, {"company": company, "warehouse_code": code,
                                           **({"name": ["!=", exclude]} if exclude else {})}):
        frappe.throw(_(CODE_TAKEN))
    return code


def create_warehouse(*, warehouse_name, note=None, company=None, is_active=True, warehouse_code=None) -> dict:
    """建一个仓。**必须明确挂在某家公司名下** —— 仓库属于公司（`Warehouse.company`），
    没有公司就没有归属，库存也就没法按公司分开算（用户 2026-09-24："没有绑定公司不可以建仓库"）。
    所以这里不再"没给就用当前公司"兜底：调用方（页面/建公司那一路）要把公司传进来。
    """
    guard.require("warehouses.manage")
    if not str(company or "").strip():
        frappe.throw(_(COMPANY_REQUIRED))
    company = companies.document_company(company)
    name = (warehouse_name or "").strip()
    if not name:
        frappe.throw(_(NAME_REQUIRED))
    from pearnly_erp_portal.express import push as express_push

    if express_push.linked(company):
        frappe.throw(_(EXPRESS_FIRST))
    if frappe.db.exists(DOCTYPE, {"warehouse_name": name, "company": company}):
        frappe.throw(_("This warehouse already exists"))
    doc = frappe.get_doc({"doctype": DOCTYPE, "warehouse_name": name, "company": company,
                          "warehouse_code": _code(warehouse_code, company),
                          "is_active": 1 if is_active in (True, 1, "1", "true") else 0,
                          "note": note})
    doc.insert()
    frappe.db.commit()
    return {"name": doc.name}


def ensure_for_company(company, name=None) -> str:
    """给某家公司配好**第一个**仓库：建公司时就走这条路 —— 有新名字就按它建，没有就用 `Main`。
    已存在同名（这家公司的）就直接用它。**只负责"这家公司至少有一个仓"，不设任何"默认"标记**。幂等。
    """
    wanted = (name or "").strip() or "Main"
    existing = frappe.db.get_value(DOCTYPE, {"company": company, "warehouse_name": wanted}, "name")
    if not existing:
        doc = frappe.get_doc({"doctype": DOCTYPE, "warehouse_name": wanted, "company": company,
                              "is_active": 1})
        doc.insert(ignore_permissions=True)
        existing = doc.name
    return existing


# 仓库页列头排序（列名 → 库里的列）。编号那一栏是几栏取第一个有的（:func:`display_code`），照同一个先后排；这一页只列一家公司，公司列不用排
SORT_FIELDS = {"warehouse_name": "warehouse_name", "display_code": "express_code", "note": "note", "is_active": "is_active"}


def list_warehouses(*, include_inactive=False, limit=50, company=None) -> list[dict]:
    guard.require("stock.read")
    filters = {"company": companies.document_company(company)}
    if not include_inactive:
        filters["is_active"] = 1
    return _listed(frappe.get_list(DOCTYPE, filters=filters, fields=list(FIELDS),
                                   order_by="warehouse_name asc",
                                   limit_page_length=int(limit)))


def page_warehouses(*, company=None, include_inactive=True, start=0, limit=20, search="", sort_by=None, sort_order=None) -> dict:
    """仓库页的一页 ``{items, total}``：服务端分页、搜索（字段同全部仓库搜索框 `masters.link_search`）、排序，同部门页
    （用户 12-22：仓库页也分页）。"""
    from pearnly_core.desk import list_filters
    from pearnly_erp_portal.access import listing
    from pearnly_erp_portal.masters import link_search

    guard.require("stock.read")
    filters = [["company", "=", companies.document_company(company)]]
    if not include_inactive:
        filters.append(["is_active", "=", 1])
    or_filters = link_search.or_filters(DOCTYPE, search)
    order = listing.order_by(sort_by, sort_order, SORT_FIELDS, "warehouse_name asc")
    if sort_by == "display_code":
        direction = "desc" if str(sort_order).lower() == "desc" else "asc"
        order = f"express_code {direction}, warehouse_code {direction}"
    rows = frappe.get_list(DOCTYPE, filters=filters, or_filters=or_filters, fields=list(FIELDS), order_by=order + ", name asc",
                           limit_start=max(int(start or 0), 0), limit_page_length=max(int(limit or 20), 1))
    return {"items": _listed(rows), "total": list_filters.count(DOCTYPE, filters, or_filters)}


def _listed(rows) -> list:
    # 每行带上**公司抬头**：仓库属于公司，界面上要看得见这个绑定（用户 2026-09-24：
    # "现在的仓库和公司数据是否联动"）—— 显示的是抬头，不是 `CO-00552`。
    names = {row["company"] for row in rows if row.get("company")}
    titles = {row["name"]: row["company_name"] for row in frappe.get_all(
        "ERP Company", filters={"name": ["in", sorted(names)]},
        fields=["name", "company_name"], limit_page_length=0)} if names else {}
    for row in rows:
        row["company_name"] = titles.get(row.get("company")) or row.get("company") or ""
        # 仓库页「รหัสคลัง」那一栏显示的编号由服务端给（主会话 11-09），与收发存导出同一个值
        row["display_code"] = display_code(row)
    return rows


def names_of(company=None, *, include_inactive=True) -> list:
    """某家公司名下的仓库名。库存/出入库/盘点都按仓库记账，所以"看这家公司的库存"
    就是"看这些仓库"；单据上没有 company 列的那些表靠它过滤（`warehouse in (...)`）。"""
    company = company or companies.active_company()
    filters = {"company": company}
    if not include_inactive:
        filters["is_active"] = 1
    return frappe.get_all(DOCTYPE, filters=filters, pluck="name", order_by="creation asc")


def scope_filter(company=None) -> dict:
    """列表用的"这家公司的仓库"过滤；一家仓库都没有时给一个匹配不到任何行的哨兵。"""
    names = names_of(company)
    return {"warehouse": ["in", names]} if names else {"warehouse": "__missing__"}


def update_warehouse(name, **changes) -> dict:
    guard.require("warehouses.manage")
    if not name or not frappe.db.exists(DOCTYPE, name):
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    doc = frappe.get_doc(DOCTYPE, name)
    if "warehouse_name" in changes:
        cleaned = (changes["warehouse_name"] or "").strip()
        if not cleaned:
            frappe.throw(_(NAME_REQUIRED))
        doc.warehouse_name = cleaned
    if "is_active" in changes:
        active = 1 if changes["is_active"] in (True, 1, "1", "true") else 0
        if doc.is_active and not active:
            # 仓里还有货就不能停，停了货就看不见、也卖不出去（G16）
            from pearnly_erp_portal.inventory import locations

            if locations.has_stock(doc.name):
                frappe.throw(_(HAS_STOCK))
        doc.is_active = active
    if "note" in changes:
        doc.note = changes["note"]
    if "warehouse_code" in changes and not doc.get("express_code"):
        # 接了 Express 的仓编号就是 Express 仓库码（只读，主档同步写）；其余公司内不重复、可空
        doc.warehouse_code = _code(changes["warehouse_code"], doc.company, exclude=doc.name)
    doc.save()
    frappe.db.commit()
    return {"name": doc.name}
