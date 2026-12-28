"""LINE 写前判定出题器（``pearnly_core.write_precheck.line_ask``，评估 docs/work/2026-11-19-line-ask-all-before-card-评估.md 第 3、10 节）。

出卡前在 LINE 里把一张票要人定的项一题一题问完：题目与预选照 ``guide.build``（同 CC 引导式），答案交 ``record`` 按公司记住。
替身判定（``contracts.merge`` 合卡、记住的答案下次变成已定），不连库、不导入 Frappe。

    python3 tests/test_write_precheck_line_ask.py
"""
import importlib
import sys
import types
import unittest
from unittest import mock
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.write_precheck import contracts as c  # noqa: E402
from pearnly_core.write_precheck import line_ask as ask  # noqa: E402

TEXTS = {"guide.q.payment": "付款方式", "guide.q.party": "对方", "guide.q.supplier": "供应商编号", "guide.q.customer": "客户编号", "guide.q.account_set": "账套", "guide.q.location": "仓库",
         "guide.q.cost_basis": "出库成本", "guide.option.payment.cash": "现金", "guide.option.payment.credit": "赊账",
         "guide.line.search": "输入名称或编码查找", "Cancel": "取消", "This option is no longer current": "此选项已失效",
         "No match for “{0}”": "没有找到「{0}」", "Too many matches; type a few more letters to narrow it down": "结果过多",
         "guide.q.unit": "单位", "guide.option.cost_basis.none": "不结转", "guide.option.cost_basis.given": "填单位成本",
         "guide.option.unit.factor": "填换算", "guide.line.number": "输入数字", "guide.line.numberAbove": "输入大于 {0} 的数字",
         "guide.line.other": "或直接输入", "guide.option.new": "新建", "guide.q.item": "物料"}

PAY = {"kind": "payment", "subject": "purchase|1|abc", "label": "ABC", "options": [{"code": "cash"}, {"code": "credit"}]}
PARTY = {"kind": "party", "subject": "purchase|0105550000001", "label": "ABC", "search": "parties"}
BOOKS = {"kind": "account_set", "subject": "2026", "label": "",
         "options": [{"code": f"B{i:02d}", "name": f"账套 {i:02d}"} for i in range(1, 16)]}
BOOKS12 = {**BOOKS, "options": BOOKS["options"][:12]}  # 正好 12 个：仍列按钮
COST = {"kind": "cost_basis", "subject": "line-1", "label": "",
        "options": [{"code": "none"}, {"code": "given", "entry": {"input": "number", "min_exclusive": "0"}}]}
WHERE = {"kind": "location", "subject": "loc", "label": "",
         "options": [{"code": "W1", "name": "主仓"}, {"code": "W2", "name": "二仓"}],
         "when": {"kind": "payment", "subject": PAY["subject"], "value": "credit"}}
PAY_KEY, PARTY_KEY, BOOKS_KEY = (c.item_key(r["kind"], r["subject"]) for r in (PAY, PARTY, BOOKS))


class Backend:
    """替身判定：每张单的项按 ``docs`` 给；记住的答案（``remember``）下次取卡时成为已定；``refuse`` 里的值记答时被产品拒。"""

    def __init__(self, docs, parties=(), waits=None):
        self.docs, self.parties, self.waits = docs, list(parties), dict(waits or {})
        self.memory, self.records, self.refuse, self.denied, self.serial = {}, [], set(), set(), 0

    def card(self, company, doc_ids):
        merged = []
        for doc_id in doc_ids:
            if doc_id in self.waits:  # 等电脑的单：只有等待事实（``wait`` 是在等什么）
                merged.append({"doc_id": doc_id, "state": c.WAITING, "wait": self.waits[doc_id]})
                continue
            items = []
            for raw in self.docs.get(doc_id) or ():
                found = self.memory.get((raw["kind"], raw["subject"]))
                items.append({**raw, "value": found, "source": c.REMEMBERED} if found else dict(raw))
            merged.append({"doc_id": doc_id, "items": items})
        return c.merge(merged)

    def record(self, company, doc_ids, answers):
        self.records.append((company, list(doc_ids), list(answers)))
        before = self.card(company, doc_ids)
        if any(a["value"] in self.refuse for a in answers):
            return {"refused": "产品不收"}
        expanded, errors = c.expand(before, answers)
        if errors:
            return {**before, "errors": errors}
        for rows in expanded.values():
            for row in rows:
                self.memory[(row["kind"], row["subject"])] = row["value"]
        return {**self.card(company, doc_ids), "writable": list(doc_ids), "held": []}

    def search(self, company, doc_id, kind, txt, start, page_length):
        rows = [row for row in self.parties if txt.lower() in (row["code"] + row["name"]).lower()]
        return {"options": rows[start:start + page_length], "more": len(rows) > start + page_length}

    def allowed(self, user, company):
        return user not in self.denied

    def user(self):
        return "u@x"

    def text(self, key):
        return TEXTS.get(key, key)

    def token(self):
        self.serial += 1
        return f"t{self.serial}"


def buttons(message):
    return message["quickReply"]["items"]


def labels(message):
    return [item["action"]["label"] for item in buttons(message)]


def data(message, index):
    return buttons(message)[index]["action"]["data"]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.payload = {}

    def start(self, backend, doc_ids=("d1",), ref="I-1", heading="ABC · INV-1"):
        return ask.enqueue(self.payload, "C1", list(doc_ids), ref=ref, heading=heading, backend=backend)

    def tap(self, backend, message, index):
        return ask.postback(self.payload, data(message, index), backend=backend)

    def type(self, backend, words):
        return ask.text(self.payload, words, backend=backend)


