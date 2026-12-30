"""写账前置判定（`pearnly_core.write_precheck`，多产品共用，纯函数）：卡片的分组、跨单去重、三种状态、答案展开、留下的单，
以及没有记忆时的预选规则；共用包不导入 Frappe 和任何产品。评估 `docs/work/2026-11-04-precheck-card.md`。

    python3 tests/test_write_precheck.py
"""
import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.write_precheck import contracts as c  # noqa: E402
from pearnly_core.write_precheck import preselect as p  # noqa: E402

PACKAGE = ROOT / "apps/pearnly_core/pearnly_core/write_precheck"
PRODUCTS = ("frappe", "pearnly_cowork", "pearnly_erp_portal", "pearnly_dms", "pearnly_control")
# tax_documents.amounts：票面金额与税号的共用纯函数（只依赖标准库）；复核卡的校验（`review.py`）照它算税号校验位与金额
# line_ui.labels：LINE 快捷回复序号标签的共用纯函数（只依赖标准库）；LINE 出题器（`line_ask.py`）照它截按钮名
SHARED = ("pearnly_core.write_precheck", "pearnly_core.express_rules", "pearnly_core.tax_documents", "pearnly_core.line_ui", "pearnly_core.desk.text_search", "pearnly_core.desk",
          "pearnly_core.transaction")  # desk：打几个词怎么算（纯规则，12-22）；transaction：撞锁整笔重来的共用件（D-184）
# line_backend：LINE 出题器在站点上用的取卡 / 记答 / 搜索（转调 ``api`` / ``products``）
FRAMEWORK_LAYER = ("api.py", "products.py", "line_backend.py", "peek.py", "choice_pages.py")  # peek：只看开关（frappe.local 上的标与回滚）
STDLIB = {"__future__", "collections", "contextlib", "sys", "datetime", "decimal", "hashlib", "inspect", "json", "re", "secrets", "typing", "unicodedata", "zlib",
          "urllib.parse"}

TARGET = {"connection": "C1", "connection_title": "Office", "account_set": "T9", "account_set_title": "2026"}


def doc(doc_id, *items, **extra):
    return {"doc_id": doc_id, "target": TARGET, "items": list(items), **extra}


def party(subject="purchase|0105556000001|00000|abc", value="", source="", direction="purchase"):
    return {"kind": "party", "subject": subject, "label": "ABC", "value": value, "source": source,
            "direction": direction, "options": [{"code": "__new__"}, {"code": "S001"}, {"code": "S002"}]}


def account(subject="purchase|0105556000001", value="", source=""):
    return {"kind": "account", "subject": subject, "label": "ABC", "value": value, "source": source, "search": "accounts"}


class SearchOrder(unittest.TestCase):
    def test_codes_starting_with_the_typed_text_come_first_then_codes_containing_it_then_names(self):
        # 12-19 真机 LINE：费用科目题打「5」，前 12 条是 11-05-xx 预付 / 进项税；两产品打字查找同一处排
        rows = [{"code": "11-05-01", "name": "x"}, {"code": "53-01", "name": "y"}, {"code": "20-01", "name": "5 star"},
                {"code": "51-02", "name": "z"}, {"code": "21-05", "name": "w"}]
        self.assertEqual([r["code"] for r in c.search_order(rows, "5")], ["53-01", "51-02", "11-05-01", "21-05", "20-01"])
        self.assertEqual(c.search_order(rows, ""), rows)


