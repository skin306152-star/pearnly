#!/usr/bin/env python3
"""Claude 识别路线（ADR-022）接入三个产品：站点侧客户端、ERP 转换、Cowork 结果结构（录入、表格文件、对账三类文档）、
DMS 身份证分支。
不连 Frappe 站点、不联网（假 frappe / 假 Anthropic）；在生产镜像里跑（要 pydantic、Pillow、pymupdf）。"""
import io
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal", "pearnly_dms"):
    sys.path.insert(0, str(ROOT / "apps" / app))


class Deferred(Exception):
    def __init__(self, reason="capacity", delay=5):
        super().__init__(reason)
        self.reason, self.delay = reason, delay


CHECKPOINTS = {}


def stub_frappe():
    frappe = types.ModuleType("frappe")
    frappe.conf = {}
    frappe.flags = types.SimpleNamespace()
    frappe._ = lambda text, *a: text
    frappe.whitelist = lambda *a, **k: (lambda fn: fn)
    frappe.logger = lambda *a, **k: types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None,
                                                             error=lambda *a, **k: None)
    frappe.log_error = lambda *a, **k: None
    sys.modules["frappe"] = frappe
    errors = types.ModuleType("pearnly_core.execution.errors")
    errors.Deferred = Deferred
    errors.Uncertain = type("Uncertain", (Exception,), {})
    errors.QueueFull = type("QueueFull", (Exception,), {})

    class Refused(Exception):
        def __init__(self, code, detail=""):
            super().__init__(code)
            self.code, self.detail = code, detail
    errors.Refused = Refused
    sys.modules["pearnly_core.execution.errors"] = errors
    work = types.ModuleType("pearnly_core.execution.work")

    def checkpoint(key, state=None, body=None):
        if state is None:
            return CHECKPOINTS.get(key)
        CHECKPOINTS[key] = {"state": state, "body": body}
        return CHECKPOINTS[key]
    work.checkpoint = checkpoint
    sys.modules["pearnly_core.execution.work"] = work
    import pearnly_core.execution as execution
    execution.errors, execution.work = errors, work
    return frappe


frappe = stub_frappe()
from pearnly_core.claude_ocr import client  # noqa: E402

GOOD_TAX = "0105546015062"


def jpeg():
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (3000, 1000), "white").save(buffer, "JPEG")
    return buffer.getvalue()


def voucher(*docs, kind="tax_invoice", entry="enter"):
    return {"doc_kind": kind, "entry": entry, "copy_marking": "none", "documents": list(docs), "uncertain": []}


def doc(page=1, **kw):
    base = {"page": page, "invoice_number": "IV001", "date": "2026-05-01", "date_raw": "01/05/69", "due_date": None,
            "seller_name": "ผู้ขาย", "seller_tax": GOOD_TAX, "seller_branch": "00000", "seller_address": None,
            "buyer_name": "ผู้ซื้อ", "buyer_tax": "0105548082417", "buyer_branch": "00003", "buyer_address": None,
            "currency": "THB", "price_mode": "exclusive", "subtotal": "100.00", "discount": None, "vat": "7.00",
            "total": "107.00", "wht_rate": None, "wht_amount": None, "payment_method": None, "payment_received": None,
            "cash_amount": None, "change_amount": None, "notes": None,
            "lines": [{"description": "น้ำแข็ง", "code": "A1", "barcode": None, "item_type": "goods", "qty": "2",
                       "unit": "ถุง", "unit_price": "50.00", "discount": None, "discount_percent": None, "amount": "100.00",
                       "vat_rate": "7"}]}
    base.update(kw)
    return base


def outcome(read, stages=("claude-haiku-5-5",)):
    return {"read": read, "stages": [{"model": m, "seconds": 2.0, "usd": 0.001, "stop_reason": "end_turn",
                                      "usage": {"input_tokens": 10, "output_tokens": 5}} for m in stages],
            "escalated": len(stages) > 1, "why": [], "usd": 0.001 * len(stages), "seconds": 2.0 * len(stages), "where": "oracle"}


class Client(unittest.TestCase):
    def setUp(self):
        frappe.conf.clear()
        CHECKPOINTS.clear()

    def test_engine_choice(self):
        self.assertEqual(client.engine(), "google")
        frappe.conf["pearnly_ocr_engine"] = "Claude"
        self.assertTrue(client.uses_claude())
        frappe.conf["pearnly_ocr_engine"] = "gemini"
        self.assertEqual(client.engine(), "google")

    def test_prepare_shrinks_to_2000(self):
        from PIL import Image
        [(media, data)] = client.prepare([(jpeg(), "image/jpeg")])
        self.assertEqual(media, "image/jpeg")
        self.assertEqual(max(Image.open(io.BytesIO(data)).size), 2000)

    def test_remote_then_checkpoint(self):
        env = {"PEARNLY_CLAUDE_OCR_URL": "https://203.0.113.1:8443", "PEARNLY_CLAUDE_OCR_TOKEN": "t",
               "PEARNLY_CLAUDE_OCR_CERT_SHA256": "ab" * 32}
        answer = types.SimpleNamespace(status_code=200, json=lambda: outcome(voucher(doc())))
        with patch.dict("os.environ", env), patch("requests.Session.post", autospec=True, return_value=answer) as post:
            first = client.read("voucher", [(jpeg(), "image/jpeg")])
            second = client.read("voucher", [(jpeg(), "image/jpeg")])
        self.assertEqual(post.call_count, 1)  # 第二次从断点取，不重复付费
        # 自签证书只认钉死的指纹：默认的 CA 校验会把甲骨文的证书拒掉（10-18 闸门实测），必须关掉、只留指纹
        self.assertFalse(post.call_args.args[0].verify)
        self.assertEqual((first["where"], second["where"]), ("oracle", "checkpoint"))
        self.assertTrue(post.call_args.args[0].headers["Authorization"].startswith("Bearer "))

    def test_stored_original_is_read_on_oracle_only(self):
        """原件存在甲骨文（ADR-023）：只交对象名与 sha256；连不上就排队重试，不在生产上读（原件不在这台）。"""
        import requests
        env = {"PEARNLY_CLAUDE_OCR_URL": "https://203.0.113.1:8443", "PEARNLY_CLAUDE_OCR_TOKEN": "t",
               "PEARNLY_CLAUDE_OCR_CERT_SHA256": "ab" * 32, "PEARNLY_ANTHROPIC_API_KEY": "k"}
        answer = types.SimpleNamespace(status_code=200, json=lambda: outcome(voucher(doc())) | {"page_total": 1,
                                                                                               "page_range": [1, 1]})
        with patch.dict("os.environ", env), patch("requests.Session.post", autospec=True, return_value=answer) as post:
            got = client.read_original("voucher", "s/originals/CWS-x.jpg", "f" * 64)
            again = client.read_original("voucher", "s/originals/CWS-x.jpg", "f" * 64)
        self.assertEqual((got["where"], again["where"], post.call_count), ("oracle", "checkpoint", 1))
        self.assertEqual(post.call_args.kwargs["json"]["original"], {"object": "s/originals/CWS-x.jpg", "sha256": "f" * 64})
        self.assertNotIn("images", post.call_args.kwargs["json"])
        CHECKPOINTS.clear()
        with patch.dict("os.environ", env), patch("requests.Session.post", side_effect=requests.ConnectionError("down")), \
                patch.object(client.claude_engine, "run") as run, self.assertRaises(Deferred):
            client.read_original("voucher", "s/originals/CWS-x.jpg", "f" * 64)
        run.assert_not_called()
        with patch.dict("os.environ", {}, clear=True), self.assertRaises(Deferred):
            client.internal("/v1/originals/inspect", {})

    def test_unreachable_oracle_reads_locally(self):
        import requests
        env = {"PEARNLY_CLAUDE_OCR_URL": "https://203.0.113.1:8443", "PEARNLY_CLAUDE_OCR_TOKEN": "t",
               "PEARNLY_CLAUDE_OCR_CERT_SHA256": "ab" * 32, "PEARNLY_ANTHROPIC_API_KEY": "k"}
        with patch.dict("os.environ", env), patch("requests.Session.post", side_effect=requests.ConnectionError("down")), \
                patch.object(client.claude_engine, "run", return_value=outcome(voucher(doc()))) as run:
            got = client.read("voucher", [(jpeg(), "image/jpeg")])
        self.assertEqual(got["where"], "local")
        run.assert_called_once()

    def test_anthropic_down_defers(self):
        env = {"PEARNLY_CLAUDE_OCR_URL": "https://203.0.113.1:8443", "PEARNLY_CLAUDE_OCR_TOKEN": "t",
               "PEARNLY_CLAUDE_OCR_CERT_SHA256": "ab" * 32}
        with patch.dict("os.environ", env), patch("requests.Session.post", return_value=types.SimpleNamespace(status_code=502, json=lambda: {"error": "OverloadedError", "detail": "x"})):
            with self.assertRaises(Deferred):
                client.read("voucher", [(jpeg(), "image/jpeg")])

    def test_a_refusal_that_retrying_cannot_fix_fails_at_once(self):
        """12-22 线上账户没额度：每份每 5 秒重试一次、直到排队过期（约 30 分钟）才失败。没额度、密钥失效当场失败。"""
        from pearnly_core.execution.errors import Refused

        env = {"PEARNLY_CLAUDE_OCR_URL": "https://203.0.113.1:8443", "PEARNLY_CLAUDE_OCR_TOKEN": "t",
               "PEARNLY_CLAUDE_OCR_CERT_SHA256": "ab" * 32}
        for name, detail, code in (
                ("BadRequestError", "Error code: 400 - Your credit balance is too low to access the Anthropic API.", "recognition_unavailable"),
                ("AuthenticationError", "invalid x-api-key", "recognition_unavailable"),
                ("BadRequestError", "You have reached your specified API usage limits.", "recognition_unavailable"),
                ("BadRequestError", "image exceeds the limit", "workflow_error")):
            answer = types.SimpleNamespace(status_code=502, json=lambda: {"error": name, "detail": detail})  # noqa: B023
            with patch.dict("os.environ", env), patch("requests.Session.post", return_value=answer), \
                    patch.object(client.frappe, "cache", types.SimpleNamespace(set=lambda *a, **k: False), create=True), \
                    self.assertRaises(Refused) as caught:
                client.read("voucher", [(jpeg(), "image/jpeg")])
            self.assertEqual(caught.exception.code, code)
            with patch.dict("os.environ", env), patch("requests.Session.post", return_value=answer), \
                    patch.object(client.frappe, "cache", types.SimpleNamespace(set=lambda *a, **k: False), create=True), \
                    self.assertRaises(Refused):
                client.internal("/v1/read", {})  # 原件在甲骨文的那条路同样

    def test_not_configured_defers_never_google(self):
        with patch.dict("os.environ", {}, clear=True), self.assertRaises(Deferred):
            client.read("voucher", [(jpeg(), "image/jpeg")])


