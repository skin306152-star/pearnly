"""Cowork 交识别时票写进哪（`assistant.operator_source.intake_target` / `intake`）：按真文件加载，账套目录、本对话账套、识别服务换成替身。

用户「只写对话选中的账套」；12-03 实测：引导卡交文件时去向一直用公司建档时的账套（``seed_*``），那本已不在这家当前账套里，
选了本对话账套的票在复核时被判「其他公司的账套」。断言的应有状态：

- 在 CC 对话里、对话选了账套：去向就是对话那本（几处时按 `write_scope.place`）；
- 没有对话账套：这家公司覆盖处理月份、写得进的账套；建档时那本在其中仍用它；不覆盖、写不进的不选；
- 都没有：退回建档时的账套；读账套目录出错也退回，不挡上传；连建档时的账套也没有 → 拒（同原来的提示）；
- `intake` 交识别用的就是这个去向。

    python3 tests/test_cowork_intake_target.py
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
PATH = ROOT / "apps/pearnly_cowork/pearnly_cowork/assistant/operator_source.py"
ns = types.SimpleNamespace

SEED = ("CWEC-1", "c:\\pearnlyexpress\\70exp\\t9manac7")


def book(connection, key, start="2026-01-01", end="2026-12-31", writable=True):
    return {"connection": connection, "key": key, "places": [(connection, key)], "period_start": start,
            "period_end": end, "writable": writable}


class Target(unittest.TestCase):
    def setUp(self):
        self.calls, self.errors = [], []
        self.pin, self.session, self.period, self.sets, self.boom = None, "", "", [], False
        frappe = types.ModuleType("frappe")
        frappe._ = lambda text: text
        frappe.utils = ns(nowdate=lambda: "2026-12-03")
        frappe.log_error = lambda **kw: self.errors.append(kw.get("title"))

        class Refused(Exception):
            pass

        frappe.ValidationError = Refused
        frappe.throw = lambda message, exc=Refused: (_ for _ in ()).throw(exc(message))
        frappe.db = ns(get_value=lambda doctype, name, fields, as_dict=False: ns(
            workspace="W1", seed_connection=SEED[0], seed_account_set=SEED[1]) if name == "CO-1" else (
            ns(workspace="W1", seed_connection="", seed_account_set="") if name == "CO-NONE" else None))
        key_of = lambda value: str(value or "").replace("/", "\\").rstrip("\\").casefold()

        def pinned():
            return self.pin

        def place(pin):
            return tuple((pin.get("places") or [(pin["connection"], pin["key"])])[0])

        def work_sets(company, work_scope="", fill=True):
            if self.boom:
                raise RuntimeError("catalog down")
            return list(self.sets)

        def covering(books, period):
            first = f"{period}-01"
            return [item for item in books if item["period_start"] <= first <= item["period_end"]]

        write_scope = ns(pinned=pinned, place=place, key_of=key_of,
                         conversation_period=lambda: self.period if self.session else "")
        identity = ns(covering=covering)
        service = ns(work_sets=work_sets)
        self.used = None  # 这家选过 / 一直写的那本（`companies.left_over.settled`）；None = 说不出
        left_over = ns(settled=lambda company, period: self.used)
        files = ns(create=lambda workspace, filename, content, key: {"name": "SRC-1"})
        ocr = ns(submit=lambda source, key, connection=None, account_set_key=None, company=None: self.calls.append(
            (source, connection, account_set_key)) or {"accepted": True, "batch": "B1"})
        modules = {
            "frappe": frappe, "frappe.utils": frappe.utils,
            "pearnly_cowork": ns(), "pearnly_cowork.access": ns(scope=ns()), "pearnly_cowork.access.scope": ns(),
            "pearnly_cowork.assistant": ns(write_scope=write_scope), "pearnly_cowork.assistant.write_scope": write_scope,
            "pearnly_cowork.companies": ns(identity=identity, service=service, left_over=left_over),
            "pearnly_cowork.companies.identity": identity, "pearnly_cowork.companies.service": service,
            "pearnly_cowork.files": ns(service=files), "pearnly_cowork.files.service": files,
            "pearnly_cowork.ocr": ns(), "pearnly_cowork.ocr.execution": ns(service=ocr),
            "pearnly_cowork.ocr.execution.service": ocr,
        }
        patcher = mock.patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location("cowork_operator_source_target_under_test", PATH)
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)
        self.Refused = Refused

    def test_the_conversation_account_set_is_where_the_ticket_goes(self):
        self.pin = {"key": "s:\\69exp\\nlttest", "connection": "CWEC-2", "places": [("CWEC-2", "s:\\69exp\\nlttest")]}
        self.sets = [book(*SEED)]
        self.assertEqual(self.m.intake_target("CO-1", *SEED), ("CWEC-2", "s:\\69exp\\nlttest"))

    def test_without_a_conversation_account_set_the_book_covering_the_month_is_used(self):
        # 建档时那本已不在这家当前账套里（12-03 实测的形状）：用覆盖处理月份、写得进的那本
        self.session, self.period = "S1", "2026-12"
        self.sets = [book("CWEC-1", "c:\\old\\2568", "2025-01-01", "2025-12-31"),
                     book("CWEC-1", "c:\\ro", writable=False), book("CWEC-1", "c:\\pearnlyexpress\\70exp\\69manac7")]
        self.assertEqual(self.m.intake_target("CO-1", *SEED), ("CWEC-1", "c:\\pearnlyexpress\\70exp\\69manac7"))

    def test_the_book_the_company_uses_keeps_the_ticket_even_when_only_another_one_is_left(self):
        """D-222（12-31）：这家用的那本此刻不在、只剩建档时那本：票仍记用的那本，不改记剩下的。"""
        self.sets, self.used = [book(*SEED)], ("CWEC-1", "\\\\server\\69exp\\test")
        self.assertEqual(self.m.intake_target("CO-1", *SEED), self.used)

    def test_the_seed_book_is_kept_when_it_still_covers_the_month(self):
        self.sets = [book("CWEC-1", "c:\\newer"), book(*SEED)]
        self.assertEqual(self.m.intake_target("CO-1", *SEED), SEED)

    def test_the_seed_book_is_only_the_last_resort(self):
        self.sets = [book("CWEC-1", "c:\\old", "2025-01-01", "2025-12-31")]
        self.assertEqual(self.m.intake_target("CO-1", *SEED), SEED)
        self.boom = True  # 账套目录读不出：不挡上传，照旧按建档时的账套交、记一条日志
        self.assertEqual(self.m.intake_target("CO-1", *SEED), SEED)
        self.assertEqual(self.errors, ["Cowork intake target fallback"])

    def test_intake_hands_the_ticket_in_with_that_target(self):
        self.pin = {"key": "s:\\69exp\\nlttest", "connection": "CWEC-2"}
        found = self.m.intake("CO-1", "inv.pdf", b"%PDF", "F1")
        self.assertEqual(self.calls, [("SRC-1", "CWEC-2", "s:\\69exp\\nlttest")])
        self.assertTrue(found["accepted"])
        self.pin = None
        with self.assertRaises(self.Refused):
            self.m.intake("CO-NONE", "inv.pdf", b"%PDF", "F2")  # 对话没选、目录里没有、建档时也没有：同原来的提示，不交识别
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
