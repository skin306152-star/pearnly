"""代录 × MR.ERP 账本此刻有没有电脑承接（两个产品的 ``unavailable`` 钩子，12-22）：按电脑心跳报的能力判，不写死。

- Cowork：账本是 MR.ERP 的公司，本人有电脑报过 ``mrerp`` 才承接；旧版不报、别人的电脑、全平台开关关着都不承接；Express 公司不受影响；
  交单时没选电脑的用那台会录的（MR.ERP 只派给选定的电脑）。
- ERP：代录现在只写 Express（``target`` 没接 MR.ERP），有电脑报也不承接；接上以后按同一判据自己开。

    python3 tests/test_operator_ledger_available.py
"""
import importlib.util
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


CONTRACTS = _load("ola_contracts", CORE / "express_operator/contracts.py")
ROUTE = _load("ola_route", CORE / "cc_desktop/wire/route_contracts.py")


def _package(name, **attrs):
    module = types.ModuleType(name)
    module.__path__ = []
    module.__dict__.update(attrs)
    return module


class Base(unittest.TestCase):
    def modules(self, **more):
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.session = ns(user="a@x.th")
        frappe.PermissionError, frappe.DoesNotExistError = PermissionError, LookupError
        self.frappe = frappe
        operator = _package("pearnly_core.express_operator", contracts=CONTRACTS)
        wire = _package("pearnly_core.cc_desktop.wire", route_contracts=ROUTE)
        found = {"frappe": frappe, "pearnly_core": _package("pearnly_core"), "pearnly_core.express_operator": operator,
                 "pearnly_core.express_operator.contracts": CONTRACTS,
                 "pearnly_core.cc_desktop": _package("pearnly_core.cc_desktop"),
                 "pearnly_core.cc_desktop.wire": wire, "pearnly_core.cc_desktop.wire.route_contracts": ROUTE, **more}
        patcher = mock.patch.dict(sys.modules, found)
        patcher.start()
        self.addCleanup(patcher.stop)


