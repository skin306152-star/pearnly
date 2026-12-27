"""流程用例：ERP 采购、销售、库存、收发存报表的「导出」弹窗（用户 12-27）：范围只由弹窗定，不带列表上的搜索与筛选。

采购、销售各在 2026-04 建几张条件不同的单，另有一天 1200 张；列表上挂着搜索与筛选再打开弹窗：
- 每一格仍是默认（日期空、其余「全部」），直接导出的是这家公司的全部——库里几张就几张，数据多走后台，次序同列表；
- 弹窗里选条件，出来的只有对得上的；一条都没有在弹窗里说，不出文件；
- 库存：默认按仓库、全部；仓库、物料、数量各选一次，按物料看时数量按各仓合计比；与库里结存逐行对；
- 收发存报表：页头日期改过，弹窗仍是本月 1 日到今天。
只看自己的岗位（没勾「看全部记录」）导出的只有自己录的；分批取出来的明细与单据对得上。
"""
from __future__ import annotations

import csv
import io
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_collection_slips import PICK, _grid  # noqa: E402
from erp_lib import JS, company as dataset_company, ensure_documents, js_value  # noqa: E402
from export_dialog_lib import DIALOG  # noqa: E402

TITLE = "ERP 采购 / 销售 / 库存 / 收发存「导出」弹窗：每次按默认打开、不带列表筛选，出来的只由弹窗里的几格定"
BULK_DAY, BULK = "2026-04-20", 1200
# 键 → (日期, 类型, 付款状态, 状态, 账本状态, 对方 / 来源, 是不是那个只看自己的人录的)
PURCHASE = {
    "a": ("2026-04-10", "purchase_invoice", "unpaid", "submitted", "written", 0, 0),
    "b": ("2026-04-10", "expense", "paid", "submitted", "failed", 1, 0),
    "c": ("2026-04-11", "purchase_invoice", "unpaid", "draft", "", 1, 1),
    "d": ("2026-04-12", "purchase_invoice", "partial", "void", "", 0, 0),
}
SALES = {
    "a": ("2026-04-10", "receipt", "unpaid", "submitted", "written", "web", 0),
    "b": ("2026-04-10", "quotation", "unpaid", "submitted", "", "manual", 0),
    "c": ("2026-04-11", "receipt", "paid", "submitted", "failed", "line", 1),
    "d": ("2026-04-12", "receipt", "partial", "draft", "", "ocr", 0),
}
APRIL = {"date_from": "2026-04-10", "date_to": "2026-04-12"}
# 弹窗里改哪几格 → 出来哪几张；「手工」在销售里是 web 与 manual 两个码
CHOSEN = {
    "purchase": {"日期一天": ({"date_from": "2026-04-10", "date_to": "2026-04-10"}, "ab"), "类型": ({**APRIL, "doc_kind": "expense"}, "b"),
                 "供应商": ({**APRIL, "supplier": "SUPPLIER"}, "ad"), "付款状态": ({**APRIL, "payment_status": "unpaid"}, "ac"),
                 "状态": ({**APRIL, "status": "void"}, "d"), "几格一起": ({**APRIL, "doc_kind": "purchase_invoice", "status": "submitted"}, "a")},
    "sales": {"日期一天": ({"date_from": "2026-04-10", "date_to": "2026-04-10"}, "ab"), "类型": ({**APRIL, "doc_kind": "quotation"}, "b"),
              "收款状态": ({**APRIL, "payment_status": "paid"}, "c"), "来源是手工": ({**APRIL, "source": "web"}, "ab"),
              "几格一起": ({**APRIL, "doc_kind": "receipt", "payment_status": "unpaid"}, "a")},
}
LEDGER = {"purchase": ({**APRIL, "ledger_word": "Failed"}, "b"), "sales": ({**APRIL, "ledger_word": "Failed"}, "c")}  # 接了 Express 的公司才有这一格
PAGES = {"purchase": ("pearnly-purchase", "Purchase Document"), "sales": ("pearnly-sales", "ERP Sales Document")}
OWN = {"purchase": "purchase@erp.regression", "sales": "sales@erp.regression"}


def prepare(lab, manifest):
    ensure_documents(lab, manifest)
    tag, co = uuid.uuid4().hex[:6].upper(), dataset_company(manifest)
    return lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import stock, warehouses
