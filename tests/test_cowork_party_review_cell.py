"""Cowork 复核页「客户编号 / 供应商编号」那一格（同税号几个对方档，12-14 每批必选），销售、采购两个方向（12-15 主会话：采购方向逐入口补用例）。

- `push/application/service.party_field`：判定里有对方那一题（带这张票的键）→ 候选、空值（必填）、并题键；已答过（``party_review``）→ 带上答案；
  不是这种情形回空。两个方向同样。
- `push/application/service.apply_party`：同一批里同一题（并题键）的每张票记上这个答案，记在各自的键（`party_document_subject`）上；
  别的题、别的方向的票不记。两个方向同样。
- 页面：那一格的题目按并题键的方向换成「客户编号」或「供应商编号」。

不连库：从 service.py 按函数名取出源码，在替身环境里执行（同 `test_cowork_any_set_catalog.py` 的取法）。

    python3 tests/test_cowork_party_review_cell.py
"""
import ast
import json
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
SERVICE = ROOT / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py"
UPLOAD = ROOT / "apps/pearnly_cowork/pearnly_cowork/public/desk/intake-upload.js"

from pearnly_core.express_rules.push import choices as C  # noqa: E402

TAX = "0100000000001"


def _functions(*names):
    source = SERVICE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    return "\n\n".join(ast.get_source_segment(source, node) for node in tree.body
                       if isinstance(node, ast.FunctionDef) and node.name in names)


class Thrown(Exception):
    pass


def _namespace(tickets, saved):
    """apply_party 用到的几样：权限、读票、取主页字段、记答案（记下调用）。"""
    def save_choices(name, connection, account_set_key, answer):
        saved.append((name, connection, account_set_key, answer))
        return {"saved": len(answer)}

    def throw(message, *_a):
        raise Thrown(message)

    return {"json": json, "scope": types.SimpleNamespace(require=lambda *_a: None),
            "frappe": types.SimpleNamespace(throw=throw), "_": lambda text: text,
            "storage": types.SimpleNamespace(read=lambda name: tickets[name]),
            "primary_page_fields": lambda pages: pages[0]["fields"], "save_choices": save_choices}


def ticket(name, direction, number, branch_text=""):
    side = "buyer" if direction == "sales" else "seller"
    fields = {"direction": direction, f"{side}_tax": TAX, f"{side}_name": "Sample Mart", "invoice_number": number,
              f"{side}_branch_text": branch_text}
    return types.SimpleNamespace(name=name, pages=json.dumps([{"fields": fields}])), fields


class PartyField(unittest.TestCase):
    def setUp(self):
        self.ns = {}
        exec(_functions("party_field"), self.ns)  # noqa: S102 - 只执行本仓库自己的源码片段

    def test_both_directions_ask_with_candidates_and_an_empty_required_value(self):
        for direction, codes in (("sales", ("C-1", "C-2")), ("purchase", ("S-1", "S-2"))):
            with self.subTest(direction):
                _t, fields = ticket("H1", direction, "IV-1")
                group, own = C.party_group_subject(fields, direction), C.party_document_subject(fields, direction)
                decision = {"needed": [{"kind": "party", "subject": group, "record_subject": own,
                                        "options": [{"code": code, "name": "Sample Mart"} for code in codes]}]}
                field = self.ns["party_field"](decision)
                self.assertEqual((field["subject"], field["record_subject"], field["value"]), (group, own, ""))
                self.assertEqual([row["code"] for row in field["options"]], list(codes))
                self.assertTrue(field["subject"].startswith(direction + "|"))

    def test_both_directions_show_the_answer_already_given(self):
        for direction, code in (("sales", "C-2"), ("purchase", "S-2")):
            with self.subTest(direction):
                _t, fields = ticket("H1", direction, "IV-1")
                review = {"group": C.party_group_subject(fields, direction),
                          "subject": C.party_document_subject(fields, direction), "value": code,
                          "options": [{"code": code, "name": "Sample Mart"}]}
                field = self.ns["party_field"]({"party_review": review})
                self.assertEqual((field["value"], field["record_subject"]), (code, review["subject"]))

    def test_nothing_when_no_several_records_question(self):
        self.assertEqual(self.ns["party_field"]({"needed": [{"kind": "party", "subject": "purchase|x"}]}), {})
        self.assertEqual(self.ns["party_field"]({}), {})


class ApplyParty(unittest.TestCase):
    def run_apply(self, tickets, subject, value):
        saved = []
        ns = _namespace(tickets, saved)
        exec(_functions("apply_party"), ns)  # noqa: S102
        return ns["apply_party"](json.dumps(list(tickets)), "CONN", "SET1", subject, value), saved

    def test_the_answer_is_kept_on_each_ticket_of_the_same_question_in_both_directions(self):
        for direction, value in (("sales", "C-2"), ("purchase", "S-2")):
            with self.subTest(direction):
                other = "purchase" if direction == "sales" else "sales"
                a, fa = ticket("H1", direction, "IV-1")
                b, fb = ticket("H2", direction, "IV-2")
                c, _fc = ticket("H3", direction, "IV-3", branch_text="สาขาที่ 2")   # 同税号另一组（票面分店原文不同）
                d, _fd = ticket("H4", other, "IV-4")                                  # 另一个方向
                subject = C.party_group_subject(fa, direction)
                got, saved = self.run_apply({"H1": a, "H2": b, "H3": c, "H4": d}, subject, value)
                self.assertEqual(got, {"saved": 2})
                self.assertEqual([(name, answer) for name, _c, _k, answer in saved],
                                 [("H1", [{"kind": "party", "subject": C.party_document_subject(C.ticket_fields(fa, "H1"), direction), "value": value}]),
                                  ("H2", [{"kind": "party", "subject": C.party_document_subject(C.ticket_fields(fb, "H2"), direction), "value": value}])])

    def test_a_bad_request_is_refused(self):
        a, _fa = ticket("H1", "purchase", "IV-1")
        with self.assertRaises(Thrown):
            self.run_apply({"H1": a}, "", "S-1")


class PageLabel(unittest.TestCase):
    def test_the_cell_title_follows_the_direction_of_the_question(self):
        source = UPLOAD.read_text(encoding="utf-8")
        self.assertIn('const sales = String(view.party.subject || view.party.record_subject || "").startsWith("sales|");', source)
        self.assertIn('form.set_df_property("party_code", "label", __(`cowork.choice.${sales ? "customer" : "supplier"}`));', source)
        self.assertIn('form.set_df_property("party_code", "reqd", view.party.value ? 0 : 1);', source)


if __name__ == "__main__":
    unittest.main()
