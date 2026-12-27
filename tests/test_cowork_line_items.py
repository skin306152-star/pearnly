"""Cowork LINE 识别后按行追问存货对照（11-06 按行选物料与库存，评估 2026-11-06 第 15 节 C7）。不连库、不依赖 Frappe：

- 识别完有定不了的行：出卡前先发一条提问（新物料列全、四个按钮）；没有就不问（11-19 起一张一张、问完接什么由 `line.ask` 编排，
  见 tests/test_cowork_line_ask.py；这里只看一张票的题与记答）；
- 全部新建存货 / 全部记费用：一次记进账套记忆，这一张问完（不回「已保存」，接着由 `line.ask` 问判定剩下的题、出卡）；
- 逐项：一项一问，「选已有存货」打字找（库存品与非库存品），点序号记下；旧按钮、别的项的按钮不生效；
- 取消：回「取消」状态、不记任何选择（这张票照卡片「取消」处理在 `line.ask`）；
- 多仓账套还没记过默认仓（推送侧在行后面跟一项仓库，11-08）：行问完 / 点了「全部…」接着问一次仓，点一个记成默认仓；
- 答过的结果交回卡片列出（行名 → 选的值）。
"""
import json
import sys
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "pearnly_cowork"))
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))


class _Error(Exception):
    pass


def _stub_frappe():
    frappe = types.ModuleType("frappe")
    frappe._ = lambda text, *a, **k: text.rsplit(".", 1)[-1] if text.startswith(("cowork.", "express.item.negallow.")) else text  # 键 → 末段，按钮 20 字内
    frappe.ValidationError = _Error
    frappe.PermissionError = _Error
    frappe.clear_messages = lambda: None
    frappe.db = types.SimpleNamespace(rollback=lambda: None, commit=lambda: None)
    return frappe


YES, NO = "yes", "no"  # 「允许负库存」两个按钮（替身翻译取键的末段）


