"""上线前只读计数（`scripts/production/collection-own-precheck.py`）：谁算收款员、谁会变成只看自己的。"""
import importlib.util
import pathlib
import re
import unittest

PATH = pathlib.Path(__file__).resolve().parent.parent / "scripts/production/collection-own-precheck.py"
SPEC = importlib.util.spec_from_file_location("collection_own_precheck", PATH)
precheck = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(precheck)


class Precheck(unittest.TestCase):
    def test_counts_people_who_will_see_only_their_own(self):
        found = precheck.summary({"a@x": {"ERP Collector"}, "all@x": {"ERP Collector", "ERP All Records"}, "boss@x": {"ERP Admin", "ERP Collector"},
                                  "sales@x": {"ERP Sales"}, "only@x": {"ERP All Records"}, "Administrator": {"ERP Collector"}})
        self.assertEqual((found["collectors"], found["already_all"], found["will_narrow"]), (2, 1, 1))
        self.assertEqual(found["names"], {"already_all": ["all@x"], "will_narrow": ["a@x"]})

    def test_it_only_reads(self):
        text = PATH.read_text(encoding="utf-8").split("def main", 1)[1]
        self.assertIsNone(re.search(r"\.(insert|save|commit|set_value|delete|delete_doc)\(", text))
        self.assertIn("frappe.db.rollback()", text)


if __name__ == "__main__":
    unittest.main()
