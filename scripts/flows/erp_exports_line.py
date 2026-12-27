"""流程用例：从 LINE 小窗打开的网页点导出（D-73，12-24）。小窗不存下载，所以：行数少的也不当场给文件；做好后弹窗只写文件名和「下载」，
不说「已准备好」；点下去开一个签名地址（签名在 # 后面，不进服务器日志）。

之后当成没登录的手机浏览器：小页面打得开、凭签名取得到文件（取完仍没登录）、每次有访问记录；超过次数、改过一位的取不到。
LINE 真会不会跳到手机浏览器要真机看，这里只核开出去的地址。
"""
from __future__ import annotations

from desk_list import ACTION, CONFIRM_EXPORT, IDLE
from erp_lib import company, ensure_documents

TITLE = "从 LINE 打开的网页点导出 → 弹窗「下载」→ 手机浏览器凭签名取"
AGENT = " Line/26.20.0 LIFF"
USER = "admin@erp.regression"


def prepare(lab, manifest):
    ensure_documents(lab, manifest)
    return {}


def steps(params, camera_code=None):
    return [{"name": "导出", "shot": True, "js": IDLE + ACTION + """
await idle(); const until=async(fn,ms)=>{for(let t=0;t<ms;t+=250){const v=fn(); if(v) return v; await new Promise(r=>setTimeout(r,250));} return null;};
const opened=[]; window.open=(...a)=>{opened.push(a); return {};}; const saved=[]; const real=HTMLAnchorElement.prototype.click;
HTMLAnchorElement.prototype.click=function(){if(this.download||/exports/.test(this.href)){saved.push(this.href);return;} return real.apply(this,arguments);};
if(!await action('导出')) return {error:'no export'};
""" + CONFIRM_EXPORT + """
const box=await until(()=>[...document.querySelectorAll('.modal.show')].find(e=>/xlsx/.test(e.innerText)),60000); if(!box) return {error:'no dialog'};
await new Promise(r=>setTimeout(r,600)); const text=box.innerText.replace(/\\s+/g,' ').trim(), alerts=[...document.querySelectorAll('.desk-alert')].map(e=>e.innerText.trim()).join('|');
box.querySelector('.btn-modal-primary').click(); HTMLAnchorElement.prototype.click=real;
// 切走再回来：先换一个新地址（隔开 1 秒以上，到期时刻不同），再点就是新的
await new Promise(r=>setTimeout(r,1500)); document.dispatchEvent(new Event('visibilitychange')); await new Promise(r=>setTimeout(r,1500)); await idle();
box.querySelector('.btn-modal-primary').click();
// 当场就做好的文件（物料导入模板）从 LINE 来也是一份导出
const spot=await (await fetch('/api/method/pearnly_erp_portal.products.service.api_import_template',{method:'POST',headers:{'X-Frappe-CSRF-Token':frappe.csrf_token}})).json();
return {text, alerts, opened, saved, spot: spot.message?.export_job||''};"""}]


