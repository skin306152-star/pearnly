"""部门主档：每家公司一份（2026-12-22）。

- 没接账本的公司：管理员自己建、改、停用。
- 接了账本的公司（Express / MR.ERP）：只从账本读回（`express.masters._departments`），这里不给新建——我们不改账本的主档，
  这里建的部门账本里没有、单据带过去会被账本拒收（用户 12-22：「只从账本读回、不能在 Pearnly 里新建」）。
- 读：能读公司资料的岗位都读得到（之后单据上要选）；写（`departments.manage`）：管理员（`access.rules`），或团队管理里勾了
  「部门」的人（`access.menu`）。
- 按公司隔离在服务端：原生权限钩子 :func:`permission` / :func:`list_query`，接口再各自核一次。

没有「删除」：被单据引用的部门删了旧单就指空，一律停用（同仓库页）。
"""
import frappe
from frappe import _

from pearnly_core.desk import list_filters

DOCTYPE = "ERP Department"
CODE_LENGTH = 20   # Express 部门码最多 4 位（ISTAB.TYPCOD），MR.ERP 2–20 位：主档按长的留，写进哪种账本由那一侧各自核
NAME_LENGTH = 140  # 同其它主档名称（Express TYPDES 50）
SHORT_LENGTH = 30  # Express SHORTNAM 15
CODE_TAKEN = "This department code already exists"
LEDGER_FIRST = "Create the department in Express, then use Sync Express on the company page"
MRERP_FIRST = "Create the department in MR.ERP, then use Sync MR.ERP on the company page"
NAME_FIELDS = ("department_code", "department_name", "name_alt", "short_name")  # 接了账本的公司这里不能改的那几栏
FIELDS = ("name", "department_code", "department_name", "name_alt", "short_name", "company", "is_active",
          "ledger", "express_code")
READ_TYPES = ("read", "select", "print", "export", "report")
TRUE = (True, 1, "1", "true")


def clean_code(value) -> str:
    return str(value or "").strip()[:CODE_LENGTH]


def _companies():
    from pearnly_erp_portal.masters import company

    return company


def _guard():
    from pearnly_erp_portal.access import guard

    return guard


def can_manage(user=None) -> bool:
    return _guard().has("departments.manage", user)


def _require_manage():
    _guard().require("company.read")  # 未登录 / 无权限的报错口径同别处
    if not can_manage():
        frappe.throw(_("Not permitted"), frappe.PermissionError)


def ledger_of(company) -> str:
    """这家公司的部门归哪种账本管：``"mrerp"`` / ``"express"``，都没接回空串（自己建）。
    MR.ERP 按公司上的开关判（第一次读回之前就算，不让人先建出账本里没有的部门）；Express 此刻接着就算，电脑暂时离线、
    但公司仍勾着 Express 且已有读回的部门也算。两种都关掉了的公司回到自己建。"""
    from pearnly_erp_portal.express import push as express_push

    row = frappe.db.get_value("ERP Company", company, ["express_enabled", "mrerp_enabled"], as_dict=True) if company else None
    if not row:
        return ""
    if row.mrerp_enabled:
        return "mrerp"
    if row.express_enabled and (express_push.linked(company)
                                or frappe.db.exists(DOCTYPE, {"company": company, "ledger": "express"})):
        return "express"
    return ""


def ledger_managed(company) -> bool:
    return bool(ledger_of(company))


def ledger_first(company) -> str:
    """接了账本的公司新建部门时的提示：去它接的那种账本里建。"""
    return _(MRERP_FIRST if ledger_of(company) == "mrerp" else LEDGER_FIRST)


# ── 原生权限钩子（hooks.py `has_permission` / `permission_query_conditions`）────────────────
def permission(doc, ptype="read", user=None, **kwargs):
    user = user or frappe.session.user
    companies, guard = _companies(), _guard()
    if not (guard.has("company.read", user) if ptype in READ_TYPES else can_manage(user)):
        return False
    allowed = companies.allowed_companies(user)
    if isinstance(doc, str):  # 框架有时只给档名
        return frappe.db.get_value(DOCTYPE, doc, "company") in allowed
    if doc.company not in allowed:
        return False
    if ptype in READ_TYPES or doc.is_new():
        return True
    previous = frappe.db.get_value(DOCTYPE, doc.name, "company")
    return previous is None or previous in allowed


def list_query(user=None):
    companies, guard = _companies(), _guard()
    if not guard.has("company.read", user):
        return "1=0"
    names = companies.allowed_companies(user)
    if not names:
        return "1=0"
    return "`tabERP Department`.`company` in ({})".format(",".join(frappe.db.escape(name) for name in names))


