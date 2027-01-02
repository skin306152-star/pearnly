"""ERP 往来对象（供应商、客户）的引导式：声明 `masters.cc_guide_party.GUIDES` 点名的产品函数（评估 docs/work/2026-11-30-cc-erp-parity-docs.md P1）。

两份声明（业务 id ``supplier`` / ``customer``）同一组函数，按 ``ctx["business"]`` 分；只转调网页同一组函数，不另查库、不另写规则：

- 供应商：`purchasing.suppliers.list_suppliers / create_supplier / update_supplier`（供应商页同一组）；
- 客户：`masters.customers.list_customers / get_customer / create_customer / update_customer`（客户页同一组）；
- 税号查询：`masters.rd.lookup`（两页「查询」按钮同一个，`masters.api.api_lookup_tax`），只在新建时用：第三张卡上名称、地址、
  分支机构编号推荐税务局登记（点了才算），地址没答也按登记带出（同网页「查询」填进表单）；查不到不挡建档，复核卡税号一行写原因
  （网页提示的那句）。

步骤照网页弹窗的字段（供应商：名称、税号、分支机构类型 / 编号、电话、地址、备注；客户：名称、类型、税号、电话、地址、备注）。
第二张卡：税号（可不答）与分支机构类型（客户：类型），必答、推荐网页弹窗的默认；第三张卡：名称（必答）与其余各格（可不答）。
新建与编辑同一组步骤：编辑推荐现值（点了才算），没答的字段不改（网页接口只改交上去的字段）。启用 / 停用是编辑里的「状态」一题
（同网页弹窗的「启用」勾选）；改成停用画成允许卡。

隔离：选项、核码、读现值、确定都在本对话公司下执行（`masters.company.acting`：本人不能用这家公司就拒）；主档按公司的口径照网页
（`masters.access`：账本档只给归属那家，本地档各家都能用），别家账本档列不出、核码不过、改不了。权限由网页函数自己 `guard.require`。
"""
from __future__ import annotations

import contextlib
import hashlib
import json

import frappe
from frappe import _
from pearnly_core.assistant.guide import reasons, writes

NEW, EDIT = "new", "edit"
ACTIVE, INACTIVE = "active", "inactive"
DRAFT_SEP = "@"
SUPPLIER, CUSTOMER = "supplier", "customer"


class _Kind:
    """一种往来对象：网页函数与字段名（供应商、客户字段名不同；名称、电话两格按种类换列名）。"""

    def __init__(self, *, doctype, name_field, phone_field, steps, capability, words):
        self.doctype, self.name_field, self.phone_field = doctype, name_field, phone_field
        self.steps, self.capability, self.words = steps, capability, words


# 步骤 key → 交给网页函数的字段名（名称、电话按种类换）。顺序 = 复核卡上的顺序（同网页弹窗）
KINDS = {
    SUPPLIER: _Kind(doctype="ERP Supplier", name_field="supplier_name", phone_field="phone", capability="suppliers.write",
                    steps=("name", "tax_id", "branch_type", "branch_no", "phone", "address", "note"),
                    words={"new": "supplier.new", "head": "supplier.head", "branch": "supplier.branch",
                           "active": "supplier.active", "inactive": "supplier.inactive"}),
    CUSTOMER: _Kind(doctype="ERP Customer", name_field="customer_name", phone_field="contact_phone", capability="customers.manage",
                    steps=("name", "party_type", "tax_id", "phone", "address", "note"),
                    words={"new": "client.new", "active": "client.active", "inactive": "client.inactive"}),
}
# 客户类型（同客户页弹窗与 `masters.contracts.PARTY_TYPES`）→ 客户页同一组词条
PARTY_TYPES = {"company": "client.party.company", "person": "client.party.person", "foreign": "client.party.foreign",
               "anonymous": "client.party.anonymous"}
# 税务局查询没查到的原因码（`revenue_department.service.lookup`）→ 两页「查询」提示同一组词条
LOOKUP_FAILED = {
    SUPPLIER: {"invalid_format": "supplier.lookup.invalid_format", "not_found": "supplier.lookup.not_found",
               "not_vat_registered": "supplier.lookup.not_vat_registered", "rd_unreachable": "supplier.lookup.rd_unreachable",
               "parse_error": "supplier.lookup.parse_error", "failed": "supplier.lookup.failed"},
    CUSTOMER: {"invalid_format": "client.lookup.invalid_format", "not_found": "client.lookup.not_found",
               "not_vat_registered": "client.lookup.not_vat_registered", "rd_unreachable": "client.lookup.rd_unreachable",
               "parse_error": "client.lookup.parse_error", "failed": "client.lookup.failed"},
}
TAX_FORMAT = ("supplier.lookup.invalid_format", "client.lookup.invalid_format")   # 网页函数拒税号格式的那两句
NAME_REQUIRED = {SUPPLIER: "A supplier needs a name", CUSTOMER: "A customer needs a name"}   # 网页同一句（`suppliers` / `customers`）


