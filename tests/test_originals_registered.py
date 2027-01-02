#!/usr/bin/env python3
"""原件层的登记文件（ADR-024，``pearnly_core.originals.registered``）与 ERP 附件原件上传（``recognition.originals``）：
下载转签名地址、删最后一条才删原件、复制不再存一次、预览由存放那边画；ERP 直传核对、甲骨文按生产同样做法读几份附件。
不联网，在生产镜像里跑。"""
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

import frappe  # noqa: E402

from pearnly_core.claude_ocr import client, pages, server  # noqa: E402
from pearnly_core.ocr_models import orient  # noqa: E402
from pearnly_core.originals import registered  # noqa: E402

SITE = "acme.pearnly.com"
ID = "ERO-" + "b" * 48
OBJECT = f"{SITE}/originals/{ID}.pdf"
SHA = "c" * 64
ENTRY = {"filename": "Bill 7.pdf", "ref": f"oracle://{OBJECT}#{SHA}", "sha256": SHA, "pages": 3, "kind": "pdf",
         "byte_size": 10}


def stub(entry=ENTRY, name=None):
    import json

    content = registered.PREFIX + json.dumps(entry).encode()
    return types.SimpleNamespace(name=name or "F1", file_name=ID + ".bin", content_hash="h1", get_content=lambda encodings=None: content)


def pdf(count=2):
    import pymupdf

    with pymupdf.open() as document:
        for number in range(1, count + 1):
            document.new_page().insert_text((72, 72), f"Invoice page {number}  2,000.00")
        return document.tobytes()


def jpeg():
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (800, 1100), (240, 240, 230)).save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


class Registration(unittest.TestCase):
    def test_a_small_picture_is_copied_and_hashed_byte_for_byte(self):
        """官方 ``File.get_content`` 默认把恰好能按文字编码解开的内容转成 ``str``；复制与算指纹要原字节（12-24）。"""
        import base64

        raw = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")

        def get_content(encodings=None):
            for encoding in ("utf-8-sig", "utf-8", "windows-1250", "windows-1252") if encodings is None else encodings:
                try:
                    return raw.decode(encoding)
                except UnicodeDecodeError:
                    continue
            return raw

        self.assertIsInstance(get_content(), str)  # 这张图真的会被官方当文字
        doc, inserted = types.SimpleNamespace(file_name="slip.png", get_content=get_content), []
        with mock.patch.object(registered.frappe, "get_doc", side_effect=lambda values: inserted.append(values) or mock.Mock()):
            registered.copy(doc)
        self.assertEqual(inserted[0]["content"], raw)
        self.assertEqual(registered.sha256(doc), hashlib.sha256(raw).hexdigest())

    def test_only_registration_files_are_read_as_registrations(self):
        self.assertEqual(registered.entry(stub()), ENTRY)
        self.assertEqual(registered.filename(stub()), "Bill 7.pdf")
        self.assertEqual(registered.sha256(stub()), SHA)
        self.assertEqual(registered.stored(stub()), (OBJECT, SHA))
        local = types.SimpleNamespace(file_name="bill.pdf", get_content=lambda encodings=None: b"%PDF-1.4 x")
        self.assertIsNone(registered.entry(local))
        self.assertEqual(registered.filename(local), "bill.pdf")
        self.assertEqual(registered.content(local), b"%PDF-1.4 x")
        self.assertIsNone(registered.stored(local))
        gcs = dict(ENTRY, ref=f"gs://bucket/{OBJECT}#5")
        self.assertEqual(registered.stored(stub(gcs)), ("bucket", OBJECT, 5, SHA))

    def test_put_keeps_only_a_small_registration_and_converts_iphone_photos(self):
        inserted = []
        result = {"status": "ok", "ref": ENTRY["ref"], "md5": "m",
                  "meta": {"sha256": SHA, "page_count": 3, "kind": "pdf", "byte_size": 10}}
        with mock.patch.object(registered.store, "put", return_value=result) as put, \
                mock.patch.object(registered.frappe, "get_doc", side_effect=lambda values: types.SimpleNamespace(
                    insert=lambda **_k: inserted.append(values) or values)):
            registered.put(ID, "Bill 7.pdf", b"%PDF", attached_to_doctype="X")
        put.assert_called_once_with(ID, ".pdf", "Bill 7.pdf", b"%PDF")
        values = inserted[0]
        self.assertEqual((values["file_name"], values["is_private"], values["attached_to_doctype"]), (ID + ".bin", 1, "X"))
        self.assertLess(len(values["content"]), 1024)
        with mock.patch.object(registered.store, "put", return_value=None) as put, \
                mock.patch("pearnly_core.desk.heic.is_heic", return_value=True), \
                mock.patch("pearnly_core.desk.heic.to_jpeg", return_value=b"jpeg"):
            self.assertIsNone(registered.put(ID, "IMG_1.HEIC", b"heic"))  # 没配原件层：调用方照旧存本机
        self.assertEqual(put.call_args.args[1:], (".jpg", "IMG_1.jpg", b"jpeg"))

    def test_a_copy_shares_the_registration_instead_of_storing_again(self):
        inserted = []
        with mock.patch.object(registered.frappe, "get_doc", side_effect=lambda values: types.SimpleNamespace(
                insert=lambda **_k: inserted.append(values) or values)), \
                mock.patch.object(registered.store, "read", side_effect=AssertionError("fetched")):
            registered.copy(stub(), attached_to_name="PUR-2")
        self.assertEqual(inserted[0]["content"], stub().get_content())  # 同一份登记（Frappe 按内容共用同一个文件）
        self.assertEqual(inserted[0]["attached_to_name"], "PUR-2")

    def test_previews_are_drawn_where_the_original_is(self):
        with mock.patch.object(registered.store, "preview_url", return_value="https://originals/p2") as preview:
            self.assertEqual(registered.page_image(stub(), 2), "https://originals/p2")
        preview.assert_called_once_with(ENTRY["ref"], "pdf", 2)
        gcs = stub(dict(ENTRY, ref=f"gs://bucket/{OBJECT}#5"))
        png = b"\x89PNG\r\n\x1a\nxx"
        with mock.patch.object(registered.store, "render", return_value={"png": png}) as render:
            self.assertTrue(registered.page_image(gcs, 1).startswith("data:image/png;base64,"))
        render.assert_called_once_with(f"gs://bucket/{OBJECT}#5", SHA, "pdf", 1)
        with self.assertRaises(ValueError):
            registered.page_image(stub(), 4)
        self.assertIsNone(registered.page_image(types.SimpleNamespace(file_name="a.pdf"), 1))


