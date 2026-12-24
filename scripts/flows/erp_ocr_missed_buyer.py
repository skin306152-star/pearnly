"""流程用例：ERP 采购票首读没读到买方（本公司），那一页自己再读一次（12-23，买方漏读 ①）。

三张一页的油票从 LINE 收单的识别任务读（假识别，同一份票先后给两次读法，`twice_read_site`），再从「编辑」打开网页采购单：
- 首读没买方、再读有：表单勾着「税务发票」，提交后税额 105 进进项；
- 两次都没有（票上没印）：打开就弹「抵不抵」（预选记费用），答了记费用、税额 0，提交时不再问；关掉没答的（LATER），提交时再问，答了才提交。
  读到买方的不弹。
三张都正好读两次，不多读。明细只记账、不入库（不牵扯选仓）。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import JS, void_documents

TITLE = "ERP 采购票首读漏了买方：再读一次补上，税额照抵；两次都没有就照原来不抵"
USER = "admin@erp.regression"
CASES = {"FOUND": ("fuel_receipt", True), "NONE": ("fuel_receipt", False), "LATER": ("fuel_receipt", False)}
CAPTURE = ("window.__fgs=[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
           "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};"
           "frappe.ui.FieldGroup.prototype.__cap=1;}")


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    # 只看单据，不排进账本；公司税号用过校验位的（识别按它认本公司）。格结束还原
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0, "tax_id": "0105566000079"})
    tag = uuid.uuid4().hex[:6]
    read = lab.python(manifest["site"], f"""
import sys
sys.path.insert(0, "/workspace/scripts/flows")
import twice_read_site
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({company!r})
print(json.dumps(twice_read_site.erp({company!r}, {USER!r}, {tag!r}, {CASES!r}), default=str))
""")
    return {"read": read, "tag": tag}


def cleanup(lab, manifest, params):
    names = lab.python(manifest["site"], f"""
print(json.dumps(frappe.get_all("Purchase Document", filters={{"doc_no": ["like", "TWICE-%-{params['tag']}"]}}, pluck="name", limit_page_length=10)))
""")
    void_documents(lab, manifest["site"], names)


def steps(params, camera_code=None):
    def submit(case):
        return (JS + CAPTURE + f"frappe.set_route('pearnly-purchase','line',{json.dumps(params['read'][case]['intake'])});"
                "const form=await until(()=>(window.__fgs||[]).filter(f=>f.fields_dict&&f.fields_dict.has_vat"
                "&&(f.wrapper.jquery?f.wrapper[0]:f.wrapper).isConnected).pop(), 30000);"
                "if(!form) return {error:'no form'}; await idle(); await sleep(1200);"
                "const box=()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.choice&&cur_dialog;"
                "const answer=async d=>{const was=d.get_value('choice'); await sleep(600); await d.set_value('choice','expense'); d.get_primary_btn().click();"
                " await until(()=>!d.display, 20000); await idle(); return was;};"
                "let asked=null; if(box()){"
                + ("asked=box().get_value('choice'); const d=box(); d.hide(); await until(()=>!d.display, 20000);" if case == "LATER" else "asked=await answer(box());") + "}"
                "for(const line of window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.unit_price&&f.fields_dict.stock_in)) await line.set_value('stock_in',0);"
                "const invoice=form.get_value('has_vat'), number=form.get_value('doc_no');"
                "const b=await until(()=>all('.page-head .primary-action, .page-head .btn-primary').pop()); if(!b) return {error:'no submit button'};"
                "const from=frappe.get_route().join('/'), gone=()=>frappe.get_route().join('/')!==from;"
                "b.click(); let late=null; await until(()=>gone()||box(), 30000); if(box()&&!gone()) late=await answer(box()); await until(gone, 30000); await idle();"
                "return {asked, late, invoice, number, route:frappe.get_route().join('/'), msg:msg()};")
    return [{"name": case, "shot": True, "file": case.lower(), "js": submit(case)} for case in CASES]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    return [{"case": "首读没有买方的都正好再读一次", "seen": params["read"], "ok": all(row["asked"] == 2 for row in params["read"].values())},
            {"case": "再读有买方：表单勾着税务发票", "seen": by.get("FOUND"),
             "ok": bool((by.get("FOUND") or {}).get("invoice")) and by["FOUND"].get("number") == params["read"]["FOUND"]["number"]},
            {"case": "两次都没有：不勾", "seen": by.get("NONE"), "ok": (by.get("NONE") or {}).get("invoice") in (0, False)},
            {"case": "抵不抵：读到买方的不问；没有的打开就问、预选记费用，答过不再问；关掉没答的提交时再问", "seen": [by.get(case) for case in CASES],
             "ok": [[(by.get(case) or {}).get(key, "?") for key in ("asked", "late")] for case in CASES] == [[None, None], ["expense", None], ["expense", "expense"]]}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Purchase Document", filters={{"doc_no": ["like", "TWICE-%-{params['tag']}"], "status": "submitted"}},
                      fields=["doc_no", "has_vat", "vat_amount", "grand_total"], limit_page_length=10)
print(json.dumps({{row.doc_no.split("-")[1]: [int(row.has_vat or 0), float(row.vat_amount or 0), float(row.grand_total or 0)] for row in rows}}))
""")
    return [{"case": "补上买方的税额进进项，没有的不抵，合计都是票面的", "saved": got,
             "ok": got == {"FOUND": [1, 105.0, 1605.0], "NONE": [0, 0.0, 1605.0], "LATER": [0, 0.0, 1605.0]}}]
