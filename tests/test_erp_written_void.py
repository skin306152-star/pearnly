"""已写进账本、或结果不明的采购 / 销售单：作废与修订先拒，带着确认码才放行；电脑正在写的一律稍后再试（用户 12-24；`express.written`）。

    python3 tests/test_erp_written_void.py
"""
from datetime import timedelta
import pathlib
import re
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]
import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()
password = types.ModuleType("frappe.utils.password")
password.get_encryption_key = lambda: "k"
sys.modules.update({"frappe.utils": types.ModuleType("frappe.utils"), "frappe.utils.password": password})

from pearnly_core import ledger_tickets  # noqa: E402
from pearnly_core.cc_desktop import jobs  # noqa: E402
from pearnly_core.cc_desktop.wire import route_contracts  # noqa: E402
from pearnly_erp_portal.express import contracts, ledger_guard, written  # noqa: E402
from pearnly_erp_portal.mrerp import contracts as mrerp  # noqa: E402

PURCHASE, SALES = "Purchase Document", "ERP Sales Document"
FIRST, UNKNOWN, WAIT = "express.written.voidFirst", "express.reason.resultUnknown", "Please try again later"
APP = ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal"


class Case(unittest.TestCase):
    def setUp(self):
        fake.reset("/tmp")

    def doc(self, doctype=PURCHASE, job=None, **ledger):
        """一张已提交的单 → 单据对象（控制器用得到的那几样）。``job``：它的写账件 ``(状态, 原因)``。"""
        fake.STATE.db.table(doctype)["D-1"] = {"name": "D-1", "status": "submitted", "ledger_state": None, "ledger_reason": "", "ledger_docnum": "",
                                              "ledger_target": None, "ledger_book": "", **ledger}
        fake.STATE.db.table(jobs.JOB).clear()
        if job:
            fake.STATE.db.table(jobs.JOB)["J1"] = {"name": "J1", "source_doctype": doctype, "source_name": "D-1", "status": job[0],
                                                  "reason": job[1]}
        self.comments = []
        return types.SimpleNamespace(doctype=doctype, name="D-1", status="void", flags=fake._Flags(), is_new=lambda: False,
                                     add_comment=lambda kind, text: self.comments.append((kind, text)))

    def refused(self, doc, confirm=None, **kw):
        with self.assertRaises(frappe.ValidationError) as caught:
            written.require(doc, confirm, **kw)
        self.assertEqual(self.comments, [])
        self.assertFalse(doc.flags.get("ledger_void_checked"))
        return str(caught.exception)


