"""流程用例：「导出」弹窗要的超过 1000 行时走后台（ERP 库存、已结束盘点、看板表格；Cowork 已结束盘点、看板表格）：排队、做完页面自己下载，
一行不少、不重；同一个弹窗里收窄到 1000 行以内的当场给。

各造 1100 行（只在这一格，结束时删掉）：ERP 一个仓 1100 件有结存的物料，拿这个仓开一份盘点；看板 1100 张卡，其中 3 张过期；Cowork 上传 1100 行的盘点表。
"""
from __future__ import annotations

import base64
import csv
import io
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import js_value  # noqa: E402
from export_dialog_board import HEAD, PRODUCTS, _sheet  # noqa: E402

TITLE = "「导出」弹窗要的超过 1000 行：库存、已结束盘点、看板都走后台，做完自己下载、一行不少；收窄到 1000 行以内当场给"
MANY, LATE = 1100, 3


def prepare(lab, manifest):
    product = manifest.get("product") or "erp"
    word, app, board, page = PRODUCTS[product]
    company = ""
    if product == "erp":
        from erp_lib import company as dataset_company

        company = dataset_company(manifest)
    return lab.python(manifest["site"], f"""
from {app}.work import service
word, tag, me, MANY = {word!r}, {uuid.uuid4().hex[:6].upper()!r}, "admin@{product}.regression", {MANY}
frappe.set_user(me)
now, base = str(frappe.utils.now()), ["name", "creation", "modified", "owner", "modified_by"]
def rows(doctype, fields, values):
    frappe.db.bulk_insert(doctype, [*base, *fields], [(name, now, now, me, me, *rest) for name, *rest in values])
default = frappe.get_all(word + " Work Board", filters={{"is_default": 1}}, pluck="name", order_by="creation asc", limit_page_length=1)[0]
first = frappe.get_all(word + " Work Column", filters={{"board": default, "archived": 0}}, pluck="name", order_by="position asc", limit_page_length=1)[0]
sample = frappe.get_doc(word + " Work Card", service.create(f"EXM{{tag}}C-sample", first)["name"])
extra = ["workspace"] if frappe.get_meta(word + " Work Card").has_field("workspace") else []
late = frappe.utils.add_days(frappe.utils.nowdate(), -3)
rows(word + " Work Card", ["board", "board_list", "title", "position", "completed", "archived", "is_template", "due_date", *extra],
     [(f"EXM{{tag}}C{{n:04}}", default, first, f"EXM{{tag}}C{{n:04}}", 100000 + n, 0, 0, 0, late if n < {LATE} else None, *[sample.get(field) for field in extra]) for n in range(MANY)])
overdue = [f"EXM{{tag}}C{{n:04}}" for n in range({LATE})]
out = {{"tag": tag, "sample": sample.name, "overdue": overdue, "cards": frappe.db.count(word + " Work Card", {{"board": default, "archived": 0, "is_template": 0}})}}
if word == "ERP":
    from pearnly_erp_portal.inventory import count as counts, stock, warehouses
    from pearnly_erp_portal.masters import company as companies
    companies.set_active_company({company!r})
    place = warehouses.ensure_for_company({company!r}, f"คลังส่งออกมาก {{tag}}")
    goods = [f"EXM{{tag}}P{{n:04}}" for n in range(MANY)]
    rows("ERP Product", ["product_name", "code", "code_key", "unit", "base_unit", "is_active"], [(name, f"many {{name}}", name, name, "ชิ้น", "ชิ้น", 1) for name in goods])
    rows("ERP Stock Balance", ["product", "warehouse", "qty_on_hand", "cost_known", "unit_cost", "value"],
         [(f"BAL-{{name}}-{{place}}", name, place, n + 1, 1, 10, (n + 1) * 10) for n, name in enumerate(goods)])
    frappe.db.commit()
    count = counts.create_count(title=f"export many {{tag}}", warehouse=place)["name"]
    counts.add_entry(count=count, product=goods[0], qty=1, warehouse=place, request_id=f"export-many-{{tag}}")
    counts.close_count(count, review_token=counts.review_count(count)["review_token"])
    out.update(place=place, count=count, codes=goods, stock=[[row["code"], row["warehouse_name"], float(row["qty_on_hand"])] for row in stock.stock_overview(limit=0)])
else:
    import io, uuid
    from openpyxl import load_workbook
    from pearnly_cowork.stocktake import service as stocktake, upload
    count = str(uuid.uuid4())
    book = load_workbook(io.BytesIO(upload.template()))
    fields = [field for field, _key in upload.upload_sheet.FIELD_LABELS]
    codes = [f"EXM{{tag}}P{{n:04}}" for n in range(MANY)]
    for code in codes:
        row = {{"product_code": code, "product_name": "many " + code, "unit": "ชิ้น", "book_qty": 5, "actual_qty": 5, "warehouse": "WH-M"}}
        book.active.append([row.get(field) for field in fields])
    made = io.BytesIO()
    book.save(made)
    upload.create(f"export many {{tag}}", count, made.getvalue())
    stocktake.close(count)
    out.update(count=count, codes=codes)
frappe.db.commit()
print(json.dumps({{**out, "board": {board!r}, "page": {page!r}, "word": word, "jobs": frappe.get_all("Pearnly Export", pluck="name", limit_page_length=0)}}))
""")


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core.exports import service
frappe.set_user("Administrator")
like = ["like", "EXM{params['tag']}%"]
frappe.db.delete({params['word']!r} + " Work Card", {{"name": like}})
frappe.delete_doc({params['word']!r} + " Work Card", {params['sample']!r}, ignore_permissions=True, force=True)
if {(params['word'] == 'ERP')!r}:
    for doctype in ("ERP Stock Count Item", "ERP Stock Count Entry"):
        frappe.db.delete(doctype, {{"count": {params['count']!r}}})
    frappe.db.delete("ERP Stock Count", {{"name": {params['count']!r}}})
    frappe.db.delete("ERP Stock Balance", {{"product": like}})
    frappe.db.delete("ERP Product", {{"name": like}})
