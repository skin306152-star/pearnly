"""待处理里收银日汇总、出入库、盘点的引导产品函数（``pearnly_erp_portal.express.guide_posted``）：替身走一遍。

断言的是应有状态：
- 只认本人能写、这家公司的 ``D:`` / ``T:`` / ``C:``（写账判定同一判据）；采购 / 销售、别的编号不收；
- 复核：单号、日期、合计、明细的品名与数量，盘点只列有差异的；不带成本，什么都不能改；
- 确定：在这段对话里走对话推送同一条；出入库单换成推送工具认的 ``M:``，回给卡片的仍是 ``T:``；
- 结果：按写账状态一张一行，带用户认得的单号。

    python3 tests/test_erp_guide_posted.py
"""
import contextlib
import importlib
import sys
import types
import unittest
from unittest import mock
from collections import namedtuple
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

STATE = {}


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


class Row(dict):
    __getattr__ = dict.get


VALUES = {("ERP Stock Entry", "SE-1"): Row(modified="m1", ledger_state="queued", posting_date="2026-12-01", doc_no="IS2569-1"),
          ("ERP POS Day Summary", "PDS-1"): Row(modified="m2", ledger_state="queued", day="2026-12-02", name="PDS-1", grand_total="1070.00", vat_amount="70.00"),
          ("ERP Stock Count", "SC-1"): Row(modified="m3", ledger_state="held", posted_at="2026-12-03 10:00:00", title="นับสต็อก")}
TABLES = {"ERP Stock Entry Line": [Row(product="P1", qty=3.0), Row(product="P2", qty=1.5)],
          "ERP Stock Count Item": [Row(product_name="น้ำแข็ง", difference=-2.0)]}


def _get_all(table, filters=None, fields=None, as_list=False, **kwargs):
    STATE["asked"].append((table, filters))
    if table == "ERP Product":
        return [("P1", "Ice"), ("P2", "Cup")]
    return TABLES[table]


def _get_value(doctype, name, fields, as_dict=False):
    row = VALUES[(doctype, name)]
    return row if as_dict else row.get(fields)


frappe = _module("frappe", _=lambda text: text, get_all=_get_all, local=types.SimpleNamespace(pearnly_assistant=None),
                 db=types.SimpleNamespace(get_value=_get_value), session=types.SimpleNamespace(user="a@x"))
_module("pearnly_erp_portal.access.guard", has=lambda capability, user=None: True)
IN_CONVERSATION = []


@contextlib.contextmanager
def _for_session(session):
    IN_CONVERSATION.append(session)
    yield
    IN_CONVERSATION.pop()


import pearnly_erp_portal.express as express  # noqa: E402

express.conversation = _module("pearnly_erp_portal.express.conversation", for_session=_for_session, LEDGER_NEEDED="ledger_needed")
Kind = namedtuple("Kind", "prefix doctype")
KINDS = {"ERP Stock Entry": Kind("M", "ERP Stock Entry"), "ERP POS Day Summary": Kind("D", "ERP POS Day Summary"),
         "ERP Stock Count": Kind("C", "ERP Stock Count")}


def _push_one(document, tool_input):
    STATE["pushed"].append((document, tool_input["company"], list(IN_CONVERSATION)))
    return STATE.get("push") or {"status": "sent"}


express.cc_tools = _module("pearnly_erp_portal.express.cc_tools", BY_DOCTYPE=KINDS, WITH_OPERATOR="with_operator", _push_one=_push_one,
                           _outcome=lambda kind, name: STATE["outcome"][name])
DOCTYPES = {"T": "ERP Stock Entry", "D": "ERP POS Day Summary", "C": "ERP Stock Count", "P": "Purchase Document"}
express.precheck = _module("pearnly_erp_portal.express.precheck", resolve_target=lambda company, doc_id: (
    (DOCTYPES[doc_id[0]], doc_id[2:]) if company == "CO-1" and doc_id[2:] in STATE["mine"] else None))
guide = importlib.import_module("pearnly_erp_portal.express.guide_posted")
CTX = {"company": "CO-1", "session": "S1"}