class Thumbs(unittest.TestCase):
    """一页图片的小图地址：只给存在甲骨文的图片；存本机的、PDF、登记读不出的不在里面，页面用大图。"""

    def test_only_pictures_kept_on_oracle_have_one(self):
        picture = dict(ENTRY, kind="image", ref=ENTRY["ref"].replace(".pdf", ".jpg"))
        given = {"a" * 48: picture, "b" * 48: ENTRY, "c" * 48: dict(picture, ref=f"gs://bucket/{OBJECT}#5")}
        rows = [types.SimpleNamespace(name=key[0], file_name=f"ERO-{key}.bin", file_url=f"/private/files/ERO-{key}.bin") for key in given]
        rows.append(types.SimpleNamespace(name="gone", file_name=f"ERO-{'d' * 48}.bin", file_url=f"/private/files/ERO-{'d' * 48}.bin"))
        rows.append(types.SimpleNamespace(name="local", file_name="a.jpg", file_url="/private/files/a.jpg"))
        with tempfile.TemporaryDirectory() as folder:
            import json

            for key, entry in given.items():
                with open(os.path.join(folder, f"ERO-{key}.bin"), "wb") as handle:
                    handle.write(registered.PREFIX + json.dumps(entry).encode())
            with mock.patch.object(registered.frappe.utils, "get_files_path", lambda name, is_private: os.path.join(folder, name)), \
                    mock.patch.dict(os.environ, {"PEARNLY_ORIGINALS_PUBLIC_URL": "https://o.example", "PEARNLY_ORIGINALS_SIGNING_KEY": "k"}):
                found = registered.thumbs(rows)
        self.assertEqual(list(found), ["a"])
        self.assertTrue(found["a"].startswith("https://o.example/t/acme.pearnly.com/originals/"))