def _kind(ctx) -> _Kind:
    return KINDS[str(ctx.get("business") or SUPPLIER)]


def _business(ctx) -> str:
    return str(ctx.get("business") or SUPPLIER)


def _answer(ctx, key, default=""):
    return (ctx.get("answers") or {}).get(key) or default


@contextlib.contextmanager
def _acting(ctx):
    """本对话公司（同 `express.guide_pending._acting`）：主档按公司的口径、本人能不能用这家，都由它与网页函数判。"""
    from pearnly_erp_portal.masters import company as companies

    with companies.acting(str(ctx.get("company") or "")):
        yield


# ── 网页函数（只转调） ─────────────────────────────────────────────────────────


def _list(ctx, q, start, limit) -> list:
    """网页列表同一个查询（服务端搜索、按页；修改时连已停用的一起列，同网页「显示已停用」）。"""
    if _business(ctx) == SUPPLIER:
        from pearnly_erp_portal.purchasing import suppliers

        return suppliers.list_suppliers(q=q, include_inactive=True, limit=limit, start=start)
    from pearnly_erp_portal.masters import customers

    return customers.list_customers(q=q, include_inactive=True, limit=limit, start=start)


def _current(ctx, name) -> dict | None:
    """一条往来对象的现值（步骤 key → 值）；本对话公司用不了的（别家账本档）、不存在的回 None。"""
    from pearnly_erp_portal.masters import access as master_access

    kind = _kind(ctx)
    if not name or not frappe.db.exists(kind.doctype, name):
        return None
    doc = frappe.get_doc(kind.doctype, name)  # loop-query: 一次只读一条（核码时只有作答的那一个码）
    if not master_access.usable(doc.get(master_access.OWNER), str(ctx.get("company") or "")):
        return None
    try:
        master_access.require_master(doc)
    except frappe.PermissionError:
        frappe.clear_messages()
        return None
    out = {"name": doc.get(kind.name_field) or "", "tax_id": doc.get("tax_id") or "", "phone": doc.get(kind.phone_field) or "",
           "address": doc.get("address") or "", "note": doc.get("note") or "",
           "status": ACTIVE if int(doc.get("is_active") or 0) else INACTIVE}
    if _business(ctx) == SUPPLIER:
        out.update(branch_type=doc.get("branch_type") or "head", branch_no=doc.get("branch_no") or "")
    else:
        out.update(party_type=doc.get("party_type") or "company")
    return out


def _lookup(tax_id) -> dict:
    """税务局登记（网页「查询」同一个 `masters.rd.lookup`；失败不抛，回原因码）。一次请求里同一税号只查一次：一张卡的几个推荐、
    复核、确定都要它，连不上税务局时不缓存（`revenue_department.service`），不记住就每次多等一个超时；没问到的另记一分钟，
    卡上接着的几步不再各等一次。"""
    from pearnly_erp_portal.masters import rd

    memo = getattr(frappe.local, "pearnly_party_lookup", None)
    if memo is None:
        memo = {}
        frappe.local.pearnly_party_lookup = memo
    if tax_id not in memo:
        memo[tax_id] = rd.lookup(tax_id, 0, failed_for=60)
    return memo[tax_id]


# ── 选项、推荐 ────────────────────────────────────────────────────────────────


def _only(rows, codes):
    wanted = {str(code) for code in codes}
    return {"options": [row for row in rows if row["code"] in wanted], "more": False}


def action_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = [{"code": NEW, "name": _(_kind(ctx).words["new"])}, {"code": EDIT, "name": _("Edit")}]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def _party_row(ctx, row) -> dict:
    kind = _kind(ctx)
    note = " · ".join(part for part in (row.get("tax_id"), "" if int(row.get("is_active") or 0) else _(kind.words["inactive"])) if part)
    return {"code": row["name"], "name": row.get(kind.name_field) or row["name"], **({"note": note} if note else {})}


def party_options(ctx, txt="", start=0, page_length=20, codes=None):
    """要改的那一条：网页列表同一个查询（本对话公司下，服务端搜索名称 / 税号 / 账本编码 / 电话，按页）。"""
    with _acting(ctx):
        if codes is not None:
            rows = []
            for code in codes:   # 核码：只有作答的那一条（单选），不是整张清单
                found = _current(ctx, str(code))  # loop-query: 单选题作答只交一个码
                if found:
                    rows.append({"code": str(code), "name": found["name"] or str(code)})
            return {"options": rows, "more": False}
        size = max(1, min(int(page_length or 20), 50))
        rows = _list(ctx, str(txt or "").strip() or None, max(0, int(start or 0)), size + 1)
    return {"options": [_party_row(ctx, row) for row in rows[:size]], "more": len(rows) > size}


