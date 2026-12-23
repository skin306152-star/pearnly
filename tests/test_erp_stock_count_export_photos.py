"""盘点导出带照片（线上 12-21，4 次）：照片原件在原件层时，本站 File 只是一段登记文本，``File.get_content()`` 按文本读回
``str``，原来直接拿去画图，整份导出报 ``a bytes-like object is required, not 'str'``。

- 登记的照片从原件层取回、放进照片页；本机存的照片照旧；
- 取不到、不是图片：那一行写明读不出，导出照样给，原因记 Error Log；
- 照片折进导出大小，照片多的排后台。

Run with Frappe, openpyxl and Pillow installed (candidate image). No Site or network.
"""
import io
import json
import types
import unittest
from unittest import mock

import openpyxl
from PIL import Image

from pearnly_core.execution.errors import Deferred
from pearnly_core.originals import registered
from pearnly_erp_portal.inventory import api

REGISTERED = "ERO-" + "a" * 48 + ".bin"


def jpeg(width, height):
    output = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(output, "JPEG")
    return output.getvalue()


def file_doc(name, content):
    """照 Frappe 的 ``File.get_content``：能按 UTF-8 解码的内容回 ``str``，写明不转码的回原字节。"""
    def get_content(encodings=None):
        if encodings is not None:
            return content
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError:
            return content
    return types.SimpleNamespace(name=name, file_name=REGISTERED if content.startswith(registered.PREFIX) else name + ".jpg",
                                 get_content=get_content)


def registration(ref):
    return registered.PREFIX + json.dumps({"filename": "stocktake-1.jpg", "ref": ref}).encode()


class StockCountExportPhotos(unittest.TestCase):
    def export(self, files, originals):
        docs = {name: file_doc(name, content) for name, content in files.items()}
        logged = []

        def read(ref):
            if isinstance(originals[ref], Exception):
                raise originals[ref]
            return originals[ref]

        fake = types.SimpleNamespace(
            get_doc=lambda doctype, name: docs[name],
            get_list=lambda doctype, **kwargs: [],
            db=types.SimpleNamespace(get_value=lambda doctype, name, field: docs[name].file_name),
            log_error=lambda **kwargs: logged.append(kwargs["reference_name"]))
        entry = {"name": "E1", "item": "I1", "product_name": "Rice", "photo_total": len(files)}
        with mock.patch.object(api, "frappe", fake), mock.patch.object(registered, "frappe", fake), \
                mock.patch.object(registered.store, "read", read), \
                mock.patch.object(api, "_count_photo_files", lambda entries: {"E1": [{"name": name} for name in files]}), \
                mock.patch.object(api, "_label", lambda key: key), mock.patch.object(api, "_", lambda text: text), \
                mock.patch.object(api, "_count_datetime", lambda value: value):
            data = api._count_workbook({"name": "SC-1"}, [{"name": "I1"}], [entry])
        return openpyxl.load_workbook(io.BytesIO(data)).worksheets[2], logged

    def test_a_photo_kept_in_the_originals_store_is_drawn(self):
        sheet, logged = self.export({"F1": registration("r1"), "F2": jpeg(100, 50)}, {"r1": jpeg(2400, 1200)})
        self.assertEqual([(image.anchor._from.row, image.width, image.height) for image in sheet._images],
                         [(1, 200, 100), (2, 100, 50)])
        self.assertEqual((sheet["A2"].value, sheet["A3"].value, logged), (None, None, []))

    def test_a_photo_that_cannot_be_read_leaves_a_note_and_the_export_still_comes(self):
        sheet, logged = self.export({"F1": registration("r1"), "F2": b"plain text", "F3": registration("r3")},
                                    {"r1": Deferred("oracle_error"), "r3": jpeg(100, 50)})
        self.assertEqual([image.anchor._from.row for image in sheet._images], [3])
        self.assertEqual([sheet.cell(row, 1).value for row in (2, 3, 4)], ["That photo could not be read"] * 2 + [None])
        self.assertEqual(logged, ["F1", "F2"])

    def test_a_store_that_cannot_be_reached_is_tried_once(self):
        files = {"F1": registration("r1"), "F2": registration("r2"), "F3": jpeg(100, 50)}
        sheet, logged = self.export(files, {"r1": Deferred("oracle_unreachable"), "r2": Deferred("oracle_unreachable")})
        self.assertEqual(logged, ["F1"])  # 不逐张等超时，本机存的那张照旧
        self.assertEqual([image.anchor._from.row for image in sheet._images], [3])

    def test_photos_count_towards_the_export_size(self):
        with mock.patch.object(api.counts, "get_count", lambda name: {"item_total": 3}), \
                mock.patch.object(api.counts, "entries_total", lambda count: 60), \
                mock.patch.object(api.counts, "photos_total", lambda count: 50):
            self.assertGreater(api.stock_count_export_size("SC-1"), 1000)  # 默认阈值 `pearnly_export_sync_rows`


if __name__ == "__main__":
    unittest.main()
