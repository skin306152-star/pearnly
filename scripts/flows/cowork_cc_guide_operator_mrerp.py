"""流程用例：Cowork 版 CC 代录对话 × 账本是 MR.ERP 的公司——有没有电脑会录，决定采购 / 销售入口出不出（12-22：入口原来全开着，
单子排了队没有一台电脑会来领，只写「等待电脑」，到期作废）。

造数据：`cowork_mrerp_lib.SEED`（编造的 MR.ERP 连接与公司，不带登录凭据，不去真 MR.ERP）；这家、本月各开一段代录对话与直写对话。

1. 没有电脑报过 MR.ERP 代录：打开代录对话，业务菜单里没有采购、销售；接口给的清单也没有，直接开引导被拒、说「MR.ERP 账套暂不支持代录」；
   同一家的直写对话里两项都在。
2. 库里登记一台本人登录过、心跳报了 ``mrerp`` 的电脑：代录清单里两项自己出来，引导开得了（不改任何开关）；电脑改报只会 Express，又收回去。

不经模型、不花钱。cleanup 删掉电脑、对话、公司与连接。
"""
from __future__ import annotations

import json
import uuid

import cowork_mrerp_lib as mr
from cc_lib import JS

TITLE = "Cowork CC 代录 × MR.ERP 账本：没有电脑会录时不出采购 / 销售、直接开被拒并说原因；电脑报上来入口自己就开"
USER = mr.USER
SAID = "MR.ERP 账套暂不支持代录"
LABEL = "Flow MR.ERP operator PC"


