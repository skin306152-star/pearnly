"""流程用例：Cowork 走后台的对账导出打好之后，取消「看全部记录」就不再给；什么都没变照样给（D-66，12-23；与 ERP 同一处判断）。

`reconall@`（对账岗位 + 看全部记录）导出同事（管理员）的银行对账与收款对账各一份，取消勾选后拿原来的任务号取：取不到，再导也导不出同事的。
"""
from __future__ import annotations

from exports_narrowed_lib import CODE

TITLE = "Cowork 对账导出打好之后取消「看全部记录」：原来那份不再给"
PERSON, ADMIN = "reconall@cowork.regression", "admin@cowork.regression"


def prepare(lab, manifest):
    return {"tasks": {kind: rows[0]["name"] for kind, rows in manifest["recon_colleague"].items() if rows}}


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_core.exports import service
from pearnly_cowork.team import service as team
frappe.set_user({ADMIN!r})
team.set_member_roles({PERSON!r}, roles=sorted(set(frappe.get_roles({PERSON!r})) & set(team.menu.roles()) | {{"Cowork All Records"}}))
frappe.set_user("Administrator")
frappe.db.set_value("Pearnly Export", {{"user": {PERSON!r}}}, "expires_at", "2020-01-01 00:00:00", update_modified=False)
service.sweep()
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")


def steps(params, camera_code=None):
    return [{"name": "打开", "js": "for(let k=0;k<80&&!document.querySelector('.page-head .page-title');k++) await new Promise(r=>setTimeout(r,250)); return true;"}]


def judge(params, results, camera_code=None):
    return [{"case": "the dataset has a colleague's bank and income reconciliation", "seen": params["tasks"], "ok": set(params["tasks"]) == {"bank", "income"}}]


def verify(lab, manifest, params, camera_code=None):
    site = manifest["site"]
    seen = lab.python(site, f"""
from pearnly_cowork.team import service as team
SITE, PERSON, WORDS = {site!r}, {PERSON!r}, []
""" + CODE + f"""
held = set(frappe.get_roles(PERSON)) & set(team.menu.roles())
def give(roles):
    frappe.set_user({ADMIN!r})
    team.set_member_roles(PERSON, roles=sorted(roles))
    frappe.set_user("Administrator")
def packs():
    return {{kind: ask(f"pearnly_cowork.reconciliation.{{kind}}_recon_api.export", task_id=task, lang="zh") for kind, task in {params["tasks"]!r}.items()}}
give(held | {{"Cowork All Records"}})
SID = login()
made = packs()
out = {{"kept": {{kind: fetch(job) for kind, job in made.items()}}}}
give(held - {{"Cowork All Records"}})
out["gone"] = {{kind: fetch(job) for kind, job in made.items()}}
out["again"] = packs()
print(json.dumps(out, ensure_ascii=False))
""")
    return [
        {"case": "nothing changed: the colleague's two workbooks are given", "seen": seen["kept"],
         "ok": len(seen["kept"]) == 2 and all(isinstance(row, dict) and row["status"] == row["download"] == 200 for row in seen["kept"].values())},
        {"case": "all records taken away: neither is given, and it says to export again", "seen": seen["gone"],
         "ok": len(seen["gone"]) == 2 and all(isinstance(row, dict) and row["download"] == 403 and "权限已变更，请重新导出" in row["said"]
                                              for row in seen["gone"].values())},
        {"case": "exporting the colleague's again is refused", "seen": seen["again"], "ok": all("refused" in str(row) for row in seen["again"].values())},
    ]
