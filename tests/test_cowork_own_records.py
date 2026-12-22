"""Cowork 只看自己的记录（用户 12-15，评估 `docs/work/2026-12-15-cowork-own-records-评估.md` 第 14 节第 5、6 步）。

权限行取自真的 DocType 定义，判据是真的 `access.scope`、`reconciliation.recon_access`、`files.access`、`folder_intake.ownership` 与共用的
`pearnly_core.desk.own_records`；替身只换框架（角色、会话、库）。原生 get_list / check_permission 按 If Owner 收窄那一层在实验栈上实测。
"""
import importlib
import json
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "apps/pearnly_cowork"))
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

HISTORY, SOURCE = "Cowork OCR History", "Cowork Source File"
BANK, INCOME, VAT = "Cowork Bank Reconciliation", "Cowork Income Reconciliation", "Cowork VAT Check"
SHARED = ("Cowork Tax Draft", "Cowork Stocktake Task")  # 按公司、按月的共用底稿与盘点：不分人
DEFINITIONS = {}
for path in (ROOT / "apps/pearnly_cowork").glob("**/doctype/*/*.json"):
    body = json.loads(path.read_text(encoding="utf-8"))
    DEFINITIONS[body.get("name")] = body
ROLES = {"a@x": {"Cowork Intake", BANK, "Cowork Income Reconciliation", "Cowork VAT Check"},
         "team@x": {"Cowork Intake", "Cowork Team"}, "reader@x": {"Cowork OCR History"},
         "all@x": {"Cowork Intake", BANK, "Cowork All Records"}, "boss@x": {"Cowork Admin"}}


class PermissionError(Exception):
    pass


class Row(dict):
    __getattr__ = dict.get


def _install():
    frappe = types.ModuleType("frappe")
    frappe._ = lambda text: text
    frappe.PermissionError = PermissionError
    frappe.session = types.SimpleNamespace(user="a@x")
    frappe.conf = {"pearnly_product": "cowork"}
    frappe.whitelist = lambda *a, **k: (lambda f: f)
    frappe.get_roles = lambda user=None: list(ROLES.get(user or frappe.session.user, ()))
    frappe.get_meta = lambda doctype: types.SimpleNamespace(permissions=[
        types.SimpleNamespace(**{"permlevel": 0, "if_owner": 0, "read": 0, "write": 0, "create": 0, **row})
        for row in DEFINITIONS[doctype]["permissions"]])

    def throw(message, exc=Exception):
        raise exc(message)

    frappe.throw = throw
    frappe.db = types.SimpleNamespace(escape=lambda value: "'" + str(value) + "'", sql=lambda sql, *a, **k: [[1]],
                                      get_value=lambda *a, **k: 1)
    frappe.get_all = lambda doctype, **k: ["WS"] if doctype == "Cowork Workspace" else []
    sys.modules["frappe"] = frappe
    utils = types.ModuleType("frappe.utils")
    utils.get_url = lambda: ""
    sys.modules["frappe.utils"] = utils
    shell = types.ModuleType("pearnly_core.shell")
    shell.entitlements = lambda: ["intake", "ocr_history", "recon"]
    sys.modules["pearnly_core.shell"] = shell
    return frappe


frappe = _install()
scope = importlib.import_module("pearnly_cowork.access.scope")
files = importlib.import_module("pearnly_cowork.files.access")
bank = importlib.import_module("pearnly_cowork.reconciliation.bank_recon_access")
ownership = importlib.import_module("pearnly_cowork.folder_intake.ownership")


