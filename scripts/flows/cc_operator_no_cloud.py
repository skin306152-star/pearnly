"""流程用例：CC 代录不含云端 Express（用户 12-22：「云端那边也不做代录了……和mr.erp一样，切到代录不能选云端」），ERP、Cowork 同一份。

造数据（不连真 Express、不经模型）：一台电脑按云端主机的样子（心跳 ``link`` 报云端）报一本账套，建出这家公司、给它建一段直写对话。

页面上（点法同 `cc_operator_no_mrerp.py`）：直写选得到这家；带着它切到代录 → 清掉、草稿没有它；代录里点「公司」→ 没有「云端 Express」标签、
搜它没有结果；直接调接口建代录对话被拒、说「云端 Express 账套暂不支持代录」；切回直写照样选得到。
库里：再来一台本地电脑给同一家报另一本账套 → 代录里这家选得到了、可选账套只有本地那本（直写两本都有）、新代录对话默认就是本地那本、点名要云端
那本被拒；早先选着云端那本的代录对话不出业务、不收文件、不交单，都带原因，改选本地那本就能办。

cleanup 删对话、任务、电脑与账套行（ERP 建出的公司由流程框架收尾时删）。
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cc_operator_no_mrerp as base  # noqa: E402
from cowork_office_writer import SEED as COWORK_SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL  # noqa: E402

TITLE = "CC 代录选不到云端 Express：账套全在云端的公司切到代录清掉、弹窗没有它也没有「云端 Express」标签、接口拒并说原因；另有本地账套的只列本地的；直写不受影响"
SAID = "云端 Express 账套暂不支持代录"
ERP_TAX = "0994000777104"  # 编造

ERP_SEED = f'''
from pearnly_core.cc_desktop import books, devices
def report(label, code, uid, cloud):
    """一台电脑报一本这家公司的账套；``cloud``：按云端主机上的 CC 那样报连接类型。"""
    made = devices.register(device_key="flow-cloud-" + label + "-" + frappe.generate_hash(length=32), device_name="flow cloud " + label)["device"]
    frappe.db.set_value("Pearnly CC Device", made, {{"last_seen_at": devices.now(), "companion_version": "1.12.49", "link_kind": "cloud" if cloud else ""}}, update_modified=False)
    year = frappe.utils.today()[:4]
    books.replace(made, [{{"path": "D:\\\\FLOW" + code, "company": "Flow Cloud " + TAG, "tax_id": {ERP_TAX!r}, "branch": "00000", "writable": True,
                           "period_start": year + "-01-01", "period_end": year + "-12-31", "uid": uid + TAG}}], devices.now())
    frappe.db.commit()
    return made
'''
# Cowork：公司由 BASE 建好（Flow Operator Co）；电脑按心跳真实入口报（同 `cowork_office_writer.py`），云端那台改连接类型
COWORK_MORE = f'''
def local_book():
    """一台本地电脑在同一条连接上另报一本这家公司的账套。"""
    made = credentials._register_device(conn_name, "express", {base._user("cowork")!r}, uuid4().hex, uuid4().hex, "flow local", False)
    frappe.db.commit()
    machine = credentials.authenticate(made["token"])
    year = frappe.utils.today()[:4]
    heartbeat._receive(machine, {{"account_set": "FLOWOP2", "express_root": "D:\\\\FLOWOP2",
        "account_sets": [{{"code": "FLOWOP2", "name": "Flow operator local", "path": "FLOWOP2", "root": "D:\\\\FLOWOP2", "uid": "f10f0069-00000002",
                           "writable": True, "company": "Flow Operator Co", "tax_id": "0994000777001", "branch": "00000",
                           "period_start": year + "-01-01", "period_end": year + "-12-31"}}],
        "catalog": {{"products": [], "customers": [], "suppliers": []}}, "max_payload_version": 99}})
    frappe.db.set_value("Cowork CC Desktop Device", credentials.device_id(machine.credential_id), "label", {LABEL!r}, update_modified=False)
    frappe.db.commit()
'''


def prepare(lab, manifest):
    product, site, tag = manifest.get("product", "erp"), manifest["site"], "nc" + uuid.uuid4().hex[:6]
    user = base._user(product)
    params = {"tag": tag, "product": product, "cases": []}
    lab.python(site, f'frappe.db.set_value("User", {user!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    try:
        if product == "cowork":
            made = lab.python(site, CLEANUP + COWORK_SEED + f"""
