"""Claude 识别路线（ADR-022）的纯计算部分：硬性自检、Haiku→Opus 分级、结果格式，以及「三个产品每个识别入口都认 Claude 路线」
的源码守卫。不调接口、不花钱。"""
import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/pearnly_core"))
from pearnly_core.claude_ocr import engine, lines, rules, spec  # noqa: E402

GOOD_TAX = "0105546015062"  # 冰厂 SINCERE，校验位对


def doc(**kw):
    base = {"page": 1, "invoice_number": "IV001", "date": "2026-05-01", "total": "107.00", "subtotal": "100.00", "vat": "7.00",
            "seller_tax": GOOD_TAX, "buyer_tax": None, "lines": []}
    base.update(kw)
    return base


class Rules(unittest.TestCase):
    def test_thai_id_check_digit(self):
        self.assertTrue(rules.thai_id_ok(GOOD_TAX))
        self.assertTrue(rules.thai_id_ok("0-1055-46015-06-2"))
        self.assertFalse(rules.thai_id_ok("0105546015063"))
        self.assertFalse(rules.thai_id_ok("010554601506"))

    def test_clean_reading_needs_no_review(self):
        self.assertEqual(rules.voucher_problems({"entry": "enter", "documents": [doc()]}, 1), [])
        self.assertEqual(rules.voucher_problems({"entry": "not_invoice", "documents": []}, 1), [])

    def test_hard_checks(self):
        found = rules.voucher_problems({"entry": "enter", "documents": [doc(total="110.00"), doc(invoice_number=None),
                                                                        doc(seller_tax="0105546015063")]}, 1)
        self.assertTrue(any("subtotal + vat != total" in w for w in found))
        self.assertTrue(any("invoice_number missing" in w for w in found))
        self.assertTrue(any("check digit" in w for w in found))

    def test_vat_included_receipt_is_normal(self):
        # 含税小票：印的 Subtotal 就是含税合计（10-17 SM 小票 44 次误升级的原因）
        self.assertEqual(rules.voucher_problems({"entry": "enter", "documents": [doc(subtotal="107.00", vat="7.00")]}, 1), [])

    def test_multi_page_documents_read_short(self):
        read = {"entry": "enter", "documents": [doc()]}
        self.assertEqual(rules.voucher_problems(read, 2), [])
        self.assertTrue(any("pages but only" in w for w in rules.voucher_problems(read, 3)))

    def test_own_tax_correction(self):
        read = {"documents": [doc(buyer_tax="0105546015082"), doc(buyer_tax="0105549999999")]}
        self.assertEqual(rules.fix_own_tax(read, GOOD_TAX), 1)
        self.assertEqual(read["documents"][0]["buyer_tax"], GOOD_TAX)
        self.assertEqual(read["documents"][1]["buyer_tax"], "0105549999999")  # 差太多：是另一家，不改
        self.assertEqual(rules.fix_own_tax(read, "0000000000000"), 0)

    def test_a_wrong_company_tax_never_overwrites_a_right_reading(self):
        """公司资料里的税号自己校验位不对（填错一位）：票上读对的不许改成它，也不因此每张都交 Opus；转换字段那一步同样不改。"""
        from pearnly_core.tax_documents import claude_kinds
        wrong = GOOD_TAX[:-1] + str((int(GOOD_TAX[-1]) + 1) % 10)
        read = {"entry": "enter", "documents": [doc(buyer_tax=GOOD_TAX)]}
        self.assertEqual(rules.fix_own_tax(read, wrong), 0)
        self.assertEqual(rules.voucher_problems(read, 1), [])
        printed = {"seller_tax": "0105500000992", "buyer_tax": GOOD_TAX}
        self.assertIs(claude_kinds.with_own_buyer(printed, wrong), printed)
        self.assertEqual(claude_kinds.own_buyer(dict(printed, buyer_tax=wrong), wrong), wrong)  # 一位不差的照旧认作本公司

    def test_id_card_checks(self):
        body = "110040012345"
        valid = body + str((11 - sum(int(body[i]) * (13 - i) for i in range(12)) % 11) % 10)
        card = {"is_id_card": True, "people_id": valid, "first_name_th": "สมชาย", "last_name_th": "ใจดี", "date_of_birth_be": "01/01/2530"}
        self.assertEqual(rules.id_card_problems(card), [])
        wrong = valid[:-1] + str((int(valid[-1]) + 1) % 10)
        self.assertEqual(rules.id_card_problems(dict(card, people_id=wrong)), ["people_id fails the Thai ID check digit"])
        self.assertEqual(rules.id_card_problems(dict(card, last_name_th=None)), ["last_name_th missing"])
        self.assertEqual(rules.id_card_problems({"is_id_card": False}), [])


class Schema(unittest.TestCase):
    def test_structured_output_limits(self):
        """结构化输出里可为空（type 数组 / anyOf）的参数不能多（10-17 实测 36 个被拒），一律字符串。"""
        def unions(node):
            if isinstance(node, dict):
                here = 1 if isinstance(node.get("type"), list) or "anyOf" in node else 0
                return here + sum(unions(v) for v in node.values())
            if isinstance(node, list):
                return sum(unions(v) for v in node)
            return 0
        for kind, (_system, schema, _ask) in spec.SPECS.items():
            self.assertEqual(unions(schema), 0, kind)
            json.dumps(schema)

    def test_prompt_keeps_validated_rules(self):
        for phrase in ("hire-purchase", "Copying identifiers", "check digit", "R#", "credit", "50 ทวิ", "Buyer on slips"):
            self.assertIn(phrase, spec.VOUCHER_SYSTEM)


