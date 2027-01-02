"""记住的答案每条都属于某一本账套（用户 12-29）：在哪本里答的只在那本里用，换一本重新问（`express.choices`、补丁 v1_43）。

第一段逐个核调用处：漏说是哪一本的，运行时才报错，走不到的路会漏，这里按语法树全查。"""
import ast
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import test_erp_express_direct as base
from test_erp_express_direct import COMPANY, SUPPLIER, C, E, book, choices, doc, facts, fake, frappe
from test_erp_item_codes_by_book import FILE, HERE, OTHER, THERE, Books

ROOT = Path(__file__).resolve().parents[1]
# 函数 → 位置参数给到第几个才算说了是哪一本；没到的要写 ``book=``。「选哪本」「最近写的是哪本」（ACCOUNT_SET、WRITTEN_BOOK）的值本身就是账套，不分
PLACE = {"chosen": 4, "chosen_many": 4, "remembered": 2, "answered": 4, "under": 4, "locked_values": 4, "replace": 7, "labels_of": 4,
         "operator_dialogs": 2, "forget_several": 3, "remember": 6}


def without_book(path) -> list:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and str(node.module or "").endswith("pearnly_erp_portal.express")
             for alias in node.names if alias.name == "choices"}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) \
                and node.func.value.id in names and node.func.attr in PLACE:
            text = ast.unparse(node)
            if not {"ACCOUNT_SET", "WRITTEN_BOOK"} & set(text.replace(",", ".").split(".")) and len(node.args) < PLACE[node.func.attr] and "book" not in {key.arg for key in node.keywords}:
                found.append(f"{path.relative_to(ROOT)}:{node.lineno} {text[:120]}")
    return found


class EveryCallSaysWhichBook(unittest.TestCase):
    def test_no_call_leaves_the_account_set_out(self):
        paths = [path for path in (ROOT / "apps" / "pearnly_erp_portal").rglob("*.py") if not path.name.startswith("test_")]
        self.assertGreater(len(paths), 100)
        self.assertEqual([line for path in paths for line in without_book(path)], [])


CO = COMPANY["name"]


