"""流程用例：看板表格与已结束盘点的「导出」弹窗（ERP 与 Cowork 同一份写法，用户 12-27）：范围只由弹窗定，不带页头的搜索与筛选。

看板：默认看板里建 4 张卡（过期的、明天到期带标签的、没有到期日指给本人的、做完的）；页头搜着别的字再点「导出 Excel」→ 弹窗三格都是全部，
直接导出是整块看板；成员、标签、到期各选一次，只有对得上的；都不符合的在弹窗里说。
盘点（造一份两个仓、已结束的）：页面上只看未盘点又搜着别的字，点「导出」→ 仅显示、仓库都是全部；整份、有差异、未盘点、两个仓各一次、仓与有差异一起，与造的行数对。
"""
from __future__ import annotations

import base64
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_collection_slips import _grid  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402
from export_dialog_lib import DIALOG  # noqa: E402

TITLE = "看板表格、已结束盘点的「导出」弹窗：每次按默认打开、不带页头筛选，出来的只由弹窗里的几格定"
PRODUCTS = {"erp": ("ERP", "pearnly_erp_portal", "pearnly-tasks", "pearnly-stock-count"),
            "cowork": ("Cowork", "pearnly_cowork", "pearnly-work", "pearnly-stocktake")}
CARDS = {"直接导出": ({}, ["late", "soon", "mine", "done"]), "成员": ({"member": "__me"}, ["mine"]), "标签": ({"label": "LABEL"}, ["soon"]),
         "已过期": ({"due": "overdue"}, ["late"]), "没有到期日": ({"due": "none"}, ["mine"]), "标签加已过期": ({"label": "LABEL", "due": "overdue"}, [])}
# 盘点弹窗里各选一次 → (改哪几格, 应有几行)；WH-1 / WH-2 换成那两个仓
ONLY = {"整份": ({}, 3), "有差异": ({"only": "differences"}, 1), "未盘点": ({"only": "uncounted"}, 1), "甲仓": ({"warehouse": 1}, 2),
        "乙仓": ({"warehouse": 2}, 1), "甲仓有差异": ({"warehouse": 1, "only": "differences"}, 1), "乙仓有差异": ({"warehouse": 2, "only": "differences"}, 0)}