def streaming(create):
    """``messages.stream(...)`` 的替身（``engine`` 按流式发请求，取 ``get_final_message()``），回答同 ``create``。"""
    class Stream:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_final_message(self):
            return create(**self.kwargs)
    return Stream


class FakeClient:
    """按顺序回预设结果的假 Anthropic 客户端；记录每次请求。明细补读（``lines.SCHEMA``）的请求另记在 ``fill_calls``，
    按 ``fills`` 依次回答（``None`` = 输出超限），没预设就回「没印明细」。"""
    def __init__(self, *reads, fills=()):
        self.reads, self.calls, self.fills, self.fill_calls = list(reads), [], list(fills), []
        self.messages = SimpleNamespace(create=self.create, stream=streaming(self.create))

    def create(self, **kwargs):
        usage = SimpleNamespace(input_tokens=1000, output_tokens=200, cache_creation_input_tokens=0, cache_read_input_tokens=3000)
        if kwargs["output_config"]["format"]["schema"] is lines.SCHEMA:
            self.fill_calls.append(kwargs)
            read = self.fills.pop(0) if self.fills else {"lines": [], "printed_subtotal": ""}
            if read is None:
                return SimpleNamespace(stop_reason="max_tokens", usage=usage, content=[])
        else:
            self.calls.append(kwargs)
            read = self.reads.pop(0)
            if read is SchemaFailed:
                return SimpleNamespace(stop_reason="schema_enforcement_failed", usage=usage,
                                       content=[SimpleNamespace(type="text", text='{"doc_kind": "tax')])
            if isinstance(read, Cut):  # 输出写到 max_tokens 被截断：回截断处之前的原文
                return SimpleNamespace(stop_reason="max_tokens", usage=usage, content=[SimpleNamespace(type="text", text=read.text)])
        return SimpleNamespace(stop_reason="end_turn", usage=usage,
                               content=[SimpleNamespace(type="text", text=json.dumps(read))])


class SchemaFailed:
    """Opus 5.6 起的停止原因 ``schema_enforcement_failed``：HTTP 200，内容没写完、不合 schema。"""


class Cut:
    """一次被 ``max_tokens`` 截断的输出：完整读法的 JSON 原文在 ``at`` 处断开（``at`` 为子串时断在它出现的地方）。"""
    def __init__(self, read, at):
        text = json.dumps(read, ensure_ascii=False)
        self.text = text[:text.index(at)] if isinstance(at, str) else text[:at]


def reading(*docs, entry="enter"):
    return {"doc_kind": "tax_invoice", "entry": entry, "copy_marking": "none", "documents": list(docs), "uncertain": []}


