# -*- coding: utf-8 -*-
"""直写与代录对同一行落同一个物料码（12-10 用户定「已定科目为准」，评估 ~/pearnly-devtools/评估-直写代录同行判定共用-1210.md）。

同一本账套复制两份，同一份载荷一份走直写的落码（``dbf_detail.resolve_line``），一份走代录开工前建档（``express_operator.masters``），
两边得出的码必须相同：
- A 科目已定（``direct_account``）、账套里有同名但挂在别的科目上的服务品 → 两边都是编码 = 科目码的物料（12-05 69EXP\\TEST 实例：
  代录 PN00030、直写 51-03-01-00）；
- A2 编码 = 科目码的物料已在 → 两边都用它、都不建；
- B 科目没定（``non_stock_item``）、有同名服务品 → 两边都用同名品；
- D 科目码同时是库存品的编码 → 两边都整单交人（``ACCOUNT_CODE_IS_STOCK_ITEM``）。"""
from __future__ import annotations

import datetime as _dt
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import dbf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _synth_account  # noqa: E402

from companion import cdx_reindex  # noqa: E402
from companion import dbf_detail  # noqa: E402
from companion import dbf_schema as S  # noqa: E402
from companion import product_master  # noqa: E402
from companion.express_operator import masters  # noqa: E402

EXPENSE_ACC = "51-03-01-00"
OTHER_ACC = "52-08-00-00"
NAME = "ค่าซ่อมแซม"
DOCDAT = _dt.date(2026, 1, 15)


def _payload(mode, account=EXPENSE_ACC):
    item = {"name": NAME, "qty": "1", "unit_price": "100", "amount": "100.00", "unit": "ครั้ง", "item_mode": mode}
    if account:
        item["account"] = account
    return {
        "doctype": "RR", "account_set": "DATAT", "docdate_be": "690115", "vat_period_be": "690101",
        "ref_no": "INV-1", "supplier": {"code": "", "name": "บริษัท ทดสอบ จำกัด", "tax_id": "0105555000011",
                                        "prename": "บริษัท", "supplier_new": True},
        "vat_rate": 7.0, "base_amount": "100.00", "vat_amount": "7.00", "total_amount": "107.00",
        "lines": [{"acc": EXPENSE_ACC, "side": "D", "amount": "100.00", "desc": "ซื้อ"},
                  {"acc": "11-05-04-01", "side": "D", "amount": "7.00", "desc": "ภาษีซื้อ"},
                  {"acc": "21-02-01-00", "side": "C", "amount": "107.00", "desc": "เจ้าหนี้"}],
        "items": [item], "items_status": "ok", "items_account": OTHER_ACC,
        "srv_vattyp": "1", "entry_mode": "operator", "operator": {"batch": {"id": "b1", "index": 1, "total": 1}},
    }


