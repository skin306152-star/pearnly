"""公司：本租户自己的主体资料（抬头、税号、分支、联系方式、地址）。

用户 2026-09-23 先要"就一个公司就好了"，同一天又说"**我要做一租户多公司**" ——
一个租户可以有**多家**公司，各家的单据、仓库、库存互相分开。做法照官方（ERPNext）：

· **公司**就是这张表的一条记录（官方 `Company` 也是一个列表/树）；
· **当前公司**是用户默认值 `company`（`frappe.defaults.get_user_default`，官方同一个键），
  官方还会回落到 User Permission 里的默认公司；
· **公司之间的隔离**用官方的 `User Permission`（`allow=ERP Company`）—— 给某个用户指一家
  或几家，框架就按它过滤；没指就按"全部"（官方默认，员工要收窄就在团队页里勾）。

默认公司不存在时自动建一条，否则新租户一来就先看到空页面。
"""

from contextlib import contextmanager

import frappe
from frappe import _

from pearnly_core.desk import list_filters
from pearnly_erp_portal.access import guard, listing
from pearnly_erp_portal.masters import contracts, tax_ids

DOCTYPE = "ERP Company"
NOT_FOUND = "Company not found"
NAME_REQUIRED = "A company needs a name"
INVALID = "Invalid value"

# 「单号前缀」（doc_prefix）不在这里：编号规则是写死的（PE / SI / IR / IS / AD），这个字段从未接上，
# 用户 2026-09-28 定为隐藏（录制问题 #15）。库里的列与旧值保留，不读不写。
LIST_FIELDS = ("name", "company_name", "short_name", "tax_id", "branch", "vat_registered", "phone",
               "contact_person", "contact_email", "promptpay_id", "logo",
               "fiscal_year_start_month", "is_default", "is_active", "pos_enabled",
               "address", "note", "company_type", "express_enabled")

# 收银支持的四种收款方式（与 `cashier/contracts.py` 的 `PAYMENT_METHODS` 同一集合）。
# 新建公司默认四种全开（用户 2026-09-24："收款方式添加，默认给他几个字段"）——
# 泰国店里这四种就是常态，先给全、不需要的再勾掉。
POS_PAYMENT_METHODS = ("cash", "card", "promptpay", "transfer")

# 增值税登记户（主会话 10-25）：收银标价含税，登记户的小票逐行拆出税额（`cashier.vat`）。状态记在公司上：建公司 / 改税号时用
# 税务局查过的结果（`rd` 缓存，查询按钮查过就有）；还不知道的，第一次写收银日汇总时在单据上问一次（Express 选一次卡片），记在这里。
VAT_YES, VAT_NO = "yes", "no"
VAT_STATES = (VAT_YES, VAT_NO)

# 公司类型（用户 10-29）：一套通用界面按公司设定显示。按台管理只对汽车 / 手机电器类型的公司生效，普通公司下商品的
# 按台标志一律不理会（不改数据）；类型 → 按台号码种类（车 = 车架号 / 发动机号 / 颜色，手机电器 = 序列号）。
GENERAL = "general"
UNIT_KINDS = {"vehicle": "vehicle", "device": "device"}
COMPANY_TYPES = (GENERAL, *UNIT_KINDS)

def _get(name):
    if not name or not frappe.db.exists(DOCTYPE, name):
        frappe.throw(_(NOT_FOUND), frappe.DoesNotExistError)
    return frappe.get_doc(DOCTYPE, name)


def company_type(company) -> str:
    value = frappe.db.get_value(DOCTYPE, company, "company_type") if company else None
    return value if value in COMPANY_TYPES else GENERAL


def unit_tracking(company) -> bool:
    """这家公司按不按台管理：只看公司类型（普通公司一律不按台，商品上的按台标志不理会、也不改）。"""
    return company_type(company) in UNIT_KINDS


DEFAULT_SAVEPOINT = "erp_company_default"


def ensure_default() -> str:
    """默认公司：没有就在第一次需要时建一条空档，资料页才有东西可填。"""
    from pearnly_erp_portal.pearnly_erp_portal.doctype.erp_company.erp_company import DEFAULT_KEY

    existing = frappe.db.get_value(DOCTYPE, {"is_default": 1}, "name")
    if existing:
        return existing
    # 先查再插（12-03 #11）：全站首次两个请求同时到，都看到「没有默认公司」。默认公司带唯一键 `default_key`，后插的撞重复键 →
    # 回到保存点，加锁读先插的那家（加锁读看得到别人刚提交的行）
    frappe.db.savepoint(DEFAULT_SAVEPOINT)
    try:
        any_company = frappe.db.get_value(DOCTYPE, {}, "name", order_by="creation asc")
        if any_company:
            frappe.db.set_value(DOCTYPE, any_company, {"is_default": 1, "default_key": DEFAULT_KEY})  # overwrite-ok: 并发由唯一键 default_key 兜住
            frappe.cache.delete_key("bootinfo")  # set_value 不走 on_change，公司清单缓存要自己清
            return any_company
        doc = frappe.get_doc({"doctype": DOCTYPE, "company_name": frappe.conf.get("pearnly_company_name")
                              or "My Company", "is_default": 1, "is_active": 1})
        doc.insert(ignore_permissions=True)
        ensure_warehouse(doc.name)  # 开户自动建的公司同样「至少一个仓」（生产 gize 开户后 0 个仓，10-29）
        return doc.name
    except Exception as error:
        if not unique_clash(error):
            raise
        frappe.db.rollback(save_point=DEFAULT_SAVEPOINT)
        frappe.clear_messages()  # Frappe 撞唯一列时先弹过「必须唯一」
        return frappe.db.get_value(DOCTYPE, {"is_default": 1}, "name", for_update=True)


