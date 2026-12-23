"""Express 回读（2026-10 CC 闭环 L1）：纯规则（读账结果校验、期初、总账、税报行、税务草稿记录）、与推送记录的比对、推送记录
取数，以及服务的发起 / 处理 / 只留最新 / 删除 / 给税务草稿的记录。不连库、不依赖 Frappe（最小替身），工作簿用替身
（真工作簿与三个解析器的验收在 `tests/test_cowork_readback_workbooks.py`，要 openpyxl）。"""
from pathlib import Path
import gzip
import hashlib
import importlib.util
import json
import pathlib
import sys
import tempfile
import types
import unittest
from moved_modules import moved  # noqa: E402  （ADR-025 搬进共用层的模块）
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))  # Express 写账规则与 CC 线上约定在共用层（ADR-025）
APP = ROOT / "apps/pearnly_cowork/pearnly_cowork"
sys.path.insert(0, str(ROOT / "apps/pearnly_cowork"))
for _name in [n for n in sys.modules if n.split(".")[0] == "pearnly_cowork"]:
    del sys.modules[_name]

from pearnly_cowork.push.express import pushed as pushed_rules  # noqa: E402
from pearnly_cowork.readback import contracts, diff  # noqa: E402

D = Decimal


def raw(**override):
    """CC 桌面端交回的读账结果（companion/src/companion/express_read.py 的形状）。"""
    data = {
        "version": 1, "period": "2026-05", "account_set": "T9SINCER", "read_at": "2026-10-13T05:00:00Z",
        "company": {"name": "บริษัท ซินเซียร์ จำกัด", "tax_id": "0315551000297", "branch": "00000"},
        "calendar": [{"index": 1, "slot": "", "beg": "2026-01-01", "end": "2026-01-31"}],
        "accounts": [{"code": "11-01-03-06", "name": "SAVING-K Bank", "name2": "", "group": "1", "level": "",
                      "parent": ""},
                     {"code": "41-01-00-00", "name": "รายได้จากการขาย", "name2": "", "group": "4", "level": "",
                      "parent": ""},
                     {"code": "51-03-00-00", "name": "ซื้อสุทธิ", "name2": "", "group": "5", "level": "",
                      "parent": ""}],
        "balances": [{"code": "11-01-03-06", "values": {"BEGLY": "1000.00", "DEBIT3LY": "200.00",
                                                        "CREDIT3LY": "50.00", "DEBIT1": "999.00"}},
                     {"code": "21-01-00-00", "values": {"BEGLY": "-300.00"}}],
        "movements": [
            {"code": "11-01-03-06", "month": "2025-12", "trntyp": "0", "amount": "10.00"},
            {"code": "11-01-03-06", "month": "2026-04", "trntyp": "1", "amount": "60.00"},
            {"code": "11-01-03-06", "month": "2026-05", "trntyp": "0", "amount": "535.00"},
            {"code": "11-01-03-06", "month": "2026-06", "trntyp": "0", "amount": "7.00"},
            {"code": "41-01-00-00", "month": "2026-05", "trntyp": "1", "amount": "500.00"},
        ],
        "journal": [
            {"voucher": "IV690503-001", "book": "03", "date": "2026-05-03", "descrp": "ขายเชื่อ", "docstat": "N",
             "trnstat": "P", "creby": "PEARNLY", "lines": [
                 {"seq": "2", "account": "11-01-03-06", "date": "2026-05-03", "descrp": "", "trntyp": "0",
                  "amount": "535.00", "dept": ""},
                 {"seq": "5", "account": "41-01-00-00", "date": "2026-05-03", "descrp": "ค่าน้ำแข็ง", "trntyp": "1",
                  "amount": "500.00", "dept": ""},
                 {"seq": "6", "account": "21-04-00-00", "date": "2026-05-03", "descrp": "", "trntyp": "1",
                  "amount": "35.00", "dept": ""}]},
            {"voucher": "IV690510-001", "book": "03", "date": "2026-05-10", "descrp": "ยกเลิก", "docstat": "C",
             "trnstat": "P", "creby": "AOM", "lines": [
                 {"seq": "2", "account": "11-01-03-06", "date": "2026-05-10", "descrp": "", "trntyp": "0",
                  "amount": "99.00", "dept": ""}]},
        ],
        "vat": [
            {"vatrec": "S", "rectyp": "3", "vatprd": "2026-05-01", "vatdat": "2026-05-03", "docdat": "2026-05-03",
             "docnum": "IV690503-001", "refnum": "INV-1", "descrp": "ร้าน B", "prenam": "", "taxid": "0105556012345",
             "branch": "00000", "docstat": "N", "amt01": "500.00", "vat01": "35.00", "extra": {}, "deleted": False},
            {"vatrec": "S", "rectyp": "3", "vatprd": "2026-05-01", "vatdat": "2026-05-10", "docdat": "2026-05-10",
             "docnum": "IV690510-001", "refnum": "", "descrp": "ร้าน C", "prenam": "", "taxid": "", "branch": "00000",
             "docstat": "C", "amt01": "99.00", "vat01": "6.93", "extra": {}, "deleted": False},
            {"vatrec": "P", "rectyp": "3", "vatprd": "2026-06-01", "vatdat": "2026-05-28", "docdat": "2026-04-30",
             "docnum": "RR690430-004", "refnum": "A-77", "descrp": "ร้าน A", "prenam": "บจก.",
             "taxid": "0105556099999", "branch": "00001", "docstat": "N", "amt01": "10.00", "vat01": "0.70",
             "extra": {"AMT02": "5.00"}, "deleted": False},
            {"vatrec": "P", "rectyp": "3", "vatprd": "2026-05-01", "vatdat": "2026-05-20", "docdat": "2026-05-20",
             "docnum": "RR690520-003", "refnum": "", "descrp": "", "prenam": "", "taxid": "", "branch": "",
             "docstat": "N", "amt01": "3.00", "vat01": "0.21", "extra": {}, "deleted": True},
        ],
        "documents": [
            {"table": "AR", "rectyp": "3", "docnum": "IV690503-001", "docdat": "2026-05-03", "ref": "INV-1",
             "party": "C001", "party_name": "ร้าน B", "party_taxid": "0105556012345", "flgvat": "1",
             "amount": "500.00", "netval": "500.00", "vatamt": "35.00", "netamt": "535.00", "docstat": "N",
             "userid": "PEARNLY", "deleted": False},
        ],
        "diagnostics": {"missing_tables": [], "bad_rows": {}, "unbalanced": [], "orphan_lines": 0},
    }
    data.update(override)
    return data


def parsed(**override):
    return contracts.parse(raw(**override), "2026-05")


def prototype_opening(begly, ly, lines, year, month):
    """测试机原型 xmake.opening 原样搬来当对照：BEGLY + ΣLY + 从读到的最早一年起、本月之前的行（TRNTYP '0' 借，其余贷）。"""
    first = min(day.year for day, _trntyp, _amount in lines)
    total = begly + sum(ly)
    for day, trntyp, amount in lines:
        if day.year >= first and (day.year, day.month) < (year, month):
            total += amount if trntyp == "0" else -amount
    return total


