"""费用科目按「对方 × 品名」记（12-10 用户定，评估 ~/pearnly-devtools/评估-直写代录同行判定共用-1210.md 要定 2）：共用写账规则。

不连库、不依赖 Frappe：
- 读：这一行记过的 > Express 同名非库存品挂的 > 问这一行（这家对方记过的只作预选，12-14 照原生逐行按物料定科目）；
  没有明细 / 费用车道一行通用明细的票照旧按这家对方记的、没记过按对方问；每条费用行都按行记过时不问，单据科目取第一行的；任务默认（只管自己的票）定了不看按行记的；
  记的科目已不在科目表里当没记过；
- 映射器：与单据科目不同的行写到行上（直接科目行、总账按行拆）；全都相同时载荷与以前一字不差；
- 写成后：每条直接科目行实际记的科目 → 按行的归类键（直写、代录同一个回执口径，两产品同调）；只记人定的 / 记过的。
"""
import copy
import pathlib
import sys
import unittest
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import choices  # noqa: E402
from pearnly_core.express_rules.push.mapper import build_express_payload  # noqa: E402

TAX = "0105550000001"
NAME = "Synthetic Supplier"
CONFIG = {"reported_products": [{"code": "ICE01", "name": "Ice", "kind": "stock"}],
          "reported_accounts": [{"code": "53-01"}, {"code": "53-02"}, {"code": "53-03"}]}
FREIGHT, REPAIR = "53-01", "53-02"


