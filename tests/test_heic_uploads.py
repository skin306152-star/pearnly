"""iPhone 照片（HEIC / HEIF）收文件时转成 JPEG（2026-10-02）。在生产镜像里跑（用镜像里的 frappe 与 pi-heif），不连站点。"""
import base64
import importlib.util
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork"):
    sys.path.insert(0, str(ROOT / "apps" / app))
for name in [n for n in sys.modules if n.split(".")[0] in ("pearnly_core", "pearnly_cowork")]:
    del sys.modules[name]

import frappe  # noqa: E402

from pearnly_core.desk import heic  # noqa: E402

assert Path(heic.__file__).is_relative_to(ROOT), heic.__file__
SAMPLE = (ROOT / "tests/fixtures/synthetic-64x48.heic").read_bytes()  # 合成纯色图（sips 生成），不含任何真实内容
HAS_DECODER = importlib.util.find_spec("pi_heif") is not None


def _throw(message, exc=None, *args, **kwargs):
    raise (exc or frappe.ValidationError)(message)


class Heic(unittest.TestCase):
    def setUp(self):
        for target, value in (("frappe.throw", _throw), ("frappe._", lambda text, *a, **kw: text),
                              ("pearnly_core.desk.heic._", lambda text, *a, **kw: text)):  # 没有站点，不加载翻译
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    def test_recognised_by_content_not_by_name(self):
        self.assertTrue(heic.is_heic(SAMPLE))
        self.assertFalse(heic.is_heic(b"\xff\xd8\xff\xe0" + b"\0" * 20))
        self.assertFalse(heic.is_heic(b""))
        self.assertEqual(heic.jpeg_name("IMG_0001.HEIC"), "IMG_0001.jpg")
        self.assertEqual(heic.jpeg_name("scan.heif"), "scan.jpg")
        self.assertEqual(heic.jpeg_name("renamed"), "renamed.jpg")

    def test_tiff_and_bmp_become_jpeg_for_the_conversation(self):
        """12-03：CC 对话附件收 TIFF / BMP，收件时转 JPEG（对话模型不收这两种）；按文件头认，多帧 TIFF 取第一帧。"""
        from PIL import Image

        for fmt, head in (("TIFF", b"II*\x00"), ("BMP", b"BM")):
            buffer = io.BytesIO()
            Image.new("RGB", (40, 30), (200, 10, 10)).save(buffer, fmt)
            data = buffer.getvalue()
            self.assertTrue(data.startswith(head) or fmt == "TIFF" and data.startswith(b"MM\x00*"), fmt)
            self.assertTrue(heic.needs_jpeg(data[:16]), fmt)
            with Image.open(io.BytesIO(heic.to_jpeg(data))) as image:
                self.assertEqual((image.format, image.size), ("JPEG", (40, 30)), fmt)
        self.assertFalse(heic.needs_jpeg(b"\xff\xd8\xff\xe0" + b"\0" * 20))
        self.assertFalse(heic.needs_jpeg(b"%PDF-1.7"))
        self.assertFalse(heic.needs_jpeg(b"BMW,100\nBMX,200\n"))  # BM 开头的 CSV 不是位图
        self.assertEqual(heic.jpeg_name("scan.TIF"), "scan.jpg")
        self.assertEqual(heic.jpeg_name("scan.tiff"), "scan.jpg")
        self.assertEqual(heic.jpeg_name("old.bmp"), "old.jpg")

    @unittest.skipUnless(HAS_DECODER, "pi-heif 只在新镜像里有")
    def test_photo_becomes_a_jpeg_of_the_same_size(self):
        from PIL import Image

        out = heic.to_jpeg(SAMPLE)
        self.assertEqual(out[:3], b"\xff\xd8\xff")
        with Image.open(io.BytesIO(out)) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (64, 48)))

    def test_damaged_photo_is_refused_in_words(self):
        with self.assertRaises(frappe.ValidationError) as caught:
            heic.to_jpeg(SAMPLE[:120])
        self.assertIn("JPEG", str(caught.exception))

    @unittest.skipUnless(HAS_DECODER, "pi-heif 只在新镜像里有")
    def test_native_uploads_are_converted_before_they_are_stored(self):
        doc = SimpleNamespace(content=SAMPLE, decode=False, file_name="IMG_0001.HEIC")
        heic.convert_file(doc)
        self.assertEqual((doc.content[:3], doc.file_name, doc.decode), (b"\xff\xd8\xff", "IMG_0001.jpg", False))
        encoded = SimpleNamespace(content="data:image/heic;base64," + base64.b64encode(SAMPLE).decode(), decode=True,
                                  file_name="photo.heic")
        heic.convert_file(encoded)
        self.assertEqual((encoded.content[:3], encoded.file_name, encoded.decode), (b"\xff\xd8\xff", "photo.jpg", False))

    @unittest.skipUnless(HAS_DECODER, "pi-heif 只在新镜像里有")
    def test_the_bytes_that_reach_the_disk_are_already_a_jpeg(self):
        """D-156：官方 ``File.before_insert`` 里就存盘，转换要赶在它前面。"""
        from pearnly_core.originals.registered import RegisteredFile

        stored = []

        class Native:
            def before_insert(self):
                stored.append((self.file_name, self.content[:3]))

        class File(RegisteredFile, Native):
            content, decode, file_name = SAMPLE, False, "IMG_0001.HEIC"

        File().before_insert()
        self.assertEqual(stored, [("IMG_0001.jpg", b"\xff\xd8\xff")])

    def test_a_broken_jpeg_is_refused_in_words_and_a_good_one_is_not_touched(self):
        """D-156：框架存 .jpg 前先去 EXIF，坏图在那里抛 PIL 的错，页面上是「500 上传出错」；换成那句话。好图、别的错一概照旧。"""
        from PIL import Image

        from frappe.utils.image import strip_exif_data
        from pearnly_core.originals.registered import RegisteredFile

        out, exif = io.BytesIO(), Image.Exif()
        exif[0x0112] = 6
        Image.effect_noise((64, 48), 60).save(out, "JPEG", exif=exif)
        turned, kept = out.getvalue(), []  # 手机竖拍：带方向，框架会转正后存

        class Native:
            wrong = None

            def __init__(self, content, file_name="IMG_1.JPG"):
                self._content, self.file_name = content, file_name

            def save_file(self, content=None, decode=False):
                if self.wrong:
                    raise self.wrong
                kept.append(strip_exif_data(self._content, "image/jpeg"))

        class File(RegisteredFile, Native):
            pass

        with patch.object(heic.frappe, "clear_messages") as cleared:
            for broken in (b"not a picture", turned[:-400]):
                with self.assertRaises(frappe.ValidationError) as caught:
                    File(broken).save_file()
                self.assertIn("JPEG", str(caught.exception))
            self.assertEqual(cleared.call_count, 2)  # 上传时先压缩过的，框架会留一句 PIL 的英文，不带给人看
        good = File(turned)
        good.save_file()
        self.assertEqual((good._content, len(kept)), (turned, 1))
        for wrong, content, name in ((OSError("disk full"), turned, "a.jpg"), (frappe.PermissionError("no"), b"broken", "a.jpg"), (OSError("x"), b"broken", "a.png")):
            one = File(content, name)
            one.wrong = wrong
            with self.assertRaises(type(wrong)) as caught:
                one.save_file()
            self.assertIs(caught.exception, wrong)

    def test_an_original_keeps_every_byte_until_the_product_stores_it(self):
        """Cowork 原件要连 EXIF 原样留着（`files.guard._save_original`）：共用层在它前面不碰内容（12-28 集成审查）。"""
        from PIL import Image

        out, exif = io.BytesIO(), Image.Exif()
        exif[270] = "Synthetic evidence"
        Image.new("RGB", (20, 20)).save(out, "JPEG", exif=exif)
        doc = SimpleNamespace(content=out.getvalue(), decode=False, file_name="CWS-1.jpg")
        heic.convert_file(doc)
        self.assertEqual((doc.content, doc.file_name), (out.getvalue(), "CWS-1.jpg"))

    def test_only_pictures_a_page_can_show_are_viewable(self):
        from PIL import Image

        def made(kind):
            out = io.BytesIO()
            Image.new("RGB", (4, 4), "white").save(out, kind)
            return out.getvalue()

        self.assertEqual([heic.is_viewable(made(kind)) for kind in ("JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF")],
                         [True, True, True, True, True, False])
        self.assertEqual([heic.is_viewable(data) for data in (SAMPLE[:120], b"not a picture", b"")], [False] * 3)

    def test_a_200_megapixel_photo_is_not_taken_for_a_broken_one(self):
        from PIL import Image

        out = io.BytesIO()
        Image.new("L", (2000, 100), "white").save(out, "JPEG")
        with patch.object(Image, "MAX_IMAGE_PIXELS", 90_000):  # 两倍以上 PIL 就拒绝打开；不真造两亿像素的图
            self.assertRaises(Image.DecompressionBombError, Image.open, io.BytesIO(out.getvalue()))
            self.assertTrue(heic.is_viewable(out.getvalue()))

    def test_a_store_that_is_away_is_not_taken_for_a_broken_photo(self):
        from pearnly_core.execution.errors import Deferred
        from pearnly_core.originals import registered

        doc = SimpleNamespace(name="F1", file_name="ERO-x.bin", file_url="/private/files/ERO-x.bin", owner="a", attached_to_name="E")

        def read(error):
            def away(_doc):
                raise error
            return away

        with patch.object(heic, "viewable_file", lambda name: False), patch.object(heic.frappe, "get_doc", lambda *a: doc):
            for error in (Deferred("oracle_unreachable"), ConnectionError("google")):  # 甲骨文、谷歌存储各自的错法
                with patch.object(registered, "content", read(error)), patch.object(registered, "entry", lambda _doc: {"ref": "r"}):
                    with self.assertRaises(frappe.ValidationError) as caught:
                        heic.as_photo("F1")
                    self.assertEqual(str(caught.exception), "upload.deferred")
            with patch.object(registered, "content", read(FileNotFoundError())), patch.object(registered, "entry", lambda _doc: None):
                self.assertIsNone(heic.as_photo("F1"))  # 存本机的、盘上没了：照旧按读不出

    def test_a_photo_claimed_while_it_was_being_turned_is_kept(self):
        """转码、存放要一会儿：这期间被别的单挂走的原件不删；没人挂的照旧删掉。"""
        from PIL import Image

        from pearnly_core.originals import registered

        out = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(out, "TIFF")
        doc = SimpleNamespace(name="F1", file_name="a.tif", file_url="/private/files/a.tif", owner="a", attached_to_name=None)
        made = SimpleNamespace(name="F2")
        made.insert = lambda **kwargs: made
        for claimed, deleted in (("STI-1", 0), (None, 1)):
            db = MagicMock()
            db.get_value.return_value = SimpleNamespace(owner="a", attached_to_name=claimed)
            with patch.object(heic, "viewable_file", lambda name: False), patch.object(heic.frappe, "get_doc", lambda value, *a: made if isinstance(value, dict) else doc), \
                    patch.object(registered, "content", lambda _doc: out.getvalue()), patch.object(registered, "entry", lambda _doc: None), \
                    patch.object(heic.frappe, "db", db), patch.object(heic.frappe, "session", SimpleNamespace(user="a")), \
                    patch.object(heic.frappe, "cache", MagicMock()), patch.object(heic.frappe, "delete_doc") as delete:
                self.assertEqual(heic.as_photo("F1"), "F2")
            self.assertEqual(delete.call_count, deleted)
            self.assertTrue(db.get_value.call_args.kwargs["for_update"])

    def test_other_files_are_left_alone(self):
        jpeg = SimpleNamespace(content=b"\xff\xd8\xff\xe0" + b"\0" * 40, decode=False, file_name="a.heic")
        heic.convert_file(jpeg)
        self.assertEqual(jpeg.file_name, "a.heic")
        by_url = SimpleNamespace(content=None, file_name="b.heic")
        heic.convert_file(by_url)
        self.assertEqual(by_url.file_name, "b.heic")
        text = SimpleNamespace(content="hello", decode=False, file_name="note.txt")
        heic.convert_file(text)
        self.assertEqual(text.content, "hello")

    def test_a_picture_named_as_another_kind_gets_the_name_of_what_it_is(self):
        """D-185：框架上传器在手机上「拍照」，交来的是 JPEG、名字却写死 ``capture_….png``；下载、打包都照登记的名字给扩展名。"""
        jpeg, png = b"\xff\xd8\xff\xe0" + b"\0" * 40, b"\x89PNG\r\n\x1a\n" + b"\0" * 40
        self.assertEqual(heic.true_name("capture_2026_12_28.png", jpeg), "capture_2026_12_28.jpg")
        self.assertEqual(heic.true_name("Scan.JPG", png), "Scan.png")
        self.assertEqual(heic.true_name("a.b.png", b"GIF89a" + b"\0" * 10), "a.b.gif")
        self.assertEqual(heic.true_name("x.jpg", b"RIFF\x10\0\0\0WEBPVP8 "), "x.webp")
        for kept, content in (("photo.jpeg", jpeg), ("photo.JPG", jpeg), ("shot.png", png), ("bill.pdf", jpeg), ("noext", jpeg),
                              ("list.csv", png), ("odd.png", b"not a picture"), ("short.png", b""), ("a.heic", jpeg), (".png", jpeg)):
            self.assertEqual(heic.true_name(kept, content), kept, kept)
        native = SimpleNamespace(content=jpeg, decode=False, file_name="capture_1.png")
        heic.convert_file(native)
        self.assertEqual((native.file_name, native.content, native.decode), ("capture_1.jpg", jpeg, False))  # 只改名，字节不动
        encoded = SimpleNamespace(content="data:image/png;base64," + base64.b64encode(jpeg).decode(), decode=True, file_name="capture_2.png")
        heic.convert_file(encoded)
        self.assertEqual((encoded.file_name, encoded.decode), ("capture_2.jpg", True))
        self.assertTrue(encoded.content.startswith("data:image/png;base64,"))

    def test_originals_are_registered_under_the_name_of_what_they_are(self):
        from pearnly_core.originals import registered

        jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 40
        with patch.object(registered.store, "put", return_value=None) as put:
            self.assertIsNone(registered.put("ERO-" + "0" * 48, "capture_1.png", jpeg))
        self.assertEqual(put.call_args.args[1:], (".jpg", "capture_1.jpg", jpeg))
        service = (ROOT / "apps/pearnly_cowork/pearnly_cowork/files/service.py").read_text()
        self.assertIn("heic.true_name(filename, local_file.head(content, 16))", service.split("def _heic_as_jpeg", 1)[1].split("\n\n\n", 1)[0])

    def test_a_picture_registered_before_names_followed_the_content_is_still_the_same_one(self):
        """改名之前登记的那条，指纹里是当时的名字；同一个请求号再来（对话附件再识别）要认它，换了内容的照旧不认。"""
        from pearnly_cowork.files import service

        jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 40

        def meta(name, digest="d1"):
            return {"filename": name, "suffix": name[name.rindex("."):].lower(), "kind": "image", "sha256": digest}
        with patch.object(service.frappe, "db", MagicMock()) as db:
            def asked(given, stored):
                db.get_value.return_value = service._fingerprint(None, stored)
                return service._registered_as("CWS-1", given, jpeg, None, meta("a.jpg"))
            new = service._fingerprint(None, meta("a.jpg"))
            self.assertEqual(asked("a.png", meta("a.png")), service._fingerprint(None, meta("a.png")))
            self.assertEqual(asked("C:\\x\\a.PNG", meta("a.PNG")), service._fingerprint(None, meta("a.PNG")))
            self.assertEqual(asked("a.png", meta("a.png", "d2")), new)  # 换了内容
            self.assertEqual(asked("a.png", meta("b.png")), new)  # 换了名字
            self.assertEqual(asked("a.avif", meta("a.jpg")), new)  # 原名的类型不收：不再拿它去检查一遍
            db.get_value.reset_mock()
            self.assertEqual(asked("a.jpg", meta("a.jpg")), new)
            db.get_value.assert_not_called()  # 没改过名的不多查一次

    def test_wired_into_every_product_and_the_image(self):
        hooks = (ROOT / "apps/pearnly_core/pearnly_core/hooks.py").read_text()
        self.assertNotIn("heic.convert_file", hooks)  # 文档事件跑在存盘之后（D-156），要在扩展类里转
        self.assertIn('extend_doctype_class = {"File": ["pearnly_core.originals.registered.RegisteredFile"]}', hooks)
        self.assertIn('"pi-heif==1.4.0"', (ROOT / "infrastructure/images/frappe.Dockerfile").read_text())
        service = (ROOT / "apps/pearnly_cowork/pearnly_cowork/files/service.py").read_text()
        self.assertIn("filename, content = _heic_as_jpeg(filename, content)", service)
        self.assertIn('return {"direct": 0}', service.split("def begin_direct", 1)[1].split("_direct_target", 1)[0])
        # ERP 识别前的转 JPEG 在采购 / 销售共用的取原件那一步（统一原件层，ADR-024）；附件新上传时先转好再交原件层
        reading = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/recognition/originals.py").read_text()
        self.assertIn("heic.to_jpeg(content)", reading.split("def contents", 1)[1])
        for product in ("sales", "purchasing"):
            source = (ROOT / f"apps/pearnly_erp_portal/pearnly_erp_portal/{product}/recognition.py").read_text()
            self.assertIn("originals.contents(chosen)", source)
        registration = (ROOT / "apps/pearnly_core/pearnly_core/originals/registered.py").read_text()
        # 11-12 起原件也可能是磁盘上的一份（ADR-028 第 2 步）：看文件头认，认出来整份读出来转
        put = registration.split("def put", 1)[1].split("def create", 1)[0]
        self.assertIn("heic.is_heic(local_file.head(content, 16))", put)
        self.assertIn("heic.to_jpeg(local_file.as_bytes(content))", put)


if __name__ == "__main__":
    unittest.main()
