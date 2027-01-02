#!/usr/bin/env python3
"""库存导出的 Excel（`inventory.stock_sheet`、`exports.picture_sheet`，用户 2027-01-02）：列与数字同原来那份；图落在自己那一行、同一件几个仓
只存一份、点得开；别处的文件拿不到；坏图写明、存放处连不上整份不成；中途换图取新的；断了接着做不重不漏；太大的在对话里说明。
在产品镜像里跑（要 Frappe、openpyxl、Pillow）；取数与取图用替身。
"""
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps" / app) for app in ("pearnly_core", "pearnly_erp_portal")]
if Path("/home/frappe/frappe-bench/sites").is_dir():
    os.chdir("/home/frappe/frappe-bench/sites")

import frappe  # noqa: E402
from openpyxl import load_workbook  # noqa: E402
from PIL import Image  # noqa: E402

from pearnly_core.originals import registered  # noqa: E402
from pearnly_erp_portal.inventory import api, stock_sheet as S  # noqa: E402


def jpeg(width, height):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (width % 255, 80, 40)).save(out, "JPEG")
    return out.getvalue()


def row(product, warehouse="Main", qty=3.5, **more):
    return {"product": product, "product_name": f"Item {product}", "code": f"C{product}", "category_name": "Cat", "attribute": "", "barcode": "0012",
            "warehouse_name": warehouse, "unit": "pc", "qty_on_hand": qty, "unit_cost": None, "value": 1234.5, "status": "low", **more}


def resolve(path):
    module, _, name = path.rpartition(".")
    return getattr(importlib.import_module(module), name)