class Render(Fixture):
    def test_small_list_is_quick_replies_with_the_recommendation_first(self):
        backend = Backend({"d1": [{**PAY, "value": "credit", "source": c.RULE}]})
        out = self.start(backend)
        self.assertEqual(out["status"], ask.ASKING)
        message = out["messages"][0]
        self.assertEqual(labels(message), ["赊账", "现金", "取消"])  # 推荐（预选）排第一
        self.assertEqual(message["text"], "ABC · INV-1\n付款方式\nABC")
        self.assertEqual(backend.records, [])  # 推荐只是推荐：没点不记

    def test_the_question_description_is_the_first_line(self):
        """描述句（用户 12-17）：为什么问 + 请做什么，放 LINE 文案第一行（同网页弹窗标题、CC 卡左上角）；词条缺了不露键名。"""
        TEXTS["choice.why.payment"] = "票面没有写明付款方式，请选择现金或赊账。"
        try:
            context = {"doc": {"number": "INV-1", "party": "ABC", "direction": "purchase"}, "ask": "payment", "scope": "party",
                       "why": "choice.why.payment"}
            out = self.start(Backend({"d1": [{**PAY, "context": context}]}))
            self.assertEqual(out["messages"][0]["text"].splitlines()[:2], ["票面没有写明付款方式，请选择现金或赊账。", "ABC · INV-1"])
        finally:
            del TEXTS["choice.why.payment"]
        self.payload = {}
        out = self.start(Backend({"d1": [{**PAY, "context": {**context, "why": "choice.why.missing"}}]}))
        self.assertEqual(out["messages"][0]["text"].splitlines()[0], "ABC · INV-1")

    def test_whether_question_keeps_its_order_and_has_no_recommendation(self):
        # 「做不做」类照 guide 出的顺序列（不另排），guide 不给推荐
        from pearnly_core.write_precheck import guide

        raw = {**BOOKS, "options": BOOKS["options"][:3], "value": "B03", "source": c.RULE}
        backend = Backend({"d1": [raw]})
        message = self.start(backend)["messages"][0]
        built = guide.build(backend.card("C1", ["d1"]))["questions"][0]
        self.assertFalse(any(o.get("recommended") for o in built["options"]))
        self.assertEqual(built["preselected"], "")
        self.assertEqual(labels(message), [o["name"] for o in built["options"]] + ["取消"])
        self.assertEqual(backend.records, [])

    def test_twelve_options_are_all_buttons_without_the_typing_line(self):
        backend = Backend({"d1": [BOOKS12]})
        message = self.start(backend)["messages"][0]
        self.assertEqual(len(buttons(message)), 13)  # 12 个 + 取消
        self.assertEqual(labels(message)[-1], "取消")
        self.assertNotIn("查找", message["text"])

    def test_thirteen_options_ask_to_type_and_find_any_of_them(self):
        # 12-18 用户「超过 12 个才让输入匹配」：13 个起不列候选，打字在这一题的全部候选里匹配（原来 13–20 个列编号）
        backend = Backend({"d1": [{**BOOKS, "options": BOOKS["options"][:13]}]})
        message = self.start(backend)["messages"][0]
        self.assertEqual(labels(message), ["取消"])
        self.assertIn("输入名称或编码查找", message["text"])
        self.assertNotIn("1. 账套 01", message["text"])
        self.type(backend, "账套 13")  # 唯一对上就选上
        self.assertEqual(backend.records[-1][2], [{"key": BOOKS_KEY, "value": "B13"}])

    def test_long_names_are_cut_on_buttons_and_written_in_full(self):
        long = "บริษัท ตัวอย่างชื่อยาวมาก จำกัด สาขาที่หนึ่ง"
        backend = Backend({"d1": [{"kind": "location", "subject": "x", "label": "",
                                   "options": [{"code": "W1", "name": long}, {"code": "W2", "name": "สั้น"}]}]})
        message = self.start(backend)["messages"][0]
        self.assertTrue(all(len(label) <= 20 for label in labels(message)))
        self.assertIn(f"1. {long}", message["text"])

    def test_same_names_get_numbers_and_codes_in_the_text(self):
        # 11-19 真机：两件同名存货「น้ำแข็งหลอด」按钮一模一样，分不出是哪件——同名的改编号按钮，正文写「编码 名称」
        backend = Backend({"d1": [{"kind": "location", "subject": "x", "label": "",
                                   "options": [{"code": "__new__", "name": "新建"}, {"code": "IC-01", "name": "น้ำแข็งหลอด"},
                                               {"code": "IC-02", "name": "น้ำแข็งหลอด"}]}]})
        message = self.start(backend)["messages"][0]
        self.assertEqual(len(set(labels(message))), len(labels(message)))
        self.assertIn("2. IC-01 น้ำแข็งหลอด", message["text"])
        self.assertIn("3. IC-02 น้ำแข็งหลอด", message["text"])
        self.assertIn("1. 新建", message["text"])
        self.tap(backend, message, 2)
        self.assertEqual(backend.records[-1][2], [{"key": backend.records[-1][2][0]["key"], "value": "IC-02"}])

    def test_buttons_and_results_show_only_codes_a_person_knows(self):
        """D-135（12-27 三星）：没读到客户的销售票，按钮写成「@any · 散客」；打字搜到的客户写出 ERP 记录号。同 CC 卡片的 D-110。"""
        walk_in = {"code": "@any", "ref": "", "name": "散客"}
        rows = [{"code": "CUS-0001", "ref": "ก012", "name": "Somchai"}, {"code": "CUS-0002", "ref": "", "name": "Somsri"}]
        backend = Backend({"d1": [{**PARTY, "options": [walk_in]}]}, parties=rows)
        message = self.start(backend)["messages"][0]
        self.assertEqual(labels(message), ["散客", "取消"])
        found = self.type(backend, "som")["messages"][0]
        self.assertIn("1. ก012 Somchai", found["text"])
        self.assertIn("2. Somsri", found["text"])
        self.assertNotIn("CUS-", found["text"])
        done = self.tap(backend, found, 0)
        self.assertEqual(backend.records[-1][2], [{"key": PARTY_KEY, "value": "CUS-0001"}])  # 交的仍是记录号
        self.assertEqual(done["finished"][0]["answers"][0]["value_label"], "ก012 Somchai")

    def test_a_typed_customer_code_is_searched_not_taken_as_the_only_button(self):
        """代码审查 12-28（D-199）：题上只有按历史推荐的那一个按钮（没编号）、请人打编码，打「001」原来选中的是推荐的那个，还按账套记住。"""
        usual = {"code": "U-1", "name": "Usual", "hint": True}
        rows = [{"code": "001", "name": "Somchai"}, {"code": "1", "name": "Somsri"}]
        for name, typed in (("Usual", "001"), ("Usual", "1"), ("A name far too long for a LINE button", "001")):
            backend = Backend({"d1": [{**PARTY, "options": [{**usual, "name": name}]}]}, parties=rows)
            self.payload = {}
            self.start(backend)
            self.assertIn("Som", self.type(backend, typed)["messages"][0]["text"], (name, typed))
            self.assertFalse(backend.records, (name, typed))
        self.assertIn("Som", self.type(backend, "001")["messages"][0]["text"])  # 搜出来的列表里再打编码，也不当序号
        self.assertFalse(backend.records)
        self.type(backend, "1")  # 列表带编号：打 1 就是第一个
        self.assertEqual(backend.records[-1][2][0]["value"], "001")

    def test_a_listed_choice_shows_its_reference_and_is_found_by_it(self):
        rows = [{"code": f"CUS-{i:04d}", "ref": f"ก{i:03d}", "name": "Somchai"} for i in range(1, 3)]
        message = self.start(Backend({"d1": [{**PARTY, "search": "", "options": rows}]}))["messages"][0]
        self.assertEqual(labels(message)[:2], ["ก001 · Somchai", "ก002 · Somchai"])
        many = [{"code": f"CUS-{i:04d}", "ref": f"ก{i:03d}", "name": f"Somchai {i}"} for i in range(1, 15)]
        backend = Backend({"d1": [{**PARTY, "search": "", "options": many}]})
        self.payload = {}
        self.start(backend)
        self.type(backend, "ก007")
        self.assertEqual(backend.records[-1][2], [{"key": PARTY_KEY, "value": "CUS-0007"}])

    def test_search_question_offers_the_preselected_value_and_the_prompt(self):
        backend = Backend({"d1": [{**PARTY, "value": "S01", "value_label": "ABC Co", "source": c.HISTORY}]})
        message = self.start(backend)["messages"][0]
        self.assertEqual(labels(message), ["S01 · ABC Co", "取消"])  # 对方档照 Express 的「代码 · 名称」（12-14）
        self.assertIn("输入名称或编码查找", message["text"])

    def test_search_question_preselected_new_shows_the_new_word_not_the_code(self):
        """12-02 真机：物料题（打字查）预选「新建」时按钮露出原码「__new__」——按选项同一规则取词条。"""
        item = {"kind": "item", "subject": "sales|0000000000000|x", "label": "ของใหม่", "search": "products",
                "value": "__new__", "value_label": "", "source": c.RULE}
        message = self.start(Backend({"d1": [item]}))["messages"][0]
        self.assertEqual(labels(message), ["新建", "取消"])
        self.assertNotIn("__new__", message["text"])

    def test_postback_data_carries_index_not_value_and_fits(self):
        backend = Backend({"d1": [BOOKS12]})
        message = self.start(backend)["messages"][0]
        for item in buttons(message):
            raw = item["action"]["data"]
            self.assertLessEqual(len(raw.encode("utf-8")), ask.DATA_MAX)
            self.assertTrue(ask.is_step(raw))
            params = parse_qs(raw)
            self.assertEqual(params["a"], [ask.ACTION])
            self.assertNotIn("B01", raw)
            self.assertIn("b", params)
        self.assertEqual(parse_qs(data(message, 0))["q"], [BOOKS_KEY])

    def test_questions_line_cannot_ask_are_left(self):
        # 选项要填的不是数字（不认得的 entry）：LINE 问不了，记进 left
        odd = {**COST, "options": [{"code": "none"}, {"code": "given", "entry": {"input": "date"}}]}
        backend = Backend({"d1": [odd]})
        out = self.start(backend)
        self.assertEqual(out["status"], ask.IDLE)
        self.assertEqual(out["finished"][0]["left"], [c.item_key("cost_basis", "line-1")])

    def test_nothing_to_ask(self):
        backend = Backend({"d1": [{**PAY, "value": "cash", "source": c.REMEMBERED}]})
        out = self.start(backend)
        self.assertEqual((out["status"], out["messages"]), (ask.IDLE, []))
        self.assertEqual(out["finished"][0]["ref"], "I-1")
        self.assertFalse(ask.asking(self.payload))