def _append(acct, table, row):
    t = dbf.Table(str(acct / f"{table}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append(row)
    finally:
        t.close()


class LineCodeParityTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cdx_reindex, "runner_available", lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.direct = _synth_account.build(self.tmp / "direct" / "test")
        self.operator = _synth_account.build(self.tmp / "operator" / "test")

    def _seed(self, table, row):
        for acct in (self.direct, self.operator):
            _append(acct, table, row)

    def _same_name_service_item_on_another_account(self):
        # 会计以前建的同名服务品，挂在别的科目上（ISACC SV01 → OTHER_ACC）
        self._seed("ISACC", {"ACCTYP": "S", "ACCCOD": "SV01", "METHOD": "A", "ACCNUM01": OTHER_ACC, "ACCNUM02": OTHER_ACC})
        self._seed("STMAS", {"STKCOD": "PN00030", "STKDES": NAME, "STKTYP": "3", "ACCCOD": "SV01", "PFACTOR": 1.0})

    def _codes(self, mode, account=EXPENSE_ACC):
        """同一份载荷两条路各落一次码：(直写的码, 代录的码, 代录的 Prepared)。"""
        payload = _payload(mode, account)
        item = payload["items"][0]
        line_account = str(item.get("account") or payload["items_account"])
        direct, _mode, _reason, _created = dbf_detail.resolve_line(
            self.direct, item["item_mode"], item["name"], line_account, item["unit"], DOCDAT, S.PEARNLY_USERID)
        ready = masters.prepare(payload, SimpleNamespace(account_dir=str(self.operator), account_set="DATAT",
                                                         account_company=""))
        self.assertTrue(ready.ok, ready.error)
        return direct, ready.payload["items"][0].get("code"), ready

    def test_a_decided_account_wins_over_a_same_name_item_on_both_paths(self):
        self._same_name_service_item_on_another_account()
        direct, operator, _ready = self._codes("direct_account")
        self.assertEqual((direct, operator), (EXPENSE_ACC, EXPENSE_ACC))
        for acct in (self.direct, self.operator):
            self.assertEqual(product_master.account_item_type(acct, EXPENSE_ACC), "3")

    def test_an_existing_account_item_is_used_by_both_without_creating(self):
        self._seed("STMAS", {"STKCOD": EXPENSE_ACC, "STKDES": "ค่าซ่อม", "STKTYP": "5", "PFACTOR": 1.0})
        direct, operator, ready = self._codes("direct_account")
        self.assertEqual((direct, operator), (EXPENSE_ACC, EXPENSE_ACC))
        self.assertNotIn("item", [c["kind"] for c in ready.created])

    def test_an_undecided_account_follows_the_same_name_item_on_both_paths(self):
        self._same_name_service_item_on_another_account()
        direct, operator, _ready = self._codes("non_stock_item", account="")
        self.assertEqual((direct, operator), ("PN00030", "PN00030"))

    def test_an_undecided_line_carrying_the_same_name_item_account_lands_on_that_item_on_both_paths(self):
        # 没定科目：服务端按同名物料挂的科目写到行上、行仍是非库存行（`choices.catalog_line_accounts`，12-10）→ 两边都落那件物料
        self._same_name_service_item_on_another_account()
        direct, operator, _ready = self._codes("non_stock_item", account=OTHER_ACC)
        self.assertEqual((direct, operator), ("PN00030", "PN00030"))

    def test_an_account_code_that_is_a_stock_item_goes_to_a_person_on_both_paths(self):
        self._seed("STMAS", {"STKCOD": EXPENSE_ACC, "STKDES": "สินค้า", "STKTYP": "0", "PFACTOR": 1.0})
        with self.assertRaises(product_master.AccountItemIsStock):
            dbf_detail.resolve_line(self.direct, "direct_account", NAME, EXPENSE_ACC, "ครั้ง", DOCDAT, S.PEARNLY_USERID)
        ready = masters.prepare(_payload("direct_account"), SimpleNamespace(
            account_dir=str(self.operator), account_set="DATAT", account_company=""))
        self.assertEqual((ready.ok, ready.error_code, ready.outcome),
                         (False, product_master.ERR_ACCOUNT_ITEM_STOCK, "needs_review"))


class LineCodeParityPerItemVatTest(LineCodeParityTest):
    """开了「按商品记增值税」的账套（Express 照物料主档的税码记这一行的税）：物料税码要对得上，两条路同一个取法（``line_exempt``）。"""

    def setUp(self):
        super().setUp()
        for acct in (self.direct, self.operator):
            t = dbf.Table(str(acct / "ISINFO.DBF"), "VAT_INITEM C(1)", codepage=S.CODEPAGE)
            t.open(dbf.READ_WRITE)
            try:
                t.append({"VAT_INITEM": "Y"})
            finally:
                t.close()

    def _codes(self, mode, account=EXPENSE_ACC, exempt=False):
        payload = _payload(mode, account)
        item = payload["items"][0]
        if exempt:
            item["vat_exempt"] = True
        line_account = str(item.get("account") or payload["items_account"])
        direct = dbf_detail.resolve_line(
            self.direct, item["item_mode"], item["name"], line_account, item["unit"], DOCDAT, S.PEARNLY_USERID,
            exempt=product_master.line_exempt(item, True))[0]
        ready = masters.prepare(payload, SimpleNamespace(account_dir=str(self.operator), account_set="DATAT",
                                                         account_company=""))
        self.assertTrue(ready.ok, ready.error)
        return direct, ready.payload["items"][0].get("code"), ready

    def test_an_exempt_line_whose_account_item_is_not_exempt_takes_the_same_exempt_item_on_both_paths(self):
        direct, operator, _ready = self._codes("direct_account", exempt=True)
        self.assertEqual(direct, operator)
        self.assertNotEqual(direct, EXPENSE_ACC)
        for acct in (self.direct, self.operator):
            self.assertEqual(product_master.find_item_code(acct, NAME, exempt=True), direct)

    def test_an_exempt_line_whose_account_item_is_exempt_uses_it_on_both_paths(self):
        self._seed("STMAS", {"STKCOD": EXPENSE_ACC, "STKDES": "ค่าซ่อม", "STKTYP": "5", "VATCOD": "0", "PFACTOR": 1.0})
        direct, operator, _ready = self._codes("direct_account", exempt=True)
        self.assertEqual((direct, operator), (EXPENSE_ACC, EXPENSE_ACC))

    def test_a_taxable_line_takes_the_taxable_one_of_two_same_name_items_on_both_paths(self):
        self._seed("STMAS", {"STKCOD": "PN00031", "STKDES": NAME, "STKTYP": "3", "VATCOD": "0", "PFACTOR": 1.0})
        self._seed("STMAS", {"STKCOD": "PN00032", "STKDES": NAME, "STKTYP": "3", "VATCOD": "1", "PFACTOR": 1.0})
        direct, operator, _ready = self._codes("non_stock_item", account="")
        self.assertEqual((direct, operator), ("PN00032", "PN00032"))


if __name__ == "__main__":
    unittest.main()
