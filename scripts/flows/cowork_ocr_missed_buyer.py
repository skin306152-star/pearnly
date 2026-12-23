"""流程用例：Cowork 采购票首读没读到买方（本公司），那一页自己再读一次（12-23，买方漏读 ①）。

两张一页的油票从录入的识别任务读（假识别，同一份票先后给两次读法，`twice_read_site`），再打开复核页：
- 首读没买方、再读有：存下的票有本公司买方，票种是税务发票，写账按抵进项的车道；
- 两次都没有（票上没印）：照原来判成简式税务发票，不抵。
两张都正好读两次，不多读。Cowork 的本公司税号原来只在读完以后才用，漏传时这一步整个不起作用（12-23 审查）。
"""
from __future__ import annotations

import json
import uuid

TITLE = "Cowork 采购票首读漏了买方：再读一次补上，按税票记；两次都没有就照原来不抵"
USER = "admin@cowork.regression"
OWN = "0105566000079"  # 编造（过校验位）
CASES = {"FOUND": ("fuel_receipt", True), "NONE": ("fuel_receipt", False)}


def prepare(lab, manifest):
    # 没选推送账套的票按工作空间认本公司；格结束还原
    lab.set_fields(manifest["site"], "Cowork Workspace", manifest["workspace"], {"tax_id": OWN})
    tag = uuid.uuid4().hex[:6]
    read = lab.python(manifest["site"], f"""
import sys
sys.path.insert(0, "/workspace/scripts/flows")
import twice_read_site
frappe.set_user({USER!r})
print(json.dumps(twice_read_site.cowork({manifest['workspace']!r}, {USER!r}, {tag!r}, {CASES!r}), default=str))
""")
    return {"read": read, "tag": tag, "record": read["FOUND"]["record"]}


def steps(params, camera_code=None):
    look = ("const sleep=ms=>new Promise(r=>setTimeout(r,ms)); let q=0; for(let k=0;k<80&&q<2;k++){await sleep(250);q=($.active===0)?q+1:0;}"
            "for(let k=0;k<60&&!document.querySelector('.frappe-control[data-fieldname=\"vat\"]');k++) await sleep(250); await sleep(1000);"
            "const v=n=>{const e=[...document.querySelectorAll(`.frappe-control[data-fieldname=\"${n}\"]`)].find(x=>x.getClientRects().length);"
            "if(!e) return null; const i=e.querySelector('input,textarea,select'); return i?i.value:(e.innerText||'').trim();};"
            "return {number:v('invoice_number'), type:v('document_type'), vat:v('vat'), route:frappe.get_route().join('/')};")
    return [{"name": "FOUND", "shot": True, "file": "found", "js": look},
            {"name": "NONE", "shot": True, "file": "none",
             "js": f"frappe.set_route('pearnly-intake','new',{json.dumps(params['read']['NONE']['record'])}); await new Promise(r=>setTimeout(r,1500));" + look}]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    return [{"case": "首读没有买方的都正好再读一次", "seen": params["read"], "ok": all(row["asked"] == 2 for row in params["read"].values())},
            {"case": "复核页打开的就是这两张票，票种不同", "seen": by,
             "ok": all((by.get(case) or {}).get("number") == params["read"][case]["number"] for case in CASES)
             and bool(by["FOUND"].get("type")) and by["FOUND"]["type"] != by["NONE"].get("type")}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from datetime import date
from pearnly_core.express_rules.push import field_rules
from pearnly_cowork.history import storage
out = {{}}
for case, row in {params['read']!r}.items():
    fields = ((storage.project(storage.read(row["record"])).get("pages") or [{{}}])[0] or {{}}).get("fields") or {{}}
    out[case] = [fields.get("buyer_tax") or "", fields.get("document_type"), field_rules.judge_direction(fields, today=date.today())[1]]
print(json.dumps(out))
""")
    return [{"case": "补上买方的按税票抵进项，没有的照原来记费用", "saved": got,
             "ok": got == {"FOUND": [OWN, "tax_invoice", "purchase"], "NONE": ["", "simplified_tax_invoice", "expense"]}}]