class Answer(Fixture):
    def test_tap_records_then_next_question_then_finished(self):
        backend = Backend({"d1": [PAY, {**PARTY, "value": "S01", "value_label": "ABC Co", "source": c.RULE}]})
        first = self.start(backend)["messages"][0]
        self.assertEqual(first["text"].splitlines()[1], "供应商编号")  # 对方档题目照 Express 栏名（12-14）
        second = self.tap(backend, first, 0)["messages"][0]
        self.assertEqual(backend.records[-1], ("C1", ["d1"], [{"key": PARTY_KEY, "value": "S01"}]))
        self.assertEqual(second["text"].splitlines()[1], "付款方式")
        out = self.tap(backend, second, 1)
        self.assertEqual(out["status"], ask.IDLE)
        self.assertEqual([a["value"] for a in out["finished"][0]["answers"]], ["S01", "credit"])
        self.assertEqual(out["finished"][0]["answers"][1]["value_label"], "赊账")
        self.assertFalse(ask.asking(self.payload))

    def test_typed_search_lists_results_and_tap_records(self):
        backend = Backend({"d1": [PARTY]}, parties=[{"code": "S01", "name": "ABC Co"}, {"code": "S02", "name": "ABD Ltd"},
                                                    {"code": "S03", "name": "XYZ"}])
        self.start(backend)
        out = self.type(backend, "ab")
        message = out["messages"][0]
        self.assertIn("1. S01 ABC Co", message["text"])
        self.assertEqual(labels(message), ["1", "2", "取消"])
        done = self.tap(backend, message, 1)
        self.assertEqual(backend.records[-1][2], [{"key": PARTY_KEY, "value": "S02"}])
        self.assertEqual(done["finished"][0]["answers"][0]["value_label"], "S02 ABD Ltd")

    def test_typed_search_more_results_say_narrow_it_down(self):
        backend = Backend({"d1": [PARTY]}, parties=[{"code": f"S{i:02d}", "name": "ABC"} for i in range(20)])
        self.start(backend)
        message = self.type(backend, "abc")["messages"][0]
        self.assertIn("结果过多", message["text"])
        self.assertEqual(len(buttons(message)), 13)

    def test_names_found_only_by_forgiving_a_letter_are_said_to_be_similar(self):
        """服务端搜到的都是错一个字才对上的：上面写明是名称相近的，不替人选；有真对得上的不写（12-27 D-137）。"""
        backend = Backend({"d1": [PARTY]}, parties=[{"code": "S01", "name": "Bangkok Paper"}])
        self.start(backend)
        backend.search = lambda _company, _doc, _kind, txt, *_rest: {"options": [{"code": "S01", "name": "Bangkok Paper"}], "more": False,
                                                                     "similar": txt == "bangkck"}
        message = self.type(backend, "bangkck")["messages"][0]
        self.assertEqual(message["text"].splitlines()[0], "No exact match. Similar names:")
        self.assertEqual((labels(message)[0], backend.records), ("1", []))
        self.assertNotIn("Similar names", self.type(backend, "bangkok")["messages"][0]["text"])
        # 靠看不见的栏（分类、简称……）零错字对上的，编码、名称里都没有这个字：不写（12-27 D-141）
        self.assertNotIn("Similar names", self.type(backend, "papers")["messages"][0]["text"])

    def test_no_match_reasks_without_recording(self):
        backend = Backend({"d1": [PARTY]}, parties=[{"code": "S01", "name": "ABC"}])
        self.start(backend)
        out = self.type(backend, "zzz")
        self.assertEqual(out["messages"][0]["text"], "没有找到「zzz」")
        self.assertEqual(out["messages"][1]["text"].splitlines()[1], "供应商编号")  # 对方档题目照 Express 栏名（12-14）
        self.assertEqual(backend.records, [])

    def test_unrelated_text_does_not_move_on(self):
        backend = Backend({"d1": [{**PAY, "value": "credit", "source": c.RULE}]})
        self.start(backend)
        out = self.type(backend, "hello")
        self.assertEqual(out["status"], ask.ASKING)
        self.assertEqual(out["messages"][1]["text"].splitlines()[1], "付款方式")
        self.assertEqual(backend.records, [])
        self.assertIsNone(ask.text({}, "hello", backend=backend))  # 没在答题：交回产品

    def test_wrong_answer_says_why_and_asks_again(self):
        backend = Backend({"d1": [PAY]})
        message = self.start(backend)["messages"][0]
        backend.refuse.add("cash")
        out = self.tap(backend, message, 0)
        self.assertEqual(out["messages"][0]["text"], "产品不收")
        self.assertEqual(out["messages"][1]["text"].splitlines()[1], "付款方式")
        self.assertTrue(ask.asking(self.payload))
        backend.refuse.clear()
        self.assertEqual(self.tap(backend, out["messages"][1], 1)["status"], ask.IDLE)

    def gone(self, *docs, refuse=False):
        """出「应付科目」题以后，主档读回、这一题不再问；``docs`` 是重判后还在的题。"""
        row = {"kind": "mrerp_default", "subject": "ap_account", "label": "应付科目",
               "options": [{"code": f"21{n:02d}-01", "name": f"21{n:02d}-01 · เจ้าหนี้ {n}"} for n in range(14)]}
        backend = Backend({"d1": [row, *docs]})
        backend.settings = []

        def record_setting(company, doc_ids, question, value):
            backend.settings.append((company, list(doc_ids), question["kind"], question["subject"], value))
            return {"refused": "产品不收"} if refuse else backend.card(company, doc_ids)

        backend.record_setting = record_setting
        self.start(backend)
        found = self.type(backend, "เจ้าหนี้ 1")["messages"][0]
        self.assertIn("1. 2101-01 · เจ้าหนี้ 1\n", found["text"])  # 科目号不写两遍
        backend.docs["d1"] = list(docs)
        return backend, found

    def test_a_setting_no_longer_asked_keeps_what_the_person_picked(self):
        """D-136（12-27 三星）：答案键不在卡上，原来一直回「已失效」+ 同一题，只能取消。"""
        backend, found = self.gone()
        done = self.tap(backend, found, 0)
        self.assertEqual(backend.settings, [("C1", ["d1"], "mrerp_default", "ap_account", "2101-01")])
        self.assertEqual((done["status"], done["messages"], done["finished"][0]["answers"][0]["value"]), (ask.IDLE, [], "2101-01"))

    def test_a_setting_no_longer_asked_goes_on_to_the_next_question(self):
        backend, found = self.gone(PAY)
        out = self.tap(backend, found, 0)
        self.assertEqual((out["status"], len(out["messages"])), (ask.ASKING, 1))
        self.assertIn("付款方式", out["messages"][0]["text"])

    def test_a_question_that_is_gone_is_said_once_and_never_asked_again(self):
        for product_refuses in (False, True):
            self.payload = {}
            if product_refuses:
                backend, message = self.gone(refuse=True)
            else:
                backend = Backend({"d1": [PAY]})
                message = self.start(backend)["messages"][0]
                backend.docs["d1"] = []
            out = self.tap(backend, message, 0)
            self.assertEqual((out["status"], len(out["messages"]), len(out["finished"])), (ask.IDLE, 1, 1))
            self.assertEqual(out["finished"][0]["answers"], [])

    def test_value_not_offered_reasks(self):
        backend = Backend({"d1": [PAY]})
        message = self.start(backend)["messages"][0]
        self.payload[ask.KEY]["current"]["shown"][0] = "cheque"  # 判定那边选项已经变了
        out = self.tap(backend, message, 0)
        self.assertEqual(out["messages"][0]["text"], "此选项已失效")
        self.assertTrue(ask.asking(self.payload))

    def test_cancel_stops_this_batch(self):
        backend = Backend({"d1": [PAY]})
        message = self.start(backend)["messages"][0]
        out = self.tap(backend, message, len(buttons(message)) - 1)
        self.assertEqual(out["status"], ask.IDLE)
        self.assertEqual(out["cancelled"][0]["doc_ids"], ["d1"])
        self.assertEqual(backend.records, [])

    def test_old_buttons_do_nothing(self):
        backend = Backend({"d1": [PAY, {**PARTY, "value": "S01", "value_label": "ABC Co", "source": c.RULE}]})
        first = self.start(backend)["messages"][0]
        self.tap(backend, first, 0)
        out = self.tap(backend, first, 0)  # 上一题的按钮
        self.assertEqual((out["status"], out["messages"][0]["text"]), (ask.STALE, "此选项已失效"))
        self.assertEqual(len(backend.records), 1)
        forged = data(first, 0).replace("b=t1", "b=t9")
        self.assertEqual(ask.postback(self.payload, forged, backend=backend)["status"], ask.STALE)

    def test_answer_is_only_for_the_owner(self):
        backend = Backend({"d1": [PAY]})
        message = self.start(backend)["messages"][0]
        backend.denied.add("u@x")
        self.assertEqual(self.tap(backend, message, 0)["status"], ask.STALE)
        self.assertEqual(backend.records, [])

    def test_condition_skips_question_when_not_met(self):
        backend = Backend({"d1": [PAY, WHERE]})
        message = self.start(backend)["messages"][0]
        self.assertEqual(self.tap(backend, message, 0)["status"], ask.IDLE)  # 现金：不问仓
        backend = Backend({"d2": [PAY, WHERE]})
        self.payload = {}
        message = self.start(backend, doc_ids=("d2",))["messages"][0]
        out = self.tap(backend, message, 1)  # 赊账：接着问仓
        self.assertEqual(out["messages"][0]["text"].splitlines()[1], "仓库")

    def test_the_item_is_asked_before_the_expense_account_whatever_order_they_come_in(self):
        # 12-22：LINE 一次只出一题。费用科目等物料题：物料先问，答「记费用」才问科目，选「新建」就不问
        item = {"kind": "item", "subject": "purchase|1|ice", "label": "Ice", "options": [{"code": "__new__"}, {"code": "__expense__"}]}
        account = {"kind": "account", "subject": "purchase|1|ice", "label": "Ice", "options": [{"code": "51-01", "name": "Exp"}],
                   "when": {"kind": "item", "subject": item["subject"], "value": "__expense__"}}
        for asked in ([account, item], [item, account]):
            for picked, more in ((0, False), (1, True)):
                with self.subTest(first=asked[0]["kind"], picked=picked):
                    self.payload = {}
                    backend = Backend({"d1": asked})
                    message = self.start(backend)["messages"][0]
                    self.assertIn("物料", message["text"])
                    out = self.tap(backend, message, picked)
                    self.assertEqual(any("51-01" in str(row) or "Exp" in str(row) for row in out.get("messages") or ()), more)
                    if not more:
                        self.assertEqual(out["status"], ask.IDLE)