def unique_clash(error) -> bool:
    """撞了唯一索引（默认台 / 默认公司的 ``default_key``，12-03 #11）：锁定版本 Frappe 16.33 ``db_insert`` 对非主键的唯一列抛
    ``UniqueValidationError``（先 msgprint），``frappe.db.set_value`` 原样抛数据库的 1062；主键撞了才是 ``DuplicateEntryError``。"""
    if isinstance(error, (frappe.UniqueValidationError, frappe.DuplicateEntryError)):
        return True
    try:
        return bool(frappe.db.is_unique_key_violation(error))
    except Exception:  # noqa: BLE001 — 认不出就不当撞键
        return False


def ensure_warehouse(company) -> str | None:
    """这家公司还没有仓时建一个（同「新建公司」表单：同一段 `_create_warehouses`、同一个默认仓名，按站点语言）。
    勾了「接 Express」或已连上 Express 的不建：仓库以 Express 主档同步为准。回建了的仓，没建回 None。"""
    from pearnly_erp_portal.express import push as express_push

    if not company or frappe.db.exists("ERP Warehouse", {"company": company}):
        return None
    if frappe.db.get_value(DOCTYPE, company, "express_enabled") or express_push.connected(company):
        return None
    lang = frappe.db.get_single_value("System Settings", "language") or frappe.local.lang
    return _create_warehouses(company, _("company.warehouseDefaultName", lang=lang), None)[0]["name"]


# ── 公司作用域（当前公司 / 能用哪些公司 / 切换）───────────────────────────────

def allowed_companies(user=None) -> list:
    """当前用户能用哪些公司：有 User Permission 就按它（官方隔离件），否则全部启用的。

    顺序把默认公司排前面，这样"没选过"的人拿到的就是租户的默认那家。
    """
    user = user or frappe.session.user
    order_by = "is_default desc, company_name asc"
    if user == "Administrator":
        rows = frappe.get_all(DOCTYPE, {"is_active": 1}, ["name"], order_by=order_by)
        return [row["name"] for row in rows]
    permitted = frappe.get_all("User Permission", filters={"user": user, "allow": DOCTYPE},
                               pluck="for_value")
    if permitted:
        rows = frappe.get_all(DOCTYPE, {"name": ["in", permitted], "is_active": 1}, ["name"], order_by=order_by)
        return [row["name"] for row in rows]
    rows = frappe.get_all(DOCTYPE, {"is_active": 1}, ["name"], order_by=order_by)
    return [row["name"] for row in rows]


# 请求内的临时当前公司（盘点 2026-11-08 ①，主会话选 A）：CC 工具执行时按对话挂的那家（`masters.cc_tools.acting_filed`，共用层
# `pearnly_assistant_tool_context`），ERP 所有按当前公司取数的服务（库存、物料、盘点、单据……）自动跟着走，不再逐个函数加参数。
# 只放在 frappe.local（这一个请求 / 任务里），只认这个人可用的公司，`acting` 退出时一定还原；排到后台的任务另起 frappe.local，带不过去。
_ACTING = "pearnly_erp_acting_company"


@contextmanager
def acting(company, user=None):
    """这段代码里 ``user`` 的当前公司临时当成 ``company``（空 = 不改）；不在本人可用公司里的拒（PermissionError）。可嵌套，退出还原上一层。"""
    user = user or frappe.session.user
    company = str(company or "").strip()
    if company and company not in allowed_companies(user):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    previous = getattr(frappe.local, _ACTING, None)
    if company:
        setattr(frappe.local, _ACTING, (user, company))
    try:
        yield company or None
    finally:
        setattr(frappe.local, _ACTING, previous)


# 页面级当前公司（线上 6，11-15）：LINE 卡片「编辑」打开别家公司的单时，那一页发出的请求都带这个头（前端
# `company-menu.js` 的 `p.page_company`），本请求的当前公司就是它——同 CC 的 `acting`，只在这一个请求里、不写用户默认值，所以网页
# 别处与别的标签页的当前公司不变。头是客户端给的：只认本人（会话用户）可用的公司，别的一律拒（:func:`active_company`）；只有本函数读它，
# Cowork / DMS / 控制面不读；后台任务没有请求、读不到它（排到后台的要用公司的，调用方显式把公司带进任务参数）。
PAGE_HEADER = "X-Pearnly-Company"


def page_company(user=None) -> str:
    """本请求带的页面级公司（没带、不是 HTTP 请求、问的不是会话用户本人时回空串）。"""
    if not getattr(frappe.local, "request", None):
        return ""
    if (user or frappe.session.user) != frappe.session.user:
        return ""
    return str(frappe.get_request_header(PAGE_HEADER) or "").strip()[:140]


def active_company(user=None) -> str:
    """当前公司。官方口径：用户默认值 `company`（没设就看 User Permission 的默认那条），
    再回落租户的默认公司；都不行就报错，不猜一个出来。CC 工具执行期间是对话挂的那家（`acting`）。
    """
    user = user or frappe.session.user
    allowed = allowed_companies(user)
    if not allowed:
        frappe.throw(_("No company is available for this account"), frappe.PermissionError)
    acting_now = getattr(frappe.local, _ACTING, None)
    if acting_now and acting_now[0] == user:
        if acting_now[1] in allowed:
            return acting_now[1]
        frappe.throw(_("Not permitted"), frappe.PermissionError)  # 中途被收回了这家公司：不回落到别家
    page = page_company(user)
    if page:
        if page in allowed:
            return page
        frappe.throw(_("Not permitted"), frappe.PermissionError)  # 请求头是客户端给的：不是本人可用的就拒，不回落
    return _chosen(user, allowed)