class Boundary(unittest.TestCase):
    def test_imports_no_framework_or_product_and_only_standard_library(self):
        # 契约与预选是纯函数；Frappe 只在接口层（``api`` 白名单、``products`` 读产品钩子），仍不导入任何产品
        for path in sorted(PACKAGE.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    self.assertFalse(node.level, f"{path.name}: use absolute imports")
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    with self.subTest(module=path.name, imports=name):
                        if path.name in FRAMEWORK_LAYER:
                            self.assertTrue(name.split(".")[0] == "frappe" or name in STDLIB or name.startswith(SHARED), name)
                            continue
                        self.assertNotIn(name.split(".")[0], PRODUCTS)
                        self.assertTrue(name in STDLIB or name.startswith(SHARED), name)

    def test_package_says_it_is_shared(self):
        self.assertIn("多产品共用", (PACKAGE / "__init__.py").read_text(encoding="utf-8"))


class Groups(unittest.TestCase):
    def test_every_kind_has_a_group(self):
        for kind in c.KINDS:
            self.assertIn(c.group_of(kind, "x"), c.GROUPS)

    def test_party_and_account_follow_direction_and_subject(self):
        self.assertEqual(c.group_of("party", "x", "purchase"), c.PURCHASE)
        self.assertEqual(c.group_of("party", "x", "sales"), c.SALES)
        self.assertEqual(c.group_of("account", "purchase|1"), c.SERVICE)
        self.assertEqual(c.group_of("account", "sales|1", "sales"), c.SALES)
        self.assertEqual(c.group_of("account", "stock:OU"), c.STOCK)

    def test_unknown_kind_is_a_programming_error(self):
        with self.assertRaises(c.PrecheckError):
            c.group_of("warehouse")
        with self.assertRaises(c.PrecheckError):
            c.merge([doc("D1", {"kind": "warehouse", "subject": "x"})])

    def test_card_groups_keep_the_fixed_order_and_skip_empty_ones(self):
        card = c.merge([doc("D1", {"kind": "payment", "subject": "purchase|1", "label": "ABC"},
                            {"kind": "current_book", "subject": "b", "label": "B"}, party())])
        self.assertEqual([group["group"] for group in card["groups"]], [c.BOOK, c.PURCHASE, c.PAYMENT])


class States(unittest.TestCase):
    def test_decided_proposed_open(self):
        self.assertEqual(c.normalize_item(party(value="S001", source=c.REMEMBERED))["state"], c.DECIDED)
        self.assertEqual(c.normalize_item(party(value="S001", source=c.HISTORY))["state"], c.PROPOSED)
        self.assertEqual(c.normalize_item(party())["state"], c.OPEN)

    def test_a_value_without_a_source_is_only_proposed(self):
        self.assertEqual(c.normalize_item(party(value="S001"))["state"], c.PROPOSED)

    def test_a_value_no_longer_offered_counts_as_not_chosen(self):
        item = c.normalize_item(party(value="S999", source=c.REMEMBERED))
        self.assertEqual((item["state"], item["value"], item["source"]), (c.OPEN, "", ""))

    def test_searchable_items_keep_values_outside_the_first_page(self):
        item = c.normalize_item({**account(value="5310-01", source=c.SUGGESTED), "options": [{"code": "1"}]})
        self.assertEqual(item["state"], c.PROPOSED)

    def test_unknown_source_is_refused(self):
        with self.assertRaises(c.PrecheckError):
            c.normalize_item(party(value="S001", source="guess"))

    def test_remember_flag(self):
        self.assertTrue(c.normalize_item(party(value="S001", source=c.RULE))["remember"])
        self.assertFalse(c.normalize_item({**account(value="5310", source=c.TASK_DEFAULT)})["remember"])
        self.assertFalse(c.normalize_item({"kind": "posting_kind", "subject": "D1", "value": "stock",
                                           "source": c.RULE})["remember"])


class Recommended(unittest.TestCase):
    def test_the_chosen_value_is_marked_and_comes_first(self):
        item = c.normalize_item(party(value="S002", source=c.RULE))
        self.assertEqual(item["options"][0], {"code": "S002", "recommended": True})
        self.assertEqual([o["code"] for o in item["options"]], ["S002", "__new__", "S001"])
        self.assertFalse(any(o.get("recommended") for o in c.normalize_item(party())["options"]))


class Merge(unittest.TestCase):
    def test_same_item_on_several_documents_is_asked_once(self):
        card = c.merge([doc("D1", party()), doc("D2", party()), doc("D3", account())])
        items = c.items_of(card)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["docs"], ["D1", "D2"])
        self.assertEqual(card["targets"], [{**TARGET, "count": 3}])

    def test_answers_kept_per_ticket_are_asked_apart_when_their_choices_differ(self):
        """D-150：同税号几个对方档的题逐张记答案；两张票停下时可选的档不同，并成一题时选了只有一张有的那个，整批被拒。"""
        def held(*codes, **more):
            return {**party(), "record_subject": "x", "options": [{"code": code} for code in (*codes, "__new__")], **more}

        docs = [doc("D1", held("DV28", "DV30"), ref="A1"), doc("D2", held("DV30"), ref="A2"), doc("D3", held("DV30", "DV28"), ref="A3")]
        card = c.merge(docs)
        items = c.items_of(card)
        self.assertEqual([(item["docs"], item["refs"], {o["code"] for o in item["options"]}) for item in sorted(items, key=lambda one: one["docs"])],
                         [(["D1", "D3"], ["A1", "A3"], {"DV28", "DV30", "__new__"}), (["D2"], ["A2"], {"DV30", "__new__"})])
        self.assertEqual({item["subject"] for item in items}, {party()["subject"]})
        self.assertEqual({item["key"] for item in items}, {item["key"] for item in c.items_of(c.merge(docs[::-1]))})  # 重判还是同一个键
        self.assertFalse([item for item in items if c.PER_TICKET in item])
        first, second = sorted(items, key=lambda one: one["docs"])
        expanded, errors = c.expand(card, [{"key": first["key"], "value": "DV28"}, {"key": second["key"], "value": "DV30"}])
        self.assertEqual(({doc_id: rows[0]["value"] for doc_id, rows in expanded.items()}, errors),
                         ({"D1": "DV28", "D3": "DV28", "D2": "DV30"}, []))
        self.assertEqual(c.held_back(card, [{"key": first["key"], "value": "DV28"}]), ["D2"])
        # 选项相同的照旧一题、键不变；整家公司记一次的（没有自己的键）照旧并
        (same,) = c.items_of(c.merge([doc("D1", held("DV28")), doc("D2", held("DV28"))]))
        self.assertEqual((same["key"], same["docs"]), (c.item_key("party", party()["subject"]), ["D1", "D2"]))
        (shared,) = c.items_of(c.merge([doc("D1", party()), doc("D2", {**party(), "options": [{"code": "S001"}]})]))
        self.assertEqual(shared["docs"], ["D1", "D2"])

    def test_strongest_state_then_most_common_value_wins(self):
        card = c.merge([doc("D1", party(value="S001", source=c.HISTORY)),
                        doc("D2", party(value="S002", source=c.HISTORY)),
                        doc("D3", party(value="S002", source=c.HISTORY)),
                        doc("D4", party())])
        (item,) = c.items_of(card)
        self.assertEqual((item["value"], item["state"], item["docs"]), ("S002", c.PROPOSED, ["D1", "D2", "D3", "D4"]))
        card = c.merge([doc("D1", party(value="S001", source=c.HISTORY)), doc("D2", party(value="S002",
                                                                                         source=c.REMEMBERED))])
        self.assertEqual(c.items_of(card)[0]["value"], "S002")

    def test_open_items_come_first_in_a_group(self):
        card = c.merge([doc("D1", {"kind": "item", "subject": "a", "label": "A", "value": "P1", "source": c.REMEMBERED},
                            {"kind": "item", "subject": "b", "label": "B", "value": "__new__", "source": c.RULE},
                            {"kind": "item", "subject": "c", "label": "C"})])
        self.assertEqual([item["state"] for item in c.items_of(card)], [c.OPEN, c.PROPOSED, c.DECIDED])
        self.assertEqual(card["counts"], {c.OPEN: 1, c.PROPOSED: 1, c.DECIDED: 1})

    def test_ready_documents_have_only_decided_items_or_none(self):
        card = c.merge([doc("D1", party(value="S001", source=c.REMEMBERED)), doc("D2"), doc("D3", party(
            subject="purchase|0105556000002|00000|x"))])
        self.assertEqual(card["ready"], ["D1", "D2"])

    def test_unknown_unwritable_and_waiting_documents_are_listed_as_facts(self):
        card = c.merge([doc("D1", state=c.UNKNOWN, ref="RR001", party="ABC", record="PR-1"),
                        doc("D2", state=c.NOT_WRITABLE, reason="period_outside"),
                        doc("D3", state=c.WAITING, reason="masters_wait"), doc("D4")])
        self.assertEqual(card["unknown"], [{"doc_id": "D1", "reason": "", "ref": "RR001", "party": "ABC",
                                            "record": "PR-1"}])
        self.assertEqual(card["not_writable"][0]["reason"], "period_outside")
        self.assertEqual(card["waiting"][0]["doc_id"], "D3")
        self.assertEqual(card["ready"], ["D4"])
        self.assertTrue(c.needs_card(card))

    def test_waiting_facts_carry_what_they_wait_for(self):
        card = c.merge([doc("D1", state=c.WAITING, reason="masters_wait", wait="offline"),
                        doc("D2", state=c.WAITING, reason="masters_wait"),
                        doc("D3", state=c.WAITING, wait="  something-new  ")])
        self.assertEqual(card["waiting"][0]["wait"], "offline")
        self.assertNotIn("wait", card["waiting"][1])
        self.assertEqual(card["waiting"][2]["wait"], "something-new")

    def test_only_reading_and_refund_waits_heal_by_themselves(self):
        for code in ("", None, c.WAIT_READING, c.WAIT_REFUND):
            self.assertTrue(c.waits_by_itself(code), code)
        for code in (c.WAIT_OFFLINE, c.WAIT_MISSING, c.WAIT_UPDATE, c.WAIT_FAILED, c.WAIT_UNAVAILABLE,
                     c.WAIT_NO_WRITER, "something-new"):
            self.assertFalse(c.waits_by_itself(code), code)

    def test_bad_documents_are_programming_errors(self):
        for docs in ([{"items": []}], [doc("D1"), doc("D1")], [doc("D1", state="lost")],
                     [doc(f"D{i}") for i in range(c.MAX_DOCUMENTS + 1)]):
            with self.assertRaises(c.PrecheckError):
                c.merge(docs)

    def test_item_keys_are_stable(self):
        self.assertEqual(c.item_key("party", "x"), c.item_key("party", "x"))
        self.assertNotEqual(c.item_key("party", "x"), c.item_key("item", "x"))


