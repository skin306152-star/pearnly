"""流程用例：整页打开代录会话的链接（``/assistant?c=op_<任务号>``）——要落在代录模式、那段代录对话里，地址仍带 ``?c=``。

12-03 窗口 5 拼车实测：页面停在代录对话里，原地址整页重载后落到直写首页（地址变成 ``/assistant``、侧栏是直写列表），
再点「代录」才回到那段对话。``cc.deep-link-attach`` 只测直写会话的链接，代录 ``op_`` 会话的链接没有流程守着。

判据：打开后地址仍是 ``?c=<那段代录会话>``；左上「代录」是当前模式；页面不是新对话首页（没有问候语）。verify 删掉任务（连会话）。
"""
from __future__ import annotations

import json
import uuid

from cc_lib import JS

TITLE = "CC 整页打开代录会话的链接（?c=op_…）：落在代录模式那段对话，地址仍带 ?c=，不落到直写首页"
READY = "document.readyState === 'complete' && !!document.querySelector('textarea.aui-composer-input')"


def _admin(site):
    return "admin@cowork.regression" if site.startswith("cowork") else "admin@erp.regression"


def prepare(lab, manifest):
    site = manifest["site"]
    admin = _admin(site)
    lab.python(site, f'frappe.db.set_value("User", {admin!r}, "language", "zh")\nfrappe.db.commit()\nprint("{{}}")')
    tag = "odl" + uuid.uuid4().hex[:6]
    company = manifest.get("company") or manifest["companies"][0]
    out = lab.python(site, f"""
from pearnly_core.express_operator import tasks
frappe.set_user({admin!r})
made = tasks.create({company!r}, frappe.utils.today()[:7])
frappe.db.set_value("Pearnly Assistant Session", {{"session_id": made["session_id"]}}, "title", {tag!r})
frappe.db.commit()
print(json.dumps({{"session": made["session_id"], "task": made["name"]}}))
""")
    return {**out, "tag": tag, "admin": admin, "cases": []}


def steps(params, camera_code=None):
    session, tag = json.dumps(params["session"]), json.dumps(params["tag"])
    return [
        # 窗口 5 那段已经发过话：先在这段代录对话里说一句（实验室假智能体回话），再原地址整页重载
        {"name": "在代录对话里说一句", "js": JS +
         f"await until(()=>new URLSearchParams(location.search).get('c')==={session},60); "
         f"const said=await say({tag}+' 你好'); "
         f"const bubble=await until(()=>qa('[data-role=\"user\"]').some(e=>e.innerText.includes({tag})),80); "
         "return {said, bubble, url: location.search};"},
        {"name": "原地址整页重载", "js": "setTimeout(()=>location.reload(),50); return true;", "wait_ms": 5000},
        {"name": "打开后停在哪", "shot": True, "file": "1-opened", "js": JS +
         # 打开链接要等侧栏第一页、取单段会话，再切模式切对话：给足时间再看
         f"await until(()=>new URLSearchParams(location.search).get('c')==={session},60); await sleep(4000); "
         "const pressed=b=>!!b&&b.getAttribute('aria-checked')==='true'; "
         "const op=document.querySelector('[data-slot=\"cc-mode-switch\"] [data-mode=\"operator\"]'), "
         "chat=document.querySelector('[data-slot=\"cc-mode-switch\"] [data-mode=\"chat\"]'); "
         "return {url: location.search, operator: pressed(op), chat: pressed(chat), "
         f"said: qa('[data-role=\"user\"]').some(e=>e.innerText.includes({tag})), "
         "greeting: /早上好|下午好|晚上好/.test(document.body.innerText.slice(0,2000))};"},
    ]


def judge(params, results, camera_code=None):
    seen = next((r.get("value") or {} for r in results if r.get("step") == "打开后停在哪"), {})
    here = (seen.get("url") or "").find("c=" + params["session"]) >= 0
    return [
        {"case": "the address still points at the operator conversation after opening", "seen": seen, "ok": here},
        {"case": "the page is in operator mode, not on the direct-write home", "seen": seen,
         "ok": seen.get("operator") is True and seen.get("chat") is not True and seen.get("said") is True
         and seen.get("greeting") is not True},
    ]


def verify(lab, manifest, params, camera_code=None):
    site = manifest["site"]
    got = lab.python(site, f"""
from pearnly_core.express_operator import tasks
frappe.set_user({params['admin']!r})
tasks.delete({params['task']!r})
frappe.db.commit()
print(json.dumps({{"gone": not frappe.db.exists("Pearnly Assistant Session", {{"session_id": {params['session']!r}}})}}))
""")
    return [{"case": "the task and its conversation were removed", "saved": got, "ok": got.get("gone") is True}]
