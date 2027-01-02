"""「上传与导入」三档真跑的补充（性能与量大第 2 类）：文件夹录入、对账、代录任务里的上传状态。

用法、输出与边界同 `scale_imports.py`（同一个入口、同一种 `SCALE {json}`）：

    ../env/bin/python /workspace/scripts/perf/scale_intake.py cowork.regression.localhost --case folder --rows 1000

- ``folder``：一条任务名下已登记 n 份文件时，一台假电脑（真签发的机器令牌）做一次同步、登记一份、传完一份、取一份结果表格。
- ``recon_bank``：n 行的两份表，建对账、读结果页、改完重算。
- ``uploads`` / ``erp_uploads``：一个代录任务里传过 n 份（上限 1,000）时读一次上传状态。交识别走产品真入口，识别本身不跑、不花钱。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sys
from pathlib import Path
from unittest import mock
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "flows"))

import scale_imports as base  # noqa: E402
from scale_imports import case, sheet  # noqa: E402

import frappe  # noqa: E402
from seed_big_company import insert  # noqa: E402

USER = "admin@cowork.regression"
# 识别受理要的站点配置（同流程用例 `cc_guide_composer_lib`）：凭据是占位的，只排队、不会真识别、不花钱；只在本进程里生效
OCR_CONFIG = {"pearnly_cowork_ocr_environment": {"OCR_LLM_BACKEND": "vertex"}, "pearnly_cowork_ocr_policy": {"mode": "economy"},
              "pearnly_ocr_credentials": "/nonexistent/flow-placeholder.json", "pearnly_ocr_budget_redis": "redis://redis:6379/6"}


def company_kit() -> dict:
    """代录流程的共用造数（连接、账套、公司、识别好的单）：同一段代码在本进程里跑一次。"""
    from cowork_operator_lib import BASE, CLEANUP

    kit = {"frappe": frappe, "json": json}
    exec(CLEANUP + BASE, kit)  # noqa: S102 - 仓库里流程用例自己的造数片段
    return kit


def png(tag) -> bytes:
    """每份内容都不同的小图。"""
    from PIL import Image

    out = io.BytesIO()
    Image.frombytes("RGB", (12, 12), (hashlib.sha512(tag.encode()).digest() * 7)[:432]).save(out, "PNG")
    return out.getvalue()


@case("cowork")
def folder(n, tag, meter, share=0):
    from pearnly_cowork.companion import credentials, http_auth
    from pearnly_cowork.folder_intake import access, contracts, machine, pump

    kit = company_kit()
    conn = kit["conn"]["name"]
    token = credentials.issue(conn, uuid4().hex)["token"]
    frappe.db.commit()
    context = credentials.authenticate(token)
    frappe.db.commit()
    device = credentials.device_id(context.credential_id)
    rule = access.write(frappe.get_doc({
        "doctype": access.RULE, "title": tag, "workspace": kit["ws"], "connection": conn, "reader": conn, "reader_device": device,
        "rule_owner": USER, "enabled": 1, "account_set_key": "FLOWOP", "account_label": tag, "direction": "purchase",
        "posting_kind": "service", "root_id": "a" * 64, "folder": tag, "run_day": 0, "run_time": "22:00", "run_request": 0}))
    done = kit["recognized"](f"{tag}-1")
    now = frappe.utils.now()
    names = [contracts.entry_key(rule.name, f"{tag}\\{i:06d}.png", hashlib.sha256(f"{tag}{i}".encode()).hexdigest()) for i in range(n)]
    insert(f"tab{access.FILE}", ["name", "creation", "modified", "owner", "modified_by", "docstatus", "input_key", "rule", "connection", "reader_device",
                                 "relpath", "filename", "byte_size", "sha256", "actor", "state", "route", "histories_json", "workbook_revision",
                                 "registered_at", "finished_at"],
           [[name, now, now, USER, USER, 0, name, rule.name, conn, device, f"{tag}\\{i:06d}.png", f"{i:06d}.png", 1000,
             hashlib.sha256(f"{tag}{i}".encode()).hexdigest(), USER, "done", "inline", json.dumps([done]), 1, now, now] for i, name in enumerate(names)])

    def call(label, fn, **body):
        with mock.patch.object(http_auth, "current_request", lambda operation="": (context, body)), mock.patch.object(pump, "kick", lambda: None):
            frappe.set_user(USER)
            answer = meter(label, fn)
            frappe.db.commit()
        if not answer["ok"]:
            raise SystemExit(f"{label}: {answer}")
        return answer

    # 协议一次最多问 500 份在途、报 50 条运行记录、根目录下 2,000 个文件夹：文件再多也分多次来
    seen = call("sync", machine.sync, version="1.0.0", device="perf", watch=names[:contracts.MAX_WATCH], rule_pending={rule.name: n},
                roots=[{"id": "a" * 64, "label": "perf", "folders": [f"{tag}\\{i:04d}" for i in range(min(n, contracts.MAX_FOLDERS))]}],
                runs=[{"rule": rule.name, "run_key": uuid4().hex, "trigger": "manual", "found": n, "new_files": 1, "skipped": 0, "upload_failed": 0,
                       "scanned": True} for _ in range(min(50, n))], notices_after=0)
    content = base.photo(2)
    begun = call("begin", machine.begin, rule=rule.name, relpath=f"{tag}\\new.jpg", filename="new.jpg",
                 sha256=hashlib.sha256(content).hexdigest(), byte_size=len(content))
    finished = call("finish", machine.finish, entry=begun["entry"], content=base64.b64encode(content).decode())
    book = call("workbook", machine.workbook_file, entry=names[0], history=done)
    return {"files": frappe.db.count(access.FILE, {"rule": rule.name}), "rules": len(seen["rules"]), "entries": len(seen["entries"]),
            "route": begun.get("route"), "state": finished["state"], "workbook_bytes": len(base64.b64decode(book["content"]))}


def day(i, n) -> str:
    return f"{1 + i * 30 // n:02d}/06/2569"


def both(n, tag):
    """银行：每 10 行里 8 行两边对得上，1 行只在对账单、1 行只在总账。金额各不相同，同线上一家公司一个月的样子。"""
    left, right, balance, ledger = [["วันที่", "รายการ", "ถอนเงิน", "ฝากเงิน", "ยอดคงเหลือ"], ["01/06/2569", "ยกมา", "", "", 1000.0]], \
        [["วันที่", "เลขที่เอกสาร", "คำอธิบาย", "เดบิต", "เครดิต", "คงเหลือ", "รหัสบัญชี"]], 1000.0, 1000.0
    for i in range(n):
        amount, inward = round(100 + i * 1.37, 2), i % 3 != 0
        if i % 10 != 8:
            balance = round(balance + (amount if inward else -amount), 2)
            left.append([day(i, n), f"TRX {tag} {i:05d}", "" if inward else amount, amount if inward else "", balance])
        if i % 10 != 9:
            ledger = round(ledger + (amount if inward else -amount), 2)
            right.append([day(i, n), f"GL{i:05d}", f"TRX {tag} {i:05d}", amount if inward else "", "" if inward else amount, ledger, "1112-01"])
    return left, right


def recompute(meter, kind, task):
    """结果页：第一次打开（现算一次并存）、再打开、改了一格重算。"""
    from pearnly_cowork.recon_center import sheets

    shown = meter("open", sheets.load, kind, task)
    frappe.db.commit()
    meter("reopen", sheets.load, kind, task)
    frappe.db.commit()
    again = meter("recalc", sheets.recalc, kind, task, json.dumps(shown["inputs"], default=str))
    return len(json.dumps(again, default=str))


@case("cowork")
def recon_bank(n, tag, meter, share=0):
    from pearnly_cowork.access import scope
    from pearnly_cowork.files import service as files
    from pearnly_cowork.pearnly_cowork.doctype.cowork_bank_reconciliation import cowork_bank_reconciliation as controller

    home = scope.default_workspace()
    left, right = both(n, tag)
    sources = [files.create(home, name, sheet(rows[0], rows[1:]), uuid4().hex)["name"]
               for name, rows in ((f"STM BBL {tag}.xlsx", left), (f"GL {tag}.xlsx", right))]
    frappe.db.commit()
    made = meter("create", controller.create_from_sources, home, tag, uuid4().hex, *sources, gl_account_code="1112-01")
    frappe.db.commit()
    return {"rows": made and made["row_count"], "matched": made and made["summary"]["matched_count"],
            "reply_bytes": made and recompute(meter, "bank", made["name"])}


def handed_in(n, tag, meter, company, period):
    """一个代录任务里传过 n 份：逐份走产品的收单真入口（只排队，识别不跑），再读状态。"""
    from pearnly_core.assistant import sessions
    from pearnly_core.express_operator import api, products, tasks

    frappe.conf.update(OCR_CONFIG)
    made = sessions.create(project=company, period=period, mode="operator")
    frappe.db.commit()
    rows = []
    from pearnly_core.execution import budget

    wide = {**budget.config(), "pending": 100000, "tenant_pending": 100000}  # 排队名额放宽：这里量的是读状态，不是排队
    with mock.patch.object(frappe, "enqueue", lambda *a, **k: None), mock.patch.object(budget, "config", lambda: wide):
        for i in range(n):
            key = f"{tag}-{i}"
            sent = products.intake(company, f"{key}.png", png(key), key, task=made["task"])
            rows.append({"request_key": key, "source": sent.get("source") or "", "filename": f"{key}.png", "size": 500,
                         "batch": sent.get("name") or sent.get("batch"), "uploaded_at": frappe.utils.now_datetime()})
            frappe.db.commit()
    doc = tasks._own(made["task"], for_update=True)
    for row in rows:
        doc.append("uploads", row)
    tasks._save(doc)
    frappe.db.commit()
    return made["task"], [row["batch"] for row in rows], api


@case("cowork")
def uploads(n, tag, meter, share=0):
    kit = company_kit()
    task, batches, api = handed_in(n, tag, meter, kit["company"]["id"], kit["period"])
    queued = meter("queued", api.task_uploads, task)
    history = kit["recognized"](f"{tag}-1")
    # 识别完：每份一张单（直接改库，识别不跑）
    for i in range(0, len(batches), 500):
        frappe.db.sql("UPDATE `tabCowork OCR Batch` SET phase='saved', history_records=%s WHERE name IN %s", (json.dumps([history]), batches[i:i + 500]))
    frappe.db.commit()
    done = meter("done", api.task_uploads, task)
    one = meter("one", api.task_uploads, task, json.dumps(batches[:1]))
    return {"queued": len(queued["uploads"]), "done": sum(row["state"] == "done" for row in done["uploads"]), "one": len(one["uploads"])}


@case("erp")
def erp_uploads(n, tag, meter, share=0):
    company, _places = base.erp_company()
    task, batches, api = handed_in(n, tag, meter, company, frappe.utils.today()[:7])
    queued = meter("queued", api.task_uploads, task)
    one = meter("one", api.task_uploads, task, json.dumps(batches[:1]))
    return {"queued": len(queued["uploads"]), "states": sorted({row["state"] for row in queued["uploads"]}), "one": len(one["uploads"])}


if __name__ == "__main__":
    base.main()