from pearnly_erp_portal.masters import company as companies
co, tag, ADMIN = {co!r}, {tag!r}, "admin@erp.regression"
rows = json.loads({json.dumps(json.dumps({"purchase": PURCHASE, "sales": SALES}))})
OWN, PAGES = {OWN!r}, {PAGES!r}
frappe.set_user("Administrator")
suppliers = []
for number in (1, 2):
    made = frappe.get_doc({{"doctype": "ERP Supplier", "supplier_name": f"ผู้ขายส่งออก {{tag}} {{number}}"}})
    made.insert(ignore_permissions=True)
    suppliers.append(made.name)
names, base = {{"purchase": {{}}, "sales": {{}}}}, ["name", "creation", "modified", "owner", "modified_by"]
LINE = {{"purchase": "Purchase Line", "sales": "ERP Sales Document Line"}}
def add(kind, key, day, doc_kind, paid, status, ledger, other, mine, n=0):
    name = f"EXD{{kind[0].upper()}}{{tag}}{{key}}"
    stamp, who = day + " 10:00:00", OWN[kind] if mine else ADMIN
    extra = [suppliers[other], frappe.db.get_value("ERP Supplier", suppliers[other], "supplier_name"), "manual"] if kind == "purchase" else [None, "flow export", other]
    docs[kind].append((name, stamp, stamp, who, who, co, day, doc_kind, paid, status, ledger, name, 107.5, *extra))
    lines[kind].append((name + "L", stamp, stamp, who, who, name, PAGES[kind][1], "lines", 1, "line of " + name, 2.5, 43))
    return name
docs, lines, seen = {{"purchase": [], "sales": []}}, {{"purchase": [], "sales": []}}, {{}}
for kind, found in rows.items():
    for key, row in found.items():
        names[kind][key] = add(kind, key, *row)
    for n in range({BULK}):
        add(kind, f"Z{{n:04}}", "{BULK_DAY}", "expense" if kind == "purchase" else "receipt", "paid", "submitted", "", 1 if kind == "purchase" else "ocr", 0)
    party = ["supplier", "supplier_name", "source"] if kind == "purchase" else ["customer", "buyer_name", "source"]
    frappe.db.bulk_insert(PAGES[kind][1], [*base, "company", "doc_date", "doc_kind", "payment_status", "status", "ledger_state", "system_no", "grand_total", *party], docs[kind])
    frappe.db.bulk_insert(LINE[kind], [*base, "parent", "parenttype", "parentfield", "idx", "description", "qty", "unit_price"], lines[kind])
frappe.set_user(ADMIN)
companies.set_active_company(co)
frappe.db.commit()
stores = warehouses.names_of(co)
total = {{"purchase": frappe.db.count("Purchase Document", {{"company": co}}),
         "sales": frappe.db.count("ERP Sales Document", {{"company": co}}) + frappe.db.count("ERP Sale", {{"warehouse": ["in", stores]}})}}
shown = [[row["code"], row["warehouse_name"]] for row in stock.stock_overview(limit=0)]
held = frappe.db.sql("select product, warehouse, qty_on_hand from `tabERP Stock Balance` where warehouse in %s", (tuple(stores),))
label = {{row.name: row for row in frappe.get_all("ERP Product", filters={{"name": ["in", [row[0] for row in held]]}}, fields=["name", "code"], limit_page_length=0)}}
place = {{row.name: row.warehouse_name for row in frappe.get_all("ERP Warehouse", filters={{"name": ["in", stores]}}, fields=["name", "warehouse_name"])}}
print(json.dumps({{"company": co, "tag": tag, "names": names, "suppliers": suppliers, "total": total, "shown": shown,
                  "held": [[product, label[product].code, store, place[store], float(qty)] for product, store, qty in held if product in label],
                  "jobs": frappe.get_all("Pearnly Export", pluck="name", limit_page_length=0)}}))
""")


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core.exports import service
frappe.set_user("Administrator")
for kind, doctype, line in (("P", "Purchase Document", "Purchase Line"), ("S", "ERP Sales Document", "ERP Sales Document Line")):
    like = f"EXD{{kind}}{params["tag"]}%"
    frappe.db.delete(line, {{"parent": ["like", like]}})
    frappe.db.delete(doctype, {{"name": ["like", like]}})
for name in {params["suppliers"]!r}:
    frappe.delete_doc("ERP Supplier", name, ignore_permissions=True, force=True)
frappe.db.set_value("Pearnly Export", {{"name": ["not in", {params["jobs"]!r} or [""]], "user": "admin@erp.regression"}}, "expires_at", "2020-01-01 00:00:00", update_modified=False)
service.sweep()
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")


HEAD = JS + DIALOG
FIELD = """const field=n=>cur_page.page.page.fields_dict[n];
// 点列头排序（列表会记住排序），`sorted_by` 看页面自己记的是哪一列
const head=name=>$(cur_page.page).find(`.result [data-sort-by="${name}"]`).first();
const sort_by=async name=>{const sent=[]; const seen=(e,x,o)=>sent.push(String(o.url)+String(o.data||'')); $(document).on('ajaxComplete',seen);
  head(name).trigger('click'); await sleep(900); await idle(); $(document).off('ajaxComplete',seen); window.__sort=[name,sent.some(u=>u.includes('sort_by='+name))];};