def selected_company(user=None) -> str:
    """本人选着的那家：不看 CC 对话、也不看请求头带的页面级公司（没登录就能调的导出下载口用，那里的请求头不可信）。"""
    user = user or frappe.session.user
    allowed = allowed_companies(user)
    if not allowed:
        frappe.throw(_("No company is available for this account"), frappe.PermissionError)
    return _chosen(user, allowed)


def _chosen(user, allowed) -> str:
    """用户默认值里那家，不在可用的里面就取第一家。"""
    from frappe.defaults import get_user_default
    from pearnly_core.account import user_defaults

    # 先读已提交的那一行（`user_defaults.current`）：Frappe 的默认值缓存会被并发请求回填旧值（主会话 11-15「设为当前」间歇不生效）
    chosen = user_defaults.current("company", user) or get_user_default("company", user) or frappe.db.get_default("company")
    if chosen in allowed:
        return chosen
    return allowed[0]


def company_options(user=None) -> list:
    """切换公司要的那份清单：名字 + 抬头 + 是不是当前这家。"""
    user = user or frappe.session.user
    current = active_company(user)
    rows = frappe.get_all(DOCTYPE, {"name": ["in", allowed_companies(user)]},
                          ["name", "company_name", "short_name", "tax_id", "branch"],
                          order_by="is_default desc, company_name asc")
    # 税号 + 分店给切换公司的搜索用（按账套自动建公司后一个租户几十家，10-24）
    out = [{"name": row["name"], "company_name": row["company_name"] or row["name"],
            "short_name": row["short_name"] or "", "tax_id": row["tax_id"] or "", "branch": row["branch"] or "",
            "is_current": row["name"] == current}
           for row in rows]
    # 当前这家接没接 Express（只算当前这一家，不逐家查）：接了的期初从 Express 读回，库存页不给期初入口（出入库第一期）
    from pearnly_erp_portal.express import push as express_push
    from pearnly_erp_portal.inventory import warehouses
    from pearnly_erp_portal.masters import departments, document_department

    for row in out:
        if row["is_current"]:
            row["express_linked"] = express_push.linked(row["name"])
            # 接过 Express（同步落过库）：列表照常出 Express 列，断开后已写 / 已断开的单照样看得见
            row["express_used"] = bool(frappe.db.get_value(DOCTYPE, row["name"], "express_book"))
            # 有启用的部门：采购 / 销售 / 出入库列表出「部门」列与筛选
            row["departments"] = document_department.used(row["name"])  # loop-query: 只算当前这一家
            # 部门归账本管（Express / MR.ERP）：部门选择框不出「新建」、部门页不给改名（服务端各自再拒）
            row["departments_managed"] = departments.ledger_managed(row["name"])  # loop-query: 只算当前这一家
            # 仓库归哪种账本管（同上）：``express`` / ``mrerp``，空串 = 自己建
            row["warehouses_ledger"] = warehouses.ledger_of(row["name"])  # loop-query: 只算当前这一家
            # 页面按当前公司的类型显示按台管理（`p.unit_tracking`）
            row["company_type"] = company_type(row["name"])
    return out


def set_active_company(name, user=None) -> dict:
    """切换当前公司：官方做法就是写用户默认值（谁都能切自己那一份，不用管理员）。"""
    user = user or frappe.session.user
    name = str(name or "").strip()
    if name not in allowed_companies(user):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    from pearnly_core.account import user_defaults

    frappe.defaults.set_user_default("company", name, user)
    # 换了值的提交后清缓存由 `user_defaults.after_write` 钩子管；没换值（库里已是它）时 Frappe 不清，之前被并发回填的旧值就一直
    # 卡着（主会话 11-15「点 3 次只第一次生效」）：这里当场清、提交后再清一次
    user_defaults.refresh(user)
    return {"company": name, "company_name": frappe.db.get_value(DOCTYPE, name, "company_name")}


# ── 收银台开关（公司级）──────────────────────────────────────────────────────
#
# 用户 2026-09-24："新增是否启用 POS 收银台 …… 不勾选就不显示 pos、记录、交接班，
# 以及团队管理里的收银"。所以这一位决定的不是"某台机器"，而是**这家公司做不做收银**：
# 关掉之后入口（侧栏那三页）、岗位（团队页的"收银"）、服务端能力（`cashier.*`）一起收。
#
# 判据一律在服务端（菜单显隐只是减负）：`require_pos()` 挂在收银域每个入口上。

def pos_enabled(company=None, user=None) -> bool:
    """这家公司有没有开收银台（没给公司就按"当前公司"）。"""
    try:
        name = document_company(company, user)
    except Exception:
        return False
    return bool(frappe.db.get_value(DOCTYPE, name, "pos_enabled"))


def pos_enabled_any(user=None) -> bool:
    """这个账号**能用**的公司里，有任意一家开了收银台。

    侧栏那三页、团队页的"收银"岗位都看它：一个租户里只要还有一家公司做收银，
    入口与岗位就该在（进哪一家由当前公司决定）。
    """
    user = user or frappe.session.user
    names = allowed_companies(user)
    if not names:
        return False
    return bool(frappe.db.get_value(DOCTYPE, {"name": ["in", names], "pos_enabled": 1}, "name"))