def _choices(ctx, pairs, codes):
    rows = [{"code": code, "name": _(label)} for code, label in pairs]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def branch_type_options(ctx, txt="", start=0, page_length=20, codes=None):
    words = _kind(ctx).words
    return _choices(ctx, (("head", words["head"]), ("branch", words["branch"])), codes)


def party_type_options(ctx, txt="", start=0, page_length=20, codes=None):
    return _choices(ctx, tuple(PARTY_TYPES.items()), codes)


def status_options(ctx, txt="", start=0, page_length=20, codes=None):
    words = _kind(ctx).words
    return _choices(ctx, ((ACTIVE, words["active"]), (INACTIVE, words["inactive"])), codes)


def _now(ctx) -> dict:
    if _answer(ctx, "action") != EDIT or not _answer(ctx, "party"):
        return {}
    with _acting(ctx):
        return _current(ctx, _answer(ctx, "party")) or {}


def _registered(ctx) -> dict:
    """新建、填了税号（客户是公司类型）时税务局的登记（网页「查询」同一个）：查到回 ``{name, address, branch_no}``，没查到回空。"""
    tax_id = " ".join(str(_answer(ctx, "tax_id")).split())
    if _answer(ctx, "action") != NEW or not tax_id or _answer(ctx, "party_type", "company") != "company":
        return {}
    found = _lookup(tax_id)
    data = found.get("data") or {} if found.get("ok") else {}
    return {"name": str(data.get("name") or ""), "address": str(data.get("address") or ""),
            "branch_no": str(data["branch_no"]) if int(data.get("branch_no") or 0) else ""}


def _suggest(ctx, key, fresh=None):
    """推荐（点了才算）：编辑推荐现值；新建推荐税务局登记（名称、地址、分支机构编号）或网页弹窗的默认（``fresh``）。"""
    value = _now(ctx).get(key) if _answer(ctx, "action") == EDIT else (_registered(ctx).get(key) or fresh)
    return {"value": value, "value_label": value, "source": "current"} if value not in (None, "") else None


def name_default(ctx):
    return _suggest(ctx, "name")


def tax_id_default(ctx):
    return _suggest(ctx, "tax_id") if _answer(ctx, "action") == EDIT else None


def branch_type_default(ctx):
    return _suggest(ctx, "branch_type", "head")          # 网页弹窗默认总部


def branch_no_default(ctx):
    return _suggest(ctx, "branch_no")


def party_type_default(ctx):
    return _suggest(ctx, "party_type", "company")       # 网页弹窗默认公司


def phone_default(ctx):
    return _suggest(ctx, "phone") if _answer(ctx, "action") == EDIT else None


def address_default(ctx):
    return _suggest(ctx, "address")


def note_default(ctx):
    return _suggest(ctx, "note") if _answer(ctx, "action") == EDIT else None


def status_default(ctx):
    return _suggest(ctx, "status")


# ── 复核、确定 ────────────────────────────────────────────────────────────────


def _resolved(ctx, values) -> dict:
    """这次要交的值（步骤 key → 值，只含答了的）与税务局查询：新建且填了税号（客户是公司类型）时，没答的地址按登记带出
    （同网页「查询」填进表单；名称是必答题、已推荐过登记名）。回 ``{"fields": …, "lookup": None | 原因码 | "found"}``。"""
    fields = {key: " ".join(str(values[key]).split()) if key in ("name", "tax_id", "branch_no", "phone") else str(values[key]).strip()
              for key in _kind(ctx).steps if values.get(key) not in (None, "")}
    if "status" in values:
        fields["status"] = values["status"]
    if fields.get("branch_type") == "head":
        fields["branch_no"] = ""   # 总部没有分支机构编号：改成总部时清掉旧编号（网页弹窗同样交空）
    lookup = None
    if values.get("action") == NEW and fields.get("tax_id") and fields.get("party_type", "company") == "company":
        found = _lookup(fields["tax_id"])
        if found.get("ok"):
            data = found.get("data") or {}
            lookup = "found"
            fields["tax_id"] = str(data.get("tax_id") or fields["tax_id"])
            if data.get("address") and not fields.get("address"):
                fields["address"] = str(data["address"])
        else:
            lookup = str(found.get("error") or "failed")
    return {"fields": fields, "lookup": lookup}


def draft(ctx, values) -> dict:
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"draft": DRAFT_SEP.join((values["action"], str(values.get("party") or ""), digest))}


