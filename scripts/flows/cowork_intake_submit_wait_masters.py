"""流程用例：Cowork 录入编辑页「提交」，推向一份还没读过主档的账套（新接的账套，12-15 主会话第 4 条：网页要人再点一次推送，
这次不改行为，但要确认重试闭环）。

造数据同 `cowork_intake_submit`（换成本流程自己的连接名、账套键与公司税号），把这份账套的账套资料删掉（同电脑还没读过）：
1. 页头「提交」：对方资料从没读到（同税号几个档要靠它判）→ 在读时页面原地等（每 3 秒、最多 45 秒，`targets.express_choices_ready`），
   实验室没有在线电脑是「离线」→ 原生提示说明，这一下不建推送记录；提交后页面照旧回到列表；
2. 约 40 秒后由跑流程这边把这份账套的客户 / 供应商记回去（同电脑按账套读回那一处 `pool.put_facts`）；
3. 从列表再打开这张票，不改任何一格，点同一个「提交」：这次推出去。
库里：这张票只有一条推送记录（第一下没有留下半条、第二下不重复）；票面内容与第一次提交前相同（不用重填）。
实验室没有能写这份账套的 CC 桌面版：推送记录停在「已准备」（同 `cowork.intake.submit`）。不连 Express、不发 LINE、不调模型。
"""
from __future__ import annotations

import json
import sys
import threading
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_operator_lib import BASE, CLEANUP, LABEL, TAX  # noqa: E402
from desk_list import ACTION  # noqa: E402
from erp_lib import JS, js_value  # noqa: E402

TITLE = "Cowork 录入编辑页「提交」：账套主档没读过时先说明、不建记录；读回后同一按钮再点推出去，只有一条记录、不用重填"
MY_LABEL = "Flow intake submit wait masters"
MY_TAX = "0994000777038"
BACK_AFTER = 40  # 秒：prepare 之后多久把对方资料记回去（第一下提交在页面打开约 10 秒内完成）


def _mine(snippet: str) -> str:
    return (snippet.replace(LABEL, MY_LABEL).replace("FLOWOP", "FLOWIW").replace("flowop", "flowiw")
            .replace(TAX, MY_TAX))


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6].upper()
    site = manifest["site"]
    out = lab.python(site, _mine(CLEANUP + BASE) + f"""
frappe.db.delete(pool.FACTS, {{"name": pool.facts_name(conn["name"], "flowiw")}})  # 新接的账套：电脑还没读过
frappe.db.commit()
name = recognized("FLOW-IW-{tag}")
doc = frappe.db.get_value("Cowork OCR History", name, ["record_version", "pages"], as_dict=True)
print(json.dumps({{"record": name, "connection": conn["name"], "invoice": "FLOW-IW-{tag}", "version": doc.record_version,
                  "pages": doc.pages}}))
""")

    def back():
        lab.python(site, f"""
from pearnly_cowork.connections import pool
pool.put_facts(frappe.get_doc("Cowork ERP Connection", {out['connection']!r}), "flowiw",
               {{"reported_customers": [], "reported_suppliers": []}}, device="lab", routine=False, now=frappe.utils.now_datetime())
frappe.db.commit()
print("{{}}")
""")

    timer = threading.Timer(BACK_AFTER, back)
    timer.daemon = True
    timer.start()
    return {**out, "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], _mine(CLEANUP) + "\nprint(json.dumps(cleanup()))")


def _submit(record):
    return f"""
const via=await action(__('Submit')); if(!via) return {{error:'no Submit button', head: all('.page-head button').map(b=>b.innerText.trim())}};
await sleep(800); await until(()=>!document.querySelector('.freeze-message-container'), 30000); await idle(); await sleep(800);
const said=(document.querySelector('.modal.show .msgprint')||{{}}).innerText||'';
frappe.msg_dialog?.hide?.(); await sleep(300);
const detail=await call('pearnly_cowork.history.api.detail', {{name: {record}}}, 'GET');
return {{via, said: said.trim(), push: detail&&{{status: detail.last_push_status, reason: detail.last_push_reason,
  record: detail.last_push_record||''}}, route: frappe.get_route()}};"""


def steps(params, camera_code=None):
    record = js_value(params["record"])
    return [
        {"name": "第一下提交", "shot": True, "file": "1-first", "js": JS + ACTION + f"""
frappe.pearnly.intake_choice=null;
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
""" + _submit(record)},
        {"name": "读回后同一按钮再点", "shot": True, "file": "2-again", "js": JS + ACTION + f"""
await sleep({(BACK_AFTER + 8) * 1000}); // 等跑流程这边把对方资料记回去
// 提交后页面照旧回到列表（`intake-upload.js` 的 ``go()``）：从列表再打开这张票，不改任何一格，点同一个「提交」
frappe.set_route('pearnly-intake', 'new', {record});
await until(()=>frappe.get_route()[2]==={record}&&all('.page-head .primary-action, .page-head .btn-primary')[0], 25000); await idle(); await sleep(800);
""" + _submit(record)},
    ]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    first, again = by.get("第一下提交") or {}, by.get("读回后同一按钮再点") or {}
    return [
        {"case": "第一下：原生提示说明在读 / 离线，没有推出去", "seen": first,
         "ok": bool(first.get("via")) and bool(first.get("said")) and not (first.get("push") or {}).get("reason")},
        # 实验室没有能写这份账套的 CC 桌面版：推出去后停在「没有能写的电脑」（同 `cowork.intake.submit`），推送记录在 verify 里核
        {"case": "读回后同一个「提交」再点：推出去了（票上有这次推送的结果）", "seen": again,
         "ok": bool(again.get("via")) and bool((again.get("push") or {}).get("reason") or (again.get("push") or {}).get("status"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
rows = frappe.get_all("Cowork Push Record", filters={{"history": {params['record']!r}}}, fields=["name", "status"])
doc = frappe.db.get_value("Cowork OCR History", {params['record']!r}, ["pages"], as_dict=True) or {{}}
print(json.dumps({{"rows": rows, "same_pages": doc.get("pages") == {params['pages']!r}}}, default=str))
""")
    return [
        {"case": "这张票只有一条推送记录（第一下没留半条，第二下不重复）", "saved": got["rows"], "ok": len(got["rows"]) == 1},
        {"case": "票面内容与第一次提交前相同（不用重填）", "saved": got["same_pages"], "ok": got["same_pages"] is True},
    ]