def require_pos(company=None, user=None) -> str:
    """收银域的每个入口都先过这一关：这家公司没开收银台就拒绝。回公司名。"""
    name = document_company(company, user)
    if not pos_enabled(name, user):
        frappe.throw(_("The cashier is not enabled for this company"), frappe.PermissionError)
    return name


def payment_methods_of(company=None, user=None) -> list:
    """这家公司收银收哪几种钱（建公司时勾的那几种；老公司由迁移补成四种全开）。

    回的是**服务端 key**（cash/card/promptpay/transfer，见 `cashier/contracts.py`），
    界面文案由各自的词条表翻。
    """
    return configured_payment_methods(document_company(company, user))


def configured_payment_methods(company) -> list:
    """同上，但不按当前账号核公司范围：给已经取到手的单据（班次 / 收银台）读它那家公司的配置。"""
    rows = frappe.get_all("ERP Company Payment Method", filters={"parent": company or ""},
                          pluck="method", order_by="idx asc")
    return [m for m in rows if m] or list(POS_PAYMENT_METHODS)


def document_company(value=None, user=None) -> str:
    """单据上的公司：给了就用给的（必须在可用范围内），没给就用当前公司。"""
    user = user or frappe.session.user
    value = str(value or "").strip()
    if not value:
        return active_company(user)
    if value not in allowed_companies(user):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return value


def scope(user=None) -> dict:
    """列表/汇总的默认过滤：只看当前公司。与 `guard.scope_filters(单据类型)`（默认全部，岗位勾了只看自己的才只看本人）叠着用。"""
    return {"company": active_company(user)}


def for_document(name) -> dict:
    """单据抬头那一块：给了公司名就取它，没有就取默认公司（导出件/打印用）。"""
    target = str(name or "").strip()
    if not target or not frappe.db.exists(DOCTYPE, target):
        target = ensure_default()
    doc = frappe.get_doc(DOCTYPE, target)
    return doc.as_dict()


# 公司按 Express 账套自动建（一个事务所可以有几百家）：列表页按页取、服务端排序
COMPANY_SORT = {field: field for field in ("company_name", "short_name", "tax_id", "phone", "is_active")}


FIRST_MAX = 20  # 「从连接添加」一次加的几家排在最前（主会话 11-15：添加后定位到新公司）


def list_companies(*, include_inactive=False, limit=50, start=0, sort_by=None, sort_order=None, first=None) -> list[dict]:
    """``first``：刚从连接添加的几家（公司编号），排在列表最前；其余照排序分页（总数不变）。"""
    guard.require("company.read")
    filters = {} if include_inactive else {"is_active": 1}
    if isinstance(first, str):
        first = frappe.parse_json(first) if first.strip().startswith("[") else [part for part in first.split(",") if part]
    first = [str(name) for name in (first or [])][:FIRST_MAX]
    start, limit = int(start or 0), int(limit)
    order_by = listing.order_by(sort_by, sort_order, COMPANY_SORT, "is_default desc, company_name asc")
    if not first:
        return frappe.get_list(DOCTYPE, filters=filters, fields=list(LIST_FIELDS), order_by=order_by,
                               limit_start=start, limit_page_length=limit)
    fresh = frappe.get_list(DOCTYPE, filters={**filters, "name": ["in", first]}, fields=list(LIST_FIELDS),
                            order_by=order_by, limit_page_length=len(first))
    head = fresh[start:start + limit]
    rest = frappe.get_list(DOCTYPE, filters={**filters, "name": ["not in", [row["name"] for row in fresh] or [""]]},
                           fields=list(LIST_FIELDS), order_by=order_by,
                           limit_start=max(0, start - len(fresh)), limit_page_length=limit - len(head))
    return head + rest


def count_companies(*, include_inactive=False) -> int:
    guard.require("company.read")
    filters = {} if include_inactive else {"is_active": 1}
    return list_filters.count(DOCTYPE, filters)


def create_company(*, company_name, warehouse_name=None, warehouses=None, terminals=None,
                   payment_methods=None, **fields) -> dict:
    """新建一家公司，**一次把主档配齐**（用户 2026-09-24："新建公司可以把有些主档全部配齐
    …… 仓库可以加多个，收银台也是 …… 第一次配好后后面的数据就能打通了"）。

    传进来的形状（都可选，缺了就按最小可用配）：

    · `warehouses`：仓库名列表，**可以多个**；第一个（或 `warehouse_name`）就是这家公司最先
      建的那个仓（"默认仓"那一套本轮已经删掉，这里只是"先建哪个"）。
    · `terminals`：收银台列表 `[{terminal_name, warehouse}]`，**可以多台**；`warehouse` 指
      上面某个仓库名（给了就用它，没给就用第一个仓）。**收银台卖货的仓是显式写上去的**。
    · `payment_methods`：这家公司收哪几种钱（`cash/card/promptpay/transfer` 里挑）；
      不给就四种全开（泰国店里的常态）。
    · `pos_enabled`：这家公司做不做收银，走 `fields`（`_apply`）。
    """
    guard.require("company.manage")
    name = contracts.clean(company_name, contracts.MAX_NAME)
    if not name:
        frappe.throw(_(NAME_REQUIRED))
    doc = frappe.get_doc({"doctype": DOCTYPE, "company_name": name, "is_active": 1,
                          "pos_enabled": 1})
    _apply(doc, fields)
    doc.insert()
    if "pos_enabled" not in fields:
        doc.pos_enabled = 1                    # 新公司默认做收银，不要的再勾掉

    made = _create_warehouses(doc.name, warehouse_name, warehouses)
    if not made:
        frappe.throw(_("A company needs at least one warehouse"))
    places = {row["warehouse_name"]: row["name"] for row in made}
    counters = _create_terminals(doc.name, terminals, made[0]["name"], places)
    _apply_payment_methods(doc, payment_methods)
    frappe.db.commit()
    return {"name": doc.name, "warehouse": made[0]["name"], "warehouses": made,
            "terminals": counters,
            "payment_methods": [row.method for row in doc.get("payment_methods") or []]}