class Hold(Case):
    # (账本栏, 写账件, 哪一种)：状态词那一套里的每一档，两张表、两种账本
    HELD = [
        (dict(ledger_state="written", ledger_docnum="RR1"), ("success", ""), "written"),
        (dict(ledger_state="mismatch", ledger_docnum="RR1"), ("success", ""), "written"),
        (dict(ledger_state="held", ledger_reason=contracts.MOVED_DURING_WRITE, ledger_docnum="RR1"), ("success", ""), "written"),
        (dict(ledger_state="held", ledger_reason=jobs.LOST), ("manual", jobs.LOST), "unknown"),
        (dict(ledger_state="queued"), ("queued", jobs.LOST), "unknown"),  # 单据显示「录入中」，账本里可能已有
        (dict(ledger_state="written", ledger_docnum="PI1", ledger_target="mrerp"), None, "written"),
        (dict(ledger_state="held", ledger_reason=mrerp.UNKNOWN + ": x", ledger_target="mrerp"), None, "unknown"),
    ]
    FREE = [
        (dict(), None),                                                   # 没接账本
        (dict(ledger_state="queued"), ("queued", "")),                    # 排着没领走
        (dict(ledger_state="queued"), ("queued", "ACCOUNT_BUSY_LOCKED")),  # 电脑回了没写进去、再排
        (dict(ledger_state="held", ledger_reason="[FIELD_TOO_LONG] x"), ("manual", "[FIELD_TOO_LONG] x")),
        (dict(ledger_state="failed", ledger_reason="x"), ("cancelled", "x")),
        (dict(ledger_state="held", ledger_reason=contracts.WITHDRAWN), ("cancelled", "x")),
        (dict(ledger_state="queued", ledger_target="mrerp"), None),
    ]

    def test_what_is_or_may_be_in_the_ledger_is_refused_until_confirmed_once(self):
        for doctype in (PURCHASE, SALES):
            for ledger, job, kind in self.HELD:
                with self.subTest(doctype=doctype, ledger=ledger):
                    doc = self.doc(doctype, job, **ledger)
                    held = written.hold(doctype, "D-1")
                    self.assertEqual((held["kind"], held["ledger"]), (kind, "MR.ERP" if ledger.get("ledger_target") else "Express"))
                    self.assertEqual(self.refused(doc), held["message"])
                    for wrong in ("", "1", True, 1, held["docnum"] or "x", "unknown:x", "present:" + written.confirm(doctype, "D-1")[8:],
                                  "gone:" + written.confirm(doctype, "D-1")[8:], "unknown:น"):
                        self.refused(doc, wrong)
                    written.require(doc, written.confirm(doctype, "D-1"))
                    self.assertTrue(doc.flags.ledger_void_checked)
                    self.assertEqual(len(self.comments), 1)

    def test_what_is_not_in_the_ledger_goes_on_as_before(self):
        for doctype in (PURCHASE, SALES):
            for ledger, job in self.FREE:
                with self.subTest(doctype=doctype, ledger=ledger):
                    doc = self.doc(doctype, job, **ledger)
                    self.assertIsNone(written.hold(doctype, "D-1"))
                    written.require(doc)
                    self.assertEqual(self.comments, [])

    def test_a_confirmation_belongs_to_one_document_as_it_is_now(self):
        self.doc(ledger_state="written", ledger_docnum="RR1", job=("success", ""))
        first = written.confirm(PURCHASE, "D-1")
        self.assertEqual(written.ask(PURCHASE, "D-1")["kind"], "written")
        self.assertEqual(written.ask(PURCHASE, "D-1", first), {})  # 刚确认过、样子没变：提交前不再问
        self.refused(self.doc(SALES, ("success", ""), ledger_state="written", ledger_docnum="RR1"), first)  # 别的单
        self.refused(self.doc(ledger_state="written", ledger_docnum="RR2", job=("success", "")), first)     # 单号变了
        self.doc(ledger_state="held", ledger_reason=jobs.LOST, job=("manual", jobs.LOST))
        checked = written.confirm(PURCHASE, "D-1")  # 确认之后原来那台电脑核过、写成了：要按已写进重新确认
        self.refused(self.doc(ledger_state="written", ledger_docnum="RR1", job=("success", "")), checked)

    def test_while_it_is_being_written_both_a_void_and_an_amendment_wait(self):
        """用户 12-24：作废与修订一致，都稍后再试（作废与修订同走 `require`）。"""
        for doctype in (PURCHASE, SALES):
            for ledger, job in ((dict(ledger_state="queued"), ("leased", "")),
                                (dict(ledger_state="queued", ledger_reason=mrerp.IMPORTING, ledger_target="mrerp"), None)):
                doc = self.doc(doctype, job, **ledger)
                self.assertEqual((written.ask(doctype, "D-1")["kind"], written.confirm(doctype, "D-1")), ("writing", ""))
                for said in (None, "", "unknown:x", "gone:x"):
                    self.assertEqual(self.refused(doc, said), WAIT)

    def test_a_write_whose_computer_went_away_is_an_unknown_result_not_an_endless_wait(self):
        past, ahead = jobs._now() - timedelta(minutes=5), jobs._now() + timedelta(minutes=1)
        for online, reach, expires, kind in ((False, True, past, "unknown"), (True, False, past, "unknown"), (True, True, past, "writing"),
                                             (False, False, ahead, "writing")):
            with self.subTest(online=online, reach=reach, kind=kind):
                doc = self.doc(job=("leased", ""), ledger_state="queued")
                fake.STATE.db.table(jobs.JOB)["J1"].update(lease_device="PC-1", lease_expires_at=expires, book_key="B1")
                peers = {"PC-1": route_contracts.Peer(online=online)}
                with mock.patch.object(jobs.devices, "peers", lambda: peers), \
                        mock.patch.object(jobs.books, "writable", lambda device: {"B1": {}} if reach else {}), mock.patch.object(jobs, "recover_orphan") as back:
                    self.assertEqual(written.hold(PURCHASE, "D-1")["kind"], kind)
                    self.assertEqual(self.refused(doc), UNKNOWN if kind == "unknown" else WAIT)
                    back.assert_not_called()
                    if kind == "unknown":
                        written.require(doc, written.confirm(PURCHASE, "D-1"))
                        back.assert_called_once_with("J1")  # 先收回：那台电脑开机后不再接着写作废了的这张

    def test_the_words_say_what_to_do(self):
        frappe._, real = (lambda text: {FIRST: "{0}|{1}", "express.written.confirmedVoid": "said {0} {1}", "express.written.foundVoided": "found {0} {1}"}.get(text, text)), frappe._
        written._ = frappe._
        self.addCleanup(lambda: (setattr(frappe, "_", real), setattr(written, "_", real)))
        doc = self.doc(ledger_state="written", ledger_docnum="RR1", job=("success", ""))
        self.assertEqual(self.refused(doc), "Express|RR1")
        written.require(doc, written.confirm(PURCHASE, "D-1", "gone"))
        self.assertEqual(self.comments, [("Comment", "found Express RR1")])  # 去 Express 核到了
        self.comments.clear()
        written.require(doc, written.confirm(PURCHASE, "D-1"))
        self.assertEqual(self.comments, [("Comment", "said Express RR1")])   # 核不了，按人说的
        self.assertEqual(self.refused(self.doc(ledger_state="queued", job=("queued", jobs.LOST))), UNKNOWN)


