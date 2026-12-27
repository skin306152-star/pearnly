"""流程用例共用（不是流程，不登记）：打好了导出包再收窄权限，拿原来的任务号还取不取得到（D-66，12-23）。

在实验站点的容器里跑：发起导出用正式接口（只把「当场给文件的行数上限」在这个进程里调成 0，让它走后台），后台任务真做完；
收窄用团队管理的正式函数；取文件按本人自己的登录会话真发请求（同浏览器走的那一层）。
"""
from __future__ import annotations

CODE = """
import io, re, subprocess, sys, time, zipfile
import requests
def login(user=None):
    # 会话：与页面同一个建法；每种情形各建一个，停用账号会把它清掉
    found = subprocess.run([sys.executable, "/workspace/scripts/smoke/session.py", SITE, user or PERSON], capture_output=True, text=True).stdout
    return next(line.split()[1] for line in found.splitlines() if line.startswith("SID "))
def send(method, **params):
    return requests.get("http://127.0.0.1:8000/api/method/pearnly_core.exports.api." + method, params=params, timeout=120,
                        headers={"Host": SITE, "Cookie": "sid=" + SID, "Accept": "application/json"})
def ask(method, held=False, **args):
    # 发起：本人身份、正式接口；没有就是这次没排后台，直接报出来
    frappe.set_user(PERSON)
    # held：只登记、不排队，由调用方之后再做（后台还没轮到它的那一段）
    frappe.local.conf.pearnly_export_sync_rows = 0
    real = frappe.enqueue
    if held:
        frappe.enqueue = lambda *a, **k: None
    try:
        found = frappe.get_attr(method)(**args)
        frappe.db.commit()
        if found is None or found.get("export_empty"):  # 一行都没有：当场给了空表，或按弹窗里的条件一条都没有，不排后台
            return "empty"
        job = found["export_job"]
    except (frappe.ValidationError, frappe.PermissionError) as error:
        frappe.db.rollback()
        return "refused: " + str(error)[:120]
    finally:
        frappe.enqueue = real
        frappe.set_user("Administrator")
    if held:
        return job
    until = time.time() + 120
    while time.time() < until and frappe.db.get_value("Pearnly Export", job, "status") in ("queued", "running"):
        frappe.db.commit()
        time.sleep(0.5)
    return job
def text(content):
    # Excel、CSV 与凭证包：包里的 Excel 取出来读，图按文件名
    if content[:2] != b"PK":
        return content.decode("utf-8-sig")
    pack = zipfile.ZipFile(io.BytesIO(content))
    names = pack.namelist()
    if "xl/workbook.xml" not in names:
        inner = [name for name in names if name.endswith(".xlsx")]
        return " ".join(names) + text(pack.read(inner[0]))
    from openpyxl import load_workbook
    return " ".join(str(cell) for sheet in load_workbook(io.BytesIO(content)) for line in sheet.iter_rows(values_only=True) for cell in line)
def fetch(job):
    # 页面先查状态、再开下载地址；两样都记
    if not re.fullmatch("[0-9a-f]{32}", job):
        return job
    state, got = send("status", job=job), send("download", job=job)
    body = state.json()
    said = body["message"]["status"] if state.status_code == 200 else " ".join(json.loads(row).get("message", "") for row in json.loads(body.get("_server_messages") or "[]"))
    if got.status_code != 200:
        return {"status": state.status_code, "said": said[:120], "download": got.status_code, "has": []}
    inside = text(got.content)
    return {"status": state.status_code, "said": said, "download": 200, "has": [word for word in WORDS if word in inside]}
"""

__all__ = ["CODE"]
