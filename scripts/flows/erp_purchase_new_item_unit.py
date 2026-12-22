"""流程用例：ERP 采购提交前，票面没写单位的新物料让人选一次单位（用户 12-22「让人选一次」）。

实验栈没有真电脑读账套：站点里临时放一份账套资料（`express.facts`，带单位表，同 `erp_express_walkin_choice`），格结束原样还原。
页面上走提交前那一步（`p.express_preflight`，采购 / 销售表单同一个）：一行新物料、没写单位 →
1. 弹窗里物料题后面紧跟单位题，物料没选「新建」时不显示；选「新建」→ 显示、必填、列整张单位表、不预选；选了保存 → 不再问；
verify：答案记在这家公司名下；同一份表单再判没有要问的，备出的载荷那一行带选的单位码。只用 new 数据集（接了 Express）。
"""
from __future__ import annotations

import json
import uuid

from cowork_intake_submit_service_new import DIALOG
from erp_lib import JS

TITLE = "ERP 采购提交前：没写单位的新物料，物料题与单位题一次问完，载荷带选的单位码（12-22）"
USER = "admin@erp.regression"


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    company = manifest["company"]
    lab.keep_fields(manifest["site"], "ERP Company", company, ["express_sync_state"])
    return lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import facts, push, target
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
company = {company!r}
companies.set_active_company(company)
key = target.pick(push._company(company), frappe.utils.nowdate())["book"]["key"]
path = facts._path(key)
backup = path + ".flow-{tag}"
if os.path.exists(path):
    os.replace(path, backup)
facts.save(key, {{"version": 2, "customers": [], "suppliers": [], "departments": [],
                 "units": [{{"code": "ชน", "name": "ชิ้น"}}, {{"code": "กล", "name": "กล่อง"}}],
                 "products": [{{"code": "OTHER-{tag}", "name": "สินค้าอื่น {tag}", "kind": "stock"}}],
                 "facts": {{"accounts": [{{"code": code, "name": code, "type": code[0]}} for code in (
                               "11-01-01-00", "11-02-01-00", "11-04-01-00", "41-01-00-00", "11-03-01-00", "21-04-01-00",
                               "51-03-00-00", "21-01-01-00", "11-06-01-00")],
                           "mapping": {{"revenue_acc": "41-01-00-00", "ar_acc": "11-03-01-00", "vat_output_acc": "21-04-01-00",
                                       "fallback_acc": "51-03-00-00", "ap_acc": "21-01-01-00", "vat_input_acc": "11-06-01-00"}},
                           "catalog": {{"isacc_candidates": [
                               {{"code": "DM", "desc": "วัตถุดิบ", "inv_acc": "11-04-01-00", "fit": True, "used_by": 1}}],
                                      "fingerprint": {{"stock_master_count": 1}}}}}}}})
frappe.db.commit()
payload = {{"company": company, "doc_date": frappe.utils.nowdate(), "has_vat": 1, "vat_rate": 7, "doc_kind": "tax_invoice",
           "supplier_name": "ผู้ขายใหม่ {tag}", "supplier_tax_id": "", "warehouse": {manifest["warehouses"][0]["name"]!r}, "update_stock": 1,
           "paid_amount": 107, "payment_method": "cash", "payment_date": frappe.utils.nowdate(), "bill_no": "NU-{tag}",
           "lines": [{{"item_type": "goods", "description": "ของใหม่ไม่มีหน่วย {tag}", "qty": 1, "unit": "", "unit_price": 100,
                      "vat_applicable": 1, "warehouse": {manifest["warehouses"][0]["name"]!r}}}]}}
