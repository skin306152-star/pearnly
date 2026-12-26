"""流程用例：收款写账失败、确定没写进去 → 收款页点开这一笔有「重试」和「撤回」→ 点「重试」：原来那一笔回到「录入中」，不用重填
（12-26：系统先自己重试，仍不行才显示失败，用户用原按钮再交）。

- Express：收款员放行一笔，写账作业经电脑回执的同一个函数报三次普通失败转人工（共用写账队列 `cc_desktop.jobs`）；点「重试」后仍是同一件作业、
  载荷一字不变；库里再报写成，记成已写入 + RE 号，只有一件作业。
不连真 Express。MR.ERP 那一半（自动再试、重试）在 `tests/test_erp_mrerp_collection.py` 与实验栈注入脚本里核。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collection_lib import COLLECTOR, restore, seed  # noqa: E402
from erp_lib import JS  # noqa: E402

TITLE = "收款写账失败 → 收款页「重试」原来那一笔 → 写成"
REPORT = """
from pearnly_core.cc_desktop import jobs, products
def report(name, **values):
    # 电脑回执落库后交回产品的那一步（同 `jobs.acknowledge` 末尾）
    frappe.db.set_value(jobs.JOB, name, values, update_modified=False)
    products.job_changed(jobs.view(frappe.get_doc(jobs.JOB, name).as_dict()))
"""


def prepare(lab, manifest):
    params = {**seed(lab, manifest, uuid.uuid4().hex[:6]), "cases": []}
    try:
        made = lab.python(manifest["site"], f"""
from pearnly_erp_portal.collection import service
{REPORT.strip()}
frappe.set_user({COLLECTOR!r})
made = service.create_draft({params["company"]!r}, {params["customer"]!r}, [{{"docnum": {params["invoices"][0]!r}, "amount": "1000"}}],
                            cash="1000", source="web")
service.release(made["name"], made["version"], "web:flow")
job = frappe.db.get_value("ERP Collection", made["name"], "job")
report(job, status="manual", attempt=3, reason="[WRITE_FAILED] disk full")
frappe.db.commit()
print(json.dumps({{"name": made["name"], "job": job, "payload": frappe.db.get_value(jobs.JOB, job, "payload")}}))
""")
    except Exception:
        restore(lab, manifest, params)
        raise
    return {**params, **made}


def cleanup(lab, manifest, params):
    restore(lab, manifest, params)


def steps(params, camera_code=None):
    return [{"name": "失败那笔点重试", "shot": True, "file": "1-retry", "js": JS + f"""
const name={json.dumps(params["name"])};
const openOne=async(last)=>{{ frappe.set_route('pearnly-collections'); await sleep(500); await idle();
  frappe.set_route('pearnly-collections', name);
  const d=await until(()=>window.cur_dialog&&cur_dialog!==last&&cur_dialog.display&&cur_dialog.fields_dict.status&&cur_dialog, 20000);
  await idle(); return d; }};
const read=d=>({{status: String(d.get_value('status')||''), total: String(d.get_value('total')||''),
  buttons: [...d.$wrapper.find('.modal-footer button:visible, .modal-header button:visible')].map(b=>b.innerText.trim()).filter(Boolean)}});
const d=await openOne(null); if(!d) return {{error:'no dialog', msg: msg()}};
const before=read(d);
d.get_primary_btn().click();
const closed=await until(()=>!d.display, 15000); await idle(); await sleep(600);
const a=await openOne(d); if(!a) return {{before, closed: !!closed, error:'not reopened', msg: msg()}};
const after=read(a); a.hide();
return {{before, closed: !!closed, after, msg: msg()}};"""}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results), {})
    before, after = seen.get("before") or {}, seen.get("after") or {}
    return [
        {"case": "失败的一笔：有「重试」，旁边照旧有「撤回」", "seen": before or seen,
         "ok": before.get("status", "").startswith("失败") and {"重试", "撤回"} <= set(before.get("buttons") or [])},
        {"case": "点「重试」：弹窗收起，同一笔回到「录入中」，金额不变，不再有「重试」", "seen": seen,
         "ok": bool(seen.get("closed")) and after.get("status", "").startswith("录入中") and after.get("total") == before.get("total")
         and "重试" not in (after.get("buttons") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
{REPORT.strip()}
name = {params["name"]!r}
rows = frappe.get_all(jobs.JOB, filters={{"source_name": name}}, fields=["name", "status", "payload"])
report({params["job"]!r}, status="success", docnum="RE2699001", reason="")
frappe.db.commit()
print(json.dumps({{"jobs": [[r.name, r.status, r.payload == {params["payload"]!r}] for r in rows],
                  "record": frappe.db.get_value("ERP Collection", name, ["status", "docnum", "reason"])}}))
""")
    return [{"case": "库里：还是原来那一件写账作业、载荷一字不变；写成后已写入 + RE 号", "seen": got,
             "ok": got["jobs"] == [[params["job"], "queued", True]] and got["record"] == ["written", "RE2699001", ""]}]
