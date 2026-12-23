"""流程用例：Cowork 取电脑日志只认「是不是管理员」（12-23，生产三个 Cowork 站点 `cc-logs.py list` 都报没有权限）。

`scripts/production/cc-logs.py` 以 Administrator 跑，它的权限是框架给的、库里没有角色行；原来列电脑借「连接」页的列表，按连接逐条核人
就被拒。同 ERP：核过管理员就列本站启用的连接上的全部电脑。

造数据：一条在用的 Express 连接（使用名单里只有录入员）上两台电脑、另有一台已移除，一条停用的连接上一台电脑。没有真的 CC 桌面版：
电脑登记、来领、交日志走各自的正式入口。没有页面步骤，核：
- Administrator、主账号：列得出那两台；发起、查状态、下载都行；已移除的、停用连接上的不列；
- 录入员、没有录入岗位的员工、停用了的主账号：列、发起都按没有权限拒；别人发起的那份谁也查不了、下不了；
- 「连接」页的列表（`rules.computers`）仍按各人的岗位与连接使用授权：Administrator 照旧被拒，录入员、主账号看到的不变。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cowork_office_writer import DEVICES, SEED  # noqa: E402
from cowork_operator_lib import CLEANUP, LABEL  # noqa: E402

TITLE = "Cowork 取电脑日志只认是不是管理员：没有角色行的 Administrator 能列、能取、能下载；员工与停用账号照旧拒；「连接」页各人看到的不变"
ADMIN, INTAKE, OTHER = "admin@cowork.regression", "intake@cowork.regression", "stocktake@cowork.regression"
LEFT = "flow-logs-left@cowork.regression"

DROP = f'''
def drop_people():
    if frappe.db.exists("User", {LEFT!r}):
        frappe.db.delete("Has Role", {{"parent": {LEFT!r}}})
        frappe.db.delete("User", {{"name": {LEFT!r}}})
    frappe.db.delete({DEVICES!r}, {{"label": {LABEL!r}}})
    frappe.db.commit()
'''

CHECK = f'''
import base64, hashlib
from pearnly_cowork.companion import request_service
from pearnly_cowork.folder_intake import agent, logs_api, rules
tokens = {{}}
def on(connection):
    """这条连接上来一台开着的电脑（带版本，取日志要 1.12.27 起）。"""
    conn["name"], kept = connection, conn["name"]
    made = computer([{ADMIN!r}], uid="f10f0070-0000" + uuid4().hex[:4])
    agent.remember(connection, roots=[], version="1.12.49", device="FLOW-PC", reader_device=made["device"])
    conn["name"] = kept
    return made
first, second, removed = on(conn["name"]), on(conn["name"]), on(conn["name"])
credentials.remove_device(removed["device"])
frappe.db.commit()
off = connections.configure(ws, "express", uuid4().hex, {LABEL!r}, conf, users=[{ADMIN!r}])
stopped = on(off["name"])
frappe.db.set_value("Cowork ERP Connection", off["name"], "enabled", 0)
frappe.db.set_value("Cowork ERP Connection", conn["name"], {{"all_members": 0, "allowed_users": json.dumps([{INTAKE!r}])}})
frappe.get_doc({{"doctype": "User", "email": {LEFT!r}, "first_name": "left", "enabled": 0, "send_welcome_email": 0,
                "roles": [{{"role": "Cowork Admin"}}]}}).insert(ignore_permissions=True)
frappe.db.commit()
names = {{first["device"]: "first", second["device"]: "second", removed["device"]: "removed", stopped["device"]: "stopped"}}
machines = {{first["device"]: first["machine"], second["device"]: second["machine"]}}
def asked(call):
    try:
        return call()
    except frappe.PermissionError:
        frappe.clear_messages()
        return "refused"
    except frappe.DoesNotExistError:
        frappe.clear_messages()
        return "missing"
def rows(found):
    return found if isinstance(found, str) else [[names.get(row["id"], "?"), bool(row["online"]), bool(row["can_remove"])] for row in found]
def fetched(made):
    """电脑来领、交一份日志（正式入口 `lease_next` / `complete`），发起人再查状态、下载。"""
    if isinstance(made, str) or not made.get("request"):
        return made if isinstance(made, str) else made.get("reason")
    user = frappe.session.user
    machine = machines[frappe.db.get_value(request_service.REQUEST, made["request"], "target_device")]
    job = (request_service.lease_next(machine, {{"kinds": ["companion_logs"], "version": "1.12.49"}}) or {{}}).get("request") or {{}}
    content = b"PK flow"
    request_service.complete(machine, {{"request": made["request"], "handle": job.get("handle"), "ok": True, "offset": 0, "final": True,
        "content": base64.b64encode(content).decode(), "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "meta": {{}}}})
    frappe.db.commit()
    frappe.set_user(user)
    return {{"status": asked(lambda: logs_api.status(made["request"])["status"]), "bytes": asked(lambda: logs_api.taken(made["request"])[0] == content),
            "request": made["request"]}}
out, mine = {{}}, ""
for who in ("Administrator", {ADMIN!r}, {INTAKE!r}, {OTHER!r}, {LEFT!r}):
    frappe.set_user(who)
    out[who] = {{"page": rows(asked(rules.computers)), "logs": rows(asked(logs_api.computers))}}
    frappe.db.commit()
    out[who]["got"] = fetched(asked(lambda: logs_api.start(first["device"], 24)))
    if isinstance(out[who]["got"], dict):
        mine = mine or out[who]["got"].pop("request")
        out[who]["got"].pop("request", None)
    else:
        out[who]["others"] = [asked(lambda: logs_api.status(mine)), asked(lambda: logs_api.taken(mine))] if mine else None
    frappe.db.commit()
frappe.set_user({ADMIN!r})
out["gone"] = [asked(lambda: logs_api.start(removed["device"], 24)), asked(lambda: logs_api.start(stopped["device"], 24))]
print(json.dumps(out, default=str))
'''


def prepare(lab, manifest):
    return {"seen": lab.python(manifest["site"], CLEANUP + DROP + "drop_people()\n" + SEED + CHECK), "cases": []}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], CLEANUP + DROP + "drop_people()\nprint(json.dumps(cleanup()))\n")


def steps(params, camera_code=None):
    return []  # 没有页面：各人各走一遍在 prepare 里做完，verify 判


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    seen = params["seen"]
    out = []
    for who in ("Administrator", ADMIN):
        got = seen[who]
        out.append({"case": f"{who}：列得出在用连接上的两台，已移除的、停用连接上的不列；发起、查状态、下载都行", "saved": got,
                    "ok": sorted(row[0] for row in got["logs"]) == ["first", "second"] and got["got"] == {"status": "done", "bytes": True}})
    for who in (INTAKE, OTHER, LEFT):
        got = seen[who]
        out.append({"case": f"{who}：列、发起都拒，别人发起的那份查不了、下不了", "saved": got,
                    "ok": got["logs"] == "refused" and got["got"] == "refused" and set(got["others"]) <= {"refused", "missing"}})  # 停用的主账号还带着角色：回「没有这条」
    out.append({"case": "已移除的电脑、停用连接上的电脑发起不了", "saved": seen["gone"], "ok": seen["gone"] == ["refused", "refused"]})
    page = {who: seen[who]["page"] for who in (ADMIN, INTAKE, OTHER, LEFT, "Administrator")}
    shown = lambda rows: sorted(map(tuple, rows)) if isinstance(rows, list) else rows
    out.append({"case": "「连接」页各人看到的不变：主账号（不在使用名单上）与录入员看到两台、只有主账号能移除，其余的人没有权限", "saved": page,
                "ok": shown(page[ADMIN]) == [("first", True, True), ("second", True, True)]
                and shown(page[INTAKE]) == [("first", True, False), ("second", True, False)]
                and {page[OTHER], page[LEFT], page["Administrator"]} == {"refused"}})
    return out
