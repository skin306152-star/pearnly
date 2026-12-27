#!/usr/bin/env python3
"""导出弹窗（用户 12-27）的取数一侧：条件怎么收（`exports.choices`）、看板卡片在不在范围里、Cowork 盘点按「仅显示 / 仓库」留哪些行、
采购 / 销售单据分批取与逐张取一样、按物料看库存时数量按合计比。在产品镜像里跑（要 Frappe），取数用替身。"""
from datetime import date
from pathlib import Path
import os
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps" / app) for app in ("pearnly_core", "pearnly_erp_portal", "pearnly_cowork")]
if Path("/home/frappe/frappe-bench/sites").is_dir():
    os.chdir("/home/frappe/frappe-bench/sites")

import frappe  # noqa: E402

from pearnly_core.exports import cards, choices  # noqa: E402


class Choices(unittest.TestCase):
    ALLOWED = {"from": choices.DATE, "who": choices.TEXT, "qty": choices.NUMBER, "state": ("a", "b")}

    def test_only_the_declared_boxes_and_only_filled_ones(self):
        given = {"from": "2026-12-01", "who": "X", "qty": "0", "state": ["a", "b"], "q": "typed", "conditions": "[]"}
        self.assertEqual(choices.chosen(given, self.ALLOWED), {"from": "2026-12-01", "who": "X", "qty": 0.0, "state": ["a", "b"]})
        self.assertEqual(choices.chosen({"qty": "1,250.5"}, self.ALLOWED), {"qty": 1250.5})
        self.assertEqual(choices.chosen({"from": "", "who": None, "state": "all", "qty": ""}, self.ALLOWED), {})
        self.assertEqual((choices.chosen(None, self.ALLOWED), choices.chosen('{"state": "a"}', self.ALLOWED)), ({}, {"state": "a"}))

    def test_a_wrong_value_is_refused_not_dropped(self):
        for wrong in ({"state": "c"}, {"state": ["a", "c"]}, {"state": {"a": 1}}, {"from": "someday"}, {"qty": "many"}, {"qty": "nan"}, {"qty": "1e999"}, {"who": ["X"]},
                      {"who": {"like": "%"}}, ["state"]):
            with self.subTest(wrong=wrong), self.assertRaises(frappe.ValidationError), patch.object(frappe, "throw", _throw):
                choices.chosen(wrong, self.ALLOWED)


def _throw(message, *_args, **_kwargs):
    raise frappe.ValidationError(message)


class Cards(unittest.TestCase):
    def test_member_label_and_due_like_the_page(self):
        def card(due=None, who=(), labels=(), done=0):
            return {"due_date": due and date.fromisoformat(due), "assignees": list(who), "labels": list(labels), "completed": done}

        found = lambda one, **chosen: cards.matches(one, me="me@x", today=date(2026, 12, 27), **chosen)  # noqa: E731
        late, today, tomorrow, later = (card(day) for day in ("2026-12-26", "2026-12-27", "2026-12-28", "2026-12-29"))
        self.assertEqual([found(one, due="overdue") for one in (late, today, tomorrow, later, card())], [True, False, False, False, False])
        self.assertEqual([found(one, due="soon") for one in (late, today, tomorrow, later, card())], [False, True, True, False, False])
        self.assertEqual([found(one, due="none") for one in (late, card(), card(done=1))], [False, True, True])
        self.assertFalse(found(card("2026-12-26", done=1), due="overdue"))
        mine, theirs, nobody = card(who=["me@x"]), card(who=["b@x"]), card()
        self.assertEqual([[found(one, member=who) for one in (mine, theirs, nobody)] for who in ("__me", "__none", "b@x")],
                         [[True, False, False], [False, False, True], [False, True, False]])
        self.assertEqual([found(one, label="L1") for one in (card(labels=["L1", "L2"]), card(labels=["L2"]))], [True, False])
        self.assertTrue(all(found(one) for one in (late, mine, nobody, card(done=1))))  # 没选就是整板


class Boards(unittest.TestCase):
    def test_a_job_queued_before_the_dialog_still_works(self):
        from pearnly_cowork.work import service as cowork
        from pearnly_erp_portal.work import service as erp

        data = {"cards": [{"name": name, "is_template": name == "T", "assignees": [], "labels": [], "due_date": None, "completed": 0} for name in "ABT"]}
        for service in (erp, cowork):
            with patch.object(service, "getdate", lambda: date(2026, 12, 27)), patch.object(frappe, "session", frappe._dict(user="me@x")):
                kept = lambda **chosen: [card["name"] for card in service._exported(data, chosen)]  # noqa: E731, B023
                self.assertEqual([kept(), kept(names=["A", "T"]), kept(names=None), kept(due="overdue")], [["A", "B"], ["A"], ["A", "B"], []])


    def test_what_is_chosen_reaches_the_board(self):
        # 接口函数这一层也要走到：它经 `_run` 转交，原来只收位置参数，选了条件就 500（12-27 流程跑出来的）
        from pearnly_cowork.work import api as cowork
        from pearnly_erp_portal.work import api as erp

        for api in (erp, cowork):
            seen = []
            with patch.object(api, "_", lambda text: text), patch.object(api.conflicts, "attempt", lambda function, *args: function(*args)), \
                    patch.object(api.service, "export_size", lambda board, **chosen: seen.append((board, chosen)) or 1), \
                    patch.object(api.service, "export", lambda board, **chosen: seen.append((board, chosen)) or b"X"), \
                    patch.object(frappe.utils, "today", lambda: "2026-12-27"):
                self.assertEqual((api.export_size("B", member="__me", due="soon"), api.export_file("B", label="L")["content"]), (1, b"X"))
            self.assertEqual(seen, [("B", {"member": "__me", "due": "soon"}), ("B", {"label": "L"})])