def _fields(*names):
    return {"seller_name": NAME, "seller_tax": TAX, "subtotal": "100.00", "vat": "7.00", "invoice_number": "SYN-1",
            "posting_item_type_manual": "goods",  # 可抵进项的服务票（费用车道是一行通用明细，见 WrittenTest）
            "items": [{"name": name, "qty": "1", "subtotal": str(100 // len(names))} for name in names]}


def _line(name):
    return choices.item_subject("purchase", TAX, NAME, name)


def _party():
    return choices.supplier_subject("purchase", TAX, NAME)


def _resolve(fields, remembered, **kw):
    return choices.resolve(fields, direction="purchase", posting_kind="service", config=CONFIG,
                           remembered=remembered, **kw)


def _accounts_asked(out):
    return [row for row in out["needed"] if row["kind"] == "account"]


def _payload(fields, applied):
    history = {"id": "h1", "invoice_date": "2026-12-10", "invoice_no": "SYN-1", "total_amount": "107.00", "fields": fields}
    config = {"account_set": "TEST", "fallback_acc": "51-01", "vat_input_acc": "11-05", "ap_acc": "21-02",
              "choices": applied}
    result = build_express_payload(history, config=config, posting_kind="service", today=date(2026, 12, 10))
    assert result.ok, result.reason
    return result.payload


class ReadTest(unittest.TestCase):
    def test_a_line_remembered_for_this_item_beats_the_party_account(self):
        out = _resolve(_fields("Freight", "Repair"), {"account": {_party(): FREIGHT, _line("Freight"): FREIGHT, _line("Repair"): REPAIR}})
        self.assertEqual(out["applied"]["account"], FREIGHT)
        self.assertEqual(out["applied"]["line_accounts"], {"freight": FREIGHT, "repair": REPAIR})
        self.assertEqual(_accounts_asked(out), [])

    def test_a_line_never_seen_is_asked_once_with_the_party_account_preselected(self):
        # 原生逐行按物料定科目（12-14 真账统计、用户「第三方 ERP 怎么做我们就怎么做」）：没记过的品名问一次，对方记过的只作预选
        out = _resolve(_fields("Cleaning"), {"account": {_party(): FREIGHT, _line("Repair"): REPAIR}})
        self.assertEqual([(row["subject"], row["label"], row["current"]) for row in _accounts_asked(out)],
                         [(_line("Cleaning"), "Cleaning", FREIGHT)])
        self.assertNotIn("account", out["applied"])

    def test_each_unseen_line_gets_its_own_question_and_seen_lines_are_kept(self):
        out = _resolve(_fields("Repair", "Cleaning", "Freight"), {"account": {_line("Repair"): REPAIR}})
        self.assertEqual([row["subject"] for row in _accounts_asked(out)], [_line("Cleaning"), _line("Freight")])
        self.assertEqual(out["applied"]["line_accounts"], {"repair": REPAIR})

    def test_answering_each_line_settles_the_ticket(self):
        memory = {"account": {_line("Repair"): REPAIR, _line("Cleaning"): FREIGHT}}
        out = _resolve(_fields("Repair", "Cleaning"), memory)
        self.assertEqual(_accounts_asked(out), [])
        self.assertEqual(out["applied"]["line_accounts"], {"repair": REPAIR, "cleaning": FREIGHT})

    def test_a_same_name_non_stock_item_settles_the_line_without_a_question(self):
        config = {**CONFIG, "reported_products": CONFIG["reported_products"] + [
            {"code": "PN1", "name": "Cleaning", "kind": "non_stock", "account": "53-03"}]}
        out = choices.resolve(_fields("Cleaning"), direction="purchase", posting_kind="service", config=config,
                              remembered={"account": {}})
        self.assertEqual(_accounts_asked(out), [])
        self.assertEqual(out["applied"]["line_accounts"], {"cleaning": "53-03"})

    def test_a_party_account_set_by_a_company_rule_still_covers_the_whole_ticket(self):
        out = _resolve(_fields("Cleaning", "Repair"), {"account": {_party(): FREIGHT, _line("Repair"): REPAIR}},
                       party_account_ruled=True)
        self.assertEqual((out["applied"]["account"], _accounts_asked(out)), (FREIGHT, []))
        self.assertEqual(out["applied"]["line_accounts"], {"repair": REPAIR})

    def test_a_ticket_without_detail_still_takes_the_party_account(self):
        fields = {**_fields("Repair"), "items": []}
        out = _resolve(fields, {"account": {_party(): FREIGHT}})
        self.assertEqual((out["applied"]["account"], _accounts_asked(out)), (FREIGHT, []))

    def test_every_line_remembered_needs_no_question_even_without_a_party_account(self):
        out = _resolve(_fields("Repair", "Freight"), {"account": {_line("Repair"): REPAIR, _line("Freight"): FREIGHT}})
        self.assertEqual(_accounts_asked(out), [])
        self.assertEqual((out["applied"]["account"], out["applied"]["account_from"]), (REPAIR, "remembered"))

    def test_a_line_not_remembered_and_no_party_account_is_asked_by_line(self):
        out = _resolve(_fields("Repair", "Cleaning"), {"account": {_line("Repair"): REPAIR}})
        self.assertEqual([(row["subject"], row["current"]) for row in _accounts_asked(out)], [(_line("Cleaning"), "")])
        self.assertEqual(out["applied"]["line_accounts"], {"repair": REPAIR})

    def test_the_task_default_only_minds_its_own_tickets_and_ignores_line_memory(self):
        out = _resolve(_fields("Repair"), {"account": {_line("Repair"): REPAIR}}, fixed={"account": FREIGHT})
        self.assertEqual((out["applied"]["account"], out["applied"].get("line_accounts")), (FREIGHT, None))

    def test_a_line_account_no_longer_in_the_chart_counts_as_not_remembered(self):
        out = _resolve(_fields("Repair"), {"account": {_line("Repair"): "99-99"}})
        self.assertEqual([row["subject"] for row in _accounts_asked(out)], [_line("Repair")])
        self.assertNotIn("line_accounts", out["applied"])

    def test_an_expense_lane_receipt_does_not_take_its_account_from_line_memory(self):
        # 费用车道只出一行通用明细：按行记的对不上，整张不能被第一行的科目定下，照旧按对方问
        fields = {**_fields("Freight", "Repair"), "posting_item_type_manual": "expense"}
        out = _resolve(fields, {"account": {_line("Repair"): REPAIR, _line("Freight"): FREIGHT}})
        self.assertEqual([row["subject"] for row in _accounts_asked(out)], [_party()])
        self.assertNotIn("line_accounts", out["applied"])

    def test_the_trace_names_the_line_key_it_used(self):
        trace = {}
        _resolve(_fields("Repair"), {"account": {_line("Repair"): REPAIR}}, trace=trace)
        self.assertEqual(trace["account"], [_line("Repair")])


class MapperTest(unittest.TestCase):
    def test_a_line_with_its_own_account_is_split_in_the_ledger(self):
        fields = _fields("Freight", "Repair")
        applied = _resolve(fields, {"account": {_party(): FREIGHT, _line("Freight"): FREIGHT, _line("Repair"): REPAIR}})["applied"]
        payload = _payload(fields, applied)
        self.assertEqual([(item["item_mode"], item.get("account")) for item in payload["items"]],
                         [("direct_account", None), ("direct_account", REPAIR)])
        purchase = {line["acc"]: line["amount"] for line in payload["lines"] if line.get("role") == "purchase"}
        self.assertEqual(purchase, {FREIGHT: "50.00", REPAIR: "50.00"})
        self.assertEqual(payload["items_account"], FREIGHT)

    def test_lines_on_the_party_account_leave_the_payload_as_before(self):
        fields = _fields("Freight", "Repair")
        before = _payload(copy.deepcopy(fields), {"account": FREIGHT, "account_from": "remembered"})
        applied = _resolve(fields, {"account": {_party(): FREIGHT, _line("Freight"): FREIGHT,
                                                _line("Repair"): FREIGHT}})["applied"]
        self.assertEqual(_payload(fields, applied), before)


class CatalogAccountTest(unittest.TestCase):
    """没定科目时同名物料为准（12-10 用户定「已定科目为准」的后半）：CC 桌面版 1.12.28 起物料目录带非库存品挂的科目（account / income），
    行仍是非库存行（按品名落那件物料），总账按行拆到它的科目；定了科目的、同名几件科目不一的、旧版目录没带科目的照旧。"""

    CATALOG = [{"code": "PN00030", "name": "Repair", "kind": "non_stock", "account": "53-09", "income": "41-09"},
               {"code": "PN00031", "name": "Freight", "kind": "non_stock", "account": "53-08"},
               {"code": "PN00032", "name": "Freight", "kind": "non_stock", "account": "53-07"}]

    def _build(self, applied, catalog=CATALOG):
        fields = _fields("Repair", "Freight")
        history = {"id": "h1", "invoice_date": "2026-12-10", "invoice_no": "SYN-1", "total_amount": "107.00", "fields": fields}
        config = {"account_set": "TEST", "fallback_acc": "51-01", "vat_input_acc": "11-05", "ap_acc": "21-02",
                  "choices": applied, "reported_products": catalog}
        result = build_express_payload(history, config=config, posting_kind="service", today=date(2026, 12, 10))
        self.assertTrue(result.ok, result.reason)
        return result.payload

    def test_an_undecided_line_follows_the_same_name_item_account_and_stays_a_named_line(self):
        payload = self._build({})
        self.assertEqual(payload["account_source"], "config_default")
        self.assertEqual([(item["item_mode"], item.get("account")) for item in payload["items"]],
                         [("non_stock_item", "53-09"), ("non_stock_item", None)])  # Freight：两件同名科目不一，照旧
        purchase = {line["acc"]: line["amount"] for line in payload["lines"] if line.get("role") == "purchase"}
        self.assertEqual(purchase, {"53-09": "50.00", "51-01": "50.00"})

    def test_a_decided_account_wins_over_the_same_name_item(self):
        payload = self._build({"account": FREIGHT, "account_from": "remembered"})
        self.assertEqual({item.get("account") for item in payload["items"]}, {None})
        self.assertEqual({item["item_mode"] for item in payload["items"]}, {"direct_account"})

    def test_an_old_catalog_without_accounts_leaves_the_payload_as_before(self):
        old = [{key: value for key, value in row.items() if key not in ("account", "income")} for row in self.CATALOG]
        self.assertEqual(self._build({}, old), self._build({}, []))

    def test_sales_follow_the_same_name_item_income_account(self):
        from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload

        fields = {"buyer_name": "Buyer", "buyer_tax": "0105550000002", "subtotal": "100.00", "vat": "7.00",
                  "invoice_number": "S-1", "items": [{"name": "Repair", "qty": "1", "subtotal": "100"}]}
        history = {"id": "h2", "invoice_date": "2026-12-10", "invoice_no": "S-1", "total_amount": "107.00", "fields": fields}
        config = {"account_set": "TEST", "revenue_acc": "41-01", "vat_output_acc": "21-05", "ar_acc": "11-03",
                  "reported_products": self.CATALOG}
        result = build_express_sales_payload(history, config=config, today=date(2026, 12, 10))
        self.assertTrue(result.ok, result.reason)
        item, = result.payload["items"]
        self.assertEqual((item["item_mode"], item.get("account")), ("non_stock_item", "41-09"))
        revenue = [line["acc"] for line in result.payload["lines"] if line.get("role") == "revenue"]
        self.assertEqual(revenue, ["41-09"])


class WrittenTest(unittest.TestCase):
    def _written(self, **over):
        fields = _fields("Freight", "Repair")
        applied = _resolve(fields, {"account": {_party(): FREIGHT, _line("Freight"): FREIGHT, _line("Repair"): REPAIR}})["applied"]
        payload = _payload(fields, applied)
        payload.update(over)
        return payload

    def test_each_direct_line_is_remembered_by_party_and_item(self):
        self.assertEqual(sorted(choices.written_line_accounts(self._written())),
                         sorted([(_line("Freight"), FREIGHT), (_line("Repair"), REPAIR)]))

    def test_written_keys_read_back_as_the_same_decision(self):
        memory = {"account": dict(choices.written_line_accounts(self._written()))}
        out = _resolve(_fields("Repair", "Freight"), memory)
        self.assertEqual(out["applied"]["line_accounts"], {"repair": REPAIR, "freight": FREIGHT})
        self.assertEqual(_accounts_asked(out), [])

    def test_accounts_not_decided_by_a_person_are_not_remembered(self):
        for source in ("task_default", "company_rule", "express_history", "category", "config_default", "item"):
            self.assertEqual(choices.written_line_accounts(self._written(account_source=source)), [], source)

    def test_the_expense_lane_single_generic_line_is_not_remembered(self):
        # 费用车道（进项税不可抵）出一行通用明细「ค่าใช้จ่าย」：不是票面的品名，不按它记
        fields = {**_fields("Freight"), "posting_item_type_manual": "expense"}
        payload = _payload(fields, {"account": FREIGHT, "account_from": "remembered"})
        self.assertEqual(payload["doc_lane"], "expense")
        self.assertEqual(choices.written_line_accounts(payload), [])

    def test_sales_and_lines_with_their_own_code_are_left_out(self):
        self.assertEqual(choices.written_line_accounts({**self._written(), "direction": "sales", "doctype": "IV"}), [])
        payload = self._written()
        payload["items"][0]["code"] = FREIGHT
        self.assertEqual(choices.written_line_accounts(payload), [(_line("Repair"), REPAIR)])


if __name__ == "__main__":
    unittest.main()