def pdf(pages):
    import pymupdf
    document = pymupdf.open()
    for number in range(pages):
        document.new_page().insert_text((72, 72), f"page {number + 1}")
    return document.tobytes()


class Unreadable(unittest.TestCase):
    """模型答了但读不出（12-22 H13）：工作单里总共读两次，第二次仍读不出就存成结论，不再每次重跑都付费；
    连不上、限流照旧一直推迟重试，不占这两次。"""
    ORIGINAL = ("s/originals/CWS-x.jpg", "f" * 64)

    def setUp(self):
        frappe.conf.clear()
        CHECKPOINTS.clear()

    def reads(self, *answers):
        """``client.internal`` 依次回 ``answers``（异常就抛）→ 真正发出去的次数由 ``call_count`` 数。"""
        return patch.object(client, "internal", side_effect=[
            a if isinstance(a, Exception) else outcome(a) | {"page_total": 1, "page_range": [1, 1]} for a in answers])

    def test_an_unreadable_document_is_read_twice_then_settled(self):
        with self.reads(None, None) as sent, patch.object(client.ledger, "record") as charged:
            with self.assertRaises(Deferred) as first:
                client.read_original("voucher", *self.ORIGINAL)
            self.assertEqual(first.exception.args[0], "claude_no_result")
            self.assertIsNone(client.read_original("voucher", *self.ORIGINAL)["read"])
            for _again in range(5):
                self.assertIsNone(client.read_original("voucher", *self.ORIGINAL)["read"])
        self.assertEqual((sent.call_count, charged.call_count), (2, 2))

    def test_the_second_reading_can_still_succeed(self):
        with self.reads(None, voucher(doc())) as sent:
            with self.assertRaises(Deferred):
                client.read_original("voucher", *self.ORIGINAL)
            self.assertTrue(client.read_original("voucher", *self.ORIGINAL)["read"]["documents"])
            self.assertEqual(client.read_original("voucher", *self.ORIGINAL)["where"], "checkpoint")
        self.assertEqual(sent.call_count, 2)

    def test_an_outage_never_uses_up_the_two_readings(self):
        down = [Deferred("oracle_unreachable") for _n in range(4)]
        with self.reads(*down[:2], None, *down[2:], voucher(doc())) as sent, patch.object(client.ledger, "record") as charged:
            for _n in range(5):
                with self.assertRaises(Deferred):
                    client.read_original("voucher", *self.ORIGINAL)
            self.assertTrue(client.read_original("voucher", *self.ORIGINAL)["read"])
        self.assertEqual((sent.call_count, charged.call_count), (6, 2))

    def test_uploaded_bytes_and_single_pages_follow_the_same_rule(self):
        with patch.object(client, "_remote", side_effect=lambda *a, **k: outcome(None)) as sent:
            with self.assertRaises(Deferred):
                client.read("voucher", [(jpeg(), "image/jpeg")])
            self.assertIsNone(client.read("voucher", [(jpeg(), "image/jpeg")])["read"])
            client.read("voucher", [(jpeg(), "image/jpeg")])
        self.assertEqual(sent.call_count, 2)
        with self.reads(None, None) as sent:
            with self.assertRaises(Deferred):
                client.read_original("bank", *self.ORIGINAL, page=2)
            self.assertIsNone(client.read_original("bank", *self.ORIGINAL, page=2)["read"])
            client.read_original("bank", *self.ORIGINAL, page=2)
        self.assertEqual(sent.call_count, 2)

    def test_a_check_reread_is_not_read_again(self):
        """定向重读只为核对：读不出就保留原读法，不为它再读一遍，也不让整份推迟。"""
        part = client._edge_part("k", {})
        with patch.object(client, "internal", return_value=outcome(None) | {"page_total": 9, "page_range": [2, 2]}) as sent:
            self.assertIsNone(part(2, 2, hint="look")["read"])
            self.assertIsNone(part(2, 2, hint="look")["read"])
        self.assertEqual(sent.call_count, 1)

    def test_outside_a_work_item_the_answer_is_returned_at_once(self):
        with self.reads(None) as sent, patch("pearnly_core.execution.work.checkpoint", return_value=None):
            self.assertIsNone(client.read_original("voucher", *self.ORIGINAL)["read"])
        self.assertEqual(sent.call_count, 1)

    def test_cowork_says_unreadable_and_erp_returns_nothing(self):
        from pearnly_cowork.ocr.engine.errors import ALL_UNREAD, ContentError
        from pearnly_cowork.ocr.execution import claude
        from pearnly_erp_portal.recognition import claude as erp
        table = types.SimpleNamespace(pages=[types.SimpleNamespace(page_number=1)], page_count=1)
        with patch.object(client, "read", return_value=outcome(None)), \
                patch.object(client, "read_original", return_value=outcome(None)), \
                patch("pearnly_cowork.ocr.engine.runner.page_text", return_value="x"):
            for call in (lambda: claude.recognize(jpeg(), "a.jpg", 1, 2026), lambda: claude.recognize_table(table, 2026),
                         lambda: claude.recognize_original(self.ORIGINAL, "a.jpg", 1, 2026)):
                with self.assertRaises(ContentError) as caught:
                    call()
                self.assertEqual(caught.exception.code, ALL_UNREAD)
            self.assertEqual(erp.read_all([], structured=dict, review=lambda r: [], label="purchase"), [])