def _as_list(value) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = frappe.parse_json(value) if value.strip().startswith("[") else value.split("\n")
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _create_warehouses(company: str, first_name, extra) -> list[dict]:
    """把表单上那几行仓库建出来（**可以多个**，按给的顺序）。

    第一行（或单独给的 `warehouse_name`，都没有就 `Main`）走 `ensure_for_company`：
    它会复用同名仓，保证"这家公司至少有一个仓"。其余按名字建，重名就复用。
    """
    from pearnly_erp_portal.inventory import warehouses

    names = [str(row or "").strip() for row in _as_list(extra)]
    first = str(first_name or "").strip() or (names[0] if names else "Main")
    made = []
    first_id = warehouses.ensure_for_company(company, first)
    made.append({"name": first_id,
                 "warehouse_name": frappe.db.get_value("ERP Warehouse", first_id, "warehouse_name")})
    for wanted in [row for row in names if row and row != first]:
        existing = frappe.db.get_value("ERP Warehouse",
                                        {"company": company, "warehouse_name": wanted}, "name")
        if existing:
            made.append({"name": existing, "warehouse_name": wanted})
            continue
        doc = frappe.get_doc({"doctype": "ERP Warehouse", "warehouse_name": wanted,
                              "company": company, "is_active": 1})
        doc.flags.company_setup = True  # 建公司时给的那几个仓（同 `warehouses.ensure_for_company`）
        doc.insert(ignore_permissions=True)
        made.append({"name": doc.name, "warehouse_name": wanted})
    return made


def _create_terminals(company: str, rows, first_warehouse: str, places: dict) -> list[str]:
    """新建公司表单上那几台收银台（**可以多台**）。

    一台都没给就老实建一台（那是以前 `terminals.ensure_default` 懒建的位置）——
    收银台没有仓就卖不了货，所以它身上那个仓必须是**显式**的。
    """
    from pearnly_erp_portal.cashier import terminals

    wanted = _as_list(rows)
    if not wanted:
        return [terminals.ensure_default(company, warehouse=first_warehouse)]
    made = []
    for index, row in enumerate(wanted):
        if not isinstance(row, dict):
            row = {"terminal_name": row}
        label = str(row.get("terminal_name") or "").strip()
        if not label:
            continue
        place = places.get(str(row.get("warehouse") or "").strip()) or first_warehouse
        result = terminals.create_terminal(terminal_name=label, warehouse=place,
                                          is_default=index == 0, company=company)
        made.append(result["name"])
    return made or [terminals.ensure_default(company, warehouse=first_warehouse)]


def _apply_payment_methods(doc, methods) -> None:
    """这家公司收哪几种钱。空 = 四种全开，与 `payment_methods_of` 同一口径。"""
    wanted = [str(row or "").strip() for row in _as_list(methods)] or list(POS_PAYMENT_METHODS)
    doc.set("payment_methods", [])
    for key in POS_PAYMENT_METHODS:            # 按固定顺序落行：前后端看到的顺序一致
        if key in wanted:
            doc.append("payment_methods", {"method": key, "label": key})
    doc.save(ignore_permissions=True)


