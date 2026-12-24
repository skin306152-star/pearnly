"""流程用例：CC 对话页 `/assistant` 左侧栏两种模式共用一个框架（主会话 11-03 审定；11-04 统一对话框架：代录任务就是一段会话，
同一个侧栏按模式筛，ERP、Cowork 同一个模块，电脑与手机宽度）——
对话模式与代录模式里共有的入口（新建）位置、顺序一样，切模式时一格不挪；没有「公司」（11-07 删了，对话里点「公司」弹窗选）与
「待处理」（11-04 并进对话）入口；定时任务只在对话模式（只 Cowork 声明了）；侧栏同一个接口按模式列：对话模式只列直写的对话、代录
模式只列代录会话（准备的两段各只在自己的模式出现）；代录模式新建页下巴点「公司」在弹窗里选一家 = 下巴选好这家（月份当月），
仍在代录、没说话不建任务；侧栏点那段「要你处理」的代录会话：在代录打开它，代录事件源出那张没录成的单的卡片（单号、原因）；
对话模式下同一个弹窗选公司，下巴选好这家。

准备（都在站点里用产品自己的函数）：一段这家这个月的直写对话（`sessions.create`，假智能体后端）、一段代录会话（`sessions.create`
带 mode=operator，同一事务建任务），把任务记成一张没录成、要人选公司的单（需要你处理）。Cowork 的旧数据集没有公司：用代录
流程的造数据（`cowork_operator_lib`）建一条合成账套目录的连接、从目录建一家，Cowork 另走一步「选择公司」：弹窗里这家是已建的
（ERP 的选中即建在 `cc_companies.py`）。verify 删掉准备的会话与任务、按连接清掉造的数据。
设了 `PEARNLY_FLOWS_SHOTS` 时每一步截图（`run.py`）。
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cowork_operator_lib as operator_lib  # noqa: E402
from cc_lib import JS  # noqa: E402

TITLE = "CC 侧栏两种模式同一个框架：共有入口不挪、定时任务只对话模式、没有公司与待处理入口、侧栏按模式列会话、两种模式在弹窗里选公司、点代录会话打开它的卡片"
READY = "document.readyState === 'complete' && !!document.querySelector('[data-mode=\"operator\"]')"

WAIT = JS + (
    "const phone=()=>innerWidth<768;"
    "const root=()=>phone()?q('.cc-mdrawer .cc-drawer'):q('[data-slot=\"sidebar\"]');"
    "const openDrawer=async()=>{if(phone()&&q('.cc-mshell')?.dataset.open!=='true'){q('[data-slot=\"cc-nav-toggle\"]').click();"
    "await until(()=>q('.cc-mshell')?.dataset.open==='true'); await sleep(600);}};"
    "const nav=()=>{const r=root(); return r?[...r.querySelectorAll('.cc-nav-item:is([data-slot=\"aui_thread-list-new\"],"
    "[data-slot=\"cc-nav-pending\"],[data-slot=\"cc-nav-companies\"],[data-slot=\"cc-nav-tasks\"])')].map(e=>{const b=e.getBoundingClientRect();"
    "return {slot:e.dataset.slot, text:e.innerText.trim().replace(/\\s+/g,' '), top:Math.round(b.top), left:Math.round(b.left)};}):[];};"
    # 侧栏里带这个标签的、看得见的对话行（标题）
    "const shownRows=tag=>{const r=root(); return r?[...r.querySelectorAll('[data-slot=\"aui_thread-list-item\"]')].filter(seen)"
    ".map(e=>e.innerText.trim().split('\\n')[0]).filter(t=>t.includes(tag)):[];};"
    "const switchTo=async m=>{await openDrawer(); const b=(root()?.closest('.cc-mdrawer, [data-slot=\"sidebar\"]')||document)"
    ".querySelector(`[data-mode=\"${m}\"]`)||q(`[data-mode=\"${m}\"]`); b?.click(); return await until(()=>mode()===m,40);};")

# 共有入口（两种模式都有的）在侧栏里的样子：位置、顺序
SHARED = ("aui_thread-list-new",)
REASON = "[OPERATOR_COMPANY_PICK] flow"


def prepare(lab, manifest):
    product = manifest.get("product", "erp")
    user = f"admin@{product}.regression"
    lab.python(manifest["site"], f'frappe.db.set_value("User", {user!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    tag = "flow" + uuid.uuid4().hex[:6]
    # Cowork：用代录流程的造数据建一条 Express 连接（合成账套目录）并从目录建一家公司（旧数据集没有 Cowork 公司），公司列表与
    # 「添加公司」弹窗里才有这家（弹窗里是「已添加」）；verify 按连接清掉
    seed = (operator_lib.CLEANUP + operator_lib.BASE + "\nseeded = company\n") if product == "cowork" else ""
    erp_company = manifest.get("company") or (manifest.get("companies") or [""])[0]
    out = lab.python(manifest["site"], f"""