# ── 读 ───────────────────────────────────────────────────────────────────────
def list_departments(company=None, include_inactive=True, start=0, limit=50, search="",
                     sort_by="department_code", sort_order="asc") -> dict:
    """这家公司的部门，服务端分页与搜索（部门多的账套有两千多个，不一次取全）。回 ``{items, total, managed, used}``
    （``used``：有启用的部门，单据页据此出不出「部门」一栏；
    ``create_in``：接了账本的公司新建时要说的那句，与 :func:`create_department` 拒的同一句）。"""
    _guard().require("company.read")
    company = _companies().document_company(company)
    filters = [["company", "=", company]]
    if not include_inactive:
        filters.append(["is_active", "=", 1])
    from pearnly_erp_portal.masters import link_search

    filters, or_filters = link_search.masters(DOCTYPE, filters, search, read=frappe.get_all)  # 认哪几列在 `search_rules`
    order = sort_by if sort_by in ("department_code", "department_name", "name_alt", "short_name", "is_active") \
        else "department_code"
    direction = "desc" if str(sort_order).lower() == "desc" else "asc"
    rows = frappe.get_all(DOCTYPE, filters=filters, or_filters=or_filters, fields=list(FIELDS),
                          order_by=f"{order} {direction}, name asc", limit_start=max(int(start or 0), 0),
                          limit_page_length=max(int(limit or 50), 1))
    total = list_filters.count(DOCTYPE, filters, or_filters, ignore_permissions=True)  # 同上面的列表：范围由条件给
    return {"items": rows, "total": total, "managed": ledger_managed(company), "ledger": ledger_of(company),
            "create_in": ledger_first(company) if ledger_managed(company) else "",
            "used": bool(frappe.db.exists(DOCTYPE, {"company": company, "is_active": 1}))}


# ── 写 ───────────────────────────────────────────────────────────────────────
def create_department(*, company=None, department_code=None, department_name=None, name_alt=None, short_name=None,
                      is_active=True) -> dict:
    _require_manage()
    company = _companies().document_company(company)
    if ledger_managed(company):
        frappe.throw(ledger_first(company))
    doc = frappe.get_doc({"doctype": DOCTYPE, "company": company, "department_code": clean_code(department_code),
                          "department_name": str(department_name or "").strip()[:NAME_LENGTH],
                          "name_alt": str(name_alt or "").strip()[:NAME_LENGTH],
                          "short_name": str(short_name or "").strip()[:SHORT_LENGTH],
                          "is_active": 1 if is_active in TRUE else 0})
    doc.insert(ignore_permissions=True)  # 上面已核能维护部门与这家公司
    frappe.db.commit()
    return {"name": doc.name}


def update_department(name, **changes) -> dict:
    _require_manage()
    if not name or not frappe.db.exists(DOCTYPE, name):
        frappe.throw(_("Not found"), frappe.DoesNotExistError)
    doc = frappe.get_doc(DOCTYPE, name)
    _companies().document_company(doc.company)  # 不是自己可用的公司：拒
    for field, length in (("department_code", CODE_LENGTH), ("department_name", NAME_LENGTH),
                          ("name_alt", NAME_LENGTH), ("short_name", SHORT_LENGTH)):
        if field in changes:
            doc.set(field, str(changes[field] or "").strip()[:length])
    if "is_active" in changes:
        doc.set("is_active", 1 if changes["is_active"] in TRUE else 0)
    doc.save(ignore_permissions=True)  # 账本读回的行改不动账本里有的栏位（控制器 `express.locks.guard`）
    frappe.db.commit()
    return {"name": doc.name}


@frappe.whitelist()
def api_list_departments(company=None, include_inactive=1, start=0, limit=50, search="", sort_by="department_code",
                         sort_order="asc"):
    return list_departments(company, bool(int(include_inactive or 0)), start, limit, search, sort_by, sort_order)


@frappe.whitelist(methods=["POST"])
def api_create_department(**kwargs):
    kwargs.pop("cmd", None)
    allowed = ("company", "department_code", "department_name", "name_alt", "short_name", "is_active")
    return create_department(**{key: value for key, value in kwargs.items() if key in allowed})


@frappe.whitelist(methods=["POST"])
def api_update_department(**kwargs):
    kwargs.pop("cmd", None)
    allowed = ("department_code", "department_name", "name_alt", "short_name", "is_active")
    return update_department(kwargs.get("name"), **{key: value for key, value in kwargs.items() if key in allowed})
