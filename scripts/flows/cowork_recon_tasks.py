"""流程用例：Cowork 对账中心任务列表（银行对账）—— 打开即列出这个站点的对账任务，读接口不建、不改任何东西
（起因：10-29 GET 接口里顺手建站点归属被回滚，`recon_center.api.tasks` 改成只读）。

每套数据：打开银行对账页，列表要与库里一致（新开户没有任务出空态和「新建」，有任务时行数与计数对得上），
页面请求过 `recon_center.api.tasks`；库里站点归属与对账任务都不多不少。
默认只看自己的（用户 12-15）：同事建的不在列表里、结果和导出都拿不到；勾了「看全部记录」的人（`cowork.recon.tasks-all`，
`cowork_recon_tasks_all.py`）列表里有同事的、结果拿得到。
「进行中」入口与本人进行中的对账一致：没有就看不到（电脑页头、手机「…」菜单里都没有），有就只有一个、带件数
（11-08：手机宽度框架为页头按钮另加的菜单项原来一直挂着「进行中」）。
"""
from __future__ import annotations

import json

from cowork_recon_run import RUNNING_ENTRIES
from desk_list import IDLE, READ_LIST, list_matches, requests

TITLE = "Cowork 对账中心：任务列表照库里列出、读接口不写库"
API = "pearnly_cowork.recon_center.api.tasks"
# 同事那份的标题在不在列表里，直接取它的结果、导出它回什么状态（在页面里发请求，走这个账号自己的会话）
COLLEAGUE = """
const colleague=%s; const texts=shown.map(e=>e.innerText);
const ask=async(method,body)=>(await fetch('/api/method/'+method,{method:body?'POST':'GET',headers:{'X-Frappe-CSRF-Token':frappe.csrf_token,
  'Content-Type':'application/json',Accept:'application/json'},...(body?{body:JSON.stringify(body)}:{})})).status;
const others={}; for(const [kind,rows] of Object.entries(colleague)) for(const row of rows) others[kind]={
  listed: kind==='bank'?texts.some(x=>x.includes(row.title)):null,
  result: await ask('pearnly_cowork.recon_center.sheets.load?kind='+kind+'&task_id='+encodeURIComponent(row.name)),
  export: await ask('pearnly_cowork.reconciliation.'+kind+'_recon_api.export',{task_id:row.name})};
"""


def prepare(lab, manifest):
    return {"kind": "bank", "total": manifest["recon_tasks"]["bank"], "stored": manifest["recon_all"]["bank"],
            "colleague": manifest["recon_colleague"], "dataset": manifest["dataset"], "workspaces": manifest["workspaces"],
            "workspace": manifest["workspace"]}


def steps(params, camera_code=None):
    return [{"name": "任务列表", "js": IDLE + RUNNING_ENTRIES + "await idle();" + READ_LIST + requests(API)
             + "await new Promise(r=>setTimeout(r,1500)); await idle();"
             "const t=await frappe.pearnly.texts('cowork.recon.');"
             "const active=((await frappe.call({method:'pearnly_cowork.recon_center.api.active', args:{kind:'bank'}})).message||[]).length;"
             "const entries=await running_entries(t('cowork.recon.running'));"
             + COLLEAGUE % json.dumps(params["colleague"], ensure_ascii=False) +
             "return {...list, others, calls, active, entries, label: active?t('cowork.recon.runningCount', active):''};"}]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") for r in results if r.get("step") == "任务列表"), None) or {}
    return [{"case": "list matches the stored tasks", "seen": seen, "expect": params["total"],
             "ok": list_matches(seen, params["total"])},
            {"case": "the page asked the task list", "seen": seen.get("calls"), "ok": bool(seen.get("calls"))},
            {"case": "the running entry matches the reconciliations still running", "seen": {k: seen.get(k) for k in ("active", "entries", "label")},
             "ok": seen.get("entries") == ([seen["label"]] if seen.get("active") else [])}] + judge_others(params, seen, visible=False)


def judge_others(params, seen, visible):
    """同事建的：``visible`` 为假——不在列表、结果与导出都按没有权限拒（403）；为真——在列表、两样都拿得到。新开户没有同事的不判；
    老站点两类都得有同事的一份，缺了判红（不然少判一项也算过）。"""
    others = seen.get("others") or {}
    status = 200 if visible else 403
    return [{"case": f"a colleague's {kind} reconciliation is {'open to' if visible else 'closed to'} this account", "seen": others.get(kind),
             "ok": bool(rows) and bool(others.get(kind)) and others[kind].get("result") == status and others[kind].get("export") == status
             and (kind != "bank" or others[kind].get("listed") is visible)}
            for kind, rows in params["colleague"].items() if rows or params["dataset"] == "old"]


def verify(lab, manifest, params, camera_code=None):
    now = lab.python(manifest["site"], f"""
print(json.dumps({{"workspaces": frappe.db.count("Cowork Workspace"),
                   "tasks": frappe.db.count("Cowork Bank Reconciliation", {{"workspace": {params['workspace']!r}}})}}))
""")
    return [{"case": "no workspace created", "saved": now["workspaces"], "ok": now["workspaces"] == params["workspaces"]},
            {"case": "tasks unchanged", "saved": now["tasks"], "ok": now["tasks"] == params["stored"]}]