print(json.dumps({{"company": company, "path": path, "backup": backup, "tag": "{tag}", "payload": payload}}, default=str))
""")


ASK = JS + DIALOG + """
await until(()=>frappe.pearnly?.express_preflight&&frappe.boot, 25000); await sleep(1000);
const out={express: !!frappe.boot.pearnly_express, rounds: []};
const done=frappe.pearnly.express_preflight('Purchase Document', PAYLOAD).then(ok=>{out.ok=ok;}, e=>{out.error=String(e);});
for(let round=0; round<5&&out.ok===undefined&&!out.error; round++){
  const dialog=await until(()=>(out.ok!==undefined||out.error)?'end':(cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog!==window.__last&&cur_dialog), 20000);
  if(!dialog||dialog==='end') break;
  window.__last=dialog; await sleep(500);
  const first=fields_of(dialog); const row={first};
  for(const f of first.filter(f=>/^pick_/.test(f.name||''))){
    if((f.options||[]).includes('กล')) continue;
    await dialog.set_value(f.name, (f.options||[]).includes('__new__')?'__new__':(f.value||(f.options||[]).filter(Boolean)[0]));
  }
  await sleep(700);
  const then=fields_of(dialog); const unit=then.find(f=>(f.options||[]).includes('กล'));
  if(unit){ row.unit=unit; row.required=!!dialog.fields_dict[unit.name].df.reqd; await dialog.set_value(unit.name,'กล'); await sleep(300); }
  out.rounds.push(row);
  dialog.get_primary_btn().click();
  await until(()=>!dialog.display, 20000);
}
await Promise.race([done, sleep(20000)]);
return out;"""


def steps(params, camera_code=None):
    return [{"name": "提交前判定", "shot": True, "file": "1-preflight", "js": ASK.replace("PAYLOAD", json.dumps(params["payload"], ensure_ascii=False))}]


def judge(params, results, camera_code=None):
    got = next((r.get("value") or {} for r in results if r.get("step") == "提交前判定"), {})
    rounds = got.get("rounds") or []
    asked = [row for row in rounds if row.get("unit")]
    first = next((f for f in (asked[0]["first"] if asked else []) if "กล" in (f.get("options") or [])), {})
    unit = asked[0]["unit"] if asked else {}
    return [
        {"case": "物料题与单位题在同一个弹窗里，物料没选「新建」时单位不显示", "seen": got,
         "ok": len(asked) == 1 and bool(first) and not first.get("shown")
         and any("__new__" in (f.get("options") or []) for f in asked[0]["first"])},
        {"case": "选「新建」后单位显示、必填、列整张单位表、不预选", "seen": unit,
         "ok": bool(unit.get("shown")) and bool(asked and asked[0].get("required")) and not unit.get("value")
         and [code for code in unit.get("options") or [] if code] == ["ชน", "กล"]},
        {"case": "选完保存：没有再要问的，放行提交", "seen": [got.get("ok"), got.get("error"), len(rounds)], "ok": got.get("ok") is True},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import choices, precheck, push
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({params["company"]!r})
payload = json.loads({json.dumps(params["payload"], ensure_ascii=False)!r})
found = precheck.collect_form(push.PURCHASE, payload, {params["company"]!r})
body = found["result"].get("payload") or {{}}
rows = frappe.get_all(choices.CHOICE, filters={{"company": {params["company"]!r}, "kind": "unit", "subject": ["like", "%" + {params["tag"]!r} + "%"]}},
                      fields=["value"], limit_page_length=5)
print(json.dumps({{"left": [i["kind"] for i in found["items"]], "hold": found["result"].get("hold"), "units": [r.value for r in rows],
                  "lines": [[i.get("name"), i.get("unit_code")] for i in body.get("items") or []], "version": body.get("payload_version")}}, default=str))
""")
    return [
        {"case": "单位记在这家公司名下", "saved": got["units"], "ok": got["units"] == ["กล"]},
        {"case": "再判没有要问的，载荷那一行带选的单位码", "saved": got,
         "ok": not got["left"] and [line[1] for line in got["lines"]] == ["กล"]},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
import os
from pearnly_erp_portal.express import choices
path, backup = {params.get("path")!r}, {params.get("backup")!r}
if path and os.path.exists(path):
    os.remove(path)
if backup and os.path.exists(backup):
    os.replace(backup, path)
frappe.db.delete(choices.CHOICE, {{"company": {params.get("company")!r}, "subject": ["like", "%" + {params.get("tag") or "-"!r} + "%"]}})
frappe.db.commit()
print("{{}}")
""")
