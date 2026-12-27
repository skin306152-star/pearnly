"""流程用例：ERP 版 CC 直写销售引导，物料已有、票面单位不是它的单位、又没有成本：题卡问单位与出库成本，各填一个数，写进载荷（12-22）。

同 `erp_cc_guide_sales`，只把账套资料换成「这件物料只有单位 กล、结存 0、没有标准成本、账套允许负库存」。点到这两题时选「要填数」的
那一项、填上，其余照推荐或第一项点。verify 另核：答案记下；排上的写账件那一行按填的换算换成账套单位（数量、单价一起换，行金额不变，12-26），带
``cost_choice`` / ``cost``。"""
from __future__ import annotations

import json

import erp_cc_guide_direct_lib as lib

TITLE = "ERP 版 CC 直写销售引导：已有物料的单位对不上、出库没有成本，题卡填换算与单位成本，载荷照填的写（12-22）"
FILL = {"factor": "6", "given": "7.5"}


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, "sales")
    try:
        more = lab.python(manifest["site"], f"""
import copy
from pearnly_erp_portal.express import facts
row = frappe.get_doc("ERP LINE Intake", {params['intake']!r})
product = frappe.get_doc("ERP Product", json.loads(row.line_choices)["lines"][0]["product"])
# 票面写了单位、又不是这件物料的单位（没写单位的行不问）
result, picked = json.loads(row.result), json.loads(row.line_choices)
for line in [*result["lines"], *picked["lines"]]:
    line["unit"] = "ชิ้น"
frappe.db.set_value("ERP LINE Intake", row.name, {{"result": json.dumps(result, ensure_ascii=False),
                                                 "line_choices": json.dumps(picked, ensure_ascii=False)}})
frappe.db.commit()
before = facts.load({params['book']!r})
data = copy.deepcopy(before)
item = {{"code": product.express_code, "name": product.product_name, "kind": "stock", "unit": "กล", "balance": "0", "std_cost": "0",
        "negallow": "Y", "prices": []}}
data["products"] = [p for p in data.get("products") or [] if p.get("code") != product.express_code] + [item]
data["units"] = [{{"code": "ชน", "name": "ชิ้น"}}, {{"code": "กล", "name": "กล่อง"}}]
data["settings"] = {{**(data.get("settings") or {{}}), "negallow": "Y", "negauth": "", "chkneglev": "0"}}
facts.save({params['book']!r}, data)
print(json.dumps({{"facts_before": None if {bool(params.get('seeded'))!r} else before, "code": product.express_code}}, ensure_ascii=False))
""")
    except Exception:
        lib.cleanup(lab, manifest, params)
        raise
    return {**params, "code": more["code"], "facts_before": params.get("facts_before") or more["facts_before"]}


# 选中「要填数」的选项才出那格数字：先选最后一项（换算「1 票面单位 = ? กล่อง」/ 填单位成本），出了数字格就填；没有数字格的题照推荐或第一项
ANSWER = """
await until(()=>card()&&(card().querySelector('[data-slot="cc-askq-option"]')||card().querySelector('[data-slot="cc-guide-review"]')),200);
await sleep(600); const asked=[];
for(let k=0;k<14;k++){const c=card(); const options=()=>[...(c?.querySelectorAll('[data-slot="cc-askq-option"]')||[])];
 if(!options().length) break; const title=c.querySelector('[data-slot="cc-askq-question"]')?.innerText.trim()||''; const text=c.innerText;
 const words=options().map(o=>o.innerText.trim().split('\\n')[0]); const row={title, words};
 const fill=words.findIndex(w=>/ = \\? กล่อง$/.test(w)||w==='填单位成本');
 const pick=fill>=0?fill:Math.max(0, options().findIndex(o=>o.querySelector('[data-slot="badge"]')));
 row.checked=options().some(o=>o.hasAttribute('data-checked')); row.badge=options().some(o=>o.querySelector('[data-slot="badge"]'));
 row.other=!!c.querySelector('[data-slot="cc-askq-other-option"]'); row.why=text;
 if(!options()[pick].hasAttribute('data-checked')) options()[pick].click(); await sleep(400);
 if(fill>=0){const next0=card().querySelector('[data-slot="cc-askq-next"]'); row.blocked=!next0||next0.disabled;
  const box=card().querySelector('[data-slot="cc-askq-entry"] input'); row.box=!!box;
  if(box){Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(box, words[fill]==='填单位成本'?GIVEN:FACTOR);
   box.dispatchEvent(new Event('input',{bubbles:true})); await sleep(300);
   await until(()=>{const n=card()?.querySelector('[data-slot="cc-askq-next"]'); return n&&!n.disabled},80);}}
 asked.push(row); const now=card(); if(!now||(now.querySelector('[data-slot="cc-askq-question"]')?.innerText.trim()||'')!==title) continue;
 const next=now.querySelector('[data-slot="cc-askq-next"]'); if(!next||next.disabled) return {asked, stuck: title};
 const before=now.innerText; next.click(); await until(()=>!card()||card().innerText!==before,80); await sleep(500);}
return {business: card()?.dataset.business||'', operator: !!card()?.querySelector('[data-slot="cc-guide-operator"]'), asked};"""


