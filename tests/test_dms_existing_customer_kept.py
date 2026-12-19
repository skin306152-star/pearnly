"""Zero-I/O regressions: saving a "new" customer that DMS already holds (12-19 ris).

A customer created elsewhere in DMS during the day was not in the local snapshot, so the first
card said "new customer". Saving found him in DMS, the reply was a sentence plus a "same data"
card, and every later dedup (the edit page, a re-sent photo) still said "new customer": the
operator went round three times.

Now (user 12-19): when the live check finds him and nothing differs, one sentence and the flow goes
on as if "use existing data" was tapped; differences keep the sentence and the difference card.
The customer read at that moment is also written into the local snapshot, so the next dedup finds
him. Nothing logs in, posts to DMS, sends LINE or touches a Site.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import runpy
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_dms"))

_reconcile = runpy.run_path(str(ROOT / "tests/test_dms_customer_reconcile.py"))
identity = runpy.run_path(str(ROOT / "scripts/test-dms-customer-identity.py"))
DmsClient, Transport, record = (identity[key] for key in ("DmsClient", "Transport", "record"))
FIELDS, PID = identity["FIELDS"], identity["PID"]
EP, USER = _reconcile["EP"], _reconcile["USER"]


class SaveFindsExisting(unittest.TestCase):
    """`intake.service.push_idcard_fields` over the real DMS client and ledger marker."""

    snapshot = _reconcile["Reconcile"].snapshot
    session = _reconcile["Reconcile"].session

    def setUp(self):
        _reconcile["Reconcile"].setUp(self)

    def create(self):
        self.transport.calls.clear()
        return self.service.push_idcard_fields(EP, fields=dict(FIELDS), mode="create", customer_id=None,
                                               request_id="line:first", actor=USER)

    def test_the_customer_found_at_save_is_written_into_the_local_snapshot(self):
        out = self.create()
        self.assertEqual(out["error_code"], "ERR_DMS_CUSTOMER_EXISTS")
        self.assertEqual(out["response_body"]["customer_conflict"]["customer_id"], "own")
        self.assertEqual(self.cached, ["own"])
        self.assertEqual(self.transport.writes(), [], "found before sending: nothing is written to DMS")

    def test_a_failed_snapshot_write_does_not_change_the_result(self):
        writeback = sys.modules["pearnly_dms.adapter.snapshot_writeback"]
        with patch.object(writeback, "customer", return_value=False):
            out = self.create()
        self.assertEqual(out["error_code"], "ERR_DMS_CUSTOMER_EXISTS")

    def test_no_customer_in_dms_writes_nothing_back_before_the_create(self):
        self.transport = Transport({})
        self.client = DmsClient(self.transport, "https://identity.invalid/dms/")
        out = self.create()
        self.assertTrue(out["success"], out)
        self.assertEqual(self.cached, [out["customer_id"]], "only the normal write-through after success")


class Reopen(unittest.TestCase):
    """`intake.review.reopen` after a create found the customer already in DMS."""

    def setUp(self):
        guard = patch.dict(sys.modules)
        guard.start()
        self.addCleanup(guard.stop)
        for name in list(sys.modules):
            if name == "frappe" or name.startswith(("frappe.", "pearnly_core", "pearnly_dms")):
                del sys.modules[name]
        self.sessions = {}
        self.texts, self.cards_sent, self.saved = [], [], []
        self.stub("frappe", _=lambda text: text)
        self.stub("pearnly_core", __path__=[])
        self.stub("pearnly_core.line_session",
                  get_session=lambda uid: self.sessions.get(uid),
                  replace_session_snapshot=lambda uid, cur, state, payload: (
                      self.sessions.__setitem__(uid, {"state": state, "payload": payload}) or True))
        self.stub("pearnly_dms.i18n", t=lambda key, lang=None, **kw: key, line_lang=lambda: "th")
        self.stub("pearnly_dms.line.out",
                  push_or_reply_text=lambda uid, text, token="": self.texts.append(text),
                  send=lambda uid, card: self.cards_sent.append(card))
        self.stub("pearnly_dms.line.identity", matches=lambda *a: True)
        self.stub("pearnly_dms.line.errors", friendly=lambda code, lang=None: code)
        self.stub("pearnly_dms.ocr.ocr_service", resolve_dms_endpoint=lambda *a: {"name": EP})
        self.stub("pearnly_dms.menu.menu_flow", MODE_CUSTOMER="customer",
                  after_customer_saved=lambda *a, **kw: self.saved.append(kw))
        self.review = importlib.import_module("pearnly_dms.intake.review")
        for name, value in (("master_snapshot", lambda customer: (dict(customer), {"name": customer.get("name")})),
                            ("has_admin_creds", lambda endpoint: True),
                            ("display_diffs", lambda diffs, geo: diffs)):
            patcher = patch.object(self.review.draft, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for target, name, value in ((self.review, "diff_card", lambda *a, **kw: {"card": "diff"}),
                                    (self.review.cards, "same_customer_card", lambda *a, **kw: {"card": "same"})):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def stub(self, name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        sys.modules[name] = module
        return module

    def reopen(self, mode, desired, code="ERR_DMS_CUSTOMER_EXISTS"):
        current = {"people_id": PID, "name": "สมชาย ใจดี", "phone": "0800000001"}
        payload = {"mode": mode, "endpoint_id": EP, "draft": dict(desired), "nonce": None}
        self.sessions["L"] = {"state": "reviewing", "payload": payload}
        result = {"error_code": code, "response_body": {"customer_conflict": {
            "customer_id": "16223", "current": current, "desired": desired, "conflicts": []}}}
        return self.review.reopen({"user_id": USER}, "L", payload, result, reply_token="T")

    def test_same_data_in_booking_mode_is_one_sentence_then_the_booking_questions(self):
        self.assertTrue(self.reopen("booking", {"people_id": PID, "name": "สมชาย ใจดี", "phone": "080-000-0001"}))
        self.assertEqual(self.cards_sent, [], "no card")
        self.assertEqual(self.texts, ["dms.card.TXT_EXISTS_KEEP"])
        [kept] = self.saved
        self.assertEqual((kept["customer_id"], kept["same_data"], kept["mode"]), ("16223", True, "booking"))
        self.assertEqual(kept["draft"]["phone"], "0800000001", "the DMS master goes on, not the scanned value")
        self.assertEqual(self.sessions["L"]["payload"]["customer_id"], "16223")

    def test_same_data_in_customer_only_mode_is_a_single_closing_sentence(self):
        self.assertTrue(self.reopen("customer", {"people_id": PID, "name": "สมชาย ใจดี"}))
        self.assertEqual((self.cards_sent, self.texts), ([], []))
        [kept] = self.saved
        self.assertEqual((kept["done_text"], kept["same_data"]), ("dms.card.TXT_EXISTS_DONE", True))

    def test_a_difference_keeps_the_sentence_and_the_difference_card(self):
        self.assertTrue(self.reopen("booking", {"people_id": PID, "name": "สมชาย ใจดี", "phone": "0899999999"}))
        self.assertEqual(self.texts, ["ERR_DMS_CUSTOMER_EXISTS"])
        self.assertEqual(self.cards_sent, [{"card": "diff"}])
        self.assertEqual(self.saved, [])

    def test_a_customer_changed_while_editing_still_gets_the_card(self):
        self.assertTrue(self.reopen("booking", {"people_id": PID, "name": "สมชาย ใจดี"},
                                    code="ERR_DMS_CUSTOMER_CHANGED"))
        self.assertEqual(self.saved, [])
        self.assertEqual(len(self.cards_sent), 1)


if __name__ == "__main__":
    unittest.main()
