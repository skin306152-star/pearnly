"""流程用例：ERP 部门主档（2026-12-22，公司下面的主档，照 Express 的部门表）。

- 没接账本的公司（老数据）：页头有「新建部门」，新建一个 → 列表里出现、库里记下；同一个代码再建被拒；搜索按代码找得到。
- 接了 Express 的公司（新开户）：部门从账本读回（这里按正式落库函数 `express.masters._departments` 落两个），页头没有「新建部门」，
  打开一行各栏只读、保存键不可点；接口直接新建同样被拒（服务端拦，不靠页面隐藏）。
"""
from __future__ import annotations

import json
import uuid

TITLE = "ERP 部门主档：自建公司新建 / 查重 / 搜索，接账本的公司只读"
IDLE = ("const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};")
CAPTURE = ("window.__dlgs=window.__dlgs||[];if(!frappe.ui.Dialog.prototype.__cap){const o=frappe.ui.Dialog.prototype.show;"
           "frappe.ui.Dialog.prototype.show=function(){window.__dlgs.push(this);return o.apply(this,arguments)};frappe.ui.Dialog.prototype.__cap=1;}")
API = "pearnly_erp_portal.masters.departments."
CODES = "[...document.querySelectorAll('.result .list-row-container [data-fieldname=\"department_code\"]')].filter(e=>!e.closest('.list-row-head')).map(e=>e.textContent.trim())"
PRIMARY = "(()=>{const b=frappe.pages['pearnly-departments'].page.btn_primary;return !!(b&&b.is(':visible'));})()"


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    tag = uuid.uuid4().hex[:3].upper()
    out = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import masters, push
from pearnly_erp_portal.masters import company as companies
frappe.set_user("admin@erp.regression")
companies.set_active_company({company!r})
linked = bool(push.linked({company!r}))
synced = []
if linked:
    masters._departments({company!r}, "FLOW", {{"departments": [{{"code": "F1", "name": "ฝ่ายขาย", "short": "ขาย"}},
                                                               {{"code": "F2", "name": "ฝ่ายบัญชี", "short": "บัญชี"}}]}})
    frappe.db.commit()
    synced = ["F1", "F2"]