class EachBookHasItsOwn(Books, base.Base):
    """在甲本答的，甲本照用，乙本重新问；两本各答各的，互不覆盖。"""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(choices, "_prune_per_document", lambda *a: None))
        self.two_books()

    def keep(self, key, kind, subject, value):
        choices.remember(CO, kind, subject, value, "", book=key)

    def test_every_kind_of_answer_stays_in_the_book_it_was_given_in(self):
        for kind in ("item", "party", "account", "unit", "vat", "payment", "intake_payment", "receipt", "refund", "service_vat", "pay_method", "department", "location",
                     "negallow", "detail", "cost_basis", "exempt_mode", "stock_book", choices.STOCK_GROUP, choices.OPERATOR_FORM, choices.OPERATOR_DIALOG):
            with self.subTest(kind=kind):
                fake.STATE.db.table(choices.CHOICE).clear()
                self.keep(self.here, kind, "x", "A")
                read = lambda key: (choices.chosen(CO, kind, "x", key), choices.chosen_many(CO, kind, ["x"], key)["x"], choices.answered(CO, kind, "x", key)[0],  # noqa: B023,E731
                                    choices.under(CO, kind, "x", key), choices.locked_values(CO, kind, "A", key))  # noqa: B023
                self.assertEqual(read(self.here), ("A", "A", "A", ["x"], {"x": "A"}))
                self.assertEqual(read(self.there), ("", "", "", [], {}))
                self.assertEqual(choices.remembered(CO, self.there), {})
                self.keep(self.there, kind, "x", "B")
                self.assertEqual([choices.chosen(CO, kind, "x", key) for key in (self.here, self.there, "")], ["A", "B", ""])
                self.assertFalse(choices.replace(CO, kind, "x", "A", "C", "express", self.there))
                with self.assertRaises(TypeError):   # 没说是哪一本的不认
                    choices.chosen(CO, kind, "x")
                with self.assertRaises(TypeError):
                    choices.remember(CO, kind, "x", "A")
        self.assertEqual(choices.operator_dialogs(CO, self.here), {"x": "A"})

    def test_an_answer_without_a_book_is_not_used_whatever_the_list_says(self):
        """分不清是哪本答的旧答案：名单里两本、只剩一本都不用；不会因为电脑夜里没报另一本又生效。"""
        self.keep("", "account", "x", "A")
        self.assertEqual([choices.chosen(CO, "account", "x", key) for key in (self.here, self.there)], ["", ""])
        self.computer([book()])
        self.assertEqual((choices.chosen(CO, "account", "x", self.here), choices.remembered(CO, self.here)), ("", {}))

    def test_an_expense_account_is_asked_again_in_the_other_book(self):
        """同一个科目号在两本里可以是不同科目：甲本选过的费用科目不写进乙本。收入、收款科目同一个取法。"""
        body = doc(items=[{"name": "ค่าซ่อม", "code": "", "unit": "", "qty": "1", "price": "200", "amount": "200.00", "loccod": "", "stock": False}],
                   subtotal="200.00", vat="14.00", total="214.00")
        asked = self.into(self.here, body)
        self.assertEqual(asked["hold"], E.CHOICE + ":account", asked)
        self.keep(self.here, "account", asked["needed"][0]["subject"], "52-08-00-00")
        self.assertIn("payload", self.into(self.here, body))
        self.assertEqual(self.into(self.there, body)["hold"], E.CHOICE + ":account")

    def test_the_unit_of_a_new_item_is_asked_again_in_the_other_book(self):
        """审查查出的：甲本 01 = กล่อง，新品答了 01；乙本 01 = ชิ้น，同名新品写乙本要重新问，不直接带 01。"""
        for key, found, name in ((self.here, HERE, "กล่อง"), (self.there, THERE, "ชิ้น")):
            self.masters(key, **{**found, "units": [{"code": "01", "name": name}], "facts": {"accounts": base.ACCOUNTS, "mapping": base.MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}}})
        body = self.ticket(said="ของใหม่", name="", code="", unit="")
        subject = C.item_subject("purchase", "", "ร้านลุงดำ", "ของใหม่")
        for key in (self.here, self.there):
            self.keep(key, "item", subject, C.NEW)
        asked = self.into(self.here, body)
        self.assertEqual([need["kind"] for need in asked["needed"]], ["unit"], asked)
        self.keep(self.here, "unit", asked["needed"][0]["subject"], "01")
        self.assertIn("payload", self.into(self.here, body))
        self.assertEqual([need["kind"] for need in self.into(self.there, body)["needed"]], ["unit"])


