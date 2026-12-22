"""流程用例：Cowork 版 CC 引导卡，识别误判成借项通知单的票：复核卡上多一格「单据类型」，这一张不写；改成税务发票，同一张卡接着问该问的题、
再到复核（用户 12-22「误判成借项单，都能改」）。

造数据同 `cowork_cc_guide_docs_lib`，只是这张票识别成借项通知单（``doc_kind``，票种码仍是完整税票）。之后全在页面上点：
1. 打开对话：没有题，直接是复核卡，单据类型显示「借项通知单」、标着，「立即录入」不能点，卡上写着原因；
2. 单据类型选「税务发票」：同一张卡出付款方式那一题；
3. 答完：复核卡里是这张票，单据类型是税务发票、不再标，「立即录入」能点。
库里：人定的类型存住；没有推送记录。不连 Express、不调模型。
"""
from __future__ import annotations

import json
from unittest import mock

import cowork_cc_guide_docs_lib as lib
from cc_lib import JS

TITLE = "Cowork 版 CC 引导：误判成借项通知单的票在复核卡上改单据类型，同一张卡接着出题、再到复核（12-22）"
BUSINESS = "purchase"
EXTRA = """
_plain = guided_doc
def guided_doc(business, number, **_more):
    name = _plain(business, number)
    pages = json.loads(frappe.db.get_value("Cowork OCR History", name, "pages"))
    pages[0]["fields"]["doc_kind"] = "debit_note"
    frappe.db.set_value("Cowork OCR History", name, "pages", json.dumps(pages))
    frappe.db.commit()
    return name
"""


def prepare(lab, manifest):
    with mock.patch.object(lib, "_seed_code", lambda seed=lib._seed_code: seed() + EXTRA):
        return lib.prepare(lab, manifest, BUSINESS)


HELP = lib.HELP + (
    "const cell=()=>card()?.querySelector('select[data-field=\"doc_type\"]'); "
    "const look=()=>{const r=card()?.querySelector('[data-slot=\"cc-guide-review\"]'); const b=card()?.querySelector('[data-slot=\"cc-guide-confirm\"]'); "
    " return {review: !!r, type: cell()?.value||'', marked: cell()?.getAttribute('aria-invalid')||'', text: card()?.innerText||'', enabled: !!b&&!b.disabled};}; "
)


def steps(params, camera_code=None):
    head = JS + HELP
    return [
        {"name": "打开对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({json.dumps(params['session'])})),0); return true;"},
        {"name": "复核卡", "shot": True, "file": "1-debit", "js": head + "await until(()=>cell(),160); await sleep(900); return look();"},
        {"name": "改成税务发票", "shot": True, "file": "2-question", "js": head +
         "const s=cell(); if(!s) return {error:'no type cell'}; const set=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set; "
         "set.call(s,'tax_invoice'); s.dispatchEvent(new Event('change',{bubbles:true})); "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-askq-option\"]'),160); await sleep(800); "
         "return {title: card()?.querySelector('[data-slot=\"cc-askq-question\"]')?.innerText||''};"},
        {"name": "作答到复核", "shot": True, "file": "3-review", "js": head +
         "for(let k=0;k<8;k++){const o=card()?.querySelector('[data-slot=\"cc-askq-option\"]'); if(!o) break; if(!o.hasAttribute('data-checked')) o.click(); await sleep(400); "
         " const before=card().innerText; card().querySelector('[data-slot=\"cc-askq-next\"]')?.click(); await until(()=>card()?.innerText!==before,80); await sleep(700);} "
         "await until(()=>card()?.querySelector('[data-slot=\"cc-guide-review\"]'),160); await sleep(800); "
         "if(!cell()){card()?.querySelector('[data-slot=\"cc-guide-doc-head\"]')?.click(); await sleep(500);} return look();"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, asked, done = (by.get(k) or {} for k in ("复核卡", "改成税务发票", "作答到复核"))
    return [
        {"case": "误判成借项的票：直接是复核卡，单据类型显示借项通知单并标着，写着原因，「立即录入」不能点", "seen": {"started": params.get("started"), **first},
         "ok": bool(first.get("review")) and first.get("type") == "debit_note" and first.get("marked") == "true"
         and "借项通知单" in first.get("text", "") and "Express" in first.get("text", "") and not first.get("enabled")},
        {"case": "改成税务发票：同一张卡接着问付款方式", "seen": asked, "ok": "付款" in asked.get("title", "")},
        {"case": "答完到复核：类型是税务发票、不再标，「立即录入」能点", "seen": done,
         "ok": bool(done.get("review")) and done.get("type") == "tax_invoice" and not done.get("marked") and bool(done.get("enabled"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
fields = json.loads(frappe.db.get_value("Cowork OCR History", {params['doc']!r}, "pages"))[0]["fields"]
print(json.dumps({{"manual": fields.get("document_type_manual"), "type": fields.get("document_type"),
                  "records": frappe.db.count("Cowork Push Record", {{"history": {params['doc']!r}}})}}, default=str))
""")
    return [{"case": "人定的类型存住，还没往账本写", "seen": out,
             "ok": out == {"manual": "tax_invoice", "type": "tax_invoice", "records": 0}}]


def cleanup(lab, manifest, params):
    lib.cleanup(lab, manifest, params)