def prepare(lab, manifest):
    site = manifest["site"]
    lab.python(site, f'frappe.db.set_value("User", {USER!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    params = {"tag": "om" + uuid.uuid4().hex[:6], "cases": []}
    try:
        return {**params, **lab.python(site, mr.SEED + """
from pearnly_core.assistant import sessions
month = frappe.utils.today()[:7]
made = {mode: sessions.create(project=mr_company, period=month, mode=mode)["id"] for mode in ("operator", "chat")}
frappe.db.commit()
print(json.dumps({"company": mr_company, "connection": mr_conn, **made}))
""")}
    except Exception:
        lab.python(site, mr.CLEANUP + 'mr_cleanup()\nprint("{}")')
        raise


def steps(params, camera_code=None):
    operator, chat = json.dumps(params["operator"]), json.dumps(params["chat"])
    return [
        {"name": "打开代录对话", "wait_ms": 6000, "js": JS +
         f"setTimeout(()=>location.assign('/assistant?c='+encodeURIComponent({operator})),0); return true;"},
        {"name": "代录菜单", "shot": True, "file": "1-operator", "js": JS + f"""
if(!await until(composerReady,200)) return {{error:'composer not ready'}};
await sleep(2500);  // 菜单按本对话重取
const keys=await menuKeys();
const offered=await call('pearnly_core.assistant.api.businesses',{{session_id:{operator}}});
const r=await fetch('/api/method/pearnly_core.assistant.api.guide_start',{{method:'POST',headers:{{'X-Frappe-CSRF-Token':window.csrf_token||'',
  'Content-Type':'application/x-www-form-urlencoded'}},body:new URLSearchParams({{session_id:{operator},business:'sales'}})}});
return {{keys, operator: offered.operator, chat: offered.chat, status: r.status, body: (await r.text()).slice(0,1500)}};"""},
        {"name": "直写清单", "js": JS + f"""
const offered=await call('pearnly_core.assistant.api.businesses',{{session_id:{chat}}}); return {{chat: offered.chat}};"""},
    ]


def _messages(body) -> str:
    """接口拒绝时给用户看的话（``_server_messages``：JSON 里套 JSON）。"""
    try:
        return " ".join(str(json.loads(item).get("message") or "") for item in json.loads(json.loads(body)["_server_messages"]))
    except (ValueError, KeyError, TypeError):
        return ""


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    seen, chat = by.get("代录菜单") or {}, by.get("直写清单") or {}
    said = _messages(seen.get("body"))
    return [
        {"case": "没有电脑会录 MR.ERP：代录对话的菜单与清单里都没有采购、销售", "seen": {k: seen.get(k) for k in ("keys", "operator", "error")},
         "ok": isinstance(seen.get("operator"), list) and not {"purchase", "sales"} & {*(seen.get("keys") or []), *seen["operator"]}},
        {"case": f"直接开销售引导被拒，说「{SAID}」", "seen": {"status": seen.get("status"), "said": said[:400]},
         "ok": int(seen.get("status") or 0) >= 400 and SAID in said},
        {"case": "同一家的直写对话不受影响：采购、销售都在", "seen": chat, "ok": {"purchase", "sales"} <= set(chat.get("chat") or [])},
    ]


def verify(lab, manifest, params, camera_code=None):
    out = lab.python(manifest["site"], f"""
from pearnly_core.assistant import guided
from pearnly_core.assistant.guide import run
from pearnly_core.express_operator import products
from pearnly_cowork.companion import credentials, devices
frappe.set_user({USER!r})
seen = {{}}
look = lambda: {{"offered": guided.offered_for({params['operator']!r})["operator"],
                "why": products.unavailable({params['company']!r}, {USER!r}), "words": products.computer_words({params['company']!r}, {USER!r})}}
seen["none"] = look()
seen["upload"] = products.intake({params['company']!r}, "a.png", b"x", {params['tag']!r})
seen["submit"] = products.submit({params['company']!r}, ["CWH-none"], {{"id": {params['tag']!r}}}, "", None)
workspace = frappe.db.get_value("Cowork Company", {params['company']!r}, "workspace")
pc = devices.create(workspace=workspace, owner={USER!r}, label={LABEL!r}, signed_in_user={USER!r}).name
key = frappe.generate_hash(length=20)
columns = {{"name": key, "record_id": key, "site_name": frappe.local.site, "connection": {params['connection']!r}, "workspace": workspace,
           "device": pc, "issuer": {USER!r}, "token_generation": 1, "active_key": key, "generation_key": key,
           "last_seen_at": frappe.utils.now_datetime()}}
columns = {{k: v for k, v in columns.items() if k == "name" or frappe.db.has_column(credentials.DOCTYPE, k)}}
frappe.db.sql(f"insert into `tab{{credentials.DOCTYPE}}` ({{', '.join('`' + k + '`' for k in columns)}}) values ({{', '.join(['%s'] * len(columns))}})",
              tuple(columns.values()))
for name, targets in (("old", None), ("express", "express"), ("mrerp", "express,mrerp"), ("back", "express")):
    frappe.db.set_value(devices.DOCTYPE, pc, "operator_targets", targets)
    seen[name] = look()
    if name == "mrerp":
        started = run.start({params['operator']!r}, "purchase")
        seen["started"] = {{"business": started.get("business"), "status": started.get("status")}}
frappe.db.commit()
print(json.dumps(seen, default=str))
""")
    both = {"purchase", "sales"}
    closed = [name for name in ("none", "old", "express", "back")
              if both & set(out[name]["offered"]) or out[name]["why"] != "operator_mrerp" or out[name]["words"] != SAID]
    return [
        {"case": "没有电脑、旧版不报、只会 Express、改报回只会 Express：都不出，原因同一句", "seen": out, "ok": not closed},
        {"case": "电脑报了会录 MR.ERP：代录清单里采购、销售自己出来，引导开得了", "seen": {k: out.get(k) for k in ("mrerp", "started")},
         "ok": both <= set(out["mrerp"]["offered"]) and not out["mrerp"]["why"] and (out.get("started") or {}).get("business") == "purchase"},
        {"case": "没有电脑会录时，收文件不交识别、交单不排队，都带原因", "seen": {k: out.get(k) for k in ("upload", "submit")},
         "ok": out.get("upload") == {"accepted": False, "code": "operator_mrerp"}
         and out.get("submit") == [{"doc_id": "CWH-none", "status": "failed", "reason": "operator_mrerp"}]},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], mr.CLEANUP + f"""
from pearnly_core.assistant import sessions
from pearnly_cowork.companion import credentials, devices
frappe.set_user({USER!r})
for sid in ({params.get('operator', '')!r}, {params.get('chat', '')!r}):
    if sid and frappe.db.exists("Pearnly Assistant Session", {{"session_id": sid}}):
        sessions.delete(sid)
for pc in frappe.get_all(devices.DOCTYPE, filters={{"label": {LABEL!r}}}, pluck="name", limit_page_length=20):
    frappe.db.delete(credentials.DOCTYPE, {{"device": pc}})
    frappe.db.delete(devices.DOCTYPE, {{"name": pc}})
mr_cleanup()
frappe.db.commit()
print("{{}}")
""")
