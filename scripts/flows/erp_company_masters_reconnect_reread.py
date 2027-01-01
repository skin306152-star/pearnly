"""流程用例：账套服务器断开又重连时，ERP 主档同步在重连后补读一次（12-17 D6，`docs/work/2026-12-17-ledger-watch-d6.md`）。

照测试机 1 白天模拟的时序在实验栈里走一遍（不经页面，同 CC 桌面版心跳报变化后服务端做的事）：备一台在线的 CC 桌面版电脑、它够得到
的一份账套和一家接 Express 的公司。断开那一刻电脑报「全部」→ `live` 照常 `masters.kick` 发起一次整套读；重连后又报「全部」，
此时那次读还挂着 → 只记「读完再来一轮」；那次读失败（服务器不在时读不出）→ 每分钟推进收尾失败时消费这笔、排回队里 → 下一次推进
发出新的读取。再让新的那次也失败、期间没有新的变化 → 停在失败，不再发（只补一次、不空转）。
用完删掉电脑、账套、公司与这几件请求。
"""
from __future__ import annotations

import json
import random

from lab_year import YEAR_END

TITLE = "ERP 主档同步：断开时那次读失败、读的期间又报了变化，失败收尾后补读一次且只一次（12-17 D6）"


def prepare(lab, manifest):
    tag = f"{random.Random().randint(0, 0xFFFFFF):06X}"
    tax = "01055" + "".join(str(random.Random().randint(0, 9)) for _ in range(8))
    return lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
from pearnly_core.cc_desktop import devices, documents
# 在线：有密钥、最近 3 分钟报到过（`devices.peers`；表里时间存 UTC，用 `devices.now`）
device = documents.new(documents.DEVICE, "PCD-RECO{tag}", {{"device_label": "RECO {tag}", "token_digest": "reco-{tag}",
                                                          "companion_version": "1.12.27", "last_seen_at": devices.now()}})
documents.new(documents.BOOK, frappe.generate_hash(length=20), {{"device": device.name, "book_key": "reco-{tag}",
              "label": "บริษัท ต่อใหม่ {tag} จำกัด", "company": "บริษัท ต่อใหม่ {tag} จำกัด", "tax_id": {tax!r},
              "branch": "00000", "path": "S:/ACC/{tag}/2026", "root": "S:", "period_start": "2026-01-01",
              "period_end": {YEAR_END!r}, "writable": 1}})
company = frappe.get_doc({{"doctype": "ERP Company", "company_name": "บริษัท ต่อใหม่ {tag} จำกัด", "tax_id": {tax!r},
                          "branch": "00000", "is_active": 1, "express_enabled": 1}}).insert(ignore_permissions=True)
frappe.db.commit()
print(json.dumps({{"tag": "{tag}", "company": company.name, "device": device.name}}))
""")


def steps(params, camera_code=None):
    return []  # 没有页面：心跳报变化与每分钟推进都在服务端，全在 verify 里按顺序调


def judge(params, results, camera_code=None):
    return []


def verify(lab, manifest, params, camera_code=None):
    got = lab.python(manifest["site"], f"""
from pearnly_core.cc_desktop import devices, documents
from pearnly_erp_portal.express import masters
company, book = {params['company']!r}, "reco-{params['tag']}"
def requests():
    return frappe.get_all(documents.REQUEST, filters={{"book_key": book}}, fields=["name", "status"], order_by="requested_at asc")
def fail_open():
    for row in requests():
        if row.status in ("requested", "leased"):
            frappe.db.set_value(documents.REQUEST, row.name, {{"status": "failed", "code": "ERR_ACCOUNT_UNREADABLE",
                                                               "completed_at": devices.now()}})
def state():
    return frappe.db.get_value("ERP Company", company, "express_sync_state")
seen = {{}}
seen["disconnect"] = masters.kick(company); frappe.db.commit()            # 断开那一刻的「全部」：发起读取
first = [row.name for row in requests()]
seen["reconnect"] = masters.kick(company); frappe.db.commit()             # 重连后的「全部」：那次还挂着，只记下
seen["dirty"] = bool(frappe.cache.get_value(masters.DIRTY_KEY + company))
fail_open(); frappe.db.commit()                                             # 断开那次读失败
masters.advance(); frappe.db.commit()
seen["after_fail"] = state(); seen["dirty_after"] = bool(frappe.cache.get_value(masters.DIRTY_KEY + company))
masters.advance(); frappe.db.commit()
seen["reread"] = state()
# 同一请求号再发起时旧的那件被换掉（`requests.create`）：看是不是一件新的、在等电脑领
seen["reread_requests"] = [{{"new": row.name not in first, "status": row.status}} for row in requests()]
fail_open(); frappe.db.commit()                                             # 补读那次也失败、期间没有新变化
masters.advance(); frappe.db.commit()
masters.advance(); frappe.db.commit()
seen["final"] = state(); seen["final_requests"] = [row.status for row in requests()]
print(json.dumps(seen, default=str))
""")
    return [
        {"case": "断开时发起读取、重连时只记「读完再来一轮」", "saved": got,
         "ok": got["disconnect"] == "reading" and got["reconnect"] == "reading" and got["dirty"]},
        {"case": "那次读失败收尾时排回队里、记号消费掉", "saved": got,
         "ok": got["after_fail"] == "queued" and not got["dirty_after"]},
        {"case": "下一次推进发出新的读取（补读）", "saved": got,
         "ok": got["reread"] == "reading" and got["reread_requests"] == [{"new": True, "status": "requested"}]},
        {"case": "补读也失败、没有新变化：停在失败，不再发", "saved": got,
         "ok": got["final"] == "failed" and got["final_requests"] == ["failed"]},
    ]


def cleanup(lab, manifest, params):
    lab.python(manifest["site"], f"""
frappe.set_user("Administrator")
company = {params.get('company', '')!r} or "-"
for doctype in ("ERP Warehouse", "ERP POS Terminal", "ERP Express Choice"):
    frappe.db.delete(doctype, {{"company": company}})
frappe.db.delete("ERP Company", {{"name": company}})
frappe.db.delete("Pearnly CC Request", {{"book_key": "reco-{params.get('tag', '-')}"}})
frappe.db.delete("Pearnly CC Book", {{"device": {params.get('device', '')!r} or "-"}})
frappe.db.delete("Pearnly CC Device", {{"name": {params.get('device', '')!r} or "-"}})
frappe.cache.delete_value("erp-express-dirty:" + company)
frappe.db.commit()
print("{{}}")
""")