class UnitAnswers(Books, base.PushModule):
    """D-267（12-29 真机）：在按个记的那本里答过「ชิ้น 按 กล่อง 记」，换到按箱记的那本收 1 ชิ้น 的票不再问，写成 1 กล่อง。"""

    UNITS = {"units": [{"code": "กล", "name": "กล่อง"}, {"code": "ชน", "name": "ชิ้น"}]}
    ASK = (CO, "PRD-1", "ชิ้น", "กล่อง", "2026-10-20")

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(choices, "_prune_per_document", lambda *a: None))
        self.two_books()
        from pearnly_erp_portal.express import book_match
        from pearnly_erp_portal.products import ticket_units

        self.key, self.units = self.here, ticket_units
        self.enterContext(mock.patch.multiple(book_match, book_for=lambda *a, **k: {"key": self.key} if self.key else None, answer_key=lambda *a, **k: self.key,
                                              data_of=lambda found: facts.load(found["key"])))
        fake.STATE.db.table("ERP Product")["PRD-1"].update(base_unit="กล่อง", unit="กล่อง", express_stock=1)
        self.item = types.SimpleNamespace(name="PRD-1", base_unit="กล่อง", unit="กล่อง", units=[])
        self.masters(self.here, **{**HERE, **self.UNITS, "products": [{**HERE["products"][0], "unit": "กล"}]})
        self.masters(self.there, **{**THERE, **self.UNITS, "products": [THERE["products"][0], {**THERE["products"][1], "unit": "ชน"}]})

    def use(self, key):
        self.key = key

    def answer(self, key, value):
        choices.remember(CO, self.units.KIND, self.units.subject("PRD-1", "ชิ้น", "กล่อง"), value, "", book=key)

    def settle(self, key):
        self.use(key)
        return self.units.settle(CO, self.item, "ชิ้น", "2026-10-20")

    def factor(self, key):
        self.use(key)
        found = self.units.factor_of(*self.ASK)
        return found and round(1 / found)

    def test_each_book_is_asked_and_keeps_its_own(self):
        self.answer(self.here, "กล่อง")
        self.assertEqual((self.settle(self.here), self.settle(self.there)), (("กล่อง", False), ("ชิ้น", True)))
        self.answer(self.there, "per:12")
        self.assertEqual((self.settle(self.there), self.factor(self.there)), (("ชิ้น", False), 12))
        self.answer(self.here, "per:10")
        self.assertEqual([self.factor(key) for key in (self.there, self.here)], [12, 10])
        self.answer("", "กล่อง")   # 分不清是哪本的旧答案：不影响
        self.assertEqual(self.settle(self.there), ("ชิ้น", False))

    def test_posting_finds_a_conversion_given_in_another_book_but_the_question_is_still_asked(self):
        """过账那里没有题可答：换算说的是 ERP 物料自己的单位，别的那本里填过的也认，不报「单位未定义」；要不要问人只看这一本。"""
        self.answer(self.there, "per:12")
        self.assertEqual((self.settle(self.here), self.factor(self.here)), (("ชิ้น", True), 12))
        self.answer(self.here, "กล่อง")   # 这一本里答的是按箱记：不拿别的那本的换算
        self.assertIsNone(self.factor(self.here))
        self.use("")   # 还没定写哪本
        self.assertEqual(round(1 / self.units.factor_of(*self.ASK)), 12)

    def test_only_a_conversion_is_offered_when_the_unit_there_is_not_certain(self):
        """票面单位正是那本里这件物料的单位、那本里没有这一件、有几件同名：不给「按箱记」；单位和 ERP 一样、那本没读回过的照旧。"""
        allowed = lambda key, unit="ชิ้น": (self.use(key), self.units.allowed(CO, self.item, unit, "2026-10-20"))[1]  # noqa: E731
        self.assertEqual((allowed(self.here), allowed(self.there)), (["กล่อง"], []))
        self.answer(self.there, "กล่อง")
        self.assertEqual(self.settle(self.there), ("ชิ้น", True))
        two = [{"code": code, "name": FILE, "kind": "stock", "unit": "กล"} for code in ("PN00091", "PN00092")]
        for products in ([{"code": "PN00090", "name": "อื่น", "kind": "stock", "unit": "กล"}], two):
            self.masters(self.there, **{**THERE, **self.UNITS, "products": products})
            self.assertEqual(allowed(self.there), [])
        facts.Path(facts._path(self.there)).unlink() if hasattr(facts, "Path") else __import__("os").remove(facts._path(self.there))
        self.assertEqual(allowed(self.there), ["กล่อง"])

    def test_the_question_on_the_ticket_is_asked_and_kept_for_the_book_it_goes_into(self):
        from pearnly_erp_portal.express import operator

        self.answer(self.here, "กล่อง")
        face = {"doc_date": "2026-10-20", "lines": [{"description": FILE, "unit": "ชิ้น", "qty": 1}]}
        chosen = {"lines": [{"product": "PRD-1", "item_type": "goods", "decided": True}]}
        ticket = types.SimpleNamespace(name="IN-1", company=CO, direction="purchase", session_id="", flags=types.SimpleNamespace(), result=json.dumps(face))
        real = frappe.get_doc
        with mock.patch.object(frappe, "get_doc", lambda *a, **k: self.item if a[0] == "ERP Product" else real(*a, **k)):
            asked = lambda key: (self.use(key), [[option["code"] for option in item["options"]]  # noqa: E731
                                                 for item in operator._unit_items(CO, ticket, face["lines"], chosen)])[1]
            told = lambda value: operator._unit_answer({"value": value}, face, chosen, ":0" + operator.UNIT_TAIL, ticket)  # noqa: E731
            self.assertEqual((asked(self.here), asked(self.there)), ([], [["per", "factor"]]))
            self.assertIsNone(told("กล่อง"))
            choices.remember(CO, self.units.KIND, *told("per:12"), book=operator._answer_book(CO, ticket, face))
            self.assertEqual((asked(self.there), asked(self.here)), ([], []))