class SmallPictures(unittest.TestCase):
    """带图的 Excel：存在甲骨文的一次取一批、同一份只取一次，存本机的在这里缩；读不出的那张是空，连不上照原样抛。"""

    def ask(self, names, internal):
        import json

        picture = dict(ENTRY, kind="image", ref=ENTRY["ref"].replace(".pdf", ".jpg"))
        entries = {"a": picture, "b": picture, "c": ENTRY}
        rows = [frappe._dict(name=key, file_name=f"ERO-{key * 48}.bin", file_url=f"/private/files/ERO-{key * 48}.bin") for key in entries]
        rows += [frappe._dict(name=key, file_name=key + ".jpg", file_url=f"/private/files/{key}.jpg") for key in ("local", "broken")]
        with tempfile.TemporaryDirectory() as folder:
            for key, entry in entries.items():
                with open(os.path.join(folder, f"ERO-{key * 48}.bin"), "wb") as handle:
                    handle.write(registered.PREFIX + json.dumps(entry).encode())
            with mock.patch.object(registered.frappe, "get_all", lambda *a, filters, **k: [row for row in rows if row.name in filters["name"][1]], create=True), \
                    mock.patch.object(registered.frappe.utils, "get_files_path", lambda name, is_private: os.path.join(folder, name)), \
                    mock.patch.object(registered, "_doc", lambda name: name), \
                    mock.patch.object(registered, "_raw", lambda name: jpeg() if name == "local" else b"not a picture"), \
                    mock.patch.object(client, "internal", internal):
                return registered.small_pictures(names)

    def test_one_request_for_a_batch_and_local_files_are_made_small_here(self):
        import base64

        asked = []
        found = self.ask(["a", "b", "c", "local", "broken", "gone"],
                         lambda path, body, timeout: asked.append((path, body)) or {"data": [base64.b64encode(b"SMALL").decode()] * len(body["objects"])})
        self.assertEqual(asked, [("/v1/originals/small", {"objects": [[OBJECT.replace(".pdf", ".jpg"), SHA]]})])
        self.assertEqual((found["a"], found["b"], found["c"], found["broken"], found["gone"]), (b"SMALL", b"SMALL", None, None, None))
        from PIL import Image

        with Image.open(io.BytesIO(found["local"])) as picture:
            self.assertEqual((picture.format, max(picture.size)), ("JPEG", 480))

    def test_an_unreachable_store_is_not_a_missing_picture(self):
        from pearnly_core.execution.errors import Deferred

        def away(*_args, **_kwargs):
            raise Deferred("oracle_unreachable", 10)

        with self.assertRaises(Deferred):
            self.ask(["a"], away)


class Download(unittest.TestCase):
    def open(self, path, user="buyer@example.com", found=None):
        request = types.SimpleNamespace(path=path)
        with mock.patch.object(registered.frappe, "local", types.SimpleNamespace(request=request), create=True), \
                mock.patch.object(registered.frappe, "session", types.SimpleNamespace(user=user), create=True), \
                mock.patch.object(registered.frappe, "form_dict", frappe._dict(), create=True), \
                mock.patch("frappe.core.doctype.file.utils.find_file_by_url", return_value=found) as find, \
                mock.patch("frappe.core.doctype.access_log.access_log.make_access_log"), \
                mock.patch.object(registered.store, "download_url", return_value="https://originals/dl") as url:
            try:
                registered.redirect_download()
            except registered._Redirect as redirect:
                return redirect.get_response(), find, url
            return None, find, url

    def test_a_readable_registration_goes_to_the_signed_download(self):
        response, find, url = self.open(f"/private/files/{ID}.bin", found=stub())
        self.assertEqual((response.status_code, response.headers["Location"]), (302, "https://originals/dl"))
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        url.assert_called_once_with(ENTRY["ref"], "Bill 7.pdf")
        find.assert_called_once()  # 能不能看照 Frappe 自己的私有文件规则（is_downloadable）

    def test_everything_else_is_left_to_frappe(self):
        for path, user, found in ((f"/private/files/{ID}.bin", "buyer@example.com", None),  # 不能看：Frappe 回无权限
                                  (f"/private/files/{ID}.bin", "Guest", stub()),
                                  ("/private/files/bill.pdf", "buyer@example.com", stub()),
                                  ("/app/purchase", "buyer@example.com", stub())):
            response, _find, url = self.open(path, user, found)
            self.assertIsNone(response)
            url.assert_not_called()