class Card(unittest.TestCase):
    def test_direct_write_shows_a_card_only_when_something_is_not_decided(self):
        self.assertFalse(c.needs_card(c.merge([doc("D1", party(value="S001", source=c.REMEMBERED))])))
        self.assertTrue(c.needs_card(c.merge([doc("D1", party(value="S001", source=c.RULE))])))
        self.assertTrue(c.needs_card(c.merge([doc("D1", party())])))

    def test_defaults_accept_proposals_only(self):
        card = c.merge([doc("D1", party(value="S001", source=c.HISTORY), account(),
                            {"kind": "payment", "subject": "purchase|1", "value": "cash", "source": c.FACE})])
        self.assertEqual(c.defaults(card), [{"key": c.item_key("party", party()["subject"]), "value": "S001"}])

    def test_answers_expand_to_every_document_of_the_item(self):
        card = c.merge([doc("D1", party()), doc("D2", party(), account())])
        answers = [{"key": c.item_key("party", party()["subject"]), "value": "S002"},
                   {"key": c.item_key("account", account()["subject"]), "value": "5310-01"}]
        result, errors = c.expand(card, answers)
        self.assertEqual(errors, [])
        self.assertEqual(result["D1"], [{"kind": "party", "subject": party()["subject"], "value": "S002", "label": "ABC",
                                         "remember": True}])
        self.assertEqual([row["kind"] for row in result["D2"]], ["party", "account"])

    def test_a_new_item_answer_carries_its_allow_negative_stock_tick(self):
        """12-17：存货题答「新建」时卡上紧跟的「允许负库存」勾选随这一题交（Y / N），展开成同归类键的一项；别的值、别的题不展开。"""
        item = {"kind": "item", "subject": "purchase|t|box", "label": "Box", "value": "", "source": "",
                "options": [{"code": "__new__"}, {"code": "ICE01"}]}
        card = c.merge([doc("D1", item)])
        key = c.item_key("item", item["subject"])
        result, errors = c.expand(card, [{"key": key, "value": "__new__", "negallow": "Y"}])
        self.assertEqual(errors, [])
        self.assertEqual(result["D1"][1], {"kind": "negallow", "subject": "purchase|t|box", "value": "Y", "label": "Box",
                                           "remember": True})
        for given in ({"key": key, "value": "ICE01", "negallow": "Y"}, {"key": key, "value": "__new__", "negallow": "A"},
                      {"key": key, "value": "__new__"}):
            result, _errors = c.expand(card, [given])
            self.assertEqual([row["kind"] for row in result["D1"]], ["item"])
        # 只管这一张（这一题来自这张单自己的定法）：勾选同它那道存货题一样不记住（12-18）
        one = c.merge([doc("D1", {**item, "value": "__new__", "source": c.DOCUMENT})])
        result, _errors = c.expand(one, [{"key": key, "value": "__new__", "negallow": "Y"}])
        self.assertEqual([(row["kind"], row["remember"]) for row in result["D1"]], [("item", False), ("negallow", False)])
        # 写不进 Express 的题（MR.ERP、没接账本，产品标 no_negallow）：带了勾选也不展开，引导卡这一题也带着标记（12-18）
        quiet = c.merge([doc("D1", {**item, "no_negallow": True})])
        result, _errors = c.expand(quiet, [{"key": key, "value": "__new__", "negallow": "Y"}])
        self.assertEqual([row["kind"] for row in result["D1"]], ["item"])
        from pearnly_core.write_precheck import guide
        self.assertTrue(guide.build(quiet)["questions"][0]["no_negallow"])
        self.assertNotIn("no_negallow", guide.build(card)["questions"][0])

    def test_an_answer_whose_spaces_changed_maps_back_to_the_offered_code(self):
        """模型复述编码时空白会变（11-15 真机：不换行空格 → 普通空格）：换回选项里的原样，不报「不在选项里」。"""
        nbsp = dict(party(), options=[{"code": "__new__"}, {"code": "นาย\u00a0ทดสอบ"}, {"code": "S002"}])
        card = c.merge([doc("D1", nbsp)])
        key = c.item_key("party", party()["subject"])
        for given in ("นาย ทดสอบ", "นาย  ทดสอบ", "นาย\u3000ทดสอบ"):
            result, errors = c.expand(card, [{"key": key, "value": given}])
            self.assertEqual(errors, [])
            self.assertEqual(result["D1"][0]["value"], "นาย\u00a0ทดสอบ")

    def test_bad_answers_are_reported_one_by_one(self):
        card = c.merge([doc("D1", party(), account())])
        key = c.item_key("party", party()["subject"])
        result, errors = c.expand(card, [{"key": "nope", "value": "x"}, {"key": key, "value": "S999"},
                                         {"key": c.item_key("account", account()["subject"]), "value": " "}])
        self.assertEqual([error["code"] for error in errors],
                         [c.ERR_UNKNOWN_KEY, c.ERR_NOT_OFFERED, c.ERR_EMPTY_VALUE])
        self.assertEqual(result, {})
        result, errors = c.expand(card, [{"key": "nope", "value": "x"}, {"key": key, "value": "S001"}])
        self.assertEqual(result, {"D1": [{"kind": "party", "subject": party()["subject"], "value": "S001",
                                          "label": "ABC", "remember": True}]})
        _, errors = c.expand(card, [{"key": key, "value": "S001"}, {"key": key, "value": "S002"}])
        self.assertEqual(errors, [{"key": key, "code": c.ERR_DUPLICATE_KEY}])
        _, errors = c.expand(card, [{"key": key, "value": "S001"}] * (c.MAX_ANSWERS + 1))
        self.assertEqual(errors[0]["code"], c.ERR_TOO_MANY)

    def test_decided_items_can_be_changed(self):
        card = c.merge([doc("D1", party(value="S001", source=c.REMEMBERED))])
        result, errors = c.expand(card, [{"key": c.item_key("party", party()["subject"]), "value": "S002"}])
        self.assertEqual((errors, result["D1"][0]["value"]), ([], "S002"))

    def test_unanswered_open_items_hold_back_only_their_documents(self):
        card = c.merge([doc("D1", party()), doc("D2", party(subject="purchase|0105556000002|00000|x", value="S001",
                                                            source=c.RULE)),
                        doc("D3", account()), doc("D4"), doc("D5", state=c.UNKNOWN)])
        self.assertEqual(c.held_back(card), ["D1", "D3"])
        self.assertEqual(c.writable(card), ["D4", "D2"])
        answers = [{"key": c.item_key("account", account()["subject"]), "value": "5310"}]
        self.assertEqual(c.held_back(card, answers), ["D1"])
        self.assertEqual(c.writable(card, answers), ["D4", "D2", "D3"])

    def test_preview_lists_open_items_first_and_counts_the_rest(self):
        items = [{"kind": "item", "subject": f"i{n}", "label": f"I{n}", "value": "__new__", "source": c.RULE}
                 for n in range(5)] + [{"kind": "item", "subject": "z", "label": "Z"}]
        summary = c.preview(c.merge([doc("D1", *items)]), limit=4)
        self.assertEqual(summary["rows"][0], {"label": "Z", "value": "", "value_label": "", "state": c.OPEN})
        self.assertEqual((len(summary["rows"]), summary["more"]), (4, 2))