from pearnly_core.assistant import projects, sessions
from pearnly_core.express_operator import tasks
frappe.set_user({user!r})
{seed}
# 没录成的那张用产品里真有的单据（卡片点开要按它预检）：ERP 取这家一张已提交的采购单（只读），Cowork 用造数据建一张识别单
if {product!r} == "erp":
    from pearnly_erp_portal.express import operator, push
    company = {erp_company!r}
    title = frappe.db.get_value("ERP Company", company, "company_name") or company
    name = (frappe.get_all(push.PURCHASE, filters={{"company": company, "status": "submitted"}}, pluck="name",
                          order_by="name asc", limit_page_length=1) or [{tag!r} + "-doc"])[0]
    # 代录任务里的单据编号带种类前缀（``P:<名>``，同 ``operator.sources``）：裸名字预检当成本产品不认的编号、记错误日志
    # （11-23 流程每格记服务端错误日志后看到的「Write precheck: unknown document kind」）
    doc_id = {{doctype: key for key, (doctype, _capability) in operator.KINDS.items()}}[push.PURCHASE] + ":" + name
else:
    company, title = seeded["id"], seeded["title"]
    doc_id = recognized({tag!r} + "-REF")
period = frappe.utils.today()[:7]  # 对话月份：CC 新对话默认当月（11-16）
tasks_before = frappe.get_all(tasks.DOCTYPE, filters={{"owner": {user!r}}}, pluck="name", limit_page_length=1000)
chat = sessions.create(project=company, period=period)
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": chat["id"]}}, "title", {tag!r} + " 对话")
made = sessions.create(project=company, period=period, mode="operator")
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "title", {tag!r} + " 要你处理")
frappe.db.commit()
doc = frappe.get_doc(tasks.DOCTYPE, made["task"], for_update=True)
doc.title = {tag!r} + " 要你处理"
doc.status = "attention"
doc.append("documents", {{"doc_id": doc_id, "ref": {tag!r} + "-REF", "party": "Flow party", "state": "not_done",
                          "reason": {REASON!r}}})
doc.flags.ignore_permissions = True
doc.save()
frappe.db.commit()
print(json.dumps({{"product": {product!r}, "company": company, "title": title, "period": period, "chat": chat["id"],
                  "operator": made["id"], "task": made["task"], "tasks_before": tasks_before,
                  "sections": projects.declared(projects.provider()).get("sections", [])}}))