class Cowork(Base):
    def setUp(self):
        devices = types.ModuleType("pearnly_cowork.companion.devices")
        devices.DOCTYPE = "Cowork CC Desktop Device"
        devices.signed_in = lambda stored, latest="": frozenset(filter(None, [*(stored or []), latest]))
        credentials = types.ModuleType("pearnly_cowork.companion.credentials")
        credentials.DOCTYPE = "Cowork Express Agent Credential"
        destinations = types.ModuleType("pearnly_cowork.folder_intake.destinations")
        identity = types.ModuleType("pearnly_core.express_rules.targets.identity")
        identity.normalize_express_account_key = lambda key: key
        self.modules(**{"pearnly_cowork": _package("pearnly_cowork"),
                        "pearnly_cowork.access": _package("pearnly_cowork.access", scope=ns()),
                        "pearnly_cowork.companion": _package("pearnly_cowork.companion", devices=devices, credentials=credentials,
                                                             queue_heads=ns()),
                        "pearnly_cowork.connections": _package("pearnly_cowork.connections", access=ns(), pool=ns()),
                        "pearnly_core.express_rules": _package("pearnly_core.express_rules"),
                        "pearnly_core.express_rules.targets": _package("pearnly_core.express_rules.targets"),
                        "pearnly_core.express_rules.targets.identity": identity,
                        "pearnly_cowork.folder_intake": _package("pearnly_cowork.folder_intake", destinations=destinations),
                        "pearnly_cowork.folder_intake.destinations": destinations,
                        "pearnly_cowork.companion.devices": devices, "pearnly_cowork.companion.credentials": credentials})
        companies = {"CO-M": {"adapter": "mrerp", "workspace": "W1"}, "CO-E": {"adapter": "express", "workspace": "W1"}}
        self.rows, self.asked = [], []
        self.frappe.db = ns(get_value=lambda doctype, name, field: (companies.get(name) or {}).get(field),
                            sql=lambda query, values, as_dict=False: self.asked.append((query, values)) or list(self.rows))
        pool = _load("pearnly_cowork.companion.ola_pool", ROOT / "apps/pearnly_cowork/pearnly_cowork/companion/pool.py")
        destinations.operating_computers = pool.operating  # 只转一手（`folder_intake.destinations.operating_computers`）
        self.source = _load("ola_cowork_source", ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py")

    def device(self, name, targets, users=("a@x.th",)):
        return ns(name=name, operator_targets=targets, signed_in_users=list(users), signed_in_user="")

    def state(self, *rows, company="CO-M"):
        self.rows = list(rows)
        return self.source.unavailable(company, "a@x.th")

    def test_it_opens_only_when_a_computer_of_this_person_reports_it(self):
        refused = CONTRACTS.OPERATOR_MRERP
        self.assertEqual(self.state(), refused)                                             # 一台都没有
        self.assertEqual(self.state(self.device("PC-1", "express")), refused)               # 报了，但只会 Express
        self.assertEqual(self.state(self.device("PC-1", "")), refused)                      # 旧版不报
        self.assertEqual(self.state(self.device("PC-1", "express,mrerp", ["b@x.th"])), refused)  # 别人的电脑
        self.assertEqual(self.state(self.device("PC-1", "express,mrerp")), "")              # 报上来了：自己就开
        self.assertEqual(self.asked[-1][1], ("W1",))
        with mock.patch.object(CONTRACTS, "MRERP_OPERATOR_ENABLED", False):
            self.assertEqual(self.state(self.device("PC-1", "express,mrerp")), refused)
        self.asked.clear()
        self.assertEqual(self.state(company="CO-E"), "")                                    # Express 公司不问电脑
        self.assertEqual(self.asked, [])

    def test_the_hand_in_picks_the_computer_that_can_enter_it(self):
        pushed = []
        tools = types.ModuleType("pearnly_cowork.assistant.tools")
        tools._push_one = lambda name, **kwargs: pushed.append((name, kwargs["route_device"])) or {"status": "pending"}
        isolate = types.ModuleType("pearnly_core.express_operator.isolate")
        isolate.one = lambda name, function, where: function()
        sys.modules["pearnly_core.express_operator"].isolate = isolate
        sys.modules.update({"pearnly_core.express_operator.isolate": isolate,
                            "pearnly_cowork.assistant": _package("pearnly_cowork.assistant", tools=tools, precheck_source=ns()),
                            "pearnly_cowork.assistant.tools": tools,
                            "pearnly_cowork.companies": _package("pearnly_cowork.companies", rules=ns(groups=lambda company: {}))})
        self.rows = [self.device("PC-9", "express"), self.device("PC-2", "express,mrerp"), self.device("PC-1", "mrerp")]
        with mock.patch.multiple(self.source, _release_kick=lambda ids: None, written_twin=lambda name: {},
                                 _settle=lambda name, memory, write=True: ""):
            self.source.submit("CO-M", ["H1"], {"id": "b"}, "")
            self.source.submit("CO-M", ["H2"], {"id": "b"}, "PC-1")   # 选了的照选的
            self.source.submit("CO-E", ["H3"], {"id": "b"}, "")       # Express 照旧不指定
        self.assertEqual(pushed, [("H1", "PC-2"), ("H2", "PC-1"), ("H3", "")])


class Erp(Base):
    def test_it_waits_for_both_the_product_and_a_computer(self):
        push = ns(PURCHASE="P", SALES="S")
        peers = {"PC-1": ROUTE.Peer(users=frozenset({"a@x.th"}), targets=frozenset({"express", "mrerp"}))}
        devices = types.ModuleType("pearnly_core.cc_desktop.devices")
        devices.peers = lambda: peers
        mrerp_push = types.ModuleType("pearnly_erp_portal.mrerp.push")
        mrerp_push.handles = lambda company: company == "CO-M"
        self.modules(**{"pearnly_core.express_operator.isolate": types.ModuleType("isolate"),
                        "pearnly_core.cc_desktop.devices": devices,
                        "pearnly_erp_portal": _package("pearnly_erp_portal"),
                        "pearnly_erp_portal.access": _package("pearnly_erp_portal.access", guard=ns()),
                        "pearnly_erp_portal.express": _package("pearnly_erp_portal.express", contracts=ns(), push=push),
                        "pearnly_erp_portal.masters": _package("pearnly_erp_portal.masters", company=ns()),
                        "pearnly_erp_portal.masters.company": types.ModuleType("company"),
                        "pearnly_erp_portal.mrerp": _package("pearnly_erp_portal.mrerp", push=mrerp_push),
                        "pearnly_erp_portal.mrerp.push": mrerp_push})
        sys.modules["pearnly_core.express_operator"].isolate = sys.modules["pearnly_core.express_operator.isolate"]
        sys.modules["pearnly_core.cc_desktop"].devices, sys.modules["pearnly_core.cc_desktop"].jobs = devices, ns()
        source = _load("ola_erp_operator", ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py")
        refused = CONTRACTS.OPERATOR_MRERP
        self.assertEqual(source.unavailable("CO-E", "a@x.th"), "")
        self.assertEqual(source.unavailable("CO-M", "a@x.th"), refused)  # 有电脑报也不行：ERP 代录还没接 MR.ERP
        with mock.patch.object(source, "target", lambda company: "mrerp"):
            self.assertEqual(source.unavailable("CO-M", "a@x.th"), "")
            self.assertEqual(source.unavailable("CO-M", "b@x.th"), refused)
            peers["PC-1"] = peers["PC-1"]._replace(targets=None)
            self.assertEqual(source.unavailable("CO-M", "a@x.th"), refused)


class Declared(unittest.TestCase):
    def test_both_products_answer_and_the_reason_reads_in_four_languages(self):
        for app, path in (("pearnly_cowork", "pearnly_cowork.assistant.operator_source.unavailable"),
                          ("pearnly_erp_portal", "pearnly_erp_portal.express.operator.unavailable")):
            hooks = (ROOT / f"apps/{app}/{app}/hooks.py").read_text(encoding="utf-8")
            self.assertIn(f'"unavailable": "{path}"', hooks)
        rows = [line.split("\t") for line in (CORE / "i18n/messages.tsv").read_text(encoding="utf-8").splitlines()]
        [row] = [row for row in rows if row[4:5] == ["guide.reason." + CONTRACTS.OPERATOR_MRERP]]
        self.assertTrue(all(cell.strip() for cell in row[:4]))


if __name__ == "__main__":
    unittest.main()