class OwnRecords(unittest.TestCase):
    def setUp(self):
        frappe.session.user = "a@x"

    def test_staff_and_managers_see_only_their_own_until_the_box_is_ticked(self):
        for user, only in (("a@x", True), ("team@x", True), ("reader@x", True), ("all@x", False), ("boss@x", False),
                           ("Administrator", False)):
            with self.subTest(user=user):
                self.assertEqual(scope.own_only(user), only)
                self.assertEqual(scope.sees("b@x", user), not only)
                self.assertTrue(scope.sees(user, user))
                self.assertEqual(" AND `tabCowork OCR History`.`owner` = '%s'" % user in scope.history_query(user), only)
        self.assertEqual(scope.own_filters(), {"owner": "a@x"})
        with self.assertRaises(PermissionError):
            scope.require_own("b@x")
        scope.require_own("a@x")

    def test_every_table_with_personal_records_is_narrowed_and_the_shared_ones_are_not(self):
        for doctype in (HISTORY, SOURCE, BANK, INCOME, VAT):
            rows = {row["role"]: row for row in DEFINITIONS[doctype]["permissions"]}
            with self.subTest(doctype=doctype):
                self.assertFalse(rows["Cowork Admin"].get("if_owner"))
                self.assertFalse(rows["Cowork All Records"].get("if_owner"))
                self.assertFalse(rows["Cowork All Records"].get("create"))
                others = set(rows) - {"Cowork Admin", "Cowork All Records"}
                self.assertTrue(others and all(rows[role].get("if_owner") for role in others))
        for doctype in SHARED:
            self.assertFalse(any(row.get("if_owner") for row in DEFINITIONS[doctype]["permissions"]), doctype)

    def test_the_box_alone_opens_nothing(self):
        ROLES["only@x"] = {"Cowork All Records"}
        self.addCleanup(ROLES.pop, "only@x")
        self.assertEqual(scope.history_query("only@x"), "1=0")
        self.assertFalse(scope.allowed("intake", "only@x"))
        self.assertFalse(bank.allowed("only@x"))

    def test_an_original_uploaded_by_a_colleague_is_closed(self):
        source = Row(name="S1", workspace="WS", client="", kind="pdf", page_count=1, binding_complete=1, uploaded_by="b@x",
                     reference_kind="physical_page")
        files.references = lambda name: [Row(name="H1", owner="b@x", workspace="WS", client="", source_page_indices="[1]")]
        self.assertFalse(files.full_allowed(source))
        self.assertTrue(files.full_allowed(source, "all@x"))
        self.assertTrue(files.full_allowed(source, "boss@x"))
        self.assertTrue(files.full_allowed(source, "b@x") if ROLES.setdefault("b@x", {"Cowork Intake"}) else False)
        with self.assertRaises(PermissionError):
            files.require_page(Row(name="H1", owner="b@x", workspace="WS", client="", source_page_indices="[1]", source_file="S1"), 1)

    def test_a_reconciliation_of_a_colleague_is_neither_opened_nor_listed(self):
        mine, theirs = (Row(name=n, workspace="WS", owner=o) for n, o in (("T1", "a@x"), ("T2", "b@x")))
        bank.require_task(mine)
        with self.assertRaises(PermissionError):
            bank.require_task(theirs)
        self.assertEqual(bank.own_filters(), {"owner": "a@x"})
        self.assertIn("t.owner='a@x'", bank.row_query())
        frappe.session.user = "all@x"
        bank.require_task(theirs)
        self.assertEqual(bank.own_filters(), {})
        self.assertNotIn("t.owner", bank.row_query())

    def test_a_task_keeps_its_owner_until_that_person_cannot_run_it(self):
        machine = types.ModuleType("pearnly_cowork.folder_intake.machine")
        machine.owner_ready = lambda rule: rule["rule_owner"] != "left@x"
        sys.modules[machine.__name__] = machine
        importlib.import_module("pearnly_cowork.folder_intake").machine = machine
        self.assertEqual(ownership.owner_after(Row(rule_owner="b@x")), "b@x")
        cleared = []
        frappe.clear_messages = lambda: cleared.append(1)
        self.assertEqual(ownership.owner_after(Row(rule_owner="left@x")), "a@x")
        self.assertEqual(cleared, [1])  # 判原负责人时留下的「没有权限」不跟着保存成功弹出来
        self.assertEqual(ownership.owner_after(Row()), "a@x")
        self.assertEqual(ownership.rule_filters(), {"rule_owner": "a@x"})
        self.assertEqual(ownership.rule_filters("all@x"), {})


class MonthLedgerReadsAreNative(unittest.TestCase):
    """右栏「月结 · 需处理」另有一处取数（`companies.ledger`）：识别记录只许走原生 ``get_list``（按 If Owner 收窄，只看自己的人不列同事的单，
    12-22 真机），不许换成不按人的 ``get_all`` / SQL；定时任务并上本人的条件。真收窄在实验栈上实测。"""

    def test_documents_come_from_get_list_only(self):
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/companies/ledger.py").read_text(encoding="utf-8")
        self.assertEqual((source.count("frappe.get_list(HISTORY"), source.count("frappe.get_all(HISTORY"), source.count("frappe.db.sql")),
                         (3, 0, 0))
        self.assertIn("frappe.get_all(RULE, filters={\"connection\": [\"in\", usable], **ownership.rule_filters()}", source)
        self.assertNotIn("ignore_permissions", source.split("def _documents", 1)[1].split("\ndef ", 1)[0])


if __name__ == "__main__":
    unittest.main()
