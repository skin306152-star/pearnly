"""ERP 盘点的引导式（CC 对话里点「盘点」，总表 ERP-D-ST）：声明 `inventory.cc_guide.GUIDES` 点名的产品函数都在这里。

每个函数只转调盘点页同一组服务函数（`inventory.count`，网页、LINE 手机盘点页、CC 工具 ``erp_stocktake_*`` 同一组），不另写规则：

- 都在本对话公司下执行（`masters.company.acting`，同 CC 工具）：盘点单、仓、物料都只列这家公司的；
- 新建：仓（这家公司启用的仓；只有一个就直接用，多仓照问、不推荐，`preselect.card_location`）→ 名称 → `create_count`；
- 记数：盘点单（进行中）→ 物料（同录入框的服务端查询 `search_count_products`）+ 数量（0 有效）→ 记法（累加 / 重新盘点该物料）
  → 逐行 `add_entry`（仓、仓位由服务按这一项账面位置定，同 CC 工具）；
- 结束：`close_count`（只锁定结果、不动库存；期间库存变了照服务口径拒）；
- 按盘点结果调整物料：已结束的盘点 → `adjustment_draft`（只建草稿，人在调整单页提交才动库存；已有就回那一张）；
- 删除：进行中的盘点 → `delete_count`。
"""
from __future__ import annotations

import contextlib
import hashlib
import json

import frappe
from frappe import _
from pearnly_core.assistant.guide import reasons, writes

NEW, COUNT, NEW_PRODUCT, CLOSE, ADJUST, DELETE = "new", "count", "new_product", "close", "adjust", "delete"
ACTIONS = ((NEW, "stock.count.new"), (COUNT, "stock.workbench.record"), (NEW_PRODUCT, "stock.mobile.newProduct"),
           (CLOSE, "stock.count.close"), (ADJUST, "stock.count.adjust"), (DELETE, "Delete"))
# 当场新建物料那几格 → `create_product_here` 的参数（同物料页新建弹窗的 `standard_fields`；空的不传）
PRODUCT_FIELDS = ("unit", "unit_price", "default_cost", "category")
ADD, RECOUNT = "add", "recount"
MODES = ((ADD, "stock.workbench.record"), (RECOUNT, "stock.workbench.recount"))
# 各动作能选的盘点单状态（同盘点页：记数、结束、删除只对进行中的；调整只对已结束、差异还没调的）
STATUSES = {COUNT: "Active", NEW_PRODUCT: "Active", CLOSE: "Active", DELETE: "Active", ADJUST: "Closed"}
REVIEW_ROWS = 200  # 结束前卡上最多列几行差异（过账按全部）；更多的末行写「另有 N 项」
DRAFT_SEP = "@"


def _counts():
    from pearnly_erp_portal.inventory import count

    return count


@contextlib.contextmanager
def _acting(ctx):
    """在本对话公司下执行（不在本人可用公司里的由 `acting` 拒）；对话没挂公司 = 本人当前公司。"""
    from pearnly_erp_portal.masters import company as companies

    with companies.acting(str(ctx.get("company") or "")):
        yield


def _answer(ctx, key, default=""):
    return (ctx.get("answers") or {}).get(key) or default


def _page(rows, txt="", start=0, page_length=20):
    from pearnly_core.desk import text_search

    rows = text_search.pick(rows, txt, lambda row: (f"{row['name']} {row.get('note') or ''}",))
    start, size = max(0, int(start or 0)), max(1, int(page_length or 20))
    return {"options": rows[start:start + size], "more": len(rows) > start + size}


def _only(rows, codes):
    wanted = {str(code) for code in codes}
    return {"options": [row for row in rows if row["code"] in wanted], "more": False}


# ── 做什么、记法 ──────────────────────────────────────────────────────────────


def action_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = [{"code": code, "name": _(label)} for code, label in ACTIONS]
    return _only(rows, codes) if codes is not None else _page(rows, txt, start, page_length)


def mode_options(ctx, txt="", start=0, page_length=20, codes=None):
    rows = [{"code": code, "name": _(label)} for code, label in MODES]
    return _only(rows, codes) if codes is not None else {"options": rows, "more": False}


