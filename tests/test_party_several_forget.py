"""同税号几个对方档：检测到的那一刻删掉旧的对方档记忆与公司规则（12-14 用户：「新的一定要压住旧的，或者旧的规则直接删掉」）。

离线（Frappe 用内存替身）：
- Cowork 账套记忆（`push.choices.forget_several`）：只删几个档税号的长期对方档键，一张票的答案（``|doc:``）、单档税号、别的账套不动；
  每删一条记一行改值记录（类 party、来源 several）。
- Cowork 公司规则（`companies.rules.forget_several`）：只删全公司与这个分店的、几个档税号的对方档规则。
- ERP 记忆（`express.choices.forget_several`）：同上，经 ``frappe.delete_doc``。
- 存规则的入口（`companies.choices._save_rule`，主档页、CC 工具、提升共用）对几个档的对方不让存。
- 接线：主档读回（钩子）、准备推送（Cowork `_decisions`、ERP `prepare`）、ERP 主档落地、两个迁移补丁都调用。

    python3 tests/test_party_several_forget.py
"""
import pathlib
import re
import sys
import types
import unittest
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[1]
for path in (ROOT / "apps/pearnly_core", ROOT / "apps/pearnly_cowork", ROOT / "apps/pearnly_erp_portal"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

TAX = "0100000000001"
ONE = "0100000000002"
CONFIG = {"reported_customers": [{"code": "C-1", "tax_id": TAX}, {"code": "C-2", "tax_id": TAX},
                                 {"code": "C-3", "tax_id": ONE}],
          "reported_suppliers": [{"code": "S-1", "tax_id": TAX}]}


class Row(dict):
    __getattr__ = dict.get


class FakeDB:
    def __init__(self):
        self.tables = {}

    def rows(self, doctype):
        return self.tables.setdefault(doctype, [])

    def sql(self, query, values=(), as_dict=False):
        table = re.search(r"`tab([^`]+)`", query).group(1)
        if "company=%s" in query:  # 公司规则：这家的对方档规则（加锁读）
            return [Row(row) for row in self.rows(table) if row["company"] == values[0] and row["kind"] == "party"]
        connection, account_set, not_like, *likes = values
        found = []
        for row in self.rows(table):
            subject = row["subject"]
            if (row["connection"] == connection and row["account_set"] == account_set and row["kind"] == "party"
                    and "|doc:" not in subject and any(subject.startswith(like.rstrip("%")) for like in likes)):
                found.append(Row(row))
        return found

    def delete(self, doctype, filters):
        names = set(filters["name"][1])
        self.tables[doctype] = [row for row in self.rows(doctype) if row["name"] not in names]


def _install_frappe():
    frappe = types.ModuleType("frappe")
    frappe.db = FakeDB()
    frappe.session = types.SimpleNamespace(user="tester@example.com")
    frappe._ = lambda text: text
    frappe.inserted = []

    class ValidationError(Exception):
        pass

    class PermissionError_(Exception):
        pass

    def throw(message, exc=ValidationError):
        raise exc(message)

    def get_all(doctype, filters=None, fields=None, limit_page_length=None, **_kw):
        out = []
        for row in frappe.db.rows(doctype):
            ok = True
            for key, wanted in (filters or {}).items():
                if isinstance(wanted, list) and wanted[0] == "not like":
                    ok = ok and wanted[1].strip("%") not in str(row.get(key) or "")
                elif row.get(key) != wanted:
                    ok = False
            if ok:
                out.append(Row(row))
        return out

    class Doc(dict):
        flags = types.SimpleNamespace()

        def insert(self, **_kw):
            frappe.inserted.append(dict(self))

    def get_doc(values):
        doc = Doc(values)
        doc.flags = types.SimpleNamespace()
        return doc

    def delete_doc(doctype, name, **_kw):
        frappe.db.delete(doctype, {"name": ["in", [name]]})
        frappe.deleted.append((doctype, name))

    frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError = ValidationError, PermissionError_, KeyError
    frappe.throw, frappe.get_all, frappe.get_doc, frappe.delete_doc = throw, get_all, get_doc, delete_doc
    frappe.deleted = []
    frappe.get_hooks = lambda name: []
    frappe.clear_messages = lambda: None
    frappe.whitelist = lambda *a, **k: (lambda fn: fn)
    frappe.local = types.SimpleNamespace(site="test")
    utils = types.ModuleType("frappe.utils")
    utils.now_datetime = lambda: datetime(2026, 12, 14, 21, 0)
    utils.add_days = lambda value, days: value
    frappe.utils = utils
    sys.modules["frappe"] = frappe
    sys.modules["frappe.utils"] = utils
    return frappe


frappe = _install_frappe()

from pearnly_core.express_rules.push import choices as C  # noqa: E402


def subject(direction, tax, name="Sample Mart"):
    return C.party_subject(direction, tax, "00000", name)


class CoworkMemory(unittest.TestCase):
    def setUp(self):
        from pearnly_cowork.push import choices as store
        self.store = store
        frappe.db.tables.clear()
        frappe.inserted.clear()
        rows = [("a", "SET1", subject("sales", TAX), "C-1"),
                ("b", "SET1", subject("sales", TAX, "Sample Mart Supercentre"), "C-1"),
                ("c", "SET1", C.party_document_subject({"buyer_name": "X", "buyer_tax": TAX, "invoice_number": "1"}, "sales"),
                 "C-2"),
                ("d", "SET1", subject("sales", ONE), "C-3"),
                ("e", "SET1", subject("purchase", TAX), "S-1"),
                ("f", "SET2", subject("sales", TAX), "C-1")]
        frappe.db.tables[store.DOCTYPE] = [{"name": name, "connection": "CONN", "account_set": key.lower(), "kind": "party",
                                            "subject": subj, "value": value} for name, key, subj, value in rows]

    def test_only_the_long_lived_memories_of_several_records_in_this_account_set_go(self):
        self.assertEqual(self.store.forget_several("CONN", "SET1", CONFIG), 2)
        self.assertEqual(sorted(row["name"] for row in frappe.db.rows(self.store.DOCTYPE)), ["c", "d", "e", "f"])
        logged = [(row["kind"], row["source"], row["old_value"], row["new_value"]) for row in frappe.inserted]
        self.assertEqual(logged, [("party", "several", "C-1", ""), ("party", "several", "C-1", "")])
        self.assertEqual(self.store.forget_several("CONN", "SET1", CONFIG), 0)  # 幂等

    def test_nothing_without_several_records_or_masters(self):
        self.assertEqual(self.store.forget_several("CONN", "SET1", {"reported_customers": CONFIG["reported_customers"][2:]}), 0)
        self.assertEqual(self.store.forget_several("CONN", "SET1", {}), 0)
        self.assertEqual(len(frappe.db.rows(self.store.DOCTYPE)), 6)

    def test_the_masters_read_hook_only_acts_on_party_lists(self):
        self.store.masters_read("CONN", "SET1", {"reported_accounts": []})
        self.assertEqual(len(frappe.db.rows(self.store.DOCTYPE)), 6)
        self.store.masters_read("CONN", "SET1", CONFIG)
        self.assertEqual(len(frappe.db.rows(self.store.DOCTYPE)), 4)


class CoworkRules(unittest.TestCase):
    def test_whole_company_and_this_branch_rules_of_several_records_go(self):
        from pearnly_cowork.companies import rules
        frappe.db.tables.clear()
        frappe.inserted.clear()
        frappe.db.tables[rules.CHOICE] = [
            {"name": "r1", "company": "CO", "kind": "party", "subject": subject("sales", TAX), "value": "C-1", "branch": ""},
            {"name": "r2", "company": "CO", "kind": "party", "subject": subject("sales", TAX, "Sample Mart Supercentre"),
             "value": "C-1", "branch": "00012"},
            {"name": "r3", "company": "CO", "kind": "party", "subject": subject("sales", TAX), "value": "C-2",
             "branch": "00015"},
            {"name": "r4", "company": "CO", "kind": "party", "subject": subject("sales", ONE), "value": "C-3", "branch": ""},
            {"name": "r5", "company": "OTHER", "kind": "party", "subject": subject("sales", TAX), "value": "C-1",
             "branch": ""}]
        self.assertEqual(rules.forget_several("CO", "00012", CONFIG, "CONN", "SET1"), 2)
        self.assertEqual(sorted(row["name"] for row in frappe.db.rows(rules.CHOICE)), ["r3", "r4", "r5"])
        self.assertEqual({(row["connection"], row["account_set"], row["source"]) for row in frappe.inserted},
                         {("CONN", "SET1", "several")})


class ErpMemory(unittest.TestCase):
    def test_only_the_long_lived_memories_of_several_records_go(self):
        from pearnly_erp_portal.express import choices
        frappe.db.tables.clear()
        frappe.deleted.clear()
        doc = C.party_document_subject({"buyer_name": "X", "buyer_tax": TAX, "invoice_number": "1"}, "sales")
        frappe.db.tables[choices.CHOICE] = [
            {"name": "a", "company": "CO", "kind": "party", "book": "K1", "subject": subject("sales", TAX)},
            {"name": "b", "company": "CO", "kind": "party", "book": "K1", "subject": doc},
            {"name": "c", "company": "CO", "kind": "party", "book": "K1", "subject": subject("sales", ONE)},
            {"name": "d", "company": "OTHER", "kind": "party", "book": "K1", "subject": subject("sales", TAX)},
            {"name": "e", "company": "CO", "kind": "party", "book": "K2", "subject": subject("sales", TAX)}]   # 另一本里答的不动（12-30）
        self.assertEqual(choices.forget_several("CO", CONFIG, "K1"), 1)
        self.assertEqual(frappe.deleted, [(choices.CHOICE, "a")])
        self.assertEqual(choices.forget_several("CO", CONFIG, "K1"), 0)


# 采购方向（12-15 主会话：同税号多档的供应商一侧各入口要与销售一样有用例）：供应商同税号两档、客户只有一档
PURCHASE_CONFIG = {"reported_suppliers": [{"code": "S-1", "tax_id": TAX}, {"code": "S-2", "tax_id": TAX},
                                          {"code": "S-3", "tax_id": ONE}],
                   "reported_customers": [{"code": "C-1", "tax_id": TAX}]}


class PurchaseSide(unittest.TestCase):
    def setUp(self):
        frappe.db.tables.clear()
        frappe.inserted.clear()
        frappe.deleted.clear()

    def test_cowork_memory_drops_only_long_lived_supplier_keys_of_several_records(self):
        from pearnly_cowork.push import choices as store
        rows = [("a", "SET1", subject("purchase", TAX), "S-1"),
                ("b", "SET1", subject("purchase", TAX, "Sample Mart Supercentre"), "S-2"),
                ("c", "SET1", C.party_document_subject({"seller_name": "X", "seller_tax": TAX, "invoice_number": "1"}, "purchase"),
                 "S-2"),
                ("d", "SET1", subject("purchase", ONE), "S-3"),
                ("e", "SET1", subject("sales", TAX), "C-1"),      # 客户只有一档：不删
                ("f", "SET2", subject("purchase", TAX), "S-1")]   # 别的账套：不删
        frappe.db.tables[store.DOCTYPE] = [{"name": name, "connection": "CONN", "account_set": key.lower(), "kind": "party",
                                            "subject": subj, "value": value} for name, key, subj, value in rows]
        self.assertEqual(store.forget_several("CONN", "SET1", PURCHASE_CONFIG), 2)
        self.assertEqual(sorted(row["name"] for row in frappe.db.rows(store.DOCTYPE)), ["c", "d", "e", "f"])
        self.assertEqual([(row["kind"], row["source"], row["old_value"]) for row in frappe.inserted],
                         [("party", "several", "S-1"), ("party", "several", "S-2")])
        self.assertEqual(store.forget_several("CONN", "SET1", PURCHASE_CONFIG), 0)  # 幂等

    def test_cowork_rules_drop_whole_company_and_this_branch_supplier_rules(self):
        from pearnly_cowork.companies import rules
        frappe.db.tables[rules.CHOICE] = [
            {"name": "r1", "company": "CO", "kind": "party", "subject": subject("purchase", TAX), "value": "S-1", "branch": ""},
            {"name": "r2", "company": "CO", "kind": "party", "subject": subject("purchase", TAX), "value": "S-2",
             "branch": "00012"},
            {"name": "r3", "company": "CO", "kind": "party", "subject": subject("purchase", TAX), "value": "S-1",
             "branch": "00015"},
            {"name": "r4", "company": "CO", "kind": "party", "subject": subject("sales", TAX), "value": "C-1", "branch": ""},
            {"name": "r5", "company": "CO", "kind": "party", "subject": subject("purchase", ONE), "value": "S-3", "branch": ""}]
        self.assertEqual(rules.forget_several("CO", "00012", PURCHASE_CONFIG, "CONN", "SET1"), 2)
        self.assertEqual(sorted(row["name"] for row in frappe.db.rows(rules.CHOICE)), ["r3", "r4", "r5"])

    def test_erp_memory_drops_only_long_lived_supplier_keys_of_several_records(self):
        from pearnly_erp_portal.express import choices
        doc = C.party_document_subject({"seller_name": "X", "seller_tax": TAX, "invoice_number": "1"}, "purchase")
        frappe.db.tables[choices.CHOICE] = [
            {"name": "a", "company": "CO", "kind": "party", "book": "K1", "subject": subject("purchase", TAX)},
            {"name": "b", "company": "CO", "kind": "party", "book": "K1", "subject": doc},
            {"name": "c", "company": "CO", "kind": "party", "book": "K1", "subject": subject("sales", TAX)},
            {"name": "d", "company": "CO", "kind": "party", "book": "K1", "subject": subject("purchase", ONE)}]
        self.assertEqual(choices.forget_several("CO", PURCHASE_CONFIG, "K1"), 1)
        self.assertEqual(frappe.deleted, [(choices.CHOICE, "a")])


class SaveRefused(unittest.TestCase):
    def test_the_rule_save_refuses_a_party_of_several_records(self):
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/companies/choices.py").read_text(encoding="utf-8")
        body = source[source.index("def _save_rule("):source.index("def save_rule(")]
        gate = body.index("stale_party_subject")
        self.assertLess(gate, body.index("rules.save("))
        self.assertIn('frappe.throw(_("cowork.company.choice_unsupported"))', body[gate:gate + 300])
        for caller, after in (("def save_rule(", "def promote("), ("def promote(", "def ")):
            part = source[source.index(caller) + len(caller):]
            self.assertIn("_save_rule(", part[:part.index("\ndef ")] if "\ndef " in part else part)


class Wiring(unittest.TestCase):
    def read(self, path):
        return (ROOT / path).read_text(encoding="utf-8")

    def test_every_moment_of_detection_deletes(self):
        hooks = self.read("apps/pearnly_cowork/pearnly_cowork/hooks.py")
        self.assertIn('cowork_account_masters_read = ["pearnly_cowork.push.choices.masters_read"]', hooks)
        self.assertIn('cowork_push_company_rules_several = ["pearnly_cowork.companies.rules.several_for_push"]', hooks)
        self.assertIn("cowork_account_masters_read", self.read("apps/pearnly_cowork/pearnly_cowork/connections/collector.py"))
        service = self.read("apps/pearnly_cowork/pearnly_cowork/push/application/service.py")
        self.assertIn("_forget_several(connection, account_set, fields, direction, config, company)", service)
        self.assertIn("cowork_push_company_rules_several", service)
        self.assertIn("choices.forget_several(", self.read("apps/pearnly_erp_portal/pearnly_erp_portal/express/prepare.py"))
        self.assertIn("choices.forget_several(", self.read("apps/pearnly_erp_portal/pearnly_erp_portal/express/masters.py"))
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/sales/entry.py",
                     "apps/pearnly_erp_portal/pearnly_erp_portal/purchasing/entry.py"):
            self.assertIn("express_push.remember_picked_party(", self.read(path))  # 网页表单人选的档记成这张票的答案
        self.assertIn("native_push.withdraw_several(",
                      self.read("apps/pearnly_cowork/pearnly_cowork/patches/v0_0_30_drop_several_party_choices.py"))
        self.assertIn("push.requeue_several(",
                      self.read("apps/pearnly_erp_portal/pearnly_erp_portal/patches/v1_37_drop_several_party_choices.py"))
        self.assertIn("pearnly_cowork.patches.v0_0_30_drop_several_party_choices",
                      self.read("apps/pearnly_cowork/pearnly_cowork/patches.txt"))
        self.assertIn("pearnly_erp_portal.patches.v1_37_drop_several_party_choices",
                      self.read("apps/pearnly_erp_portal/pearnly_erp_portal/patches.txt"))


if __name__ == "__main__":
    unittest.main()
