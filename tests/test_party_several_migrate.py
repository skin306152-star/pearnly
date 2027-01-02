"""同税号几个对方档上线时的旧单（12-14 主会话：旧单不能按旧规则 / 旧码静默写，分不出是不是人选的一律重新问）。

要 Frappe 运行环境（生产候选离线道里跑，不连站点；库读写全用替身）：
- Cowork `push.native.service.withdraw_several`：这份账套还没写的推送记录里，对方是几个档税号的——排队中的转人工（原因同准备时
  要人选对方 ``choice_needed:party``，12-15 主会话：不能看起来像从没推过），正在写的记撤回中；别的税号、别的账套、结果不明的不动。
- Cowork `push.native.service.masters_gate`（领单时）：排队时对方资料没读到的单，读回后一个档照常交、几个档转人工要人选；没读回
  在读 / 离线先不交，读不到转人工（主档那一句）。
- ERP `express.push.remember_picked_party`：网页表单提交时人在栏里选的档，几个档时记成这张票自己的答案；一个档时不记。
- ERP `express.push.requeue_several`：已交进队列还没领走的单，对方几个档时撤掉那件、标回排队中重新准备；正在写的不动。

    env/bin/python tests/test_party_several_migrate.py
"""
import json
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
for path in (ROOT / "apps/pearnly_core", ROOT / "apps/pearnly_cowork", ROOT / "apps/pearnly_erp_portal"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

try:
    import frappe  # noqa: F401
    from pearnly_cowork.push.native import service as native
    from pearnly_erp_portal.express import push as erp_push
except ImportError as error:  # pragma: no cover - 只在 bench 环境里跑
    raise unittest.SkipTest(f"needs the Frappe bench environment: {error}")

from pearnly_core.express_rules.push import choices as C  # noqa: E402

TAX, ONE = "0100000000001", "0100000000002"
CONFIG = {"reported_customers": [{"code": "C-1", "tax_id": TAX}, {"code": "C-2", "tax_id": TAX},
                                 {"code": "C-3", "tax_id": ONE}]}


class Row(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value


def record(name, status, tax, account="SET1", unknown=0):
    payload = {"direction": "sales", "customer": {"code": "C-1", "tax_id": tax}}
    return Row(name=name, status=status, account_key=account, payload_json=json.dumps(payload), result_unknown=unknown)


class CoworkWithdraw(unittest.TestCase):
    def test_unwritten_records_of_several_records_are_withdrawn(self):
        rows = [record("p1", "pending", TAX), record("p2", "leased", TAX), record("p3", "pending", ONE),
                record("p4", "pending", TAX, account="SET2"), record("p5", "prepared", TAX)]
        docs = {row.name: Row(row) for row in rows}
        saved, withdrawn = [], []
        with mock.patch.object(native.frappe, "db", types.SimpleNamespace(sql=mock.Mock(return_value=rows))), \
                mock.patch.object(native, "_current", side_effect=lambda _doctype, name: docs[name]), \
                mock.patch.object(native, "_save_record",
                                  side_effect=lambda row, _at, select_history=False: saved.append((row.name, select_history))), \
                mock.patch.object(native, "_newest_of_history", return_value=True), \
                mock.patch.object(native, "project", side_effect=lambda row: dict(row)), \
                mock.patch.object(native.push_state, "withdrawn", side_effect=lambda row: withdrawn.append(row.name)):
            self.assertEqual(native.withdraw_several("CONN", "SET1", CONFIG), 3)
        # 已准备没确认的也转（它不抄到票上，再提交算出同一个请求键会把带旧对方的这条拿回来，12-15 两段式演练）
        self.assertEqual((docs["p5"].status, docs["p5"].reason), ("manual", native.CHOICE_PARTY))
        # 排队中的转人工、原因同准备时要人选对方（票上显示要人选，不清回「没推」）
        self.assertEqual((docs["p1"].status, docs["p1"].reason), ("manual", native.CHOICE_PARTY))
        self.assertEqual((docs["p2"].status, docs["p2"].withdraw_requested), ("leased", 1))
        self.assertEqual(docs["p3"].status, "pending")
        self.assertEqual(docs["p4"].status, "pending")
        # 已准备的那条换成票上的当前记录（原来不抄到票上，再提交还是同一个请求键）；排队中的照常抄
        self.assertEqual((sorted(saved), withdrawn), ([("p1", False), ("p2", False), ("p5", True)], []))

    def gate(self, facts, masters=None, target=None):
        row = Row(name="p1", status="pending", connection="CONN", actor="u@x")
        target = target if target is not None else {native.PARTY_UNREAD: [{"direction": "sales", "tax": TAX}]}
        context = types.SimpleNamespace(account="set1")
        ensure = mock.Mock(return_value=masters or {})
        with mock.patch.object(native.account_pool, "facts", return_value=facts), \
                mock.patch.object(native.connections, "ensure_account_masters", ensure), \
                mock.patch.object(native, "_save_record"), mock.patch.object(native, "project", side_effect=dict):
            return native.masters_gate(row, target, context), row, ensure

    def test_the_lease_gate_leaves_ordinary_records_alone(self):
        self.assertIsNone(self.gate({}, target={})[0])

    def test_the_lease_gate_hands_out_a_single_record_and_asks_for_several(self):
        one = {"reported_customers": CONFIG["reported_customers"][2:], "reported_suppliers": []}
        self.assertIsNone(self.gate(one)[0])                                        # 读回了、这个税号没有 / 一个档：照常交
        got, row, ensure = self.gate({**CONFIG, "reported_suppliers": []})
        self.assertEqual((got["leased"], row.status, row.reason), (False, "manual", native.CHOICE_PARTY))
        ensure.assert_not_called()                                                  # 读回了就不再请读

    def test_the_lease_gate_waits_while_reading_or_offline_and_stops_when_it_cannot_read(self):
        for state in ("reading", "offline"):
            got, row, ensure = self.gate({"reported_accounts": [{"code": "A"}]}, {"state": "ready", "party_state": state})
            self.assertEqual((got["reason"], row.status), ("waiting_masters", "pending"))   # 记录照旧排队
            ensure.assert_called_once_with("CONN", "set1", actor="u@x")
        for state, reason in (("failed", "cowork.masters.failed"), ("update_needed", "cowork.masters.update_needed"),
                              ("unavailable", "cowork.masters.unavailable")):
            got, row, _ensure = self.gate({}, {"state": state})
            self.assertEqual((got["leased"], row.status, row.reason), (False, "manual", reason))

    def test_a_prepared_record_is_selected_only_when_the_ticket_has_nothing_newer(self):
        row = Row(name="P", history="H", created_at=2)
        for current, created, expected in ((None, None, True), ("P", None, True), ("R0", 1, True), ("N", 3, False)):
            values = {("Cowork OCR History", "last_push_record"): current, (native.RECORD, "created_at"): created}
            with mock.patch.object(native.frappe, "db", types.SimpleNamespace(
                    get_value=lambda doctype, _name, field, **_kw: values[(doctype, field)])):
                self.assertEqual(native._newest_of_history(row), expected, current)

    def test_the_lease_gate_isolates_an_account_set_that_no_longer_holds(self):
        row = Row(name="p1", status="pending", connection="CONN", actor="u@x")
        target = {native.PARTY_UNREAD: [{"direction": "sales", "tax": TAX}]}
        with mock.patch.object(native.account_pool, "facts", return_value={}), \
                mock.patch.object(native.connections, "ensure_account_masters",
                                  side_effect=native.frappe.ValidationError("connection.config_invalid")), \
                mock.patch.object(native, "_", side_effect=lambda text: text):   # 不连站点：不翻译
            with self.assertRaises(native.DispatchRejected):
                native.masters_gate(row, target, types.SimpleNamespace(account="set1"))

    def test_nothing_without_several_records(self):
        db = types.SimpleNamespace(sql=mock.Mock())
        with mock.patch.object(native.frappe, "db", db):
            self.assertEqual(native.withdraw_several("CONN", "SET1", {"reported_customers": CONFIG["reported_customers"][2:]}), 0)
        db.sql.assert_not_called()


PURCHASE_CONFIG = {"reported_suppliers": [{"code": "S-1", "tax_id": TAX}, {"code": "S-2", "tax_id": TAX},
                                          {"code": "S-3", "tax_id": ONE}],
                   "reported_customers": [{"code": "C-1", "tax_id": TAX}]}


def purchase_record(name, status, tax, account="SET1"):
    payload = {"direction": "purchase", "supplier": {"code": "S-1", "tax_id": tax}}
    return Row(name=name, status=status, account_key=account, payload_json=json.dumps(payload), result_unknown=0)


class CoworkWithdrawPurchase(unittest.TestCase):
    """采购方向（12-15 主会话）：供应商同税号几个档时，迁移撤回与领单把关同销售一样；客户只有一档的销售单不动。"""

    def test_unwritten_purchase_records_of_several_suppliers_are_withdrawn(self):
        rows = [purchase_record("q1", "pending", TAX), purchase_record("q2", "prepared", TAX),
                purchase_record("q3", "leased", TAX), purchase_record("q4", "pending", ONE), record("s1", "pending", TAX)]
        docs = {row.name: Row(row) for row in rows}
        with mock.patch.object(native.frappe, "db", types.SimpleNamespace(sql=mock.Mock(return_value=rows))), \
                mock.patch.object(native, "_current", side_effect=lambda _doctype, name: docs[name]), \
                mock.patch.object(native, "_save_record"), mock.patch.object(native, "_newest_of_history", return_value=True), \
                mock.patch.object(native, "project", side_effect=lambda row: dict(row)), \
                mock.patch.object(native.push_state, "withdrawn"):
            self.assertEqual(native.withdraw_several("CONN", "SET1", PURCHASE_CONFIG), 3)
        self.assertEqual((docs["q1"].status, docs["q1"].reason), ("manual", native.CHOICE_PARTY))
        self.assertEqual((docs["q2"].status, docs["q2"].reason), ("manual", native.CHOICE_PARTY))
        self.assertEqual((docs["q3"].status, docs["q3"].withdraw_requested), ("leased", 1))
        self.assertEqual(docs["q4"].status, "pending")   # 供应商只有一档
        self.assertEqual(docs["s1"].status, "pending")   # 客户只有一档的销售单

    def test_the_lease_gate_asks_for_several_suppliers(self):
        row = Row(name="q1", status="pending", connection="CONN", actor="u@x")
        target = {native.PARTY_UNREAD: [{"direction": "purchase", "tax": TAX}]}
        with mock.patch.object(native.account_pool, "facts", return_value=PURCHASE_CONFIG), \
                mock.patch.object(native.connections, "ensure_account_masters"), \
                mock.patch.object(native, "_save_record"), mock.patch.object(native, "project", side_effect=dict):
            got = native.masters_gate(row, target, types.SimpleNamespace(account="set1"))
        self.assertEqual((got["leased"], row.status, row.reason), (False, "manual", native.CHOICE_PARTY))
        one = {"reported_suppliers": PURCHASE_CONFIG["reported_suppliers"][2:], "reported_customers": []}
        row = Row(name="q2", status="pending", connection="CONN", actor="u@x")
        with mock.patch.object(native.account_pool, "facts", return_value=one), \
                mock.patch.object(native.connections, "ensure_account_masters"), \
                mock.patch.object(native, "_save_record"), mock.patch.object(native, "project", side_effect=dict):
            self.assertIsNone(native.masters_gate(row, {native.PARTY_UNREAD: [{"direction": "purchase", "tax": ONE}]},
                                                  types.SimpleNamespace(account="set1")))


def erp_document(code, tax=TAX, direction="sales"):
    return {"direction": direction, "number": "INV-1", "ref": "R@1", "date": "2026-12-14", "currency": "THB",
            "company": {"tax_id": "0100000000009", "branch": "00000"},
            "party": {"code": code, "name": "Sample Mart", "tax_id": tax, "branch": "00000"},
            "paid": False, "has_vat": False, "subtotal": "100.00", "vat": "0.00", "total": "100.00",
            "items": [{"name": "x", "code": "", "unit": "", "qty": "1", "price": "100", "amount": "100.00", "loccod": "",
                       "stock": False}]}


class ErpPickedAndRequeued(unittest.TestCase):
    def patched(self, several, doc, job_status="queued", doctype=None, reason=""):
        values = {("company",): "CO"}
        doctype = doctype or erp_push.SALES

        def get_value(asked, name, fields=None, *args, **kwargs):
            if asked == doctype and fields == "company":
                return "CO"
            if asked == doctype:
                return Row(company="CO", ledger_job="JOB-1")
            if fields == ["status", "reason"]:  # 写账件：撤不撤看状态与原因（结果不明的不换，12-23）
                return Row(status=job_status, reason=reason)
            return values.get((fields,))

        return [mock.patch.object(erp_push.frappe, "db", types.SimpleNamespace(get_value=mock.Mock(side_effect=get_value))),
                mock.patch.object(erp_push, "enabled", return_value=True),
                mock.patch.object(erp_push, "document", return_value=doc),
                mock.patch.object(erp_push.book_match, "answer_book", return_value=("K1", True)),   # 这张单写进的那本（12-30）
                mock.patch("pearnly_erp_portal.masters.selection.several_by_tax", return_value=several)]

    def test_purchase_side_remembers_the_picked_supplier_and_requeues_a_job_of_several_suppliers(self):
        """采购方向（12-15 主会话）：采购单的供应商栏选的档记成这张票的答案；已排队的多档采购单撤任务重排；问的是供应商。"""
        doc = erp_document("S-1", direction="purchase")
        with mock.patch.object(erp_push.choices, "remember") as remember, \
                mock.patch("pearnly_erp_portal.masters.selection.several_by_tax", return_value=True) as several:
            patches = self.patched(True, doc, doctype=erp_push.PURCHASE)[:-1]
            self.assertTrue(self.run_with(patches, lambda: erp_push.remember_picked_party(erp_push.PURCHASE, "P1")))
            fields = erp_push.contracts.pages(erp_push.contracts.checked(doc))[0]["fields"]
            remember.assert_called_once_with("CO", "party", C.party_document_subject(fields, "purchase"), "S-1", "Sample Mart", book="K1")
            self.assertEqual(several.call_args.args[:2], ("supplier", TAX))
        with mock.patch.object(erp_push.jobs, "cancel") as cancel, mock.patch.object(erp_push, "_set") as set_state:
            self.assertTrue(self.run_with(self.patched(True, doc, doctype=erp_push.PURCHASE),
                                          lambda: erp_push.requeue_several(erp_push.PURCHASE, "P1")))
            cancel.assert_called_once_with("JOB-1", "replaced")
            set_state.assert_called_once_with(erp_push.PURCHASE, "P1", {"ledger_state": erp_push.contracts.QUEUED,
                                                                        "ledger_job": None, "ledger_reason": ""})

    def run_with(self, patches, fn):
        for patch in patches:
            patch.start()
        try:
            return fn()
        finally:
            for patch in reversed(patches):
                patch.stop()

    def test_the_party_picked_in_the_form_is_remembered_for_this_document_only_when_several(self):
        doc = erp_document("C-1")
        with mock.patch.object(erp_push.choices, "remember") as remember:
            self.assertTrue(self.run_with(self.patched(True, doc), lambda: erp_push.remember_picked_party(erp_push.SALES, "S1")))
            fields = erp_push.contracts.pages(erp_push.contracts.checked(doc))[0]["fields"]
            remember.assert_called_once_with("CO", "party", C.party_document_subject(fields, "sales"), "C-1", "Sample Mart", book="K1")
        # 只有一个档：这一家以前答过别的、或票面税号与选的档不同，存下的单看不出是人选的，也记下（12-27 D-139 / D-140）
        other = {**doc, "party": {**doc["party"], "code_tax": "0105558000001"}}
        for answered, face, wanted in ((C.NEW, doc, True), ("C-9", doc, True), ("C-1", doc, False), ("", other, True), ("", doc, False)):
            with mock.patch.object(erp_push.choices, "remember") as remember, \
                    mock.patch.object(erp_push.choices, "chosen", return_value=answered):
                self.assertEqual(self.run_with(self.patched(False, face), lambda: erp_push.remember_picked_party(erp_push.SALES, "S1")), wanted,
                                 (answered, wanted))
                self.assertEqual(remember.call_count, int(wanted))
        with mock.patch.object(erp_push.choices, "remember") as remember, mock.patch.object(erp_push.choices, "chosen", return_value=""):
            self.assertFalse(self.run_with(self.patched(False, doc), lambda: erp_push.remember_picked_party(erp_push.SALES, "S1")))
            remember.assert_not_called()

    def test_a_document_submitted_before_keeps_the_party_it_carries(self):
        """上线迁移（D-139 / D-140）：还没写成的旧单补记用挂着的那个；几个同税号档的、答过的、接过 MR.ERP 的公司不补。"""
        doc = erp_document("C-1")
        own = C.party_document_subject(erp_push.contracts.pages(erp_push.contracts.checked(doc))[0]["fields"], "sales")
        for several, answered, linked, wanted in ((False, "", None, True), (True, "", None, False), (False, "C-1", None, False), (False, "", "CONN", False)):
            patches = self.patched(several, doc)
            real = patches[0].new.get_value.side_effect
            patches[0].new.get_value.side_effect = lambda asked, name, fields=None, *args, **kwargs: \
                linked if fields == "mrerp_connection" else real(asked, name, fields, *args, **kwargs)  # noqa: B023
            chosen = lambda _company, _kind, subject, _book: answered if subject == own else C.NEW  # noqa: B023,E731
            with mock.patch.object(erp_push.choices, "remember") as remember, mock.patch.object(erp_push.choices, "chosen", chosen):
                self.assertEqual(self.run_with(patches, lambda: erp_push.keep_attached_party(erp_push.SALES, "S1")), wanted, (several, answered, linked))
                self.assertEqual([call.args[2:4] for call in remember.call_args_list], [(own, "C-1")] if wanted else [])

    def test_a_queued_job_of_several_records_is_cancelled_and_prepared_again(self):
        with mock.patch.object(erp_push.jobs, "cancel") as cancel, mock.patch.object(erp_push, "_set") as set_state:
            self.assertTrue(self.run_with(self.patched(True, erp_document("C-1")),
                                          lambda: erp_push.requeue_several(erp_push.SALES, "S1")))
            cancel.assert_called_once_with("JOB-1", "replaced")
            set_state.assert_called_once_with(erp_push.SALES, "S1", {"ledger_state": erp_push.contracts.QUEUED,
                                                                     "ledger_job": None, "ledger_reason": ""})
        with mock.patch.object(erp_push.jobs, "cancel") as cancel:
            self.assertFalse(self.run_with(self.patched(True, erp_document("C-1"), job_status="leased"),
                                           lambda: erp_push.requeue_several(erp_push.SALES, "S1")))
            self.assertFalse(self.run_with(self.patched(False, erp_document("C-1")),
                                           lambda: erp_push.requeue_several(erp_push.SALES, "S1")))
            for status in ("queued", "manual"):  # 结果不明：可能已写进 Express，换一件就是第二张
                self.assertFalse(self.run_with(self.patched(True, erp_document("C-1"), job_status=status, reason=erp_push.jobs.LOST),
                                               lambda: erp_push.requeue_several(erp_push.SALES, "S1")))
            cancel.assert_not_called()


if __name__ == "__main__":
    unittest.main()
