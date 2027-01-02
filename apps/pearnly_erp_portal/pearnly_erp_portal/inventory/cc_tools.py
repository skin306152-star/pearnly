"""ERP 版 CC 的盘点工具（盘点 2026-11-08 P1-1）与收发存报表导出（``erp_stock_card_export``，同网页导出）：在对话里列盘点、看差异、新建、按码记实盘数、结束、按结果生成物料调整单草稿。

- 形状照 Cowork 的 ``cowork_stocktake_*``（列表、结果、记数、结束），ERP 自己在 ``hooks.py`` 的 ``pearnly_assistant_tools`` 声明（ADR-009）；
  两份盘点代码不在这里合并，工具只调 ERP 盘点页同一组服务函数（``inventory.count``），权限、仓库可见、锁与审阅令牌都由它们核。
- 公司按对话挂的那家：工具执行期间 ERP 的「当前公司」就是它（共用层 ``pearnly_assistant_tool_context`` → ``masters.company.acting``），
  盘点服务照页面口径按当前公司取仓；模型给了别的公司（``masters.cc_tools.resolve`` 认得出、本人可用）就在那家下面执行。
- 只有「结束盘点」要用户在对话里点「允许」（用户 11-12：删除、结束类各一张卡，卡上列清是哪份盘点、已盘几项、未盘几项，
  结束后不能再记数）；其余不加卡片。结束只锁定结果、不动库存（ERP 口径，岳父 11-06），调整单只生成草稿，人在调整单页提交才入账。
- 业务拒绝回 ``not_saved`` 与原因（已翻译），不抛给模型（同 Cowork ``_call``）。
"""
import json
import uuid

import frappe

LIST_MAX = 50
ROWS_SHOWN = 40  # 同 Cowork STOCK_ROWS_SHOWN：结果默认只列有差异或还没盘的前 40 项


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _call(fn, *args, **kwargs) -> dict:
    """调盘点页同一个服务函数；业务拒绝回 not_saved 与原因，不抛给模型。"""
    try:
        result = fn(*args, **kwargs)
        frappe.db.commit()
        return result if isinstance(result, dict) else {"result": result}
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return {"status": "not_saved", "reason": str(error)[:300]}


def _company(tool_input) -> tuple:
    """(公司编号或 None, 认不出的原因)：给了 company 按 ``masters.cc_tools.resolve`` 认；没给用对话挂的那家；都没有 None（本人当前公司）。"""
    from pearnly_erp_portal.masters import cc_tools

    wanted, reason = cc_tools.resolve(tool_input.get("company"), cc_tools.filed())
    return (wanted or None), reason


def _in(company):
    """在 ``company`` 下面执行（``masters.company.acting``，不在本人可用公司里的拒）；None = 照当前（对话挂的那家）。"""
    from pearnly_erp_portal.masters import company as companies

    return companies.acting(company)


def _counts():
    from pearnly_erp_portal.inventory import count

    return count


def stocktake_list(tool_input) -> str:
    company, reason = _company(tool_input)
    if reason:
        return _json({"status": "not_saved", "reason": reason})
    counts = _counts()
    limit = max(1, min(int(tool_input.get("limit") or 20), LIST_MAX))
    offset = max(0, int(tool_input.get("offset") or 0))
    status = tool_input.get("status") or None
    with _in(company):
        rows = _call(counts.list_counts, status=status, limit=limit, start=offset)
        if rows.get("status") == "not_saved":
            return _json(rows)
        total = _call(counts.count_total, status=status)
    found = rows.get("result") or []
    keep = ("name", "title", "status", "from_sheet", "warehouse_name", "item_total", "counted_total", "difference_total", "creation",
            "closed_at")
    return _json({"total": total.get("result"), "counts": [{k: row.get(k) for k in keep} for row in found],
                  "next_offset": offset + len(found) if len(found) == limit else None})


