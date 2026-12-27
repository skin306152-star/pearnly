"""流程用例：采购、销售同一瞬间各交一张同一个新品名，只建一件物料（12-28 D-153）；同时交的同一个新供应商、新客户也只建一个。

原来只有「同是采购」「同是销售」的提交互相排队，另一路刚建的那件看不到，各建一件，结存分在两件上。两段都走真库：
- 固定次序（每次都能照出来）：这一路先读过库（读视图已定），另一路这时提交，这一路再提交（LINE、CC 的提交就是这样，拿锁前已读过卡片）：
  采购 → 销售同一个新品名、采购 → 采购同一个新供应商、销售 → 销售同一个新客户，各应只有一条；两张单用的是同一件，结存 = 进 - 出。
- 页面上真的同时交：6 个新品名各一张采购、一张销售，12 个请求一起出去：全部成功、每个品名一件。
关掉公司的「接 Express」，单子不排进账本；用完作废单据、停用物料。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_lib import JS, js_value, void_documents  # noqa: E402

TITLE = "ERP：采购、销售同时交同一个新品名，只建一件；新供应商、新客户同样（12-28 D-153）"
USER = "admin@erp.regression"
ROUNDS = 6


def _payload(kind, company, warehouse, item, party, number) -> dict:
    line = {"item_type": "goods", "description": item, "qty": 5 if kind == "purchase" else 2, "unit": "ชิ้น", "unit_price": 100, "vat_rate": 7,
            "warehouse": warehouse}
    if kind == "purchase":
        return {"company": company, "supplier_name": party, "currency": "THB", "fx_rate": 1, "has_vat": 1, "price_mode": "exclusive",
                "doc_kind": "purchase_invoice", "doc_no": number, "is_paid": 0, "update_stock": 1, "warehouse": warehouse, "lines": [line]}
    return {"company": company, "buyer_name": party, "party_type": "person", "has_vat": 1, "vat_rate": 7, "source": "manual", "doc_kind": "receipt",
            "is_paid": 0, "warehouse": warehouse, "lines": [line]}


def prepare(lab, manifest):
    company, tag = manifest.get("company") or manifest["companies"][0], uuid.uuid4().hex[:6]
    warehouse = next(w["name"] for w in manifest["warehouses"] if w.get("company") in (None, company))
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})

    def pay(kind, item, party, number):
        return _payload(kind, company, warehouse, f"Race {tag} {item}", f"Race {tag} {party}", f"RACE-{tag}-{number}")

    pairs = {"item": [("purchase", pay("purchase", "item", "seller", 1)), ("sales", pay("sales", "item", "buyer", 2))],
             "supplier": [("purchase", pay("purchase", "goods a", "new seller", 3)), ("purchase", pay("purchase", "goods b", "new seller", 4))],
             "customer": [("sales", pay("sales", "goods c", "new buyer", 5)), ("sales", pay("sales", "goods d", "new buyer", 6))]}
    out = lab.python(manifest["site"], f"""
import threading
from pearnly_core.transaction import conflicts
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.purchasing import entry as purchase
from pearnly_erp_portal.sales import entry as sales
frappe.set_user({USER!r})
companies.set_active_company({company!r})
frappe.db.commit()
made, failed = [], []

def post(which, payload, request):
    payload = {{**payload, "doc_date": frappe.utils.nowdate()}}
    done = conflicts.retried((purchase if which == "purchase" else sales).post, payload, request_id=request, busy=True)
    made.append((which, done["name"]))

def elsewhere(which, payload, request):
    try:
        frappe.init(site={manifest["site"]!r}, sites_path=".", force=True)
        frappe.connect()
        frappe.set_user({USER!r})
        post(which, payload, request)
    except Exception as error:
        failed.append(repr(error)[:300])
    finally:
        frappe.destroy()

for kind, ((first, one), (second, two)) in {pairs!r}.items():
    frappe.db.commit()
    frappe.db.sql("select count(*) from `tabERP Product`")   # 读视图从这里定下，之后另一路提交的普通读都看不到
    other = threading.Thread(target=elsewhere, args=(first, one, f"race-{tag}-{{kind}}-1"))
    other.start(); other.join(60)
    try:
        post(second, two, f"race-{tag}-{{kind}}-2")
    except Exception as error:
        frappe.db.rollback()
        failed.append(repr(error)[:300])
