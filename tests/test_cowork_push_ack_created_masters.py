"""Cowork 推送回执里的 ``meta.created_masters`` 只列这次真新建的存货（行上 ``created`` 为真）（11-19）。

以前把这张单所有行的存货码都列进来，11-19 被误读成「CC 新建了用品名当码的存货」（实为客户自己的档）。
不连库：从 ``push/native/service.py`` 源码只取 ``_response`` 这一个函数，配纯契约的 ``express_rules.push.common`` 跑。
"""
import ast
import importlib.util
import pathlib
import sys
import unittest
import types
from copy import deepcopy
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
SERVICE = ROOT / "apps/pearnly_cowork/pearnly_cowork/push/native/service.py"
CONTRACTS = ROOT / "apps/pearnly_cowork/pearnly_cowork/push/native/contracts.py"

from pearnly_core.cc_desktop.wire import report_rules  # noqa: E402
from pearnly_core.express_rules.push import common  # noqa: E402


def _load_contracts():
    """推送记录的纯值契约（无框架）：按文件取，不经 pearnly_cowork 包（包的入口要 frappe）。"""
    spec = importlib.util.spec_from_file_location("cowork_push_native_contracts", CONTRACTS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CONTRACT = _load_contracts()


def _load_response():
    tree = ast.parse(SERVICE.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_response")
    namespace = {"common": common, "deepcopy": deepcopy, "report_rules": report_rules, "encode": CONTRACT.encode,
                 "PushLedgerError": CONTRACT.PushLedgerError}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SERVICE), "exec"), namespace)
    return namespace["_response"]


def _load_merge(completion, fake_frappe, conflicts):
    tree = ast.parse(SERVICE.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_merge_new_masters")
    namespace = {"completion": completion, "frappe": fake_frappe, "conflicts": conflicts, "uuid4": lambda: types.SimpleNamespace(hex="x")}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(SERVICE), "exec"), namespace)
    return namespace["_merge_new_masters"]


class MergeNeverBlocksTheReceipt(unittest.TestCase):
    """收回执时并新建主档行出错（12-05）：回到保存点、记日志，回执照收；数据库冲突照常往外交给整笔重来。"""

    def setUp(self):
        self.frappe = types.SimpleNamespace(db=types.SimpleNamespace(savepoint=mock.Mock(), rollback=mock.Mock()),
                                            log_error=mock.Mock(), get_traceback=lambda: "trace")
        self.conflicts = types.SimpleNamespace(is_conflict=lambda error: isinstance(error, Deadlock))

    def test_any_error_rolls_back_to_the_savepoint_and_is_logged(self):
        completion = types.SimpleNamespace(new_masters=mock.Mock(side_effect=KeyError("x")))
        _load_merge(completion, self.frappe, self.conflicts)("ROW", {"t": 1}, {"suppliers": []})
        self.frappe.db.savepoint.assert_called_once_with("cowork_new_masters_x")
        self.frappe.db.rollback.assert_called_once_with(save_point="cowork_new_masters_x")
        self.assertEqual(self.frappe.log_error.call_count, 1)

    def test_a_conflict_still_goes_out_and_success_touches_nothing(self):
        completion = types.SimpleNamespace(new_masters=mock.Mock(side_effect=Deadlock()))
        with self.assertRaises(Deadlock):
            _load_merge(completion, self.frappe, self.conflicts)("ROW", {}, {"suppliers": []})
        completion = types.SimpleNamespace(new_masters=mock.Mock())
        _load_merge(completion, self.frappe, self.conflicts)("ROW", {}, {"suppliers": []})
        completion.new_masters.assert_called_once_with("ROW", {}, {"suppliers": []})
        self.frappe.db.rollback.assert_not_called()
        self.frappe.log_error.assert_not_called()


class Deadlock(Exception):
    pass

