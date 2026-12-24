"""离线查重脚本 `scripts/mrerp-duplicate-parties.py`（D-104）：按税号 + 分店分组、只出条数与编码，名称不出现在输出里。

    python3 tests/test_mrerp_duplicate_parties.py   （要 openpyxl 造导出表；没有就跳过）
"""
import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    from openpyxl import Workbook
except ModuleNotFoundError as exc:
    raise unittest.SkipTest(f"needs openpyxl: {exc}")

spec = importlib.util.spec_from_file_location("duplicate_parties", ROOT / "scripts/mrerp-duplicate-parties.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

TAX, OTHER = "0105546015062", "0105548082417"


def export(path, rows, *, customer):
    """MR.ERP 导出表的形状（`master_export.parties` 的列号）：客户 25 列税号 23 分店 24，供应商 22 列税号 20 分店 21。"""
    width, tax_at = (25, 23) if customer else (22, 20)
    book = Workbook()
    book.active.append(["head"] * width)
    for code, name, tax, branch in rows:
        line = [""] * width
        line[0], line[3], line[tax_at], line[tax_at + 1] = code, name, tax, branch
        book.active.append(line)
    book.save(path)


class Duplicates(unittest.TestCase):
    def run_script(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = script.main(list(args))
        return code, out.getvalue()

    def test_same_tax_and_branch_with_two_codes_is_listed_with_codes_only(self):
        with tempfile.TemporaryDirectory() as folder:
            suppliers, customers = Path(folder, "s.xlsx"), Path(folder, "c.xlsx")
            export(suppliers, [("V001", "ร้านลับ", TAX, "00000"), (TAX, "ร้านลับ", TAX, "0"), ("V002", "อีกสาขา", TAX, "00007"),
                               ("V003", "ไม่มีเลข", "", ""), ("V004", "ไม่มีเลข", "", "")], customer=False)
            export(customers, [("C1", "ลูกค้า", OTHER, "00000")], customer=True)
            code, text = self.run_script("--suppliers", str(suppliers), "--customers", str(customers))
            self.assertEqual(code, 1)
            self.assertIn("suppliers: 共 5 个档，同税号同分店有几个编码的 1 组，多出 1 个", text)
            self.assertIn(f"  {TAX}*  V001", text)
            self.assertIn("customers: 共 1 个档，同税号同分店有几个编码的 0 组", text)
            for name in ("ร้านลับ", "อีกสาขา", "ไม่มีเลข", "ลูกค้า"):
                self.assertNotIn(name, text)
            code, text = self.run_script("--suppliers", str(suppliers), "--json")
            found = json.loads(text)["suppliers"]
            self.assertEqual((found["groups"], found["found"]), (1, [{"codes": [TAX, "V001"], "ours": [TAX]}]))
            self.assertEqual(self.run_script("--customers", str(customers))[0], 0)

    def test_a_file_that_is_not_an_export_is_exit_two(self):
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder, "x.xlsx")
            bad.write_bytes(b"<script>alert('login')</script>")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.run_script("--suppliers", str(bad))[0], 2)


if __name__ == "__main__":
    unittest.main()