print(json.dumps({{"linked": linked, "synced": synced}}))
""")
    return {**out, "company": company, "code": "D" + tag, "name": "แผนกทดสอบ " + tag, "cases": []}


def steps(params, camera_code=None):
    code, name = json.dumps(params["code"]), json.dumps(params["name"])
    create = (f"const made=await new Promise(done=>frappe.call({{method:'{API}api_create_department', type:'POST',"
              f" args:{{company:frappe.boot.pearnly_company, department_code:{code}, department_name:{name}}},"
              " callback:r=>done({ok:true, name:(r.message||{}).name}), error:r=>done({ok:false})}));")
    if params["linked"]:
        first = json.dumps(params["synced"][0])
        return [
            {"name": "页面", "js": IDLE + CAPTURE + f"await idle(); return {{primary: {PRIMARY}, codes: {CODES}}};"},
            {"name": "打开读回的部门", "js": IDLE +
             f"const cell=[...document.querySelectorAll('.result .list-row-container [data-fieldname=\"department_code\"]')].find(e=>e.textContent.trim()==={first});"
             "if(!cell) return {error:'synced row not found'}; const n=window.__dlgs.length; (cell.querySelector('a')||cell).click();"
             "for(let k=0;k<40&&window.__dlgs.length===n;k++) await new Promise(r=>setTimeout(r,250));"
             "const d=window.__dlgs[window.__dlgs.length-1]; if(!d||!d.fields_dict.department_code) return {error:'no department dialog'};"
             "const out={read_only:['department_code','department_name','name_alt','short_name','is_active'].every(f=>!!d.fields_dict[f].df.read_only),"
             " save_disabled: !!d.get_primary_btn().prop('disabled')}; d.hide(); return out;"},
            {"name": "选择框新建", "js": IDLE + "const n=window.__dlgs.length; const d=await frappe.pearnly.link_editors['ERP Department']({}); await idle();"
             "const out={message:(d&&d.$wrapper?d.$wrapper.text():'').trim().length>0, form: window.__dlgs.slice(n).some(x=>x.fields_dict.department_code)};"
             "await new Promise(r=>setTimeout(r,600)); d&&d.hide&&d.hide(); return out;"},
            {"name": "接口新建", "js": IDLE + create + "return made;"},
        ]
    return [
        {"name": "页面", "js": IDLE + CAPTURE + f"await idle(); return {{primary: {PRIMARY}, codes: {CODES}}};"},
        {"name": "新建部门", "js": IDLE +
         "const n=window.__dlgs.length; frappe.pages['pearnly-departments'].page.btn_primary.trigger('click');"
         "for(let k=0;k<40&&window.__dlgs.length===n;k++) await new Promise(r=>setTimeout(r,250));"
         "const d=window.__dlgs[window.__dlgs.length-1]; if(!d||!d.fields_dict.department_code) return {error:'no department dialog'};"
         "await new Promise(r=>setTimeout(r,600));"  # 淡入动画没完时原生弹窗不理会关闭（脚本比人快）
         f"await d.set_value('department_code', {code}); await d.set_value('department_name', {name});"
         "d.get_primary_btn().trigger('click'); for(let k=0;k<40&&d.$wrapper.is(':visible');k++) await new Promise(r=>setTimeout(r,250)); await idle();"
         f"return {{closed: !d.$wrapper.is(':visible'), codes: {CODES}}};"},
        {"name": "搜索", "js": IDLE +
         f"const q=frappe.pages['pearnly-departments'].page.fields_dict.q; await q.set_value({code}); await new Promise(r=>setTimeout(r,600)); await idle();"
         f"const found={CODES}; await q.set_value(''); await idle(); return {{codes: found}};"},
        {"name": "接口新建", "js": IDLE + create + "return made;"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    page, again = by.get("页面", {}), by.get("接口新建", {})
    if params["linked"]:
        opened = by.get("打开读回的部门", {})
        return [
            {"case": "no New button, synced rows listed", "seen": page,
             "ok": page.get("primary") is False and set(params["synced"]) <= set(page.get("codes") or [])},
            {"case": "synced department is read-only", "seen": opened,
             "ok": opened.get("read_only") is True and opened.get("save_disabled") is True},
            {"case": "New from a picker says where to create it, no form", "seen": by.get("选择框新建"),
             "ok": by.get("选择框新建") == {"message": True, "form": False}},
            {"case": "server refuses a new department", "seen": again, "ok": again.get("ok") is False},
        ]
    made, found = by.get("新建部门", {}), by.get("搜索", {})
    return [
        {"case": "New button shown", "seen": page, "ok": page.get("primary") is True},
        {"case": "created and listed", "seen": made, "ok": made.get("closed") is True and params["code"] in (made.get("codes") or [])},
        {"case": "found by code", "seen": found, "ok": found.get("codes") == [params["code"]]},
        {"case": "same code refused", "seen": again, "ok": again.get("ok") is False},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("ERP Department", filters={{"company": {params['company']!r}, "department_code": {params['code']!r}}},
                      fields=["department_name", "is_active", "ledger"])
synced = frappe.get_all("ERP Department", filters={{"company": {params['company']!r}, "express_code": ["in", {params['synced']!r} or [""]]}},
                        fields=["department_code", "ledger", "short_name", "is_active"], order_by="department_code asc")
print(json.dumps({{"rows": rows, "synced": synced}}))
""")
    if params["linked"]:
        return [{"case": "nothing created, synced rows kept", "saved": got,
                 "ok": got["rows"] == [] and [r["department_code"] for r in got["synced"]] == params["synced"]
                 and all(r["ledger"] == "express" and r["is_active"] == 1 and r["short_name"] for r in got["synced"])}]
    return [{"case": "exactly one row saved", "saved": got,
             "ok": len(got["rows"]) == 1 and got["rows"][0]["department_name"] == params["name"]
             and got["rows"][0]["is_active"] == 1 and not got["rows"][0]["ledger"]}]