class LongFiles(unittest.TestCase):
    """长文件按段读（2026-11-03，``claude_ocr.segments``）：多少页读多少页；不超过一段的请求与检查点和原来逐字节相同。"""
    ENV = {"PEARNLY_CLAUDE_OCR_URL": "https://203.0.113.1:8443", "PEARNLY_CLAUDE_OCR_TOKEN": "t",
           "PEARNLY_CLAUDE_OCR_CERT_SHA256": "ab" * 32}

    def setUp(self):
        CHECKPOINTS.clear()

    def read_bytes(self, content):
        sent = []

        def remote(kind, pages, own_tax, text=None, hint="", strong=False, request=""):
            sent.append(pages)
            return outcome(voucher(*[doc(page=n + 1, invoice_number=f"N{len(sent)}-{n}") for n in range(len(pages))]))
        with patch.object(client, "_remote", side_effect=remote), \
                patch("pearnly_core.ocr_models.orient.orient", side_effect=lambda data, mime, **k: (data, mime)):
            return client.read("voucher", [(content, "application/pdf")], "0105"), sent

    def test_twelve_page_pdf_is_read_whole_in_two_calls(self):
        import hashlib
        content = pdf(12)
        got, sent = self.read_bytes(content)
        self.assertEqual([len(pages) for pages in sent], [8, 5])  # 第 1–8 页、第 8–12 页
        self.assertEqual([d["page"] for d in got["read"]["documents"]], list(range(1, 13)))
        self.assertEqual(got["page_total"], 12)
        # 第一段的检查点键与原来「前 8 页」那一次相同：部署前存下的结果直接用作第一段，不重复付费
        with patch("pearnly_core.ocr_models.orient.orient", side_effect=lambda data, mime, **k: (data, mime)):
            old = client.page_prep.prepare([(content, "application/pdf")])[:8]
        digest = hashlib.sha256(b"".join(data for _m, data in old) + b"" + b"0105").hexdigest()
        self.assertIn(f"claude:voucher:{digest}", CHECKPOINTS)
        self.assertEqual(len(CHECKPOINTS), 2)
        again, sent_again = self.read_bytes(content)
        self.assertEqual((sent_again, again["where"]), ([], "checkpoint"))  # 续跑：两段都从断点取

    def test_eight_pages_or_fewer_are_one_unchanged_call(self):
        content = pdf(8)
        got, sent = self.read_bytes(content)
        self.assertEqual([len(pages) for pages in sent], [8])
        self.assertNotIn("page_total", got)
        self.assertEqual(got["where"], "oracle")

    def answers(self, total, ranges=True):
        sent = []

        def post(path, body, timeout):
            sent.append(body)
            first, last = body.get("page_range") or [1, min(total, 8)]
            answer = outcome(voucher(*[doc(page=n - first + 1, invoice_number=f"N{n}") for n in range(first, last + 1)]))
            return answer | ({"page_total": total, "page_range": [first, last]} if ranges else {})
        return sent, post

    def test_stored_original_is_read_in_segments_on_oracle(self):
        sent, post = self.answers(20)
        with patch.object(client, "internal", side_effect=post):
            got = client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64)
            again = client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64)
        self.assertEqual([body.get("page_range") for body in sent], [None, [8, 15], [15, 20]])  # 第一段同原来的请求
        self.assertEqual([d["page"] for d in got["read"]["documents"]], list(range(1, 21)))
        self.assertEqual(sorted(CHECKPOINTS), sorted([f"claude:voucher:original:{'f' * 64}:",
                                                      f"claude:voucher:original:{'f' * 64}::p8-15",
                                                      f"claude:voucher:original:{'f' * 64}::p15-20"]))
        self.assertEqual((len(sent), again["where"]), (3, "checkpoint"))

    def test_oracle_cut_answer_is_read_on_from_the_cut_page(self):
        """截断接着读（12-14）：甲骨文回「只读完前 3 页」（``pages_read``），下一段从第 4 页起带页范围、单独的检查点；
        每页 3 张、共 12 页，一张不少。"""
        sent = []

        def post(path, body, timeout):
            sent.append(body)
            first, last = body.get("page_range") or [1, 8]
            done = min(3, last - first + 1)  # 一次最多写完 3 页
            answer = outcome(voucher(*[doc(page=n - first + 1, invoice_number=f"N{n}-{k}")
                                       for n in range(first, first + done) for k in (1, 2, 3)]))
            if done < last - first + 1:
                answer["pages_read"] = done
            return answer | {"page_total": 12, "page_range": [first, last]}
        with patch.object(client, "internal", side_effect=post):
            got = client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64)
        self.assertEqual([body.get("page_range") for body in sent], [None, [4, 11], [7, 12], [10, 12]])
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]],
                         [f"N{n}-{k}" for n in range(1, 13) for k in (1, 2, 3)])
        self.assertEqual(got["pages_unread"], [])
        self.assertIn(f"claude:voucher:original:{'f' * 64}::p4-11", CHECKPOINTS)

    def test_the_first_page_alone_is_asked_with_its_range(self):
        """第 1 页张数偏少要单独再读（12-22）：不带页范围的话，取到的是第一段整段的检查点，别的页的票会全算到第 1 页上。"""
        sent = []

        def post(path, body, timeout):
            sent.append(body)
            first, last = body.get("page_range") or [1, 4]
            left_out = 1 if last > first else 0  # 整段读漏掉第 1 页最后一张
            answer = outcome(voucher(*[doc(page=n - first + 1, invoice_number=f"N{n}-{k}", total=f"{n}{k}.00")
                                       for n in range(first, last + 1) for k in range(1, 4 - (left_out if n == 1 else 0))]))
            return answer | {"page_total": 4, "page_range": [first, last]}
        with patch.object(client, "internal", side_effect=post):
            got = client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64)
        self.assertEqual([body.get("page_range") for body in sent], [None, [1, 1]])
        self.assertEqual([d["invoice_number"] for d in got["read"]["documents"]],
                         [f"N{n}-{k}" for n in range(1, 5) for k in (1, 2, 3)])
        self.assertIn(f"claude:voucher:original:{'f' * 64}::p1-1", CHECKPOINTS)

    def test_a_missed_buyer_is_read_again_not_taken_from_the_same_checkpoint(self):
        """单页文件漏读买方（12-23）：再读一次要真的去读，两条路都不能拿回首读的检查点；重跑时两次都直接用存下的，不再付费。"""
        own = "0105546099991"

        def answer(n):
            return outcome(voucher(*[doc(page=1, invoice_number=f"N{k}", total=f"{k}.00", seller_tax="0105546015062",
                                         buyer_tax=own if k == 1 or n else None, buyer_name="ก" if k == 1 or n else None) for k in (1, 2, 3)]))
        sent = []

        def post(path, body, timeout):
            sent.append(body)
            return answer(len(sent) - 1) | {"page_total": 1} | ({"page_range": body["page_range"]} if "page_range" in body else {})
        with patch.object(client, "internal", side_effect=post):
            for _run in range(2):
                got = client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64, own)
                self.assertEqual([d["buyer_tax"] for d in got["read"]["documents"]], [own] * 3)
        self.assertEqual([body.get("page_range") for body in sent], [None, [1, 1]])
        self.assertFalse(any("hint" in body or "strong" in body for body in sent))
        self.assertNotEqual(sent[0]["request"], sent[1]["request"])  # 甲骨文按编号留着结果：编号相同就会拿回第一次的
        CHECKPOINTS.clear()
        local = []
        with patch.object(client, "prepare", return_value=[("image/jpeg", b"x")]), patch.object(client.page_prep, "total", return_value=1), \
                patch.object(client, "_remote", side_effect=lambda *a, **k: local.append(1) or answer(len(local) - 1)):
            for _run in range(2):
                got = client.read("voucher", [("x", "image/jpeg")], own)
                self.assertEqual([d["buyer_tax"] for d in got["read"]["documents"]], [own] * 3)
        self.assertEqual(len(local), 2)

    def test_cowork_reads_a_missed_buyer_again_without_changing_its_request(self):
        """Cowork 的本公司税号原来只在读完后用（12-23 审查：没传下去，补读买方在 Cowork 不触发）。两条路都要触发，请求与检查点键照旧不带税号。"""
        from pearnly_cowork.ocr.execution import claude

        own = "0105546099991"
        blank = doc(page=1, invoice_number="N1", total="107.00", vat="7.00", subtotal="100.00", seller_tax="0105546015062", buyer_tax=None, buyer_name=None)
        answers = [outcome(voucher(blank)), outcome(voucher(dict(blank, buyer_tax=own, buyer_name="บริษัท ผู้ซื้อ จำกัด")))]
        sent = []

        def post(path, body, timeout):
            sent.append(body)
            return answers[len(sent) - 1] | {"page_total": 1} | ({"page_range": body["page_range"]} if "page_range" in body else {})
        with patch.object(client, "internal", side_effect=post):
            text, _evidence = claude.recognize_original(("s/originals/CWS-x.jpg", "f" * 64), "a.jpg", 1, 2026, own_tax=own)
        self.assertEqual([body["own_tax"] for body in sent], [None, None])
        self.assertIn(own, text)
        self.assertIn(f"claude:voucher:original:{'f' * 64}:", CHECKPOINTS)
        CHECKPOINTS.clear()
        local = []
        with patch.object(client, "prepare", return_value=[("image/jpeg", b"x")]), patch.object(client.page_prep, "total", return_value=1), \
                patch.object(client, "_remote", side_effect=lambda kind, pages, tax, *a, **k: local.append(tax) or answers[len(local) - 1]):
            text, _evidence = claude.recognize(b"x", "a.jpg", 1, 2026, own_tax=own)
        self.assertEqual(local, [None, None])
        self.assertIn(own, text)

    def test_erp_attachments_are_counted_as_one_page_sequence(self):
        sent, post = self.answers(11)
        with patch.object(client, "internal", side_effect=post):
            got = client.read_originals("voucher", [("a.pdf", "a" * 64), ("b.jpg", "b" * 64)], "0105")
        self.assertEqual([body.get("page_range") for body in sent], [None, [8, 11]])
        self.assertTrue(all(body["orient"] and len(body["originals"]) == 2 for body in sent))
        self.assertEqual(len(got["read"]["documents"]), 11)

    def test_an_outdated_oracle_is_retried_later_never_counted_twice(self):
        sent, post = self.answers(12, ranges=False)
        with patch.object(client, "internal", side_effect=post), self.assertRaises(Deferred):
            client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64)

        def wrong(path, body, timeout):  # 认得总页数、却不按页范围读（回的还是前 8 页）
            return outcome(voucher(doc())) | {"page_total": 12, "page_range": [1, 8]}
        CHECKPOINTS.clear()
        with patch.object(client, "internal", side_effect=wrong), self.assertRaises(Deferred):
            client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64)

    def test_checkpoint_saved_before_the_upgrade_is_read_again(self):
        CHECKPOINTS[f"claude:voucher:original:{'f' * 64}:"] = {"state": "done", "body": outcome(voucher(doc()))}
        sent, post = self.answers(12)
        with patch.object(client, "internal", side_effect=post):
            got = client.read_original("voucher", "s/originals/CWS-x.pdf", "f" * 64)
        self.assertEqual([body.get("page_range") for body in sent], [None, [8, 12]])
        self.assertEqual(len(got["read"]["documents"]), 12)

    def test_recon_pages_are_still_one_page_a_call(self):
        sent, post = self.answers(1)
        with patch.object(client, "internal", side_effect=post):
            client.read_original("bank", "s/originals/CWS-x.pdf", "f" * 64, page=3)
        self.assertEqual(sent[0]["original"], {"object": "s/originals/CWS-x.pdf", "sha256": "f" * 64, "page": 3})
        self.assertNotIn("page_range", sent[0])


