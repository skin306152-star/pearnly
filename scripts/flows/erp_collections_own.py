"""流程用例：收款员只看、只操作自己录的收款（用户 12-23）；主账号与勾了「看全部记录」的看全部、能操作；余额仍把同事收的算进去。

人：页面用收款员 `collector@`（下面叫本人）；同事 `collector2@` 先录两笔（带转账凭证的草稿 100、已放行的现金 600），本人录一笔草稿 50。
页面（电脑、手机宽度）：「销售 → 收款」列表与搜索只有自己的；地址直接打开同事那笔（LINE 旧卡【编辑】的进法）说没有权限、不出弹窗；
打开自己的草稿照常能改、能撤回。
之后按各人自己的登录会话真发请求，逐入口核（网页接口、原生接口、凭证图、导出、子表、文件列表），再核 LINE 按钮、CC 工具、刷新通知；
D-46：主账号能改同事带凭证的草稿；D-47：采购、销售、收单记录的附件也列不出同事的。
"""
from __future__ import annotations

import json
import uuid

from collection_lib import COLLECTOR, PIXEL, line_events, restore, seed
from erp_lib import JS

TITLE = "收款员只看、只操作自己的收款；看全部的人照旧；余额算上同事的"
COLLEAGUE, SEES_ALL, NO_FEATURE = "collector2@erp.regression", "collector3@erp.regression", "allonly@erp.regression"
ADMIN = "admin@erp.regression"
COLLEAGUE_LINE = "U" + "d" * 32
API = "pearnly_erp_portal.collection.api."


def prepare(lab, manifest):
    tag = uuid.uuid4().hex[:6]
    seeded = seed(lab, manifest, tag)
    first, second = seeded["invoices"]
    made = lab.python(manifest["site"], f"""
import base64
from pearnly_erp_portal.access import rules
from pearnly_erp_portal.collection import service
from pearnly_erp_portal.team import service as team
co, customer = {seeded["company"]!r}, {seeded["customer"]!r}
for user, roles in (({COLLEAGUE!r}, [rules.COLLECTOR_ROLE, rules.LINE_ROLE]), ({SEES_ALL!r}, [rules.COLLECTOR_ROLE, rules.ALL_RECORDS_ROLE]),
                    ({NO_FEATURE!r}, [rules.ALL_RECORDS_ROLE])):
    frappe.set_user("Administrator")
    if not frappe.db.exists("User", user):
        frappe.get_doc({{"doctype": "User", "email": user, "first_name": user.split("@")[0], "send_welcome_email": 0, "enabled": 1,
                        "language": "zh", "time_zone": "Asia/Bangkok", "user_type": "System User",
                        "roles": [{{"role": "Desk User"}}, *({{"role": role}} for role in roles)]}}).insert(ignore_permissions=True)
    frappe.set_user({ADMIN!r})
    team.set_member_roles(user, roles=roles, companies=[co])
frappe.set_user({COLLEAGUE!r})
# 每次的凭证内容不同：同名同内容的私有文件会共用一个地址，看不出是谁的
slip = service.store_voucher("slip-{tag}.png", base64.b64decode({PIXEL!r}) + b"{tag}")
draft = service.create_draft(co, customer, [{{"docnum": {second!r}, "amount": "100"}}],
                             methods=[{{"prefix": "BB", "amount": "100", "voucher": slip["file"]}}], source="line")
queued = service.submit_web(co, customer, [{{"docnum": {first!r}, "amount": "600"}}], cash="600", request="own-{tag}")
frappe.db.commit()
frappe.set_user({COLLECTOR!r})
mine = service.create_draft(co, customer, [{{"docnum": {second!r}, "amount": "50"}}], cash="50", source="line")
frappe.db.commit()
print(json.dumps({{"draft": draft["name"], "queued": queued["name"], "mine": mine["name"], "slip": slip["file"], "url": slip["file_url"]}}))
""")
    return {**seeded, **made, "tag": tag, "cases": []}