def payment(value="credit", source="remembered", subject="purchase|0105556000001"):
    return {"kind": "payment", "subject": subject, "label": "ABC", "value": value, "source": source,
            "direction": "purchase", "options": [{"code": "cash"}, {"code": "credit"}]}


class EntryAnswers(unittest.TestCase):
    """选项带 entry（单位「填换算」、出库成本「填单位成本」）答「码:数」、可自己填的题答填的字（主会话 11-19 定 A：共用记答认它们，
    数的口径与 CC 引导卡、LINE 出题器同一条 ``contracts.entry_number``）；不带 entry 的选项一字不变。"""

    ENTRY = {"input": "number", "min_exclusive": "0"}
    UNIT = {"kind": "unit", "subject": "unit|purchase|A1|box", "label": "A",
            "options": [{"code": "BOX"}, {"code": "factor", "entry": ENTRY}]}
    COST = {"kind": "cost_basis", "subject": "line-1", "label": "",
            "options": [{"code": "none"}, {"code": "given", "entry": ENTRY}]}

    def expand(self, raw, value):
        card = c.merge([doc("D1", raw)])
        return c.expand(card, [{"key": c.item_key(raw["kind"], raw["subject"]), "value": value}])

    def test_code_with_a_number_is_taken_and_normalised(self):
        for given, value in (("factor:6", "factor:6"), ("factor:1,200.50", "factor:1200.50"), ("factor:฿12", "factor:12"),
                             (" factor : 3 ", "factor:3")):
            with self.subTest(given=given):
                result, errors = self.expand(self.UNIT, given)
                self.assertEqual(errors, [])
                self.assertEqual(result["D1"][0]["value"], value)

    def test_bad_numbers_are_refused(self):
        for given in ("factor:0", "factor:-2", "factor:(3)", "factor:x", "factor:nan", "factor:", "factor"):
            with self.subTest(given=given):
                self.assertEqual([e["code"] for e in self.expand(self.UNIT, given)[1]], [c.ERR_NOT_OFFERED])

    def test_a_code_without_entry_takes_no_number(self):
        self.assertEqual([e["code"] for e in self.expand(self.UNIT, "BOX:3")[1]], [c.ERR_NOT_OFFERED])
        self.assertEqual(self.expand(self.UNIT, "BOX")[0]["D1"][0]["value"], "BOX")  # 原样照收
        self.assertEqual([e["code"] for e in self.expand(self.UNIT, "CASE")[1]], [c.ERR_NOT_OFFERED])

    def test_free_question_takes_the_typed_value(self):
        result, errors = self.expand(self.COST, "120 ต่อชิ้น")
        self.assertEqual((errors, result["D1"][0]["value"]), ([], "120 ต่อชิ้น"))
        self.assertEqual(self.expand(self.COST, "given:7.5")[0]["D1"][0]["value"], "given:7.5")
        self.assertEqual(self.expand(self.COST, "none")[0]["D1"][0]["value"], "none")

    def test_entry_number_rules(self):
        self.assertEqual(c.entry_number(self.ENTRY, "1.5e3"), "1500")
        self.assertIsNone(c.entry_number({"input": "date"}, "1"))
        self.assertEqual(c.entry_number({"input": "number", "min": "0"}, "0"), "0")
        self.assertIsNone(c.entry_number({"input": "number", "min": "1"}, "0.5"))
        self.assertIsNone(c.entry_answer(self.UNIT["options"], "BOX:3"))