print(json.dumps({{"made": made, "failed": failed}}))
""")
    jobs = []
    for turn in range(ROUNDS):
        for kind in ("purchase", "sales"):
            jobs.append([kind, pay(kind, f"web {turn}", f"web {kind}", f"W{turn}"), f"race-{tag}-web-{turn}-{kind}"])
    return {"company": company, "tag": tag, "made": out["made"], "failed": out["failed"], "jobs": jobs}


def cleanup(lab, manifest, params):
    names = lab.python(manifest["site"], f"""
out = {{doctype: frappe.get_all(doctype, filters={{"request_id": ["like", "race-{params['tag']}-%"]}}, pluck="name", limit_page_length=50)
       for doctype in ("Purchase Document", "ERP Sales Document")}}
print(json.dumps(out))
""")
    for doctype, rows in names.items():
        void_documents(lab, manifest["site"], rows, doctype)
    lab.python(manifest["site"], f"""
for name in frappe.get_all("ERP Product", filters={{"product_name": ["like", "Race {params['tag']} %"]}}, pluck="name", limit_page_length=100):
    frappe.db.set_value("ERP Product", name, "is_active", 0)
frappe.db.commit()
print(json.dumps({{}}))
""")


def steps(params, camera_code=None):
    return [{"name": "同时提交", "js": JS + f"""
const jobs={js_value(params['jobs'])}, day=frappe.datetime.get_today();
const one=async([kind, payload, request_id])=>{{
  const method=kind==='purchase' ? 'pearnly_erp_portal.purchasing.api.api_post_purchase' : 'pearnly_erp_portal.sales.api.api_post_sale';
  const r=await fetch('/api/method/'+method, {{method: 'POST', credentials: 'include',
    headers: {{'X-Frappe-CSRF-Token': frappe.csrf_token, 'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json'}},
    body: new URLSearchParams({{payload: JSON.stringify({{...payload, doc_date: day}}), request_id}})}});
  let body={{}}; try {{ body=await r.json(); }} catch (e) {{}}
  return {{request_id, status: r.status, name: (body.message||{{}}).name||'', exc: body.exc_type||'', said: body._server_messages||''}};
}};
return await Promise.all(jobs.map(one));"""}]


def judge(params, results, camera_code=None):
    rows = next((r.get("value") for r in results if r.get("step") == "同时提交"), None) or []
    return [{"case": "both sides of every ordered pair are saved", "seen": params["failed"] or len(params["made"]),
             "ok": len(params["made"]) == 6 and not params["failed"]},
            {"case": "all documents sent together are saved", "seen": [row for row in rows if not row.get("name")] or len(rows),
             "ok": len(rows) == 2 * ROUNDS and all(row.get("status") == 200 and row.get("name") for row in rows)}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import stock
tag = {params['tag']!r}
def named(doctype, field):
    out = {{}}
    for row in frappe.get_all(doctype, filters={{field: ["like", f"Race {{tag}} %"]}}, fields=["name", field], limit_page_length=200):
        out.setdefault(row[field].split(f"{{tag}} ", 1)[1], []).append(row.name)
    return out
items = named("ERP Product", "product_name")
qty = {{title: [float(frappe.db.sql(f"select coalesce(sum(qty_base), 0) from `tab{{stock.MOVEMENT}}` where product = %s", (name,))[0][0]) for name in names]
       for title, names in items.items() if title == "item" or title.startswith("web ")}}
print(json.dumps({{"items": {{title: len(names) for title, names in items.items()}}, "qty": qty,
                  "suppliers": {{title: len(names) for title, names in named("ERP Supplier", "supplier_name").items()}},
                  "customers": {{title: len(names) for title, names in named("ERP Customer", "customer_name").items()}}}}))
""")
    shared = ["item", *(f"web {turn}" for turn in range(ROUNDS))]
    return [
        {"case": "one item per name, purchase and sale together", "saved": got["items"], "ok": all(got["items"].get(title) == 1 for title in shared)},
        {"case": "stock of that item is what came in less what went out", "saved": got["qty"], "ok": all(got["qty"].get(title) == [3.0] for title in shared)},
        {"case": "one supplier per name", "saved": got["suppliers"], "ok": got["suppliers"] and set(got["suppliers"].values()) == {1}},
        {"case": "one customer per name", "saved": got["customers"], "ok": got["customers"] and set(got["customers"].values()) == {1}},
    ]