class Upright(unittest.TestCase):
    def test_photos_and_pdf_pages_are_straightened_before_claude(self):
        import pymupdf
        pdf = pymupdf.open()
        pdf.new_page()
        calls = []

        def orient(data, mime, **kwargs):
            calls.append(mime)
            return data, mime
        with patch("pearnly_core.ocr_models.orient.orient", side_effect=orient):
            client.prepare([(jpeg(), "image/jpeg"), (pdf.tobytes(), "application/pdf")])
        self.assertEqual(calls, ["image/jpeg", "image/png"])


class Erp(unittest.TestCase):
    def test_a_document_with_a_zero_rated_line_does_not_say_vat_included(self):
        from types import SimpleNamespace
        from pearnly_cowork.ocr.execution import claude

        for rates, mode in (((), "inclusive"), (("7", None), "inclusive"), (("7%", "7.00", ""), "inclusive"), (("7", "0"), ""), (("0%",), ""), (("ยกเว้น", "7"), "")):
            doc = {"price_mode": "inclusive", "lines": [{"description": "x", "vat_rate": rate} for rate in rates]}
            item = SimpleNamespace(kind="tax_invoice", doc=doc, paid=None, document_type="tax_invoice", entry="enter", copy=False, cancelled=False, unsettled={})
            self.assertEqual(claude.invoice(item)["price_mode"], mode, rates)

    def test_payment_written_on_the_document_reaches_both_products(self):
        """12-22：读法早就抄下了付款方式与账期，ERP 整栏丢掉、Cowork 只认几个词。两边按同一份 ``payment_terms`` 定。"""
        from pearnly_cowork.ocr.execution import claude as cowork
        from pearnly_erp_portal.recognition import claude

        for kind, extra, erp, status in (
                ("tax_invoice", {"payment_method": "เงินสด"}, "cash", "paid"), ("tax_invoice", {"payment_method": "โอนเงิน"}, "transfer", "paid"),
                ("tax_invoice", {"notes": "เงื่อนไขการชำระเงิน: เครดิต 30 วัน"}, "credit", "credit"),
                ("receipt", {"notes": "Terms 30 days"}, None, ""), ("tax_invoice", {"due_date": "2026-05-31"}, None, "")):
            read = voucher(doc(**extra), kind=kind)
            self.assertEqual(claude.to_raw(read, read["documents"][0], "sales").get("printed_payment"), erp, extra)
            self.assertEqual(claude.to_raw(read, read["documents"][0], "purchase").get("printed_payment"), erp, extra)
            self.assertEqual(cowork.invoice(cowork.standard.document(read, read["documents"][0]))["payment_status"], status, extra)

    def test_a_receipt_marked_on_credit_says_so_even_without_days(self):
        """12-24 审查：收据印着「เงินเชื่อ」不算写明赊，但 ERP 也要知道——没读到客户时不能当散客现销（Cowork 看付款方式栏原文）。"""
        from pearnly_erp_portal.recognition import claude

        for kind, method, want in (("receipt", "เงินเชื่อ", True), ("receipt", "เครดิต 30 วัน", True), ("receipt", "เงินสด", False),
                                   ("receipt", None, False), ("receipt", "ยังไม่ชำระ", False), ("tax_invoice", "เงินเชื่อ", False)):
            read = voucher(doc(payment_method=method), kind=kind)
            raw = claude.to_raw(read, read["documents"][0], "sales")
            self.assertEqual(bool(raw.get("printed_credit")), want, (kind, method))

    def test_the_printed_due_date_reaches_both_products_and_the_document_marks(self):
        from pearnly_cowork.ocr.execution import claude as cowork
        from pearnly_erp_portal.recognition import checks, claude

        for extra, due in (({"notes": "เครดิต 30 วัน"}, "2026-05-31"), ({"due_date": "2026-05-16"}, "2026-05-16"), ({}, None)):
            read = voucher(doc(**extra))
            for side in ("purchase", "sales"):
                raw = claude.to_raw(read, read["documents"][0], side)
                self.assertEqual(raw.get("printed_due"), due, extra)
                self.assertEqual(json.loads(checks.marks(raw)["ocr_review"]).get("due"), due, extra)
            page = cowork.to_pipeline(outcome(read), 1, 2026).pages[0]
            self.assertEqual(page.invoice.due_date, due or "", extra)
        # 模型把单据日期的年 / 日读错、两产品按票面原文改正后，账期从改正后的日期算起
        read = voucher(doc(date="2000-05-01", date_raw="01/05/69", notes="เครดิต 30 วัน"))
        self.assertEqual(cowork.to_pipeline(outcome(read), 1, 2026).pages[0].invoice.due_date, "2026-05-31")
        self.assertEqual(claude.to_raw(read, read["documents"][0], "purchase")["printed_due"], "2026-05-31")
        # 到期日读错（早于单据日期）时按印着的天数算，表单也用算出来的
        read = voucher(doc(due_date="2025-05-31", notes="เครดิต 30 วัน"))
        self.assertEqual(claude.to_raw(read, read["documents"][0], "purchase")["due_date"], "2026-05-31")

    def test_the_printed_credit_days_reach_the_document_marks_and_change_nothing_else(self):
        """12-24：ERP 收单不留付款方式与备注原文，只把说得准的账期天数留下来，写账新建对方档时带。"""
        from pearnly_core.express_rules.push import credit_days
        from pearnly_erp_portal.recognition import checks, claude

        for extra, days in (({"notes": "เครดิต 30 วัน"}, 30), ({"payment_method": "Net 45"}, 45), ({"notes": "Net 50 kg"}, 0),
                            ({"payment_method": "☐ เครดิต 30 วัน ☑ เครดิต 60 วัน"}, 60), ({"due_date": "2026-05-16"}, 0), ({}, 0)):
            read = voucher(doc(**extra))
            for side in ("purchase", "sales"):
                raw = claude.to_raw(read, read["documents"][0], side)
                self.assertEqual(raw.get(credit_days.KEY, 0), days, extra)
                self.assertEqual(credit_days.marked(checks.marks(raw)["ocr_review"]), days, extra)
                with patch.object(claude.credit_days, "printed", return_value=0):
                    self.assertEqual({k: v for k, v in raw.items() if k != credit_days.KEY},
                                     claude.to_raw(read, read["documents"][0], side), extra)
        for broken in (None, "", "bad", "[]", '{"printed_credit_days":"30"}', '{"printed_credit_days":-1}', '{"printed_credit_days":1000}'):
            self.assertEqual(credit_days.marked(broken), 0, broken)

    def test_purchase_and_sales_fields(self):
        from pearnly_erp_portal.recognition import claude
        read = voucher(doc())
        purchase = claude.to_raw(read, read["documents"][0], "purchase")
        self.assertEqual((purchase["doc_no"], purchase["supplier_tax_id"], purchase["supplier_branch_type"]),
                         ("IV001", GOOD_TAX, "head_office"))
        self.assertEqual(purchase["printed"]["total"], "107.00")
        self.assertEqual(purchase["lines"][0]["unit_price"], "50.00")
        self.assertTrue(purchase["has_vat"])
        sales = claude.to_raw(read, read["documents"][0], "sales")
        self.assertEqual((sales["seller_tax_id"], sales["buyer_type"]), (GOOD_TAX, "company"))
        self.assertNotIn("supplier_name", sales)

    def test_printed_branch_wording_goes_to_the_branch_name(self):
        """票面分店原文里的名称进采购单已有的「分支机构名称」（主会话 12-14 定）；总公司、只有号码的不填。"""
        from pearnly_erp_portal.recognition import claude
        for text, name in (("02161 คลองสาม", "คลองสาม"), ("สำนักงานใหญ่", None), ("สาขาที่ 00018", None)):
            read = voucher(dict(doc(), seller_branch_text=text))
            self.assertEqual(claude.to_raw(read, read["documents"][0], "purchase").get("supplier_branch_name"), name, text)

    def test_non_purchase_kinds_are_not_documents(self):
        from pearnly_erp_portal.recognition import claude
        for kind in ("statement", "transfer_slip", "other_non_invoice"):
            with patch.object(claude.client, "read", return_value=outcome(voucher(doc(), kind=kind, entry="not_invoice"))):
                [(result, _c, _m)] = claude.read_all([(b"x", "image/jpeg")], structured=dict, review=lambda r: [], label="purchase")
            self.assertTrue(result["not_document"], kind)
        with patch.object(claude.client, "read", return_value=outcome(voucher(doc(), kind="quotation", entry="not_invoice"))):
            [(result, _c, _m)] = claude.read_all([(b"x", "image/jpeg")], structured=dict, review=lambda r: [], label="purchase")
        self.assertEqual(result["doc_no"], "IV001")  # 报价单对 ERP 仍是采购单据

    def test_read_all_multiple_documents(self):
        from pearnly_erp_portal.recognition import claude
        read = voucher(doc(), doc(invoice_number="IV002"))
        with patch.object(claude.client, "read", return_value=outcome(read)):
            found = claude.read_all([(b"x", "image/jpeg")], structured=lambda raw: dict(raw), review=lambda r: [],
                                    label="purchase")
        self.assertEqual([r["doc_no"] for r, _codes, _model in found], ["IV001", "IV002"])
        with patch.object(claude.client, "read", return_value=outcome(voucher(entry="not_invoice", kind="statement"))):
            [(result, _c, _m)] = claude.read_all([(b"x", "image/jpeg")], structured=dict, review=lambda r: [], label="sales")
        self.assertTrue(result["not_document"])

    def test_unread_pages_refuse_the_whole_file(self):
        """长文件读到段数上限还有页没读：整份拒收（不扣费），不把读到的几张当成全部。"""
        from pearnly_erp_portal.recognition import claude

        class Refused(Exception):
            pass

        def throw(message, *a, **k):
            raise Refused(message)
        cut = outcome(voucher(doc())) | {"pages_unread": [24, 25]}
        with patch.object(claude.client, "read", return_value=cut), patch.object(frappe, "throw", throw, create=True), \
                self.assertRaises(Refused) as refused:
            claude.read_all([(b"x", "application/pdf")], structured=dict, review=lambda r: [], label="purchase")
        self.assertIn("23", str(refused.exception))

    def test_google_route_page_limit_is_the_shared_upload_limit(self):
        """谷歌路线拆页 / 文字层的页数上限就是三产品原件上传的共用上限（12-03 起 128，原 50），不再自己写 20（盘点 2026-11-08 P0-3）：
        30 页照常拆开读，超过上限照旧拒。"""
        import pypdf

        from pearnly_core.originals import rules
        from pearnly_erp_portal.recognition import inputs

        if not hasattr(frappe, "ValidationError"):
            frappe.ValidationError = type("ValidationError", (Exception,), {})
            self.addCleanup(delattr, frappe, "ValidationError")

        class Refused(frappe.ValidationError):
            pass

        def throw(message, *a, **k):
            raise Refused(message)

        def pdf(pages):
            writer = pypdf.PdfWriter()
            for _page in range(pages):
                writer.add_blank_page(width=200, height=200)
            out = io.BytesIO()
            writer.write(out)
            return out.getvalue()

        self.assertEqual((inputs.MAX_PAGES, rules.MAX_PDF_PAGES), (128, 128))
        with patch.object(frappe, "throw", throw, create=True):
            self.assertEqual(len(inputs.pdf_pages(pdf(30))), 30)
            self.assertEqual(inputs.pdf_text(pdf(30))[0], 30)
            with self.assertRaises(Refused) as refused:
                inputs.pdf_pages(pdf(129))
        self.assertIn("128", str(refused.exception))