tokens = {{}}
machine = computer([{user!r}])
frappe.db.set_value({"Cowork CC Desktop Device"!r}, machine["device"], "link_kind", "cloud", update_modified=False)
frappe.db.commit()
print(json.dumps({{"company": company["id"], "connection": conn["name"], "title": frappe.db.get_value("Cowork Company", company["id"], "title")}}))
""")
        else:
            made = lab.python(site, f"TAG = {tag!r}\nfrappe.set_user({user!r})\n" + ERP_SEED + f"""
from pearnly_erp_portal.masters import cc_service
report("cloud", "C", "vsn:c10d/", True)
made = cc_service.create("", {ERP_TAX!r} + ":00000")
frappe.db.commit()
name = made.get("id") or made.get("company") or made.get("name")
print(json.dumps({{"company": name, "title": frappe.db.get_value("ERP Company", name, "company_name")}}))
""")
        params.update(made)
        params.update(lab.python(site, f"""
from pearnly_core.assistant import sessions
frappe.set_user({user!r})
chat = sessions.create(project={made["company"]!r}, period=frappe.utils.today()[:7])["id"]
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": chat}}, "title", {tag!r})
frappe.db.commit()
print(json.dumps({{"chat": chat}}))
"""))
    except Exception:
        cleanup(lab, manifest, params)
        raise
    return params


steps = base.steps


def judge(params, results, camera_code=None):
    by = {r.get("step"): r.get("value") or {} for r in results}
    direct, moved, picker, api, again = (by.get(name) or {} for name in ("直写选这家", "带着它切到代录", "代录里选公司", "直接调接口", "切回直写再选"))
    said = base._said(api.get("body"))
    return [
        {"case": "直写：选得到这家账套全在云端的公司，菜单有采购、销售", "seen": direct,
         "ok": bool(direct.get("ok")) and {"purchase", "sales"} <= set(direct.get("keys") or [])},
        {"case": "正选着它切到代录：公司清掉，下巴回到没选公司，草稿没有它", "seen": moved,
         "ok": moved.get("mode") == "operator" and (moved.get("chin") or {}).get("chosen") is False
         and params["company"] not in moved.get("draft", params["company"])},
        {"case": "代录侧栏：这家的对话照列，组头没有「＋」", "seen": moved.get("side"), "ok": moved.get("side") == {"group": True, "plus": False}},
        {"case": "代录里选公司：没有「云端 Express」标签，搜这家没有结果", "seen": picker,
         "ok": not picker.get("error") and "云端 Express" not in (picker.get("tabs") or []) and bool(picker.get("empty"))
         and not any(params["title"] in row for row in picker.get("rows") or [])},
        {"case": "名单接口：代录不给这家，直写照给", "seen": {k: api.get(k) for k in ("operator", "chat")},
         "ok": not (api.get("operator") or {}).get("mine", True) and (api.get("chat") or {}).get("mine") is True},
        {"case": f"直接建这家的代录对话被拒，说「{SAID}」", "seen": {"status": api.get("status"), "said": said[:300]},
         "ok": int(api.get("status") or 0) >= 400 and SAID in said},
        {"case": "切回直写：照样选得到这家", "seen": again, "ok": bool(again.get("ok")) and again.get("mode") == "chat"},
    ]


def verify(lab, manifest, params, camera_code=None):
    is_cowork, user = params["product"] == "cowork", base._user(params["product"])
    if is_cowork:
        more = (f"conn_name = {params['connection']!r}\nfrom uuid import uuid4\nfrom pearnly_cowork.companion import credentials, heartbeat\n"
                + COWORK_MORE + "local_book()\n")
    else:
        more = f"TAG = {params['tag']!r}\n" + ERP_SEED + 'report("local", "L", "vsn:10ca1/", False)\n'
    out = lab.python(manifest["site"], f"""
from pearnly_core.assistant import guided, ledger, sessions
from pearnly_core.assistant.guide import run
from pearnly_core.express_operator import products
frappe.set_user({user!r})
frappe.local.lang = "zh"
""" + more + f"""
frappe.local.cache = {{}}
company, tag, month = {params["company"]!r}, {params["tag"]!r}, frappe.utils.today()[:7]
def refused(call):
    try:
        call()
        return ""
    except frappe.ValidationError as error:
        frappe.db.rollback()
        frappe.clear_messages()
        return str(error)