def steps(params, camera_code=None):
    found = lib.steps(params, camera_code)
    js = lib.operator_lib.JS + lib.operator_lib.HELP + ANSWER.replace("FACTOR", json.dumps(FILL["factor"])).replace("GIVEN", json.dumps(FILL["given"]))
    return [{**step, "js": js} if step["name"] == "题卡" else step for step in found]


def judge(params, results, camera_code=None):
    asked = next((r.get("value") or {} for r in results if r.get("step") == "题卡"), {}).get("asked") or []
    out = lib.judge(params, results, camera_code)
    told = next((word for row in asked for word in row.get("words") or [] if word.endswith(" = ? กล่อง")), "")
    unit = told.removeprefix("1 ").removesuffix(" = ? กล่อง")  # 票面单位：两个方向都写明谁等于几个谁（12-24 D-97）
    for word, options in ((told, ["กล่อง", f"1 กล่อง = ? {unit}", f"1 {unit} = ? กล่อง"]), ("填单位成本", ["不结转", "填单位成本"])):
        rows = [row for row in asked if word and word in (row.get("words") or [])]
        out.append({"case": f"出一次「{word}」那一题：选项只有这几个，不预选、不标推荐、没有「其他」；选了没填数不能往下", "seen": rows,
                    "ok": len(rows) == 1 and rows[0]["words"] == options and not rows[0]["checked"] and not rows[0]["badge"]
                    and not rows[0]["other"] and rows[0]["blocked"] and rows[0]["box"]})
    return out


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import time
from pearnly_core.express_rules.push import desktop_units
from pearnly_core.express_rules.push.common import PACK_LINES_VERSION
from pearnly_erp_portal.express import choices
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "sales_document")
job = None
for _ in range(45 if made else 0):   # 写账件由后台任务排上：等它
    job = frappe.db.get_value("ERP Sales Document", made, "ledger_job")
    if job:
        break
    frappe.db.rollback()
    time.sleep(1)
row = frappe.db.get_value("Pearnly CC Job", job, "*", as_dict=True) if job else {{}}
payload = json.loads((row or {{}}).get("payload") or "{{}}")
saved = frappe.get_all(choices.CHOICE, filters={{"company": {params['company']!r}, "kind": ["in", ["unit", "cost_basis"]],
                       "subject": ["like", "%" + {params['code']!r} + "%"]}}, fields=["kind", "subject", "value"], limit_page_length=20)
ticket = frappe.get_all("ERP Sales Document Line", filters={{"parent": made}}, fields=["qty", "line_total"], limit_page_length=1) if made else []
print(json.dumps({{"made": made, "job": job, "ticket": ticket, "items": payload.get("items"),
                  "handed": [desktop_units.for_desktop(payload, version).get("items") for version in (PACK_LINES_VERSION - 1, PACK_LINES_VERSION)], "version": payload.get("payload_version"), "saved": saved,
                  "reason": frappe.db.get_value("ERP Sales Document", made, "ledger_reason") if made else ""}}, default=str))
""")
    (line, new), qty = [(rows or [{}])[0] for rows in got.get("handed") or [[], []]], float((got.get("ticket") or [{}])[0].get("qty") or 0)
    saved = {row["kind"]: row for row in got.get("saved") or []}
    return [*lib.verify(lab, manifest, params, camera_code),
            {"case": "那一行照填的写，单位成本 7.5：交旧版电脑的按换算 6 换成账套单位的数量与单价、行金额不变、不带换算率；交新版的是票面数量带换算 6", "seen": got,
             "ok": (line.get("unit"), line.get("factor"), line.get("cost_choice"), line.get("cost")) == ("กล", None, "given", "7.5")
             and qty > 0 and float(line.get("qty") or 0) == qty * 6 and abs(float(line["qty"]) * float(line["unit_price"]) - float(line["amount"])) < 0.01
             and (new.get("factor"), float(new.get("qty") or 0), new.get("amount"), new.get("cost")) == ("6", qty, line["amount"], "7.5")
             and "base_unit" not in new and int(got.get("version") or 0) >= 21},
            {"case": "单位按物料记住；成本只记在这张收单记录上", "seen": saved,
             "ok": saved.get("unit", {}).get("value") == "factor:6" and saved.get("cost_basis", {}).get("value") == "given:7.5"
             and params["intake"] in saved.get("cost_basis", {}).get("subject", "")}]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.express import choices
if {params.get('code')!r}:
    frappe.db.delete(choices.CHOICE, {{"company": {params['company']!r}, "kind": ["in", ["unit", "cost_basis"]],
                                      "subject": ["like", "%" + {str(params.get('code') or '')!r} + "%"]}})
    frappe.db.commit()
print("{{}}")
""")
    lib.cleanup(lab, manifest, params)
