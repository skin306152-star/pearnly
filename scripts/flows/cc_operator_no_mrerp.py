"""流程用例：CC 代录不含 MR.ERP（用户 12-22：「点了代录按钮，第一步……选公司主体或者套帐……这里不显示 mr.erp」），ERP、Cowork 同一份。

造数据（编造的 MR.ERP 连接，不带凭据、不连真 MR.ERP）：一家账本是 MR.ERP 的公司（Cowork 用 `cowork_mrerp_lib`，ERP 用
`erp_cc_guide_mrerp_lib` 的连接与公司），这家一段直写对话；再仿造上线前的样子（只在造数据的进程里把开关打开）建一段准备中的代录对话、
一个排着队的代录任务，Cowork 另放一条排队中的 MR.ERP 代录推送记录。

页面上：直写新对话选这家 → 选得到、菜单有采购 / 销售；带着它切到代录 → 这家清掉（能代录的恰好一家就换成那家，否则下巴回到没选公司），草稿没有它；代录里点「公司」→ 没有「MR.ERP」
标签、搜它的名字没有结果；侧栏这家的组：直写有「＋」、代录没有；直接调接口建代录对话被拒、说「MR.ERP 账套暂不支持代录」；切回直写再选
这家照样选得到。库里：早先的代录对话不出采购 / 销售、不收文件、不交单、开引导被拒，都带原因；上线迁移把排着队的收尾并写明原因。

不经模型、不花钱。cleanup 删掉造的对话、任务、公司与连接。
"""
from __future__ import annotations

import json
import uuid

import cowork_mrerp_lib as cowork
import erp_cc_guide_mrerp_lib as erp
from cc_lib import JS

TITLE = "CC 代录选不到 MR.ERP 的公司：切到代录清掉、弹窗没有它也没有 MR.ERP 标签、组头没有「＋」、接口拒并说原因；直写不受影响"
SAID = "MR.ERP 账套暂不支持代录"

# 上线前的样子：开关只在这个造数据的进程里打开
SEED = """
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import contracts, tasks
frappe.set_user(USER)
month = frappe.utils.today()[:7]
chat = sessions.create(project=COMPANY, period=month)["id"]
frappe.db.set_value("Pearnly Assistant Session", {"session_id": chat}, "title", TAG)
contracts.MRERP_OPERATOR_ENABLED = True
old = sessions.create(project=COMPANY, period=month, mode="operator")
waiting = sessions.create(project=COMPANY, period=month, mode="operator")
contracts.MRERP_OPERATOR_ENABLED = False
tasks.attach(waiting["task"], [{"doc_id": TAG, "status": "waiting_for_cc"}, {"doc_id": TAG + "-doc", "status": "sent"}], {}, "", None)
frappe.db.commit()
"""


def _user(product):
    return f"admin@{product}.regression"


