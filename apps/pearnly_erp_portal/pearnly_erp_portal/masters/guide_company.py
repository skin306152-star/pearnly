"""ERP「公司资料」卡的改资料、同步与「添加公司」卡的新建（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P4）：声明 `masters.cc_guide.GUIDES`
点名的产品函数（笔记那几项仍在 `masters.guide`）。只转调公司页同一组函数：

- 改资料：`masters.company.update_company`（公司页「保存」同一个，`company.manage`）；字段同公司页基本信息那几格（名称、简称、税号、分店、
  增值税登记、电话、联系人、邮箱、PromptPay、公司类型、地址、备注、收银台开关）；收银台清单、收款方式、Logo 这几张设置表不进 CC（评估 §2.3）。
  先选要改的几项（多选），只问选了的；接了 Express 的公司名称、电话、地址以 Express 为准、页面只读，可选项里没有这三格（服务端 `express.locks`
  照样拦）。各格推荐现值、点了才算，只交答了的格（同页面只改交上去的）。
- 同步 Express / MR.ERP：`express.api.sync_company` / `mrerp.api.sync_company`（公司页两颗按钮同一个，管理员）；只在页面出那颗按钮时列
  （`get_profile` 的 ``can_sync_express`` / ``mrerp.linked`` 同一判据）。结果卡的同步状态每次现读公司上同一个字段（`masters.guide.add_result`）。
- 新建（不接账本）：「添加公司」清单最前面一项「新建公司」，选了接着问各格；`masters.company.create_company`（公司页「新建公司」同一个，`company.manage`）；字段同新建表单，仓库、收银台、收款方式
  照表单默认（一个默认仓、一台默认收银台、四种收款方式全开），之后在公司页改。

公司 = 本对话公司（改资料、同步）；都在 `masters.company.acting(本对话公司)` 下执行。
"""
from __future__ import annotations

import frappe
from frappe import _
from pearnly_core.assistant.guide import reasons, writes

PROFILE, SYNC_EXPRESS, SYNC_MRERP = "profile", "sync_express", "sync_mrerp"
NEW = "new"   # 「添加公司」清单里「新建公司」那一项的码（连接目录的标识都带来源前缀，不会撞）
# 资料各格（步骤 key = 公司字段名；备注的步骤 key 是 remark，「公司资料」卡里 note 已是选笔记那一步），公司页基本信息那几格
TEXT_FIELDS = ("company_name", "short_name", "tax_id", "branch", "phone", "contact_person", "contact_email", "promptpay_id",
               "address", "remark")
CHOICE_FIELDS = ("vat_registered", "company_type", "pos_enabled")
FIELDS = TEXT_FIELDS + CHOICE_FIELDS
LOCKED = ("company_name", "phone", "address")       # 同 `express.locks.COMPANY_LOCKED`
VAT = (("yes", "express.option.yes"), ("no", "express.option.no"))
TYPES = (("general", "company.type.general"), ("vehicle", "company.type.vehicle"), ("device", "company.type.device"))
ONOFF = (("1", "express.option.yes"), ("0", "express.option.no"))
LABELS = {"company_name": "company.field.name", "short_name": "company.field.shortName", "tax_id": "company.field.taxId",
          "branch": "company.field.branch", "vat_registered": "company.field.vatRegistered", "phone": "company.field.phone",
          "contact_person": "company.field.contactPerson", "contact_email": "company.field.contactEmail",
          "promptpay_id": "company.field.promptpay", "company_type": "company.field.companyType",
          "address": "company.field.address", "remark": "company.field.note", "pos_enabled": "trade.terminal"}
REFUSED = (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError)


def _field(key) -> str:
    """步骤 key → 公司字段名。"""
    return "note" if key == "remark" else key


def _company(ctx) -> str:
    return str(ctx.get("company") or "")


def _answer(ctx, key, default=""):
    return (ctx.get("answers") or {}).get(key, default)


def _acting(ctx):
    from pearnly_erp_portal.masters import company as companies

    return companies.acting(_company(ctx))


def _can(capability, user=None) -> bool:
    from pearnly_erp_portal.access import guard

    return guard.has(capability, user)


def _row(ctx):
    company = _company(ctx)
    return frappe.db.get_value("ERP Company", company, ["name", "express_book", "express_enabled", "mrerp_connection", *{_field(key) for key in FIELDS}], as_dict=True) \
        if company else None


def can_sync_express(company) -> bool:
    """公司页出「同步 Express」那颗按钮的判据（`get_profile` 的 ``can_sync_express``）。"""
    from pearnly_erp_portal.express import push as express_push

    return bool(company) and _can("team.manage") and express_push.linked(company)


def can_sync_mrerp(company) -> bool:
    """公司页出「同步 MR.ERP」那颗按钮的判据（`get_profile` 的 ``mrerp.linked``）。"""
    from pearnly_erp_portal.mrerp import catalog

    view = catalog.company_view(company) if company else None
    return bool(view and view.get("linked"))


def company_actions(ctx) -> list:
    """「公司资料」卡里这家公司此刻能办的资料 / 同步几项（码, 词条）。"""
    company, out = _company(ctx), []
    if not company:
        return out
    if _can("company.manage"):
        out.append((PROFILE, "guide.option.company.profile"))
    if can_sync_express(company):
        out.append((SYNC_EXPRESS, "company.syncExpress"))
    if can_sync_mrerp(company):
        out.append((SYNC_MRERP, "company.syncMrerp"))
    return out


# ── 各格的选项与推荐 ───────────────────────────────────────────────────────────