def prepare(lab, manifest):
    product = manifest.get("product") or "erp"
    word, app, board, count = PRODUCTS[product]
    company = ""
    if product == "erp":
        from erp_lib import company as dataset_company

        company = dataset_company(manifest)
    return lab.python(manifest["site"], f"""
from {app}.work import service
word, tag, me = {word!r}, {uuid.uuid4().hex[:6]!r}, "admin@{product}.regression"
frappe.set_user(me)
default = frappe.get_all(word + " Work Board", filters={{"is_default": 1}}, pluck="name", order_by="creation asc", limit_page_length=1)[0]
first = frappe.get_all(word + " Work Column", filters={{"board": default, "archived": 0}}, pluck="name", order_by="position asc", limit_page_length=1)[0]
day, titles = frappe.utils.add_days, {{}}
label = frappe.get_all(word + " Work Label", filters={{"board": default}}, pluck="name", limit_page_length=1)
if not label:
    raise RuntimeError("default board has no label")
for key, due, done in (("late", -3, 0), ("soon", 1, 0), ("mine", None, 0), ("done", -3, 1)):
    titles[key] = f"export {{tag}} {{key}}"
    name = service.create(titles[key], first)["name"]
    frappe.db.set_value(word + " Work Card", name, {{"due_date": day(frappe.utils.nowdate(), due) if due else None, "completed": done}}, update_modified=False)
    for doctype, field, value in ([(word + " Work Card Assignee", "user", me)] if key == "mine" else []) + ([(word + " Work Card Label", "label", label[0])] if key == "soon" else []):
        frappe.get_doc({{"doctype": doctype, "parent": name, "parenttype": word + " Work Card", "parentfield": "labels" if field == "label" else "assignees", "idx": 1, field: value}}).db_insert()
frappe.db.commit()
whole = frappe.db.count(word + " Work Card", {{"board": default, "archived": 0, "is_template": 0}})
# 一份盘点里两个仓：甲仓一件有差异、一件没盘到，乙仓一件数对了
if word == "ERP":
    from pearnly_erp_portal.inventory import contracts, count as counts, documents, warehouses
    from pearnly_erp_portal.masters import company as companies
    from pearnly_erp_portal.products import service as products
    co = {company!r}
    companies.set_active_company(co)
    places = [warehouses.ensure_for_company(co, f"คลังส่งออก {{tag}} {{n}}") for n in (1, 2)]  # 接了账本的公司也放行的那条
    goods = [products.create_product(product_name=f"สินค้าส่งออก {{tag}} {{n}}", unit="ชิ้น", unit_price=100, default_cost=10)["name"] for n in (1, 2)]
    frappe.db.commit()
    for place, some in ((places[0], goods), (places[1], goods[:1])):
        documents.create_entry(direction="in", posting_date=frappe.utils.nowdate(), warehouse=place, submit=True,
                               lines=[{{"product": item, "qty": 5, "unit": "ชิ้น", "unit_cost": 10, "warehouse": place}} for item in some])
    count = counts.create_count(title=f"export {{tag}}", warehouse=places[0])["name"]
    for place, qty in ((places[0], 3), (places[1], 5)):
        counts.add_entry(count=count, product=goods[0], qty=qty, warehouse=place, request_id=f"export-{{tag}}-{{qty}}")
    counts.post_count(count, review_token=counts.review_count(count)["review_token"])
    frappe.db.commit()
    items = [[row["warehouse"], bool(row["counted"]), float(row["difference"] or 0)] for row in counts.list_items(count=count, limit=0)]
else:
    import io, uuid
    from openpyxl import load_workbook
    from pearnly_cowork.stocktake import service as stocktake, upload
    places, count = ["WH-A " + tag, "WH-B " + tag], str(uuid.uuid4())
    book = load_workbook(io.BytesIO(upload.template()))
    fields = [field for field, _key in upload.upload_sheet.FIELD_LABELS]
    for code, place, actual in (("A", places[0], 3), ("B", places[0], None), ("C", places[1], 5)):
        row = {{"product_code": f"EX{{tag}}{{code}}", "product_name": f"export {{code}}", "unit": "ชิ้น", "book_qty": 5, "actual_qty": actual, "warehouse": place}}
        book.active.append([row.get(field) for field in fields])
    made = io.BytesIO()
    book.save(made)
    upload.create(f"export {{tag}}", count, made.getvalue())
    stocktake.close(count)
    frappe.db.commit()
    items = [[row.warehouse, row.actual_qty is not None, float(row.actual_qty) - float(row.book_qty) if row.actual_qty is not None else 0]
             for row in frappe.get_all("Cowork Stocktake Item", filters={{"task": count}}, fields=["warehouse", "book_qty", "actual_qty"], limit_page_length=0)]
print(json.dumps({{"tag": tag, "titles": titles, "label": label[0], "whole": whole, "count": count, "items": items, "places": places, "board": {board!r}, "page": {count!r}}}))
""")


HEAD = JS + DIALOG + "const field=n=>cur_page.page.page.fields_dict[n]; const button=()=>all('.pearnly-work-table-bar button')[0];"