class NewItemUnit(Fixture):
    """没写单位的新物料（12-22）：物料选「新建」接着问单位；选了已有物料不问；单位多于 12 个打关键词找，答案按单位记。"""

    ITEM = {"kind": "item", "subject": "purchase|1|item", "label": "ของใหม่", "options": [{"code": "P1", "name": "มีแล้ว"}, {"code": "__new__"}]}

    def backend(self, count):
        return Backend({"d1": [self.ITEM, {"kind": "unit", "subject": self.ITEM["subject"], "label": "ของใหม่",
                                           "options": [{"code": f"U{n:02d}", "name": f"หน่วย {n:02d}"} for n in range(count)],
                                           "when": {"kind": "item", "subject": self.ITEM["subject"], "value": "__new__"}}]})

    def test_asked_only_after_new_and_remembered_as_the_unit(self):
        backend = self.backend(3)
        self.assertEqual(self.tap(backend, self.start(backend)["messages"][0], 0)["status"], ask.IDLE)
        backend, self.payload = self.backend(3), {}
        out = self.tap(backend, self.start(backend)["messages"][0], 1)
        self.assertEqual(labels(out["messages"][0]), ["หน่วย 00", "หน่วย 01", "หน่วย 02", "取消"])
        self.assertEqual(self.tap(backend, out["messages"][0], 2)["status"], ask.IDLE)
        self.assertEqual(backend.memory[("unit", self.ITEM["subject"])], "U02")

    def test_a_long_unit_table_is_searched_by_typing(self):
        backend = self.backend(30)
        out = self.tap(backend, self.start(backend)["messages"][0], 1)
        self.assertEqual(labels(out["messages"][0]), ["取消"])
        found = self.type(backend, "หน่วย 2")["messages"][0]
        self.assertIn("หน่วย 21", found["text"])
        self.assertNotIn("หน่วย 11", found["text"])


