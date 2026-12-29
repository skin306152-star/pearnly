"""采购 / 销售导出的表头四语齐全（12-29）：表头直接用字段标签，漏翻的在泰文、中文、日文的工作簿里露出英文
（``Recognition Review``、``Express Account Set Source``）。照 ``purchasing/output.py``、``sales/output.py`` 的 ``_columns`` 取列，不连库。

    python3 tests/test_erp_export_headers.py
"""
import csv
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
SKIP_TYPES = {"Section Break", "Column Break", "Tab Break", "HTML", "Button", "Table"}


def _source(area):
    return (APP / area / "output.py").read_text(encoding="utf-8")


def _left_out(source):
    listed = re.search(r'field\.fieldname not in \((.*?)\)', source, re.S).group(1)
    return set(re.findall(r'"([a-z_]+)"', listed))


def _doctypes(source):
    return re.findall(r'\("([A-Z][A-Za-z ]+)", _\("', source)


def _fields(doctype):
    name = doctype.lower().replace(" ", "_")
    return json.loads((APP / f"pearnly_erp_portal/doctype/{name}/{name}.json").read_text(encoding="utf-8"))["fields"]


def _translated(lang):
    found = set()
    for path in (ROOT / "apps").glob(f"*/*/translations/{lang}.csv"):
        with open(path, encoding="utf-8") as handle:
            found |= {row[0] for row in csv.reader(handle) if len(row) > 1 and row[1].strip()}
    return found


class ExportHeaders(unittest.TestCase):
    def test_every_exported_column_has_its_name_in_the_other_three_languages(self):
        words = {lang: _translated(lang) for lang in ("zh", "th", "ja")}
        for area in ("purchasing", "sales"):
            source = _source(area)
            left_out, doctypes = _left_out(source), _doctypes(source)
            self.assertGreater(len(doctypes), 1)
            labels = {field["label"] for doctype in doctypes for field in _fields(doctype)
                      if field["fieldtype"] not in SKIP_TYPES and not field.get("is_virtual") and field["fieldname"] not in left_out and field.get("label")}
            self.assertIn("Express Account Set Source", labels)
            for lang, known in words.items():
                self.assertEqual(sorted(labels - known), [], f"{area} {lang}")


if __name__ == "__main__":
    unittest.main()
