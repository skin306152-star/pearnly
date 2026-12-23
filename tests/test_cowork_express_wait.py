"""Cowork 推送记录「在等 Express 关闭」的只读查询：读的时候算、90 秒过期、不认别的原因与别的状态（11-12）。"""
import pathlib
import json
import sys
import types
import unittest
from datetime import datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_cowork"), str(ROOT / "apps/pearnly_core")]

ROWS = []
TRIES = []   # 推送尝试（Cowork Push Attempt）


def _get_all(doctype, filters=None, fields=None, order_by=None, limit_page_length=None, or_filters=None):
    def match(row):
        for key, want in (filters or {}).items():
            if isinstance(want, list) and want[0] == "in":
                if row.get(key) not in want[1]:
                    return False
            elif isinstance(want, list) and want[0] == "like":
                if want[1].strip("%") not in str(row.get(key) or ""):
                    return False
            elif row.get(key) != want:
                return False
        return not or_filters or any(want.strip("%") in str(row.get(key) or "") for key, _like, want in or_filters)
    found = [dict(row) for row in (TRIES if doctype == "Cowork Push Attempt" else ROWS) if match(row)]
    if order_by in ("updated_at desc", "completed_at desc"):
        found.sort(key=lambda row: row[order_by.split()[0]], reverse=True)
    return found[:limit_page_length]


sys.modules.setdefault("frappe", types.ModuleType("frappe")).get_all = _get_all
sys.modules["frappe"]._ = lambda text: text

from pearnly_core.cc_desktop.wire import ack_rules  # noqa: E402
from pearnly_cowork.push import express_wait  # noqa: E402

NOW = datetime(2026, 11, 12, 3, 0, 0)


def row(name, *, status="pending", reason=ack_rules.EXPRESS_OPEN, ago=10, key="s1"):
    return {"name": name, "status": status, "reason": reason, "updated_at": NOW - timedelta(seconds=ago),
            "connection": "CONN", "account_key": key}