frappe.db.set_value("Pearnly Export", {{"name": ["not in", {params['jobs']!r} or [""]]}}, "expires_at", "2020-01-01 00:00:00", update_modified=False)
service.sweep()
frappe.db.commit()
print("{{}}")
""")


def steps(params, camera_code=None):
    ask = "const out=await file(d); if(d.display) d.hide(); await sleep(400); return out;"
    out = [{"name": "看板 整块", "shot": True, "js": HEAD + f"await go({params['board']!r},'view','table'); await until(()=>button(),30000); button().click(); const d=await shown_dialog(); await sleep(500); {ask}"},
           {"name": "看板 已过期", "js": HEAD + f"button().click(); const d=await shown_dialog(); await sleep(400); await change(d,{js_value({'due': 'overdue'})}); {ask}"},
           {"name": "盘点 整份", "shot": True, "js": HEAD + f"await go({params['page']!r},{params['count']!r}); await until(()=>field('only'),30000); const d=await open('导出'); if(!d) return {{error:'no dialog'}}; {ask}"}]
    if params["word"] == "ERP":
        out += [{"name": "库存 全部", "shot": True, "js": HEAD + f"await go('pearnly-inventory'); await until(()=>field('view'),30000); const d=await open('导出'); if(!d) return {{error:'no dialog'}}; {ask}"},
                {"name": "库存 一件", "js": HEAD + f"const d=await open('导出'); await change(d,{js_value({'product': params['codes'][7]})}); {ask}"}]
    return out


def _codes(seen, at) -> list:
    """盘点工作簿第一张表里我们造的编码；看板表的标题（``at``：哪一格）。"""
    return [row[at] for row in _sheet(seen) if len(row) > at and str(row[at]).startswith("EXM")]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}

    def brief(seen, **more):
        return {**{key: seen.get(key) for key in ("status", "background", "open", "said", "error")}, **more}

    whole, late, count = by.get("看板 整块") or {}, by.get("看板 已过期") or {}, by.get("盘点 整份") or {}
    want = [f"EXM{params['tag']}C{n:04}" for n in range(MANY)]
    titles = _codes(whole, 0) if whole.get("b64") else []
    mine = [title for title in titles if title in set(want)]
    total = len(_sheet(whole)) - 1 if whole.get("b64") else 0
    found = [title for title in _codes(late, 0) if title in set(want)] if late.get("b64") else []
    codes = _codes(count, 0) if count.get("b64") else []
    checks = [
        {"case": "board: more than 1000 cards are made in the background, every card once", "seen": brief(whole, mine=len(mine), total=total), "expect": params["cards"],
         "ok": whole.get("background") is True and whole.get("open") is False and mine == want and total == params["cards"]},
        {"case": "board: narrowed below 1000 it is given at once", "seen": brief(late, found=found), "expect": params["overdue"],
         "ok": not late.get("background") and late.get("open") is False and sorted(found) == params["overdue"]},
        {"case": "count: more than 1000 lines are made in the background, every line once", "seen": brief(count, codes=len(codes)), "expect": MANY,
         "ok": count.get("background") is True and count.get("open") is False and sorted(codes) == params["codes"]},
    ]
    if params["word"] != "ERP":
        return checks
    everything, one = by.get("库存 全部") or {}, by.get("库存 一件") or {}

    def lines(seen):
        rows = list(csv.reader(io.StringIO(base64.b64decode(seen["b64"]).decode("utf-8-sig"))))[1:] if seen.get("b64") else []
        return sorted([row[1], row[5], float(row[7] or 0)] for row in rows)

    return checks + [
        {"case": "stock: more than 1000 lines are made in the background, every line once", "seen": brief(everything, lines=len(lines(everything))), "expect": len(params["stock"]),
         "ok": everything.get("background") is True and everything.get("open") is False and lines(everything) == sorted(params["stock"]) and len(params["stock"]) > 1000},
        {"case": "stock: one product is given at once", "seen": brief(one, lines=lines(one)),
         "ok": not one.get("background") and one.get("open") is False and [[row[0], row[2]] for row in lines(one)] == [[params["codes"][7], 8.0]]},
    ]


def verify(lab, manifest, params, camera_code=None):
    """后台那几份真的排过任务、都做成了。"""
    jobs = lab.python(manifest["site"], f"""
print(json.dumps(frappe.get_all("Pearnly Export", filters={{"name": ["not in", {params['jobs']!r} or [""]]}}, fields=["status", "build_method"], limit_page_length=0)))
""")
    return [{"case": "each background export has its own finished job", "saved": jobs,
             "ok": len(jobs) == (3 if params["word"] == "ERP" else 2) and all(job["status"] == "done" for job in jobs)}]