const sorted_by=()=>window.__sort;
const unsort=async()=>{for(let k=0;k<2;k++){head(window.__sort[0]).trigger('click'); await sleep(700); await idle();}};"""


def _filled(changes, params):
    return {key: params["suppliers"][0] if value == "SUPPLIER" else value for key, value in changes.items()}


def _documents(kind, params):
    route, doctype = PAGES[kind]
    out = [
        {"name": f"{kind} 列表筛着时打开", "shot": True, "js": HEAD + FIELD + PICK + f"""
await go({route!r}); await until(()=>field('q')&&filter_button({route!r}),20000); await clear_filter({route!r});
await pick_filter({route!r},{doctype!r},'payment_status','=','paid'); await sort_by('system_no');
await field('q').set_value('no such document'); await sleep(900); await idle();
const rows=all('.result .list-row-container').filter(e=>!e.querySelector('.list-row-head')).length;
const d=await open('导出'); if(!d) return {{error:'no dialog'}};
return {{rows,values:values(d),labels:labels(d),wide:wide(),kinds:words(d,'doc_kind'),sources:words(d,'source')}};"""},
        {"name": f"{kind} 直接导出", "js": HEAD + "const d=await shown_dialog(); return await file(d);"},
        {"name": f"{kind} 撤掉列表筛选", "js": HEAD + FIELD + PICK + f"await clear_filter({route!r}); await field('q').set_value(''); await sleep(900); await idle(); const sorted=sorted_by(); await unsort(); return {{sorted}};"},
    ]
    for name, (changes, _keys) in CHOSEN[kind].items():
        out.append({"name": f"{kind} {name}", "js": HEAD + f"const d=await open('导出'); await change(d,{js_value(_filled(changes, params))}); return await file(d);"})
    changes, _keys = LEDGER[kind]
    out.append({"name": f"{kind} Express 状态", "js": HEAD + f"const d=await open('导出'); if(!d.fields_dict.ledger_word) {{d.hide(); return {{absent:true}};}} await change(d,{js_value(changes)}); return await file(d);"})
    out.append({"name": f"{kind} 没有符合的", "js": HEAD + "const d=await open('导出'); await change(d,{date_from:'2020-01-01',date_to:'2020-01-01'}); const out=await file(d); d.hide(); return out;"})
    return out


def _stock_cases(params) -> dict:
    """库存各选一次：``{步骤: (弹窗里改的, 应有的行)}``，行是 ``(编码, 仓库名, 数量)``；按物料看没有仓库。"""
    held = [row for row in params["held"]]
    totals = {}
    for product, code, _store, _name, qty in held:
        totals.setdefault((product, code), 0)
        totals[product, code] += qty
    most = max(totals.values())
    product, _code, store, _name, _qty = next(row for row in held if row[4])
    rows = lambda keep: sorted((code, name, qty) for item, code, place, name, qty in held if keep(item, place, qty))  # noqa: E731
    return {
        "库存 直接导出": ({}, rows(lambda _item, _place, qty: qty)),
        "库存 仓库": ({"warehouse": store}, rows(lambda _item, place, qty: qty and place == store)),
        "库存 物料": ({"product": product}, rows(lambda item, _place, qty: qty and item == product)),
        "库存 数量": ({"qty_op": "<=", "qty_value": "0"}, rows(lambda _item, _place, qty: qty <= 0)),
        "库存 按物料比合计": ({"view": "product", "qty_op": ">=", "qty_value": str(most)},
                       sorted((code, "", qty) for (_product, code), qty in totals.items() if qty >= most)),
    }


def _stock(params):
    out = [{"name": "库存 列表筛着时打开", "shot": True, "js": HEAD + FIELD + """
