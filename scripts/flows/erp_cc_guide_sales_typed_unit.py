"""流程用例：ERP 版 CC 直写销售引导，单位题的换算率像人那样一位一位打（D-97 真机，12-24）：24 โหล、账套单位 กล่อง，选「1 กล่อง = ? โหล」打 12。

真机上打到「1」卡片就去重判、把数字格禁用，「2」打不进去：换算存成 1，写账前又按 Express 的单位问第二遍，两次答得不一样，
ERP 库存与账套数量对不上。这条按真键盘的规矩打：格子禁用或失了焦点时那一位就丢；第一种节奏快打，第二种每位之间停过防抖，在重判途中接着打。
做法同 `erp_cc_guide_sales_known_unit`（数据、清理用它的）。"""
from __future__ import annotations

import json

import erp_cc_guide_sales_known_unit as known

lib = known.lib
base = known.base
TITLE = "ERP 版 CC 直写销售引导：换算率逐位打 12，一位不丢，同一件物料只问一次，ERP 库存与写账件同是 2 箱（12-24 D-97）"
TYPED, QTY, PRICE = "12", 24, 10
TOLD = f"1 กล่อง = ? {known.TICKET}"


def prepare(lab, manifest):
    params = known.prepare(lab, manifest)
    try:
        lab.python(manifest["site"], f"""
row = frappe.get_doc("ERP LINE Intake", {params['intake']!r})
result, picked = json.loads(row.result), json.loads(row.line_choices)
for line in result["lines"]:
    line.update(qty={QTY}, unit_price={PRICE})
    line.pop("amount", None)
for line in picked["lines"]:
    line.update({{key: value for key, value in (("qty", {QTY}), ("unit_price", {PRICE})) if key in line}})
rate = float(result["lines"][0].get("vat_rate") or 0)
result["printed"] = {{"total": round({QTY * PRICE} * len(result["lines"]) * (100 + rate) / 100, 2)}}
frappe.db.set_value("ERP LINE Intake", row.name, {{"result": json.dumps(result, ensure_ascii=False),
                                                 "line_choices": json.dumps(picked, ensure_ascii=False)}})
frappe.db.commit()
print("{{}}")
""")
    except Exception:
        known.cleanup(lab, manifest, params)
        raise
    return params


# 一位一位打：格子不在、禁用、焦点不在它上面，这一位就丢了（真键盘就是这样）。GAPS：每位打完停多久
TYPE = """row.typed=[];
  for(const gap of [120, 900]){const at=()=>card()?.querySelector('[data-slot="cc-askq-entry"] input');
   const put=v=>{Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(at(), v); at().dispatchEvent(new Event('input',{bubbles:true}));};
   await until(()=>at()&&!at().disabled,80); at().focus(); put(''); await sleep(100); let lost=0;
   for(const ch of TYPED){const el=at(); if(!el||el.disabled||document.activeElement!==el) lost++; else put(el.value+ch); await sleep(gap);}
   row.typed.push({gap, lost, value: at()?.value||''});}
  await until(()=>{const n=card()?.querySelector('[data-slot="cc-askq-next"]'); return n&&!n.disabled;},120);"""


def steps(params, camera_code=None, told=TOLD):
    start = "Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(box, words[fill]==='填单位成本'?GIVEN:FACTOR);\n   box.dispatchEvent(new Event('input',{bubbles:true})); await sleep(300);"
    pick = "words.findIndex(w=>/ = \\? กล่อง$/.test(w)||w==='填单位成本')"
    answer = base.ANSWER
    for old, new in ((start, "if(words[fill]!=='填单位成本'){" + TYPE.replace("TYPED", json.dumps(TYPED)) + "} else {" + start + "}"),
                     ("asked.push(row);", "row.picked=words[pick]; asked.push(row);"),
                     (pick, f"words.findIndex(w=>w==={json.dumps(told, ensure_ascii=False)}||w==='填单位成本')")):
        if answer.count(old) != 1:
            raise AssertionError("题卡点法改了，这条的打字片段要跟着改")
        answer = answer.replace(old, new)
    js = lib.operator_lib.JS + lib.operator_lib.HELP + answer.replace("GIVEN", json.dumps(base.FILL["given"])).replace("FACTOR", "''")
    return [{**step, "js": js} if step["name"] == "题卡" else step for step in lib.steps(params, camera_code)]


def once(results, told=TOLD) -> list:
    asked = next((r.get("value") or {} for r in results if r.get("step") == "题卡"), {}).get("asked") or []
    rows = [row for row in asked if any(" = ? " in word for word in row.get("words") or [])]
    return [{"case": "同一张票同一件物料的换算只问一次", "seen": rows, "ok": len(rows) == 1 and told in rows[0]["words"]},
            {"case": "逐位打 12（快打、每位之间停过重判）都一位不丢", "seen": rows[0].get("typed") if rows else None,
             "ok": bool(rows) and [(t["lost"], t["value"]) for t in rows[0].get("typed") or []] == [(0, TYPED)] * 2}]


def judge(params, results, camera_code=None):
    return [*lib.judge(params, results, camera_code), *once(results)]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
import time
made = frappe.db.get_value("ERP LINE Intake", {params['intake']!r}, "sales_document")
job = None
for _ in range(45 if made else 0):   # 写账件由后台任务排上：等它
    job = frappe.db.get_value("ERP Sales Document", made, "ledger_job")
    if job:
        break
    frappe.db.rollback()
    time.sleep(1)
payload = json.loads(frappe.db.get_value("Pearnly CC Job", job, "payload") or "{{}}") if job else {{}}
moved = frappe.get_all("ERP Stock Movement", filters={{"ref_id": made, "product": {params['product']!r}}}, fields=["qty", "factor", "qty_base"], limit_page_length=5) if made else []
line = frappe.get_all("ERP Sales Document Line", filters={{"parent": made}}, fields=["unit", "qty"], limit_page_length=1) if made else []
print(json.dumps({{"made": made, "items": payload.get("items"), "moved": [float(m.qty_base) for m in moved], "line": line,
                  "reason": frappe.db.get_value("ERP Sales Document", made, "ledger_reason") if made else ""}}, default=str))
""")
    item, line = (got.get("items") or [{}])[0], (got.get("line") or [{}])[0]
    return [*lib.verify(lab, manifest, params, camera_code),
            {"case": "单据行 24 โหล，ERP 库存与写账件同是 2 กล่อง、单价 120、金额 240", "seen": got,
             "ok": (line.get("unit"), float(line.get("qty") or 0)) == (known.TICKET, QTY) and got.get("moved") == [-2.0]
             and (item.get("unit"), item.get("factor"), float(item.get("qty") or 0), float(item.get("unit_price") or 0), float(item.get("amount") or 0))
             == ("กล่อง", None, 2.0, 120.0, 240.0)}]


cleanup = known.cleanup