class DocumentAnswers(unittest.TestCase):
    """单张的例外（主会话 11-05）：按供应商记住照旧是默认；答案带 ``doc_id`` 只改那一张、不记住、不合并；那一张自己定的列成单独一项，
    来源 ``document``、算已定、能再改。"""

    def card(self):
        return c.merge([doc("P1", payment()), doc("P2", payment())])

    def test_an_answer_for_one_document_changes_only_it_and_is_not_remembered(self):
        card = self.card()
        item, = c.items_of(card)
        self.assertEqual(item["docs"], ["P1", "P2"])
        expanded, errors = c.expand(card, [{"key": item["key"], "value": "cash", "doc_id": "P2"}])
        self.assertEqual(errors, [])
        self.assertEqual(expanded, {"P2": [{"kind": "payment", "subject": item["subject"], "value": "cash", "label": "ABC",
                                            "remember": False, "document": True}]})
        # 不带 doc_id：照旧记给这一家（两张都展开、要记住）
        expanded, _errors = c.expand(card, [{"key": item["key"], "value": "cash"}])
        self.assertEqual(sorted(expanded), ["P1", "P2"])
        self.assertTrue(all(row["remember"] and "document" not in row for rows in expanded.values() for row in rows))

    def test_only_payment_and_only_a_document_of_the_item_can_be_answered_alone(self):
        card = c.merge([doc("P1", payment(), account(value="5100", source="remembered"))])
        keys = {item["kind"]: item["key"] for item in c.items_of(card)}
        _expanded, errors = c.expand(card, [{"key": keys["account"], "value": "5200", "doc_id": "P1"},
                                            {"key": keys["payment"], "value": "cash", "doc_id": "P9"}])
        self.assertEqual([error["code"] for error in errors], [c.ERR_NOT_PER_DOCUMENT] * 2)

    def test_the_documents_own_value_is_decided_kept_apart_and_answered_for_it_alone(self):
        own = payment("cash", c.DOCUMENT, subject="document:P2")
        card = c.merge([doc("P1", payment()), doc("P2", own)])
        items = {item["subject"]: item for item in c.items_of(card)}
        self.assertEqual(items["document:P2"]["state"], c.DECIDED)
        self.assertEqual(items["document:P2"]["docs"], ["P2"])
        self.assertFalse(items["document:P2"]["remember"])
        self.assertFalse(c.needs_card(card))
        expanded, _errors = c.expand(card, [{"key": items["document:P2"]["key"], "value": "credit"}])
        self.assertEqual(expanded["P2"][0]["document"], True)
        self.assertEqual(expanded["P2"][0]["remember"], False)

    def test_an_open_item_answered_for_one_document_still_holds_the_others(self):
        card = c.merge([doc("P1", payment("", "")), doc("P2", payment("", ""))])
        item, = c.items_of(card)
        answers = [{"key": item["key"], "value": "cash", "doc_id": "P2"}]
        self.assertEqual(c.held_back(card, answers), ["P1"])
        self.assertEqual(c.writable(card, answers), ["P2"])
        self.assertEqual(c.held_back(card, [{"key": item["key"], "value": "cash"}]), [])