def stocktake_report(tool_input) -> str:
    """盘点结果：各项账面数、实盘数、差异；默认只列有差异或还没盘的（同 Cowork ``cowork_stocktake_report``）。"""
    count = str(tool_input.get("count") or "")
    data = _call(_counts().review_count, count)
    if data.get("status") == "not_saved":
        return _json(data)
    items = data.get("items") or []
    if not tool_input.get("all_items"):
        items = [r for r in items if not r.get("counted") or r.get("difference") or r.get("location_difference")]
    keep = ("code", "product_name", "unit", "warehouse_name", "book_qty", "counted_qty", "difference",
            "actual_positions")
    rows = [{k: r.get(k) for k in keep if r.get(k) not in (None, "")} | {"counted": bool(r.get("counted"))}
            for r in items[:ROWS_SHOWN]]
    head = data.get("task") or {}
    return _json({"count": count, "title": head.get("title"), "status": head.get("status"),
                  "from_sheet": head.get("from_sheet"), "warehouse": head.get("warehouse_name"), "items_total": head.get("item_total"),
                  "counted_total": head.get("counted_total"), "difference_total": head.get("difference_total"),
                  "adjustment": head.get("adjustment_no") or head.get("adjustment"),
                  "stock_changed": data.get("conflicts") or [], "listed": len(items), "items": rows})


def stocktake_create(tool_input) -> str:
    """同盘点页「新建」（盘点在库）：按这个仓此刻的结存抄一份快照。"""
    company, reason = _company(tool_input)
    if reason:
        return _json({"status": "not_saved", "reason": reason})
    with _in(company):
        return _json(_call(_counts().create_count, title=str(tool_input.get("title") or ""),
                           warehouse=str(tool_input.get("warehouse") or "") or None))


def stocktake_count(tool_input) -> str:
    """按物料代码或条码记一笔实盘数（同扫码录入：同一物料多笔累加）；recount 先把这件物料已记的数作废再记；
    码是某一台的号（车架号）时只作废这一台的记录，同车型别的台不动（D-292）。"""
    counts = _counts()
    count = str(tool_input.get("count") or "")
    code = str(tool_input.get("code") or "").strip()
    found = _call(counts.lookup_count, count=count, code=code)
    if found.get("status") == "not_saved":
        return _json(found)
    if found.get("not_product_code"):
        return _json({"status": "not_saved", "reason": found["not_product_code"]})
    if found.get("not_found"):
        return _json({"status": "not_saved", "reason": "not_found: no product has this code; add the product on the "
                                                       "stock count page or the products page first"})
    if found.get("candidates"):
        return _json({"status": "not_saved", "reason": "several products have this code: ask the user which one",
                      "candidates": found["candidates"]})
    if found.get("track_serial") and tool_input.get("qty") is not None:
        # 按台的要在盘点页逐台扫；先说清，不能先把已盘的作废了再记不进去
        return _json({"status": "not_saved", "reason": frappe._(counts.UNIT_BY_UNIT)})
    product = (found.get("product") or {}).get("name")
    unit = (found.get("unit") or {}).get("name")
    item = (found.get("unit_row") if unit else str(tool_input.get("row") or "")) or None  # 认到台：就是它那一行，不问（同网页录入框）
    places = [{"row": row["name"], "warehouse": row.get("warehouse_name") or "", "unit": row.get("unit") or "", "book_qty": row.get("book_qty")} for row in found.get("rows") or ()]
    if found.get("from_sheet") and not unit and len(places) > 1 and item not in [place["row"] for place in places]:
        # 上传的表里分几个仓名写的同一件货：交回各行让用户选
        return _json({"status": "not_saved", "reason": "the sheet lists this product in several places: ask the user which one, then "
                                                       "call again with its row", "places": places})
    if tool_input.get("recount"):
        cleared = _call(counts.recount_product, count=count, product=product, item=item, **({"serial": unit} if unit else {}))
        if cleared.get("status") == "not_saved" or tool_input.get("qty") is None:
            return _json(cleared)
    if tool_input.get("qty") is None:
        return _json({"status": "not_saved", "reason": "qty is required."})
    return _json(_call(counts.add_entry, count=count, qty=tool_input.get("qty"), item=item if found.get("from_sheet") else None, product=product,
                       warehouse=str(tool_input.get("warehouse") or "") or None,
                       location=str(tool_input.get("location") or "") or None,
                       request_id=f"cc:{uuid.uuid4().hex}"))  # 来源照页面录入（Desk）：记数来源只有 Desk / LINE / Import


