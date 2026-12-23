"""``scripts/check-raw-file-reads.py``：会把原件转成文字的读法要拦，写明不转码的、写了理由的放行。"""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("raw_file_reads", ROOT / "scripts" / "check-raw-file-reads.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class RawFileReads(unittest.TestCase):
    def test_reads_that_turn_a_file_into_text_are_stopped(self):
        for source in ('doc.get_content()', 'frappe.get_doc("File", n).get_content()', 'doc.get_content(encodings=None)',
                       'doc.get_content(encodings=["utf-8"])', 'from frappe.utils.file_manager import get_file',
                       'file_manager.get_file(name)', 'open(doc.get_full_path())', 'open(doc.get_full_path(), "r")',
                       'Path(get_files_path(n)).read_text()', 'Path(get_files_path(n)).open()',
                       'doc.get_content()  # text-read-ok:'):
            self.assertEqual(len(check.problems(source)), 1, source)

    def test_raw_reads_and_explained_ones_pass(self):
        for source in ('doc.get_content(encodings=())', 'doc.get_content([])', 'open(doc.get_full_path(), "rb")',
                       'open(doc.get_full_path(), mode="rb")', 'Path(get_files_path(n)).open("rb")', 'Path(get_files_path(n)).read_bytes()',
                       'open("/proc/meminfo")', 'doc.get_content()  # text-read-ok: 清单是我们自己写的 JSON'):
            self.assertEqual(check.problems(source), [], source)


if __name__ == "__main__":
    unittest.main()
