# -*- coding: utf-8 -*-
"""代录开工前建主档（``express_operator.masters``，主会话 10-27 ③）：直写建档原样复用，只多这一个调用方。

钉住：要建才建、建好的码写回载荷；已有的不碰账套也不退 Express；疑似重复不建、交人；任一步失败主档表整笔还原；
账套被占用按「等账套」；账套名 / 公司闸同直写；不碰交易表与 ISRUN。"""
from __future__ import annotations

import hashlib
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
from companion import dbf_schema as S  # noqa: E402
from companion import dbf_writer as W  # noqa: E402
from companion import product_master  # noqa: E402
from companion.express_operator import masters  # noqa: E402
from companion.express_operator.draft import from_payload  # noqa: E402

INVENTORY_ACC = "11-04-02-00"
COGS_ACC = "51-01-00-00"
EXPENSE_ACC = "52-08-00-00"
TRANSACTION_TABLES = ("ISRUN", "APTRN", "ARTRN", "ISVAT", "GLJNL", "GLJNLIT", "APBAL", "ARBAL", "STCRD")


def _purchase(**over):
    payload = {
        "doctype": "RR", "account_set": "DATAT", "docdate_be": "690115", "vat_period_be": "690101",
        "ref_no": "INV-1", "supplier": {"code": "", "name": "บริษัท ทดสอบ จำกัด", "tax_id": "0105555000011",
                                        "prename": "บริษัท", "supplier_new": True},
        "vat_rate": 7.0, "base_amount": "100.00", "vat_amount": "7.00", "total_amount": "107.00",
        "lines": [{"acc": EXPENSE_ACC, "side": "D", "amount": "100.00", "desc": "ซื้อ"},
                  {"acc": "11-05-04-01", "side": "D", "amount": "7.00", "desc": "ภาษีซื้อ"},
                  {"acc": "21-02-01-00", "side": "C", "amount": "107.00", "desc": "เจ้าหนี้"}],
        "items": [{"name": "ค่าบริการ", "qty": "1", "unit_price": "100", "amount": "100.00", "unit": "ครั้ง",
                   "item_mode": "non_stock_item"}],
        "items_status": "ok", "items_account": EXPENSE_ACC, "srv_vattyp": "1",
        "entry_mode": "operator", "operator": {"batch": {"id": "b1", "index": 1, "total": 1}},
    }
    payload.update(over)
    return payload


