"""流程用例：Cowork 连续盘点点「完成」也保存当前这一条（与 ERP `erp.stocktake.done-saves` 同一套步骤）。

每套数据现场上传一份只有一件的小盘点 → ①空白点「完成」直接走；②输码认出、数量空着点「完成」停住出原生提示，点右上角关闭能走、不记；
③输码认出、填 3 点「完成」存好再走。库里这份盘点只有这一条（这件、数量 3），盘点行实盘数量是 3。
"""
from __future__ import annotations

import json
import uuid

from stocktake_lib import done_judge, done_steps

TITLE = "Cowork 盘点：点「完成」先保存当前这一条"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    code = f"CWD{tag}"
    out = lab.python(manifest["site"], f"""
import io
from openpyxl import load_workbook
from pearnly_cowork.stocktake import upload
frappe.set_user("admin@cowork.regression")
book = load_workbook(io.BytesIO(upload.template()))
book.active.append([{code!r}, "Flow done {tag}", "", "pcs", 5, "", "Main", "A-1", ""])
data = io.BytesIO(); book.save(data)
task = upload.create("flow done {tag}", {str(uuid.uuid4())!r}, data.getvalue())
frappe.db.commit()
item = frappe.db.get_value("Cowork Stocktake Item", {{"task": task["id"], "product_code": {code!r}}}, "name")
print(json.dumps({{"count": task["id"], "item": item}}))
""")
    return {**out, "code": code}


def steps(params, camera_code=None):
    return done_steps(params["code"])


def judge(params, results, camera_code=None):
    return done_judge(results)


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Stocktake Entry", filters={{"task": {params['count']!r}, "voided": 0}}, fields=["item", "quantity"],
                      limit_page_length=20)
actual = frappe.db.get_value("Cowork Stocktake Item", {params['item']!r}, "actual_qty")
print(json.dumps({{"rows": [{{"item": r.item, "qty": float(r.quantity)}} for r in rows],
                  "actual": None if actual is None else float(actual)}}))
""")
    return [{"case": "only the done-saved entry is recorded, with its quantity, and the count line includes it", "saved": got,
             "ok": got["rows"] == [{"item": params["item"], "qty": 3.0}] and got["actual"] == 3.0}]