def prepare(lab, manifest):
    product, site, tag = manifest.get("product", "erp"), manifest["site"], "nm" + uuid.uuid4().hex[:6]
    user = _user(product)
    params = {"tag": tag, "product": product, "cases": []}
    lab.python(site, f'frappe.db.set_value("User", {user!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    try:
        if product == "cowork":
            made = lab.python(site, cowork.SEED + """
print(json.dumps({"company": mr_company, "connection": mr_conn, "title": frappe.db.get_value("Cowork Company", mr_company, "title")}))
""")
        else:
            made = lab.python(site, f"TAG, DIRECTION = {tag!r}, 'purchase'\n" + erp.SEED)
            lab.set_fields(site, "ERP Company", made["company"], {
                "mrerp_enabled": 1, "express_enabled": 0, "mrerp_connection": made["connection"], "mrerp_account_set": erp.SET,
                "mrerp_company": "tax:" + erp.BOOK_TAX, "mrerp_linked_at": erp._five_minutes_ago(lab, site)})
            made["title"] = "Flow MR " + tag
        params.update(made)
        params.update(lab.python(site, f"USER, COMPANY, TAG = {user!r}, {made['company']!r}, {tag!r}\n" + SEED + """
print(json.dumps({"chat": chat, "old": old["id"], "waiting": waiting["id"], "task": waiting["task"]}))
"""))
    except Exception:
        cleanup(lab, manifest, params)
        raise
    return params


PAGE = JS + (
    "const phone=()=>innerWidth<768;"
    "const drawer=async open=>{if(phone()&&(q('.cc-mshell')?.dataset.open==='true')!==open){q('[data-slot=\"cc-nav-toggle\"]')?.click();"
    "await until(()=>(q('.cc-mshell')?.dataset.open==='true')===open,40); await sleep(600);}};"
    "const root=()=>phone()?q('.cc-mdrawer .cc-drawer'):q('[data-slot=\"sidebar\"]');"
    "const chin=()=>{const b=q('[data-slot=\"cc-chin-company\"]'); return {there:!!b, chosen:!!b?.hasAttribute('data-chosen'), text:(b?.innerText||'').trim()};};"
    # 侧栏里这家公司的组头有没有「＋」
    "const plus=async t=>{await drawer(true); const head=()=>[...(root()?.querySelectorAll('[data-slot=\"cc-project\"]')||[])].find(e=>e.innerText.includes(t));"
    "await until(head,40); const h=head(); const out={group:!!h, plus:!!h?.querySelector('[data-slot=\"aui_thread-list-new\"]')}; await drawer(false); return out;};"
    "const box=()=>q('[data-slot=\"cc-company-picker\"]');"
    # 打开选公司弹窗、搜这家：标签、搜到的行
    "const look=async t=>{q('[data-slot=\"cc-chin-company\"]')?.click(); if(!await until(box,40)) return {error:'picker not open'};"
    "const settled=()=>!!box().querySelector('.cc-list-row[data-built],[data-slot=\"cc-company-picker-empty\"]'); await until(settled,80); await sleep(800);"
    "const tabs=[...box().querySelectorAll('[role=\"tab\"]')].map(e=>e.innerText.trim());"
    "const input=box().querySelector('input'); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,t);"
    "input.dispatchEvent(new Event('input',{bubbles:true})); await sleep(2500);"
    "const rows=[...box().querySelectorAll('[data-slot=\"cc-candidates\"] .cc-list-row')].map(e=>e.innerText.split('\\n')[0]);"
    "return {tabs, rows, empty:!!box().querySelector('[data-slot=\"cc-company-picker-empty\"]')};};"
    "const shut=async()=>{box()?.querySelector('.cc-dialog-head button:last-of-type')?.click(); return await until(()=>!box(),40);};"
)


def steps(params, camera_code=None):
    title, company = json.dumps(params["title"]), json.dumps(params["company"])
    api = "pearnly_cowork.companies.api.choices" if params["product"] == "cowork" else "pearnly_erp_portal.masters.cc_companies.choices"
    return [
        {"name": "直写选这家", "shot": True, "file": "1-direct", "js": PAGE + f"""
if(!await until(composerReady,200)) return {{error:'composer not ready'}};
const ok=await pickCompany({title}); await sleep(2000);
return {{ok, mode:mode(), chin:chin(), keys:await menuKeys(), side:await plus({title})}};"""},
        {"name": "带着它切到代录", "shot": True, "file": "2-operator", "js": PAGE + f"""
await drawer(true); const switched=await toMode('operator'); await drawer(false); await sleep(1500);
return {{switched, mode:mode(), chin:chin(), draft:sessionStorage.getItem('cc.draft-filing')||'',
  only:(await call('pearnly_core.assistant.api.projects')).only_operator||null, side:await plus({title})}};"""},
        {"name": "代录里选公司", "shot": True, "file": "3-picker", "js": PAGE + f"return await look({title});"},
        {"name": "直接调接口", "js": PAGE + f"""
await shut(); const names=async mode=>{{const out=await call('{api}',mode?{{mode}}:{{}}); return {{adapters:out.adapters, mine:out.rows.some(r=>r.company==={company})}};}};
const r=await fetch('/api/method/pearnly_core.assistant.api.create',{{method:'POST',headers:{{'X-Frappe-CSRF-Token':window.csrf_token||'',
  'Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams({{project:{company},period:new Date().toISOString().slice(0,7),mode:'operator'}})}});
return {{operator:await names('operator'), chat:await names(''), status:r.status, body:(await r.text()).slice(0,1500)}};"""},
        {"name": "切回直写再选", "shot": True, "file": "4-direct-again", "js": PAGE + f"""
await drawer(true); await toMode('chat'); await drawer(false); await sleep(800);
const ok=await pickCompany({title}); return {{ok, mode:mode(), chin:chin()}};"""},
    ]


def _said(body) -> str:
    """接口拒绝时给用户看的话（``_server_messages``：JSON 里套 JSON）。"""
    try:
        return " ".join(str(json.loads(item).get("message") or "") for item in json.loads(json.loads(body)["_server_messages"]))
    except (ValueError, KeyError, TypeError):
        return ""


def left(params, moved) -> bool:
    """切到代录后不再是这家：能代录的公司恰好一家时自动选上那家（先选公司 12-22），零家、多家回到没选。"""
    chin, only, draft = moved.get("chin") or {}, moved.get("only") or {}, moved.get("draft", params["company"])
    return (moved.get("mode") == "operator" and params["company"] not in draft and params["title"] not in (chin.get("text") or "")
            and (chin.get("chosen") is True and only["title"] in chin.get("text", "") and only["id"] in draft if only
                 else chin.get("chosen") is False))


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    direct, moved, picker, api, again = (by.get(name) or {} for name in ("直写选这家", "带着它切到代录", "代录里选公司", "直接调接口", "切回直写再选"))
    said = _said(api.get("body"))
    return [
        {"case": "直写：选得到这家 MR.ERP 公司，菜单有采购、销售，组头有「＋」", "seen": direct,
         "ok": bool(direct.get("ok")) and {"purchase", "sales"} <= set(direct.get("keys") or [])
         and (direct.get("side") or {}) == {"group": True, "plus": True}},
        {"case": "正选着它切到代录：这家清掉、草稿没有它；能代录的恰好一家就换成那家，否则下巴回到没选公司", "seen": moved,
         "ok": (moved.get("chin") or {}).get("there") is True and left(params, moved)},
        {"case": "代录侧栏：这家的对话照列，组头没有「＋」", "seen": moved.get("side"), "ok": moved.get("side") == {"group": True, "plus": False}},
        {"case": "代录里选公司：没有 MR.ERP 标签，搜这家没有结果", "seen": picker,
         "ok": not picker.get("error") and "MR.ERP" not in (picker.get("tabs") or []) and bool(picker.get("empty"))
         and not any(params["title"] in row for row in picker.get("rows") or [])},
        {"case": "名单接口：代录不给 MR.ERP，直写照给", "seen": {k: api.get(k) for k in ("operator", "chat")},
         "ok": "mrerp" not in (api.get("operator") or {}).get("adapters", ["mrerp"]) and not (api.get("operator") or {}).get("mine", True)
         and "mrerp" in (api.get("chat") or {}).get("adapters", [])},
        {"case": f"直接建这家的代录对话被拒，说「{SAID}」", "seen": {"status": api.get("status"), "said": said[:300]},
         "ok": int(api.get("status") or 0) >= 400 and SAID in said},
        {"case": "切回直写：照样选得到这家", "seen": again, "ok": bool(again.get("ok")) and again.get("mode") == "chat"},
    ]


def verify(lab, manifest, params, camera_code=None):
    is_cowork = params["product"] == "cowork"
    out = lab.python(manifest["site"], f"""
from pearnly_core.assistant import guided
from pearnly_core.assistant.guide import run
from pearnly_core.express_operator import products, tasks
frappe.set_user({_user(params["product"])!r})
frappe.local.lang = "zh"
company, old, tag = {params["company"]!r}, {params["old"]!r}, {params["tag"]!r}
seen = {{"offered": guided.offered_for(old), "words": products.computer_words(company, frappe.session.user),
        "upload": products.intake(company, "a.png", b"x", tag), "submit": products.submit(company, [tag], {{"id": tag}}, "", None)}}
try:
    run.start(old, "purchase")
    seen["start"] = "opened"
except frappe.ValidationError as error:
    seen["start"] = str(error)
    frappe.clear_messages()
frappe.set_user("Administrator")
record = ""
if {is_cowork!r}:
    from pearnly_cowork.patches import v0_0_32_no_mrerp_operator as patch
    workspace = frappe.db.get_value("Cowork Company", company, "workspace")
    ticket = frappe.get_doc({{"doctype": "Cowork OCR History", "workspace": workspace, "push_connection": {params["connection"]!r},
                             "last_push_status": "pending", "last_push_record": "FLOW-" + tag}})
    ticket.name = tag + "-doc"
    ticket.db_insert()
    row = frappe.get_doc({{"doctype": "Cowork Push Record", "connection": {params["connection"]!r}, "workspace": workspace, "status": "pending",
        "history": tag + "-doc", "document_key": tag, "active_key": tag, "record_id": "FLOW-" + tag, "revision": 1, "branch": "legacy", "actor": {_user("cowork")!r},
        "request_digest": tag, "request_fingerprint": tag, "history_version": 1, "connection_revision": 1, "binding_generation": 0, "target_json": "{{}}",
        "checks_json": "{{}}", "created_at": frappe.utils.now_datetime(), "updated_at": frappe.utils.now_datetime(),
        "account_key": "88:1", "payload_json": json.dumps({{"entry_mode": "operator", "operator": {{"target": "mrerp"}}}})}})
    row.name = record = "FLOW-" + tag
    row.db_insert()
    frappe.db.commit()
    patch.execute()
    patch.execute()
    seen["record"] = frappe.db.get_value("Cowork Push Record", record, ["status", "reason", "active_key"], as_dict=True)
    seen["ticket"] = frappe.db.get_value("Cowork OCR History", tag + "-doc", ["last_push_status", "last_push_record"])
else:
    tasks.close_refused([tag + "-doc"])
frappe.db.commit()
doc = frappe.get_doc(tasks.DOCTYPE, {params["task"]!r})
seen["task"] = {{"status": doc.status, "rows": [[r.state, r.reason] for r in doc.documents]}}
if record:
    frappe.db.delete("Cowork Push Record", {{"name": record}})
    frappe.db.delete("Cowork OCR History", {{"name": tag + "-doc"}})
frappe.set_user({_user(params["product"])!r})
tasks.delete({params["task"]!r})
frappe.db.commit()
print(json.dumps(seen, default=str))
""")
    both = {"purchase", "sales"}
    found = [
        {"case": "早先挂着这家的代录对话：不出采购 / 销售，开引导被拒，说同一句", "seen": {k: out.get(k) for k in ("offered", "start", "words")},
         "ok": not both & set(out["offered"]["operator"]) and SAID in str(out["start"]) and out["words"] == SAID},
        {"case": "早先的代录对话：文件不交识别、单不排队，都带原因", "seen": {k: out.get(k) for k in ("upload", "submit")},
         "ok": out["upload"] == {"accepted": False, "code": "operator_mrerp"}
         and out["submit"] == [{"doc_id": params["tag"], "status": "failed", "reason": "operator_mrerp"}]},
        {"case": "上线时排着队的任务：收尾、写明原因，能删", "seen": out["task"],
         "ok": out["task"] == {"status": "attention", "rows": [["not_done", "operator_mrerp"]] * 2}},
    ]
    if is_cowork:
        record = out.get("record") or {}
        found.append({"case": "上线时排着队的 MR.ERP 代录推送记录：撤回，票回到「没推」", "seen": [record, out.get("ticket")],
                      "ok": out.get("ticket") == [None, None] and (record.get("status"), record.get("reason"), record.get("active_key")) == ("cancelled", "push.withdrawn", None)})
    return found


def cleanup(lab, manifest, params):
    user = _user(params["product"])
    lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.set_user({user!r})
for name in frappe.get_all(tasks.DOCTYPE, filters={{"company": {params.get("company", "-")!r}}}, pluck="name", limit_page_length=20):
    frappe.db.set_value(tasks.DOCTYPE, name, "status", "stopped")
for sid in {[params.get(key) for key in ("chat", "old", "waiting") if params.get(key)]!r}:
    if frappe.db.exists("Pearnly Assistant Session", {{"session_id": sid}}):
        sessions.delete(sid)
frappe.db.commit()
print("{{}}")
""")
    if params["product"] == "cowork":
        lab.python(manifest["site"], cowork.CLEANUP + 'mr_cleanup()\nprint("{}")')
    elif params.get("company"):
        erp.cleanup(lab, manifest, {**params, "business": "purchase"})