class Requests(unittest.TestCase):
    def test_months_across_years_and_leap_years(self):
        self.assertEqual(contracts.month_range("2026-12"), (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(contracts.month_range("2028-02"), (date(2028, 2, 1), date(2028, 2, 29)))
        self.assertEqual(contracts.month_range("2026-02"), (date(2026, 2, 1), date(2026, 2, 28)))
        for bad in ("2026-13", "2026-5", "05/2026", "", None):
            with self.assertRaises(contracts.ContractError):
                contracts.period(bad)

    def test_account_prefixes_and_read_parameters(self):
        self.assertEqual(contracts.prefixes(["11-01", " 11-01", "4"]), ("11-01", "4"))
        self.assertEqual(contracts.prefixes(None), ())
        for bad in (["11 01"], "11-01", [1], ["x" * 21], ["1"] * 31):
            with self.assertRaises(contracts.ContractError):
                contracts.prefixes(bad)
        params = contracts.read_params("S:\\EXP69\\T9", "S:\\EXP69", "2026-05", ["RR1", "rr1", "", "X" * 21])
        self.assertEqual(params, {"account_set": "S:\\EXP69\\T9", "account_root": "S:\\EXP69", "period": "2026-05",
                                  "docnums": ["RR1"]})
        self.assertEqual(len(contracts.read_params("a", "", "2026-05", [f"D{n}" for n in range(5000)])["docnums"]),
                         contracts.DOCNUMS_MAX)
        # 点名的单据号放得进按需请求的参数上限（每条 ≤ 20 字）
        request_contracts = _load("request_contracts_for_readback", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/cc_desktop/wire/request_contracts.py")
        biggest = contracts.read_params("S:\\" + "x" * 400, "S:\\" + "y" * 400, "2026-05",
                                        [f"{n:020d}" for n in range(contracts.DOCNUMS_MAX)])
        self.assertEqual(request_contracts.params(biggest), biggest)
        with self.assertRaises(contracts.ContractError):
            contracts.read_params("", "", "2026-05")


class Parse(unittest.TestCase):
    def test_amounts_become_two_decimal_decimals_and_dates_dates(self):
        data = parsed()
        self.assertEqual(data["balances"]["11-01-03-06"]["DEBIT3LY"], D("200.00"))
        self.assertEqual(data["vat"][0]["vatdat"], date(2026, 5, 3))
        self.assertEqual(data["journal"][0]["lines"][1]["amount"], D("500.00"))
        self.assertEqual(contracts.amount("1.005"), D("1.01"))
        self.assertEqual(data["accounts"]["41-01-00-00"]["name"], "รายได้จากการขาย")
        # 账套设置与对方档科目：没交回就是空（CC 桌面版照载荷写的那种）
        self.assertEqual(data["settings"], {"cash": "", "stock": "", "purchases": "", "periodic": False})
        self.assertEqual(data["documents"][0]["party_account"], "")
        settings = {"cash": "11-01-01-00", "stock": "11-04-00-00", "purchases": "51-03-00-00", "periodic": True}
        document = dict(raw()["documents"][0], party_account="11-03-01-00")
        data = parsed(settings=settings, documents=[document])
        self.assertEqual((data["settings"], data["documents"][0]["party_account"]), (settings, "11-03-01-00"))
        self.assertFalse(parsed(settings={"periodic": "N"})["settings"]["periodic"])

    def test_bad_results_are_refused(self):
        for override in ({"version": 2}, {"period": "2026-06"}, {"movements": [{"code": "1", "month": "2026-5",
                                                                                 "trntyp": "0", "amount": "1"}]},
                         {"balances": [{"code": "1", "values": {"BEGLY": "abc"}}]},
                         {"balances": [{"code": "1", "values": {"BEGLY": "NaN"}}]},
                         {"balances": [{"code": "1", "values": {"BEGLY": 1.5}}]},
                         {"balances": [{"code": "1", "values": {"BEGLY": "1E+30"}}]},
                         {"settings": []}, {"settings": {"cash": "1" * 31}},
                         {"balances": [{"code": "1", "values": {"x y": "1"}}]},
                         {"documents": [{"table": "XX"}]}, {"vat": [{"vatdat": "2026-13-01"}]},
                         {"journal": [{"voucher": "V" * 31}]}, {"accounts": "x"}, {"company": []}):
            with self.assertRaises(contracts.ContractError, msg=override):
                parsed(**override)
        with self.assertRaises(contracts.ContractError):
            contracts.parse([], "2026-05")


class OpeningAndLedger(unittest.TestCase):
    def test_opening_is_begly_plus_last_year_plus_earlier_lines_like_the_prototype(self):
        data = parsed()
        # 1000 + (200 − 50) + 2025-12 借 10 + 2026-04 贷 60；本月与之后的行不算；DEBIT1（今年的桶）不算
        self.assertEqual(contracts.opening("11-01-03-06", data), D("1100.00"))
        lines = [(date(2025, 12, 31), "0", D("10.00")), (date(2026, 4, 2), "1", D("60.00")),
                 (date(2026, 5, 3), "0", D("535.00")), (date(2026, 6, 1), "0", D("7.00"))]
        self.assertEqual(contracts.opening("11-01-03-06", data),
                         prototype_opening(D("1000.00"), [D("150.00")], lines, 2026, 5))
        self.assertEqual(contracts.opening("21-01-00-00", data), D("-300.00"))
        self.assertEqual(contracts.opening("99-99", data), D("0.00"))
        # 非 1 月起账（11 月起，CY 跨 2025–2026）：期初按日历月累计，与会计期间怎么划无关，口径不变
        november = [{"index": 1, "slot": "", "beg": "2025-11-01", "end": "2025-11-30"},
                    {"index": 3, "slot": "", "beg": "2026-01-01", "end": "2026-01-31"},
                    {"index": 1, "slot": "NY", "beg": "2026-11-01", "end": "2026-11-30"}]
        self.assertEqual(contracts.opening("11-01-03-06", parsed(calendar=november)), D("1100.00"))
        self.assertEqual(contracts.opening("11-01-03-06", contracts.parse(raw(period="2026-01"), "2026-01")),
                         prototype_opening(D("1000.00"), [D("150.00")], lines, 2026, 1))

    def test_ledger_lists_accounts_with_an_opening_or_lines_in_order_with_running_balances(self):
        accounts = contracts.ledger(parsed())
        self.assertEqual([item["code"] for item in accounts], ["11-01-03-06", "21-01-00-00", "21-04-00-00",
                                                               "41-01-00-00"])
        bank = accounts[0]
        self.assertEqual((bank["name"], bank["opening"], bank["debit"], bank["credit"], bank["closing"]),
                         ("SAVING-K Bank", D("1100.00"), D("535.00"), D("0.00"), D("1635.00")))
        # 作废的凭证（IV690510-001）不列；行的说明空着用凭证头的
        self.assertEqual([(line["voucher"], line["descrp"], line["balance"]) for line in bank["lines"]],
                         [("IV690503-001", "ขายเชื่อ", D("1635.00"))])
        revenue = accounts[-1]
        self.assertEqual((revenue["opening"], revenue["credit"], revenue["closing"], revenue["lines"][0]["debit"]),
                         (D("0.00"), D("500.00"), D("-500.00"), None))  # 贷方科目余额为负
        self.assertEqual([item["code"] for item in contracts.ledger(parsed(), ("11-01", "41"))],
                         ["11-01-03-06", "41-01-00-00"])

    def test_lines_sort_by_date_voucher_then_line_number(self):
        journal = [{"voucher": voucher, "book": "00", "date": day, "descrp": "", "docstat": "N", "creby": "",
                    "lines": [{"seq": seq, "account": "11", "date": day, "descrp": "", "trntyp": "0",
                               "amount": "1.00", "dept": ""} for seq in ("10", "2")]}
                   for voucher, day in (("JV2", "2026-05-02"), ("JV1", "2026-05-02"), ("JV0", "2026-05-09"))]
        lines = contracts.ledger(parsed(journal=journal, balances=[], movements=[]))[0]["lines"]
        self.assertEqual([(line["voucher"], line["seq"]) for line in lines],
                         [("JV1", "2"), ("JV1", "10"), ("JV2", "2"), ("JV2", "10"), ("JV0", "2"), ("JV0", "10")])

    def test_warnings_from_the_computer_and_the_data(self):
        diag = {"missing_tables": ["GLBAL"], "bad_rows": {"ISVAT": 2}, "unbalanced": ["HP1"], "orphan_lines": 3,
                "snapshot_changed": True}
        journal = raw()["journal"][:1]
        journal[0] = {**journal[0], "lines": journal[0]["lines"] + [{"seq": "9", "account": "1", "date": "2026-05-03",
                                                                   "descrp": "", "trntyp": "X", "amount": "1"}]}
        codes = [item["code"] for item in contracts.warnings(parsed(diagnostics=diag, journal=journal))]
        self.assertEqual(codes, ["books_changed_while_reading", "tables_missing", "unreadable_rows",
                                 "unbalanced_vouchers", "lines_without_voucher", "unknown_debit_credit",
                                 "other_vat_columns"])
        # 电脑交回的诊断形状不对：当没有，不挡出表（以前 bad_rows 是列表时抛 AttributeError，回读一直停在 reading）
        odd = {"missing_tables": "GLBAL", "bad_rows": ["ISVAT"], "unbalanced": "HP1", "orphan_lines": "3",
               "snapshot_changed": "yes"}
        self.assertEqual([item["code"] for item in contracts.warnings(parsed(diagnostics=odd))], ["other_vat_columns"])


class VatRowsAndRecords(unittest.TestCase):
    def test_reports_take_the_tax_month_zero_the_cancelled_and_skip_deleted(self):
        data = parsed()
        sales = contracts.vat_rows(data, "S")
        self.assertEqual([(row["invoice"], row["ref"], row["base"], row["vat"], row["void"]) for row in sales],
                         [("INV-1", "IV690503-001", D("500.00"), D("35.00"), False),
                          ("IV690510-001", "IV690510-001", D("0.00"), D("0.00"), True)])
        # 进项：RR690430-004 的税期在下月（不进本月税报）；RR690520-003 软删
        self.assertEqual(contracts.vat_rows(data, "P"), [])
        self.assertEqual(contracts.totals(sales), {"count": 2, "before_vat": "500.00", "vat": "35.00",
                                                   "total": "535.00"})

    def test_records_for_tax_drafts_follow_the_agreed_shape(self):
        records = contracts.vat_records(parsed(), {"iv690503-001": "H-1"})
        self.assertEqual([record["docnum"] for record in records],
                         ["RR690520-003", "RR690430-004", "IV690503-001", "IV690510-001"])
        purchase = records[1]
        self.assertEqual(purchase, {"side": "P", "rectyp": "3", "period": "2026-06", "tax_date": "2026-05-28",
                                    "doc_date": "2026-04-30", "docnum": "RR690430-004", "refnum": "A-77",
                                    "name": "ร้าน A", "prefix": "บจก.", "tax_id": "0105556099999", "branch": "00001",
                                    "amount": "10.00", "vat": "0.70", "status": "N", "deleted": False})
        self.assertTrue(records[0]["deleted"])
        self.assertEqual(records[2]["history"], "H-1")
        self.assertNotIn("history", records[3])
        self.assertEqual(records[3]["status"], "C")
        # 本月税务记录的单号（顺延抵扣的进项 RR690430-004 单据日在 4 月）：按它找推送记录，记录才带得上 history
        self.assertEqual(diff.tax_numbers(parsed()), ["IV690503-001", "IV690510-001", "RR690430-004", "RR690520-003"])


def pushed_item(**override):
    item = {"record": "CWP-1", "history": "H-1", "docnum": "IV690503-001", "direction": "sales", "doctype": "IV",
            "date": "2026-05-03", "ref_no": "INV-1", "party_code": "C001", "party_name": "ร้าน B",
            "party_tax_id": "0105556012345", "base": "500.00", "vat": "35.00", "total": "535.00",
            "lines": [{"acc": "11-01-03-06", "side": "D", "amount": "535.00"},
                      {"acc": "41-01-00-00", "side": "C", "amount": "500.00"},
                      {"acc": "21-04-00-00", "side": "C", "amount": "35.00"}], "stock": False}
    item.update(override)
    return item


class Compare(unittest.TestCase):
    def changes(self, item, **override):
        found = diff.compare([item], parsed(**override))
        return [(row["change"], row["field"], row["pushed"], row["now"]) for row in found["changes"]], found

    def test_an_untouched_document_has_no_changes(self):
        changes, found = self.changes(pushed_item())
        self.assertEqual(changes, [])
        self.assertEqual(found["counts"], {"pushed": 1, "unchanged": 1, "changed": 0, "deleted": 0, "missing": 0,
                                           "voided": 0, "direct": 0})

    def test_each_changed_field_is_listed_with_before_and_after(self):
        document = dict(raw()["documents"][0], docdat="2026-05-04", rectyp="1", party="C009", party_name="ร้าน X",
                        ref="INV-2", netval="400.00", vatamt="28.00", netamt="428.00")
        changes, found = self.changes(pushed_item(), documents=[document])
        self.assertEqual(changes, [
            ("changed", "date", "2026-05-03", "2026-05-04"), ("changed", "kind", "IV", "HS"),
            ("changed", "party", "C001 ร้าน B", "C009 ร้าน X"), ("changed", "ref_no", "INV-1", "INV-2"),
            ("changed", "before_vat", "500.00", "400.00"), ("changed", "vat", "35.00", "28.00"),
            ("changed", "total", "535.00", "428.00")])
        self.assertEqual(found["counts"]["changed"], 1)
        self.assertEqual(found["changes"][0]["history"], "H-1")

    def test_vat_record_and_entries(self):
        journal = raw()["journal"]
        journal[0] = {**journal[0], "lines": journal[0]["lines"][:2] + [
            {"seq": "6", "account": "21-04-00-00", "date": "2026-05-03", "descrp": "", "trntyp": "1",
             "amount": "30.00", "dept": ""}, {"seq": "7", "account": "53-00", "date": "2026-05-03", "descrp": "",
                                              "trntyp": "1", "amount": "5.00", "dept": ""}]}
        changes, _found = self.changes(pushed_item(), journal=journal, vat=raw()["vat"][1:])
        self.assertEqual(changes, [
            ("changed", "vat_record", "35.00", ""),
            ("changed", "entries", "11-01-03-06 +535.00; 21-04-00-00 -35.00; 41-01-00-00 -500.00",
             "11-01-03-06 +535.00; 21-04-00-00 -30.00; 41-01-00-00 -500.00; 53-00 -5.00")])
        vat = dict(raw()["vat"][0], amt01="499.00")
        changes, _found = self.changes(pushed_item(stock=True), journal=journal, vat=[vat])
        # 存货单只比表头（小助手另写重分类分录）
        self.assertEqual(changes, [("changed", "vat_before_vat", "500.00", "499.00")])

    def test_deleted_missing_and_cancelled(self):
        deleted = dict(raw()["documents"][0], deleted=True)
        self.assertEqual(self.changes(pushed_item(), documents=[deleted])[0], [("deleted", "", "", "")])
        self.assertEqual(self.changes(pushed_item(), documents=[])[0], [("missing", "", "", "")])
        voided = dict(raw()["documents"][0], docstat="C")
        changes, found = self.changes(pushed_item(), documents=[voided])
        self.assertEqual((changes, found["counts"]["voided"]), ([("voided", "", "", "")], 1))

    def test_a_purchase_changed_from_credit_to_cash(self):
        document = {"table": "AP", "rectyp": "1", "docnum": "RR690502-001", "docdat": "2026-05-02", "ref": "INV-9",
                    "party": "S001", "party_name": "ร้าน A", "party_taxid": "", "flgvat": "1", "amount": "1000.00",
                    "netval": "1000.00", "vatamt": "0.00", "netamt": "1000.00", "docstat": "N", "userid": "PEARNLY",
                    "deleted": False}
        item = pushed_item(docnum="RR690502-001", direction="purchase", doctype="RR", date="2026-05-02",
                           ref_no="INV-9", party_code="S001", base="1000.00", vat="0.00", total="1000.00", lines=[])
        changes, _found = self.changes(item, documents=[document])
        self.assertEqual(changes, [("changed", "kind", "RR", "HP")])
        self.assertEqual(diff.kind(dict(document, rectyp="9", docnum="PS690502-001")), "PS")

    def test_a_new_party_is_compared_by_tax_id(self):
        document = dict(raw()["documents"][0], party_taxid="0999999999999")
        changes, _found = self.changes(pushed_item(party_code=""), documents=[document])
        self.assertEqual(changes, [("changed", "party", "0105556012345 ร้าน B", "0999999999999 ร้าน B")])

    def test_entries_made_directly_in_express(self):
        documents = raw()["documents"] + [
            {"table": "AP", "rectyp": "1", "docnum": "HP690512-001", "docdat": "2026-05-12", "ref": "R9",
             "party": "S9", "party_name": "ร้าน D", "party_taxid": "", "flgvat": "1", "amount": "100.00",
             "netval": "100.00", "vatamt": "7.00", "netamt": "107.00", "docstat": "N", "userid": "AOM",
             "deleted": False},
            {"table": "AP", "rectyp": "1", "docnum": "HP690513-001", "docdat": "2026-05-13", "ref": "",
             "party": "", "party_name": "", "party_taxid": "", "flgvat": "", "amount": "1.00", "netval": "1.00",
             "vatamt": "0", "netamt": "1.00", "docstat": "C", "userid": "AOM", "deleted": False}]
        journal = raw()["journal"] + [
            {"voucher": "JV690531-001", "book": "00", "date": "2026-05-31", "descrp": "ค่าธรรมเนียม", "docstat": "N",
             "trnstat": "P", "creby": "BEE", "lines": [
                 {"seq": "1", "account": "53-00", "date": "2026-05-31", "descrp": "", "trntyp": "0", "amount": "20",
                  "dept": ""},
                 {"seq": "2", "account": "11-01-03-06", "date": "2026-05-31", "descrp": "", "trntyp": "1",
                  "amount": "20", "dept": ""}]},
            {"voucher": "HP690512-001", "book": "01", "date": "2026-05-12", "descrp": "", "docstat": "N",
             "trnstat": "P", "creby": "AOM", "lines": []}]
        found = diff.compare([pushed_item()], parsed(documents=documents, journal=journal))
        self.assertEqual(found["direct"], [
            {"docnum": "HP690512-001", "date": "2026-05-12", "kind": "HP", "party": "S9 ร้าน D", "before_vat": "100.00",
             "vat": "7.00", "total": "107.00", "entered_by": "AOM", "book": ""},
            {"docnum": "JV690531-001", "date": "2026-05-31", "kind": "", "party": "", "before_vat": "", "vat": "",
             "total": "20.00", "entered_by": "BEE", "book": "00"}])
        self.assertEqual(found["counts"]["direct"], 2)
        self.assertEqual(diff.month_numbers(parsed(documents=documents, journal=journal)),
                         ["HP690512-001", "HP690513-001", "IV690503-001", "IV690510-001", "JV690531-001"])


    def test_a_push_found_only_for_its_tax_record_is_not_compared(self):
        # 顺延抵扣的进项：单据日在 4 月，只因 5 月的税务记录按单号查来（为了 history），4 月的单不在这次读的账里
        item = pushed_item(docnum="RR690430-004", direction="purchase", doctype="RR", date="2026-04-30", lines=[])
        found = diff.compare([pushed_item(), item], parsed())
        self.assertEqual((found["changes"], found["counts"]["pushed"], found["counts"]["missing"]), ([], 1, 0))


def entry_case(doctype, pushed_lines, now_lines, settings=None, party_account=""):
    """一张推送过的单（载荷的分录 pushed_lines）与它在 Express 里的凭证（now_lines：[(科目, 借正贷负)]）的比对结果。"""
    purchase = doctype in ("RR", "HP")
    number = f"{doctype}690512-001"
    rectyp = "1" if doctype in ("HP", "HS") else "3"
    document = {"table": "AP" if purchase else "AR", "rectyp": rectyp, "docnum": number, "docdat": "2026-05-12",
                "ref": "A-77", "party": "P001", "party_name": "ร้าน A", "party_taxid": "",
                "party_account": party_account, "flgvat": "1", "amount": "100.00", "netval": "100.00", "vatamt": "7.00", "netamt": "107.00",
                "docstat": "N", "userid": "PEARNLY", "deleted": False}
    vat = {"vatrec": "P" if purchase else "S", "rectyp": rectyp, "vatprd": "2026-05-01", "vatdat": "2026-05-12",
           "docdat": "2026-05-12", "docnum": number, "refnum": "A-77", "descrp": "ร้าน A", "prenam": "", "taxid": "",
           "branch": "00000", "docstat": "N", "amt01": "100.00", "vat01": "7.00", "extra": {}, "deleted": False}
    voucher = {"voucher": number, "book": "01", "date": "2026-05-12", "descrp": "", "docstat": "N", "trnstat": "P",
               "creby": "PEARNLY", "lines": [
                   {"seq": str(seq), "account": account, "date": "2026-05-12", "descrp": "",
                    "trntyp": "0" if value > 0 else "1", "amount": f"{abs(value):.2f}", "dept": ""}
                   for seq, (account, value) in enumerate(now_lines)]}
    item = pushed_item(docnum=number, direction="purchase" if purchase else "sales", doctype=doctype,
                       date="2026-05-12", ref_no="A-77", party_code="P001", party_name="ร้าน A", base="100.00",
                       vat="7.00", total="107.00",
                       lines=[{"acc": acc, "side": side, "amount": amount} for acc, side, amount in pushed_lines])
    found = diff.compare([item], parsed(documents=[document], vat=[vat], journal=[voucher], settings=settings or {}))
    return [(row["field"], row["pushed"], row["now"]) for row in found["changes"]]


CASH, BANK, AP, AP_SUPPLIER, AR, INPUT_VAT, OUTPUT_VAT = (
    "11-01-01-00", "11-01-03-06", "21-02-01-00", "21-01-00-02", "11-03-01-00", "11-05-00-00", "21-04-00-00")
SETTINGS = {"cash": CASH, "stock": "11-04-00-00", "purchases": "51-03-00-00", "periodic": False}
PURCHASE = [("51-03-00-00", "D", "100.00"), (INPUT_VAT, "D", "7.00"), (AP, "C", "107.00")]
SALE = [(AR, "D", "107.00"), ("41-01-00-00", "C", "100.00"), (OUTPUT_VAT, "C", "7.00")]


class EntriesAsWritten(unittest.TestCase):
    """分录按 CC 桌面版实际写进 Express 的科目比（`dbf_writer._write_all` / `dbf_sales._write_all` 的换法），没人动过的单
    不报改过；新旧两种写法都认，换成别的科目照报。"""

    def test_a_cash_purchase_and_a_cash_sale_paid_from_the_cash_account_are_unchanged(self):
        self.assertEqual(entry_case("HP", PURCHASE, [("51-03-00-00", 100), (INPUT_VAT, 7), (CASH, -107)], SETTINGS), [])
        self.assertEqual(entry_case("HS", SALE, [(CASH, 107), ("41-01-00-00", -100), (OUTPUT_VAT, -7)], SETTINGS), [])
        # 2026-10-08 以前的 CC 桌面版照载荷写（贷应付）：也不算改过
        self.assertEqual(entry_case("HP", PURCHASE, [("51-03-00-00", 100), (INPUT_VAT, 7), (AP, -107)], SETTINGS), [])

    def test_credit_documents_use_the_partys_control_account(self):
        now = [("51-03-00-00", 100), (INPUT_VAT, 7), (AP_SUPPLIER, -107)]
        self.assertEqual(entry_case("RR", PURCHASE, now, SETTINGS, party_account=AP_SUPPLIER), [])
        sale = [("11-03-02-00", 107), ("41-01-00-00", -100), (OUTPUT_VAT, -7)]
        self.assertEqual(entry_case("IV", SALE, sale, SETTINGS, party_account="11-03-02-00"), [])
        # 对方档上没挂这个科目：照报改过
        self.assertEqual(entry_case("RR", PURCHASE, now, SETTINGS)[0][0], "entries")

    def test_a_periodic_account_set_books_stock_purchases_to_the_purchases_account(self):
        pushed = [("11-04-00-00", "D", "100.00"), (INPUT_VAT, "D", "7.00"), (AP, "C", "107.00")]
        now = [("51-03-00-00", 100), (INPUT_VAT, 7), (AP, -107)]
        self.assertEqual(entry_case("RR", pushed, now, dict(SETTINGS, periodic=True)), [])
        self.assertEqual(entry_case("RR", pushed, [("11-04-00-00", 100), (INPUT_VAT, 7), (AP, -107)],
                                    dict(SETTINGS, periodic=True)), [])
        # 永续盘存的账套不换：记到购货科目是会计改的
        self.assertEqual(entry_case("RR", pushed, now, SETTINGS), [
            ("entries", "11-04-00-00 +100.00; 11-05-00-00 +7.00; 21-02-01-00 -107.00",
             "11-05-00-00 +7.00; 21-02-01-00 -107.00; 51-03-00-00 +100.00")])

    def test_a_payment_moved_to_another_account_or_a_reclassified_expense_is_a_change(self):
        self.assertEqual(entry_case("HP", PURCHASE, [("51-03-00-00", 100), (INPUT_VAT, 7), (BANK, -107)], SETTINGS), [
            ("entries", "11-01-01-00 -107.00; 11-05-00-00 +7.00; 51-03-00-00 +100.00",
             "11-01-03-06 -107.00; 11-05-00-00 +7.00; 51-03-00-00 +100.00")])
        self.assertEqual(entry_case("HP", PURCHASE, [("52-08-00-00", 100), (INPUT_VAT, 7), (CASH, -107)], SETTINGS), [
            ("entries", "11-01-01-00 -107.00; 11-05-00-00 +7.00; 51-03-00-00 +100.00",
             "11-01-01-00 -107.00; 11-05-00-00 +7.00; 52-08-00-00 +100.00")])
        changed = entry_case("HP", PURCHASE, [("51-03-00-00", 100), (INPUT_VAT, 7), (CASH, -100)], SETTINGS)
        self.assertEqual(changed[0][1], "11-01-01-00 -107.00; 11-05-00-00 +7.00; 51-03-00-00 +100.00")


class PushedRecords(unittest.TestCase):
    def test_a_push_record_gives_what_the_comparison_needs(self):
        payload = {"direction": "purchase", "doctype": "rr", "docdate_be": "690515", "ref_no": " INV-9 ",
                   "supplier": {"code": "", "name": "ร้าน A", "tax_id": "0105556012345"}, "base_amount": "1,000",
                   "vat_amount": 70, "total_amount": "1070.00",
                   "lines": [{"acc": "51-03", "side": "D", "amount": "1000"}, {"acc": "", "side": "D"},
                             {"acc": "21-01", "side": "X", "amount": "1"}]}
        response = {"express_docnum": "RR690515-001", "meta": {"party_code": "S0042"},
                    "line_modes": [{"mode": "stock_item"}]}
        item = pushed_rules.project("CWP-1", "H-1", "RR690515-001", payload, response)
        self.assertEqual(item, {"record": "CWP-1", "history": "H-1", "docnum": "RR690515-001",
                                "direction": "purchase", "doctype": "RR", "date": "2026-05-15", "ref_no": "INV-9",
                                "party_code": "S0042", "party_name": "ร้าน A", "party_tax_id": "0105556012345",
                                "base": "1000.00", "vat": "70.00", "total": "1070.00",
                                "lines": [{"acc": "51-03", "side": "D", "amount": "1000.00"}], "stock": True,
                                "vouchers": []})
        self.assertIsNone(pushed_rules.project("CWP-2", "H", "X", {"direction": "other"}, {}))
        self.assertIsNone(pushed_rules.project("CWP-2", "H", "", payload, {}))
        self.assertEqual(pushed_rules.be_date("700229"), None)  # 2027 不是闰年
        self.assertEqual(pushed_rules.be_date("710229"), date(2028, 2, 29))
        self.assertTrue(pushed_rules.in_window(item, date(2026, 5, 1), date(2026, 5, 31)))
        self.assertFalse(pushed_rules.in_window(item, date(2026, 6, 1), date(2026, 6, 30)))
        self.assertFalse(pushed_rules.in_window(item, None, None))

    def test_a_long_supplier_invoice_number_is_compared_as_written(self):
        # REFNUM 只有 15 字节：CC 桌面版先去分隔符、还放不下留后 15 字节（`purchase_adapter.fit_ref_no`）
        self.assertEqual(pushed_rules.fit_ref_no("G0012-69-0045871"), "G0012690045871")
        self.assertEqual(pushed_rules.fit_ref_no(" INV-9 "), "INV-9")
        self.assertEqual(pushed_rules.fit_ref_no("AB/CD.EF GH-IJKLMNOPQ"), "CDEFGHIJKLMNOPQ")
        self.assertEqual(pushed_rules.fit_ref_no("ใบกำกับภาษีเลขที่-12345"), "ภาษีเลขที่12345")
        payload = {"direction": "purchase", "doctype": "RR", "docdate_be": "690512", "ref_no": "G0012-69-0045871",
                   "supplier": {"code": "S001"}, "lines": []}
        item = pushed_rules.project("CWP-1", "H-1", "RR690512-001", payload, {})
        self.assertEqual(item["ref_no"], "G0012690045871")
        document = {"table": "AP", "rectyp": "3", "docnum": "RR690512-001", "docdat": "2026-05-12",
                    "ref": "G0012690045871", "party": "S001", "party_name": "", "party_taxid": "", "flgvat": "1",
                    "amount": "0", "netval": "0", "vatamt": "0", "netamt": "0", "docstat": "N", "userid": "PEARNLY",
                    "deleted": False}
        self.assertEqual(diff.compare([item], parsed(documents=[document]))["changes"], [])
        # 销项进参考号栏 YOUREF 30 字节：放得下照原样，放不下的代录照同一种缩法（直写超 15 字节不写）
        sale = dict(payload, direction="sales", ref_no="IV-2026-05-000001", customer={"code": "C1"})
        self.assertEqual(pushed_rules.project("CWP-2", "H", "IV1", sale, {})["ref_no"], "IV-2026-05-000001")
        sale["ref_no"] = "INV-2569/12-000124-ABCDEFGH-01234"
        self.assertEqual(pushed_rules.project("CWP-2", "H", "IV1", sale, {})["ref_no"], "INV256912000124ABCDEFGH01234")


class SalesRevenueByItemGroup(unittest.TestCase):
    """CC 桌面版 1.12.18 起销货收入照物料科目组记：回执 ``meta.revenue`` 是实际记的收入贷方，推送记录据此换掉载荷的收入行，
    读回不把它报成「会计改过」；没有它的旧记录照载荷比。"""

    WRITTEN = [{"acc": "41-02-00-00", "amount": "60"}, {"acc": "41-01-00-00", "amount": "40.00"}]

    def _sale(self, lines, revenue):
        from pearnly_core.express_rules.push import common as push_common

        payload = {"direction": "sales", "doctype": "IV", "docdate_be": "690512", "ref_no": "A-77",
                   "customer": {"code": "P001"}, "lines": lines}
        meta = push_common.sanitize_push_meta({"party_code": "P001", "revenue": revenue})
        return pushed_rules.project("CWP-9", "H-9", "IV690512-001", payload, {"meta": meta})

    def test_the_push_meta_keeps_a_clean_revenue_list_only(self):
        from pearnly_core.express_rules.push import common as push_common

        self.assertEqual(push_common.sanitize_push_meta({"revenue": self.WRITTEN})["revenue"],
                         [{"acc": "41-02-00-00", "amount": "60.00"}, {"acc": "41-01-00-00", "amount": "40.00"}])
        for bad in ([{"acc": "", "amount": "1"}], [{"acc": "41", "amount": "x"}], [{"acc": "41", "amount": "-1"}],
                    [{"acc": "4" * 16, "amount": "1"}], "41", [], [{"acc": "41", "amount": "1"}] * 41):
            self.assertNotIn("revenue", push_common.sanitize_push_meta({"revenue": bad}))

    def test_the_written_revenue_replaces_the_payload_revenue_line(self):
        old = [{"acc": acc, "side": side, "amount": amount} for acc, side, amount in SALE]
        item = self._sale(old, self.WRITTEN)
        self.assertEqual([(line["acc"], line["side"], line["amount"]) for line in item["lines"]],
                         [(AR, "D", "107.00"), ("41-02-00-00", "C", "60.00"), ("41-01-00-00", "C", "40.00"),
                          (OUTPUT_VAT, "C", "7.00")])
        roles = [{"acc": AR, "side": "D", "role": "asset", "amount": "107"},
                 {"acc": "41-01-00-00", "side": "C", "role": "revenue", "amount": "70"},
                 {"acc": "41-03-00-00", "side": "C", "role": "revenue", "amount": "30"},
                 {"acc": OUTPUT_VAT, "side": "C", "role": "output_vat", "amount": "7"}]
        self.assertEqual([line["acc"] for line in self._sale(roles, self.WRITTEN)["lines"]],
                         [AR, "41-02-00-00", "41-01-00-00", OUTPUT_VAT])
        self.assertEqual([line["acc"] for line in self._sale(old, [])["lines"]], [line[0] for line in SALE])

    def test_a_sale_written_by_item_group_is_not_a_change_but_without_the_meta_it_would_be(self):
        now = [(AR, 107), ("41-02-00-00", -60), ("41-01-00-00", -40), (OUTPUT_VAT, -7)]
        old = [{"acc": acc, "side": side, "amount": amount} for acc, side, amount in SALE]
        written = [(line["acc"], line["side"], line["amount"]) for line in self._sale(old, self.WRITTEN)["lines"]]
        self.assertEqual(entry_case("IV", written, now), [])
        self.assertEqual([row[0] for row in entry_case("IV", SALE, now)], ["entries"])


POS_QR, POS_CARD, REVENUE = "11-01-03-06", "11-01-03-07", "41-01-00-00"


def _voucher(number, book, lines, docstat="N", creby="PEARNLY"):
    """一张凭证（lines：[(科目, 借正贷负)]）。"""
    return {"voucher": number, "book": book, "date": "2026-05-13", "descrp": "", "docstat": docstat, "trnstat": "P",
            "creby": creby, "lines": [
                {"seq": str(seq), "account": account, "date": "2026-05-13", "descrp": "",
                 "trntyp": "0" if value > 0 else "1", "amount": f"{abs(value):.2f}", "dept": ""}
                for seq, (account, value) in enumerate(lines, 1)]}


def pos_day(journal=None, **override):
    """一张推送过的 POS 日汇总票（载荷 3）：推送记录 + Express 里 CC 桌面版写下的样子（`dbf_sales._write_all` 与
    `pos_journal.write`）——现销 HS 单号自编、YOUREF 与销项税 REFNUM 是票号区间、借账套现金科目；QR 与刷卡各一张普通
    日记账凭证「借 收款科目 / 贷 现金」。``journal`` 按凭证号替换（None = 那张不在了）。"""
    from pearnly_core.express_rules.contracts import pos as pos_contract
    from pearnly_core.express_rules.push import common as push_common

    ref = pos_contract.day_ref("A0001", "A0120", date(2026, 5, 13))
    payload = {"direction": "sales", "doctype": "HS", "docdate_be": "690513", "ref_no": ref,
               "customer": {"code": "CASH", "name": "เงินสด"}, "base_amount": "1000.00", "vat_amount": "70.00",
               "total_amount": "1070.00", "payload_version": 3,
               "lines": [{"acc": "11-03-01-00", "side": "D", "amount": "1070.00"},
                         {"acc": REVENUE, "side": "C", "amount": "1000.00"},
                         {"acc": OUTPUT_VAT, "side": "C", "amount": "70.00"}],
               "pos": {"first": "A0001", "last": "A0120", "count": 120, "docnum": "auto", "cash": "270.00",
                       "transfers": [{"acc": POS_QR, "amount": "500.00", "label": "QR"},
                                     {"acc": POS_CARD, "amount": "300.00", "label": "Card"}]}}
    # 回执经推送服务的白名单净化（小助手 `worker._push_meta` 把凭证号放在 notes.pos_vouchers）
    meta = push_common.sanitize_push_meta({"party_code": "CASH", "docnum": "HS690513-001",
                                           "notes": {"pos_vouchers": ["JV690513-001", "JV690513-002"]}})
    item = pushed_rules.project("CWP-7", "H-7", "HS690513-001", payload,
                                {"express_docnum": "HS690513-001", "meta": meta})
    document = {"table": "AR", "rectyp": "1", "docnum": "HS690513-001", "docdat": "2026-05-13", "ref": ref,
                "party": "CASH", "party_name": "เงินสด", "party_taxid": "", "flgvat": "1", "amount": "1070.00",
                "netval": "1000.00", "vatamt": "70.00", "netamt": "1070.00", "docstat": "N", "userid": "PEARNLY",
                "deleted": False}
    vat = {"vatrec": "S", "rectyp": "1", "vatprd": "2026-05-01", "vatdat": "2026-05-13", "docdat": "2026-05-13",
           "docnum": "HS690513-001", "refnum": ref, "descrp": "ใบกำกับภาษีอย่างย่อ A0001-A0120", "prenam": "",
           "taxid": "", "branch": "00000", "docstat": "N", "amt01": "1000.00", "vat01": "70.00", "extra": {},
           "deleted": False}
    vouchers = {"HS690513-001": _voucher("HS690513-001", "02", [(CASH, 1070), (REVENUE, -1000), (OUTPUT_VAT, -70)]),
                "JV690513-001": _voucher("JV690513-001", "00", [(POS_QR, 500), (CASH, -500)]),
                "JV690513-002": _voucher("JV690513-002", "00", [(POS_CARD, 300), (CASH, -300)])}
    vouchers.update(journal or {})
    data = dict(documents=[document], vat=[vat], journal=[row for row in vouchers.values() if row],
                settings=SETTINGS)
    data.update(override)
    return item, parsed(**data)


class PosDays(unittest.TestCase):
    """POS 导出按天录的销售（L9，载荷 3）：日汇总 HS 照常比，同一次写入的转账凭证算推送过的、不算直接录入。"""

    def test_a_pos_day_as_written_has_no_changes_and_its_vouchers_are_not_direct_entries(self):
        item, data = pos_day()
        self.assertEqual(item["vouchers"], [{"voucher": "JV690513-001", "acc": POS_QR, "amount": "500.00"},
                                            {"voucher": "JV690513-002", "acc": POS_CARD, "amount": "300.00"}])
        found = diff.compare([item], data)
        self.assertEqual((found["changes"], found["direct"]), ([], []))
        self.assertEqual(found["counts"], {"pushed": 1, "unchanged": 1, "changed": 0, "deleted": 0, "missing": 0,
                                           "voided": 0, "direct": 0})
        # 回执里没有凭证号（推送服务以前把 notes 整个滤掉）：两张凭证就会被当成直接在 Express 录的
        unknown = diff.compare([dict(item, vouchers=[])], data)
        self.assertEqual([row["docnum"] for row in unknown["direct"]], ["JV690513-001", "JV690513-002"])

    def test_a_changed_deleted_or_voided_voucher_is_a_change_of_that_day(self):
        item, data = pos_day(journal={"JV690513-002": None})
        found = diff.compare([item], data)
        self.assertEqual([(row["change"], row["field"], row["pushed"], row["now"]) for row in found["changes"]], [
            ("changed", "entries", "JV690513-002: 11-01-01-00 -300.00; 11-01-03-07 +300.00", "JV690513-002: ")])
        self.assertEqual((found["counts"]["changed"], found["direct"]), (1, []))
        moved = _voucher("JV690513-001", "00", [("11-01-03-09", 500), (CASH, -500)], creby="AOM")
        item, data = pos_day(journal={"JV690513-001": moved})
        self.assertEqual([row["now"] for row in diff.compare([item], data)["changes"]],
                         ["JV690513-001: 11-01-01-00 -500.00; 11-01-03-09 +500.00"])
        voided = _voucher("JV690513-001", "00", [(POS_QR, 500), (CASH, -500)], docstat="C")
        item, data = pos_day(journal={"JV690513-001": voided})
        changes = diff.compare([item], data)["changes"]
        self.assertEqual([(row["field"], row["now"]) for row in changes], [("entries", "JV690513-001: ")])

    def test_the_pos_day_itself_is_compared_like_any_cash_sale(self):
        # 账套没设现金科目时 CC 桌面版照载荷借（转账凭证也贷同一个科目）：不算改过
        receivable = "11-03-01-00"
        item, data = pos_day(settings={}, journal={
            "HS690513-001": _voucher("HS690513-001", "02", [(receivable, 1070), (REVENUE, -1000),
                                                            (OUTPUT_VAT, -70)]),
            "JV690513-001": _voucher("JV690513-001", "00", [(POS_QR, 500), (receivable, -500)]),
            "JV690513-002": _voucher("JV690513-002", "00", [(POS_CARD, 300), (receivable, -300)])})
        self.assertEqual(diff.compare([item], data)["changes"], [])
        # 会计改了票号区间（YOUREF）或金额：照报
        item, data = pos_day()
        data["documents"][0] = dict(data["documents"][0], ref="A0001-A0119", netamt=D("1060.00"))
        changes = [(row["field"], row["pushed"], row["now"]) for row in diff.compare([item], data)["changes"]]
        self.assertEqual(changes, [("ref_no", "A0001-A0120", "A0001-A0119"), ("total", "1070.00", "1060.00")])

    def test_receipt_vouchers_pair_with_the_transfers_in_order(self):
        payload = {"direction": "sales", "doctype": "HS", "docdate_be": "690513", "ref_no": "A1-9", "lines": [],
                   "pos": {"transfers": [{"acc": POS_QR, "amount": "5"}]}}
        raw_notes = {"meta": {"notes": {"pos_vouchers": ["JV690513-004"]}}}  # 没经净化的回执也认
        self.assertEqual(pushed_rules.project("R", "H", "HS1", payload, raw_notes)["vouchers"],
                         [{"voucher": "JV690513-004", "acc": POS_QR, "amount": "5.00"}])
        # 张数对不上：只当推送过的，不配科目金额（不比）
        two = {"meta": {"pos_vouchers": ["JV1", "JV2"]}}
        self.assertEqual(pushed_rules.project("R", "H", "HS1", payload, two)["vouchers"],
                         [{"voucher": "JV1", "acc": "", "amount": ""}, {"voucher": "JV2", "acc": "", "amount": ""}])
        self.assertEqual(pushed_rules.project("R", "H", "HS1", payload, {})["vouchers"], [])


# ── 服务（Frappe 与各域服务用替身） ────────────────────────────────────────


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class Row(dict):
    __getattr__ = dict.get

    def __setattr__(self, key, value):
        self[key] = value

    def update(self, values=None, **more):
        dict.update(self, values or {}, **more)


class ServiceHarness:
    def __init__(self, folder):
        self.rows, self.after, self.requests = {}, [], {}
        self.user = "a@example.com"
        self.calls = []
        self.waited, self.waited_for, self.targets = [], [], {}
        self.access_locks = []  # (连接, 授权检查要不要当前读加锁)：只读的可见性检查传 False（10-15 的 1020）
        self.presence = {}
        self.pushed = []
        self.broken = False
        self.denied = set()  # (用户, 连接)：这人不能用这条连接
        self.intake = True
        frappe = types.ModuleType("frappe")

        class ValidationError(Exception):
            pass

        class PermissionError(Exception):
            pass

        class DoesNotExistError(Exception):
            pass

        frappe.ValidationError, frappe.PermissionError, frappe.DoesNotExistError = (
            ValidationError, PermissionError, DoesNotExistError)
        frappe._ = lambda text: text
        frappe.session = types.SimpleNamespace(user=self.user)
        frappe.clear_messages = lambda: None
        frappe.log_error = lambda title=None, message=None: self.calls.append(("log_error", title))
        frappe.get_traceback = lambda: "Traceback"
        # 回读处理完叫的钩子（第 3 期 `cowork_readback_ready`）：默认没有登记
        self.hooks, self.attrs = {}, {}
        frappe.get_hooks = lambda name: list(self.hooks.get(name, []))
        frappe.get_attr = lambda path: self.attrs[path]

        def throw(message, exc=None):
            raise (exc or ValidationError)(message)

        frappe.throw = throw
        frappe.get_site_path = lambda *parts: str(pathlib.Path(folder, *parts))
        frappe.new_doc = lambda doctype: Row(name=None, _new=True)
        frappe.get_doc = lambda doctype, name, for_update=False: (self.rows[name] if doctype.endswith("Readback")
                                                                  else Row(name=name))
        frappe.db = types.SimpleNamespace(
            sql=self.sql, exists=lambda doctype, name: name in self.rows,
            delete=lambda doctype, filters: self.rows.pop(filters["name"], None),
            after_commit=types.SimpleNamespace(add=self.after.append),
            savepoint=lambda name: self.calls.append(("savepoint", name)),
            rollback=lambda save_point=None: self.calls.append(("rollback", save_point)))
        utils = types.ModuleType("frappe.utils")
        utils.get_datetime = lambda value: value
        sys.modules["frappe"], sys.modules["frappe.utils"] = frappe, utils
        # 共用显示名换成原样回账号的替身：这里测回读，不测人名
        names = types.ModuleType("pearnly_core.account.names")
        names.display_name = lambda user: str(user or "")
        names.display_names = lambda users: {str(user): str(user) for user in users or () if user}
        sys.modules["pearnly_core.account.names"] = names
        if "pearnly_core.account" in sys.modules:
            sys.modules["pearnly_core.account"].names = names
        self.frappe = frappe
        stubs = {
            "pearnly_cowork.access.scope": dict(require=self.require, allowed=lambda feature: self.intake),
            "pearnly_cowork.companion.devices": dict(newest_version=lambda connection: "1.5.0"),
            "pearnly_cowork.companion.request_service": dict(
                create=self.create, find=self.find, status=self.request_status, result=self.result,
                drop=lambda name: self.calls.append(("drop", name)) or self.requests.pop(name, None),
                waiting=lambda connection, kind, known="", account_key=None, user=None: self.calls.append(
                    ("waiting", kind)) or self.waited.append(account_key) or self.waited_for.append(user)
                or dict(self.presence)),
            "pearnly_cowork.connections.access": dict(require_connection=self.require_connection),
            "pearnly_cowork.connections.service": dict(
                targets=lambda name: {"account_sets": [{"source_id": "S:\\EXP69\\T9SINCER", "label": "T9 SINCERE",
                                                        "attributes": {"path": "S:\\EXP69\\T9SINCER",
                                                                       "root": "S:\\EXP69"}}]},
                adapter_of=lambda name: "mrerp" if name == "M1" else "express"),
            "pearnly_cowork.push.application.service": dict(pushed_express=self.pushed_express),
            "pearnly_cowork.readback.workbooks": dict(
                general_ledger=self.general_ledger,
                vat_report=lambda side, company, period, rows: json.dumps(["VAT", side, len(rows)]).encode(),
                changes=lambda found, labels: json.dumps(["CH", found["counts"], labels["sheet_changes"]]).encode()),
        }
        for name in ("pearnly_cowork.access", "pearnly_cowork.companion", "pearnly_cowork.connections",
                     "pearnly_cowork.push", "pearnly_cowork.push.application"):
            sys.modules[name] = types.ModuleType(name)
        for name, attrs in stubs.items():
            module = types.ModuleType(name)
            module.__dict__.update(attrs)
            sys.modules[name] = module
            parent, _, child = name.rpartition(".")
            if parent in sys.modules:
                setattr(sys.modules[parent], child, module)
        for name in ("access", "storage", "service"):
            sys.modules.pop("pearnly_cowork.readback." + name, None)
        access = _load("pearnly_cowork.readback.access", APP / "readback/access.py")
        access.write = self.write
        access.read = lambda name, for_update=False: self.rows[name]
        self.storage = _load("pearnly_cowork.readback.storage", APP / "readback/storage.py")
        self.service = _load("pearnly_cowork.readback.service", APP / "readback/service.py")

    # 权限替身
    def require(self, feature):
        self.calls.append(("scope", feature))
        if not self.intake:
            raise self.frappe.PermissionError("Not Permitted")

    def require_connection(self, doc, lock=True):
        self.calls.append(("connection", doc.name))
        self.access_locks.append((doc.name, lock))
        if (self.frappe.session.user, doc.name) in self.denied:
            raise self.frappe.PermissionError("connection")

    # Frappe 替身
    def write(self, row):
        if row.get("_new"):
            row.pop("_new")
            row.name = row.readback_id
        self.rows[row.name] = row
        return row

    def sql(self, query, values=(), as_dict=False):
        query = " ".join(query.split())
        if "connection = %s AND account_set_key = %s AND period = %s AND status = 'ready'" in query:
            connection, key, period = values
            found = sorted((row for row in self.rows.values() if (row.connection, row.account_set_key, row.period,
                                                                  row.status) == (connection, key, period, "ready")),
                           key=lambda row: (row.ready_at, row.name), reverse=True)
            return [(found[0].name,)] if found else []
        if "WHERE period = %s AND status = 'ready' AND connection IN" in query:  # 档位证据（第 3 期 `month_changes`）
            period, *linked = values
            found = sorted((row for row in self.rows.values() if row.period == period and row.connection in linked
                            and row.status == "ready"), key=lambda row: (row.ready_at, row.name), reverse=True)
            return [Row({key: row.get(key) for key in ("name", "connection", "account_set_key", "summary_json",
                                                       "changes_json", "requested_at", "ready_at")}) for row in found]
        if "WHERE period = %s AND connection IN" in query:
            period, *linked = values
            found = sorted((row for row in self.rows.values() if row.period == period and row.connection in linked),
                           key=lambda row: (row.requested_at, row.name), reverse=True)
            return [Row({key: row.get(key) for key in ("name", "actor", "connection", "account_set_key", "status",
                                                       "summary_json", "requested_at", "ready_at")}) for row in found]
        if "lookup = %s AND actor = %s AND status IN" in query:
            lookup, actor, *statuses = values
            found = sorted((row for row in self.rows.values() if row.lookup == lookup and row.actor == actor
                            and row.status in statuses), key=lambda row: row.requested_at, reverse=True)
            return [(found[0].name,)] if found else []
        if "request = %s AND status = 'reading' AND name != %s" in query:
            lookup, actor, request, name = values
            return [(row.name,) for row in self.rows.values() if row.lookup == lookup and row.actor == actor
                    and row.request == request and row.status == "reading" and row.name != name][:1]
        if "lookup = %s AND actor = %s AND request = %s AND status = 'reading'" in query:
            lookup, actor, request = values
            found = sorted((row for row in self.rows.values() if row.lookup == lookup and row.actor == actor
                            and row.request == request and row.status == "reading"),
                           key=lambda row: row.requested_at, reverse=True)
            return [(found[0].name,)] if found else []
        if "lookup = %s AND actor = %s AND name != %s AND requested_at <= %s" in query:
            lookup, actor, name, at = values
            return [(row.name,) for row in list(self.rows.values())
                    if row.lookup == lookup and row.actor == actor and row.name != name and row.requested_at <= at]
        raise AssertionError(query)

    def commit(self):
        for callback in self.after:
            callback()
        self.after.clear()

    # 按需请求替身
    def create(self, kind, connection, params, key, account_key=""):
        name = hashlib.sha256(key.encode()).hexdigest()[:32]
        self.targets[name] = account_key
        self.requests[name] = {"request": name, "kind": kind, "status": "requested", "code": "", "params": params}
        self.calls.append(("create", kind, connection, params, key))
        return dict(self.requests[name])

    def find(self, kind, connection, key):
        """同一请求号还在等、在做或做完没取走的那一件（真实的还核发起人与连接，这里只有一个人、一条连接）。"""
        self.calls.append(("find", kind, connection, key))
        current = self.requests.get(hashlib.sha256(key.encode()).hexdigest()[:32])
        return dict(current) if current and current["status"] in ("requested", "leased", "done") else None

    def request_status(self, name):
        if name not in self.requests:
            raise self.frappe.DoesNotExistError("companion.on_demand_missing")
        return dict(self.requests[name])

    def result(self, name):
        return self.requests[name]["content"], {}

    def finish(self, name, data):
        self.requests[name].update(status="done", content=gzip.compress(json.dumps(data).encode()))

    def pushed_express(self, connection, key, first, last, docnums=None):
        self.calls.append(("pushed", connection, key, first, last, docnums))
        return [item for item in self.pushed if item["docnum"] in (docnums or ())
                or first.isoformat() <= item["date"] <= last.isoformat()]

    def general_ledger(self, company, period, accounts, printed):
        if self.broken:  # 出表时的意外（例如说明里有 Excel 不收的控制字符）
            raise ValueError("cannot write this cell")
        return json.dumps(["GL", period, [a["code"] for a in accounts], printed.isoformat()]).encode()


class Service(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.h = ServiceHarness(self.folder.name)
        self.service = self.h.service
        self.h.pushed = [pushed_item()]

    def tearDown(self):
        for name in [n for n in sys.modules if n.split(".")[0] in ("pearnly_cowork", "frappe")]:
            del sys.modules[name]
        sys.modules["pearnly_cowork.readback.contracts"] = contracts
        sys.modules["pearnly_cowork.readback.diff"] = diff

    def _start(self, **kwargs):
        made = self.service.request("EXP1", "s:/exp69/t9sincer/", "2026-05", kwargs.get("accounts"))
        return made, self.h.rows[made["readback"]]

    def test_a_request_names_the_pushed_documents_and_waits_for_the_computer(self):
        made, row = self._start(accounts=["11-01"])
        self.assertEqual((made["status"], made["account_set"], made["period"]), ("reading", "T9 SINCERE", "2026-05"))
        create = next(call for call in self.h.calls if call[0] == "create")
        self.assertEqual(create[1:4], ("express_read", "EXP1", {
            "account_set": "S:\\EXP69\\T9SINCER", "account_root": "S:\\EXP69", "period": "2026-05",
            "docnums": ["IV690503-001"]}))
        # 请求号由人、连接、账套、月与科目定（不随这份回读的编号变），先 find 再问电脑在不在，最后才建
        self.assertRegex(create[4], r"^readback:[0-9a-f]{48}$")
        self.assertEqual([call[0] for call in self.h.calls if call[0] in ("find", "waiting", "create")],
                         ["find", "waiting", "create"])
        self.assertEqual((row.account_set_key, json.loads(row.params_json)),
                         ("s:\\exp69\\t9sincer", {"accounts": ["11-01"], "folder": "T9SINCER"}))
        # 多台电脑（ADR-021 第 4 批）：不定向，带这份账套的规范键；问的是够得到它的电脑在不在
        self.assertEqual(list(self.h.targets.values()), ["s:\\exp69\\t9sincer"])
        # 用户 10-16（ADR-021 第 54 条）：回读只由发起人自己的电脑做，问的是他自己的电脑
        self.assertEqual(self.h.waited_for, [self.h.frappe.session.user])
        self.assertEqual(self.h.waited, ["s:\\exp69\\t9sincer"])
        # 还在读时再请求同一份：回同一份，不另建；总账要的科目不同才另读一份
        again = self.service.request("EXP1", "S:\\EXP69\\T9SINCER", "2026-05", ["11-01"])
        self.assertEqual(again["readback"], made["readback"])
        self.assertEqual(len([call for call in self.h.calls if call[0] == "create"]), 1)
        whole = self.service.request("EXP1", "S:\\EXP69\\T9SINCER", "2026-05")
        self.assertNotEqual(whole["readback"], made["readback"])
        # 先发起的那份后读完：不删后发起、还在读的那份
        self.h.finish(row.request, raw())
        self.assertEqual(self.service.status(made["readback"])["status"], "ready")
        self.assertEqual(set(self.h.rows), {made["readback"], whole["readback"]})

    def test_latest_finds_this_months_readback_without_asking_the_computer_to_read(self):
        """对账引导「从 Express 读回」一侧（11-16）：有本人在读的先推进它，读完了就是它；没有回 None，不建请求。"""
        self.assertIsNone(self.service.latest("EXP1", "S:\\EXP69\\T9SINCER", "2026-05"))
        self.assertNotIn("create", [call[0] for call in self.h.calls])
        made, row = self._start()
        self.assertEqual(self.service.latest("EXP1", "s:/exp69/t9sincer/", "2026-05")["readback"], made["readback"])
        self.h.finish(row.request, raw())
        found = self.service.latest("EXP1", "S:\\EXP69\\T9SINCER", "2026-05")
        self.assertEqual((found["readback"], found["status"]), (made["readback"], "ready"))
        self.assertIsNone(self.service.latest("EXP1", "S:\\EXP69\\T9SINCER", "2026-04"))
        self.assertEqual(len([call for call in self.h.calls if call[0] == "create"]), 1)

    def test_an_open_request_is_found_before_asking_whether_the_computer_is_there(self):
        """电脑正读、传一件长回读时可能好一阵不来领（在线记录过期）：同一份再请求先 find 到那一件接着等，不判离线、不另建。"""
        made, row = self._start()
        self.h.requests[row.request]["status"] = "leased"
        self.h.presence = {"status": "waiting_for_cc", "reason": "offline"}
        del self.h.calls[:]
        self.assertEqual(self.service.request("EXP1", "S:\\EXP69\\T9SINCER", "2026-05")["readback"], made["readback"])
        self.assertNotIn("waiting", [call[0] for call in self.h.calls])
        self.assertNotIn("create", [call[0] for call in self.h.calls])
        # 这份回读的记录不见了（例如那一笔回滚），请求还在做：接上那一件，不让电脑再读一遍
        del self.h.rows[made["readback"]]
        del self.h.calls[:]
        adopted = self.service.request("EXP1", "S:\\EXP69\\T9SINCER", "2026-05")
        self.assertEqual((adopted["status"], self.h.rows[adopted["readback"]].request), ("reading", row.request))
        self.assertEqual([call[0] for call in self.h.calls if call[0] in ("find", "waiting", "create")], ["find"])
        # 做完没取走也一样：再请求就当场处理那一件
        self.h.finish(row.request, raw())
        self.assertEqual(self.service.request("EXP1", "S:\\EXP69\\T9SINCER", "2026-05")["status"], "ready")
        # 那一件取走、删掉之后，同一份再请求才问电脑在不在
        self.h.presence = {}
        del self.h.calls[:]
        again = self.service.request("EXP1", "S:\\EXP69\\T9SINCER", "2026-05")
        self.assertNotEqual(again["readback"], adopted["readback"])
        self.assertEqual([call[0] for call in self.h.calls if call[0] in ("find", "waiting", "create")],
                         ["find", "waiting", "create"])

    def _twin(self, row, seconds):
        """同一请求号同时发了两次：第二次建请求撞上唯一键、拿到第一次建的那一件，另建了一份回读（共用一件请求）。"""
        twin = Row(dict(row))
        name = hashlib.sha256(f"{row.name}:{seconds}".encode()).hexdigest()[:32]
        twin.update(name=name, readback_id=name, requested_at=row.requested_at + timedelta(seconds=seconds))
        self.h.rows[twin.name] = twin
        return twin

    def test_two_readbacks_sharing_one_request_both_finish(self):
        for later in (1, -1):  # 另一份晚发起 / 早发起
            with self.subTest(later=later):
                self.h.rows.clear()
                self.h.requests.clear()
                made, row = self._start()
                twin = self._twin(row, later)
                self.h.finish(row.request, raw())
                self.assertEqual(self.service.status(made["readback"])["status"], "ready")
                # 先读完的一份不删共用的请求，也不把另一份当旧的删掉
                self.assertIn(row.request, self.h.requests)
                self.assertEqual(self.h.rows[twin.name].status, "reading")
                self.assertEqual(self.service.status(twin.name)["status"], "ready")
                self.assertNotIn(row.request, self.h.requests)  # 最后一份了结时删

    def test_a_failed_readback_leaves_the_shared_request_to_the_other(self):
        made, row = self._start()
        twin = self._twin(row, 1)
        self.h.finish(row.request, raw(version=9))
        self.assertEqual(self.service.status(made["readback"])["code"], "cowork.readback.version_unsupported")
        self.assertIn(row.request, self.h.requests)
        self.assertEqual(self.service.status(twin.name)["code"], "cowork.readback.version_unsupported")
        self.assertNotIn(row.request, self.h.requests)
        # 删掉还在读的一份也一样：另一份还在读就留着请求
        again, again_row = self._start()
        other = self._twin(again_row, 2)
        self.service.delete(again["readback"])
        self.assertIn(again_row.request, self.h.requests)
        self.h.finish(again_row.request, raw())
        self.assertEqual(self.service.status(other.name)["status"], "ready")

    def test_pos_day_vouchers_are_named_for_the_computer_to_read(self):
        self.h.pushed = [pushed_item(vouchers=[{"voucher": "JV690503-001", "acc": "11-01-03-06", "amount": "5.00"}])]
        self._start()
        create = next(call for call in self.h.calls if call[0] == "create")
        self.assertEqual(create[3]["docnums"], ["IV690503-001", "JV690503-001"])

    def test_an_offline_or_old_computer_gets_no_request(self):
        self.h.presence = {"status": "waiting_for_cc", "reason": "offline"}
        self.assertEqual(self.service.request("EXP1", "S:\\EXP69\\T9SINCER", "2026-05"),
                         {"status": "waiting_for_cc", "reason": "offline"})
        self.assertEqual(self.h.rows, {})
        for args, code in ((("M1", "S:\\EXP69\\T9SINCER", "2026-05"), "cowork.readback.not_express"),
                           (("EXP1", "S:\\EXP69\\OTHER", "2026-05"), "cowork.readback.account_missing"),
                           (("EXP1", "S:\\EXP69\\T9SINCER", "2026-5"), "cowork.readback.period_invalid")):
            with self.assertRaises(self.h.frappe.ValidationError) as caught:
                self.service.request(*args)
            self.assertEqual(str(caught.exception), code)

    def test_a_finished_read_becomes_four_files_and_only_the_latest_is_kept(self):
        made, row = self._start()
        self.assertEqual(self.service.status(made["readback"])["status"], "reading")
        self.h.finish(row.request, raw())
        ready = self.service.status(made["readback"])
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["files"], ["changes", "general_ledger", "purchase_vat", "sales_vat"])
        self.assertEqual(ready["summary"]["sales_vat"], {"count": 2, "before_vat": "500.00", "vat": "35.00",
                                                          "total": "535.00"})
        self.assertEqual((ready["summary"]["read_at"], ready["summary"]["pushed"]["unchanged"]),
                         ("2026-10-13 12:00", 1))
        name, content = self.service.file(made["readback"], "general_ledger")
        self.assertEqual(name, "T9SINCER-GL-2026-05.xlsx")
        self.assertEqual(json.loads(content)[3], "2026-10-13")  # 打印日期按曼谷时间
        self.assertIn(("drop", row.request), self.h.calls)  # 结果取走即删
        # 推送记录按本月回读到的单据 / 凭证号与本月税务记录的单号再查一遍
        self.assertEqual(self.h.calls[-1 - [c[0] for c in reversed(self.h.calls)].index("pushed")][5],
                         ["IV690503-001", "IV690510-001", "RR690430-004", "RR690520-003"])
        records = self.service.vat_records("EXP1", "S:\\EXP69\\T9SINCER", 2026, 5)
        self.assertEqual((records["ref"], records["read_at"], records["header"]),
                         (made["readback"], "2026-10-13T05:00:00Z",
                          {"company": "บริษัท ซินเซียร์ จำกัด", "tax_id": "0315551000297", "branch": "00000"}))
        self.assertEqual(records["records"][2]["history"], "H-1")
        self.assertIsNone(self.service.vat_records("EXP1", "S:\\EXP69\\T9SINCER", 2026, 6))
        self.assertEqual(self.service.data(made["readback"])["history"], {"IV690503-001": "H-1"})
        # 再读一次同一月：新的一份做完后，旧的连文件删掉
        second, second_row = self._start()
        self.assertNotEqual(second["readback"], made["readback"])
        self.h.finish(second_row.request, raw())
        self.assertEqual(self.service.status(second["readback"])["status"], "ready")
        self.h.commit()
        self.assertEqual(set(self.h.rows), {second["readback"]})
        self.assertFalse(pathlib.Path(self.folder.name, "private", "cowork_readback", made["readback"]).exists())
        self.assertTrue(pathlib.Path(self.folder.name, "private", "cowork_readback", second["readback"]).exists())

    def test_a_busy_account_set_that_went_back_to_the_queue_is_still_reading_and_says_why(self):
        # 用户 12-16：账套被独占时请求已放回排队自己再读（`request_contracts.busy_again`）：回读仍是「读取中」、带原因、不落失败
        made, row = self._start()
        self.h.requests[row.request].update(status="leased", busy=True)
        found = self.service.status(made["readback"])
        self.assertEqual((found["status"], found.get("reason"), found.get("code")), ("reading", "account_busy", None))

    def test_failures_and_bad_data_are_kept_as_reasons(self):
        made, row = self._start()
        self.h.requests[row.request].update(status="failed", code="account_busy")
        self.assertEqual(self.service.status(made["readback"]), {
            "readback": made["readback"], "status": "failed", "period": "2026-05", "account_set": "T9 SINCERE",
            "requested_by": "a@example.com", "requested_by_name": "a@example.com",  # 替身的显示名原样回账号
            "requested_at": row.requested_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "code": "account_busy"})
        second, second_row = self._start()
        self.h.finish(second_row.request, raw(version=9))
        self.assertEqual(self.service.status(second["readback"])["code"], "cowork.readback.version_unsupported")
        third, third_row = self._start()
        del self.h.requests[third_row.request]
        self.assertEqual(self.service.status(third["readback"])["code"], "request_missing")

    def test_a_carried_over_input_vat_record_gets_its_recognition_record(self):
        # RR690430-004：单据日 4 月、税票日 5 月（税期 6 月），推送时按 4 月推的；发起时不点名，处理时按税务记录的单号补查
        self.h.pushed.append(pushed_item(record="CWP-9", history="H-9", docnum="RR690430-004", direction="purchase",
                                         doctype="RR", date="2026-04-30", lines=[]))
        made, row = self._start()
        create = next(call for call in self.h.calls if call[0] == "create")
        self.assertEqual(create[3]["docnums"], ["IV690503-001"])
        self.h.finish(row.request, raw())
        ready = self.service.status(made["readback"])
        self.assertEqual((ready["status"], ready["summary"]["pushed"]["pushed"], ready["changes"]), ("ready", 1, []))
        records = {item["docnum"]: item for item in
                   self.service.vat_records("EXP1", "S:\\EXP69\\T9SINCER", 2026, 5)["records"]}
        self.assertEqual((records["RR690430-004"]["history"], records["IV690503-001"]["history"]), ("H-9", "H-1"))
        self.assertNotIn("history", records["RR690520-003"])

    def test_a_processing_error_fails_the_readback_instead_of_leaving_it_reading(self):
        made, row = self._start()
        self.h.broken = True
        self.h.finish(row.request, raw())
        failed = self.service.status(made["readback"])
        self.assertEqual((failed["status"], failed["code"]), ("failed", "process_failed"))
        self.assertIn(("log_error", "Cowork readback processing failed"), self.h.calls)
        self.assertIn(("drop", row.request), self.h.calls)
        self.assertFalse(pathlib.Path(self.folder.name, "private", "cowork_readback", made["readback"]).exists())
        self.assertEqual(self.service.status(made["readback"])["status"], "failed")  # 不再重算
        # 同一月再请求：另读一份，不用等 7 天
        self.h.broken = False
        again, again_row = self._start()
        self.assertNotEqual(again["readback"], made["readback"])
        self.h.finish(again_row.request, raw(diagnostics={"bad_rows": ["ISVAT"], "missing_tables": "GLBAL"}))
        self.assertEqual(self.service.status(again["readback"])["status"], "ready")

    def test_everyone_who_may_use_the_connection_sees_it_but_only_the_requester_deletes_it(self):
        # 用户 2026-10-15 夜定：能用这条 Express 连接的人都看得到回读结果（谁、何时发起的）；删除仍只给发起人
        made, row = self._start()
        self.h.finish(row.request, raw())
        self.service.status(made["readback"])
        self.h.frappe.session.user = "b@example.com"
        seen = self.service.status(made["readback"])
        self.assertEqual((seen["status"], seen["requested_by"]), ("ready", "a@example.com"))
        self.assertTrue(seen["requested_at"].endswith("Z"))
        self.assertEqual(self.service.file(made["readback"], "changes")[0], "T9SINCER-changes-2026-05.xlsx")
        self.assertEqual(self.service.vat_records("EXP1", "S:\\EXP69\\T9SINCER", 2026, 5)["ref"], made["readback"])
        with self.assertRaises(self.h.frappe.DoesNotExistError):
            self.service.delete(made["readback"])
        # 没有这条连接使用权的人：当作不存在
        self.h.denied.add(("b@example.com", "EXP1"))
        for call in (self.service.status, lambda name: self.service.file(name, "changes"), self.service.data):
            with self.assertRaises(self.h.frappe.DoesNotExistError):
                call(made["readback"])
        with self.assertRaises(self.h.frappe.PermissionError):
            self.service.vat_records("EXP1", "S:\\EXP69\\T9SINCER", 2026, 5)
        self.h.frappe.session.user = "a@example.com"
        self.assertEqual(self.service.delete(made["readback"]), {"readback": made["readback"], "deleted": True})
        self.h.commit()
        self.assertEqual(self.h.rows, {})
        self.assertFalse(pathlib.Path(self.folder.name, "private", "cowork_readback", made["readback"]).exists())
        with self.assertRaises(self.h.frappe.DoesNotExistError):
            self.service.status("x" * 32)

    def test_someone_elses_readback_still_reading_is_shown_not_driven(self):
        # 按需请求只认发起人：别人查询还在读的那份只回现状，不替发起人收结果
        made, row = self._start()
        self.h.finish(row.request, raw())
        self.h.frappe.session.user = "b@example.com"
        del self.h.access_locks[:]
        self.assertEqual(self.service.status(made["readback"])["status"], "reading")
        self.assertEqual(row.status, "reading")
        self.assertEqual(self.h.access_locks, [("EXP1", False)])  # 可见性检查读快照、不加锁（10-15 的 1020）
        self.h.frappe.session.user = "a@example.com"
        self.assertEqual(self.service.status(made["readback"])["status"], "ready")

    def test_month_status_gives_each_usable_account_set_its_newest_readback(self):
        made, row = self._start()
        self.h.finish(row.request, raw())
        self.service.status(made["readback"])
        later, later_row = self._start()  # 发起人又读了一次，还在读：仍给完成的那份，另标 newer
        later_row.requested_at = row.requested_at + timedelta(minutes=5)
        sets = [{"connection": "EXP1", "key": "s:/exp69/t9sincer/", "label": "T9 SINCERE"},
                {"connection": "EXP1", "key": "S:\\EXP69\\OTHER", "label": "Other"},
                {"connection": "EXP2", "key": "S:\\EXP69\\T9SINCER", "label": "Hidden"}]
        self.h.frappe.session.user = "b@example.com"
        self.h.denied.add(("b@example.com", "EXP2"))
        found = self.service.month_status(sets, "2026-05")
        self.assertEqual([item["label"] for item in found], ["T9 SINCERE", "Other"])  # 用不了的连接不列
        first = found[0]
        self.assertEqual((first["status"], first["readback"], first["requested_by"], first["newer"]),
                         ("ready", made["readback"], "a@example.com", "reading"))
        self.assertEqual(set(first["counts"]), {"pushed", "unchanged", "changed", "deleted", "missing", "voided",
                                                "direct"})
        self.assertTrue(first["ready_at"].endswith("Z"))
        self.assertEqual((found[1]["status"], found[1]["readback"], found[1]["counts"]), ("none", None, None))
        self.assertEqual({lock for _connection, lock in self.h.access_locks[-2:]}, {False})  # 可见性检查不加锁读
        self.h.intake = False
        self.assertIsNone(self.service.month_status(sets, "2026-05"))

    def test_a_finished_read_tells_the_automation_hook_and_a_failing_hook_does_not_block_it(self):
        """数字会计员第 3 期第 8 条：回读处理完（写路径上）叫 ``cowork_readback_ready``，按这期统计升降公司档位；入口出错只回滚
        它自己那一点、记日志，这份回读照样 ready。"""
        seen = []
        self.h.hooks["cowork_readback_ready"] = ["good.ready", "bad.ready"]
        self.h.attrs["good.ready"] = lambda *args: seen.append(args)

        def broken(*args):
            raise RuntimeError("boom")

        self.h.attrs["bad.ready"] = broken
        made, row = self._start()
        self.h.finish(row.request, raw())
        self.assertEqual(self.service.status(made["readback"])["status"], "ready")
        self.assertEqual(seen, [("EXP1", row.account_set_key, "2026-05", made["readback"])])
        self.assertIn(("rollback", "cowork_readback_ready"), self.h.calls)
        self.assertIn(("log_error", "Cowork readback ready hook failed"), self.h.calls)

    def test_every_difference_row_is_kept(self):
        # 限制整改 M28（12-22）：原来只存前 200 行，后面的变化看不到，自动推送档位的证据也不全
        made, row = self._start()
        rows = [{"record": f"CWP-{n}", "change": "deleted"} for n in range(350)]
        with mock.patch.object(self.service.diff, "compare", return_value={"changes": rows, "direct": rows, "counts": {}}):
            self.h.finish(row.request, raw())
            state = self.service.status(made["readback"])
        self.assertEqual((len(state["changes"]), len(state["direct"])), (350, 350))

    def test_month_changes_give_the_changed_pushes_of_the_newest_finished_readback(self):
        """第 3 期第 7 条的证据（钩子 ``cowork_company_month_changes``）：完成时间最晚那份回读里每条推送记录的变化；差异表存下的
        单比摘要里的变化张数少就标 ``truncated``；没有完成的回读的账套不列。"""
        made, row = self._start()
        self.h.finish(row.request, raw())
        self.service.status(made["readback"])
        row.changes_json = json.dumps({"changes": [
            {"record": "CWP-1", "change": "changed", "field": "party"}, {"record": "CWP-1", "change": "changed",
                                                                        "field": "total"},
            {"record": "CWP-2", "change": "deleted"}, {"record": "", "change": "changed"}], "direct": []})
        row.summary_json = json.dumps({"pushed": {"pushed": 5, "changed": 1, "deleted": 1}})
        sets = [{"connection": "EXP1", "key": "s:/exp69/t9sincer/"}, {"connection": "EXP1", "key": "S:\\EXP69\\X"}]
        found = self.service.month_changes(sets, "2026-05")
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["readback"], found[0]["changes"], found[0]["truncated"]),
                         (made["readback"], {"CWP-1": "changed", "CWP-2": "deleted"}, False))
        self.assertEqual(found[0]["requested_at"], row.requested_at)
        # 改了科目 / 现 / 赊 / 对方档里的哪几类（R2 的回读改动比例，10-18）：字段换算，只改金额的不算；被删的三类都算
        self.assertEqual(found[0]["kinds"], {"CWP-1": ["party"], "CWP-2": ["account", "payment", "party"]})
        row.summary_json = json.dumps({"pushed": {"pushed": 500, "changed": 300}})
        self.assertTrue(self.service.month_changes(sets, "2026-05")[0]["truncated"])
        self.assertEqual(self.service.month_changes(sets, "bad"), [])

    def test_changed_kinds_map_difference_fields_to_the_three_automation_kinds(self):
        """`diff.changed_kinds`（R2，10-18）：分录 = 科目、单别 = 现 / 赊、对方 = 对方档；日期、单号、金额、税务记录不算这三类；
        被删 / 作废 / 找不到的整张三类都算；没有推送记录号、认不出的变化不列。"""
        found = diff.changed_kinds([
            {"record": "R1", "change": "changed", "field": "entries"}, {"record": "R1", "change": "changed", "field": "kind"},
            {"record": "R1", "change": "changed", "field": "entries"}, {"record": "R2", "change": "changed", "field": "date"},
            {"record": "R3", "change": "voided", "field": ""}, {"record": "R4", "change": "missing"},
            {"record": "", "change": "deleted"}, {"record": "R5", "change": "odd", "field": "party"}])
        self.assertEqual(found, {"R1": ["account", "payment"], "R2": [], "R3": ["account", "payment", "party"],
                                 "R4": ["account", "payment", "party"]})
        self.assertEqual(diff.FIELD_KINDS, {"entries": "account", "kind": "payment", "party": "party"})
        self.assertTrue(set(diff.FIELD_KINDS) <= set(diff.FIELDS))

    def test_month_status_takes_the_readback_that_finished_last(self):
        # A 早发起、晚完成；B 晚发起、早完成：税务草稿取的是完成时间最晚的 A，台账认的也得是 A（否则误报草稿过期）
        first, first_row = self._start()  # a 发起
        self.h.frappe.session.user = "b@example.com"
        second, second_row = self._start()  # b 晚 5 分钟发起，先完成
        second_row.requested_at = first_row.requested_at + timedelta(minutes=5)
        self.h.finish(second_row.request, raw())
        self.service.status(second["readback"])
        self.h.frappe.session.user = "a@example.com"
        self.h.finish(first_row.request, raw())
        self.service.status(first["readback"])
        first_row.ready_at = second_row.ready_at + timedelta(minutes=25)
        sets = [{"connection": "EXP1", "key": "S:\\EXP69\\T9SINCER", "label": "T9"}]
        found = self.service.month_status(sets, "2026-05")[0]
        self.assertEqual((found["readback"], found["newer"]), (first["readback"], None))
        self.assertEqual(self.service.vat_records("EXP1", "S:\\EXP69\\T9SINCER", 2026, 5)["ref"], first["readback"])

def push_service(rows):
    """按真实导入加载推送服务（依赖换成替身），``frappe.db.sql`` 记下每条查询、从 rows 里按条件取。"""
    queries = []

    def sql(query, values=(), as_dict=False):
        query = " ".join(query.split())
        queries.append((query, values))
        assert "connection=%s AND account_key=%s AND status='success'" in query, query
        if "creation >= %s" in query:
            _connection, _key, since, limit, offset = values
            return [row for row in rows if row.creation >= since][offset:offset + limit]
        if "external_docnum IN" in query:
            _connection, _key, *numbers = values
            return [row for row in rows if row.external_docnum.upper() in numbers]
        raise AssertionError(query)

    frappe = types.ModuleType("frappe")
    frappe._ = lambda text, *args, **kwargs: text
    frappe.db = types.SimpleNamespace(sql=sql)
    frappe.get_doc = lambda doctype, name, **kwargs: types.SimpleNamespace(doctype=doctype, name=name)
    modules = {"frappe": frappe, "pearnly_cowork": types.ModuleType("pearnly_cowork")}
    for name in ("access", "connections", "targets", "contracts", "contracts.history", "contracts.push", "history",
                 "push", "push.application", "push.application.provenance", "push.automation", "push.express", "push.express.common",
                 "push.express.prepare", "push.express.preflight", "push.express.history", "push.mrerp",
                 "push.native", "push.receipts", "targets.choice", "targets.contracts", "targets.freeze",
                 "targets.selection"):
        modules[moved("pearnly_cowork." + name)] = mock.MagicMock()
    modules["pearnly_cowork.push.express"].pushed = pushed_rules
    modules["pearnly_cowork.push.express.pushed"] = pushed_rules
    modules["pearnly_core.express_rules.targets.identity"] = _load("targets_identity_for_readback", Path(__file__).resolve().parents[1] / "apps/pearnly_core/pearnly_core/express_rules/targets/identity.py")
    with mock.patch.dict(sys.modules, modules):
        service = _load("push_service_for_readback", APP / "push/application/service.py")
    return service, queries


def push_row(name, created, docnum, docdate_be, total="100.00", history="H"):
    payload = {"direction": "purchase", "doctype": "RR", "docdate_be": docdate_be, "ref_no": "A",
               "supplier": {"code": "S1"}, "total_amount": total, "lines": []}
    return Row(name=name, creation=created, history=history, external_docnum=docnum,
               payload_json=json.dumps(payload), response_json="{}")


class PushedExpress(unittest.TestCase):
    """推送记录不整表扫：按期间的只取月初前 92 天以后建立的，按单号的直接按单号查；同一单号取最后一次。"""

    def test_window_by_creation_and_named_numbers_by_number(self):
        rows = [push_row("P1", datetime(2026, 5, 20), "RR690512-001", "690512", "100.00", "H-1"),
                push_row("P2", datetime(2026, 6, 2), "RR690512-001", "690512", "120.00", "H-2"),  # 再推一次
                push_row("P3", datetime(2026, 5, 3), "RR690601-001", "690601"),  # 单据日不在本月
                push_row("P4", datetime(2025, 11, 2), "RR681102-001", "681102", history="H-4"),  # 早就推的、被点名
                push_row("P5", datetime(2025, 12, 1), "RR690515-009", "690515")]  # 月初前 92 天以前建的
        service, queries = push_service(rows)
        found = service.pushed_express("EXP1", "S:\\EXP69\\T9", date(2026, 5, 1), date(2026, 5, 31),
                                       ["rr681102-001", "", None])
        self.assertEqual([(item["docnum"], item["total"], item["history"]) for item in found],
                         [("RR681102-001", "100.00", "H-4"), ("RR690512-001", "120.00", "H-2")])
        window = [values for query, values in queries if "creation >= %s" in query]
        self.assertEqual(window[0][2], datetime(2026, 5, 1) - timedelta(days=92))
        named = [values for query, values in queries if "external_docnum IN" in query]
        self.assertEqual(named, [("EXP1", "s:\\exp69\\t9", "RR681102-001")])

    def test_many_named_numbers_are_asked_in_chunks_and_no_key_asks_nothing(self):
        service, queries = push_service([])
        service.pushed_express("EXP1", "S:\\EXP69\\T9", None, None, [f"RR{n:06d}" for n in range(501)])
        self.assertEqual([len(values) - 2 for query, values in queries], [500, 1])
        self.assertFalse(any("creation >= %s" in query for query, _values in queries))
        queries.clear()
        self.assertEqual(service.pushed_express("EXP1", "", date(2026, 5, 1), date(2026, 5, 31), ["X"]), [])
        self.assertEqual(queries, [])


if __name__ == "__main__":
    unittest.main()