class ExpressWait(unittest.TestCase):
    def setUp(self):
        TRIES[:] = []
        ROWS[:] = [row("CWP-1"), row("CWP-2", reason="[DBF_WRITE_FAILED] io"), row("CWP-3", status="manual"),
                   row("CWP-4", ago=ack_rules.EXPRESS_OPEN_SHOWN_SECONDS + 1, key="s2"), row("CWP-5", status="leased")]

    def test_only_fresh_pending_records_waiting_for_express_count(self):
        self.assertEqual(list(express_wait.many(["CWP-1", "CWP-2", "CWP-3", "CWP-4", "CWP-5", "NOPE"], NOW)), ["CWP-1"])
        self.assertTrue(express_wait.one("CWP-1", NOW))
        self.assertFalse(express_wait.one("CWP-4", NOW))      # 电脑 90 秒没再回报：不再说在等 Express
        self.assertFalse(express_wait.one("", NOW))
        self.assertEqual(express_wait.many([], NOW), {})

    def test_every_ticket_behind_the_one_a_person_must_finish_says_which_one_it_waits_for(self):
        # D-16（12-22）：只有排头那条回报过；同一本账套后面排着的也说清在等哪张，别的账套不受影响
        held = json.dumps({"meta": {"operator": {"held": {"computer": "PC-1", "doc": "h9"}}}})
        ROWS[:] = [{**row("CWP-1"), "response_json": held}, {**row("CWP-2", reason=""), "response_json": None},
                   {**row("CWP-3", reason="", key="s2"), "response_json": None}]
        names = ["CWP-1", "CWP-2", "CWP-3", "NOPE"]
        self.assertEqual(express_wait.held_by(names, NOW), {"CWP-1": "h9", "CWP-2": "h9"})
        ROWS[0].update(status="leased")                                   # 排头又去问一次的那一两秒不来回变
        self.assertEqual(express_wait.held_by(names, NOW), {"CWP-1": "h9", "CWP-2": "h9"})
        ROWS[0].update(status="pending", response_json="{}")              # 旧版 CC、人自己开着 Express：说不出是哪张
        self.assertEqual(express_wait.held_by(names, NOW), {"CWP-1": "", "CWP-2": ""})
        self.assertEqual(express_wait.held_by(names, NOW + timedelta(seconds=ack_rules.EXPRESS_OPEN_SHOWN_SECONDS)), {})
        self.assertEqual(express_wait.held_by([], NOW), {})

    def test_a_half_entered_ticket_that_waits_for_the_book_still_explains_the_queue_behind_it(self):
        # 录到一半又在等账套的排头是「结果不明」（manual），在等什么记在那一次尝试里：后面排着的照样要说清
        def told(waiting_for, holder="h9", ago=10):
            meta = {"waiting_for": waiting_for, **({"operator": {"held": {"doc": holder}}} if holder else {})}
            TRIES[:] = [{"push_record": "CWP-1", "status": "unknown", "outcome": "waiting_lock",
                         "completed_at": NOW - timedelta(seconds=ago), "response_json": json.dumps({"meta": meta})}]

        head = {**row("CWP-1", status="manual", reason="ERP_CONFIRMED_PUSH_RESULT_UNKNOWN"), "result_unknown": 1, "response_json": None}
        ROWS[:] = [head, {**row("CWP-2", reason=""), "response_json": None}, {**row("CWP-3", reason="", key="s2"), "response_json": None}]
        names = ["CWP-1", "CWP-2", "CWP-3"]
        told(ack_rules.EXPRESS_OPEN)
        self.assertEqual(express_wait.held_by(names, NOW), {"CWP-2": "h9"})
        head["status"] = "leased"                                        # 又领去问的那一两秒不来回变
        ROWS[0] = head
        self.assertEqual(express_wait.held_by(names, NOW), {"CWP-1": "h9", "CWP-2": "h9"})
        head["status"] = "manual"
        told(ack_rules.EXPRESS_OPEN, holder="")                          # 人自己开着 Express
        self.assertEqual(express_wait.held_by(names, NOW), {"CWP-2": ""})
        told(ack_rules.WRITER_BUSY)                                      # 在等的不是 Express
        self.assertEqual(express_wait.held_by(names, NOW), {})
        told(ack_rules.EXPRESS_OPEN, ago=ack_rules.EXPRESS_OPEN_SHOWN_SECONDS)   # 电脑不再回报
        self.assertEqual(express_wait.held_by(names, NOW), {})
        TRIES[:] = []                                                    # 租约过期的结果不明，没说在等
        self.assertEqual(express_wait.held_by(names, NOW), {})

    def test_ticket_rows_get_a_read_only_mark_in_one_query(self):
        # 录入列表 / 详情：票的行按 last_push_record 一次查完，在等的多带只读的 push_waiting；票的失败原因栏不动
        asked = []
        real = express_wait.frappe.get_all

        def counted(*args, **kwargs):
            asked.append(kwargs["filters"]["name"][1])
            return real(*args, **kwargs)

        rows = [{"name": "H1", "last_push_status": "pending", "last_push_record": "CWP-1", "last_push_reason": None},
                {"name": "H2", "last_push_status": "pending", "last_push_record": "CWP-2"},      # 排队中、别的原因
                {"name": "H3", "last_push_status": "manual", "last_push_record": "CWP-3", "last_push_reason": "X"},
                {"name": "H4", "last_push_status": "pending", "last_push_record": "CWP-4"},      # 90 秒没再回报
                {"name": "H5", "last_push_status": "success", "last_push_record": "CWP-1"},      # 票已不是录入中：不问
                {"name": "H6", "last_push_status": "pending", "last_push_record": ""},
                {"name": "H7"}]
        express_wait.frappe.get_all = counted
        try:
            self.assertIs(express_wait.mark(rows, NOW), rows)
        finally:
            express_wait.frappe.get_all = real
        self.assertEqual(asked, [["CWP-1", "CWP-2", "CWP-4"]])
        self.assertEqual({row["name"]: row.get("push_waiting") for row in rows},
                         {"H1": "express_open", "H2": None, "H3": None, "H4": None, "H5": None, "H6": None, "H7": None})
        self.assertEqual((rows[0]["last_push_reason"], rows[2]["last_push_reason"]), (None, "X"))

    def test_no_pending_rows_means_no_query(self):
        real = express_wait.frappe.get_all
        express_wait.frappe.get_all = lambda *a, **k: self.fail("queried")
        try:
            self.assertEqual(express_wait.mark([{"name": "H3", "last_push_status": "manual", "last_push_record": "CWP-3"}], NOW),
                             [{"name": "H3", "last_push_status": "manual", "last_push_record": "CWP-3"}])
            self.assertEqual(express_wait.mark([], NOW), [])
        finally:
            express_wait.frappe.get_all = real

    def test_per_account_set(self):
        self.assertTrue(express_wait.account("CONN", "s1", NOW))
        self.assertFalse(express_wait.account("CONN", "s2", NOW))
        self.assertFalse(express_wait.account("OTHER", "s1", NOW))
        self.assertFalse(express_wait.account("CONN", "", NOW))


class AddressNote(unittest.TestCase):
    """写成了、新建的对方档地址没写全：票的行带只读的 ``push_note``（12-22）；没有的、没写成的不带。"""

    def test_only_written_records_with_a_cut_address_or_number_carry_the_note(self):
        import json
        from unittest import mock

        from pearnly_cowork.push import address_note

        body = json.dumps({"meta": {"address_cut": [{"code": "S9", "rest": "Bangkok"}]}})
        ROWS[:] = [{"name": "CWP-1", "status": "success", "response_json": body},
                   {"name": "CWP-2", "status": "success", "response_json": json.dumps({"meta": {}})},
                   {"name": "CWP-3", "status": "manual", "response_json": body},
                   {"name": "CWP-4", "status": "success", "response_json": '{"address_cut" broken'},
                   {"name": "CWP-5", "status": "success", "response_json": json.dumps(
                       {"meta": {"ref_written": [{"printed": "G0012-69-0045871", "written": "G0012690045871"}]}})}]
        rows = [{"last_push_status": "manual" if number == 3 else "success", "last_push_record": f"CWP-{number}"}
                for number in (1, 2, 3, 4, 5)] + [{"last_push_status": None}]
        with mock.patch.object(address_note, "_", lambda _key: "{0}: {1}"):
            address_note.mark(rows)
        self.assertEqual([row.get("push_note") for row in rows], ["S9: Bangkok", None, None, None, "G0012-69-0045871: G0012690045871", None])
        self.assertEqual(address_note.many([]), {})


if __name__ == "__main__":
    unittest.main()