class Sheet(unittest.TestCase):
    def setUp(self):
        frappe.local.lang, frappe.local.flags, frappe.local.message_log = "en", frappe._dict(), []
        self.rows = [row("P1"), row("P1", "Second", 8.0), row("P2", product_name="=1+1"), row("P3")]
        self.products = {"P1": ("/private/files/a.bin", "/private/files/b.bin"), "P2": ("/private/files/elsewhere.bin", "/private/files/c.bin"),
                         "P3": ("", "")}
        self.files = {"FA": ("P1", "/private/files/a.bin"), "FB": ("P1", "/private/files/b.bin"), "FC": ("P2", "/private/files/c.bin"),
                      "FX": ("OTHER", "/private/files/elsewhere.bin")}
        self.pictures = {"FA": jpeg(480, 360), "FB": jpeg(360, 480), "FC": jpeg(480, 480), "FX": jpeg(9, 9)}
        self.asked = []
        for target, name, value in ((S, "_", lambda text: text), (api, "_label", lambda key: key), (api, "flt", round),
                                    (S.frappe, "get_attr", resolve), (S.frappe, "get_all", self.get_all),
                                    (api, "stock_export_rows", lambda **kwargs: self.rows), (registered, "small_pictures", self.small),
                                    (S.packing.time, "sleep", lambda seconds: None), (S.frappe.utils, "get_url", lambda path: "https://x" + path),
                                    (S.frappe, "logger", lambda *a: frappe._dict(warning=lambda *a, **k: None)),
                                    (S.frappe, "throw", self.throw)):
            p = patch.object(target, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        from pearnly_erp_portal.masters import company
        from contextlib import nullcontext

        p = patch.object(company, "acting", lambda name: nullcontext(name))
        p.start()
        self.addCleanup(p.stop)
        self.path = os.path.join(tempfile.mkdtemp(), "x.xlsx")
        open(self.path, "wb").close()

    @staticmethod
    def throw(text, *_args):
        raise frappe.ValidationError(text)

    def get_all(self, doctype, filters=None, **_rest):
        if doctype == "File":
            names = filters["attached_to_name"][1]
            return [frappe._dict(name=name, file_url=url, attached_to_name=product) for name, (product, url) in self.files.items() if product in names]
        return [frappe._dict(name=name, image_url=image, stock_card=card) for name, (image, card) in self.products.items() if name in filters["name"][1]]

    def small(self, names):
        self.asked.append(list(names))
        return {name: self.pictures.get(name) for name in names}

    def make(self, more=lambda done=None: True, **args):
        state, done = {}, False
        while not done:
            state, done = S.step({"company": "CO", "args": {}, **args}, json.loads(json.dumps(state)), self.path, more)
        self.assertEqual(state, {"filename": "stock.xlsx"})
        return zipfile.ZipFile(self.path)

    def test_columns_and_numbers_are_those_of_the_plain_sheet(self):
        plain = load_workbook(io.BytesIO(S.file())).active
        self.make()
        with_pictures = load_workbook(self.path).active
        heads = [cell.value for cell in plain[1]]
        self.assertEqual(heads, [key for _field, key in api.EXPORT_COLUMNS])
        self.assertEqual([cell.value for cell in with_pictures[1]], ["product.field.image", "stock.card.title", *heads])
        for at in range(2, 6):
            self.assertEqual([cell.value for cell in with_pictures[at]][2:], [cell.value for cell in plain[at]])
        self.assertEqual([cell.value for cell in plain[2]],
                         ["Item P1", "CP1", "Cat", None, "0012", "Main", "pc", 3.5, None, 1234.5, "stock.status.low"])
        self.assertEqual((plain["H3"].value, plain["A4"].value, plain["A4"].data_type), (8, "=1+1", "s"))

    def test_each_picture_sits_on_its_row_once_in_the_file_and_opens_the_page(self):
        pack = self.make()
        self.assertIsNone(pack.testzip())
        self.assertEqual(len(set(pack.namelist())), len(pack.namelist()))
        self.assertEqual(len([name for name in pack.namelist() if name.startswith("xl/media/")]), 3)  # P1 两个仓共用两张
        sheet = load_workbook(self.path).active
        where = sorted((image.anchor._from.row + 1, image.anchor._from.col + 1) for image in sheet._images)
        self.assertEqual(where, [(2, 1), (2, 2), (3, 1), (3, 2), (4, 2)])  # P2 的物料图片填的是别处的文件：拿不到
        self.assertEqual([sheet.row_dimensions[at].height for at in range(2, 6)], [90] * 4)  # 没图的那行也一样高：排序后图不落进矮行
        links = pack.read("xl/drawings/_rels/drawing1.xml.rels").decode()
        self.assertIn('Target="https://x/desk/pearnly-inventory?photo=/private/files/a.bin" TargetMode="External"', links)
        for image in sheet._images:
            across, down = (getattr(image.anchor.to, side) - getattr(image.anchor._from, side) for side in ("colOff", "rowOff"))
            self.assertLessEqual(max(across, down), 116 * 9525)

    def test_one_broken_picture_is_said_in_its_cell(self):
        self.pictures["FB"] = None
        self.make()
        sheet = load_workbook(self.path).active
        self.assertEqual([sheet["B2"].value, sheet["B3"].value, sheet["A2"].value], [S.UNREAD, S.UNREAD, None])
        self.assertEqual(len(sheet._images), 3)

    def test_a_picture_replaced_meanwhile_is_the_new_one(self):
        turns = iter([False])
        state, _done = S.step({"company": "CO", "args": {}}, {}, self.path, None)
        self.files.pop("FB")
        self.files["FN"], self.pictures["FN"] = ("P1", "/private/files/n.bin"), jpeg(300, 300)
        self.pictures.pop("FB")
        self.products["P1"] = ("/private/files/a.bin", "/private/files/n.bin")
        _state, done = S.step({"company": "CO", "args": {}}, state, self.path, lambda done=None: next(turns, True) or True)
        self.assertTrue(done)
        pack = zipfile.ZipFile(self.path)
        self.assertIn("photo=/private/files/n.bin", pack.read("xl/drawings/_rels/drawing1.xml.rels").decode())
        self.assertEqual(len(load_workbook(self.path).active._images), 5)

    def test_the_store_being_away_makes_no_file(self):
        def away(names):
            self.asked.append(names)
            raise OSError("away")

        with patch.object(registered, "small_pictures", away), self.assertRaisesRegex(frappe.ValidationError, "could not be read"):
            self.make()
        self.assertEqual(len(self.asked), 3)  # 再试两次

    def test_it_stops_when_time_is_up_and_a_step_cut_off_is_written_again(self):
        with patch.object(S, "BATCH", 1):
            args, turns = {"company": "CO", "args": {}}, iter([True, False])
            state, _done = S.step(args, {}, self.path, None)
            state, done = S.step(args, state, self.path, lambda done=None: next(turns))
            self.assertEqual((done, state["at"], state["total"]), (False, 1, 3))
            saved = json.dumps(state)
            with open(self.path, "r+b") as handle:
                handle.seek(state["cut"])
                handle.write(b"garbage" * 900)
            _state, done = S.step(args, json.loads(saved), self.path, lambda done=None: True)
        self.assertTrue(done)
        pack = zipfile.ZipFile(self.path)
        self.assertIsNone(pack.testzip())
        self.assertEqual(len(load_workbook(self.path).active._images), 5)

    def test_too_big_for_the_conversation_is_said_before_all_pictures_are_fetched(self):
        with patch.object(S, "BATCH", 1), self.assertRaisesRegex(frappe.ValidationError, "over 0 MB"):
            self.make(limit=100)
        self.assertEqual(len(self.asked), 1)

    def test_ticking_pictures_always_goes_to_the_background_for_the_company_on_screen(self):
        from pearnly_core.exports import service, stepped
        from pearnly_erp_portal.masters import company, company_export

        ordered, given = [], []
        with patch.object(company, "active_company", lambda *a, **k: "CO-A"), patch.object(stepped, "enqueue", lambda **job: ordered.append(job) or "J"), \
                patch.object(company_export, "web", lambda **job: given.append(job)):
            self.assertEqual(api.api_stock_export(warehouse="W1", pictures="1", q="typed in the list"), {"export_job": "J"})
            self.assertEqual((ordered[0]["args"]["company"], ordered[0]["args"]["args"], ordered[0]["filename"]), ("CO-A", {"warehouse": "W1"}, "stock.xlsx"))
            self.assertIsNone(api.api_stock_export(warehouse="W1", pictures="0"))
            self.assertEqual((given[0]["args"], given[0]["build"]), ({"warehouse": "W1"}, "pearnly_erp_portal.inventory.stock_sheet.file"))
            self.rows = []
            self.assertEqual((api.api_stock_export(pictures=1), len(ordered)), (service.EMPTY, 1))

    def test_nothing_with_a_picture_is_still_a_sheet(self):
        self.products = {}
        pack = self.make()
        self.assertNotIn("xl/drawings/drawing1.xml", pack.namelist())
        self.assertEqual(load_workbook(self.path).active.max_row, 5)


if __name__ == "__main__":
    unittest.main()