def _fixed(pairs, codes):
    rows = [{"code": code, "name": _(label)} for code, label in pairs]
    if codes is not None:
        wanted = {str(code) for code in codes}
        rows = [row for row in rows if row["code"] in wanted]
    return {"options": rows, "more": False}


def field_options(ctx, txt="", start=0, page_length=20, codes=None):
    """改资料：要改哪几项（公司页基本信息那几格的字段名）；接了 Express 的公司没有名称、电话、地址（公司页只读，`express.locks`），
    同步用的账套还登记在这个税号下时也没有税号、分店（:func:`express.locks.identity_locked`）。"""
    from pearnly_erp_portal.express import locks

    row = _row(ctx)
    held = (*(LOCKED if row and row.express_book else ()), *(locks.IDENTITY if row and locks.identity_locked(row) else ()))
    keys = [key for key in FIELDS if key not in held]
    return _fixed([(key, LABELS[key]) for key in keys], codes)


def new_field_options(ctx, txt="", start=0, page_length=20, codes=None):
    """新建公司：名称之外还要填哪几项（可不选，同新建表单的字段）。"""
    return _fixed([(key, LABELS[key]) for key in FIELDS if key != "company_name"], codes)


def vat_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _fixed(VAT, codes)


def type_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _fixed(TYPES, codes)


def pos_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _fixed(ONOFF, codes)


def _editing(ctx) -> bool:
    return str(_answer(ctx, "action") or "") == PROFILE


def _current(ctx, field):
    """改资料：推荐现值（点了才算）。"""
    if not _editing(ctx):
        return None
    row = _row(ctx)
    value = row.get(_field(field)) if row else None
    if value in (None, ""):
        return None
    value = str(int(value)) if field == "pos_enabled" else str(value)
    return {"value": value, "source": "current"}


def _default(field):
    def default(ctx):
        return _current(ctx, field)
    default.__name__ = f"{field}_default"
    return default


company_name_default = _default("company_name")
short_name_default = _default("short_name")
tax_id_default = _default("tax_id")
branch_default = _default("branch")
vat_registered_default = _default("vat_registered")
phone_default = _default("phone")
contact_person_default = _default("contact_person")
contact_email_default = _default("contact_email")
promptpay_id_default = _default("promptpay_id")
company_type_default = _default("company_type")
address_default = _default("address")
remark_default = _default("remark")
pos_enabled_default = _default("pos_enabled")


def _changes(values) -> dict:
    out = {_field(key): values[key] for key in FIELDS if key in values}
    if "pos_enabled" in out:
        out["pos_enabled"] = 1 if str(out["pos_enabled"]) == "1" else 0
    return out


def _shown(field, value) -> str:
    pairs = {"vat_registered": VAT, "company_type": TYPES, "pos_enabled": ONOFF}.get(field)
    if pairs:
        return _(dict(pairs).get(str(value), "")) or str(value)
    return " ".join(str(value or "").split())


def profile_lines(ctx, values, line) -> list:
    """复核卡上答了的那几格（同公司页的字段名）。"""
    return [line(field, LABELS[field], _shown(field, values[field]), field) for field in FIELDS if field in values]


def confirm_company(ctx, values) -> dict:
    """改资料 / 同步：转调公司页同一个函数；被拒原句退回「做什么」那一步。"""
    action, company = values["action"], _company(ctx)
    try:
        with _acting(ctx):
            if action == PROFILE:
                from pearnly_erp_portal.masters import company as companies

                writes.write(companies.update_company, company, **_changes(values))
                row = _row(ctx)
                return {"status": "entered", "label": (row.company_name if row else "") or company}
            if action == SYNC_EXPRESS:
                from pearnly_erp_portal.express import api as express_api

                express_api.sync_company(company)
            else:
                from pearnly_erp_portal.mrerp import api as mrerp_api

                mrerp_api.sync_company(company)
    except REFUSED as error:
        writes.busy(error)
        frappe.db.rollback()
        frappe.clear_messages()
        return {"returned": {"action": {"reason": "company_refused", "text": reasons.said(error)}}}
    row = _row(ctx)
    title = (row.company_name if row else "") or company
    # 结果卡的同步状态由 `masters.guide.add_result` 每次现读公司上同一个字段（同公司页那一栏）
    return {"status": "entered", "label": title, "companies": [{"id": company, "title": title}]}


# ── 添加公司：新建（不接账本）─────────────────────────────────────────────────


def can_create() -> bool:
    """「添加公司」清单最前面那项「新建公司」给不给：能管公司的人（公司页「新建公司」同一个 `company.manage`）。"""
    return _can("company.manage")


def new_option() -> dict:
    return {"code": NEW, "name": _("company.new")}


def companies_check(ctx, value) -> str:
    """「新建公司」要单独选（不和连接里的公司一起交）。"""
    chosen = [str(code) for code in value or ()]
    return "guide.fact.company_add.new_alone" if NEW in chosen and len(chosen) > 1 else ""


def new_confirm(ctx, values) -> dict:
    """新建：公司页「新建公司」同一个 `create_company`；仓库、收银台、收款方式照表单默认。"""
    from pearnly_erp_portal.masters import company as companies

    fields = _changes(values)
    fields.setdefault("pos_enabled", 1)
    try:
        made = writes.write(companies.create_company, warehouses=[_("company.warehouseDefaultName")],
                                        terminals=[{"terminal_name": _("company.terminalDefaultName"), "warehouse": ""}],
                                        **fields)
    except REFUSED as error:
        writes.busy(error)
        frappe.db.rollback()
        frappe.clear_messages()
        return {"returned": {"company_name": {"reason": "company_refused", "text": reasons.said(error)}}}
    return {"status": "entered", "label": str(values.get("company_name") or ""), "company": made.get("name") if isinstance(made, dict) else ""}
