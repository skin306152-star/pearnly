"""流程用例：ERP 采购网页表单的到期日写不写进账本（12-23，D-01 / D-10）。表单的到期日有按设置带出的默认值：人改过的才算这张票的到期日，
没动过的默认不算（写账沿用供应商档的账期）。

页面上依次提交未付的采购单：
- 手工新建、到期日改成单据日 + 30 天 → 写账用 30 天那一天；
- 手工新建、到期日不动 → 写账不带到期日；
- 手工新建、到期日改了又改回默认那天 → 认不出是人填的，按默认算、写账不带（已知判不出的情形，任务记录有写）；
- 这次上线前存的旧单（没有标记）点「修改」、到期日不动 → 不带；改了 → 带改后的；
- LINE 收单从「编辑」打开（票面没写到期日、票是 20 天前的）、到期日不动 → 写账不带到期日（表单的默认是今天，不是票面写的）。
库里按写账取单的同一个函数（`express.push.document`）核。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import JS, codes, void_documents

TITLE = "ERP 采购：人填的到期日写进账本，表单默认的不写"
USER = "admin@erp.regression"
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
FORM = """
const form=await until(()=>(window.__fgs||[]).filter(f=>f.fields_dict&&f.fields_dict.supplier_name&&f.fields_dict.due_date
  &&(f.wrapper.jquery?f.wrapper[0]:f.wrapper).isConnected).pop(), 30000);
if(!form) return {error:'no form'};
await idle(); await sleep(1200);
"""
SUBMIT = """
await idle();
const b=await until(()=>all('.page-head .primary-action, .page-head .btn-primary').pop());
if(!b) return {error:'no submit button'};
const from=frappe.get_route().join('/'); b.click();
await until(()=>frappe.get_route().join('/')!==from, 30000); await idle();
return {shown, route:frappe.get_route().join('/'), msg:msg()};
"""
CAPTURE = ("window.__fgs=[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
           "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};"
           "frappe.ui.FieldGroup.prototype.__cap=1;}")


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})  # 只看单据与取单，不排进账本；格结束还原
    tag = uuid.uuid4().hex[:6]
    out = lab.python(manifest["site"], f"""
import base64, hashlib
from pearnly_erp_portal.integrations import intake
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({company!r})
result = {{"doc_no": "DUE-L-{tag}", "doc_date": frappe.utils.add_days(frappe.utils.nowdate(), -20), "doc_kind": "purchase_invoice",
          "has_vat": 1, "supplier_name": "flow due line {tag}",
          "lines": [{{"item_type": "service", "description": "ค่าบริการ {tag}", "qty": 1, "unit_price": 30, "vat_rate": 7}}]}}
file = frappe.get_doc({{"doctype": "File", "file_name": "line-due-{tag}.png", "is_private": 1,
                        "content": base64.b64decode({PIXEL!r})}}).insert(ignore_permissions=True)
doc = frappe.get_doc({{"doctype": intake.DOCTYPE, "status": intake.READY, "direction": "purchase", "sent_by": {USER!r},
                       "line_user_id": "U-flow-due-{tag}", "language": "zh", "media_type": "image", "company": {company!r}, "party": "@doc",
                       "is_paid": 0, "source_file": file.file_url, "source_file_name": file.name, "received_at": frappe.utils.now(), "file_hash": hashlib.sha256(b"due-{tag}").hexdigest(),
                       "result": json.dumps(result, ensure_ascii=False)}}).insert(ignore_permissions=True)
from pearnly_erp_portal.purchasing import entry
old = {{}}
for kind in ("O", "P"):   # 旧单：单上有到期日、没有「票面写的 / 人填的」标记
    old[kind] = entry.post({{"company": {company!r}, "supplier_name": "flow due old " + kind + " {tag}", "doc_date": frappe.utils.nowdate(),
        "doc_no": "DUE-" + kind + "-{tag}", "doc_kind": "expense", "has_vat": 1, "is_paid": 0, "due_date": frappe.utils.add_days(frappe.utils.nowdate(), 7),
        "lines": [{{"item_type": "service", "description": "old", "qty": 1, "unit_price": 10, "vat_rate": 7}}]}},
        request_id="flow-due-" + kind + "-{tag}")["name"]
frappe.db.commit()
# 复核卡上的「到期日」（`printed_due`）：填了照填的、清空了就没有（识别抄下的那份 `due_date` 不再带出来）；没有这一项 = 抄到了但判为不合理，只显示
built = [intake.build_payload(doc, {{**result, "due_date": "2027-01-14", **extra}}) for extra in
         ({{"printed_due": "2027-01-20"}}, {{"printed_due": ""}}, {{}})]
built = [[str(row.get("due_date") or ""), row.get("due_given")] for row in built]
print(json.dumps({{"built": built, "old": old, "intake": doc.name, "tag": {tag!r}, "typed": frappe.utils.add_days(frappe.utils.nowdate(), 30)}}))
""")
    return {**out, "scan": codes(manifest)["by_barcode"]["scan"]}


def _names(lab, manifest, params):
    return lab.python(manifest["site"], f"""
