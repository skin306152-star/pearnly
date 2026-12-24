"""流程用例：代录对话交过单以后「处理月份」不能再改（12-23 夜班真机：录完的旧代录对话里换月份，回「请求无效」）。

代录对话的月份就是代录任务的月份，只在还没交单时能改（``express_operator.tasks.update``，交单后服务端拒绝）。ERP 与 Cowork 同一份
页面、同一份服务端，两个产品各登记一条，共用本文件：

- 录完的代录对话：电脑输入框下巴的月份胶囊、手机「…」里的「处理月份」写着这个月、点不了；
- 还没交单的代录对话：照旧能改，改完库里会话与任务都是新月份。

真页面；两段代录会话按产品自己的函数建，录完那段的任务直接标成录完（真实是 CC 桌面版录完回执）。
"""
from __future__ import annotations

import json

from cc_lib import JS
from cowork_operator_lib import BASE, CLEANUP

TITLE = "代录交过单的对话不能再改处理月份，没交单的照旧能改"


def prepare(lab, manifest):
    site = manifest["site"]
    cowork = manifest.get("product") == "cowork"
    user = "admin@cowork.regression" if cowork else "admin@erp.regression"
    # Cowork 的实验站点没有公司：借代录流程的共用造数据建一家（连本地 Express 的）
    made = CLEANUP + BASE + 'mine = company["id"]\n' if cowork else f"mine = {manifest.get('company')!r}\n"
    out = lab.python(site, made + f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.db.set_value("User", {user!r}, "language", "zh")
frappe.set_user({user!r})
period = frappe.utils.today()[:7]
earlier = str(frappe.utils.add_months(period + "-01", -1))[:7]
done = sessions.create(project=mine, period=period, mode="operator")
fresh = sessions.create(project=mine, period=period, mode="operator")
now = frappe.utils.now_datetime().replace(microsecond=0)
frappe.db.commit()
task = frappe.get_doc(tasks.DOCTYPE, done["task"], for_update=True)
task.status, task.started_at, task.finished_at = "finished", now, now
task.append("documents", {{"doc_id": "P:FLOW-MONTH", "ref": "FLOW-MONTH", "party": "Flow seller", "doc_group": "purchase",
                           "state": "saved", "docnum": "RR0000001", "queued_at": now, "done_at": now}})
waiting = frappe.get_doc(tasks.DOCTYPE, fresh["task"], for_update=True)
waiting.message_at = now  # 说过第一句：对话里有开始前那张卡（还没有结果）
for one in (task, waiting):
    one.flags.ignore_permissions = True
    one.save()
frappe.db.commit()
print(json.dumps({{"session": done["id"], "fresh": fresh["id"], "tasks": [done["task"], fresh["task"]], "period": period, "earlier": earlier}}))
""")
    return {**out, "user": user, "cowork": cowork}


# 月份这一处此刻的样子：电脑看下巴的胶囊，手机打开「…」看「处理月份」那一项；pick 点开、选倒数第二近的月份（上个月）
MONTH = """
const mobile=()=>!!q('.cc-mtopbar');
const look=async()=>{
  if(!mobile()){ await until(()=>q('[data-slot="cc-period-chip"]'),80); const b=q('[data-slot="cc-period-chip"]');
    return {found:!!b, text:(b?.innerText||'').trim(), locked:!!b?.disabled}; }
  await until(()=>q('.cc-mtopbar [aria-haspopup="menu"]'),80);
  press([...document.querySelectorAll('.cc-mtopbar [aria-haspopup="menu"]')].pop());
  await until(()=>q('[role="menu"] .lucide-calendar'),40);
  const row=q('[role="menu"] .lucide-calendar')?.closest('[role="menuitem"]');
  return {found:!!row, text:(row?.innerText||'').trim().replace(/\\s+/g,' '), locked:!!row?.hasAttribute('data-disabled')}; };
const pick=async()=>{
  if(!mobile()) press(q('[data-slot="cc-period-chip"]')); else q('[role="menu"] .lucide-calendar').closest('[role="menuitem"]').click();
  const months=()=>qa('[role="menuitem"]').filter(e=>seen(e)&&/20\\d\\d|25\\d\\d/.test(e.innerText)&&!e.querySelector('.lucide-calendar'));
  if(!await until(()=>months().length>5,40)) return false; months()[1].click(); return true; };
"""


def steps(params, camera_code=None):
    return [
        {"name": "录完的对话", "shot": True, "file": "1-done", "js": JS + MONTH +
         "await until(()=>q('[data-role=\"assistant\"]'),120); await until(()=>q('[data-slot=\"cc-period-chip\"]:disabled'),20); return await look();"},
        {"name": "换到没交单的", "js": f"location.href='/assistant?c={params['fresh']}'; return 1;", "wait_ms": 6000},
        {"name": "没交单的对话", "shot": True, "file": "2-fresh", "js": JS + MONTH + "return await look();"},
        {"name": "改成上个月", "js": JS + MONTH + "const picked=await pick(); let got=''; "
         f"for(let k=0;k<40&&got!=={json.dumps(params['earlier'])};k++){{ got=((await listed('operator')).find(s=>s.id==={json.dumps(params['fresh'])})||{{}}).period||''; await sleep(250);}} "
         "return {picked, period: got};"},
    ]


def judge(params, results, camera_code=None):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    done, fresh, moved = seen.get("录完的对话") or {}, seen.get("没交单的对话") or {}, seen.get("改成上个月") or {}
    return [
        {"case": "录完的代录对话：月份写着、点不了", "seen": done,
         "ok": bool(done.get("found")) and bool(done.get("locked")) and any(c.isdigit() for c in done.get("text") or "")},
        {"case": "没交单的代录对话：月份能点", "seen": fresh, "ok": bool(fresh.get("found")) and not fresh.get("locked")},
        {"case": "改成上个月收下", "seen": moved, "ok": moved.get("period") == params["earlier"]},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
print(json.dumps([[frappe.db.get_value("Pearnly Assistant Session", {{"session_id": sid}}, "period"),
                   frappe.db.get_value("Pearnly Express Operator Task", task, "period")]
                  for sid, task in zip({[params['session'], params['fresh']]!r}, {params['tasks']!r})]))
""")
    return [{"case": "库里：录完的还是原月份，没交单的会话与任务都改成上个月", "seen": out,
             "ok": out == [[params["period"]] * 2, [params["earlier"]] * 2]}]


def cleanup(lab, manifest, params):
    if not params.get("session"):
        return
    lab.python(manifest["site"], (CLEANUP if params.get("cowork") else "") + f"""
from pearnly_core.assistant import sessions
frappe.set_user({params["user"]!r})
for sid in {[params["session"], params["fresh"]]!r}:
    if frappe.db.exists("Pearnly Assistant Session", {{"session_id": sid}}):
        sessions.delete(sid)
frappe.db.commit()
{"cleanup()" if params.get("cowork") else ""}
print("{{}}")
""")