def mode_default(ctx):
    """记法：默认累加（同扫码录入）；进「已定」，可改成重新盘点该物料。"""
    return {"value": ADD, "value_label": _(MODES[0][1]), "source": "default"}


# ── 新建：仓 ───────────────────────────────────────────────────────────────────


def _warehouses(ctx):
    from pearnly_erp_portal.inventory import warehouses

    with _acting(ctx):
        names = warehouses.names_of(include_inactive=False)
        labels = _counts()._warehouse_labels(names)
    return [{"code": name, "name": labels.get(name) or name} for name in names]


def warehouse_options(ctx, txt="", start=0, page_length=20, codes=None):
    """这家公司启用着的仓（同建盘点时选仓；一家公司的仓是有界小表）；打字同全部仓库搜索框（`warehouses.matching`）。"""
    from pearnly_erp_portal.inventory import warehouses

    rows = _warehouses(ctx)
    if codes is not None:
        return _only(rows, codes)
    kept = set(warehouses.matching([row["code"] for row in rows], txt))
    return _page([row for row in rows if row["code"] in kept], "", start, page_length)


def warehouse_default(ctx):
    """只有一个启用仓时直接用它；多仓降成问，不推荐、不预选（`preselect.card_location`，用户 12-04、D-85）。"""
    from pearnly_core.write_precheck import preselect

    return preselect.card_location(_warehouses(ctx))


# ── 盘点单 ───────────────────────────────────────────────────────────────────


def _status(ctx):
    return STATUSES.get(_answer(ctx, "action"))


def count_options(ctx, txt="", start=0, page_length=20, codes=None):
    """这家公司的盘点单（同盘点页列表 `list_counts`，服务端搜索、分页，按动作只列对应状态的）；``codes`` 给了逐个核（`get_count`：还在、状态还对）。"""
    counts, status = _counts(), _status(ctx)
    adjusting = _answer(ctx, "action") == ADJUST  # 上传来的盘点不调整库存，不列
    with _acting(ctx):
        if codes is not None:
            rows = []
            for code in codes:
                try:
                    found = counts.get_count(str(code))  # loop-query: 只核这次交来的那一张
                except (frappe.ValidationError, frappe.DoesNotExistError, frappe.PermissionError):
                    frappe.clear_messages()
                    continue
                if found["name"] == str(code) and (not status or found["status"] == status) and not (adjusting and found.get("from_sheet")):
                    rows.append({"code": found["name"], "name": found["title"] or found["name"]})
            return {"options": rows, "more": False}
        start, size = max(0, int(start or 0)), max(1, min(int(page_length or 20), 50))
        found = counts.list_counts(status=status, q=str(txt or "").strip() or None, limit=size + 1, start=start,
                                   **({"adjustable": True} if adjusting else {}))
    rows = [{"code": row["name"], "name": row["title"] or row["name"],
             **({"note": row["warehouse_name"]} if row.get("warehouse_name") else {})} for row in found]
    return {"options": rows[:size], "more": len(rows) > size}


# ── 记数：物料 + 数量 ────────────────────────────────────────────────────────────


def item_options(ctx, txt="", start=0, page_length=20, codes=None):
    """这张盘点能记的物料（同录入框的服务端查询 `search_count_products`：本盘点的物料 + 本盘点仓在库的物料）；
    ``codes`` 给了逐个按物料号核（`lookup_count`）。"""
    counts = _counts()
    count = str(_answer(ctx, "count"))
    with _acting(ctx):
        if codes is not None:
            rows = []
            for code in codes:
                try:
                    product, item, place = counts.picked(count, str(code))  # loop-query: 只核这次交来的几行
                    found = counts.lookup_count(count=count, product=product)["product"]  # loop-query: 同上
                except (frappe.ValidationError, frappe.DoesNotExistError, frappe.PermissionError, KeyError):
                    frappe.clear_messages()
                    continue
                if found.get("name") == product:
                    rows.append({"code": item or product, "name": found.get("product_name") or product, **({"note": place} if place else {})})
            return {"options": rows, "more": False}
        size = max(1, min(int(page_length or 20), 50))
        found = counts.search_count_products(count=count, txt=txt, start=start, page_len=size + 1)
        shown = counts.by_place(count, found[:size])
    return {"options": [{"code": row[0], "name": row[1] or row[0], **({"note": row[2]} if row[2] else {})}
                        for row in shown], "more": len(found) > size}