class Delete(unittest.TestCase):
    def trash(self, doc, others=0):
        calls = []

        class Base:
            def on_trash(self):
                calls.append("frappe")

        class File(registered.RegisteredFile, Base):
            pass

        file = File()
        file.__dict__.update(vars(doc))
        file.flags = frappe._dict()
        db = mock.MagicMock()
        db.count.return_value = others
        with mock.patch.object(registered.frappe, "db", db), \
                mock.patch.object(registered.frappe, "enqueue", side_effect=lambda *a, **k: calls.append(k)):
            file.on_trash()
        return calls

    def test_the_last_registration_takes_the_original_along(self):
        calls = self.trash(stub())
        self.assertEqual(calls[0], "frappe")
        self.assertEqual(calls[1]["refs"], [ENTRY["ref"]])
        self.assertTrue(calls[1]["enqueue_after_commit"])  # 删除真的提交了才删原件

    def test_a_shared_registration_or_a_local_file_keeps_the_original(self):
        self.assertEqual(self.trash(stub(), others=1), ["frappe"])
        self.assertEqual(self.trash(types.SimpleNamespace(file_name="a.pdf", content_hash="h", name="F2")), ["frappe"])


class Discard(unittest.TestCase):
    """到期清理（用户 12-26）：先删存放处、再删登记；存放处删不掉登记还在。"""

    def discard(self, doc, others=0, failing=None, linked=None):
        calls = []
        db = mock.MagicMock()
        db.count.return_value = others

        def delete(refs):
            if failing:
                raise failing
            calls.append(("original", refs))

        links = "frappe.model.delete_doc.check_if_doc_is_"
        with mock.patch.object(registered.frappe, "db", db), mock.patch.object(registered.store, "delete", delete), \
                mock.patch(links + "linked", side_effect=linked), mock.patch(links + "dynamically_linked"), \
                mock.patch.object(registered.frappe, "delete_doc", lambda *a, **k: calls.append(("file", k["flags"]))):
            try:
                registered.discard(doc)
            except Exception as error:  # noqa: BLE001
                self.assertIs(error, failing or linked)
        return calls

    def test_the_original_goes_first(self):
        self.assertEqual(self.discard(stub()), [("original", [ENTRY["ref"]]), ("file", {"original_deleted": True})])

    def test_a_shared_original_stays(self):
        self.assertEqual(self.discard(stub(), others=1), [("file", {"original_deleted": False})])

    def test_nothing_is_deleted_while_a_record_still_links_to_it(self):
        """单据附件、收款凭证还指着：图先删了再被引用检查拦下，单据就再也打不开那张图。"""
        self.assertEqual(self.discard(stub(), linked=registered.frappe.LinkExistsError("linked")), [])

    def test_the_registration_stays_when_the_original_cannot_be_deleted(self):
        self.assertEqual(self.discard(stub(), failing=RuntimeError("down")), [])


class DiskAfterCommit(unittest.TestCase):
    """删除时盘上那份提交后才删（11-28 B ②）：被回滚（整笔重来）时盘上原样不动，重来那次还读得到登记。"""

    def trash(self, others_at_commit=False, restored=False):
        removed, callbacks = [], []

        class Base:
            def on_trash(self):
                self.delete_file_from_filesystem()  # Frappe 的 on_trash 当场删盘

            def delete_file_from_filesystem(self, only_thumbnail=False):
                removed.append(only_thumbnail)

        class File(registered.RegisteredFile, Base):
            pass

        file = File()
        file.__dict__.update(vars(stub()))
        file.file_url = "/private/files/" + ID + ".bin"
        file.flags = frappe._dict()
        db = mock.MagicMock()
        db.count.return_value = 0
        db.exists.side_effect = lambda doctype, filters: restored if isinstance(filters, str) else others_at_commit
        db.after_commit.add.side_effect = callbacks.append
        with mock.patch.object(registered.frappe, "db", db), mock.patch.object(registered.frappe, "enqueue"):
            file.on_trash()
            self.assertEqual(removed, [])  # 删除那一刻盘上不动
            self.assertNotIn("disk_after_commit", file.flags)
            for callback in callbacks:
                callback()
        return removed

    def test_the_disk_copy_goes_only_after_the_delete_commits(self):
        self.assertEqual(self.trash(), [False])

    def test_a_file_another_record_points_at_by_commit_time_keeps_its_bytes(self):
        self.assertEqual(self.trash(others_at_commit=True), [True])  # 只删缩略图

    def test_a_delete_rolled_back_to_a_savepoint_keeps_everything(self):
        self.assertEqual(self.trash(restored=True), [])

    def test_outside_a_delete_the_disk_goes_at_once(self):
        removed = []

        class Base:
            def delete_file_from_filesystem(self, only_thumbnail=False):
                removed.append(only_thumbnail)

        class File(registered.RegisteredFile, Base):
            pass

        file = File()
        file.flags = frappe._dict()
        file.delete_file_from_filesystem()
        self.assertEqual(removed, [False])  # 插入被回滚时 Frappe 清掉刚写的那份，照旧当场删