class LineItemsTest(unittest.TestCase):
    def setUp(self):
        self.saved, self.replies, self.session = [], [], {}
        self.needed = {"H1": [{"kind": "item", "subject": "purchase|t|box", "label": "Box", "expense": True},
                              {"kind": "item", "subject": "purchase|t|bag", "label": "Bag", "expense": True},
                              {"kind": "account", "subject": "purchase|t", "label": "Shop"},
                              {"kind": "item", "subject": "purchase|t|ice", "label": "Ice", "expense": False}],
                       "H2": [{"kind": "item", "subject": "purchase|t|cup", "label": "Cup", "expense": True}],
                       "H3": [],
                       "H4": [{"kind": "item", "subject": "purchase|t|box", "label": "Box", "expense": True},
                              {"kind": "location", "subject": "*", "label": "",
                               "options": [{"code": "01", "name": "Main"}, {"code": "30", "name": "Branch"}]}]}
        self.payload = {}
        flow = types.ModuleType("pearnly_cowork.line.flow")
        self.products = [{"code": "ICE01", "name": "Ice cube"}, {"code": "FRT01", "name": "Freight"}]
        # 推送侧（钩子 ``cowork_line_items`` → `push.application.line_items`）的替身
        side = types.SimpleNamespace(
            rows=lambda history: [{"subject": row["subject"], "label": row["label"],
                                   **({"preselect": row["preselect"]} if row.get("preselect") else {}),
                                   **({"no_negallow": True} if row.get("no_negallow") else {})}
                                  for row in self.needed[history] if row["kind"] == "item" and row.get("expense")]
            + [row for row in self.needed[history] if row["kind"] == "location"],
            title=lambda history: "Shop · IV" + history,
            save=lambda history, items: self.saved.append((history, items)),
            search=self.find)
        line = types.SimpleNamespace(reply=lambda token, messages: self.replies.append(messages))  # 不该再自己回话
        core = types.ModuleType("pearnly_core")
        core.__path__ = [str(ROOT / "apps/pearnly_core/pearnly_core")]  # 其余子模块（共用写账规则）照真的读
        core.line = line
        frappe = _stub_frappe()
        frappe.get_hooks = lambda name: ["side"] if name == "cowork_line_items" else []
        frappe.get_attr = lambda path: getattr(side, path.rsplit(".", 1)[-1])
        modules = {"frappe": frappe, "pearnly_core": core, "pearnly_core.line": line, "pearnly_cowork.line.flow": flow}
        self.previous = {name: sys.modules.get(name) for name in [*modules, "pearnly_cowork.line.items",
                                                                   "pearnly_cowork.line",
                                                                   "pearnly_core.express_rules"]}
        sys.modules.update(modules)
        package = types.ModuleType("pearnly_cowork.line")
        package.__path__ = [str(ROOT / "apps/pearnly_cowork/pearnly_cowork/line")]
        package.flow = flow
        sys.modules["pearnly_cowork.line"] = package
        sys.modules.pop("pearnly_cowork.line.items", None)
        import importlib

        self.items = importlib.import_module("pearnly_cowork.line.items")
        self.addCleanup(self._restore)

    def _restore(self):
        for name, module in self.previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def labels(self, message):
        return [row["action"]["label"] for row in message["quickReply"]["items"]]

    def tap(self, message, label):
        """点一个按钮：回 (状态, 最后一条消息或 None)；会话载荷照真实那样每步存回再读（JSON 往返）。"""
        data = next(row["action"]["data"] for row in message["quickReply"]["items"] if row["action"]["label"] == label)
        status, messages = self.items.answer(self.payload, data)
        self.payload = json.loads(json.dumps(self.payload))
        return status, (messages[-1] if messages else None)

    def test_a_card_gets_one_question_listing_the_new_items_and_a_document_without_rows_is_not_asked(self):
        first = self.items.start(self.payload, "H1")
        self.assertEqual(first["text"].splitlines(), ["choice.why.item_expense", "Shop · IVH1", "choice.ask.item", "new", "1. Box", "2. Bag"])
        self.assertEqual(self.labels(first), ["allNew", "allExpense",
                                              "each", "Cancel"])
        self.assertIsNone(self.items.start({}, "H3"))  # 没有要问的行：不问
        status, reply = self.tap(first, "allExpense")
        self.assertEqual(self.saved, [("H1", [{"kind": "item", "subject": "purchase|t|box", "value": "__expense__", "label": "Box"},
                                              {"kind": "item", "subject": "purchase|t|bag", "value": "__expense__", "label": "Bag"}])])
        self.assertEqual((status, reply), (self.items.DONE, None))  # 问完：不回「已保存」，由 line.ask 接着问 / 出卡
        self.assertEqual(self.items.finish(self.payload), [{"label": "Box", "value": "expenseLine"},
                                                           {"label": "Bag", "value": "expenseLine"}])
        self.assertNotIn("items", self.payload)
        nxt = self.items.start(self.payload, "H2")
        self.assertEqual(nxt["text"].splitlines()[-1], "1. Cup")
        self.tap(nxt, "allNew")
        self.assertEqual(self.saved[-1], ("H2", [{"kind": "item", "subject": "purchase|t|cup", "value": "__new__", "label": "Cup"}]))
        self.assertEqual(self.replies, [])  # 回话都由 line.ask 发

    def test_the_recommended_button_comes_first_and_is_not_chosen(self):
        """12-04：按行推荐（推送侧经共用分派给的 ``preselect``，同卡片存货对照题）的按钮排第一，只是推荐、点了才算。每行推荐一样时
        排那个「全部…」，不一样时排「逐项选择」，有的行没推荐不改顺序（同 `write_precheck.line_ask` 的推荐标法：排第一，不另加字）。"""
        self.needed["H5"] = [{"kind": "item", "subject": "purchase|t|fee", "label": "ค่าขนส่ง", "expense": True,
                              "preselect": "__expense__"},
                             {"kind": "item", "subject": "purchase|t|oil", "label": "ดีเซล", "expense": True,
                              "preselect": "__expense__"}]
        first = self.items.start(self.payload, "H5")
        self.assertEqual(self.labels(first), ["allExpense", "allNew", "each", "Cancel"])
        self.assertEqual(self.saved, [])  # 没点：什么都不记
        _status, row = self.tap(first, "each")
        self.assertEqual(self.labels(row), ["expenseLine", "newOne", "pick", "Cancel"])
        self.items.finish(self.payload)
        self.needed["H6"] = [dict(self.needed["H5"][0]), {**self.needed["H5"][1], "preselect": "__new__"}]
        self.assertEqual(self.labels(self.items.start({}, "H6")), ["each", "allNew", "allExpense", "Cancel"])
        self.needed["H7"] = [dict(self.needed["H5"][0]), {**self.needed["H5"][1], "preselect": ""}]
        self.assertEqual(self.labels(self.items.start({}, "H7")), ["allNew", "allExpense", "each", "Cancel"])

    def find(self, history, text, limit, line=None):
        self.searched_for = line
        return [row for row in self.products if text.casefold() in (row["code"] + row["name"]).casefold()][:limit]

    def test_a_search_says_which_line_it_is_for(self):
        """12-23：行上写明只记账的行只找非库存品：列候选与打字找都把这一行交给推送侧（`push.application.line_items.search`）。"""
        _status, row = self.tap(self.items.start(self.payload, "H1"), "each")
        self.tap(row, "pick")
        self.assertEqual(self.searched_for, self.payload[self.items.ASKING]["rows"][0])
        self.searched_for = None
        self.items.search(self.payload, "ice")
        self.assertEqual(self.searched_for, self.payload[self.items.ASKING]["rows"][0])

    def test_one_by_one_with_a_typed_search_and_stale_buttons(self):
        first = self.items.start(self.payload, "H1")
        _status, row = self.tap(first, "each")
        self.assertEqual(row["text"], "choice.why.item_expense\nShop · IVH1\nchoice.ask.item\n1/2 · Box")  # 逐项那条也写明哪张票、问什么（12-16）
        self.assertEqual(self.labels(row), ["newOne", "expenseLine",
                                            "pick", "Cancel"])
        status, stale = self.tap(first, "allNew")  # 整张的按钮已经不是当前这一步
        self.assertEqual((status, stale["text"]), (self.items.STALE, "This option is no longer current"))
        self.tap(row, "pick")
        found = self.items.search(self.payload, "zzz")
        self.assertEqual(found[0]["text"], "No match for “{0}”".format("zzz"))
        found = self.items.search(self.payload, "ice")[-1]
        self.assertEqual(found["text"].splitlines()[1:], ["1. ICE01 Ice cube"])
        # 抬头「找到 N 个物料」，不是账套搜索那一条（12-17 真机同类：部门搜索写成「个账套」，用户 12-18 同意一起改）
        self.assertEqual(found["text"].splitlines()[0], "Found 1 items. Tap the number to choose:")
        status, nxt = self.tap(found, "1")
        self.assertEqual(self.saved[-1][1][0]["value"], "ICE01")
        self.assertEqual(nxt["text"], "choice.why.item_expense\nShop · IVH1\nchoice.ask.item\n2/2 · Bag")
        self.assertIsNone(self.items.search(self.payload, "ice"))  # 不在选已有存货这一步：交给别的处理
        status, stale = self.tap(row, "newOne")  # 第 1 项的旧按钮：不生效
        self.assertEqual(stale["text"], "This option is no longer current")
        status, done = self.tap(nxt, "expenseLine")
        self.assertEqual(self.saved[-1][1][0], {"kind": "item", "subject": "purchase|t|bag", "value": "__expense__", "label": "Bag"})
        self.assertEqual((status, done), (self.items.DONE, None))
        self.assertEqual(self.items.finish(self.payload), [{"label": "Box", "value": "ICE01 Ice cube"},
                                                           {"label": "Bag", "value": "expenseLine"}])

    def test_items_found_only_by_forgiving_a_letter_are_said_to_be_similar(self):
        """12-27 D-137：「选已有物料」搜到的都是错一个字才对上的，上面写明；有真对得上的不写。"""
        self.items.start(self.payload, "H1")
        _status, row = self.tap(self.items.start(self.payload, "H1"), "each")
        self.tap(row, "pick")
        self.find = lambda _history, txt, *_rest: [{"code": "PP01", "name": "Copy paper", **({"similar": True} if txt == "copypapr" else {})}]
        with unittest.mock.patch.object(self.items, "_side", lambda _name: self.find):
            self.assertEqual(self.items.search(self.payload, "copypapr")[-1]["text"].splitlines()[0], "No exact match. Similar names:")
            self.assertNotIn("Similar names", self.items.search(self.payload, "paper")[-1]["text"])
            self.assertNotIn("Similar names", self.items.search(self.payload, "papers " + "x" * 80)[-1]["text"])  # 只按搜索那一步说的算（D-141）

    def test_a_search_left_for_new_does_not_carry_to_the_next_row(self):
        """12-18：在「选已有」搜过再改点「新建」：搜索那一步收起，问完允许负库存到下一行时打的数字不认成上一行搜到的第几件。"""
        first = self.items.start(self.payload, "H1")
        _status, row = self.tap(first, "each")
        self.tap(row, "pick")
        self.items.search(self.payload, "ice")
        _status, stale = self.tap(row, "newOne")  # 列过一组之后，之前那条上的按钮已失效（12-23 D-42）
        self.assertEqual(stale["text"], "This option is no longer current")
        row = self.items.search(self.payload, "zzz")[-1]  # 没找到：这一行的题重新出，按钮是新的
        _status, neg = self.tap(row, "newOne")
        _status, nxt = self.tap(neg, NO)
        self.assertEqual(nxt["text"].splitlines()[-1], "2/2 · Bag")
        self.assertIsNone(self.items.typed(self.payload, "1"))
        self.assertIsNone(self.items.search(self.payload, "ice"))

    def test_cancel_stops_this_document_and_records_nothing(self):
        first = self.items.start(self.payload, "H1")
        status, reply = self.tap(first, "Cancel")
        self.assertEqual((status, reply, self.saved), (self.items.CANCELLED, None, []))
        self.assertEqual(self.items.finish(self.payload), [])
        self.assertNotIn("items", self.payload)

    def test_a_multi_warehouse_book_asks_the_warehouse_once_after_the_lines(self):
        first = self.items.start(self.payload, "H4")
        self.assertEqual(first["text"].splitlines(), ["choice.why.item_expense", "Shop · IVH4", "choice.ask.item", "new", "1. Box"])  # 仓库不进新物料清单
        _status, neg = self.tap(first, "allNew")
        self.assertEqual(neg["text"].splitlines(), ["Shop · IVH4", "express.item.negallow", "Box"])  # 新建的先问允许负库存
        _status, ask = self.tap(neg, NO)
        self.assertEqual(ask["text"].splitlines(), ["choice.why.location", "Shop · IVH4", "choice.ask.location", "1. 01 Main", "2. 30 Branch"])
        self.assertEqual(self.labels(ask), ["01 Main", "30 Branch", "Cancel"])
        status, done = self.tap(ask, "30 Branch")
        self.assertEqual(self.saved[-2], ("H4", [{"kind": "negallow", "subject": "purchase|t|box", "value": "N", "label": "Box"}]))
        self.assertEqual(self.saved[-1], ("H4", [{"kind": "location", "subject": "*", "value": "30", "label": ""}]))
        self.assertEqual((status, done), (self.items.DONE, None))
        self.assertEqual(self.items.finish(self.payload), [{"label": "Box", "value": "newOne"},
                                                           {"label": "Warehouse", "value": "30 Branch"}])

    def test_a_new_item_is_asked_allow_negative_stock_once_per_name_in_the_session(self):
        """12-17：选了新建存货接着问「允许负库存」（是 = 记 Y，否 = 记 N、不写）；同一会话里后面的票同名照记、不再问；旧按钮不生效。"""
        first = self.items.start(self.payload, "H1")
        _status, row = self.tap(first, "each")
        _status, neg = self.tap(row, "newOne")
        self.assertEqual(neg["text"].splitlines(), ["Shop · IVH1", "express.item.negallow", "Box"])
        self.assertEqual(self.labels(neg), [YES, NO, "Cancel"])
        status, stale = self.tap(row, "expenseLine")  # 物料题的旧按钮：不生效
        self.assertEqual(stale["text"], "This option is no longer current")
        status, nxt = self.tap(neg, YES)
        self.assertEqual(self.saved[-1], ("H1", [{"kind": "negallow", "subject": "purchase|t|box", "value": "Y", "label": "Box"}]))
        self.assertEqual(nxt["text"].splitlines()[-1], "2/2 · Bag")
        status, stale = self.tap(neg, NO)  # 答过的那一题：不生效
        self.assertEqual(stale["text"], "This option is no longer current")
        status, done = self.tap(nxt, "expenseLine")
        self.assertEqual(status, self.items.DONE)
        self.assertEqual(self.items.finish(self.payload)[:2], [{"label": "Box", "value": "newOne"},
                                                               {"label": "Box", "value": "express.item.negallow"}])
        # 同一会话的下一张票：Box 同名照记 Y、不问；Cup 没答过要问
        self.needed["H8"] = [{"kind": "item", "subject": "purchase|u|box", "label": "Box", "expense": True},
                             {"kind": "item", "subject": "purchase|u|cup", "label": "Cup", "expense": True}]
        first = self.items.start(self.payload, "H8")
        _status, neg = self.tap(first, "allNew")
        self.assertIn({"kind": "negallow", "subject": "purchase|u|box", "value": "Y", "label": "Box"},
                      [item for _h, items in self.saved for item in items])
        self.assertEqual(neg["text"].splitlines(), ["Shop · IVH8", "express.item.negallow", "Cup"])
        status, done = self.tap(neg, NO)
        self.assertEqual((status, done), (self.items.DONE, None))
        self.assertEqual(self.saved[-1][1], [{"kind": "negallow", "subject": "purchase|u|cup", "value": "N", "label": "Cup"}])

    def test_a_new_service_item_is_not_asked_allow_negative_stock(self):
        """12-19 真机 B6：题上标了 ``no_negallow``（销售服务行，新建的是非库存服务品）的行选了新建，不接着问「允许负库存」，直接下一行；
        「全部新建」也只给其余存货行问。"""
        self.needed["H9"] = [{"kind": "item", "subject": "sales|t|install", "label": "Install", "expense": True, "no_negallow": True},
                             {"kind": "item", "subject": "sales|t|box", "label": "Box", "expense": True}]
        first = self.items.start(self.payload, "H9")
        _status, row = self.tap(first, "each")
        status, nxt = self.tap(row, "newOne")
        self.assertEqual(self.saved[-1], ("H9", [{"kind": "item", "subject": "sales|t|install", "value": "__new__", "label": "Install"}]))
        self.assertEqual(nxt["text"].splitlines()[-1], "2/2 · Box")  # 不问允许负库存，直接下一行
        _status, neg = self.tap(nxt, "newOne")
        self.assertEqual(neg["text"].splitlines(), ["Shop · IVH9", "express.item.negallow", "Box"])  # 存货行照问
        self.items.finish(self.payload)
        self.needed["H10"] = [{"kind": "item", "subject": "sales|u|install", "label": "Install", "expense": True, "no_negallow": True},
                              {"kind": "item", "subject": "sales|u|cup", "label": "Cup", "expense": True}]
        first = self.items.start(self.payload, "H10")
        _status, neg = self.tap(first, "allNew")
        self.assertEqual(neg["text"].splitlines(), ["Shop · IVH10", "express.item.negallow", "Cup"])
        status, done = self.tap(neg, NO)
        self.assertEqual((status, done), (self.items.DONE, None))
        asked = [item["subject"] for _h, items in self.saved for item in items if item["kind"] == "negallow"]
        self.assertNotIn("sales|t|install", asked)
        self.assertNotIn("sales|u|install", asked)

    def test_one_by_one_reaches_the_warehouse_question_last(self):
        first = self.items.start(self.payload, "H4")
        _status, row = self.tap(first, "each")
        self.assertEqual(row["text"], "choice.why.item_expense\nShop · IVH4\nchoice.ask.item\n1/1 · Box")
        _status, ask = self.tap(row, "expenseLine")
        self.assertEqual(ask["text"].splitlines()[:3], ["choice.why.location", "Shop · IVH4", "choice.ask.location"])
        _status, stale = self.tap(row, "newOne")  # 物料那一项的旧按钮：不生效
        self.assertEqual(stale["text"], "This option is no longer current")
        self.tap(ask, "01 Main")
        self.assertEqual(self.saved[-1][1], [{"kind": "location", "subject": "*", "value": "01", "label": ""}])


    def test_pick_lists_up_to_twelve_items_and_asks_to_type_from_thirteen(self):
        """12-18「超过 12 个才让输入匹配」：点「选已有存货」先取 13 件判多少，不超过 12 件直接列序号按钮，13 件起才请打字。"""
        self.products = [{"code": f"P{n:02d}", "name": f"Item {n:02d}"} for n in range(1, 13)]
        first = self.items.start(self.payload, "H2")
        _status, row = self.tap(first, "each")
        _status, listed = self.tap(row, "pick")
        self.assertEqual(listed["text"].splitlines()[:2], ["Choose the item", "1. P01 Item 01"])
        self.assertNotIn("Type the item name or code to find it", listed["text"])
        self.assertEqual(self.labels(listed), [str(n) for n in range(1, 13)] + ["Cancel"])
        typing = json.loads(json.dumps(self.payload))
        self.assertEqual(self.items.typed(typing, "12"), (self.items.DONE, []))  # 列着序号时打数字＝点那个
        self.assertEqual(self.saved.pop()[1][0]["value"], "P12")
        _status, done = self.tap(listed, "12")
        self.assertEqual(self.saved[-1][1][0]["value"], "P12")
        self.items.finish(self.payload)
        self.products.append({"code": "P13", "name": "Item 13"})
        first = self.items.start(self.payload, "H2")
        _status, row = self.tap(first, "each")
        _status, prompt = self.tap(row, "pick")
        self.assertEqual(prompt["text"].splitlines(), ["Choose the item", "Type the item name or code to find it"])
        self.assertEqual(self.labels(prompt), ["Cancel"])
        found = self.items.search(self.payload, "13")[-1]
        self.assertEqual(found["text"].splitlines()[1:], ["1. P13 Item 13"])

    def test_more_than_twelve_warehouses_are_found_by_name_or_code(self):
        """12-18：仓多于 12 个原来按钮只给前 12 个、第 13 个以后只能打编号；改成请打仓库名称或编号找，找到的列序号按钮。"""
        places = [{"code": f"{n:02d}", "name": f"Store {n:02d}"} for n in range(1, 14)]
        self.needed["H8"] = [{"kind": "item", "subject": "purchase|t|box", "label": "Box", "expense": True},
                             {"kind": "location", "subject": "*", "label": "", "options": places}]
        _status, neg = self.tap(self.items.start(self.payload, "H8"), "allNew")
        _status, ask = self.tap(neg, NO)  # 新建的先问允许负库存（12-17）
        self.assertEqual(ask["text"].splitlines(), ["choice.why.location", "Shop · IVH8", "choice.ask.location",
                                                    "Type the warehouse name or code to find it"])
        self.assertEqual(self.labels(ask), ["Cancel"])
        self.assertIsNone(self.items.typed(self.payload, "13"))  # 没列序号：打的数字是编号，交给找
        found = self.items.search(self.payload, "13")[-1]
        self.assertEqual(found["text"].splitlines()[1:], ["1. 13 Store 13"])
        self.payload = json.loads(json.dumps(self.payload))
        by_name = self.items.search(self.payload, "store 1")[-1]  # 名称也认：Store 10–13，编码 01 的也列、排在最后
        self.assertEqual(self.labels(by_name), ["1", "2", "3", "4", "5", "Cancel"])
        self.payload = json.loads(json.dumps(self.payload))
        status, done = self.tap(by_name, "4")
        self.assertEqual(self.saved[-1][1], [{"kind": "location", "subject": "*", "value": "13", "label": ""}])
        self.assertEqual((status, done), (self.items.DONE, None))
        self.needed["H9"] = [dict(self.needed["H8"][0]), {**self.needed["H8"][1], "options": places[:12]}]
        self.items.finish(self.payload)
        _status, twelve = self.tap(self.items.start(self.payload, "H9"), "allNew")  # 「Box」的允许负库存上一张答过，不再问
        self.assertEqual(len(self.labels(twelve)), 13)  # 正好 12 个：照旧全列按钮
        self.assertNotIn("find it", twelve["text"])


if __name__ == "__main__":
    unittest.main()