def cleanup(lab, manifest, params):
    restore(lab, manifest, params)


def steps(params, camera_code=None):
    return [
        {"name": "列表", "js": JS + f"""
const page=await until(()=>pageOf('pearnly-collections'), 25000); await idle(); await sleep(500);
const listed=async params=>{{const out=await call('{API}api_collections',{{params:JSON.stringify(params),limit:200}});
  return {{names:out.items.map(r=>r.name),people:[...new Set(out.items.map(r=>r.collector))],total:out.total}};}};
const found=await listed({{}});
return {{rows: all('.list-row-container', page).length, text: page.innerText.includes('collector2'), found,
  search: await listed({{q:'{params["invoices"][0]}'}}), asked: await listed({{collector:'{COLLEAGUE}'}}),
  add: all('.page-actions .primary-action, .page-actions .btn-primary').length>0}};""", "shot": True},
        {"name": "地址打开同事的", "js": JS + f"""
frappe.set_route('pearnly-collections', '{params["draft"]}');
const said=await until(()=>all('.modal.show .msgprint').map(e=>e.textContent.trim()).join(' | '), 15000); await idle();
const form=!!(window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict&&cur_dialog.fields_dict.customer);
const shown=document.body.innerText.includes('{params["draft"]}');
for (let i=0; i<4 && all('.modal.show').length; i++) {{ if(window.cur_dialog) cur_dialog.hide(); $('.modal.show').modal('hide'); await sleep(400); }}
return {{said, form, shown}};""", "shot": True},
        {"name": "改并撤回自己的", "js": JS + f"""
frappe.set_route('pearnly-collections'); await sleep(500); await idle();
frappe.set_route('pearnly-collections', '{params["mine"]}');
const dialog=await until(()=>window.cur_dialog&&cur_dialog.display&&cur_dialog.fields_dict.cash&&cur_dialog, 20000);
if(!dialog) return {{error: 'own draft did not open: '+msg()}};
await dialog.set_values({{invoice_0: 40, cash: 40}}); dialog.get_primary_btn().click();
await until(()=>!dialog.display, 15000); await idle();
const saved=await call('{API}api_collection', {{name: '{params["mine"]}'}});
frappe.set_route('pearnly-collections'); await sleep(500);
frappe.set_route('pearnly-collections', '{params["mine"]}');
const again=await until(()=>window.cur_dialog&&cur_dialog!==dialog&&cur_dialog.display&&cur_dialog.fields_dict.cash&&cur_dialog, 20000);
if(!again) return {{error: 'own draft did not open again: '+msg()}};
again.get_secondary_btn().click(); await until(()=>!again.display, 15000); await idle();
const after=await call('{API}api_collection', {{name: '{params["mine"]}'}});
return {{total: saved.total, status: after.status}};"""},
    ]


def judge(params, results, camera_code=None):
    seen = {r.get("step"): r.get("value") or {} for r in results}
    page, other, own = seen.get("列表", {}), seen.get("地址打开同事的", {}), seen.get("改并撤回自己的", {})
    found = page.get("found") or {}
    return [
        {"case": "the page lists only the collector's own collections, the total counts only them", "seen": page,
         "ok": params["mine"] in (found.get("names") or []) and found.get("people") == [COLLECTOR] and found.get("total") == len(found["names"])
         and page.get("rows", 0) > 0 and page.get("text") is False and page.get("add") is True},
        {"case": "searching a colleague's invoice or asking for the colleague by name finds nothing",
         "seen": {k: page.get(k) for k in ("search", "asked")},
         "ok": (page.get("search") or {}).get("names") == [] and (page.get("asked") or {}).get("total") == 0},
        {"case": "a colleague's collection opened by its address says no permission and shows nothing of it", "seen": other,
         "ok": "没有权限" in str(other.get("said") or "") and other.get("form") is False and other.get("shown") is False},
        {"case": "the collector still edits and withdraws their own", "seen": own,
         "ok": float(own.get("total") or 0) == 40 and own.get("status") == "withdrawn"},
    ]


