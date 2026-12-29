"""代录不含 MR.ERP、云端 Express（用户 12-22：「东西先保留，但是入口关闭，选代录，反应就不显示云端和mr.erp」），两个产品一套做法：

- 一处名单：``contracts.OPERATOR_LEDGERS`` 说代录做哪几种账本，``contracts.refusal`` / ``operable`` 与引导声明都读它；重开只改这一处；
- 两个产品的 ``unavailable`` 钩子与选公司弹窗同一处判：账本是 MR.ERP、账套全在云端 Express 的公司不能代录；
- 上线迁移：排着队、没领走的 MR.ERP / 云端代录单撤回，所在的任务收尾并写原因。

选公司的名单、建任务、交单、侧栏各在自己的测试里（test_cowork_companies、test_erp_cc_companies、test_express_operator_tasks、
test_express_operator_shared、test_cc_company_picker）。

    python3 tests/test_operator_ledger_available.py
"""
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "apps/pearnly_core/pearnly_core"
ns = types.SimpleNamespace


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
CONTRACTS = _load("ola_contracts", CORE / "express_operator/contracts.py")
SITE_TIME = _load("ola_site_time", CORE / "site_time/__init__.py")
from pearnly_core.cc_desktop.wire import unknown_rules as UNKNOWN  # noqa: E402 —— 纯规则，直接用真的


def _package(name, **attrs):
    module = types.ModuleType(name)
    module.__path__ = []
    module.__dict__.update(attrs)
    return module


with mock.patch.dict(sys.modules, {"pearnly_core": _package("pearnly_core"),
                                   "pearnly_core.express_operator": _package("pearnly_core.express_operator", contracts=CONTRACTS),
                                   "pearnly_core.express_operator.contracts": CONTRACTS}):
    DECLARATION = _load("ola_declaration", CORE / "assistant/guide/declaration.py")


class Switch(unittest.TestCase):
    def test_one_switch_says_which_ledgers_can_be_entered_on_the_computer(self):
        self.assertFalse(CONTRACTS.MRERP_OPERATOR_ENABLED)
        self.assertFalse(CONTRACTS.operable("mrerp"))
        self.assertTrue(all(CONTRACTS.operable(adapter) for adapter in ("express", "erp", "", None)))
        self.assertEqual((CONTRACTS.refusal("express_cloud"), CONTRACTS.refusal("mrerp")), ("operator_cloud", "operator_mrerp"))
        self.assertIs(DECLARATION.OPERATOR_LEDGERS, CONTRACTS.OPERATOR_LEDGERS)  # 只有一份名单
        self.assertLessEqual(set(CONTRACTS.OPERATOR_LEDGERS), set(DECLARATION.LEDGERS))
        for ledger in ("mrerp", "express_cloud"):
            self.assertEqual(ledger in CONTRACTS.OPERATOR_LEDGERS, CONTRACTS.operable(ledger))
        # 重开只改那一处：名单加回去，开关与判定都跟着开
        source = (CORE / "express_operator/contracts.py").read_text(encoding="utf-8")
        line = 'OPERATOR_LEDGERS = ("express_local",)'
        self.assertEqual(source.count(line), 1)
        opened = {"__name__": "opened"}
        exec(source.replace(line, 'OPERATOR_LEDGERS = ("express_local", "express_cloud", "mrerp")'), opened)
        self.assertTrue(opened["MRERP_OPERATOR_ENABLED"] and opened["operable"]("express_cloud") and opened["operable"]("mrerp"))

    def test_a_guide_faces_mrerp_only_in_direct_mode(self):
        guide = {"ledgers": ["express_local", "express_cloud", "mrerp"]}
        self.assertEqual(DECLARATION.ledgers_of(guide, "chat"), ["express_local", "express_cloud", "mrerp"])
        self.assertEqual(DECLARATION.ledgers_of(guide, "operator"), ["express_local"])