class Preselect(unittest.TestCase):
    def test_most_used(self):
        self.assertEqual(p.most_used({"B": 3, "A": 3, "C": 1}), "A")
        self.assertEqual(p.most_used({"B": 3, "C": 1}, ["C"]), "C")
        self.assertEqual(p.most_used({"B": 0, "C": "x"}), "")

    def test_party(self):
        rows = [{"code": "__new__"}, {"code": "S1", "branch": "00000"}, {"code": "S2", "branch": "00113"}]
        # 几个档里挑一个一律不预选（12-14 每批必选：「用得最多」「同分店」都是替人挑）
        self.assertEqual(p.party(rows, {"S2": 4, "S1": 1}, "00000"), "")
        self.assertEqual(p.party(rows, {}, "113"), "")
        self.assertEqual(p.party(rows, {}, "00099"), "")
        self.assertEqual(p.party(rows[:2], {}, "00099"), "S1")
        self.assertEqual(p.party([{"code": "__new__"}]), p.NEW)

    def test_vat(self):
        self.assertEqual(p.vat(), p.EXPENSE)
        self.assertEqual(p.vat(["claim", "claim"]), p.CLAIM)
        self.assertEqual(p.vat(["claim", "expense"]), p.EXPENSE)
        # 按这家在 Express 里的口径串（12-03）：一贯一种照它、算按历史；两种都有 / 没有 / 旧版没报 → 记费用、按规则
        self.assertEqual(p.vat_from_history("Y"), (p.CLAIM, True))
        self.assertEqual(p.vat_from_history("N"), (p.EXPENSE, True))
        for history in ("NY", "0", "", None):
            self.assertEqual(p.vat_from_history(history), (p.EXPENSE, False))

    def test_payment_follows_the_shared_funnel(self):
        self.assertEqual(p.payment({"payment_status": "paid"}), p.CASH)
        self.assertEqual(p.payment({"payment_status": "unpaid"}), p.CREDIT)
        self.assertEqual(p.payment({}), "")

    def test_refund_account(self):
        accounts = [{"code": "4101", "name": "ขายสินค้า"}, {"code": "4102", "name": "รับคืนสินค้า"}]
        self.assertEqual(p.refund_account(accounts), "4102")
        self.assertEqual(p.refund_account(accounts + [{"code": "4103", "name": "ส่วนลดหนี้"}]), "")
        self.assertEqual(p.refund_account([]), "")

    def test_vat_registered(self):
        self.assertEqual(p.vat_registered("0105556000001", True), p.VAT_YES)
        self.assertEqual(p.vat_registered("0105556000001", False), "")
        self.assertEqual(p.vat_registered("12345", True), "")

    def test_receipt_account(self):
        accounts = [{"code": "1111", "name": "เงินสด"}, {"code": "1121", "name": "เงินฝากธนาคารกสิกร"},
                    {"code": "1130", "name": "ลูกหนี้บัตรเครดิต"}, {"code": "1140", "name": "ลูกหนี้ Grab"}]
        self.assertEqual(p.receipt_account("PromptPay", accounts), "1121")
        self.assertEqual(p.receipt_account("โอนเงิน", accounts), "1121")
        self.assertEqual(p.receipt_account("บัตรเครดิต", accounts), "1130")
        self.assertEqual(p.receipt_account("GrabFood", accounts), "1140")
        self.assertEqual(p.receipt_account("LINE MAN", accounts), "")
        self.assertEqual(p.receipt_account("เงินสด", accounts), "")
        self.assertEqual(p.receipt_account("QR", accounts + [{"code": "1122", "name": "เงินฝากออมทรัพย์"}]), "")

    def test_document_policy_and_service_vat(self):
        self.assertEqual(p.document_policy("payment_evidence"), p.SKIP)
        self.assertEqual(p.service_vat(["2", "2"]), "cash_basis")
        self.assertEqual(p.service_vat(["1", "2"]), "accrual")
        self.assertEqual(p.service_vat([]), "accrual")

    def test_posting_kind(self):
        self.assertEqual(p.posting_kind([{"posting_kind": "stock", "item_type": "service"},
                                         {"item_type": "service"}, {"item_type": "Service"}]), "service")
        self.assertEqual(p.posting_kind([{"item_type": "goods"}, {"item_type": "service"}]), "")
        self.assertEqual(p.posting_kind([{"item_type": ""}]), "")
        self.assertEqual(p.posting_kind([]), "")

    def test_values_fit_the_contract(self):
        item = c.normalize_item({"kind": "receipt", "subject": "pos|qr", "value": p.receipt_account(
            "QR", [{"code": "1121", "name": "เงินฝาก"}]), "source": c.RULE})
        self.assertEqual(item["state"], c.PROPOSED)