class SeveralParties(Fixture):
    """同税号几个对方档（12-14 用户）：候选不超过 12 个用按钮；超出不跳网页，打关键词只在这一题的候选里匹配。"""

    OPTIONS = [{"code": f"X-{n:03d}", "name": f"Customer X (สาขา-Branch {n})"} for n in range(15)]

    def backend(self):
        return Backend({"d1": [{"kind": "party", "subject": "sales|0100000000001|grp:-", "label": "Customer X",
                                "direction": "sales", "options": self.OPTIONS}]})

    def test_more_than_twelve_ask_to_type_and_match_only_the_candidates(self):
        backend = self.backend()
        message = self.start(backend)["messages"][0]
        self.assertEqual(labels(message), ["取消"])  # 不列按钮，提示打名称或编码
        self.assertIn("输入名称或编码查找", message["text"])
        several = self.type(backend, "Branch 1")["messages"][0]  # Branch 1、10–14：几个就列出来
        self.assertEqual(len(labels(several)) - 1, 6)
        self.assertEqual(backend.records, [])
        self.type(backend, "x-012")  # 唯一对上就选上
        self.assertEqual(backend.records[-1][2][0]["value"], "X-012")

    def test_no_match_says_so_and_asks_again(self):
        backend = self.backend()
        self.start(backend)
        reply = self.type(backend, "Makro")["messages"]
        self.assertEqual(len(reply), 2)
        self.assertEqual(backend.records, [])