class Cowork(unittest.TestCase):
    def pipeline(self, read, pages):
        from pearnly_cowork.ocr.execution import claude
        return claude.to_pipeline(outcome(read, ("claude-haiku-5-5", "claude-opus-5-5")), pages, 2026)

    def test_a_vat_that_was_worked_out_is_marked_on_its_page(self):
        """漏读的税额是算出来的（12-24 D-51）：页上留同「含税价拆税」的记号，无人值守的自动推送据此不当成读到的金额。"""
        read = voucher(doc(page=1, seller_tax=GOOD_TAX, subtotal="100.00", vat=None, total="107.00", currency=None, discount=None),
                       doc(page=2, seller_tax=GOOD_TAX, invoice_number="IV002", subtotal="100.00", vat="7.00", total="107.00", currency=None, discount=None))
        first, second = self.pipeline(read, 2).pages
        self.assertEqual((str(first.invoice.vat), "vat_included" in first.extraction_audit), ("7.00", True))
        self.assertEqual((str(second.invoice.vat), "vat_included" in second.extraction_audit), ("7.00", False))

    def test_the_printed_unit_is_stored_and_reaches_both_express_payloads(self):
        """票面单位随明细存下、交到写账件（12-24 D-99）：原来没存，票面 48 个、物料按箱记的写成 48 箱。没写单位的不带这一键。"""
        from decimal import Decimal
        from pearnly_core.express_rules.push.common import extract_line_items
        from pearnly_cowork.ocr.pages import flatten_pipeline_pages
        from pearnly_cowork.ocr.schema import PipelineResult
        base = doc()["lines"][0]
        lines = [dict(base, qty="48", unit=" ชิ้น ", unit_price="10", amount="480"), dict(base, qty="1", unit=None, unit_price="20", amount="20")]
        result = self.pipeline(voucher(doc(lines=lines)), 1)
        saved = PipelineResult.model_validate_json(result.model_dump_json(), context={"anchor_year": 2026})  # 识别结果先存成文字，存档时再读回
        for stored in (result, saved):
            items = flatten_pipeline_pages(stored.pages)[0]["fields"]["items"]
            self.assertEqual((items[0]["qty"], items[0]["unit"]), ("48", "ชิ้น"))
            self.assertNotIn("unit", items[1])
            for mode in ("stock_item", "stock_sale"):
                rows = extract_line_items({"items": items}, Decimal("500"), item_mode=mode)["items"]
                self.assertEqual([(row["qty"], row["unit"]) for row in rows], [("48.00", "ชิ้น"), ("1.00", "")], mode)

    def test_one_result_per_physical_page_and_saved_plan(self):
        from pearnly_cowork.ocr.results import prepare_history_batch
        read = voucher(doc(page=1), doc(page=1, invoice_number="IV002"), doc(page=3, invoice_number="IV003"))
        result = self.pipeline(read, 3)
        self.assertEqual([p.page_number for p in result.pages], [1, 2, 3])
        self.assertEqual(result.pages[0].invoice.additional_invoices[0].invoice_number, "IV002")
        self.assertTrue(result.pages[1].invoice.is_not_invoice)  # 续页 / 空页：留作证据
        self.assertEqual(result.engine, "claude_v1")
        plan = prepare_history_batch(result, expected_page_count=3, workspace="W", source="manual", client=None,
                                     direction=None, posting_kind=None, payment=None, reference_kind="physical_page",
                                     document_policy={})
        self.assertEqual(plan["invoice_count"], 3)

    def test_cancelled_marking_is_read_as_the_invoice_with_an_internal_mark(self):
        """印着作废的票照常出票（12-15）：标记只进内部字段 ``marked_cancelled``，不进备注；没标的页不带这个键。"""
        from pearnly_cowork.ocr.pages import flatten_pipeline_pages
        read = voucher(dict(doc(page=1), marked_cancelled=True), dict(doc(page=2, invoice_number="IV002"), marked_cancelled=False))
        result = self.pipeline(read, 2)
        first, second = result.pages[0].invoice, result.pages[1].invoice
        self.assertEqual((first.is_not_invoice, first.marked_cancelled, first.notes), (False, True, ""))
        self.assertEqual((second.is_not_invoice, second.marked_cancelled), (False, False))
        stored = flatten_pipeline_pages(result.pages)
        self.assertIs(stored[0]["fields"]["marked_cancelled"], True)
        self.assertNotIn("marked_cancelled", stored[1]["fields"])

    def test_printed_parties_are_settled(self):
        """识别后规整（`printed_parties.settle`，12-14）：本方名称用主档、分店号只认数字、全空明细行去掉。"""
        from pearnly_cowork.ocr.execution import claude
        blank = {"description": None, "qty": "0.00", "unit_price": None, "amount": None, "code": "0"}
        read = voucher(doc(seller_name="ผู้ขาย สะกดอีกแบบ", buyer_name="ผู้ซื้อ (สำนักงานใหญ่)", buyer_branch="สาขา-ตัวอย่าง",
                           lines=doc()["lines"] + [blank]))
        result = claude.to_pipeline(outcome(read), 1, 2026, GOOD_TAX, "ผู้ขาย จำกัด")
        invoice = result.pages[0].invoice
        self.assertEqual((invoice.seller_name, invoice.buyer_branch, len(invoice.items)), ("ผู้ขาย จำกัด", "00000", 1))
        self.assertEqual(invoice.buyer_branch_text, "สาขา-ตัวอย่าง")  # 原文另存，不进备注
        self.assertNotIn("สาขา-ตัวอย่าง", invoice.notes)
        # 税号不是本公司：名称不动
        self.assertEqual(claude.to_pipeline(outcome(read), 1, 2026, "0105548082417", "ผู้ขาย จำกัด").pages[0].invoice.seller_name,
                         "ผู้ขาย สะกดอีกแบบ")

    def plan(self, result, pages):
        from pearnly_cowork.ocr.results import prepare_history_batch
        return prepare_history_batch(result, expected_page_count=pages, workspace="W", source="manual", client=None,
                                     direction=None, posting_kind=None, payment=None, reference_kind="physical_page",
                                     document_policy={})

    def test_every_claude_entry_is_kept_even_with_the_same_number(self):
        """12-03：同一页 3 张油票的单号被读成同一个机打码，Cowork 按单号并成一张、丢了 2 张。Claude 路线出几条存几张（主会话 12-03：
        模型已把跨页的票、原件与副本合成一条，这一层不按单号并、不标重复）；用那一遍的真实读法回放。"""
        case = json.loads((ROOT / "tests/fixtures/claude-ocr/same-number-slips.json").read_text(encoding="utf-8"))
        plan = self.plan(self.pipeline(case["read"], case["pages"]), case["pages"])
        self.assertEqual(plan["invoice_count"], 3)
        totals = sorted(group["pages"][0]["fields"]["total_amount"] for group in plan["groups"])
        self.assertEqual(totals, ["1006.50", "1006.50", "671.00"])
        self.assertFalse(any(page.get("is_duplicate") for group in plan["groups"] for page in group["pages"]))
        # 同号、同合计、同日期的两条也各存一张（不在这一层判重复）
        twins = self.plan(self.pipeline(voucher(doc(), doc()), 1), 1)
        self.assertEqual(twins["invoice_count"], 2)
        # 跨页的票模型只出一条：续页留作这张的证据，不另成一张
        spanning = self.plan(self.pipeline(voucher(doc(page=1)), 2), 2)
        self.assertEqual((spanning["invoice_count"], spanning["groups"][0]["source_page_indices"]), (1, [1, 2]))

    def test_the_vat_check_keeps_every_claude_entry_too(self):
        # 对账中心的发票核查同一条（`recon_center.invoice_ocr.records`）：Claude 路线一条一张，其他路线照旧按单号归组
        from pearnly_cowork.ocr.pages import flatten_pipeline_pages
        from pearnly_cowork.ocr.results import group_entries
        case = json.loads((ROOT / "tests/fixtures/claude-ocr/same-number-slips.json").read_text(encoding="utf-8"))
        raw = flatten_pipeline_pages(self.pipeline(case["read"], case["pages"]).pages)
        self.assertEqual(len(group_entries(raw, claude=True)[1]), 3)
        self.assertEqual(len(group_entries(raw, claude=False)[1]), 1)
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/recon_center/invoice_ocr.py").read_text(encoding="utf-8")
        self.assertIn("filename,\n                       claude=True)", source)
        self.assertIn("group_entries(entries, claude=claude)", source)

    def test_the_google_route_still_groups_by_number(self):
        from pearnly_cowork.ocr import results
        result = self.pipeline(voucher(doc(), doc(total="214.00", subtotal="200.00", vat="14.00")), 1)
        google = result.model_copy(update={"engine": "google_v1"})
        self.assertEqual(self.plan(google, 1)["invoice_count"], 1)  # 谷歌路线照旧按单号并
        from pearnly_cowork.ocr.execution import claude
        self.assertIn(claude.ENGINE, results.CLAUDE_ENGINES)

    def test_not_invoice_and_vat_included(self):
        result = self.pipeline(voucher(kind="vat_report_or_list", entry="not_invoice"), 1)
        self.assertTrue(result.pages[0].invoice.is_not_invoice)
        receipt = self.pipeline(voucher(doc(subtotal="107.00", vat="7.00", price_mode="inclusive", buyer_tax=None),
                                        kind="receipt_tax_invoice"), 1)
        self.assertEqual(receipt.pages[0].invoice.subtotal, "100.00")  # Cowork 的 subtotal 是税前
        self.assertEqual(receipt.pages[0].invoice.currency, "")  # 泰铢不填

    def test_numbers_leave_the_claude_route_as_plain_numbers(self):
        # 主会话 11-19：Claude 路线原先完全没规整，「1,234.50」「฿」「3%」一路带到 MR.ERP 导入表，明细静默变 0、预扣税率丢掉
        line = {"description": "น้ำแข็ง", "code": "A1", "barcode": None, "item_type": "goods", "qty": "1,000", "unit": "ถุง",
                "unit_price": "฿1.25", "discount": None, "discount_percent": None, "amount": "1,250.00", "vat_rate": "7%"}
        read = voucher(doc(subtotal="1,250.00", vat="฿87.50", total="1,300.00", wht_rate="3%", wht_amount="37.50",
                           lines=[line]), doc(page=1, invoice_number="IV002", subtotal="1,000.00", lines=[line]))
        page = self.pipeline(read, 1).pages[0].invoice
        self.assertEqual((page.subtotal, page.vat, page.total_amount, page.wht_rate, page.wht_amount),
                         ("1250.00", "87.50", "1300.00", "3", "37.50"))
        self.assertEqual((page.items[0].qty, page.items[0].price, page.items[0].subtotal), ("1000", "1.25", "1250.00"))
        self.assertEqual((page.additional_invoices[0].subtotal, page.additional_invoices[0].items[0].qty), ("1000.00", "1000"))
        odd = self.pipeline(voucher(doc(total="ตามตกลง")), 1).pages[0].invoice
        self.assertEqual(odd.total_amount, "ตามตกลง")  # 读不懂的原样留给核对去报

    def test_every_page_of_a_long_file_is_read(self):
        from pearnly_cowork.ocr.execution import claude
        result = self.pipeline(voucher(doc(), doc(page=10, invoice_number="IV010")), 10)
        self.assertEqual(len(result.pages), 10)
        self.assertFalse(any("PAGE_UNREAD" in page.layer_chain for page in result.pages))  # 第 9 页起不再标红
        self.assertEqual(result.pages[9].invoice.invoice_number, "IV010")
        limited = claude.to_pipeline(outcome(voucher(doc())) | {"pages_unread": [9, 10]}, 10, 2026)
        self.assertEqual([page.page_number for page in limited.pages if "PAGE_UNREAD" in page.layer_chain], [9, 10])
        self.assertEqual(claude.evidence(outcome(voucher(doc()), ("claude-haiku-5-5", "claude-opus-5-5")))[1]["stage"],
                         "claude_review")

    def test_the_model_kind_reaches_the_ledger_guard(self):
        """2026-11-03：Claude 判的单据种类带到票面（``doc_kind``），写账前的护栏「模型判为税票却只读到总额」才生效；
        没有税票抬头的发票（bill_invoice，卖方多半没登记增值税）只印总额照账套规则走。去掉这一栏，护栏永远判不出。"""
        from pearnly_core.express_rules.push import ledger
        from pearnly_core.tax_documents import ledger_guard
        only_total = dict(subtotal=None, vat=None, total="1070.00")
        for kind, expected in (("tax_invoice", [ledger_guard.TAX_INVOICE_TOTAL_ONLY]), ("bill_invoice", [])):
            invoice = self.pipeline(voucher(doc(**only_total), kind=kind), 1).pages[0].invoice
            self.assertEqual(invoice.doc_kind, kind)
            self.assertEqual(ledger.reasons({"fields": invoice.model_dump()}), expected, kind)

    def test_policy_kinds_reach_the_document_policy(self):
        slip = self.pipeline(voucher(doc(invoice_number="REF1", seller_tax=None), kind="transfer_slip", entry="not_invoice"), 1)
        self.assertEqual(slip.pages[0].invoice.document_type, "payment_evidence")
        self.assertFalse(slip.pages[0].invoice.is_not_invoice)
        wht = self.pipeline(voucher(doc(wht_amount="30.00"), kind="withholding_certificate", entry="not_invoice"), 1)
        self.assertEqual(wht.pages[0].invoice.document_flag, "withholding_certificate")


