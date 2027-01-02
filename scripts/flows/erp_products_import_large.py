"""流程用例：ERP 物料「Excel 导入」大表——排后台、原生进度条报真实行数，做完说导入几件、跳过几行（01-02）。

321 行：一行的条码与第 6 行重复（逐行拒，报的是**表里的真实行号**），其余成批进。库里每件一条、系统编码不重、来由是导入。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, company  # noqa: E402
from import_lib import BARS, put_file, real  # noqa: E402

TITLE = "ERP 物料导入大表：后台进、真实进度、重复的那行报真实行号"
USER = "admin"
ROWS, TWICE = 320, 250  # TWICE：第几行（算上表头）是重复的


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], f"""
import base64, io
from openpyxl import Workbook
from pearnly_erp_portal.masters import company as companies
frappe.set_user("{USER}@erp.regression")
companies.set_active_company({company(manifest)!r})
book = Workbook(); sheet = book.active
sheet.append(["product_name", "internal_code", "code_value", "unit", "category"])
rows = [[f"BULK {tag} {{i}}", f"BK{tag}{{i:03d}}", f"BULK{tag}{{i:04d}}", "pc", f"Sort {tag} {{i % 3}}"] for i in range({ROWS})]
rows.insert({TWICE} - 2, ["BULK TWICE {tag}", None, "BULK{tag}0004", "pc", None])
for row in rows: sheet.append(row)
data = io.BytesIO(); book.save(data)
frappe.db.commit()
print(json.dumps({{"xlsx": base64.b64encode(data.getvalue()).decode()}}))
""")
    return {**out, "tag": tag, "cases": []}


def steps(params, camera_code=None):
    return [{"name": "导入", "js": JS + ACTION + BARS + f"""
const t=await frappe.pearnly.texts('product.');
await until(()=>pageOf('pearnly-products')&&document.querySelector('.result, .no-result'), 25000); await idle();
const via=await action(t('product.action.import')); if(!via) return {{error:'no import button'}};
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.pick&&cur_dialog, 15000);
if(!d) return {{error:'no import dialog'}}; d.fields_dict.pick.$input.click();
{put_file(params['xlsx'], 'bulk.xlsx')}
if(!await until(()=>d.get_value('file_name'), 20000)) return {{error:'sheet not attached'}}; await idle(); await sleep(300);
d.get_primary_btn().click();
const note=await until(()=>[...document.querySelectorAll('.alert-message, .desk-alert')].map(e=>e.innerText.trim()).find(s=>s.includes('{ROWS}')), 90000);
const skipped=await until(()=>[...document.querySelectorAll('.msgprint')].map(e=>e.innerText.trim()).find(Boolean), 10000); await idle();
return {{via, note, skipped, bars, left: !!document.querySelector('.modal.show .progress-bar')}};"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "导入"), {})
    return [
        {"case": "the sheet goes in behind a progress bar with real numbers", "seen": seen, "ok": real(seen.get("bars"), ROWS + 1) and seen.get("left") is False},
        {"case": "says how many went in, and names the repeated row by its line in the sheet", "seen": seen,
         "ok": str(ROWS) in str(seen.get("note") or "") and f"{TWICE}:" in str(seen.get("skipped") or "")},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP Product", filters={{"product_name": ["like", "BULK%{params['tag']}%"]}}, fields=["code", "barcode", "internal_code", "origin", "category", "owner"], limit_page_length=0)
print(json.dumps({{"rows": len(rows), "codes": len({{r.code for r in rows}}), "barcodes": len({{r.barcode for r in rows}}), "kinds": len({{r.category for r in rows}}),
                  "origin": sorted({{r.origin for r in rows}}), "owner": sorted({{r.owner for r in rows}})}}))
""")
    return [{"case": "every good row is one item with its own code, made by the person who imported", "saved": got,
             "ok": got == {"rows": ROWS, "codes": ROWS, "barcodes": ROWS, "kinds": 3, "origin": ["import"], "owner": [f"{USER}@erp.regression"]}}]
