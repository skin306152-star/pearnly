"""流程用例：ERP 网页上传识别来的票，票面没写付款、这家也没记过的，付款一栏空着、选了才能提交（用户 12-23「网页空着选了才能提交」）。

不调真识别：`recognition.background.run` 照跑，只把读票那一步换成造好的结果；页面上点「OCR」拿到的就是后台给网页的那份。采购、销售各走：
- 识别完「付款状态 / 收款状态」空着、「已付款」勾选不出；不选就点提交 → 留在原页、没建出单；选了能提交，库里按选的记；
- 同一文件里的第 2 张（待提交记录）从编辑页打开，同样空着；
- 手工新建的照旧默认已付；
- 服务端：没选的直接交上来也拒收；选过的按对方记住，下一张自动带出；票面写明的、销售收据照依据带出。
"""
from __future__ import annotations

import json
import uuid

from erp_lib import JS, void_documents

TITLE = "ERP 网页识别的票没写付款：空着，选了才能提交"
USER = "admin@erp.regression"
# 这张小图的字节恰好能按文字编码解开：复制原件时若当文字转码，第 2 张的原件就打不开（12-24）
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
DOCTYPES = {"purchase": "Purchase Document", "sales": "ERP Sales Document"}
CAPTURE = ("window.__fgs=[];if(!frappe.ui.FieldGroup.prototype.__cap){const o=frappe.ui.FieldGroup.prototype.make;"
           "frappe.ui.FieldGroup.prototype.make=function(){window.__fgs.push(this);return o.apply(this,arguments)};"
           "frappe.ui.FieldGroup.prototype.__cap=1;}")
FORM = """
const form=await until(()=>(window.__fgs||[]).filter(f=>f.fields_dict&&f.fields_dict.payment_choice&&f.fields_dict.is_paid
  &&(f.wrapper.jquery?f.wrapper[0]:f.wrapper).isConnected).pop(), 30000);
if(!form) return {error:'no form'};
await idle(); await sleep(1200);
const seen=key=>vis(form.fields_dict[key].$wrapper[0]);
const look=()=>({choice:seen('payment_choice')?form.get_value('payment_choice')||'':null, checkbox:seen('is_paid')?Number(form.get_value('is_paid')):null,
  method:seen('payment_method')?form.fields_dict.payment_method.$input?.val()??form.get_value('payment_method')??'':null});
const close=async()=>{for(const m of all('.modal.show')) $(m).modal('hide'); await sleep(600);};
const submit=async()=>{await idle();const b=await until(()=>all('.page-head .primary-action, .page-head .btn-primary').pop());
  const from=frappe.get_route().join('/'); if(!b) return {error:'no submit button'}; b.click(); return from;};
"""


def prepare(lab, manifest):
    company = manifest.get("company") or manifest["companies"][0]
    lab.set_fields(manifest["site"], "ERP Company", company, {"express_enabled": 0})  # 只看单据，不排进账本；格结束还原
    tag = uuid.uuid4().hex[:6]
    return lab.python(manifest["site"], f"""
import base64, importlib
from pearnly_erp_portal.masters import company as companies
from pearnly_erp_portal.recognition import background, payment, progress
frappe.set_user({USER!r}); companies.set_active_company({company!r})
files = {{kind: frappe.get_doc({{"doctype": "File", "file_name": "pay-" + kind + "-{tag}.png", "is_private": 1,
         "content": base64.b64decode({PIXEL!r}) + kind.encode()}}).insert(ignore_permissions=True) for kind in ("purchase", "sales")}}  # 一张票只属于一边：各用各的原件
def ticket(kind, n, **more):
    who = {{"supplier_name": "flow pay {tag} " + n}} if kind == "purchase" else {{"buyer_name": "flow pay {tag} " + n}}
    lines = [{{"item_type": "service", "description": "ค่าบริการ {tag}", "qty": 1, "unit_price": 100, **({{"vat_rate": 7}} if kind == "purchase" else {{"vat_applicable": 1}})}}]
    return {{"doc_no": "PAY-" + n + "-{tag}", "doc_date": frappe.utils.nowdate(), "document_type": "tax_invoice", "has_vat": 1, "source": "ocr",
             "doc_kind": "purchase_invoice" if kind == "purchase" else "receipt", "printed": {{"subtotal": 100, "vat": 7, "total": 107}}, "lines": lines, **who, **more}}
out = {{"tag": {tag!r}, "company": {company!r}, "read": {{}}, "extra": {{}}, "given": {{}}}}
for kind in ("purchase", "sales"):
    module = importlib.import_module(background.MODULES[kind]); real = module.recognise
    token = "flowpay" + kind + "{tag}"
    module.recognise = lambda **kwargs: {{**ticket(kind, "A"), "additional": [ticket(kind, "B")]}}
    try: background.run(kind, token, {USER!r}, "zh", {{"company": {company!r}, "attachments": [{{"file": files[kind].name, "kind": "bill"}}], "document_name": None}})
    finally: module.recognise = real
    done = progress.read(token)
    out["read"][kind] = done.get("result") or {{"error": str(done)[:300]}}
    out["extra"][kind] = [row["name"] for row in (out["read"][kind].get("additional_records") or [])]
    out["given"][kind] = [payment.web_fields({company!r}, kind, ticket(kind, "C", **more)) for more in
                          ({{"printed_payment": "transfer"}}, {{"printed_payment": "credit"}}, {{"document_type": "receipt"}})]
frappe.db.commit(); print(json.dumps(out, ensure_ascii=False, default=str))
""")


