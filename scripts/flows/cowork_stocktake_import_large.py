"""流程用例：Cowork 盘点上传大表——排后台、原生进度条报真实行数，做完打开这一份（01-02）。1,200 行，一半带实盘。"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402
from import_lib import BARS, put_file, real  # noqa: E402

TITLE = "Cowork 盘点上传大表：后台进、真实进度"
USER = "stocktake@cowork.regression"
ROWS = 1200


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], f"""
import base64, io
from openpyxl import Workbook
book = Workbook(); sheet = book.active
sheet.append(["product_code", "product_name", "unit", "book_qty", "actual_qty", "warehouse"])
for i in range({ROWS}): sheet.append([f"CWL{tag}{{i:04d}}", f"Large {tag} {{i}}", "pcs", 5, 4 if i % 2 else None, "Main"])
data = io.BytesIO(); book.save(data)
print(json.dumps({{"xlsx": base64.b64encode(data.getvalue()).decode()}}))
""")
    return {**out, "title": f"flow large {tag}", "cases": []}


def steps(params, camera_code=None):
    return [{"name": "新建盘点", "js": JS + ACTION + BARS + f"""
const t=await frappe.pearnly.texts('cowork.stock.');
await until(()=>pageOf('pearnly-stocktake')&&frappe.get_route().length===1&&$.active===0, 25000); await idle();
const via=await action(t('cowork.stock.count.new')); if(!via) return {{error:'no new count button'}};
const d=await until(()=>window.cur_dialog&&cur_dialog.$wrapper.is(':visible')&&cur_dialog.fields_dict.title&&cur_dialog, 15000);
if(!d) return {{error:'no new count dialog'}}; await d.set_value('title', {js_value(params['title'])}); await sleep(300); d.fields_dict.pick.$input.click();
{put_file(params['xlsx'], 'large.xlsx')}
if(!await until(()=>d.get_value('file_name'), 20000)) return {{error:'sheet not attached'}}; await idle(); await sleep(300);
d.get_primary_btn().click();
const opened=await until(()=>!d.$wrapper.is(':visible')&&frappe.get_route()[1], 90000); await idle(); await sleep(500);
return {{via, opened:!!opened, bars, left:!!document.querySelector('.modal.show .progress-bar'), msg:msg()}};"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "新建盘点"), {})
    return [{"case": "the sheet goes in behind a progress bar with real numbers, then the count opens", "seen": seen,
             "ok": real(seen.get("bars"), ROWS) and seen.get("opened") is True and seen.get("left") is False and not seen.get("msg")}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
tasks = frappe.get_all("Cowork Stocktake Task", filters={{"title": {params['title']!r}}}, fields=["name", "created_by"], limit_page_length=0)
where = {{"task": ["in", [t.name for t in tasks]]}}
print(json.dumps({{"tasks": [t.created_by for t in tasks], "items": frappe.db.count("Cowork Stocktake Item", where), "entries": frappe.db.count("Cowork Stocktake Entry", where)}}))
""")
    return [{"case": "one count with every row and every counted number, made by the person who uploaded", "saved": got,
             "ok": got == {"tasks": [USER], "items": ROWS, "entries": ROWS // 2}}]
