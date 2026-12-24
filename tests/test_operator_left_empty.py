"""代录中途断了、在 Express 里留下空单头，补问卡给【作废】（D-19，``express_operator.left_empty``）：不连库的检查。

- 只有回执带「空单」记号、Express 没留着等人时才问；旧版 CC 桌面版的回执没有这个记号，卡片、载荷都和原来一样；
- 只在写入中停下的补问卡上问，开始前那张与写入计划再交单都不问；
- 点了【作废】随重交带进载荷，单号、批次、电脑以站点存下的回执为准，只派给留下它的那台；没到那台电脑上之前记在任务行上，再交都带着。
"""
import json
import unittest
from unittest import mock

import test_erp_operator_dialog_choice as base  # noqa: E402  代录写账件的替身（同时装好 frappe 替身）

from pearnly_core.express_operator import contracts, left_empty, products  # noqa: E402
from pearnly_core.express_rules.push import common  # noqa: E402

fake, frappe = base.fake, base.frappe
MISSING = ["total", "lines", "journal", "vat"]


def receipt(**extra):
    partial = {"docnum": "RR0000045", "missing": MISSING, "empty": True, **extra.pop("partial", {})}
    return {"operator": {"batch": "b1", "doc": "P:PI-1", "reason": "partial_saved", "partial": partial, **extra}, "stage": "manual"}


def left(**extra):
    return {"P:PI-1": {"docnum": "RR0000045", "batch": "b1", "computer": "PC-1", **extra}}


def picked(value="void", number="RR0000045"):
    return {"kind": left_empty.KIND, "subject": number, "value": value, "label": number}


class Receipt(unittest.TestCase):
    def test_only_a_receipt_that_says_empty_and_holds_nothing_counts(self):
        self.assertEqual(left_empty.of_receipt(receipt()), {"docnum": "RR0000045", "batch": "b1"})
        for meta in (receipt(partial={"empty": False}), receipt(partial={"empty": "true"}), receipt(partial={"empty": 1}),
                     receipt(held={"computer": "PC", "account_set": "TEST"}), receipt(batch=""), receipt(partial={"docnum": " "}),
                     {}, None, {"operator": None}):
            self.assertEqual(left_empty.of_receipt(meta), {}, meta)

    def test_the_receipt_of_an_older_desktop_is_cleaned_exactly_as_before(self):
        old = receipt()["operator"]["partial"]
        old.pop("empty")
        self.assertEqual(common.clean_operator_meta({"partial": old}), {"partial": {"docnum": "RR0000045", "missing": MISSING}})
        self.assertEqual(common.clean_operator_meta({"batch": "b1", "doc": "P:PI-1"}), {})   # 没有别的就不留

    def test_what_cowork_keeps_of_the_receipt_still_says_whose_it_is(self):
        """Cowork 只存净化后的回执：原来丢掉批次号，真回执上永远认不出空单头，【作废】一次都出不来。"""
        kept = common.sanitize_push_meta(receipt(voided=["RR0000044", "", 3]))
        self.assertEqual(left_empty.of_receipt(kept), {"docnum": "RR0000045", "batch": "b1"})
        self.assertEqual((kept["operator"]["doc"], kept["operator"]["voided"]), ("P:PI-1", ["RR0000044"]))

    def test_a_kept_void_is_settled_only_by_what_the_computer_says_about_it(self):
        pending = {"docnum": "RR0000045", "computer": "PC-1"}
        told = left_empty.reported(receipt())
        self.assertEqual(told, {"docnum": "RR0000045", "voided": [], "empty": True})
        self.assertEqual(left_empty.reported({"operator": {"batch": "b1", "reason": "login_failed"}}), {})
        for state, found, done in (("saved", None, True), ("not_done", told, False), ("not_done", {**told, "empty": False}, True),
                                   ("not_done", {**told, "docnum": "RR0000046"}, True), ("not_done", {"docnum": "", "voided": ["RR0000045"]}, True),
                                   ("not_done", {"docnum": "", "voided": ["RR0000044"]}, False), ("not_done", None, False),
                                   ("queued", None, False), ("cancelled", None, False)):
            self.assertIs(left_empty.settled(pending, state, found), done, (state, found))