def _rows(acct, name):
    t = dbf.Table(str(acct / f"{name}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return [dict(zip(t.field_names, r)) for r in t if not dbf.is_deleted(r)]
    finally:
        t.close()


def _digest(acct, names):
    return {n: hashlib.sha256((acct / f"{n}.DBF").read_bytes()).hexdigest() for n in names if (acct / f"{n}.DBF").exists()}


class OperatorMastersTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cdx_reindex, "runner_available", lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.acct = _synth_account.build(self.tmp / "69EXP" / "test")
        self.settings = SimpleNamespace(account_dir=str(self.acct), account_set="DATAT", account_company="")

    def _prepare(self, payload, settings=None):
        return masters.prepare(payload, settings or self.settings)

    def _per_item_vat(self):
        """开「按商品记增值税」（ISINFO.VAT_INITEM = Y）：夹具没有 ISINFO，只建这一栏。"""
        t = dbf.Table(str(self.acct / "ISINFO.DBF"), "VAT_INITEM C(1)", codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        try:
            t.append({"VAT_INITEM": "Y"})
        finally:
            t.close()

    def _seed_stock(self):
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "OIL01", "STKDES": "ดีเซล", "STKTYP": "0", "ACCCOD": "ST01", "QUCOD": "ลต"})
        t.close()
        t = dbf.Table(str(self.acct / "ISACC.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"ACCTYP": "S", "ACCCOD": "ST01", "METHOD": "A", "ACCNUM01": INVENTORY_ACC, "ACCNUM02": COGS_ACC})
        t.close()

    def test_creates_party_and_items_and_hands_codes_to_the_operator(self):
        before = _digest(self.acct, TRANSACTION_TABLES)
        ready = self._prepare(_purchase())
        self.assertTrue(ready.ok, ready.error)
        supplier = ready.payload["supplier"]["code"]
        item = ready.payload["items"][0]["code"]
        self.assertTrue(supplier and item)
        self.assertEqual([r["SUPCOD"].strip() for r in _rows(self.acct, "APMAS")], [supplier])
        self.assertIn(item, [r["STKCOD"].strip() for r in _rows(self.acct, "STMAS")])
        self.assertEqual([c["kind"] for c in ready.created], ["party", "item"])
        self.assertEqual(_digest(self.acct, TRANSACTION_TABLES), before)  # 交易表与 ISRUN 一字节不动

    def test_a_new_party_takes_the_credit_days_and_one_already_there_is_not_touched(self):
        """12-24：带账期天数的代录单，新建的档写进 PAYTRM；没带的照旧 0；这一家已经在账套里的，一个字不改。"""
        table = dbf.Table(str(self.acct / "APMAS.DBF"), codepage=S.CODEPAGE)  # 夹具没有这一栏
        table.open(dbf.READ_WRITE)
        table.add_fields("PAYTRM N(3,0)")
        table.close()

        def terms():
            return {row["TAXID"].strip(): int(row["PAYTRM"] or 0) for row in _rows(self.acct, "APMAS")}

        party = _purchase()["supplier"]
        self._prepare({**_purchase(), "payload_version": 31, "supplier": {**party, "payterm": 30}})
        self.assertEqual(terms(), {"0105555000011": 30})
        before = _digest(self.acct, ("APMAS",))
        self._prepare({**_purchase(), "payload_version": 31, "supplier": {**party, "payterm": 60}})
        self.assertEqual(_digest(self.acct, ("APMAS",)), before)
        self._prepare(_purchase(supplier={**party, "name": "บริษัท อีกราย จำกัด", "tax_id": "0105555000029"}))
        self.assertEqual(terms(), {"0105555000011": 30, "0105555000029": 0})

    def test_stock_line_gets_a_stock_item(self):
        self._seed_stock()
        payload = _purchase(items=[{"name": "ผงชูรส", "qty": "2", "unit_price": "50", "amount": "100.00",
                                    "unit": "ถัง", "item_mode": "stock_item"}])
        ready = self._prepare(payload)
        self.assertTrue(ready.ok, ready.error)
        code = ready.payload["items"][0]["code"]
        self.assertEqual(product_master.find_stock_item_code(self.acct, "ผงชูรส"), code)

    def _guided_tables(self):
        """单位表（ISTAB 20）里有「ขด」、分类表（ISTAB 22）里有 FG / RAW。"""
        t = dbf.Table(str(self.acct / "ISTAB.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        try:
            for tabtyp, code in (("20", "ขด"), ("20", "ลต"), ("22", "FG"), ("22", "RAW")):
                t.append({"TABTYP": tabtyp, "TYPCOD": code, "TYPDES": code})
        finally:
            t.close()

    def _add(self, table, **row):
        t = dbf.Table(str(self.acct / f"{table}.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append(row)
        t.close()

    def test_the_service_vat_basis_comes_from_the_book_like_the_direct_write(self):
        """对照直写 G-04：供应商历史 → 整本账历史 → 人选的；都没有就不录、让人选（原来没带就点默认钮，一贯记收付实现的会记错）。"""
        ready = self._prepare(_purchase(srv_vattyp=""))
        self.assertEqual((ready.ok, ready.error_code, ready.outcome), (False, "SERVICE_VAT_BASIS_CHOICE", "needs_review"))
        with mock.patch("companion.service_vat.history", return_value={"S9": "2"}):
            ready = self._prepare(_purchase(srv_vattyp="1"))
        self.assertEqual(ready.payload["srv_vattyp"], "2")

    def test_several_cash_customers_stop_for_a_person_like_the_direct_write(self):
        """12-29：账套里没有「เงินสด」这个码、现金客户却有两个：不另建一个，停下问人；收银日汇总照旧。"""
        from account_rules_fixture import seed

        sale = {**_purchase(doctype="IV", ref_no="SALE-1"), "customer": {"code": "เงินสด", "name": "เงินสด"}}
        seed(self.acct, "ARMAS", [{"CUSCOD": "K1", "CUSNAM": "เงินสด"}])
        self.assertNotEqual(self._prepare(sale).error_code, "CUSTOMER_NOT_IN_ARMAS")
        seed(self.acct, "ARMAS", [{"CUSCOD": "K2", "CUSNAM": "ขายสด"}])
        before = len(_rows(self.acct, "ARMAS"))
        self.assertEqual(self._prepare(sale).error_code, "CUSTOMER_NOT_IN_ARMAS")
        self.assertEqual(len(_rows(self.acct, "ARMAS")), before)

    def test_a_cash_customer_the_server_decided_on_stops_once_cash_sales_exist(self):
        """D-248，同直写（``party_code_check``）：程序定的「เงินสด」，账套里已经有现销就停下问人；人选的照建。"""
        from companion import service_vat

        sale = {**_purchase(doctype="IV", ref_no="SALE-1"), "customer": {"code": "เงินสด", "name": "เงินสด", "auto_walk_in": True}}
        for sold, stops in (({}, False), ({"C1": 1}, True), ({service_vat.CC_SOLD: 1}, True), (None, True)):
            with mock.patch.object(service_vat, "cash_sales", lambda _dir: sold):
                self.assertEqual(self._prepare(sale).error_code == "CUSTOMER_NOT_IN_ARMAS", stops, sold)
                picked = {**sale, "customer": {"code": "เงินสด", "name": "เงินสด"}}
                self.assertNotEqual(self._prepare(picked).error_code, "CUSTOMER_NOT_IN_ARMAS")

    def test_a_closed_period_stops_before_express_and_an_overlong_sales_number_does_not(self):
        """对照直写 G-10：直写会拒的，代录同一个错误码先拒，不占号。销售票号超长（G-17、D-30）只是直写的限制，代录照录。"""
        with mock.patch("companion.fiscal_period.locked", return_value=True):
            self.assertEqual(self._prepare(_purchase(respect_period_lock=True)).error_code, "PERIOD_LOCKED")
            self.assertTrue(self._prepare(_purchase()).ok)  # 不带标记的（Cowork）照旧
        sale = {**_purchase(doctype="IV", ref_no="SALE-NUMBER-2026-001"), "customer": {"code": "", "name": "ลูกค้า"}}
        ready = self._prepare(sale)
        self.assertTrue(ready.ok, ready.error)  # 参考号栏放得下 30 位：照录，单号由 Express 编（D-30）
        self.assertEqual(from_payload("D", ready.payload).ref_no, "SALE-NUMBER-2026-001")
        for printed, kept in (("INV-2569/12-000124-ABCDEFGH-01234", "INV256912000124ABCDEFGH01234"),  # 去掉分隔符就放得下
                              ("S" * 5 + "0" * 30, "0" * 30)):  # 还放不下：留后面 30 位，同采购的缩法
            ready = self._prepare({**sale, "ref_no": printed})
            self.assertTrue(ready.ok, ready.error)
            self.assertEqual(from_payload("D", ready.payload).ref_no, kept)

    def test_a_stock_line_without_a_warehouse_takes_the_main_one_when_the_book_has_several(self):
        """对照直写 G-09：没指定仓 → 主仓，不用 Express 表单带出的；只有一个仓的账套照旧不敲。"""
        self._seed_stock()
        item = {"name": "ดีเซล", "code": "OIL01", "qty": "2", "unit_price": "50", "amount": "100.00", "item_mode": "stock_item"}

        def loc(**extra):
            ready = self._prepare(_purchase(items=[{**item, **extra}]))
            self.assertTrue(ready.ok, ready.error)
            return from_payload("D", ready.payload).lines[0].loc

        self._add("ISTAB", TABTYP="21", TYPCOD="01", TYPDES="A")
        self.assertEqual(loc(), "")
        self._add("ISTAB", TABTYP="21", TYPCOD="1001", TYPDES="B")
        with mock.patch("companion.account_rules.main_location", return_value="1001"):
            self.assertEqual((loc(), loc(loccod="01")), ("1001", "01"))

    def test_each_stock_line_is_entered_in_the_unit_the_direct_write_uses(self):
        """12-22：单位、系数、数量由直写同一个 ``stock_units.resolve`` 定好写进载荷，代录照填；非库存行不写。"""
        self._seed_stock()
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "TEA7", "STKDES": "TEA", "STKTYP": "0", "ACCCOD": "ST01", "QUCOD": "ชน", "PQUCOD": "กล", "PFACTOR": 7,
                  "SQUCOD": "กล", "SFACTOR": 7})
        t.close()

        def lines(**item):
            ready = self._prepare(_purchase(items=[{"name": "TEA", "code": "TEA7", "qty": "2", "unit_price": "60", "amount": "120.00",
                                                    "item_mode": "stock_item", **item}]))
            self.assertTrue(ready.ok, ready.error)
            line = from_payload("D", ready.payload).lines[0]
            return line.unit_code, line.factor, line.qty, str(line.amount)

        self.assertEqual(lines(unit="กล่อง"), ("กล", "7", "2", "120.00"))  # 主档的包装单位
        self.assertEqual(lines(unit="ชิ้น"), ("ชน", "1", "2", "120.00"))
        self.assertEqual(lines(unit=""), ("ชน", "1", "2", "120.00"))  # 没写单位：库存单位，不是表单默认的采购单位
        self.assertEqual(lines(unit="ลัง", factor="12"), ("ชน", "1", "24", "120.00"))  # 来源自己的换算率：折成库存单位
        ready = self._prepare(_purchase())
        self.assertNotIn("entry_unit", ready.payload["items"][0])

    def test_a_new_stock_item_without_a_unit_waits_for_a_person_before_express_opens(self):
        """12-22 用户定「让人选一次」：代录同直写——单位定不出就不建、不开 Express，候选带回去。"""
        self._seed_stock()
        before = _digest(self.acct, ("STMAS", *TRANSACTION_TABLES))
        for unit in ("", "กระสอบ"):
            ready = self._prepare(_purchase(items=[{"name": "ผงชูรส", "qty": "2", "unit_price": "50", "amount": "100.00",
                                                    "unit": unit, "item_mode": "stock_item"}]))
            self.assertEqual((ready.ok, ready.error_code, ready.outcome), (False, "UNIT_CHOICE", "needs_review"))
            self.assertEqual(ready.choice["lines"], [{"line": 1, "name": "ผงชูรส", "stkcod": "", "units": []}])
        self.assertEqual(_digest(self.acct, ("STMAS", *TRANSACTION_TABLES)), before)

    def test_a_new_stock_item_takes_the_unit_group_category_and_negative_option_of_its_line(self):
        """载荷 21 的四个行键（11-12 晚，引导式第 1 期）：代录开工前建新物料照这一行给的单位码、科目组、分类、允许负库存建，
        不再静默取众数；同直写 ``stock_purchase`` 的建法。"""
        self._seed_stock()
        self._guided_tables()
        payload = _purchase(payload_version=21, items=[
            {"name": "น้ำมันเครื่อง", "qty": "2", "unit_price": "50", "amount": "100.00", "unit": "ถัง", "item_mode": "stock_item",
             "unit_code": "ขด", "acccod": "ST01", "stkgrp": "RAW", "negallow": "N"}])
        ready = self._prepare(payload)
        self.assertTrue(ready.ok, ready.error)
        code = ready.payload["items"][0]["code"]
        row = next(r for r in _rows(self.acct, "STMAS") if r["STKCOD"].strip() == code)
        self.assertEqual((row["QUCOD"].strip(), row["ACCCOD"].strip(), row["STKGRP"].strip(), row["NEGALLOW"].strip()),
                         ("ขด", "ST01", "RAW", "N"))
        self.assertEqual(ready.payload["items"][0]["unit"], "ขด")  # 录单也按这个单位码

    def test_a_line_key_naming_something_the_book_does_not_have_is_handed_to_a_person_untouched(self):
        self._seed_stock()
        self._guided_tables()
        before = _digest(self.acct, ("STMAS", "APMAS", "ISACC"))
        for key, value, code in (("stkgrp", "NOPE", "ITEM_GROUP_NOT_FOUND"), ("unit_code", "ZZ", "UNIT_CODE_NOT_FOUND")):
            payload = _purchase(payload_version=21, items=[
                {"name": "น้ำมันเครื่อง", "qty": "2", "unit_price": "50", "amount": "100.00", "item_mode": "stock_item", key: value}])
            ready = self._prepare(payload)
            self.assertFalse(ready.ok)
            self.assertEqual((ready.error_code, ready.outcome), (code, "needs_review"))
        self.assertEqual(_digest(self.acct, ("STMAS", "APMAS", "ISACC")), before)

    def test_an_expense_line_booked_to_an_account_gets_the_item_coded_as_that_account(self):
        # 费用单的明细（直接记科目，科目已定）：Express 界面录明细要商品码。与直写同一个判定（12-10「已定科目为准」）：用编码 =
        # 科目码的物料，没有就照直写的 ensure_account_item 建；不按品名另建服务品
        payload = _purchase(items=[{"name": "ค่าโฆษณาออนไลน์", "qty": "1", "unit_price": "3000", "amount": "3000.00",
                                    "item_mode": "direct_account", "account": EXPENSE_ACC}])
        ready = self._prepare(payload)
        self.assertTrue(ready.ok, ready.error)
        self.assertEqual(ready.payload["items"][0]["code"], EXPENSE_ACC)
        self.assertEqual(product_master.account_item_type(self.acct, EXPENSE_ACC), "3")
        self.assertIsNone(product_master.find_item_code(self.acct, "ค่าโฆษณาออนไลน์"))
        no_account = _purchase(items=[{"name": "อื่นๆ", "qty": "1", "amount": "1.00", "item_mode": "direct_account"}],
                               items_account="")
        self.assertNotIn("code", self._prepare(no_account).payload["items"][0])  # 没有科目可挂：不建

    def test_an_exempt_line_is_entered_with_an_exempt_service_item(self):
        # 10-29 真实语料（部分免税的进货单）：开了「按商品记增值税」的账套，免税行落到 VATCOD '0' 的服务品，Express 照商品税码
        # 记免税；应税行照旧
        self._per_item_vat()
        payload = _purchase(items=[
            {"name": "ค่าส่ง", "qty": "1", "unit_price": "100", "amount": "100.00", "item_mode": "direct_account",
             "account": EXPENSE_ACC},
            {"name": "ค่าส่ง", "qty": "1", "unit_price": "50", "amount": "50.00", "item_mode": "direct_account",
             "account": EXPENSE_ACC, "vat_exempt": True}])
        ready = self._prepare(payload)
        self.assertTrue(ready.ok, ready.error)
        taxable, exempt = (line["code"] for line in ready.payload["items"])
        self.assertNotEqual(taxable, exempt)
        codes = {r["STKCOD"].strip(): r["VATCOD"].strip() for r in _rows(self.acct, "STMAS")}
        self.assertEqual(codes[exempt], "0")
        self.assertNotEqual(codes[taxable], "0")

    def test_a_taxable_line_never_lands_on_an_exempt_item_when_the_book_takes_vat_from_items(self):
        # 10-29 TEST2 实测（开了「按商品记增值税」）：同名两行先免税后应税，应税行落到了刚建的免税品上，Express 照商品税码把它也记成免税
        # （RR0000088）。开了的账套应税行另建 / 另找不是免税的商品；没开的账套商品税码不起作用，照旧共用一份
        payload = lambda: _purchase(items=[  # noqa: E731
            {"name": "ค่าส่ง", "qty": "1", "unit_price": "50", "amount": "50.00", "item_mode": "direct_account",
             "account": EXPENSE_ACC, "vat_exempt": True},
            {"name": "ค่าส่ง", "qty": "1", "unit_price": "100", "amount": "100.00", "item_mode": "direct_account",
             "account": EXPENSE_ACC}])
        ready = self._prepare(payload())
        # 没开的账套：明细免税码录不进去，免税、应税混着的交人（10-30 实机，主会话定）
        self.assertEqual((ready.ok, ready.error_code, ready.outcome),
                         (False, masters.ERR_EXEMPT_MIXED_CLOSED, "needs_review"))
        self._per_item_vat()
        ready = self._prepare(payload())
        self.assertTrue(ready.ok, ready.error)
        exempt, taxable = (line["code"] for line in ready.payload["items"])
        codes = {r["STKCOD"].strip(): r["VATCOD"].strip() for r in _rows(self.acct, "STMAS")}
        self.assertNotEqual(exempt, taxable)
        self.assertEqual(codes[exempt], "0")
        self.assertNotEqual(codes[taxable], "0")

    def test_a_whole_exempt_purchase_in_a_book_without_per_item_vat_is_entered_without_vat(self):
        # 没开「按商品记增值税」的账套（10-30 实机：F 栏录不进、免税商品的明细税码也是空的）：整单免税照语料另一种原生记法
        # 「0 - ไม่มี VAT」录，明细不标免税，主档照常（不另建免税品）
        ready = self._prepare(_purchase(items=[
            {"name": "ผักสด", "qty": "1", "unit_price": "100", "amount": "100.00", "item_mode": "direct_account",
             "account": EXPENSE_ACC, "vat_exempt": True}]))
        self.assertTrue(ready.ok, ready.error)
        self.assertEqual([it["vat_exempt"] for it in ready.payload["items"]], [False])
        codes = {r["STKCOD"].strip(): r["VATCOD"].strip() for r in _rows(self.acct, "STMAS")}
        self.assertNotEqual(codes[ready.payload["items"][0]["code"]], "0")

    def test_a_whole_exempt_purchase_is_not_asked_for_a_service_vat_basis_like_the_direct_write(self):
        # 账套历史定不了口径、载荷也没给：有税的单要问；整单免税的直写换成无增值税写法、不问，代录同样
        exempt = {"vat_rate": 0, "vat_amount": "0.00", "total_amount": "100.00",
                  "vat_fields": {"AMTRAT0": "100.00", "AMT01": "0.00"},
                  "items": [{"name": "ค่าบริการ", "qty": "1", "unit_price": "100", "amount": "100.00", "unit": "ครั้ง",
                             "item_mode": "non_stock_item", "vat_exempt": True}]}
        payload = _purchase(**exempt)
        payload.pop("srv_vattyp")
        ready = self._prepare(payload)
        self.assertTrue(ready.ok, (ready.error_code, ready.error))
        self.assertNotIn("vat_fields", ready.payload)

    def test_an_exempt_stock_line_gets_an_exempt_stock_item(self):
        # 10-29 实机（rec-laptop 覆盖样本）：整单免税的进货单原商品是库存品（生鲜），免税只给了服务品，建出应税库存品，Express 算出税
        self._per_item_vat()
        self._seed_stock()
        ready = self._prepare(_purchase(items=[{"name": "ผักสด", "qty": "2", "unit_price": "50", "amount": "100.00",
                                                "unit": "ถัง", "item_mode": "stock_item", "vat_exempt": True}]))
        self.assertTrue(ready.ok, ready.error)
        code = ready.payload["items"][0]["code"]
        row = {r["STKCOD"].strip(): r for r in _rows(self.acct, "STMAS")}[code]
        self.assertEqual((row["STKTYP"].strip(), row["VATCOD"].strip()), ("0", "0"))
        self.assertEqual(product_master.find_stock_item_code(self.acct, "ผักสด", exempt=True), code)

    def test_an_old_service_item_of_ours_without_units_is_repaired_before_entry(self):
        # 10-27 实机：试点账套里我们以前建的 PN00001 单位空、换算系数 0，Express 进货单按码查不到。代录用到它时只补空字段
        self._seed_stock()
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "PN00001", "STKDES": "ค่าบริการ", "STKTYP": "3", "CREBY": S.PEARNLY_USERID, "PFACTOR": 0.0})
        t.close()
        before = _digest(self.acct, TRANSACTION_TABLES)
        ready = self._prepare(_purchase(supplier={"code": "", "name": "บริษัท ทดสอบ จำกัด", "tax_id": "0105555000011",
                                                  "prename": "บริษัท", "supplier_new": True}))
        self.assertTrue(ready.ok, ready.error)
        self.assertEqual(ready.payload["items"][0]["code"], "PN00001")
        self.assertIn({"kind": "repaired", "code": "PN00001"}, ready.created)
        self.assertEqual(product_master.shape_gaps(self.acct, "PN00001"), {})
        self.assertEqual(_digest(self.acct, TRANSACTION_TABLES), before)

    def test_existing_masters_are_found_without_touching_the_book(self):
        self._prepare(_purchase())
        before = _digest(self.acct, masters.MASTER_TABLES)
        ready = self._prepare(_purchase(ref_no="INV-2"))
        self.assertTrue(ready.ok)
        self.assertEqual(ready.created, [])
        self.assertTrue(ready.payload["supplier"]["code"] and ready.payload["items"][0]["code"])
        self.assertEqual(_digest(self.acct, masters.MASTER_TABLES), before)

    def test_suspected_duplicate_is_not_created(self):
        self._prepare(_purchase())
        before = _digest(self.acct, masters.MASTER_TABLES)
        payload = _purchase(supplier={"code": "", "name": "บริษัท ทดสอบ. จำกัด", "tax_id": "0105555000029",
                                      "prename": "บริษัท", "supplier_new": True})
        ready = self._prepare(payload)
        self.assertFalse(ready.ok)
        self.assertEqual((ready.error_code, ready.outcome), (W.ERR_SUPPLIER_DUP, "needs_review"))
        self.assertEqual(_digest(self.acct, masters.MASTER_TABLES), before)

    def test_chosen_new_skips_the_lookup(self):
        self._prepare(_purchase())
        payload = _purchase(supplier={"code": "", "name": "บริษัท ทดสอบ จำกัด", "tax_id": "0105555000029",
                                      "prename": "บริษัท", "supplier_new": True, "confirmed_new": True})
        ready = self._prepare(payload)
        self.assertTrue(ready.ok, ready.error)
        self.assertEqual(len(_rows(self.acct, "APMAS")), 2)

    def test_masters_built_before_entry_are_recorded_for_the_receipt(self):
        """开工前建的主档按定时读回同一种行形状记下，写账线随回执 ``meta.new_masters`` 带回（12-05）；复用的不记。"""
        from companion import catalog_probe, new_masters

        with new_masters.recording() as made:
            ready = self._prepare(_purchase())
        self.assertTrue(ready.ok, ready.error)
        code = ready.payload["supplier"]["code"]
        sent = made.payload()
        probed = next(row for row in catalog_probe.probe_suppliers(self.acct) if row["code"] == code)
        self.assertEqual(sent["suppliers"], [{key: probed[key] for key in ("code", "name", "tax_id", "branch")}])
        item = next(row for row in ready.created if row["kind"] == "item")["code"]
        self.assertEqual([row["code"] for row in sent["products"]], [item])
        with new_masters.recording() as again:
            self.assertTrue(self._prepare(_purchase(ref_no="INV-2")).ok)
        self.assertEqual(again.payload(), {})

    def test_failure_restores_every_master_table(self):
        before = _digest(self.acct, masters.MASTER_TABLES)
        with mock.patch.object(product_master, "ensure_item", side_effect=ValueError("boom")):
            ready = self._prepare(_purchase())
        self.assertFalse(ready.ok)
        self.assertEqual(ready.outcome, "needs_review")
        self.assertEqual(_rows(self.acct, "APMAS"), [])  # 已建的供应商一起还原
        self.assertEqual(_digest(self.acct, masters.MASTER_TABLES), before)
        self.assertEqual(ready.payload["supplier"]["code"], "")

    def test_book_in_use_waits_like_direct_write(self):
        # 只有被独占打开（Express 重算 / 期末结账 / 重建索引）才等；一个字节不动
        from companion import account_lock

        before = _digest(self.acct, masters.MASTER_TABLES)
        with mock.patch.object(account_lock, "exclusive_tables", return_value=("APMAS",)):
            ready = self._prepare(_purchase())
        self.assertEqual((ready.ok, ready.error_code, ready.outcome), (False, W.ERR_WAITING_LOCK, "waiting_lock"))
        self.assertEqual(_digest(self.acct, masters.MASTER_TABLES), before)

    def test_a_code_express_created_at_the_same_moment_is_undone_and_waits(self):
        # 新码写进去时 Express 同一刻也建了同一个码（码索引同码两条）：撤回，按「等账套」稍后重写（重写时另发码）
        from companion import master_create

        taken = master_create.CodeTakenMeanwhile("APMAS", "ป001", [3, 4])
        with mock.patch.object(master_create, "indexed_once", side_effect=taken):
            ready = self._prepare(_purchase())
        self.assertEqual((ready.ok, ready.error_code, ready.outcome), (False, W.ERR_WAITING_LOCK, "waiting_lock"))
        # 撤回 = 追加的行打删除标记（同 Express 作废留痕），活行里没有它
        self.assertEqual(_rows(self.acct, "APMAS"), [])
        self.assertEqual(ready.payload["supplier"]["code"], "")

    def test_other_account_set_or_company_is_refused(self):
        other = SimpleNamespace(account_dir=str(self.acct), account_set="OTHER", account_company="")
        ready = self._prepare(_purchase(), other)
        self.assertEqual((ready.ok, ready.error_code), (False, W.ERR_VALIDATION))
        wrong = SimpleNamespace(account_dir=str(self.acct), account_set="DATAT", account_company="บริษัท อื่น จำกัด")
        ready = self._prepare(_purchase(), wrong)
        self.assertEqual((ready.ok, ready.error_code), (False, W.ERR_COMPANY))
        self.assertEqual(_rows(self.acct, "APMAS"), [])

    def test_sales_customer_is_created(self):
        payload = {
            "direction": "sales", "doctype": "IV", "account_set": "DATAT", "docdate_be": "690320",
            "vat_period_be": "690301", "ref_no": "IV-1",
            "customer": {"code": "", "name": "ร้าน ลูกค้า", "tax_id": "", "prename": "ร้าน", "customer_new": True},
            "vat_rate": 7.0, "base_amount": "100.00", "vat_amount": "7.00", "total_amount": "107.00",
            "lines": [{"acc": "11-02-01-00", "side": "D", "amount": "107.00", "desc": "ลูกหนี้"},
                      {"acc": "41-01-00-00", "side": "C", "amount": "100.00", "desc": "รายได้"},
                      {"acc": "11-05-04-02", "side": "C", "amount": "7.00", "desc": "ภาษีขาย"}],
        }
        ready = self._prepare(payload)
        self.assertTrue(ready.ok, ready.error)
        self.assertEqual([r["CUSCOD"].strip() for r in _rows(self.acct, "ARMAS")], [ready.payload["customer"]["code"]])

    def test_a_sales_service_item_the_person_chose_that_is_gone_is_handed_to_a_person(self):
        """载荷 26 销售服务行：人选的码不在、「同名那件」已没有 → 同直写整单交人重选（SERVICE_ITEM_NOT_FOUND），不按名新建、不碰主档。"""
        payload = {
            "direction": "sales", "doctype": "IV", "account_set": "DATAT", "docdate_be": "690320",
            "vat_period_be": "690301", "ref_no": "IV-2", "payload_version": 26,
            "customer": {"code": "", "name": "ร้าน ลูกค้า", "tax_id": "", "prename": "ร้าน", "customer_new": True},
            "vat_rate": 7.0, "base_amount": "100.00", "vat_amount": "7.00", "total_amount": "107.00",
            "lines": [{"acc": "11-02-01-00", "side": "D", "amount": "107.00", "desc": "ลูกหนี้"},
                      {"acc": "41-01-00-00", "side": "C", "amount": "100.00", "desc": "รายได้"},
                      {"acc": "11-05-04-02", "side": "C", "amount": "7.00", "desc": "ภาษีขาย"}],
            "items_status": "ok", "items_account": "41-01-00-00",
        }
        before = _rows(self.acct, "STMAS")
        for line in ({"item_choice": "code", "code": "GONE"}, {"item_choice": "name"}):
            with self.subTest(line=line):
                item = {"name": "ค่าบริการพิเศษ", "qty": "1", "unit_price": "100", "amount": "100.00", "unit": "ครั้ง",
                        "item_mode": "non_stock_item", **line}
                ready = self._prepare({**payload, "items": [item]})
                self.assertFalse(ready.ok)
                self.assertEqual(ready.error_code, product_master.ERR_SERVICE_ITEM_NOT_FOUND)
                self.assertEqual(_rows(self.acct, "STMAS"), before)

    def test_the_same_named_sales_service_item_comes_by_the_code_the_server_matched(self):
        """载荷 26「同名那件」带来那件的码（12-19）：票面带标点、电脑按名找不到时照码取，不停单、不新建；码不在了且名也对不上才交人。"""
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "SRV09", "STKDES": "ค่าบริการพิเศษ", "STKTYP": "3", "QUCOD": "คร"})
        t.close()
        payload = {
            "direction": "sales", "doctype": "IV", "account_set": "DATAT", "docdate_be": "690320",
            "vat_period_be": "690301", "ref_no": "IV-3", "payload_version": 26,
            "customer": {"code": "", "name": "ร้าน ลูกค้า", "tax_id": "", "prename": "ร้าน", "customer_new": True},
            "vat_rate": 7.0, "base_amount": "100.00", "vat_amount": "7.00", "total_amount": "107.00",
            "lines": [{"acc": "11-02-01-00", "side": "D", "amount": "107.00", "desc": "ลูกหนี้"},
                      {"acc": "41-01-00-00", "side": "C", "amount": "100.00", "desc": "รายได้"},
                      {"acc": "11-05-04-02", "side": "C", "amount": "7.00", "desc": "ภาษีขาย"}],
            "items_status": "ok", "items_account": "41-01-00-00",
        }
        item = {"name": ".ค่าบริการพิเศษ", "qty": "1", "unit_price": "100", "amount": "100.00", "unit": "ครั้ง",
                "item_mode": "non_stock_item", "item_choice": "name", "code": "SRV09"}
        items_before = [r["STKCOD"].strip() for r in _rows(self.acct, "STMAS")]
        ready = self._prepare({**payload, "items": [item]})
        self.assertTrue(ready.ok, ready.error)
        self.assertEqual(ready.payload["items"][0]["code"], "SRV09")
        self.assertEqual([r["STKCOD"].strip() for r in _rows(self.acct, "STMAS")], items_before)
        ready = self._prepare({**payload, "items": [{**item, "code": "GONE"}]})
        self.assertFalse(ready.ok)
        self.assertEqual(ready.error_code, product_master.ERR_SERVICE_ITEM_NOT_FOUND)

    def test_unknown_document_type_is_left_alone(self):
        payload = {"doctype": "JU", "items": []}
        ready = self._prepare(payload)
        self.assertTrue(ready.ok)
        self.assertIs(ready.payload, payload)

    def test_the_codes_used_go_to_the_top_of_the_receipt_like_a_direct_write(self):
        """回执顶层同直写的 party_code / line_codes（1.12.23）：新建的、按名字认到的现有档都报，服务端据此挂码（11-16 验收：
        以前只在 meta.operator.masters 里报新建的，认到的现有档挂不上）。"""
        self._prepare(_purchase())
        found = self._prepare(_purchase(ref_no="INV-2"))  # 第二张：都是按名字认到的现有档，created 为空
        self.assertEqual(found.created, [])
        codes = masters.written_codes(found.payload)
        self.assertEqual(codes["party_code"], found.payload["supplier"]["code"])
        self.assertEqual(codes["line_codes"], [{"seq": 1, "name": "ค่าบริการ", "code": found.payload["items"][0]["code"]}])
        self.assertEqual(masters.written_codes(_purchase()), {})  # 还没码：什么都不带
        self.assertEqual(masters.written_codes({"doctype": "JU", "items": []}), {})


if __name__ == "__main__":
    unittest.main()


class ConfirmedNewLookupTest(unittest.TestCase):
    """代录建主档:同一对方连着两张都带 confirmed_new(12-04),第二张用第一张建的码,不再建。"""

    setUp = OperatorMastersTest.setUp
    _prepare = OperatorMastersTest._prepare

    def test_chosen_new_twice_creates_one_supplier(self):
        sup = {"code": "", "name": "บริษัท ยืนยัน จำกัด", "tax_id": "0105555000037", "prename": "บริษัท",
               "supplier_new": True, "confirmed_new": True}
        first = self._prepare(_purchase(supplier=dict(sup)))
        second = self._prepare(_purchase(supplier=dict(sup), ref_no="INV-2"))
        self.assertTrue(first.ok and second.ok, (first.error, second.error))
        code = first.payload["supplier"]["code"]
        self.assertTrue(code)
        self.assertEqual(second.payload["supplier"]["code"], code)
        self.assertEqual([c for c in second.created if c["kind"] == "party"], [])
        self.assertEqual(len([r for r in _rows(self.acct, "APMAS") if r["TAXID"].strip() == "0105555000037"]), 1)
        self.assertEqual(masters.written_codes(second.payload)["party_code"], code)

    def test_chosen_new_skips_rejected_codes(self):
        """人否掉的那条（载荷 rejected_codes，12-05）不复用：代录照建一个新的。"""
        sup = {"code": "", "name": "บริษัท ยืนยัน จำกัด", "tax_id": "0105555000037", "prename": "บริษัท",
               "supplier_new": True, "confirmed_new": True}
        first = self._prepare(_purchase(supplier=dict(sup)))
        code = first.payload["supplier"]["code"]
        second = self._prepare(_purchase(supplier={**sup, "rejected_codes": [code]}, ref_no="INV-2"))
        self.assertTrue(first.ok and second.ok, (first.error, second.error))
        self.assertNotEqual(second.payload["supplier"]["code"], code)
        self.assertEqual(len([c for c in second.created if c["kind"] == "party"]), 1)
