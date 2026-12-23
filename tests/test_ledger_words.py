"""接 MR.ERP 的公司看到的文案不说 Express（12-24 真机：物料题「新建并入库」下面写「在 Express 新建」）。"""
import ast
import csv
import pathlib
import re
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CORE, ERP, COWORK = (ROOT / "apps" / app / app for app in ("pearnly_core", "pearnly_erp_portal", "pearnly_cowork"))
sys.path[:0] = [str(CORE.parent), str(ERP.parent)]
try:
    import frappe  # noqa: F401
except ImportError:
    sys.modules["frappe"] = types.ModuleType("frappe")
    sys.modules["frappe"]._ = lambda text, *args: text

from pearnly_core.write_precheck import contracts as card, guide  # noqa: E402


def words() -> dict:
    """``{词条键（没有键的用英文）: 四语}``，几个产品的合在一起。"""
    found = {}
    for app in (CORE, COWORK, ERP):
        with (app / "i18n/messages.tsv").open(encoding="utf-8", newline="") as file:
            for row in csv.reader(file, delimiter="\t", quoting=csv.QUOTE_NONE):
                if len(row) >= 4:
                    found[(row[4] if len(row) > 4 and row[4] else row[0])] = row[:4]
    return found


WORDS = words()


def says_express(key) -> bool:
    return any("Express" in text for text in WORDS[key])


class Words(unittest.TestCase):
    def test_every_word_kept_for_mrerp_names_no_express(self):
        """给 MR.ERP 单独写的词条（键里带 mrerp）四语都不提 Express。"""
        keys = [key for key in WORDS if re.search(r"(^|[._])mrerp([._]|$)|ERR_MRERP", key)]
        self.assertGreater(len(keys), 40)
        self.assertEqual([key for key in keys if says_express(key)], [])

    def test_the_new_option_says_the_ledger_the_company_really_uses(self):
        def note(ledger):
            raw = {"kind": "item", "subject": "I:0", "label": "A", "direction": "purchase", "options": [{"code": "__new__", "name": "N"}],
                   **({card.LEDGER: ledger} if ledger else {})}
            item = card.normalize_item(raw)
            return guide._question({**item, "docs": []})["options"][0]["note_keys"]

        self.assertEqual(note(""), ["guide.desc.item.__new__"])
        self.assertEqual(note("mrerp"), ["guide.desc.item.__new__.mrerp"])
        self.assertIn("MR.ERP", WORDS["guide.desc.item.__new__.mrerp"][1])
        self.assertFalse(set(note(card.NO_LEDGER)) & set(WORDS))  # 没接账本：不出说明行


class Reasons(unittest.TestCase):
    """写 MR.ERP 的几个模块往单据上记的原因，页面、LINE、CC 翻出来都不提 Express。"""
    # 「没有账套」的那一句另有一份说 MR.ERP 的（`mrerp.catalog.no_book_text`，各入口经 `express.target.mrerp_no_book`）
    OWN_TEXT = {"NO_BOOK"}

    def reasons(self) -> dict:
        tree = ast.parse((ERP / "express/pending.py").read_text(encoding="utf-8"))
        table = next(node.value for node in tree.body if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "REASONS")
        return ast.literal_eval(table)

    def test_reasons_written_for_mrerp_name_no_express(self):
        reasons = self.reasons()
        self.assertEqual([code for code, key in reasons.items() if code.startswith("mrerp.") and says_express(key)], [])
        named = {node.targets[0].id: node.value.value for node in ast.parse((ERP / "express/contracts.py").read_text(encoding="utf-8")).body
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant)}
        wrong = []
        for path in [*sorted((ERP / "mrerp").glob("*.py")), ERP / "collection/mrerp.py"]:
            for name in set(re.findall(r"express_contracts\.([A-Z_]+)", path.read_text(encoding="utf-8"))) - self.OWN_TEXT:
                key = reasons.get(named.get(name))
                if key and says_express(key):
                    wrong.append((path.name, name))
        self.assertEqual(wrong, [])

    def test_the_page_and_the_server_know_the_same_mrerp_reasons(self):
        page = (ERP / "public/desk/transactions.js").read_text(encoding="utf-8")
        for code, key in self.reasons().items():
            if code.startswith("mrerp."):
                self.assertIn(f'"{code}": "{key}"', page)

    def test_the_button_that_opens_the_ledger_follows_the_document(self):
        for name in ("purchase-form.js", "sales-form.js", "stock-entry.js"):
            self.assertIn('ledger_target === "mrerp" ? __("MR.ERP") : __("Express")', (ERP / "public/desk" / name).read_text(encoding="utf-8"), name)


class NoBook(unittest.TestCase):
    def test_the_list_reads_each_company_once_and_names_its_own_ledger(self):
        """待处理列表：一家几百张单，账套名单只查一次；接 MR.ERP 的公司说 MR.ERP。"""
        tree = ast.parse((ERP / "express/target.py").read_text(encoding="utf-8"))
        body = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "no_book_texts")
        called = {ast.unparse(call.func) for one in ast.walk(body) if isinstance(one, ast.Lambda)
                  for call in ast.walk(one.body) if isinstance(call, ast.Call)}
        self.assertEqual(called, {"catalog.no_book_text", "no_book_text"})  # 每行只拼那句话，不再查公司、读目录
        for call in (call for one in ast.walk(body) if isinstance(one, ast.Lambda) for call in ast.walk(one.body) if isinstance(call, ast.Call)):
            self.assertIn("books", ast.unparse(call))


class Locked(unittest.TestCase):
    def test_a_record_read_from_mrerp_says_mrerp_maintains_it(self):
        from unittest import mock

        from pearnly_erp_portal.express import locks

        with mock.patch.object(locks, "_", lambda text: text):
            self.assertEqual([locks.message({"ledger": ledger}) for ledger in ("mrerp", "express", None)],
                             ["Maintained in MR.ERP", "Maintained in Express", "Maintained in Express"])
        self.assertFalse(says_express("Maintained in MR.ERP"))


if __name__ == "__main__":
    unittest.main()