def qty_check(ctx, value) -> str:
    """数量不能是负数（0 有效：盘到 0 也是一笔），同 `add_entry` 的口径。"""
    from decimal import Decimal, InvalidOperation

    try:
        return "" if Decimal(str(value)) >= 0 else "Enter a quantity"
    except (InvalidOperation, ValueError):
        return "Enter a quantity"


# ── 草稿、复核、确定 ────────────────────────────────────────────────────────────


def draft(ctx, values) -> dict:
    """答完了：不建任何东西，只记下「动作@盘点单@答案摘要」给复核与确定用。"""
    digest = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"draft": DRAFT_SEP.join((values["action"], str(values.get("count") or ""), digest))}


def _line(key, label_key, value, step=None):
    return {"key": key, "label_key": label_key, "value": value, **({"step": step} if step else {})}


def _rows(ctx, rows):
    counts = _counts()
    count = str(_answer(ctx, "count"))
    out = []
    for row in rows:
        try:
            product, _item, place = counts.picked(count, str(row["code"]))  # loop-query: 复核这次要记的几行
            found = counts.lookup_count(count=count, product=product)["product"]  # loop-query: 同上
        except (frappe.ValidationError, frappe.DoesNotExistError, frappe.PermissionError, KeyError):
            frappe.clear_messages()
            found, place = {}, ""
        note = " · ".join(filter(None, (place, found.get("code"), found.get("barcode_shown"))))
        out.append({"code": row["code"], "name": found.get("product_name") or row["code"], "amount": row["amount"],
                    **({"note": note} if note else {})})
    return out


def review(ctx, draft) -> dict:
    """复核卡：做什么 + 对象；新建列仓与名称；记数列要记的各行；结束列已盘 / 未盘与差异表（只列有差异的）。"""
    counts = _counts()
    action = _answer(ctx, "action")
    out = {"version": draft, "ready": True, "problem": "", "problem_text": "",
           "lines": [_line("action", "guide.step.stocktake.action", _(dict(ACTIONS).get(action, "")), "action")],
           "tables": [], "total": ""}
    with _acting(ctx):
        if action == NEW:
            warehouse = _answer(ctx, "warehouse") or (warehouse_default(ctx) or {}).get("value") or ""
            label = next((row["name"] for row in _warehouses(ctx) if row["code"] == warehouse), warehouse)
            out["lines"] += [_line("warehouse", "guide.step.stocktake.warehouse", label, "warehouse"),
                             _line("title", "guide.step.stocktake.title", _answer(ctx, "title"), "title")]
            return out
        count = str(_answer(ctx, "count"))
        task = counts.get_count(count)
        out["lines"].append(_line("count", "guide.step.stocktake.count", task.get("title") or count, "count"))
        if action == COUNT:
            out["lines"].append(_line("mode", "guide.step.stocktake.mode", _(dict(MODES)[_answer(ctx, "mode", ADD)]), "mode"))
            out["tables"].append({"key": "rows", "label_key": "guide.step.stocktake.rows", "step": "rows",
                                  "rows": _rows(ctx, _answer(ctx, "rows", []))})
        if action == NEW_PRODUCT:
            labels = {"code": "product.field.codeValue", "product_name": "product.field.name", "unit": "product.field.unit",
                      "unit_price": "product.field.price", "default_cost": "product.field.cost",
                      "category": "product.field.category", "qty": "stock.workbench.entryQty"}
            out["lines"] += [_line(key, label, _answer(ctx, key), key) for key, label in labels.items()
                             if _answer(ctx, key) not in ("", None)]
        if action == CLOSE:
            total, counted = int(task.get("item_total") or 0), int(task.get("counted_total") or 0)
            out["lines"] += [_line("counted", "stock.count.countedRows", counted),
                             _line("uncounted", "stock.count.rowUncounted", max(total - counted, 0))]
            items = counts.review_count(count).get("items") or ()
            differences = [{"code": item["name"], "name": item.get("product_name") or item.get("code") or "",
                            "note": item.get("code") or "", "amount": item["difference"]}
                           for item in items if item.get("counted") and item.get("difference")]
            out["tables"].append({"key": "differences", "label_key": "stock.workbench.quantityDiff", "step": "count",
                                  "rows": shown(differences)})
    return out