def _line(key, label_key, value, step=None):
    return {"key": key, "label_key": label_key, "value": value, **({"step": step} if step else {})}


def _shown(ctx, key, value) -> str:
    words = _kind(ctx).words
    if key == "branch_type":
        return _(words.get(value, value))
    if key == "party_type":
        return _(PARTY_TYPES.get(value, "client.party.company"))
    if key == "status":
        return _(words.get(value, value))
    return str(value)


def review(ctx, draft) -> dict:
    """复核卡：新建列这次要建的各格（含税务局带出的）；修改列要改的那一条和改了的格。新建没有名称时挡在名称那一步。"""
    values = {**(ctx.get("answers") or {})}
    action = values.get("action")
    with _acting(ctx):
        now = _current(ctx, values.get("party")) if action == EDIT else None
        found = _resolved(ctx, values)
    fields, business = found["fields"], _business(ctx)
    lines = [_line("action", f"guide.step.{business}.action", _(dict(
        ((NEW, _kind(ctx).words["new"]), (EDIT, "Edit"))).get(action, "")), "action")]
    if action == EDIT:
        lines.append(_line("party", f"guide.step.{business}.party", (now or {}).get("name") or "", "party"))
    for key in (*_kind(ctx).steps, "status"):
        if fields.get(key) in (None, ""):
            continue
        value = _shown(ctx, key, fields[key])
        if key == "tax_id" and found["lookup"] not in (None, "found"):
            failed = LOOKUP_FAILED[_business(ctx)]
            value = " · ".join((value, _(failed.get(found["lookup"], failed["failed"]))))
        lines.append(_line(key, f"guide.step.{business}.{key}", value, key))
    problem, text = "", ""
    if action == EDIT and not now:
        problem, text = "not_found", _("Not permitted")
    elif action == NEW and not fields.get("name"):
        problem, text = "name", _(NAME_REQUIRED[business])
        lines.append(_line("name", f"guide.step.{business}.name", "", "name"))   # 点「改」回名称那一步
    return {"version": draft, "ready": not problem, "problem": problem, "problem_text": text,
            "lines": lines, "tables": [], "total": ""}


def _payload(ctx, fields) -> dict:
    """步骤 key → 网页函数的入参（名称、电话按种类换列名；状态 → is_active）。"""
    kind, out = _kind(ctx), {}
    for key, value in fields.items():
        if key == "name":
            out[kind.name_field] = value
        elif key == "phone":
            out[kind.phone_field] = value
        elif key == "status":
            out["is_active"] = 1 if value == ACTIVE else 0
        else:
            out[key] = value
    return out


def confirm(ctx, values, draft, consent) -> dict:
    """确定：新建转调 `create_*`，修改转调 `update_*`（只交答了的字段，同网页弹窗交的那几格）；网页函数拒了退回那一步、原因原样。"""
    business, action, fields = _business(ctx), values["action"], {}
    try:
        with _acting(ctx):
            fields = _resolved(ctx, values)["fields"]
            now = _current(ctx, values.get("party")) if action == EDIT else None
            if action == EDIT and not now:
                return {"returned": {"party": {"reason": "not offered"}}}
            payload = _payload(ctx, {key: value for key, value in fields.items() if key != "status" or action == EDIT})
            if business == SUPPLIER:
                from pearnly_erp_portal.purchasing import suppliers

                done = (writes.write(suppliers.create_supplier, **payload) if action == NEW
                        else writes.write(suppliers.update_supplier, values["party"], **payload))
            else:
                from pearnly_erp_portal.masters import customers

                done = (writes.write(customers.create_customer, **payload) if action == NEW
                        else writes.write(customers.update_customer, values["party"], **payload))
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        writes.busy(error)
        frappe.db.rollback()
        frappe.clear_messages()
        return {"returned": {_refused_step(action, fields, error): {"reason": "party_refused", "text": reasons.said(error)}}}
    label = fields.get("name") or (now or {}).get("name") or ""
    return {"status": "entered", "party": (done or {}).get("name") or "", "label": " ".join(str(label).split())[:80]}


def _refused_step(action, fields, error) -> str:
    """网页函数拒了退回哪一步：权限 / 找不到 → 要改的那一条（修改）；税号的原因 → 税号；其余 → 名称。"""
    if action == EDIT and isinstance(error, (frappe.PermissionError, frappe.DoesNotExistError)):
        return "party"
    from pearnly_erp_portal.masters import tax_ids

    tax_words = {_(tax_ids.CHECKSUM), *(_(key) for key in TAX_FORMAT)}
    if fields.get("tax_id") and str(error) in tax_words:
        return "tax_id"
    return "name"
