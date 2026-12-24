"""流程用例：Cowork 录入复核页写着这张票会怎么写进 Express（12-24）：推往 Express、没有要选的票，「Express」一节里科目等各一格只读，人已经选过的付款方式不重复；
改了票面还没存就收起来，存了重新取。造数同 CC 采购引导（`cowork_cc_guide_docs_lib.py`，T.8），付款方式先在票上写明现金，就没有要选的了。"""
from __future__ import annotations

import json

import cowork_cc_guide_docs_lib as lib

TITLE = "Cowork 录入复核：没有要选的票写着会记哪个科目，改了收起来，存了再出"
IDLE = ("const idle=async()=>{let q=0;for(let k=0;k<80&&q<2;k++){await new Promise(r=>setTimeout(r,250));q=($.active===0)?q+1:0;}};"
        "const box=n=>[...document.querySelectorAll(`.frappe-control[data-fieldname=\"${n}\"]`)].filter(e=>e.getClientRects().length).pop();"
        "const seen=()=>({title: [...document.querySelectorAll('.section-head')].some(e=>e.getClientRects().length&&e.innerText.trim()==='Express'), payment: box('effect_payment')?.innerText||'', account: box('effect_account')?.innerText||'',"
        " accountEditable: !!box('effect_account')?.querySelector('input:not([disabled]),textarea:not([disabled])')?.getClientRects().length});"
        "const until=async f=>{for(let k=0;k<60&&!f();k++) await new Promise(r=>setTimeout(r,250)); await idle();};")


def prepare(lab, manifest):
    params = lib.prepare(lab, manifest, "purchase")
    try:
        lab.python(manifest["site"], f"""
doc = frappe.get_doc("Cowork OCR History", {params['doc']!r})
pages = json.loads(doc.pages)
pages[0]["fields"]["posting_payment_manual"] = "cash"
frappe.db.set_value("Cowork OCR History", doc.name, "pages", json.dumps(pages, ensure_ascii=False))
frappe.db.commit()
print("{{}}")
""")
    except Exception:
        lib.cleanup(lab, manifest, params)
        raise
    return {**params, "record": params["doc"]}


def steps(params, camera_code=None):
    return [
        {"name": "打开", "shot": True, "full": True, "file": "written", "js": IDLE + "await until(()=>box('effect_account')); return seen();"},
        {"name": "改了没存", "js": IDLE +
         "const input=box('party_branch')?.querySelector('input,textarea'); if(!input) return {error:'no branch input'};"
         "input.value='00003'; input.dispatchEvent(new Event('input',{bubbles:true})); input.dispatchEvent(new Event('change',{bubbles:true}));"
         "await until(()=>!box('effect_account')); return seen();"},
        {"name": "存了", "js": IDLE +
         "const b=[...document.querySelectorAll('.page-head .btn-secondary, .page-head .secondary-action')].find(e=>e.offsetParent);"
         "if(!b) return {error:'no save button'}; b.click(); await until(()=>box('effect_account')); return seen();"},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): (r.get("value") or {}) for r in results}
    said = lambda page: not page.get("payment") and "5300" in page.get("account", "") and page.get("title")  # noqa: E731
    first, edited, saved = (by.get(name) or {} for name in ("打开", "改了没存", "存了"))
    return [
        {"case": "打开就写着：「Express」一节里科目 5300、只读；票上已选现金，不再写一遍付款方式", "seen": first, "ok": said(first) and first.get("accountEditable") is False},
        {"case": "改了票面还没存：收起来，不显示旧的写法", "seen": edited, "ok": not edited.get("error") and not edited.get("account")},
        {"case": "存了重新取，又写着", "seen": saved, "ok": said(saved)},
    ]


def verify(lab, manifest, params, camera_code=None):
    now = lab.python(manifest["site"], f"""
fields = json.loads(frappe.db.get_value("Cowork OCR History", {params['doc']!r}, "pages"))[0]["fields"]
print(json.dumps({{key: value for key, value in fields.items() if key.endswith("_branch") or key.startswith("effect")}}))
""")
    return [{"case": "存下的只有改过的分店，会怎么写的那几格不进票面", "seen": now, "ok": now == {"seller_branch": "00003"}}]


cleanup = lib.cleanup
