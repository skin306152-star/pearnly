#!/usr/bin/env python3
"""甲骨文原件存储（ADR-023）：签名地址、甲骨文上的服务（真起 HTTP，临时目录当存储）、按原件地址交 Claude 的读法。
不连 Frappe、不联网；在生产镜像里跑（要 pymupdf、Pillow）。"""
import base64
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork"):
    sys.path.insert(0, str(ROOT / "apps" / app))

from pearnly_core.originals import links as edge_links  # noqa: E402

KEY = "k" * 64
SITE = "erpcowork.pearnly.com"
NAME = edge_links.object_name(SITE, "CWS-" + "a" * 48, ".jpg")


def jpeg(color="white"):
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), color).save(buffer, "JPEG")
    return buffer.getvalue()


class Links(unittest.TestCase):
    def test_signature_binds_every_parameter(self):
        url = edge_links.upload_url("https://originals.pearnly.com", KEY, NAME, 1234, now=1000)
        query = dict(part.split("=", 1) for part in urlsplit(url).query.split("&"))
        self.assertTrue(edge_links.verify(KEY, "PUT", NAME, query["e"], query["s"], 1234, now=1000))
        self.assertFalse(edge_links.verify(KEY, "PUT", NAME, query["e"], query["s"], 1235, now=1000))  # 改大小
        self.assertFalse(edge_links.verify(KEY, "GET", NAME, query["e"], query["s"], 1234, now=1000))  # 换方法
        self.assertFalse(edge_links.verify(KEY, "PUT", NAME, query["e"], query["s"], 1234, now=10_000))  # 过期
        self.assertFalse(edge_links.verify("other", "PUT", NAME, query["e"], query["s"], 1234, now=1000))  # 别的密钥

    def test_object_names_cannot_escape(self):
        for bad in ("../etc/passwd", f"{SITE}/originals/../../x.jpg", f"{SITE}/previews/CWS-{'a' * 48}.jpg",
                    f"{SITE}/originals/CWS-{'a' * 47}.jpg", "/abs/originals/CWS-x.jpg"):
            self.assertFalse(edge_links.valid_object(bad), bad)
        stored = edge_links.url_of(NAME, "f" * 64)
        self.assertEqual(edge_links.parse_url(stored), (NAME, "f" * 64))
        self.assertIsNone(edge_links.parse_url("gs://bucket/x#1"))
        self.assertEqual(edge_links.preview_prefix(NAME), f"{SITE}/previews/CWS-{'a' * 48}/")