def stocktake_close(tool_input) -> str:
    """结束盘点：照盘点页先取一次审阅令牌再结束（期间有人改了就照页面口径拒），只锁定结果、不动库存。"""
    counts = _counts()
    count = str(tool_input.get("count") or "")
    review = _call(counts.review_count, count)
    if review.get("status") == "not_saved":
        return _json(review)
    return _json(_call(counts.close_count, count, review_token=review.get("review_token")))


def preview_stocktake_close(tool_input) -> list:
    """「结束盘点」卡片上列的（只读）：哪份盘点、已盘几项、未盘几项（同盘点页结束前的确认）。"""
    from frappe import _

    task = _counts().get_count(str(tool_input.get("count") or ""))
    total, counted = int(task.get("item_total") or 0), int(task.get("counted_total") or 0)
    return [{"field": _("nav.stockCount"), "before": "", "after": str(task.get("title") or task.get("name") or "")},
            {"field": _("stock.count.countedRows"), "before": "", "after": str(counted)},
            {"field": _("stock.count.rowUncounted"), "before": "", "after": str(max(total - counted, 0))}]


def note_stocktake_close(tool_input) -> str:
    """卡片问句下面那一行事实：这份盘点所在仓的公司（名字）。"""
    task = _counts().get_count(str(tool_input.get("count") or ""))
    company = frappe.db.get_value("ERP Warehouse", task.get("warehouse"), "company") if task.get("warehouse") else None
    return str(frappe.db.get_value("ERP Company", company, "company_name") or "") if company else ""


def stocktake_adjust(tool_input) -> str:
    """按盘点结果生成物料调整单草稿（同盘点页「按盘点结果调整物料」；已有就回那一张）。不提交、不动库存。"""
    out = _call(_counts().adjustment_draft, str(tool_input.get("count") or ""))
    if out.get("status") == "not_saved":
        return _json(out)
    return _json({**out, "state": "draft"})


FILE_NOTE = ("Added to this conversation: the user opens it in the chat. It was not saved to any folder on the user's "
             "computer.")  # 同 Cowork ``FILES_ADDED_NOTE``（10-13 测试机：CC 说放进了「结果文件夹」，用户去电脑上找）


def stock_card_export(tool_input) -> str:
    """收发存报表（合并全部仓 / 分仓 / 汇总 / 汇总 · 分仓；Excel / PDF），调网页导出同一个 ``card_export.build``（权限、成本可见、
    范围都由它核），文件放进对话。工具跑在对话的后台任务里（30 分钟时限，不受网页请求 120 秒限制），大的也当场生成，同 Cowork
    的导出工具；不排网页的后台导出（那条做完只在网页上提示下载，对话里拿不到）。"""
    from pearnly_core.assistant import files as chat_files
    from pearnly_erp_portal.inventory import card_export

    company, reason = _company(tool_input)
    if reason:
        return _json({"status": "not_exported", "reason": reason})
    args = {key: tool_input.get(key) for key in card_export.ARGS if tool_input.get(key) not in (None, "")}
    with _in(company):
        try:
            built = card_export.build(**args)
            path = chat_files.add_to_conversation(built["filename"], built["content"],
                                                  card_export.content_type(args.get("format")))
        except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
            frappe.clear_messages()
            return _json({"status": "not_exported", "reason": str(error)[:300]})
    return _json({"status": "exported", "file": path, "files_added_to_chat": True, "files_note": FILE_NOTE})