# 在容器里按各人的登录会话真发请求（同浏览器走的那一层），一人一份「看得到同事哪几笔」
REQUESTS = """
import requests
from io import BytesIO
base = "http://127.0.0.1:8000"
def send(sid, path, data=None, params=None):
    head = {"Host": SITE, "Cookie": "sid=" + sid, "Accept": "application/json"}
    return requests.request("POST" if data is not None else "GET", base + path, data=data, params=params, headers=head, timeout=120)
def rows(sid, doctype, fields, key, **more):
    got = send(sid, "/api/method/frappe.client.get_list", params={"doctype": doctype, "fields": json.dumps(fields), "limit_page_length": "0",
               **{k: v if isinstance(v, str) else json.dumps(v) for k, v in more.items()}})
    return sorted({NAMES[row[key]] for row in got.json()["message"] if row.get(key) in NAMES}) if got.status_code == 200 else got.status_code
out = {}
for who, sid in SIDS.items():
    api = "/api/method/pearnly_erp_portal.collection.api."
    one = lambda name, data: send(sid, api + name, {k: v if isinstance(v, str) else json.dumps(v) for k, v in data.items()}).status_code
    seen = out[who] = {}
    got = send(sid, api + "api_collections", {"params": "{}", "limit": "500"})
    seen["list"] = sorted({NAMES[row["name"]] for row in got.json()["message"]["items"] if row["name"] in NAMES}) if got.status_code == 200 else got.status_code
    seen["detail"] = [one("api_collection", {"name": DRAFT}), one("api_collection_card", {"name": DRAFT}), one("api_collection_card", {"name": QUEUED})]
    seen["slip"] = [send(sid, URL).status_code, one("api_collection_voucher_page", {"file": SLIP})]
    got = send(sid, api + "api_collections_export", {"params": "{}"})
    if got.status_code == 200 and got.content[:2] == b"PK":
        from openpyxl import load_workbook
        cells = {str(cell) for sheet in load_workbook(BytesIO(got.content)) for line in sheet.iter_rows(values_only=True) for cell in line}
        seen["export"] = sorted({NAMES[name] for name in NAMES if name in cells})
    else:
        seen["export"] = got.status_code
    seen["native"] = rows(sid, "ERP Collection", ["name"], "name")
    seen["native one"] = send(sid, "/api/method/frappe.client.get", params={"doctype": "ERP Collection", "name": DRAFT}).status_code
    seen["native children"] = [rows(sid, child, ["parent"], "parent", parent="ERP Collection") for child in ("ERP Collection Invoice", "ERP Collection Payment")]
    seen["native files"] = rows(sid, "File", ["attached_to_name"], "attached_to_name", filters={"attached_to_doctype": "ERP Collection"})
"""