class ReadAndKeptInTheSameBook(Books, base.PushModule):
    """记在哪一本、下次就从哪一本读：差一处就会同一题反复问，或带到另一本。"""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(choices, "_prune_per_document", lambda *a: None))
        self.two_books()

    def test_the_ledger_the_company_was_on_does_not_matter_once_the_book_is_known(self):
        """记了账套的不再按接上的时刻、哪种账本判：断开再接同一本照旧算数。"""
        choices.remember(CO, "party", "purchase|name:a|00000|a", "S01", book=self.here)
        for row in fake.STATE.db.table(choices.CHOICE).values():
            row.update(ledger=None, modified="2026-01-01 00:00:00")
        fake.STATE.db.table("ERP Company")[CO].update(mrerp_connection="C1", express_linked_at="2026-10-01 00:00:00")
        self.assertEqual((choices.remembered(CO, self.here).get("party"), choices.chosen(CO, "party", "purchase|name:a|00000|a", self.here)),
                         ({"purchase|name:a|00000|a": "S01"}, "S01"))

    def test_the_face_of_a_document_says_the_book_noted_on_it(self):
        body = {**self.ticket(), E.CONVERSATION_BOOK: self.there}
        fake.STATE.db.table(self.push.PURCHASE)["PUR-1"] = {"name": "PUR-1", "company": CO}
        with mock.patch.object(self.push, "document", lambda doctype, name: body), mock.patch.object(self.push, "enabled", lambda company: True):
            self.assertEqual(self.push._face(self.push.PURCHASE, "PUR-1")[3], self.there)

    def test_a_conversion_is_found_behind_a_newer_unit_answer_of_another_book(self):
        from pearnly_erp_portal.products import ticket_units

        third, subject = "f" * 40, ticket_units.subject("PRD-1", "ชิ้น", "กล่อง")
        choices.remember(CO, ticket_units.KIND, subject, "per:12", book=self.there)
        with mock.patch.object(choices, "given_anywhere", lambda *a: ["กล่อง", "per:12"]), mock.patch("pearnly_erp_portal.express.book_match.answer_key", lambda *a, **k: third):
            self.assertEqual(round(1 / ticket_units.factor_of(CO, "PRD-1", "ชิ้น", "กล่อง")), 12)

    def test_the_day_summary_says_which_book_its_question_is_about(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/pos_day.py").read_text(encoding="utf-8")
        self.assertIn('return {"ref": ref, "book": where, "hold"', source)

    def test_same_named_records_and_the_web_payment_go_by_the_book_of_the_day(self):
        from pearnly_erp_portal.masters import selection
        from pearnly_erp_portal.recognition import payment

        days = {"2026-10-20": self.here, "2027-01-05": self.there}
        rows = [{"name": "A", "express_code": "S01"}, {"name": "B", "express_code": "S02"}]
        subject = C.party_subject("purchase", "", "", "ร้านลุงดำ")
        with mock.patch("pearnly_erp_portal.express.book_match.answer_key", lambda company, day=None, *a, **k: days[day]):
            choices.remember(CO, "party", subject, "S02", book=self.here)
            self.assertEqual([[row["name"] for row in selection._answered("supplier", rows, "ร้านลุงดำ", CO, day)] for day in days], [["B"], ["A", "B"]])
            operator = types.SimpleNamespace(INTAKE_PAY="pay:", UNREAD_CUSTOMER="?", UNPAID="unpaid", PAYMENT_KIND="intake_payment")
            with mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.operator": operator}), mock.patch("pearnly_erp_portal.express.operator", operator, create=True):
                payment.remember(CO, "purchase", {payment.ASK: "pay:purchase|x", "is_paid": 1, "payment_method": "cash"}, day="2027-01-05")
        self.assertEqual([choices.chosen(CO, "intake_payment", "pay:purchase|x", key) for key in (self.here, self.there)], ["", "cash"])

    def test_which_book_is_kept_once_for_a_batch(self):
        """两张单一起答「用哪本」：第一张记下后，第二张已经选得出账套、不再问它，跳过，不整张拒（12-30 复审）。Express、MR.ERP 同一条。"""
        from pearnly_erp_portal.express import precheck

        subject, options = "year:2026-01-01", [{"code": "12:1", "name": "A"}, {"code": "13:1", "name": "B"}]
        memo, answer = {}, [{"kind": "account_set", "subject": subject, "value": "12:1"}]
        picked = lambda *a: {"book": {"key": memo[subject]} if memo else None, "reason": "", "subject": subject, "options": options}
        asked = lambda *a, **k: [] if memo else [{"kind": "account_set", "subject": subject, "options": options}]
        with mock.patch.object(precheck, "mrerp_picked", picked), mock.patch.object(precheck, "mrerp_needed", asked), \
                mock.patch.object(precheck, "mrerp_body", lambda *a: (None, None)), mock.patch.object(precheck.mrerp_push, "held_party", lambda *a: None), \
                mock.patch.object(choices, "remember", lambda company, kind, subject, value, label="", book=None: memo.update({subject: value})):
            seen = set()
            self.assertEqual([precheck.save_mrerp(COMPANY["name"], self.push.PURCHASE, answer, seen, name) for name in ("PUR-1", "PUR-2")], [1, 0])
        # 增值税登记户记在公司上：两张单分属两本，也只记一次
        saved, seen = [], set()
        vat = {"kind": precheck.pos_day.VAT_REGISTERED, "subject": "company", "options": [{"code": "yes"}, {"code": "no"}]}
        with mock.patch.object(precheck, "decided_items", lambda *a, **k: []), mock.patch.object(precheck, "full_options", lambda item, data: item["options"]), \
                mock.patch.object(precheck.companies, "set_vat_registered", lambda company, value: saved.append(value), create=True):
            for key, items in ((self.here, [vat]), (self.there, [])):
                precheck.save(COMPANY["name"], {"items": items, "data": {}, "result": {"book": {"key": key}}}, [{"kind": vat["kind"], "subject": "company", "value": "yes"}], seen)
        self.assertEqual(saved, ["yes"])

    def test_what_is_no_longer_used_is_not_listed(self):
        for key, subject in ((self.here, "a"), ("", "b")):
            choices.remember(CO, "account", subject, "V", book=key)
        choices.remember(CO, choices.ACCOUNT_SET, "year:2026-01-01", self.here)
        with mock.patch.object(choices, "ledger_kind", lambda row: "express"):
            self.assertEqual(sorted(row["subject"] for row in choices.listing(CO)), ["a", "year:2026-01-01"])
        with mock.patch.object(choices, "ledger_kind", lambda row: ""):
            self.assertEqual(len(choices.listing(CO)), 3)


class WhichBookAnAnswerBelongsTo(Books, base.PushModule):
    def test_it_is_the_one_the_document_goes_into(self):
        """按单据日期、单上记过的对话账套；同期两本没选过、没接账本的说不出是哪一本，回空串。"""
        from pearnly_erp_portal.express import book_match

        self.two_books()
        self.assertEqual(book_match.answer_key(CO, "2026-10-20"), "")
        self.assertEqual(book_match.answer_key(CO, "2026-10-20", recorded=self.there), self.there)
        choices.remember(CO, choices.ACCOUNT_SET, "year:2026-01-01", self.here, "")
        self.assertEqual(book_match.answer_key(CO, "2026-10-20"), self.here)
        row = fake.STATE.db.table("ERP Company")[CO]
        with mock.patch.dict(row, {"express_enabled": 0}):
            self.assertEqual(book_match.answer_key(CO, "2026-10-20"), "")
        with mock.patch.dict(row, {"express_enabled": 0, "mrerp_enabled": 1}), \
                mock.patch("pearnly_erp_portal.mrerp.push.picked_for", lambda company, day, recorded: {"book": {"key": f"12:{day[:4]}:{recorded}"}}, create=True):
            self.assertEqual(book_match.answer_key(CO, "2026-10-20"), "12:2026:None")

    def test_it_is_still_the_chosen_one_while_that_book_is_away(self):
        """D-289：选过的那本此刻不在名单里（单停着等它回来写进它）：答案记在它名下，回来不再问；人改选了别的，就是别的那本。一本都不剩、本对话账套
        没连接的同样。"""
        from pearnly_erp_portal.express import book_match

        self.two_books()
        choices.remember(CO, choices.ACCOUNT_SET, "year:2026-01-01", self.here, "")
        self.assertEqual(book_match.answer_book(CO, "2026-10-20"), (self.here, True))
        self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.assertEqual(book_match.answer_book(CO, "2026-10-20"), (self.here, False))
        self.assertEqual(book_match.answer_book(CO, "2026-10-20", recorded=self.there), (self.there, True))
        choices.remember(CO, "item", "s", choices.choice_rules.NEW, book=book_match.answer_key(CO, "2026-10-20"))
        choices.remember(CO, choices.ACCOUNT_SET, "year:2026-01-01", self.there, "")
        self.assertEqual(book_match.answer_book(CO, "2026-10-20"), (self.there, True))
        choices.remember(CO, choices.ACCOUNT_SET, "year:2026-01-01", self.here, "")
        self.computer([])
        self.assertEqual(book_match.answer_book(CO, "2026-10-20"), (self.here, False))
        self.assertEqual(book_match.answer_book(CO, "2026-10-20", recorded=self.there), (self.there, False))
        self.two_books()
        self.assertEqual(choices.chosen(CO, "item", "s", book_match.answer_key(CO, "2026-10-20")), choices.choice_rules.NEW)

    def test_a_picked_party_is_not_kept_for_a_book_that_is_away(self):
        """档上的编码是不是那本里的核不了（D-257）：不记，等它回来再问。"""
        self.two_books()
        choices.remember(CO, choices.ACCOUNT_SET, "year:2026-01-01", self.here, "")
        fields = {"party_code": "S01", "seller_tax": "", "seller_name": "x", "ticket_key": "PUR-9"}
        asked = []
        with mock.patch.object(self.push, "_face_in", lambda *a: (CO, "purchase", fields, self.here, False)), \
                mock.patch("pearnly_erp_portal.masters.selection.several_by_tax", lambda *a, **k: asked.append(a) or True):
            self.assertFalse(self.push.remember_picked_party(self.push.PURCHASE, "PUR-9"))
        self.assertEqual(asked, [])


class TheBookOfTheOriginal(Books, base.PushModule):
    """改对话里建的采购单出的新单沿用原单的账套：提交那一刻还没排上，答案也要记在那一本（12-30 审查：记到了按日期挑的另一本）。"""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(choices, "_prune_per_document", lambda *a: None))
        self.two_books()
        choices.remember(CO, choices.ACCOUNT_SET, "year:2026-01-01", self.there, "")   # 这一年选的是乙
        table = fake.STATE.db.table(self.push.PURCHASE)
        table["PUR-1"] = {"name": "PUR-1", "company": CO, "ledger_book": self.here, "ledger_book_from": "conversation"}
        table["PUR-2"] = {"name": "PUR-2", "company": CO, "corrected_from": "PUR-1"}

    def test_the_picked_party_and_the_document_go_into_the_same_book(self):
        with mock.patch.object(self.push, "_document", lambda *a: dict(self.ticket())), mock.patch.object(self.push, "enabled", lambda company: True):
            self.assertEqual((self.push.noted_book(self.push.PURCHASE, "PUR-2"), self.push._face(self.push.PURCHASE, "PUR-2")[3],
                              self.push.document(self.push.PURCHASE, "PUR-2")[E.CONVERSATION_BOOK]), (self.here,) * 3)

    def test_the_questions_before_saving_are_asked_about_that_book(self):
        sys.modules.pop("pearnly_erp_portal.express.precheck", None)
        self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express.precheck", None)
        from pearnly_erp_portal.express import precheck

        seen = []
        with mock.patch.object(precheck.push, "form_document", lambda *a: {}), \
                mock.patch.object(precheck, "collect", lambda doctype, company, body, given: seen.append(body().get(E.CONVERSATION_BOOK))):
            precheck.collect_form(self.push.PURCHASE, {}, CO, None, self.here)
            precheck.collect_form(self.push.PURCHASE, {}, CO)
        self.assertEqual(seen, [self.here, None])