class Ask(unittest.TestCase):
    def ask(self, rows, found):
        with mock.patch.object(products, "left_empty", lambda company, ids: {k: v for k, v in found.items() if k in ids}):
            return left_empty.ask("CO-1", rows, "b1")

    def test_the_question_is_added_in_front_of_what_the_document_already_needs(self):
        other = {"kind": "item", "subject": "x", "label": "x", "options": []}
        ready, choose = self.ask([{"doc_id": "P:PI-1", "state": "ready"}, {"doc_id": "P:PI-2", "state": "choose", "reason": "r", "needed": [other]}],
                                 {**left(), "P:PI-2": left()["P:PI-1"]})
        self.assertEqual((ready["state"], [need["kind"] for need in ready["needed"]]), ("choose", ["operator_void"]))
        self.assertEqual([option["code"] for option in ready["needed"][0]["options"]], ["void", "retry"])
        self.assertEqual((choose["reason"], [need["kind"] for need in choose["needed"]]), ("r", ["operator_void", "item"]))

    def test_without_one_or_when_the_document_cannot_be_written_the_rows_are_untouched(self):
        rows = [{"doc_id": "P:PI-1", "state": "ready"}]
        self.assertEqual(self.ask(rows, {}), rows)
        self.assertEqual(self.ask(rows, left(batch="b0")), rows)   # 早先别的任务留下的：这张卡作废不了，不问
        blocked = [{"doc_id": "P:PI-1", "state": "blocked", "reason": "period_locked"}, {"doc_id": "P:PI-1", "state": "waiting"}]
        self.assertEqual(self.ask(blocked, left()), blocked)


    def test_it_is_asked_again_while_the_void_has_not_reached_the_computer(self):
        kept = {"P:PI-1": {"docnum": "RR0000045", "computer": "PC-1"}}
        with mock.patch.object(products, "left_empty", lambda company, ids: {}):
            row, = left_empty.ask("CO-1", [{"doc_id": "P:PI-1", "state": "ready"}], "b1", kept)
        self.assertEqual([(need["kind"], need["subject"]) for need in row["needed"]], [("operator_void", "RR0000045")])


class Take(unittest.TestCase):
    def test_one_already_answered_rides_along_until_retry_is_picked(self):
        kept = {"P:PI-1": {"docnum": "RR0000045", "computer": "PC-1"}, "P:PI-2": {"docnum": "RR0000046", "computer": "PC-1"}}
        other = {"kind": "party", "subject": "s", "value": "v"}
        with mock.patch.object(products, "left_empty", lambda company, ids: {}):
            for rows, void in (([], kept), ([other], kept), ([picked()], kept), ([picked("retry")], {"P:PI-2": kept["P:PI-2"]})):
                self.assertEqual(left_empty.take("CO-1", {"P:PI-1": rows}, "b1", kept)[1], void, rows)
            self.assertEqual(left_empty.take("CO-1", {}, "b1", kept), ({}, kept))

    def take(self, rows, found=None, batch="b1"):
        with mock.patch.object(products, "left_empty", lambda company, ids: left() if found is None else found):
            return left_empty.take("CO-1", {"P:PI-1": rows}, batch)

    def test_the_answer_leaves_the_other_answers_and_goes_with_this_batch_only(self):
        other = {"kind": "party", "subject": "s", "value": "v"}
        self.assertEqual(self.take([other, picked()]), ({"P:PI-1": [other]}, {"P:PI-1": {"docnum": "RR0000045", "computer": "PC-1"}}))

    def test_anything_that_does_not_match_the_stored_receipt_voids_nothing(self):
        for rows, found, batch in (([picked("retry")], None, "b1"), ([picked(number="RR0000046")], None, "b1"), ([picked()], {}, "b1"),
                                   ([picked()], None, "b2"), ([picked()], left(computer=""), "b1"), ([], None, "b1")):
            self.assertEqual(self.take(rows, found, batch), ({"P:PI-1": []}, {}), (rows, found, batch))

    def test_it_only_goes_to_the_computer_that_left_it(self):
        batch = {"doc": "P:PI-1", "void": {"P:PI-1": {"docnum": "RR0000045", "computer": "PC-1"}}}
        self.assertEqual([left_empty.route(batch, pinned) for pinned in ("PC-1", "", "PC-2", None)], ["PC-1", None, None, None])
        for other in ({"doc": "P:PI-2", "void": batch["void"]}, {}, None):
            self.assertEqual([left_empty.route(other, pinned) for pinned in ("PC-2", "", None)], ["PC-2", "", None])


class Payload(unittest.TestCase):
    def test_the_number_rides_only_with_its_own_document_and_nothing_changes_without_it(self):
        payload, batch = {"payload_version": 4, "doctype": "RR"}, {"id": "b1", "index": 1, "total": 2, "doc": "P:PI-1"}
        plain = contracts.for_operator(payload, batch)
        void = {"void": {"P:PI-1": {"docnum": "RR0000045", "computer": "PC-1"}}}
        self.assertEqual(contracts.for_operator(payload, {**batch, **void})["operator"], {**plain["operator"], "void_empty": "RR0000045"})
        self.assertEqual(contracts.for_operator(payload, {**batch, **void})["payload_version"], plain["payload_version"])
        self.assertEqual(json.dumps(contracts.for_operator(payload, {**batch, "doc": "P:PI-2", **void})["operator"]["batch"]),
                         json.dumps({**plain["operator"]["batch"], "doc": "P:PI-2"}))
        self.assertNotIn("void_empty", contracts.for_operator(payload, {**batch, "doc": "P:PI-2", **void})["operator"])
        self.assertNotIn("void_empty", contracts.for_operator(payload, {**batch, **void}, target="mrerp")["operator"])

    def test_the_desktop_reads_the_very_key_the_site_sends(self):
        from pathlib import Path

        draft = (Path(__file__).resolve().parents[1] / "companion/src/companion/express_operator/draft.py").read_text(encoding="utf-8")
        self.assertIn("void_empty", draft)


