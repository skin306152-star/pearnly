"""`list-erp-same-name-items.py` 的归组：同一家公司、同一个名称的两件以上才算，条码都有且不同的不算；间隔短的在前。"""
from datetime import datetime, timedelta
import importlib.util
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parent / "list-erp-same-name-items.py"
spec = importlib.util.spec_from_file_location("list_erp_same_name_items", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
START = datetime(2026, 12, 28, 1, 0)


def row(name, title="Paint", company="CO-1", barcode="", after=0):
    return {"name": name, "title": title, "company": company, "barcode": barcode, "created": START + timedelta(seconds=after)}


class Groups(unittest.TestCase):
    def names(self, rows, **kw):
        return [(gap, [one["name"] for one in same]) for gap, same in module.groups(rows, **kw)]

    def test_same_company_and_name_only(self):
        self.assertEqual(self.names([row("A"), row("B", " paint ", after=2), row("C", company="CO-2"), row("D", "Paint.")]), [(2.0, ["A", "B"])])

    def test_two_barcodes_are_two_items_and_one_missing_is_not(self):
        self.assertEqual(self.names([row("A", barcode="1"), row("B", barcode="2")]), [])
        self.assertEqual(self.names([row("A", barcode="1"), row("B", after=1)]), [(1.0, ["A", "B"])])

    def test_closest_first_and_the_limit(self):
        rows = [row("A"), row("B", after=900), row("X", "Glue"), row("Y", "Glue", after=1)]
        self.assertEqual(self.names(rows), [(1.0, ["X", "Y"]), (900.0, ["A", "B"])])
        self.assertEqual(self.names(rows, within=600), [(1.0, ["X", "Y"])])

    def test_it_never_writes(self):
        text = PATH.read_text(encoding="utf-8")
        self.assertIn("set session transaction read only", text)
        for word in ("set_value", ".insert(", ".save(", "delete", "commit("):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