class Check(Case):
    """人确认后去 Express 只读核一次（主会话 12-24）：核到还在 → 拒；核到已作废 → 放行；核不了 → 按人说的放行、记下没核到。"""

    def checked(self, state, **ledger):
        doc = self.doc(job=("success", ""), **{**dict(ledger_state="written", ledger_docnum="RR1", ledger_book="B1"), **ledger})
        asked = []

        def look(connection, book, items, ledger="express", wait=0):
            asked.append((book, items, wait))
            return {items[0]["doc_id"]: {"state": state}}
        with mock.patch.object(ledger_tickets, "check_present", look):
            return doc, asked, written.check(PURCHASE, "D-1")

    def test_still_there_is_refused(self):
        with self.assertRaises(frappe.ValidationError) as caught:
            self.checked("present")
        self.assertEqual(str(caught.exception), "express.written.stillThere")

    def test_voided_or_not_checkable_goes_on_and_says_which(self):
        for state, word in (("gone", "express.written.foundVoided"), ("unknown", "express.written.confirmedVoid")):
            doc, asked, code = self.checked(state)
            self.assertEqual(asked, [("B1", [{"doc_id": "D-1", "docnum": "RR1", "direction": "purchase"}], written.CHECK_SECONDS)])
            written.require(doc, code)
            self.assertEqual(self.comments, [("Comment", word)])

    def test_mrerp_an_unknown_number_or_book_is_not_looked_up_and_does_not_stop_the_person(self):
        for ledger in (dict(ledger_target="mrerp"), dict(ledger_docnum=""), dict(ledger_book=""),
                       dict(ledger_state="held", ledger_reason=jobs.LOST, ledger_docnum="")):
            doc, asked, code = self.checked("present", **ledger)
            self.assertEqual(asked, [])
            written.require(doc, code)
            self.assertEqual(len(self.comments), 1)

    def test_nothing_to_confirm_gives_no_code(self):
        _doc, asked, code = self.checked("gone", ledger_state="held", ledger_reason="[X] y", ledger_docnum="")
        self.assertEqual((asked, code), ([], ""))


class AmendWhileItMayBeWritten(Case):
    def test_an_original_that_queues_with_an_unknown_result_is_not_amended_from_the_web_or_the_chat(self):
        """12-24 实验栈：原单没回执、又排着（单据显示「录入中」），网页与 CC 修订都写出两张。CC 的那一格在 test_erp_pending_guide。"""
        doc = self.doc(ledger_state="queued", job=("queued", jobs.LOST))
        self.assertEqual(contracts.ledger_word("queued"), contracts.ENTERING)
        self.assertEqual(self.refused(doc), UNKNOWN)
        self.assertEqual(self.refused(doc), UNKNOWN)


class EveryWayIn(Case):
    def test_a_direct_save_that_turns_it_void_is_refused_too(self):
        """原生接口直接把状态改成作废（销售单控制器原来不核）。"""
        for doctype in (PURCHASE, SALES):
            doc = self.doc(doctype, ("success", ""), ledger_state="written", ledger_docnum="RR1")
            with self.assertRaises(frappe.ValidationError):
                ledger_guard.void_checked(doc)
            doc.status = "submitted"
            ledger_guard.void_checked(doc)                   # 别的保存（付款、附件）不管
            doc.status, doc.flags.ledger_void_checked = "void", True
            ledger_guard.void_checked(doc)                   # 作废入口核过了
            doc.flags.clear()
            fake.STATE.db.table(doctype)["D-1"]["status"] = "void"
            ledger_guard.void_checked(doc)                   # 早就作废了的再保存

    def test_every_entry_asks_before_it_changes_anything(self):
        read = lambda path: (APP / path).read_text(encoding="utf-8")  # noqa: E731
        body = lambda text, name: re.search(rf"^def {name}\(.*?(?=^def |\Z)", text, re.M | re.S).group(0)  # noqa: E731
        purchase, sales, service = read("purchasing/entry.py"), read("sales/entry.py"), read("purchasing/service.py")
        for text, name, before in ((purchase, "_post", "_supplier(payload"), (purchase, "cancel", "_cancel(doc"),
                                   (sales, "cancel", "reverse_movements"), (service, "set_status", "doc.status = target")):
            code = body(text, name)
            self.assertLess(code.index("written.require("), code.index(before), name)
        ask = body(read("express/api.py"), "_voidable")  # 问要不要确认：权限同作废接口（没记公司的旧单也能问）
        self.assertIn("access.get_document(name, write=True)", ask)
        self.assertNotIn("_document(doctype", ask)
        for name in ("purchase_document", "erp_sales_document"):
            self.assertIn("ledger_guard.void_checked(self)", read(f"pearnly_erp_portal/doctype/{name}/{name}.py"))


if __name__ == "__main__":
    unittest.main()