def get_profile(name=None) -> dict:
    """公司资料：不带名字就是默认公司。

    多回两个判据给页面用，前端不再复刻一份角色清单：

    · `can_write`：能不能改这张资料（服务端 `company.manage`）；
    · `can_lookup`：能不能按税号查泰国税务局（服务端 `tax.lookup`，与供应商/
      客户两页同一个能力码）—— 没这个能力的岗位那边不出现那颗按钮。
    """
    guard.require("company.read")
    doc = _get(document_company(name))
    payload = {field: doc.get(field) for field in LIST_FIELDS}
    payload["can_write"] = guard.has("company.manage")
    # 接了 Express 的公司：名称、地址、电话以 Express 为准，页面只读（服务端由 `express.locks` 拦）
    payload["express_locked"] = bool(doc.get("express_book"))
    payload["can_lookup"] = guard.has("tax.lookup")
    # 收银那一节：这家公司收哪几种钱、有哪几台收银台、以及"能不能改"。
    # 收发银台的管理判据放在**公司**这一侧（`company.manage`）—— 建公司时就要配，
    # 而那时不一定有人已经拿到收银岗位（见 `create_company`）。
    payload["payment_methods"] = [row.method for row in doc.get("payment_methods") or []]
    payload["terminals"] = terminals_of(doc.name)
    payload["can_manage_pos"] = guard.has("company.manage")
    # 这家公司接了 Express 账本（CC 桌面版报过它的账套）：管理员可在这一屏手动同步主档与库存（`express.api.sync_company`）
    from pearnly_erp_portal.express import push as express_push

    payload["company_type"] = company_type(doc.name)
    # 接 Express（用户 10-29）：不勾 = 普通 ERP；勾了未连上只给连接引导；连上（CC 桌面版报过它的账套）才有同步与推送。
    # 已连上的不能直接取消，要先「断开」（`disconnect_express`）。
    payload["express_connected"] = express_push.connected(doc.name)
    # 一节的标题分本地 / 云端（12-16 用户：涉及 Express 的地方都要分清）：按报账套的电脑来源，未连上时按本地
    payload["express_source"] = express_push.source(doc.name) if payload["express_connected"] else "local"
    payload["can_sync_express"] = guard.has("team.manage") and express_push.linked(doc.name)
    if payload["can_sync_express"]:
        # 同步在后台做：最近一次的账套、时间、状态与失败原因（`express.masters._record`）给这一屏显示
        payload["express"] = {field: doc.get(field) for field in
                              ("express_book", "express_synced_at", "express_sync_state", "express_sync_note",
                               "express_sync_computers")}
        # 同期几份账套没选过（主档同步停在这里）：给可选的几份，公司页选一次（`express.masters.choose_book`）
        from pearnly_erp_portal.express import target as express_target

        asked = express_target.masters_choice(doc.as_dict(), frappe.utils.nowdate())
        payload["express"]["book_options"] = asked["options"] if asked else []
        if doc.get("express_synced_at"):
            # 原生日期时间控件只认到秒：带微秒的值会弹「必须采用格式」（10-24 测试机）
            payload["express"]["express_synced_at"] = frappe.utils.get_datetime(doc.express_synced_at).strftime("%Y-%m-%d %H:%M:%S")
        # Express 自己对不上的存货（全仓结存 ≠ 各仓合计，`express.masters.stock_differences`）：只列不拦
        payload["express"]["stock_differences"] = frappe.parse_json(doc.get("express_stock_diffs") or "[]") or []
        # 还没写进 Express 的退货小票张数（「待写退货」：退货单在排队、等原日汇总写入或停下，B3b）
        from pearnly_erp_portal.express import pos_day

        payload["express"]["pending_refunds"] = pos_day.pending_refunds(doc.name)
    # MR.ERP 一节（开关开着、ERP 管理员、没接 Express、站点有 MR.ERP 主连接才有；`mrerp.catalog.company_view`）
    from pearnly_erp_portal.mrerp import catalog as mrerp_catalog

    mrerp_view = mrerp_catalog.company_view(doc.name)
    if mrerp_view is not None:
        if mrerp_view["linked"]:
            # 这家 MR.ERP 公司的各年度账套（各年度归一家、按单据日期选那一本；期间读不到的页面标「—」）
            mrerp_view["books"] = [{key: book[key] for key in ("key", "label", "period_start", "period_end")}
                                   for book in mrerp_catalog.books_of(doc.name)]
            # 主档整读（`mrerp.masters`，与 Express 同一组状态字段）：状态、最近一次时间与原因，公司页 MR.ERP 一节显示
            mrerp_view.update(sync_state=doc.get("express_sync_state") or "", sync_note=doc.get("express_sync_note") or "",
                              synced_at=frappe.utils.get_datetime(doc.express_synced_at).strftime("%Y-%m-%d %H:%M:%S")
                              if doc.get("express_synced_at") else "")
        payload["mrerp"] = mrerp_view
    return payload


def terminals_of(company=None) -> list[dict]:
    """这家公司的收银台（公司页「收银台」那一节；只要 `company.read` 就看得见）。

    收银台卖货的仓在 `warehouse` / `warehouse_name` 上 —— 它就是这家公司做收银时的
    "货从哪个仓出"，是显式值（"默认仓"那一套已经删掉了）。
    """
    guard.require("company.read")
    name = document_company(company)
    rows = frappe.get_list("ERP POS Terminal", filters={"company": name},
                           fields=["name", "terminal_name", "warehouse", "is_default", "is_active"],
                           order_by="is_default desc, terminal_name asc", limit_page_length=0)
    for row in rows:
        row["warehouse_name"] = frappe.db.get_value(
            "ERP Warehouse", row.get("warehouse"), "warehouse_name") or row.get("warehouse") or ""
    return rows


def selling_warehouse(company=None) -> str | None:
    """这家公司**卖货的那个仓** = 收银台上配的那个仓（一个店一个仓）。

    为什么要有这一位：收银台卖货是从它自己的仓扣的，进货/出入库如果还按商品上那个遗留的
    "默认仓"落货，两边就是两个仓 —— 卖货仓一路负库存、成本立不起来，收发存报表的金额列
    自然一直是空的（用户 2026-09-24 实测报的就是这个："退货退款作废后的物料仓库数量、金额，
    以及收发存报表，数据要关联上，不要只顾 POS 这边"）。他的口径是"**进货就进卖货那个仓**"。

    口径与 `cashier.terminals.place_of` 一致：只认收银台自己身上写着的仓，不猜。
    多台启用收银台指向**不同**的仓时不替谁拿主意，回 None，由调用方按"唯一的仓 / 报错"处理。
    """
    return terminal_warehouse(document_company(company))


def terminal_warehouse(name) -> str | None:
    """同 :func:`selling_warehouse`，公司已由调用方核过（LINE 识别任务：收单时按发单人核过），这里不再按当前账号核。"""
    places = {str(row or "").strip() for row in frappe.get_all(
        "ERP POS Terminal", filters={"company": name, "is_active": 1},
        pluck="warehouse", limit_page_length=0) or []}
    places.discard("")
    return next(iter(places)) if len(places) == 1 else None


