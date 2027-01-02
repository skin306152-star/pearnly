"""「先查没有再存」的登记撞上别人同一刻先存的（D-295）：用先存好的那一份，或照原有的「已存在 / 已被占用」报，不露数据库原文。不连库；
真库并发的结果记在 docs/work/2027-01-02-taken-keys.md。"""
import ast
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

APPS = Path(__file__).resolve().parents[1] / "apps"
# 登记所在的函数 → 它必须经共用层（`transaction.keyed`）存
SITES = {
    "pearnly_erp_portal/pearnly_erp_portal/cashier/sales.py": ("_insert",),
    "pearnly_erp_portal/pearnly_erp_portal/products/categories.py": ("_store", "ensure"),
    "pearnly_erp_portal/pearnly_erp_portal/products/service.py": ("store",),
    "pearnly_cowork/pearnly_cowork/reconciliation/recon_tasks.py": ("add",),
    "pearnly_cowork/pearnly_cowork/reconciliation/vat_check_service.py": ("create",),
    "pearnly_cowork/pearnly_cowork/companies/rules.py": ("save",),
    "pearnly_cowork/pearnly_cowork/folder_intake/company_folders.py": ("bind",),
    "pearnly_cowork/pearnly_cowork/pos_import/layouts.py": ("remember",),
    "pearnly_dms/pearnly_dms/connections/api.py": ("_add_account",),
    "pearnly_dms/pearnly_dms/intake/id_card.py": ("match_customer",),
    "pearnly_control/pearnly_control/billing_remote.py": ("sync_topups",),
    "pearnly_control/pearnly_control/provisioning.py": ("build_plan", "_ensure_deployment"),
    "pearnly_core/pearnly_core/remote/computers.py": ("register",),
}


class Taken(Exception):
    pass


class Refused(Exception):
    pass


def _throw(message, *args):
    raise Refused(message)


def _frappe():
    frappe = types.ModuleType("frappe")
    frappe.DuplicateEntryError, frappe.UniqueValidationError = type("DuplicateEntryError", (Exception,), {}), Taken
    frappe._, frappe.throw = (lambda text: text), _throw
    frappe.db, frappe.local = mock.MagicMock(), types.SimpleNamespace(message_log=[])
    frappe.whitelist = lambda *args, **kwargs: (lambda function: function)
    return frappe


def _functions(path, names, scope):
    """只取要测的几个函数来跑（整个模块依赖太多）；它们用到的名字由 ``scope`` 给。"""
    tree = ast.parse((APPS / path).read_text(encoding="utf-8"))
    body = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body, []), path, "exec"), scope)
    return types.SimpleNamespace(**scope)


class Sites(unittest.TestCase):
    def setUp(self):
        self.frappe = _frappe()
        with mock.patch.dict(sys.modules, {"frappe": self.frappe}):
            spec = importlib.util.spec_from_file_location("keyed", APPS / "pearnly_core/pearnly_core/transaction/keyed.py")
            self.keyed = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.keyed)
        self.conflicts = types.SimpleNamespace(BUSY="busy")

    def test_every_site_stores_through_the_shared_layer(self):
        for path, names in SITES.items():
            tree = ast.parse((APPS / path).read_text(encoding="utf-8"))
            found = {node.name: ast.unparse(node) for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
            for name in names:
                self.assertRegex(found[name], r"keyed\.(write|taken)\(", f"{path} {name}")

    def test_taken_says_whether_someone_else_was_first(self):
        self.assertFalse(self.keyed.taken(lambda: "saved"))
        self.assertTrue(self.keyed.taken(mock.Mock(side_effect=Taken)))
        with self.assertRaises(ValueError):
            self.keyed.taken(mock.Mock(side_effect=ValueError))

    def sales(self, made):
        return _functions("pearnly_erp_portal/pearnly_erp_portal/cashier/sales.py", {"_insert"}, {
            "keyed": self.keyed, "frappe": self.frappe, "conflicts": self.conflicts, "_": self.frappe._,
            "_receipt_no": lambda doc: "SI-1", "_already_made": lambda uuid: made})

    def test_the_second_checkout_gets_the_first_receipt(self):
        doc = mock.Mock(client_uuid="u1")
        self.assertIsNone(self.sales(None)._insert(doc))
        self.assertEqual(doc.receipt_no, "SI-1")
        doc.insert.side_effect = Taken
        self.assertEqual(self.sales({"name": "S1", "deduped": True})._insert(doc), {"name": "S1", "deduped": True})
        self.assertEqual(self.frappe.db.rollback.call_args, mock.call())  # 整笔退掉再读，这边一行不留
        with self.assertRaises(Refused):
            self.sales(None)._insert(doc)

    def tasks(self, row):
        self.frappe.db.get_value.return_value = row
        module = _functions("pearnly_cowork/pearnly_cowork/reconciliation/recon_tasks.py", {"add"}, {
            "keyed": self.keyed, "frappe": self.frappe, "conflicts": self.conflicts, "_": self.frappe._, "json_loads": lambda text: text})
        return lambda doc, persist: module.add(types.SimpleNamespace(task="T"), doc, persist)

    def test_the_same_reconciliation_request_uses_the_stored_one(self):
        doc = types.SimpleNamespace(record_id="CBR-1", request_digest="d", workspace="W")
        row = types.SimpleNamespace(request_digest="d", workspace="W", summary_json="sum", status="completed")
        self.assertIsNone(self.tasks(row)(doc, lambda doc: None))
        again = mock.Mock(side_effect=Taken)
        self.assertEqual(self.tasks(row)(doc, again), {"name": "CBR-1", "replayed": True, "summary": "sum", "status": "completed"})
        self.assertTrue(self.frappe.db.get_value.call_args.kwargs["for_update"])
        for other in ({"request_digest": "x"}, {"workspace": "X"}):  # 同一个请求号、内容不同：照旧拒
            with self.assertRaises(Refused):
                self.tasks(types.SimpleNamespace(**{**vars(row), **other}))(doc, again)

    def test_a_code_taken_at_the_same_moment_names_its_holder(self):
        codes = types.SimpleNamespace(TAKEN="taken", assert_free=mock.Mock(side_effect=Refused("used by X")))
        store = _functions("pearnly_erp_portal/pearnly_erp_portal/products/service.py", {"store"}, {
            "keyed": self.keyed, "frappe": self.frappe, "codes": codes, "_": self.frappe._}).store
        doc = types.SimpleNamespace(name="P1", code="P-1", internal_code=None)
        store(doc, lambda: None)
        codes.assert_free.assert_not_called()
        with self.assertRaisesRegex(Refused, "used by X"):
            store(doc, mock.Mock(side_effect=Taken))
        codes.assert_free.assert_called_with("P-1", owner=None, exclude="P1", lock=True)


if __name__ == "__main__":
    unittest.main()