await go('pearnly-inventory'); await until(()=>field('view'),20000); await sort_by('unit'); await field('view').set_value('product'); await sleep(900); await idle();
await field('search').set_value('no such product'); await sleep(900); await idle();
const rows=all('.result .list-row-container').filter(e=>!e.querySelector('.list-row-head')).length;
const d=await open('导出'); if(!d) return {error:'no dialog'};
return {rows,values:values(d),labels:labels(d),wide:wide(),operators:words(d,'qty_op')};"""}]
    for name, (changes, _rows) in _stock_cases(params).items():
        first = "await shown_dialog()" if not changes else "await open('导出')"
        out.append({"name": name, "js": HEAD + f"const d={first}; await change(d,{js_value(changes)}); return await file(d);"})
    out.append({"name": "库存 只选比较符", "js": HEAD + """const d=await open('导出'); await change(d,{qty_op:'>'}); const n=window.__exports.length;
d.get_primary_btn().click(); await sleep(1200); const out={sent:window.__exports.length-n,open:d.display}; all('.modal.show .btn-modal-close').at(-1)?.click(); await sleep(400);
if(d.display) d.hide(); await sleep(400); return out;"""})
    out.append({"name": "库存 列表还原", "js": HEAD + FIELD + "await field('search').set_value(''); await field('view').set_value('position'); await sleep(900); await idle(); const sorted=sorted_by(); await unsort(); return {sorted};"})
    return out


def steps(params, camera_code=None):
    return [*_documents("purchase", params), *_documents("sales", params), *_stock(params),
            {"name": "收发存 页头改过日期", "shot": True, "js": HEAD + FIELD + """
await go('pearnly-stock-card'); await until(()=>field('date_from'),20000); await field('date_from').set_value('2026-02-03'); await field('date_to').set_value('2026-02-04');
await sleep(900); await idle(); const d=await open('导出'); if(!d) return {error:'no dialog'};
const out={page:[field('date_from').get_value(),field('date_to').get_value()],values:values(d),labels:labels(d),wide:wide(),want:[frappe.datetime.month_start(),frappe.datetime.get_today()]};
return out;"""},
            {"name": "收发存 导出后还原", "js": HEAD + FIELD + """