def set_payment_methods(company=None, methods=None) -> dict:
    """这家公司收哪几种钱（公司页那一节）。空 = 四种全开。"""
    guard.require("company.manage")
    doc = _get(document_company(company))
    _apply_payment_methods(doc, methods)
    frappe.db.commit()
    return {"name": doc.name,
            "payment_methods": [row.method for row in doc.get("payment_methods") or []]}


def save_terminals(company=None, rows=None) -> dict:
    """公司页「收银台」那张表：一次提交格子里的改动（新增 / 改名 / 换卖货的仓 / 启停）。

    **不做删除**：要停用就把状态那格取消勾选（数据留着，历史班次与小票还指着它）。
    换仓时那个值是仓库的名字或编号，**必须解析到这家公司真实存在的仓**（"默认仓"没了，
    写错就会落到别的公司账上 → 一律报错，不静默）。
    """
    guard.require("company.manage")
    from pearnly_erp_portal.cashier import terminals as service
    from pearnly_erp_portal.inventory import warehouses

    name = document_company(company)
    for row in _as_list(rows):
        if not isinstance(row, dict):
            continue
        label = str(row.get("terminal_name") or "").strip()
        if not label:
            frappe.throw(_(NAME_REQUIRED))
        wanted = str(row.get("warehouse") or "").strip()
        place = warehouses.required(wanted, company=name) if wanted else None
        active = 1 if row.get("is_active") in (True, 1, "1", "true") else 0
        existing = str(row.get("name") or "").strip()
        if existing and frappe.db.exists("ERP POS Terminal", existing):
            changes = {"terminal_name": label, "is_active": active}
            if place:
                changes["warehouse"] = place
            service.update_terminal(existing, internal=True, **changes)
        else:
            service.create_terminal(terminal_name=label, warehouse=place, company=name,
                                    internal=True)
    frappe.db.commit()
    return {"name": name, "terminals": terminals_of(name)}


def disconnect_express(name=None) -> dict:
    """断开 Express（批复 #6）：这家公司不再推送、同步（CC 桌面版报来的账套对它不再生效）；已写进 Express 的单与本地数据都不动。
    断开优先（主会话 11-01）：接上时刻清空，还没写进去的单撤下、标「已断开」（`push.detach`）；重新接上后从新的接上时刻算起。"""
    guard.require("company.manage")
    doc = _get(document_company(name))
    doc.express_enabled = 0
    doc.express_linked_at = None
    doc.save()
    _detach(doc.name)
    frappe.db.commit()
    return {"name": doc.name, "express_enabled": 0}


def _detach(name):
    from pearnly_erp_portal.express import push as express_push

    express_push.detach(name)


def update_company(name, **fields) -> dict:
    guard.require("company.manage")
    doc = _get(document_company(name))
    before = doc.get("vat_registered") or ""
    _apply(doc, fields)
    doc.save()
    if (doc.get("vat_registered") or "") != before:
        _vat_changed(doc.name)
    frappe.db.commit()
    return {"name": doc.name}


RD_FAILED_FOR = 600  # 后台没问到税务局结果的，十分钟内同一个税号不再问（一家公司几个分店同税号，一晚只等一次）


def _rd_vat(tax_id, *, network=False) -> str:
    """税务局查到这家有增值税登记 → yes；其余一律空（不猜，走「问一次」）：没登记也要人自己定，程序不替人记「不是」（主会话 12-23，
    同题目预选规则 `write_precheck.preselect.vat_registered`）。按总店查，同公司页的「查询」：增值税登记是整家公司的身份，按分店号
    查会把没单独登记的分店说成没登记。``network`` 为假只看缓存；为真时真去问，每次请求超时 5 秒、重试 1 次，只给后台用。"""
    from pearnly_core.revenue_department import service as core
    from pearnly_erp_portal.masters import rd

    if not str(tax_id or "").strip():
        return ""
    try:
        result = rd.lookup(tax_id, failed_for=RD_FAILED_FOR) if network else \
            core.lookup(tax_id, cache=rd._DocTypeCache(), post=lambda url, body: None)
    except Exception:  # noqa: BLE001  查询出任何错都记成「未知」、走单据上问一次，不挡建公司、不挡写单（主会话 10-26）
        frappe.log_error(title="ERP company VAT status lookup failed", message=frappe.get_traceback()[-2000:])
        return ""
    return VAT_YES if result.get("ok") else ""


def vat_registered(company, *, lookup=False) -> str:
    """这家公司是不是增值税登记户：``yes`` / ``no`` / 空（还不知道）。公司上没记的按税务局查过的结果补记「是」。``lookup`` 为真时
    缓存没有就去问税务局：**只许后台用**，人等着的请求里问，税务局连不上一次要等 10 秒（12-23 收银日汇总点提交卡 40 秒）。"""
    row = frappe.db.get_value(DOCTYPE, company, ["vat_registered", "tax_id"], as_dict=True) if company else None
    if not row:
        return ""
    if row.vat_registered in VAT_STATES:
        return row.vat_registered
    state = _rd_vat(row.tax_id, network=lookup)
    if state:
        # 问税务局要等几秒：这会儿有人在公司页选了、或改了税号，以人的为准
        now = frappe.db.get_value(DOCTYPE, company, ["vat_registered", "tax_id"], as_dict=True, for_update=True)
        if not now or now.vat_registered in VAT_STATES or now.tax_id != row.tax_id:
            return now.vat_registered or "" if now else ""
        frappe.db.set_value(DOCTYPE, company, "vat_registered", state, update_modified=False)
        _vat_changed(company)
    return state


