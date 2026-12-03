"""先查再插的三处（12-03 #11）：默认收银台、默认公司带唯一键 ``default_key``，撞重复键回保存点读先到的；DMS 换读档账号锁住
连接行再重读删插。补丁 `v1_36_default_keys`：存量默认行填键，并发留下的多余默认只取消默认标记、不删行。

只读源码 + 补丁的 ``plan`` 用替身 ``frappe.db.sql`` 跑；真并发在实验栈（`scripts/regression/default_keys_race.py`）。

    python3 tests/test_default_keys.py
"""
import ast
import importlib.util
import json
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
ERP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"
DMS = ROOT / "apps/pearnly_dms/pearnly_dms"


def function(path, name):
    source = path.read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(source, node)
    raise AssertionError(f"{name} not in {path}")


class UniqueColumns(unittest.TestCase):
    def test_both_doctypes_have_a_hidden_unique_default_key(self):
        for path in ("doctype/erp_pos_terminal/erp_pos_terminal.json", "doctype/erp_company/erp_company.json"):
            data = json.loads((ERP / "pearnly_erp_portal" / path).read_text(encoding="utf-8"))
            [field] = [field for field in data["fields"] if field["fieldname"] == "default_key"]
            with self.subTest(path=path):
                self.assertEqual((field["unique"], field["hidden"], field["read_only"], field["no_copy"]), (1, 1, 1, 1))
                self.assertIn("default_key", data["field_order"])

    def test_controllers_keep_the_key_with_the_flag(self):
        terminal = function(ERP / "pearnly_erp_portal/doctype/erp_pos_terminal/erp_pos_terminal.py", "validate")
        self.assertIn("self.default_key = (self.company or None) if self.is_default else None", terminal)  # 空公司不写空串
        self.assertIn('{"is_default": 0, "default_key": None}', terminal)
        company = function(ERP / "pearnly_erp_portal/doctype/erp_company/erp_company.py", "validate")
        self.assertIn("self.default_key = DEFAULT_KEY if self.is_default else None", company)
        self.assertIn('{"is_default": 0, "default_key": None}', company)
        create = function(ERP / "cashier/terminals.py", "create_terminal")
        self.assertIn('{"is_default": 0, "default_key": None}', create)

    def test_ensure_default_falls_back_to_the_first_one_on_a_unique_clash(self):
        for path, key in ((ERP / "cashier/terminals.py", '{"company": company, "is_default": 1}'),
                          (ERP / "masters/company.py", '{"is_default": 1}')):
            body = function(path, "ensure_default")
            with self.subTest(path=path.name):
                self.assertLess(body.index("frappe.db.savepoint(DEFAULT_SAVEPOINT)"), body.index("doc.insert("))
                caught = body.split("except Exception as error:", 1)[1]
                self.assertIn("unique_clash(error)", caught)
                self.assertIn("frappe.db.rollback(save_point=DEFAULT_SAVEPOINT)", caught)
                self.assertIn("frappe.clear_messages()", caught)
                # 按默认标记找（不按 default_key：公司改名后键里还是旧名），加锁读看得到先到的、刚提交的行
                self.assertIn(key + ', "name", for_update=True)', caught)

    def test_a_unique_clash_is_what_frappe_raises_for_a_unique_column(self):
        """锁定版本 Frappe 16.33 ``db_insert``：非主键的唯一列撞了抛 ``UniqueValidationError``；``set_value`` 抛数据库 1062。"""
        clash = function(ERP / "masters/company.py", "unique_clash")
        self.assertIn("(frappe.UniqueValidationError, frappe.DuplicateEntryError)", clash)
        self.assertIn("frappe.db.is_unique_key_violation(error)", clash)


class DmsReadAccount(unittest.TestCase):
    def test_the_connection_row_is_locked_before_the_accounts_are_read_again_and_replaced(self):
        body = function(DMS / "connections/api.py", "_set_read_account")
        lock = body.index('frappe.db.get_value(ENDPOINT, _endpoint_name(), "name", for_update=True)')
        self.assertLess(body.index("probe(url, username, password"), lock)  # 外部试号不攥着锁
        reread = body.index('current = frappe.db.sql(f"""select name, username from `tab{SYSTEM_ACCOUNT}`', lock)
        self.assertIn("where purpose = 'read' for update", body[reread:reread + 300])  # 锁定版 get_all 不收 for_update
        self.assertLess(reread, body.index("frappe.delete_doc(SYSTEM_ACCOUNT"))


class Patch(unittest.TestCase):
    def setUp(self):
        self.terminals, self.companies = [], []
        frappe = types.ModuleType("frappe")

        def sql(query, *args, **kwargs):
            return list(self.terminals if "ERP POS Terminal" in query else self.companies)

        frappe.db = types.SimpleNamespace(sql=sql)
        spec = importlib.util.spec_from_file_location("v1_36", ERP / "patches/v1_36_default_keys.py")
        self.patch = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"frappe": frappe}):
            spec.loader.exec_module(self.patch)

    def test_the_earliest_default_keeps_the_key_and_extra_ones_only_lose_the_flag(self):
        # 已按 company, creation 排好（同补丁里的 order by）
        self.terminals = [("T0", "", None), ("T1", "CO-1", None), ("T2", "CO-1", None), ("T3", "CO-2", "CO-2"),
                          ("T4", "CO-3", None)]  # T0：没有公司的旧行不动
        self.companies = [("C1", None), ("C2", None)]
        self.assertEqual(self.patch.plan(), {"terminals": [("T1", "CO-1"), ("T2", None), ("T4", "CO-3")],
                                             "companies": [("C1", "default"), ("C2", None)]})

    def test_a_second_run_changes_nothing(self):
        self.terminals = [("T1", "CO-1", "CO-1"), ("T3", "CO-2", "CO-2")]
        self.companies = [("C1", "default")]
        self.assertEqual(self.patch.plan(), {"terminals": [], "companies": []})

    def test_it_never_deletes_rows(self):
        source = (ERP / "patches/v1_36_default_keys.py").read_text(encoding="utf-8")
        self.assertNotIn("delete", source.replace("delete_key", ""))
        self.assertIn("pearnly_erp_portal.patches.v1_36_default_keys",
                      (ERP / "patches.txt").read_text(encoding="utf-8").split("[post_model_sync]", 1)[1])


if __name__ == "__main__":
    unittest.main()
