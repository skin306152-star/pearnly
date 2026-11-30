"""ERP 版 CC 的物料只读工具（评估 docs/work/2026-11-30-cc-erp-parity-stock.md 第 3 期）：列物料、看一件。

物料页同一组查询（`products.service.list_products / count_products / get_product`：服务端搜索、按页，权限与按公司的主档口径由它们判；
工具执行期间当前公司 = 本对话公司，`masters.cc_tools.acting_filed`）。成本按岗位遮蔽（看不到的给空，不是 0）。
只读；新建、编辑、停用走「物料」引导卡（`products.guide`，打字开卡用 erp_stock_guide）。
"""
import json

import frappe

LIST_MAX = 20
KEEP = ("name", "product_name", "code", "internal_code", "express_code", "barcode", "qr_payload", "unit", "base_unit",
        "category_name", "attribute", "unit_price", "price_set", "default_cost", "cost_set", "min_stock", "vat_applicable",
        "is_active", "track_serial", "origin")


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _row(row) -> dict:
    out = {key: row.get(key) for key in KEEP if key in row}
    # 没设过的售价 / 成本是空，不是 0（物料页显示「未设」）
    if not row.get("price_set"):
        out["unit_price"] = None
    if not row.get("cost_set"):
        out["default_cost"] = None
    out.pop("price_set", None)
    out.pop("cost_set", None)
    out["id"] = out.pop("name", None)
    out["active"] = bool(int(out.pop("is_active", 0) or 0))
    out["ledger_synced"] = bool(out.get("express_code"))
    return out


def products(tool_input) -> str:
    """列物料（同物料页列表：名称、编码、条码、分类都能搜，按页，可含已停用）；给 product 时看那一件（含售卖单位）。"""
    from pearnly_erp_portal.products import service

    try:
        if str(tool_input.get("product") or "").strip():
            from pearnly_erp_portal.masters import access as master_access
            from pearnly_erp_portal.masters import cc_tools

            name = str(tool_input["product"]).strip()
            owner = frappe.db.get_value(service.DOCTYPE, name, master_access.OWNER)
            if not master_access.usable(owner, cc_tools.filed() or ""):   # 别家公司的 Express 档：同物料页列不出
                return _json({"status": "not_read", "reason": "not_found"})
            found = service.get_product(name)
            return _json({"product": {**_row(found), "units": found.get("units") or []}})
        search = str(tool_input.get("search") or "").strip() or None
        try:
            start = max(0, int(tool_input.get("start") or 0))
        except (TypeError, ValueError):
            start = 0
        inactive = bool(tool_input.get("include_inactive"))
        rows = service.list_products(search=search, include_inactive=inactive, limit=LIST_MAX + 1, start=start)
        total = service.count_products(search=search, include_inactive=inactive)
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.clear_messages()
        return _json({"status": "not_read", "reason": str(error)[:300]})
    out = {"products": [_row(row) for row in rows[:LIST_MAX]], "total": total}
    if len(rows) > LIST_MAX:
        out["next_start"] = start + LIST_MAX
    return _json(out)


TOOLS = [
    {"name": "erp_products", "label": "Listed products",
     "description": "List this company's products, the same list as the product page: id, name, code, internal code, "
                    "barcode or QR content, unit, category, attribute, selling price, reference cost (empty when not set "
                    "or not visible to the user), low stock alert, VAT, whether it is active and whether it is synced from "
                    "the ledger (those fields are kept in Express and cannot be changed here). 20 per page from start; "
                    "search matches the name, code, barcode or category; include_inactive adds disabled ones. Pass product "
                    "(an id) to read one product with its selling units. Read only: to add, edit, disable a product or "
                    "manage categories, open the products card with erp_stock_guide (business products).",
     "input_schema": {"type": "object", "properties": {
         "search": {"type": "string"}, "start": {"type": "integer", "minimum": 0},
         "include_inactive": {"type": "boolean"}, "product": {"type": "string"}}},
     "handler": "pearnly_erp_portal.products.cc_tools.products"},
]

STEP_NAMES = {"erp_products": "Looking up products"}