class PatchOrder(unittest.TestCase):
    def test_the_party_patch_runs_after_answers_have_their_book(self):
        """v1_41 要看这一家以前答过什么：答案还没认到账套时看不到，旧单会被更早的答案改写到别的对方（12-30 审查）。"""
        lines = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/patches.txt").read_text(encoding="utf-8").split()
        at = [lines.index("pearnly_erp_portal.patches." + name) for name in ("v1_40_item_symbol_keys", "v1_42_choice_ledger", "v1_43_choice_book", "v1_41_keep_attached_party")]
        self.assertEqual(at, sorted(at))


class Migration(Books, base.PushModule):
    """补丁 v1_43：只连过一本的认那一本，分不清的留空不用；归类键里带着账套的照键上的。"""

    def run_patch(self, rows, documents=(), books=None):
        table = fake.STATE.db.table(choices.CHOICE)
        table.clear()
        for number, (kind, subject, ledger) in enumerate(rows):
            name = choices._name(CO, kind, subject)
            table[name] = {"name": name, "company": CO, "kind": kind, "subject": subject, "value": f"V{number}", "ledger": ledger, "modified": f"2026-12-0{number + 1}"}
            if kind == choices.ACCOUNT_SET:
                table[name]["value"] = self.here
        patch = importlib.import_module("pearnly_erp_portal.patches.v1_43_choice_book")

        def update(query, values):
            new, key, old = values
            table[new] = {**table.pop(old), "name": new, "book": key}

        with mock.patch.object(patch, "_written", lambda company, doctype: [key for one, key in documents if one == doctype]), \
                mock.patch.object(frappe.db, "sql", update), mock.patch.object(frappe.db, "table_exists", lambda *a: True, create=True), \
                mock.patch.object(frappe.db, "has_column", lambda *a: True, create=True), \
                mock.patch.object(patch.book_switch, "last_landed", lambda company: ""):
            for _twice in range(2):
                patch.execute()
        return {row["value"]: row.get("book") or "" for row in table.values()}, patch

    def test_one_book_ever_is_that_book_and_the_answers_are_found_there(self):
        self.two_books()
        self.here, = self.computer([book()])
        found, _patch = self.run_patch([("account", "x", "express"), ("item", "y", None), (choices.ACCOUNT_SET, "year:2026-01-01", "express")])
        self.assertEqual(found, {"V0": self.here, "V1": self.here, self.here: ""})
        self.assertEqual((choices.chosen(CO, "account", "x", self.here), choices.chosen(CO, choices.ACCOUNT_SET, "year:2026-01-01")), ("V0", self.here))

    def test_more_than_one_book_is_not_guessed_even_when_only_one_is_listed_now(self):
        self.two_books()
        rows = [("account", "x", "express"), (choices.STOCK_GROUP, self.there, "express"), ("location", f"{self.here}|location|02", "express")]
        self.assertEqual(self.run_patch(rows)[0], {"V0": "", "V1": self.there, "V2": self.here})
        self.computer([book()])
        self.assertEqual(self.run_patch(rows)[0]["V0"], self.here)
        from pearnly_erp_portal.express import push

        self.assertEqual(self.run_patch(rows, [(push.SALES, self.there)])[0]["V0"], "")   # 单据记着写过另一本

    def test_answers_of_the_other_ledger_go_by_that_ledger(self):
        self.two_books()
        self.computer([book()])
        fake.STATE.db.table("ERP Company")[CO].update(mrerp_connection="MR1", mrerp_account_set="12:3")
        from pearnly_erp_portal.mrerp import catalog

        with mock.patch.object(catalog, "books_of", lambda row: [{"key": "12:3"}], create=True):
            found, _patch = self.run_patch([("party", "a", "express"), ("party", "b", "mrerp"), ("party", "c", None)])
        self.assertEqual(found, {"V0": self.here, "V1": "12:3", "V2": ""})


if __name__ == "__main__":
    unittest.main()