class Erp(base.Case):
    def setUp(self):
        super().setUp()
        from pearnly_erp_portal.express import operator

        self.operator = operator
        patch = mock.patch.object(operator, "_target", lambda company, doc_id: (self.push.PURCHASE, "PI-1") if company == "CO-1" else None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_it_is_read_from_the_job_that_stopped(self):
        self.stopped(meta_json=json.dumps(receipt()))
        self.assertEqual(self.operator.left_empty("CO-1", ["P:PI-1"]), left())
        self.assertEqual(self.operator.left_empty("CO-2", ["P:PI-1"]), {})
        for job in ({"status": "queued"}, {"status": "success"}, {"request_key": "erp:purchase:PI-1@x"}, {"last_device": None}):
            self.stopped(**{"meta_json": json.dumps(receipt()), **job})
            self.assertEqual(self.operator.left_empty("CO-1", ["P:PI-1"]), {}, job)

    def test_when_that_computer_cannot_take_it_the_stopped_job_is_kept(self):
        """撤了停着的那件就找不回留下的是哪张，之后自动再交还会落到别的电脑上另录一张：先核那台，写不了就原样留着。"""
        self.stopped(meta_json=json.dumps(receipt()))
        batch = {"id": "b1", "index": 1, "total": 1, "void": {"P:PI-1": {"docnum": "RR0000045", "computer": "PC-1"}}}
        done = []
        for reached, status in (("PC-2", "failed"), ("", "failed"), (None, "failed"), ("PC-1", "sent")):
            with mock.patch.object(self.push.jobs, "pin", lambda *a, chosen="", **k: reached), \
                    mock.patch.object(self.operator, "_limit", lambda *a: None), \
                    mock.patch.object(self.push, "recheck_operator", lambda *a: None), \
                    mock.patch.object(self.push, "release_operator", lambda *a: done.append("released")), \
                    mock.patch.object(self.push, "claim_task", lambda *a: None), \
                    mock.patch.object(self.push, "send", lambda *a, **k: done.append("sent") or {"status": "sent"}), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                row, = self.operator.submit("CO-1", ["P:PI-1"], batch, "PC-9")
            self.assertEqual((row["status"], done), (status, ["released", "sent"] if status == "sent" else []), reached)

    def test_once_the_stopped_job_is_gone_the_void_is_still_handed_over(self):
        """点过【作废】、停着的那件已经放掉、那一次没到电脑上：再交不能因为找不到停着的那件就说没有能写的电脑。"""
        with mock.patch.object(frappe.db, "get_value", lambda *a, **k: None), mock.patch.object(self.push.jobs, "find_by_name", lambda name: None):
            self.assertTrue(self.operator._reaches(self.push.PURCHASE, "PI-1", "PC-1"))

    def test_a_job_voiding_one_is_pinned_to_that_computer_or_not_sent(self):
        batch = {"id": "b1", "index": 1, "total": 1, "doc": "P:PI-1", "computer": "PC-9",
                 "void": {"P:PI-1": {"docnum": "RR0000045", "computer": "PC-1"}}}
        for reached, pinned in (("PC-1", "PC-1"), ("", None), ("PC-2", None)):
            asked, made = [], []
            self.docs["PI-1"] = {"name": "PI-1", "creation": "2026-11-17 09:00:00", "status": "submitted", "owner": "a@x", "company": "CO-1",
                                 "ledger_state": "queued", "ledger_job": None, "ledger_reason": "", "is_paid": 0, "payment_status": "unpaid"}
            with mock.patch.object(self.push, "document", lambda doctype, name: {"ref": "PI-1@x", "number": "PI-1"}), \
                    mock.patch.object(self.push, "company_of", lambda doctype, name: "CO-1"), \
                    mock.patch.object(self.push.conversation, "pinned", lambda row, task=None: {"status": "set", "key": "BK"}), \
                    mock.patch.object(self.push, "_prepare_body", lambda doctype, company, body:
                                      ({"payload": {"payload_version": 4, "doctype": "RR", "lines": []}, "book": {"key": "BK-1"}}, None, None)), \
                    mock.patch.object(self.push.jobs, "of_source", lambda *a: []), \
                    mock.patch.object(self.push.jobs, "pin", lambda *a, chosen="", **k: asked.append(chosen) or reached), \
                    mock.patch.object(self.push.jobs, "enqueue", lambda **kw: made.append(kw) or {"job": "J9"}), \
                    mock.patch.object(frappe.db, "commit", lambda: None, create=True):
                sent = self.push.send(self.push.PURCHASE, "PI-1", operator=dict(batch))
            self.assertEqual(asked, ["PC-1"])
            if pinned:
                self.assertEqual((made[0]["route_device"], made[0]["payload"]["operator"]["void_empty"]), (pinned, "RR0000045"))
            else:
                self.assertEqual((sent["status"], made), ("held", []))


if __name__ == "__main__":
    unittest.main()