both = [item["id"] for item in sessions.ledger_options(company, month)["options"]]
mine = sessions.ledger_options(company, month, mode="operator")
cloud = next((item for item in both if item not in [option["id"] for option in mine["options"]]), "")
seen = {{"both": both, "mine": mine, "cloud": cloud, "off": products.unavailable(company, frappe.session.user),
        "picked": refused(lambda: sessions.create(project=company, period=month, mode="operator", ledger=cloud))}}
made = sessions.create(project=company, period=month, mode="operator")
frappe.db.commit()
seen["fresh"] = frappe.db.get_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "project_ledger")
seen["offered"] = guided.offered_for(made["id"])["operator"]
# 早先选着云端那本的代录对话
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["id"]}}, "project_ledger", cloud)
frappe.db.commit()
seen["old"] = {{"offered": guided.offered_for(made["id"])["operator"], "start": refused(lambda: run.start(made["id"], "purchase")),
               "upload": products.intake(company, "a.png", b"x", tag, task=made["task"]),
               "submit": products.submit(company, [tag], {{"id": made["task"], "task": made["task"]}}, "", None)}}
seen["repick"] = [ledger.choose(made["id"], seen["fresh"])["status"], guided.offered_for(made["id"])["operator"]]
frappe.db.commit()
sessions.delete(made["id"])
frappe.db.commit()
print(json.dumps(seen, default=str))
""")
    old, need = out["old"], {"purchase", "sales"}
    return [
        {"case": "再有一本本地账套：这家代录里能选，只列本地那本、默认就是它；直写两本都有", "seen": {k: out[k] for k in ("both", "mine", "off", "fresh", "offered")},
         "ok": out["off"] == "" and len(out["both"]) == 2 and len(out["mine"]["options"]) == 1
         and out["fresh"] == out["mine"]["default"] == out["mine"]["options"][0]["id"] and need <= set(out["offered"])},
        {"case": "点名要云端那本建代录对话：拒绝并说原因", "seen": out["picked"], "ok": bool(out["cloud"]) and SAID in out["picked"]},
        {"case": "早先选着云端那本的代录对话：不出业务、开引导被拒、不收文件、不交单，都带原因", "seen": old,
         "ok": not need & set(old["offered"]) and SAID in old["start"] and old["upload"] == {"accepted": False, "code": "operator_cloud"}
         and old["submit"] == [{"doc_id": params["tag"], "status": "failed", "reason": "operator_cloud"}]},
        {"case": "改选本地那本：业务出来了", "seen": out["repick"], "ok": out["repick"][0] == "set" and need <= set(out["repick"][1])},
    ]


def cleanup(lab, manifest, params):
    user = base._user(params["product"])
    lab.python(manifest["site"], f"""
from pearnly_core.assistant import sessions
from pearnly_core.express_operator import tasks
frappe.set_user({user!r})
for name in frappe.get_all(tasks.DOCTYPE, filters={{"company": {params.get("company", "-")!r}}}, pluck="name", limit_page_length=20):
    frappe.db.set_value(tasks.DOCTYPE, name, "status", "stopped")
for sid in frappe.get_all("Pearnly Assistant Session", filters={{"project": {params.get("company", "-")!r}}}, pluck="session_id", limit_page_length=20):
    sessions.delete(sid)
frappe.db.commit()
print("{{}}")
""")
    if params["product"] == "cowork":
        lab.python(manifest["site"], CLEANUP + f"""
cleanup()
frappe.db.delete("Cowork CC Desktop Device", {{"label": {LABEL!r}}})
frappe.db.commit()
print("{{}}")
""")
        return
    lab.python(manifest["site"], f"""
from frappe.utils import now_datetime
from pearnly_core.cc_desktop import books
for device in frappe.get_all("Pearnly CC Device", filters={{"device_label": ["like", "flow cloud %"], "retired_at": ["is", "not set"]}}, pluck="name"):
    books.replace(device, [], now_datetime())
    frappe.db.set_value("Pearnly CC Device", device, {{"retired_at": now_datetime(), "token_digest": None}}, update_modified=False)
frappe.db.commit()
print("{{}}")
""")
