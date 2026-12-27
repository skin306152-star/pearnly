"""流程用例：看板表格与已结束盘点的「导出」弹窗（ERP 与 Cowork 同一份写法，用户 12-27）：范围只由弹窗定，不带页头的搜索与筛选。

看板：默认看板里建 4 张卡（过期的、明天到期带标签的、没有到期日指给本人的、做完的）；页头搜着别的字再点「导出 Excel」→ 弹窗三格都是全部，
直接导出是整块看板；成员、标签、到期各选一次，只有对得上的；都不符合的在弹窗里说。
盘点（有已结束盘点的那套数据）：页面上只看未盘点又搜着别的字，点「导出」→ 仅显示、仓库都是全部；整份、只看有差异、只看未盘点各一次，与库里逐行对。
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
ONLY = {"整份": {}, "有差异": {"only": "differences"}, "未盘点": {"only": "uncounted"}}


def prepare(lab, manifest):
    product = manifest.get("product") or "erp"
    word, app, board, count = PRODUCTS[product]
    if product == "erp":
        from erp_lib import ensure_documents

        ensure_documents(lab, manifest)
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
if word == "ERP":
    count = next(iter(frappe.get_all("ERP Stock Count", filters={{"status": "Posted"}}, pluck="name", order_by="creation desc", limit_page_length=1)), "")
    from pearnly_erp_portal.inventory import contracts, count as counts
    from pearnly_erp_portal.masters import company as companies
    if count:
        companies.set_active_company(frappe.db.get_value("ERP Warehouse", frappe.db.get_value("ERP Stock Count", count, "warehouse"), "company"))
        frappe.db.commit()
        items = counts.list_items(count=count, limit=0)
        rows = {{key: len(contracts.count_rows(items, only=only)) for key, only in (("整份", ""), ("有差异", "differences"), ("未盘点", "uncounted"))}}
else:
    count = {next((row["name"] for row in manifest.get("dataset_counts") or [] if row.get("status") == "closed"), "")!r}
    items = frappe.get_all("Cowork Stocktake Item", filters={{"task": count}}, fields=["book_qty", "actual_qty"], limit_page_length=0) if count else []
    rows = {{"整份": len(items), "有差异": sum(1 for row in items if row.actual_qty is not None and row.actual_qty != row.book_qty),
            "未盘点": sum(1 for row in items if row.actual_qty is None)}}
print(json.dumps({{"tag": tag, "titles": titles, "label": label[0], "whole": whole, "count": count, "rows": rows if count else {{}}, "board": {board!r}, "page": {count!r}}}))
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
    if params["count"]:
        out.append({"name": "盘点 打开", "shot": True, "js": HEAD + f"""
await go({params["page"]!r},{params["count"]!r}); await until(()=>field('only')&&field('search'),20000); await field('only').set_value('uncounted'); await field('search').set_value('no such product'); await sleep(900); await idle();
const page=[field('only').get_value(),field('search').get_value()]; const d=await open('导出'); if(!d) return {{error:'no dialog'}};
return {{page,values:values(d),labels:labels(d),wide:wide()}};"""})
        for name, changes in ONLY.items():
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
    if params["count"]:
        opened = by.get("盘点 打开") or {}
        found = opened.get("values") or {}
        checks.append({"case": "count: the page is narrowed, the dialog still opens on everything", "seen": opened, "ok": opened.get("page") == ["uncounted", "no such product"] and "only" in found and set(found.values()) == {"all"} and opened.get("wide") is True})
        for name in ONLY:
            seen, want = by.get(f"盘点 {name}") or {}, params["rows"][name]
            got = _count_rows(seen) if seen.get("b64") else seen
            checks.append({"case": f"count: {name}", "seen": got, "expect": want, "ok": got == want if want else seen.get("said") == NOTHING})
    return checks


def _count_rows(seen) -> int:
    """汇总表里的行数：表头是第一格以外也填满的那一行，下面有编码的都是。"""
    rows = _sheet(seen)
    head = next(at for at, row in enumerate(rows) if sum(1 for cell in row if cell) >= 6)
    return sum(1 for row in rows[head + 1:] if row and row[0] and sum(1 for cell in row if cell) >= 4)


def verify(lab, manifest, params, camera_code=None):
    return []
