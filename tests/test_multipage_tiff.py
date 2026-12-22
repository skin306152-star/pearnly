#!/usr/bin/env python3
"""多页 TIFF 按帧算页（2026-12-22，限制整改 H15）：扫描仪一份存几页的 TIFF 原来只读第一页、只算 1 页，其余悄悄丢掉。

在生产镜像里跑（镜像里的 Pillow / PyMuPDF），不连站点、不联网、不调识别。票面用纯色块代替，每页一个颜色认页。
"""
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))
for name in [n for n in sys.modules if n.split(".")[0] in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal")]:
    del sys.modules[name]

import frappe  # noqa: E402
from PIL import Image  # noqa: E402

from pearnly_core.claude_ocr import client, engine, pages, server  # noqa: E402
from pearnly_core.desk import heic  # noqa: E402
from pearnly_core.execution.errors import Deferred  # noqa: E402
from pearnly_core.originals import checks, frames, local_file, rules  # noqa: E402

assert Path(frames.__file__).is_relative_to(ROOT), frames.__file__
SITE = "acme.pearnly.com"
OBJECT = f"{SITE}/originals/CWS-{'a' * 48}.tif"


def color(number):
    return tuple(20 + 40 * digit for digit in (number % 6, number // 6 % 6, number // 36))


def tiff(count=3, size=(60, 80), mode="RGB", **options):
    images = [Image.new("RGB", size, color(n)).convert(mode) for n in range(1, count + 1)]
    out = io.BytesIO()
    images[0].save(out, "TIFF", save_all=count > 1, append_images=images[1:], **options)
    return out.getvalue()


def seen(data):
    """这张图是哪一页（按颜色认，JPEG 有一点误差）。"""
    with Image.open(io.BytesIO(data)) as image:
        found = image.convert("RGB").getpixel((image.width // 2, image.height // 2))
    return next((n for n in range(1, 130) if all(abs(a - b) < 15 for a, b in zip(found, color(n)))), None)


def with_thumbnail():
    """一页的 TIFF 后面附一张标成「缩小版」的缩略图（相机、修图软件常见）。"""
    from PIL.TiffImagePlugin import AppendingTiffWriter

    out = io.BytesIO()
    with AppendingTiffWriter(out) as writer:
        Image.new("RGB", (60, 80), color(1)).save(writer, "TIFF")
        writer.newFrame()
        Image.new("RGB", (16, 20), color(2)).save(writer, "TIFF", tiffinfo={254: 1})
    return out.getvalue()


def throw(message, exc=None, *_args, **_kwargs):
    raise (exc or frappe.ValidationError)(message)


class Frames(unittest.TestCase):
    def test_only_a_multipage_tiff_has_more_than_one_page(self):
        self.assertEqual(frames.count(tiff(3)), 3)
        self.assertEqual(frames.count(tiff(1)), 1)
        self.assertEqual(frames.count(with_thumbnail()), 1)
        gif = io.BytesIO()
        Image.new("P", (9, 9)).save(gif, "GIF", save_all=True, append_images=[Image.new("P", (9, 9), 3)] * 3)
        self.assertEqual(frames.count(gif.getvalue()), 1)
        self.assertEqual(frames.count(b"%PDF-1.7"), 1)

    def test_a_single_page_is_returned_untouched(self):
        for data in (tiff(1), with_thumbnail()):
            self.assertIs(frames.single(data, 1), data)
            with self.assertRaises(ValueError):
                frames.single(data, 2)

    def test_every_page_comes_out_in_order(self):
        for options in ({}, {"compression": "tiff_lzw"}, {"compression": "jpeg"}):
            data = tiff(3, **options)
            self.assertEqual([seen(frames.single(data, n)) for n in (1, 2, 3)], [1, 2, 3], options)
        fax = tiff(4, mode="1", compression="group4")
        self.assertEqual(frames.count(fax), 4)
        with Image.open(io.BytesIO(frames.single(fax, 4))) as image:
            self.assertEqual((image.mode, image.size), ("1", (60, 80)))
        for wrong in (0, 4, True, "1"):
            with self.assertRaises(ValueError):
                frames.single(tiff(3), wrong)

    def test_a_file_on_disk_is_counted_the_same(self):
        with tempfile.NamedTemporaryFile(suffix=".tif") as handle:
            handle.write(tiff(3))
            handle.flush()
            self.assertEqual(frames.count(local_file.LocalFile(handle.name)), 3)
            self.assertEqual(checks.inspect("s.tif", local_file.LocalFile(handle.name))["page_count"], 3)


class Upload(unittest.TestCase):
    def test_pages_are_registered_and_the_pdf_limit_applies(self):
        meta = checks.inspect("scan.TIF", tiff(3))
        self.assertEqual((meta["kind"], meta["page_count"]), ("image", 3))
        self.assertEqual(checks.inspect("scan.tiff", tiff(1))["page_count"], 1)
        most = rules.MAX_PDF_PAGES
        self.assertEqual(checks.inspect("scan.tif", tiff(most, (8, 8)))["page_count"], most)
        with self.assertRaises(checks.Rejected) as refused:
            checks.inspect("scan.tif", tiff(most + 1, (8, 8)))
        self.assertEqual(refused.exception.code, "pdf_pages")
        with self.assertRaises(rules.OcrInputError):
            rules.validate_input_metadata("scan.tif", 9, image_page_count=most + 1)

    def test_a_file_cut_off_in_the_middle_is_refused_not_shortened(self):
        data = tiff(3)
        for size in (len(data) * 2 // 3, len(data) - 40):
            with self.assertRaises(checks.Rejected):
                checks.inspect("scan.tif", data[:size])

    def test_each_page_has_its_own_preview(self):
        data = tiff(3)
        self.assertEqual([seen(checks.render_page("image", data, n)) for n in (1, 2, 3)], [1, 2, 3])
        with self.assertRaises(checks.Rejected):
            checks.render_page("image", data, 4)


class Prepared(unittest.TestCase):
    def test_pages_are_drawn_by_range(self):
        data = tiff(10)
        self.assertEqual([seen(jpeg) for _m, jpeg in pages.prepare([(data, "image/tiff")], first=8, last=10)], [8, 9, 10])
        mixed = [(tiff(1), "image/tiff"), (data, "image/tiff")]
        self.assertEqual(pages.total(mixed), 11)
        self.assertEqual([seen(jpeg) for _m, jpeg in pages.prepare(mixed, first=1, last=3)], [1, 1, 2])

    def test_a_single_page_tiff_is_drawn_exactly_as_before(self):
        from PIL import ImageOps

        data = tiff(1, (2400, 1800))
        turned, _mime = pages.upright(data, "image/tiff")
        before = pages._save(ImageOps.exif_transpose(Image.open(io.BytesIO(turned))).convert("RGB"))
        self.assertEqual(pages.jpeg(data, "image/tiff"), [before])

    def test_turning_the_whole_file_never_drops_pages(self):
        data = tiff(3)
        self.assertEqual(pages.upright(data, "image/tiff"), (data, "image/tiff"))

    def test_the_site_and_oracle_draw_the_same_page_for_reconciliation(self):
        from pearnly_core.ocr_models import orient
        from pearnly_cowork.ocr.inputs_runtime.source import InputRuntimeError, PageSource

        data = tiff(3)
        with PageSource(data, "s.tif", expected_page_count=3, orient=lambda d, m: orient.orient(d, m)) as source:
            for number in (1, 2, 3):
                frame = source.frame(number)
                self.assertEqual(pages.frame(data, "image/tiff", number), (frame.image_bytes, frame.mime_type))
                self.assertEqual(seen(frame.image_bytes), number)
        with PageSource(data, "s.tif", expected_page_count=1) as source:  # 以前登记成 1 页的：照读第一页，不报错
            self.assertEqual((source.page_count, seen(source.frame(1).image_bytes)), (1, 1))
        with self.assertRaises(InputRuntimeError):
            PageSource(data, "s.tif", expected_page_count=2)


class Stored:
    """两台一起跑：站点侧真的 ``client``，甲骨文侧真的 ``server`` 读盘上的原件；只有调 Claude 换成「每页一张票」。"""

    def __init__(self, content, old=False):
        self.content, self.old, self.paid, self.points = content, old, [], {}
        self.sha = hashlib.sha256(content).hexdigest()

    def checkpoint(self, key, state=None, body=None):
        if state:
            self.points[key] = {"state": state, "body": body}
        return self.points.get(key)

    def post(self, _path, body, timeout=None):
        try:
            if body.get("originals"):
                images, total, page_range = server.stored_set(body["originals"], orient=True, page_range=body.get("page_range"))
            else:
                images, total, page_range = server.stored_pages(body["original"], body.get("page_range"))
        except ValueError:
            raise Deferred("oracle_error", 10) from None  # 甲骨文回 400，``internal`` 抛的就是这个
        self.paid.append(page_range)
        read = {"doc_kind": "receipt", "entry": "enter", "copy_marking": "none", "uncertain": [], "documents": [
            {"page": n, "invoice_number": f"A{seen(data)}", "total": "1", "lines": []} for n, (_m, data) in enumerate(images, 1)]}
        return {"read": read, "stages": [], "escalated": False, "why": [], "usd": 0, "seconds": 0, "page_total": total,
                "page_range": page_range}

    def run(self, call):
        old = [mock.patch.object(pages, "count", lambda data, media: 1),
               mock.patch.object(pages.frames, "count", lambda data: 1)] if self.old else []
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, SITE, "originals"))
            Path(root, OBJECT).write_bytes(self.content)
            patches = [mock.patch.dict(os.environ, {"ORIGINALS_ROOT": root}), mock.patch.object(client, "internal", self.post),
                       mock.patch.object(client.ledger, "record"),
                       mock.patch("pearnly_core.execution.work.checkpoint", self.checkpoint), *old]
            for patch in patches:
                patch.start()
            try:
                return call((OBJECT, self.sha))
            finally:
                for patch in reversed(patches):
                    patch.stop()


def numbers(outcome):
    return [doc["invoice_number"] for doc in outcome["read"]["documents"]]


class SiteAndOracle(unittest.TestCase):
    def test_new_site_and_new_oracle_read_every_page(self):
        for count in (3, 12):
            both = Stored(tiff(count))
            got = both.run(lambda ref: client.read_original("voucher", *ref, frames=count))
            self.assertEqual(numbers(got), [f"A{n}" for n in range(1, count + 1)])
            self.assertFalse(got.get("pages_unread"))

    def test_new_site_and_old_oracle_wait_without_paying_or_dropping_pages(self):
        both = Stored(tiff(3), old=True)
        with self.assertRaises(Deferred):
            both.run(lambda ref: client.read_original("voucher", *ref, frames=3))
        self.assertEqual((both.paid, both.points), ([], {}))
        both.old = False  # 甲骨文升级后同一份接着读
        self.assertEqual(numbers(both.run(lambda ref: client.read_original("voucher", *ref, frames=3))), ["A1", "A2", "A3"])

    def test_new_site_and_old_oracle_wait_for_a_reconciliation_page(self):
        both = Stored(tiff(3), old=True)
        self.assertEqual(numbers(both.run(lambda ref: client.read_original("bank", *ref, page=1))), ["A1"])
        with self.assertRaises(Deferred):
            both.run(lambda ref: client.read_original("bank", *ref, page=2))

    def test_old_site_and_new_oracle_keep_every_slip(self):
        """旧站点登记成 1 页、请求不带页范围：新甲骨文读全部页，站点把票都放在第 1 页，一张不丢。"""
        from pearnly_cowork.ocr.execution import claude

        both = Stored(tiff(3))
        got = both.run(lambda ref: client.read_original("voucher", *ref))
        self.assertEqual(numbers(got), ["A1", "A2", "A3"])
        first = claude.to_pipeline(got, 1, 2026).pages[0].invoice
        self.assertEqual([first.invoice_number, *[d.invoice_number for d in first.additional_invoices]], ["A1", "A2", "A3"])

    def test_requests_for_every_other_file_are_unchanged(self):
        single = Stored(tiff(1))
        single.run(lambda ref: client.read_original("voucher", *ref, frames=1))
        self.assertEqual(list(single.points), [f"claude:voucher:original:{single.sha}:"])

    def test_erp_attachments_on_oracle_read_every_page(self):
        both = Stored(tiff(3))
        got = both.run(lambda ref: client.read_originals("voucher", [ref]))
        self.assertEqual(numbers(got), ["A1", "A2", "A3"])


class Products(unittest.TestCase):
    def setUp(self):
        for target, value in (("frappe.throw", throw), ("pearnly_core.desk.heic._", lambda text, *a, **kw: text)):
            patch = mock.patch(target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_cowork_gives_three_slips_on_three_pages(self):
        from pearnly_cowork.ocr.execution import claude

        both = Stored(tiff(3))
        body, _evidence = both.run(lambda ref: claude.recognize_original(ref, "scan.tif", 3, 2026))
        result = claude.PipelineResult.model_validate_json(body, context={"anchor_year": 2026})
        self.assertEqual([(p.page_number, p.invoice.invoice_number) for p in result.pages], [(1, "A1"), (2, "A2"), (3, "A3")])
        self.assertEqual(both.paid, [[1, 3]])

    def test_erp_reads_and_bills_every_page_from_this_server(self):
        from pearnly_erp_portal.recognition import billing, originals

        data = tiff(3)
        with mock.patch.object(originals.registered, "content", return_value=data), \
                mock.patch.object(originals, "_", lambda text: text):
            images, hashes = originals.contents([("F1", "image/tiff")])
            self.assertEqual(([seen(image) for image, _m in images], billing.pages(images)), ([1, 2, 3], 3))
            self.assertEqual(hashes, [hashlib.sha256(data).hexdigest()])
        single = tiff(1)
        with mock.patch.object(originals.registered, "content", return_value=single):
            self.assertEqual(originals.contents([("F1", "image/tiff")])[0], [(single, "image/tiff")])
        with mock.patch.object(originals.registered, "content", return_value=tiff(rules.MAX_PDF_PAGES + 1, (8, 8))), \
                mock.patch.object(originals, "_", lambda text: text), self.assertRaises(frappe.ValidationError):
            originals.contents([("F1", "image/tiff")])

    def test_the_conversation_keeps_every_page_as_a_pdf(self):
        import pymupdf

        for data in (tiff(3), tiff(3, mode="1", compression="group4")):
            content, name, mime = heic.for_chat(data, "scan.TIFF")
            self.assertEqual((name, mime), ("scan.pdf", "application/pdf"))
            with pymupdf.open(stream=content, filetype="pdf") as document:
                self.assertEqual(len(document), 3)
        drawn = pages.prepare([(heic.for_chat(tiff(3), "a.tif")[0], "application/pdf")])
        self.assertEqual([seen(jpeg) for _m, jpeg in drawn], [1, 2, 3])
        self.assertEqual(heic.for_chat(tiff(1), "one.tif")[1:], ("one.jpg", "image/jpeg"))
        with self.assertRaises(frappe.ValidationError):
            heic.for_chat(tiff(rules.MAX_PDF_PAGES + 1, (8, 8)), "big.tif")

    def test_a_page_added_to_a_document_keeps_the_right_pages(self):
        import pymupdf
        from pearnly_cowork.assistant import into_document

        merged = into_document.combine([(tiff(3), "a.tif", [2]), (tiff(2), "b.tif", None)])
        with pymupdf.open(stream=merged, filetype="pdf") as document:
            self.assertEqual(len(document), 3)
        self.assertEqual([seen(jpeg) for _m, jpeg in pages.prepare([(merged, "application/pdf")])], [2, 1, 2])


if __name__ == "__main__":
    unittest.main()