class Conditional(unittest.TestCase):
    """测试机 11-09（shots/12）：「录入设置」选了按服务录入，后面还问从哪个仓库出库。只在某一项答成某个值时才成立的项带 ``when``：
    那一项答成别的值时它不留单、它的答案不展开。"""

    GOODS = {"kind": "goods_posting", "subject": "tax:0105556000001", "label": "", "value": "stock", "source": c.RULE,
             "options": [{"code": "stock"}, {"code": "service"}]}
    WHEN = {"kind": "goods_posting", "subject": "tax:0105556000001", "value": "stock"}
    LOCATION = {"kind": "location", "subject": "*", "label": "", "value": "", "when": WHEN,
                "options": [{"code": "01"}, {"code": "02"}]}
    ITEM = {"kind": "item", "subject": "sales|1|fee", "label": "Fee", "value": "__new__", "source": c.RULE, "when": WHEN}

    def card(self):
        return c.merge([doc("D1", self.GOODS, self.LOCATION, self.ITEM)])

    def test_the_condition_names_the_other_item_by_its_key(self):
        found = {item["kind"]: item for item in c.items_of(self.card())}
        self.assertEqual(found["location"]["when"], {"key": found["goods_posting"]["key"], "value": "stock"})
        self.assertNotIn("when", found["goods_posting"])

    def test_answering_the_other_value_drops_the_dependent_items(self):
        card = self.card()
        goods_key = c.item_key("goods_posting", self.GOODS["subject"])
        answers = [{"key": goods_key, "value": "service"},
                   {"key": c.item_key("location", "*"), "value": "01"},
                   {"key": c.item_key("item", self.ITEM["subject"]), "value": "__new__"}]
        result, errors = c.expand(card, answers)
        self.assertEqual(errors, [])
        self.assertEqual([row["kind"] for row in result["D1"]], ["goods_posting"])
        self.assertEqual(c.held_back(card, answers[:1]), [])  # 出库仓没答也不留单：这张不走库存
        self.assertEqual(c.writable(card, answers[:1]), ["D1"])

    def test_keeping_the_preselected_value_keeps_them(self):
        card = self.card()
        self.assertEqual(c.held_back(card), ["D1"])  # 预选走库存、出库仓未定：留下
        answers = [{"key": c.item_key("location", "*"), "value": "02"}]
        result, errors = c.expand(card, answers)
        self.assertEqual((errors, [row["kind"] for row in result["D1"]]), ([], ["location"]))
        self.assertEqual(c.held_back(card, answers), [])

    def test_documents_waiting_for_different_items_share_a_question_that_waits_for_all_of_them(self):
        # 12-22 审查：同一供应商两张票各等自己那一行的物料，并成一题只留一张的条件时，另一张漏问科目、还当成可以写。
        # 用户 12-22：费用科目题都等物料题答完——等的取并集，都答完、有一张记费用就问；有一张不用等的直接问
        def ticket(name, line, waits=True):
            item = {"kind": "item", "subject": f"purchase|1|{line}", "label": line, "value": "", "options": [{"code": "__new__"}, {"code": "__expense__"}]}
            when = {"when": {"kind": "item", "subject": item["subject"], "value": "__expense__"}} if waits else {}
            return doc(name, item, {"kind": "account", "subject": "purchase|1", "label": "S", "value": "", "options": [{"code": "51"}], **when})

        account = lambda card: next(item for item in c.items_of(card) if item["kind"] == "account")
        both = c.merge([ticket("A", "ice"), ticket("B", "cup")])
        ice, cup = c.item_key("item", "purchase|1|ice"), c.item_key("item", "purchase|1|cup")
        self.assertEqual(account(both)["when"], {"keys": [ice, cup], "value": "__expense__"})
        by_key = {item["key"]: item for item in c.items_of(both)}
        asked = lambda **given: c.applies(account(both), by_key, [{"key": {"ice": ice, "cup": cup}[key], "value": value} for key, value in given.items()])
        self.assertFalse(asked(ice="__expense__"))                       # 还有一题没答
        self.assertTrue(asked(ice="__new__", cup="__expense__"))
        self.assertFalse(asked(ice="__new__", cup="__new__"))
        answers = [{"key": ice, "value": "__new__"}, {"key": cup, "value": "__expense__"}]
        self.assertIn("B", c.held_back(both, answers))   # B 的科目没答：不当可以写
        self.assertNotIn("when", account(c.merge([ticket("A", "ice"), ticket("B", "cup", waits=False)])))
        self.assertIn("when", account(c.merge([ticket("A", "ice"), ticket("B", "ice")])))   # 等的是同一题：条件留着

    def test_the_same_question_in_two_account_sets_is_asked_once_for_each(self):
        # 12-30：答案按账套记。一张卡里的单分属两本：并成一题只列得出一本的选项，答案却两本都记（或整张被拒）。等的那一题也各等各的
        def ticket(name, book, code):
            item = {"kind": "item", "subject": "purchase|1|ice", "label": "ice", "value": "", "options": [{"code": "__new__"}, {"code": "__expense__"}]}
            return doc(name, item, {"kind": "account", "subject": "purchase|1", "label": "S", "value": "", "options": [{"code": code}],
                                    "when": {"kind": "item", "subject": item["subject"], "value": "__expense__"}},
                       {"kind": "vat_registered", "subject": "company", "value": "", "options": [{"code": "yes"}, {"code": "no"}]},
                       target={**TARGET, "account_set": book})

        docs = [ticket("A", "T9", "51"), ticket("B", "T9", "51"), ticket("C", "T8", "52")]
        card = c.merge(docs)
        items = {(item["kind"], tuple(item["docs"])): item for item in c.items_of(card)}
        self.assertEqual(set(items), {("item", ("A", "B")), ("item", ("C",)), ("account", ("A", "B")), ("account", ("C",)),
                                      ("vat_registered", ("A", "B", "C"))})   # 公司是不是登记户不分账套，照旧一题
        self.assertEqual({docs: item["when"]["key"] for (kind, docs), item in items.items() if kind == "account"},
                         {docs: item["key"] for (kind, docs), item in items.items() if kind == "item"})
        self.assertEqual([item["key"] for item in c.items_of(c.merge(docs))], [item["key"] for item in c.items_of(card)])
        answers = [{"key": items["item", ("A", "B")]["key"], "value": "__expense__"}, {"key": items["item", ("C",)]["key"], "value": "__expense__"},
                   {"key": items["account", ("A", "B")]["key"], "value": "51"}, {"key": items["account", ("C",)]["key"], "value": "52"}]
        given, errors = c.expand(card, answers)
        self.assertEqual(errors, [])
        self.assertEqual({name: next(row["value"] for row in rows if row["kind"] == "account") for name, rows in given.items()}, {"A": "51", "B": "51", "C": "52"})
        self.assertEqual(c.expand(card, [{"key": items["account", ("C",)]["key"], "value": "51"}])[1][0]["code"], c.ERR_NOT_OFFERED)
        self.assertEqual({item["kind"]: item.get("book") for item in c.items_of(c.merge([docs[0], {**docs[2], "target": {**TARGET, "account_set": "T8", "account_set_title": "2025"}}])) if "C" in item["docs"]},
                         {"item": "2025", "account": "2025", "vat_registered": None})
        self.assertTrue(c.shown_label(items["item", ("C",)]).endswith(" · 2026"))
        # 还没定写进哪本的不算一本：键不变，定了以后刚点的答案还对得上
        waits = {**docs[1], "target": None}
        self.assertEqual([item["key"] for item in c.items_of(c.merge([docs[0], waits]))], [item["key"] for item in c.items_of(c.merge(docs[:2]))])
        posting = {"kind": "goods_posting", "subject": "tax:1", "value": "", "options": [{"code": "stock"}, {"code": "service"}]}
        self.assertEqual(len(c.items_of(c.merge([doc("A", posting), doc("C", posting, target={**TARGET, "account_set": "T8"})]))), 1)   # 按公司记的一题
        one = c.merge(docs[:2])   # 只有一本：键照旧
        self.assertIn(c.item_key("item", "purchase|1|ice"), [item["key"] for item in c.items_of(one)])

    def test_a_malformed_condition_is_a_programming_error(self):
        with self.assertRaises(c.PrecheckError):
            c.normalize_item({**self.LOCATION, "when": {"kind": "nope", "subject": "x", "value": "y"}})
        for subjects in ([], "x", [""], [1]):
            with self.assertRaises(c.PrecheckError):
                c.normalize_item({**self.LOCATION, "when": {"kind": "item", "subjects": subjects}})

    def test_a_condition_without_a_value_holds_once_everything_it_waits_for_is_answered(self):
        when = c.normalize_item({**self.LOCATION, "when": {"kind": "item", "subjects": ["a", "b", "a"]}})["when"]
        self.assertEqual(when, {"keys": [c.item_key("item", "a"), c.item_key("item", "b")]})
        self.assertEqual([c.when_holds(when, values) for values in (["", ""], ["x", ""], ["x", "y"])], [False, False, True])



