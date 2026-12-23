"""流程辅助（在实验栈站点里跑，``/workspace/scripts/flows``）：假识别对同一份票按次序给几份不同的读法，用来验「首读漏、再读一次」这类。

实验栈没有识别进程，也不接识别服务：这里在同一个进程里起一个只听本机的假模型，把识别的真代码（转正、渲染、自检、分段、再读、
产品转换、计费判断、入库）从入口跑到底，只有「模型看图」是假的。0 花费、不连外网。改过的配置、环境变量、模块变量用完全部还原。
"""
import contextlib
import hashlib
import io
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import frappe

sys.path.insert(0, "/workspace/scripts/scenarios")
import ocr_stub  # noqa: E402  读法怎么回成模型的流式回答，与 scenarios 同一份
import real_run_preflight  # noqa: E402  两个产品「已配置识别」要的合成配置

SELLER = "0105546015062"  # 编造（过校验位）
KEY = "sk-ant-regression-lab-" + "0" * 24


def reading(tag, number, kind, buyer=None):
    """一张印着税额的采购票：税前 1,500、税 105、合计 1,605。``buyer``：``(名称, 税号)``，None = 没读到买方。"""
    name, tax = buyer or (None, None)
    empty = dict.fromkeys(("due_date", "buyer_branch", "buyer_address", "buyer_branch_text", "buyer_customer_no", "discount", "wht_rate", "wht_amount",
                           "payment_method", "payment_received", "cash_amount", "change_amount", "notes"))
    return {"doc_kind": kind, "entry": "enter", "copy_marking": "none", "uncertain": [], "documents": [{
        **empty, "page": 1, "invoice_number": number, "date": frappe.utils.nowdate(), "date_raw": None, "seller_name": f"Flow twice {tag}",
        "seller_tax": SELLER, "seller_branch": "00000", "seller_address": "1 Flow Road", "seller_branch_text": None, "buyer_name": name,
        "buyer_tax": tax, "currency": "THB", "price_mode": "exclusive", "subtotal": "1500.00", "vat": "105.00", "total": "1605.00",
        "marked_cancelled": False, "lines": [{"code": None, "barcode": None, "description": f"ค่าบริการ {tag}", "qty": "1", "unit": None,
                                              "unit_price": "1500.00", "discount": None, "amount": "1500.00"}]}]}


def picture(text):
    """一张内容各不相同的图（同一内容会被当成同一份票）。"""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (900, 1200), "white")
    draw = ImageDraw.Draw(image)
    for i, value in enumerate(hashlib.sha256(text.encode()).digest()):
        left, top = 40 + (i % 8) * 100, 60 + (i // 8) * 250
        draw.rectangle((left, top, left + 20 + value // 4, top + 150), fill=(value, 255 - value, value * 3 % 256))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


@contextlib.contextmanager
def model(rounds, product):
    """假模型：第几次识别请求就回 ``rounds`` 的第几份，回完了还要读就报错。``with`` 里拿到的列表 = 每次读用的型号。"""
    from pearnly_core.claude_ocr import client

    asked, left = [], list(rounds)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body["model"])
            data = ocr_stub.stream(body["model"], left.pop(0)) if left else b'{"type":"error","error":{"type":"invalid_request_error","message":"no reading left"}}'
            self.send_response(200 if data.startswith(b"event") else 400)
            self.send_header("Content-Type", "text/event-stream" if data.startswith(b"event") else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conf = {**real_run_preflight.OCR_CONFIG[product], "pearnly_ocr_engine": "claude", "pearnly_ocr_budget_redis": frappe.conf.get("redis_queue")}
    env = {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}", "PEARNLY_ANTHROPIC_API_KEY": KEY, "PEARNLY_CLAUDE_OCR_URL": ""}
    try:
        with mock.patch.dict(os.environ, env), mock.patch.dict(frappe.local.conf, conf), \
                mock.patch.object(client, "_direct", None):
            yield asked
    finally:
        server.shutdown()
        server.server_close()


def erp(company, user, tag, cases):
    """ERP LINE 收单：上传的图片从识别任务的入口（`intake.run`）读完、停在可编辑。→ ``{case: {intake, asked}}``。"""
    from pearnly_erp_portal.integrations import intake

    own = frappe.db.get_value("ERP Company", company, ["company_name", "tax_id"])
    out = {}
    for case, (kind, found) in cases.items():
        number, line = f"TWICE-{case}-{tag}", f"U-flow-twice-{case}-{tag}"
        file = intake._store(picture(number), f"{number}.jpg")
        doc = frappe.get_doc({"doctype": intake.DOCTYPE, "status": intake.QUEUED, "direction": "purchase", "sent_by": user, "line_user_id": line,
                              "language": "zh", "media_type": "image", "source": "line", "received_at": frappe.utils.now(), "company": company,
                              "party": "@doc", "is_paid": 0, "item_kind": "service", "source_file": file.file_url, "source_file_name": file.name,
                              "file_hash": hashlib.sha256(number.encode()).hexdigest()}).insert(ignore_permissions=True)
        frappe.db.commit()
        rounds = [reading(tag, number, kind), reading(tag, number, kind, own if found else None)]
        with model(rounds, "erp") as asked, mock.patch.object(intake.line_binding, "user_of", return_value=user), \
                mock.patch.object(intake.line_out, "deliver"), mock.patch.object(intake.line_out, "reply"):
            ended = intake.run(doc.name, line)
        frappe.set_user(user)
        out[case] = {"intake": doc.name, "number": number, "asked": len(asked), "ended": ended}
    return out


def cowork(workspace, user, tag, cases):
    """Cowork 录入：上传 → 交识别 → 识别任务（`execution.work.run`，识别进程跑的就是它）→ 票存进识别记录。→ ``{case: {record, asked}}``。"""
    from pearnly_core.execution import work
    from pearnly_cowork.files import service as files
    from pearnly_cowork.ocr.execution import service

    own = frappe.db.get_value("Cowork Workspace", workspace, ["display_name", "tax_id"])
    out = {}
    for case, (kind, found) in cases.items():
        number = f"TWICE-{case}-{tag}"
        rounds = [reading(tag, number, kind), reading(tag, number, kind, own if found else None)]
        with model(rounds, "cowork") as asked:
            source = files.create(workspace, f"{number}.jpg", picture(number), f"src-{case}-{tag}", None)
            batch = service.submit(source["name"] if isinstance(source, dict) else source.name, f"ocr-{case}-{tag}", direction="purchase")
            frappe.db.commit()
            work.run(frappe.db.get_value(service.access.DOCTYPE, batch["name"], "work_name"))
            frappe.set_user(user)
            frappe.db.rollback()
            detail = service.detail(batch["name"])
        records = [row["name"] if isinstance(row, dict) else row for row in detail.get("history_records") or []]
        out[case] = {"record": records[0] if records else None, "number": number, "asked": len(asked), "state": [detail["state"], detail.get("last_code")]}
    return out