class ErpUpload(unittest.TestCase):
    def setUp(self):
        from pearnly_erp_portal.recognition import originals

        self.originals = originals
        for patch in (mock.patch.object(originals.guard, "require"),
                      mock.patch.object(originals.frappe, "local", types.SimpleNamespace(site=SITE), create=True),
                      mock.patch.object(originals.frappe, "session", types.SimpleNamespace(user="buyer@example.com"),
                                        create=True),
                      mock.patch.object(originals, "_", side_effect=lambda text: text),
                      mock.patch.object(originals.frappe, "throw", side_effect=frappe.ValidationError),
                      mock.patch.object(originals, "_existing", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_ids_are_per_site_person_direction_and_key(self):
        one = self.originals._original_id("purchase", "key-0001")
        self.assertRegex(one, r"^ERO-[0-9a-f]{48}$")
        self.assertEqual(one, self.originals._original_id("purchase", "key-0001"))  # 重试同一份
        self.assertNotEqual(one, self.originals._original_id("sales", "key-0001"))
        for bad in ("short", "../../x", None):
            with self.assertRaises(frappe.ValidationError):
                self.originals._original_id("purchase", bad)

    def test_direct_upload_is_signed_checked_then_registered(self):
        with mock.patch.object(self.originals.store, "begin_upload", return_value={"direct": 1, "url": "u"}) as begin:
            self.assertEqual(self.originals.begin("purchase", "Bill 7.pdf", "10", "key-0001"), {"direct": 1, "url": "u"})
        original_id = begin.call_args.args[0]
        self.assertEqual(begin.call_args.args[1:], (".pdf", 10))
        self.assertEqual(self.originals.begin("purchase", "IMG_1.HEIC", "10", "key-0002"), {"direct": 0})  # 经服务器转 JPEG
        ok = {"status": "ok", "ref": ENTRY["ref"], "md5": "m",
              "meta": {"filename": "Bill 7.pdf", "suffix": ".pdf", "byte_size": 10, "kind": "pdf", "sha256": SHA,
                       "page_count": 3}}
        created = types.SimpleNamespace(name="F9", file_url=f"/private/files/{original_id}.bin")
        with mock.patch.object(self.originals.store, "where", return_value="oracle"), \
                mock.patch.object(self.originals.store, "finish_upload", return_value=ok), \
                mock.patch.object(self.originals.registered, "create", return_value=created) as create, \
                mock.patch.object(self.originals.registered, "filename", return_value="Bill 7.pdf"):
            self.assertEqual(self.originals.finish("purchase", "Bill 7.pdf", "10", "key-0001"),
                             {"name": "F9", "file_url": created.file_url, "file_name": "Bill 7.pdf"})
        create.assert_called_once_with(original_id, "Bill 7.pdf", ok)

    def test_an_item_picture_goes_direct_only_when_the_page_made_it_small(self):
        with mock.patch.object(self.originals.store, "begin_upload", return_value={"direct": 1, "url": "u"}) as begin:
            self.assertEqual(self.originals.begin("stock_in", "a.jpg", "90000", "key-0001", photo=True)["direct"], 1)
            self.assertEqual(begin.call_args.kwargs, {"photo": True})
            for name, size in (("a.png", "90000"), ("a.jpg", "5000000")):  # 页面没压的经服务器压
                self.assertEqual(self.originals.begin("stock_in", name, size, "key-0001", photo=True), {"direct": 0})
            self.assertEqual(begin.call_count, 1)

    def test_an_item_picture_needs_one_of_the_rights_to_make_or_change_items(self):
        with mock.patch.object(self.originals.guard, "has", side_effect=lambda capability: capability == "products.create"):
            self.originals._original_id("product", "key-0001")
        self.originals.guard.require.assert_not_called()
        with mock.patch.object(self.originals.guard, "has", return_value=False):
            self.originals._original_id("product", "key-0001")
        self.originals.guard.require.assert_called_once_with("products.manage")

    def test_an_upload_that_differs_from_what_was_declared_is_removed(self):
        changed = {"status": "ok", "ref": ENTRY["ref"], "md5": "m",
                   "meta": {"filename": "Bill 7.pdf", "suffix": ".pdf", "byte_size": 99, "kind": "pdf", "sha256": SHA,
                            "page_count": 3}}
        with mock.patch.object(self.originals.store, "where", return_value="oracle"), \
                mock.patch.object(self.originals.store, "finish_upload", return_value=changed), \
                mock.patch.object(self.originals.store, "delete") as delete, \
                mock.patch.object(self.originals.registered, "create") as create, \
                self.assertRaises(frappe.ValidationError):
            self.originals.finish("purchase", "Bill 7.pdf", "10", "key-0001")
        delete.assert_called_once_with([ENTRY["ref"]])
        create.assert_not_called()

    def test_a_busy_store_asks_the_page_to_confirm_again(self):
        from pearnly_core.execution.errors import Deferred

        with mock.patch.object(self.originals.store, "where", return_value="oracle"), \
                mock.patch.object(self.originals.store, "finish_upload", side_effect=Deferred("busy", 3)):
            self.assertEqual(self.originals.finish("sales", "a.jpg", "10", "key-0001"), {"retry": 3})

    def test_claude_reads_by_reference_only_when_every_attachment_is_on_oracle(self):
        oracle, gcs, local = stub(), stub(dict(ENTRY, ref=f"gs://bucket/{OBJECT}#5")), types.SimpleNamespace(file_name="a.pdf")
        with mock.patch("pearnly_core.claude_ocr.client.uses_claude", return_value=True):
            self.assertEqual(self.originals.claude_originals([oracle, oracle]), [(OBJECT, SHA), (OBJECT, SHA)])
            self.assertIsNone(self.originals.claude_originals([oracle, local]))
            self.assertIsNone(self.originals.claude_originals([gcs]))
        with mock.patch("pearnly_core.claude_ocr.client.uses_claude", return_value=False):
            self.assertIsNone(self.originals.claude_originals([oracle]))


class OracleReadsLikeErp(unittest.TestCase):
    """ERP 在生产上先转正（``ocr.orient``）再交 Claude；甲骨文按引用读几份附件时同样先转正，交出的页逐字节相同。"""

    def test_the_pages_oracle_sends_are_the_pages_erp_would_send(self):
        files = [(pdf(2), "application/pdf", ".pdf"), (jpeg(), "image/jpeg", ".jpg")]
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, SITE, "originals"))
            refs = []
            for index, (data, _mime, suffix) in enumerate(files):
                name = f"{SITE}/originals/ERO-{str(index) * 48}{suffix}"
                with open(os.path.join(root, name), "wb") as handle:
                    handle.write(data)
                refs.append({"object": name, "sha256": hashlib.sha256(data).hexdigest()})
            with mock.patch.dict(os.environ, {"ORIGINALS_ROOT": root}):
                there, total, page_range = server.stored_set(refs, orient=True)
                tail, _total, _range = server.stored_set(refs, orient=True, page_range=[2, 3])
        here = pages.prepare([orient.orient(data, mime) for data, mime, _suffix in files])
        self.assertEqual(there, here)
        self.assertEqual((len(there), total, page_range), (3, 3, [1, 3]))
        self.assertEqual(tail, here[1:])  # 几份按次序接起来算页：第 2 页是第一份 PDF 的第 2 页

    def test_the_site_sends_references_and_keeps_one_checkpoint(self):
        sent, saved = [], {}

        def checkpoint(key, state=None, body=None):
            if state:
                saved[key] = {"state": state, "body": body}
            return saved.get(key)

        with mock.patch.object(client, "internal", side_effect=lambda path, body, timeout: sent.append(body) or {"read": {}, "page_total": 3,
                                                                                         "page_range": [1, 3]}), \
                mock.patch("pearnly_core.execution.work.checkpoint", checkpoint):
            client.read_originals("voucher", [(OBJECT, SHA), (OBJECT, "d" * 64)], "0105")
            client.read_originals("voucher", [(OBJECT, SHA), (OBJECT, "d" * 64)], "0105")  # 续跑不再付费
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["originals"], [{"object": OBJECT, "sha256": SHA}, {"object": OBJECT, "sha256": "d" * 64}])
        self.assertTrue(sent[0]["orient"])


if __name__ == "__main__":
    unittest.main()