def shown(rows) -> list:
    """卡上列得下的几行；还有更多时末行「另有 N 项」。"""
    from pearnly_core.line_ui import labels

    left = len(rows) - REVIEW_ROWS
    return rows if left <= 0 else [*rows[:REVIEW_ROWS], {"code": "more", "name": labels.more(left), "amount": ""}]


def _record(ctx, count, rows, mode):
    """记数：每行同扫码录入（仓、仓位由服务按账面位置定）；重新盘点先作废这件物料已记的数。全有或全无（出错整笔回滚）。"""
    counts = _counts()
    for row in rows:
        code = str(row["code"])
        product, item, _place = counts.picked(count, code)  # loop-query: 一行一笔，同页面逐条记
        if mode == RECOUNT:
            counts.recount_product(count=count, product=product, item=item)  # loop-query: 一行一笔，同页面逐条记
        # 同一运行同一行只记一笔（服务按 request_id 去重，同 CC 工具的 ``cc:`` 前缀写法）
        request = "cc:" + hashlib.sha256(f"{ctx.get('run')}:{count}:{code}".encode()).hexdigest()[:32]
        counts.add_entry(count=count, qty=row["amount"], item=item, product=product, warehouse=None, location=None, request_id=request)
    return len(rows)


def _new_product(ctx, count, values) -> dict:
    """扫到系统没有的码：当场建物料（`create_product_here`：盘点锁里按码再认一次，别人刚建过或这码其实已有就用那件、不建重复码；
    来由记这份盘点）再记这一笔数（同盘点页「新建物料」后接着记数）。"""
    counts = _counts()
    extra = {key: values[key] for key in PRODUCT_FIELDS if values.get(key) not in (None, "")}
    made = counts.create_product_here(count=count, code=values["code"], product_name=values["product_name"], **extra)
    request = "cc:" + hashlib.sha256(f"{ctx.get('run')}:{count}:{made['name']}".encode()).hexdigest()[:32]
    counts.add_entry(count=count, qty=values["qty"], product=made["name"], warehouse=None, location=None, request_id=request)
    return {"status": "entered", "docnum": count, "product": made["name"], "created": bool(made.get("created"))}


def _label(count) -> str:
    """结果卡上这份盘点给人看的名字（盘点选项同一个：标题，没有标题用盘点单号；`guide.form_result` 的 label）。"""
    if not count:
        return ""
    try:
        found = _counts().get_count(count)
    except (frappe.ValidationError, frappe.DoesNotExistError, frappe.PermissionError):
        frappe.clear_messages()
        return ""
    return str(found.get("title") or found.get("name") or "")[:80]


def confirm(ctx, values, draft, consent) -> dict:
    counts = _counts()
    action = values["action"]
    count = str(values.get("count") or "")
    try:
        with _acting(ctx):
            if action == NEW:
                made = writes.write(counts.create_count, title=values["title"], warehouse=values["warehouse"])
                return {"status": "entered", "docnum": made["name"], "label": str(values["title"] or made["name"])[:80],
                        "rows": made.get("rows")}
            if action == COUNT:
                return {"status": "entered", "docnum": count, "label": _label(count),
                        "recorded": writes.write(_record, ctx, count, values["rows"], values.get("mode") or ADD)}
            if action == NEW_PRODUCT:
                return {**writes.write(_new_product, ctx, count, values), "label": _label(count)}
            if action == CLOSE:
                done = writes.write(lambda: counts.close_count(count, review_token=counts.review_count(count).get("review_token")))
                return {"status": "entered", "docnum": count, "label": _label(count), "count_status": done.get("status")}
            if action == ADJUST:
                made = writes.write(counts.adjustment_draft, count)
                return {"status": "entered", "docnum": made.get("doc_no") or made["name"], "adjustment": made["name"]}
            label = _label(count)  # 删掉之后就查不到了
            writes.write(counts.delete_count, count)
            return {"status": "entered", "deleted": [count], "label": label}
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        writes.busy(error)
        frappe.db.rollback()
        frappe.clear_messages()
        step = "title" if action == NEW else "code" if action == NEW_PRODUCT else "count"
        return {"returned": {step: {"reason": "stocktake_refused", "text": reasons.said(error)}}}