class Asked(unittest.TestCase):
    """要人选的一项交网页弹窗 / 代录预检的出口（`contracts.asked`，Cowork 与 ERP 共用，12-19 真机 1-6）：题上的每一格都带出。"""

    def test_every_field_the_question_carries_is_passed_through(self):
        from pearnly_core.express_rules.push import question_context as q

        raw = {"kind": "party", "subject": "purchase|0105556000001|00007|bangchak", "label": "BANGCHAK",
               "record_subject": "purchase|0105556000001|00007|bangchak|doc:PI-1", "existing_only": True,
               "options": [{"code": "B004"}, {"code": "B007"}], "a_field_added_later": {"x": 1}}
        item, = q.with_context([raw], {"seller_name": "BANGCHAK", "doc_no": "IV-1"}, "purchase")
        self.assertTrue(item.get("context"))
        out = c.asked(item, [{"code": "B004", "name": "A"}])
        # 按题自己带的字段集合比（不按一份字段清单）：只换选项、补预选
        self.assertEqual(set(item) - set(out), set())
        self.assertEqual({k: out[k] for k in item if k != "options"}, {k: item[k] for k in item if k != "options"})
        self.assertEqual((out["options"], out["current"]), ([{"code": "B004", "name": "A"}], ""))
        self.assertIsNot(out, item)

    def test_current_comes_from_the_card_value_or_stays_as_given(self):
        self.assertEqual(c.asked({"kind": "payment", "subject": "s", "value": "CASH", "value_label": "เงินสด"}, [])
                         ["current"], "CASH")
        self.assertEqual(c.asked({"kind": "payment", "subject": "s", "value": "CASH", "value_label": "เงินสด"}, [])
                         ["value_label"], "เงินสด")
        self.assertEqual(c.asked({"kind": "item", "subject": "s", "current": "P1"}, [])["current"], "P1")
        bare = c.asked({"kind": "item", "subject": "s", "value_label": "stale"}, [])
        self.assertEqual((bare["current"], bare["label"]), ("", ""))
        self.assertNotIn("value_label", bare)  # 没有预选时不带预选的说法

if __name__ == "__main__":
    unittest.main()