class Server(unittest.TestCase):
    def setUp(self):
        from pearnly_core.originals import server as edge_server
        self.edge = edge_server
        self.dir = tempfile.mkdtemp()
        self.env = patch.dict(os.environ, {"ORIGINALS_ROOT": self.dir})
        self.env.start()
        self.server = edge_server.public_server(0, KEY)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.env.stop()

    def request(self, method, url, body=None, headers=None):
        parts = urlsplit(url)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request(method, parts.path + "?" + parts.query, body=body, headers=headers or {})
        response = connection.getresponse()
        try:
            return response.status, response.read(), dict(response.getheaders())
        finally:
            connection.close()

    def put(self, content, size=None, name=NAME):
        url = edge_links.upload_url("http://x", KEY, name, len(content) if size is None else size)
        return self.request("PUT", url, content, {"Content-Type": "application/octet-stream"})

    def disk(self, percent):
        """存放处那块盘装作用了百分之几。"""
        usage = types.SimpleNamespace(total=100, used=percent, free=100 - percent)
        return patch.object(self.edge.shutil, "disk_usage", return_value=usage)

    def test_a_small_picture_is_drawn_once_and_goes_with_the_original(self):
        from PIL import Image
        buffer = io.BytesIO()
        Image.effect_noise((1024, 768), 60).convert("RGB").save(buffer, "JPEG", quality=80)
        content = buffer.getvalue()
        self.put(content)
        sha = hashlib.sha256(content).hexdigest()
        url = edge_links.thumb_url("http://x", KEY, NAME, sha)
        status, picture, headers = self.request("GET", url)
        self.assertEqual((status, headers["Content-Type"]), (200, "image/webp"))
        self.assertEqual(max(Image.open(io.BytesIO(picture)).size), 480)
        self.assertLess(len(picture), len(content) / 2)
        age = int(headers["Cache-Control"].split("max-age=")[1].split(",")[0])
        self.assertTrue(6 * 3600 - 60 <= age <= 12 * 3600, age)
        folder = Path(self.dir, edge_links.preview_prefix(NAME))
        self.assertEqual(len(list(folder.iterdir())), 1)
        self.assertEqual(self.request("GET", url)[1], picture)
        self.assertEqual(self.request("GET", url.replace("/t/", "/p/") + "&k=image&n=1")[0], 403)  # 小图的地址换不来大图
        self.edge.delete({"objects": [NAME]})
        self.assertFalse(folder.exists())
        self.assertEqual(self.request("GET", url)[0], 404)

    def test_a_small_picture_address_stays_the_same_for_hours(self):
        start = 1_800_000_000 // edge_links.THUMB_STEP * edge_links.THUMB_STEP
        sha = "f" * 64
        first = edge_links.thumb_url("http://x", KEY, NAME, sha, now=start)
        self.assertEqual(first, edge_links.thumb_url("http://x", KEY, NAME, sha, now=start + edge_links.THUMB_STEP - 1))
        self.assertNotEqual(first, edge_links.thumb_url("http://x", KEY, NAME, sha, now=start + edge_links.THUMB_STEP))
        query = dict(part.split("=", 1) for part in urlsplit(first).query.split("&"))
        self.assertEqual(int(query["e"]) - start, edge_links.THUMB_SECONDS)
        self.assertFalse(edge_links.verify(KEY, "THUMB", NAME, query["e"], query["s"], sha, now=start + 12 * 3600 + 1))

    def test_small_pictures_come_in_one_batch_as_jpeg(self):
        from PIL import Image
        content, other = jpeg(), NAME.replace("a" * 48, "b" * 48)
        document = NAME.replace(".jpg", ".pdf")
        self.put(content)
        self.put(b"%PDF-1.4 nothing", name=document)
        sha = hashlib.sha256(content).hexdigest()
        ask = lambda *objects: self.edge.route("/v1/originals/small", {"objects": [list(one) for one in objects]}, may_delete=False)  # noqa: E731
        status, found = ask((NAME, sha), (other, sha), (NAME, "0" * 64), (document, hashlib.sha256(b"%PDF-1.4 nothing").hexdigest()), (NAME, sha))
        self.assertEqual((status, [bool(one) for one in found["data"]]), (200, [True, False, False, False, True]))
        with Image.open(io.BytesIO(base64.b64decode(found["data"][0]))) as picture:
            self.assertEqual((picture.format, picture.size), ("JPEG", (480, 360)))
        self.assertEqual(ask(), (200, {"data": []}))
        for bad in ([["../../etc/passwd", sha]], [[NAME]], "x", [[NAME, sha]] * (self.edge.SMALL_LIMIT + 1)):
            self.assertEqual(self.edge.route("/v1/originals/small", {"objects": bad})[0], 400)

    def test_a_document_has_no_small_picture(self):
        name = NAME.replace(".jpg", ".pdf")
        content = b"%PDF-1.4 nothing"
        self.put(content, name=name)
        url = edge_links.thumb_url("http://x", KEY, name, hashlib.sha256(content).hexdigest())
        self.assertEqual(self.request("GET", url)[0], 422)

    def test_a_filling_disk_stops_pictures_first_then_everything(self):
        content = jpeg()
        photo = edge_links.upload_url("http://x", KEY, NAME, len(content), photo=True)
        body = {"object": NAME, "filename": "a.jpg", "data": base64.b64encode(content).decode()}
        with self.disk(85):
            self.assertEqual(self.request("PUT", photo, content)[:2], (507, b"storage_photo_full"))
            self.assertEqual(self.edge.put({**body, "photo": 1}), (200, {"status": "rejected", "code": "storage_photo_full"}))
        with self.disk(95):
            self.assertEqual(self.put(content)[:2], (507, b"storage_full"))
            self.assertEqual(self.edge.put(body)[0], 507)
        self.assertEqual([path for path in Path(self.dir).rglob("*") if path.is_file()], [])  # 一个字节也没留下
        with self.disk(94):
            self.assertEqual(self.put(content)[0], 200)  # 票据照收

    def test_the_first_original_creates_the_folder(self):
        with patch.dict(os.environ, {"ORIGINALS_ROOT": os.path.join(self.dir, "new")}):
            self.assertEqual(self.put(jpeg())[0], 200)

    def test_a_failed_write_leaves_nothing_behind(self):
        with patch.object(self.edge.os, "link", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            self.edge._create(self.edge.path_of(NAME), b"x")
        self.assertEqual([path for path in Path(self.dir).rglob("*") if path.is_file()], [])

    def test_a_full_disk_still_shows_pictures(self):
        content = jpeg()
        self.put(content)
        with self.disk(99):
            status, _picture, _headers = self.request("GET", edge_links.thumb_url("http://x", KEY, NAME, hashlib.sha256(content).hexdigest()))
        self.assertEqual(status, 200)
        self.assertFalse(Path(self.dir, edge_links.preview_prefix(NAME)).exists())

    def test_upload_once_then_inspect_download_preview(self):
        content = jpeg()
        status, _body, headers = self.put(content)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(self.put(content)[0], 412)  # 同一对象只写一次：页面认 412 = 之前已经传上去了
        code, answer = self.edge.inspect({"object": NAME, "filename": "a.jpg"})
        self.assertEqual((code, answer["status"], answer["meta"]["kind"], answer["meta"]["page_count"]), (200, "ok", "image", 1))
        self.assertEqual(answer["md5"], hashlib.md5(content).hexdigest())
        sha = answer["meta"]["sha256"]
        status, data, headers = self.request("GET", edge_links.download_url("http://x", KEY, NAME, sha, "ใบกำกับ.jpg"))
        self.assertEqual((status, data), (200, content))
        self.assertIn("attachment", headers["Content-Disposition"])
        status, picture, headers = self.request("GET", edge_links.preview_url("http://x", KEY, NAME, sha, "image", 1))
        self.assertEqual(status, 200)
        self.assertIn(headers["Content-Type"], ("image/png", "image/jpeg"))
        cached = list(Path(self.dir, edge_links.preview_prefix(NAME)).iterdir())
        self.assertEqual(len(cached), 1)  # 画过一次存下，下次直接给
        self.assertEqual(self.request("GET", edge_links.preview_url("http://x", KEY, NAME, sha, "image", 1))[1], picture)
        self.assertEqual(self.edge.fetch({"object": NAME, "sha256": sha})[1]["data"], base64.b64encode(content).decode())
        self.assertEqual(self.edge.delete({"objects": [NAME]})[0], 200)
        self.assertFalse(Path(self.dir, NAME).exists())
        self.assertFalse(Path(self.dir, edge_links.preview_prefix(NAME)).exists())

    def test_bad_signature_size_and_wrong_sha_are_refused(self):
        content = jpeg()
        url = edge_links.upload_url("http://x", KEY, NAME, len(content)).replace("s=", "s=0")
        self.assertEqual(self.request("PUT", url, content)[0], 403)
        self.assertEqual(self.put(content, size=len(content) + 1)[0], 400)
        self.assertFalse(Path(self.dir, NAME).exists())
        self.put(content)
        status = self.request("GET", edge_links.download_url("http://x", KEY, NAME, "0" * 64, "a.jpg"))[0]
        self.assertEqual(status, 404)  # sha256 钉住内容
        self.assertEqual(self.request("GET", "/o/" + NAME + "?e=1&s=x")[0], 403)

    def test_rejected_original_is_removed(self):
        self.put(b"not an image at all")
        code, answer = self.edge.inspect({"object": NAME, "filename": "a.jpg"})
        self.assertEqual(answer, {"status": "rejected", "code": "image_unreadable"})
        self.assertFalse(Path(self.dir, NAME).exists())  # 删掉后页面才能用同一个键重传
        self.assertEqual(self.edge.inspect({"object": NAME, "filename": "a.jpg"})[1]["code"], "original_missing")

    def test_chunked_upload_through_the_tunnel(self):
        content = jpeg("black")
        url = urlsplit(edge_links.upload_url("http://x", KEY, NAME, len(content)))
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.putrequest("PUT", url.path + "?" + url.query)
        connection.putheader("Transfer-Encoding", "chunked")
        connection.endheaders()
        for start in range(0, len(content), 1000):
            piece = content[start:start + 1000]
            connection.send(b"%x\r\n" % len(piece) + piece + b"\r\n")
        connection.send(b"0\r\n\r\n")
        response = connection.getresponse()
        response.read()
        connection.close()
        self.assertEqual(response.status, 200)
        self.assertEqual(Path(self.dir, NAME).read_bytes(), content)


class ClaudeByReference(unittest.TestCase):
    def test_service_reads_the_stored_original(self):
        from pearnly_core.claude_ocr import server
        content = jpeg()
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"ORIGINALS_ROOT": root}):
            Path(root, NAME).parent.mkdir(parents=True)
            Path(root, NAME).write_bytes(content)
            pages, total, page_range = server.stored_pages({"object": NAME, "sha256": hashlib.sha256(content).hexdigest()})
            self.assertEqual([m for m, _d in pages], ["image/jpeg"])
            self.assertEqual((total, page_range), (1, [1, 1]))
            with self.assertRaises(ValueError):
                server.stored_pages({"object": NAME, "sha256": "0" * 64})
            with self.assertRaises(ValueError):
                server.stored_pages({"object": "../../etc/passwd", "sha256": "0" * 64})
            self.assertIsNone(server.stored_pages({"object": NAME.replace("a" * 48, "b" * 48), "sha256": "0" * 64}))


if __name__ == "__main__":
    unittest.main()