class ManyOptions(Fixture):
    """12-18：选项题超过 12 个都打字查找（共用件 ``line_ui.pick``），全部候选都找得到（原来第 21 个以后选不到），结果超过 12 个列前 12 个、
    末行请多输入几个字，不悄悄截断。"""

    WORDS = {**TEXTS, "guide.line.choose": "选择{label}", "guide.line.search.location": "输入仓库名称或编号查找",
             "guide.line.search.party": "输入名称、编号或税号查找"}

    def backend(self, count, kind="location", **extra):
        raw = {"kind": kind, "subject": f"{kind}-{count}", "label": "",
               "options": [{"code": f"W{n:02d}", "name": f"仓 {n:02d}"} for n in range(1, count + 1)], **extra}
        backend = Backend({"d1": [raw]})
        backend.text = lambda key: self.WORDS.get(key, key)
        return backend, c.item_key(kind, raw["subject"])

    def test_first_line_says_choose_and_the_second_names_the_fields(self):
        for count in (13, 21, 30):
            self.payload = {}
            backend, _key = self.backend(count)
            message = self.start(backend)["messages"][0]
            self.assertEqual(message["text"].splitlines()[1:], ["选择仓库", "输入仓库名称或编号查找"], count)
            self.assertEqual(labels(message), ["取消"], count)

    def test_a_title_that_already_says_choose_is_not_wrapped_again(self):
        """集成 12-19：提问重做（12-16）的题目 ``choice.ask.*`` 本身就是「选择 X」，第一行照题目，不再套「选择{label}」成「选择选择仓库」。"""
        self.payload = {}
        backend, _key = self.backend(13, title_key="choice.ask.location")
        words = {**self.WORDS, "choice.ask.location": "选择仓库"}
        backend.text = lambda key: words.get(key, key)
        lines = self.start(backend)["messages"][0]["text"].splitlines()
        self.assertIn("选择仓库", lines)
        self.assertNotIn("选择选择仓库", lines)

    def test_any_option_can_be_found_and_one_match_is_taken(self):
        for count in (13, 21, 30):
            self.payload = {}
            backend, key = self.backend(count)
            self.start(backend)
            self.type(backend, f"W{count:02d}")  # 最后一个（原来第 21 个以后选不到）
            self.assertEqual(backend.records[-1][2], [{"key": key, "value": f"W{count:02d}"}], count)

    def test_free_question_with_many_options_lists_twelve_and_still_finds_the_rest(self):
        """code-review 12-18：可自填的题选项超过 12 个，正文只列 12 个（不堆满 5000 字被截掉）；打的字先在全部选项里对上，对不上才原样作答。"""
        for count in (13, 30, 400):
            self.payload = {}
            backend, key = self.backend(count, kind="cost_basis")
            message = self.start(backend)["messages"][0]
            self.assertEqual(len(buttons(message)), 13, count)  # 12 个 + 取消
            self.assertEqual(labels(message)[-2], "仓 12", count)  # 列到第 12 个（名称短，按钮就是全名）
            self.assertNotIn("仓 13", message["text"])
            self.assertIn("输入名称或编码查找", message["text"])  # 明说后面还有、可以打字找
            self.assertLess(len(message["text"]), 5000, count)
            self.type(backend, f"w{count:02d}")  # 第 13 个以后的按编码对上（不分大小写）
            self.assertEqual(backend.records[-1][2], [{"key": key, "value": f"W{count:02d}"}], count)
        self.payload = {}
        backend, key = self.backend(30, kind="cost_basis")
        self.start(backend)
        self.type(backend, "别的写法")  # 对不上：原样作答（同 CC 引导卡「其他」）
        self.assertEqual(backend.records[-1][2], [{"key": key, "value": "别的写法"}])

    def test_more_than_twelve_matches_list_twelve_and_ask_for_more(self):
        for count in (13, 21, 30):
            self.payload = {}
            backend, key = self.backend(count)
            self.start(backend)
            message = self.type(backend, "仓")["messages"][0]
            self.assertEqual(len(buttons(message)), 13, count)  # 12 个编号 + 取消
            self.assertIn("12. W12 仓 12", message["text"])
            self.assertNotIn("13. ", message["text"])
            self.assertIn("结果过多", message["text"])
            narrowed = self.type(backend, "W1")["messages"][0]  # 打得更准：第 12 个以后的也列得出来（W10 起）
            self.assertIn("W13 仓 13", narrowed["text"])
            self.assertNotIn("结果过多", narrowed["text"])
            self.tap(backend, narrowed, 3)
            self.assertEqual(backend.records[-1][2], [{"key": key, "value": "W13"}])
            self.assertEqual(backend.records[-1][2][0]["key"], key)

    def test_typed_digits_are_codes_not_positions_while_only_the_prompt_is_shown(self):
        backend, key = self.backend(13, value="W02", source=c.RULE)  # 推荐项占一个按钮（同 ``line_ui.pick`` 口径）
        message = self.start(backend)["messages"][0]
        self.assertEqual(labels(message), ["仓 02", "取消"])
        found = self.type(backend, "1")["messages"][0]  # 不是「第 1 个按钮」：在候选里找编码 / 名称含「1」的
        self.assertEqual(backend.records, [])
        self.assertEqual(labels(found), ["1", "2", "3", "4", "5", "取消"])  # W01、W10–W13
        self.payload = {}
        backend, key = self.backend(13, value="W02", source=c.RULE)
        self.tap(backend, self.start(backend)["messages"][0], 0)
        self.assertEqual(backend.records[-1][2], [{"key": key, "value": "W02"}])

    def test_server_search_question_names_its_fields(self):
        backend = Backend({"d1": [PARTY]})
        backend.text = lambda key: self.WORDS.get(key, key)
        message = self.start(backend)["messages"][0]
        self.assertEqual(message["text"].splitlines()[1:], ["选择供应商编号", "ABC", "输入名称、编号或税号查找"])

    def test_option_needing_a_number_still_asks_for_it_when_found_by_typing(self):
        raw = {"kind": "unit", "subject": "line-9", "label": "",
               "options": [{"code": f"U{n:02d}", "name": f"单位 {n:02d}"} for n in range(12)]
               + [{"code": "factor", "name": "填换算", "entry": {"input": "number", "min_exclusive": "0"}}]}
        backend = Backend({"d1": [raw]})
        self.assertEqual(labels(self.start(backend)["messages"][0]), ["取消"])
        prompt = self.type(backend, "填换算")["messages"][0]
        self.assertIn("输入大于 0 的数字", prompt["text"])
        self.assertEqual(backend.records, [])
        self.type(backend, "12")
        self.assertEqual(backend.records[-1][2][0]["value"], "factor:12")


class Head(Fixture):
    """12-14：产品识别完先问开头这段（账套组 + 对方档，同 CC 卡顺序）、再问自己的存货追问、最后整份判定（``head`` / ``asked``）。"""

    SEVERAL = {"kind": "party", "subject": "purchase|0105550000001|grp:-", "label": "ABC",
               "options": [{"code": "S001", "name": "ABC Co"}, {"code": "S002", "name": "ABC Co"}]}

    def test_head_asks_the_account_set_and_the_party_only(self):
        backend = Backend({"d1": [PAY, self.SEVERAL, BOOKS12]})
        first = ask.enqueue(self.payload, "C1", ["d1"], ref="I-1", backend=backend, head=True)["messages"][0]
        self.assertIn("账套", first["text"])
        second = self.tap(backend, first, 0)["messages"][0]
        self.assertIn("供应商编号", second["text"])
        done = self.tap(backend, second, 1)
        self.assertEqual(done["finished"][0]["ref"], "I-1")  # 付款不在开头这段：这一段问完
        self.assertEqual([row["key"] for row in done["finished"][0]["answers"]], [BOOKS_KEY, c.item_key("party", self.SEVERAL["subject"])])

    def test_the_full_pass_skips_what_the_head_asked(self):
        backend = Backend({"d1": [PAY, self.SEVERAL]})
        head = ask.enqueue(self.payload, "C1", ["d1"], ref="I-1", backend=backend, head=True)
        done = self.tap(backend, head["messages"][0], 0)
        asked = [row["key"] for row in done["finished"][0]["answers"]]
        rest = ask.enqueue(self.payload, "C1", ["d1"], ref="I-1", backend=backend, asked=asked)["messages"][0]
        self.assertIn("付款方式", rest["text"])

    def test_head_without_those_questions_finishes_at_once(self):
        backend = Backend({"d1": [PAY]})
        self.assertTrue(ask.enqueue(self.payload, "C1", ["d1"], ref="I-1", backend=backend, head=True)["finished"])
        self.assertFalse(ask.asking(self.payload))


