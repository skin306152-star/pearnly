"""流程用例：「库存」页导出带物料图片与最新库存卡（用户 2027-01-02）。

弹窗多「包含图片」、默认勾上：出的 Excel 前两列是图，图落在自己那一行，同一件几个仓只存一份，没有图的那件空着；填了别处文件地址的拿不到。
不勾：没有那两列，其余各列一字不差。从 Excel 点一张图的地址：见 `erp_stock_export_picture_link`。
"""
from __future__ import annotations

import base64
import io
import json
import re
import sys
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from erp_collection_slips import _grid  # noqa: E402
from erp_lib import JS  # noqa: E402
from export_dialog_lib import DIALOG  # noqa: E402

TITLE = "库存导出：勾着带图、不勾只有字，图在自己那一行"
USER = "stock@erp.regression"


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    tag = "flow pics " + uuid.uuid4().hex[:6]
    found = lab.python(manifest["site"], f"""
import io, hashlib
from PIL import Image
from pearnly_core.originals import registered
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.inventory import api, warehouses
from pearnly_erp_portal.products import service
frappe.set_user("admin@erp.regression")
made = {{}}
def picture(product, field, color, size):
    out = io.BytesIO(); Image.new("RGB", size, color).save(out, "JPEG")
    mine = {{"attached_to_doctype": "ERP Product", "attached_to_name": product, "attached_to_field": field}}
    key = "ERO-" + hashlib.sha256((product + field).encode()).hexdigest()[:48]
    file = registered.put(key, "p.jpg", out.getvalue(), photo=True, **mine) or frappe.get_doc({{"doctype": "File", "file_name": key[:20] + ".jpg",
                          "is_private": 1, "content": out.getvalue(), **mine}}).insert(ignore_permissions=True)
    frappe.db.set_value("ERP Product", product, field, file.file_url)
    return file.file_url
with companies.acting({company!r}):
    wh = warehouses.names_of()[0]
    for key in ("both", "card", "none", "foreign"):
        made[key] = service.create_product(product_name={tag!r} + " " + key, unit="pc")["name"]
    first = picture(made["both"], "image_url", (200, 40, 40), (1024, 768))
    picture(made["both"], "stock_card", (40, 40, 200), (768, 1024))
    picture(made["card"], "stock_card", (40, 200, 40), (1024, 1024))
    frappe.db.set_value("ERP Product", made["foreign"], "image_url", first)
    entry = api.api_create_stock_entry(direction="in", posting_date=frappe.utils.today(), warehouse=wh, purpose="other", reason={tag!r}, submit=1,
                                       lines=[{{"product": product, "qty": 2.5, "warehouse": wh, "unit_cost": "7"}} for product in made.values()])
frappe.db.commit()
print(json.dumps({{"products": made, "entry": entry["name"], "warehouse": wh, "first": first}}))
""")
    return {**found, "tag": tag, "company": company, "cases": []}


def steps(params, camera_code=None):
    warehouse = json.dumps(params["warehouse"])
    return [
        {"name": "勾着导出", "shot": True, "js": JS + DIALOG + f"""
await go('pearnly-inventory'); const d=await open('导出'); if(!d) return {{error:'no dialog'}}; const names=labels(d), first=values(d);
await change(d,{{warehouse:{warehouse}}}); const out=await file(d); if(d.display) d.hide(); return {{names,first,wide:wide(),...out}};"""},
        {"name": "不勾导出", "js": JS + DIALOG + f"""
const d=await open('导出'); if(!d) return {{error:'no dialog'}}; const first=values(d);
await change(d,{{warehouse:{warehouse},pictures:0}}); const out=await file(d); if(d.display) d.hide(); return {{first,...out}};"""},
    ]


