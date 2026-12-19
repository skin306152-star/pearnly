# -*- coding: utf-8 -*-
"""明细行的品名以主档为准（用户 12-18「是票面文字就照主档改」，评估 docs/work/2026-12-18-item-master-text-评估.md）：
`account_rules.localize_stcrd` 是所有写 STCRD 明细的入口（销售 / 采购库存行、非库存行、直接科目行、收银退货、调拨、出入库单）。"""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dbf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from companion import account_rules  # noqa: E402
from companion import cdx_reindex  # noqa: E402
from companion import dbf_schema as S  # noqa: E402
from companion import unit_code  # noqa: E402


class ItemMasterText(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(cdx_reindex, "runner_available", lambda: False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.acct = self.tmp / "70EXP" / "test"
        self.acct.mkdir(parents=True)
        for name, spec in S.TABLE_SPECS.items():
            t = dbf.Table(str(self.acct / f"{name}.DBF"), spec, codepage=S.CODEPAGE, dbf_type=S.DBF_TYPE)
            t.open(dbf.READ_WRITE)
            t.close()
        t = dbf.Table(str(self.acct / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "ICE01", "STKDES": "น้ำแข็งยูนิต", "STKTYP": "0", "QUCOD": "ถง", "SQUCOD": "ลง", "SFACTOR": 10.0})
        t.append({"STKCOD": "SRV01", "STKDES": "ค่าบริการ", "STKTYP": "3", "QUCOD": "คร"})
        t.close()
        # 单位表：票面写法 → 码（不依赖合成账套的 ISTAB）
        units = {"ถุง": "ถง", "ลัง": "ลง", "กิโลกรัม": "กก", "ครั้ง": "คร"}
        patcher = mock.patch.object(unit_code, "resolve", lambda _dir, unit: units.get(unit, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def localize(self, code, name, unit, **kw):
        return account_rules.localize_stcrd(self.acct, {"STKCOD": code, "STKDES": name, "TFACTOR": 1.0}, unit, "01", **kw)

    def test_the_name_comes_from_the_master(self):
        self.assertEqual(self.localize("ICE01", "น้ำแข็ง ยูนิตก้อน", "ถุง")["STKDES"], "น้ำแข็งยูนิต")

    def test_a_non_stock_item_keeps_the_document_text(self):
        """非库存品（服务 / 科目码品）照旧写票面：会计把通用物料当科目篮子用时每行写具体东西（12-19 158 本回放：采购 3 型 54.5%、
        销售 4 型 51.7% 是主档名）。"""
        self.assertEqual(self.localize("SRV01", "ค่าบริการติดตั้ง 3 จุด", "ครั้ง")["STKDES"], "ค่าบริการติดตั้ง 3 จุด")

    def test_a_unit_of_the_item_is_kept(self):
        row = self.localize("ICE01", "x", "ลัง")
        self.assertEqual(row["TQUCOD"], "ลง")  # 包装单位，倍数由库存那一路（stock_units）写

    def test_the_line_unit_stays_and_an_empty_one_takes_the_stock_unit(self):
        """单位不跟主档改：非库存行原生可以用主档以外的单位（69SINCER 会计录的采购服务行 45% 是这样）；行上没单位才补库存单位、倍数 1。"""
        row = self.localize("SRV01", "x", "กิโลกรัม")
        self.assertEqual(row["TQUCOD"], "กก")
        row = self.localize("SRV01", "x", "")
        self.assertEqual((row["TQUCOD"], row["TFACTOR"]), ("คร", 1.0))

    def test_a_code_without_master_keeps_the_document_text(self):
        """只写科目码的直接科目行（主档里没有这个码）：照旧写票面。"""
        row = self.localize("51-03-01-00", "ค่าน้ำมัน", "ครั้ง")
        self.assertEqual((row["STKDES"], row["TQUCOD"]), ("ค่าน้ำมัน", "คร"))

    def test_a_header_remark_is_kept(self):
        """调拨 RL 有单头说明时品名栏写说明（原生）。"""
        self.assertEqual(self.localize("ICE01", "ย้ายไปสาขา 2", "ถุง", keep_text=True)["STKDES"], "ย้ายไปสาขา 2")


if __name__ == "__main__":
    unittest.main()


class ServiceItemChosen(ItemMasterText):
    """销售服务行照人定的落物料（载荷 26，12-18「非库存行对不上改出题」）：选了已有的按码取、同名那件按名取，找不到停下，不按名新建；
    选了新建或旧服务端的载荷（没带 item_choice）照旧按名找 / 建。"""

    def chosen(self, item, mode="non_stock_item"):
        from companion import dbf_detail

        return dbf_detail.chosen_service_item(self.acct, item, mode, item.get("name") or "")

    def test_a_chosen_code_is_used(self):
        self.assertEqual(self.chosen({"name": "ค่าติดตั้งระบบ", "item_choice": "code", "code": "SRV01"})[:2],
                         ("SRV01", "non_stock_item"))

    def test_a_missing_or_stock_code_stops(self):
        from companion import product_master

        for code in ("GONE", "ICE01"):  # 不在了 / 是库存品
            with self.subTest(code=code), self.assertRaises(product_master.ServiceItemMissing) as caught:
                self.chosen({"name": "x", "item_choice": "code", "code": code})
            self.assertEqual(caught.exception.code, "SERVICE_ITEM_NOT_FOUND")

    def test_the_same_named_item_must_still_be_there(self):
        from companion import product_master

        self.assertEqual(self.chosen({"name": "ค่าบริการ", "item_choice": "name"})[0], "SRV01")
        with self.assertRaises(product_master.ServiceItemMissing):
            self.chosen({"name": "ค่าบริการพิเศษ", "item_choice": "name"})

    def test_the_same_named_item_comes_by_the_code_the_server_matched(self):
        """服务端判同名去标点、去法人词，这边按名找只去空白（12-19 甲骨文回放 3 本账「.รายได้ค่าเช่า…」）：服务端带来那件的码，
        先按码取；码不在了才按名找，名也找不到停下。"""
        from companion import product_master

        for name in (".ค่าบริการ", "ค่าบริการ.", "ค่าบริการ (บจก.)"):
            with self.subTest(name=name):
                self.assertEqual(self.chosen({"name": name, "item_choice": "name", "code": "SRV01"})[:2],
                                 ("SRV01", "non_stock_item"))
        self.assertEqual(self.chosen({"name": "ค่าบริการ", "item_choice": "name", "code": "GONE"})[0], "SRV01")
        for code in ("GONE", "ICE01"):  # 码不在了 / 是库存品，名也对不上
            with self.subTest(code=code), self.assertRaises(product_master.ServiceItemMissing):
                self.chosen({"name": ".ค่าบริการ", "item_choice": "name", "code": code})

    def test_the_matched_code_with_another_vat_code_is_made_as_before(self):
        """开了「按商品记增值税」：带来的那件税码与这一行不同 → 不用这个码，照旧 ``resolve_line`` 建对应税码的；税码相同照码取。"""
        from companion import dbf_detail

        item = {"name": ".ค่าบริการ", "item_choice": "name", "code": "SRV01"}  # SRV01 的 VATCOD 是空（应税）
        self.assertIsNone(dbf_detail.chosen_service_item(self.acct, item, "non_stock_item", item["name"], exempt=True))
        self.assertEqual(dbf_detail.chosen_service_item(self.acct, item, "non_stock_item", item["name"], exempt=False)[0],
                         "SRV01")

    def test_new_and_old_payloads_fall_back_to_the_old_lookup(self):
        for item in ({"name": "ค่าบริการพิเศษ", "item_choice": "new"}, {"name": "ค่าบริการพิเศษ"}):
            self.assertIsNone(self.chosen(item))
        self.assertIsNone(self.chosen({"name": "x", "item_choice": "code", "code": "SRV01"}, mode="direct_account"))