class Queue(Fixture):
    def test_new_ticket_waits_and_answers_stay_on_their_ticket(self):
        backend = Backend({"d1": [PAY], "d2": [{**PARTY, "value": "S01", "value_label": "ABC Co", "source": c.RULE}]})
        first = self.start(backend)["messages"][0]
        queued = self.start(backend, doc_ids=("d2",), ref="I-2", heading="DEF · INV-2")
        self.assertEqual((queued["status"], queued["messages"], queued["finished"]), (ask.QUEUED, [], []))
        out = self.tap(backend, first, 0)
        self.assertEqual(backend.records[-1][1], ["d1"])  # 只记给当前这张
        self.assertEqual([b["ref"] for b in out["finished"]], ["I-1"])
        self.assertEqual(out["status"], ask.ASKING)
        self.assertEqual(out["messages"][0]["text"].splitlines()[:2], ["DEF · INV-2", "供应商编号"])
        self.assertEqual(self.tap(backend, first, 1)["status"], ask.STALE)  # 前一张的按钮不会答到这一张

    def test_ticket_without_questions_is_finished_at_once_while_asking(self):
        backend = Backend({"d1": [PAY], "d2": []})
        self.start(backend)
        out = self.start(backend, doc_ids=("d2",), ref="I-2")
        self.assertEqual([b["ref"] for b in out["finished"]], ["I-2"])
        self.assertEqual(out["status"], ask.ASKING)
        self.assertEqual(self.payload[ask.KEY]["current"]["ref"], "I-1")

    def test_a_ticket_still_reading_its_masters_says_so_when_finished(self):
        """12-03 E11-B：在等电脑读主档（会自己好）的单问完交回时带 ``waiting``，产品可等读完再交一次；要人处理的不带。"""
        reading = self.start(Backend({}, waits={"d1": c.WAIT_READING}))
        self.assertEqual(reading["finished"][0]["waiting"], [{"doc_id": "d1", "reason": "", "wait": "reading"}])
        for wait in (c.WAIT_OFFLINE, c.WAIT_NO_WRITER, ""):
            self.payload = {}
            out = self.start(Backend({}, waits={"d1": wait}))
            self.assertNotIn("waiting", out["finished"][0], wait)
        self.payload = {}
        self.assertNotIn("waiting", self.start(Backend({"d1": []}))["finished"][0])

    def test_remembered_answer_lets_the_next_ticket_skip(self):
        backend = Backend({"d1": [PAY], "d2": [PAY]})
        first = self.start(backend)["messages"][0]
        self.start(backend, doc_ids=("d2",), ref="I-2")
        out = self.tap(backend, first, 0)
        self.assertEqual([b["ref"] for b in out["finished"]], ["I-1", "I-2"])
        self.assertEqual(out["status"], ask.IDLE)

    def test_cancel_moves_to_the_next_ticket(self):
        backend = Backend({"d1": [PAY], "d2": [PAY]})
        message = self.start(backend)["messages"][0]
        self.start(backend, doc_ids=("d2",), ref="I-2", heading="DEF")
        out = self.tap(backend, message, len(buttons(message)) - 1)
        self.assertEqual([b["ref"] for b in out["cancelled"]], ["I-1"])
        self.assertEqual(out["messages"][0]["text"].splitlines()[0], "DEF")

    def test_stop_drops_everything(self):
        backend = Backend({"d1": [PAY], "d2": [PAY]})
        message = self.start(backend)["messages"][0]
        self.start(backend, doc_ids=("d2",), ref="I-2")
        self.assertEqual([b["ref"] for b in ask.pending(self.payload)], ["I-1", "I-2"])
        self.assertEqual(len(ask.stop(self.payload)), 2)
        self.assertFalse(ask.asking(self.payload))
        self.assertEqual(self.tap(backend, message, 0)["status"], ask.STALE)

    def test_session_key_is_separate(self):
        self.assertNotEqual(ask.KEY, "items")  # ERP line_items / Cowork line.items 用 items
        self.assertEqual(ask.ACTION, "precheck")


UNIT = {"kind": "unit", "subject": "unit|purchase|A1|กล่อง", "label": "สินค้า A",
        "options": [{"code": "BOX", "name": "กล่อง ×12"}, {"code": "factor", "entry": {"input": "number", "min_exclusive": "0"}}]}
COST_KEY, UNIT_KEY = c.item_key("cost_basis", "line-1"), c.item_key(UNIT["kind"], UNIT["subject"])