LOOKUP_MAX = 50  # 一次最多回几行（同盘点列表的上限）；下一页按 next_offset 取
# 打字开卡能开的库存类卡片（声明 `inventory.cc_guide_inventory` / `cc_stock_guides` / `cc_guide` / `cc_guide_card`）
CARDS = ("inventory", "stock_in", "stock_out", "stock_transfer", "stock_adjust", "stocktake", "stock_card", "products")
NOT_IN_CONVERSATION = "not_in_conversation"
NO_COMPANY = "no_company"
NO_COMPANY_NOTE = ("This conversation is not filed under a company. Ask the user with ask_user which company, file this "
                   "conversation under it (pearnly_file_conversation), then go on.")
CARD_OPENED_NOTE = ("The card is open in this conversation. The reply is one short sentence in the user's language that "
                    "the details are picked on the card and confirmed there; it names no product, quantity or price and "
                    "asks for none, and nothing is recorded until the user confirms on the card.")
LOOKUP_KEEP = ("product", "product_name", "internal_code", "barcode", "warehouse_name", "unit", "qty_on_hand", "company_qty",
               "status", "unit_cost", "value")


def stock_lookup(tool_input) -> str:
    """在库查询（同库存页的列表：`stock.stock_overview` / `stock_count`，服务端按页取，不一次取全）：本对话公司的仓；
    search 同页面搜索框（名称、编码、条码），view=product 按物料合计（同页面「显示方式」）。成本按岗位遮蔽（看不到的给空，不是 0）。"""
    from pearnly_erp_portal.inventory import stock
    from pearnly_erp_portal.masters import cc_tools

    company = cc_tools.filed()
    if not company:
        return _json({"status": "not_read", "reason": NO_COMPANY, "note": NO_COMPANY_NOTE})
    query = {"q": str(tool_input.get("search") or "").strip() or None,
             "warehouse": str(tool_input.get("warehouse") or "").strip() or None,
             "view": "product" if tool_input.get("view") == "product" else None}
    offset = max(0, int(tool_input.get("offset") or 0))
    limit = max(1, min(int(tool_input.get("limit") or LOOKUP_MAX), LOOKUP_MAX))
    try:
        # 明确在本对话公司下查（`masters.company.acting`，不在本人可用公司里的拒）：工具上下文认不得这家时会退回本人当前公司，
        # 那样会把别家的库存当成这家的答出去
        with _in(company):
            rows = stock.stock_overview(start=offset, limit=limit, **query)
            total = stock.stock_count(**query)
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.clear_messages()
        return _json({"status": "not_read", "reason": str(error)[:300]})
    out = {"rows": [{key: row.get(key) for key in LOOKUP_KEEP if key in row} for row in rows], "total": total}
    if offset + len(rows) < total:
        out["next_offset"] = offset + len(rows)
    return _json(out)


def open_card(tool_input) -> str:
    """打字说要入库 / 出库 / 调拨 / 调整 / 查库存 / 盘点 / 收发存报表：只在本对话打开那张卡（共用引擎 `assistant.guide.run.start`，
    同输入框上方的业务菜单）；物料、数量、单价都由用户在卡上选填，CC 不经手数值（同收款开卡，用户 11-16）。开不了（不是直写对话、
    没有这项功能、这家公司的账本不出这项）回原因。"""
    from pearnly_core.assistant.guide import run

    session = str((getattr(frappe.local, "pearnly_assistant", None) or {}).get("session_id") or "")
    if not session:
        return _json({"status": "not_opened", "reason": NOT_IN_CONVERSATION})
    business = str(tool_input.get("business") or "")
    if business not in CARDS:
        return _json({"status": "not_opened", "reason": "unknown_business"})
    try:
        found = run.start(session, business)
        frappe.db.commit()
    except (frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError) as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return _json({"status": "not_opened", "reason": str(error)[:300]})
    return _json({"status": "opened", "run": found.get("run"), "note": CARD_OPENED_NOTE})


COMPANY_PROP = {"type": "string", "description": "Only when the stock count is for another company than the one this "
                                                 "conversation is filed under: that company's id, after checking with "
                                                 "the user."}