class Posted(unittest.TestCase):
    def setUp(self):
        STATE.clear()
        STATE.update(asked=[], pushed=[], mine={"SE-1", "PDS-1", "SC-1", "PD-1"}, outcome={})

    def test_the_review_shows_the_document_and_nothing_can_be_edited(self):
        stock, day, count = guide.review(CTX, ["T:SE-1", "D:PDS-1", "C:SC-1"])["rows"]
        self.assertEqual((stock["face"]["doc_no"], stock["face"]["date"]), ("IS2569-1", "2026-12-01"))
        self.assertEqual([(line["description"], line["qty"], line["unit_price"], line["amount"]) for line in stock["face"]["lines"]],
                         [("Ice", "3", "", ""), ("Cup", "1.5", "", "")])     # 不带成本
        self.assertEqual((day["face"]["doc_no"], day["face"]["total"], day["face"]["lines"]), ("PDS-1", "1070.00", []))
        self.assertEqual((count["face"]["doc_no"], count["face"]["date"], [line["qty"] for line in count["face"]["lines"]]),
                         ("นับสต็อก", "2026-12-03", ["-2"]))
        self.assertIn(("ERP Stock Count Item", {"count": "SC-1", "difference": ["!=", 0]}), STATE["asked"])
        for row in (stock, day, count):
            self.assertEqual((row["editable"], row["blocking"]), ([], []))

    def test_documents_of_others_and_other_kinds_are_not_taken(self):
        STATE["mine"] = {"PD-1"}
        self.assertEqual(guide.review(CTX, ["T:SE-1", "P:PD-1", "M:SE-1", ""])["rows"], [])
        self.assertEqual(guide.review({**CTX, "company": "CO-2"}, ["T:SE-1"])["rows"], [])
        self.assertEqual(guide.confirm(CTX, ["T:SE-1"], "guide:x")["docs"], [{"doc_id": "T:SE-1", "status": "held", "reason": "not_permitted"}])
        self.assertEqual(guide.result(CTX, ["T:SE-1"])["rows"][0]["status"], "failed")
        self.assertEqual(STATE["pushed"], [])

    def test_confirming_pushes_in_this_conversation_under_the_number_the_push_tool_knows(self):
        done = guide.confirm(CTX, ["T:SE-1", "D:PDS-1", "C:SC-1"], "guide:x")
        self.assertEqual(STATE["pushed"], [("M:SE-1", "CO-1", ["S1"]), ("D:PDS-1", "CO-1", ["S1"]), ("C:SC-1", "CO-1", ["S1"])])
        self.assertEqual(done["docs"], [{"doc_id": doc, "status": "queued"} for doc in ("T:SE-1", "D:PDS-1", "C:SC-1")])
        STATE["push"] = {"status": "failed", "reason": "why", "reason_code": "no_account_set"}
        self.assertEqual(guide.confirm(CTX, ["T:SE-1"], "guide:x")["docs"],
                         [{"doc_id": "T:SE-1", "status": "held", "reason_text": "why", "reason": "no_account_set"}])

    def test_the_result_follows_the_ledger_state_with_the_number_people_know(self):
        STATE["outcome"] = {"SE-1": {"status": "entered", "docnum": "OU69-1"}, "PDS-1": {"status": "queued"},
                            "SC-1": {"status": "needs_choice", "reason": "why"}}
        found = guide.result(CTX, ["T:SE-1", "D:PDS-1", "C:SC-1"])
        self.assertTrue(found["wait"])
        self.assertEqual([(row["doc_id"], row["status"], row["doc_no"]) for row in found["rows"]],
                         [("T:SE-1", "entered", "IS2569-1"), ("D:PDS-1", "queued", "PDS-1"), ("C:SC-1", "held", "นับสต็อก")])
        # 答完重新准备后没有要写的（一天全退）：状态清空，列「已跳过」，不说失败、不等
        with mock.patch.dict(VALUES[("ERP POS Day Summary", "PDS-1")], ledger_state=None):
            empty = guide.result(CTX, ["D:PDS-1"])
        self.assertEqual((empty["rows"][0]["status"], empty["wait"], empty["rows"][0].get("reason_text")), ("held", False, None))
        self.assertEqual((found["rows"][0]["docnum"], found["rows"][2]["choose"]), ("OU69-1", True))   # 又要选的转回出题


if __name__ == "__main__":
    unittest.main()