def steps(params, camera_code=None):
    out = [{"name": "看板 页头筛着时打开", "shot": True, "js": HEAD + f"""
await go({params["board"]!r},'view','table'); await until(()=>button()&&field('due'),20000); await field('due').set_value('overdue'); await field('keyword').set_value('no such card');
await sleep(1200); await idle(); button().click(); const d=await shown_dialog(); await sleep(500);
return {{shown:all('.pearnly-work-table .dt-row:not(.dt-row-header):not(.dt-row-filter)').length,values:values(d),labels:labels(d),wide:wide()}};"""}]
    for name, (changes, _keys) in CARDS.items():
        changes = {key: params["label"] if value == "LABEL" else value for key, value in changes.items()}
        start = "" if name == "直接导出" else "button().click(); "
        out.append({"name": f"看板 {name}", "js": HEAD + f"{start}const d=await shown_dialog(); await sleep(400); await change(d,{js_value(changes)}); const out=await file(d); if(d.display) d.hide(); await sleep(400); return out;"})
    if True:
        out.append({"name": "盘点 打开", "shot": True, "js": HEAD + f"""
await go({params["page"]!r},{params["count"]!r}); await until(()=>field('only')&&field('search'),20000); await field('only').set_value('uncounted'); await field('search').set_value('no such product'); await sleep(900); await idle();
const page=[field('only').get_value(),field('search').get_value()]; const d=await open('导出'); if(!d) return {{error:'no dialog'}};
return {{page,stores:words(d,'warehouse'),values:values(d),labels:labels(d),wide:wide()}};"""})
        for name, (changes, _want) in ONLY.items():
            changes = {key: params["places"][value - 1] if key == "warehouse" else value for key, value in changes.items()}
            start = "" if name == "整份" else "await open('导出'); "
            out.append({"name": f"盘点 {name}", "js": HEAD + f"{start}const d=await shown_dialog(); await change(d,{js_value(changes)}); const out=await file(d); if(d.display) d.hide(); await sleep(400); return out;"})
    return out


def _sheet(seen, at=0) -> list:
    return list(_grid(base64.b64decode(seen["b64"])).values())[at]


NOTHING = "没有可显示的内容"


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened = by.get("看板 页头筛着时打开") or {}
    checks = [{"case": "board: nothing on the page, the dialog still opens on its defaults", "seen": opened,
               "ok": opened.get("shown") == 0 and opened.get("values") == {"member": "all", "label": "all", "due": "all"} and opened.get("wide") is True}]
    for name, (_changes, keys) in CARDS.items():
        seen = by.get(f"看板 {name}") or {}
        if not seen.get("b64"):
            checks.append({"case": f"board: {name}", "seen": seen, "expect": keys, "ok": not keys and seen.get("said") == NOTHING and seen.get("open") is True})
            continue
        rows = [row[0] for row in _sheet(seen)[1:]]
        got = [key for key, title in params["titles"].items() if title in rows]
        ok = sorted(got) == sorted(keys) and seen.get("open") is False and seen.get("method") == "POST"
        checks.append({"case": f"board: {name}", "seen": [got, len(rows)], "expect": keys, "ok": ok and (name != "直接导出" or len(rows) == params["whole"])})
    opened = by.get("盘点 打开") or {}
    found = opened.get("values") or {}
    checks.append({"case": "count: the page is narrowed, the dialog still opens on everything", "seen": opened, "ok": opened.get("page") == ["uncounted", "no such product"] and set(found) == {"only", "warehouse"} and set(found.values()) == {"all"} and len(opened.get("stores") or []) == 3 and opened.get("wide") is True})
    for name in ONLY:
        seen, want = by.get(f"盘点 {name}") or {}, ONLY[name][1]
        got = _count_rows(seen) if seen.get("b64") else seen
        checks.append({"case": f"count: {name}", "seen": got, "expect": want, "ok": got == want if want else seen.get("said") == NOTHING})
    return checks


def _count_rows(seen) -> int:
    """汇总表里的行数：表头是第一格以外也填满的那一行，下面有编码的都是。"""
    rows = _sheet(seen)
    head = next(at for at, row in enumerate(rows) if sum(1 for cell in row if cell) >= 6)
    return sum(1 for row in rows[head + 1:] if row and row[0] and sum(1 for cell in row if cell) >= 4)


def verify(lab, manifest, params, camera_code=None):
    """造的那份盘点确实是两个仓：甲仓一行有差异、一行没盘，乙仓一行数对了。"""
    first, second = params["places"]
    return [{"case": "the count has two warehouses", "saved": params["items"],
             "ok": sorted(params["items"], key=str) == sorted([[first, True, -2.0], [first, False, 0], [second, True, 0]], key=str)}]