def verify(lab, manifest, params, camera_code=None):
    site = manifest["site"]
    people = {"collector": COLLECTOR, "colleague": COLLEAGUE, "sees all": SEES_ALL, "admin": ADMIN, "no feature": NO_FEATURE,
              "purchase": "purchase@erp.regression", "sales": "sales@erp.regression"}
    sids = {who: lab.session(site, user) for who, user in people.items()}
    known = {"SITE": site, "NAMES": {params["draft"]: "draft", params["queued"]: "queued"}, "DRAFT": params["draft"], "QUEUED": params["queued"],
             "URL": params["url"], "SLIP": params["slip"],
             "SIDS": {who: sids[who] for who in ("collector", "colleague", "sees all", "admin", "no feature")}}
    given = "\n".join(f"{key} = {value!r}" for key, value in known.items())
    try:
        seen = lab.python(site, given + REQUESTS + "print(json.dumps(out))")
        files = _other_files(lab, site, params, {who: sids[who] for who in ("purchase", "sales", "admin")})
        acts = _acts(lab, site, params, sids)
    finally:
        for who, user in people.items():
            lab.drop(site, user, sids[who])
    everything = {"list": ["draft", "queued"], "detail": [200, 200, 200], "export": ["draft", "queued"], "native": ["draft", "queued"],
                  "native one": 200, "native children": [["draft", "queued"], ["draft"]], "native files": ["draft"]}
    nothing = {"list": [], "detail": [403, 403, 403], "slip": [403, 403], "export": [], "native": [], "native one": 403,
               "native children": [[], []], "native files": []}
    checks = [{"case": f"{who} gets nothing of the colleague's collections at any entry", "seen": seen.get("collector"),
               "ok": seen.get("collector") == nothing} for who in ("the collector",)]
    # 图片凭证没有「页图」（只给 PDF）：看得到的人过了权限、停在「无效文件」417
    checks += [{"case": f"{who} sees all of them at every entry", "seen": seen.get(who),
                "ok": {k: v for k, v in (seen.get(who) or {}).items() if k != "slip"} == everything and seen[who].get("slip") == [200, 417]}
               for who in ("colleague", "sees all", "admin")]
    checks.append({"case": "see all records alone, without the collections feature, opens nothing", "seen": seen.get("no feature"),
                   "ok": seen.get("no feature", {}).get("list") == 403 and seen["no feature"]["detail"] == [403, 403, 403]
                   and seen["no feature"]["slip"] == [403, 403] and seen["no feature"]["export"] == 403 and seen["no feature"]["native"] == []
                   and seen["no feature"]["native children"] == [[], []] and seen["no feature"]["native files"] == []})
    return checks + files + acts


def _other_files(lab, site, params, sids) -> list:
    """D-47 同类：主账号的采购单、销售单、收单记录各挂一个附件，采购员 / 销售员从原生文件列表列不出来（记录直接写库，测完删）。"""
    out = lab.python(site, f"""
import requests
SIDS, tag, co = {sids!r}, {params["tag"]!r}, {params["company"]!r}
kinds = {{"Purchase Document": {{}}, "ERP Sales Document": {{}}, "ERP LINE Intake": {{"direction": "purchase", "sent_by": {ADMIN!r}}}}}
frappe.set_user({ADMIN!r})
made, out = [], {{}}
try:
    for index, (doctype, extra) in enumerate(kinds.items()):
        doc = frappe.get_doc({{"doctype": doctype, "company": co, "status": "draft", **extra}})
        doc.name = "OWN-%s-%d" % (tag, index)
        doc.db_insert()
        made.append((doctype, doc.name))
        file = frappe.get_doc({{"doctype": "File", "file_name": "own-%s-%d.txt" % (tag, index), "is_private": 1, "content": "own %s %d" % (tag, index)}})
        file.insert(ignore_permissions=True)
        frappe.db.set_value("File", file.name, {{"attached_to_doctype": doctype, "attached_to_name": doc.name}})
        made.append(("File", file.name))
    frappe.db.commit()
    for who, sid in SIDS.items():
        out[who] = {{}}
        for doctype in kinds:
            got = requests.get("http://127.0.0.1:8000/api/method/frappe.client.get_list", timeout=60, headers={{"Host": {site!r}, "Cookie": "sid=" + sid}},
                               params={{"doctype": "File", "fields": json.dumps(["file_name"]), "limit_page_length": "0",
                                        "filters": json.dumps({{"attached_to_doctype": doctype, "file_name": ["like", "own-%s%%" % tag]}})}})
            out[who][doctype] = len(got.json()["message"]) if got.status_code == 200 else got.status_code
finally:
    frappe.set_user("Administrator")
    for doctype, name in reversed(made):
        if doctype == "File":
            frappe.delete_doc("File", name, ignore_permissions=True, force=True)
        else:
            frappe.db.delete(doctype, {{"name": name}})
    frappe.db.commit()
print(json.dumps(out))
""")
    staff = {who: out.get(who) for who in ("purchase", "sales")}
    return [{"case": "staff cannot list the files on a colleague's purchase, sales document or recognised document", "seen": staff,
             "ok": all(isinstance(row, dict) and set(row.values()) == {0} for row in staff.values())},
            {"case": "the owner account lists them", "seen": out.get("admin"), "ok": set((out.get("admin") or {}).values()) == {1}}]