class Dms(unittest.TestCase):
    def test_claude_id_card_feeds_the_same_normalizer(self):
        ocr = types.ModuleType("pearnly_core.ocr")
        ocr.MODE_MODEL_MAPS = {"economy": {"flash_lite": "gemini"}}
        ocr.detect_image_mime = lambda data: "image/jpeg"
        ocr.json_from_images = lambda *a, **k: (_ for _ in ()).throw(AssertionError("Claude 路线不许调谷歌"))
        sys.modules["pearnly_core.ocr"] = ocr
        frappe.conf["pearnly_ocr_engine"] = "claude"
        from pearnly_dms.ocr import ocr_id_card
        card = {"is_id_card": True, "people_id": "1100400123452", "prefix": "น.ส.", "first_name_th": "สมหญิง",
                "last_name_th": "ใจดี", "date_of_birth_be": "01/02/2530", "issue_date_be": "01/01/2560",
                "expiry_date_be": "LIFETIME", "address_raw": "1 ม.2", "house_no": "1", "moo": "2", "soi": None, "road": None,
                "subdistrict": "บางนา", "district": "บางนา", "province": "กรุงเทพมหานคร", "zipcode": "10260", "uncertain": []}
        with patch.object(client, "read", return_value={"read": card}):
            result = ocr_id_card.extract(b"jpeg")
        self.assertEqual(result["id_card"]["prefix_name"], "นางสาว")
        self.assertEqual(result["id_card"]["expiry_date_be"], "LIFETIME")
        self.assertEqual(result["id_card"]["birthday_be"], "01/02/2530")
        frappe.conf.clear()