def set_vat_registered(company, value) -> None:
    """单据上的「选一次」答了（`express.api.answer`）：记在公司上，还没写进 Express 的小票按新状态重算税额。"""
    if value not in VAT_STATES:
        frappe.throw(_(INVALID))
    frappe.db.set_value(DOCTYPE, company, "vat_registered", value, update_modified=False)
    _vat_changed(company)


def _vat_changed(company) -> None:
    from pearnly_erp_portal.cashier import vat

    vat.refresh_company(company)


def update_profile(**fields) -> dict:
    """改公司资料（默认公司）。"""
    guard.require("company.manage")
    return update_company(ensure_default(), **fields)


LOGO_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")


def _attach_logo(doc, url) -> None:
    rows = frappe.get_all("File", filters={"file_url": url}, fields=["name", "owner", "file_name", "is_folder",
                          "attached_to_doctype", "attached_to_name"], limit_page_length=5)
    mine = [row for row in rows if not row.is_folder and str(row.file_name or url).lower().endswith(LOGO_TYPES) and (
        (row.attached_to_doctype == "ERP Company" and row.attached_to_name == doc.name)
        or (row.owner == frappe.session.user and not row.attached_to_doctype and not row.attached_to_name))]
    if not mine:
        frappe.throw(_(INVALID))
    if mine[0].attached_to_doctype != "ERP Company":
        frappe.db.set_value("File", mine[0].name, {"attached_to_doctype": "ERP Company", "attached_to_name": doc.name,
                                                   "attached_to_field": "logo"})


def _apply(doc, fields) -> None:
    tax_changed = "tax_id" in fields and str(fields.get("tax_id") or "").strip() != str(doc.get("tax_id") or "").strip()
    for field, limit in (("company_name", contracts.MAX_NAME), ("short_name", contracts.MAX_SHORT),
                         ("tax_id", contracts.MAX_TAX_ID), ("branch", contracts.MAX_CONTACT),
                         ("phone", contracts.MAX_PHONE), ("contact_person", contracts.MAX_CONTACT),
                         ("contact_email", contracts.MAX_EMAIL),
                         ("promptpay_id", contracts.MAX_PROMPTPAY),
                         ("address", contracts.MAX_ADDRESS),
                         ("note", contracts.MAX_NOTE)):
        if field not in fields:
            continue
        try:
            value = contracts.clean(fields[field], limit)
        except ValueError:
            frappe.throw(_(INVALID))
        if field == "company_name" and not value:
            frappe.throw(_(NAME_REQUIRED))
        if field == "tax_id":
            tax_ids.require_valid(value, previous=doc.get("tax_id"), thai_required=True)
        doc.set(field, value)
    if "logo" in fields:
        # 单据打印抬头的 Logo，空 = 用 App 自带的 PEARNLY。只认图片，且是已挂在这家公司 Logo 上的，或本人刚上传、还没挂到别处的
        # （挂上这家公司，读权限跟着公司走）；别人的、挂在别的单据上的私有文件一律拒（验收 10-26：否则打印时会把它嵌出来）
        logo = str(fields.get("logo") or "").strip()
        if logo:
            _attach_logo(doc, logo)
        doc.logo = logo
    if "company_type" in fields:
        kind = str(fields.get("company_type") or GENERAL).strip()
        if kind not in COMPANY_TYPES:
            frappe.throw(_(INVALID))
        doc.company_type = kind
    # 「接 Express」不再由表单勾（公司接入重做第 2 批，2026-11-14：来源决定是否互通）：接上只走「从连接添加」/ CC 选中即建
    # （`cc_service.create`），断开只走 :func:`disconnect_express`；表单、接口交来的 express_enabled 不收。跟现状一样的照旧忽略
    # （旧页面缓存整份交回）；想改它的（旧页面勾 / 取消「接 Express」）明确拒绝，不静默丢掉让人以为已接上
    if "express_enabled" in fields and \
            (1 if fields["express_enabled"] in (True, 1, "1", "true") else 0) != (1 if doc.get("express_enabled") else 0):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    if "fiscal_year_start_month" in fields:
        if not contracts.fiscal_month_ok(fields["fiscal_year_start_month"]):
            frappe.throw(_("The fiscal year start month must be between 1 and 12"))
        doc.fiscal_year_start_month = int(fields["fiscal_year_start_month"])
    chosen = str(fields.get("vat_registered") or "").strip()
    if chosen and chosen not in VAT_STATES:
        frappe.throw(_(INVALID))
    if chosen:
        doc.vat_registered = chosen
    elif doc.get("tax_id") and (tax_changed or not doc.get("vat_registered")):
        doc.vat_registered = _rd_vat(doc.tax_id)  # 改了税号、或还没记：用税务局查过的结果（只看缓存）
    for field in ("is_default", "is_active"):
        if field in fields:
            doc.set(field, 1 if fields[field] in (True, 1, "1", "true") else 0)
    # 收银台开关（公司级）：勾了这家公司做收银，不勾就没有那三页、没有收银岗位、收银接口拒绝。
    if "pos_enabled" in fields:
        doc.pos_enabled = 1 if fields["pos_enabled"] in (True, 1, "1", "true") else 0