def _acts(lab, site, params, sids) -> list:
    """动手：余额、改、撤回、LINE 按钮、CC 工具、刷新通知。"""
    first, second = params["invoices"]
    web = lab.python(site, f"""
import requests
SIDS = {sids!r}
def send(who, method, /, **data):
    got = requests.post("http://127.0.0.1:8000/api/method/{API}" + method, timeout=120, headers={{"Host": {site!r}, "Cookie": "sid=" + SIDS[who], "Accept": "application/json"}},
                        data={{k: v if isinstance(v, str) else json.dumps(v) for k, v in data.items()}})
    return got.status_code, (got.json().get("message") if got.status_code == 200 else got.text[:300])
co, customer = {params["company"]!r}, {params["customer"]!r}
def left(who):
    code, found = send(who, "api_collection_open_invoices", company=co, customer=customer)
    return [[row["docnum"], row["reserved"], row["available"]] for row in found["items"]] if code == 200 else code
out = {{"left": {{who: left(who) for who in ("collector", "sees all", "admin")}}}}
out["leaks"] = [word for word in ({params["queued"]!r}, {COLLEAGUE!r}) if word in json.dumps(send("collector", "api_collection_open_invoices", company=co, customer=customer))]
out["over"] = send("collector", "api_collection_submit", company=co, customer=customer, invoices=[{{"docnum": {first!r}, "amount": "500"}}], cash="500", request="own-over-{params["tag"]}")[0]
code, made = send("collector", "api_collection_submit", company=co, customer=customer, invoices=[{{"docnum": {first!r}, "amount": "400"}}], cash="400", request="own-rest-{params["tag"]}")
out["rest"] = [code, made.get("status") if isinstance(made, dict) else made]
out["colleague left"] = left("colleague")
lines = [{{"docnum": {second!r}, "amount": "90"}}]
slip = [{{"prefix": "BB", "amount": "90", "voucher": {params["slip"]!r}}}]
out["others edit"] = send("collector", "api_collection_save", name={params["draft"]!r}, version=1, invoices=lines, cash="0", methods=slip)[0]
out["others withdraw"] = [send("collector", "api_collection_withdraw", name=name)[0] for name in ({params["draft"]!r}, {params["queued"]!r})]
out["edit"] = []
for version, who in enumerate(("sees all", "admin"), 1):
    code, view = send(who, "api_collection_save", name={params["draft"]!r}, version=version, invoices=lines, cash="0", methods=slip)
    out["edit"].append([code, view.get("version") if isinstance(view, dict) else view, view.get("ready") if isinstance(view, dict) else None])
from pearnly_erp_portal.collection import push
told = []
frappe.publish_realtime = lambda event, message, user=None, **k: told.append(user)
push._live({params["draft"]!r})
out["told"] = sorted(user for user in told if user in ({COLLECTOR!r}, {COLLEAGUE!r}, {SEES_ALL!r}, {ADMIN!r}, {NO_FEATURE!r}))
from pearnly_erp_portal.collection import cc_tools
from pearnly_erp_portal.masters import cc_tools as filed
filed.filed = lambda *a, **k: co
for user in ({COLLECTOR!r}, {SEES_ALL!r}):
    frappe.set_user(user)
    recent = json.loads(cc_tools.recent({{"limit": 20}}))
    out.setdefault("cc", []).append({{"listed": sorted({{row["name"] for row in recent["collections"]}} & {{{params["draft"]!r}, {params["queued"]!r}}}) != [],
        "one": [json.loads(tool({{"collection": {params["draft"]!r}}})).get("reason") or "" for tool in (cc_tools.status, cc_tools.card)],
        "line": bool(cc_tools.note_withdraw({{"collection": {params["draft"]!r}}}))}})
frappe.set_user({COLLECTOR!r})
out["cc withdraw"] = json.loads(cc_tools.withdraw({{"collection": {params["draft"]!r}}})).get("reason")
print(json.dumps(out, default=str))
""")
    # 本人的 LINE 上点同事那两笔的按钮（编号是抄来的）：查看结果、撤回
    lines = line_events(lab, site, [["postback", f"a=col&s=res&n={params['queued']}"], ["postback", f"a=col&s=wd&n={params['queued']}&p=1&k=x"],
                                    ["postback", f"a=col&s=wd&n={params['draft']}"]])["events"]
    theirs = line_events(lab, site, [["postback", f"a=col&s=res&n={params['queued']}", COLLEAGUE_LINE]],
                         extra=f"LINES[{COLLEAGUE_LINE!r}] = {COLLEAGUE!r}")["events"]
    kept = lab.python(site, f"""
print(json.dumps(frappe.get_all("ERP Collection", filters={{"name": ["in", [{params["draft"]!r}, {params["queued"]!r}]]}}, fields=["name", "status", "collector"])))
""")
    done = lab.python(site, f"""
import requests
got = requests.post("http://127.0.0.1:8000/api/method/{API}api_collection_withdraw", timeout=60, data={{"name": {params["queued"]!r}}},
                    headers={{"Host": {site!r}, "Cookie": "sid=" + {sids["admin"]!r}, "Accept": "application/json"}})
print(json.dumps({{"code": got.status_code, "status": (got.json().get("message") or {{}}).get("status")}}))
""")
    said = [json.dumps(row["messages"], ensure_ascii=False) for row in lines]
    want = [[first, "600.00", "400.00"], [second, "0.00", "500.00"]]  # 草稿不占，放行了才占
    return [
        {"case": "what can still be collected counts the colleague's collections, the same number for everyone", "seen": web["left"],
         "ok": all(value == want for value in web["left"].values())},
        {"case": "the balance tells neither the colleague's record nor the colleague", "seen": web["leaks"], "ok": web["leaks"] == []},
        {"case": "collecting more than is left is refused, the rest goes through and then counts for the colleague",
         "seen": {k: web[k] for k in ("over", "rest", "colleague left")},
         "ok": web["over"] == 417 and web["rest"] == [200, "queued"] and [row[0] for row in web["colleague left"]] == [second]},
        {"case": "the collector cannot change or withdraw a colleague's", "seen": {k: web[k] for k in ("others edit", "others withdraw")},
         "ok": web["others edit"] == 403 and web["others withdraw"] == [403, 403]},
        {"case": "D-46: people who see everyone's change the colleague's draft that carries a transfer slip", "seen": web["edit"],
         "ok": web["edit"] == [[200, 2, True], [200, 3, True]]},
        {"case": "a status change is told only to people who see the collection", "seen": web["told"],
         "ok": web["told"] == sorted([COLLEAGUE, SEES_ALL, ADMIN])},
        {"case": "CC lists, reads, names and withdraws only the collector's own; someone who sees everyone's gets it", "seen": [web["cc"], web["cc withdraw"]],
         "ok": web["cc"] == [{"listed": False, "one": ["not_permitted"] * 2, "line": False}, {"listed": True, "one": ["", ""], "line": True}]
         and web["cc withdraw"] == "not_permitted"},
        {"case": "LINE buttons with a colleague's record number tell nothing and change nothing", "seen": said,
         "ok": all(params["queued"] not in text and "600" not in text and "flow collect" not in text for text in said)
         and not any(row["error"] for row in lines) and {row["name"]: row["status"] for row in kept} == {params["draft"]: "draft", params["queued"]: "queued"}},
        {"case": "the colleague's own View result still answers", "seen": [row["messages"] for row in theirs],
         "ok": bool(theirs[0]["messages"]) and not theirs[0]["error"]},
        {"case": "the owner account withdraws a colleague's released collection; whose it is stays recorded", "seen": [done, kept],
         "ok": done == {"code": 200, "status": "withdrawn"} and {row["collector"] for row in kept} == {COLLEAGUE}},
    ]