TOOLS = [
    {"name": "erp_stocktake_list", "label": "Listed stock counts",
     "description": "The company's stock counts (stocktakes), newest first: name, title, status (Active = counting, Closed = "
                    "finished with differences not adjusted yet, Posted = finished and adjusted), warehouse and totals. from_sheet = 1: "
                    "made from an uploaded sheet, compared with that sheet only and never adjusted into stock. "
                    f"Up to {LIST_MAX} per call; pass next_offset as offset for the next page.",
     "input_schema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["Active", "Closed", "Posted"]},
         "offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": LIST_MAX},
         "company": COMPANY_PROP}},
     "handler": "pearnly_erp_portal.inventory.cc_tools.stocktake_list"},
    {"name": "erp_stocktake_report", "label": "Viewed a stock count",
     "description": "Book quantity, counted quantity and difference per item of a stock count; by default only items with "
                    f"a difference, found elsewhere or not counted yet (up to {ROWS_SHOWN}), all_items for everything. "
                    "stock_changed lists items whose stock moved during counting (they must be counted again before "
                    "finishing); adjustment is its product adjustment once made.",
     "input_schema": {"type": "object", "properties": {"count": {"type": "string"}, "all_items": {"type": "boolean"}},
                      "required": ["count"]},
     "handler": "pearnly_erp_portal.inventory.cc_tools.stocktake_report"},
    {"name": "erp_stocktake_create", "label": "Created a stock count",
     "description": "Start a stock count of one warehouse, like New on the stock count page: the warehouse's stock now "
                    "becomes the book quantities. warehouse is needed when the company has more than one; ask the user "
                    "which one.",
     "input_schema": {"type": "object", "properties": {"title": {"type": "string"}, "warehouse": {"type": "string"},
                                                       "company": COMPANY_PROP}, "required": ["title"]},
     "handler": "pearnly_erp_portal.inventory.cc_tools.stocktake_create"},
    {"name": "erp_stocktake_count", "label": "Recorded a count",
     "description": "Record a counted quantity for a product by code or barcode, like scanning on the page: entries for "
                    "the same product add up. Warehouse defaults to the product's book warehouse; give it when it was "
                    "found in another warehouse, and location (the shelf) when the user says where it was found. recount true voids that product's earlier counts first and then "
                    "records qty; when code is one unit's own number (a VIN), only that unit's count is voided, and voided in the answer "
                    "is how many records were cleared. For a count with from_sheet = 1 the answer may list places: the sheet has this product on several "
                    "lines; ask the user which one and call again with row.",
     "input_schema": {"type": "object", "properties": {
         "count": {"type": "string"}, "code": {"type": "string"}, "qty": {"type": "number", "minimum": 0},
         "warehouse": {"type": "string"}, "location": {"type": "string"}, "recount": {"type": "boolean"}, "row": {"type": "string"}},
         "required": ["count", "code"]},
     "handler": "pearnly_erp_portal.inventory.cc_tools.stocktake_count"},
    {"name": "erp_stocktake_close", "label": "Finished a stock count",
     "description": "Finish a stock count: the counts are locked and the differences worked out; stock does not change "
                    "yet. Only when the user says counting is done; the user sees Allow / Deny first. Then make the "
                    "adjustment with erp_stocktake_adjust if the user wants the stock corrected (not for a count with from_sheet = 1).",
     "input_schema": {"type": "object", "properties": {"count": {"type": "string"}}, "required": ["count"]},
     "approval": True,
     "ask": "Finish this stock count?",
     "note": "pearnly_erp_portal.inventory.cc_tools.note_stocktake_close",
     "preview": "pearnly_erp_portal.inventory.cc_tools.preview_stocktake_close",
     "handler": "pearnly_erp_portal.inventory.cc_tools.stocktake_close"},
    {"name": "erp_stocktake_adjust", "label": "Created an adjustment from a stock count",
     "description": "Make the product adjustment for a finished stock count's differences, like Adjust products from "
                    "count results on the page. It is a draft: stock changes only when the user submits it on its page "
                    "(give the user its number). If the count already has one, that one is returned.",
     "input_schema": {"type": "object", "properties": {"count": {"type": "string"}}, "required": ["count"]},
     "handler": "pearnly_erp_portal.inventory.cc_tools.stocktake_adjust"},
    {"name": "erp_stock_card_export", "label": "Exported the stock receipt-issue report",
     "description": "The stock receipt-issue report as a file in this conversation, like Export on the stock page (the "
                    "MR.ERP layouts): report all = every warehouse together, by_warehouse = each "
                    "warehouse separately, summary = one line per product, summary_by_warehouse = one line per product in "
                    "each warehouse; format xlsx or pdf. Dates are YYYY-MM-DD. Product and "
                    "warehouse ranges are codes, both ends included; leave them out for everything (warehouse range only "
                    "for by_warehouse and summary_by_warehouse). Ask the user which report, format and dates when they did not say.",
     "input_schema": {"type": "object", "properties": {
         "report": {"type": "string", "enum": ["all", "by_warehouse", "summary", "summary_by_warehouse"]},
         "format": {"type": "string", "enum": ["xlsx", "pdf"]},
         "date_from": {"type": "string"}, "date_to": {"type": "string"},
         "product_from": {"type": "string"}, "product_to": {"type": "string"},
         "warehouse_from": {"type": "string"}, "warehouse_to": {"type": "string"}, "company": COMPANY_PROP},
         "required": ["report", "format", "date_from", "date_to"]},
     "handler": "pearnly_erp_portal.inventory.cc_tools.stock_card_export"},
    {"name": "erp_stock_lookup", "label": "Looked up stock",
     "description": "Stock on hand of the company this conversation is filed under, like the stock page: by warehouse "
                    "(one row per product and warehouse) or view product (each product totalled over the company's "
                    "warehouses). search is the page's search box (name, code or barcode); warehouse is a warehouse of "
                    "this company. company_qty is the product's total over all warehouses; status ok, low or out. "
                    "unit_cost and value are empty for people who cannot see costs. Products with nothing on hand are "
                    f"left out, like on the page. Up to {LOOKUP_MAX} rows per call; pass next_offset as offset for the next "
                    "page; total is how many match.",
     "input_schema": {"type": "object", "properties": {
         "search": {"type": "string", "maxLength": 140}, "warehouse": {"type": "string"},
         "view": {"type": "string", "enum": ["position", "product"]},
         "offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer", "minimum": 1, "maximum": LOOKUP_MAX}}},
     "handler": "pearnly_erp_portal.inventory.cc_tools.stock_lookup"},
    {"name": "erp_stock_guide", "label": "Opened a stock card", "modes": ["chat"],
     "description": "Opens a stock card in this conversation; it is the only way stock in (receive), stock out (issue), a "
                    "stock transfer or a product adjustment the user wants recorded is recorded here, and it also opens the "
                    "stock list export (inventory), the stock count (stocktake) and the stock receipt-issue report "
                    "(stock_card) and the products card (products: add, edit or disable a product, manage categories). On the card the user picks the warehouse, products, quantities and prices and confirms; "
                    "nothing is recorded until they do, and this tool takes no products, quantities or prices. Questions "
                    "about how much is on hand are answered with erp_stock_lookup, without a card.",
     "input_schema": {"type": "object", "properties": {"business": {"type": "string", "enum": list(CARDS)}},
                      "required": ["business"]},
     "handler": "pearnly_erp_portal.inventory.cc_tools.open_card"},
]

STEP_NAMES = {
    "erp_stocktake_list": "Listing stock counts",
    "erp_stocktake_report": "Viewing a stock count",
    "erp_stocktake_create": "Creating a stock count",
    "erp_stocktake_count": "Recording a count",
    "erp_stocktake_close": "Finishing a stock count",
    "erp_stocktake_adjust": "Creating an adjustment from a stock count",
    "erp_stock_card_export": "Exporting the stock receipt-issue report",
    "erp_stock_lookup": "Looking up stock",
    "erp_stock_guide": "Opening a stock card",
}
