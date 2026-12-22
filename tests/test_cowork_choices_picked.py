"""Cowork 提交弹窗：选了物料、还没点「保存」，按它当场再判一次（W8，`push.application.service.choices_picked`）。不连库、不载整个推送服务：
从源文件里取这一个函数，判定换成替身；真的写账规则怎么出仓库、科目题由 `test_cowork_express_choices` 与流程 `cowork.intake.submit-item-follow` 守。
"""
import ast
import contextlib
import json
import types
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py"
ITEM = {"kind": "item", "subject": "purchase|x|led", "label": "LED"}
OTHER = {"kind": "item", "subject": "purchase|x|wire", "label": "Wire"}
PLACE = {"kind": "location", "subject": "purchase|x|led", "label": "LED"}


class Refused(Exception):
    pass


class Picked(unittest.TestCase):
    def setUp(self):
        self.assumed, self.seen = None, []
        self.first = {"needed": [ITEM, OTHER], "options": {"products": [1]}}
        self.after = {"needed": [OTHER, PLACE], "options": {"accounts": [2]}}

        @contextlib.contextmanager
        def assuming(values):
            self.assumed = values
            try:
                yield
            finally:
                self.assumed = None

        def choices_view(*args):
            self.seen.append(self.assumed)
            return self.after if self.assumed else self.first

        def throw(message):
            raise Refused(message)

        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "choices_picked")
        scope = {"json": json, "_": str, "frappe": types.SimpleNamespace(throw=throw), "choices_view": choices_view,
                 "choice_store": types.SimpleNamespace(assuming=assuming)}
        exec(compile(ast.Module([node], []), str(SOURCE), "exec"), scope)
        self.ask = lambda picked: scope["choices_picked"]("H1", "C1", "K", None, picked)

    def test_the_picked_item_stays_and_what_it_brings_up_is_added(self):
        found = self.ask(json.dumps([{"kind": "item", "subject": ITEM["subject"], "value": "P1"}]))
        self.assertEqual(found["needed"], [ITEM, OTHER, PLACE])
        self.assertEqual(found["options"], {"products": [1], "accounts": [2]})
        self.assertEqual(self.seen, [None, {"item": {ITEM["subject"]: "P1"}}])
        self.assertIsNone(self.assumed)

    def test_only_item_questions_of_this_ticket_count_and_a_book_still_being_read_changes_nothing(self):
        for picked in ([{"kind": "item", "subject": "elsewhere", "value": "P1"}], [{"kind": "party", "subject": ITEM["subject"], "value": "S1"}],
                       [{"kind": "item", "subject": ITEM["subject"], "value": " "}], ["x"]):
            with self.subTest(picked=picked):
                self.assertIs(self.ask(picked), self.first)
        self.after = {**self.after, "wait": {"state": "reading"}}
        self.assertIs(self.ask([{"kind": "item", "subject": ITEM["subject"], "value": "P1"}]), self.first)

    def test_a_malformed_or_oversized_list_is_refused(self):
        for picked in ({"kind": "item"}, [{}] * 201):
            with self.assertRaises(Refused):
                self.ask(picked)


if __name__ == "__main__":
    unittest.main()