class Engine(unittest.TestCase):
    def test_haiku_only_when_checks_pass(self):
        client = FakeClient(reading(doc()))
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertFalse(out["escalated"])
        self.assertEqual([c["model"] for c in client.calls], [engine.HAIKU])
        call = client.calls[0]
        self.assertEqual(call["output_config"]["effort"], "low")
        self.assertEqual(call["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertNotIn("thinking", call)  # Opus 5.5 关不掉思考，只用 effort 控

    def test_escalates_to_opus_with_hint(self):
        client = FakeClient(reading(doc(seller_tax="0105546015063")), reading(doc()))
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertTrue(out["escalated"])
        self.assertEqual([c["model"] for c in client.calls], [engine.HAIKU, engine.OPUS])
        self.assertIn("check digit", client.calls[1]["messages"][0]["content"][-1]["text"])
        self.assertEqual(out["read"]["documents"][0]["seller_tax"], GOOD_TAX)
        self.assertGreater(out["usd"], 0)

    def test_blank_strings_become_none(self):
        client = FakeClient(reading(doc(buyer_tax="", notes="  ")))
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertIsNone(out["read"]["documents"][0]["buyer_tax"])
        self.assertIsNone(out["read"]["documents"][0]["notes"])

    def test_page_cap(self):
        client = FakeClient(reading(entry="not_invoice"))
        engine.run(client, "voucher", [("image/jpeg", b"x")] * 12)
        images = [b for b in client.calls[0]["messages"][0]["content"] if b["type"] == "image"]
        self.assertEqual(len(images), engine.PAGES_PER_CALL)



def line(amount, qty="1", price=None, description="item"):
    return {"description": description, "code": "", "barcode": "", "item_type": "goods", "qty": qty, "unit": "",
            "unit_price": price or amount, "discount": "", "discount_percent": "", "amount": amount, "vat_rate": ""}


def fill_answer(*amounts, printed=""):
    return {"lines": [line(a) for a in amounts], "printed_subtotal": printed}


class LinesFill(unittest.TestCase):
    """明细补读（claude_ocr.lines，2026-11-07 BJC 缺页票）：只补空明细，读出了就写回（12-15 起，对账只用来选模型），表头不动，不算升级。"""

    def test_empty_lines_filled_when_they_add_up_to_the_printed_subtotal(self):
        client = FakeClient(reading(doc()), fills=[fill_answer("60.00", "40.00")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual([l["amount"] for l in out["read"]["documents"][0]["lines"]], ["60.00", "40.00"])
        self.assertFalse(out["escalated"])  # 补读不算升级
        self.assertEqual([c["model"] for c in client.fill_calls], [engine.HAIKU])
        self.assertEqual(client.fill_calls[0]["system"][0]["text"], spec.VOUCHER_SYSTEM)  # 同一份系统提示，命中缓存
        self.assertIn("IV001", client.fill_calls[0]["messages"][0]["content"][-1]["text"])
        fill = out["stages"][-1]
        self.assertEqual((fill["purpose"], fill["fill_pages"]), ("lines", [1, 1]))
        self.assertIn("+2 lines", fill["note"])
        self.assertEqual(lines.reading_stages(out["stages"]), out["stages"][:1])
        self.assertAlmostEqual(out["usd"], sum(s["usd"] for s in out["stages"]), places=6)

    def test_lines_that_do_not_add_up_are_kept_for_the_product_review(self):
        # 12-15：读到多少写多少，对不上的由产品已有的明细对账标出（Cowork items_mismatch、ERP computed_total），不静默留空
        client = FakeClient(reading(doc()), fills=[fill_answer("60.00", "50.00")])  # Opus 回「没印明细」：留 Haiku 读出的
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual([l["amount"] for l in out["read"]["documents"][0]["lines"]], ["60.00", "50.00"])
        notes = [s["note"] for s in out["stages"][1:]]
        self.assertIn("+2 lines, off the printed amounts", notes[0])
        self.assertIn("not filled: no lines printed", notes[1])

    def test_line_math_is_only_recorded_the_sum_decides(self):
        # BJC：每行两层折扣，单行算术不一定照我们的式子成立；净额加总对上票面就写回（主会话 11-07）
        odd = {"lines": [line("100.00", qty="2", price="60.00")], "printed_subtotal": ""}
        client = FakeClient(reading(doc()), fills=[odd])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual(len(out["read"]["documents"][0]["lines"]), 1)
        self.assertIn("line_math differs", out["stages"][-1]["note"])

    def test_haiku_lines_that_do_not_add_up_go_to_opus(self):
        client = FakeClient(reading(doc()), fills=[fill_answer("60.00", "50.00"), fill_answer("60.00", "40.00")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual([c["model"] for c in client.fill_calls], [engine.HAIKU, engine.OPUS])
        self.assertEqual([l["amount"] for l in out["read"]["documents"][0]["lines"]], ["60.00", "40.00"])
        self.assertFalse(out["escalated"])
        self.assertIn(f"{engine.OPUS}: +2 lines", out["stages"][-1]["note"])

    def test_no_lines_printed_does_not_go_to_opus(self):
        client = FakeClient(reading(doc()), fills=[fill_answer()])
        engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual([c["model"] for c in client.fill_calls], [engine.HAIKU])

    def test_both_models_off_keep_the_last_reading(self):
        client = FakeClient(reading(doc()), fills=[fill_answer("60.00", "50.00"), fill_answer("70.00")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual([l["amount"] for l in out["read"]["documents"][0]["lines"]], ["70.00"])
        self.assertEqual([s["model"] for s in out["stages"]], [engine.HAIKU, engine.HAIKU, engine.OPUS])

    def test_nothing_printed_to_check_against_is_written_without_opus(self):
        # 12-15 长单（10 页、合计只印在第 10 页）：按 8 页分段，第一段的票没有合计、没有页小计，208 行补读出来原先被丢掉
        partial = doc(total=None, subtotal=None, vat=None)
        client = FakeClient(reading(partial), reading(partial), fills=[fill_answer("30.00", "20.50")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual([l["amount"] for l in out["read"]["documents"][0]["lines"]], ["30.00", "20.50"])
        self.assertEqual([c["model"] for c in client.fill_calls], [engine.HAIKU])
        self.assertIn("no printed amount here to check against", out["stages"][-1]["note"])

    def test_long_invoice_across_segments_keeps_every_line(self):
        """12-15 longinv（10 页长单、合计只印在第 10 页）复现：第一段（1–8 页）Haiku 读出了明细，自检报「8 页只 1 张」整份换成
        Opus 只回表头的读法，补读读出的行没有可对的金额被丢掉 → 整张单只剩末段的行。现在第一段补读照写，合并后整张单对上合计。"""
        from pearnly_core.claude_ocr import segments

        def head(**kw):
            return doc(**{"subtotal": None, "vat": None, "total": None, **kw})
        rows = [line("10.00", description=f"row {n}") for n in range(1, 21)]
        clients = []

        def read_part(first, last, hint="", strong=False):
            if first == 1:  # 1–8 页：合计不在这几页
                client = FakeClient(reading(head(lines=rows[:16])), reading(head()),
                                    fills=[{"lines": rows[:16], "printed_subtotal": ""}])
            else:  # 9–10 页：续页，合计印在第 10 页
                tail = doc(lines=rows[16:], subtotal="200.00", vat="14.00", total="214.00")
                client = FakeClient(reading(tail), reading(tail))
            clients.append(client)
            return engine.run(client, "voucher", [("image/jpeg", b"p")] * (last - first + 1))
        got = segments.read_all(10, read_part)
        [whole] = got["read"]["documents"]
        self.assertEqual([l["description"] for l in whole["lines"]], [f"row {n}" for n in range(1, 21)])
        self.assertEqual(whole["total"], "214.00")
        self.assertEqual([c["model"] for c in clients[0].fill_calls], [engine.HAIKU])  # 没得对：不交 Opus

    def test_a_printed_page_subtotal_that_does_not_match_goes_to_opus(self):
        partial = doc(total=None, subtotal=None, vat=None)
        client = FakeClient(reading(partial), reading(partial),
                            fills=[fill_answer("30.00", printed="50.50"), fill_answer("30.00", "20.50", printed="50.50")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual([c["model"] for c in client.fill_calls], [engine.HAIKU, engine.OPUS])
        self.assertEqual(len(out["read"]["documents"][0]["lines"]), 2)

    def test_missing_page_invoice_matches_the_page_subtotal_and_keeps_totals_empty(self):
        partial = doc(total=None, subtotal=None, vat=None)  # 「หน้า 1/2」缺第 2 页：合计印在缺的页上
        client = FakeClient(reading(partial), reading(partial), fills=[fill_answer("30.00", "20.50", printed="50.50")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        got = out["read"]["documents"][0]
        self.assertEqual(len(got["lines"]), 2)
        self.assertEqual((got["total"], got["subtotal"], got["vat"]), (None, None, None))

    def test_only_the_header_is_kept_exactly(self):
        import copy
        first = reading(doc())
        client = FakeClient(first, fills=[fill_answer("100.00")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        expected = engine._blank_to_none(copy.deepcopy(first))
        expected["documents"][0]["lines"] = [engine._blank_to_none(line("100.00"))]
        self.assertEqual(out["read"], expected)

    def test_pages_from_its_first_page_to_the_next_invoice(self):
        read = reading(doc(page=1), doc(page=3, invoice_number="IV002"), doc(page=3, invoice_number="IV003"))
        self.assertEqual(lines.span(read, 0, 5), (1, 2))
        self.assertEqual(lines.span(read, 1, 5), (3, 3))  # 同一页上几张票：只给这一页
        self.assertEqual(lines.span(reading(doc(page=2)), 0, 4), (2, 4))
        two = reading(doc(page=1), doc(page=3, invoice_number="IV002"))
        client = FakeClient(two, two)  # 3 页 2 张票：自检升级，Opus 读法相同
        engine.run(client, "voucher", [("image/jpeg", b"a"), ("image/jpeg", b"b"), ("image/jpeg", b"c")])
        images = [[b for b in c["messages"][0]["content"] if b["type"] == "image"] for c in client.fill_calls]
        self.assertEqual([len(i) for i in images], [2, 1])

    def test_too_long_is_read_page_by_page_in_order(self):
        client = FakeClient(reading(doc()), fills=[None, fill_answer("60.00", printed="60.00"), fill_answer("40.00", printed="40.00")])
        out = engine.run(client, "voucher", [("image/jpeg", b"a"), ("image/jpeg", b"b")])
        self.assertEqual([l["amount"] for l in out["read"]["documents"][0]["lines"]], ["60.00", "40.00"])
        self.assertEqual([s.get("fill_pages") for s in out["stages"][1:]], [[1, 2], [1, 1], [2, 2]])

    def test_documents_with_lines_not_invoices_and_table_text_are_not_filled(self):
        client = FakeClient(reading(doc(lines=[line("100.00")])))
        engine.run(client, "voucher", [("image/jpeg", b"x")])
        client2 = FakeClient(reading(entry="not_invoice"))
        engine.run(client2, "voucher", [("image/jpeg", b"x")])
        client3 = FakeClient(reading(doc()))
        engine.run(client3, "voucher", [], text="a | b")
        self.assertEqual((client.fill_calls, client2.fill_calls, client3.fill_calls), ([], [], []))

    def test_a_failing_fill_call_keeps_the_reading(self):
        client = FakeClient(reading(doc()))
        def broken(**kwargs):
            if kwargs["output_config"]["format"]["schema"] is lines.SCHEMA:
                raise ConnectionError("rate limited")
            return FakeClient.create(client, **kwargs)
        client.messages = SimpleNamespace(create=broken, stream=streaming(broken))
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual(out["read"]["documents"][0]["lines"], [])
        self.assertIn("ConnectionError", out["stages"][-1]["error"])
        self.assertIn("not filled: no answer", out["stages"][-1]["note"])

    def test_free_lines_without_price_or_amount_do_not_count(self):
        free = dict(line("0"), unit_price="", amount="", qty="1")
        client = FakeClient(reading(doc()), fills=[{"lines": [line("100.00"), free], "printed_subtotal": ""}])
        self.assertEqual(len(engine.run(client, "voucher", [("image/jpeg", b"x")])["read"]["documents"][0]["lines"]), 2)
        priced = dict(line("0"), unit_price="5.00", amount="", qty="1")
        client = FakeClient(reading(doc()), fills=[{"lines": [line("100.00"), priced], "printed_subtotal": ""}])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertEqual(len(out["read"]["documents"][0]["lines"]), 2)  # 有行缺金额：照写，由产品对账标「不完整」
        self.assertEqual([c["model"] for c in client.fill_calls], [engine.HAIKU, engine.OPUS])

    def test_after_opus_the_fill_is_still_haiku(self):
        client = FakeClient(reading(doc(seller_tax="0105546015063")), reading(doc()), fills=[fill_answer("100.00")])
        out = engine.run(client, "voucher", [("image/jpeg", b"x")])
        self.assertTrue(out["escalated"])
        self.assertEqual([s["model"] for s in out["stages"]], [engine.HAIKU, engine.OPUS, engine.HAIKU])
        self.assertEqual(len(out["read"]["documents"][0]["lines"]), 1)


def row(date, deposit="", withdrawal="", balance=""):
    amount = deposit or withdrawal
    return {"transaction_date": date, "transaction_date_raw": date, "description": "x", "reference": "", "deposit": deposit,
            "withdrawal": withdrawal, "amount": amount, "direction": "deposit" if deposit else "withdrawal", "balance": balance}


def gl_row(debit="", credit="", balance=""):
    return {"transaction_date": "2026-05-01", "voucher_no": "JV1", "debit": debit, "credit": credit, "amount": debit or credit,
            "direction": "debit" if debit else "credit", "balance": balance}


class ReconRules(unittest.TestCase):
    def test_bank_balance_chain(self):
        page = {"opening_balance": "1000.00", "closing_balance": "1250.00",
                "entries": [row("2026-05-01", deposit="500.00", balance="1500.00"),
                            row("2026-05-02", withdrawal="100.00"),  # 这一行没印余额：金额累加到下一次印的余额
                            row("2026-05-02", withdrawal="150.00", balance="1250.00")]}
        self.assertEqual(rules.bank_problems(page), [])
        broken = json.loads(json.dumps(page))
        broken["entries"][2]["balance"] = "1260.00"
        why = rules.bank_problems(broken)
        self.assertTrue(any("entries[2].balance" in w for w in why))
        self.assertTrue(any("closing_balance" in w for w in why))
        both = json.loads(json.dumps(page))
        both["entries"][0]["withdrawal"] = "5.00"
        self.assertTrue(any("both deposit and withdrawal" in w for w in rules.bank_problems(both)))
        self.assertEqual(rules.bank_problems(None), ["no_result"])

    def test_newest_first_statement_is_not_a_broken_chain(self):
        """网银导出常是新的在前（10-18 闸门 BBL6764：3 页都被当成断链交 Opus，白花钱）。"""
        newest_first = {"entries": [row("2026-02-28", withdrawal="1403.17", balance="-964167.98"),
                                    row("2026-02-28", withdrawal="120.00", balance="-962764.81"),
                                    row("2026-02-27", deposit="500.00", balance="-962644.81")]}
        self.assertEqual(rules.bank_problems(newest_first), [])
        newest_first["entries"][1]["balance"] = "-962700.00"
        self.assertTrue(rules.bank_problems(newest_first))

    def test_gl_balance_follows_majority_direction(self):
        asset = {"opening_balance": "100", "entries": [gl_row(debit="50", balance="150"), gl_row(credit="20", balance="130")]}
        liability = {"opening_balance": "100", "entries": [gl_row(credit="50", balance="150"), gl_row(debit="20", balance="130")]}
        self.assertEqual(rules.gl_problems(asset), [])
        self.assertEqual(rules.gl_problems(liability), [])
        asset["entries"].append(gl_row(debit="10", balance="150"))
        self.assertEqual(rules.gl_problems(asset), ["entries[2].balance does not follow from the previous balance and this row's debit/credit"])

    def test_vat_report_rows(self):
        good = {"seller_tax": GOOD_TAX, "entries": [{"invoice_no": "IV1", "customer_tax": GOOD_TAX, "subtotal": "100.00",
                                                       "vat": "7.00", "total": "107.00"},
                                                      {"invoice_no": "IV2", "customer_tax": "0000000000000", "subtotal": "10",
                                                       "vat": "0.70", "total": ""}]}
        self.assertEqual(rules.vat_report_problems(good), [])
        bad = json.loads(json.dumps(good))
        bad["entries"][0]["total"] = "117.00"
        bad["entries"][0]["customer_tax"] = GOOD_TAX[:-1] + "3"
        self.assertEqual(len(rules.vat_report_problems(bad)), 2)


class ReconEngine(unittest.TestCase):
    def test_bank_page_escalates_on_a_broken_chain(self):
        bad = {"opening_balance": "1000.00", "entries": [row("2026-05-01", deposit="500.00", balance="1600.00")]}
        good = {"opening_balance": "1000.00", "entries": [row("2026-05-01", deposit="500.00", balance="1500.00")]}
        client = FakeClient(bad, good)
        out = engine.run(client, "bank", [("image/jpeg", b"x")])
        self.assertEqual([c["model"] for c in client.calls], [engine.HAIKU, engine.OPUS])
        self.assertEqual(out["read"]["entries"][0]["balance"], "1500.00")
        self.assertIn("entries[0].balance", client.calls[1]["messages"][0]["content"][-1]["text"])

    def test_table_text_replaces_images(self):
        client = FakeClient(reading(doc()))
        engine.run(client, "voucher", [], text="Invoice | IV001\nTotal | 107.00")
        content = client.calls[0]["messages"][0]["content"]
        self.assertEqual([b["type"] for b in content], ["text", "text"])
        self.assertIn("IV001", content[0]["text"])
        self.assertIn(" | ", spec.TEXT_INTRO)


ROOT = Path(__file__).resolve().parents[1]
# 真正发谷歌识别请求的函数（模型、读字、Document AI、交 Cloud Run 读）。
GOOGLE_CALLS = re.compile(r"\b(?:build_client|json_from_images|text_from_image|run_invoice|run_table|read_document|"
                          r"forward\.(?:recognize|send))\(")
# 不是租户站点上的识别入口：谷歌路线自己的实现（定义处、Cloud Run 那一侧）、压测回放、对账的纯读法包装。
NOT_ENTRIES = {
    "pearnly_core/pearnly_core/ocr.py", "pearnly_cowork/pearnly_cowork/ocr/providers/core.py",
    "pearnly_cowork/pearnly_cowork/ocr/providers/client.py", "pearnly_cowork/pearnly_cowork/ocr/remote/runner.py",
    "pearnly_cowork/pearnly_cowork/ocr/remote/forward.py", "pearnly_cowork/pearnly_cowork/ocr/remote/tasks.py",
    "pearnly_cowork/pearnly_cowork/ocr/engine/__init__.py", "pearnly_cowork/pearnly_cowork/ocr/engine/runner.py",
    "pearnly_cowork/pearnly_cowork/ocr/table_engine/__init__.py", "pearnly_cowork/pearnly_cowork/ocr/table_engine/runner.py",
    "pearnly_cowork/pearnly_cowork/ocr/recon_reading.py", "pearnly_cowork/pearnly_cowork/ocr/execution/claude_documents.py",
    "pearnly_cowork/pearnly_cowork/ocr/enterprise/pipeline.py",
    # 对账的「模型兜底」接口：线上读法是传进来的 ``read``（recon_center.document_ocr，已接 Claude）；这里的 model_call 只给离线测试。
    "pearnly_cowork/pearnly_cowork/pearnly_cowork/doctype/cowork_bank_reconciliation/cowork_bank_reconciliation.py",
}


class Kinds(unittest.TestCase):
    """Claude 的单据种类 → 全平台票种（`tax_documents.claude_kinds`，Cowork 与 ERP 共用一张）。"""

    def test_claude_kinds_become_platform_document_types(self):
        from pearnly_core.tax_documents import claude_kinds, codes
        both = {"seller_tax": GOOD_TAX, "buyer_tax": "0105534113625"}
        self.assertEqual(claude_kinds.document_type("receipt_tax_invoice", both), codes.TAX_INVOICE)
        self.assertEqual(claude_kinds.document_type("utility", both), codes.TAX_INVOICE)
        self.assertEqual(claude_kinds.document_type("utility", {}), codes.RECEIPT)  # 没印卖方税号
        self.assertEqual(claude_kinds.document_type("receipt_tax_invoice", {"seller_tax": GOOD_TAX, "price_mode": "inclusive"}),
                         codes.SIMPLIFIED_TAX_INVOICE)
        self.assertEqual(claude_kinds.document_type("fuel_receipt", {"seller_tax": GOOD_TAX}), codes.SIMPLIFIED_TAX_INVOICE)
        self.assertEqual(claude_kinds.document_type("quotation", both), codes.OTHER)

    def test_erp_takes_the_platform_type_so_a_tax_invoice_claims_input_vat(self):
        import types
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal"))
        sys.modules.setdefault("frappe", types.ModuleType("frappe"))
        from pearnly_erp_portal.recognition import claude as erp_claude
        from pearnly_core.tax_documents import rules as tax_rules
        minburi = {"seller_tax": "0105534113625", "buyer_tax": GOOD_TAX, "buyer_name": "บริษัท ซินเซียร์ไอซ์ จำกัด",
                   "subtotal": "16939.25", "vat": "1185.75", "total": "18125.00", "price_mode": "inclusive", "lines": []}
        raw = erp_claude.to_raw({"doc_kind": "receipt_tax_invoice"}, minburi, "purchase")
        kind, _basis = tax_rules.classify(raw["document_type"], raw.get("document_title"))
        treatment = tax_rules.purchase_treatment(kind, vat=minburi["vat"], buyer_tax_id=minburi["buyer_tax"],
                                                 buyer_name=minburi["buyer_name"])
        self.assertTrue(treatment.claims_input_vat)  # 10-23 验收：原先成了「其他」，增值税记 0
        # 10-24 验收问题 18：共用格式 notes 是模型自写的英文识别说明，不进 ERP（卡片备注、单据备注、无明细时的品名）
        noted = erp_claude.to_raw({"doc_kind": "receipt"}, {**minburi, "notes": "Form title: RECEIPT ORIGINAL… not transcribed"},
                                  "purchase")
        self.assertNotIn("notes", noted)


class OwnBuyer(unittest.TestCase):
    """本公司税号判买方（`claude_kinds.own_buyer` / `with_own_buyer`，用户 12-03「点采购后，那买方肯定是当前账套」）。"""
    OWN = "0105500000127"  # 虚构，校验位对（不对的不按「差一两位」更正，12-22）
    STATION = "0105500000999"  # 虚构的油站

    def kind(self, kind, own=OWN, **fields):
        from pearnly_core.tax_documents import claude_kinds
        return claude_kinds.document_type(kind, {"seller_tax": self.STATION, **fields}, own)

    def test_own_tax_anywhere_but_the_seller_makes_a_full_tax_invoice(self):
        from pearnly_core.tax_documents import codes
        self.assertEqual(self.kind("fuel_receipt"), codes.SIMPLIFIED_TAX_INVOICE)  # 没印买方
        self.assertEqual(self.kind("fuel_receipt", notes="operator 0105-5000-00127 plate 82-0727"), codes.TAX_INVOICE)
        self.assertEqual(self.kind("fuel_receipt", buyer_name="บริษัท ก จำกัด 0105500000127"), codes.TAX_INVOICE)
        self.assertEqual(self.kind("fuel_receipt", buyer_tax="0105500000128"), codes.TAX_INVOICE)  # 买方栏读错一位
        self.assertEqual(self.kind("receipt_tax_invoice", price_mode="inclusive", notes=self.OWN), codes.TAX_INVOICE)

    def test_no_upgrade_without_evidence_or_for_own_sales_or_plain_receipts(self):
        from pearnly_core.tax_documents import claude_kinds, codes
        self.assertEqual(self.kind("fuel_receipt", own="", notes=self.OWN), codes.SIMPLIFIED_TAX_INVOICE)  # 公司没有税号
        self.assertEqual(self.kind("fuel_receipt", own="0" * 13, notes="0" * 13), codes.SIMPLIFIED_TAX_INVOICE)
        # 交易号里嵌着本公司税号那几位数字，不是税号
        self.assertEqual(self.kind("fuel_receipt", notes="Tran No F33SMP2026010550000012799"), codes.SIMPLIFIED_TAX_INVOICE)
        # 销售：卖方就是本公司（热敏组 57 张自家简易税票），不当成印了买方
        sale = claude_kinds.document_type("fuel_receipt", {"seller_tax": self.OWN, "notes": self.OWN}, self.OWN)
        self.assertEqual(sale, codes.SIMPLIFIED_TAX_INVOICE)
        # 印着另一家买方的不改；普通收据（没有税票标题）印了买方也不是税票
        other = {"seller_tax": self.STATION, "buyer_tax": "0105566000777", "notes": self.OWN}
        self.assertEqual(claude_kinds.with_own_buyer(other, self.OWN)["buyer_tax"], "0105566000777")
        self.assertEqual(self.kind("receipt", notes=self.OWN), codes.RECEIPT)
        # 收据兼税票没印买方、本公司税号已知却哪里都没有 → 简易税票（12-03 评测 ABB 被当完整税票）；不知道本公司税号时照旧
        self.assertEqual(self.kind("receipt_tax_invoice"), codes.SIMPLIFIED_TAX_INVOICE)
        self.assertEqual(self.kind("receipt_tax_invoice", own=""), codes.SIMPLIFIED_TAX_INVOICE)  # 公司没填税号同样处理（12-23）
        # 本公司开的（或不知道是谁开的）、票面有赊账迹象：散客没有欠款，留作完整税票去选客户；本公司买进的照旧
        for marks in ({"payment_method": "เครดิต 30 วัน"}, {"date": "2026-06-01", "due_date": "2026-07-01"}):
            sold = {"seller_tax": self.OWN, **marks}
            self.assertEqual(claude_kinds.document_type("receipt_tax_invoice", sold, self.OWN), codes.TAX_INVOICE)
            self.assertEqual(self.kind("receipt_tax_invoice", own="", **marks), codes.TAX_INVOICE)
            self.assertEqual(self.kind("receipt_tax_invoice", **marks), codes.SIMPLIFIED_TAX_INVOICE)
        self.assertEqual(self.kind("receipt_tax_invoice", buyer_tax="0105566000777"), codes.TAX_INVOICE)

    def test_with_own_buyer_fills_the_buyer_tax_and_leaves_the_input_alone(self):
        from pearnly_core.tax_documents import claude_kinds
        doc = {"seller_tax": self.STATION, "buyer_tax": None, "notes": self.OWN}
        filled = claude_kinds.with_own_buyer(doc, self.OWN)
        self.assertEqual(filled["buyer_tax"], self.OWN)
        self.assertIsNone(doc["buyer_tax"])
        self.assertIs(claude_kinds.with_own_buyer(doc, ""), doc)

    def test_erp_and_cowork_take_the_company_tax(self):
        import types
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/pearnly_erp_portal"))
        sys.modules.setdefault("frappe", types.ModuleType("frappe"))
        from pearnly_erp_portal.recognition import claude as erp_claude
        from pearnly_core.tax_documents import codes
        slip = {"seller_tax": self.STATION, "notes": self.OWN, "vat": "43.90", "total": "671.00", "lines": []}
        raw = erp_claude.to_raw({"doc_kind": "fuel_receipt"}, slip, "purchase", self.OWN)
        self.assertEqual((raw["document_type"], raw["buyer_tax_id"]), (codes.TAX_INVOICE, self.OWN))
        self.assertEqual(erp_claude.to_raw({"doc_kind": "fuel_receipt"}, slip, "purchase")["document_type"],
                         codes.SIMPLIFIED_TAX_INVOICE)
        source = (ROOT / "apps/pearnly_cowork/pearnly_cowork/ocr/execution/workflow.py").read_text()
        self.assertIn("own_tax, own_name = _own_company(doc)", source)
        self.assertIn("return own_company.for_reading(doc.workspace, company=", source)  # 本公司按这次上传所属的公司（12-14）
        self.assertEqual(source.count("own_tax=own_tax"), 2)  # 原件在甲骨文、原件在本站两条都带


class EveryEntry(unittest.TestCase):
    def test_every_google_recognition_entry_checks_the_claude_route(self):
        """三个产品里调谷歌识别的每个入口都先看站点选的路线（ADR-022）；新加入口忘了接，这里就红。"""
        missing = []
        for path in sorted((ROOT / "apps").rglob("*.py")):
            rel = path.relative_to(ROOT / "apps").as_posix()
            if "/test" in rel or rel.rsplit("/", 1)[-1].startswith("test_") or rel in NOT_ENTRIES:
                continue
            text = path.read_text(encoding="utf-8")
            calls = [line for line in text.splitlines() if GOOGLE_CALLS.search(line) and not line.lstrip().startswith(("def ", "#"))]
            if calls and "uses_claude()" not in text:
                missing.append(rel)
        self.assertEqual(missing, [])

    def test_google_exits_refuse_claude_sites(self):
        """付费谷歌调用的两个出口（共用层 provider.post、Cowork 交 Cloud Run）对选了 Claude 的站点一律拒绝。"""
        provider = (ROOT / "apps/pearnly_core/pearnly_core/execution/provider.py").read_text(encoding="utf-8")
        forward = (ROOT / "apps/pearnly_cowork/pearnly_cowork/ocr/remote/forward.py").read_text(encoding="utf-8")
        post = provider[provider.index("def post("):]
        call = forward[forward.index("def _call("):]
        self.assertIn("claude_route.refuse_google(model)", post[:post.index("while True")])
        self.assertIn('claude_route.refuse_google("cloudrun" + path)', call[:call.index("if tasks.active()")])


class SchemaEnforcementFailed(unittest.TestCase):
    """Opus 5.6 的新停止原因（12-22 换模型）：同一请求再试一次、两次的费用都记；仍不行就是读不出，不拿没写完的内容用。"""

    def test_retried_once_and_both_calls_are_charged(self):
        client = FakeClient(SchemaFailed, reading(doc(invoice_number="A")))
        read, stage = engine._call(client, engine.OPUS, "voucher", [("image/jpeg", b"x")], "")
        self.assertEqual([d["invoice_number"] for d in read["documents"]], ["A"])
        self.assertEqual((len(client.calls), stage["schema_retries"], stage["usage"]["input_tokens"]), (2, 1, 2000))
        self.assertEqual(client.calls[0], client.calls[1])
        single = engine._call(FakeClient(reading(doc())), engine.OPUS, "voucher", [("image/jpeg", b"x")], "")[1]
        self.assertAlmostEqual(stage["usd"], 2 * single["usd"], places=6)
        self.assertNotIn("schema_retries", single)

    def test_gives_up_after_the_retry(self):
        client = FakeClient(SchemaFailed, SchemaFailed)
        read, stage = engine._call(client, engine.OPUS, "voucher", [("image/jpeg", b"x")], "")
        self.assertIsNone(read)
        self.assertEqual((len(client.calls), stage["error"]), (2, "stop_schema_enforcement_failed"))

    def test_the_answer_is_the_last_text_block(self):
        full = reading(doc(invoice_number="A"))
        client = FakeClient(full)
        plain = client.create
        def two_blocks(**kwargs):
            answer = plain(**kwargs)
            answer.content.insert(0, SimpleNamespace(type="text", text='{"doc_kind": "tax'))
            return answer
        client.messages.stream = streaming(two_blocks)
        read, _stage = engine._call(client, engine.OPUS, "voucher", [("image/jpeg", b"x")], "")
        self.assertEqual([d["invoice_number"] for d in read["documents"]], ["A"])


class Truncated(unittest.TestCase):
    """输出被截断（2026-12-14，70 页油票漏 109 张）：不是读不懂，不升级 Opus；只用写完的票、只算到被截断那张票所在页之前。"""

    def test_salvage_keeps_finished_documents(self):
        full = reading(doc(page=1, invoice_number="A"), doc(page=1, invoice_number="B"), doc(page=2, invoice_number="C"))
        read, cut = engine.salvage(Cut(full, '"invoice_number": "C"').text)
        self.assertEqual(([d["invoice_number"] for d in read["documents"]], cut), (["A", "B"], 2))
        self.assertEqual((read["entry"], read["doc_kind"], read["uncertain"]), ("enter", "tax_invoice", []))
        between = Cut(full, ', {"page": 2').text
        self.assertEqual([d["invoice_number"] for d in engine.salvage(between)[0]["documents"]], ["A", "B"])
        self.assertIsNone(engine.salvage(between)[1])
        self.assertEqual(engine.salvage(Cut(full, '"uncertain"').text)[1], 0)  # 票都写完了
        self.assertEqual(engine.salvage(Cut(full, '"copy_marking"').text), (None, None))  # 表头都没写完

    def test_cut_reading_is_not_escalated_and_counts_pages_before_the_cut(self):
        full = reading(doc(page=1, invoice_number="A"), doc(page=1, invoice_number="B"), doc(page=2, invoice_number="C"),
                       doc(page=3, invoice_number="D"))
        client = FakeClient(Cut(full, '"invoice_number": "D"'))
        out = engine.run(client, "voucher", [("image/jpeg", b"x")] * 4)
        self.assertEqual([c["model"] for c in client.calls], [engine.HAIKU])
        self.assertEqual([d["invoice_number"] for d in out["read"]["documents"]], ["A", "B", "C"])
        self.assertEqual(out["pages_read"], 2)
        self.assertEqual(client.calls[0]["max_tokens"], engine.MAX_OUTPUT)

    def test_cut_between_documents_rereads_the_last_page(self):
        full = reading(doc(page=1, invoice_number="A"), doc(page=2, invoice_number="B"), doc(page=3, invoice_number="C"))
        out = engine.run(FakeClient(Cut(full, ', {"page": 3')), "voucher", [("image/jpeg", b"x")] * 3)
        self.assertEqual([d["invoice_number"] for d in out["read"]["documents"]], ["A"])  # 第 2 页可能还有没写的
        self.assertEqual(out["pages_read"], 1)

    def test_one_page_alone_too_long(self):
        full = reading(*[doc(page=1, invoice_number=f"N{n}") for n in range(5)])
        client = FakeClient(Cut(full, '"invoice_number": "N3"'))
        out = engine.run(client, "voucher", [("image/jpeg", b"x")] * 2)
        self.assertEqual((out["pages_read"], out["read"]["documents"], len(client.calls)), (0, [], 1))

    def test_finished_documents_failing_a_check_go_to_opus_with_the_pages_read(self):
        full = reading(doc(page=1, invoice_number="A", seller_tax="0105546015063"), doc(page=2, invoice_number="B"),
                       doc(page=3, invoice_number="C"))
        client = FakeClient(Cut(full, '"invoice_number": "C"'),
                            reading(doc(page=1, invoice_number="A"), doc(page=2, invoice_number="B")))
        out = engine.run(client, "voucher", [("image/jpeg", bytes([n])) for n in range(4)])
        self.assertEqual([c["model"] for c in client.calls], [engine.HAIKU, engine.OPUS])
        sent = [b for b in client.calls[1]["messages"][0]["content"] if b["type"] == "image"]
        self.assertEqual(len(sent), 2)  # 只交读完了的两页
        self.assertEqual((out["pages_read"], [d["invoice_number"] for d in out["read"]["documents"]]), (2, ["A", "B"]))

    def test_whole_reading_has_no_pages_read(self):
        out = engine.run(FakeClient(reading(doc())), "voucher", [("image/jpeg", b"x")])
        self.assertNotIn("pages_read", out)


if __name__ == "__main__":
    unittest.main()