""")
    return {**out, "tag": tag, "shot": out["product"], "user": user}


def _shot(params, name):
    return {"shot": True, "file": f"{params['shot']}-{name}"}


def steps(params, camera_code=None):
    tag = json.dumps(params["tag"])
    title = json.dumps(params["title"])
    return [
        {"name": "对话模式", **_shot(params, "1-对话模式"), "js": WAIT + "await until(()=>mode()==='chat'); await openDrawer(); "
         f"await until(()=>root()); await until(()=>shownRows({tag}).length>0,60); await sleep(800); "
         f"return {{mode: mode(), nav: nav(), rows: shownRows({tag}), "
         "listed: {chat: (await listed('chat')).map(s=>s.id), operator: (await listed('operator')).map(s=>s.id)}};"},
        {"name": "切到代录", **_shot(params, "2-代录模式"), "js": WAIT + "await switchTo('operator'); await openDrawer(); "
         f"await until(()=>shownRows({tag}).some(t=>t.includes('要你处理')),60); await sleep(800); "
         f"return {{mode: mode(), nav: nav(), rows: shownRows({tag}), "
         "groups: (root()?.querySelectorAll('[data-slot=\"cc-project\"]')||[]).length};"},
        # 用户 11-03 / 11-04 / 11-07：代录模式新建页下巴点「公司」在弹窗里选一家 = 下巴选好这家（月份当月），没说话不建任务
        {"name": "代录下选公司", **_shot(params, "3-代录下选公司"), "js": WAIT + "if(phone()) {q('.cc-mshell')?.dataset.open==='true'&&q('[data-slot=\"cc-nav-toggle\"]')?.click(); await sleep(600);} "
         f"const ok=await pickCompany({title}); await sleep(800); "
         "return {ok, mode: mode(), chin: q('[data-slot=\"cc-chin-company\"]')?.innerText.trim()||'', welcome: !!q('.aui-thread-welcome-root'), "
         "period: q('[data-slot=\"cc-period-chip\"]')?.innerText.trim()||''};"},
        {"name": "打开代录会话", **_shot(params, "5-打开代录会话"), "js": WAIT + "await openDrawer(); "
         f"const row=(root()?[...root().querySelectorAll('[data-slot=\"aui_thread-list-item\"]')]:[]).find(e=>e.innerText.includes({tag})&&e.innerText.includes('要你处理')); "
         "if(!row) return {error:'operator row missing'}; (row.querySelector('[data-slot=\"aui_thread-list-item-trigger\"]')||row).click(); "
         "const ok=await until(()=>q('[data-slot=\"cc-op-choose\"]'),120); await sleep(600); const c=q('[data-slot=\"cc-op-choose\"]'); "
         "return {ok, mode: mode(), card: c?.innerText.trim().slice(0,300)||'', reason: c?.querySelector('[data-slot=\"cc-op-reason\"]')?.innerText.trim()||'', "
         "text: qa('[data-role=\"assistant\"]').map(e=>e.innerText.trim()).join('\\n').slice(0,600)};"},
        {"name": "切回对话", **_shot(params, "6-切回对话"), "js": WAIT + "await switchTo('chat'); await openDrawer(); "
         f"await until(()=>shownRows({tag}).some(t=>t.includes('对话')),60); await sleep(800); "
         f"return {{mode: mode(), nav: nav(), rows: shownRows({tag})}};"},
        # 对话模式：同一个弹窗，选了下巴选好这家；不开新窗口；弹窗里这家是已建的（Cowork 的这家从目录建过）
        {"name": "对话下选公司", **_shot(params, "7-对话下选公司"), "js": WAIT + "let opened=''; window.open=(u)=>{opened=String(u); return null;}; "
         "if(phone()) {q('.cc-mshell')?.dataset.open==='true'&&q('[data-slot=\"cc-nav-toggle\"]')?.click(); await sleep(600);} "
         "q('[data-slot=\"aui_thread-list-new\"]')?.click(); await sleep(400); "
         "const chin=q('[data-slot=\"cc-chin-company\"]'); chin?.click(); const box=()=>q('[data-slot=\"cc-company-picker\"]'); await until(box,40); "
         "await until(()=>box()?.querySelector('[data-slot=\"cc-candidates\"] .cc-list-row[data-built]'),80); "
         f"const row=[...(box()?.querySelectorAll('[data-slot=\"cc-candidates\"] .cc-list-row')||[])].find(r=>r.innerText.split('\\n')[0].includes({title})); "
         "const built=!!row?.hasAttribute('data-built'); row?.click(); "
         f"const ok=await until(()=>!box()&&(q('[data-slot=\"cc-chin-company\"]')?.innerText||'').includes({title}),80); "
         "return {ok, built, opened, mode: mode()};"},
    ]


def _shared(nav):
    return [(item["slot"], item["top"], item["left"]) for item in nav or [] if item["slot"] in SHARED]


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    chat, operator, picked, opened, back = (by.get(k) or {} for k in ("对话模式", "切到代录", "代录下选公司", "打开代录会话", "切回对话"))
    chat_pick = by.get("对话下选公司") or {}
    scheduled = "tasks" in params["sections"]
    slots = lambda step: [item["slot"] for item in step.get("nav") or []]
    tag = params["tag"]
    has = lambda step, word: any(word in row for row in step.get("rows") or [])
    listed = chat.get("listed") or {}
    in_chat, in_operator = listed.get("chat") or [], listed.get("operator") or []
    return [
        {"case": "共有入口（新建）切到代录时位置、顺序一样（手机抽屉里没有新建那一行，两边都空）",
         "seen": {"chat": _shared(chat.get("nav")), "operator": _shared(operator.get("nav"))},
         "ok": bool(chat.get("mode")) and _shared(chat.get("nav")) == _shared(operator.get("nav"))},
        {"case": "没有「公司」（11-07 删了）与「待处理」（11-04 并进对话）入口，两种模式都没有", "seen": {"chat": slots(chat), "operator": slots(operator)},
         "ok": not {"cc-nav-pending", "cc-nav-companies"} & set(slots(chat) + slots(operator))},
        {"case": "定时任务只在对话模式、只在声明了的产品，且在共有入口下面", "seen": {"chat": slots(chat), "operator": slots(operator), "sections": params["sections"]},
         "ok": ("cc-nav-tasks" in slots(chat)) == scheduled and "cc-nav-tasks" not in slots(operator)
         and (not scheduled or slots(chat)[-1] == "cc-nav-tasks")},
        {"case": "同一个列表接口按模式筛：直写的那段只在 mode=chat、代录那段只在 mode=operator",
         "seen": {"chat": params["chat"], "operator": params["operator"], "mode_chat": [params[k] in in_chat for k in ("chat", "operator")],
                  "mode_operator": [params[k] in in_operator for k in ("chat", "operator")]},
         "ok": params["chat"] in in_chat and params["operator"] not in in_chat
         and params["operator"] in in_operator and params["chat"] not in in_operator},
        {"case": "两种模式的侧栏列同一批对话：直写那段与代录那段在对话模式、代录模式、切回对话都在（用户 11-07「两模式侧栏一致」；"
                 "11-08 生产：代录那段在对话模式下看不到，用户以为记录丢了），同一个侧栏、公司分组",
         "seen": {"chat": chat.get("rows"), "operator": operator.get("rows"), "back": back.get("rows"), "groups": operator.get("groups")},
         "ok": all(has(step, f"{tag} 对话") and has(step, "要你处理") for step in (chat, operator, back))
         and (operator.get("groups") or 0) >= 1},
        {"case": "代录模式新建页在弹窗里选一家：下巴选好这家、月份有值，仍在代录", "seen": {**picked, "want": params["title"]},
         "ok": bool(picked.get("ok")) and picked.get("mode") == "operator" and bool(picked.get("welcome"))
         and params["title"] in (picked.get("chin") or "") and bool(picked.get("period"))},
        {"case": "侧栏点「要你处理」的代录会话：在代录打开，出那张没录成的单的卡片（单号、要人选公司的原因）", "seen": opened,
         "ok": bool(opened.get("ok")) and opened.get("mode") == "operator" and f"{tag}-REF" in (opened.get("card") or "")
         and bool(opened.get("reason"))},
        {"case": "对话模式同一个弹窗选这家（已建的那行）：下巴选好、不开新窗口", "seen": {**chat_pick, "want": params["title"]},
         "ok": bool(chat_pick.get("ok")) and bool(chat_pick.get("built")) and not chat_pick.get("opened") and chat_pick.get("mode") == "chat"},
        {"case": "切回对话：回到对话的侧栏，共有入口还在原位", "seen": {"mode": back.get("mode"), "nav": _shared(back.get("nav"))},
         "ok": back.get("mode") == "chat" and _shared(back.get("nav")) == _shared(chat.get("nav"))},
    ]


def verify(lab, manifest, params, camera_code=None):
    product = params["product"]
    keep = params["tasks_before"] + [params["task"], ""]
    out = lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.set_user({params["user"]!r})
extra = frappe.get_all(tasks.DOCTYPE, filters={{"owner": {params["user"]!r}, "name": ["not in", {keep!r}]}},
                       fields=["name", "company", "status"], limit_page_length=50)
for sid in ({params["chat"]!r}, {params["operator"]!r}):
    if frappe.db.exists("Pearnly Assistant Session", {{"session_id": sid}}):
        sessions.delete(sid)
for row in extra:
    frappe.delete_doc(tasks.DOCTYPE, row.name, ignore_permissions=True, force=True)
{operator_lib.CLEANUP + "cleanup()" if product == "cowork" else ""}
frappe.db.commit()
print(json.dumps({{"extra": [dict(row) for row in extra], "task": frappe.db.exists(tasks.DOCTYPE, {params["task"]!r}) or "",
                  "sessions": frappe.db.count("Pearnly Assistant Session", {{"session_id": ["in", [{params["chat"]!r}, {params["operator"]!r}]]}})}}))
""")
    return [{"case": "代录下选公司没说话：站点没多建任务（任务随说第一句建）", "saved": out["extra"], "ok": out["extra"] == []},
            {"case": "删掉准备的两段会话，代录那段连任务一起删", "saved": {"task": out["task"], "sessions": out["sessions"]},
             "ok": not out["task"] and out["sessions"] == 0}]