class Entries(Fixture):
    """要另填数的题（主会话 11-19：LINE 里也要问完）：点了带 entry 的选项接着打数字；可自己填的题（free）打字作答。"""

    def entry_prompt(self, backend, item, index):
        message = self.start(backend)["messages"][0]
        return message, self.tap(backend, message, index)["messages"][0]

    def test_tapping_an_entry_option_asks_for_a_number(self):
        backend = Backend({"d1": [COST]})
        first, prompt = self.entry_prompt(backend, COST, 1)
        self.assertEqual(labels(first), ["不结转", "填单位成本", "取消"])
        self.assertIn("或直接输入", first["text"])  # 出库成本可自己填（guide.FREE_KINDS）
        self.assertEqual(prompt["text"].splitlines()[-2:], ["填单位成本", "输入大于 0 的数字"])
        self.assertEqual(labels(prompt), ["取消"])
        self.assertEqual(backend.records, [])  # 点了选项还没填数：不记

    def test_typed_numbers_are_normalised_and_sent_as_code_colon_number(self):
        for typed, value in (("1,234.50", "given:1234.50"), ("฿100", "given:100"), (" 12.5 ", "given:12.5")):
            with self.subTest(typed=typed):
                self.payload = {}
                backend = Backend({"d1": [COST]})
                self.entry_prompt(backend, COST, 1)
                out = self.type(backend, typed)
                self.assertEqual(backend.records[-1][2], [{"key": COST_KEY, "value": value}])
                self.assertEqual(out["status"], ask.IDLE)
                self.assertEqual(out["finished"][0]["answers"][0]["value"], value)

    def test_unit_factor(self):
        backend = Backend({"d1": [UNIT]})
        first, prompt = self.entry_prompt(backend, UNIT, 1)
        self.assertEqual(labels(first), ["กล่อง ×12", "填换算", "取消"])  # 选项名按 guide 的 label_key（guide.option.unit.factor）
        self.type(backend, "6")
        self.assertEqual(backend.records[-1][2], [{"key": UNIT_KEY, "value": "factor:6"}])

    def test_unreadable_or_out_of_range_numbers_ask_again(self):
        backend = Backend({"d1": [COST]})
        self.entry_prompt(backend, COST, 1)
        for typed in ("abc", "0", "-3", "(5)", "nan", "1 234", ""):
            with self.subTest(typed=typed):
                out = self.type(backend, typed)
                self.assertEqual(out["status"], ask.ASKING)
                self.assertEqual(out["messages"][0]["text"].splitlines()[-1], "输入大于 0 的数字")
        self.assertEqual(backend.records, [])
        self.type(backend, "7")
        self.assertEqual(backend.records[-1][2], [{"key": COST_KEY, "value": "given:7"}])

    def test_old_buttons_are_stale_while_waiting_for_the_number(self):
        backend = Backend({"d1": [COST]})
        first, prompt = self.entry_prompt(backend, COST, 1)
        self.assertEqual(self.tap(backend, first, 0)["status"], ask.STALE)  # 选项那条的按钮
        for item in buttons(prompt):
            self.assertLessEqual(len(item["action"]["data"].encode("utf-8")), ask.DATA_MAX)
        self.assertEqual(backend.records, [])

    def test_cancel_while_waiting_for_the_number(self):
        backend = Backend({"d1": [COST], "d2": [PAY]})
        _first, prompt = self.entry_prompt(backend, COST, 1)
        self.start(backend, doc_ids=("d2",), ref="I-2", heading="DEF")  # 等数时来新票：排在后面
        out = self.tap(backend, prompt, 0)
        self.assertEqual([b["ref"] for b in out["cancelled"]], ["I-1"])
        self.assertEqual(out["messages"][0]["text"].splitlines()[:2], ["DEF", "付款方式"])
        self.assertEqual(backend.records, [])

    def test_number_waiting_does_not_take_the_next_ticket(self):
        backend = Backend({"d1": [COST], "d2": [PAY]})
        self.entry_prompt(backend, COST, 1)
        self.assertEqual(self.start(backend, doc_ids=("d2",), ref="I-2")["status"], ask.QUEUED)
        out = self.type(backend, "15")
        self.assertEqual(backend.records[-1][1], ["d1"])
        self.assertEqual([b["ref"] for b in out["finished"]], ["I-1"])
        self.assertEqual(out["messages"][0]["text"].splitlines()[1], "付款方式")

    def test_free_question_takes_the_typed_text(self):
        backend = Backend({"d1": [COST]})
        self.start(backend)
        self.type(backend, "2")  # 自己填的题：没列编号时打的数字是值，不是选第 2 个
        self.assertEqual(backend.records[-1][2], [{"key": COST_KEY, "value": "2"}])

    def test_shared_expand_takes_code_colon_number(self):
        # 共用记答 contracts.expand 认「码:数」（主会话 11-19 定 A）：替身产品照 expand 展开后记住，这一题答完、不重问
        backend = Backend({"d1": [COST]})
        self.entry_prompt(backend, COST, 1)
        out = self.type(backend, "1,000")
        self.assertEqual(backend.records[-1][2], [{"key": COST_KEY, "value": "given:1000"}])
        self.assertEqual((out["status"], out["messages"]), (ask.IDLE, []))
        self.assertEqual(backend.memory[("cost_basis", "line-1")], "given:1000")

    def test_number_rules(self):
        entry = {"input": "number", "min_exclusive": "0"}
        self.assertEqual(ask.number(entry, "1,234.50"), "1234.50")
        self.assertEqual(ask.number(entry, "฿100"), "100")
        self.assertEqual(ask.number(entry, "1.5e3"), "1500")
        for bad in ("abc", "0", "-1", "(2)", "inf", "nan", ""):
            self.assertIsNone(ask.number(entry, bad), bad)
        self.assertEqual(ask.number({"input": "number", "min": "0"}, "0"), "0")
        self.assertIsNone(ask.number({"input": "number", "min": "1"}, "0.5"))


class RecommendedByHistory(unittest.TestCase):
    def test_the_customer_recommended_by_history_is_named_under_the_question_and_not_chosen(self):
        """D-199：散客记到哪个客户档，按 Express 历史推荐的排第一，题下写明依据；按钮要人点。"""
        from pearnly_core.write_precheck import line_ask

        question = {"kind": "party", "options": [{"code": "U-1", "name": "Usual", "hint": True, "note": "WHY"}, {"code": "C-1", "name": "A"}]}
        with mock.patch.object(line_ask, "_say", lambda backend, key, params=None: ""):
            self.assertEqual(line_ask._detail(question, None), "U-1 Usual · WHY")
            self.assertEqual(line_ask._detail({**question, "options": question["options"][1:]}, None), "")


class SiteBackend(unittest.TestCase):
    """站点那一份（``line_backend``）：记答走 ``api.record(guided=True)``；产品拒收（``frappe.throw``）整笔回滚、回原话：记答会提交，保存点那时早没了（D-184）。"""

    def load(self, record):
        frappe = types.ModuleType("frappe")
        calls = []

        class ValidationError(Exception):
            pass

        frappe.ValidationError = ValidationError
        frappe._ = lambda text: text
        frappe.session = types.SimpleNamespace(user="u@x")
        frappe.db = types.SimpleNamespace(commit=lambda: calls.append(("commit",)), rollback=lambda: calls.append(("rollback",)))
        frappe.clear_messages = lambda: calls.append(("clear",))
        api = types.ModuleType("pearnly_core.write_precheck.api")
        api.SEARCH_KINDS = ("parties",)
        api.card = lambda company, doc_ids: {}
        api.record = record
        products = types.ModuleType("pearnly_core.write_precheck.products")
        products.search = lambda *args: {"options": [{"code": "S1", "name": "A"}], "more": False}
        products.allowed = lambda user, company: True
        import pearnly_core.write_precheck as package

        modules = {"frappe": frappe, "pearnly_core.write_precheck.api": api, "pearnly_core.write_precheck.products": products}
        with mock.patch.dict(sys.modules, modules), mock.patch.object(package, "api", api, create=True), \
                mock.patch.object(package, "products", products, create=True):
            sys.modules.pop("pearnly_core.write_precheck.line_backend", None)
            module = importlib.import_module("pearnly_core.write_precheck.line_backend")
            sys.modules.pop("pearnly_core.write_precheck.line_backend", None)
        return module.BACKEND, calls, ValidationError

    def test_record_is_guided(self):
        seen = []
        backend, calls, _error = self.load(lambda company, doc_ids, answers, guided=False: seen.append(guided) or {"held": []})
        self.assertEqual(backend.record("C1", ["d1"], [{"key": "k", "value": "v"}]), {"held": []})
        self.assertEqual(seen, [True])
        self.assertEqual(calls, [("commit",)])  # 调用方写过的先落库

    def test_refused_rolls_back_only_the_answer(self):
        holder = {}

        def record(company, doc_ids, answers, guided=False):
            raise holder["error"]("编码已停用")

        backend, calls, error = self.load(record)
        holder["error"] = error
        self.assertEqual(backend.record("C1", ["d1"], []), {"refused": "编码已停用"})
        self.assertEqual(calls, [("commit",), ("rollback",), ("clear",)])

    def test_search_only_known_kinds(self):
        backend, _calls, _error = self.load(lambda *a, **k: {})
        self.assertEqual(backend.search("C1", "d1", "secret", "a", 0, 12), {"options": [], "more": False})
        self.assertEqual(backend.search("C1", "d1", "parties", "a", 0, 12)["options"][0]["code"], "S1")


if __name__ == "__main__":
    unittest.main()