class CreatedMastersTest(unittest.TestCase):
    def setUp(self):
        self.response = _load_response()

    def test_new_master_rows_are_kept_cleaned_for_the_account_facts(self):
        """CC 桌面版回执 meta.new_masters（12-05）：净化后留在回执里，收回执时并进账套资料（`stock_effects.add_new_masters`）；
        别的键、没编码的行不留；没报就没有这一键。代录转人工的回执也留（开工前建的档录没录成都在账套里）。"""
        sent = {"suppliers": [{"code": "S2", "name": "n", "tax_id": "1", "branch": "00000", "junk": "x"}, {"name": "no code"}]}
        for stage in (common.STAGE_SUCCESS, common.STAGE_FAILED):
            body = self.response("legacy", stage, "IV1", None, {report_rules.NEW_MASTERS_META: sent})
            self.assertEqual(body["meta"][report_rules.NEW_MASTERS_META],
                             {"suppliers": [{"code": "S2", "name": "n", "tax_id": "1", "branch": "00000"}]})
        self.assertNotIn(report_rules.NEW_MASTERS_META, self.response("legacy", common.STAGE_SUCCESS, "IV1", None, {})["meta"])

    def test_new_master_rows_that_would_overflow_the_receipt_are_dropped_and_the_rest_kept(self):
        """新建主档行让整份回执超过存储上限（`contracts.encode` 会拒收整份）：先去掉它，单号与别的 meta 照留（12-05）。"""
        sent = {"products": [{"code": f"P{n}", "name": "ก" * 150, "kind": "stock"} for n in range(500)]}
        saved = CONTRACT.MAX_JSON_BYTES
        CONTRACT.MAX_JSON_BYTES = 20000
        try:
            body = self.response("legacy", common.STAGE_SUCCESS, "IV1", None,
                                 {report_rules.NEW_MASTERS_META: sent, "party_code": "S1"})
        finally:
            CONTRACT.MAX_JSON_BYTES = saved
        self.assertNotIn(report_rules.NEW_MASTERS_META, body["meta"])
        self.assertEqual((body["express_docnum"], body["meta"]["party_code"]), ("IV1", "S1"))
        # 不超的照留
        body = self.response("legacy", common.STAGE_SUCCESS, "IV1", None, {report_rules.NEW_MASTERS_META: sent})
        self.assertEqual(len(body["meta"][report_rules.NEW_MASTERS_META]["products"]), 500)

    def test_only_items_created_on_this_document_are_listed(self):
        modes = [{"mode": common.ITEM_MODE_STOCK, "stkcod": "NEW-1", "created": True},
                 {"mode": common.ITEM_MODE_STOCK, "stkcod": "OLD-1", "created": False},
                 {"mode": common.ITEM_MODE_STOCK, "stkcod": "OLD-2"}]
        body = self.response("legacy", common.STAGE_SUCCESS, "IV1", modes, {})
        self.assertEqual(body["meta"]["created_masters"], ["NEW-1"])

    def test_a_document_that_created_nothing_has_no_list(self):
        modes = [{"mode": common.ITEM_MODE_STOCK, "stkcod": "OLD-1", "created": False}]
        body = self.response("legacy", common.STAGE_SUCCESS, "IV1", modes, {})
        self.assertNotIn("created_masters", body["meta"])

    def test_a_list_reported_by_the_desktop_is_kept(self):
        modes = [{"mode": common.ITEM_MODE_STOCK, "stkcod": "NEW-1", "created": True}]
        body = self.response("legacy", common.STAGE_SUCCESS, "IV1", modes, {"created_masters": ["X"]})
        self.assertEqual(body["meta"]["created_masters"], ["X"])

    def test_a_failed_push_lists_nothing(self):
        modes = [{"mode": common.ITEM_MODE_STOCK, "stkcod": "NEW-1", "created": True}]
        body = self.response("legacy", common.STAGE_FAILED, None, modes, {})
        self.assertNotIn("created_masters", body["meta"])


if __name__ == "__main__":
    unittest.main()
