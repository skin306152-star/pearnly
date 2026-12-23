"""流程用例：点完走后台的导出、后台还没轮到就切到另一家公司，做出来的仍是点的时候那家公司的（D-67，12-23）。

ERP 八种网页导出逐个跑：在甲公司点导出 → 切到乙公司 → 后台才开始做。做出来的内容要与「没切公司时在甲公司导出」的一样；
另在乙公司各导一份，与甲的不同才说明这一格真的分得出是哪家（任务管理的看板不分公司、盘点按单号取，两家本来就一样，不要求不同）。
"""
from __future__ import annotations

from erp_lib import company as dataset_company, ensure_documents
from exports_narrowed_lib import CODE

TITLE = "点完导出就切公司：做出来的仍是点的时候那家公司的"
KINDS = ["purchase", "sales", "collections", "stock", "stock count", "stock card", "shifts", "work"]
SHARED = {"work", "stock count"}  # 不随当前公司变：看板不分公司，盘点按单号取


def prepare(lab, manifest):
    import erp_exports

    ensure_documents(lab, manifest)
    seeded = erp_exports.prepare(lab, manifest)  # 每种单据各一张（含一笔收款、一份已过账的盘点）
    # 任务管理：默认看板上要有一张卡，不然导出是空的、分不出对错（收尾由运行器按建的时刻删）
    lab.python(manifest["site"], """
from pearnly_erp_portal.work import service as work
frappe.set_user("admin@erp.regression")
work.create_list("flow export")
frappe.db.commit()
column = frappe.get_all("ERP Work Column", filters={"title": "flow export"}, pluck="name", order_by="creation desc", limit_page_length=1)[0]
work.create("flow export card", column)
frappe.db.commit()
print(json.dumps({"ok": True}))
""")
    return {"company": dataset_company(manifest), "count": seeded["count"]}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core.exports import service
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression")
companies.set_active_company({params["company"]!r})
frappe.set_user("Administrator")
frappe.db.set_value("Pearnly Export", {{"user": "admin@erp.regression"}}, "expires_at", "2020-01-01 00:00:00", update_modified=False)
service.sweep()
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")


def steps(params, camera_code=None):
    # 判断都在 `verify`：后台什么时候轮到要由这里控制。这里只确认站点页面开得开
    return [{"name": "打开", "js": "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250)); return true;"}]


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    seen = lab.python(manifest["site"], f"""
from pearnly_core.exports import service
from pearnly_erp_portal.masters import company as companies
SITE, PERSON, WORDS, CO = {manifest["site"]!r}, "admin@erp.regression", [], {params["company"]!r}
OTHER = frappe.get_all("ERP Company", filters={{"is_active": 1, "name": ["!=", CO]}}, pluck="name", limit_page_length=1)[0]
""" + CODE + f"""
API = "pearnly_erp_portal."
DAYS = json.dumps({{}})
CALLS = {{"purchase": ("purchasing.api.api_purchase_export", {{"params": DAYS}}), "sales": ("sales.api.api_sales_export", {{"params": DAYS}}),
         "collections": ("collection.api.api_collections_export", {{"params": DAYS}}), "stock": ("inventory.api.api_stock_export", {{}}),
         "stock count": ("inventory.api.api_stock_count_export", {{"name": {params["count"]!r}}}),
         "stock card": ("inventory.api.api_stock_card_export", {{"report": "all", "format": "xlsx", "date_from": "2026-01-01", "date_to": "2026-12-31"}}),
         "shifts": ("cashier.api.api_shifts_export", {{}}), "work": ("work.api.export", {{}})}}
def use(company):
    frappe.set_user(PERSON)
    companies.set_active_company(company)
    frappe.db.commit()
    frappe.set_user("Administrator")
def made(kind, asked, then):
    # 在 asked 公司点，切到 then 之后后台才做
    use(asked)
    method, args = CALLS[kind]
    job = ask(API + method, held=True, **args)
    use(then)
    if not re.fullmatch("[0-9a-f]{{32}}", job):
        return job
    service.run(job)
    frappe.set_user("Administrator")
    row = frappe.db.get_value("Pearnly Export", job, ["status", "file_key", "error"], as_dict=True)
    if row.status != "done":
        return "failed: " + str(row.error)
    with open(service.path_of(row.file_key), "rb") as handle:
        return re.sub("[0-9]{{2}}:[0-9]{{2}}(:[0-9]{{2}})?", "", text(handle.read()))  # 报表上印着的打印时刻不比
out = {{}}
for kind in CALLS:
    stayed, switched, other = made(kind, CO, CO), made(kind, CO, OTHER), made(kind, OTHER, OTHER)
    out[kind] = {{"asked company's": switched == stayed, "the other company's": switched == other, "tells them apart": stayed != other,
                 "size": len(stayed), "said": [value[:80] if value.startswith(("refused", "failed", "empty")) else "made" for value in (stayed, switched, other)]}}
use(CO)
print(json.dumps(out, ensure_ascii=False))
""")
    return [{"case": f"{kind}: switched to another company before the worker got to it, still the company it was asked in", "seen": seen.get(kind),
             "ok": (seen.get(kind) or {}).get("asked company's") is True and seen[kind]["said"][0] == "made"
             and (kind in SHARED or seen[kind]["tells them apart"] is True)} for kind in KINDS]
