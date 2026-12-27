"""`list-erp-mrerp-no-account-set.py` 的归拢：按公司、单据类型给张数、单据日期起止、此刻已有账套的张数与单号；只读。"""
import importlib.util
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parent / "list-erp-mrerp-no-account-set.py"
spec = importlib.util.spec_from_file_location("list_erp_mrerp_no_account_set", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def row(name, company="CO-1", doctype="Purchase Document", date="2026-11-03", ready=False):
    return {"name": name, "company": company, "doctype": doctype, "date": date, "ready": ready}


class Summary(unittest.TestCase):
    def test_grouped_by_company_and_type_with_the_most_first(self):
        found = module.summarize([row("P2", date="2026-12-01", ready=True), row("S1", doctype="ERP Sales Document", date=""), row("P1"), row("P9", company=None)])
        self.assertEqual(found[0], {"company": "CO-1", "doctype": "Purchase Document", "count": 2, "first": "2026-11-03", "last": "2026-12-01",
                                    "has_account_set": 1, "numbers": ["P1", "P2"]})
        self.assertEqual([(item["company"], item["count"], item["first"]) for item in found[1:]], [("", 1, "2026-11-03"), ("CO-1", 1, "")])
        self.assertEqual(module.summarize([]), [])

    def test_it_never_writes(self):
        text = PATH.read_text(encoding="utf-8")
        self.assertIn("set session transaction read only", text)
        for word in ("set_value", ".insert(", ".save(", "delete", "commit("):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
