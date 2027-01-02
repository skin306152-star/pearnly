"""ERP 物料卡的引导式：声明 `products.cc_guide.GUIDES` 点名的产品函数（评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 3 期）。

只转调物料页同一组网页函数，不另查库、不另写规则：

- 物料：`products.service.list_products / get_product / create_product / update_product / set_active`（物料页列表、
  快捷新建弹窗、查看编辑弹窗、批量启用停用同一组）；
- 分类：`products.categories.create / update`（物料页分类选择框里「新建」与箭头那张小弹窗同一组）。

做什么（新建物料 / 修改物料 / 新建分类 / 修改分类）→ 修改时选那一件（物料页列表同一个查询：本对话公司下、服务端搜索翻页、
含已停用）→ 各格（一组子题，照物料页弹窗的字段与先后；修改时子题下一行是现值，没答的格不改，同网页只交改了的）→ 分类（可不答，
在用分类、服务端搜索）→ 状态（修改时）→ 复核 → 确定。

锁定字段：Express 同步来的物料（带 Express 编码），Express 里有的那几格（名称、编码、内部编码、条码 / 二维码、单位、库存单位、售价、
启用状态）在网页弹窗是只读，这里同样不出题，状态只给现在那一个；服务端 `express.locks.guard` 同一份清单兜底，绕过来的照样拒。
接了 Express、MR.ERP 的公司都能新建本地物料（物料页「新建物料」不按账本隐藏），这里也一样给。

隔离：选项、核码、读现值、确定都在本对话公司下执行（`masters.company.acting`）；物料按公司的口径照网页（本地档各家都能用，
Express 档只给同步来的那家），别家的 Express 档列不出、核码不过、改不了。权限由网页函数自己 `guard.require`。

:func:`create_inline` 是采购 / 销售引导行内「新建物料」的入口（接缝约定修订 1）：在给定公司下转调同一个 `create_product`。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import re

import frappe
from frappe import _
from pearnly_core.assistant.guide import writes

NEW, EDIT, GROUP_NEW, GROUP_EDIT = "new", "edit", "category_new", "category_edit"
IMPORT, SERIALS = "import", "serial_import"   # 物料页「Excel 导入」；按台期初登记（Excel 逐台导入后开按台）
ONE_FILE = "products_one_file"                # 一次交一份表（同网页上传框）
SHOWN_ERRORS = 5                              # 结果卡上列几行导入错（网页弹窗列全部，结果卡一行写不下）
ACTIVE, INACTIVE = "active", "inactive"
# 现在就是停用的那一项另用一个码：选它 = 不改，不画允许卡（允许卡只在真要停用时出，`cc_guide` 的 consent 只认 INACTIVE）
STILL_INACTIVE = "still_inactive"
YES, NO = "1", "0"
DRAFT_SEP = "@"
CATEGORY = "ERP Product Category"

# 物料页弹窗的各格（`products.js` 的 `product_fields`，同一先后；编码系统发、按台 / 期初不在本卡；两格图片见 :data:`PHOTOS`）：
# 子题 key → (输入方式, 物料页同一个词条, Express 同步来的是否只读)
FIELDS = (
    ("code_value", "text", "product.field.codeValue", True),
    ("product_name", "text", "product.field.name", True),
    ("attribute", "text", "product.field.attribute", False),
    ("internal_code", "text", "product.field.internalCode", True),
    ("unit", "text", "product.field.unit", True),
    ("base_unit", "text", "product.field.baseUnit", True),
    ("unit_price", "number", "product.field.price", True),
    ("default_cost", "number", "product.field.cost", False),
    ("min_stock", "number", "product.field.minStock", False),
    ("vat_applicable", "choice", "product.field.vat", False),
)
# 两格图片（用户 2027-01-02）：同物料页弹窗，可不答；修改时交了就换成新的（清掉在物料页做）
PHOTOS = (("image_url", "product.field.image"), ("stock_card", "stock.card.title"))
TEXT_FIELDS = {key for key, kind, _label, _locked in FIELDS if kind == "text"}
# 条码 / 二维码在页面上是一格、库里两列：条码形状（短 ASCII）落条码，其余落二维码内容（同 `products.js` 的 BARCODE_SHAPE）
BARCODE_SHAPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-$/+.% ]{0,99}$")
NAME_REQUIRED = "A product needs a name"            # 网页同一句（`products.service`）
CATEGORY_NAME_REQUIRED = "A category needs a name"  # 网页同一句（`products.categories`）


def allowed(user) -> bool:
    """菜单上出不出「物料」：能管物料的人（物料页新建 / 修改 / 启用停用同一个能力码）。"""
    from pearnly_erp_portal.access import guard

    return bool(user) and user != "Guest" and guard.has("products.manage", user)


def _answer(ctx, key, default=""):
    return (ctx.get("answers") or {}).get(key) or default


@contextlib.contextmanager
def _acting(company):
    """本对话公司（同 `masters.guide_party._acting`）：物料按公司的口径、本人能不能用这家，都由它与网页函数判。"""
    from pearnly_erp_portal.masters import company as companies

    with companies.acting(str(company or "")):
        yield


def _service():
    from pearnly_erp_portal.products import service

    return service


def _categories():
    from pearnly_erp_portal.products import categories

    return categories


# ── 读现值（只转调） ───────────────────────────────────────────────────────────


def _current(ctx, name) -> dict | None:
    """一件物料的现值（物料页查看弹窗同一个 `get_product`）；本对话公司用不了的（别家的 Express 档）、不存在的回 None。"""
    from pearnly_erp_portal.masters import access as master_access

    service = _service()
    if not name or not frappe.db.exists(service.DOCTYPE, name):
        return None
    owner = frappe.db.get_value(service.DOCTYPE, name, master_access.OWNER)  # loop-query: 一次只读一件（核码时只有作答的那一个码）
    if not master_access.usable(owner, str(ctx.get("company") or "")):
        return None
    try:
        return service.get_product(name)
    except (frappe.PermissionError, frappe.DoesNotExistError):
        frappe.clear_messages()
        return None


def _locked(product) -> bool:
    return bool((product or {}).get("express_code"))


def _now(ctx) -> dict:
    if _answer(ctx, "action") != EDIT or not _answer(ctx, "product"):
        return {}
    return _now_any(ctx)


def _now_any(ctx) -> dict:
    """选了的那一件物料的现值（编辑、按台期初登记都用）。"""
    if not _answer(ctx, "product"):
        return {}
    with _acting(ctx.get("company")):
        return _current(ctx, _answer(ctx, "product")) or {}


def _group(name) -> dict | None:
    if not name or not frappe.db.exists(CATEGORY, name):
        return None
    return frappe.db.get_value(CATEGORY, name, ["name", "category_name", "is_active"], as_dict=True)


# ── 选项、推荐 ────────────────────────────────────────────────────────────────


def _only(rows, codes):
    wanted = {str(code) for code in codes}
    return {"options": [row for row in rows if row["code"] in wanted], "more": False}


def _choices(rows, codes):
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def action_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = [{"code": NEW, "name": _("product.action.new")}, {"code": EDIT, "name": _("guide.products.edit")},
            {"code": GROUP_NEW, "name": _("New Category")}, {"code": GROUP_EDIT, "name": _("guide.products.category_edit")},
            {"code": IMPORT, "name": _("product.action.import")}]
    from pearnly_erp_portal.masters import company as companies

    # 按台期初登记只在按台管理的公司出（同物料弹窗的按台那几格，`p.unit_tracking()` / `companies.unit_tracking` 同一口径）
    if companies.unit_tracking(str(ctx.get("company") or "")):
        rows.append({"code": SERIALS, "name": _("serial.opening")})
    return _choices(rows, codes)


def _product_row(row) -> dict:
    from pearnly_erp_portal.products import categories

    spec = categories.spec(row.get("category_name"), row.get("attribute"))
    code = row.get("internal_code") or row.get("express_code") or row.get("code") or ""
    off = "" if int(row.get("is_active") or 0) else _("product.inactive")
    note = " · ".join(part for part in (code, spec, off) if part)
    return {"code": row["name"], "name": row.get("product_name") or row["name"], **({"note": note} if note else {})}


def product_options(ctx, txt="", start=0, page_length=20, codes=None):
    """要改的那一件：物料页列表同一个查询（本对话公司下，服务端搜索名称 / 编码 / 条码 / 分类，按页，含已停用）。"""
    with _acting(ctx.get("company")):
        if codes is not None:
            rows = []
            for code in codes:   # 核码：只有作答的那一件（单选），不是整张清单
                found = _current(ctx, str(code))  # loop-query: 单选题作答只交一个码
                if found:
                    rows.append({"code": str(code), "name": found.get("product_name") or str(code)})
            return {"options": rows, "more": False}
        size = max(1, min(int(page_length or 20), 50))
        rows = _service().list_products(search=str(txt or "").strip() or None, include_inactive=True,
                                        start=max(0, int(start or 0)), limit=size + 1)
    return {"options": [_product_row(row) for row in rows[:size]], "more": len(rows) > size}


def _shown_value(key, value) -> str:
    if key == "vat_applicable":
        return _("express.option.yes") if value in (True, 1, "1") else _("express.option.no")
    return "" if value is None else str(value)


def _now_value(product, key):
    """现值（子题下那一行、复核卡对照用）：条码 / 二维码一格取有值的那列；没设过的售价、成本是空（不是 0）。"""
    if key == "code_value":
        return product.get("barcode") or product.get("qr_payload") or ""
    if key == "unit_price":
        return product.get("unit_price") if product.get("price_set") else None
    if key == "default_cost":
        return product.get("default_cost") if product.get("cost_set") else None
    return product.get(key)


def fields_options(ctx, txt="", start=0, page_length=20, codes=None):
    """物料各格（一组子题）：新建是物料页快捷新建弹窗那几格（名称必答）；修改只出这件此刻能改的格（Express 同步来的只读格不出），
    子题下一行是现值。"""
    action = _answer(ctx, "action")
    product = _now(ctx) if action == EDIT else {}
    out = []
    for key, kind, label, locked in FIELDS:
        if action == EDIT and locked and _locked(product):
            continue
        sub = {"key": key, "input": kind, "title": _(label), "required": action == NEW and key == "product_name"}
        if kind == "choice":
            sub["options"] = [{"code": YES, "name": _("express.option.yes")}, {"code": NO, "name": _("express.option.no")}]
        if action == EDIT:
            value = _now_value(product, key)
            if value not in (None, ""):
                sub["facts"] = [_shown_value(key, value)]
        out.append(sub)
    out += [{"key": key, "input": "photo", "title": _(label), "required": False} for key, label in _photo_fields(ctx, product)]
    return {"questions": out}


def _photo_fields(ctx, product) -> tuple:
    """按台管理的物料没有库存卡那一格（同物料页）。"""
    from pearnly_erp_portal.masters import company as companies

    tracked = bool(int(product.get("track_serial") or 0)) and companies.unit_tracking(str(ctx.get("company") or ""))
    return PHOTOS[:1] if tracked else PHOTOS


def photos_check(ctx, value) -> str:
    """两格图片只收图片（同库存单卡）。"""
    given = _photos(value)
    if not given:
        return ""
    from pearnly_erp_portal.inventory import stock_guide

    return stock_guide.photos_check(ctx, given)


def _photos(given) -> dict:
    """这次交的图 ``{格: 对话文件编号}``。"""
    return {key: given[key] for key, _label in PHOTOS if (given or {}).get(key)}


def _stored_photos(ctx, values) -> dict:
    given = _photos(values.get("fields") or values.get("changes"))
    if not given:
        return {}
    from pearnly_erp_portal.inventory import stock_guide

    return stock_guide.item_photos(ctx, given)


def category_options(ctx, txt="", start=0, page_length=20, codes=None):
    """物料的分类：在用的分类（物料页分类选择框同一个范围：只列启用的，打字服务端搜，按页）。"""
    filters = {"is_active": 1}
    if codes is not None:
        rows = frappe.get_list(CATEGORY, filters={**filters, "name": ["in", [str(code) for code in codes]]},
                               fields=["name", "category_name"], limit_page_length=len(codes))
        return {"options": [{"code": row["name"], "name": row["category_name"]} for row in rows], "more": False}
    return _category_page(filters, txt, start, page_length)


def _category_page(filters, txt, start, page_length):
    size = max(1, min(int(page_length or 20), 50))
    if str(txt or "").strip():
        from pearnly_erp_portal.masters import search_rules

        filters = {**filters, "category_name": ["like", search_rules.pattern(txt)]}
    rows = frappe.get_list(CATEGORY, filters=filters, fields=["name", "category_name", "is_active"],
                           order_by="category_name asc", limit_start=max(0, int(start or 0)), limit_page_length=size + 1)
    return {"options": [{"code": row["name"], "name": row["category_name"],
                         **({} if int(row.get("is_active") or 0) else {"note": _("product.inactive")})} for row in rows[:size]],
            "more": len(rows) > size}


def category_default(ctx):
    current = _now(ctx).get("category")
    return {"value": current, "value_label": _now(ctx).get("category_name") or current, "source": "current"} if current else None


def group_options(ctx, txt="", start=0, page_length=20, codes=None):
    """要改的那个分类：全部分类（含已停用，同分类小弹窗能把停用的再启用），打字服务端搜，按页。"""
    from pearnly_erp_portal.access import guard

    guard.require("products.view")
    if codes is not None:
        rows = [found for found in (_group(str(code)) for code in codes) if found]  # loop-query: 单选题作答只交一个码
        return {"options": [{"code": row["name"], "name": row["category_name"]} for row in rows], "more": False}
    return _category_page({}, txt, start, page_length)


def group_name_default(ctx):
    found = _group(_answer(ctx, "group")) if _answer(ctx, "action") == GROUP_EDIT else None
    return {"value": found["category_name"], "value_label": found["category_name"], "source": "current"} if found else None


def _status_now(ctx) -> str:
    action = _answer(ctx, "action")
    if action == EDIT:
        product = _now(ctx)
        return (ACTIVE if product.get("is_active") else STILL_INACTIVE) if product else ""
    if action == GROUP_EDIT:
        found = _group(_answer(ctx, "group"))
        return (ACTIVE if int(found.get("is_active") or 0) else STILL_INACTIVE) if found else ""
    return ""


def status_options(ctx, txt="", start=0, page_length=20, codes=None):
    """启用 / 停用（物料页批量启用停用、分类小弹窗的「启用」同一个）；Express 同步来的物料启用状态只认 Express，只给现在那一个。"""
    now = _status_now(ctx)
    rows = [{"code": ACTIVE, "name": _("product.active")},
            {"code": STILL_INACTIVE if now == STILL_INACTIVE else INACTIVE, "name": _("product.inactive")}]
    if _answer(ctx, "action") == EDIT and _locked(_now(ctx)):
        rows = [row for row in rows if row["code"] == now]
    return _choices(rows, codes)


def status_default(ctx):
    now = _status_now(ctx)
    return {"value": now, "value_label": status_label(now), "source": "current"} if now else None


# ── 复核、确定 ────────────────────────────────────────────────────────────────


def _code_payload(text, original_column=None, original="") -> dict:
    """条码 / 二维码那一格 → 两列（同 `products.js` 的 code_payload / code_changes）：没动过写回原来那一列；动过按码型落一列、另一列清空。"""
    text = str(text or "").strip()
    if not text:
        return {}
    if original_column and text == original:
        return {original_column: text}
    column = "barcode" if BARCODE_SHAPE.match(text) else "qr_payload"
    return {column: text, ("qr_payload" if column == "barcode" else "barcode"): ""}


def _given(values) -> dict:
    """这次答了的各格（子题 key → 值，空的不算）。"""
    out = {}
    for key, value in (values.get("fields") or values.get("changes") or {}).items():
        if value in (None, ""):
            continue
        out[key] = " ".join(str(value).split()) if key in TEXT_FIELDS else value
    return out


def _payload(values, product=None) -> dict:
    """答了的各格 → 网页函数的入参（同物料页弹窗交的那几格；条码 / 二维码拆两列；分类给了才交）。"""
    given, out = _given(values), {}
    for key, value in given.items():
        if key in dict(PHOTOS):
            continue  # 确定时存好再交（:func:`_stored_photos`）
        if key == "code_value":
            original_column = None
            if product:
                original_column = "qr_payload" if product.get("qr_payload") and not product.get("barcode") else "barcode"
            out.update(_code_payload(value, original_column, _now_value(product or {}, "code_value")))
        elif key == "vat_applicable":
            out[key] = 1 if value == YES else 0
        else:
            out[key] = value
    if values.get("category"):
        out["category"] = values["category"]
    return out


def draft(ctx, values) -> dict:
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"draft": DRAFT_SEP.join((values["action"], str(values.get("product") or values.get("group") or ""), digest))}


def _line(key, label_key, value, step=None):
    return {"key": key, "label_key": label_key, "value": value, **({"step": step} if step else {})}


def review(ctx, draft) -> dict:
    """复核卡：新建列这次要建的各格；修改列要改的那一件和改了的格；分类列名称与状态。新建没名称时挡在各格那一步（网页同一句）。"""
    values = {**(ctx.get("answers") or {})}
    action = values.get("action")
    lines = [_line("action", "guide.step.products.action", next(
        (row["name"] for row in action_options(ctx)["options"] if row["code"] == action), ""), "action")]
    problem, text = "", ""
    if action in (NEW, EDIT):
        with _acting(ctx.get("company")):
            product = _current(ctx, values.get("product")) if action == EDIT else None
        if action == EDIT:
            lines.append(_line("product", "guide.step.products.product", (product or {}).get("product_name") or "", "product"))
        given = _given(values)
        for key, _kind, label, _locked_field in FIELDS:
            if key in given:
                lines.append(_line(key, label, _shown_value(key, YES if given[key] == YES else NO)
                                   if key == "vat_applicable" else str(given[key]), _fields_step(action)))
        if _photos(given):
            from pearnly_erp_portal.inventory import stock_guide

            names = stock_guide.photo_names(ctx)
            lines += [_line(key, label, names.get(given[key], ""), _fields_step(action)) for key, label in PHOTOS if key in given]
        if values.get("category"):
            lines.append(_line("category", "guide.step.products.category",
                               (_group(values["category"]) or {}).get("category_name") or values["category"], "category"))
        if action == EDIT and values.get("status"):
            lines.append(_line("status", "guide.step.products.status", status_label(values["status"]), "status"))
        if action == EDIT and not product:
            problem, text = "not_found", _("Not permitted")
        elif action == NEW and not given.get("product_name"):
            problem, text = "name", _(NAME_REQUIRED)
            lines.append(_line("product_name", "product.field.name", "", "fields"))   # 点「改」回各格那一步
    elif action in (IMPORT, SERIALS):
        product = None
        if action == SERIALS:
            with _acting(ctx.get("company")):
                product = _current(ctx, values.get("product"))
            lines.append(_line("product", "guide.step.products.product", (product or {}).get("product_name") or "", "product"))
        with _acting(ctx.get("company")):
            problem, text = _review_import(ctx, values, lines)
        if action == SERIALS and not product:
            problem, text = "not_found", _("Not permitted")
        elif action == SERIALS and int(product.get("track_serial") or 0):
            # 已按台管理：网页只在开按台时出这个登记（`toggle_serial`），再交一份表不会登记任何一台
            problem, text = "tracked", _("guide.products.already_tracked")
    else:
        group = _group(values.get("group")) if action == GROUP_EDIT else None
        if action == GROUP_EDIT:
            lines.append(_line("group", "guide.step.products.group", (group or {}).get("category_name") or "", "group"))
        lines.append(_line("group_name", "guide.step.products.group_name", values.get("group_name") or "", "group_name"))
        if action == GROUP_EDIT and values.get("status"):
            lines.append(_line("status", "guide.step.products.status", status_label(values["status"]), "status"))
        if action == GROUP_EDIT and not group:
            problem, text = "not_found", _("Category not found")
    return {"version": draft, "ready": not problem, "problem": problem, "problem_text": text,
            "lines": lines, "tables": [], "total": ""}


def _fields_step(action) -> str:
    return "changes" if action == EDIT else "fields"


def status_label(value) -> str:
    return _("product.active") if value == ACTIVE else _("product.inactive")


def confirm(ctx, values, draft, consent) -> dict:
    """确定：新建物料转调 `create_product`；修改转调 `update_product`（只交答了的格，状态改了带 `is_active`，一次存）；分类转调
    `categories.create / update`。网页函数拒了退回那一步、原因原样。"""
    action = values["action"]
    try:
        with _acting(ctx.get("company")):
            if action in (GROUP_NEW, GROUP_EDIT):
                return _confirm_group(values)
            if action == IMPORT:
                return _confirm_import(ctx, values)
            if action == SERIALS:
                return _confirm_serials(ctx, values)
            return _confirm_product(ctx, values)
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        writes.busy(error)
        frappe.db.rollback()
        frappe.clear_messages()
        return {"returned": {_refused_step(action, error): {"reason": "product_refused", "text": _plain(error)}}}


def _confirm_product(ctx, values) -> dict:
    service = _service()
    if values["action"] == NEW:
        payload = {**_payload(values), **_stored_photos(ctx, values)}
        done = writes.write(service.create_product, **payload)
        return {"status": "entered", "product": done["name"], "label": payload.get("product_name", "")[:80]}
    product = _current(ctx, values.get("product"))
    if not product:
        return {"returned": {"product": {"reason": "not offered"}}}
    changes = {**_payload(values, product), **_stored_photos(ctx, values)}
    status = values.get("status")
    switched = {"is_active": 1 if status == ACTIVE else 0} \
        if status in (ACTIVE, INACTIVE) and (status == ACTIVE) != bool(product.get("is_active")) else {}
    if changes or switched:
        # 资料与停用 / 启用一次存：分两次存时后一次撞上别人的改动，资料已经改了、卡却说被退回（12-24）
        writes.write(service.update_product, product["name"], **changes, **switched)
    label = changes.get("product_name") or product.get("product_name") or ""
    return {"status": "entered", "product": product["name"], "label": str(label)[:80]}


def _confirm_group(values) -> dict:
    categories = _categories()
    name = str(values.get("group_name") or "").strip()
    if values["action"] == GROUP_NEW:
        done = writes.write(categories.create, name)
    else:
        status = values.get("status")
        done = writes.write(categories.update, values.get("group"), category_name=name or None,
                                 is_active=None if status not in (ACTIVE, INACTIVE) else (1 if status == ACTIVE else 0))
    frappe.db.commit()
    return {"status": "entered", "category": done["name"], "label": str(done.get("category_name") or "")[:80]}


def _plain(error) -> str:
    """网页函数拒绝的原因 → 卡上一行纯文字：网页弹窗按 HTML 显示（按台开不了时逐仓用 <br> 分行、仓名转义），这里换成「 · 」、还原转义。"""
    import html
    import re

    text = re.sub(r"<br\s*/?>", " · ", str(error), flags=re.IGNORECASE)
    return html.unescape(re.sub(r"<[^>]+>", "", text))[:300]


def _refused_step(action, error) -> str:
    """网页函数拒了退回哪一步：权限 / 找不到 → 要改的那一件（修改）；分类卡 → 名称；其余 → 各格。"""
    if action in (EDIT, SERIALS) and isinstance(error, (frappe.PermissionError, frappe.DoesNotExistError)):
        return "product"
    if action in (IMPORT, SERIALS):
        return "file"
    if action == GROUP_EDIT and isinstance(error, (frappe.PermissionError, frappe.DoesNotExistError)):
        return "group"
    if action in (GROUP_NEW, GROUP_EDIT):
        return "group_name"
    if str(error) in (_("Category not found"),):
        return "category"
    return _fields_step(action)



# ── 导入（物料页「Excel 导入」与按台期初登记同一套） ────────────────────────────


@contextlib.contextmanager
def _conversation(ctx):
    """读对话里的文件时带上这段对话（`assistant.files` 按它认本人本对话的文件），出来还原（同四单附件）。"""
    before = getattr(frappe.local, "pearnly_assistant", None)
    frappe.local.pearnly_assistant = {**(before or {}), "session_id": str(ctx.get("session") or "")}
    try:
        yield
    finally:
        frappe.local.pearnly_assistant = before


def _file_of(ctx, values) -> tuple:
    """对话里交的那份表 → (文件名, 字节)（`assistant.files.attachment`：只认本人本对话的）。"""
    from pearnly_core.assistant import files as chat_files

    with _conversation(ctx):
        return chat_files.attachment(list(values.get("file") or ())[0])


def file_check(ctx, value) -> str:
    """一次一份（同网页上传框 `allow_multiple: false`）。"""
    return ONE_FILE if len(value or ()) != 1 else ""


def kind_options(ctx, txt="", start=0, page_length=20, codes=None):
    """号码种类（同物料弹窗按台那一格：车 / 其他）。"""
    rows = [{"code": "vehicle", "name": _("serial.kind.vehicle")}, {"code": "device", "name": _("serial.kind.device")}]
    return _choices(rows, codes)


def kind_default(ctx):
    from pearnly_erp_portal.masters import company as companies

    product = _now_any(ctx)
    kind = product.get("serial_kind") or companies.company_type(str(ctx.get("company") or "")) or ""
    kind = kind if kind in ("vehicle", "device") else "vehicle"
    return {"value": kind, "value_label": _(f"serial.kind.{kind}"), "source": "current"}


def _parsed_products(content) -> tuple:
    """物料页导入同一个解析（`workbook.parse_workbook`，表头四语都认）：回 (行, 行错)；表读不了抛网页同一句。"""
    from pearnly_erp_portal.products import workbook

    service = _service()
    try:
        return workbook.parse_workbook(content, workbook.header_aliases(service._label_texts()))
    except ValueError as exc:
        frappe.throw(_(service.IMPORT_ERRORS.get(str(exc), service.IMPORT_BAD_FILE)))


def _review_import(ctx, values, lines) -> tuple:
    name, content = _file_of(ctx, values)
    if values["action"] == SERIALS:
        lines.append(_line("kind", "guide.step.products.kind", _(f"serial.kind.{values.get('kind')}"), "kind"))
    lines.append(_line("file", "guide.step.products.file", name, "file"))
    try:
        if values["action"] == IMPORT:
            rows, errors = _parsed_products(content)
            lines.append(_line("rows", "guide.products.rows", str(len(rows) + len(errors)), "file"))
        else:
            from pearnly_erp_portal.inventory import serials

            lines.append(_line("rows", "guide.products.rows", str(len(serials.parse_workbook(content))), "file"))
    except frappe.ValidationError as error:
        frappe.clear_messages()
        return "file", str(error)[:300]
    return "", ""


def _confirm_import(ctx, values) -> dict:
    """物料导入：转调物料页同一个 `import_products`（逐行建、逐行报错、不整批回滚）；结果卡写导入数与跳过的行。"""
    _name, content = _file_of(ctx, values)
    done = _service().import_products(content)
    created, failed = int(done.get("created") or 0), int(done.get("failed") or 0)
    out = {"status": "entered" if created else "failed", "label": _("product.notice.imported").format(created),
           "created": created, "failed": failed}
    if failed:
        rows = [f"{row.get('row')}: {row.get('error')}" for row in (done.get("errors") or ())[:SHOWN_ERRORS]]
        # 结果卡是一行：「已跳过 N 行」再接前几行原因（网页弹窗那句「明细见上方」是弹窗排法，这里不沿用）
        out["reason_text"] = " · ".join([_("guide.products.skipped").format(failed), *rows])
    return out


def _confirm_serials(ctx, values) -> dict:
    """按台期初登记：转调网页同一个 `serials.parse_workbook` + `turn_on`（同 `api_turn_on_from_file`：每个仓登记的台数等于账面数
    才在同一事务里开按台，差多少由它说）。"""
    from pearnly_erp_portal.access import guard
    from pearnly_erp_portal.inventory import serials

    guard.require("products.manage")
    product = _current(ctx, values.get("product"))
    if not product:
        return {"returned": {"product": {"reason": "not offered"}}}
    _name, content = _file_of(ctx, values)
    done = writes.write(serials.turn_on, product["name"], serials.parse_workbook(content), values.get("kind"))
    frappe.db.commit()
    return {"status": "entered", "product": product["name"],
            "label": f"{product.get('product_name') or ''} · {_('serial.track')} · {int(done.get('registered') or 0)}"}


# ── 行内新建物料（采购 / 销售引导复用，接缝约定修订 1） ──────────────────────────


def create_inline(company, *, product_name, unit=None, unit_price=None, default_cost=None, code_value=None,
                  vat_applicable=True, category=None, attribute=None, internal_code=None) -> dict:
    """采购 / 销售引导里某一行「新建物料」：在 ``company`` 下转调物料页同一个 `create_product`（编码系统发、来由「手建」，
    校验、码查重、权限 `products.manage` 全由它判，拒了照原样抛 frappe 异常，调用方退回那一行）。回 ``{name, label}``。"""
    payload = {"product_name": product_name, "unit": unit, "unit_price": unit_price, "default_cost": default_cost,
               "vat_applicable": vat_applicable, "category": category, "attribute": attribute, "internal_code": internal_code,
               **_code_payload(code_value)}
    with _acting(company):
        done = _service().create_product(**{key: value for key, value in payload.items() if value is not None})
    return {"name": done["name"], "label": " ".join(str(product_name or "").split())[:80]}
