# -*- coding: utf-8 -*-
"""进销存闭环:采购票建库存 → 销售票扣库存结转真 COGS(跨单据 · 过真写盘器 · 合成账套)。

单模块级(write_stock_in_lines 本身、重分类分录、混行拒收)分别在 test_stock_purchase /
test_purchase_lines;这里只验它们拼起来是不是一条通的闭环 —— 采购不入库,销售侧就永远没货
可扣,C6 的整条路等于没通,而这一点任何单模块测试都照不到。

反向也钉:没进过货就先推销售票照样落(建档 + 卖成负 + 不结转成本),随后的进货票必须补回
这条负库存,不能另建一条同名档 —— 否则「先卖后买」的客户账里会长出两条同名品。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

import dbf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

import _synth_account  # noqa: E402

from companion import cdx_reindex  # noqa: E402
from companion import dbf_sales as WS  # noqa: E402
from companion import dbf_schema as S  # noqa: E402
from companion import dbf_writer as W  # noqa: E402
from companion import product_master  # noqa: E402

PURCHASE_ACC = "51-03-00-00"  # 购货 · 刻意 ≠ 存货科目,否则看不出重分类有没有发生
INVENTORY_ACC = "11-04-02-00"  # 存货 = ISACC.ACCNUM01
COGS_ACC = "51-01-00-00"  # 销货成本 = ISACC.ACCNUM02
VAT_IN_ACC = "11-05-04-01"
AP_ACC = "21-02-01-00"
AR_ACC = "11-02-01-00"
REVENUE_ACC = "41-01-00-00"
VAT_OUT_ACC = "11-05-04-02"

ITEM = "ผงชูรส"  # 账套里原本没有的品:采购建档 → 销售复用,闭环两端用同一个名字


def _item(qty, unit_price, amount, mode):
    return {
        "name": ITEM,
        "qty": str(qty),
        "unit_price": str(unit_price),
        "amount": amount,
        "unit": "ถัง",
        "item_mode": mode,
    }


def _purchase(ref_no, base, vat, total, qty, unit_price):
    return {
        "doctype": "RR",
        "account_set": "DATAT",
        "docdate_be": "690115",
        "vat_period_be": "690101",
        "ref_no": ref_no,
        "supplier": {
            "code": "S001",
            "name": "ผู้ขาย",
            "tax_id": "",
            "prename": "",
            "supplier_new": False,
        },
        "vat_rate": 7.0,
        "base_amount": base,
        "vat_amount": vat,
        "total_amount": total,
        "lines": [
            {"acc": PURCHASE_ACC, "side": "D", "amount": base, "desc": "ซื้อ"},
            {"acc": VAT_IN_ACC, "side": "D", "amount": vat, "desc": "ภาษีซื้อ"},
            {"acc": AP_ACC, "side": "C", "amount": total, "desc": "เจ้าหนี้"},
        ],
        "items": [_item(qty, unit_price, base, "stock_item")],
        "items_status": "ok",
        "items_account": PURCHASE_ACC,
    }


def _sale(qty, unit_price, base, vat, total):
    return {
        "direction": "sales",
        "doctype": "IV",
        "account_set": "DATAT",
        "docdate_be": "690320",
        "vat_period_be": "690301",
        "ref_no": "IV-8001",
        "customer": {
            "code": "C001",
            "name": "ลูกค้า",
            "tax_id": "",
            "prename": "",
            "customer_new": False,
        },
        "vat_rate": 7.0,
        "base_amount": base,
        "vat_amount": vat,
        "total_amount": total,
        "lines": [
            {"acc": AR_ACC, "side": "D", "amount": total, "desc": "ลูกหนี้"},
            {"acc": REVENUE_ACC, "side": "C", "amount": base, "desc": "รายได้"},
            {"acc": VAT_OUT_ACC, "side": "C", "amount": vat, "desc": "ภาษีขาย"},
        ],
        "items": [_item(qty, unit_price, base, "stock_sale")],
        "items_status": "ok",
        "items_account": REVENUE_ACC,
    }


class PurchaseToSaleLoopTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cdx_reindex, "runner_available", lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.acct = _synth_account.build(self.tmp / "70EXP" / "test")
        self._seed_template()

    def _seed_template(self):
        """账套里的另一个真库存品(建档要克隆它的结构)+ 存货/COGS 科目映射。
        刻意不是本测试要买卖的品 —— 那个品得靠采购票自己建出来。"""
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append(
            {
                "STKCOD": "OIL01",
                "STKDES": "ดีเซล",
                "STKTYP": "0",
                "ACCCOD": "ST01",
                "QUCOD": "ลต",
                "MREMBAL": 0.0,
            }
        )
        t.close()
        t = dbf.Table(str(self.acct / "ISACC.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append(
            {
                "ACCTYP": "S",
                "ACCCOD": "ST01",
                "METHOD": "A",
                "ACCNUM01": INVENTORY_ACC,
                "ACCNUM02": COGS_ACC,
            }
        )
        t.close()

    def _rows(self, name, **match):
        t = dbf.Table(str(self.acct / f"{name}.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_ONLY)
        try:
            return [
                r for r in t if all((r[k] or "").strip() == v for k, v in match.items())
            ]
        finally:
            t.close()

    def _buy(self, payload):
        return W.write_purchase(
            payload,
            self.acct,
            allowed_sets=("DATAT",),
            selected_dir=str(self.acct),
            make_backup=False,
        )

    def _sell(self, payload):
        return WS.write_sale(
            payload,
            self.acct,
            allowed_sets=("DATAT",),
            selected_dir=str(self.acct),
            make_backup=False,
        )

    def _net(self, docnum, acc):
        """该科目在本凭证上的净额(借为正、贷为负)。"""
        total = Decimal("0")
        for r in self._rows("GLJNLIT", VOUCHER=docnum, ACCNUM=acc):
            amt = Decimal(str(r.AMOUNT))
            total += amt if (r.TRNTYP or "").strip() == S.TRNTYP_DEBIT else -amt
        return total

    def test_cash_documents_record_vat_inclusive_line_prices_like_native_express(self):
        """价含税的现购 HP（FLGVAT 1）明细 UNITPR / TRNVAL 记含税、NETVAL 记税前，成本照税前；赊购 RR、赊销 IV（FLGVAT 2）
        TRNVAL = NETVAL 税前（S 盘副本 286 本：HS / HP 价含税 98% 如此，赊单全是税前；10-26 试点窗口发现）。"""
        cash = self._buy({**_purchase("PO-7101", "1000.00", "70.00", "1070.00", 100, 10), "doctype": "HP"})
        self.assertTrue(cash.ok, cash.error)
        credit = self._buy(_purchase("PO-7102", "1400.00", "98.00", "1498.00", 100, 14))
        self.assertTrue(credit.ok, credit.error)
        sale = self._sell(_sale(50, 20, "1000.00", "70.00", "1070.00"))
        self.assertTrue(sale.ok, sale.error)

        def line(docnum):
            row = self._rows("STCRD", DOCNUM=docnum)[0]
            return tuple(Decimal(str(row[name])) for name in ("UNITPR", "TRNVAL", "NETVAL", "XUNITPR", "XTRNVAL"))

        self.assertEqual(line(cash.docnum), (Decimal("10.70"), Decimal("1070"), Decimal("1000"), Decimal("10"), Decimal("1000")))
        self.assertEqual(line(credit.docnum)[:3], (Decimal("14"), Decimal("1400"), Decimal("1400")))
        self.assertEqual(line(sale.docnum)[:3], (Decimal("20"), Decimal("1000"), Decimal("1000")))

    def test_a_mixed_rate_cash_purchase_keeps_the_exempt_line_at_its_own_amount(self):
        """验收复核测试包 e2（10-26）：现购应税 100（税 7）+ 免税 50（ERP 标 vat_exempt），含税 157：明细含税 107 / 50，免税行
        VATCOD '0'、NETVAL = TRNVAL（原来按税前占比摊成 104.67 / 52.33）。"""
        payload = _purchase("PO-7201", "150.00", "7.00", "157.00", 10, 10)
        payload["doctype"] = "HP"
        payload["items"] = [_item(10, 10, "100.00", "stock_item"), {**_item(5, 10, "50.00", "stock_item"), "vat_exempt": True}]
        payload["vat_fields"] = {"AMT01": "100.00", "AMTRAT0": "50.00"}
        res = self._buy(payload)
        self.assertTrue(res.ok, res.error)
        rows = sorted(self._rows("STCRD", DOCNUM=res.docnum), key=lambda row: row.SEQNUM.strip())
        self.assertEqual([(Decimal(str(row.TRNVAL)), Decimal(str(row.NETVAL))) for row in rows],
                         [(Decimal("107"), Decimal("100")), (Decimal("50"), Decimal("50"))])
        self.assertEqual([(row.VATCOD or "").strip() for row in rows], ["", "0"])
        # 进项税记录 AMT01 只记应税部分、免税部分记 AMTRAT0，单头同记（同原生 HP67012204；主会话 10-26 要求本批做完）
        vat = self._rows("ISVAT", DOCNUM=res.docnum)[0]
        self.assertEqual((Decimal(str(vat.AMT01)), Decimal(str(vat.VAT01)), Decimal(str(vat.AMTRAT0))),
                         (Decimal("100"), Decimal("7"), Decimal("50")))
        self.assertEqual(Decimal(str(self._rows("APTRN", DOCNUM=res.docnum)[0].AMTRAT0)), Decimal("50"))
        bad = {**payload, "ref_no": "PO-7202", "vat_fields": {"VAT01": "1"}}
        self.assertFalse(self._buy(bad).ok)  # 只认金额栏，税额栏照 vat_amount

    def test_a_whole_exempt_purchase_is_written_like_native_express(self):
        """主会话 10-29（语料 5,078 张全免税进货单）：原生主流仍是有税的单：价格类型现购 1 / 赊购 2、明细 VATCOD '0'、单头 AMTRAT0 =
        免税额，不写进项税记录（这样记的 55%；价格类型 0 的 28%；另写了税记录的 5%）。原来按「税额 > 0」判成无税，写成 FLGVAT 0、
        单头不记免税额。供应商不开税票的单（没有免税行、没带 vat_fields）照旧是 FLGVAT 0、没有税记录。"""
        for doctype, flgvat, ref in (("HP", "1", "PO-7301"), ("RR", "2", "PO-7302")):
            payload = _purchase(ref, "150.00", "0.00", "150.00", 15, 10)
            payload["doctype"] = doctype
            payload["lines"] = [{"acc": PURCHASE_ACC, "side": "D", "amount": "150.00", "desc": "ซื้อ"},
                                {"acc": AP_ACC, "side": "C", "amount": "150.00", "desc": "เจ้าหนี้"}]
            payload["items"] = [{**_item(15, 10, "150.00", "stock_item"), "vat_exempt": True}]
            payload["vat_fields"] = {"AMT01": "0.00", "AMTRAT0": "150.00"}
            with mock.patch.object(W.account_rules, "per_item_vat", lambda _d: True):  # 开了「按商品记增值税」的账套
                res = self._buy(payload)
            self.assertTrue(res.ok, res.error)
            head = self._rows("APTRN", DOCNUM=res.docnum)[0]
            self.assertEqual((head.FLGVAT.strip(), Decimal(str(head.VATAMT)), Decimal(str(head.AMTRAT0)),
                              Decimal(str(head.NETAMT)), head.SRV_VATTYP.strip()), (flgvat, Decimal(0), Decimal("150"),
                                                                                    Decimal("150"), "1"), doctype)
            line = self._rows("STCRD", DOCNUM=res.docnum)[0]
            self.assertEqual(((line.VATCOD or "").strip(), Decimal(str(line.TRNVAL)), Decimal(str(line.NETVAL))),
                             ("0", Decimal("150"), Decimal("150")), doctype)
            self.assertEqual(self._rows("ISVAT", DOCNUM=res.docnum), [], doctype)  # 税额 0：原生主流不记进项税记录
        plain = _purchase("PO-7303", "150.00", "0.00", "150.00", 15, 10)
        plain["lines"] = [{"acc": PURCHASE_ACC, "side": "D", "amount": "150.00", "desc": "ซื้อ"},
                          {"acc": AP_ACC, "side": "C", "amount": "150.00", "desc": "เจ้าหนี้"}]
        res = self._buy(plain)
        self.assertTrue(res.ok, res.error)
        self.assertEqual(self._rows("APTRN", DOCNUM=res.docnum)[0].FLGVAT.strip(), "0")
        self.assertEqual(self._rows("ISVAT", DOCNUM=res.docnum), [])

    def test_a_whole_exempt_purchase_in_a_book_without_vat_by_item_is_written_as_untaxed(self):
        """12-22（158 本语料，没开「按商品记增值税」的 137 本）：会计录的整单免税进货 99% 是价格类型 0、明细不标、单头不记免税额，界面上
        也只能这样录。金额与分录不变。"""
        lines = [{"acc": PURCHASE_ACC, "side": "D", "amount": "150.00", "desc": "ซื้อ"},
                 {"acc": AP_ACC, "side": "C", "amount": "150.00", "desc": "เจ้าหนี้"}]
        for doctype in ("HP", "RR"):
            got = []
            for ref, exempt in ((f"PO-74{doctype}1", True), (f"PO-74{doctype}2", False)):
                payload = {**_purchase(ref, "150.00", "0.00", "150.00", 15, 10), "doctype": doctype, "lines": lines}
                if exempt:
                    payload.update(vat_rate=7.0, vat_fields={"AMT01": "0.00", "AMTRAT0": "150.00"},
                                   items=[{**_item(15, 10, "150.00", "stock_item"), "vat_exempt": True}])
                else:
                    payload.update(vat_rate=0, items=[_item(15, 10, "150.00", "stock_item")])
                res = self._buy(payload)
                self.assertTrue(res.ok, res.error)
                head, line = self._rows("APTRN", DOCNUM=res.docnum)[0], self._rows("STCRD", DOCNUM=res.docnum)[0]
                self.assertEqual(self._rows("ISVAT", DOCNUM=res.docnum), [])
                got.append([head.FLGVAT.strip(), float(head.VATRAT), float(head.AMTRAT0 or 0), float(head.NETAMT), head.SRV_VATTYP.strip(),
                            (line.VATCOD or "").strip(), float(line.NETVAL),
                            sorted((r.ACCNUM.strip(), r.TRNTYP, float(r.AMOUNT)) for r in self._rows("GLJNLIT", VOUCHER=res.docnum))])
            self.assertEqual(got[0], got[1], doctype)  # 与没有标免税的无税单逐栏一样
            self.assertEqual(got[0][:4], ["0", 0.0, 0.0, 150.0], doctype)

    def test_exempt_and_taxable_lines_together_are_written_as_before_without_vat_by_item(self):
        """只有整单免税的换写法：免税、应税混在一张的赊购，开没开「按商品记增值税」都照旧（类型 2、单头与进项税表记免税额、明细标免税）。"""
        got = []
        for ref, by_item in (("PO-7501", True), ("PO-7502", False)):
            payload = _purchase(ref, "150.00", "7.00", "157.00", 10, 10)
            payload["items"] = [_item(10, 10, "100.00", "stock_item"), {**_item(5, 10, "50.00", "stock_item"), "vat_exempt": True}]
            payload["vat_fields"] = {"AMT01": "100.00", "AMTRAT0": "50.00"}
            with mock.patch.object(W.account_rules, "per_item_vat", lambda _d, on=by_item: on):
                res = self._buy(payload)
            self.assertTrue(res.ok, res.error)
            head, vat = self._rows("APTRN", DOCNUM=res.docnum)[0], self._rows("ISVAT", DOCNUM=res.docnum)[0]
            got.append([head.FLGVAT.strip(), float(head.VATRAT), float(head.AMTRAT0), float(vat.AMT01), float(vat.AMTRAT0),
                        [(line.VATCOD or "").strip() for line in self._rows("STCRD", DOCNUM=res.docnum)]])
        self.assertEqual(got[0], got[1])
        self.assertEqual((got[0][0], got[0][2], got[0][4]), ("2", 50.0, 50.0))
        self.assertIn("0", got[0][5])

    def test_exempt_purchases_already_in_the_book_are_left_as_they_were(self):
        """换写法只管新写的单：账套里以前按类型 2 写的整单免税单，再写一张新的也不动它。"""
        def exempt(ref):
            payload = _purchase(ref, "150.00", "0.00", "150.00", 15, 10)
            payload["lines"] = [{"acc": PURCHASE_ACC, "side": "D", "amount": "150.00", "desc": "ซื้อ"},
                                {"acc": AP_ACC, "side": "C", "amount": "150.00", "desc": "เจ้าหนี้"}]
            payload["items"] = [{**_item(15, 10, "150.00", "stock_item"), "vat_exempt": True}]
            payload["vat_fields"] = {"AMT01": "0.00", "AMTRAT0": "150.00"}
            return payload

        def kept(docnum):
            head, line = self._rows("APTRN", DOCNUM=docnum)[0], self._rows("STCRD", DOCNUM=docnum)[0]
            return (head.FLGVAT.strip(), float(head.VATRAT), float(head.AMTRAT0), (line.VATCOD or "").strip(), float(line.NETVAL))

        with mock.patch.object(W.account_rules, "per_item_vat", lambda _d: True):  # 以前的写法
            old = self._buy(exempt("PO-7601"))
        self.assertTrue(old.ok, old.error)
        before = kept(old.docnum)
        self.assertEqual((before[0], before[2], before[3]), ("2", 150.0, "0"))
        new = self._buy(exempt("PO-7602"))
        self.assertTrue(new.ok, new.error)
        self.assertEqual(kept(old.docnum), before)
        self.assertEqual(kept(new.docnum)[0], "0")

    def test_same_named_stock_items_take_the_one_whose_tax_matches_the_line(self):
        """12-22：同名库存品免税、应税各一件（应税那件在前），原来取第一件，免税的货记到应税那件的库存上。采购、销售同一处定。"""
        self.assertTrue(self._buy(_purchase("PO-7701", "1000.00", "70.00", "1070.00", 100, 10)).ok)
        taxed = product_master.find_stock_item_code(self.acct, ITEM)
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        try:
            row = next({name: r[name] for name in t.field_names} for r in t if (r.STKCOD or "").strip() == taxed)
            t.append({**row, "STKCOD": "FREE-01", "VATCOD": "0"})
        finally:
            t.close()

        def code(result):
            self.assertTrue(result.ok, result.error)
            return self._rows("STCRD", DOCNUM=result.docnum)[0].STKCOD.strip()

        def bought(ref, exempt, **over):
            vat = "0.00" if exempt else "7.00"
            payload = _purchase(ref, "100.00", vat, f"{100 + float(vat):.2f}", 10, 10)
            if exempt:
                payload["lines"] = [{"acc": PURCHASE_ACC, "side": "D", "amount": "100.00", "desc": "ซื้อ"},
                                    {"acc": AP_ACC, "side": "C", "amount": "100.00", "desc": "เจ้าหนี้"}]
                payload["items"] = [{**payload["items"][0], "vat_exempt": True}]
                payload["vat_fields"] = {"AMT01": "0.00", "AMTRAT0": "100.00"}
            payload["items"] = [{**payload["items"][0], **over}]
            return code(self._buy(payload))

        self.assertEqual(bought("PO-7702", True), taxed)  # 没开「按商品记增值税」：税码不起作用，照旧第一件
        with mock.patch.object(W.account_rules, "per_item_vat", lambda _d: True):
            self.assertEqual(bought("PO-7703", True), "FREE-01")
            self.assertEqual(bought("PO-7704", False), taxed)
            self.assertEqual(bought("PO-7705", True, code=taxed), taxed)  # 人选定的照人选
            # 本来就取到税种对得上的那件：不动。应税的有两件（第二件有存货），进货照旧取第一件
            t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
            t.open(dbf.READ_WRITE)
            try:
                for r in t:
                    if (r.STKCOD or "").strip() == taxed:
                        first = {**{name: r[name] for name in t.field_names}, "STKCOD": "TAX-02"}
                t.append(first)
            finally:
                t.close()
            self.assertEqual(bought("PO-7707", False), taxed)
            plain = _purchase("PO-7706", "100.00", "0.00", "100.00", 10, 10)  # 没有税也没标免税：分不出，照旧
            plain["lines"] = [{"acc": PURCHASE_ACC, "side": "D", "amount": "100.00", "desc": "ซื้อ"},
                              {"acc": AP_ACC, "side": "C", "amount": "100.00", "desc": "เจ้าหนี้"}]
            self.assertEqual(code(self._buy(plain)), taxed)
            sale = _sale(5, 30, "150.00", "0.00", "150.00")
            sale["lines"] = [line for line in sale["lines"] if float(line["amount"])]
            sale["items"] = [{**sale["items"][0], "vat_exempt": True}]
            sale["vat_fields"] = {"AMT01": "0.00", "AMTRAT0": "150.00"}
            self.assertEqual(code(self._sell(sale)), "FREE-01")
            self.assertEqual(code(self._sell({**_sale(5, 30, "150.00", "10.50", "160.50"), "ref_no": "SO-7702"})), taxed)

    def test_two_receipts_then_sale_carries_real_cogs(self):
        """进 100@฿10 + 100@฿14 → 200 件 / ฿2400 / 均价 ฿12;卖 50 件 → COGS ฿600、结存 150 件 / ฿1800。

        这是本批的存在理由:成本基础来自真实进货票,不是期初也不是猜的。
        """
        r1 = self._buy(_purchase("PO-7001", "1000.00", "70.00", "1070.00", 100, 10))
        self.assertTrue(r1.ok, r1.error)
        r2 = self._buy(_purchase("PO-7002", "1400.00", "98.00", "1498.00", 100, 14))
        self.assertTrue(r2.ok, r2.error)

        stkcod = product_master.find_stock_item_code(self.acct, ITEM)
        self.assertTrue(stkcod)
        stock = self._rows("STMAS", STKCOD=stkcod)[0]
        self.assertEqual(float(stock.MREMBAL), 200.0)
        self.assertEqual(float(stock.MREMVAL), 2400.0)

        res = self._sell(_sale(50, 30, "1500.00", "105.00", "1605.00"))
        self.assertTrue(res.ok, res.error)
        # 复用采购建的那条主档 —— 不是又建了一条同名空壳
        self.assertIs(res.line_modes[0]["created"], False)
        self.assertEqual(res.line_modes[0]["stkcod"], stkcod)

        after = self._rows("STMAS", STKCOD=stkcod)[0]
        self.assertEqual(float(after.MREMBAL), 150.0)
        self.assertEqual(float(after.MREMVAL), 1800.0)

        # COGS = 50 × 均价 12;贷方存货科目 = 采购入库时借的那个(闭环两端对得上)
        self.assertEqual(self._net(res.docnum, COGS_ACC), Decimal("600.00"))
        self.assertEqual(self._net(res.docnum, INVENTORY_ACC), Decimal("-600.00"))

        # 库存卡三条:两张进货 + 一张出货,出货行按均价结转
        card = self._rows("STCRD", STKCOD=stkcod)
        self.assertEqual(len(card), 3)
        out = [r for r in card if (r.DOCNUM or "").strip() == res.docnum]
        self.assertEqual(len(out), 1)
        self.assertEqual(float(out[0].XUNITPR), 12.0)
        self.assertEqual(float(out[0].XTRNVAL), 600.0)
        self.assertEqual(float(out[0].MREMBAL), 200.0)  # 照原生记写前链（11-22）

    def test_stock_lines_debit_inventory_directly_and_vat_and_payables_stay(self):
        """照 Express 原生（11-07，S 盘 95 本）：库存行的钱从采购借方整条记到物料科目组的存货科目（SEQIT 0），没有「借存货 / 贷购货」
        重分类；进项税、应付原样不动。以前是保留云端那条购货借方再追加一对重分类（原生一张都没有）。"""
        res = self._buy(_purchase("PO-7001", "1000.00", "70.00", "1070.00", 100, 10))
        self.assertTrue(res.ok, res.error)
        self.assertEqual(self._rows("GLJNLIT", VOUCHER=res.docnum, ACCNUM=PURCHASE_ACC), [])
        inventory = self._rows("GLJNLIT", VOUCHER=res.docnum, ACCNUM=INVENTORY_ACC)
        self.assertEqual([((r.SEQIT or "").strip(), (r.TRNTYP or "").strip(), float(r.AMOUNT)) for r in inventory],
                         [(S.SEQIT["purchase"], S.TRNTYP_DEBIT, 1000.0)])
        self.assertEqual(self._net(res.docnum, VAT_IN_ACC), Decimal("70.00"))
        self.assertEqual(self._net(res.docnum, AP_ACC), Decimal("-1070.00"))

    def test_sale_before_any_purchase_sells_into_negative(self):
        """没进过货就先推销售票:照落 —— 建档 + 卖成负 + 不结转成本(没有成本基础,绝不编)。

        钉的是闭环反向也走得通:后到的进货票要把这条负库存补回来,而不是另建一条同名档。
        """
        res = self._sell(_sale(1, 100, "100.00", "7.00", "107.00"))
        self.assertTrue(res.ok, res.error)
        stkcod = product_master.find_stock_item_code(self.acct, ITEM)
        self.assertTrue(stkcod)
        self.assertIs(res.line_modes[0]["created"], True)
        sold = self._rows("STMAS", STKCOD=stkcod)[0]
        self.assertEqual(float(sold.MREMBAL), -1.0)
        self.assertEqual(float(sold.MREMVAL or 0), 0.0)
        self.assertEqual(self._net(res.docnum, COGS_ACC), Decimal("0"))

        buy = self._buy(_purchase("PO-7009", "1000.00", "70.00", "1070.00", 100, 10))
        self.assertTrue(buy.ok, buy.error)
        self.assertIs(buy.line_modes[0]["created"], False)  # 落在同一条档上
        after = self._rows("STMAS", STKCOD=stkcod)[0]
        self.assertEqual(float(after.MREMBAL), 99.0)  # -1 + 100


if __name__ == "__main__":
    unittest.main(verbosity=2)