def _names(lab, manifest, params):
    return lab.python(manifest["site"], f"""
out = {{}}
for kind, doctype, field in (("purchase", "Purchase Document", "supplier_name"), ("sales", "ERP Sales Document", "buyer_name")):
    out[kind] = frappe.get_all(doctype, filters={{field: ["like", "flow pay {params['tag']}%"]}}, pluck="name", limit_page_length=10)
print(json.dumps(out))
""")


def cleanup(lab, manifest, params):
    for kind, names in _names(lab, manifest, params).items():
        void_documents(lab, manifest["site"], names, DOCTYPES[kind])


def steps(params, camera_code=None):
    out = []
    for kind, word, choice, method in (("purchase", "采购", "paid", "transfer"), ("sales", "销售", "unpaid", "")):
        page = f"pearnly-{kind}"
        opened = JS + CAPTURE + f"frappe.set_route('{page}'); await idle(); await sleep(600); window.__fgs=[]; frappe.set_route('{page}','new');" + FORM
        out.append({"name": f"{word}手工新建", "js": opened +
                    "const entry=window.__fgs.filter(f=>f.fields_dict&&f.fields_dict.entry_manual).pop();"
                    "if(entry){await entry.set_value('entry_manual',1); await idle(); await sleep(600);} return look();"})
        out.append({"name": f"{word}识别", "shot": True, "file": f"{kind}-asked", "js": opened +
                    f"frappe.pearnly.trade.recognise=async()=>structuredClone({json.dumps(params['read'][kind], ensure_ascii=False)});"
                    "form.fields_dict.recognise.df.click(); await until(()=>form.get_value('payment_choice')!==undefined&&seen('payment_choice'),20000);"
                    "await idle(); await sleep(800); const asked=look();"
                    # 不选就提交：被必填拦下，留在原页
                    "const from=await submit(); await sleep(2500); const blocked={route:frappe.get_route().join('/')===from, msg:msg()}; await close();"
                    f"await form.set_value('payment_choice',{json.dumps(choice)}); await sleep(600); const chosen=look();"
                    + ("await submit(); await sleep(2000); const half={route:frappe.get_route().join('/')===from}; await close();"
                       f"await form.set_value('payment_method',{json.dumps(method)});" if method else "const half=null;") +
                    "await submit(); await until(()=>frappe.get_route().join('/')!==from,30000); await idle();"
                    "window.__made=frappe.get_route()[1];"
                    "return {asked, blocked, chosen, half, route:frappe.get_route().join('/'), msg:msg()};"})
        if kind == "purchase":
            out.append({"name": "修改单重新识别", "js": JS + CAPTURE +
                        f"window.__fgs=[]; frappe.set_route('{page}','amend',window.__made);" + FORM +
                        "const before=look();"
                        f"frappe.pearnly.trade.recognise=async()=>({{...structuredClone({json.dumps(params['read'][kind], ensure_ascii=False)}), payment_ask:undefined, is_paid:0}});"
                        "form.fields_dict.recognise.df.click(); await until(()=>form.get_value('doc_no')&&!document.querySelector('.pearnly-waiting'),20000);"
                        "await idle(); await sleep(1500); await close(); return {before, after:look()};"})
        extra = (params["extra"].get(kind) or [""])[0]
        out.append({"name": f"{word}第 2 张", "shot": True, "file": f"{kind}-second", "js": JS + CAPTURE +
                    f"frappe.set_route('{page}','line',{json.dumps(extra)});" + FORM +
                    # 原件预览真的解得开（复制出来的那份与上传的一样）
                    "const pic=await until(()=>[...document.querySelectorAll('.pearnly-document-canvas img')].find(i=>i.complete&&i.naturalWidth>0),8000);"
                    "return {...look(), picture:pic?pic.naturalWidth:0};"})
    return out


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    out = []
    for kind, word, method in (("purchase", "采购", True), ("sales", "销售", False)):
        manual, read, second = by.get(f"{word}手工新建") or {}, by.get(f"{word}识别") or {}, by.get(f"{word}第 2 张") or {}
        asked, blocked = read.get("asked") or {}, read.get("blocked") or {}
        out += [
            {"case": f"{word}：手工新建照旧默认已付、不出必选格", "seen": manual, "ok": manual.get("checkbox") == 1 and manual.get("choice", 0) is None},
            {"case": f"{word}：识别来的票没写付款，那一栏空着，「已付款」勾选不出", "seen": asked,
             "ok": asked.get("choice") == "" and asked.get("checkbox", 0) is None},
            {"case": f"{word}：没选就提交被拦，留在原页", "seen": blocked, "ok": blocked.get("route") is True and bool(blocked.get("msg"))},
            {"case": f"{word}：选了能提交", "seen": {key: read.get(key) for key in ("chosen", "half", "route", "msg", "error")},
             "ok": bool(read.get("route")) and "new" not in read["route"].split("/")
             and (not method or ((read.get("half") or {}).get("route") is True and not (read.get("chosen") or {}).get("method")))},
            {"case": f"{word}：同一文件第 2 张从编辑页打开，同样空着", "seen": second,
             "ok": second.get("choice") == "" and second.get("checkbox", 0) is None},
            {"case": f"{word}：第 2 张的原件图打得开", "seen": second.get("picture"), "ok": second.get("picture") == 1},
        ]
    again = by.get("修改单重新识别") or {}
    out.append({"case": "采购：在「修改」上重新识别，付款照单上原来选的（已付、转账），不被识别结果盖掉", "seen": again,
                "ok": bool(again.get("before")) and again["before"].get("checkbox") == 1 and again.get("after") == again["before"]})
    return out


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import importlib
from pearnly_erp_portal.recognition import payment
frappe.set_user({USER!r})
READ, out = json.loads({json.dumps(json.dumps(params['read'], ensure_ascii=False))}), {{}}
for kind, doctype, field, module in (("purchase", "Purchase Document", "supplier_name", "purchasing"), ("sales", "ERP Sales Document", "buyer_name", "sales")):
    entry = importlib.import_module("pearnly_erp_portal." + module + ".entry"); fields = ["name", "payment_status", "payment_method", "source", field]
    rows = frappe.get_all(doctype, filters={{field: ["like", "flow pay {params['tag']}%"], "status": "submitted"}}, fields=fields, limit_page_length=10)
    body = {{key: value for key, value in READ[kind].items() if key not in ("additional_records", "image_sha256")}}; body.update(company={params['company']!r}, doc_no="PAY-X-{params['tag']}")
    refused = []
    for more in ({{}}, {{"payment_ask": ""}}, {{"is_paid": 1}}):
        try: entry.post({{**body, **more}}, request_id="flow-pay-" + kind + str(len(refused)) + "-{params['tag']}"); refused.append("accepted")
        except frappe.ValidationError as error: frappe.db.rollback(); frappe.clear_messages(); refused.append(str(error)[:120])
    out[kind] = {{"rows": rows, "refused": refused, "next": payment.web_fields({params['company']!r}, kind, READ[kind])}}
