"""流程用例：盘点扫到的条码只被别家公司从账本同步来的物料占着，能当场新建（D-299，01-02；原来扫不到也建不了）。

造两家公司：一家没接账本、有一个仓（盘点的就是它），另一家有从账本同步来的一件物料，条码是这次编的。真站点真库：
1. 盘点那家扫这个码：认不到；「新建物料」建成，条码带上，再扫就是这一件；记数 2；
2. 别家扫这个码：两件都列出来，不替人选；
3. 盘点那家自己再建一件同码的：照旧拦，报出是哪件。
用完删掉。
"""
from __future__ import annotations

import random

TITLE = "ERP 盘点扫到的条码只被别家公司的账本物料占着：当场能新建，别家扫到两件由人选，本公司重码照旧拦（01-02 D-299）"
USER = "admin@erp.regression"


def _ean() -> str:
    body = "885" + "".join(str(random.randint(0, 9)) for _ in range(9))
    return body + str((10 - sum(int(digit) * (3 if at % 2 else 1) for at, digit in enumerate(body)) % 10) % 10)


def prepare(lab, manifest):
    code, tag = _ean(), f"{random.randint(0, 0xFFFFFF):06x}"
    return {"code": code, "tag": tag, "cases": [], **lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import count, warehouses
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.products import service
frappe.set_user("Administrator")
company, other = (frappe.get_doc({{"doctype": "ERP Company", "company_name": f"Flow shared barcode {{at}} {tag}", "is_active": 1}}).insert(ignore_permissions=True).name
                  for at in (1, 2))
theirs = frappe.get_doc({{"doctype": "ERP Product", "product_name": "Flow theirs {tag}", "code": "FX{tag}", "express_code": "FX{tag}", "barcode": {code!r},
                          "express_company": other, "unit": "Piece", "base_unit": "Piece", "is_active": 1}}).insert(ignore_permissions=True).name
frappe.db.commit()
frappe.set_user({USER!r})
before = companies.active_company()
companies.set_active_company(company)
have = frappe.get_all("ERP Warehouse", filters={{"company": company, "is_active": 1}}, pluck="name", limit=1)
warehouse = have[0] if have else warehouses.create_warehouse(warehouse_name="Flow shared {tag}", company=company)["name"]
task = count.create_count(title="Flow shared barcode {tag}", warehouse=warehouse)["name"]
companies.set_active_company(before)   # 本人切在别家时也按盘点的公司核
frappe.db.commit()
print(json.dumps({{"company": company, "warehouse": warehouse, "other": other, "theirs": theirs, "count": task}}))
""")}


def steps(params, camera_code=None):
    return []


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import count
from pearnly_erp_portal.products import codes, service
frappe.set_user({USER!r})
code, company, other = {params['code']!r}, {params['company']!r}, {params['other']!r}
names = lambda where: sorted(row["name"] for row in count.products_of_code(code, where))
out = {{"before": names(company)}}
made = count.create_product_here(count={params['count']!r}, code=code, product_name="Flow ours {params['tag']}", unit="Piece")
frappe.db.commit()
count.add_entry(count={params['count']!r}, code=code, qty=2)
frappe.db.commit()
out.update(made=made, after=names(company), elsewhere=names(other), barcode=frappe.db.get_value("ERP Product", made["name"], "barcode"),
           counted=[float(row) for row in frappe.get_all("ERP Stock Count Entry", filters={{"product": made["name"]}}, pluck="qty", limit_page_length=5)])
try:
    service._assert_unique(None, code, company=company)
    out["again"] = ""
except frappe.ValidationError as error:
    frappe.db.rollback()
    out["again"] = str(error)
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    ours = (got.get("made") or {}).get("name")
    return [
        {"case": "盘点那家原来认不到；新建成功、条码带上，再扫就是这一件", "seen": got,
         "ok": got.get("before") == [] and got["made"].get("created") is True and got.get("barcode") == params["code"] and got.get("after") == [ours]},
        {"case": "照常记数 2", "seen": got.get("counted"), "ok": got.get("counted") == [2.0]},
        {"case": "别家扫到两件，由人选", "seen": got.get("elsewhere"), "ok": got.get("elsewhere") == sorted([ours, params["theirs"]])},
        {"case": "本公司再建同码的照旧拦，报出是哪件", "seen": got.get("again"), "ok": ("Flow ours " + params["tag"]) in (got.get("again") or "")},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
ours = frappe.get_all("ERP Product", filters={{"product_name": "Flow ours {params['tag']}"}}, pluck="name")
for doctype in ("ERP Stock Count Entry", "ERP Stock Count Item"):
    frappe.db.delete(doctype, {{"count": {params['count']!r}}})
frappe.db.delete("ERP Stock Count", {params['count']!r})   # 盘点单只许在盘点工作台里删，测试造的直接清
for doctype, name in [*(("ERP Product", name) for name in [*ours, {params['theirs']!r}]), ("ERP Warehouse", {params['warehouse']!r}), ("ERP Company", {params['company']!r}), ("ERP Company", {params['other']!r})]:
    if frappe.db.exists(doctype, name):
        frappe.delete_doc(doctype, name, ignore_permissions=True, force=True)
frappe.db.commit()
print("{{}}")
""")