const d=await shown_dialog(); const out=await file(d); await field('date_from').set_value(frappe.datetime.month_start()); await field('date_to').set_value(frappe.datetime.get_today());
await sleep(600); await idle(); return {...out,b64:(out.b64||'').slice(0,8)};"""}]


def _ids(seen) -> tuple:
    """工作簿里第一张表的编号（按次序）与第二张表（明细）每行的 (单据, 说明, 数量)。"""
    import base64

    grid = list(_grid(base64.b64decode(seen["b64"])).values())
    head = grid[1][0]
    # 明细第一格是哪张单，其余列按界面语言；说明里写着「line of <单号>」，数量是 2.5
    return [row[0] for row in grid[0][1:]], {row[0]: row for row in grid[1][1:]}, head


def _document_checks(kind, params, by):
    names, opened, whole = params["names"][kind], by.get(f"{kind} 列表筛着时打开") or {}, by.get(f"{kind} 直接导出") or {}
    default = {key: "" if key in ("date_from", "date_to", "supplier", "department") else "all" for key in opened.get("values") or {}}
    checks = [{"case": f"{kind}: the list shows nothing, the dialog still opens on its defaults", "seen": opened,
               "ok": opened.get("rows") == 0 and opened.get("wide") is True and "date_from" in default and opened.get("values") == default},
              {"case": f"{kind}: one option for each word", "seen": [opened.get("kinds"), opened.get("sources")],
               "ok": all(len(set(found or [])) == len(found or []) for found in (opened.get("kinds"), opened.get("sources")))}]
    ids, lines, _head = _ids(whole) if whole.get("b64") else ([], {}, [])
    checks.append({"case": f"{kind}: exported as opened, it is every document of the company, made in the background",
                   "seen": {"rows": len(ids), "want": params["total"][kind], **{key: whole.get(key) for key in ("status", "background", "open", "said")}},
                   "ok": len(ids) == len(set(ids)) == params["total"][kind] and set(names.values()) <= set(ids) and whole.get("background") is True and whole.get("open") is False})
    order = ["bulk" if name not in names.values() else next(key for key, value in names.items() if value == name) for name in ids if name.startswith("EXD")]
    order = "".join(key for key in order if key != "bulk") if order[:BULK] == ["bulk"] * BULK else order[:5]
    checks.append({"case": f"{kind}: the newest first, not the order the list was sorted in", "seen": [order, by.get(f"{kind} 撤掉列表筛选")],
                   "ok": order in ("dcab", "dcba") and (by.get(f"{kind} 撤掉列表筛选") or {}).get("sorted") == ["system_no", True]})
    mine = [name for name in ids if name in lines and name.startswith("EXD")]
    checks.append({"case": f"{kind}: every document has its own line", "seen": len(mine),
                   "ok": len(mine) == BULK + len(names) and all(f"line of {name}" in lines[name] and "2.5" in lines[name] for name in mine)})
    for name, (_changes, keys) in {**CHOSEN[kind], "Express 状态": LEDGER[kind]}.items():
        seen = by.get(f"{kind} {name}") or {}
        if name == "Express 状态" and seen.get("absent"):
            continue
        got = sorted(_ids(seen)[0]) if seen.get("b64") else seen
        mine = sorted(names[key] for key in keys)
        checks.append({"case": f"{kind}: chosen in the dialog: {name}", "seen": got, "expect": mine,
                       "ok": isinstance(got, list) and [one for one in got if one.startswith("EXD")] == mine and seen.get("open") is False})
    none = by.get(f"{kind} 没有符合的") or {}
    checks.append({"case": f"{kind}: nothing found is said in the dialog", "seen": none,
                   "ok": none.get("said") == "没有可显示的内容" and none.get("open") is True and not none.get("b64")})
    return checks


def _stock_rows(seen) -> list:
    import base64

    lines = list(csv.reader(io.StringIO(base64.b64decode(seen["b64"]).decode("utf-8-sig"))))
    return sorted((row[1], row[5], float(row[7] or 0)) for row in lines[1:])


def _stock_order(seen) -> list:
    import base64

    return [[row[1], row[5]] for row in csv.reader(io.StringIO(base64.b64decode(seen["b64"]).decode("utf-8-sig")))][1:]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    checks = _document_checks("purchase", params, by) + _document_checks("sales", params, by)
    opened = by.get("库存 列表筛着时打开") or {}
    checks.append({"case": "stock: the list shows nothing, the dialog still opens on its defaults", "seen": opened,
                   "ok": opened.get("rows") == 0 and opened.get("wide") is True
                   and {key: value for key, value in (opened.get("values") or {}).items() if key != "qty_value"} == {"view": "position", "warehouse": "", "product": "", "qty_op": "all"}})
    for name, (_changes, want) in _stock_cases(params).items():
        seen = by.get(name) or {}
        got = _stock_rows(seen) if seen.get("b64") else seen
        want = [tuple(row) for row in want]
        ok = got == want if want else seen.get("said") == "没有可显示的内容"
        checks.append({"case": f"stock: {name}", "seen": got if len(got) < 12 else len(got), "expect": want if len(want) < 12 else len(want), "ok": ok})
    whole, back = by.get("库存 直接导出") or {}, by.get("库存 列表还原") or {}
    checks.append({"case": "stock: its own order, not the one the list was sorted in", "seen": back,
                   "ok": back.get("sorted") == ["unit", True] and bool(whole.get("b64")) and _stock_order(whole) == params["shown"]})
    half = by.get("库存 只选比较符") or {}
    checks.append({"case": "stock: a comparison without a number is not sent", "seen": half, "ok": half == {"sent": 0, "open": True}})
    card, done = by.get("收发存 页头改过日期") or {}, by.get("收发存 导出后还原") or {}
    found = card.get("values") or {}
    checks.append({"case": "stock card: the dates on the page do not come along", "seen": card,
                   "ok": card.get("page") == ["2026-02-03", "2026-02-04"] and [found.get("date_from"), found.get("date_to")] == card.get("want")
                   and found.get("report") == "all" and found.get("format") == "xlsx" and card.get("wide") is True})
    checks.append({"case": "stock card: it is made, or the dialog says there is nothing", "seen": done,
                   "ok": done.get("status") == 200 and (bool(done.get("b64")) is not bool(done.get("said")))})
    return checks


def verify(lab, manifest, params, camera_code=None):
    """没勾「看全部记录」的岗位：同样按默认导出，只有自己录的。"""
    found = lab.python(manifest["site"], f"""
from io import BytesIO
from openpyxl import load_workbook
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import output as purchase
from pearnly_erp_portal.sales import output as sales
out = {{}}
for kind, output in (("purchase", purchase), ("sales", sales)):
    frappe.set_user({OWN!r}[kind])
    companies.set_active_company({params["company"]!r})
    chosen = output.chosen({{"q": "x"}})
    book = load_workbook(BytesIO(output.workbook(chosen)))
    out[kind] = [row[0].value for row in book.worksheets[0].iter_rows(min_row=2) if str(row[0].value).startswith("EXD")]
print(json.dumps(out))
""")
    return [{"case": f"{kind}: a person who sees only their own records exports only those", "saved": found[kind],
             "ok": found[kind] == [params["names"][kind]["c"]]} for kind in OWN]