print(json.dumps(out, ensure_ascii=False, default=str))
""")
    buy, sell = got["purchase"], got["sales"]
    given = params["given"]
    return [
        {"case": "库里按选的记：采购已付转账、销售未收；没选的那次没建出单", "saved": [buy["rows"], sell["rows"]],
         "ok": [(r["payment_status"], r["payment_method"]) for r in buy["rows"]] == [("paid", "transfer")] and [r["payment_status"] for r in sell["rows"]] == ["unpaid"]},
        {"case": "服务端也拒：没选付款、标着要选却没给付款方式的都不收", "saved": [buy["refused"], sell["refused"]],
         "ok": all(row and row != "accepted" for side in (buy, sell) for row in side["refused"]) and len(set(buy["refused"] + sell["refused"])) == 1},
        {"case": "选过的按这家记住，下一张自动带出", "saved": [buy["next"], sell["next"]],
         "ok": buy["next"] == {"is_paid": 1, "payment_method": "transfer"} and sell["next"] == {"is_paid": 0}},
        {"case": "有依据的照依据：票面写明转账 / 赊账；销售收据按现销，采购收据没写照样空着", "saved": given,
         "ok": given["purchase"][:2] == [{"is_paid": 1, "payment_method": "transfer"}, {"is_paid": 0}] and "payment_ask" in given["purchase"][2]
         and given["sales"] == [{"is_paid": 1, "payment_method": "transfer"}, {"is_paid": 0}, {"is_paid": 1, "payment_method": "cash"}]},
    ]
