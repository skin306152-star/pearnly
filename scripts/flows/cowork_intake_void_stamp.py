"""流程用例：盖作废章的票在 Cowork 录入编辑页照常复核、提交（12-15 用户：「看到作废章的正常录……不希望增加什么文案提示」；
交接欠的「作废章 E1 / E2：网页打开复核」）。作废标记（识别给的 ``marked_cancelled``）只让无人值守的自动推送停下，人打开票照常改、照常推。

造数据沿用 `cowork_operator_lib`（换成本流程自己的连接名、账套键与公司税号）：一张识别好的进项票，页字段带 ``marked_cancelled: true``
（同 Claude 路线认出作废章时存档的样子，`ocr/pages.py`）。
1. 打开这张票：编辑页没有任何作废相关的字样（不加提示）；
2. 改「备注」一格，点页头「提交」。
verify：备注改成了填的值；作废标记原样留在存档里（只写回改过的格子，`intake-upload.js collect_into`）；推出去了一条推送记录
（人手提交不因作废标记拦）。实验室没有能写这份账套的 CC 桌面版：记录停在「已准备 / 没有能写的电脑」（同 `cowork.intake.submit`）。
不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页：盖作废章的票照常打开、改一格、提交推出去，页面不加作废字样，作废标记原样留着"
MY_LABEL = "Flow intake void stamp"
MY_TAX = "0994000777059"
NOTE = "flow void stamp note"
WORDS = ["作废", "ยกเลิก", "Cancelled", "VOID", "marked_cancelled"]


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWVS").replace("flowop", "flowvs")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    out = lab.python(manifest["site"], _mine(CLEANUP + BASE) + f"""
name = recognized("FLOW-VS-{tag}")
_pages = json.loads(frappe.db.get_value("Cowork OCR History", name, "pages") or "[]")
_pages[0]["fields"]["marked_cancelled"] = True
frappe.db.set_value("Cowork OCR History", name, "pages", json.dumps(_pages), update_modified=False)
frappe.db.commit()
print(json.dumps({{"record": name, "connection": conn["name"]}}))
""")
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


def steps(params, camera_code=None):
    record = js_value(params["record"])
    return [
        {"name": "打开", "shot": True, "file": "1-open", "js": JS + ACTION + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(1200);
const body=(frappe.container.page&&frappe.container.page.innerText)||'';
return {{words: {json.dumps(WORDS)}.filter(w=>body.includes(w)), notes: !!document.querySelector('[data-fieldname="notes"] textarea')}};"""},
        {"name": "改备注并提交", "js": JS + ACTION + f"""
const box=[...document.querySelectorAll('[data-fieldname="notes"] textarea')].find(e=>e.offsetParent);
if(!box) return {{error: 'no notes field'}};
$(box).val({json.dumps(NOTE)}).trigger('input').trigger('change'); await sleep(800);
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button'}};
await sleep(800); await until(()=>!document.querySelector('.freeze-message-container'), 30000); await idle(); await sleep(800);
const dialog=cur_dialog&&cur_dialog.display?(cur_dialog.title||'dialog'):'';
const detail=await call('pearnly_cowork.history.api.detail', {{name: {record}}}, 'GET');
return {{via, dialog, push: detail&&{{status: detail.last_push_status, reason: detail.last_push_reason}}}};"""},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    opened, sent = by.get("打开") or {}, by.get("改备注并提交") or {}
    return [
        {"case": "编辑页照常打开，没有任何作废相关的字样", "seen": opened, "ok": opened.get("notes") is True and opened.get("words") == []},
        {"case": "改备注后点「提交」：没有弹窗拦，推出去了（票上有这次推送的结果）", "seen": sent,
         "ok": bool(sent.get("via")) and not sent.get("dialog") and bool((sent.get("push") or {}).get("reason")
                                                                        or (sent.get("push") or {}).get("status"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
pages = json.loads(frappe.db.get_value("Cowork OCR History", {params['record']!r}, "pages") or "[]")
fields = (pages[0] if pages else {{}}).get("fields") or {{}}
rows = frappe.get_all("Cowork Push Record", filters={{"history": {params['record']!r}}}, fields=["name", "status", "reason"])
print(json.dumps({{"marked": fields.get("marked_cancelled"), "notes": fields.get("notes"), "rows": rows}}, default=str))
""")
    return [
        {"case": "作废标记原样留在存档里", "saved": got.get("marked"), "ok": got.get("marked") is True},
        {"case": "改的备注写回了", "saved": got.get("notes"), "ok": got.get("notes") == NOTE},
        {"case": "人手提交不因作废标记拦：有一条推送记录", "saved": got.get("rows"), "ok": len(got.get("rows") or []) == 1},
    ]