print(json.dumps(frappe.get_all("Purchase Document", filters={{"doc_no": ["like", "DUE-%-{params['tag']}"]}}, pluck="name", limit_page_length=10)))
""")


def cleanup(lab, manifest, params):
    void_documents(lab, manifest["site"], _names(lab, manifest, params))


def steps(params, camera_code=None):
    def manual(kind, due, back=False):
        name = json.dumps(f"flow due {kind} {params['tag']}")
        number = json.dumps(f"DUE-{kind}-{params['tag']}")
        return (JS + CAPTURE + "frappe.set_route('pearnly-purchase'); await idle(); await sleep(600); window.__fgs=[];"
                "frappe.set_route('pearnly-purchase','new');" + FORM +
                "const entry=window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.entry_manual).pop();"
                "if(entry){await entry.set_value('entry_manual',1); await idle();}"
                "const line=await until(()=>window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.unit_price).pop());"
                f"await form.set_values({{supplier_name:{name}, doc_no:{number}, doc_kind:'expense', is_paid:0}}); await idle();"
                "const before=form.get_value('due_date');"
                + (f"await form.set_value('due_date', {json.dumps(due)});" if due else "")
                + ("await form.set_value('due_date', before);" if back else "") +
                # 明细物料格输条码回车认出商品（同 `erp_purchase_create`），只记账、不入库
                "const inp=line.fields_dict.entry_choice.input; inp.focus();"
                f"inp.value={json.dumps(params['scan'])}; inp.dispatchEvent(new Event('input',{{bubbles:true}}));"
                "inp.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));"
                "await until(()=>line.get_value('product'),25000); if(!line.get_value('product')) return {error:'product not chosen by code'};"
                "await idle(); await line.set_values({stock_in:0, qty:1, unit_price:10});"
                "const shown=form.get_value('due_date');" + SUBMIT)
    def amend(kind, due):
        return (JS + CAPTURE + f"frappe.set_route('pearnly-purchase','amend',{json.dumps(params['old'][kind])});" + FORM +
                (f"await form.set_value('due_date', {json.dumps(due)});" if due else "") + "const shown=form.get_value('due_date');" + SUBMIT)
    return [
        {"name": "手工填到期日", "shot": True, "file": "1-typed", "js": manual("T", params["typed"])},
        {"name": "手工不动到期日", "js": manual("D", None)},
        {"name": "手工改回默认", "js": manual("B", params["typed"], back=True)},
        {"name": "旧单修改不动到期日", "js": amend("O", None)},
        {"name": "旧单修改改到期日", "js": amend("P", params["typed"])},
        {"name": "LINE 编辑提交", "shot": True, "file": "3-line", "js": JS + CAPTURE +
         f"frappe.set_route('pearnly-purchase','line',{json.dumps(params['intake'])});" + FORM +
         "for(const line of window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.unit_price&&f.fields_dict.stock_in)) await line.set_value('stock_in',0);"
         "const shown=form.get_value('due_date');" + SUBMIT},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = [{"case": f"{step}：提交成功", "seen": by.get(step),
            "ok": bool((by.get(step) or {}).get("route")) and not (by.get(step) or {}).get("error")
            and not {"new", "line", "amend"} & set(by[step]["route"].split("/"))}
           for step in ("手工填到期日", "手工不动到期日", "手工改回默认", "旧单修改不动到期日", "旧单修改改到期日", "LINE 编辑提交")]
    out.append({"case": "复核卡上改过的到期日照改的、清空的不带", "seen": params["built"],
                "ok": params["built"] == [["2027-01-20", 1], ["", None], ["2027-01-14", None]]})
    return out + [{"case": "表单上看得见填的到期日", "seen": (by.get("手工填到期日") or {}).get("shown"),
                   "ok": (by.get("手工填到期日") or {}).get("shown") == params["typed"]}]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import push
frappe.set_user({USER!r})
out = {{}}
for row in frappe.get_all("Purchase Document", filters={{"doc_no": ["like", "DUE-%-{params['tag']}"], "status": "submitted"}},
                          fields=["name", "doc_no", "due_date", "status", "is_paid"], limit_page_length=10):
    body = push.document("Purchase Document", row.name)
    out[row.doc_no.split("-")[1]] = {{**row, "sent": body.get("due_date"), "paid": body.get("paid")}}
print(json.dumps(out, default=str))
""")
    want = {"T": params["typed"], "D": None, "B": None, "O": None, "P": params["typed"], "L": None}
    return [{"case": {"T": "人填的到期日随单写账", "D": "没动过的默认不写账", "B": "改了又改回默认那天，按默认算",
                      "O": "旧单修改、到期日没动，不写账", "P": "旧单修改、到期日改过，写改后的",
                      "L": "LINE 单在网页提交，默认不当票面写的"}[key],
             "saved": got.get(key), "ok": bool(got.get(key)) and got[key]["status"] == "submitted" and got[key]["paid"] is False
             and got[key]["sent"] == due} for key, due in want.items()]