class CoworkCount(unittest.TestCase):
    def test_the_rows_shown_and_their_entries(self):
        from pearnly_cowork.stocktake import service

        rows = [("A", "W1", "matched"), ("B", "W1", "over"), ("C", "W2", "short"), ("D", "W2", "not_counted")]
        snapshot = {"count_mode": "scan", "items": [{"id": name, "warehouse": store} for name, store, _result in rows],
                    "summary": [{"item_id": name, "count_result": result} for name, _store, result in rows],
                    "entries": [{"item_id": name} for name in "ABBC"], "entry_total": 4}
        kept = lambda **chosen: "".join(row["id"] for row in service._narrowed(snapshot, **chosen)["items"])  # noqa: E731
        self.assertEqual([kept(), kept(only="uncounted"), kept(only="differences"), kept(warehouse="W2"), kept(only="differences", warehouse="W1")],
                         ["ABCD", "D", "BC", "CD", "B"])
        found = service._narrowed(snapshot, only="differences")
        self.assertEqual((found["entry_total"], len(found["entries"]), len(found["summary"])), (3, 3, 2))


class StockByProduct(unittest.TestCase):
    def test_the_quantity_is_compared_with_the_total_of_all_warehouses(self):
        from pearnly_erp_portal.inventory import stock

        asked = []
        rows = [{"product": name, "qty_on_hand": qty, "company_qty": 0, "min_stock": 0} for name, qty in
                (("P1", 6), ("P1", 6), ("P2", 11), ("P2", -11), ("P3", 3))]
        with patch.object(stock, "_overview_rows", lambda **query: asked.append(query) or rows), \
                patch.object(stock.guard, "cost_visible", lambda: False):
            found = lambda op, value: [row["product"] for row in stock._view_rows("product", qty_op=op, qty_value=value)]  # noqa: E731
            self.assertEqual([found(">", 10), found("=", 0), found(None, None)], [["P1"], ["P2"], ["P1", "P2", "P3"]])
        self.assertEqual([query.get("include_zero") for query in asked], [True, True, None])
        # 别的仓有货：没确立成本的零库存仓不把整件说成没确立
        rows[:] = [{"product": "P1", "qty_on_hand": qty, "company_qty": 6, "min_stock": 0, "cost_known": known, "value": value}
                   for qty, known, value in ((6, True, 60), (0, False, None))]
        with patch.object(stock, "_overview_rows", lambda **query: rows), patch.object(stock.guard, "cost_visible", lambda: True):
            found = stock._view_rows("product", qty_op=">", qty_value=3)
        self.assertEqual([(row["qty_on_hand"], row["value"], row["unit_cost"]) for row in found], [(6.0, 60.0, 10.0)])
        self.assertTrue(all("qty_op" not in query for query in asked))


class Documents(unittest.TestCase):
    def test_read_in_batches_in_the_order_of_the_list(self):
        from pearnly_erp_portal.masters import document_export

        field = lambda name, kind="Data", virtual=0: frappe._dict(fieldname=name, fieldtype=kind, is_virtual=virtual)  # noqa: E731
        metas = {"Doc": [field("title"), field("total", "Currency"), field("paid", "Check"), field("lines", "Table"), field("s", "Section Break"),
                         field("word", "Select", 1)], "Line": [field("qty", "Float")]}
        asked = []

        def get_all(doctype, filters, fields, **_kwargs):
            asked.append((doctype, tuple(fields)))
            if doctype == "Doc":  # 库里回来的次序与列表不同；D2 在取的途中没了
                return [frappe._dict(name=name, title=name, total=None, paid=None) for name in sorted(filters["name"][1]) if name != "D2"]
            return [frappe._dict(name=f"{parent}-{n}", parent=parent, qty=n) for parent in filters["parent"][1] for n in (1, 2)]

        with patch.object(document_export, "CHUNK", 2), patch.object(frappe, "get_meta", lambda name: frappe._dict(fields=metas[name])), \
                patch.object(frappe, "get_all", get_all):
            found = list(document_export.documents("Doc", ["D3", "D1", "D2", "D4"], {"lines": "Line"}))
        self.assertEqual([doc.name for doc in found], ["D3", "D1", "D4"])
        self.assertEqual([[line.qty for line in doc.lines] for doc in found], [[1, 2]] * 3)
        self.assertEqual((found[0].total, found[0].paid), (0.0, 0))
        self.assertEqual(asked, [("Doc", ("name", "title", "total", "paid")), ("Line", ("name", "parent", "qty"))] * 2)


if __name__ == "__main__":
    unittest.main()
