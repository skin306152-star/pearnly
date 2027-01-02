"""ERP 库存的引导式（CC 对话里点「库存」）：声明 `inventory.cc_guide_inventory.GUIDES` 点名的产品函数。

同库存页（`public/desk/inventory.js`）：显示方式（按仓库 / 按物料，默认按仓库）、仓库（第一项「全部」）、物料（只在按仓库看时）→ 确定 → 在库一览放进对话。
仓库、物料的选项沿用收发存报表引导的两个函数（`inventory.guide_card`：本公司的仓、按本人权限服务端分页的物料，打字字段同全部物料搜索框）。
出文件只调库存页导出同一个 `api.stock_export_file`（同 `api_stock_export` 的取数：`stock.stock_overview(limit=0)`，权限、本公司的仓、
成本按岗位遮蔽都由它判；零库存照页面默认不列），在本对话公司下执行（`masters.company.acting`）。只读：不写账本、不动库存。
"""
from __future__ import annotations

import frappe
from frappe import _
from pearnly_core.assistant.guide import reasons

ALL = "all"                                 # 仓库题第一项「全部」= 本公司全部仓（同页面仓库筛选留空）
POSITION, PRODUCT = "position", "product"   # 同页面「显示方式」两项（`stock.view.*`）；按物料 = `contracts.PRODUCT_VIEW`
VIEWS = ((POSITION, "stock.view.position"), (PRODUCT, "stock.view.product"))
FILENAME = "stock.csv"                      # 同库存页导出的文件名（`api.api_stock_export`）
CONTENT_TYPE = "text/csv"


def allowed(user) -> bool:
    """菜单上出不出「库存」：能看库存的人（`stock._overview_rows` 取数前 `guard.require("inventory.read")` 同一口径）。"""
    from pearnly_erp_portal.access import guard

    return bool(user) and user != "Guest" and guard.has("inventory.read", user)


def view_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = [{"code": code, "name": _(label)} for code, label in VIEWS]
    if codes is not None:
        wanted = {str(code) for code in codes}
        rows = [row for row in rows if row["code"] in wanted]
    return {"options": rows, "more": False}


def view_default(ctx):
    """同页面默认按仓库（进「已定」，可改）。"""
    return {"value": POSITION, "value_label": _(VIEWS[0][1]), "source": "default"}


def warehouse_options(ctx, txt="", start=0, page_length=20, codes=None):
    """第一项「全部」，其余是本公司的仓（`guide_card.warehouse_options`，同收发存报表引导）。"""
    from pearnly_erp_portal.inventory import guide_card

    every = {"code": ALL, "name": _("All")}
    if codes is not None:
        found = guide_card.warehouse_options(ctx, codes=[code for code in codes if code != ALL])
        return {"options": ([every] if ALL in [str(code) for code in codes] else []) + found["options"], "more": False}
    found = guide_card.warehouse_options(ctx, txt, start, page_length)
    return {"options": ([every] if not str(txt or "").strip() and not int(start or 0) else []) + found["options"],
            "more": found["more"]}


def _args(values) -> dict:
    """答案 → 库存页导出的筛选（同页面 `query()`：按物料看时不带物料）。"""
    view = values.get("view") or POSITION
    args = {"view": PRODUCT} if view == PRODUCT else {}
    if values.get("warehouse") and values["warehouse"] != ALL:
        args["warehouse"] = values["warehouse"]
    if view != PRODUCT and values.get("product"):
        args["product"] = values["product"]
    return args


def draft(ctx, values) -> dict:
    return {"draft": "|".join(str(values.get(key) or "") for key in ("view", "warehouse", "product"))}


def confirm(ctx, values, draft, consent) -> dict:
    """出在库一览（`api.stock_export_file`）放进对话，行数多的同网页转后台（12-22）；业务拒绝（没权限、仓不是本公司的）退回仓库那一步、带原因。"""
    from pearnly_erp_portal.inventory import guide_card
    from pearnly_erp_portal.masters import company_export

    with guide_card._acting(ctx), guide_card._conversation(ctx):
        try:
            return company_export.deliver(ctx.get("company"), count="pearnly_erp_portal.inventory.api.stock_export_size",
                                          build="pearnly_erp_portal.inventory.api.stock_export_file", args=_args(values),
                                          filename=FILENAME, content_type=CONTENT_TYPE)
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            frappe.clear_messages()
            return {"returned": {"warehouse": {"reason": "inventory_refused", "text": reasons.said(error)}}}