def bank_page(entries, opening="", closing="", no_data=""):
    return {"bank_name": "KASIKORNBANK", "bank_code": "kbank", "account_name": "บริษัท", "account_number": "123-4-56789-0",
            "account_last4": "7890", "period_start": "2026-05-01", "period_end": "2026-05-31", "opening_balance": opening,
            "closing_balance": closing, "no_data_printed": no_data, "entries": entries}


def bank_row(date, deposit=None, withdrawal=None, balance=None):
    return {"transaction_date": date, "transaction_date_raw": date, "description": "TRF", "reference": None,
            "deposit": deposit, "withdrawal": withdrawal, "amount": deposit or withdrawal,
            "direction": "deposit" if deposit else "withdrawal", "balance": balance}


class FakeSource:
    def __init__(self, pages):
        self.page_count, self.rendered = pages, []

    def frame(self, number):
        self.rendered.append(number)
        return types.SimpleNamespace(image_bytes=b"page%d" % number, mime_type="image/jpeg")


class CoworkRecon(unittest.TestCase):
    def read(self, document_type, outcomes, pages):
        from pearnly_cowork.ocr.execution import claude_documents
        calls = []

        def read_page(kind, image, mime, number):
            calls.append((kind, image, number))
            return outcomes[number - 1]
        return claude_documents.read_document(FakeSource(pages), document_type, read_page), calls

    def test_bank_pages_become_the_reconciliation_shape(self):
        page1 = bank_page([bank_row("2026-05-01", deposit="500.00", balance="1500.00")], opening="1000.00", closing="1500.00")
        page2 = bank_page([bank_row("2026-05-02", withdrawal="100.00", balance="1400.00")], opening="1500.00", closing="1400.00")
        legacy, calls = self.read("bank_statement", [outcome(page1), outcome(page2, ("claude-haiku-5-5", "claude-opus-5-5"))], 2)
        self.assertEqual([(k, n) for k, _i, n in calls], [("bank", 1), ("bank", 2)])
        self.assertEqual(legacy["engine"], "claude_v1")
        self.assertEqual([p["document_type"] for p in legacy["pages"]], ["bank_statement"] * 2)
        rows = legacy["pages"][1]["document"]["entries"]
        self.assertEqual((rows[0]["withdrawal"], rows[0]["balance"]), ("100.00", "1400.00"))
        self.assertEqual(legacy["pages"][0]["document"]["opening_balance"], "1000.00")
        self.assertTrue(legacy["pages"][1]["extraction_audit"]["claude"]["escalated"])

    def test_unread_and_no_data_pages(self):
        from pearnly_cowork.ocr.engine.errors import ContentError
        empty = bank_page([], no_data="yes")
        legacy, _calls = self.read("bank_statement", [{"read": None, "stages": []}, outcome(empty)], 2)
        self.assertTrue(legacy["pages"][0]["extraction_audit"]["page_unreadable"])
        self.assertTrue(legacy["pages"][1]["extraction_audit"]["no_data_printed"])
        with self.assertRaises(ContentError):
            self.read("bank_statement", [{"read": None, "stages": []}], 1)

    def test_ledger_opening_from_the_first_printed_balance(self):
        """总账第 1 页漏读「ยอดยกมา」（10-18 闸门 BBL6764）：按第一笔印的余额与借贷倒推期初。"""
        gl = {"period_start": None, "period_end": None, "account_name": None, "account_number": "1113-01", "opening_balance": None,
              "closing_balance": None, "total_debit": None, "total_credit": None, "no_data_printed": None,
              "entries": [{"transaction_date": "2026-02-02", "transaction_date_raw": None, "voucher_no": "FP1", "account_code": None,
                           "description": "x", "debit": "0.00", "credit": "20.00", "amount": "20.00", "direction": "credit",
                           "balance": "-117538.81"},
                          {"transaction_date": "2026-02-02", "transaction_date_raw": None, "voucher_no": "FP2", "account_code": None,
                           "description": "y", "debit": "0.00", "credit": "53988.79", "amount": "53988.79", "direction": "credit",
                           "balance": "-171527.60"}]}
        legacy, _calls = self.read("general_ledger", [outcome(gl)], 1)
        self.assertEqual(legacy["pages"][0]["document"]["opening_balance"], "-117518.81")
        self.assertTrue(legacy["pages"][0]["extraction_audit"]["claude"]["opening_derived"])

    def test_ledger_direction_and_vat_rows_kept(self):
        from pearnly_cowork.reconciliation import vat_parse
        gl = {"period_start": "2026-05-01", "period_end": "2026-05-31", "account_name": "ธนาคาร", "account_number": "1112-01",
              "opening_balance": "100", "closing_balance": "150", "total_debit": None, "total_credit": None, "no_data_printed": None,
              "entries": [{"transaction_date": "2026-05-03", "transaction_date_raw": "03/05/69", "voucher_no": "RV1",
                           "account_code": None, "description": "รับเงิน", "debit": "50", "credit": None, "amount": "50",
                           "direction": "debit", "balance": "150"}]}
        legacy, _calls = self.read("general_ledger", [outcome(gl)], 1)
        self.assertEqual(legacy["pages"][0]["document"]["entries"][0]["direction"], "deposit")
        report = {"seller_name": "บริษัท", "seller_tax": GOOD_TAX, "period_year": "2026", "period_month": "05",
                  "total_subtotal": None, "total_vat": None, "total_total": None,
                  "entries": [{"seq_no": "1", "transaction_date": "2026-05-03", "transaction_date_raw": "03/05/69",
                               "invoice_no": "-", "customer_name": "เงินสด", "customer_tax": None, "customer_branch": None,
                               "subtotal": "100.00", "vat": "7.00", "total": "107.00"}]}
        legacy, calls = self.read("vat_report", [outcome(report)], 1)
        self.assertEqual(calls[0][0], "vat_report")
        self.assertEqual(len(vat_parse.pipeline_rows(legacy, legacy["engine"])), 1)  # 没有字母数字单号的行照企业档保留

    def test_spreadsheet_pages_read_as_text(self):
        from pearnly_cowork.ocr.execution import claude
        from pearnly_cowork.ocr.schema import Page
        pages = tuple(Page(page_number=n, width=0, height=0, avg_confidence=1.0, blocks=[], full_text=f"Invoice | IV00{n}", table_headers=["A", "B"],
                           table_rows=[{"A": "Invoice", "B": f"IV00{n}"}]) for n in (1, 2))
        document = types.SimpleNamespace(pages=pages, page_count=2)
        answers = [outcome(voucher(doc(invoice_number="IV001"))), outcome(voucher(doc(invoice_number="IV002")))]
        with patch.object(claude.client, "read", side_effect=answers) as read:
            body, evidence = claude.recognize_table(document, 2026)
        result = json.loads(body)
        self.assertEqual([p["page_number"] for p in result["pages"]], [1, 2])
        self.assertEqual(result["pages"][1]["invoice"]["invoice_number"], "IV002")
        self.assertEqual(read.call_args_list[0].args[:2], ("voucher", []))
        self.assertIn("IV001", read.call_args_list[0].kwargs["text"])
        self.assertEqual(len(evidence), 2)


class GoogleRefused(unittest.TestCase):
    def test_claude_sites_refuse_google_calls(self):
        frappe.conf["pearnly_ocr_engine"] = "claude"
        with self.assertRaises(client.GoogleRefused):
            client.refuse_google("gemini-3.8-flash")
        frappe.conf["pearnly_ocr_engine"] = "google"
        client.refuse_google("gemini-3.8-flash")
        frappe.conf.clear()


if __name__ == "__main__":
    unittest.main()