def _look(step) -> dict:
    content = base64.b64decode(step.get("b64") or "")
    with zipfile.ZipFile(io.BytesIO(content)) as book:
        drawn = book.read("xl/drawings/drawing1.xml").decode() if "xl/drawings/drawing1.xml" in book.namelist() else ""
        links = book.read("xl/drawings/_rels/drawing1.xml.rels").decode() if drawn else ""
        media = [name for name in book.namelist() if name.startswith("xl/media/")]
        broken = book.testzip()
    (rows,) = _grid(content).values()
    at = [(int(row) + 1, int(column) + 1) for column, row in re.findall(r"<xdr:from><xdr:col>(\d+)</xdr:col><xdr:colOff>\d+</xdr:colOff><xdr:row>(\d+)</xdr:row>", drawn)]
    return {"rows": rows, "at": at, "links": re.findall(r'Target="(http[^"]+)"', links), "media": len(media), "broken": broken}


def judge(params, results, camera_code=None):
    by = {row.get("step"): row.get("value") or {} for row in results}
    ticked, plain = by.get("勾着导出") or {}, by.get("不勾导出") or {}
    said = lambda step: {key: value for key, value in step.items() if key != "b64"}  # noqa: E731
    try:
        one, two = _look(ticked), _look(plain)
    except Exception as error:  # noqa: BLE001 - 打不开就是不通过
        return [{"case": "两份都是打得开的 Excel", "seen": [said(ticked), said(plain), repr(error)[:200]], "ok": False}]
    rows = {row[2].removeprefix(params["tag"] + " "): number for number, row in enumerate(one["rows"], 1) if len(row) > 2 and row[2].startswith(params["tag"])}
    mine = sorted((name, column) for name, number in rows.items() for row, column in one["at"] if row == number)
    return [
        {"case": "弹窗有「包含图片」、每次打开都勾着", "seen": [ticked.get("names"), ticked.get("first"), plain.get("first")],
         "ok": "包含图片" in (ticked.get("names") or []) and ticked["first"].get("pictures") == 1 and plain["first"].get("pictures") == 1 and ticked.get("wide") is True},
        {"case": "勾着的在后台做好再下载，前两列是物料图片、库存卡", "seen": [said(ticked), one["rows"][0]],
         "ok": ticked.get("background") is True and one["rows"][0][:3] == ["物料图片", "库存卡", "物料名称"] and one["broken"] is None},
        {"case": "图落在自己那一行那一列；没有图的、填了别处地址的空着", "seen": {"rows": rows, "at": mine},
         "ok": set(rows) == {"both", "card", "none", "foreign"} and mine == [("both", 1), ("both", 2), ("card", 2)]},
        {"case": "每张图都点得开「库存」页", "seen": one["links"][:3],
         "ok": len(one["links"]) == one["media"] and all("/desk/pearnly-inventory?photo=/private/files/" in link for link in one["links"])},
        {"case": "不勾的没有那两列、没有图，其余各格与勾着的一字不差", "seen": [two["rows"][0], two["media"], len(one["rows"]), len(two["rows"])],
         "ok": two["media"] == 0 and not plain.get("background") and [_cut(row[2:]) for row in one["rows"]] == [_cut(row) for row in two["rows"]]},
    ]


def _cut(row) -> list:
    """行尾的空格子写不写进文件两种都对。"""
    row = list(row)
    while row and not row[-1]:
        row.pop()
    return row


def verify(lab, manifest, params, camera_code=None):
    return []


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.inventory import documents
frappe.set_user("Administrator")
if frappe.db.get_value("ERP Stock Entry", {params['entry']!r}, "status") == "submitted":
    documents.void_entry({params['entry']!r})
for name in {list(params['products'].values())!r}:
    for file in frappe.get_all("File", filters={{"attached_to_doctype": "ERP Product", "attached_to_name": name}}, pluck="name"):
        frappe.delete_doc("File", file, ignore_permissions=True, force=True)
    frappe.db.set_value("ERP Product", name, {{"is_active": 0, "image_url": "", "stock_card": ""}})
frappe.db.commit()
print(json.dumps({{}}))
""")
