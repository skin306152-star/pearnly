"""流程用例：ERP 录入期初大表——上传 120 行、预览、提交排后台，原生进度条报真实行数，做完回库存页（01-02）。

只跑老数据：接了 Express 的公司没有「录入期初」（同 `erp_stock_opening_scan`）。库里每件一笔期初、一笔流水，结存数量与金额对得上。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, company, js_value  # noqa: E402
from import_lib import BARS, put_file, real  # noqa: E402

TITLE = "ERP 录入期初大表：上传、预览、后台提交、真实进度"
ROWS = 120


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], f"""
import base64, io
from openpyxl import Workbook
from pearnly_erp_portal.inventory import warehouses
from pearnly_erp_portal.products import service
frappe.set_user("admin@erp.regression")
place = warehouses.create_warehouse(warehouse_name="Opening {tag}", company={company(manifest)!r})["name"]
book = Workbook(); sheet = book.active
sheet.append(["product_name", "code", "unit"])
for i in range({ROWS}): sheet.append([f"OPEN {tag} {{i}}", f"OP{tag}{{i:03d}}", "pc"])
data = io.BytesIO(); book.save(data); service.import_products(data.getvalue())
book = Workbook(); sheet = book.active
sheet.append(["product_code", "unit", "qty", "unit_cost"])
for i in range({ROWS}): sheet.append([f"OP{tag}{{i:03d}}", "pc", "3", "12.50"])
data = io.BytesIO(); book.save(data)
frappe.db.commit()
print(json.dumps({{"warehouse": place, "xlsx": base64.b64encode(data.getvalue()).decode()}}))
""")
    return {**out, "tag": tag, "cases": []}


def steps(params, camera_code=None):
    return [{"name": "上传并提交", "js": JS + ACTION + BARS + f"""
const t=await frappe.pearnly.texts('stock.');
await until(()=>pageOf('pearnly-inventory'), 20000); await idle();
if(!await action(t('stock.opening.title'))) return {{error:'no opening button'}};
await until(()=>frappe.get_route()[1]==='opening', 15000);
const page=await until(()=>pageOf('pearnly-inventory'), 20000);
const head=await until(()=>page.querySelector('[data-fieldname="warehouse"] input'), 15000); if(!head) return {{error:'no warehouse field'}};
await idle(); await sleep(800); await idle(); setInput(head, {js_value(params['warehouse'])}); await sleep(1200); await idle();
const picker=page.querySelector('[data-fieldname="pick_file"] button')||[...page.querySelectorAll('button')].filter(b=>b.offsetParent).find(b=>b.innerText.trim()===t('stock.opening.import'));
if(!picker) return {{error:'no upload button on the page', buttons:[...page.querySelectorAll('button')].filter(b=>b.offsetParent).map(b=>b.innerText.trim())}};
picker.click(); await sleep(500);
const sure=document.querySelector('.modal.show .btn-modal-primary, .modal.show .btn-primary'); if(sure&&!document.querySelector('.modal.show input[type=file]')) sure.click();
{put_file(params['xlsx'], 'opening.xlsx')}
await sleep(1500); await idle(); await sleep(800); await idle();
const seen=await action(t('stock.opening.preview')); await sleep(800); await idle();
const sent=await action(t('stock.opening.submit')); if(!sent) return {{error:'no submit button', seen, msg:msg()}};
const back=await until(()=>frappe.get_route().join('/')==='pearnly-inventory', 90000); await idle();
return {{seen, sent, back:!!back, bars, left:!!document.querySelector('.modal.show .progress-bar'), msg:msg()}};"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "上传并提交"), {})
    return [{"case": "a long opening sheet is submitted behind a progress bar with real numbers, then the page goes back to stock", "seen": seen,
             "ok": real(seen.get("bars"), ROWS) and seen.get("back") is True and seen.get("left") is False and not seen.get("msg")}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
where = {{"warehouse": {params['warehouse']!r}}}
found = {{}}
for doctype, fields in (("ERP Stock Opening", ["qty", "unit_cost"]), ("ERP Stock Movement", ["qty_base", "value_delta"]), ("ERP Stock Balance", ["qty_on_hand", "value"])):
    rows = frappe.get_all(doctype, filters=where, fields=fields, limit_page_length=0)
    found[doctype] = [len(rows), sorted({{tuple(float(row[f]) for f in fields) for row in rows}})]
print(json.dumps(found))
""")
    return [{"case": "each item has one opening, one movement and the right balance", "saved": got,
             "ok": got == {"ERP Stock Opening": [ROWS, [[3.0, 12.5]]], "ERP Stock Movement": [ROWS, [[3.0, 37.5]]], "ERP Stock Balance": [ROWS, [[3.0, 37.5]]]}}]