class Hooks(unittest.TestCase):
    def modules(self, **more):
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.session = ns(user="a@x.th")
        frappe.PermissionError, frappe.DoesNotExistError = PermissionError, LookupError
        operator = _package("pearnly_core.express_operator", contracts=CONTRACTS)
        patcher = mock.patch.dict(sys.modules, {
            "frappe": frappe, "pearnly_core": _package("pearnly_core", site_time=SITE_TIME), "pearnly_core.express_operator": operator,
            "pearnly_core.express_operator.contracts": CONTRACTS,
            "pearnly_core.cc_desktop": _package("pearnly_core.cc_desktop", jobs=ns()),
            "pearnly_core.cc_desktop.wire": _package("pearnly_core.cc_desktop.wire", unknown_rules=UNKNOWN),
            "pearnly_core.cc_desktop.wire.unknown_rules": UNKNOWN, **more})
        patcher.start()
        self.addCleanup(patcher.stop)
        return frappe

    def test_cowork_reads_only_the_ledger_of_the_company(self):
        companies = {"CO-M": "operator_mrerp", "CO-E": "", "CO-C": "operator_cloud"}
        service = ns(exists=lambda name: name in companies, get=lambda name: name, operator_refusal=companies.get)
        frappe = self.modules(**{"pearnly_cowork": _package("pearnly_cowork"),
                                 "pearnly_cowork.companies": _package("pearnly_cowork.companies", service=service),
                                 "pearnly_cowork.access": _package("pearnly_cowork.access", scope=ns())})
        frappe.db = ns()
        source = _load("ola_cowork_source", ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py")
        self.assertEqual([source.unavailable(name, "a@x.th") for name in ("CO-M", "CO-C")], ["operator_mrerp", "operator_cloud"])
        self.assertEqual([source.unavailable(name, "a@x.th") for name in ("CO-E", "CO-none", "", None)], [""] * 4)
        self.assertEqual(source.target("CO-M"), "express")  # 开关关着：没有产品会出 MR.ERP 代录载荷

    def test_erp_reads_the_same_ledger_kind_as_the_company_picker(self):
        kinds = {"CO-M": "operator_mrerp", "CO-C": "operator_cloud"}
        service = types.ModuleType("pearnly_erp_portal.masters.cc_service")
        service.operator_refusal = lambda company: kinds.get(company, "")
        isolate = types.ModuleType("pearnly_core.express_operator.isolate")
        limits = _load("ola_limits", CORE / "express_operator/limits.py")
        self.modules(**{"pearnly_core.express_operator.isolate": isolate, "pearnly_core.express_operator.limits": limits,
                        "pearnly_erp_portal": _package("pearnly_erp_portal"),
                        "pearnly_erp_portal.access": _package("pearnly_erp_portal.access", guard=ns()),
                        "pearnly_erp_portal.express": _package("pearnly_erp_portal.express", contracts=ns(), walk_in=ns(),
                                                               push=ns(PURCHASE="P", SALES="S")),
                        "pearnly_erp_portal.masters": _package("pearnly_erp_portal.masters", company=ns(), cc_service=service),
                        "pearnly_erp_portal.masters.company": types.ModuleType("company"),
                        "pearnly_erp_portal.masters.cc_service": service})
        sys.modules["pearnly_core.express_operator"].isolate = isolate
        sys.modules["pearnly_core.express_operator"].limits = limits
        sys.modules["pearnly_core.express_operator"].in_turn = types.ModuleType("in_turn")
        source = _load("ola_erp_operator", ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py")
        self.assertEqual([source.unavailable(name, "a@x.th") for name in ("CO-M", "CO-C")], ["operator_mrerp", "operator_cloud"])
        self.assertEqual([source.unavailable(name, "a@x.th") for name in ("CO-E", "CO-P", "", None)], [""] * 4)

    def test_both_products_answer_and_the_reason_reads_in_four_languages(self):
        for app, path in (("pearnly_cowork", "pearnly_cowork.assistant.operator_source.unavailable"),
                          ("pearnly_erp_portal", "pearnly_erp_portal.express.operator.unavailable")):
            hooks = (ROOT / f"apps/{app}/{app}/hooks.py").read_text(encoding="utf-8")
            self.assertIn(f'"unavailable": "{path}"', hooks)
        rows = [line.split("\t") for line in (CORE / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()]
        for code in CONTRACTS.OPERATOR_REFUSALS:
            [row] = [row for row in rows if row[4:5] == ["guide.reason." + code]]
            self.assertTrue(all(cell.strip() for cell in row[:4]))


class Migration(unittest.TestCase):
    """``push.native.service.withdraw_operator_target``：只撤还没有电脑领走的、代录到这种账本的。"""

    def test_only_waiting_mrerp_operator_records_are_withdrawn(self):
        sys.path.insert(0, str(ROOT / "tests"))
        import test_cowork_delete_everything as native

        host = native.PushWithdraw("test_only_a_queued_push_is_withdrawn_and_the_document_goes_back_to_not_pushed")
        ledger = host._ledger()
        mrerp = json.dumps({"entry_mode": "operator", "operator": {"target": "mrerp"}})
        express = json.dumps({"entry_mode": "operator", "operator": {"batch": {}}})
        direct = json.dumps({"note": "operator"})
        rows = {"P1": ("pending", mrerp), "P2": ("prepared", mrerp), "P3": ("pending", express), "P4": ("pending", direct),
                "P5": ("pending", "not json"), "P6": ("leased", mrerp)}  # P6：读名单之后被电脑领走
        ledger.frappe = mock.MagicMock()
        ledger.frappe.db.sql.return_value = [ns(name=name, payload_json=payload, connection="C1", account_key="D:/" + name) for name, (_status, payload) in rows.items()]
        ledger._current = lambda doctype, name: host._row(name=name, status=rows[name][0], history="H-" + name)
        package = _package("pearnly_core.express_operator", contracts=CONTRACTS)
        with mock.patch.dict(sys.modules, {"pearnly_core": _package("pearnly_core", express_operator=package),
                                           "pearnly_core.express_operator": package,
                                           "pearnly_core.express_operator.contracts": CONTRACTS}):
            self.assertEqual(ledger.withdraw_operator_target("mrerp"), ["H-P1", "H-P2"])
        self.assertEqual(host.saved, [("cancelled", "push.withdrawn")] * 2)
        self.assertEqual(host.cleared, ["P1", "P2"])  # 票回到「没推」，可以直写推送

    def test_only_waiting_operator_records_of_a_cloud_account_set_are_withdrawn(self):
        sys.path.insert(0, str(ROOT / "tests"))
        import test_cowork_delete_everything as native

        host = native.PushWithdraw("test_only_a_queued_push_is_withdrawn_and_the_document_goes_back_to_not_pushed")
        ledger = host._ledger()
        express, direct = json.dumps({"entry_mode": "operator", "operator": {}}), json.dumps({"note": "operator"})
        rows = {"P1": (express, "C1", "Cloud"), "P2": (express, "C1", "local"), "P3": (direct, "C1", "cloud"), "P4": (express, "C2", "cloud")}
        ledger.frappe = mock.MagicMock()
        ledger.frappe.db.sql.return_value = [ns(name=name, payload_json=p, connection=c, account_key=k) for name, (p, c, k) in rows.items()]
        ledger.normalize_express_account_key = lambda key: str(key).lower()
        ledger._current = lambda doctype, name: host._row(name=name, status="pending", history="H-" + name)
        package = _package("pearnly_core.express_operator", contracts=CONTRACTS)
        with mock.patch.dict(sys.modules, {"pearnly_core": _package("pearnly_core", express_operator=package),
                                           "pearnly_core.express_operator": package,
                                           "pearnly_core.express_operator.contracts": CONTRACTS}):
            self.assertEqual(ledger.withdraw_operator_target("express", {("C1", "cloud")}), ["H-P1"])

    def test_the_erp_side_stops_the_document_and_never_turns_it_into_a_direct_write(self):
        code = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py").read_text(encoding="utf-8")
        body = code[code.index("def withdraw_cloud("):code.index("def waiting_targets(")]
        self.assertIn('"ledger_state": contracts.HELD', body)
        self.assertIn('"ledger_reason": STOPPED_REASON', body)
        self.assertIn("found.reason == jobs.LOST", body)
        for app, patch in (("pearnly_erp_portal", "v1_38_no_cloud_operator"), ("pearnly_cowork", "v0_0_33_no_cloud_operator")):
            folder = ROOT / f"apps/{app}/{app}"
            self.assertIn(f"{app}.patches.{patch}", (folder / "patches.txt").read_text(encoding="utf-8").split())
            self.assertIn("if contracts.operable(contracts.LEDGER_CLOUD):\n        return", (folder / f"patches/{patch}.py").read_text(encoding="utf-8"))

    def test_the_patch_is_registered_and_does_both_halves(self):
        app = ROOT / "apps/pearnly_cowork/pearnly_cowork"
        self.assertIn("pearnly_cowork.patches.v0_0_32_no_mrerp_operator", (app / "patches.txt").read_text(encoding="utf-8").split())
        text = (app / "patches/v0_0_32_no_mrerp_operator.py").read_text(encoding="utf-8")
        self.assertIn("tasks.close_refused(native_push.withdraw_operator_target(contracts.TARGET_MRERP))", text)


if __name__ == "__main__":
    unittest.main()