def judge(params, results, camera_code=None):
    seen = (results[0].get("value") if results else None) or {}
    url, target = (seen.get("opened") or [["", ""]])[0][:2]
    before, _hash, token = url.partition("#")
    return [
        {"case": "the dialog has the file name and Download; nothing says the file is ready and nothing is saved on the spot", "seen": seen,
         "ok": "purchase.xlsx" in str(seen.get("text")) and "下载" in str(seen.get("text")) and "已准备好" not in str(seen.get("text")) + str(seen.get("alerts"))
         and seen.get("saved") == []},
        {"case": "Download opens the phone's own browser; the part the server logs carries no signature", "seen": [before, target],
         "ok": target == "_blank" and "/pearnly-download?openExternalBrowser=1" in before and len(token) == 108 and token.split(".")[0] not in before},
        {"case": "coming back to the page renews the address", "seen": [row[0] for row in seen.get("opened") or []],
         "ok": len(seen.get("opened") or []) == 2 and seen["opened"][0][0].partition(".")[0] == seen["opened"][1][0].partition(".")[0]
         and seen["opened"][0][0] != seen["opened"][1][0]},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
from pearnly_erp_portal.masters import company as companies
frappe.set_user({USER!r})
companies.set_active_company({company(manifest)!r})
frappe.db.commit()
print(json.dumps({{"ok": True}}))
""")


def verify(lab, manifest, params, camera_code=None):
    site = manifest["site"]
    out = lab.python(site, f"""
import requests
from pearnly_core.exports import link
from pearnly_erp_portal.masters import company as companies
from frappe.deferred_insert import save_to_db
frappe.set_user({USER!r})
spot = frappe.get_all("Pearnly Export", filters={{"user": {USER!r}, "status": "done", "build_method": ["like", "%.given"]}}, pluck="name", order_by="creation desc", limit_page_length=1)[0]
job = frappe.get_all("Pearnly Export", filters={{"user": {USER!r}, "status": "done", "build_method": ["not like", "%.given"]}}, pluck="name", order_by="creation desc", limit_page_length=1)[0]
token = link.make(job)["url"].split("#")[1]
wrong = token[:-1] + ("0" if token[-1] != "0" else "1")
def get(path, token="", **headers):
    return requests.get("http://127.0.0.1:8000" + path, headers={{"Host": {site!r}, "Cookie": link.COOKIE + "=" + token, **headers}}, timeout=60)
page = get(link.PAGE)
api = "/api/method/pearnly_core.exports.api.fetch"
out = {{"page": [page.status_code, link.COOKIE + "=" in page.text, "{{{{" in page.text], "wrong": get(api, wrong).status_code, "none": get(api).status_code,
       "right": [], "who": ""}}
for _time in range(link.LIMIT + 1):
    got = get(api, token)
    out["right"].append([got.status_code, got.content[:2] == b"PK"])
    out["who"] = got.cookies.get("user_id") or out["who"]
# 公司写在签名里：在甲公司做的，切到乙之后旧地址取不到、新地址不给（请求头带甲也不行）；切回来照常。后台做的、当场做好的一样
A, B = {company(manifest)!r}, frappe.get_all("ERP Company", filters={{"is_active": 1, "name": ["!=", {company(manifest)!r}]}}, pluck="name", limit_page_length=1)[0]
def use(company):
    companies.set_active_company(company)
    frappe.db.commit()
def fresh(name):
    try:
        return link.make(name)["url"].split("#")[1]
    except frappe.PermissionError as error:
        return "refused: " + str(error)
real, out["company"] = link.time.time, {{}}
for kind, name in (("queued", job), ("spot", spot)):
    link.time.time = lambda: real() + 60  # 与上面那几个地址的到期时刻不同：各有各的次数
    mine = fresh(name)
    before = get(api, mine)
    use(B)
    after, header, again = get(api, mine), get(api, mine, **{{"X-Pearnly-Company": A}}), fresh(name)
    use(A)
    link.time.time = lambda: real() - link.LIFE - 5
    old = fresh(name)
    link.time.time = real
    out["company"][kind] = [before.status_code, before.content[:2] == b"PK", after.status_code, header.status_code, again, get(api, mine).status_code, get(api, old).status_code]
frappe.set_user("Administrator")
save_to_db()
frappe.db.commit()
out["noted"] = frappe.db.count("Access Log", {{"reference_document": job, "file_type": "link download", "user": {USER!r}}})
out["limit"] = link.LIMIT
print(json.dumps(out))
""")
    return [
        {"case": "the page opens without signing in and has its values filled in", "saved": out["page"], "ok": out["page"] == [200, True, False]},
        {"case": "the address gives the file a few times, then no more; a changed or missing signature gives nothing",
         "saved": out, "ok": out["right"] == [[200, True]] * out["limit"] + [[403, False]] and out["wrong"] == out["none"] == 403},
        {"case": "the phone's browser is still nobody afterwards, and every download is noted (two more for the company check below)", "saved": out,
         "ok": out["who"] in ("", "Guest") and out["noted"] == out["limit"] + 2},
        {"case": "the address belongs to the company the file was made in: after switching it gives nothing and no new one is made, a request header does not help; back again it works; an old one has expired",
         "saved": out["company"], "ok": set(out["company"]) == {"queued", "spot"} and all(
             row[:4] == [200, True, 403, 403] and row[4].startswith("refused: ") and row[5:] == [200, 403] for row in out["company"].values())},
    ]
